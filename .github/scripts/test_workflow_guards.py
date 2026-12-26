"""Exercise release workflow shell steps offline with synthetic inputs."""

import fnmatch
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[2]


def step(workflow, name):
    source = (ROOT / f".github/workflows/{workflow}.yml").read_text()
    body = source.split(f"- name: {name}\n", 1)[1].split("run: |\n", 1)[1]
    return textwrap.dedent(re.split(r"\n {0,8}\S", body, maxsplit=1)[0])


class WorkflowGuards(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def stub(self, name, body):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)

    def shell(self, body, **env):
        return subprocess.run(
            ["bash", "-e", "-c", body], cwd=self.root, text=True, capture_output=True,
            env={"PATH": f"{self.root}:{os.environ['PATH']}", "RUNNER_TEMP": str(self.root),
                 "GITHUB_OUTPUT": str(self.root / "output"), "GITHUB_REPOSITORY": "test/project", **env},
        )

    def test_bridge_errors_do_not_skip(self):
        body = step("chrome-web-store", "Check whether the Bridge changed")
        script = ".github/scripts/chrome-web-store.py"
        (self.root / script).parent.mkdir(parents=True)
        (self.root / script).write_bytes((ROOT / script).read_bytes())
        (self.root / "python3").symlink_to(sys.executable)
        self.stub("git", 'case "$1" in diff) exit 1;; *) echo "tip parent";; esac')
        self.stub("gh", "exit 1")
        for event in ("workflow_run", "schedule"):
            with self.subTest(event=event):
                result = self.shell(body, EVENT_NAME=event, TARGET_SHA="tip")
                self.assertNotEqual(result.returncode, 0)
        self.stub("git", 'if [ "$1" != diff ]; then echo "tip parent"; fi')
        self.stub("gh", """echo '{"workflow_runs":[]}'""")
        for event in ("workflow_run", "schedule"):
            result = self.shell(body, EVENT_NAME=event, TARGET_SHA="tip")
            self.assertEqual(result.returncode, 0, result.stderr)
        self.stub("git", 'case "$1" in diff) printf anteroom-extension/background.js;; *) echo "tip parent";; esac')
        self.stub("gh", """echo '{"workflow_runs":[{"id":1,"head_sha":"tip","head_branch":"main",
          "event":"push","path":".github/workflows/ci.yml","status":"completed","conclusion":"success"}]}'""")
        for event in ("workflow_run", "schedule", "workflow_dispatch"):
            result = self.shell(body, EVENT_NAME=event, TARGET_SHA="tip")
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "output").read_text().splitlines(), ["run=false"] * 2 + ["run=true"] * 3)

    def test_history_scan(self):
        body = step("ci", "Scan the commits this change adds")
        self.stub("gitleaks", 'echo "$@"')
        self.stub("git", 'exit "$GIT_STATUS"')
        for event, tip in (("push", "new"), ("merge_group", "HEAD")):
            for status in ("0", "1"):
                with self.subTest(event=event, status=status):
                    result = self.shell(body, GITHUB_EVENT_NAME=event, AFTER="new", BEFORE="old",
                                        MERGE_GROUP_BASE="old", GIT_STATUS=status)
                    if status == "1":
                        self.assertNotEqual(result.returncode, 0)
                    else:
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertIn(f"--log-opts=-m old..{tip} ", result.stdout)

    def test_discovery_failure_never_runs_pytest(self):
        body = step("ci", "Run code health checks in parallel").replace("${{ runner.temp }}", "$RUNNER_TEMP")
        for tool in ("basedpyright", "lint-imports", "ruff"):
            self.stub(".venv/bin/" + tool, "exit 0")
        self.stub(".venv/bin/python", """case "$1" in
          *source-contract-tests.py) echo partial; exit 7;;
          -m) touch pytest-ran;;
        esac""")
        # macOS Bash 3 lacks the runner's mapfile builtin.
        body = 'if ! type mapfile >/dev/null 2>&1; then mapfile() { cat >/dev/null; }; fi\n' + body
        result = self.shell(body, RUN_SOURCE_CONTRACTS="true")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertFalse((self.root / "pytest-ran").exists())

    def test_deploy_alert_paginates_and_never_creates_on_error(self):
        body = step("deploy-hosted", "Notify owner with failed step and recovery instructions")
        self.stub("gh", """case "$*" in
          *actions/runs*) exit 0;;
          *--paginate*) [ "$FAIL" != lookup ] || exit 1
            echo '[[],[{"number":82,"title":"Hosted deploy failed","body":"Candidate: abc."}]]';;
          "issue comment 82 "*) echo comment; [ "$FAIL" != comment ];;
          "issue create "*) echo create;;
          *) echo '[]';;
        esac""")
        result = self.shell(body, CANDIDATE="new")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("create", result.stdout)
        for failure in ("", "lookup", "comment"):
            with self.subTest(failure=failure):
                result = self.shell(body, CANDIDATE="abc", FAIL=failure)
                self.assertNotIn("create", result.stdout)
                self.assertEqual(result.returncode == 0, not failure, result.stderr)
                if not failure:
                    self.assertIn("comment", result.stdout)

    def test_image_validation_covers_local_copy_inputs(self):
        workflow = (ROOT / ".github/workflows/hosted-image-validation.yml").read_text()
        paths = re.findall(r"^      - '([^']+)'", workflow.split("  workflow_dispatch:")[0], re.M)
        for line in (ROOT / "deploy/fly/Dockerfile").read_text().splitlines():
            if line.startswith("COPY ") and "--from=" not in line:
                for source in line.split()[1:-1]:
                    path = source + "nested/input" if source.endswith("/") else source
                    self.assertTrue(any(fnmatch.fnmatchcase(path, pattern) for pattern in paths), source)


if __name__ == "__main__":
    unittest.main()
