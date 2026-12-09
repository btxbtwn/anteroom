"""The listing agent fills each marketplace's category fields from the form its tab shows."""

from __future__ import annotations

import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy.orm import sessionmaker

from worker_sessions import memory_engine, worker_sessions

from anteroom.services import listing_persistence
from anteroom.database import Base
from anteroom.repositories.queries import ConversationRepo, ListingRepo
from anteroom.services import native_field_fill
from anteroom.services.native_field_fill import fill_native_fields, fillable_rows, validated_values, write_value


def row(path, label, options, *, value=None, multi=False, max_values=None, option_values=None, **extra):
    return {"key": path, "path": path, "label": label, "value": [] if value is None and multi else (value or ""),
            "required": False, "multi": multi, "selection_only": True, "options": options,
            "option_values": option_values or {}, "max_values": max_values, **extra}


DEPOP = {"marketplace": "depop", "native": True, "known": True, "category_id": "menswear_jeans", "fields": [
    row("depop_specifics.description", "Description", []),
    row("price", "Item price", []),
    row("depop_specifics.attributes.bottom-fit", "Type", ["Ripped", "Faded", "Acid-washed"], multi=True, max_values=2,
        option_values={"Ripped": "ripped", "Faded": "faded", "Acid-washed": "acid-washed"}, category_specific=True),
    row("depop_specifics.attributes.bottom-style", "Fit", ["Slim", "Straight leg"], multi=True, max_values=2,
        option_values={"Slim": "slim", "Straight leg": "straight-leg"}, category_specific=True),
    row("depop_specifics.attributes.body-fit", "Body fit", ["Tall"], multi=True, max_values=2, value=["tall"],
        option_values={"Tall": "tall"}, category_specific=True),
    row("depop_specifics.brand", "Brand", ["Levi's", "Other"]),
    row("depop_specifics.parcelSize", "Package size", ["Medium"]),
    row("depop_specifics.age", "Age", ["Modern", "90s"], multi=True, max_values=1,
        option_values={"Modern": "modern", "90s": "90s"}),
]}
EBAY = {"marketplace": "ebay", "native": True, "known": True, "category_id": "11483", "fields": [
    row("ebay_specifics.Rise", "Rise", ["Low", "Mid", "High"], category_specific=True),
    row("ebay_specifics.Closure", "Closure", ["Button", "Zip"], category_specific=True),
    row("ebay_specifics.Brand", "Brand", ["Levi's"], category_specific=True),
]}


class FieldFillRulesTest(unittest.TestCase):
    def test_keeps_listing_policy_and_drops_copy_formulas(self):
        from anteroom.services.catalog_index import FIELD_FILL_SECTION_CHARS, field_fill_rules
        from anteroom.services.skill_formulas import core_listing_rules, etsy_when_made_rules

        query = "depop_specifics.size depop_specifics.attributes.body-fit Women > Skirts"
        rules = field_fill_rules(None, query)
        self.assertTrue(rules.startswith(core_listing_rules()))
        self.assertIn("Petite Size Normalization", rules)
        self.assertIn("Men's Bottoms Sizing", rules)
        self.assertNotIn("TITLE Formula", rules)
        self.assertNotIn(etsy_when_made_rules(), rules)
        retrieved = rules.partition("--- Additional listing rules ---")[2].strip()
        self.assertTrue(retrieved)
        self.assertLessEqual(len(retrieved), FIELD_FILL_SECTION_CHARS)
        self.assertIn(etsy_when_made_rules(), field_fill_rules(None, query, etsy=True))

    def test_ebay_fill_keeps_the_outer_shell_material_rule(self):
        from anteroom.services.catalog_index import field_fill_rules

        query = "ebay_specifics.category_specifics.Outer Shell Material Men > Coats & Jackets"
        rules = field_fill_rules(None, query, ebay=True)
        self.assertIn("### eBay Jackets and Coats: Required Outer Shell Material", rules)
        self.assertIn("Estimate the shell, not lining", rules)
        self.assertNotIn("### Etsy Digital Download Description Formula", rules)
        self.assertNotIn("### TITLE Formula", rules)
        self.assertNotIn("Required Outer Shell Material", field_fill_rules(None, "depop_specifics.size Women > Skirts"))

    def test_collar_style_is_read_from_the_collar_not_the_shirt_type(self):
        # #2311: point-collar and snap shirts got Collar Style "Button-Down"
        # because they are "button-down shirts" in the casual sense.
        from anteroom.services.catalog_index import field_fill_rules, relevant_skill_rules

        query = "ebay_specifics.Collar Style Men > Shirts > Casual Button-Down Shirts"
        for rules in (field_fill_rules(None, query, ebay=True), relevant_skill_rules(None, "western snap shirt")):
            self.assertIn("Collar Style: read it from the collar in the photos", rules)
            self.assertIn("never from the shirt type or title", rules)
            self.assertIn("buttons fasten the collar points", rules)


class FillableRowsTest(unittest.TestCase):
    def test_category_pass_uses_leaves_and_respects_saved_and_locked_choices(self):
        category = row("direct_category_ids.mercari", "Category", ["Women > Pants", "Women > Pants > Dress pants"],
                       value="1", option_values={"Women > Pants": "1", "Women > Pants > Dress pants": "2"})
        form = {"fields": [category]}
        choices = native_field_fill.category_rows(form, {})
        self.assertEqual(choices[0]["options"], ["Women > Pants > Dress pants"])
        self.assertEqual(native_field_fill.category_rows(form, {"seller_fields": ["direct_category_ids.mercari"]}), [])
        category["value"] = "2"
        self.assertEqual(native_field_fill.category_rows(form, {}), [])

    def test_only_empty_item_choices_the_seller_has_not_set(self):
        listing = {"seller_fields": ["depop_specifics.attributes.bottom-style"]}
        paths = [r["path"] for r in fillable_rows(DEPOP, "depop", listing)]
        # Filled (Body fit), locked (Fit), sale rows (price, package) and brand are left alone.
        self.assertEqual(paths, ["depop_specifics.attributes.bottom-fit", "depop_specifics.age"])

    def test_native_etsy_fill_skips_the_seller_locked_attribute_group(self):
        from anteroom.services.seller_overrides import lock_seller_edits

        sleeve = "etsy_specifics.category_specifics.Sleeve length"
        graphic = "etsy_specifics.category_specifics.Graphic"
        materials = "etsy_specifics.materials"
        form = {"fields": [
            row(sleeve, "Sleeve length", ["Short sleeve"], category_specific=True),
            row(graphic, "Graphic", ["Text"], category_specific=True),
            row(materials, "Materials", ["Cotton"]),
        ]}
        previous = {"etsy_specifics": {"category_specifics": {"Sleeve length": "Short sleeve"}}}
        edited = {"_native_forms": {}, "etsy_specifics": {"category_specifics": {"Sleeve length": ""}}}
        self.assertEqual([r["path"] for r in fillable_rows(form, "etsy", edited)], [sleeve, graphic, materials])
        lock_seller_edits(previous, edited)
        self.assertEqual([r["path"] for r in fillable_rows(form, "etsy", edited)], [materials])

    def test_locked_rows_are_skipped_but_large_catalogs_are_searchable(self):
        form = {"fields": [row("ebay_specifics.Color", "Color", [str(n) for n in range(400)]),
                           row("ebay_specifics.Style", "Style", ["Jeans"], locked=True),
                           row("ebay_specifics.donationPercent", "Percentage", ["10%", "100%"]),
                           row("ebay_specifics.Fit", "Fit", ["Slim"])]}
        self.assertEqual([r["path"] for r in fillable_rows(form, "ebay", {})], ["ebay_specifics.Color", "ebay_specifics.Fit"])

    def test_preserved_proof_must_match_current_evidence_value_and_choices(self):
        from anteroom.services import native_contract

        path = "ebay_specifics.Fit"
        form = {"fields": [row(path, "Fit", ["Slim"])]}
        listing = {native_contract.KEY: {}, "ebay_specifics": {"Fit": "Slim"},
                   native_contract.EVIDENCE_KEY: {path: {"value": "Slim", "quote": "Slim fit"}}}
        self.assertEqual(fillable_rows(form, "ebay", listing, evidence="Slim fit"), [])
        self.assertTrue(fillable_rows(form, "ebay", listing, evidence="Relaxed fit"))
        listing[native_contract.EVIDENCE_KEY][path]["value"] = "Relaxed"
        self.assertTrue(fillable_rows(form, "ebay", listing, evidence="Slim fit"))
        listing[native_contract.EVIDENCE_KEY][path]["value"] = "Slim"
        form["fields"][0]["options"] = ["Relaxed"]
        self.assertTrue(fillable_rows(form, "ebay", listing, evidence="Slim fit"))


class ValidatedValuesTest(unittest.TestCase):
    rows = {r["path"]: r for r in DEPOP["fields"] + EBAY["fields"]}

    def test_native_free_text_is_advertised_and_kept_only_with_evidence(self):
        path = "ebay_specifics.Style"
        free = row(path, "Style", ["Casual", "Vintage"], selection_only=False, required=True, max_length=30)
        selection = row("ebay_specifics.Fit", "Fit", ["Slim", "Regular"], selection_only=True)
        prompt = native_field_fill.forms_prompt({"ebay": [free, selection]}, {"ebay": {"category_id": "11483"}})
        self.assertIn("Style | required | free-text; custom text allowed", prompt)
        self.assertIn("max length 30", prompt)
        self.assertIn("Fit | optional | selection-only", prompt)
        evidence = "The tag says relaxed straight."
        reply = {"fields": {path: {"value": "Relaxed straight", "evidence": "relaxed straight"}}}
        self.assertEqual(validated_values(reply, {path: free}, evidence=evidence)[path][0], "Relaxed straight")
        self.assertEqual(validated_values(reply, {path: free}, evidence="No style evidence"), {})
        self.assertEqual(validated_values(reply, {path: {**free, "selection_only": True}}, evidence=evidence), {})
        self.assertEqual(validated_values(reply, {path: {**free, "max_length": 3}}, evidence=evidence), {})

    def test_keeps_listed_choices_as_their_ids_and_drops_the_rest(self):
        reply = {"fields": {
            "depop_specifics.attributes.bottom-fit": ["ripped", "Faded", "Bleached", "Acid-washed"],
            "depop_specifics.age": ["90s", "Modern"],
            "ebay_specifics.Rise": "mid",
            "ebay_specifics.Closure": "Velcro",
            "ebay_specifics.Unknown": "x",
        }}
        accepted = validated_values(reply, self.rows)
        self.assertEqual(accepted["depop_specifics.attributes.bottom-fit"], (["ripped", "faded"], ["Ripped", "Faded"]))
        self.assertEqual(accepted["depop_specifics.age"], (["90s"], ["90s"]))
        self.assertEqual(accepted["ebay_specifics.Rise"], ("Mid", ["Mid"]))
        self.assertNotIn("ebay_specifics.Closure", accepted)
        self.assertNotIn("ebay_specifics.Unknown", accepted)

    def test_quote_without_word_characters_or_shorter_than_three_is_rejected(self):
        evidence = "Wow!!! ab cd. Tag: XL, made in USA."
        for quote in ("!!!", "...", "ab", "a b", " ab ", "", None, 42):
            with self.subTest(quote=quote):
                self.assertIsNone(native_field_fill.evidence_span(quote, evidence))
        self.assertEqual(native_field_fill.evidence_span("Tag: XL", evidence), "Tag: XL")
        self.assertEqual(native_field_fill.evidence_span("made  in usa", evidence), "made in USA")
        # Words must stand side by side, not be pieced together from across the Evidence.
        self.assertIsNone(native_field_fill.evidence_span("Tag USA", evidence))
        self.assertIsNone(native_field_fill.evidence_span("made in Canada", evidence))
        rejected = {}
        reply = {"fields": {"ebay_specifics.Rise": {"value": "High", "evidence": "!!!"}}}
        self.assertEqual(validated_values(reply, self.rows, evidence=evidence, rejected=rejected), {})
        self.assertEqual(rejected, {"ebay_specifics.Rise": "quote not found in Evidence"})

    def test_curly_quotes_match_straight_ones_and_keep_the_evidence_spelling(self):
        evidence = "Tag reads \u201cLevi\u2019s Strauss\u201d."
        self.assertEqual(native_field_fill.evidence_span('"Levi\'s Strauss"', evidence), "\u201cLevi\u2019s Strauss\u201d")
        self.assertEqual(native_field_fill.evidence_span("levi's strauss", evidence), "Levi\u2019s Strauss")

    def test_multi_select_keeps_the_valid_choices_and_drops_invented_ones(self):
        path = "depop_specifics.attributes.bottom-fit"
        evidence = "Ripped knees, faded wash."
        quotes, rejected = {}, {}
        reply = {"fields": {path: {"value": ["Ripped", "Bleached"], "evidence": "ripped KNEES"}}}
        accepted = validated_values(reply, self.rows, evidence=evidence, quotes=quotes, rejected=rejected)
        self.assertEqual(accepted[path], (["ripped"], ["Ripped"]))
        self.assertEqual(quotes[path], "Ripped knees")
        self.assertEqual(rejected, {})
        # More than the field allows is still turned down as a whole.
        reply = {"fields": {path: {"value": ["Ripped", "Faded", "Acid-washed"], "evidence": "Ripped knees"}}}
        self.assertEqual(validated_values(reply, self.rows, evidence=evidence, rejected=rejected), {})
        self.assertEqual(rejected, {path: "too many choices"})
        reply = {"fields": {path: {"value": ["Bleached"], "evidence": "Ripped knees"}}}
        self.assertEqual(validated_values(reply, self.rows, evidence=evidence, rejected=rejected), {})
        self.assertEqual(rejected[path], "'Bleached' is not one of the choices")


