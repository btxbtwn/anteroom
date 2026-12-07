"""Regression tests for deferring and retrying opt-in Chrome work across extension disconnects.

Covers the approved opt-in automations (Scheduled Draft Publishing, Unattended
Auto-Relist, Post-Sale Auto-Delist, Post-Sale Auto-Adjust Quantity / Mercari
relist) plus read-only reconciliation on both Mac and Hosted reconnects, while
preserving the publishing invariant (no ad-hoc queueing, no blind retries of
mid-flight uncertain writes, and no publishing edited/sold drafts).
"""
from __future__ import annotations

import asyncio
import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.database import Base
from anteroom.models.automation import MarketplaceRelistLog, MarketplaceRelistRule, ScheduledPublishLog
from anteroom.models.conversation import Conversation, Photo, new_id
from anteroom.models.job import Job
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale, SaleSyncEvent
from anteroom.services import (
    auto_relist,
    draft_scheduling,
    hosted_browser_relay,
    listing_persistence,
    marketplace_accounts,
    marketplace_delist,
    sale_delist_followup,
    sale_quantity_sync,
)
from anteroom.services.extension_connection import MARKETPLACE_ACTIONS, ExtensionManager, _run_reconnect_work
from anteroom.services.vendoo_import import merge_notes, parse_notes


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _valid_listing(title: str = "Patagonia L Vintage Denim Jacket Blue", price: float = 45.0, quantity: int = 1) -> dict:
    full_title = title if title.startswith("Patagonia L ") else f"Patagonia L Vintage {title} Blue"
    return {
        "title": full_title,
        "description": "Great pre-owned condition denim jacket with clean seams and intact hardware.\n\nFlaws: None",
        "brand": "Patagonia",
        "category": "Men > Coats & Jackets",
        "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Jeans",
        "condition": "Good",
        "price": price,
        "quantity": quantity,
        "weight_lb": 1,
        "weight_oz": 4,
        "package_dimensions_in": "13x10x3",
        "size": "L",
        "color": "Blue",
        "material": "Cotton",
        "sku": "SKU-EXT-1",
        "ebay_specifics": {
            "brand": "Patagonia",
            "department": "Women",
            "size": "L",
            "sizeType": "Regular",
            "style": "Straight",
            "color": "Blue",
            "type": "Jeans",
        },
        "poshmark_specifics": {"department": "Men", "category": "Jackets & Coats", "size": "L", "original_price": 90},
        "mercari_specifics": {"price": int(price)},
        "depop_specifics": {
            "source": ["Preloved"],
            "age": "Modern",
            "style": ["Casual"],
            "parcelSize": "Medium",
            "occasion": ["Casual"],
        },
    }


class _BaseDisconnectDBTest(unittest.TestCase):
    def setUp(self):
        from tempfile import TemporaryDirectory

        folder = self.enterContext(TemporaryDirectory())
        self.engine = create_engine(
            f"sqlite:///{folder}/disconnect.db",
            connect_args={"check_same_thread": False},
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.db = self.Session()
        self.enterContext(patch("anteroom.database.SessionLocal", self.Session))
        self.enterContext(patch("anteroom.services.validation.get_selected_marketplaces", return_value=[]))
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.db.close)

    def _create_draft(self, title: str = "Vintage Denim Jacket", price: float = 45.0, quantity: int = 1):
        conv = Conversation(id=new_id(), title=title, status="active")
        self.db.add(conv)
        self.db.add(Photo(
            id=new_id(), conversation_id=conv.id, original_filename="photo1.jpg",
            stored_filename="photo1.jpg", mime_type="image/jpeg", size_bytes=1024, display_order=0,
        ))
        self.db.commit()
        rev = listing_persistence.save_revision(
            self.db, conv.id, _valid_listing(title=title, price=price, quantity=quantity),
            source="manual", commit=True,
        )
        listing = self.db.query(Listing).filter_by(conversation_id=conv.id).one()
        return conv, listing, rev


