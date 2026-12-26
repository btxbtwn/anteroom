"""Background wholesale sourcing catalog sync (PaperCrane Wholesale, Raghouse & Thrift Vintage Fashion).

Fetches public active lot metadata over plain ``httpx`` in the background worker
(never on web request paths and never using a headless browser), computes
estimated landed costs, and upserts into the shared ``sourcing_lots`` table.
"""
from __future__ import annotations

import asyncio
import html as html_lib
import json
import logging
import re
from datetime import UTC, datetime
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
SUPPLIER_RAGHOUSE = "raghouse"
SUPPLIER_THRIFT_VINTAGE = "thriftvintage"
KNOWN_SUPPLIERS = (SUPPLIER_PAPERCRANE, SUPPLIER_RAGHOUSE, SUPPLIER_THRIFT_VINTAGE)
FIXED_PRICE_SUPPLIERS = frozenset({SUPPLIER_RAGHOUSE, SUPPLIER_THRIFT_VINTAGE})
PAPERCRANE_URL = "https://papercranewholesale.com/"
RAGHOUSE_BASE_URL = "https://raghouse.com"
RAGHOUSE_COLLECTION_URL = (
    "https://raghouse.com/collections/all?filter.v.availability=1&sort_by=created-descending&page={page}"
)
THRIFT_VINTAGE_BASE_URL = "https://thriftvintagefashion.com"
THRIFT_VINTAGE_PRODUCTS_URL = "https://thriftvintagefashion.com/products.json?limit=250&page={page}"
SYNC_INTERVAL_SECONDS = 20 * 60
STARTUP_DELAY_SECONDS = 45
FETCH_TIMEOUT_SECONDS = 25.0
CARD_FEE_RATE = 0.03
RAGHOUSE_CARD_FEE_RATE = 0.0
THRIFT_VINTAGE_CARD_FEE_RATE = 0.0
RAGHOUSE_PAGE_DELAY_SECONDS = 1.5
RAGHOUSE_MAX_PAGES = 100
RAGHOUSE_RETRY_ATTEMPTS = 2
RAGHOUSE_SWEEP_TIMEOUT_SECONDS = 300.0
THRIFT_VINTAGE_PAGE_DELAY_SECONDS = 0.5
THRIFT_VINTAGE_MAX_PAGES = 10
THRIFT_VINTAGE_RETRY_ATTEMPTS = 2
THRIFT_VINTAGE_SWEEP_TIMEOUT_SECONDS = 90.0
_USER_AGENT = "AnteroomSourcingBot/1.0 (+https://myanteroom.com)"
_LISTING_START_RE = re.compile(
    r'\{\s*"id"\s*:\s*"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"\s*,\s*"title"\s*:'
)
_RAGHOUSE_COLLECTION_VIEWED_RE = re.compile(
    r'"collection_viewed"\s*,\s*\{"collection"\s*:\s*\{.*?"productVariants"\s*:\s*(\[.*?\])\}\}',
    re.DOTALL,
)
_RAGHOUSE_META_RE = re.compile(r"var\s+meta\s*=\s*(\{.*?\});", re.DOTALL)
_RAGHOUSE_PAGE_RE = re.compile(r"[?&]page=(\d+)")
_RAGHOUSE_QTY_RE = re.compile(r"\b(\d{1,4})\s*(?:pcs?|pieces?|pairs?)\b", re.IGNORECASE)
_RAGHOUSE_SKU_RE = re.compile(r"^(\d{1,3})-(\d{6})-\d+$")
_LBS_RE = re.compile(r"\b(\d{1,3})\s*(?:lbs?|pounds?)\b", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")
_GRADE_A_RE = re.compile(r"\b(?:grade\s*a|a\s*grade)\b", re.IGNORECASE)
_GRADE_B_RE = re.compile(r"\b(?:b\s*/\s*c\s*grade|grade\s*b|b\s*grade)\b", re.IGNORECASE)
_GRADE_C_RE = re.compile(r"\b(?:grade\s*c|c\s*grade|recycle)\b", re.IGNORECASE)
_QTY_RANGE_RE = re.compile(r"\b(\d{1,4})\s*([-–/])\s*(\d{1,4})\s*(?:pcs?|pieces?|pairs?)\b", re.IGNORECASE)
_QTY_OPTION_NAME_RE = re.compile(r"\b(?:qty|quantity|pieces?|pcs?|count|pack)\b", re.IGNORECASE)
_PURE_INT_RE = re.compile(r"^\d{1,4}$")
_GRAMS_PER_OZ = 28.349523125


def supplier_card_fee_rate(supplier: str) -> float:
    """Return the buyer payment card surcharge rate for ``supplier``."""
    return 0.0 if supplier in FIXED_PRICE_SUPPLIERS else CARD_FEE_RATE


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
    *,
    card_fee_rate: float = CARD_FEE_RATE,
) -> tuple[int, int]:
    """Return ``(est_landed_cents, est_shipping_cents)`` including buyer card fee."""
    ship_cents = estimate_shipping_cents(weight_oz, box_count, shipping_cents)
    card_cents = round((price_cents + ship_cents) * card_fee_rate)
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


