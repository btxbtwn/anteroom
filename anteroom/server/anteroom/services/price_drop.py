"""Price-only markdown for aging listings.

Keeps title, description, and categories. Suggests a cut from live sold comps
and prior ``price_drop`` revisions, then applies a confirmed whole-dollar price.
"""

from __future__ import annotations

import copy
import math
import re
import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta, UTC
from typing import Any

from anteroom.models.listing import ListingRevision
from anteroom.services.brave_search import item_fields
from anteroom.services.comp_research import comps_search_available
from anteroom.services.sold_comps import (
    MIN_CONFIDENT_COMPS,
    SoldCompsReport,
    extract_price,
    format_price,
    live_ceiling,
    parse_sold_comps,
    trim_outliers,
)

PRICE_DROP_SOURCE = "price_drop"
PRICE_RESTART_SOURCE = "price_restart"
DEFAULT_PERCENT = 10
# The step once this listing has already been cut: smaller than the default.
REPEAT_PERCENT = 5
RECENT_DROP_DAYS = 7
PERCENT_OPTIONS = (10, 15, 20)
_RANGE_RE = re.compile(
    r"\$\s*(\d{1,4}(?:\.\d{1,2})?)\s*(?:[-–—]|to)\s*\$?\s*(\d{1,4}(?:\.\d{1,2})?)",
    re.I,
)


@dataclass(frozen=True)
class PriceDropEvent:
    from_price: float
    to_price: float
    percent: float
    created_at: datetime | None
    revision_id: str


def listing_price(listing: dict | None) -> float | None:
    if not isinstance(listing, dict):
        return None
    raw = listing.get("price")
    if isinstance(raw, (int, float)):
        amount = float(raw)
    else:
        amount = extract_price(str(raw or ""))
        if amount is None:
            try:
                amount = float(str(raw or "").replace("$", "").replace(",", "").strip())
            except (TypeError, ValueError):
                return None
    if amount <= 0:
        return None
    return amount


def whole_dollars(amount: float) -> int:
    return max(1, int(round(amount)))


def floor_dollars(amount: float) -> int:
    """Whole dollars, rounded down."""
    return max(1, int(math.floor(amount)))


def price_after_percent(current: float, percent: float) -> int:
    """The price a stated cut lands on, rounded down.

    Rounding to the nearest dollar can deliver less than the label promises —
    10% off $14 is $12.60, and $13 is only a 7% cut. Rounding down keeps a
    stated percent honest: the buyer-facing price never moves less than asked.
    """
    return floor_dollars(current * (1.0 - percent / 100.0))


def effective_percent(current: float, price: float) -> float:
    """The cut a whole-dollar price actually delivers, to one decimal."""
    if current <= 0:
        return 0.0
    return round((1.0 - price / current) * 100.0, 1)


def drop_options(
    current: float,
    percents: tuple[int, ...] = PERCENT_OPTIONS,
    *,
    floor: float | None = None,
) -> list[dict[str, Any]]:
    """Distinct prices to offer, each labelled with the cut it really makes.

    Whole dollars cannot land on an exact percentage of a small price — 10% and
    15% off $14 are $12.60 and $11.90, which floor to $12 and $11 — so the
    target percent is a poor label and two targets can collide on one price.
    Offering the prices themselves, each with its own effective percent, keeps
    the chips honest and free of duplicates.
    """
    min_price = max(1, int(math.ceil(floor))) if floor is not None and floor > 0 else 1
    options: dict[int, dict[str, Any]] = {}
    for percent in percents:
        price = max(min_price, price_after_percent(current, percent))
        if price >= current or price in options:
            continue
        options[price] = {
            "price": price,
            "percent": percent,
            "effective_percent": effective_percent(current, price),
        }
    return sorted(options.values(), key=lambda option: -option["price"])


