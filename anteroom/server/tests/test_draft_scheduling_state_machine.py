"""Hypothesis RuleBasedStateMachine encoding AGENTS.md Exception 2 (scheduled draft publishing)."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule, run_state_machine_as_test
from sqlalchemy.orm import sessionmaker

from anteroom.models.automation import DraftScheduleCadence, ScheduledPublishLog
from anteroom.models.conversation import Conversation, Photo, new_id
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.services import clock, draft_scheduling, listing_persistence

_MARKETS = ("ebay", "poshmark", "mercari", "depop")


def _valid_listing(title: str, price: float = 48.0) -> dict:
    return {
        "title": title,
        "description": "Clean pre-owned jacket.\n\nFlaws: None\nMeasurements: Chest 22 in, Length 27 in",
        "brand": "Patagonia",
        "category": "Men > Coats & Jackets",
        "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Jeans",
        "condition": "Good",
        "price": price,
        "quantity": 1,
        "sku": "SM-001",
        "size": "L",
        "color": "Gray",
        "weight_lb": 1,
        "weight_oz": 2,
        "package_dimensions_in": "12x10x3",
        "ebay_specifics": {
            "brand": "Patagonia",
            "department": "Women",
            "size": "L",
            "sizeType": "Regular",
            "style": "Straight",
            "color": "Gray",
            "type": "Jeans",
        },
    }


def _make_machine(engine):
    Session = sessionmaker(bind=engine)

    class DraftSchedulingMachine(RuleBasedStateMachine):
        def __init__(self) -> None:
            super().__init__()
            self.sim_clock = clock.SimClock(datetime(2026, 11, 2, 10, 0, tzinfo=UTC))
            self._clock_cm = clock.use(self.sim_clock)
            self._clock_cm.__enter__()

            self.draft_ids: list[str] = []
            self.state: dict[str, dict] = {}
            self.published_events: list[dict] = []
            self.edit_counter = 0

            with Session() as db:
                db.query(ScheduledPublishLog).delete()
                db.query(DraftScheduleCadence).delete()
                db.query(MarketplaceSale).delete()
                db.query(Photo).delete()
                db.query(Listing).delete()
                db.query(ListingRevision).delete()
                db.query(Conversation).delete()
                db.commit()

                for idx in range(2):
                    title = f"Patagonia L Scheduled Draft {idx}"
                    conv = Conversation(id=new_id(), title=title, status="draft")
                    db.add(conv)
                    db.flush()
                    photo = Photo(
                        id=new_id(),
                        conversation_id=conv.id,
                        original_filename=f"p{idx}.jpg",
                        stored_filename=f"p{idx}.jpg",
                        mime_type="image/jpeg",
                        size_bytes=2048,
                        checksum=f"chk-init-{idx}",
                        display_order=0,
                    )
                    db.add(photo)
                    rev = listing_persistence.save_revision(
                        db, conv.id, _valid_listing(title), source="manual", commit=False
                    )
                    conv_id = conv.id
                    photo_id = photo.id
                    rev_id = rev.id
                    db.commit()
                    self.draft_ids.append(conv_id)
                    self.state[conv_id] = {
                        "photo_id": photo_id,
                        "current_rev": rev_id,
                        "scheduled_rev": None,
                        "scheduled_markets": set(),
                        "edited_since_schedule": False,
                        "photo_changed_since_schedule": False,
                        "sold": False,
                    }

        def teardown(self) -> None:
            self._clock_cm.__exit__(None, None, None)

        @rule(
            idx=st.sampled_from((0, 1)),
            markets=st.lists(st.sampled_from(_MARKETS), min_size=1, max_size=3, unique=True),
            delay_minutes=st.integers(min_value=15, max_value=180),
        )
        def schedule_specific(self, idx: int, markets: list[str], delay_minutes: int) -> None:
            conv_id = self.draft_ids[idx]
            target_time = self.sim_clock.naive_utc_now() + timedelta(minutes=delay_minutes)
            with (
                Session() as db,
                patch("anteroom.services.validation.get_selected_marketplaces", return_value=[]),
            ):
                try:
                    view = draft_scheduling.schedule_draft(
                        db,
                        conv_id,
                        publish_at=target_time,
                        marketplaces=markets,
                        confirm=True,
                        now=self.sim_clock.naive_utc_now(),
                        mode="specific",
                    )
                except draft_scheduling.SchedulePublishError:
                    return
            st_row = self.state[conv_id]
            st_row["scheduled_rev"] = view["scheduled_revision_id"]
            st_row["scheduled_markets"] = set(view["scheduled_marketplaces"])
            st_row["edited_since_schedule"] = False
            st_row["photo_changed_since_schedule"] = False

        @rule(
            idx=st.sampled_from((0, 1)),
            markets=st.lists(st.sampled_from(_MARKETS), min_size=1, max_size=2, unique=True),
        )
        def schedule_cadence(self, idx: int, markets: list[str]) -> None:
            conv_id = self.draft_ids[idx]
            with (
                Session() as db,
                patch("anteroom.services.validation.get_selected_marketplaces", return_value=[]),
            ):
                try:
                    view = draft_scheduling.schedule_draft(
                        db,
                        conv_id,
                        marketplaces=markets,
                        confirm=True,
                        now=self.sim_clock.naive_utc_now(),
                        mode="cadence",
                        timezone="America/New_York",
                    )
                except draft_scheduling.SchedulePublishError:
                    return
            st_row = self.state[conv_id]
            st_row["scheduled_rev"] = view["scheduled_revision_id"]
            st_row["scheduled_markets"] = set(view["scheduled_marketplaces"])
            st_row["edited_since_schedule"] = False
            st_row["photo_changed_since_schedule"] = False

        @rule(idx=st.sampled_from((0, 1)), delta_price=st.integers(min_value=1, max_value=30))
        def edit_draft(self, idx: int, delta_price: int) -> None:
            conv_id = self.draft_ids[idx]
            self.edit_counter += 1
            new_price = 40.0 + delta_price + (self.edit_counter % 7)
            with Session() as db:
                conv = db.get(Conversation, conv_id)
                assert conv is not None
                rev = listing_persistence.save_revision(
                    db, conv_id, _valid_listing(conv.title, price=new_price), source="manual", commit=False
                )
                rev_id = rev.id
                draft_scheduling.unschedule_on_edit(db, conv_id)
                db.commit()
            st_row = self.state[conv_id]
            st_row["current_rev"] = rev_id
            st_row["edited_since_schedule"] = True
            st_row["scheduled_rev"] = None
            st_row["scheduled_markets"] = set()

        @rule(idx=st.sampled_from((0, 1)))
        def mutate_photo_without_rescheduling(self, idx: int) -> None:
            """Mutate photo metadata directly; digest check must block publishing stale photos."""
            conv_id = self.draft_ids[idx]
            self.edit_counter += 1
            with Session() as db:
                photo = db.get(Photo, self.state[conv_id]["photo_id"])
                if photo is not None:
                    photo.checksum = f"chk-mutated-{self.edit_counter}"
                    db.commit()
                    self.state[conv_id]["photo_changed_since_schedule"] = True

        @rule(idx=st.sampled_from((0, 1)), call_unschedule=st.booleans())
        def record_sale(self, idx: int, call_unschedule: bool) -> None:
            conv_id = self.draft_ids[idx]
            if self.state[conv_id]["sold"]:
                return
            now = self.sim_clock.naive_utc_now()
            with Session() as db:
                db.add(
                    MarketplaceSale(
                        marketplace="ebay",
                        order_id=f"sold-{conv_id[:8]}",
                        line_id=f"line-{conv_id[:8]}",
                        listing_id="100000000999",
                        quantity=1,
                        conversation_id=conv_id,
                        order_status="paid",
                        source="marketplace",
                        sold_at=now,
                        received_at=now,
                    )
                )
                if call_unschedule:
                    draft_scheduling.unschedule_on_sale(db, conv_id)
                db.commit()
            self.state[conv_id]["sold"] = True

        @rule()
        def reflow(self) -> None:
            with Session() as db:
                draft_scheduling.reflow_cadence(db, now=self.sim_clock.naive_utc_now(), commit=True)

        @rule(minutes=st.integers(min_value=10, max_value=1440))
        def advance_clock(self, minutes: int) -> None:
            self.sim_clock.advance(timedelta(minutes=minutes))

        @rule()
        def run_due_publishes(self) -> None:
            async def fake_publisher(conv_id: str, markets: list[str], revision_id: str):
                results = {}
                for marketplace in markets:
                    # Enforce the same media verification hook native preflight calls.
                    with Session() as db:
                        draft_scheduling.verified_scheduled_media(db, conv_id, marketplace)
                        listing = db.get(Listing, conv_id)
                        rev_id = listing.current_revision_id if listing else revision_id
                    st_row = self.state[conv_id]
                    self.published_events.append(
                        {
                            "conv_id": conv_id,
                            "marketplace": marketplace,
                            "rev_id": rev_id,
                            "expected_rev": st_row["scheduled_rev"],
                            "allowed_markets": set(st_row["scheduled_markets"]),
                            "edited": st_row["edited_since_schedule"],
                            "photo_changed": st_row["photo_changed_since_schedule"],
                            "sold": st_row["sold"],
                        }
                    )
                    results[marketplace] = {"state": "published", "listing_id": f"pub-{conv_id[:6]}-{marketplace}"}
                return {"ok": True, "results": results}

            with (
                patch("anteroom.database.SessionLocal", Session),
                patch("anteroom.services.validation.get_selected_marketplaces", return_value=[]),
            ):
                asyncio.run(
                    draft_scheduling.run_due_scheduled_publishes(
                        now=self.sim_clock.naive_utc_now(),
                        publisher=fake_publisher,
                    )
                )

        @invariant()
        def exception_2_invariants_hold(self) -> None:
            for ev in self.published_events:
                assert ev["edited"] is False, f"Published an edited draft: {ev}"
                assert ev["photo_changed"] is False, f"Published after photo change: {ev}"
                assert ev["sold"] is False, f"Published a sold draft: {ev}"
                assert ev["rev_id"] == ev["expected_rev"], f"Published wrong revision: {ev}"
                assert ev["marketplace"] in ev["allowed_markets"], f"Published unscheduled marketplace: {ev}"

    return DraftSchedulingMachine


def test_draft_scheduling_exception2_state_machine(migrated_engine):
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
