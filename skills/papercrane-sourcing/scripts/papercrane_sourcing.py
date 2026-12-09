#!/usr/bin/env python3
"""Scan PaperCrane Wholesale active listings, cache in SQLite with price-drop &
seller-scorecard tracking, score finalists by store-grounded profit-per-piece
and seasonality, and download + 480p-compress photos/videos + contact sheets.
"""

import argparse
import asyncio
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

BASE_URL = "https://papercranewholesale.com/"
DEFAULT_DB = Path.home() / ".cache" / "papercrane-sourcing" / "catalog.db"

DEFAULT_CATEGORY_ASP = {
    "outerwear": 18.0,
    "hoodies_fleece": 14.5,
    "bottoms": 11.5,
    "tops_tees": 10.0,
    "mixed": 10.5,
    "accessories": 9.0,
    "shorts": 9.5,
}

GRADE_MULT = {
    "a": 1.15,
    "sealed": 1.12,
    "b": 1.00,
    "c": 0.72,
    "": 0.92,
}

GRADE_SCORE = {
    "a+": 4.3, "a": 4.0, "a-": 3.7, "sealed": 4.0,
    "b+": 3.3, "b": 3.0, "b-": 2.7,
    "c+": 2.3, "c": 2.0, "c-": 1.7,
    "d": 1.0,
}


def estimate_shipping_usd(weight_oz: int | None, box_count: int | None, shipping_cents: int | None) -> float:
    """Estimate US domestic wholesale shipping from weight/box count when not fixed."""
    if shipping_cents and shipping_cents > 0:
        return round(shipping_cents / 100.0, 2)
    lbs = (weight_oz or 192) / 16.0
    boxes = max(1, box_count or 1)
    est = boxes * 12.0 + lbs * 0.65
    return round(min(max(est, 14.0), 85.0), 2)


def estimate_landed(price_cents: int, weight_oz: int | None, box_count: int | None, shipping_cents: int | None) -> tuple[float, float]:
    base = price_cents / 100.0
    ship = estimate_shipping_usd(weight_oz, box_count, shipping_cents)
    card_fee = round((base + ship) * 0.03, 2)
    return round(base + ship + card_fee, 2), ship


def classify_subcategory(category: str, title: str) -> str:
    """Map PaperCrane category + title keywords into a pricing/seasonality bucket."""
    cat = (category or "").strip().lower()
    t = (title or "").lower()

    if cat == "outerwear" or any(k in t for k in ("jacket", "windbreaker", "coat", "parka", "bomber", "anorak", "vest")):
        return "outerwear"
    if any(k in t for k in ("hoodie", "sweatshirt", "crewneck", "fleece", "sweater", "pullover", "zip up", "zip-up", "quarter zip", "1/4 zip")):
        return "hoodies_fleece"
    if any(k in t for k in ("shorts", "jorts", "boardshort", "swim")):
        return "shorts"
    if cat == "bottoms" or any(k in t for k in ("jeans", "denim", "pants", "trackpant", "sweatpant", "cargo", "chino", "trouser")):
        return "bottoms"
    if cat == "accessories" or any(k in t for k in ("hat", "cap", "beanie", "bag", "belt", "scarf", "shoe", "sneaker")):
        return "accessories"
    if cat == "mixed" or any(k in t for k in ("mix", "mids", "assorted", "mystery")):
        return "mixed"
    return "tops_tees"


def seasonality_multiplier(subcat: str, month: int) -> float:
    """Adjust expected velocity/price for US seasonal demand."""
    if month in (11, 12, 1, 2):  # Winter
        return {
            "outerwear": 1.12,
            "hoodies_fleece": 1.10,
            "shorts": 0.75,
        }.get(subcat, 1.0)
    if month in (4, 5, 6, 7, 8):  # Spring / Summer
        return {
            "shorts": 1.12,
            "tops_tees": 1.05,
            "outerwear": 0.80,
            "hoodies_fleece": 0.85,
        }.get(subcat, 1.0)
    return 1.0


def parse_iso_days_ago(iso_str: str | None, now: datetime) -> float | None:
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return max(0.0, (now - dt).total_seconds() / 86400.0)
    except ValueError:
        return None


