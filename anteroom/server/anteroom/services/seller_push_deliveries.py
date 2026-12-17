"""Reserve, send and settle seller push deliveries without retry loops."""
from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from anteroom.models.conversation import new_id, utcnow
from anteroom.models.push_notification import SellerPushDelivery
from anteroom.services.apns_sender import APNsSender, PushMessage, PushSendResult

ALERTS_PER_DAY = 20
TESTS_PER_HOUR = 3


@dataclass(frozen=True)
class PushDispatchOutcome:
    accepted: bool
    error_class: str | None
    invalid_tokens: tuple[str, ...] = ()


def remaining_budget(db: Session, owner: str, now: datetime) -> int:
    used = db.scalar(select(func.count()).select_from(SellerPushDelivery).where(
        SellerPushDelivery.user_id == owner,
        SellerPushDelivery.kind != "test",
        SellerPushDelivery.created_at >= now - timedelta(days=1),
        SellerPushDelivery.status != "skipped",
    )) or 0
    return max(0, ALERTS_PER_DAY - used)


def reserve_delivery(db: Session, owner: str, kind: str, dedup_key: str, now: datetime) -> str | None:
    """Reserve one delivery before any APNs call. Returns None when deduped or budgeted out."""
    now = now.astimezone(UTC).replace(tzinfo=None) if now.tzinfo else now
    if kind == "test":
        tests = db.scalar(select(func.count()).select_from(SellerPushDelivery).where(
            SellerPushDelivery.user_id == owner,
            SellerPushDelivery.kind == "test",
            SellerPushDelivery.created_at >= now - timedelta(hours=1),
        )) or 0
        if tests >= TESTS_PER_HOUR:
            return None
    elif not remaining_budget(db, owner, now):
        return None
    postgres = db.get_bind().dialect.name == "postgresql"
    insert = pg_insert if postgres else sqlite_insert
    statement = insert(SellerPushDelivery).values(
        id=new_id(), user_id=owner, kind=kind, dedup_key=dedup_key, created_at=now,
    ).on_conflict_do_nothing(
        index_elements=[SellerPushDelivery.user_id, SellerPushDelivery.kind, SellerPushDelivery.dedup_key],
        index_where=SellerPushDelivery.cleared_at.is_(None),
    ).returning(SellerPushDelivery.id)
    delivery_id = db.scalar(statement)
    db.commit()
    return delivery_id


def settle_delivery(
    db: Session, owner: str, delivery_id: str, result: PushSendResult,
) -> None:
    db.execute(
        update(SellerPushDelivery)
        .where(
            SellerPushDelivery.id == delivery_id,
            SellerPushDelivery.user_id == owner,
            SellerPushDelivery.status == "pending",
        )
        .values(
            status="sent" if result.accepted else "failed",
            sent_at=utcnow() if result.accepted else None,
            error_class=result.error_class,
        )
    )
    db.commit()


async def dispatch_to_devices(
    sender: APNsSender, tokens: Sequence[str], message: PushMessage, delivery_id: str,
) -> PushDispatchOutcome:
    if not tokens:
        return PushDispatchOutcome(False, "no_devices")
    results = await asyncio.gather(*(
        sender.send(device_token=token, message=message, delivery_id=delivery_id) for token in tokens
    ))
    accepted = any(result.accepted for result in results)
    invalid = tuple(
        token for token, result in zip(tokens, results, strict=True) if result.invalid_token
    )
    error = None
    if not accepted:
        error = next((result.error_class for result in results if result.error_class), "failed")
    return PushDispatchOutcome(accepted, error, invalid)
