"""Tests for wholesale sourcing catalog sync, COG > 0 sourcing profile, and MCP sourcing tools (#2865)."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from test_hosted_drafts import BOB, cloud, headers  # noqa: F401
from test_seller_sessions import USER_ID, jwks, signing_keys  # noqa: F401

from anteroom.database import Base, SessionLocal, load_models
from anteroom.main import app
from anteroom.models.conversation import Conversation
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.models.sourcing_lot import SourcingLot
from anteroom.services import sales_ledger, sourcing, sourcing_catalog

SOURCING_TOOLS = {"get_sourcing_profile", "search_sourcing_lots", "get_sourcing_lot", "get_sourcing_lot_photos"}
NOW = datetime.now(UTC)


def _call(client: TestClient, name: str, arguments: dict | None = None, extra_headers: dict | None = None):
    resp = client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments or {}}},
        headers=extra_headers or {},
    )
    assert resp.status_code == 200, resp.text
    result = resp.json()["result"]
    text = result["content"][0]["text"]
    if result.get("isError"):
        return {"error": text}, True
    return json.loads(text), False


def _tool_names(client: TestClient, extra_headers: dict | None = None) -> set[str]:
    resp = client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers=extra_headers or {},
    )
    assert resp.status_code == 200, resp.text
    return {tool["name"] for tool in resp.json()["result"]["tools"]}


@pytest.fixture(autouse=True)
def _clean_tables():
    def clean():
        load_models()
        with SessionLocal() as db:
            for table in reversed(Base.metadata.sorted_tables):
                db.execute(table.delete())
            db.commit()

    clean()
    yield
    clean()


def _seed_sold_item(
    db,
    *,
    conv_id: str,
    title: str,
    brand: str,
    category: str,
    cost: float | None,
    sale_price: float,
    fees: float = 3.0,
    marketplace: str = "depop",
    days_ago: int = 10,
    user_id: str | None = None,
) -> None:
    sold_at = NOW - timedelta(days=days_ago)
    created_at = sold_at - timedelta(days=12)
    extra = {"user_id": user_id} if user_id else {}
    conv = Conversation(
        id=conv_id,
        title=title,
        status="sold",
        created_at=created_at,
        updated_at=sold_at,
        **extra,
    )
    rev_id = f"rev-{conv_id}"
    listing_data = {
        "title": title,
        "brand": brand,
        "category_path": category,
        "price": sale_price,
        "cost": cost,
    }
    rev = ListingRevision(
        id=rev_id,
        conversation_id=conv_id,
        listing_json=listing_data,
        source="user",
        created_at=created_at,
        **extra,
    )
    listing = Listing(
        conversation_id=conv_id,
        current_revision_id=rev_id,
        updated_at=sold_at,
        **extra,
    )
    sale = MarketplaceSale(
        id=f"sale-{conv_id}",
        conversation_id=conv_id,
        marketplace=marketplace,
        order_id=f"ord-{conv_id}",
        line_id="1",
        quantity=1,
        order_status="paid",
        sold_at=sold_at,
        received_at=sold_at,
        state="dismissed",
        **extra,
    )
    sale.financials = {
        "currency": "USD",
        "item_revenue": f"{sale_price:.2f}",
        "shipping_credit": "0.00",
        "refunds": "0.00",
        "fees": f"{fees:.2f}",
        "shipping_cost": "0.00",
        "item_cost": f"{cost:.2f}" if cost is not None else None,
        "order_basis": sales_ledger.order_basis(sale),
        "source": "seller",
    }
    db.add_all([conv, rev, listing, sale])


def _sample_papercrane_html() -> str:
    payload = [
        {
            "id": "87b000c9-7797-4c5f-9e49-93e285d872c1",
            "title": "Mixed Sweater Bundle 11Pc",
            "status": "active",
            "slug": "mixed-sweater-bundle-11pc-87b000c9-7797-4c5f-9e49-93e285d872c1",
            "category": "Tops",
            "department": "unisex",
            "conditionGrade": "a",
            "seller": "braedansvintage",
            "state": "Oregon",
            "sizeRange": "M L XL",
            "priceCents": 3300,
            "moqCount": 11,
            "weightOz": 320,
            "boxCount": 1,
            "shippingCents": 0,
            "savesCount": 12,
            "postedAt": "2026-12-08T12:00:00+00:00",
            "description": "11 Grade A vintage sweaters.",
            "img": "https://cdn.example.com/sweater-1.jpg",
            "images": ["https://cdn.example.com/sweater-1.jpg", "https://cdn.example.com/sweater-2.jpg"],
            "videoUrl": "https://cdn.example.com/sweater.mp4",
            "videos": ["https://cdn.example.com/sweater.mp4"],
        },
        {
            "id": "ce3485dc-cafb-4960-bcb3-eb2ba14d7213",
            "title": "FLANNEL / LONG SLEEVE BUNDLE",
            "status": "active",
            "slug": "flannel-long-sleeve-bundle-ce3485dc-cafb-4960-bcb3-eb2ba14d7213",
            "category": "Tops",
            "department": "menswear",
            "conditionGrade": "b",
            "seller": "11_11supply",
            "state": "Ohio",
            "sizeRange": "S M L XL XXL",
            "priceCents": 8000,
            "moqCount": 16,
            "weightOz": 256,
            "boxCount": 1,
            "shippingCents": 0,
            "savesCount": 21,
            "postedAt": "2026-12-07T12:00:00+00:00",
            "description": "Orvis, Woolrich, L.L. Bean, Carhartt flannels.",
            "img": "https://cdn.example.com/flannel-1.jpg",
            "images": ["https://cdn.example.com/flannel-1.jpg"],
            "videoUrl": "https://cdn.example.com/flannel.mp4",
            "videos": ["https://cdn.example.com/flannel.mp4"],
        },
        {
            "id": "00000000-0000-4000-8000-000000000003",
            "title": "Already Sold Bundle",
            "status": "sold",
            "slug": "already-sold-bundle-00000000-0000-4000-8000-000000000003",
            "category": "Outerwear",
            "conditionGrade": "a",
            "priceCents": 2000,
            "moqCount": 10,
        },
    ]
    escaped = json.dumps(payload).replace('"', '\\"')
    return f'<html><body><script>self.__next_f.push([1,"{escaped}"])</script></body></html>'


def test_parse_papercrane_html_and_upsert_lifecycle():
    lots = sourcing_catalog.parse_papercrane_html(_sample_papercrane_html())
    assert len(lots) == 2
    by_ext = {lot["external_id"]: lot for lot in lots}
    sweater = by_ext["87b000c9-7797-4c5f-9e49-93e285d872c1"]
    assert sweater["title"] == "Mixed Sweater Bundle 11Pc"
    assert sweater["grade"] == "a"
    assert sweater["price_cents"] == 3300
    assert sweater["est_shipping_cents"] == 2500  # 12 + 20 * 0.65 = $25.00
    assert sweater["est_landed_cents"] == 3300 + 2500 + round((3300 + 2500) * 0.03)
    assert sweater["videos_json"] == ["https://cdn.example.com/sweater.mp4"]

    t1 = NOW - timedelta(hours=3)
    t2 = NOW
    with SessionLocal() as db:
        first = sourcing_catalog.upsert_catalog_lots(db, "papercrane", lots, now=t1)
        db.commit()
        assert first == {"active": 2, "new": 2, "updated": 0, "marked_inactive": 0}

        # Second sync drops the flannel lot: it should be marked inactive while sweater preserves first_seen_at.
        second = sourcing_catalog.upsert_catalog_lots(db, "papercrane", [sweater], now=t2)
        db.commit()
        assert second == {"active": 1, "new": 0, "updated": 1, "marked_inactive": 1}

        row_sweater = db.get(SourcingLot, "papercrane:87b000c9-7797-4c5f-9e49-93e285d872c1")
        row_flannel = db.get(SourcingLot, "papercrane:ce3485dc-cafb-4960-bcb3-eb2ba14d7213")
        assert row_sweater is not None and row_sweater.status == "active"
        assert row_sweater.first_seen_at.replace(tzinfo=None) == t1.replace(tzinfo=None)
        assert row_flannel is not None and row_flannel.status == "inactive"

        # Empty parse must never wipe existing active rows.
        empty = sourcing_catalog.upsert_catalog_lots(db, "papercrane", [], now=t2)
        assert empty["active"] == 0
        assert db.get(SourcingLot, "papercrane:87b000c9-7797-4c5f-9e49-93e285d872c1").status == "active"


def test_mcp_sourcing_tools_profile_excludes_zero_cog_and_ranks_lots():
    with SessionLocal() as db:
        # 5 sourced sweater/flannel sales (COG > 0)
        for i in range(5):
            _seed_sold_item(
                db,
                conv_id=f"sourced-{i}",
                title=f"Vintage 90s Wool Sweater {i}",
                brand="L.L. Bean" if i < 3 else "Orvis",
                category="Women > Sweaters",
                cost=3.50,
                sale_price=18.00,
                fees=4.00,
                days_ago=5 + i,
            )
        # 2 zero-COG personal closet sales at high prices that MUST NOT inflate comps
        for i in range(2):
            _seed_sold_item(
                db,
                conv_id=f"closet-{i}",
                title=f"Personal Closet Designer Sweater {i}",
                brand="Gucci",
                category="Women > Sweaters",
                cost=0.0,
                sale_price=120.00,
                fees=15.00,
                days_ago=3,
            )
        # 1 active sourced listing so active_inventory_count and r.stock are exercised
        db.add_all([
            Conversation(id="active-0", title="Active Vintage Sweater", status="active", created_at=NOW, updated_at=NOW),
            ListingRevision(
                id="rev-active-0",
                conversation_id="active-0",
                listing_json={"title": "Active Vintage Sweater", "brand": "L.L. Bean", "category_path": "Women > Sweaters", "price": 22.0, "cost": 4.0},
                source="user",
                created_at=NOW,
            ),
            Listing(conversation_id="active-0", current_revision_id="rev-active-0", updated_at=NOW),
            MarketplaceListing(
                conversation_id="active-0",
                marketplace="ebay",
                state="published",
                listing_id="eb-active-0",
                revision_id="rev-active-0",
                listed_price=22.0,
                listed_at=NOW - timedelta(days=3),
            ),
        ])
        lots = sourcing_catalog.parse_papercrane_html(_sample_papercrane_html())
        sourcing_catalog.upsert_catalog_lots(db, "papercrane", lots, now=NOW)
        db.commit()

    client = TestClient(app)
    assert SOURCING_TOOLS <= _tool_names(client)

    profile, is_err = _call(client, "get_sourcing_profile", {"range_days": 90})
    assert not is_err
    assert profile["sourced_orders_count"] == 5
    assert profile["excluded_zero_cog_orders"] == 2
    assert profile["active_inventory_count"] == 1
    assert profile["avg_active_cog_usd"] == 4.0
    assert profile["avg_sale_price_usd"] == 18.0
    assert profile["avg_net_before_cog_usd"] == 14.0
    assert profile["top_brands"][0]["brand"] == "L.L. Bean"

    search, is_err = _call(client, "search_sourcing_lots", {"grades": ["a", "b"], "max_landed_per_pc": 7.50})
    assert not is_err
    assert search["total_active_lots"] == 2
    assert search["matched_count"] == 2
    # Sweater lot ($5.43/pc landed) should outrank flannel lot ($6.58/pc landed) on ROI.
    assert search["lots"][0]["external_id"] == "87b000c9-7797-4c5f-9e49-93e285d872c1"
    assert search["lots"][0]["projection"]["fit_tier"] == "strong"
    assert search["lots"][0]["projection"]["projected_roi_pct"] > 100.0
    assert search["lots"][0]["projection"]["offer_guidance"]["recommended_action"] in ("buy_outright", "make_offer")

    # Grade filter restricts to Grade A only
    grade_a, is_err = _call(client, "search_sourcing_lots", {"grades": ["a"]})
    assert not is_err
    assert grade_a["matched_count"] == 1

    # get_sourcing_lot returns full description + media URLs
    detail, is_err = _call(client, "get_sourcing_lot", {"lot_id": "87b000c9-7797-4c5f-9e49-93e285d872c1"})
    assert not is_err
    assert detail["images"] == ["https://cdn.example.com/sweater-1.jpg", "https://cdn.example.com/sweater-2.jpg"]
    assert detail["videos"] == ["https://cdn.example.com/sweater.mp4"]
    assert "Grade A vintage sweaters" in detail["description"]
    assert detail["projection"]["offer_guidance"]["suggested_offer_usd"] is not None

    # Missing lot returns clean MCP tool error
    missing, is_err = _call(client, "get_sourcing_lot", {"lot_id": "papercrane:does-not-exist"})
    assert is_err
    assert "not found" in missing["error"].lower()


def test_mcp_sourcing_tools_require_analytics_read_permission():
    client = TestClient(app)
    no_analytics = client.post(
        "/api/settings/mcp-tokens",
        json={"name": "listings-only", "permissions": {"listings": "read", "analytics": "none", "attention": "none", "marketplaces": "none"}},
    )
    assert no_analytics.status_code == 201, no_analytics.text
    raw_no_analytics = no_analytics.json()["token"]

    analytics = client.post(
        "/api/settings/mcp-tokens",
        json={"name": "analytics-reader", "permissions": {"listings": "none", "analytics": "read", "attention": "none", "marketplaces": "none"}},
    )
    assert analytics.status_code == 201, analytics.text
    raw_analytics = analytics.json()["token"]

    h_none = {"Authorization": f"Bearer {raw_no_analytics}"}
    h_read = {"Authorization": f"Bearer {raw_analytics}"}

    assert SOURCING_TOOLS.isdisjoint(_tool_names(client, h_none))
    assert SOURCING_TOOLS <= _tool_names(client, h_read)

    err, is_err = _call(client, "get_sourcing_profile", {}, h_none)
    assert is_err
    assert "Analytics" in err["error"]

    photo_err, is_err = _call(client, "get_sourcing_lot_photos", {"lot_id": "papercrane:any"}, h_none)
    assert is_err
    assert "Analytics" in photo_err["error"]

    ok, is_err = _call(client, "get_sourcing_profile", {}, h_read)
    assert not is_err
    assert ok["sourced_orders_count"] == 0


def test_sourcing_profile_normalizes_multi_quantity_orders_to_per_piece():
    with SessionLocal() as db:
        for i in range(5):
            conv_id = f"multi-{i}"
            sold_at = NOW - timedelta(days=5 + i)
            created_at = sold_at - timedelta(days=10)
            db.add_all([
                Conversation(id=conv_id, title=f"Multi Sweater {i}", status="sold", created_at=created_at, updated_at=sold_at),
                ListingRevision(
                    id=f"rev-{conv_id}",
                    conversation_id=conv_id,
                    listing_json={"title": f"Multi Sweater {i}", "brand": "L.L. Bean", "category_path": "Women > Sweaters", "price": 20.0, "cost": 4.0},
                    source="user",
                    created_at=created_at,
                ),
                Listing(conversation_id=conv_id, current_revision_id=f"rev-{conv_id}", updated_at=sold_at),
            ])
            sale = MarketplaceSale(
                id=f"sale-{conv_id}",
                conversation_id=conv_id,
                marketplace="ebay",
                order_id=f"ord-{conv_id}",
                line_id="1",
                quantity=3,
                order_status="paid",
                sold_at=sold_at,
                received_at=sold_at,
                state="dismissed",
            )
            # 3 units @ $20/pc = $60 revenue, $12 fees ($4/pc), $12 COG ($4/pc) -> $16/pc net before COG
            sale.financials = {
                "currency": "USD",
                "item_revenue": "60.00",
                "shipping_credit": "0.00",
                "refunds": "0.00",
                "fees": "12.00",
                "shipping_cost": "0.00",
                "item_cost": "12.00",
                "order_basis": sales_ledger.order_basis(sale),
                "source": "seller",
            }
            db.add(sale)
        db.commit()

    client = TestClient(app)
    profile, is_err = _call(client, "get_sourcing_profile", {"range_days": 90})
    assert not is_err
    assert profile["avg_sale_price_usd"] == 20.0
    assert profile["avg_net_before_cog_usd"] == 16.0
    assert profile["avg_cog_usd"] == 4.0
    assert profile["avg_profit_usd"] == 12.0


def test_score_lot_offer_guidance_actions():
    now = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
    profile = {
        "sourced_orders_count": 20,
        "avg_net_before_cog_usd": 10.0,
        "median_days_to_sell": 14,
        "categories": [
            {"category": "outerwear", "sold_count": 10, "avg_net_before_cog_usd": 12.0, "median_days_to_sell": 12},
        ],
    }

    def _lot(*, price_cents: int, qty: int, ship_cents: int, days_ago: int, grade: str = "a") -> SourcingLot:
        landed = price_cents + ship_cents + round((price_cents + ship_cents) * 0.03)
        return SourcingLot(
            id="papercrane:test",
            supplier="papercrane",
            external_id="test",
            slug="test",
            url="https://papercranewholesale.com/shop/test",
            title="Vintage Jacket Bundle",
            status="active",
            category="Outerwear",
            department="unisex",
            grade=grade,
            seller_handle="tester",
            seller_state="TX",
            size_range="M-XL",
            price_cents=price_cents,
            qty=qty,
            est_shipping_cents=ship_cents,
            est_landed_cents=landed,
            est_landed_per_pc_cents=round(landed / qty),
            saves_count=4,
            posted_at=(now - timedelta(days=days_ago)).isoformat(),
            description="",
            images_json=[],
            videos_json=[],
            first_seen_at=now,
            last_seen_at=now,
        )

    # 1. Fresh (<7d) + >90% ROI at ask -> buy_outright with light 10% offer and walk-away at ask.
    fresh_high_roi = sourcing.score_lot_for_profile(
        _lot(price_cents=6000, qty=15, ship_cents=1800, days_ago=2, grade="a"),
        profile,
        now=now,
    )["offer_guidance"]
    assert fresh_high_roi["recommended_action"] == "buy_outright"
    assert fresh_high_roi["days_listed"] == 2
    assert fresh_high_roi["suggested_offer_usd"] == 54.0
    assert fresh_high_roi["walk_away_offer_usd"] == 60.0
    assert fresh_high_roi["projected_roi_at_offer_pct"] > 100.0

    # 2. Stale (45d) + tight at ask -> make_offer within 20-35% discount reaching viable ROI.
    stale_tight = sourcing.score_lot_for_profile(
        _lot(price_cents=18000, qty=20, ship_cents=2500, days_ago=45, grade="b"),
        profile,
        now=now,
    )["offer_guidance"]
    assert stale_tight["recommended_action"] == "make_offer"
    assert stale_tight["days_listed"] == 45
    assert 117.0 <= stale_tight["suggested_offer_usd"] <= 144.0
    assert stale_tight["walk_away_offer_usd"] >= stale_tight["suggested_offer_usd"]
    assert stale_tight["walk_away_offer_usd"] <= 180.0
    assert stale_tight["projected_roi_at_offer_pct"] >= 35.0

    # 3. Overpriced even at max realistic age discount -> pass with no walk-away.
    overpriced = sourcing.score_lot_for_profile(
        _lot(price_cents=40000, qty=20, ship_cents=2500, days_ago=45, grade="b"),
        profile,
        now=now,
    )["offer_guidance"]
    assert overpriced["recommended_action"] == "pass"
    assert overpriced["walk_away_offer_usd"] is None
    assert overpriced["projected_roi_at_offer_pct"] < 35.0

    # 4. Insufficient seller history -> unknown with days_listed preserved.
    unknown = sourcing.score_lot_for_profile(
        _lot(price_cents=6000, qty=15, ship_cents=1800, days_ago=10),
        {"sourced_orders_count": 0, "avg_net_before_cog_usd": None, "categories": []},
        now=now,
    )["offer_guidance"]
    assert unknown["recommended_action"] == "unknown"
    assert unknown["days_listed"] == 10
    assert unknown["suggested_offer_usd"] is None


@pytest.mark.parametrize(
    ("category", "title", "expected"),
    [
        ("Tops", "Graphic t shirt bundle", "tees"),
        ("Tops", "91 Piece Vintage/Modern T-Shirt Lot", "tees"),
        ("Tops", "100pc chill depop shirts", "tops"),
        ("Tops", "43 Piece Blank Shirts/Tank Tops Bundle", "tops"),
        ("Tops", "FLANNEL / LONG SLEEVE BUNDLE", "flannels"),
        ("Tops", "45 pc buttonup/ flannel #1", "flannels"),
        ("Tops", "Vintage Plaid Button-Up Shirt", "flannels"),
        ("Tops", "Plaid Shirt", "flannels"),
        ("Tops", "Mixed Sweater Bundle 11Pc", "sweaters"),
        ("Tops", "Harvest graphic tee", "tees"),
        ("Tops", "Short Sleeve Top", "tops"),
        ("Dresses", "Vintage Plaid Dresses Bundle", "dresses"),
        ("Dresses", "Short Sleeve Dress Bundle", "dresses"),
        ("Dresses", "Button Down Midi Dress", "dresses"),
        ("Bottoms", "Plaid Pants and Shorts Lot", "bottoms"),
        ("Tops", "Vintage Denim Button Down Shirts Bundle", "flannels"),
        ("Tops", "Denim Jacket Bundle", "outerwear"),
        ("Bottoms", "Denim Bundle", "bottoms"),
        ("Bottoms", "Denim Jeans Lot", "bottoms"),
        ("Mixed", "mall brand/sports/college/y2k", "other"),
        ("Bottoms", "B Grade Lot of 20 Y2k Cargo and Shorts", "bottoms"),
        ("Outerwear", "Fall/winter 15pc outerwear bundle", "outerwear"),
    ],
)
def test_sourcing_bucket_matching_uses_garment_phrases(category, title, expected):
    assert sourcing._bucket_name(category, title) == expected


def test_sourcing_projection_warns_when_category_comp_falls_back():
    now = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
    profile = {
        "sourced_orders_count": 20,
        "avg_net_before_cog_usd": 10.0,
        "median_days_to_sell": 14,
        "categories": [
            {"category": "tees", "sold_count": 5, "avg_net_before_cog_usd": 8.0, "median_days_to_sell": 6},
            {"category": "flannels", "sold_count": 12, "avg_net_before_cog_usd": 7.0, "median_days_to_sell": 11},
            {"category": "sweaters", "sold_count": 2, "avg_net_before_cog_usd": 6.0, "median_days_to_sell": 20},
        ],
    }

    def _lot(*, category: str, title: str) -> SourcingLot:
        price_cents, ship_cents, qty = 9800, 2890, 52
        landed = price_cents + ship_cents + round((price_cents + ship_cents) * 0.03)
        return SourcingLot(
            id="papercrane:test",
            supplier="papercrane",
            external_id="test",
            slug="test",
            url="https://papercranewholesale.com/shop/test",
            title=title,
            status="active",
            category=category,
            department="unisex",
            grade="b",
            seller_handle="tester",
            seller_state="TX",
            size_range="S-XL",
            price_cents=price_cents,
            qty=qty,
            est_shipping_cents=ship_cents,
            est_landed_cents=landed,
            est_landed_per_pc_cents=round(landed / qty),
            saves_count=4,
            posted_at=(now - timedelta(days=10)).isoformat(),
            description="",
            images_json=[],
            videos_json=[],
            first_seen_at=now,
            last_seen_at=now,
        )

    tee = sourcing.score_lot_for_profile(_lot(category="Tops", title="Graphic t shirt bundle"), profile, now=now)
    assert tee["matched_bucket"] == "tees"
    assert tee["comp_source"] == "category:tees (n=5)"
    assert tee["comp_net_before_cog_per_pc_usd"] == 8.0
    assert tee["comp_warning"] is None

    # Sweaters comp exists but has fewer than MIN_CATEGORY_COMP_SAMPLE sales -> store-wide fallback must warn.
    sweater = sourcing.score_lot_for_profile(_lot(category="Tops", title="Mixed Sweater Bundle"), profile, now=now)
    assert sweater["matched_bucket"] == "sweaters"
    assert sweater["comp_source"] == "store_sourced_overall (n=20)"
    assert sweater["comp_warning"] is not None
    assert "sweaters" in sweater["comp_warning"] and "store-wide" in sweater["comp_warning"]

    mixed = sourcing.score_lot_for_profile(
        _lot(category="Mixed", title="mall brand/sports/college/y2k"), profile, now=now
    )
    assert mixed["matched_bucket"] == "other"
    assert mixed["comp_warning"] is not None
    assert "store-wide" in mixed["comp_warning"]

    no_history = sourcing.score_lot_for_profile(
        _lot(category="Tops", title="Graphic t shirt bundle"),
        {"sourced_orders_count": 0, "avg_net_before_cog_usd": None, "categories": []},
        now=now,
    )
    assert no_history["comp_warning"] is not None


def _sample_raghouse_collection_html(variants: list[dict], *, max_page: int = 1) -> str:
    payload = json.dumps({"collection": {"id": "all", "productVariants": variants}})
    escaped = payload.replace('"', '\\"').replace("/", "\\/")
    pager = "".join(
        f'<a href="/collections/all?filter.v.availability=1&amp;sort_by=created-descending&amp;page={p}">{p}</a>'
        for p in range(2, max_page + 1)
    )
    return (
        f'<html><body><script>webPixelsManagerAPI.publish("collection_viewed", {escaped});</script>'
        f'<nav class="pagination">{pager}</nav></body></html>'
    )


def _sample_raghouse_meta_html(products: list[dict], *, max_page: int = 1) -> str:
    pager = "".join(f'<a href="/collections/all?page={p}">{p}</a>' for p in range(2, max_page + 1))
    return f'<html><body><script>var meta = {json.dumps({"products": products})};</script>{pager}</body></html>'


def test_parse_raghouse_page_html_collection_viewed_and_meta_fallback():
    variants = [
        {
            "id": "54882469675301",
            "sku": "18-120926-010788",
            "price": {"amount": 105.0, "currencyCode": "USD"},
            "image": {"src": "//raghouse.com/cdn/shop/files/vests-poster.jpg?v=1"},
            "product": {
                "id": "10872451957029",
                "title": "Vests Unsorted 53 pcs",
                "vendor": "Raghouse",
                "type": "Jackets",
                "url": "/products/vests-unsorted-53-pcs-2",
            },
        },
        {
            "id": "54882382840101",
            "sku": "10-120926-010702",
            "price": {"amount": 29.0, "currencyCode": "USD"},
            "image": {"src": "//raghouse.com/cdn/shop/files/rain-coats.jpg?v=1"},
            "product": {
                "id": "10872442814757",
                "title": "Recycle Vintage Rain Coats 11 pcs",
                "vendor": "Raghouse",
                "type": "Recycled",
                "url": "/products/recycle-vintage-rain-coats-11-pcs-1",
            },
        },
        {
            "id": "54882382840199",
            "sku": "45-120926-010999",
            "price": {"amount": 90.0, "currencyCode": "USD"},
            "image": {"src": "//raghouse.com/cdn/shop/files/weight-only.jpg?v=1"},
            "product": {
                "id": "10872442814999",
                "title": "Unsorted Denim Bale 45 lbs",
                "vendor": "Raghouse",
                "type": "Pants",
                "url": "/products/unsorted-denim-bale-45-lbs",
            },
        },
    ]
    lots, max_page, raw_count, parsed_catalog = sourcing_catalog.parse_raghouse_page_html(
        _sample_raghouse_collection_html(variants, max_page=46)
    )
    assert max_page == 46
    assert raw_count == 3
    assert parsed_catalog is True
    assert len(lots) == 2  # weight-only bale without piece count is skipped

    by_ext = {lot["external_id"]: lot for lot in lots}
    vests = by_ext["10872451957029"]
    assert vests["supplier"] == "raghouse"
    assert vests["url"] == "https://raghouse.com/products/vests-unsorted-53-pcs-2"
    assert vests["qty"] == 53
    assert vests["weight_oz"] == 18 * 16
    assert vests["posted_at"] == "2026-12-09T00:00:00+00:00"
    assert vests["grade"] == "b"
    assert vests["seller_state"] == "AZ"
    assert vests["images_json"] == ["https://raghouse.com/cdn/shop/files/vests-poster.jpg?v=1"]
    # Raghouse uses 0% buyer card fee: landed == price + shipping.
    assert vests["est_landed_cents"] == vests["price_cents"] + vests["est_shipping_cents"]

    rain = by_ext["10872442814757"]
    assert rain["grade"] == "c"

    # Fallback to `var meta` when `collection_viewed` is absent.
    meta_lots, meta_max, meta_raw, meta_parsed = sourcing_catalog.parse_raghouse_page_html(
        _sample_raghouse_meta_html(
            [
                {
                    "id": 10872333009189,
                    "vendor": "Raghouse",
                    "type": "Dresses & Skirts",
                    "handle": "lace-dresses-22-pcs",
                    "variants": [{"id": 1, "price": 4900, "name": "Lace Dresses 22 pcs", "sku": "15-120926-010797"}],
                }
            ],
            max_page=2,
        )
    )
    assert meta_max == 2
    assert meta_raw == 1
    assert meta_parsed is True
    assert len(meta_lots) == 1
    assert meta_lots[0]["external_id"] == "10872333009189"
    assert meta_lots[0]["grade"] == ""
    assert meta_lots[0]["qty"] == 22
    assert meta_lots[0]["weight_oz"] == 15 * 16


def test_sync_raghouse_full_sweep_and_incomplete_sweep_safety(monkeypatch):
    import asyncio
    import httpx
    from anteroom.database import engine as db_engine

    page1_html = _sample_raghouse_collection_html(
        [
            {
                "id": "v1",
                "sku": "12-120926-000001",
                "price": {"amount": 60.0, "currencyCode": "USD"},
                "image": {"src": "//raghouse.com/cdn/shop/files/p1.jpg"},
                "product": {"id": "rh-1", "title": "Vintage Sweaters 15 pcs", "vendor": "Raghouse", "type": "Sweaters", "url": "/products/vintage-sweaters-15-pcs"},
            }
        ],
        max_page=2,
    )
    page2_html = _sample_raghouse_collection_html(
        [
            {
                "id": "v2",
                "sku": "14-120926-000002",
                "price": {"amount": 80.0, "currencyCode": "USD"},
                "image": {"src": "//raghouse.com/cdn/shop/files/p2.jpg"},
                "product": {"id": "rh-2", "title": "Vintage Jackets 12 pcs", "vendor": "Raghouse", "type": "Jackets", "url": "/products/vintage-jackets-12-pcs"},
            }
        ],
        max_page=2,
    )

    calls: list[int] = []
    fail_page2 = False

    async def fake_fetch(client, page: int, *, timeout: float = 25.0) -> str:
        calls.append(page)
        if page == 1:
            return page1_html
        if fail_page2:
            raise httpx.HTTPError("429 rate limited")
        return page2_html

    monkeypatch.setattr(sourcing_catalog, "_fetch_raghouse_page", fake_fetch)

    first = asyncio.run(sourcing_catalog.sync_raghouse(db_engine, page_delay=0.0))
    assert calls == [1, 2]
    assert first == {"active": 2, "new": 2, "updated": 0, "marked_inactive": 0}

    # Incomplete sweep (page 2 fails) must NOT mark rh-2 inactive.
    calls.clear()
    fail_page2 = True
    partial = asyncio.run(sourcing_catalog.sync_raghouse(db_engine, page_delay=0.0))
    assert partial == {"active": 1, "new": 0, "updated": 1, "marked_inactive": 0}
    with SessionLocal() as db:
        assert db.get(SourcingLot, "raghouse:rh-1").status == "active"
        assert db.get(SourcingLot, "raghouse:rh-2").status == "active"

    # Mid-sweep HTTP 200 with 0 products before the final advertised page must also keep existing lots active.
    page1_of_3 = _sample_raghouse_collection_html(
        [
            {
                "id": "v1",
                "sku": "12-120926-000001",
                "price": {"amount": 60.0, "currencyCode": "USD"},
                "image": {"src": "//raghouse.com/cdn/shop/files/p1.jpg"},
                "product": {"id": "rh-1", "title": "Vintage Sweaters 15 pcs", "vendor": "Raghouse", "type": "Sweaters", "url": "/products/vintage-sweaters-15-pcs"},
            }
        ],
        max_page=3,
    )

    async def fake_fetch_empty_mid(client, page: int, *, timeout: float = 25.0) -> str:
        return page1_of_3 if page == 1 else "<html><body>challenge</body></html>"

    monkeypatch.setattr(sourcing_catalog, "_fetch_raghouse_page", fake_fetch_empty_mid)
    mid_empty = asyncio.run(sourcing_catalog.sync_raghouse(db_engine, page_delay=0.0))
    assert mid_empty == {"active": 1, "new": 0, "updated": 1, "marked_inactive": 0}
    with SessionLocal() as db:
        assert db.get(SourcingLot, "raghouse:rh-2").status == "active"

    # Unparseable HTTP 200 challenge HTML on the FINAL advertised page (2/2) must also keep existing lots active.
    async def fake_fetch_challenge_final(client, page: int, *, timeout: float = 25.0) -> str:
        return page1_html if page == 1 else "<html><body>Attention Required! | Cloudflare</body></html>"

    monkeypatch.setattr(sourcing_catalog, "_fetch_raghouse_page", fake_fetch_challenge_final)
    final_challenge = asyncio.run(sourcing_catalog.sync_raghouse(db_engine, page_delay=0.0))
    assert final_challenge == {"active": 1, "new": 0, "updated": 1, "marked_inactive": 0}
    with SessionLocal() as db:
        assert db.get(SourcingLot, "raghouse:rh-2").status == "active"

    # Complete sweep where page 2 no longer exists DOES mark rh-2 inactive.
    page1_only = _sample_raghouse_collection_html(
        [
            {
                "id": "v1",
                "sku": "12-120926-000001",
                "price": {"amount": 60.0, "currencyCode": "USD"},
                "image": {"src": "//raghouse.com/cdn/shop/files/p1.jpg"},
                "product": {"id": "rh-1", "title": "Vintage Sweaters 15 pcs", "vendor": "Raghouse", "type": "Sweaters", "url": "/products/vintage-sweaters-15-pcs"},
            }
        ],
        max_page=1,
    )

    async def fake_fetch_single(client, page: int, *, timeout: float = 25.0) -> str:
        return page1_only

    monkeypatch.setattr(sourcing_catalog, "_fetch_raghouse_page", fake_fetch_single)
    shrunk = asyncio.run(sourcing_catalog.sync_raghouse(db_engine, page_delay=0.0))
    assert shrunk == {"active": 1, "new": 0, "updated": 1, "marked_inactive": 1}
    with SessionLocal() as db:
        assert db.get(SourcingLot, "raghouse:rh-2").status == "inactive"


def test_mcp_search_supports_raghouse_and_all_with_fixed_price_guidance():
    with SessionLocal() as db:
        for i in range(5):
            _seed_sold_item(
                db,
                conv_id=f"rh-sold-{i}",
                title=f"Vintage 90s Wool Sweater {i}",
                brand="L.L. Bean",
                category="Women > Sweaters",
                cost=3.50,
                sale_price=18.00,
                fees=4.00,
                days_ago=5 + i,
            )
        pc_lots = sourcing_catalog.parse_papercrane_html(_sample_papercrane_html())
        sourcing_catalog.upsert_catalog_lots(db, "papercrane", pc_lots, now=NOW)
        rh_lots, _, _, _ = sourcing_catalog.parse_raghouse_page_html(
            _sample_raghouse_collection_html(
                [
                    {
                        "id": "rh-v1",
                        "sku": "15-120926-000101",
                        "price": {"amount": 45.0, "currencyCode": "USD"},
                        "image": {"src": "//raghouse.com/cdn/shop/files/sweaters.jpg"},
                        "product": {
                            "id": "10872000000001",
                            "title": "Vintage Sweaters 20 pcs",
                            "vendor": "Raghouse",
                            "type": "Sweaters",
                            "url": "/products/vintage-sweaters-20-pcs",
                        },
                    },
                    {
                        "id": "rh-v2",
                        "sku": "15-120926-000102",
                        "price": {"amount": 350.0, "currencyCode": "USD"},
                        "image": {"src": "//raghouse.com/cdn/shop/files/expensive.jpg"},
                        "product": {
                            "id": "10872000000002",
                            "title": "Expensive Sweaters 10 pcs",
                            "vendor": "Raghouse",
                            "type": "Sweaters",
                            "url": "/products/expensive-sweaters-10-pcs",
                        },
                    },
                ]
            )
        )
        sourcing_catalog.upsert_catalog_lots(db, "raghouse", rh_lots, now=NOW)
        db.commit()

    client = TestClient(app)
    all_res, is_err = _call(client, "search_sourcing_lots", {})
    assert not is_err
    assert all_res["supplier"] == "all"
    assert all_res["total_active_lots"] == 4

    rh_res, is_err = _call(client, "search_sourcing_lots", {"supplier": "raghouse"})
    assert not is_err
    assert rh_res["supplier"] == "raghouse"
    assert rh_res["total_active_lots"] == 2
    assert rh_res["lots"][0]["external_id"] == "10872000000001"
    good_guidance = rh_res["lots"][0]["projection"]["offer_guidance"]
    assert good_guidance["recommended_action"] == "buy_outright"
    assert good_guidance["suggested_offer_usd"] is None
    assert good_guidance["walk_away_offer_usd"] == 45.0

    bad_guidance = rh_res["lots"][1]["projection"]["offer_guidance"]
    assert bad_guidance["recommended_action"] == "pass"
    assert bad_guidance["suggested_offer_usd"] is None
    assert bad_guidance["walk_away_offer_usd"] is None

    detail, is_err = _call(client, "get_sourcing_lot", {"lot_id": "raghouse:10872000000001"})
    assert not is_err
    assert detail["supplier"] == "raghouse"
    assert detail["images"] == ["https://raghouse.com/cdn/shop/files/sweaters.jpg"]


def _call_raw(client: TestClient, name: str, arguments: dict | None = None, extra_headers: dict | None = None) -> dict:
    resp = client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments or {}}},
        headers=extra_headers or {},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["result"]


def _jpeg_bytes(width: int, height: int, color: str = "navy") -> bytes:
    import io
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, "JPEG")
    return buf.getvalue()


def _image_sides(item: dict) -> tuple[int, int]:
    import base64
    import io
    from PIL import Image

    assert item["type"] == "image"
    assert item["mimeType"] == "image/jpeg"
    with Image.open(io.BytesIO(base64.b64decode(item["data"]))) as image:
        assert image.format == "JPEG"
        return image.size


def _seed_lot(
    *,
    supplier: str = "papercrane",
    external_id: str = "lot-media-1",
    title: str = "Vintage Flannel Lot 15Pc",
    images: list[str] | None = None,
    videos: list[str] | None = None,
) -> str:
    lot_id = f"{supplier}:{external_id}"
    with SessionLocal() as db:
        db.add(
            SourcingLot(
                id=lot_id,
                supplier=supplier,
                external_id=external_id,
                slug=external_id,
                url=f"https://example.com/{external_id}",
                title=title,
                status="active",
                category="Tops",
                department="unisex",
                grade="a",
                seller_handle="tester",
                seller_state="OR",
                size_range="M-XL",
                price_cents=4500,
                qty=15,
                est_shipping_cents=1800,
                est_landed_cents=6489,
                est_landed_per_pc_cents=433,
                saves_count=5,
                posted_at=NOW.isoformat(),
                description="Test lot",
                images_json=images if images is not None else [],
                videos_json=videos if videos is not None else [],
                first_seen_at=NOW,
                last_seen_at=NOW,
            )
        )
        db.commit()
    return lot_id


def test_sourcing_tool_descriptions_reference_get_sourcing_lot_photos():
    from anteroom.services import mcp_http

    by_name = {tool["name"]: tool for tool in mcp_http.tool_definitions()}
    assert "get_sourcing_lot_photos" in by_name
    assert by_name["get_sourcing_lot_photos"]["annotations"]["readOnlyHint"] is True
    assert "get_sourcing_lot_photos" in by_name["search_sourcing_lots"]["description"]
    assert "get_sourcing_lot_photos" in by_name["get_sourcing_lot"]["description"]


def test_get_sourcing_lot_photos_happy_path_resizing_and_caps(monkeypatch):
    from anteroom.services import safe_fetch, sourcing_media

    urls = [
        "https://cdn.example.com/lot-0.jpg",
        "https://cdn.example.com/lot-1.jpg",
        "https://cdn.example.com/lot-2.jpg",
        "https://cdn.example.com/lot-3.jpg",
    ]
    lot_id = _seed_lot(
        supplier="papercrane",
        external_id="87b000c9-1111-4c5f-9e49-93e285d872c1",
        title="Mixed Vintage Sweaters 12Pc",
        images=urls,
        videos=["https://cdn.example.com/walkthrough.mp4"],
    )
    payloads = {
        urls[0]: _jpeg_bytes(2400, 1800, "red"),
        urls[1]: _jpeg_bytes(600, 900, "green"),
        urls[2]: _jpeg_bytes(1600, 1600, "blue"),
        urls[3]: _jpeg_bytes(800, 600, "yellow"),
    }
    fetched: list[str] = []

    async def fake_fetch_public(_client, url, *, allow_http=False, accept=None, max_bytes=0, timeout=None, **_extra):
        assert allow_http is False
        assert accept is safe_fetch.is_image_type
        assert max_bytes == sourcing_media.IMAGE_MAX_BYTES
        assert timeout is not None and timeout > 0
        fetched.append(url)
        return payloads[url], "image/jpeg", url

    monkeypatch.setattr(safe_fetch, "fetch_public", fake_fetch_public)
    client = TestClient(app)

    # Happy path via bare external_id, bounded by max_photos=2 and max_side=640.
    result = _call_raw(
        client,
        "get_sourcing_lot_photos",
        {"lot_id": "87b000c9-1111-4c5f-9e49-93e285d872c1", "max_photos": 2, "max_side": 640},
    )
    assert result["isError"] is False
    summary = json.loads(result["content"][0]["text"])
    assert summary["lot_id"] == lot_id
    assert summary["title"] == "Mixed Vintage Sweaters 12Pc"
    assert summary["total_photos"] == 4
    assert summary["total_videos"] == 1
    assert summary["returned_photo_count"] == 2
    assert summary["returned_video_frame_count"] == 0
    assert [p["index"] for p in summary["photos"]] == [0, 1]
    assert [s["index"] for s in summary["skipped"]] == [2, 3]
    assert any("include_video_frames=true" in note for note in summary["notes"])
    assert fetched == [urls[0], urls[1]]

    image_blocks = [item for item in result["content"][1:] if item["type"] == "image"]
    label_blocks = [item["text"] for item in result["content"][1:] if item["type"] == "text"]
    assert [_image_sides(img) for img in image_blocks] == [(640, 480), (427, 640)]
    assert label_blocks == ["Photo 1/4 (index 0)", "Photo 2/4 (index 1)"]

    # Explicit photo_indices selects exact order and deduplicates.
    fetched.clear()
    subset = _call_raw(
        client,
        "get_sourcing_lot_photos",
        {"lot_id": lot_id, "photo_indices": [3, 1, 3], "max_side": 512},
    )
    assert subset["isError"] is False
    subset_summary = json.loads(subset["content"][0]["text"])
    assert [p["index"] for p in subset_summary["photos"]] == [3, 1]
    assert fetched == [urls[3], urls[1]]
    subset_images = [item for item in subset["content"][1:] if item["type"] == "image"]
    assert [_image_sides(img) for img in subset_images] == [(512, 384), (341, 512)]

    # Payload byte cap skips overflow images cleanly.
    monkeypatch.setattr(sourcing_media, "MAX_TOTAL_IMAGE_BYTES", 100)
    capped = _call_raw(client, "get_sourcing_lot_photos", {"lot_id": lot_id, "max_photos": 3, "max_side": 512})
    assert capped["isError"] is False
    capped_summary = json.loads(capped["content"][0]["text"])
    assert capped_summary["returned_photo_count"] == 1
    assert any(item["reason"] == "payload size limit reached" for item in capped_summary["skipped"])


def test_get_sourcing_lot_photos_validation_and_missing_lot():
    lot_id = _seed_lot(
        supplier="raghouse",
        external_id="rh-val-1",
        title="Raghouse Denim 10 pcs",
        images=["https://raghouse.com/cdn/shop/files/a.jpg", "https://raghouse.com/cdn/shop/files/b.jpg"],
    )
    empty_lot_id = _seed_lot(supplier="raghouse", external_id="rh-empty-1", title="No Media Lot", images=[], videos=[])
    client = TestClient(app)

    missing, is_err = _call(client, "get_sourcing_lot_photos", {"lot_id": "raghouse:does-not-exist"})
    assert is_err and "not found" in missing["error"].lower()

    out_of_range, is_err = _call(client, "get_sourcing_lot_photos", {"lot_id": lot_id, "photo_indices": [0, 5]})
    assert is_err and "out of range" in out_of_range["error"].lower()

    neg_idx, is_err = _call(client, "get_sourcing_lot_photos", {"lot_id": lot_id, "photo_indices": [-1]})
    assert is_err and "photo_indices" in neg_idx["error"]

    bad_side, is_err = _call(client, "get_sourcing_lot_photos", {"lot_id": lot_id, "max_side": 100})
    assert is_err and "max_side" in bad_side["error"]

    bad_frames, is_err = _call(client, "get_sourcing_lot_photos", {"lot_id": lot_id, "video_frame_count": 10})
    assert is_err and "video_frame_count" in bad_frames["error"]

    zero_no_video, is_err = _call(client, "get_sourcing_lot_photos", {"lot_id": lot_id, "max_photos": 0})
    assert is_err and "include_video_frames" in zero_no_video["error"]

    bad_bool, is_err = _call(client, "get_sourcing_lot_photos", {"lot_id": lot_id, "include_video_frames": "yes"})
    assert is_err and "include_video_frames" in bad_bool["error"]

    empty_idx, is_err = _call(client, "get_sourcing_lot_photos", {"lot_id": empty_lot_id, "photo_indices": [0]})
    assert is_err and "no stored photos" in empty_idx["error"].lower()

    empty_ok, is_err = _call(client, "get_sourcing_lot_photos", {"lot_id": empty_lot_id})
    assert not is_err
    assert empty_ok["returned_photo_count"] == 0
    assert any("no stored photos or videos" in note.lower() for note in empty_ok["notes"])


def test_get_sourcing_lot_photos_partial_failures_and_safe_fetch_guards(monkeypatch):
    import httpx
    from anteroom.services import safe_fetch

    lot_id = _seed_lot(
        supplier="papercrane",
        external_id="pc-fail-1",
        title="Mixed Outerwear 8Pc",
        images=[
            "https://cdn.example.com/good.jpg",
            "https://cdn.example.com/missing.jpg",
            "http://127.0.0.1/ssrf.jpg",
            "https://cdn.example.com/not-an-image.jpg",
        ],
    )
    good_jpeg = _jpeg_bytes(1000, 800)

    async def fake_fetch_public(_client, url, *, allow_http=False, accept=None, max_bytes=0, timeout=None, **_extra):
        if url.startswith("http://"):
            raise safe_fetch.UnsafeURLError("Only HTTPS image URLs are allowed")
        if url.endswith("missing.jpg"):
            req = httpx.Request("GET", url)
            raise httpx.HTTPStatusError("404", request=req, response=httpx.Response(404, request=req))
        if url.endswith("not-an-image.jpg"):
            return b"not a valid jpeg", "image/jpeg", url
        return good_jpeg, "image/jpeg", url

    monkeypatch.setattr(safe_fetch, "fetch_public", fake_fetch_public)
    client = TestClient(app)

    result = _call_raw(client, "get_sourcing_lot_photos", {"lot_id": lot_id, "max_side": 500})
    assert result["isError"] is False
    summary = json.loads(result["content"][0]["text"])
    assert summary["returned_photo_count"] == 1
    assert len(summary["failed"]) == 3
    by_idx = {item["index"]: item["reason"] for item in summary["failed"]}
    assert by_idx[1] == "HTTP 404"
    assert "HTTPS" in by_idx[2]
    assert "unreadable" in by_idx[3].lower()

    images = [item for item in result["content"][1:] if item["type"] == "image"]
    assert len(images) == 1
    assert _image_sides(images[0]) == (500, 400)


def test_get_sourcing_lot_photos_fetches_after_db_session_closes(monkeypatch):
    from anteroom.routes import mcp as mcp_route
    from anteroom.services import safe_fetch

    lot_id = _seed_lot(
        supplier="raghouse",
        external_id="rh-session-1",
        title="Session Order Lot",
        images=["https://raghouse.com/cdn/shop/files/one.jpg"],
    )
    events: list[str] = []
    real_in_worker = mcp_route.in_worker_session

    async def tracked_in_worker(fn):
        events.append("session_enter")
        try:
            return await real_in_worker(fn)
        finally:
            events.append("session_exit")

    async def fake_fetch_public(_client, url, **_kwargs):
        events.append(f"fetch:{url}")
        return _jpeg_bytes(600, 600), "image/jpeg", url

    monkeypatch.setattr(mcp_route, "in_worker_session", tracked_in_worker)
    monkeypatch.setattr(safe_fetch, "fetch_public", fake_fetch_public)

    result = _call_raw(TestClient(app), "get_sourcing_lot_photos", {"lot_id": lot_id})
    assert result["isError"] is False
    assert events == ["session_enter", "session_exit", "fetch:https://raghouse.com/cdn/shop/files/one.jpg"]


def test_get_sourcing_lot_photos_video_extraction_and_fallbacks(monkeypatch):
    import shutil
    import subprocess
    import tempfile
    from pathlib import Path

    from anteroom.services import safe_fetch, sourcing_media

    lot_id = _seed_lot(
        supplier="papercrane",
        external_id="pc-video-1",
        title="Walkthrough Video Lot 10Pc",
        images=["https://cdn.example.com/cover.jpg"],
        videos=["https://cdn.example.com/walkthrough.mp4"],
    )
    cover_bytes = _jpeg_bytes(900, 600, "purple")

    # 1. Graceful fallback when ffmpeg is unavailable (must not download video).
    video_downloads: list[str] = []

    async def fake_fetch_no_ffmpeg(_client, url, **_kwargs):
        return cover_bytes, "image/jpeg", url

    async def fake_video_no_ffmpeg(_client, url, _dest, **_kwargs):
        video_downloads.append(url)
        raise AssertionError("Should not download video when ffmpeg is absent")

    monkeypatch.setattr(safe_fetch, "fetch_public", fake_fetch_no_ffmpeg)
    monkeypatch.setattr(safe_fetch, "fetch_public_to_file", fake_video_no_ffmpeg)
    monkeypatch.setattr(shutil, "which", lambda _name: None)

    client = TestClient(app)
    no_ff = _call_raw(
        client,
        "get_sourcing_lot_photos",
        {"lot_id": lot_id, "include_video_frames": True, "video_frame_count": 3},
    )
    assert no_ff["isError"] is False
    no_ff_summary = json.loads(no_ff["content"][0]["text"])
    assert no_ff_summary["returned_photo_count"] == 1
    assert no_ff_summary["returned_video_frame_count"] == 0
    assert any("ffmpeg" in note.lower() for note in no_ff_summary["notes"])
    assert video_downloads == []

    # 2. Graceful fallback when video download exceeds byte limit / fails.
    real_which = shutil.which
    monkeypatch.undo()
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None)

    async def fake_fetch_cover(_client, url, **_kwargs):
        return cover_bytes, "image/jpeg", url

    async def fake_video_too_big(_client, _url, _dest, **_kwargs):
        raise safe_fetch.UnsafeURLError("Download exceeded the size limit")

    monkeypatch.setattr(safe_fetch, "fetch_public", fake_fetch_cover)
    monkeypatch.setattr(safe_fetch, "fetch_public_to_file", fake_video_too_big)
    too_big = _call_raw(
        client,
        "get_sourcing_lot_photos",
        {"lot_id": lot_id, "include_video_frames": True},
    )
    assert too_big["isError"] is False
    too_big_summary = json.loads(too_big["content"][0]["text"])
    assert too_big_summary["returned_photo_count"] == 1
    assert too_big_summary["returned_video_frame_count"] == 0
    assert any("size limit" in note.lower() for note in too_big_summary["notes"])
    assert any(item["type"] == "video" for item in too_big_summary["failed"])

    # 3. Real ffmpeg keyframe extraction when ffmpeg is present on the host.
    ffmpeg_bin = real_which("ffmpeg")
    if ffmpeg_bin is not None:
        monkeypatch.setattr(shutil, "which", real_which)
        with tempfile.TemporaryDirectory() as tmpdir:
            vid_path = Path(tmpdir) / "sample.mp4"
            subprocess.run(
                [
                    ffmpeg_bin,
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc=duration=4:size=640x480:rate=8",
                    "-g",
                    "8",
                    "-pix_fmt",
                    "yuv420p",
                    str(vid_path),
                ],
                check=True,
            )
            mp4_bytes = vid_path.read_bytes()

        async def fake_video_to_file(_client, url, dest, *, allow_http=False, accept=None, max_bytes=0, **_kwargs):
            assert allow_http is False
            assert accept is sourcing_media.is_video_type
            assert max_bytes == sourcing_media.VIDEO_MAX_BYTES
            dest.write_bytes(mp4_bytes)
            return len(mp4_bytes), "video/mp4", url

        monkeypatch.setattr(safe_fetch, "fetch_public", fake_fetch_cover)
        monkeypatch.setattr(safe_fetch, "fetch_public_to_file", fake_video_to_file)
        extracted = _call_raw(
            client,
            "get_sourcing_lot_photos",
            {
                "lot_id": lot_id,
                "max_photos": 0,
                "include_video_frames": True,
                "video_frame_count": 3,
                "max_side": 320,
            },
        )
        assert extracted["isError"] is False
        ext_summary = json.loads(extracted["content"][0]["text"])
        assert ext_summary["returned_photo_count"] == 0
        assert ext_summary["returned_video_frame_count"] == 3
        assert len(ext_summary["video_frames"]) == 3
        frame_images = [item for item in extracted["content"][1:] if item["type"] == "image"]
        frame_labels = [item["text"] for item in extracted["content"][1:] if item["type"] == "text"]
        assert len(frame_images) == 3
        assert all(_image_sides(img) == (320, 240) for img in frame_images)
        assert all(label.startswith("Video 1/1 frame ") for label in frame_labels)

        # Also exercise the unknown-duration keyframe-only fallback (-skip_frame nokey -t 120) on real ffmpeg.
        async def fake_no_duration(_path, *, deadline):
            return None

        monkeypatch.setattr(sourcing_media, "_probe_video_duration", fake_no_duration)
        fallback = _call_raw(
            client,
            "get_sourcing_lot_photos",
            {
                "lot_id": lot_id,
                "max_photos": 0,
                "include_video_frames": True,
                "video_frame_count": 2,
                "max_side": 320,
            },
        )
        assert fallback["isError"] is False
        fb_summary = json.loads(fallback["content"][0]["text"])
        assert fb_summary["returned_video_frame_count"] == 2
        fb_images = [item for item in fallback["content"][1:] if item["type"] == "image"]
        assert all(_image_sides(img) == (320, 240) for img in fb_images)
        monkeypatch.undo()

    # 4. HLS (.m3u8) playlist-only lot skips cleanly.
    hls_lot_id = _seed_lot(
        supplier="raghouse",
        external_id="rh-hls-1",
        title="HLS Video Lot",
        images=["https://cdn.example.com/cover.jpg"],
        videos=["https://cdn.shopify.com/videos/c/vp/sample.m3u8"],
    )
    monkeypatch.setattr(safe_fetch, "fetch_public", fake_fetch_cover)
    monkeypatch.setattr(safe_fetch, "fetch_public_to_file", fake_video_no_ffmpeg)
    hls = _call_raw(client, "get_sourcing_lot_photos", {"lot_id": hls_lot_id, "include_video_frames": True})
    assert hls["isError"] is False
    hls_summary = json.loads(hls["content"][0]["text"])
    assert hls_summary["returned_photo_count"] == 1
    assert hls_summary["returned_video_frame_count"] == 0
    assert any(".m3u8" in note for note in hls_summary["notes"])

    # 5. ffmpeg timeout falls back cleanly to returning photos with a concise note.
    async def fake_valid_video_to_file(_client, url, dest, **_kwargs):
        data = b"\x00\x00\x00\x18ftypmp42"
        dest.write_bytes(data)
        return len(data), "video/mp4", url

    async def fake_run_timeout(_cmd, *, timeout):
        raise TimeoutError("ffmpeg stalled")

    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None)
    monkeypatch.setattr(safe_fetch, "fetch_public", fake_fetch_cover)
    monkeypatch.setattr(safe_fetch, "fetch_public_to_file", fake_valid_video_to_file)
    monkeypatch.setattr(sourcing_media, "_run_subprocess", fake_run_timeout)
    timed_out = _call_raw(client, "get_sourcing_lot_photos", {"lot_id": lot_id, "include_video_frames": True})
    assert timed_out["isError"] is False
    to_summary = json.loads(timed_out["content"][0]["text"])
    assert to_summary["returned_photo_count"] == 1
    assert to_summary["returned_video_frame_count"] == 0
    assert any("timed out" in note.lower() for note in to_summary["notes"])


def test_sourcing_media_ffmpeg_hardened_flags_and_fallback_cmd(monkeypatch):
    import asyncio
    import shutil
    from time import monotonic

    import httpx

    from anteroom.services import safe_fetch, sourcing_media

    captured: list[list[str]] = []

    async def fake_video_to_file(_client, url, dest, **_kwargs):
        data = b"\x00\x00\x00\x18ftypmp42"
        dest.write_bytes(data)
        return len(data), "video/mp4", url

    async def fake_run(cmd, *, timeout):
        captured.append(list(cmd))
        return 0, b"", b""

    monkeypatch.setattr(shutil, "which", lambda name: "/usr/local/bin/ffmpeg" if name == "ffmpeg" else None)
    monkeypatch.setattr(safe_fetch, "fetch_public_to_file", fake_video_to_file)
    monkeypatch.setattr(sourcing_media, "_run_subprocess", fake_run)

    async def run_both() -> None:
        async with httpx.AsyncClient() as client:
            # Known duration path.
            async def known_dur(_path, *, deadline):
                return 10.0

            monkeypatch.setattr(sourcing_media, "_probe_video_duration", known_dur)
            await sourcing_media.extract_video_keyframes(
                client,
                "https://cdn.example.com/walk.mp4",
                frame_count=2,
                max_side=512,
                deadline=monotonic() + 30.0,
            )

            # Unknown duration fallback path.
            async def unknown_dur(_path, *, deadline):
                return None

            monkeypatch.setattr(sourcing_media, "_probe_video_duration", unknown_dur)
            await sourcing_media.extract_video_keyframes(
                client,
                "https://cdn.example.com/walk.mp4",
                frame_count=3,
                max_side=640,
                deadline=monotonic() + 30.0,
            )

    asyncio.run(run_both())
    assert len(captured) == 2

    known_cmd, fallback_cmd = captured
    for cmd, side in ((known_cmd, 512), (fallback_cmd, 640)):
        assert "-filter_threads" in cmd and cmd[cmd.index("-filter_threads") + 1] == "1"
        assert "-threads" in cmd and cmd[cmd.index("-threads") + 1] == "1"
        assert "-protocol_whitelist" in cmd and cmd[cmd.index("-protocol_whitelist") + 1] == "file,pipe"
        assert "-an" in cmd and "-sn" in cmd and "-dn" in cmd
        assert f"scale=w='min({side},iw)':h='min({side},ih)':force_original_aspect_ratio=decrease" in cmd

    # Known-duration path applies -protocol_whitelist to every -i input.
    assert known_cmd.count("-i") == 2
    assert known_cmd.count("-protocol_whitelist") == 2

    # Unknown-duration fallback uses keyframe-only decode bounded to 120s (no full-decode thumbnail filter).
    assert "-skip_frame" in fallback_cmd and fallback_cmd[fallback_cmd.index("-skip_frame") + 1] == "nokey"
    assert "-t" in fallback_cmd and fallback_cmd[fallback_cmd.index("-t") + 1] == "120"
    assert "-fps_mode" in fallback_cmd and fallback_cmd[fallback_cmd.index("-fps_mode") + 1] == "vfr"
    assert all("thumbnail=" not in arg for arg in fallback_cmd)


def test_sourcing_media_video_concurrency_semaphore_and_busy_timeout(monkeypatch):
    import asyncio
    import shutil
    from time import monotonic

    import httpx

    from anteroom.services import safe_fetch, sourcing_media

    active = 0
    max_active = 0

    async def fake_video_to_file(_client, url, dest, **_kwargs):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        try:
            await asyncio.sleep(0.05)
            dest.write_bytes(b"mp4")
            return 3, "video/mp4", url
        finally:
            active -= 1

    async def fake_probe(_path, *, deadline):
        return 6.0

    async def fake_run(_cmd, *, timeout):
        return 0, b"", b""

    monkeypatch.setattr(sourcing_media, "VIDEO_DECODE_CONCURRENCY", 2)
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/local/bin/ffmpeg" if name == "ffmpeg" else None)
    monkeypatch.setattr(safe_fetch, "fetch_public_to_file", fake_video_to_file)
    monkeypatch.setattr(sourcing_media, "_probe_video_duration", fake_probe)
    monkeypatch.setattr(sourcing_media, "_run_subprocess", fake_run)

    async def run_concurrent() -> None:
        async with httpx.AsyncClient() as client:
            await asyncio.gather(*(
                sourcing_media.extract_video_keyframes(
                    client,
                    f"https://cdn.example.com/v{i}.mp4",
                    frame_count=2,
                    max_side=320,
                    deadline=monotonic() + 10.0,
                )
                for i in range(5)
            ))

    asyncio.run(run_concurrent())
    assert max_active == 2

    # When all slots are held past the caller's deadline, it degrades cleanly with a busy note.
    async def run_busy() -> tuple[list, str | None, bool]:
        sem = sourcing_media._video_semaphore()
        await sem.acquire()
        await sem.acquire()
        try:
            async with httpx.AsyncClient() as client:
                return await sourcing_media.extract_video_keyframes(
                    client,
                    "https://cdn.example.com/busy.mp4",
                    frame_count=2,
                    max_side=320,
                    deadline=monotonic() + 1.05,
                )
        finally:
            sem.release()
            sem.release()

    frames, note, is_err = asyncio.run(run_busy())
    assert frames == []
    assert is_err is True
    assert note is not None and "busy" in note.lower()


def test_safe_fetch_to_file_streams_enforces_cap_and_cleans_partial_file(monkeypatch, tmp_path):
    import asyncio

    import httpx

    from anteroom.services import safe_fetch

    async def fake_resolve(url: str, *, allow_http: bool = True):
        return url, ["93.184.216.34"]

    monkeypatch.setattr(safe_fetch, "resolve_fetch_target", fake_resolve)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/ok.mp4":
            return httpx.Response(200, headers={"content-type": "video/mp4"}, content=b"a" * 512)
        if request.url.path == "/declared-big.mp4":
            return httpx.Response(
                200,
                headers={"content-type": "video/mp4", "content-length": "2048"},
                content=b"b" * 2048,
            )
        if request.url.path == "/stream-big.mp4":
            # No content-length header; body streams past max_bytes.
            class _AsyncChunks(httpx.AsyncByteStream):
                async def __aiter__(self):
                    yield b"c" * 400
                    yield b"c" * 400

            return httpx.Response(200, headers={"content-type": "video/mp4"}, stream=_AsyncChunks())
        return httpx.Response(404)

    async def run() -> None:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            ok_dest = tmp_path / "ok.mp4"
            written, ctype, _url = await safe_fetch.fetch_public_to_file(
                client, "https://cdn.example.com/ok.mp4", ok_dest, max_bytes=600,
            )
            assert written == 512
            assert ctype == "video/mp4"
            assert ok_dest.read_bytes() == b"a" * 512

            decl_dest = tmp_path / "declared-big.mp4"
            with pytest.raises(safe_fetch.UnsafeURLError, match="size limit"):
                await safe_fetch.fetch_public_to_file(
                    client, "https://cdn.example.com/declared-big.mp4", decl_dest, max_bytes=600,
                )
            assert not decl_dest.exists()

            stream_dest = tmp_path / "stream-big.mp4"
            with pytest.raises(safe_fetch.UnsafeURLError, match="size limit"):
                await safe_fetch.fetch_public_to_file(
                    client, "https://cdn.example.com/stream-big.mp4", stream_dest, max_bytes=600,
                )
            assert not stream_dest.exists()

    asyncio.run(run())


def test_get_sourcing_lot_photos_enforces_real_safe_fetch_ssrf_guards():
    # Without mocking safe_fetch, private/loopback and non-HTTPS URLs are refused before connecting.
    lot_id = _seed_lot(
        supplier="papercrane",
        external_id="pc-ssrf-1",
        title="Unsafe URL Lot",
        images=["http://example.com/insecure.jpg", "https://127.0.0.1/private.jpg", "https://localhost/internal.jpg"],
    )
    result = _call_raw(TestClient(app), "get_sourcing_lot_photos", {"lot_id": lot_id})
    assert result["isError"] is False
    summary = json.loads(result["content"][0]["text"])
    assert summary["returned_photo_count"] == 0
    assert len(summary["failed"]) == 3
    reasons = [item["reason"].lower() for item in summary["failed"]]
    assert "https" in reasons[0]
    assert "public" in reasons[1]
    assert "not allowed" in reasons[2]


def test_parse_thriftvintage_products_filters_and_normalizes():
    products = [
        {
            "id": 1001,
            "title": "Wholesale 80s/90s Women's High Waisted Jeans (10 Pieces)",
            "handle": "wholesale-high-waisted-jeans",
            "body_html": "<p>Vintage denim lot &amp; curated washes.</p>",
            "published_at": "2026-12-20T12:00:00-05:00",
            "vendor": "Thrift Vintage Fashion",
            "product_type": "Bottoms",
            "tags": ["W1 Bottoms", "Grade A"],
            "variants": [
                {"id": 11, "title": "Sold Out Cheap", "price": "50.00", "available": False, "grams": 4536},
                {"id": 12, "title": "Grade A Mix", "price": "170.00", "available": True, "grams": 4990},
                {"id": 13, "title": "Premium Mix", "price": "220.00", "available": True, "grams": 4990},
            ],
            "images": [
                {"src": "https://cdn.shopify.com/s/files/1/jeans-1.jpg"},
                {"src": "//cdn.shopify.com/s/files/1/jeans-2.jpg"},
                {"src": "http://insecure.example.com/skip.jpg"},
            ],
        },
        {
            "id": 1002,
            "title": "200lbs Mens Levis Jeans B/C Grade Mix",
            "handle": "200lbs-levis",
            "body_html": "<p>Bulk denim by weight only, no piece count.</p>",
            "vendor": "Sale Page",
            "product_type": "",
            "tags": ["W1 B Grade"],
            "variants": [{"id": 21, "title": "Default Title", "price": "350.00", "available": True, "grams": 90718}],
            "images": [],
        },
        {
            "id": 1003,
            "title": "Out of Stock Sweaters (15 Pieces)",
            "handle": "oos-sweaters",
            "body_html": "<p>Gone.</p>",
            "vendor": "Thrift Vintage Fashion",
            "product_type": "Sweaters",
            "tags": [],
            "variants": [{"id": 31, "title": "Default Title", "price": "120.00", "available": False, "grams": 4536}],
            "images": [],
        },
        {
            "id": 1004,
            "title": "Men's & Women's Curated Mystery Box (25 / 50 Pieces)",
            "handle": "unisex-mystery-box",
            "body_html": "<p>Includes curated vintage outerwear.</p>",
            "vendor": "Wholesale Vintage Fashion",
            "product_type": "Outerwear",
            "tags": ["W1 B Grade"],
            "variants": [
                {"id": 41, "title": "25 Pieces (20 LBS)", "price": "250.00", "available": True, "grams": 0},
                {"id": 42, "title": "50 Pieces (40 LBS)", "price": "450.00", "available": True, "grams": 0},
            ],
            "images": [{"src": "https://cdn.shopify.com/s/files/1/box.jpg"}],
        },
    ]

    lots = sourcing_catalog.parse_thriftvintage_products(products)
    assert [lot["external_id"] for lot in lots] == ["1001", "1004"]

    jeans = lots[0]
    assert jeans["supplier"] == sourcing_catalog.SUPPLIER_THRIFT_VINTAGE
    assert jeans["price_cents"] == 17000
    assert jeans["qty"] == 10
    assert jeans["weight_oz"] == round(4990 / 28.349523125)
    assert jeans["grade"] == "a"
    assert jeans["department"] == "Women"
    assert jeans["description"] == "Vintage denim lot & curated washes."
    assert jeans["images_json"] == [
        "https://cdn.shopify.com/s/files/1/jeans-1.jpg",
        "https://cdn.shopify.com/s/files/1/jeans-2.jpg",
    ]
    assert jeans["url"] == "https://thriftvintagefashion.com/products/wholesale-high-waisted-jeans"
    assert sourcing_catalog.supplier_card_fee_rate(sourcing_catalog.SUPPLIER_THRIFT_VINTAGE) == 0.0
    assert jeans["est_landed_cents"] == jeans["price_cents"] + jeans["est_shipping_cents"]

    box = lots[1]
    assert box["qty"] == 25
    assert box["weight_oz"] == 20 * 16
    assert box["grade"] == "b"
    assert box["department"] == "Unisex"

    # Numeric variant qty ("25" vs "50"), range lower-bound ("10-15 Pieces"), and variant-level grade ("Grade C").
    variant_edge_cases = [
        {
            "id": 1005,
            "title": "Mystery Box (25 / 50 Pieces)",
            "handle": "numeric-variant-box",
            "body_html": "<p>Assorted mix.</p>",
            "vendor": "Thrift Vintage Fashion",
            "product_type": "Bundles",
            "tags": [],
            "options": [{"name": "Piece Count", "position": 1}],
            "variants": [
                {"id": 51, "title": "25", "option1": "25", "price": "250.00", "available": True, "grams": 4536},
                {"id": 52, "title": "50", "option1": "50", "price": "450.00", "available": True, "grams": 9072},
            ],
            "images": [],
        },
        {
            "id": 1006,
            "title": "Wholesale Sweaters (10-15 Pieces)",
            "handle": "variant-grade-sweaters",
            "body_html": "<p>Assorted sweaters.</p>",
            "vendor": "Thrift Vintage Fashion",
            "product_type": "Sweaters",
            "tags": [],
            "variants": [
                {"id": 61, "title": "Grade C", "price": "50.00", "available": True, "grams": 4536},
                {"id": 62, "title": "Grade A", "price": "100.00", "available": True, "grams": 4536},
            ],
            "images": [],
        },
        {
            "id": 1007,
            "title": "Ambiguous Slash Box (25 / 50 Pieces)",
            "handle": "ambiguous-slash-box",
            "body_html": "<p>No variant piece count.</p>",
            "vendor": "Thrift Vintage Fashion",
            "product_type": "Bundles",
            "tags": [],
            "variants": [
                {"id": 71, "title": "Default Title", "price": "250.00", "available": True, "grams": 4536},
            ],
            "images": [],
        },
    ]
    edge_lots = sourcing_catalog.parse_thriftvintage_products(variant_edge_cases)
    assert [lot["external_id"] for lot in edge_lots] == ["1005", "1006"]
    assert edge_lots[0]["qty"] == 25
    assert edge_lots[1]["qty"] == 10
    assert edge_lots[1]["grade"] == "c"


def test_sync_thriftvintage_paginates_and_preserves_catalog_on_incomplete_sweep(monkeypatch):
    import asyncio

    import httpx

    from anteroom.database import engine

    _seed_lot(
        supplier=sourcing_catalog.SUPPLIER_THRIFT_VINTAGE,
        external_id="old-lot",
        title="Old Thrift Vintage Lot (10 Pieces)",
    )

    page1_products = [
        {
            "id": "new-lot-1",
            "title": "Wholesale Vintage Flannels (12 Pieces)",
            "handle": "vintage-flannels",
            "body_html": "<p>Assorted flannels.</p>",
            "vendor": "Thrift Vintage Fashion",
            "product_type": "Shirts",
            "tags": [],
            "variants": [{"id": 1, "title": "Default Title", "price": "120.00", "available": True, "grams": 4536}],
            "images": [{"src": "https://cdn.shopify.com/s/files/1/flannel.jpg"}],
        }
    ]

    async def fake_partial(_client, page: int, *, timeout: float = 25.0):
        if page == 1:
            return page1_products
        raise httpx.HTTPError("page 2 transient failure")

    monkeypatch.setattr(sourcing_catalog, "_fetch_thriftvintage_page", fake_partial)
    partial_stats = asyncio.run(sourcing_catalog.sync_thriftvintage(engine, page_delay=0))
    assert partial_stats["active"] == 1
    assert partial_stats["marked_inactive"] == 0

    with SessionLocal() as db:
        old_row = db.get(SourcingLot, f"{sourcing_catalog.SUPPLIER_THRIFT_VINTAGE}:old-lot")
        assert old_row is not None and old_row.status == "active"

    async def fake_complete(_client, page: int, *, timeout: float = 25.0):
        return page1_products if page == 1 else []

    monkeypatch.setattr(sourcing_catalog, "_fetch_thriftvintage_page", fake_complete)
    complete_stats = asyncio.run(sourcing_catalog.sync_thriftvintage(engine, page_delay=0))
    assert complete_stats["active"] == 1
    assert complete_stats["marked_inactive"] == 1

    with SessionLocal() as db:
        old_row = db.get(SourcingLot, f"{sourcing_catalog.SUPPLIER_THRIFT_VINTAGE}:old-lot")
        new_row = db.get(SourcingLot, f"{sourcing_catalog.SUPPLIER_THRIFT_VINTAGE}:new-lot-1")
        assert old_row is not None and old_row.status == "inactive"
        assert new_row is not None and new_row.status == "active"


def test_mcp_search_sourcing_lots_supports_thriftvintage_supplier():
    with SessionLocal() as db:
        for i in range(6):
            _seed_sold_item(
                db,
                conv_id=f"tvf-sold-{i}",
                title=f"Vintage Denim Jacket {i}",
                brand="Levi's",
                category="Women > Jackets",
                cost=10.0,
                sale_price=48.0,
                fees=6.0,
            )
        db.commit()

    lot_id = _seed_lot(
        supplier=sourcing_catalog.SUPPLIER_THRIFT_VINTAGE,
        external_id="tvf-9001",
        title="Wholesale Vintage Denim Jackets (10 Pieces)",
    )
    _seed_lot(
        supplier=sourcing_catalog.SUPPLIER_RAGHOUSE,
        external_id="rh-9002",
        title="Raghouse Denim Jackets (10 pcs)",
    )

    client = TestClient(app)
    data, is_err = _call(client, "search_sourcing_lots", {"supplier": "thriftvintage"})
    assert is_err is False
    assert [lot["id"] for lot in data["lots"]] == [lot_id]
    assert data["lots"][0]["projection"]["offer_guidance"]["suggested_offer_usd"] is None

    detail, is_err = _call(client, "get_sourcing_lot", {"lot_id": lot_id})
    assert is_err is False
    assert detail["supplier"] == "thriftvintage"