def fields_from_listing(listing: dict | None) -> dict[str, str]:
    """Build a sold-comps search identity from the current listing JSON."""
    if not isinstance(listing, dict):
        return {}
    evidence: dict[str, Any] = {}
    brand = str(listing.get("brand") or "").strip()
    if brand:
        evidence["brand"] = brand
    path = listing.get("category_path")
    if isinstance(path, list):
        path = " > ".join(str(part).strip() for part in path if str(part).strip())
    leaf = str(path or "").split(">")[-1].strip()
    if leaf:
        evidence["category"] = leaf
    size = listing.get("size")
    if size is None and isinstance(listing.get("ebay_specifics"), dict):
        size = listing["ebay_specifics"].get("size")
    size_text = str(size or "").strip()
    if size_text:
        evidence["size"] = size_text
    color = listing.get("primaryColor") or listing.get("primary_color") or listing.get("color")
    color_text = str(color or "").strip()
    if color_text:
        evidence["color"] = color_text
    return item_fields(None, evidence)


def first_listed_price(revisions: list[ListingRevision]) -> float | None:
    """Oldest recorded price on this listing (seed for cumulative drop)."""
    first: float | None = None
    for revision in reversed(revisions):
        amount = listing_price(revision.listing_json if isinstance(revision.listing_json, dict) else None)
        if amount is not None:
            first = amount
            break
    return first


def price_drop_history(revisions: list[ListingRevision]) -> list[PriceDropEvent]:
    """Prior Drop-price applies, newest first."""
    by_id = {revision.id: revision for revision in revisions}
    # Newest-first input; walk oldest→newest so parent lookup can fall back.
    chronological = list(reversed(revisions))
    previous: ListingRevision | None = None
    events: list[PriceDropEvent] = []
    for revision in chronological:
        if revision.source != PRICE_DROP_SOURCE:
            previous = revision
            continue
        to_price = listing_price(revision.listing_json if isinstance(revision.listing_json, dict) else None)
        parent = by_id.get(revision.parent_revision_id) if revision.parent_revision_id else None
        from_listing = parent.listing_json if parent and isinstance(parent.listing_json, dict) else None
        if from_listing is None and previous is not None:
            from_listing = previous.listing_json if isinstance(previous.listing_json, dict) else None
        from_price = listing_price(from_listing)
        previous = revision
        if to_price is None or from_price is None or to_price >= from_price:
            continue
        percent = round((1.0 - to_price / from_price) * 100.0, 1)
        events.append(
            PriceDropEvent(
                from_price=from_price,
                to_price=to_price,
                percent=percent,
                created_at=revision.created_at,
                revision_id=revision.id,
            )
        )
    events.reverse()
    return events


def suggest_percent(history: list[PriceDropEvent], *, now: datetime | None = None) -> tuple[int, str]:
    """History-aware default percent and a short reason for the dialog."""
    clock = now or datetime.now(UTC)
    if history:
        latest = history[0]
        created = latest.created_at
        if created is not None:
            if created.tzinfo is None:
                created = created.replace(tzinfo=UTC)
            if clock - created <= timedelta(days=RECENT_DROP_DAYS):
                return REPEAT_PERCENT, "Recent drop within 7 days — suggesting a smaller cut."
        if len(history) >= 3:
            return REPEAT_PERCENT, "Several prior drops — suggesting a small step."
        if len(history) >= 2:
            return REPEAT_PERCENT, "Already dropped twice — suggesting a smaller cut."
    # No percentage in the reason: whole dollars rarely land on the target, so
    # a stated percent would contradict the effective one shown beside it.
    return DEFAULT_PERCENT, "Standard markdown."


def market_midpoint(report: SoldCompsReport | None) -> float | None:
    """Median of the sold listings, or a stated range when the search itemized none.

    Fewer than MIN_CONFIDENT_COMPS listings is one or two sales, not a market:
    the median is that sale, so the drop falls back to the history-aware percent.
    Wild prices are dropped first — see trim_outliers.
    """
    if report is None:
        return None
    prices = [comp.price for comp in report.comps if comp.price > 0]
    if prices:
        if len(prices) < MIN_CONFIDENT_COMPS:
            return None
        return float(statistics.median(trim_outliers(prices)))
    match = _RANGE_RE.search(report.market or "")
    if not match:
        match = _RANGE_RE.search(report.note or "")
    if match:
        lo, hi = float(match.group(1)), float(match.group(2))
        return (lo + hi) / 2.0
    single = extract_price(report.market or "")
    return single


