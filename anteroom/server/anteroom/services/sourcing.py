"""Seller sourcing profile (COG > 0 comps) and wholesale lot scoring.

Reuses ``services/inventory_analytics.py`` (``load_rows``) so sourcing comps
match the seller's Analytics screen while excluding ``$0`` personal-closet or
friend items that would otherwise inflate projected wholesale profits.
"""
from __future__ import annotations

import re
import statistics
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from anteroom.models.sourcing_lot import SourcingLot
from anteroom.services.inventory_analytics import AnalyticsItem, load_rows
from anteroom.services.sourcing_catalog import (
    FIXED_PRICE_SUPPLIERS,
    KNOWN_SUPPLIERS,
    supplier_card_fee_rate,
)

DEFAULT_PROFILE_DAYS = 90
MAX_PROFILE_DAYS = 366
MIN_SOURCED_SAMPLE_FOR_WINDOW = 5
MIN_CATEGORY_COMP_SAMPLE = 3
DEFAULT_FEE_RATE = 0.23
TARGET_LANDED_SHARE_OF_NET = 0.55
BUY_OUTRIGHT_MIN_ROI_PCT = 90.0
BUY_OUTRIGHT_MAX_DAYS_LISTED = 7
TARGET_OFFER_ROI_PCT = 80.0
WALK_AWAY_OFFER_ROI_PCT = 50.0
MIN_VIABLE_OFFER_ROI_PCT = 35.0
SUPPLIER_ALL = "all"

# Keyword hints to map wholesale bundle categories/titles onto seller inventory categories.
# Order matters: more specific garment types run before generic ones (e.g. "t shirt"
# matches tees before the generic "shirt" in tops, and "long sleeve" beats "shirt").
_CATEGORY_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("outerwear", ("outerwear", "jacket", "coat", "fleece", "windbreaker", "parka", "vest")),
    ("sweaters", ("sweater", "cardigan", "knit", "pullover")),
    ("hoodies", ("hoodie", "sweatshirt", "crewneck")),
    ("tees", ("tee", "t shirt", "tshirt", "graphic")),
    ("dresses", ("dress", "skirt", "romper", "jumpsuit")),
    ("bottoms", ("pant", "jean", "shorts", "sweatpant", "trouser", "short pant", "short jean", "bottom")),
    (
        "flannels",
        (
            "flannel",
            "chamois",
            "plaid shirt",
            "plaid flannel",
            "plaid button up",
            "plaid button down",
            "long sleeve shirt",
            "long sleeve button up",
            "long sleeve button down",
            "long sleeve flannel",
            "short sleeve shirt",
            "short sleeve button up",
            "short sleeve button down",
            "button up",
            "button down",
            "buttonup",
            "buttondown",
        ),
    ),
    ("tops", ("top", "tank", "blouse", "polo", "shirt")),
    ("shoes", ("shoe", "boot", "sneaker", "loafer", "heel", "sandal")),
    ("accessories", ("hat", "cap", "beanie", "bag", "belt", "scarf")),
)


def _sale_units(item: AnalyticsItem) -> int:
    return item.sale_quantity if isinstance(item.sale_quantity, int) and item.sale_quantity > 0 else 1


def _unit_sale_price(item: AnalyticsItem) -> float | None:
    if item.sold_price is None or item.sold_price <= 0:
        return None
    return item.sold_price / _sale_units(item)


def _unit_cost(item: AnalyticsItem) -> float | None:
    if item.cost is None or item.cost <= 0:
        return None
    return item.cost / _sale_units(item)


def _net_before_cog(item: AnalyticsItem) -> float | None:
    if item.sold_price is None or item.sold_price <= 0:
        return None
    units = _sale_units(item)
    if item.fees is not None:
        line_net = max(0.0, item.sold_price + item.shipping_net - (item.refunds or 0.0) - item.fees)
    else:
        line_net = max(0.0, item.sold_price * (1.0 - DEFAULT_FEE_RATE))
    return line_net / units


def _fee_rate(item: AnalyticsItem) -> float | None:
    if item.sold_price is None or item.sold_price <= 0 or item.fees is None:
        return None
    gross = item.sold_price + (item.shipping_credit or 0.0)
    if gross <= 0:
        return None
    return max(0.0, min(0.60, item.fees / gross))


