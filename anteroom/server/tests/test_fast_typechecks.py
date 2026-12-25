"""Fast local type checks may skip unchanged revisions. Full checks never do."""
import json
import os
from pathlib import Path
import subprocess
import tomllib

ROOT = Path(__file__).resolve().parents[3]


def test_migrations_stay_in_default_type_checks():
    config = tomllib.loads((ROOT / "anteroom/pyproject.toml").read_text())["tool"]["basedpyright"]
    assert "server/anteroom" in config["include"]
    assert "server/anteroom/migrations/versions" not in config.get("exclude", [])
    fast = json.loads((ROOT / "anteroom/pyright-fast.json").read_text())
    assert fast == {"extends": "./pyproject.toml", "exclude": ["server/anteroom/migrations/versions"]}


def test_fast_typecheck_selection(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    def project(*args, ci=""):
        return subprocess.check_output(
            ["bash", str(ROOT / "scripts/typecheck-project.sh"), *args], cwd=tmp_path, text=True,
            env={**os.environ, "CI": ci},
        ).strip()

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    git("commit", "--allow-empty", "-qm", "base")
    assert project("--fast") == "pyproject.toml"
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    assert project() == "pyproject.toml"
    assert project("--all", "--fast") == "pyproject.toml"
    assert project("--fast", ci="true") == "pyproject.toml"
    assert project("--fast") == "pyright-fast.json"
    path = tmp_path / "anteroom/server/anteroom/migrations/versions/new.py"
    path.parent.mkdir(parents=True)
    path.write_text("revision = 'new'\n")
    assert project("--fast") == "pyproject.toml"
    git("add", ".")
    assert project("--fast") == "pyproject.toml"
    git("commit", "-qm", "new revision")
    assert project("--fast") == "pyproject.toml"
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    path.write_text("revision = 'edited'\n")
    assert project("--fast") == "pyproject.toml"
