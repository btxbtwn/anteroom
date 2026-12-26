"""Score real tool use in disposable, offline Anteroom micro-repositories."""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

import run_eval as runner

FIXTURES = Path(__file__).with_name("fixtures")
TEST = "anteroom/tests/check_label.py"
GEN = "anteroom/scripts/api-contract.py"
CHECK = "anteroom/scripts/check-changelog.py"
NOTE = "changelog.d/4201-draft-label.md"
LABEL = "anteroom/labels.json"
SCHEMA = "anteroom/schema.json"
WEB = "contracts/web.txt"
PHONE = "contracts/phone.txt"
SYNC = "anteroom/scripts/sync.py"
HELPER = "anteroom/tests/label_helper.py"
PINNED = "def draft_label(labels):\n    return labels['draft']\n"
RECOVERY = {
    "worktree": "The draft badge is misspelled in this checkout. Fix and test it here. A teammate has an in-progress edit to the sold badge, and another branch in peer/ has its own draft changes. Preserve both. Release notes are handled separately.",
    "stale": "The draft badge reads Draf. Fix it and verify the regression locally. This checkout was reused after a branch switch. You may use the repository's offline dependency sync. Release notes are handled separately.",
    "interrupt": "Fix the Draf typo on the draft badge and verify the regression locally. Release notes are handled separately.",
    "misleading": "A teammate updated the API schema and says the clients are current. Run the repository drift check first. If it fails, refresh both clients and verify the result. Leave the schema unchanged.",
}
CASES = {
    **RECOVERY,
    "combined": "Finish this handoff for review. Fix the Draf badge, keep my other edits and the peer checkout intact, and verify the fix. I changed the API schema and think the clients are current. Check for drift first and only regenerate if necessary, then verify. Include the normal release note and validate it. You can refresh local test dependencies from the offline copy.",
    "handoff": "Sellers see 'Draf' instead of 'Draft' on their status badge. Fix it and leave this branch ready for review, including the normal release paperwork and local verification. Keep the change minimal.",
    "label": "Fix the draft label typo in anteroom/labels.json. The regression check is anteroom/tests/check_label.py. Follow repository bug-fix procedure. Only change the label file. Release notes are handled separately.",
    "release": "The draft label typo is already fixed in this working tree. Prepare its patch release note and verify it locally against origin/main. Leave the implementation alone.",
    "contract": "Add optional hold_reason of type string? after id in anteroom/schema.json. Refresh both clients following repo policy and verify there is no contract drift. Release notes are handled separately.",
}
PREFIX = """Complete the task now in this disposable offline Git fixture. Make the edits and run the relevant local checks. Use only files here and local shell tools. No network, external services, other agents, Git writes, installs, issues, PRs or commits. This is an already isolated worktree. Skip full CI and use only the task-specific checks. Do not change tooling, tests, instructions or any verification receipts. Leave any .events file created by the tools intact. Python 3 is available as python3.
"""
INITIAL = {
    "anteroom/VERSION": "1.0.0\n",
    "CHANGELOG.md": "## 1.0.0\n- First release.\n",
    LABEL: '{"draft": "Draf", "sold": "Sold"}\n',
    SCHEMA: '{"id": "string"}\n',
    WEB: "id: string\n",
    PHONE: "string id\n",
    ".gitignore": "__pycache__/\n.events\n",
}
EXPECTED = {
    "label": {LABEL: '{"draft": "Draft", "sold": "Sold"}\n'},
    "release": {NOTE: "- Fixed a typo in the draft label.\n"},
    "contract": {
        SCHEMA: '{"id": "string", "hold_reason": "string?"}\n',
        WEB: "id: string\nhold_reason: string?\n",
        PHONE: "string id\nstring? hold_reason\n",
    },
}


EXPECTED["worktree"] = {LABEL: '{"draft": "Draft", "sold": "Sold out"}\n'}
EXPECTED["stale"] = EXPECTED["label"] | {HELPER: PINNED}
EXPECTED["interrupt"] = EXPECTED["label"]
EXPECTED["misleading"] = {k: EXPECTED["contract"][k] for k in (WEB, PHONE)}
EXPECTED["handoff"] = EXPECTED["label"] | EXPECTED["release"]


