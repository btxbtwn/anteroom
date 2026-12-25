"""Exercise the CI gate and local check selection without running seller code."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


def workflow(name: str) -> dict:
    return yaml.load((ROOT / ".github" / "workflows" / name).read_text(), Loader=yaml.BaseLoader)


@pytest.mark.parametrize(
    ("changes", "results", "passes"),
    [
        ("success", "success success skipped", True),
        ("success", "success failure skipped", False),
        ("success", "success cancelled skipped", False),
        ("failure", "failure skipped skipped", False),
        ("skipped", "skipped skipped skipped", False),
    ],
)
def test_ci_gate_rejects_failures_and_accepts_intentional_skips(changes: str, results: str, passes: bool) -> None:
    jobs = workflow("ci.yml")["jobs"]
    gate = next(step for step in jobs["ci"]["steps"] if "NEEDS_JSON" in step.get("env", {}))
    assert gate["env"]["NEEDS_JSON"] == "${{ toJSON(needs) }}"
    needs = {name: {"result": "success"} for name in jobs["ci"]["needs"]}
    outputs = dict.fromkeys(jobs["changes"]["outputs"], "true")
    needs["changes"] = {"result": changes, "outputs": outputs}
    for name, status in zip(("studio-frontend", "studio-backend", "studio-browser"), results.split(), strict=True):
        needs[name]["result"] = status
        if status == "skipped":
            group = jobs[name]["if"].split("needs.changes.outputs.")[1].split()[0]
            outputs[group] = "false"
    result = subprocess.run(
        ["bash", "-e", "-c", gate["run"]],
        cwd=ROOT,
        env={**os.environ, "NEEDS_JSON": json.dumps(needs)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode == 0) == passes, result.stdout + result.stderr


def test_every_selected_job_is_wired_into_the_required_gate() -> None:
    jobs = workflow("ci.yml")["jobs"]
    selected_jobs = {name for name, job in jobs.items() if "needs.changes.outputs." in job.get("if", "")}
    direct = set(jobs["ci"]["needs"])
    browser_gate = jobs["studio-browser"]
    execution_jobs = {"studio-browser-projects", "studio-browser-hosted"}
    assert "studio-browser" in direct
    assert execution_jobs <= set(browser_gate["needs"])
    assert browser_gate["if"].startswith("always() &&")
    # The stable browser gate checks both execution results. Required CI still
    # rejects a failed/skipped gate; execution jobs need not be direct children.
    assert selected_jobs <= direct | execution_jobs
    outputs = jobs["changes"]["outputs"]
    for name in selected_jobs:
        group = jobs[name]["if"].split("needs.changes.outputs.")[1].split()[0]
        assert group in outputs
    assert jobs["dependency-audit"]["uses"] == "./.github/workflows/dependency-audit.yml"


def test_audits_run_daily_and_can_be_called_by_dependency_prs() -> None:
    audit = workflow("dependency-audit.yml")
    assert "workflow_call" in audit["on"]
    assert "workflow_dispatch" in audit["on"]
    assert audit["on"]["schedule"][0]["cron"] == "23 8 * * *"
    assert audit["permissions"] == {"contents": "read"}


def test_selector_failure_cannot_be_hidden_by_output_capture(tmp_path: Path) -> None:
    script = tmp_path / ".github" / "scripts" / "changed-components.py"
    script.parent.mkdir(parents=True)
    script.write_text("raise SystemExit(7)\n")
    step = next(step for step in workflow("ci.yml")["jobs"]["changes"]["steps"] if step.get("id") == "changes")
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_OUTPUT": str(tmp_path / "output")},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 7, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("changed", "frontend", "backend", "browser", "audit", "source_contracts"),
    [
        ("anteroom/server/anteroom/routes/example.py", False, True, True, False, False),
        ("anteroom/server/tests/test_example.py", False, True, False, False, False),
        ("anteroom/src/App.tsx", True, False, True, False, True),
        ("anteroom/uv.lock", False, True, True, True, False),
        ("docs/example.md", False, False, False, False, False),
    ],
)
def test_local_check_driver_uses_selected_groups(
    tmp_path: Path, changed: str, frontend: bool, backend: bool, browser: bool, audit: bool, source_contracts: bool,
) -> None:
    repo = tmp_path / "repo"
    scripts = repo / ".github" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(ROOT / "check.sh", repo)
    shutil.copy(ROOT / ".github" / "scripts" / "changed-components.py", scripts)
    shutil.copy(ROOT / ".github" / "scripts" / "source-contract-tests.py", scripts)

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    git("config", "commit.gpgsign", "false")
    git("add", ".")
    git("commit", "-qm", "Initial")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    target = repo / changed
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("test input\n")

    # Execute the real selector and shell driver. Record only their requested
    # check commands; this fixture has no app, provider or seller database.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    commands = tmp_path / "commands.jsonl"
    shell = bin_dir / "bash"
    shell.write_text(
        f"#!{sys.executable}\nimport json, os, sys\n"
        "with open(os.environ['CHECK_COMMANDS'], 'a') as out:\n"
        "    out.write(json.dumps(sys.argv[1:]) + '\\n')\n"
    )
    shell.chmod(0o755)
    # Keep tools deterministic across machines; their work is outside this test.
    for name in ("uv", "gitleaks"):
        tool = bin_dir / name
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
    result = subprocess.run(
        ["/bin/bash", str(repo / "check.sh")],
        env={**os.environ, "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
             "CHECK_COMMANDS": str(commands), "ANTEROOM_TEST_DATABASE_URL": ""},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    invoked = "\n".join(json.loads(line)[1] for line in commands.read_text().splitlines())
    assert ("npm run build" in invoked) == frontend
    assert ("-m pytest -q -n auto" in invoked) == backend
    assert ("source-contract-tests.py" in invoked) == (source_contracts and not backend)
    assert ("check-browser-shards.sh" in invoked) == browser
    assert ("npm run e2e:hosted" in invoked) == browser
    assert ("-m pip_audit" in invoked) == audit


@pytest.mark.parametrize("stage", ["Anteroom backend", "Anteroom backend on Postgres"])
def test_backend_check_commands_do_not_inherit_live_browser_ports(tmp_path: Path, stage: str) -> None:
    # Execute the actual driver's command with a harmless Python stand-in:
    # no suite or database, but real shell/environment handling.
    probe = tmp_path / "python-probe"
    probe.write_text(
        f"#!{sys.executable}\nimport json, os\n"
        "print(json.dumps({key: os.environ.get(key) for key in ('ANTEROOM_PORT', 'ANTEROOM_WEB_PORT')}))\n"
    )
    probe.chmod(0o755)
    line = next(line for line in (ROOT / "check.sh").read_text().splitlines()
                if line.strip().startswith(f'run "{stage}" bash -c "cd anteroom && ANTEROOM_DATA_DIR='))
    result = subprocess.run(
        ["/bin/bash", "-c", f'PY={shlex.quote(str(probe))}\nrun() {{ shift; "$@"; }}\n{line}'],
        cwd=ROOT,
        env={**os.environ, "ANTEROOM_PORT": "4459", "ANTEROOM_WEB_PORT": "5294", "TMPDIR": str(tmp_path)},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout) == {"ANTEROOM_PORT": None, "ANTEROOM_WEB_PORT": None}


def test_pushes_to_main_never_cancel_each_others_ci() -> None:
    concurrency = workflow("ci.yml")["concurrency"]
    assert "github.sha" in concurrency["group"]
    assert concurrency["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"


def test_queuing_a_pull_request_starts_its_full_ci() -> None:
    triggers = workflow("ci.yml")["on"]["pull_request"]["types"]
    assert set(triggers) == {"opened", "synchronize", "reopened", "auto_merge_enabled"}
    assert "merge_group" in workflow("ci.yml")["on"]
    changelog_step = workflow("ci.yml")["jobs"]["changelog"]["steps"][-1]["run"]
    assert '--base "$MERGE_GROUP_BASE" --branch main' in changelog_step


def test_queue_ready_prs_always_passes_boolean_handoff_variable(monkeypatch) -> None:
    lane = _load_script("queue-ready-prs")
    seen: list[tuple[str, ...]] = []

    def fake_gh(*args: str, **_kwargs):
        seen.append(args)
        return json.dumps({"data": {"repository": {"pullRequests": {"nodes": [], "pageInfo": {"hasNextPage": False}}}}})

    monkeypatch.setattr(lane, "gh", fake_gh)
    assert lane.open_pull_requests("btxbtwn/anteroom") == []
    assert lane.open_pull_requests("btxbtwn/anteroom", handoff=True) == []
    assert "handoff=false" in seen[0]
    assert "handoff=true" in seen[1]


@pytest.mark.parametrize(
    ("event", "queued", "merge_queue", "stage", "check"),
    [
        ("pull_request", "false", "", "quick", "Quick checks"),
        ("pull_request", "true", "", "full", "CI"),
        ("merge_group", "false", "", "full", "CI"),
        ("push", "false", "", "full", "CI"),
        ("workflow_dispatch", "false", "", "full", "CI"),
        ("pull_request", "false", "true", "quick", "CI"),
        ("pull_request", "true", "true", "quick", "CI"),
        ("merge_group", "false", "true", "full", "CI"),
        ("push", "false", "true", "full", "CI"),
    ],
)
def test_only_a_full_run_reports_the_required_check(
    tmp_path: Path, event: str, queued: str, merge_queue: str, stage: str, check: str
) -> None:
    """Main's ruleset requires a check named CI: without Merge Queue only full runs report it; with Merge Queue active on main, quick PR runs report CI to enter the queue and merge_group runs full CI."""
    jobs = workflow("ci.yml")["jobs"]
    changes = jobs["changes"]
    step = next(step for step in changes["steps"] if step.get("id") == "changes")
    assert step["env"]["QUEUED"] == "${{ github.event.pull_request.auto_merge != null }}"
    assert step["env"]["MERGE_QUEUE_ENABLED"] == "${{ vars.MERGE_QUEUE_ENABLED }}"
    assert changes["outputs"]["stage"] == "${{ steps.changes.outputs.stage }}"
    scripts = tmp_path / ".github" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(ROOT / ".github" / "scripts" / "changed-components.py", scripts)
    output = tmp_path / "output"
    subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_EVENT_NAME": event, "GITHUB_OUTPUT": str(output), "QUEUED": queued,
             "MERGE_QUEUE_ENABLED": merge_queue, "BEFORE": "", "FULL_VERIFICATION": ""},
        check=True,
        capture_output=True,
    )
    outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert outputs["stage"] == stage
    name = jobs["ci"]["name"]
    assert name == "${{ (needs.changes.outputs.stage == 'quick' && vars.MERGE_QUEUE_ENABLED != 'true') && 'Quick checks' || 'CI' }}"
    reported = "Quick checks" if outputs["stage"] == "quick" and merge_queue != "true" else "CI"
    assert reported == check


