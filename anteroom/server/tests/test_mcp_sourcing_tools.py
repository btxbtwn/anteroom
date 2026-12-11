"""Tests for wholesale sourcing catalog sync, COG > 0 sourcing profile, and MCP sourcing tools (#2865)."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from test_hosted_drafts import BOB, cloud, headers  # noqa: F401
from test_seller_sessions import USER_ID, jwks, signing_keys  # noqa: F401

from anteroom.database import SessionLocal
from anteroom.main import app
from anteroom.models.conversation import Conversation
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.models.mcp_token import McpAccessToken, McpOAuthConnection
from anteroom.models.sourcing_lot import SourcingLot
from anteroom.services import sales_ledger, sourcing, sourcing_catalog

SOURCING_TOOLS = {"get_sourcing_profile", "search_sourcing_lots", "get_sourcing_lot"}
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
        with SessionLocal() as db:
            for model in (
                SourcingLot,
                McpAccessToken,
                McpOAuthConnection,
                MarketplaceSale,
                MarketplaceListing,
                Listing,
                ListingRevision,
                Conversation,
            ):
                db.query(model).delete()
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


