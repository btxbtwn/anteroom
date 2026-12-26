import json
import runpy
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anteroom import desktop
from anteroom.cli import catalog, execute, main

ROOT = Path(__file__).resolve().parents[3]


def test_nullable_union():
    ts_type = runpy.run_path(str(ROOT / "anteroom/scripts/api-contract.py"))["_ts_type"]
    assert ts_type({"anyOf": [{"type": t} for t in ("string", "integer", "null")]}) == "string | number | null"


@pytest.mark.parametrize("labeled", [True, False])
def test_precision_scores_only_labeled_cases(labeled, monkeypatch):
    score = runpy.run_path(str(ROOT / "anteroom/scripts/evaluate-generation.py"))["score_vision_results"]
    monkeypatch.setitem(score.__globals__, "validate_listing", Mock(return_value=SimpleNamespace(valid=True)))
    labels = {"expected_size": "S", "expected_brand": "Test"}
    result = score([{"id": "x", **(labels if labeled else {})}],
                   {"x": {"listing": {} if labeled else {"size": "S", "brand": "Test"}}})
    assert result["metrics"]["size_precision"] == result["metrics"]["brand_precision"] == int(not labeled)
    assert result["passed"] is not labeled


def test_recursive_sibling_refs():
    ref = {"$ref": "#/node"}
    root = {"node": {"properties": {"left": ref, "right": ref}}}
    children = catalog._resolve(ref, root)["properties"]
    assert children["left"] == children["right"] == {"type": "object", "description": "#/node"}
    root["pair"] = {"properties": {"first": ref, "second": ref}}
    siblings = catalog._resolve({"$ref": "#/pair"}, root)["properties"]
    assert siblings["first"] == siblings["second"] == {"type": "object", "properties": children}


@pytest.mark.parametrize(("kind", "value"), [("string", "[bad"), ("integer", "x"), ("number", "x"), ("object", "{")])
def test_bad_array_arguments(kind, value):
    with pytest.raises(execute.UsageError, match="--values"):
        execute._coerce({"name": "values", "type": "array", "items": kind}, [value])


def test_json_follow(monkeypatch, capsys):
    client = Mock()
    old, new = {"message": "old"}, {"message": "new"}
    client.call.side_effect = [{"data": {"entries": rows}} for rows in ([old], [new, old])]
    monkeypatch.setattr(main, "_client", lambda _: client)
    monkeypatch.setattr(time, "sleep", Mock(side_effect=[None, KeyboardInterrupt]))
    with pytest.raises(KeyboardInterrupt):
        main._print_logs(SimpleNamespace(json=True, follow=True, limit=2, grep="", since=""), level="info")
    output = capsys.readouterr()
    assert [json.loads(line)["data"]["entries"] for line in output.out.splitlines()] == [[old], [new]]
    assert not output.err


def test_osascript_uses_arguments(monkeypatch):
    message = 'It\'s "ready"\nnow'
    monkeypatch.setattr(desktop.shutil, "which", lambda _: "osascript")
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout="button returned:Install"))
    monkeypatch.setattr(desktop.subprocess, "run", run)
    desktop.notify(message)
    assert desktop.confirm_update_dialog(message, confirm_label="Install")
    for call in run.call_args_list:
        args = call.args[0]
        assert message in args[3:] and message not in args[2]


def test_empty_baseline(tmp_path):
    audit = runpy.run_path(str(ROOT / "scripts/eval_hillclimb.py"))["run_audit"]
    (tmp_path / "_state.json").write_text(json.dumps({"train_ids": ["x"], "goal": {"target": "score", "direction": "max"}}))
    (tmp_path / "baseline").mkdir()
    (tmp_path / "baseline/results.jsonl").touch()
    report = audit(tmp_path, tmp_path)
    assert not report["passed"]
    assert "baseline/results.jsonl has no rows" in report["failures"]


@pytest.fixture
def measure(monkeypatch):
    path = ROOT / "skills/measure-this/scripts"
    monkeypatch.syspath_prepend(str(path))
    return runpy.run_path(str(path / "eval.py"))


def test_missing_measure_truth(measure):
    cases = [{"id": "a", "measures": ["length"]}, {"id": "b", "measures": ["length"], "truth": None}]
    report = measure["score"]({"cases": cases}, {}, {})
    assert report["summary"]["scored"] == 0
    assert len(report["rows"]) == 2


@pytest.mark.parametrize("command", [["--run-provider"], ["run-provider"], []])
def test_provider_options(command, measure, tmp_path, monkeypatch):
    manifest = tmp_path / "manifest.json"
    manifest.write_text('{"cases":[]}')
    seen = []

    async def provider(data, *, max_confidently_wrong_share):
        seen.append(max_confidently_wrong_share)
        return {"summary": {"passed": True}}

    entry = measure["main"]
    monkeypatch.setitem(entry.__globals__, "run_provider_eval", provider)
    args = ["--manifest", str(manifest), "--max-confidently-wrong", "0.1"]
    assert entry(command + args if command else args + ["run-provider"]) == 0
    if not command:
        assert entry(args[2:] + ["run-provider"] + args[:2]) == 0
        assert seen == [0.1, 0.1]
    else:
        assert seen == [0.1]
