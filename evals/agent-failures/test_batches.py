"""Exercise quota handling without launching any providers."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import workflows as w


class Batches(unittest.TestCase):
    def test_quota_stops_queued_jobs_and_preserves_completed_results(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(w.runner, "DEFAULT_OUT_ROOT", Path(tmp)),
            patch.object(w.shutil, "which", return_value="codex"),
            patch.object(
                sys,
                "argv",
                [
                    "workflows.py",
                    "--only",
                    "interrupt",
                    "--reps",
                    "4",
                    "--workers",
                    "1",
                    "--variant",
                    "quota-test",
                ],
            ),
            patch.object(w, "run", return_value={"error": "quota"}) as run,
        ):
            self.assertEqual(w.main(), 2)
            self.assertEqual(run.call_count, 1)
            out = Path(tmp) / "execution/codex/quota-test"
            self.assertEqual(
                json.loads((out / "interrupt-0.json").read_text())["error"], "quota"
            )
            self.assertFalse((out / "interrupt-1.json").exists())
