from __future__ import annotations

import time
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient

from anteroom.database import SessionLocal
from anteroom.main import app
from anteroom.models.automation import MarketplaceRelistLog, MarketplaceRelistRule
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.repositories.queries import ConversationRepo, ListingRepo
from anteroom.services import listing_persistence
from anteroom.services.auto_relist import effective_price_floor
from anteroom.services.price_drop import (
    PRICE_DROP_SOURCE,
    PRICE_RESTART_SOURCE,
    build_preview,
    price_drop_history,
)
from anteroom.services.price_floor import PriceFloorReader
from anteroom.services.sell_through import SoldOutcome


class EffectivePriceFloorTest(unittest.TestCase):
    def test_whole_dollar_and_decimal_marketplaces(self):
        posh = MarketplaceRelistRule(
            marketplace="poshmark",
            enabled=True,
            price_adjust_mode="percent",
            price_adjust_value=10.0,
            price_floor=25.5,
        )
        ebay = MarketplaceRelistRule(
            marketplace="ebay",
            enabled=True,
            price_adjust_mode="percent",
            price_adjust_value=10.0,
            price_floor=25.5,
        )
        no_floor = MarketplaceRelistRule(
            marketplace="depop",
            enabled=True,
            price_adjust_mode="percent",
            price_adjust_value=10.0,
            price_floor=None,
        )
        no_drop = MarketplaceRelistRule(
            marketplace="mercari",
            enabled=True,
            price_adjust_mode=None,
            price_adjust_value=None,
            price_floor=20.0,
        )
        self.assertEqual(effective_price_floor(posh), 26.0)
        self.assertEqual(effective_price_floor(ebay), 25.5)
        self.assertIsNone(effective_price_floor(no_floor))
        self.assertIsNone(effective_price_floor(no_drop))


