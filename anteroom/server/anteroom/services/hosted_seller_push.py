"""Deliver opted-in hosted seller push notifications from high-signal events."""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

from sqlalchemy import Engine, func, select, text, update
from sqlalchemy.orm import Session

from anteroom.models.buyer_inbox import BuyerInboxMessage, BuyerInboxThread
from anteroom.models.conversation import Conversation, utcnow
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.listing_promotion import MarketplaceOfferFloor
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.marketplace_sale import PAID_STATUSES, MarketplaceSale, SaleSyncEvent
from anteroom.models.push_notification import SellerPushDelivery, SellerPushPreference
from anteroom.services import home_dashboard, marketplace_delist
from anteroom.services.apns_sender import APNsSender, PushMessage, PushSendResult
from anteroom.services.hosted_context import for_seller
from anteroom.services.push_preferences import (
    SellerPushPreferences,
    account_can_receive_push,
)
from anteroom.services.seller_push_deliveries import (
    PushDispatchOutcome,
    dispatch_to_devices,
    reserve_delivery,
    settle_delivery,
)
from anteroom.services.seller_push_devices import device_tokens, remove_invalid_tokens
from anteroom.services.service_context import use

log = logging.getLogger(__name__)
POLL_SECONDS = 60
CHECK_INTERVAL = timedelta(minutes=3)
SETTLE_INTERVAL = timedelta(minutes=5)
SALE_WINDOW = timedelta(days=2)
MARKET_NAMES = {"ebay": "eBay", "etsy": "Etsy", "poshmark": "Poshmark", "mercari": "Mercari", "depop": "Depop"}
ATTENTION_COPY = {
    "still_listed": ("Sold item still listed", "Review this listing to prevent a second sale."),
    "expired_session": ("Marketplace needs to reconnect", "Sign in again in Settings → Connections."),
    "relist_gap": ("Auto-Relist needs attention", "Review the replacement listing in Anteroom."),
    "failed_job": ("Listing job failed", "Review this item in Anteroom."),
    "pending_approval": ("Approval waiting", "Review the waiting marketplace change in Automations."),
    "return_review": ("Return needs restock", "Record the return and choose whether to relist."),
}
PRICE_FLOOR_COPY = ("Listing at offer floor", "An active listing is priced at or below your saved offer floor.")
BUYER_COPY = {
    "buyer_offer": ("New buyer offer", "Open Anteroom to review the offer."),
    "buyer_message": ("New buyer message", "Open Anteroom to read and reply."),
}
ATTENTION_KINDS = frozenset(ATTENTION_COPY)
CLEARABLE_KINDS = frozenset((*ATTENTION_COPY, "price_floor_hit"))
SAFE_VIEWS = frozenset(("listings", "automations", "settings", "today", "inbox"))


@dataclass(frozen=True)
class PushAlert:
    kind: str
    key: str
    title: str
    body: str
    target: tuple[tuple[str, str], ...] = ()

    def message(self) -> PushMessage:
        return PushMessage(self.title, self.body, self.kind, dict(self.target))


@dataclass(frozen=True)
class SellerPushCheck:
    preferences: SellerPushPreferences
    updated_at: datetime
    alerts: tuple[PushAlert, ...]