def parse_raghouse_sku(sku: str) -> tuple[int | None, str | None]:
    """Parse Raghouse's ``<lbs>-<MMDDYY>-<seq>`` SKU into ``(weight_oz, posted_at_iso)``."""
    match = _RAGHOUSE_SKU_RE.match((sku or "").strip())
    if not match:
        return None, None
    lbs = int(match.group(1))
    weight_oz = lbs * 16 if 1 <= lbs <= 200 else None
    date_part = match.group(2)
    posted_at: str | None = None
    try:
        mm, dd, yy = int(date_part[0:2]), int(date_part[2:4]), int(date_part[4:6])
        posted_at = datetime(2000 + yy, mm, dd, tzinfo=UTC).isoformat()
    except ValueError:
        posted_at = None
    return weight_oz, posted_at


def _parse_raghouse_qty(title: str) -> int | None:
    match = _RAGHOUSE_QTY_RE.search(title or "")
    if not match:
        return None
    qty = int(match.group(1))
    return qty if qty > 0 else None


def _infer_raghouse_grade(title: str, category: str) -> str:
    haystack = f"{title} {category}".lower()
    has_recycle = "recycle" in haystack
    has_good = "good" in haystack
    if has_recycle and has_good:
        return "b"
    if has_recycle:
        return "c"
    if "unsorted" in haystack:
        return "b"
    return ""


def _normalize_raghouse_image(raw_url: str | None) -> str | None:
    src = (raw_url or "").strip()
    if not src:
        return None
    if src.startswith("//"):
        return f"https:{src}"
    if src.startswith("https://"):
        return src
    return None


