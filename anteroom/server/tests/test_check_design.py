"""scripts/check-design.py: each rule catches what DESIGN.md rules out and spares the allowed form."""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import importlib.util  # noqa: E402

spec = importlib.util.spec_from_file_location("check_design", SCRIPTS / "check-design.py")
assert spec and spec.loader
check_design = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_design)


def matches(rule: str, text: str) -> int:
    return len(check_design.RULES[rule][1].findall(text))


def test_colors_flag_hex_and_rgb_but_not_tokens_or_issue_numbers():
    assert matches("hardcoded-color", "color: #3fb950;") == 1
    assert matches("hardcoded-color", "background: rgba(0, 0, 0, 0.2);") == 1
    assert matches("hardcoded-color", "color: var(--success-foreground);") == 0
    assert matches("hardcoded-color", '"#1062 — Connect eBay"') == 0
    assert matches("hardcoded-color", 'href="#section-id"') == 0


def test_uppercase_flags_css_and_class_but_not_words_inside_names():
    assert matches("uppercase-label", "text-transform: uppercase;") == 1
    assert matches("uppercase-label", 'className="text-xs uppercase tracking-wide"') == 1
    assert matches("uppercase-label", "toUppercaseLabel()") == 0
    assert matches("uppercase-label", "normal-case") == 0


def test_weights_above_600_are_flagged():
    assert matches("heavy-weight", "font-weight: 700;") == 1
    assert matches("heavy-weight", 'className="font-bold"') == 1
    assert matches("heavy-weight", "font-weight: 600;") == 0
    assert matches("heavy-weight", 'className="font-semibold"') == 0


def test_native_controls_and_arbitrary_sizes():
    assert matches("native-control", '<select value={x}>') == 1
    assert matches("native-control", '<input type="checkbox" />') == 1
    assert matches("native-control", "<Select value={x}>") == 0
    assert matches("arbitrary-text-size", 'className="text-[13px]"') == 1
    assert matches("arbitrary-text-size", 'className="text-[0.8125rem]"') == 1
    assert matches("arbitrary-text-size", 'className="text-[.625rem]"') == 1
    assert matches("arbitrary-text-size", "font-size: 13px;") == 1
    assert matches("arbitrary-text-size", "font-size: 18px !important;") == 1
    assert matches("arbitrary-text-size", "font-size: clamp(12px, 1vw, 16px);") == 1
    assert matches("arbitrary-text-size", 'className="text-xs"') == 0
    assert matches("arbitrary-text-size", "font-size: var(--text-sm);") == 0
    assert matches("arbitrary-text-size", "font-size: inherit;") == 0
    assert matches("arbitrary-text-size", "--text-3xs: 0.625rem;") == 0
    assert matches("arbitrary-text-size", "--diffs-font-size: 12px;") == 0


def test_gradients_are_flagged():
    assert matches("gradient", "background: linear-gradient(red, blue);") == 1
    assert matches("gradient", 'className="bg-linear-to-r"') == 1


def test_brand_blue_accents_are_flagged_but_semantic_tokens_pass():
    assert matches("brand-blue-accent", 'className="bg-blue-600 text-white"') == 1
    assert matches("brand-blue-accent", 'className="ring-indigo-500 border-sky-400"') == 2
    assert matches("brand-blue-accent", 'className="bg-primary text-info-foreground ring-ring"') == 0
    assert matches("brand-blue-accent", "blue-500-helper") == 0


def test_purple_accents_are_flagged_but_semantic_tokens_pass():
    assert matches("purple-accent", 'className="bg-purple-600 text-violet-200"') == 2
    assert matches("purple-accent", 'className="from-fuchsia-500"') == 1
    assert matches("purple-accent", 'className="bg-primary text-foreground"') == 0


def test_ui_emojis_are_flagged_but_functional_checkmarks_pass():
    assert matches("ui-emoji", "<h2>🚀 Fast Performance</h2>") == 1
    assert matches("ui-emoji", "<p>✨ Smart Workflows</p>") == 1
    assert matches("ui-emoji", "<span>✓</span><span>✗</span><span>○</span>") == 0


def test_hype_copy_is_flagged_but_plain_copy_passes():
    assert matches("hype-copy", "<p>Supercharge your reselling workflow</p>") == 1
    assert matches("hype-copy", "<p>It's your command center to streamline listings</p>") == 2
    assert matches("hype-copy", "<p>List once across eBay, Poshmark, and Depop.</p>") == 0


def test_sparkles_icon_is_flagged_but_action_icons_pass():
    assert matches("sparkles-icon", 'import { SparklesIcon } from "lucide-react";') == 1
    assert matches("sparkles-icon", 'import { Sparkles } from "lucide-react";') == 1
    assert matches("sparkles-icon", "<SparklesIcon aria-hidden />") == 1
    assert matches("sparkles-icon", "<IconSparkles />") == 1
    assert matches("sparkles-icon", '<Sparkles className="size-4" />') == 1
    assert matches("sparkles-icon", "<WrenchIcon aria-hidden /><PenLineIcon aria-hidden />") == 0
    assert matches("sparkles-icon", "<p>Sparkles in direct sunlight</p>") == 0