def parse_listings_from_html(html: str) -> list[dict]:
    """Extract active PaperCrane JSON listing objects from Next.js RSC payload."""
    unescaped = html.replace('\\"', '"').replace("\\\\", "\\")
    decoder = json.JSONDecoder()
    listings = []
    seen_ids = set()

    for m in re.finditer(r'\{"id":"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}","title":', unescaped):
        start = m.start()
        try:
            obj, _ = decoder.raw_decode(unescaped, start)
        except json.JSONDecodeError:
            continue
        lid = obj.get("id")
        if not lid or lid in seen_ids:
            continue
        seen_ids.add(lid)
        if obj.get("status") != "active":
            continue

        price_cents = int(obj.get("priceCents") or 0)
        qty = int(obj.get("moqCount") or 0)
        if price_cents <= 0 or qty <= 0:
            continue

        landed_total, est_ship = estimate_landed(
            price_cents, obj.get("weightOz"), obj.get("boxCount"), obj.get("shippingCents")
        )
        slug = obj.get("slug") or lid
        videos = [v for v in (obj.get("videos") or []) if isinstance(v, str)]
        if obj.get("videoUrl") and obj["videoUrl"] not in videos:
            videos.insert(0, obj["videoUrl"])
        images = [im for im in (obj.get("images") or []) if isinstance(im, str)]
        if obj.get("img") and obj["img"] not in images:
            images.insert(0, obj["img"])

        listings.append({
            "id": lid,
            "slug": slug,
            "url": f"https://papercranewholesale.com/shop/{slug}",
            "title": obj.get("title", "").strip(),
            "category": obj.get("category") or "",
            "department": obj.get("department") or "",
            "grade": (obj.get("conditionGrade") or "").lower(),
            "seller": obj.get("seller") or "",
            "state": obj.get("state") or "",
            "size_range": obj.get("sizeRange") or "",
            "price_usd": round(price_cents / 100.0, 2),
            "qty": qty,
            "base_per_pc": round((price_cents / 100.0) / qty, 2),
            "weight_lbs": round((obj.get("weightOz") or 0) / 16.0, 1),
            "box_count": int(obj.get("boxCount") or 1),
            "est_ship_usd": est_ship,
            "est_landed_usd": landed_total,
            "est_landed_per_pc": round(landed_total / qty, 2),
            "saves": int(obj.get("savesCount") or 0),
            "posted_at": obj.get("postedAt") or "",
            "description": obj.get("description") or "",
            "images": images,
            "videos": videos,
        })
    return listings


def _fetch_homepage_sync() -> str:
    req = urllib.request.Request(BASE_URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="replace")


async def fetch_homepage_html() -> str:
    """Fetch PaperCrane homepage using Crawl4AI (falls back to urllib if Crawl4AI is unavailable)."""
    try:
        from crawl4ai import AsyncWebCrawler, BrowserConfig, CacheMode, CrawlerRunConfig

        browser_cfg = BrowserConfig(headless=True, verbose=False)
        run_cfg = CrawlerRunConfig(
            cache_mode=CacheMode.BYPASS,
            wait_until="domcontentloaded",
            page_timeout=30000,
        )
        async with AsyncWebCrawler(config=browser_cfg) as crawler:
            res = await crawler.arun(url=BASE_URL, config=run_cfg)
            if res.success and res.html:
                return res.html
    except ImportError:
        pass

    return await asyncio.to_thread(_fetch_homepage_sync)


def init_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS listings (
            id TEXT PRIMARY KEY,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            data_json TEXT NOT NULL,
            initial_price_usd REAL,
            prev_price_usd REAL,
            price_changed_at TEXT,
            times_seen INTEGER DEFAULT 1
        )
        """
    )
    # Forward-only migration for existing DBs created before v2
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(listings)")}
    for col, col_def in (
        ("initial_price_usd", "REAL"),
        ("prev_price_usd", "REAL"),
        ("price_changed_at", "TEXT"),
        ("times_seen", "INTEGER DEFAULT 1"),
    ):
        if col not in existing_cols:
            conn.execute(f"ALTER TABLE listings ADD COLUMN {col} {col_def}")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS price_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            listing_id TEXT NOT NULL,
            seen_at TEXT NOT NULL,
            price_usd REAL NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS audits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            listing_id TEXT NOT NULL,
            seller TEXT NOT NULL,
            title TEXT NOT NULL,
            audited_at TEXT NOT NULL,
            listed_grade TEXT,
            visual_grade TEXT,
            verdict TEXT NOT NULL,
            est_landed_usd REAL,
            est_gross_usd REAL,
            est_net_usd REAL,
            est_roi_pct REAL,
            notes TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS calibrations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            label TEXT NOT NULL,
            listing_id TEXT,
            recorded_at TEXT NOT NULL,
            projected_gross_usd REAL,
            projected_net_usd REAL,
            actual_returned_usd REAL,
            actual_profit_usd REAL,
            actual_roi_pct REAL,
            notes TEXT
        )
        """
    )
    conn.commit()
    return conn


