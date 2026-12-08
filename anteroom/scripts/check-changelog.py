#!/usr/bin/env python3
"""Fail when CHANGELOG.md does not describe the version Studio is shipping.

Pull requests do not bump ``VERSION`` or edit ``CHANGELOG.md``. They add a note
in ``changelog.d/`` and the Version workflow turns it into a version after the
merge (see ``changelog_fragments.py``). Rules:

1. Always: the newest entry is for the current ``VERSION``, has notes, the
   file stays a strictly descending list of unique versions, and every pending
   note in ``changelog.d/`` is well formed.
2. With ``--base <ref>`` (pull requests, and ``./check.sh`` on a branch):
   ``VERSION`` and ``CHANGELOG.md`` are unchanged from the base ref, and a
   change to ``anteroom/`` adds ``changelog.d/<branch-slug>.md`` (or its
   ``.minor.md``/``.major.md`` form). The branch comes from ``--branch``, then
   ``GITHUB_HEAD_REF``, then the checked-out branch. The comparison is with the
   working tree, untracked files included, so a local run sees a note that is
   not committed yet; CI's checkout is clean, so there it is the head commit.

Exempt from the note: changes outside ``anteroom/``, runs without ``--base``
(pushes to ``main``, including the Version workflow's release commits), and
dependency-bot branches. Release-repair PRs write their note before their
branch is named, so any well-formed note they add counts.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

from changelog_fragments import NOTES_DIR, README, read_notes

ROOT = Path(__file__).resolve().parents[2]
CHANGELOG = ROOT / "CHANGELOG.md"
VERSION_FILE = ROOT / "anteroom" / "VERSION"

# Dependency updates change manifests and lock files, not what sellers see.
EXEMPT_BRANCHES = ("dependabot/",)
# Legacy release-repair branches name the branch after the note exists.
ANY_NOTE_BRANCHES = ("claude/release-fix/",)
EXAMPLE_NOTE = "- Keep listing-rule loading from freezing the app."

HEADING = re.compile(
    r"^##\s+(?P<version>\d+\.\d+\.\d+)\s*(?:[—–-]\s*(?P<date>\d{4}-\d{2}-\d{2}))?\s*$"
)

# Internal engineering/CI terms that usually mean a changelog.d/ bullet was
# written for developers instead of sellers. Flagged as a warning so release
# notes stay in plain seller-facing language.
INTERNAL_JARGON_RE = re.compile(
    r"\b("
    r"alembic|basedpyright|baseline\.json|ci\s+workflow|check\.sh|checkjs|"
    r"github\s+actions|import-linter|knip|mypy|oxlint|playwright|pyright|"
    r"pytest|ruff|tsconfig|typeddict|unit\s+tests?|vitest|vulture"
    r")\b",
    re.IGNORECASE,
)


def jargon_warnings(notes: list) -> list[str]:
    """Return human-readable warnings for pending changelog.d/ notes using raw CI/test jargon."""
    warnings: list[str] = []
    for note in notes:
        hits = sorted({match.group(1) for match in INTERNAL_JARGON_RE.finditer(note.body)})
        if hits:
            warnings.append(
                f"{note.path.name}: contains internal CI/test jargon ({', '.join(hits)}); "
                "rephrase in plain seller-facing words."
            )
    return warnings


def parse(text: str) -> list[tuple[str, str]]:
    """``[(version, body)]`` in file order. Mirrors services/changelog.py."""
    entries: list[tuple[str, str]] = []
    version: str | None = None
    lines: list[str] = []
    for line in text.splitlines():
        match = HEADING.match(line.strip())
        if match:
            if version is not None:
                entries.append((version, "\n".join(lines).strip()))
            version = match.group("version")
            lines = []
            continue
        if version is not None:
            lines.append(line)
    if version is not None:
        entries.append((version, "\n".join(lines).strip()))
    return entries


def git_show(ref: str, path: str) -> str | None:
    result = subprocess.run(
        ["git", "-C", str(ROOT), "show", f"{ref}:{path}"],
        capture_output=True,
        text=True,
    )
    return result.stdout if result.returncode == 0 else None


def git_lines(*args: str) -> list[str]:
    result = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True)
    return [line for line in result.stdout.splitlines() if line]


def changed_paths(base: str) -> list[tuple[str, str]]:
    """``[(status, path)]`` from ``base`` to the working tree; untracked files count as added."""
    lines = git_lines("diff", "--name-status", "--no-renames", base)
    tracked = [(status, path) for status, path in (line.split("\t", 1) for line in lines)]
    untracked = [("A", path) for path in git_lines("ls-files", "--others", "--exclude-standard")]
    return tracked + untracked


def current_branch() -> str | None:
    if os.environ.get("GITHUB_HEAD_REF"):
        return os.environ["GITHUB_HEAD_REF"]
    result = subprocess.run(
        ["git", "-C", str(ROOT), "symbolic-ref", "--quiet", "--short", "HEAD"], capture_output=True, text=True
    )
    return result.stdout.strip() or None


def branch_slug(branch: str) -> str:
    """``t3/Fix_Thing`` → ``t3-fix-thing``: the note name changelog.d/README.md asks for."""
    return re.sub(r"[^a-z0-9]+", "-", branch.lower()).strip("-")


def missing_note(changes: list[tuple[str, str]], branch: str | None) -> str | None:
    """Why this change still needs its release note, or ``None`` when it has it or is exempt."""
    if not any(path.startswith("anteroom/") for _, path in changes):
        return None
    if branch == "main" or (branch and branch.startswith(EXEMPT_BRANCHES)):
        return None
    added = sorted(
        path
        for status, path in changes
        if status == "A" and path.startswith(f"{NOTES_DIR}/") and path != f"{NOTES_DIR}/{README}"
    )
    slug = branch_slug(branch) if branch and not branch.startswith(ANY_NOTE_BRANCHES) else ""
    if slug:
        wanted = {f"{NOTES_DIR}/{slug}{suffix}.md" for suffix in ("", ".minor", ".major")}
        if wanted & set(added):
            return None
        expected = f"{NOTES_DIR}/{slug}.md"
    elif added:
        return None
    else:
        expected = f"{NOTES_DIR}/<branch-slug>.md"
    message = f"this change touches anteroom/ but does not add {expected}."
    if added:
        message += f"\nIt adds {', '.join(added)}; rename it to {expected}."
    return (
        f"{message}\n"
        "Write one bullet per change, in the seller's words, for example:\n\n"
        f"    {EXAMPLE_NOTE}\n\n"
        f"Name it {Path(expected).stem}.minor.md or .major.md only when the seller asks for that bump "
        f"(see {NOTES_DIR}/{README})."
    )


def check_pull_request(base: str, version: str, branch: str | None) -> None:
    base_version = (git_show(base, "anteroom/VERSION") or git_show(base, "vendoo-studio/VERSION") or "").strip()
    if base_version and base_version != version:
        fail(
            f"this pull request changes VERSION ({base_version} → {version}).\n"
            "Versions are bumped after merge. Undo the bump (keep VERSION and the package "
            f"manifests at {base_version}) and add a note in {NOTES_DIR}/ instead."
        )
    if (git_show(base, "CHANGELOG.md") or "") != CHANGELOG.read_text(encoding="utf-8"):
        fail(
            "this pull request edits CHANGELOG.md.\n"
            f"Move your entry into a note in {NOTES_DIR}/ (see {NOTES_DIR}/{README}); "
            "the Version workflow writes CHANGELOG.md after merge."
        )

    problem = missing_note(changed_paths(base), branch)
    if problem:
        raise SystemExit(f"{NOTES_DIR}: {problem}")


def fail(message: str) -> None:
    raise SystemExit(f"CHANGELOG.md: {message}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", help="Base ref to compare against (a PR's target branch).")
    parser.add_argument("--branch", help="Branch the note is named after (default: GITHUB_HEAD_REF, then HEAD).")
    args = parser.parse_args()

    version = VERSION_FILE.read_text(encoding="utf-8").strip()
    if args.base:
        check_pull_request(args.base, version, args.branch or current_branch())

    entries = parse(CHANGELOG.read_text(encoding="utf-8"))
    if not entries:
        fail("no version entries found. Use '## <version> — <YYYY-MM-DD>' headings.")

    newest, body = entries[0]
    if newest != version:
        fail(
            f"the newest entry is {newest}, but Anteroom is on {version}.\n"
            f"Add a '## {version} — <YYYY-MM-DD>' section at the top describing the change."
        )
    if not body:
        fail(f"the {version} entry has no notes. Say what changed, in the seller's words.")

    versions = [entry[0] for entry in entries]
    duplicates = {item for item in versions if versions.count(item) > 1}
    if duplicates:
        fail(f"duplicate entries for {', '.join(sorted(duplicates))}.")

    parsed = [tuple(int(part) for part in item.split(".")) for item in versions]
    if parsed != sorted(parsed, reverse=True):
        fail("entries must be newest first.")

    try:
        notes = read_notes(ROOT)
    except ValueError as exc:
        fail(f"malformed notes in {NOTES_DIR}/:\n{exc}")

    for warning in jargon_warnings(notes):
        print(f"WARNING ({NOTES_DIR}): {warning}", file=sys.stderr)

    pending = f", {len(notes)} pending note(s) in {NOTES_DIR}/" if notes else ""
    print(f"CHANGELOG.md documents {version} ({len(entries)} entries){pending}.")


if __name__ == "__main__":
    sys.exit(main())
