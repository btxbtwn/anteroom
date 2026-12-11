"""Read-only MCP tools for wholesale sourcing comps and synced supplier lots.

All tools here are read-only and never contact marketplaces:
- ``get_sourcing_profile`` computes the seller's sourced (``COG > 0``) sales
  baseline from Anteroom's analytics rows, excluding ``$0`` personal-closet or
  friend sales that would otherwise inflate wholesale profit projections.
- ``search_sourcing_lots`` and ``get_sourcing_lot`` read the shared, background-
  synced supplier catalog (starting with PaperCrane Wholesale) and score each
  lot against the seller's sourcing profile.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from anteroom.services import sourcing
from anteroom.services.mcp_schema import prop, tool_def
from anteroom.services.sourcing_catalog import KNOWN_SUPPLIERS

TOOLS: list[dict[str, Any]] = [
    tool_def(
        "get_sourcing_profile",
        "Get sourcing profile",
        "Read the seller's sourced-inventory (COG > 0) performance baseline for evaluating "
        "wholesale boxes: average/median sale price, net before COG, average marketplace fee rate, "
        "median days to sell, recommended max landed cost per piece, and top categories/brands. "
        "Automatically excludes $0 COG personal-closet/friend sales so comps are not inflated. "
        "Read-only.",
        {
            "range_days": prop(
                "integer",
                "Lookback window in days (default 90, falls back to all-time if fewer than 5 sourced sales).",
                minimum=7,
                maximum=sourcing.MAX_PROFILE_DAYS,
                default=sourcing.DEFAULT_PROFILE_DAYS,
            ),
        },
    ),
    tool_def(
        "search_sourcing_lots",
        "Search wholesale sourcing lots",
        "Search active wholesale bundles synced from supported open suppliers (PaperCrane Wholesale "
        "and Raghouse), pre-scored and ranked by projected ROI against this seller's COG > 0 Anteroom "
        "sales profile, with age- and margin-adjusted offer guidance (buy outright vs. target offer "
        "and walk-away ceiling; fixed-price buy/pass for Raghouse). Filter by supplier, max landed "
        "$/pc, max total landed cost, grade, category, keyword, or newly-seen drops. Follow up on "
        "top picks with get_sourcing_lot to inspect their photos and videos before recommending a buy. "
        "Read-only.",
        {
            "supplier": prop(
                "string",
                "Wholesale supplier catalog to search ('all', 'papercrane', or 'raghouse').",
                enum=[sourcing.SUPPLIER_ALL, *KNOWN_SUPPLIERS],
                default=sourcing.SUPPLIER_ALL,
            ),
            "max_landed_per_pc": prop("number", "Maximum estimated landed cost per piece in USD.", minimum=0.5),
            "max_total": prop("number", "Maximum estimated total landed cost in USD.", minimum=1.0),
            "min_qty": prop("integer", "Minimum piece count in the bundle.", minimum=1),
            "grades": prop(
                "array",
                "Condition grades to include (e.g. ['a', 'b']).",
                items=prop("string", enum=["a", "b", "c"]),
                max_items=3,
            ),
            "category": prop(
                "string",
                "Filter by supplier category or normalized bucket (e.g. Outerwear, Tops, sweaters, flannels).",
                max_length=80,
            ),
            "query": prop("string", "Optional keyword search across title, description, category, and seller.", max_length=120),
            "new_since_hours": prop(
                "integer",
                "Only lots first seen within the last N hours (for checking new drops).",
                minimum=1,
                maximum=720,
            ),
            "range_days": prop(
                "integer",
                "Lookback window in days for the seller's COG > 0 scoring profile (default 90).",
                minimum=7,
                maximum=sourcing.MAX_PROFILE_DAYS,
                default=sourcing.DEFAULT_PROFILE_DAYS,
            ),
            "limit": prop("integer", minimum=1, maximum=50, default=15),
        },
    ),
    tool_def(
        "get_sourcing_lot",
        "Get wholesale sourcing lot details",
        "Inspect one synced wholesale lot's full description, landed-cost breakdown, store-matched "
        "profit projection with offer guidance (buy outright vs. target offer and walk-away max), "
        "and direct photo/video URLs so you can visually audit condition and brand mix before "
        "recommending a purchase. Read-only.",
        {
            "lot_id": prop(
                "string",
                "Lot ID (e.g. 'papercrane:<uuid>' or 'raghouse:<id>') or supplier external ID from search_sourcing_lots.",
                max_length=128,
            ),
            "range_days": prop(
                "integer",
                "Lookback window in days for the seller's COG > 0 scoring profile (default 90).",
                minimum=7,
                maximum=sourcing.MAX_PROFILE_DAYS,
                default=sourcing.DEFAULT_PROFILE_DAYS,
            ),
        },
        required=["lot_id"],
    ),
]

PERMISSIONS: dict[str, tuple[str, str]] = {tool["name"]: ("analytics", "read") for tool in TOOLS}


def _opt_float(args: dict[str, Any], key: str, *, minimum: float | None = None) -> float | None:
    raw = args.get(key)
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"{key} must be a number.")
    value = float(raw)
    if minimum is not None and value < minimum:
        raise ValueError(f"{key} must be at least {minimum}.")
    return value


def _opt_int(args: dict[str, Any], key: str, *, minimum: int, maximum: int, default: int | None = None) -> int | None:
    raw = args.get(key)
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"{key} must be an integer.")
    if raw < minimum or raw > maximum:
        raise ValueError(f"{key} must be between {minimum} and {maximum}.")
    return raw


def _tool_get_sourcing_profile(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    range_days = _opt_int(
        args, "range_days", minimum=7, maximum=sourcing.MAX_PROFILE_DAYS, default=sourcing.DEFAULT_PROFILE_DAYS
    )
    assert range_days is not None
    return sourcing.build_sourcing_profile(db, range_days=range_days)


def _tool_search_sourcing_lots(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    supplier = str(args.get("supplier") or sourcing.SUPPLIER_ALL).strip().lower()
    max_landed_per_pc = _opt_float(args, "max_landed_per_pc", minimum=0.5)
    max_total = _opt_float(args, "max_total", minimum=1.0)
    min_qty = _opt_int(args, "min_qty", minimum=1, maximum=10_000)
    new_since_hours = _opt_int(args, "new_since_hours", minimum=1, maximum=720)
    range_days = _opt_int(
        args, "range_days", minimum=7, maximum=sourcing.MAX_PROFILE_DAYS, default=sourcing.DEFAULT_PROFILE_DAYS
    )
    limit = _opt_int(args, "limit", minimum=1, maximum=50, default=15)
    assert range_days is not None and limit is not None

    raw_grades = args.get("grades")
    grades: list[str] | None = None
    if raw_grades is not None:
        if not isinstance(raw_grades, list) or not all(isinstance(g, str) for g in raw_grades):
            raise ValueError("grades must be an array of strings (e.g. ['a', 'b']).")
        grades = raw_grades

    category = str(args.get("category") or "").strip() or None
    query = str(args.get("query") or "").strip() or None

    return sourcing.search_sourcing_lots(
        db,
        supplier=supplier,
        max_landed_per_pc=max_landed_per_pc,
        max_total=max_total,
        min_qty=min_qty,
        grades=grades,
        category=category,
        query=query,
        new_since_hours=new_since_hours,
        range_days=range_days,
        limit=limit,
    )


def _tool_get_sourcing_lot(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    lot_id = str(args.get("lot_id") or "").strip()
    if not lot_id:
        raise ValueError("lot_id is required.")
    range_days = _opt_int(
        args, "range_days", minimum=7, maximum=sourcing.MAX_PROFILE_DAYS, default=sourcing.DEFAULT_PROFILE_DAYS
    )
    assert range_days is not None
    result = sourcing.get_sourcing_lot(db, lot_id, range_days=range_days)
    if result is None:
        raise ValueError(f"Sourcing lot not found: {lot_id}")
    return result


HANDLERS = {
    "get_sourcing_profile": _tool_get_sourcing_profile,
    "search_sourcing_lots": _tool_search_sourcing_lots,
    "get_sourcing_lot": _tool_get_sourcing_lot,
}
