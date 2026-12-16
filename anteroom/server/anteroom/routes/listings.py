from __future__ import annotations

import asyncio
import copy
import json
import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from anteroom.database import get_db
from anteroom.routes.api_contract import (
    SCHEDULE_REFUSED,
    DraftHoldInput,
    DraftSchedule,
    DraftScheduleInput,
    ReadyToListInput,
    CONFLICT,
    NOT_FOUND,
    ListingDocument,
    ListingSave,
    ListingSaveResult,
    ListingValidation,
)
from anteroom.services.etsy_fields import etsy_eligible
from anteroom.services.hosted_limits import limit_seller_submissions
from anteroom.services.photo_roles import roles_for_conversation
from anteroom.services.validation import validate_listing
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.repositories.queries import ListingRepo, ConversationRepo
from anteroom.services import generation_feedback, price_markdown
from anteroom.services.price_drop import build_preview
from anteroom.services.price_markdown import PriceDropError, current_listing, listing_busy

router = APIRouter(tags=["listings"])
log = logging.getLogger(__name__)


@router.get("/api/generation-feedback")
def generation_feedback_summary(db: Session = Depends(get_db)):
    return generation_feedback.feedback_summary(db)


@router.get("/api/conversations/{conv_id}/generation-feedback")
def get_generation_feedback(conv_id: str, db: Session = Depends(get_db)):
    return generation_feedback.feedback_for(db, conv_id)


@router.put("/api/conversations/{conv_id}/generation-feedback")
def put_generation_feedback(conv_id: str, body: generation_feedback.FeedbackInput, db: Session = Depends(get_db)):
    return generation_feedback.save_feedback(db, conv_id, body)


@router.get("/api/conversations/{conv_id}/listing", response_model=ListingDocument, responses=NOT_FOUND)
def get_listing(conv_id: str, db: Session = Depends(get_db)):
    conv_repo = ConversationRepo(db)
    if not conv_repo.get(conv_id):
        raise HTTPException(404, "Conversation not found")

    listing_repo = ListingRepo(db)
    latest = listing_repo.latest_revision(conv_id)

    current = listing_repo.get_current(conv_id)
    revision_id = current.current_revision_id if current else None

    listing_data = {}
    if latest:
        listing_data = copy.deepcopy(latest.listing_json)

    photos = conv_repo.get_photos(conv_id)
    photo_count = len(photos)
    photo_roles = roles_for_conversation(db, conv_id, photos)
    # Validation can normalize its input. Return the saved values unchanged;
    # opening a listing must not look like a seller edit on the next save.
    validation = validate_listing(copy.deepcopy(listing_data), photo_count, require_photos=True,
                                  photo_roles=photo_roles)

    return ListingDocument(
        conversation_id=conv_id,
        current_revision_id=revision_id,
        listing=listing_data,
        revision_count=listing_repo.revision_count(conv_id),
        can_send=validation.can_send,
        errors=validation.errors,
        warnings=validation.warnings,
        etsy_eligible=etsy_eligible(listing_data) if listing_data else True,
    )


@router.put("/api/conversations/{conv_id}/listing", response_model=ListingSaveResult, responses={**NOT_FOUND, **CONFLICT})
def update_listing(conv_id: str, body: ListingSave, db: Session = Depends(get_db)):
    from anteroom.repositories.queries import RevisionConflict
    from anteroom.services.listing_editor import save_listing_edit

    try:
        return save_listing_edit(conv_id, body.listing, db, expected_revision_id=body.expected_revision_id, seller_form=True)
    except RevisionConflict as exc:
        raise HTTPException(409, "This listing changed. Reload it before saving your edits.") from exc


@router.post("/api/conversations/{conv_id}/listing/validate", response_model=ListingValidation)
def validate(conv_id: str, db: Session = Depends(get_db)):
    conv_repo = ConversationRepo(db)
    if not conv_repo.get(conv_id):
        raise HTTPException(404, "Conversation not found")

    listing_repo = ListingRepo(db)
    latest = listing_repo.latest_revision(conv_id)
    listing_data = copy.deepcopy(latest.listing_json) if latest else {}
    photos = conv_repo.get_photos(conv_id)
    photo_count = len(photos)
    result = validate_listing(listing_data, photo_count, require_photos=True,
                              photo_roles=roles_for_conversation(db, conv_id, photos))

    return ListingValidation(
        valid=result.valid,
        errors=result.errors,
        warnings=result.warnings,
        info=result.info,
        can_send=result.can_send,
    )


