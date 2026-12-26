"""Seller commands for a listing: price, one field, Depop measurements, department."""

from __future__ import annotations

import copy
from decimal import InvalidOperation
from typing import Any, cast

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy.orm import Session

from anteroom.database import get_db, in_worker_session
from anteroom.repositories.queries import ConversationRepo, ListingRepo

router = APIRouter(tags=["conversations"])

_PUSHABLE = ("ebay", "poshmark", "etsy", "depop", "mercari")


class SetPriceBody(BaseModel):
    price: float
    all_marketplaces: bool = False
    marketplace: str | None = None
    marketplace_price: float | None = None
    push: bool = False
    confirm: StrictBool = False


class FieldBody(BaseModel):
    path: str
    value: Any = None
    clear: bool = False


class MeasurementRow(BaseModel):
    id: str = ""
    label: str = ""
    value: str = ""
    unit: str = "in"


class DepopMeasurementsBody(BaseModel):
    unit: str = "in"
    values: list[MeasurementRow] = Field(default_factory=list)
    clear: bool = False


class DepartmentBody(BaseModel):
    apply: bool = False


def _listing(db: Session, conv_id: str) -> tuple[dict, str]:
    if not ConversationRepo(db).get(conv_id):
        raise HTTPException(404, "Conversation not found")
    current = ListingRepo(db).get_current(conv_id)
    revision = ListingRepo(db).get_revision(current.current_revision_id) if current and current.current_revision_id else None
    if not revision or not isinstance(revision.listing_json, dict):
        raise HTTPException(404, "Generate a listing before editing it.")
    return copy.deepcopy(revision.listing_json), revision.id


def _save(conv_id: str, listing: dict, revision_id: str, db: Session) -> dict:
    from anteroom.repositories.queries import RevisionConflict
    from anteroom.services.listing_editor import save_listing_edit

    try:
        return save_listing_edit(conv_id, listing, db, expected_revision_id=revision_id)
    except RevisionConflict as exc:
        raise HTTPException(409, str(exc)) from exc


def _save_price(db: Session, conv_id: str, body: SetPriceBody) -> dict:
    """Save the new price. With push, also read what is live, in the same session."""
    from anteroom.services.seller_overrides import CANONICAL_PRICE, locked_paths, price_number, set_path

    listing, revision_id = _listing(db, conv_id)
    listing["price"] = price_number(body.price)
    locks = locked_paths(listing)
    if body.all_marketplaces:
        locks = {path for path in locks if path.split(".")[-1].casefold() not in {"price", "poshmarkprice", "buyitnowprice"} and path != "price"}
    market = str(body.marketplace or "").strip().lower()
    if market:
        if market not in CANONICAL_PRICE:
            raise HTTPException(400, f"Unknown marketplace {market}.")
        amount = body.marketplace_price if body.marketplace_price is not None else body.price
        set_path(listing, CANONICAL_PRICE[market], price_number(amount))
        if price_number(amount) != price_number(body.price):
            locks.add(CANONICAL_PRICE[market])
        else:
            locks.discard(CANONICAL_PRICE[market])
    listing["seller_fields"] = sorted(locks)
    saved = _save(conv_id, listing, revision_id, db)
    result = {"market": market, "price": listing["price"], "revision_id": saved.get("revision_id")}
    if body.push:
        from anteroom.services.marketplace_delist import listings as live_listings

        current = ListingRepo(db).get_current(conv_id)
        # The price was saved just above, so the listing has a current revision.
        assert current is not None and current.current_revision_id
        result["current_revision_id"] = current.current_revision_id
        result["live"] = live_listings(db, conv_id)
        if market == "ebay":
            from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
            from anteroom.services.ebay_listing_promotion import has_disabled_live_ad

            result["ebay_promotion_still_on"] = has_disabled_live_ad(
                listing, MarketplaceListingRepo(db).get(conv_id, "ebay"),
            )
    return result