def comps_formula_price(comps_text: str | None) -> tuple[float | None, int | None, SoldCompsReport | None]:
    """Market midpoint and listing target: market × 1.35, capped at the live asking median."""
    report = parse_sold_comps(comps_text)
    market = market_midpoint(report)
    targets = [whole_dollars(market * 1.35)] if market is not None else []
    ceiling = live_ceiling(report)
    if ceiling is not None:
        targets.append(floor_dollars(ceiling))
    return market, min(targets) if targets else None, report


def apply_price_to_listing(listing: dict, new_price: float) -> dict:
    """Copy listing with the new price. Poshmark original price stays 0."""
    from anteroom.services.seller_overrides import price_for
    from anteroom.services.vendoo_marketplace_fields import clear_stale_ebay_best_offer_thresholds

    # _native_forms is read-only here; avoid deep-copying large form blobs on every price change.
    updated = {
        key: (value if key == "_native_forms" else copy.deepcopy(value))
        for key, value in listing.items()
    }
    target = whole_dollars(new_price)
    updated["price"] = target
    specifics = updated.get("poshmark_specifics")
    if not isinstance(specifics, dict):
        specifics = {}
        updated["poshmark_specifics"] = specifics
    specifics["originalPrice"] = 0
    ebay_price = price_for(updated, "ebay")
    clear_stale_ebay_best_offer_thresholds(updated, target if ebay_price is None else ebay_price)
    return updated


def event_payload(event: PriceDropEvent) -> dict[str, Any]:
    created = event.created_at
    if created is not None and created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return {
        "from_price": event.from_price,
        "to_price": event.to_price,
        "percent": event.percent,
        "created_at": created.isoformat() if created else "",
        "revision_id": event.revision_id,
    }


