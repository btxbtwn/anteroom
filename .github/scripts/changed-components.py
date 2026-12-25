#!/usr/bin/env python3
"""Say which components a change touches, so CI runs only their jobs.

Prints one ``name=true`` or ``name=false`` line per check group
in the format of ``$GITHUB_OUTPUT``. With no base commit, or one git cannot
find, every component counts as changed.

A file whose only difference is the release version counts as unchanged. The
Version workflow's "Release Anteroom" commits change nothing else, so they
skip the test jobs, and the CI aggregator still reports success for the deploy
that waits on it (.github/workflows/deploy-hosted.yml).

A pull request that is not queued to merge runs the quick stage: everything
but the backend and browser suites, which take most of CI's time and which
agents run with ./check.sh before pushing. Queuing it (auto-merge) runs the
full stage, and only that run reports the required CI check
(.github/workflows/ci.yml).

    changed-components.py --base <sha> [--head <sha>]
    git diff --name-only | changed-components.py --stdin    (check.sh)
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys

COMPONENTS = ("frontend", "backend", "browser", "health", "audit", "extension", "relay")
BROWSER_SUITES = ("sandbox", "hosted")
# Left for the full stage of a pull request (see the module docstring).
LONG_SUITES = ("backend", "browser")

# Files every job reads: a change here runs everything.
CI_FILES = (".github/workflows/ci.yml", ".github/workflows/dependency-audit.yml", ".github/scripts/", "check.sh")

# Only exempt known standalone tools. test_xcodegen_installer.py also runs
# test_cloud_setup.py, which uses the real post-generation hook but stubs test-models.sh.
IOS_STANDALONE_TOOLS = {
    "anteroom-ios/tools/test-models.sh",
    "anteroom-ios/tools/build-layout-review.sh",
    "anteroom-ios/tools/verify-release.sh",
}
IOS_READ_BY_BACKEND = ("anteroom-ios/tools/", "anteroom-ios/ci_scripts/")

# Changes that no test job reads. Release notes and the changelog are checked
# by the Changelog job, which always runs.
NOT_STUDIO = (
    "webhook-relay/",
    "anteroom-ios/",
    "docs/",
    "changelog.d/",
)
# Studio's contract check regenerates these from the backend, so it must run
# when they change (contracts/ is not in NOT_STUDIO, so it already counts).
STUDIO_GENERATED = ("anteroom-ios/Sources/API/Generated/",)

# Files the Version workflow rewrites with nothing but the new version.
VERSION_ONLY = {"CHANGELOG.md", "anteroom/VERSION"}
VERSIONED = {
    "anteroom/package.json",
    "anteroom/package-lock.json",
    "anteroom/pyproject.toml",
    "anteroom/uv.lock",
}


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def show(commit: str, path: str) -> str | None:
    result = subprocess.run(["git", "show", f"{commit}:{path}"], capture_output=True, text=True)
    return result.stdout if result.returncode == 0 else None


def without_version(path: str, text: str) -> object:
    if path.endswith(".json"):
        data = json.loads(text)
        data.pop("version", None)
        root = data.get("packages", {}).get("")
        if isinstance(root, dict):
            root.pop("version", None)
        return data
    if path.endswith("uv.lock"):
        return re.sub(r'(?m)^(name = "anteroom"\nversion = )"[^"]*"', r"\1", text)
    return re.sub(r'(?m)^version\s*=\s*"[^"]*"', "", text, count=1)


def version_only(base: str, head: str, path: str) -> bool:
    if path in VERSION_ONLY:
        return True
    if path not in VERSIONED:
        return False
    before, after = show(base, path), show(head, path)
    if before is None or after is None:
        return False
    return without_version(path, before) == without_version(path, after)


def components(files: list[str]) -> dict[str, bool]:
    selected: set[str] = set()
    for path in files:
        if path.startswith(CI_FILES):
            selected.update(COMPONENTS)
        elif path.startswith("webhook-relay/"):
            selected.add("relay")
        elif path in IOS_STANDALONE_TOOLS:
            continue
        elif path.startswith(STUDIO_GENERATED) or path.startswith("contracts/") or path.startswith(IOS_READ_BY_BACKEND):
            selected.update(("backend", "health"))
        elif path.startswith(NOT_STUDIO) or ("/" not in path and path.endswith(".md")):
            continue
        elif path in {"anteroom/pyproject.toml", "anteroom/uv.lock", "anteroom/scripts/install-locked.sh"}:
            selected.update(("backend", "browser", "health", "audit"))
        elif path in {"anteroom/package.json", "anteroom/package-lock.json"}:
            # The extension linter comes from Studio's npm dependencies.
            selected.update(("frontend", "backend", "browser", "health", "extension"))
        elif path.startswith("anteroom/server/tests/"):
            selected.update(("backend", "health"))
        elif path.startswith("anteroom/server/"):
            selected.update(("backend", "browser", "health"))
        elif path.startswith(("anteroom/src/", "anteroom/public/")):
            # Cross-component backend tests reading frontend/public files run via source_contracts.
            selected.update(("frontend", "health"))
            if not path.endswith((".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx")):
                selected.add("browser")
        elif path.startswith(("anteroom/e2e/", "anteroom/hosted-e2e/", "anteroom/playwright")):
            # knip also scans e2e imports as part of the frontend job.
            selected.update(("frontend", "browser", "health"))
        elif path.startswith("anteroom-extension/"):
            selected.update(("extension", "browser", "health"))
            if path == "anteroom-extension/manifest.json":
                # The web app shows the extension's version from it.
                selected.add("frontend")
        elif path.startswith("skills/"):
            selected.update(("backend", "browser", "health"))
            if path.startswith("skills/list-this/references/"):
                # The editor imports the field list, and the extension's
                # value matrix reads the marketplace option lists.
                selected.update(("frontend", "extension"))
        else:
            # Unknown inputs run every group rather than guessing which
            # consumers or tools depend on them.
            selected.update(COMPONENTS)
    return {name: name in selected for name in COMPONENTS}


def needs_source_contracts(files: list[str]) -> bool:
    """True when changed frontend/public/extension paths need the fast cross-component backend contract subset."""
    return any(
        path.startswith(("anteroom/src/", "anteroom/public/", "anteroom-extension/"))
        for path in files
    )


def browser_suites(files: list[str]) -> list[str]:
    """A spec owns its suite. Shared helpers and runtime inputs belong to both."""
    selected = set()
    for path in files:
        spec = re.fullmatch(r"anteroom/(e2e|hosted-e2e)/[^/]+\.e2e\.ts", path)
        if spec:
            selected.add("sandbox" if spec[1] == "e2e" else "hosted")
        elif components([path])["browser"]:
            return list(BROWSER_SUITES)
    return [suite for suite in BROWSER_SUITES if suite in selected]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--base", default="")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--stdin", action="store_true", help="read changed paths from stdin")
    parser.add_argument("--workflow", choices=("pull_request", "merge_group", "push", "workflow_dispatch"),
                        help="emit the stage and browser matrix for a GitHub Actions run")
    parser.add_argument("--queued", choices=("true", "false"), default="false",
                        help="the pull request is queued to merge, so it runs the full stage")
    args = parser.parse_args()

    base = args.base.strip()
    known = bool(base) and set(base) != {"0"} and subprocess.run(
        ["git", "cat-file", "-e", f"{base}^{{commit}}"], capture_output=True
    ).returncode == 0
    if args.stdin:
        files = [line.strip() for line in sys.stdin if line.strip()]
        result = components(files)
    elif not known:
        print(f"No usable base commit ({base or 'none'}); running every component.", file=sys.stderr)
        files = []
        result = dict.fromkeys(COMPONENTS, True)
    else:
        # A rename must count both the removed and added path, including when
        # it moves a file between components.
        changed = [path for path in git("diff", "--no-renames", "--name-only", base, args.head).splitlines() if path]
        files = [path for path in changed if not version_only(base, args.head, path)]
        print(f"{len(changed)} changed file(s), {len(files)} beyond the version:", file=sys.stderr)
        for path in files:
            print(f"  {path}", file=sys.stderr)
        result = components(files)
    stage = "quick" if args.workflow == "pull_request" and args.queued == "false" else "full"
    if stage == "quick":
        result.update(dict.fromkeys(LONG_SUITES, False))
    for name in COMPONENTS:
        print(f"{name}={'true' if result[name] else 'false'}")
    contracts = (not args.stdin and not known) or needs_source_contracts(files)
    print(f"source_contracts={'true' if contracts else 'false'}")
    if args.workflow:
        print(f"stage={stage}")
        suites = browser_suites(files) if args.workflow == "pull_request" else []
        if not suites:
            suites = list(BROWSER_SUITES)
        print("browser_suites=" + json.dumps([{"name": name} for name in suites], separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
