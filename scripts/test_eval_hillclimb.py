#!/usr/bin/env python3
"""Unit tests for scripts/eval_hillclimb.py."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import eval_hillclimb as eh  # noqa: E402


class HillclimbFlowCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.flow = self.root / "flow"
        self.cases = [
            {"id": f"c{i:03d}", "tags": ["a" if i % 2 == 0 else "b"]}
            for i in range(60)
        ]
        self.cases_path = self.root / "cases.json"
        self.cases_path.write_text(json.dumps(self.cases), encoding="utf-8")

    def run_cli(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = eh.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def run_ok(self, *args: str) -> str:
        code, out, err = self.run_cli(*args)
        self.assertEqual(code, 0, f"args={args}\nstdout={out}\nstderr={err}")
        return out

    def split(self, *extra: str, flow: Path | None = None) -> dict:
        target = flow or self.flow
        self.run_ok(
            "split",
            "--flow",
            str(target),
            "--cases",
            str(self.cases_path),
            "--goal",
            "pass",
            *extra,
        )
        return json.loads((target / "_state.json").read_text(encoding="utf-8"))

    def write_rows(self, variant: str, rows: list[dict], flow: Path | None = None) -> Path:
        target = flow or self.flow
        path = self.root / f"{target.name}-{variant}.jsonl"
        path.write_text(
            "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8"
        )
        return path

    def ingest(
        self,
        variant: str,
        rows: list[dict],
        *,
        flow: Path | None = None,
        fmt: str = "jsonl",
    ) -> None:
        target = flow or self.flow
        path = self.write_rows(variant, rows, flow=target)
        self.run_ok(
            "ingest",
            "--flow",
            str(target),
            "--variant",
            variant,
            "--input",
            str(path),
            "--format",
            fmt,
        )

    def evaluate(self, variant: str, *extra: str, flow: Path | None = None) -> dict:
        target = flow or self.flow
        out = self.run_ok(
            "evaluate", "--flow", str(target), "--variant", variant, *extra
        )
        return json.loads(out)

    def baseline_rows(
        self,
        passed=None,
        *,
        extra: dict | None = None,
    ) -> list[dict]:
        rows = []
        for index, case in enumerate(self.cases):
            is_pass = (index % 2 == 0) if passed is None else bool(passed(index, case))
            row = {
                "prompt_id": case["id"],
                "rep": 0,
                "grade": {"pass": 1.0 if is_pass else 0.0},
                "tags": case["tags"],
                "model": "m",
                "usage": {"input_tokens": 10, "output_tokens": 2},
                "latency_s": 1.0,
            }
            if extra:
                row.update(extra)
            rows.append(row)
        return rows

    def setup_baseline(self, *split_args: str, passed=None, extra=None) -> tuple[dict, dict]:
        state = self.split(*split_args)
        rows = self.baseline_rows(passed, extra=extra)
        self.ingest("baseline", rows)
        baseline = self.evaluate("baseline")
        return state, baseline


class SplitTests(HillclimbFlowCase):
    def test_split_is_deterministic_and_stratified(self) -> None:
        state = self.split("--test-fraction", "0.3", "--seed", "7")
        train = state["train_ids"]
        test = state["test_ids"]
        self.assertEqual(len(train) + len(test), 60)
        self.assertEqual(len(set(train) & set(test)), 0)
        self.assertEqual(state["split"]["seed"], 7)
        self.assertEqual(state["split"]["stratified_by"], "tags[0]")
        self.assertEqual(state["split"]["strata"]["a"]["test"], 9)
        self.assertEqual(state["split"]["strata"]["b"]["test"], 9)

        other = self.root / "other"
        state_other = self.split("--test-fraction", "0.3", "--seed", "7", flow=other)
        self.assertEqual(train, state_other["train_ids"])
        self.assertEqual(test, state_other["test_ids"])

        third = self.root / "third"
        state_third = self.split("--test-fraction", "0.3", "--seed", "99", flow=third)
        self.assertNotEqual(sorted(train), state_third["train_ids"])

    def test_split_refuses_to_redraw_after_scores(self) -> None:
        self.split("--test-fraction", "0.3")
        code, _, err = self.run_cli(
            "split",
            "--flow",
            str(self.flow),
            "--cases",
            str(self.cases_path),
            "--goal",
            "pass",
        )
        self.assertEqual(code, 2)
        self.assertIn("already has a fixed split", err)

        (self.flow / "v1").mkdir(parents=True, exist_ok=True)
        (self.flow / "v1" / "results.jsonl").write_text("{}\n", encoding="utf-8")
        code, _, err = self.run_cli(
            "split",
            "--flow",
            str(self.flow),
            "--cases",
            str(self.cases_path),
            "--goal",
            "pass",
            "--force",
        )
        self.assertEqual(code, 2)
        self.assertIn("cannot re-draw the split", err)

    def test_directional_split_uses_all_cases(self) -> None:
        state = self.split("--test-fraction", "0")
        self.assertEqual(state["test_ids"], [])
        self.assertEqual(len(state["train_ids"]), 60)
        self.assertTrue(state["split"]["directional"])

    def test_singleton_strata_are_pooled_and_randomized(self) -> None:
        singleton_cases = [
            {"id": f"u{i:02d}", "tags": [f"tag{i}"]} for i in range(20)
        ]
        cases_path = self.root / "singleton-cases.json"
        cases_path.write_text(json.dumps(singleton_cases), encoding="utf-8")
        flows = {}
        for seed in (7, 7, 99):
            flow = self.root / f"singleton-{seed}-{len(flows)}"
            self.run_ok(
                "split",
                "--flow",
                str(flow),
                "--cases",
                str(cases_path),
                "--goal",
                "pass",
                "--test-fraction",
                "0.3",
                "--seed",
                str(seed),
            )
            flows[(seed, len(flows))] = json.loads(
                (flow / "_state.json").read_text(encoding="utf-8")
            )
        first = flows[(7, 0)]
        repeat = flows[(7, 1)]
        other = flows[(99, 2)]
        self.assertEqual(len(first["test_ids"]), 6)
        self.assertEqual(len(first["train_ids"]), 14)
        self.assertEqual(len(set(first["test_ids"]) & set(first["train_ids"])), 0)
        self.assertEqual(first["test_ids"], repeat["test_ids"])
        self.assertNotEqual(first["test_ids"], other["test_ids"])
        self.assertEqual(
            sum(info["test"] for info in first["split"]["strata"].values()), 6
        )


class IngestAdapterTests(HillclimbFlowCase):
    def test_generation_report_adapter(self) -> None:
        report = {
            "model": "m",
            "cases": [
                {
                    "id": "c000",
                    "passed": True,
                    "complete": True,
                    "checks": {"photo_flaws_disclosed": [True, True]},
                },
                {
                    "id": "c001",
                    "passed": False,
                    "complete": False,
                    "checks": {"photo_flaws_disclosed": [True, False]},
                },
                {"id": "c002", "passed": False, "complete": False, "checks": {}},
            ],
            "runs": [
                {
                    "id": "c000",
                    "outcome": "saved_draft",
                    "calls": [{"input_tokens": 10, "output_tokens": 5}],
                    "total_sec": 1.5,
                },
                {"id": "c001", "outcome": "no_listing", "calls": [], "total_sec": 2.0},
                {
                    "id": "c002",
                    "outcome": "failed:RuntimeError",
                    "calls": [{"input_tokens": 3, "output_tokens": 1}],
                    "total_sec": 0.5,
                },
            ],
        }
        report_path = self.root / "report.json"
        report_path.write_text(json.dumps(report), encoding="utf-8")
        self.run_ok(
            "ingest",
            "--flow",
            str(self.flow),
            "--variant",
            "baseline",
            "--input",
            str(report_path),
            "--format",
            "generation-report",
            "--cases",
            str(self.cases_path),
        )
        rows = [
            json.loads(line)
            for line in (self.flow / "baseline" / "results.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        errors = [
            json.loads(line)
            for line in (self.flow / "baseline" / "errors.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        self.assertEqual([row["prompt_id"] for row in rows], ["c000", "c001"])
        self.assertEqual(rows[0]["grade"]["pass"], 1.0)
        self.assertEqual(rows[0]["grade"]["complete"], 1.0)
        self.assertEqual(rows[0]["grade"]["photo_flaws_disclosed"], 1.0)
        self.assertEqual(rows[1]["grade"]["pass"], 0.0)
        self.assertEqual(rows[1]["grade"]["photo_flaws_disclosed"], 0.0)
        self.assertEqual(rows[0]["tags"], ["a"])
        self.assertEqual(rows[0]["usage"], {"input_tokens": 10, "output_tokens": 5})
        self.assertEqual(rows[0]["latency_s"], 1.5)
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["prompt_id"], "c002")
        self.assertEqual(errors[0]["error_class"], "failed:RuntimeError")
        self.assertEqual(errors[0]["usage"], {"input_tokens": 3, "output_tokens": 1})

    def test_generation_report_prices_cache_tokens_and_rep_merge(self) -> None:
        prices_path = self.root / "prices.json"
        prices_path.write_text(
            json.dumps({"m": {"in": 10, "out": 20}}), encoding="utf-8"
        )
        cases = self.cases[:2]
        small_cases = self.root / "small-cases.json"
        small_cases.write_text(json.dumps(cases), encoding="utf-8")
        flow = self.root / "gen-flow"
        self.run_ok(
            "split",
            "--flow",
            str(flow),
            "--cases",
            str(small_cases),
            "--goal",
            "pass",
            "--reps",
            "2",
            "--test-fraction",
            "0",
            "--prices",
            str(prices_path),
        )
        report = {
            "model": "m",
            "cases": [
                {
                    "id": cases[0]["id"],
                    "passed": True,
                    "complete": True,
                    "checks": {"photo_flaws_disclosed": [True]},
                },
                {
                    "id": cases[1]["id"],
                    "passed": False,
                    "complete": False,
                    "checks": {"photo_flaws_disclosed": [False]},
                },
            ],
            "runs": [
                {
                    "id": cases[0]["id"],
                    "outcome": "saved_draft",
                    "calls": [
                        {
                            "model": "m",
                            "input_tokens": 1000,
                            "cached_input_tokens": 800,
                            "cache_write_input_tokens": 50,
                            "output_tokens": 100,
                            "cost_usd": 0.02,
                        }
                    ],
                    "total_sec": 1.5,
                },
                {
                    "id": cases[1]["id"],
                    "outcome": "no_listing",
                    "calls": [
                        {
                            "model": "m",
                            "input_tokens": 1000,
                            "cached_input_tokens": 800,
                            "cache_write_input_tokens": 50,
                            "output_tokens": 100,
                        }
                    ],
                    "total_sec": 2.0,
                },
            ],
        }
        report_path = self.root / "gen-report.json"
        report_path.write_text(json.dumps(report), encoding="utf-8")
        for rep in (0, 1):
            self.run_ok(
                "ingest",
                "--flow",
                str(flow),
                "--variant",
                "baseline",
                "--input",
                str(report_path),
                "--format",
                "generation-report",
                "--rep",
                str(rep),
            )
        rows = [
            json.loads(line)
            for line in (flow / "baseline" / "results.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        self.assertEqual(len(rows), 4)
        self.assertEqual(sorted({row["rep"] for row in rows}), [0, 1])
        row = next(
            item for item in rows if item["prompt_id"] == cases[0]["id"] and item["rep"] == 0
        )
        self.assertEqual(
            row["usage"],
            {
                "input_tokens": 1000,
                "output_tokens": 100,
                "cached_input_tokens": 800,
                "cache_write_input_tokens": 50,
            },
        )
        self.assertAlmostEqual(row["cost_usd"], 0.02)
        unpriced = next(
            item for item in rows if item["prompt_id"] == cases[1]["id"] and item["rep"] == 0
        )
        # (1000 - 800 - 50) * 10 + 800 * 10 * 0.1 + 50 * 10 * 1.25 + 100 * 20
        self.assertAlmostEqual(unpriced["cost_usd"], 0.004925)
        summary = self.evaluate("baseline", flow=flow)
        self.assertEqual(summary["perf"]["total_tokens"], 4 * 1100)
        self.assertAlmostEqual(
            summary["spend_usd"],
            (0.02 + 0.004925) * 2,
            places=6,
        )

        jsonl_path = self.write_rows(
            "extra",
            [{"prompt_id": cases[0]["id"], "rep": 0, "grade": {"pass": 1.0}}],
            flow=flow,
        )
        code, _, err = self.run_cli(
            "ingest",
            "--flow",
            str(flow),
            "--variant",
            "baseline",
            "--input",
            str(jsonl_path),
            "--format",
            "jsonl",
            "--rep",
            "2",
        )
        self.assertEqual(code, 2)
        self.assertIn("--rep applies to adapter formats", err)

    def test_generation_report_masks_empty_checks(self) -> None:
        cases = self.cases[:2]
        cases_path = self.root / "mask-cases.json"
        cases_path.write_text(json.dumps(cases), encoding="utf-8")
        flow = self.root / "mask-flow"
        self.run_ok(
            "split",
            "--flow",
            str(flow),
            "--cases",
            str(cases_path),
            "--goal",
            "pass",
            "--hold",
            "photo_flaws_disclosed",
            "--test-fraction",
            "0",
        )
        report = {
            "model": "m",
            "cases": [
                {
                    "id": cases[0]["id"],
                    "passed": True,
                    "checks": {"photo_flaws_disclosed": [True]},
                },
                {
                    "id": cases[1]["id"],
                    "passed": True,
                    "checks": {"photo_flaws_disclosed": []},
                },
            ],
            "runs": [
                {"id": cases[0]["id"], "outcome": "saved_draft", "calls": []},
                {"id": cases[1]["id"], "outcome": "saved_draft", "calls": []},
            ],
        }
        report_path = self.root / "mask-report.json"
        report_path.write_text(json.dumps(report), encoding="utf-8")
        self.run_ok(
            "ingest",
            "--flow",
            str(flow),
            "--variant",
            "baseline",
            "--input",
            str(report_path),
            "--format",
            "generation-report",
        )
        rows = [
            json.loads(line)
            for line in (flow / "baseline" / "results.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        by_id = {row["prompt_id"]: row for row in rows}
        self.assertEqual(
            by_id[cases[0]["id"]]["grade"]["photo_flaws_disclosed"], 1.0
        )
        self.assertNotIn(
            "photo_flaws_disclosed", by_id[cases[1]["id"]]["grade"]
        )
        self.assertEqual(
            by_id[cases[1]["id"]]["masked"], ["photo_flaws_disclosed"]
        )
        summary = self.evaluate("baseline", flow=flow)
        self.assertEqual(
            summary["splits"]["train"]["metrics"]["photo_flaws_disclosed"]["masked_cases"],
            1,
        )
        self.assertEqual(
            summary["splits"]["train"]["metrics"]["photo_flaws_disclosed"]["mean"],
            1.0,
        )
        code, out, _ = self.run_cli("audit", "--flow", str(flow))
        result = json.loads(out)
        self.assertEqual(code, 0, result)

    def test_agent_rules_and_review_eval_adapters(self) -> None:
        agent_report = {
            "cases": [
                {
                    "id": "r1",
                    "category": "cat1",
                    "passed": True,
                    "forbidden_hits": [],
                    "tokens": 12,
                },
                {
                    "id": "r2",
                    "category": "cat2",
                    "passed": False,
                    "forbidden_hits": ["bad", "worse"],
                    "tokens": 30,
                },
            ]
        }
        agent_path = self.root / "agent.json"
        agent_path.write_text(json.dumps(agent_report), encoding="utf-8")
        self.run_ok(
            "ingest",
            "--flow",
            str(self.flow),
            "--variant",
            "baseline",
            "--input",
            str(agent_path),
            "--format",
            "agent-rules",
        )
        rows = [
            json.loads(line)
            for line in (self.flow / "baseline" / "results.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        self.assertEqual(rows[0]["tags"], ["cat1"])
        self.assertEqual(rows[0]["grade"], {"pass": 1.0, "invariant_violations": 0.0})
        self.assertEqual(rows[1]["grade"], {"pass": 0.0, "invariant_violations": 2.0})
        self.assertEqual(rows[1]["usage"], {"total_tokens": 30})

        review_report = {
            "cases": [
                {"case_id": "p1", "kind": "bug", "caught": True, "false_positive": False, "grading_mode": "explicit"},
                {"case_id": "p2", "kind": "bug", "caught": False, "false_positive": False, "grading_mode": "explicit"},
                {"case_id": "p3", "kind": "clean", "caught": None, "false_positive": True, "grading_mode": "clean_rule"},
                {"case_id": "p4", "kind": "clean", "caught": None, "false_positive": False, "grading_mode": "clean_rule"},
                {"case_id": "p5", "kind": "bug", "caught": None, "false_positive": False, "grading_mode": "missing"},
            ]
        }
        review_path = self.root / "review.json"
        review_path.write_text(json.dumps(review_report), encoding="utf-8")
        review_flow = self.root / "review-flow"
        self.run_ok(
            "ingest",
            "--flow",
            str(review_flow),
            "--variant",
            "baseline",
            "--input",
            str(review_path),
            "--format",
            "review-eval",
        )
        review_rows = [
            json.loads(line)
            for line in (review_flow / "baseline" / "results.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        self.assertEqual(
            [(row["prompt_id"], row["grade"]["pass"]) for row in review_rows],
            [("p1", 1.0), ("p2", 0.0), ("p3", 0.0), ("p4", 1.0)],
        )
        self.assertEqual(
            review_rows[0]["grade"],
            {"pass": 1.0, "bug_recall": 1.0},
        )
        self.assertEqual(review_rows[0]["masked"], ["noise_rate"])
        self.assertEqual(
            review_rows[2]["grade"],
            {"pass": 0.0, "noise_rate": 1.0},
        )
        self.assertEqual(review_rows[2]["masked"], ["bug_recall"])
        self.assertEqual(review_rows[0]["tags"], ["bug"])
        self.assertEqual(review_rows[2]["tags"], ["clean"])
        review_errors = [
            json.loads(line)
            for line in (review_flow / "baseline" / "errors.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        self.assertEqual(review_errors, [{"prompt_id": "p5", "rep": 0, "error_class": "missing_case"}])

    def test_duplicate_case_rep_is_rejected(self) -> None:
        rows = [
            {"prompt_id": "c1", "rep": 0, "grade": {"pass": 1.0}},
            {"prompt_id": "c1", "rep": 0, "grade": {"pass": 0.0}},
        ]
        path = self.write_rows("baseline", rows)
        code, _, err = self.run_cli(
            "ingest",
            "--flow",
            str(self.flow),
            "--variant",
            "baseline",
            "--input",
            str(path),
            "--format",
            "jsonl",
        )
        self.assertEqual(code, 2)
        self.assertIn("duplicate (case, rep)", err)


class GateTests(HillclimbFlowCase):
    def test_keep_improves_and_records_files(self) -> None:
        _, baseline = self.setup_baseline("--test-fraction", "0.3")
        self.assertEqual(baseline["decision"], "baseline")
        self.assertAlmostEqual(baseline["splits"]["test"]["metrics"]["pass"]["mean"], 0.5)
        self.assertEqual(baseline["best"]["round"], 0)

        improved = self.baseline_rows(passed=lambda _i, _c: True)
        self.ingest("v1", improved)
        change = self.flow / "v1" / "change.md"
        change.write_text("# Add the missing rule\n\nDetails.\n", encoding="utf-8")
        summary = self.evaluate("v1")
        self.assertEqual(summary["decision"], "keep")
        self.assertEqual(summary["label"], "Add the missing rule")
        self.assertEqual(summary["best"]["round"], 1)
        self.assertAlmostEqual(summary["splits"]["test"]["metrics"]["pass"]["mean"], 1.0)
        self.assertTrue(summary["deltas"]["test"]["significant"])

        saved_state = json.loads((self.flow / "_state.json").read_text(encoding="utf-8"))
        self.assertEqual(saved_state["current_round"], 1)
        self.assertEqual(saved_state["best"]["round"], 1)
        report = (self.flow / "report.md").read_text(encoding="utf-8")
        self.assertIn("| 1 | Add the missing rule | 1.0000 | 1.0000 |", report)
        scores = (self.flow / "trajectory" / "scores.tsv").read_text(encoding="utf-8")
        header = scores.splitlines()[0].split("\t")
        self.assertEqual(header, ["case_id", "split", "baseline", "v1"])
        self.assertEqual(len(scores.splitlines()), 61)

    def test_overfit_regression_noise_and_stall(self) -> None:
        state = self.split("--test-fraction", "0.3", "--stall-rounds", "2")
        train_ids = set(state["train_ids"])
        rows = self.baseline_rows()
        self.ingest("baseline", rows)
        self.evaluate("baseline")

        # v1 improves only train cases; held-out test is flat -> overfitting.
        train_only = self.baseline_rows(
            passed=lambda _i, case: True if case["id"] in train_ids else False
        )
        self.ingest("v1", train_only)
        v1 = self.evaluate("v1")
        self.assertEqual(v1["decision"], "revert_overfit")
        self.assertEqual(v1["best"]["round"], 0)
        self.assertEqual(v1["rounds_since_best"], 1)

        # v2 regresses both splits -> revert_regression and stall threshold reached.
        regressed = self.baseline_rows(passed=lambda _i, _c: False)
        self.ingest("v2", regressed)
        v2 = self.evaluate("v2")
        self.assertEqual(v2["decision"], "revert_regression")
        self.assertTrue(v2["stalled"])
        self.assertIn("root cause", v2["recommendation"])
        self.assertEqual(v2["best"]["round"], 0)
        report = (self.flow / "report.md").read_text(encoding="utf-8")
        self.assertIn("stalled", report)

        # v3 identical to baseline -> within noise.
        self.ingest("v3", rows)
        v3 = self.evaluate("v3")
        self.assertEqual(v3["decision"], "revert_noise")

    def test_guardrail_regression_reverts(self) -> None:
        self.split("--test-fraction", "0.3", "--hold", "cost_usd")
        baseline = self.baseline_rows(extra={"cost_usd": 1.0})
        self.ingest("baseline", baseline)
        self.evaluate("baseline")

        expensive = self.baseline_rows(
            passed=lambda _i, _c: True, extra={"cost_usd": 2.0}
        )
        self.ingest("v1", expensive)
        summary = self.evaluate("v1")
        self.assertEqual(summary["decision"], "revert_guardrail")
        self.assertTrue(summary["guardrails"]["cost_usd"]["violated"])
        self.assertEqual(summary["best"]["round"], 0)

        missing_cost = self.baseline_rows(passed=lambda _i, _c: True)
        self.ingest("v2", missing_cost)
        missing = self.evaluate("v2")
        self.assertEqual(missing["decision"], "revert_guardrail")
        self.assertTrue(missing["guardrails"]["cost_usd"]["missing"])

    def test_guardrail_cost_derived_from_prices(self) -> None:
        prices_path = self.root / "cost-prices.json"
        prices_path.write_text(
            json.dumps({"m": {"in": 1000000, "out": 0}}), encoding="utf-8"
        )
        self.split(
            "--test-fraction",
            "0.3",
            "--hold",
            "cost_usd",
            "--prices",
            str(prices_path),
        )
        baseline = self.baseline_rows()
        self.ingest("baseline", baseline)
        baseline_summary = self.evaluate("baseline")
        self.assertAlmostEqual(
            baseline_summary["splits"]["test"]["metrics"]["cost_usd"]["mean"], 10.0
        )
        expensive = []
        for row in self.baseline_rows(passed=lambda _i, _c: True):
            expensive.append(
                {**row, "usage": {"input_tokens": 20, "output_tokens": 2}}
            )
        self.ingest("v1", expensive)
        summary = self.evaluate("v1")
        self.assertEqual(summary["decision"], "revert_guardrail")
        self.assertEqual(
            summary["splits"]["test"]["metrics"]["cost_usd"]["mean"], 20.0
        )

    def test_reevaluating_kept_round_uses_previous_best(self) -> None:
        self.setup_baseline("--test-fraction", "0.3")
        self.ingest("v1", self.baseline_rows(passed=lambda _i, _c: True))
        kept = self.evaluate("v1")
        self.assertEqual(kept["decision"], "keep")
        self.assertEqual(kept["best"]["round"], 1)

        # The late-arriving re-run shows no gain over baseline; the round is
        # re-scored against baseline and the prior best is restored.
        self.ingest("v1", self.baseline_rows())
        re_evaluated = self.evaluate("v1")
        self.assertEqual(re_evaluated["decision"], "revert_noise")
        self.assertEqual(re_evaluated["best"]["round"], 0)
        self.assertAlmostEqual(re_evaluated["best"]["test_score"], 0.5)
        saved = json.loads((self.flow / "_state.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["best"]["round"], 0)

    def test_target_and_hold_coverage_guards(self) -> None:
        self.split("--test-fraction", "0.3", "--hold", "cost_usd")
        baseline = self.baseline_rows(extra={"cost_usd": 1.0})
        self.ingest("baseline", baseline)
        self.evaluate("baseline")

        # Dropping cost_usd on most rows must not pass the guardrail.
        partial_hold = []
        for index, row in enumerate(
            self.baseline_rows(passed=lambda _i, _c: True, extra={"cost_usd": 1.0})
        ):
            if index % 2 == 1:
                row = {key: value for key, value in row.items() if key != "cost_usd"}
            partial_hold.append(row)
        self.ingest("v1", partial_hold)
        summary = self.evaluate("v1")
        self.assertEqual(summary["decision"], "revert_guardrail")
        self.assertTrue(summary["guardrails"]["cost_usd"]["missing"])
        self.assertTrue(summary["guardrails"]["cost_usd"]["violated"])
        self.assertEqual(summary["best"]["round"], 0)

        # Dropping the target metric on a case is rejected outright.
        target_drop = self.baseline_rows(
            passed=lambda _i, _c: True, extra={"cost_usd": 1.0}
        )
        target_drop[0]["grade"] = {"complete": 1.0}
        self.ingest("v1", target_drop)
        code, _, err = self.run_cli(
            "evaluate", "--flow", str(self.flow), "--variant", "v1"
        )
        self.assertEqual(code, 2)
        self.assertIn("coverage for metric 'pass'", err)

        # Baseline hold metric coverage must be complete before climbing.
        hold_flow = self.root / "partial-hold-flow"
        self.run_ok(
            "split",
            "--flow",
            str(hold_flow),
            "--cases",
            str(self.cases_path),
            "--goal",
            "pass",
            "--hold",
            "cost_usd",
            "--test-fraction",
            "0.3",
        )
        partial_baseline = []
        for index, row in enumerate(self.baseline_rows(extra={"cost_usd": 1.0})):
            if index % 2 == 1:
                row = {key: value for key, value in row.items() if key != "cost_usd"}
            partial_baseline.append(row)
        self.ingest("baseline", partial_baseline, flow=hold_flow)
        code, _, err = self.run_cli(
            "evaluate", "--flow", str(hold_flow), "--variant", "baseline"
        )
        self.assertEqual(code, 2)
        self.assertIn("baseline hold coverage for metric 'cost_usd'", err)
        code, out, _ = self.run_cli("audit", "--flow", str(hold_flow))
        result = json.loads(out)
        self.assertEqual(code, 1)
        self.assertTrue(
            any(
                "baseline hold metric 'cost_usd' coverage incomplete" in failure
                for failure in result["failures"]
            )
        )

    def test_review_eval_recall_goal_and_noise_guardrail(self) -> None:
        review_cases = [
            {"id": f"bug{i}", "tags": ["bug"]} for i in range(40)
        ] + [{"id": f"clean{i}", "tags": ["clean"]} for i in range(40)]
        cases_path = self.root / "review-cases.json"
        cases_path.write_text(json.dumps(review_cases), encoding="utf-8")
        flow = self.root / "review-gate-flow"
        self.run_ok(
            "split",
            "--flow",
            str(flow),
            "--cases",
            str(cases_path),
            "--goal",
            "bug_recall",
            "--hold",
            "noise_rate",
            "--test-fraction",
            "0.3",
            "--min-delta",
            "0.3",
            "--seed",
            "7",
        )
        state = json.loads((flow / "_state.json").read_text(encoding="utf-8"))
        test_ids = set(state["test_ids"])

        baseline_report = {
            "cases": [
                {
                    "case_id": case["id"],
                    "kind": "bug" if case["id"].startswith("bug") else "clean",
                    "caught": False,
                    "false_positive": False,
                    "grading_mode": "explicit",
                }
                for case in review_cases
            ]
        }
        baseline_path = self.root / "review-baseline.json"
        baseline_path.write_text(json.dumps(baseline_report), encoding="utf-8")
        self.run_ok(
            "ingest",
            "--flow",
            str(flow),
            "--variant",
            "baseline",
            "--input",
            str(baseline_path),
            "--format",
            "review-eval",
        )
        baseline = self.evaluate("baseline", flow=flow)
        bug_test_cases = baseline["splits"]["test"]["metrics"]["bug_recall"]["n_cases"]
        clean_test_cases = baseline["splits"]["test"]["metrics"]["noise_rate"]["n_cases"]
        self.assertGreater(bug_test_cases, 0)
        self.assertGreater(clean_test_cases, 0)
        self.assertGreater(
            baseline["splits"]["test"]["metrics"]["bug_recall"]["masked_cases"], 0
        )
        self.assertEqual(
            baseline["splits"]["test"]["metrics"]["bug_recall"]["mean"], 0.0
        )
        self.assertEqual(
            baseline["splits"]["test"]["metrics"]["noise_rate"]["mean"], 0.0
        )
        # Audit accepts the masked review-eval metrics as complete coverage.
        code, out, _ = self.run_cli("audit", "--flow", str(flow))
        result = json.loads(out)
        self.assertEqual(code, 0, result)

        candidate_report = {
            "cases": [
                {
                    "case_id": case["id"],
                    "kind": "bug" if case["id"].startswith("bug") else "clean",
                    "caught": True,
                    "false_positive": (
                        case["id"].startswith("clean") and case["id"] in test_ids
                    ),
                    "grading_mode": "explicit",
                }
                for case in review_cases
            ]
        }
        candidate_path = self.root / "review-candidate.json"
        candidate_path.write_text(json.dumps(candidate_report), encoding="utf-8")
        self.run_ok(
            "ingest",
            "--flow",
            str(flow),
            "--variant",
            "v1",
            "--input",
            str(candidate_path),
            "--format",
            "review-eval",
        )
        summary = self.evaluate("v1", flow=flow)
        self.assertEqual(summary["decision"], "revert_guardrail")
        self.assertTrue(summary["guardrails"]["noise_rate"]["violated"])
        self.assertTrue(summary["deltas"]["test"]["significant"])
        self.assertEqual(summary["best"]["round"], 0)

    def test_round_with_changed_successful_repetitions_is_rejected(self) -> None:
        state = self.split("--test-fraction", "0.3", "--reps", "2")
        rows = []
        for case in self.cases:
            for rep in (0, 1):
                rows.append(
                    {
                        "prompt_id": case["id"],
                        "rep": rep,
                        "grade": {"pass": 1.0 if rep == 1 else 0.0},
                        "tags": case["tags"],
                        "model": "m",
                    }
                )
        self.ingest("baseline", rows)
        baseline = self.evaluate("baseline")
        self.assertAlmostEqual(
            baseline["splits"]["test"]["metrics"]["pass"]["mean"], 0.5
        )

        # Drop the zero-scoring repetition as a timeout; the remaining rep 1
        # would otherwise manufacture a 1.0 mean from half the evidence.
        candidate_rows = [
            row
            for row in rows
            if row["rep"] == 1
        ]
        candidate_rows = [dict(row, grade={"pass": 1.0}) for row in candidate_rows]
        self.ingest("v1", candidate_rows)
        conflicts = [
            {"prompt_id": case["id"], "rep": 0, "error_class": "timeout"}
            for case in self.cases
        ]
        (self.flow / "v1" / "errors.jsonl").write_text(
            "\n".join(json.dumps(row) for row in conflicts) + "\n",
            encoding="utf-8",
        )
        code, _, err = self.run_cli(
            "evaluate", "--flow", str(self.flow), "--variant", "v1"
        )
        self.assertEqual(code, 2)
        self.assertIn(
            "successful (case, rep) coverage differs from baseline", err
        )
        saved = json.loads((self.flow / "_state.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["best"]["round"], 0)
        self.assertEqual(len(state["train_ids"]) + len(state["test_ids"]), 60)

    def test_lower_is_better_goal_and_directional_mode(self) -> None:
        cost_flow = self.root / "cost-flow"
        self.run_ok(
            "split",
            "--flow",
            str(cost_flow),
            "--cases",
            str(self.cases_path),
            "--goal",
            "cost_usd",
            "--direction",
            "lower",
            "--test-fraction",
            "0.3",
        )
        self.ingest("baseline", self.baseline_rows(extra={"cost_usd": 1.0}), flow=cost_flow)
        self.evaluate("baseline", flow=cost_flow)
        self.ingest("v1", self.baseline_rows(extra={"cost_usd": 0.5}), flow=cost_flow)
        cheaper = self.evaluate("v1", flow=cost_flow)
        self.assertEqual(cheaper["decision"], "keep")
        self.assertEqual(cheaper["best"]["round"], 1)
        self.assertAlmostEqual(
            cheaper["splits"]["test"]["metrics"]["cost_usd"]["mean"], 0.5
        )
        self.ingest("v2", self.baseline_rows(extra={"cost_usd": 1.5}), flow=cost_flow)
        pricier = self.evaluate("v2", flow=cost_flow)
        self.assertEqual(pricier["decision"], "revert_regression")

        directional_flow = self.root / "directional"
        self.run_ok(
            "split",
            "--flow",
            str(directional_flow),
            "--cases",
            str(self.cases_path),
            "--goal",
            "pass",
            "--test-fraction",
            "0",
        )
        self.ingest("baseline", self.baseline_rows(), flow=directional_flow)
        baseline = self.evaluate("baseline", flow=directional_flow)
        self.assertIsNone(baseline["best"]["test_score"])
        self.ingest(
            "v1",
            self.baseline_rows(passed=lambda _i, _c: True),
            flow=directional_flow,
        )
        directional = self.evaluate("v1", flow=directional_flow)
        self.assertEqual(directional["decision"], "keep_directional")
        self.assertIsNone(directional["splits"].get("test"))
        report = (directional_flow / "report.md").read_text(encoding="utf-8")
        self.assertIn("directional", report)

    def test_partial_errors_and_contract_errors(self) -> None:
        state = self.split("--test-fraction", "0.3")
        rows = self.baseline_rows()
        self.ingest("baseline", rows)
        self.evaluate("baseline")

        partial = [row for row in rows if row["prompt_id"] != state["train_ids"][0]]
        self.ingest("v1", partial)
        code, _, err = self.run_cli(
            "evaluate", "--flow", str(self.flow), "--variant", "v1"
        )
        self.assertEqual(code, 2)
        self.assertIn("expected (case, rep) rows are missing", err)
        summary = self.evaluate("v1", "--allow-partial")
        self.assertTrue(summary["partial"])
        self.assertTrue(any("partial run" in warning for warning in summary["warnings"]))
        self.assertEqual(summary["decision"], "partial")
        self.assertEqual(summary["best"]["round"], 0)
        partial_state = json.loads((self.flow / "_state.json").read_text(encoding="utf-8"))
        self.assertEqual([entry["round"] for entry in partial_state["rounds"]], [0])

        unknown = [{"prompt_id": "not-in-split", "rep": 0, "grade": {"pass": 1.0}}]
        self.ingest("v1", unknown)
        code, _, err = self.run_cli(
            "evaluate", "--flow", str(self.flow), "--variant", "v1"
        )
        self.assertEqual(code, 2)
        self.assertIn("not in the split", err)

        beyond = [
            {"prompt_id": state["train_ids"][0], "rep": 1, "grade": {"pass": 1.0}}
        ]
        self.ingest("v1", beyond)
        code, _, err = self.run_cli(
            "evaluate", "--flow", str(self.flow), "--variant", "v1"
        )
        self.assertEqual(code, 2)
        self.assertIn("rep >= state reps", err)

        # Error rows account for a case consistently in baseline and candidate.
        error_flow = self.root / "error-flow"
        error_state = self.split("--test-fraction", "0.3", flow=error_flow)
        error_id = error_state["train_ids"][0]
        error_rows = [row for row in rows if row["prompt_id"] != error_id]
        self.ingest("baseline", error_rows, flow=error_flow)
        (error_flow / "baseline" / "errors.jsonl").write_text(
            json.dumps(
                {"prompt_id": error_id, "rep": 0, "error_class": "timeout"}
            )
            + "\n",
            encoding="utf-8",
        )
        baseline = self.evaluate("baseline", flow=error_flow)
        self.assertEqual(baseline["errors"]["by_class"], {"timeout": 1})
        self.assertEqual(
            baseline["splits"]["train"]["n_expected"], len(error_state["train_ids"])
        )
        self.ingest(
            "v1",
            [row for row in error_rows if row["prompt_id"] not in {error_id}],
            flow=error_flow,
        )
        (error_flow / "v1" / "errors.jsonl").write_text(
            json.dumps(
                {"prompt_id": error_id, "rep": 0, "error_class": "timeout"}
            )
            + "\n",
            encoding="utf-8",
        )
        candidate = self.evaluate("v1", flow=error_flow)
        self.assertEqual(candidate["errors"]["by_class"], {"timeout": 1})

    def test_spend_prices_and_budget_warning(self) -> None:
        prices_path = self.root / "prices.json"
        prices_path.write_text(json.dumps({"m": {"in": 1000, "out": 0}}), encoding="utf-8")
        self.split("--test-fraction", "0.3", "--prices", str(prices_path), "--budget", "0.5")
        rows = self.baseline_rows()
        self.ingest("baseline", rows)
        summary = self.evaluate("baseline")
        self.assertAlmostEqual(summary["spend_usd"], 0.6, places=6)
        self.assertAlmostEqual(summary["cumulative_spend_usd"], 0.6, places=6)
        self.assertAlmostEqual(summary["perf"]["total_cost_usd"], 0.6, places=6)
        self.assertTrue(summary["budget_exceeded"])
        self.assertTrue(any("exceeds budget" in warning for warning in summary["warnings"]))
        state = json.loads((self.flow / "_state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["prices"]["m"]["in"], 1000)


class AuditTests(HillclimbFlowCase):
    def _write_jsonl(self, name: str, rows: list[dict]) -> Path:
        path = self.root / name
        path.write_text(
            "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8"
        )
        return path

    def _audit(self, *extra: str) -> tuple[int, dict]:
        code, out, _ = self.run_cli("audit", "--flow", str(self.flow), *extra)
        return code, json.loads(out)

    def test_oracle_null_and_noise_floor(self) -> None:
        self.setup_baseline("--test-fraction", "0.3", "--min-delta", "0.3")
        oracle = self._write_jsonl(
            "oracle.jsonl",
            [
                {"prompt_id": c["id"], "rep": 0, "grade": {"pass": 1.0}}
                for c in self.cases
            ],
        )
        null = self._write_jsonl(
            "null.jsonl",
            [
                {"prompt_id": c["id"], "rep": 0, "grade": {"pass": 0.0}}
                for c in self.cases
            ],
        )
        code, result = self._audit("--oracle", str(oracle), "--null", str(null))
        self.assertEqual(code, 0, result)
        self.assertTrue(result["passed"])
        self.assertEqual(result["checks"]["oracle"]["mean"], 1.0)
        self.assertEqual(result["checks"]["null"]["mean"], 0.0)
        self.assertIn("summary_recomputed", result["checks"])

        bad_oracle = self._write_jsonl(
            "bad-oracle.jsonl",
            [
                {"prompt_id": c["id"], "rep": 0, "grade": {"pass": 0.0}}
                for c in self.cases
            ],
        )
        code, result = self._audit("--oracle", str(bad_oracle), "--null", str(null))
        self.assertEqual(code, 1)
        self.assertTrue(any("oracle scored" in failure for failure in result["failures"]))

        bad_null = self._write_jsonl(
            "bad-null.jsonl",
            [
                {"prompt_id": c["id"], "rep": 0, "grade": {"pass": 1.0}}
                for c in self.cases
            ],
        )
        code, result = self._audit("--oracle", str(oracle), "--null", str(bad_null))
        self.assertEqual(code, 1)
        self.assertTrue(any("null baseline scored" in failure for failure in result["failures"]))

        # Noise floor (0.236 on 18 test cases) exceeds a 0.05 min_delta.
        small_delta_flow = self.root / "small-delta"
        self.run_ok(
            "split",
            "--flow",
            str(small_delta_flow),
            "--cases",
            str(self.cases_path),
            "--goal",
            "pass",
            "--test-fraction",
            "0.3",
            "--min-delta",
            "0.05",
        )
        rows = self.baseline_rows()
        path = self.write_rows("baseline", rows, flow=small_delta_flow)
        self.run_ok(
            "ingest",
            "--flow",
            str(small_delta_flow),
            "--variant",
            "baseline",
            "--input",
            str(path),
            "--format",
            "jsonl",
        )
        code, out, _ = self.run_cli("audit", "--flow", str(small_delta_flow))
        result = json.loads(out)
        self.assertEqual(code, 1)
        self.assertTrue(
            any("exceeds the smallest actionable improvement" in failure for failure in result["failures"])
        )

    def test_grader_repeat_and_summary_mismatch(self) -> None:
        self.setup_baseline("--test-fraction", "0.3", "--min-delta", "0.3")
        rows = self.baseline_rows()
        repeat = []
        for index, row in enumerate(rows[:10]):
            repeat.append(row)
            flipped = dict(row)
            if index == 0:
                flipped["grade"] = {"pass": 1.0 - row["grade"]["pass"]}
            repeat.append(flipped)
        repeat_path = self._write_jsonl("repeat.jsonl", repeat)
        code, result = self._audit("--grader-repeat", str(repeat_path))
        self.assertEqual(code, 0, result)
        self.assertTrue(any("grader disagreed" in warning for warning in result["warnings"]))

        many_disagreements = []
        for row in rows[:10]:
            many_disagreements.append(row)
            flipped = dict(row)
            flipped["grade"] = {"pass": 1.0 - row["grade"]["pass"]}
            many_disagreements.append(flipped)
        bad_repeat_path = self._write_jsonl("bad-repeat.jsonl", many_disagreements)
        code, result = self._audit("--grader-repeat", str(bad_repeat_path))
        self.assertEqual(code, 1)
        self.assertTrue(any("grader disagreed" in failure for failure in result["failures"]))

        summary_path = self.flow / "baseline" / "summary.json"
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        summary["splits"]["test"]["metrics"]["pass"]["mean"] = 0.99
        summary_path.write_text(json.dumps(summary), encoding="utf-8")
        code, result = self._audit()
        self.assertEqual(code, 1)
        self.assertTrue(
            any("disagrees with raw results.jsonl" in failure for failure in result["failures"])
        )

    def test_train_test_mismatch_and_small_noise_problem(self) -> None:
        mismatch_flow = self.root / "mismatch"
        self.run_ok(
            "split",
            "--flow",
            str(mismatch_flow),
            "--cases",
            str(self.cases_path),
            "--goal",
            "pass",
            "--test-fraction",
            "0.3",
            "--min-delta",
            "0.3",
        )
        state = json.loads((mismatch_flow / "_state.json").read_text(encoding="utf-8"))
        test_ids = set(state["test_ids"])
        rows = self.baseline_rows(
            passed=lambda _i, case: case["id"] not in test_ids
        )
        path = self.write_rows("baseline", rows, flow=mismatch_flow)
        self.run_ok(
            "ingest",
            "--flow",
            str(mismatch_flow),
            "--variant",
            "baseline",
            "--input",
            str(path),
            "--format",
            "jsonl",
        )
        code, out, _ = self.run_cli("audit", "--flow", str(mismatch_flow))
        result = json.loads(out)
        self.assertEqual(code, 1)
        self.assertTrue(
            any("differ beyond noise" in failure for failure in result["failures"])
        )

        tiny = self.root / "tiny"
        tiny_cases = [{"id": f"t{i}", "tags": []} for i in range(12)]
        tiny_cases_path = self.root / "tiny-cases.json"
        tiny_cases_path.write_text(json.dumps(tiny_cases), encoding="utf-8")
        self.run_ok(
            "split",
            "--flow",
            str(tiny),
            "--cases",
            str(tiny_cases_path),
            "--goal",
            "pass",
            "--test-fraction",
            "0.3",
            "--seed",
            "5",
        )
        tiny_state = json.loads((tiny / "_state.json").read_text(encoding="utf-8"))
        tiny_test = set(tiny_state["test_ids"])
        tiny_rows = []
        test_seen = 0
        train_seen = 0
        for case in tiny_cases:
            if case["id"] in tiny_test:
                # Half the test cases pass.
                is_pass = test_seen % 2 == 0
                test_seen += 1
            else:
                # Half the train cases pass, keeping train/test means equal.
                is_pass = train_seen % 2 == 0
                train_seen += 1
            tiny_rows.append(
                {
                    "prompt_id": case["id"],
                    "rep": 0,
                    "grade": {"pass": 1.0 if is_pass else 0.0},
                }
            )
        tiny_rows_path = self.write_rows("baseline", tiny_rows, flow=tiny)
        self.run_ok(
            "ingest",
            "--flow",
            str(tiny),
            "--variant",
            "baseline",
            "--input",
            str(tiny_rows_path),
            "--format",
            "jsonl",
        )
        code, out, _ = self.run_cli("audit", "--flow", str(tiny))
        result = json.loads(out)
        self.assertEqual(code, 1)
        self.assertTrue(
            any("exceeds headroom" in failure for failure in result["failures"])
        )

    def test_harness_fingerprint_gates_evaluate(self) -> None:
        self.setup_baseline("--test-fraction", "0.3", "--min-delta", "0.3")
        runner = self.root / "runner.py"
        runner.write_text("print('v1')\n", encoding="utf-8")
        code, out, _ = self.run_cli(
            "audit",
            "--flow",
            str(self.flow),
            "--repo",
            str(self.root),
            "--harness-paths",
            "runner.py",
            "--approve-harness",
        )
        self.assertEqual(code, 0, out)
        improved = self.baseline_rows(passed=lambda _i, _c: True)
        self.ingest("v1", improved)
        summary = self.evaluate("v1", "--repo", str(self.root))
        self.assertEqual(summary["decision"], "keep")

        runner.write_text("print('v2')\n", encoding="utf-8")
        self.ingest("v2", self.baseline_rows())
        code, out, _ = self.run_cli("audit", "--flow", str(self.flow), "--repo", str(self.root))
        result = json.loads(out)
        self.assertEqual(code, 1)
        self.assertTrue(
            any("harness files changed" in failure for failure in result["failures"])
        )
        code, _, err = self.run_cli(
            "evaluate",
            "--flow",
            str(self.flow),
            "--variant",
            "v2",
            "--repo",
            str(self.root),
        )
        self.assertEqual(code, 2)
        self.assertIn("harness files changed", err)
        self.run_ok(
            "audit",
            "--flow",
            str(self.flow),
            "--repo",
            str(self.root),
            "--approve-harness",
        )
        result = self.evaluate("v2", "--repo", str(self.root))
        self.assertIn("decision", result)

        # A typo or missing harness path can never be approved.
        code, out, _ = self.run_cli(
            "audit",
            "--flow",
            str(self.flow),
            "--repo",
            str(self.root),
            "--harness-paths",
            "typo_runner.py",
            "--approve-harness",
        )
        result = json.loads(out)
        self.assertEqual(code, 1)
        self.assertTrue(
            any("do not exist as files" in failure for failure in result["failures"])
        )
        state = json.loads((self.flow / "_state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["harness_paths"], ["runner.py"])
        code, out, _ = self.run_cli(
            "audit",
            "--flow",
            str(self.flow),
            "--repo",
            str(self.root),
            "--harness-paths",
            "typo_runner.py",
        )
        self.assertEqual(code, 1)
        code, _, err = self.run_cli(
            "evaluate",
            "--flow",
            str(self.flow),
            "--variant",
            "v2",
            "--repo",
            str(self.root),
        )
        self.assertEqual(code, 2)
        self.assertIn("do not exist as files", err)

    def test_saturation_warning_and_missing_hold_metric(self) -> None:
        self.setup_baseline(
            "--test-fraction",
            "0.3",
            "--min-delta",
            "0.3",
            passed=lambda _i, _c: True,
        )
        code, result = self._audit()
        self.assertEqual(code, 0, result)
        self.assertTrue(
            any("headroom" in warning for warning in result["warnings"])
        )

        hold_flow = self.root / "hold-flow"
        self.run_ok(
            "split",
            "--flow",
            str(hold_flow),
            "--cases",
            str(self.cases_path),
            "--goal",
            "pass",
            "--hold",
            "cost_usd",
            "--test-fraction",
            "0.3",
        )
        rows = self.baseline_rows()
        path = self.write_rows("baseline", rows, flow=hold_flow)
        self.run_ok(
            "ingest",
            "--flow",
            str(hold_flow),
            "--variant",
            "baseline",
            "--input",
            str(path),
            "--format",
            "jsonl",
        )
        code, out, _ = self.run_cli(
            "evaluate", "--flow", str(hold_flow), "--variant", "baseline"
        )
        self.assertEqual(code, 2)
        code, out, _ = self.run_cli("audit", "--flow", str(hold_flow))
        result = json.loads(out)
        self.assertEqual(code, 1)
        self.assertTrue(
            any("hold metric" in failure for failure in result["failures"])
        )

    def test_report_command_prints_markdown(self) -> None:
        self.setup_baseline("--test-fraction", "0.3")
        code, out, _ = self.run_cli("report", "--flow", str(self.flow))
        self.assertEqual(code, 0)
        self.assertIn("# Eval hillclimb report", out)
        self.assertTrue((self.flow / "report.md").is_file())


if __name__ == "__main__":
    unittest.main()
