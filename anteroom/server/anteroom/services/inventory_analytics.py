"""Sales and inventory totals from Anteroom's own records and the imported Vendoo history.

Status comes from ``services/item_status.py``. Sales come from the sales
ledger (``marketplace_sales``, with its recorded amounts) and from the Vendoo
sale in each item's notes, one row per order. Price, cost, brand and category
live on the current listing. This reads those and nothing else, then groups
them. It calls no marketplace and not Vendoo.
"""

from __future__ import annotations

import copy
import math
import statistics
import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import inspect as sa_inspect, text

from anteroom.models.seller_change import TOPIC_BY_TABLE

if TYPE_CHECKING:
    from anteroom.services.label_costs import LabelCostSnapshot
    from anteroom.services.sale_events import EventWindow

ANALYTICS_RANGES = ("wtd", "mtd", "ytd", "7d", "30d", "90d", "12m", "all")
_RECENT = 8
_MAX_MONTHS = 18
_MAX_DAILY_DAYS = 31
_MONTHS = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)
_BUSY = {"in_progress", "listing", "failed"}
_VENDOO_STATUSES = {"sold", "active", "draft"}
_AGING = (
    ("Under 2 weeks", 0, 14),
    ("2–4 weeks", 14, 30),
    ("1–2 months", 30, 60),
    ("2–3 months", 60, 90),
    ("Over 3 months", 90, None),
)
# Listings this old with no sale get a deeper cut than the everyday event one.
EVENT_PERCENT = 25
# Deepest first; the first that still covers the item's cost after fees wins.
DEEP_PERCENTS = (40, 35)
# With no cost recorded there is no floor to check, so stay at the shallower cut.
UNKNOWN_COST_PERCENT = 35
# Sale-price bands, low to high, by the lowest price each starts at. Raising the
# average sale price means more of what sells landing in the upper two.
PRICE_TIERS = (
    ("budget", "Under $20", 0.0),
    ("standard", "$20–$34", 20.0),
    ("premium", "$35–$59", 35.0),
    ("high", "$60 and up", 60.0),
)
PREMIUM_PRICE = PRICE_TIERS[2][2]


@dataclass(frozen=True)
class AnalyticsItem:
    """One listing, reduced to the figures the page can show."""

    conversation_id: str
    title: str
    status: str
    price: float
    cost: float | None
    brand: str
    category: str
    sold_price: float | None
    sold_at: datetime | None
    listed_at: datetime | None
    marketplace: str
    days_listed: int | None
    fees: float | None = None
    shipping_cost: float | None = 0.0
    shipping_credit: float = 0.0
    refunds: float = 0.0
    # The sales-ledger line this sale row came from, if any.
    sale_id: str | None = None
    # The seller's labels from Item Details.
    labels: tuple[str, ...] = ()
    # False for a sale of stock merged into another item: the sale counts, the
    # item does not, because its stock is counted on the item it joined.
    stock: bool = True
    # True when a marketplace order or a Vendoo sale record stands behind this
    # row, rather than a check finding a listing marked sold.
    order_backed: bool = False
    listing_quantity: int = 1
    sale_quantity: int = 1

    @property
    def has_cost(self) -> bool:
        return self.cost is not None

    @property
    def shipping_net(self) -> float:
        """Net shipping once the label cost is recorded; 0 while unrecorded so buyer shipping is not counted as profit."""
        if self.shipping_cost is None:
            return 0.0
        return self.shipping_credit - self.shipping_cost

    @property
    def net(self) -> float:
        """What the sale brought in before the item's own cost."""
        return (
            (self.sold_price or 0.0) + self.shipping_net - self.refunds
            - (self.fees or 0.0)
        )

    @property
    def profit(self) -> float:
        """Vendoo's net profit: sold price plus shipping paid, less the rest."""
        return self.net - (self.cost or 0.0)


def inventory_analytics(
    db,
    *,
    range_id: str = "12m",
    now: datetime | None = None,
    rows: list[AnalyticsItem] | None = None,
    start: date | None = None,
    end: date | None = None,
    tz_name: str | None = None,
    release: bool = False,
) -> dict[str, Any]:
    """Totals for ``range_id`` (``wtd``, ``mtd``, ``ytd``, ``7d``, ``30d``, ``90d``, ``12m``, ``all``, or ``custom``).

    ``rows`` lets a caller that wants several ranges load the listings once.
    ``custom`` takes the first and last day to include, in ``tz_name`` (UTC by default).
    """
    if range_id == "custom":
        if start is None or end is None or start > end:
            raise ValueError("custom range needs a start on or before its end")
    elif range_id not in ANALYTICS_RANGES:
        raise ValueError(range_id)
    clock = now or datetime.now(UTC)
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=UTC)
    from anteroom.services.sales_records import incomplete_from, read_report_inputs

    item_inputs, lines = read_report_inputs(db) if release and rows is None else (None, None)
    if rows is None and item_inputs is None:
        item_inputs = read_analytics_inputs(db)
    inputs = _RangeInputs.read(
        db, release=release, lines=lines,
        keep=item_inputs.paid if item_inputs is not None else (),
        label_pools=item_inputs.label_pools if item_inputs is not None else None,
    )
    financials_cache: dict[str, tuple[dict | None, bool]] = {}
    if item_inputs is not None:
        rows = rows_from_inputs(item_inputs, financials_cache=financials_cache)
    assert rows is not None
    return _range_payload(
        rows,
        inputs,
        incomplete_from(
            inputs.sale_records(rows, financials_cache=financials_cache, include_edit_basis=False, include_totals=False)
        ),
        range_id,
        clock,
        start,
        end,
        tz_name=tz_name,
    )


