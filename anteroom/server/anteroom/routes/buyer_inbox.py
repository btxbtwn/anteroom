"""Seller-scoped buyer inbox reads, syncing, drafting and confirmed replies."""
from __future__ import annotations

import asyncio
import logging

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from anteroom.database import get_db, in_worker_session
from anteroom.routes.api_contract import (
    BuyerOfferApproval,
    BuyerOfferApprovalExecuteInput,
    BuyerOfferApprovalList,
    BuyerOfferApprovalResult,
    BuyerOfferRuleInput,
    BuyerOfferRuleList,
    BuyerOfferRuleView,
    BuyerInboxOfferActionInput,
    BuyerInboxOfferActionResult,
    BuyerInboxDraftInput,
    BuyerInboxDraftResult,
    BuyerInboxList,
    BuyerInboxReplyInput,
    BuyerInboxReplyResult,
    BuyerInboxSyncResult,
    BuyerInboxThreadDetail,
)
from anteroom.services import buyer_inbox

router = APIRouter(prefix="/api/buyer-inbox", tags=["buyer-inbox"])
MAX_DRAFT_SECONDS = 60.0
log = logging.getLogger("anteroom.buyer_inbox")


@router.get("", response_model=BuyerInboxList)
def list_inbox(response: Response, db: Session = Depends(get_db, scope="function")):
    response.headers["Cache-Control"] = "no-store"
    try:
        return buyer_inbox.inbox_list(db)
    except buyer_inbox.InboxError as exc:
        raise HTTPException(401, "A verified seller session is required.") from exc


@router.post("/sync", response_model=list[BuyerInboxSyncResult])
async def sync_inbox(marketplace: str | None = None):
    if marketplace is not None and marketplace not in buyer_inbox.MARKETPLACES:
        raise HTTPException(422, "Choose a connected marketplace.")
    names = (marketplace,) if marketplace else buyer_inbox.MARKETPLACES
    async def one(name: str) -> dict:
        try:
            return await buyer_inbox.sync_marketplace(name)
        except (buyer_inbox.InboxError, httpx.HTTPError, RuntimeError, ValueError, TypeError,
                KeyError, OSError) as exc:
            log.warning("buyer inbox %s refresh failed (%s)", name, type(exc).__name__)
            return {"marketplace": name, "ok": False, "state": "error", "error_code": "network"}

    return list(await asyncio.gather(*(one(name) for name in names)))


@router.get("/threads/{thread_id}", response_model=BuyerInboxThreadDetail)
def read_thread(thread_id: str, response: Response, db: Session = Depends(get_db, scope="function")):
    response.headers["Cache-Control"] = "no-store"
    detail = buyer_inbox.thread_detail(db, thread_id)
    if detail is None:
        raise HTTPException(404, "Buyer conversation not found.")
    return detail


@router.post("/threads/{thread_id}/read", response_model=BuyerInboxThreadDetail)
def mark_thread_read(thread_id: str, response: Response, db: Session = Depends(get_db, scope="function")):
    response.headers["Cache-Control"] = "no-store"
    detail = buyer_inbox.thread_detail(db, thread_id, mark_read=True)
    if detail is None:
        raise HTTPException(404, "Buyer conversation not found.")
    return detail


def _prepare(db: Session, thread_id: str, message: str, client_request_id: str):
    return buyer_inbox.prepare_reply(db, thread_id, message=message, client_request_id=client_request_id)


@router.get("/offer-rules", response_model=BuyerOfferRuleList)
def get_offer_rules(response: Response, db: Session = Depends(get_db, scope="function")):
    response.headers["Cache-Control"] = "no-store"
    return buyer_inbox.offer_rules(db)