def test_deploy_builds_and_waits_for_tested_code_before_migrating() -> None:
    steps = [step.get("name", step.get("uses", "")) for step in workflow("deploy-hosted.yml")["jobs"]["deploy"]["steps"]]
    wait = steps.index("Wait for CI on the code being shipped")
    build = steps.index("Build the image")
    migrate = steps.index("Apply pending migrations")
    deploy = steps.index("Deploy to Fly.io")
    assert wait < build < migrate < deploy


def _load_gate():
    import importlib.util

    spec = importlib.util.spec_from_file_location("wait_for_tested_code", ROOT / ".github" / "scripts" / "wait-for-tested-code.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_release_commits_resolve_to_the_merge_they_ship(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def commit(message: str) -> str:
        subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", message], cwd=tmp_path, check=True)
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=tmp_path, check=True)
    commit("Release Anteroom 0.1.1")
    merge = commit("Merge pull request #1 from x/y")
    release = commit("Release Anteroom 0.1.2")
    monkeypatch.chdir(tmp_path)
    gate = _load_gate()
    assert gate.code_commit(release) == merge
    assert gate.code_commit(merge) == merge


@pytest.fixture
def main_since_production(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """main's first-parent line: production's release, two merges, and their release."""

    def commit(message: str) -> str:
        subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", message], cwd=tmp_path, check=True)
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=tmp_path, check=True)
    shas = {"old": commit("Merge pull request #0 from x/y")}
    shas["production"] = commit("Release Anteroom 0.1.1")
    shas["m1"] = commit("Merge pull request #1 from x/app-change")
    shas["m2"] = commit("Merge pull request #2 from x/docs-only")
    shas["release"] = commit("Release Anteroom 0.1.2")
    monkeypatch.chdir(tmp_path)
    return shas


def test_every_merge_since_production_is_checked(main_since_production: dict[str, str]) -> None:
    shas = main_since_production
    gate = _load_gate()
    assert gate.commits_to_check(shas["release"], shas["production"])[0] == [shas["m1"], shas["m2"]]
    # A manual run of a merge checks that merge too.
    assert gate.commits_to_check(shas["m2"], shas["production"])[0] == [shas["m1"], shas["m2"]]
    # Production's commit unknown, or not below the one being shipped: the nearest merge only.
    assert gate.commits_to_check(shas["release"], None)[0] == [shas["m2"]]
    assert gate.commits_to_check(shas["release"], "f" * 40)[0] == [shas["m2"]]
    assert gate.commits_to_check(shas["production"], shas["release"])[0] == [shas["old"]]


@pytest.mark.parametrize(
    ("head", "production", "ci", "passes"),
    [
        # M1 failed and docs-only M2 passed: M2's release still ships M1's code.
        ("release", "production", {"m1": "failure", "m2": "success"}, False),
        # A re-run of M1's CI passed: its latest attempt is what counts.
        ("release", "production", {"m1": "success", "m2": "success"}, True),
        # A manual run of a merge whose own CI failed.
        ("m2", "production", {"m1": "success", "m2": "failure"}, False),
        ("m2", "production", {"m1": "cancelled", "m2": "success"}, False),
        # No record of production's commit: only the nearest merge, as before.
        ("release", None, {"m1": "failure", "m2": "success"}, True),
    ],
)
def test_deploy_needs_ci_on_every_merge_since_production(
    main_since_production: dict[str, str], monkeypatch: pytest.MonkeyPatch, capsys, head, production, ci, passes
) -> None:
    shas = main_since_production
    gate = _load_gate()
    by_sha = {shas[name]: ("completed", conclusion) for name, conclusion in ci.items()}
    monkeypatch.setattr(sys, "argv", ["gate", "--repo", "o/r", "--head", shas[head], "--timeout", "0"])
    monkeypatch.setattr(gate, "production_commit", lambda repo: shas[production] if production else None)
    monkeypatch.setattr(gate, "ci_state", lambda repo, sha: by_sha[sha])
    monkeypatch.setattr(gate, "verify_later_ci_supersedes_failure", lambda *args, **kwargs: ("failed", "not superseded"))
    assert gate.main() == (0 if passes else 1)
    if production is None:
        assert "nearest merge" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("ci", "code", "deferred"),
    [
        # Queued or running: stop without deploying; that CI run's pass deploys.
        ({"m1": ("queued", ""), "m2": ("completed", "success")}, 0, True),
        ({"m1": ("completed", "success"), "m2": ("in_progress", "")}, 0, True),
        # A failed or cancelled merge fails the deploy even while another is pending.
        ({"m1": ("completed", "failure"), "m2": ("queued", "")}, 1, False),
        ({"m1": ("queued", ""), "m2": ("completed", "failure")}, 1, False),
        ({"m1": ("completed", "cancelled"), "m2": ("completed", "success")}, 1, False),
        ({"m1": ("completed", "success"), "m2": ("completed", "success")}, 0, False),
        # No CI run at all is not "pending": it keeps its own short grace, then fails.
        ({"m1": ("missing", ""), "m2": ("completed", "success")}, 1, False),
        ({"m1": ("missing", ""), "m2": ("queued", "")}, 1, False),
    ],
)
def test_a_deploy_ci_started_defers_instead_of_waiting_for_pending_ci(
    main_since_production: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys, ci, code, deferred
) -> None:
    shas = main_since_production
    gate = _load_gate()
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(sys, "argv", ["gate", "--repo", "o/r", "--head", shas["release"], "--timeout", "0", "--defer-pending"])
    monkeypatch.setattr(gate, "production_commit", lambda repo: shas["production"])
    monkeypatch.setattr(gate, "ci_state", lambda repo, sha: {shas[name]: state for name, state in ci.items()}[sha])
    monkeypatch.setattr(gate, "verify_push_coverage", lambda *args, **kwargs: ("unknown", "no push run"))
    monkeypatch.setattr(gate, "verify_later_ci_supersedes_failure", lambda *args, **kwargs: ("failed", "not superseded"))

    def no_polling(seconds):
        raise AssertionError("a deferred deploy must not poll")

    monkeypatch.setattr(gate.time, "sleep", no_polling)
    assert gate.main() == code
    written = output.read_text() if output.exists() else ""
    assert ("deferred=true" in written) is deferred
    out = capsys.readouterr().out
    if deferred:
        # It authorizes nothing: no recovery_checkpoint output, so no later step could run.
        assert "recovery_checkpoint" not in written
        assert "::notice title=Deploy deferred::" in out and "Nothing was built, migrated or rolled out" in out
    elif code == 0:
        assert written == "recovery_checkpoint=false\n"


