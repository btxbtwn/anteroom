"""Seller-confirmed direct listings on eBay, Etsy, Poshmark, Mercari and Depop.

List is one seller-confirmed step. It runs as one background job that holds
its marketplace's slot from the first write to the last answer: saving the
marketplace's own draft (Mercari, Depop, Etsy) and publishing it are steps of
the same job, so no other action on that marketplace can start between them,
and a job whose Chrome reply is late keeps the slot until Chrome reports what it did.

What Anteroom knows lives in ``marketplace_listings`` (one row per item and
marketplace). Nothing here retries a write on its own. A reply that never came
leaves the record ``unknown``; Check reads the marketplace (never writes) and
runs by itself after a lost reply, on startup and when Chrome reconnects.
Reset is the seller saying they looked themselves.

Update writes the saved revision onto the listing already live, on every
marketplace here, after one seller confirmation. It never publishes a draft,
relists or creates a second listing; each marketplace's answer is checked by
reading the listing back.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import copy
import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import urlparse

from fastapi import HTTPException
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy.orm import Session

from anteroom.database import in_worker_session
from anteroom.domain.marketplaces import DIRECT_MARKETPLACES, DirectMarketplace, MARKETPLACE_DISPLAY_NAMES
from anteroom.models.marketplace_listing import BUSY_STATES, LIVE_STATES, UNSETTLED_STATES
from anteroom.repositories.marketplace_listings import ActiveListingConflictError, MarketplaceListingRepo
from anteroom.repositories.queries import ConversationRepo, JobRepo, ListingRepo
from anteroom.services import browser_bridge, direct_preflight, etsy_listings, listing_readiness, marketplace_media
from anteroom.services.api_job_lock import (
    claim_api_job, job_cancel_requested, job_is_live, live_job_ids, release_api_job, request_job_cancel, start_gate,
)
from anteroom.services.chrome_listing import poshmark_fractional_price_error
from anteroom.services.ebay_listing_promotion import PromotionMode
from anteroom.services.listing_result import ERROR_CODES, ListingProblem, failure, scrub
from anteroom.services.seller_overrides import price_for, quantity_for
log = logging.getLogger("anteroom.native_marketplaces")


# Why a refusal happened, when the app acts on it: a busy marketplace means the
# seller's confirmed action waits its turn instead of failing.
BUSY = "marketplace_busy"


class NativeMarketplaceError(RuntimeError):
    def __init__(self, status_code: int, detail: str, *, reason: str | None = None):
        super().__init__(detail)
        self.status_code = status_code
        self.reason = reason


Marketplace = DirectMarketplace
API_MARKETPLACES = frozenset({"ebay", "etsy"})
DRAFT_MARKETPLACES = frozenset(DIRECT_MARKETPLACES)
NAMES: dict[str, str] = {str(key): label for key, label in MARKETPLACE_DISPLAY_NAMES.items()}
UNKNOWN = "Anteroom could not confirm what happened. Check the result before trying again."
# How long Chrome has to answer one step, and how long a job then keeps the
# slot waiting for Chrome to report what it did before giving up as unknown.
EXECUTE_TIMEOUT_S = 270
SETTLE_DEADLINE_S = 8 * 60
SETTLE_POLL_S = 10.0
STEP_STATE = {"save_draft": "saving", "publish": "publishing", "list": "publishing", "update": "updating"}
STEP_LABEL = {"save_draft": "Saving the listing", "publish": "Publishing", "list": "Listing", "update": "Updating the live listing",
              "waiting": "Waiting for Chrome to confirm", "checking": "Checking the result"}
PROGRESS_EVENT = "native_progress"
# How often a waiting step looks for the seller's Cancel.
CANCEL_POLL_S = 1.0


def step_label(current_step: str) -> str | None:
    """A direct job's step as the seller reads it, e.g. "Poshmark: Listing…"; None for other jobs."""
    if not current_step.startswith("native_"):
        return None
    _, marketplace, step = (current_step.split("_", 2) + ["", ""])[:3]
    return f"{NAMES.get(marketplace, marketplace)}: {STEP_LABEL.get(step, 'Working')}…"


def is_direct_action(current_step: str) -> bool:
    """A direct marketplace job. It holds only its own marketplace, never the listing."""
    return any(current_step.startswith(f"native_{name}_") for name in NAMES)


class EtsyPackage(BaseModel):
    item_weight: float = Field(allow_inf_nan=False)
    item_length: float = Field(allow_inf_nan=False)
    item_width: float = Field(allow_inf_nan=False)
    item_height: float = Field(allow_inf_nan=False)
    item_weight_unit: str
    item_dimensions_unit: str


class ListRequest(BaseModel):
    revision_id: str
    confirm: StrictBool = False
    confirmed_ebay_ad_rate: str | None = None
    shipping_profile_id: str | None = None
    readiness_state_id: str | None = None
    return_policy_id: str | None = None
    etsy_package: EtsyPackage | None = None


class CheckRequest(BaseModel):
    draft_url: str | None = None


def _launch(coro) -> None:
    from anteroom.services.streaming import spawn

    spawn(coro)


def _conversation(db: Session, conv_id: str):
    conv = ConversationRepo(db).get(conv_id)
    if not conv:
        raise NativeMarketplaceError(404, "Conversation not found")
    return conv


def _record(
    db: Session,
    conv_id: str,
    marketplace: str,
    *,
    connection_id: str | None = None,
    job_id: str | None = None,
) -> dict:
    return MarketplaceListingRepo(db).get(conv_id, marketplace, connection_id=connection_id, job_id=job_id)


def _store(
    db: Session,
    conv_id: str,
    marketplace: str,
    values: dict,
    connection_id: str | None = None,
    job_id: str | None = None,
    *,
    resolve_active: bool = False,
) -> dict:
    conn_id = connection_id if connection_id is not None else values.get("connection_id")
    if resolve_active and conn_id is None and marketplace in {"ebay", "etsy"}:
        from anteroom.services import marketplace_connections

        conn_id = marketplace_connections.active_connection_id(db, marketplace)
    repo = MarketplaceListingRepo(db)
    previous_state = (repo.get(conv_id, marketplace) or {}).get("state")
    try:
        saved = repo.save(
            conv_id,
            marketplace,
            values,
            connection_id=conn_id,
            job_id=job_id,
            resolve_active_connection=resolve_active,
            commit=False,
        )
    except ActiveListingConflictError as exc:
        raise NativeMarketplaceError(409, str(exc)) from None
    if saved.get("state") != previous_state or values.get("state") is not None:
        from anteroom.services import item_events

        item_events.record_event(
            db,
            conv_id,
            "marketplace_state_changed",
            connection_id=saved.get("connection_id") or conn_id,
            marketplace=marketplace,
            job_id=job_id or saved.get("job_id"),
            payload={
                "state": saved.get("state"),
                "previous_state": previous_state,
                "listing_id": saved.get("listing_id") or saved.get("ebay_listing_id"),
            },
        )
    db.commit()
    if saved.get("state") in LIVE_STATES:
        from anteroom.services.draft_scheduling import reconcile_schedule_after_publish

        reconcile_schedule_after_publish(db, conv_id)
    return saved


_CLEARED_ERROR = {"error": None, "error_code": None, "error_fields": None, "marketplace_message": None, "retry_after": None}


def _running(db: Session, record: dict) -> bool:
    return bool(record.get("job_id")) and job_is_live(db, record["job_id"])


# Listing steps that may run beside a listing step on another marketplace.
SIDE_BY_SIDE_STEPS = frozenset(STEP_STATE) | {"check"}


def blocking_job(repo: JobRepo, marketplace: str | None):
    """The active job that stops a new action on ``marketplace``, if any.

    Listing actions on different marketplaces run side by side; one
    marketplace runs one action at a time. Delists still have Chrome to
    themselves. With no marketplace, only those exclusive jobs
    count.
    """
    from types import SimpleNamespace

    from anteroom.services.listing_promotions import has_active_account_send

    for job in repo.get_active():
        step = str(job.current_step or "")
        other = next((name for name in NAMES if step.startswith(f"native_{name}_")), None)
        if other is None or other == marketplace or step.removeprefix(f"native_{other}_") not in SIDE_BY_SIDE_STEPS:
            return job
    if has_active_account_send(repo.db):
        return SimpleNamespace(current_step="listing_promotion")
    return None


def _busy_message(job, marketplace: str) -> str:
    if str(job.current_step or "").startswith(f"native_{marketplace}_"):
        return f"Another {NAMES[marketplace]} action is running. Wait for it to finish."
    return "Another automation job is running. Wait for it to finish."


def running_marketplace(db: Session, conv_id: str) -> str | None:
    """The marketplace a direct action is running on for this item, if any."""
    records = MarketplaceListingRepo(db).for_conversation(conv_id)
    running = live_job_ids(db, (record["job_id"] for record in records.values() if record.get("job_id")))
    for marketplace, record in records.items():
        if record.get("job_id") in running:
            return NAMES.get(marketplace, marketplace)
    return None


def status(conv_id: str, db: Session, *, conv=None, records: dict | None = None) -> dict:
    """Each marketplace's record, with what a running action is doing now and who asked for it.

    ``requested_by`` names the agent that started a running action (``mcp:<name>``); None for the seller's own.
    """
    from anteroom.models.job import Job

    if conv is None:
        _conversation(db, conv_id)
    if records is None:
        records = MarketplaceListingRepo(db).for_conversation(conv_id)
    repo = JobRepo(db)
    running = live_job_ids(db, (record["job_id"] for record in records.values() if record.get("job_id")))
    for marketplace, record in records.items():
        record["running"] = bool(record.get("job_id")) and record["job_id"] in running
        if record.get("state") in UNSETTLED_STATES and not record["running"]:
            from anteroom.services import cloud_sessions
            from anteroom.services.extension_connection import current_extension

            needs_chrome = marketplace not in API_MARKETPLACES and record.get("executor") != "cloud"
            event = repo.latest_event(record["job_id"], "native_result") if marketplace == "depop" and record.get("job_id") else None
            candidates = (event.payload or {}).get("candidates") if event else None
            if candidates:
                record.update(verification="needs_review", candidates=candidates)
            elif record.get("executor") == "cloud" and not cloud_sessions.has_active_session(marketplace, db):
                record["verification"] = "reconnect"
            elif needs_chrome and not current_extension().connected:
                record["verification"] = "waiting_for_chrome"
            elif not record.get("job_id") or _auto_check_delay(db, conv_id, marketplace, record["job_id"]) is None:
                record["verification"] = "needs_review"
            else:
                record["verification"] = "checking"
        if record["running"]:
            event = repo.latest_event(record["job_id"], PROGRESS_EVENT)
            record["progress"] = event.payload if event else None
            record["requested_by"] = db.query(Job.requested_by).filter(Job.id == record["job_id"]).scalar()
    return records


# --- marketplace links ------------------------------------------------------

def draft_url(marketplace: str, value: str) -> str:
    """Accept only durable, native draft edit links, never arbitrary navigation."""
    parsed = urlparse(value)
    pattern, host = (
        (r"/your/shops/me/listing-editor/edit/\d+/?", "www.etsy.com") if marketplace == "etsy"
        else (r"/sellinghub/drafts/edit/[A-Za-z0-9_-]{1,80}/?", "www.depop.com") if marketplace == "depop"
        else (r"/edit-listing/[a-f0-9]{24}", "poshmark.ca" if parsed.netloc == "poshmark.ca" else "poshmark.com") if marketplace == "poshmark"
        else (r"/sell/draft/[A-Za-z0-9_-]+/", "www.mercari.com")
    )
    if (parsed.scheme != "https" or parsed.netloc != host or not re.fullmatch(pattern, parsed.path)
            or (marketplace == "poshmark" and (parsed.query or parsed.fragment))):
        raise NativeMarketplaceError(502, "Chrome did not return a valid saved draft link.")
    return f"https://{host}{parsed.path}"


def listing_url(marketplace: str, value: str) -> str:
    """A public listing link Delist can act on, or an error. Every marketplace, same rule."""
    from anteroom.services.marketplace_delist import listing_id

    parsed = urlparse(str(value or "").strip())
    clean = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    if not listing_id(marketplace, clean):
        raise NativeMarketplaceError(502, f"{NAMES[marketplace]} returned an invalid listing link.")
    return clean


# --- results ----------------------------------------------------------------

def _resting_state(marketplace: str, record: dict) -> str:
    """Where a record goes when nothing is live: draft when the marketplace (or Anteroom) holds one."""
    if record.get("draft_url") or record.get("storage") == "local":
        return "draft"
    if marketplace == "ebay" and (record.get("ebay_offer_id") or record.get("ebay_inventory_written")):
        return "draft"
    return "not_saved"


_DEPOP_PARCEL_FIELDS = frozenset({
    "depop_specifics.parcelSize", "depop_specifics.parcel_size", "parcel_size", "national_shipping",
    "national_shipping_cost", "shipping", "shipping_methods",
})


