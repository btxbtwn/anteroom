#!/usr/bin/env python3
"""Honest, reproducible benchmark for Anteroom's slowest API hotpaths.

Seeds a disposable temporary database (SQLite by default, or private pgserver
Postgres with ``--postgres``) with a realistic 1,000-item shop — never touching
real seller data — and measures:
  - Wall-clock p50 / p95 ms
  - SQL statement count per request (via SQLAlchemy ``before_cursor_execute``)
  - DB session/transaction hold time (ms)
  - Canonical SHA-256 response digest for strict BEFORE vs AFTER parity checks

Usage:
  anteroom/.venv/bin/python anteroom/scripts/benchmark-hotpaths.py --save-baseline /tmp/before.json
  anteroom/.venv/bin/python anteroom/scripts/benchmark-hotpaths.py --verify-baseline /tmp/before.json
  anteroom/.venv/bin/python anteroom/scripts/benchmark-hotpaths.py --postgres --save-baseline /tmp/before-pg.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import statistics
import sys
import tempfile
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

# Ensure anteroom/server is importable regardless of cwd.
_REPO_ROOT = Path(__file__).resolve().parents[2]
_SERVER_DIR = _REPO_ROOT / "anteroom" / "server"
if str(_SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(_SERVER_DIR))

# Fixed clock so every run produces identical date windows & response hashes.
FIXED_NOW = datetime(2026, 12, 1, 15, 0, 0, tzinfo=UTC)
FIXED_NOW_NAIVE = FIXED_NOW.replace(tzinfo=None)

# ~60-word reseller apparel vocabulary for realistic titles & token overlap.
BRANDS = [
    "Nike", "Patagonia", "Levi's", "Carhartt", "Lululemon",
    "Pendleton", "Zara", "Ralph Lauren", "The North Face", "Free People",
    "Madewell", "Anthropologie", "Adidas", "Columbia", "J.Crew",
]
GENDERS = ["Women's", "Men's", "Unisex"]
ADJECTIVES = [
    "Vintage", "Classic", "Slim", "Relaxed", "Oversized",
    "Lightweight", "Quilted", "Cropped", "Distressed", "Woven",
    "Thermal", "Stretch", "Ribbed", "Graphic", "Essential",
]
COLORS = [
    "Black", "Navy", "Blue", "Olive", "Gray",
    "Charcoal", "Cream", "Burgundy", "Forest Green", "Tan",
]
MATERIALS = [
    "Fleece", "Denim", "Wool", "Cotton", "Linen",
    "Corduroy", "Nylon", "Flannel", "Cashmere", "Canvas",
]
GARMENTS = [
    "Jacket", "Hoodie", "Jeans", "Shirt", "Dress",
    "Sweater", "Pants", "Shorts", "Vest", "Cardigan",
    "Pullover", "Coat", "Tee", "Blazer", "Skirt",
]
SIZES = ["XS", "S", "M", "L", "XL", "XXL", "28", "30", "32x30", "8", "10"]
CATEGORIES = [
    "Women > Tops > Sweaters",
    "Women > Jackets & Coats > Fleece Jackets",
    "Men > Shirts > Casual Button-Down Shirts",
    "Men > Jeans > Straight",
    "Women > Dresses > Midi",
    "Men > Outerwear > Jackets",
    "Women > Activewear > Hoodies",
    "Men > Pants > Chinos",
]
MARKETPLACES = ("ebay", "poshmark", "mercari", "depop")
LABELS = ("Fall Thrift", "Bin A", "Winter Drop", "Premium", "Estate Lot", "Clearance")


def _make_heavy_native_forms(title: str, brand: str, size: str, price: float, idx: int) -> dict[str, Any]:
    """Realistic ~16 KB `_native_forms` payload mirroring cached marketplace schemas."""
    # Realistic option lists & cached form fields that trigger Postgres TOAST compression.
    fields = [
        {
            "key": f"field_{n}",
            "path": f"ebay_specifics.Aspect_{n}",
            "label": f"Aspect {n}",
            "type": "select",
            "required": n < 3,
            "value": brand if n == 0 else size if n == 1 else f"Val-{idx % 12}",
            "options": [f"Option {k} for {brand} {n}" for k in range(25)],
        }
        for n in range(18)
    ]
    return {
        "ebay": {
            "marketplace": "ebay",
            "category_id": "15687",
            "captured_at": "2026-11-01T12:00:00Z",
            "fields": fields,
        },
        "poshmark": {
            "marketplace": "poshmark",
            "category_id": "01008c10d97b4e1245005764/07008c10d97b4e1245005764/33009813d97b4e3995005764",
            "captured_at": "2026-11-01T12:00:00Z",
            "fields": fields[:8],
        },
        "mercari": {
            "marketplace": "mercari",
            "category_id": "1934",
            "captured_at": "2026-11-01T12:00:00Z",
            "fields": fields[:6],
        },
    }


def _make_listing_json(
    title: str,
    brand: str,
    size: str,
    color: str,
    category: str,
    department: str,
    price: float,
    cost: float | None,
    sku: str,
    idx: int,
) -> dict[str, Any]:
    return {
        "title": title,
        "description": (
            f"{title}. Brand: {brand}. Size: {size}. Color: {color}. "
            "Pre-owned in great condition, clean and ready to ship. "
            "Measurements shown in photos; smoke-free home."
        ),
        "brand": brand,
        "condition": "Pre-Owned - Good",
        "size": size,
        "price": price,
        "cost": cost,
        "quantity": 1,
        "sku": sku,
        "department": department,
        "category_path": category,
        "category": category.split(" > ")[-1],
        "primaryColor": color,
        "weight_oz": 14,
        "package_dimensions_in": "12x9x3",
        "tags": [brand.lower().replace(" ", ""), color.lower(), department.lower(), "resell"],
        "direct_category_ids": {
            "poshmark": "01008c10d97b4e1245005764/07008c10d97b4e1245005764/33009813d97b4e3995005764",
            "mercari": "1934",
            "depop": "menswear_tshirts",
            "ebay": "15687",
            "ebay_path": "Clothing, Shoes & Accessories > Men > Men's Clothing > Shirts > T-Shirts",
        },
        "poshmark_specifics": {
            "brand": brand,
            "condition": "Pre-Owned - Good",
            "colors": [color],
            "price": price,
            "categoryPath": category,
        },
        "ebay_specifics": {
            "Brand": brand,
            "Size": size,
            "condition": "USED_GOOD",
            "price": round(price * 1.05, 2) if idx % 7 == 0 else price,
            "categoryPath": category,
        },
        "mercari_specifics": {
            "shipsFrom": "70125",
            "shippingClassId": "2550",
            "package": {"fitsShoebox": "no", "pounds": 1},
            "price": price,
        },
        "depop_specifics": {
            "parcelSize": "Medium",
            "colour": [color.lower()],
            "price": price,
        },
        "_native_forms": _make_heavy_native_forms(title, brand, size, price, idx),
    }


def seed_shop(db, *, num_items: int = 1000) -> dict[str, Any]:
    """Seed a deterministic realistic reseller shop."""
    from anteroom.models.automation import (
        Automation,
        AutomationApplication,
        ItemPriceBaseline,
    )
    from anteroom.models.business_expense import BusinessExpense
    from anteroom.models.conversation import Conversation, Photo
    from anteroom.models.home import SellerGoal
    from anteroom.models.job import Job, JobEvent
    from anteroom.models.listing import Listing, ListingRevision
    from anteroom.models.marketplace_listing import MarketplaceListing
    from anteroom.models.marketplace_sale import MarketplaceSale
    from anteroom.models.sourcing import SourceBox
    from anteroom.services.sales_ledger import order_basis

    rng = random.Random(2798)

    # 1. Source boxes (10 boxes)
    box_ids: list[str] = []
    for b in range(10):
        box_id = f"box-{b:03d}"
        box_ids.append(box_id)
        db.add(SourceBox(
            id=box_id,
            store="ThredUp" if b % 2 == 0 else "Helpsy",
            title=f"Wholesale Apparel Box #{b + 1}",
            price=180.0 + b * 15.0,
            shipping=22.0,
            pieces=25,
            unsellable=2,
            bought_at=FIXED_NOW_NAIVE - timedelta(days=90 + b * 10),
            created_at=FIXED_NOW_NAIVE - timedelta(days=90 + b * 10),
        ))

    # 2. Label-linked & general business expenses
    for e_idx, lbl in enumerate(LABELS[:3]):
        db.add(BusinessExpense(
            id=f"exp-lbl-{e_idx:03d}",
            incurred_date=(FIXED_NOW - timedelta(days=45 + e_idx * 15)).date(),
            amount_cents=25000 + e_idx * 5000,
            currency="USD",
            category="inventory",
            vendor="Goodwill Bins",
            description=f"Sourcing haul for {lbl}",
            notes="",
            accounting_type="cogs",
            label=lbl,
        ))
    db.add(BusinessExpense(
        id="exp-sup-001",
        incurred_date=(FIXED_NOW - timedelta(days=20)).date(),
        amount_cents=4899,
        currency="USD",
        category="shipping_supplies",
        vendor="Uline",
        description="Poly mailers 10x13",
        notes="",
        accounting_type="expense",
        label=None,
    ))

    # 3. Seller goals
    for gid, period, metric, target in (
        ("goal-1", "monthly", "profit", 2500.0),
        ("goal-2", "weekly", "listings", 40.0),
        ("goal-3", "monthly", "sales", 4500.0),
        ("goal-4", "quarterly", "sell_through_rate", 45.0),
    ):
        db.add(SellerGoal(
            id=gid,
            period=period,
            metric=metric,
            target=target,
            label=None,
            created_at=FIXED_NOW_NAIVE - timedelta(days=30),
            updated_at=FIXED_NOW_NAIVE - timedelta(days=30),
        ))

    # 4. Automation record for cooldown lookups
    auto_id = "auto-bench-001"
    db.add(Automation(
        id=auto_id,
        name="Drop 15% after 30 days",
        prompt="Drop price 15% on active items listed over 30 days",
        status="active",
        timezone="UTC",
        schedule={"kind": "weekly", "weekdays": [1], "time": "09:00"},
        filters={"min_age_days": 30},
        actions=[{"type": "price", "mode": "percent", "value": 15, "floor": 12.0, "repeat": "step"}],
        marketplaces=["poshmark", "ebay"],
        price_repeat="step",
        created_at=FIXED_NOW_NAIVE - timedelta(days=60),
        updated_at=FIXED_NOW_NAIVE - timedelta(days=60),
    ))
    db.flush()

    # 5. Conversations, Listings, Revisions, Photos, MarketplaceListings, Sales, Jobs
    n_active = int(num_items * 0.50)
    n_sold = int(num_items * 0.35)
    n_draft = num_items - n_active - n_sold
    statuses = ["active"] * n_active + ["sold"] * n_sold + ["draft"] * n_draft
    rng.shuffle(statuses)

    # Pre-generate base titles, with ~5% intentional near-duplicates so
    # similar_items.find_similar genuinely finds duplicate candidates & pairs.
    generated_specs: list[tuple[str, str, str, str, str, str]] = []
    for i in range(num_items):
        if i >= 20 and i % 20 == 0:
            # Near-duplicate of an earlier item (same or 1-word-tweaked title, same brand & size)
            orig_title, brand, size, color, cat, dept = generated_specs[i - 17]
            if i % 40 == 0:
                title = orig_title
            else:
                title = orig_title + " Classic"
            generated_specs.append((title, brand, size, color, cat, dept))
        else:
            brand = rng.choice(BRANDS)
            gender = rng.choice(GENDERS)
            adj = rng.choice(ADJECTIVES)
            color = rng.choice(COLORS)
            mat = rng.choice(MATERIALS)
            garment = rng.choice(GARMENTS)
            size = rng.choice(SIZES)
            cat = rng.choice(CATEGORIES)
            dept = "Men" if gender == "Men's" else "Women"
            title = f"{brand} {gender} {adj} {color} {mat} {garment} Size {size}"
            generated_specs.append((title, brand, size, color, cat, dept))

    active_ids: list[str] = []
    all_conv_ids: list[str] = []

    for i in range(num_items):
        conv_id = f"conv-{i:04d}"
        all_conv_ids.append(conv_id)
        status = statuses[i]
        if status == "active":
            active_ids.append(conv_id)
        title, brand, size, color, category, dept = generated_specs[i]
        age_days = rng.randint(0, 180)
        created_at = FIXED_NOW_NAIVE - timedelta(days=age_days + rng.randint(1, 5))
        listed_at = FIXED_NOW_NAIVE - timedelta(days=age_days)
        price = round(rng.uniform(16.0, 145.0), 2)
        cost = round(price * rng.uniform(0.15, 0.35), 2) if i % 5 != 0 else None
        sku = f"BIN-{i // 50 + 1:02d}-{i % 50:03d}" if i % 10 != 0 else ""
        box_id = box_ids[i % len(box_ids)] if i % 3 == 0 else None
        item_labels = [LABELS[i % len(LABELS)]]
        if i % 4 == 0:
            item_labels.append(LABELS[(i + 2) % len(LABELS)])

        notes_dict: dict[str, Any] = {
            "sku": sku,
            "vendooLabels": ", ".join(item_labels),
            "sellerNotes": f"Shelf {i // 25 + 1}, bin {i % 25 + 1}",
        }
        if cost is not None:
            notes_dict["cog"] = str(cost)
        if status in ("active", "sold"):
            notes_dict["vendooDates"] = {"listed": listed_at.isoformat() + "Z"}
            notes_dict["vendooMarketplaces"] = ["poshmark", "ebay"]

        conv = Conversation(
            id=conv_id,
            title=title,
            notes=json.dumps(notes_dict),
            box_id=box_id,
            status=status,
            favorite=(i % 15 == 0),
            created_at=created_at,
            updated_at=listed_at + timedelta(hours=2),
            settled_at=(listed_at + timedelta(days=rng.randint(1, max(1, age_days)))) if status == "sold" else None,
        )
        db.add(conv)
        db.flush()

        # 1 or 2 revisions (older price slightly higher for ~40% of items)
        rev1_id = f"rev-{i:04d}-1"
        listing_doc = _make_listing_json(
            title, brand, size, color, category, dept, price, cost, sku, i,
        )
        if i % 2 == 0:
            rev0_id = f"rev-{i:04d}-0"
            orig_doc = dict(listing_doc)
            orig_doc["price"] = round(price * 1.15, 2)
            db.add(ListingRevision(
                id=rev0_id,
                conversation_id=conv_id,
                listing_json=orig_doc,
                inventory_quantity=1,
                source="model",
                created_at=created_at,
            ))
            parent_id = rev0_id
        else:
            parent_id = None

        db.add(ListingRevision(
            id=rev1_id,
            conversation_id=conv_id,
            listing_json=listing_doc,
            inventory_quantity=1,
            source="user_form",
            parent_revision_id=parent_id,
            created_at=listed_at,
        ))
        db.add(Listing(
            conversation_id=conv_id,
            current_revision_id=rev1_id,
            validation_status="valid",
            updated_at=listed_at,
        ))

        # Baseline price for ~30% of items (leaves ~70% to exercise revision fallback)
        if i % 3 == 0:
            db.add(ItemPriceBaseline(
                conversation_id=conv_id,
                original_price=round(price * 1.10, 2),
                created_at=created_at,
            ))

        # Cooldown applications for ~10% of items
        if i % 10 == 0:
            db.add(AutomationApplication(
                id=f"app-{i:04d}",
                automation_id=auto_id,
                conversation_id=conv_id,
                listed_at=listed_at,
                applied_at=FIXED_NOW_NAIVE - timedelta(days=rng.randint(5, 45)),
            ))

        # 3 photos per item (with 3 shared checksum pairs for similar_items)
        for p in range(3):
            if p == 0 and i in (10, 11, 50, 51, 90, 91):
                checksum = f"shared-chk-{i // 10:02d}"
            else:
                checksum = f"chk-{i:04d}-{p}"
            db.add(Photo(
                id=f"photo-{i:04d}-{p}",
                conversation_id=conv_id,
                original_filename=f"img_{p}.jpg",
                stored_filename=f"img_{i:04d}_{p}.jpg",
                mime_type="image/jpeg",
                size_bytes=42000,
                display_order=p,
                checksum=checksum,
                created_at=created_at,
            ))

        # Marketplace listings for active & sold items
        if status in ("active", "sold"):
            n_markets = 2 + (i % 3)  # 2, 3, or 4 marketplaces
            item_markets = MARKETPLACES[:n_markets]
            for m_idx, market in enumerate(item_markets):
                ml_state = "published" if status == "active" else "not_saved"
                if status == "active" and i % 40 == 5 and m_idx == 0:
                    ml_state = "unknown"
                ml_price = round(price * 1.08, 2) if (i % 9 == 0 and market == "ebay") else price
                db.add(MarketplaceListing(
                    id=f"ml-{i:04d}-{market}",
                    conversation_id=conv_id,
                    marketplace=market,
                    state=ml_state,
                    listing_id=f"{market}-item-{i:05d}",
                    listing_url=f"https://example.com/{market}/{i:05d}",
                    revision_id=rev1_id,
                    listed_price=ml_price,
                    error="Missing required item specific" if ml_state == "unknown" else None,
                    listed_at=listed_at,
                    created_at=listed_at,
                    updated_at=listed_at,
                ))

            # Completed publish job + event
            job_id = f"job-{i:04d}"
            db.add(Job(
                id=job_id,
                conversation_id=conv_id,
                approved_revision_id=rev1_id,
                status="failed" if (status == "active" and i % 50 == 7) else "completed",
                current_step="native_poshmark_publish",
                last_error="Timed out waiting for response" if (status == "active" and i % 50 == 7) else None,
                listing_snapshot={"title": title, "price": price},
                created_at=listed_at,
                updated_at=listed_at,
            ))
            db.flush()
            db.add(JobEvent(
                id=f"je-{i:04d}",
                job_id=job_id,
                event_type="native_result",
                step="native_poshmark_publish",
                payload={"ok": True, "action": "publish", "state": "published", "marketplace": "poshmark"},
                created_at=listed_at,
            ))

        # MarketplaceSale for sold items
        if status == "sold":
            sold_market = MARKETPLACES[i % len(MARKETPLACES)]
            days_to_sell = rng.randint(1, max(1, min(age_days, 120)))
            sold_at = min(FIXED_NOW_NAIVE - timedelta(hours=1), listed_at + timedelta(days=days_to_sell))
            sold_price = round(price * rng.uniform(0.80, 1.0), 2)
            fees = round(sold_price * 0.15, 2)
            ship_credit = 7.97 if sold_market != "poshmark" else 0.0
            ship_cost = 6.25 if sold_market != "poshmark" else 0.0
            sale = MarketplaceSale(
                id=f"sale-{i:04d}",
                marketplace=sold_market,
                order_id=f"ORD-{i:06d}",
                line_id="1",
                listing_id=f"{sold_market}-item-{i:05d}",
                quantity=1,
                order_status="paid",
                order_updated_at=sold_at,
                order_observed_at=sold_at,
                conversation_id=conv_id,
                state="dismissed",
                sold_at=sold_at,
                received_at=sold_at,
                resolved_at=sold_at,
                source="marketplace",
                financial_revision=1,
            )
            # Leave ~10% incomplete financials for realism
            fin: dict[str, Any] = {
                "currency": "USD",
                "item_revenue": f"{sold_price:.2f}",
                "shipping_credit": f"{ship_credit:.2f}",
                "refunds": None,
                "fees": f"{fees:.2f}" if i % 10 != 0 else None,
                "shipping_cost": f"{ship_cost:.2f}" if i % 12 != 0 else None,
                "item_cost": f"{cost:.2f}" if cost is not None else None,
                "order_basis": order_basis(sale),
                "updated_at": sold_at.replace(tzinfo=UTC).isoformat(),
                "source": "seller",
            }
            sale.financials = fin
            db.add(sale)

        if (i + 1) % 250 == 0:
            db.flush()

    db.commit()
    return {
        "num_items": num_items,
        "active_ids": active_ids,
        "all_conv_ids": all_conv_ids,
        "auto_id": auto_id,
    }


def _canonical_hash(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _normalize_for_parity(name: str, payload: Any) -> Any:
    """Strip only inherently clock-varying fields if any remain (clock is pinned anyway)."""
    return payload


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return ordered[idx]


def _comparison_row(name: str, before_row: dict[str, Any], after_row: dict[str, Any]) -> dict[str, Any]:
    """Before/after p50 and p95 together, so a p50 win cannot hide a p95 regression."""
    before_p50, after_p50 = float(before_row["p50_ms"]), float(after_row["p50_ms"])
    before_p95 = float(before_row.get("p95_ms", before_p50))
    after_p95 = float(after_row.get("p95_ms", after_p50))
    return {
        "name": name,
        "before_p50_ms": before_p50,
        "after_p50_ms": after_p50,
        "p50_speedup": before_p50 / after_p50 if after_p50 > 0 else float("inf"),
        "before_p95_ms": before_p95,
        "after_p95_ms": after_p95,
        "p95_speedup": before_p95 / after_p95 if after_p95 > 0 else float("inf"),
        "sql_before": before_row["sql_queries"],
        "sql_after": after_row["sql_queries"],
        "parity_ok": before_row["digest"] == after_row["digest"],
    }


def run_benchmark(
    *,
    num_items: int,
    runs: int,
    use_postgres: bool,
    save_baseline: Path | None,
    verify_baseline: Path | None,
) -> int:
    pg_server = None
    tmp_dir = tempfile.TemporaryDirectory(prefix="anteroom-bench-")
    try:
        # Isolate data directory BEFORE importing anteroom.database so real seller data is never touched.
        os.environ["ANTEROOM_DATA_DIR"] = tmp_dir.name
        from anteroom.database import Base, load_models
        from anteroom.routes import hosted_workspace
        from anteroom.services import (
            automations,
            home_dashboard,
            inventory_analytics,
            listing_sheet,
            mcp_http,
            sales_ledger,
        )
        from anteroom.services.photo_store import LocalPhotoStore

        load_models()
        store = LocalPhotoStore(Path(tmp_dir.name) / "photos")

        if use_postgres:
            from pgserver.postgres_server import get_server

            pg_dir = Path(tmp_dir.name) / "pgdata"
            pg_server = get_server(str(pg_dir))
            uri = pg_server.get_uri()
            if uri.startswith("postgresql://"):
                uri = uri.replace("postgresql://", "postgresql+psycopg://", 1)
            engine = create_engine(uri)
            backend_name = "postgres"
        else:
            db_path = Path(tmp_dir.name) / "bench.db"
            engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
            backend_name = "sqlite"

        Base.metadata.create_all(engine)
        SessionLocal = sessionmaker(bind=engine)

        t_seed0 = time.perf_counter()
        with SessionLocal() as seed_db:
            meta = seed_shop(seed_db, num_items=num_items)
        t_seed = (time.perf_counter() - t_seed0) * 1000.0
        print(f"Seeded {num_items} items on {backend_name} in {t_seed:.0f} ms "
              f"({len(meta['active_ids'])} active)", file=sys.stderr)

        # Query counter + DB connection hold-time instrumentation
        state = {"queries": 0, "checkout_start": None, "hold_ms": 0.0}

        @event.listens_for(engine, "before_cursor_execute")
        def _count_query(_conn, _cursor, _stmt, _params, _context, _execmany):
            state["queries"] += 1

        @event.listens_for(engine, "checkout")
        def _on_checkout(_dbapi_conn, _conn_record, _conn_proxy):
            state["checkout_start"] = time.perf_counter()

        @event.listens_for(engine, "checkin")
        def _on_checkin(_dbapi_conn, _conn_record):
            if state["checkout_start"] is not None:
                state["hold_ms"] += (time.perf_counter() - state["checkout_start"]) * 1000.0
                state["checkout_start"] = None

        # Enable pricing rules so DriftReader actually runs on /api/conversations!
        pricing_rules_sample = {
            "enabled": True,
            "marketplaces": {
                "ebay": {"mode": "percent", "value": 5, "round": "none"},
                "poshmark": {"mode": "percent", "value": 10, "round": "none"},
            },
        }

        active_25 = meta["active_ids"][:25]
        active_50 = meta["active_ids"][:50]
        start_day = date(2025, 12, 1)
        end_day = date(2026, 12, 1)

        preview_plain = {
            "name": "Drop 15% after 30 days",
            "timezone": "UTC",
            "schedule": {"kind": "weekly", "weekdays": [1], "time": "09:00"},
            "filters": {"min_age_days": 30},
            "actions": [{"type": "price", "mode": "percent", "value": 15, "floor": 12.0}],
            "marketplaces": ["poshmark", "ebay"],
        }
        preview_filtered = {
            **preview_plain,
            "filters": {"min_age_days": 30, "brand": "patagonia", "category": "jacket"},
        }

        def _call_conversations_desktop(db):
            from starlette.requests import Request
            from anteroom.routes.conversations import list_conversations

            req = Request({"type": "http", "method": "GET", "path": "/api/conversations", "headers": []})
            result = list_conversations(req, db)
            if hasattr(result, "body"):
                return json.loads(result.body)
            return [item.model_dump(mode="json") if hasattr(item, "model_dump") else item for item in result]

        def _call_conversations_hosted(db):
            return hosted_workspace.inventory_response(db)

        benchmarks: list[tuple[str, Any]] = [
            (
                "POST /api/automations/preview (no filter)",
                lambda db: automations.preview(db, preview_plain, now=FIXED_NOW),
            ),
            (
                "POST /api/automations/preview (brand+category)",
                lambda db: automations.preview(db, preview_filtered, now=FIXED_NOW),
            ),
            (
                "GET /api/listing-sheet (25 poshmark)",
                lambda db: listing_sheet.for_listings(db, "poshmark", active_25),
            ),
            (
                "GET /api/listing-sheet (50 poshmark)",
                lambda db: listing_sheet.for_listings(db, "poshmark", active_50),
            ),
            (
                "GET /api/home",
                lambda db: home_dashboard.home_summary(db, tz_name="UTC", now=FIXED_NOW),
            ),
            (
                "GET /api/home/attention",
                lambda db: home_dashboard.attention_inbox(db, now=FIXED_NOW),
            ),
            (
                "GET /api/conversations (hosted rebuild)",
                _call_conversations_hosted,
            ),
            (
                "GET /api/conversations (desktop)",
                _call_conversations_desktop,
            ),
            (
                "GET /api/analytics (12m)",
                lambda db: inventory_analytics.inventory_analytics(
                    db, range_id="12m", now=FIXED_NOW, tz_name="UTC", release=True,
                ),
            ),
            (
                "GET /api/sales-ledger (12m)",
                lambda db: sales_ledger.list_sales(
                    db, start_day, end_day, tz_name="UTC", release=True,
                ),
            ),
            (
                "MCP search_inventory (page 25)",
                lambda db: mcp_http._tool_search_inventory(db, {"limit": 25, "offset": 0}),
            ),
            (
                "MCP search_inventory (status=draft)",
                lambda db: mcp_http._tool_search_inventory(db, {"status": "draft", "limit": 25}),
            ),
            (
                "MCP search_inventory (status=sold)",
                lambda db: mcp_http._tool_search_inventory(db, {"status": "sold", "limit": 25}),
            ),
            (
                "MCP search_inventory (query=Carhartt)",
                lambda db: mcp_http._tool_search_inventory(db, {"query": "Carhartt", "limit": 25}),
            ),
            (
                "MCP search_inventory (active+query)",
                lambda db: mcp_http._tool_search_inventory(
                    db, {"status": "active", "query": "Patagonia", "limit": 25},
                ),
            ),
            (
                "MCP search_inventory (marketplace=ebay)",
                lambda db: mcp_http._tool_search_inventory(db, {"marketplace": "ebay", "limit": 25}),
            ),
        ]

        results: dict[str, dict[str, Any]] = {}
        payloads_for_parity: dict[str, str] = {}

        with (
            patch("anteroom.services.photo_store._store", store),
            patch("anteroom.services.pricing_rules.active_rules", return_value=pricing_rules_sample),
            patch("anteroom.services.price_consistency.active_rules", return_value=pricing_rules_sample),
            patch("anteroom.services.marketplace_accounts.status", return_value={"accounts": {}}),
        ):
            for name, fn in benchmarks:
                # 1 warm-up run (also captures parity digest)
                with SessionLocal() as db:
                    sample_out = fn(db)
                digest = _canonical_hash(_normalize_for_parity(name, sample_out))
                payloads_for_parity[name] = digest

                times_ms: list[float] = []
                query_counts: list[int] = []
                hold_times_ms: list[float] = []

                for _ in range(runs):
                    # Clear analytics cache between runs so we measure honest cold/post-write cost
                    with inventory_analytics._inputs_lock:
                        inventory_analytics._inputs_cache.clear()
                    state["queries"] = 0
                    state["hold_ms"] = 0.0
                    state["checkout_start"] = None

                    t0 = time.perf_counter()
                    with SessionLocal() as db:
                        out = fn(db)
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    if state["checkout_start"] is not None:
                        state["hold_ms"] += (time.perf_counter() - state["checkout_start"]) * 1000.0
                        state["checkout_start"] = None

                    assert _canonical_hash(out) == digest, f"Non-deterministic output in {name}!"
                    times_ms.append(elapsed_ms)
                    query_counts.append(state["queries"])
                    hold_times_ms.append(state["hold_ms"])

                p50 = round(statistics.median(times_ms), 2)
                p95 = round(_percentile(times_ms, 95), 2)
                hold_p50 = round(statistics.median(hold_times_ms), 2)
                q_count = int(statistics.median(query_counts))
                results[name] = {
                    "p50_ms": p50,
                    "p95_ms": p95,
                    "db_hold_p50_ms": hold_p50,
                    "sql_queries": q_count,
                    "digest": digest,
                }
                print(
                    f"{name:48s} | p50={p50:8.2f} ms | p95={p95:8.2f} ms | "
                    f"db_hold={hold_p50:7.2f} ms | SQL={q_count:5d} | sha={digest[:12]}"
                )

        report = {
            "backend": backend_name,
            "num_items": num_items,
            "runs": runs,
            "results": results,
        }

        if save_baseline is not None:
            save_baseline.write_text(json.dumps(report, indent=2) + "\n")
            print(f"\nSaved baseline to {save_baseline}", file=sys.stderr)

        if verify_baseline is not None:
            before = json.loads(verify_baseline.read_text())
            mismatches: list[str] = []
            print("\n=== BEFORE vs AFTER COMPARISON ===")
            print(f"{'Endpoint':48s} | {'p50 B->A (ms)':>17s} | {'p50 x':>7s} | {'p95 B->A (ms)':>17s} | {'p95 x':>7s} | {'SQL B->A':>12s} | {'Parity':>6s}")
            print("-" * 137)
            for name, after_row in results.items():
                before_row = before["results"].get(name)
                if before_row is None:
                    continue
                row = _comparison_row(name, before_row, after_row)
                parity_ok = row["parity_ok"]
                if not parity_ok:
                    mismatches.append(name)
                print(
                    f"{name:48s} | {row['before_p50_ms']:8.2f}->{row['after_p50_ms']:<8.2f} | "
                    f"{row['p50_speedup']:6.2f}x | "
                    f"{row['before_p95_ms']:8.2f}->{row['after_p95_ms']:<8.2f} | "
                    f"{row['p95_speedup']:6.2f}x | "
                    f"{row['sql_before']:5d}->{row['sql_after']:<5d} | {'OK' if parity_ok else 'DIFF!!'}"
                )
            if mismatches:
                print(f"\nERROR: Response parity mismatch on: {mismatches}", file=sys.stderr)
                return 1
            print("\nAll response digests matched 100%!", file=sys.stderr)
        return 0
    finally:
        if pg_server is not None:
            pg_server.cleanup()
        tmp_dir.cleanup()


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark Anteroom's slowest API hotpaths.")
    parser.add_argument("--items", type=int, default=1000, help="Number of seeded items (default: 1000)")
    parser.add_argument("--runs", type=int, default=5, help="Measured runs per endpoint (default: 5)")
    parser.add_argument("--postgres", action="store_true", help="Run against disposable pgserver Postgres 16")
    parser.add_argument("--save-baseline", type=Path, default=None, help="Save JSON baseline report to path")
    parser.add_argument("--verify-baseline", type=Path, default=None, help="Compare against saved JSON baseline and assert response parity")
    args = parser.parse_args()
    return run_benchmark(
        num_items=args.items,
        runs=args.runs,
        use_postgres=args.postgres,
        save_baseline=args.save_baseline,
        verify_baseline=args.verify_baseline,
    )


if __name__ == "__main__":
    raise SystemExit(main())