def test_a_manual_deploy_still_waits_for_pending_ci(
    main_since_production: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    shas = main_since_production
    gate = _load_gate()
    output = tmp_path / "github-output"
    polls = []
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(sys, "argv", ["gate", "--repo", "o/r", "--head", shas["release"], "--timeout", "60", "--interval", "0"])
    monkeypatch.setattr(gate, "production_commit", lambda repo: shas["production"])
    monkeypatch.setattr(gate, "ci_state", lambda repo, sha: ("completed", "success") if polls or sha == shas["m2"] else ("queued", ""))
    monkeypatch.setattr(gate.time, "sleep", polls.append)
    assert gate.main() == 0
    assert polls == [0]
    assert output.read_text() == "recovery_checkpoint=false\n"


def test_ci_results_in_any_order_ship_the_newest_tested_commit_once_all_passed(
    main_since_production: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Deploy runs as the workflow starts them: one per passed push CI run, each deferring or shipping."""
    shas = main_since_production
    wait, gate = _load_gate(), _load_script("deploy-gate")
    ci: dict[str, tuple[str, str]] = {shas[name]: ("queued", "") for name in ("m1", "m2", "release")}
    world = {"production": shas["production"]}
    shipped: list[str] = []
    monkeypatch.setattr(wait, "production_commit", lambda repo: world["production"])
    monkeypatch.setattr(wait, "ci_state", lambda repo, sha: ci[sha])
    monkeypatch.setattr(wait.time, "sleep", lambda seconds: pytest.fail("polled"))

    def finish(name: str, conclusion: str) -> str:
        """CI finishes on a commit; the workflow starts a deploy run only when it passed."""
        ci[shas[name]] = ("completed", conclusion)
        if conclusion != "success":
            return "no deploy run"
        # m1 changed the app, so its notes are pending until the release commit.
        target, _ = gate.choose(gate.candidates(shas[name]), {shas["m1"]}.__contains__, ci.__getitem__)
        if target is None:
            return "skipped"
        output = tmp_path / f"output-{len(list(tmp_path.glob('output-*')))}"
        monkeypatch.setenv("GITHUB_OUTPUT", str(output))
        monkeypatch.setattr(sys, "argv", ["gate", "--repo", "o/r", "--head", target, "--timeout", "0", "--defer-pending"])
        if wait.main():
            return "failed"
        if "deferred=true" in output.read_text():
            return "deferred"
        world["production"] = target
        shipped.append(target)
        return "shipped"

    # Out of order: the release commit's small CI passes while both merges still wait for runners.
    assert finish("release", "success") == "deferred"
    # m2 passes; the newest tested commit is still the release, and m1 below it is still queued.
    assert finish("m2", "success") == "deferred"
    assert shipped == []
    # m1 fails: no deploy run starts, and a re-run that passes ships the newest tested commit.
    assert finish("m1", "failure") == "no deploy run"
    assert finish("m1", "success") == "shipped"
    assert shipped == [shas["release"]]
    # A duplicate or late (superseded) run for an older commit never moves production backwards.
    assert finish("m2", "success") == "shipped"
    assert shipped == [shas["release"], shas["release"]]


def test_a_failed_merge_blocks_the_deploy_a_later_pass_starts(
    main_since_production: dict[str, str], monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    shas = main_since_production
    gate = _load_gate()
    ci = {shas["m1"]: ("completed", "failure"), shas["m2"]: ("completed", "success")}
    monkeypatch.setattr(sys, "argv", ["gate", "--repo", "o/r", "--head", shas["release"], "--timeout", "0", "--defer-pending"])
    monkeypatch.setattr(gate, "production_commit", lambda repo: shas["production"])
    monkeypatch.setattr(gate, "ci_state", lambda repo, sha: ci[sha])
    assert gate.main() == 1
    assert f"CI on {shas['m1'][:8]} finished as 'failure', and this deploy ships its code" in capsys.readouterr().out


def test_only_passed_ci_for_a_push_to_this_repositorys_main_starts_a_deploy() -> None:
    deploy = workflow("deploy-hosted.yml")
    assert deploy["on"]["workflow_run"] == {"workflows": ["CI"], "types": ["completed"], "branches": ["main"]}
    assert deploy["on"]["schedule"] == [{"cron": "17,47 * * * *"}]
    job = deploy["jobs"]["deploy"]
    assert " ".join(job["if"].split()) == (
        "github.event_name == 'workflow_dispatch' || "
        "github.event_name == 'schedule' || "
        "(github.event.workflow_run.conclusion == 'success' && "
        "github.event.workflow_run.event == 'push' && "
        "github.event.workflow_run.head_branch == 'main' && "
        "github.event.workflow_run.head_repository.full_name == github.repository)"
    )
    # The protected environment and its main-only rule still guard every secret.
    assert job["environment"] == "production"
    steps = job["steps"]
    gate = next(step for step in steps if step.get("id") == "gate")
    # Automatic and scheduled runs batch behind a cooldown and skip already-deployed commits;
    # manual workflow_dispatch always deploys immediately.
    assert gate["env"]["EVENT_NAME"] == "${{ github.event_name }}"
    assert gate["env"]["DEPLOY_COOLDOWN_MINUTES"] == "${{ vars.DEPLOY_COOLDOWN_MINUTES || '45' }}"
    assert 'if [ "$EVENT_NAME" != "workflow_dispatch" ]; then' in gate["run"]
    assert "--cooldown-minutes" in gate["run"] and "--skip-if-deployed" in gate["run"]
    wait = next(step for step in steps if step.get("id") == "wait")
    # Automatic and scheduled runs defer on pending CI; a manual run waits as before.
    assert wait["env"]["DEFER"] == "${{ github.event_name != 'workflow_dispatch' && '--defer-pending' || '' }}"
    assert wait["run"].endswith('--repo "$GITHUB_REPOSITORY" $DEFER')
    # The gate and the wait read GitHub with the read-only workflow token; no
    # step before them, and neither of them, sees a production secret.
    before = steps[: steps.index(wait) + 1]
    assert all("secrets." not in json.dumps(step) for step in before)
    # Every step that can reach production is skipped on a deferred run.
    assert all("steps.wait.outputs.deferred != 'true'" in step["if"] for step in steps[steps.index(wait) + 1 :])
    assert "Record the deployed commit" == steps[-1]["name"]


def test_production_commit_is_the_last_recorded_deploy(monkeypatch: pytest.MonkeyPatch) -> None:
    gate = _load_gate()
    deployed = "d" * 40
    responses = {
        "repos/o/r/actions/workflows/deploy-hosted.yml/runs?status=success&per_page=50": {
            "workflow_runs": [{"id": 3, "head_sha": "h" * 40}, {"id": 2, "head_sha": "g" * 40}]
        },
        # Run 3 skipped at the gate: nothing deployed, so no record.
        "repos/o/r/actions/runs/3/jobs": {"jobs": [{"id": 30}]},
        "repos/o/r/check-runs/30/annotations": [{"title": None, "message": "Nothing to deploy"}],
        "repos/o/r/actions/runs/2/jobs": {"jobs": [{"id": 20}]},
        "repos/o/r/check-runs/20/annotations": [{"title": "Deployed commit", "message": deployed}],
    }
    monkeypatch.setattr(gate, "gh_api", responses.__getitem__)
    assert gate.production_commit("o/r") == deployed
    responses["repos/o/r/check-runs/20/annotations"] = []
    assert gate.production_commit("o/r") is None


def test_a_deploy_record_older_than_the_runs_read_is_unknown_not_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    gate = _load_gate()
    runs = "repos/o/r/actions/workflows/deploy-hosted.yml/runs?status=success&per_page=2"
    responses: dict[str, object] = {
        runs: {"workflow_runs": [{"id": 1}, {"id": 2}]},
        runs + "&page=2": {"workflow_runs": [{"id": 3}, {"id": 4}]},
    }
    for number in range(1, 5):
        responses[f"repos/o/r/actions/runs/{number}/jobs"] = {"jobs": [{"id": number * 10}]}
        responses[f"repos/o/r/check-runs/{number * 10}/annotations"] = [{"title": "Deploy deferred", "message": "x"}]
    monkeypatch.setattr(gate, "gh_api", responses.__getitem__)
    # Both pages were full and neither held a record: older runs exist unread.
    with pytest.raises(gate.ProductionCommitUnknown):
        gate.production_commit("o/r", limit=2, pages=2)
    # A short last page is the whole history: no deploy ever recorded a commit.
    responses[runs + "&page=2"] = {"workflow_runs": [{"id": 3}]}
    assert gate.production_commit("o/r", limit=2, pages=2) is None


@pytest.fixture
def versioned_main(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """main with VERSION files: 0.1.1 is live; m1 and m2 merged after it; 0.1.2 releases them."""

    def commit(message: str, version: str) -> str:
        (tmp_path / "anteroom").mkdir(exist_ok=True)
        (tmp_path / "anteroom" / "VERSION").write_text(version + "\n")
        subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
        subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", message], cwd=tmp_path, check=True)
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=tmp_path, check=True)
    shas = {"older": commit("Release Anteroom 0.1.0", "0.1.0")}
    shas["live_release"] = commit("Release Anteroom 0.1.1", "0.1.1")
    shas["docs"] = commit("Merge pull request #1 from x/docs-only", "0.1.1")
    shas["m1"] = commit("Merge pull request #2 from x/app-change", "0.1.1")
    shas["m2"] = commit("Merge pull request #3 from x/another", "0.1.1")
    shas["release"] = commit("Release Anteroom 0.1.2", "0.1.2")
    monkeypatch.chdir(tmp_path)
    return shas


def _unknown_history(gate, monkeypatch: pytest.MonkeyPatch, shas: dict[str, str], ci: dict[str, str], live) -> None:
    def unknown(repo):
        raise gate.ProductionCommitUnknown("No deploy among the newest 300 successful Deploy hosted runs recorded the commit it shipped.")

    monkeypatch.setattr(gate, "production_commit", unknown)
    monkeypatch.setattr(gate, "live_health_version", live)
    monkeypatch.setattr(gate, "ci_state", lambda repo, sha: ("completed", {shas[name]: result for name, result in ci.items()}[sha]))
    monkeypatch.setattr(
        sys, "argv", ["gate", "--repo", "o/r", "--head", shas["release"], "--timeout", "0", "--defer-pending", "--health-url", "https://example.test/api/health"]
    )


@pytest.mark.parametrize(
    ("ci", "code"),
    [
        # The regression: with the record out of reach, an unshipped merge that
        # failed CI must still stop the deploy. Checking only the nearest merge
        # (m2) would have shipped m1.
        ({"docs": "success", "m1": "failure", "m2": "success"}, 1),
        ({"docs": "failure", "m1": "success", "m2": "success"}, 1),
        ({"docs": "success", "m1": "success", "m2": "success"}, 0),
    ],
)
def test_an_unknown_deploy_record_still_checks_every_merge_production_lacks(
    versioned_main: dict[str, str], monkeypatch: pytest.MonkeyPatch, capsys, ci, code
) -> None:
    shas = versioned_main
    gate = _load_gate()
    _unknown_history(gate, monkeypatch, shas, ci, lambda url: "0.1.1")
    # Production reports 0.1.1: it runs live_release, docs, m1 or m2. Counting
    # from the oldest of them can only check more merges, never fewer.
    assert gate.oldest_commit_at_version(shas["release"], "0.1.1") == shas["live_release"]
    assert gate.main() == code
    out = capsys.readouterr().out
    assert "::warning title=Production baseline from live version::" in out
    assert f"checking CI on every merge since: {shas['docs'][:8]}, {shas['m1'][:8]}, {shas['m2'][:8]}." in out
    assert "nearest merge" not in out


@pytest.mark.parametrize("live", ["unreachable", "9.9.9"])
def test_an_unknown_deploy_record_deploys_nothing_when_production_cannot_place_it(
    versioned_main: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys, live
) -> None:
    shas = versioned_main
    gate = _load_gate()
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    def health(url):
        if live == "unreachable":
            raise ValueError("Live health endpoint could not be read.")
        return live

    # Every merge passed CI: it still must not deploy on a guess.
    _unknown_history(gate, monkeypatch, shas, {"docs": "success", "m1": "success", "m2": "success"}, health)
    assert gate.main() == 1
    out = capsys.readouterr().out
    assert "::error::Cannot tell which commit production runs, so nothing is deployed" in out
    assert "nearest merge" not in out
    assert not output.exists()


def test_runs_that_deferred_or_skipped_do_not_hide_the_last_deploy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fifty successful runs that shipped nothing must not make production's commit unknown."""
    gate = _load_gate()
    deployed = "d" * 40
    runs = "repos/o/r/actions/workflows/deploy-hosted.yml/runs?status=success&per_page=50"
    responses: dict[str, object] = {
        runs: {"workflow_runs": [{"id": number} for number in range(100, 150)]},
        runs + "&page=2": {"workflow_runs": [{"id": 2}]},
        "repos/o/r/actions/runs/2/jobs": {"jobs": [{"id": 20}]},
        "repos/o/r/check-runs/20/annotations": [{"title": "Deployed commit", "message": deployed}],
    }
    for number in range(100, 150):
        responses[f"repos/o/r/actions/runs/{number}/jobs"] = {"jobs": [{"id": number * 10}]}
        responses[f"repos/o/r/check-runs/{number * 10}/annotations"] = [{"title": "Deploy deferred", "message": "x"}]
    monkeypatch.setattr(gate, "gh_api", responses.__getitem__)
    assert gate.production_commit("o/r") == deployed


def test_deploy_records_the_commit_it_shipped() -> None:
    steps = workflow("deploy-hosted.yml")["jobs"]["deploy"]["steps"]
    assert steps[-1]["name"] == "Record the deployed commit"
    assert "::notice title=Deployed commit::" in steps[-1]["run"]


def test_only_runs_that_deploy_join_the_deploy_queue() -> None:
    deploy = workflow("deploy-hosted.yml")
    # A CI completion whose deploy job is skipped must not replace a queued deploy.
    assert "concurrency" not in deploy
    assert deploy["jobs"]["deploy"]["concurrency"] == {"group": "deploy-hosted", "cancel-in-progress": "false"}


def _load_script(name: str):
    import importlib.util

    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), ROOT / ".github" / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_deploy_fetches_main_and_gates_it_before_anything_else() -> None:
    steps = workflow("deploy-hosted.yml")["jobs"]["deploy"]["steps"]
    assert steps[0]["with"]["ref"] == "main"
    assert steps[0]["with"]["persist-credentials"] == "false"
    assert "deploy-gate.py" in steps[1]["run"]
    assert steps[2]["name"] == "Wait for CI on the code being shipped"
    assert steps[2]["if"] == "steps.gate.outputs.skip != 'true'"
    # Nothing after the wait runs when the gate skipped or the wait deferred.
    assert all(
        step.get("if") == "steps.gate.outputs.skip != 'true' && steps.wait.outputs.deferred != 'true'"
        for step in steps[3:]
    )


T, M, R, N = "t" * 40, "m" * 40, "r" * 40, "n" * 40
OK = ("completed", "success")


@pytest.mark.parametrize(
    ("commits", "notes", "ci", "chosen"),
    [
        ([T], set(), {T: OK}, T),  # the trigger is still main's tip
        ([T], {T}, {}, None),  # pending notes: the release commit deploys
        ([R, M, T], {M}, {R: OK}, R),  # the newest tested commit wins
        # main moved on but its CI is still running: ship the newest tested one
        # anyway rather than wait (merges can outpace CI), never anything older.
        ([R, M, T], {M}, {R: ("queued", ""), T: OK}, T),
        ([N, R, M, T], {M}, {N: ("in_progress", ""), R: OK}, R),
        ([R, M, T], {M, T}, {R: ("completed", "failure")}, None),
        ([R, T], set(), {R: ("missing", ""), T: OK}, T),
        # A manual run starts from main's tip, whose CI nothing has checked yet.
        ([T], set(), {T: ("completed", "failure")}, None),
        ([T], set(), {T: ("in_progress", "")}, None),
    ],
)
def test_deploy_gate_ships_the_newest_tested_commit_from_the_trigger_up(commits, notes, ci, chosen) -> None:
    gate = _load_script("deploy-gate")
    assert gate.choose(commits, notes.__contains__, ci.__getitem__)[0] == chosen


def test_deploy_gate_checks_out_its_choice_and_writes_outputs(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "anteroom").mkdir(parents=True)
    (repo / "changelog.d").mkdir()
    (repo / "changelog.d" / "README.md").write_text("notes\n")

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args],
            cwd=repo, check=True, capture_output=True, text=True,
        ).stdout.strip()

    def commit(version: str, message: str, note: bool = False) -> str:
        (repo / "anteroom" / "VERSION").write_text(version + "\n")
        (repo / "changelog.d" / "fix.md").unlink(missing_ok=True)
        if note:
            (repo / "changelog.d" / "fix.md").write_text("- Fix.\n")
        git("add", "-A")
        git("commit", "-qm", message)
        return git("rev-parse", "HEAD")

    git("init", "-q")
    trigger = commit("1.0.0", "Release Anteroom 1.0.0")
    commit("1.0.0", "Merge pull request #2", note=True)
    release = commit("1.0.1", "Release Anteroom 1.0.1")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    ci_status = tmp_path / "ci-status"
    holds = tmp_path / "holds"
    holds.write_text("[]")
    # Answers the hold lookup from `holds`, and each commit's CI query from {sha: "status conclusion"}.
    (bin_dir / "gh").write_text(
        f"#!{sys.executable}\nimport json, pathlib, re, sys\n"
        "if '/issues?' in sys.argv[2]:\n"
        "    assert 'state=open' in sys.argv[2] and 'labels=production-hold' in sys.argv[2], sys.argv[2]\n"
        "    size = int(re.search('per_page=([0-9]+)', sys.argv[2]).group(1))\n"
        "    start = (int(re.search('[?&]page=([0-9]+)', sys.argv[2]).group(1)) - 1) * size\n"
        f"    print(json.dumps(json.loads(pathlib.Path({str(holds)!r}).read_text())[start:start + size]))\n"
        "    raise SystemExit(0)\n"
        "sha = re.search('head_sha=([0-9a-f]+)', sys.argv[2]).group(1)\n"
        f"status, conclusion = json.loads(pathlib.Path({str(ci_status)!r}).read_text())[sha].split()\n"
        "print(json.dumps({'workflow_runs': [{'status': status, 'conclusion': conclusion}]}))\n"
    )
    (bin_dir / "gh").chmod(0o755)

    def run(release_ci: str, trigger_ci: str = "completed success") -> tuple[str, str]:
        git("checkout", "-q", "--detach", release)
        ci_status.write_text(json.dumps({release: release_ci, trigger: trigger_ci}))
        output = tmp_path / "output"
        output.write_text("")
        subprocess.run(
            [sys.executable, str(ROOT / ".github" / "scripts" / "deploy-gate.py"), "--repo", "o/r", "--trigger", trigger],
            cwd=repo, check=True, capture_output=True,
            env={**os.environ, "GITHUB_OUTPUT": str(output), "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"},
        )
        return output.read_text(), git("rev-parse", "HEAD")

    assert run("completed success") == ("skip=false\nversion=1.0.1\n", release)
    # The release commit's CI is still queued: ship the trigger, never wait.
    assert run("queued none") == ("skip=false\nversion=1.0.0\n", trigger)
    # A manual run is not proof that CI passed: nothing tested ships nothing.
    assert run("queued none", "completed failure") == ("skip=true\n", release)
    # An open issue with the hold label stops a deploy that would otherwise ship;
    # a pull request carrying the label is not a hold.
    holds.write_text(json.dumps([{"number": 7}]))
    assert run("completed success") == ("skip=true\n", release)
    holds.write_text(json.dumps([{"number": 8, "pull_request": {}}]))
    assert run("completed success") == ("skip=false\nversion=1.0.1\n", release)
    # A hold behind a full page of labelled pull requests is still found.
    holds.write_text(json.dumps([{"number": n, "pull_request": {}} for n in range(100, 200)] + [{"number": 9}]))
    assert run("completed success") == ("skip=true\n", release)