def load_seller_scorecards(conn: sqlite3.Connection) -> dict[str, dict]:
    """Aggregate past visual audits by PaperCrane seller username."""
    rows = conn.execute(
        "SELECT seller, listed_grade, visual_grade, verdict, est_roi_pct FROM audits"
    ).fetchall()
    stats: dict[str, dict] = {}
    for seller, listed_g, visual_g, verdict, roi in rows:
        if not seller:
            continue
        s = stats.setdefault(seller, {
            "audits": 0, "buy": 0, "conditional": 0, "pass": 0,
            "grade_deltas": [], "rois": [],
        })
        s["audits"] += 1
        v = (verdict or "").upper()
        if v == "BUY":
            s["buy"] += 1
        elif v == "CONDITIONAL":
            s["conditional"] += 1
        elif v == "PASS":
            s["pass"] += 1
        lg = GRADE_SCORE.get((listed_g or "").strip().lower())
        vg = GRADE_SCORE.get((visual_g or "").strip().lower().split()[0])
        if lg is not None and vg is not None:
            s["grade_deltas"].append(vg - lg)
        if roi is not None:
            s["rois"].append(float(roi))

    for seller, s in stats.items():
        s["avg_grade_delta"] = round(sum(s["grade_deltas"]) / len(s["grade_deltas"]), 2) if s["grade_deltas"] else 0.0
        s["avg_roi"] = round(sum(s["rois"]) / len(s["rois"]), 1) if s["rois"] else None
    return stats


def load_store_profile(args: argparse.Namespace) -> dict:
    profile = {
        "overall_asp": 10.43,
        "fee_rate": 0.23,
        "category_asp": dict(DEFAULT_CATEGORY_ASP),
        "saturated_subcats": [],
        "boost_keywords": [],
    }
    if getattr(args, "profile", None):
        p = Path(args.profile)
        if p.exists():
            loaded = json.loads(p.read_text())
            if "overall_asp" in loaded:
                profile["overall_asp"] = float(loaded["overall_asp"])
            if "fee_rate" in loaded:
                profile["fee_rate"] = float(loaded["fee_rate"])
            if isinstance(loaded.get("category_asp"), dict):
                for k, v in loaded["category_asp"].items():
                    profile["category_asp"][k.lower()] = float(v)
            if isinstance(loaded.get("saturated_subcats"), list):
                profile["saturated_subcats"] = [s.lower() for s in loaded["saturated_subcats"]]
            if isinstance(loaded.get("boost_keywords"), list):
                profile["boost_keywords"] = [k.lower() for k in loaded["boost_keywords"]]
    if getattr(args, "asp", None) is not None:
        scale = args.asp / profile["overall_asp"] if profile["overall_asp"] > 0 else 1.0
        profile["overall_asp"] = float(args.asp)
        profile["category_asp"] = {k: round(v * scale, 2) for k, v in profile["category_asp"].items()}
    if getattr(args, "fee_rate", None) is not None:
        profile["fee_rate"] = float(args.fee_rate)
    return profile


