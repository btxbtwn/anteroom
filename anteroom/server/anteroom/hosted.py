"""Hosted API entry point.

Unlike the desktop app, this starts no local Chrome or Keychain. When
``ANTEROOM_BACKGROUND_WORKER=1``, its lifespan starts the durable draft worker
and scheduled services under ``process_handoff`` leases, split by
``ANTEROOM_PROCESS_ROLE`` (``schedulers`` on ``worker``/``all``; ``chrome`` on
``web``/``all``).
"""

from __future__ import annotations

import os
import asyncio
import html
import json
import logging
import re
import threading
import time
import traceback
import uuid
from pathlib import Path
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from functools import partial
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import event
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import ClientDisconnect
from anteroom import app_module_path
from anteroom.services import mcp_oauth, process_handoff
from anteroom.services.request_timing import RequestTimingMiddleware
from anteroom.services.seller_email_unsubscribe import UNSUBSCRIBE_PATH

from anteroom.services.seller_sessions import (
    InvalidSession,
    SessionVerificationUnavailable,
    SessionVerifier,
)
from anteroom.version import app_version
from anteroom.services.background_loop import BackgroundLoop, give_threads

GOOGLE_CONNECTED_APPS_PATH = "/.well-known/google-connected-apps"


def from_public_edge(scope) -> bool:
    """Whether Fly's edge proxy forwarded this request from the internet.

    The proxy adds ``Fly-Client-IP`` to every request it forwards, and a client
    cannot strip it. Machines call each other directly on the private network
    (``device_routes.local_base_url``), which never passes through that proxy.
    """
    return any(name == b"fly-client-ip" for name, _value in scope.get("headers") or ())


access_log = logging.getLogger("anteroom.access")
http_log = logging.getLogger("anteroom.http")

# Session verification's own threads. A check is a signature check, and at
# most a JWKS read with a 5 s timeout once the cached key set expires, so a
# few threads keep up with every request the Machine serves.
AUTH_THREADS = 4

_on_worker_stopped: Callable[[BaseException | None], None] | None = None


def set_worker_stopped_handler(handler: Callable[[BaseException | None], None] | None) -> None:
    """Register the server callback invoked if the draft worker stops outside shutdown."""
    global _on_worker_stopped
    _on_worker_stopped = handler


def _skip_client_warning(scope, route, status: int, *, fly_replay: bool) -> bool:
    """Client/routing 4xx responses that are routine and should not alert the operator."""
    if fly_replay and status == 409:
        return True
    if route is None and status in {401, 404, 405}:
        return True
    if scope["method"] == "HEAD" and status == 405:
        return True
    template = getattr(route, "path", None)
    if template == "/api/mcp" and scope["method"] == "GET" and status == 405:
        # MCP explicitly returns 405 when unsolicited SSE is unsupported.
        return True
    if template == "/api/marketplaces/sessions" and status == 409:
        return True
    if template == "/internal/photo-cache/{key:path}" and scope["method"] == "GET" and status == 404:
        # Routine cache miss (or refused internal request) on a peer Machine.
        return True
    if status == 402:
        return True
    return False


class AccessLogMiddleware:
    """One line per request: method, route template, status and duration.

    Uvicorn's own access log stays off because it prints the raw URL, and
    sign-in callbacks carry one-time codes in it. This never logs the path as
    sent, a query string, a header or a body.
    """

    def __init__(self, app):
        self.app = app
        # Hosted logging is otherwise unconfigured; INFO would be dropped. Set
        # the level even when a handler is already attached, or that handler
        # receives nothing.
        if access_log.level == logging.NOTSET:
            access_log.setLevel(logging.INFO)
        if not access_log.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("%(message)s"))
            access_log.addHandler(handler)
            access_log.propagate = False

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started, status, failed, fly_replay = time.perf_counter(), 0, False, False

        async def record(message):
            nonlocal status, fly_replay
            if message["type"] == "http.response.start":
                status = message["status"]
                fly_replay = any(name.lower() == b"fly-replay" for name, _ in message.get("headers") or ())
            await send(message)

        from anteroom.services.error_alerts import request_context

        request_id = Headers(scope=scope).get("fly-request-id") or uuid.uuid4().hex
        details = {"scope": scope, "request_id": request_id}
        context = request_context.set(details)
        try:
            await self.app(scope, receive, record)
        except ClientDisconnect:
            # Client closed the connection mid-request (e.g. aborted photo upload);
            # record 499 in the access log without emitting an unhandled 500 alert.
            return
        except Exception:
            failed = True
            # The route template, never the raw path: it can carry one-time codes.
            http_log.exception("Unhandled exception in %s %s",
                               scope["method"], getattr(scope.get("route"), "path", None) or "-")
            raise
        finally:
            route = scope.get("route")
            template = getattr(route, "path", None) or "-"
            if status >= 500:
                http_log.error("%s %s answered %s", scope["method"], template, status,
                               exc_info=details.get("cause"))
            elif status >= 400 and not _skip_client_warning(scope, route, status, fly_replay=fly_replay):
                http_log.warning("%s %s answered %s", scope["method"], template, status)
            request_context.reset(context)
            # 499: the client closed the connection before any response started.
            access_log.info("%s %s %s %dms%s", scope["method"], template, status or (500 if failed else 499),
                            round((time.perf_counter() - started) * 1000),
                            "".join(f" {k}={v}" for k, v in scope.get("anteroom_request_phases", {}).items()))


_GA4_ID_RE = re.compile(r"^G-[A-Z0-9]{4,20}$")
_CLARITY_ID_RE = re.compile(r"^[A-Za-z0-9]{6,32}$")
_SITE_VERIFICATION_RE = re.compile(r"^[A-Za-z0-9._=-]{4,256}$")
_SITE_VERIFICATION_ENVS = (
    ("google-site-verification", "ANTEROOM_GOOGLE_SITE_VERIFICATION"),
    ("msvalidate.01", "ANTEROOM_BING_SITE_VERIFICATION"),
    ("business-profile-verification", "ANTEROOM_OPENAI_SITE_VERIFICATION"),
)


