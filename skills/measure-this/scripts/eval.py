#!/usr/bin/env python3
"""Score measure-this against measurements the seller typed by hand.

The eval set lives outside the repo: listing photos never get committed. A manifest
lists each ruler photo, the garment type, the measurements to read, and the truth:

    {"cases": [{"id": "shirt-1", "photos": ["/path/IMG_1.jpg"], "garment": "top",
                "measures": ["pit_to_pit", "length"],
                "truth": {"pit_to_pit": 20.5, "length": 27}}]}

A case may have several ruler photos (pants usually take two); each is cut into its
own numbered folder and the reader decides which photo carries which measurement.

Cases with no truth are read but not scored. Two independent reads come back as JSON,
each {"<case id>": {"<measure>": 20.5 | "cannot read"}}:

    python3 eval.py crops --manifest manifest.json --out crops/
    python3 eval.py score --manifest manifest.json --reads first.json second.json
    python3 eval.py --run-provider --manifest manifest.json

"Confidently wrong" is the number that matters: a value the skill would have offered
the seller that is more than half an inch off. ``--run-provider`` invokes
``anteroom.services.measure_read.read_measurements`` and gates on
confidently-wrong share <= 2%.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ruler import crop, parse_inches, settle_one

MAX_CONFIDENTLY_WRONG_SHARE = 0.02
_REVERSE_FIELD_KEYS = {"pitToPit": "pit_to_pit", "legOpening": "leg_opening"}


def make_crops(manifest: dict, out: Path) -> None:
    for case in manifest["cases"]:
        for number, photo in enumerate(case["photos"], 1):
            report = crop(Path(photo), out / case["id"] / str(number), [], set())
            print(case["id"], number, [(stick["stick"], len(stick["tiles"])) for stick in report["sticks"]])


def score(manifest: dict, first: dict, second: dict) -> dict:
    rows = []
    for case in manifest["cases"]:
        for measure in case["measures"]:
            reads = (first.get(case["id"], {}).get(measure), second.get(case["id"], {}).get(measure))
            settled = settle_one(*reads)
            truth = (case.get("truth") or {}).get(measure)
            row = {"case": case["id"], "measure": measure, "truth": truth, **settled}
            if truth is not None and settled["status"] == "accepted":
                row["error"] = round(settled["value"] - truth, 3)
            rows.append(row)

    scored = [row for row in rows if row["truth"] is not None]
    total = len(scored)

    def share(test) -> str:
        count = sum(1 for row in scored if test(row))
        return f"{count}/{total} ({count / total:.0%})" if total else "0/0"

    accepted = lambda row: row["status"] == "accepted"  # noqa: E731
    single = [
        abs(parse_inches(read) - row["truth"])
        for row in scored
        for read in row["reads"]
        if parse_inches(read) is not None
    ]
    confidently_wrong_count = sum(1 for row in scored if accepted(row) and abs(row["error"]) > 0.5)
    confidently_wrong_rate = round(confidently_wrong_count / total, 4) if total else 0.0
    summary = {
        "scored": total,
        "within_quarter": share(lambda r: accepted(r) and abs(r["error"]) <= 0.25),
        "within_half": share(lambda r: accepted(r) and abs(r["error"]) <= 0.5),
        "refused": share(lambda r: not accepted(r)),
        "confidently_wrong": share(lambda r: accepted(r) and abs(r["error"]) > 0.5),
        "confidently_wrong_rate": confidently_wrong_rate,
        "single_reads_within_half": f"{sum(e <= 0.5 for e in single)}/{len(single)}",
        "passed": confidently_wrong_rate <= MAX_CONFIDENTLY_WRONG_SHARE,
    }
    return {"summary": summary, "rows": rows}


def score_settled_results(
    manifest: dict,
    settled_by_case: dict[str, dict[str, dict[str, Any]]],
    *,
    max_confidently_wrong_share: float = MAX_CONFIDENTLY_WRONG_SHARE,
) -> dict:
    """Score outputs returned by ``measure_read.read_measurements`` and gate on confidently-wrong share <= 2%."""
    rows = []
    for case in manifest["cases"]:
        raw_measures = settled_by_case.get(case["id"], {})
        normalized = {_REVERSE_FIELD_KEYS.get(k, k): v for k, v in raw_measures.items()}
        for measure in case["measures"]:
            settled = normalized.get(measure) or {"status": "refused", "value": None, "reads": []}
            truth = (case.get("truth") or {}).get(measure)
            row = {"case": case["id"], "measure": measure, "truth": truth, **settled}
            if truth is not None and settled.get("status") == "accepted" and settled.get("value") is not None:
                row["error"] = round(float(settled["value"]) - float(truth), 3)
            rows.append(row)

    scored = [row for row in rows if row["truth"] is not None]
    total = len(scored)

    def share(test) -> str:
        count = sum(1 for row in scored if test(row))
        return f"{count}/{total} ({count / total:.0%})" if total else "0/0"

    accepted = lambda row: row.get("status") == "accepted" and "error" in row  # noqa: E731
    confidently_wrong_count = sum(1 for row in scored if accepted(row) and abs(row["error"]) > 0.5)
    confidently_wrong_rate = round(confidently_wrong_count / total, 4) if total else 0.0
    summary = {
        "scored": total,
        "within_quarter": share(lambda r: accepted(r) and abs(r["error"]) <= 0.25),
        "within_half": share(lambda r: accepted(r) and abs(r["error"]) <= 0.5),
        "refused": share(lambda r: not accepted(r)),
        "confidently_wrong": share(lambda r: accepted(r) and abs(r["error"]) > 0.5),
        "confidently_wrong_count": confidently_wrong_count,
        "confidently_wrong_rate": confidently_wrong_rate,
        "max_confidently_wrong_share": max_confidently_wrong_share,
        "passed": confidently_wrong_rate <= max_confidently_wrong_share,
    }
    return {"summary": summary, "rows": rows}


async def run_provider_eval(
    manifest: dict,
    *,
    provider: Any = None,
    reader_fn: Callable[[Any, list[Path], str], Any] | None = None,
    max_confidently_wrong_share: float = MAX_CONFIDENTLY_WRONG_SHARE,
) -> dict:
    """Invoke ``measure_read.read_measurements`` on every manifest case and gate on <= 2% confidently wrong."""
    if reader_fn is None:
        from anteroom.services import measure_read

        reader_fn = measure_read.read_measurements
    if provider is None:
        from anteroom.services.listing_provider import get_listing_provider

        provider = get_listing_provider()
        if provider is None:
            raise RuntimeError("Connect a listing provider in Anteroom before running --run-provider.")

    settled_by_case: dict[str, dict[str, dict[str, Any]]] = {}
    for case in manifest["cases"]:
        paths = [Path(p) for p in case["photos"]]
        garment = str(case.get("garment") or "top")
        result = reader_fn(provider, paths, garment)
        if asyncio.iscoroutine(result):
            result = await result
        settled_by_case[case["id"]] = dict((result or {}).get("measurements") or {})
    return score_settled_results(
        manifest,
        settled_by_case,
        max_confidently_wrong_share=max_confidently_wrong_share,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--run-provider",
        action="store_true",
        help="Invoke measure_read.read_measurements on --manifest and gate on confidently-wrong <= 2%%",
    )
    parser.add_argument("--manifest", type=Path, help="Manifest JSON path (for --run-provider)")
    parser.add_argument(
        "--max-confidently-wrong",
        type=float,
        default=MAX_CONFIDENTLY_WRONG_SHARE,
        help="Maximum allowed confidently-wrong share (default: 0.02)",
    )
    commands = parser.add_subparsers(dest="command")
    cropper = commands.add_parser("crops", help="cut crops for every photo in the manifest")
    cropper.add_argument("--manifest", type=Path, required=True)
    cropper.add_argument("--out", type=Path, required=True)
    scorer = commands.add_parser("score", help="score two independent reads against the truth")
    scorer.add_argument("--manifest", type=Path, required=True)
    scorer.add_argument("--reads", type=Path, nargs=2, required=True)
    runner = commands.add_parser("run-provider", help="run measure_read against the manifest")
    runner.add_argument("--manifest", type=Path, default=argparse.SUPPRESS)
    runner.add_argument("--max-confidently-wrong", type=float, default=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.run_provider or args.command == "run-provider":
        if args.manifest is None:
            parser.error("--run-provider requires --manifest")
        manifest = json.loads(args.manifest.read_text())
        report = asyncio.run(
            run_provider_eval(manifest, max_confidently_wrong_share=args.max_confidently_wrong)
        )
        print(json.dumps(report, indent=2))
        return 0 if report["summary"]["passed"] else 1

    if args.command is None:
        parser.error("Specify a command (crops, score, run-provider) or --run-provider --manifest ...")

    manifest = json.loads(args.manifest.read_text())
    if args.command == "crops":
        make_crops(manifest, args.out)
    else:
        first, second = (json.loads(path.read_text()) for path in args.reads)
        print(json.dumps(score(manifest, first, second), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
