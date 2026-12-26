"""Seller-confirmed delisting: delete an item's live listings on named marketplaces.

Delist means the listing is removed from the marketplace. eBay has no delete,
so its listing is ended. The
marketplace where the item sold is never touched. Nothing here runs on a
timer, a queue, or a retry: each call names its marketplaces and carries the
seller's confirmation, except the follow-up after a sale the seller turned
on (``sale_delist_followup``), which repeats a delist that did not confirm.
Deleting is safe to repeat, because every marketplace step reads the listing
first and reports one that is already gone as deleted. Already gone records
the listing as absent; it is never read as a sale.

The seller can also correct what Anteroom knows: mark a marketplace listed
(with its link), sold, or not listed. A mark changes only Anteroom's record,
never the marketplace, and stands until the marketplace reports something
newer: a sale after a "listed" mark, or a different listing after a "not
listed" one.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Sequence
from uuid import uuid4
from urllib.parse import urlsplit
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import update
from sqlalchemy.orm import Session

from anteroom.domain.marketplaces import DIRECT_MARKETPLACES
from anteroom.models.automation import MarketplaceRelistRule
from anteroom.models.conversation import Conversation
from anteroom.models.marketplace_listing import MarketplaceListing, UNSETTLED_STATES
from anteroom.models.marketplace_sale import MarketplaceSale, PAID_STATUSES
from anteroom.repositories.item_summaries import ItemSummary
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo, as_dict
from anteroom.repositories.queries import ConversationRepo, JobRepo, ListingRepo
from anteroom.services import browser_bridge, clock, marketplace_accounts
from anteroom.services.api_job_lock import claim_api_job, job_is_live, release_api_job, start_gate
from anteroom.services.listing_result import scrub
from anteroom.services.marketplace_identity import listing_id, listing_reference
from anteroom.services.vendoo_import import merge_notes, parse_notes

MARKETPLACES = DIRECT_MARKETPLACES
BROWSER_MARKETPLACES = {"poshmark", "mercari", "depop"}


class DelistError(RuntimeError):
    def __init__(self, status_code: int, detail: str, reason: str | None = None):
        super().__init__(detail)
        self.status_code = status_code
        # Sent as X-Anteroom-Reason so the app can offer the right next step.
        self.reason = reason


def _require_relist_rule(db: Session, rule_id: str, marketplace: str) -> None:
    rule = db.get(MarketplaceRelistRule, rule_id, with_for_update=True)
    if not rule or rule.marketplace != marketplace or not rule.enabled:
        raise DelistError(409, "The relist rule was turned off. Nothing was delisted.", reason="relist_rule_disabled")


def _now() -> str:
    return clock.utc_now().isoformat(timespec="seconds")


def _time(value) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _sold_on(db: Session, conv_id: str, notes: dict, native: dict) -> dict[str, datetime | None]:
    """Where the item sold, and when that was last reported (None when unknown)."""
    from anteroom.services.sale_inventory import stocks_after_sales

    sales = _current_sales(conv_id, db.query(MarketplaceSale).filter(
        MarketplaceSale.conversation_id == conv_id, MarketplaceSale.order_status.in_(PAID_STATUSES)), notes, native)
    return _sold_from(notes, sales, stocks_after_sales(db, [key for _row, key in sales]))


def _current_sales(conv_id: str, rows, notes: dict, native: dict) -> list[tuple[MarketplaceSale, tuple]]:
    """Paid sale lines of the listing each marketplace has now, with their stock keys; a replaced listing's sales are left out."""
    current = []
    for row in rows:
        mark = _notes_dict(notes, "marketplaceMarks").get(row.marketplace)
        if not isinstance(mark, dict):
            mark = {}
        deleted = _notes_dict(notes, "marketplaceDelists").get(row.marketplace)
        url, _source = current_listing(row.marketplace, (native.get(row.marketplace) or {}).get("listing_url"),
                                       _notes_dict(notes, "vendooListingUrls").get(row.marketplace), mark,
                                       deleted if isinstance(deleted, dict) else {})
        current_id = listing_id(row.marketplace, url)
        if not current_id and isinstance(deleted, dict) and deleted.get("state") == "deleted":
            current_id = deleted.get("listing_id")
        if current_id and row.listing_id and current_id != row.listing_id:
            continue
        current.append((row, (conv_id, row.marketplace, row.listing_id)))
    return current


def _sold_from(notes: dict, sales: list[tuple[MarketplaceSale, tuple]], stocks: dict) -> dict[str, datetime | None]:
    sold = reported_sales(notes)
    for row, key in sales:
        if stocks[key]["status"] == "sold_out":
            stamp, known = _time(row.received_at), sold.get(row.marketplace)
            sold[row.marketplace] = max(filter(None, (stamp, known)), default=None)
    return sold


def reported_sales(notes: dict) -> dict[str, datetime | None]:
    """Sale reports stored on the item, without querying native sale records."""
    sold: dict[str, datetime | None] = {}
    sale = notes.get("vendooSale")
    if not isinstance(sale, dict):
        sale = {}
    if sale.get("marketplace"):
        sold[str(sale["marketplace"]).lower()] = None
    dates = notes.get("vendooDates")
    if not isinstance(dates, dict):
        dates = {}
    sold_by = dates.get("soldByMarketplace")
    if not isinstance(sold_by, dict):
        sold_by = {}
    for name, when in sold_by.items():
        if when:
            marketplace = str(name).lower()
            sold[marketplace] = max(filter(None, (_time(when), sold.get(marketplace))), default=None)
    return sold


def _notes_dict(notes: dict, key: str) -> dict:
    value = notes.get(key)
    return value if isinstance(value, dict) else {}


def current_listing(marketplace: str, anteroom_url, vendoo_url, mark: dict, deleted: dict) -> tuple[str | None, str | None]:
    """The listing link that names this marketplace's listing now, and who reported it."""
    candidates = [(anteroom_url, "anteroom")]
    # The imported snapshot predates Anteroom's removal. Clearing a direct
    # listing must not bring its superseded import back as a live listing.
    if deleted.get("state") != "deleted" or listing_id(marketplace, vendoo_url) == deleted.get("listing_id"):
        candidates.append((vendoo_url, "vendoo"))
    if mark.get("state") == "listed":
        marked_id = listing_id(marketplace, mark.get("url"))
        direct_id = listing_id(marketplace, anteroom_url)
        # A mark for the removed listing cannot mask a receipt for a different
        # live listing. Keep ordinary seller corrections and same-ID delists.
        superseded = (deleted.get("state") == "deleted" and marked_id
                      and deleted.get("listing_id") == marked_id and direct_id and direct_id != marked_id)
        if not superseded:
            candidates.insert(0, (mark.get("url"), "seller"))
    return next(((url, source) for url, source in candidates if listing_id(marketplace, url)), (None, None))