def _configured_ga4_id() -> str:
    value = os.environ.get("ANTEROOM_GA4_MEASUREMENT_ID", "").strip()
    return value if _GA4_ID_RE.fullmatch(value) else ""


def _configured_clarity_id() -> str:
    value = os.environ.get("ANTEROOM_CLARITY_PROJECT_ID", "").strip()
    return value if _CLARITY_ID_RE.fullmatch(value) else ""


def _public_head_meta_tags() -> str:
    """Build validated verification and public-landing analytics meta tags from env vars."""
    tags: list[str] = []
    for meta_name, env_name in _SITE_VERIFICATION_ENVS:
        value = os.environ.get(env_name, "").strip()
        if value and _SITE_VERIFICATION_RE.fullmatch(value):
            tags.append(f'<meta name="{meta_name}" content="{html.escape(value, quote=True)}" />')
    ga4_id = _configured_ga4_id()
    if ga4_id:
        tags.append(f'<meta name="anteroom-ga4-id" content="{html.escape(ga4_id, quote=True)}" />')
    clarity_id = _configured_clarity_id()
    if clarity_id:
        tags.append(f'<meta name="anteroom-clarity-id" content="{html.escape(clarity_id, quote=True)}" />')
    return "\n    ".join(tags)


def _render_cloud_html(index_path: Path) -> FileResponse | HTMLResponse:
    """Serve cloud.html, injecting optional env-configured meta tags into <head>."""
    extra_meta = _public_head_meta_tags()
    if not extra_meta:
        return FileResponse(index_path)
    content = index_path.read_text(encoding="utf-8")
    head_close = re.search(r"</head>", content, flags=re.IGNORECASE)
    if head_close:
        rendered = f"{content[:head_close.start()]}    {extra_meta}\n  {content[head_close.start():]}"
    else:
        rendered = f"{content}\n{extra_meta}"
    return HTMLResponse(rendered)