@router.put("/offer-rules/{marketplace}", response_model=BuyerOfferRuleView)
def put_offer_rule(
    marketplace: str, body: BuyerOfferRuleInput, response: Response,
    db: Session = Depends(get_db, scope="function"),
):
    response.headers["Cache-Control"] = "no-store"
    try:
        return buyer_inbox.save_offer_rule(
            db, marketplace, floor_cents=body.floor_cents,
            counter_band_min_cents=body.counter_band_min_cents,
            counter_band_max_cents=body.counter_band_max_cents,
            below_band_action=body.below_band_action,
            enabled=body.enabled, confirm=body.confirm,
        )
    except buyer_inbox.OfferRuleError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/offer-approvals", response_model=BuyerOfferApprovalList)
def get_offer_approvals(
    response: Response, status: str = "pending",
    db: Session = Depends(get_db, scope="function"),
):
    response.headers["Cache-Control"] = "no-store"
    try:
        return buyer_inbox.offer_approvals(db, status=status)
    except buyer_inbox.OfferRuleError as exc:
        raise HTTPException(422, str(exc)) from exc


def _prepare_approval(db: Session, approval_id: str, client_request_id: str):
    return buyer_inbox.prepare_approval_action(db, approval_id, client_request_id)


@router.post("/offer-approvals/{approval_id}/execute", response_model=BuyerOfferApprovalResult)
async def execute_offer_approval(
    approval_id: str, body: BuyerOfferApprovalExecuteInput, response: Response,
):
    if body.confirm is not True:
        raise HTTPException(409, "Confirm this offer action before sending it.")
    response.headers["Cache-Control"] = "no-store"
    try:
        prepared = await in_worker_session(
            _prepare_approval, approval_id, body.client_request_id,
        )
    except buyer_inbox.OfferActionError as exc:
        raise HTTPException(409, str(exc)) from exc
    if prepared is None:
        raise HTTPException(404, "Offer approval not found.")
    if prepared.get("existing"):
        action = prepared.get("action")
        return BuyerOfferApprovalResult(
            approval=prepared["approval"], action=action,
            sent=bool(action and action.get("status") == "sent"),
        )
    outcome = buyer_inbox.OfferActionOutcome("unconfirmed", "unconfirmed")
    try:
        outcome = await buyer_inbox.deliver_offer_action(prepared)
    finally:
        settled = await in_worker_session(
            buyer_inbox.settle_offer_approval, approval_id, prepared["action_id"],
            outcome.status, outcome.error_class, outcome.external_receipt_id,
        )
    if settled is None:
        raise HTTPException(404, "Offer approval not found.")
    return BuyerOfferApprovalResult(
        approval=settled["approval"], action=settled.get("action"), sent=settled["sent"],
    )


@router.post("/offer-approvals/{approval_id}/dismiss", response_model=BuyerOfferApproval)
def dismiss_offer_approval(
    approval_id: str, response: Response, db: Session = Depends(get_db, scope="function"),
):
    response.headers["Cache-Control"] = "no-store"
    try:
        result = buyer_inbox.dismiss_offer_approval(db, approval_id)
    except buyer_inbox.OfferActionError as exc:
        raise HTTPException(409, str(exc)) from exc
    if result is None:
        raise HTTPException(404, "Offer approval not found.")
    return result


def _prepare_offer_action(
    db: Session, thread_id: str, message_id: str, action: str,
    counter_amount_cents: int | None, client_request_id: str,
):
    return buyer_inbox.prepare_offer_action(
        db, thread_id, message_id, action=action,
        counter_amount_cents=counter_amount_cents, client_request_id=client_request_id,
    )


