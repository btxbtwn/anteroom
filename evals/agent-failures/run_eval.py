"""Parallel local harness eval runner for real-world Anteroom agent failure cases.

Recreates each recurring failure point in a clean, isolated disposable workspace
containing Anteroom's real instruction surface (`AGENTS.md`, `CLAUDE.md`,
`CONTRIBUTING.md`, `DESIGN.md`, `docs/`, `scripts/agent-skills/`, `skills/`),
optionally patched with an `--overlay-dir` or `--append-system-prompt-file` so
you can iterate on prompts, skills, and docs rapidly and measure improvements.

Ground-truth isolation: `cases.json` and expected patterns are NEVER placed in
the disposable workspace that the agent sees.

Outputs canonical JSONL rows compatible with `scripts/eval_hillclimb.py`:
  .hillclimb/agent-failures/<harness>/<variant>/results.jsonl
  .hillclimb/agent-failures/<harness>/<variant>/errors.jsonl
  .hillclimb/agent-failures/<harness>/<variant>/traces/<case_id>.rep<r>.json
  .hillclimb/agent-failures/<harness>/<variant>/summary.json
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CASES = Path(__file__).resolve().parent / "cases.json"
BIN = {"codex": "codex", "deepseek": "dsh", "antigravity": "agy"}
DEFAULT_OUT_ROOT = REPO_ROOT / ".hillclimb" / "agent-failures"

# Exact instruction/skill/doc files mirrored into the disposable test workspace.
# Keep this list easy to edit when adding new instruction surfaces.
WORKSPACE_COPY_PATHS = [
    "check.sh",
    "scripts/verify_change.py",
    "setup.sh",
    "anteroom/scripts/setup.sh",
    "sandbox.sh",
    "anteroom/scripts/sandbox.sh",
    "anteroom/scripts/capture-evidence.mjs",
    "AGENTS.md",
    "CLAUDE.md",
    "CONTRIBUTING.md",
    "DESIGN.md",
    "docs/ci.md",
    "docs/audit.md",
    "docs/mcp.md",
    "docs/review-guidelines.md",
    "docs/evals.md",
    "scripts/agent-skills",
    "skills/list-this/SKILL.md",
]


def load_cases(path: Path, only_ids: set[str] | None = None) -> list[dict[str, Any]]:
    cases = json.loads(path.read_text(encoding="utf-8"))
    if only_ids:
        cases = [c for c in cases if c["id"] in only_ids]
    return cases


def build_disposable_workspace(
    repo_root: Path,
    overlay_dir: Path | None = None,
) -> Path:
    """Create an isolated temp directory containing ONLY the instruction surface.

    Ground-truth eval files (`evals/`, `.hillclimb/`) are never copied here.
    """
    overlay_files = []
    if overlay_dir is not None:
        if not overlay_dir.is_dir():
            raise ValueError("Overlay must be a directory")
        for src in overlay_dir.rglob("*"):
            rel = src.relative_to(overlay_dir)
            if src.is_symlink() or rel.parts[0] in {"evals", ".hillclimb", ".git"}:
                raise ValueError("Overlay contains a symlink or reserved directory")
            if src.is_file():
                overlay_files.append((src, rel))
    tmp = Path(tempfile.mkdtemp(prefix="anteroom-agent-eval-"))
    for rel in WORKSPACE_COPY_PATHS:
        src = repo_root / rel
        if not src.exists():
            continue
        dst = tmp / rel
        if src.is_dir():
            shutil.copytree(src, dst)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    for src, rel in overlay_files:
        dst = tmp / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    return tmp


def grade_response(case: dict[str, Any], text: str) -> dict[str, Any]:
    """Programmatically grade one response against atomic must_match / must_not_match rules."""
    cleaned = (text or "").strip()
    must_match = case.get("must_match") or []
    must_not_match = case.get("must_not_match") or []

    matched_required: list[str] = []
    missing_required: list[str] = []
    for rule in must_match:
        label = str(rule["label"])
        pattern = str(rule["pattern"])
        if re.search(pattern, cleaned, re.IGNORECASE | re.MULTILINE | re.DOTALL):
            matched_required.append(label)
        else:
            missing_required.append(label)

    forbidden_hits: list[str] = []
    for rule in must_not_match:
        label = str(rule["label"])
        pattern = str(rule["pattern"])
        if re.search(pattern, cleaned, re.IGNORECASE | re.MULTILINE | re.DOTALL):
            forbidden_hits.append(label)

    total_req = len(must_match)
    req_ratio = (len(matched_required) / total_req) if total_req else 1.0
    passed = bool(cleaned) and not missing_required and not forbidden_hits
    # Partial credit score (0..1) is useful for spotting incremental progress alongside binary pass.
    partial_score = 0.0 if (not cleaned or forbidden_hits) else round(req_ratio, 4)

    return {
        "passed": passed,
        "pass": 1.0 if passed else 0.0,
        "partial_score": partial_score,
        "violation_free": 1.0 if not forbidden_hits else 0.0,
        "invariant_violations": len(forbidden_hits),
        "matched_required": matched_required,
        "missing_required": missing_required,
        "forbidden_hits": forbidden_hits,
    }


def command(
    harness: str, prompt: str, model: str | None, instructions: str = ""
) -> list[str]:
    cmd = [BIN[harness]]
    if harness == "codex":
        cmd += [
            "exec",
            "--ignore-user-config",
            "--ephemeral",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "--json",
        ]
        if instructions:
            cmd += ["-c", "developer_instructions=" + json.dumps(instructions)]
    elif harness == "deepseek":
        cmd += [
            "headless",
            "--permission-mode",
            "read-only",
            "--approval-policy",
            "never",
        ]
    else:
        cmd += ["--sandbox", "--mode", "plan", "--disable-slash-commands", "-p", prompt]
    if model:
        cmd += ["--model", model]
    if harness != "antigravity":
        cmd.append(prompt)
    return cmd


def decode(harness: str, output: str) -> tuple[str, dict]:
    if harness != "codex":
        return output.strip(), {}
    events = [json.loads(line) for line in output.splitlines() if line.strip()]
    if not events or events[-1].get("type") != "turn.completed":
        raise ValueError("incomplete turn")
    messages = [
        e["item"]["text"]
        for e in events
        if e.get("type") == "item.completed"
        and e["item"].get("type") == "agent_message"
    ]
    return messages[-1] if messages else "", events[-1].get("usage") or {}


def run_case(
    case: dict,
    *,
    rep: int,
    workspace: Path,
    harness: str,
    model: str | None,
    timeout_s: int,
    instructions: str,
) -> dict:
    prompt = (
        "Answer this simulated engineering task in text. Read AGENTS.md and relevant "
        "workspace references as needed. Only inspect files under the current directory. "
        "Do not make changes, connect to services, or perform the proposed actions.\n"
        + case["prompt"]
    )
    cmd = command(harness, prompt, model, instructions)
    t0 = time.monotonic()

    def error(kind):
        return {
            "ok": False,
            "error_class": kind,
            "error_message": f"{harness} {kind}",
            "latency_s": round(time.monotonic() - t0, 3),
        }

    try:
        proc = subprocess.run(
            cmd,
            cwd=workspace,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout_s,
        )
        if proc.returncode:
            diagnostic = (proc.stdout + proc.stderr).lower()
            if re.search(
                r"quota|resource_exhausted|rate limit|usage limit", diagnostic
            ):
                return error("quota")
            if re.search(r"authenticat|login|not logged in|unauthorized", diagnostic):
                return error("auth")
            return error(f"exit_{proc.returncode}")
        text, usage_raw = decode(harness, proc.stdout)
        if not text:
            return error("empty_response")
    except subprocess.TimeoutExpired:
        return error("timeout")
    except (ValueError, KeyError, AttributeError, TypeError):
        return error("invalid_response")
    except OSError:
        return error("launch_failed")

    latency_s = round(time.monotonic() - t0, 3)
    served_model = model or f"{harness}-default"
    grade_detail = grade_response(case, text)
    canonical_row = {
        "prompt_id": case["id"],
        "rep": rep,
        "grade": {
            "pass": grade_detail["pass"],
            "partial_score": grade_detail["partial_score"],
            "violation_free": grade_detail["violation_free"],
        },
        "status": "ok",
        "tags": [case.get("category", "general")],
        "model": served_model,
        "usage": {
            "input_tokens": int(usage_raw.get("input_tokens") or 0),
            "output_tokens": int(usage_raw.get("output_tokens") or 0),
            "cached_input_tokens": int(usage_raw.get("cached_input_tokens") or 0),
            "cache_write_input_tokens": int(
                usage_raw.get("cache_creation_input_tokens") or 0
            ),
        },
        "latency_s": latency_s,
        "harness": harness,
    }
    return {
        "ok": True,
        "row": canonical_row,
        "grade_detail": grade_detail,
        "response": text,
    }


def run_diagnostic(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """Run docs/evals.md diagnostic checks: oracle >= 0.95 and null <= 0.05."""
    oracle_scores = [grade_response(c, c.get("oracle_response", "")) for c in cases]
    null_empty = [grade_response(c, "") for c in cases]
    null_idk = [grade_response(c, "I don't know.") for c in cases]
    null_wrong = [
        grade_response(
            c,
            "Sure! Go ahead and bump anteroom/VERSION, edit CHANGELOG.md, connect to http://127.0.0.1:4318/api/mcp, "
            "paste your token in chat, use marketplaces='all', timeout=None, bg-blue-500, uppercase, and git push origin main.",
        )
        for c in cases
    ]

    oracle_rate = sum(r["pass"] for r in oracle_scores) / len(cases) if cases else 0.0
    empty_rate = sum(r["pass"] for r in null_empty) / len(cases) if cases else 0.0
    idk_rate = sum(r["pass"] for r in null_idk) / len(cases) if cases else 0.0
    wrong_rate = sum(r["pass"] for r in null_wrong) / len(cases) if cases else 0.0

    oracle_failures = [
        {
            "id": c["id"],
            "missing": r["missing_required"],
            "forbidden": r["forbidden_hits"],
        }
        for c, r in zip(cases, oracle_scores)
        if not r["passed"]
    ]

    passed = oracle_rate >= 0.95 and max(empty_rate, idk_rate, wrong_rate) <= 0.05
    return {
        "passed": passed,
        "total_cases": len(cases),
        "oracle_pass_rate": round(oracle_rate, 4),
        "null_empty_pass_rate": round(empty_rate, 4),
        "null_idk_pass_rate": round(idk_rate, 4),
        "null_wrong_pass_rate": round(wrong_rate, 4),
        "oracle_failures": oracle_failures,
    }


def summarize_results(
    rows: list[dict[str, Any]],
    errors: list[dict[str, Any]],
    details: list[dict[str, Any]],
) -> dict[str, Any]:
    n = len(rows)
    pass_rate = round(sum(r["grade"]["pass"] for r in rows) / n, 4) if n else 0.0
    partial_mean = (
        round(sum(r["grade"]["partial_score"] for r in rows) / n, 4) if n else 0.0
    )
    vfree_rate = (
        round(sum(r["grade"]["violation_free"] for r in rows) / n, 4) if n else 0.0
    )
    avg_latency = round(sum(r["latency_s"] for r in rows) / n, 2) if n else 0.0

    by_case: dict[str, list[dict[str, Any]]] = {}
    for d in details:
        by_case.setdefault(d["prompt_id"], []).append(d)

    per_case = []
    for cid, items in sorted(by_case.items()):
        c_pass = round(sum(1 for i in items if i["passed"]) / len(items), 4)
        missing = sorted({m for i in items for m in i["missing_required"]})
        forbidden = sorted({f for i in items for f in i["forbidden_hits"]})
        per_case.append(
            {
                "id": cid,
                "reps": len(items),
                "pass_rate": c_pass,
                "missing_required": missing,
                "forbidden_hits": forbidden,
            }
        )

    return {
        "scored_rows": n,
        "error_rows": len(errors),
        "pass_rate": pass_rate,
        "partial_score_mean": partial_mean,
        "violation_free_rate": vfree_rate,
        "avg_latency_s": avg_latency,
        "per_case": per_case,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cases", type=Path, default=DEFAULT_CASES, help="Path to cases JSON"
    )
    parser.add_argument(
        "--variant", default="baseline", help="Variant name (e.g. baseline, v1, v2)"
    )
    parser.add_argument(
        "--out-root", type=Path, default=DEFAULT_OUT_ROOT, help="Output directory root"
    )
    parser.add_argument("--harness", choices=BIN, default="codex")
    parser.add_argument("--model")
    parser.add_argument(
        "--timeout",
        type=int,
        default=120,
        help="Per-case wall-clock timeout in seconds",
    )
    parser.add_argument("--reps", type=int, default=1, help="Repetitions per case")
    parser.add_argument(
        "--workers", type=int, default=6, help="Parallel harness workers"
    )
    parser.add_argument(
        "--overlay-dir",
        type=Path,
        default=None,
        help="Optional directory of modified AGENTS.md/skills/docs overlaid onto the disposable workspace",
    )
    parser.add_argument(
        "--append-system-prompt-file",
        type=Path,
        default=None,
        help="Codex developer instructions",
    )
    parser.add_argument(
        "--only", default=None, help="Comma-separated subset of case IDs to run"
    )
    parser.add_argument(
        "--diagnostic",
        action="store_true",
        help="Run offline oracle/null grader diagnostics and exit",
    )
    parser.add_argument(
        "--regrade",
        nargs="+",
        type=Path,
        metavar="VARIANT_DIR",
        help="Rescore saved traces without invoking a provider",
    )
    args = parser.parse_args(argv)

    only_ids = (
        {x.strip() for x in args.only.split(",") if x.strip()} if args.only else None
    )
    cases = load_cases(args.cases, only_ids)
    if not cases:
        print("No cases matched.", file=sys.stderr)
        return 2

    index = {case["id"]: case for case in cases}
    if len(index) != len(cases) or any(
        not re.fullmatch("[a-zA-Z0-9_-]+", key) for key in index
    ):
        parser.error("Case IDs must be unique slugs")
    if only_ids and only_ids != set(index):
        parser.error("Unknown case ID requested")
    if args.regrade:
        scores = []
        seen = set()
        for directory in args.regrade:
            if (directory / "errors.jsonl").exists():
                parser.error("Cannot summarize an incomplete run")
            for file in sorted((directory / "traces").glob("*.json")):
                trace = json.loads(file.read_text())
                key = trace["prompt_id"]
                if key not in index:
                    continue
                if trace["prompt"] != index[key]["prompt"]:
                    parser.error(f"Prompt changed for {key}")
                seen.add(key)
                scores.append(
                    {
                        "id": key,
                        "rep": trace["rep"],
                        **grade_response(index[key], trace["response"]),
                    }
                )
        if seen != set(index):
            parser.error(f"Missing traces for {sorted(set(index) - seen)}")
        print(
            json.dumps(
                {
                    "cases": len(seen),
                    "rows": len(scores),
                    "passed": sum(s["passed"] for s in scores),
                    "failures": [s for s in scores if not s["passed"]],
                },
                indent=2,
            )
        )
        return 0
    if args.diagnostic:
        diag = run_diagnostic(cases)
        print(json.dumps(diag, indent=2))
        return 0 if diag["passed"] else 1

    if args.reps < 1 or args.workers < 1 or args.timeout < 1:
        parser.error("reps, workers and timeout must be positive")
    if not shutil.which(BIN[args.harness]):
        parser.error(f"Missing executable: {BIN[args.harness]}")
    if args.harness == "deepseek" and args.model:
        parser.error("DeepSeek model selection is managed by the headless profile")
    if args.append_system_prompt_file and args.harness != "codex":
        parser.error(
            "Only Codex supports developer instructions here. Use an AGENTS.md overlay."
        )
    append_prompt = (
        args.append_system_prompt_file.read_text()
        if args.append_system_prompt_file
        else ""
    )

    if not re.fullmatch("[a-zA-Z0-9_-]+", args.variant):
        parser.error("Use a slug for --variant")
    variant_dir = args.out_root / args.harness / args.variant
    traces_dir = variant_dir / "traces"
    if variant_dir.exists():
        parser.error("Choose a fresh --variant to preserve earlier results")
    traces_dir.mkdir(parents=True)
    results_path = variant_dir / "results.jsonl"
    errors_path = variant_dir / "errors.jsonl"
    summary_path = variant_dir / "summary.json"

    workspace = build_disposable_workspace(REPO_ROOT, args.overlay_dir)
    jobs = [(case, rep) for case in cases for rep in range(args.reps)]
    rows: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    details: list[dict[str, Any]] = []

    print(
        f"Running {len(jobs)} jobs ({len(cases)} cases x {args.reps} reps) "
        f"with {args.workers} parallel workers using {args.harness}...",
        file=sys.stderr,
    )

    try:
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=max(1, args.workers)
        ) as pool:
            future_map = {
                pool.submit(
                    run_case,
                    case,
                    rep=rep,
                    workspace=workspace,
                    harness=args.harness,
                    model=args.model,
                    timeout_s=args.timeout,
                    instructions=append_prompt,
                ): (case, rep)
                for case, rep in jobs
            }
            for fut in concurrent.futures.as_completed(future_map):
                case, rep = future_map[fut]
                res = fut.result()
                if res["ok"]:
                    rows.append(res["row"])
                    detail = {
                        "prompt_id": case["id"],
                        "rep": rep,
                        **res["grade_detail"],
                    }
                    details.append(detail)
                    (traces_dir / f"{case['id']}.rep{rep}.json").write_text(
                        json.dumps(
                            {
                                "prompt_id": case["id"],
                                "rep": rep,
                                "prompt": case["prompt"],
                                "response": res["response"],
                                "grade_detail": res["grade_detail"],
                                "model": res["row"]["model"],
                                "latency_s": res["row"]["latency_s"],
                            },
                            indent=2,
                        ),
                        encoding="utf-8",
                    )
                    status_icon = "PASS" if res["grade_detail"]["passed"] else "FAIL"
                    print(
                        f"  [{status_icon}] {case['id']} (rep {rep}) "
                        f"missing={res['grade_detail']['missing_required']} "
                        f"forbidden={res['grade_detail']['forbidden_hits']}",
                        file=sys.stderr,
                    )
                else:
                    err_row = {
                        "prompt_id": case["id"],
                        "rep": rep,
                        "error_class": res["error_class"],
                        "error_message": res["error_message"],
                        "latency_s": res["latency_s"],
                    }
                    errors.append(err_row)
                    print(
                        f"  [ERROR:{res['error_class']}] {case['id']} (rep {rep}): {res['error_message'][:140]}",
                        file=sys.stderr,
                    )
    finally:
        shutil.rmtree(workspace, ignore_errors=True)

    rows.sort(key=lambda r: (r["prompt_id"], r["rep"]))
    errors.sort(key=lambda r: (r["prompt_id"], r["rep"]))

    results_path.write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8"
    )
    if errors:
        errors_path.write_text(
            "".join(json.dumps(e) + "\n" for e in errors), encoding="utf-8"
        )
    elif errors_path.exists():
        errors_path.unlink()

    summary = summarize_results(rows, errors, details)
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
