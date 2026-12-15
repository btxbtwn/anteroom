#!/usr/bin/env python3
"""Build reliable evals and hill-climb AI features without fooling yourself.

This is the repo-backed implementation of the build-eval / hillclimb workflow
described in Anthropic's "Automating eval design and hillclimbing with Claude"
(https://claude.dev/blog/automating-eval-design-and-hillclimbing/).  It keeps
the state, split, noise accounting, overfitting guard, and round decisions for
a hillclimb loop so any maintainer's agent follows the same rules.

Workflow (all state lives under ``.hillclimb/<flow>/`` and stays untracked):

    # 1. Fix a random, tag-stratified train/test split before seeing scores.
    python3 scripts/eval_hillclimb.py split --flow .hillclimb/listing \\
        --cases anteroom/server/tests/fixtures/generation_cases.json \\
        --goal pass --hold cost_usd --reps 2 --min-delta 0.05

    # 2. Turn an existing eval runner's output into canonical per-case rows.
    #    Adapters default to rep 0; use --rep N and repeat the run to build
    #    the reps required by `split --reps N`.
    python3 scripts/eval_hillclimb.py ingest --flow .hillclimb/listing \\
        --variant baseline --input /path/to/report.json \\
        --format generation-report

    # 3. Validate the eval before spending rounds (oracle/null, grader repeat,
    #    noise floor vs headroom, baseline train/test equivalence).
    python3 scripts/eval_hillclimb.py audit --flow .hillclimb/listing \\
        --oracle oracle.jsonl --null null.jsonl

    # 4. Score each round; the gate says keep or revert (overfit/regression/noise).
    python3 scripts/eval_hillclimb.py evaluate --flow .hillclimb/listing \\
        --variant baseline
    python3 scripts/eval_hillclimb.py evaluate --flow .hillclimb/listing \\
        --variant v1

    # 5. Rebuild report.md + trajectory/scores.tsv at any time.
    python3 scripts/eval_hillclimb.py report --flow .hillclimb/listing

Canonical ``results.jsonl`` row (one JSON object per case and repetition):
    {"prompt_id": "case_1", "rep": 0, "grade": {"pass": 1.0},
     "status": "ok", "tags": ["tag"], "model": "...",
     "usage": {"input_tokens": 0, "output_tokens": 0,
               "cached_input_tokens": 0, "cache_write_input_tokens": 0},
     "latency_s": 1.0, "cost_usd": 0.0}

Rows whose ``status`` is not ``ok`` are counted but excluded from means.
Harness/serving failures belong in ``errors.jsonl`` beside ``results.jsonl``,
never in ``results.jsonl``.  A duplicate ``(prompt_id, rep)`` is rejected.
Metrics that do not apply to a case are explicitly masked (set to ``null`` in
``grade`` or listed in ``masked``); dropping a metric silently is a coverage
failure so denominators cannot shrink.

This script is deliberately stdlib-only and never calls a model or network.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import re
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_TEST_FRACTION = 0.3
DEFAULT_SEED = 7
DEFAULT_REPS = 1
DEFAULT_STALL_ROUNDS = 3
BOOTSTRAP_RESAMPLES = 2000
BOOTSTRAP_SEED = 20261215
VARIANT_RE = re.compile(r"^(baseline|v\d+)$")
ID_KEYS = ("prompt_id", "case_id", "id")
LOWER_IS_BETTER = {
    "cost_usd",
    "latency_s",
    "error_rate",
    "noise_rate",
    "invariant_violations",
    "hallucination_rate",
    "overwrite_rate",
    "correction_rate",
    "false_positive_rate",
}
LOWER_IS_BETTER_SUFFIXES = ("_violations", "_cost", "_latency", "_rate_error")


class EvalError(Exception):
    """A configuration, contract, or state error the caller must fix."""


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise EvalError(f"file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise EvalError(f"invalid JSON in {path}: {exc}") from exc


def write_json(path: Path, data: Any) -> None:
    _atomic_write(path, json.dumps(data, indent=2, sort_keys=False) + "\n")


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def load_state(flow: Path) -> dict[str, Any]:
    path = flow / "_state.json"
    if not path.is_file():
        raise EvalError(
            f"{path} does not exist; run `split` first to fix the case split and goal"
        )
    state = read_json(path)
    if not isinstance(state, dict):
        raise EvalError(f"{path} must contain a JSON object")
    return state


def save_state(flow: Path, state: dict[str, Any]) -> None:
    write_json(flow / "_state.json", state)


def _normalize_variant(name: str) -> str:
    if not isinstance(name, str) or not VARIANT_RE.match(name):
        raise EvalError(f"variant must be 'baseline' or 'vN' (e.g. v1), got {name!r}")
    return name


def _normalize_grade(
    grade_raw: Any, default_metric: str, cid: str
) -> tuple[dict[str, float], list[str]]:
    if isinstance(grade_raw, bool):
        return {default_metric: 1.0 if grade_raw else 0.0}, []
    if isinstance(grade_raw, (int, float)) and not isinstance(grade_raw, bool):
        return {default_metric: float(grade_raw)}, []
    if isinstance(grade_raw, dict):
        grade: dict[str, float] = {}
        masked: list[str] = []
        for metric, value in grade_raw.items():
            if value is None:
                masked.append(str(metric))
                continue
            if isinstance(value, bool):
                grade[str(metric)] = 1.0 if value else 0.0
            elif isinstance(value, (int, float)):
                grade[str(metric)] = float(value)
            else:
                raise EvalError(
                    f"{cid}: grade[{metric!r}] must be a number or bool, got {type(value).__name__}"
                )
        if not grade and not masked:
            raise EvalError(f"{cid}: grade object has no numeric metrics")
        return grade, masked
    raise EvalError(
        f"{cid}: grade must be a bool, number, or {{metric: number}} object, got {type(grade_raw).__name__}"
    )


def normalize_row(raw: Any, default_metric: str = "pass") -> dict[str, Any]:
    """Validate and canonicalize one per-(case, rep) result row."""
    if not isinstance(raw, dict):
        raise EvalError("result row must be a JSON object")
    cid = next((raw.get(k) for k in ID_KEYS if raw.get(k) is not None), None)
    if not isinstance(cid, str) or not cid.strip():
        raise EvalError("result row needs a non-empty prompt_id, case_id, or id")
    rep_raw = raw.get("rep", 0)
    if isinstance(rep_raw, bool) or not isinstance(rep_raw, int) or rep_raw < 0:
        raise EvalError(f"{cid}: rep must be a non-negative integer")
    grade_raw = raw.get("grade")
    if grade_raw is None and "passed" in raw:
        grade_raw = bool(raw["passed"])
    grade, masked = _normalize_grade(grade_raw, default_metric, cid)
    masked_raw = raw.get("masked") or []
    if not isinstance(masked_raw, list) or any(
        not isinstance(item, str) for item in masked_raw
    ):
        raise EvalError(f"{cid}: masked must be a list of metric names")
    masked_metrics = sorted(set(masked) | set(masked_raw))
    overlap = set(grade) & set(masked_metrics)
    if overlap:
        raise EvalError(
            f"{cid}: metrics cannot be both numeric and masked: {sorted(overlap)}"
        )
    status = raw.get("status", "ok")
    if not isinstance(status, str) or not status:
        raise EvalError(f"{cid}: status must be a non-empty string")
    tags_raw = raw.get("tags") or []
    if not isinstance(tags_raw, list) or any(not isinstance(tag, str) for tag in tags_raw):
        raise EvalError(f"{cid}: tags must be a list of strings")
    row: dict[str, Any] = {
        "prompt_id": cid,
        "rep": rep_raw,
        "grade": grade,
        "status": status,
        "tags": list(tags_raw),
    }
    if masked_metrics:
        row["masked"] = masked_metrics
    for key in ("model", "judge_model", "error_class"):
        if raw.get(key) not in (None, ""):
            row[key] = str(raw[key])
    for key in ("usage", "judge_usage"):
        usage_raw = raw.get(key)
        if isinstance(usage_raw, dict):
            usage: dict[str, int] = {}
            for name, value in usage_raw.items():
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    usage[str(name)] = int(value)
            if usage:
                row[key] = usage
    for key in ("latency_s", "cost_usd"):
        value = raw.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            row[key] = float(value)
    explanation = raw.get("explanation")
    if isinstance(explanation, dict):
        row["explanation"] = {str(k): str(v) for k, v in explanation.items()}
    meta = raw.get("meta")
    if isinstance(meta, dict):
        row["meta"] = meta
    return row


def read_rows_file(path: Path, *, allow_duplicates: bool = False) -> list[dict[str, Any]]:
    if not path.is_file():
        raise EvalError(f"results file not found: {path}")
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            raise EvalError(f"{path}:{line_no}: invalid JSON: {exc}") from exc
        row = normalize_row(raw)
        key = (row["prompt_id"], row["rep"])
        if key in seen and not allow_duplicates:
            raise EvalError(
                f"{path}:{line_no}: duplicate (case, rep) {key}; score each attempt strictly and keep one row per (case, rep)"
            )
        seen.add(key)
        rows.append(row)
    return rows


def write_rows_file(path: Path, rows: list[dict[str, Any]]) -> None:
    lines = [json.dumps(row, ensure_ascii=False) for row in rows]
    _atomic_write(path, "\n".join(lines) + ("\n" if lines else ""))


def read_errors_file(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    errors: list[dict[str, Any]] = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            raise EvalError(f"{path}:{line_no}: invalid JSON: {exc}") from exc
        if not isinstance(raw, dict):
            raise EvalError(f"{path}:{line_no}: error row must be a JSON object")
        errors.append(raw)
    return errors


def error_classes(errors: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for error in errors:
        key = str(error.get("error_class") or "unknown")
        key = key.split(":", 1)[0] if key.startswith("failed:") else key
        counts[key] = counts.get(key, 0) + 1
    return counts


def _extract_case_entries(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, dict) and isinstance(data.get("cases"), list):
        items = data["cases"]
    elif isinstance(data, list):
        items = data
    else:
        raise EvalError("cases input must be a list or an object with a 'cases' list")
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        if isinstance(item, str):
            cid, tags = item, []
        elif isinstance(item, dict):
            cid = next((item.get(k) for k in ID_KEYS if item.get(k) is not None), None)
            if not isinstance(cid, str) or not cid:
                raise EvalError(f"case #{index} has no id")
            raw_tags = item.get("tags")
            if isinstance(raw_tags, list) and all(isinstance(tag, str) for tag in raw_tags):
                tags = list(raw_tags)
            elif isinstance(item.get("category"), str) and item["category"]:
                tags = [item["category"]]
            else:
                tags = []
        else:
            raise EvalError(f"case #{index} must be a string or an object")
        if cid in seen:
            raise EvalError(f"duplicate case id {cid!r}")
        seen.add(cid)
        entries.append({"id": cid, "tags": tags})
    if not entries:
        raise EvalError("no cases found")
    return entries


def load_case_entries_from_path(path: Path) -> list[dict[str, Any]]:
    """Read cases from a cases JSON file or a canonical results.jsonl file."""
    if path.suffix == ".jsonl":
        rows = read_rows_file(path)
        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in rows:
            if row["prompt_id"] in seen:
                continue
            seen.add(row["prompt_id"])
            entries.append({"id": row["prompt_id"], "tags": list(row["tags"])})
        if not entries:
            raise EvalError(f"no rows found in {path}")
        return entries
    return _extract_case_entries(read_json(path))


def split_case_entries(
    entries: list[dict[str, Any]], test_fraction: float, seed: int
) -> tuple[list[str], list[str], dict[str, Any]]:
    """Random, tag-stratified split. Never selects cases by baseline score."""
    if not (0.0 <= test_fraction < 1.0):
        raise EvalError("--test-fraction must be >= 0 and < 1")
    ids = [entry["id"] for entry in entries]
    if test_fraction == 0.0:
        return sorted(ids), [], {
            "test_fraction": 0.0,
            "seed": seed,
            "stratified_by": None,
            "strata": {"all": {"total": len(ids), "test": 0}},
            "directional": True,
        }
    if len(ids) < 2:
        raise EvalError(
            "a train/test split needs at least 2 cases; use --test-fraction 0 for a directional eval"
        )
    strata: dict[str, list[str]] = {}
    has_tags = False
    for entry in entries:
        tag = entry["tags"][0] if entry.get("tags") else ""
        if tag:
            has_tags = True
        strata.setdefault(tag, []).append(entry["id"])
    rng = random.Random(seed)
    train: list[str] = []
    test: list[str] = []
    singletons: list[str] = []
    for key in sorted(strata):
        group = sorted(strata[key])
        rng.shuffle(group)
        if len(group) == 1:
            singletons.append(group[0])
            continue
        count = int(round(len(group) * test_fraction))
        count = max(1, min(len(group) - 1, count))
        test.extend(group[:count])
        train.extend(group[count:])
    if singletons:
        # Strata too small to split on their own are pooled and allocated with
        # the seeded RNG at the requested fraction instead of all landing in train.
        rng.shuffle(singletons)
        count = int(round(len(singletons) * test_fraction))
        test.extend(singletons[:count])
        train.extend(singletons[count:])
    if not test:
        moved = train[rng.randrange(len(train))]
        train.remove(moved)
        test.append(moved)
    if not train:
        moved = test[rng.randrange(len(test))]
        test.remove(moved)
        train.append(moved)
    stratum_info = {
        key: {
            "total": len(group_ids),
            "test": sum(1 for cid in group_ids if cid in set(test)),
        }
        for key, group_ids in sorted(strata.items())
    }
    return sorted(train), sorted(test), {
        "test_fraction": test_fraction,
        "seed": seed,
        "stratified_by": "tags[0]" if has_tags else None,
        "strata": stratum_info,
        "directional": False,
    }


def _percentile(sorted_values: list[float], q: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (q / 100.0) * (len(sorted_values) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return sorted_values[lo]
    frac = rank - lo
    return sorted_values[lo] * (1.0 - frac) + sorted_values[hi] * frac


def bootstrap_mean_ci(
    values: list[float],
    *,
    seed: int = BOOTSTRAP_SEED,
    resamples: int = BOOTSTRAP_RESAMPLES,
) -> tuple[float, float]:
    if not values:
        raise EvalError("cannot bootstrap an empty value list")
    if len(values) == 1:
        return values[0], values[0]
    rng = random.Random(seed)
    n = len(values)
    means: list[float] = []
    for _ in range(resamples):
        total = 0.0
        for _ in range(n):
            total += values[rng.randrange(n)]
        means.append(total / n)
    means.sort()
    return _percentile(means, 2.5), _percentile(means, 97.5)


def paired_delta_ci(
    base: dict[str, float], cand: dict[str, float], direction_sign: float
) -> dict[str, Any]:
    """Paired per-case difference in improvement direction (positive = better)."""
    common = sorted(set(base) & set(cand))
    if not common:
        return {"n_cases": 0, "delta": None, "ci_low": None, "ci_high": None}
    diffs = [(cand[cid] - base[cid]) * direction_sign for cid in common]
    delta = sum(diffs) / len(diffs)
    ci_low, ci_high = bootstrap_mean_ci(diffs)
    return {
        "n_cases": len(common),
        "delta": delta,
        "ci_low": ci_low,
        "ci_high": ci_high,
    }


def compute_noise_floor(case_scores: list[float], kind: str, reps: float) -> float:
    """Conservative 95% noise floor on a split at its actual case/rep count."""
    n = len(case_scores)
    if n == 0:
        return 1.0
    if kind == "binary":
        # Matches the post's rule of thumb: ~1/sqrt(cases * reps) for a pass rate.
        return min(1.0, 1.0 / math.sqrt(max(1.0, n * max(1.0, reps))))
    sd = statistics.stdev(case_scores) if n > 1 else 0.0
    return min(1.0, 1.96 * sd / math.sqrt(n))


def _heuristic_better(metric: str) -> str:
    if metric in LOWER_IS_BETTER or metric.endswith(LOWER_IS_BETTER_SUFFIXES):
        return "lower"
    return "higher"


def _row_metric_value(row: dict[str, Any], metric: str) -> float | None:
    """Read a metric from the grade dict, falling back to top-level perf fields."""
    value = row["grade"].get(metric)
    if value is not None:
        return float(value)
    if metric in ("cost_usd", "latency_s"):
        perf = row.get(metric)
        if isinstance(perf, (int, float)) and not isinstance(perf, bool):
            return float(perf)
    return None


def _row_metric_masked(row: dict[str, Any], metric: str) -> bool:
    return metric in (row.get("masked") or [])


def _metric_values(rows: list[dict[str, Any]], metric: str) -> list[float]:
    values: list[float] = []
    for row in rows:
        if row.get("status", "ok") != "ok":
            continue
        value = _row_metric_value(row, metric)
        if value is not None:
            values.append(value)
    return values


def _row_metric_names(rows: list[dict[str, Any]]) -> list[str]:
    names: list[str] = []
    for row in rows:
        for metric in (*row["grade"], *(row.get("masked") or [])):
            if metric not in names:
                names.append(metric)
    for perf in ("cost_usd", "latency_s"):
        if perf not in names and _metric_values(rows, perf):
            names.append(perf)
    return names


def prepare_metrics(state: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Resolve metric metadata (order, kind, better direction) and the goal."""
    ordered: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    for item in state.get("metrics") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        mid = str(item["id"])
        entry: dict[str, Any] = {
            "id": mid,
            "kind": str(item.get("kind") or "binary"),
            "label": str(item.get("label") or mid),
            "better": str(item.get("better") or _heuristic_better(mid)),
        }
        if entry["better"] not in ("higher", "lower"):
            raise EvalError(f"metric {mid!r} has invalid better={entry['better']!r}")
        by_id[mid] = entry
        ordered.append(entry)
    for metric in _row_metric_names(rows):
        if metric in by_id:
            continue
        values = _metric_values(rows, metric)
        kind = "binary" if values and all(v in (0.0, 1.0) for v in values) else "float"
        entry = {
            "id": metric,
            "kind": kind,
            "label": metric,
            "better": _heuristic_better(metric),
        }
        by_id[metric] = entry
        ordered.append(entry)
    # Guardrail metrics may name a perf field before every row records it;
    # keep them in metadata so the gate flags a missing guardrail instead of
    # silently dropping the constraint.
    for metric in (state.get("goal") or {}).get("hold") or []:
        if isinstance(metric, str) and metric and metric not in by_id:
            entry = {
                "id": metric,
                "kind": "float",
                "label": metric,
                "better": _heuristic_better(metric),
            }
            by_id[metric] = entry
            ordered.append(entry)
    if not ordered:
        raise EvalError("no numeric metrics found in results")
    goal = dict(state.get("goal") or {})
    target = goal.get("target")
    if target is None:
        binaries = [entry for entry in ordered if entry["kind"] == "binary"]
        target = binaries[0]["id"] if binaries else ordered[0]["id"]
    if target not in by_id:
        raise EvalError(
            f"goal target metric {target!r} is not present in the results; metrics: {sorted(by_id)}"
        )
    direction = goal.get("direction")
    if direction is None:
        direction = by_id[target]["better"]
    if direction not in ("higher", "lower"):
        raise EvalError(f"goal direction must be 'higher' or 'lower', got {direction!r}")
    hold: list[str] = []
    for metric in goal.get("hold") or []:
        if isinstance(metric, str) and metric and metric not in hold:
            hold.append(metric)
    state["metrics"] = ordered
    state["goal"] = {"target": target, "direction": direction, "hold": hold}
    return ordered