def _build_csp(supabase_url: str) -> str:
    """Build the hosted CSP, pinning connect-src/img-src to the configured Supabase origin."""
    parsed = urlparse((supabase_url or "").strip())
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        http_origin = f"{parsed.scheme}://{parsed.netloc}"
        ws_scheme = "wss" if parsed.scheme == "https" else "ws"
        ws_origin = f"{ws_scheme}://{parsed.netloc}"
        media_src = f"'self' {http_origin}"
        img_src = f"'self' data: blob: {http_origin}"
        connect_src = f"'self' {http_origin} {ws_origin}"
    else:
        media_src = "'self'"
        img_src = "'self' data: blob:"
        connect_src = "'self' https://*.supabase.co wss://*.supabase.co"
    from anteroom.services.plaid_client import HOSTS, PlaidClient
    plaid = PlaidClient.configured()
    script_extra = " https://cdn.plaid.com/link/v2/stable/link-initialize.js" if plaid else ""
    plaid_frame = "frame-src https://cdn.plaid.com; " if plaid else ""
    if plaid:
        connect_src += f" {HOSTS[plaid.environment]}"
    if _configured_ga4_id():
        script_extra += " https://www.googletagmanager.com"
        img_src += " https://www.google-analytics.com https://*.google-analytics.com https://www.googletagmanager.com"
        connect_src += (
            " https://www.google-analytics.com https://*.google-analytics.com"
            " https://*.analytics.google.com https://www.googletagmanager.com"
        )
    if _configured_clarity_id():
        script_extra += " https://www.clarity.ms https://scripts.clarity.ms"
        img_src += " https://*.clarity.ms https://c.bing.com"
        connect_src += " https://*.clarity.ms https://c.bing.com"
    # pywebview builds its native API methods with Function(). WebKit
    # applies this policy to that bootstrap as well as to page scripts.
    return (
        f"default-src 'self'; script-src 'self' 'unsafe-eval'{script_extra}; style-src 'self' 'unsafe-inline'; "
        f"{plaid_frame}"
        f"img-src {img_src}; media-src {media_src}; connect-src {connect_src}; "
        "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    )


class ResponseHeadersMiddleware:
    """Security and caching headers on every response.

    Plain ASGI rather than ``BaseHTTPMiddleware``: when a browser leaves before
    a response starts, nothing is sent, and that is not a server error.
    """

    def __init__(self, app, supabase_url: str | None = None):
        self.app = app
        self._explicit_supabase_url = supabase_url

    def _csp(self) -> str:
        url = self._explicit_supabase_url if self._explicit_supabase_url is not None else os.environ.get("SUPABASE_URL", "")
        return _build_csp(url)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                # A route may let the browser keep a versioned private image; nothing else is kept.
                headers.setdefault("Cache-Control", "no-store")
                headers["Referrer-Policy"] = "no-referrer"
                headers["X-Content-Type-Options"] = "nosniff"
                # Browsers honor this only over HTTPS, so local HTTP sandboxes are unaffected.
                headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
                headers["Content-Security-Policy"] = self._csp()
                if process_handoff.draining():
                    # Tell Fly's HTTP/1.1 edge proxy to close keep-alive sockets after this
                    # response so subsequent requests route to the replacement Machine.
                    headers["Connection"] = "close"
            await send(message)

        await self.app(scope, receive, with_headers)


# Supabase's OAuth server sends the seller here (its Authorization Path) to
# approve an app such as Claude, ChatGPT or Gemini.
OAUTH_CONSENT_PATH = "/oauth/consent"

_PUBLIC_WEB_PATHS = frozenset({
    "/",
    OAUTH_CONSENT_PATH,
    "/favicon.png",
    "/favicon.ico",
    "/apple-touch-icon.png",
    "/og-image.png",
    "/cross-listing",
    "/compare",
    "/mcp",
    "/faq",
    "/llms.txt",
    "/llms-full.txt",
    "/privacy",
    "/terms",
    "/robots.txt",
    "/sitemap.xml",
})


class _HostedAssetFiles(StaticFiles):
    """Serve Vite-hashed assets immutably while revalidating unhashed boot scripts."""

    def file_response(self, full_path, stat_result, scope, status_code: int = 200):
        from anteroom.static_files import IMMUTABLE, REVALIDATE

        response = super().file_response(full_path, stat_result, scope, status_code)
        name = Path(os.fspath(full_path)).name
        response.headers["Cache-Control"] = REVALIDATE if name == "theme-boot.js" else IMMUTABLE
        return response


class SellerSessionMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":
            # No hosted WebSocket protocol exists yet. Do not accidentally
            # expose the desktop extension bridge through this entry point.
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] == "http" and scope["path"].startswith("/internal/") and from_public_edge(scope):
            # Process-to-process routes answer only on the private network.
            await JSONResponse({"detail": "Not Found"}, status_code=404)(scope, receive, send)
            return
        if scope["type"] != "http" or (
            (scope["path"] in {"/api/health", "/api/ready", "/api/auth-config", "/api/bridge-config"} and scope["method"] == "GET")
            # The seller email link authorizes only opt-out with its signed token.
            or (scope["method"] in {"GET", "POST"} and scope["path"].startswith(UNSUBSCRIBE_PATH)
                and scope["path"].count("/") == 4)
            # Where apps (Claude, ChatGPT, Gemini) sign in to the MCP endpoint.
            or (scope["path"] in mcp_oauth.METADATA_PATHS and scope["method"] in {"GET", "HEAD"})
            # Domain ownership verification for Google Connected Apps Platform.
            or (scope["path"] == GOOGLE_CONNECTED_APPS_PATH and scope["method"] in {"GET", "HEAD"})
            or (
                scope["method"] == "POST"
                and scope["path"].startswith("/api/cloud-sessions/")
                and scope["path"].endswith("/upload")
                and scope["path"].count("/") == 4
            )
            # The Bridge background worker authenticates every route under
            # /api/bridge-relay with its scoped relay token itself.
            or scope["path"].startswith("/api/bridge-relay/")
            # A single-use photo upload link authenticates itself (routes/mcp_photo_uploads.py).
            or (
                scope["method"] == "POST"
                and scope["path"].startswith("/api/mcp/photo-uploads/")
                and scope["path"].count("/") == 4
            )
            or scope["path"].startswith("/internal/")
            or (scope["method"] in {"GET", "HEAD"} and scope["app"].state.web_dir is not None
                and (scope["path"] in _PUBLIC_WEB_PATHS or scope["path"].startswith("/assets/")))
        ):
            await self.app(scope, receive, send)
            return
        web_dir = scope["app"].state.web_dir
        if (
            web_dir is not None
            and scope["method"] in {"GET", "HEAD"}
            and not scope["path"].startswith(("/api/", "/internal/"))
            and "text/html" in Headers(scope=scope).get("accept", "").lower()
            and (web_dir / "404.html").is_file()
        ):
            await FileResponse(web_dir / "404.html", status_code=404, media_type="text/html")(scope, receive, send)
            return
        try:
            values = Headers(scope=scope).getlist("authorization")
            if len(values) != 1:
                raise InvalidSession
            scheme, _, token = values[0].partition(" ")
            if scheme.lower() != "bearer" or not token or len(token) > 16384:
                raise InvalidSession
            state = scope["app"].state
            from anteroom.services import mcp_tokens
            from anteroom.services.seller_sessions import SellerIdentity

            is_mcp_token = token.startswith(mcp_tokens.TOKEN_PREFIX)
            if is_mcp_token:
                # Personal access tokens for MCP are strictly scoped to /api/mcp.
                # Never allow them on general workspace, publishing, or delisting routes.
                if scope["path"] != "/api/mcp":
                    raise InvalidSession
                req_headers = Headers(scope=scope)
                client_info = scope.get("client")
                client_ip = (
                    (req_headers.get("fly-client-ip") or "").strip()
                    or (str(client_info[0]) if client_info else "")
                    or "unknown"
                )
                from functools import partial
                from anteroom import database

                loop = asyncio.get_running_loop()
                rate_limited = await loop.run_in_executor(
                    state.mcp_auth_threads,
                    partial(mcp_tokens.is_auth_rate_limited, client_ip, engine=database.engine),
                )
                if rate_limited:
                    response = JSONResponse(
                        {"detail": "Too many failed authentication attempts. Try again shortly."},
                        status_code=429,
                        headers={"Retry-After": "60", "Cache-Control": "no-store"},
                    )
                    await response(scope, receive, send)
                    return

                verified = await loop.run_in_executor(
                    state.mcp_auth_threads,
                    partial(mcp_tokens.authenticate_token, database.engine, token, hosted=True),
                )
                if verified is None:
                    await loop.run_in_executor(
                        state.mcp_auth_threads,
                        partial(mcp_tokens.record_auth_failure, client_ip, engine=database.engine),
                    )
                    raise InvalidSession
                identity = SellerIdentity(user_id=verified.owner_id)
                context_token: str | None = None
                # The MCP route reads this token's permissions in the seller's session.
                scope.setdefault("state", {})["mcp_token_id"] = verified.token_id
            else:
                # JWKS retrieval is synchronous. Keep it off the event loop, the
                # request thread limiter and the loop's shared pool: database steps
                # waiting for a connection and photo copies to Storage fill that
                # pool, and must not stop the Mac and Chrome authenticating their
                # heartbeats and replies.
                identity = await asyncio.get_running_loop().run_in_executor(
                    state.auth_threads, state.session_verifier.verify, token)
                context_token = token
                oauth_client_id = getattr(identity, "oauth_client_id", None)
                if oauth_client_id is not None:
                    # A connected app's token reaches the MCP endpoint and
                    # nothing else: not Settings, publishing or delisting.
                    if scope["path"] != mcp_oauth.MCP_PATH:
                        raise InvalidSession
                    scope.setdefault("state", {})["mcp_oauth_client_id"] = oauth_client_id
                    # Storage and Realtime refuse a connected app's token, so its
                    # photo work runs on the server key, scoped to this seller.
                    context_token = None
        except InvalidSession:
            challenge = (
                mcp_oauth.challenge(Headers(scope=scope).get("host"))
                if scope["path"] == mcp_oauth.MCP_PATH else "Bearer"
            )
            response = JSONResponse(
                {"detail": "A valid seller session is required"}, status_code=401,
                headers={"WWW-Authenticate": challenge, "Cache-Control": "no-store"},
            )
        except SessionVerificationUnavailable as exc:
            from anteroom.services.error_alerts import note_cause

            note_cause(exc.__cause__ or exc)
            response = JSONResponse(
                {"detail": "Session verification is temporarily unavailable"}, status_code=503,
                headers={"Retry-After": "5", "Cache-Control": "no-store"},
            )
        else:
            scope.setdefault("state", {})["seller"] = identity
            from dataclasses import replace

            from anteroom.services.hosted_context import for_seller
            from anteroom.services.service_context import ServiceContext, use
            context = for_seller(identity.user_id, context_token)
            email = getattr(identity, "email", None)
            if isinstance(context, ServiceContext) and email and not context.seller_email:
                context = replace(context, seller_email=email)
            with use(context):
                await self.app(scope, receive, send)
            return
        await response(scope, receive, send)