def _contract(result: dict, marketplace: str | None = None) -> dict:
    """The error half of the result contract, as the record keeps it."""
    code = result.get("error_code")
    fields = result.get("fields")
    retry = result.get("retry_after_s")
    error_fields = None
    if isinstance(fields, list):
        error_fields = []
        for item in fields:
            if not isinstance(item, dict) or not item.get("field"):
                continue
            field = str(item.get("field"))[:200]
            message = str(item.get("message") or "")
            if marketplace == "depop" and field in _DEPOP_PARCEL_FIELDS:
                from anteroom.services.depop_form import humanize_parcel_error

                message = humanize_parcel_error(message)
            error_fields.append({"field": field, "message": message[:300]})
        error_fields = error_fields[:20]
    return {
        "error_code": code if code in ERROR_CODES else None,
        "error_fields": error_fields,
        "retry_after": datetime.now(UTC) + timedelta(seconds=int(retry)) if isinstance(retry, (int, float)) and 0 < retry <= 86400 else None,
        "marketplace_message": scrub(result.get("marketplace_message")),
    }


def _draft_gone(result: dict) -> bool:
    """Depop or Etsy saying the saved draft was deleted."""
    if result.get("draft_gone") is True:
        return True
    if result.get("draft_gone") is False:
        return False
    text = f"{result.get('error') or ''} {result.get('marketplace_message') or ''}"
    return "could not find draft" in text.lower()


def _outcome(marketplace: str, action: str, record: dict, result: dict) -> dict:
    """The record's new fields for one step's result."""
    reason = str(result.get("error") or "").strip()
    if marketplace == "depop" and reason:
        from anteroom.services.depop_form import humanize_parcel_error

        reason = humanize_parcel_error(reason)
    if result.get("ok") is True:
        url = None
        # eBay's saved draft is an unpublished offer, which has no page to link.
        if marketplace != "ebay" and action in {"save_draft", "publish"}:
            url = draft_url(marketplace, str(result.get("draft_url") or ""))
            replaced = marketplace in {"depop", "etsy"} and result.get("draft_replaced") is True
            if record.get("draft_url") and url != record["draft_url"] and not replaced:
                raise NativeMarketplaceError(502, "Chrome answered for a different draft. Check the native listing.")
        expected = "draft" if action == "save_draft" else "published"
        state = result.get("state")
        if state != expected:
            return {"state": "unknown", **_CLEARED_ERROR, "error": UNKNOWN, "error_code": "uncertain"}
        values = {"state": state, **_CLEARED_ERROR}
        # Listed, but a setting did not stick (Poshmark's Smart Pricing). Shown on the live row.
        warning = str(result.get("warning") or "").strip()
        if warning and state in {"published", "pending_review"}:
            values["error"] = warning[:300]
            if marketplace == "ebay":
                from anteroom.services.ebay_listing_promotion import WARNING_CODE

                values["error_code"] = WARNING_CODE
        if marketplace == "etsy":
            values.update(etsy_pending_write=None)
        if url:
            values["draft_url"] = url
        if state in {"published", "pending_review"}:
            if result.get("listing_url"):
                values["listing_url"] = listing_url(marketplace, result["listing_url"])
            else:
                # A confirmed listing must remain identifiable for checks and delisting.
                raise NativeMarketplaceError(502, f"{NAMES[marketplace]} did not return the listing link.")
        if action == "update":
            from anteroom.services.marketplace_delist import listing_id

            answered = listing_id(marketplace, values.get("listing_url"))
            stored = record.get("listing_id")
            if answered != stored:
                # A Depop category change rewrites the public slug. Accept it when
                # the extension loaded the product we already had and Depop returned the new one.
                previous = str(result.get("previous_slug") or "").strip().casefold()
                if marketplace == "depop" and previous and previous == str(stored or "").strip().casefold() and answered:
                    values["listing_id"] = answered
                else:
                    raise NativeMarketplaceError(502, "The marketplace answered for a different listing. The live one was not replaced.")
        return values
    contract = _contract(result, marketplace)
    if result.get("safe_to_retry") is True:
        if action == "update":
            # A refused update leaves the live listing in place. Another Update is the seller's choice.
            return {"state": "published", **contract, "error": reason or "Could not update the live listing."}
        values = {**contract, "error": reason or "Could not finish."}
        if marketplace in {"depop", "etsy"} and _draft_gone(result):
            values["draft_url"] = None
            if marketplace == "etsy":
                values.update(etsy_listings.CLEARED_DRAFT)
        elif marketplace in {"depop", "etsy"} and result.get("draft_url"):
            candidate = draft_url(marketplace, result["draft_url"])
            replaced = marketplace in {"depop", "etsy"} and result.get("draft_replaced") is True
            # A refusal that names some other draft stays on the draft already linked
            # to this listing. The refusal is known, so List can run again.
            if replaced or not record.get("draft_url") or candidate == record["draft_url"]:
                values["draft_url"] = candidate
        values["state"] = _resting_state(marketplace, {**record, **values})
        if action == "save_draft":
            # The draft does not hold this revision.
            values["revision_id"] = record.get("previous_revision_id")
        return values
    values = {"state": "unknown", **contract, "error": reason or UNKNOWN, "error_code": "uncertain"}
    if marketplace != "ebay" and action in {"save_draft", "publish"} and result.get("draft_url"):
        candidate = draft_url(marketplace, result["draft_url"])
        replaced = marketplace in {"depop", "etsy"} and result.get("draft_replaced") is True
        if replaced or not record.get("draft_url") or candidate == record["draft_url"]:
            values["draft_url"] = candidate
    return values


def _apply_result(db: Session, conv_id: str, marketplace: str, job_id: str, action: str, result: dict) -> dict:
    record = _record(db, conv_id, marketplace, job_id=job_id)
    if record.get("job_id") != job_id:
        raise NativeMarketplaceError(409, "A newer marketplace action has replaced this result.")
    try:
        values = _outcome(marketplace, action, record, result if isinstance(result, dict) else {})
    except NativeMarketplaceError as exc:
        values = {"state": "unknown", **_CLEARED_ERROR, "error": str(exc), "error_code": "uncertain"}
    if isinstance(result, dict) and result.get("ok") is True and values["state"] in LIVE_STATES:
        # Confirmed live: the marketplace has the price and quantity this action sent.
        job = JobRepo(db).get(job_id)
        snapshot = job.listing_snapshot if job else None
        values["listed_price"] = price_for(snapshot, marketplace)
        values["listed_quantity"] = quantity_for(snapshot, marketplace)
        if action in {"publish", "list"}:
            # A new listing went up, so its age starts over. An Update keeps the date.
            values["listed_at"] = datetime.now(UTC).replace(tzinfo=None)
    if isinstance(result, dict) and result.get("ok") is True:
        from anteroom.services import poshmark_health

        values = poshmark_health.apply_confirmed_listing_result(
            marketplace, action, record, values, result,
        )
    pinned_connection_id = record.get("connection_id")
    if isinstance(result, dict) and result.get("ok") is True and marketplace in ("poshmark", "depop", "mercari"):
        from anteroom.services import marketplace_connections

        observed = result.get("observedAccountId")
        if observed:
            conn = marketplace_connections.record_browser_account(db, marketplace, observed, commit=False)
            if conn is not None and not pinned_connection_id:
                pinned_connection_id = conn.id
        elif record.get("executor") != "cloud" and marketplace_connections.expected_account_id(
            db, marketplace, connection_id=pinned_connection_id,
        ):
            # Removal note: legacy Chrome extensions prior to 2026-12-15 do not return
            # observedAccountId; require observedAccountId unconditionally after 2027-03-15.
            pretty = marketplace_connections.NAMES.get(marketplace, marketplace)
            update_notice = f"Update the Chrome extension so Anteroom can verify your connected {pretty} account."
            existing_notice = str(values.get("error") or "").strip()
            values["error"] = (f"{existing_notice} {update_notice}".strip() if existing_notice else update_notice)[:300]
            if not values.get("error_code"):
                values["error_code"] = "extension_update_required"
    stored = _store(db, conv_id, marketplace, values, connection_id=pinned_connection_id, job_id=job_id)
    candidates = []
    matches = result.get("candidates")
    if marketplace == "depop" and action in {"list", "publish"} and stored["state"] == "unknown" and isinstance(matches, list):
        for item in matches[:20]:
            if not isinstance(item, dict):
                continue
            url = item.get("url")
            if not isinstance(url, str) or not re.fullmatch(r"https://www\.depop\.com/products/[a-z0-9][a-z0-9-]{0,200}/", url):
                continue
            photo = str(item.get("photo") or "")
            allowed = re.fullmatch(r"https://(?:media-photos\.depop\.com|media-photos-depop\.s3-accelerate\.amazonaws\.com)/[a-zA-Z0-9/_.-]+", photo)
            candidates.append({"url": url, "photo": photo if allowed else None})
    JobRepo(db).add_event(job_id, "native_result", f"native_{marketplace}_{action}", {
        "marketplace": marketplace, "action": action, "ok": result.get("ok") is True, "state": stored["state"],
        "error": stored.get("error"), "error_code": stored.get("error_code"),
        "marketplace_message": stored.get("marketplace_message"),
        **({"candidates": candidates} if len(candidates) > 1 else {}),
    })
    return stored


# --- the List / Update job ----------------------------------------------------

def _progress(db: Session, job_id: str, marketplace: str, step: str, index: int = 0, total: int = 1) -> None:
    JobRepo(db).add_event(job_id, PROGRESS_EVENT, f"native_{marketplace}_{step}", {
        "marketplace": marketplace, "step": step, "label": STEP_LABEL.get(step, step), "index": index, "total": total,
    })


def _plan(marketplace: str, kind: str, record: dict, revision_id: str) -> list[str]:
    if kind == "save_draft":
        return ["save_draft"]
    if kind == "update":
        return ["update"]
    if marketplace in {"ebay", "poshmark"}:
        return ["list"]
    current = record.get("state") == "draft" and record.get("revision_id") == revision_id and record.get("draft_url")
    return ["publish"] if current else ["save_draft", "publish"]


def _preflight(db: Session, conv_id: str, marketplace: str, body: ListRequest,
               candidate_listing: dict | None = None) -> tuple[dict, list]:
    from anteroom.services.extension_connection import is_chrome_disconnected_refusal, marketplace_actions_refusal
    from anteroom.services import activity
    from anteroom.services.streaming import active_generation

    conv = _conversation(db, conv_id)
    from anteroom.services import bundles

    if blocked := bundles.bundle_marketplace_block(db, conv_id, marketplace):
        raise NativeMarketplaceError(409, blocked)
    listing = ListingRepo(db).get_current(conv_id)
    if not listing or listing.current_revision_id != body.revision_id:
        raise NativeMarketplaceError(409, "The listing changed. Refresh it before continuing.")
    revision = ListingRepo(db).get_revision(body.revision_id)
    if revision is None:
        raise NativeMarketplaceError(409, "The listing changed. Refresh it before continuing.")
    snapshot = revision.listing_json if candidate_listing is None else copy.deepcopy(candidate_listing)
    if not isinstance(snapshot, dict):
        raise NativeMarketplaceError(400, "The saved listing could not be read.")
    from anteroom.services.pricing_rules import SNAPSHOT_RULES, freeze_active_rules

    with freeze_active_rules() as rules:
        snapshot = direct_preflight.prepare(db, conv, snapshot, marketplace)
        snapshot[SNAPSHOT_RULES] = rules
    if marketplace == "poshmark" and (error := poshmark_fractional_price_error(price_for(snapshot, marketplace))):
        raise NativeMarketplaceError(400, error)
    if marketplace == "depop":
        from anteroom.services.depop_fields import invalid_depop_size
        from anteroom.services.depop_measurements import invalid_measurements

        if bad_measurements := invalid_measurements(snapshot):
            raise NativeMarketplaceError(400, bad_measurements[0]["message"], reason="missing_fields")
        if bad_size := invalid_depop_size(snapshot):
            raise NativeMarketplaceError(400, bad_size["message"], reason="missing_fields")
    from anteroom.services.draft_scheduling import SchedulePublishError, verified_scheduled_media
    from anteroom.services.listing_videos import VIDEO_MARKETPLACES, selected_video

    try:
        scheduled_media = verified_scheduled_media(db, conv_id, marketplace)
    except SchedulePublishError as exc:
        raise NativeMarketplaceError(exc.status_code, exc.detail) from exc

    if marketplace in VIDEO_MARKETPLACES:
        try:
            if scheduled_media is None:
                snapshot["_native_video"] = selected_video(db, conv_id, snapshot, marketplace)
            else:
                snapshot["_native_video"] = selected_video(db, conv_id, snapshot, marketplace, videos=scheduled_media[1])
        except ValueError as exc:
            raise NativeMarketplaceError(400, str(exc)) from exc
    if active_generation(conv_id) or activity.running(conv_id):
        raise NativeMarketplaceError(409, "Wait for generation to finish.")
    if marketplace not in API_MARKETPLACES and (refusal := marketplace_actions_refusal(marketplace, db=db)):
        reason = "chrome_unavailable" if is_chrome_disconnected_refusal(refusal) else None
        raise NativeMarketplaceError(409, refusal, reason=reason)
    if scheduled_media is None:
        photos, _ = _photos(db, conv_id, snapshot, marketplace)
    else:
        all_photos = sorted(scheduled_media[0], key=lambda photo: photo.marketplace is not None)
        photos, _ = marketplace_media.photos_for(snapshot, all_photos, marketplace)
    return snapshot, photos