def score_listing(
    it: dict,
    profile: dict,
    month: int,
    use_seasonality: bool,
    seller_card: dict | None,
) -> dict:
    """Compute store-grounded expected ASP, net profit/pc (labor ROI), ROI %, and composite score."""
    subcat = classify_subcategory(it["category"], it["title"])
    base_asp = profile["category_asp"].get(subcat, profile["overall_asp"])
    grade_mult = GRADE_MULT.get(it["grade"], 0.92)
    season_mult = seasonality_multiplier(subcat, month) if use_seasonality else 1.0

    # Mild keyword boost for proven store winners
    title_l = it["title"].lower()
    kw_boost = 1.08 if any(kw in title_l for kw in profile["boost_keywords"]) else 1.0
    sat_penalty = 0.88 if subcat in profile["saturated_subcats"] else 1.0

    est_asp = round(base_asp * grade_mult * season_mult * kw_boost * sat_penalty, 2)
    fee_rate = profile["fee_rate"]
    est_net_per_pc = round(est_asp * (1.0 - fee_rate) - it["est_landed_per_pc"], 2)
    est_net_total = round(est_net_per_pc * it["qty"], 2)
    est_roi_pct = round((est_net_per_pc / it["est_landed_per_pc"]) * 100.0, 1) if it["est_landed_per_pc"] > 0 else 0.0

    # Composite score prioritizes profit-per-piece (labor ROI), balanced with % ROI and risk signals
    score = est_net_per_pc * 12.0 + min(est_roi_pct, 250.0) * 0.12
    if it.get("price_drop_usd", 0) > 0:
        score += min(it["price_drop_pct"], 30.0) * 0.4
    days_listed = it.get("days_listed")
    if days_listed is not None and days_listed > 21:
        # Stale boxes on PaperCrane often have hidden flaws other buyers passed on
        score -= min((days_listed - 21) * 0.35, 12.0)
    if seller_card:
        # Reward sellers with clean past BUY audits, penalize repeat PASS/misgraded sellers
        buy_ratio = (seller_card["buy"] - seller_card["pass"]) / max(seller_card["audits"], 1)
        score += buy_ratio * 8.0 + seller_card["avg_grade_delta"] * 6.0

    it["subcat"] = subcat
    it["season_mult"] = season_mult
    it["est_asp_per_pc"] = est_asp
    it["est_net_per_pc"] = est_net_per_pc
    it["est_net_total"] = est_net_total
    it["est_roi_pct"] = est_roi_pct
    it["score"] = round(score, 2)
    return it


