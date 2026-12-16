"""Follow a sale until the item is off every other marketplace.

An item still listed elsewhere after it sold can sell twice. The delist that
follows a sale can fail: an expired sign-in, Chrome away, a marketplace that
refuses or does not answer. This module finds each recently sold-out item that
Anteroom still has listed on another marketplace (``still_listed``), so the
app can alert the seller until it is resolved. When the seller turned on
**Delist the other marketplaces**, ``run`` also delists those listings again,
on a widening schedule, until each marketplace confirms it.

It acts only on a sale a marketplace reported, for an order still paid, and
never on the marketplace that sold, an item with stock left, or a sale older
than ``WINDOW``. Each sale's targets are pinned by listing ID the first time it
is seen (``pin_sale``), leaving out any listing Anteroom knows went up after the
sale; a relist or any other changed listing is never delisted here, only shown.
It only delists: an already absent listing is recorded as absent, never as a
sale, and no sale is created or changed here.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
import logging
import threading
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from anteroom.models.conversation import Conversation
from anteroom.models.marketplace_sale import PAID_STATUSES, MarketplaceSale
from anteroom.models.seller_change import SellerChange
from anteroom.services import clock

log = logging.getLogger("anteroom.sale_delist_followup")

# Sales this recent are followed. Older history is the seller's to review.
WINDOW = timedelta(days=14)
# The first retry after a failed delist, doubling up to the cap.
FIRST_RETRY = timedelta(minutes=5)
MAX_RETRY = timedelta(hours=1)
# A delete left "deleting" this long stopped before it answered.
STALE_DELETING = timedelta(minutes=10)
# The follow-up looks at a seller's sales at most this often.
SWEEP_GAP_S = 60
# Alert the operator on the first failed try, then every this many tries.
ALERT_EVERY = 6

# Topics whose writes can change still-listed sales, pins, or autodelist state.
_SWEEP_TOPICS = ("listings", "sales", "settings")
_SWEEP_CACHE_SIZE = 512


@dataclass(frozen=True)
class _SweepState:
    version: tuple[tuple[str, datetime], ...]
    act: bool
    next_due_at: datetime | None


_next: dict[str, float] = {}
_running: set[str] = set()
_rerun_on_reconnect: set[str] = set()
_tasks: set[asyncio.Task] = set()
_sweep_cache: OrderedDict[tuple[str, str], _SweepState] = OrderedDict()
_sweep_lock = threading.Lock()
_PENDING_REMOVAL_VERIFICATIONS = frozenset({"checking", "waiting_for_chrome", "reconnect"})


def _earlier(current: datetime | None, candidate: datetime) -> datetime:
    return candidate if current is None or candidate < current else current


def _sweep_cache_key(db: Session) -> tuple[str, str] | None:
    from anteroom.services.hosted_database import SellerDatabaseSession

    bind = db.get_bind()
    if bind.dialect.name != "postgresql" or not isinstance(db, SellerDatabaseSession):
        return None
    if db.new or db.dirty or db.deleted or db.info.get("changed_topics"):
        return None
    return (bind.engine.url.database or "", db.user_id)


def _sweep_version(db: Session) -> tuple[tuple[str, datetime], ...]:
    rows = db.execute(
        select(SellerChange.topic, SellerChange.changed_at)
        .where(SellerChange.topic.in_(_SWEEP_TOPICS))
        .order_by(SellerChange.topic)
    )
    return tuple((str(topic), changed_at) for topic, changed_at in rows)


def _remember_sweep(cache_key: tuple[str, str], state: _SweepState) -> None:
    with _sweep_lock:
        _sweep_cache[cache_key] = state
        _sweep_cache.move_to_end(cache_key)
        while len(_sweep_cache) > _SWEEP_CACHE_SIZE:
            _sweep_cache.popitem(last=False)


def _invalidate_sweep_cache(seller_id: str) -> None:
    with _sweep_lock:
        for cache_key in [key for key in _sweep_cache if key[1] == seller_id]:
            _sweep_cache.pop(cache_key, None)


def _now() -> datetime:
    return clock.utc_now()


def _time(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _iso(value: datetime | None) -> str | None:
    stamp = _time(value)
    return stamp.isoformat() if stamp else None


def retry_after(attempts: int) -> timedelta:
    # Bound the doubling first: a timedelta overflows long before the attempts stop.
    return min(FIRST_RETRY * 2 ** min(max(attempts - 1, 0), 10), MAX_RETRY)


def _went_up_after(name: str, item_id: str, native: dict, marks: dict, sold_at: datetime | None) -> bool:
    """Whether Anteroom has evidence this listing was put up after the sale: a relist, not a copy the sale left."""
    from anteroom.services.marketplace_identity import listing_id

    if sold_at is None:
        return True
    binding = native.get(name)
    if isinstance(binding, dict) and item_id in {binding.get("listing_id"), listing_id(name, binding.get("listing_url"))}:
        listed = _time(binding.get("listed_at"))
        if listed and listed > sold_at:
            return True
    mark = marks.get(name)
    if isinstance(mark, dict) and mark.get("state") == "listed" and listing_id(name, mark.get("url")) == item_id:
        marked = _time(mark.get("at"))
        if marked and marked > sold_at:
            return True
    return False


def still_listed(db: Session, *, detected_only: bool = False) -> list[dict]:
    """Sold-out items sold recently that Anteroom still has listed elsewhere, newest sale first.

    ``followed`` says whether the follow-up may delist that listing: it is the one
    the sale left up, by listing ID, never one put up after the sale.
    """
    from anteroom.repositories.item_summaries import item_summaries
    from anteroom.repositories.note_fields import DELIST_NOTE_KEYS
    from anteroom.services.marketplace_delist import MARKETPLACES, listings_for, native_for, sale_pins
    from anteroom.services.sale_inventory import stocks_after_sales
    from anteroom.services.vendoo_import import parse_notes

    since = (_now() - WINDOW).replace(tzinfo=None)
    sales_query = db.query(MarketplaceSale).filter(
        MarketplaceSale.order_status.in_(PAID_STATUSES),
        MarketplaceSale.conversation_id.isnot(None),
        func.coalesce(MarketplaceSale.sold_at, MarketplaceSale.received_at) >= since,
    )
    if detected_only:
        sales_query = sales_query.filter(
            MarketplaceSale.source == "marketplace",
            MarketplaceSale.marketplace.in_(MARKETPLACES),
        )
    else:
        sales_query = sales_query.filter(
            MarketplaceSale.source.in_(("marketplace", "seller", "vendoo")),
        )
    sales = sales_query.order_by(MarketplaceSale.received_at.desc()).all()
    if not detected_only:
        # A sale the seller recorded (in person included) or imported from Vendoo is shown; only a reported one is delisted automatically.
        sales = [sale for sale in sales
                 if sale.source in {"seller", "vendoo"} or sale.source == "marketplace" and sale.marketplace in MARKETPLACES]
    if not sales:
        return []
    # Today shows these alerts: read every sale's stock and item together, not
    # one sale at a time on the seller's connection.
    stocks = stocks_after_sales(db, [(str(sale.conversation_id), sale.marketplace, sale.listing_id) for sale in sales])
    sold_out = {str(sale.conversation_id) for sale in sales
                if stocks[(str(sale.conversation_id), sale.marketplace, sale.listing_id)]["status"] == "sold_out"}
    convs = (
        {conv.id: conv for conv in item_summaries(db, Conversation.id.in_(sold_out), keys=DELIST_NOTE_KEYS)}
        if sold_out else {}
    )
    native_by_conv = native_for(db, convs) if convs else {}
    known_by_conv = listings_for(db, list(convs.values()), native=native_by_conv, preloaded_stocks=stocks) if convs else {}
    found: dict[str, dict] = {}
    for sale in sales:
        conv_id = str(sale.conversation_id)
        detected = sale.source == "marketplace"
        if conv_id in found:
            continue
        if stocks[(conv_id, sale.marketplace, sale.listing_id)]["status"] != "sold_out":
            continue
        conv = convs.get(conv_id)
        if conv is None:
            continue
        notes = parse_notes(conv.notes)
        native = native_by_conv.get(conv_id, {})
        known = known_by_conv[conv_id]
        pinned = sale_pins(notes).get(sale.id)
        marks = notes.get("marketplaceMarks")
        marks = marks if isinstance(marks, dict) else {}
        sold_at = _time(sale.sold_at or sale.received_at)
        left = []
        for name in MARKETPLACES:
            entry = known.get(name)
            if (name == sale.marketplace or not entry or not entry.get("listing_id") or entry.get("sold_here")
                    or entry.get("state") == "deleted"):
                continue
            item_id = str(entry["listing_id"])
            followed = ((pinned is None or pinned.get(name) == item_id)
                        and not _went_up_after(name, item_id, native, marks, sold_at))
            left.append({"marketplace": name, "listingId": item_id, "state": entry.get("state"),
                         "error": entry.get("error"), "errorCode": entry.get("error_code"),
                         "verification": entry.get("verification"),
                         "at": entry.get("at"), "attempts": entry.get("attempts") or 0,
                         "url": entry.get("url"), "followed": followed})
        if left:
            found[conv_id] = {"conversationId": conv_id, "title": conv.title, "saleId": sale.id,
                              "soldOn": sale.marketplace, "soldAt": _iso(sale.sold_at or sale.received_at),
                              "detected": detected, "pinned": pinned is not None,
                              "stillListed": left}
    return list(found.values())


def pin_first_delist(db: Session, conv_id: str, sale_ids: list[str]) -> tuple[list[str], dict[str, str]]:
    """Pin what each sale left up elsewhere, as the follow-up would, for the delist right after the sale.

    Returns the other marketplaces where the item is live, and the pinned listings
    of the first sale among them: the first delist deletes only those, as its retries do.
    """
    from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
    from anteroom.services.marketplace_delist import MARKETPLACES, _notes_dict, listings, pin_sale
    from anteroom.services.vendoo_import import parse_notes

    known = listings(db, conv_id)
    conv = db.get(Conversation, conv_id)
    marks = _notes_dict(parse_notes(conv.notes if conv else None), "marketplaceMarks")
    native = MarketplaceListingRepo(db).for_conversation(conv_id)
    live = [name for name in MARKETPLACES
            if (entry := known.get(name)) and entry.get("state") == "live" and entry.get("listing_id")
            and not entry.get("sold_here")]
    targets: dict[str, str] = {}
    for index, sale_id in enumerate(sale_ids):
        sale = db.get(MarketplaceSale, sale_id)
        if sale is None:
            continue
        sold_at = _time(sale.sold_at or sale.received_at)
        left = {name: str(entry["listing_id"]) for name in MARKETPLACES
                if (entry := known.get(name)) and name != sale.marketplace and entry.get("listing_id")
                and not entry.get("sold_here") and entry.get("state") != "deleted"
                and not _went_up_after(name, str(entry["listing_id"]), native, marks, sold_at)}
        pinned = pin_sale(db, conv_id, sale_id, left)
        if index == 0:
            targets = {name: item for name, item in pinned.items()
                       if name in live and str(known[name]["listing_id"]) == item}
    return live, targets


def _sweep(db: Session, *, act: bool, chrome_reconnected: bool = False) -> list[tuple[str, str, dict[str, str]]]:
    """Pin what each new sale left up, then list the pinned listings due another delist.

    Pins are recorded whether or not the seller turned the follow-up on, so turning
    it on later never reaches a listing put up after the sale.
    """
    from anteroom.repositories.queries import JobRepo
    from anteroom.services.marketplace_delist import pin_sale

    cache_key = _sweep_cache_key(db)
    version = _sweep_version(db) if cache_key is not None else None
    if not chrome_reconnected and cache_key is not None and version is not None:
        with _sweep_lock:
            cached = _sweep_cache.get(cache_key)
        if cached is not None and cached.version == version and cached.act == act:
            if cached.next_due_at is None or _now() < cached.next_due_at:
                return []

    items = still_listed(db, detected_only=True)
    for item in items:
        if not item["pinned"]:
            targets = {entry["marketplace"]: entry["listingId"] for entry in item["stillListed"] if entry["followed"]}
            pinned = pin_sale(db, item["conversationId"], item["saleId"], targets)
            for entry in item["stillListed"]:
                entry["followed"] = entry["followed"] and pinned.get(entry["marketplace"]) == entry["listingId"]
    if not act:
        if cache_key is not None and version is not None:
            _remember_sweep(cache_key, _SweepState(version=version, act=False, next_due_at=None))
        return []
    busy = (
        {job.conversation_id for job in JobRepo(db).get_running()
         if str(job.current_step or "") == "native_delist"}
        if items else set()
    )
    now = _now()
    due = []
    next_due_at: datetime | None = None
    for item in items:
        if item["conversationId"] in busy:
            if any(entry["followed"] for entry in item["stillListed"]):
                next_due_at = _earlier(next_due_at, now)
            continue
        targets = {}
        for entry in item["stillListed"]:
            if not entry["followed"]:
                continue
            state = entry["state"]
            at = _time(entry["at"])
            if state == "live":
                targets[entry["marketplace"]] = entry["listingId"]
                next_due_at = _earlier(next_due_at, now)
            elif state == "failed":
                if entry.get("verification") in _PENDING_REMOVAL_VERIFICATIONS:
                    # Wait for read-only removal verification to settle whether the listing is already gone.
                    next_due_at = _earlier(next_due_at, now)
                    continue
                if chrome_reconnected and entry.get("errorCode") == "chrome_unavailable":
                    targets[entry["marketplace"]] = entry["listingId"]
                    next_due_at = _earlier(next_due_at, now)
                    continue
                ready_at = None if at is None else at + retry_after(entry["attempts"])
                if ready_at is None or ready_at <= now:
                    targets[entry["marketplace"]] = entry["listingId"]
                    next_due_at = _earlier(next_due_at, now)
                else:
                    next_due_at = _earlier(next_due_at, ready_at)
            elif state == "deleting":
                ready_at = None if at is None else at + STALE_DELETING
                if ready_at is None or ready_at <= now:
                    targets[entry["marketplace"]] = entry["listingId"]
                    next_due_at = _earlier(next_due_at, now)
                else:
                    next_due_at = _earlier(next_due_at, ready_at)
        if targets:
            due.append((item["conversationId"], item["saleId"], targets))
    if cache_key is not None and version is not None:
        _remember_sweep(cache_key, _SweepState(version=version, act=True, next_due_at=next_due_at))
    return due


def _seller_key() -> str:
    from anteroom.services.service_context import current

    context = current()
    return context.seller_id if context else ""


def _enabled() -> bool:
    from anteroom.services.mac_workspace import account_shown
    from anteroom.services.user_settings import autodelist_enabled

    # While the Mac's window shows the account, that account follows its own sales.
    return autodelist_enabled(fresh=True) and not account_shown()


async def run(*, session_factory=None, chrome_reconnected: bool = False) -> None:
    """Delist again what a sale left listed elsewhere, when the seller turned that on.

    At most once a minute per seller, one item after another. The seller's setting
    is read again before each item, and each delist names the exact listing the
    sale left up. Failed delists retry when due and the marketplace can be
    reached. A signed-out marketplace stays in Needs Attention. When
    ``chrome_reconnected=True``, clears the per-seller throttle and retries
    ``chrome_unavailable`` failures right away.
    """
    key = _seller_key()
    if chrome_reconnected:
        _next.pop(key, None)
        _invalidate_sweep_cache(key)
        if key in _running:
            _rerun_on_reconnect.add(key)
            return
    now = clock.monotonic()
    if key in _running or now < _next.get(key, 0):
        return
    _running.add(key)
    _next[key] = now + SWEEP_GAP_S
    rerun_after = False
    try:
        enabled = await asyncio.to_thread(_enabled)
        if session_factory is None:
            from anteroom.services.service_context import current

            context = current()
            if context is not None:
                session_factory = context.session_factory
            else:
                from anteroom.database import SessionLocal

                session_factory = SessionLocal

        def sweep():
            with session_factory() as db:
                return _sweep(db, act=enabled, chrome_reconnected=chrome_reconnected)

        due = await asyncio.to_thread(sweep)
        markets = {name for _, _, targets in due for name in targets}
        server_side, chrome_only = await asyncio.to_thread(
            _follow_transports, markets, session_factory, chrome_reconnected=chrome_reconnected,
        ) if markets else (set(), set())
        reachable = server_side | chrome_only
        for conv_id, sale_id, targets in due:
            targets = {name: item for name, item in targets.items() if name in reachable}
            if not targets:
                continue
            if not await asyncio.to_thread(_enabled):
                return
            await _follow(conv_id, sale_id, targets)

        from anteroom.services import sale_quantity_sync

        await sale_quantity_sync.retry_due_sync_events(
            session_factory=session_factory,
            chrome_reconnected=chrome_reconnected,
        )
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - the next sweep tries again
        log.exception("Could not follow up on sold items still listed elsewhere")
    finally:
        _running.discard(key)
        if key in _rerun_on_reconnect:
            _rerun_on_reconnect.discard(key)
            rerun_after = True
    if rerun_after:
        await run(session_factory=session_factory, chrome_reconnected=True)


def _follow_transports(
    markets: set[str], session_factory, *, chrome_reconnected: bool = False,
) -> tuple[set[str], set[str]]:
    """Read connection state once per sweep, with no marketplace or Chrome request."""
    from anteroom.services import cloud_sessions, keychain
    from anteroom.services.extension_connection import current_extension
    from anteroom.services.marketplace_delist import BROWSER_MARKETPLACES

    api_markets = markets - BROWSER_MARKETPLACES
    accounts = keychain.get_marketplace_accounts() if api_markets else {}
    server_side: set[str] = set()
    if api_markets:
        server_side.update(
            name for name in api_markets
            if (account := accounts.get(name)) and account.get("accessToken") and not account.get("authError")
        )
    browser_markets = markets & BROWSER_MARKETPLACES
    if browser_markets:
        with session_factory() as db:
            server_side.update(name for name in browser_markets if cloud_sessions.has_active_session(name, db))
    chrome_only = browser_markets - server_side
    if chrome_only and not chrome_reconnected and not current_extension().connected:
        chrome_only.clear()
    return server_side, chrome_only


async def _follow(conv_id: str, sale_id: str, targets: dict[str, str]) -> None:
    """Delist server-side marketplaces (eBay, Etsy, and cloud-connected) apart from Chrome-only ones."""
    from anteroom.services import cloud_sessions
    from anteroom.services.marketplace_delist import BROWSER_MARKETPLACES

    try:
        def _cloud_ready() -> set[str]:
            return {
                name for name in targets
                if name in BROWSER_MARKETPLACES and cloud_sessions.has_active_session(name)
            }

        cloud_ready = await asyncio.to_thread(_cloud_ready)
        server_side = {
            name: item for name, item in targets.items()
            if name not in BROWSER_MARKETPLACES or name in cloud_ready
        }
        chrome_only = {
            name: item for name, item in targets.items()
            if name in BROWSER_MARKETPLACES and name not in cloud_ready
        }
        for group in (server_side, chrome_only):
            if group:
                await _follow_group(conv_id, sale_id, group)
    finally:
        _invalidate_sweep_cache(_seller_key())


async def _follow_group(conv_id: str, sale_id: str, targets: dict[str, str]) -> None:
    from anteroom.database import in_worker_session
    from anteroom.services import sale_quantity_sync
    from anteroom.services.marketplace_delist import DelistError, delist

    names = list(targets)
    try:
        result = await delist(conv_id, names, confirm=True, expected=targets, sale_id=sale_id)
    except DelistError as exc:
        # Chrome away, another job running, listing mode, the listing or the sale changed: nothing was tried.
        log.info("Delist after a sale waits for item %s on %s: %s", conv_id, ", ".join(names), exc)
        return
    except Exception as exc:  # noqa: BLE001 - HTTPException from listing mode and the like
        log.info("Delist after a sale could not start for item %s: %s", conv_id, exc)
        return
    try:
        await in_worker_session(
            sale_quantity_sync.record_delist_outcomes,
            [sale_id],
            conv_id,
            dict(targets),
            result,
        )
    except Exception:  # noqa: BLE001 - tracker recording must not break follow-up loop
        log.debug("Could not record follow-up delist outcomes for %s", sale_id, exc_info=True)
    for name in names:
        entry = result.get(name) or {}
        if entry.get("state") != "failed":
            continue
        attempts = entry.get("attempts") or 1
        if attempts == 1 or attempts % ALERT_EVERY == 0:
            # On the hosted app an error emails the operator.
            log.error("A sold item is still listed on %s after %d delist tries: %s", name, attempts,
                      entry.get("error") or "the marketplace did not confirm")


def start() -> None:
    """Run the follow-up for the current seller beside the caller, without waiting for it.

    The task copies the caller's seller context, so a hosted sweep stays in that seller's rows.
    """
    if _seller_key() in _running or clock.monotonic() < _next.get(_seller_key(), 0):
        return
    task = asyncio.get_running_loop().create_task(run())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
