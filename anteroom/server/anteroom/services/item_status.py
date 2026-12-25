"""An item's inventory status from Anteroom's own listings and sales.

Vendoo's synced label (``notes.vendooStatus``) is the imported history. On top
of it, Anteroom's own records decide:

- **Sold** once the units sold reach the item's quantity. A unit is a paid
  line on the sales ledger (a sale the marketplaces reported, or one the
  seller recorded with Mark as sold), or an older seller mark "sold" on a
  marketplace with no line of its own. A direct stock read showing the listing
  sold out also counts. Vendoo's own sale records and dates are not evidence:
  a sale is Anteroom's to see, on the marketplace itself.
- **Active** while the item is live somewhere: a direct listing, a seller
  "listed" mark, or a Vendoo listing Anteroom has not delisted. An item with
  some units sold and some left stays Active, with ``units_sold`` set.
- **Draft** otherwise, including a Vendoo "active" item Anteroom delisted
  everywhere.

Reads only. Nothing here lists, delists or tells a marketplace anything.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import DateTime, String, case, column, func, literal, select, values
from sqlalchemy.orm import Session

from anteroom.models.listing import ListingRevision
from anteroom.models.marketplace_listing import LIVE_STATES, MarketplaceListing
from anteroom.models.marketplace_sale import PAID_STATUSES, MarketplaceSale

VENDOO_STATUSES = ("draft", "active", "sold")


@dataclass(frozen=True)
class ItemStatus:
    status: str
    units_sold: int = 0
    quantity: int = 1
    # When Anteroom's records last saw a unit sell; None when nothing sold here.
    sold_at: datetime | None = None
    # True when Anteroom's own sales, listings, marks or delists decided it,
    # rather than Vendoo's label alone.
    own: bool = False
    # Marketplaces a sold item sold on (its sale lines and Mark as sold), so the
    # list does not call those listings live. Empty while units are left.
    sold_on: tuple[str, ...] = ()

    @property
    def partially_sold(self) -> bool:
        return self.status == "active" and 0 < self.units_sold < self.quantity


def _units(value) -> int:
    return value if type(value) is int and value > 0 else 1


def _time(value) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _quantities(db: Session, conv_ids: set[str], first_sales: dict[str, datetime] | None = None) -> dict[str, int]:
    """Use the last correction before sales, then retain the established stock.

    Before the first recorded sale, quantity edits correct the stock baseline.
    Afterward, a lower remaining quantity cannot erase stock already accounted
    for; an increase can raise the total. Marketplace stock observations remain
    separate and can establish that the remaining units have actually sold out.
    """
    if not conv_ids:
        return {}
    first_sales = {identity: moment for identity, moment in (first_sales or {}).items() if identity in conv_ids}
    revision = ListingRevision
    # Keep the historical replay's ordering, including the database's ordering
    # of undated revisions. Only positive quantities can correct the baseline.
    # Include unsold items with a null cutoff so an inner join can start from
    # the requested IDs and probe the revision index. A left join instead
    # makes SQLite scan every cutoff once per historical revision.
    cutoffs = values(column("conversation_id", String), column("first_sale", DateTime)).data(
        # Revision timestamps are UTC without a zone; bind cutoffs the same
        # way so PostgreSQL's session timezone cannot move the sale boundary.
        [(identity, first_sales[identity].astimezone(UTC).replace(tzinfo=None) if identity in first_sales else None)
         for identity in conv_ids]
    ).cte("first_sales") if first_sales else None
    correction = ((cutoffs.c.first_sale.is_(None) | (revision.created_at <= cutoffs.c.first_sale))
                  if cutoffs is not None else literal(True))
    ordered = select(
        revision.conversation_id.label("conversation_id"),
        revision.inventory_quantity.label("quantity"),
        correction.label("correction"),
        func.row_number().over(partition_by=revision.conversation_id,
                               order_by=revision.created_at).label("position"),
    ).where(revision.inventory_quantity > 0)
    if cutoffs is not None:
        ordered = ordered.select_from(cutoffs).join(revision, revision.conversation_id == cutoffs.c.conversation_id)
    else:
        ordered = ordered.where(revision.conversation_id.in_(conv_ids))
    history = ordered.subquery()
    baseline = select(history, func.max(case((history.c.correction, history.c.position))).over(
        partition_by=history.c.conversation_id).label("last_correction")).subquery()
    # The final correction replaces everything before it. From there onward,
    # only an increase raises established stock. Aggregate before transferring
    # results: history depth must not increase the number of returned rows.
    query = select(baseline.c.conversation_id, func.max(baseline.c.quantity)).where(
        baseline.c.last_correction.is_(None) | (baseline.c.position >= baseline.c.last_correction)
    ).group_by(baseline.c.conversation_id)
    return dict(db.execute(query).all())



def sale_moment(line: MarketplaceSale) -> datetime | None:
    """When a ledger line sold, as Analytics dates it. None once the seller cleared the date."""
    raw = line.financials
    if isinstance(raw, dict) and "sold_on" in raw and raw["sold_on"] is None:
        return None
    return _time(line.sold_at or line.received_at)


def counted_sales(lines: list[MarketplaceSale], quantity: int) -> list[MarketplaceSale]:
    """A sold item's sales, oldest first, no more than the units it had in stock.

    When the seller sells on one marketplace and clears the item's other
    listings, each check that reads one of those listings as sold records a
    line with no order behind it. Keep every line that has an order, and only
    as many of the rest as the item had units; a genuine relist that sold
    again has its own order or listing report.
    """
    ordered = sorted(lines, key=lambda line: (line.sold_at or line.received_at, line.id))
    room = max(0, max(1, quantity) - sum(line.is_order_backed for line in ordered))
    reported = [line for line in ordered if not line.is_order_backed][:room]
    return [line for line in ordered if line.is_order_backed or line in reported]


def _read_sold_out(observations: dict[str, dict], lines: list[MarketplaceSale]) -> bool:
    """A direct stock read, taken after the latest sale on that listing, showing no units left."""
    for line in lines:
        observed = observations.get(line.marketplace) or {}
        checked = _time(observed.get("checked_at"))
        latest = max(filter(None, (_time(other.received_at) for other in lines
                                   if (other.marketplace, other.listing_id) == (line.marketplace, line.listing_id))), default=None)
        if observed.get("listing_id") != line.listing_id or not checked or not latest or checked < latest:
            continue
        if observed.get("state") == "sold_out" or (observed.get("state") == "active" and observed.get("quantity") == 0):
            return True
    return False


# How far apart Vendoo's date and the marketplace's date for one sale can be.
SAME_SALE_DAYS = 7


def within_days(first: datetime | None, second: datetime | None, days: int) -> bool:
    return first is not None and second is not None and abs((first - second).total_seconds()) <= days * 86400


def repeated_lines(lines: list[MarketplaceSale]) -> set[str]:
    """IDs of one item's paid lines that record a sale another of its lines already records.

    - The Vendoo sale kept on the ledger, once that marketplace's own order for
      it is on the ledger too: the order replaces it, one copy per order, the
      nearest in date within a week. Webhooks and order reads can save the order without
      removing the copy, so it is left out wherever sales are counted.
    - An eBay line saved a second time under its bare transaction ID
      (``<transaction>``) beside ``<item>-<transaction>``.
    """
    from anteroom.services.sale_matching import matching_sale_index

    repeated: set[str] = set()
    orders = [line for line in lines if line.source == "marketplace" and line.is_order_backed]
    # Index every hyphen-delimited suffix to preserve both bare transaction
    # IDs and IDs containing hyphens, without scanning orders for each line.
    ebay_suffixes = {
        (line.order_id, line.line_id[offset + 1:])
        for line in orders if line.marketplace == "ebay"
        for offset, char in enumerate(line.line_id) if char == "-"
    }
    for line in orders:
        if line.marketplace == "ebay" and (line.order_id, line.line_id) in ebay_suffixes:
            repeated.add(line.id)
    copies = [line for line in lines if line.source == "vendoo"]
    for order in sorted((line for line in orders if line.id not in repeated),
                        key=lambda line: (line.sold_at or line.received_at, line.id)):
        moment = sale_moment(order)
        match = matching_sale_index(copies, order.marketplace, moment)
        # A copy from an earlier sale of a relisted item is a sale of its own.
        if match is not None and within_days(sale_moment(copies[match]), moment, SAME_SALE_DAYS):
            repeated.add(copies.pop(match).id)
    return repeated


def paid_lines(db: Session, conv_ids: set[str] | None = None) -> dict[str, list[MarketplaceSale]]:
    """Each item's paid sales, every sale once (see ``repeated_lines``)."""
    return group_paid_lines(read_paid_lines(db, conv_ids))