def cmd_scan(args: argparse.Namespace) -> None:
    now_dt = datetime.now(UTC)
    now = now_dt.isoformat()
    conn = init_db(Path(args.db))

    existing_rows = {
        row[0]: {
            "first_seen_at": row[1],
            "data": json.loads(row[2]),
            "initial_price_usd": row[3],
            "prev_price_usd": row[4],
            "price_changed_at": row[5],
            "times_seen": row[6] or 1,
        }
        for row in conn.execute(
            "SELECT id, first_seen_at, data_json, initial_price_usd, prev_price_usd, price_changed_at, times_seen FROM listings"
        )
    }

    if args.offline:
        listings = [r["data"] for r in existing_rows.values()]
        new_ids: set[str] = set()
    else:
        html = asyncio.run(fetch_homepage_html())
        listings = parse_listings_from_html(html)
        if not listings:
            print("Error: No active listings parsed from PaperCrane homepage.", file=sys.stderr)
            sys.exit(1)

        new_ids = set()
        for item in listings:
            prev = existing_rows.get(item["id"])
            is_new = prev is None
            if is_new:
                new_ids.add(item["id"])
                init_price = item["price_usd"]
                prev_price = item["price_usd"]
                price_changed_at = None
                times_seen = 1
                conn.execute(
                    "INSERT INTO price_history (listing_id, seen_at, price_usd) VALUES (?, ?, ?)",
                    (item["id"], now, item["price_usd"]),
                )
            else:
                old_price = prev["data"].get("price_usd", item["price_usd"])
                init_price = prev["initial_price_usd"] if prev["initial_price_usd"] is not None else old_price
                prev_price = old_price
                price_changed_at = prev["price_changed_at"]
                times_seen = prev["times_seen"] + 1
                if abs(item["price_usd"] - old_price) >= 0.01:
                    price_changed_at = now
                    conn.execute(
                        "INSERT INTO price_history (listing_id, seen_at, price_usd) VALUES (?, ?, ?)",
                        (item["id"], now, item["price_usd"]),
                    )

            item["is_new"] = is_new
            item["initial_price_usd"] = init_price
            item["prev_price_usd"] = prev_price
            item["price_drop_usd"] = round(max(0.0, init_price - item["price_usd"]), 2)
            item["price_drop_pct"] = round((item["price_drop_usd"] / init_price) * 100.0, 1) if init_price > 0 else 0.0
            item["times_seen"] = times_seen

            conn.execute(
                """
                INSERT INTO listings (id, first_seen_at, last_seen_at, data_json, initial_price_usd, prev_price_usd, price_changed_at, times_seen)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    last_seen_at = excluded.last_seen_at,
                    data_json = excluded.data_json,
                    initial_price_usd = COALESCE(listings.initial_price_usd, excluded.initial_price_usd),
                    prev_price_usd = excluded.prev_price_usd,
                    price_changed_at = COALESCE(excluded.price_changed_at, listings.price_changed_at),
                    times_seen = COALESCE(listings.times_seen, 0) + 1
                """,
                (item["id"], now, now, json.dumps(item), init_price, prev_price, price_changed_at, times_seen),
            )
        conn.commit()

    seller_cards = load_seller_scorecards(conn)
    audited_ids = {
        row[0]: {"verdict": row[1], "visual_grade": row[2], "audited_at": row[3]}
        for row in conn.execute(
            "SELECT listing_id, verdict, visual_grade, audited_at FROM audits ORDER BY id ASC"
        )
    }
    conn.close()

    profile = load_store_profile(args)
    grades = {g.strip().lower() for g in args.grades.split(",") if g.strip()} if args.grades else None
    cats = {c.strip().lower() for c in args.category.split(",") if c.strip()} if args.category else None

    filtered = []
    for it in listings:
        days_listed = parse_iso_days_ago(it.get("posted_at"), now_dt)
        it["days_listed"] = round(days_listed, 1) if days_listed is not None else None
        it.setdefault("is_new", False)
        it.setdefault("price_drop_usd", 0.0)
        it.setdefault("price_drop_pct", 0.0)
        it["seller_card"] = seller_cards.get(it.get("seller", ""))
        it["prior_audit"] = audited_ids.get(it["id"])

        score_listing(it, profile, now_dt.month, not args.no_seasonality, it["seller_card"])

        if args.new_only and not it["is_new"]:
            continue
        if args.price_drops_only and it["price_drop_usd"] <= 0:
            continue
        if args.max_landed_per_pc is not None and it["est_landed_per_pc"] > args.max_landed_per_pc:
            continue
        if args.max_total is not None and it["est_landed_usd"] > args.max_total:
            continue
        if args.min_qty is not None and it["qty"] < args.min_qty:
            continue
        if args.min_net_per_pc is not None and it["est_net_per_pc"] < args.min_net_per_pc:
            continue
        if args.max_days_listed is not None and it["days_listed"] is not None and it["days_listed"] > args.max_days_listed:
            continue
        if grades and it["grade"] not in grades:
            continue
        if cats and it["category"].lower() not in cats and it["subcat"] not in cats:
            continue
        filtered.append(it)

    grade_rank = {"a": 0, "sealed": 0, "b": 1, "c": 2, "": 3}
    if args.sort == "landed-per-pc":
        filtered.sort(key=lambda x: (x["est_landed_per_pc"], grade_rank.get(x["grade"], 3), -x["saves"]))
    elif args.sort == "profit-per-pc":
        filtered.sort(key=lambda x: (-x["est_net_per_pc"], -x["est_roi_pct"], grade_rank.get(x["grade"], 3)))
    elif args.sort == "roi":
        filtered.sort(key=lambda x: (-x["est_roi_pct"], -x["est_net_per_pc"]))
    elif args.sort == "newest":
        filtered.sort(key=lambda x: (x["days_listed"] if x["days_listed"] is not None else 9999, -x["score"]))
    elif args.sort == "drops":
        filtered.sort(key=lambda x: (-x["price_drop_pct"], -x["score"]))
    else:  # score
        filtered.sort(key=lambda x: (-x["score"], -x["est_net_per_pc"]))

    top = filtered[: args.limit]
    drops_count = sum(1 for x in listings if x.get("price_drop_usd", 0) > 0)

    if args.json:
        print(json.dumps({
            "scanned_total": len(listings),
            "new_count": len(new_ids),
            "price_drops_count": drops_count,
            "matched_count": len(filtered),
            "sort": args.sort,
            "profile": profile,
            "results": top,
        }, indent=2))
        return

    mode_str = "cached" if args.offline else "active"
    print(
        f"Scanned {len(listings)} {mode_str} PaperCrane listings ({len(new_ids)} new, {drops_count} price drops) "
        f"| {len(filtered)} matched (sorted by {args.sort}, showing top {len(top)}):\n"
    )
    for idx, it in enumerate(top, 1):
        badges = []
        if it["is_new"]:
            badges.append("NEW")
        if it["price_drop_usd"] > 0:
            badges.append(f"DROP -${it['price_drop_usd']:.2f} (-{it['price_drop_pct']:.0f}%)")
        if it["prior_audit"]:
            badges.append(f"AUDITED:{it['prior_audit']['verdict']}")
        if it["days_listed"] is not None and it["days_listed"] >= 21:
            badges.append(f"STALE {int(it['days_listed'])}d")
        badge_str = f" [{' | '.join(badges)}]" if badges else ""

        sc = it["seller_card"]
        seller_str = it["seller"] or "?"
        if sc:
            seller_str += f" ({sc['buy']}B/{sc['conditional']}C/{sc['pass']}P, grade Δ{sc['avg_grade_delta']:+.1f})"

        days_str = f"{it['days_listed']:.0f}d" if it["days_listed"] is not None else "?"
        print(
            f"{idx:2d}. {it['title']}{badge_str}\n"
            f"    ID: {it['id']} | Grade: {it['grade'].upper() or '?'} | {it['category']} ({it['subcat']}) | {it['qty']} pcs | {it['weight_lbs']} lb | Age: {days_str}\n"
            f"    Base: ${it['price_usd']:.2f} (${it['base_per_pc']:.2f}/pc) -> Landed: ${it['est_landed_usd']:.2f} (${it['est_landed_per_pc']:.2f}/pc)\n"
            f"    Est. Net: ${it['est_net_per_pc']:.2f}/pc (${it['est_net_total']:.0f} total | {it['est_roi_pct']:.0f}% ROI | Score {it['score']:.1f})\n"
            f"    Seller: {seller_str} | Media: {len(it['images'])}p/{len(it['videos'])}v | Saves: {it['saves']} | URL: {it['url']}"
        )


