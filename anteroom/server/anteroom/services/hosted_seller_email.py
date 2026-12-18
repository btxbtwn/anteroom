"""Deliver opted-in hosted seller alerts from the sales ledger and Needs Attention."""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import Engine, func, select, text, update
from sqlalchemy.orm import Session

from anteroom.models.conversation import Conversation, new_id, utcnow
from anteroom.models.marketplace_sale import PAID_STATUSES, MarketplaceSale, SaleSyncEvent
from anteroom.models.seller_email import SellerEmailDelivery, SellerEmailPreference
from anteroom.models.stock_location import StockLocation
from anteroom.services import home_dashboard, sales_ledger, weekly_review
from anteroom.services.hosted_context import for_seller
from anteroom.services.sale_quantity_sync import resolve_skus
from anteroom.services.seller_email_content import AlertCard, render_email
from anteroom.services.seller_email_deliveries import remaining_instant_budget, reserve_delivery, settle_delivery
from anteroom.services.seller_email_preferences import (
    SellerEmailPreferences,
    account_can_receive_email,
    cadence_timezone,
    verified_address,
)
from anteroom.services.seller_email_sender import EmailSendResult, ResendEmailSender, configured_sender
from anteroom.services.seller_email_unsubscribe import unsubscribe_available, unsubscribe_link
from anteroom.services.service_context import use

log = logging.getLogger(__name__)
POLL_SECONDS = 60
CHECK_INTERVAL = timedelta(minutes=3)
SETTLE_INTERVAL = timedelta(minutes=5)
SALE_WINDOW = timedelta(days=2)
DIGEST_MAX_CARDS = 30
INCIDENT_KINDS = frozenset(("still_listed", "expired_session", "relist_gap", "scheduled_waiting"))
ATTENTION_COPY = {
    "still_listed": ("Sold item still listed", "Review this listing to prevent a second sale."),
    "expired_session": ("Marketplace needs to reconnect", "Sign in again in Settings → Connections."),
    "relist_gap": ("Auto-Relist needs attention", "The old listing is down. Review the replacement in Anteroom."),
    "scheduled_waiting": ("Scheduled listing waiting for Chrome", "Keep Chrome open with Anteroom Bridge connected to publish it."),
}
SUMMARY_LABELS = {
    "failed_job": "Listing changes to review",
    "unsent_edits": "Live listings with unsent edits",
    "pending_approval": "Automation changes awaiting approval",
    "duplicate_listing": "Possible duplicate listings",
    "stock_sync_failed": "Inventory changes to review",
    "sale_cancelled": "Cancelled sales to review",
    "return_review": "Returns to review",
    "automation_run_failed": "Automation runs to review",
    "auto_relist_failed": "Auto-Relist attempts to review",
    "scheduled_waiting": "Scheduled listings waiting for Chrome",
    "poshmark_listing_inactive": "Poshmark listings approaching the 60-day limit",
    "poshmark_sharing_paused": "Poshmark sharing paused",
}
MARKET_NAMES = {"ebay": "eBay", "etsy": "Etsy", "poshmark": "Poshmark", "mercari": "Mercari", "depop": "Depop"}


@dataclass(frozen=True)
class Alert:
    kind: str
    key: str
    subject: str
    introduction: str
    cards: tuple[AlertCard, ...]
    included: tuple[tuple[str, str], ...] = ()
    report_text: str = ""


@dataclass(frozen=True)
class SellerCheck:
    preferences: SellerEmailPreferences
    updated_at: datetime
    alerts: tuple[Alert, ...]