@router.post("/api/conversations/{conv_id}/set-price")
async def set_price(conv_id: str, body: SetPriceBody):
    """Set the item price. Unlocked marketplace prices follow it. Push writes a live listing."""
    from anteroom import sandbox

    if body.push and sandbox.enabled():
        raise HTTPException(403, sandbox.LISTING_DETAIL)
    from anteroom.services.seller_overrides import money

    for amount in (body.price, body.marketplace_price):
        if amount is None:
            continue
        try:
            rounded = money(amount)
        except InvalidOperation:
            rounded = None
        if rounded is None or rounded <= 0:
            raise HTTPException(400, "Enter a price greater than zero.")
    market = str(body.marketplace or "").strip().lower()
    if body.push and market not in _PUSHABLE:
        raise HTTPException(400, f"Name the marketplace to update: one of {', '.join(_PUSHABLE)}.")
    if body.push and body.confirm is not True:
        raise HTTPException(400, "Pushing a price onto a live listing needs confirm=true.")
    # The save ends its session before the update, which waits on Chrome or the marketplace.
    saved = await in_worker_session(_save_price, conv_id, body)
    pushed: list[str] = []
    waiting: list[str] = []
    if body.push:
        from anteroom.services import native_marketplaces as native

        entry = saved["live"].get(market) or {}
        if entry.get("state") != "live" or not entry.get("listing_id"):
            waiting.append(f"{market}: not live")
        else:
            try:
                request = native.ListRequest(revision_id=saved["current_revision_id"], confirm=True)
                if market == "ebay":
                    await native.update_live(conv_id, "ebay", request, promotion_mode="leave")
                    if saved.get("ebay_promotion_still_on"):
                        waiting.append("Promotion is still on at eBay; use Update on eBay to remove it.")
                else:
                    await native.update_live(conv_id, cast(native.Marketplace, market), request)
                pushed.append(market)
            except native.NativeMarketplaceError as exc:
                if exc.status_code == 403:
                    raise HTTPException(403, str(exc)) from exc
                waiting.append(f"{market}: {exc}")
    return {"ok": True, "revision_id": saved["revision_id"], "price": saved["price"], "pushed": pushed, "waiting": waiting}


@router.post("/api/conversations/{conv_id}/fields")
def set_field(conv_id: str, body: FieldBody, db: Session = Depends(get_db)):
    """Set or clear one listing path. The value is locked so a later cleanup does not put the old one back."""
    from anteroom.services.seller_overrides import apply_field_updates

    if not str(body.path or "").strip():
        raise HTTPException(400, "Name the field path to change.")
    listing, revision_id = _listing(db, conv_id)
    apply_field_updates(listing, [{"path": body.path, "value": body.value, "clear": body.clear}])
    saved = _save(conv_id, listing, revision_id, db)
    return {"ok": True, "revision_id": saved.get("revision_id"), "path": body.path}


@router.put("/api/conversations/{conv_id}/depop-measurements")
def set_depop_measurements(conv_id: str, body: DepopMeasurementsBody, db: Session = Depends(get_db)):
    """Set Depop's measurements, or clear them so the stored garment measurements are used again."""
    from anteroom.services.depop_measurements import sync_depop_measurements
    from anteroom.services.seller_overrides import locked_paths
    from anteroom.services.vendoo_import import parse_notes

    listing, revision_id = _listing(db, conv_id)
    locks = locked_paths(listing)
    depop = dict(listing.get("depop_specifics") or {})
    if body.clear or not body.values:
        locks.discard("depop_specifics.measurements")
        listing["seller_fields"] = sorted(locks)
        listing["depop_specifics"] = depop
        depop.pop("measurements", None)
        conv = ConversationRepo(db).get(conv_id)
        sync_depop_measurements(listing, parse_notes(conv.notes if conv is not None else None), force=True)
    else:
        depop["measurements"] = {
            "unit": body.unit or "in",
            "values": [row.model_dump() for row in body.values if str(row.value).strip()],
        }
        listing["depop_specifics"] = depop
        locks.add("depop_specifics.measurements")
        listing["seller_fields"] = sorted(locks)
    saved = _save(conv_id, listing, revision_id, db)
    return {"ok": True, "revision_id": saved.get("revision_id"), "measurements": listing.get("depop_specifics", {}).get("measurements")}


@router.post("/api/conversations/{conv_id}/department/review")
async def department_review(conv_id: str, body: DepartmentBody):
    """Recommend men's, women's, or unisex from the photos. apply writes it onto the draft."""
    from anteroom.services.department_review import review_department

    result = await review_department(conv_id, apply=body.apply)
    if not result.get("ok") and result.get("error") == "Conversation not found":
        raise HTTPException(404, result["error"])
    return result
