"""Run the real CI changelog step against synthetic GitHub merge commits."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-C", str(root), *args],
        text=True,
        stderr=subprocess.PIPE,
    ).strip()


def release(root: Path, version: str) -> None:
    (root / "anteroom" / "VERSION").write_text(version + "\n", encoding="utf-8")
    (root / "CHANGELOG.md").write_text(
        f"# Changelog\n\n## {version} — 2026-11-01\n\n- Shipped.\n", encoding="utf-8"
    )


@pytest.fixture
def repository(tmp_path: Path) -> tuple[Path, str]:
    scripts = tmp_path / "anteroom" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("check-changelog.py", "changelog_fragments.py"):
        shutil.copy(ROOT / "anteroom" / "scripts" / name, scripts / name)
    release(tmp_path, "1.0.0")
    # The script counts untracked files; the real repository ignores bytecode.
    (tmp_path / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "Initial release")
    base = git(tmp_path, "rev-parse", "HEAD")
    git(tmp_path, "checkout", "-qb", "feature")
    notes = tmp_path / "changelog.d"
    notes.mkdir()
    (notes / "feature.md").write_text("- A seller improvement.\n", encoding="utf-8")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "Feature note")
    git(tmp_path, "checkout", "-q", "main")
    release(tmp_path, "1.0.1")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "Another PR released while feature was open")
    return tmp_path, base


def run_step(
    root: Path, event_base: str, event: str = "pull_request", head_ref: str = "feature"
) -> subprocess.CompletedProcess[str]:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    step = next(
        step for step in workflow["jobs"]["changelog"]["steps"]
        if step.get("name") == "Require a changelog entry for the version being shipped"
    )
    return subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=root,
        env={
            **os.environ,
            "BASE_SHA": event_base,
            "GITHUB_EVENT_NAME": event,
            "GITHUB_HEAD_REF": head_ref if event == "pull_request" else "",
            "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
        },
        capture_output=True,
        text=True,
    )


def test_new_base_release_is_not_a_pr_version_bump(repository: tuple[Path, str]) -> None:
    root, stale_base = repository
    git(root, "merge", "-q", "--no-ff", "feature", "-m", "Synthetic PR merge")
    result = run_step(root, stale_base)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "documents 1.0.1" in result.stdout


@pytest.mark.parametrize("change", ["version", "changelog"])
def test_pr_still_cannot_edit_release_files(repository: tuple[Path, str], change: str) -> None:
    root, stale_base = repository
    git(root, "checkout", "-qb", "bad-feature")
    if change == "version":
        release(root, "1.0.2")
    else:
        with (root / "CHANGELOG.md").open("a") as stream:
            stream.write("\n- Unauthorized release edit.\n")
    git(root, "add", ".")
    git(root, "commit", "-qm", "Edit release files in PR")
    git(root, "checkout", "-q", "main")
    git(root, "merge", "-q", "--no-ff", "bad-feature", "-m", "Synthetic PR merge")
    result = run_step(root, stale_base)
    assert result.returncode != 0
    expected = "changes VERSION (1.0.1 → 1.0.2)" if change == "version" else "edits CHANGELOG.md"
    assert expected in result.stderr


def test_release_push_needs_no_merge_parent(repository: tuple[Path, str]) -> None:
    root, _ = repository
    result = run_step(root, "", "push")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "documents 1.0.1" in result.stdout


NOTE = "- A seller improvement.\n"


def merge_pr(root: Path, branch: str, files: dict[str, str]) -> None:
    """Commit ``files`` on ``branch`` and merge it the way CI's checkout does."""
    git(root, "checkout", "-qb", branch)
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-qm", f"Work on {branch}")
    git(root, "checkout", "-q", "main")
    git(root, "merge", "-q", "--no-ff", branch, "-m", "Synthetic PR merge")


CODE = {"anteroom/server/app.py": "print('changed')\n"}


def test_studio_change_without_its_note_fails_and_names_the_file(repository: tuple[Path, str]) -> None:
    root, stale_base = repository
    merge_pr(root, "2345-fix-thing", CODE)
    result = run_step(root, stale_base, head_ref="2345-fix-thing")
    assert result.returncode != 0
    assert "does not add changelog.d/2345-fix-thing.md" in result.stderr
    assert "- Keep listing-rule loading from freezing the app." in result.stderr


