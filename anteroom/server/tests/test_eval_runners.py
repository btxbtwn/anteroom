"""Unit tests for evaluate-generation.py --vision-manifest and measure-this eval.py --run-provider."""
from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
import sys
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[3]
EVAL_GEN_SCRIPT = REPO_ROOT / "anteroom" / "scripts" / "evaluate-generation.py"
MEASURE_EVAL_SCRIPT = REPO_ROOT / "skills" / "measure-this" / "scripts" / "eval.py"


def _load_module(name: str, path: Path):
    parent = str(path.parent)
    added = parent not in sys.path
    if added:
        sys.path.insert(0, parent)
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        if added and parent in sys.path:
            sys.path.remove(parent)


def _valid_listing(brand: str, size: str, description: str, **extra) -> dict:
    base = {
        "title": f"{brand} {size} Classic Jacket Blue Regular".strip(),
        "description": description,
        "brand": brand,
        "size": size,
        "price": 42,
        "condition": "Pre-Owned - Good",
        "category_path": "Clothing, Shoes & Accessories > Women > Women's Clothing > Tops",
        "department": "Women",
        "weight_lb": 0,
        "weight_oz": 10,
        "package_dimensions_in": "13x10x3",
        "primaryColor": "Blue",
    }
    base.update(extra)
    return base


