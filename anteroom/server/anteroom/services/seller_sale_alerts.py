"""Sale synchronization details shared by seller email and push alerts."""
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from anteroom.models.marketplace_sale import SaleSyncEvent
from anteroom.services.marketplace_connections import NAMES as MARKET_NAMES


def sale_sync_events(db: Session, owner: str, sale_ids: list[str]) -> dict[str, list[SaleSyncEvent]]:
    events: dict[str, list[SaleSyncEvent]] = defaultdict(list)
    for event in db.scalars(select(SaleSyncEvent).where(
        SaleSyncEvent.user_id == owner,
        SaleSyncEvent.sale_id.in_(sale_ids),
    ).order_by(SaleSyncEvent.target_marketplace, SaleSyncEvent.action)):
        events[event.sale_id].append(event)
    return events


def sale_sync_status(events: list[SaleSyncEvent]) -> str | None:
    success = {"delist": "delisted", "adjust_quantity": "quantity updated", "mercari_relist": "relisted"}
    outcomes = {"failed": "needs review", "skipped": "skipped", "pending": "pending", "retrying": "retrying"}
    return " · ".join(
        f"{MARKET_NAMES.get(event.target_marketplace, 'Marketplace')} "
        + (success.get(event.action, "updated") if event.status == "succeeded"
           else outcomes.get(event.status, "pending"))
        for event in events
    ) or None