def _direction_sign(entries: list[dict[str, Any]], metric: str) -> float:
    for entry in entries:
        if entry["id"] == metric:
            return 1.0 if entry.get("better", "higher") == "higher" else -1.0
    return 1.0 if _heuristic_better(metric) == "higher" else -1.0


def case_score_map(
    rows: list[dict[str, Any]], metric: str, ids: list[str]
) -> dict[str, float]:
    allowed = set(ids)
    values: dict[str, list[float]] = {}
    for row in rows:
        if row["prompt_id"] not in allowed:
            continue
        if row.get("status", "ok") != "ok":
            continue
        value = _row_metric_value(row, metric)
        if value is None:
            continue
        values.setdefault(row["prompt_id"], []).append(value)
    return {
        cid: sum(case_values) / len(case_values)
        for cid, case_values in sorted(values.items())
    }


def _metric_coverage(
    rows: list[dict[str, Any]], ids: list[str], metric: str
) -> dict[str, Any]:
    """Per-case metric applicability: numeric, explicitly masked, or missing."""
    allowed = set(ids)
    per_case_values: dict[str, list[float]] = {}
    masked_counts: dict[str, int] = {}
    missing_rows = 0
    for row in rows:
        if row["prompt_id"] not in allowed or row.get("status", "ok") != "ok":
            continue
        value = _row_metric_value(row, metric)
        masked = _row_metric_masked(row, metric)
        if value is not None and not masked:
            per_case_values.setdefault(row["prompt_id"], []).append(value)
        elif value is None and masked:
            masked_counts[row["prompt_id"]] = masked_counts.get(row["prompt_id"], 0) + 1
        else:
            missing_rows += 1
    inconsistent = sorted(set(per_case_values) & set(masked_counts))
    return {
        "ok_rows": sum(
            1
            for row in rows
            if row["prompt_id"] in allowed and row.get("status", "ok") == "ok"
        ),
        "missing_rows": missing_rows,
        "inconsistent_cases": inconsistent,
        "value_cases": set(per_case_values) - set(inconsistent),
        "masked_cases": set(masked_counts) - set(inconsistent),
        "seen_cases": set(per_case_values) | set(masked_counts),
        "per_case_values": per_case_values,
    }


def _coverage_problem(coverage: dict[str, Any]) -> str:
    problems: list[str] = []
    if coverage["missing_rows"]:
        problems.append(f"{coverage['missing_rows']} ok rows have neither a value nor an explicit mask")
    if coverage["inconsistent_cases"]:
        problems.append(
            "mixed masked and numeric rows for cases "
            + ", ".join(coverage["inconsistent_cases"][:3])
        )
    return "; ".join(problems)


def _raise_coverage_problem(
    coverage: dict[str, Any], metric: str, split_name: str, label: str
) -> None:
    problem = _coverage_problem(coverage)
    if problem:
        raise EvalError(
            f"{label} coverage for metric {metric!r} on {split_name} split is incomplete: {problem}"
        )
    if not coverage["value_cases"]:
        raise EvalError(
            f"{label} has no scored cases for metric {metric!r} on {split_name} split"
        )


