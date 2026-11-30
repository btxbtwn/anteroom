"""Delete bounded batches of listing history by ID, using stored projections."""
from sqlalchemy import JSON, Text, cast, delete, func, or_, select, type_coerce, union_all
from sqlalchemy.orm import Session, aliased

from anteroom.database import json_text, json_value
from anteroom.models.assistant import AssistantMessage
from anteroom.models.automation import AutomationApproval, MarketplaceRelistLog, ScheduledPublishLog
from anteroom.models.background_task import BackgroundTask
from anteroom.models.conversation import Conversation
from anteroom.models.job import Job, TERMINAL_JOB_STATUSES
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.listing_evidence import ListingCorrection
from anteroom.models.listing_quality import ListingQualityAttempt
from anteroom.models.marketplace_listing import MarketplaceListing

KEEP_UNREFERENCED = 20
BATCH_SIZE = 25


def prune_listing(db: Session, owner: str, conversation_id: str) -> int:
    """Caller owns the short transaction and enters hosted seller scope."""
    conversation = select(Conversation.id).where(
        Conversation.id == conversation_id, Conversation.user_id == owner,
    ).with_for_update(skip_locked=True)
    if db.scalar(conversation) is None:
        return 0

    busy = select(Job.id).where(
        Job.conversation_id == conversation_id, Job.user_id == owner,
        or_(Job.status.is_(None), Job.status.not_in(TERMINAL_JOB_STATUSES)),
    ).exists()
    queued = select(BackgroundTask.id).where(
        BackgroundTask.conversation_id == conversation_id, BackgroundTask.user_id == owner,
        BackgroundTask.status.in_(("queued", "running")),
    ).exists()

    revision = ListingRevision
    child = aliased(ListingRevision)
    slots = func.json_each(ListingQualityAttempt.specific_slots).table_valued("key", "value", joins_implicitly=True)
    proposal = json_value(AssistantMessage.changes, "items")
    elements = func.json_array_elements(proposal) if db.get_bind().dialect.name == "postgresql" else func.json_each(proposal)
    items = elements.table_valued("value", joins_implicitly=True)
    # Check every ID in this seller's scope. In particular, parent links can
    # cross listings after a merge and are used to reconstruct stock.
    pins = union_all(
        select(Listing.current_revision_id).where(Listing.user_id == owner),
        select(Listing.scheduled_revision_id).where(Listing.user_id == owner),
        select(child.parent_revision_id).where(child.user_id == owner),
        select(MarketplaceListing.revision_id).where(MarketplaceListing.user_id == owner),
        select(MarketplaceListing.previous_revision_id).where(MarketplaceListing.user_id == owner),
        select(Job.approved_revision_id).where(Job.user_id == owner),
        select(ListingCorrection.revision_id).where(ListingCorrection.user_id == owner),
        select(ListingQualityAttempt.revision_id).where(ListingQualityAttempt.user_id == owner),
        select(ListingQualityAttempt.generated_revision_id).where(ListingQualityAttempt.user_id == owner),
        select(slots.c.key).select_from(ListingQualityAttempt, slots).where(ListingQualityAttempt.user_id == owner),
        select(AutomationApproval.revision_id).where(AutomationApproval.user_id == owner),
        select(ScheduledPublishLog.revision_id).where(ScheduledPublishLog.user_id == owner),
        select(MarketplaceRelistLog.price_revision_id).where(MarketplaceRelistLog.user_id == owner),
        select(MarketplaceRelistLog.original_revision_id).where(MarketplaceRelistLog.user_id == owner),
        select(json_text(BackgroundTask.payload, "revision_id")).where(BackgroundTask.user_id == owner),
        select(json_text(type_coerce(items.c.value, JSON), "revision_id")).select_from(
            AssistantMessage, items,
        ).where(AssistantMessage.user_id == owner),
    ).subquery()

    # Keep both sides of transitions. Stock can be reconstructed at an old
    # sale date, and price histories read the first/last price, its context,
    # and the time of each change. Only an interior repeat can be discarded.
    order = (revision.created_at.asc().nulls_last(), revision.id)
    fields = {
        "quantity": revision.inventory_quantity,
        "price": cast(json_value(revision.inventory_fields, "price"), Text),
        "brand": cast(json_value(revision.inventory_fields, "brand"), Text),
        "category": cast(json_value(revision.inventory_fields, "category_path"), Text),
    }
    columns = [column.label(name) for name, column in fields.items()]
    for name, column in fields.items():
        columns.extend((func.lag(column).over(order_by=order).label(f"before_{name}"),
                        func.lead(column).over(order_by=order).label(f"after_{name}")))
    history = select(
        revision.id, revision.source, revision.created_at, revision.generation_feedback.is_not(None).label("rated"),
        func.lag(revision.created_at).over(order_by=order).label("before_at"),
        func.lead(revision.created_at).over(order_by=order).label("after_at"),
        func.lead(revision.source).over(order_by=order).label("after_source"),
        *columns,
    ).where(revision.user_id == owner, revision.conversation_id == conversation_id).subquery()
    unreferenced = select(history).where(
        ~history.c.id.in_(select(pins.c.current_revision_id).where(pins.c.current_revision_id.is_not(None))),
    ).order_by(history.c.created_at.desc().nulls_last(), history.c.id.desc()).offset(KEEP_UNREFERENCED).subquery()
    copies = select(unreferenced.c.id).where(
        unreferenced.c.before_at < unreferenced.c.created_at,
        unreferenced.c.created_at < unreferenced.c.after_at,
        unreferenced.c.source.not_in(("model", "generation_finalize", "price_drop", "sale_quantity_sync")),
        unreferenced.c.after_source != "price_drop",
        ~unreferenced.c.rated,
        *(unreferenced.c[name].is_not_distinct_from(neighbor)
          for name in fields for neighbor in (unreferenced.c[f"before_{name}"], unreferenced.c[f"after_{name}"])),
    ).order_by(unreferenced.c.created_at, unreferenced.c.id).limit(BATCH_SIZE)
    return len(db.scalars(delete(revision).where(
        revision.user_id == owner, revision.conversation_id == conversation_id,
        ~busy, ~queued, revision.id.in_(copies),
    ).returning(revision.id).execution_options(synchronize_session=False)).all())
