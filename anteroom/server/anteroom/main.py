from __future__ import annotations

import asyncio
import logging
import math
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.middleware.gzip import GZipMiddleware

from anteroom.config import HOST, PORT, CORS_ORIGINS, frontend_dist_dir
from anteroom.database import init_db, SessionLocal
from anteroom.static_files import FrontendFiles
from anteroom.routes import health, conversations, photos, listings, jobs, settings, extension, chat, updates, desktop, listing_commands
from anteroom.routes import ad_spend, analytics, etsy, assistant, attachments, backups, catalog, changelog, marketplace_accounts, measurements, sale_calendar, vendoo_api
from anteroom.routes import stock_locations
from anteroom.version import app_version
from anteroom.services.local_requests import LocalRequestMiddleware
from anteroom.services.request_timing import RequestTimingMiddleware
from anteroom.services.item_events import ClientSurfaceMiddleware
from anteroom.routes import marketplace_listings, marketplace_schemas, native_marketplaces
from anteroom.routes import listing_readiness as listing_readiness_route
from anteroom.routes import listing_sheet as listing_sheet_route
from anteroom.routes import ebay_offers, listing_promotions, promotion_automations
from anteroom.routes import account_move, ebay
from anteroom.routes import chrome_import, import_reviews, similar_items
from anteroom.routes import plaid
from anteroom.routes import ai_keys, business_expenses, sales_ledger, bulk_delete, bulk_edit, bulk_marketplace, listing_copies, listing_templates, bundles
from anteroom.routes import automations as automations_route
from anteroom.routes.error_reports import router as error_reports_router
from anteroom.routes import errors as errors_route
from anteroom.routes import listing_videos
from anteroom.routes import home as home_route
from anteroom.routes import mcp as mcp_route


log = logging.getLogger("anteroom")