class WriteValueTest(unittest.TestCase):
    def test_writes_like_the_editor(self):
        listing = {"ebay_specifics": {"rise": "Low"}, "depop_specifics": {"attributes": {"material": ["denim"]}}}
        write_value(listing, "ebay_specifics.Rise", "Mid")
        write_value(listing, "depop_specifics.attributes.bottom-fit", ["ripped"])
        self.assertEqual(listing["ebay_specifics"], {"Rise": "Mid"})
        self.assertEqual(listing["depop_specifics"]["attributes"], {"material": ["denim"], "bottom-fit": ["ripped"]})


class DepopTagFallbackTest(unittest.TestCase):
    def test_style_fallback_uses_the_best_ranked_styles_this_form_offers(self):
        # The top inferred styles (Retro, Streetwear, Casual) are not on this form;
        # a lower-ranked one that is must still fill it.
        style = row("depop_specifics.style", "Style", ["Indie", "Goth"], multi=True, max_values=3,
                    option_values={"Indie": "indie", "Goth": "goth"})
        listing = {"title": "Retro streetwear tee"}
        native_field_fill._keep_depop_tags(listing, {"depop_specifics.style": style})
        self.assertEqual(listing["depop_specifics"]["style"], ["indie"])


class FillNativeFieldsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = memory_engine()
        Base.metadata.create_all(self.engine)
        self.enterContext(worker_sessions(self.engine))
        self.db = sessionmaker(bind=self.engine)()
        self.conv = ConversationRepo(self.db).create(title="Jeans")
        self.repo = ListingRepo(self.db)
        listing_persistence.save_revision(self.repo.db, self.conv.id, {"title": "Levi's 505 jeans", "brand": "Levi's"}, source="model")

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _current(self):
        self.db.expire_all()
        saved = self.repo.get_current(self.conv.id)
        return self.repo.get_revision(saved.current_revision_id)

    def _strict(self, forms, **listing):
        from anteroom.services import native_contract

        listing = {"title": "Jeans", **listing}
        listing.setdefault("direct_category_ids", {market: str(form["category_id"]) for market, form in forms.items()})
        listing[native_contract.KEY] = native_contract.capture(listing, forms, list(forms))
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, "native_schema")

    def _notes(self, text):
        return [m.text for m in ConversationRepo(self.db).get_messages(self.conv.id) if text in m.text]

    async def test_quote_matches_ignoring_case_and_spacing_and_stores_the_evidence_span(self):
        from anteroom.services import native_contract

        path = "mercari_specifics.material"
        form = {"category_id": "12", "fields": [row(path, "Material", ["Cotton", "Wool"], required=True,
                                                    option_values={"Cotton": "cotton", "Wool": "wool"},
                                                    category_specific=True)]}
        self._strict({"mercari": form})
        evidence = "Tag reads 100% cotton."
        reply = json.dumps({"fields": {path: {"value": "Cotton", "evidence": "100%  COTTON"}}})
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"mercari": form})), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(return_value=reply)) as ask:
            saved = await fill_native_fields(self.conv.id, object(), evidence=evidence)
            self.assertEqual(saved["mercari_specifics"]["material"], "cotton")
            self.assertEqual(saved[native_contract.EVIDENCE_KEY][path], {"value": "cotton", "quote": "100% cotton"})
            self.assertEqual(ask.await_count, 1)
            # The stored span is the Evidence's own text, so the next fill sees the answer as proven.
            ask.reset_mock()
            await fill_native_fields(self.conv.id, object(), evidence=evidence)
            ask.assert_not_called()

    async def test_repair_prompt_reports_rejection_reasons(self):
        form = {"category_id": "11483", "fields": [
            row("ebay_specifics.Rise", "Rise", ["Low", "Mid", "High"], required=True, category_specific=True),
            row("ebay_specifics.Closure", "Closure", ["Button", "Zip"], required=True, category_specific=True)]}
        self._strict({"ebay": form})
        replies = [json.dumps({"fields": {
            "ebay_specifics.Rise": {"value": "Sky high", "evidence": "high rise"},
            "ebay_specifics.Closure": {"value": "Zip", "evidence": "zipper fly"}}}), '{"fields":{}}', '{"fields":{}}']
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": form})), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(side_effect=replies)) as ask:
            await fill_native_fields(self.conv.id, object(), evidence="Tag: high rise, zip fly")
        self.assertEqual(ask.await_count, 2)
        self.assertNotIn("rejected", ask.call_args_list[0].args[1][1]["content"])
        repair = ask.call_args_list[1].args[1][1]["content"]
        self.assertIn("Your previous answers were rejected:", repair)
        self.assertIn("ebay_specifics.Rise — 'Sky high' is not one of the choices", repair)
        self.assertIn("ebay_specifics.Closure — quote not found in Evidence", repair)
        self.assertIn("Fix them with a quote and an exact listed choice, or omit.", repair)

    async def test_repair_includes_rejected_optional_rows_but_not_omitted_ones(self):
        form = {"category_id": "11483", "fields": [
            row("ebay_specifics.Rise", "Rise", ["High"], required=True, category_specific=True),
            row("ebay_specifics.Closure", "Closure", ["Button", "Zip"], category_specific=True),
            row("ebay_specifics.Fit", "Fit", ["Slim"], category_specific=True)]}
        self._strict({"ebay": form})
        replies = [json.dumps({"fields": {"ebay_specifics.Closure": {"value": "Zip", "evidence": "zipper fly"}}}),
                   json.dumps({"fields": {"ebay_specifics.Closure": {"value": "Zip", "evidence": "zip fly"}}})]
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": form})), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(side_effect=replies)) as ask:
            saved = await fill_native_fields(self.conv.id, object(), evidence="Tag: zip fly")
        self.assertEqual(ask.await_count, 2)
        repair = ask.call_args_list[1].args[1][1]["content"]
        self.assertIn("- ebay_specifics.Rise |", repair)
        self.assertIn("- ebay_specifics.Closure |", repair)
        self.assertNotIn("- ebay_specifics.Fit |", repair)
        self.assertEqual(saved["ebay_specifics"]["Closure"], "Zip")

    async def test_prompt_shows_unverified_current_value(self):
        path = "mercari_specifics.material"
        form = {"category_id": "12", "fields": [row(path, "Material", ["Cotton", "Wool"], value="wool", required=True,
                                                    option_values={"Cotton": "cotton", "Wool": "wool"},
                                                    category_specific=True)]}
        self._strict({"mercari": form}, mercari_specifics={"material": "wool"})
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"mercari": form})), \
                patch("anteroom.services.listing_generate.collect_provider_text",
                      AsyncMock(return_value='{"fields":{}}')) as ask:
            saved = await fill_native_fields(self.conv.id, object(), evidence="Tag reads 100% cotton.")
        messages = ask.call_args_list[0].args[1]
        self.assertIn(f"- {path} | Material | required |", messages[1]["content"])
        self.assertIn("current: Wool (unverified)", messages[1]["content"])
        self.assertIn("confirm it only with a quote from Evidence", messages[0]["content"])
        # Unconfirmed, the earlier answer is still cleared.
        self.assertNotIn("material", saved["mercari_specifics"])

    async def test_large_dropdown_suggests_options_named_in_evidence(self):
        labels = [f"Player {n}" for n in range(5000)] + ["Tony Stewart", "Tony Stewart Racing"]
        form = {"category_id": "12", "fields": [
            row("ebay_specifics.Player", "Player", labels, required=True,
                option_values={label: str(i) for i, label in enumerate(labels)}, category_specific=True)]}
        self._strict({"ebay": form}, title="Racing tank")
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": form})), \
                patch("anteroom.services.listing_generate.collect_provider_text",
                      AsyncMock(return_value='{"fields":{}}')) as ask:
            await fill_native_fields(self.conv.id, object(), evidence="Graphic reads Tony Stewart.", markets={"ebay"})
        prompt = ask.call_args_list[0].args[1][1]["content"]
        line = next(line for line in prompt.splitlines() if line.startswith("- ebay_specifics.Player |"))
        self.assertIn('"options_lookup"', line)
        self.assertIn("text matches to look up first (not evidence): Tony Stewart", line)
        self.assertNotIn("Player 4999", prompt)
        self.assertEqual(native_field_fill.suggested_options(labels, "", {"title": "Levi's 505 jeans"}), [])
        self.assertIn("not evidence", ask.call_args_list[0].args[1][0]["content"])

    async def test_one_marketplace_failure_saves_the_others_and_keeps_its_rows(self):
        from anteroom.services import native_contract

        ebay = {"category_id": "11483", "fields": [row("ebay_specifics.Rise", "Rise", ["High"], required=True,
                                                       category_specific=True)]}
        mercari = {"category_id": "12", "fields": [row("mercari_specifics.material", "Material", ["Cotton"],
                                                       required=True, category_specific=True)]}
        self._strict({"ebay": ebay, "mercari": mercari}, ebay_specifics={"Rise": "High"})

        async def ask(_provider, messages, **_kwargs):
            if "### eBay" in messages[1]["content"]:
                raise RuntimeError("ChatGPT HTTP 503")
            return json.dumps({"fields": {"mercari_specifics.material": {"value": "Cotton", "evidence": "cotton"}}})

        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": ebay, "mercari": mercari})), \
                patch("anteroom.services.listing_generate.collect_provider_text", ask):
            saved = await fill_native_fields(self.conv.id, object(), evidence="100% cotton, high rise")
        self.assertEqual(saved["mercari_specifics"]["material"], "Cotton")
        self.assertEqual(saved["ebay_specifics"]["Rise"], "High")
        self.assertNotIn("ebay_specifics.Rise", saved.get(native_contract.EVIDENCE_KEY) or {})
        notes = self._notes("Could not fill")
        self.assertEqual(len(notes), 1)
        self.assertIn("Could not fill marketplace category fields for eBay.", notes[0])
        self.assertNotIn("Mercari", notes[0])

    async def test_each_marketplace_gets_its_own_lookup_budget(self):
        ebay = {"category_id": "11483", "fields": [row("ebay_specifics.Rise", "Rise", ["High"], required=True,
                                                       category_specific=True)]}
        mercari = {"category_id": "12", "fields": [row("mercari_specifics.material", "Material", ["Cotton"],
                                                       required=True, category_specific=True)]}
        self._strict({"ebay": ebay, "mercari": mercari})
        catalogs = {}

        async def ask(_provider, messages, *, option_catalog, **_kwargs):
            market = "ebay" if "### eBay" in messages[1]["content"] else "mercari"
            catalogs[market] = option_catalog
            return '{"fields":{}}'

        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": ebay, "mercari": mercari})), \
                patch("anteroom.services.listing_generate.collect_provider_text", ask):
            await fill_native_fields(self.conv.id, object(), evidence="No details")
        self.assertEqual(set(catalogs), {"ebay", "mercari"})
        self.assertIsNot(catalogs["ebay"], catalogs["mercari"])
        self.assertEqual({market for market, _path in catalogs["ebay"].rows}, {"ebay"})
        self.assertEqual({market for market, _path in catalogs["mercari"].rows}, {"mercari"})

    async def test_unreadable_replies_post_one_note(self):
        ebay = {"category_id": "11483", "fields": [row("ebay_specifics.Rise", "Rise", ["High"], required=True,
                                                       category_specific=True)]}
        mercari = {"category_id": "12", "fields": [row("mercari_specifics.material", "Material", ["Cotton"],
                                                       required=True, category_specific=True)]}
        depop = {"category_id": "menswear_jeans", "fields": [row("depop_specifics.attributes.fit", "Fit", ["Slim"],
                                                                 required=True, category_specific=True)]}
        forms = {"ebay": ebay, "mercari": mercari, "depop": depop}
        self._strict(forms)
        before = self._current().id
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value=forms)), \
                patch("anteroom.services.listing_generate.collect_provider_text",
                      AsyncMock(return_value="Sandbox reply")) as ask:
            await fill_native_fields(self.conv.id, object(), evidence="Slim cotton jeans, high rise")
        # One corrective attempt per marketplace, then a single note for all of them.
        self.assertEqual(ask.await_count, 6)
        self.assertEqual(self._current().id, before)
        notes = self._notes("unreadable")
        self.assertEqual(notes, ["The agent returned an unreadable marketplace field response for eBay, Mercari, "
                                 "Depop. Your saved listing is unchanged. Ask chat to fill the remaining fields, "
                                 "or review them in each marketplace tab."])

    async def test_photo_change_between_category_and_field_passes_rejects_stale_answers(self):
        from anteroom.services.listing_generate import photo_fingerprint

        photos = photo_fingerprint([])
        category = row("direct_category_ids.etsy", "Category", ["Clothing"], value="482",
                       option_values={"Clothing": "482"})
        path = "etsy_specifics.materials"
        form = {"fields": [category, row(path, "Materials", ["Cotton"])]}
        loads = 0

        async def load_forms(*_args):
            nonlocal loads
            loads += 1
            if loads == 1:
                ConversationRepo(self.db).insert_photo(self.conv.id, "new.jpg", "new.jpg", "image/jpeg", 1)
                self.db.commit()
            return {"etsy": form}

        ask = AsyncMock(return_value=json.dumps({"fields": {path: "Cotton"}}))
        with patch.object(native_field_fill, "load_forms", load_forms), \
                patch("anteroom.services.listing_generate.collect_provider_text", ask), \
                patch("anteroom.services.listing_provider.get_listing_provider", return_value=object()), \
                patch.object(native_field_fill, "_category_fill_evidence", return_value=(photos, "cotton")) as read_evidence:
            await native_field_fill._fill_after_category(self.conv.id, {"etsy"})
            ask.assert_not_awaited()
            self.assertNotIn("etsy_specifics", self._current().listing_json)
            read_evidence.return_value = (photo_fingerprint(ConversationRepo(self.db).get_photos(self.conv.id)),
                                          "cotton")
            await native_field_fill._fill_after_category(self.conv.id, {"etsy"})
            self.assertEqual(self._current().listing_json["etsy_specifics"], {"materials": "Cotton"})

    async def test_recording_a_changed_etsy_form_keeps_seller_locked_answers(self):
        listing = {"title": "Tee", "seller_fields": ["etsy_specifics.category_specifics"],
                   "etsy_specifics": {"category_specifics": {"Sleeve length": "", "Neckline": "Boat"}}}
        listing_persistence.save_revision(self.db, self.conv.id, listing, source="native_schema")
        form = {"fields": [row("etsy_specifics.category_specifics.Neckline", "Neckline", ["Crew"])]}
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"etsy": form})):
            await native_field_fill.record_forms(self.conv.id, {"etsy"})
        self.assertEqual(self._current().listing_json["etsy_specifics"], listing["etsy_specifics"])

    async def test_finishing_reuses_the_form_it_just_recorded(self):
        from anteroom.services import native_contract

        form = {"category_id": "12", "fields": [
            row("ebay_specifics.Rise", "Rise", ["High"], required=True)]}
        listing = {"title": "Jeans", "direct_category_ids": {"ebay": "12"}}
        listing[native_contract.KEY] = native_contract.capture(listing, {"ebay": form}, ["ebay"])
        listing_persistence.save_revision(self.db, self.conv.id, listing, "native_schema")
        reply = json.dumps({"fields": {"ebay_specifics.Rise": {"value": "High", "evidence": "high rise"}}})
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": form})) as load, \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(return_value=reply)):
            saved = await fill_native_fields(self.conv.id, object(), evidence="Tag: high rise", markets={"ebay"})
        self.assertEqual(saved["ebay_specifics"]["Rise"], "High")
        self.assertEqual(native_contract.gaps(saved, "ebay"), [])
        # The saved form's controlling inputs already match, so no reload is needed.
        self.assertEqual(load.await_count, 0)

    async def test_finishing_reloads_only_stale_markets(self):
        from anteroom.services import native_contract

        ebay_form = {"category_id": "12", "page_labels": True, "fields": [
            row("ebay_specifics.Rise", "Rise", ["High"], required=True)]}
        old_depop = {"category_id": "menswear_jeans", "page_labels": True, "fields": [
            row("depop_specifics.age", "Age", ["90s"], required=True)]}
        new_depop = {"category_id": "menswear_trousers", "page_labels": True, "fields": [
            row("depop_specifics.age", "Age", ["Modern"], required=True)]}
        listing = {"title": "Pants", "direct_category_ids": {"ebay": "12", "depop": "menswear_jeans"}}
        listing[native_contract.KEY] = native_contract.capture(
            listing, {"ebay": ebay_form, "depop": old_depop}, ("ebay", "depop"))
        # Only Depop's category changed after capture; eBay's form is still fresh.
        listing["direct_category_ids"]["depop"] = "menswear_trousers"
        listing_persistence.save_revision(self.db, self.conv.id, listing, "native_schema")
        reply = json.dumps({"fields": {
            "ebay_specifics.Rise": {"value": "High", "evidence": "high rise"},
            "depop_specifics.age": {"value": "Modern", "evidence": "modern pants"},
        }})
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"depop": new_depop})) as load, \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(return_value=reply)):
            saved = await fill_native_fields(self.conv.id, object(), evidence="Tag: high rise modern pants",
                                             markets={"ebay", "depop"})
        self.assertEqual(saved["ebay_specifics"]["Rise"], "High")
        self.assertEqual(saved["depop_specifics"]["age"], "Modern")
        self.assertEqual(load.await_count, 2)
        self.assertTrue(all(call.args[1] == {"depop"} for call in load.call_args_list))

    async def test_finishing_final_refresh_records_recovered_unavailable_market(self):
        from anteroom.services import native_contract

        ebay_form = {"category_id": "12", "page_labels": True, "fields": [
            row("ebay_specifics.Rise", "Rise", ["High"], required=True)]}
        listing = {"title": "Jeans", "direct_category_ids": {"ebay": "12"}}
        listing[native_contract.KEY] = {"ebay": {"unavailable": True}}
        listing_persistence.save_revision(self.db, self.conv.id, listing, "native_schema")
        reply = json.dumps({"fields": {"ebay_specifics.Rise": {"value": "High", "evidence": "high rise"}}})
        # Category check and post-category capture fail transiently; field fill recovers and records the contract.
        load = AsyncMock(side_effect=[{}, {}, {"ebay": ebay_form}])
        with patch.object(native_field_fill, "load_forms", load), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(return_value=reply)):
            saved = await fill_native_fields(self.conv.id, object(), evidence="Tag: high rise", markets={"ebay"})
        persisted = self._current().listing_json
        self.assertEqual(saved["ebay_specifics"]["Rise"], "High")
        self.assertEqual(persisted["ebay_specifics"]["Rise"], "High")
        self.assertFalse(persisted[native_contract.KEY]["ebay"].get("unavailable"))
        self.assertEqual(native_contract.gaps(persisted, "ebay"), [])
        self.assertEqual(load.await_count, 3)

    async def test_finishing_final_refresh_retries_still_unavailable_market(self):
        from anteroom.services import native_contract

        ebay_form = {"category_id": "12", "page_labels": True, "fields": [
            row("ebay_specifics.Rise", "Rise", ["High"], required=True)]}
        listing = {"title": "Jeans", "direct_category_ids": {"ebay": "12"}}
        listing[native_contract.KEY] = {"ebay": {"unavailable": True}}
        listing_persistence.save_revision(self.db, self.conv.id, listing, "native_schema")
        # Unavailable through category check, post-category capture, and field fill; recovers at final refresh.
        load = AsyncMock(side_effect=[{}, {}, {}, {"ebay": ebay_form}])
        with patch.object(native_field_fill, "load_forms", load), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(return_value='{"fields":{}}')):
            await fill_native_fields(self.conv.id, object(), evidence="Tag: high rise", markets={"ebay"})
        persisted = self._current().listing_json
        self.assertFalse(persisted[native_contract.KEY]["ebay"].get("unavailable"))
        self.assertEqual(load.await_count, 4)

    async def test_changed_category_does_not_reuse_previous_choices(self):
        from anteroom.services import native_contract

        old_form = {"category_id": "12", "fields": [
            row("ebay_specifics.Size", "Size", ["S"], required=True)]}
        listing = {"title": "Jeans", "direct_category_ids": {"ebay": "12"}}
        listing[native_contract.KEY] = native_contract.capture(listing, {"ebay": old_form}, ["ebay"])
        listing["direct_category_ids"]["ebay"] = "13"
        listing_persistence.save_revision(self.db, self.conv.id, listing, "native_schema")
        new_form = {"category_id": "13", "fields": [
            row("ebay_specifics.Size", "Size", ["M"], required=True)]}
        reply = json.dumps({"fields": {"ebay_specifics.Size": {"value": "M", "evidence": "size M"}}})
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": new_form})) as load, \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(return_value=reply)) as ask:
            saved = await native_field_fill._fill_native_fields(self.conv.id, object(), evidence="Tag: size M", markets={"ebay"}, categories=False)
        load.assert_awaited_once_with(self.conv.id, {"ebay"})
        self.assertIn("choices: M", ask.call_args.args[1][1]["content"])
        self.assertNotIn("choices: S", ask.call_args.args[1][1]["content"])
        self.assertEqual(saved["ebay_specifics"]["Size"], "M")

    async def test_category_edit_after_recording_forms_stops_stale_fill(self):
        from anteroom.services import native_contract

        form = {"category_id": "12", "fields": [
            row("ebay_specifics.Size", "Size", ["S"], required=True)]}
        listing = {"title": "Jeans", "direct_category_ids": {"ebay": "12"},
                   native_contract.KEY: {"ebay": {"unavailable": True}}}
        listing_persistence.save_revision(self.db, self.conv.id, listing, "native_schema")
        original = native_field_fill._record_forms

        def record_then_edit(db, *args):
            recorded = original(db, *args)
            current = native_field_fill._current_listing(db, self.conv.id)
            edited = native_contract.copy_listing(current)
            edited["direct_category_ids"]["ebay"] = "13"
            listing_persistence.save_revision(db, self.conv.id, edited, "user_form")
            return recorded

        reply = json.dumps({"fields": {"ebay_specifics.Size": {"value": "S", "evidence": "size S"}}})
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": form})), \
                patch.object(native_field_fill, "_record_forms", side_effect=record_then_edit), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(return_value=reply)) as ask:
            saved = await native_field_fill._fill_native_fields(
                self.conv.id, object(), evidence="Tag: size S", markets={"ebay"}, categories=False)
        self.assertIsNone(saved)
        ask.assert_not_awaited()
        current = self._current().listing_json
        self.assertEqual(current["direct_category_ids"]["ebay"], "13")
        self.assertFalse(current.get("ebay_specifics", {}).get("Size"))

    async def test_required_gap_gets_a_focused_evidence_checked_repair(self):
        from anteroom.services import native_contract

        form = {"category_id": "11483", "fields": [
            row("ebay_specifics.Style", "Style", ["Casual"], required=True, selection_only=False),
            row("ebay_specifics.Model", "Model", [], selection_only=False),
        ]}
        listing = {"title": "Jeans", "direct_category_ids": {"ebay": "11483"}}
        listing[native_contract.KEY] = native_contract.capture(listing, {"ebay": form}, ["ebay"])
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, "native_schema")
        replies = ['{"fields":{}}', json.dumps({"fields": {"ebay_specifics.Style": {
            "value": "Relaxed straight", "evidence": "Sawyer relaxed straight"}}})]
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": form})), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(side_effect=replies)) as ask:
            saved = await fill_native_fields(self.conv.id, object(), evidence="Tag: Sawyer relaxed straight")
        self.assertEqual(ask.await_count, 2)
        repair_prompt = ask.call_args_list[1].args[1][1]["content"]
        self.assertIn("Style | required | free-text", repair_prompt)
        self.assertNotIn("ebay_specifics.Model |", repair_prompt)
        self.assertEqual(saved["ebay_specifics"]["Style"], "Relaxed straight")
        self.assertEqual(native_contract.gaps(saved, "ebay"), [])

    async def test_required_repair_is_bounded_and_never_fabricates_unknown_answers(self):
        from anteroom.services import native_contract

        form = {"category_id": "11483", "fields": [
            row("ebay_specifics.Style", "Style", ["Casual"], required=True, selection_only=False)]}
        listing = {"title": "Jeans", "direct_category_ids": {"ebay": "11483"}, "ebay_specifics": {"Style": ""}}
        listing[native_contract.KEY] = native_contract.capture(listing, {"ebay": form}, ["ebay"])
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, "native_schema")
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": form})), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(return_value='{"fields":{}}')) as ask:
            saved = await fill_native_fields(self.conv.id, object(), evidence="No style evidence")
        # One full pass and one focused repair. A second repair would resend the
        # same fields, evidence and choices, so it only adds wait time.
        self.assertEqual(ask.await_count, 2)
        self.assertTrue(any(gap["field"] == "ebay_specifics.Style" for gap in native_contract.gaps(saved, "ebay")))

    async def test_partial_repair_does_not_ask_again_for_the_rest(self):
        from anteroom.services import native_contract

        form = {"category_id": "11483", "fields": [
            row("ebay_specifics.Style", "Style", ["Casual"], required=True, selection_only=False),
            row("ebay_specifics.Rise", "Rise", ["High"], required=True)]}
        listing = {"title": "Jeans", "direct_category_ids": {"ebay": "11483"}}
        listing[native_contract.KEY] = native_contract.capture(listing, {"ebay": form}, ["ebay"])
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, "native_schema")
        evidence = "Tag: Sawyer relaxed straight"
        replies = ['{"fields":{}}', json.dumps({"fields": {"ebay_specifics.Style": {
            "value": "Relaxed straight", "evidence": "Sawyer relaxed straight"}}}), '{"fields":{}}']
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": form})), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(side_effect=replies)) as ask:
            saved = await fill_native_fields(self.conv.id, object(), evidence=evidence)
        self.assertEqual(ask.await_count, 2)
        self.assertEqual(saved["ebay_specifics"]["Style"], "Relaxed straight")
        self.assertTrue(any(gap["field"] == "ebay_specifics.Rise" for gap in native_contract.gaps(saved, "ebay")))

    async def test_unproven_ebay_size_rows_still_follow_general_size(self):
        from anteroom.services import native_contract

        form = {"category_id": "15724", "fields": [
            row("ebay_specifics.Size Type", "Size Type", ["Regular", "Petites"], required=True, category_specific=True),
            row("ebay_specifics.Size", "Size", ["S", "M", "L"], required=True, category_specific=True)]}
        listing = {"title": "Tee", "size": "M", "sizeType": "Regular", "direct_category_ids": {"ebay": "15724"}}
        listing[native_contract.KEY] = native_contract.capture(listing, {"ebay": form}, ["ebay"])
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, "native_schema")
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": form})), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(return_value='{"fields":{}}')):
            saved = await fill_native_fields(self.conv.id, object(), evidence="Raglan tee", markets={"ebay"})
        # A guess the photos cannot prove is dropped, not stored as a blank
        # that would read as the seller clearing the row.
        self.assertNotIn("Size", saved.get("ebay_specifics") or {})
        self.assertNotIn("Size Type", saved.get("ebay_specifics") or {})
        self.assertEqual(native_contract.gaps(saved, "ebay"), [])

    async def test_large_dropdown_lookup_saves_native_id_and_evidence_end_to_end(self):
        from test_option_lookup import Provider
        from anteroom.services import native_contract

        labels = [f"Player {n}" for n in range(5000)] + ["Tony Stewart"]
        form = {"category_id": "12", "fields": [
            row("ebay_specifics.Player", "Player", labels, required=True,
                option_values={label: str(i) for i, label in enumerate(labels)}, category_specific=True)]}
        listing = {"title": "Racing tank", "direct_category_ids": {"ebay": "12"}}
        listing[native_contract.KEY] = native_contract.capture(listing, {"ebay": form}, ["ebay"])
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, "native_schema")
        evidence = "Graphic reads Tony Stewart."
        provider = Provider([
            json.dumps({"_option_search": [{"marketplace": "ebay", "field": "ebay_specifics.Player",
                                           "query": "Tony Stewart", "offset": 0}]}),
            json.dumps({"fields": {"ebay_specifics.Player": {"value": "5000", "evidence": evidence}}}),
        ])
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": form})):
            await fill_native_fields(self.conv.id, provider, evidence=evidence, markets={"ebay"})
        saved = self._current().listing_json
        self.assertEqual(saved["ebay_specifics"]["Player"], "5000")
        self.assertEqual(saved[native_contract.EVIDENCE_KEY]["ebay_specifics.Player"]["quote"], evidence)
        self.assertEqual(len(saved[native_contract.KEY]["ebay"]["fields"][0]["options"]), 5001)
        self.assertNotIn("Player 4999", provider.messages[0][1]["content"])
        self.assertEqual(len(provider.messages), 2)

    async def test_depop_refill_removes_obsolete_fields_and_keeps_evidence_with_native_answers(self):
        from anteroom.services import native_contract

        form = {"category_id": "womenswear_trousers", "page_labels": True, "fields": [
            row("depop_specifics.nativeSizeId", "Size", ["M"], required=True, option_values={"M": "103"}),
            row("depop_specifics.attributes.occasion", "Occasion", ["Work"], multi=True),
            row("depop_specifics.source", "Source", ["Preloved"], multi=True),
            row("depop_specifics.age", "Age", ["Modern"], multi=True),
            row("depop_specifics.style", "Style", ["Preppy"], multi=True),
        ]}
        listing = {"direct_category_ids": {"depop": "womenswear_trousers"},
                   "depop_specifics": {"occasion": ["Work"], "source": ["Preloved"],
                                       "age": ["Modern"], "style": ["Preppy"]}}
        listing[native_contract.KEY] = native_contract.capture(listing, {"depop": form}, ["depop"])
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, "native_schema")
        values = {"nativeSizeId": "103", "attributes.occasion": ["Work"],
                  "source": ["Preloved"], "age": ["Modern"], "style": ["Preppy"]}
        evidence = "Seller: size M, Work, Preloved, Modern, Preppy."
        reply = json.dumps({"fields": {f"depop_specifics.{key}": {"value": value, "evidence": evidence}
                                       for key, value in values.items()}})
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"depop": form})), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(return_value=reply)):
            await fill_native_fields(self.conv.id, object(), evidence=evidence, markets={"depop"})
        saved = self._current().listing_json
        self.assertNotIn("occasion", saved["depop_specifics"])
        self.assertEqual(saved["depop_specifics"]["nativeSizeId"], "103")
        self.assertEqual(saved["depop_specifics"]["attributes"]["occasion"], ["Work"])
        self.assertEqual(native_contract.gaps(saved, "depop"), [])

    async def test_an_earlier_guess_is_cleared_and_form_defaults_cannot_restore_it(self):
        from anteroom.services import native_contract

        form = {"category_id": "12", "fields": [row("mercari_specifics.material", "Material", ["Cotton", "Wool"],
            value="Wool", required=True, category_specific=True)]}
        listing = {"title": "Pants", "direct_category_ids": {"mercari": "12"},
                   "mercari_specifics": {"material": "Wool"}}
        listing[native_contract.KEY] = native_contract.capture(listing, {"mercari": form}, ["mercari"])
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, "native_schema")
        reply = json.dumps({"fields": {"mercari_specifics.material": {"value": "Wool", "evidence": "100% wool"}}})
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"mercari": form})), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(return_value=reply)):
            updated = await fill_native_fields(self.conv.id, object(), evidence="Tag reads 100% cotton.")
        self.assertNotIn("material", updated["mercari_specifics"])
        self.assertTrue(any(item["field"] == "mercari_specifics.material" for item in native_contract.gaps(updated, "mercari")))

    async def test_depop_age_keeps_its_modern_default_when_no_decade_is_shown(self):
        # Photos never show "Modern"; an evidence check must not leave Depop's Age blank.
        from anteroom.services import native_contract

        form = {"category_id": "womenswear_other-tops", "page_labels": True, "fields": [
            row("depop_specifics.age", "Age", ["Modern", "90s"], multi=True, max_values=1,
                option_values={"Modern": "modern", "90s": "90s"}),
            row("depop_specifics.source", "Source", ["Preloved", "Vintage"], multi=True, max_values=2,
                option_values={"Preloved": "preloved", "Vintage": "vintage"}),
        ]}
        listing = {"title": "Faux suede button-down shirt", "direct_category_ids": {"depop": "womenswear_other-tops"},
                   "depop_specifics": {"age": "Modern", "source": ["preloved"]}}
        listing[native_contract.KEY] = native_contract.capture(listing, {"depop": form}, ["depop"])
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, "native_schema")
        evidence = "Tag reads Crazy Horse. Preloved shirt."
        reply = json.dumps({"fields": {"depop_specifics.source": {"value": ["Preloved"], "evidence": "Preloved shirt"}}})
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"depop": form})), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(return_value=reply)):
            await fill_native_fields(self.conv.id, object(), evidence=evidence, markets={"depop"})
        saved = self._current().listing_json
        self.assertEqual(saved["depop_specifics"]["age"], ["modern"])
        self.assertEqual(saved["depop_specifics"]["source"], ["preloved"])

    async def test_depop_source_and_style_are_never_left_blank_by_the_evidence_check(self):
        # Production: generation wrote Source "Vintage" and Style ["Vintage", "Retro", "Streetwear"];
        # the evidence-checked fill had no quote for them and cleared both.
        from anteroom.services import native_contract

        form = {"category_id": "menswear_t-shirts", "page_labels": True, "fields": [
            row("depop_specifics.source", "Source", ["Vintage", "Preloved"], multi=True, max_values=2,
                option_values={"Vintage": "vintage", "Preloved": "preloved"}),
            row("depop_specifics.age", "Age", ["Modern", "90s"], multi=True, max_values=1,
                option_values={"Modern": "modern", "90s": "90s"}),
            row("depop_specifics.style", "Style", ["Streetwear", "Retro", "Casual", "Military"], multi=True,
                max_values=3, option_values={"Streetwear": "streetwear", "Retro": "retro", "Casual": "casual",
                                             "Military": "military"}),
        ]}
        listing = {"title": "Hanes XL 90s Vintage Desert Storm Graphic Tee",
                   "description": "Vintage 1990s retro graphic t-shirt.",
                   "direct_category_ids": {"depop": "menswear_t-shirts"},
                   "depop_specifics": {"source": "Vintage", "age": "90s", "style": ["Vintage", "Retro", "Streetwear"]}}
        listing[native_contract.KEY] = native_contract.capture(listing, {"depop": form}, ["depop"])
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, "native_schema")
        provider_text = AsyncMock(return_value=json.dumps({"fields": {}}))
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"depop": form})), \
                patch("anteroom.services.listing_generate.collect_provider_text", provider_text):
            await fill_native_fields(self.conv.id, object(), evidence="White Hanes tee, Desert Storm print.",
                                     markets={"depop"})
        saved = self._current().listing_json["depop_specifics"]
        self.assertEqual(saved["source"], ["vintage"])
        self.assertEqual(saved["age"], ["90s"])
        self.assertTrue(saved["style"])
        self.assertIn("retro", saved["style"])
        self.assertLessEqual(len(saved["style"]), 3)
        prompt = provider_text.await_args.args[1][1]["content"]
        for path in native_field_fill.DEPOP_TAGS:
            self.assertRegex(prompt, rf"- {path} \| [^|]+ \| required \|")

    async def test_a_style_the_seller_cleared_stays_empty(self):
        from anteroom.services import native_contract

        form = {"category_id": "menswear_t-shirts", "page_labels": True, "fields": [
            row("depop_specifics.style", "Style", ["Streetwear", "Retro"], multi=True, max_values=3,
                option_values={"Streetwear": "streetwear", "Retro": "retro"}),
            row("depop_specifics.source", "Source", ["Vintage", "Preloved"], multi=True, max_values=2,
                option_values={"Vintage": "vintage", "Preloved": "preloved"}),
        ]}
        listing = {"title": "Retro tee", "direct_category_ids": {"depop": "menswear_t-shirts"},
                   "depop_specifics": {"style": []}, "seller_fields": ["depop_specifics.style"]}
        listing[native_contract.KEY] = native_contract.capture(listing, {"depop": form}, ["depop"])
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, "native_schema")
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"depop": form})), \
                patch("anteroom.services.listing_generate.collect_provider_text",
                      AsyncMock(return_value=json.dumps({"fields": {}}))):
            await fill_native_fields(self.conv.id, object(), evidence="Retro tee.", markets={"depop"})
        saved = self._current().listing_json["depop_specifics"]
        self.assertEqual(saved["style"], [])
        self.assertEqual(saved["source"], ["preloved"])

    async def test_refill_preserves_verified_answers_when_model_only_answers_missing_field(self):
        from anteroom.services import native_contract

        form = {"category_id": "12", "fields": [
            row("ebay_specifics.Material", "Material", ["Cotton"], required=True),
            row("ebay_specifics.Rise", "Rise", ["High"], required=True),
        ]}
        listing = {"ebay_specifics": {"Material": "Cotton"}}
        listing[native_contract.KEY] = native_contract.capture(listing, {"ebay": form}, ["ebay"])
        listing[native_contract.EVIDENCE_KEY] = {
            "ebay_specifics.Material": {"value": "Cotton", "quote": "100% cotton"}}
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, "native_schema")
        reply = json.dumps({"fields": {"ebay_specifics.Rise": {"value": "High", "evidence": "high rise"}}})
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": form})), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(side_effect=["Malformed JSON", reply])) as ask:
            updated = await fill_native_fields(self.conv.id, object(), evidence="100% cotton, high rise")
            self.assertEqual(updated["ebay_specifics"], {"Material": "Cotton", "Rise": "High"})
            self.assertEqual(native_contract.gaps(updated, "ebay"), [])
            self.assertEqual(ask.await_count, 2)
            initial_messages = ask.await_args_list[0].args[1]
            retry_messages = ask.await_args_list[1].args[1]
            self.assertNotIn("ebay_specifics.Material |", initial_messages[1]["content"])
            self.assertIn("--- Canonical listing rules ---", initial_messages[0]["content"])
            self.assertIn("Rules (VIOLATION = INCORRECT LISTING)", initial_messages[0]["content"])
            self.assertIn("sizeType = Regular", initial_messages[0]["content"])
            system_prompt = initial_messages[0]["content"]
            # Field filling never writes a title, description or price, so those
            # formulas stay out of every field-fill call.
            self.assertNotIn("TITLE Formula", system_prompt)
            self.assertNotIn("DESCRIPTION Formula", system_prompt)
            self.assertNotIn("Etsy When Made Estimation", system_prompt)
            shape = '{"fields":{"<field path>":{"value":"<choice>","evidence":"<exact quote>"}}}'
            self.assertIn(shape, system_prompt)
            self.assertIn(shape, retry_messages[-1]["content"])
            self.assertIn("exact quote of at least three characters", system_prompt)
            self.assertNotIn('{"fields":{"<fieldpath>":"<choice>"', "".join(system_prompt.split()))
            ask.reset_mock()
            revision_id = self._current().id
            await fill_native_fields(self.conv.id, object(), evidence="100% cotton, high rise")
            ask.assert_not_called()
            self.assertEqual(self._current().id, revision_id)

    async def test_generating_again_keeps_answers_whose_evidence_still_holds(self):
        from anteroom.services import native_contract

        form = {"category_id": "12", "fields": [
            row("ebay_specifics.Material", "Material", ["Cotton"], required=True),
            row("ebay_specifics.Rise", "Rise", ["High"], required=True),
        ]}
        listing = {"ebay_specifics": {"Material": "Cotton"}}
        listing[native_contract.KEY] = native_contract.capture(listing, {"ebay": form}, ["ebay"])
        listing[native_contract.EVIDENCE_KEY] = {
            "ebay_specifics.Material": {"value": "Cotton", "quote": "100% cotton"}}
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, "native_schema")
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": form})), \
                patch("anteroom.services.marketplaces.get_selected_marketplaces", return_value=["ebay"]), \
                patch.object(native_field_fill, "_fill_native_fields", AsyncMock(return_value=None)):
            await native_field_fill.prepare_generation_forms(self.conv.id, object(), evidence="100% cotton")
        saved = self._current().listing_json
        self.assertEqual(saved[native_contract.EVIDENCE_KEY]["ebay_specifics.Material"]["quote"], "100% cotton")
        # Only the unanswered field is asked again.
        self.assertEqual([r["path"] for r in fillable_rows(form, "ebay", saved, evidence="100% cotton, high rise")],
                         ["ebay_specifics.Rise"])

    async def test_malformed_refill_reply_does_not_clear_existing_answers(self):
        from anteroom.services import native_contract

        form = {"fields": [row("ebay_specifics.Rise", "Rise", ["High"], required=True)]}
        listing = {"ebay_specifics": {"Rise": "High"}}
        listing[native_contract.KEY] = native_contract.capture(listing, {"ebay": form}, ["ebay"])
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, "native_schema")
        for reply in ("", "Provider unavailable", '{"error": "Unavailable"}', '{"fields": []}'):
            with self.subTest(reply=reply), \
                    patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": form})), \
                    patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(return_value=reply)):
                revision_id = self._current().id
                await native_field_fill._fill_native_fields(self.conv.id, object(), evidence="high rise", markets={"ebay"}, categories=False)
                self.assertEqual(self._current().id, revision_id)
                self.assertEqual(self._current().listing_json["ebay_specifics"]["Rise"], "High")

    async def test_parent_selection_reloads_choices_before_filling_the_dependent_size(self):
        from anteroom.services import native_contract

        form = {"category_id": "12", "fields": [
            row("ebay_specifics.Size Type", "Size Type", ["Regular", "Petites"], value="Regular"),
            row("ebay_specifics.Size", "Size", ["S", "M"], required=True, value_constraints={
                "S": [{"parentName": "Size Type", "parentValues": ["Regular"]}],
                "M": [{"parentName": "Size Type", "parentValues": ["Petites"]}],
            }),
        ]}
        listing = {"title": "Pants", "ebay_specifics": {"Size Type": "Regular", "Size": "S"}}
        listing[native_contract.KEY] = native_contract.capture(listing, {"ebay": form}, ["ebay"])
        listing[native_contract.EVIDENCE_KEY] = {"ebay_specifics.Size": {"value": "S", "quote": "size S"}}
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, "native_schema")
        replies = [json.dumps({"fields": {"ebay_specifics.Size Type": {"value": "Petites", "evidence": "Petites"}}}),
                   json.dumps({"fields": {"ebay_specifics.Size Type": {"value": "Petites", "evidence": "Petites"},
                                          "ebay_specifics.Size": {"value": "M", "evidence": "size M"}}})]
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": form})), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(side_effect=replies)) as ask:
            updated = await fill_native_fields(self.conv.id, object(), evidence="Earlier size S. Tag: Petites, size M.")
        self.assertEqual(updated["ebay_specifics"]["Size"], "M")
        self.assertEqual(ask.await_count, 2)
        first_prompt = ask.call_args_list[0].args[1][1]["content"]
        second_prompt = ask.call_args_list[1].args[1][1]["content"]
        self.assertNotIn("ebay_specifics.Size |", first_prompt)
        self.assertIn("Size | required | selection-only | pick one | choices: M", second_prompt)

    def test_mercari_brand_batch_respects_the_no_brand_checkbox(self):
        from anteroom.services import mercari_form
        from anteroom.services.listing_generate import photo_fingerprint

        brand_path = "mercari_specifics.brand"
        no_brand_path = "mercari_specifics.noBrand"
        for no_brand, expected_brand in ((False, "Adidas"), (True, "")):
            with self.subTest(no_brand=no_brand):
                listing = {"brand": "Nike", "mercari_specifics": {"brand": "Nike", "noBrand": not no_brand}}
                revision = listing_persistence.save_revision(self.db, self.conv.id, listing, source="model")
                form = mercari_form.form(listing)
                rows = {field["path"]: field for field in form["fields"] if field["path"] in {brand_path, no_brand_path}}
                quote = "Adidas label"
                reply = {"fields": {
                    brand_path: {"value": "Adidas", "evidence": quote},
                    no_brand_path: {"value": no_brand, "evidence": quote},
                }}
                quotes = {}
                accepted = validated_values(reply, rows, evidence=quote, quotes=quotes)
                self.assertEqual(accepted[no_brand_path][0], no_brand)
                updated = native_field_fill._save_fill(
                    self.db, self.conv.id, revision.id, photo_fingerprint([]), listing,
                    {"mercari": form}, rows, quotes, accepted, True, False,
                )
                self.assertIsNotNone(updated)
                self.assertEqual(mercari_form.resolve_brand(self._current().listing_json), (expected_brand, no_brand))
                self.assertEqual(self._current().listing_json["brand"], "Nike")

    async def test_saves_valid_picks_and_reports_them(self):
        reply = json.dumps({"fields": {"depop_specifics.attributes.bottom-fit": ["Ripped", "Torn"], "ebay_specifics.Rise": "High"}})
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"depop": DEPOP, "ebay": EBAY})), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(return_value=reply)) as ask:
            updated = await fill_native_fields(self.conv.id, object(), evidence="Ripped knees, high rise")
        # One call per marketplace, each showing only its own form.
        prompts = {call.args[1][1]["content"].split("\n")[1].split(" (")[0]: call.args[1][1]["content"]
                   for call in ask.call_args_list}
        self.assertEqual(set(prompts), {"### eBay", "### Depop"})
        prompt = prompts["### Depop"]
        self.assertIn("depop_specifics.attributes.bottom-fit | Type | optional | selection-only | pick up to 2 | choices: Ripped; Faded; Acid-washed", prompt)
        self.assertNotIn("ebay_specifics.", prompt)
        self.assertNotIn("Package size", prompt)
        self.assertEqual(updated["depop_specifics"]["attributes"]["bottom-fit"], ["ripped"])
        self.assertEqual(updated["ebay_specifics"]["Rise"], "High")
        current = self._current()
        self.assertEqual(current.source, "native_fields")
        self.assertEqual(current.listing_json["ebay_specifics"]["Rise"], "High")
        messages = [m.text for m in ConversationRepo(self.db).get_messages(self.conv.id)]
        self.assertTrue(any("Depop: Type: Ripped" in text and "eBay: Rise: High" in text for text in messages))

    async def test_category_is_saved_before_its_dependent_fields_are_loaded(self):
        form = {"marketplace": "mercari", "fields": [
            row("direct_category_ids.mercari", "Category", ["Women > Pants > Dress pants"],
                option_values={"Women > Pants > Dress pants": "12"}, required=True),
        ]}

        async def forms(*_args):
            listing = self._current().listing_json
            if (listing.get("direct_category_ids") or {}).get("mercari") == "12":
                return {"mercari": {"fields": [row("mercari_specifics.nativeSizeId", "Size", ["4"])]}}
            return {"mercari": form}

        replies = [json.dumps({"fields": {"direct_category_ids.mercari": "Women > Pants > Dress pants"}}),
                   json.dumps({"fields": {"mercari_specifics.nativeSizeId": "4"}})]
        with patch.object(native_field_fill, "load_forms", forms), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(side_effect=replies)):
            updated = await fill_native_fields(self.conv.id, object(), evidence="Women's dress pants, size 4")
        self.assertEqual(updated["direct_category_ids"]["mercari"], "12")
        self.assertEqual(updated["mercari_specifics"]["nativeSizeId"], "4")

    async def test_nothing_is_saved_without_a_form_or_a_valid_pick(self):
        before = self._current().id
        ask = AsyncMock(return_value=json.dumps({"fields": {"ebay_specifics.Rise": "Sky high"}}))
        with patch("anteroom.services.listing_generate.collect_provider_text", ask):
            with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={})):
                self.assertIsNone(await fill_native_fields(self.conv.id, object(), evidence=""))
            ask.assert_not_called()
            with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": EBAY})):
                self.assertIsNone(await fill_native_fields(self.conv.id, object(), evidence=""))
        self.assertEqual(self._current().id, before)

    async def test_provider_failure_is_reported_without_changing_the_listing(self):
        before = self._current().id
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": EBAY})), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(side_effect=RuntimeError("ChatGPT HTTP 503"))):
            self.assertIsNone(await fill_native_fields(self.conv.id, object(), evidence="High rise"))
        self.assertEqual(self._current().id, before)
        messages = [message.text for message in ConversationRepo(self.db).get_messages(self.conv.id)]
        self.assertTrue(any("Could not fill marketplace category fields" in text for text in messages))

    async def test_malformed_field_response_is_reported_without_changing_the_listing(self):
        before = self._current().id
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": EBAY})), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(return_value="Not JSON")):
            self.assertIsNone(await fill_native_fields(self.conv.id, object(), evidence="High rise"))
        self.assertEqual(self._current().id, before)
        messages = [message.text for message in ConversationRepo(self.db).get_messages(self.conv.id)]
        self.assertTrue(any("unreadable marketplace field response" in text for text in messages))

    async def test_malformed_field_response_gets_one_corrective_attempt(self):
        ask = AsyncMock(side_effect=["Not JSON", json.dumps({"fields": {"ebay_specifics.Rise": "High"}})])
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": EBAY})), \
                patch("anteroom.services.listing_generate.collect_provider_text", ask):
            result = await fill_native_fields(self.conv.id, object(), evidence="High rise")
        self.assertEqual(result["ebay_specifics"]["Rise"], "High")
        self.assertEqual(ask.await_count, 2)

    async def test_a_seller_edit_during_the_fill_wins(self):
        async def edit_then_reply(*_args, **_kwargs):
            listing_persistence.save_revision(self.repo.db, self.conv.id, {"title": "Seller's title"}, source="editor")
            return json.dumps({"fields": {"ebay_specifics.Rise": "High"}})

        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"ebay": EBAY})), \
                patch("anteroom.services.listing_generate.collect_provider_text", edit_then_reply):
            self.assertIsNone(await fill_native_fields(self.conv.id, object(), evidence=""))
        self.assertEqual(self._current().listing_json, {"title": "Seller's title"})