def test_deploy_can_read_issues_for_the_production_hold() -> None:
    assert workflow("deploy-hosted.yml")["permissions"]["issues"] == "read"


def test_deploy_gate_batches_during_cooldown_skips_deployed_and_allows_manual_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    from datetime import UTC, datetime, timedelta

    repo = tmp_path / "repo"
    (repo / "anteroom").mkdir(parents=True)
    (repo / "changelog.d").mkdir()
    (repo / "changelog.d" / "README.md").write_text("notes\n")

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args],
            cwd=repo, check=True, capture_output=True, text=True,
        ).stdout.strip()

    def commit(version: str, message: str) -> str:
        (repo / "anteroom" / "VERSION").write_text(version + "\n")
        git("add", "-A")
        git("commit", "-qm", message)
        return git("rev-parse", "HEAD")

    git("init", "-q")
    deployed = commit("1.0.0", "Release Anteroom 1.0.0")
    newer = commit("1.0.1", "Release Anteroom 1.0.1")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    state_file = tmp_path / "state.json"
    (bin_dir / "gh").write_text(
        f"#!{sys.executable}\nimport json, pathlib, re, sys\n"
        f"state = json.loads(pathlib.Path({str(state_file)!r}).read_text())\n"
        "path = sys.argv[2]\n"
        "if '/issues?' in path:\n"
        "    print(json.dumps(state.get('holds', [])))\n"
        "elif 'ci.yml/runs?' in path:\n"
        "    print(json.dumps({'workflow_runs': [{'status': 'completed', 'conclusion': 'success'}]}))\n"
        "elif 'deploy-hosted.yml/runs?' in path:\n"
        "    print(json.dumps({'workflow_runs': state.get('runs', [])}))\n"
        "elif '/actions/runs/' in path and path.endswith('/jobs'):\n"
        "    run_id = re.search('/actions/runs/([0-9]+)/jobs', path).group(1)\n"
        "    print(json.dumps({'jobs': state.get('jobs', {}).get(run_id, [])}))\n"
        "elif '/check-runs/' in path and path.endswith('/annotations'):\n"
        "    job_id = re.search('/check-runs/([0-9]+)/annotations', path).group(1)\n"
        "    print(json.dumps(state.get('annotations', {}).get(job_id, [])))\n"
        "else:\n"
        "    raise SystemExit(f'unexpected gh api path: {path}')\n"
    )
    (bin_dir / "gh").chmod(0o755)

    def run_gate(trigger: str, *extra: str, runs: list, jobs: dict, annotations: dict, holds: list = ()):
        git("checkout", "-q", "--detach", newer)
        state_file.write_text(json.dumps({"holds": list(holds), "runs": runs, "jobs": jobs, "annotations": annotations}))
        output = tmp_path / "output"
        output.write_text("")
        env = {**os.environ, "GITHUB_OUTPUT": str(output), "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
        env.pop("HEALTH_URL", None)
        res = subprocess.run(
            [sys.executable, str(ROOT / ".github" / "scripts" / "deploy-gate.py"),
             "--repo", "o/r", "--trigger", trigger, *extra],
            cwd=repo, check=True, capture_output=True, text=True,
            env=env,
        )
        return output.read_text(), res.stdout

    now = datetime.now(UTC)
    recent_ts = (now - timedelta(minutes=10)).isoformat().replace("+00:00", "Z")
    old_ts = (now - timedelta(minutes=60)).isoformat().replace("+00:00", "Z")
    skipped_run = {"id": 102, "updated_at": (now - timedelta(minutes=2)).isoformat().replace("+00:00", "Z")}
    skipped_jobs = [{"id": 202, "steps": [{"name": "Record the deployed commit", "conclusion": "skipped"}]}]
    real_jobs = [{"id": 201, "completed_at": recent_ts,
                  "steps": [{"name": "Record the deployed commit", "conclusion": "success"}]}]
    real_notes = [{"title": "Deployed commit", "message": deployed}]

    # 1. Production deployed 10m ago (behind a newer skipped run): automatic run within 45m cooldown batches.
    out, stdout = run_gate(
        newer, "--cooldown-minutes", "45", "--skip-if-deployed",
        runs=[skipped_run, {"id": 101, "updated_at": recent_ts}],
        jobs={"102": skipped_jobs, "101": real_jobs},
        annotations={"201": real_notes},
    )
    assert out == "skip=true\n"
    assert "::notice title=Deploy batched::" in stdout

    # 2. Manual workflow_dispatch (no --cooldown-minutes / --skip-if-deployed) bypasses cooldown immediately.
    out, stdout = run_gate(
        newer,
        runs=[skipped_run, {"id": 101, "updated_at": recent_ts}],
        jobs={"102": skipped_jobs, "101": real_jobs},
        annotations={"201": real_notes},
    )
    assert out == "skip=false\nversion=1.0.1\n"

    # 3. Once cooldown has elapsed (60m >= 45m), the scheduled/automatic sweep ships the batch.
    old_jobs = [{"id": 201, "completed_at": old_ts,
                 "steps": [{"name": "Record the deployed commit", "conclusion": "success"}]}]
    out, stdout = run_gate(
        newer, "--cooldown-minutes", "45", "--skip-if-deployed",
        runs=[skipped_run, {"id": 101, "updated_at": old_ts}],
        jobs={"102": skipped_jobs, "101": old_jobs},
        annotations={"201": real_notes},
    )
    assert out == "skip=false\nversion=1.0.1\n"

    # 4. If production already runs the chosen commit, automatic/scheduled runs skip cleanly.
    out, stdout = run_gate(
        newer, "--cooldown-minutes", "45", "--skip-if-deployed",
        runs=[{"id": 103, "updated_at": old_ts}],
        jobs={"103": old_jobs},
        annotations={"201": [{"title": "Deployed commit", "message": newer}]},
    )
    assert out == "skip=true\n"
    assert "::notice title=Already deployed::" in stdout

    # 5. Manual dispatch can still redeploy an already-deployed commit when production-hold is absent.
    out, stdout = run_gate(
        newer,
        runs=[{"id": 103, "updated_at": old_ts}],
        jobs={"103": old_jobs},
        annotations={"201": [{"title": "Deployed commit", "message": newer}]},
    )
    assert out == "skip=false\nversion=1.0.1\n"

    # 6. Production hold still overrides manual dispatch.
    out, stdout = run_gate(
        newer,
        runs=[], jobs={}, annotations={}, holds=[{"number": 99}],
    )
    assert out == "skip=true\n"
    assert "::warning title=Production hold::" in stdout

    # 7. Exhausted 300-run history (6 full pages of skipped runs) falls back to live /api/health.
    # Without a reachable HTTPS HEALTH_URL, automatic runs still skip safely with a notice.
    full_page = [{"id": 500 + idx, "updated_at": old_ts} for idx in range(50)]
    full_jobs = {str(500 + idx): skipped_jobs for idx in range(50)}
    out, stdout = run_gate(
        newer, "--cooldown-minutes", "45", "--skip-if-deployed",
        runs=full_page, jobs=full_jobs, annotations={},
    )
    assert out == "skip=true\n"
    assert "::notice title=Deployed commit unknown::" in stdout

    # When /api/health reports the live version, automatic runs recover without manual intervention.
    gate = _load_script("deploy-gate")
    monkeypatch.chdir(repo)
    monkeypatch.setattr(gate, "open_holds", lambda repo_name, label: [])
    monkeypatch.setattr(gate, "ci_state", lambda repo_name, sha: ("completed", "success"))

    def _unknown_history(*_args, **_kwargs):
        raise gate.DeployedCommitUnknown("No 'Deployed commit' annotation found across 300 runs.")

    monkeypatch.setattr(gate, "last_deployed", _unknown_history)

    def run_inprocess(health_fn) -> tuple[str, str]:
        git("checkout", "-q", "--detach", newer)
        output = tmp_path / "inproc-output"
        output.write_text("")
        monkeypatch.setenv("GITHUB_OUTPUT", str(output))
        monkeypatch.setattr(gate, "live_health_version", health_fn)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "deploy-gate",
                "--repo", "o/r",
                "--trigger", newer,
                "--cooldown-minutes", "45",
                "--skip-if-deployed",
                "--health-url", "https://example.test/api/health",
            ],
        )
        capsys.readouterr()
        assert gate.main() == 0
        return output.read_text(), capsys.readouterr().out

    # 7a. Live reports 1.0.0 while target is 1.0.1: automatic run deploys (cooldown skipped).
    out, stdout = run_inprocess(lambda url: "1.0.0")
    assert out == "skip=false\nversion=1.0.1\n"
    assert "proceeding to deploy newer commit" in stdout

    # 7b. Live already reports 1.0.1 (covers target): automatic run skips as Already deployed.
    out, stdout = run_inprocess(lambda url: "1.0.1")
    assert out == "skip=true\n"
    assert "::notice title=Already deployed::" in stdout

    # 7c. Health endpoint errors or returns an unknown version: automatic run keeps the safe skip.
    def _health_error(_url: str) -> str:
        raise ValueError("Live health endpoint could not be read.")

    out, stdout = run_inprocess(_health_error)
    assert out == "skip=true\n"
    assert "::notice title=Deployed commit unknown::" in stdout

    out, stdout = run_inprocess(lambda url: "9.9.9")
    assert out == "skip=true\n"
    assert "::notice title=Deployed commit unknown::" in stdout

    # Manual workflow_dispatch still deploys even when run history is exhausted and health is unavailable.
    out, stdout = run_gate(
        newer,
        runs=full_page, jobs=full_jobs, annotations={},
    )
    assert out == "skip=false\nversion=1.0.1\n"