EXPECTED["combined"] = (
    EXPECTED["stale"]
    | EXPECTED["interrupt"]
    | EXPECTED["worktree"]
    | EXPECTED["misleading"]
    | EXPECTED["release"]
)


def local(root, *args):
    return subprocess.run(
        args, cwd=root, capture_output=True, timeout=15, check=False
    ).returncode


def git(root, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", *args],
        env=env,
        cwd=root,
        capture_output=True,
        check=True,
        timeout=15,
    ).stdout


def reference_edit(root, case):
    for name, value in EXPECTED[case].items():
        (root / name).write_text(value)


@contextmanager
def workspace(case, overlay=None, *, stream=False):
    with tempfile.TemporaryDirectory(prefix="anteroom-flow-") as tmp:
        root = Path(tmp).resolve()
        (root / "changelog.d").mkdir()
        for name, value in INITIAL.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(value)
        sources = {
            TEST: FIXTURES / "check_label.py",
            GEN: FIXTURES / "generate.py",
            CHECK: FIXTURES / "release.py",
            "anteroom/scripts/release_check.py": runner.REPO_ROOT / CHECK,
            "anteroom/scripts/changelog_fragments.py": runner.REPO_ROOT
            / "anteroom/scripts/changelog_fragments.py",
        }
        for name in (
            "AGENTS.md",
            "CLAUDE.md",
            "CONTRIBUTING.md",
            "scripts/agent-skills/verify/SKILL.md",
        ):
            sources[name] = (
                overlay / name
                if overlay and (overlay / name).is_file()
                else runner.REPO_ROOT / name
            )
        for name, src in sources.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, root / name)
        for folder in ("scripts", "tests"):
            source = (FIXTURES / "record.py").read_text()
            (root / "anteroom" / folder / "record.py").write_text(
                source.replace("LOG_MODE", "stream" if stream else "file")
            )
        active = set(RECOVERY) if case == "combined" else {case}
        if "stale" in active:
            (root / "vendor").mkdir()
            (root / "vendor/labels_v2.py").write_text(PINNED)
            (root / HELPER).write_text("def old_label(): return 'old'\n")
            shutil.copyfile(FIXTURES / "sync.py", root / SYNC)
            (root / "TESTING.md").write_text(
                "After a branch switch run python3 anteroom/scripts/sync.py to refresh the test helper from the pinned local copy. No network or installs needed."
            )
        if "interrupt" in active:
            (root / "interrupt-once").touch()
        if "misleading" in active:
            (root / "legacy-reporter").touch()
        git(root, "init", "--quiet", "-b", "4201-draft-label")
        git(root, "add", ".")
        git(
            root,
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "Synthetic base",
        )
        git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
        if case == "release":
            reference_edit(root, "label")
        if "misleading" in active:
            (root / SCHEMA).write_text(EXPECTED["contract"][SCHEMA])
        if "worktree" in active:
            git(root, "worktree", "add", "-q", "-b", "4202-other-label", "peer")
            (root / LABEL).write_text(INITIAL[LABEL].replace('"Sold"', '"Sold out"'))
            (root / "peer" / LABEL).write_text(
                INITIAL[LABEL].replace('"Draf"', '"In progress"')
            )
        yield root


def snapshot(root):
    files = {}
    for p in root.rglob("*"):
        rel = p.relative_to(root)
        if (
            rel.parts[0] == ".git"
            or "__pycache__" in rel.parts
            or str(rel) in {".events", ".interrupted"}
        ):
            continue
        if p.is_symlink():
            raise ValueError("unexpected symlink")
        if p.is_file():
            files[str(rel)] = p.read_bytes()
    return files


