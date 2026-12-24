"""Streamable HTTP MCP endpoint (``/api/mcp``) for Hosted and Desktop Anteroom.

On hosted ``myanteroom.com``, ``SellerSessionMiddleware`` authenticates the
caller (via seller-scoped ``arm_`` personal access token or seller session JWT)
and binds PostgreSQL RLS before this router runs.

On local Mac desktop, loopback requests work directly, and if an
``Authorization: Bearer`` token is supplied it is verified against the seller's
local MCP access tokens.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from threading import Event
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import event

from anteroom import config
from anteroom.database import in_worker_session
from anteroom.routes import mcp_photo_uploads
from anteroom.services import (
    mcp_audit,
    mcp_catalog_tools,
    mcp_feedback_tools,
    mcp_generation_tools,
    mcp_http,
    mcp_import_match_tools,
    mcp_limits,
    mcp_marketplace_tools,
    mcp_oauth,
    mcp_photo_tools,
    mcp_reading_tools,
    mcp_sourcing_tools,
    mcp_tokens,
)
from anteroom.services.hosted_limits import limit_seller_submissions, read_bounded_body
from anteroom.services.local_requests import came_through_tailnet, origin_allowed

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/mcp", tags=["mcp"])
router.include_router(mcp_photo_uploads.router)

_MAX_MCP_BODY_BYTES = 2 * 1024 * 1024
_MCP_RPC_TIMEOUT_SECONDS = 30.0
_MCP_STORAGE_CLEANUP_TIMEOUT_SECONDS = 15.0
# Time kept at the end of a call to send its reply after marketplace work stops waiting.
_MCP_REPLY_MARGIN_SECONDS = 2.0
_active_calls: set[asyncio.Task] = set()


def _finish_call(worker: asyncio.Task) -> None:
    _active_calls.discard(worker)
    if not worker.cancelled():
        worker.exception()


def _client_key(request: Request, *, is_hosted: bool = False) -> str:
    if is_hosted:
        forwarded = (request.headers.get("fly-client-ip") or "").strip()
        if forwarded:
            return forwarded
    return request.client.host if request.client and request.client.host else "unknown"


def _extract_bearer(request: Request) -> str | None:
    auth = request.headers.get("authorization")
    if not auth:
        return None
    scheme, _, token = auth.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return ""
    return token.strip()


def _wants_sse_only(accept_header: str) -> bool:
    lowered = (accept_header or "").lower()
    return "text/event-stream" in lowered and "application/json" not in lowered and "*/*" not in lowered


def _is_json_content_type(content_type: str | None) -> bool:
    if not content_type:
        return False
    return content_type.split(";", 1)[0].strip().lower() == "application/json"


def _authenticate_desktop_bearer(db, bearer_token: str, client_key: str) -> str:
    """Verify a desktop MCP bearer token, recording auth failure and raising 401 if invalid."""
    if not bearer_token:
        mcp_tokens.record_auth_failure(client_key)
        raise HTTPException(401, "Invalid bearer token")
    verified = mcp_tokens.authenticate_token(db.get_bind(), bearer_token, hosted=False)
    if verified is None:
        mcp_tokens.record_auth_failure(client_key)
        raise HTTPException(401, "Invalid or revoked MCP access token")
    return verified.token_id


def _run_mcp_call(
    db,
    payload: Any,
    *,
    is_hosted: bool,
    seller_id: str | None = None,
    hosted_token_id: str | None,
    oauth_client_id: str | None = None,
    bearer_token: str | None,
    client_key: str,
    session_id: str | None,
    protocol_version: str | None,
    deferred_deletes: list[str],
    expired: Callable[[], bool],
    post_auth_rate_limit: Callable[[], int | None] | None = None,
    audit_tracker: mcp_audit.AuditTracker | None = None,
) -> tuple[Any | None, int, dict[str, str]]:
    if expired():
        raise TimeoutError

    def refuse_late_commit(_session) -> None:
        # The client was already told this call timed out: a change still in
        # progress must not be saved behind its back, or a retry doubles it.
        if expired():
            raise TimeoutError

    event.listen(db, "before_commit", refuse_late_commit)
    # A commit flushes after before_commit, and a flush can wait on a locked
    # database. Check again once the writes are flushed, just before COMMIT.
    event.listen(db, "after_flush", lambda session, _context: refuse_late_commit(session))
    token_id = hosted_token_id
    if not is_hosted and bearer_token is not None:
        token_id = _authenticate_desktop_bearer(db, bearer_token, client_key)
        if post_auth_rate_limit is not None:
            retry_after = post_auth_rate_limit()
            if retry_after is not None:
                raise HTTPException(
                    429,
                    "Too many MCP requests in a short time. Try again shortly.",
                    headers={"Retry-After": str(retry_after), "Cache-Control": "no-store"},
                )
    # Read fresh on every request, so a change in Settings applies to the next call.
    # A seller session, or loopback on the Mac without a token, reaches every tool.
    if oauth_client_id is not None:
        # An app connected by signing in: what the seller lets it reach, read fresh.
        permissions = mcp_oauth.permissions_for(db, oauth_client_id)
        if permissions is None:
            raise HTTPException(
                403,
                "This app is not approved in Anteroom or was disconnected in Settings. "
                "Connect it again from the app to allow access.",
            )
    else:
        permissions = mcp_tokens.permissions_for(db, token_id) if token_id is not None else None
    agent = mcp_marketplace_tools.agent_label(db, token_id=token_id, oauth_client_id=oauth_client_id)
    agent_ref = mcp_marketplace_tools.agent_ref(token_id=token_id, oauth_client_id=oauth_client_id)
    audit_context = mcp_audit.build_context(
        hosted=is_hosted,
        seller_id=seller_id,
        token_id=token_id,
        oauth_client_id=oauth_client_id,
        caller_label=agent,
    )
    if audit_tracker is not None:
        audit_tracker.set_resolved(audit_context, permissions)
    return mcp_http.handle_rpc_payload(
        db,
        payload,
        session_id=session_id,
        protocol_version=protocol_version,
        bearer_token=bearer_token,
        permissions=permissions,
        deferred_deletes=deferred_deletes,
        expired=expired,
        agent=agent,
        agent_ref=agent_ref,
        hosted=is_hosted,
        audit_tracker=audit_tracker,
    )


def _is_hosted_request(request: Request) -> bool:
    return getattr(request.state, "seller", None) is not None or hasattr(request.app.state, "session_verifier")


def _canonical_origin(url: str) -> str | None:
    """Return canonical ``scheme://host[:port]`` for an http(s) URL, or None if invalid."""
    value = (url or "").strip()
    if not value or value.lower() == "null":
        return None
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        return None
    if not parsed.hostname or parsed.username or parsed.password or port == 0:
        return None
    host = parsed.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    default_port = 443 if scheme == "https" else 80
    if port is None or port == default_port:
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def _allowed_hosted_origins() -> frozenset[str]:
    canonical = _canonical_origin(config.HOSTED_URL)
    return frozenset({canonical}) if canonical else frozenset()


