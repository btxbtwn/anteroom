"""Run the real container boundary against a disposable Git repository."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RUNNER = Path(__file__).with_name("agent_task.py").resolve()


class AgentTask(unittest.TestCase):
    def test_isolation_and_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            env.update(HOME=tmp, GIT_CONFIG_NOSYSTEM="1", FAKE_SECRET="private")

            config = root / ".docker"
            config.mkdir()
            env["DOCKER_CONFIG"] = str(config)
            proxy = {"httpProxy": "http://fake:fake@proxy.invalid"}
            (config / "config.json").write_text(
                json.dumps({"proxies": {"default": proxy}})
            )

            def git(*args, **kwargs):
                subprocess.run(["git", *args], cwd=root, env=env, check=True, **kwargs)

            git("init", "-q")
            (root / "item").write_text("before\n")
            git("add", "item")
            git(
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "fixture",
            )
            (root / ".env").write_text("fake")
            (root / "item").write_text("local change\n")
            command = [
                sys.executable,
                str(RUNNER),
                "--worker",
                'test ! -e .git && test ! -e .env && test -z "$FAKE_SECRET$HTTP_PROXY$http_proxy" && test ! -e /sys/class/net/eth0 && echo after > item',
                "--check",
                'test "$(cat item)" = after && ! touch changed',
                "--review",
                'grep -q "^+after" && ! touch changed',
            ]

            def run(*args):
                return subprocess.run(
                    args, env=env, cwd=root, capture_output=True, check=False
                )

            result = run(*command)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b"+after", result.stdout)
            self.assertEqual((root / "item").read_text(), "local change\n")
            git("restore", "item")
            git("apply", "-p2", "--check", "-", input=result.stdout)
            slow = command.copy()
            slow[-5] = "sleep 30"
            result = run(*slow, "--timeout", "2")
            self.assertIn(b"TimeoutExpired", result.stderr)
            self.assertEqual(result.stdout, b"")
            for pos in (-1, -3, -5):
                failing = command.copy()
                failing[pos] = "exit 7"
                result = run(*failing)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, b"")


if __name__ == "__main__":
    unittest.main()