def read_paid_lines(db: Session, conv_ids: set[str] | None = None) -> list[MarketplaceSale]:
    """Every paid sales-ledger line linked to an item, repeated ones included."""
    query = db.query(MarketplaceSale).filter(MarketplaceSale.conversation_id.isnot(None),
                                             MarketplaceSale.order_status.in_(PAID_STATUSES))
    if conv_ids is not None:
        query = query.filter(MarketplaceSale.conversation_id.in_(conv_ids))
    # Use ledger order so equal-distance Vendoo copies are matched the same
    # way whether reporting loads all sales or inventory reads just paid lines.
    return query.order_by(MarketplaceSale.received_at, MarketplaceSale.id).all()


def group_paid_lines(lines: list[MarketplaceSale]) -> dict[str, list[MarketplaceSale]]:
    """``read_paid_lines`` by item, without the lines that repeat another (``paid_lines``)."""
    grouped: dict[str, list[MarketplaceSale]] = {}
    for line in lines:
        if line.conversation_id is not None:
            grouped.setdefault(line.conversation_id, []).append(line)
    for conv_id, own in grouped.items():
        repeated = repeated_lines(own)
        if repeated:
            grouped[conv_id] = [line for line in own if line.id not in repeated]
    return grouped


def statuses(
    db: Session,
    conversations: list[tuple[str, dict]],
    *,
    preloaded_lines: dict[str, list[MarketplaceSale]] | None = None,
    whole_shop: bool = False,
    preloaded_marketplace_listings: list | None = None,
) -> dict[str, ItemStatus]:
    """Status for each ``(conversation_id, parsed notes)``, with a few bulk reads."""
    if not conversations:
        return {}

    from anteroom.services.marketplace_delist import MARKETPLACES, removed_marketplaces

    ids = {conv_id for conv_id, _notes in conversations}
    if not ids:
        return {}
    if not whole_shop and len(ids) > 500:
        result = {}
        for start in range(0, len(conversations), 500):
            result.update(statuses(
                db, conversations[start:start + 500],
                preloaded_lines=preloaded_lines,
                preloaded_marketplace_listings=preloaded_marketplace_listings,
            ))
        return result
    lines = preloaded_lines if preloaded_lines is not None else paid_lines(db, None if whole_shop else ids)
    from anteroom.models.bundle import BundleComponent

    bundle_links: dict[str, tuple[str, int]] = {}
    bc_stmt = select(
        BundleComponent.component_conversation_id,
        BundleComponent.bundle_conversation_id,
        BundleComponent.quantity,
    )
    if not whole_shop:
        bc_stmt = bc_stmt.where(BundleComponent.component_conversation_id.in_(ids))
    for comp_id, bundle_id, comp_qty in db.execute(bc_stmt):
        bundle_links[comp_id] = (bundle_id, _units(comp_qty))
    bundle_ids = {bundle_id for bundle_id, _qty in bundle_links.values()}
    bundle_lines = (
        {bid: lines.get(bid, []) for bid in bundle_ids}
        if preloaded_lines is not None and whole_shop
        else (paid_lines(db, bundle_ids) if bundle_ids else {})
    )
    first_sales = {}
    for conv_id, notes in conversations:
        own_lines = lines.get(conv_id, [])
        # Use when Anteroom first learned about a sale: imported/backdated orders
        # must not turn corrections made before their arrival into restocks.
        moments = [_time(line.received_at or line.sold_at) for line in own_lines]
        marks = notes.get("marketplaceMarks")
        if isinstance(marks, dict):
            moments.extend(_time(mark.get("at")) for market, mark in marks.items()
                           if isinstance(mark, dict) and mark.get("state") == "sold"
                           and market not in {line.marketplace for line in own_lines})
        first = min(filter(None, moments), default=None)
        if first:
            first_sales[conv_id] = first

    # Any conversation whose revisions never had inventory_quantity > 1 has
    # established quantity == 1 (exact match with max(1, quantities.get(id, 1))).
    # Checking only conversations that ever held quantity > 1 avoids large VALUES CTE
    # window scans across single-quantity thrift inventory.
    if whole_shop:
        multi_ids = {
            conv_id
            for (conv_id,) in db.execute(
                select(ListingRevision.conversation_id)
                .where(ListingRevision.inventory_quantity > 1)
                .distinct()
            )
            if conv_id in ids
        }
    else:
        multi_ids = {
            conv_id
            for (conv_id,) in db.execute(
                select(ListingRevision.conversation_id)
                .where(ListingRevision.conversation_id.in_(ids), ListingRevision.inventory_quantity > 1)
                .distinct()
            )
        }
    if multi_ids:
        if len(multi_ids) > 500:
            quantities: dict[str, int] = {}
            ordered_multi = list(multi_ids)
            for start in range(0, len(ordered_multi), 500):
                quantities.update(_quantities(db, set(ordered_multi[start:start + 500]), first_sales))
        else:
            quantities = _quantities(db, multi_ids, first_sales)
    else:
        quantities = {}

    direct: dict[str, dict[str, str]] = {}
    observations: dict[str, dict[str, dict]] = {}
    observed_ids = set(lines) & ids
    if preloaded_marketplace_listings is not None:
        for row in preloaded_marketplace_listings:
            conv_id = row.conversation_id
            if not whole_shop and conv_id not in ids:
                continue
            if row.state in LIVE_STATES:
                direct.setdefault(conv_id, {})[row.marketplace] = row.listing_url or ""
            if conv_id in observed_ids and isinstance(row.inventory_observation, dict):
                observations.setdefault(conv_id, {})[row.marketplace] = row.inventory_observation
    else:
        ml_stmt = select(
            MarketplaceListing.conversation_id,
            MarketplaceListing.marketplace,
            MarketplaceListing.state,
            MarketplaceListing.listing_url,
            MarketplaceListing.inventory_observation,
        ).where(
            MarketplaceListing.state.in_(LIVE_STATES) | MarketplaceListing.inventory_observation.is_not(None)
        )
        if not whole_shop:
            ml_stmt = ml_stmt.where(MarketplaceListing.conversation_id.in_(ids))
        for conv_id, marketplace, state, url, observation in db.execute(ml_stmt):
            if state in LIVE_STATES:
                direct.setdefault(conv_id, {})[marketplace] = url or ""
            if conv_id in observed_ids and isinstance(observation, dict):
                observations.setdefault(conv_id, {})[marketplace] = observation
    result = {}
    for conv_id, notes in conversations:
        vendoo = str(notes.get("vendooStatus") or "")
        vendoo = vendoo if vendoo in VENDOO_STATUSES else "draft"
        quantity = max(1, quantities.get(conv_id, 1))
        own = lines.get(conv_id, [])
        units = sum(_units(line.quantity) for line in own)
        bundle_moments: list[datetime | None] = []
        if conv_id in bundle_links:
            b_id, comp_qty = bundle_links[conv_id]
            b_own = bundle_lines.get(b_id, [])
            if b_own:
                units += sum(_units(line.quantity) for line in b_own) * comp_qty
                bundle_moments.extend(sale_moment(line) for line in b_own)
        marks = notes.get("marketplaceMarks")
        if not isinstance(marks, dict):
            marks = {}
        with_lines = {line.marketplace for line in own}
        mark_moments = []
        for marketplace, mark in marks.items():
            # A mark made before Mark as sold recorded a sale line.
            if isinstance(mark, dict) and mark.get("state") == "sold" and marketplace not in with_lines:
                units += 1
                mark_moments.append(_time(mark.get("at")))
        sold_out = units > 0 and quantity > 1 and _read_sold_out(observations.get(conv_id, {}), own)
        if vendoo == "sold" or units >= quantity or sold_out:
            # The latest sale Analytics counts, so the Sold tab orders sales as Analytics lists them.
            counted = counted_sales(own, quantity)
            moments = [*(sale_moment(line) for line in counted), *bundle_moments] if (own or bundle_moments) else mark_moments
            # Only the sales Analytics counts: a cleanup report from clearing
            # another listing after the sale did not sell the item there.
            sold_on = {line.marketplace for line in counted} | {
                name for name, mark in marks.items() if isinstance(mark, dict) and mark.get("state") == "sold"}
            result[conv_id] = ItemStatus("sold", units, quantity, max(filter(None, moments), default=None),
                                         own=vendoo != "sold", sold_on=tuple(sorted(name for name in sold_on if name in MARKETPLACES)))
            continue
        sold_at = max(filter(None, [*(sale_moment(line) for line in own), *mark_moments]), default=None)
        live_direct = direct.get(conv_id, {})
        removed = set(removed_marketplaces(notes, live_direct))
        # A delete Anteroom confirmed after the seller marked a listing live ends that listing.
        listed_marks = [name for name, mark in marks.items()
                        if isinstance(mark, dict) and mark.get("state") == "listed" and name not in removed]
        # Only marketplaces Anteroom can delist count: Vendoo's import also names
        # ones it cannot reach (Sellwild, Facebook), which would otherwise keep
        # an item the seller delisted everywhere active.
        vendoo_live = [str(name) for name in notes.get("vendooMarketplaces") or []
                       if str(name) in MARKETPLACES and str(name) not in removed] \
            if isinstance(notes.get("vendooMarketplaces"), list) else []
        if live_direct or listed_marks:
            status = "active"
        elif vendoo == "active":
            status = "draft" if removed and not vendoo_live else "active"
        else:
            status = vendoo
        decided = bool(units or live_direct or listed_marks or removed)
        result[conv_id] = ItemStatus(status, units, quantity, sold_at, own=decided)
    return result


def status_for(db: Session, conv_id: str, notes: dict) -> ItemStatus:
    return statuses(db, [(conv_id, notes)])[conv_id]


def sold_units(db: Session, conversations: list) -> dict[str, ItemStatus]:
    """Status for the items with a sale on Anteroom's ledger, so a row can say "1 of 3 sold"."""
    from anteroom.services.vendoo_import import parse_notes

    result = {}
    for start in range(0, len(conversations), 500):
        batch = conversations[start:start + 500]
        with_sales = set(paid_lines(db, {conv.id for conv in batch}))
        result.update(statuses(db, [(conv.id, parse_notes(conv.notes)) for conv in batch if conv.id in with_sales]))
    return result