def download_url(url: str, dest: Path) -> None:
    if dest.exists() and dest.stat().st_size > 0:
        return
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        dest.write_bytes(resp.read())


def build_contact_sheet(ffmpeg_bin: str, video_path: Path, dest_jpg: Path) -> bool:
    """Create a compact 3x2 visual contact sheet of 6 evenly spaced video frames."""
    if dest_jpg.exists() and dest_jpg.stat().st_size > 0:
        return True
    ffprobe_bin = shutil.which("ffprobe")
    duration = 30.0
    if ffprobe_bin:
        probe = subprocess.run(
            [
                ffprobe_bin, "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", str(video_path),
            ],
            capture_output=True, text=True, check=False,
        )
        try:
            duration = max(2.0, float(probe.stdout.strip()))
        except ValueError:
            duration = 30.0

    fps = 6.0 / duration
    subprocess.run(
        [
            ffmpeg_bin, "-y", "-i", str(video_path),
            "-vf", f"fps={fps:.4f},scale=320:-2,tile=3x2",
            "-frames:v", "1", "-q:v", "4", str(dest_jpg),
        ],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
    )
    return dest_jpg.exists() and dest_jpg.stat().st_size > 0


def cmd_download(args: argparse.Namespace) -> None:
    conn = init_db(Path(args.db))
    out_root = Path(args.out)
    out_root.mkdir(parents=True, exist_ok=True)
    ffmpeg_bin = shutil.which("ffmpeg")

    manifest = []
    for lid in args.ids:
        row = conn.execute("SELECT data_json FROM listings WHERE id = ?", (lid,)).fetchone()
        if not row:
            print(f"Warning: ID {lid} not found in cache ({args.db}). Run 'scan' first.", file=sys.stderr)
            continue
        item = json.loads(row[0])
        safe_slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", item["slug"])[:48]
        item_dir = out_root / safe_slug
        item_dir.mkdir(parents=True, exist_ok=True)

        local_images = []
        for j, img_url in enumerate(item["images"][: args.max_photos], 1):
            ext = Path(img_url.split("?")[0]).suffix or ".jpg"
            dest = item_dir / f"photo_{j}{ext}"
            download_url(img_url, dest)
            local_images.append(str(dest))

        local_videos = []
        for j, vid_url in enumerate(item["videos"][: args.max_videos], 1):
            ext = Path(vid_url.split("?")[0]).suffix or ".mp4"
            raw_dest = item_dir / f"video_{j}{ext}"
            download_url(vid_url, raw_dest)
            if ffmpeg_bin and not args.no_compress:
                proxy_dest = item_dir / f"video_{j}_480p.mp4"
                if not proxy_dest.exists():
                    subprocess.run(
                        [
                            ffmpeg_bin, "-y", "-i", str(raw_dest),
                            "-vf", "scale='min(480,iw)':-2", "-r", "12",
                            "-c:v", "libx264", "-crf", "30", "-preset", "veryfast", "-an",
                            str(proxy_dest),
                        ],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
                    )
                local_videos.append(str(proxy_dest if proxy_dest.exists() else raw_dest))
            else:
                local_videos.append(str(raw_dest))

        contact_sheet = None
        if ffmpeg_bin and local_videos and not args.no_contact_sheet:
            cs_path = item_dir / "contact_sheet.jpg"
            if build_contact_sheet(ffmpeg_bin, Path(local_videos[0]), cs_path):
                contact_sheet = str(cs_path)

        manifest.append({
            "id": item["id"],
            "title": item["title"],
            "seller": item.get("seller", ""),
            "url": item["url"],
            "grade": item["grade"],
            "qty": item["qty"],
            "price_usd": item["price_usd"],
            "est_landed_usd": item["est_landed_usd"],
            "est_landed_per_pc": item["est_landed_per_pc"],
            "local_images": local_images,
            "local_videos": local_videos,
            "contact_sheet": contact_sheet,
        })
        cs_note = " + contact_sheet.jpg" if contact_sheet else ""
        print(f"Downloaded {item['title']}: {len(local_images)} photos, {len(local_videos)} videos{cs_note} -> {item_dir}")

    conn.close()
    manifest_path = out_root / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2))
    print(f"\nManifest saved to {manifest_path}")