def _clock(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment


def _due_owners(engine: Engine, now: datetime) -> list[str]:
    with engine.connect() as connection:
        return list(connection.scalars(
            text("SELECT * FROM anteroom_private.due_seller_email_owners(:now)"), {"now": _clock(now)},
        ))


def _sale_money(sale: MarketplaceSale) -> str | None:
    amounts, stale = sales_ledger.financial_values(sale)
    if stale or not amounts or not amounts.get("item_revenue"):
        return None
    currency = amounts["currency"]
    _, profit = sales_ledger.totals(amounts)
    price = f'{currency} {Decimal(amounts["item_revenue"]):,.2f} sale price'
    return f"{price} · {currency} {Decimal(profit):,.2f} estimated profit" if profit is not None else price


def _sale_alerts(
    db: Session, owner: str, now: datetime, sale_started: datetime, values: SellerEmailPreferences,
) -> list[Alert]:
    minimum = max(_clock(sale_started), now - SALE_WINDOW)
    delivery_exists = select(SellerEmailDelivery.id).where(
        SellerEmailDelivery.user_id == owner, SellerEmailDelivery.kind == "item_sold",
        SellerEmailDelivery.dedup_key == MarketplaceSale.id,
    ).exists()
    sales = list(db.scalars(select(MarketplaceSale).where(
        MarketplaceSale.user_id == owner, MarketplaceSale.source == "marketplace",
        MarketplaceSale.marketplace.in_(MARKET_NAMES), MarketplaceSale.order_status.in_(PAID_STATUSES),
        MarketplaceSale.received_at >= minimum,
        func.coalesce(MarketplaceSale.sold_at, MarketplaceSale.received_at) >= minimum,
        ~delivery_exists,
    ).order_by(MarketplaceSale.received_at, MarketplaceSale.id).limit(100)))
    if not sales:
        return []
    events: dict[str, list[SaleSyncEvent]] = defaultdict(list)
    for event in db.scalars(select(SaleSyncEvent).where(
        SaleSyncEvent.user_id == owner, SaleSyncEvent.sale_id.in_([sale.id for sale in sales]),
    ).order_by(SaleSyncEvent.target_marketplace, SaleSyncEvent.action)):
        events[event.sale_id].append(event)
    sales = [
        sale for sale in sales
        if _clock(sale.received_at) <= now - SETTLE_INTERVAL
        or (events[sale.id] and all(event.status in ("succeeded", "skipped", "failed") for event in events[sale.id]))
    ]
    item_ids = {sale.conversation_id for sale in sales if sale.conversation_id}
    items = list(db.scalars(select(Conversation).where(
        Conversation.user_id == owner, Conversation.id.in_(item_ids),
    ))) if item_ids else []
    skus = resolve_skus(db, items) if values.include_sku else {}
    locations: dict[str, str] = {}
    location_ids = {item.stock_location_id for item in items if item.stock_location_id}
    if values.include_sku and location_ids:
        locations = dict(db.execute(select(StockLocation.id, StockLocation.name).where(
            StockLocation.user_id == owner, StockLocation.id.in_(location_ids),
        )).tuples().all())
    by_item = {item.id: item for item in items}
    alerts = []
    for sale in sales:
        item = by_item.get(sale.conversation_id or "")
        market = MARKET_NAMES[sale.marketplace]
        sku = skus.get(item.id) if item else None
        location = locations.get(item.stock_location_id or "") if item else None
        storage = " · ".join(filter(None, (f"SKU {sku}" if sku else None, f"Stock location {location}" if location else None)))
        card = AlertCard(
            (item.title if item else None) or f"Sale on {market}",
            f"Sold on {market}" + (f" · {sale.quantity} units" if (sale.quantity or 0) > 1 else ""),
            item.id if item else None, storage or None,
            _sale_money(sale) if values.include_prices else None,
            _sync_status(events[sale.id]) if values.include_marketplace_status else None,
        )
        alerts.append(Alert("item_sold", sale.id, f"Sold on {market}", "Anteroom recorded a marketplace sale.", (card,)))
    return alerts


def _sync_status(events: list[SaleSyncEvent]) -> str | None:
    success = {"delist": "delisted", "adjust_quantity": "quantity updated", "mercari_relist": "relisted"}
    outcomes = {"failed": "needs review", "skipped": "skipped", "pending": "pending", "retrying": "retrying"}
    return " · ".join(
        f"{MARKET_NAMES.get(event.target_marketplace, 'Marketplace')} "
        + (success.get(event.action, "updated") if event.status == "succeeded" else outcomes.get(event.status, "pending"))
        for event in events
    ) or None


def _open_incidents(
    db: Session, owner: str, kinds: set[str], now: datetime,
) -> tuple[list[Alert], list[str]]:
    if not kinds:
        return [], []
    rows = home_dashboard.email_attention_items(db, kinds, now=now, sales_received_by=now - SETTLE_INTERVAL)
    active = {(row["kind"], row["key"]) for row in rows}
    still_listed_count = sum(row["kind"] == "still_listed" for row in rows)
    delivered = list(db.scalars(select(SellerEmailDelivery).where(
        SellerEmailDelivery.user_id == owner, SellerEmailDelivery.kind.in_(kinds),
        SellerEmailDelivery.cleared_at.is_(None),
    )))
    cleared = [incident.id for incident in delivered if (incident.kind, incident.dedup_key) not in active]
    known = {(incident.kind, incident.dedup_key) for incident in delivered}
    alerts = []
    for row in rows:
        kind, key = row["kind"], row["key"]
        if (kind, key) in known:
            continue
        subject, intro = ATTENTION_COPY[kind]
        target = row["target"]
        # The dashboard's generic error text can include supplier details.
        # The still-listed and scheduled-waiting sentences come entirely from our own fields.
        detail = row["detail"] if kind in ("still_listed", "scheduled_waiting") else intro
        if kind == "expired_session" and still_listed_count:
            item_label = "sold item is" if still_listed_count == 1 else "sold items are"
            detail += f" {still_listed_count} {item_label} still listed across marketplaces."
        alerts.append(Alert(kind, key, subject, "Review this in Anteroom.", (
            AlertCard(row["title"], detail, target.get("conversation_id"),
                      settings_section="connections" if kind == "expired_session" else None),
        )))
    return alerts, cleared


def _digest_day(db: Session, row: SellerEmailPreference, now: datetime) -> tuple[str, datetime, datetime] | None:
    tz_name = row.timezone or cadence_timezone(db, row.user_id) or "UTC"
    zone = ZoneInfo(tz_name)
    local = now.replace(tzinfo=UTC).astimezone(zone)
    if local.hour < row.digest_hour:
        return None
    today = local.date()
    if row.last_digest_at and row.last_digest_at.replace(tzinfo=UTC).astimezone(zone).date() >= today:
        return None
    start = _clock(datetime.combine(today - timedelta(days=1), time.min, zone))
    end = _clock(datetime.combine(today, time.min, zone))
    return today.isoformat(), start, end


def _digest_money(sales: Iterable[MarketplaceSale]) -> str | None:
    revenue: dict[str, Decimal] = defaultdict(Decimal)
    profits: dict[str, Decimal] = defaultdict(Decimal)
    complete_profit = True
    for sale in sales:
        amounts, stale = sales_ledger.financial_values(sale)
        if stale or not amounts or amounts.get("item_revenue") is None:
            complete_profit = False
            continue
        currency = amounts["currency"]
        revenue[currency] += Decimal(amounts["item_revenue"])
        _, profit = sales_ledger.totals(amounts)
        if profit is None:
            complete_profit = False
        else:
            profits[currency] += Decimal(profit)
    fields = [f"{currency} {value:,.2f} recorded sales" for currency, value in sorted(revenue.items())]
    if complete_profit:
        fields.extend(f"{currency} {value:,.2f} estimated profit" for currency, value in sorted(profits.items()))
    return " · ".join(fields) or None


def _overview_cards(
    db: Session, owner: str, now: datetime, start: datetime, end: datetime, *, include_prices: bool,
) -> list[AlertCard]:
    sale_date = func.coalesce(MarketplaceSale.sold_at, MarketplaceSale.received_at)
    yesterday_sales = (
        MarketplaceSale.user_id == owner, MarketplaceSale.order_status.in_(PAID_STATUSES),
        sale_date >= start, sale_date < end,
    )
    sales = db.execute(select(MarketplaceSale.marketplace, func.count()).where(
        *yesterday_sales,
    ).group_by(MarketplaceSale.marketplace)).all()
    cards = []
    if sales:
        count = sum(num for _, num in sales)
        markets = " · ".join(f"{MARKET_NAMES[market]} {num}" for market, num in sorted(sales) if market in MARKET_NAMES)
        money = _digest_money(db.scalars(select(MarketplaceSale).where(
            *yesterday_sales,
        ).execution_options(yield_per=200))) if include_prices else None
        cards.append(AlertCard(f"{count} {'sale' if count == 1 else 'sales'} yesterday", "",
                               prices_and_profit=money, marketplace_status=markets))

    counts: dict[str, int] = defaultdict(int)
    for item in home_dashboard.attention_inbox(db, now=now)["needs_attention"]:
        if item["kind"] in {"poshmark_listing_inactive", "poshmark_sharing_paused"}:
            cards.append(AlertCard(item["title"], item["detail"]))
            continue
        if item["key"].startswith("auto-relist:"):
            counts["auto_relist_failed"] += 1
        elif item["key"].startswith("automation-run:"):
            counts["automation_run_failed"] += 1
        elif item["kind"] not in INCIDENT_KINDS:
            counts[item["kind"]] += 1
    for kind, count in counts.items():
        cards.append(AlertCard(SUMMARY_LABELS.get(kind, "Other listings to review"), f"{count} in Needs Attention"))
    return cards


def _collect(db: Session, owner: str, now: datetime) -> SellerCheck | None:
    if not account_can_receive_email(db, owner):
        return None
    row = db.scalar(select(SellerEmailPreference).where(
        SellerEmailPreference.user_id == owner, SellerEmailPreference.enabled.is_(True),
        SellerEmailPreference.next_check_at <= now,
    ).with_for_update(skip_locked=True))
    if row is None:
        return None
    values = SellerEmailPreferences.model_validate(row, from_attributes=True)
    revision = row.updated_at
    active_modes = {kind: mode for kind, mode in values.kinds.items() if mode != "off"}
    # Claim the next check before scanning and keep the preferences revision
    # unchanged when the scheduler advances.
    db.execute(update(SellerEmailPreference).where(SellerEmailPreference.user_id == owner).values(
        next_check_at=now + CHECK_INTERVAL if active_modes else None, updated_at=revision,
    ))
    db.commit()
    if not active_modes:
        return None

    incidents, cleared = _open_incidents(db, owner, set(active_modes) & INCIDENT_KINDS, now)
    sales = _sale_alerts(db, owner, now, row.sales_started_at, values) if row.sales_started_at else []
    candidates = [*incidents, *sales]
    instant = [alert for alert in candidates if active_modes.get(alert.kind) == "instant"]
    daily = [alert for alert in candidates if active_modes.get(alert.kind) == "daily"]
    include_overview = active_modes.get("daily_digest") == "daily"
    if instant:
        allowance = remaining_instant_budget(db, owner, now)
        if include_overview:
            daily.extend(instant[allowance:])
        instant = instant[:allowance]
    empty_digest = False
    if day := (_digest_day(db, row, now) if daily or include_overview else None):
        key, start, end = day
        cards = _overview_cards(
            db, owner, now, start, end, include_prices=values.include_prices,
        ) if include_overview else []
        # Daily sales cover yesterday's local date; a newly detected current-day
        # sale stays eligible for tomorrow and never appears early.
        ready_sales = {sale_id for sale_id in db.scalars(select(MarketplaceSale.id).where(
            MarketplaceSale.user_id == owner, MarketplaceSale.id.in_([alert.key for alert in daily if alert.kind == "item_sold"]),
            func.coalesce(MarketplaceSale.sold_at, MarketplaceSale.received_at) < end,
        ))}
        daily = [alert for alert in daily if alert.kind != "item_sold" or alert.key in ready_sales]
        shown = daily[:max(0, DIGEST_MAX_CARDS - len(cards))]
        cards.extend(card for alert in shown for card in alert.cards)
        if len(daily) > len(shown):
            cards.append(AlertCard("More in Anteroom", f"{len(daily) - len(shown)} additional updates."))
        if cards:
            instant.append(Alert("daily_digest", key, "Your daily listing summary",
                                 "Your marketplace sales and listings to review.", tuple(cards),
                                 tuple((alert.kind, alert.key) for alert in daily)))
        else:
            empty_digest = True
    if cleared or empty_digest:
        # Connection status can open another session. Acquire the account
        # fence after those reads to avoid waiting on our own transaction.
        if not account_can_receive_email(db, owner):
            return None
        if cleared:
            db.execute(update(SellerEmailDelivery).where(
                SellerEmailDelivery.user_id == owner, SellerEmailDelivery.id.in_(cleared),
            ).values(cleared_at=now))
        if empty_digest:
            _record_digest_check(db, owner, revision, now)
    db.commit()
    weekly = _weekly_review_alert(db, owner, values, now)
    db.commit()
    return SellerCheck(values, revision, tuple([*instant, *([weekly] if weekly is not None else [])]))


def _weekly_review_alert(
    db: Session, owner: str, values: SellerEmailPreferences, now: datetime,
) -> Alert | None:
    week_day = weekly_review.due_day(values, now)
    if week_day is None:
        return None
    key = weekly_review.week_key(week_day)
    existing = db.scalar(select(SellerEmailDelivery.id).where(
        SellerEmailDelivery.user_id == owner, SellerEmailDelivery.kind == "weekly_review",
        SellerEmailDelivery.dedup_key == key, SellerEmailDelivery.cleared_at.is_(None),
    ))
    if existing is not None or not verified_address(db):
        return None
    try:
        review = weekly_review.build(db, owner, now, values)
    except Exception as exc:
        db.rollback()
        log.warning("Weekly business review could not be built (%s)", type(exc).__name__)
        db.add(SellerEmailDelivery(
            id=new_id(), user_id=owner, kind="weekly_review", dedup_key=key, status="failed",
            error_class="build", created_at=now.replace(tzinfo=None),
        ))
        return None
    return Alert("weekly_review", key, review.subject, review.introduction, review.cards, report_text=review.text)


def _record_digest_check(db: Session, owner: str, revision: datetime, now: datetime) -> None:
    db.execute(update(SellerEmailPreference).where(
        SellerEmailPreference.user_id == owner, SellerEmailPreference.updated_at == revision,
    ).values(last_digest_at=now, updated_at=revision))


def _reserve(
    db: Session, owner: str, check: SellerCheck, alert: Alert, limit: int, now: datetime,
) -> tuple[str, str] | None:
    # A settings save or unsubscribe between selection and dispatch invalidates
    # this snapshot. Take the account fence before the preferences row lock.
    if not account_can_receive_email(db, owner):
        return None
    row = db.scalar(select(SellerEmailPreference).where(
        SellerEmailPreference.user_id == owner, SellerEmailPreference.enabled.is_(True),
        SellerEmailPreference.updated_at == check.updated_at,
    ).with_for_update())
    if row is None:
        return None
    if alert.kind == "item_sold" and db.scalar(select(MarketplaceSale.order_status).where(
        MarketplaceSale.user_id == owner, MarketplaceSale.id == alert.key,
    )) not in PAID_STATUSES:
        return None
    if not (address := verified_address(db)):
        return None
    if alert.kind == "weekly_review" and alert.report_text:
        weekly_review.save_thread(db, alert.key, alert.report_text)
    delivery_id = reserve_delivery(db, alert.kind, alert.key, limit, included_incidents=alert.included)
    if delivery_id is None:
        return None
    if alert.kind == "daily_digest":
        _record_digest_check(db, owner, check.updated_at, now)
        db.commit()
    return address, delivery_id


async def check_owner(owner: str, sender: ResendEmailSender, now: datetime) -> None:
    link = unsubscribe_link(owner)
    if not link:
        return
    context = for_seller(owner)

    def in_session(fn, *args):
        with use(context), context.session_factory() as db:
            return fn(db, *args)

    check = await asyncio.to_thread(in_session, _collect, owner, now)
    if check is None:
        return
    for alert in check.alerts:
        message = render_email(alert.subject, alert.introduction, alert.cards,
                               appearance=check.preferences.appearance(), unsubscribe_url=link)
        delivery = await asyncio.to_thread(in_session, _reserve, owner, check, alert, sender.daily_limit, now)
        if delivery is None:
            continue
        address, delivery_id = delivery
        result = EmailSendResult(False, "unconfirmed")
        try:
            result = await sender.send(recipient=address, message=message, unsubscribe_url=link, delivery_id=delivery_id)
        finally:
            await asyncio.to_thread(in_session, settle_delivery, delivery_id, result)
        if not result.accepted:
            log.warning("Seller email delivery was not accepted (%s)", result.error_class)


def available_sender() -> ResendEmailSender | None:
    return configured_sender() if unsubscribe_available() else None


async def serve(engine: Engine, sender: ResendEmailSender) -> None:
    slots = asyncio.Semaphore(4)

    async def bounded(owner: str, now: datetime) -> None:
        async with slots:
            try:
                await check_owner(owner, sender, now)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Seller email check failed (%s)", type(exc).__name__)

    while True:
        now = _clock(utcnow())
        try:
            owners = await asyncio.to_thread(_due_owners, engine, now)
        except Exception as exc:
            log.warning("Seller email schedule could not be read (%s)", type(exc).__name__)
        else:
            await asyncio.gather(*(bounded(owner, now) for owner in owners))
        await asyncio.sleep(POLL_SECONDS)
