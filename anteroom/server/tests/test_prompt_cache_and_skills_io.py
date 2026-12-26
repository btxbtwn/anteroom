"""Regression tests for skill-file caching, prompt-identical Anthropic cache splitting, and chat rule loading."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from unittest.mock import patch

from anteroom.providers.chat_completions import (
    _ANTHROPIC_MIN_CACHE_PREFIX_CHARS,
    OpenRouterProvider,
    _with_anthropic_system_cache,
)
from anteroom.services.ai_key_catalog import KEY_PROVIDERS
from anteroom.services import catalog_index, chat_prompts, comp_research


def _write_skill_tree(root: Path, skill_body: str, comps_body: str) -> tuple[Path, Path]:
    list_this = root / "list-this"
    refs = list_this / "references"
    refs.mkdir(parents=True, exist_ok=True)
    skill_md = list_this / "SKILL.md"
    comps_md = refs / "comp-research.md"
    skill_md.write_text(skill_body, encoding="utf-8")
    comps_md.write_text(comps_body, encoding="utf-8")
    return skill_md, comps_md


def test_ranked_sections_reuses_cached_markdown_and_invalidates_on_change(tmp_path, monkeypatch):
    skill_md, _ = _write_skill_tree(
        tmp_path,
        "# List This\n\n## Vintage Denim Rules\nCheck selvedge stitching and pocket rivets.\n",
        "Shared\n\n## Sold comps\nSold body\n\n## Active listings\nActive body\n\n## Answer\nAnswer body\n",
    )
    monkeypatch.setattr(catalog_index, "skills_dir", lambda: tmp_path)
    catalog_index._cached_chunked_markdown.cache_clear()

    orig_read_text = Path.read_text
    reads: list[Path] = []

    def counting_read_text(self: Path, *args, **kwargs) -> str:
        if self.is_relative_to(tmp_path):
            reads.append(self)
        return orig_read_text(self, *args, **kwargs)

    with patch.object(Path, "read_text", counting_read_text):
        first = catalog_index._ranked_sections("vintage denim selvedge", budget=4000)
        assert "selvedge stitching" in first
        initial_reads = len(reads)
        assert initial_reads == 2  # SKILL.md + comp-research.md

        # Repeat calls with different queries reuse the cached parsed chunks with 0 disk reads.
        for i in range(5):
            again = catalog_index._ranked_sections(f"vintage denim rivets {i}", budget=4000)
            assert "selvedge stitching" in again
        assert len(reads) == initial_reads

        # Updating the file (size + mtime) invalidates only that file's cache entry.
        skill_md.write_text(
            "# List This\n\n## Vintage Denim Rules\nCheck chain-stitch hem and leather patch details.\n",
            encoding="utf-8",
        )
        st = skill_md.stat()
        os.utime(skill_md, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))

        updated = catalog_index._ranked_sections("vintage denim leather patch", budget=4000)
        assert "chain-stitch hem" in updated
        assert "selvedge stitching" not in updated
        assert len(reads) == initial_reads + 1


def test_ranked_sections_preserves_per_seller_pinned_formula_isolation(tmp_path, monkeypatch):
    _write_skill_tree(
        tmp_path,
        (
            "# List This\n\n"
            "## Seller A Exclusive Section\nUnique seller A guideline alpha.\n\n"
            "## Seller B Exclusive Section\nUnique seller B guideline beta.\n"
        ),
        "Shared\n\n## Sold comps\nSold\n\n## Active listings\nActive\n\n## Answer\nAnswer\n",
    )
    monkeypatch.setattr(catalog_index, "skills_dir", lambda: tmp_path)
    catalog_index._cached_chunked_markdown.cache_clear()

    # Seller A has Section A pinned -> Section A is excluded from ranked sections, Section B stays.
    with patch(
        "anteroom.services.skill_formulas.with_pinned_formulas",
        return_value="## Seller A Exclusive Section\nUnique seller A guideline alpha.",
    ):
        res_a = catalog_index._ranked_sections("Unique seller guideline alpha beta", budget=4000)
    assert "Unique seller A guideline alpha." not in res_a
    assert "Unique seller B guideline beta." in res_a

    # Seller B has Section B pinned -> cached markdown chunks are reused, yet Section B is excluded and Section A stays.
    with patch(
        "anteroom.services.skill_formulas.with_pinned_formulas",
        return_value="## Seller B Exclusive Section\nUnique seller B guideline beta.",
    ):
        res_b = catalog_index._ranked_sections("Unique seller guideline alpha beta", budget=4000)
    assert "Unique seller A guideline alpha." in res_b
    assert "Unique seller B guideline beta." not in res_b


def test_comps_search_prompt_caches_and_invalidates_on_change(tmp_path, monkeypatch):
    _, comps_md = _write_skill_tree(
        tmp_path,
        "# List This\n",
        (
            "Shared comps preamble.\n\n"
            "## Sold comps\nLook for sold prices v1.\n\n"
            "## Active listings\nLook for active prices v1.\n\n"
            "## Answer\nReturn JSON.\n"
        ),
    )
    monkeypatch.setattr(comp_research, "skills_dir", lambda: tmp_path)
    comp_research._cached_comps_search_prompt.cache_clear()

    orig_read_text = Path.read_text
    reads: list[Path] = []

    def counting_read_text(self: Path, *args, **kwargs) -> str:
        if self == comps_md:
            reads.append(self)
        return orig_read_text(self, *args, **kwargs)

    with patch.object(Path, "read_text", counting_read_text):
        sold_1 = comp_research.comps_search_prompt(comp_research.SOLD)
        active_1 = comp_research.comps_search_prompt(comp_research.ACTIVE)
        assert "Look for sold prices v1." in sold_1
        assert "Look for active prices v1." in active_1
        assert len(reads) == 2

        for _ in range(10):
            assert comp_research.comps_search_prompt(comp_research.SOLD) == sold_1
            assert comp_research.comps_search_prompt(comp_research.ACTIVE) == active_1
        assert len(reads) == 2

        comps_md.write_text(
            (
                "Shared comps preamble.\n\n"
                "## Sold comps\nLook for sold prices v2.\n\n"
                "## Active listings\nLook for active prices v2.\n\n"
                "## Answer\nReturn JSON.\n"
            ),
            encoding="utf-8",
        )
        st = comps_md.stat()
        os.utime(comps_md, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))

        assert "Look for sold prices v2." in comp_research.comps_search_prompt(comp_research.SOLD)
        assert "Look for active prices v2." in comp_research.comps_search_prompt(comp_research.ACTIVE)
        assert len(reads) == 4


def test_build_chat_messages_loads_skill_rules_once_with_existing_photo_analysis():
    class FakeMsg:
        def __init__(self, msg_id: str, role: str, text: str, fp: str | None = None):
            self.id = msg_id
            self.role = role
            self.text = text
            self.photo_fingerprint = fp

    class FakePhoto:
        def __init__(self, name: str):
            self.id = "photo-1"
            self.stored_filename = name
            self.checksum = "abc123"

    photos = [FakePhoto("p1.jpg")]
    fp = chat_prompts.photo_fingerprint(photos)
    analysis = (
        "Photo analysis:\n"
        "- brand: Levi's\n"
        "- item_type: Denim Jacket\n"
        "- size: M\n"
        "- color: Blue\n"
        "- condition: Pre-owned\n"
    )
    history = [FakeMsg("m1", "system", analysis, fp=fp)]

    async def fake_in_worker_session(fn, *args, **kwargs):
        if fn is chat_prompts._chat_inputs:
            return history, photos, "Bin A7"
        return "", "", ""

    async def fake_forms_prompt(_conv_id, _catalog):
        return ""

    load_calls: list[str] = []

    def fake_load_skill_rules(query: str = "", db=None) -> str:
        load_calls.append(query)
        return "RULES"

    with (
        patch("anteroom.database.in_worker_session", side_effect=fake_in_worker_session),
        patch.object(chat_prompts, "load_skill_rules", side_effect=fake_load_skill_rules),
        patch("anteroom.services.chat_forms.forms_prompt", side_effect=fake_forms_prompt),
    ):
        messages = asyncio.run(chat_prompts.build_chat_messages("conv-1", "Update the title"))

    assert len(load_calls) == 1
    assert "Levi's" in load_calls[0]
    assert "Update the title" in load_calls[0]
    assert isinstance(messages[0]["content"], str)


def test_anthropic_system_cache_splits_long_static_prefix_prompt_identically():
    static_prefix = "P" * (_ANTHROPIC_MIN_CACHE_PREFIX_CHARS + 500)
    suffix = "\n\n--- Additional listing rules ---\n\nPer-item rules\n\n--- This item ---\n\nItem facts"
    full = static_prefix + suffix
    original = [{"role": "system", "content": full}, {"role": "user", "content": "Generate"}]

    cached = _with_anthropic_system_cache(original)

    blocks = cached[0]["content"]
    assert len(blocks) == 2
    assert blocks[0] == {"type": "text", "text": static_prefix, "cache_control": {"type": "ephemeral"}}
    assert blocks[1] == {"type": "text", "text": suffix, "cache_control": {"type": "ephemeral"}}
    assert "".join(b["text"] for b in blocks) == full
    # Original message dict must remain an unmodified str.
    assert original[0]["content"] == full


def test_anthropic_system_cache_falls_back_to_this_item_boundary_when_long_enough():
    static_prefix = "R" * (_ANTHROPIC_MIN_CACHE_PREFIX_CHARS + 100)
    suffix = "\n\n--- This item ---\n\nItem facts"
    full = static_prefix + suffix

    blocks = _with_anthropic_system_cache([{"role": "system", "content": full}])[0]["content"]

    assert len(blocks) == 2
    assert blocks[0]["text"] == static_prefix
    assert blocks[1]["text"] == suffix
    assert blocks[0]["cache_control"] == {"type": "ephemeral"}
    assert blocks[1]["cache_control"] == {"type": "ephemeral"}
    assert "".join(b["text"] for b in blocks) == full


def test_anthropic_system_cache_keeps_single_block_when_prefix_below_threshold():
    short_prefix = "S" * 500
    full = short_prefix + "\n\n--- Additional listing rules ---\n\nExtra"

    blocks = _with_anthropic_system_cache([{"role": "system", "content": full}])[0]["content"]

    assert blocks == [{"type": "text", "text": full, "cache_control": {"type": "ephemeral"}}]


def test_openrouter_anthropic_wire_payload_splits_real_listing_and_field_fill_prompts():
    rules_gen = catalog_index.relevant_skill_rules(None, "vintage denim jacket size medium")
    gen_sys = f"{chat_prompts.LISTING_INSTRUCTIONS}\n\n--- Listing Rules ---\n\n{rules_gen}\n\n--- This item ---\n\nJacket"

    ff_rules = catalog_index.field_fill_rules(None, "ebay_specifics.size Women > Tops", etsy=True, ebay=True)
    ff_sys = f"--- Canonical listing rules ---\n{ff_rules}\n\nThe native fields..."

    provider = OpenRouterProvider(
        KEY_PROVIDERS["openrouter"], "sk-or", "anthropic/claude-haiku-5.5", "anthropic/claude-haiku-5.5",
    )

    for sys_prompt in (gen_sys, ff_sys):
        body = provider._body(
            [{"role": "system", "content": sys_prompt}, {"role": "user", "content": "Go"}],
            "anthropic/claude-haiku-5.5",
        )
        blocks = body["messages"][0]["content"]
        assert len(blocks) == 2
        assert len(blocks[0]["text"]) >= _ANTHROPIC_MIN_CACHE_PREFIX_CHARS
        assert blocks[0]["cache_control"] == {"type": "ephemeral"}
        assert blocks[1]["cache_control"] == {"type": "ephemeral"}
        assert "".join(b["text"] for b in blocks) == sys_prompt

    # Verify non-Anthropic OpenRouter models keep plain string content.
    gemini_body = provider._body(
        [{"role": "system", "content": gen_sys}, {"role": "user", "content": "Go"}],
        "google/gemini-3.5-flash-lite",
    )
    assert gemini_body["messages"][0]["content"] == gen_sys
    # Verify wire serialization is valid JSON.
    assert json.loads(json.dumps(body))["messages"][0]["content"][0]["type"] == "text"