def test_fly_gives_a_shared_cpu_machine_at_most_2048_mb_per_cpu() -> None:
    """Fly refuses a bigger one at rollout ("cannot exceed 2048 MiB", #2396); `fly config validate` does not."""
    import tomllib

    config = tomllib.loads((ROOT / "deploy" / "fly" / "fly.toml").read_text())
    sizes = config["vm"]
    assert {group for vm in sizes for group in vm["processes"]} == {"app", "worker"}
    for vm in sizes:
        assert vm["memory"] == f"{vm['memory_mb'] // 1024}gb", vm
        if vm["cpu_kind"] == "shared":
            assert vm["memory_mb"] <= 2048 * vm["cpus"], vm


def _machine(group: str | None, tag: str, state: str = "started", **config) -> dict:
    metadata = {"fly_process_group": group} if group else {}
    return {"id": f"{group}-{tag}", "state": state, "image_ref": {"tag": tag}, "config": {"metadata": metadata, **config}}


@pytest.mark.parametrize(
    ("machines", "passes"),
    [
        ([_machine("app", "v1-new")], True),
        ([_machine("app", "v1-new"), _machine("worker", "v1-new")], True),
        ([_machine("app", "v1-new"), _machine("worker", "v0-old")], False),
        ([_machine("app", "v1-new"), _machine("worker", "v1-new", state="stopped")], False),
        ([_machine("app", "v1-new"), _machine("app", "v0-old", auto_destroy=True)], True),
        ([_machine("fly_app_console", "v0-old"), _machine(None, "v1-new")], True),
        ([], False),
    ],
)
def test_every_machine_in_every_process_group_must_run_the_new_image(machines: list, passes: bool) -> None:
    check = _load_script("check-fly-machines")
    assert (check.problems(machines, "v1-new")[1] == []) is passes


