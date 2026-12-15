"""Opt-in weekly business review built from the seller's own shop data.

It never calls a marketplace or a model provider, never changes a listing or
task, and stores the review as an Assistant thread for follow-up questions.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from anteroom.models.home import GOAL_PERIODS, SellerGoal
from anteroom.models.listing_promotion import ListingPromotion, MarketplaceOfferFloor
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.services import home_dashboard, inventory_analytics, sales_ledger, similar_items, user_settings
from anteroom.services.seller_email_content import AlertCard
from anteroom.services.seller_email_preferences import SellerEmailPreferences

WEEKDAY_LABELS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_UNRESOLVED_PROMOTION_STATES = ("preview", "sending", "unknown", "failed")
_CANCELLED_ORDER_STATES = frozenset({"cancelled", "cancellation_pending"})
_REQUIRED_SALE_FIELDS = ("item_revenue", "shipping_credit", "fees", "shipping_cost", "item_cost")


@dataclass(frozen=True)
class WeeklyReview:
    subject: str
    introduction: str
    text: str
    cards: tuple[AlertCard, ...]


def _zone(preferences: SellerEmailPreferences) -> ZoneInfo:
    try:
        return ZoneInfo(preferences.timezone or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def _as_utc(moment: datetime) -> datetime:
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def due_day(preferences: SellerEmailPreferences, now: datetime) -> date | None:
    """The Monday of the week when the seller's chosen day and hour have arrived."""
    if not preferences.enabled or preferences.kinds.get("weekly_review") != "weekly":
        return None
    local = _as_utc(now).astimezone(_zone(preferences))
    if local.weekday() != preferences.weekly_review_day or local.hour < preferences.digest_hour:
        return None
    return local.date() - timedelta(days=local.weekday())


def week_key(day: date) -> str:
    return f"weekly:{day.isoformat()}"


def _day_start(day: date, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, time.min, tzinfo=tz).astimezone(UTC)