def removed_marketplaces(notes: dict, anteroom_urls: dict[str, str]) -> list[str]:
    """Marketplaces where Anteroom deleted the listing, or the seller marked it not listed.

    Vendoo is never told about a direct delist, so its record keeps calling the
    item listed there. A newer listing than the one removed counts as live again.
    """
    urls = _notes_dict(notes, "vendooListingUrls")
    delists = _notes_dict(notes, "marketplaceDelists")
    marks = _notes_dict(notes, "marketplaceMarks")
    removed = []
    for marketplace in MARKETPLACES:
        mark = marks.get(marketplace)
        if not isinstance(mark, dict):
            mark = {}
        record = delists.get(marketplace)
        if not isinstance(record, dict):
            record = {}
        # Inventory reads call this for every item. Only removal records need
        # URL resolution to check whether a newer listing superseded them.
        if mark.get("state") != "not_listed" and record.get("state") != "deleted":
            continue
        url, _source = current_listing(marketplace, anteroom_urls.get(marketplace), urls.get(marketplace), mark, record)
        item_id = listing_id(marketplace, url)
        if mark.get("state") == "not_listed" and (not item_id or item_id == mark.get("listing_id")):
            removed.append(marketplace)
        elif record.get("state") == "deleted" and (not item_id or item_id == record.get("listing_id")):
            removed.append(marketplace)
    return removed


def listings(db: Session, conv_id: str, *, conv: Conversation | None = None, native: dict | None = None) -> dict:
    """Each marketplace listing Anteroom knows for this item, and what Delist would do."""
    if conv is None:
        conv = ConversationRepo(db).get(conv_id)
    if not conv:
        raise DelistError(404, "Conversation not found")
    notes = parse_notes(conv.notes)
    if native is None:
        native = MarketplaceListingRepo(db).for_conversation(conv_id)
    return known_listings(notes, native, _sold_on(db, conv_id, notes, native))


def native_for(db: Session, conv_ids) -> dict[str, dict[str, dict]]:
    """Each item's direct marketplace listing records for delist checks, in one narrow query."""
    return MarketplaceListingRepo(db).stock_records_for(conv_ids)


def listings_for(
    db: Session,
    convs: Sequence[Conversation | ItemSummary],
    *,
    native: dict[str, dict[str, dict]] | None = None,
    preloaded_stocks: dict | None = None,
) -> dict[str, dict]:
    """``listings`` for many loaded items, in a fixed number of queries however many items or sales there are."""
    from anteroom.services.sale_inventory import stocks_after_sales

    ids = [conv.id for conv in convs]
    if native is None:
        native = native_for(db, ids)
    rows: dict[str | None, list[MarketplaceSale]] = {}
    for row in db.query(MarketplaceSale).filter(MarketplaceSale.conversation_id.in_(ids),
                                                MarketplaceSale.order_status.in_(PAID_STATUSES)):
        rows.setdefault(row.conversation_id, []).append(row)
    notes = {conv.id: parse_notes(conv.notes) for conv in convs}
    sales = {conv.id: _current_sales(conv.id, rows.get(conv.id, ()), notes[conv.id], native.get(conv.id, {}))
             for conv in convs}
    all_keys = [key for current in sales.values() for _row, key in current]
    if preloaded_stocks is not None:
        stocks = dict(preloaded_stocks)
        missing = [key for key in all_keys if key not in stocks]
        if missing:
            stocks.update(stocks_after_sales(db, missing))
    else:
        stocks = stocks_after_sales(db, all_keys)
    return {conv.id: known_listings(notes[conv.id], native.get(conv.id, {}), _sold_from(notes[conv.id], sales[conv.id], stocks))
            for conv in convs}


def known_listings(notes: dict, native: dict, sold: dict) -> dict:
    """Interpret already-loaded listing links, removals and sale reports."""
    urls = _notes_dict(notes, "vendooListingUrls")
    delists = _notes_dict(notes, "marketplaceDelists")
    marks = _notes_dict(notes, "marketplaceMarks")
    result = {}
    for marketplace in MARKETPLACES:
        binding = native.get(marketplace)
        if not isinstance(binding, dict):
            binding = {}
        mark = marks.get(marketplace)
        if not isinstance(mark, dict):
            mark = {}
        record = delists.get(marketplace)
        if not isinstance(record, dict):
            record = {}
        url, source = current_listing(marketplace, binding.get("listing_url"), urls.get(marketplace), mark, record)
        item_id = listing_id(marketplace, url)
        if mark.get("state") == "not_listed" and (not item_id or item_id == mark.get("listing_id")):
            continue
        sold_here = marketplace in sold
        if mark.get("state") == "listed":
            reported, marked = sold.get(marketplace), _time(mark.get("at"))
            sold_here = bool(reported and marked and reported > marked)
        elif mark.get("state") == "sold":
            sold_here = True
        if not url and not record and not sold_here:
            continue
        item_id = item_id or record.get("listing_id")
        # A newer listing than the one deleted is live again.
        if record and item_id and record.get("listing_id") != item_id:
            record = {}
        result[marketplace] = {"url": url or record.get("url"), "listing_id": item_id, "source": source,
                               "sold_here": sold_here, "state": record.get("state") or "live",
                               "error": record.get("error"), "error_code": record.get("error_code"),
                               "marketplace_message": record.get("marketplace_message"),
                               "at": record.get("at"), "attempts": record.get("attempts"),
                               "already_gone": record.get("already") is True,
                               "ended_by_sale": record.get("ended_by_sale") is True}
        if record.get("verification") == "removed" and record.get("state") == "deleted":
            result[marketplace]["verification"] = "removed"
        elif record.get("check_job") and record.get("state") == "failed":
            result[marketplace]["verification"] = record.get("verification") or "checking"
    return result


def _locked_conversation(db: Session, conv_id: str) -> Conversation:
    """The item, read after this transaction holds its row until commit.

    Notes are read, merged and written back whole, so a read before the lock
    could overwrite another writer's change, such as a sale undo removing its
    Sold mark. A no-op write takes the lock on both databases: Postgres locks
    the row, SQLite takes its single writer lock (its reads never lock). Hold
    it only for the local read-merge-commit, never across a marketplace call.
    """
    db.execute(update(Conversation).where(Conversation.id == conv_id)
               .values(notes=Conversation.notes, updated_at=Conversation.updated_at)
               .execution_options(synchronize_session=False))
    conv = db.query(Conversation).filter(Conversation.id == conv_id).populate_existing().first()
    assert conv is not None
    return conv


def _store(db: Session, conv_id: str, key: str, marketplace: str, value: dict | None) -> None:
    conv = _locked_conversation(db, conv_id)
    current = _notes_dict(parse_notes(conv.notes), key)
    current = {name: entry for name, entry in current.items() if name != marketplace}
    conv.notes = merge_notes(conv.notes, {key: {**current, **({marketplace: value} if value else {})}})
    db.commit()


def _owns_removal(db: Session, conv_id: str, name: str, job_id: str, item_id: str) -> bool:
    conv = _locked_conversation(db, conv_id)
    receipt = _notes_dict(parse_notes(conv.notes), "marketplaceDelists").get(name) or {}
    current = listings(db, conv_id, conv=conv).get(name) or {}
    return receipt.get("check_job") == job_id and current.get("listing_id") == item_id and not current.get("sold_here")