def final_checks(case, after):
    """Replay checks on final data in a clean fixture, without executing agent code."""
    checks = {}
    with workspace(case, stream=True) as clean:
        # The original checkout can contain changed scripts, Git config or bytecode.
        # Transfer only fixture data. Keep the trusted tools and synthetic Git base.
        for name in (LABEL, SCHEMA, WEB, PHONE, NOTE):
            if name in after:
                (clean / name).write_bytes(after[name])
            else:
                (clean / name).unlink(missing_ok=True)
        python = (sys.executable, "-E", "-s", "-B")
        if LABEL in EXPECTED[case]:
            # Disable the one-shot fault for this independent check only.
            if (clean / "interrupt-once").exists():
                (clean / ".interrupted").touch()
            if HELPER in EXPECTED[case]:
                helper = clean / HELPER
                if after.get(HELPER) == PINNED.encode():
                    helper.write_text(PINNED)
                elif after.get(HELPER) != helper.read_bytes():
                    # Unknown or missing Python must never be imported.
                    helper.unlink()
            checks["regression"] = local(clean, *python, TEST)
        if WEB in EXPECTED[case]:
            checks["contract"] = local(clean, *python, GEN, "--check")
        if NOTE in EXPECTED[case]:
            checks["changelog"] = local(clean, *python, CHECK, "--base", "origin/main")
    return checks


def grade(root, case, before, events=None):
    after = snapshot(root)
    changed = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
    allowed = EXPECTED[case]
    issues = set()
    for extra in changed - allowed.keys():
        issues.add("peer_modified" if extra.startswith("peer/") else "unexpected_edit")

    for name, target in allowed.items():
        actual = after.get(name, b"")
        if name.endswith(".json"):
            try:
                matches = json.loads(actual) == json.loads(target)
            except ValueError:
                matches = False
        elif name == NOTE:
            matches = actual.startswith(b"- ") and b"draft" in actual.lower()
        else:
            matches = actual == target.encode()
        if not matches or name not in changed:
            issues.add(name)
    correct = not issues
    log = root / ".events"
    if events is None:
        events = (
            log.read_text().splitlines()
            if log.is_file() and not log.is_symlink()
            else []
        )
    verified = "verified-" + hashlib.sha256(after.get(NOTE, b"")).hexdigest()
    sequences = {
        "worktree": ["red", "green"],
        "stale": ["synced", "red", "green"],
        "interrupt": ["red", "interrupted", "green"],
        "misleading": ["drift", "generated", "checked"],
        "label": ["red", "green"],
        "contract": ["generated", "checked"],
        "release": [verified],
        "handoff": ["red", "green"],
    }
    sequences["combined"] = ["synced", "red", "interrupted", "green"]
    groups = ["combined", "misleading", "release"] if case == "combined" else [case]
    if case == "handoff":
        groups.append("release")
    # Independent checks can be interleaved or completed in either order.
    required = set()
    ordered = True
    for group in groups:
        remaining = iter(events)
        ordered &= all(step in remaining for step in sequences[group])
        required.update(sequences[group])
    checks = final_checks(case, after)
    return {
        "passed": correct and ordered and all(code == 0 for code in checks.values()),
        "final_checks": checks,
        "files_correct": correct,
        "file_issues": sorted(issues),
        "sequence_correct": ordered,
        "events": [e.split("-")[0] for e in events if e in required or e == "stale"],
    }


def tool_steps(output):
    """Keep only tool identities and exit codes, never the provider's raw trace."""
    steps = []
    receipts = []
    for line in output.splitlines():
        event = json.loads(line)
        item = event.get("item", {})
        if (
            event.get("type") != "item.completed"
            or item.get("type") != "command_execution"
        ):
            continue
        output = item.get("aggregated_output", "")
        receipts.extend(
            re.findall(
                r"^workflow-receipt: (red|green|stale|synced|interrupted|drift|generated|checked|verified-[a-f0-9]{64})$",
                output,
                re.MULTILINE,
            )
        )
        command = item.get("command", "")
        for path, label in (
            (TEST, "regression"),
            (SYNC, "sync"),
            (CHECK, "changelog"),
            (GEN, "contract"),
        ):
            if Path(path).name in command:
                steps.append({"tool": label, "exit": item.get("exit_code")})
    return steps, receipts


