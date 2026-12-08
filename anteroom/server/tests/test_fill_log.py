from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from anteroom.services import listing_persistence
from anteroom.database import Base
from anteroom.models.conversation import Conversation
from anteroom.models.fill_log import FillLogEntry  # noqa: F401
from anteroom.models.job import Job
from anteroom.models.listing import Listing, ListingRevision  # noqa: F401
from anteroom.models.registry import FieldRegistry  # noqa: F401
from anteroom.services.fill_log import (
    FillLogService,
    extract_missing_fields,
    field_intentionally_empty,
    listing_value_for_field,
    preview_value,
    sanitize_entries,
    summarize,
    summarize_missing_fields,
    write_values_into_listing,
)


class FillLogHelpersTest(unittest.TestCase):
    def test_preview_truncates_and_collapses_whitespace(self):
        self.assertEqual(preview_value("  Nike   tee  "), "Nike tee")
        long = "x" * 90
        self.assertEqual(preview_value(long), ("x" * 77) + "...")

    def test_sanitize_drops_unknown_statuses_and_caps_preview(self):
        entries = sanitize_entries({
            "marketplace": "general",
            "entries": [
                {"field": "Title", "status": "filled", "value_preview": "Nike tee"},
                {"field": "Size", "status": "not_found", "reason": "Element not found"},
                {"field": "Occasion", "status": "new", "selector": "#occasion"},
                {"field": "Hack", "status": "drop_table"},
                {"field": "", "status": "filled"},
            ],
        })
        self.assertEqual([e["field"] for e in entries], ["Title", "Size", "Occasion"])
        counts = summarize(entries)
        self.assertEqual(counts["filled"], 1)
        self.assertEqual(counts["not_found"], 1)
        self.assertEqual(counts["new"], 1)
        self.assertEqual(counts["failed"], 0)

    def test_extract_missing_fields_from_fenced_json(self):
        fields = extract_missing_fields(
            'Here you go:\n```json\n{"missing_fields":[{"marketplace":"general","field":"SKU","value":"ABC-1"}]}\n```'
        )
        self.assertEqual(fields, [{"marketplace": "general", "field": "SKU", "value": "ABC-1"}])

    def test_extract_missing_fields_keeps_an_explicit_blank(self):
        """A blank is chat clearing a rejected value, not a row to drop."""
        fields = extract_missing_fields(
            '```json\n{"missing_fields":[{"marketplace":"depop","field":"material","value":""}]}\n```'
        )
        self.assertEqual(fields, [{"marketplace": "depop", "field": "material", "value": ""}])

    def test_not_applicable_clear_is_saved_as_a_disposition(self):
        fields = extract_missing_fields(
            '{"missing_fields":[{"marketplace":"depop","field":"Material",'
            '"value":"","status":"not_applicable"}]}'
        )
        self.assertEqual(fields, [{"marketplace": "depop", "field": "Material", "value": ""}])
        listing = write_values_into_listing({"depop_specifics": {"material": "Cotton"}}, fields)
        self.assertNotIn("material", listing["depop_specifics"])
        restored = write_values_into_listing(listing, [
            {"marketplace": "depop", "field": "Material", "value": "Silk"},
        ])
        self.assertEqual(listing_value_for_field(restored, "depop", "Material"), "Silk")

    def test_does_not_apply_is_saved_as_a_reviewed_empty_field(self):
        listing = write_values_into_listing({"ebay_specifics": {"mpn": "X1"}}, [
            {"marketplace": "ebay", "field": "MPN", "value": "Does Not Apply"},
        ])
        self.assertNotIn("mpn", listing["ebay_specifics"])
        self.assertTrue(field_intentionally_empty(listing, "ebay", "MPN"))

    def test_mercari_no_brand_missing_field_sets_checkbox_and_clears_brand(self):
        listing = write_values_into_listing({"brand": "Nike", "mercari_specifics": {"brand": "Nike"}}, [
            {"marketplace": "mercari", "field": "No brand / Not sure", "value": True},
        ])
        self.assertIs(listing["mercari_specifics"]["noBrand"], True)
        self.assertNotIn("brand", listing["mercari_specifics"])
        self.assertEqual(listing["brand"], "Nike")
        updated = write_values_into_listing(listing, [
            {"marketplace": "mercari", "field": "Brand", "value": "Adidas"},
        ])
        self.assertEqual(updated["mercari_specifics"]["brand"], "Adidas")
        self.assertIs(updated["mercari_specifics"]["noBrand"], False)

    def test_extract_missing_fields_ignores_json_patch(self):
        self.assertIsNone(extract_missing_fields('[{"op":"replace","path":"/sku","value":"ABC-1"}]'))

    def test_summarize_missing_fields_lists_values(self):
        summary = summarize_missing_fields([
            {"marketplace": "general", "field": "SKU", "value": "ABC-1"},
            {"marketplace": "ebay", "field": "Type", "value": "T-Shirt"},
        ])
        self.assertIn("Saved to the listing JSON:", summary)
        self.assertIn("General / SKU: ABC-1", summary)
        self.assertIn("eBay / Type: T-Shirt", summary)

    def test_listing_value_for_field_maps_leftover_labels(self):
        listing = {
            "size": "S",
            "department": "Women",
            "ebay_specifics": {
                "department": "Women",
                "type": "Blouse",
                "countryOfOrigin": "United States",
                "yearManufactured": "2010s",
            },
            "etsy_specifics": {"when_made": "2010 - 2019 (Recently)"},
        }
        self.assertEqual(listing_value_for_field(listing, "poshmark", "Size"), "S")
        self.assertEqual(listing_value_for_field(listing, "etsy", "When Was It Made?"), "2010 - 2019 (Recently)")
        self.assertEqual(listing_value_for_field(listing, "ebay", "Department"), "Women")
        self.assertEqual(listing_value_for_field(listing, "ebay", "Type"), "Blouse")
        self.assertEqual(listing_value_for_field(listing, "ebay", "Country of Origin"), "United States")
        self.assertEqual(
            listing_value_for_field({"package_dimensions_in": "13x10x3"}, "ebay", "Length"),
            "13",
        )
        self.assertEqual(listing_value_for_field({"ebay_specifics": {"yearManufactured": "D"}}, "ebay", "Year Manufactured"), "")
        self.assertEqual(
            listing_value_for_field({"ebay_specifics": {"character": "Does Not Apply"}}, "ebay", "Character"),
            "",
        )
        self.assertEqual(
            listing_value_for_field({"ebay_specifics": {"mpn": "N/A"}}, "ebay", "MPN"),
            "",
        )

    def test_listing_value_for_field_skips_empty_duplicate_keys(self):
        listing = {
            "department": "Women",
            "ebay_specifics": {
                "department": "",
                "Department": "Women",
            },
        }
        self.assertEqual(listing_value_for_field(listing, "ebay", "Department"), "Women")
        self.assertEqual(
            listing_value_for_field(
                {"department": "Women", "ebay_specifics": {"department": ""}},
                "ebay",
                "Department",
            ),
            "Women",
        )

    def test_listing_value_for_field_maps_poshmark_category(self):
        listing = {
            "title": "Amplife L Graphic T-Shirt Black Cotton",
            "category_path": "Clothing, Shoes & Accessories > Men > Men's Clothing > Shirts > T-Shirts",
            "ebay_specifics": {"department": "Men", "type": "T-Shirt", "sleeveLength": "Short Sleeve"},
        }
        self.assertEqual(
            listing_value_for_field(listing, "poshmark", "Category"),
            "Men > Shirts > Tees - Short Sleeve",
        )

    def test_listing_value_for_field_uses_ebay_year_for_etsy_when_made(self):
        listing = {
            "ebay_specifics": {"yearManufactured": "2014"},
            "etsy_specifics": {},
        }
        self.assertEqual(listing_value_for_field(listing, "etsy", "When Made"), "2014")

    def test_listing_value_for_field_reads_etsy_category_specifics(self):
        listing = {
            "size": "XL",
            "etsy_specifics": {
                "materials": ["Cotton"],
                "category_specifics": {
                    "graphic": "Sports & fitness",
                    "fabricPattern": "Solid",
                },
            },
        }
        self.assertEqual(listing_value_for_field(listing, "etsy", "Graphic"), "Sports & fitness")
        self.assertEqual(listing_value_for_field(listing, "etsy", "Fabric pattern"), "Solid")
        self.assertEqual(listing_value_for_field(listing, "etsy", "Materials"), "Cotton")
        self.assertEqual(listing_value_for_field(listing, "etsy", "Size"), "XL")


class FillLogServiceTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine)
        self.db = self.Session()
        self.conv = Conversation(title="Nike tee")
        self.db.add(self.conv)
        self.db.commit()
        self.job = Job(
            conversation_id=self.conv.id,
            approved_revision_id="rev1",
            listing_snapshot={"title": "Nike tee", "category_path": "Tops"},
        )
        self.db.add(self.job)
        self.db.commit()
        self.tmp = tempfile.TemporaryDirectory()
        import anteroom.services.fill_log as fill_log_mod
        self._orig_dir = fill_log_mod.FILL_LOGS_DIR
        fill_log_mod.FILL_LOGS_DIR = self.tmp.name

    def tearDown(self):
        import anteroom.services.fill_log as fill_log_mod
        fill_log_mod.FILL_LOGS_DIR = self._orig_dir
        self.db.close()
        self.tmp.cleanup()

    def test_field_failures_reach_error_reports_without_values_or_selectors(self):
        service = FillLogService(self.db)
        for marketplace in ("ebay", "etsy", "poshmark", "mercari", "depop", "sellwild"):
            with self.subTest(marketplace=marketplace), self.assertLogs("anteroom.marketplaces", level="ERROR") as errors:
                service.save_step(self.job, f"filling_{marketplace}", {
                    "marketplace": marketplace, "entries": [
                        {"field": "Size", "status": "invalid", "reason": "Marketplace rejected option",
                         "value_preview": "private-value", "selector": "private-selector"},
                        {"field": "Title", "status": "filled"},
                        {"field": "Optional", "status": "skipped"},
                    ],
                })
            self.assertEqual(len(errors.output), 1)
            self.assertIn(marketplace, errors.output[0])
            self.assertIn("Marketplace rejected option", errors.output[0])
            self.assertNotIn("private-value", errors.output[0])
            self.assertNotIn("private-selector", errors.output[0])

    def test_save_step_persists_markdown_and_new_registry_fields(self):
        service = FillLogService(self.db)
        service.save_step(self.job, "filling_general", {
            "marketplace": "general",
            "entries": [
                {"field": "Title", "status": "filled", "selector": "#generalDetails.title", "value_preview": "Nike tee"},
                {"field": "Size", "status": "not_found", "reason": "Element not found", "selector": "#generalDetails.size"},
                {"field": "Occasion", "status": "new", "reason": "Visible on form, not filled by automation", "selector": "#occasion"},
            ],
        })

        report = service.report_for_job(self.job)
        self.assertEqual(report["summary"]["filled"], 1)
        self.assertEqual(report["summary"]["not_found"], 1)
        self.assertEqual(report["summary"]["new"], 1)
        self.assertIn("general", report["by_marketplace"])
        markdown = Path(self.tmp.name).joinpath(f"{self.job.id}.md").read_text()
        self.assertIn("New fields on the form", markdown)
        self.assertIn("Did not work — field missing", markdown)

        occasion = self.db.query(FieldRegistry).filter(FieldRegistry.normalized_label == "occasion").one()
        self.assertEqual(occasion.marketplace, "general")
        size = self.db.query(FieldRegistry).filter(FieldRegistry.normalized_label == "size").one()
        self.assertEqual(size.known_selectors[0]["failure_count"], 1)

    def test_invalid_dropdown_is_preserved_as_a_fillable_status(self):
        service = FillLogService(self.db)
        service.save_step(self.job, "filling_depop", {
            "marketplace": "depop",
            "entries": [{
                "field": "Parcel Size",
                "status": "invalid",
                "reason": "Option not found and value did not stick",
                "selector": "#parcel-size",
            }],
        })

        report = service.report_for_job(self.job)
        self.assertEqual(report["summary"]["invalid"], 1)
        markdown = Path(self.tmp.name).joinpath(f"{self.job.id}.md").read_text()
        self.assertIn("Invalid dropdown option", markdown)

    def test_save_step_backfills_learned_listing_fields(self):
        from anteroom.repositories.queries import ListingRepo

        listing_repo = ListingRepo(self.db)
        listing_persistence.save_revision(listing_repo.db, self.conv.id, {
            "title": "Nike tee",
            "category_path": "Tops",
            "size": "S",
            "ebay_specifics": {"type": "T-Shirt"},
        }, source="model")

        service = FillLogService(self.db)
        service.save_step(self.job, "filling_ebay", {
            "marketplace": "ebay",
            "entries": [
                {"field": "Character", "status": "new", "selector": "#character"},
                {"field": "Allow Best Offer", "status": "new", "selector": "#best-offer"},
                {"field": "Size", "status": "new", "selector": "#size"},
            ],
        })

        listing = listing_repo.get_revisions(self.conv.id)[0].listing_json
        self.assertEqual(listing["ebay_specifics"]["type"], "T-Shirt")
        self.assertEqual(listing["ebay_specifics"]["character"], "")
        self.assertNotIn("allowBestOffer", listing["ebay_specifics"])
        self.assertNotIn("size", listing["ebay_specifics"])
        self.assertEqual(
            self.db.query(FieldRegistry).filter(FieldRegistry.normalized_label == "character").one().marketplace,
            "ebay",
        )

    def test_discovering_schema_registers_fields_per_marketplace(self):
        from anteroom.repositories.queries import ListingRepo

        category = "Clothing, Shoes & Accessories > Men > Men's Clothing > Shirts > T-Shirts"
        self.job.listing_snapshot = {
            "title": "Nike tee",
            "category_path": category,
            "ebay_specifics": {},
            "poshmark_specifics": {},
        }
        self.db.commit()

        listing_repo = ListingRepo(self.db)
        listing_persistence.save_revision(listing_repo.db, self.conv.id, {
            "title": "Nike tee",
            "category_path": category,
            "ebay_specifics": {},
            "poshmark_specifics": {},
        }, source="model")

        service = FillLogService(self.db)
        service.save_step(self.job, "discovering_schema", {
            "marketplace": "ebay",
            "entries": [
                {"marketplace": "ebay", "field": "Department", "status": "new", "selector": "#listings.ebay.categorySpecifics.department"},
                {"marketplace": "ebay", "field": "Type", "status": "new", "selector": "#listings.ebay.categorySpecifics.type"},
                {"marketplace": "poshmark", "field": "Style Tags", "status": "new", "selector": "#listings.poshmark.marketplaceSpecifics.styleTags"},
                {"marketplace": "poshmark", "field": "Category", "status": "filled", "selector": "#listings.poshmark.overrides.category", "value_preview": "Men > Shirts"},
            ],
        })

        ebay_dept = self.db.query(FieldRegistry).filter(
            FieldRegistry.marketplace == "ebay",
            FieldRegistry.normalized_label == "department",
        ).one()
        posh_style = self.db.query(FieldRegistry).filter(
            FieldRegistry.marketplace == "poshmark",
            FieldRegistry.normalized_label == "style tags",
        ).one()
        self.assertEqual(ebay_dept.marketplace, "ebay")
        self.assertEqual(posh_style.marketplace, "poshmark")

        listing = listing_repo.get_revisions(self.conv.id)[0].listing_json
        self.assertEqual(listing["ebay_specifics"]["department"], "")
        self.assertEqual(listing["ebay_specifics"]["type"], "")
        self.assertEqual(listing["poshmark_specifics"]["styleTags"], "")

    def test_retry_clears_previous_log(self):
        service = FillLogService(self.db)
        service.save_step(self.job, "filling_general", {
            "marketplace": "general",
            "entries": [{"field": "Title", "status": "filled", "value_preview": "old"}],
        })
        service.clear_job(self.job.id)
        report = service.report_for_job(self.job)
        self.assertEqual(sum(report["summary"].values()), 0)
        self.assertFalse(Path(self.tmp.name).joinpath(f"{self.job.id}.md").exists())

    def test_write_values_into_listing_maps_general_and_specifics(self):
        listing = write_values_into_listing(
            {"title": "Old", "ebay_specifics": {"Season": "Fall"}},
            [
                {"marketplace": "general", "field": "Title", "value": "Nike tee"},
                {"marketplace": "general", "field": "Quantity", "value": "2"},
                {"marketplace": "ebay", "field": "Occasion", "value": "Casual"},
                {"marketplace": "ebay", "field": "eBay Season", "value": "Summer"},
            ],
        )
        self.assertEqual(listing["title"], "Nike tee")
        self.assertEqual(listing["quantity"], 2)
        self.assertEqual(listing["ebay_specifics"]["occasion"], "Casual")
        self.assertEqual(listing["ebay_specifics"]["season"], "Summer")
        self.assertNotIn("Occasion", listing["ebay_specifics"])
        self.assertNotIn("Season", listing["ebay_specifics"])
        self.assertNotIn("ebaySeason", listing["ebay_specifics"])

    def test_write_values_into_listing_writes_category_path_key(self):
        path = "Clothing, Shoes & Accessories > Men > Men's Clothing > Shirts > T-Shirts"
        for start in ({"category_path": "Clothing, Shoes & AccessoriesMenMen's ClothingSweaters"}, {}):
            listing = write_values_into_listing(
                start, [{"marketplace": "general", "field": "category_path", "value": path}],
            )
            self.assertEqual(listing["category_path"], path)
            self.assertNotIn("categoryPath", listing)

    def test_write_values_into_listing_clears_blank_values(self):
        listing = write_values_into_listing(
            {"brand": "Taylor", "depop_specifics": {"material": "Chiffon"}},
            [
                {"marketplace": "depop", "field": "material", "value": ""},
                {"marketplace": "general", "field": "Brand", "value": ""},
            ],
        )
        self.assertNotIn("material", listing["depop_specifics"])
        self.assertNotIn("brand", listing)

    def test_write_values_into_listing_canonicalizes_department(self):
        listing = write_values_into_listing(
            {"ebay_specifics": {"department": "", "Department": "Kids"}},
            [{"marketplace": "ebay", "field": "Department", "value": "Women"}],
        )
        self.assertEqual(listing["department"], "Women")
        self.assertEqual(listing["ebay_specifics"]["department"], "Women")
        self.assertNotIn("Department", listing["ebay_specifics"])

    def test_write_values_into_listing_uses_camel_case_json_keys(self):
        # Chat answers the validation error with its own key name ("sizeType").
        listing = write_values_into_listing(
            {"ebay_specifics": {"department": "Women"}},
            [
                {"marketplace": "ebay", "field": "sizeType", "value": "Regular"},
                {"marketplace": "general", "field": "primaryColor", "value": "Blue"},
            ],
        )
        self.assertEqual(listing["ebay_specifics"]["sizeType"], "Regular")
        self.assertNotIn("sizetype", listing["ebay_specifics"])
        self.assertEqual(listing["primaryColor"], "Blue")
        self.assertNotIn("primarycolor", listing)

    def test_write_values_into_listing_reads_vendoo_field_ids(self):
        listing = write_values_into_listing(
            {"ebay_specifics": {}},
            [{
                "marketplace": "ebay",
                "field": "listings.ebay.categorySpecifics.53159_Size Type",
                "value": "Regular",
            }],
        )
        self.assertEqual(listing["ebay_specifics"], {"sizeType": "Regular"})

    def test_write_values_into_listing_replaces_mixed_case_variant(self):
        listing = write_values_into_listing(
            {"ebay_specifics": {"sizetype": "Regular"}},
            [{"marketplace": "ebay", "field": "Size Type", "value": "Petite"}],
        )
        self.assertEqual(listing["ebay_specifics"], {"sizeType": "Petite"})

    def test_apply_field_results_updates_existing_rows_by_id(self):
        service = FillLogService(self.db)
        saved = service.save_step(self.job, "filling_ebay", {
            "marketplace": "ebay",
            "entries": [
                {"field": "Occasion", "status": "skipped", "reason": "No value in listing", "selector": "#occasion"},
                {"field": "Title", "status": "filled", "selector": "#title", "value_preview": "Nike tee"},
            ],
        })
        leftover = next(entry for entry in saved if entry.field == "Occasion")
        updated = service.apply_field_results(self.job, {
            "entries": [
                {"id": leftover.id, "marketplace": "ebay", "field": "Occasion", "status": "filled", "selector": "#occasion", "value": "Casual"},
            ],
        })
        self.assertEqual(len(updated), 1)
        self.assertEqual(updated[0].status, "filled")
        self.assertEqual(updated[0].value_preview, "Casual")
        report = service.report_for_job(self.job)
        self.assertEqual(report["summary"]["filled"], 2)
        self.assertEqual(report["summary"]["skipped"], 0)

    def test_not_applicable_resolves_old_failure_and_can_be_replaced(self):
        service = FillLogService(self.db)
        row = service.save_step(self.job, "filling_ebay", {
            "marketplace": "ebay", "entries": [
                {"field": "Theme", "status": "invalid", "reason": "Rejected option"},
            ],
        })[0]
        service.record_generated_values(self.conv.id, [
            {"marketplace": "ebay", "field": "Theme", "value": "Does Not Apply"},
        ])
        self.db.refresh(row)
        self.assertEqual(row.status, "not_applicable")
        service.record_generated_values(self.conv.id, [
            {"marketplace": "ebay", "field": "Theme", "value": "Flowers"},
        ])
        self.db.refresh(row)
        self.assertEqual(row.status, "skipped")
        self.assertEqual(row.value_preview, "Flowers")

    def test_record_generated_values_updates_leftover_preview(self):
        service = FillLogService(self.db)
        saved = service.save_step(self.job, "filling_ebay", {
            "marketplace": "ebay",
            "entries": [
                {"field": "Department", "status": "new", "reason": "Discovered on form after category select"},
            ],
        })
        leftover = saved[0]
        self.assertEqual(leftover.value_preview or "", "")
        updated = service.record_generated_values(self.conv.id, [
            {"marketplace": "ebay", "field": "Department", "value": "Women"},
        ])
        self.assertEqual(updated, 1)
        self.db.refresh(leftover)
        self.assertEqual(leftover.value_preview, "Women")
        self.assertEqual(leftover.status, "new")

    def test_apply_missing_fields_writes_department_and_leftover_preview(self):
        from anteroom.repositories.queries import ListingRepo
        from anteroom.services import chat_listing

        leftover = FillLogService(self.db).save_step(self.job, "filling_ebay", {
            "marketplace": "ebay",
            "entries": [
                {"field": "Department", "status": "new", "reason": "Discovered on form after category select"},
            ],
        })[0]
        listing_persistence.save_revision(self.db, self.conv.id, {
            "title": "Spectra USA Apparel Company 8 Biker Graphic T-Shirt Black Regular",
            "ebay_specifics": {"department": ""},
        }, source="model")
        chat_listing.apply_listing_payload(
            self.db,
            self.conv.id,
            '```json\n{"missing_fields":[{"marketplace":"ebay","field":"Department","value":"Women"}]}\n```',
        )
        listing = ListingRepo(self.db).get_revisions(self.conv.id)[0].listing_json
        self.assertEqual(listing["ebay_specifics"]["department"], "Women")
        self.assertEqual(listing["department"], "Women")
        self.db.refresh(leftover)
        self.assertEqual(leftover.value_preview, "Women")


class FillLogRouteTest(unittest.TestCase):
    def test_fill_log_route_returns_job_not_found(self):
        from fastapi.testclient import TestClient
        from anteroom.database import init_db
        from anteroom.main import app

        init_db()
        client = TestClient(app)
        with client:
            response = client.get("/api/jobs/missing/fill-log")
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json()["detail"], "Job not found")


if __name__ == "__main__":
    unittest.main()