@router.get("/api/conversations/{conv_id}/revisions")
def get_revisions(conv_id: str, db: Session = Depends(get_db)):
    listing_repo = ListingRepo(db)
    revisions = listing_repo.revision_summaries(conv_id)
    return [
        {
            "id": r.id,
            "source": r.source,
            "created_at": r.created_at.isoformat() if r.created_at else "",
            "parent_revision_id": r.parent_revision_id,
            "title": r.title if r.title is not None else "",
        }
        for r in revisions
    ]


@router.get("/api/conversations/{conv_id}/revisions/{revision_id}")
def get_revision(conv_id: str, revision_id: str, db: Session = Depends(get_db)):
    target = ListingRepo(db).get_revision(revision_id)
    if not target or target.conversation_id != conv_id:
        raise HTTPException(404, "Revision not found")
    return {"id": target.id, "listing": target.listing_json}


class RevisionRestoreRequest(BaseModel):
    expected_revision_id: str


@router.post("/api/conversations/{conv_id}/revisions/{revision_id}/restore")
def restore_revision(conv_id: str, revision_id: str, body: RevisionRestoreRequest, db: Session = Depends(get_db)):
    listing_repo = ListingRepo(db)
    target = listing_repo.get_revision(revision_id)
    if not target or target.conversation_id != conv_id:
        raise HTTPException(404, "Revision not found")

    current = listing_repo.get_current(conv_id)
    if not current or current.current_revision_id != body.expected_revision_id:
        raise HTTPException(409, "This listing changed while you were comparing revisions. Review it again before restoring.")
    if listing_busy(conv_id, db):
        raise HTTPException(409, "Wait for generation or sending to finish before restoring a revision.")
    result = update_listing(conv_id, ListingSave(listing=copy.deepcopy(target.listing_json),
                                                 expected_revision_id=body.expected_revision_id), db)
    if result["revision_id"] == body.expected_revision_id:
        return result
    restored_revision = listing_repo.get_revision(result["revision_id"])
    assert restored_revision is not None
    restored_revision.source = "restore"
    from anteroom.models.listing_evidence import ListingCorrection
    db.query(ListingCorrection).filter_by(revision_id=result["revision_id"]).update({"source": "restore"})
    db.commit()
    return result


class PriceDropApply(BaseModel):
    price: float = Field(..., gt=0)
    expected_revision_id: str = Field(min_length=1)
    percent: float | None = None
    mode: Literal["percent", "comps", "custom"] = "custom"
    allow_increase: bool = False


def _current_listing(conv_id: str, db: Session) -> tuple[dict, list]:
    try:
        return current_listing(conv_id, db)
    except PriceDropError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


def _preview_inputs(conv_id: str, db: Session) -> tuple[dict, list, str | None, list, int | None, dict | None]:
    from anteroom.services.item_status import sold_units
    from anteroom.services.listing_generate import current_photo_analysis
    from anteroom.services.price_drop import first_listed_price, listing_price
    from anteroom.services.price_floor import PriceFloorReader, restart_context
    from anteroom.services.sell_through import collect_outcomes, listing_age_days

    listing, revisions = _current_listing(conv_id, db)
    conv_repo = ConversationRepo(db)
    analysis = current_photo_analysis(conv_repo, conv_id)
    conv = conv_repo.get(conv_id)
    direct = MarketplaceListingRepo(db).summaries(conv_id).get(conv_id, {})
    age_days = listing_age_days(conv.notes if conv else None, direct)
    sold = sold_units(db, [conv] if conv else []).get(conv_id)
    floor_hits = PriceFloorReader(db, conv_id).hits(
        conv_id, direct, sold_marketplaces=sold.sold_on if sold else (),
    )
    floor_restart = restart_context(
        db,
        conv_id,
        floor_hits,
        first_price=first_listed_price(revisions),
        current_price=listing_price(listing) or 0.0,
    )
    return listing, revisions, analysis, collect_outcomes(db), age_days, floor_restart