def _clock(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment


def _due_owners(engine: Engine, now: datetime) -> list[str]:
    with engine.connect() as connection:
        return list(connection.scalars(
            text("SELECT * FROM anteroom_private.due_seller_push_owners(:now)"), {"now": _clock(now)},
        ))


def _target(
    *,
    view: str = "today",
    conversation_id: str | None = None,
    settings_section: str | None = None,
    approval_id: str | None = None,
    thread_id: str | None = None,
) -> tuple[tuple[str, str], ...]:
    pairs: list[tuple[str, str]] = [("view", view if view in SAFE_VIEWS else "today")]
    for key, value in (
        ("conversation_id", conversation_id),
        ("settings_section", settings_section),
        ("approval_id", approval_id),
        ("thread_id", thread_id),
    ):
        if value:
            pairs.append((key, str(value)))
    return tuple(pairs)


def _sale_sync_status(events: list[SaleSyncEvent]) -> str | None:
    success = {"delist": "delisted", "adjust_quantity": "quantity updated", "mercari_relist": "relisted"}
    outcomes = {"failed": "needs review", "skipped": "skipped", "pending": "pending", "retrying": "retrying"}
    return " · ".join(
        f"{MARKET_NAMES.get(event.target_marketplace, 'Marketplace')} "
        + (success.get(event.action, "updated") if event.status == "succeeded"
           else outcomes.get(event.status, "pending"))
        for event in events
    ) or None


def _sale_alerts(
    db: Session, owner: str, now: datetime, sale_started: datetime,
) -> list[PushAlert]:
    minimum = max(_clock(sale_started), now - SALE_WINDOW)
    delivery_exists = select(SellerPushDelivery.id).where(
        SellerPushDelivery.user_id == owner,
        SellerPushDelivery.kind == "item_sold",
        SellerPushDelivery.dedup_key == MarketplaceSale.id,
    ).exists()
    sales = list(db.scalars(select(MarketplaceSale).where(
        MarketplaceSale.user_id == owner,
        MarketplaceSale.source == "marketplace",
        MarketplaceSale.marketplace.in_(MARKET_NAMES),
        MarketplaceSale.order_status.in_(PAID_STATUSES),
        MarketplaceSale.received_at >= minimum,
        func.coalesce(MarketplaceSale.sold_at, MarketplaceSale.received_at) >= minimum,
        ~delivery_exists,
    ).order_by(MarketplaceSale.received_at, MarketplaceSale.id).limit(100)))
    if not sales:
        return []
    events: dict[str, list[SaleSyncEvent]] = defaultdict(list)
    for event in db.scalars(select(SaleSyncEvent).where(
        SaleSyncEvent.user_id == owner,
        SaleSyncEvent.sale_id.in_([sale.id for sale in sales]),
    ).order_by(SaleSyncEvent.target_marketplace, SaleSyncEvent.action)):
        events[event.sale_id].append(event)
    sales = [
        sale for sale in sales
        if _clock(sale.received_at) <= now - SETTLE_INTERVAL
        or (events[sale.id] and all(event.status in ("succeeded", "skipped", "failed") for event in events[sale.id]))
    ]
    item_ids = {sale.conversation_id for sale in sales if sale.conversation_id}
    items = {
        item.id: item for item in db.scalars(select(Conversation).where(
            Conversation.user_id == owner, Conversation.id.in_(item_ids),
        ))
    } if item_ids else {}
    alerts = []
    for sale in sales:
        item = items.get(sale.conversation_id or "")
        market = MARKET_NAMES[sale.marketplace]
        status = _sale_sync_status(events[sale.id])
        item_title = (item.title if item else None) or "Your item"
        body = f"{item_title} sold on {market}"
        if status:
            body += f" · {status}"
        alerts.append(PushAlert(
            "item_sold",
            sale.id,
            f"Sold on {market}",
            body,
            _target(view="listings", conversation_id=item.id if item else None),
        ))
    return alerts


def _open_attention_alerts(
    db: Session, owner: str, kinds: set[str], now: datetime,
) -> tuple[list[PushAlert], set[tuple[str, str]]]:
    if not kinds:
        return [], set()
    rows = home_dashboard.attention_inbox(db, now=now).get("needs_attention") or []
    active = {
        (str(row["kind"]), str(row["key"]))
        for row in rows
        if row["kind"] in kinds
    }
    delivered = list(db.scalars(select(SellerPushDelivery).where(
        SellerPushDelivery.user_id == owner,
        SellerPushDelivery.kind.in_(kinds),
        SellerPushDelivery.cleared_at.is_(None),
    )))
    known = {(row.kind, row.dedup_key) for row in delivered}
    alerts = []
    for row in rows:
        kind, key = str(row["kind"]), str(row["key"])
        if kind not in kinds or (kind, key) in known:
            continue
        title, intro = ATTENTION_COPY[kind]
        target = row.get("target") or {}
        approval_id = key.split(":", 1)[1] if kind == "pending_approval" and ":" in key else None
        name = str(row.get("title") or "").strip()
        body = intro if not name else f"{name} — {intro}"
        alerts.append(PushAlert(
            kind,
            key,
            title,
            body[:200],
            _target(
                view=str(target.get("view") or "today"),
                conversation_id=target.get("conversation_id"),
                settings_section=target.get("settings_section"),
                approval_id=approval_id,
            ),
        ))
    return alerts, active


def _cents(raw: object) -> int:
    if raw is None:
        return 0
    try:
        value = Decimal(str(raw).strip().replace("$", "").replace(",", ""))
    except InvalidOperation:
        return 0
    return int((value * 100).quantize(Decimal("1"))) if value.is_finite() else 0


def _price_floor_alerts(db: Session, owner: str) -> tuple[list[PushAlert], set[tuple[str, str]]]:
    floors = list(db.scalars(select(MarketplaceOfferFloor).where(
        MarketplaceOfferFloor.user_id == owner,
        MarketplaceOfferFloor.conversation_id.isnot(None),
    )))
    if not floors:
        return [], set()
    conv_ids = {str(floor.conversation_id) for floor in floors}
    conversations = {
        conv.id: conv for conv in db.scalars(select(Conversation).where(
            Conversation.user_id == owner, Conversation.id.in_(conv_ids),
        ))
    }
    if not conversations:
        return [], set()
    known = marketplace_delist.listings_for(db, list(conversations.values()))
    revisions = {
        str(conv_id): listing_json
        for conv_id, listing_json in db.execute(select(
            Listing.conversation_id, ListingRevision.listing_json,
        ).join(ListingRevision, (ListingRevision.id == Listing.current_revision_id)
                             & (ListingRevision.conversation_id == Listing.conversation_id)).join(
            Conversation, Conversation.id == Listing.conversation_id,
        ).where(
            Conversation.user_id == owner, Listing.conversation_id.in_(conv_ids),
        )).all()
        if isinstance(listing_json, dict)
    }
    live_rows = db.execute(select(
        MarketplaceListing.marketplace, MarketplaceListing.conversation_id,
        MarketplaceListing.listing_id, MarketplaceListing.listed_price, MarketplaceListing.state,
    ).where(
            MarketplaceListing.user_id == owner,
            MarketplaceListing.conversation_id.in_(conv_ids),
    )).all()
    live_prices: dict[tuple[str, str, str], float | None] = {}
    native_live: dict[tuple[str, str], tuple[str, float | None]] = {}
    for marketplace, conv_id, listing_id, listed_price, state in live_rows:
        if not listing_id or state not in ("published", "pending_review", "live"):
            continue
        key = (str(marketplace), str(conv_id), str(listing_id))
        live_prices[key] = listed_price
        native_live.setdefault((str(marketplace), str(conv_id)), (str(listing_id), listed_price))
    from anteroom.services.listing_promotions import live_entry
    from anteroom.services.seller_overrides import price_for

    hits: dict[str, int] = {}
    titles: dict[str, str] = {}
    for floor in floors:
        conv_id = str(floor.conversation_id)
        conv = conversations.get(conv_id)
        if conv is None or conv.status == "sold":
            continue
        entry = (known.get(conv_id) or {}).get(floor.marketplace)
        if entry is not None:
            listing_id, _reason = live_entry(entry, floor.marketplace)
        else:
            native = native_live.get((floor.marketplace, conv_id))
            listing_id = native[0] if native is not None else None
        if not listing_id or listing_id != str(floor.listing_id):
            continue
        listed_price = live_prices.get((floor.marketplace, conv_id, listing_id))
        price = listed_price if listed_price is not None else price_for(
            revisions.get(conv_id), floor.marketplace, rules=None,
        )
        price_cents = _cents(price)
        if price_cents <= 0:
            continue
        if floor.floor_cents >= price_cents:
            hits[conv_id] = max(hits.get(conv_id, floor.floor_cents), floor.floor_cents)
            titles[conv_id] = (conv.title or "Untitled listing").strip() or "Untitled listing"
    active = {("price_floor_hit", f"price-floor:{conv_id}") for conv_id in hits}
    if not active:
        return [], set()
    known = set(db.scalars(select(SellerPushDelivery.dedup_key).where(
        SellerPushDelivery.user_id == owner,
        SellerPushDelivery.kind == "price_floor_hit",
        SellerPushDelivery.cleared_at.is_(None),
    )))
    alerts = []
    for conv_id in sorted(hits):
        key = f"price-floor:{conv_id}"
        if key in known:
            continue
        title = titles.get(conv_id, "Untitled listing")
        alerts.append(PushAlert(
            "price_floor_hit",
            key,
            PRICE_FLOOR_COPY[0],
            f"{title} — {PRICE_FLOOR_COPY[1]}",
            _target(view="listings", conversation_id=conv_id),
        ))
    return alerts, active


def _buyer_alerts(
    db: Session, owner: str, kinds: set[str], started_at: datetime, now: datetime,
) -> list[PushAlert]:
    if not kinds:
        return []
    since = max(started_at, now - timedelta(days=2))
    delivered = select(SellerPushDelivery.id).where(
        SellerPushDelivery.user_id == owner,
        SellerPushDelivery.kind.in_(kinds),
        SellerPushDelivery.dedup_key == BuyerInboxMessage.id,
        SellerPushDelivery.cleared_at.is_(None),
    ).exists()
    rows = db.execute(select(BuyerInboxMessage, BuyerInboxThread).join(
        BuyerInboxThread,
        (BuyerInboxThread.id == BuyerInboxMessage.thread_id)
        & (BuyerInboxThread.user_id == BuyerInboxMessage.user_id),
    ).where(
        BuyerInboxMessage.user_id == owner,
        BuyerInboxMessage.direction == "buyer",
        BuyerInboxMessage.unread.is_(True),
        BuyerInboxMessage.created_at >= since,
        ~delivered,
    ).order_by(BuyerInboxMessage.created_at, BuyerInboxMessage.id).limit(50)).all()
    conversation_ids = {str(thread.conversation_id) for _message, thread in rows if thread.conversation_id}
    titles = {
        str(conv_id): (title or "Untitled listing").strip() or "Untitled listing"
        for conv_id, title in db.execute(select(Conversation.id, Conversation.title).where(
            Conversation.user_id == owner, Conversation.id.in_(conversation_ids),
        )).all()
    } if conversation_ids else {}
    alerts = []
    for message, thread in rows:
        kind = "buyer_offer" if message.kind == "offer" else "buyer_message"
        if kind not in kinds:
            continue
        title = titles.get(str(thread.conversation_id)) if thread.conversation_id else None
        title = title or (thread.listing_title or "your item").strip() or "your item"
        copy = BUYER_COPY[kind]
        alerts.append(PushAlert(
            kind,
            message.id,
            copy[0],
            f"{title} — {copy[1]}",
            _target(view="inbox", conversation_id=thread.conversation_id, thread_id=thread.id),
        ))
    return alerts


def _clear_resolved(
    db: Session, owner: str, active: set[tuple[str, str]], now: datetime,
) -> None:
    open_rows = list(db.scalars(select(SellerPushDelivery).where(
        SellerPushDelivery.user_id == owner,
        SellerPushDelivery.kind.in_(CLEARABLE_KINDS),
        SellerPushDelivery.cleared_at.is_(None),
    )))
    cleared = [row.id for row in open_rows if (row.kind, row.dedup_key) not in active]
    if cleared:
        db.execute(update(SellerPushDelivery).where(
            SellerPushDelivery.user_id == owner,
            SellerPushDelivery.id.in_(cleared),
        ).values(cleared_at=now))


def _collect(db: Session, owner: str, now: datetime) -> SellerPushCheck | None:
    if not account_can_receive_push(db, owner):
        return None
    row = db.scalar(select(SellerPushPreference).where(
        SellerPushPreference.user_id == owner,
        SellerPushPreference.enabled.is_(True),
        SellerPushPreference.next_check_at <= now,
    ).with_for_update(skip_locked=True))
    if row is None:
        return None
    values = SellerPushPreferences.model_validate(row, from_attributes=True)
    revision = row.updated_at
    active_modes = {kind for kind, enabled in values.kinds.items() if enabled}
    db.execute(update(SellerPushPreference).where(SellerPushPreference.user_id == owner).values(
        next_check_at=now + CHECK_INTERVAL if active_modes else None,
        updated_at=revision,
    ))
    db.commit()
    if not active_modes:
        return None

    attention_alerts, attention_active = _open_attention_alerts(
        db, owner, active_modes & ATTENTION_KINDS, now,
    )
    price_alerts, price_active = (
        _price_floor_alerts(db, owner) if "price_floor_hit" in active_modes else ([], set())
    )
    sales = _sale_alerts(db, owner, now, row.sales_started_at) if (
        "item_sold" in active_modes and row.sales_started_at is not None
    ) else []
    buyer_alerts = _buyer_alerts(
        db, owner, active_modes & {"buyer_offer", "buyer_message"}, revision, now,
    )
    _clear_resolved(db, owner, attention_active | price_active, now)
    db.commit()
    return SellerPushCheck(
        values,
        revision,
        tuple([*sales, *attention_alerts, *price_alerts, *buyer_alerts]),
    )


def _reserve(
    db: Session, owner: str, check: SellerPushCheck, alert: PushAlert, now: datetime,
) -> tuple[list[str], str] | None:
    if not account_can_receive_push(db, owner):
        return None
    row = db.scalar(select(SellerPushPreference).where(
        SellerPushPreference.user_id == owner,
        SellerPushPreference.enabled.is_(True),
        SellerPushPreference.updated_at == check.updated_at,
    ).with_for_update())
    if row is None:
        return None
    if alert.kind == "item_sold" and db.scalar(select(MarketplaceSale.order_status).where(
        MarketplaceSale.user_id == owner, MarketplaceSale.id == alert.key,
    )) not in PAID_STATUSES:
        return None
    tokens = device_tokens(db, owner)
    if not tokens:
        return None
    delivery_id = reserve_delivery(db, owner, alert.kind, alert.key, now)
    if delivery_id is None:
        return None
    return tokens, delivery_id


def _settle_dispatch(
    db: Session, owner: str, delivery_id: str, outcome: PushDispatchOutcome,
) -> None:
    settle_delivery(db, owner, delivery_id, PushSendResult(outcome.accepted, outcome.error_class))
    if outcome.invalid_tokens:
        remove_invalid_tokens(db, owner, outcome.invalid_tokens)


async def check_owner(owner: str, sender: APNsSender, now: datetime) -> None:
    context = for_seller(owner)

    def in_session(fn, *args):
        with use(context), context.session_factory() as db:
            return fn(db, *args)

    check = await asyncio.to_thread(in_session, _collect, owner, now)
    if check is None:
        return
    for alert in check.alerts:
        reserved = await asyncio.to_thread(in_session, _reserve, owner, check, alert, now)
        if reserved is None:
            continue
        tokens, delivery_id = reserved
        outcome = PushDispatchOutcome(False, "unconfirmed")
        try:
            outcome = await dispatch_to_devices(sender, tokens, alert.message(), delivery_id)
        finally:
            await asyncio.to_thread(in_session, _settle_dispatch, owner, delivery_id, outcome)
        if not outcome.accepted:
            log.warning("Seller push delivery was not accepted (%s)", outcome.error_class)


def available_sender() -> APNsSender | None:
    from anteroom.services.apns_sender import configured_sender

    return configured_sender()


async def serve(engine: Engine, sender: APNsSender) -> None:
    slots = asyncio.Semaphore(4)

    async def bounded(owner: str, now: datetime) -> None:
        async with slots:
            try:
                await check_owner(owner, sender, now)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Seller push check failed (%s)", type(exc).__name__)

    while True:
        now = _clock(utcnow())
        try:
            owners = await asyncio.to_thread(_due_owners, engine, now)
        except Exception as exc:
            log.warning("Seller push schedule could not be read (%s)", type(exc).__name__)
        else:
            await asyncio.gather(*(bounded(owner, now) for owner in owners))
        await asyncio.sleep(POLL_SECONDS)