class EtsyAttributesTest(unittest.IsolatedAsyncioTestCase):
    """Etsy's category attributes (Sleeve length, Neckline, ...) are filled from the evidence like the other forms."""

    PROPERTIES = [
        {"id": 1, "name": "Primary color", "values": [{"id": 10, "label": "White"}, {"id": 11, "label": "Blue"}]},
        {"id": 2, "name": "Sleeve length", "values": [{"id": 20, "label": "Short sleeve"}, {"id": 21, "label": "Long sleeve"}]},
        {"id": 3, "name": "Neckline", "values": [{"id": 30, "label": "Crew neck"}, {"id": 31, "label": "V-neck"}]},
        {"id": 4, "name": "Occasion", "values": [{"id": 40, "label": "Wedding"}]},
        {"id": 5, "name": "Holiday", "values": [{"id": 50, "label": "Christmas"}]},
    ]

    def setUp(self):
        self.engine = memory_engine()
        Base.metadata.create_all(self.engine)
        self.enterContext(worker_sessions(self.engine))
        self.db = sessionmaker(bind=self.engine)()
        self.conv = ConversationRepo(self.db).create(title="Tee")
        self.repo = ListingRepo(self.db)
        listing_persistence.save_revision(self.repo.db, self.conv.id, {
            "title": "Hanes 90s Desert Storm tee", "primaryColor": "White", "direct_category_ids": {"etsy": "449"},
            "seller_fields": ["etsy_specifics.category_specifics.Holiday"],
        }, source="model")
        from anteroom.services.listing_generate import photo_fingerprint

        self.photos = photo_fingerprint(ConversationRepo(self.db).get_photos(self.conv.id))

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _current(self):
        self.db.expire_all()
        saved = self.repo.get_current(self.conv.id)
        return self.repo.get_revision(saved.current_revision_id).listing_json

    def _form(self, listing):
        from anteroom.services import etsy_form

        captured = next(row for row in etsy_form.catalog()["fields"] if row.get("input_type") == "category_properties")
        return {"marketplace": "etsy", "native": True, "known": True, "category_id": "449",
                "fields": etsy_form.property_rows(listing, self.PROPERTIES, captured)}

    async def editor_form(self, conv_id, marketplace, revision_id, **_kwargs):
        self.assertEqual(marketplace, "etsy")
        return self._form(self._current())

    async def test_empty_attributes_are_filled_only_with_evidence_backed_choices(self):
        reply = json.dumps({"fields": {
            "etsy_specifics.category_specifics.Sleeve length": {"value": "Short sleeve", "evidence": "short sleeves"},
            "etsy_specifics.category_specifics.Neckline": {"value": "Crew neck", "evidence": "not in the evidence"},
            "etsy_specifics.category_specifics.Occasion": {"value": "Birthday", "evidence": "crew neck"},
            "etsy_specifics.category_specifics.Holiday": {"value": "Christmas", "evidence": "short sleeves"},
        }})
        prompts = []

        async def provider_text(_provider, messages, **_kwargs):
            prompts.append(messages[-1]["content"])
            return reply

        with patch("anteroom.services.native_editor.editor_form", self.editor_form), \
                patch("anteroom.services.listing_generate.collect_provider_text", provider_text):
            saved = await native_field_fill.fill_etsy_attributes(
                self.conv.id, object(), evidence="White tee with short sleeves and a crew neck", photos=self.photos)
        # Filled rows (Primary color from General) and the seller's own Holiday are not asked.
        self.assertIn("Sleeve length", prompts[0])
        self.assertNotIn("Primary color", prompts[0])
        self.assertNotIn("Holiday", prompts[0])
        self.assertEqual(saved, self._current())
        # Unquoted (Neckline), off-list (Occasion) and seller-set (Holiday) answers are dropped.
        self.assertEqual(saved["etsy_specifics"]["category_specifics"], {"Sleeve length": "Short sleeve"})
        shown = {row["label"]: row["value"] for row in self._form(saved)["fields"]}
        self.assertEqual(shown["Sleeve length"], "Short sleeve")
        self.assertEqual(shown["Primary color"], "White")
        self.assertEqual(shown["Neckline"], "")

    async def test_category_refill_requires_evidence_for_legacy_etsy_attributes(self):
        evidence = "White tee with short sleeves"
        path = "etsy_specifics.category_specifics.Sleeve length"
        ask = AsyncMock(return_value=json.dumps({"fields": {path: "Long sleeve"}}))
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"etsy": self._form(self._current())})), \
                patch("anteroom.services.native_editor.editor_form", self.editor_form), \
                patch("anteroom.services.listing_generate.collect_provider_text", ask), \
                patch("anteroom.services.listing_provider.get_listing_provider", return_value=object()), \
                patch.object(native_field_fill, "_category_fill_evidence", return_value=(self.photos, evidence)):
            await native_field_fill._fill_after_category(self.conv.id, {"etsy"})
            self.assertFalse(self._current().get("etsy_specifics", {}).get("category_specifics"))
            ask.return_value = json.dumps({"fields": {path: {"value": "Short sleeve", "evidence": "short sleeves"}}})
            await native_field_fill._fill_after_category(self.conv.id, {"etsy"})

        self.assertEqual(self._current()["etsy_specifics"]["category_specifics"], {"Sleeve length": "Short sleeve"})

    def test_general_colors_and_a_seller_edited_attribute_group_are_not_filled(self):
        listing = {"seller_fields": ["etsy_specifics.category_specifics.Holiday"]}
        labels = [row["label"] for row in native_field_fill.etsy_attribute_rows(self._form({}), listing)]
        self.assertEqual(labels, ["Sleeve length", "Neckline", "Occasion"])
        # The seller edited an attribute in the Etsy tab: the group is theirs, blanks included.
        edited = {"seller_fields": ["etsy_specifics.category_specifics"],
                  "etsy_specifics": {"category_specifics": {"Neckline": ""}}}
        self.assertEqual(native_field_fill.etsy_attribute_rows(self._form(edited), edited), [])

    async def test_nothing_is_saved_when_no_answer_is_supported(self):
        before = self._current()
        with patch("anteroom.services.native_editor.editor_form", self.editor_form), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(return_value='{"fields": {}}')):
            self.assertIsNone(await native_field_fill.fill_etsy_attributes(
                self.conv.id, object(), evidence="A tee", photos=self.photos))
        self.assertEqual(self._current(), before)

    async def test_evidence_about_other_photos_is_not_saved(self):
        before = self._current()
        provider = AsyncMock(return_value=json.dumps({"fields": {
            "etsy_specifics.category_specifics.Sleeve length": {"value": "Short sleeve", "evidence": "short sleeves"}}}))
        with patch("anteroom.services.native_editor.editor_form", self.editor_form), \
                patch("anteroom.services.listing_generate.collect_provider_text", provider):
            self.assertIsNone(await native_field_fill.fill_etsy_attributes(
                self.conv.id, object(), evidence="short sleeves", photos="photos before a replacement"))
        provider.assert_not_awaited()
        self.assertEqual(self._current(), before)

    async def test_an_earlier_answer_the_new_category_does_not_offer_is_refilled(self):
        listing = {**self._current(), "etsy_specifics": {"category_specifics": {
            "Sleeve length": "Cap sleeve", "Neckline": "Crew neck"}}}
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, source="native_fields")
        rows = native_field_fill.etsy_attribute_rows(self._form(listing), listing)
        # Neckline's answer is one of this category's choices; Sleeve length's is not, so List would drop it.
        self.assertEqual([row["label"] for row in rows], ["Sleeve length", "Occasion"])
        reply = json.dumps({"fields": {
            "etsy_specifics.category_specifics.Sleeve length": {"value": "Short sleeve", "evidence": "short sleeves"}}})
        with patch("anteroom.services.native_editor.editor_form", self.editor_form), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(return_value=reply)):
            saved = await native_field_fill.fill_etsy_attributes(
                self.conv.id, object(), evidence="short sleeves", photos=self.photos)
        self.assertEqual(saved["etsy_specifics"]["category_specifics"],
                         {"Sleeve length": "Short sleeve", "Neckline": "Crew neck"})

    async def test_an_unreadable_etsy_form_leaves_the_listing_alone(self):
        before = self._current()
        provider = AsyncMock()
        with patch("anteroom.services.native_editor.editor_form", AsyncMock(side_effect=RuntimeError("Etsy down"))), \
                patch("anteroom.services.listing_generate.collect_provider_text", provider):
            self.assertIsNone(await native_field_fill.fill_etsy_attributes(
                self.conv.id, object(), evidence="A tee", photos=self.photos))
        provider.assert_not_awaited()
        self.assertEqual(self._current(), before)