@asynccontextmanager
async def lifespan(app: FastAPI):
    from anteroom.services.background_loop import give_threads

    give_threads(asyncio.get_running_loop())
    from anteroom import sandbox

    # Sandbox mode keeps everything on this machine: no timers that crawl
    # suppliers, fill categories with a model, run automations or talk to
    # marketplaces and the relay.
    offline = sandbox.enabled()
    if offline:
        sandbox.install()
    from anteroom.services.error_log import install as install_error_log

    install_error_log()
    from anteroom.services import ebay_hosts, tailscale_serve

    # Validate ANTEROOM_EBAY_ENV unconditionally at startup (fail closed on unknown values).
    ebay_hosts.ebay_env()
    if not offline:
        await ebay_hosts.verify_relay_environment()
        await asyncio.to_thread(tailscale_serve.status)
    init_db()
    try:
        from anteroom.services.keychain import warm_keychain
        warm_keychain()
    except Exception as exc:
        log.warning("Could not warm keychain (%s)", type(exc).__name__)
    try:
        from anteroom.services.category_tree_seed import ensure_seeded_category_trees
        ensure_seeded_category_trees()
    except Exception as exc:
        log.warning("Could not seed category trees (%s)", type(exc).__name__)
    try:
        from anteroom.services.chrome_bridge import install_bundled_extension
        install_bundled_extension()
    except Exception as exc:
        log.warning("Could not install bundled extension (%s)", type(exc).__name__)
    try:
        from anteroom.services.backups import start_snapshot_timer
        start_snapshot_timer()
    except Exception as exc:
        log.warning("Could not start snapshot timer (%s)", type(exc).__name__)
    try:
        from anteroom.services.job_watchdog import start_job_watchdog
        start_job_watchdog()
    except Exception as exc:
        log.warning("Could not start job watchdog (%s)", type(exc).__name__)
    try:
        from anteroom.services.native_field_fill import start_category_fills
        if not offline:
            start_category_fills()
    except Exception as exc:
        log.warning("Could not start category fills (%s)", type(exc).__name__)
    try:
        from anteroom.services.automation_scheduler import start_automation_scheduler
        if not offline:
            start_automation_scheduler()
    except Exception as exc:
        log.warning("Could not start automation scheduler (%s)", type(exc).__name__)
    try:
        from anteroom.services.maintenance import prune_event_bloat
        import threading

        def _prune_event_bloat() -> None:
            try:
                with SessionLocal() as db:
                    pruned = prune_event_bloat(db)
                if pruned["deleted"]:
                    log.info(
                        "Pruned %s job event(s) nothing reads", pruned["deleted"]
                    )
            except Exception as exc:
                log.warning("Could not prune job events (%s)", type(exc).__name__)

        threading.Thread(target=_prune_event_bloat, name="prune-job-events", daemon=True).start()
    except Exception as exc:
        log.warning("Could not start job event pruning (%s)", type(exc).__name__)
    try:
        from anteroom.services.marketplace_accounts import start_listening
        if not offline:
            start_listening()
    except Exception as exc:
        log.warning("Could not start marketplace account listener (%s)", type(exc).__name__)
    try:
        from anteroom.services.chrome_sales import start_chrome_sales
        if not offline:
            start_chrome_sales()
    except Exception as exc:
        log.warning("Could not start Chrome sales (%s)", type(exc).__name__)
    from anteroom.providers import claude_sessions
    from anteroom.services import shared_http

    from anteroom.services import ebay_offers as offer_service
    if not offline:
        offer_service.start()
    from anteroom.services.ebay_actions import recover as recover_ebay_actions
    with SessionLocal() as db:
        recover_ebay_actions(db)
        from anteroom.services.listing_promotions import mark_interrupted as recover_promotions

        # A share or offer that was sending when Anteroom stopped is unknown, never resent.
        recover_promotions(db)
    from anteroom.services import promotion_automations as promotion_automation_service
    if not offline:
        promotion_automation_service.start()

    claude_sessions.keep_warm_on_this_loop()
    shared_http.keep_connection_on_this_loop()
    from anteroom.database import engine as local_engine
    from anteroom.services import plaid_expenses, sourcing_catalog
    from anteroom.services.plaid_client import PlaidClient

    plaid_timer = asyncio.create_task(plaid_expenses.serve()) if not offline and PlaidClient.configured() else None
    sourcing_timer = asyncio.create_task(sourcing_catalog.serve(local_engine)) if not offline else None
    try:
        yield
    finally:
        for timer in (plaid_timer, sourcing_timer):
            if timer:
                timer.cancel()
        active_timers = [t for t in (plaid_timer, sourcing_timer) if t]
        if active_timers:
            await asyncio.gather(*active_timers, return_exceptions=True)
        try:
            await offer_service.stop()
        except Exception as exc:
            log.warning("Could not run offer_service.stop (%s)", type(exc).__name__)
        try:
            await promotion_automation_service.stop()
        except Exception as exc:
            log.warning("Could not run promotion_automation_service.stop (%s)", type(exc).__name__)
        try:
            await claude_sessions.close_warm_processes()
        except Exception as exc:
            log.warning("Could not run claude_sessions.close_warm_processes (%s)", type(exc).__name__)
        try:
            await shared_http.close_connection()
        except Exception as exc:
            log.warning("Could not run shared_http.close_connection (%s)", type(exc).__name__)
        try:
            from anteroom.services.relay_client import stop_stream
            stop_stream()
        except Exception as exc:
            log.warning("Could not stop relay stream (%s)", type(exc).__name__)
        try:
            from anteroom.services.backups import stop_snapshot_timer
            stop_snapshot_timer()
        except Exception as exc:
            log.warning("Could not stop snapshot timer (%s)", type(exc).__name__)
        try:
            from anteroom.services.job_watchdog import stop_job_watchdog
            stop_job_watchdog()
        except Exception as exc:
            log.warning("Could not stop job watchdog (%s)", type(exc).__name__)
        try:
            from anteroom.services.automation_scheduler import stop_automation_scheduler
            stop_automation_scheduler()
        except Exception as exc:
            log.warning("Could not stop automation scheduler (%s)", type(exc).__name__)
        try:
            from anteroom.services.chrome_sales import stop_chrome_sales
            stop_chrome_sales()
        except Exception as exc:
            log.warning("Could not stop Chrome sales (%s)", type(exc).__name__)
        # Last thing before the process goes: pruning frees pages inside the file,
        # and only VACUUM hands them back to the disk. Nobody is waiting on it here.
        try:
            from anteroom.services.maintenance import vacuum_database
            vacuum_database()
        except Exception as exc:
            log.warning("Could not vacuum the database: %s", exc)