class ScheduledDraftChromeDisconnectTest(_BaseDisconnectDBTest):
    def test_scheduled_draft_waits_for_chrome_while_api_draft_publishes_then_runs_on_reconnect(self):
        now = _now()
        due_time = now + timedelta(minutes=10)
        posh_conv, _, posh_rev = self._create_draft("Poshmark Jacket")
        ebay_conv, _, ebay_rev = self._create_draft("eBay Jacket")

        draft_scheduling.schedule_draft(
            self.db, posh_conv.id, publish_at=due_time, marketplaces=["poshmark"], confirm=True, now=now,
        )
        draft_scheduling.schedule_draft(
            self.db, ebay_conv.id, publish_at=due_time, marketplaces=["ebay"], confirm=True, now=now,
        )

        published: list[tuple[str, list[str], str | None]] = []

        async def fake_publish(conv_id, markets, rev_id):
            published.append((conv_id, list(markets), rev_id))
            return {"ok": True, "detail": [{"marketplace": m, "ok": True} for m in markets]}

        disconnected = SimpleNamespace(connected=False, capabilities=frozenset())
        connected = SimpleNamespace(connected=True, capabilities=frozenset({MARKETPLACE_ACTIONS}))

        with (
            patch("anteroom.services.extension_connection.extension_manager", disconnected),
            patch("anteroom.services.cloud_sessions.has_active_write_session", return_value=False),
            patch("anteroom.services.automation_actions.publish_revision", side_effect=fake_publish),
        ):
            outcomes = asyncio.run(draft_scheduling.run_due_scheduled_publishes(now=due_time + timedelta(seconds=5)))

        # eBay published immediately; Poshmark stayed queued as scheduled with no failure log.
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(outcomes[0]["conversation_id"], ebay_conv.id)
        self.assertEqual(published, [(ebay_conv.id, ["ebay"], ebay_rev.id)])
        self.db.expire_all()
        posh_listing = self.db.query(Listing).filter_by(conversation_id=posh_conv.id).one()
        self.assertEqual(posh_listing.scheduled_status, "scheduled")
        self.assertIsNone(posh_listing.scheduled_error)
        self.assertTrue(posh_listing.ready_to_list)
        failed_logs = self.db.query(ScheduledPublishLog).filter_by(
            conversation_id=posh_conv.id, status="failed",
        ).count()
        self.assertEqual(failed_logs, 0)

        # Once Chrome reconnects, the deferred Poshmark draft publishes automatically.
        with (
            patch("anteroom.services.extension_connection.extension_manager", connected),
            patch("anteroom.services.cloud_sessions.has_active_write_session", return_value=False),
            patch("anteroom.services.automation_actions.publish_revision", side_effect=fake_publish),
        ):
            outcomes_after = asyncio.run(draft_scheduling.run_due_scheduled_publishes(now=due_time + timedelta(minutes=2)))

        self.assertEqual(len(outcomes_after), 1)
        self.assertEqual(outcomes_after[0]["conversation_id"], posh_conv.id)
        self.assertTrue(outcomes_after[0]["ok"])
        self.assertEqual(published[-1], (posh_conv.id, ["poshmark"], posh_rev.id))
        self.db.expire_all()
        self.assertEqual(self.db.query(Listing).filter_by(conversation_id=posh_conv.id).one().scheduled_status, "published")

    def test_scheduled_draft_edited_while_waiting_for_chrome_is_unscheduled_and_never_publishes(self):
        now = _now()
        due_time = now + timedelta(minutes=10)
        conv, _, rev = self._create_draft("Edited Jacket")
        draft_scheduling.schedule_draft(
            self.db, conv.id, publish_at=due_time, marketplaces=["poshmark"], confirm=True, now=now,
        )

        disconnected = SimpleNamespace(connected=False, capabilities=frozenset())
        connected = SimpleNamespace(connected=True, capabilities=frozenset({MARKETPLACE_ACTIONS}))
        publish_mock = AsyncMock(return_value={"ok": True, "detail": []})

        with (
            patch("anteroom.services.extension_connection.extension_manager", disconnected),
            patch("anteroom.services.cloud_sessions.has_active_write_session", return_value=False),
            patch("anteroom.services.automation_actions.publish_revision", publish_mock),
        ):
            self.assertEqual(asyncio.run(draft_scheduling.run_due_scheduled_publishes(now=due_time + timedelta(seconds=5))), [])

        # Seller edits the draft while Chrome is away -> unschedules it.
        listing_persistence.save_revision(
            self.db, conv.id, {**rev.listing_json, "title": "Edited Jacket Updated"},
            source="manual", commit=True,
        )

        with (
            patch("anteroom.services.extension_connection.extension_manager", connected),
            patch("anteroom.services.cloud_sessions.has_active_write_session", return_value=False),
            patch("anteroom.services.automation_actions.publish_revision", publish_mock),
        ):
            self.assertEqual(asyncio.run(draft_scheduling.run_due_scheduled_publishes(now=due_time + timedelta(minutes=2))), [])
        publish_mock.assert_not_awaited()

    def test_scheduled_draft_pre_dispatch_chrome_disconnect_restores_scheduled_without_failing(self):
        now = _now()
        due_time = now + timedelta(minutes=10)
        conv, _, _ = self._create_draft("Race Jacket")
        draft_scheduling.schedule_draft(
            self.db, conv.id, publish_at=due_time, marketplaces=["poshmark"], confirm=True, now=now,
        )
        connected = SimpleNamespace(connected=True, capabilities=frozenset({MARKETPLACE_ACTIONS}))

        async def pre_dispatch_disconnect(_conv_id, _markets, _rev_id):
            return {
                "ok": False,
                "failed": ["poshmark"],
                "error": "Poshmark didn't list: Connect Chrome first.",
                "errors": {"poshmark": "Connect Chrome first."},
                "chrome_deferred": True,
                "detail": [],
            }

        with (
            patch("anteroom.services.extension_connection.extension_manager", connected),
            patch("anteroom.services.cloud_sessions.has_active_write_session", return_value=False),
            patch("anteroom.services.automation_actions.publish_revision", side_effect=pre_dispatch_disconnect),
        ):
            outcomes = asyncio.run(draft_scheduling.run_due_scheduled_publishes(now=due_time + timedelta(seconds=5)))

        self.assertEqual(outcomes, [])
        self.db.expire_all()
        listing = self.db.query(Listing).filter_by(conversation_id=conv.id).one()
        self.assertEqual(listing.scheduled_status, "scheduled")
        self.assertIsNone(listing.scheduled_error)
        self.assertEqual(self.db.query(ScheduledPublishLog).filter_by(conversation_id=conv.id, status="failed").count(), 0)

    def test_scheduled_draft_cloud_poshmark_still_publishes_when_chrome_disconnected(self):
        now = _now()
        due_time = now + timedelta(minutes=10)
        conv, _, _ = self._create_draft("Cloud Posh Jacket")
        draft_scheduling.schedule_draft(
            self.db, conv.id, publish_at=due_time, marketplaces=["poshmark"], confirm=True, now=now,
        )
        disconnected = SimpleNamespace(connected=False, capabilities=frozenset())
        publish_mock = AsyncMock(return_value={"ok": True, "detail": [{"marketplace": "poshmark", "ok": True}]})

        with (
            patch("anteroom.services.extension_connection.extension_manager", disconnected),
            patch("anteroom.services.cloud_sessions.has_active_write_session", return_value=True),
            patch("anteroom.services.automation_actions.publish_revision", publish_mock),
        ):
            outcomes = asyncio.run(draft_scheduling.run_due_scheduled_publishes(now=due_time + timedelta(seconds=5)))

        self.assertEqual(len(outcomes), 1)
        self.assertTrue(outcomes[0]["ok"])
        publish_mock.assert_awaited_once()

    def test_mixed_scheduled_draft_publishes_ready_channels_and_reconnect_runs_only_never_attempted_once(self):
        """Synthetic mixed outcome: 4 scheduled (eBay, Poshmark, Depop, Mercari), Etsy excluded.

        While Bridge is disconnected (eBay API + Poshmark Cloud available), only eBay & Poshmark
        publish; Depop & Mercari never start. On Bridge reconnect, ONLY Depop & Mercari are
        selected, at most once each, with the original revision and selection; already-listed
        (eBay, Poshmark) and originally excluded (Etsy) channels stay completely untouched.
        """
        from anteroom.services import extension_reconnect

        now = _now()
        due_time = now + timedelta(minutes=10)
        conv, _, rev = self._create_draft("Synthetic Mixed Jacket")
        original_selection = ["ebay", "poshmark", "depop", "mercari"]
        draft_scheduling.schedule_draft(
            self.db,
            conv.id,
            publish_at=due_time,
            marketplaces=original_selection,
            confirm=True,
            now=now,
        )

        dispatched_calls: list[tuple[str, list[str], str | None, list[str]]] = []

        async def recording_publish(conv_id: str, markets: list[str], rev_id: str | None) -> dict:
            claim = draft_scheduling._active_claim.get()
            assert claim is not None
            dispatched_calls.append((conv_id, list(markets), rev_id, list(claim["marketplaces"])))
            # Persist each published channel as Listed, mirroring real native_marketplaces.list_now.
            with self.Session() as db:
                for m in markets:
                    db.add(MarketplaceListing(
                        id=new_id(),
                        conversation_id=conv_id,
                        marketplace=m,
                        state="published",
                        revision_id=rev_id,
                        listing_id=f"{m}-live-1",
                        listing_url=f"https://example.test/{m}/{m}-live-1",
                    ))
                db.commit()
            return {"ok": True, "detail": [{"marketplace": m, "ok": True} for m in markets]}

        disconnected = SimpleNamespace(connected=False, capabilities=frozenset())
        connected = SimpleNamespace(connected=True, capabilities=frozenset({MARKETPLACE_ACTIONS}))

        def cloud_write_ready(market: str, _db=None) -> bool:
            return market == "poshmark"

        # Pass 1: Bridge disconnected -> eBay (API) + Poshmark (Cloud) publish; Depop & Mercari stay deferred.
        with (
            patch("anteroom.services.extension_connection.extension_manager", disconnected),
            patch("anteroom.services.cloud_sessions.has_active_write_session", side_effect=cloud_write_ready),
            patch("anteroom.services.automation_actions.publish_revision", side_effect=recording_publish),
        ):
            first_outcomes = asyncio.run(draft_scheduling.run_due_scheduled_publishes(now=due_time + timedelta(seconds=5)))

        self.assertEqual(len(first_outcomes), 1)
        self.assertEqual(first_outcomes[0]["status"], "deferred_chrome")
        self.assertEqual(first_outcomes[0]["marketplaces"], ["ebay", "poshmark"])
        self.assertEqual(first_outcomes[0]["deferred_marketplaces"], ["depop", "mercari"])
        self.assertEqual(dispatched_calls, [(conv.id, ["ebay", "poshmark"], rev.id, original_selection)])

        # Pass 2: Bridge STILL disconnected -> nothing is re-dispatched.
        with (
            patch("anteroom.services.extension_connection.extension_manager", disconnected),
            patch("anteroom.services.cloud_sessions.has_active_write_session", side_effect=cloud_write_ready),
            patch("anteroom.services.automation_actions.publish_revision", side_effect=recording_publish),
        ):
            self.assertEqual(
                asyncio.run(draft_scheduling.run_due_scheduled_publishes(now=due_time + timedelta(minutes=1))),
                [],
            )
        self.assertEqual(len(dispatched_calls), 1)

        # Pass 3: Bridge reconnects -> ONLY Depop & Mercari run, once each, with original revision & selection.
        with (
            patch("anteroom.services.extension_connection.extension_manager", connected),
            patch("anteroom.services.cloud_sessions.has_active_write_session", side_effect=cloud_write_ready),
            patch("anteroom.services.automation_actions.publish_revision", side_effect=recording_publish),
            patch("anteroom.services.native_marketplaces.reconcile_after_reconnect", new=AsyncMock()),
            patch("anteroom.services.marketplace_delist.reconcile_removals", new=AsyncMock()),
            patch("anteroom.services.sale_delist_followup.run", new=AsyncMock()),
            patch("anteroom.services.auto_relist.run_auto_relist", new=AsyncMock(return_value=[])),
            patch("anteroom.services.mac_workspace.account_shown", return_value=False),
            patch.object(extension_reconnect, "datetime", SimpleNamespace(now=lambda _tz=None: (due_time + timedelta(minutes=2)).replace(tzinfo=UTC))),
        ):
            asyncio.run(extension_reconnect.run_reconnect_catchup(capabilities=frozenset({MARKETPLACE_ACTIONS}), hosted=False))

        self.assertEqual(len(dispatched_calls), 2)
        self.assertEqual(dispatched_calls[1], (conv.id, ["depop", "mercari"], rev.id, original_selection))

        # Pass 4: Second reconnect / subsequent tick -> nothing runs again (at-most-once).
        with (
            patch("anteroom.services.extension_connection.extension_manager", connected),
            patch("anteroom.services.cloud_sessions.has_active_write_session", side_effect=cloud_write_ready),
            patch("anteroom.services.automation_actions.publish_revision", side_effect=recording_publish),
        ):
            self.assertEqual(
                asyncio.run(draft_scheduling.run_due_scheduled_publishes(
                    now=due_time + timedelta(minutes=3), include_chrome_failed=True,
                )),
                [],
            )
        self.assertEqual(len(dispatched_calls), 2)

        # Verify exact persisted marketplace rows: eBay, Poshmark, Depop, Mercari once each; Etsy never touched.
        self.db.expire_all()
        rows = self.db.query(MarketplaceListing).filter_by(conversation_id=conv.id).all()
        self.assertEqual(sorted(r.marketplace for r in rows), ["depop", "ebay", "mercari", "poshmark"])
        self.assertNotIn("etsy", {r.marketplace for r in rows})
        listing = self.db.query(Listing).filter_by(conversation_id=conv.id).one()
        self.assertEqual(listing.scheduled_status, "published")
        self.assertFalse(listing.ready_to_list)

    def test_sunday_mixed_failed_scheduled_draft_reconnect_runs_only_never_attempted_channels_once(self):
        """Synthetic Sunday-style readback: eBay & Poshmark already Listed, Depop & Mercari never started.

        Simulates a pre-existing failed scheduled draft where eBay and Poshmark are already
        published, Depop and Mercari failed pre-dispatch because Bridge was disconnected (zero
        jobs created), and Etsy was originally excluded. Proves reconnect selects ONLY Depop
        and Mercari, at most once each, with the original revision and selection, while
        leaving eBay, Poshmark, and Etsy untouched—and never retries non-Chrome or already-attempted failures.
        """
        from anteroom.services import extension_reconnect

        now = _now()
        due_time = now + timedelta(minutes=10)
        conv, _, rev = self._create_draft("Synthetic Sunday Readback Coat")
        original_selection = ["ebay", "poshmark", "depop", "mercari"]
        draft_scheduling.schedule_draft(
            self.db,
            conv.id,
            publish_at=due_time,
            marketplaces=original_selection,
            confirm=True,
            now=now,
        )

        # Seed Sunday's exact persisted mixed state: eBay + Poshmark already Listed;
        # Depop + Mercari never started (Connect Chrome first., zero Job rows); Etsy excluded.
        ebay_row = MarketplaceListing(
            id=new_id(), conversation_id=conv.id, marketplace="ebay", state="published",
            revision_id=rev.id, listing_id="ebay-sunday-1", listing_url="https://www.ebay.com/itm/123456789012",
            updated_at=due_time + timedelta(seconds=3),
        )
        posh_row = MarketplaceListing(
            id=new_id(), conversation_id=conv.id, marketplace="poshmark", state="published",
            revision_id=rev.id, listing_id="68c5e3f449d8d81111111111",
            listing_url="https://poshmark.com/listing/Synthetic-Sunday-Coat-68c5e3f449d8d81111111111",
            updated_at=due_time + timedelta(seconds=4),
        )
        self.db.add_all([ebay_row, posh_row])
        listing = self.db.query(Listing).filter_by(conversation_id=conv.id).one()
        listing.scheduled_status = "failed"
        listing.scheduled_error = "Depop didn't list: Connect Chrome first.; Mercari didn't list: Connect Chrome first."
        self.db.add(ScheduledPublishLog(
            id=new_id(),
            conversation_id=conv.id,
            revision_id=rev.id,
            marketplaces=original_selection,
            scheduled_for=due_time,
            status="failed",
            results={
                "ok": False,
                "failed": ["depop", "mercari"],
                "errors": {
                    "depop": "Connect Chrome first.",
                    "mercari": "Connect Chrome first.",
                },
                "detail": [{"marketplace": "ebay", "ok": True}, {"marketplace": "poshmark", "ok": True}],
            },
            error=listing.scheduled_error,
            created_at=due_time + timedelta(seconds=5),
            finished_at=due_time + timedelta(seconds=5),
        ))

        # Second synthetic draft: Depop WAS already attempted (a Job exists) -> must NOT retry on reconnect.
        conv_attempted, _, rev_attempted = self._create_draft("Synthetic Already Attempted Coat")
        draft_scheduling.schedule_draft(
            self.db, conv_attempted.id, publish_at=due_time,
            marketplaces=["ebay", "depop"], confirm=True, now=now,
        )
        self.db.add(MarketplaceListing(
            id=new_id(), conversation_id=conv_attempted.id, marketplace="ebay", state="published",
            revision_id=rev_attempted.id, listing_id="ebay-att-1",
            listing_url="https://www.ebay.com/itm/999999999999",
        ))
        self.db.add(Job(
            id=new_id(), conversation_id=conv_attempted.id, approved_revision_id=rev_attempted.id,
            listing_snapshot={}, status="failed", current_step="native_depop_list",
            created_at=due_time + timedelta(seconds=2),
        ))
        listing_att = self.db.query(Listing).filter_by(conversation_id=conv_attempted.id).one()
        listing_att.scheduled_status = "failed"
        listing_att.scheduled_error = "Depop didn't list: Connect Chrome first."
        self.db.add(ScheduledPublishLog(
            id=new_id(),
            conversation_id=conv_attempted.id,
            revision_id=rev_attempted.id,
            marketplaces=["ebay", "depop"],
            scheduled_for=due_time,
            status="failed",
            results={"ok": False, "failed": ["depop"], "errors": {"depop": "Connect Chrome first."}},
            error=listing_att.scheduled_error,
            created_at=due_time + timedelta(seconds=5),
            finished_at=due_time + timedelta(seconds=5),
        ))
        self.db.commit()

        dispatched: list[tuple[str, list[str], str | None, list[str]]] = []

        async def recording_publish(conv_id: str, markets: list[str], rev_id: str | None) -> dict:
            claim = draft_scheduling._active_claim.get()
            assert claim is not None
            dispatched.append((conv_id, list(markets), rev_id, list(claim["marketplaces"])))
            with self.Session() as db:
                for m in markets:
                    db.add(MarketplaceListing(
                        id=new_id(),
                        conversation_id=conv_id,
                        marketplace=m,
                        state="published",
                        revision_id=rev_id,
                        listing_id=f"{m}-reconnect-1",
                        listing_url=f"https://example.test/{m}/{m}-reconnect-1",
                    ))
                db.commit()
            return {"ok": True, "detail": [{"marketplace": m, "ok": True} for m in markets]}

        connected = SimpleNamespace(connected=True, capabilities=frozenset({MARKETPLACE_ACTIONS}))
        with (
            patch("anteroom.services.extension_connection.extension_manager", connected),
            patch("anteroom.services.cloud_sessions.has_active_write_session", return_value=False),
            patch("anteroom.services.automation_actions.publish_revision", side_effect=recording_publish),
            patch("anteroom.services.native_marketplaces.reconcile_after_reconnect", new=AsyncMock()),
            patch("anteroom.services.marketplace_delist.reconcile_removals", new=AsyncMock()),
            patch("anteroom.services.sale_delist_followup.run", new=AsyncMock()),
            patch("anteroom.services.auto_relist.run_auto_relist", new=AsyncMock(return_value=[])),
            patch("anteroom.services.mac_workspace.account_shown", return_value=False),
            patch.object(extension_reconnect, "datetime", SimpleNamespace(now=lambda _tz=None: (due_time + timedelta(minutes=2)).replace(tzinfo=UTC))),
        ):
            asyncio.run(extension_reconnect.run_reconnect_catchup(capabilities=frozenset({MARKETPLACE_ACTIONS}), hosted=False))
            # Reconnecting a second time must NOT re-dispatch anything (at-most-once).
            asyncio.run(extension_reconnect.run_reconnect_catchup(capabilities=frozenset({MARKETPLACE_ACTIONS}), hosted=False))

        # Only the never-attempted channels (Depop, Mercari) on the Sunday-style draft ran, once each,
        # with the original revision and original selection. Already-attempted draft was NOT retried.
        self.assertEqual(dispatched, [(conv.id, ["depop", "mercari"], rev.id, original_selection)])

        self.db.expire_all()
        by_market = {
            r.marketplace: r for r in self.db.query(MarketplaceListing).filter_by(conversation_id=conv.id).all()
        }
        self.assertEqual(sorted(by_market), ["depop", "ebay", "mercari", "poshmark"])
        # Already-listed channels kept their original listing IDs completely untouched.
        self.assertEqual(by_market["ebay"].listing_id, "ebay-sunday-1")
        self.assertEqual(by_market["poshmark"].listing_id, "68c5e3f449d8d81111111111")
        # Originally excluded channel (Etsy) remained completely untouched.
        self.assertNotIn("etsy", by_market)
        self.assertEqual(self.db.query(Listing).filter_by(conversation_id=conv.id).one().scheduled_status, "published")
        self.assertEqual(self.db.query(Listing).filter_by(conversation_id=conv_attempted.id).one().scheduled_status, "failed")

    def test_real_publish_revision_and_verified_media_enforce_mixed_selection_and_digest(self):
        """Exercises real automation_actions.publish_revision + verified_scheduled_media on mixed outcome."""
        from anteroom.services import automation_actions

        now = _now()
        due_time = now + timedelta(minutes=10)
        conv, _, rev = self._create_draft("Synthetic Verified Media Parka")
        original_selection = ["ebay", "poshmark", "depop", "mercari"]
        draft_scheduling.schedule_draft(
            self.db, conv.id, publish_at=due_time, marketplaces=original_selection, confirm=True, now=now,
        )
        # eBay and Poshmark are already Listed; Depop and Mercari never started.
        self.db.add_all([
            MarketplaceListing(
                id=new_id(), conversation_id=conv.id, marketplace="ebay", state="published",
                revision_id=rev.id, listing_id="ebay-live-9", listing_url="https://www.ebay.com/itm/123456789019",
            ),
            MarketplaceListing(
                id=new_id(), conversation_id=conv.id, marketplace="poshmark", state="published",
                revision_id=rev.id, listing_id="68c5e3f449d8d89999999999",
                listing_url="https://poshmark.com/listing/Synthetic-Parka-68c5e3f449d8d89999999999",
            ),
        ])
        self.db.commit()

        native_calls: list[tuple[str, str, str]] = []
        refused_extra: list[str] = []

        async def fake_native_one(conv_id: str, market: str, rev_id: str, kind: str, **_kwargs) -> dict:
            native_calls.append((conv_id, market, rev_id))
            with self.Session() as db:
                # Real verified_scheduled_media must accept Depop & Mercari against full original digest,
                # and refuse already-listed (eBay, Poshmark) and originally excluded (Etsy) channels.
                media = draft_scheduling.verified_scheduled_media(db, conv_id, market)
                self.assertIsNotNone(media)
                for blocked_market in ("ebay", "poshmark", "etsy"):
                    try:
                        draft_scheduling.verified_scheduled_media(db, conv_id, blocked_market)
                    except draft_scheduling.SchedulePublishError:
                        refused_extra.append(blocked_market)
                db.add(MarketplaceListing(
                    id=new_id(), conversation_id=conv_id, marketplace=market, state="published",
                    revision_id=rev_id, listing_id=f"{market}-ok-9",
                    listing_url=f"https://example.test/{market}/{market}-ok-9",
                ))
                db.commit()
            return {"marketplace": market, "ok": True, "detail": {"state": "published"}}

        connected = SimpleNamespace(connected=True, capabilities=frozenset({MARKETPLACE_ACTIONS}))
        with (
            patch("anteroom.services.extension_connection.extension_manager", connected),
            patch("anteroom.services.cloud_sessions.has_active_write_session", return_value=False),
            patch.object(automation_actions, "_native_one", side_effect=fake_native_one),
        ):
            outcomes = asyncio.run(draft_scheduling.run_due_scheduled_publishes(now=due_time + timedelta(minutes=1)))

        self.assertEqual(len(outcomes), 1)
        self.assertTrue(outcomes[0]["ok"])
        self.assertEqual(native_calls, [(conv.id, "depop", rev.id), (conv.id, "mercari", rev.id)])
        self.assertEqual(sorted(set(refused_extra)), ["ebay", "etsy", "poshmark"])
        self.db.expire_all()
        self.assertEqual(self.db.query(Listing).filter_by(conversation_id=conv.id).one().scheduled_status, "published")

    def test_delisting_published_channel_on_deferred_schedule_never_republishes_it(self):
        """Review finding #1: seller delists eBay while Poshmark is deferred -> eBay must NEVER re-publish."""
        now = _now()
        due_time = now + timedelta(minutes=10)
        conv, _, rev = self._create_draft("Delisted Mixed Jacket")
        draft_scheduling.schedule_draft(
            self.db, conv.id, publish_at=due_time, marketplaces=["ebay", "poshmark"], confirm=True, now=now,
        )
        # Simulate eBay already published under this confirmation (Job exists), then seller delisted eBay.
        self.db.add(Job(
            id=new_id(), conversation_id=conv.id, approved_revision_id=rev.id,
            listing_snapshot={}, status="completed", current_step="native_ebay_list",
            created_at=due_time + timedelta(seconds=1),
        ))
        self.db.commit()

        dispatched: list[list[str]] = []

        async def fake_publish(_conv_id: str, markets: list[str], _rev_id: str | None) -> dict:
            dispatched.append(list(markets))
            return {"ok": True, "detail": [{"marketplace": m, "ok": True} for m in markets]}

        disconnected = SimpleNamespace(connected=False, capabilities=frozenset())
        connected = SimpleNamespace(connected=True, capabilities=frozenset({MARKETPLACE_ACTIONS}))

        # While Chrome is disconnected, eBay must NOT be re-published.
        with (
            patch("anteroom.services.extension_connection.extension_manager", disconnected),
            patch("anteroom.services.cloud_sessions.has_active_write_session", return_value=False),
            patch("anteroom.services.automation_actions.publish_revision", side_effect=fake_publish),
        ):
            self.assertEqual(
                asyncio.run(draft_scheduling.run_due_scheduled_publishes(now=due_time + timedelta(seconds=5))),
                [],
            )
        self.assertEqual(dispatched, [])

        # On reconnect, ONLY Poshmark publishes; eBay stays untouched.
        with (
            patch("anteroom.services.extension_connection.extension_manager", connected),
            patch("anteroom.services.cloud_sessions.has_active_write_session", return_value=False),
            patch("anteroom.services.automation_actions.publish_revision", side_effect=fake_publish),
        ):
            outcomes = asyncio.run(draft_scheduling.run_due_scheduled_publishes(now=due_time + timedelta(minutes=1)))
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(dispatched, [["poshmark"]])

    def test_many_skipped_failed_or_chrome_drafts_do_not_starve_ready_scheduled_draft(self):
        """Review finding #3: >20 older non-retriable failed drafts must not starve a newer due scheduled draft."""
        now = _now()
        for idx in range(25):
            conv_f, _, rev_f = self._create_draft(f"Old Failed {idx}")
            old_due = now + timedelta(minutes=1 + idx)
            draft_scheduling.schedule_draft(
                self.db, conv_f.id, publish_at=old_due, marketplaces=["poshmark"], confirm=True, now=now,
            )
            row = self.db.query(Listing).filter_by(conversation_id=conv_f.id).one()
            row.scheduled_status = "failed"
            row.scheduled_error = "Poshmark rejected this draft."
            self.db.commit()

        ready_conv, _, _ = self._create_draft("Ready After Backlog")
        later_due = now + timedelta(minutes=40)
        draft_scheduling.schedule_draft(
            self.db, ready_conv.id, publish_at=later_due, marketplaces=["ebay"], confirm=True, now=now,
        )

        published_ids: list[str] = []

        async def fake_publish(conv_id: str, markets: list[str], _rev_id: str | None) -> dict:
            published_ids.append(conv_id)
            return {"ok": True, "detail": [{"marketplace": m, "ok": True} for m in markets]}

        disconnected = SimpleNamespace(connected=False, capabilities=frozenset())
        with (
            patch("anteroom.services.extension_connection.extension_manager", disconnected),
            patch("anteroom.services.cloud_sessions.has_active_write_session", return_value=False),
            patch("anteroom.services.automation_actions.publish_revision", side_effect=fake_publish),
        ):
            outcomes = asyncio.run(draft_scheduling.run_due_scheduled_publishes(
                now=later_due + timedelta(seconds=5), include_chrome_failed=True,
            ))

        self.assertEqual(published_ids, [ready_conv.id])
        self.assertEqual(len(outcomes), 1)
        self.assertTrue(outcomes[0]["ok"])