class CategoryChangeTest(unittest.IsolatedAsyncioTestCase):
    """A category the seller picks later gets the same fill, for that marketplace only."""

    async def asyncSetUp(self):
        self.engine = memory_engine()
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.conv = ConversationRepo(self.db).create(title="Jeans")
        self.repo = ListingRepo(self.db)
        self.base = {"title": "Levi's jeans", "direct_category_ids": {"depop": "menswear_jeans", "ebay": "11483"}}
        listing_persistence.save_revision(self.repo.db, self.conv.id, self.base, source="model")
        self.fills: list[set[str]] = []

        async def fake_fill(conv_id, markets):
            self.fills.append(set(markets))

        patches = [
            patch.object(native_field_fill, "SETTLE_SECONDS", 0.05),
            patch.object(native_field_fill, "_fill_after_category", fake_fill),
            patch.object(native_field_fill, "_loop", asyncio.get_running_loop()),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    async def asyncTearDown(self):
        self.db.close()
        self.engine.dispose()

    def save(self, change: dict, source="user_form"):
        listing = json.loads(json.dumps(self.base))
        listing["direct_category_ids"].update(change)
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, source=source)
        self.base = listing

    async def settle(self):
        await asyncio.sleep(0.3)

    def test_changed_categories_names_only_new_picks(self):
        before = {"direct_category_ids": {"depop": "a", "ebay": "1"}, "poshmark_specifics": {"nativeSizeId": "M"}}
        after = {"direct_category_ids": {"depop": "b", "ebay": "1", "mercari": ""}, "poshmark_specifics": {"nativeSizeId": "L"}}
        self.assertEqual(native_field_fill.changed_categories(before, after), {"depop"})

    def test_a_new_etsy_category_refills_etsy_attributes(self):
        before = {"direct_category_ids": {"etsy": "449"}}
        self.assertEqual(native_field_fill.changed_categories(before, {"direct_category_ids": {"etsy": "450"}}), {"etsy"})

    async def test_a_new_category_fills_that_marketplace_only(self):
        self.save({"depop": "menswear_trousers"})
        await self.settle()
        self.assertEqual(self.fills, [{"depop"}])

    async def test_no_fill_when_the_category_is_unchanged(self):
        listing = {**self.base, "title": "Levi's 505 jeans"}
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, source="user_form")
        await self.settle()
        self.assertEqual(self.fills, [])

    async def test_chat_native_answer_gets_evidence_checked_without_a_category_change(self):
        listing = {**self.base, "ebay_specifics": {"Style": "Bootcut"}, "_native_forms": {
            "ebay": {"fields": [row("ebay_specifics.Style", "Style", ["Bootcut", "Straight"], required=True)]},
        }}
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, source="model_refinement")
        await self.settle()
        self.assertEqual(self.fills, [{"ebay"}])
        self.fills.clear()
        listing["_native_field_evidence"] = {"ebay_specifics.Style": {"value": "Bootcut", "quote": "Bootcut jeans"}}
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, source="native_fields")
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, source="model_refinement")
        await self.settle()
        self.assertEqual(self.fills, [])

    async def test_chat_style_edit_is_saved_without_starting_another_fill(self):
        from anteroom.services import native_contract
        from anteroom.services.chat_listing import apply_listing_payload

        styles = ["Preppy", "Minimalist", "Casual"]
        form = {"category_id": "menswear_jeans", "fields": [
            row("depop_specifics.style", "Style", styles, multi=True, max_values=3),
        ]}
        listing = {**self.base, "brand": "Levi's", "condition": "Good",
                   "depop_specifics": {"style": ["Preppy"]}}
        listing[native_contract.KEY] = native_contract.capture(listing, {"depop": form}, ["depop"])
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, source="native_schema")

        _, saved = apply_listing_payload(self.db, self.conv.id, json.dumps([
            {"op": "replace", "path": "/depop_specifics/style", "value": styles},
        ]))
        self.assertTrue(saved)
        await self.settle()
        current = self.repo.get_current(self.conv.id)
        self.assertEqual(self.repo.get_revision(current.current_revision_id).listing_json["depop_specifics"]["style"], styles)
        self.assertEqual(self.fills, [])

    def test_dependent_choice_still_triggers_a_fill(self):
        from anteroom.services import native_contract

        form = {"fields": [row("depop_specifics.type", "Type", ["Jeans", "Chinos"],
                               clears=["depop_specifics.attributes"])]}
        before = {**self.base, "depop_specifics": {"type": "Jeans"}}
        before[native_contract.KEY] = native_contract.capture(before, {"depop": form}, ["depop"])
        after = {**before, "depop_specifics": {"type": "Chinos"}}
        self.assertEqual(native_field_fill.changed_categories(before, after), {"depop"})

    def test_ebay_normalized_size_type_does_not_restart_filling(self):
        from anteroom.services import native_contract

        form = {"fields": [
            row("ebay_specifics.Size Type", "Size Type", ["Regular", "Petites"]),
            row("ebay_specifics.Size", "Size", ["36"], value_constraints={
                "36": [{"parentName": "Size Type", "parentValues": ["Regular"]}]}),
        ]}
        before = {**self.base, "ebay_specifics": {"Size Type": "Regular", "Size": "36"}}
        before[native_contract.KEY] = native_contract.capture(before, {"ebay": form}, ["ebay"])
        after = {**before, "ebay_specifics": {"sizeType": "Regular", "size": "36"}}
        self.assertEqual(native_field_fill.changed_categories(before, after), set())
        contract = before[native_contract.KEY]["ebay"]
        self.assertTrue(native_contract.inputs_match(after, "ebay", form["fields"], contract["inputs"]))
        after["ebay_specifics"]["sizeType"] = "Petites"
        self.assertEqual(native_field_fill.changed_categories(before, after), {"ebay"})

    async def test_unrelated_saves_do_not_repeat_a_fill_for_a_stale_form(self):
        from anteroom.services import native_contract

        form = {"fields": [row("depop_specifics.type", "Type", ["Jeans", "Chinos"],
                               clears=["depop_specifics.attributes"])]}
        listing = {**self.base, "depop_specifics": {"type": "Jeans"}}
        listing[native_contract.KEY] = native_contract.capture(listing, {"depop": form}, ["depop"])
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, source="native_schema")
        listing["depop_specifics"]["type"] = "Chinos"
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, source="user_form")
        await self.settle()
        self.assertEqual(self.fills, [{"depop"}])

        # The form refresh may be unavailable or still in flight. Later edits
        # must compare with the preceding revision, not that old form snapshot.
        listing["title"] = "Updated jeans title"
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, source="user_form")
        await self.settle()
        self.assertEqual(self.fills, [{"depop"}])

        listing["depop_specifics"]["type"] = "Jeans"
        listing_persistence.save_revision(self.repo.db, self.conv.id, listing, source="user_form")
        await self.settle()
        self.assertEqual(self.fills, [{"depop"}, {"depop"}])

    async def test_its_own_revision_and_generation_do_not_start_a_fill(self):
        self.save({"depop": "menswear_trousers"}, source="native_fields")
        self.save({"ebay": "57989"}, source="generation_finalize")
        await self.settle()
        self.assertEqual(self.fills, [])

    async def test_saves_close_together_are_one_fill(self):
        # Chat saves its changes and then its category; a seller may click through categories.
        self.save({"depop": "menswear_trousers"}, source="model_refinement")
        self.save({"ebay": "57989"}, source="model_refinement")
        self.save({"depop": "menswear_shorts"})
        await self.settle()
        self.assertEqual(self.fills, [{"depop", "ebay"}])


