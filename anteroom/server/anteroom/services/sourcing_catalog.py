"""Background wholesale sourcing catalog sync (PaperCrane Wholesale).

Fetches public active lot metadata over plain ``httpx`` in the background worker
(never on web request paths and never using a headless browser), computes
estimated landed costs, and upserts into the shared ``sourcing_lots`` table.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from anteroom.models.conversation import utcnow
from anteroom.models.sourcing_lot import SourcingLot

logger = logging.getLogger(__name__)

SUPPLIER_PAPERCRANE = "papercrane"
KNOWN_SUPPLIERS = (SUPPLIER_PAPERCRANE,)
PAPERCRANE_URL = "https://papercranewholesale.com/"
SYNC_INTERVAL_SECONDS = 20 * 60
STARTUP_DELAY_SECONDS = 45
FETCH_TIMEOUT_SECONDS = 25.0
CARD_FEE_RATE = 0.03
_USER_AGENT = "AnteroomSourcingBot/1.0 (+https://myanteroom.com)"
_LISTING_START_RE = re.compile(
    r'\{\s*"id"\s*:\s*"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"\s*,\s*"title"\s*:'
)


def estimate_shipping_cents(
    weight_oz: int | None,
    box_count: int | None,
    shipping_cents: int | None,
) -> int:
    """Estimate US domestic wholesale ground shipping in cents when not fixed."""
    if shipping_cents is not None and shipping_cents > 0:
        return int(shipping_cents)
    lbs = (weight_oz if weight_oz and weight_oz > 0 else 192) / 16.0
    boxes = max(1, int(box_count or 1))
    est_usd = min(max(boxes * 12.0 + lbs * 0.65, 14.0), 85.0)
    return round(est_usd * 100)


def estimate_landed_cents(
    price_cents: int,
    weight_oz: int | None,
    box_count: int | None,
    shipping_cents: int | None,
) -> tuple[int, int]:
    """Return ``(est_landed_cents, est_shipping_cents)`` including card fee."""
    ship_cents = estimate_shipping_cents(weight_oz, box_count, shipping_cents)
    card_cents = round((price_cents + ship_cents) * CARD_FEE_RATE)
    return price_cents + ship_cents + card_cents, ship_cents


def parse_papercrane_html(html: str) -> list[dict[str, Any]]:
    """Extract active PaperCrane Wholesale lots from the Next.js RSC HTML payload."""
    unescaped = html.replace('\\"', '"').replace("\\\\", "\\")
    decoder = json.JSONDecoder()
    lots: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for match in _LISTING_START_RE.finditer(unescaped):
        try:
            obj, _ = decoder.raw_decode(unescaped, match.start())
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        external_id = str(obj.get("id") or "").strip()
        if not external_id or external_id in seen_ids:
            continue
        seen_ids.add(external_id)
        if str(obj.get("status") or "").lower() != "active":
            continue

        try:
            price_cents = int(obj.get("priceCents") or 0)
            qty = int(obj.get("moqCount") or 0)
        except (TypeError, ValueError):
            continue
        if price_cents <= 0 or qty <= 0:
            continue

        raw_weight = obj.get("weightOz")
        weight_oz = int(raw_weight) if isinstance(raw_weight, (int, float)) and raw_weight > 0 else None
        raw_boxes = obj.get("boxCount")
        box_count = max(1, int(raw_boxes)) if isinstance(raw_boxes, (int, float)) and raw_boxes > 0 else 1
        raw_ship = obj.get("shippingCents")
        shipping_cents = int(raw_ship) if isinstance(raw_ship, (int, float)) and raw_ship > 0 else None

        est_landed, est_ship = estimate_landed_cents(price_cents, weight_oz, box_count, shipping_cents)
        est_landed_per_pc = round(est_landed / qty)

        slug = str(obj.get("slug") or external_id).strip()[:255]
        images = [u for u in (obj.get("images") or []) if isinstance(u, str) and u.startswith("https://")]
        cover = obj.get("img")
        if isinstance(cover, str) and cover.startswith("https://") and cover not in images:
            images.insert(0, cover)
        videos = [u for u in (obj.get("videos") or []) if isinstance(u, str) and u.startswith("https://")]
        primary_video = obj.get("videoUrl")
        if isinstance(primary_video, str) and primary_video.startswith("https://") and primary_video not in videos:
            videos.insert(0, primary_video)

        raw_saves = obj.get("savesCount")
        saves_count = max(0, int(raw_saves)) if isinstance(raw_saves, (int, float)) else 0

        lots.append({
            "supplier": SUPPLIER_PAPERCRANE,
            "external_id": external_id[:80],
            "slug": slug,
            "url": f"https://papercranewholesale.com/shop/{slug}"[:500],
            "title": str(obj.get("title") or "").strip()[:300],
            "status": "active",
            "category": str(obj.get("category") or "").strip()[:80],
            "department": str(obj.get("department") or "").strip()[:80],
            "grade": str(obj.get("conditionGrade") or "").strip().lower()[:16],
            "seller_handle": str(obj.get("seller") or "").strip()[:120],
            "seller_state": str(obj.get("state") or "").strip()[:80],
            "size_range": str(obj.get("sizeRange") or "").strip()[:160],
            "price_cents": price_cents,
            "qty": qty,
            "weight_oz": weight_oz,
            "box_count": box_count,
            "est_shipping_cents": est_ship,
            "est_landed_cents": est_landed,
            "est_landed_per_pc_cents": est_landed_per_pc,
            "saves_count": saves_count,
            "posted_at": str(obj.get("postedAt") or "").strip()[:64] or None,
            "description": str(obj.get("description") or "").strip(),
            "images_json": images[:20],
            "videos_json": videos[:10],
        })
    return lots


def upsert_catalog_lots(
    db: Session,
    supplier: str,
    lots: list[dict[str, Any]],
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    """Upsert active lots for ``supplier`` and mark absent previously-active rows inactive."""
    if not lots:
        return {"active": 0, "new": 0, "updated": 0, "marked_inactive": 0}

    stamp = now or utcnow()
    existing_rows = {
        row.external_id: row
        for row in db.scalars(select(SourcingLot).where(SourcingLot.supplier == supplier)).all()
    }
    seen_external_ids: set[str] = set()
    new_count = 0
    updated_count = 0

    for lot in lots:
        ext_id = lot["external_id"]
        seen_external_ids.add(ext_id)
        row = existing_rows.get(ext_id)
        if row is None:
            row = SourcingLot(
                id=f"{supplier}:{ext_id}",
                first_seen_at=stamp,
                last_seen_at=stamp,
                **lot,
            )
            db.add(row)
            new_count += 1
        else:
            for key, value in lot.items():
                setattr(row, key, value)
            row.last_seen_at = stamp
            updated_count += 1

    inactive_count = 0
    for ext_id, row in existing_rows.items():
        if ext_id not in seen_external_ids and row.status == "active":
            row.status = "inactive"
            inactive_count += 1

    return {
        "active": len(seen_external_ids),
        "new": new_count,
        "updated": updated_count,
        "marked_inactive": inactive_count,
    }


async def fetch_papercrane_html(*, timeout: float = FETCH_TIMEOUT_SECONDS) -> str:
    """Fetch PaperCrane homepage HTML with an overall wall-clock deadline."""
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(timeout),
        follow_redirects=True,
        headers={"User-Agent": _USER_AGENT},
    ) as client:
        response = await asyncio.wait_for(client.get(PAPERCRANE_URL), timeout=timeout)
        response.raise_for_status()
        return response.text


def _save_lots(engine: Engine, supplier: str, lots: list[dict[str, Any]]) -> dict[str, int]:
    with Session(engine) as db:
        result = upsert_catalog_lots(db, supplier, lots)
        db.commit()
        return result


async def sync_papercrane(engine: Engine) -> dict[str, int]:
    """Fetch PaperCrane catalog outside any DB session, then upsert into ``sourcing_lots``."""
    html = await fetch_papercrane_html()
    lots = parse_papercrane_html(html)
    if not lots:
        logger.warning("PaperCrane sync parsed 0 active lots; keeping existing catalog")
        return {"active": 0, "new": 0, "updated": 0, "marked_inactive": 0}
    return await asyncio.to_thread(_save_lots, engine, SUPPLIER_PAPERCRANE, lots)


async def serve(engine: Engine) -> None:
    """Periodic worker loop that refreshes the shared wholesale sourcing catalog."""
    await asyncio.sleep(STARTUP_DELAY_SECONDS)
    while True:
        try:
            stats = await sync_papercrane(engine)
            logger.info(
                "PaperCrane sourcing sync finished: active=%d new=%d updated=%d inactive=%d",
                stats["active"],
                stats["new"],
                stats["updated"],
                stats["marked_inactive"],
            )
        except (httpx.HTTPError, TimeoutError, SQLAlchemyError) as exc:
            logger.warning("PaperCrane sourcing sync failed; will retry: %s", exc)
        except Exception:  # noqa: BLE001 - isolate background sync errors
            logger.warning("PaperCrane sourcing sync failed unexpectedly", exc_info=True)
        await asyncio.sleep(SYNC_INTERVAL_SECONDS)