def cmd_record_audit(args: argparse.Namespace) -> None:
    conn = init_db(Path(args.db))
    row = conn.execute("SELECT data_json FROM listings WHERE id = ?", (args.id,)).fetchone()
    if not row:
        print(f"Error: Listing ID {args.id} not found in cache.", file=sys.stderr)
        sys.exit(1)
    item = json.loads(row[0])
    now = datetime.now(UTC).isoformat()
    landed = item["est_landed_usd"]
    roi = round((args.est_net / landed) * 100.0, 1) if (args.est_net is not None and landed > 0) else None
    conn.execute(
        """
        INSERT INTO audits (listing_id, seller, title, audited_at, listed_grade, visual_grade, verdict, est_landed_usd, est_gross_usd, est_net_usd, est_roi_pct, notes)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            item["id"], item.get("seller", ""), item["title"], now,
            item.get("grade", ""), args.visual_grade, args.verdict.upper(),
            landed, args.est_gross, args.est_net, roi, args.notes or "",
        ),
    )
    conn.commit()
    conn.close()
    print(f"Recorded audit: {item['title']} ({item.get('seller', '?')}) -> {args.verdict.upper()} (Visual {args.visual_grade})")


def cmd_sellers(args: argparse.Namespace) -> None:
    conn = init_db(Path(args.db))
    cards = load_seller_scorecards(conn)
    conn.close()
    if not cards:
        print("No seller audits recorded yet. Use 'record-audit' after visual inspections.")
        return
    ranked = sorted(cards.items(), key=lambda kv: (-kv[1]["buy"], kv[1]["pass"], -kv[1]["avg_grade_delta"]))
    print(f"PaperCrane Seller Scorecards ({len(ranked)} sellers):\n")
    for seller, s in ranked:
        roi_str = f"{s['avg_roi']:.0f}%" if s["avg_roi"] is not None else "n/a"
        print(
            f"- {seller:20s} | {s['audits']} audits | {s['buy']} BUY / {s['conditional']} COND / {s['pass']} PASS "
            f"| Avg Grade Δ: {s['avg_grade_delta']:+.2f} | Avg Est. ROI: {roi_str}"
        )


def cmd_calibrate(args: argparse.Namespace) -> None:
    conn = init_db(Path(args.db))
    if args.label:
        now = datetime.now(UTC).isoformat()
        conn.execute(
            """
            INSERT INTO calibrations (label, listing_id, recorded_at, projected_gross_usd, projected_net_usd, actual_returned_usd, actual_profit_usd, actual_roi_pct, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                args.label, args.listing_id, now,
                args.projected_gross, args.projected_net,
                args.actual_returned, args.actual_profit, args.actual_roi, args.notes or "",
            ),
        )
        conn.commit()
        print(f"Recorded calibration for label '{args.label}'.")

    rows = conn.execute(
        "SELECT label, projected_gross_usd, actual_returned_usd, projected_net_usd, actual_profit_usd, actual_roi_pct FROM calibrations ORDER BY id DESC LIMIT 20"
    ).fetchall()
    conn.close()
    if not rows:
        print("No post-purchase calibrations recorded yet.")
        return
    print("\nPost-Purchase Calibrations (Projected vs. Actual Anteroom ROI):")
    for label, pg, ar, pn, ap, roi in rows:
        g_str = f"${pg:.0f} -> ${ar:.0f}" if (pg is not None and ar is not None) else "n/a"
        n_str = f"${pn:.0f} -> ${ap:.0f}" if (pn is not None and ap is not None) else "n/a"
        r_str = f"{roi:.1f}%" if roi is not None else "n/a"
        print(f"- {label}: Gross {g_str} | Net {n_str} | Actual ROI: {r_str}")


