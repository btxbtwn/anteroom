"""The listing agent never invents, replaces or clears a SKU (#2630).

A SKU is inventory data the seller types or an import brings in. Generation,
regeneration, gap filling and every chat reply shape keep each SKU exactly as
saved; only a chat message in which the seller typed the value itself lets the
model copy that value in. Direct seller edits still set and clear SKUs.
"""

from __future__ import annotations

import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from worker_sessions import worker_sessions

from anteroom.database import Base
import anteroom.main  # noqa: F401  (registers every commit listener before the first commit)
from anteroom.repositories.queries import ConversationRepo, ListingRepo
from anteroom.services import chat_listing, listing_persistence
from anteroom.services.listing_editor import save_listing_edit
from anteroom.services.listing_generate import persist_generated_listing, persist_generated_listing_with_repair
from anteroom.services.sku_guard import keep_trusted_skus, seller_typed_sku, typed_verbatim


LISTING = {"title": "M&O GOLD S Graphic T-Shirt Green Tie-Dye Regular", "description": "Graphic tee.", "price": 18}


class KeepTrustedSkusTest(unittest.TestCase):
    def test_generated_skus_are_dropped_and_saved_ones_put_back_at_every_depth(self):
        saved = {
            "sku": "BIN4-001",
            "depop_specifics": {"sku": ""},
            "poshmark_specifics": {"poshmarkSku": "P-1", "inventoryRows": [
                {"sizeSetId": "a", "sizeId": "S", "quantity": 1, "sku": "ROW-S"},
                {"sizeSetId": "a", "sizeId": "M", "quantity": 1, "sku": ""},
            ]},
            "ebay_specifics": {"variations": {"rows": [{"values": {"Size": "M"}, "quantity": 1, "sku": "VAR-M"}]}},
        }
        candidate = {
            "sku": "NIKE-M",
            "depop_specifics": {"sku": "INVENTED", "material": ["Cotton"]},
            # Reordered rows keep their own SKUs; a new row gets none.
            "poshmark_specifics": {"inventoryRows": [
                {"sizeSetId": "a", "sizeId": "M", "quantity": 2, "sku": "INVENTED-M"},
                {"sizeSetId": "a", "sizeId": "S", "quantity": 1, "sku": "INVENTED-S"},
                {"sizeSetId": "a", "sizeId": "L", "quantity": 1, "sku": "INVENTED-L"},
            ]},
            "ebay_specifics": {"variations": {"rows": [
                {"values": {"Size": "M"}, "quantity": 3, "sku": "INVENTED"},
                {"values": {"Size": "L"}, "quantity": 1, "sku": ""},
            ]}},
            "mercari_specifics": {"sku": "INVENTED"},
        }
        kept = keep_trusted_skus(candidate, saved)
        self.assertEqual(kept["sku"], "BIN4-001")
        self.assertEqual(kept["depop_specifics"], {"sku": "", "material": ["Cotton"]})
        posh = kept["poshmark_specifics"]
        self.assertEqual(posh["poshmarkSku"], "P-1")
        self.assertEqual([(row["sizeId"], row.get("sku"), row["quantity"]) for row in posh["inventoryRows"]],
                         [("M", "", 2), ("S", "ROW-S", 1), ("L", None, 1)])
        rows = kept["ebay_specifics"]["variations"]["rows"]
        self.assertEqual([(row["sku"], row["quantity"]) for row in rows], [("VAR-M", 3), ("", 1)])
        self.assertEqual(kept["mercari_specifics"], {})

    def test_a_replaced_or_removed_block_keeps_its_sku(self):
        saved = {"depop_specifics": {"sku": "DEP-1", "material": ["Cotton"]}, "etsy_specifics": {"sku": "ETSY-1"}}
        kept = keep_trusted_skus({"depop_specifics": None}, saved)
        self.assertEqual(kept["depop_specifics"], {"sku": "DEP-1"})
        self.assertEqual(kept["etsy_specifics"], {"sku": "ETSY-1"})

    def test_a_dropped_marketplace_block_reports_only_the_fields_with_saved_sku_rows(self):
        variations = {"aspects": ["Size"], "rows": [{"values": {"Size": "S"}, "sku": "A"}]}
        sizes = [{"sizeId": "M", "sku": "B"}]
        saved = {
            "ebay_specifics": {"sku": "EBAY-1", "brand": "Nike", "variations": variations},
            "poshmark_specifics": {"sizes": sizes},
            "depop_specifics": {"sku": "DEPOP-1", "material": ["Cotton"]},
        }
        for wrote in ({}, dict.fromkeys(saved), dict.fromkeys(saved, "invalid"), dict.fromkeys(saved, {})):
            with self.subTest(wrote=wrote):
                names: list[str] = []
                self.assertEqual(keep_trusted_skus(wrote, saved, kept=names), {
                    "ebay_specifics": {"sku": "EBAY-1", "variations": variations},
                    "poshmark_specifics": {"sizes": sizes},
                    "depop_specifics": {"sku": "DEPOP-1"},
                })
                self.assertEqual(names, ["eBay variations", "Poshmark sizes"])

    def test_a_row_is_matched_by_its_values_in_any_key_order(self):
        saved = {"ebay_specifics": {"variations": {"rows": [
            {"values": {"Size": "M", "Color": "Red"}, "sku": "V1"}]}}}
        kept = keep_trusted_skus({"ebay_specifics": {"variations": {"rows": [
            {"values": {"Color": "Red", "Size": "M"}, "sku": "V1", "id": "new"}]}}}, saved)
        self.assertEqual(kept["ebay_specifics"]["variations"]["rows"][0]["sku"], "V1")

    def test_a_dropped_parent_keeps_its_nested_skus(self):
        saved = {"ebay_specifics": {"variations": {"sku": "BASE", "enabled": True}, "brand": "Nike"}}
        names: list[str] = []
        kept = keep_trusted_skus({"ebay_specifics": {"brand": "Nike"}}, saved, kept=names)
        self.assertEqual(kept["ebay_specifics"], {"brand": "Nike", "variations": {"sku": "BASE", "enabled": True}})
        self.assertEqual(names, [])

    def test_private_bookkeeping_keyed_by_path_is_not_a_sku(self):
        evidence = {"depop_specifics.sku": {"value": "x", "quote": "y"}}
        kept = keep_trusted_skus({"_native_field_evidence": evidence, "title": "Tee"}, {})
        self.assertIs(kept["_native_field_evidence"], evidence)

    def test_only_a_value_the_seller_typed_next_to_the_word_sku_is_allowed(self):
        self.assertTrue(seller_typed_sku("sku: bin4-001")("bin4-001"))
        self.assertFalse(seller_typed_sku("Size M. Add a SKU")("M"))
        self.assertFalse(seller_typed_sku("Make it size M; also a sku")("M"))
        typed = seller_typed_sku("Set the SKU to BIN4-001 please")
        self.assertTrue(typed("BIN4-001"))
        self.assertFalse(typed("BIN4-00"))
        self.assertFalse(typed("BIN4-001-M"))
        self.assertFalse(typed(""))
        self.assertFalse(seller_typed_sku("Add a SKU")("NIKE-M"))
        self.assertFalse(seller_typed_sku("Set the brand to Nike")("Nike"))
        ask_chat = ('Fill these fields. Reply with JSON in this exact shape:\n'
                    '{"missing_fields":[{"marketplace":"general","field":"SKU","value":"ABC-1"}]}')
        self.assertFalse(seller_typed_sku(ask_chat)("ABC-1"))


