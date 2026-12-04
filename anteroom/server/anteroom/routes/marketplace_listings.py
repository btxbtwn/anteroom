"""An item's live marketplace listings, and the seller-confirmed Delist."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy.orm import Session

from anteroom.database import get_db, in_worker_session
from anteroom.services import chrome_sales, depop_share_link, marketplace_delist, sales_ledger

router = APIRouter(prefix="/api/conversations/{conv_id}/marketplace-listings", tags=["marketplace-listings"])


class DelistRequest(BaseModel):
    """Marketplaces must be named, and the seller must confirm in the same call."""
    marketplaces: list[str] = Field(min_length=1, max_length=6)
    confirm: StrictBool = False


class MarkRequest(BaseModel):
    """The seller's correction for one marketplace; ``url`` is required to mark it listed."""
    state: str
    url: str | None = Field(default=None, max_length=500)
    # The seller checked: the listing Anteroom deleted is still live there.
    relink_deleted: bool = False
    expected_job_id: str | None = None


@router.get("")
def listings(conv_id: str, db: Session = Depends(get_db, scope="function")):
    try:
        return marketplace_delist.listings(db, conv_id)
    except marketplace_delist.DelistError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


async def _resolve_mark_link(marketplace: str, body: MarkRequest) -> MarkRequest:
    if marketplace == "depop" and body.state == "listed":
        try:
            body.url = await depop_share_link.resolve(body.url)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    return body


@router.post("/{marketplace}/mark")
def mark(conv_id: str, marketplace: str, body: MarkRequest = Depends(_resolve_mark_link),
         db: Session = Depends(get_db, scope="function")):
    try:
        return marketplace_delist.mark(db, conv_id, marketplace, body.state, body.url, body.relink_deleted,
                                      expected_job_id=body.expected_job_id)
    except marketplace_delist.DelistError as exc:
        headers = {"X-Anteroom-Reason": exc.reason} if exc.reason else None
        raise HTTPException(exc.status_code, str(exc), headers=headers) from exc


@router.post("/{marketplace}/check-removal")
def check_removal(conv_id: str, marketplace: str, db: Session = Depends(get_db, scope="function")):
    try:
        return marketplace_delist.request_removal_check(db, conv_id, marketplace)
    except marketplace_delist.DelistError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


# Delist and Check sales wait on marketplaces or Chrome. They take no request session;
# each database step runs on a worker thread with a short session of its own.
@router.post("/delist")
async def delist(conv_id: str, body: DelistRequest):
    try:
        return await marketplace_delist.delist(conv_id, body.marketplaces, body.confirm)
    except marketplace_delist.DelistError as exc:
        headers = {"X-Anteroom-Reason": "marketplace_busy"} if str(exc) == "Another automation job is queued or running. Wait for it to finish." else None
        raise HTTPException(exc.status_code, str(exc), headers=headers) from exc


@router.post("/check-sales")
async def check_sales(conv_id: str):
    """Read this item's live listings for a sale now. Nothing on any marketplace changes."""
    try:
        result = await chrome_sales.check_item(conv_id)
        return {**result, "listings": await in_worker_session(marketplace_delist.listings, conv_id)}
    except marketplace_delist.DelistError as exc:
        # The item can be deleted while its editor is still open.
        raise HTTPException(exc.status_code, str(exc)) from exc


@router.post("/sold")
def record_sale(conv_id: str, body: sales_ledger.SellerSale, db: Session = Depends(get_db, scope="function")):
    """Mark as sold: record the sale and its amounts. Delisting the rest is the seller's separate, confirmed step."""
    try:
        return sales_ledger.record_seller_sale(db, conv_id, body)
    except sales_ledger.LedgerError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    except marketplace_delist.DelistError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
