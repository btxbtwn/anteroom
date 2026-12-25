"""The parallel scan must fail on invalid input and resolve callers across shards."""
import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(importlib.util.find_spec("vulture") is not None, "vulture is only installed in the lint extra")
class DeadCodeScanTest(unittest.TestCase):
    def test_dead_code_scan(self):
        with tempfile.TemporaryDirectory() as directory:
            self.check_scan(Path(directory))

    def check_scan(self, tmp_path):
        root = Path(__file__).resolve().parents[1]
        script = tmp_path / "scripts/check-dead-code.py"
        script.parent.mkdir()
        shutil.copyfile(root / "scripts" / script.name, script)
        source = tmp_path / "server/anteroom/sample.py"
        source.parent.mkdir(parents=True)
        tests = tmp_path / "server/tests"
        tests.mkdir()
        allowlist = tmp_path / "server/dead_code_allowlist.py"
        allowlist.write_text("callback()\n")
        (tests / "test_sample.py").write_text("called_from_tests()\n")

        def scan():
            return subprocess.run(
                [sys.executable, str(script)], cwd=tmp_path, text=True, capture_output=True, timeout=60,
            )

        source.write_text("def called_from_tests(): pass\ndef callback(): pass\ndef forgotten(): pass\n")
        result = scan()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("unused function 'forgotten'", result.stdout)
        self.assertNotIn("called_from_tests", result.stdout)
        self.assertNotIn("callback", result.stdout)

        allowlist.write_text("callback()\nforgotten()\n")
        result = scan()
        self.assertEqual(result.returncode, 0, result.stderr)

        source.write_text("def broken(")
        result = scan()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("sample.py", result.stderr)


if __name__ == "__main__":
    unittest.main()
