from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from anteroom.services import listing_persistence
from anteroom.database import Base
from anteroom.models.catalog import CategorySchema
from anteroom.models.conversation import Conversation
from anteroom.models.fill_log import FillLogEntry  # noqa: F401
from anteroom.models.job import Job  # noqa: F401
from anteroom.models.registry import FieldRegistry  # noqa: F401
from anteroom.services import chat_prompts
from anteroom.services.listing_generate import collect_provider_text, repair_listing_json


class ListingPromptOrderTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine)()
        self.conv = Conversation(title="Blouse")
        self.db.add(self.conv)
        self.db.add(CategorySchema(
            general_path="Clothing > Tops",
            marketplace="etsy",
            category_path="Clothing > Tops > Blouses",
            fields=[
                {"label": "Pattern", "required": True, "options": ["Solid", "Floral"]},
                {"label": "Holiday", "required": False},
            ],
        ))
        self.db.commit()
        listing_persistence.save_revision(self.db,
            self.conv.id,
            {"category_path": "Clothing > Tops", "etsy_specifics": {"pattern": "Solid"}},
            source="category_analysis",
        )

    def test_static_rules_lead_and_item_evidence_follows(self):
        messages = chat_prompts.listing_generation_messages(
            "RULES-BLOCK", "SELLER-DETAILS", "Photo analysis:\n- brand: Zara", self.db, self.conv.id,
            comps_text="COMPS-BLOCK", photo_count=3,
        )
        content = messages[0]["content"]
        self.assertTrue(content.startswith(chat_prompts.LISTING_INSTRUCTIONS))
        rules = content.index("RULES-BLOCK")
        item = content.index("--- This item ---")
        self.assertLess(rules, item)
        for marker in ("uploaded 3 product photo", "SELLER-DETAILS", "brand: Zara", "COMPS-BLOCK", "Saved listing JSON"):
            self.assertGreater(content.index(marker), item)

    def test_empty_discovered_fields_are_listed_for_one_pass_fill(self):
        content = chat_prompts.listing_generation_messages("R", "", "", self.db, self.conv.id)[0]["content"]
        section = content[content.index("--- Discovered fields still empty ---"):]
        self.assertIn("- etsy: Holiday", section)
        self.assertNotIn("Pattern", section)

    def test_placeholder_title_is_not_shown_as_a_saved_title(self):
        # Category analysis seeds "Draft listing" so the draft has a title to start from. A model
        # that reads it as the seller's saved title keeps it instead of writing one.
        from anteroom.services.generation_schema import seed_general_fields

        listing_persistence.save_revision(
            self.db, self.conv.id, seed_general_fields({"category_path": "Clothing > Tops"}), source="category_analysis",
        )
        content = chat_prompts.listing_generation_messages("R", "", "", self.db, self.conv.id)[0]["content"]
        saved = content[content.index("Saved listing JSON"):].splitlines()[0]
        self.assertNotIn("Draft listing", saved)
        self.assertNotIn('"title"', saved)
        self.assertIn("Always write a new title", content)

    def test_real_title_is_still_shown_in_the_saved_listing(self):
        listing_persistence.save_revision(
            self.db, self.conv.id, {"category_path": "Clothing > Tops", "title": "Zara M Boho Blouse White"},
            source="user_form",
        )
        content = chat_prompts.listing_generation_messages("R", "", "", self.db, self.conv.id)[0]["content"]
        self.assertIn("Zara M Boho Blouse White", content[content.index("Saved listing JSON"):])

    def test_placeholder_seed_keeps_existing_draft_name(self):
        from anteroom.services.generation_schema import seed_general_fields

        self.conv.title = "A7-1"
        self.db.commit()
        listing_persistence.save_revision(
            self.db, self.conv.id, seed_general_fields({"category_path": "Clothing > Tops"}),
            source="category_analysis",
        )
        self.db.expire_all()
        self.assertEqual(self.db.get(Conversation, self.conv.id).title, "A7-1")

    def test_prompt_requires_general_color_options(self):
        rules = chat_prompts.load_skill_rules("navy tee", self.db)
        self.assertIn("MUST be an exact general color value", rules)
        self.assertIn("Navy → **Blue**", rules)

    def test_first_generation_receives_required_flags_and_exact_allowed_options(self):
        listing_persistence.save_revision(self.db, self.conv.id, {"category_path": "Clothing > Tops"}, source="category_analysis")
        content = chat_prompts.listing_generation_messages("R", "", "", self.db, self.conv.id)[0]["content"]
        section = content[content.index("--- Discovered fields still empty ---"):]
        self.assertIn('etsy: Pattern (required) — allowed options: ["Solid", "Floral"]', section)

    def test_api_schema_options_reach_first_generation_and_large_lists_are_bounded(self):
        from anteroom.services.vendoo_specifics import FieldSpec

        spec = FieldSpec("style", display="Style", required=True, options={
            **{str(i): f"Other option {i}" for i in range(200)},
            "floral": "Floral Blouse", "none": "Does Not Apply",
        })
        with (
            patch("anteroom.services.listing_field_gaps.listing_category_ids", return_value={"ebay": "123"}),
            patch("anteroom.services.listing_field_gaps.load_fields", return_value={"style": spec}),
        ):
            content = chat_prompts.listing_generation_messages(
                "R", "", "Photo analysis:\n- style: Floral Blouse", self.db, self.conv.id,
            )[0]["content"]
        section = content[content.index("--- Discovered fields still empty ---"):]
        self.assertIn("ebay: Style (required)", section)
        self.assertIn("Floral Blouse", section)
        self.assertIn("relevant subset", section)
        self.assertLess(section.count("Other option"), 30)


class _QuickProvider:
    def __init__(self):
        self.quick_calls = 0
        self.chat_calls = 0

    async def quick_chat(self, messages):
        self.quick_calls += 1
        yield '```json\n{"title": "Fixed", "price": 20}\n```'

    async def chat(self, messages, stream=True):
        self.chat_calls += 1
        yield "slow"


class _PlainProvider:
    async def chat(self, messages, stream=True):
        yield "plain"


class QuickRepairTest(unittest.TestCase):
    def test_json_repair_uses_quick_path(self):
        provider = _QuickProvider()
        parsed = asyncio.run(repair_listing_json(provider, '```json\n{"title": "Broken", "price": 20,,\n```'))
        self.assertEqual(parsed["title"], "Fixed")
        self.assertEqual((provider.quick_calls, provider.chat_calls), (1, 0))

    def test_providers_without_quick_path_use_chat(self):
        self.assertEqual(asyncio.run(collect_provider_text(_PlainProvider(), [], quick=True)), "plain")


class CodexPayloadTest(unittest.TestCase):
    def test_payload_carries_prompt_cache_key(self):
        from anteroom.providers import chatgpt_codex

        with patch.object(chatgpt_codex, "resolved_chatgpt_models", return_value=("gpt-5.5", "gpt-5.5")), \
                patch.object(chatgpt_codex, "resolved_chatgpt_reasoning", return_value="low"):
            provider = chatgpt_codex.ChatGPTCodexProvider()
        payload = provider._payload([{"role": "user", "content": "hi"}], "gpt-5.5", True)
        self.assertEqual(payload["prompt_cache_key"], chatgpt_codex.PROMPT_CACHE_KEY)