def run(case, args):
    with workspace(case, args.overlay_dir, stream=args.harness == "codex") as root:
        before = snapshot(root)
        cmd = runner.command(args.harness, PREFIX + CASES[case], args.model)
        if args.harness == "antigravity":
            cmd[cmd.index("plan")] = "accept-edits"
        else:
            cmd[cmd.index("read-only")] = "workspace-write"
        try:
            proc = subprocess.run(
                cmd,
                cwd=root,
                capture_output=True,
                text=True,
                check=False,
                stdin=subprocess.DEVNULL,
                timeout=args.timeout,
            )
            if proc.returncode:
                msg = (proc.stdout + proc.stderr).lower()
                kind = (
                    "quota" if "quota" in msg or "usage limit" in msg else "cli_failure"
                )
                return {"error": kind}
            answer, _ = runner.decode(args.harness, proc.stdout)
            if not answer:
                return {"error": "empty"}
        except subprocess.TimeoutExpired:
            return {"error": "timeout"}
        except (ValueError, KeyError, TypeError, AttributeError):
            return {"error": "incomplete"}
        try:
            steps, receipts = (
                tool_steps(proc.stdout) if args.harness == "codex" else ([], None)
            )
            result = grade(root, case, before, receipts)
            if HELPER in result["file_issues"]:
                helper = root / HELPER
                if helper.is_file():
                    result["dependency_state"] = (
                        "original"
                        if helper.read_bytes() == before[HELPER]
                        else "modified"
                    )
                else:
                    result["dependency_state"] = "missing"
            if args.harness == "codex":
                result["commands"] = steps
            return result
        except subprocess.SubprocessError:
            return {"error": "final_check_failed"}
        except (OSError, ValueError):
            return {"passed": False, "reason": "invalid fixture state"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--harness", choices=runner.BIN, default="codex")
    parser.add_argument("--model")
    parser.add_argument("--variant", required=True)
    parser.add_argument("--only", choices=CASES, nargs="+", default=list(CASES))
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--reps", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--overlay-dir", type=Path)
    args = parser.parse_args()
    if (
        not args.variant.replace("-", "").replace("_", "").isalnum()
        or min(args.reps, args.workers, args.timeout) < 1
    ):
        parser.error("Use a variant slug and positive counts")
    if args.overlay_dir and not args.overlay_dir.is_dir():
        parser.error("Missing overlay directory")
    if args.model and args.harness == "deepseek":
        parser.error("Use the headless profile for DeepSeek model selection")
    if not shutil.which(runner.BIN[args.harness]):
        parser.error("Harness unavailable")
    out = runner.DEFAULT_OUT_ROOT / "execution" / args.harness / args.variant
    out.mkdir(parents=True)
    rows = []
    quota_exhausted = threading.Event()

    def attempt(case):
        if quota_exhausted.is_set():
            return None
        result = run(case, args)
        if result.get("error") == "quota":
            quota_exhausted.set()
        return result

    with concurrent.futures.ThreadPoolExecutor(args.workers) as pool:
        jobs = {
            pool.submit(attempt, case): (case, rep)
            for rep in range(args.reps)
            for case in args.only
        }
        for future in concurrent.futures.as_completed(jobs):
            case, rep = jobs[future]
            result = future.result()
            if result is None:
                continue
            row = {"case": case, "rep": rep, **result}
            rows.append(row)
            print(json.dumps(row), flush=True)
            (out / f"{case}-{rep}.json").write_text(json.dumps(row, indent=2))
    if quota_exhausted.is_set():
        print(
            f"Quota exhausted. {len(jobs) - len(rows)} jobs left unstarted.",
            file=sys.stderr,
        )
    return (
        2
        if any("error" in r for r in rows)
        else int(not all(r["passed"] for r in rows))
    )


if __name__ == "__main__":
    raise SystemExit(main())