@cache
def _keyword_pattern(keyword: str) -> re.Pattern[str]:
    words = keyword.lower().replace("-", " ").split()
    parts = [re.escape(word) for word in words[:-1]]
    parts.append(re.escape(words[-1]) + r"(?:s|es)?")
    return re.compile(r"(?<![a-z0-9])" + r"\s+".join(parts) + r"(?![a-z0-9])")


def _bucket_name(raw_category: str, title: str = "") -> str:
    # Match whole words/phrases so "shirt" cannot swallow "t-shirt" and "vest"
    # cannot match inside "harvest".
    haystack = " ".join(re.sub(r"[^a-z0-9]+", " ", f"{raw_category} {title}".lower()).split())
    for bucket, keywords in _CATEGORY_KEYWORDS:
        if any(_keyword_pattern(keyword).search(haystack) for keyword in keywords):
            return bucket
    return "other"


def _round2(value: float | None) -> float | None:
    return round(value, 2) if value is not None else None


def _summarize_group(
    sold_items: list[AnalyticsItem],
    active_count: int,
) -> dict[str, Any]:
    prices = [p for i in sold_items if (p := _unit_sale_price(i)) is not None]
    nbcs = [v for i in sold_items if (v := _net_before_cog(i)) is not None]
    cogs = [c for i in sold_items if (c := _unit_cost(i)) is not None]
    days = [i.days_listed for i in sold_items if i.days_listed is not None and i.days_listed >= 0]
    sold_count = len(sold_items)
    denom = sold_count + active_count
    avg_nbc = statistics.mean(nbcs) if nbcs else None
    avg_cog = statistics.mean(cogs) if cogs else None
    avg_profit = (avg_nbc - avg_cog) if (avg_nbc is not None and avg_cog is not None) else None
    return {
        "sold_count": sold_count,
        "active_count": active_count,
        "sell_through_rate_pct": round((sold_count / denom) * 100.0, 1) if denom > 0 else 0.0,
        "avg_sale_usd": _round2(statistics.mean(prices)) if prices else None,
        "median_sale_usd": _round2(statistics.median(prices)) if prices else None,
        "avg_net_before_cog_usd": _round2(avg_nbc),
        "avg_cog_usd": _round2(avg_cog),
        "avg_profit_usd": _round2(avg_profit),
        "median_days_to_sell": round(statistics.median(days)) if days else None,
    }


