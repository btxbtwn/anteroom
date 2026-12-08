from __future__ import annotations

import unittest

from anteroom.services.category_lookup import condense_category_search_query


class StatedDepartmentTest(unittest.TestCase):
    """The vision pass states who an item is cut for; the query must use it.

    A women's tee routinely names no department in its brand, size or style,
    and "Women's Clothing > Tops" shares no word with "T-Shirt" — so without
    this the correct category cannot be ranked at all.
    """

    ANALYSIS = (
        "Photo analysis:\n- brand: Belle\n- size: Small\n- color: Black\n"
        "- style: Graphic Scoop Neck Tee\n- department: Women\n- category: T-Shirt"
    )

    def test_department_reaches_the_query(self):
        query = condense_category_search_query(self.ANALYSIS).lower()
        self.assertIn("women", query)

    def test_department_survives_a_garment_that_names_no_gender(self):
        # Nothing here says "women" except the department line.
        self.assertNotIn("women", self.ANALYSIS.replace("- department: Women", "").lower())
        self.assertIn("women", condense_category_search_query(self.ANALYSIS).lower())

    def test_stated_department_beats_a_stray_word(self):
        analysis = (
            "Photo analysis:\n- style: Tee from the men's floor of a department store\n"
            "- department: Women\n- category: T-Shirt"
        )
        query = condense_category_search_query(analysis).lower()
        # "men" is a substring of "women", so check the department token itself.
        self.assertEqual(query.split()[0], "women")

    def test_girls_and_boys_are_departments_too(self):
        for stated, expected in (("Girls", "girls"), ("Boys", "boys")):
            analysis = f"Photo analysis:\n- department: {stated}\n- category: T-Shirt"
            self.assertIn(expected, condense_category_search_query(analysis).lower())

    def test_no_department_line_still_works(self):
        analysis = "Photo analysis:\n- category: Women's T-Shirt"
        self.assertIn("women", condense_category_search_query(analysis).lower())

    def test_unisex_takes_men_but_unisex_kids_does_not(self):
        adult = "Photo analysis:\n- department: Unisex\n- category: T-shirt"
        kids = "Photo analysis:\n- department: Unisex Kids\n- category: T-shirt"
        self.assertEqual(condense_category_search_query(adult).split()[0], "men")
        self.assertNotIn("men", condense_category_search_query(kids).lower().split())

    def test_short_sleeve_is_not_shorts(self):
        # A short-sleeve tee's query came out "Short shirt", and eBay's only
        # candidate was Uniforms > Pants & Shorts.
        analysis = (
            "Photo analysis:\n- style: Short-sleeve crewneck graphic tee\n"
            "- department: Unisex\n- category: T-shirt"
        )
        query = condense_category_search_query(analysis).lower()
        self.assertNotIn("short", query.split())
        self.assertIn("t-shirt", query)


if __name__ == "__main__":
    unittest.main()


class EveryVisionProviderAsksForDepartmentTest(unittest.TestCase):
    """Adding a field to one provider's prompt is not adding it.

    The department was added to two providers and missed on the third, and
    the third was the one the app had switched to — so the analysis came back
    without it and the category query lost its department again. Every
    provider now sends the one prompt in ``photo_analysis.py``.
    """

    def test_every_provider_sends_the_shared_prompt(self):
        from pathlib import Path

        providers = Path(__file__).resolve().parents[1] / "anteroom" / "providers"
        self.assertIn("- department:", (providers / "photo_analysis.py").read_text(encoding="utf-8"))
        self.assertIn("PHOTO_ANALYSIS_SYSTEM", (providers / "base.py").read_text(encoding="utf-8"))
        missing = [
            path.name
            for path in (
                providers / "xiaomi_mimo.py",
                providers / "chatgpt_codex.py",
                providers / "cursor_agent.py",
                providers / "claude_agent.py",
                providers / "chat_completions.py",
                providers / "anthropic_api.py",
            )
            if "PHOTO_ANALYSIS_SYSTEM" not in (text := path.read_text(encoding="utf-8"))
            and "photo_analysis_messages(" not in text
        ]
        self.assertEqual(missing, [], f"vision prompts not using the shared prompt: {missing}")
