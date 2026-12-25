"""Regression tests for the required CI aggregator; standard library only."""
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name('required-checks.py')
GROUPS = ('frontend', 'backend', 'browser', 'health', 'audit', 'extension', 'relay')
JOBS = {
    'studio-frontend': 'frontend', 'studio-browser': 'browser',
    'studio-code-health': 'health', 'dependency-audit': 'audit',
    'studio-backend': 'backend', 'studio-backend-postgres': 'backend',
    'extension': 'extension', 'webhook-relay': 'relay',
}


def needs(selected=True):
    result = {name: {'result': 'success'} for name in ('changes', 'changelog', 'repo-checks')}
    result['changes']['outputs'] = {name: str(selected).lower() for name in GROUPS}
    result.update({name: {'result': 'success' if selected else 'skipped'} for name in JOBS})
    return result


class RequiredChecksTests(unittest.TestCase):
    def check(self, value, expected):
        payload = json.dumps(value) if not isinstance(value, str) else value
        proc = subprocess.run([sys.executable, str(SCRIPT)], env={**os.environ, 'NEEDS_JSON': payload},
                              text=True, capture_output=True, check=False)
        self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)
        self.assertNotIn('Traceback', proc.stderr)

    def test_blacksmith_is_opt_in_and_limited_to_same_repo_pr_jobs(self):
        workflow = (SCRIPT.parents[1] / 'workflows/ci.yml').read_text()
        jobs = re.split(r'^  ([\w-]+):\n', workflow.split('\njobs:', 1)[1], flags=re.M)
        paid = {name: runner for name, body in zip(jobs[1::2], jobs[2::2])
                for runner in re.findall(r'^    runs-on: (.*)$', body, re.M)
                if 'blacksmith' in runner}
        self.assertEqual(set(paid), {'changes', 'repo-checks', 'studio-frontend',
                                     'studio-code-health', 'studio-browser-projects'})
        for name, runner in paid.items():
            guard = ("vars.CI_BLACKSMITH == 'true' && github.event_name == 'pull_request' && "
                     "github.event.pull_request.head.repo.full_name == github.repository")
            if name == 'studio-browser-projects':
                guard += " && matrix.project == 'phone-webkit'"
            self.assertRegex(runner, r"^\$\{\{ " + re.escape(guard)
                             + r" && 'blacksmith-[248]vcpu-ubuntu-2604' \|\| 'ubuntu-latest' \}\}$")

    def test_all_selected_checks_pass(self):
        self.check(needs(), 0)

    def test_unchanged_components_can_skip(self):
        self.check(needs(False), 0)

    def test_selected_checks_cannot_skip(self):
        for name in JOBS:
            with self.subTest(name=name):
                value = needs()
                value[name]['result'] = 'skipped'
                self.check(value, 1)

    def test_required_unconditional_checks_cannot_skip(self):
        for name in ('changes', 'changelog', 'repo-checks'):
            value = needs(False)
            value[name]['result'] = 'skipped'
            self.check(value, 1)

    def test_failures_and_cancellations_never_pass_even_if_unselected(self):
        for state in ('failure', 'cancelled', '', 'pending', 'neutral'):
            for selected in (True, False):
                value = needs(selected)
                value['studio-backend']['result'] = state
                self.check(value, 1)

    def test_missing_or_unknown_contract_entries_fail(self):
        for name in needs():
            value = needs()
            del value[name]
            self.check(value, 1)
        value = needs()
        value['new-unmapped-job'] = {'result': 'success'}
        self.check(value, 1)
        for flag in (None, True, '', 'TRUE', 'unknown'):
            value = needs()
            value['changes']['outputs']['backend'] = flag
            self.check(value, 1)
        value = needs()
        del value['changes']['outputs']['backend']
        self.check(value, 1)

    def test_invalid_payload_fails_without_traceback(self):
        for value in ('', '{', '[]', 'null', '{"changes":null}'):
            self.check(value, 1)

    def test_workflow_calls_validator_with_complete_needs(self):
        workflow = SCRIPT.parents[1] / 'workflows' / 'ci.yml'
        text = workflow.read_text()
        self.assertIn('NEEDS_JSON: ${{ toJSON(needs) }}', text)
        self.assertIn('python3 .github/scripts/required-checks.py', text)
        self.assertIn('python3 .github/scripts/test-required-checks.py', text)
        aggregate = text.split('\n  ci:\n', 1)[1]
        block = aggregate.split('    needs:\n', 1)[1].split('    runs-on:', 1)[0]
        actual = set(re.findall(r'^      - ([a-z-]+)$', block, re.MULTILINE))
        self.assertEqual(actual, set(needs()))

    def _wait_script(self, workflow=None):
        if workflow is None:
            workflow = SCRIPT.parents[1] / 'workflows' / 'ci.yml'
        lines = workflow.read_text().splitlines()
        try:
            start = lines.index('  WAIT_FOR_GITHUB: |') + 1
        except ValueError as error:
            raise AssertionError(f'{workflow.name} must define WAIT_FOR_GITHUB before any checkout') from error
        script = []
        for line in lines[start:]:
            if not line:
                break
            if not line.startswith('    '):
                break
            script.append(line[4:])
        return textwrap.dedent('\n'.join(script))

    def test_every_workflow_checkout_waits_for_bounded_github_connectivity(self):
        for relative, expected in (('workflows/ci.yml', 13), ('workflows/dependency-audit.yml', 1)):
            with self.subTest(workflow=relative):
                workflow = SCRIPT.parents[1] / relative
                lines = workflow.read_text().splitlines()
                checkouts = [
                    index for index, line in enumerate(lines)
                    if line.strip().startswith('- uses: actions/checkout@')
                ]
                self.assertEqual(len(checkouts), expected)
                for index in checkouts:
                    preceding = [line.strip() for line in lines[max(0, index - 4):index]]
                    self.assertIn('- name: Wait for GitHub connectivity', preceding)
                    self.assertIn('working-directory: ${{ github.workspace }}', preceding)
                    self.assertIn('run: bash -e -c "$WAIT_FOR_GITHUB"', preceding)
                script = self._wait_script(workflow)
                self.assertIn('seq 1 20', script)
                self.assertIn('timeout 15 git ls-remote --exit-code', script)
                self.assertIn('sleep "$delay"', script)

    def _run_wait_script(self, script, *, fails):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            bin_dir = root / 'bin'
            bin_dir.mkdir()
            state = root / 'attempts'
            sleeps = root / 'sleeps'
            args = root / 'args'
            git = bin_dir / 'git'
            git.write_text(f'#!{sys.executable}\n' + textwrap.dedent('''\
                import os, pathlib, sys
                pathlib.Path(os.environ["STUB_ARGS"]).write_text("\\n".join(sys.argv[1:]))
                state = pathlib.Path(os.environ["STUB_STATE"])
                attempt = int(state.read_text()) if state.exists() else 0
                state.write_text(str(attempt + 1))
                sys.exit(0 if attempt >= int(os.environ["GIT_FAILS"]) else 128)
            '''))
            git.chmod(0o755)
            sleep = bin_dir / 'sleep'
            sleep.write_text('#!/bin/sh\nprintf "%s\\n" "$1" >> "$STUB_SLEEPS"\n')
            sleep.chmod(0o755)
            timeout = bin_dir / 'timeout'
            timeout.write_text('#!/bin/sh\nshift\nexec "$@"\n')
            timeout.chmod(0o755)
            result = subprocess.run(
                ['bash', '-e', '-c', script],
                env={
                    **os.environ,
                    'PATH': f'{bin_dir}{os.pathsep}{os.environ["PATH"]}',
                    'GITHUB_REPOSITORY': 'owner/repo',
                    'STUB_STATE': str(state),
                    'STUB_SLEEPS': str(sleeps),
                    'STUB_ARGS': str(args),
                    'GIT_FAILS': str(fails),
                },
                capture_output=True,
                text=True,
                timeout=10,
            )
            return {
                'returncode': result.returncode,
                'stdout': result.stdout,
                'stderr': result.stderr,
                'attempts': int(state.read_text()) if state.exists() else 0,
                'sleeps': sleeps.read_text().splitlines() if sleeps.exists() else [],
                'args': args.read_text().splitlines() if args.exists() else [],
            }

    def test_wait_for_github_script_retries_window_and_fails_closed(self):
        script = self._wait_script()
        recovered = self._run_wait_script(script, fails=2)
        self.assertEqual(recovered['returncode'], 0, recovered['stderr'])
        self.assertEqual(recovered['attempts'], 3)
        self.assertEqual(recovered['sleeps'], ['5', '10'])
        self.assertEqual(recovered['args'][:2], ['ls-remote', '--exit-code'])
        self.assertIn('https://github.com/owner/repo.git', recovered['args'])
        self.assertIn('HEAD', recovered['args'])

        exhausted = self._run_wait_script(script, fails=99)
        self.assertEqual(exhausted['returncode'], 1)
        self.assertEqual(exhausted['attempts'], 20)
        self.assertEqual(len(exhausted['sleeps']), 19)
        self.assertEqual(exhausted['sleeps'][:4], ['5', '10', '20', '40'])
        self.assertTrue(all(delay == '60' for delay in exhausted['sleeps'][4:]))
        self.assertIn('retrying in 60s', exhausted['stdout'])
        self.assertIn('remained unreachable after 20 attempts', exhausted['stderr'])


if __name__ == '__main__':
    unittest.main()
