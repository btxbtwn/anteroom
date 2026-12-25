"""Offline gate recovery tests for wait-for-tested-code.py (no network, app, or DB)."""
from __future__ import annotations

import copy
from dataclasses import replace
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import recovery_evidence as recovery
import verification_evidence as verification


def _load_wait_gate():
    spec = importlib.util.spec_from_file_location("wait_for_tested_code", SCRIPTS_DIR / "wait-for-tested-code.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _archive(name: str, payload: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(name, json.dumps(payload))
    return buf.getvalue()


class FakeHealthResponse:
    def __init__(self, body: bytes, status: int = 200, url: str = "https://myanteroom.com/api/health"):
        self._body = body
        self.status = status
        self._url = url

    def geturl(self) -> str:
        return self._url

    def read(self, n: int = -1) -> bytes:
        return self._body if n < 0 else self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class WaitForTestedCodeRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.gate = _load_wait_gate()
        self.committed_correction = self.gate.HISTORICAL_RECOVERY_CORRECTION
        self.committed_failures = self.gate.HISTORICAL_RECOVERY_FAILURES
        self.repo = "example/project"
        self.prod = "1" * 40
        self.before_hist = "2" * 40
        self.hist = verification.HISTORICAL
        self.second_hist = "ab" * 20
        self.corr = verification.CORRECTED
        patcher = patch.multiple(
            self.gate, HISTORICAL_RECOVERY_CORRECTION=self.corr,
            HISTORICAL_RECOVERY_FAILURES=frozenset({self.hist, self.second_hist}),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.target = "3" * 40
        self.post_merge = "4" * 40
        self.head = "5" * 40
        self.off_branch = "6" * 40
        self.tree = "7" * 40
        self.wf_blob = "8" * 40
        ci_text = (SCRIPTS_DIR / '../workflows/ci.yml').read_text()
        ci_raw = ci_text.encode()
        self.ci_blob = hashlib.sha1(b'blob ' + str(len(ci_raw)).encode() + b'\0' + ci_raw).hexdigest()

        self.span_to_target = [self.before_hist, self.hist, self.second_hist, self.corr, self.target]
        self.span_to_head = [*self.span_to_target, self.post_merge, self.head]
        self.main_newest_first = list(reversed([self.prod, *self.span_to_head]))

        self.git_values = {
            ("cat-file", "blob", self.ci_blob): ci_text,
            ("rev-parse", self.head): self.head,
            ("rev-parse", self.target): self.target,
            ("rev-parse", self.corr): self.corr,
            ("rev-parse", self.off_branch): self.off_branch,
            ("rev-parse", self.post_merge): self.post_merge,
            ("rev-parse", "HEAD"): self.head,
            ("rev-list", "--first-parent", "origin/main"): "\n".join(self.main_newest_first),
            ("rev-list", "--first-parent", "--reverse", f"{self.prod}..{self.head}"): "\n".join(self.span_to_head),
            ("rev-list", "--first-parent", "--reverse", f"{self.prod}..{self.target}"): "\n".join(self.span_to_target),
            ("rev-list", "--first-parent", "--reverse", f"{self.prod}..{self.corr}"): "\n".join(
                [self.before_hist, self.hist, self.second_hist, self.corr]
            ),
            ("rev-parse", self.target + "^{tree}"): self.tree,
            ("rev-parse", self.target + ":" + verification.WORKFLOW): self.wf_blob,
            ("rev-parse", self.target + ":.github/workflows/ci.yml"): self.ci_blob,
            ("diff", "--name-only", "--no-renames", "-z", f"{self.prod}..{self.target}"): "",
            ("show", f"{self.prod}:vendoo-studio/VERSION"): "0.1.1011",
        }
        # A two-failure incident shaped like .github/recovery/incident-2617.json.
        self.manifest_blob = "9" * 40
        self.changed_path = "anteroom/server/tests/test_fixed.py"
        self.required_nodeid = "server/tests/test_fixed.py::test_fixed"
        self.browser_cases = [
            {"cause": "B", "project": "desktop", "file": "anteroom/e2e/fixed.e2e.ts", "title": "fixed case"},
            {"cause": "B", "project": "phone-webkit", "file": "anteroom/e2e/fixed.e2e.ts", "title": "fixed case"},
        ]
        cause = {"summary": "s", "fingerprints": ["f"], "correction": "c"}
        self.failure_records = [
            {"sha": self.hist, "pull_request": 1, "run_id": 501, "attempt": 1, "conclusion": "failure",
             "causes": ["A", "D"], "jobs": [{"id": 5011, "name": "Studio backend Postgres (2/2)", "conclusion": "failure"},
                                             {"id": 5012, "name": "CI", "conclusion": "failure"}]},
            {"sha": self.second_hist, "pull_request": 2, "run_id": 502, "attempt": 1, "conclusion": "failure",
             "causes": ["B", "C"], "jobs": [{"id": 5021, "name": "Studio code health", "conclusion": "failure"},
                                             {"id": 5022, "name": "CI", "conclusion": "failure"}]},
        ]
        self.manifest = {
            "schema": 1, "incident": "test", "repository": self.repo, "production_base": self.prod,
            "final_correction": self.corr,
            "corrections": [{"cause": "A", "sha": self.corr, "pull_request": 3}],
            "causes": {name: dict(cause) for name in verification.INCIDENT_CAUSES},
            "failures": self.failure_records,
            "changed_files": [{"path": self.changed_path, "kind": "test", "cause": "A", "red_sha": self.hist,
                               "red_blob": "a" * 40, "corrected_blob": "b" * 40,
                               "statement": "Assertion replaced."}],
            "required_pytest": [{"cause": "A", "database": db, "nodeid": self.required_nodeid}
                                for db in ("sqlite", "postgres")],
            "required_browser": self.browser_cases,
            "supplemental_browser": [],
            "not_evidenced": ["The earlier assertion has not passed on any commit."],
        }
        self._publish_manifest()
        self.git_values.update({
            ("rev-parse", f"{self.target}:{verification.INCIDENT_MANIFEST}"): self.manifest_blob,
            ("rev-parse", f"{self.hist}:{self.changed_path}"): "a" * 40,
            ("rev-parse", f"{self.corr}:{self.changed_path}"): "b" * 40,
            ("rev-parse", f"{self.target}:{self.changed_path}"): "b" * 40,
        })
        self.failure_jobs = {
            record["run_id"]: [
                *({**job, "run_id": record["run_id"], "status": "completed"} for job in record["jobs"]),
                {"id": record["run_id"] * 10 + 9, "run_id": record["run_id"], "name": "Repo checks",
                 "status": "completed", "conclusion": "success"},
            ]
            for record in self.failure_records
        }
        self.failure_runs = {
            record["sha"]: {"id": record["run_id"], "run_attempt": 1, "head_sha": record["sha"], "head_branch": "main",
                            "event": "push", "status": "completed", "conclusion": "failure"}
            for record in self.failure_records
        }

        self.run = {
            "id": 42,
            "workflow_id": 20,
            "head_sha": self.target,
            "head_branch": "main",
            "repository": {"id": 10, "full_name": self.repo},
            "head_repository": {"id": 10},
            "run_attempt": 1,
            "event": "workflow_dispatch",
            "path": verification.WORKFLOW,
            "status": "completed",
            "conclusion": "success",
        }
        self.source = verification.build_source(self.fake_git, self.target, self.prod, self.repo, "42", "1")
        self.jobs = [
            {"id": i, "run_id": 42, "name": name, "status": "completed", "conclusion": "success"}
            for i, name in enumerate(
                ["prepare", *["checks / " + n for n in sorted(verification.CHECKS)], "evidence"], 1
            )
        ]
        ids = [
            verification.digest(self.required_nodeid),
            verification.digest("other-test"),
            verification.digest("third-test"),
            verification.digest("fourth-test"),
        ]
        self.inventories = [
            {
                **{k: self.source[k] for k in ("target", "tree", "run_id", "attempt")},
                "database": db,
                "group": group,
                "expected": ids,
                "selected": [ids[group - 1]],
                "passed": [ids[group - 1]],
                "skipped": [],
            }
            for db in ("sqlite", "postgres")
            for group in (1, 2, 3, 4)
        ]
        reg_case_id = verification.digest("pw-fixed-case")
        full_browser = [
            {"id": verification.digest("d-1"), "project": "desktop", "file": verification.digest("fixed"), "expected": "passed"},
            {"id": verification.digest("p-1"), "project": "phone", "file": verification.digest("fixed"), "expected": "passed"},
            {"id": reg_case_id, "project": "phone-webkit", "file": verification.digest("fixed"), "expected": "passed"},
        ]
        self.browser_inventory = {
            "schema": 2,
            "target": self.target,
            "tree": self.tree,
            "ci_blob": self.ci_blob,
            "run_id": "42",
            "attempt": "1",
            "regressions": [
                {"key_sha256": verification.browser_key(self.browser_cases[0]), "project": "desktop",
                 "case_id": full_browser[0]["id"]},
                {"key_sha256": verification.browser_key(self.browser_cases[1]), "project": "phone-webkit",
                 "case_id": reg_case_id},
            ],
            "full": full_browser,
            "cases": [
                {**full_browser[0], "shard": 1, "attempts": [{"status": "passed", "duration": 10, "retry": 0}]},
                {**full_browser[1], "shard": 1, "attempts": [{"status": "passed", "duration": 11, "retry": 0}]},
                {**full_browser[2], "shard": 2, "attempts": [{"status": "passed", "duration": 15, "retry": 0}]},
            ],
        }
        self.receipt = {
            **self.source,
            "jobs": verification.validate_jobs(self.jobs, self.ci_blob, self.fake_git),
            "backend_inventory": verification.validate_inventory(self.inventories, self.source),
            "browser_inventory": verification.validate_browser_inventory(self.browser_inventory, self.source),
            "failure_runs": verification.observe_failures(self.fake_fetch, self.source["failures"]),
            "scope": "all Linux CI components; native validation remains separate",
            "native_validation": "not performed; separate native impact assessment and pinned receipts required",
        }
        self.artifacts = []
        self.downloads = {}
        self._add_artifact(100, "verification-receipt-42-1", "verification-receipt.json", self.receipt)
        self._add_artifact(101, "verification-source-42-1", "verification-source.json", self.source)
        for idx, inv in enumerate(self.inventories, 102):
            self._add_artifact(
                idx,
                f"verification-inventory-{inv['database']}-{inv['group']}-42-1",
                f"inventory-{inv['database']}-{inv['group']}.json",
                inv,
            )
        self._add_artifact(102 + len(self.inventories), "verification-browser-42-1", "verification-browser.json", self.browser_inventory)
        self.pin = recovery.EvidencePin(
            repository=self.repo,
            repository_id=10,
            workflow_id=20,
            target=self.target,
            tree=self.tree,
            production_base=self.prod,
            historical_failure=self.hist,
            correcting_merge=self.corr,
            workflow_blob=self.wf_blob,
            ci_blob=self.ci_blob,
            run_id=42,
            attempt=1,
            receipt_artifact_id=100,
            receipt_digest=self.artifacts[0]["digest"],
            incident_blob=self.manifest_blob,
        )

    def _publish_manifest(self) -> None:
        self.git_values[("cat-file", "blob", self.manifest_blob)] = json.dumps(self.manifest)

    def _add_artifact(self, ident: int, name: str, filename: str, payload: dict) -> None:
        raw = _archive(filename, payload)
        self.downloads[ident] = raw
        self.artifacts.append(
            {
                "id": ident,
                "name": name,
                "expired": False,
                "size_in_bytes": len(raw),
                "digest": "sha256:" + hashlib.sha256(raw).hexdigest(),
                "workflow_run": {
                    "id": 42,
                    "repository_id": 10,
                    "head_repository_id": 10,
                    "head_sha": self.target,
                    "head_branch": "main",
                },
            }
        )

    def fake_git(self, *args: str) -> str:
        if args[0] == "merge-base":
            return ""
        return self.git_values[args]

    def fake_fetch(self, path: str):
        if path in ("actions/runs/42", "actions/runs/42/attempts/1"):
            return copy.deepcopy(self.run)
        if path.startswith("actions/runs/42/attempts/1/jobs?"):
            return {"total_count": len(self.jobs), "jobs": copy.deepcopy(self.jobs)}
        if path.startswith("actions/runs/42/artifacts?"):
            return {"total_count": len(self.artifacts), "artifacts": copy.deepcopy(self.artifacts)}
        for sha, run in self.failure_runs.items():
            if path == f"actions/workflows/ci.yml/runs?head_sha={sha}&event=push&per_page=100":
                runs = run if isinstance(run, list) else [run]
                return {"total_count": len(runs), "workflow_runs": copy.deepcopy(runs)}
        for run_id, jobs in self.failure_jobs.items():
            if path.startswith(f"actions/runs/{run_id}/attempts/"):
                return {"total_count": len(jobs), "jobs": copy.deepcopy(jobs)}
        raise AssertionError(f"Unexpected API path: {path}")

    def test_committed_pin_matches_exact_documented_receipt(self):
        pin = self.gate.HISTORICAL_RECOVERY_CHECKPOINT
        self.assertIsNotNone(pin)
        assert pin is not None
        self.assertEqual(pin.repository, "btxbtwn/anteroom")
        self.assertEqual(pin.repository_id, 1183824317)
        self.assertEqual(pin.workflow_id, 422931456)
        self.assertEqual(pin.target, "3cd0f188aa6d0511f08fc3aedc86b4885a71183d")
        self.assertEqual(pin.tree, "c93efcfca5e95377c4ecd5a29b613e1f59237690")
        self.assertEqual(pin.production_base, "3804f48e9da24fbcb6c5473b257a5287285359db")
        self.assertEqual(pin.historical_failure, verification.HISTORICAL)
        self.assertEqual(pin.correcting_merge, verification.CORRECTED)
        self.assertEqual(pin.workflow_blob, "cc4a53b95a23bc4f02e3e1cb1c50ea672679ae94")
        self.assertEqual(pin.ci_blob, "c8069b6d59d93c78ad7a6e1bbcf695ae4be7fb4a")
        self.assertEqual(pin.run_id, 46705397635)
        self.assertEqual(pin.attempt, 1)
        self.assertEqual(pin.receipt_artifact_id, 15519472549)
        self.assertEqual(
            pin.receipt_digest,
            "sha256:3f30949c5fd9d7e8bbcf354682ca7d25ecb7f74d40b98ec475033e353c1ab3e4",
        )
        # An incident pin: bound to the reviewed manifest, never to a single browser test.
        self.assertEqual(pin.incident_blob, "f0c9c4369f3c34754b2045ccac0df4104b009780")
        self.assertIsNone(pin.browser_regression_blob)
        manifest_raw = (SCRIPTS_DIR.parent / "recovery" / "incident-2617.json").read_bytes()
        self.assertEqual(
            hashlib.sha1(b"blob " + str(len(manifest_raw)).encode() + b"\0" + manifest_raw).hexdigest(),
            pin.incident_blob,
        )
        self.assertEqual(json.loads(manifest_raw)["production_base"], pin.production_base)
        # The pin alone supersedes nothing: wrong repository, wrong recorded
        # production commit or a commit outside the sixteen is refused before
        # any receipt is read.
        for repo, production, failed in (
            ("other/project", pin.production_base, verification.HISTORICAL),
            (pin.repository, None, verification.HISTORICAL),
            (pin.repository, pin.target, verification.HISTORICAL),
            (pin.repository, pin.production_base, pin.target),
            (pin.repository, pin.production_base, pin.correcting_merge),
        ):
            eligible, _ = self.gate.checkpoint_eligible(repo, pin.target, production, failed, pin=pin)
            self.assertFalse(eligible)

    def test_committed_incident_matches_its_manifest(self):
        manifest = verification.validate_incident(
            json.loads((SCRIPTS_DIR.parent / "recovery" / "incident-2617.json").read_text(encoding="utf-8"))
        )
        shas = [failure["sha"] for failure in manifest["failures"]]
        self.assertEqual(len(shas), 16)
        self.assertEqual(self.committed_failures, frozenset(shas))
        self.assertEqual(self.committed_correction, manifest["final_correction"])
        self.assertEqual(verification.HISTORICAL, shas[0])
        self.assertEqual(verification.HISTORICAL, "0818154ea8329f0ab3569de1db5cb4f9b40f0e41")
        self.assertEqual(verification.CORRECTED, manifest["final_correction"])
        self.assertEqual(verification.CORRECTED, "82e9e90fe094a9686b028e2a98d1e44fa62dd22d")
        self.assertEqual(manifest["production_base"], "3804f48e" + manifest["production_base"][8:])
        self.assertEqual(
            self.gate.HISTORICAL_BASE_IMAGE_DIGEST,
            "sha256:c91731ce811ff476e0a52552dad4b532ba3141be592e2665120a4eaad8c5d381",
        )
        self.assertEqual(self.gate.HISTORICAL_BASE_DB_REVISION, "d2a6c81f3e57")
        self.assertEqual(self.gate.HISTORICAL_BASE_FLY_APP, "peaceful-meadowstone-6944")
        # With no pin, every recorded failure is refused, whatever else is true.
        for sha in shas:
            eligible, reason = self.gate.checkpoint_eligible(
                "btxbtwn/anteroom", sha, manifest["production_base"], sha, pin=None
            )
            self.assertFalse(eligible)
            self.assertEqual(reason, "No recovery checkpoint is configured.")

    def test_old_schema1_or_prior_incident_receipt_cannot_be_reused(self):
        old_pair_pin = replace(
            self.pin,
            historical_failure="99c3b7003d1d79cfc20cea283bebde7e54572081",
            correcting_merge="afc3c2dbde647b59203c0b761c8c0dfb2b697264",
            incident_blob=None,
        )
        spent_schema2_pin = replace(
            self.pin, incident_blob=None, browser_regression_blob=verification.BROWSER_REGRESSION_BLOB
        )
        for bad_pin, cheaply_refused in (
            (old_pair_pin, True),
            (spent_schema2_pin, True),
            (replace(self.pin, incident_blob=None), True),
            # A manifest other than the one Git holds at the target is caught by the full check.
            (replace(self.pin, incident_blob="f" * 40), False),
        ):
            with self.subTest(bad_pin=bad_pin):
                eligible, _ = self.gate.checkpoint_eligible(
                    self.repo, self.head, self.prod, self.hist, pin=bad_pin, git_fn=self.fake_git
                )
                self.assertEqual(eligible, not cheaply_refused)
                with self.assertRaises(ValueError):
                    self.gate.verify_historical_checkpoint(
                        self.repo,
                        self.head,
                        self.prod,
                        self.hist,
                        pin=bad_pin,
                        health_url="https://myanteroom.com/api/health",
                        fetch=self.fake_fetch,
                        download=self.downloads.__getitem__,
                        git_fn=self.fake_git,
                        live_version_fn=lambda _: "0.1.1011",
                    )

        # A skipped or retried corrected browser case must also fail closed end-to-end.
        for mutation in (
            {"expected": "skipped", "attempts": [{"status": "skipped", "duration": 0, "retry": 0}]},
            {
                "expected": "passed",
                "attempts": [
                    {"status": "failed", "duration": 10, "retry": 0},
                    {"status": "passed", "duration": 15, "retry": 1},
                ],
            },
        ):
            mutated = copy.deepcopy(self.browser_inventory)
            mutated["cases"][2].update(mutation)
            raw = _archive("verification-browser.json", mutated)
            browser_art = self.artifacts[-1]
            self.downloads[browser_art["id"]] = raw
            browser_art["size_in_bytes"] = len(raw)
            browser_art["digest"] = "sha256:" + hashlib.sha256(raw).hexdigest()
            with self.subTest(mutation=mutation), self.assertRaisesRegex(ValueError, "first attempt"):
                self.gate.verify_historical_checkpoint(
                    self.repo,
                    self.head,
                    self.prod,
                    self.hist,
                    pin=self.pin,
                    health_url="https://myanteroom.com/api/health",
                    fetch=self.fake_fetch,
                    download=self.downloads.__getitem__,
                    git_fn=self.fake_git,
                    live_version_fn=lambda _: "0.1.1011",
                )

    def test_valid_checkpoint_passes_when_base_live_version_and_receipt_match(self):
        report = self.gate.verify_historical_checkpoint(
            self.repo,
            self.head,
            self.prod,
            self.hist,
            pin=self.pin,
            health_url="https://myanteroom.com/api/health",
            fetch=self.fake_fetch,
            download=self.downloads.__getitem__,
            git_fn=self.fake_git,
            live_version_fn=lambda url: "0.1.1011",
        )
        self.assertEqual(report["target"], self.target)
        self.assertEqual(report["production_base"], self.prod)
        self.assertEqual(report["live_base_version"], "0.1.1011")

    def _verify(self, failed_sha=None, pin=None):
        return self.gate.verify_historical_checkpoint(
            self.repo, self.head, self.prod, failed_sha or self.hist, pin=pin or self.pin,
            health_url="https://myanteroom.com/api/health",
            fetch=self.fake_fetch, download=self.downloads.__getitem__,
            git_fn=self.fake_git, live_version_fn=lambda _: "0.1.1011",
        )

    def test_incident_receipt_covers_every_failure_and_says_what_it_does_not_show(self):
        for failed in (self.hist, self.second_hist):
            report = self._verify(failed)
            self.assertEqual(report["incident_failures"], [self.hist, self.second_hist])
            self.assertEqual([run["run_id"] for run in report["failure_runs"]], [501, 502])
            self.assertEqual(report["not_evidenced"], ["The earlier assertion has not passed on any commit."])
            self.assertEqual(report["changed_files"][0]["statement"], "Assertion replaced.")
            self.assertEqual({case["project"] for case in report["browser_inventory"]["regressions"]},
                             {"desktop", "phone-webkit"})
            self.assertFalse(report["deployment_authorized"])

    def test_incident_receipt_fails_closed_when_a_failed_commit_or_corrected_file_changed(self):
        # A failed commit's CI was re-run after the receipt was reviewed.
        self.failure_runs[self.second_hist]["run_attempt"] = 2
        with self.assertRaisesRegex(ValueError, "no longer the recorded failed run"):
            self._verify()
        self.failure_runs[self.second_hist]["run_attempt"] = 1
        # A re-run that turned it green is not accepted through the receipt either.
        self.failure_runs[self.hist]["conclusion"] = "success"
        with self.assertRaises(ValueError):
            self._verify()
        self.failure_runs[self.hist]["conclusion"] = "failure"
        # A different set of failed jobs than the reviewed one.
        self.failure_jobs[501][-1]["conclusion"] = "failure"
        with self.assertRaisesRegex(ValueError, "differ from the recorded ones"):
            self._verify()
        self.failure_jobs[501][-1]["conclusion"] = "success"
        # The corrected test file at the verified target is not the reviewed one.
        key = ("rev-parse", f"{self.target}:{self.changed_path}")
        self.git_values[key] = "c" * 40
        with self.assertRaisesRegex(ValueError, "reviewed corrected file"):
            self._verify()
        self.git_values[key] = "b" * 40
        # The manifest in Git no longer lists the same failures as the receipt.
        self.manifest["not_evidenced"] = ["Reworded after review."]
        self._publish_manifest()
        with self.assertRaisesRegex(ValueError, "Source artifact does not match"):
            self._verify()
        self.manifest["not_evidenced"] = ["The earlier assertion has not passed on any commit."]
        self._publish_manifest()
        self._verify()

    def test_incident_receipt_must_be_about_exactly_the_gates_failures(self):
        # The gate lists a failure the verified incident does not: nothing is superseded.
        with patch.object(self.gate, "HISTORICAL_RECOVERY_FAILURES", frozenset({self.hist})):
            with self.assertRaisesRegex(ValueError, "did not match the pinned checkpoint"):
                self._verify()
        with patch.object(self.gate, "HISTORICAL_RECOVERY_FAILURES",
                          frozenset({self.hist, self.second_hist, self.before_hist})):
            with self.assertRaises(ValueError):
                self._verify()
        # A commit outside the incident is never eligible, even with a valid receipt.
        for other in (self.before_hist, self.post_merge):
            eligible, reason = self.gate.checkpoint_eligible(
                self.repo, self.head, self.prod, other, pin=self.pin, git_fn=self.fake_git
            )
            self.assertFalse(eligible)
            self.assertIn("outside the diagnosed historical failures", reason)

    def test_wrong_sha_and_ancestry_mutations_fail_closed(self):
        # Cannot apply receipt to a different target SHA (e.g. post_merge or head).
        bad_pin = replace(self.pin, target=self.post_merge)
        with self.assertRaises(ValueError):
            self.gate.verify_historical_checkpoint(
                self.repo, self.head, self.prod, self.hist, pin=bad_pin,
                health_url="https://myanteroom.com/api/health",
                fetch=self.fake_fetch, download=self.downloads.__getitem__,
                git_fn=self.fake_git, live_version_fn=lambda _: "0.1.1011",
            )
        # Cannot deploy a head earlier than the verified checkpoint.
        with self.assertRaises(ValueError):
            self.gate.verify_historical_checkpoint(
                self.repo, self.corr, self.prod, self.hist, pin=self.pin,
                health_url="https://myanteroom.com/api/health",
                fetch=self.fake_fetch, download=self.downloads.__getitem__,
                git_fn=self.fake_git, live_version_fn=lambda _: "0.1.1011",
            )
        # Cannot deploy an off-main commit.
        with self.assertRaises(ValueError):
            self.gate.verify_historical_checkpoint(
                self.repo, self.off_branch, self.prod, self.hist, pin=self.pin,
                health_url="https://myanteroom.com/api/health",
                fetch=self.fake_fetch, download=self.downloads.__getitem__,
                git_fn=self.fake_git, live_version_fn=lambda _: "0.1.1011",
            )
        # Cannot supersede any other failed commit (before or after checkpoint).
        for other_sha in (self.before_hist, self.corr, self.post_merge):
            with self.subTest(other_sha=other_sha), self.assertRaises(ValueError):
                self.gate.verify_historical_checkpoint(
                    self.repo, self.head, self.prod, other_sha, pin=self.pin,
                    health_url="https://myanteroom.com/api/health",
                    fetch=self.fake_fetch, download=self.downloads.__getitem__,
                    git_fn=self.fake_git, live_version_fn=lambda _: "0.1.1011",
                )
        # Wrong repository fails closed.
        with self.assertRaises(ValueError):
            self.gate.verify_historical_checkpoint(
                "other/project", self.head, self.prod, self.hist, pin=self.pin,
                health_url="https://myanteroom.com/api/health",
                fetch=self.fake_fetch, download=self.downloads.__getitem__,
                git_fn=self.fake_git, live_version_fn=lambda _: "0.1.1011",
            )
        # Missing recorded production commit fails closed.
        eligible, _ = self.gate.checkpoint_eligible(
            self.repo, self.head, None, self.hist, pin=self.pin, git_fn=self.fake_git
        )
        self.assertFalse(eligible)

    def test_allowlisted_failures_must_all_precede_the_correction(self):
        with patch.object(self.gate, "HISTORICAL_RECOVERY_FAILURES", {self.hist, self.post_merge}):
            eligible, reason = self.gate.checkpoint_eligible(
                self.repo, self.head, self.prod, self.hist, pin=self.pin, git_fn=self.fake_git
            )
        self.assertFalse(eligible)
        self.assertIn("must precede the correcting merge", reason)

    def test_stale_evidence_and_live_version_drift_fail_closed(self):
        # Expired receipt artifact fails closed.
        self.artifacts[0]["expired"] = True
        with self.assertRaises(ValueError):
            self.gate.verify_historical_checkpoint(
                self.repo, self.head, self.prod, self.hist, pin=self.pin,
                health_url="https://myanteroom.com/api/health",
                fetch=self.fake_fetch, download=self.downloads.__getitem__,
                git_fn=self.fake_git, live_version_fn=lambda _: "0.1.1011",
            )
        self.artifacts[0]["expired"] = False

        # Newer attempt on verification run fails closed.
        self.run["run_attempt"] = 2
        with self.assertRaises(ValueError):
            self.gate.verify_historical_checkpoint(
                self.repo, self.head, self.prod, self.hist, pin=self.pin,
                health_url="https://myanteroom.com/api/health",
                fetch=self.fake_fetch, download=self.downloads.__getitem__,
                git_fn=self.fake_git, live_version_fn=lambda _: "0.1.1011",
            )
        self.run["run_attempt"] = 1

        # Live production version drift (e.g. partial prior rollout) fails closed.
        with self.assertRaisesRegex(ValueError, "Live production version"):
            self.gate.verify_historical_checkpoint(
                self.repo, self.head, self.prod, self.hist, pin=self.pin,
                health_url="https://myanteroom.com/api/health",
                fetch=self.fake_fetch, download=self.downloads.__getitem__,
                git_fn=self.fake_git, live_version_fn=lambda _: "0.1.1048",
            )

        # Recorded production already advanced past pinned base fails closed.
        with self.assertRaises(ValueError):
            self.gate.verify_historical_checkpoint(
                self.repo, self.head, self.target, self.hist, pin=self.pin,
                health_url="https://myanteroom.com/api/health",
                fetch=self.fake_fetch, download=self.downloads.__getitem__,
                git_fn=self.fake_git, live_version_fn=lambda _: "0.1.1011",
            )

    def test_live_health_version_validation(self):
        for bad_url in ("", "http://myanteroom.com/api/health", "file:///etc/passwd"):
            with self.subTest(bad_url=bad_url), self.assertRaises(ValueError):
                self.gate.live_health_version(bad_url)

        ok_body = json.dumps({"status": "ok", "service": "anteroom-hosted", "version": "0.1.1011"}).encode()
        with patch.object(self.gate.urllib.request, "urlopen", return_value=FakeHealthResponse(ok_body)):
            self.assertEqual(self.gate.live_health_version("https://myanteroom.com/api/health"), "0.1.1011")

        # Network/HTTP errors fail closed.
        for exc in (
            self.gate.urllib.error.HTTPError("https://myanteroom.com/api/health", 503, "Unavailable", {}, None),
            self.gate.http.client.IncompleteRead(b"partial"),
        ):
            with (
                self.subTest(exc=type(exc).__name__),
                patch.object(self.gate.urllib.request, "urlopen", side_effect=exc),
                self.assertRaises(ValueError),
            ):
                self.gate.live_health_version("https://myanteroom.com/api/health")

        # Redirect to another host or http fails closed.
        for bad_dest in ("http://myanteroom.com/api/health", "https://evil.example/api/health"):
            with (
                self.subTest(bad_dest=bad_dest),
                patch.object(
                    self.gate.urllib.request, "urlopen",
                    return_value=FakeHealthResponse(ok_body, url=bad_dest),
                ),
                self.assertRaises(ValueError),
            ):
                self.gate.live_health_version("https://myanteroom.com/api/health")

        # Degraded status, wrong service, missing version, non-JSON, or oversized payload fails closed.
        bad_bodies = [
            b"not-json",
            json.dumps({"status": "degraded", "service": "anteroom-hosted", "version": "0.1.1011"}).encode(),
            json.dumps({"status": "ok", "service": "other", "version": "0.1.1011"}).encode(),
            json.dumps({"status": "ok", "service": "anteroom-hosted", "version": ""}).encode(),
            b" " * (self.gate.MAX_HEALTH_BYTES + 1),
        ]
        for body in bad_bodies:
            with (
                patch.object(self.gate.urllib.request, "urlopen", return_value=FakeHealthResponse(body)),
                self.assertRaises(ValueError),
            ):
                self.gate.live_health_version("https://myanteroom.com/api/health")

    def test_main_waits_for_post_checkpoint_commits_before_verifying_and_rejects_post_failure(self):
        verify_calls = []
        poll_count = {"post": 0}

        def fake_ci_state(repo, sha):
            if sha in (self.hist, self.second_hist):
                return ("completed", "failure")
            if sha == self.post_merge:
                poll_count["post"] += 1
                return ("in_progress", "") if poll_count["post"] == 1 else ("completed", "success")
            return ("completed", "success")

        def fake_verify(repo, head, prod, failed_sha, **kwargs):
            # Must only run after post_merge finished succeeding.
            self.assertEqual(poll_count["post"], 2)
            verify_calls.append((repo, head, prod, failed_sha))
            return {
                "target": self.target,
                "production_base": self.prod,
                "run_id": 42,
                "attempt": 1,
                "receipt_artifact_id": 100,
                "incident_failures": [self.hist, self.second_hist],
                "live_base_version": "0.1.1011",
            }

        with (
            patch.object(self.gate, "HISTORICAL_RECOVERY_CHECKPOINT", self.pin),
            patch.object(self.gate, "git", side_effect=self.fake_git),
            patch.object(self.gate, "_read_git", side_effect=self.fake_git),
            patch.object(self.gate, "production_commit", return_value=self.prod),
            patch.object(
                self.gate, "commits_to_check",
                return_value=([self.before_hist, self.hist, self.second_hist, self.corr, self.post_merge], "span"),
            ),
            patch.object(self.gate, "ci_state", side_effect=fake_ci_state),
            patch.object(self.gate, "verify_historical_checkpoint", side_effect=fake_verify),
            patch.object(self.gate.time, "sleep", return_value=None),
            patch.object(
                sys, "argv",
                ["gate", "--repo", self.repo, "--head", self.head, "--timeout", "60", "--interval", "0",
                 "--health-url", "https://myanteroom.com/api/health"],
            ),
        ):
            self.assertEqual(self.gate.main(), 0)
        self.assertEqual(verify_calls, [(self.repo, self.head, self.prod, self.hist)])

        # A failure on a commit AFTER the checkpoint must fail closed without invoking recovery verification.
        verify_calls.clear()
        with (
            patch.object(self.gate, "HISTORICAL_RECOVERY_CHECKPOINT", self.pin),
            patch.object(self.gate, "git", side_effect=self.fake_git),
            patch.object(self.gate, "_read_git", side_effect=self.fake_git),
            patch.object(self.gate, "production_commit", return_value=self.prod),
            patch.object(
                self.gate, "commits_to_check",
                return_value=([self.before_hist, self.hist, self.corr, self.post_merge], "span"),
            ),
            patch.object(
                self.gate, "ci_state",
                side_effect=lambda r, s: ("completed", "failure") if s in (self.hist, self.post_merge) else ("completed", "success"),
            ),
            patch.object(self.gate, "verify_historical_checkpoint", side_effect=fake_verify),
            patch.object(sys, "argv", ["gate", "--repo", self.repo, "--head", self.head, "--timeout", "0"]),
        ):
            self.assertEqual(self.gate.main(), 1)
        self.assertEqual(verify_calls, [])

    def test_concurrent_or_repeated_attempt_cannot_reuse_checkpoint_after_production_advances(self):
        # Scenario 1: production advances while waiting for another commit's CI -> fails closed.
        prod_reads = iter([self.prod, self.head])
        with (
            patch.object(self.gate, "HISTORICAL_RECOVERY_CHECKPOINT", self.pin),
            patch.object(self.gate, "git", side_effect=self.fake_git),
            patch.object(self.gate, "_read_git", side_effect=self.fake_git),
            patch.object(self.gate, "production_commit", side_effect=lambda _: next(prod_reads)),
            patch.object(
                self.gate, "commits_to_check",
                return_value=([self.hist, self.corr, self.post_merge], "span"),
            ),
            patch.object(
                self.gate, "ci_state",
                side_effect=lambda r, s: ("completed", "failure") if s == self.hist else ("completed", "success"),
            ),
            patch.object(
                self.gate, "verify_historical_checkpoint",
                side_effect=AssertionError("Must fail before verifying when recorded production moved"),
            ),
            patch.object(sys, "argv", ["gate", "--repo", self.repo, "--head", self.head, "--timeout", "0"]),
        ):
            self.assertEqual(self.gate.main(), 1)

        # Scenario 2: after Attempt 1 deploys and advances production_commit() to head,
        # Attempt 2 runs the ordinary deployment path with zero checkpoint calls.
        new_commit = "a" * 40
        with (
            patch.object(self.gate, "HISTORICAL_RECOVERY_CHECKPOINT", self.pin),
            patch.object(self.gate, "git", side_effect=lambda *a: new_commit if a == ("rev-parse", new_commit) else self.fake_git(*a)),
            patch.object(self.gate, "production_commit", return_value=self.head),
            patch.object(self.gate, "commits_to_check", return_value=([new_commit], "ordinary span")),
            patch.object(self.gate, "ci_state", return_value=("completed", "success")),
            patch.object(
                self.gate, "verify_historical_checkpoint",
                side_effect=AssertionError("Ordinary deploy must never invoke recovery checkpoint"),
            ),
            patch.object(
                self.gate, "live_health_version",
                side_effect=AssertionError("Ordinary deploy must never probe live health"),
            ),
            patch.object(sys, "argv", ["gate", "--repo", self.repo, "--head", new_commit, "--timeout", "0"]),
        ):
            self.assertEqual(self.gate.main(), 0)

        # Scenario 3: cancelled conclusion on historical SHA is rejected immediately.
        with (
            patch.object(self.gate, "HISTORICAL_RECOVERY_CHECKPOINT", self.pin),
            patch.object(self.gate, "git", side_effect=self.fake_git),
            patch.object(self.gate, "_read_git", side_effect=self.fake_git),
            patch.object(self.gate, "production_commit", return_value=self.prod),
            patch.object(self.gate, "commits_to_check", return_value=([self.hist, self.corr], "span")),
            patch.object(
                self.gate, "ci_state",
                side_effect=lambda r, s: ("completed", "cancelled") if s == self.hist else ("completed", "success"),
            ),
            patch.object(
                self.gate, "verify_historical_checkpoint",
                side_effect=AssertionError("Cancelled historical CI must not defer to recovery"),
            ),
            patch.object(sys, "argv", ["gate", "--repo", self.repo, "--head", self.head, "--timeout", "0"]),
        ):
            self.assertEqual(self.gate.main(), 1)

    def _base_machines(self, *, label=None, digest=None, include_worker=True, worker_state="started", worker_label=None, worker_digest=None):
        base_label = label or f"v0.1.1011-{self.prod[:8]}"
        base_digest = digest or self.gate.HISTORICAL_BASE_IMAGE_DIGEST
        machines = [
            {
                "id": "web-1",
                "state": "started",
                "image_ref": {"tag": base_label, "digest": base_digest},
                "config": {"metadata": {"fly_process_group": "app"}},
            }
        ]
        if include_worker:
            machines.append(
                {
                    "id": "worker-1",
                    "state": worker_state,
                    "image_ref": {"tag": worker_label or base_label, "digest": worker_digest or base_digest},
                    "config": {"metadata": {"fly_process_group": "worker"}},
                }
            )
        return machines

    def test_migration_success_then_rollout_failure_blocks_checkpoint_reuse(self):
        """Simulate Attempt 1 migrating DB then failing before moving web or recording Deployed commit."""
        base_revision = self.gate.HISTORICAL_BASE_DB_REVISION
        live_state = {
            "recorded_production": self.prod,
            "health_version": "0.1.1011",
            "machines": self._base_machines(),
            "db_revision": base_revision,
        }
        effects = []

        orig_verify = self.gate.verify_historical_checkpoint

        def run_recovery_attempt():
            # Step 1: Wait gate verifies receipt and sets recovery_checkpoint=true.
            with tempfile.TemporaryDirectory() as tmp:
                gh_out = Path(tmp) / "github_output"
                with (
                    patch.dict(os.environ, {"GITHUB_OUTPUT": str(gh_out)}),
                    patch.object(self.gate, "HISTORICAL_RECOVERY_CHECKPOINT", self.pin),
                    patch.object(self.gate, "git", side_effect=self.fake_git),
                    patch.object(self.gate, "_read_git", side_effect=self.fake_git),
                    patch.object(self.gate, "production_commit", side_effect=lambda _: live_state["recorded_production"]),
                    patch.object(
                        self.gate, "commits_to_check",
                        return_value=([self.before_hist, self.hist, self.corr, self.post_merge], "span"),
                    ),
                    patch.object(
                        self.gate, "ci_state",
                        side_effect=lambda r, s: ("completed", "failure") if s == self.hist else ("completed", "success"),
                    ),
                    patch.object(
                        self.gate, "verify_historical_checkpoint",
                        side_effect=lambda *a, **kw: orig_verify(
                            self.repo, self.head, live_state["recorded_production"], self.hist,
                            pin=self.pin, health_url="https://myanteroom.com/api/health",
                            fetch=self.fake_fetch, download=self.downloads.__getitem__,
                            git_fn=self.fake_git, live_version_fn=lambda _: live_state["health_version"],
                        ),
                    ),
                    patch.object(
                        sys, "argv",
                        ["gate", "--repo", self.repo, "--head", self.head, "--timeout", "0",
                         "--health-url", "https://myanteroom.com/api/health"],
                    ),
                ):
                    wait_rc = self.gate.main()
                if wait_rc != 0:
                    return wait_rc, ""
                out_text = gh_out.read_text(encoding="utf-8")
                self.assertIn("recovery_checkpoint=true\n", out_text)

            # Step 2: Pre-effect live reconciliation checks recorded SHA, health, Fly web+worker, and live DB revision.
            try:
                self.gate.reconcile_live_production_base(
                    self.repo,
                    fly_app=self.gate.HISTORICAL_BASE_FLY_APP,
                    health_url="https://myanteroom.com/api/health",
                    pin=self.pin,
                    production_fn=lambda _: live_state["recorded_production"],
                    git_fn=self.fake_git,
                    live_version_fn=lambda _: live_state["health_version"],
                    fly_machines_fn=lambda _: copy.deepcopy(live_state["machines"]),
                    db_revision_fn=lambda _: live_state["db_revision"],
                )
            except ValueError as err:
                return 1, str(err)
            effects.append("deploy-effects-started")
            return 0, ""

        # Attempt 1: untouched proven base passes both gate and pre-effect reconciliation.
        rc1, err1 = run_recovery_attempt()
        self.assertEqual((rc1, err1), (0, ""))
        self.assertEqual(effects, ["deploy-effects-started"])

        # Simulate migration succeeding (DB moves to a70c21f496e8) and Fly rollout failing before moving
        # web or recording Deployed commit: web health STILL says 0.1.1011 and recorded SHA is STILL base.
        live_state["db_revision"] = "a70c21f496e8"
        effects.clear()
        rc2, err2 = run_recovery_attempt()
        self.assertEqual(rc2, 1)
        self.assertIn("a70c21f496e8", err2)
        self.assertIn(base_revision, err2)
        self.assertEqual(effects, [], "Attempt 2 must fail closed before any build/migration/rollout effect")

        # Worker drifted to new image while web still reports 0.1.1011 and DB was reset -> still fails closed.
        live_state["db_revision"] = base_revision
        live_state["machines"] = self._base_machines(worker_label="v0.1.1048-deadbeef")
        rc3, err3 = run_recovery_attempt()
        self.assertEqual(rc3, 1)
        self.assertIn("worker Machine worker-1", err3)
        self.assertEqual(effects, [])

        # Web-only Fly Machine list (worker missing) -> fails closed.
        live_state["machines"] = self._base_machines(include_worker=False)
        rc4, err4 = run_recovery_attempt()
        self.assertEqual(rc4, 1)
        self.assertIn("required process group 'worker'", err4)
        self.assertEqual(effects, [])

        # Worker stopped or running same tag with different OCI digest -> fails closed.
        live_state["machines"] = self._base_machines(worker_state="stopped")
        rc5, err5 = run_recovery_attempt()
        self.assertEqual(rc5, 1)
        self.assertIn("stopped", err5)

        live_state["machines"] = self._base_machines(worker_digest="sha256:" + "0" * 64)
        rc6, err6 = run_recovery_attempt()
        self.assertEqual(rc6, 1)
        self.assertIn("digest", err6)

    def test_reconcile_live_base_cli_and_alembic_validation(self):
        # parse_alembic_current accepts exact single revision with or without (head).
        self.assertEqual(self.gate.parse_alembic_current("d0e4f3a92b68\n"), "d0e4f3a92b68")
        self.assertEqual(self.gate.parse_alembic_current("a70c21f496e8 (head)\n"), "a70c21f496e8")
        for bad in ("", "\n", "d0e4f3a92b68\na70c21f496e8 (head)\n", "not-a-rev\n", "d0e4f3a92b68 (branch)\n"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.gate.parse_alembic_current(bad)

        # live_alembic_revision validates Postgres URL, verify-full TLS, CA file, and alembic.ini
        # without ever leaking ANTEROOM_DATABASE_URL.
        secret_url = "postgresql://user:super-secret-password@db.example:5432/postgres"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ca_file = tmp_path / "ca.crt"
            ca_file.write_text("dummy-ca\n", encoding="utf-8")
            (tmp_path / "alembic.ini").write_text("[alembic]\n", encoding="utf-8")

            with self.assertRaises(ValueError) as ctx:
                self.gate.live_alembic_revision(tmp_path, env={"ANTEROOM_DATABASE_URL": "sqlite:///local.db"})
            self.assertNotIn("sqlite:///local.db", str(ctx.exception))

            with self.assertRaises(ValueError):
                self.gate.live_alembic_revision(
                    tmp_path,
                    env={"ANTEROOM_DATABASE_URL": secret_url, "PGSSLMODE": "require", "PGSSLROOTCERT": str(ca_file)},
                )

            with self.assertRaises(ValueError):
                self.gate.live_alembic_revision(
                    tmp_path,
                    env={"ANTEROOM_DATABASE_URL": secret_url, "PGSSLMODE": "verify-full", "PGSSLROOTCERT": str(tmp_path / "missing.crt")},
                )

            good_env = {
                "ANTEROOM_DATABASE_URL": secret_url,
                "PGSSLMODE": "verify-full",
                "PGSSLROOTCERT": str(ca_file),
            }
            # Transient pooler failure retries once and succeeds; stderr is suppressed.
            results = iter([
                subprocess.CompletedProcess(["python"], 1, stdout=""),
                subprocess.CompletedProcess(["python"], 0, stdout="d0e4f3a92b68\n"),
            ])
            with (
                patch.object(self.gate.subprocess, "run", side_effect=lambda *a, **kw: next(results)),
                patch.object(self.gate.time, "sleep", return_value=None),
            ):
                self.assertEqual(self.gate.live_alembic_revision(tmp_path, env=good_env, retries=2, retry_delay=0), "d0e4f3a92b68")

            # Persistent non-zero exit fails closed without leaking the DB URL.
            with (
                patch.object(
                    self.gate.subprocess, "run",
                    return_value=subprocess.CompletedProcess(["python"], 1, stdout=""),
                ),
                patch.object(self.gate.time, "sleep", return_value=None),
                self.assertRaises(ValueError) as err_ctx,
            ):
                self.gate.live_alembic_revision(tmp_path, env=good_env, retries=2, retry_delay=0)
            self.assertNotIn("super-secret-password", str(err_ctx.exception))

        # CLI --reconcile-live-base returns 0 on match and 1 on mismatch.
        with (
            patch.object(
                self.gate, "reconcile_live_production_base",
                return_value={
                    "production_base": self.prod,
                    "live_base_version": "0.1.1011",
                    "fly_app": self.gate.HISTORICAL_BASE_FLY_APP,
                    "fly_label": f"v0.1.1011-{self.prod[:8]}",
                    "fly_groups": {"app": 1, "worker": 1},
                    "fly_digest": self.gate.HISTORICAL_BASE_IMAGE_DIGEST,
                    "db_revision": "d0e4f3a92b68",
                },
            ),
            patch.object(
                sys, "argv",
                ["gate", "--repo", self.repo, "--reconcile-live-base", "--fly-app", self.gate.HISTORICAL_BASE_FLY_APP],
            ),
        ):
            self.assertEqual(self.gate.main(), 0)

        with (
            patch.object(self.gate, "reconcile_live_production_base", side_effect=ValueError("DB drifted")),
            patch.object(
                sys, "argv",
                ["gate", "--repo", self.repo, "--reconcile-live-base", "--fly-app", self.gate.HISTORICAL_BASE_FLY_APP],
            ),
        ):
            self.assertEqual(self.gate.main(), 1)

    def test_ordinary_deploy_writes_recovery_checkpoint_false(self):
        new_commit = "a" * 40
        with tempfile.TemporaryDirectory() as tmp:
            gh_out = Path(tmp) / "github_output"
            with (
                patch.dict(os.environ, {"GITHUB_OUTPUT": str(gh_out)}),
                patch.object(self.gate, "git", side_effect=lambda *a: new_commit if a == ("rev-parse", new_commit) else self.fake_git(*a)),
                patch.object(self.gate, "production_commit", return_value=self.head),
                patch.object(self.gate, "commits_to_check", return_value=([new_commit], "ordinary span")),
                patch.object(self.gate, "ci_state", return_value=("completed", "success")),
                patch.object(sys, "argv", ["gate", "--repo", self.repo, "--head", new_commit, "--timeout", "0"]),
            ):
                self.assertEqual(self.gate.main(), 0)
            self.assertEqual(gh_out.read_text(encoding="utf-8"), "recovery_checkpoint=false\n")

    def test_check_fly_machines_enforces_required_worker_and_app_groups(self):
        checker = self.gate._load_fly_machine_checker()
        both = self._base_machines(label="v0.1.1048-cafebabe", digest="sha256:" + "a" * 64)
        groups, wrong = checker.problems(both, "v0.1.1048-cafebabe", required_groups=("app", "worker"))
        self.assertEqual((groups, wrong), ({"app": 1, "worker": 1}, []))

        web_only = self._base_machines(label="v0.1.1048-cafebabe", include_worker=False)
        _, wrong_web_only = checker.problems(web_only, "v0.1.1048-cafebabe", required_groups=("app", "worker"))
        self.assertTrue(any("required process group 'worker'" in item for item in wrong_web_only))

        worker_only = [m for m in both if m["config"]["metadata"]["fly_process_group"] == "worker"]
        _, wrong_worker_only = checker.problems(worker_only, "v0.1.1048-cafebabe", required_groups=("app", "worker"))
        self.assertTrue(any("required process group 'app'" in item for item in wrong_worker_only))

    def test_deploy_hosted_workflow_wires_pre_effect_reconciliation_and_worker_check(self):
        workflow_text = (SCRIPTS_DIR.parent / "workflows" / "deploy-hosted.yml").read_text(encoding="utf-8")
        wait_pos = workflow_text.index("name: Wait for CI on the code being shipped")
        install_pos = workflow_text.index("name: Install the hosted server")
        reconcile_pos = workflow_text.index("name: Reconcile live production base for recovery")
        build_pos = workflow_text.index("name: Build the image")
        migrate_pos = workflow_text.index("name: Apply pending migrations")
        deploy_pos = workflow_text.index("name: Deploy to Fly.io")
        confirm_pos = workflow_text.index("name: Confirm every Machine runs the new image")
        self.assertLess(wait_pos, install_pos)
        self.assertLess(install_pos, reconcile_pos)
        self.assertLess(reconcile_pos, build_pos)
        self.assertLess(build_pos, migrate_pos)
        self.assertLess(migrate_pos, deploy_pos)
        self.assertLess(deploy_pos, confirm_pos)
        self.assertIn("RECOVERY_CHECKPOINT: ${{ steps.wait.outputs.recovery_checkpoint }}", workflow_text)
        self.assertIn("--reconcile-live-base", workflow_text)
        self.assertIn('if [ "$RECOVERY_CHECKPOINT" != "true" ]; then', workflow_text)
        self.assertIn("--require-group app", workflow_text)
        self.assertIn("--require-group worker", workflow_text)


class LiveReleaseReconcileTests(unittest.TestCase):
    """A disposable release: nothing here reads GitHub, Fly, the database or a real seller."""

    def setUp(self):
        self.gate = _load_wait_gate()
        self.base, self.commit, self.later = "1" * 40, "2" * 40, "3" * 40
        self.release = self.gate.LiveRelease(
            repository="example/project", commit=self.commit, version="0.1.7",
            image_digest="sha256:" + "a" * 64, db_revision="abcdef012345", recorded_base=self.base,
            rollout_run_id=900, rollout_attempt=1, rollout_job_id=901,
        )
        self.recorded = self.base
        self.live_version = "0.1.7"
        self.db_revision = "abcdef012345"
        self.label = f"v0.1.7-{self.commit[:8]}"
        self.machines = [
            {"id": "web-1", "state": "started", "image_ref": {"tag": self.label, "digest": self.release.image_digest},
             "config": {"metadata": {"fly_process_group": "app"}}},
            {"id": "worker-1", "state": "started", "image_ref": {"tag": self.label, "digest": self.release.image_digest},
             "config": {"metadata": {"fly_process_group": "worker"}}},
        ]
        self.run = {
            "id": 900, "run_attempt": 1, "path": self.gate.DEPLOY_WORKFLOW_PATH, "event": "workflow_run",
            "head_branch": "main", "head_sha": self.commit, "status": "completed", "conclusion": "failure",
            "repository": {"full_name": "example/project"},
        }
        steps = [{"name": name, "conclusion": "success"} for name in (
            "Set up job", *self.gate.ROLLOUT_STEPS_PASSED[:2], "Check deploy secrets",
            "Reconcile live production base for recovery", *self.gate.ROLLOUT_STEPS_PASSED[2:])]
        steps += [{"name": self.gate.ROLLOUT_STEP_FAILED, "conclusion": "failure"},
                  {"name": self.gate.ROLLOUT_STEP_SKIPPED, "conclusion": "skipped"}]
        self.jobs = [
            {"id": 901, "name": self.gate.DEPLOY_JOB_NAME, "status": "completed", "conclusion": "failure", "steps": steps},
            {"id": 902, "name": "Alert the hosted release owner", "status": "completed", "conclusion": "success", "steps": []},
        ]
        self.notes = [{"title": self.gate.DEPLOY_TARGET_TITLE, "message": self.commit},
                      {"title": None, "message": "Process completed with exit code 1."}]
        self.main = [self.later, self.commit, "4" * 40, self.base]
        self.versions = {self.commit: "0.1.7"}
        self.calls: list[str] = []

    def fetch(self, path):
        self.calls.append(path)
        if path == "actions/runs/900":
            return copy.deepcopy(self.run)
        if path.startswith("actions/runs/900/attempts/1/jobs?"):
            return {"total_count": len(self.jobs), "jobs": copy.deepcopy(self.jobs)}
        if path == "check-runs/901/annotations":
            return copy.deepcopy(self.notes)
        raise AssertionError(f"Unexpected API path: {path}")

    def git(self, *args):
        if args == ("rev-list", "--first-parent", "origin/main"):
            return "\n".join(self.main)
        if args[0] == "show" and args[1].endswith(":anteroom/VERSION"):
            sha = args[1].split(":")[0]
            if sha in self.versions:
                return self.versions[sha]
            raise KeyError(args)
        raise KeyError(args)

    def reconcile(self, **overrides):
        options = dict(
            fly_app="peaceful-meadowstone-6944", health_url="https://example.test/api/health", release=self.release,
            production_fn=lambda repo: self.recorded, fetch=self.fetch, git_fn=self.git,
            live_version_fn=lambda url: self.live_version, fly_machines_fn=lambda app: copy.deepcopy(self.machines),
            db_revision_fn=lambda cwd: self.db_revision,
        )
        options.update(overrides)
        return self.gate.reconcile_live_release(options.pop("repo", "example/project"), **options)

    def refused(self, message, **overrides):
        with self.assertRaisesRegex(ValueError, message):
            self.reconcile(**overrides)

    def test_exact_live_release_is_verified_without_any_write(self):
        summary = self.reconcile()
        self.assertEqual(summary["state"], "verified")
        self.assertEqual(summary["commit"], self.commit)
        self.assertEqual(summary["fly_groups"], {"app": 1, "worker": 1})
        self.assertEqual(summary["fly_label"], self.label)
        self.assertEqual(summary["db_revision"], "abcdef012345")
        # GET-shaped reads only: the run, its original attempt's jobs, and its notices.
        self.assertEqual([call.split("?")[0] for call in self.calls],
                         ["actions/runs/900", "actions/runs/900/attempts/1/jobs", "check-runs/901/annotations"])

    def test_an_already_recorded_release_is_a_no_op(self):
        self.recorded = self.commit
        self.assertEqual(self.reconcile(), {"state": "recorded", "commit": self.commit})
        # Nothing else is even read once the commit is recorded.
        self.assertEqual(self.calls, [])

    def test_identity_mismatches_are_refused(self):
        self.refused("No live release reconciliation is configured", release=None)
        self.refused("does not match the pinned repository", repo="other/project")
        self.refused("does not match pinned app", fly_app="another-app")
        for recorded in (None, self.later, "5" * 40):
            self.recorded = recorded
            self.refused("neither the pinned base")
        self.recorded = self.base
        self.live_version = "0.1.6"
        self.refused("is not the pinned release")
        self.live_version = "0.1.7"
        self.db_revision = "000000000000"
        self.refused("Alembic revision")
        self.db_revision = "abcdef012345"
        self.versions[self.commit] = "0.1.8"
        self.refused("VERSION at the release commit")
        self.versions[self.commit] = "0.1.7"
        for main in ([self.later, self.base, self.commit], [self.later, self.base], [self.commit]):
            saved, self.main = self.main, main
            self.refused("must follow the recorded base")
            self.main = saved
        self.assertEqual(self.reconcile()["state"], "verified")

    def test_both_roles_must_run_the_exact_image_and_digest(self):
        def with_machines(change, message="Live Fly Machines do not run the pinned release"):
            saved = copy.deepcopy(self.machines)
            change(self.machines)
            self.refused(message)
            self.machines = saved
        with_machines(lambda m: m[1]["image_ref"].update(tag="v0.1.6-" + self.base[:8]))   # worker left behind
        with_machines(lambda m: m[0]["image_ref"].update(digest="sha256:" + "b" * 64))     # same tag, other bytes
        with_machines(lambda m: m[1].update(state="stopped"))
        with_machines(lambda m: m.pop())                                                    # no worker at all
        with_machines(lambda m: m.pop(0))                                                   # no web Machine
        self.assertEqual(self.reconcile()["state"], "verified")

    def test_the_rollout_evidence_must_be_the_original_unchanged_attempt(self):
        def with_run(message="not the recorded original attempt", **change):
            saved = copy.deepcopy(self.run)
            self.run.update(change)
            self.refused(message)
            self.run = saved
        with_run(run_attempt=2)                      # someone re-ran the deploy
        with_run(run_attempt=True)
        with_run(conclusion="success")
        with_run(status="in_progress")
        with_run(head_sha=self.later)
        with_run(head_branch="feature")
        with_run(event="workflow_dispatch")
        with_run(path=".github/workflows/other.yml")
        with_run(repository={"full_name": "other/project"})

        def with_steps(change, message="Rollout step"):
            saved = copy.deepcopy(self.jobs)
            change(self.jobs[0]["steps"])
            self.refused(message)
            self.jobs = saved
        def conclude(name, conclusion):
            return lambda steps: next(step for step in steps if step["name"] == name).update(conclusion=conclusion)
        for name in self.gate.ROLLOUT_STEPS_PASSED:
            with self.subTest(step=name):
                with_steps(conclude(name, "failure"))
                with_steps(conclude(name, "skipped"))
                with_steps(lambda steps, name=name: steps.remove(next(s for s in steps if s["name"] == name)))
        with_steps(conclude(self.gate.ROLLOUT_STEP_FAILED, "success"))   # the seller check did not fail
        with_steps(conclude(self.gate.ROLLOUT_STEP_SKIPPED, "success"))  # a commit was already recorded
        with_steps(lambda steps: steps.append({"name": "Apply pending migrations", "conclusion": "success"}))

        saved = copy.deepcopy(self.jobs)
        self.jobs[0]["id"] = 999
        self.refused("recorded failed deploy job")
        self.jobs = copy.deepcopy(saved)
        self.jobs[0]["conclusion"] = "success"
        self.refused("recorded failed deploy job")
        self.jobs = saved

        for notes in ([], [{"title": "Deploy target", "message": self.later}],
                      [*self.notes, {"title": "Deploy target", "message": self.commit}],
                      [*self.notes, {"title": "Deployed commit", "message": self.commit}]):
            saved_notes, self.notes = self.notes, notes
            self.refused("did not target exactly this commit")
            self.notes = saved_notes
        self.assertEqual(self.reconcile()["state"], "verified")

    def _cli(self, phase, summary=None, error=None):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "github-output"
            patches = [
                patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}),
                patch.object(sys, "argv", ["gate", "--repo", "example/project", "--reconcile-live-release", phase,
                                           "--fly-app", "peaceful-meadowstone-6944"]),
                patch.object(self.gate, "reconcile_live_release",
                             side_effect=error) if error else
                patch.object(self.gate, "reconcile_live_release", return_value=summary),
                patch("builtins.print"),
            ]
            for item in patches:
                item.start()
            try:
                code = self.gate.main()
            finally:
                for item in reversed(patches):
                    item.stop()
            return code, output.read_text() if output.exists() else ""

    def test_cli_records_only_after_both_checks_and_never_twice(self):
        verified = {"state": "verified", "commit": self.commit, "version": "0.1.7", "fly_label": self.label,
                    "fly_groups": {"app": 1, "worker": 1}, "fly_digest": self.release.image_digest,
                    "db_revision": "abcdef012345"}
        recorded = {"state": "recorded", "commit": self.commit}
        self.assertEqual(self._cli("before-check", verified), (0, f"record=true\ncommit={self.commit}\n"))
        # The re-check after the seller check writes nothing itself; the workflow step records.
        self.assertEqual(self._cli("after-check", verified), (0, ""))
        # Already recorded before starting: succeed, and tell the workflow to skip the seller check and the record.
        self.assertEqual(self._cli("before-check", recorded), (0, "record=false\n"))
        # Recorded by someone else between the two checks: fail instead of recording a second time.
        self.assertEqual(self._cli("after-check", recorded), (1, ""))
        for phase in ("before-check", "after-check"):
            self.assertEqual(self._cli(phase, error=ValueError("Live production version drifted")), (1, ""))
            self.assertEqual(self._cli(phase, error=KeyError("missing")), (1, ""))

    def test_committed_live_release_names_the_exact_rollout(self):
        release = self.gate.LIVE_RELEASE_RECONCILE
        self.assertIsNotNone(release)
        assert release is not None
        self.assertEqual(release.repository, "btxbtwn/anteroom")
        self.assertEqual(release.commit, "02c66928603d478bb2635a57c192fbe17fc2467b")
        self.assertEqual(release.version, "0.1.1399")
        self.assertEqual(release.image_digest,
                         "sha256:1400a3864a76b21ec2ab81168b96c587858fb02e0008563617731b5aa48178aa")
        self.assertEqual(release.db_revision, "5d83c1a9f4e2")
        self.assertEqual(release.recorded_base, "3804f48e9da24fbcb6c5473b257a5287285359db")
        self.assertEqual((release.rollout_run_id, release.rollout_attempt, release.rollout_job_id),
                         (46719796281, 1, 142901766234))
        # The base it supersedes is the one the recovery checkpoint was pinned to.
        pin = self.gate.HISTORICAL_RECOVERY_CHECKPOINT
        if pin is not None:
            self.assertEqual(release.recorded_base, pin.production_base)

    def test_reconcile_job_checks_identity_then_seller_then_identity_again_and_deploys_nothing(self):
        text = (SCRIPTS_DIR.parent / "workflows" / "deploy-hosted.yml").read_text(encoding="utf-8")
        start = text.index("\n  reconcile:\n")
        job = text[start:text.index("\n  notify:\n")]
        deploy_job = text[text.index("\n  deploy:\n"):start]
        # Manual, from main only, in the deploy slot and the protected environment.
        self.assertIn("    if: github.event_name == 'workflow_dispatch' && inputs.reconcile_live_release\n", job)
        # It runs after this run's deploy job, so the two never wait for the deploy slot together.
        self.assertIn("    needs: deploy\n", job)
        self.assertLess(job.index('if [ "$GITHUB_REF" != "refs/heads/main" ]; then'), job.index("actions/checkout@"))
        self.assertNotIn("always()", job)
        # Its scripts come from the dispatched commit, with full history; never from a moving main.
        self.assertIn("          ref: ${{ github.sha }}\n          fetch-depth: 0\n          persist-credentials: false\n", job)
        self.assertNotIn("ref: main", job)
        # The ordinary deploy job still starts from main and lets its gate choose.
        self.assertEqual(deploy_job.count("          ref: main\n          fetch-depth: 0\n"), 1)
        self.assertNotIn("github.sha }}\n          fetch-depth", deploy_job)
        self.assertIn("group: deploy-hosted\n      cancel-in-progress: false", job)
        self.assertIn("environment: production", job)
        # The ordinary deploy job keeps its trigger condition exactly, and in this
        # mode its gate step chooses nothing, so every later step of it skips.
        self.assertIn(
            "    if: >-\n      github.event_name == 'workflow_dispatch' ||\n"
            "      github.event_name == 'schedule' ||\n"
            "      (github.event.workflow_run.conclusion == 'success' &&\n"
            "       github.event.workflow_run.event == 'push' &&\n"
            "       github.event.workflow_run.head_branch == 'main' &&\n"
            "       github.event.workflow_run.head_repository.full_name == github.repository)\n",
            deploy_job,
        )
        gate_step = deploy_job[deploy_job.index("- name: Choose the newest tested commit on main"):
                               deploy_job.index("- name: Wait for CI on the code being shipped")]
        self.assertIn("RECONCILE_ONLY: ${{ inputs.reconcile_live_release }}", gate_step)
        guard, gate = gate_step.index('if [ "$RECONCILE_ONLY" = "true" ]; then'), gate_step.index("deploy-gate.py --repo")
        self.assertLess(guard, gate)
        self.assertIn('echo "skip=true" >> "$GITHUB_OUTPUT"\n            exit 0\n          fi', gate_step)
        # Every step after the gate still waits on that skip output, as before.
        self.assertEqual(deploy_job.count("if: steps.gate.outputs.skip != 'true'"), 16)
        self.assertEqual(deploy_job.count("steps.wait.outputs.deferred != 'true'"), 15)
        # Nothing that builds, migrates, imports or rolls out.
        for forbidden in ("flyctl deploy", "alembic", "category-trees", "deploy-gate.py", "--build-only", "--image"):
            self.assertNotIn(forbidden, job.replace("--alembic-cwd anteroom", ""))
        order = [job.index(marker) for marker in (
            "--reconcile-live-release before-check",
            "release_smoke.py\"",
            "--reconcile-live-release after-check",
            '"::notice title=Deployed commit::$COMMIT"',
        )]
        self.assertEqual(order, sorted(order))
        # The seller check is the release's own copy, and every later step needs the first check's go-ahead.
        self.assertIn('git archive "$COMMIT" deploy/fly/release_smoke.py deploy/fly/fly.toml', job)
        # Exactly two files leave the release commit, each checked against Git's own object for it.
        self.assertIn('test "$(git hash-object "$RUNNER_TEMP/release/$file")" = "$(git rev-parse "$COMMIT:$file")"', job)
        self.assertNotIn("git checkout", job)
        smoke_step = job[job.index("- name: Verify seller inventory and draft save"):
                         job.index("- name: Prove production still runs the pinned release")]
        # The seller check gets the seller's own credential and the public key, nothing else.
        self.assertEqual(sorted(line.split(":")[0].strip() for line in smoke_step.splitlines() if "${{" in line),
                         ["COMMIT", "HOSTED_SMOKE_ACCOUNT", "SUPABASE_PUBLISHABLE_KEY"])
        self.assertEqual(job.count("if: steps.identity.outputs.record == 'true'"), 3)
        self.assertEqual(job.count("${{ steps.identity.outputs.commit }}"), 2)
        # Workflow permissions are unchanged and read-only.
        self.assertIn("permissions:\n  contents: read\n  actions: read\n  checks: read\n", text)
        self.assertNotIn("write", text[:text.index("\njobs:\n")])


class WaitForTestedCodePushCoverageTests(unittest.TestCase):
    def test_repo_checks_record_commit_scan_before_parallel_checks(self):
        workflow = (SCRIPTS_DIR.parent / "workflows/ci.yml").read_text()
        job = workflow.split("\n  repo-checks:\n", 1)[1].split("\n  studio-frontend:", 1)[0]
        steps = job.split("\n      - name: ")
        scans = [step for step in steps if step.splitlines()[0] == self.gate.COMMIT_SCOPED_GITLEAKS_STEP]
        self.assertEqual(len(scans), 1)
        self.assertTrue(scans[0].rstrip().endswith('"$RUNNER_TEMP/gitleaks" git . --log-opts="$range" --redact --verbose'))
        self.assertLess(job.index(scans[0]), job.index('start "validate-skills"'))


    def setUp(self):
        self.gate = _load_wait_gate()
        self.repo = "example/project"
        self.prod = "1" * 40
        self.c1 = "2" * 40
        self.c2 = "3" * 40
        self.tip = "4" * 40
        self.release = "5" * 40
        self.prod_tree = "a" * 40
        self.tip_tree = "b" * 40
        self.run_id = 44684943388
        self.attempt = 1
        self.check_suite_id = 120952562240

        self.full_span = [self.c1, self.c2, self.tip, self.release]
        self.all_checked = [self.c1, self.c2, self.tip]
        self.push_span = [self.c1, self.c2, self.tip]
        self.changed_files = [
            "anteroom/server/anteroom/app.py",
            "anteroom/src/App.tsx",
            "changelog.d/fix.md",
        ]

        self.git_values = {
            ("rev-parse", self.release): self.release,
            ("rev-parse", self.tip): self.tip,
            ("rev-parse", f"{self.prod}^{{tree}}"): self.prod_tree,
            ("rev-parse", f"{self.tip}^{{tree}}"): self.tip_tree,
            ("rev-parse", f"{self.c1}^1"): self.prod,
            ("rev-list", "--first-parent", "--reverse", f"{self.prod}..{self.release}"): "\n".join(self.full_span),
            ("rev-list", "--first-parent", "--reverse", f"{self.prod}..{self.tip}"): "\n".join(self.push_span),
            ("diff", "--no-renames", "--name-only", "-z", self.prod, self.tip): "\0".join(self.changed_files) + "\0",
            ("ls-tree", "--name-only", self.tip): ".github\nanteroom\nanteroom-extension\nchangelog.d\ndocs\n",
        }

        self.run = {
            "id": self.run_id,
            "run_attempt": self.attempt,
            "check_suite_id": self.check_suite_id,
            "event": "push",
            "head_branch": "main",
            "head_sha": self.tip,
            "path": ".github/workflows/ci.yml",
            "status": "completed",
            "conclusion": "success",
            "repository": {"id": 1183824317, "full_name": self.repo},
            "head_repository": {"id": 1183824317, "full_name": self.repo},
            "head_commit": {"id": self.tip, "tree_id": self.tip_tree},
        }
        self.latest_run = None
        self.suite = {
            "id": self.check_suite_id,
            "app": {"slug": "github-actions"},
            "head_branch": "main",
            "head_sha": self.tip,
            "before": self.prod,
            "after": self.tip,
            "status": "completed",
            "conclusion": "failure",  # Unrelated workflow in same check suite must not poison CI check.
        }
        self.compare = {
            "status": "ahead",
            "behind_by": 0,
            "ahead_by": len(self.push_span),
            "total_commits": len(self.push_span),
            "base_commit": {"sha": self.prod, "commit": {"tree": {"sha": self.prod_tree}}},
            "merge_base_commit": {"sha": self.prod, "commit": {"tree": {"sha": self.prod_tree}}},
            "commits": [
                {"sha": self.c1, "commit": {"tree": {"sha": "c" * 40}}},
                {"sha": self.c2, "commit": {"tree": {"sha": "d" * 40}}},
                {"sha": self.tip, "commit": {"tree": {"sha": self.tip_tree}}},
            ],
            "files": [{"filename": path, "status": "modified"} for path in self.changed_files],
        }
        self.jobs = self._make_jobs(
            succeeded=[
                "Changed components",
                "Changelog",
                "Repo checks",
                "CI",
                "Studio frontend",
                "Studio backend (1/4)",
                "Studio backend (2/4)",
                "Studio backend (3/4)",
                "Studio backend (4/4)",
                "Studio backend Postgres (1/4)",
                "Studio backend Postgres (2/4)",
                "Studio backend Postgres (3/4)",
                "Studio backend Postgres (4/4)",
                "Studio browser tests (sandbox)",
                "Studio browser tests (hosted)",
                "Studio code health",
            ],
            skipped=["Extension", "Dependency audit", "Webhook relay"],
        )
        self.fetch_calls: list[str] = []

    def _make_jobs(self, *, succeeded: list[str], skipped: list[str] = ()) -> list[dict]:
        items = []
        idx = 1
        for name in succeeded:
            items.append({
                "id": idx,
                "run_id": self.run_id,
                "run_attempt": self.attempt,
                "head_sha": self.tip,
                "name": name,
                "status": "completed",
                "conclusion": "success",
            })
            idx += 1
        for name in skipped:
            items.append({
                "id": idx,
                "run_id": self.run_id,
                "run_attempt": self.attempt,
                "head_sha": self.tip,
                "name": name,
                "status": "completed",
                "conclusion": "skipped",
            })
            idx += 1
        return items

    def fake_git(self, *args: str) -> str:
        return self.git_values[args]

    def fake_fetch(self, path: str):
        self.fetch_calls.append(path)
        if path == f"actions/workflows/ci.yml/runs?head_sha={self.c2}&event=push&per_page=1":
            return {"workflow_runs": []}
        if path == f"actions/workflows/ci.yml/runs?head_sha={self.tip}&event=push&per_page=1":
            return {"workflow_runs": [copy.deepcopy(self.run)]}
        if path == f"actions/runs/{self.run_id}":
            return copy.deepcopy(self.run if self.latest_run is None else self.latest_run)
        if path == f"check-suites/{self.check_suite_id}":
            return copy.deepcopy(self.suite)
        if path in (f"compare/{self.prod}...{self.tip}", f"compare/{self.prod}...{self.tip}?per_page=100&page=1"):
            return copy.deepcopy(self.compare)
        if path.startswith(f"actions/runs/{self.run_id}/attempts/{self.attempt}/jobs?"):
            return {"total_count": len(self.jobs), "jobs": copy.deepcopy(self.jobs)}
        raise AssertionError(f"Unexpected API path: {path}")

    def test_valid_multi_commit_push_covers_intermediates_and_uses_cache(self):
        cache: dict[str, dict] = {}
        state1, detail1 = self.gate.verify_push_coverage(
            self.repo,
            self.c1,
            self.all_checked,
            self.prod,
            self.release,
            fetch=self.fake_fetch,
            git_fn=self.fake_git,
            cache=cache,
        )
        self.assertEqual(state1, "covered")
        self.assertIn(self.tip[:8], detail1)
        self.assertIn(str(self.run_id), detail1)
        calls_after_first = len(self.fetch_calls)

        state2, _ = self.gate.verify_push_coverage(
            self.repo,
            self.c2,
            self.all_checked,
            self.prod,
            self.release,
            fetch=self.fake_fetch,
            git_fn=self.fake_git,
            cache=cache,
        )
        self.assertEqual(state2, "covered")
        self.assertEqual(len(self.fetch_calls), calls_after_first, "Tip evaluation must be cached within one poll")

    def test_waiting_failed_and_toctou_rerun_states(self):
        self.run["status"] = "in_progress"
        self.run["conclusion"] = None
        state, detail = self.gate.verify_push_coverage(
            self.repo, self.c1, self.all_checked, self.prod, self.release,
            fetch=self.fake_fetch, git_fn=self.fake_git,
        )
        self.assertEqual(state, "waiting")
        self.assertIn("in_progress", detail)

        for conclusion in ("failure", "cancelled", "timed_out"):
            with self.subTest(conclusion=conclusion):
                self.run["status"] = "completed"
                self.run["conclusion"] = conclusion
                state, _ = self.gate.verify_push_coverage(
                    self.repo, self.c1, self.all_checked, self.prod, self.release,
                    fetch=self.fake_fetch, git_fn=self.fake_git,
                )
                self.assertEqual(state, "failed")

        # TOCTOU: run re-triggered to attempt 2 while attempt 1 jobs were read.
        self.run["status"] = "completed"
        self.run["conclusion"] = "success"
        self.latest_run = {**copy.deepcopy(self.run), "run_attempt": 2, "status": "in_progress", "conclusion": None}
        state, detail = self.gate.verify_push_coverage(
            self.repo, self.c1, self.all_checked, self.prod, self.release,
            fetch=self.fake_fetch, git_fn=self.fake_git,
        )
        self.assertEqual(state, "waiting")
        self.assertIn("attempt", detail)

    def test_untrusted_push_provenance_fails_closed(self):
        mutations = [
            ("event", "pull_request"),
            ("event", "workflow_dispatch"),
            ("head_branch", "feature"),
            ("path", ".github/workflows/other.yml"),
            ("head_sha", self.c2),
            ("repository", {"id": 1183824317, "full_name": "evil/project"}),
            ("head_repository", {"id": 999999, "full_name": self.repo}),
            ("head_repository", {"id": 1183824317, "full_name": "fork/project"}),
            ("head_commit", {"id": self.tip, "tree_id": "f" * 40}),
            ("head_commit", {"id": self.c2, "tree_id": self.tip_tree}),
            ("id", True),
            ("run_attempt", 0),
            ("check_suite_id", -1),
        ]
        for key, bad_value in mutations:
            with self.subTest(key=key, bad_value=bad_value):
                orig = copy.deepcopy(self.run)
                self.run[key] = bad_value
                state, _ = self.gate.verify_push_coverage(
                    self.repo, self.c1, self.all_checked, self.prod, self.release,
                    fetch=self.fake_fetch, git_fn=self.fake_git,
                )
                self.run = orig
                self.assertEqual(state, "missing")

    def test_check_suite_and_ancestry_mismatches_fail_closed(self):
        # Wrong check suite fields.
        suite_mutations = [
            ("id", self.check_suite_id + 1),
            ("app", {"slug": "other-app"}),
            ("head_branch", "other"),
            ("head_sha", self.c2),
            ("after", self.c2),
            ("before", "0" * 40),
            ("before", self.tip),
            ("before", "e" * 40),  # Outside production..HEAD span.
        ]
        for key, bad_value in suite_mutations:
            with self.subTest(key=key, bad_value=bad_value):
                orig = copy.deepcopy(self.suite)
                self.suite[key] = bad_value
                state, _ = self.gate.verify_push_coverage(
                    self.repo, self.c1, self.all_checked, self.prod, self.release,
                    fetch=self.fake_fetch, git_fn=self.fake_git,
                )
                self.suite = orig
                self.assertEqual(state, "missing")

        # Single-commit push at tip (before == c2) cannot cover c1 or c2.
        self.suite["before"] = self.c2
        self.git_values[("rev-parse", f"{self.c2}^{{tree}}")] = "d" * 40
        self.git_values[("rev-list", "--first-parent", "--reverse", f"{self.c2}..{self.tip}")] = self.tip
        state, _ = self.gate.verify_push_coverage(
            self.repo, self.c1, self.all_checked, self.prod, self.release,
            fetch=self.fake_fetch, git_fn=self.fake_git,
        )
        self.assertEqual(state, "missing")

        # First-parent gap: c1^1 != before fails closed.
        self.suite["before"] = self.prod
        self.git_values[("rev-parse", f"{self.c1}^1")] = "f" * 40
        state, _ = self.gate.verify_push_coverage(
            self.repo, self.c1, self.all_checked, self.prod, self.release,
            fetch=self.fake_fetch, git_fn=self.fake_git,
        )
        self.assertEqual(state, "missing")

    def test_compare_diff_mismatches_fail_closed_and_renames_match(self):
        mutations = [
            ("status", "diverged"),
            ("behind_by", 1),
            ("ahead_by", 2),
            ("total_commits", 4),
            ("base_commit", {"sha": self.c1, "commit": {"tree": {"sha": self.prod_tree}}}),
            ("merge_base_commit", {"sha": self.c1, "commit": {"tree": {"sha": self.prod_tree}}}),
            ("base_commit", {"sha": self.prod, "commit": {"tree": {"sha": "f" * 40}}}),
            ("commits", self.compare["commits"][1:]),
            (
                "commits",
                [
                    self.compare["commits"][0],
                    self.compare["commits"][1],
                    {"sha": self.tip, "commit": {"tree": {"sha": "f" * 40}}},
                ],
            ),
            ("files", [{"filename": "anteroom/server/anteroom/app.py", "status": "modified"}]),
            (
                "files",
                [*self.compare["files"], {"filename": "anteroom/uv.lock", "status": "modified"}],
            ),
        ]
        for key, bad_value in mutations:
            with self.subTest(key=key):
                orig = copy.deepcopy(self.compare)
                self.compare[key] = bad_value
                state, _ = self.gate.verify_push_coverage(
                    self.repo, self.c1, self.all_checked, self.prod, self.release,
                    fetch=self.fake_fetch, git_fn=self.fake_git,
                )
                self.compare = orig
                self.assertEqual(state, "missing")

        # GitHub Compare renames include previous_filename; matches git diff --no-renames.
        renamed_local = [
            "anteroom/server/anteroom/new_name.py",
            "anteroom/server/anteroom/old_name.py",
            "anteroom/src/App.tsx",
        ]
        self.git_values[("diff", "--no-renames", "--name-only", "-z", self.prod, self.tip)] = (
            "\0".join(renamed_local) + "\0"
        )
        self.compare["files"] = [
            {
                "filename": "anteroom/server/anteroom/new_name.py",
                "previous_filename": "anteroom/server/anteroom/old_name.py",
                "status": "renamed",
            },
            {"filename": "anteroom/src/App.tsx", "status": "modified"},
        ]
        state, _ = self.gate.verify_push_coverage(
            self.repo, self.c1, self.all_checked, self.prod, self.release,
            fetch=self.fake_fetch, git_fn=self.fake_git,
        )
        self.assertEqual(state, "covered")

    def test_missing_skipped_failed_or_audit_jobs_fail_closed(self):
        # Required job skipped -> fail closed.
        orig_jobs = copy.deepcopy(self.jobs)
        for job in self.jobs:
            if job["name"] == "Studio backend Postgres (2/4)":
                job["conclusion"] = "skipped"
        state, detail = self.gate.verify_push_coverage(
            self.repo, self.c1, self.all_checked, self.prod, self.release,
            fetch=self.fake_fetch, git_fn=self.fake_git,
        )
        self.assertEqual(state, "failed")
        self.assertIn("Studio backend Postgres (2/4)", detail)

        # Unselected job failed -> fail closed.
        self.jobs = copy.deepcopy(orig_jobs)
        for job in self.jobs:
            if job["name"] == "Extension":
                job["conclusion"] = "failure"
        state, _ = self.gate.verify_push_coverage(
            self.repo, self.c1, self.all_checked, self.prod, self.release,
            fetch=self.fake_fetch, git_fn=self.fake_git,
        )
        self.assertEqual(state, "failed")

        # Duplicate job name or mismatched job attempt -> fail closed.
        self.jobs = copy.deepcopy(orig_jobs)
        self.jobs[0]["run_attempt"] = 2
        state, _ = self.gate.verify_push_coverage(
            self.repo, self.c1, self.all_checked, self.prod, self.release,
            fetch=self.fake_fetch, git_fn=self.fake_git,
        )
        self.assertEqual(state, "failed")

        # Dependency change in uv.lock requires reusable Dependency audit job name.
        self.jobs = copy.deepcopy(orig_jobs)
        lock_files = ["anteroom/uv.lock"]
        self.git_values[("diff", "--no-renames", "--name-only", "-z", self.prod, self.tip)] = "anteroom/uv.lock\0"
        self.git_values[("show", f"{self.prod}:anteroom/uv.lock")] = 'name = "anteroom"\nversion = "0.1.1"\ndep = "1.0"\n'
        self.git_values[("show", f"{self.tip}:anteroom/uv.lock")] = 'name = "anteroom"\nversion = "0.1.1"\ndep = "2.0"\n'
        self.compare["files"] = [{"filename": path, "status": "modified"} for path in lock_files]
        state, detail = self.gate.verify_push_coverage(
            self.repo, self.c1, self.all_checked, self.prod, self.release,
            fetch=self.fake_fetch, git_fn=self.fake_git,
        )
        self.assertEqual(state, "failed")
        self.assertIn("Dependency audit / Audit locked Python dependencies", detail)

        # Once the exact reusable audit job succeeded, coverage passes.
        for job in self.jobs:
            if job["name"] == "Dependency audit":
                job["name"] = "Dependency audit / Audit locked Python dependencies"
                job["conclusion"] = "success"
        state, _ = self.gate.verify_push_coverage(
            self.repo, self.c1, self.all_checked, self.prod, self.release,
            fetch=self.fake_fetch, git_fn=self.fake_git,
        )
        self.assertEqual(state, "covered")

    def test_pre_rename_normalization_applies_only_to_historical_pre_rename_tree(self):
        pre_files = [
            "vendoo-studio/server/vendoo_studio/app.py",
            "vendoo-studio/src/App.tsx",
            "changelog.d/fix.md",
        ]
        self.git_values[("diff", "--no-renames", "--name-only", "-z", self.prod, self.tip)] = (
            "\0".join(pre_files) + "\0"
        )
        self.compare["files"] = [{"filename": path, "status": "modified"} for path in pre_files]

        # Post-rename tree (`anteroom` present): unknown vendoo-studio/ paths select ALL components and fail closed
        # because Extension / Dependency audit / Webhook relay were skipped.
        state, detail = self.gate.verify_push_coverage(
            self.repo, self.c1, self.all_checked, self.prod, self.release,
            fetch=self.fake_fetch, git_fn=self.fake_git,
        )
        self.assertEqual(state, "failed")
        self.assertIn("Extension", detail)

        # Pre-rename tree (`vendoo-studio` present, `anteroom` absent): normalizes to anteroom/ and passes exact 12 checks.
        self.git_values[("ls-tree", "--name-only", self.tip)] = ".github\nvendoo-studio\nvendoo-extension\nchangelog.d\n"
        state, _ = self.gate.verify_push_coverage(
            self.repo, self.c1, self.all_checked, self.prod, self.release,
            fetch=self.fake_fetch, git_fn=self.fake_git,
        )
        self.assertEqual(state, "covered")

    def test_main_handles_covered_waiting_and_failed_rebase_push(self):
        # 1. Valid multi-commit push: c1 and c2 missing, tip passed -> exits 0 with recovery_checkpoint=false.
        with tempfile.TemporaryDirectory() as tmp:
            gh_out = Path(tmp) / "github_output"
            with (
                patch.dict(os.environ, {"GITHUB_OUTPUT": str(gh_out)}),
                patch.object(self.gate, "git", side_effect=self.fake_git),
                patch.object(self.gate, "_read_git", side_effect=self.fake_git),
                patch.object(self.gate, "production_commit", return_value=self.prod),
                patch.object(self.gate, "commits_to_check", return_value=(self.all_checked, "span")),
                patch.object(
                    self.gate, "ci_state",
                    side_effect=lambda r, s: ("completed", "success") if s == self.tip else ("missing", ""),
                ),
                patch.object(
                    self.gate, "verify_push_coverage",
                    side_effect=lambda repo, sha, all_c, prod, head, **kw: ("covered", "verified push CI"),
                ),
                patch.object(sys, "argv", ["gate", "--repo", self.repo, "--head", self.release, "--timeout", "0"]),
            ):
                self.assertEqual(self.gate.main(), 0)
            self.assertEqual(gh_out.read_text(encoding="utf-8"), "recovery_checkpoint=false\n")

        # 2. Covering push initially in_progress, then completes -> waits and exits 0.
        polls = {"n": 0}

        def fake_ci_poll(repo, sha):
            if sha == self.tip:
                polls["n"] += 1
                return ("in_progress", "") if polls["n"] == 1 else ("completed", "success")
            return ("missing", "")

        def fake_cov_poll(repo, sha, all_c, prod, head, **kw):
            return ("waiting", "push CI in_progress") if polls["n"] == 0 else ("covered", "verified push CI")

        with (
            patch.object(self.gate, "_write_github_output") as write_output,
            patch.object(self.gate, "git", side_effect=self.fake_git),
            patch.object(self.gate, "production_commit", return_value=self.prod),
            patch.object(self.gate, "commits_to_check", return_value=(self.all_checked, "span")),
            patch.object(self.gate, "ci_state", side_effect=fake_ci_poll),
            patch.object(self.gate, "verify_push_coverage", side_effect=fake_cov_poll),
            patch.object(self.gate.time, "sleep", return_value=None),
            patch.object(sys, "argv", ["gate", "--repo", self.repo, "--head", self.release, "--timeout", "60", "--interval", "0"]),
        ):
            self.assertEqual(self.gate.main(), 0)

            write_output.assert_called_once_with("recovery_checkpoint", "false")

        # 3. Failed coverage evidence exits 1 immediately.
        with (
            patch.object(self.gate, "git", side_effect=self.fake_git),
            patch.object(self.gate, "production_commit", return_value=self.prod),
            patch.object(self.gate, "commits_to_check", return_value=(self.all_checked, "span")),
            patch.object(
                self.gate, "ci_state",
                side_effect=lambda r, s: ("completed", "success") if s == self.tip else ("missing", ""),
            ),
            patch.object(self.gate, "verify_push_coverage", return_value=("failed", "missing required check")),
            patch.object(sys, "argv", ["gate", "--repo", self.repo, "--head", self.release, "--timeout", "60"]),
        ):
            self.assertEqual(self.gate.main(), 1)

    def test_compare_rename_entry_limit_and_truncated_subset(self):
        paths = [f"docs/{i}.md" for i in range(602)]
        self.compare["files"] = [
            {"filename": paths[i], "previous_filename": paths[i + 1]}
            for i in range(0, 302, 2)
        ]
        def validate(local):
            self.gate._validate_compare_diff(
                self.compare, before=self.prod, tip=self.tip,
                before_tree=self.prod_tree, tip_tree=self.tip_tree,
                push_span=self.push_span, local_files=local,
            )
        validate(paths[:302])  # 151 API entries represent 302 local paths.
        with self.assertRaises(ValueError):
            validate(paths[:303])  # Below cap, partial evidence is invalid.
        self.compare["files"] = [{"filename": path} for path in paths[:300]]
        validate(paths)  # At the cap, local Git supplies the complete selector input.
        self.compare["files"][0]["filename"] = "unexpected.md"
        with self.assertRaises(ValueError):
            validate(paths)

    def test_compare_paginates_251_commits_and_preserves_first_page_files(self):
        span = [f"{i:040x}" for i in range(10, 260)] + [self.tip]
        commits = [{"sha": sha, "commit": {"tree": {"sha": self.tip_tree}}} for sha in span]
        self.compare.update(ahead_by=251, total_commits=251)
        calls = []
        def fetch(path):
            calls.append(path)
            page = int(path.rsplit("=", 1)[1])
            result = {**self.compare, "commits": commits[(page - 1) * 100:page * 100]}
            if page > 1:
                result.pop("files")
            return result
        combined = self.gate._compare_pages(fetch, self.prod, self.tip, len(span))
        self.assertEqual(len(calls), 3)
        self.gate._validate_compare_diff(
            combined, before=self.prod, tip=self.tip,
            before_tree=self.prod_tree, tip_tree=self.tip_tree,
            push_span=span, local_files=self.changed_files,
        )
        combined["commits"][100] = combined["commits"][99]
        with self.assertRaises(ValueError):
            self.gate._validate_compare_diff(
                combined, before=self.prod, tip=self.tip,
                before_tree=self.prod_tree, tip_tree=self.tip_tree,
                push_span=span, local_files=self.changed_files,
            )
        with self.assertRaises(ValueError):
            self.gate._compare_pages(lambda _: self.compare, self.prod, self.tip, 251)

    def test_new_completed_attempt_requires_its_own_jobs(self):
        self.latest_run = {**self.run, "run_attempt": 2}
        state, _ = self.gate.verify_push_coverage(
            self.repo, self.c1, self.all_checked, self.prod, self.release,
            fetch=self.fake_fetch, git_fn=self.fake_git,
        )
        self.assertEqual(state, "waiting")
        self.run = self.latest_run
        self.attempt = 2
        for job in self.jobs:
            job["run_attempt"] = 2
        state, _ = self.gate.verify_push_coverage(
            self.repo, self.c1, self.all_checked, self.prod, self.release,
            fetch=self.fake_fetch, git_fn=self.fake_git,
        )
        self.assertEqual(state, "covered")
        self.jobs[0]["conclusion"] = "failure"
        state, _ = self.gate.verify_push_coverage(
            self.repo, self.c1, self.all_checked, self.prod, self.release,
            fetch=self.fake_fetch, git_fn=self.fake_git,
        )
        self.assertEqual(state, "failed")

    def test_reread_rejects_changed_run_or_suite(self):
        for field, value in (("id", self.run_id + 1), ("check_suite_id", self.check_suite_id + 1)):
            with self.subTest(field=field):
                self.latest_run = {**self.run, field: value, "run_attempt": 2}
                state, _ = self.gate.verify_push_coverage(
                    self.repo, self.c1, self.all_checked, self.prod, self.release,
                    fetch=self.fake_fetch, git_fn=self.fake_git,
                )
                self.assertEqual(state, "failed")

    def test_api_command_timeout_waits_but_invalid_inventory_fails(self):
        def read_command(command, **kwargs):
            if "/jobs?" in command[-1]:
                raise ValueError("Read-only command timed out.")
            return json.dumps(self.fake_fetch(command[-1].split(f"repos/{self.repo}/", 1)[1])).encode()
        with (
            patch.object(self.gate.recovery_evidence, "read_command", side_effect=read_command),
            patch.object(self.gate, "_read_git", side_effect=self.fake_git),
        ):
            state, _ = self.gate.verify_push_coverage(
                self.repo, self.c1, self.all_checked, self.prod, self.release,
            )
        self.assertEqual(state, "waiting")
        self.jobs[0]["conclusion"] = "skipped"
        state, _ = self.gate.verify_push_coverage(
            self.repo, self.c1, self.all_checked, self.prod, self.release,
            fetch=self.fake_fetch, git_fn=self.fake_git,
        )
        self.assertEqual(state, "failed")

    def test_main_revalidates_accepted_coverage_while_later_commit_waits(self):
        poll = {"n": 0}
        def ci(repo, sha):
            if sha == self.release:
                poll["n"] += 1
                return ("in_progress", "") if poll["n"] == 1 else ("completed", "success")
            return ("completed", "success") if sha == self.tip else ("missing", "")
        def coverage(*args, **kwargs):
            return ("covered", "attempt 1") if poll["n"] == 0 else ("failed", "attempt 2 failed")
        with (
            patch.object(self.gate, "_write_github_output") as output,
            patch.object(self.gate, "git", side_effect=self.fake_git),
            patch.object(self.gate, "production_commit", return_value=self.prod),
            patch.object(self.gate, "commits_to_check", return_value=(self.full_span, "span")),
            patch.object(self.gate, "ci_state", side_effect=ci),
            patch.object(self.gate, "verify_push_coverage", side_effect=coverage),
            patch.object(self.gate.time, "sleep", return_value=None),
            patch.object(sys, "argv", ["gate", "--repo", self.repo, "--head", self.release, "--timeout", "60"]),
        ):
            self.assertEqual(self.gate.main(), 1)
            output.assert_not_called()

    def test_main_revalidates_before_success_after_direct_checks(self):
        poll = {"n": 0}
        def ci(repo, sha):
            if sha == self.release:
                poll["n"] += 1
                return ("completed", "success")
            return ("completed", "success") if sha == self.tip else ("missing", "")
        def coverage(*args, **kwargs):
            return ("covered", "attempt 1") if poll["n"] == 0 else ("failed", "attempt 2 failed")
        with (
            patch.object(self.gate, "_write_github_output") as output,
            patch.object(self.gate, "git", side_effect=self.fake_git),
            patch.object(self.gate, "production_commit", return_value=self.prod),
            patch.object(self.gate, "commits_to_check", return_value=(self.full_span, "span")),
            patch.object(self.gate, "ci_state", side_effect=ci),
            patch.object(self.gate, "verify_push_coverage", side_effect=coverage),
            patch.object(self.gate.time, "sleep", return_value=None),
            patch.object(sys, "argv", ["gate", "--repo", self.repo, "--head", self.release, "--timeout", "60"]),
        ):
            self.assertEqual(self.gate.main(), 1)
            output.assert_not_called()

    def test_ci_job_contract_matches_workflows_and_changed_components(self):
        changed_mod = self.gate._load_changed_components()
        self.assertEqual(set(self.gate.CI_COMPONENT_JOBS), set(changed_mod.COMPONENTS))
        ci_text = (SCRIPTS_DIR.parent / "workflows" / "ci.yml").read_text(encoding="utf-8")
        audit_text = (SCRIPTS_DIR.parent / "workflows" / "dependency-audit.yml").read_text(encoding="utf-8")
        for job_name in self.gate.CI_ALWAYS_REQUIRED_JOBS:
            self.assertIn(f"name: {job_name}\n", ci_text)
        self.assertIn("name: Studio frontend\n", ci_text)
        self.assertIn("name: Studio backend (${{ matrix.group }}/4)\n", ci_text)
        self.assertIn("name: Studio backend Postgres (${{ matrix.group }}/4)\n", ci_text)
        self.assertIn("name: Studio browser tests (${{ matrix.suite.name }})\n", ci_text)
        self.assertIn("name: Studio code health\n", ci_text)
        self.assertIn("name: Dependency audit\n", ci_text)
        self.assertIn("name: Audit locked Python dependencies\n", audit_text)
        self.assertIn("name: Extension\n", ci_text)
        self.assertIn("name: Webhook relay\n", ci_text)

    def test_dependency_audit_ignores_match_check_sh(self):
        audit_text = (SCRIPTS_DIR.parent / "workflows" / "dependency-audit.yml").read_text(encoding="utf-8")
        check_sh_text = (SCRIPTS_DIR.parent.parent / "check.sh").read_text(encoding="utf-8")
        ignore_re = re.compile(r"--ignore-vuln\s+([A-Za-z0-9_-]+)")
        audit_ignores = ignore_re.findall(audit_text)
        check_sh_ignores = ignore_re.findall(check_sh_text)
        self.assertEqual(audit_ignores, check_sh_ignores)
        self.assertEqual(len(audit_ignores), len(set(audit_ignores)))


class WaitForTestedCodeSupersedingFailureTests(unittest.TestCase):
    def setUp(self):
        self.gate = _load_wait_gate()
        self.repo = "btxbtwn/anteroom"
        self.prod = "1" * 40
        self.failed = "2" * 40
        self.later = "3" * 40
        self.trees = {
            self.prod: "a" * 40,
            self.failed: "b" * 40,
            self.later: "c" * 40,
        }
        self.full_span = [self.failed, self.later]

    def _run_payload(self, *, run_id: int, sha: str, conclusion: str, status: str = "completed", attempt: int = 1, suite_id: int = 900):
        return {
            "id": run_id,
            "run_attempt": attempt,
            "check_suite_id": suite_id,
            "head_sha": sha,
            "head_branch": "main",
            "event": "push",
            "path": ".github/workflows/ci.yml",
            "status": status,
            "conclusion": conclusion,
            "repository": {"id": 1183824317, "full_name": self.repo},
            "head_repository": {"id": 1183824317, "full_name": self.repo},
            "head_commit": {"id": sha, "tree_id": self.trees[sha]},
        }

    def _job(
        self,
        *,
        run_id: int,
        sha: str,
        name: str,
        conclusion: str,
        attempt: int = 1,
        status: str = "completed",
        steps: list[dict] | None = None,
    ):
        payload = {
            "id": abs(hash((run_id, attempt, name))) % 10_000_000 + 1,
            "run_id": run_id,
            "run_attempt": attempt,
            "head_sha": sha,
            "name": name,
            "status": status,
            "conclusion": conclusion,
        }
        if steps is not None:
            payload["steps"] = steps
        return payload

    def _fake_git(self, *args):
        if args[0] == "rev-parse":
            target = args[1]
            if target.endswith("^{tree}"):
                return self.trees[target[:-7]]
            return target
        if args[:3] == ("rev-list", "--first-parent", "--reverse"):
            return "\n".join(self.full_span)
        raise AssertionError(f"Unexpected git command: {args}")

    def test_supersedes_when_later_passing_push_ci_passes_every_failed_job(self):
        failed_run = self._run_payload(run_id=101, sha=self.failed, conclusion="failure", suite_id=901)
        later_run = self._run_payload(run_id=102, sha=self.later, conclusion="success", suite_id=902)
        routes = {
            f"actions/workflows/ci.yml/runs?head_sha={self.failed}&event=push&per_page=1": {"workflow_runs": [failed_run]},
            f"actions/workflows/ci.yml/runs?head_sha={self.later}&event=push&per_page=1": {"workflow_runs": [later_run]},
            "actions/runs/101/attempts/1/jobs?per_page=100&page=1": {
                "total_count": 4,
                "jobs": [
                    self._job(run_id=101, sha=self.failed, name="Changed components", conclusion="success"),
                    self._job(run_id=101, sha=self.failed, name="Studio browser project (phone-webkit)", conclusion="failure"),
                    self._job(run_id=101, sha=self.failed, name="Studio browser tests (sandbox)", conclusion="failure"),
                    self._job(run_id=101, sha=self.failed, name="CI", conclusion="failure"),
                ],
            },
            "actions/runs/102/attempts/1/jobs?per_page=100&page=1": {
                "total_count": 4,
                "jobs": [
                    self._job(run_id=102, sha=self.later, name="Changed components", conclusion="success"),
                    self._job(run_id=102, sha=self.later, name="Studio browser project (phone-webkit)", conclusion="success"),
                    self._job(run_id=102, sha=self.later, name="Studio browser tests (sandbox)", conclusion="success"),
                    self._job(run_id=102, sha=self.later, name="CI", conclusion="success"),
                ],
            },
            "actions/runs/102": later_run,
        }
        state, detail = self.gate.verify_later_ci_supersedes_failure(
            self.repo,
            self.failed,
            self.full_span,
            self.prod,
            self.later,
            fetch=lambda path: routes[path],
            git_fn=self._fake_git,
        )
        self.assertEqual(state, "superseded", detail)
        self.assertIn("Studio browser project (phone-webkit)", detail)
        self.assertIn("run 102 attempt 1", detail)

    def test_refuses_when_later_passing_push_ci_skipped_a_failed_job(self):
        failed_run = self._run_payload(run_id=101, sha=self.failed, conclusion="failure", suite_id=901)
        later_run = self._run_payload(run_id=102, sha=self.later, conclusion="success", suite_id=902)
        routes = {
            f"actions/workflows/ci.yml/runs?head_sha={self.failed}&event=push&per_page=1": {"workflow_runs": [failed_run]},
            f"actions/workflows/ci.yml/runs?head_sha={self.later}&event=push&per_page=1": {"workflow_runs": [later_run]},
            "actions/runs/101/attempts/1/jobs?per_page=100&page=1": {
                "total_count": 3,
                "jobs": [
                    self._job(run_id=101, sha=self.failed, name="Changed components", conclusion="success"),
                    self._job(run_id=101, sha=self.failed, name="Studio browser project (phone-webkit)", conclusion="failure"),
                    self._job(run_id=101, sha=self.failed, name="CI", conclusion="failure"),
                ],
            },
            "actions/runs/102/attempts/1/jobs?per_page=100&page=1": {
                "total_count": 3,
                "jobs": [
                    self._job(run_id=102, sha=self.later, name="Changed components", conclusion="success"),
                    self._job(run_id=102, sha=self.later, name="Studio browser project (phone-webkit)", conclusion="skipped"),
                    self._job(run_id=102, sha=self.later, name="CI", conclusion="success"),
                ],
            },
            "actions/runs/102": later_run,
        }
        state, detail = self.gate.verify_later_ci_supersedes_failure(
            self.repo,
            self.failed,
            self.full_span,
            self.prod,
            self.later,
            fetch=lambda path: routes[path],
            git_fn=self._fake_git,
        )
        self.assertEqual(state, "failed")
        self.assertIn("Studio browser project (phone-webkit)", detail)

    def test_refuses_when_changed_components_failed_on_earlier_commit(self):
        failed_run = self._run_payload(run_id=101, sha=self.failed, conclusion="failure", suite_id=901)
        routes = {
            f"actions/workflows/ci.yml/runs?head_sha={self.failed}&event=push&per_page=1": {"workflow_runs": [failed_run]},
            "actions/runs/101/attempts/1/jobs?per_page=100&page=1": {
                "total_count": 2,
                "jobs": [
                    self._job(run_id=101, sha=self.failed, name="Changed components", conclusion="failure"),
                    self._job(run_id=101, sha=self.failed, name="CI", conclusion="failure"),
                ],
            },
        }
        state, detail = self.gate.verify_later_ci_supersedes_failure(
            self.repo,
            self.failed,
            self.full_span,
            self.prod,
            self.later,
            fetch=lambda path: routes[path],
            git_fn=self._fake_git,
        )
        self.assertEqual(state, "failed")
        self.assertIn("Changed components", detail)

    def test_refuses_when_repo_checks_commit_scoped_gitleaks_step_did_not_pass(self):
        failed_run = self._run_payload(run_id=101, sha=self.failed, conclusion="failure", suite_id=901)
        later_run = self._run_payload(run_id=102, sha=self.later, conclusion="success", suite_id=902)
        routes = {
            f"actions/workflows/ci.yml/runs?head_sha={self.failed}&event=push&per_page=1": {"workflow_runs": [failed_run]},
            f"actions/workflows/ci.yml/runs?head_sha={self.later}&event=push&per_page=1": {"workflow_runs": [later_run]},
            "actions/runs/101/attempts/1/jobs?per_page=100&page=1": {
                "total_count": 2,
                "jobs": [
                    self._job(
                        run_id=101,
                        sha=self.failed,
                        name="Repo checks",
                        conclusion="failure",
                        steps=[{"name": "Scan the commits this change adds", "status": "completed", "conclusion": "failure"}],
                    ),
                    self._job(run_id=101, sha=self.failed, name="CI", conclusion="failure"),
                ],
            },
        }
        state, detail = self.gate.verify_later_ci_supersedes_failure(
            self.repo,
            self.failed,
            self.full_span,
            self.prod,
            self.later,
            fetch=lambda path: routes[path],
            git_fn=self._fake_git,
        )
        self.assertEqual(state, "failed")
        self.assertIn("Scan the commits this change adds", detail)

    def test_studio_code_health_contract_step_requires_later_contract_or_full_backend(self):
        failed_run = self._run_payload(run_id=101, sha=self.failed, conclusion="failure", suite_id=901)
        later_run = self._run_payload(run_id=102, sha=self.later, conclusion="success", suite_id=902)
        failed_jobs_payload = {
            "total_count": 2,
            "jobs": [
                self._job(
                    run_id=101,
                    sha=self.failed,
                    name="Studio code health",
                    conclusion="failure",
                    steps=[{"name": "Cross-component backend contract tests", "status": "completed", "conclusion": "failure"}],
                ),
                self._job(run_id=101, sha=self.failed, name="CI", conclusion="failure"),
            ],
        }
        # Later run skipped the conditional contract step and did not run full backend: must refuse.
        routes_skipped = {
            f"actions/workflows/ci.yml/runs?head_sha={self.failed}&event=push&per_page=1": {"workflow_runs": [failed_run]},
            f"actions/workflows/ci.yml/runs?head_sha={self.later}&event=push&per_page=1": {"workflow_runs": [later_run]},
            "actions/runs/101/attempts/1/jobs?per_page=100&page=1": failed_jobs_payload,
            "actions/runs/102/attempts/1/jobs?per_page=100&page=1": {
                "total_count": 2,
                "jobs": [
                    self._job(
                        run_id=102,
                        sha=self.later,
                        name="Studio code health",
                        conclusion="success",
                        steps=[{"name": "Cross-component backend contract tests", "status": "completed", "conclusion": "skipped"}],
                    ),
                    self._job(run_id=102, sha=self.later, name="CI", conclusion="success"),
                ],
            },
            "actions/runs/102": later_run,
        }
        state, detail = self.gate.verify_later_ci_supersedes_failure(
            self.repo, self.failed, self.full_span, self.prod, self.later,
            fetch=lambda path: routes_skipped[path], git_fn=self._fake_git,
        )
        self.assertEqual(state, "failed")
        self.assertIn("Cross-component backend contract tests", detail)

        # Later run passed both backend shards: supersedes cleanly.
        routes_backend = dict(routes_skipped)
        routes_backend["actions/runs/102/attempts/1/jobs?per_page=100&page=1"] = {
            "total_count": 4,
            "jobs": [
                self._job(run_id=102, sha=self.later, name="Studio code health", conclusion="success", steps=[]),
                self._job(run_id=102, sha=self.later, name="Studio backend (1/2)", conclusion="success"),
                self._job(run_id=102, sha=self.later, name="Studio backend (2/2)", conclusion="success"),
                self._job(run_id=102, sha=self.later, name="CI", conclusion="success"),
            ],
        }
        state, detail = self.gate.verify_later_ci_supersedes_failure(
            self.repo, self.failed, self.full_span, self.prod, self.later,
            fetch=lambda path: routes_backend[path], git_fn=self._fake_git,
        )
        self.assertEqual(state, "superseded", detail)

    def test_returns_waiting_and_defers_when_later_push_ci_is_still_running(self):
        failed_run = self._run_payload(run_id=101, sha=self.failed, conclusion="failure", suite_id=901)
        later_run = self._run_payload(run_id=102, sha=self.later, conclusion="", status="in_progress", suite_id=902)
        routes = {
            f"actions/workflows/ci.yml/runs?head_sha={self.failed}&event=push&per_page=1": {"workflow_runs": [failed_run]},
            f"actions/workflows/ci.yml/runs?head_sha={self.later}&event=push&per_page=1": {"workflow_runs": [later_run]},
            "actions/runs/101/attempts/1/jobs?per_page=100&page=1": {
                "total_count": 2,
                "jobs": [
                    self._job(run_id=101, sha=self.failed, name="Studio browser project (phone-webkit)", conclusion="failure"),
                    self._job(run_id=101, sha=self.failed, name="CI", conclusion="failure"),
                ],
            },
        }
        state, detail = self.gate.verify_later_ci_supersedes_failure(
            self.repo, self.failed, self.full_span, self.prod, self.later,
            fetch=lambda path: routes[path], git_fn=self._fake_git,
        )
        self.assertEqual(state, "waiting")
        self.assertIn("still running", detail)

        # In main() with --defer-pending, this defers cleanly instead of failing.
        def ci(repo, sha):
            return ("completed", "failure") if sha == self.failed else ("in_progress", "")

        with (
            patch.object(self.gate, "_write_github_output") as output,
            patch.object(self.gate, "git", side_effect=self._fake_git),
            patch.object(self.gate, "production_commit", return_value=self.prod),
            patch.object(self.gate, "commits_to_check", return_value=(self.full_span, "span")),
            patch.object(self.gate, "ci_state", side_effect=ci),
            patch.object(self.gate, "verify_later_ci_supersedes_failure", return_value=("waiting", "later CI running")),
            patch.object(sys, "argv", ["gate", "--repo", self.repo, "--head", self.later, "--defer-pending"]),
        ):
            self.assertEqual(self.gate.main(), 0)
            output.assert_called_once_with("deferred", "true")

    def test_refuses_when_no_later_commit_exists(self):
        state, detail = self.gate.verify_later_ci_supersedes_failure(
            self.repo,
            self.later,
            self.full_span,
            self.prod,
            self.later,
            fetch=lambda path: (_ for _ in ()).throw(AssertionError(f"Unexpected fetch {path}")),
            git_fn=self._fake_git,
        )
        self.assertEqual(state, "failed")
        self.assertIn("No later commit", detail)

    def test_refuses_when_later_run_changed_attempt_during_toctou_reread(self):
        failed_run = self._run_payload(run_id=101, sha=self.failed, conclusion="failure", suite_id=901)
        later_run = self._run_payload(run_id=102, sha=self.later, conclusion="success", attempt=1, suite_id=902)
        later_run_reread = self._run_payload(run_id=102, sha=self.later, conclusion="in_progress", status="in_progress", attempt=2, suite_id=902)
        routes = {
            f"actions/workflows/ci.yml/runs?head_sha={self.failed}&event=push&per_page=1": {"workflow_runs": [failed_run]},
            f"actions/workflows/ci.yml/runs?head_sha={self.later}&event=push&per_page=1": {"workflow_runs": [later_run]},
            "actions/runs/101/attempts/1/jobs?per_page=100&page=1": {
                "total_count": 2,
                "jobs": [
                    self._job(run_id=101, sha=self.failed, name="Studio browser project (phone-webkit)", conclusion="failure"),
                    self._job(run_id=101, sha=self.failed, name="CI", conclusion="failure"),
                ],
            },
            "actions/runs/102/attempts/1/jobs?per_page=100&page=1": {
                "total_count": 2,
                "jobs": [
                    self._job(run_id=102, sha=self.later, name="Studio browser project (phone-webkit)", conclusion="success"),
                    self._job(run_id=102, sha=self.later, name="CI", conclusion="success"),
                ],
            },
            "actions/runs/102": later_run_reread,
        }
        state, detail = self.gate.verify_later_ci_supersedes_failure(
            self.repo,
            self.failed,
            self.full_span,
            self.prod,
            self.later,
            fetch=lambda path: routes[path],
            git_fn=self._fake_git,
        )
        self.assertEqual(state, "waiting")
        self.assertIn("Studio browser project (phone-webkit)", detail)

    def test_main_accepts_superseded_failure_and_revalidates_before_exit(self):
        calls = []

        def fake_supersede(repo, sha, all_checked, production, head_sha, cache=None):
            calls.append(sha)
            return "superseded", "failed jobs passed on later push CI"

        def ci(repo, sha):
            return ("completed", "failure") if sha == self.failed else ("completed", "success")

        with (
            patch.object(self.gate, "_write_github_output") as output,
            patch.object(self.gate, "git", side_effect=self._fake_git),
            patch.object(self.gate, "production_commit", return_value=self.prod),
            patch.object(self.gate, "commits_to_check", return_value=(self.full_span, "span")),
            patch.object(self.gate, "ci_state", side_effect=ci),
            patch.object(self.gate, "verify_later_ci_supersedes_failure", side_effect=fake_supersede),
            patch.object(sys, "argv", ["gate", "--repo", self.repo, "--head", self.later, "--timeout", "60"]),
        ):
            self.assertEqual(self.gate.main(), 0)
            output.assert_called_once_with("recovery_checkpoint", "false")
        # Checked once in the main loop and once again in final TOCTOU revalidation.
        self.assertEqual(calls, [self.failed, self.failed])

    def test_ci_postgres_shard_verification_failure_requires_later_pg_verify_execution(self):
        failed_run = self._run_payload(run_id=101, sha=self.failed, conclusion="failure", suite_id=901)
        later_run = self._run_payload(run_id=102, sha=self.later, conclusion="success", suite_id=902)
        failed_jobs_payload = {
            "total_count": 3,
            "jobs": [
                self._job(run_id=101, sha=self.failed, name="Studio backend Postgres (1/2)", conclusion="success"),
                self._job(run_id=101, sha=self.failed, name="Studio backend Postgres (2/2)", conclusion="success"),
                self._job(
                    run_id=101,
                    sha=self.failed,
                    name="CI",
                    conclusion="failure",
                    steps=[
                        {"name": "Require every selected job to succeed", "status": "completed", "conclusion": "success"},
                        {"name": "Verify exact Postgres shard coverage and observations", "status": "completed", "conclusion": "failure"},
                    ],
                ),
            ],
        }
        # Later docs-only run skips Postgres shard verification: must refuse.
        routes_docs_only = {
            f"actions/workflows/ci.yml/runs?head_sha={self.failed}&event=push&per_page=1": {"workflow_runs": [failed_run]},
            f"actions/workflows/ci.yml/runs?head_sha={self.later}&event=push&per_page=1": {"workflow_runs": [later_run]},
            "actions/runs/101/attempts/1/jobs?per_page=100&page=1": failed_jobs_payload,
            "actions/runs/102/attempts/1/jobs?per_page=100&page=1": {
                "total_count": 1,
                "jobs": [
                    self._job(
                        run_id=102,
                        sha=self.later,
                        name="CI",
                        conclusion="success",
                        steps=[
                            {"name": "Require every selected job to succeed", "status": "completed", "conclusion": "success"},
                            {"name": "Verify exact Postgres shard coverage and observations", "status": "completed", "conclusion": "skipped"},
                        ],
                    ),
                ],
            },
            "actions/runs/102": later_run,
        }
        state, detail = self.gate.verify_later_ci_supersedes_failure(
            self.repo, self.failed, self.full_span, self.prod, self.later,
            fetch=lambda path: routes_docs_only[path], git_fn=self._fake_git,
        )
        self.assertEqual(state, "failed")
        self.assertIn("Verify exact Postgres shard coverage and observations", detail)

        # Later backend run actually executes and passes Postgres shard verification: supersedes cleanly.
        routes_backend = dict(routes_docs_only)
        routes_backend["actions/runs/102/attempts/1/jobs?per_page=100&page=1"] = {
            "total_count": 3,
            "jobs": [
                self._job(run_id=102, sha=self.later, name="Studio backend Postgres (1/2)", conclusion="success"),
                self._job(run_id=102, sha=self.later, name="Studio backend Postgres (2/2)", conclusion="success"),
                self._job(
                    run_id=102,
                    sha=self.later,
                    name="CI",
                    conclusion="success",
                    steps=[
                        {"name": "Require every selected job to succeed", "status": "completed", "conclusion": "success"},
                        {"name": "Verify exact Postgres shard coverage and observations", "status": "completed", "conclusion": "success"},
                    ],
                ),
            ],
        }
        state, detail = self.gate.verify_later_ci_supersedes_failure(
            self.repo, self.failed, self.full_span, self.prod, self.later,
            fetch=lambda path: routes_backend[path], git_fn=self._fake_git,
        )
        self.assertEqual(state, "superseded", detail)

    def test_deploy_hosted_notify_deduplicates_open_alert_issues(self):
        text = (SCRIPTS_DIR.parent / "workflows" / "deploy-hosted.yml").read_text(encoding="utf-8")
        notify = text[text.index("\n  notify:\n"):]
        self.assertIn("gh issue list --repo \"$GITHUB_REPOSITORY\" --state open", notify)
        self.assertIn("gh issue comment \"$existing\" --repo \"$GITHUB_REPOSITORY\"", notify)
        self.assertIn("gh issue create --repo \"$GITHUB_REPOSITORY\"", notify)


if __name__ == "__main__":
    unittest.main()
