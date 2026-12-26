"""What the seller's own sold items say a price drop should be.

The price-drop suggestion used to be constants — 10% off, 15%, a 1.35×
multiple on outside comps — none of which know anything about this seller's
inventory. This reads their own closed sales instead: how long items like this
one took to sell, and how far below the first asking price they ended up.

A cohort is the most specific group with enough closed sales to mean anything:
the same category leaf, else the same brand, else the whole inventory. Under
``MIN_COHORT`` sales the answer is noise, and the caller falls back to the
history-aware percentage.
"""

from __future__ import annotations

import math
import statistics
import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, UTC
from typing import Any

# Four sales is an anecdote; the fifth is the first hint of a pattern.
MIN_COHORT = 5
# A drop this deep in one step is a mistake, whatever the history says.
MAX_STEP_PERCENT = 35.0
# No suggestion ever prices below this share of the first asking price.
MAX_TOTAL_DISCOUNT = 0.6
# Past the typical time-to-sell, keep stepping: half the cohort's discount per
# further cycle, so a listing at triple the usual age is not merely "typical".
OVERDUE_STEP = 0.5
# ...but half of nothing is nothing. A cohort that sells at full ask, or whose
# discounts are not visible, still has to move a listing that has outlived the
# pattern, so every further cycle is worth at least this much.
MIN_OVERDUE_STEP = 0.05


@dataclass(frozen=True)
class SoldOutcome:
    """One closed sale, reduced to what pricing can learn from it."""

    category: str
    brand: str
    first_price: float
    sold_price: float
    days_listed: int | None
    # Whether ``first_price`` is a real asking price this sale moved away from.
    # An item bulk-imported after it sold carries one revision — Vendoo's final
    # price — so "sold at that price" is an artifact of the import, not a sale
    # at full ask, and counting it as 0% off drags the whole cohort to zero.
    discount_known: bool = True

    @property
    def discount(self) -> float:
        """Share off the first asking price, 0.0 when it sold at or above ask."""
        if self.first_price <= 0 or self.sold_price <= 0:
            return 0.0
        return max(0.0, 1.0 - self.sold_price / self.first_price)


@dataclass(frozen=True)
class CohortStats:
    """The pricing story a group of closed sales tells."""

    scope: str
    label: str
    count: int
    # None when too few of these sales show what they moved off — see
    # ``SoldOutcome.discount_known``. Time-to-sell still stands on its own.
    median_discount: float | None
    median_days: float | None
    discount_count: int = 0

    def describe(self) -> str:
        days = (
            f" after about {round(self.median_days)} days"
            if self.median_days is not None
            else ""
        )
        if self.median_discount is None:
            return f"Your {self.label} sell{days} ({self.count} sold)."
        return (
            f"Your {self.label} sell at {self.median_discount * 100:.0f}% off"
            f"{days} ({self.count} sold)."
        )


def category_leaf(value: Any) -> str:
    """The last segment of a category path, which is the part worth grouping on."""
    if isinstance(value, list):
        parts = [str(part).strip() for part in value if str(part).strip()]
        return parts[-1].lower() if parts else ""
    text = str(value or "").strip()
    return text.split(">")[-1].strip().lower()


def _median(values: list[float]) -> float | None:
    return float(statistics.median(values)) if values else None


def cohort_stats(outcomes: list[SoldOutcome], *, scope: str, label: str) -> CohortStats | None:
    """Median discount and time-to-sell, or None when the group is too thin."""
    usable = [outcome for outcome in outcomes if outcome.first_price > 0 and outcome.sold_price > 0]
    if len(usable) < MIN_COHORT:
        return None
    # Only sales that show what they moved off can speak to discount; the rest
    # still time the market. A thin discount sample is left as None rather than
    # averaged in as zero, which would read as "these sell at full ask".
    told = [outcome for outcome in usable if outcome.discount_known]
    discount = _median([outcome.discount for outcome in told]) if len(told) >= MIN_COHORT else None
    days = _median([float(o.days_listed) for o in usable if o.days_listed is not None])
    if discount is None and days is None:
        return None
    return CohortStats(
        scope=scope,
        label=label,
        count=len(usable),
        median_discount=discount,
        median_days=days,
        discount_count=len(told),
    )