def preflight_snapshot(db: Session, conv_id: str, marketplace: str, body: ListRequest,
                       listing: dict | None = None) -> tuple[dict, list]:
    return _preflight(db, conv_id, marketplace, body, listing)


def replacement_preflight(db: Session, conv_id: str, market: str, body: ListRequest,
                          candidate_id: str | None, rule_id: str | None, *, publishing: bool) -> tuple[dict, list]:
    if candidate_id is None:
        return _preflight(db, conv_id, market, body)
    from anteroom.services import relist_candidate

    try:
        row = relist_candidate.load(db, candidate_id, conv_id, market, body.revision_id, rule_id or "",
                                    publishing=publishing)
    except ListingProblem as exc:
        raise NativeMarketplaceError(409, str(exc)) from exc
    frozen = row.candidate
    assert frozen is not None
    snapshot, photos = _preflight(db, conv_id, market, body, frozen["listing"])
    if (relist_candidate.digest(snapshot) != frozen["snapshot_hash"]
            or relist_candidate.digest(photo_versions(photos)) != frozen["photos"]):
        raise NativeMarketplaceError(409, "The prepared listing or its photos changed. Review the replacement.")
    return snapshot, photos


PHOTO_PRESERVE_ERROR = "Could not preserve the approved photos. Review them and try again."
PHOTO_STORAGE_ERROR = "Approved photos could not be saved to photo storage right now. Try again in a moment."
PHOTO_READ_ERROR = "An approved photo could not be read. Review the photos and try again."
PHOTO_MISSING_ERROR = "An approved photo could not be found. Review the photos and try again."
PHOTO_PRESERVE_TIMEOUT_S = 90.0
EBAY_PHOTO_PREPARE_TIMEOUT_S = PHOTO_PRESERVE_TIMEOUT_S


def _photo_preserve_error(exc: BaseException) -> str:
    """Tell a storage outage apart from a photo that really needs the seller's review."""
    if isinstance(exc, HTTPException):
        if exc.status_code == 404:
            return PHOTO_MISSING_ERROR
        if exc.status_code == 429 or exc.status_code >= 500:
            return PHOTO_STORAGE_ERROR
        detail = exc.detail if isinstance(exc.detail, str) else ""
        return detail.strip() or PHOTO_PRESERVE_ERROR
    if isinstance(exc, TimeoutError):
        return PHOTO_STORAGE_ERROR
    if isinstance(exc, OSError):
        return PHOTO_READ_ERROR
    if isinstance(exc, ValueError) and str(exc).strip():
        return str(exc)
    return PHOTO_PRESERVE_ERROR


async def _capture_approved_photos(photos: list, *, timeout: float) -> list[dict]:
    """Copy approved photos off the event loop within a deadline; late copies are released."""
    from anteroom.services import approved_photos

    capture_task = asyncio.create_task(asyncio.to_thread(approved_photos.capture, photos))

    def _cleanup_late(done_task: asyncio.Task) -> None:
        if done_task.cancelled() or done_task.exception() is not None:
            return
        manifest_to_release = done_task.result()

        async def _release_bg() -> None:
            try:
                await asyncio.to_thread(approved_photos.release, {approved_photos.KEY: manifest_to_release})
            except Exception:  # noqa: BLE001 - best-effort cleanup after timeout/cancellation
                log.warning("Could not release late prepared photos", exc_info=True)

        cleanup_task = asyncio.ensure_future(_release_bg())
        _preflight_tasks.add(cleanup_task)
        cleanup_task.add_done_callback(_preflight_tasks.discard)

    try:
        return await asyncio.wait_for(asyncio.shield(capture_task), timeout=timeout)
    except (TimeoutError, asyncio.CancelledError):
        capture_task.add_done_callback(_cleanup_late)
        raise


@dataclass
class PreparedEbayPhotos:
    """Approved eBay photo copies captured before Auto-Relist ends the original listing."""

    conv_id: str
    revision_id: str
    seller: tuple[str, str]
    expected_versions: tuple[tuple[str, str, str], ...]
    manifest: list[dict]
    consumed: bool = False


def photo_versions(photos: list) -> tuple[tuple[str, str, str], ...]:
    return tuple((str(photo.id), str(photo.stored_filename), str(photo.checksum or "")) for photo in photos)


def current_ebay_photo_versions(
    db: Session, conv_id: str, revision_id: str | None,
) -> tuple[tuple[str, str, str], ...] | None:
    """Current eBay photo versions for ``revision_id``, used to fence delist after photo prep."""
    if not revision_id:
        return None
    revision = ListingRepo(db).get_revision(revision_id)
    if revision is None or not isinstance(revision.listing_json, dict):
        return None
    photos, _ = _photos(db, conv_id, revision.listing_json, "ebay")
    return photo_versions(photos)


def release_prepared_photos(prepared: PreparedEbayPhotos | None) -> None:
    """Delete unconsumed prepared photo copies; safe to call on early exit, cancel, or settlement."""
    if prepared is None or prepared.consumed:
        return
    prepared.consumed = True
    from anteroom.services import approved_photos

    approved_photos.release({approved_photos.KEY: prepared.manifest})


async def _require_ebay() -> tuple[str, str]:
    from anteroom.services.ebay_client import EbayClient
    from anteroom.services.marketplace_accounts import SignInRequired

    try:
        client = await EbayClient.connect()
    except SignInRequired as exc:
        raise NativeMarketplaceError(409, str(exc)) from exc
    seller = getattr(client, "seller", None)
    if isinstance(seller, tuple) and len(seller) == 2:
        return (str(seller[0]), str(seller[1]))
    return ("", "")


async def prepare_ebay_relist_photos(conv_id: str, revision_id: str, candidate_id: str | None = None,
                                     rule_id: str | None = None) -> PreparedEbayPhotos:
    """Verify the eBay account and preserve approved photos before ending the live listing.

    Runs outside any open DB connection and is bounded by ``EBAY_PHOTO_PREPARE_TIMEOUT_S``.
    """
    from types import SimpleNamespace

    def _load_photos(db: Session) -> list[SimpleNamespace]:
        _snapshot, rows = replacement_preflight(
            db, conv_id, "ebay", ListRequest(revision_id=revision_id, confirm=True), candidate_id, rule_id, publishing=False,
        )
        return [
            SimpleNamespace(
                id=photo.id,
                stored_filename=photo.stored_filename,
                mime_type=photo.mime_type,
                checksum=photo.checksum,
            )
            for photo in rows
        ]

    photos = await in_worker_session(_load_photos)
    seller = await _require_ebay()
    try:
        manifest = await _capture_approved_photos(photos, timeout=EBAY_PHOTO_PREPARE_TIMEOUT_S)
    except asyncio.CancelledError:
        raise
    except (TimeoutError, OSError, ValueError, HTTPException) as exc:
        raise NativeMarketplaceError(409, _photo_preserve_error(exc), reason="photos_unavailable") from exc
    return PreparedEbayPhotos(
        conv_id=conv_id,
        revision_id=revision_id,
        seller=seller,
        expected_versions=photo_versions(photos),
        manifest=manifest,
    )


async def _require_etsy() -> None:
    try:
        await asyncio.to_thread(etsy_listings.connected_shop_id)
    except ValueError as exc:
        raise NativeMarketplaceError(409, str(exc)) from exc


def _photos(db: Session, conv_id: str, snapshot: dict, marketplace: str) -> tuple[list, str]:
    """This marketplace's photos for the listing being sent, and a warning when its limit leaves some off."""
    return marketplace_media.photos_for(snapshot, ConversationRepo(db).get_all_photos(conv_id), marketplace)


async def _start(conv_id: str, marketplace: str, body: ListRequest, kind: str,
                 relist_rule_id: str | None = None, requested_by: str | None = None, *,
                 promotion_mode: PromotionMode = "confirm", count_for_plan: bool = True,
                 candidate_id: str | None = None,
                 prepared_photos: PreparedEbayPhotos | None = None,
                 automation: bool = False) -> dict:
    """Check, ask Chrome or eBay, then open the job. Each database step runs on a worker thread
    with its own session, so no pooled connection is held while Chrome or eBay answers."""
    from anteroom import sandbox
    from anteroom.services import subscriptions

    if kind != "save_draft" and sandbox.enabled():
        raise NativeMarketplaceError(403, sandbox.LISTING_DETAIL)

    enforced_plan_listing = (
        kind == "list"
        and relist_rule_id is None
        and count_for_plan
        and not subscriptions.is_listed_item_exempt()
    )
    snapshot, photos, deleted_here = await in_worker_session(
        _check_start, conv_id, marketplace, body, kind, enforced_plan_listing, candidate_id, relist_rule_id,
    )
    verified_ebay_seller: tuple[str, str] | None = None
    if marketplace == "ebay":
        from anteroom.services.ebay_listing_promotion import confirmed_selection, selection

        snapshot["_ebay_promotion_mode"] = promotion_mode
        snapshot.pop("_recreate_ebay_promotion", None)
        if kind != "save_draft":
            try:
                if promotion_mode == "confirm":
                    confirmed_selection(snapshot, body.confirmed_ebay_ad_rate)
                elif kind == "list":
                    selection(snapshot)
            except ListingProblem as exc:
                raise NativeMarketplaceError(409, str(exc)) from exc
        verified_ebay_seller = await _require_ebay()
    elif marketplace == "etsy":
        await _require_etsy()
    from anteroom.services.chrome_catalog import live_preview

    preview = await live_preview(snapshot) if not candidate_id and marketplace in {"poshmark", "depop"} else None
    options = await in_worker_session(_after_preview, marketplace, body, snapshot, preview)
    from anteroom.services import approved_photos

    # The copies are made before the start gate, off the event loop: on the web each photo is a
    # Storage download and upload, and neither the gate nor the server should wait on them.
    if marketplace == "ebay" and prepared_photos is not None and not prepared_photos.consumed:
        if prepared_photos.seller != verified_ebay_seller:
            await asyncio.to_thread(release_prepared_photos, prepared_photos)
            raise NativeMarketplaceError(409, "The connected eBay account changed during relist. Review eBay before listing again.")
        if (
            prepared_photos.conv_id != conv_id
            or prepared_photos.revision_id != body.revision_id
            or prepared_photos.expected_versions != photo_versions(photos)
        ):
            await asyncio.to_thread(release_prepared_photos, prepared_photos)
            raise NativeMarketplaceError(409, "The listing or its photos changed during relist. Review them and try again.")
        prepared_photos.consumed = True
        snapshot[approved_photos.KEY] = list(prepared_photos.manifest)
    else:
        try:
            snapshot[approved_photos.KEY] = await _capture_approved_photos(photos, timeout=PHOTO_PRESERVE_TIMEOUT_S)
        except asyncio.CancelledError:
            raise
        except (TimeoutError, OSError, ValueError, HTTPException) as exc:
            raise NativeMarketplaceError(409, _photo_preserve_error(exc), reason="photos_unavailable") from exc

    async def open_and_launch() -> dict:
        from anteroom.services import draft_scheduling

        scheduled_confirmed = draft_scheduling.scheduled_confirmed_at()
        record, job_id, steps = await in_worker_session(
            _open_job, conv_id, marketplace, body, kind, snapshot, photos, deleted_here,
            relist_rule_id, requested_by, enforced_plan_listing, automation or scheduled_confirmed is not None,
            candidate_id,
        )
        try:
            _launch(run_job(
                job_id, conv_id, marketplace, steps, options,
                confirm=body.confirm is True, relist_rule_id=relist_rule_id,
                requested_by=requested_by, scheduled_confirmed_at=scheduled_confirmed,
            ))
        except BaseException:
            release_api_job(job_id)
            approved_photos.release(snapshot)

            def _cleanup_unlaunched(db: Session) -> None:
                _restore_unstarted_record(db, conv_id, marketplace, job_id, None)
                JobRepo(db).update_status(
                    job_id, "failed", error="Could not launch the marketplace worker.",
                )

            await asyncio.shield(in_worker_session(_cleanup_unlaunched))
            raise
        record["running"] = True
        return record

    # A claimed job always gets its worker, even if the request is cancelled while the job opens.
    return await asyncio.shield(open_and_launch())


