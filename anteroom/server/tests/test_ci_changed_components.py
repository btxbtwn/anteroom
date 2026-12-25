""".github/scripts/changed-components.py: CI skips only what a change cannot affect."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / ".github" / "scripts" / "changed-components.py"
GROUPS = ("frontend", "backend", "browser", "health", "audit", "extension", "relay", "source_contracts")


def flags(*enabled: str) -> dict[str, str]:
    return {name: "true" if name in enabled else "false" for name in GROUPS}


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def components(root: Path, *args: str, stdin: str | None = None) -> dict[str, str]:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), *args], cwd=root, check=True, capture_output=True, text=True, input=stdin
    )
    return dict(line.split("=", 1) for line in result.stdout.splitlines())


def write_release(root: Path, version: str) -> None:
    studio = root / "anteroom"
    (studio / "VERSION").write_text(f"{version}\n", encoding="utf-8")
    package = {"name": "anteroom", "version": version, "dependencies": {"react": "^19"}}
    (studio / "package.json").write_text(json.dumps(package, indent=2) + "\n", encoding="utf-8")
    lock = {"version": version, "packages": {"": {"version": version}}}
    (studio / "package-lock.json").write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
    (studio / "pyproject.toml").write_text(
        f'[project]\nname = "anteroom"\nversion = "{version}"\ndependencies = ["fastapi>=0.121"]\n',
        encoding="utf-8",
    )
    (studio / "uv.lock").write_text(
        f'[[package]]\nname = "fastapi"\nversion = "0.121.0"\n\n[[package]]\nname = "anteroom"\nversion = "{version}"\n',
        encoding="utf-8",
    )
    changelog = root / "CHANGELOG.md"
    previous = changelog.read_text(encoding="utf-8") if changelog.exists() else ""
    changelog.write_text(f"## {version}\n\n- A change.\n\n{previous}", encoding="utf-8")


@pytest.fixture
def repository(tmp_path: Path) -> tuple[Path, str]:
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.email", "test@example.com")
    git(tmp_path, "config", "user.name", "Test")
    (tmp_path / "anteroom").mkdir()
    write_release(tmp_path, "1.0.0")
    (tmp_path / "changelog.d").mkdir()
    (tmp_path / "changelog.d" / "feature.md").write_text("- A change.\n", encoding="utf-8")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "Merge a pull request")
    return tmp_path, git(tmp_path, "rev-parse", "HEAD")


def test_a_release_commit_skips_every_test_job(repository: tuple[Path, str]) -> None:
    root, base = repository
    write_release(root, "1.0.1")
    (root / "changelog.d" / "feature.md").unlink()
    git(root, "add", "-A")
    git(root, "commit", "-qm", "Release Anteroom 1.0.1")
    assert components(root, "--base", base) == flags()


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("anteroom/package.json", flags("frontend", "backend", "browser", "health", "extension")),
        ("anteroom/uv.lock", flags("backend", "browser", "health", "audit")),
    ],
)
def test_a_dependency_change_beside_the_version_still_runs(
    repository: tuple[Path, str], path: str, expected: dict[str, str]
) -> None:
    root, base = repository
    write_release(root, "1.0.1")
    target = root / path
    target.write_text(target.read_text(encoding="utf-8").replace("^19", "^20").replace("0.121.0", "0.122.0"), encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "Release with a dependency bump")
    assert components(root, "--base", base) == expected


def test_without_a_known_base_everything_runs(repository: tuple[Path, str]) -> None:
    root, _ = repository
    everything = flags(*GROUPS)
    assert components(root, "--base", "") == everything
    assert components(root, "--base", "0" * 40) == everything
    assert components(root, "--base", "f" * 40) == everything


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        ("docs/hosted-production.md\nREADME.md\n", flags()),
        ("webhook-relay/src/index.js\n", flags("relay")),
        ("anteroom-ios/project.yml\n", flags()),
        # The shared API contract and the Swift generated from it are checked by Studio's suite.
        ("contracts/anteroom-api.json\n", flags("backend", "health")),
        ("anteroom-ios/Sources/API/Generated/APIContract.swift\n", flags("backend", "health")),
        # Cross-component backend contract tests cover extension files without full DB suites.
        ("anteroom-extension/background.js\n", flags("browser", "health", "extension", "source_contracts")),
        ("skills/list-this/SKILL.md\n", flags("backend", "browser", "health")),
        # The editor imports the field list; the extension's value matrix reads the option lists.
        ("skills/list-this/references/listing-editor-fields.json\n",
         flags("frontend", "backend", "browser", "health", "extension")),
        # The web app shows the extension's version from its manifest.
        ("anteroom-extension/manifest.json\n", flags("frontend", "browser", "health", "extension", "source_contracts")),
        # The cloud setup tests stub the standalone model runner.
        ("anteroom-ios/tools/test-models.sh\n", flags()),
        ("anteroom-ios/tools/build-layout-review.sh\n", flags()),
        ("anteroom-ios/tools/verify-release.sh\n", flags()),
        ("anteroom-ios/tools/test-models.sh\nanteroom/server/tests/test_listing.py\n", flags("backend", "health")),
        # test_xcodegen_installer.py also runs test_cloud_setup.py.
        ("anteroom-ios/tools/test_cloud_setup.py\n", flags("backend", "health")),
        ("anteroom-ios/tools/after-xcodegen.sh\n", flags("backend", "health")),
        ("anteroom-ios/tools/new-tool.sh\n", flags("backend", "health")),
        ("anteroom-ios/tools/install-xcodegen.sh\n", flags("backend", "health")),
        ("anteroom-ios/ci_scripts/ci_post_clone.sh\n", flags("backend", "health")),
        (".github/workflows/ci.yml\n", flags("frontend", "backend", "browser", "health", "audit", "extension", "relay")),
        (".github/workflows/dependency-audit.yml\n", flags("frontend", "backend", "browser", "health", "audit", "extension", "relay")),
        ("check.sh\n", flags("frontend", "backend", "browser", "health", "audit", "extension", "relay")),
        ("anteroom/src/App.tsx\n", flags("frontend", "browser", "health", "source_contracts")),
        ("anteroom/src/api/contract.gen.ts\n", flags("frontend", "browser", "health", "source_contracts")),
        ("anteroom/src/App.test.tsx\n", flags("frontend", "health", "source_contracts")),
        ("anteroom/e2e/editor.e2e.ts\n", flags("frontend", "browser", "health")),
        ("anteroom/vite.config.ts\n", flags("frontend", "backend", "browser", "health", "audit", "extension", "relay")),
        ("unknown-input.json\n", flags("frontend", "backend", "browser", "health", "audit", "extension", "relay")),
        ("anteroom/pyproject.toml\n", flags("backend", "browser", "health", "audit")),
        ("anteroom/scripts/install-locked.sh\n", flags("backend", "browser", "health", "audit")),
    ],
)
def test_paths_choose_components(tmp_path: Path, paths: str, expected: dict[str, str]) -> None:
    assert components(tmp_path, "--stdin", stdin=paths) == expected


def test_backend_fix_does_not_build_frontend_or_audit_dependencies(tmp_path: Path) -> None:
    selected = components(tmp_path, "--stdin", stdin="anteroom/server/anteroom/routes/listings.py\n")
    assert selected["backend"] == "true"
    assert selected["browser"] == "true"
    assert selected["frontend"] == "false"
    assert selected["audit"] == "false"


def test_test_only_change_does_not_run_browser_suites(tmp_path: Path) -> None:
    selected = components(tmp_path, "--stdin", stdin="anteroom/server/tests/test_listing.py\n")
    assert selected["backend"] == "true"
    assert selected["health"] == "true"
    assert selected["browser"] == "false"
    assert selected["frontend"] == "false"


@pytest.mark.parametrize(
    ("event", "paths", "suites"),
    [
        ("pull_request", "anteroom/e2e/chatStreaming.e2e.ts\ndocs/ci.md\n", ["sandbox"]),
        ("pull_request", "anteroom/hosted-e2e/workspace.e2e.ts\n", ["hosted"]),
        ("pull_request", "anteroom/e2e/a.e2e.ts\nanteroom/hosted-e2e/b.e2e.ts\n", ["sandbox", "hosted"]),
        ("pull_request", "anteroom/e2e/fixtures.ts\n", ["sandbox", "hosted"]),
        ("pull_request", "anteroom/e2e/a.e2e.ts\nanteroom/src/App.tsx\n", ["sandbox", "hosted"]),
        ("pull_request", "unknown-input\n", ["sandbox", "hosted"]),
        ("push", "anteroom/e2e/a.e2e.ts\n", ["sandbox", "hosted"]),
        ("workflow_dispatch", "anteroom/hosted-e2e/a.e2e.ts\n", ["sandbox", "hosted"]),
    ],
)
def test_browser_matrix_preserves_shared_and_release_coverage(tmp_path: Path, event, paths, suites) -> None:
    # A pull request runs browser tests in its full stage, once it is queued.
    selected = components(tmp_path, "--stdin", "--workflow", event, "--queued", "true", stdin=paths)
    assert selected["browser"] == "true"
    assert json.loads(selected["browser_suites"]) == [{"name": name} for name in suites]


def test_browser_matrix_treats_a_moved_spec_as_both_paths(repository: tuple[Path, str]) -> None:
    root, _ = repository
    source = root / "anteroom/e2e/example.e2e.ts"
    source.parent.mkdir()
    source.write_text("test('sample', () => {});\n", encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-qm", "Add a sandbox spec")
    base = git(root, "rev-parse", "HEAD")
    destination = root / "anteroom/hosted-e2e/example.e2e.ts"
    destination.parent.mkdir()
    git(root, "mv", str(source), str(destination))
    git(root, "commit", "-qm", "Move it to hosted")
    selected = components(root, "--base", base, "--workflow", "pull_request")
    assert json.loads(selected["browser_suites"]) == [{"name": "sandbox"}, {"name": "hosted"}]


def test_a_rename_runs_both_components(repository: tuple[Path, str]) -> None:
    root, _ = repository
    source = root / "anteroom" / "src" / "moved.ts"
    source.parent.mkdir()
    source.write_text("export const value = 1;\n", encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-qm", "Add source")
    base = git(root, "rev-parse", "HEAD")
    destination = root / "webhook-relay" / "moved.ts"
    destination.parent.mkdir()
    git(root, "mv", str(source), str(destination))
    git(root, "commit", "-qm", "Move source to relay")
    assert components(root, "--base", base) == flags("frontend", "browser", "health", "relay", "source_contracts")


def test_every_backend_test_reading_frontend_e2e_or_extension_is_in_source_contracts() -> None:
    """Self-enforcing guard: any backend test reading src/, public/, e2e/, or anteroom-extension/ must be listed."""
    import importlib.util
    import re

    spec = importlib.util.spec_from_file_location(
        "source_contract_tests", ROOT / ".github" / "scripts" / "source-contract-tests.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    listed = set(module.SOURCE_CONTRACT_TESTS)
    for rel in listed:
        assert (ROOT / "anteroom" / rel).is_file(), f"Missing listed source contract test: {rel}"

    # Match direct repo path traversals and indirect contract script reads into frontend/public/e2e/extension.
    repo_read = re.compile(
        r"""(?:parents\[[23]\]|ROOT|REPO|resource_root\(\))\s*/\s*["'](?:src|public|e2e|hosted-e2e|anteroom-extension)["'/]|api-contract\.py"""
    )
    unlisted: list[str] = []
    for path in sorted((ROOT / "anteroom" / "server" / "tests").glob("test_*.py")):
        if path.name == "test_ci_changed_components.py":
            continue
        rel = f"server/tests/{path.name}"
        if rel in listed:
            continue
        if repo_read.search(path.read_text(encoding="utf-8")):
            unlisted.append(rel)
    assert not unlisted, (
        "Backend tests reading frontend/public/e2e/extension files must be added to "
        f".github/scripts/source-contract-tests.py: {unlisted}"
    )


@pytest.mark.parametrize(
    ("event", "queued", "stage"),
    [
        ("pull_request", "false", "quick"),
        ("pull_request", "true", "full"),
        ("push", "false", "full"),
        ("workflow_dispatch", "false", "full"),
    ],
)
def test_pull_requests_run_the_long_suites_once_queued(tmp_path: Path, event: str, queued: str, stage: str) -> None:
    paths = "anteroom/server/anteroom/routes/listings.py\nanteroom/src/App.tsx\n"
    selected = components(tmp_path, "--stdin", "--workflow", event, "--queued", queued, stdin=paths)
    assert selected["stage"] == stage
    long_suites = "false" if stage == "quick" else "true"
    assert (selected["backend"], selected["browser"]) == (long_suites, long_suites)
    assert (selected["frontend"], selected["health"]) == ("true", "true")