def pick_cohort(
    outcomes: list[SoldOutcome],
    *,
    category: str,
    brand: str,
) -> CohortStats | None:
    """The most specific group with enough closed sales behind it.

    Specific beats broad, but a group that can only time the market loses to a
    broader one that also knows what prices had to move — otherwise a category
    full of after-the-fact imports hides every discount the seller ever took.
    """
    found: list[CohortStats] = []
    leaf = category_leaf(category)
    if leaf:
        same_category = [o for o in outcomes if o.category == leaf]
        stats = cohort_stats(same_category, scope="category", label=leaf)
        if stats:
            if stats.median_discount is not None:
                return stats
            found.append(stats)
    name = str(brand or "").strip().lower()
    if name:
        same_brand = [o for o in outcomes if o.brand == name]
        stats = cohort_stats(same_brand, scope="brand", label=name.title())
        if stats:
            if stats.median_discount is not None:
                return stats
            found.append(stats)
    everything = cohort_stats(outcomes, scope="all", label="items")
    if everything and everything.median_discount is not None:
        return everything
    if found:
        return found[0]
    return everything


def target_discount(stats: CohortStats, age_days: int | None) -> float:
    """How far below the first asking price this listing should be by now.

    Before the cohort's typical time-to-sell, the target eases toward the
    discount those sales closed at. Past it, the listing has already outlived
    the pattern, so the target keeps stepping beyond that discount — by at
    least ``MIN_OVERDUE_STEP`` a cycle, so a cohort that sells at full ask (or
    one whose discounts are invisible) is not a reason to never cut a listing
    that is months past when its neighbours sold.
    """
    settled = stats.median_discount or 0.0
    if stats.median_days is None or stats.median_days <= 0 or age_days is None:
        return min(MAX_TOTAL_DISCOUNT, settled)
    pace = age_days / stats.median_days
    if pace <= 1.0:
        return min(MAX_TOTAL_DISCOUNT, settled * pace)
    step = max(settled * OVERDUE_STEP, MIN_OVERDUE_STEP)
    return min(MAX_TOTAL_DISCOUNT, settled + (pace - 1.0) * step)


def history_suggestion(
    stats: CohortStats | None,
    *,
    current_price: float,
    first_price: float,
    age_days: int | None,
) -> tuple[int, str] | None:
    """A whole-dollar price grounded in the seller's own sales, and why.

    Returns None when there is no cohort, or when the listing already sits at
    or below where those sales closed — the caller keeps its small default step
    rather than cutting into a price the history does not ask it to cut.
    """
    if stats is None or current_price <= 0:
        return None
    base = first_price if first_price > 0 else current_price
    target = target_discount(stats, age_days)
    wanted = base * (1.0 - target)
    # The cap is a limit on the step, so round it *up* to a whole dollar —
    # truncating it would step further than the cap allows.
    cap = math.ceil(current_price * (1.0 - MAX_STEP_PERCENT / 100.0))
    price = max(math.floor(wanted), cap)
    if price < 1 or price >= current_price:
        return None
    already = max(0.0, 1.0 - current_price / base) * 100
    age = f"{age_days} days in" if age_days is not None else "still listed"
    if already >= 0.5:
        age = f"{age} at {already:.0f}% off"
    overdue = (
        stats.median_days is not None
        and stats.median_days > 0
        and age_days is not None
        and age_days > stats.median_days
    )
    landed = (
        "well past that, so stepping it down."
        if overdue
        else "pricing it where those sales landed."
    )
    return price, f"{stats.describe()} This one is {age} — {landed}"