def build_preview(
    listing: dict,
    revisions: list[ListingRevision],
    *,
    comps_text: str = "",
    sold_outcomes: list[Any] | None = None,
    age_days: int | None = None,
    price_floor_restart: dict[str, Any] | None = None,
) -> dict[str, Any]:
    current = listing_price(listing)
    if current is None:
        raise ValueError("Listing has no price to drop")

    history = price_drop_history(revisions)
    first_price = first_listed_price(revisions) or current
    restart_info: dict[str, Any] | None = None
    floor_min: int | None = None
    pricing_base = current
    if price_floor_restart and float(price_floor_restart.get("floor") or 0) > 0:
        raw_floor = round(float(price_floor_restart["floor"]), 2)
        floor_min = max(1, int(math.ceil(raw_floor)))
        restart_base = max(
            float(price_floor_restart.get("base_price") or 0),
            first_price,
            current,
        )
        pricing_base = restart_base
        first_price = max(first_price, restart_base)
        restart_info = {
            "floor": raw_floor,
            "base_price": round(restart_base, 2),
            "marketplaces": list(price_floor_restart.get("marketplaces") or []),
        }

    def _respect_floor(amount: int) -> int:
        return max(floor_min, amount) if floor_min is not None else amount

    suggested_percent, reason = suggest_percent(history)
    prices_by_percent = {
        str(percent): _respect_floor(price_after_percent(pricing_base, percent))
        for percent in PERCENT_OPTIONS
    }
    # History may suggest 5%, which is not a chip — still include its target.
    if str(suggested_percent) not in prices_by_percent:
        prices_by_percent[str(suggested_percent)] = _respect_floor(
            price_after_percent(pricing_base, suggested_percent)
        )

    comps_available = comps_search_available()
    market, comps_target, report = comps_formula_price(comps_text)

    suggested_price = _respect_floor(price_after_percent(pricing_base, suggested_percent))
    suggested_mode = "percent"
    # The seller's own closed sales outrank a round percentage: they know what
    # this category actually sells for and how long it takes.
    cohort = None
    if sold_outcomes:
        from anteroom.services.sell_through import history_suggestion, pick_cohort

        cohort = pick_cohort(
            sold_outcomes,
            category=listing.get("category_path") or "",
            brand=str(listing.get("brand") or ""),
        )
        grounded = history_suggestion(
            cohort,
            current_price=pricing_base,
            first_price=pricing_base if restart_info else first_price,
            age_days=age_days,
        )
        if grounded:
            suggested_price = _respect_floor(grounded[0])
            reason = grounded[1]
            suggested_mode = "sell_through"
    # Prefer comps only when they ask for a deeper cut than the suggestion in
    # hand — comparing against the percentage alone let a comps target *raise*
    # a lower price the seller's own sales had already argued for.
    if comps_target is not None and comps_target < pricing_base:
        effective_comps = _respect_floor(comps_target)
        if effective_comps <= suggested_price:
            suggested_price = effective_comps
            suggested_mode = "comps"
            # The default-percent reason described a price comps just replaced, so
            # only a history-derived reason is worth keeping in front of this one.
            prefix = f"{reason} " if history and not restart_info else ""
            ceiling = live_ceiling(report)
            if restart_info is not None and floor_min is not None and comps_target < floor_min:
                comps_reason = (
                    f"Live comps target ${comps_target} is below your {format_price(restart_info['floor'])} "
                    f"price floor — holding at ${floor_min}."
                )
            elif ceiling is not None and comps_target == floor_dollars(ceiling):
                comps_reason = (
                    f"Similar listings for sale ask a median of {format_price(ceiling)} — "
                    f"suggesting ${comps_target} to match them."
                )
            else:
                comps_reason = (
                    f"Live comps target ${comps_target} (market × 1.35) — using that as the suggestion."
                )
            reason = f"{prefix}{comps_reason}"
    # The standard step is what is left when nothing else spoke: say which
    # source went quiet, since "standard" alone reads as an unexplained number.
    if suggested_mode == "percent" and not history:
        why = (
            "Not enough of your sales to price from"
            if cohort is None
            else "Your sales do not ask for a cut yet"
        )
        reason = f"{why} — {reason[0].lower()}{reason[1:]}"
    if restart_info is not None:
        floor_label = format_price(restart_info["floor"])
        if pricing_base > current:
            base_label = format_price(pricing_base)
            reason = f"At {floor_label} price floor — restarting from {base_label}. {reason}"
        else:
            reason = f"At {floor_label} price floor — keeping at least {floor_label}. {reason}"

    offered = tuple(dict.fromkeys((*PERCENT_OPTIONS, suggested_percent)))
    sell_through = (
        {
            "scope": cohort.scope,
            "label": cohort.label,
            "count": cohort.count,
            "median_discount_percent": (
                round(cohort.median_discount * 100, 1)
                if cohort.median_discount is not None
                else None
            ),
            "discount_count": cohort.discount_count,
            "median_days": round(cohort.median_days) if cohort.median_days is not None else None,
        }
        if cohort is not None
        else None
    )
    return {
        "current_price": current,
        "drop_options": drop_options(pricing_base, offered, floor=floor_min),
        "sell_through": sell_through,
        "age_days": age_days,
        "suggested_effective_percent": effective_percent(pricing_base, suggested_price),
        "first_price": first_price,
        "suggested_percent": suggested_percent,
        "suggested_price": suggested_price,
        "suggested_mode": suggested_mode,
        "suggested_reason": reason,
        "percent_options": list(PERCENT_OPTIONS),
        "prices_by_percent": prices_by_percent,
        "price_floor_restart": restart_info,
        "comps": {
            "available": comps_available,
            "text": comps_text,
            "market": (report.market if report else "") or "",
            "market_midpoint": market,
            "target_price": comps_target,
            "source": (report.source if report else "") or "",
            "query": (report.query if report else "") or "",
        },
        "history": [event_payload(event) for event in history],
    }
