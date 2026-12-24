"""Read-only MCP tools for wholesale sourcing comps and synced supplier lots.

All tools here are read-only and never contact marketplaces:
- ``get_sourcing_profile`` computes the seller's sourced (``COG > 0``) sales
  baseline from Anteroom's analytics rows, excluding ``$0`` personal-closet or
  friend sales that would otherwise inflate wholesale profit projections.
- ``search_sourcing_lots`` and ``get_sourcing_lot`` read the shared, background-
  synced supplier catalog (PaperCrane Wholesale, Raghouse, Thrift Vintage Fashion)
  and score each lot against the seller's sourcing profile.
- ``get_sourcing_lot_photos`` fetches a synced lot's stored photos (and
  optionally sampled video keyframes) after the DB session closes and returns
  them as resized MCP image content blocks.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy.orm import Session

from anteroom.services import sourcing, sourcing_media
from anteroom.services.mcp_schema import prop, tool_def
from anteroom.services.sourcing_catalog import KNOWN_SUPPLIERS

log = logging.getLogger(__name__)

_MEDIA_PLACEHOLDER = "_anteroom_sourcing_lot_media"
VIDEO_CALL_DEADLINE_SECONDS = 45.0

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
        "Search active wholesale bundles (PaperCrane, Raghouse, Thrift Vintage) ranked by ROI "
        "against the seller's sourced-sales profile, with offer guidance. Filter by supplier, "
        "landed $/pc, total cost, grade, category, keyword, or new drops. Use get_sourcing_lot "
        "for details and get_sourcing_lot_photos to audit photos. See projection.comp_warning "
        "for store-wide comps. Read-only.",
        {
            "supplier": prop(
                "string",
                "Wholesale supplier catalog to search ('all', 'papercrane', 'raghouse', or 'thriftvintage').",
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
        "and photo/video URLs. projection.comp_warning flags store-wide comp fallbacks. Call "
        "get_sourcing_lot_photos to visually audit condition and brand mix directly as images. "
        "Read-only.",
        {
            "lot_id": prop(
                "string",
                "Lot ID (e.g. 'papercrane:<uuid>', 'raghouse:<id>', or 'thriftvintage:<id>') "
                "or supplier external ID from search_sourcing_lots.",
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
    tool_def(
        "get_sourcing_lot_photos",
        "View sourcing lot photos",
        "Fetch a synced wholesale sourcing lot's photos—and optionally sampled video keyframes—as "
        "resized images to visually audit condition, brands, and piece mix. Pass photo_indices or "
        "max_photos to bound payload size, and include_video_frames=true to sample walkthrough "
        "videos. Read-only.",
        {
            "lot_id": prop(
                "string",
                "Lot ID (e.g. 'papercrane:<uuid>', 'raghouse:<id>', or 'thriftvintage:<id>') "
                "or supplier external ID from search_sourcing_lots.",
                max_length=128,
            ),
            "photo_indices": prop(
                "array",
                "Optional 0-based indices into the lot's images list to fetch. Default: first max_photos images.",
                items=prop("integer", minimum=0),
                min_items=1,
                max_items=sourcing_media.MAX_LOT_PHOTOS,
            ),
            "max_photos": prop(
                "integer",
                "Maximum lot photos to return (default 8, max 20; 0 allowed only with include_video_frames=true).",
                minimum=0,
                maximum=sourcing_media.MAX_LOT_PHOTOS,
                default=sourcing_media.DEFAULT_MAX_PHOTOS,
            ),
            "max_side": prop(
                "integer",
                "Longest side of each returned image in pixels (default 1024, range 256-1600).",
                minimum=sourcing_media.MIN_PHOTO_SIDE,
                maximum=sourcing_media.MAX_PHOTO_SIDE,
                default=sourcing_media.DEFAULT_PHOTO_SIDE,
            ),
            "include_video_frames": prop(
                "boolean",
                "If true and the lot has walkthrough videos, extract evenly spaced keyframes when ffmpeg is available.",
                default=False,
            ),
            "video_frame_count": prop(
                "integer",
                "Maximum video keyframes to extract when include_video_frames is true (default 4, max 6).",
                minimum=1,
                maximum=sourcing_media.MAX_VIDEO_FRAME_COUNT,
                default=sourcing_media.DEFAULT_VIDEO_FRAME_COUNT,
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


def _opt_bool(args: dict[str, Any], key: str, *, default: bool = False) -> bool:
    raw = args.get(key)
    if raw is None:
        return default
    if not isinstance(raw, bool):
        raise ValueError(f"{key} must be true or false.")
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


def _tool_get_sourcing_lot_photos(db: Session, args: dict[str, Any], **_kw: Any) -> dict[str, Any]:
    lot_id = str(args.get("lot_id") or "").strip()
    if not lot_id:
        raise ValueError("lot_id is required.")
    lot = sourcing.find_sourcing_lot(db, lot_id)
    if lot is None:
        raise ValueError(f"Sourcing lot not found: {lot_id}")

    max_side = _opt_int(
        args,
        "max_side",
        minimum=sourcing_media.MIN_PHOTO_SIDE,
        maximum=sourcing_media.MAX_PHOTO_SIDE,
        default=sourcing_media.DEFAULT_PHOTO_SIDE,
    )
    max_photos = _opt_int(
        args,
        "max_photos",
        minimum=0,
        maximum=sourcing_media.MAX_LOT_PHOTOS,
        default=sourcing_media.DEFAULT_MAX_PHOTOS,
    )
    include_video_frames = _opt_bool(args, "include_video_frames", default=False)
    video_frame_count = _opt_int(
        args,
        "video_frame_count",
        minimum=1,
        maximum=sourcing_media.MAX_VIDEO_FRAME_COUNT,
        default=sourcing_media.DEFAULT_VIDEO_FRAME_COUNT,
    )
    assert max_side is not None and max_photos is not None and video_frame_count is not None

    if max_photos == 0 and not include_video_frames:
        raise ValueError("max_photos must be at least 1 unless include_video_frames is true.")

    images = [str(u) for u in (lot.images_json or []) if isinstance(u, str) and u.strip()]
    videos = [str(u) for u in (lot.videos_json or []) if isinstance(u, str) and u.strip()]

    raw_indices = args.get("photo_indices")
    if raw_indices is not None:
        if (
            not isinstance(raw_indices, list)
            or not raw_indices
            or len(raw_indices) > sourcing_media.MAX_LOT_PHOTOS
            or any(isinstance(i, bool) or not isinstance(i, int) or i < 0 for i in raw_indices)
        ):
            raise ValueError(
                f"photo_indices must be a list of 1 to {sourcing_media.MAX_LOT_PHOTOS} non-negative integers."
            )
        if not images:
            raise ValueError(f"Sourcing lot {lot.id} has no stored photos.")
        deduped = list(dict.fromkeys(raw_indices))
        out_of_range = [i for i in deduped if i >= len(images)]
        if out_of_range:
            raise ValueError(
                f"photo_indices out of range: {out_of_range} (lot has {len(images)} photos, valid indices 0..{len(images) - 1})."
            )
        selected_indices = deduped[:max_photos]
        skipped_indices = deduped[max_photos:]
    else:
        selected_indices = list(range(min(len(images), max_photos)))
        skipped_indices = list(range(len(selected_indices), len(images)))

    spec: dict[str, Any] = {
        "lot_id": lot.id,
        "supplier": lot.supplier,
        "external_id": lot.external_id,
        "title": lot.title,
        "url": lot.url,
        "total_photos": len(images),
        "total_videos": len(videos),
        "selected_photos": [(idx, images[idx]) for idx in selected_indices],
        "skipped_photo_indices": skipped_indices,
        "video_urls": videos if include_video_frames else [],
        "max_side": max_side,
        "include_video_frames": include_video_frames,
        "video_frame_count": video_frame_count,
    }
    return {"_after": [{_MEDIA_PLACEHOLDER: spec}]}


HANDLERS = {
    "get_sourcing_profile": _tool_get_sourcing_profile,
    "search_sourcing_lots": _tool_search_sourcing_lots,
    "get_sourcing_lot": _tool_get_sourcing_lot,
    "get_sourcing_lot_photos": _tool_get_sourcing_lot_photos,
}


# --- after the session closes -------------------------------------------------


def call_timeout(payload: Any, default: float) -> float:
    """Allow extra headroom when a sourcing photo call also extracts video keyframes."""
    calls = payload if isinstance(payload, list) else [payload]
    for call in calls:
        params = call.get("params") if isinstance(call, dict) and call.get("method") == "tools/call" else None
        if isinstance(params, dict) and params.get("name") == "get_sourcing_lot_photos":
            args = params.get("arguments")
            if isinstance(args, dict) and args.get("include_video_frames") is True:
                return max(default, VIDEO_CALL_DEADLINE_SECONDS)
    return default


def pending_lot_media(body: Any) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """``(tool_result, media_spec)`` pairs waiting to fetch external lot media after the DB session closes."""
    pending: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for response in body if isinstance(body, list) else [body]:
        result = response.get("result") if isinstance(response, dict) else None
        if isinstance(result, dict):
            for item in result.get("content", []):
                if isinstance(item, dict) and _MEDIA_PLACEHOLDER in item:
                    pending.append((result, item[_MEDIA_PLACEHOLDER]))
    return pending


async def finish_lot_media(
    pending: list[tuple[dict[str, Any], dict[str, Any]]],
    *,
    deadline: float,
) -> None:
    """Fetch lot photos (and optional video frames) after the DB session closes and populate tool results."""

    async def finish(result: dict[str, Any], spec: dict[str, Any]) -> None:
        try:
            content = await sourcing_media.load_lot_media(spec, deadline=deadline)
            result["content"] = content
            result["isError"] = False
        except Exception:
            log.exception("MCP get_sourcing_lot_photos failed for %s", spec.get("lot_id"))
            result["content"] = [{"type": "text", "text": "Could not load photos for this sourcing lot."}]
            result["isError"] = True

    await asyncio.gather(*(finish(result, spec) for result, spec in pending))