def main() -> None:
    parser = argparse.ArgumentParser(description="PaperCrane Wholesale sourcing crawler, scorer & media downloader")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="SQLite cache path")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan", help="Scan live catalog, update cache, and rank finalists")
    p_scan.add_argument("--profile", default=None, help="Path to store profile JSON (category ASPs, fee_rate, boost_keywords)")
    p_scan.add_argument("--asp", type=float, default=None, help="Override store overall ASP (scales default category ASPs)")
    p_scan.add_argument("--fee-rate", type=float, default=None, help="Override marketplace fee rate (default 0.23)")
    p_scan.add_argument("--sort", choices=["score", "profit-per-pc", "roi", "landed-per-pc", "newest", "drops"], default="score")
    p_scan.add_argument("--max-landed-per-pc", type=float, default=None, help="Max estimated landed $/pc")
    p_scan.add_argument("--max-total", type=float, default=None, help="Max estimated total landed $")
    p_scan.add_argument("--min-qty", type=int, default=None, help="Minimum piece count")
    p_scan.add_argument("--min-net-per-pc", type=float, default=None, help="Min estimated net profit per piece")
    p_scan.add_argument("--max-days-listed", type=float, default=None, help="Max days listed on PaperCrane")
    p_scan.add_argument("--grades", default=None, help="Comma-separated grades, e.g. a,b")
    p_scan.add_argument("--category", default=None, help="Comma-separated categories or subcategories, e.g. Outerwear,hoodies_fleece")
    p_scan.add_argument("--new-only", action="store_true", help="Only show listings not previously seen in DB")
    p_scan.add_argument("--price-drops-only", action="store_true", help="Only show listings that dropped in price")
    p_scan.add_argument("--no-seasonality", action="store_true", help="Disable seasonal ASP/velocity multipliers")
    p_scan.add_argument("--offline", action="store_true", help="Skip live crawl and query SQLite cache")
    p_scan.add_argument("--limit", type=int, default=15, help="Max results to print")
    p_scan.add_argument("--json", action="store_true", help="Output JSON")
    p_scan.set_defaults(func=cmd_scan)

    p_dl = sub.add_parser("download", help="Download photos, 480p video proxies, and contact sheets")
    p_dl.add_argument("--ids", nargs="+", required=True, help="One or more PaperCrane listing UUIDs")
    p_dl.add_argument("--out", default="/tmp/papercrane-media", help="Output directory for media")
    p_dl.add_argument("--max-photos", type=int, default=4, help="Max photos per listing")
    p_dl.add_argument("--max-videos", type=int, default=3, help="Max videos per listing")
    p_dl.add_argument("--no-compress", action="store_true", help="Skip ffmpeg 480p video compression")
    p_dl.add_argument("--no-contact-sheet", action="store_true", help="Skip generating 3x2 video contact_sheet.jpg")
    p_dl.set_defaults(func=cmd_download)

    p_aud = sub.add_parser("record-audit", help="Record a visual audit outcome to build seller scorecards")
    p_aud.add_argument("--id", required=True, help="PaperCrane listing UUID")
    p_aud.add_argument("--visual-grade", required=True, help="Observed visual grade, e.g. B+, B-, C+")
    p_aud.add_argument("--verdict", required=True, choices=["BUY", "CONDITIONAL", "PASS"])
    p_aud.add_argument("--est-gross", type=float, default=None)
    p_aud.add_argument("--est-net", type=float, default=None)
    p_aud.add_argument("--notes", default="")
    p_aud.set_defaults(func=cmd_record_audit)

    p_sel = sub.add_parser("sellers", help="Show PaperCrane seller scorecards from past audits")
    p_sel.set_defaults(func=cmd_sellers)

    p_cal = sub.add_parser("calibrate", help="Log or inspect post-purchase actual Anteroom ROI vs. projections")
    p_cal.add_argument("--label", default=None, help="Anteroom inventory label for the purchased box")
    p_cal.add_argument("--listing-id", default=None, help="Optional PaperCrane listing UUID")
    p_cal.add_argument("--projected-gross", type=float, default=None)
    p_cal.add_argument("--projected-net", type=float, default=None)
    p_cal.add_argument("--actual-returned", type=float, default=None)
    p_cal.add_argument("--actual-profit", type=float, default=None)
    p_cal.add_argument("--actual-roi", type=float, default=None)
    p_cal.add_argument("--notes", default="")
    p_cal.set_defaults(func=cmd_calibrate)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