def _day_bounds(day: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    start = _day_start(day, tz)
    end = _day_start(day + timedelta(days=1), tz)
    return start, end


def _period_window(period: str, today: date) -> tuple[date, date]:
    if period == "weekly":
        start = today - timedelta(days=today.weekday())
        return start, start + timedelta(days=6)
    if period == "monthly":
        start = today.replace(day=1)
        end = (start.replace(year=start.year + 1, month=1) if start.month == 12
               else start.replace(month=start.month + 1, day=1)) - timedelta(days=1)
        return start, end
    if period == "quarterly":
        first_month = ((today.month - 1) // 3) * 3 + 1
        start = today.replace(month=first_month, day=1)
        next_month = first_month + 3
        end = (start.replace(year=start.year + 1, month=1, day=1) if next_month > 12
               else start.replace(month=next_month, day=1)) - timedelta(days=1)
        return start, end
    start = today.replace(month=1, day=1)
    return start, today.replace(month=12, day=31)


def _utc(value: datetime | None) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


def _cents(raw: object) -> int:
    if raw is None:
        return 0
    try:
        value = Decimal(str(raw).strip().replace("$", "").replace(",", ""))
    except InvalidOperation:
        return 0
    return int((value * 100).quantize(Decimal("1"))) if value.is_finite() else 0


def _money(cents: int, currency: str = "USD") -> str:
    return f"{currency} {Decimal(cents) / 100:,.2f}"


def _sales_window(db: Session, start: date, end: date, tz: ZoneInfo) -> dict:
    rows = sales_ledger.sale_records(db, start, end, tz_name=tz.key)
    totals: dict[str, dict[str, int]] = defaultdict(
        lambda: {"count": 0, "revenue": 0, "refunds": 0, "fees": 0, "shipping": 0, "profit": 0, "profit_known": 0, "incomplete": 0}
    )
    cancelled = 0
    refunded = 0
    for row in rows:
        status = str(row.get("order_status") or "")
        if status == "cancelled":
            cancelled += 1
        if status in {"refunded", "partially_refunded"}:
            refunded += 1
        if status in _CANCELLED_ORDER_STATES:
            continue
        data = row.get("financials") or {}
        stale = bool(row.get("financials_stale"))
        currency = str(data.get("currency") or "Unassigned")
        bucket = totals[currency]
        bucket["count"] += 1
        if stale or not data:
            bucket["incomplete"] += 1
            continue
        revenue = _cents(data.get("item_revenue"))
        shipping_credit = _cents(data.get("shipping_credit"))
        refunds = _cents(data.get("refunds"))
        fees = _cents(data.get("fees"))
        shipping_cost = _cents(data.get("shipping_cost"))
        item_cost = _cents(data.get("item_cost"))
        bucket["revenue"] += revenue
        bucket["refunds"] += refunds
        bucket["fees"] += fees
        bucket["shipping"] += shipping_cost
        if any(data.get(key) is None for key in _REQUIRED_SALE_FIELDS):
            bucket["incomplete"] += 1
            continue
        net = revenue + shipping_credit - refunds
        bucket["profit"] += net - fees - shipping_cost - item_cost
        bucket["profit_known"] += 1
    return {"totals": dict(totals), "cancelled": cancelled, "refunded": refunded}


def _goal_lines(
    db: Session, rows: list, now: datetime, local_today: date, tz: ZoneInfo, include_prices: bool,
) -> tuple[list[str], list[str]]:
    goals = db.query(SellerGoal).order_by(SellerGoal.created_at.asc(), SellerGoal.id.asc()).all()
    if not goals:
        return [], ["No seller goals are set."]
    min_start, max_end = None, None
    for goal in goals:
        if goal.period not in GOAL_PERIODS:
            continue
        start_day, end_day = _period_window(goal.period, local_today)
        start_utc, _ = _day_bounds(start_day, tz)
        _, end_utc = _day_bounds(end_day, tz)
        min_start = start_utc if min_start is None else min(min_start, start_utc)
        max_end = end_utc if max_end is None else max(max_end, end_utc)
    direct_listed_rows = []
    if min_start is not None and max_end is not None:
        direct_listed_rows = [
            (conv_id, listed_at)
            for conv_id, listed_at in db.query(MarketplaceListing.conversation_id, MarketplaceListing.listed_at)
            .filter(
                MarketplaceListing.listed_at.is_not(None),
                MarketplaceListing.listed_at >= min_start.replace(tzinfo=None),
                MarketplaceListing.listed_at < max_end.replace(tzinfo=None),
            ).all()
            if conv_id and listed_at is not None
        ]
    lines = []
    notes = []
    for goal in goals:
        if goal.period not in GOAL_PERIODS or goal.metric not in {"profit", "sales", "listings", "sell_through_rate"}:
            continue
        progress = home_dashboard.compute_goal_progress(
            db, goal, rows, now_utc=now, tz=tz, direct_listed_rows=direct_listed_rows,
        )
        unit = progress["unit"]
        if unit == "currency":
            if include_prices:
                current = _money(round(progress["current"] * 100), "USD")
                target = _money(round(progress["target"] * 100), "USD")
            else:
                current, target = "(amount hidden)", "(amount hidden)"
        elif unit == "percent":
            current, target = f"{progress['current']:g}%", f"{progress['target']:g}%"
        else:
            current, target = f"{progress['current']:g}", f"{progress['target']:g}"
        note = f" ({progress['note']})" if progress.get("note") else ""
        lines.append(f"- {progress['label']}: {current} of {target} ({progress['pace']}){note}")
        if progress.get("current") is None or progress.get("note"):
            notes.append(progress.get("note") or f"{progress['label']} has incomplete data.")
    return lines, notes


def _sales_summary_lines(current: dict, previous: dict, include_prices: bool) -> list[str]:
    lines = []
    if not current["totals"]:
        lines.append("- No sales recorded in the last 7 days.")
        prev_count = sum(bucket["count"] for bucket in previous["totals"].values())
        if prev_count:
            lines.append(f"- Previous 7 days had {prev_count} sales.")
        return lines
    for currency, bucket in sorted(current["totals"].items()):
        if include_prices:
            lines.append(
                f"- {currency} {bucket['count']} sales, {_money(bucket['revenue'], currency)} gross sales, "
                f"{_money(bucket['profit'], currency)} profit (profit known on {bucket['profit_known']} of {bucket['count']} sales)."
            )
        else:
            lines.append(f"- {currency} {bucket['count']} sales (amounts hidden by notification preferences).")
    for currency, bucket in sorted(previous["totals"].items()):
        if include_prices:
            lines.append(
                f"- Previous 7 days ({currency}): {bucket['count']} sales, {_money(bucket['revenue'], currency)} gross sales, "
                f"{_money(bucket['profit'], currency)} known profit."
            )
        else:
            lines.append(f"- Previous 7 days ({currency}): {bucket['count']} sales.")
    return lines


def build(db: Session, owner: str, now: datetime, preferences: SellerEmailPreferences) -> WeeklyReview:
    """Build the deterministic weekly review and its email cards."""
    tz = _zone(preferences)
    clock = _as_utc(now)
    local = clock.astimezone(tz)
    today = local.date()
    start_day = today - timedelta(days=6)

    inputs = inventory_analytics.read_analytics_inputs(db)
    rows = inventory_analytics.rows_from_inputs(inputs)
    current = _sales_window(db, start_day, today, tz)
    previous = _sales_window(db, start_day - timedelta(days=7), start_day - timedelta(days=1), tz)

    active = [row for row in rows if row.status == "active" and row.stock]
    active_prices = {row.conversation_id: row.price for row in active}
    stale_days = user_settings.get_stale_listing_days()
    stale = []
    for row in active:
        listed_at = _utc(row.listed_at)
        if listed_at is not None and (clock - listed_at).days >= stale_days:
            stale.append((row, (clock - listed_at).days))
    stale.sort(key=lambda item: item[1], reverse=True)
    sold_count = sum(1 for row in rows if row.status == "sold" and row.sold_at is not None)
    sell_through = round((sold_count / (sold_count + len(active))) * 100.0, 1) if sold_count + len(active) else 0.0
    missing_active_cost = sum(1 for row in active if not row.has_cost)
    stale_value_cents = sum(_cents(round(row.price * 100)) for row, _days in stale)

    goal_lines, goal_notes = _goal_lines(db, rows, clock, today, tz, preferences.include_prices)
    duplicate_scan_failed = False
    try:
        duplicates = similar_items.find_similar(db, compute_fingerprints=False, limit=3)
        duplicate_total = int(duplicates.get("total") or 0)
        duplicate_pairs = duplicates.get("pairs") or []
    except Exception:
        duplicate_scan_failed = True
        duplicate_total, duplicate_pairs = 0, []
    floors = db.query(MarketplaceOfferFloor.conversation_id, MarketplaceOfferFloor.floor_cents).filter(
        MarketplaceOfferFloor.conversation_id.isnot(None)
    ).all()
    floor_hits = sorted({
        conv_id for conv_id, floor_cents in floors
        if conv_id in active_prices and floor_cents >= _cents(round(active_prices[conv_id] * 100))
    })
    unresolved_offers = db.query(ListingPromotion).filter(
        ListingPromotion.state.in_(_UNRESOLVED_PROMOTION_STATES),
    ).count()
    att = home_dashboard.attention_inbox(db, now=clock).get("needs_attention") or []
    attention_counts: dict[str, int] = defaultdict(int)
    for item in att:
        attention_counts[str(item.get("kind") or "other")] += 1

    total_sales = sum(bucket["count"] for bucket in current["totals"].values())
    total_incomplete = sum(bucket["incomplete"] for bucket in current["totals"].values())
    prev_count = sum(bucket["count"] for bucket in previous["totals"].values())

    lines = [
        f"# Weekly business review — week ending {today.isoformat()}",
        f"Last 7 days: {start_day.isoformat()} through {today.isoformat()} ({tz.key}).",
        "",
        "## Sales and profit",
        *_sales_summary_lines(current, previous, preferences.include_prices),
        "",
        "## Goals and pace",
        *(goal_lines or ["- No seller goals are set."]),
        "",
        "## Sell-through and stale inventory",
        f"- {sell_through:g}% sell-through; {len(active)} active listings, {len(stale)} older than {stale_days} days"
        + (f" ({_money(stale_value_cents, 'USD')} asking value)." if preferences.include_prices else "."),
    ]
    for row, days in stale[:3]:
        lines.append(f"- [{row.title}](#listing-{row.conversation_id}) — {days} days listed.")
    lines.extend(["", "## Missing data"])
    if missing_active_cost:
        lines.append(f"- {missing_active_cost} of {len(active)} active listings have no recorded cost.")
    if total_incomplete:
        lines.append(f"- {total_incomplete} of {total_sales} sales have incomplete or out-of-date figures; totals use recorded figures.")
    lines.extend(f"- {note}" for note in goal_notes)
    if duplicate_scan_failed:
        lines.append("- Duplicate scan could not run this week; duplicate candidates are unknown, not zero.")
    if not missing_active_cost and not total_incomplete and not goal_notes and not duplicate_scan_failed:
        lines.append("- No missing sale figures or active listing costs were found for this period.")
    lines.extend([
        "",
        "## Duplicate candidates and price-floor hits",
        "- Duplicate scan unavailable; duplicate candidates are unknown, not zero."
        if duplicate_scan_failed else
        f"- {duplicate_total} possible duplicate {'pair' if duplicate_total == 1 else 'pairs'} to review.",
        f"- {len(floor_hits)} active listings at or below a configured offer floor.",
    ])
    if duplicate_pairs:
        first = duplicate_pairs[0]
        lines.append(
            f"- Top pair: {first['first']['title']} and {first['second']['title']} ({', '.join(first['reasons'])})."
        )
    lines.extend([
        "",
        "## Unresolved returns and offers",
        f"- {current['refunded']} refunded and {current['cancelled']} cancelled sales in the last 7 days to review in Sales records.",
        f"- {unresolved_offers} unresolved promotion or offer attempts.",
        "",
        "## Needs attention",
    ])
    if attention_counts:
        lines.append("- " + ", ".join(f"{count} {kind.replace('_', ' ')}" for kind, count in sorted(attention_counts.items())))
    else:
        lines.append("- Nothing active in Needs attention.")
    lines.extend([
        "",
        "No marketplace listings were published, updated or delisted for this review. "
        "Nothing here changes until you apply a proposal in Anteroom.",
    ])
    report_text = "\n".join(lines)

    sales_card_detail = (
        "; ".join(
            f"{currency}: {bucket['count']} sales, {_money(bucket['revenue'], currency)} gross sales, "
            f"{_money(bucket['profit'], currency)} known profit (known on {bucket['profit_known']} of {bucket['count']} sales)"
            for currency, bucket in sorted(current["totals"].items())
        ) + f"; previous week {prev_count} sales."
    ) if preferences.include_prices and current["totals"] else (
        f"Amounts hidden by notification preferences; previous week {prev_count} sales."
        if not preferences.include_prices else "No sales recorded in the last 7 days."
    )
    missing_bits = [
        f"{missing_active_cost} active listings lack cost" if missing_active_cost else "",
        f"{total_incomplete} sales have incomplete figures" if total_incomplete else "",
        *goal_notes,
        "duplicate scan could not run (unknown, not zero)" if duplicate_scan_failed else "",
    ]
    cards = [
        AlertCard(f"Sales: {total_sales} in the last 7 days", sales_card_detail),
        AlertCard(
            "Goals and pace",
            " ".join(line.removeprefix("- ") for line in goal_lines) if goal_lines else "No seller goals are set.",
        ),
        AlertCard(
            "Sell-through and stale inventory",
            f"{sell_through:g}% sell-through; {len(stale)} active listings older than {stale_days} days"
            + (f" ({_money(stale_value_cents, 'USD')} asking value)." if preferences.include_prices else "."),
            conversation_id=stale[0][0].conversation_id if stale else None,
        ),
        AlertCard(
            "Missing data",
            "; ".join(filter(None, missing_bits)) or "No missing figures found for this period.",
        ),
        AlertCard(
            "Duplicates, floors, returns and offers",
            ("duplicate scan unavailable; " if duplicate_scan_failed else f"{duplicate_total} duplicate candidates; ")
            + f"{len(floor_hits)} at/below an offer floor; "
            f"{current['refunded']} refunded and {current['cancelled']} cancelled sales; {unresolved_offers} unresolved offers.",
        ),
        AlertCard(
            "Needs attention",
            (", ".join(f"{count} {kind.replace('_', ' ')}" for kind, count in sorted(attention_counts.items()))
             if attention_counts else "Nothing active."),
        ),
    ]
    return WeeklyReview(
        subject=f"Your weekly business review — week ending {today.isoformat()}",
        introduction="A review of your sales, goals, inventory and follow-ups from the last 7 days. Incomplete figures are called out below.",
        text=report_text,
        cards=tuple(cards),
    )


def save_thread(db: Session, key: str, text: str) -> str:
    """Keep the review as an Assistant thread once; return its thread id."""
    from anteroom.models.assistant import AssistantThread
    from anteroom.services import business_assistant

    week_day = key.removeprefix("weekly:")
    title = f"Weekly business review — week of {week_day}"
    thread = db.query(AssistantThread).filter(AssistantThread.title == title).first()
    if thread is None:
        thread = AssistantThread(title=title)
        db.add(thread)
        db.commit()
        db.refresh(thread)
        business_assistant.add_message(db, "assistant", text, thread_id=thread.id)
    return thread.id