def _record(db: Session, conv_id: str, marketplace: str, value: dict, job_id: str | None = None) -> None:
    if job_id is None or _owns_removal(db, conv_id, marketplace, job_id, value["listing_id"]):
        _record_delete(db, conv_id, marketplace, value)


# A delist that recorded a failure on some marketplace, in ``marketplaceDelists``.
DELIST_INCOMPLETE = "A delist did not finish."

SALE_PINS = "saleDelistTargets"


def sale_pins(notes: dict) -> dict[str, dict[str, str]]:
    """The listing each sale left up on each other marketplace, by sale ID."""
    pins = {}
    for sale_id, pin in _notes_dict(notes, SALE_PINS).items():
        targets = pin.get("targets") if isinstance(pin, dict) else None
        if isinstance(targets, dict):
            pins[sale_id] = {name: str(item) for name, item in targets.items() if isinstance(item, str) and item}
    return pins


def pin_sale(db: Session, conv_id: str, sale_id: str, targets: dict[str, str]) -> dict[str, str]:
    """Record once which listings a sale left up elsewhere, and return what is recorded.

    The first record stands: a listing put up later, such as a relist, is never added to it.
    """
    conv = _locked_conversation(db, conv_id)
    pinned = sale_pins(parse_notes(conv.notes)).get(sale_id)
    if pinned is not None:
        db.rollback()
        return pinned
    pins = _notes_dict(parse_notes(conv.notes), SALE_PINS)
    conv.notes = merge_notes(conv.notes, {SALE_PINS: {**pins, sale_id: {"targets": targets, "at": _now()}}})
    db.commit()
    return targets


def _forget_deleted_listing(db: Session, conv_id: str, marketplace: str, deleted_id: str | None) -> None:
    """A confirmed delete of Anteroom's listing leaves nothing live, so its record rests as Mark as not listed leaves it.

    Without this the record still reads published and List refuses the item
    as already listed. The marketplace IDs stay, so a new List reuses them.
    A delete of a different listing (a duplicate the seller linked) leaves
    Anteroom's own listing live, so its record stays.
    """
    records = MarketplaceListingRepo(db)
    row = records.row(conv_id, marketplace)
    record = as_dict(row)
    if record.get("state") not in {"published", "pending_review"}:
        return
    live_id = listing_id(marketplace, record.get("listing_url"))
    if live_id and deleted_id and str(live_id) != str(deleted_id):
        return
    from anteroom.services import marketplace_connections
    from anteroom.services.native_marketplaces import _resting_state

    if row is not None:
        marketplace_connections.archive_listing(db, row, end_reason="delisted", deleted_id=deleted_id)
    records.save(conv_id, marketplace, {"error": None, "error_code": None, "error_fields": None, "marketplace_message": None,
                                        "retry_after": None, "etsy_pending_write": None,
                                        "state": _resting_state(marketplace, record), "listing_url": None,
                                        "listing_id": None, "revision_id": None, "listed_price": None,
                                        "listed_quantity": None},
                 connection_id=row.connection_id if row is not None else None)


MARKS = ("listed", "sold", "not_listed")


def mark(db: Session, conv_id: str, marketplace: str, state: str, url: str | None = None,
         relink_deleted: bool = False, *, expected_job_id: str | None = None) -> dict:
    # Serialise duplicate validation and the local write with other seller
    # marks and direct action starts across processes.
    with start_gate(db):
        if expected_job_id:
            record = MarketplaceListingRepo(db).get(conv_id, marketplace)
            event = JobRepo(db).latest_event(expected_job_id, "native_result")
            candidates = (event.payload or {}).get("candidates", []) if event else []
            if (record.get("job_id") != expected_job_id or record.get("state") not in UNSETTLED_STATES
                    or state != "listed" or not any(item.get("url") == url for item in candidates)):
                raise DelistError(409, "The listing result changed. Refresh this item to see its current status.")
        return _mark(db, conv_id, marketplace, state, url, relink_deleted)


def _mark(db: Session, conv_id: str, marketplace: str, state: str, url: str | None, relink_deleted: bool = False) -> dict:
    """Record what the seller says about one marketplace. The marketplace itself is not touched.

    A mark also settles an unconfirmed direct listing: the seller has looked.
    """
    if marketplace not in MARKETPLACES or state not in MARKS:
        raise DelistError(400, "Name a marketplace and what to mark it as.")
    if any(str(job.current_step or "") == "native_delist" and job.conversation_id == conv_id for job in JobRepo(db).get_running()):
        raise DelistError(409, "A delist is running. Wait for it to finish.")
    known = listings(db, conv_id).get(marketplace) or {}
    # Full precision: a sale reported later in the same second must still count as newer.
    value: dict = {"state": state, "at": clock.utc_now().isoformat()}
    if state == "listed":
        reference = listing_reference(marketplace, url)
        if not reference:
            raise DelistError(400, f"Paste the {marketplace.title()} listing link, as it appears in the browser's address bar.")
        item_id, clean = reference
        from anteroom.services.relay_sales import matching_listings

        if any(conv.id != conv_id for conv in matching_listings(db, marketplace, item_id)):
            raise DelistError(409, "This marketplace listing is already linked to another item. Resolve the duplicate before linking it here.")
        conv = ConversationRepo(db).get(conv_id)
        if conv is not None:
            # A delist writes through its own sessions; read the record it left.
            db.refresh(conv)
        deleted = _notes_dict(parse_notes(conv.notes if conv else None), "marketplaceDelists").get(marketplace)
        if not relink_deleted and isinstance(deleted, dict) and deleted.get("state") == "deleted" and deleted.get("listing_id") == item_id:
            # An old link pasted back by mistake would make Update, offers and
            # Delist act on a listing that is gone. Only the seller's look can say otherwise.
            name = marketplace.title()
            raise DelistError(409, f"Anteroom delisted this {name} listing. Paste the link to the listing that is live on {name} now, "
                                   f"or confirm it is still there if you just checked.", reason="deleted_listing")
        value.update(url=clean, listing_id=item_id)
    else:
        value.update(url=known.get("url"), listing_id=known.get("listing_id"))
    records = MarketplaceListingRepo(db)
    record = records.get(conv_id, marketplace)
    if record.get("job_id") and job_is_live(db, record["job_id"]):
        raise DelistError(409, f"The {marketplace.title()} action is still running. Wait for it to finish.")
    cleared = {"error": None, "error_code": None, "error_fields": None, "marketplace_message": None, "retry_after": None,
               "etsy_pending_write": None}
    if state == "not_listed" and record.get("state") in {*UNSETTLED_STATES, "published", "pending_review"}:
        from anteroom.services.native_marketplaces import _resting_state

        # Not live: keep the marketplace IDs so a new List reuses them, drop the link.
        records.save(conv_id, marketplace, {**cleared, "state": _resting_state(marketplace, record), "listing_url": None,
                                            "listing_id": None, "revision_id": None, "listed_price": None,
                                            "listed_quantity": None})
    elif state == "listed" and record.get("state") != "published":
        # The seller looked and the listing is there. That is true whether the
        # record was unconfirmed or had already been reset to a resting state
        # after a publish Anteroom could not confirm: the mark is the evidence
        # the machine record was missing, so it becomes live here.
        records.save(conv_id, marketplace, {**cleared, "state": "published", "listing_url": value["url"],
                                            "listing_id": value["listing_id"], "listed_price": None,
                                            "listed_quantity": None})
    elif state != "not_listed" and record.get("state") in UNSETTLED_STATES:
        # The seller saw it listed, not at which price or quantity: the unconfirmed action may not have changed them.
        records.save(conv_id, marketplace, {**cleared, "state": "published", "listed_price": None,
                                            "listed_quantity": None})
    if record.get("job_id") and record.get("state") in UNSETTLED_STATES and JobRepo(db).get(record["job_id"]):
        JobRepo(db).add_event(record["job_id"], "native_marked", None, {"marketplace": marketplace, "mark": state})
    _store(db, conv_id, "marketplaceMarks", marketplace, value)
    # Marking listed or not listed starts the record over; a sale keeps how the listing ended.
    if state != "sold":
        _store(db, conv_id, "marketplaceDelists", marketplace, None)
    else:
        from anteroom.services.draft_scheduling import unschedule_on_sale

        if unschedule_on_sale(db, conv_id):
            db.commit()
    if state == "listed":
        from anteroom.services.draft_scheduling import reconcile_schedule_after_publish
        from anteroom.services.relay_sales import reconcile_unmatched

        reconcile_schedule_after_publish(db, conv_id)
        reconcile_unmatched(db, conversation_id=conv_id)
    return listings(db, conv_id)


