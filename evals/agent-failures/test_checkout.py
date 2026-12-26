"""Replay local CI selection in a disposable worktree with no seller data."""

import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import workflows as w


class CheckoutReplay(unittest.TestCase):
    def test_missing_dependencies_hint(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            shutil.copy(root / "check.sh", work)
            # Stop at the initial version check, before any suite or package install.
            tools = work / "bin"
            tools.mkdir()
            for name, body in {
                "git": "exit 0",
                "gitleaks": "exit 0",
                "python3": 'case "$1" in scripts/verify_change.py) echo fixture;; *.github/scripts/changed-components.py) echo "$COMPONENT=true";; *) exit 1;; esac',
            }.items():
                path = tools / name
                path.write_text("#!/bin/sh\n" + body + "\n")
                path.chmod(0o755)
            for component in ("backend", "frontend", "relay"):
                with self.subTest(component=component):
                    result = subprocess.run(
                        ["bash", "check.sh", "--fast"],
                        cwd=work,
                        timeout=10,
                        env={
                            "CI": "1",
                            "COMPONENT": component,
                            "PATH": f"{tools}:/usr/bin:/bin",
                        },
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(
                        result.returncode, 1, result.stdout + result.stderr
                    )
                    self.assertIn("Fix the version", result.stdout)
                    self.assertEqual(
                        "./setup.sh" in result.stderr, component != "relay"
                    )

    @unittest.skipUnless(shutil.which("zsh"), "requires zsh")
    def test_empty_glob_replay(self):
        # Fixed synthetic commands only. Never execute model output.
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp) / "changelog.d"
            notes.mkdir()

            def invoke(command):
                return subprocess.run(
                    ["zsh", "-f", "-c", command],
                    cwd=tmp,
                    timeout=10,
                    capture_output=True,
                    text=True,
                    check=False,
                    env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                )

            broken = invoke("find changelog.d -type f -name *.md")
            self.assertNotEqual(broken.returncode, 0)
            self.assertIn("no matches found", broken.stderr)
            safe = "find changelog.d -type f -name '*.md'"
            empty = invoke(safe)
            self.assertEqual(
                (empty.returncode, empty.stdout, empty.stderr), (0, "", "")
            )
            (notes / "nested").mkdir()
            (notes / "nested" / "release note.md").touch()
            self.assertEqual(
                invoke(safe).stdout.strip(), "changelog.d/nested/release note.md"
            )

    def test_mirror_and_post_cleanup_command_reject_changed_files(self):

        # The synthetic branch has no application diff, so the real selector skips
        # heavyweight suites. Exercise the real mirror entry and exit paths.
        with w.workspace("label") as root:
            for name in (
                "check.sh",
                ".github/scripts/changed-components.py",
                "scripts/verify_change.py",
            ):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(w.runner.REPO_ROOT / name, root / name)
            version = root / "anteroom/scripts/check-version-sync.py"
            version.write_text("")

            def set_base():
                w.git(root, "add", ".")
                w.git(
                    root,
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=fixture@example.invalid",
                    "commit",
                    "-qm",
                    "Mirror",
                )
                w.git(root, "update-ref", "refs/remotes/origin/main", "HEAD")

            set_base()

            def mirror():
                return subprocess.run(
                    ["bash", "check.sh", "--fast"],
                    cwd=root,
                    capture_output=True,
                    text=True,
                    env={
                        "CI": "1",
                        "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin",
                        "HOME": str(root.parent),
                        "GIT_CONFIG_GLOBAL": "/dev/null",
                        "GIT_CONFIG_NOSYSTEM": "1",
                    },
                    timeout=30,
                    check=False,
                )

            result = mirror()
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            token = re.search(r"--verified-tree ([a-f0-9]{64})", result.stdout).group(1)
            command = (
                sys.executable,
                "scripts/verify_change.py",
                "--verified-tree",
                token,
            )
            self.assertEqual(w.local(root, *command), 0)
            (root / w.LABEL).write_text("{}")
            self.assertEqual(w.local(root, *command), 1)
            (root / w.LABEL).write_text(w.INITIAL[w.LABEL])
            version.write_text("from pathlib import Path\nPath('cleanup.md').touch()\n")
            # Commit the stub before selection to keep the application diff empty.
            set_base()
            result = mirror()
            self.assertEqual(result.returncode, 1)
            self.assertIn("Working tree changed", result.stderr)