@router.post(
    "/threads/{thread_id}/offers/{message_id}/action",
    response_model=BuyerInboxOfferActionResult,
)
async def act_on_offer(
    thread_id: str, message_id: str, body: BuyerInboxOfferActionInput, response: Response,
):
    if body.confirm is not True:
        raise HTTPException(409, "Confirm this offer action before sending it.")
    response.headers["Cache-Control"] = "no-store"
    try:
        prepared = await in_worker_session(
            _prepare_offer_action, thread_id, message_id, body.action,
            body.counter_amount_cents, body.client_request_id,
        )
    except buyer_inbox.OfferActionError as exc:
        raise HTTPException(409, str(exc)) from exc
    except buyer_inbox.InboxError as exc:
        raise HTTPException(422, str(exc)) from exc
    if prepared is None:
        raise HTTPException(404, "Buyer offer not found.")
    if prepared.get("existing"):
        action = prepared["action"]
        return BuyerInboxOfferActionResult(action=action, sent=action["status"] == "sent")
    outcome = buyer_inbox.OfferActionOutcome("unconfirmed", "unconfirmed")
    try:
        outcome = await buyer_inbox.deliver_offer_action(prepared)
    finally:
        settled = await in_worker_session(
            buyer_inbox.settle_offer_action, prepared["action_id"], outcome.status,
            outcome.error_class, outcome.external_receipt_id,
        )
    if settled is None:
        raise HTTPException(404, "Buyer offer not found.")
    return BuyerInboxOfferActionResult(action=settled, sent=settled["status"] == "sent")


@router.post("/threads/{thread_id}/reply", response_model=BuyerInboxReplyResult)
async def reply_to_thread(thread_id: str, body: BuyerInboxReplyInput, response: Response):
    if body.confirm is not True:
        raise HTTPException(409, "Confirm sending this reply to the buyer.")
    response.headers["Cache-Control"] = "no-store"
    try:
        prepared = await in_worker_session(_prepare, thread_id, body.message, body.client_request_id)
    except buyer_inbox.InboxError as exc:
        raise HTTPException(422, str(exc)) from exc
    if prepared is None:
        raise HTTPException(404, "Buyer conversation not found.")
    if prepared.get("existing"):
        return BuyerInboxReplyResult(
            id=prepared["reply_id"], status=prepared["status"], error_class=prepared.get("error_class"),
            external_message_id=prepared.get("external_message_id"), sent=prepared["status"] == "sent",
        )
    outcome = buyer_inbox.ReplyOutcome("unconfirmed", "unconfirmed")
    try:
        outcome = await buyer_inbox.deliver_reply(prepared)
    finally:
        await in_worker_session(
            buyer_inbox.settle_reply, prepared["reply_id"], outcome.status,
            outcome.error_class, outcome.external_message_id,
        )
    return BuyerInboxReplyResult(
        id=prepared["reply_id"], status=outcome.status, error_class=outcome.error_class,
        external_message_id=outcome.external_message_id, sent=outcome.status == "sent",
    )


@router.post("/threads/{thread_id}/draft", response_model=BuyerInboxDraftResult)
async def draft_reply(thread_id: str, body: BuyerInboxDraftInput, response: Response):
    response.headers["Cache-Control"] = "no-store"
    messages = await in_worker_session(buyer_inbox.draft_messages, thread_id, body.tone)
    if messages is None:
        raise HTTPException(404, "Buyer conversation not found.")
    try:
        provider = await asyncio.to_thread(_provider)
    except (RuntimeError, OSError, ValueError, TypeError, KeyError, ImportError) as exc:
        raise HTTPException(503, str(exc)) from exc
    from anteroom.providers.xiaomi_mimo import unpack_stream_item

    text = ""
    try:
        async with asyncio.timeout(MAX_DRAFT_SECONDS):
            async for item in provider.chat(messages, stream=True):
                kind, piece = unpack_stream_item(item)
                if kind == "text" and piece:
                    text += piece
    except TimeoutError as exc:
        raise HTTPException(504, "The draft took too long. Try again.") from exc
    except (RuntimeError, OSError, ValueError, TypeError, KeyError, httpx.HTTPError) as exc:
        raise HTTPException(502, "The AI provider could not draft a reply. Try again.") from exc
    draft = " ".join(text.split())[:4000]
    if not draft:
        raise HTTPException(502, "The AI provider returned no draft. Try again.")
    return BuyerInboxDraftResult(draft=draft)


def _provider():
    from anteroom.services.listing_provider import get_listing_provider

    provider = get_listing_provider()
    if provider is None:
        raise RuntimeError("Connect an AI provider to draft a reply.")
    return provider