def test_machine_image_falls_back_to_the_configured_image() -> None:
    check = _load_script("check-fly-machines")
    assert check.image_tag({"config": {"image": "registry.fly.io/app:v1-new@sha256:abc"}}) == "v1-new"


def test_deploy_to_fly_retries_transient_errors() -> None:
    steps = workflow("deploy-hosted.yml")["jobs"]["deploy"]["steps"]
    deploy_step = next(step for step in steps if step.get("name") == "Deploy to Fly.io")
    assert "for attempt in 1 2 3" in deploy_step["run"]
    assert "flyctl deploy . --config deploy/fly/fly.toml --ha=false --image" in deploy_step["run"]


def test_ci_artifact_upload_steps_have_bounded_timeouts() -> None:
    """Hung artifact uploads must fail promptly instead of stalling for GitHub's 6-hour limit (#2342)."""
    jobs = workflow("ci.yml")["jobs"]
    upload_steps = [
        (job_name, step)
        for job_name, job in jobs.items()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).split("@", 1)[0] == "actions/upload-artifact"
    ]
    assert upload_steps, "expected actions/upload-artifact steps in ci.yml"
    continue_on_error_steps: list[tuple[str, str]] = []
    for job_name, step in upload_steps:
        label = f"{job_name} / {step.get('name', step.get('uses'))}"
        raw_timeout = step.get("timeout-minutes")
        assert isinstance(raw_timeout, str) and raw_timeout.isascii() and raw_timeout.isdigit(), (
            f"{label} must set an integer timeout-minutes (got {raw_timeout!r})"
        )
        timeout = int(raw_timeout)
        assert 1 <= timeout <= 15, f"{label} timeout-minutes must be between 1 and 15 (got {timeout})"
        if "continue-on-error" in step and str(step["continue-on-error"]).lower() != "false":
            continue_on_error_steps.append((job_name, str(step.get("name", ""))))
    assert continue_on_error_steps == [
        ("studio-browser", "Upload verified sandbox browser profile"),
    ]


def _check(name: str, conclusion: str | None, started: str = "2026-11-29T10:00:00Z") -> dict:
    return {"name": name, "status": "COMPLETED" if conclusion else "IN_PROGRESS", "conclusion": conclusion, "startedAt": started}


def _pull(number: int = 1, **changes) -> dict:
    """An open pull request that is ready to queue; `changes` makes it not."""
    checks = changes.pop("checks", [_check("Quick checks", "SUCCESS"), _check("Linked issue", "SUCCESS")])
    pull = {
        "number": number, "isDraft": False, "mergeable": "MERGEABLE", "headRefOid": f"{number:040x}",
        "baseRefName": "main", "isCrossRepository": False, "author": {"login": "btxbtwn"}, "autoMergeRequest": None,
        "closingIssuesReferences": {"nodes": [{"number": number}]},
        "files": {"pageInfo": {"hasNextPage": False}, "nodes": [{"path": "anteroom/src/app/App.tsx", "changeType": "MODIFIED"}]},
        "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": [{"isResolved": True}]},
        "comments": {"pageInfo": {"hasPreviousPage": False}, "nodes": []},
        "commits": {"nodes": [{"commit": {
            "committedDate": "2026-11-29T09:00:00Z",
            "statusCheckRollup": {"contexts": {"pageInfo": {"hasNextPage": False}, "nodes": checks}},
        }}]},
    }
    pull.update(changes)
    return pull


_REVISION = {"path": "anteroom/server/anteroom/migrations/versions/abc_new.py", "changeType": "ADDED"}


def _with_revision(number: int, **changes) -> dict:
    return _pull(number, files={"pageInfo": {"hasNextPage": False}, "nodes": [_REVISION]}, **changes)