class LoopCheckoutWarning:
    """Log each place that takes a pooled connection on the request loop.

    That checkout blocks every request while it waits, so each one found here
    belongs in a worker thread.
    """

    def __init__(self, engine):
        self.engine, self.loop_thread, self.seen = engine, threading.get_ident(), set()
        event.listen(engine, "checkout", self.checkout)

    def checkout(self, *_args):
        if threading.get_ident() != self.loop_thread:
            return
        frames = [frame for frame in traceback.extract_stack() if app_module_path(frame.filename)]
        site = " < ".join(f"{Path(frame.filename).name}:{frame.lineno}" for frame in reversed(frames[-4:]))
        if site not in self.seen:
            self.seen.add(site)
            logging.getLogger(__name__).warning("Database connection taken on the request event loop: %s", site)

    def close(self):
        event.remove(self.engine, "checkout", self.checkout)


class AccountResponse(BaseModel):
    user_id: str


def create_app(supabase_url: str | None = None, *, web_dir: Path | None = None, session_verifier: SessionVerifier | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from anteroom.services.hosted_logging import install as install_hosted_logging
        install_hosted_logging()
        give_threads(asyncio.get_running_loop())
        from anteroom.services import shared_http
        from anteroom.services.error_alerts import install_alerts, uninstall_alerts
        alerting = install_alerts(process_role=app.state.process_role) is not None
        from anteroom.services.error_log import install_assistant_timings
        install_assistant_timings()
        # ORM relationship names must resolve before a route constructs its
        # first query, which happens before the session's after_begin hook.
        from anteroom.database import load_models
        from sqlalchemy.orm import configure_mappers
        load_models()
        configure_mappers()
        # Fail startup if the operator has not selected a project or configured an invalid eBay environment.
        from anteroom.services import ebay_hosts

        ebay_hosts.ebay_env()
        if ebay_hosts.is_sandbox() or (
            os.environ.get("ANTEROOM_SANDBOX") != "1" and not os.environ.get("PYTEST_CURRENT_TEST")
        ):
            await ebay_hosts.verify_relay_environment()
        app.state.session_verifier = session_verifier or SessionVerifier(
            supabase_url if supabase_url is not None else os.environ.get("SUPABASE_URL", ""),
        )
        from anteroom.services.hosted_limits import (
            ERROR_REPORT_BURST,
            ERROR_REPORT_PER_SECOND,
            SellerRateLimit,
            UploadSlots,
        )
        app.state.upload_slots = UploadSlots()
        app.state.submission_limit = SellerRateLimit()
        app.state.error_report_limit = SellerRateLimit(
            burst=ERROR_REPORT_BURST, per_second=ERROR_REPORT_PER_SECOND,
        )
        from anteroom.database import engine as database_engine
        loop_checkouts = LoopCheckoutWarning(database_engine)
        from anteroom.services import chrome_wait_connections
        watching_chrome_waits = chrome_wait_connections.watch(database_engine)
        from anteroom.services import process_handoff
        process_handoff.reset()
        from anteroom.services import worker_pressure
        worker_pressure.install()
        # Memory, children and runner queues once a minute, for #2358.
        stop_pressure = worker_pressure.start_sampler(app.state.process_role)
        from anteroom.services import task_signals
        if database_engine.dialect.name == 'postgresql':
            # Postgres announces queued tasks to the draft worker, and their progress to open streams.
            task_signals.start(database_engine.url)
        stop_database_watch = None
        if alerting and app.state.process_role != 'worker' and database_engine.dialect.name == 'postgresql':
            # Fly routes on /api/health, which never reads the database: email the
            # operator when /api/ready keeps failing (where error emails are on).
            from anteroom.services import database_watch
            stop_database_watch = database_watch.start(database_engine, built_revision)
        worker = None
        # Lease name -> what starts that set of schedulers (process_handoff.lead).
        starts: dict[str, Callable[[], Callable[[], None]]] = {}
        stopping = threading.Event()
        backgrounds = []
        scheduler_status: dict[str, dict[str, object]] = {}
        app.state.scheduler_status = scheduler_status

        def start_background(coroutine, name):
            background = BackgroundLoop(name)
            backgrounds.append(background)
            return background, background.run(coroutine)

        def scheduler_set(jobs):
            # Each service opens blocking database sessions. An offer or
            # watchdog read must not stop draft lease renewal, another service
            # or the request loop while it waits for the database.
            def start():
                loops = []
                stop_requested = threading.Event()

                def watch_scheduler(done_future, name: str) -> None:
                    if stop_requested.is_set() or stopping.is_set() or process_handoff.draining():
                        scheduler_status[name] = {"alive": False, "reason": "stopped"}
                        return
                    exc = None if done_future.cancelled() else done_future.exception()
                    scheduler_status[name] = {
                        "alive": False,
                        "reason": type(exc).__name__ if exc is not None else "exited",
                    }
                    logging.getLogger(__name__).critical(
                        'Background scheduler %s stopped unexpectedly', name, exc_info=exc,
                    )

                for serve, name in jobs:
                    if serve is None:
                        continue
                    scheduler_status[name] = {"alive": True, "reason": None}
                    loop = BackgroundLoop(name)
                    loop.run(serve()).add_done_callback(lambda done, name=name: watch_scheduler(done, name))
                    loops.append(loop)

                def stop():
                    stop_requested.set()
                    threads = [threading.Thread(target=loop.stop) for loop in loops]
                    for thread in threads:
                        thread.start()
                    for thread in threads:
                        thread.join()
                return stop
            return start

        if app.state.background_worker_enabled:
            from anteroom.database import engine
            from anteroom.services import (
                background_worker, hosted_automation_scheduler, hosted_job_watchdog,
                hosted_offer_scheduler, hosted_promotion_scheduler, hosted_revision_retention, hosted_sale_checks,
                hosted_sales_scheduler, hosted_seller_email, hosted_seller_push, plaid_expenses,
                runtime_invariant_auditor, sourcing_catalog,
            )
            from anteroom.services import background_tasks as queue
            from anteroom.routes.assistant import answer_task
            # Assistant answers share the draft worker; the route supplies how to answer one.
            background_worker.register(queue.ASSISTANT, answer_task)
            # Drafts are claimed row by row, so every Machine may run this worker.
            _, worker = start_background(background_worker.serve(engine, stopping), 'anteroom-drafts')

            def _watch_worker(done_future) -> None:
                if stopping.is_set() or process_handoff.draining():
                    return
                exc: BaseException | None = None
                if not done_future.cancelled():
                    exc = done_future.exception()
                logging.getLogger(__name__).critical(
                    'Background draft worker stopped outside shutdown; requesting process exit so Fly restarts this Machine',
                    exc_info=exc,
                )
                handler = _on_worker_stopped
                if handler is not None:
                    handler(exc)

            worker.add_done_callback(_watch_worker)
            sender = hosted_seller_email.available_sender()
            email_job = partial(hosted_seller_email.serve, engine, sender) if sender is not None else None
            push_sender = hosted_seller_push.available_sender()
            push_job = partial(hosted_seller_push.serve, engine, push_sender) if push_sender is not None else None
            starts[process_handoff.LEASE] = scheduler_set([
                # Automations still submit regenerations through the same durable queue.
                (lambda: hosted_automation_scheduler.serve(engine), 'anteroom-automations'),
                (lambda: hosted_offer_scheduler.serve(engine), 'anteroom-offers'),
                # Frees the marketplace slot a restart left held and reads unconfirmed results.
                (lambda: hosted_job_watchdog.serve(engine), 'anteroom-watchdog'),
                (lambda: hosted_sales_scheduler.serve(engine), 'anteroom-sales'),
                (lambda: hosted_revision_retention.serve(engine), 'anteroom-revision-retention'),
                (lambda: plaid_expenses.serve(hosted=True), 'anteroom-plaid'),
                # Cloud marketplace sales and promotion schedulers run only on worker/all Machines.
                (lambda: hosted_sale_checks.serve_cloud(engine), 'anteroom-cloud-sales'),
                (lambda: hosted_promotion_scheduler.serve_cloud(engine), 'anteroom-cloud-promotions'),
                (lambda: runtime_invariant_auditor.serve(engine), 'anteroom-invariant-auditor'),
                (lambda: sourcing_catalog.serve(engine), 'anteroom-sourcing-catalog'),
                (email_job, 'anteroom-seller-email'),
                (push_job, 'anteroom-seller-push'),
            ])
        if os.environ.get('ANTEROOM_BACKGROUND_WORKER') == '1' and app.state.process_role != 'worker':
            from anteroom.services import hosted_promotion_scheduler, hosted_sale_checks
            # These act in sellers' Chrome tabs, which connect to the web
            # Machine; only that process knows which tabs are connected.
            starts[process_handoff.CHROME_LEASE] = scheduler_set([
                (hosted_sale_checks.serve, 'anteroom-chrome-sales'),
                (hosted_promotion_scheduler.serve, 'anteroom-promotions'),
            ])

        from anteroom.database import engine as handoff_engine
        # Hands the schedulers, Mac and Chrome to the next Machine when this one stops.
        _, handoff = start_background(
            process_handoff.lead(handoff_engine, starts, stopping.set), 'anteroom-handoff',
        )
        app.state.background_worker = worker
        app.state.handoff = handoff
        try:
            shared_http.keep_connection_on_this_loop()
            yield
        finally:
            loop_checkouts.close()
            if watching_chrome_waits:
                chrome_wait_connections.unwatch(database_engine)
            process_handoff.begin_draining()
            stopping.set()
            from anteroom.services import extension_reconnect

            await extension_reconnect.cancel_hosted_tasks()

            async def handoff_done():
                try:
                    # Lets a running relist or scheduled publish finish (process_handoff.DRAIN_GRACE_S).
                    await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(handoff)),
                                           timeout=process_handoff.HANDOFF_WAIT_S)
                except Exception:
                    logging.getLogger(__name__).warning('Scheduled work did not stop before shutdown')

            async def worker_done():
                if worker is None:
                    return
                try:
                    # A disconnected browser does not mean its draft is done.
                    # Let the current task save before cancelling the background loop.
                    await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(worker)), timeout=120)
                except TimeoutError:
                    logging.getLogger(__name__).warning('Draft worker exceeded the shutdown grace period')
                except Exception:
                    logging.getLogger(__name__).warning('Draft worker stopped before shutdown completed')

            try:
                # Both have been draining since the stop signal. Waiting side by side keeps
                # request draining (120 s) + this (120 s) + stopping loops under kill_timeout 300 s.
                await asyncio.gather(handoff_done(), worker_done())
            finally:
                await asyncio.gather(*(asyncio.to_thread(background.stop) for background in backgrounds))
                await asyncio.to_thread(stop_pressure)
                await asyncio.to_thread(task_signals.stop)
                if stop_database_watch is not None:
                    await asyncio.to_thread(stop_database_watch)
                await asyncio.to_thread(uninstall_alerts)
                await shared_http.close_connection()
                await asyncio.to_thread(app.state.mcp_auth_threads.shutdown, wait=True, cancel_futures=True)

    app = FastAPI(
        title="Anteroom hosted API", version=app_version(), lifespan=lifespan,
        docs_url=None, redoc_url=None, openapi_url=None,
    )
    app.state.web_dir = web_dir
    # Threads start on first use and idle between requests; they need no shutdown.
    app.state.auth_threads = ThreadPoolExecutor(max_workers=AUTH_THREADS, thread_name_prefix="anteroom-auth")
    # Keep token checkouts off the JWT verifier's workers. Use at most two
    # connections and leave room in the steady-state pool whenever possible.
    pool_size = int(os.environ.get("ANTEROOM_DB_POOL_SIZE", "8"))
    app.state.mcp_auth_threads = ThreadPoolExecutor(
        max_workers=max(1, min(2, pool_size - 1)), thread_name_prefix="anteroom-mcp-auth",
    )
    app.state.process_role = os.environ.get('ANTEROOM_PROCESS_ROLE', 'all')
    # On Fly, `web` Machines serve sellers and device connections, and `worker`
    # Machines run drafts and the schedulers (deploy/fly/fly.toml). The Mac, the
    # sandbox and staging run both in one process (`all`).
    app.state.background_worker_enabled = (
        os.environ.get('ANTEROOM_BACKGROUND_WORKER') == '1' and app.state.process_role != 'web'
    )
    from anteroom.routes.error_reports import router as error_reports_router
    app.include_router(error_reports_router)
    app.add_middleware(SellerSessionMiddleware)
    # JSON forms and choice lists (Depop's brands are about 300 KB) shrink several
    # times over a phone connection. Event streams and images are left alone.
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    app.add_middleware(ResponseHeadersMiddleware, supabase_url=supabase_url)

    # Outermost, so a refused session or an error still gets its line.
    from anteroom.services.item_events import ClientSurfaceMiddleware
    app.add_middleware(ClientSurfaceMiddleware)
    app.add_middleware(RequestTimingMiddleware)
    app.add_middleware(AccessLogMiddleware)

    from fastapi.exceptions import RequestValidationError
    from sqlalchemy.exc import SQLAlchemyError
    from anteroom.services.hosted_context import CredentialStorageUnavailable

    @app.exception_handler(CredentialStorageUnavailable)
    async def unavailable_credentials(_request, _error):
        return JSONResponse({'detail': 'Secure credential storage is temporarily unavailable'}, status_code=503)

    @app.exception_handler(SQLAlchemyError)
    async def unavailable_database(_request, error):
        from anteroom.services.error_alerts import note_cause

        note_cause(error)
        return JSONResponse(
            {'detail': 'Cloud data is temporarily unavailable'},
            status_code=503,
            # The web and iPhone apps check /api/ready on this and say the data is unreachable.
            headers={'Retry-After': '5', 'Cache-Control': 'no-store', 'X-Anteroom-Reason': 'database_unavailable'},
        )

    @app.exception_handler(RequestValidationError)
    async def invalid_input(_request, _error):
        # Pydantic's default response echoes rejected values, including secret
        # fields and unknown extra keys. The hosted boundary never reflects them.
        return JSONResponse({'detail': 'Check the supplied values and try again'}, status_code=422)

    from anteroom.services.hosted_read_snapshots import SellerReadSnapshots
    app.state.seller_reads = SellerReadSnapshots()
    from anteroom.routes.hosted_drafts import router
    app.include_router(router)
    from anteroom.routes.internal_devices import router as internal_router
    app.include_router(internal_router)
    from anteroom.routes.hosted_workspace import router as workspace_router
    app.include_router(workspace_router)
    from anteroom.routes.hosted_photos import router as photo_router
    app.include_router(photo_router)
    from anteroom.routes.hosted_settings import router as settings_router, keys_router
    app.include_router(settings_router)
    app.include_router(keys_router)
    from anteroom.routes.seller_email_alerts import public_router as email_unsubscribe_router, router as seller_email_router
    app.include_router(seller_email_router)
    app.include_router(email_unsubscribe_router)
    from anteroom.routes.seller_push_notifications import router as seller_push_router
    app.include_router(seller_push_router)
    from anteroom.routes.hosted_tasks import router as task_router
    app.include_router(task_router)
    from anteroom.routes.mac_inference import router as mac_ai_router
    app.include_router(mac_ai_router)
    from anteroom.routes.hosted_attachments import router as attachment_router
    app.include_router(attachment_router)
    from anteroom.routes import analytics, bundles, home, mcp, sale_calendar, sales_ledger
    from anteroom.routes import business_expenses, plaid, stock_locations
    # Ahead of the shared routers: these whole-shop reads are kept per seller.
    for snapshot_router in (analytics.hosted_router, home.hosted_router, sales_ledger.hosted_router,
                            business_expenses.hosted_router):
        app.include_router(snapshot_router)
    for shared_router in (analytics.router, home.router, mcp.router, sale_calendar.router, sales_ledger.router,
                          business_expenses.router, plaid.router, stock_locations.router, bundles.router):
        app.include_router(shared_router)
    from anteroom.routes.photos import edit_router
    app.include_router(edit_router)
    from anteroom.routes.hosted_listing_videos import router as videos_router, upload_router as video_upload_router
    app.include_router(videos_router)
    app.include_router(video_upload_router)
    # Bulk listing reads photos not uploaded yet; a saved listing reads its photos from private storage.
    from anteroom.routes import measurements
    app.include_router(measurements.hosted_router)
    from anteroom.routes import listing_templates, listing_copies, similar_items, changelog, import_reviews
    app.include_router(listing_templates.router)
    app.include_router(listing_copies.router)
    app.include_router(similar_items.router)
    app.include_router(import_reviews.router)
    app.include_router(changelog.router)
    from anteroom.routes.hosted_prices import router as prices_router
    app.include_router(prices_router)
    from anteroom.routes.hosted_marketplace_accounts import router as accounts_router
    app.include_router(accounts_router)
    from anteroom.routes.hosted_marketplaces import router as marketplaces_router
    app.include_router(marketplaces_router)
    from anteroom.routes.hosted_direct_listing import router as direct_listing_router
    app.include_router(direct_listing_router)
    from anteroom.routes import listing_readiness as listing_readiness_route
    app.include_router(listing_readiness_route.router)
    from anteroom.routes import listing_sheet as listing_sheet_route
    app.include_router(listing_sheet_route.router)
    from anteroom.routes.hosted_browser_relay import (
        bridge_router,
        router as browser_relay_router,
        sessions_router,
    )
    app.include_router(browser_relay_router)
    app.include_router(bridge_router)
    app.include_router(sessions_router)
    from anteroom.routes.cloud_sessions import router as cloud_sessions_router
    app.include_router(cloud_sessions_router)
    from anteroom.routes import listing_promotions, promotion_automations
    app.include_router(listing_promotions.router)
    app.include_router(promotion_automations.router)
    # Chrome inventory import: reads in the seller's own Chrome, through their Anteroom tab.
    from anteroom.routes import chrome_import
    app.include_router(chrome_import.router)
    from anteroom.routes import assistant
    app.include_router(assistant.router)
    from anteroom.routes.hosted_automations import errors_router, router as automations_router
    app.include_router(automations_router)
    app.include_router(errors_router)
    from anteroom.routes.hosted_bulk_edit import router as bulk_edit_router
    app.include_router(bulk_edit_router)
    from anteroom.routes.hosted_account_import import router as account_import_router
    app.include_router(account_import_router)
    from anteroom.routes.hosted_bulk_delete import router as bulk_delete_router
    app.include_router(bulk_delete_router)
    from anteroom.routes.hosted_bulk_marketplace import router as bulk_marketplace_router
    app.include_router(bulk_marketplace_router)
    from anteroom.routes.hosted_account import router as account_router
    app.include_router(account_router)
    from anteroom.routes.operator_usage import router as operator_usage_router
    app.include_router(operator_usage_router)
    from anteroom.routes.hosted_listing_quality import router as listing_quality_router
    app.include_router(listing_quality_router)
    from anteroom.routes.subscriptions import operator_router as operator_plans_router, router as subscriptions_router
    app.include_router(subscriptions_router)
    app.include_router(operator_plans_router)
    from anteroom.routes.listings import apply_price_drop, preview_price_drop, stream_price_drop_comps
    from anteroom.services.hosted_limits import limit_seller_submissions
    app.add_api_route('/api/conversations/{conv_id}/price-drop/preview', preview_price_drop, methods=['POST'])
    app.add_api_route(
        '/api/conversations/{conv_id}/price-drop/comps',
        stream_price_drop_comps,
        methods=['POST'],
        dependencies=[Depends(limit_seller_submissions)],
    )
    app.add_api_route('/api/conversations/{conv_id}/price-drop', apply_price_drop, methods=['POST'])
    # Ready to list and scheduled publishing for one draft. The automation
    # scheduler publishes it only to the marketplaces the seller confirmed.
    from anteroom.routes.listings import (
        get_draft_schedule, schedule_draft_publish, set_draft_hold, set_draft_ready_to_list, unschedule_draft_publish,
    )
    from anteroom.routes.api_contract import SCHEDULE_REFUSED, DraftSchedule
    for method, path, handler in (('GET', '', get_draft_schedule), ('PUT', '/ready', set_draft_ready_to_list),
                                  ('PUT', '/hold', set_draft_hold),
                                  ('POST', '', schedule_draft_publish), ('DELETE', '', unschedule_draft_publish)):
        app.add_api_route('/api/conversations/{conv_id}/schedule' + path, handler, methods=[method],
                          response_model=DraftSchedule, responses=SCHEDULE_REFUSED)
    from anteroom.routes.catalog import categories as catalog_categories, choice_list, dropdown_options, search as catalog_search
    app.add_api_route('/api/catalog/choice-lists/{name}', choice_list, methods=['GET'])
    app.add_api_route('/api/catalog/dropdown-options', dropdown_options, methods=['GET'])
    app.add_api_route('/api/catalog/categories', catalog_categories, methods=['GET'])
    app.add_api_route('/api/catalog/search', catalog_search, methods=['GET'])
    from anteroom.routes.conversations import preview_copy, copy_conversation, copy_result, Conversation
    app.add_api_route('/api/conversations/{conv_id}/copy-preview', preview_copy, methods=['GET'])
    app.add_api_route('/api/conversations/{conv_id}/copy', copy_conversation, methods=['POST'], response_model=Conversation)
    app.add_api_route('/api/conversations/{conv_id}/copy-result/{request_id}', copy_result, methods=['GET'], response_model=Conversation)
    if web_dir is not None:
        app.mount("/assets", _HostedAssetFiles(directory=web_dir / "assets"), name="cloud-assets")

        @app.get("/", include_in_schema=False)
        @app.get(OAUTH_CONSENT_PATH, include_in_schema=False)
        def web_index():
            return _render_cloud_html(web_dir / "cloud.html")

        @app.get("/favicon.png", include_in_schema=False)
        def web_favicon():
            return FileResponse(web_dir / "favicon.png", media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})

        @app.get("/favicon.ico", include_in_schema=False)
        def web_favicon_ico():
            return FileResponse(web_dir / "favicon.ico", media_type="image/x-icon", headers={"Cache-Control": "public, max-age=3600"})

        @app.get("/apple-touch-icon.png", include_in_schema=False)
        def web_apple_touch_icon():
            return FileResponse(web_dir / "apple-touch-icon.png", media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})

        @app.get("/og-image.png", include_in_schema=False)
        def web_og_image():
            return FileResponse(web_dir / "og-image.png", media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})

        @app.get("/cross-listing", include_in_schema=False)
        def web_cross_listing():
            return FileResponse(web_dir / "cross-listing.html", media_type="text/html")

        @app.get("/compare", include_in_schema=False)
        def web_compare():
            return FileResponse(web_dir / "compare.html", media_type="text/html")

        @app.get("/mcp", include_in_schema=False)
        def web_mcp():
            return FileResponse(web_dir / "mcp.html", media_type="text/html")

        @app.get("/faq", include_in_schema=False)
        def web_faq():
            return FileResponse(web_dir / "faq.html", media_type="text/html")

        @app.get("/llms.txt", include_in_schema=False)
        def web_llms_txt():
            return FileResponse(web_dir / "llms.txt", media_type="text/plain; charset=utf-8", headers={"Cache-Control": "public, max-age=3600"})

        @app.get("/llms-full.txt", include_in_schema=False)
        def web_llms_full_txt():
            return FileResponse(web_dir / "llms-full.txt", media_type="text/plain; charset=utf-8", headers={"Cache-Control": "public, max-age=3600"})

        @app.get("/privacy", include_in_schema=False)
        def web_privacy():
            # Linked from the Chrome Web Store listing; reviewers have no session.
            return FileResponse(web_dir / "privacy.html", media_type="text/html")

        @app.get("/terms", include_in_schema=False)
        def web_terms():
            return FileResponse(web_dir / "terms.html", media_type="text/html")

        @app.get("/robots.txt", include_in_schema=False)
        def web_robots():
            return FileResponse(web_dir / "robots.txt", media_type="text/plain", headers={"Cache-Control": "public, max-age=3600"})

        @app.get("/sitemap.xml", include_in_schema=False)
        def web_sitemap():
            return FileResponse(web_dir / "sitemap.xml", media_type="application/xml", headers={"Cache-Control": "public, max-age=3600"})

    @app.get(mcp_oauth.METADATA_PATH, include_in_schema=False)
    @app.get(mcp_oauth.METADATA_PATH + mcp_oauth.MCP_PATH, include_in_schema=False)
    def mcp_resource_metadata(request: Request):
        # RFC 9728: tells an app which sign-in server issues tokens for /api/mcp.
        origin = mcp_oauth.public_origin(request.headers.get("host"))
        if origin is None:
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        return JSONResponse(
            mcp_oauth.resource_metadata(origin, app.state.session_verifier.issuer),
            headers={"Cache-Control": "public, max-age=3600"},
        )

    @app.get(GOOGLE_CONNECTED_APPS_PATH, include_in_schema=False)
    def google_connected_apps_verification():
        # Domain ownership challenge JSON for Google Connected Apps Platform.
        raw = os.environ.get("ANTEROOM_GOOGLE_CONNECTED_APPS_VERIFICATION", "").strip()
        if not raw:
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        try:
            payload = json.loads(raw)
        except ValueError:
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        if not isinstance(payload, dict):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        return JSONResponse(payload, headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/api/auth-config")
    def auth_config():
        # Public browser configuration (also in the web bundle): lets the Mac
        # app sign in to the same project when it moves its listings.
        return {"supabase_url": os.environ.get("SUPABASE_URL", ""),
                "publishable_key": os.environ.get("SUPABASE_PUBLISHABLE_KEY", "")}

    @app.get("/api/bridge-config")
    def bridge_config_route():
        from anteroom.services import bridge_config

        return JSONResponse(
            {"token": bridge_config.signed_token()},
            headers={"Cache-Control": "public, max-age=300"},
        )

    @app.get("/api/health")
    def health():
        from anteroom.services import task_signals
        worker = getattr(app.state, "background_worker", None)
        running = bool(app.state.background_worker_enabled and worker is not None and not worker.done())
        schedulers = getattr(app.state, "scheduler_status", {}) or {}
        failed_schedulers = sorted(
            name for name, info in schedulers.items()
            if not info.get("alive") and info.get("reason") != "stopped"
        )
        body = {
            "status": "ok", "version": app_version(), "service": "anteroom-hosted",
            "role": app.state.process_role, "background_worker": running,
            # Whether this process hears about queued tasks and progress, or reads on a timer meanwhile.
            "progress_listener": task_signals.health(),
            "schedulers": {name: bool(info.get("alive")) for name, info in sorted(schedulers.items())},
            "scheduler_degraded": bool(failed_schedulers),
            **({"failed_schedulers": failed_schedulers} if failed_schedulers else {}),
        }
        if app.state.background_worker_enabled and worker is not None and worker.done():
            # The draft loop died: fail the check while the process drains and exits
            # non-zero so Fly routes away immediately and restarts this Machine.
            return JSONResponse({**body, "status": "worker_stopped"}, status_code=503)
        # Keep HTTP 200 for non-liveness scheduler degradation: Fly's HTTP check stops
        # routing traffic on 503 without restarting the Machine, which would take the sole
        # web Machine offline. watch_scheduler already logs CRITICAL for operator alerts.
        return body

    # Reading the revision scripts takes a while; they never change in a running build.
    from functools import cache
    from anteroom.services.schema_migrations import head_revision
    built_revision = cache(head_revision)

    @app.get("/api/ready")
    def ready():
        """Whether this process can reach Postgres at the schema it was built for.

        Not the Fly routing check: with one machine, a database blip must not
        stop the proxy from routing anywhere. ``/api/health`` stays the
        liveness check until a second machine can take traffic. The deploy
        workflow checks this after the new version is live.
        """
        from anteroom.database import engine
        from anteroom.services.database_watch import readiness
        status, error = readiness(engine, built_revision)
        if error is not None:
            from anteroom.services.error_alerts import note_cause
            note_cause(error)
        if status != "ok":
            # Revisions are not echoed: this route needs no session.
            return JSONResponse({"status": status}, status_code=503, headers={"Cache-Control": "no-store"})
        return {"status": "ok"}

    @app.get("/api/account", response_model=AccountResponse)
    def account(request: Request):
        return JSONResponse(
            {"user_id": request.state.seller.user_id}, headers={"Cache-Control": "no-store"},
        )

    return app


app = create_app(web_dir=Path(os.environ["ANTEROOM_WEB_DIR"]) if os.environ.get("ANTEROOM_WEB_DIR") else None)
