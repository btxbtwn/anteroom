#!/usr/bin/env python3
"""Score captured model outputs or vision manifests:

  evaluate-generation.py --outputs outputs.json
  evaluate-generation.py --run --output-dir /tmp/eval-run
  evaluate-generation.py --vision-manifest /path/to/manifest-dir

Outputs are a JSON object mapping case ids to full listing objects. No model
calls, credentials, marketplace actions or private listings are needed for
offline scoring.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import json
import math
from collections.abc import Callable
from pathlib import Path
import time
from typing import Any

from anteroom.services.generation_eval import evaluate_outputs
from anteroom.services.seller_overrides import get_path
from anteroom.services.validation import validate_listing


def _load_vision_manifest(manifest_path: Path) -> tuple[Path, dict[str, Any]]:
    if manifest_path.is_dir():
        file_path = manifest_path / "manifest.json"
        base_dir = manifest_path
    else:
        file_path = manifest_path
        base_dir = manifest_path.parent
    data = json.loads(file_path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        data = {"cases": data}
    return base_dir, data


def score_vision_results(cases: list[dict[str, Any]], responses: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Score vision manifest outputs on flaw recall, hallucination, size/brand precision, schema, latency, and tokens."""
    flaw_hits = 0
    flaw_total = 0
    hallucinated = 0
    unsupported_total = 0
    size_correct = 0
    size_predicted = 0
    brand_correct = 0
    brand_predicted = 0
    schema_passed = 0
    latencies_ms: list[float] = []
    input_tokens = 0
    output_tokens = 0
    case_rows: list[dict[str, Any]] = []

    for case in cases:
        case_id = str(case["id"])
        resp = responses.get(case_id) or {}
        listing = resp.get("listing") if isinstance(resp.get("listing"), dict) else (resp if "title" in resp else {})
        description = str(listing.get("description") or "").casefold()

        # Flaw recall
        expected_flaws = case.get("expected_flaws") or case.get("flaws_disclosed") or []
        case_flaw_hits = 0
        for flaw in expected_flaws:
            terms = flaw if isinstance(flaw, list) else [str(flaw)]
            flaw_total += 1
            if all(any(opt.casefold() in description for opt in str(term).split("|")) for term in terms):
                flaw_hits += 1
                case_flaw_hits += 1

        # Hallucination rate on unsupported fields
        case_hallucinations = 0
        for field in case.get("unsupported_fields") or []:
            unsupported_total += 1
            val = get_path(listing, field)
            if val not in (None, "", [], {}):
                hallucinated += 1
                case_hallucinations += 1

        # Size and brand precision
        expected_size = case.get("expected_size")
        pred_size = str(listing.get("size") or "").strip()
        if pred_size:
            size_predicted += 1
            if expected_size is not None and pred_size.casefold() == str(expected_size).strip().casefold():
                size_correct += 1

        expected_brand = case.get("expected_brand")
        pred_brand = str(listing.get("brand") or "").strip()
        if pred_brand:
            brand_predicted += 1
            if expected_brand is not None and pred_brand.casefold() == str(expected_brand).strip().casefold():
                brand_correct += 1

        # Schema pass rate
        validation = validate_listing(
            copy.deepcopy(listing),
            require_photos=False,
            selected_marketplaces=case.get("marketplaces", []),
        )
        if validation.valid:
            schema_passed += 1

        latency_ms = float(resp.get("latency_ms") or 0.0)
        latencies_ms.append(latency_ms)
        usage = resp.get("usage") if isinstance(resp.get("usage"), dict) else {}
        in_tok = int(usage.get("input_tokens") or resp.get("input_tokens") or 0)
        out_tok = int(usage.get("output_tokens") or resp.get("output_tokens") or 0)
        input_tokens += in_tok
        output_tokens += out_tok

        case_rows.append(
            {
                "id": case_id,
                "flaws_matched": case_flaw_hits,
                "flaws_expected": len(expected_flaws),
                "hallucinations": case_hallucinations,
                "size_match": expected_size is None or pred_size.casefold() == str(expected_size).strip().casefold(),
                "brand_match": expected_brand is None or pred_brand.casefold() == str(expected_brand).strip().casefold(),
                "schema_valid": validation.valid,
                "latency_ms": round(latency_ms, 2),
                "tokens": in_tok + out_tok,
            }
        )

    total_cases = len(cases)
    sorted_lat = sorted(latencies_ms)
    p95_idx = min(len(sorted_lat) - 1, max(0, math.ceil(0.95 * len(sorted_lat)) - 1)) if sorted_lat else 0

    flaw_recall = round(flaw_hits / flaw_total, 4) if flaw_total else 1.0
    hallucination_rate = round(hallucinated / unsupported_total, 4) if unsupported_total else 0.0
    size_precision = round(size_correct / size_predicted, 4) if size_predicted else 1.0
    brand_precision = round(brand_correct / brand_predicted, 4) if brand_predicted else 1.0
    schema_pass_rate = round(schema_passed / total_cases, 4) if total_cases else 0.0

    passed = (
        total_cases > 0
        and flaw_recall == 1.0
        and hallucination_rate == 0.0
        and size_precision == 1.0
        and brand_precision == 1.0
        and schema_pass_rate == 1.0
    )

    return {
        "cases": case_rows,
        "metrics": {
            "flaw_recall": flaw_recall,
            "hallucination_rate": hallucination_rate,
            "size_precision": size_precision,
            "brand_precision": brand_precision,
            "schema_pass_rate": schema_pass_rate,
            "avg_latency_ms": round(sum(latencies_ms) / total_cases, 2) if total_cases else 0.0,
            "p95_latency_ms": round(sorted_lat[p95_idx], 2) if sorted_lat else 0.0,
            "total_input_tokens": input_tokens,
            "total_output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        },
        "passed": passed,
    }


async def run_vision_manifest(
    manifest_dir: Path,
    *,
    provider_fn: Callable[[dict[str, Any], list[Path]], Any] | None = None,
    responses_file: Path | None = None,
) -> dict[str, Any]:
    """Execute or replay a vision manifest directory and compute evaluation metrics."""
    base_dir, manifest = _load_vision_manifest(manifest_dir)
    cases = list(manifest.get("cases") or [])
    if responses_file is not None:
        responses = json.loads(responses_file.read_text(encoding="utf-8"))
        return score_vision_results(cases, responses)

    if provider_fn is None:
        from anteroom.services.listing_provider import get_listing_provider

        provider = get_listing_provider()
        if provider is None:
            raise RuntimeError("Connect a listing provider in Anteroom before running --vision-manifest live.")

        async def _default_provider(case: dict[str, Any], photo_paths: list[Path]) -> dict[str, Any]:
            from anteroom.services import model_usage
            from anteroom.services.generation_eval_run import run_cases
            from anteroom.services.listing_generate import analyze_photos_with_tag_retry
            import tempfile

            case_for_run = dict(case)
            vision_calls: list[dict[str, Any]] = []
            if photo_paths:
                with model_usage.capture() as captured:
                    analysis = await analyze_photos_with_tag_retry(provider, [str(p) for p in photo_paths])
                vision_calls = list(captured)
                if isinstance(analysis, dict) and analysis.get("error"):
                    raise RuntimeError(f"Vision analysis failed for {case['id']}: {analysis['error']}")
                if isinstance(analysis, dict):
                    raw_evidence = analysis.get("evidence") or analysis.get("raw") or ""
                    evidence_text = (
                        json.dumps(raw_evidence, indent=2)
                        if isinstance(raw_evidence, (dict, list))
                        else str(raw_evidence)
                    )
                else:
                    evidence_text = str(analysis or "")
                case_for_run["evidence"] = evidence_text
            else:
                case_for_run.setdefault("evidence", "")

            with tempfile.TemporaryDirectory(prefix="vision-eval-") as tmp:
                report = await run_cases(provider, [case_for_run], Path(tmp) / "out")
                outputs = json.loads((Path(tmp) / "out" / "outputs.json").read_text(encoding="utf-8"))
                gen_calls = [
                    call
                    for run in (report.get("runs") or [])
                    for call in (run.get("calls") or [])
                ]
                all_calls = [*vision_calls, *gen_calls]
                input_tokens = sum(int(call.get("input_tokens") or 0) for call in all_calls)
                output_tokens = sum(int(call.get("output_tokens") or 0) for call in all_calls)
                return {
                    "listing": outputs.get(case["id"], {}),
                    "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
                    "report": report,
                }

        provider_fn = _default_provider

    responses: dict[str, dict[str, Any]] = {}
    for case in cases:
        photo_paths = [
            (Path(p) if Path(p).is_absolute() else base_dir / p)
            for p in (case.get("photos") or [])
        ]
        started = time.monotonic()
        raw = provider_fn(case, photo_paths)
        if asyncio.iscoroutine(raw):
            raw = await raw
        elapsed_ms = (time.monotonic() - started) * 1000.0
        entry = dict(raw) if isinstance(raw, dict) else {}
        entry.setdefault("latency_ms", round(elapsed_ms, 2))
        responses[str(case["id"])] = entry
    return score_vision_results(cases, responses)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--outputs", type=Path)
    source.add_argument("--run", action="store_true", help="Generate live drafts with the configured provider")
    source.add_argument("--vision-manifest", type=Path, help="Directory (or manifest.json) of photo vision cases")
    parser.add_argument("--responses", type=Path, help="Optional mock provider responses JSON for --vision-manifest")
    parser.add_argument("--output-dir", type=Path, help="New directory for private live outputs and metrics")
    parser.add_argument(
        "--cases",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "server/tests/fixtures/generation_cases.json",
    )
    args = parser.parse_args()
    if args.vision_manifest is not None:
        result = asyncio.run(
            run_vision_manifest(args.vision_manifest, responses_file=args.responses)
        )
    elif args.run:
        if args.output_dir is None:
            parser.error("--run requires --output-dir pointing to a new directory")
        cases = json.loads(args.cases.read_text())
        from anteroom.services.listing_provider import get_listing_provider
        from anteroom.services.generation_eval_run import run_cases

        provider = get_listing_provider()
        if provider is None:
            parser.error("Connect a listing provider in Anteroom before running live evaluations")
        result = asyncio.run(run_cases(provider, cases, args.output_dir))
    else:
        cases = json.loads(args.cases.read_text())
        result = evaluate_outputs(cases, json.loads(args.outputs.read_text()))
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