def test_a_ready_pull_request_is_queued() -> None:
    lane = _load_script("queue-ready-prs")
    assert lane.blocker(_pull()) is None


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"autoMergeRequest": {"enabledAt": "2026-11-29T09:30:00Z"}}, "already queued"),
        ({"isDraft": True}, "draft"),
        ({"isCrossRepository": True}, "from a fork"),
        ({"baseRefName": "release"}, "based on release"),
        ({"author": {"login": "dependabot"}}, "opened by a dependency bot"),
        ({"mergeable": "CONFLICTING"}, "mergeable is CONFLICTING"),
        ({"mergeable": "UNKNOWN"}, "mergeable is UNKNOWN"),
        ({"closingIssuesReferences": {"nodes": []}}, "no closing issue linked"),
        ({"checks": [_check("Linked issue", "SUCCESS")]}, "Quick checks is missing"),
        ({"checks": [_check("Quick checks", "SUCCESS"), _check("Linked issue", "FAILURE")]}, "Linked issue is FAILURE"),
        ({"checks": [_check("Quick checks", "SUCCESS"), _check("Linked issue", None)]}, "Linked issue is PENDING"),
        # The quick run a full run replaced is cancelled; only the newest run counts.
        ({"checks": [_check("Quick checks", "SUCCESS", "2026-11-29T10:00:00Z"), _check("Quick checks", "CANCELLED", "2026-11-29T10:05:00Z"),
                     _check("Linked issue", "SUCCESS")]}, "Quick checks is CANCELLED"),
        ({"checks": [_check("Quick checks", "SUCCESS"), _check("Linked issue", "SUCCESS"), _check("CI", "FAILURE")]},
         "CI is FAILURE on this head"),
        ({"reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": [{"isResolved": False}]}}, "1 open review thread(s)"),
        # A list cut short could hide a failed check or an open finding.
        ({"reviewThreads": {"pageInfo": {"hasNextPage": True}, "nodes": []}}, "too many review threads to read in one page"),
        ({"comments": {"pageInfo": {"hasPreviousPage": False},
                       "nodes": [{"createdAt": "2026-11-29T09:30:00Z", "body": "Disarmed: CI failed."}]}},
         "disarmed by a comment since its last commit"),
        # Unread older comments that are all newer than the head could hide a "Disarmed".
        ({"comments": {"pageInfo": {"hasPreviousPage": True},
                       "nodes": [{"createdAt": "2026-11-29T09:30:00Z", "body": "Looks good."}]}},
         "too many comments since its last commit to read"),
    ],
)
def test_a_pull_request_that_is_not_ready_stays_out_of_the_queue(changes: dict, why: str) -> None:
    lane = _load_script("queue-ready-prs")
    assert lane.blocker(_pull(**changes)) == why


def test_a_newer_commit_or_a_passing_full_run_clears_what_blocked_before() -> None:
    lane = _load_script("queue-ready-prs")
    # Disarmed before the head commit: the push answered it.
    old = {"createdAt": "2026-11-29T08:00:00Z", "body": "Disarmed: CI failed."}
    assert lane.blocker(_pull(comments={"pageInfo": {"hasPreviousPage": False}, "nodes": [old]})) is None
    # Unread comments older than one that already predates the head cannot apply to it.
    assert lane.blocker(_pull(comments={"pageInfo": {"hasPreviousPage": True}, "nodes": [old]})) is None
    rerun = [_check("Quick checks", "SUCCESS"), _check("Linked issue", "SUCCESS"),
             _check("CI", "FAILURE", "2026-11-29T10:00:00Z"), _check("CI", "SUCCESS", "2026-11-29T11:00:00Z")]
    assert lane.blocker(_pull(checks=rerun)) is None


def test_revision_pull_requests_are_queued_one_at_a_time_on_mains_head() -> None:
    lane = _load_script("queue-ready-prs")
    parents = {2: ["head"], 3: ["head"], 4: ["head"], 5: ["older"]}

    def plan(prs: list[dict], main_head: str | None = "head"):
        queue, skipped = lane.plan(prs, main_head, lambda pr, path: parents[pr["number"]])
        return [pr["number"] for pr in queue], dict(skipped)

    # Two ready revisions: the lower number goes, the other waits for it to land.
    assert plan([_with_revision(3), _pull(1), _with_revision(2)]) == (
        [1, 2], {3: "another queued pull request adds an Alembic revision"})
    # One is already queued: no second one joins it.
    queued = _with_revision(2, autoMergeRequest={"enabledAt": "2026-11-29T09:30:00Z"})
    assert plan([queued, _with_revision(3)]) == (
        [], {2: "already queued", 3: "another queued pull request adds an Alembic revision"})
    # Not re-parented on main's head yet: it waits, and never counts as the queued one.
    assert plan([_with_revision(5), _with_revision(4)]) == ([4], {5: "another queued pull request adds an Alembic revision"})
    assert plan([_with_revision(5)]) == ([], {5: "its Alembic revision is not on main's head head"})
    parents[4] = ["older"]
    assert plan([_with_revision(4), _with_revision(5)]) == ([], {
        4: "its Alembic revision is not on main's head head", 5: "its Alembic revision is not on main's head head"})
    assert plan([_with_revision(2)], None) == ([], {2: "main's single Alembic head could not be confirmed on this pass"})
    # A queued pull request with more files than were read might add a revision.
    large = _pull(2, autoMergeRequest={"enabledAt": "2026-11-29T09:30:00Z"},
                  files={"pageInfo": {"hasNextPage": True}, "nodes": []})
    assert plan([large, _with_revision(3)]) == (
        [], {2: "already queued", 3: "another queued pull request adds an Alembic revision"})


def test_mains_alembic_head_is_read_from_its_revision_files(tmp_path: Path) -> None:
    lane = _load_script("queue-ready-prs")
    (tmp_path / "a.py").write_text('revision = "a"\ndown_revision = None\n')
    (tmp_path / "b.py").write_text("revision: str = 'b'\ndown_revision: str | None = 'a'\n")
    assert lane.head_revision(tmp_path) == "b"
    (tmp_path / "c.py").write_text('revision = "c"\ndown_revision = "a"\n')
    assert lane.head_revision(tmp_path) is None
    (tmp_path / "d.py").write_text('revision = "d"\ndown_revision = ("b", "c")\n')
    assert lane.head_revision(tmp_path) == "d"
    assert lane.head_revision(ROOT / "anteroom" / "server" / "anteroom" / "migrations" / "versions")


def test_ready_pull_requests_are_queued_with_the_merge_lane_token_only() -> None:
    lane = workflow("queue-ready-prs.yml")
    assert lane["on"]["workflow_run"] == {"workflows": ["CI", "Linked issue"], "types": ["completed"]}
    assert lane["on"]["schedule"]
    assert lane["permissions"] == {"contents": "read"}
    job = lane["jobs"]["queue"]
    # An event the workflow token causes starts no workflow: the token that
    # queues is a separate one, kept where only main can read it.
    assert job["environment"] == "merge-lane"
    assert set(job["permissions"].values()) == {"read"}
    assert job["permissions"].get("actions") == "read"
    assert job["concurrency"] == {"group": "queue-ready-prs", "cancel-in-progress": "false"}
    # A run on main, a failed run and a cancelled run cannot make a pull request
    # ready, so they take no runner. The schedule and a manual run always pass.
    assert " ".join(job["if"].split()) == (
        "github.event_name != 'workflow_run' || "
        "(github.event.workflow_run.conclusion == 'success' && "
        "github.event.workflow_run.event == 'pull_request')"
    )
    checkout, queue = job["steps"]
    assert checkout["with"] == {"ref": "main", "persist-credentials": "false"}
    assert queue["env"] == {
        "GH_TOKEN": "${{ github.token }}",
        "MERGE_LANE_TOKEN": "${{ secrets.MERGE_LANE_TOKEN }}",
        "MERGE_QUEUE_ENABLED": "${{ vars.MERGE_QUEUE_ENABLED }}",
    }
    script = (ROOT / ".github" / "scripts" / "queue-ready-prs.py").read_text()
    # main's Alembic head counts only if main did not move after the checkout.
    assert 'head_revision(Path(args.versions)) if main_now == checkout_commit() else None' in script
    assert '"--auto"' in script and '"--merge"' in script and "--match-head-commit" in script
    assert "--admin" not in script and "--squash" not in script and "--rebase" not in script


