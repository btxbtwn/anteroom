"""Differential and property tests for sale_inventory.py and marketplace_delist.py."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy.orm import sessionmaker

from anteroom.models.conversation import Conversation, new_id
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.services import listing_persistence, marketplace_delist, sale_inventory
from anteroom.services.vendoo_import import merge_notes

_SETTINGS = settings(
    derandomize=True,
    database=None,
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)

_MARKETS = ("ebay", "etsy", "poshmark", "mercari", "depop")

def _url(market: str, seq: int) -> str:
    if market == "ebay":
        return f"https://www.ebay.com/itm/{100000000000 + seq}"
    if market == "etsy":
        return f"https://www.etsy.com/listing/{1000000 + seq}"
    if market == "poshmark":
        return f"https://poshmark.com/listing/item-{seq:024x}"
    if market == "mercari":
        return f"https://www.mercari.com/us/item/m{1000000 + seq}/"
    return f"https://www.depop.com/products/shop-item-{seq}/"


@st.composite
def _item_scenario_st(draw):
    quantity = draw(st.integers(min_value=1, max_value=4))
    live_markets = draw(st.lists(st.sampled_from(_MARKETS), min_size=1, max_size=4, unique=True))
    sold_market = draw(st.one_of(st.none(), st.sampled_from(live_markets)))
    sale_status = draw(st.sampled_from(("paid", "cancelled", "refunded")))
    sale_qty = draw(st.integers(min_value=1, max_value=3))
    has_fresh_obs = draw(st.booleans())
    obs_state = draw(st.sampled_from(("active", "sold_out", "ended")))
    obs_qty = draw(st.integers(min_value=0, max_value=5))
    deleted_market = draw(st.one_of(st.none(), st.sampled_from(live_markets)))
    return {
        "quantity": quantity,
        "live_markets": live_markets,
        "sold_market": sold_market,
        "sale_status": sale_status,
        "sale_qty": sale_qty,
        "has_fresh_obs": has_fresh_obs,
        "obs_state": obs_state,
        "obs_qty": obs_qty,
        "deleted_market": deleted_market,
    }


def _reset_tables(Session) -> None:
    with Session() as db:
        db.query(MarketplaceSale).delete()
        db.query(MarketplaceListing).delete()
        db.query(Listing).delete()
        db.query(ListingRevision).delete()
        db.query(Conversation).delete()
        db.commit()


def _seed_scenarios(db, scenarios: list[dict]) -> tuple[list[Conversation], list[sale_inventory.StockKey]]:
    base_time = datetime(2026, 7, 1, 12, 0, tzinfo=UTC).replace(tzinfo=None)
    convs: list[Conversation] = []
    stock_keys: list[sale_inventory.StockKey] = []
    for idx, sc in enumerate(scenarios):
        conv = Conversation(id=new_id(), title=f"Item {idx}", status="draft")
        db.add(conv)
        db.flush()
        rev = listing_persistence.save_revision(
            db,
            conv.id,
            {"title": f"Item {idx}", "price": 25.0, "quantity": sc["quantity"]},
            source="manual",
            commit=False,
        )
        notes_patch: dict = {}
        for m_idx, market in enumerate(sc["live_markets"]):
            url = _url(market, idx * 10 + m_idx + 1)
            item_id = marketplace_delist.listing_id(market, url)
            assert item_id is not None
            obs = None
            if sc["sold_market"] == market and sc["has_fresh_obs"]:
                obs = {
                    "listing_id": item_id,
                    "state": sc["obs_state"],
                    "quantity": sc["obs_qty"],
                    "checked_at": (base_time + timedelta(minutes=10)).isoformat() + "Z",
                }
            db.add(
                MarketplaceListing(
                    conversation_id=conv.id,
                    marketplace=market,
                    state="published",
                    listing_id=item_id,
                    listing_url=url,
                    revision_id=rev.id,
                    listed_at=base_time - timedelta(days=2),
                    inventory_observation=obs,
                )
            )
            if sc["deleted_market"] == market and market != sc["sold_market"]:
                notes_patch.setdefault("marketplaceDelists", {})[market] = {
                    "state": "deleted",
                    "listing_id": item_id,
                    "url": url,
                    "at": (base_time + timedelta(minutes=5)).isoformat() + "Z",
                }
            if sc["sold_market"] == market:
                db.add(
                    MarketplaceSale(
                        marketplace=market,
                        order_id=f"ord-{idx}",
                        line_id=f"line-{idx}",
                        listing_id=item_id,
                        quantity=sc["sale_qty"],
                        conversation_id=conv.id,
                        order_status=sc["sale_status"],
                        source="marketplace",
                        sold_at=base_time,
                        received_at=base_time,
                    )
                )
                stock_keys.append((conv.id, market, item_id))
        if notes_patch:
            conv.notes = merge_notes(conv.notes, notes_patch)
        convs.append(conv)
    db.commit()
    return convs, stock_keys


@_SETTINGS
@given(scenarios=st.lists(_item_scenario_st(), min_size=1, max_size=6))
def test_batch_vs_single_differential_equivalence(migrated_engine, scenarios):
    """Batch listings_for / stocks_after_sales must match single-item listings / stock_after_sale."""
    Session = sessionmaker(bind=migrated_engine)
    _reset_tables(Session)
    with Session() as db:
        convs, stock_keys = _seed_scenarios(db, scenarios)

        # Differential check 1: stocks_after_sales vs stock_after_sale
        batch_stocks = sale_inventory.stocks_after_sales(db, stock_keys)
        for key in stock_keys:
            single_stock = sale_inventory.stock_after_sale(db, *key)
            assert batch_stocks[key] == single_stock

        # Differential check 2: listings_for vs listings
        batch_listings = marketplace_delist.listings_for(db, convs)
        for conv in convs:
            single_listings = marketplace_delist.listings(db, conv.id)
            assert batch_listings[conv.id] == single_listings


@_SETTINGS
@given(
    listed_qty=st.integers(min_value=2, max_value=20),
    sold_qty=st.integers(min_value=1, max_value=5),
    market=st.sampled_from(_MARKETS),
)
def test_multi_unit_item_without_fresh_observation_never_marks_sold_out(
    migrated_engine, listed_qty, sold_qty, market
):
    """Multi-unit safety: without a fresh marketplace stock read, quantity > 1 must NEVER report sold_out."""
    Session = sessionmaker(bind=migrated_engine)
    _reset_tables(Session)
    base_time = datetime(2026, 7, 1, 12, 0, tzinfo=UTC).replace(tzinfo=None)
    url = _url(market, 999001)
    item_id = marketplace_delist.listing_id(market, url)
    assert item_id is not None

    with Session() as db:
        conv = Conversation(id=new_id(), title="Multi-unit item", status="draft")
        db.add(conv)
        db.flush()
        rev = listing_persistence.save_revision(
            db,
            conv.id,
            {"title": "Multi-unit item", "price": 20.0, "quantity": listed_qty},
            source="manual",
            commit=False,
        )
        db.add(
            MarketplaceListing(
                conversation_id=conv.id,
                marketplace=market,
                state="published",
                listing_id=item_id,
                listing_url=url,
                revision_id=rev.id,
                listed_at=base_time - timedelta(days=1),
                inventory_observation=None,
            )
        )
        db.add(
            MarketplaceSale(
                marketplace=market,
                order_id="ord-multi",
                line_id="line-multi",
                listing_id=item_id,
                quantity=sold_qty,
                conversation_id=conv.id,
                order_status="paid",
                source="marketplace",
                sold_at=base_time,
                received_at=base_time,
            )
        )
        db.commit()

        stock = sale_inventory.stock_after_sale(db, conv.id, market, item_id)
        assert stock["status"] == "unknown"
        assert stock["remaining"] is None


@_SETTINGS
@given(
    remaining_qty=st.integers(min_value=1, max_value=25),
    market=st.sampled_from(_MARKETS),
)
def test_fresh_observation_with_positive_quantity_reports_remaining(
    migrated_engine, remaining_qty, market
):
    """Fresh post-sale observation with remaining > 0 must report remaining, never sold_out."""
    Session = sessionmaker(bind=migrated_engine)
    _reset_tables(Session)
    base_time = datetime(2026, 7, 1, 12, 0, tzinfo=UTC).replace(tzinfo=None)
    url = _url(market, 888001)
    item_id = marketplace_delist.listing_id(market, url)
    assert item_id is not None

    with Session() as db:
        conv = Conversation(id=new_id(), title="Fresh obs item", status="draft")
        db.add(conv)
        db.flush()
        rev = listing_persistence.save_revision(
            db,
            conv.id,
            {"title": "Fresh obs item", "price": 30.0, "quantity": remaining_qty + 1},
            source="manual",
            commit=False,
        )
        db.add(
            MarketplaceListing(
                conversation_id=conv.id,
                marketplace=market,
                state="published",
                listing_id=item_id,
                listing_url=url,
                revision_id=rev.id,
                listed_at=base_time - timedelta(days=1),
                inventory_observation={
                    "listing_id": item_id,
                    "state": "active",
                    "quantity": remaining_qty,
                    "checked_at": (base_time + timedelta(minutes=2)).isoformat() + "Z",
                },
            )
        )
        db.add(
            MarketplaceSale(
                marketplace=market,
                order_id="ord-obs",
                line_id="line-obs",
                listing_id=item_id,
                quantity=1,
                conversation_id=conv.id,
                order_status="paid",
                source="marketplace",
                sold_at=base_time,
                received_at=base_time,
            )
        )
        db.commit()

        stock = sale_inventory.stock_after_sale(db, conv.id, market, item_id)
        assert stock == {"status": "remaining", "remaining": remaining_qty}
