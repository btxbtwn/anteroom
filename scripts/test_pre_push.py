"""Exercise the installed Git hook locally without contacting a remote."""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SETUP = Path(__file__).resolve().with_name("setup-agent-tools.sh")


class PrePush(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "test repo"
        self.root.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(
            HOME=tmp.name, GIT_CONFIG_NOSYSTEM="1", XDG_CONFIG_HOME=tmp.name
        )
        self.git("init", "-q")
        scripts = self.root / "scripts"
        scripts.mkdir()
        for name in ("pre-push", SETUP.name):
            shutil.copy(SETUP.with_name(name), scripts)
        self.setup_script = scripts / SETUP.name
        self.git("init", "--bare", "-q", "../remote.git")
        self.git("remote", "add", "origin", "../remote.git")
        self.check = self.root / "check.sh"
        self.check.write_text("#!/bin/sh\nexit 1\n")
        (self.root / ".gitleaks.toml").write_text(
            '[[rules]]\nid = "fixture"\ndescription = "Synthetic test marker"\n'
            'regex = "FORBIDDEN_TEST_MARKER"\n'
        )
        self.check.chmod(0o755)
        self.git("add", "check.sh", "scripts", ".gitleaks.toml")
        self.git(
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "fixture",
        )
        self.head = self.git("rev-parse", "HEAD").stdout.strip()
        self.git("update-ref", "refs/remotes/origin/main", self.head)

    def run_cmd(self, *args, ok=True, stdin=None):
        result = subprocess.run(
            args,
            cwd=self.root,
            check=False,
            env=self.env,
            text=True,
            input=stdin,
            capture_output=True,
        )
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result

    def git(self, *args, **kwargs):
        return self.run_cmd("git", *args, **kwargs)

    def install(self, ok=True):
        self.run_cmd("bash", self.setup_script, "--pre-push", ok=ok)

    def push(self, target="topic", oid=None, ok=True):
        hook = self.root / ".git/anteroom-hooks/pre-push"
        data = f"HEAD {oid or self.head} refs/heads/{target} {'0' * 40}\n"
        return self.run_cmd(hook, "origin", "../remote.git", stdin=data, ok=ok)

    def test_normal_setup_installs_hook(self):
        shutil.copy(SETUP.parents[1] / "setup.sh", self.root)
        app = self.root / "anteroom/scripts"
        app.mkdir(parents=True)
        setup = app / "setup.sh"
        setup.write_text("#!/bin/sh\nexit 0\n")
        setup.chmod(0o755)
        self.run_cmd("./setup.sh")
        self.assertTrue((self.root / ".git/anteroom-hooks/pre-push").is_file())

    def test_gate(self):
        self.install()
        self.install()
        self.git("push", "--dry-run", "origin", "HEAD:refs/heads/topic")
        self.git("push", "--dry-run", "origin", "HEAD:refs/heads/main", ok=False)
        self.push("main", oid="0" * 40, ok=False)
        self.push(oid="1" * 40, ok=False)
        self.push(oid="0" * 40)
        self.push()
        (self.root / "untracked").touch()
        self.push()

    def test_outgoing_history_including_removed_secret(self):
        self.install()
        for text in ("FORBIDDEN_TEST_MARKER", "clean"):
            (self.root / "file").write_text(text)
            self.git("add", "file")
            self.git(
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "edit",
            )
        tip = self.git("rev-parse", "HEAD").stdout.strip()
        self.git("push", "--dry-run", "origin", "HEAD:refs/heads/topic", ok=False)
        # Even when another ref is clean, scan the outgoing tip of every update.
        result = self.git(
            "push",
            "--dry-run",
            "origin",
            f"{self.head}:refs/heads/clean",
            f"{tip}:refs/heads/topic",
            ok=False,
        )
        self.assertIn("Secret scan failed for refs/heads/topic", result.stderr)
        self.push()
        # The remote may already contain the first commit. Only the new diff is sent.
        previous = self.git("rev-parse", "HEAD^").stdout.strip()
        self.run_cmd(
            self.root / ".git/anteroom-hooks/pre-push",
            "origin",
            "../remote.git",
            stdin=f"HEAD {tip} refs/heads/topic {previous}\n",
        )
        self.git("worktree", "add", "--detach", "../linked", "HEAD")
        self.git(
            "-C",
            "../linked",
            "push",
            "--dry-run",
            "origin",
            "HEAD:refs/heads/topic",
            ok=False,
        )
        self.assertEqual(self.git("status", "--porcelain").stdout, "")

    def test_scanner_errors_block_push(self):
        self.install()
        scanner = self.root.parent / "gitleaks"
        scanner.write_text("#!/bin/sh\nexit 2\n")
        scanner.chmod(0o755)
        self.env["PATH"] = str(scanner.parent) + os.pathsep + self.env["PATH"]
        self.push(ok=False)

    def test_missing_base(self):
        self.install()
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        self.assertIn("Fetch origin/main", self.push(ok=False).stderr)

    def test_existing_hooks(self):
        hooks = self.root.parent / "shared hooks"
        hooks.mkdir()
        self.git("config", "--global", "core.hooksPath", str(hooks))
        existing = hooks / "post-commit"
        existing.write_text("#!/bin/sh\necho kept\n")
        existing.chmod(0o755)
        self.install()
        self.assertFalse((hooks / "pre-push").exists())
        self.assertIn("kept", self.git("hook", "run", "post-commit").stderr)
        self.push()

    def test_modified_hook_survives_update(self):
        self.install()
        hook = self.root / ".git/anteroom-hooks/pre-push"
        hook.write_text("custom")
        self.install(ok=False)
        self.assertEqual(hook.read_text(), "custom")

    def test_relative_hooks_in_linked_worktree(self):
        self.git("config", "core.hooksPath", ".husky/_")
        self.git("worktree", "add", "--detach", "../linked", "HEAD")
        self.run_cmd(
            "bash", "../linked/scripts/setup-agent-tools.sh", "--pre-push", ok=False
        )
        self.assertEqual(
            self.git("config", "core.hooksPath").stdout.strip(), ".husky/_"
        )

    def test_conflict(self):
        hook = self.root / ".git/hooks/pre-push"
        hook.write_text("existing")
        self.install(ok=False)
        self.assertEqual(hook.read_text(), "existing")


class RepoAgentSkills(unittest.TestCase):
    def test_all_repo_skills_wired_and_valid(self):
        skills_dir = SETUP.with_name("agent-skills")
        skill_dirs = sorted(p.name for p in skills_dir.iterdir() if p.is_dir())
        self.assertIn("checker", skill_dirs)

        setup_text = SETUP.read_text(encoding="utf-8")
        match = re.search(r"for skill in ([^;]+); do", setup_text)
        self.assertIsNotNone(match, "Missing repo skill loop in setup-agent-tools.sh")
        wired_skills = sorted(match.group(1).split())
        self.assertEqual(wired_skills, skill_dirs)

        for name in skill_dirs:
            skill_md = skills_dir / name / "SKILL.md"
            self.assertTrue(skill_md.is_file(), f"Missing {skill_md}")
            text = skill_md.read_text(encoding="utf-8")
            fm = re.match(r"\A---\n(.*?)\n---\n", text, re.DOTALL)
            self.assertIsNotNone(fm, f"Missing YAML frontmatter in {skill_md}")
            header = fm.group(1)
            self.assertRegex(header, rf"(?m)^name:\s*{re.escape(name)}\s*$")
            self.assertRegex(header, r"(?m)^description:\s*\S+")

    def test_autopilot_checklist_exists_and_has_items(self):
        checklist = SETUP.with_name("agent-skills") / "autopilot" / "references" / "checklist.md"
        self.assertTrue(checklist.is_file(), f"Missing {checklist}")
        text = checklist.read_text(encoding="utf-8")
        self.assertIn("- [ ] ", text)
        self.assertIn("Maintenance rule", text)

    def test_setup_agent_tools_links_all_skills_and_preserves_real_dirs(self):
        skills_dir = SETUP.with_name("agent-skills")
        expected_skills = sorted(p.name for p in skills_dir.iterdir() if p.is_dir())
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            claude_skills = fake_home / ".claude" / "skills"
            gemini_skills = fake_home / ".gemini" / "config" / "skills"
            claude_skills.mkdir(parents=True)
            gemini_skills.mkdir(parents=True)

            custom_dir = claude_skills / "preflight"
            custom_dir.mkdir()
            sentinel = custom_dir / "keep.txt"
            sentinel.write_text("do not overwrite", encoding="utf-8")

            env = {**os.environ, "HOME": str(fake_home)}
            result = subprocess.run(
                ["bash", str(SETUP), "--skills-only"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)

            for skill in expected_skills:
                target = skills_dir / skill
                agents_link = fake_home / ".agents" / "skills" / skill
                gemini_link = gemini_skills / skill
                self.assertTrue(agents_link.is_symlink(), f"Expected symlink at {agents_link}")
                self.assertEqual(agents_link.resolve(), target.resolve())
                self.assertTrue(gemini_link.is_symlink(), f"Expected symlink at {gemini_link}")
                self.assertEqual(gemini_link.resolve(), target.resolve())

            self.assertFalse(custom_dir.is_symlink())
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "do not overwrite")
            self.assertIn("Skipping", result.stderr)


if __name__ == "__main__":
    unittest.main()