def _split_stats(
    rows: list[dict[str, Any]],
    ids: list[str],
    metrics: list[dict[str, Any]],
    reps: int,
) -> dict[str, Any]:
    allowed = set(ids)
    metric_stats: dict[str, Any] = {}
    for metric in metrics:
        mid = metric["id"]
        coverage = _metric_coverage(rows, ids, mid)
        per_case_values = {
            cid: values
            for cid, values in coverage["per_case_values"].items()
            if cid in coverage["value_cases"]
        }
        case_scores = {
            cid: sum(case_values) / len(case_values)
            for cid, case_values in sorted(per_case_values.items())
        }
        n = len(case_scores)
        if not n:
            metric_stats[mid] = {
                "mean": None,
                "n_cases": 0,
                "ci_low": None,
                "ci_high": None,
                "noise_floor": None,
                "headroom": None,
                "missing_cases": len(ids) - len(coverage["masked_cases"]),
                "masked_cases": len(coverage["masked_cases"]),
                "missing_metric_rows": coverage["missing_rows"]
                + len(coverage["inconsistent_cases"]),
                "observed_reps": 0.0,
            }
            continue
        values = [case_scores[cid] for cid in sorted(case_scores)]
        mean = sum(values) / n
        ci_low, ci_high = bootstrap_mean_ci(values)
        observed_reps = sum(len(v) for v in per_case_values.values()) / n
        noise_floor = compute_noise_floor(values, metric["kind"], observed_reps)
        headroom = None
        if metric["kind"] == "binary":
            headroom = (
                max(0.0, 1.0 - mean)
                if metric.get("better", "higher") == "higher"
                else max(0.0, mean)
            )
        metric_stats[mid] = {
            "mean": mean,
            "n_cases": n,
            "ci_low": ci_low,
            "ci_high": ci_high,
            "noise_floor": noise_floor,
            "headroom": headroom,
            "missing_cases": len(ids) - n - len(coverage["masked_cases"]),
            "masked_cases": len(coverage["masked_cases"]),
            "missing_metric_rows": coverage["missing_rows"]
            + len(coverage["inconsistent_cases"]),
            "observed_reps": observed_reps,
        }
    return {
        "n_expected": len(ids),
        "n_cases": max((stat["n_cases"] for stat in metric_stats.values()), default=0),
        "metrics": metric_stats,
    }


def _splits_for(
    rows: list[dict[str, Any]],
    train_ids: list[str],
    test_ids: list[str],
    metrics: list[dict[str, Any]],
    reps: int,
) -> dict[str, Any]:
    splits: dict[str, Any] = {"train": _split_stats(rows, train_ids, metrics, reps)}
    if test_ids:
        splits["test"] = _split_stats(rows, test_ids, metrics, reps)
    return splits


def _number(value: Any) -> float | None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        return None
    return float(value)


def _usage_cost(
    model: Any, usage: Any, prices: dict[str, Any]
) -> float | None:
    """Price one call/row usage for a model, honoring cache token rates.

    ``input_tokens`` is treated as total input when cache tokens are stored as
    subset fields (``cached_input_tokens`` / ``cache_write_input_tokens``, the
    shape of ``services/model_usage.py`` records). Legacy additive keys
    ``cache_read_input_tokens`` / ``cache_creation_input_tokens`` mean cache
    tokens are separate from ``input_tokens`` and are added once.
    """
    if not isinstance(model, str) or not isinstance(usage, dict):
        return None
    price = prices.get(model)
    if not isinstance(price, dict):
        return None
    rate_in = _number(price.get("in")) or 0.0
    rate_out = _number(price.get("out")) or 0.0
    input_tokens = _number(usage.get("input_tokens"))
    if input_tokens is None:
        input_tokens = _number(usage.get("prompt_tokens")) or 0.0
    output_tokens = _number(usage.get("output_tokens"))
    if output_tokens is None:
        output_tokens = _number(usage.get("completion_tokens")) or 0.0
    cached_subset = _number(usage.get("cached_input_tokens"))
    written_subset = _number(usage.get("cache_write_input_tokens"))
    if cached_subset is not None or written_subset is not None:
        cached = cached_subset or 0.0
        written = written_subset or 0.0
        uncached = max(0.0, input_tokens - cached - written)
    else:
        uncached = input_tokens
        cached = _number(usage.get("cache_read_input_tokens")) or 0.0
        written = _number(usage.get("cache_creation_input_tokens")) or 0.0
    return (
        uncached * rate_in
        + cached * rate_in * 0.1
        + written * rate_in * 1.25
        + output_tokens * rate_out
    ) / 1_000_000.0


def _usage_total_tokens(usage: Any) -> int | None:
    if not isinstance(usage, dict):
        return None
    total = _number(usage.get("total_tokens"))
    if total is not None:
        return int(total)
    input_tokens = _number(usage.get("input_tokens"))
    if input_tokens is None:
        input_tokens = _number(usage.get("prompt_tokens"))
    output_tokens = _number(usage.get("output_tokens"))
    if output_tokens is None:
        output_tokens = _number(usage.get("completion_tokens"))
    if input_tokens is None and output_tokens is None:
        return None
    total_tokens = (input_tokens or 0.0) + (output_tokens or 0.0)
    if (
        _number(usage.get("cached_input_tokens")) is None
        and _number(usage.get("cache_write_input_tokens")) is None
    ):
        total_tokens += (_number(usage.get("cache_read_input_tokens")) or 0.0)
        total_tokens += (_number(usage.get("cache_creation_input_tokens")) or 0.0)
    return int(total_tokens)


def compute_row_cost(row: dict[str, Any], prices: dict[str, Any]) -> float | None:
    if isinstance(row.get("cost_usd"), (int, float)) and not isinstance(row.get("cost_usd"), bool):
        return float(row["cost_usd"])
    total = 0.0
    known = False
    for model_key, usage_key in (("model", "usage"), ("judge_model", "judge_usage")):
        cost = _usage_cost(row.get(model_key), row.get(usage_key), prices)
        if cost is not None:
            total += cost
            known = True
    return total if known else None


def _variant_spend(
    rows: list[dict[str, Any]], errors: list[dict[str, Any]], prices: dict[str, Any]
) -> float | None:
    total = 0.0
    known = False
    for row in (*rows, *errors):
        cost = compute_row_cost(row, prices)
        if cost is not None:
            total += cost
            known = True
    return total if known else None


def _fill_row_costs(rows: list[dict[str, Any]], prices: dict[str, Any]) -> None:
    """Attach derived per-row cost so it can act as a guardrail metric."""
    if not prices:
        return
    for row in rows:
        if "cost_usd" not in row:
            cost = compute_row_cost(row, prices)
            if cost is not None:
                row["cost_usd"] = cost


def _perf_summary(rows: list[dict[str, Any]], prices: dict[str, Any]) -> dict[str, Any]:
    latencies = [
        float(row["latency_s"])
        for row in rows
        if row.get("status", "ok") == "ok"
        and isinstance(row.get("latency_s"), (int, float))
        and not isinstance(row.get("latency_s"), bool)
    ]
    tokens = 0
    token_known = False
    for row in rows:
        row_tokens = _usage_total_tokens(row.get("usage"))
        if row_tokens is not None:
            tokens += row_tokens
            token_known = True
    costs = [compute_row_cost(row, prices) for row in rows]
    known_costs = [cost for cost in costs if cost is not None]
    return {
        "avg_latency_s": (sum(latencies) / len(latencies)) if latencies else None,
        "total_tokens": tokens if token_known else None,
        "total_cost_usd": sum(known_costs) if known_costs else None,
        "n_rows": len(rows),
    }


def missing_harness_paths(repo: Path, paths: list[str]) -> list[str]:
    return [rel for rel in sorted(paths) if not (repo / rel).is_file()]