app = FastAPI(
    title="Anteroom",
    version=app_version(),
    description="Local web app for generating and listing marketplace items",
    lifespan=lifespan,
)


def _sanitize_validation_value(value):
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {key: _sanitize_validation_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_sanitize_validation_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_sanitize_validation_value(item) for item in value)
    return value


@app.exception_handler(RequestValidationError)
async def _handle_request_validation_error(_request, exc: RequestValidationError):
    # Starlette's JSONResponse rejects non-finite floats (NaN/Infinity) that
    # Pydantic can echo inside error inputs, turning bad input into a 500.
    detail = jsonable_encoder(_sanitize_validation_value(exc.errors()))
    return JSONResponse({"detail": detail}, status_code=422)

class _SandboxMiddleware:
    """In sandbox mode, refuse anything that would change a live listing or leave the machine."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            from anteroom import sandbox

            reason = sandbox.enabled() and sandbox.refusal(scope.get("method") or "GET", scope.get("path") or "")
            if reason and scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008, "reason": reason})
                return
            if reason:
                await JSONResponse({"detail": reason}, status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


app.add_middleware(_SandboxMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Content-Type"],
)
# The inventory and the bundle are each around a megabyte of text, and over
# Tailscale a phone pulls them across a mobile connection.
# Live event streams and photos are left alone by the middleware's defaults.
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(LocalRequestMiddleware)
app.add_middleware(ClientSurfaceMiddleware)
app.add_middleware(RequestTimingMiddleware)

app.include_router(health.router)
app.include_router(account_move.router)
app.include_router(marketplace_accounts.router)
app.include_router(ebay_offers.router)
app.include_router(listing_promotions.router)
app.include_router(promotion_automations.router)
app.include_router(ebay.router)
app.include_router(native_marketplaces.router)
app.include_router(listing_readiness_route.router)
app.include_router(listing_sheet_route.router)
app.include_router(marketplace_schemas.router)
app.include_router(marketplace_listings.router)
app.include_router(conversations.router)
app.include_router(listing_commands.router)
app.include_router(photos.router)
app.include_router(listing_videos.router)
app.include_router(measurements.router)
app.include_router(listings.router)
app.include_router(jobs.router)
app.include_router(ai_keys.router)
app.include_router(settings.router)
app.include_router(extension.router)
app.include_router(chat.router)
app.include_router(catalog.router)
app.include_router(analytics.router)
app.include_router(sales_ledger.router)
app.include_router(bundles.router)
app.include_router(business_expenses.router)
app.include_router(plaid.router)
app.include_router(bulk_edit.router)
app.include_router(bulk_marketplace.router)
app.include_router(bulk_delete.router)
app.include_router(listing_copies.router)
app.include_router(listing_templates.router)
app.include_router(etsy.router)
app.include_router(chrome_import.router)
app.include_router(import_reviews.router)
app.include_router(similar_items.router)
app.include_router(stock_locations.router)
app.include_router(sale_calendar.router)
app.include_router(ad_spend.router)
app.include_router(assistant.router)
app.include_router(automations_route.router)
app.include_router(errors_route.router)
app.include_router(attachments.router)
app.include_router(vendoo_api.router)
app.include_router(backups.router)
app.include_router(updates.router)
app.include_router(changelog.router)
app.include_router(desktop.router)
app.include_router(error_reports_router)
app.include_router(home_route.router)
app.include_router(mcp_route.router)

dist_dir = frontend_dist_dir()
if dist_dir.exists():
    app.mount("/", FrontendFiles(directory=str(dist_dir), html=True), name="static")


def main():
    import uvicorn
    uvicorn.run(
        "anteroom.main:app",
        host=HOST,
        port=PORT,
        reload=os.environ.get("ANTEROOM_DEV", "") == "1",
    )


if __name__ == "__main__":
    main()