class AutoRelistChromeDisconnectTest(_BaseDisconnectDBTest):
    def test_scheduled_auto_relist_skips_disconnected_chrome_without_burning_cap_or_backoff(self):
        now = _now()
        conv, _, _ = self._create_draft("Mercari Coat", price=50.0)
        self.db.add_all([
            MarketplaceListing(
                id=new_id(), conversation_id=conv.id, marketplace="mercari", state="published",
                listing_id="m1234567890", listing_url="https://www.mercari.com/us/item/m1234567890/",
                listed_price=50.0, listed_at=now - timedelta(days=45),
            ),
            MarketplaceRelistRule(id=new_id(), marketplace="mercari", enabled=True, daily_cap=1),
        ])
        self.db.commit()

        disconnected = SimpleNamespace(connected=False, capabilities=frozenset())
        with (
            patch("anteroom.services.extension_connection.extension_manager", disconnected),
            patch("anteroom.services.cloud_sessions.has_active_write_session", return_value=False),
        ):
            outcomes = asyncio.run(auto_relist.run_auto_relist(now=now, scheduled=True))

        self.assertEqual(outcomes, [])
        self.db.expire_all()
        self.assertEqual(self.db.query(MarketplaceRelistLog).count(), 0)
        rule = self.db.query(MarketplaceRelistRule).filter_by(marketplace="mercari").one()
        self.assertIsNotNone(rule.last_run_at)
        self.assertEqual(auto_relist.rule_view(self.db, rule, now)["relisted_today"], 0)

        # Immediately after Chrome reconnects (10 seconds later, inside the 5m tick window),
        # ignore_throttle=True runs the rule right away with full cap and zero backoff.
        connected = SimpleNamespace(connected=True, capabilities=frozenset({MARKETPLACE_ACTIONS}))
        delister = AsyncMock(return_value={"ok": True})
        lister = AsyncMock(return_value={
            "ok": True, "listing_id": "m9999999999",
            "listing_url": "https://www.mercari.com/us/item/m9999999999/",
        })
        with (
            patch("anteroom.services.extension_connection.extension_manager", connected),
            patch("anteroom.services.cloud_sessions.has_active_write_session", return_value=False),
        ):
            reconnected_outcomes = asyncio.run(auto_relist.run_auto_relist(
                now=now + timedelta(seconds=10), scheduled=True, ignore_throttle=True,
                delister=delister, lister=lister,
            ))

        self.assertEqual(len(reconnected_outcomes), 1)
        self.assertEqual(reconnected_outcomes[0]["status"], "completed")
        self.assertEqual(reconnected_outcomes[0]["new_listing_id"], "m9999999999")

    def test_scheduled_auto_relist_pre_dispatch_chrome_drop_restores_price_and_leaves_no_failed_backoff(self):
        now = _now()
        conv, _, original_rev = self._create_draft("Posh Sweater", price=40.0)
        self.db.add_all([
            MarketplaceListing(
                id=new_id(), conversation_id=conv.id, marketplace="poshmark", state="published",
                listing_id="5f8a1234567890abcdef1234",
                listing_url="https://poshmark.com/listing/Posh-Sweater-5f8a1234567890abcdef1234",
                listed_price=40.0, listed_at=now - timedelta(days=45),
            ),
            MarketplaceRelistRule(
                id=new_id(), marketplace="poshmark", enabled=True, daily_cap=1,
                price_adjust_mode="percent", price_adjust_value=10,
            ),
        ])
        self.db.commit()

        # Simulate Chrome connected during initial rule load, then disconnected right before _open_delist.
        call_count = {"n": 0}

        def toggling_refusal(_marketplace=None, **_kwargs):
            call_count["n"] += 1
            return None if call_count["n"] == 1 else "Connect Chrome first."

        with (
            patch("anteroom.services.extension_connection.marketplace_actions_refusal", side_effect=toggling_refusal),
            patch("anteroom.services.extension_connection.current_extension", return_value=SimpleNamespace(connected=False)),
            patch("anteroom.services.cloud_sessions.has_active_write_session", return_value=False),
            patch("anteroom.services.cloud_sessions.has_active_session", return_value=False),
        ):
            outcomes = asyncio.run(auto_relist.run_auto_relist(now=now, scheduled=True))

        self.assertEqual(outcomes, [])
        self.db.expire_all()
        self.assertEqual(self.db.query(MarketplaceRelistLog).count(), 0)
        listing = self.db.query(Listing).filter_by(conversation_id=conv.id).one()
        current_rev = self.db.get(ListingRevision, listing.current_revision_id)
        self.assertEqual(auto_relist.price_for(current_rev.listing_json, "poshmark"), 40.0)

    def test_scheduled_auto_relist_outdated_bridge_error_records_failure_not_pre_dispatch_chrome(self):
        """Review finding #4: non-disconnect chrome_unavailable (e.g. outdated Bridge) stays a recorded failure."""
        now = _now()
        conv, _, _ = self._create_draft("Mercari Hat", price=30.0)
        self.db.add_all([
            MarketplaceListing(
                id=new_id(), conversation_id=conv.id, marketplace="mercari", state="published",
                listing_id="m4444444444", listing_url="https://www.mercari.com/us/item/m4444444444/",
                listed_price=30.0, listed_at=now - timedelta(days=45),
            ),
            MarketplaceRelistRule(id=new_id(), marketplace="mercari", enabled=True, daily_cap=1),
        ])
        self.db.commit()

        connected = SimpleNamespace(connected=True, capabilities=frozenset({MARKETPLACE_ACTIONS}))
        outdated_err = marketplace_delist.DelistError(
            409,
            "Update Anteroom Bridge in Chrome before auto-relisting.",
            reason="chrome_unavailable",
        )
        with (
            patch("anteroom.services.extension_connection.extension_manager", connected),
            patch("anteroom.services.cloud_sessions.has_active_write_session", return_value=False),
            patch("anteroom.services.marketplace_delist.delist", new=AsyncMock(side_effect=outdated_err)),
        ):
            outcomes = asyncio.run(auto_relist.run_auto_relist(now=now, scheduled=True))

        self.assertEqual(len(outcomes), 1)
        self.assertEqual(outcomes[0]["status"], "failed")
        self.assertIn("Update Anteroom Bridge", outcomes[0]["reason"] or "")
        self.db.expire_all()
        self.assertEqual(self.db.query(MarketplaceRelistLog).count(), 1)
        self.assertEqual(self.db.query(MarketplaceRelistLog).one().status, "failed")