class CategoryFillLocksTest(unittest.IsolatedAsyncioTestCase):
    async def test_only_the_changed_marketplace_form_is_read_and_locks_hold(self):
        engine = memory_engine()
        Base.metadata.create_all(engine)
        self.enterContext(worker_sessions(engine))
        db = sessionmaker(bind=engine)()
        conv = ConversationRepo(db).create(title="Jeans")
        listing_persistence.save_revision(db, conv.id, {"title": "Levi's", "seller_fields": ["depop_specifics.attributes.bottom-fit"]},
                                      source="model")
        reply = json.dumps({"fields": {"depop_specifics.attributes.bottom-fit": ["Ripped"],
                                       "depop_specifics.age": ["90s"], "ebay_specifics.Rise": "High"}})
        loaded = AsyncMock(return_value={"depop": DEPOP})
        with patch.object(native_field_fill, "load_forms", loaded), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(return_value=reply)):
            updated = await fill_native_fields(conv.id, object(), evidence="", markets={"depop"})
        self.assertEqual(loaded.call_args.args[1], {"depop"})
        self.assertNotIn("bottom-fit", updated.get("depop_specifics", {}).get("attributes", {}))
        self.assertEqual(updated["depop_specifics"]["age"], ["90s"])
        self.assertNotIn("ebay_specifics", updated)
        db.close()
        engine.dispose()

    async def test_record_forms_captures_inputs_after_constrain_generated(self):
        from anteroom.services import mercari_form, native_contract

        engine = memory_engine()
        Base.metadata.create_all(engine)
        self.enterContext(worker_sessions(engine))
        db = sessionmaker(bind=engine)()
        conv = ConversationRepo(db).create(title="Tee")
        # An unknown subkey inside mercari_specifics.package is stripped by
        # constrain_generated; the captured contract must match the stripped listing.
        saved = {
            "title": "Hind Performance S Tee",
            "description": "Long sleeve tee.",
            "brand": "Hind Performance",
            "condition": "Good",
            "size": "S",
            "weight_oz": 8,
            "price": 18,
            "direct_category_ids": {"mercari": "303"},
            "mercari_specifics": {"shippingMethod": "SOYO", "shipsFrom": "70115",
                                  "package": {"pounds": 0, "ounces": 8, "fitsShoebox": "yes", "extra": "drop-me"}},
        }
        listing_persistence.save_revision(db, conv.id, saved, source="model")
        form = mercari_form.form(saved)
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"mercari": form})):
            contracts = await native_field_fill.record_forms(conv.id, {"mercari"})
        current = ListingRepo(db).get_current(conv.id)
        latest = ListingRepo(db).get_revision(current.current_revision_id).listing_json
        self.assertNotIn("extra", (latest.get("mercari_specifics") or {}).get("package") or {})
        self.assertTrue(
            native_contract.inputs_match(latest, "mercari", contracts["mercari"]["fields"], contracts["mercari"]["inputs"]),
        )

        # Conversely, when constrain_generated strips a controlling package answer
        # used for quoting (string skipDimensions="true"), keep the quoted inputs so
        # zero-dimension quotes are not marked current for a dimensioned package.
        quoted_conv = ConversationRepo(db).create(title="Boxed Tee")
        quoted_saved = {
            **saved,
            "mercari_specifics": {
                "shippingMethod": "MERCARI",
                "shipsFrom": "70115",
                "package": {
                    "pounds": 0, "ounces": 8, "fitsShoebox": "no",
                    "skipDimensions": "true", "length": 10, "width": 8, "height": 4,
                },
            },
        }
        listing_persistence.save_revision(db, quoted_conv.id, quoted_saved, source="model")
        quoted_form = mercari_form.form(quoted_saved)
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"mercari": quoted_form})):
            quoted_contracts = await native_field_fill.record_forms(quoted_conv.id, {"mercari"})
        quoted_current = ListingRepo(db).get_current(quoted_conv.id)
        quoted_latest = ListingRepo(db).get_revision(quoted_current.current_revision_id).listing_json
        self.assertNotIn("skipDimensions", (quoted_latest.get("mercari_specifics") or {}).get("package") or {})
        self.assertFalse(
            native_contract.inputs_match(
                quoted_latest, "mercari", quoted_contracts["mercari"]["fields"], quoted_contracts["mercari"]["inputs"],
            ),
        )
        db.close()
        engine.dispose()

    async def test_fill_native_fields_reads_skill_rules_without_a_db_session(self):
        engine = memory_engine()
        Base.metadata.create_all(engine)
        self.enterContext(worker_sessions(engine))
        db = sessionmaker(bind=engine)()
        conv = ConversationRepo(db).create(title="Jeans")
        listing_persistence.save_revision(db, conv.id, {"title": "Levi's"}, source="model")
        seen_dbs = []

        def fake_rules(session, query, **kwargs):
            seen_dbs.append(session)
            return "rules"

        reply = json.dumps({"fields": {"depop_specifics.age": ["90s"]}})
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"depop": DEPOP})), \
                patch("anteroom.services.catalog_index.field_fill_rules", side_effect=fake_rules), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(return_value=reply)):
            await fill_native_fields(conv.id, object(), evidence="90s", markets={"depop"})
        self.assertEqual(seen_dbs, [None])
        db.close()
        engine.dispose()