@router.post("/api/conversations/{conv_id}/price-drop/preview")
def preview_price_drop(conv_id: str, db: Session = Depends(get_db, scope="function")):
    """History and sell-through suggestion. Does not change the listing.

    Sold comps are a web search that can take minutes; the dialog streams them
    from ``/price-drop/comps`` on top of this.
    """
    listing, revisions, _analysis, outcomes, age_days, floor_restart = _preview_inputs(conv_id, db)
    try:
        return {
            **build_preview(
                listing,
                revisions,
                sold_outcomes=outcomes,
                age_days=age_days,
                price_floor_restart=floor_restart,
            ),
            "revision_id": revisions[0].id,
        }
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/api/conversations/{conv_id}/price-drop/comps", dependencies=[Depends(limit_seller_submissions)])
def stream_price_drop_comps(conv_id: str, db: Session = Depends(get_db, scope="function")):
    """Stream sold comps as each source answers, with the suggestion they imply.

    Events: ``step`` (a search the models ran), ``source`` (JSON: one source's
    state and counts), ``preview`` (JSON: the full preview with the comps so
    far), then ``[DONE]``. Does not change the listing.
    """
    from anteroom.database import in_worker_session
    from anteroom.services import live_trace, subscriptions
    from anteroom.services.comp_research import comps_search_available, stream_sold_comps
    from anteroom.services.price_drop import fields_from_listing
    from anteroom.services.streaming import KEEPALIVE, SSE_HEADERS, sse_event

    listing, revisions, analysis, outcomes, age_days, floor_restart = _preview_inputs(conv_id, db)
    evidence = fields_from_listing(listing)
    charge = subscriptions.charge_comps_refresh(db, conv_id) if comps_search_available() else None
    # Sold comps run for minutes; do not pin a pool connection for the stream.
    db.close()

    def preview(comps_text: str) -> str:
        return json.dumps({**build_preview(
            listing,
            revisions,
            comps_text=comps_text,
            sold_outcomes=outcomes,
            age_days=age_days,
            price_floor_restart=floor_restart,
        ), "revision_id": revisions[0].id})

    async def events():
        queue: asyncio.Queue[str | None] = asyncio.Queue()

        forwarded: dict[str, str] = {}
        got_results = False

        def trace(kind: str, text: str) -> None:
            if kind == "step":
                queue.put_nowait(sse_event("step", text))
            elif kind == "agent":
                # Searches run as parallel agents; their progress and result
                # lines ("Found 8 sold comps") are this dialog's steps.
                state = json.loads(text)
                detail = state.get("detail")
                if detail and forwarded.get(state.get("id")) != detail:
                    forwarded[state.get("id")] = detail
                    queue.put_nowait(sse_event("step", detail))

        async def research() -> None:
            nonlocal got_results
            live_trace.bind(trace)
            try:
                async for event in stream_sold_comps(analysis, evidence):
                    if event.kind == "source":
                        if (event.sold or 0) > 0 or (event.live or 0) > 0:
                            got_results = True
                        queue.put_nowait(sse_event("source", json.dumps({
                            "source": event.source,
                            "state": event.state,
                            "sold": event.sold,
                            "live": event.live,
                            "detail": event.detail,
                        })))
                    else:
                        queue.put_nowait(sse_event("preview", preview(event.text)))
            except Exception as exc:
                queue.put_nowait(sse_event("error", str(exc) or "Sold comps search failed."))
            finally:
                queue.put_nowait(None)

        task = asyncio.create_task(research())
        try:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=10)
                except TimeoutError:
                    yield KEEPALIVE
                    continue
                if item is None:
                    break
                yield item
            yield "data: [DONE]\n\n"
        finally:
            task.cancel()
            if charge is not None and not got_results:
                try:
                    await asyncio.shield(
                        in_worker_session(
                            subscriptions.refund_comps_refresh, conv_id, charge,
                        )
                    )
                except Exception:
                    log.exception("failed to refund %d sold comps credits for %s", charge.credits, conv_id)

    return StreamingResponse(events(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.post("/api/conversations/{conv_id}/price-drop")
def apply_price_drop(conv_id: str, body: PriceDropApply, db: Session = Depends(get_db, scope="function")):
    """Apply a confirmed whole-dollar price; records a ``price_drop`` (or ``price_restart``) revision."""
    try:
        result = price_markdown.apply_price_drop(
            conv_id,
            body.price,
            db,
            expected_revision_id=body.expected_revision_id,
            allow_increase=body.allow_increase,
        )
    except PriceDropError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    return {
        "ok": True,
        "revision_id": result["revision_id"],
        "price": result["price"],
        "previous_price": result["previous_price"],
        "percent": body.percent,
        "mode": body.mode,
        "validation": result["validation"].model_dump(),
    }


class MarkdownPreviewRequest(BaseModel):
    conversation_ids: list[str] = Field(..., min_length=1)


class MarkdownDrop(BaseModel):
    conversation_id: str
    price: float = Field(..., gt=0)
    expected_revision_id: str = Field(min_length=1)


class MarkdownApply(BaseModel):
    drops: list[MarkdownDrop] = Field(..., min_length=1)


@router.post("/api/price-drop/batch/preview")
def preview_markdowns(body: MarkdownPreviewRequest, db: Session = Depends(get_db)):
    """A suggested markdown for each listing, from the seller's own sales. Changes nothing."""
    return {"rows": price_markdown.batch_preview(body.conversation_ids, db)}


@router.post("/api/price-drop/batch")
def apply_markdowns(body: MarkdownApply, db: Session = Depends(get_db)):
    """Save each confirmed price as a ``price_drop`` revision. Never sends to Vendoo."""
    return price_markdown.batch_apply([drop.model_dump() for drop in body.drops], db)



@router.get("/api/conversations/{conv_id}/schedule", response_model=DraftSchedule, responses=SCHEDULE_REFUSED)
def get_draft_schedule(conv_id: str, db: Session = Depends(get_db, scope="function")):
    """Return this draft's ready-to-list toggle and scheduled publish state."""
    from anteroom.services import draft_scheduling

    conv = ConversationRepo(db).get(conv_id)
    if not conv:
        raise HTTPException(404, "Conversation not found")
    return draft_scheduling.get_schedule_view(db, conv_id, conv)


@router.put("/api/conversations/{conv_id}/schedule/ready", response_model=DraftSchedule, responses=SCHEDULE_REFUSED)
def set_draft_ready_to_list(conv_id: str, body: ReadyToListInput, db: Session = Depends(get_db, scope="function")):
    """Mark a validated draft ready to list (or turn it off, which clears any pending schedule)."""
    from anteroom.services import draft_scheduling

    try:
        return draft_scheduling.set_ready_to_list(db, conv_id, body.ready_to_list)
    except draft_scheduling.SchedulePublishError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc


@router.put("/api/conversations/{conv_id}/schedule/hold", response_model=DraftSchedule, responses=SCHEDULE_REFUSED)
def set_draft_hold(conv_id: str, body: DraftHoldInput, db: Session = Depends(get_db, scope="function")):
    """Put a draft on hold with a short reason (it can't be marked ready or scheduled), or clear it with null."""
    from anteroom.services import draft_scheduling

    try:
        return draft_scheduling.set_draft_hold(db, conv_id, body.reason)
    except draft_scheduling.SchedulePublishError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc


@router.post("/api/conversations/{conv_id}/schedule", response_model=DraftSchedule, responses=SCHEDULE_REFUSED)
def schedule_draft_publish(conv_id: str, body: DraftScheduleInput, db: Session = Depends(get_db, scope="function")):
    """Schedule a validated draft for future publishing to named marketplaces."""
    from anteroom.services import draft_scheduling

    try:
        return draft_scheduling.schedule_draft(
            db,
            conv_id,
            publish_at=body.publish_at,
            marketplaces=body.marketplaces,
            confirm=body.confirm,
            confirmed_ebay_ad_rate=body.confirmed_ebay_ad_rate,
            mode=body.mode,
            timezone=body.timezone,
        )
    except draft_scheduling.SchedulePublishError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc


@router.delete("/api/conversations/{conv_id}/schedule", response_model=DraftSchedule, responses=SCHEDULE_REFUSED)
def unschedule_draft_publish(conv_id: str, db: Session = Depends(get_db, scope="function")):
    """Unschedule a pending draft publish."""
    from anteroom.services import draft_scheduling

    try:
        return draft_scheduling.unschedule_draft(db, conv_id)
    except draft_scheduling.SchedulePublishError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

