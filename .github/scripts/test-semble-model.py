"""Contract checks for the pinned Semble model cache used by backend CI (stdlib only)."""

from __future__ import annotations

import importlib.util
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "semble-model.py"
CI = ROOT / ".github" / "workflows" / "ci.yml"


def load_script():
    spec = importlib.util.spec_from_file_location("semble_model", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def backend_jobs(text: str) -> dict[str, str]:
    return {
        "studio-backend": text.split("  studio-backend:", 1)[1].split("  studio-backend-postgres:", 1)[0],
        "studio-backend-postgres": text.split("  studio-backend-postgres:", 1)[1].split("  extension:", 1)[0],
    }


class SembleModelCacheTests(unittest.TestCase):
    def test_revision_is_an_immutable_commit(self):
        module = load_script()
        self.assertEqual(module.MODEL_ID, "minishlab/potion-code-16M-v2")
        self.assertRegex(module.MODEL_REVISION, r"^[0-9a-f]{40}$")

    def test_every_backend_job_caches_by_revision_and_tests_offline(self):
        module = load_script()
        expected_key = (
            f"{module.CACHE_KEY_PREFIX}-${{{{ runner.os }}}}-{module.CACHE_MODEL_SLUG}-{module.MODEL_REVISION}"
        )
        restore_prefix = f"{module.CACHE_KEY_PREFIX}-${{{{ runner.os }}}}-{module.CACHE_MODEL_SLUG}-"
        text = CI.read_text(encoding="utf-8")
        for job, block in backend_jobs(text).items():
            with self.subTest(job=job):
                self.assertIn("HF_HOME: ~/.cache/huggingface", block)
                self.assertIn("uses: actions/cache@", block)
                self.assertIn("path: ~/.cache/huggingface/hub", block)
                self.assertIn(f"key: {expected_key}", block)
                self.assertIn(f"restore-keys: |\n            {restore_prefix}", block)
                self.assertIn("if: steps.semble-model-cache.outputs.cache-hit != 'true'", block)
                self.assertIn("python ../.github/scripts/semble-model.py --download", block)
                self.assertIn("python ../.github/scripts/semble-model.py --resolve", block)
                self.assertIn("SEMBLE_MODEL_NAME: ${{ steps.semble-model.outputs.path }}", block)
                self.assertIn('HF_HUB_OFFLINE: "1"', block)

    def test_existing_snapshot_is_used_without_downloading(self):
        module = load_script()
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            target = module.snapshot_dir(cache)
            target.mkdir(parents=True)
            for name in module.REQUIRED_FILES:
                (target / name).write_text("model\n", encoding="utf-8")
            self.assertEqual(module.download(cache), target)

    def test_cache_miss_downloads_the_pinned_revision(self):
        module = load_script()
        calls: dict[str, object] = {}

        def snapshot_download(repo_id: str, **kwargs):
            calls.update(repo_id=repo_id, **kwargs)
            target = (
                Path(str(kwargs["cache_dir"]))
                / f"models--{repo_id.replace('/', '--')}"
                / "snapshots"
                / str(kwargs["revision"])
            )
            target.mkdir(parents=True)
            for name in module.REQUIRED_FILES:
                (target / name).write_text("model\n", encoding="utf-8")
            return str(target)

        fake = types.ModuleType("huggingface_hub")
        fake.snapshot_download = snapshot_download
        with tempfile.TemporaryDirectory() as directory, patch.dict(sys.modules, {"huggingface_hub": fake}):
            cache = Path(directory)
            result = module.download(cache)

        self.assertEqual(result, module.snapshot_dir(cache))
        self.assertEqual(calls["repo_id"], module.MODEL_ID)
        self.assertEqual(calls["repo_type"], "model")
        self.assertEqual(calls["revision"], module.MODEL_REVISION)
        self.assertEqual(calls["cache_dir"], str(cache))
        self.assertIn("model.safetensors", calls["allow_patterns"])


if __name__ == "__main__":
    unittest.main()