@pytest.mark.parametrize("name", ["2345-fix-thing.md", "2345-fix-thing.minor.md", "2345-fix-thing.major.md"])
def test_studio_change_with_its_note_passes(repository: tuple[Path, str], name: str) -> None:
    root, stale_base = repository
    merge_pr(root, "2345-fix-thing", {**CODE, f"changelog.d/{name}": NOTE})
    result = run_step(root, stale_base, head_ref="2345-fix-thing")
    assert result.returncode == 0, result.stdout + result.stderr


def test_branch_with_slashes_uses_its_slug(repository: tuple[Path, str]) -> None:
    root, stale_base = repository
    merge_pr(root, "t3/Fix_Thing", {**CODE, "changelog.d/t3-fix-thing.md": NOTE})
    result = run_step(root, stale_base, head_ref="t3/Fix_Thing")
    assert result.returncode == 0, result.stdout + result.stderr


def test_misnamed_note_fails_with_the_rename(repository: tuple[Path, str]) -> None:
    root, stale_base = repository
    merge_pr(root, "2345-fix-thing", {**CODE, "changelog.d/fix-thing.md": NOTE})
    result = run_step(root, stale_base, head_ref="2345-fix-thing")
    assert result.returncode != 0
    assert "It adds changelog.d/fix-thing.md; rename it to changelog.d/2345-fix-thing.md." in result.stderr


def test_malformed_note_fails(repository: tuple[Path, str]) -> None:
    root, stale_base = repository
    merge_pr(root, "2345-fix-thing", {**CODE, "changelog.d/2345-fix-thing.md": "Fixed a thing.\n"})
    result = run_step(root, stale_base, head_ref="2345-fix-thing")
    assert result.returncode != 0
    assert "start with a '- ' bullet" in result.stderr


def test_change_outside_studio_needs_no_note(repository: tuple[Path, str]) -> None:
    root, stale_base = repository
    merge_pr(root, "2345-docs", {"docs/ci.md": "Docs.\n"})
    result = run_step(root, stale_base, head_ref="2345-docs")
    assert result.returncode == 0, result.stdout + result.stderr


def test_dependency_bot_needs_no_note(repository: tuple[Path, str]) -> None:
    root, stale_base = repository
    branch = "dependabot/npm_and_yarn/anteroom/web-minor-and-patch-02b628b51b"
    merge_pr(root, branch, {"anteroom/package-lock.json": "{}\n"})
    result = run_step(root, stale_base, head_ref=branch)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("note", [True, False])
def test_release_repair_branch_takes_any_note(repository: tuple[Path, str], note: bool) -> None:
    root, stale_base = repository
    branch = "claude/release-fix/deploy-hosted/" + "a" * 40
    merge_pr(root, branch, {**CODE, **({"changelog.d/release-fix-thing.md": NOTE} if note else {})})
    result = run_step(root, stale_base, head_ref=branch)
    assert (result.returncode == 0) is note, result.stdout + result.stderr


def test_release_commit_push_needs_no_note(repository: tuple[Path, str]) -> None:
    root, _ = repository
    release(root, "1.0.2")
    (root / "anteroom" / "package.json").write_text('{"version": "1.0.2"}\n', encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-qm", "Release Anteroom 1.0.2")
    result = run_step(root, "", "push")
    assert result.returncode == 0, result.stdout + result.stderr


def test_local_run_counts_an_uncommitted_note(repository: tuple[Path, str]) -> None:
    """./check.sh runs before the note is committed; the rule must match CI's."""
    root, _ = repository
    base = git(root, "rev-parse", "HEAD")
    git(root, "checkout", "-qb", "2345-fix-thing")
    (root / "anteroom" / "server").mkdir(parents=True)
    (root / "anteroom" / "server" / "app.py").write_text("print('changed')\n", encoding="utf-8")
    script = [sys.executable, "anteroom/scripts/check-changelog.py", "--base", base]
    env = {key: value for key, value in os.environ.items() if key != "GITHUB_HEAD_REF"}
    missing = subprocess.run(script, cwd=root, env=env, capture_output=True, text=True)
    assert missing.returncode != 0
    assert "changelog.d/2345-fix-thing.md" in missing.stderr
    (root / "changelog.d").mkdir(exist_ok=True)
    (root / "changelog.d" / "2345-fix-thing.md").write_text(NOTE, encoding="utf-8")
    present = subprocess.run(script, cwd=root, env=env, capture_output=True, text=True)
    assert present.returncode == 0, present.stdout + present.stderr


def test_check_sh_runs_the_pull_request_rule() -> None:
    check = (ROOT / "check.sh").read_text(encoding="utf-8")
    assert 'check-changelog.py --base' in check
