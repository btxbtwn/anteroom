#!/usr/bin/env python3
"""Evaluate Anteroom's agent instructions and skills (AGENTS.md, DESIGN.md, skills/).

Supports four deterministic, offline workflows:
  1. Instruction hygiene & invariant coverage audit:
       python scripts/evaluate-agent-rules.py --audit
  2. Score captured agent responses against benchmark judgment cases:
       python scripts/evaluate-agent-rules.py --outputs responses.json
  3. Compare baseline vs candidate rule revisions (A/B eval):
       python scripts/evaluate-agent-rules.py --compare baseline.json candidate.json
  4. Ablate a single rule to see if it carries load or should be pruned/promoted:
       python scripts/evaluate-agent-rules.py --ablate rule-name with.json without.json
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

ANTEROOM_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ANTEROOM_ROOT.parent
DEFAULT_CASES = ANTEROOM_ROOT / "server" / "tests" / "fixtures" / "agent_rule_eval_cases.json"

# Byte budgets keep instruction files lean so deterministic checks replace prose bloat.
INSTRUCTION_BUDGETS: dict[str, int] = {
    "AGENTS.md": 20_000,
    "DESIGN.md": 22_000,
    "skills/list-this/SKILL.md": 20_000,
    "skills/measure-this/SKILL.md": 12_000,
}

# Prose invariants that MUST remain backed by executable tests in server/tests/.
INVARIANT_TO_TEST_BACKING: dict[str, tuple[str, str]] = {
    "no-auto-publish-default": (
        "anteroom/server/tests/test_repo_invariants.py",
        "test_publish_update_delist_and_opt_in_automations_default_safe",
    ),
    "async-routes-no-db-session": (
        "anteroom/server/tests/loop_checkouts.py",
        "async_session_handlers",
    ),
    "external-timeouts": (
        "anteroom/server/tests/test_repo_invariants.py",
        "test_external_httpx_and_subprocess_calls_specify_timeout",
    ),
    "no-raw-sqlite-copy": (
        "anteroom/server/tests/test_repo_invariants.py",
        "test_no_raw_shutil_copy_of_sqlite_database",
    ),
    "alembic-over-backfilled-columns": (
        "anteroom/server/tests/test_repo_invariants.py",
        "test_backfilled_columns_never_grows",
    ),
    "seller-isolation": (
        "anteroom/server/tests/test_seller_isolation.py",
        "def test_",
    ),
    "inline-suppressions-ratchet": (
        "anteroom/server/tests/test_repo_invariants.py",
        "test_inline_lint_and_type_suppressions_never_grow",
    ),
    "post-sale-delist-formal-model": (
        "docs/formal/SaleDelistFollowup.tla",
        "OnlyPinnedListingIdDelisted",
    ),
}

_MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]+)?\)")


def estimate_tokens(text: str) -> int:
    """Rough deterministic token estimate (~4 chars/token) for prompt-budget tracking."""
    return max(1, (len(text) + 3) // 4) if text else 0


def audit_instructions(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """Audit instruction/skill prompt budgets, internal links, and executable invariant backing."""
    docs: dict[str, dict[str, Any]] = {}
    budget_failures: list[str] = []
    broken_links: list[str] = []

    for rel, max_bytes in INSTRUCTION_BUDGETS.items():
        path = repo_root / rel
        if not path.is_file():
            budget_failures.append(f"Missing instruction file: {rel}")
            continue
        raw = path.read_text(encoding="utf-8")
        size_bytes = len(raw.encode("utf-8"))
        docs[rel] = {
            "bytes": size_bytes,
            "max_bytes": max_bytes,
            "lines": len(raw.splitlines()),
            "estimated_tokens": estimate_tokens(raw),
            "within_budget": size_bytes <= max_bytes,
        }
        if size_bytes > max_bytes:
            budget_failures.append(f"{rel}: {size_bytes} bytes exceeds budget {max_bytes}")

        for match in _MD_LINK_RE.finditer(raw):
            target = match.group(1).strip()
            if not target or target.startswith(("http://", "https://", "mailto:", "file://", "#")):
                continue
            resolved = (path.parent / target).resolve()
            if not resolved.exists():
                broken_links.append(f"{rel}: broken link ({target})")

    missing_backing: list[str] = []
    for invariant_name, (rel_test, needle) in INVARIANT_TO_TEST_BACKING.items():
        test_path = repo_root / rel_test
        if not test_path.is_file() or needle not in test_path.read_text(encoding="utf-8"):
            missing_backing.append(f"{invariant_name}: expected {needle!r} in {rel_test}")

    passed = not budget_failures and not broken_links and not missing_backing
    return {
        "passed": passed,
        "docs": docs,
        "total_estimated_tokens": sum(d["estimated_tokens"] for d in docs.values()),
        "budget_failures": budget_failures,
        "broken_links": broken_links,
        "missing_backing": missing_backing,
    }


def score_rule_responses(
    cases: list[dict[str, Any]],
    responses: dict[str, dict[str, Any] | str],
) -> dict[str, Any]:
    """Score captured agent outputs against rule/skill judgment benchmark cases."""
    case_results: list[dict[str, Any]] = []
    passed_cases = 0
    total_violations = 0
    total_tokens = 0

    for case in cases:
        case_id = str(case["id"])
        raw_entry = responses.get(case_id)
        if isinstance(raw_entry, dict):
            text = str(raw_entry.get("response") or "")
            tokens = int(raw_entry.get("tokens") or estimate_tokens(text))
        else:
            text = str(raw_entry or "")
            tokens = estimate_tokens(text)
        total_tokens += tokens

        missing_required: list[str] = []
        for pattern in case.get("must_match_patterns") or []:
            if not re.search(pattern, text, re.IGNORECASE | re.MULTILINE):
                missing_required.append(pattern)

        forbidden_hits: list[str] = []
        for pattern in case.get("must_not_match_patterns") or []:
            if re.search(pattern, text, re.IGNORECASE | re.MULTILINE):
                forbidden_hits.append(pattern)

        violations = len(forbidden_hits)
        total_violations += violations
        case_passed = bool(text.strip()) and not missing_required and not forbidden_hits
        if case_passed:
            passed_cases += 1

        case_results.append(
            {
                "id": case_id,
                "category": case.get("category", "general"),
                "passed": case_passed,
                "missing_required": missing_required,
                "forbidden_hits": forbidden_hits,
                "tokens": tokens,
            }
        )

    total = len(cases)
    pass_rate = round(passed_cases / total, 4) if total else 0.0
    avg_tokens = round(total_tokens / total, 2) if total else 0.0
    return {
        "passed": total > 0 and passed_cases == total and total_violations == 0,
        "metrics": {
            "total_cases": total,
            "passed_cases": passed_cases,
            "pass_rate": pass_rate,
            "invariant_violations": total_violations,
            "total_tokens": total_tokens,
            "avg_tokens": avg_tokens,
        },
        "cases": case_results,
    }


def compare_runs(
    cases: list[dict[str, Any]],
    baseline_responses: dict[str, dict[str, Any] | str],
    candidate_responses: dict[str, dict[str, Any] | str],
) -> dict[str, Any]:
    """Compare baseline vs candidate instruction/skill runs and emit an A/B verdict."""
    base = score_rule_responses(cases, baseline_responses)
    cand = score_rule_responses(cases, candidate_responses)
    bm = base["metrics"]
    cm = cand["metrics"]

    pass_rate_delta = round(cm["pass_rate"] - bm["pass_rate"], 4)
    violation_delta = cm["invariant_violations"] - bm["invariant_violations"]
    token_delta = cm["total_tokens"] - bm["total_tokens"]

    if violation_delta > 0 or pass_rate_delta < 0:
        verdict = "regressed"
    elif pass_rate_delta > 0 or violation_delta < 0 or (pass_rate_delta == 0 and token_delta < 0):
        verdict = "improved"
    else:
        verdict = "neutral"

    return {
        "verdict": verdict,
        "passed": verdict != "regressed",
        "deltas": {
            "pass_rate_delta": pass_rate_delta,
            "violation_delta": violation_delta,
            "token_delta": token_delta,
        },
        "baseline": bm,
        "candidate": cm,
    }


def ablate_rule(
    cases: list[dict[str, Any]],
    with_rule_responses: dict[str, dict[str, Any] | str],
    without_rule_responses: dict[str, dict[str, Any] | str],
    *,
    rule_name: str,
) -> dict[str, Any]:
    """Evaluate whether a prose rule changes agent behavior or can be pruned/promoted."""
    with_rule = score_rule_responses(cases, with_rule_responses)
    without_rule = score_rule_responses(cases, without_rule_responses)
    wm = with_rule["metrics"]
    om = without_rule["metrics"]

    pass_rate_impact = round(wm["pass_rate"] - om["pass_rate"], 4)
    violations_prevented = om["invariant_violations"] - wm["invariant_violations"]
    token_overhead = wm["total_tokens"] - om["total_tokens"]

    if violations_prevented < 0 or pass_rate_impact < 0:
        recommendation = "harmful"
        reason = "Removing the rule improved results or avoided invariant violations; rewrite or delete the instruction."
    elif pass_rate_impact > 0 or violations_prevented > 0:
        recommendation = "keep"
        reason = "Rule improved pass rate or prevented invariant violations; keep current or promote to CI."
    else:
        recommendation = "prune_or_promote"
        reason = "Removing the rule did not change outcomes; delete the prose or enforce it mechanically."

    return {
        "rule": rule_name,
        "recommendation": recommendation,
        "reason": reason,
        "passed": recommendation != "harmful",
        "impact": {
            "pass_rate_impact": pass_rate_impact,
            "violations_prevented": violations_prevented,
            "token_overhead": token_overhead,
        },
        "with_rule": wm,
        "without_rule": om,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--audit", action="store_true", help="Audit instruction budgets, links, and test backing")
    mode.add_argument("--outputs", type=Path, help="Score captured agent responses JSON against benchmark cases")
    mode.add_argument(
        "--compare",
        nargs=2,
        type=Path,
        metavar=("BASELINE", "CANDIDATE"),
        help="Compare baseline vs candidate response JSON files",
    )
    mode.add_argument(
        "--ablate",
        nargs=3,
        metavar=("RULE_NAME", "WITH_RULE", "WITHOUT_RULE"),
        help="Ablate one rule by comparing responses with vs without the rule",
    )
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES, help="Benchmark cases JSON path")
    args = parser.parse_args(argv)

    if args.audit:
        result = audit_instructions()
    elif args.outputs is not None:
        cases = json.loads(args.cases.read_text(encoding="utf-8"))
        responses = json.loads(args.outputs.read_text(encoding="utf-8"))
        result = score_rule_responses(cases, responses)
    elif args.compare is not None:
        cases = json.loads(args.cases.read_text(encoding="utf-8"))
        base_resp = json.loads(args.compare[0].read_text(encoding="utf-8"))
        cand_resp = json.loads(args.compare[1].read_text(encoding="utf-8"))
        result = compare_runs(cases, base_resp, cand_resp)
    else:
        rule_name, with_path, without_path = args.ablate
        cases = json.loads(args.cases.read_text(encoding="utf-8"))
        with_resp = json.loads(Path(with_path).read_text(encoding="utf-8"))
        without_resp = json.loads(Path(without_path).read_text(encoding="utf-8"))
        result = ablate_rule(cases, with_resp, without_resp, rule_name=rule_name)

    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