def _check_start(db: Session, conv_id: str, marketplace: str, body: ListRequest, kind: str,
                 check_plan_listing: bool = False, candidate_id: str | None = None,
                 rule_id: str | None = None) -> tuple[dict, list, bool]:
    name = NAMES[marketplace]
    if kind == "save_draft" and marketplace not in DRAFT_MARKETPLACES:
        raise NativeMarketplaceError(400, f"Saving a private {name} draft is not supported.")
    if kind != "save_draft" and body.confirm is not True:
        raise NativeMarketplaceError(400, f"Confirm updating the live {name} listing." if kind == "update" else f"Confirm listing on {name}.")
    # The seller deleted the listing this record last published, so nothing is live there.
    deleted_here = False
    if kind in {"list", "save_draft"}:
        from anteroom.services.draft_scheduling import is_sold_or_has_sale
        from anteroom.services.marketplace_delist import listings as live_listings

        conv = _conversation(db, conv_id)
        listings = live_listings(db, conv_id)
        if conv.status == "sold" or any(entry.get("sold_here") for entry in listings.values()) or is_sold_or_has_sale(db, conv):
            raise NativeMarketplaceError(409, "This item has sold. It cannot be listed again.")
        existing = listings.get(marketplace) or {}
        if existing.get("listing_id") and existing.get("state") != "deleted":
            raise NativeMarketplaceError(409, f"This item is already listed on {name}.")
        deleted_here = existing.get("state") == "deleted"
    if check_plan_listing:
        from anteroom.services import subscriptions

        try:
            subscriptions.check_listed_item_allowance(db, conv_id)
        except subscriptions.PlanLimitError as exc:
            raise NativeMarketplaceError(402, str(exc.detail), reason=exc.reason) from None
    snapshot, photos = replacement_preflight(db, conv_id, marketplace, body, candidate_id, rule_id, publishing=True)
    return snapshot, photos, deleted_here


def _after_preview(db: Session, marketplace: str, body: ListRequest, snapshot: dict, preview: dict | None) -> dict:
    """Keep the category ids Chrome resolved, and return the job's marketplace options."""
    from anteroom.services.chrome_catalog import apply_direct_ids, remember_direct_categories

    if preview and apply_direct_ids(snapshot, preview.get("categories") or {}):
        remember_direct_categories(db, ListingRepo(db).get_revision(body.revision_id), snapshot.get("direct_category_ids") or {})
    # Other local field checks are advisory. Record the marketplace's own
    # response to the seller-confirmed attempt for correction and retry.
    options = {}
    if marketplace == "etsy":
        from anteroom.services import user_settings

        defaults = user_settings.get_etsy_listing_defaults()
        field_defaults = user_settings.get_listing_field_defaults()
        options = {"shipping_profile_id": body.shipping_profile_id or defaults.get("shipping_profile_id"),
                   "readiness_state_id": body.readiness_state_id or defaults.get("readiness_state_id"),
                   "return_policy_id": body.return_policy_id or defaults.get("return_policy_id"),
                   "package": body.etsy_package.model_dump() if body.etsy_package else listing_package(snapshot),
                   "default_renewal": (field_defaults.get("etsy_specifics.renewalOption") or {}).get("label")}
    return options


def _open_job(db: Session, conv_id: str, marketplace: str, body: ListRequest, kind: str, snapshot: dict,
              photos: list, deleted_here: bool, relist_rule_id: str | None = None,
              requested_by: str | None = None, record_plan_listing: bool = False,
              automation: bool = False,
              candidate_id: str | None = None) -> tuple[dict, str, list[str]]:
    from anteroom.services import approved_photos
    from anteroom.services.pricing_rules import SNAPSHOT_RULES

    name = NAMES[marketplace]
    job = None
    prior_record: dict | None = None
    try:
        with start_gate(db):
            if relist_rule_id is not None:
                from anteroom.models.automation import MarketplaceRelistRule

                rule = db.get(MarketplaceRelistRule, relist_rule_id, with_for_update=True)
                if not rule or rule.marketplace != marketplace or not rule.enabled:
                    raise NativeMarketplaceError(409, "The relist rule was turned off.", reason="relist_rule_disabled")
            attempt = None
            if candidate_id:
                from anteroom.models.automation import MarketplaceRelistLog

                replacement_preflight(db, conv_id, marketplace, body, candidate_id, relist_rule_id, publishing=True)
                attempt = db.get(MarketplaceRelistLog, candidate_id)
                if attempt is None:
                    raise NativeMarketplaceError(409, "The replacement attempt is missing.")
            known: dict = {}
            if kind in {"list", "save_draft"}:
                from anteroom.models.conversation import Conversation
                from anteroom.services.draft_scheduling import is_sold_or_has_sale
                from anteroom.services.marketplace_delist import listings as live_listings

                # Serialize with sale recording (which also locks Conversation in unschedule_on_sale)
                # so a sale committed during pre-job awaits is always observed before opening the job.
                conv = db.get(Conversation, conv_id, with_for_update=True, populate_existing=True)
                if conv is None:
                    raise NativeMarketplaceError(404, "Listing not found.")
                known = live_listings(db, conv_id)
                if (
                    conv.status == "sold"
                    or any(entry.get("sold_here") for entry in known.values())
                    or is_sold_or_has_sale(db, conv)
                ):
                    raise NativeMarketplaceError(409, "This item has sold. It cannot be listed again.")
            from anteroom.services import marketplace_connections

            active_conn_id: str | None = None
            if marketplace in marketplace_connections.ALL_TRACKED_MARKETPLACES:
                active_conn_id = marketplace_connections.active_connection_id(db, marketplace)
            record = _record(db, conv_id, marketplace)
            if (
                active_conn_id is not None
                and record.get("connection_id") not in (None, active_conn_id)
            ):
                if record.get("state") in (*LIVE_STATES, *UNSETTLED_STATES):
                    raise NativeMarketplaceError(
                        409,
                        f"This item is still active on {name} under your previously connected account. "
                        "Reconnect that account to manage or delist it.",
                    )
                # Do not reuse a retained resting draft (e.g. draft_url) from another account.
                record = _record(db, conv_id, marketplace, connection_id=active_conn_id)
            if marketplace == "ebay" and kind == "list" and relist_rule_id is not None and deleted_here:
                from anteroom.services.ebay_listing_promotion import recreate_from

                old = known.get("ebay") or {}
                if old.get("state") == "deleted":
                    snapshot["_recreate_ebay_promotion"] = recreate_from(record, old.get("listing_id"))
            if record.get("state") in UNSETTLED_STATES:
                raise NativeMarketplaceError(409, f"Check the last {name} action first; Anteroom has not confirmed it.")
            extra: dict = {}
            # A Mercari update keeps the photos already on the live item.
            if marketplace in {"poshmark", "depop"} or (marketplace == "mercari" and kind != "update"):
                extra["photo_ids"] = [photo.id for photo in photos]
            if kind == "update":
                from anteroom.services.marketplace_delist import listings as live_listings

                live = live_listings(db, conv_id).get(marketplace) or {}
                if live.get("sold_here") or live.get("state") != "live" or not live.get("listing_id"):
                    raise NativeMarketplaceError(409, f"This item is not live on {name}.")
                extra.update(listing_id=live["listing_id"], listing_url=live.get("url"))
            elif record.get("state") in {"published", "pending_review"} and not deleted_here:
                raise NativeMarketplaceError(409, f"This item is already listed on {name}.")
            steps = _plan(marketplace, kind, record, body.revision_id)
            repo = JobRepo(db)
            if (busy := blocking_job(repo, marketplace)) is not None:
                raise NativeMarketplaceError(409, _busy_message(busy, marketplace), reason=BUSY)
            snapshot.pop("_mercari_replacement", None)
            if steps == ["publish"]:
                previous_job_id = record.get("job_id")
                previous_job = repo.get(previous_job_id) if previous_job_id else None
                previous_photos = (previous_job.listing_snapshot or {}).get(approved_photos.KEY, []) if previous_job else []
                previous_versions = [(row["id"], row["checksum"]) for row in previous_photos]
                current_versions = [(row["id"], row["checksum"]) for row in snapshot[approved_photos.KEY]]
                previous_snapshot = (previous_job.listing_snapshot or {}) if previous_job else {}
                # A saved draft can carry an older price even on the same revision.
                pricing_changed = (
                    SNAPSHOT_RULES not in previous_snapshot
                    or price_for(previous_snapshot, marketplace) != price_for(snapshot, marketplace)
                )
                previous_candidate = (previous_snapshot.get("_mercari_replacement") or {}).get("candidate_id")
                if previous_versions != current_versions or pricing_changed or previous_candidate != candidate_id:
                    steps = ["save_draft", "publish"]
                if marketplace == "mercari" and relist_rule_id:
                    receipt = previous_snapshot.get("_mercari_replacement") or {}
                    if (not previous_job or previous_job.approved_revision_id != body.revision_id
                            or receipt.get("candidate_id") != candidate_id
                            or not receipt.get("photo_ids") or receipt.get("draft_url") != record.get("draft_url")):
                        raise NativeMarketplaceError(409, "Mercari replacement photo verification is missing. Review the saved draft.")
                    snapshot["_mercari_replacement"] = receipt
            if marketplace == "mercari" and relist_rule_id and steps != ["publish"]:
                raise NativeMarketplaceError(409, "The verified Mercari replacement changed. Review its draft before listing.")
            if record_plan_listing:
                from anteroom.services import subscriptions

                try:
                    subscriptions.require_and_record_listed_item(db, conv_id, marketplace=marketplace)
                except subscriptions.PlanLimitError as exc:
                    raise NativeMarketplaceError(402, str(exc.detail), reason=exc.reason) from None
            if automation or relist_rule_id is not None:
                snapshot["_started_by"] = "automation"
            prior_record = dict(record)
            executor: str | None = None
            if marketplace not in API_MARKETPLACES:
                from anteroom.services import cloud_sessions

                executor = "cloud" if cloud_sessions.has_active_write_session(marketplace, db) else "chrome"
            job = repo.create(conv_id, body.revision_id, snapshot, status="dispatched",
                              current_step=f"native_{marketplace}_{steps[0]}", requested_by=requested_by,
                              commit=attempt is None)
            if attempt is not None:
                attempt.native_job_id = job.id
                db.commit()
            claim_api_job(db, job.id)
            record = _store(db, conv_id, marketplace, {
                **extra, **_CLEARED_ERROR, "state": STEP_STATE[steps[0]], "action": steps[0], "job_id": job.id,
                "operation_id": job.id, "executor": executor, "previous_revision_id": record.get("revision_id"),
                "revision_id": body.revision_id,
            }, connection_id=active_conn_id, resolve_active=True)
        _progress(db, job.id, marketplace, steps[0], 0, len(steps))
    except BaseException:
        # Refused or failed before run_job took ownership: release copies, lease, listing row, and job row.
        approved_photos.release(snapshot)
        if job is not None:
            release_api_job(job.id)
            try:
                db.rollback()
                _restore_unstarted_record(db, conv_id, marketplace, job.id, prior_record)
                JobRepo(db).update_status(job.id, "failed", error="Could not start the marketplace action.")
            except Exception:  # noqa: BLE001 - preserve the original startup error
                log.warning("Could not fail aborted marketplace job %s during startup cleanup", job.id, exc_info=True)
        raise
    return record, job.id, steps


def _restore_unstarted_record(
    db: Session,
    conv_id: str,
    marketplace: str,
    job_id: str,
    prior_record: dict | None,
) -> None:
    """Reset a MarketplaceListing committed into BUSY_STATES when no external write was ever dispatched."""
    current = _record(db, conv_id, marketplace, job_id=job_id)
    if current.get("job_id") != job_id or current.get("state") not in BUSY_STATES:
        return
    if prior_record is not None:
        restored_state = prior_record.get("state")
        if not restored_state or restored_state in BUSY_STATES:
            restored_state = _resting_state(marketplace, prior_record)
        values = {
            **_CLEARED_ERROR,
            "state": restored_state,
            "action": prior_record.get("action"),
            "job_id": prior_record.get("job_id"),
            "operation_id": prior_record.get("operation_id"),
            "executor": prior_record.get("executor"),
            "revision_id": prior_record.get("revision_id"),
            "previous_revision_id": prior_record.get("previous_revision_id"),
        }
    else:
        values = {
            **_CLEARED_ERROR,
            "state": _resting_state(marketplace, current),
            "revision_id": current.get("previous_revision_id"),
        }
    _store(
        db,
        conv_id,
        marketplace,
        values,
        connection_id=current.get("connection_id"),
        job_id=job_id,
        resolve_active=False,
    )


def _context(db: Session, conv_id: str, marketplace: str, body: ListRequest | None = None) -> direct_preflight.Context:
    return direct_preflight.Context(db=db)


def preflight_for_marketplace(
    db: Session,
    conv_id: str,
    prepared: dict,
    photos: list,
    records: dict,
    marketplace: str,
    *,
    attached: dict | None = None,
    context: direct_preflight.Context | None = None,
) -> dict:
    """Compute cached readiness, gaps, missing, and rejected keys for one marketplace."""
    from anteroom.services.native_contract import copy_listing
    from anteroom.services.native_form import attach_form

    snapshot = attached if attached is not None else attach_form(copy_listing(prepared), marketplace, db=db)
    found = direct_preflight.gaps(snapshot, marketplace, context or direct_preflight.Context(db=db))
    left_off = marketplace_media.photos_for(prepared, photos, marketplace)[1]
    if left_off:
        found.append(direct_preflight.gap(f"marketplace_photos.{marketplace}", left_off, blocking=False))
    # The generic price command sets a cents price across all marketplaces.
    found = [
        item if marketplace == "poshmark" and item["field"] == "price" else direct_preflight.with_fix(item)
        for item in found
    ]
    rejected = listing_readiness.rejected_fields(records.get(marketplace) or {})
    return {
        "ready": not direct_preflight.blocking(found),
        "gaps": found,
        "missing": listing_readiness.missing(found, rejected),
        "rejected": rejected,
    }


