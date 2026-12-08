"""Hypothesis RuleBasedStateMachine encoding AGENTS.md Exception 1 (post-sale auto-delist)."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule, run_state_machine_as_test
from sqlalchemy.orm import sessionmaker

from anteroom.models.conversation import Conversation, new_id
from anteroom.models.job import Job, JobEvent
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.services import clock, listing_persistence, marketplace_delist, sale_delist_followup as followup
from anteroom.services.vendoo_import import merge_notes

_MARKETS = ("ebay", "etsy", "poshmark", "mercari", "depop")


def _url_for(market: str, seq: int) -> str:
    if market == "ebay":
        return f"https://www.ebay.com/itm/{100000000000 + seq}"
    if market == "etsy":
        return f"https://www.etsy.com/listing/{1000000 + seq}"
    if market == "poshmark":
        return f"https://poshmark.com/listing/item-{seq:024x}"
    if market == "mercari":
        return f"https://www.mercari.com/us/item/m{1000000 + seq}/"
    return f"https://www.depop.com/products/shop-item-{seq}/"


def _make_machine(engine):
    Session = sessionmaker(bind=engine)

    class SaleDelistMachine(RuleBasedStateMachine):
        def __init__(self) -> None:
            super().__init__()
            self.sim_clock = clock.SimClock(datetime(2026, 11, 1, 12, 0, tzinfo=UTC))
            self._clock_cm = clock.use(self.sim_clock)
            self._clock_cm.__enter__()

            self.seq = 10
            self.autodelist_on = False
            self.chrome_connected = True
            self.sold_markets: set[str] = set()
            self.relisted_after_sale: set[tuple[str, str]] = set()
            self.remaining_stock_now: int | None = None
            self.sale_id: str | None = None
            self.sale_market: str | None = None
            self.sale_listing_id: str | None = None
            self.attempted_delists: list[dict] = []
            self.current_ids: dict[str, str] = {}

            followup._next.clear()
            followup._running.clear()
            followup._rerun_on_reconnect.clear()
            with followup._sweep_lock:
                followup._sweep_cache.clear()

            with Session() as db:
                db.query(MarketplaceSale).delete()
                db.query(MarketplaceListing).delete()
                db.query(JobEvent).delete()
                db.query(Job).delete()
                db.query(Listing).delete()
                db.query(ListingRevision).delete()
                db.query(Conversation).delete()
                db.commit()

                conv = Conversation(id=new_id(), title="State Machine Item", status="draft")
                db.add(conv)
                db.flush()
                rev = listing_persistence.save_revision(
                    db,
                    conv.id,
                    {"title": "State Machine Item", "price": 45.0, "quantity": 1},
                    source="manual",
                    commit=False,
                )
                listed_at = self.sim_clock.naive_utc_now() - timedelta(days=3)
                for market in _MARKETS:
                    self.seq += 1
                    url = _url_for(market, self.seq)
                    item_id = marketplace_delist.listing_id(market, url)
                    assert item_id is not None
                    self.current_ids[market] = item_id
                    db.add(
                        MarketplaceListing(
                            conversation_id=conv.id,
                            marketplace=market,
                            state="published",
                            listing_id=item_id,
                            listing_url=url,
                            revision_id=rev.id,
                            listed_at=listed_at,
                        )
                    )
                conv.notes = merge_notes(conv.notes, {"vendooStatus": "active"})
                db.commit()
                self.conv_id = conv.id
                self.rev_id = rev.id

        def teardown(self) -> None:
            self._clock_cm.__exit__(None, None, None)

        @rule(market=st.sampled_from(_MARKETS), initial_qty=st.sampled_from((1, 3)))
        def record_sale(self, market: str, initial_qty: int) -> None:
            if self.sale_id is not None:
                return
            now = self.sim_clock.naive_utc_now()
            item_id = self.current_ids[market]
            with Session() as db:
                if initial_qty > 1:
                    listing_persistence.save_revision(
                        db,
                        self.conv_id,
                        {"title": "State Machine Item", "price": 45.0, "quantity": initial_qty},
                        source="manual",
                        commit=False,
                    )
                    self.remaining_stock_now = initial_qty - 1
                else:
                    self.remaining_stock_now = 0
                sale = MarketplaceSale(
                    marketplace=market,
                    order_id=f"ord-{self.seq}",
                    line_id=f"line-{self.seq}",
                    listing_id=item_id,
                    quantity=1,
                    conversation_id=self.conv_id,
                    order_status="paid",
                    source="marketplace",
                    sold_at=now,
                    received_at=now,
                )
                db.add(sale)
                db.commit()
                self.sale_id = sale.id
                self.sale_market = market
                self.sale_listing_id = item_id
                self.sold_markets.add(market)

        @rule(new_status=st.sampled_from(("cancelled", "refunded")))
        def cancel_or_refund_sale(self, new_status: str) -> None:
            if self.sale_id is None:
                return
            with Session() as db:
                sale = db.get(MarketplaceSale, self.sale_id)
                if sale is not None and sale.order_status == "paid":
                    sale.order_status = new_status
                    db.commit()

        @rule(remaining=st.integers(min_value=0, max_value=3))
        def observe_remaining_stock(self, remaining: int) -> None:
            if self.sale_market is None or self.sale_listing_id is None:
                return
            self.sim_clock.advance(timedelta(seconds=5))
            obs_time = self.sim_clock.utc_now().isoformat()
            with Session() as db:
                row = (
                    db.query(MarketplaceListing)
                    .filter_by(conversation_id=self.conv_id, marketplace=self.sale_market)
                    .first()
                )
                if row is not None:
                    row.inventory_observation = {
                        "listing_id": self.sale_listing_id,
                        "state": "active" if remaining > 0 else "sold_out",
                        "quantity": remaining,
                        "checked_at": obs_time,
                    }
                    db.commit()
                    self.remaining_stock_now = remaining

        @rule(market=st.sampled_from(_MARKETS))
        def relist_on_marketplace(self, market: str) -> None:
            if market == self.sale_market:
                return
            self.sim_clock.advance(timedelta(seconds=10))
            self.seq += 1
            new_url = _url_for(market, self.seq)
            new_item_id = marketplace_delist.listing_id(market, new_url)
            assert new_item_id is not None
            with Session() as db:
                row = (
                    db.query(MarketplaceListing)
                    .filter_by(conversation_id=self.conv_id, marketplace=market)
                    .first()
                )
                if row is not None:
                    row.listing_id = new_item_id
                    row.listing_url = new_url
                    row.state = "published"
                    row.listed_at = self.sim_clock.naive_utc_now()
                    db.commit()
                    self.current_ids[market] = new_item_id
                    if self.sale_id is not None:
                        self.relisted_after_sale.add((market, new_item_id))

        @rule(enabled=st.booleans())
        def toggle_autodelist(self, enabled: bool) -> None:
            self.autodelist_on = enabled

        @rule(connected=st.booleans())
        def toggle_chrome(self, connected: bool) -> None:
            self.chrome_connected = connected

        @rule(minutes=st.integers(min_value=1, max_value=90))
        def advance_clock(self, minutes: int) -> None:
            self.sim_clock.advance(timedelta(minutes=minutes))

        @rule()
        def run_followup_sweep(self) -> None:
            autodelist_snapshot = self.autodelist_on
            remaining_snapshot = self.remaining_stock_now
            sale_paid_now = False
            if self.sale_id is not None:
                with Session() as db:
                    s = db.get(MarketplaceSale, self.sale_id)
                    sale_paid_now = bool(s is not None and s.order_status == "paid")

            async def fake_ebay(item_id, record=None, **_kwargs):
                self.attempted_delists.append(
                    {
                        "market": "ebay",
                        "listing_id": item_id,
                        "autodelist": autodelist_snapshot,
                        "remaining": remaining_snapshot,
                        "sale_paid": sale_paid_now,
                    }
                )
                return {"ok": True, "state": "deleted"}

            async def fake_etsy(item_id, **_kwargs):
                self.attempted_delists.append(
                    {
                        "market": "etsy",
                        "listing_id": item_id,
                        "autodelist": autodelist_snapshot,
                        "remaining": remaining_snapshot,
                        "sale_paid": sale_paid_now,
                    }
                )
                return {"ok": True, "state": "deleted"}

            async def fake_bridge(action, job_id, payload, **_kwargs):
                market = payload["marketplace"]
                item_id = marketplace_delist.listing_id(market, payload.get("url")) or payload.get("listing_id")
                self.attempted_delists.append(
                    {
                        "market": market,
                        "listing_id": item_id,
                        "autodelist": autodelist_snapshot,
                        "remaining": remaining_snapshot,
                        "sale_paid": sale_paid_now,
                    }
                )
                if not self.chrome_connected:
                    return {"ok": False, "error": "Chrome disconnected", "error_code": "chrome_unavailable"}
                return {"ok": True, "state": "deleted"}

            with (
                patch("anteroom.database.SessionLocal", Session),
                patch("anteroom.services.user_settings.autodelist_enabled", return_value=self.autodelist_on),
                patch("anteroom.services.mac_workspace.account_shown", return_value=False),
                patch("anteroom.services.cloud_sessions.has_active_session", return_value=False),
                patch("anteroom.services.extension_connection.current_extension") as ext_mock,
                patch("anteroom.services.marketplace_delist._delete_ebay", side_effect=fake_ebay),
                patch("anteroom.services.marketplace_delist._delete_etsy", side_effect=fake_etsy),
                patch("anteroom.services.browser_bridge.request", side_effect=fake_bridge),
                patch("anteroom.services.sale_quantity_sync.retry_due_sync_events", AsyncMock(return_value=None)),
                patch("anteroom.services.sale_quantity_sync.record_delist_outcomes", return_value=None),
            ):
                ext_mock.return_value.connected = self.chrome_connected
                asyncio.run(followup.run(session_factory=Session))

        @invariant()
        def exception_1_invariants_hold(self) -> None:
            for call in self.attempted_delists:
                # 1. Never delist the marketplace that sold.
                assert call["market"] not in self.sold_markets, f"Delisted sold marketplace: {call}"
                # 2. Never delist a relisted/unpinned listing ID created after the sale.
                assert (call["market"], call["listing_id"]) not in self.relisted_after_sale, (
                    f"Delisted relisted listing: {call}"
                )
                # 3. Never delist while autodelist toggle is OFF.
                assert call["autodelist"] is True, f"Delisted while autodelist OFF: {call}"
                # 4. Never delist a cancelled/refunded order.
                assert call["sale_paid"] is True, f"Delisted non-paid order: {call}"
                # 5. Never delist when remaining stock > 0.
                assert not (call["remaining"] is not None and call["remaining"] > 0), (
                    f"Delisted while remaining stock > 0: {call}"
                )

    return SaleDelistMachine


def test_sale_delist_exception1_state_machine(migrated_engine):
    machine_cls = _make_machine(migrated_engine)
    run_state_machine_as_test(
        machine_cls,
        settings=settings(
            derandomize=True,
            database=None,
            max_examples=20,
            stateful_step_count=15,
            deadline=None,
        ),
    )
