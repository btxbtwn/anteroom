"""Verification evidence only. Nothing here authorizes or performs deployment."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess

SHA = re.compile(r'[0-9a-f]{40}')
HEX64 = re.compile(r'[0-9a-f]{64}')
# Active incident for new Descendant verification (`prepare`) and Deploy hosted
# eligibility: #2617. Sixteen merges on main failed push CI between production
# 3804f48e and the corrected 82e9e90f (#2614). The reviewed manifest below
# carries every failed commit's run, attempt, jobs and causes, the edited test
# files, and what this evidence does not show. HISTORICAL is the first failed
# merge and CORRECTED the last correcting merge. Archived receipts keep their
# own pair on EvidencePin (historical_failure / correcting_merge); do not reuse
# these constants when inspecting older pins such as cc22db3f / 9c5df2f6.
HISTORICAL = '0818154ea8329f0ab3569de1db5cb4f9b40f0e41'
CORRECTED = '82e9e90fe094a9686b028e2a98d1e44fa62dd22d'
INCIDENT_MANIFEST = '.github/recovery/incident-2617.json'
INCIDENT_CAUSES = ('A', 'B', 'C', 'D')
# #2742 is an opt-in evidence run. The hosted checkpoint still uses the #2617 defaults.
WEBKIT_INCIDENT = '2742'
WEBKIT_MANIFEST = '.github/recovery/incident-2742.json'
WEBKIT_HISTORICAL = 'f71344b0a11ede3813e4395a49a30c51c2092376'
WEBKIT_CORRECTED = '6b5cf69ef678f72bf74d0bc1fc60a5769277b156'
# The remaining single-case constants describe archived schema 1 and 2 receipts.
REGRESSION = 'server/tests/test_hosted_assistant.py::test_shop_snapshot_survives_calculation_longer_than_the_idle_transaction_deadline'
BROWSER_REGRESSION_PROJECT = 'phone-webkit'
BROWSER_REGRESSION_FILE = 'anteroom/e2e/chatStreaming.e2e.ts'
BROWSER_REGRESSION_TITLE = 'a reply delivered in large chunks is revealed word by word'
BROWSER_REGRESSION_KEY = f'{BROWSER_REGRESSION_PROJECT}\0{BROWSER_REGRESSION_FILE}\0{BROWSER_REGRESSION_TITLE}'
BROWSER_REGRESSION_BLOB = '0f040c3572c8c5a9c1e024c70be72dc11fcbc5f9'
BROWSER_PROJECTS = ('desktop', 'phone', 'phone-webkit')
BROWSER_OUTCOMES = ('passed', 'failed', 'skipped', 'timedOut')
WORKFLOW = '.github/workflows/verify-corrected-descendant.yml'
# Names are the real expanded reusable CI jobs, not merely its aggregate result.
BASE_NON_BACKEND_CHECKS = {'Changed components', 'Repo checks', 'Changelog', 'Studio frontend',
                           'Studio code health', 'Studio browser tests (sandbox)', 'Studio browser tests (hosted)',
                           'Studio browser project (desktop)', 'Studio browser project (phone)',
                           'Studio browser project (phone-webkit 1/2)', 'Studio browser project (phone-webkit 2/2)',
                           'Studio browser execution (hosted)',
                           'Extension', 'CI', 'Audit locked Python dependencies', 'Webhook relay'}
BACKEND_SHARD_COUNTS = (4, 4)


def backend_checks(sqlite_shards: int = BACKEND_SHARD_COUNTS[0], postgres_shards: int = BACKEND_SHARD_COUNTS[1]) -> set[str]:
    return (
        {f'Studio backend ({i}/{sqlite_shards})' for i in range(1, sqlite_shards + 1)}
        | {f'Studio backend Postgres ({i}/{postgres_shards})' for i in range(1, postgres_shards + 1)}
    )


CHECKS = BASE_NON_BACKEND_CHECKS | backend_checks()
PROJECT_CHECKS = {
    'Studio browser project (desktop)',
    'Studio browser project (phone)',
    'Studio browser project (phone-webkit 1/2)',
    'Studio browser project (phone-webkit 2/2)',
    'Studio browser execution (hosted)',
}
THREE_PROJECT_CHECKS = (CHECKS - {'Studio browser project (phone-webkit 1/2)', 'Studio browser project (phone-webkit 2/2)'}) | {'Studio browser project (phone-webkit)'}
SINGLE_VM_CHECKS = (THREE_PROJECT_CHECKS - {f'Studio browser project ({project})' for project in BROWSER_PROJECTS}) | {'Studio browser execution (sandbox)'}
# Immutable contract of the configured historical recovery receipt. Absence of
# a version declaration on any other blob is not evidence of a legacy layout.
LEGACY_CI_BLOB = 'be450a74d6fdeb4d309b1156337e0d10397c4406'


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def git(*args: str) -> str:
    return subprocess.run(['git', *args], check=True, capture_output=True, timeout=15).stdout.decode('utf-8', errors='surrogateescape').rstrip('\n')


def require_sha(value: str) -> str:
    if not isinstance(value, str) or SHA.fullmatch(value) is None:
        raise ValueError('Expected a full lowercase commit SHA.')
    return value


def _strict_json(text: str):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate JSON key.')
            result[key] = value
        return result
    return json.loads(text, object_pairs_hook=unique,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Non-finite JSON.')))


def _text(value, limit: int = 600) -> bool:
    return isinstance(value, str) and 0 < len(value) <= limit and value == value.strip()


def validate_incident(manifest, *, incident_id='2617') -> dict:
    """Shape of the reviewed incident manifest. Git and GitHub bind its contents separately."""
    if incident_id not in ('2617', WEBKIT_INCIDENT):
        raise ValueError('Unknown verification incident.')
    webkit = incident_id == WEBKIT_INCIDENT
    if not isinstance(manifest, dict) or type(manifest.get('schema')) is not int or manifest['schema'] != 1:
        raise ValueError('Invalid incident manifest schema.')
    expected_keys = {'schema', 'incident', 'repository', 'production_base', 'final_correction', 'corrections',
                     'causes', 'failures', 'changed_files', 'required_pytest', 'required_browser',
                     'supplemental_browser', 'not_evidenced'}
    if webkit:
        expected_keys.add('unchanged_browser_files')
    if set(manifest) != expected_keys or not _text(manifest['incident'], 40) or not _text(manifest['repository'], 140):
        raise ValueError('Incident manifest has missing or unknown fields.')
    require_sha(manifest['production_base'])
    require_sha(manifest['final_correction'])
    causes = manifest['causes']
    if (not isinstance(causes, dict) or any(not isinstance(name, str) for name in causes)
            or tuple(sorted(causes)) != (('A',) if webkit else INCIDENT_CAUSES) or any(
            not isinstance(c, dict) or set(c) != {'summary', 'fingerprints', 'correction'}
            or not _text(c['summary']) or not _text(c['correction'])
            or not isinstance(c['fingerprints'], list) or not c['fingerprints']
            or any(not _text(f) for f in c['fingerprints']) for c in causes.values())):
        raise ValueError('Every diagnosed cause needs a summary, fingerprints and how it was corrected.')
    failures = manifest['failures']
    if not isinstance(failures, list) or not failures:
        raise ValueError('The incident must list its failed commits.')
    seen_runs, seen_jobs = set(), set()
    for failure in failures:
        if not isinstance(failure, dict) or set(failure) != {
                'sha', 'pull_request', 'run_id', 'attempt', 'conclusion', 'causes', 'jobs'}:
            raise ValueError('Malformed failed-commit record.')
        require_sha(failure['sha'])
        if (any(type(failure[k]) is not int or failure[k] < 1 for k in ('pull_request', 'run_id', 'attempt'))
                or failure['conclusion'] != 'failure' or failure['run_id'] in seen_runs
                or not isinstance(failure['causes'], list) or not failure['causes']
                or any(not isinstance(c, str) for c in failure['causes'])
                or len(set(failure['causes'])) != len(failure['causes'])
                or any(c not in causes for c in failure['causes'])
                or not isinstance(failure['jobs'], list) or not failure['jobs']):
            raise ValueError('Each failed commit needs its own failed push CI run, attempt, causes and jobs.')
        seen_runs.add(failure['run_id'])
        for job in failure['jobs']:
            if (not isinstance(job, dict) or set(job) != {'id', 'name', 'conclusion'}
                    or type(job['id']) is not int or job['id'] < 1 or job['id'] in seen_jobs
                    or not _text(job['name'], 120) or not isinstance(job['conclusion'], str)
                    or job['conclusion'] not in ('failure', 'cancelled', 'timed_out')):
                raise ValueError('Malformed or repeated non-passing job record.')
            seen_jobs.add(job['id'])
        if [j['name'] for j in failure['jobs']].count('CI') != 1:
            raise ValueError('Each failed run must record its failed aggregate CI job.')
    shas = [f['sha'] for f in failures]
    if len(set(shas)) != len(shas) or {c for f in failures for c in f['causes']} != set(causes):
        raise ValueError('Failed commits must be unique and every cause must occur.')
    corrections = manifest['corrections']
    if (not isinstance(corrections, list) or not corrections or any(
            not isinstance(c, dict) or set(c) != {'cause', 'sha', 'pull_request'}
            or not isinstance(c['cause'], str) or c['cause'] not in causes
            or type(c['pull_request']) is not int or c['pull_request'] < 1 for c in corrections)):
        raise ValueError('Malformed correction record.')
    for correction in corrections:
        require_sha(correction['sha'])
    changed = manifest['changed_files']
    if (not isinstance(changed, list) or not changed or any(
            not isinstance(c, dict)
            or set(c) != {'path', 'kind', 'cause', 'red_sha', 'red_blob', 'corrected_blob', 'statement'}
            or not _text(c['path'], 300) or c['path'].startswith('/') or '..' in c['path'].split('/')
            or not isinstance(c['kind'], str) or c['kind'] not in ('test', 'product')
            or not isinstance(c['cause'], str) or c['cause'] not in causes or not _text(c['statement'])
            for c in changed) or len({c['path'] for c in changed}) != len(changed)):
        raise ValueError('Every edited expectation must be declared once, with a statement of what changed.')
    for item in changed:
        for key in ('red_sha', 'red_blob', 'corrected_blob'):
            require_sha(item[key])
        if item['red_blob'] == item['corrected_blob'] or item['red_sha'] not in shas:
            raise ValueError('A declared change must differ from a failed commit in this incident.')
    pytest_cases = manifest['required_pytest']
    # #2742 had no backend regression. Its full database collections still run and must match.
    if (not isinstance(pytest_cases, list) or (not webkit and not pytest_cases) or any(
            not isinstance(c, dict) or set(c) != {'cause', 'database', 'nodeid'}
            or not isinstance(c['cause'], str) or c['cause'] not in causes
            or not isinstance(c['database'], str) or c['database'] not in ('sqlite', 'postgres')
            or not _text(c['nodeid']) for c in pytest_cases)
            or len({(c['database'], c['nodeid']) for c in pytest_cases}) != len(pytest_cases)):
        raise ValueError('Malformed or repeated required backend test.')
    browser_cases = manifest['required_browser']
    if (not isinstance(browser_cases, list) or not browser_cases or any(
            not isinstance(c, dict) or set(c) != {'cause', 'project', 'file', 'title'}
            or not isinstance(c['cause'], str) or c['cause'] not in causes
            or not isinstance(c['project'], str) or c['project'] not in BROWSER_PROJECTS
            or not _text(c['file'], 300) or not _text(c['title'])
            for c in browser_cases)
            or len({browser_key(c) for c in browser_cases}) != len(browser_cases)
            or 'phone-webkit' not in {c['project'] for c in browser_cases}
            or not {'desktop', 'phone'} & {c['project'] for c in browser_cases}):
        raise ValueError('Required browser cases must be unique and cover both browser engines.')
    supplemental = manifest['supplemental_browser']
    if webkit:
        unchanged = manifest['unchanged_browser_files']
        case_files = {c['file'] for c in browser_cases}
        if (manifest['incident'] != WEBKIT_INCIDENT or shas != [WEBKIT_HISTORICAL] or supplemental != []
                or not isinstance(unchanged, dict) or set(unchanged) != case_files or len(case_files) != 2
                or len(browser_cases) != 6
                or {(c['file'], c['project']) for c in browser_cases}
                != {(file, project) for file in case_files for project in BROWSER_PROJECTS}):
            raise ValueError('Expected both #2742 specs in every browser project for the single historical failure.')
        for blob in unchanged.values():
            require_sha(blob)
    by_sha = {f['sha']: f for f in failures}
    if not isinstance(supplemental, list) or any(
            not isinstance(c, dict)
            or set(c) != {'project', 'file', 'title', 'unchanged_blob', 'observed', 'statement'}
            or not isinstance(c['project'], str) or c['project'] not in BROWSER_PROJECTS
            or not _text(c['file'], 300) or not _text(c['title'])
            or not _text(c['statement'], 900) or not isinstance(c['observed'], dict)
            or set(c['observed']) != {'sha', 'run_id', 'attempt', 'job_id', 'first_attempt', 'retry'}
            or any(type(c['observed'][k]) is not int or c['observed'][k] < 1 for k in ('run_id', 'attempt', 'job_id'))
            or c['observed']['first_attempt'] != 'failed' or c['observed']['retry'] != 'passed'
            for c in supplemental):
        raise ValueError('Malformed supplemental browser case.')
    for case in supplemental:
        require_sha(case['unchanged_blob'])
        observed = case['observed']
        failure = by_sha.get(observed['sha'])
        # The retry is recorded against the job it happened in; it adds no failed job of its own.
        if (failure is None or failure['run_id'] != observed['run_id'] or failure['attempt'] != observed['attempt']
                or observed['job_id'] not in {j['id'] for j in failure['jobs']}):
            raise ValueError('A supplemental retry must be recorded in a job of a failed commit of this incident.')
    if len({browser_key(c) for c in [*browser_cases, *supplemental]}) != len(browser_cases) + len(supplemental):
        raise ValueError('Supplemental browser cases must not repeat a required case.')
    missing = manifest['not_evidenced']
    if not isinstance(missing, list) or not missing or any(not _text(m, 900) for m in missing):
        raise ValueError('The incident must state what its evidence does not show.')
    return manifest


def browser_key(case: dict) -> str:
    return digest(f"{case['project']}\0{case['file']}\0{case['title']}")


def incident_source(read_git, target: str, production: str, *, incident_id='2617') -> dict:
    """The incident as Git shows it at target. Raises unless the manifest matches history exactly."""
    manifest_path, historical, corrected = (
        (WEBKIT_MANIFEST, WEBKIT_HISTORICAL, WEBKIT_CORRECTED)
        if incident_id == WEBKIT_INCIDENT else (INCIDENT_MANIFEST, HISTORICAL, CORRECTED)
    )
    blob = require_sha(read_git('rev-parse', f'{target}:{manifest_path}'))
    manifest = validate_incident(_strict_json(read_git('cat-file', 'blob', blob)), incident_id=incident_id)
    failures = [f['sha'] for f in manifest['failures']]
    if (manifest['production_base'] != production or failures[0] != historical
            or manifest['final_correction'] != corrected):
        raise ValueError('Incident manifest does not match the declared production base or the active incident.')
    span = read_git('rev-list', '--first-parent', '--reverse', f'{production}..{target}').splitlines()
    if corrected not in span or any(sha not in span for sha in failures):
        raise ValueError('Every failed commit and the final correction must follow production on main.')
    final = span.index(corrected)
    if [sha for sha in span[:final] if sha in failures] != failures:
        raise ValueError('Failed commits must be listed in main order and precede the final correction.')
    for correction in manifest['corrections']:
        if correction['sha'] not in span[:final + 1]:
            raise ValueError('Every correction must be on main at or before the final correction.')
    for item in manifest['changed_files']:
        # An edited test defines what the green result asserts, so the target must
        # still hold exactly the reviewed one. A product file may move on: the
        # whole suite runs at the target, and only its recorded change is bound.
        if (read_git('rev-parse', f"{item['red_sha']}:{item['path']}") != item['red_blob']
                or read_git('rev-parse', f"{corrected}:{item['path']}") != item['corrected_blob']
                or (item['kind'] == 'test'
                    and read_git('rev-parse', f"{target}:{item['path']}") != item['corrected_blob'])):
            raise ValueError(
                f"{item['path']} is not the reviewed corrected file at the target, or not the recorded failing one.")
    if incident_id == WEBKIT_INCIDENT:
        for path, expected in manifest['unchanged_browser_files'].items():
            if any(read_git('rev-parse', f'{commit}:{path}') != expected for commit in (historical, corrected, target)):
                raise ValueError(f'{path} must be unchanged between the historical failure, correction and target.')
    for case in manifest['supplemental_browser']:
        if (read_git('rev-parse', f"{case['observed']['sha']}:{case['file']}") != case['unchanged_blob']
                or read_git('rev-parse', f"{target}:{case['file']}") != case['unchanged_blob']):
            raise ValueError(f"{case['file']} must be unchanged between the observed retry and the target.")
    return {
        'incident': manifest['incident'], 'incident_manifest': manifest_path, 'incident_blob': blob,
        'failures': manifest['failures'],
        'changed_files': [{k: item[k] for k in ('path', 'kind', 'red_blob', 'corrected_blob', 'statement')}
                          for item in manifest['changed_files']],
        'required_pytest_sha256': {
            database: sorted(digest(c['nodeid']) for c in manifest['required_pytest'] if c['database'] == database)
            for database in ('sqlite', 'postgres')},
        # Corrected cases and supplemental ones alike must pass on the first attempt.
        'required_browser': sorted(({'key_sha256': browser_key(c), 'project': c['project']}
                                    for c in [*manifest['required_browser'], *manifest['supplemental_browser']]),
                                   key=lambda c: c['key_sha256']),
        'supplemental_browser': sorted(({'key_sha256': browser_key(c), 'project': c['project'],
                                         'unchanged_blob': c['unchanged_blob'], 'observed': c['observed'],
                                         'statement': c['statement']}
                                        for c in manifest['supplemental_browser']), key=lambda c: c['key_sha256']),
        'not_evidenced': manifest['not_evidenced'],
    }


def build_source(read_git, target: str, production: str, repository: str, run_id: str, attempt: str,
                 *, incident_id='2617') -> dict:
    """Schema 3 source document. `prepare` and the receipt inspector both build it from Git alone."""
    require_sha(target)
    require_sha(production)
    main = read_git('rev-list', '--first-parent', 'origin/main').splitlines()
    if target not in main or production not in main or main.index(target) >= main.index(production):
        raise ValueError('Production base must precede target on main first-parent history.')
    incident = incident_source(read_git, target, production, incident_id=incident_id)
    files = [p for p in read_git('diff', '--name-only', '--no-renames', '-z', f'{production}..{target}').split('\0') if p]
    return {'schema': 3, 'repository': repository, 'target': target,
            'tree': read_git('rev-parse', f'{target}^{{tree}}'), 'production_base': production,
            'production_base_is_live_verified': False,
            'historical_failure': WEBKIT_HISTORICAL if incident_id == WEBKIT_INCIDENT else HISTORICAL,
            'correcting_merge': WEBKIT_CORRECTED if incident_id == WEBKIT_INCIDENT else CORRECTED,
            **incident,
            'span': read_git('rev-list', '--first-parent', '--reverse', f'{production}..{target}').splitlines(),
            'native_changes': [p for p in files if p.startswith(('anteroom-ios/', 'contracts/'))
                               or p == 'anteroom/server/anteroom/desktop.py'],
            'migration_changes': [p for p in files if '/migrations/' in p],
            'workflow': WORKFLOW,
            'workflow_blob': read_git('rev-parse', f'{target}:{WORKFLOW}'),
            'ci_blob': read_git('rev-parse', f'{target}:.github/workflows/ci.yml'),
            'run_id': run_id, 'attempt': attempt,
            'event': 'workflow_dispatch', 'deployment_authorized': False}


def prepare(target: str, production: str, *, incident_id='2617') -> dict:
    require_sha(target)
    require_sha(production)
    if os.environ['GITHUB_EVENT_NAME'] != 'workflow_dispatch':
        raise ValueError('Only the isolated manual verification event is supported.')
    if git('rev-parse', 'HEAD') != target or os.environ['GITHUB_SHA'] != target:
        raise ValueError('Input, workflow event and checked-out target must match.')
    source = build_source(git, target, production, os.environ.get('GITHUB_REPOSITORY', ''),
                          os.environ.get('GITHUB_RUN_ID', ''), os.environ.get('GITHUB_RUN_ATTEMPT', ''),
                          incident_id=incident_id)
    if not source['repository'] or not source['run_id'].isdecimal() or not source['attempt'].isdecimal():
        raise ValueError('Missing GitHub repository, run or attempt provenance.')
    return source


def observe_failures(fetch, failures: list[dict]) -> list[dict]:
    """Read each failed commit's push CI from GitHub; raise unless it is still exactly as recorded.

    A re-run, a second push run, a changed conclusion or a different set of
    non-passing jobs means the reviewed record no longer describes main.
    """
    observed = []
    for failure in failures:
        sha = failure['sha']
        runs = fetch(f'actions/workflows/ci.yml/runs?head_sha={sha}&event=push&per_page=100')
        if (not isinstance(runs, dict) or runs.get('total_count') != 1
                or not isinstance(runs.get('workflow_runs'), list) or len(runs['workflow_runs']) != 1):
            raise ValueError(f'Expected exactly one push CI run on {sha[:8]}.')
        run = runs['workflow_runs'][0]
        if (run.get('id') != failure['run_id'] or run.get('run_attempt') != failure['attempt']
                or run.get('head_sha') != sha or run.get('head_branch') != 'main' or run.get('event') != 'push'
                or run.get('status') != 'completed' or run.get('conclusion') != failure['conclusion']):
            raise ValueError(f'Push CI on {sha[:8]} is no longer the recorded failed run and attempt.')
        jobs = all_jobs(fetch, str(failure['run_id']), str(failure['attempt']))
        if any(j.get('status') != 'completed' for j in jobs):
            raise ValueError(f'Push CI on {sha[:8]} has unfinished jobs.')
        bad = sorted(({'id': j['id'], 'name': j['name'], 'conclusion': j['conclusion']} for j in jobs
                      if j.get('conclusion') not in ('success', 'skipped')), key=lambda j: j['id'])
        if bad != sorted(failure['jobs'], key=lambda j: j['id']):
            raise ValueError(f'Non-passing jobs on {sha[:8]} differ from the recorded ones.')
        observed.append({'sha': sha, 'run_id': failure['run_id'], 'attempt': failure['attempt'],
                         'conclusion': failure['conclusion'], 'non_passing_jobs': len(bad),
                         'passed_jobs': sum(j.get('conclusion') == 'success' for j in jobs),
                         'skipped_jobs': sum(j.get('conclusion') == 'skipped' for j in jobs)})
    return observed


def all_jobs(fetch, run_id: str, attempt: str) -> list[dict]:
    """Read this exact attempt; fail on truncated, repeated or inconsistent pages."""
    if not run_id.isdecimal() or not attempt.isdecimal():
        raise ValueError('Run and attempt must be numeric.')
    jobs = []
    expected = None
    for page in range(1, 21):
        data = fetch(f'actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100&page={page}')
        if not isinstance(data, dict) or not isinstance(data.get('jobs'), list):
            raise ValueError('Invalid jobs response.')
        total = data.get('total_count')
        if type(total) is not int or total < 1 or (expected is not None and total != expected):
            raise ValueError('Inconsistent job inventory.')
        expected = total
        jobs.extend(data['jobs'])
        if len({j['id'] for j in jobs}) != len(jobs) or len(jobs) > expected:
            raise ValueError('Repeated or excess jobs.')
        if len(jobs) == expected:
            return jobs
        if len(data['jobs']) != 100:
            raise ValueError('Truncated jobs page.')
    raise ValueError('Job inventory exceeds the bounded page limit.')


def backend_shard_counts(ci_blob: str, read_git=git) -> tuple[int, int]:
    require_sha(ci_blob)
    if ci_blob == LEGACY_CI_BLOB:
        return (2, 2)
    try:
        text = read_git('cat-file', 'blob', ci_blob)
    except subprocess.CalledProcessError as error:
        raise ValueError('Unknown verification workflow identity.') from error
    sq = re.search(r'^\s+name: Studio backend \(\$\{\{ matrix\.group \}\}/(\d+)\)$', text, re.MULTILINE)
    pg = re.search(r'^\s+name: Studio backend Postgres \(\$\{\{ matrix\.group \}\}/(\d+)\)$', text, re.MULTILINE)
    if sq is None or pg is None:
        return BACKEND_SHARD_COUNTS
    return (int(sq.group(1)), int(pg.group(1)))


def job_contract(ci_blob: str, read_git=git) -> set[str]:
    require_sha(ci_blob)
    if ci_blob == LEGACY_CI_BLOB:
        return (BASE_NON_BACKEND_CHECKS - PROJECT_CHECKS) | backend_checks(2, 2)
    try:
        text = read_git('cat-file', 'blob', ci_blob)
    except subprocess.CalledProcessError as error:
        raise ValueError('Unknown verification workflow identity.') from error
    contracts = re.findall(r'^# verification-job-contract: (\S+)$', text, re.MULTILINE)
    sq_match = re.search(r'^\s+name: Studio backend \(\$\{\{ matrix\.group \}\}/(\d+)\)$', text, re.MULTILINE)
    pg_match = re.search(r'^\s+name: Studio backend Postgres \(\$\{\{ matrix\.group \}\}/(\d+)\)$', text, re.MULTILINE)
    sq = int(sq_match.group(1)) if sq_match else BACKEND_SHARD_COUNTS[0]
    pg = int(pg_match.group(1)) if pg_match else BACKEND_SHARD_COUNTS[1]
    base = BASE_NON_BACKEND_CHECKS | backend_checks(sq, pg)
    v1_base = (base - {'Studio browser project (phone-webkit 1/2)', 'Studio browser project (phone-webkit 2/2)'}) | {'Studio browser project (phone-webkit)'}
    if contracts == ['browser-single-vm-v2']:
        return (v1_base - {f'Studio browser project ({project})' for project in BROWSER_PROJECTS}) | {'Studio browser execution (sandbox)'}
    if contracts == ['browser-projects-v2']:
        return base
    if contracts == ['browser-projects-v1']:
        return v1_base
    raise ValueError('Unknown verification workflow identity or job contract.')


def validate_jobs(jobs: list[dict], ci_blob: str | None = None, read_git=git) -> list[dict]:
    expected = job_contract(ci_blob or git('rev-parse', 'HEAD:.github/workflows/ci.yml'), read_git)
    if any(not j['name'].startswith('checks / ') and j['name'] not in {'prepare', 'evidence'} for j in jobs):
        raise ValueError('Unknown job outside the verification contract.')
    checks = [j for j in jobs if j['name'].startswith('checks / ')]
    names = [j['name'].removeprefix('checks / ').removeprefix('Dependency audit / ') for j in checks]
    if set(names) != expected or len(names) != len(expected):
        raise ValueError('Expanded jobs do not match the complete verification contract.')
    if any(j.get('status') != 'completed' or j.get('conclusion') != 'success' for j in checks):
        raise ValueError('Every verification job must complete successfully; skips are not evidence.')
    return [{'id': j['id'], 'name': j['name'], 'conclusion': j['conclusion']} for j in checks]


def validate_inventory(payloads: list[dict], manifest: dict, *, shard_counts: tuple[int, int] | None = None) -> dict:
    if any(type(p.get('group')) is not int for p in payloads):
        raise ValueError('Shard groups must be integers.')
    slots = [(p['database'], p['group']) for p in payloads]
    if shard_counts is not None:
        sqlite_shards, postgres_shards = shard_counts
    else:
        sqlite_shards = sum(1 for db, _ in slots if db == 'sqlite')
        postgres_shards = sum(1 for db, _ in slots if db == 'postgres')
        if sqlite_shards not in (2, 4) or postgres_shards not in (2, 4) or sqlite_shards != postgres_shards:
            raise ValueError('All shards of each database are required exactly once.')
    expected_slots = (
        {('sqlite', group) for group in range(1, sqlite_shards + 1)}
        | {('postgres', group) for group in range(1, postgres_shards + 1)}
    )
    if len(slots) != len(expected_slots) or set(slots) != expected_slots:
        raise ValueError('All shards of each database are required exactly once.')
    summary = {}
    for database in ('sqlite', 'postgres'):
        shards = [p for p in payloads if p['database'] == database]
        for p in shards:
            if any(p.get(k) != manifest[k] for k in ('target', 'run_id', 'attempt', 'tree')):
                raise ValueError('Inventory target/tree/run/attempt mismatch.')
            for key in ('expected', 'selected', 'passed', 'skipped'):
                values = p.get(key)
                if not isinstance(values, list) or len(set(values)) != len(values) or any(
                    not isinstance(v, str) or HEX64.fullmatch(v) is None for v in values
                ):
                    raise ValueError('Malformed or duplicate inventory identifiers.')
            selected, passed, skipped = (set(p[k]) for k in ('selected', 'passed', 'skipped'))
            if not selected or passed & skipped or passed | skipped != selected:
                raise ValueError('Selected tests must have a terminal passing or skipped outcome.')
        expected = set(shards[0]['expected'])
        if not expected or any(set(p['expected']) != expected for p in shards[1:]):
            raise ValueError('Shard union must equal independent full collection, without overlap.')
        union = set()
        for p in shards:
            selected = set(p['selected'])
            if union & selected:
                raise ValueError('Shard union must equal independent full collection, without overlap.')
            union |= selected
        if union != expected:
            raise ValueError('Shard union must equal independent full collection, without overlap.')
        passed = set().union(*(set(p['passed']) for p in shards))
        if manifest.get('schema') == 3:
            if not set(manifest['required_pytest_sha256'][database]) <= passed:
                raise ValueError('Every corrected backend test of the incident must actually pass, not skip.')
        elif database == 'postgres' and digest(REGRESSION) not in passed:
            raise ValueError('The historical Postgres regression must actually pass, not skip.')
        summary[database] = {'collected': len(expected), 'passed': len(passed),
                             'skipped': len(expected - passed), 'inventory_sha256': digest('\n'.join(sorted(expected)))}
    return summary


def validate_browser_inventory(payload: dict, manifest: dict) -> dict:
    incident = manifest.get('schema') == 3
    if (not isinstance(payload, dict) or type(payload.get('schema')) is not int
            or payload['schema'] != (2 if incident else 1)):
        raise ValueError('Invalid sandbox browser inventory schema.')
    if any(payload.get(k) != manifest[k] for k in ('target', 'tree', 'ci_blob', 'run_id', 'attempt')):
        raise ValueError('Sandbox browser inventory target/tree/ci_blob/run/attempt mismatch.')
    if incident:
        regressions = payload.get('regressions')
        if (not isinstance(regressions, list) or any(
                not isinstance(r, dict) or set(r) != {'key_sha256', 'project', 'case_id'}
                or not isinstance(r['case_id'], str) or HEX64.fullmatch(r['case_id']) is None
                for r in regressions)
                or sorted(({'key_sha256': r['key_sha256'], 'project': r['project']} for r in regressions),
                          key=lambda r: str(r['key_sha256'])) != manifest['required_browser']
                or len({r['case_id'] for r in regressions}) != len(regressions)):
            raise ValueError('Sandbox browser regression binding mismatch.')
    else:
        if (payload.get('regression_file') != BROWSER_REGRESSION_FILE
                or payload.get('regression_file_blob') != manifest.get('browser_regression_blob')
                or payload.get('regression_file_blob') != BROWSER_REGRESSION_BLOB
                or payload.get('regression_key_sha256') != digest(BROWSER_REGRESSION_KEY)):
            raise ValueError('Sandbox browser regression binding mismatch.')
        regression_case_id = payload.get('regression_case_id')
        if not isinstance(regression_case_id, str) or HEX64.fullmatch(regression_case_id) is None:
            raise ValueError('Invalid sandbox browser regression case identifier.')
        regressions = [{'key_sha256': digest(BROWSER_REGRESSION_KEY), 'project': BROWSER_REGRESSION_PROJECT,
                        'case_id': regression_case_id}]
    full = payload.get('full')
    cases = payload.get('cases')
    if not isinstance(full, list) or not full or not isinstance(cases, list) or not cases:
        raise ValueError('Sandbox browser full and executed inventories must be non-empty lists.')

    full_map: dict[str, dict] = {}
    for row in full:
        if not isinstance(row, dict):
            raise ValueError('Malformed sandbox browser collection entry.')
        cid, file_id, project, expected = row.get('id'), row.get('file'), row.get('project'), row.get('expected')
        if (not isinstance(cid, str) or HEX64.fullmatch(cid) is None
                or not isinstance(file_id, str) or HEX64.fullmatch(file_id) is None
                or project not in BROWSER_PROJECTS or expected not in ('passed', 'failed', 'skipped')
                or cid in full_map):
            raise ValueError('Invalid or duplicate sandbox browser collection entry.')
        full_map[cid] = {'project': project, 'file': file_id, 'expected': expected}

    cases_map: dict[str, dict] = {}
    for row in cases:
        if not isinstance(row, dict):
            raise ValueError('Malformed sandbox browser executed entry.')
        cid, file_id, project = row.get('id'), row.get('file'), row.get('project')
        shard, expected, attempts = row.get('shard'), row.get('expected'), row.get('attempts')
        if (not isinstance(cid, str) or HEX64.fullmatch(cid) is None
                or not isinstance(file_id, str) or HEX64.fullmatch(file_id) is None
                or project not in BROWSER_PROJECTS or type(shard) is not int or shard not in (1, 2, 3)
                or expected not in ('passed', 'failed', 'skipped')
                or not isinstance(attempts, list) or not attempts or cid in cases_map):
            raise ValueError('Invalid or duplicate sandbox browser executed entry.')
        for idx, att in enumerate(attempts):
            if not isinstance(att, dict):
                raise ValueError('Malformed sandbox browser attempt entry.')
            status, duration, retry = att.get('status'), att.get('duration'), att.get('retry')
            if (status not in BROWSER_OUTCOMES
                    or isinstance(duration, bool) or not isinstance(duration, (int, float))
                    or not math.isfinite(duration) or duration < 0
                    or type(retry) is not int or retry != idx):
                raise ValueError('Invalid sandbox browser attempt record.')
        if attempts[-1]['status'] != expected:
            raise ValueError('Sandbox browser executed case terminal outcome does not match expected status.')
        cases_map[cid] = {'project': project, 'file': file_id, 'shard': shard,
                          'expected': expected, 'attempts': attempts}

    if (any(not any(v['project'] == p for v in full_map.values()) for p in BROWSER_PROJECTS)
            or set(full_map) != set(cases_map)):
        raise ValueError('Sandbox browser shard union does not match full collection.')
    for cid, executed in cases_map.items():
        original = full_map[cid]
        if (original['project'] != executed['project']
                or original['file'] != executed['file']
                or (original['expected'] != 'passed' and original['expected'] != executed['expected'])):
            raise ValueError('Sandbox browser executed case differs from collected metadata.')

    proven = []
    for regression in regressions:
        case_id, project = regression['case_id'], regression['project']
        reg_full, reg_exec = full_map.get(case_id), cases_map.get(case_id)
        if (reg_full is None or reg_exec is None
                or reg_full['project'] != project or reg_full['expected'] != 'passed'
                or reg_exec['project'] != project or reg_exec['expected'] != 'passed'
                or len(reg_exec['attempts']) != 1
                or reg_exec['attempts'][0]['status'] != 'passed'
                or reg_exec['attempts'][0]['retry'] != 0):
            raise ValueError(
                'Every corrected browser case of the incident must pass on first attempt without skip or retry.'
                if incident else
                'The historical phone-webkit chatStreaming regression must pass on first attempt without skip or retry.'
            )
        proven.append({'key_sha256': regression['key_sha256'], 'project': project, 'shard': reg_exec['shard'],
                       'attempts': 1, 'passed': True})
    reg_exec = cases_map[regressions[0]['case_id']]

    projects_summary = {}
    for project in BROWSER_PROJECTS:
        rows = [c for c in cases_map.values() if c['project'] == project]
        projects_summary[project] = {
            'collected': len(rows),
            'shard_counts': [sum(1 for c in rows if c['shard'] == s)
                             for s in sorted({c['shard'] for c in cases_map.values()})],
            'passed': sum(1 for c in rows if c['expected'] == 'passed'),
            'skipped': sum(1 for c in rows if c['expected'] == 'skipped'),
            'expected_failures': sum(1 for c in rows if c['expected'] == 'failed'),
            'retried': sum(1 for c in rows if len(c['attempts']) > 1),
        }
    if incident:
        return {'projects': projects_summary,
                'regressions': sorted(proven, key=lambda r: r['key_sha256'])}
    return {
        'projects': projects_summary,
        'regression': {
            'project': BROWSER_REGRESSION_PROJECT,
            'file': BROWSER_REGRESSION_FILE,
            'file_blob': manifest['browser_regression_blob'],
            'key_sha256': digest(BROWSER_REGRESSION_KEY),
            'shard': reg_exec['shard'],
            'attempts': len(reg_exec['attempts']),
            'passed': True,
        },
    }


def validate_run(run: dict, manifest: dict) -> None:
    if (run.get('head_sha') != manifest['target'] or run.get('event') != 'workflow_dispatch'
            or str(run.get('run_attempt')) != manifest['attempt'] or run.get('path') != WORKFLOW
            or run.get('repository', {}).get('full_name') != manifest['repository']):
        raise ValueError('Run provenance mismatch.')


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--incident', choices=('2617', WEBKIT_INCIDENT), default='2617')
    sub = parser.add_subparsers(dest='command', required=True)
    prep = sub.add_parser('prepare')
    prep.add_argument('--target', required=True)
    prep.add_argument('--production-base', required=True)
    receipt = sub.add_parser('receipt')
    receipt.add_argument('--evidence', type=Path, required=True)
    receipt.add_argument('--inventories', type=Path, required=True)
    receipt.add_argument('--browser', type=Path, required=True)
    args = parser.parse_args()
    if args.command == 'prepare':
        result = prepare(args.target, args.production_base, incident_id=args.incident)
    else:
        result = json.loads(args.evidence.read_text())
        if result != prepare(result['target'], result['production_base'], incident_id=args.incident):
            raise ValueError('Manifest no longer matches this workflow execution.')
        repo = result['repository']
        def fetch(path):
            return json.loads(subprocess.run(['gh', 'api', f'repos/{repo}/{path}'], check=True,
                                            capture_output=True, text=True, timeout=30).stdout)
        run = fetch(f"actions/runs/{result['run_id']}")
        validate_run(run, result)
        result['jobs'] = validate_jobs(all_jobs(fetch, result['run_id'], result['attempt']), result['ci_blob'])
        payloads = [json.loads(p.read_text()) for p in sorted(args.inventories.glob('*.json'))]
        result['backend_inventory'] = validate_inventory(
            payloads, result, shard_counts=backend_shard_counts(result['ci_blob'])
        )
        browser_payload = json.loads(args.browser.read_text())
        result['browser_inventory'] = validate_browser_inventory(browser_payload, result)
        result['failure_runs'] = observe_failures(fetch, result['failures'])
        result['scope'] = 'all Linux CI components; native validation remains separate'
        result['native_validation'] = 'not performed; separate native impact assessment and pinned receipts required'
        result['deployment_authorized'] = False
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