def _price_of(listing: Any) -> float:
    from anteroom.services.price_drop import listing_price

    amount = listing_price(listing if isinstance(listing, dict) else None)
    return float(amount) if amount else 0.0


def _parse_moment(text: str | datetime) -> datetime | None:
    if not text:
        return None
    try:
        moment = text if isinstance(text, datetime) else datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _days_between(listed: str, sold: str | datetime) -> int | None:
    start, end = _parse_moment(listed), _parse_moment(sold)
    if start is None or end is None:
        return None
    days = int((end - start).total_seconds() // 86_400)
    return days if days >= 0 else None


def listing_age_days(notes: str | None, direct: dict[str, dict], *, now: datetime | None = None) -> int | None:
    """Days the oldest live marketplace listing has been up. ``direct`` is Anteroom's own listings by marketplace."""
    from anteroom.services.imported_listing import oldest_live_listed_at
    from anteroom.services.vendoo_import import parse_notes

    listed = oldest_live_listed_at(parse_notes(notes), direct)
    if not listed:
        return None
    return _days_between(listed, now or datetime.now(UTC))


def _discount_is_evidence(
    *,
    first_price: float,
    sold_price: float,
    first_seen: datetime | None,
    sold_at: str | datetime | None,
) -> bool:
    """Whether this sale can say anything about how far a price had to move.

    Two ways it can. A closing price that differs from the first asking price
    is movement we can see — a drop Studio recorded, or an accepted offer below
    ask. Otherwise the asking price has to be one Studio held *before* the
    sale: an item bulk-imported afterwards carries only Vendoo's closing price,
    so "sold at that price" would be a tautology, not a sale at full ask.
    """
    if sold_price > 0 and first_price > 0 and abs(sold_price - first_price) > 0.005:
        return True
    if first_seen is None or not sold_at:
        return False
    sold_moment = _parse_moment(sold_at)
    if sold_moment is None:
        return False
    seen = first_seen if first_seen.tzinfo else first_seen.replace(tzinfo=UTC)
    return seen < sold_moment


# One whole-workspace scan is enough until something in it changes. The price
# drop dialog asks for this evidence on every open, and the answer only moves
# when a conversation or a revision does — see ``_evidence_fingerprint``.
# Keyed on the engine and the seller, most recently used last. Each entry is a
# few hundred small tuples, so this holds every recently active hosted seller.
_CACHE_LIMIT = 64
_cache_lock = threading.Lock()
_outcome_cache: OrderedDict[tuple, tuple[tuple, list[SoldOutcome]]] = OrderedDict()
# SQLite binds each id in an IN clause as its own variable; older builds stop
# at 999 of them, and a seller with that many sold items is not exotic.
_ID_BATCH = 500


def _evidence_fingerprint(db) -> tuple | None:
    """A cheap stand-in for "the sold items or their prices changed", or None when session writes are pending."""
    from sqlalchemy import func, text

    from anteroom.models.conversation import Conversation
    from anteroom.models.listing import ListingRevision
    from anteroom.models.marketplace_sale import MarketplaceSale

    # On hosted, the seller's change feed already records writes to these
    # tables in one small indexed query instead of three whole-table aggregates.
    from anteroom.services.hosted_database import SellerDatabaseSession

    if isinstance(db, SellerDatabaseSession):
        from anteroom.models.seller_change import TOPIC_BY_TABLE
        from anteroom.services.hosted_read_snapshots import seller_changes

        if db.autoflush:
            db.flush()
        if not bool(db.execute(text("SELECT pg_current_xact_id_if_assigned() IS NULL")).scalar()):
            # Uncommitted writes are not in the change feed yet; do not reuse cached outcomes.
            return None
        topics = tuple(sorted({
            topic for table in ("conversations", "listing_revisions", "marketplace_sales")
            if (topic := TOPIC_BY_TABLE.get(table))
        }))
        changes, _busy = seller_changes(db, topics)
        return ("feed", db.user_id, changes)

    convs = db.query(func.count(Conversation.id), func.max(Conversation.updated_at)).one()
    revs = db.query(func.count(ListingRevision.id), func.max(ListingRevision.created_at)).one()
    sales = db.query(func.count(MarketplaceSale.id), func.sum(MarketplaceSale.financial_revision),
                     func.max(MarketplaceSale.order_observed_at)).one()
    return (convs[0], str(convs[1]), revs[0], str(revs[1]), sales[0], sales[1], str(sales[2]))


def collect_outcomes(db, *, use_cache: bool = True) -> list[SoldOutcome]:
    """Every closed sale in the workspace, as pricing evidence.

    Sales come from the local ledger, including the frozen Vendoo history.
    An item without a closing price uses its last saved asking price.

    Revisions are read from their small stored fields (``inventory_fields``),
    never the full marketplace forms: a workspace of a thousand items holds
    far more listing JSON than a price suggestion needs to look at, and on the
    hosted database every byte of it crosses the network.
    """
    from anteroom.models.listing import ListingRevision
    from anteroom.services.inventory_analytics import load_rows
    from anteroom.services.vendoo_sales_archive import ensure_archived

    ensure_archived(db)
    key = _cache_key(db) if use_cache else None
    fingerprint = _evidence_fingerprint(db) if use_cache else None
    if key is not None and fingerprint is not None:
        with _cache_lock:
            cached = _outcome_cache.get(key)
            if cached and cached[0] == fingerprint:
                _outcome_cache.move_to_end(key)
                return list(cached[1])

    sold = [row for row in load_rows(db) if row.status == "sold"]
    if not sold:
        return _remember(key, fingerprint, [])
    ids = list({row.conversation_id for row in sold})
    revisions: dict[str, list[Any]] = {}
    for start in range(0, len(ids), _ID_BATCH):
        batch = ids[start : start + _ID_BATCH]
        rows = (
            db.query(
                ListingRevision.conversation_id,
                ListingRevision.inventory_fields,
                ListingRevision.created_at,
            )
            .filter(ListingRevision.conversation_id.in_(batch))
            .order_by(ListingRevision.created_at.asc())
            .all()
        )
        for row in rows:
            revisions.setdefault(row.conversation_id, []).append(row)

    outcomes: list[SoldOutcome] = []
    for sale in sold:
        history = revisions.get(sale.conversation_id) or []
        prices = [(_price_of(row.inventory_fields), row.inventory_fields, row.created_at) for row in history]
        priced = [(amount, listing, seen) for amount, listing, seen in prices if amount > 0]
        if not priced:
            continue
        first_price, _first, first_seen = priced[0]
        last_price, last, _last_seen = priced[-1]
        sold_price = sale.sold_price or 0.0
        outcomes.append(
            SoldOutcome(
                category=category_leaf(last.get("category_path") if isinstance(last, dict) else ""),
                brand=str((last or {}).get("brand") or "").strip().lower(),
                first_price=first_price,
                sold_price=sold_price or last_price,
                days_listed=sale.days_listed,
                discount_known=_discount_is_evidence(
                    first_price=first_price,
                    sold_price=sold_price or last_price,
                    first_seen=first_seen,
                    sold_at=sale.sold_at,
                ),
            )
        )
    return _remember(key, fingerprint, outcomes)


def _cache_key(db) -> tuple:
    # The hosted API serves every seller from one engine: the seller is part of the key.
    return (db.get_bind(), getattr(db, "user_id", None))


def _remember(key: tuple | None, fingerprint: tuple | None, outcomes: list[SoldOutcome]):
    if key is None or fingerprint is None:
        return outcomes
    with _cache_lock:
        _outcome_cache[key] = (fingerprint, outcomes)
        _outcome_cache.move_to_end(key)
        while len(_outcome_cache) > _CACHE_LIMIT:
            _outcome_cache.popitem(last=False)
    return list(outcomes)