def preflight(conv_id: str, db: Session) -> dict:
    """Read saved listing requirements locally, without Chrome or category changes.

    Synchronous database and form work: routes call it from the threadpool.
    """
    conv = _conversation(db, conv_id)
    listing = ListingRepo(db).get_current(conv_id)
    revision = ListingRepo(db).get_revision(listing.current_revision_id) if listing else None
    if not revision or not isinstance(revision.listing_json, dict):
        return {"revision_id": None, "marketplaces": {}}
    from anteroom.services.job_snapshot import prepare_listing_snapshot

    prepared = prepare_listing_snapshot(db, conv, revision.listing_json)
    photos = ConversationRepo(db).get_all_photos(conv_id)
    records = MarketplaceListingRepo(db).for_conversation(conv_id)
    out = {}
    for marketplace in NAMES:
        result = preflight_for_marketplace(db, conv_id, prepared, photos, records, marketplace)
        out[marketplace] = {
            "ready": result["ready"],
            "gaps": result["gaps"],
            "missing": result["missing"],
        }
    return {"revision_id": revision.id, "marketplaces": out}


# Preflights being built, by seller, listing and the revision the caller asked about.
# Opening a listing asks from the editor, the marketplace panel and the iPhone at
# about the same time, and a save or live update asks again. Each request used to
# hold a pooled connection for its own full build (production, 2026-11-25: five or
# six at once, up to 3.6 s each). Requests that arrive while a build runs wait for
# it without a session of their own. Finished results are never kept.
_preflight_builds: dict[tuple[str, str, str | None], concurrent.futures.Future] = {}
_preflight_lock = threading.Lock()
_preflight_tasks: set[asyncio.Future] = set()


def _build_preflight(key: tuple[str, str, str | None], build: concurrent.futures.Future) -> None:
    """One preflight in one short session of its own, handed to every request waiting on ``key``."""
    from anteroom import database

    try:
        with database.SessionLocal() as db:
            result, error = preflight(key[1], db), None
    except BaseException as exc:  # Every waiter gets the same failure.
        result, error = None, exc
    with _preflight_lock:
        if _preflight_builds.get(key) is build:
            del _preflight_builds[key]
    if error is None:
        build.set_result(result)
    else:
        build.set_exception(error)


def forget_unpinned_preflight(conv_id: str) -> None:
    """Called once a new revision of ``conv_id`` is committed. A request that names no
    revision (installed iPhone builds) must not join a build that may have read the one
    before it, so the next one starts fresh. A build in flight still answers its waiters."""
    with _preflight_lock:
        for key in [key for key in _preflight_builds if key[1] == conv_id and key[2] is None]:
            del _preflight_builds[key]


async def shared_preflight(conv_id: str, revision_id: str | None = None) -> dict:
    """``preflight`` for a route: one build, in one session, for every request asking at once.

    ``revision_id`` is the revision the caller is looking at. A request about a newer
    revision never waits on a build that may have read the one before it.
    """
    from anteroom.services.service_context import current

    context = current()
    key = (context.seller_id if context else "", conv_id, revision_id)
    with _preflight_lock:
        build = _preflight_builds.get(key)
        start = build is None
        if start:
            build = _preflight_builds[key] = concurrent.futures.Future()
    if start:
        # The build outlives a caller that disconnects: others may be waiting on it.
        task = asyncio.ensure_future(asyncio.to_thread(_build_preflight, key, build))
        _preflight_tasks.add(task)
        task.add_done_callback(_preflight_tasks.discard)
    # Shielded: a caller that disconnects stops waiting without cancelling the build the
    # other requests share.
    return copy.deepcopy(await asyncio.shield(asyncio.wrap_future(build)))


async def list_now(conv_id: str, marketplace: Marketplace, body: ListRequest, *,
                   relist_rule_id: str | None = None, requested_by: str | None = None,
                   candidate_id: str | None = None,
                   promotion_mode: Literal["confirm", "leave"] = "confirm",
                   count_for_plan: bool = True,
                   prepared_photos: PreparedEbayPhotos | None = None,
                   automation: bool = False) -> dict:
    """Start listing on one marketplace in one seller-confirmed step. Returns at once; poll status.

    ``requested_by`` names the agent the seller allowed to ask for it (``services/mcp_marketplace_tools.py``).
    """
    mode = "recreate" if relist_rule_id is not None else promotion_mode
    return await _start(
        conv_id, marketplace, body, "list", relist_rule_id, requested_by,
        promotion_mode=mode, count_for_plan=count_for_plan, prepared_photos=prepared_photos,
        automation=automation, candidate_id=candidate_id,
    )


async def update_live(conv_id: str, marketplace: Marketplace, body: ListRequest, *,
                      requested_by: str | None = None, promotion_mode: Literal["confirm", "leave"] = "confirm") -> dict:
    """Write the listing saved in Anteroom onto the one already live. One confirmation, never a second listing."""
    return await _start(conv_id, marketplace, body, "update", requested_by=requested_by, promotion_mode=promotion_mode)


async def save_draft(conv_id: str, marketplace: Marketplace, revision_id: str, *,
                     requested_by: str | None = None) -> dict:
    """Save only. No confirmation, publish step, or automatic publish retry."""
    return await _start(conv_id, marketplace, ListRequest(revision_id=revision_id), "save_draft",
                        requested_by=requested_by)