class PriceFloorWorkflowTest(unittest.TestCase):
    def setUp(self):
        outcomes = patch("anteroom.services.sell_through.collect_outcomes", return_value=[])
        outcomes.start()
        self.addCleanup(outcomes.stop)
        self.db = SessionLocal()
        self.client = TestClient(app)
        self._created_convs: list[str] = []
        self._previous_rules: dict[str, dict | None] = {}

    def tearDown(self):
        for conv_id in self._created_convs:
            self.db.query(MarketplaceRelistLog).filter_by(conversation_id=conv_id).delete()
            self.db.query(MarketplaceListing).filter_by(conversation_id=conv_id).delete()
        for market, snap in self._previous_rules.items():
            row = self.db.query(MarketplaceRelistRule).filter_by(marketplace=market).first()
            if snap is None:
                if row is not None:
                    self.db.delete(row)
            elif row is not None:
                for key, value in snap.items():
                    setattr(row, key, value)
        self.db.commit()
        self.db.close()

    def _set_rule(
        self,
        marketplace: str,
        *,
        enabled: bool = True,
        mode: str | None = "percent",
        value: float | None = 10.0,
        floor: float | None = 30.0,
    ) -> MarketplaceRelistRule:
        row = self.db.query(MarketplaceRelistRule).filter_by(marketplace=marketplace).first()
        if marketplace not in self._previous_rules:
            self._previous_rules[marketplace] = (
                None
                if row is None
                else {
                    "enabled": row.enabled,
                    "price_adjust_mode": row.price_adjust_mode,
                    "price_adjust_value": row.price_adjust_value,
                    "price_floor": row.price_floor,
                }
            )
        if row is None:
            row = MarketplaceRelistRule(marketplace=marketplace)
            self.db.add(row)
        row.enabled = enabled
        row.price_adjust_mode = mode
        row.price_adjust_value = value
        row.price_floor = floor
        self.db.commit()
        return row

    def _create_item(self, title: str, price: float, *, marketplace: str = "poshmark", live_price: float | None = None):
        conv = ConversationRepo(self.db).create(title=title)
        self._created_convs.append(conv.id)
        rev = listing_persistence.save_revision(
            self.db,
            conv.id,
            {
                "title": title,
                "description": "Nice vintage jacket.",
                "price": price,
                "brand": "Patagonia",
                "category_path": "Clothing > Jackets",
                "condition": "Pre-Owned - Good",
                "quantity": 1,
            },
            source="generation",
        )
        ml = MarketplaceListing(
            conversation_id=conv.id,
            marketplace=marketplace,
            state="published",
            listing_id=f"{marketplace}-{conv.id[:8]}",
            listing_url=f"https://example.com/{marketplace}/{conv.id[:8]}",
            listed_price=price if live_price is None else live_price,
            listed_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(days=5),
            revision_id=rev.id,
        )
        self.db.add(ml)
        self.db.commit()
        return conv, rev, ml

    def _add_relist_log(
        self,
        conv_id: str,
        *,
        marketplace: str = "poshmark",
        old_price: float,
        new_price: float,
        hours_ago: int = 1,
        status: str = "completed",
    ) -> None:
        self.db.add(
            MarketplaceRelistLog(
                conversation_id=conv_id,
                marketplace=marketplace,
                old_listing_id="old-1",
                new_listing_id="new-1",
                old_price=old_price,
                new_price=new_price,
                status=status,
                created_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=hours_ago),
            )
        )
        self.db.commit()

    def test_flags_floor_hit_and_clears_after_relist_delist_or_floor_change(self):
        self._set_rule("poshmark", floor=30.0)
        floored, _rev, ml = self._create_item("Floored Jacket", 30)
        untouched, _rev2, _ml2 = self._create_item("Untouched Cheap Tee", 20)
        self._add_relist_log(floored.id, old_price=80, new_price=50, hours_ago=48)
        self._add_relist_log(floored.id, old_price=50, new_price=30, hours_ago=2)

        # Single-conversation and inventory list endpoints both surface the floor hit.
        rows = {row["id"]: row for row in self.client.get("/api/conversations").json()}
        self.assertEqual(len(rows[floored.id]["price_floor_hits"]), 1)
        hit = rows[floored.id]["price_floor_hits"][0]
        self.assertEqual(hit["marketplace"], "poshmark")
        self.assertEqual(hit["floor"], 30.0)
        self.assertEqual(hit["price"], 30.0)
        self.assertEqual(hit["original_price"], 80.0)
        # Never auto-relisted cheap items must not be falsely flagged.
        self.assertEqual(rows[untouched.id]["price_floor_hits"], [])

        detail = self.client.get(f"/api/conversations/{floored.id}").json()
        self.assertEqual(len(detail["price_floor_hits"]), 1)

        # Lowering the rule's floor below the live price clears the flag.
        self._set_rule("poshmark", floor=20.0)
        self.assertEqual(self.client.get(f"/api/conversations/{floored.id}").json()["price_floor_hits"], [])

        # Restoring floor re-flags, then relisting at $65 clears it automatically.
        self._set_rule("poshmark", floor=30.0)
        self.assertEqual(len(self.client.get(f"/api/conversations/{floored.id}").json()["price_floor_hits"]), 1)
        ml.listed_price = 65.0
        self.db.commit()
        self.assertEqual(self.client.get(f"/api/conversations/{floored.id}").json()["price_floor_hits"], [])

        # Delisting clears it too.
        ml.listed_price = 30.0
        ml.state = "deleted"
        self.db.commit()
        self.assertEqual(self.client.get(f"/api/conversations/{floored.id}").json()["price_floor_hits"], [])

    def test_scoped_reader_ignores_old_history_for_other_listings(self):
        self._set_rule("poshmark", floor=30.0)
        floored, _rev, _ml = self._create_item("Floored Jacket", 30)
        old_item, _rev2, _ml2 = self._create_item("Old Tee", 20)
        self._add_relist_log(floored.id, old_price=50, new_price=30, hours_ago=2)
        now = datetime.now(UTC).replace(tzinfo=None)
        self.db.bulk_save_objects([
            MarketplaceRelistLog(
                conversation_id=old_item.id,
                marketplace="poshmark",
                old_price=50.0,
                new_price=30.0,
                status="completed",
                created_at=now - timedelta(minutes=index),
            )
            for index in range(10_000)
        ])
        self.db.commit()

        started = time.perf_counter()
        reader = PriceFloorReader(self.db, conv_ids={floored.id})
        elapsed = time.perf_counter() - started
        assert set(reader.logs) == {(floored.id, "poshmark")}
        assert elapsed < 0.5
        hits = reader.hits(floored.id, {"poshmark": {"state": "published", "price": 30.0}})
        assert len(hits) == 1
        assert reader.hits(old_item.id, {"poshmark": {"state": "published", "price": 30.0}}) == []
        assert PriceFloorReader(self.db, conv_ids=set()).logs == {}

    def test_second_cycle_uses_new_cycle_starting_price(self):
        self._set_rule("poshmark", floor=30.0)
        conv, _rev, _ml = self._create_item("Second Cycle Coat", 30)
        self._add_relist_log(conv.id, old_price=80, new_price=30, hours_ago=96)
        # Seller restarted at $60, then Auto-Relist stepped down to $30 again.
        self._add_relist_log(conv.id, old_price=60, new_price=45, hours_ago=48)
        self._add_relist_log(conv.id, old_price=45, new_price=30, hours_ago=2)

        hits = PriceFloorReader(self.db, conv.id).hits(
            conv.id, {"poshmark": {"state": "published", "price": 30.0}},
        )
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["original_price"], 60.0)

    def test_regenerate_preview_restarts_from_original_price_and_allows_saving_higher_price(self):
        self._set_rule("poshmark", floor=30.0)
        conv, rev, _ml = self._create_item("Floor Restart Jacket", 30)
        self._add_relist_log(conv.id, old_price=80, new_price=50, hours_ago=48)
        self._add_relist_log(conv.id, old_price=50, new_price=30, hours_ago=2)

        with patch("anteroom.services.price_drop.comps_search_available", return_value=False):
            preview_res = self.client.post(f"/api/conversations/{conv.id}/price-drop/preview")
        self.assertEqual(preview_res.status_code, 200, preview_res.text)
        body = preview_res.json()
        self.assertEqual(body["current_price"], 30)
        self.assertEqual(body["first_price"], 80)
        self.assertEqual(body["suggested_price"], 72)
        self.assertEqual(body["price_floor_restart"], {
            "floor": 30.0,
            "base_price": 80.0,
            "marketplaces": ["poshmark"],
        })
        self.assertIn("At $30 price floor", body["suggested_reason"])
        self.assertIn("$80", body["suggested_reason"])

        # Default markdown call without allow_increase still rejects raising the price.
        rejected = self.client.post(
            f"/api/conversations/{conv.id}/price-drop",
            json={"price": 72, "percent": 10, "mode": "percent", "expected_revision_id": body["revision_id"]},
        )
        self.assertEqual(rejected.status_code, 400)

        # Confirming the restart price with allow_increase=True saves a price_restart revision.
        applied = self.client.post(
            f"/api/conversations/{conv.id}/price-drop",
            json={
                "price": 72,
                "percent": 10,
                "mode": "percent",
                "expected_revision_id": body["revision_id"],
                "allow_increase": True,
            },
        )
        self.assertEqual(applied.status_code, 200, applied.text)
        self.assertEqual(applied.json()["price"], 72)
        self.assertEqual(applied.json()["previous_price"], 30)

        revs = ListingRepo(self.db).get_revisions(conv.id)
        self.assertEqual(revs[0].source, PRICE_RESTART_SOURCE)
        self.assertEqual(revs[0].listing_json["price"], 72)
        # Restart revisions never count as prior price drops.
        self.assertEqual(price_drop_history(revs), [])

        # Regenerate's keep_inputs reset carries the $72 restart price into Item Details,
        # while the live Poshmark listing (still $30) keeps the floor flag until relisted.
        reset_res = self.client.post(f"/api/conversations/{conv.id}/reset", json={"keep_inputs": True})
        self.assertEqual(reset_res.status_code, 200, reset_res.text)
        self.assertIn('"askingPrice": "72.00"', reset_res.json()["notes"] or "")
        self.assertEqual(len(reset_res.json()["price_floor_hits"]), 1)

    def test_allow_increase_accepts_decimal_to_whole_dollar_change(self):
        """$30.50 -> $30 must not be rejected as unchanged by banker's rounding."""
        conv, rev, _ml = self._create_item("Decimal Floor Item", 30.50, marketplace="ebay", live_price=30.50)
        res = self.client.post(
            f"/api/conversations/{conv.id}/price-drop",
            json={
                "price": 30,
                "percent": 1.6,
                "mode": "custom",
                "expected_revision_id": rev.id,
                "allow_increase": True,
            },
        )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["price"], 30)

    def test_build_preview_floor_restart_respects_floor_for_sell_through_and_comps(self):
        listing = {
            "title": "Patagonia Jacket",
            "price": 30,
            "brand": "Patagonia",
            "category_path": "Clothing > Jackets",
        }
        revisions = [
            type("Rev", (), {
                "id": "r1",
                "source": PRICE_DROP_SOURCE,
                "parent_revision_id": None,
                "created_at": datetime.now(UTC) - timedelta(days=30),
                "listing_json": listing,
            })(),
        ]
        # Comps below the $30 floor clamp at $30 while naming the floor.
        comps_below = (
            "Sold comps:\n"
            "Query: Patagonia jacket sold comps\n"
            "Source: Brave Search\n"
            "\n"
            "- $18 · eBay · Patagonia Jacket\n"
            "- $18 · Poshmark · Patagonia Jacket\n"
            "- $18 · Mercari · Patagonia Jacket\n"
        )
        with patch("anteroom.services.price_drop.comps_search_available", return_value=True):
            preview = build_preview(
                listing,
                revisions,
                comps_text=comps_below,
                price_floor_restart={"floor": 30.0, "base_price": 80.0, "marketplaces": ["poshmark"]},
            )
        self.assertEqual(preview["suggested_price"], 30)
        self.assertEqual(preview["suggested_mode"], "comps")
        self.assertIn("below your $30 price floor", preview["suggested_reason"])
        self.assertTrue(all(opt["price"] >= 30 for opt in preview["drop_options"]))

        # Sell-through grounded off the $80 base price also stays >= floor.
        outcomes = [
            SoldOutcome(category="jackets", brand="patagonia", first_price=80.0, sold_price=56.0, days_listed=20)
            for _ in range(6)
        ]
        with patch("anteroom.services.price_drop.comps_search_available", return_value=False):
            st_preview = build_preview(
                listing,
                revisions,
                sold_outcomes=outcomes,
                age_days=20,
                price_floor_restart={"floor": 30.0, "base_price": 80.0, "marketplaces": ["poshmark"]},
            )
        self.assertEqual(st_preview["suggested_mode"], "sell_through")
        self.assertEqual(st_preview["suggested_price"], 56)
        self.assertIn("At $30 price floor — restarting from $80", st_preview["suggested_reason"])
