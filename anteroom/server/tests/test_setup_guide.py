from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from anteroom.main import app
from anteroom.services import user_settings


class SetupGuideSettingsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._data = os.environ.get("ANTEROOM_DATA_DIR")
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["ANTEROOM_DATA_DIR"] = self.tmp.name

    def tearDown(self) -> None:
        self.tmp.cleanup()
        if self._data is None:
            os.environ.pop("ANTEROOM_DATA_DIR", None)
        else:
            os.environ["ANTEROOM_DATA_DIR"] = self._data

    def test_defaults_to_not_dismissed(self):
        self.assertFalse(user_settings.setup_guide_dismissed())

    def test_dismiss_persists_to_settings_json(self):
        self.assertEqual(user_settings.dismiss_setup_guide(), {"ok": True, "dismissed": True})
        self.assertTrue(user_settings.setup_guide_dismissed())
        stored = json.loads(Path(self.tmp.name, "settings.json").read_text())
        self.assertTrue(stored["setup_guide_dismissed"])

    def test_listing_provider_preference_defaults_and_persists(self):
        self.assertEqual(user_settings.get_listing_provider_order(), ("chatgpt", "mimo"))
        self.assertEqual(
            user_settings.set_listing_provider_order("mimo", "chatgpt"),
            {"primary": "mimo", "fallback": "chatgpt"},
        )
        self.assertEqual(user_settings.get_listing_provider_order(), ("mimo", "chatgpt"))
        stored = json.loads(Path(self.tmp.name, "settings.json").read_text())
        self.assertEqual(stored["listing_provider"], {"primary": "mimo", "fallback": "chatgpt"})
        self.assertEqual(
            user_settings.set_listing_provider_order("chatgpt", "none"),
            {"primary": "chatgpt", "fallback": "none"},
        )
        with self.assertRaises(ValueError):
            user_settings.set_listing_provider_order("bogus-ai")
        with self.assertRaises(ValueError):
            user_settings.set_listing_provider_order("chatgpt", "chatgpt")

    def test_legacy_string_preference_maps_to_primary_and_other_fallback(self):
        Path(self.tmp.name, "settings.json").write_text(json.dumps({"listing_provider": "mimo"}))
        self.assertEqual(user_settings.get_listing_provider_order(), ("mimo", "chatgpt"))

    def test_ui_prefs_default_and_persist(self):
        self.assertEqual(
            user_settings.get_ui_prefs(),
            {
                "recent_vendoo_labels": [],
                "settled_shelf_expanded": True,
                "hidden_vendoo_labels": [],
                "theme": "system",
                "listing_names": "title",
                "listing_mode": "direct",
                "jev_field_review": False,
                "model_favorites": [],
                "stale_listing_days": 60,
                "label_colors": {},
            },
        )
        self.assertEqual(
            user_settings.set_ui_prefs(settled_shelf_expanded=False, theme="light"),
            {
                "recent_vendoo_labels": [],
                "settled_shelf_expanded": False,
                "hidden_vendoo_labels": [],
                "theme": "light",
                "listing_names": "title",
                "listing_mode": "direct",
                "jev_field_review": False,
                "model_favorites": [],
                "stale_listing_days": 60,
                "label_colors": {},
            },
        )
        self.assertEqual(
            user_settings.remember_vendoo_labels("Vintage, Nike, vintage"),
            ["Vintage", "Nike"],
        )
        stored = json.loads(Path(self.tmp.name, "settings.json").read_text())
        self.assertEqual(stored["ui"]["settled_shelf_expanded"], False)
        self.assertEqual(stored["ui"]["recent_vendoo_labels"], ["Vintage", "Nike"])
        self.assertEqual(stored["ui"]["theme"], "light")
        with self.assertRaises(ValueError):
            user_settings.set_ui_prefs(theme="solarized")

    def test_package_dimensions_default_and_persist(self):
        self.assertEqual(
            user_settings.get_package_dimensions(),
            {"length": 13, "width": 10, "height": 3},
        )
        self.assertEqual(
            user_settings.set_package_dimensions(length=14, width=11, height=4),
            {"length": 14, "width": 11, "height": 4},
        )
        self.assertEqual(user_settings.package_dimensions_string(), "14x11x4")
        stored = json.loads(Path(self.tmp.name, "settings.json").read_text())
        self.assertEqual(
            stored["package_dimensions_in"],
            {"length": 14, "width": 11, "height": 4},
        )
        with self.assertRaises(ValueError):
            user_settings.set_package_dimensions(length=0, width=10, height=3)

    def test_one_ships_from_zip_serves_every_marketplace(self):
        self.assertEqual(user_settings.get_ships_from_zip(), "")
        self.assertEqual(user_settings.get_ebay_inventory_location(), "")
        self.assertEqual(user_settings.set_ships_from_zip("70125"), "70125")
        self.assertEqual(user_settings.get_ebay_inventory_location(), "70125")
        stored = json.loads(Path(self.tmp.name, "settings.json").read_text())
        self.assertEqual(stored["ships_from_zip"], "70125")
        self.assertEqual(stored["ebay_inventory_location"], "70125")
        self.assertEqual(user_settings.set_ships_from_zip(""), "")
        self.assertEqual(user_settings.get_ebay_inventory_location(), "")
        self.assertFalse(hasattr(user_settings, "set_ebay_inventory_location"))

    def test_a_zip_saved_only_for_ebay_becomes_the_ships_from_zip(self):
        Path(self.tmp.name, "settings.json").write_text(json.dumps({"ebay_inventory_location": "70125-1234"}))
        self.assertEqual(user_settings.get_ships_from_zip(), "70125")
        self.assertEqual(user_settings.get_ebay_inventory_location(), "70125")

    def test_ebay_keeps_a_saved_place_name_until_a_zip_is_saved(self):
        Path(self.tmp.name, "settings.json").write_text(json.dumps({"ebay_inventory_location": "New Orleans, LA"}))
        self.assertEqual(user_settings.get_ships_from_zip(), "")
        self.assertEqual(user_settings.get_ebay_inventory_location(), "New Orleans, LA")
        user_settings.set_ships_from_zip("70125")
        self.assertEqual(user_settings.get_ebay_inventory_location(), "70125")

    def test_forgotten_label_stays_hidden_until_restored(self):
        user_settings.remember_vendoo_labels("Vintage, Nike")
        prefs = user_settings.forget_vendoo_label("vintage")
        self.assertEqual(prefs["recent_vendoo_labels"], ["Nike"])
        self.assertEqual(prefs["hidden_vendoo_labels"], ["vintage"])
        # Re-saving a listing that still has the label doesn't bring it back.
        self.assertEqual(user_settings.remember_vendoo_labels("Vintage, Nike"), ["Nike"])
        # Typing it into a listing again does.
        self.assertEqual(
            user_settings.remember_vendoo_labels("Vintage, Nike", ["Vintage"]),
            ["Vintage", "Nike"],
        )
        self.assertEqual(user_settings.get_ui_prefs()["hidden_vendoo_labels"], [])
        with self.assertRaises(ValueError):
            user_settings.forget_vendoo_label("  ")


