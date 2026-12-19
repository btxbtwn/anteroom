"""The direct editor reads catalogs without starting jobs or touching live listings."""
from __future__ import annotations

import copy
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from worker_sessions import worker_sessions
from sqlalchemy.pool import StaticPool

from anteroom.services import listing_persistence
from anteroom.database import Base, get_db, load_models
from anteroom.main import app
from anteroom.repositories.queries import ConversationRepo, JobRepo, ListingRepo
from anteroom.services import native_editor, marketplace_schemas, ebay_listings
from anteroom.services.vendoo_import import merge_notes


class NativeEditorTest(unittest.TestCase):
    def test_category_failure_diagnosis_is_safe_in_logs_and_email(self):
        import json
        import httpx

        from fastapi import FastAPI
        from anteroom.routes import hosted_workspace
        from anteroom.services import error_alerts, error_log

        async def fake_in_seller_session(_request, work, *args):
            return work(self.db, *args)

        hosted = FastAPI()
        hosted.include_router(hosted_workspace.router)
        clients = (self.client, TestClient(hosted))
        secret = "PRIVATE-SENTINEL unlabelled-credential seller@example.test listing text"
        request = httpx.Request("GET", "https://example.test/schema?private=" + secret,
                                headers={"Authorization": "Bearer " + secret})
        cause = httpx.ReadTimeout(secret, request=request)
        failure = RuntimeError(secret)
        failure.__cause__ = cause
        cause.__context__ = failure  # A cycle must not make diagnostics unbounded.
        for client in clients:
            with patch.object(hosted_workspace, "in_seller_session", new=fake_in_seller_session), \
                    patch.object(marketplace_schemas, "fields", new=AsyncMock(side_effect=failure)), \
                    patch.object(native_editor, "_ebay_format_fields", new=AsyncMock(return_value=[])), \
                    patch.object(native_editor, "_ebay_choices", new=AsyncMock(return_value=[{}, {}, {}, {}])), \
                    self.assertLogs(native_editor.__name__, level="ERROR") as logs:
                answer = client.get(f"{self.url}/ebay/form?revision_id={self.rev.id}")
            self.assertEqual(answer.status_code, 502)
            self.assertEqual(answer.json(), {"detail": "eBay’s category fields could not be loaded. Press Reload fields to try again."})
            self.assertEqual(len(logs.records), 1)
            record = logs.records[0]
            self.assertIn("category_id=15687", record.getMessage())
            self.assertIn("RuntimeError > ReadTimeout", record.getMessage())
            self.assertIsNone(record.exc_info)
            report = error_alerts.build_report(record)
            subject, email = error_alerts.render_email(report, 1, None)
            rendered = error_log.RedactingFormatter().format(record)
            for output in (answer.text, rendered, json.dumps(report), subject, email):
                for private in ("PRIVATE-SENTINEL", "unlabelled-credential", "seller@example.test", "listing text", "https://"):
                    self.assertNotIn(private, output)
            self.assertEqual(ListingRepo(self.db).get_current(self.conv.id).current_revision_id, self.rev.id)
            self.bridge.assert_not_called()

    def test_category_diagnostics_omit_untrusted_type_names_and_category_text(self):
        import asyncio
        import logging
        from anteroom.services import error_alerts, error_log

        failure = type("PRIVATE-SENTINEL", (Exception,), {})("PRIVATE-SENTINEL")
        with patch.object(ebay_listings, "ebay_category_id", return_value="PRIVATE-SENTINEL"), \
                patch.object(marketplace_schemas, "fields", new=AsyncMock(side_effect=failure)), \
                patch.object(native_editor, "_ebay_format_fields", new=AsyncMock(return_value=[])), \
                patch.object(native_editor, "_ebay_choices", new=AsyncMock(return_value=[{}, {}, {}, {}])), \
                self.assertLogs(native_editor.__name__, level="ERROR") as logs:
            with self.assertRaises(native_editor.NativeMarketplaceError) as raised:
                asyncio.run(native_editor.ebay_form(self.listing))
        self.assertEqual(raised.exception.status_code, 502)
        self.assertIn("category_id=invalid", logs.output[0])
        self.assertIn("exception_types=Exception", logs.output[0])
        self.assertNotIn("PRIVATE-SENTINEL", str(logs.output))
        # Other server callers may log the safe wrapper itself. Its chain must
        # not reintroduce the discarded provider message or custom type name.
        error = raised.exception
        wrapper_record = logging.LogRecord("anteroom.test", logging.ERROR, __file__, 1,
                                           "Form failed", (), (type(error), error, error.__traceback__))
        report = error_alerts.build_report(wrapper_record)
        subject, email = error_alerts.render_email(report, 1, None)
        rendered = error_log.RedactingFormatter().format(wrapper_record)
        self.assertNotIn("PRIVATE-SENTINEL", str(report) + subject + email + rendered)

    def test_category_success_does_not_emit_error_diagnostics(self):
        import asyncio

        with patch.object(marketplace_schemas, "fields", new=AsyncMock(return_value=[])), \
                patch.object(native_editor, "_ebay_variations_field", new=AsyncMock(return_value=[])), \
                patch.object(native_editor, "_ebay_format_fields", new=AsyncMock(return_value=[])), \
                patch.object(native_editor, "_ebay_choices", new=AsyncMock(return_value=[{}, {}, {}, {}])), \
                self.assertNoLogs(native_editor.__name__, level="ERROR"):
            form = asyncio.run(native_editor.ebay_form(self.listing))
        self.assertEqual(form["marketplace"], "ebay")
        self.assertTrue(form["fields"])
        promotion = next(row for row in form["fields"] if row.get("key") == "ebay_specifics.promotion.enabled")
        self.assertEqual(promotion["section"], "Promote your listing")
        self.assertIs(promotion["value"], False)
        self.bridge.assert_not_called()

    def test_category_failure_types_distinguish_known_api_and_database_failures(self):
        from sqlalchemy.exc import SQLAlchemyError
        from anteroom.services.ebay_client import EbayFailure
        from anteroom.services.marketplace_accounts import SignInRequired

        for failure in (EbayFailure("private", marketplace_message="private"),
                        SignInRequired("private"), SQLAlchemyError("private")):
            with self.subTest(kind=type(failure).__name__):
                self.assertEqual(native_editor._category_failure_types(failure), type(failure).__name__)
        hidden = RuntimeError("private")
        hidden.__context__ = ValueError("private")
        hidden.__suppress_context__ = True
        self.assertEqual(native_editor._category_failure_types(hidden), "RuntimeError")

    def test_category_failure_type_chain_is_bounded(self):
        failure = RuntimeError("private")
        for _ in range(20):
            wrapper = ValueError("private")
            wrapper.__cause__ = failure
            failure = wrapper
        self.assertEqual(native_editor._category_failure_types(failure), " > ".join(["ValueError"] * 4))

    def test_category_diagnostics_preserve_stale_revision_guard(self):
        with patch.object(marketplace_schemas, "fields", new=AsyncMock()) as fields, \
                self.assertNoLogs(native_editor.__name__, level="ERROR"):
            answer = self.client.get(f"{self.url}/ebay/form?revision_id=old")
        self.assertEqual(answer.status_code, 409)
        self.assertEqual(answer.json(), {"detail": "The listing changed. Refresh its category choices."})
        fields.assert_not_awaited()

    def test_every_marketplace_can_reload_and_save_its_stale_definition(self):
        from anteroom.services import native_contract

        for market in ("ebay", "poshmark", "mercari", "depop", "etsy"):
            with self.subTest(market=market):
                snapshot = copy.deepcopy(self.listing)
                snapshot[f"{market}_specifics"] = {"sellerNote": "Keep my answer"}
                form = {"marketplace": market, "native": True, "known": True, "fields": [
                    {"path": f"direct_category_ids.{market}", "label": "Category", "value": "new"},
                ], "category_id": "new"}
                snapshot[native_contract.KEY] = native_contract.capture(snapshot, {market: form}, [market])
                other = "etsy" if market != "etsy" else "ebay"
                snapshot[native_contract.KEY][other] = {"unavailable": True}
                snapshot["direct_category_ids"][market] = "new"
                revision = listing_persistence.save_revision(self.db, self.conv.id, snapshot, "native_schema")
                self.assertTrue(native_contract.gaps(snapshot, market))
                with patch.object(native_editor, "build_form", new_callable=AsyncMock, return_value=form) as build:
                    answer = self.client.post(f"{self.url}/{market}/form/refresh", json={"revision_id": revision.id})
                self.assertEqual(answer.status_code, 200, answer.text)
                build.assert_awaited_once()
                self.assertEqual(build.await_args.args[2], market)
                self.assertEqual(build.await_args.kwargs, {"refresh": True})
                saved = ListingRepo(self.db).get_revision(answer.json()["revision_id"]).listing_json
                self.assertFalse(any(gap["blocking"] for gap in native_contract.gaps(saved, market)))
                self.assertEqual(saved[f"{market}_specifics"], snapshot[f"{market}_specifics"])
                self.assertEqual(saved["title"], snapshot["title"])
                self.assertEqual(saved[native_contract.KEY][other], snapshot[native_contract.KEY][other])
                self.assertEqual(JobRepo(self.db).list_by_conversation(self.conv.id), [])
                self.bridge.assert_not_called()

    def test_reload_uses_current_catalogs_for_local_marketplaces(self):
        from anteroom.services import native_contract

        for market in ("poshmark", "mercari", "depop"):
            revision = ListingRepo(self.db).get_current(self.conv.id).current_revision_id
            answer = self.client.post(f"{self.url}/{market}/form/refresh", json={"revision_id": revision})
            self.assertEqual(answer.status_code, 200, answer.text)
            saved = ListingRepo(self.db).get_revision(answer.json()["revision_id"]).listing_json
            self.assertTrue(saved[native_contract.KEY][market]["fields"])
            self.assertNotIn("Reload its fields", str(native_contract.gaps(saved, market)))
            again = self.client.post(f"{self.url}/{market}/form/refresh", json={"revision_id": answer.json()["revision_id"]})
            self.assertEqual(again.status_code, 200, again.text)
            self.assertEqual(again.json()["revision_id"], answer.json()["revision_id"])
        self.bridge.assert_not_called()

    def test_mercari_form_refresh_saves_the_resolved_offered_label(self):
        listing = {**self.listing, "weight_lb": 1, "weight_oz": 2, "package_dimensions_in": "11x8x2",
                   "mercari_specifics": {"shippingMethod": "MERCARI", "shippingClassId": "2551",
                                         "package": {"fitsShoebox": "yes", "pounds": 1, "ounces": 2}}}
        rev = listing_persistence.save_revision(self.db, self.conv.id, listing, "test")
        refreshed = {
            "marketplace": "mercari", "native": True, "known": True, "page_labels": True, "category_id": "275",
            "fields": [{"path": "mercari_specifics.shippingClassId", "label": "Shipping label",
                        "value": "2552", "required": True, "options": ["USPS Ground Advantage"],
                        "option_values": {"USPS Ground Advantage": "2552"},
                        "help": "Shipping label: USPS Ground Advantage has a different rate for this package; using its offered label."}],
            "notes": ["Shipping label: USPS Ground Advantage has a different rate for this package; using its offered label."],
            "shipping_label_notice": "Shipping label: USPS Ground Advantage has a different rate for this package; using its offered label.",
        }
        result = native_editor.save_refreshed_form(self.db, self.conv.id, "mercari", rev.id, refreshed)
        saved = ListingRepo(self.db).get_revision(result["revision_id"]).listing_json
        self.assertEqual(saved["mercari_specifics"]["shippingClassId"], "2552")
        self.assertIn("has a different rate", saved["form"]["mercari_shipping_label_notice"])

    def test_reload_does_not_replace_an_edit_made_while_fields_load(self):
        import asyncio

        async def build(*args, **kwargs):
            await asyncio.to_thread(
                listing_persistence.save_revision,
                self.db,
                self.conv.id,
                {**self.listing, "title": "New seller edit"},
                "user_form",
            )
            return {"known": True, "fields": [{"path": "title", "label": "Title"}]}

        with patch.object(native_editor, "build_form", side_effect=build):
            answer = self.client.post(f"{self.url}/mercari/form/refresh", json={"revision_id": self.rev.id})
        self.assertEqual(answer.status_code, 409, answer.text)
        current = ListingRepo(self.db).get_current(self.conv.id)
        self.assertEqual(ListingRepo(self.db).get_revision(current.current_revision_id).listing_json["title"], "New seller edit")

    def test_reload_failure_keeps_the_saved_revision(self):
        for form in ({"known": False, "fields": []}, {"known": True, "fields": []}):
            with patch.object(native_editor, "build_form", new_callable=AsyncMock, return_value=form):
                answer = self.client.post(f"{self.url}/mercari/form/refresh", json={"revision_id": self.rev.id})
            self.assertEqual(answer.status_code, 502, answer.text)
            self.assertEqual(ListingRepo(self.db).get_current(self.conv.id).current_revision_id, self.rev.id)

    def test_stale_ebay_form_rebuilds_current_choices(self):
        from anteroom.services import native_contract

        snapshot = copy.deepcopy(self.listing)
        snapshot[native_contract.KEY] = {"ebay": {"page_labels": True, "fields": []}}
        revision = listing_persistence.save_revision(self.db, self.conv.id, snapshot, "native_schema")
        fresh = {"marketplace": "ebay", "fields": [], "page_labels": True}
        with patch.object(native_contract, "editor_form", return_value=None), \
             patch.object(native_editor, "ebay_form", new=AsyncMock(return_value=fresh)) as rebuild:
            answer = self.client.get(f"{self.url}/ebay/form?revision_id={revision.id}")
        self.assertEqual(answer.status_code, 200, answer.text)
        self.assertEqual(answer.json(), fresh)
        rebuild.assert_awaited_once()
        self.assertEqual(ListingRepo(self.db).get_current(self.conv.id).current_revision_id, revision.id)
        self.assertEqual(JobRepo(self.db).list_by_conversation(self.conv.id), [])

    def test_chat_reads_real_native_catalogs_and_saves_an_optional_field_without_a_job(self):
        import asyncio
        import json

        from anteroom.services.chat_forms import forms_prompt
        from anteroom.services.chat_listing import apply_listing_payload

        snapshot = {**self.listing, "direct_category_ids": {"depop": "menswear_jeans"}}
        listing_persistence.save_revision(self.db, self.conv.id, snapshot, "category_analysis")
        before = len(JobRepo(self.db).list_by_conversation(self.conv.id))
        with patch("anteroom.services.chat_forms.get_selected_marketplaces", return_value=["poshmark", "depop"]):
            data = json.loads(asyncio.run(forms_prompt(self.conv.id)).split('\n')[-1])
        posh = {row["path"]: row for row in data["poshmark"]["fields"]}
        depop = {row["path"]: row for row in data["depop"]["fields"]}
        self.assertEqual(posh["direct_category_ids.poshmark"]["options_lookup"]["count"], 747)
        self.assertEqual(depop["direct_category_ids.depop"]["options_lookup"]["count"], 281)
        self.assertIn("Cotton", depop["depop_specifics.attributes.material"]["options"])
        _, saved = apply_listing_payload(self.db, self.conv.id, json.dumps({"fields": [
            {"path": "depop_specifics.attributes.material", "value": ["Cotton"]},
        ]}))
        self.assertTrue(saved)
        latest = ListingRepo(self.db).get_revisions(self.conv.id)[0].listing_json
        self.assertEqual(latest["depop_specifics"]["attributes"]["material"], ["Cotton"])
        self.assertEqual(len(JobRepo(self.db).list_by_conversation(self.conv.id)), before)
        self.bridge.assert_not_called()

    def test_chat_forms_prompt_shares_one_snapshot_and_never_force_refreshes_mercari_quotes(self):
        import asyncio

        from sqlalchemy import event

        from anteroom.services import chat_forms, direct_preflight, mercari_form

        listing = {
            **self.listing,
            "direct_category_ids": {"poshmark": "men/shirts", "mercari": "1234"},
            "mercari_specifics": {"package": {"pounds": 1, "fitsShoebox": "no", "length": 10, "width": 8, "height": 2}},
        }
        listing_persistence.save_revision(self.db, self.conv.id, listing, "test")
        statements = []
        listen = lambda *_args: statements.append(_args[2])  # noqa: E731
        quote_refreshes = []

        async def cached_quotes(_category, _ounces, _dimensions, *, refresh=False):
            quote_refreshes.append(refresh)
            return []

        event.listen(self.engine, "before_cursor_execute", listen)
        try:
            with patch("anteroom.services.chat_forms.get_selected_marketplaces", return_value=["poshmark", "mercari"]), \
                    patch.object(mercari_form, "_cached_shipping_quotes", side_effect=cached_quotes), \
                    patch.object(direct_preflight, "prepare_base", wraps=direct_preflight.prepare_base) as prepare_base:
                text = asyncio.run(chat_forms.forms_prompt(self.conv.id))
        finally:
            event.remove(self.engine, "before_cursor_execute", listen)
        self.assertIn("--- Current editable forms ---", text)
        self.assertEqual(prepare_base.call_count, 1)
        self.assertTrue(quote_refreshes)
        self.assertEqual(quote_refreshes, [False] * len(quote_refreshes))
        self.assertLessEqual(len(statements), 35, statements)
        self.assertIs(chat_forms._editor_definitions(), chat_forms._editor_definitions())

    def test_chat_can_replace_an_unknown_depop_category_using_the_native_picker(self):
        import json

        path = "direct_category_ids.depop"
        label = "Men > Tops > T-shirts"
        snapshot = {
            **self.listing,
            "direct_category_ids": {**self.listing["direct_category_ids"], "depop": "menswear_retired"},
            "depop_specifics": {"nativeSizeId": "retired-size"},
        }
        listing_persistence.save_revision(self.db, self.conv.id, snapshot, "test")
        before = ListingRepo(self.db).get_revisions(self.conv.id)[0].listing_json
        test = self

        class Provider:
            name = "fake"
            listing_model = "fake-model"

            async def chat(self, messages, stream=True):
                last = messages[-1]["content"]
                if last == f"Set Depop category to {label}":
                    forms_prompt = messages[0]["content"].split("--- Current editable forms ---", 1)[1]
                    forms, _ = json.JSONDecoder().raw_decode(forms_prompt[forms_prompt.index("\n{") + 1:])
                    test.assertEqual([row["path"] for row in forms["depop"]["fields"]], [path])
                    test.assertIn("options_lookup", forms["depop"]["fields"][0])
                    yield json.dumps({"_field_targets": [path]})
                elif last.startswith("Field targets acknowledged."):
                    test.assertIn("Look up any choices needed", last)
                    yield json.dumps({"_option_search": [{"marketplace": "depop", "field": path, "query": label}]})
                else:
                    result = json.loads(last.split("\n", 1)[1])[0]["results"][0]
                    test.assertEqual(result, {"label": label, "value": "menswear_tshirts"})
                    yield "Set the Depop category.\n```json\n" + json.dumps({"fields": [
                        {"path": path, "value": result["value"]},
                    ]}) + "\n```"

        with patch("anteroom.routes.chat.get_listing_provider", return_value=Provider()), \
                patch("anteroom.services.listing_provider.managed_task_provider", return_value=None), \
                patch("anteroom.services.chat_forms.get_selected_marketplaces", return_value=["depop"]), \
                patch("anteroom.services.chat_prompts.load_skill_rules", return_value=""):
            answer = self.client.post(f"/api/conversations/{self.conv.id}/messages", json={
                "text": f"Set Depop category to {label}",
            })

        self.assertIn("event: listing_updated", answer.text)
        latest = ListingRepo(self.db).get_revisions(self.conv.id)[0].listing_json
        self.assertEqual(latest["direct_category_ids"], {
            **before["direct_category_ids"], "depop": "menswear_tshirts",
        })
        self.assertEqual(latest["depop_specifics"]["categoryId"], "menswear_tshirts")
        self.assertNotIn("nativeSizeId", latest["depop_specifics"])
        self.assertEqual(latest["marketplace_category_ids"]["depop"], "menswear_tshirts")
        self.assertEqual(latest.get("category_path"), before.get("category_path"))
        form = self.client.get(f"{self.url}/depop/form")
        self.assertEqual(form.status_code, 200)
        self.assertEqual(form.json()["category_id"], "menswear_tshirts")
        self.assertEqual(JobRepo(self.db).list_by_conversation(self.conv.id), [])
        self.bridge.assert_not_called()

    def test_mercari_override_keeps_the_saved_form_valid_through_posting_preparation(self):
        from anteroom.services import direct_preflight, native_contract

        listing = copy.deepcopy(self.listing)
        listing["mercari_specifics"] = {"brand": "Anne Klein", "condition": "3"}
        form = {"category_id": "", "page_labels": True, "fields": [
            {"path": "mercari_specifics.brand", "label": "Brand", "options": []},
            {"path": "mercari_specifics.condition", "label": "Condition", "options": []},
        ]}
        listing[native_contract.KEY] = native_contract.capture(listing, {"mercari": form}, ["mercari"])
        revision = listing_persistence.save_revision(self.db, self.conv.id, listing, "native_schema")
        answer = self.client.get(f"{self.url}/mercari/form?revision_id={revision.id}")
        self.assertEqual(answer.status_code, 200, answer.text)
        self.assertEqual(next(row for row in answer.json()["fields"]
                              if row["path"] == "mercari_specifics.brand")["value"], "Anne Klein")
        snapshot = direct_preflight.prepare(self.db, self.conv, listing, "mercari")
        self.assertEqual(native_contract.gaps(snapshot, "mercari"), [])
        self.bridge.assert_not_called()

    def test_fresh_poshmark_form_and_generation_choices_work_with_chrome_closed(self):
        import asyncio

        from anteroom.services.native_field_fill import load_forms

        with patch("anteroom.services.extension_connection.extension_manager", SimpleNamespace(connected=False)):
            answer = self.client.get(f"{self.url}/poshmark/form")
            generation_forms = asyncio.run(load_forms(self.conv.id, {"poshmark"}))
        self.assertEqual(answer.status_code, 200, answer.text)
        fields = {row["path"]: row for row in self.with_choice_lists(answer.json())["fields"]}
        self.assertEqual(len(fields["direct_category_ids.poshmark"]["options"]), 747)
        self.assertIn("poshmark_specifics.inventoryRows", fields)
        self.assertIn("poshmark", generation_forms)
        self.bridge.assert_not_called()

    def test_fresh_depop_form_and_generation_choices_work_with_chrome_closed(self):
        import asyncio

        from anteroom.services.native_field_fill import load_forms

        snapshot = {**self.listing, "direct_category_ids": {"depop": "menswear_jeans"}}
        revision = listing_persistence.save_revision(self.db, self.conv.id, snapshot, "category_analysis")
        with patch("anteroom.services.extension_connection.extension_manager", SimpleNamespace(connected=False)):
            answer = self.client.get(f"{self.url}/depop/form")
            generation_forms = asyncio.run(load_forms(self.conv.id, {"depop"}))
        self.assertEqual(answer.status_code, 200, answer.text)
        fields = {row["path"]: row for row in self.with_choice_lists(answer.json())["fields"]}
        self.assertEqual(len(fields["direct_category_ids.depop"]["option_values"]), 281)
        self.assertIn("Cotton", fields["depop_specifics.attributes.material"]["options"])
        self.assertIn('32"', fields["depop_specifics.size"]["options"])
        self.assertEqual(generation_forms["depop"]["category_id"], "menswear_jeans")
        self.assertEqual(ListingRepo(self.db).get_current(self.conv.id).current_revision_id, revision.id)
        self.assertEqual(JobRepo(self.db).list_by_conversation(self.conv.id), [])
        self.bridge.assert_not_called()

    def test_saved_forms_load_with_chrome_closed_and_current_values(self):
        from anteroom.services import native_contract

        for market in ("ebay",):
            with self.subTest(market=market):
                snapshot = copy.deepcopy(self.listing)
                snapshot[f"{market}_specifics"] = {"material": "cotton", "description": "Edited description"}
                form = {"marketplace": market, "native": True, "known": True, "page_labels": True,
                        "category_id": snapshot["direct_category_ids"].get(market, ""), "fields": [
                    {"path": f"{market}_specifics.material", "label": "Material", "section": "Details",
                     "width": "half", "selection_only": True, "options": ["Cotton"],
                     "option_values": {"Cotton": "cotton"}, "value": "old"},
                    {"path": f"{market}_specifics.description", "label": "Description", "section": "Details"},
                    {"path": "price", "label": "Price", "section": "Pricing", "input_type": "number"},
                ]}
                snapshot[native_contract.KEY] = native_contract.capture(snapshot, {market: form}, [market])
                revision = listing_persistence.save_revision(self.db, self.conv.id, snapshot, "native_schema")
                before = copy.deepcopy(revision.listing_json)
                with patch("anteroom.services.extension_connection.extension_manager", SimpleNamespace(connected=False)):
                    answer = self.client.get(f"{self.url}/{market}/form?revision_id={revision.id}")
                self.assertEqual(answer.status_code, 200, answer.text)
                result = answer.json()
                self.assertTrue(result["page_labels"])
                rows = result["fields"]
                # eBay's Promote your listing rows are read live and appended after the saved ones.
                self.assertEqual([row["path"] for row in rows[3:]], [
                    "ebay_specifics.promotion.enabled", "ebay_specifics.promotion.campaignId",
                    "ebay_specifics.promotion.adRate"])
                self.assertEqual([row["value"] for row in rows[:3]], ["cotton", "Edited description", 20])
                self.assertEqual(rows[0]["section"], "Details")
                self.assertEqual(rows[0]["width"], "half")
                self.assertEqual(rows[0]["option_values"], {"Cotton": "cotton"})
                self.assertEqual(ListingRepo(self.db).get_current(self.conv.id).current_revision_id, revision.id)
                self.assertEqual(revision.listing_json, before)
                self.assertEqual(JobRepo(self.db).list_by_conversation(self.conv.id), [])
                self.bridge.assert_not_called()

    def test_saved_form_survives_the_category_path_posting_prepares(self):
        from anteroom.services import native_contract

        snapshot = copy.deepcopy(self.listing)
        snapshot.update(title="Chase Authentics XL Y2K Tony Stewart #20 NASCAR T-Shirt Black Straight Cut",
                        category_path="Clothing, Shoes & Accessories > Men > Men's Clothing > Shirts & T-Shirts",
                        ebay_specifics={"condition": "3000"})
        form = {"marketplace": "ebay", "native": True, "known": True, "page_labels": True, "category_id": "15687",
                "fields": [
                    {"path": "ebay_specifics.condition", "label": "Item condition", "options": ["Pre-Owned - Good"],
                     "option_values": {"Pre-Owned - Good": "3000"}},
                    {"path": "ebay_specifics.brand", "label": "Brand", "options": ["Nike"],
                     "option_values": {"Nike": "Nike"}},
                ]}
        snapshot[native_contract.KEY] = native_contract.capture(snapshot, {"ebay": form}, ["ebay"])
        revision = listing_persistence.save_revision(self.db, self.conv.id, snapshot, "native_schema")
        answer = self.client.get(f"{self.url}/ebay/form?revision_id={revision.id}")
        self.assertEqual(answer.status_code, 200, answer.text)
        self.assertEqual(answer.json()["marketplace"], "ebay")
        self.bridge.assert_not_called()

    def test_ebay_form_opens_when_general_condition_matches_its_saved_native_id(self):
        from anteroom.services import native_contract

        snapshot = copy.deepcopy(self.listing)
        snapshot["ebay_specifics"] = {"Condition": "3000"}
        form = {"marketplace": "ebay", "native": True, "known": True, "page_labels": True,
                "category_id": "15687", "fields": [
                    {"path": "ebay_specifics.Condition", "label": "Item condition",
                     "options": ["Pre-owned - Good", "Pre-owned - Excellent"],
                     "option_values": {"Pre-owned - Good": "3000", "Pre-owned - Excellent": "2990"}},
                ]}
        snapshot[native_contract.KEY] = native_contract.capture(snapshot, {"ebay": form}, ["ebay"])
        snapshot["ebay_specifics"].pop("Condition")
        revision = listing_persistence.save_revision(self.db, self.conv.id, snapshot, "native_schema")
        answer = self.client.get(f"{self.url}/ebay/form?revision_id={revision.id}")
        self.assertEqual(answer.status_code, 200, answer.text)
        self.assertEqual(answer.json()["marketplace"], "ebay")
        self.assertEqual(ListingRepo(self.db).get_current(self.conv.id).current_revision_id, revision.id)
        self.assertEqual(JobRepo(self.db).list_by_conversation(self.conv.id), [])
        self.bridge.assert_not_called()

    def test_saved_form_with_changed_category_does_not_show_old_choices_or_contact_chrome(self):
        from anteroom.services import native_contract

        snapshot = copy.deepcopy(self.listing)
        form = {"category_id": "men/shirts", "fields": [
            {"path": "mercari_specifics.nativeSizeId", "label": "Size", "options": ["L"]}]}
        snapshot[native_contract.KEY] = native_contract.capture(snapshot, {"mercari": form}, ["mercari"])
        snapshot["direct_category_ids"]["mercari"] = "men/shoes"
        listing_persistence.save_revision(self.db, self.conv.id, snapshot, "native_schema")
        answer = self.client.get(f"{self.url}/mercari/form")
        self.assertEqual(answer.status_code, 200)
        self.assertFalse(answer.json()["known"])
        self.assertNotIn("L", [choice for row in answer.json()["fields"]
                               if row["path"] == "mercari_specifics.nativeSizeId" for choice in row["options"]])
        self.bridge.assert_not_called()

    def forget_saved_choices(self):
        """Each account state below is a fresh read, not the copy a previous read saved."""
        from anteroom.services import saved_choices

        saved_choices._path().unlink(missing_ok=True)

    def with_choice_lists(self, form):
        """The form as the editor shows it: each named marketplace list downloaded and filled in."""
        for row in form["fields"]:
            ref = row.pop("choice_list", None)
            if ref:
                listed = self.client.get(f"/api/catalog/choice-lists/{ref['name']}?v={ref['version']}")
                self.assertEqual(listed.status_code, 200, listed.text)
                row.update(listed.json())
        return form

    def setUp(self):
        load_models()
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.enterContext(worker_sessions(self.engine))
        self.db = sessionmaker(bind=self.engine)()
        self.conv = ConversationRepo(self.db).create(title="Private native form test")
        self.listing = {"title": "Nike L Tee", "description": "Details", "brand": "Nike", "size": "L", "price": 20,
                        "condition": "Pre-Owned - Good", "direct_category_ids": {"ebay": "15687", "poshmark": "men/shirts"}}
        self.rev = listing_persistence.save_revision(self.db, self.conv.id, self.listing, "test")
        app.dependency_overrides[get_db] = lambda: self.db
        self.client = TestClient(app)
        self.url = f"/api/conversations/{self.conv.id}/native-marketplaces"
        self.enterContext(patch("anteroom.services.extension_connection.extension_manager", SimpleNamespace(connected=True)))
        self.bridge = self.enterContext(patch("anteroom.services.browser_bridge.request", new_callable=AsyncMock))
        self.bridge.return_value = {"ok": True, "form": {"marketplace": "poshmark", "native": True, "known": True, "fields": []}}
        self.prepared = []
        prepare = native_editor.direct_preflight.prepare

        def record_prepared(*args, **kwargs):
            result = prepare(*args, **kwargs)
            self.prepared.append(result)
            return result

        self.enterContext(patch.object(native_editor.direct_preflight, "prepare", side_effect=record_prepared))

    def tearDown(self):
        app.dependency_overrides.pop(get_db, None)
        self.db.close()
        self.engine.dispose()

    def test_a_form_reads_the_database_a_handful_of_times(self):
        """On the hosted database every query is a network round trip. A form once made
        one per saved marketplace detail (about 60), which took eight seconds to open."""

        from sqlalchemy import event

        listing = {**self.listing, **{f"{market}_specifics": {f"Detail {n}": "Value" for n in range(12)}
                                      for market in ("poshmark", "mercari", "depop", "etsy", "ebay")}}
        rev = listing_persistence.save_revision(self.db, self.conv.id, listing, "test")
        queries = []
        listen = lambda *args: queries.append(args[2])  # noqa: E731
        event.listen(self.engine, "before_cursor_execute", listen)
        try:
            for market in ("poshmark", "mercari", "depop"):
                queries.clear()
                native_editor.read_form(self.db, self.conv.id, market, rev.id)
                # A handful of reads to build the snapshot, then the session is
                # released before marketplace network waits (not one query per detail).
                self.assertLessEqual(len(queries), 8, (market, queries))
        finally:
            event.remove(self.engine, "before_cursor_execute", listen)

    def test_forms_name_shared_catalogs_that_download_once(self):
        """A listing's form carries its own values. The marketplace's brand and category
        lists are the same for every listing, so the form names them and the client keeps them."""

        for market in ("mercari", "depop", "poshmark"):
            answer = self.client.get(f"{self.url}/{market}/form?revision_id={self.rev.id}")
            self.assertEqual(answer.status_code, 200, answer.text)
            self.assertLess(len(answer.content), 100_000, market)
            form = answer.json()
            named = [row for row in form["fields"] if "choice_list" in row]
            self.assertTrue(named, market)
            for row in named:
                ref = row.pop("choice_list")
                listed = self.client.get(f"/api/catalog/choice-lists/{ref['name']}?v={ref['version']}")
                self.assertEqual(listed.status_code, 200, listed.text)
                self.assertIn("immutable", listed.headers["cache-control"])
                row.update(listed.json())
            self.assertEqual(form, native_editor.read_form(self.db, self.conv.id, market, self.rev.id))
        self.assertEqual(self.client.get("/api/catalog/choice-lists/unknown?v=1").status_code, 404)

    def test_building_a_form_leaves_other_requests_answering(self):
        """The Mac's form read runs beside the app's other requests, not in front of them."""
        import asyncio
        import threading
        import time

        import httpx

        started = threading.Event()
        snapshot = native_editor.form_snapshot

        def slow(*args, **kwargs):
            started.set()
            time.sleep(1.5)  # a database or Chrome wait that does not yield
            return snapshot(*args, **kwargs)

        async def run():
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
                began = time.monotonic()
                form = asyncio.create_task(client.get(f"{self.url}/poshmark/form"))
                while not started.is_set() and not form.done():
                    await asyncio.sleep(0.01)
                self.assertFalse(form.done(), form.result().text if form.done() else "")
                health = await client.get("/api/health")
                return health, time.monotonic() - began, await form

        with patch.object(native_editor, "form_snapshot", new=slow):
            health, waited, form = asyncio.run(run())
        self.assertEqual(health.status_code, 200)
        self.assertLess(waited, 0.75)
        self.assertEqual(form.status_code, 200, form.text)

    def test_forms_open_for_a_draft_with_no_listing_yet(self):
        conv = ConversationRepo(self.db).create(title="Filled in by hand")
        url = f"/api/conversations/{conv.id}/native-marketplaces"
        for marketplace in ("poshmark", "depop", "mercari", "ebay"):
            with self.subTest(marketplace=marketplace):
                answer = self.client.get(f"{url}/{marketplace}/form")
                self.assertEqual(answer.status_code, 200, answer.text)
                self.assertTrue(answer.json()["fields"])
        self.assertIsNone(ListingRepo(self.db).get_current(conv.id))
        self.assertEqual(JobRepo(self.db).list_by_conversation(conv.id), [])
        self.bridge.assert_not_called()

    def test_form_read_uses_posting_snapshot_and_does_not_save_or_launch(self):
        self.conv.notes = merge_notes(self.conv.notes, {"cog": "3.65", "packageDimensions": "13x10x3", "sku": "SKU1"})
        self.db.commit()
        before = copy.deepcopy(self.rev.listing_json)
        answer = self.client.get(f"{self.url}/poshmark/form?revision_id={self.rev.id}")
        self.assertEqual(answer.status_code, 200, answer.text)
        payload = {"listing": self.prepared[-1]}
        self.bridge.assert_not_called()
        self.assertEqual(payload["listing"]["cost"], 3.65)
        self.assertEqual(payload["listing"]["package_dimensions_in"], "13x10x3")
        self.assertEqual(payload["listing"]["sku"], "SKU1")
        self.assertNotIn("confirm", payload)
        self.assertEqual(ListingRepo(self.db).get_current(self.conv.id).current_revision_id, self.rev.id)
        self.assertEqual(ListingRepo(self.db).get_revision(self.rev.id).listing_json, before)
        self.assertEqual(JobRepo(self.db).list_by_conversation(self.conv.id), [])

    def test_stale_revision_and_disconnected_chrome_do_not_fall_back_to_vendoo(self):
        stale = self.client.get(f"{self.url}/poshmark/form?revision_id=old")
        self.assertEqual(stale.status_code, 409)
        self.bridge.assert_not_called()
        with patch("anteroom.services.extension_connection.extension_manager", SimpleNamespace(connected=False)):
            answer = self.client.get(f"{self.url}/mercari/form")
        self.assertEqual(answer.status_code, 200)
        self.assertTrue(answer.json()["known"])
        self.bridge.assert_not_called()

    def test_fresh_mercari_form_and_generation_choices_work_with_chrome_closed(self):
        import asyncio
        from anteroom.services.native_field_fill import load_forms

        with patch("anteroom.services.extension_connection.extension_manager", SimpleNamespace(connected=False)):
            answer = self.client.get(f"{self.url}/mercari/form")
            generation_forms = asyncio.run(load_forms(self.conv.id, {"mercari"}))
        self.assertEqual(answer.status_code, 200, answer.text)
        fields = {row["path"]: row for row in self.with_choice_lists(answer.json())["fields"]}
        self.assertIn("Nike", fields["mercari_specifics.brand"]["options"])
        self.assertIn("Women > Maternity > Sweaters", fields["direct_category_ids.mercari"]["options"])
        self.assertIn("mercari", generation_forms)
        self.assertEqual(JobRepo(self.db).list_by_conversation(self.conv.id), [])
        self.bridge.assert_not_called()

    def test_native_choices_survive_form_save_and_posting_preparation(self):
        submitted = {**self.listing, "poshmark_specifics": {"sizeSetId": "native-group", "nativeSizeId": "XL", "smartSell": {"enabled": False}},
                     "depop_specifics": {"nativeSizeId": "123", "attributes": {"bottom-fit": ["straight"]}},
                     "mercari_specifics": {"nativeSizeId": "168"}}
        answer = self.client.put(f"/api/conversations/{self.conv.id}/listing", json={"expected_revision_id": ConversationRepo(self.db).current_revision_id(self.conv.id) or "", "listing": submitted})
        self.assertEqual(answer.status_code, 200, answer.text)
        self.client.get(f"{self.url}/poshmark/form")
        snapshot = self.prepared[-1]
        self.assertEqual(snapshot["poshmark_specifics"]["nativeSizeId"], "XL")
        self.assertEqual(snapshot["poshmark_specifics"]["sizeSetId"], "native-group")
        self.assertIs(snapshot["poshmark_specifics"]["smartSell"]["enabled"], False)
        self.assertEqual(snapshot["depop_specifics"]["attributes"], {"bottom-fit": ["straight"]})
        self.assertEqual(snapshot["depop_specifics"]["nativeSizeId"], "123")
        self.assertEqual(snapshot["mercari_specifics"]["nativeSizeId"], "168")










    def test_direct_depop_attribute_edits_survive_generated_style_padding(self):
        self.bridge.return_value = {"ok": True, "form": {"marketplace": "depop", "native": True, "fields": []}}
        submitted = {**self.listing, "depop_specifics": {
            "style": ["cute"], "age": [], "source": [],
        }}
        answer = self.client.put(f"/api/conversations/{self.conv.id}/listing", json={"expected_revision_id": ConversationRepo(self.db).current_revision_id(self.conv.id) or "", "listing": submitted})
        self.assertEqual(answer.status_code, 200, answer.text)
        response = self.client.get(f"{self.url}/depop/form")
        self.assertEqual(response.status_code, 200, response.text)
        fields = {row["path"]: row for row in response.json()["fields"]}
        self.assertEqual(fields["depop_specifics.style"]["value"], ["cute"])
        self.assertEqual(fields["depop_specifics.age"]["value"], [])
        self.assertEqual(fields["depop_specifics.source"]["value"], [])
        self.bridge.assert_not_called()

    def test_seller_original_price_survives_snapshot_defaults(self):
        submitted = {**self.listing, "poshmark_specifics": {"originalPrice": 55}}
        response = self.client.put(f"/api/conversations/{self.conv.id}/listing", json={"expected_revision_id": ConversationRepo(self.db).current_revision_id(self.conv.id) or "", "listing": submitted})
        self.assertEqual(response.status_code, 200, response.text)
        self.client.get(f"{self.url}/poshmark/form")
        self.assertEqual(self.prepared[-1]["poshmark_specifics"]["originalPrice"], 55)

    def test_clearing_existing_depop_age_and_source_persists(self):
        previous = {**self.listing, "depop_specifics": {"style": ["Casual", "Retro", "Minimalist"], "age": "Modern", "source": "Preloved"}}
        listing_persistence.save_revision(self.db, self.conv.id, previous, "test")
        submitted = {**previous, "quantity": 3, "depop_specifics": {"style": ["casual", "retro"], "age": [], "source": []}}
        response = self.client.put(f"/api/conversations/{self.conv.id}/listing", json={"expected_revision_id": ConversationRepo(self.db).current_revision_id(self.conv.id) or "", "listing": submitted})
        self.assertEqual(response.status_code, 200, response.text)
        revision = ListingRepo(self.db).get_revision(ListingRepo(self.db).get_current(self.conv.id).current_revision_id)
        self.assertEqual(revision.listing_json["depop_specifics"]["age"], [])
        saved = self.client.get(f"/api/conversations/{self.conv.id}/listing").json()["listing"]
        self.assertEqual(saved["depop_specifics"]["age"], [])
        self.assertEqual(saved["depop_specifics"]["source"], [])
        self.assertEqual(saved["quantity"], 3)


