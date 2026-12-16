"""Seller-reviewed List, Delist, Relist, Update and Mark as not listed for selected items.

The seller picks the items, the action and the marketplaces, reviews what each
item would do, and confirms once. The browser then sends one request per item,
in order. Each request carries the reviewed marketplaces, revision and review
token, and must still match the item as it is now. Nothing is stored to run
later: closing the review stops the batch, and a failed item is never retried
on its own. List never takes a live listing down; that needs Relist.

Update writes the saved listing onto listings already live, on the named
marketplaces, through the same path as the item's own Update. It never lists
or delists anything. Mark as not listed only changes what Anteroom records: the
marketplace is not contacted and a listing still up there stays up.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from anteroom.database import in_worker_session
from anteroom.models.conversation import Conversation
from anteroom.models.marketplace_listing import LIVE_STATES, UNSETTLED_STATES
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.repositories.queries import JobRepo, ListingRepo
from anteroom.services.api_job_lock import start_gate

MAX_ITEMS = 100
Action = Literal["list", "delist", "relist", "update", "not_listed"]
Name = Literal["ebay", "etsy", "poshmark", "mercari", "depop"]
NAMES = {"ebay": "eBay", "etsy": "Etsy", "poshmark": "Poshmark", "mercari": "Mercari", "depop": "Depop"}
# Items with a bulk action in flight. List and Update run several items at
# once and take turns on each marketplace; any other action holds "*" alone.
SIDE_BY_SIDE_ACTIONS = frozenset({"list", "update"})
_running: set[str] = set()


def _owner() -> str:
    from anteroom.services.service_context import current

    context = current()
    return context.seller_id if context is not None else "local"


def _running_keys(owner: str) -> list[str]:
    # Unprefixed entries are from tests or an older process; treat them as this owner's.
    return [key for key in _running if ":" not in key or key.startswith(f"{owner}:")]


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversation_ids: list[str] = Field(min_length=1, max_length=MAX_ITEMS)
    action: Action
    marketplaces: list[Name] = Field(min_length=1, max_length=len(NAMES))


class PerformRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    conversation_id: str
    action: Action
    marketplaces: list[Name] = Field(min_length=1, max_length=len(NAMES))
    revision_id: str | None
    review_token: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirm: bool = False
    confirmed_ebay_ad_rate: str | None = None


def _name(marketplace: str) -> str:
    return NAMES.get(marketplace, marketplace)


def _target_reason(action: str, marketplace: str, entry: dict, record: dict) -> str | None:
    """Why this marketplace is left out for this item, or None when the action applies."""
    name = _name(marketplace)
    if entry.get("sold_here"):
        return f"Sold on {name}. That listing is left alone."
    if record.get("state") in UNSETTLED_STATES or entry.get("state") == "deleting":
        return f"Check the last {name} action first; Anteroom has not confirmed it."
    live = bool(entry.get("listing_id")) and entry.get("state") != "deleted"
    if action == "update":
        if not live or entry.get("state") != "live":
            return f"Not listed on {name}."
        return None
    if action == "not_listed":
        if not entry:
            return f"Anteroom has no {name} listing recorded for this item."
        return None
    if action == "list":
        if live or record.get("state") in LIVE_STATES:
            return f"Already listed on {name}. Choose Relist to take it down and list it again."
        return None
    if not live:
        return f"Not listed on {name}."
    return None


def _token(action: str, marketplaces: list[str], basis: str) -> str:
    return hashlib.sha256(json.dumps([action, marketplaces, basis]).encode()).hexdigest()


def _detail_marketplaces(detail, action: str) -> set[str]:
    """The marketplaces a per-marketplace result confirms succeeded."""
    names: set[str] = set()
    if isinstance(detail, list):
        for item in detail:
            if not isinstance(item, dict):
                continue
            name = str(item.get("marketplace") or item.get("name") or "").strip()
            if name and item.get("ok") is not False:
                names.add(name)
        return names
    if isinstance(detail, dict):
        for name, item in detail.items():
            if not isinstance(item, dict) or item.get("ok") is False:
                continue
            key = str(name).strip()
            if not key:
                continue
            if action in {"delist", "relist"}:
                if item.get("ok") is True or item.get("state") in {"deleted", "not_listed"}:
                    names.add(key)
            elif action == "not_listed":
                if item.get("ok") is True or item.get("state") == "not_listed":
                    names.add(key)
            else:
                names.add(key)
    return names


def _outcomes(action: str, marketplaces: list[str], result: dict) -> tuple[list[dict], dict, list[str]]:
    """Each named marketplace's own outcome from its confirmed result, never the top-level ok."""
    errors = result.get("errors") or {}
    down = list(result.get("down") or [])
    down_set = set(down)
    detail = result.get("detail")
    confirmed = _detail_marketplaces(detail, action)
    has_detail = isinstance(detail, (list, dict))
    has_partial = bool(down_set or errors)
    success_state = result.get("state")
    if success_state in {"down", "down, needs relist"}:
        success_state = "done"
    outcomes: list[dict] = []
    for name in marketplaces:
        if name in down_set:
            message = errors.get(name) or "the marketplace did not confirm it is listed again"
            outcomes.append({"marketplace": name, "ok": False, "state": "down",
                             "error": f"Taken down and not relisted on {_name(name)}: {message}"})
        elif name in errors:
            outcomes.append({"marketplace": name, "ok": False, "state": "failed",
                             "error": str(errors[name])})
        elif name in confirmed or result.get("ok") or (has_partial and not has_detail):
            outcomes.append({"marketplace": name, "ok": True, "state": success_state or "done", "error": None})
        else:
            outcomes.append({"marketplace": name, "ok": False, "state": "failed",
                             "error": result.get("error") or f"{_name(name)} did not confirm this action."})
    return outcomes, errors, down