def build_sourcing_profile(
    db: Session,
    *,
    range_days: int = DEFAULT_PROFILE_DAYS,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build a ``COG > 0`` sourcing baseline from the seller's Anteroom inventory & orders."""
    days = max(7, min(MAX_PROFILE_DAYS, int(range_days)))
    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    rows = load_rows(db)

    active_items = [r for r in rows if r.status == "active" and r.stock]
    active_cogs = [r.cost for r in active_items if r.cost is not None and r.cost > 0]

    all_paid_sold = [r for r in rows if r.status == "sold" and r.sold_price is not None and r.sold_price > 0]
    window_sold = [
        r for r in all_paid_sold
        if r.sold_at is not None and (
            r.sold_at.replace(tzinfo=UTC) if r.sold_at.tzinfo is None else r.sold_at
        ) >= cutoff
    ]

    window_sourced = [r for r in window_sold if r.cost is not None and r.cost > 0]
    all_sourced = [r for r in all_paid_sold if r.cost is not None and r.cost > 0]

    # Fall back to all-time sourced orders if the recent window has too few samples.
    if len(window_sourced) >= MIN_SOURCED_SAMPLE_FOR_WINDOW:
        sourced_sold = window_sourced
        period_used = f"{days}d"
        excluded_zero = sum(1 for r in window_sold if r.cost is not None and r.cost <= 0)
        excluded_unknown = sum(1 for r in window_sold if r.cost is None)
    else:
        sourced_sold = all_sourced
        period_used = "all_time_fallback"
        excluded_zero = sum(1 for r in all_paid_sold if r.cost is not None and r.cost <= 0)
        excluded_unknown = sum(1 for r in all_paid_sold if r.cost is None)

    overall = _summarize_group(sourced_sold, len(active_items))
    fee_rates = [rate for r in sourced_sold if (rate := _fee_rate(r)) is not None]
    avg_fee_rate = statistics.mean(fee_rates) if fee_rates else DEFAULT_FEE_RATE
    avg_nbc = overall["avg_net_before_cog_usd"]
    recommended_max_landed = (
        round(max(1.0, avg_nbc * TARGET_LANDED_SHARE_OF_NET), 2) if avg_nbc is not None else None
    )

    # Category buckets (normalized so PaperCrane categories align with seller inventory).
    sold_by_bucket: dict[str, list[AnalyticsItem]] = defaultdict(list)
    active_by_bucket: dict[str, int] = defaultdict(int)
    for item in sourced_sold:
        sold_by_bucket[_bucket_name(item.category, item.title)].append(item)
    for item in active_items:
        if item.cost is None or item.cost > 0:
            active_by_bucket[_bucket_name(item.category, item.title)] += 1

    categories = []
    for bucket, bucket_sold in sold_by_bucket.items():
        summary = _summarize_group(bucket_sold, active_by_bucket.get(bucket, 0))
        categories.append({"category": bucket, **summary})
    categories.sort(key=lambda c: (-c["sold_count"], -(c["avg_net_before_cog_usd"] or 0.0)))

    # Brands with at least 2 sourced sales.
    sold_by_brand: dict[str, list[AnalyticsItem]] = defaultdict(list)
    active_by_brand: dict[str, int] = defaultdict(int)
    for item in sourced_sold:
        brand = item.brand.strip()
        if brand:
            sold_by_brand[brand].append(item)
    for item in active_items:
        brand = item.brand.strip()
        if brand and (item.cost is None or item.cost > 0):
            active_by_brand[brand] += 1

    brands = []
    for brand, brand_sold in sold_by_brand.items():
        if len(brand_sold) < 2:
            continue
        summary = _summarize_group(brand_sold, active_by_brand.get(brand, 0))
        brands.append({"brand": brand, **summary})
    brands.sort(key=lambda b: (-b["sold_count"], -(b["avg_net_before_cog_usd"] or 0.0)))

    # Marketplaces.
    sold_by_market: dict[str, list[AnalyticsItem]] = defaultdict(list)
    for item in sourced_sold:
        if item.marketplace:
            sold_by_market[item.marketplace].append(item)
    marketplaces = []
    for market, market_sold in sold_by_market.items():
        m_rates = [rate for r in market_sold if (rate := _fee_rate(r)) is not None]
        m_summary = _summarize_group(market_sold, 0)
        marketplaces.append({
            "marketplace": market,
            "sold_count": m_summary["sold_count"],
            "avg_sale_usd": m_summary["avg_sale_usd"],
            "avg_net_before_cog_usd": m_summary["avg_net_before_cog_usd"],
            "avg_fee_rate_pct": round((statistics.mean(m_rates) if m_rates else avg_fee_rate) * 100.0, 1),
            "median_days_to_sell": m_summary["median_days_to_sell"],
        })
    marketplaces.sort(key=lambda m: -m["sold_count"])

    return {
        "period_used": period_used,
        "requested_days": days,
        "sourced_orders_count": len(sourced_sold),
        "excluded_zero_cog_orders": excluded_zero,
        "excluded_unknown_cog_orders": excluded_unknown,
        "active_inventory_count": len(active_items),
        "avg_active_cog_usd": _round2(statistics.mean(active_cogs)) if active_cogs else None,
        "avg_sale_price_usd": overall["avg_sale_usd"],
        "median_sale_price_usd": overall["median_sale_usd"],
        "avg_net_before_cog_usd": avg_nbc,
        "avg_cog_usd": overall["avg_cog_usd"],
        "avg_profit_usd": overall["avg_profit_usd"],
        "avg_fee_rate_pct": round(avg_fee_rate * 100.0, 1),
        "median_days_to_sell": overall["median_days_to_sell"],
        "recommended_max_landed_per_pc_usd": recommended_max_landed,
        "categories": categories[:12],
        "top_brands": brands[:15],
        "marketplaces": marketplaces,
    }


def _days_listed(posted_at: str | None, now: datetime) -> int | None:
    if not posted_at:
        return None
    try:
        parsed = datetime.fromisoformat(posted_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return max(0, (now - parsed).days)


def _round_offer(amount: float) -> float:
    clamped = max(1.0, amount)
    return float(round(clamped)) if clamped >= 25.0 else round(clamped, 2)


def _build_offer_guidance(
    lot: SourcingLot,
    *,
    comp_nbc: float | None,
    roi_at_ask: float | None,
    now: datetime,
) -> dict[str, Any]:
    """Compute age- and margin-adjusted offer guidance for a wholesale lot."""
    days_listed = _days_listed(lot.posted_at, now)
    if comp_nbc is None or roi_at_ask is None or lot.price_cents <= 0 or lot.qty <= 0:
        return {
            "recommended_action": "unknown",
            "days_listed": days_listed,
            "suggested_offer_usd": None,
            "walk_away_offer_usd": None,
            "est_landed_at_offer_usd": None,
            "est_landed_per_pc_at_offer_usd": None,
            "projected_roi_at_offer_pct": None,
        }

    ask_usd = lot.price_cents / 100.0
    ship_usd = lot.est_shipping_cents / 100.0
    grade = (lot.grade or "").lower()
    card_fee_rate = supplier_card_fee_rate(lot.supplier)

    def landed_for(offer_usd: float) -> float:
        return (offer_usd + ship_usd) * (1.0 + card_fee_rate)

    def roi_for(offer_usd: float) -> float:
        landed = landed_for(offer_usd)
        if landed <= 0:
            return 0.0
        total_profit = comp_nbc * lot.qty - landed
        return (total_profit / landed) * 100.0

    if lot.supplier in FIXED_PRICE_SUPPLIERS:
        est_landed = landed_for(ask_usd)
        est_landed_per_pc = est_landed / lot.qty
        action = "buy_outright" if roi_at_ask >= WALK_AWAY_OFFER_ROI_PCT and grade in ("a", "b", "") else "pass"
        return {
            "recommended_action": action,
            "days_listed": days_listed,
            "suggested_offer_usd": None,
            "walk_away_offer_usd": round(ask_usd, 2) if action == "buy_outright" else None,
            "est_landed_at_offer_usd": round(est_landed, 2),
            "est_landed_per_pc_at_offer_usd": round(est_landed_per_pc, 2),
            "projected_roi_at_offer_pct": round(roi_at_ask, 1),
        }

    def offer_for_roi(target_roi_pct: float) -> float:
        max_landed = (comp_nbc * lot.qty) / (1.0 + target_roi_pct / 100.0)
        return max_landed / (1.0 + card_fee_rate) - ship_usd

    if days_listed is not None and days_listed < BUY_OUTRIGHT_MAX_DAYS_LISTED:
        polite_factor, floor_factor = 0.90, 0.85
    elif days_listed is not None and days_listed >= 30:
        polite_factor, floor_factor = 0.80, 0.65
    else:
        polite_factor, floor_factor = 0.85, 0.75

    polite_offer = ask_usd * polite_factor
    floor_offer = ask_usd * floor_factor

    if (
        roi_at_ask >= BUY_OUTRIGHT_MIN_ROI_PCT
        and days_listed is not None
        and days_listed < BUY_OUTRIGHT_MAX_DAYS_LISTED
        and grade in ("a", "b", "")
    ):
        suggested = min(ask_usd, _round_offer(polite_offer))
        walk_away = round(ask_usd, 2)
        action = "buy_outright"
    else:
        target_offer = offer_for_roi(TARGET_OFFER_ROI_PCT)
        raw_suggested = min(polite_offer, max(floor_offer, target_offer))
        suggested = min(ask_usd, _round_offer(raw_suggested))
        if roi_for(suggested) >= MIN_VIABLE_OFFER_ROI_PCT:
            action = "make_offer"
            walk_away_raw = min(ask_usd, max(suggested, offer_for_roi(WALK_AWAY_OFFER_ROI_PCT)))
            walk_away = min(round(ask_usd, 2), max(suggested, _round_offer(walk_away_raw)))
        else:
            action = "pass"
            walk_away = None

    est_landed = landed_for(suggested)
    est_landed_per_pc = est_landed / lot.qty
    roi_at_offer = roi_for(suggested)
    return {
        "recommended_action": action,
        "days_listed": days_listed,
        "suggested_offer_usd": round(suggested, 2),
        "walk_away_offer_usd": round(walk_away, 2) if walk_away is not None else None,
        "est_landed_at_offer_usd": round(est_landed, 2),
        "est_landed_per_pc_at_offer_usd": round(est_landed_per_pc, 2),
        "projected_roi_at_offer_pct": round(roi_at_offer, 1),
    }


def score_lot_for_profile(
    lot: SourcingLot,
    profile: dict[str, Any],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Project net profit, ROI, and offer guidance for a wholesale lot against a seller's sourcing profile."""
    stamp = now or datetime.now(UTC)
    bucket = _bucket_name(lot.category, lot.title)
    cat_map = {c["category"]: c for c in profile.get("categories", [])}
    comp = cat_map.get(bucket)
    comp_warning: str | None = None

    if comp and comp.get("sold_count", 0) >= MIN_CATEGORY_COMP_SAMPLE and comp.get("avg_net_before_cog_usd") is not None:
        comp_nbc = float(comp["avg_net_before_cog_usd"])
        comp_source = f"category:{bucket} (n={comp['sold_count']})"
        comp_median_days = comp.get("median_days_to_sell")
    elif profile.get("avg_net_before_cog_usd") is not None:
        comp_nbc = float(profile["avg_net_before_cog_usd"])
        comp_source = f"store_sourced_overall (n={profile.get('sourced_orders_count', 0)})"
        comp_median_days = profile.get("median_days_to_sell")
        bucket_sold = int(comp.get("sold_count", 0)) if comp else 0
        if bucket == "other":
            comp_warning = "Lot is mixed/other category; projection uses the store-wide average."
        elif bucket_sold > 0:
            comp_warning = (
                f"Category '{bucket}' has only {bucket_sold} sourced sales "
                f"(minimum {MIN_CATEGORY_COMP_SAMPLE}); projection uses the store-wide average."
            )
        else:
            comp_warning = (
                f"No sourced category comp for '{bucket}'; projection uses the store-wide average."
            )
    else:
        return {
            "matched_bucket": bucket,
            "comp_source": "insufficient_history",
            "comp_warning": "Not enough sourced sales history for a comp yet.",
            "comp_net_before_cog_per_pc_usd": None,
            "projected_profit_per_pc_usd": None,
            "projected_total_profit_usd": None,
            "projected_roi_pct": None,
            "comp_median_days_to_sell": None,
            "fit_tier": "unknown",
            "offer_guidance": _build_offer_guidance(lot, comp_nbc=None, roi_at_ask=None, now=stamp),
        }

    landed_per_pc = lot.est_landed_per_pc_cents / 100.0
    landed_total = lot.est_landed_cents / 100.0
    profit_per_pc = comp_nbc - landed_per_pc
    total_profit = profit_per_pc * lot.qty
    roi_pct = (total_profit / landed_total * 100.0) if landed_total > 0 else 0.0

    grade = (lot.grade or "").lower()
    if roi_pct >= 60.0 and grade in ("a", "b", ""):
        fit_tier = "strong"
    elif roi_pct >= 25.0:
        fit_tier = "moderate"
    else:
        fit_tier = "tight"

    return {
        "matched_bucket": bucket,
        "comp_source": comp_source,
        "comp_warning": comp_warning,
        "comp_net_before_cog_per_pc_usd": round(comp_nbc, 2),
        "projected_profit_per_pc_usd": round(profit_per_pc, 2),
        "projected_total_profit_usd": round(total_profit, 2),
        "projected_roi_pct": round(roi_pct, 1),
        "comp_median_days_to_sell": comp_median_days,
        "fit_tier": fit_tier,
        "offer_guidance": _build_offer_guidance(lot, comp_nbc=comp_nbc, roi_at_ask=roi_pct, now=stamp),
    }


def search_sourcing_lots(
    db: Session,
    *,
    supplier: str = SUPPLIER_ALL,
    max_landed_per_pc: float | None = None,
    max_total: float | None = None,
    min_qty: int | None = None,
    grades: list[str] | None = None,
    category: str | None = None,
    query: str | None = None,
    new_since_hours: int | None = None,
    range_days: int = DEFAULT_PROFILE_DAYS,
    limit: int = 15,
) -> dict[str, Any]:
    """Filter active synced wholesale lots and rank them against the seller's store profile."""
    sup = supplier.strip().lower()
    valid_suppliers = (SUPPLIER_ALL, *KNOWN_SUPPLIERS)
    if sup not in valid_suppliers:
        raise ValueError(f"supplier must be one of: {', '.join(valid_suppliers)}.")

    supplier_clause = (
        SourcingLot.supplier.in_(KNOWN_SUPPLIERS) if sup == SUPPLIER_ALL else (SourcingLot.supplier == sup)
    )
    stmt = select(SourcingLot).where(supplier_clause, SourcingLot.status == "active")
    if max_landed_per_pc is not None:
        stmt = stmt.where(SourcingLot.est_landed_per_pc_cents <= round(max_landed_per_pc * 100))
    if max_total is not None:
        stmt = stmt.where(SourcingLot.est_landed_cents <= round(max_total * 100))
    if min_qty is not None:
        stmt = stmt.where(SourcingLot.qty >= min_qty)
    if grades:
        clean_grades = [g.strip().lower() for g in grades if g.strip()]
        if clean_grades:
            stmt = stmt.where(SourcingLot.grade.in_(clean_grades))
    if new_since_hours is not None and new_since_hours > 0:
        since = datetime.now(UTC) - timedelta(hours=new_since_hours)
        stmt = stmt.where(SourcingLot.first_seen_at >= since)

    lots = list(db.scalars(stmt).all())
    total_active = db.scalar(
        select(func.count(SourcingLot.id)).where(supplier_clause, SourcingLot.status == "active")
    ) or 0
    last_synced = db.scalar(
        select(func.max(SourcingLot.last_seen_at)).where(supplier_clause)
    )

    cat_filter = category.strip().lower() if category else None
    query_filter = query.strip().lower() if query else None
    if cat_filter or query_filter:
        filtered: list[SourcingLot] = []
        for lot in lots:
            if cat_filter and cat_filter not in lot.category.lower() and _bucket_name(lot.category, lot.title) != cat_filter:
                continue
            if query_filter and query_filter not in f"{lot.title} {lot.description} {lot.category} {lot.seller_handle}".lower():
                continue
            filtered.append(lot)
        lots = filtered

    profile = build_sourcing_profile(db, range_days=range_days)
    scored: list[dict[str, Any]] = []
    for lot in lots:
        score = score_lot_for_profile(lot, profile)
        scored.append({**lot.to_summary(), "projection": score})

    grade_rank = {"a": 0, "b": 1, "c": 2, "": 3}
    scored.sort(
        key=lambda item: (
            -(item["projection"]["projected_roi_pct"] if item["projection"]["projected_roi_pct"] is not None else -9999.0),
            item["est_landed_per_pc_usd"],
            grade_rank.get(item["grade"].lower(), 3),
            -item["saves"],
        )
    )

    return {
        "supplier": sup,
        "total_active_lots": int(total_active),
        "matched_count": len(scored),
        "last_synced_at": last_synced.isoformat() if last_synced else None,
        "seller_baseline": {
            "period_used": profile["period_used"],
            "sourced_orders_count": profile["sourced_orders_count"],
            "avg_sale_price_usd": profile["avg_sale_price_usd"],
            "avg_net_before_cog_usd": profile["avg_net_before_cog_usd"],
            "recommended_max_landed_per_pc_usd": profile["recommended_max_landed_per_pc_usd"],
        },
        "lots": scored[:limit],
    }


def find_sourcing_lot(db: Session, lot_id: str) -> SourcingLot | None:
    """Look up a synced sourcing lot by full ID (``supplier:external_id``) or ``external_id``."""
    clean_id = lot_id.strip()
    if not clean_id:
        return None
    return db.scalar(
        select(SourcingLot).where(
            (SourcingLot.id == clean_id) | (SourcingLot.external_id == clean_id)
        ).limit(1)
    )


def get_sourcing_lot(
    db: Session,
    lot_id: str,
    *,
    range_days: int = DEFAULT_PROFILE_DAYS,
) -> dict[str, Any] | None:
    """Return full details, media URLs, and store-matched projection for one lot."""
    lot = find_sourcing_lot(db, lot_id)
    if lot is None:
        return None
    profile = build_sourcing_profile(db, range_days=range_days)
    return {
        **lot.to_summary(),
        "description": lot.description,
        "images": list(lot.images_json or []),
        "videos": list(lot.videos_json or []),
        "projection": score_lot_for_profile(lot, profile),
    }