class PostSaleReconnectRetryTest(_BaseDisconnectDBTest):
    def test_sale_delist_followup_bypasses_chrome_unavailable_backoff_and_throttle_on_reconnect(self):
        now = _now()
        conv, _, _ = self._create_draft("Sold Tee", price=25.0)
        posh_id = "68c5e3f449d8d81111111111"
        merc_id = "m70565754838"
        depop_id = "shop-sold-tee-1"
        conv.notes = merge_notes(conv.notes, {
            "vendooStatus": "active",
            "vendooListingUrls": {
                "depop": f"https://www.depop.com/products/{depop_id}/",
                "poshmark": f"https://poshmark.com/listing/Sold-Tee-{posh_id}",
                "mercari": f"https://www.mercari.com/us/item/{merc_id}/",
            },
            "marketplaceDelists": {
                "poshmark": {
                    "listing_id": posh_id,
                    "url": f"https://poshmark.com/listing/Sold-Tee-{posh_id}",
                    "state": "failed",
                    "error": "Connect Chrome first.",
                    "error_code": "chrome_unavailable",
                    "at": datetime.now(UTC).isoformat(timespec="seconds"),
                    "attempts": 5,
                },
                "mercari": {
                    "listing_id": merc_id,
                    "url": f"https://www.mercari.com/us/item/{merc_id}/",
                    "state": "failed",
                    "error": "Mercari rejected the request.",
                    "error_code": "rejected",
                    "at": datetime.now(UTC).isoformat(timespec="seconds"),
                    "attempts": 5,
                },
            },
        })
        sale = MarketplaceSale(
            id=new_id(), marketplace="depop", order_id="o-1", line_id="o-1-line",
            listing_id=depop_id, quantity=1, conversation_id=conv.id,
            order_status="paid", source="marketplace", sold_at=now, received_at=now,
        )
        self.db.add(sale)
        self.db.commit()

        # Pre-arm the 60s throttle so a normal run() would skip; reconnect must bypass it.
        sale_delist_followup._next[""] = 10**12
        sale_delist_followup._running.clear()

        delisted_calls: list[tuple[str, list[str]]] = []

        async def fake_delist(conv_id, names, **kwargs):
            delisted_calls.append((conv_id, list(names)))
            return {name: {"state": "deleted"} for name in names}

        with (
            patch("anteroom.services.user_settings.autodelist_enabled", return_value=True),
            patch("anteroom.services.user_settings.auto_adjust_quantity_enabled", return_value=False),
            patch("anteroom.services.mac_workspace.account_shown", return_value=False),
            patch("anteroom.services.cloud_sessions.has_active_session", return_value=False),
            patch("anteroom.services.marketplace_delist.delist", side_effect=fake_delist),
        ):
            asyncio.run(sale_delist_followup.run(session_factory=self.Session, chrome_reconnected=True))

        # Only Poshmark (chrome_unavailable) bypassed the 1h backoff; Mercari (rejected) stayed backed off.
        self.assertEqual(delisted_calls, [(conv.id, ["poshmark"])])

    def test_reconcile_removals_runs_waiting_for_chrome_immediately_on_reconnect(self):
        now = _now()
        conv, _, _ = self._create_draft("Unconfirmed Delete Tee", price=25.0)
        posh_id = "68c5e3f449d8d82222222222"
        job = Job(
            id=new_id(), conversation_id=conv.id, approved_revision_id="",
            listing_snapshot={"delist": ["poshmark"]}, status="failed", current_step="native_delist",
        )
        self.db.add(job)
        conv.notes = merge_notes(conv.notes, {
            "marketplaceDelists": {
                "poshmark": {
                    "listing_id": posh_id,
                    "url": f"https://poshmark.com/listing/Unconfirmed-Delete-Tee-{posh_id}",
                    "state": "failed",
                    "error_code": "chrome_unavailable",
                    "verification": "waiting_for_chrome",
                    "check_job": job.id,
                    "at": datetime.now(UTC).isoformat(timespec="seconds"),
                    "attempts": 1,
                },
            },
        })
        self.db.add(MarketplaceListing(
            id=new_id(), conversation_id=conv.id, marketplace="poshmark", state="published",
            listing_id=posh_id, listing_url=f"https://poshmark.com/listing/Unconfirmed-Delete-Tee-{posh_id}",
            removal_check_at=now + timedelta(seconds=25),
        ))
        self.db.commit()

        check_mock = AsyncMock(return_value="deleted")
        connected = SimpleNamespace(connected=True, capabilities=frozenset({MARKETPLACE_ACTIONS}))
        with (
            patch("anteroom.services.extension_connection.extension_manager", connected),
            patch("anteroom.services.marketplace_delist._check_removal", check_mock),
        ):
            asyncio.run(marketplace_delist.reconcile_removals(force_chrome_waiting=True))

        check_mock.assert_awaited_once()
        self.db.expire_all()
        notes = parse_notes(self.db.get(Conversation, conv.id).notes)
        self.assertEqual(notes["marketplaceDelists"]["poshmark"]["state"], "deleted")

    def test_autodelist_for_sales_delists_server_side_even_when_chrome_disconnected(self):
        now = _now()
        conv, _, _ = self._create_draft("Mixed Market Tee", price=25.0)
        posh_id = "68c5e3f449d8d83333333333"
        ebay_id = "123456789012"
        depop_id = "shop-mixed-tee-1"
        conv.notes = merge_notes(conv.notes, {
            "vendooStatus": "active",
            "vendooListingUrls": {
                "depop": f"https://www.depop.com/products/{depop_id}/",
                "ebay": f"https://www.ebay.com/itm/{ebay_id}",
                "poshmark": f"https://poshmark.com/listing/Mixed-Market-Tee-{posh_id}",
            },
        })
        sale = MarketplaceSale(
            id=new_id(), marketplace="depop", order_id="o-mix", line_id="o-mix-line",
            listing_id=depop_id, quantity=1, conversation_id=conv.id,
            order_status="paid", source="marketplace", sold_at=now, received_at=now,
        )
        self.db.add(sale)
        self.db.commit()

        disconnected = SimpleNamespace(connected=False, capabilities=frozenset())
        ebay_delete = AsyncMock(return_value={"ok": True, "state": "deleted"})
        with (
            patch("anteroom.services.user_settings.autodelist_enabled", return_value=True),
            patch("anteroom.services.user_settings.auto_adjust_quantity_enabled", return_value=False),
            patch("anteroom.services.mac_workspace.account_shown", return_value=False),
            patch("anteroom.services.extension_connection.extension_manager", disconnected),
            patch("anteroom.services.cloud_sessions.has_active_session", return_value=False),
            patch("anteroom.services.marketplace_delist._delete_ebay", ebay_delete),
        ):
            asyncio.run(marketplace_accounts.autodelist_for_sales([sale.id], session_factory=self.Session))

        ebay_delete.assert_awaited_once()
        self.db.expire_all()
        states = {k: v["state"] for k, v in marketplace_delist.listings(self.db, conv.id).items()}
        self.assertEqual(states["ebay"], "deleted")
        self.assertEqual(states["poshmark"], "live")

    def test_failed_mercari_quantity_relist_retries_automatically_on_chrome_reconnect(self):
        conv, _, _ = self._create_draft("Multi-Qty Mug", price=20.0, quantity=3)
        now = _now() + timedelta(seconds=2)
        old_mercari = "m1111111111"
        self.db.add(MarketplaceListing(
            id=new_id(), conversation_id=conv.id, marketplace="mercari", state="published",
            listing_id=old_mercari, listing_url=f"https://www.mercari.com/us/item/{old_mercari}/",
            listed_price=20.0, listed_at=now - timedelta(days=2),
        ))
        sale = MarketplaceSale(
            id=new_id(), marketplace="mercari", order_id="m-ord-1", line_id="m-ord-1-line",
            listing_id=old_mercari, quantity=1, conversation_id=conv.id,
            order_status="paid", source="marketplace", sold_at=now, received_at=now,
        )
        self.db.add(sale)
        event = SaleSyncEvent(
            id=new_id(), sale_id=sale.id, conversation_id=conv.id, sku="SKU-EXT-1",
            sold_marketplace="mercari", target_marketplace="mercari", action="mercari_relist",
            target_listing_id=old_mercari, previous_quantity=3, new_quantity=1,
            status="failed", attempts=1, error="Connect Chrome first.",
            next_retry_at=now + timedelta(minutes=5), created_at=now, updated_at=now,
        )
        self.db.add(event)
        self.db.commit()

        disconnected = SimpleNamespace(connected=False, capabilities=frozenset())
        connected = SimpleNamespace(connected=True, capabilities=frozenset({MARKETPLACE_ACTIONS}))
        relister = AsyncMock(return_value={
            "ok": True, "listing_id": "m2222222222",
            "listing_url": "https://www.mercari.com/us/item/m2222222222/",
        })

        # While Chrome is disconnected, retry_due_sync_events skips without burning attempts.
        with (
            patch("anteroom.services.user_settings.autodelist_enabled", return_value=True),
            patch("anteroom.services.user_settings.auto_adjust_quantity_enabled", return_value=True),
            patch("anteroom.services.mac_workspace.account_shown", return_value=False),
            patch("anteroom.services.extension_connection.extension_manager", disconnected),
            patch("anteroom.services.sale_quantity_sync._default_mercari_relister", relister),
        ):
            self.assertEqual(asyncio.run(sale_quantity_sync.retry_due_sync_events(session_factory=self.Session)), [])
        relister.assert_not_awaited()
        self.db.expire_all()
        self.assertEqual(self.db.get(SaleSyncEvent, event.id).attempts, 1)

        # Once Chrome reconnects, it bypasses the 5m backoff and relists immediately.
        with (
            patch("anteroom.services.user_settings.autodelist_enabled", return_value=True),
            patch("anteroom.services.user_settings.auto_adjust_quantity_enabled", return_value=True),
            patch("anteroom.services.mac_workspace.account_shown", return_value=False),
            patch("anteroom.services.extension_connection.extension_manager", connected),
            patch("anteroom.services.sale_inventory.stock_after_sale", return_value={"status": "remaining", "remaining": 2}),
            patch("anteroom.services.sale_quantity_sync._default_mercari_relister", relister),
        ):
            retried = asyncio.run(sale_quantity_sync.retry_due_sync_events(
                session_factory=self.Session, chrome_reconnected=True,
            ))

        self.assertEqual(len(retried), 1)
        self.assertEqual(retried[0]["status"], "succeeded")
        self.assertEqual(retried[0]["newListingId"], "m2222222222")
        relister.assert_awaited_once()
        self.db.expire_all()
        self.assertEqual(self.db.get(SaleSyncEvent, event.id).status, "succeeded")

        # Review finding #2: automatic retry on an already-succeeded event must return already_settled
        # without overwriting status or dispatching again.
        relister.reset_mock()
        with (
            patch("anteroom.services.user_settings.autodelist_enabled", return_value=True),
            patch("anteroom.services.user_settings.auto_adjust_quantity_enabled", return_value=True),
            patch("anteroom.services.sale_inventory.stock_after_sale", return_value={"status": "remaining", "remaining": 2}),
            patch("anteroom.services.sale_quantity_sync._default_mercari_relister", relister),
        ):
            settled_again = asyncio.run(
                sale_quantity_sync.retry_sync_event(event.id, session_factory=self.Session, skip_if_settled=True),
            )
        self.assertEqual(settled_again["status"], "succeeded")
        relister.assert_not_awaited()