def test_vision_manifest_runner_scores_all_metrics_with_mock_provider(tmp_path: Path):
    mod = _load_module("evaluate_generation_script", EVAL_GEN_SCRIPT)
    manifest_dir = tmp_path / "vision-set"
    manifest_dir.mkdir()
    (manifest_dir / "front.jpg").write_bytes(b"fake-jpeg")
    manifest = {
        "cases": [
            {
                "id": "case-good",
                "photos": ["front.jpg"],
                "expected_brand": "Wrangler",
                "expected_size": "XL",
                "expected_flaws": [["back", "shoulder"], ["ink", "3|three"]],
                "unsupported_fields": ["sku"],
            },
            {
                "id": "case-hallucinated",
                "photos": ["front.jpg"],
                "expected_brand": "Madewell",
                "expected_size": "28",
                "expected_flaws": [["hem", "bleach"]],
                "unsupported_fields": ["sku", "ebay_specifics.inseam"],
            },
        ]
    }
    (manifest_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    async def mock_provider(case: dict, photo_paths: list[Path]) -> dict:
        assert len(photo_paths) == 1 and photo_paths[0].exists()
        if case["id"] == "case-good":
            return {
                "listing": _valid_listing(
                    "Wrangler",
                    "XL",
                    "Classic shirt.\n\nFlaws:\n- Brown spot on upper back shoulder\n- 3 small ink marks\n\nMeasurements: See photos.",
                ),
                "latency_ms": 120.0,
                "usage": {"input_tokens": 500, "output_tokens": 200},
            }
        # Imperfect case: misses flaw, invents sku, wrong size
        return {
            "listing": _valid_listing(
                "Madewell",
                "M",
                "Classic jeans.\n\nFlaws: None\n\nMeasurements: See photos.",
                sku="INVENTED-SKU",
            ),
            "latency_ms": 340.0,
            "usage": {"input_tokens": 600, "output_tokens": 250},
        }

    with patch("anteroom.services.validation.get_selected_marketplaces", return_value=[]):
        report = asyncio.run(mod.run_vision_manifest(manifest_dir, provider_fn=mock_provider))

    metrics = report["metrics"]
    assert metrics["flaw_recall"] == round(2 / 3, 4)
    assert metrics["hallucination_rate"] == round(1 / 3, 4)
    assert metrics["size_precision"] == 0.5
    assert metrics["brand_precision"] == 1.0
    assert metrics["schema_pass_rate"] == 1.0
    assert metrics["avg_latency_ms"] == 230.0
    assert metrics["p95_latency_ms"] == 340.0
    assert metrics["total_input_tokens"] == 1100
    assert metrics["total_output_tokens"] == 450
    assert metrics["total_tokens"] == 1550
    assert report["passed"] is False


def test_vision_manifest_passes_when_all_metrics_clean(tmp_path: Path):
    mod = _load_module("evaluate_generation_script_clean", EVAL_GEN_SCRIPT)
    manifest_dir = tmp_path / "clean-set"
    manifest_dir.mkdir()
    manifest = {
        "cases": [
            {
                "id": "case-1",
                "photos": [],
                "expected_brand": "Patagonia",
                "expected_size": "L",
                "expected_flaws": [["cuff", "pinhole"]],
                "unsupported_fields": ["sku"],
            }
        ]
    }
    (manifest_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    responses_file = tmp_path / "responses.json"
    responses_file.write_text(
        json.dumps(
            {
                "case-1": {
                    "listing": _valid_listing(
                        "Patagonia",
                        "L",
                        "Fleece pullover.\n\nFlaws:\n- Small pinhole on left cuff\n\nMeasurements: Pit to pit 22 in.",
                    ),
                    "latency_ms": 95.5,
                    "usage": {"input_tokens": 400, "output_tokens": 180},
                }
            }
        ),
        encoding="utf-8",
    )

    with patch("anteroom.services.validation.get_selected_marketplaces", return_value=[]):
        report = asyncio.run(mod.run_vision_manifest(manifest_dir, responses_file=responses_file))

    assert report["passed"] is True
    assert report["metrics"]["flaw_recall"] == 1.0
    assert report["metrics"]["hallucination_rate"] == 0.0
    assert report["metrics"]["size_precision"] == 1.0
    assert report["metrics"]["brand_precision"] == 1.0
    assert report["metrics"]["schema_pass_rate"] == 1.0
    assert report["metrics"]["total_tokens"] == 580


def test_measure_this_run_provider_gates_on_two_percent_confidently_wrong(tmp_path: Path):
    mod = _load_module("measure_this_eval_script", MEASURE_EVAL_SCRIPT)
    # 50 scored measurements: 1 confidently wrong = 2.0% (passes), 2 confidently wrong = 4.0% (fails).
    cases = [
        {
            "id": f"shirt-{i}",
            "photos": [str(tmp_path / f"p{i}.jpg")],
            "garment": "top",
            "measures": ["pit_to_pit", "length"],
            "truth": {"pit_to_pit": 20.0, "length": 28.0},
        }
        for i in range(25)
    ]
    manifest = {"cases": cases}

    async def reader_one_wrong(_provider, paths: list[Path], garment: str) -> dict:
        assert garment == "top"
        idx = int(paths[0].stem[1:])
        # Only shirt-0 pit_to_pit is off by > 0.5 in (1/50 = 2.0% <= 2%).
        p2p = 21.25 if idx == 0 else 20.125
        return {
            "photos_read": 1,
            "measurements": {
                "pitToPit": {"status": "accepted", "value": p2p, "reads": [p2p, p2p]},
                "length": {"status": "accepted", "value": 28.0, "reads": [28.0, 28.0]},
            },
        }

    ok_report = asyncio.run(mod.run_provider_eval(manifest, provider=object(), reader_fn=reader_one_wrong))
    assert ok_report["summary"]["scored"] == 50
    assert ok_report["summary"]["confidently_wrong_count"] == 1
    assert ok_report["summary"]["confidently_wrong_rate"] == 0.02
    assert ok_report["summary"]["passed"] is True

    async def reader_two_wrong(_provider, paths: list[Path], garment: str) -> dict:
        idx = int(paths[0].stem[1:])
        # 2/50 = 4.0% > 2% -> must fail the gate!
        p2p = 22.0 if idx in (0, 1) else 20.0
        return {
            "photos_read": 1,
            "measurements": {
                "pitToPit": {"status": "accepted", "value": p2p, "reads": [p2p, p2p]},
                "length": {"status": "accepted", "value": 28.0, "reads": [28.0, 28.0]},
            },
        }

    bad_report = asyncio.run(mod.run_provider_eval(manifest, provider=object(), reader_fn=reader_two_wrong))
    assert bad_report["summary"]["confidently_wrong_count"] == 2
    assert bad_report["summary"]["confidently_wrong_rate"] == 0.04
    assert bad_report["summary"]["passed"] is False


def test_measure_this_eval_cli_run_provider_flag_exit_code(tmp_path: Path):
    mod = _load_module("measure_this_eval_cli", MEASURE_EVAL_SCRIPT)
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "id": "s1",
                        "photos": [str(tmp_path / "s1.jpg")],
                        "garment": "top",
                        "measures": ["pit_to_pit"],
                        "truth": {"pit_to_pit": 20.0},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    async def fake_run_provider_eval(*_args, **_kwargs):
        return {"summary": {"passed": False, "confidently_wrong_rate": 1.0}, "rows": []}

    with patch.object(mod, "run_provider_eval", side_effect=fake_run_provider_eval):
        rc = mod.main(["--run-provider", "--manifest", str(manifest_path)])
    assert rc == 1


def test_vision_manifest_default_provider_analyzes_photos_and_tracks_tokens(tmp_path: Path):
    """Default --vision-manifest provider must pass photo_paths to vision analysis and sum captured tokens."""
    from anteroom.services import model_usage

    mod = _load_module("evaluate_generation_script_default", EVAL_GEN_SCRIPT)
    manifest_dir = tmp_path / "vision-default"
    manifest_dir.mkdir()
    photo = manifest_dir / "tag.jpg"
    photo.write_bytes(b"fake-jpeg")
    manifest = {
        "cases": [
            {
                "id": "default-case",
                "photos": ["tag.jpg"],
                "expected_brand": "Wrangler",
                "expected_size": "XL",
                "expected_flaws": [["collar", "stain"]],
                "unsupported_fields": ["sku"],
            }
        ]
    }
    (manifest_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    seen_photo_paths: list[list[str]] = []
    seen_cases: list[dict] = []

    class FakeProvider:
        name = "fake"
        listing_model = "fake-model"

        async def analyze_photos(self, paths: list[str], **_kwargs):
            seen_photo_paths.append(list(paths))
            calls = model_usage.current()
            if calls is not None:
                calls.append({"input_tokens": 300, "output_tokens": 80})
            return {"evidence": {"brand": "Wrangler", "size": "XL", "flaws": ["Small stain on collar"]}}

    async def fake_run_cases(_provider, cases: list[dict], out_dir: Path) -> dict:
        seen_cases.extend(cases)
        out_dir.mkdir(parents=True, exist_ok=True)
        listing = _valid_listing(
            "Wrangler",
            "XL",
            "Classic shirt.\n\nFlaws:\n- Small stain on collar\n\nMeasurements: See photos.",
        )
        (out_dir / "outputs.json").write_text(json.dumps({cases[0]["id"]: listing}), encoding="utf-8")
        return {
            "runs": [
                {"id": cases[0]["id"], "outcome": "saved_draft", "calls": [{"input_tokens": 450, "output_tokens": 120}]}
            ]
        }

    with (
        patch("anteroom.services.listing_provider.get_listing_provider", return_value=FakeProvider()),
        patch("anteroom.services.generation_eval_run.run_cases", side_effect=fake_run_cases),
        patch("anteroom.services.validation.get_selected_marketplaces", return_value=[]),
    ):
        report = asyncio.run(mod.run_vision_manifest(manifest_dir))

    assert seen_photo_paths == [[str(photo)]]
    assert len(seen_cases) == 1 and "Wrangler" in seen_cases[0]["evidence"]
    assert report["metrics"]["total_input_tokens"] == 750
    assert report["metrics"]["total_output_tokens"] == 200
    assert report["metrics"]["total_tokens"] == 950
    assert report["passed"] is True