class EtsyNativeFieldFillTest(unittest.IsolatedAsyncioTestCase):
    def _etsy_form(self, **extra):
        return {
            "marketplace": "etsy",
            "native": True,
            "known": True,
            "page_labels": True,
            "category_id": "482",
            "fields": [
                {"path": "direct_category_ids.etsy", "label": "Category", "required": True,
                 "selection_only": True, "value": "482",
                 "options": ["Clothing > Men's Clothing > Shirts & Tees > T-shirts"],
                 "option_values": {"Clothing > Men's Clothing > Shirts & Tees > T-shirts": "482"}},
                {"path": "etsy_specifics.listingType", "label": "What type of item is it?",
                 "locked": True, "value": "Physical item"},
                {"path": "etsy_specifics.shipping_profile_id", "label": "Shipping option",
                 "locked": True, "value": "Not chosen yet"},
                {"path": "etsy_specifics.return_policy_id", "label": "Returns and exchanges",
                 "locked": True, "value": "Chosen in Settings"},
                {"path": "etsy_specifics.readiness_state_id", "label": "Processing profile",
                 "locked": True, "value": "Not chosen yet"},
                {"path": "etsy_specifics.itemWeight", "label": "Item weight",
                 "locked": True, "value": "8 oz"},
                {"path": "etsy_specifics.itemSize", "label": "Item size (when packed)",
                 "locked": True, "value": "10 × 8 × 2 in"},
                {"path": "etsy_specifics.whoMade", "label": "Who made it?", "required": True,
                 "selection_only": True, "value": "Another company or person",
                 "options": ["I did", "A member of my shop", "Another company or person"]},
                {"path": "etsy_specifics.whatIsIt", "label": "What is it?", "required": True,
                 "selection_only": True, "value": "A finished product",
                 "options": ["A finished product", "A supply or tool to make things"]},
                {"path": "etsy_specifics.whenMade", "label": "When was it made?", "required": True,
                 "selection_only": True, "value": "1990s (Vintage)",
                 "options": ["2020 - 2026 (Recently)", "1990s (Vintage)"]},
                {"path": "etsy_specifics.renewalOption", "label": "Renewal options",
                 "selection_only": True, "value": "Manual",
                 "options": ["Automatic", "Manual"]},
                row("etsy_specifics.category_specifics.Clothing style", "Clothing style",
                    ["Athletic", "Minimalist", "Streetwear"]),
                row("etsy_specifics.category_specifics.Graphic", "Graphic",
                    ["Brand & logo", "Nature", "Text"]),
                row("etsy_specifics.category_specifics.Sleeve length", "Sleeve length",
                    ["Short sleeve", "Long sleeve"]),
            ],
            **extra,
        }

    async def test_record_forms_skips_locked_etsy_display_rows_and_load_forms_skips_unavailable(self):
        engine = memory_engine()
        Base.metadata.create_all(engine)
        self.enterContext(worker_sessions(engine))
        db = sessionmaker(bind=engine)()
        conv = ConversationRepo(db).create(title="Tee")
        listing_persistence.save_revision(db, conv.id, {
            "title": "Vintage 90s Tee",
            "direct_category_ids": {"etsy": "482"},
            "etsy_specifics": {},
        }, source="model")
        form = self._etsy_form()
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"etsy": form})):
            contracts = await native_field_fill.record_forms(conv.id, {"etsy"})
        self.assertIn("etsy", contracts)
        self.assertNotIn("unavailable", contracts["etsy"])
        current = ListingRepo(db).get_current(conv.id)
        saved = ListingRepo(db).get_revision(current.current_revision_id).listing_json
        etsy = saved["etsy_specifics"]
        for locked_key in ("shipping_profile_id", "return_policy_id", "readiness_state_id",
                           "itemWeight", "itemSize", "listingType"):
            self.assertNotIn(locked_key, etsy)
        self.assertEqual(etsy["whoMade"], "Another company or person")
        self.assertEqual(etsy["renewalOption"], "Manual")

        with patch("anteroom.services.native_editor.editor_form",
                   AsyncMock(return_value=self._etsy_form(properties_unavailable=True))):
            loaded = await native_field_fill.load_forms(conv.id, {"etsy"})
        self.assertEqual(loaded, {})
        db.close()
        engine.dispose()

    async def test_record_forms_keeps_a_seller_locked_blank_etsy_sale_field(self):
        from anteroom.services.seller_overrides import is_locked, lock_seller_edits

        engine = memory_engine()
        Base.metadata.create_all(engine)
        self.enterContext(worker_sessions(engine))
        db = sessionmaker(bind=engine)()
        conv = ConversationRepo(db).create(title="Tee")
        previous = {
            "title": "Vintage Tee",
            "direct_category_ids": {"etsy": "482"},
            "etsy_specifics": {"whoMade": "Another company or person", "renewalOption": "Manual"},
        }
        edited = {
            "title": "Vintage Tee",
            "direct_category_ids": {"etsy": "482"},
            "etsy_specifics": {"whoMade": "", "renewalOption": "Manual"},
        }
        lock_seller_edits(previous, edited)
        self.assertTrue(is_locked(edited, "etsy_specifics.whoMade"))
        listing_persistence.save_revision(db, conv.id, edited, source="user")
        form = self._etsy_form()
        form["fields"] = [
            {**row, "value": "I did"} if row["path"] == "etsy_specifics.whoMade" else row
            for row in form["fields"]
        ]
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"etsy": form})):
            await native_field_fill.record_forms(conv.id, {"etsy"})
        current = ListingRepo(db).get_current(conv.id)
        saved = ListingRepo(db).get_revision(current.current_revision_id).listing_json
        self.assertEqual(saved["etsy_specifics"].get("whoMade", ""), "")
        self.assertTrue(is_locked(saved, "etsy_specifics.whoMade"))
        db.close()
        engine.dispose()

    async def test_etsy_strict_fill_validates_attributes_clears_legacy_aliases_and_keeps_made_fields(self):
        from anteroom.services import native_contract

        engine = memory_engine()
        Base.metadata.create_all(engine)
        self.enterContext(worker_sessions(engine))
        db = sessionmaker(bind=engine)()
        conv = ConversationRepo(db).create(title="Graphic Tee")
        form = self._etsy_form()
        seed_listing = {
            "title": "Vintage 90s Graphic Tee",
            "direct_category_ids": {"etsy": "482"},
            "etsy_specifics": {
                "whoMade": "Another company or person",
                "whatIsIt": "A finished product",
                "whenMade": "1990s (Vintage)",
                "renewalOption": "Manual",
                "clothingStyle": "Casual",
                "category_specifics": {"Graphic": "Graphic Print"},
            },
        }
        seed_listing[native_contract.KEY] = native_contract.capture(seed_listing, {"etsy": form}, ["etsy"])
        listing_persistence.save_revision(db, conv.id, seed_listing, source="native_schema")
        evidence = "Vintage 1990s streetwear tee with short sleeve and brand logo print."
        reply = json.dumps({"fields": {
            "etsy_specifics.category_specifics.Clothing style": {"value": "Streetwear", "evidence": "streetwear tee"},
            "etsy_specifics.category_specifics.Graphic": {"value": "Graphic Print", "evidence": "brand logo print"},
            "etsy_specifics.category_specifics.Sleeve length": {"value": "Short sleeve", "evidence": "short sleeve"},
        }})
        with patch.object(native_field_fill, "load_forms", AsyncMock(return_value={"etsy": form})), \
                patch("anteroom.services.listing_generate.collect_provider_text", AsyncMock(return_value=reply)):
            updated = await fill_native_fields(conv.id, object(), evidence=evidence, markets={"etsy"})
        etsy = updated["etsy_specifics"]
        self.assertEqual(etsy["whoMade"], "Another company or person")
        self.assertEqual(etsy["whatIsIt"], "A finished product")
        self.assertEqual(etsy["whenMade"], "1990s (Vintage)")
        self.assertEqual(etsy["renewalOption"], "Manual")
        self.assertNotIn("clothingStyle", etsy)
        # Valid Etsy choices are kept; invalid "Graphic Print" is rejected and cleared.
        self.assertEqual(etsy["category_specifics"], {
            "Clothing style": "Streetwear",
            "Sleeve length": "Short sleeve",
        })
        db.close()
        engine.dispose()

    def test_depop_measurement_inputs_reject_sleeve_style_and_prompt_includes_unit_hint(self):
        from anteroom.services import native_contract

        row = {
            "path": "depop_specifics.measurementInputs.sleeve-length",
            "label": "Sleeve length",
            "input_type": "text",
            "selection_only": False,
            "placeholder": "Inches or cm, e.g. 14 in",
        }
        for bad in ("Long sleeve", "Short Sleeve", "0", "-4 in", "abc", True):
            self.assertIsNotNone(native_contract.value_error(row, bad), f"expected rejection for {bad!r}")
        for good in ("24", "24.5", '24.5"', "24 in", "61 cm", "24 1/2 in", ""):
            self.assertIsNone(native_contract.value_error(row, good), f"expected acceptance for {good!r}")

        prompt = native_field_fill.forms_prompt(
            {"depop": [row]},
            {"depop": {"category_id": "mens_shirts"}},
        )
        self.assertIn("Inches or cm, e.g. 14 in", prompt)

        rejected: dict[str, str] = {}
        accepted = validated_values(
            {"fields": {row["path"]: {"value": "Long sleeve", "evidence": "Long sleeve cotton shirt"}}},
            {row["path"]: row},
            evidence="Long sleeve cotton shirt",
            rejected=rejected,
        )
        self.assertNotIn(row["path"], accepted)
        self.assertIn("positive measurement", rejected.get(row["path"], ""))