def _build_raghouse_lot(
    *,
    external_id: str,
    title: str,
    handle: str,
    category: str,
    vendor: str,
    price_cents: int,
    sku: str,
    image_src: str | None,
) -> dict[str, Any] | None:
    if not external_id or price_cents <= 0:
        return None
    qty = _parse_raghouse_qty(title)
    if qty is None or qty <= 0:
        return None

    weight_oz, posted_at = parse_raghouse_sku(sku)
    box_count = max(1, (weight_oz // (30 * 16)) + 1) if weight_oz and weight_oz > 30 * 16 else 1
    est_landed, est_ship = estimate_landed_cents(
        price_cents,
        weight_oz,
        box_count,
        None,
        card_fee_rate=RAGHOUSE_CARD_FEE_RATE,
    )
    est_landed_per_pc = round(est_landed / qty)
    slug = (handle or external_id).strip().lstrip("/")
    if slug.startswith("products/"):
        slug = slug[len("products/"):]
    slug = slug[:255]
    img = _normalize_raghouse_image(image_src)
    images = [img] if img else []

    return {
        "supplier": SUPPLIER_RAGHOUSE,
        "external_id": external_id[:80],
        "slug": slug,
        "url": f"{RAGHOUSE_BASE_URL}/products/{slug}"[:500],
        "title": title.strip()[:300],
        "status": "active",
        "category": category.strip()[:80],
        "department": "",
        "grade": _infer_raghouse_grade(title, category),
        "seller_handle": (vendor or "Raghouse").strip()[:120],
        "seller_state": "AZ",
        "size_range": "",
        "price_cents": price_cents,
        "qty": qty,
        "weight_oz": weight_oz,
        "box_count": box_count,
        "est_shipping_cents": est_ship,
        "est_landed_cents": est_landed,
        "est_landed_per_pc_cents": est_landed_per_pc,
        "saves_count": 0,
        "posted_at": posted_at,
        "description": f"SKU: {sku.strip()}" if sku.strip() else "",
        "images_json": images,
        "videos_json": [],
    }


def parse_raghouse_page_html(html: str) -> tuple[list[dict[str, Any]], int, int, bool]:
    """Extract active Raghouse lots, max page, raw count, and whether catalog markup parsed."""
    page_nums = [int(m) for m in _RAGHOUSE_PAGE_RE.findall(html_lib.unescape(html))]
    max_page = max(page_nums) if page_nums else 1

    lots: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    raw_count = 0

    unescaped = html.replace('\\"', '"').replace("\\/", "/")
    cv_match = _RAGHOUSE_COLLECTION_VIEWED_RE.search(unescaped)
    if cv_match:
        try:
            variants = json.loads(cv_match.group(1))
        except json.JSONDecodeError:
            variants = None
        if isinstance(variants, list):
            raw_count = len(variants)
            for item in variants:
                if not isinstance(item, dict):
                    continue
                raw_product = item.get("product")
                product: dict[str, Any] = raw_product if isinstance(raw_product, dict) else {}
                ext_id = str(product.get("id") or "").strip()
                if not ext_id or ext_id in seen_ids:
                    continue
                seen_ids.add(ext_id)
                raw_price = item.get("price")
                price_obj: dict[str, Any] = raw_price if isinstance(raw_price, dict) else {}
                try:
                    price_cents = round(float(price_obj.get("amount") or 0) * 100)
                except (TypeError, ValueError):
                    continue
                raw_image = item.get("image")
                image_obj: dict[str, Any] = raw_image if isinstance(raw_image, dict) else {}
                raw_image_src = image_obj.get("src")
                lot = _build_raghouse_lot(
                    external_id=ext_id,
                    title=str(product.get("title") or ""),
                    handle=str(product.get("url") or ""),
                    category=str(product.get("type") or ""),
                    vendor=str(product.get("vendor") or "Raghouse"),
                    price_cents=price_cents,
                    sku=str(item.get("sku") or ""),
                    image_src=raw_image_src if isinstance(raw_image_src, str) else None,
                )
                if lot is not None:
                    lots.append(lot)
            return lots, max_page, raw_count, True

    meta_match = _RAGHOUSE_META_RE.search(html)
    if meta_match:
        try:
            meta = json.loads(meta_match.group(1))
        except json.JSONDecodeError:
            meta = None
        products = meta.get("products") if isinstance(meta, dict) else None
        if isinstance(products, list):
            raw_count = len(products)
            for product in products:
                if not isinstance(product, dict):
                    continue
                ext_id = str(product.get("id") or "").strip()
                if not ext_id or ext_id in seen_ids:
                    continue
                seen_ids.add(ext_id)
                variants = product.get("variants") if isinstance(product.get("variants"), list) else []
                first_variant = variants[0] if variants and isinstance(variants[0], dict) else {}
                try:
                    price_cents = int(first_variant.get("price") or 0)
                except (TypeError, ValueError):
                    continue
                lot = _build_raghouse_lot(
                    external_id=ext_id,
                    title=str(first_variant.get("name") or ""),
                    handle=str(product.get("handle") or ""),
                    category=str(product.get("type") or ""),
                    vendor=str(product.get("vendor") or "Raghouse"),
                    price_cents=price_cents,
                    sku=str(first_variant.get("sku") or ""),
                    image_src=None,
                )
                if lot is not None:
                    lots.append(lot)
            return lots, max_page, raw_count, True

    return lots, max_page, raw_count, False


def _strip_html(raw: str | None, *, max_len: int = 2000) -> str:
    text = html_lib.unescape(_HTML_TAG_RE.sub(" ", raw or ""))
    return _WHITESPACE_RE.sub(" ", text).strip()[:max_len]


def _infer_grade_from_text(text: str) -> str:
    if _GRADE_B_RE.search(text):
        return "b"
    if _GRADE_C_RE.search(text):
        return "c"
    if _GRADE_A_RE.search(text):
        return "a"
    return ""


def _infer_thriftvintage_grade(variant_title: str, title: str, tags: list[str]) -> str:
    if variant_title and variant_title.lower() != "default title":
        variant_grade = _infer_grade_from_text(variant_title)
        if variant_grade:
            return variant_grade
    return _infer_grade_from_text(" ".join([title, *tags]))


def _parse_thriftvintage_text_qty(text: str) -> int | None:
    range_match = _QTY_RANGE_RE.search(text or "")
    if range_match:
        low, sep, high = int(range_match.group(1)), range_match.group(2), int(range_match.group(3))
        if sep == "/":
            return None
        qty = min(low, high)
        return qty if qty > 0 else None
    return _parse_raghouse_qty(text)


def _parse_thriftvintage_qty(product: dict[str, Any], variant: dict[str, Any], title: str, description: str) -> int | None:
    variant_title = str(variant.get("title") or "").strip()
    if variant_title and variant_title.lower() != "default title":
        direct = _parse_thriftvintage_text_qty(variant_title)
        if direct:
            return direct
        if _PURE_INT_RE.match(variant_title) and _RAGHOUSE_QTY_RE.search(title):
            qty = int(variant_title)
            if qty > 0:
                return qty
    raw_options = product.get("options")
    if isinstance(raw_options, list):
        for idx, opt in enumerate(raw_options[:3], start=1):
            if not isinstance(opt, dict):
                continue
            opt_name = str(opt.get("name") or "")
            if not _QTY_OPTION_NAME_RE.search(opt_name):
                continue
            opt_val = str(variant.get(f"option{idx}") or "").strip()
            if _PURE_INT_RE.match(opt_val):
                qty = int(opt_val)
                if qty > 0:
                    return qty
            parsed_opt = _parse_thriftvintage_text_qty(opt_val)
            if parsed_opt:
                return parsed_opt
    return _parse_thriftvintage_text_qty(title) or _parse_thriftvintage_text_qty(description)


def _infer_thriftvintage_department(title: str, product_type: str, tags: list[str]) -> str:
    haystack = " ".join([title, product_type, *tags]).lower()
    if re.search(r"\bunisex\b", haystack):
        return "Unisex"
    has_women = bool(re.search(r"\b(?:women|womens|women's|ladies)\b", haystack))
    has_men = bool(re.search(r"\b(?:men|mens|men's)\b", haystack))
    if has_women and has_men:
        return "Unisex"
    if has_women:
        return "Women"
    if has_men:
        return "Men"
    if re.search(r"\b(?:kids?|youth|children)\b", haystack):
        return "Kids"
    return ""


def _select_thriftvintage_variant(variants: list[Any]) -> tuple[dict[str, Any], int] | None:
    best: tuple[int, dict[str, Any]] | None = None
    for variant in variants:
        if not isinstance(variant, dict) or variant.get("available") is not True:
            continue
        try:
            price_cents = round(float(variant.get("price") or 0) * 100)
        except (TypeError, ValueError):
            continue
        if price_cents <= 0:
            continue
        if best is None or price_cents < best[0]:
            best = (price_cents, variant)
    if best is None:
        return None
    return best[1], best[0]


def _parse_thriftvintage_weight_oz(variant: dict[str, Any], title: str) -> int | None:
    raw_grams = variant.get("grams")
    if isinstance(raw_grams, (int, float)) and raw_grams > 0:
        oz = round(float(raw_grams) / _GRAMS_PER_OZ)
        if 1 <= oz <= 200 * 16:
            return oz
    variant_title = str(variant.get("title") or "").strip()
    candidates = [variant_title, title] if variant_title and variant_title.lower() != "default title" else [title]
    for candidate in candidates:
        match = _LBS_RE.search(candidate)
        if match:
            lbs = int(match.group(1))
            if 1 <= lbs <= 200:
                return lbs * 16
    return None


def parse_thriftvintage_products(products: list[Any]) -> list[dict[str, Any]]:
    """Extract active in-stock Thrift Vintage Fashion lots from Shopify ``products.json``."""
    lots: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for product in products:
        if not isinstance(product, dict):
            continue
        external_id = str(product.get("id") or "").strip()
        if not external_id or external_id in seen_ids:
            continue
        seen_ids.add(external_id)

        raw_variants = product.get("variants")
        if not isinstance(raw_variants, list):
            continue
        selected = _select_thriftvintage_variant(raw_variants)
        if selected is None:
            continue
        variant, price_cents = selected

        title = str(product.get("title") or "").strip()
        variant_title = str(variant.get("title") or "").strip()
        description = _strip_html(str(product.get("body_html") or ""))

        qty = _parse_thriftvintage_qty(product, variant, title, description)
        if qty is None or qty <= 0:
            continue

        weight_oz = _parse_thriftvintage_weight_oz(variant, title)
        box_count = max(1, (weight_oz // (30 * 16)) + 1) if weight_oz and weight_oz > 30 * 16 else 1
        est_landed, est_ship = estimate_landed_cents(
            price_cents,
            weight_oz,
            box_count,
            None,
            card_fee_rate=THRIFT_VINTAGE_CARD_FEE_RATE,
        )
        est_landed_per_pc = round(est_landed / qty)

        raw_tags = product.get("tags")
        tags = [str(t).strip() for t in raw_tags if isinstance(t, str) and t.strip()] if isinstance(raw_tags, list) else []
        product_type = str(product.get("product_type") or "").strip()
        slug = str(product.get("handle") or external_id).strip().lstrip("/")[:255]
        raw_images = product.get("images")
        images: list[str] = []
        if isinstance(raw_images, list):
            for img in raw_images:
                if not isinstance(img, dict):
                    continue
                normalized = _normalize_raghouse_image(img.get("src"))
                if normalized and normalized not in images:
                    images.append(normalized)
                if len(images) >= 20:
                    break

        posted_at = str(product.get("published_at") or product.get("created_at") or "").strip()[:64] or None
        lots.append({
            "supplier": SUPPLIER_THRIFT_VINTAGE,
            "external_id": external_id[:80],
            "slug": slug,
            "url": f"{THRIFT_VINTAGE_BASE_URL}/products/{slug}"[:500],
            "title": title[:300],
            "status": "active",
            "category": product_type[:80],
            "department": _infer_thriftvintage_department(title, product_type, tags)[:80],
            "grade": _infer_thriftvintage_grade(variant_title, title, tags)[:16],
            "seller_handle": str(product.get("vendor") or "Thrift Vintage Fashion").strip()[:120],
            "seller_state": "",
            "size_range": "",
            "price_cents": price_cents,
            "qty": qty,
            "weight_oz": weight_oz,
            "box_count": box_count,
            "est_shipping_cents": est_ship,
            "est_landed_cents": est_landed,
            "est_landed_per_pc_cents": est_landed_per_pc,
            "saves_count": 0,
            "posted_at": posted_at,
            "description": description,
            "images_json": images,
            "videos_json": [],
        })

    return lots


def upsert_catalog_lots(
    db: Session,
    supplier: str,
    lots: list[dict[str, Any]],
    *,
    now: datetime | None = None,
    mark_missing_inactive: bool = True,
) -> dict[str, int]:
    """Upsert active lots for ``supplier`` and optionally mark absent previously-active rows inactive."""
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
    if mark_missing_inactive:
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


async def _fetch_raghouse_page(
    client: httpx.AsyncClient,
    page: int,
    *,
    timeout: float = FETCH_TIMEOUT_SECONDS,
) -> str:
    """Fetch one Raghouse in-stock collection page with bounded retry on HTTP 429."""
    url = RAGHOUSE_COLLECTION_URL.format(page=page)
    async with asyncio.timeout(timeout):
        for attempt in range(RAGHOUSE_RETRY_ATTEMPTS + 1):
            response = await client.get(url)
            if response.status_code == 429 and attempt < RAGHOUSE_RETRY_ATTEMPTS:
                raw_retry = response.headers.get("Retry-After", "")
                try:
                    delay = float(raw_retry)
                except ValueError:
                    delay = 4.0 * (attempt + 1)
                await asyncio.sleep(min(max(delay, 2.0), 15.0))
                continue
            response.raise_for_status()
            return response.text
    raise httpx.HTTPError(f"Raghouse page {page} exceeded retry budget")


def _save_lots(
    engine: Engine,
    supplier: str,
    lots: list[dict[str, Any]],
    *,
    mark_missing_inactive: bool = True,
) -> dict[str, int]:
    with Session(engine) as db:
        result = upsert_catalog_lots(db, supplier, lots, mark_missing_inactive=mark_missing_inactive)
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


async def sync_raghouse(
    engine: Engine,
    *,
    page_delay: float = RAGHOUSE_PAGE_DELAY_SECONDS,
    max_pages: int = RAGHOUSE_MAX_PAGES,
    sweep_timeout: float = RAGHOUSE_SWEEP_TIMEOUT_SECONDS,
) -> dict[str, int]:
    """Sweep all in-stock Raghouse collection pages outside any DB session, then upsert."""
    deduped: dict[str, dict[str, Any]] = {}
    complete = True
    loop = asyncio.get_running_loop()
    deadline = loop.time() + sweep_timeout

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(FETCH_TIMEOUT_SECONDS),
        follow_redirects=True,
        headers={"User-Agent": _USER_AGENT},
    ) as client:
        page = 1
        target_pages = 1
        while page <= min(target_pages, max_pages):
            remaining = deadline - loop.time()
            if remaining <= 1.0:
                logger.warning("Raghouse sweep reached %.0fs deadline at page %d/%d", sweep_timeout, page, target_pages)
                complete = False
                break
            try:
                html = await _fetch_raghouse_page(client, page, timeout=min(FETCH_TIMEOUT_SECONDS, remaining))
            except (httpx.HTTPError, TimeoutError) as exc:
                logger.warning("Raghouse sweep stopped at page %d/%d: %s", page, target_pages, exc)
                complete = False
                break

            page_lots, discovered_max, raw_count, parsed_catalog = parse_raghouse_page_html(html)
            if page == 1 and (not parsed_catalog or raw_count == 0):
                logger.warning("Raghouse sync parsed 0 products on page 1; keeping existing catalog")
                return {"active": 0, "new": 0, "updated": 0, "marked_inactive": 0}
            if not parsed_catalog:
                logger.warning(
                    "Raghouse sweep received unparseable HTML on page %d/%d; keeping existing catalog active",
                    page,
                    target_pages,
                )
                complete = False
                break
            if raw_count == 0:
                if page < target_pages:
                    logger.warning(
                        "Raghouse sweep parsed 0 products on page %d/%d; keeping existing catalog active",
                        page,
                        target_pages,
                    )
                    complete = False
                break
            if discovered_max > target_pages:
                target_pages = discovered_max
            for lot in page_lots:
                deduped[lot["external_id"]] = lot

            page += 1
            if page <= min(target_pages, max_pages) and page_delay > 0:
                await asyncio.sleep(page_delay)

        if target_pages > max_pages:
            complete = False

    lots = list(deduped.values())
    if not lots:
        logger.warning("Raghouse sync parsed 0 active lots; keeping existing catalog")
        return {"active": 0, "new": 0, "updated": 0, "marked_inactive": 0}
    return await asyncio.to_thread(
        _save_lots,
        engine,
        SUPPLIER_RAGHOUSE,
        lots,
        mark_missing_inactive=complete,
    )


async def _fetch_thriftvintage_page(
    client: httpx.AsyncClient,
    page: int,
    *,
    timeout: float = FETCH_TIMEOUT_SECONDS,
) -> list[Any]:
    """Fetch one Thrift Vintage Fashion Shopify products.json page with bounded 429 retry."""
    url = THRIFT_VINTAGE_PRODUCTS_URL.format(page=page)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    for attempt in range(THRIFT_VINTAGE_RETRY_ATTEMPTS + 1):
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise TimeoutError(f"Thrift Vintage Fashion page {page} exceeded {timeout:.1f}s deadline")
        response = await asyncio.wait_for(client.get(url), timeout=remaining)
        if response.status_code == 429 and attempt < THRIFT_VINTAGE_RETRY_ATTEMPTS:
            raw_retry = response.headers.get("Retry-After", "")
            try:
                delay = float(raw_retry)
            except ValueError:
                delay = 4.0 * (attempt + 1)
            delay = min(max(delay, 2.0), 15.0)
            if deadline - loop.time() <= delay:
                raise TimeoutError(f"Thrift Vintage Fashion page {page} exceeded {timeout:.1f}s deadline on 429 retry")
            await asyncio.sleep(delay)
            continue
        response.raise_for_status()
        payload = response.json()
        products = payload.get("products") if isinstance(payload, dict) else None
        if not isinstance(products, list):
            raise ValueError(f"Thrift Vintage Fashion page {page} returned unexpected JSON shape")
        return products
    raise httpx.HTTPError(f"Thrift Vintage Fashion page {page} exceeded retry budget")


async def sync_thriftvintage(
    engine: Engine,
    *,
    page_delay: float = THRIFT_VINTAGE_PAGE_DELAY_SECONDS,
    max_pages: int = THRIFT_VINTAGE_MAX_PAGES,
    sweep_timeout: float = THRIFT_VINTAGE_SWEEP_TIMEOUT_SECONDS,
) -> dict[str, int]:
    """Sweep Thrift Vintage Fashion's public Shopify catalog outside any DB session, then upsert."""
    deduped: dict[str, dict[str, Any]] = {}
    complete = True
    loop = asyncio.get_running_loop()
    deadline = loop.time() + sweep_timeout

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(FETCH_TIMEOUT_SECONDS),
        follow_redirects=True,
        headers={"User-Agent": _USER_AGENT},
    ) as client:
        for page in range(1, max_pages + 1):
            remaining = deadline - loop.time()
            if remaining <= 1.0:
                logger.warning("Thrift Vintage sweep reached %.0fs deadline at page %d", sweep_timeout, page)
                complete = False
                break
            try:
                products = await _fetch_thriftvintage_page(
                    client, page, timeout=min(FETCH_TIMEOUT_SECONDS, remaining)
                )
            except (httpx.HTTPError, TimeoutError, ValueError) as exc:
                logger.warning("Thrift Vintage sweep stopped at page %d: %s", page, exc)
                if page == 1:
                    return {"active": 0, "new": 0, "updated": 0, "marked_inactive": 0}
                complete = False
                break

            if not products:
                break

            for lot in parse_thriftvintage_products(products):
                deduped[lot["external_id"]] = lot

            if page == max_pages:
                complete = False
                break

            if page_delay > 0:
                await asyncio.sleep(page_delay)

    lots = list(deduped.values())
    if not lots:
        logger.warning("Thrift Vintage sync parsed 0 active lots; keeping existing catalog")
        return {"active": 0, "new": 0, "updated": 0, "marked_inactive": 0}
    return await asyncio.to_thread(
        _save_lots,
        engine,
        SUPPLIER_THRIFT_VINTAGE,
        lots,
        mark_missing_inactive=complete,
    )


async def serve(engine: Engine) -> None:
    """Periodic worker loop that refreshes the shared wholesale sourcing catalog."""
    await asyncio.sleep(STARTUP_DELAY_SECONDS)
    sync_jobs = (
        ("PaperCrane", sync_papercrane),
        ("Raghouse", sync_raghouse),
        ("Thrift Vintage Fashion", sync_thriftvintage),
    )
    while True:
        for label, sync_fn in sync_jobs:
            try:
                stats = await sync_fn(engine)
                logger.info(
                    "%s sourcing sync finished: active=%d new=%d updated=%d inactive=%d",
                    label,
                    stats["active"],
                    stats["new"],
                    stats["updated"],
                    stats["marked_inactive"],
                )
            except (httpx.HTTPError, TimeoutError, SQLAlchemyError) as exc:
                logger.warning("%s sourcing sync failed; will retry: %s", label, exc)
            except Exception:  # noqa: BLE001 - isolate background sync errors
                logger.warning("%s sourcing sync failed unexpectedly", label, exc_info=True)
        await asyncio.sleep(SYNC_INTERVAL_SECONDS)
