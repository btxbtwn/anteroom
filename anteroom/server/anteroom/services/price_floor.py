"""Which live inventory rows have hit their Auto-Relist price floor.

Mirrors ``price_consistency.DriftReader``: reads the seller's Auto-Relist rules
once per request, skips the relist log query completely when no rule configures
a price floor, and flags live marketplaces whose completed Auto-Relist landed
at or below that rule's effective floor while the live listing is still there.
"""
from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from anteroom.models.automation import (
    ItemPriceBaseline,
    MarketplaceRelistLog,
    MarketplaceRelistRule,
)
from anteroom.models.marketplace_listing import LIVE_STATES
from anteroom.services.auto_relist import effective_price_floor

# Grace window comparing live listed_at against a completed relist log when
# a legacy MarketplaceListing row lacks listed_price.
_RELIST_TIME_GRACE = timedelta(seconds=120)


@dataclass(frozen=True)
class _RelistFloorRecord:
    latest_price: float | None
    latest_at: datetime | None
    highest_price: float | None


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    aware = value if value.tzinfo else value.replace(tzinfo=UTC)
    return aware.isoformat()


def _naive_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


def _parse_iso(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return _naive_utc(parsed)


def _positive_price(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = round(float(value), 2)
    except (TypeError, ValueError):
        return None
    return amount if amount > 0 else None


class PriceFloorReader:
    """Reads Auto-Relist floors once per request, and relist logs only when a floor exists."""

    def __init__(self, db: Session, conv_id: str | None = None, *, conv_ids: Collection[str] | None = None):
        rules = db.scalars(select(MarketplaceRelistRule)).all()
        self.floors: dict[str, float] = {}
        for rule in rules:
            floor = effective_price_floor(rule)
            if floor is not None:
                self.floors[rule.marketplace] = floor
        self.logs: dict[tuple[str, str], _RelistFloorRecord] = {}
        if not self.floors:
            return
        base = (
            select(
                MarketplaceRelistLog.conversation_id,
                MarketplaceRelistLog.marketplace,
                MarketplaceRelistLog.old_price,
                MarketplaceRelistLog.new_price,
                MarketplaceRelistLog.created_at,
            )
            .where(
                MarketplaceRelistLog.status == "completed",
                MarketplaceRelistLog.marketplace.in_(tuple(self.floors)),
            )
            .order_by(MarketplaceRelistLog.created_at.asc(), MarketplaceRelistLog.id.asc())
        )
        if conv_id is not None:
            statements = [base.where(MarketplaceRelistLog.conversation_id == conv_id)]
        elif conv_ids is not None:
            ids = list(dict.fromkeys(conv_ids))
            if not ids:
                return
            # Keep each IN list under SQLite's variable limit for large shops.
            statements = [
                base.where(MarketplaceRelistLog.conversation_id.in_(ids[start:start + 500]))
                for start in range(0, len(ids), 500)
            ]
        else:
            statements = [base]
        rows = []
        for statement in statements:
            rows.extend(db.execute(statement))
        rows.sort(key=lambda row: (row[4] or datetime.min.replace(tzinfo=UTC), row[0], row[1]))
        for item_id, marketplace, raw_old, raw_new, created_at in rows:
            key = (item_id, marketplace)
            old_price = _positive_price(raw_old)
            new_price = _positive_price(raw_new)
            stamp = _naive_utc(created_at)
            prev = self.logs.get(key)
            if prev is None:
                high_candidates = [p for p in (old_price, new_price) if p is not None]
                highest = max(high_candidates) if high_candidates else None
            elif old_price is not None and prev.latest_price is not None and old_price > prev.latest_price:
                # Price was raised for a fresh cycle before this relist, so start
                # the cycle's high from that new starting price.
                highest = max(p for p in (old_price, new_price) if p is not None)
            else:
                high_candidates = [p for p in (prev.highest_price, old_price, new_price) if p is not None]
                highest = max(high_candidates) if high_candidates else None
            self.logs[key] = _RelistFloorRecord(
                latest_price=new_price,
                latest_at=stamp,
                highest_price=highest,
            )

    def hits(
        self,
        conv_id: str,
        direct: dict[str, dict] | None,
        *,
        sold_marketplaces: Collection[str] = (),
    ) -> list[dict[str, Any]]:
        if not self.floors or not direct:
            return []
        sold = set(sold_marketplaces)
        found: list[dict[str, Any]] = []
        for marketplace, floor in self.floors.items():
            if marketplace in sold:
                continue
            record = direct.get(marketplace)
            if not isinstance(record, dict):
                continue
            if record.get("state") not in LIVE_STATES or record.get("inactive"):
                continue
            log_rec = self.logs.get((conv_id, marketplace))
            if log_rec is None or log_rec.latest_price is None or log_rec.latest_price > floor:
                continue
            live_price = _positive_price(record.get("price"))
            if live_price is None:
                listed_at = _parse_iso(record.get("listed_at"))
                if (
                    listed_at is not None
                    and log_rec.latest_at is not None
                    and listed_at > log_rec.latest_at + _RELIST_TIME_GRACE
                ):
                    continue
                live_price = log_rec.latest_price
            if live_price > floor:
                continue
            found.append({
                "marketplace": marketplace,
                "floor": floor,
                "price": live_price,
                "original_price": log_rec.highest_price,
                "hit_at": _iso(log_rec.latest_at),
            })
        found.sort(key=lambda item: item["marketplace"])
        return found


def restart_context(
    db: Session,
    conv_id: str,
    hits: list[dict[str, Any]],
    *,
    first_price: float | None,
    current_price: float,
) -> dict[str, Any] | None:
    """Floor-restart pricing seed for Regenerate when a listing has hit its Auto-Relist floor."""
    if not hits:
        return None
    floor = max(float(hit["floor"]) for hit in hits)
    baseline = db.get(ItemPriceBaseline, conv_id)
    baseline_price = _positive_price(baseline.original_price) if baseline is not None else None
    candidates = [
        _positive_price(first_price),
        baseline_price,
        _positive_price(current_price),
        *(_positive_price(hit.get("original_price")) for hit in hits),
    ]
    positive = [amount for amount in candidates if amount is not None]
    base_price = max(positive) if positive else current_price
    return {
        "floor": floor,
        "base_price": base_price,
        "marketplaces": [str(hit["marketplace"]) for hit in hits],
    }