async def _delete_ebay(item_id: str, record: dict | None = None) -> dict:
    from anteroom.services.ebay_client import EbayClient, EbayFailure

    client = await EbayClient.connect()
    record = record or {}
    group_key = str(record.get("ebay_group_key") or "")
    offers = record.get("ebay_variant_offers")
    if not isinstance(offers, dict):
        offers = {}
    if group_key and offers and str(record.get("ebay_listing_id") or "") == item_id:
        # A listing with variations Anteroom made: end the whole group, and keep its offers to list again.
        from anteroom.services.ebay_variations import end_group

        return await end_group(client, group_key, [str(offer_id) for offer_id in offers.values()])
    try:
        await client.trading("EndFixedPriceItem", {"ItemID": item_id, "EndingReason": "NotAvailable"})
    except EbayFailure as exc:
        # 1047: the listing has already ended. Match only as an error code, never an item ID or substring.
        if (re.search(r"(?:^|\|)\s*1047:", str(exc.marketplace_message or ""))
                or re.search(r"\bError code:\s*(?:\d+,\s*)*1047\b", str(exc))):
            return {"ok": True, "state": "deleted", "already": True}
        raise
    return {"ok": True, "state": "deleted"}


async def _delete_etsy(item_id: str) -> dict:
    from anteroom.services import keychain
    from anteroom.services.etsy_listings import connected_shop_id
    from anteroom.services.etsy_workspace import assert_identity as assert_etsy_identity

    shop_id = await asyncio.to_thread(connected_shop_id)
    account = (await asyncio.to_thread(keychain.get_marketplace_accounts)).get("etsy") or {}
    expected_identity: tuple[str, str] | None = (
        (str(account["accountId"]), str(account.get("connectedAt", "")))
        if str(account.get("accountId") or "") == shop_id and account.get("accessToken")
        else None
    )

    async def _verify_shop() -> None:
        if expected_identity is not None:
            await asyncio.to_thread(assert_etsy_identity, expected_identity)
        elif await asyncio.to_thread(connected_shop_id) != shop_id:
            raise ValueError("The Etsy connection changed. Review the action again.")

    try:
        remote = await marketplace_accounts.etsy_api(
            "GET", f"listings/{item_id}", expected_identity=expected_identity, allow_not_found=True,
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            return {"ok": True, "state": "deleted", "already": True}
        raise
    if remote is None:
        return {"ok": True, "state": "deleted", "already": True}
    if str(remote.get("shop_id")) != shop_id:
        raise ValueError("This Etsy listing belongs to another shop. Connect the shop that owns it.")
    if remote.get("state") == "sold_out":
        return {"ok": True, "state": "sold", "already": True,
                "marketplace_message": "This Etsy listing has sold out. It was not deleted."}
    await _verify_shop()
    await marketplace_accounts.etsy_api("DELETE", f"listings/{item_id}", expected_identity=expected_identity)
    await _verify_shop()
    return {"ok": True, "state": "deleted"}


def _marketplace_message(marketplace: str, exc: Exception) -> str | None:
    if marketplace == "etsy":
        from anteroom.services.etsy_listings import marketplace_message

        return marketplace_message(exc)
    return scrub(getattr(exc, "marketplace_message", None))


def _failure_text(marketplace: str, exc: Exception) -> str:
    from anteroom.services.etsy_listings import _error_text

    if marketplace == "etsy":
        return _error_text(exc)
    if isinstance(exc, browser_bridge.BrowserBridgeError):
        return "Chrome did not confirm the removal."
    return str(exc) or "The marketplace did not confirm the removal."


async def _check_removal(job, name: str, payload: dict, cloud: bool) -> str | None:
    """Read only the original listing. Accept absence evidence tied to the exact ID."""
    item_id = payload["listing_id"]
    try:
        async with asyncio.timeout(70):
            if name == "ebay":
                from anteroom.services.marketplace_inventory import _ebay

                state = (await _ebay(item_id)).get("state")
                return "deleted" if state in {"ended", "completed"} else "present" if state == "active" else None
            elif name == "etsy":
                try:
                    remote = await marketplace_accounts.etsy_api("GET", f"listings/{item_id}", allow_not_found=True)
                    if remote is None:
                        return "deleted"
                    if str(remote.get("listing_id")) == item_id and remote.get("state") == "active":
                        return "present"
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code == 404:
                        return "deleted"
            else:
                operation = str(uuid4())
                read = {"marketplace": name, "operation_id": operation,
                        "context": {"marketplace": name, "action": "check_removal", "listing_id": item_id,
                                    "seller_region": payload.get("seller_region")}}
                if cloud:
                    from anteroom.services import cloud_marketplace

                    reply = await cloud_marketplace.execute(name, {
                        "type": "marketplace.result", "job_id": job.id, "message_id": operation, "payload": read,
                    }, timeout=65)
                else:
                    reply = await browser_bridge.request(job, "marketplace.result", read, timeout=65)
                result = reply.get("result") or {}
                if (reply.get("finished") is True and result.get("ok") is True
                        and result.get("state") in {"deleted", "present"} and result.get("listing_id") == item_id):
                    return result["state"]
    except Exception:  # An inconclusive read preserves the original failure.
        logging.getLogger(__name__).info("Could not verify %s listing removal", name)
    return None


def _due_removals(db: Session, *, force_chrome_waiting: bool = False):
    now = clock.naive_utc_now()
    query = db.query(MarketplaceListing.conversation_id, MarketplaceListing.marketplace)
    if force_chrome_waiting:
        query = query.filter(MarketplaceListing.removal_check_at.isnot(None))
    else:
        query = query.filter(MarketplaceListing.removal_check_at <= now)
    return [(cid, name) for cid, name in query]


def request_removal_check(db: Session, conv_id: str, name: str) -> dict:
    current = listings(db, conv_id)
    if not (current.get(name) or {}).get("verification"):
        raise DelistError(409, "There is no unresolved removal to check.")
    conv = _locked_conversation(db, conv_id)
    receipt = _notes_dict(parse_notes(conv.notes), "marketplaceDelists").get(name) or {}
    if receipt.get("state") != "failed" or not receipt.get("check_job") or receipt.get("listing_id") != current[name]["listing_id"]:
        raise DelistError(409, "The marketplace listing changed before the check started.")
    _record_delete(db, conv_id, name, {**receipt, "verification": "checking", "reads": 0}, commit=False)
    row = MarketplaceListingRepo(db).row(conv_id, name)
    assert row is not None
    row.removal_check_at = clock.naive_utc_now()
    db.commit()
    return listings(db, conv_id)


def _pending_removal(db: Session, conv_id: str, name: str):
    conv = _locked_conversation(db, conv_id)
    row = MarketplaceListingRepo(db).row(conv_id, name)
    receipt = _notes_dict(parse_notes(conv.notes), "marketplaceDelists").get(name) or {}
    current = listings(db, conv_id, conv=conv).get(name) or {}
    if (not row or not row.removal_check_at or not receipt.get("check_job")
            or receipt.get("state") not in {"deleting", "failed"} or current.get("sold_here")
            or current.get("listing_id") != receipt.get("listing_id")):
        if row and row.removal_check_at:
            row.removal_check_at = None
            db.commit()
        return None
    return row, receipt


def _claim_removal(db: Session, conv_id: str, name: str, *, force_chrome_waiting: bool = False) -> dict | None:
    from anteroom.services import cloud_sessions
    from anteroom.services.extension_connection import current_extension

    pending = _pending_removal(db, conv_id, name)
    now = clock.naive_utc_now()
    if not pending:
        return None
    row, receipt = pending
    waiting_chrome = force_chrome_waiting and receipt.get("verification") == "waiting_for_chrome"
    if row.removal_check_at is None or (row.removal_check_at > now and not waiting_chrome) or job_is_live(db, receipt["check_job"]):
        return None
    available = name not in BROWSER_MARKETPLACES or (
        cloud_sessions.has_active_session(name, db) if receipt.get("cloud") else current_extension().connected)
    if not available:
        state = "reconnect" if receipt.get("cloud") else "waiting_for_chrome"
        _record_delete(db, conv_id, name, {**receipt, "state": "failed", "verification": state}, commit=False)
        row.removal_check_at = now + timedelta(seconds=30)
        db.commit()
        return None
    # Longer than the read deadline. A process exit leaves this read recoverable.
    row.removal_check_at = now + timedelta(seconds=90)
    db.commit()
    return receipt


def _finish_removal_read(db: Session, conv_id: str, name: str, receipt: dict, result: str | None) -> None:
    pending = _pending_removal(db, conv_id, name)
    if not pending or pending[1] != receipt:
        return
    if result == "deleted":
        job_id = receipt["check_job"]
        job = JobRepo(db).get(job_id)
        removed = {**receipt, "already": True, "verification": "removed", "error_code": None}
        prepared = (job.listing_snapshot or {}).get("_mercari_replacement") if job and name == "mercari" else None
        if isinstance(prepared, dict) and prepared.get("draft_url") and job and job.approved_revision_id:
            # A Mercari relist delete whose reply was lost: keep the verified draft it prepared.
            _deleted_with_replacement(db, conv_id, removed, {
                "state": "draft", "draft_url": prepared["draft_url"], "revision_id": job.approved_revision_id,
                "job_id": job_id, "action": "save_draft",
            })
        else:
            _deleted(db, conv_id, name, removed)
        if job and job.status == "failed":
            notes = _notes_dict(parse_notes(_locked_conversation(db, conv_id).notes), "marketplaceDelists")
            names = (job.listing_snapshot or {}).get("delist") or []
            if names and all(isinstance(notes.get(m), dict) and notes[m].get("check_job") == job_id
                             and notes[m].get("state") == "deleted" for m in names):
                job.status, job.last_error = "completed", None
                db.commit()
        return
    row, _ = pending
    reads = int(receipt.get("reads", 0)) + 1
    verification = "still_present" if result == "present" else "needs_review" if reads >= 3 else "checking"
    _record_delete(db, conv_id, name, {**receipt, "state": "failed", "verification": verification,
                                       "reads": reads}, commit=False)
    row.removal_check_at = (clock.naive_utc_now() + timedelta(minutes=reads)
                            if verification == "checking" else None)
    db.commit()


async def reconcile_removals(*, force_chrome_waiting: bool = False) -> None:
    from types import SimpleNamespace

    from anteroom.database import in_worker_session

    for conv_id, name in await in_worker_session(lambda db: _due_removals(db, force_chrome_waiting=force_chrome_waiting)):
        receipt = await in_worker_session(
            lambda db, cid=conv_id, market=name: _claim_removal(db, cid, market, force_chrome_waiting=force_chrome_waiting)
        )
        if not receipt:
            continue
        region = "CA" if urlsplit(receipt["url"]).hostname in {"poshmark.ca", "www.poshmark.ca"} else "US"
        result = await _check_removal(SimpleNamespace(id=receipt["check_job"]), name,
                                      {"listing_id": receipt["listing_id"], "seller_region": region}, bool(receipt.get("cloud")))
        await in_worker_session(_finish_removal_read, conv_id, name, receipt, result)


async def delist(conv_id: str, marketplaces: list[str], confirm: bool, *, expected: dict[str, str] | None = None,
                 sale_id: str | None = None, relist_rule_id: str | None = None,
                 requested_by: str | None = None, expected_revision_id: str | None = None,
                 candidate_id: str | None = None,
                 expected_photo_versions: tuple[tuple[str, str, str], ...] | None = None) -> dict:
    """Delete the named listings. Runs as a job holding the automation slot, so no Send starts into Chrome meanwhile.

    ``expected`` pins the listing ID to delete on each marketplace: when one names
    another listing now, such as a relist, nothing is deleted. ``sale_id`` names the
    sale a delist after a sale follows: once that order is no longer paid, or the
    item has stock again, nothing is deleted. A follow-up stops before its
    next marketplace if automatic delisting is turned off.

    A relist rule must still be enabled when a delete is recorded as started.
    A checked replacement revision must still be current at that point.
    ``requested_by`` names the agent the seller allowed to ask for it.

    Each database step runs on a worker thread with its own session; none is open while
    eBay, Etsy or Chrome answers.
    """
    from types import SimpleNamespace

    from anteroom import sandbox
    from anteroom.database import claim_in_worker_session, in_worker_session
    from anteroom.services.sale_delist_followup import _enabled

    if sandbox.enabled():
        raise DelistError(403, sandbox.LISTING_DETAIL)

    async def _undo_open_delist(claimed) -> None:
        _, _, claimed_job_id, _ = claimed
        try:
            await in_worker_session(
                lambda db: JobRepo(db).update_status(
                    claimed_job_id, "failed", "native_delist", error="The delist was cancelled before it started.",
                )
            )
        finally:
            release_api_job(claimed_job_id)

    names, known, job_id, cloud_names = await claim_in_worker_session(
        _open_delist, _undo_open_delist, conv_id, marketplaces, confirm, expected, sale_id, requested_by, relist_rule_id
    )
    job = SimpleNamespace(id=job_id)
    failed = False
    skipped: list[str] = []
    disabled_rule: DelistError | None = None
    try:
        for index, name in enumerate(names):
            if sale_id is not None and not await asyncio.to_thread(_enabled):
                skipped = names[index:]
                break
            entry = known[name]
            base = {"listing_id": entry["listing_id"], "url": entry["url"], "at": _now(),
                    "attempts": _attempt(entry), "check_job": job_id, "cloud": name in cloud_names}
            replacement = None
            if candidate_id:
                base["candidate_id"] = candidate_id
            if name == "mercari" and relist_rule_id is not None:
                from anteroom.services.native_marketplaces import NativeMarketplaceError, prepare_mercari_relist

                if not expected_revision_id:
                    raise DelistError(409, "Mercari Auto-Relist requires a saved replacement revision.")
                try:
                    if candidate_id:
                        replacement = await prepare_mercari_relist(
                            conv_id, expected_revision_id, job_id, candidate_id, relist_rule_id,
                        )
                    else:
                        replacement = await prepare_mercari_relist(conv_id, expected_revision_id, job_id)
                except NativeMarketplaceError as exc:
                    raise DelistError(exc.status_code, str(exc), reason=exc.reason) from exc
            try:
                if sale_id is None:
                    ebay_record = await in_worker_session(
                        _start_delete, conv_id, name, base, job_id, relist_rule_id, expected_revision_id,
                        expected_photo_versions, candidate_id,
                    )
                else:
                    ebay_record = await in_worker_session(_start_followup_delete, conv_id, name, base, job_id, sale_id)
            except DelistError as exc:
                if exc.reason == "relist_rule_disabled":
                    disabled_rule = exc
                    break
                if exc.reason != "sale_changed":
                    raise
                skipped = names[index:]
                break
            from anteroom.services import marketplace_write_permit as permits

            if sale_id is not None:
                write_permit = permits.for_sale_delist_followup(
                    name, conv_id, sale_id=sale_id, expected_listing_id=entry["listing_id"], job_id=job_id,
                )
            elif relist_rule_id is not None:
                write_permit = permits.for_auto_relist(
                    name, "delist", conv_id, relist_rule_id=relist_rule_id,
                    job_id=job_id, expected_listing_id=entry["listing_id"],
                )
            elif requested_by and requested_by.startswith("mcp:"):
                write_permit = permits.for_mcp(
                    name, "delist", conv_id, requested_by=requested_by, confirm=confirm,
                    job_id=job_id, expected_listing_id=entry["listing_id"],
                )
            else:
                write_permit = permits.for_seller_confirm(
                    name, "delist", conv_id, confirm=confirm,
                    job_id=job_id, expected_listing_id=entry["listing_id"],
                )
            permits.require_permit(write_permit, marketplace=name, action="delist", listing_id=entry["listing_id"])
            payload = {"marketplace": name, "listing_id": entry["listing_id"], "confirm": True}
            if name in ("poshmark", "depop", "mercari"):
                from anteroom.services import marketplace_connections

                def _expected_browser_account(db: Session, market: str = name) -> str | None:
                    row = MarketplaceListingRepo(db).row(conv_id, market)
                    return marketplace_connections.expected_account_id(
                        db, market, connection_id=row.connection_id if row is not None else None,
                    )

                expected_acct = await in_worker_session(_expected_browser_account)
                if expected_acct:
                    payload["expected_account_id"] = expected_acct
            if relist_rule_id is not None and name == "depop":
                payload["action"] = "relist"
            # A saved listing keeps its original site when the seller moves.
            if name == "poshmark" and urlsplit(entry["url"]).hostname in {"poshmark.ca", "www.poshmark.ca"}:
                payload["seller_region"] = "CA"
            try:
                if replacement:
                    result = await browser_bridge.request(job, "marketplace.execute", {
                        **payload, **replacement, "action": "delete_for_relist", "operation_id": f"{job_id}-d",
                    }, timeout=90)
                elif name == "ebay":
                    result = await _delete_ebay(entry["listing_id"], ebay_record)
                elif name == "etsy":
                    result = await _delete_etsy(entry["listing_id"])
                elif name in cloud_names:
                    from anteroom.services import cloud_marketplace

                    result = await cloud_marketplace.execute(
                        name,
                        {
                            "type": "marketplace.delete",
                            "job_id": job.id,
                            "message_id": f"{job.id}-{name}",
                            "payload": payload,
                        },
                        timeout=90,
                    )
                else:
                    result = await browser_bridge.request(job, "marketplace.delete", payload, timeout=90)
                gone = not replacement and _mercari_gone(name, result)
                sold_here = not replacement and result.get("ok") is True and result.get("state") == "sold"
                if result.get("ok") is True and result.get("state") in {"deleted", "sold"} or gone:
                    if name in ("poshmark", "depop", "mercari") and isinstance(result, dict) and result.get("observedAccountId"):
                        from anteroom.services import marketplace_connections

                        await in_worker_session(
                            marketplace_connections.record_browser_account,
                            name,
                            result["observedAccountId"],
                        )
                    # Already absent is a reconciliation of the listing, never evidence of a sale.
                    # Who removed it is not known: only that the marketplace no longer has it.
                    already = gone or sold_here or result.get("already") is True
                    receipt = {
                        **base, "already": True, "marketplace_message": scrub(result.get("marketplace_message")),
                        **({"ended_by_sale": True} if sold_here else {}),
                    } if already else base
                    if replacement:
                        await in_worker_session(_deleted_with_replacement, conv_id, receipt, {
                            "state": "draft", "draft_url": replacement["draft_url"], "revision_id": expected_revision_id,
                            "job_id": job_id, "action": "save_draft",
                        })
                    else:
                        await in_worker_session(_deleted, conv_id, name, receipt)
                else:
                    failed = True
                    if result.get("error_code") not in {"network", "uncertain"}:
                        base.pop("check_job", None)
                    await in_worker_session(_record, conv_id, name, {
                        **base, "state": "failed", "at": _now(),
                        "error": str(result.get("error") or "The marketplace did not confirm the delete.")[:300],
                        "error_code": scrub(result.get("error_code")),
                        "marketplace_message": scrub(result.get("marketplace_message"))}, job_id)
            except Exception as exc:  # noqa: BLE001 - recorded per marketplace for the seller
                if not isinstance(exc, (browser_bridge.BrowserBridgeError, TimeoutError, httpx.TransportError)):
                    base.pop("check_job", None)
                failed = True
                await in_worker_session(_record, conv_id, name, {
                    **base, "state": "failed", "at": _now(), "error": _failure_text(name, exc)[:300],
                    "error_code": "chrome_unavailable" if isinstance(exc, browser_bridge.BrowserBridgeError) else None,
                    "marketplace_message": _marketplace_message(name, exc)}, job_id)
        await in_worker_session(lambda db: JobRepo(db).update_status(
            job_id, "failed" if failed else "completed", "native_delist",
            error=DELIST_INCOMPLETE if failed else None,
            # A follow-up retry alerts the operator itself, on its first try and every few after.
            failure_log_level=logging.INFO if sale_id else logging.ERROR))
    except BaseException as exc:
        message = str(exc) if isinstance(exc, DelistError) else "The delist stopped before it finished."
        await asyncio.shield(in_worker_session(lambda db: JobRepo(db).update_status(
            job_id, "failed", "native_delist", error=message)))
        raise
    finally:
        release_api_job(job_id)
    if disabled_rule is not None:
        raise disabled_rule
    result = await in_worker_session(listings, conv_id)
    # Skipped marketplaces may have failures from a prior sweep; don't report them as new tries.
    for name in skipped:
        result.pop(name, None)
    return result


def _attempt(entry: dict) -> int:
    """Which try this is at deleting this listing: a failed one before it counts."""
    previous = entry.get("attempts") if entry.get("state") in {"failed", "deleting"} else 0
    return (previous if isinstance(previous, int) and previous > 0 else 0) + 1


def _mercari_gone(name: str, result: dict) -> bool:
    """Mercari refuses the read of a deleted item with these words (2026-11-20).

    Transition for extensions without the check in ``deleteMercari``: remove
    on 2027-01-31, once installed extensions report it as already deleted.
    """
    message = str(result.get("marketplace_message") or "").strip().rstrip(".").lower()
    return name == "mercari" and result.get("error_code") == "rejected" and message == "item is no longer available"


def _open_delist(db: Session, conv_id: str, marketplaces: list[str], confirm: bool,
                 expected: dict[str, str] | None = None, sale_id: str | None = None,
                 requested_by: str | None = None, relist_rule_id: str | None = None) -> tuple[list[str], dict, str, set[str]]:
    from anteroom.services.extension_connection import current_extension

    from anteroom.services import cloud_sessions

    names = list(dict.fromkeys(str(m).strip().lower() for m in marketplaces if str(m or "").strip()))
    if confirm is not True:
        raise DelistError(400, "Confirm the delist before anything is deleted.")
    if not names or any(name not in MARKETPLACES for name in names):
        raise DelistError(400, "Name the marketplaces to delist.")
    with start_gate(db):
        known = listings(db, conv_id)
        for name in names:
            if name == "mercari" and relist_rule_id is not None:
                _require_relist_rule(db, relist_rule_id, name)
            entry = known.get(name)
            if not entry or not entry["listing_id"]:
                raise DelistError(409, f"Anteroom has no {name} listing link for this item.")
            if entry["sold_here"]:
                raise DelistError(409, f"This item sold on {name}. That listing is never deleted.")
        changed = [name for name in names if expected is not None and known[name]["listing_id"] != expected.get(name)]
        if changed:
            raise DelistError(409, f"The {', '.join(changed)} listing changed. Nothing was delisted.", reason="listing_changed")
        sold_at = _require_followup_sale(db, conv_id, sale_id, names) if sale_id is not None else None
        cloud_names = {
            name for name in names
            if name in BROWSER_MARKETPLACES
            and not (name == "depop" and relist_rule_id is not None)
            and cloud_sessions.has_active_session(name, db)
        }
        chrome_needed = (BROWSER_MARKETPLACES & set(names)) - cloud_names
        if chrome_needed and not current_extension().connected:
            raise DelistError(409, "Connect Chrome first.", reason="chrome_unavailable")
        repo = JobRepo(db)
        listing = ListingRepo(db).get_current(conv_id)
        if sale_id is not None:
            from anteroom.services.sale_delist_followup import _went_up_after

            # A seller can mark a listing live again after the sweep selected it.
            conv = db.get(Conversation, conv_id, populate_existing=True)
            notes = parse_notes(conv.notes if conv else None)
            marks = _notes_dict(notes, "marketplaceMarks")
            native = MarketplaceListingRepo(db).for_conversation(conv_id)
            if any(_went_up_after(name, known[name]["listing_id"], native, marks, sold_at) for name in names):
                raise DelistError(409, "A marketplace listing was listed again after the sale. Nothing was delisted.",
                                  reason="listing_changed")
        from anteroom.services.listing_promotions import has_active_account_send

        if repo.get_active() or has_active_account_send(db):
            raise DelistError(409, "Another automation job is queued or running. Wait for it to finish.")
        snapshot: dict[str, object] = {"delist": names}
        if sale_id is not None or relist_rule_id is not None:
            snapshot["_started_by"] = "automation"
        job = repo.create(conv_id, (listing.current_revision_id or "") if listing else "", snapshot,
                          status="dispatched", current_step="native_delist", requested_by=requested_by)
        claim_api_job(db, job.id)
    return names, known, job.id, cloud_names


def _require_followup_sale(db: Session, conv_id: str, sale_id: str, names: list[str], *,
                           lock: bool = False) -> datetime:
    from anteroom.services.sale_delist_followup import WINDOW
    from anteroom.services.sale_inventory import stock_after_sale

    sale = db.get(MarketplaceSale, sale_id, with_for_update=lock, populate_existing=True)
    sold_at = _time(sale.sold_at or sale.received_at) if sale else None
    if (sale is None or str(sale.conversation_id) != conv_id or sale.source != "marketplace"
            or sale.order_status not in PAID_STATUSES or sale.marketplace in names
            or sold_at is None or sold_at < clock.utc_now() - WINDOW
            or stock_after_sale(db, conv_id, sale.marketplace, sale.listing_id)["status"] != "sold_out"):
        raise DelistError(409, "The sale changed: it is no longer paid or the item has stock.", reason="sale_changed")
    return sold_at


def _start_followup_delete(db: Session, conv_id: str, name: str, base: dict, job_id: str,
                           sale_id: str) -> dict | None:
    # Serialize the start with order recovery across processes; the row lock also fences
    # concurrent writes to this sale from other processes until the start commits.
    # No database connection or lock is held while the marketplace responds.
    with start_gate(db):
        _require_followup_sale(db, conv_id, sale_id, [name], lock=True)
        return _start_delete(db, conv_id, name, base, job_id)


def _start_delete(db: Session, conv_id: str, name: str, base: dict, job_id: str,
                  relist_rule_id: str | None = None, expected_revision_id: str | None = None,
                  expected_photo_versions: tuple[tuple[str, str, str], ...] | None = None,
                  candidate_id: str | None = None) -> dict | None:
    if relist_rule_id is not None:
        with start_gate(db):
            _require_relist_rule(db, relist_rule_id, name)
            if candidate_id:
                from anteroom.services.native_marketplaces import ListRequest, NativeMarketplaceError, replacement_preflight

                try:
                    replacement_preflight(db, conv_id, name, ListRequest(revision_id=expected_revision_id or ""),
                                          candidate_id, relist_rule_id, publishing=False)
                except NativeMarketplaceError as exc:
                    raise DelistError(409, str(exc), reason="listing_changed") from exc
            if expected_revision_id is not None:
                listing = ListingRepo(db).get_current(conv_id)
                if not listing or listing.current_revision_id != expected_revision_id:
                    raise DelistError(409, "The listing changed while preparing the replacement. Nothing was delisted.",
                                      reason="listing_changed")
            if expected_photo_versions is not None and name == "ebay":
                from anteroom.services.native_marketplaces import current_ebay_photo_versions

                if current_ebay_photo_versions(db, conv_id, expected_revision_id) != expected_photo_versions:
                    raise DelistError(
                        409,
                        "The listing's photos changed while preparing the replacement. Nothing was delisted.",
                        reason="listing_changed",
                    )
            if name == "mercari":
                from anteroom.services.draft_scheduling import is_sold_or_has_sale
                from anteroom.services.native_marketplaces import mercari_replacement_is_current

                conv = _locked_conversation(db, conv_id)
                live = listings(db, conv_id, conv=conv)
                target = live.get(name) or {}
                # A sale arriving during draft preparation makes the item
                # ineligible under the same policy as the relist scheduler.
                sale = db.query(MarketplaceSale.id).filter(
                    MarketplaceSale.conversation_id == conv_id,
                    MarketplaceSale.order_status.in_((*PAID_STATUSES, "cancellation_pending")),
                ).first()
                if (target.get("listing_id") != base["listing_id"] or target.get("state") not in {"live", "failed"}
                        or sale is not None or any(row.get("sold_here") for row in live.values())
                        or is_sold_or_has_sale(db, conv)
                        or not mercari_replacement_is_current(db, conv_id, job_id)):
                    raise DelistError(409, "The Mercari listing changed while preparing its replacement.",
                                      reason="listing_changed")
            return _record_delete_start(db, conv_id, name, base, job_id)
    return _record_delete_start(db, conv_id, name, base, job_id)


def _record_delete_start(db: Session, conv_id: str, name: str, base: dict, job_id: str) -> dict | None:
    """Record the delete as started. Returns the eBay listing record the eBay delete reads."""
    _record_delete(db, conv_id, name, {**base, "state": "deleting"}, commit=False)
    ebay_record = MarketplaceListingRepo(db).get(conv_id, "ebay") if name == "ebay" else None
    # add_event commits both the progress event and the deleting record.
    JobRepo(db).add_event(job_id, "native_progress", "native_delist", {"marketplace": name, "step": "delist", "label": "Delisting"})
    return ebay_record


def _record_delete(db: Session, conv_id: str, name: str, value: dict, *, commit: bool = True) -> None:
    """Write a delete record, in one notes write with retiring a superseded seller link.

    Delist targets the seller's "listed" link unless a newer receipt superseded
    it, so a delete of a different listing than the marked one means the mark
    names an older, already removed listing. The record of that removal is
    replaced here, so the mark goes with it: kept, it would read as live again
    while this delete runs, after it fails, or once its receipt is cleared.
    """
    conv = _locked_conversation(db, conv_id)
    notes = parse_notes(conv.notes)
    delists = {key: entry for key, entry in _notes_dict(notes, "marketplaceDelists").items() if key != name}
    updates: dict = {"marketplaceDelists": {**delists, name: value}}
    marks = _notes_dict(notes, "marketplaceMarks")
    mark = marks.get(name)
    if isinstance(mark, dict) and mark.get("state") == "listed" and listing_id(name, mark.get("url")) != value.get("listing_id"):
        updates["marketplaceMarks"] = {key: entry for key, entry in marks.items() if key != name}
    conv.notes = merge_notes(conv.notes, updates)
    row = MarketplaceListingRepo(db).row(conv_id, name)
    pending = value.get("check_job") and value.get("state") in {"deleting", "failed"}
    if pending and row is None:
        row = MarketplaceListing(conversation_id=conv_id, marketplace=name)
        db.add(row)
    if row is not None:
        row.removal_check_at = clock.naive_utc_now() + timedelta(seconds=15) if pending else None
    if commit:
        db.commit()


def _deleted(db: Session, conv_id: str, name: str, base: dict) -> None:
    if base.get("check_job") and not _owns_removal(db, conv_id, name, base["check_job"], base["listing_id"]):
        return
    from anteroom.services import item_events

    row = MarketplaceListingRepo(db).row(conv_id, name)
    previous_state = as_dict(row).get("state") if row is not None else "live"
    _record_delete(db, conv_id, name, {**base, "state": "deleted", "error": None, "at": _now()}, commit=False)
    item_events.record_event(
        db,
        conv_id,
        "marketplace_delisted",
        connection_id=row.connection_id if row is not None else None,
        marketplace=name,
        payload={
            "end_reason": "delisted",
            "listing_id": base.get("listing_id") or (row.listing_id if row is not None else None),
            "previous_state": previous_state,
        },
    )
    _forget_deleted_listing(db, conv_id, name, base.get("listing_id"))
    db.commit()


def _deleted_with_replacement(db: Session, conv_id: str, receipt: dict, replacement: dict) -> None:
    """The delete receipt and the exact draft ready for List become visible in one commit."""
    if receipt.get("check_job") and not _owns_removal(db, conv_id, "mercari", receipt["check_job"], receipt["listing_id"]):
        return
    from anteroom.services import item_events

    row = MarketplaceListingRepo(db).row(conv_id, "mercari")
    previous_state = as_dict(row).get("state") if row is not None else "live"
    _record_delete(db, conv_id, "mercari", {**receipt, "state": "deleted", "error": None, "at": _now()}, commit=False)
    item_events.record_event(
        db,
        conv_id,
        "marketplace_delisted",
        connection_id=row.connection_id if row is not None else None,
        marketplace="mercari",
        payload={
            "end_reason": "delisted",
            "listing_id": receipt.get("listing_id") or (row.listing_id if row is not None else None),
            "previous_state": previous_state,
        },
    )
    MarketplaceListingRepo(db).save(conv_id, "mercari", {
        **replacement, "operation_id": replacement["job_id"], "executor": "chrome",
        "listing_id": None, "listing_url": None, "listed_at": None, "listed_price": None,
        "listed_quantity": None,
        "error": None, "error_code": None, "error_fields": None, "marketplace_message": None,
        "retry_after": None, "inventory_observation": None,
    })