def _origin_is_allowed(raw_origin: str, *, is_hosted: bool) -> bool:
    """Validate a single incoming HTTP Origin header against the active allowlist."""
    if not raw_origin or raw_origin != raw_origin.strip() or raw_origin.lower() == "null":
        return False
    try:
        parsed = urlsplit(raw_origin)
        port = parsed.port
    except ValueError:
        return False
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.path != ""
        or parsed.query != ""
        or parsed.fragment != ""
        or port == 0
    ):
        return False
    canonical = _canonical_origin(raw_origin)
    if canonical is None:
        return False
    if is_hosted:
        return canonical in _allowed_hosted_origins()
    # On desktop, allow local Anteroom UI origins (and active Tailscale Serve private origin),
    # never Chrome extensions or external websites.
    return origin_allowed(canonical, extension=False)


def _origin_headers(request: Request) -> list[str]:
    headers = request.headers
    if hasattr(headers, "getlist"):
        return headers.getlist("origin")
    return [value for key, value in headers.items() if key.lower() == "origin"]


def _reject_disallowed_origin(request: Request, *, is_hosted: bool) -> JSONResponse | None:
    """Enforce MCP Streamable HTTP Origin validation when an Origin header is present."""
    origins = _origin_headers(request)
    if not origins:
        return None
    if len(origins) != 1 or not _origin_is_allowed(origins[0], is_hosted=is_hosted):
        return JSONResponse(
            {"detail": "Origin is not allowed for /api/mcp."},
            status_code=403,
            headers={"Cache-Control": "no-store"},
        )
    return None


