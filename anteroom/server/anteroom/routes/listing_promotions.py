"""Seller-confirmed shares and offers to likers. No listing, publishing or delisting here."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from anteroom.database import get_db
from anteroom.services import listing_promotions
from anteroom.services.listing_promotions import PromotionError
from anteroom.services.marketplace_write_permit import StrictTrue

router = APIRouter(prefix="/api/promotions", tags=["promotions"])
Marketplace = Literal["poshmark", "mercari", "depop"]


class FloorsRequest(BaseModel):
    conversation_ids: list[str] = Field(min_length=1, max_length=listing_promotions.MAX_ITEMS)
    marketplace: Marketplace


class SaveFloorsRequest(BaseModel):
    marketplace: Marketplace
    floors: dict[str, Annotated[str, Field(max_length=20)]] = Field(min_length=1, max_length=listing_promotions.MAX_ITEMS)


class PreviewRequest(BaseModel):
    conversation_ids: list[str] = Field(min_length=1, max_length=listing_promotions.MAX_ITEMS)
    marketplace: Marketplace
    action: Literal["share", "offer"]
    discount_percent: Annotated[int, Field(strict=True, ge=1, le=99)] | None = None
    floors: dict[str, Annotated[str, Field(max_length=20)]] = Field(default_factory=dict)


class PerformRequest(BaseModel):
    confirm: StrictTrue
    # Offers only: one of the reviewed shipping discount IDs, or "none".
    shipping_discount_id: Annotated[str, Field(max_length=40)] | None = None


class Confirm(BaseModel):
    confirm: StrictTrue


def _error(exc: PromotionError) -> HTTPException:
    return HTTPException(exc.status_code, str(exc))


@router.get("")
def history(db: Session = Depends(get_db, scope="function")):
    return {"supported": {name: sorted(actions) for name, actions in listing_promotions.SUPPORTED.items()},
            "awaiting_capture": {name: sorted(actions) for name, actions in listing_promotions.AWAITING_CAPTURE.items()},
            "history": listing_promotions.history(db)}


@router.post("/floors")
def floors(body: FloorsRequest, db: Session = Depends(get_db, scope="function")):
    return listing_promotions.floors(db, body.conversation_ids, body.marketplace)


@router.put("/floors")
def save_floors(body: SaveFloorsRequest, db: Session = Depends(get_db, scope="function")):
    try:
        return listing_promotions.save_floors(db, body.marketplace, body.floors)
    except PromotionError as exc:
        raise _error(exc) from exc


@router.post("/preview")
async def preview(body: PreviewRequest):
    try:
        return await listing_promotions.preview(body.conversation_ids, body.marketplace, body.action,
                                                body.discount_percent, body.floors)
    except PromotionError as exc:
        raise _error(exc) from exc


@router.post("/{promotion_id}/perform")
async def perform(promotion_id: str, body: PerformRequest):
    try:
        return await listing_promotions.perform(promotion_id, body.shipping_discount_id)
    except PromotionError as exc:
        raise _error(exc) from exc


@router.post("/{promotion_id}/check")
async def check(promotion_id: str):
    try:
        return await listing_promotions.check(promotion_id)
    except PromotionError as exc:
        raise _error(exc) from exc


@router.post("/{promotion_id}/checked")
def mark_checked(promotion_id: str, body: Confirm, db: Session = Depends(get_db, scope="function")):
    try:
        return listing_promotions.mark_checked(db, promotion_id)
    except PromotionError as exc:
        raise _error(exc) from exc