class NativeEbayFieldsTest(unittest.IsolatedAsyncioTestCase):
    async def test_promotion_choices_do_not_block_a_cold_form(self):
        import asyncio
        from anteroom.services import ebay_listing_promotion, saved_choices

        async def stalled(*_args):
            await asyncio.Event().wait()

        background = []
        with (
            patch("anteroom.services.marketplace_accounts.account_id", new=AsyncMock(return_value="test-seller")),
            saved_choices.preload_entries({"ebay-campaigns": None, "ebay-suggested-rate:123456789012": None}),
            patch.object(saved_choices, "on_this_loop", side_effect=background.append),
            patch.object(ebay_listing_promotion, "campaigns", side_effect=stalled),
            patch.object(ebay_listing_promotion, "suggested_rate", side_effect=stalled),
        ):
            rows = await asyncio.wait_for(native_editor._ebay_promotion_fields({
                "_promotion_listing_id": "123456789012",
            }), timeout=1)
        self.assertFalse(rows[0]["value"])
        self.assertEqual(len(background), 2)

    async def test_slab_evidence_reaches_native_condition_rows_and_submission(self):
        from anteroom.services.ebay_listings import _inventory_body, _listing_fields
        from anteroom.services.listing_generate import format_photo_analysis

        conditions = [{"id": "condition", "name": "Condition", "required": True, "multi": False, "mode": "selection",
                       "values": [{"id": "2750", "label": "Graded"}, {"id": "4000", "label": "Ungraded"}]}]
        for category, grader, grade, expected in (
            ("183454", "PSA", "9.5", ["27501", "27502", "27503"]),
            ("524", "PCGS", "MS-65", ["1", "3", "4", "5"]),
        ):
            with self.subTest(category=category):
                evidence = {"grader": grader, "grade": grade, "certification_number": "00123456"}
                analysis = format_photo_analysis({"slab_label": evidence})
                self.assertIn(f"professional grader: {grader} (source: slab label)", analysis)
                self.assertIn(f"grade: {grade} (source: slab label)", analysis)
                self.assertIn("certification number: 00123456 (source: slab label)", analysis)
                listing = {"direct_category_ids": {"ebay": category}, "title": "Collectible", "price": 25,
                           "description": "Professionally graded.", "weight_oz": 8,
                           "ebay_specifics": {"Professional Grader": grader, "Grade": grade,
                                              "Certification Number": "00123456"}}
                with patch.object(marketplace_schemas, "fields", new=AsyncMock(return_value=conditions)), \
                        patch.object(native_editor, "_ebay_choices", new=AsyncMock(return_value=[
                            native_editor.field("ebay_specifics.paymentPolicyId", "Payment", "", section="Pricing"),
                            native_editor.field("ebay_specifics.fulfillmentPolicyId", "Shipping", "", section="Shipping"),
                            native_editor.field("ebay_specifics.merchantLocationKey", "Location", "", section="Preferences"),
                            native_editor.field("ebay_specifics.returnPolicyId", "Returns", "", section="Preferences"),
                        ])), \
                        patch.object(native_editor, "_ebay_format_fields", new=AsyncMock(return_value=[])), \
                        patch.object(native_editor, "_ebay_variations_field", new=AsyncMock(return_value=[])):
                    form = await native_editor.ebay_form(listing)
                rows = {row["label"]: row for row in form["fields"] if row["section"] == "Condition"}
                self.assertEqual(rows["Item condition"]["value"], "2750")
                self.assertEqual(rows["Professional Grader"]["value"], grader)
                self.assertEqual(rows["Grade"]["value"], grade)
                self.assertEqual(rows["Certification Number"]["value"], "00123456")
                payload = _inventory_body(_listing_fields(listing, {}), {}, [], listing, {})
                self.assertEqual(payload["condition"], "LIKE_NEW")
                self.assertEqual([entry["name"] for entry in payload["conditionDescriptors"]], expected)
                self.assertEqual(payload["conditionDescriptors"][-1]["additionalInfo"], "00123456")

    async def test_category_search_keeps_the_breadcrumb_in_root_to_leaf_order(self):
        from anteroom.services.ebay_workspace import read

        client = SimpleNamespace(request=AsyncMock(return_value={"categorySuggestions": [{
            "category": {"categoryId": "15709", "categoryName": "Athletic Shoes"},
            "categoryTreeNodeAncestors": [{"categoryName": "Men’s Shoes"}, {"categoryName": "Men"}, {"categoryName": "Clothing"}],
        }]}))
        result = await read(client, "categories", query="mens sneakers")
        self.assertEqual(result["rows"][0]["subtitle"], "Clothing › Men › Men’s Shoes")
        self.assertEqual(result["rows"][0]["id"], "15709")

    async def test_ebay_form_follows_the_create_listing_page(self):
        """eBay's Create listing page for Men's Jeans (11483), read 2026-10-27, and its Taxonomy tiers on 9 clothing leaves."""
        def aspect(name, required=False, usage="OPTIONAL", mode="free_text", values=()):
            return {"id": name, "name": name, "required": required, "usage": usage, "mode": mode, "multi": False,
                    "max_values": None, "max_length": None, "values": [{"id": v, "label": v} for v in values]}
        rows = [
            {"id": "condition", "name": "Condition", "required": True, "multi": False, "mode": "selection",
             "values": [{"id": "3000", "label": "Pre-owned - Good"}]},
            aspect("Brand", True, "RECOMMENDED"), aspect("Size", True, "RECOMMENDED", values=("30", "32")),
            aspect("Type", usage="RECOMMENDED", mode="selection", values=("Jeans",)),
            aspect("Rise"), aspect("Personalize", mode="selection", values=("Yes", "No")), aspect("Season"),
            aspect("Personalization Instructions"), aspect("Department", True, "RECOMMENDED", "selection", ("Men",)),
        ]
        listing = {"direct_category_ids": {"ebay": "11483"}, "condition": "Good", "price": 30,
                   "ebay_specifics": {"returnPolicyId": "r2"}}
        from anteroom.services import ebay_listings
        profiles = {"payment": [{"id": "p1", "title": "eBay Payments"}],
                    "fulfillment": [{"id": "f1", "title": "Ground"}, {"id": "f2", "title": "Free"}],
                    "return": [{"id": "r1", "title": "No returns"}, {"id": "r2", "title": "30 days"}],
                    "locations": [{"id": "home", "title": "Home"}]}
        with patch.object(marketplace_schemas, "fields", new=AsyncMock(return_value=rows)), \
                patch.object(ebay_listings, "listing_profiles", new=AsyncMock(return_value=profiles)), \
                patch.object(native_editor, "_ebay_format_fields", new=AsyncMock(return_value=[
                    native_editor.field("ebay_specifics.listingFormat", "Format", "FIXED_PRICE")])), \
                patch.object(native_editor, "_ebay_variations_field", new=AsyncMock(return_value=[])):
            form = await native_editor.ebay_form(listing)
        sections = []
        for row in form["fields"]:
            if not sections or sections[-1][0] != row["section"]:
                sections.append((row["section"], []))
            sections[-1][1].append(row["label"])
        self.assertEqual(sections, [
            ("Photos & Video", [""]),
            ("Title", ["Item title", "Subtitle", "Custom label (SKU)"]),
            ("Item category", ["Category", "Second category"]),
            ("Store category", ["First category", "Second category"]),
            # Required, then recommended, then the rest, each in eBay's order; instructions follow Personalize.
            ("Item specifics: Required", ["Brand", "Size", "Department"]),
            ("Item specifics: Additional (optional)", ["Type", "Rise", "Personalize", "Personalization Instructions",
                                                       "Season", "UPC", "Custom item specific", "Custom detail"]),
            ("Condition", ["Item condition", "Condition description"]),
            ("Description", ["Item description"]),
            ("Pricing", ["Format", "Item price", "Quantity", "Payment policy", "Allow offers (optional)", "Minimum offer",
                         "Auto accept", "Schedule your listing", "Listing start time", "Sales tax", "Your cost",
                         "Quantity in lot", "Private listing"]),
            ("Shipping", ["Shipping policy", "Package weight (lbs.)", "Package weight (oz.)", "Package dimensions (in.)",
                          "Irregular package"]),
            ("Preferences", ["Item location", "Return policy"]),
            ("Charity", ["Charity", "Percentage"]),
            ("Promote your listing", ["Promoted Listings", "Select campaign", "Ad rate (%)"]),
        ])
        # What eBay's page keeps behind its buttons.
        self.assertEqual({(row["label"], row["reveal"]) for row in form["fields"] if row.get("reveal")}, {
            ("Subtitle", "See title options"), ("Custom label (SKU)", "See title options"), ("Rise", "Show more"),
            ("Personalize", "Show more"), ("Personalization Instructions", "Show more"), ("Season", "Show more"),
            ("UPC", "Show more"), ("Custom item specific", "Add custom item specific"),
            ("Custom detail", "Add custom item specific"),
            ("Your cost", "See pricing options"), ("Quantity in lot", "See pricing options"),
            ("Private listing", "See pricing options")})
        by_path = {row["path"]: row for row in form["fields"]}
        # The listing's own choice, else the account's only one; several and no choice: none picked.
        self.assertEqual(by_path["ebay_specifics.returnPolicyId"]["value"], "r2")
        self.assertEqual(by_path["ebay_specifics.paymentPolicyId"]["value"], "p1")
        self.assertEqual(by_path["ebay_specifics.fulfillmentPolicyId"]["value"], "")
        self.assertEqual(by_path["ebay_specifics.merchantLocationKey"]["option_values"], {"Home": "home"})
        fields = {row["label"]: row for row in form["fields"]}
        # eBay's page offers only its listed sizes, though Taxonomy calls Size free text.
        self.assertTrue(fields["Size"]["selection_only"])
        self.assertFalse(fields["Rise"]["selection_only"])
        self.assertEqual([row["label"] for row in form["fields"] if row.get("width") == "half"], [
            "Category", "Second category", "First category", "Second category", "Custom item specific", "Custom detail",
            "Minimum offer", "Auto accept", "Listing start time", "Your cost", "Quantity in lot", "Package dimensions (in.)",
            "Charity", "Percentage", "Select campaign", "Ad rate (%)"])
        # Weight in lbs. and oz. and the dimensions share one row, as on eBay's page.
        self.assertEqual([label for label, row in fields.items() if row.get("width") == "quarter"], [
            "Package weight (lbs.)", "Package weight (oz.)"])
        self.assertEqual(fields["Allow offers (optional)"]["help"],
                         "Interested buyers can send an offer for this item. You can accept, counter, or decline.")

    async def test_ebay_auction_rows_follow_the_page(self):
        from anteroom.services.ebay_client import EbayClient

        auction = {"FIXED_PRICE": ["GTC"], "AUCTION": ["DAYS_7"]}
        listing = {"direct_category_ids": {"ebay": "11483"}, "ebay_specifics": {"listingFormat": "AUCTION"}}
        with patch.object(EbayClient, "connect", new=AsyncMock()), \
                patch.object(marketplace_schemas, "ebay_listing_types", new=AsyncMock(return_value=auction)):
            rows = await native_editor._ebay_format_fields(listing, "11483", listing["ebay_specifics"])
        self.assertEqual([(row["label"], row.get("width")) for row in rows], [
            ("Format", None), ("Auction duration", None), ("Starting bid", "half"), ("Buy It Now (optional)", "half"),
            ("Reserve price (optional) — fees apply", "half")])
        self.assertEqual(rows[3]["help"], "Minimum: 30% more than starting bid")

    async def test_ebay_form_keeps_native_ids_limits_and_multiselects(self):
        rows = [{"id": "condition", "name": "Condition", "required": True, "multi": False, "mode": "selection",
                 "values": [{"id": "1000", "label": "New"}, {"id": "3000", "label": "Pre-owned"}]},
                {"id": "Season", "name": "Season", "required": False, "multi": True, "mode": "selection", "max_length": 65,
                 "usage": "RECOMMENDED", "values": [{"id": "Spring", "label": "Spring"}, {"id": "Summer", "label": "Summer"}]},
                {"id": "Theme", "name": "Theme", "required": False, "multi": False, "mode": "free_text", "usage": "OPTIONAL",
                 "values": []}]
        listing = {"direct_category_ids": {"ebay": "15687"}, "condition": "Good", "ebay_specifics": {"season": ["Spring", "Summer"]}}
        with patch.object(marketplace_schemas, "fields", new=AsyncMock(return_value=rows)):
            form = await native_editor.ebay_form(listing)
        fields = {row["path"]: row for row in form["fields"]}
        self.assertEqual(fields["ebay_specifics.Condition"]["value"], "3000")
        self.assertEqual(fields["ebay_specifics.Condition"]["option_values"]["New"], "1000")
        self.assertEqual(fields["ebay_specifics.Season"]["value"], ["Spring", "Summer"])
        self.assertTrue(fields["ebay_specifics.Season"]["multi"])
        self.assertEqual(fields["ebay_specifics.Season"]["max_length"], 65)
        self.assertTrue(fields["ebay_specifics.Season"]["category_specific"])
        self.assertNotIn("on_form", fields["ebay_specifics.Season"])
        self.assertNotIn("on_form", fields["ebay_specifics.Theme"])
        self.assertTrue(fields["ebay_specifics.Theme"]["category_specific"])
        self.assertNotIn("category_specific", fields["ebay_specifics.Condition"])
        self.assertEqual(fields["ebay_specifics.bestOffer.enabled"]["input_type"], "boolean")
        self.assertNotIn("locked", fields["ebay_specifics.conditionDescription"])
        self.assertEqual(fields["ebay_specifics.conditionDescription"]["max_length"], 1000)
        self.assertEqual(ebay_listings.ebay_condition({"ebay_specifics": {"condition": "1000"}}), "NEW")
        self.assertEqual(fields["sku"]["value"], "")
        # eBay's photo area comes first, as on its listing page.
        photos = form["fields"][0]
        self.assertEqual((photos["path"], photos["input_type"], photos["section"]), ("marketplace_photos.ebay", "photos", "Photos & Video"))
        self.assertTrue(photos["help"].startswith("You can add up to 24 photos and a 1-minute video."))

    async def test_ebay_form_reads_category_rules_and_policies_together(self):
        """The category schema, format rules and account policies are independent eBay reads."""
        import asyncio
        import contextlib

        in_flight = peak = 0
        all_started = asyncio.Event()

        def slow(value):
            async def read(*args, **kwargs):
                nonlocal in_flight, peak
                in_flight += 1
                peak = max(peak, in_flight)
                if in_flight == 3:
                    all_started.set()
                # Each read waits for the others instead of sleeping a fixed time: a read
                # that starts late (first-call imports on a busy runner) still overlaps.
                # Reads made one after another never reach three and time out here.
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(all_started.wait(), 1)
                in_flight -= 1
                return value
            return read

        listing = {"direct_category_ids": {"ebay": "15687"}, "condition": "Good"}
        empty = {"payment": [], "fulfillment": [], "return": [], "locations": []}
        with patch.object(marketplace_schemas, "fields", new=slow([])), \
                patch.object(ebay_listings, "listing_profiles", new=slow(empty)), \
                patch.object(native_editor, "_ebay_format_fields", new=slow([
                    native_editor.field("ebay_specifics.listingFormat", "Format", "FIXED_PRICE")])), \
                patch.object(native_editor, "_ebay_variations_field", new=AsyncMock(return_value=[])):
            form = await native_editor.ebay_form(listing)
        self.assertEqual(peak, 3)
        self.assertIn("ebay_specifics.paymentPolicyId", {row["path"] for row in form["fields"]})

    async def test_ebay_format_choices_come_from_ebays_category_rules(self):
        from anteroom.services.ebay_client import EbayClient

        rows = [{"id": "condition", "name": "Condition", "required": True, "multi": False, "mode": "selection", "values": []}]
        auction = {"FIXED_PRICE": ["GTC"], "AUCTION": ["DAYS_3", "DAYS_7"]}
        listing = {"direct_category_ids": {"ebay": "15687"}, "condition": "Good",
                   "ebay_specifics": {"listingFormat": "AUCTION", "auctionStartPrice": "9.99"}}
        from anteroom.services import ebay_listings
        profiles = AsyncMock(return_value={"payment": [], "fulfillment": [], "return": [], "locations": []})
        with patch.object(marketplace_schemas, "fields", new=AsyncMock(return_value=rows)), \
                patch.object(EbayClient, "connect", new=AsyncMock()), \
                patch.object(ebay_listings, "listing_profiles", new=profiles), \
                patch.object(marketplace_schemas, "ebay_listing_types", new=AsyncMock(return_value=auction)):
            form = await native_editor.ebay_form(listing)
            fixed = await native_editor.ebay_form({**listing, "ebay_specifics": {}})
        fields = {row["path"]: row for row in form["fields"]}
        self.assertEqual(fields["ebay_specifics.listingFormat"]["options"], ["Auction", "Buy It Now"])
        self.assertEqual(fields["ebay_specifics.listingFormat"]["option_values"], {"Buy It Now": "FIXED_PRICE", "Auction": "AUCTION"})
        self.assertEqual(fields["ebay_specifics.listingFormat"]["value"], "AUCTION")
        self.assertIn("ebay_specifics.auctionStartPrice", fields["ebay_specifics.listingFormat"]["clears"])
        self.assertEqual(fields["ebay_specifics.listingDuration"]["option_values"],
                         {"Good 'Til Cancelled": "GTC", "3 days": "DAYS_3", "7 days": "DAYS_7"})
        self.assertFalse(fields["ebay_specifics.listingDuration"].get("locked"))
        self.assertEqual(fields["ebay_specifics.listingDuration"]["value"], "DAYS_7")
        self.assertEqual(fields["ebay_specifics.auctionStartPrice"]["value"], "9.99")
        self.assertTrue(fields["ebay_specifics.auctionStartPrice"]["required"])
        self.assertIn("ebay_specifics.auctionBuyItNow", fields)
        self.assertIn("ebay_specifics.bestOffer.enabled", fields)
        fixed_fields = {row["path"]: row for row in fixed["fields"]}
        self.assertEqual(set(fields), set(fixed_fields))
        self.assertEqual(fixed_fields["ebay_specifics.listingFormat"]["value"], "FIXED_PRICE")
        self.assertEqual(fixed_fields["ebay_specifics.listingDuration"]["value"], "GTC")
        self.assertIn("ebay_specifics.auctionStartPrice", fixed_fields)
        self.assertFalse(fixed_fields["ebay_specifics.auctionStartPrice"]["required"])
        self.assertIn("ebay_specifics.bestOffer.enabled", fixed_fields)
        # No auction in the category: Auction is not offered.
        with patch.object(marketplace_schemas, "fields", new=AsyncMock(return_value=rows)), \
                patch.object(EbayClient, "connect", new=AsyncMock()), \
                patch.object(ebay_listings, "listing_profiles", new=profiles), \
                patch.object(marketplace_schemas, "ebay_listing_types", new=AsyncMock(return_value={"FIXED_PRICE": ["GTC"]})):
            plain = await native_editor.ebay_form({**listing, "ebay_specifics": {}})
        choice = next(row for row in plain["fields"] if row["path"] == "ebay_specifics.listingFormat")
        self.assertEqual(choice["options"], ["Buy It Now"])
        self.assertNotIn("help", choice)
        # eBay's page shows no duration for Buy It Now.
        self.assertNotIn("ebay_specifics.listingDuration", {row["path"] for row in plain["fields"]})

    async def test_a_generated_ebay_inventory_key_is_not_shown_as_the_sku(self):
        rows = [{"id": "condition", "name": "Condition", "required": True, "multi": False, "mode": "selection", "values": []}]
        with patch.object(marketplace_schemas, "fields", new=AsyncMock(return_value=rows)):
            generated = await native_editor.ebay_form({"direct_category_ids": {"ebay": "15687"}, "sku": "ar-abc123", "condition": "Good"})
            typed = await native_editor.ebay_form({"direct_category_ids": {"ebay": "15687"}, "sku": "HAT-1", "condition": "Good"})
        generated_sku = next(row for row in generated["fields"] if row["path"] == "sku")
        typed_sku = next(row for row in typed["fields"] if row["path"] == "sku")
        self.assertEqual(generated_sku["value"], "")
        self.assertEqual(typed_sku["value"], "HAT-1")

    async def test_ebay_size_and_department_are_editable_and_filled_from_general(self):
        rows = [
            {"id": "Size", "name": "Size", "required": True, "multi": False, "mode": "selection",
             "values": [{"id": "M", "label": "M"}, {"id": "L", "label": "L"}]},
            {"id": "Department", "name": "Department", "required": False, "multi": False, "mode": "free",
             "values": []},
        ]
        listing = {
            "direct_category_ids": {"ebay": "15687"},
            "title": "General title",
            "description": "General description",
            "condition": "Good",
            "ebay_specifics": {"title": "eBay title"},
        }
        with patch.object(marketplace_schemas, "fields", new=AsyncMock(return_value=rows)):
            form = await native_editor.ebay_form(listing)
        fields = {row["path"]: row for row in form["fields"]}
        for path in ("ebay_specifics.Size", "ebay_specifics.Department"):
            row = fields[path]
            self.assertFalse(row.get("locked"))
            self.assertNotIn("help", row)
        self.assertEqual(fields["ebay_specifics.title"]["value"], "eBay title")
        self.assertEqual(fields["ebay_specifics.description"]["value"], "General description")
        self.assertFalse(fields["ebay_specifics.title"].get("locked"))

    def test_ebay_size_follows_size_type_from_taxonomys_parent_constraints(self):
        size = {
            "name": "Size", "required": True, "multi": False, "mode": "selection", "max_length": None,
            "values": [
                {"id": "M", "label": "M", "constraints": [{
                    "applicableForLocalizedAspectName": "Size Type",
                    "applicableForLocalizedAspectValues": ["Regular"],
                }]},
                {"id": "M", "label": "M", "constraints": [{
                    "applicableForLocalizedAspectName": "Size Type",
                    "applicableForLocalizedAspectValues": ["Petites"],
                }]},
                {"id": "S", "label": "S", "constraints": [{
                    "applicableForLocalizedAspectName": "Size Type",
                    "applicableForLocalizedAspectValues": ["Regular"],
                }]},
            ],
        }
        size_type = {"name": "Size Type", "required": True, "multi": False, "mode": "selection", "max_length": None,
                     "values": [{"id": "Regular", "label": "Regular"}, {"id": "Petites", "label": "Petites"}]}
        stored = marketplace_schemas._ebay_field({
            "localizedAspectName": "Size", "aspectConstraint": {"aspectMode": "SELECTION_ONLY", "aspectRequired": True},
            "aspectValues": [{"localizedValue": "M", "valueConstraints": size["values"][0]["constraints"]},
                             {"localizedValue": "M", "valueConstraints": size["values"][1]["constraints"]}]})
        self.assertEqual(stored["values"][0]["constraints"], [{"parentName": "Size Type", "parentValues": ["Regular"]}])
        self.assertEqual(marketplace_schemas.constraints_by_label(stored["values"])["M"],
                         [{"parentName": "Size Type", "parentValues": ["Regular", "Petites"]}])
        matched, warnings = ebay_listings._match_aspects([size_type, size], {"Size": ["M"], "Size Type": ["Regular"]})
        self.assertEqual(matched["Size"], ["M"])
        self.assertEqual(matched["Size Type"], ["Regular"])
        listing = {"size": "S", "sizeType": "Petites", "ebay_specifics": {"size": "M", "sizeType": "Regular"}}
        aspects = ebay_listings.ebay_aspects(listing, {})
        self.assertEqual(aspects["Size"], ["M"])
        self.assertEqual(aspects["Size Type"], ["Regular"])
        matched, warnings = ebay_listings._match_aspects([size_type, size], {"Size": ["S"], "Size Type": ["Petites"]})
        self.assertEqual(matched["Size"], ["S"])
        self.assertIn("Choose Size for the selected parent aspects", warnings[0]["message"])

    def test_ebay_parent_constraints_are_preserved_as_advice(self):
        field = marketplace_schemas._ebay_field({"localizedAspectName": "Model", "aspectConstraint": {"aspectMode": "SELECTION_ONLY"},
            "aspectValues": [{"localizedValue": "Air Max", "valueConstraints": [{"parentName": "Brand", "parentValues": ["Nike"]}]},
                             {"localizedValue": "Gazelle", "valueConstraints": [{"parentName": "Brand", "parentValues": ["Adidas"]}]}]})
        self.assertEqual([v["label"] for v in marketplace_schemas.aspect_options(field, {"Brand": ["Nike"]})], ["Air Max"])
        matched, warnings = ebay_listings._match_aspects([field], {"Brand": ["Adidas"], "Model": ["Air Max"]})
        self.assertEqual(matched["Model"], ["Air Max"])
        self.assertIn("selected parent aspects", warnings[0]["message"])

    def test_an_explicitly_cleared_ebay_aspect_does_not_reappear_from_general_values(self):
        listing = {"brand": "Nike", "material": "Cotton", "ebay_specifics": {"brand": "", "material": []}}
        self.assertNotIn("Brand", ebay_listings.ebay_aspects(listing, {"overrides": {"brand": "Nike"}}))
        self.assertNotIn("Material", ebay_listings.ebay_aspects(listing, {}))