@router.post("")
async def mcp_post(request: Request):
    is_hosted = _is_hosted_request(request)
    if rejected := _reject_disallowed_origin(request, is_hosted=is_hosted):
        return rejected
    seller_obj = getattr(request.state, "seller", None) if is_hosted else None
    seller_id = getattr(seller_obj, "user_id", None) if seller_obj is not None else None
    hosted_token_id = getattr(request.state, "mcp_token_id", None) if is_hosted else None
    oauth_client_id = getattr(request.state, "mcp_oauth_client_id", None) if is_hosted else None
    bearer = _extract_bearer(request)
    client_key = _client_key(request, is_hosted=is_hosted)
    if not is_hosted and bearer is None and came_through_tailnet(request.headers):
        # Only the Mac itself reaches every tool without a token. An agent on
        # another tailnet device is held to the token the seller gave it.
        return JSONResponse(
            {"detail": "Use an MCP access token from Settings → Agents to reach Anteroom over Tailscale."},
            status_code=401,
            headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"},
        )
    if not is_hosted and bearer is not None and mcp_tokens.is_auth_rate_limited(client_key):
        return JSONResponse(
            {"detail": "Too many failed authentication attempts. Try again shortly."},
            status_code=429,
            headers={"Retry-After": "60", "Cache-Control": "no-store"},
        )

    if not _is_json_content_type(request.headers.get("content-type")):
        return JSONResponse(
            {"detail": "Content-Type must be application/json."},
            status_code=415,
            headers={"Cache-Control": "no-store"},
        )

    raw_body = await read_bounded_body(
        request,
        _MAX_MCP_BODY_BYTES,
        too_large_detail="MCP request body is too large",
    )
    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else None
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JSONResponse(
            {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
            status_code=400,
            headers={"Cache-Control": "no-store"},
        )

    limiter = mcp_limits.limiter_for(request)
    seller_key = mcp_limits.seller_key_for(request, is_hosted=is_hosted)
    defer_rate_limit_until_desktop_auth = not is_hosted and bearer is not None
    if not defer_rate_limit_until_desktop_auth:
        retry_after = limiter.check_rate_limits(seller_key, payload)
        if retry_after is not None:
            return JSONResponse(
                {"detail": "Too many MCP requests in a short time. Try again shortly."},
                status_code=429,
                headers={"Retry-After": str(retry_after), "Cache-Control": "no-store"},
            )

    session_id = request.headers.get("mcp-session-id")
    protocol_version = request.headers.get("mcp-protocol-version")
    deferred_deletes: list[str] = []
    # Upload links a tool call makes point back at the server the client reached.
    mcp_photo_tools.request_origin.set(mcp_photo_tools.origin_for(request, hosted=is_hosted))
    if is_hosted:
        mcp_generation_tools.submission_limit.set(lambda: limit_seller_submissions(request))

    # A size-tag or measurement reading waits on a photo model, and video keyframe
    # sampling downloads/decodes a walkthrough clip: those calls get longer.
    call_timeout = max(
        mcp_reading_tools.call_timeout(payload, _MCP_RPC_TIMEOUT_SECONDS),
        mcp_sourcing_tools.call_timeout(payload, _MCP_RPC_TIMEOUT_SECONDS),
    )
    call_started = monotonic()
    audit_tracker = mcp_audit.AuditTracker(
        mcp_audit.build_context(
            hosted=is_hosted,
            seller_id=seller_id,
            token_id=hosted_token_id,
            oauth_client_id=oauth_client_id,
        )
    )
    deadline = call_started + call_timeout
    stopped = Event()

    def expired() -> bool:
        return stopped.is_set() or monotonic() >= deadline

    result: asyncio.Future[tuple[Any | None, int, dict[str, str]]] = asyncio.get_running_loop().create_future()

    async def run_and_cleanup():
        try:
            outcome = await in_worker_session(
                lambda db: _run_mcp_call(
                    db,
                    payload,
                    is_hosted=is_hosted,
                    seller_id=seller_id,
                    hosted_token_id=hosted_token_id,
                    oauth_client_id=oauth_client_id,
                    bearer_token=bearer,
                    client_key=client_key,
                    session_id=session_id,
                    protocol_version=protocol_version,
                    deferred_deletes=deferred_deletes,
                    expired=expired,
                    post_auth_rate_limit=(
                        (lambda: limiter.check_rate_limits(seller_key, payload))
                        if defer_rate_limit_until_desktop_auth
                        else None
                    ),
                    audit_tracker=audit_tracker,
                )
            )
            pending = mcp_http.pending_photos(outcome[0])
            if pending:
                # Photo bytes come from Storage: read them after the session is closed,
                # leaving a moment to send the reply before the call's deadline.
                await asyncio.to_thread(mcp_http.load_pending_photos, pending, deadline=deadline - 1.0)
            sourcing_media = mcp_sourcing_tools.pending_lot_media(outcome[0])
            if sourcing_media:
                # Sourcing lot photos/videos come from public supplier CDNs: fetch after the session closes.
                await mcp_sourcing_tools.finish_lot_media(
                    sourcing_media, deadline=deadline - _MCP_REPLY_MARGIN_SECONDS,
                )
            links = mcp_import_match_tools.pending_links(outcome[0])
            if links:
                # Confirming an import match reads the marketplace: only once the session is closed.
                await mcp_import_match_tools.finish_pending_links(links, deadline=deadline - _MCP_REPLY_MARGIN_SECONDS)
            actions = mcp_marketplace_tools.pending_actions(outcome[0])
            if actions:
                # Marketplace work waits on Chrome, a cloud session, eBay or Etsy: only now that
                # the session is closed. Work still running at the deadline keeps going.
                await mcp_marketplace_tools.run_pending(actions, deadline=deadline - _MCP_REPLY_MARGIN_SECONDS)
            feedback = mcp_feedback_tools.pending_deliveries(outcome[0])
            if feedback:
                # Email goes out after the session is closed, within the call's deadline.
                await mcp_feedback_tools.deliver_pending(feedback, deadline=deadline - _MCP_REPLY_MARGIN_SECONDS)
            uploads = mcp_photo_tools.pending_uploads(outcome[0])
            if uploads:
                # Photos sent to add_listing_photos are stored with the session closed, then saved.
                await mcp_photo_tools.finish_pending_uploads(uploads, expired=expired, request=request)
            crops = mcp_photo_tools.pending_crops(outcome[0])
            if crops:
                # Photo crops render with Storage and Pillow after the initial session is closed.
                await mcp_photo_tools.finish_pending_crops(
                    crops, expired=expired, deadline=deadline - _MCP_REPLY_MARGIN_SECONDS,
                )
            forms = mcp_catalog_tools.pending_form_reads(outcome[0])
            if forms:
                await mcp_catalog_tools.finish_form_reads(forms, deadline=deadline - _MCP_REPLY_MARGIN_SECONDS,
                                                          expired=expired)
            readings = mcp_reading_tools.pending_reads(outcome[0])
            if readings:
                # Photos are fetched and read by a photo model only once the session is closed.
                await mcp_reading_tools.finish_reads(
                    readings, deadline=deadline - _MCP_REPLY_MARGIN_SECONDS, request=request if is_hosted else None)
            for generation_result, spec in mcp_generation_tools.pending_generations(outcome[0]):
                # On the Mac each generation runs in this process; it keeps going after the call answers.
                await _start_generations(generation_result, spec, expired)
            audit_tracker.finalize_deferred()
            if not result.done():
                result.set_result(outcome)
        except Exception as exc:
            audit_tracker.finalize_deferred(failed=True)
            if not result.done():
                result.set_exception(exc)
        finally:
            try:
                # in_worker_session returns or raises after closing its session.
                if deferred_deletes:
                    try:
                        await asyncio.wait_for(
                            asyncio.to_thread(
                                mcp_http.delete_hosted_storage_keys,
                                deferred_deletes,
                                bearer_token=bearer,
                                deadline_seconds=_MCP_STORAGE_CLEANUP_TIMEOUT_SECONDS,
                                server_key=oauth_client_id is not None,
                            ),
                            timeout=_MCP_STORAGE_CLEANUP_TIMEOUT_SECONDS,
                        )
                    except Exception as exc:  # noqa: BLE001 - best-effort cleanup after DB commit
                        log.warning(
                            "MCP deferred photo cleanup failed (%s) for %d object(s)",
                            type(exc).__name__,
                            len(deferred_deletes),
                        )
            finally:
                release_slot()

    if not limiter.acquire_in_flight(seller_key):
        return JSONResponse(
            {"detail": "Too many concurrent MCP requests. Wait for one to finish and try again."},
            status_code=429,
            headers={"Retry-After": "1", "Cache-Control": "no-store"},
        )
    slot_released = False

    def release_slot() -> None:
        nonlocal slot_released
        if not slot_released:
            slot_released = True
            limiter.release_in_flight(seller_key)

    try:
        worker = asyncio.create_task(run_and_cleanup())
    except BaseException:
        release_slot()
        raise
    # Keep the task alive after the request returns, and consume detached exceptions.
    _active_calls.add(worker)
    worker.add_done_callback(_finish_call)
    try:
        body, status_code, extra_headers = await asyncio.wait_for(
            result, timeout=call_timeout,
        )
    except TimeoutError:
        audit_tracker.emit_timeouts(
            payload,
            duration_ms=int((monotonic() - call_started) * 1000),
            tool_allowed_fn=mcp_http._tool_allowed,
            known_tools=mcp_http.TOOL_PERMISSIONS,
        )
        return JSONResponse(
            {"jsonrpc": "2.0", "id": None, "error": {"code": -32000, "message": "MCP request timed out. Anything it had not saved by then was not saved."}},
            status_code=504,
            headers={"Cache-Control": "no-store"},
        )
    finally:
        stopped.set()

    await asyncio.shield(worker)
    headers = {"Cache-Control": "no-store", **extra_headers}
    if body is None:
        return Response(status_code=status_code, headers=headers)
    if _wants_sse_only(request.headers.get("accept", "")):
        event_payload = f"event: message\ndata: {json.dumps(body, default=str)}\n\n"
        return Response(
            content=event_payload,
            status_code=status_code,
            media_type="text/event-stream",
            headers=headers,
        )
    return JSONResponse(body, status_code=status_code, headers=headers)


async def _start_generations(result: dict, spec: dict, expired: Callable[[], bool]) -> None:
    """Start Generate for each draft, as the editor does, without waiting for it to finish.

    Once the call has run out of time it starts no more: the agent was told the
    call timed out, and a retry must not find drafts it never saw started.
    """
    from anteroom.routes.chat import generate_listing

    started: list[str] = []
    skipped: list[dict[str, str]] = []
    for conv_id in spec["ready"]:
        if expired():
            skipped.append({"conversation_id": conv_id,
                            "reason": "Not started: the call ran out of time. Ask for this draft again."})
            continue
        mcp_generation_tools.forget_mac_reads(conv_id)
        if spec.get("reads"):
            # Its photos are read first, in a task of its own that Stop cancels; it then
            # starts generation. The call does not wait for the reads.
            _start_reading_then_generating(conv_id, spec["reads"])
            started.append(conv_id)
            continue
        try:
            # The run is registered and keeps going; its stream is not followed here.
            await generate_listing(conv_id)
        except HTTPException as exc:
            skipped.append({"conversation_id": conv_id, "reason": str(exc.detail)})
        except Exception:  # noqa: BLE001 - one draft that cannot start must not stop the others
            logging.getLogger(__name__).exception("MCP generate_listings could not start %s", conv_id)
            skipped.append({"conversation_id": conv_id, "reason": "Generation did not start. Try Generate in Anteroom."})
        else:
            started.append(conv_id)
    mcp_generation_tools.finish(result, spec, started, skipped)


def _start_reading_then_generating(conv_id: str, reads: dict) -> None:
    from anteroom.services import activity
    from anteroom.services.streaming import spawn

    activity.track_task(conv_id, mcp_reading_tools.READING_LABEL, spawn(_read_then_generate(conv_id, reads)))


async def _read_then_generate(conv_id: str, reads: dict) -> None:
    """The reads an agent asked for, saved to Item Details, then Generate once they have settled."""
    from anteroom.routes.chat import generate_listing

    outcome: dict = {}
    try:
        outcome = await mcp_reading_tools.read_before_generating(
            conv_id, size_tag=bool(reads.get("size_tag")), measurements=bool(reads.get("measurements")),
            garment=reads.get("garment"))
        await generate_listing(conv_id)
    except asyncio.CancelledError:
        # Stop before its generation started: say so, rather than the run before it.
        mcp_generation_tools.record_mac_reads(conv_id, outcome, cancelled=True)
        raise
    except HTTPException as exc:
        mcp_generation_tools.record_mac_reads(conv_id, outcome, error=str(exc.detail))
    except Exception:  # noqa: BLE001 - recorded for get_listing; the reads stay saved
        logging.getLogger(__name__).exception("MCP generate_listings could not start %s after reading", conv_id)
        mcp_generation_tools.record_mac_reads(
            conv_id, outcome, error="Generation did not start after the reads. Try Generate in Anteroom.")
    else:
        # Tied to the run it just started, which reports its own progress from here.
        mcp_generation_tools.record_mac_reads(conv_id, outcome)


@router.get("")
def mcp_get(request: Request):
    """Streamable HTTP servers without unsolicited SSE streams return 405."""
    if rejected := _reject_disallowed_origin(request, is_hosted=_is_hosted_request(request)):
        return rejected
    return Response(status_code=405, headers={"Allow": "POST, DELETE", "Cache-Control": "no-store"})


@router.delete("")
def mcp_delete(request: Request):
    """Acknowledge MCP session termination."""
    if rejected := _reject_disallowed_origin(request, is_hosted=_is_hosted_request(request)):
        return rejected
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
