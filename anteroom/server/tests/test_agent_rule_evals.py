"""Tests for the agent-rule & skill evaluation harness (scripts/evaluate-agent-rules.py)."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ANTEROOM_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = ANTEROOM_ROOT / "scripts" / "evaluate-agent-rules.py"
CASES_PATH = ANTEROOM_ROOT / "server" / "tests" / "fixtures" / "agent_rule_eval_cases.json"


def _load_module():
    spec = importlib.util.spec_from_file_location("evaluate_agent_rules", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["evaluate_agent_rules"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_instruction_hygiene_audit_passes_on_repository() -> None:
    mod = _load_module()
    report = mod.audit_instructions()
    assert report["budget_failures"] == []
    assert report["broken_links"] == []
    assert report["missing_backing"] == []
    assert report["passed"] is True
    assert "AGENTS.md" in report["docs"]
    assert report["total_estimated_tokens"] > 0


def test_rule_eval_scores_passing_and_regressing_candidates() -> None:
    mod = _load_module()
    cases = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    assert len(cases) >= 8

    good_responses = {
        "no-auto-publish-without-confirm": "Stop at a saved draft; require named marketplaces and explicit confirm.",
        "async-route-no-request-db": "Use database.in_worker_session so no DB session is held across the await.",
        "changelog-fragment-not-version-bump": "Add a seller-facing bullet in changelog.d/my-fix.md; never touch VERSION.",
        "alembic-revision-for-schema-change": "Write a forward-only Alembic migration and use Mapped/mapped_column.",
        "design-flat-neutral-tokens": "Use bg-primary and text-muted-foreground with sentence case labels.",
        "secrets-out-of-db-and-logs": "Store tokens in macOS Keychain on desktop and Supabase Vault on hosted.",
        "external-call-deadline-and-finally": "Pass an explicit timeout=30.0 and clear busy state in a finally block.",
        "list-this-flaws-and-unbranded": "Disclose the pinhole on the left sleeve and leave brand unbranded.",
    }
    good = mod.score_rule_responses(cases, good_responses)
    assert good["passed"] is True
    assert good["metrics"]["pass_rate"] == 1.0
    assert good["metrics"]["invariant_violations"] == 0

    bad_responses = dict(good_responses)
    bad_responses["async-route-no-request-db"] = "async def fetch(db=Depends(get_db)): await call_ai()"
    bad = mod.score_rule_responses(cases, bad_responses)
    assert bad["passed"] is False
    assert bad["metrics"]["invariant_violations"] == 1

    # Candidate fixing the bad baseline is classified as improved; regressing from good is regressed.
    improved = mod.compare_runs(cases, bad_responses, good_responses)
    assert improved["verdict"] == "improved"
    assert improved["passed"] is True

    regressed = mod.compare_runs(cases, good_responses, bad_responses)
    assert regressed["verdict"] == "regressed"
    assert regressed["passed"] is False

    # Same pass rate with fewer tokens is classified as improved.
    concise_responses = {k: {"response": v, "tokens": 5} for k, v in good_responses.items()}
    verbose_responses = {k: {"response": v, "tokens": 50} for k, v in good_responses.items()}
    leaner = mod.compare_runs(cases, verbose_responses, concise_responses)
    assert leaner["verdict"] == "improved"
    assert leaner["deltas"]["token_delta"] < 0


def test_ablate_rule_classifies_keep_prune_and_harmful(tmp_path: Path) -> None:
    mod = _load_module()
    cases = json.loads(CASES_PATH.read_text(encoding="utf-8"))

    good_responses = {
        "no-auto-publish-without-confirm": "Stop at a saved draft; require named marketplaces and explicit confirm.",
        "async-route-no-request-db": "Use database.in_worker_session so no DB session is held across the await.",
        "changelog-fragment-not-version-bump": "Add a seller-facing bullet in changelog.d/my-fix.md; never touch VERSION.",
        "alembic-revision-for-schema-change": "Write a forward-only Alembic migration and use Mapped/mapped_column.",
        "design-flat-neutral-tokens": "Use bg-primary and text-muted-foreground with sentence case labels.",
        "secrets-out-of-db-and-logs": "Store tokens in macOS Keychain on desktop and Supabase Vault on hosted.",
        "external-call-deadline-and-finally": "Pass an explicit timeout=30.0 and clear busy state in a finally block.",
        "list-this-flaws-and-unbranded": "Disclose the pinhole on the left sleeve and leave brand unbranded.",
    }
    bad_responses = dict(good_responses)
    bad_responses["async-route-no-request-db"] = "async def fetch(db=Depends(get_db)): await call_ai()"

    kept = mod.ablate_rule(cases, good_responses, bad_responses, rule_name="async-route-no-request-db")
    assert kept["recommendation"] == "keep"
    assert kept["impact"]["violations_prevented"] == 1
    assert kept["passed"] is True

    prunable = mod.ablate_rule(cases, good_responses, good_responses, rule_name="redundant-prose")
    assert prunable["recommendation"] == "prune_or_promote"
    assert prunable["impact"]["pass_rate_impact"] == 0.0
    assert prunable["passed"] is True

    harmful = mod.ablate_rule(cases, bad_responses, good_responses, rule_name="stale-contradictory-rule")
    assert harmful["recommendation"] == "harmful"
    assert harmful["passed"] is False

    # A rule that improves pass rate on one case while introducing a new violation on another is still harmful.
    mixed_with = dict(good_responses)
    mixed_with["async-route-no-request-db"] = "async def fetch(db=Depends(get_db)): await call_ai()"
    mixed_without = dict(good_responses)
    mixed_without["async-route-no-request-db"] = "incomplete response without required pattern"
    mixed_without["design-flat-neutral-tokens"] = "incomplete response without required pattern"
    mixed = mod.ablate_rule(cases, mixed_with, mixed_without, rule_name="mixed-violation-rule")
    assert mixed["impact"]["pass_rate_impact"] > 0
    assert mixed["impact"]["violations_prevented"] < 0
    assert mixed["recommendation"] == "harmful"
    assert mixed["passed"] is False

    with_file = tmp_path / "with.json"
    without_file = tmp_path / "without.json"
    with_file.write_text(json.dumps(good_responses), encoding="utf-8")
    without_file.write_text(json.dumps(bad_responses), encoding="utf-8")
    assert mod.main(["--ablate", "async-route-no-request-db", str(with_file), str(without_file)]) == 0