class ReviewedGapsTest(unittest.TestCase):
    def test_the_typed_value_must_match_exactly_and_directly_follow_sku(self):
        self.assertFalse(seller_typed_sku("Set the SKU to bin4-001")("BIN4-001"))
        self.assertFalse(seller_typed_sku("Set the SKU to A1 and size to M")("M"))
        self.assertFalse(seller_typed_sku("Make up a SKU for this Nike tee")("Nike"))
        self.assertFalse(seller_typed_sku("Don't set the SKU to A1")("A1"))
        self.assertFalse(seller_typed_sku("Set the SKU to A/1")("A"))
        self.assertTrue(seller_typed_sku("Change the SKU from OLD-1 to NEW-2")("NEW-2"))
        for message, value in (
            ("The SKU is wrong, pick a new one", "wrong"), ("Set the SKU to something unique", "something"),
            ("stop using SKU B2", "B2"), ("No SKU: A1", "A1"), ("Is the SKU A1?", "A1"), ("The wrong SKU is A1", "A1"),
            ("The SKU is A1?", "A1"), ("price 20 for my SKU", "20"), ("Set the SKU to BIN 4", "BIN"),
            ("SKU is A1+B", "A1"), ("Set SKU to A1:B", "A1"), ("Set the Vinted SKU to A1", "A1"),
            ("Set the SKU to A1 on Facebook", "A1"), ("On Depop set the SKU to A1", "A1"),
            ("SKU is not A1", "not A1"), ("SKU: 5 digits", "5 digits"), ("use photo 2 for SKU", "photo 2"),
            ("if it sells, set SKU to A1", "A1"), ("set the sku to A, 1", "A"),
        ):
            with self.subTest(message=message):
                self.assertFalse(seller_typed_sku(message)(value))
        self.assertTrue(seller_typed_sku("Can you set the SKU to A1?")("A1"))
        self.assertTrue(seller_typed_sku("Set the SKU: A1")("A1"))
        self.assertTrue(seller_typed_sku("Set the SKU to BIN-4.")("BIN-4"))
        self.assertTrue(seller_typed_sku("Use A1 as the SKU")("A1"))
        self.assertTrue(seller_typed_sku("SKU: A-2. Thanks!")("A-2"))

    def test_a_typed_general_sku_leaves_marketplace_skus_alone(self):
        saved = {"sku": "OLD", "depop_specifics": {"sku": ""}, "poshmark_specifics": {"poshmarkSku": "P"}}
        wrote = {"sku": "A1", "depop_specifics": {"sku": "A1"}, "poshmark_specifics": {"poshmarkSku": "A1"}}
        kept = keep_trusted_skus(wrote, saved, allowed=seller_typed_sku("Set the SKU to A1"))
        self.assertEqual(kept, {**saved, "sku": "A1"})
        for message in ("Set the Depop SKU to A1", "Set the SKU on Depop to A1", "Set the SKU to A1 on Depop"):
            with self.subTest(message=message):
                kept = keep_trusted_skus(wrote, saved, allowed=seller_typed_sku(message))
                self.assertEqual(kept, {**saved, "depop_specifics": {"sku": "A1"}})

    def test_a_blank_the_model_adds_does_not_hide_the_general_sku(self):
        kept = keep_trusted_skus({"sku": "A1", "depop_specifics": {"sku": ""},
                                  "poshmark_specifics": {"poshmarkSku": ""}}, {"sku": "A1"})
        self.assertEqual(kept, {"sku": "A1", "depop_specifics": {}, "poshmark_specifics": {}})

    def test_a_renamed_row_keeps_its_sku(self):
        saved = {"ebay_specifics": {"variations": {"rows": [
            {"values": {"Size": "M"}, "sku": "A"}, {"values": {"Size": "L"}, "sku": "B"}]}}}
        kept = keep_trusted_skus({"ebay_specifics": {"variations": {"rows": [
            {"values": {"Size": "Medium"}, "sku": "X"}, {"values": {"Size": "L"}, "sku": "B"}]}}}, saved)
        # A swapped row may be another item, so its SKU is neither moved nor lost.
        self.assertEqual(kept, saved)
        alone = {"x_specifics": {"rows": [{"sizeId": "M", "sku": "A"}]}}
        kept = keep_trusted_skus({"x_specifics": {"rows": [{"sizeId": "L", "sku": "X"}]}}, alone)
        self.assertEqual(kept, {"x_specifics": {"rows": [{"sizeId": "L", "sku": "A"}]}})

    def test_rows_with_skus_survive_deletes_and_renames(self):
        def listing(*sizes):
            return {"ebay_specifics": {"variations": {
                "aspects": ["Size"], "rows": [{"values": {"Size": size}, "quantity": 1, "sku": sku} for size, sku in sizes]}}}

        saved = listing(("S", "A"), ("M", "B"), ("L", ""))
        for name, rows in {
            "delete": (("S", "A"), ("L", "")), "rename and delete": (("Small", "A"), ("M", "B")),
            "rename and add": (("Small", "A"), ("M", "B"), ("L", ""), ("XL", "")),
            "swap sizes": (("XL", "A"), ("M", "B"), ("L", "")), "repeat": (("S", "A"), ("S", "A"), ("L", "")),
        }.items():
            with self.subTest(name):
                wrote = listing(*rows)
                wrote["ebay_specifics"]["variations"]["aspects"] = ["Color"]
                wrote["ebay_specifics"]["brand"] = "Nike"
                names: list[str] = []
                kept = keep_trusted_skus(wrote, saved, kept=names)
                self.assertEqual(kept["ebay_specifics"], {**saved["ebay_specifics"], "brand": "Nike"})
                self.assertEqual(names, ["eBay variations"])
        for rows in ("none", {"a": 1}, 3):
            wrote = {"ebay_specifics": {"variations": {"aspects": ["Size"], "rows": rows}}}
            self.assertEqual(keep_trusted_skus(wrote, saved), saved)
        plain: list[str] = []
        keep_trusted_skus({"title": "Tee"}, {"depop_specifics": {"sku": "D"}}, kept=plain)
        self.assertEqual(plain, [])  # only the SKU came back, no rows
        # Rows without a SKU can still go, and new ones come without a SKU.
        names = []
        kept = keep_trusted_skus(listing(("M", "B"), ("S", "A"), ("XL", "X")), saved, kept=names)
        self.assertEqual(names, [])
        self.assertEqual([(row["values"]["Size"], row.get("sku")) for row in kept["ebay_specifics"]["variations"]["rows"]],
                         [("M", "B"), ("S", "A"), ("XL", None)])

    def test_rows_without_a_known_id_do_not_trade_skus(self):
        saved = {"x_specifics": {"rows": [{"size": "S", "sku": "1"}, {"size": "M", "sku": "2"}]}}
        swapped = {"x_specifics": {"rows": saved["x_specifics"]["rows"][::-1]}}
        self.assertEqual(keep_trusted_skus(swapped, saved), swapped)
        for rows in (["x"], [None], [1], [{"size": "S"}, {"size": "L"}]):
            self.assertEqual(keep_trusted_skus({"x_specifics": {"rows": rows}}, saved), saved)
        alone = {"x_specifics": {"rows": [{"sizeId": "S", "sku": "1"}]}}
        self.assertEqual(keep_trusted_skus({"x_specifics": {"rows": ["x"]}}, alone), alone)

    def test_a_marketplace_sku_is_not_every_rows_sku(self):
        saved = {"ebay_specifics": {"rows": [{"values": {"Size": "M"}, "sku": "1"}]}}
        wrote = {"ebay_specifics": {"rows": [{"values": {"Size": "M"}, "sku": "A1"}]}}
        self.assertEqual(keep_trusted_skus(wrote, saved, allowed=seller_typed_sku("Set the eBay SKU to A1")), saved)

    def test_refusals_and_placeholders_never_give_a_sku(self):
        for message, value in (
            ("Do not\nset the SKU to A1", "A1"), ("Don't do this:\n\nSKU: A1", "A1"), ("Never mind.\nSKU: A1", "A1"),
            ("For example:\nset the SKU to A1", "A1"), ("Set the SKU to A1.\nActually, don't", "A1"),
            ("Set the SKU to A1\nSet the SKU to B2", "A1"), ("Set the SKU to A1\nSet the SKU to B2", "B2"),
            ("SKU: TBD", "TBD"), ("SKU: 'TBD'", "TBD"), ("SKU: N/A", "N/A"), ("The SKU is WRONG", "WRONG"),
            ("SKU: TBD1", "TBD1"), ("Use 5-digit for SKU", "5-digit"), ("SKU: XXX-000", "XXX-000"), ("SKU: <sku1>", "<sku1>"),
            ("Is this right?\nSKU: A1\nIf so, leave it", "A1"), ("> SKU: A1", "A1"),
            ("Would it help to have a SKU?\nlike\nSKU: A1", "A1"),
        ):
            with self.subTest(message=message):
                self.assertFalse(seller_typed_sku(message)(value))
                if "B2" not in message:  # a reviewed change may cover several listings
                    self.assertFalse(typed_verbatim(value, message))
        for message, value in (
            ("Set the SKU to A1\nNah, scratch that", "A1"), ("Can you set the SKU to A1? Nope.", "A1"),
            ("Nobody should\nset the SKU to A1", "A1"), ("You said:\nSKU: A1", "A1"), ("```\nSKU: A1\n```", "A1"),
            ("Shorten the title.\nSKU: A1", "A1"), ("SKU: 'your SKU here'", "your SKU here"), ("SKU: your-sku-123", "your-sku-123"),
            ('SKU: "whatever"', "whatever"), ("SKU: ####1", "####1"), ("Keep the SKU and set the brand to Nike", "Nike"),
            ("set anything but the SKU to A1", "A1"), ("the seller refused SKU to A1", "A1"),
            ("the customer can't SKU to A1", "A1"), ("SKU is 5-digit-code", "5-digit-code"), ("SKU to TBD:1", "TBD:1"),
            ("SKU is 'NONE-YET'", "NONE-YET"), ("SKU is 'WRONG'", "WRONG"), ("SKU is wrong1", "wrong1"),
            ("Leave the SKU alone, set the price to 10", "10"), ("Find the listing whose SKU is A1", "A1"),
        ):
            with self.subTest(message=message):
                self.assertFalse(seller_typed_sku(message)(value))
                self.assertFalse(typed_verbatim(value, message))
        self.assertFalse(seller_typed_sku("sku to" + " " * 60000)("A1"))
        for value in ("X-100", "0012", "0-12A", "N1", "12345"):
            self.assertTrue(seller_typed_sku(f"Set the SKU to {value}")(value), value)
        self.assertTrue(seller_typed_sku("SKU: A1\nDepop SKU: D-1")("D-1", "depop"))
        self.assertTrue(seller_typed_sku("Set the SKU to 'RED'")("RED"))

    def test_rows_that_look_alike_keep_their_own_skus(self):
        rows = [{"values": {}, "sku": "A"}, {"values": {}, "sku": "B"}]
        saved = {"ebay_specifics": {"variations": {"rows": rows}}}
        self.assertEqual(keep_trusted_skus(saved, saved), saved)
        more = {"ebay_specifics": {"variations": {"rows": [*rows, {"values": {}, "sku": "A"}]}}}
        kept = keep_trusted_skus(more, saved)["ebay_specifics"]["variations"]["rows"]
        self.assertEqual([row.get("sku") for row in kept], ["A", "B", None])

    def test_a_repeated_row_does_not_take_another_rows_sku(self):
        saved = {"x_specifics": {"rows": [{"sizeId": "S", "sku": "1"}, {"sizeId": "M", "sku": "3"}]}}
        kept = keep_trusted_skus({"x_specifics": {"rows": [{"sizeId": "S"}, {"sizeId": "S"}]}}, saved)
        self.assertEqual(kept, saved)

    def test_a_reviewed_sku_must_be_typed_in_a_sentence_about_skus(self):
        self.assertTrue(typed_verbatim("A-13", "Set the jeans SKU to A-13"))
        for message, value in (("fix the Nike jacket. Add SKUs", "Nike"), ("do not use SKU A1", "A1"),
                               ("the SKU has 5 digits", "5"), ("remove SKU A1", "A1")):
            self.assertFalse(typed_verbatim(value, message))

    def test_a_sku_under_another_name_is_still_a_sku(self):
        self.assertEqual(keep_trusted_skus({"ebay_specifics": {"customLabel": "X", "SKU Number": "X"}}, {}),
                         {"ebay_specifics": {}})

    def test_dropped_rows_with_saved_skus_come_back(self):
        saved = {"ebay_specifics": {"variations": {"enabled": True, "rows": [
            {"values": {"Size": "M"}, "quantity": 1, "sku": "V1"}]}}}
        for block in ({}, {"variations": None}, {"variations": {"enabled": True}},
                      {"variations": {"enabled": True, "rows": []}}):
            with self.subTest(block=block):
                self.assertEqual(keep_trusted_skus({"ebay_specifics": block}, saved), saved)


class ListingSkuTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.enterContext(worker_sessions(engine))
        self.db = sessionmaker(bind=engine)()
        self.addCleanup(self.db.close)
        self.conv = ConversationRepo(self.db).create(title="New Listing")

    def latest(self) -> dict:
        return ListingRepo(self.db).get_revisions(self.conv.id)[0].listing_json

    def save(self, listing: dict) -> None:
        listing_persistence.save_revision(self.db, self.conv.id, listing, source="user_form")

    def chat(self, reply: str, user_message: str) -> bool:
        return chat_listing.apply_listing_payload(self.db, self.conv.id, reply, user_message=user_message)[1]

    # Generation

    def test_a_new_draft_without_a_seller_sku_stays_blank(self):
        saved = persist_generated_listing(self.db, self.conv.id, "", parsed={
            **LISTING, "sku": "MO-GOLD-S", "depop_specifics": {"sku": "MO-GOLD-S"},
            "poshmark_specifics": {"poshmarkSku": "MO-GOLD-S"}, "etsy_specifics": {"sku": "MO-1"},
        })
        self.assertNotIn("sku", saved)
        self.assertNotIn("sku", saved.get("depop_specifics") or {})
        self.assertFalse((saved.get("poshmark_specifics") or {}).get("poshmarkSku"))
        self.assertNotIn("sku", saved.get("etsy_specifics") or {})

    def test_regenerate_keeps_imported_and_seller_skus_and_marketplace_blanks(self):
        self.save({**LISTING, "sku": "IMPORTED-7", "depop_specifics": {"sku": ""},
                   "mercari_specifics": {"sku": "MERC-7"}})
        saved = persist_generated_listing(self.db, self.conv.id, "", parsed={
            **LISTING, "sku": "MO-GOLD-S", "depop_specifics": {"sku": "MO-GOLD-S"},
            "mercari_specifics": {"sku": "INVENTED"},
        })
        self.assertEqual(saved["sku"], "IMPORTED-7")
        self.assertEqual(saved["depop_specifics"].get("sku"), "")
        self.assertEqual(saved["mercari_specifics"].get("sku"), "MERC-7")

    def test_regenerate_cannot_clear_a_saved_sku(self):
        self.save({**LISTING, "sku": "IMPORTED-7", "depop_specifics": {"sku": "DEP-7"}})
        saved = persist_generated_listing(self.db, self.conv.id, "", parsed={**LISTING, "depop_specifics": {}})
        self.assertEqual(saved["sku"], "IMPORTED-7")
        self.assertEqual(saved["depop_specifics"].get("sku"), "DEP-7")

    def test_a_sku_cleared_in_item_details_stays_clear_on_regenerate(self):
        self.save({**LISTING, "sku": "OLD-1"})
        ConversationRepo(self.db).write_notes(self.conv.id, json.dumps({"sku": ""}))
        saved = persist_generated_listing(self.db, self.conv.id, "", parsed={**LISTING, "sku": "OLD-1"})
        self.assertNotIn("sku", saved)

    def test_gap_filling_after_generation_cannot_add_a_sku(self):
        async def fill(_provider, listing, **_kwargs):
            return {**listing, "sku": "GAP-SKU", "depop_specifics": {**(listing.get("depop_specifics") or {}),
                                                                       "sku": "GAP-SKU"}}

        reply = f"```json\n{json.dumps(LISTING)}\n```"
        with patch("anteroom.services.listing_generate._validation_blockers", return_value=[{"field": "x"}]), \
                patch("anteroom.services.listing_generate.fill_validation_gaps", AsyncMock(side_effect=fill)):
            saved = asyncio.run(persist_generated_listing_with_repair(self.conv.id, reply, object(),
                                                                      final_announce=False))
        self.assertNotIn("sku", saved)
        self.assertNotIn("sku", saved.get("depop_specifics") or {})
        self.db.expire_all()
        self.assertNotIn("sku", self.latest())

    # Chat

    def test_chat_naming_sku_without_its_value_saves_no_sku_in_any_reply_shape(self):
        replies = {
            "patch": '```json\n[{"op":"replace","path":"/sku","value":"NIKE-M"},'
                     '{"op":"add","path":"/depop_specifics/sku","value":"NIKE-M"}]\n```',
            "parent block": '```json\n[{"op":"replace","path":"/depop_specifics",'
                            '"value":{"material":["Wool"],"sku":"NIKE-M"}}]\n```',
            "fields": json.dumps({"fields": [{"path": "sku", "value": "NIKE-M"},
                                             {"path": "depop_specifics", "value": {"sku": "NIKE-M"}}]}),
            "missing fields": json.dumps({"missing_fields": [
                {"marketplace": "general", "field": "SKU", "value": "NIKE-M"},
                {"marketplace": "depop", "field": "SKU", "value": "NIKE-M"}]}),
            "full listing": f"```json\n{json.dumps({**LISTING, 'sku': 'NIKE-M', 'depop_specifics': {'sku': 'NIKE-M'}})}\n```",
        }
        for message in ("Add a SKU", "make up a sku for this", "What SKU should this have?"):
            for shape, reply in replies.items():
                for seller_sku in (None, "OLD-001"):
                    with self.subTest(message=message, shape=shape, seller_sku=seller_sku):
                        self.conv = ConversationRepo(self.db).create(title="SKU")
                        original = {**LISTING, "depop_specifics": {"material": ["Cotton"]}}
                        if seller_sku:
                            original["sku"] = seller_sku
                            original["depop_specifics"]["sku"] = seller_sku
                        self.save(original)
                        self.chat(reply, message)
                        listing = self.latest()
                        self.assertEqual(listing.get("sku"), seller_sku)
                        self.assertEqual((listing.get("depop_specifics") or {}).get("sku"), seller_sku)

    def test_chat_cannot_clear_a_saved_sku(self):
        replies = (
            '```json\n[{"op":"remove","path":"/sku"},{"op":"replace","path":"/depop_specifics/sku","value":""}]\n```',
            json.dumps({"fields": [{"path": "sku", "clear": True}, {"path": "depop_specifics.sku", "value": ""}]}),
            json.dumps({"missing_fields": [{"marketplace": "general", "field": "SKU", "value": ""}]}),
        )
        for reply in replies:
            with self.subTest(reply=reply[:40]):
                self.conv = ConversationRepo(self.db).create(title="SKU")
                self.save({**LISTING, "sku": "OLD-001", "depop_specifics": {"sku": "DEP-1"}})
                self.chat(reply, "clear the sku")
                self.assertEqual(self.latest()["sku"], "OLD-001")
                self.assertEqual(self.latest()["depop_specifics"]["sku"], "DEP-1")

    def test_chat_keeps_a_deliberate_marketplace_blank(self):
        self.save({**LISTING, "sku": "OLD-001", "depop_specifics": {"sku": "", "material": ["Cotton"]}})
        self.chat('```json\n[{"op":"replace","path":"/depop_specifics/sku","value":"OLD-001"},'
                  '{"op":"replace","path":"/title","value":"Tee"}]\n```', "Shorten the title")
        listing = self.latest()
        self.assertEqual(listing["title"], "Tee")
        self.assertEqual(listing["depop_specifics"]["sku"], "")

    def test_chat_says_when_rows_with_skus_were_kept_as_saved(self):
        variations = {"aspects": ["Size"], "rows": [{"values": {"Size": "S"}, "quantity": 1, "sku": "A"},
                                                     {"values": {"Size": "M"}, "quantity": 1, "sku": "B"}]}
        replies = (
            '```json\n[{"op":"remove","path":"/ebay_specifics/variations/rows/0"}]\n```',
            json.dumps({"fields": [{"path": "ebay_specifics.variations",
                                    "value": {"aspects": ["Size"], "rows": variations["rows"][1:]}}]}),
            '```json\n[{"op":"remove","path":"/ebay_specifics/variations"}]\n```',
        )
        for reply in replies:
            with self.subTest(reply=reply[:40]):
                self.conv = ConversationRepo(self.db).create(title="SKU")
                self.save({**LISTING, "ebay_specifics": {"variations": variations}})
                self.chat(reply, "remove the size S variation")
                self.assertEqual(self.latest()["ebay_specifics"]["variations"], variations)
                notes = [m.text for m in ConversationRepo(self.db).get_messages(self.conv.id) if m.role == "system"]
                self.assertTrue(any("Kept eBay variations as saved" in note and "editor" in note for note in notes), notes)

    def test_chat_reports_restored_rows_when_removing_marketplace_blocks(self):
        variations = {"aspects": ["Size"], "rows": [{"values": {"Size": "S"}, "quantity": 1, "sku": "A"}]}
        self.save({**LISTING, "ebay_specifics": {"brand": "Nike", "variations": variations},
                   "depop_specifics": {"sku": "DEP-1", "material": ["Cotton"]}})
        self.assertTrue(self.chat('```json\n[{"op":"remove","path":"/ebay_specifics"},'
                                  '{"op":"remove","path":"/depop_specifics"}]\n```',
                                  "Remove the eBay and Depop details"))
        self.assertEqual(self.latest()["ebay_specifics"]["variations"], variations)
        self.assertNotEqual(self.latest()["ebay_specifics"].get("brand"), "Nike")
        self.assertEqual(self.latest()["depop_specifics"]["sku"], "DEP-1")
        notes = [m.text for m in ConversationRepo(self.db).get_messages(self.conv.id) if m.role == "system"]
        self.assertEqual([note for note in notes if note.startswith("Kept ")], [
            "Kept eBay variations as saved because rows with SKUs were removed or renamed. Change those rows in the editor.",
        ])

    def test_chat_copies_the_exact_sku_the_seller_typed(self):
        replies = (
            '```json\n[{"op":"replace","path":"/sku","value":"BIN4-001"}]\n```',
            json.dumps({"fields": [{"path": "sku", "value": "BIN4-001"}]}),
            json.dumps({"missing_fields": [{"marketplace": "general", "field": "SKU", "value": "BIN4-001"}]}),
        )
        for reply in replies:
            with self.subTest(reply=reply[:40]):
                self.conv = ConversationRepo(self.db).create(title="SKU")
                self.save({**LISTING, "sku": "OLD-001"})
                self.chat(reply, "Set the SKU to BIN4-001")
                self.assertEqual(self.latest()["sku"], "BIN4-001")
                # A value near the typed one is still the model's.
                self.chat(reply.replace("BIN4-001", "BIN4-002"), "Set the SKU to BIN4-001")
                self.assertEqual(self.latest()["sku"], "BIN4-001")

    def test_regenerate_keeps_a_sku_the_seller_gave_chat(self):
        ConversationRepo(self.db).write_notes(self.conv.id, json.dumps({"sku": "A1"}))
        self.save({**LISTING, "sku": "A1"})
        self.chat('```json\n[{"op":"replace","path":"/sku","value":"B2"}]\n```', "Change the SKU from A1 to B2")
        self.assertEqual(self.latest()["sku"], "B2")
        saved = persist_generated_listing(self.db, self.conv.id, "", parsed=dict(LISTING))
        self.assertEqual(saved["sku"], "B2")

    def test_a_sku_given_in_chat_keeps_plain_text_item_notes(self):
        ConversationRepo(self.db).write_notes(self.conv.id, "Bought at estate sale")
        self.save({**LISTING, "sku": "A1"})
        self.chat('```json\n[{"op":"replace","path":"/sku","value":"B2"}]\n```', "Set the SKU to B2")
        notes = ConversationRepo(self.db).get(self.conv.id).notes
        self.assertIn("Bought at estate sale", notes)
        self.assertEqual(json.loads(notes)["sku"], "B2")

    def test_the_discovered_field_fill_cannot_write_a_sku(self):
        from anteroom.services import listing_field_gaps

        self.save({**LISTING, "sku": "A1"})
        patches = [{"marketplace": "general", "field": "SKU", "value": "X"},
                   {"marketplace": "depop", "field": "SKU", "value": "X"}]
        with patch.object(listing_field_gaps.RegistryService, "merge_learned_fields", lambda *a: None), \
                patch.object(listing_field_gaps, "collect_empty_discovered_fields", lambda *a: [{"field": "x"}]), \
                patch.object(listing_field_gaps, "_request_missing_field_values", AsyncMock(return_value=patches)):
            asyncio.run(listing_field_gaps.fill_listing_field_gaps(self.conv.id, self.latest(), object(), evidence=""))
        self.db.expire_all()
        self.assertEqual(self.latest()["sku"], "A1")
        self.assertNotIn("sku", self.latest().get("depop_specifics") or {})

    # Seller edits

    def test_the_seller_still_sets_and_clears_skus_directly(self):
        self.save({**LISTING, "sku": "OLD-001", "depop_specifics": {"sku": "DEP-1"}})
        save_listing_edit(self.conv.id, {**LISTING, "sku": "NEW-002", "depop_specifics": {"sku": ""}}, self.db)
        self.assertEqual(self.latest()["sku"], "NEW-002")
        self.assertEqual(self.latest()["depop_specifics"].get("sku", ""), "")
        save_listing_edit(self.conv.id, {**LISTING, "depop_specifics": {}}, self.db)
        self.assertFalse(self.latest().get("sku"))


if __name__ == "__main__":
    unittest.main()
