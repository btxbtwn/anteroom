"""Reserve and settle seller email deliveries before any network request."""
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from anteroom.models.conversation import new_id, utcnow
from anteroom.models.ownership import LOCAL_USER_ID
from anteroom.models.seller_email import SellerEmailDelivery
from anteroom.services.seller_email_sender import EmailSendResult

TESTS_PER_HOUR = 3
ALERTS_PER_DAY = 20


def remaining_instant_budget(db: Session, owner: str, now: datetime) -> int:
    used = db.scalar(select(func.count()).select_from(SellerEmailDelivery).where(
        SellerEmailDelivery.user_id == owner, SellerEmailDelivery.created_at >= now - timedelta(days=1),
        SellerEmailDelivery.kind.not_in(("test", "daily_digest")), SellerEmailDelivery.status != "skipped",
    )) or 0
    return max(0, ALERTS_PER_DAY - used)


def reserve_delivery(
    db: Session, kind: str, dedup_key: str, daily_limit: int,
    *, included_incidents: Sequence[tuple[str, str]] = (),
) -> str | None:
    if daily_limit <= 0:
        return None
    owner = getattr(db, "user_id", LOCAL_USER_ID)
    moment = utcnow().replace(tzinfo=None)
    since = moment - timedelta(days=1)
    postgres = db.get_bind().dialect.name == "postgresql"
    if postgres:
        # Serialize just the budget reservation across API replicas. Release
        # the transaction before sending the email.
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('anteroom:seller-email-budget', 0))"))
        used = db.scalar(text("SELECT anteroom_private.seller_email_budget_used(:since)"), {"since": since})
    else:
        used = db.scalar(select(func.count()).select_from(SellerEmailDelivery)
                         .where(SellerEmailDelivery.created_at >= since, SellerEmailDelivery.status != "skipped"))
    if used is None or used >= daily_limit:
        return None

    if kind == "test":
        seller_used = db.scalar(select(func.count()).select_from(SellerEmailDelivery).where(
            SellerEmailDelivery.user_id == owner, SellerEmailDelivery.kind == "test",
            SellerEmailDelivery.created_at >= moment - timedelta(hours=1),
        )) or 0
        if seller_used >= TESTS_PER_HOUR:
            return None
    elif kind != "daily_digest" and not remaining_instant_budget(db, owner, moment):
        return None

    insert = pg_insert if postgres else sqlite_insert
    statement = insert(SellerEmailDelivery).values(
        id=new_id(), user_id=owner, kind=kind, dedup_key=dedup_key, created_at=moment,
    ).on_conflict_do_nothing(
        index_elements=[SellerEmailDelivery.user_id, SellerEmailDelivery.kind, SellerEmailDelivery.dedup_key],
        index_where=SellerEmailDelivery.cleared_at.is_(None),
    ).returning(SellerEmailDelivery.id)
    delivery_id = db.scalar(statement)
    if delivery_id is not None and included_incidents:
        db.execute(insert(SellerEmailDelivery).values([
            {"id": new_id(), "user_id": owner, "kind": incident_kind, "dedup_key": key, "status": "skipped",
             "created_at": moment}
            for incident_kind, key in included_incidents
        ]).on_conflict_do_nothing(
            index_elements=[SellerEmailDelivery.user_id, SellerEmailDelivery.kind, SellerEmailDelivery.dedup_key],
            index_where=SellerEmailDelivery.cleared_at.is_(None),
        ))
    db.commit()
    return delivery_id


def settle_delivery(db: Session, delivery_id: str, result: EmailSendResult) -> None:
    db.execute(
        update(SellerEmailDelivery)
        .where(
            SellerEmailDelivery.id == delivery_id,
            SellerEmailDelivery.user_id == getattr(db, "user_id", LOCAL_USER_ID),
            SellerEmailDelivery.status == "pending",
        )
        .values(
            status="sent" if result.accepted else "failed",
            sent_at=utcnow() if result.accepted else None,
            error_class=result.error_class,
        )
    )
    db.commit()