def _same_price(db: Session, marketplace: str, record: dict, revision_id: str | None) -> bool:
    from anteroom.services.seller_overrides import money, price_for

    listed_price = money(record.get("listed_price"))
    if listed_price is None:
        # Legacy records without a confirmed price still rely on revision identity.
        return True
    revision = ListingRepo(db).get_revision(revision_id)
    current_price = money(price_for(revision.listing_json if revision else None, marketplace))
    return current_price is None or current_price == listed_price


def review_row(db: Session, conv_id: str, action: str, marketplaces: list[str]) -> dict:
    """What ``action`` would do for one item on the named marketplaces, with a token for exactly that."""
    from anteroom.services.automations import approval_snapshot
    from anteroom.services.marketplace_delist import listings

    conv = db.get(Conversation, conv_id, populate_existing=True)
    row = {"conversation_id": conv_id, "title": None, "action": action, "revision_id": None,
           "marketplaces": [], "skipped": [], "skip_reason": None, "review_token": None}
    if conv is None:
        row["skip_reason"] = "This item is no longer in Anteroom."
        return row
    row["title"] = conv.title or "Untitled item"
    listing = ListingRepo(db).get_current(conv_id)
    row["revision_id"] = listing.current_revision_id if listing else None
    if action not in ("delist", "not_listed"):
        if conv.status == "sold":
            row["skip_reason"] = "This item has sold. It cannot be listed again."
            return row
        if not row["revision_id"]:
            row["skip_reason"] = "Save a listing for this item first."
            return row
    known = listings(db, conv_id)
    records = MarketplaceListingRepo(db).for_conversation(conv_id)
    removes_ad = False
    if action == "update" and "ebay" in marketplaces:
        from anteroom.services.ebay_listing_promotion import has_disabled_live_ad

        revision = ListingRepo(db).get_revision(row["revision_id"])
        removes_ad = bool(revision and has_disabled_live_ad(revision.listing_json, records.get("ebay") or {}))
    for marketplace in dict.fromkeys(marketplaces):
        record = records.get(marketplace) or {}
        reason = _target_reason(action, marketplace, known.get(marketplace) or {}, record)
        if (not reason and action == "update" and record.get("state") == "published"
                and not (marketplace == "ebay" and removes_ad)
                and record.get("revision_id") and record.get("revision_id") == row["revision_id"]
                and _same_price(db, marketplace, record, row["revision_id"])):
            reason = f"Already up to date on {_name(marketplace)}."
        if reason:
            row["skipped"].append({"marketplace": marketplace, "reason": reason})
        else:
            row["marketplaces"].append(marketplace)
    if not row["marketplaces"]:
        row["skip_reason"] = "Nothing to do on the chosen marketplaces."
        return row
    if "ebay" in row["marketplaces"] and action in {"list", "update", "relist"}:
        from anteroom.services.ebay_listing_promotion import selection
        from anteroom.services.listing_result import ListingProblem

        revision = ListingRepo(db).get_revision(row["revision_id"])
        try:
            selected = selection(revision.listing_json) if revision and isinstance(revision.listing_json, dict) else None
        except ListingProblem as exc:
            row["marketplaces"].remove("ebay")
            row["skipped"].append({"marketplace": "ebay", "reason": str(exc)})
            if not row["marketplaces"]:
                row["skip_reason"] = str(exc)
                return row
        else:
            if selected:
                row["ebay_ad_rate"] = str(selected[1])
            elif removes_ad:
                row["ebay_remove_promotion"] = True
    basis, _targets = approval_snapshot(db, conv_id, row["marketplaces"], includes_prices=action in {"list", "relist", "update"})
    if row.get("ebay_remove_promotion"):
        basis += ":remove-ebay-promotion"
    row["review_token"] = _token(action, row["marketplaces"], basis)
    return row


def preview(db: Session, body: PreviewRequest) -> dict:
    """Review only. Nothing is sent to a marketplace."""
    marketplaces: list[str] = [*dict.fromkeys(body.marketplaces)]
    from anteroom.services.pricing_rules import freeze_active_rules

    with freeze_active_rules():
        return {"action": body.action, "marketplaces": marketplaces,
                "rows": [review_row(db, conv_id, body.action, marketplaces) for conv_id in dict.fromkeys(body.conversation_ids)]}