async def prepare_mercari_relist(conv_id: str, revision_id: str, job_id: str,
                                 candidate_id: str | None = None, rule_id: str | None = None) -> dict:
    """Use the delist job's photo approval without overwriting the still-live Mercari record."""
    from anteroom.services import approved_photos
    from anteroom.services.native_contract import KEY as FORM_CONTRACTS

    snapshot, photos = await in_worker_session(
        lambda db: replacement_preflight(db, conv_id, "mercari", ListRequest(revision_id=revision_id),
                                         candidate_id, rule_id, publishing=False)
    )
    binding = {"operation_id": job_id, "revision_id": revision_id}
    payload = await asyncio.to_thread(_execute_payload, "mercari", "prepare_relist", binding, snapshot, photos)

    def pin_photos(db: Session) -> None:
        # Copy before checking out a connection. The same worker either attaches
        # the copies to their job or releases them, even if the caller cancels.
        manifest = approved_photos.capture(photos)
        try:
            job = JobRepo(db).get(job_id)
            if job is None or job.approved_revision_id != revision_id:
                raise NativeMarketplaceError(409, "The approved Mercari revision changed.")
            pinned = {key: value for key, value in snapshot.items() if key not in {FORM_CONTRACTS, "_mercari_replacement"}}
            existing = job.listing_snapshot or {}
            job.listing_snapshot = {
                **pinned, "delist": ["mercari"], approved_photos.KEY: manifest,
                **({"_started_by": existing["_started_by"]} if existing.get("_started_by") else {}),
            }
            db.commit()
        except Exception:
            db.rollback()
            approved_photos.release({approved_photos.KEY: manifest})
            raise

    await _joined_worker_session(pin_photos)
    try:
        result = await browser_bridge.request(_JobRef(job_id), "marketplace.execute", payload, timeout=EXECUTE_TIMEOUT_S)
    except browser_bridge.BrowserBridgeError as exc:
        raise NativeMarketplaceError(409, "Chrome did not confirm the Mercari replacement draft.",
                                     reason="chrome_unavailable") from exc
    link = draft_url("mercari", result["draft_url"]) if result.get("draft_url") else None
    ids = result.get("photo_ids")
    verified = (isinstance(ids, list) and bool(ids) and len(ids) == len(photos)
                and all(isinstance(val, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,120}", val) for val in ids)
                and len(set(ids)) == len(ids))
    saved = result.get("ok") is True and result.get("state") == "draft"
    ready = saved and verified
    if link:
        def record_draft(db: Session) -> None:
            repo = JobRepo(db)
            job = repo.get(job_id)
            if job is None:
                raise NativeMarketplaceError(409, "The Mercari relist job is missing.")
            if ready:
                receipt = {"draft_url": link, "photo_ids": ids}
                if candidate_id:
                    receipt["candidate_id"] = candidate_id
                job.listing_snapshot = {**(job.listing_snapshot or {}), "_mercari_replacement": receipt}
            repo.add_event(job_id, "native_result", "native_mercari_prepare_relist", {"draft_url": link, "ready": ready})

        await _joined_worker_session(record_draft)
    if not ready or not link:
        message = result.get("error") or "Mercari did not confirm the replacement draft."
        if message == "Unsupported marketplace action." or (saved and not verified):
            raise NativeMarketplaceError(409, "Update Anteroom Bridge in Chrome. It must verify the saved Mercari draft photos before relisting.",
                                         reason="chrome_unavailable")
        raise NativeMarketplaceError(409, str(message), reason=result.get("error_code"))
    return {"draft_url": link, "expected_photo_ids": ids, "listing": payload["listing"], "revision_id": revision_id}


def mercari_replacement_is_current(db: Session, conv_id: str, job_id: str) -> bool:
    """Photos and price rules can change without changing the listing revision."""
    from anteroom.services import approved_photos
    from anteroom.services.pricing_rules import SNAPSHOT_RULES

    job = JobRepo(db).get(job_id)
    if not job or job.cancel_requested or job_cancel_requested(job_id):
        return False
    snapshot = job.listing_snapshot or {}
    approved = snapshot.get(approved_photos.KEY)
    if not isinstance(approved, list):
        return False
    current, _ = _photos(db, conv_id, snapshot, "mercari")
    current_pricing = {key: value for key, value in snapshot.items() if key != SNAPSHOT_RULES}
    return (price_for(current_pricing, "mercari") == price_for(snapshot, "mercari")
            and len(current) == len(approved)
            and all(photo.id == saved["id"] and (not photo.checksum or photo.checksum == saved["checksum"])
                    for photo, saved in zip(current, approved, strict=True)))


async def check_depop_relist_size_and_shipping(conv_id: str, revision_id: str, proposed_price: float | None) -> None:
    """Check the replacement's size and shipping through the same transport as publication."""
    from types import SimpleNamespace

    from anteroom.services import hosted_browser_relay, native_editor, service_context
    from anteroom.services.pricing_rules import SNAPSHOT_RULES, freeze_active_rules

    def prepare(db: Session) -> dict:
        with freeze_active_rules() as rules:
            snapshot = native_editor.form_snapshot(db, conv_id, "depop", revision_id, preload=False).snapshot
            snapshot[SNAPSHOT_RULES] = rules
        from anteroom.services.depop_fields import invalid_depop_size
        from anteroom.services.depop_measurements import invalid_measurements

        if bad_measurements := invalid_measurements(snapshot):
            raise NativeMarketplaceError(400, bad_measurements[0]["message"], reason="missing_fields")
        if bad_size := invalid_depop_size(snapshot):
            raise NativeMarketplaceError(400, bad_size["message"], reason="missing_fields")
        listing = _for_chrome(snapshot, "depop")
        replacement = {key: listing[key] for key in (
            "_seller_region", "direct_category_ids", "price", "seller_fields", "size",
        ) if key in listing}
        specifics = listing.get("depop_specifics") or {}
        replacement["depop_specifics"] = {key: specifics[key] for key in (
            "parcelSize", "parcel_size", "price", "domesticShippingPrice", "size", "nativeSizeId",
        ) if key in specifics}
        if proposed_price is not None:
            # Quote the price the relist will lock on the replacement revision.
            replacement["price"] = proposed_price
            replacement["depop_specifics"]["price"] = proposed_price
        form = listing.get("form") or {}
        size_key = f"{(listing.get('direct_category_ids') or {}).get('depop', '')}_size"
        replacement["form"] = {
            "ships_from_zip": form.get("ships_from_zip"),
            "aspects": {size_key: (form.get("aspects") or {}).get(size_key)},
        }
        return replacement

    listing = await in_worker_session(prepare)
    payload = {"marketplace": "depop", "listing": listing, "refresh": True, "check_relist_shipping": True}
    try:
        if (context := service_context.current()) is not None:
            result = await hosted_browser_relay.relay_for(context.acting_user_id).read("marketplace.form", payload, 25)
        else:
            result = await browser_bridge.request(SimpleNamespace(id=None), "marketplace.form", payload, timeout=25)
    except (browser_bridge.BrowserBridgeError, hosted_browser_relay.ChromeReadError) as exc:
        raise NativeMarketplaceError(409, "Could not check Depop size and shipping. Check the Chrome connection.",
                                     reason="chrome_unavailable") from exc
    if result.get("ok") is True and result.get("relist_size_and_shipping_checked") is True:
        return
    if result.get("ok") is True or result.get("error_code") == "invalid_input":
        raise NativeMarketplaceError(409, "Update Anteroom Bridge so Auto-Relist can check Depop size and shipping.",
                                     reason="chrome_unavailable")
    code = result.get("error_code")
    message = result.get("error") if code == "missing_fields" else None
    if code == "signed_out":
        message = "Reconnect Depop before relisting."
    raise NativeMarketplaceError(409, message or "Depop did not confirm the replacement's size and shipping options.", reason=code)


async def check_ebay_relist_readiness(conv_id: str, revision_id: str, proposed_price: float | None,
                                     candidate_listing: dict | None = None) -> None:
    """Check eBay required item specifics and SKU ownership before Auto-Relist ends the original listing."""
    from anteroom.services import ebay_listings
    from anteroom.services.ebay_client import EbayFailure
    from anteroom.services.listing_result import ListingProblem
    from anteroom.services.marketplace_accounts import SignInRequired
    from anteroom.services.pricing_rules import SNAPSHOT_RULES, freeze_active_rules
    from anteroom.services.relay_client import RelayError

    def prepare(db: Session) -> tuple[dict, dict]:
        conv = _conversation(db, conv_id)
        revision = ListingRepo(db).get_revision(revision_id)
        if revision is None or not isinstance(revision.listing_json, dict):
            raise NativeMarketplaceError(409, "The listing changed. Refresh it before continuing.")
        with freeze_active_rules() as rules:
            snapshot = direct_preflight.prepare(db, conv, copy.deepcopy(candidate_listing or revision.listing_json), "ebay")
            snapshot[SNAPSHOT_RULES] = rules
        if proposed_price is not None:
            snapshot["price"] = proposed_price
            ebay_spec = dict(snapshot.get("ebay_specifics") or {})
            ebay_spec["price"] = proposed_price
            snapshot["ebay_specifics"] = ebay_spec
        binding = dict(_record(db, conv_id, "ebay") or {})
        return snapshot, binding

    snapshot, binding = await in_worker_session(prepare)
    try:
        await ebay_listings.check_relist_readiness(snapshot, binding, conv_id)
    except (ListingProblem, ValueError) as exc:
        raise NativeMarketplaceError(400, str(exc), reason="missing_fields") from exc
    except SignInRequired as exc:
        raise NativeMarketplaceError(409, str(exc), reason="signed_out") from exc
    except (EbayFailure, RelayError) as exc:
        raise NativeMarketplaceError(409, str(exc)) from exc


def _active(db: Session, job_id: str, conv_id: str, marketplace: str) -> bool:
    from anteroom.models.job import ACTIVE_JOB_STATUSES

    job = JobRepo(db).get(job_id)
    if job:
        db.refresh(job)
    return (bool(job) and job.status in ACTIVE_JOB_STATUSES and not job.cancel_requested
            and not job_cancel_requested(job_id) and _record(db, conv_id, marketplace).get("job_id") == job_id)


def _for_chrome(snapshot: dict, marketplace: str) -> dict:
    """The listing as Chrome receives it. The marketplaces' saved form contracts stay on the
    server: Chrome never reads them, and they can be megabytes, past what the Bridge accepts."""
    from anteroom.services.native_contract import KEY
    from anteroom.services.pricing_rules import SNAPSHOT_RULES
    from anteroom.services.seller_overrides import CANONICAL_PRICE, PRICE_FOLLOWERS
    from anteroom.services.seller_region import seller_region

    listing = {
        key: value
        for key, value in snapshot.items()
        if key not in {KEY, SNAPSHOT_RULES, PRICE_FOLLOWERS, "_seller_region", "_mercari_replacement"}
    }
    if SNAPSHOT_RULES in snapshot and (price := price_for(snapshot, marketplace)) is not None:
        # The Bridge reads the legacy payload fields. Use the same frozen
        # price as the server, even when the saved native block was restored.
        block, key = CANONICAL_PRICE[marketplace].split(".", 1)
        listing[block] = {**(listing[block] if isinstance(listing.get(block), dict) else {}), key: price}
        if marketplace == "depop":
            listing["price"] = price
    if marketplace == "mercari":
        from anteroom.services.mercari_form import resolve_brand

        resolved_brand, no_brand = resolve_brand(listing)
        existing_mercari = listing.get("mercari_specifics")
        mercari_spec: dict = dict(existing_mercari) if isinstance(existing_mercari, dict) else {}
        if resolved_brand and not no_brand and mercari_spec.get("brand") != "":
            mercari_spec["brand"] = resolved_brand
            listing["mercari_specifics"] = mercari_spec
    if marketplace == "depop":
        from anteroom.services.depop_form import listed_brand, normalized_depop_fields
        from anteroom.services.seller_overrides import marketplace_text

        existing_depop = listing.get("depop_specifics")
        depop_spec: dict = dict(existing_depop) if isinstance(existing_depop, dict) else {}
        normalized = normalized_depop_fields(listing)
        if normalized:
            depop_spec.update(normalized)
        if depop_spec.get("brand") != "":
            resolved_depop_brand = listed_brand(marketplace_text(listing, "depop", "brand"))
            if resolved_depop_brand and resolved_depop_brand != "Other":
                depop_spec["brand"] = resolved_depop_brand
        if depop_spec:
            listing["depop_specifics"] = depop_spec
    region = seller_region().country
    if region != "US":
        listing["_seller_region"] = region
    return listing


def _execute_payload(
    marketplace: str,
    step: str,
    record: dict,
    snapshot: dict,
    photos: list,
    *,
    expected_account_id: str | None = None,
) -> dict:
    extra: dict = {}
    if marketplace == "mercari" and step == "publish" and (receipt := snapshot.get("_mercari_replacement")):
        if receipt["draft_url"] != record.get("draft_url"):
            raise NativeMarketplaceError(409, "The verified Mercari draft link changed. Review the saved draft.")
        extra.update(action="publish_relist", expected_photo_ids=receipt["photo_ids"])
    if expected_account_id:
        extra["expected_account_id"] = expected_account_id
    return {
        "marketplace": marketplace, "action": step, "confirm": step in {"publish", "list", "update"},
        "operation_id": record["operation_id"], "draft_url": record.get("draft_url"), "listing_id": record.get("listing_id"),
        "listing": _for_chrome(snapshot, marketplace), "local_draft_id": record.get("local_draft_id"), "revision_id": record.get("revision_id"),
        **({"video": snapshot.get("_native_video")} if marketplace == "poshmark" else {}),
        "photos": [{"id": p.id, "mime_type": p.mime_type} for p in photos],
        **extra,
    }


def _result_context(db: Session, conv_id: str, marketplace: str, record: dict, snapshot: dict, candidate: str | None) -> dict:
    first_save = record.get("action") == "save_draft" and not record.get("previous_revision_id")
    return {"marketplace": marketplace, "action": record.get("action"), "operation_id": record.get("operation_id"),
            "draft_url": candidate, "listing_id": record.get("listing_id"), "local_draft_id": record.get("local_draft_id"),
            "revision_id": record.get("revision_id"), "photo_ids": record.get("photo_ids"),
            "expected_photo_count": (len(snapshot["_approved_photos"]) if "_approved_photos" in snapshot
                                     else len(record["photo_ids"]) if record.get("photo_ids") is not None
                                     else len(_photos(db, conv_id, snapshot, marketplace)[0]) if first_save or marketplace == "poshmark" else None),
            "listing": _for_chrome(snapshot, marketplace)}


async def _send_cancel(operation_id: str) -> None:
    from anteroom.models.protocol import ProtocolMessage
    from anteroom.services.extension_connection import current_extension

    # Chrome journals the action under its operation id, so that is what it cancels.
    await current_extension().send_message(ProtocolMessage(
        type="job.cancel", job_id=operation_id, payload={"job_id": operation_id},
    ).model_dump(mode="json"))


CHROME_SILENT = "{name} has not confirmed the result yet."


class _Cancelled(Exception):
    pass


class _JobRef:
    """A job's id without its database row, for the calls made while the job waits on Chrome."""

    def __init__(self, job_id: str):
        self.id = job_id


async def _unless_cancelled(job_id: str, awaitable):
    """Await a Chrome call, giving up as soon as the seller presses Cancel."""
    task = asyncio.ensure_future(awaitable)
    while not task.done():
        if job_cancel_requested(job_id):
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001 - the call is abandoned
                pass
            raise _Cancelled
        await asyncio.wait({task}, timeout=CANCEL_POLL_S)
    return task.result()


async def _joined_worker_session(work, /, *args):
    """Finish a database step before cancellation can finalize or release its job."""
    worker = asyncio.create_task(in_worker_session(work, *args))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        # Thread cancellation cannot roll back a commit. Keep ownership until
        # the session closes, including when shutdown cancels us repeatedly.
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not worker.cancelled():
            worker.exception()  # Retrieve failures while preserving caller cancellation.
        raise


async def _wait_for_chrome(job_id: str, conv_id: str, marketplace: str, record: dict, snapshot: dict) -> dict:
    """Chrome's reply was lost or late. Stop the action, then hold the slot until Chrome reports what it did."""
    operation_id = record["operation_id"]
    job = _JobRef(job_id)
    await _send_cancel(operation_id)
    deadline = time.monotonic() + SETTLE_DEADLINE_S
    context = await _joined_worker_session(_result_context, conv_id, marketplace, record, snapshot, record.get("draft_url"))
    try:
        while time.monotonic() < deadline:
            await _joined_worker_session(_progress, job.id, marketplace, "waiting")
            try:
                reply = await _unless_cancelled(job.id, browser_bridge.request(
                    job, "marketplace.result", {"marketplace": marketplace, "operation_id": operation_id, "context": context}, timeout=65))
                if reply.get("finished") and isinstance(reply.get("result"), dict):
                    return reply["result"]
            except browser_bridge.BrowserBridgeError:
                pass
            await _unless_cancelled(job.id, asyncio.sleep(SETTLE_POLL_S))
    except _Cancelled:
        # The seller stopped waiting. Chrome may still have finished, so the result stays uncertain.
        pass
    return failure(CHROME_SILENT.format(name=NAMES[marketplace]), "uncertain", safe=False)


def _open_step(db: Session, job_id: str, conv_id: str, marketplace: str, index: int, step: str, total_steps: int):
    repo = JobRepo(db)
    job = repo.get(job_id)
    if not job or not _active(db, job_id, conv_id, marketplace):
        return None
    binding = _record(db, conv_id, marketplace, job_id=job_id)
    if index:
        # Each step has its own Chrome journal entry.
        repo.update_status(job_id, "dispatched", f"native_{marketplace}_{step}")
        binding = _store(
            db,
            conv_id,
            marketplace,
            {"state": STEP_STATE[step], "action": step, "operation_id": f"{job_id}-{index + 1}"},
            connection_id=binding.get("connection_id"),
            job_id=job_id,
        )
        _progress(db, job_id, marketplace, step, index, total_steps)
        job = repo.get(job_id)
        if not job:
            return None
    snapshot = job.listing_snapshot if isinstance(job.listing_snapshot, dict) else {}
    return snapshot, binding


def _mint_step_permit(
    job_id: str,
    conv_id: str,
    marketplace: str,
    step: str,
    *,
    confirm: bool,
    relist_rule_id: str | None = None,
    requested_by: str | None = None,
    scheduled_confirmed_at: object | None = None,
):
    from anteroom.services import marketplace_write_permit as permits

    if step == "save_draft":
        return permits.for_save_draft(marketplace, conv_id, job_id=job_id, requested_by=requested_by)
    if relist_rule_id is not None:
        return permits.for_auto_relist(marketplace, step, conv_id, relist_rule_id=relist_rule_id, job_id=job_id)  # type: ignore[arg-type]
    if scheduled_confirmed_at is not None:
        return permits.for_scheduled_draft(
            marketplace, step, conv_id, confirmed_at=scheduled_confirmed_at, job_id=job_id,  # type: ignore[arg-type]
        )
    if requested_by and requested_by.startswith("mcp:"):
        return permits.for_mcp(
            marketplace, step, conv_id, requested_by=requested_by, confirm=confirm, job_id=job_id,  # type: ignore[arg-type]
        )
    return permits.for_seller_confirm(marketplace, step, conv_id, confirm=confirm, job_id=job_id)  # type: ignore[arg-type]


async def _execute_step(job_id: str, conv_id: str, marketplace: str, step: str, options: dict,
                        snapshot: dict, binding: dict, permit=None) -> dict:
    from anteroom.services import approved_photos, marketplace_write_permit as permits

    permits.require_permit(permit, marketplace=marketplace, action=step)  # type: ignore[arg-type]
    try:
        photos = await asyncio.to_thread(approved_photos.load, snapshot)
    except ValueError as exc:
        raise NativeMarketplaceError(409, str(exc)) from exc
    job = _JobRef(job_id)
    pinned_connection_id = binding.get("connection_id")
    if marketplace in API_MARKETPLACES:
        async def record(values: dict) -> None:
            binding.update(values)
            await _joined_worker_session(_store, conv_id, marketplace, values, pinned_connection_id, job_id)

        async def active() -> bool:
            return await _joined_worker_session(_active, job_id, conv_id, marketplace)

        if marketplace == "ebay":
            from anteroom.services import ebay_listings

            result = await ebay_listings.execute(step, snapshot, photos, binding, record, active, confirm=step in {"list", "publish", "update"},
                                                 conversation_id=conv_id, promotion_mode=snapshot.get("_ebay_promotion_mode", "leave"))
        else:
            result = await etsy_listings.execute(step, snapshot, photos, binding, record, active, confirm=step in {"list", "publish", "update"}, **options)
        stored = await _joined_worker_session(_apply_result, conv_id, marketplace, job_id, step, result)
        if stored["state"] == "unknown":
            # A reply was lost. Read what the marketplace has now, while still holding the slot.
            await _joined_worker_session(_progress, job_id, marketplace, "checking")

            async def remember(values: dict) -> None:
                await _joined_worker_session(_store, conv_id, marketplace, values, pinned_connection_id, job_id)

            checked = await _read_result(
                marketplace, stored, snapshot, stored.get("draft_url"), job, context=None,
                remember=remember)
            if checked is not None:
                if marketplace == "ebay" and checked.get("state") == "published":
                    from anteroom.services.ebay_listing_promotion import UNCONFIRMED, choice, has_change

                    if snapshot.get("_ebay_promotion_mode") != "leave" and has_change(
                        step, choice(snapshot), binding.get("ebay_promotion") or {},
                    ):
                        checked["warning"] = UNCONFIRMED
                stored = await _joined_worker_session(_apply_result, conv_id, marketplace, job_id, step, checked)
        return stored
    expected_acct = None
    if marketplace in ("poshmark", "depop", "mercari"):
        from anteroom.services import marketplace_connections

        expected_acct = await _joined_worker_session(
            lambda db: marketplace_connections.expected_account_id(
                db, marketplace, connection_id=binding.get("connection_id"),
            )
        )
    payload = await asyncio.to_thread(
        _execute_payload, marketplace, step, binding, snapshot, photos, expected_account_id=expected_acct,
    )
    if binding.get("executor") == "cloud":
        from anteroom.services import cloud_marketplace

        command = {
            "type": "marketplace.execute",
            "job_id": job.id,
            "message_id": binding["operation_id"],
            "payload": payload,
        }
        try:
            result = await _unless_cancelled(
                job.id,
                cloud_marketplace.execute(
                    marketplace,
                    command,
                    approved_photos=snapshot.get(approved_photos.KEY),
                    timeout=EXECUTE_TIMEOUT_S,
                ),
            )
        except _Cancelled:
            await cloud_marketplace.cancel(binding["operation_id"])
            context = await _joined_worker_session(
                _result_context, conv_id, marketplace, binding, snapshot, binding.get("draft_url")
            )
            checked = await _read_result(
                marketplace, binding, snapshot, binding.get("draft_url"), job, context=context, remember=lambda _: None
            )
            result = checked if isinstance(checked, dict) else failure(UNKNOWN, "uncertain", safe=False)
        return await _joined_worker_session(_apply_result, conv_id, marketplace, job_id, step, result)
    try:
        result = await _unless_cancelled(job.id, browser_bridge.request(
            job, "marketplace.execute", payload, timeout=EXECUTE_TIMEOUT_S))
    except (browser_bridge.BrowserBridgeError, _Cancelled):
        result = await _wait_for_chrome(job_id, conv_id, marketplace, binding, snapshot)
    return await _joined_worker_session(_apply_result, conv_id, marketplace, job_id, step, result)


def _failure_error(record: dict) -> str:
    """The failed job's error, including the marketplace's own refusal words when they add detail."""
    error = str(record.get("error") or "").strip() or UNKNOWN
    own = str(record.get("marketplace_message") or "").strip()
    if own and own.casefold() not in error.casefold():
        return f"{error} {own}"[:1000]
    return error


def _finish_job(db: Session, job_id: str, conv_id: str, marketplace: str) -> None:
    repo = JobRepo(db)
    job = repo.get(job_id)
    if not job or job.status not in {"dispatched", "queued", "awaiting_extension"}:
        return
    record = _record(db, conv_id, marketplace, job_id=job_id) or _record(db, conv_id, marketplace)
    if record.get("job_id") == job_id and record.get("state") in BUSY_STATES:
        # The worker ended without an answer for the step it was on.
        record = _store(
            db,
            conv_id,
            marketplace,
            {**_CLEARED_ERROR, "state": "unknown", "error": UNKNOWN, "error_code": "uncertain"},
            connection_id=record.get("connection_id"),
            job_id=job_id,
        )
    from anteroom.services.ebay_listing_promotion import WARNING_CODE

    has_error = record.get("error") and record.get("error_code") not in {WARNING_CODE, "extension_update_required"}
    live = record.get("state") in LIVE_STATES and not has_error
    if (job.cancel_requested or job_cancel_requested(job_id)) and not live:
        repo.update_status(job_id, "cancelled", job.current_step, error="Cancelled.")
        repo.add_event(job_id, "cancelled", job.current_step)
    elif record.get("job_id") == job_id and not has_error and record.get("state") in {*LIVE_STATES, "draft"}:
        repo.update_status(job_id, "completed", job.current_step)
    else:
        base_error = str(record.get("error") or "").strip() or UNKNOWN
        error = _failure_error(record)
        from anteroom.services.ebay_client import is_ebay_account_limit_error
        failure_log_level = logging.INFO if marketplace == "ebay" and is_ebay_account_limit_error(base_error) else logging.ERROR
        repo.update_status(job_id, "failed", job.current_step, error=error, failure_log_level=failure_log_level)


async def run_job(
    job_id: str,
    conv_id: str,
    marketplace: str,
    steps: list[str],
    options: dict,
    *,
    confirm: bool = True,
    relist_rule_id: str | None = None,
    requested_by: str | None = None,
    scheduled_confirmed_at: object | None = None,
) -> None:
    """Run a List or Update job's steps in order, holding the automation slot until the last answer."""
    try:
        for index, step in enumerate(steps):
            opened = await _joined_worker_session(
                _open_step, job_id, conv_id, marketplace, index, step, len(steps))
            if opened is None:
                break
            snapshot, binding = opened
            permit = _mint_step_permit(
                job_id, conv_id, marketplace, step,
                confirm=confirm, relist_rule_id=relist_rule_id,
                requested_by=requested_by, scheduled_confirmed_at=scheduled_confirmed_at,
            )
            record = await _execute_step(job_id, conv_id, marketplace, step, options, snapshot, binding, permit)
            if step == "save_draft" and not (record.get("state") == "draft" and not record.get("error") and record.get("draft_url")):
                break
            # Depop's drafts have no Boost; its live edit does. A List the seller set to boost
            # turns it on with one edit of the listing it just posted.
            if (marketplace == "depop" and step == "publish" and "update" not in steps
                    and (snapshot.get("depop_specifics") or {}).get("boost") is True
                    and record.get("state") == "published" and not record.get("error")):
                from anteroom.services.marketplace_delist import listing_id

                if live_id := listing_id(marketplace, record.get("listing_url")):
                    await _joined_worker_session(
                        _store, conv_id, marketplace, {"listing_id": live_id}, record.get("connection_id"), job_id
                    )
                    steps.append("update")
                else:
                    # Listed, but Boost did not stick: shown on the live row, like Poshmark's Smart Pricing.
                    await _joined_worker_session(
                        _store,
                        conv_id,
                        marketplace,
                        {"error": "Listed on Depop without Boost: Depop did not return the "
                                  "listing link. Turn Boost on with Update."},
                        record.get("connection_id"),
                        job_id,
                    )
            # A confirmed failure with a missing draft can create a replacement in this List.
            if (marketplace in {"depop", "etsy"} and step == "publish" and "save_draft" not in steps
                    and record.get("state") == "not_saved" and not record.get("draft_url")
                    and binding.get("draft_url")):
                steps.extend(["save_draft", "publish"])
    except NativeMarketplaceError:
        # A newer action owns the record; leave it as that action wrote it.
        pass
    except Exception:  # noqa: BLE001 - the job and record still have to end
        log.exception("Direct %s job %s failed", marketplace, job_id)
    finally:
        try:
            await _joined_worker_session(_finish_job, job_id, conv_id, marketplace)
        finally:
            release_api_job(job_id)


async def cancel(conv_id: str, marketplace: Marketplace) -> dict:
    """Stop a running List or Update at its next safe point. The job keeps the slot until the work stops."""
    record = await in_worker_session(_running_record, conv_id, marketplace)
    await request_cancel(record["job_id"], record)
    return (await in_worker_session(lambda db: status(conv_id, db)))[marketplace]


def _running_record(db: Session, conv_id: str, marketplace: str) -> dict:
    record = _record(db, conv_id, marketplace)
    if not _running(db, record):
        raise NativeMarketplaceError(409, f"No {NAMES[marketplace]} action is running.")
    return record


def stop_job(db: Session, job) -> dict | None:
    """Cancel from the jobs list, database step: end a job nothing runs any more and return None, or
    for a live direct job return its record for ``request_cancel``, which the caller awaits holding no session."""
    marketplace = str(job.current_step or "").removeprefix("native_").split("_", 1)[0]
    record = _record(db, job.conversation_id, marketplace) if marketplace in NAMES else {}
    if job_is_live(db, job.id):
        db.commit()
        return record
    JobRepo(db).update_status(job.id, "cancelled", job.current_step, error="Cancelled.")
    mark_interrupted(db, job.id)
    return None


async def request_cancel(job_id: str, record: dict) -> None:
    # Recorded on the job: the Machine running it stops at its next safe point.
    if not await in_worker_session(_record_cancel, job_id, record.get("marketplace")):
        return
    if record.get("operation_id"):
        if record.get("executor") == "cloud":
            from anteroom.services import cloud_marketplace

            await cloud_marketplace.cancel(record["operation_id"])
        else:
            await _send_cancel(record["operation_id"])


def _record_cancel(db: Session, job_id: str, marketplace: str | None) -> bool:
    if not request_job_cancel(db, job_id):
        return False
    JobRepo(db).add_event(job_id, "native_cancel_requested", None, {"marketplace": marketplace})
    return True


# --- Check, Reset and automatic reconcile --------------------------------------

async def _read_result(marketplace: str, record: dict, snapshot: dict, candidate: str | None, job, *,
                       context: dict | None, remember) -> dict | None:
    """Read the action's result from the marketplace (or Chrome/Cloud journal). Never writes the marketplace.

    ``context`` is ``_result_context`` for a Chrome or Cloud marketplace; ``remember`` keeps what eBay
    reports along the way. None means no journal for it: the seller has to look.
    """
    if marketplace == "etsy":
        return await etsy_listings.check(snapshot, record, candidate)
    if marketplace == "ebay":
        from anteroom.services import ebay_listings

        return await ebay_listings.check(record, snapshot, remember)
    if record.get("executor") == "cloud":
        from anteroom.services import cloud_marketplace

        reply = await cloud_marketplace.execute(
            marketplace,
            {
                "type": "marketplace.result",
                "job_id": job.id,
                "message_id": record.get("operation_id"),
                "payload": {
                    "marketplace": marketplace,
                    "operation_id": record.get("operation_id"),
                    "context": context,
                },
            },
            timeout=65,
        )
        if not reply.get("finished") or not isinstance(reply.get("result"), dict):
            return None
        return reply["result"]
    try:
        reply = await browser_bridge.request(job, "marketplace.result", {
            "marketplace": marketplace, "operation_id": record.get("operation_id"), "context": context,
        }, timeout=65)
    except browser_bridge.BrowserBridgeError as exc:
        raise NativeMarketplaceError(502, "Chrome could not check the result. Connect Chrome and check again.") from exc
    if not reply.get("finished") or not isinstance(reply.get("result"), dict):
        return None
    return reply["result"]


async def check_result(conv_id: str, marketplace: Marketplace, body: CheckRequest | None = None, *,
                       expected_job: str | None = None, requested_by: str | None = None) -> dict:
    """Read-only: ask the marketplace what the last action did, and record it.

    The database steps run on worker threads; none holds a connection while the marketplace answers.
    """
    from anteroom.database import claim_in_worker_session

    async def undo_open_check(claimed) -> None:
        rec, _snap, _cand, _ctx, check_id, _mark = claimed
        try:
            await in_worker_session(_fail_check, conv_id, marketplace, rec, check_id, [])
        finally:
            release_api_job(check_id)

    claim_args = (
        (conv_id, marketplace, body, expected_job, requested_by)
        if requested_by is not None
        else (conv_id, marketplace, body, expected_job)
    )
    record, snapshot, candidate, context, check_job_id, mark_before = await claim_in_worker_session(
        _open_check, undo_open_check, *claim_args)
    remembered: list[dict] = []
    try:
        result = await _read_result(marketplace, record, snapshot, candidate, _JobRef(check_job_id),
                                    context=context, remember=remembered.append)
        return await in_worker_session(_settle_check, conv_id, marketplace, record, check_job_id, remembered, result,
                                       mark_before)
    except BaseException:
        await asyncio.shield(in_worker_session(_fail_check, conv_id, marketplace, record, check_job_id, remembered))
        raise
    finally:
        release_api_job(check_job_id)


def _open_check(db: Session, conv_id: str, marketplace: str, body: CheckRequest | None, expected_job: str | None,
                requested_by: str | None = None):
    from anteroom.services.extension_connection import current_extension

    _conversation(db, conv_id)
    record = _record(db, conv_id, marketplace)
    if expected_job and (record.get("job_id") != expected_job or record.get("state") not in UNSETTLED_STATES):
        raise NativeMarketplaceError(409, "This marketplace action has already changed.")
    if not record.get("job_id"):
        raise NativeMarketplaceError(409, (
            "Anteroom has no saved action to check. "
            f"Verify the item's status directly on {NAMES[marketplace]} before making another marketplace change."
        ))
    if _running(db, record):
        raise NativeMarketplaceError(409, f"The {NAMES[marketplace]} action is still running. Wait for it to finish.")
    if record.get("executor") == "cloud":
        from anteroom.services import cloud_sessions

        if not cloud_sessions.has_active_session(marketplace, db):
            raise NativeMarketplaceError(
                409, f"Reconnect {NAMES[marketplace]} in Settings -> Connections to check the result."
            )
    elif marketplace not in API_MARKETPLACES and not current_extension().connected:
        raise NativeMarketplaceError(409, "Connect Chrome to check the result.")
    action_job = JobRepo(db).get(record["job_id"])
    snapshot = action_job.listing_snapshot if action_job and isinstance(action_job.listing_snapshot, dict) else {}
    candidate = draft_url(marketplace, body.draft_url) if body and body.draft_url else record.get("draft_url")
    if record.get("draft_url") and candidate != record["draft_url"]:
        raise NativeMarketplaceError(409, "Check the draft already linked to this listing.")
    context = (None if marketplace in API_MARKETPLACES
               else _result_context(db, conv_id, marketplace, record, snapshot, candidate))
    repo = JobRepo(db)
    with start_gate(db):
        # Mark as listed and reset hold this gate across processes. The record this Check settles against,
        # and the seller's last mark, are read together under it.
        if _record(db, conv_id, marketplace) != record:
            raise NativeMarketplaceError(409, f"The {NAMES[marketplace]} listing changed while the check was starting. Check again.")
        mark_before = _seller_mark(db, conv_id, marketplace)
        if blocking_job(repo, marketplace) is not None:
            raise NativeMarketplaceError(409, "Another automation job is running. Check again when it finishes.")
        # Reading Chrome's journal can open the marketplace tab: hold the slot like any other job.
        check_job = repo.create(conv_id, record.get("revision_id") or "", snapshot, status="dispatched",
                                current_step=f"native_{marketplace}_check", requested_by=requested_by)
        claim_api_job(db, check_job.id)
    return record, snapshot, candidate, context, check_job.id, mark_before


def _seller_mark(db: Session, conv_id: str, marketplace: str) -> dict:
    """The seller's last Mark as listed or not listed here. Each mark carries its own time."""
    from anteroom.services.vendoo_import import parse_notes

    conv = _conversation(db, conv_id)
    # The session may hold this conversation from an earlier read; a mark is committed elsewhere.
    db.refresh(conv, attribute_names=["notes"])
    marks = parse_notes(conv.notes).get("marketplaceMarks")
    mark = marks.get(marketplace) if isinstance(marks, dict) else None
    return mark if isinstance(mark, dict) else {}


def _keep_remembered(
    db: Session,
    conv_id: str,
    marketplace: str,
    remembered: list[dict],
    *,
    connection_id: str | None = None,
    job_id: str | None = None,
) -> None:
    for values in remembered:
        _store(db, conv_id, marketplace, values, connection_id=connection_id, job_id=job_id)


def _settle_check(db: Session, conv_id: str, marketplace: str, record: dict, check_job_id: str,
                  remembered: list[dict], result: dict | None, mark_before: dict | None = None) -> dict:
    # Mark as listed and "I checked it myself" hold this gate across processes for their read and write.
    # Holding it here keeps a seller's mark from landing between this read and its writes.
    with start_gate(db):
        return _settle_check_locked(db, conv_id, marketplace, record, check_job_id, remembered, result, mark_before or {})


def _settle_check_locked(db: Session, conv_id: str, marketplace: str, record: dict, check_job_id: str,
                         remembered: list[dict], result: dict | None, mark_before: dict) -> dict:
    current = _record(db, conv_id, marketplace, job_id=record.get("job_id")) or _record(db, conv_id, marketplace)
    same_action = current.get("job_id") == record.get("job_id")
    if not same_action:
        JobRepo(db).update_status(check_job_id, "completed")
        return current
    # The seller marked this marketplace (listed with a link, or not listed) after the
    # Check opened. What they saw is newer than this read, whatever state it began in.
    marked = same_action and _seller_mark(db, conv_id, marketplace) != mark_before
    # "I checked it myself" settled it after the Check opened. Only a confirmed answer
    # replaces that: a listing that went live must not stay a draft, or the next List
    # would publish a second copy. A confirmed Update still records the price it sent.
    reset = (same_action and not marked
             and record.get("state") in UNSETTLED_STATES and current.get("state") not in UNSETTLED_STATES)
    confirmed = isinstance(result, dict) and result.get("ok") is True
    if reset and confirmed and isinstance(result, dict):
        # Only an answer that would be recorded as settled replaces the reset; one for
        # another draft, or without the listing link, leaves the seller's reset in place.
        try:
            confirmed = _outcome(marketplace, record.get("action") or "", current, result)["state"] not in UNSETTLED_STATES
        except NativeMarketplaceError:
            confirmed = False
    if marked or (reset and not confirmed):
        repo = JobRepo(db)
        if repo.get(record["job_id"]):
            repo.add_event(record["job_id"], "native_check_superseded", f"native_{marketplace}_check", {
                "marketplace": marketplace, "state": current.get("state"), "by": "mark" if marked else "reset",
                "answered": result.get("state") if isinstance(result, dict) else None})
        repo.update_status(check_job_id, "completed")
        return current
    _keep_remembered(
        db,
        conv_id,
        marketplace,
        remembered,
        connection_id=current.get("connection_id"),
        job_id=current.get("job_id"),
    )
    if result is None:
        stored = _store(
            db,
            conv_id,
            marketplace,
            {**_CLEARED_ERROR, "state": "unknown", "error_code": "uncertain",
             "error": CHROME_SILENT.format(name=NAMES[marketplace])},
            connection_id=current.get("connection_id"),
            job_id=current.get("job_id"),
        )
    else:
        stored = _apply_result(db, conv_id, marketplace, record["job_id"], record.get("action") or "", result)
    repo = JobRepo(db)
    action_job = repo.get(record["job_id"])
    settled = stored["state"] not in UNSETTLED_STATES
    if action_job and settled and not stored.get("error"):
        if action_job.status in {"failed", "dispatched"}:
            action_job.status, action_job.last_error = "completed", None
            db.commit()
            repo.add_event(action_job.id, "native_result_verified", action_job.current_step)
    repo.update_status(check_job_id, "completed")
    return stored


def _fail_check(db: Session, conv_id: str, marketplace: str, record: dict, check_job_id: str, remembered: list[dict]) -> None:
    if _record(db, conv_id, marketplace, job_id=record.get("job_id")) == record:
        _keep_remembered(
            db,
            conv_id,
            marketplace,
            remembered,
            connection_id=record.get("connection_id"),
            job_id=record.get("job_id"),
        )
    JobRepo(db).update_status(check_job_id, "failed", error="Check did not finish.")


def reset(conv_id: str, marketplace: Marketplace, db: Session) -> dict:
    """The seller looked on the marketplace themselves. Clear an unconfirmed record; never touch the marketplace."""
    _conversation(db, conv_id)
    with start_gate(db):
        record = _record(db, conv_id, marketplace)
        if record.get("state") not in UNSETTLED_STATES:
            raise NativeMarketplaceError(409, f"Nothing on {NAMES[marketplace]} is waiting to be confirmed.")
        if _running(db, record):
            raise NativeMarketplaceError(409, f"The {NAMES[marketplace]} action is still running. Cancel it first.")
        state = "published" if record.get("action") == "update" else _resting_state(marketplace, record)
        values = {**_CLEARED_ERROR, "state": state, "etsy_pending_write": None}
        if state != "published":
            # Whatever the marketplace holds is not known to match a revision.
            values["revision_id"] = None
        stored = _store(
            db,
            conv_id,
            marketplace,
            values,
            connection_id=record.get("connection_id"),
            job_id=record.get("job_id"),
        )
    if JobRepo(db).get(record["job_id"]):
        JobRepo(db).add_event(record["job_id"], "native_reset", f"native_{marketplace}_{record.get('action')}",
                              {"marketplace": marketplace, "from": record.get("state"), "to": state})
    return stored


def mark_interrupted(db: Session, job_id: str) -> None:
    """A job died with this process or stalled: its record is unconfirmed until checked."""
    repo = MarketplaceListingRepo(db)
    for row in repo.unsettled():
        if row.job_id == job_id and row.state in BUSY_STATES:
            repo.save(
                row.conversation_id,
                row.marketplace,
                {**_CLEARED_ERROR, "state": "unknown", "error": UNKNOWN, "error_code": "uncertain"},
                connection_id=row.connection_id,
                job_id=row.job_id,
                resolve_active_connection=False,
            )


def _auto_check_delay(db: Session, conv_id: str, marketplace: str, job_id: str) -> float | None:
    """Space out completed reads of this action. Offline and busy passes spend no attempt."""
    from anteroom.models.job import Job

    started = db.query(Job.created_at).filter(Job.id == job_id).scalar()
    if not started:
        return None
    checks = (db.query(Job.updated_at).filter(
        Job.conversation_id == conv_id, Job.current_step == f"native_{marketplace}_check",
        Job.created_at >= started, Job.status.in_(("failed", "completed")),
    ).order_by(Job.created_at.desc()).limit(3).all())
    if len(checks) == 3:
        return None
    last_check = checks[0][0] if checks else None
    if last_check is None:
        return 0
    elapsed = (datetime.now(UTC) - last_check.replace(tzinfo=UTC)).total_seconds()
    return max(0, (60 if len(checks) == 1 else 300) - elapsed)


async def reconcile(*, chrome: bool, periodic: bool = False) -> int:
    """Check every unconfirmed record that no job is running. Read-only; never lists or publishes.

    Runs on startup (eBay and Etsy) and when Chrome reconnects (all). A record
    whose check cannot run now (another job holds the slot) waits for the next one.
    """
    checked = 0
    for conv_id, marketplace, job_id in await in_worker_session(_reconcile_targets, chrome, periodic):
        try:
            await check_result(conv_id, marketplace, expected_job=job_id)
            checked += 1
        except NativeMarketplaceError as exc:
            log.info("Reconcile skipped %s for %s: %s", marketplace, conv_id, exc)
        except Exception:  # noqa: BLE001 - one record must not stop the rest
            log.exception("Reconcile failed for %s on %s", conv_id, marketplace)
    return checked


def _reconcile_targets(db: Session, chrome: bool, periodic: bool = False) -> list[tuple[str, str, str]]:
    from anteroom.services import cloud_sessions
    from anteroom.services.extension_connection import current_extension

    targets: list[tuple[str, str, str]] = []
    for row in MarketplaceListingRepo(db).unsettled():
        if not row.job_id or job_is_live(db, row.job_id):
            continue
        if periodic and _auto_check_delay(db, row.conversation_id, row.marketplace, row.job_id) != 0:
            continue
        if row.marketplace in API_MARKETPLACES:
            targets.append((row.conversation_id, row.marketplace, row.job_id))
        elif row.executor == "cloud":
            if cloud_sessions.has_active_session(row.marketplace, db):
                targets.append((row.conversation_id, row.marketplace, row.job_id))
        elif chrome and current_extension().connected:
            targets.append((row.conversation_id, row.marketplace, row.job_id))
    return targets


async def reconcile_after_reconnect() -> None:
    """On Chrome reconnect or a stalled job: settle what Chrome may have finished. Read-only."""
    try:
        await reconcile(chrome=True)
    except Exception:  # noqa: BLE001 - logged; the next reconnect tries again
        log.exception("Reconnect reconcile failed")


def listing_package(snapshot: dict) -> dict | None:
    """Etsy's packed weight (oz) and size (in) from the listing's own package fields."""
    try:
        ounces = float(snapshot.get("weight_lb") or 0) * 16 + float(snapshot.get("weight_oz") or 0)
    except (TypeError, ValueError):
        return None
    sides = [float(side) for side in re.findall(r"\d+(?:\.\d+)?", str(snapshot.get("package_dimensions_in") or ""))]
    if ounces <= 0 or len(sides) != 3 or min(sides) <= 0:
        return None
    return {"item_weight": round(ounces, 2), "item_length": sides[0], "item_width": sides[1], "item_height": sides[2],
            "item_weight_unit": "oz", "item_dimensions_unit": "in"}



POSHMARK_CONDITIONS = ["New With Tags (NWT)", "Like New", "Good", "Fair"]