class UnifiedReconnectWakeupTest(unittest.IsolatedAsyncioTestCase):
    async def test_mac_reconnect_runs_reconcile_removals_and_opt_in_retries_in_order(self):
        from anteroom.services import extension_reconnect

        order: list[str] = []

        def make_step(label):
            async def _step(*_args, **_kwargs):
                order.append(label)
            return _step

        manager = ExtensionManager()
        manager.connection = SimpleNamespace()
        manager.paired = True
        manager.capabilities = frozenset({MARKETPLACE_ACTIONS, "marketplace.sales_history", "marketplace.promotions"})

        with (
            patch("anteroom.services.extension_connection.extension_manager", manager),
            patch("anteroom.services.native_marketplaces.reconcile_after_reconnect", new=AsyncMock(side_effect=make_step("reconcile"))),
            patch("anteroom.services.marketplace_delist.reconcile_removals", new=AsyncMock(side_effect=make_step("removals"))),
            patch("anteroom.services.sale_delist_followup.run", new=AsyncMock(side_effect=make_step("delist_followup"))),
            patch("anteroom.services.draft_scheduling.run_due_scheduled_publishes", new=AsyncMock(side_effect=make_step("scheduled_publishes"))),
            patch("anteroom.services.auto_relist.run_auto_relist", new=AsyncMock(side_effect=make_step("auto_relist"))),
            patch("anteroom.services.chrome_sales.check_due", new=AsyncMock(side_effect=make_step("chrome_sales"))),
            patch("anteroom.services.promotion_automations.tick", new=AsyncMock(side_effect=make_step("promotions"))),
            patch("anteroom.services.mac_workspace.account_shown", return_value=False),
            patch.object(extension_reconnect, "_has_due_scheduled_drafts", return_value=True),
            patch.object(extension_reconnect, "_has_due_auto_relist", return_value=True),
        ):
            self.assertTrue(_run_reconnect_work(None))
            await asyncio.sleep(0.05)

        self.assertEqual(order[0], "reconcile")
        self.assertEqual(order[1], "removals")
        self.assertIn("delist_followup", order)
        self.assertIn("scheduled_publishes", order)
        self.assertIn("auto_relist", order)
        self.assertIn("chrome_sales", order)
        self.assertIn("promotions", order)

    async def test_hosted_browser_relay_note_seen_detects_disconnect_to_connect_transition(self):
        clock = [100.0]
        with patch.object(hosted_browser_relay, "time", SimpleNamespace(monotonic=lambda: clock[0])):
            relay = hosted_browser_relay.BrowserRelay("seller-1")
            # Initial connect transitions from disconnected -> connected.
            self.assertTrue(relay.note_seen({MARKETPLACE_ACTIONS}))
            # Steady heartbeats while connected do not re-trigger reconnect.
            clock[0] += 10.0
            self.assertFalse(relay.note_seen({MARKETPLACE_ACTIONS}))
            # After SEEN_FOR_S elapses, the next poll is a reconnect transition.
            clock[0] += hosted_browser_relay.SEEN_FOR_S + 1.0
            self.assertTrue(relay.note_seen({MARKETPLACE_ACTIONS}))

    async def test_hosted_reconnect_scheduler_runs_in_seller_context_and_settles_flaps(self):
        from anteroom.services import extension_reconnect
        from anteroom.services.service_context import current

        seen_sellers: list[str] = []

        async def fake_catchup(*, capabilities=None, hosted=False):
            ctx = current()
            seen_sellers.append(ctx.seller_id if ctx else "")
            self.assertTrue(hosted)
            self.assertIn(MARKETPLACE_ACTIONS, capabilities or frozenset())

        relay = hosted_browser_relay.BrowserRelay("00000000-0000-0000-0000-000000000001")
        relay.note_seen({MARKETPLACE_ACTIONS})
        with (
            patch.object(extension_reconnect, "run_reconnect_catchup", new=AsyncMock(side_effect=fake_catchup)),
            patch("anteroom.services.extension_connection.RECONNECT_SETTLE_SEC", 0.02),
        ):
            first = extension_reconnect.schedule_hosted_reconnect(
                "00000000-0000-0000-0000-000000000001", frozenset({MARKETPLACE_ACTIONS}), relay=relay,
            )
            self.assertIsNotNone(first)
            await first
            # A second reconnect within the settle window waits until settled.
            second = extension_reconnect.schedule_hosted_reconnect(
                "00000000-0000-0000-0000-000000000001", frozenset({MARKETPLACE_ACTIONS}), relay=relay,
            )
            self.assertIsNotNone(second)
            self.assertEqual(len(seen_sellers), 1)
            await second
        self.assertEqual(seen_sellers, [
            "00000000-0000-0000-0000-000000000001",
            "00000000-0000-0000-0000-000000000001",
        ])

        # Review finding #5: settled check uses in-memory is_locally_active() (no DB lookup)
        # and supports non-MARKETPLACE_ACTIONS actionable tabs (e.g. SALES_HISTORY).
        sales_only_relay = hosted_browser_relay.BrowserRelay("00000000-0000-0000-0000-000000000002")
        sales_only_relay.note_seen({hosted_browser_relay.SALES_HISTORY})
        sales_only_relay.note_reconnect_handshake()  # force settle wait on next schedule
        sales_runs: list[frozenset[str]] = []

        async def record_sales(*, capabilities=None, hosted=False):
            sales_runs.append(capabilities or frozenset())

        with (
            patch.object(extension_reconnect, "run_reconnect_catchup", new=AsyncMock(side_effect=record_sales)),
            patch("anteroom.services.extension_connection.RECONNECT_SETTLE_SEC", 0.02),
            patch("anteroom.services.device_routes.remote_fresh", side_effect=AssertionError("must not query DB on loop")),
        ):
            task = extension_reconnect.schedule_hosted_reconnect(
                "00000000-0000-0000-0000-000000000002",
                frozenset({hosted_browser_relay.SALES_HISTORY}),
                relay=sales_only_relay,
            )
            self.assertIsNotNone(task)
            await task
        self.assertEqual(sales_runs, [frozenset({hosted_browser_relay.SALES_HISTORY})])

    async def test_pending_and_opted_out_quantity_sync_events_are_never_retried_on_reconnect(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        Session = sessionmaker(bind=engine)
        db = Session()
        self.addCleanup(engine.dispose)
        self.addCleanup(db.close)

        conv = Conversation(id=new_id(), title="Mug", status="active")
        db.add(conv)
        db.add(Photo(
            id=new_id(), conversation_id=conv.id, original_filename="photo1.jpg",
            stored_filename="photo1.jpg", mime_type="image/jpeg", size_bytes=1024, display_order=0,
        ))
        db.commit()
        listing_persistence.save_revision(db, conv.id, _valid_listing("Mug", 20.0, quantity=3), source="manual", commit=True)
        now = _now() + timedelta(seconds=2)
        sale = MarketplaceSale(
            id=new_id(), marketplace="mercari", order_id="m-pend", line_id="m-pend-line",
            listing_id="m1111111111", quantity=1, conversation_id=conv.id,
            order_status="paid", source="marketplace", sold_at=now, received_at=now,
        )
        db.add(sale)
        db.add(SaleSyncEvent(
            id=new_id(), sale_id=sale.id, conversation_id=conv.id, sku="SKU-EXT-1",
            sold_marketplace="mercari", target_marketplace="mercari", action="mercari_relist",
            target_listing_id="m1111111111", previous_quantity=3, new_quantity=1,
            status="pending", attempts=1, error="Sync dispatched; awaiting marketplace confirmation.",
            next_retry_at=None, created_at=now, updated_at=now,
        ))
        db.commit()

        relister = AsyncMock(return_value={"ok": True, "listing_id": "m2222222222"})
        connected = SimpleNamespace(connected=True, capabilities=frozenset({MARKETPLACE_ACTIONS}))
        with (
            patch("anteroom.database.SessionLocal", Session),
            patch("anteroom.services.user_settings.autodelist_enabled", return_value=True),
            patch("anteroom.services.user_settings.auto_adjust_quantity_enabled", return_value=True),
            patch("anteroom.services.mac_workspace.account_shown", return_value=False),
            patch("anteroom.services.extension_connection.extension_manager", connected),
            patch("anteroom.services.sale_quantity_sync._default_mercari_relister", relister),
        ):
            self.assertEqual(await sale_quantity_sync.retry_due_sync_events(session_factory=Session, chrome_reconnected=True), [])
        relister.assert_not_awaited()