async def perform(body: PerformRequest) -> dict:
    """One reviewed item. Every marketplace named is tried once; nothing retries."""
    from anteroom.services.automations import AutomationBusy, AutomationError
    from anteroom.services.pricing_rules import active_rules, freeze_active_rules

    if body.confirm is not True:
        raise HTTPException(400, "Review and confirm this marketplace action first.")
    side_by_side = body.action in SIDE_BY_SIDE_ACTIONS
    owner = _owner()
    active = _running_keys(owner)
    item_key = f"{owner}:{body.conversation_id}"
    wildcard_key = f"{owner}:*"
    if item_key in _running or wildcard_key in _running or (active and not side_by_side):
        raise HTTPException(409, "Another marketplace action is running. Wait for it to finish.")
    key = item_key if side_by_side else wildcard_key
    _running.add(key)
    try:
        with freeze_active_rules(await asyncio.to_thread(active_rules)):
            await in_worker_session(_check_reviewed, body, side_by_side)
            try:
                result = await _dispatch(body)
            except AutomationBusy as exc:
                raise HTTPException(409, str(exc) or "A marketplace job is running. Wait for it to finish.") from exc
            except AutomationError as exc:
                raise HTTPException(exc.status_code, exc.detail) from exc
    finally:
        _running.discard(key)
    outcomes, errors, down = _outcomes(body.action, list(body.marketplaces), result)
    error = result.get("error")
    if any(outcome["state"] == "down" for outcome in outcomes):
        error = "; ".join(outcome["error"] for outcome in outcomes if outcome["state"] == "down")
    return {"conversation_id": body.conversation_id, "action": body.action, "marketplaces": list(body.marketplaces),
            "ok": bool(result.get("ok")), "state": result.get("state"), "error": error,
            "errors": errors, "down": down, "results": outcomes}


def _check_reviewed(db: Session, body: PerformRequest, side_by_side: bool) -> None:
    """The item still matches what the seller reviewed, and nothing blocks the action."""
    from anteroom.services.native_marketplaces import blocking_job
    from anteroom.services.service_context import current

    with start_gate():
        if current() is not None:
            from anteroom.services.background_tasks import require_idle

            require_idle(db, body.conversation_id)
        repo = JobRepo(db)
        if blocking_job(repo, None) if side_by_side else repo.get_active():
            raise HTTPException(409, "A marketplace job is running. Wait for it to finish.")
        current = review_row(db, body.conversation_id, body.action, list(body.marketplaces))
        if current["skip_reason"] or current["skipped"]:
            reasons = [current["skip_reason"]] if current["skip_reason"] else [entry["reason"] for entry in current["skipped"]]
            raise HTTPException(409, " ".join(reasons) + " Review again.")
        if (current["marketplaces"] != list(body.marketplaces) or current["revision_id"] != body.revision_id
                or current["review_token"] != body.review_token):
            raise HTTPException(409, "The item, its photos, marketplace links or pricing rules changed since the review. Review again.")
        if (rate := current.get("ebay_ad_rate")) is not None and body.confirmed_ebay_ad_rate != rate:
            raise HTTPException(409, f"Confirm the saved {rate}% eBay ad rate. Review again.")


async def _dispatch(body: PerformRequest) -> dict:
    from anteroom.services import automation_actions

    marketplaces: list[str] = [*body.marketplaces]
    rate = body.confirmed_ebay_ad_rate if "ebay" in marketplaces else None
    if body.action == "list":
        return await automation_actions.publish_revision(body.conversation_id, marketplaces, body.revision_id,
                                                        confirmed_ebay_ad_rate=rate)
    if body.action == "update":
        return await automation_actions.update_revision(body.conversation_id, marketplaces, body.revision_id,
                                                       confirmed_ebay_ad_rate=rate)
    if body.action == "not_listed":
        return await in_worker_session(_mark_not_listed, body.conversation_id, marketplaces)
    item = {"conversation_id": body.conversation_id}
    return await automation_actions.perform(item, {"type": body.action}, marketplaces, body.revision_id, confirm=True,
                                            confirmed_ebay_ad_rate=rate)


def _mark_not_listed(db: Session, conv_id: str, marketplaces: list[str]) -> dict:
    """Record each named marketplace as not listed. Nothing is sent to the marketplace."""
    from anteroom.services.marketplace_delist import DelistError, mark

    errors: dict[str, str] = {}
    for name in marketplaces:
        try:
            mark(db, conv_id, name, "not_listed")
        except DelistError as exc:
            db.rollback()
            errors[name] = str(exc)
    detail = [{"marketplace": name, "ok": True} for name in marketplaces if name not in errors]
    if errors:
        return {"ok": False, "error": "; ".join(f"{_name(name)}: {error}" for name, error in errors.items()),
                "errors": errors, "detail": detail}
    return {"ok": True, "state": "not_listed", "detail": detail}