def compute_harness_sha(repo: Path, paths: list[str]) -> str:
    missing = missing_harness_paths(repo, paths)
    if missing:
        raise EvalError(
            "harness paths do not exist as files: " + ", ".join(missing)
        )
    digest = hashlib.sha256()
    for rel in sorted(paths):
        digest.update(rel.encode("utf-8") + b"\0")
        digest.update((repo / rel).read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def assert_harness_current(flow: Path, state: dict[str, Any], repo: Path) -> None:
    paths = [p for p in (state.get("harness_paths") or []) if isinstance(p, str) and p]
    if not paths:
        return
    current = compute_harness_sha(repo, paths)
    approved = state.get("harness_sha")
    if not approved:
        raise EvalError(
            "harness paths are configured but not approved; review the runner/grader and run "
            "`audit --approve-harness`"
        )
    if approved != current:
        raise EvalError(
            "harness files changed since approval; review the diff and run `audit --approve-harness` "
            "before scoring another round"
        )


def _safe_read_summary(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = read_json(path)
    except EvalError:
        return None
    return data if isinstance(data, dict) else None


def _read_variant_rows(flow: Path, variant: str) -> list[dict[str, Any]]:
    path = flow / variant / "results.jsonl"
    if not path.is_file():
        return []
    try:
        return read_rows_file(path)
    except EvalError:
        return []


def _upsert_round(state: dict[str, Any], entry: dict[str, Any]) -> None:
    rounds = [
        item
        for item in (state.get("rounds") or [])
        if int(item.get("round", -1)) != int(entry["round"])
    ]
    rounds.append(entry)
    rounds.sort(key=lambda item: int(item["round"]))
    state["rounds"] = rounds


def _best_before(state: dict[str, Any], round_no: int) -> dict[str, Any] | None:
    """Best kept/baseline round strictly before ``round_no``."""
    candidates = [
        entry
        for entry in (state.get("rounds") or [])
        if int(entry.get("round", -1)) < round_no
        and entry.get("decision") in ("baseline", "keep", "keep_directional")
    ]
    if not candidates:
        return None
    entry = max(candidates, key=lambda item: int(item.get("round", 0)))
    test_score = entry.get("test_score")
    return {
        "round": int(entry.get("round", 0)),
        "variant": str(entry.get("variant")),
        "test_score": test_score,
        "train_score": entry.get("train_score"),
        "score": test_score if test_score is not None else entry.get("train_score"),
    }


def _split_means(splits: dict[str, Any]) -> dict[str, dict[str, float | None]]:
    return {
        split_name: {
            mid: stat.get("mean") for mid, stat in split_data["metrics"].items()
        }
        for split_name, split_data in splits.items()
    }


def _variant_label(flow: Path, variant: str) -> str:
    if variant == "baseline":
        return "baseline"
    change_path = flow / variant / "change.md"
    if change_path.is_file():
        for line in change_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip().lstrip("#").strip()
            if stripped:
                return stripped
    return variant


def _fmt_score(value: Any) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value:.4f}"
    return "—"


def _render_scores_tsv(flow: Path, state: dict[str, Any]) -> str:
    target = (state.get("goal") or {}).get("target")
    train_ids = list(state.get("train_ids") or [])
    test_ids = list(state.get("test_ids") or [])
    all_ids = train_ids + test_ids
    rounds = sorted(state.get("rounds") or [], key=lambda item: int(item["round"]))
    variants = [str(item["variant"]) for item in rounds]
    per_variant: list[dict[str, float]] = []
    for variant in variants:
        rows = _read_variant_rows(flow, variant)
        per_variant.append(case_score_map(rows, target, all_ids) if target else {})
    train_set = set(train_ids)
    lines = ["\t".join(["case_id", "split", *variants])]
    for cid in all_ids:
        split = "train" if cid in train_set else "test"
        cells = [_fmt_score(scores.get(cid)) if cid in scores else "" for scores in per_variant]
        lines.append("\t".join([cid, split, *cells]))
    return "\n".join(lines) + "\n"


def _render_report_markdown(flow: Path, state: dict[str, Any]) -> str:
    goal = state.get("goal") or {}
    target = goal.get("target")
    direction = goal.get("direction")
    hold = list(goal.get("hold") or [])
    split = state.get("split") or {}
    train_ids = list(state.get("train_ids") or [])
    test_ids = list(state.get("test_ids") or [])
    lines = ["# Eval hillclimb report", ""]
    lines.append(f"- Flow: `{state.get('flow') or flow.name}`")
    lines.append(f"- Goal: `{target}` ({direction})" + (f"; hold: {', '.join(f'`{m}`' for m in hold)}" if hold else ""))
    if test_ids:
        lines.append(
            f"- Split: {len(train_ids)} train / {len(test_ids)} test "
            f"(seed {split.get('seed')}, test fraction {split.get('test_fraction')}, "
            f"stratified by {split.get('stratified_by') or 'none'})"
        )
    else:
        lines.append(
            f"- Split: {len(train_ids)} cases scored whole-set each round "
            f"(directional: no held-out split; improvements need repeated runs)"
        )
    best = state.get("best")
    if isinstance(best, dict):
        best_score = best.get("test_score")
        if best_score is None:
            best_score = best.get("score")
        where = "test" if test_ids else "score"
        lines.append(f"- Best: round {best.get('round')} ({where} {_fmt_score(best_score)})")
    rounds = sorted(state.get("rounds") or [], key=lambda item: int(item["round"]))
    last = rounds[-1] if rounds else None
    if last and last.get("stalled"):
        lines.append(
            "- Status: **stalled** — two or three rounds without a held-out gain. "
            "Bucket the remaining train failures by root cause (artifact gap, grader disagreement, "
            "harness/infra, structural, variance) before another content round."
        )
    lines.append("")
    perf_fields: list[str] = []
    for item in state.get("perf_fields") or []:
        if isinstance(item, dict) and item.get("id"):
            perf_fields.append(str(item["id"]))
    for candidate in ("cost_usd", "latency_s"):
        if candidate not in perf_fields and any(
            (entry.get("perf") or {}).get("total_cost_usd" if candidate == "cost_usd" else "avg_latency_s") is not None
            for entry in rounds
        ):
            perf_fields.append(candidate)
    header = ["round", "change", "test", "train"]
    for metric in hold:
        header.append(f"hold:{metric}")
    for field in perf_fields:
        header.append(field)
    header += ["spend_usd", "decision"]
    lines.append("| " + " | ".join(header) + " |")
    lines.append("| " + " | ".join(["---"] * len(header)) + " |")
    for entry in rounds:
        label_cell = str(entry.get("label") or entry.get("variant") or "").replace("|", "\\|")
        row = [str(entry.get("round")), label_cell]
        row.append(_fmt_score(entry.get("test_score")))
        row.append(_fmt_score(entry.get("train_score")))
        split_means = entry.get("split_means") or {}
        for metric in hold:
            metric_mean = (split_means.get("test") or {}).get(metric)
            if metric_mean is None:
                metric_mean = (split_means.get("train") or {}).get(metric)
            row.append(_fmt_score(metric_mean))
        perf = entry.get("perf") or {}
        for field in perf_fields:
            if field == "cost_usd":
                row.append(_fmt_score(perf.get("total_cost_usd")))
            elif field == "latency_s":
                row.append(_fmt_score(perf.get("avg_latency_s")))
            else:
                row.append("—")
        row.append(_fmt_score(entry.get("cumulative_spend_usd")))
        row.append(str(entry.get("decision") or ""))
        lines.append("| " + " | ".join(row) + " |")
    lines.append("")
    lines.append("## Decision meanings")
    lines.append("")
    lines.append("- `keep`: train and held-out test both improved beyond the noise floor; prior best kept otherwise.")
    lines.append("- `revert_overfit`: train improved but held-out test stayed flat — suspected overfitting.")
    lines.append("- `revert_regression`: train or test regressed beyond the noise floor.")
    lines.append("- `revert_guardrail`: a hold metric regressed beyond its noise floor.")
    lines.append("- `revert_noise`: change stayed inside the noise floor (or train fell while test rose).")
    lines.append("- `keep_directional`: whole-set improvement with no held-out split; repeat before trusting.")
    lines.append("")
    lines.append(
        "Only train-split transcripts/scores may be shown to the change proposer. "
        "The held-out test split is scored every round but never inspected to choose a change."
    )
    if rounds:
        reasons = [(entry.get("round"), entry.get("decision"), entry.get("reason")) for entry in rounds if entry.get("reason")]
        if reasons:
            lines.append("")
            lines.append("## Round reasons")
            lines.append("")
            for round_no, decision, reason in reasons:
                lines.append(f"- Round {round_no} (`{decision}`): {reason}")
    return "\n".join(lines) + "\n"


def _write_derived(flow: Path, state: dict[str, Any]) -> None:
    _atomic_write(flow / "trajectory" / "scores.tsv", _render_scores_tsv(flow, state))
    _atomic_write(flow / "report.md", _render_report_markdown(flow, state))


def _resolve_prices(state: dict[str, Any], prices_path: Path | None) -> dict[str, Any]:
    prices = state.get("prices") if isinstance(state.get("prices"), dict) else {}
    if prices_path is not None:
        loaded = read_json(prices_path)
        if not isinstance(loaded, dict):
            raise EvalError("--prices must be a JSON object mapping model -> {in, out}")
        prices = {**prices, **loaded}
    return prices


def cmd_split(args: argparse.Namespace) -> int:
    flow = Path(args.flow)
    if args.reps < 1:
        raise EvalError("--reps must be >= 1")
    if args.stall_rounds < 1:
        raise EvalError("--stall-rounds must be >= 1")
    if args.min_delta is not None and args.min_delta < 0:
        raise EvalError("--min-delta must be >= 0")
    if args.budget is not None and args.budget < 0:
        raise EvalError("--budget must be >= 0")
    existing: dict[str, Any] = {}
    if (flow / "_state.json").is_file():
        existing = load_state(flow)
    if existing.get("train_ids") and not args.force:
        raise EvalError(
            f"{flow} already has a fixed split; re-drawing after seeing scores invalidates comparisons "
            "(pass --force only before any non-baseline round)"
        )
    if args.force:
        later = sorted(
            path.name for path in flow.glob("v*") if (path / "results.jsonl").is_file()
        )
        if later:
            raise EvalError(f"cannot re-draw the split after hillclimb rounds exist: {later}")
    if args.cases:
        entries = load_case_entries_from_path(Path(args.cases))
    elif args.results:
        entries = load_case_entries_from_path(Path(args.results))
    elif (flow / "baseline" / "results.jsonl").is_file():
        entries = load_case_entries_from_path(flow / "baseline" / "results.jsonl")
    else:
        raise EvalError("pass --cases (a cases JSON file) or --results (canonical results.jsonl)")
    train_ids, test_ids, split_info = split_case_entries(
        entries, args.test_fraction, args.seed
    )
    state = dict(existing)
    if args.force:
        state["rounds"] = []
        state["best"] = None
        state["rounds_since_best"] = 0
        state["current_round"] = 0
    state.update(
        {
            "flow": state.get("flow") or flow.name,
            "current_round": int(state.get("current_round") or 0),
            "reps": int(args.reps),
            "goal": {
                "target": args.goal or (state.get("goal") or {}).get("target"),
                "direction": args.direction or (state.get("goal") or {}).get("direction"),
                "hold": [
                    item.strip()
                    for item in (args.hold or "").split(",")
                    if item.strip()
                ]
                or list((state.get("goal") or {}).get("hold") or []),
            },
            "min_delta": float(args.min_delta)
            if args.min_delta is not None
            else float(state.get("min_delta") or 0.0),
            "stall_rounds": int(args.stall_rounds),
            "budget_usd": float(args.budget)
            if args.budget is not None
            else state.get("budget_usd"),
            "train_ids": train_ids,
            "test_ids": test_ids,
            "split": {**split_info, "drawn_at": utc_now()},
            "prices": _resolve_prices(state, Path(args.prices) if args.prices else None),
            "rounds": state.get("rounds") or [],
            "best": state.get("best"),
            "rounds_since_best": int(state.get("rounds_since_best") or 0),
        }
    )
    if args.perf_fields:
        state["perf_fields"] = [
            {"id": item.strip()} for item in args.perf_fields.split(",") if item.strip()
        ]
    save_state(flow, state)
    print(
        json.dumps(
            {
                "flow": str(flow),
                "train_cases": len(train_ids),
                "test_cases": len(test_ids),
                "directional": split_info["directional"],
                "split": split_info,
                "train_ids": train_ids,
                "test_ids": test_ids,
            },
            indent=2,
        )
    )
    return 0


# ---------------------------------------------------------------------------
# Adapters from existing Anteroom eval runners to canonical result rows
# ---------------------------------------------------------------------------


def _tags_lookup(path: str | None) -> dict[str, list[str]]:
    if not path:
        return {}
    entries = load_case_entries_from_path(Path(path))
    return {entry["id"]: list(entry["tags"]) for entry in entries}


def _call_usage(call: dict[str, Any]) -> dict[str, int]:
    usage: dict[str, int] = {}
    input_tokens = _number(call.get("input_tokens"))
    if input_tokens is None:
        input_tokens = _number(call.get("prompt_tokens"))
    output_tokens = _number(call.get("output_tokens"))
    if output_tokens is None:
        output_tokens = _number(call.get("completion_tokens"))
    if input_tokens is not None:
        usage["input_tokens"] = int(input_tokens)
    if output_tokens is not None:
        usage["output_tokens"] = int(output_tokens)
    cached = _number(call.get("cached_input_tokens"))
    if cached is not None:
        usage["cached_input_tokens"] = int(cached)
    written = _number(call.get("cache_write_input_tokens"))
    if written is not None:
        usage["cache_write_input_tokens"] = int(written)
    return usage


def _aggregate_calls(
    calls: Any, prices: dict[str, Any]
) -> tuple[dict[str, int], float | None, list[str]]:
    usage: dict[str, int] = {}
    cost_total = 0.0
    cost_known = False
    models: list[str] = []
    if not isinstance(calls, list):
        return usage, None, models
    for call in calls:
        if not isinstance(call, dict):
            continue
        call_model = call.get("model") if isinstance(call.get("model"), str) else None
        if call_model and call_model not in models:
            models.append(call_model)
        call_usage = _call_usage(call)
        for key, value in call_usage.items():
            usage[key] = usage.get(key, 0) + value
        call_cost = _number(call.get("cost_usd"))
        if call_cost is None:
            call_cost = _usage_cost(call_model, call_usage, prices)
        if call_cost is not None:
            cost_total += call_cost
            cost_known = True
    return usage, (cost_total if cost_known else None), models


def adapt_generation_report(
    data: dict[str, Any],
    tags_by_id: dict[str, list[str]],
    prices: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    cases = data.get("cases")
    if not isinstance(cases, list):
        raise EvalError("generation-report input must contain a 'cases' list")
    runs_by_id = {
        run.get("id"): run
        for run in (data.get("runs") or [])
        if isinstance(run, dict) and isinstance(run.get("id"), str)
    }
    model = data.get("model") if isinstance(data.get("model"), str) else None
    price_table = prices or {}
    rows: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for case in cases:
        if not isinstance(case, dict) or not isinstance(case.get("id"), str):
            raise EvalError("generation-report cases must have an 'id'")
        cid = case["id"]
        grade: dict[str, Any] = {"pass": 1.0 if case.get("passed") else 0.0}
        if "complete" in case:
            grade["complete"] = 1.0 if case.get("complete") else 0.0
        checks = case.get("checks")
        if isinstance(checks, dict):
            for name, values in checks.items():
                if isinstance(values, list):
                    # Empty asserts mean the check does not apply to this case;
                    # emit an explicit mask so a goal/hold metric keeps coverage.
                    grade[str(name)] = (
                        (1.0 if all(bool(value) for value in values) else 0.0)
                        if values
                        else None
                    )
        run = runs_by_id.get(cid)
        usage, cost_usd, call_models = (
            _aggregate_calls(run.get("calls"), price_table) if run else ({}, None, [])
        )
        latency = None
        if run and isinstance(run.get("total_sec"), (int, float)):
            latency = float(run["total_sec"])
        elif run and isinstance(run.get("calls"), list):
            latencies = [
                _number(call.get("latency_ms")) or 0.0
                for call in run["calls"]
                if isinstance(call, dict)
            ]
            if latencies:
                latency = round(sum(latencies) / 1000.0, 3)
        effective_model = model or (call_models[0] if call_models else None)
        outcome = run.get("outcome") if run else None
        if isinstance(outcome, str) and outcome.startswith("failed:"):
            error: dict[str, Any] = {
                "prompt_id": cid,
                "rep": 0,
                "error_class": f"failed:{outcome.split(':', 1)[1]}",
            }
            if effective_model:
                error["model"] = effective_model
            if usage:
                error["usage"] = usage
            if cost_usd is not None:
                error["cost_usd"] = cost_usd
            if latency is not None:
                error["latency_s"] = latency
            errors.append(error)
            continue
        tags = list(tags_by_id.get(cid, []))
        if not tags and isinstance(case.get("category"), str) and case["category"]:
            tags = [case["category"]]
        raw: dict[str, Any] = {
            "prompt_id": cid,
            "rep": 0,
            "grade": grade,
            "tags": tags,
        }
        if effective_model:
            raw["model"] = effective_model
        if usage:
            raw["usage"] = usage
        if cost_usd is not None:
            raw["cost_usd"] = cost_usd
        if latency is not None:
            raw["latency_s"] = latency
        if len(call_models) > 1:
            raw["meta"] = {"call_models": call_models}
        rows.append(normalize_row(raw))
    return rows, errors


def adapt_agent_rules(
    data: dict[str, Any], tags_by_id: dict[str, list[str]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    cases = data.get("cases")
    if not isinstance(cases, list):
        raise EvalError("agent-rules input must contain a 'cases' list")
    rows: list[dict[str, Any]] = []
    for case in cases:
        if not isinstance(case, dict) or not isinstance(case.get("id"), str):
            raise EvalError("agent-rules cases must have an 'id'")
        cid = case["id"]
        grade = {
            "pass": 1.0 if case.get("passed") else 0.0,
            "invariant_violations": float(len(case.get("forbidden_hits") or [])),
        }
        tags = list(tags_by_id.get(cid, []))
        if not tags and isinstance(case.get("category"), str) and case["category"]:
            tags = [case["category"]]
        raw: dict[str, Any] = {"prompt_id": cid, "rep": 0, "grade": grade, "tags": tags}
        tokens = case.get("tokens")
        if isinstance(tokens, (int, float)) and not isinstance(tokens, bool):
            raw["usage"] = {"total_tokens": int(tokens)}
        rows.append(normalize_row(raw))
    return rows, []


def adapt_review_eval(
    data: dict[str, Any], tags_by_id: dict[str, list[str]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    cases = data.get("cases")
    if not isinstance(cases, list):
        raise EvalError("review-eval input must contain a 'cases' list")
    rows: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for case in cases:
        if not isinstance(case, dict):
            raise EvalError("review-eval cases must be objects")
        cid = case.get("case_id") or case.get("id")
        if not isinstance(cid, str) or not cid:
            raise EvalError("review-eval cases need a case_id")
        kind = str(case.get("kind") or "unknown")
        if case.get("grading_mode") == "missing":
            errors.append(
                {"prompt_id": cid, "rep": 0, "error_class": "missing_case"}
            )
            continue
        if kind == "bug":
            caught = bool(case.get("caught"))
            grade: dict[str, Any] = {
                "pass": 1.0 if caught else 0.0,
                "bug_recall": 1.0 if caught else 0.0,
                "noise_rate": None,
            }
        else:
            false_positive = bool(case.get("false_positive"))
            grade = {
                "pass": 0.0 if false_positive else 1.0,
                "bug_recall": None,
                "noise_rate": 1.0 if false_positive else 0.0,
            }
        tags = list(tags_by_id.get(cid, [])) or [kind]
        rows.append(
            normalize_row(
                {
                    "prompt_id": cid,
                    "rep": 0,
                    "grade": grade,
                    "tags": tags,
                }
            )
        )
    return rows, errors


def cmd_ingest(args: argparse.Namespace) -> int:
    flow = Path(args.flow)
    variant = _normalize_variant(args.variant)
    input_path = Path(args.input)
    if not input_path.is_file():
        raise EvalError(f"input not found: {input_path}")
    if args.rep is not None and args.rep < 0:
        raise EvalError("--rep must be >= 0")
    if args.format == "jsonl" and args.rep is not None:
        raise EvalError(
            "--rep applies to adapter formats; canonical JSONL rows carry their own rep"
        )
    tags_by_id = _tags_lookup(args.cases)
    errors: list[dict[str, Any]] = []
    prices: dict[str, Any] = {}
    if (flow / "_state.json").is_file():
        state_prices = load_state(flow).get("prices")
        if isinstance(state_prices, dict):
            prices = state_prices
    results_path = flow / variant / "results.jsonl"
    errors_path = flow / variant / "errors.jsonl"
    if args.format == "jsonl":
        rows = read_rows_file(input_path)
        merged_rows = rows
        merged_errors: list[dict[str, Any]] = []
    else:
        data = read_json(input_path)
        if not isinstance(data, dict):
            raise EvalError(f"{args.format} input must be a JSON object")
        if args.format == "generation-report":
            rows, errors = adapt_generation_report(data, tags_by_id, prices)
        elif args.format == "agent-rules":
            rows, errors = adapt_agent_rules(data, tags_by_id)
        else:
            rows, errors = adapt_review_eval(data, tags_by_id)
        if not rows and not errors:
            raise EvalError(f"no rows produced from {input_path}")
        rep = args.rep if args.rep is not None else 0
        for row in rows:
            row["rep"] = rep
        for error in errors:
            error["rep"] = rep
        existing_rows = read_rows_file(results_path) if results_path.is_file() else []
        existing_errors = read_errors_file(errors_path)
        merged_rows = [
            row for row in existing_rows if int(row.get("rep", 0)) != rep
        ] + rows
        merged_errors = [
            error
            for error in existing_errors
            if int(error.get("rep", 0)) != rep
        ] + errors
        seen: set[tuple[str, int]] = set()
        for row in merged_rows:
            key = (row["prompt_id"], int(row.get("rep", 0)))
            if key in seen:
                raise EvalError(f"duplicate (case, rep) after merge: {key}")
            seen.add(key)
    write_rows_file(results_path, merged_rows)
    if merged_errors:
        write_rows_file(errors_path, merged_errors)
    else:
        if errors_path.is_file():
            errors_path.unlink()
    print(
        json.dumps(
            {
                "flow": str(flow),
                "variant": variant,
                "rows": len(rows),
                "errors": len(errors),
                "results_path": str(flow / variant / "results.jsonl"),
            },
            indent=2,
        )
    )
    return 0


# ---------------------------------------------------------------------------
# Evaluate / gate a round
# ---------------------------------------------------------------------------


def _target_mean(splits: dict[str, Any], split_name: str, target: str) -> float | None:
    return (
        splits.get(split_name, {})
        .get("metrics", {})
        .get(target, {})
        .get("mean")
    )


def _paired_delta_for(
    base_rows: list[dict[str, Any]],
    cand_rows: list[dict[str, Any]],
    metric: str,
    ids: list[str],
    sign: float,
) -> dict[str, Any]:
    return paired_delta_ci(
        case_score_map(base_rows, metric, ids),
        case_score_map(cand_rows, metric, ids),
        sign,
    )


def _evaluate_round(
    flow: Path,
    state: dict[str, Any],
    variant: str,
    rows: list[dict[str, Any]],
    errors: list[dict[str, Any]],
    prices: dict[str, Any],
    metrics: list[dict[str, Any]],
    label: str | None,
    *,
    partial: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    train_ids = list(state["train_ids"])
    test_ids = list(state["test_ids"])
    directional = not test_ids
    active_splits = ["train"] if directional else ["train", "test"]
    reps = int(state.get("reps") or DEFAULT_REPS)
    target = state["goal"]["target"]
    direction = state["goal"]["direction"]
    hold = list(state["goal"].get("hold") or [])
    min_delta = float(state.get("min_delta") or 0.0)

    _fill_row_costs(rows, prices)
    splits = _splits_for(rows, train_ids, test_ids, metrics, reps)
    warnings: list[str] = []
    if _target_mean(splits, "train", target) is None:
        raise EvalError(
            f"no scored rows for target metric {target!r} in the train split; "
            "fix the harness errors before scoring"
        )
    if not directional and _target_mean(splits, "test", target) is None:
        raise EvalError(
            f"no scored rows for target metric {target!r} in the held-out test split; "
            "fix the harness errors before scoring"
        )
    ok_models = sorted(
        {
            str(row["model"])
            for row in rows
            if row.get("status", "ok") == "ok" and row.get("model")
        }
    )
    if len(ok_models) > 1:
        warnings.append(
            "multiple served models in one variant: " + ", ".join(ok_models)
        )
    perf = _perf_summary(rows, prices)
    variant_spend = _variant_spend(rows, errors, prices)
    summary: dict[str, Any] = {
        "variant": variant,
        "round": 0 if variant == "baseline" else int(variant[1:]),
        "label": label or _variant_label(flow, variant),
        "target": target,
        "direction": direction,
        "hold": hold,
        "min_delta": min_delta,
        "splits": splits,
        "errors": {
            "rows": len(errors),
            "by_class": error_classes(errors),
        },
        "perf": perf,
        "spend_usd": variant_spend,
        "warnings": warnings,
        "models": ok_models,
        "generated_at": utc_now(),
    }
    if partial:
        summary["decision"] = "partial"
        summary["reason"] = (
            "partial run; complete every case and repetition before gating a round"
        )
        summary["best"] = state.get("best")
        summary["stalled"] = False
        summary["rounds_since_best"] = int(state.get("rounds_since_best") or 0)
        summary["cumulative_spend_usd"] = None
        summary["warnings"].append(
            "partial run: expected rows are missing; this score was not gated and did not change best"
        )
        return summary, {}

    if variant == "baseline":
        for split_name in active_splits:
            ids = train_ids if split_name == "train" else test_ids
            _raise_coverage_problem(
                _metric_coverage(rows, ids, target), target, split_name, "baseline"
            )
            for hold_metric in hold:
                if hold_metric == target:
                    continue
                _raise_coverage_problem(
                    _metric_coverage(rows, ids, hold_metric),
                    hold_metric,
                    split_name,
                    "baseline hold",
                )
        test_score = _target_mean(splits, "test", target) if not directional else None
        train_score = _target_mean(splits, "train", target)
        summary["decision"] = "baseline"
        summary["reason"] = "baseline measurement"
        evaluation = {
            "round": 0,
            "variant": "baseline",
            "label": summary["label"],
            "decision": "baseline",
            "reason": summary["reason"],
            "test_score": test_score,
            "train_score": train_score,
            "target": target,
            "direction": direction,
            "split_means": _split_means(splits),
            "perf": perf,
            "spend_usd": variant_spend,
            "errors": summary["errors"],
            "stalled": False,
        }
        state["best"] = {
            "round": 0,
            "variant": "baseline",
            "test_score": test_score,
            "train_score": train_score,
            "score": test_score if test_score is not None else train_score,
        }
        state["rounds_since_best"] = 0
    else:
        round_no = int(variant[1:])
        best = state.get("best")
        if not isinstance(best, dict):
            raise EvalError("baseline has not been evaluated; run `evaluate --variant baseline` first")
        best_round = int(best.get("round", 0))
        recorded_rounds = state.get("rounds") or []
        re_evaluating = any(
            int(entry.get("round", -1)) == round_no for entry in recorded_rounds
        )
        restore_best: dict[str, Any] | None = None
        if re_evaluating and best_round == round_no:
            # Re-scoring a round that is currently the best must compare it
            # with the prior best, not with itself.
            prior = _best_before(state, round_no)
            if prior is not None:
                restore_best = prior
                best = prior
                best_round = int(best["round"])
        best_variant = str(best.get("variant") or ("baseline" if best_round == 0 else f"v{best_round}"))
        best_rows = (
            rows
            if best_variant == variant
            else read_rows_file(flow / best_variant / "results.jsonl")
        )
        baseline_rows = (
            rows
            if variant == "baseline"
            else read_rows_file(flow / "baseline" / "results.jsonl")
        )
        _fill_row_costs(best_rows, prices)
        _fill_row_costs(baseline_rows, prices)
        expected_id_set = set(train_ids) | set(test_ids)
        baseline_ok_keys = {
            (row["prompt_id"], int(row["rep"]))
            for row in baseline_rows
            if row.get("status", "ok") == "ok"
            and row["prompt_id"] in expected_id_set
            and 0 <= int(row["rep"]) < reps
        }
        candidate_ok_keys = {
            (row["prompt_id"], int(row["rep"]))
            for row in rows
            if row.get("status", "ok") == "ok"
            and row["prompt_id"] in expected_id_set
            and 0 <= int(row["rep"]) < reps
        }
        if candidate_ok_keys != baseline_ok_keys:
            missing_keys = sorted(baseline_ok_keys - candidate_ok_keys)
            extra_keys = sorted(candidate_ok_keys - baseline_ok_keys)
            raise EvalError(
                "candidate successful (case, rep) coverage differs from baseline "
                f"(missing {len(missing_keys)} e.g. {missing_keys[:3]}, "
                f"extra {len(extra_keys)} e.g. {extra_keys[:3]}); void and rerun the "
                "round with the same scored repetitions instead of comparing"
            )
        for split_name in active_splits:
            ids = train_ids if split_name == "train" else test_ids
            base_cov = _metric_coverage(baseline_rows, ids, target)
            _raise_coverage_problem(base_cov, target, split_name, "baseline")
            cand_cov = _metric_coverage(rows, ids, target)
            _raise_coverage_problem(cand_cov, target, split_name, "candidate")
            best_cov = _metric_coverage(best_rows, ids, target)
            _raise_coverage_problem(best_cov, target, split_name, "best kept round")
            if (
                cand_cov["value_cases"] != base_cov["value_cases"]
                or best_cov["value_cases"] != base_cov["value_cases"]
            ):
                raise EvalError(
                    f"target metric {target!r} applicability changed on {split_name} split "
                    "(dropping or masking cases changes the denominator; fix coverage first)"
                )
        baseline_splits = _splits_for(baseline_rows, train_ids, test_ids, metrics, reps)
        metrics_by_id = {metric["id"]: metric for metric in metrics}
        target_sign = 1.0 if direction == "higher" else -1.0
        target_deltas: dict[str, Any] = {}
        for split_name in active_splits:
            ids = train_ids if split_name == "train" else test_ids
            delta = _paired_delta_for(best_rows, rows, target, ids, target_sign)
            baseline_noise = (
                baseline_splits.get(split_name, {})
                .get("metrics", {})
                .get(target, {})
                .get("noise_floor")
            )
            noise_floor = float(baseline_noise) if isinstance(baseline_noise, (int, float)) else 0.0
            threshold = max(noise_floor, min_delta)
            delta["noise_floor"] = noise_floor
            delta["threshold"] = threshold
            delta["significant"] = bool(
                delta["delta"] is not None
                and delta["delta"] >= threshold
                and delta["ci_low"] is not None
                and delta["ci_low"] > 0
            )
            target_deltas[split_name] = delta

        guardrails: dict[str, Any] = {}
        violations: list[str] = []
        for hold_metric in hold:
            if hold_metric == target:
                continue
            if hold_metric not in metrics_by_id:
                guardrails[hold_metric] = {
                    "missing": True,
                    "violated": True,
                    "reason": "hold metric not present in results",
                }
                violations.append(f"{hold_metric} (missing)")
                continue
            hold_sign = _direction_sign(metrics, hold_metric)
            hold_detail: dict[str, Any] = {}
            violated_any = False
            coverage_missing_reason: str | None = None
            for split_name in active_splits:
                ids = train_ids if split_name == "train" else test_ids
                base_cov = _metric_coverage(baseline_rows, ids, hold_metric)
                cand_cov = _metric_coverage(rows, ids, hold_metric)
                best_cov = _metric_coverage(best_rows, ids, hold_metric)
                problems: list[str] = []
                for label, coverage in (
                    ("baseline", base_cov),
                    ("candidate", cand_cov),
                    ("best kept round", best_cov),
                ):
                    problem = _coverage_problem(coverage)
                    if problem:
                        problems.append(f"{label}: {problem}")
                    elif not coverage["value_cases"]:
                        problems.append(f"{label}: no scored cases")
                if not problems and (
                    cand_cov["value_cases"] != base_cov["value_cases"]
                    or best_cov["value_cases"] != base_cov["value_cases"]
                ):
                    problems.append("applicability differs from baseline")
                if problems:
                    coverage_missing_reason = "; ".join(problems)
                    hold_detail[split_name] = {
                        "delta": None,
                        "ci_low": None,
                        "ci_high": None,
                        "violated": True,
                        "coverage_missing": True,
                        "reason": coverage_missing_reason,
                    }
                    violated_any = True
                    violations.append(
                        f"{hold_metric} on {split_name} (coverage incomplete)"
                    )
                    continue
                delta = _paired_delta_for(best_rows, rows, hold_metric, ids, hold_sign)
                baseline_noise = (
                    baseline_splits.get(split_name, {})
                    .get("metrics", {})
                    .get(hold_metric, {})
                    .get("noise_floor")
                )
                noise_floor = (
                    float(baseline_noise)
                    if isinstance(baseline_noise, (int, float))
                    else 0.0
                )
                violated = delta["delta"] is None or delta["delta"] < -noise_floor
                delta["noise_floor"] = noise_floor
                delta["violated"] = violated
                hold_detail[split_name] = delta
                if violated:
                    violated_any = True
                    violations.append(f"{hold_metric} on {split_name}")
            guardrails[hold_metric] = {
                "missing": coverage_missing_reason is not None,
                "violated": violated_any,
                "reason": coverage_missing_reason,
                "splits": hold_detail,
            }

        if violations:
            decision = "revert_guardrail"
            reason = "guardrail regression beyond the noise floor: " + ", ".join(violations)
        elif directional:
            delta = target_deltas["train"]
            if delta["significant"]:
                decision = "keep_directional"
                reason = (
                    "whole-set score improved beyond the noise floor "
                    "(directional: no held-out split, repeat before trusting)"
                )
            elif delta["delta"] is not None and delta["delta"] < -delta["threshold"]:
                decision = "revert_regression"
                reason = "whole-set score regressed beyond the noise floor"
            else:
                decision = "revert_noise"
                reason = "change is within the noise floor"
        else:
            train_delta = target_deltas["train"]
            test_delta = target_deltas["test"]
            if test_delta["significant"] and train_delta["delta"] is not None and train_delta["delta"] > 0:
                decision = "keep"
                reason = (
                    "train and held-out test improved beyond the noise floor "
                    "without guardrail regression"
                )
            elif test_delta["significant"]:
                decision = "revert_noise"
                reason = (
                    "held-out test improved but train did not; treat as noise and repeat before keeping"
                )
            elif train_delta["significant"] and not test_delta["significant"]:
                decision = "revert_overfit"
                reason = (
                    "train improved but held-out test did not clear the noise floor "
                    "(overfitting risk)"
                )
            elif (
                test_delta["delta"] is not None
                and test_delta["delta"] < -test_delta["threshold"]
            ) or (
                train_delta["delta"] is not None
                and train_delta["delta"] < -train_delta["threshold"]
            ):
                decision = "revert_regression"
                reason = "score regressed beyond the noise floor"
            else:
                decision = "revert_noise"
                reason = "change is within the noise floor or did not improve both splits"

        if decision in ("keep", "keep_directional"):
            test_score = _target_mean(splits, "test", target) if not directional else None
            train_score = _target_mean(splits, "train", target)
            state["best"] = {
                "round": round_no,
                "variant": variant,
                "test_score": test_score,
                "train_score": train_score,
                "score": test_score if test_score is not None else train_score,
            }
        elif restore_best is not None:
            state["best"] = restore_best
        summary["decision"] = decision
        summary["reason"] = reason
        summary["deltas"] = target_deltas
        summary["guardrails"] = guardrails
        if best_variant != variant:
            best_models = sorted(
                {
                    str(row["model"])
                    for row in best_rows
                    if row.get("status", "ok") == "ok" and row.get("model")
                }
            )
            if best_models and ok_models and set(best_models) != set(ok_models):
                warnings.append(
                    f"model changed from {best_models} to {ok_models}; compare only intentional model swaps"
                )
        evaluation = {
            "round": round_no,
            "variant": variant,
            "label": summary["label"],
            "decision": decision,
            "reason": reason,
            "test_score": _target_mean(splits, "test", target) if not directional else None,
            "train_score": _target_mean(splits, "train", target),
            "target": target,
            "direction": direction,
            "deltas": target_deltas,
            "guardrails": guardrails,
            "split_means": _split_means(splits),
            "perf": perf,
            "spend_usd": variant_spend,
            "errors": summary["errors"],
            "stalled": False,
        }

    _upsert_round(state, evaluation)
    best_entry = state.get("best")
    best_round_now = (
        int(best_entry.get("round", 0)) if isinstance(best_entry, dict) else 0
    )
    rounds_since_best = sum(
        1
        for entry in state.get("rounds") or []
        if int(entry.get("round", 0)) > best_round_now
    )
    stalled = rounds_since_best >= int(
        state.get("stall_rounds") or DEFAULT_STALL_ROUNDS
    )
    state["rounds_since_best"] = rounds_since_best
    evaluation["stalled"] = stalled
    summary["stalled"] = stalled
    summary["rounds_since_best"] = rounds_since_best
    if stalled:
        recommendation = (
            "stalled: bucket the remaining train failures by root cause "
            "(artifact gap, grader disagreement, harness/infra, structural, variance) "
            "before another content round"
        )
        summary["recommendation"] = recommendation
        evaluation["reason"] = str(evaluation.get("reason") or "") + " | " + recommendation
    cumulative: list[float] = []
    spend_known = False
    for entry in state.get("rounds") or []:
        spend = entry.get("spend_usd")
        if isinstance(spend, (int, float)) and not isinstance(spend, bool):
            cumulative.append(float(spend))
            spend_known = True
    cumulative_spend = sum(cumulative) if spend_known else None
    for entry in state.get("rounds") or []:
        if int(entry.get("round", -1)) == int(evaluation["round"]):
            entry["cumulative_spend_usd"] = cumulative_spend
    summary["best"] = state.get("best")
    summary["rounds_since_best"] = int(state.get("rounds_since_best") or 0)
    summary["stalled"] = bool(evaluation.get("stalled"))
    summary["cumulative_spend_usd"] = cumulative_spend
    if isinstance(state.get("budget_usd"), (int, float)) and cumulative_spend is not None:
        if cumulative_spend > float(state["budget_usd"]):
            message = (
                f"cumulative spend ${cumulative_spend:.4f} exceeds budget "
                f"${float(state['budget_usd']):.4f}"
            )
            warnings.append(message)
            summary["budget_exceeded"] = True
    state["current_round"] = max(
        int(state.get("current_round") or 0), int(evaluation["round"])
    )
    return summary, evaluation


def cmd_evaluate(args: argparse.Namespace) -> int:
    flow = Path(args.flow)
    state = load_state(flow)
    if not state.get("train_ids") and not state.get("test_ids"):
        raise EvalError("flow has no split; run `split` first")
    variant = _normalize_variant(args.variant)
    repo = Path(args.repo)
    assert_harness_current(flow, state, repo)
    train_ids = list(state["train_ids"])
    test_ids = list(state["test_ids"])
    expected_ids = train_ids + test_ids
    if len(set(expected_ids)) != len(expected_ids):
        raise EvalError("split has overlapping or duplicate case ids; re-draw it with `split --force`")
    reps = int(state.get("reps") or DEFAULT_REPS)
    if reps < 1:
        raise EvalError("state reps must be >= 1")
    if variant == "baseline":
        if any(int(entry.get("round", 0)) > 0 for entry in state.get("rounds") or []):
            raise EvalError(
                "cannot re-evaluate baseline after hillclimb rounds exist; start a new flow"
            )
    else:
        round_no = int(variant[1:])
        if round_no < 1:
            raise EvalError("round variants start at v1")
        recorded = sorted(int(entry.get("round", 0)) for entry in state.get("rounds") or [])
        max_recorded = max(recorded) if recorded else 0
        if round_no not in (max_recorded, max_recorded + 1):
            raise EvalError(
                f"{variant} is out of order; next round is v{max_recorded + 1} "
                f"(or re-evaluate v{max_recorded})"
            )
        if any(int(entry.get("round", 0)) == round_no for entry in state.get("rounds") or []):
            if max_recorded != round_no:
                raise EvalError(f"{variant} already exists and later rounds exist")
    results_path = flow / variant / "results.jsonl"
    if not results_path.is_file():
        raise EvalError(f"missing {results_path}; run the variant and ingest/write its results first")
    rows = read_rows_file(results_path)
    errors = read_errors_file(flow / variant / "errors.jsonl")
    if not rows and not errors:
        raise EvalError(f"{results_path} is empty")
    observed = {(row["prompt_id"], row["rep"]) for row in rows}
    if any(rep >= reps for _, rep in observed):
        raise EvalError(
            f"results contain a rep >= state reps ({reps}); re-run `split --reps` before evaluating"
        )
    unknown_ids = {row["prompt_id"] for row in rows} - set(expected_ids)
    if unknown_ids:
        raise EvalError(
            "results contain cases not in the split: " + ", ".join(sorted(unknown_ids)[:5])
        )
    error_keys = {
        (str(err.get("prompt_id")), int(err.get("rep", 0)))
        for err in errors
        if err.get("prompt_id") is not None
    }
    missing = [
        (cid, rep)
        for cid in expected_ids
        for rep in range(reps)
        if (cid, rep) not in observed and (cid, rep) not in error_keys
    ]
    if missing and not args.allow_partial:
        raise EvalError(
            f"{len(missing)} expected (case, rep) rows are missing (e.g. {missing[:3]}); "
            "run the remaining cases/reps or pass --allow-partial"
        )
    partial = bool(missing)
    prices = _resolve_prices(state, None)
    _fill_row_costs(rows, prices)
    metrics = prepare_metrics(state, rows)
    target = state["goal"]["target"]
    if not _metric_values(rows, target):
        raise EvalError(f"target metric {target!r} is missing from {results_path}")
    if variant != "baseline":
        baseline_rows = read_rows_file(flow / "baseline" / "results.jsonl")
        _fill_row_costs(baseline_rows, prices)
        if not _metric_values(baseline_rows, target):
            raise EvalError(f"target metric {target!r} is missing from baseline results")
    summary, evaluation = _evaluate_round(
        flow,
        state,
        variant,
        rows,
        errors,
        prices,
        metrics,
        args.label,
        partial=partial,
    )
    summary["partial"] = partial
    summary["missing_rows"] = len(missing)
    if not partial:
        save_state(flow, state)
    write_json(flow / variant / "summary.json", summary)
    _write_derived(flow, state)
    print(json.dumps(summary, indent=2))
    return 0


# ---------------------------------------------------------------------------
# Audit: prove the eval can be trusted before climbing
# ---------------------------------------------------------------------------


def _sanitize_metric_rows(path: Path) -> list[dict[str, Any]]:
    return read_rows_file(path)


def _mean_for_rows(rows: list[dict[str, Any]], metric: str) -> float | None:
    values = _metric_values(rows, metric)
    if not values:
        return None
    return sum(values) / len(values)


def _binary_difference_noise(
    train_values: list[float], test_values: list[float]
) -> float:
    n_train, n_test = len(train_values), len(test_values)
    if not n_train or not n_test:
        return 0.0
    combined = train_values + test_values
    p = sum(combined) / len(combined)
    if p <= 0.0 or p >= 1.0:
        p = 0.5
    return 1.96 * math.sqrt(p * (1.0 - p) * (1.0 / n_train + 1.0 / n_test))


def _float_difference_noise(train_values: list[float], test_values: list[float]) -> float:
    n_train, n_test = len(train_values), len(test_values)
    if n_train < 2 or n_test < 2:
        return 0.0
    var_train = statistics.variance(train_values)
    var_test = statistics.variance(test_values)
    return 1.96 * math.sqrt(var_train / n_train + var_test / n_test)


def run_audit(
    flow: Path,
    repo: Path,
    *,
    oracle_path: Path | None = None,
    null_path: Path | None = None,
    repeat_path: Path | None = None,
    approve_harness: bool = False,
    harness_paths: str | None = None,
) -> dict[str, Any]:
    failures: list[str] = []
    warnings: list[str] = []
    checks: dict[str, Any] = {}
    state = load_state(flow)
    harness_list = [item.strip() for item in (harness_paths or "").split(",") if item.strip()]
    if harness_list:
        state["harness_paths"] = harness_list
    paths = [p for p in (state.get("harness_paths") or []) if isinstance(p, str) and p]
    missing_harness = missing_harness_paths(repo, paths) if paths else []
    if missing_harness:
        failures.append(
            "harness paths do not exist as files: " + ", ".join(missing_harness)
        )
        checks["harness_paths_missing"] = missing_harness
    if approve_harness:
        if not paths:
            failures.append(
                "--approve-harness needs harness_paths (pass --harness-paths a.py,b.py or set them in _state.json)"
            )
        elif missing_harness:
            # Already recorded as a failure; never approve a missing path.
            pass
        else:
            digest = compute_harness_sha(repo, paths)
            state["harness_sha"] = digest
            checks["harness_sha"] = digest
            write_json(flow / "_state.json", state)
    else:
        if paths:
            if not missing_harness:
                current = compute_harness_sha(repo, paths)
                approved = state.get("harness_sha")
                checks["harness_sha"] = current
                checks["harness_approved"] = bool(approved)
                if not approved:
                    failures.append(
                        "harness paths are configured but not approved; review them and run "
                        "`audit --approve-harness`"
                    )
                elif approved != current:
                    failures.append(
                        "harness files changed since last approval; review the diff and run "
                        "`audit --approve-harness`"
                    )
        else:
            warnings.append(
                "no harness_paths configured; runner/grader edits are not fingerprinted "
                "(pass --harness-paths and --approve-harness)"
            )
    if harness_list and not approve_harness:
        # Persist newly supplied paths even before approval so evaluate sees them.
        write_json(flow / "_state.json", state)

    train_ids = list(state.get("train_ids") or [])
    test_ids = list(state.get("test_ids") or [])
    checks["split"] = {
        "train": len(train_ids),
        "test": len(test_ids),
        "directional": not test_ids,
        "seed": (state.get("split") or {}).get("seed"),
    }
    if not train_ids:
        failures.append("flow has no train split; run `split` first")
    if test_ids and set(train_ids) & set(test_ids):
        failures.append("train and test splits overlap")
    if not (state.get("split") or {}).get("seed") and test_ids:
        warnings.append("split does not record a random seed; it may have been chosen by score")
    baseline_path = flow / "baseline" / "results.jsonl"
    if not baseline_path.is_file():
        failures.append("missing baseline/results.jsonl; run the baseline and ingest/record it")
        return {
            "passed": not failures,
            "flow": str(flow),
            "failures": failures,
            "warnings": warnings,
            "checks": checks,
        }
    try:
        rows = _sanitize_metric_rows(baseline_path)
        errors = read_errors_file(flow / "baseline" / "errors.jsonl")
    except EvalError as exc:
        failures.append(str(exc))
        return {
            "passed": False,
            "flow": str(flow),
            "failures": failures,
            "warnings": warnings,
            "checks": checks,
        }
    _fill_row_costs(rows, _resolve_prices(state, None))
    metrics = prepare_metrics(state, rows)
    target = state["goal"]["target"]
    direction = state["goal"]["direction"]
    if not rows:
        failures.append("baseline/results.jsonl has no rows")
        return {
            "passed": False,
            "flow": str(flow),
            "failures": failures,
            "warnings": warnings,
            "checks": checks,
        }
    row_ids = {row["prompt_id"] for row in rows}
    split_ids = set(train_ids) | set(test_ids)
    missing_from_split = sorted(row_ids - split_ids)
    missing_from_rows = sorted(split_ids - row_ids)
    error_ids = {str(err.get("prompt_id")) for err in errors if err.get("prompt_id") is not None}
    missing_from_rows = [cid for cid in missing_from_rows if cid not in error_ids]
    if missing_from_split:
        failures.append(
            "baseline results contain cases not in the split: " + ", ".join(missing_from_split[:5])
        )
    if missing_from_rows:
        failures.append(
            "split cases missing from baseline results/errors: " + ", ".join(missing_from_rows[:5])
        )
    checks["errors"] = {"rows": len(errors), "by_class": error_classes(errors)}
    if errors:
        warnings.append(
            f"{len(errors)} baseline failure rows are excluded from means "
            f"({', '.join(f'{k}={v}' for k, v in error_classes(errors).items())})"
        )
    reps = int(state.get("reps") or DEFAULT_REPS)
    row_keys = {(row["prompt_id"], row["rep"]) for row in rows}
    error_keys = {
        (str(err.get("prompt_id")), int(err.get("rep", 0)))
        for err in errors
        if err.get("prompt_id") is not None
    }
    missing_rows = [
        (cid, rep)
        for cid in train_ids + test_ids
        for rep in range(reps)
        if (cid, rep) not in row_keys and (cid, rep) not in error_keys
    ]
    if missing_rows:
        failures.append(
            f"baseline is missing {len(missing_rows)} expected (case, rep) rows "
            f"(e.g. {missing_rows[:3]}); run the remaining cases/reps"
        )
    if any(rep >= reps for _, rep in row_keys):
        failures.append(
            f"baseline results contain rep >= state reps ({reps}); re-run `split --reps`"
        )
    splits = _splits_for(rows, train_ids, test_ids, metrics, reps)
    checks["splits"] = {
        split_name: {
            "n_cases": split_data.get("n_cases"),
            "metrics": {
                mid: {
                    "mean": stat.get("mean"),
                    "ci": [stat.get("ci_low"), stat.get("ci_high")],
                    "noise_floor": stat.get("noise_floor"),
                }
                for mid, stat in split_data.get("metrics", {}).items()
            },
        }
        for split_name, split_data in splits.items()
    }

    summary = _safe_read_summary(flow / "baseline" / "summary.json")
    if summary is None:
        warnings.append(
            "baseline/summary.json missing; run `evaluate --variant baseline` before climbing"
        )
    else:
        if summary.get("decision") != "baseline":
            failures.append(
                "baseline summary is partial or not a baseline evaluation; "
                "re-run `evaluate --variant baseline` on complete results"
            )
        mismatch = False
        recorded_splits = summary.get("splits") if isinstance(summary, dict) else None
        if not isinstance(recorded_splits, dict):
            mismatch = True
        else:
            for split_name, split_data in splits.items():
                for metric in metrics:
                    mid = metric["id"]
                    recomputed = split_data["metrics"].get(mid, {}).get("mean")
                    recorded = (
                        recorded_splits.get(split_name, {})
                        .get("metrics", {})
                        .get(mid, {})
                        .get("mean")
                    )
                    if (recomputed is None) != (recorded is None):
                        mismatch = True
                    elif recomputed is not None and abs(float(recomputed) - float(recorded)) > 1e-6:
                        mismatch = True
        if mismatch:
            failures.append(
                "baseline summary.json disagrees with raw results.jsonl; recompute the headline from raw rows"
            )
        checks["summary_recomputed"] = not mismatch

    primary_split = "test" if test_ids else "train"
    primary_stats = splits[primary_split]["metrics"].get(target, {})
    baseline_mean = primary_stats.get("mean")
    noise_floor = primary_stats.get("noise_floor")
    headroom = primary_stats.get("headroom")
    min_delta = float(state.get("min_delta") or 0.0)
    checks["resolution"] = {
        "split": primary_split,
        "baseline_mean": baseline_mean,
        "noise_floor": noise_floor,
        "headroom": headroom,
        "min_delta": min_delta,
        "threshold": max(float(noise_floor or 0.0), min_delta),
    }
    target_metric = next((metric for metric in metrics if metric["id"] == target), None)
    audit_splits = [("train", train_ids)]
    if test_ids:
        audit_splits.append(("test", test_ids))
    for split_name, ids in audit_splits:
        target_cov = _metric_coverage(rows, ids, target)
        target_problem = _coverage_problem(target_cov)
        if target_problem:
            failures.append(
                f"baseline target metric {target!r} coverage incomplete on {split_name}: "
                f"{target_problem}"
            )
        elif not target_cov["value_cases"]:
            failures.append(
                f"baseline target metric {target!r} has no scored values on {split_name}"
            )
        for hold_metric in (state.get("goal") or {}).get("hold") or []:
            if hold_metric == target:
                continue
            hold_cov = _metric_coverage(rows, ids, hold_metric)
            hold_problem = _coverage_problem(hold_cov)
            if hold_problem:
                failures.append(
                    f"baseline hold metric {hold_metric!r} coverage incomplete on {split_name}: "
                    f"{hold_problem}"
                )
            elif not hold_cov["value_cases"]:
                failures.append(
                    f"hold metric {hold_metric!r} has no baseline values on {split_name}; "
                    "record it before climbing"
                )
    if baseline_mean is None:
        failures.append(f"target metric {target!r} has no scored baseline values")
    else:
        if target_metric and target_metric["kind"] == "binary":
            if baseline_mean >= 0.95:
                warnings.append(
                    "baseline is at or above 95%: quality headroom is nearly saturated; "
                    "climb cost/latency or add harder held-out cases"
                )
            elif baseline_mean <= 0.05:
                warnings.append(
                    "baseline is at or below 5%: check for a broken case or grader before climbing"
                )
        if isinstance(noise_floor, (int, float)):
            if isinstance(headroom, (int, float)):
                if headroom <= 0.0:
                    warnings.append(
                        "no headroom above baseline on the primary metric; consider a cost/latency goal"
                    )
                elif noise_floor >= headroom:
                    failures.append(
                        f"noise floor {noise_floor:.3f} exceeds headroom {headroom:.3f}; "
                        "add reps/cases or use a finer metric before climbing"
                    )
            if min_delta > 0 and noise_floor > min_delta:
                failures.append(
                    f"noise floor {noise_floor:.3f} exceeds the smallest actionable improvement "
                    f"{min_delta:.3f}; increase reps/cases or lower min_delta"
                )

    if test_ids and train_ids:
        train_map = case_score_map(rows, target, train_ids)
        test_map = case_score_map(rows, target, test_ids)
        train_values = [train_map[cid] for cid in sorted(train_map)]
        test_values = [test_map[cid] for cid in sorted(test_map)]
        train_mean = (
            sum(train_map.values()) / len(train_map) if train_map else None
        )
        test_mean = sum(test_map.values()) / len(test_map) if test_map else None
        difference = None
        difference_noise = None
        if train_mean is not None and test_mean is not None:
            difference = abs(train_mean - test_mean)
            if target_metric and target_metric["kind"] == "binary":
                difference_noise = _binary_difference_noise(train_values, test_values)
            else:
                difference_noise = _float_difference_noise(train_values, test_values)
            checks["train_test_equivalence"] = {
                "train_mean": train_mean,
                "test_mean": test_mean,
                "difference": difference,
                "noise": difference_noise,
            }
            if difference_noise is not None and difference > max(difference_noise, 0.01):
                failures.append(
                    f"baseline train mean {train_mean:.3f} and test mean {test_mean:.3f} differ "
                    f"beyond noise ({difference_noise:.3f}); re-draw the split before round 1"
                )

    audit_target = None
    if target_metric and direction == "higher":
        audit_target = target
    else:
        higher_binaries = [
            metric["id"]
            for metric in metrics
            if metric["kind"] == "binary" and metric.get("better", "higher") == "higher"
        ]
        audit_target = higher_binaries[0] if higher_binaries else None
    if oracle_path is not None or null_path is not None:
        if audit_target is None:
            warnings.append(
                "oracle/null checks skipped: no higher-is-better quality metric to sanity-check"
            )
        else:
            if oracle_path is not None:
                try:
                    oracle_rows = read_rows_file(oracle_path)
                    oracle_mean = _mean_for_rows(oracle_rows, audit_target)
                    checks["oracle"] = {"path": str(oracle_path), "mean": oracle_mean}
                    if oracle_mean is None or oracle_mean < 0.95:
                        failures.append(
                            f"oracle scored {oracle_mean!r} on {audit_target} (expected >= 0.95): "
                            "the harness or grader is broken"
                        )
                except EvalError as exc:
                    failures.append(f"oracle results invalid: {exc}")
            else:
                warnings.append(
                    "oracle results not provided; pass --oracle to prove the harness can pass"
                )
            if null_path is not None:
                try:
                    null_rows = read_rows_file(null_path)
                    null_mean = _mean_for_rows(null_rows, audit_target)
                    checks["null"] = {"path": str(null_path), "mean": null_mean}
                    if null_mean is None or null_mean > 0.05:
                        failures.append(
                            f"null baseline scored {null_mean!r} on {audit_target} (expected <= 0.05): "
                            "the grader is too lenient"
                        )
                except EvalError as exc:
                    failures.append(f"null results invalid: {exc}")
            else:
                warnings.append(
                    "null baseline results not provided; pass --null to prove the grader rejects bad output"
                )
    else:
        warnings.append(
            "oracle/null sanity runs not provided; pass --oracle and --null before the first paid pass"
        )

    if repeat_path is not None:
        try:
            repeat_rows = read_rows_file(repeat_path, allow_duplicates=True)
            groups: dict[tuple[str, int], list[dict[str, Any]]] = {}
            for row in repeat_rows:
                groups.setdefault((row["prompt_id"], row["rep"]), []).append(row)
            repeated = [group for group in groups.values() if len(group) >= 2]
            if not repeated:
                warnings.append("--grader-repeat file has no repeated (case, rep) grades to compare")
            else:
                disagreements = 0
                for group in repeated:
                    first = group[0]["grade"]
                    if any(item["grade"] != first for item in group[1:]):
                        disagreements += 1
                agreement = 1.0 - disagreements / len(repeated)
                checks["grader_repeat"] = {
                    "repeated_cases": len(repeated),
                    "disagreements": disagreements,
                    "agreement": agreement,
                }
                if agreement < 0.9:
                    failures.append(
                        f"grader disagreed on {disagreements} of {len(repeated)} repeated grades "
                        f"(agreement {agreement:.1%}); measure grader variance before climbing"
                    )
                elif disagreements:
                    warnings.append(
                        f"grader disagreed on {disagreements} of {len(repeated)} repeated grades; "
                        "report grader variance alongside model variance"
                    )
        except EvalError as exc:
            failures.append(f"grader repeat results invalid: {exc}")

    if isinstance(state.get("budget_usd"), (int, float)):
        checks["budget_usd"] = state["budget_usd"]
    checks["goal"] = state.get("goal")
    checks["harness_paths"] = state.get("harness_paths") or []
    return {
        "passed": not failures,
        "flow": str(flow),
        "failures": failures,
        "warnings": warnings,
        "checks": checks,
    }


def cmd_audit(args: argparse.Namespace) -> int:
    result = run_audit(
        Path(args.flow),
        Path(args.repo),
        oracle_path=Path(args.oracle) if args.oracle else None,
        null_path=Path(args.null) if args.null else None,
        repeat_path=Path(args.grader_repeat) if args.grader_repeat else None,
        approve_harness=bool(args.approve_harness),
        harness_paths=args.harness_paths,
    )
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


def cmd_report(args: argparse.Namespace) -> int:
    flow = Path(args.flow)
    state = load_state(flow)
    _write_derived(flow, state)
    print(_render_report_markdown(flow, state))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_split = sub.add_parser("split", help="Fix a random, tag-stratified train/test split and goal.")
    p_split.add_argument("--flow", required=True, help="Flow directory, e.g. .hillclimb/listing")
    p_split.add_argument("--cases", help="Cases JSON file (ids + optional tags/category)")
    p_split.add_argument("--results", help="Canonical results.jsonl to take case ids/tags from")
    p_split.add_argument("--test-fraction", type=float, default=DEFAULT_TEST_FRACTION)
    p_split.add_argument("--seed", type=int, default=DEFAULT_SEED)
    p_split.add_argument("--reps", type=int, default=DEFAULT_REPS)
    p_split.add_argument("--goal", help="Target metric id (default: first binary metric)")
    p_split.add_argument("--direction", choices=("higher", "lower"))
    p_split.add_argument("--hold", help="Comma-separated guardrail metric ids")
    p_split.add_argument("--min-delta", type=float, default=0.0)
    p_split.add_argument("--stall-rounds", type=int, default=DEFAULT_STALL_ROUNDS)
    p_split.add_argument("--budget", type=float)
    p_split.add_argument("--prices", help="JSON file of model -> {in, out} USD/MTok")
    p_split.add_argument("--perf-fields", help="Comma-separated perf field ids for reports")
    p_split.add_argument("--force", action="store_true")
    p_split.set_defaults(func=cmd_split)

    p_ingest = sub.add_parser("ingest", help="Convert runner output into canonical results.jsonl.")
    p_ingest.add_argument("--flow", required=True)
    p_ingest.add_argument("--variant", required=True, help="baseline or vN")
    p_ingest.add_argument("--input", required=True)
    p_ingest.add_argument(
        "--format",
        choices=("jsonl", "generation-report", "agent-rules", "review-eval"),
        default="jsonl",
    )
    p_ingest.add_argument("--cases", help="Optional cases file for tags/categories")
    p_ingest.add_argument(
        "--rep",
        type=int,
        help="Rep index for adapter outputs (default 0); repeat ingest with "
        "--rep 0, --rep 1, ... to build the reps required by split --reps",
    )
    p_ingest.set_defaults(func=cmd_ingest)

    p_eval = sub.add_parser("evaluate", help="Score a variant, gate keep/revert, update state/report.")
    p_eval.add_argument("--flow", required=True)
    p_eval.add_argument("--variant", required=True, help="baseline or vN")
    p_eval.add_argument("--label", help="One-line change description (default: vN/change.md)")
    p_eval.add_argument("--repo", default=".", help="Repository root for harness fingerprints")
    p_eval.add_argument("--allow-partial", action="store_true")
    p_eval.set_defaults(func=cmd_evaluate)

    p_audit = sub.add_parser("audit", help="Check eval trustworthiness before spending rounds.")
    p_audit.add_argument("--flow", required=True)
    p_audit.add_argument("--repo", default=".")
    p_audit.add_argument("--oracle", help="Canonical JSONL of oracle (should-pass) results")
    p_audit.add_argument("--null", help="Canonical JSONL of null (should-fail) results")
    p_audit.add_argument("--grader-repeat", help="Canonical JSONL with repeated grades per (case, rep)")
    p_audit.add_argument("--approve-harness", action="store_true")
    p_audit.add_argument("--harness-paths", help="Comma-separated repo-relative runner/grader paths")
    p_audit.set_defaults(func=cmd_audit)

    p_report = sub.add_parser("report", help="Rewrite report.md and trajectory/scores.tsv.")
    p_report.add_argument("--flow", required=True)
    p_report.set_defaults(func=cmd_report)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except EvalError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