class SetupGuideRouteTest(unittest.TestCase):
    def setUp(self) -> None:
        self._data = os.environ.get("ANTEROOM_DATA_DIR")
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["ANTEROOM_DATA_DIR"] = self.tmp.name
        self.client = TestClient(app)

    def tearDown(self) -> None:
        self.tmp.cleanup()
        if self._data is None:
            os.environ.pop("ANTEROOM_DATA_DIR", None)
        else:
            os.environ["ANTEROOM_DATA_DIR"] = self._data

    def test_dismiss_endpoint_persists(self):
        saved = self.client.post("/api/settings/setup-guide/dismiss")
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json(), {"ok": True, "dismissed": True})
        self.assertTrue(user_settings.setup_guide_dismissed())
        again = self.client.post("/api/settings/setup-guide/dismiss")
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.json(), {"ok": True, "dismissed": True})

    def test_preferred_provider_endpoint_persists(self):
        saved = self.client.put(
            "/api/settings/provider/preferred",
            json={"primary": "mimo", "fallback": "none"},
        )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json(), {"ok": True, "primary": "mimo", "fallback": "none"})
        self.assertEqual(user_settings.get_listing_provider_order(), ("mimo", "none"))
        bad = self.client.put("/api/settings/provider/preferred", json={"primary": "bogus-ai"})
        self.assertEqual(bad.status_code, 422)

    def test_data_folder_and_ui_endpoints(self):
        folder = self.client.get("/api/settings/data-folder")
        self.assertEqual(folder.status_code, 200)
        body = folder.json()
        self.assertEqual(Path(body["path"]).resolve(), Path(self.tmp.name).resolve())
        self.assertIn("anteroom.db", body["contains"])
        self.assertIn("Keychain", body["secrets"])

        ui = self.client.get("/api/settings/ui")
        self.assertEqual(ui.status_code, 200)
        self.assertEqual(ui.json()["settled_shelf_expanded"], True)
        self.assertEqual(ui.json()["theme"], "system")

        saved = self.client.put(
            "/api/settings/ui",
            json={"settled_shelf_expanded": False, "remember_labels": "Thrifted", "theme": "system"},
        )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["settled_shelf_expanded"], False)
        self.assertEqual(saved.json()["recent_vendoo_labels"], ["Thrifted"])
        self.assertEqual(saved.json()["theme"], "system")

        forgot = self.client.put("/api/settings/ui", json={"forget_label": "Thrifted"})
        self.assertEqual(forgot.status_code, 200)
        self.assertEqual(forgot.json()["recent_vendoo_labels"], [])
        self.assertEqual(forgot.json()["theme"], "system")
        bad_theme = self.client.put("/api/settings/ui", json={"theme": "solarized"})
        self.assertEqual(bad_theme.status_code, 400)
        by_sku = self.client.put("/api/settings/ui", json={"listing_names": "sku"})
        self.assertEqual(by_sku.json()["listing_names"], "sku")
        self.assertEqual(self.client.get("/api/settings/ui").json()["listing_names"], "sku")
        bad_names = self.client.put("/api/settings/ui", json={"listing_names": "price"})
        self.assertEqual(bad_names.status_code, 400)
        self.assertNotIn("vendoo_enabled", self.client.get("/api/settings/ui").json())
        self.assertEqual(forgot.json()["hidden_vendoo_labels"], ["Thrifted"])

        status = self.client.get("/api/status")
        self.assertEqual(status.status_code, 200)
        self.assertEqual(
            Path(status.json()["data_dir"]).resolve(),
            Path(self.tmp.name).resolve(),
        )

    def test_package_dimensions_endpoints(self):
        default = self.client.get("/api/settings/package-dimensions")
        self.assertEqual(default.status_code, 200)
        self.assertEqual(default.json(), {"length": 13, "width": 10, "height": 3})

        saved = self.client.put(
            "/api/settings/package-dimensions",
            json={"length": 15, "width": 12, "height": 5},
        )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json(), {"ok": True, "length": 15, "width": 12, "height": 5})
        rejected = self.client.put(
            "/api/settings/package-dimensions",
            json={"length": 0, "width": 12, "height": 5},
        )
        self.assertEqual(rejected.status_code, 400)

    def test_ebay_inventory_location_reads_the_ships_from_zip(self):
        default = self.client.get("/api/settings/ebay-inventory-location")
        self.assertEqual(default.status_code, 200)
        self.assertEqual(default.json(), {"location": ""})
        saved = self.client.put("/api/settings/ships-from-zip", json={"zip": "10001"})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(self.client.get("/api/settings/ebay-inventory-location").json(), {"location": "10001"})
        self.assertEqual(self.client.put("/api/settings/ebay-inventory-location", json={"location": "10002"}).status_code, 405)

    def test_listing_formulas_endpoint_defaults_and_persists(self):
        from anteroom.services.skill_formulas import (
            DEFAULT_DESCRIPTION_FORMULA,
            DEFAULT_TITLE_FORMULA,
            description_formula_markers,
            listing_formula_rules,
        )

        got = self.client.get("/api/settings/formulas")
        self.assertEqual(got.status_code, 200)
        body = got.json()
        self.assertEqual(body["ok"], True)
        self.assertEqual(body["title"], "")
        self.assertEqual(body["description"], "")
        self.assertIs(body["title_enabled"], False)
        self.assertIs(body["description_enabled"], False)
        self.assertEqual(body["default_title"], DEFAULT_TITLE_FORMULA)
        self.assertEqual(body["default_description"], DEFAULT_DESCRIPTION_FORMULA)
        self.assertEqual(description_formula_markers(), ("measurements:",))

        saved = self.client.put(
            "/api/settings/formulas",
            json={
                "title": "{BRAND} {ITEM}",
                "description": "Short pitch.\n\nNotes: {detail}\n\nMeasurements: {meas}",
            },
        )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["title"], "{BRAND} {ITEM}")
        self.assertIs(saved.json()["title_enabled"], True)
        self.assertIs(saved.json()["description_enabled"], True)
        self.assertIn("Notes:", saved.json()["description"])
        self.assertEqual(user_settings.get_listing_formulas()["title"], "{BRAND} {ITEM}")
        self.assertEqual(description_formula_markers(), ("measurements:", "notes:"))
        self.assertIn("{BRAND} {ITEM}", listing_formula_rules())
        self.assertIn("Notes: {detail}", listing_formula_rules())

        cleared = self.client.put("/api/settings/formulas", json={"title": "", "description": ""})
        self.assertEqual(cleared.status_code, 200)
        self.assertEqual(cleared.json()["title"], "")
        self.assertEqual(cleared.json()["description"], "")
        self.assertIs(cleared.json()["title_enabled"], False)
        self.assertIs(cleared.json()["description_enabled"], False)
        self.assertEqual(user_settings.get_listing_formulas(), {})
        self.assertEqual(description_formula_markers(), ("measurements:",))


if __name__ == "__main__":
    unittest.main()