def analytics_ranges(
    db, range_ids: tuple[str, ...], *, now: datetime, rows: list[AnalyticsItem],
    out_ad_entries: list[Any] | None = None,
    out_sale_records: list[dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """``inventory_analytics`` for several ranges, reading what every range shares once.

    The read transaction ends before the ranges are calculated (``end_read``).
    """
    for range_id in range_ids:
        if range_id not in ANALYTICS_RANGES:
            raise ValueError(range_id)
    from anteroom.services.sales_records import incomplete_from

    inputs = _RangeInputs.read(db, release=True)
    sale_records = inputs.sale_records(rows)
    incomplete = incomplete_from(sale_records)
    if out_ad_entries is not None:
        out_ad_entries.extend(inputs.ad_entries)
    if out_sale_records is not None:
        out_sale_records.extend(sale_records)
    return {range_id: _range_payload(rows, inputs, incomplete, range_id, now) for range_id in range_ids}


@dataclass
class _RangeInputs:
    """What every range's totals read besides the listings; none of it depends on the range."""

    events: list[Any]
    ad_entries: list[Any]
    lines: list[Any]
    label_pools: LabelCostSnapshot | None = None

    @classmethod
    def read(
        cls,
        db,
        *,
        release: bool = False,
        lines: list | None = None,
        keep=(),
        label_pools: LabelCostSnapshot | None = None,
    ) -> _RangeInputs:
        """Read the shared inputs; with ``release``, end the read transaction before calculating.

        The imported-sales archive check comes first: it can wait on a
        process-wide lock, and must not wait inside a transaction this opened.
        """
        from anteroom.database import end_read
        from anteroom.services.ad_spend import list_entries
        from anteroom.services.label_costs import load_label_cost_snapshot
        from anteroom.services.sale_events import windows
        from anteroom.services.sales_records import read_sale_lines
        from anteroom.services.vendoo_sales_archive import ensure_archived

        if lines is None:
            ensure_archived(db)
            lines = read_sale_lines(db)
        events = windows(db)
        ad_entries = list_entries(db)
        pools = label_pools if label_pools is not None else load_label_cost_snapshot(db)
        if release:
            end_read(db, keep=[*keep, *(line for line, _title in lines), *ad_entries])
        return cls(events=events, ad_entries=ad_entries, lines=lines, label_pools=pools)

    def sale_records(
        self,
        rows: list[AnalyticsItem],
        *,
        financials_cache: dict[str, tuple[dict | None, bool]] | None = None,
        include_edit_basis: bool = True,
        include_totals: bool = True,
    ) -> list[dict[str, Any]]:
        from anteroom.services.sales_records import records_from_lines

        return records_from_lines(
            self.lines,
            rows,
            financials_cache=financials_cache,
            include_edit_basis=include_edit_basis,
            include_totals=include_totals,
        )


def _range_payload(
    rows: list[AnalyticsItem], inputs: _RangeInputs, incomplete: list[dict[str, Any]], range_id: str, clock: datetime,
    start: date | None = None, end: date | None = None, *, tz_name: str | None = None,
) -> dict[str, Any]:
    from anteroom.services.ad_spend import summarize_ads
    from anteroom.services.sales_records import missing_counts

    payload = summarize(
        rows,
        range_id=range_id,
        now=clock,
        events=inputs.events,
        start=start,
        end=end,
        tz_name=tz_name,
        label_pools=inputs.label_pools,
    )
    window_start, window_end = _window(range_id, clock, start, end, tz_name=tz_name)
    return {
        **payload,
        "incomplete_sales": incomplete,
        "missing_counts": missing_counts([row["missing"] for row in incomplete]),
        "ads": summarize_ads(
            inputs.ad_entries,
            start=window_start,
            end=window_end if range_id == "custom" else None,
            marketplace_revenue={row["id"]: row["revenue"] for row in payload["marketplaces"]},
            marketplace_profit={row["id"]: row["profit"] for row in payload["marketplaces"]},
            profit=payload["sales"]["profit"],
        ),
    }


@dataclass(frozen=True)
class MarketplaceListingSnapshot:
    """Compact session-independent projection of a MarketplaceListing row."""

    conversation_id: str
    marketplace: str
    state: str | None
    listing_url: str | None
    listed_at: datetime | None
    created_at: datetime | None
    updated_at: datetime | None
    error: str | None
    error_code: str | None
    marketplace_message: str | None
    job_id: str | None
    revision_id: str | None
    inventory_observation: dict[str, Any] | None = None


@dataclass
class AnalyticsInputs:
    facets: dict[str, tuple[Any, Any, Any, Any]]
    conversations: list[tuple[str, Any, Any, dict]]
    statuses: dict[str, Any]
    sales: dict[str, list[Any]]
    listed_at: dict[str, datetime] = field(default_factory=dict)
    # Every paid line ``sales`` was grouped from, repeated ones included, as read.
    paid: list[Any] = field(default_factory=list)
    label_pools: LabelCostSnapshot | None = None
    # Lightweight projections captured from the same whole-shop scans so
    # callers like home_summary avoid rescanning Conversation, Listing, and MarketplaceListing.
    conversation_timestamps: dict[str, tuple[datetime | None, datetime | None]] | None = None
    current_revisions: dict[str, str] | None = None
    marketplace_listings: list[MarketplaceListingSnapshot] | None = None


def load_rows(
    db,
    conversation_id: str | None = None,
) -> list[AnalyticsItem]:
    """Every listing as analytics rows. Current revision only.

    An item that is not sold is one row. Each sale is a row of its own with
    status ``sold``: a line on Anteroom's sales ledger (``marketplace_sales``,
    with the amounts recorded on it). Vendoo's imported sales were kept on the
    ledger once (``vendoo_sales_archive``) and are not read from the notes. An
    item with some units sold and some left is an active row plus a row per sale.
    """
    return rows_from_inputs(read_analytics_inputs(db, conversation_id))


def read_analytics_inputs(
    db,
    conversation_id: str | None = None,
    *,
    load_paid: Callable[[], list] | None = None,
) -> AnalyticsInputs:
    """Materialize the inputs so read-only callers can close before calculations.

    For a hosted seller the whole-shop read is kept and read again only when
    the change feed says one of its topics changed (``_inputs_version``).
    Sales, Analytics, the calendar and the assistant all read it,
    several of them on a timer, and each full read sends every item and every
    sale over the network. The Mac's own database is read each time.
    Each caller gets its own wrapper; the values inside are shared: never change them.
    """
    from anteroom.services.vendoo_sales_archive import ensure_archived

    ensure_archived(db)
    scoped = bool(conversation_id)
    version = None if scoped else _inputs_version(db)
    if version is None:
        return _read_analytics_inputs(db, conversation_id, load_paid=load_paid)
    shared, version = version
    if not shared or _holds_loaded_inputs(db):
        # This session wrote rows it has not committed, which may roll back, or
        # holds sales loaded earlier, which its read returns unrefreshed.
        return _read_analytics_inputs(db, None, load_paid=load_paid)
    key = db.user_id
    with _inputs_lock:
        kept = _inputs_cache.get(key)
        if kept is not None and kept[0] == version:
            _inputs_cache.move_to_end(key)
            return replace(kept[1])
    inputs = _read_analytics_inputs(db, None, load_paid=load_paid)
    # Kept sales outlive this session: keep copies no session holds or expires.
    unbound = {line.id: _unbound(line) for line in inputs.paid}
    inputs = replace(inputs, paid=list(unbound.values()),
                     sales={conv_id: [unbound[line.id] for line in lines] for conv_id, lines in inputs.sales.items()})
    with _inputs_lock:
        _inputs_cache[key] = (version, inputs)
        _inputs_cache.move_to_end(key)
        while len(_inputs_cache) > _INPUTS_CACHE_SIZE:
            _inputs_cache.popitem(last=False)
    return replace(inputs)


# Every table _read_analytics_inputs reads. test_inventory_analytics pins this
# list to the statements it runs, so a new read cannot go stale unnoticed.
ANALYTICS_INPUT_TABLES = (
    "bundle_components", "business_expenses", "conversations", "listings", "listing_revisions",
    "marketplace_listings", "marketplace_sales",
)
# The change-feed topics a write to any of those tables announces.
ANALYTICS_INPUT_TOPICS = tuple(sorted({topic for table in ANALYTICS_INPUT_TABLES if (topic := TOPIC_BY_TABLE[table])}))
_INPUTS_CACHE_SIZE = 16
_inputs_cache: OrderedDict[str, tuple[tuple, AnalyticsInputs]] = OrderedDict()
_inputs_lock = threading.Lock()


def _inputs_version(db) -> tuple[bool, tuple] | None:
    """When the inputs last changed, for a hosted seller session; None for any other.

    A seller session announces every write to the change feed, in the same
    transaction, by topic (``hosted_database.note_changes``); the version is
    the feed's rows for the topics these tables announce, plus which items
    have work running, since trusted worker SQL resets their status without
    a feed row. Inside a snapshot build that already read the feed, its copy
    is used. Also says whether this session has written anything it has not
    committed.
    """
    from anteroom.services.hosted_database import SellerDatabaseSession
    from anteroom.services.hosted_read_snapshots import build_changes, seller_changes

    if not isinstance(db, SellerDatabaseSession):
        return None
    if db.autoflush:
        db.flush()  # The ORM reads below would flush pending changes; count them here too.
    clean = bool(db.execute(text("SELECT pg_current_xact_id_if_assigned() IS NULL")).scalar())
    known = build_changes(db.user_id, ANALYTICS_INPUT_TOPICS)
    return clean, known if known is not None else seller_changes(db, ANALYTICS_INPUT_TOPICS)


def _holds_loaded_inputs(db) -> bool:
    """Whether the read would return entities this session loaded before, with their old values."""
    from anteroom.models.business_expense import BusinessExpense
    from anteroom.models.marketplace_sale import MarketplaceSale

    return any(isinstance(row, (BusinessExpense, MarketplaceSale)) for row in db.identity_map.values())


def _unbound(row):
    """A copy of ``row`` with its column values, attached to no session and sharing no JSON."""
    mapper = sa_inspect(row).mapper
    return mapper.class_(**{attr.key: copy.deepcopy(getattr(row, attr.key)) for attr in mapper.column_attrs})


_SCOPED_BATCH_SIZE = 500


def _id_batches(ids: list[str]) -> list[list[str]]:
    return [ids[start:start + _SCOPED_BATCH_SIZE] for start in range(0, len(ids), _SCOPED_BATCH_SIZE)]


def _read_analytics_inputs(
    db,
    conversation_id: str | None = None,
    *,
    load_paid: Callable[[], list] | None = None,
) -> AnalyticsInputs:
    from anteroom.models.conversation import Conversation
    from anteroom.models.listing import Listing, ListingRevision
    from anteroom.models.marketplace_listing import LIVE_STATES, MarketplaceListing
    from anteroom.repositories.note_fields import note_fields
    from anteroom.services.item_status import group_paid_lines, read_paid_lines, statuses
    from anteroom.services.vendoo_import import parse_notes

    scoped = bool(conversation_id)
    conv_query = db.query(
        Conversation.id,
        Conversation.title,
        Conversation.status,
        # Only the keys these inputs' readers use; whole notes average over a kilobyte.
        note_fields(Conversation.notes, db.get_bind()),
        Conversation.created_at,
        Conversation.updated_at,
    )
    if conversation_id:
        conv_query = conv_query.filter(Conversation.id == conversation_id)
    conversations: list[tuple[str, Any, Any, dict]] = []
    conversation_timestamps: dict[str, tuple[datetime | None, datetime | None]] = {}
    for conv_id, title, status, notes_raw, created_at, updated_at in conv_query.all():
        conversations.append((conv_id, title, status, parse_notes(notes_raw)))
        conversation_timestamps[conv_id] = (created_at, updated_at)
    if scoped and not conversations:
        return AnalyticsInputs({}, [], {}, {}, {}, [], None, {}, {}, [])

    conv_ids = sorted({conv_id for conv_id, *_ in conversations}) if scoped else None
    facets: dict[str, tuple[Any, Any, Any, Any]] = {}
    current_revisions: dict[str, str] = {}
    fields = ListingRevision.inventory_fields
    facet_base = (
        # Each key on its own: the rest of the stored inventory fields are never read here.
        db.query(
            Listing.conversation_id,
            Listing.current_revision_id,
            *(fields[key] for key in ("price", "cost", "brand", "category_path")),
        )
        .join(
            ListingRevision,
            (ListingRevision.id == Listing.current_revision_id)
            & (ListingRevision.conversation_id == Listing.conversation_id)
            & (ListingRevision.user_id == Listing.user_id),
        )
    )
    if conv_ids is None:
        for conv_id, rev_id, price, cost, brand, category_path in facet_base.all():
            facets[conv_id] = (price, cost, brand, category_path)
            if rev_id:
                current_revisions[conv_id] = rev_id
    else:
        for batch in _id_batches(conv_ids):
            for conv_id, rev_id, price, cost, brand, category_path in (
                facet_base.filter(Listing.conversation_id.in_(batch)).all()
            ):
                facets[conv_id] = (price, cost, brand, category_path)
                if rev_id:
                    current_revisions[conv_id] = rev_id

    if load_paid is not None:
        paid = load_paid()
    elif conv_ids is None:
        paid = read_paid_lines(db, None)
    else:
        paid = [line for batch in _id_batches(conv_ids) for line in read_paid_lines(db, set(batch))]
    lines = group_paid_lines(paid)

    ml_base = (
        db.query(
            MarketplaceListing.conversation_id,
            MarketplaceListing.marketplace,
            MarketplaceListing.state,
            MarketplaceListing.listing_url,
            MarketplaceListing.listed_at,
            MarketplaceListing.created_at,
            MarketplaceListing.updated_at,
            MarketplaceListing.error,
            MarketplaceListing.error_code,
            MarketplaceListing.marketplace_message,
            MarketplaceListing.job_id,
            MarketplaceListing.revision_id,
            MarketplaceListing.inventory_observation,
        )
        .order_by(MarketplaceListing.state.in_(LIVE_STATES), MarketplaceListing.updated_at)
    )
    if conv_ids is None:
        raw_ml = ml_base.all()
    else:
        raw_ml = [
            row
            for batch in _id_batches(conv_ids)
            for row in ml_base.filter(MarketplaceListing.conversation_id.in_(batch)).all()
        ]
    marketplace_listings = [MarketplaceListingSnapshot(*row) for row in raw_ml]

    own = statuses(
        db,
        [(conv_id, notes) for conv_id, _title, _status, notes in conversations],
        preloaded_lines=lines,
        whole_shop=(conv_ids is None),
        preloaded_marketplace_listings=marketplace_listings,
    )
    listed_at: dict[str, datetime] = {}
    for ml in marketplace_listings:
        if ml.listed_at is not None:
            prev = listed_at.get(ml.conversation_id)
            if prev is None or ml.listed_at < prev:
                listed_at[ml.conversation_id] = ml.listed_at
    from anteroom.services.label_costs import (
        LabelCostSnapshot,
        build_item_inputs,
        compute_label_pools,
        compute_label_pools_for_keys,
        read_label_expenses,
    )
    from anteroom.services.vendoo_import import split_vendoo_labels

    label_expenses = read_label_expenses(db)
    if not label_expenses:
        label_pools = LabelCostSnapshot.empty()
    elif conv_ids is None:
        label_pools = compute_label_pools(label_expenses, build_item_inputs(conversations, facets, own, lines))
    else:
        expense_keys = {row.label.casefold() for row in label_expenses}
        matched_keys = {
            lbl.casefold()
            for _cid, _t, _st, notes in conversations
            for lbl in split_vendoo_labels(notes.get("vendooLabels"))
            if lbl.casefold() in expense_keys
        }
        label_pools = (
            compute_label_pools_for_keys(db, matched_keys, preloaded_expenses=label_expenses)
            if matched_keys else LabelCostSnapshot.empty()
        )
    return AnalyticsInputs(
        facets,
        conversations,
        own,
        lines,
        listed_at,
        paid,
        label_pools,
        conversation_timestamps=conversation_timestamps,
        current_revisions=current_revisions,
        marketplace_listings=marketplace_listings,
    )


def rows_from_inputs(
    inputs: AnalyticsInputs,
    *,
    financials_cache: dict[str, tuple[dict | None, bool]] | None = None,
) -> list[AnalyticsItem]:
    """Calculate costs and sales from already-loaded values, without database I/O."""
    from anteroom.services.item_status import counted_sales
    from anteroom.services.sell_through import _parse_moment
    from anteroom.services.vendoo_import import VENDOO_MARKETPLACE_ALIASES, split_vendoo_labels

    facets, conversations, own, lines = (inputs.facets, inputs.conversations, inputs.statuses, inputs.sales)
    label_pools = inputs.label_pools
    rows: list[AnalyticsItem] = []
    for conv_id, title, status, notes in conversations:
        price, cost, brand, category = facets.get(conv_id, (None, None, None, None))
        dates = notes.get("vendooDates")
        if not isinstance(dates, dict):
            dates = {}
        sale = notes.get("vendooSale")
        if not isinstance(sale, dict):
            sale = {}
        listed_text = str(dates.get("listed") or "")
        native_date = inputs.listed_at.get(conv_id)
        if not listed_text and native_date is not None:
            listed_text = native_date.isoformat()
        derived = own[conv_id]
        effective = str(status) if str(status or "") in _BUSY else derived.status
        sale_cost = _amount(sale.get("cost"))
        facet_cost = _amount(cost)
        note_cost = _amount(notes.get("cog"))
        if sale_cost is not None:
            own_cost = sale_cost
        elif facet_cost is not None:
            own_cost = facet_cost
        else:
            own_cost = note_cost
        label_cost = label_pools.unit_cost_for_item(conv_id, "USD") if label_pools is not None else None
        # Precedence: manual item COG -> label expense pool.
        unit_cost = own_cost if own_cost is not None else label_cost
        base = AnalyticsItem(
            conversation_id=conv_id,
            title=(str(title or "").strip() or "Untitled listing"),
            status=effective,
            price=_number(price),
            cost=unit_cost,
            brand=str(brand or "").strip(),
            category=_category_label(category),
            sold_price=None,
            sold_at=None,
            listed_at=_parse_moment(listed_text),
            marketplace=_marketplace(sale, dates, notes, VENDOO_MARKETPLACE_ALIASES),
            days_listed=None,
            labels=tuple(split_vendoo_labels(notes.get("vendooLabels"))),
            listing_quantity=derived.quantity,
        )
        # A send in flight keeps its one row, as before; its sales count once it settles.
        own_lines = lines.get(conv_id, [])
        if effective == "sold":
            # Nothing is left to sell: reports from the other marketplaces are the
            # same sale being cleared, not more stock going out.
            own_lines = counted_sales(own_lines, derived.quantity)
        sales = (
            []
            if effective in _BUSY
            else _item_sales(
                base,
                own_lines,
                listed_text,
                label_pools=label_pools,
                has_own_cost=own_cost is not None,
                financials_cache=financials_cache,
            )
        )
        # Unsold stock merged into another item is counted there; its sales still count here.
        merged_away = bool(notes.get("mergedInto")) and effective != "sold"
        if (effective != "sold" or not sales) and not merged_away:
            # Not sold, or sold with no sale on record (a bare Vendoo label or mark).
            fallback_sold = effective == "sold" and not sales
            rows.append(replace(base, sold_at=derived.sold_at, sale_quantity=derived.quantity) if fallback_sold else base)
        rows.extend([replace(sale, stock=False) for sale in sales] if merged_away else sales)
    return rows


def _item_sales(
    base: AnalyticsItem,
    lines: list,
    listed_text: str,
    *,
    label_pools: LabelCostSnapshot | None = None,
    has_own_cost: bool = False,
    financials_cache: dict[str, tuple[dict | None, bool]] | None = None,
) -> list[AnalyticsItem]:
    """One row per line on the sales ledger, oldest first."""
    from anteroom.services.sell_through import _days_between

    ordered = sorted(lines, key=lambda line: (line.sold_at or line.received_at, line.id))
    return [
        _ledger_row(
            base,
            line,
            listed_text,
            _days_between,
            label_pools=label_pools,
            has_own_cost=has_own_cost,
            financials_cache=financials_cache,
        )
        for line in ordered
    ]


def _ledger_row(
    base: AnalyticsItem,
    line,
    listed_text: str,
    days_between,
    *,
    label_pools: LabelCostSnapshot | None = None,
    has_own_cost: bool = False,
    financials_cache: dict[str, tuple[dict | None, bool]] | None = None,
) -> AnalyticsItem:
    """A sales-ledger line as a sold row, with the amounts the seller or marketplace recorded."""
    from anteroom.services.item_status import sale_moment
    from anteroom.services.sales_ledger import financial_values

    sold_at = sale_moment(line)
    raw_data, stale = financial_values(line, cache=financials_cache)
    sale_currency = str(raw_data.get("currency") or "USD").upper() if raw_data and not stale else "USD"
    # Analytics totals are in dollars; another currency is a sale with no amount here.
    data = raw_data if raw_data and not stale and sale_currency == "USD" else {}
    units = line.quantity if type(line.quantity) is int and line.quantity > 0 else 1
    revenue, refunds = _amount(data.get("item_revenue")), _amount(data.get("refunds"))
    item_cost = _amount(data.get("item_cost"))
    if data and isinstance(line.financials, dict) and line.financials.get("source") == "vendoo":
        item_cost = (item_cost if item_cost is not None else base.cost)
        item_cost = item_cost * units if item_cost is not None else None
    if item_cost is not None:
        resolved_cost: float | None = item_cost
    elif sale_currency != "USD":
        # Match non-USD sales only to a label pool in that same currency (never apply USD costs to CAD sales).
        cur_label_cost = (
            label_pools.unit_cost_for_item(base.conversation_id, sale_currency)
            if label_pools is not None and not has_own_cost else None
        )
        resolved_cost = _money(cur_label_cost * units) if cur_label_cost is not None else None
    else:
        resolved_cost = _money(base.cost * units) if base.cost is not None else None
    return replace(
        base,
        status="sold",
        order_backed=line.is_order_backed,
        sold_price=revenue,
        sold_at=sold_at,
        marketplace=line.marketplace,
        days_listed=days_between(listed_text, sold_at.isoformat()) if sold_at else None,
        fees=_amount(data.get("fees")),
        shipping_cost=_amount(data.get("shipping_cost")),
        shipping_credit=_amount(data.get("shipping_credit")) or 0.0,
        refunds=refunds or 0.0,
        # A sale without its own item cost uses the item's Cost of Goods.
        cost=resolved_cost,
        sale_id=line.id,
        sale_quantity=units,
    )


def summarize(
    items: list[AnalyticsItem],
    *,
    range_id: str,
    now: datetime,
    events: list[EventWindow] | None = None,
    start: date | None = None,
    end: date | None = None,
    tz_name: str | None = None,
    label_pools: LabelCostSnapshot | None = None,
) -> dict[str, Any]:
    """Group already-loaded rows. ``now`` keeps the window testable."""
    tz = _zone(tz_name)
    window_start, window_end = _window(range_id, now, start, end, tz_name=tz_name)
    include_undated = range_id == "all"
    sales = [
        item for item in items
        if item.status == "sold"
        and _in_window(item, window_start, window_end, include_undated=include_undated)
    ]
    dated = [item for item in sales if item.sold_at is not None]
    buckets, truncated = _buckets(
        range_id, window_start, window_end, [item.sold_at for item in dated if item.sold_at], tz=tz,
    )
    period_sales: list[list[AnalyticsItem]] = [[] for _ in buckets]
    for item in dated:
        index = _place(item.sold_at, buckets) if item.sold_at is not None else None
        if index is not None:
            period_sales[index].append(item)

    inventory = _inventory(items, now)
    listing_dates = {item.conversation_id: (item.listed_at, item.listing_quantity)
                     for item in items if item.listed_at is not None}
    units_listed = sum(
        quantity for listed_at, quantity in listing_dates.values()
        if (window_start is None or window_start <= listed_at) and listed_at <= window_end
    )
    previous = None
    if window_start is not None:
        if range_id == "custom" and start is not None and end is not None:
            full_end = (datetime(end.year, end.month, end.day, tzinfo=tz) + timedelta(days=1)).astimezone(UTC)
            if full_end <= now:
                before_start = start - timedelta(days=(end - start).days + 1)
                previous_start = datetime(before_start.year, before_start.month, before_start.day, tzinfo=tz).astimezone(UTC)
            else:
                previous_start = window_start - (window_end - window_start + timedelta(microseconds=1))
        else:
            previous_start = window_start - (window_end - window_start)
        previous_sales = [
            item for item in items
            if item.status == "sold" and item.sold_at is not None
            and previous_start <= item.sold_at < window_start
        ]
        previous = {
            "start": previous_start.astimezone(tz).isoformat(),
            "end": window_start.astimezone(tz).isoformat(),
            "sales": _sales_stats(previous_sales),
            "units_listed": sum(quantity for listed_at, quantity in listing_dates.values()
                                if previous_start <= listed_at < window_start),
            "units_sold": sum(item.sale_quantity for item in previous_sales),
            "sell_through_rate": _period_sell_through(len(previous_sales), inventory["active"]),
        }
    return {
        "range": range_id,
        "undated_sales": sum(1 for item in items if item.status == "sold" and item.sold_at is None),
        "periods_truncated": truncated,
        "inventory": inventory,
        # Snapshot-based rate: period sales plus inventory still available today.
        "sell_through_rate": _period_sell_through(len(sales), inventory["active"]),
        "units_listed": units_listed,
        "units_sold": sum(item.sale_quantity for item in sales),
        "window_start": window_start.isoformat() if window_start is not None else None,
        "window_end": window_end.isoformat(),
        "window_end_exclusive": (window_end + timedelta(microseconds=1)).isoformat(),
        "sales": _sales_stats(sales),
        "previous": previous,
        "periods": [
            {"label": label, **_sales_stats(rows)}
            for (_, _, label), rows in zip(buckets, period_sales, strict=True)
        ],
        "marketplaces": _ranked_groups(_groups(sales, _marketplace_key)),
        "categories": _ranked_groups(_groups(sales, _category_key)),
        "brands": _ranked_groups(_groups(sales, _brand_key)),
        "labels": _label_groups(sales, label_pools),
        "label_pools": _label_pool_rows(label_pools),
        "price_tiers": _price_tiers(sales),
        "aging": _aging(items, now),
        "stale": _stale(items, now),
        "stale_days": _stale_days(),
        "recent": _recent(sales, events or []),
        "oldest": _oldest(items, now),
    }


def price_tier(price: float) -> str:
    """The band a sale price falls in: the highest one whose floor it reaches."""
    return next(tier for tier, _label, floor in reversed(PRICE_TIERS) if price >= floor)


def _price_tiers(sales: list[AnalyticsItem]) -> list[dict[str, Any]]:
    """Every band, low to high, with the period's sales that fell in it, so the
    seller can see whether more of what sells is moving into the higher bands."""
    priced = [item for item in sales if item.sold_price is not None]
    return [
        {
            "id": tier,
            "label": label,
            **_sales_stats([item for item in priced if price_tier(item.sold_price or 0.0) == tier]),
        }
        for tier, label, _floor in PRICE_TIERS
    ]


def _sales_stats(sales: list[AnalyticsItem]) -> dict[str, Any]:
    priced = [item for item in sales if item.sold_price is not None]
    revenue = sum(item.sold_price or 0.0 for item in priced)
    profit_rows = [item for item in priced if item.cost is not None]
    days = [item.days_listed for item in sales if item.days_listed is not None]
    profit = sum(item.profit for item in profit_rows)
    known_revenue = sum(item.sold_price or 0.0 for item in profit_rows)
    return {
        "count": len(sales),
        "revenue": _money(revenue),
        "revenue_known": len(priced),
        "profit": _money(profit) if profit_rows else None,
        "profit_known": len(profit_rows),
        "fees_known": sum(1 for item in profit_rows if item.fees is not None),
        "shipping_known": sum(1 for item in profit_rows if item.shipping_cost is not None),
        "average_price": _money(revenue / len(priced)) if priced else None,
        "median_days": _median_days(days),
        "days_known": len(days),
        "margin": round(profit / known_revenue * 100, 1) if known_revenue else None,
    }


def _effective_status(status: str, notes: dict) -> str:
    """Vendoo's label, unless Studio is mid-send or the last send failed."""
    if status in _BUSY:
        return status
    vendoo = str(notes.get("vendooStatus") or "")
    if vendoo in _VENDOO_STATUSES:
        return vendoo
    return status or "draft"


def _marketplace(sale: dict, dates: dict, notes: dict, aliases: dict[str, str]) -> str:
    raw = str(sale.get("marketplace") or "").strip()
    if not raw:
        sold_by = dates.get("soldByMarketplace")
        if isinstance(sold_by, dict) and sold_by:
            raw = max(sold_by, key=lambda market: str(sold_by.get(market) or ""))
    if not raw:
        listed = notes.get("vendooMarketplaces")
        if isinstance(listed, list) and len(listed) == 1:
            raw = str(listed[0] or "").strip()
    market = aliases.get(raw, raw)
    if not market or market in {"general", "validate"}:
        return "unknown"
    return market


def _category_label(value: Any) -> str:
    if isinstance(value, list):
        parts = [str(part).strip() for part in value if str(part).strip()]
        return parts[-1] if parts else ""
    text = str(value or "").strip()
    if text.startswith("["):
        import json
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list):
            return _category_label(parsed)
    if ">" in text:
        return text.split(">")[-1].strip()
    return text


def _period_sell_through(sold: int, active: int) -> float | None:
    available = sold + active
    return round(sold / available * 100, 1) if available else None


def _inventory(items: list[AnalyticsItem], now: datetime) -> dict[str, Any]:
    """Stock by item, not by sale: one item with several sales is still one item.

    Analytics keeps a row per sale, and an item that still has stock is an
    active row beside its sale rows. The item's own row decides: a row that is
    not sold says how much stock is left, and an item whose every row is a sale
    is sold. This is the same count the Inventory tabs show.
    """
    state: dict[str, str] = {}
    stock: dict[str, AnalyticsItem] = {}
    for item in items:
        if not item.stock:
            continue
        stock.setdefault(item.conversation_id, item)
        if item.status != "sold":
            state[item.conversation_id] = item.status
    for conv_id, item in stock.items():
        state.setdefault(conv_id, item.status)
    counts: dict[str, float] = {"active": 0, "draft": 0, "sold": 0, "failed": 0, "working": 0}
    asking = 0.0
    for conv_id, status in state.items():
        item = stock[conv_id]
        if status == "active":
            counts["active"] += 1
            asking += item.price
        elif status == "sold":
            counts["sold"] += 1
        elif status == "failed":
            counts["failed"] += 1
        elif status in {"in_progress", "listing"}:
            counts["working"] += 1
        else:
            counts["draft"] += 1
    counts["asking_value"] = _money(asking)
    active = [stock[conv_id] for conv_id, status in state.items() if status == "active"]
    stale = [item for item in active if item.listed_at and (now - item.listed_at).days >= 90]
    counts["cost_value"] = _money(sum(item.cost or 0.0 for item in active if item.has_cost))
    counts["cost_known"] = sum(item.has_cost for item in active)
    counts["stale_count"] = len(stale)
    counts["stale_value"] = _money(sum(item.price for item in stale))
    counts["undated_count"] = sum(item.listed_at is None for item in active)
    return counts


def _groups(sales: list[AnalyticsItem], key_of):
    groups: dict[str, tuple[str, list[AnalyticsItem]]] = {}
    for item in sales:
        key, label = key_of(item)
        if not key:
            continue
        if key not in groups:
            groups[key] = (label, [])
        groups[key][1].append(item)
    return {
        key: {"id": key, "label": label, **_sales_stats(rows)}
        for key, (label, rows) in groups.items()
    }


def _marketplace_key(item: AnalyticsItem) -> tuple[str, str]:
    return item.marketplace, item.marketplace


def _category_key(item: AnalyticsItem) -> tuple[str, str]:
    label = item.category.strip()
    return label.casefold(), label


def _brand_key(item: AnalyticsItem) -> tuple[str, str]:
    label = item.brand.strip()
    return label.casefold(), label


def _label_groups(
    sales: list[AnalyticsItem],
    label_pools: LabelCostSnapshot | None = None,
) -> list[dict[str, Any]]:
    """A sale counts once under each of its item's labels, with the color the seller gave the label."""
    from anteroom.services.user_settings import LABEL_COLORS_KEY, get_ui_prefs

    colors = {label.casefold(): color for label, color in get_ui_prefs()[LABEL_COLORS_KEY].items()}
    groups: dict[str, tuple[str, list[AnalyticsItem]]] = {}
    for item in sales:
        keys = {label.casefold(): label for label in reversed(item.labels)}
        for key, label in keys.items():
            groups.setdefault(key, (label, []))[1].append(item)
    rows = _ranked_groups({
        key: {"id": key, "label": label, **_sales_stats(rows)}
        for key, (label, rows) in groups.items()
    })
    pools = label_pools.pools if label_pools is not None else {}
    result: list[dict[str, Any]] = []
    for row in rows:
        pool = pools.get(row["id"])
        extra = {
            "spent": pool.spent,
            "returned": pool.returned,
            "pool_profit": pool.profit,
            "roi": pool.roi,
            "cost_per_item": pool.cost_per_unit,
            "item_count": pool.item_count,
            "warnings": list(pool.warnings),
        } if pool is not None else {}
        result.append({**row, "color": colors.get(row["id"]), **extra})
    return result


def _label_pool_rows(label_pools: LabelCostSnapshot | None) -> list[dict[str, Any]]:
    """Every expense-linked label with spent, returned, profit, ROI and live $/item."""
    if label_pools is None or not label_pools.pools:
        return []
    from anteroom.services.user_settings import LABEL_COLORS_KEY, get_ui_prefs

    colors = {label.casefold(): color for label, color in get_ui_prefs()[LABEL_COLORS_KEY].items()}
    return [
        {
            "id": pool.key,
            "label": pool.label,
            "color": colors.get(pool.key),
            "currency": pool.currency,
            "currencies": list(pool.currencies),
            "mixed_currencies": pool.mixed_currencies,
            "expense_count": pool.expense_count,
            "total_spent_cents": pool.total_spent_cents,
            "spent": pool.spent,
            "item_count": pool.item_count,
            "total_units": pool.total_units,
            "sold_units": pool.sold_units,
            "pooled_units": pool.pooled_units,
            "overridden_units": pool.overridden_units,
            "cost_per_item": pool.cost_per_unit,
            "pool_exceeded": pool.pool_exceeded,
            "multi_label_item_count": pool.multi_label_item_count,
            "returned": pool.returned,
            "profit": pool.profit,
            "roi": pool.roi,
            "warnings": list(pool.warnings),
        }
        for pool in label_pools.ordered_pools()
    ]


def _ranked_groups(groups: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    rows = sorted(
        groups.values(),
        key=lambda row: (-row["revenue"], -row["count"], str(row["label"]).lower()),
    )
    return [
        {**row, "revenue": _money(row["revenue"])}
        for row in rows
    ]


def _aging(items: list[AnalyticsItem], now: datetime) -> list[dict[str, Any]]:
    buckets = [
        {"label": label, "count": 0, "asking_value": 0.0, "listings": []}
        for label, _start, _end in _AGING
    ]
    undated = {"label": "No list date", "count": 0, "asking_value": 0.0, "listings": []}
    for item in items:
        if item.status != "active":
            continue
        days = None
        bucket = undated
        if item.listed_at is not None:
            days = max(0, int((now - item.listed_at).total_seconds() // 86_400))
            for index, (_label, start, end) in enumerate(_AGING):
                if days >= start and (end is None or days < end):
                    bucket = buckets[index]
                    break
        bucket["count"] += 1
        bucket["asking_value"] += item.price
        bucket["listings"].append({
            "conversation_id": item.conversation_id,
            "title": item.title,
            "price": _money(item.price),
            "days_listed": days,
        })
    return [
        {**row, "asking_value": _money(row["asking_value"]),
         "listings": sorted(row["listings"], key=lambda item: (-(item["days_listed"] or 0), item["title"]))}
        for row in [*buckets, undated] if row["count"]
    ]


def lowest_price(cost: float | None) -> int | None:
    """The whole-dollar price that still returns the item's cost after fees."""
    if not cost or cost <= 0:
        return None
    return math.ceil(cost / (1 - 0.20))


def deep_discount(price: float, floor: int | None) -> int | None:
    """The deepest cut that stays at or above ``floor``, or None when even the
    everyday event discount would sell this item at a loss."""
    if floor is None:
        return UNKNOWN_COST_PERCENT
    for percent in (*DEEP_PERCENTS, EVENT_PERCENT):
        if price * (1 - percent / 100) >= floor:
            return percent
    return None


def _stale_days() -> int:
    from anteroom.services.user_settings import get_stale_listing_days

    return get_stale_listing_days()


def _stale(items: list[AnalyticsItem], now: datetime) -> list[dict[str, Any]]:
    """Active listings past the seller's stale threshold, oldest first, with how deep to cut."""
    stale_days = _stale_days()
    rows = []
    for item in items:
        if item.status != "active" or item.listed_at is None or item.price <= 0:
            continue
        days = int((now - item.listed_at).total_seconds() // 86_400)
        if days < stale_days:
            continue
        floor = lowest_price(item.cost)
        percent = deep_discount(item.price, floor)
        rows.append({
            "conversation_id": item.conversation_id,
            "title": item.title,
            "days_listed": days,
            "price": _money(item.price),
            "cost": _money(item.cost) if item.cost is not None else None,
            "lowest_price": floor,
            "discount_percent": percent,
            "sale_price": _money(item.price * (1 - percent / 100)) if percent is not None else None,
        })
    return sorted(rows, key=lambda row: (-row["days_listed"], row["title"]))


def _recent(sales: list[AnalyticsItem], events: list[EventWindow]) -> list[dict[str, Any]]:
    ordered = sorted(
        sales,
        key=lambda item: item.sold_at or datetime.min.replace(tzinfo=UTC),
        reverse=True,
    )
    return [
        {
            "conversation_id": item.conversation_id,
            "title": item.title,
            "price": _money(item.sold_price) if item.sold_price is not None else None,
            "marketplace": item.marketplace,
            "sold_at": item.sold_at.isoformat() if item.sold_at else None,
            "days_listed": item.days_listed,
            "event": next((event.name for event in events if event.covers(item)), None),
            "profit": _money(item.profit) if item.has_cost and item.sold_price is not None else None,
        }
        for item in ordered[:_RECENT]
    ]


def _oldest(items: list[AnalyticsItem], now: datetime) -> list[dict[str, Any]]:
    """Oldest active listings worth reviewing; never mutate or send them."""
    stale = [
        item for item in items
        if item.status == "active" and item.listed_at is not None
        and (now - item.listed_at).days >= 90
    ]
    stale.sort(key=lambda item: (item.listed_at, -item.price, item.conversation_id))
    return [{
        "conversation_id": item.conversation_id,
        "title": item.title,
        "price": _money(item.price),
        "days_listed": (now - item.listed_at).days,
    } for item in stale[:_RECENT] if item.listed_at is not None]


_UTC_ZONE = ZoneInfo("UTC")


def _zone(tz_name: str | None) -> ZoneInfo:
    raw = (tz_name or "").strip() or "UTC"
    try:
        return ZoneInfo(raw)
    except (ZoneInfoNotFoundError, ValueError):
        return _UTC_ZONE


def _window(
    range_id: str, now: datetime, start: date | None, end: date | None, *, tz_name: str | None = None,
) -> tuple[datetime | None, datetime]:
    """The sales window. A custom range ends at the close of its last day, or now if sooner."""
    tz = _zone(tz_name)
    if range_id != "custom":
        return _window_start(range_id, now, tz), now
    if start is None or end is None:
        raise ValueError("custom range needs a start and an end")
    first = datetime(start.year, start.month, start.day, tzinfo=tz).astimezone(UTC)
    last = (datetime(end.year, end.month, end.day, tzinfo=tz) + timedelta(days=1)).astimezone(UTC)
    return first, min(last - timedelta(microseconds=1), now)


def _window_start(range_id: str, now: datetime, tz: ZoneInfo = _UTC_ZONE) -> datetime | None:
    """Start of the range. Calendar ranges start at local midnight in ``tz`` (weeks on Monday)."""
    local_now = now.astimezone(tz)
    today = datetime(local_now.year, local_now.month, local_now.day, tzinfo=tz)
    if range_id == "wtd":
        return (today - timedelta(days=today.weekday())).astimezone(UTC)
    if range_id == "mtd":
        return today.replace(day=1).astimezone(UTC)
    if range_id == "ytd":
        return today.replace(month=1, day=1).astimezone(UTC)
    if range_id == "12m":
        year, month = _add_months(local_now.year, local_now.month, -11)
        return datetime(year, month, 1, tzinfo=tz).astimezone(UTC)
    days = {"7d": 7, "30d": 30, "90d": 90}.get(range_id)
    if days is None:
        return None
    return now - timedelta(days=days)


def _in_window(
    item: AnalyticsItem, start: datetime | None, end: datetime, *, include_undated: bool,
) -> bool:
    if item.sold_at is None:
        return include_undated
    return item.sold_at <= end and (start is None or item.sold_at >= start)


def _buckets(
    range_id: str,
    start: datetime | None,
    now: datetime,
    dated: list[datetime],
    *,
    tz: ZoneInfo = _UTC_ZONE,
) -> tuple[list[tuple[datetime, datetime, str]], bool]:
    if range_id in ("wtd", "mtd"):
        assert start is not None
        return _day_buckets(start, now, tz), False
    local_now = now.astimezone(tz)
    if range_id == "custom":
        assert start is not None
        local_start = start.astimezone(tz)
        if (local_now.date() - local_start.date()).days < _MAX_DAILY_DAYS:
            return _day_buckets(start, now, tz), False
        count = (local_now.year * 12 + local_now.month) - (local_start.year * 12 + local_start.month) + 1
        return _month_buckets(local_now, min(count, _MAX_MONTHS), tz), count > _MAX_MONTHS
    if range_id == "ytd":
        return _month_buckets(local_now, local_now.month, tz), False
    if range_id == "7d":
        return _span_buckets(now, days=7, count=7), False
    if range_id == "30d":
        return _span_buckets(now, days=30, count=6), False
    if range_id == "90d":
        return _span_buckets(now, days=90, count=6), False
    if range_id == "12m":
        return _month_buckets(local_now, 12, tz), False
    if not dated:
        return [], False
    earliest = min(dated).astimezone(tz)
    start_index = earliest.year * 12 + (earliest.month - 1)
    end_index = local_now.year * 12 + (local_now.month - 1)
    count = max(1, end_index - start_index + 1)
    truncated = count > _MAX_MONTHS
    return _month_buckets(local_now, min(count, _MAX_MONTHS), tz), truncated


def _span_buckets(now: datetime, *, days: int, count: int):
    start = now - timedelta(days=days)
    step = (now - start) / count
    buckets = []
    for index in range(count):
        bucket_start = start + step * index
        bucket_end = now if index == count - 1 else start + step * (index + 1)
        buckets.append((bucket_start, bucket_end, f"{bucket_start.month}/{bucket_start.day}"))
    return buckets


def _day_buckets(start: datetime, now: datetime, tz: ZoneInfo = _UTC_ZONE):
    buckets = []
    day = start.astimezone(tz).date()
    end_day = now.astimezone(tz).date()
    while day <= end_day:
        bucket_start = datetime(day.year, day.month, day.day, tzinfo=tz).astimezone(UTC)
        next_day = day + timedelta(days=1)
        bucket_end = datetime(next_day.year, next_day.month, next_day.day, tzinfo=tz).astimezone(UTC)
        buckets.append((bucket_start, bucket_end, f"{day.month}/{day.day}"))
        day = next_day
    return buckets


def _month_buckets(local_now: datetime, count: int, tz: ZoneInfo = _UTC_ZONE):
    buckets = []
    for offset in range(count - 1, -1, -1):
        year, month = _add_months(local_now.year, local_now.month, -offset)
        start = datetime(year, month, 1, tzinfo=tz).astimezone(UTC)
        next_year, next_month = _add_months(year, month, 1)
        end = datetime(next_year, next_month, 1, tzinfo=tz).astimezone(UTC)
        label = _MONTHS[month - 1]
        if year != local_now.year:
            label = f"{label} '{year % 100:02d}"
        buckets.append((start, end, label))
    return buckets


def _add_months(year: int, month: int, delta: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


def _place(moment: datetime, buckets) -> int | None:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    for index, (start, end, _label) in enumerate(buckets):
        last = index == len(buckets) - 1
        if moment >= start and (moment < end or (last and moment <= end)):
            return index
    return None


def _median_days(values: list[int]) -> int | None:
    if not values:
        return None
    return int(round(statistics.median(values)))


def _number(value: Any) -> float:
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(amount) or amount <= 0:
        return 0.0
    return amount


def _amount(value: Any) -> float | None:
    """A recorded sale amount, where zero is a real figure and absent is None."""
    if value is None or value == "":
        return None
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(amount) or amount < 0:
        return None
    return amount


def _money(value: float) -> float:
    return round(float(value), 2)