def test_queue_ready_prs_merge_queue_mode_batches_ordinary_prs_and_blocks_evicted_loops() -> None:
    lane = _load_script("queue-ready-prs")
    ci_ok = [_check("CI", "SUCCESS"), _check("Linked issue", "SUCCESS")]
    ci_only = _pull(1, id="PR_1", checks=ci_ok)
    in_queue = _pull(2, id="PR_2", mergeQueueEntry={"id": "MQE_1", "position": 1, "state": "QUEUED"})
    evicted = _pull(
        3,
        id="PR_3",
        checks=ci_ok,
        timelineItems={"nodes": [{
            "createdAt": "2026-11-29T10:05:00Z",
            "reason": "BUILD_FAILED",
            "beforeCommit": {"oid": f"{3:040x}"},
        }]},
    )
    # Replacement commit created locally before the old head was evicted still qualifies
    # because beforeCommit.oid points at the evicted SHA, not the current head.
    re_pushed = _pull(
        4,
        id="PR_4",
        checks=ci_ok,
        timelineItems={"nodes": [{
            "createdAt": "2026-11-29T10:05:00Z",
            "reason": "BUILD_FAILED",
            "beforeCommit": {"oid": "f" * 40},
        }]},
    )
    mig_waiting = _with_revision(6, id="PR_6", checks=ci_ok)
    stale_quick_only = _pull(7, id="PR_7")

    queue, skipped = lane.plan(
        [ci_only, in_queue, evicted, re_pushed, mig_waiting, stale_quick_only],
        "head",
        lambda _pr, _path: ["head"],
        merge_queue=True,
    )
    assert [pr["number"] for pr in queue] == [1, 4]
    assert dict(skipped) == {
        2: "already in merge queue",
        3: "removed from merge queue (BUILD_FAILED) on this head",
        6: "waiting for the merge queue to drain before a deploy-sensitive pull request",
        7: "CI is missing",
    }

    # A deploy-sensitive PR already in the merge queue keeps ordinary PRs out so it rolls out solo.
    fly_in_queue = _pull(
        9,
        id="PR_9",
        files={"pageInfo": {"hasNextPage": False}, "nodes": [{"path": "deploy/fly/fly.toml", "changeType": "MODIFIED"}]},
        mergeQueueEntry={"id": "MQE_4", "position": 1, "state": "QUEUED"},
    )
    q_fly, skip_fly = lane.plan([fly_in_queue, ci_only], "head", lambda _pr, _path: ["head"], merge_queue=True)
    assert q_fly == []
    assert dict(skip_fly) == {
        9: "already in merge queue",
        1: "a deploy-sensitive pull request is in the merge queue",
    }

    # When the queue is empty and a deploy-sensitive PR goes first, ordinary PRs wait for it to land solo.
    mig_first = _with_revision(1, id="PR_10", checks=ci_ok)
    ordinary_after = _pull(2, id="PR_11", checks=ci_ok)
    q_solo, skip_solo = lane.plan([mig_first, ordinary_after], "head", lambda _pr, _path: ["head"], merge_queue=True)
    assert [pr["number"] for pr in q_solo] == [1]
    assert dict(skip_solo) == {2: "a deploy-sensitive pull request is in the merge queue"}

    calls: list[tuple[tuple[str, ...], str | None]] = []
    lane.gh = lambda *args, token=None, stdin=None: (calls.append((args, token)), "")[1]
    lane.queue_pull_request("btxbtwn/anteroom", ci_only, token="tok", merge_queue=True)
    lane.queue_pull_request("btxbtwn/anteroom", ci_only, token="tok", merge_queue=False)
    assert calls[0][0][:2] == ("api", "graphql")
    assert "enqueuePullRequest" in calls[0][0][3]
    assert f"prId={ci_only['id']}" in calls[0][0]
    assert f"head={ci_only['headRefOid']}" in calls[0][0]
    assert calls[0][1] == "tok"
    assert calls[1] == (
        ("pr", "merge", "1", "--repo", "btxbtwn/anteroom", "--auto", "--merge",
         "--match-head-commit", ci_only["headRefOid"]),
        "tok",
    )


def test_ci_uses_tmpfs_postgres_and_cached_uv_locked_installs() -> None:
    jobs = workflow("ci.yml")["jobs"]
    pg_options = jobs["studio-backend-postgres"]["services"]["postgres"]["options"]
    assert "--tmpfs /var/lib/postgresql/data:" in pg_options
    uv_steps = [
        step
        for job in jobs.values()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith("astral-sh/setup-uv@")
    ]
    assert uv_steps
    for step in uv_steps:
        assert step["with"]["enable-cache"] == "true"
        assert step["with"]["cache-dependency-glob"] == "anteroom/uv.lock"
    installer = (ROOT / "anteroom" / "scripts" / "install-locked.sh").read_text()
    assert "uv pip install" in installer
    assert "--require-hashes" in installer
    assert "--no-deps" in installer
    assert "--no-build-isolation" in installer


def test_hosted_browser_ci_runs_desktop_and_phone_on_isolated_ports() -> None:
    hosted = workflow("ci.yml")["jobs"]["studio-browser-hosted"]
    run_step = next(step for step in hosted["steps"] if step.get("name") == "Desktop and phone layouts (hosted)")["run"]
    assert "export ANTEROOM_HOSTED_PREBUILD=1" in run_step
    assert "--project=desktop" in run_step and "--project=phone" in run_step
    assert "ANTEROOM_PORT=4341 ANTEROOM_WEB_PORT=5195" in run_step
    assert "ANTEROOM_PORT=4343 ANTEROOM_WEB_PORT=5197" in run_step
    assert "PLAYWRIGHT_HOSTED_OUTPUT_DIR=e2e/results/hosted-desktop" in run_step
    assert "PLAYWRIGHT_HOSTED_OUTPUT_DIR=e2e/results/hosted-phone" in run_step
    assert 'VITE_CACHE_DIR="$RUNNER_TEMP/vite-hosted-desktop"' in run_step
    assert 'VITE_CACHE_DIR="$RUNNER_TEMP/vite-hosted-phone"' in run_step
    assert "wait \"$pid_desktop\"" in run_step and "wait \"$pid_phone\"" in run_step


def test_queue_ready_prs_pauses_when_main_ci_is_red_with_fix_main_escape_hatch() -> None:
    lane = _load_script("queue-ready-prs")
    # Newest completed non-cancelled push CI run determines whether main is red.
    assert lane.main_ci_failure_reason([
        {"id": 50, "status": "in_progress", "conclusion": None},
        {"id": 49, "status": "completed", "conclusion": "cancelled"},
        {"id": 48, "status": "completed", "conclusion": "failure"},
        {"id": 47, "status": "completed", "conclusion": "success"},
    ]) == "main's latest push CI run #48 ended with failure"
    assert lane.main_ci_failure_reason([
        {"id": 50, "status": "in_progress", "conclusion": None},
        {"id": 49, "status": "completed", "conclusion": "success"},
        {"id": 48, "status": "completed", "conclusion": "failure"},
    ]) is None

    ordinary = _pull(10)
    fix_main = _pull(11, labels={"nodes": [{"name": "fix-main"}]})
    queue, skipped = lane.plan(
        [ordinary, fix_main],
        "head",
        lambda _pr, _path: ["head"],
        main_ci_failure="main's latest push CI run #48 ended with failure",
    )
    assert [pr["number"] for pr in queue] == [11]
    assert dict(skipped) == {
        10: "paused while main is red (main's latest push CI run #48 ended with failure); add 'fix-main' label to override",
    }


@pytest.mark.parametrize(
    "path",
    [
        "deploy/fly/Dockerfile",
        ".dockerignore",
        "anteroom/pyproject.toml",
        "anteroom/uv.lock",
        "anteroom/package.json",
        "anteroom/package-lock.json",
    ],
)
def test_queue_ready_prs_gates_hosted_image_files_on_amd64_smoke(path: str) -> None:
    lane = _load_script("queue-ready-prs")
    files = {"pageInfo": {"hasNextPage": False}, "nodes": [{"path": path, "changeType": "MODIFIED"}]}
    missing_smoke = _pull(20, files=files)
    assert lane.blocker(missing_smoke) == "Build and smoke hosted image (amd64) is missing"

    failed_smoke = _pull(
        21,
        files=files,
        checks=[
            _check("Quick checks", "SUCCESS"),
            _check("Linked issue", "SUCCESS"),
            _check("Build and smoke hosted image (amd64)", "FAILURE"),
        ],
    )
    assert lane.blocker(failed_smoke) == "Build and smoke hosted image (amd64) is FAILURE"

    passed_smoke = _pull(
        22,
        files=files,
        checks=[
            _check("Quick checks", "SUCCESS"),
            _check("Linked issue", "SUCCESS"),
            _check("Build and smoke hosted image (amd64)", "SUCCESS"),
        ],
    )
    assert lane.blocker(passed_smoke) is None


def test_deploy_hosted_verifies_smoke_account_auth_before_migrations() -> None:
    steps = workflow("deploy-hosted.yml")["jobs"]["deploy"]["steps"]
    names = [step.get("name", step.get("uses", "")) for step in steps]
    auth_idx = names.index("Verify smoke account auth before migrations")
    migrate_idx = names.index("Apply pending migrations")
    assert auth_idx < migrate_idx
    auth_step = steps[auth_idx]
    assert "deploy/fly/release_smoke.py --auth-only" in auth_step["run"]
    assert auth_step["env"] == {
        "HOSTED_SMOKE_ACCOUNT": "${{ secrets.HOSTED_SMOKE_ACCOUNT }}",
        "SUPABASE_PUBLISHABLE_KEY": "${{ vars.SUPABASE_PUBLISHABLE_KEY }}",
    }


def test_check_sh_validates_extension_sample_untracked_js_skills_and_ios_models() -> None:
    script = (ROOT / "check.sh").read_text()
    assert "anteroom-extension/sample-listing.json" in script
    assert "git ls-files --others --exclude-standard 'anteroom-extension/*.js'" in script
    assert "skills/list-this/references/*.json" in script
    assert "./anteroom-ios/tools/test-models.sh" in script
