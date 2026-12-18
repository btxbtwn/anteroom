"""Bounded stdlib tests: fake API, fake pytest hooks, no application or database."""
import importlib.util
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace, ModuleType
import unittest
from unittest.mock import patch

import verification_evidence as evidence
from test_recovery_evidence import RecoveryEvidenceTests  # unittest collects the offline consumer contract.
from test_wait_for_tested_code import (  # unittest collects the deploy-gate contracts.
    LiveReleaseReconcileTests,
    WaitForTestedCodePushCoverageTests,
    WaitForTestedCodeRecoveryTests,
)

ROOT = Path(__file__).resolve().parents[2]
TARGET, BASE = 'a' * 40, 'b' * 40
MANIFEST = {
    'target': TARGET,
    'tree': 'c' * 40,
    'ci_blob': 'e' * 40,
    'run_id': '42',
    'attempt': '2',
    'browser_regression_blob': evidence.BROWSER_REGRESSION_BLOB,
}


SECOND_FAILURE = 'd1' * 20
INCIDENT_BLOB = '9' * 40
CHANGED_PATH = 'anteroom/server/tests/test_fixed.py'
REQUIRED_NODEID = 'server/tests/test_fixed.py::test_fixed'
# First main merge carrying the reviewed #2742 manifest and corrected test blob.
WEBKIT_EVIDENCE_TARGET = '17f48e5c2e128c48d0a920c011a3d1e0fb4c9a69'


def incident_manifest():
    """A two-failure incident shaped like .github/recovery/incident-2617.json."""
    cause = {'summary': 's', 'fingerprints': ['f'], 'correction': 'c'}
    case = {'cause': 'B', 'file': 'anteroom/e2e/fixed.e2e.ts', 'title': 'fixed case'}
    return {
        'schema': 1, 'incident': 'test', 'repository': 'owner/repo', 'production_base': BASE,
        'final_correction': evidence.CORRECTED,
        'corrections': [{'cause': 'A', 'sha': evidence.CORRECTED, 'pull_request': 3}],
        'causes': {name: dict(cause) for name in evidence.INCIDENT_CAUSES},
        'failures': [
            {'sha': evidence.HISTORICAL, 'pull_request': 1, 'run_id': 501, 'attempt': 1, 'conclusion': 'failure',
             'causes': ['A', 'D'], 'jobs': [{'id': 5011, 'name': 'Studio backend Postgres (2/2)', 'conclusion': 'failure'},
                                             {'id': 5012, 'name': 'CI', 'conclusion': 'failure'}]},
            {'sha': SECOND_FAILURE, 'pull_request': 2, 'run_id': 502, 'attempt': 1, 'conclusion': 'failure',
             'causes': ['B', 'C'], 'jobs': [{'id': 5021, 'name': 'Studio code health', 'conclusion': 'failure'},
                                             {'id': 5022, 'name': 'CI', 'conclusion': 'failure'}]}],
        'changed_files': [{'path': CHANGED_PATH, 'kind': 'test', 'cause': 'A', 'red_sha': evidence.HISTORICAL,
                           'red_blob': 'a' * 40, 'corrected_blob': 'f' * 40, 'statement': 'Assertion replaced.'}],
        'required_pytest': [{'cause': 'A', 'database': db, 'nodeid': REQUIRED_NODEID} for db in ('sqlite', 'postgres')],
        'required_browser': [{**case, 'project': 'desktop'}, {**case, 'project': 'phone-webkit'}],
        'supplemental_browser': [],
        'not_evidenced': ['The earlier assertion has not passed on any commit.'],
    }


def current_jobs(value):
    text = (ROOT / '.github/workflows/ci.yml').read_text()
    raw = text.encode()
    blob = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
    return evidence.validate_jobs(value, blob, lambda *args: text)


def inventories():
    ids = [evidence.digest(evidence.REGRESSION), evidence.digest('other-test')]
    return [{**{k: MANIFEST[k] for k in ('target', 'tree', 'run_id', 'attempt')}, 'database': database, 'group': group,
             'expected': ids, 'selected': [ids[group-1]], 'passed': [ids[group-1]], 'skipped': []}
            for database in ('sqlite', 'postgres') for group in (1, 2)]


def browser_inventory():
    reg_id = evidence.digest('pw-chat-streaming')
    rows = [
        {'id': evidence.digest('d-1'), 'project': 'desktop', 'file': evidence.digest('f-1'), 'expected': 'passed'},
        {'id': evidence.digest('p-1'), 'project': 'phone', 'file': evidence.digest('f-1'), 'expected': 'passed'},
        {'id': reg_id, 'project': 'phone-webkit', 'file': evidence.digest('f-1'), 'expected': 'passed'},
    ]
    return {
        'schema': 1,
        'target': MANIFEST['target'],
        'tree': MANIFEST['tree'],
        'ci_blob': MANIFEST['ci_blob'],
        'run_id': MANIFEST['run_id'],
        'attempt': MANIFEST['attempt'],
        'regression_file': evidence.BROWSER_REGRESSION_FILE,
        'regression_file_blob': evidence.BROWSER_REGRESSION_BLOB,
        'regression_key_sha256': evidence.digest(evidence.BROWSER_REGRESSION_KEY),
        'regression_case_id': reg_id,
        'full': rows,
        'cases': [
            {**rows[0], 'shard': 1, 'attempts': [{'status': 'passed', 'duration': 10, 'retry': 0}]},
            {**rows[1], 'shard': 1, 'expected': 'skipped', 'attempts': [{'status': 'skipped', 'duration': 0, 'retry': 0}]},
            {**rows[2], 'shard': 2, 'attempts': [{'status': 'passed', 'duration': 25, 'retry': 0}]},
        ],
    }


def jobs():
    return [{'id': i, 'name': 'checks / ' + name, 'status': 'completed', 'conclusion': 'success'}
            for i, name in enumerate(sorted(evidence.CHECKS), 1)]


class WebKitIncidentEvidence(unittest.TestCase):
    def test_opt_in_incident_binds_the_real_history_and_unchanged_browser_specs(self):
        text = (ROOT / evidence.WEBKIT_MANIFEST).read_text()
        manifest = json.loads(text)
        head = evidence.git('rev-parse', 'HEAD')
        if subprocess.run(['git', 'merge-base', '--is-ancestor', WEBKIT_EVIDENCE_TARGET, head],
                          cwd=ROOT).returncode:
            self.skipTest('this checkout does not contain the #2742 correction history')
        blob = hashlib.sha1(f'blob {len(text.encode())}\0'.encode() + text.encode()).hexdigest()
        self.assertEqual(evidence.git('rev-parse', f'{head}:{evidence.WEBKIT_MANIFEST}'), blob)
        spec = next(iter(manifest['unchanged_browser_files']))

        def read_git(*args, drift=False):
            if args == ('rev-list', '--first-parent', 'origin/main'):
                return evidence.git('rev-list', '--first-parent', head)
            if drift and args == ('rev-parse', f'{WEBKIT_EVIDENCE_TARGET}:{spec}'):
                return '0' * 40
            return evidence.git(*args)

        args = (WEBKIT_EVIDENCE_TARGET, manifest['production_base'], manifest['repository'], '42', '1')
        source = evidence.build_source(read_git, *args, incident_id='2742')
        self.assertEqual(source['incident_manifest'], evidence.WEBKIT_MANIFEST)
        self.assertEqual(source['incident_blob'], read_git('rev-parse', f"{WEBKIT_EVIDENCE_TARGET}:{source['incident_manifest']}"))
        self.assertEqual(source['historical_failure'], evidence.WEBKIT_HISTORICAL)
        self.assertEqual(source['correcting_merge'], evidence.WEBKIT_CORRECTED)
        self.assertEqual([(run['run_id'], run['attempt']) for run in source['failures']], [(47705575506, 2)])
        self.assertEqual(len(source['required_browser']), 6)
        self.assertEqual(source['required_pytest_sha256'], {'sqlite': [], 'postgres': []})
        self.assertIs(source['deployment_authorized'], False)
        with self.assertRaisesRegex(ValueError, 'active incident'):
            evidence.build_source(read_git, *args)
        with self.assertRaisesRegex(ValueError, 'must be unchanged'):
            evidence.build_source(lambda *git_args: read_git(*git_args, drift=True), *args, incident_id='2742')


class VerificationEvidence(unittest.TestCase):
    def test_complete_inventory_requires_every_collected_test_once_per_database(self):
        result = evidence.validate_inventory(inventories(), MANIFEST)
        self.assertEqual(result['postgres']['passed'], 2)
        self.assertEqual(result['sqlite']['collected'], 2)

    def test_missing_duplicate_or_extra_database_shards_fail(self):
        cases = [inventories()[:-1], inventories() + [inventories()[0]]]
        bad = inventories()
        bad[0]['database'] = 'untrusted'
        cases.append(bad)
        for value in cases:
            with self.assertRaises(ValueError):
                evidence.validate_inventory(value, MANIFEST)

    def test_wrong_commit_tree_run_or_attempt_fails(self):
        for key in ('target', 'tree', 'run_id', 'attempt'):
            value = inventories()
            value[0][key] = 'wrong'
            with self.subTest(key=key), self.assertRaises(ValueError):
                evidence.validate_inventory(value, MANIFEST)

    def test_shard_overlap_omission_and_disagreement_fail(self):
        for field in ('expected', 'selected', 'passed'):
            value = inventories()
            value[0][field] = [evidence.digest('different')]
            with self.subTest(field=field), self.assertRaises(ValueError):
                evidence.validate_inventory(value, MANIFEST)
        value = inventories()
        value[1].update(selected=value[0]['selected'], passed=value[0]['passed'])
        with self.assertRaises(ValueError):
            evidence.validate_inventory(value, MANIFEST)

    def test_empty_nonhashed_and_duplicate_identifiers_fail(self):
        for key in ('expected', 'selected', 'passed', 'skipped'):
            for bad in (None, ['private node id'], ['0'*64, '0'*64]):
                value = inventories()
                value[0][key] = bad
                with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                    evidence.validate_inventory(value, MANIFEST)

    def test_historical_postgres_regression_must_pass_not_skip(self):
        value = inventories()
        value[2].update(passed=[], skipped=value[2]['selected'])
        with self.assertRaisesRegex(ValueError, 'actually pass'):
            evidence.validate_inventory(value, MANIFEST)

    def test_normal_skips_remain_visible_without_faking_passes(self):
        value = inventories()
        value[3].update(passed=[], skipped=value[3]['selected'])
        result = evidence.validate_inventory(value, MANIFEST)
        self.assertEqual(result['postgres']['skipped'], 1)
        self.assertEqual(result['postgres']['passed'], 1)

    def test_missing_or_nonterminal_test_outcomes_fail(self):
        for passed, skipped in (([], []), (['0'*64], [])):
            value = inventories()
            value[0].update(passed=passed, skipped=skipped)
            with self.assertRaises(ValueError):
                evidence.validate_inventory(value, MANIFEST)

    def test_browser_inventory_requires_three_projects_and_passing_phone_webkit_regression(self):
        result = evidence.validate_browser_inventory(browser_inventory(), MANIFEST)
        self.assertTrue(result['regression']['passed'])
        self.assertEqual(result['regression']['attempts'], 1)
        self.assertEqual(result['regression']['project'], 'phone-webkit')
        self.assertEqual(result['regression']['shard'], 2)
        self.assertEqual(result['projects']['phone']['skipped'], 1)
        self.assertEqual(result['projects']['phone-webkit']['passed'], 1)

    def test_browser_inventory_retains_three_project_partitions(self):
        payload = browser_inventory()
        for index, row in enumerate(payload['cases'], 1):
            row['shard'] = index
        result = evidence.validate_browser_inventory(payload, MANIFEST)
        self.assertEqual(result['regression']['shard'], 3)
        self.assertEqual(result['projects']['phone-webkit']['shard_counts'], [0, 0, 1])

    def test_browser_inventory_rejects_skip_retry_wrong_provenance_altered_blob_and_parity_breaks(self):
        # Retried pass (failed retry=0 then passed retry=1) must fail closed.
        retried = browser_inventory()
        retried['cases'][2]['attempts'] = [
            {'status': 'failed', 'duration': 10, 'retry': 0},
            {'status': 'passed', 'duration': 15, 'retry': 1},
        ]
        with self.assertRaisesRegex(ValueError, 'first attempt'):
            evidence.validate_browser_inventory(retried, MANIFEST)

        # Skipped phone-webkit chatStreaming regression must fail closed.
        skipped = browser_inventory()
        skipped['cases'][2]['expected'] = 'skipped'
        skipped['cases'][2]['attempts'] = [{'status': 'skipped', 'duration': 0, 'retry': 0}]
        with self.assertRaisesRegex(ValueError, 'first attempt'):
            evidence.validate_browser_inventory(skipped, MANIFEST)

        # Wrong target/tree/ci_blob/run_id/attempt or altered test file blob must fail closed.
        for key in ('target', 'tree', 'ci_blob', 'run_id', 'attempt', 'regression_file_blob', 'regression_key_sha256'):
            bad = browser_inventory()
            bad[key] = 'f' * len(str(bad[key]))
            with self.subTest(key=key), self.assertRaises(ValueError):
                evidence.validate_browser_inventory(bad, MANIFEST)

        # Missing case or wrong project for regression case must fail closed.
        missing = browser_inventory()
        missing['cases'].pop()
        with self.assertRaises(ValueError):
            evidence.validate_browser_inventory(missing, MANIFEST)

        wrong_project = browser_inventory()
        wrong_project['regression_case_id'] = wrong_project['cases'][0]['id']
        with self.assertRaisesRegex(ValueError, 'first attempt'):
            evidence.validate_browser_inventory(wrong_project, MANIFEST)

        # Bool duration or non-int shard must fail closed.
        bool_dur = browser_inventory()
        bool_dur['cases'][0]['attempts'][0]['duration'] = True
        with self.assertRaises(ValueError):
            evidence.validate_browser_inventory(bool_dur, MANIFEST)

    def test_job_success_requires_all_expanded_jobs(self):
        self.assertEqual(len(current_jobs(jobs())), len(evidence.CHECKS))
        for state in ('failure', 'cancelled', 'skipped', 'neutral', None):
            value = jobs()
            value[0]['conclusion'] = state
            with self.subTest(state=state), self.assertRaises(ValueError):
                current_jobs(value)
        for value in (jobs()[:-1], jobs() + [jobs()[0]], jobs() + [{'id': 901, 'name': 'unknown job'}], jobs() + [
                {'id': 900, 'name': 'checks / new uncontracted job', 'conclusion': 'success'}]):
            with self.assertRaises(ValueError):
                current_jobs(value)

    def test_reusable_dependency_job_name_is_not_a_skip_exception(self):
        value = jobs()
        for j in value:
            if j['name'].endswith('Audit locked Python dependencies'):
                j['name'] = 'checks / Dependency audit / Audit locked Python dependencies'
        current_jobs(value)

    def test_pinned_historical_receipt_keeps_its_exact_job_contract(self):
        fixture = json.loads((Path(__file__).parent / 'fixtures/recovery-receipt-46093755351.json').read_text())
        receipt = fixture['receipt']
        self.assertEqual(receipt['run_id'], '46093755351')
        self.assertEqual(receipt['attempt'], '1')
        self.assertEqual(receipt['ci_blob'], evidence.LEGACY_CI_BLOB)
        self.assertEqual(fixture['artifact_sha256'], '2a98eb5e6a9efd67a9c1ca20a5925b134c84390f0bce1415109d4d19762a095d')
        actual = evidence.validate_jobs(fixture['jobs'], receipt['ci_blob'])
        self.assertEqual(sorted(actual, key=lambda j: j['id']), sorted(receipt['jobs'], key=lambda j: j['id']))
        with self.assertRaises(ValueError):
            current_jobs(fixture['jobs'])
        for value in (fixture['jobs'][:-2], fixture['jobs'] + [jobs()[0]]):
            with self.assertRaises(ValueError):
                evidence.validate_jobs(value, receipt['ci_blob'])
        failed = copy.deepcopy(fixture['jobs'])
        next(j for j in failed if j['name'].startswith('checks / '))['conclusion'] = 'skipped'
        with self.assertRaises(ValueError):
            evidence.validate_jobs(failed, receipt['ci_blob'])

    def test_unknown_or_missing_workflow_contract_rejects_both_layouts(self):
        for text in ('name: CI', '# verification-job-contract: unknown',
                     '# verification-job-contract: browser-projects-v1\n# verification-job-contract: browser-projects-v1'):
            for value in (jobs(), [j for j in jobs() if j['name'].removeprefix('checks / ') not in evidence.PROJECT_CHECKS]):
                with self.subTest(text=text), self.assertRaises(ValueError):
                    evidence.validate_jobs(value, 'f' * 40, lambda *args: text)

    def test_single_vm_and_three_vm_contracts_are_selected_only_by_workflow_identity(self):
        single_vm = [{'id': i, 'name': 'checks / ' + name, 'status': 'completed', 'conclusion': 'success'}
                     for i, name in enumerate(sorted(evidence.SINGLE_VM_CHECKS), 1)]
        for contract, valid, invalid in [('browser-projects-v1', jobs(), single_vm),
                                         ('browser-single-vm-v2', single_vm, jobs())]:
            read = lambda *args: '# verification-job-contract: ' + contract
            evidence.validate_jobs(valid, 'f' * 40, read)
            for value in (invalid, valid[:-1], valid + [valid[0]],
                          valid + [{'id': 999, 'name': 'checks / unknown', 'status': 'completed', 'conclusion': 'success'}]):
                with self.subTest(contract=contract), self.assertRaises(ValueError):
                    evidence.validate_jobs(value, 'f' * 40, read)

    def test_pagination_uses_exact_attempt_and_keeps_all_jobs(self):
        first = [{'id': n} for n in range(100)]
        pages = [{'total_count': 101, 'jobs': first}, {'total_count': 101, 'jobs': [{'id': 100}]}]
        calls = []
        def fetch(path):
            calls.append(path)
            return pages.pop(0)
        self.assertEqual(len(evidence.all_jobs(fetch, '42', '2')), 101)
        self.assertTrue(all('runs/42/attempts/2/jobs?' in p for p in calls))
        self.assertTrue(calls[-1].endswith('page=2'))

    def test_truncated_repeated_inconsistent_and_excess_pages_fail(self):
        first = [{'id': n} for n in range(100)]
        cases = [[{'total_count': 101, 'jobs': first[:5]}],
                 [{'total_count': 101, 'jobs': first}, {'total_count': 101, 'jobs': first}],
                 [{'total_count': 101, 'jobs': first}, {'total_count': 102, 'jobs': [{'id': 100}]}],
                 [{'total_count': 0, 'jobs': []}], [{'jobs': []}]]
        for pages in cases:
            with self.assertRaises(ValueError):
                evidence.all_jobs(lambda path: pages.pop(0), '42', '2')

    def test_full_sha_only(self):
        for value in ('main', 'HEAD', TARGET[:8], 'A'*40, '../main', None):
            with self.assertRaises(ValueError):
                evidence.require_sha(value)

    def fake_git(self, *args):
        if args == ('rev-parse', 'HEAD'):
            return TARGET
        if args == ('rev-list', '--first-parent', 'origin/main'):
            return '\n'.join((TARGET, evidence.CORRECTED, SECOND_FAILURE, evidence.HISTORICAL, BASE))
        if args[0] == 'merge-base':
            return ''
        if args == ('rev-parse', f'{TARGET}:{evidence.INCIDENT_MANIFEST}'):
            return INCIDENT_BLOB
        if args == ('cat-file', 'blob', INCIDENT_BLOB):
            return json.dumps(self.incident)
        if args[0] == 'rev-parse' and args[1].endswith(':' + CHANGED_PATH):
            return 'a' * 40 if args[1].startswith(evidence.HISTORICAL) else 'f' * 40
        if args == ('diff', '--name-only', '--no-renames', '-z', f'{BASE}..{TARGET}'):
            return 'anteroom-ios/Sources/Foo.swift\0server/migrations/versions/new.py\0'
        if args[:2] == ('rev-list', '--first-parent'):
            return '\n'.join((evidence.HISTORICAL, SECOND_FAILURE, evidence.CORRECTED, TARGET))
        return 'c'*40

    def setUp(self):
        self.incident = incident_manifest()

    @patch.dict(os.environ, {'GITHUB_SHA': TARGET, 'GITHUB_REPOSITORY': 'owner/repo',
                            'GITHUB_RUN_ID': '42', 'GITHUB_RUN_ATTEMPT': '2',
                            'GITHUB_EVENT_NAME': 'workflow_dispatch'})
    def test_preparation_pins_source_and_discloses_unverified_live_and_native(self):
        with patch.object(evidence, 'git', self.fake_git):
            result = evidence.prepare(TARGET, BASE)
        self.assertEqual(result['schema'], 3)
        self.assertEqual(result['incident_blob'], INCIDENT_BLOB)
        self.assertEqual([f['sha'] for f in result['failures']], [evidence.HISTORICAL, SECOND_FAILURE])
        self.assertEqual(result['historical_failure'], evidence.HISTORICAL)
        self.assertEqual(result['correcting_merge'], evidence.CORRECTED)
        # Edited expectations are published with what changed, never as "unchanged".
        self.assertEqual(result['changed_files'], [{
            'path': CHANGED_PATH, 'kind': 'test', 'red_blob': 'a' * 40, 'corrected_blob': 'f' * 40,
            'statement': 'Assertion replaced.'}])
        self.assertEqual(result['not_evidenced'], self.incident['not_evidenced'])
        # Test names are published only as digests.
        self.assertEqual(result['required_pytest_sha256'],
                         {'sqlite': [evidence.digest(REQUIRED_NODEID)], 'postgres': [evidence.digest(REQUIRED_NODEID)]})
        self.assertNotIn(REQUIRED_NODEID, json.dumps(result['required_pytest_sha256']))
        self.assertEqual({c['project'] for c in result['required_browser']}, {'desktop', 'phone-webkit'})
        self.assertFalse(result['deployment_authorized'])
        self.assertFalse(result['production_base_is_live_verified'])
        self.assertEqual(result['native_changes'], ['anteroom-ios/Sources/Foo.swift'])
        self.assertEqual(result['migration_changes'], ['server/migrations/versions/new.py'])

    @patch.dict(os.environ, {'GITHUB_SHA': TARGET, 'GITHUB_REPOSITORY': 'owner/repo',
                            'GITHUB_RUN_ID': '42', 'GITHUB_RUN_ATTEMPT': '2',
                            'GITHUB_EVENT_NAME': 'workflow_dispatch'})
    def test_preparation_rejects_a_target_whose_corrected_tests_changed_again(self):
        # A later merge that edits a declared file (for example another change to
        # the jeans validation) makes the reviewed manifest stale: no receipt.
        def modified_git(*args):
            if args == ('rev-parse', f'{TARGET}:{CHANGED_PATH}'):
                return 'e' * 40
            return self.fake_git(*args)
        with patch.object(evidence, 'git', modified_git), self.assertRaisesRegex(ValueError, 'reviewed corrected file'):
            evidence.prepare(TARGET, BASE)

    @patch.dict(os.environ, {'GITHUB_SHA': TARGET, 'GITHUB_REPOSITORY': 'owner/repo',
                            'GITHUB_RUN_ID': '42', 'GITHUB_RUN_ATTEMPT': '2',
                            'GITHUB_EVENT_NAME': 'workflow_dispatch'})
    def test_preparation_rejects_a_manifest_that_does_not_match_history(self):
        def with_manifest(change):
            self.incident = incident_manifest()
            change(self.incident)
            with patch.object(evidence, 'git', self.fake_git), self.assertRaises(ValueError):
                evidence.prepare(TARGET, BASE)
        with_manifest(lambda m: m.update(production_base='d' * 40))
        with_manifest(lambda m: m['failures'].reverse())
        with_manifest(lambda m: m['failures'].__setitem__(1, {**m['failures'][1], 'sha': 'd' * 40}))
        with_manifest(lambda m: m.update(final_correction='d' * 40))
        with_manifest(lambda m: m['corrections'].__setitem__(0, {**m['corrections'][0], 'sha': TARGET}))
        with_manifest(lambda m: m['changed_files'].__setitem__(0, {**m['changed_files'][0], 'red_blob': 'd' * 40}))
        # The red file must be recorded as it was at a failed commit of this incident.
        with_manifest(lambda m: m['changed_files'].__setitem__(0, {**m['changed_files'][0], 'red_sha': 'd' * 40}))

    def test_incident_manifest_shape_fails_closed(self):
        evidence.validate_incident(incident_manifest())
        def rejected(change):
            manifest = incident_manifest()
            change(manifest)
            with self.assertRaises(ValueError):
                evidence.validate_incident(manifest)
        rejected(lambda m: m.pop('not_evidenced'))
        rejected(lambda m: m.update(not_evidenced=[]))
        rejected(lambda m: m.update(extra='x'))
        rejected(lambda m: m['failures'].append(copy.deepcopy(m['failures'][0])))
        rejected(lambda m: m['failures'][0].update(conclusion='success'))
        rejected(lambda m: m['failures'][0].update(attempt=0))
        rejected(lambda m: m['failures'][0].update(jobs=[]))
        rejected(lambda m: m['failures'][0]['jobs'].pop())  # the failed aggregate CI job is required
        rejected(lambda m: m['failures'][0].update(causes=['Z']))
        rejected(lambda m: m['failures'][1].update(causes=['B']))  # cause C would then never occur
        rejected(lambda m: m['changed_files'][0].update(statement=''))
        rejected(lambda m: m['changed_files'][0].update(corrected_blob=m['changed_files'][0]['red_blob']))
        rejected(lambda m: m['changed_files'][0].update(path='../outside'))
        rejected(lambda m: m.update(required_pytest=[]))
        # Both browser engines must be represented.
        rejected(lambda m: m.update(required_browser=[c for c in m['required_browser'] if c['project'] != 'phone-webkit']))
        rejected(lambda m: m.update(required_browser=[c for c in m['required_browser'] if c['project'] == 'phone-webkit']))
        with self.assertRaises(ValueError):
            evidence._strict_json('{"schema": 1, "schema": 1}')
        # Wrong JSON types are refused as ValueError, never a TypeError traceback.
        rejected(lambda m: m['failures'][0].update(causes=[['A']]))
        rejected(lambda m: m['corrections'][0].update(cause=['A']))
        rejected(lambda m: m['changed_files'][0].update(cause={'A': 1}))
        rejected(lambda m: m['changed_files'][0].update(kind=['test']))
        rejected(lambda m: m['required_pytest'][0].update(database=['postgres']))
        rejected(lambda m: m['required_browser'][0].update(project=['desktop']))
        rejected(lambda m: m['failures'][0].update(attempt=True))
        rejected(lambda m: m['failures'][0].update(run_id=501.0))

    @patch.dict(os.environ, {'GITHUB_SHA': TARGET, 'GITHUB_REPOSITORY': 'owner/repo',
                            'GITHUB_RUN_ID': '42', 'GITHUB_RUN_ATTEMPT': '2',
                            'GITHUB_EVENT_NAME': 'workflow_dispatch'})
    def test_a_declared_product_file_may_change_after_the_correction_but_a_test_may_not(self):
        self.incident['changed_files'].append({
            'path': 'anteroom/server/anteroom/services/product.py', 'kind': 'product', 'cause': 'A',
            'red_sha': evidence.HISTORICAL, 'red_blob': 'a' * 40, 'corrected_blob': 'b' * 40,
            'statement': 'One unused line deleted.'})
        def git_with(target_blob, corrected_blob='b' * 40):
            def read(*args):
                if args[0] == 'rev-parse' and args[1].endswith(':anteroom/server/anteroom/services/product.py'):
                    ref = args[1].split(':')[0]
                    return {evidence.HISTORICAL: 'a' * 40, evidence.CORRECTED: corrected_blob}.get(ref, target_blob)
                return self.fake_git(*args)
            return read
        with patch.object(evidence, 'git', git_with('e' * 40)):
            self.assertEqual(len(evidence.prepare(TARGET, BASE)['changed_files']), 2)
        # Its recorded change is still bound at the failed commit and the correction.
        with patch.object(evidence, 'git', git_with('b' * 40, corrected_blob='e' * 40)), self.assertRaises(ValueError):
            evidence.prepare(TARGET, BASE)

    def test_committed_incident_manifest_states_what_is_not_evidenced(self):
        manifest = evidence.validate_incident(json.loads((ROOT / evidence.INCIDENT_MANIFEST).read_text()))
        self.assertEqual(len(manifest['failures']), 16)
        self.assertEqual(manifest['failures'][0]['sha'], evidence.HISTORICAL)
        self.assertEqual(manifest['final_correction'], evidence.CORRECTED)
        self.assertEqual({f['attempt'] for f in manifest['failures']}, {1})
        missing = ' '.join(manifest['not_evidenced'])
        # The replaced jeans assertion is never claimed as passed.
        self.assertIn('General size L and eBay size 12', missing)
        self.assertIn('has not passed', missing)
        self.assertIn('No push CI run passed at any of the 16 failed commits', missing)
        jeans = next(c for c in manifest['changed_files'] if c['path'].endswith('test_ebay_listings.py'))
        self.assertIn('Assertion replaced', jeans['statement'])
        self.assertEqual({c['kind'] for c in manifest['changed_files']}, {'test', 'product'})
        # Both engines and both databases are required to pass at the target.
        self.assertEqual({c['project'] for c in manifest['required_browser']}, set(evidence.BROWSER_PROJECTS))
        self.assertEqual(len(manifest['required_browser']) + len(manifest['supplemental_browser']), 6)
        self.assertEqual({c['database'] for c in manifest['required_pytest']}, {'sqlite', 'postgres'})

    def test_committed_incident_manifest_matches_the_browser_cases_node_requires(self):
        manifest = json.loads((ROOT / evidence.INCIDENT_MANIFEST).read_text())
        script = ('import { BROWSER_REGRESSIONS, regressionKey } from "./.github/scripts/verify-browser-evidence.mjs";'
                  'console.log(JSON.stringify(BROWSER_REGRESSIONS.map(regressionKey).sort()))')
        import shutil
        import subprocess
        node = shutil.which('node')
        if node is None:
            self.skipTest('node is not installed')
        keys = json.loads(subprocess.run([node, '--input-type=module', '-e', script], cwd=ROOT, check=True,
                                         capture_output=True, text=True, timeout=30).stdout)
        self.assertEqual(keys, sorted(evidence.browser_key(c) for c in
                                      [*manifest['required_browser'], *manifest['supplemental_browser']]))

    def test_supplemental_retry_is_required_first_time_without_becoming_a_failed_job(self):
        manifest = evidence.validate_incident(json.loads((ROOT / evidence.INCIDENT_MANIFEST).read_text()))
        (reload,) = manifest['supplemental_browser']
        self.assertEqual((reload['project'], reload['file']),
                         ('phone-webkit', 'anteroom/e2e/reloadMarketplaceFields.e2e.ts'))
        self.assertEqual(reload['title'], 'a saved reload recovers from a failed form read by returning to the tab')
        self.assertEqual((reload['observed']['first_attempt'], reload['observed']['retry']), ('failed', 'passed'))
        self.assertIn('Not a failed job of its own', reload['statement'])
        # It is recorded inside an already-failed job of ed0eba34, and adds no job to any failure.
        failure = next(f for f in manifest['failures'] if f['sha'] == reload['observed']['sha'])
        self.assertTrue(failure['sha'].startswith('ed0eba34'))
        self.assertIn(reload['observed']['job_id'], [j['id'] for j in failure['jobs']])
        self.assertEqual(sum(len(f['jobs']) for f in manifest['failures']), 100)
        self.assertNotIn('E', manifest['causes'])

        self.incident['supplemental_browser'] = [{
            'project': 'phone-webkit', 'file': 'anteroom/e2e/retried.e2e.ts', 'title': 'retried case',
            'unchanged_blob': 'c' * 40,
            'observed': {'sha': SECOND_FAILURE, 'run_id': 502, 'attempt': 1, 'job_id': 5021,
                         'first_attempt': 'failed', 'retry': 'passed'},
            'statement': 'Passed on retry.'}]
        source = evidence.build_source(self.fake_git, TARGET, BASE, 'owner/repo', '42', '2')
        key = evidence.browser_key(self.incident['supplemental_browser'][0])
        # Required on the first attempt like the corrected cases, and disclosed separately.
        self.assertIn({'key_sha256': key, 'project': 'phone-webkit'}, source['required_browser'])
        self.assertEqual(len(source['required_browser']), 3)
        self.assertEqual(source['supplemental_browser'][0]['observed']['retry'], 'passed')
        self.assertEqual(len(source['failures'][1]['jobs']), 2)
        rows = [{'id': evidence.digest(c['key_sha256']), 'project': c['project'], 'file': evidence.digest('f'),
                 'expected': 'passed'} for c in source['required_browser']]
        rows.append({'id': evidence.digest('phone'), 'project': 'phone', 'file': evidence.digest('f'), 'expected': 'passed'})
        ok = [{'status': 'passed', 'duration': 5, 'retry': 0}]
        retried = [{'status': 'failed', 'duration': 5, 'retry': 0}, {'status': 'passed', 'duration': 5, 'retry': 1}]
        def inventory(attempts_for_supplemental):
            return {'schema': 2, **{k: source[k] for k in ('target', 'tree', 'ci_blob', 'run_id', 'attempt')},
                    'regressions': [{**c, 'case_id': evidence.digest(c['key_sha256'])} for c in source['required_browser']],
                    'full': rows,
                    'cases': [{**row, 'shard': 1, 'attempts': attempts_for_supplemental
                               if row['id'] == evidence.digest(key) else ok} for row in rows]}
        self.assertEqual(len(evidence.validate_browser_inventory(inventory(ok), source)['regressions']), 3)
        # The same retry that happened on the failed commit is not accepted at the target.
        with self.assertRaisesRegex(ValueError, 'first attempt'):
            evidence.validate_browser_inventory(inventory(retried), source)

        def rejected(change):
            manifest = incident_manifest()
            manifest['supplemental_browser'] = copy.deepcopy(self.incident['supplemental_browser'])
            change(manifest['supplemental_browser'][0])
            with self.assertRaises(ValueError):
                evidence.validate_incident(manifest)
        rejected(lambda c: c['observed'].update(job_id=999))            # not a job of that failed run
        rejected(lambda c: c['observed'].update(sha='d' * 40))          # not a failed commit of the incident
        rejected(lambda c: c['observed'].update(run_id=501))            # another commit's run
        rejected(lambda c: c['observed'].update(first_attempt='passed'))
        rejected(lambda c: c['observed'].update(retry='failed'))
        rejected(lambda c: c['observed'].update(attempt=True))
        rejected(lambda c: c['observed'].update(job_id=[5021]))
        rejected(lambda c: c.update(project=['phone-webkit']))
        rejected(lambda c: c.update(statement=''))
        rejected(lambda c: c.update(project='desktop', file='anteroom/e2e/fixed.e2e.ts', title='fixed case'))
        # The spec must be byte-identical between the observed retry and the target.
        def drifted(*args):
            if args == ('rev-parse', f'{TARGET}:anteroom/e2e/retried.e2e.ts'):
                return 'e' * 40
            return self.fake_git(*args)
        with self.assertRaisesRegex(ValueError, 'must be unchanged'):
            evidence.build_source(drifted, TARGET, BASE, 'owner/repo', '42', '2')

    def test_committed_incident_manifest_matches_this_repository_history(self):
        import subprocess
        def real(*args):
            return subprocess.run(['git', '-C', str(ROOT), *args], capture_output=True, text=True, timeout=30)
        manifest = json.loads((ROOT / evidence.INCIDENT_MANIFEST).read_text())
        known = real('cat-file', '-e', manifest['final_correction'] + '^{commit}').returncode == 0
        head = real('rev-parse', 'HEAD').stdout.strip()
        if not known or real('merge-base', '--is-ancestor', manifest['final_correction'], head).returncode:
            self.skipTest('this checkout does not contain the incident history')
        if real('rev-parse', f'HEAD:{evidence.INCIDENT_MANIFEST}').returncode:
            self.skipTest('the manifest is not committed in this checkout yet')
        def read_git(*args):
            # main's first-parent line as this checkout sees it; no ref is fetched or moved.
            args = tuple('HEAD' if a == 'origin/main' else a for a in args)
            result = real(*args)
            if result.returncode:
                raise ValueError('git failed')
            return result.stdout.rstrip('\n')
        committed = json.loads(read_git('show', f'HEAD:{evidence.INCIDENT_MANIFEST}'))
        if committed != manifest:
            self.skipTest('the manifest has uncommitted edits')
        source = evidence.build_source(read_git, head, manifest['production_base'], manifest['repository'], '1', '1')
        self.assertEqual(source['schema'], 3)
        self.assertEqual(len(source['failures']), 16)
        self.assertTrue(all(f['sha'] in source['span'] for f in source['failures']))
        self.assertEqual(len(source['changed_files']), 5)

        def migrations_through(target):
            paths = read_git('diff', '--name-only', '--no-renames', '-z', f"{manifest['production_base']}..{target}")
            return [path for path in paths.split('\0') if '/migrations/' in path]

        # The incident list ends at the recorded correction. Candidate evidence
        # still reports the full migration list through the checkout under test.
        self.assertEqual(migrations_through(manifest['final_correction']),
                         ['anteroom/server/anteroom/migrations/versions/5d83c1a9f4e2_remove_depop_cloud_sessions.py'])
        self.assertEqual(source['migration_changes'], migrations_through(head))

    def test_failed_commit_runs_must_still_be_exactly_as_recorded(self):
        failures = incident_manifest()['failures']
        runs = {f['sha']: [{'id': f['run_id'], 'run_attempt': f['attempt'], 'head_sha': f['sha'], 'head_branch': 'main',
                            'event': 'push', 'status': 'completed', 'conclusion': 'failure'}] for f in failures}
        jobs = {f['run_id']: [*({**j, 'status': 'completed'} for j in f['jobs']),
                              {'id': f['run_id'] * 10 + 9, 'name': 'Repo checks', 'status': 'completed',
                               'conclusion': 'success'},
                              {'id': f['run_id'] * 10 + 8, 'name': 'Extension', 'status': 'completed',
                               'conclusion': 'skipped'}] for f in failures}
        def fetch(path):
            for sha, found in runs.items():
                if path == f'actions/workflows/ci.yml/runs?head_sha={sha}&event=push&per_page=100':
                    return {'total_count': len(found), 'workflow_runs': copy.deepcopy(found)}
            for run_id, found in jobs.items():
                if path == f'actions/runs/{run_id}/attempts/1/jobs?per_page=100&page=1':
                    return {'total_count': len(found), 'jobs': copy.deepcopy(found)}
            raise AssertionError(path)
        observed = evidence.observe_failures(fetch, failures)
        self.assertEqual([o['sha'] for o in observed], [f['sha'] for f in failures])
        self.assertEqual(observed[0], {'sha': failures[0]['sha'], 'run_id': 501, 'attempt': 1, 'conclusion': 'failure',
                                       'non_passing_jobs': 2, 'passed_jobs': 1, 'skipped_jobs': 1})
        first = failures[0]['sha']
        def rejected(change, restore):
            change()
            with self.assertRaises(ValueError):
                evidence.observe_failures(fetch, failures)
            restore()
        original = copy.deepcopy(runs[first][0])
        reset = lambda: runs.__setitem__(first, [copy.deepcopy(original)])
        rejected(lambda: runs[first][0].update(run_attempt=2), reset)            # someone re-ran it
        rejected(lambda: runs[first][0].update(conclusion='success'), reset)     # it is no longer a failure
        rejected(lambda: runs[first][0].update(status='in_progress'), reset)
        rejected(lambda: runs[first][0].update(id=999), reset)
        rejected(lambda: runs[first][0].update(event='workflow_dispatch'), reset)
        rejected(lambda: runs[first].append(copy.deepcopy(original)), reset)     # a second push run
        rejected(lambda: runs.__setitem__(first, []), reset)                     # the run is gone
        saved = copy.deepcopy(jobs[501])
        restore_jobs = lambda: jobs.__setitem__(501, copy.deepcopy(saved))
        rejected(lambda: jobs[501][0].update(conclusion='success'), restore_jobs)  # a recorded failure now passes
        rejected(lambda: jobs[501][2].update(conclusion='failure'), restore_jobs)  # an unrecorded job failed
        rejected(lambda: jobs[501][2].update(status='in_progress'), restore_jobs)

    def test_incident_backend_and_browser_cases_must_pass_not_skip(self):
        with patch.object(evidence, 'git', self.fake_git):
            source = evidence.build_source(self.fake_git, TARGET, BASE, 'owner/repo', '42', '2')
        required, other = evidence.digest(REQUIRED_NODEID), evidence.digest('other-test')
        def shards(skip_in=None):
            return [{**{k: source[k] for k in ('target', 'tree', 'run_id', 'attempt')}, 'database': db, 'group': group,
                     'expected': [required, other], 'selected': [[required, other][group - 1]],
                     'passed': [] if (db == skip_in and group == 1) else [[required, other][group - 1]],
                     'skipped': [required] if (db == skip_in and group == 1) else []}
                    for db in ('sqlite', 'postgres') for group in (1, 2)]
        self.assertEqual(evidence.validate_inventory(shards(), source)['postgres']['passed'], 2)
        for database in ('sqlite', 'postgres'):
            with self.subTest(database=database), self.assertRaisesRegex(ValueError, 'actually pass'):
                evidence.validate_inventory(shards(skip_in=database), source)
        rows = [{'id': evidence.digest(p), 'project': p, 'file': evidence.digest('f'), 'expected': 'passed'}
                for p in evidence.BROWSER_PROJECTS]
        ok = [{'status': 'passed', 'duration': 5, 'retry': 0}]
        def inventory(**change):
            payload = {
                'schema': 2, **{k: source[k] for k in ('target', 'tree', 'ci_blob', 'run_id', 'attempt')},
                'regressions': [{**required_case, 'case_id': evidence.digest(required_case['project'])}
                                for required_case in source['required_browser']],
                'full': rows, 'cases': [{**row, 'shard': index + 1, 'attempts': ok} for index, row in enumerate(rows)]}
            payload.update(change)
            return payload
        summary = evidence.validate_browser_inventory(inventory(), source)
        self.assertEqual([r['attempts'] for r in summary['regressions']], [1, 1])
        self.assertEqual({r['project'] for r in summary['regressions']}, {'desktop', 'phone-webkit'})
        retried = [{'status': 'failed', 'duration': 5, 'retry': 0}, {'status': 'passed', 'duration': 5, 'retry': 1}]
        for index in (0, 2):  # desktop (Chromium) and phone-webkit (WebKit)
            cases = inventory()['cases']
            cases[index] = {**cases[index], 'attempts': retried}
            with self.subTest(project=rows[index]['project']), self.assertRaisesRegex(ValueError, 'first attempt'):
                evidence.validate_browser_inventory(inventory(cases=cases), source)
        with self.assertRaisesRegex(ValueError, 'binding mismatch'):
            evidence.validate_browser_inventory(inventory(regressions=inventory()['regressions'][:1]), source)
        with self.assertRaisesRegex(ValueError, 'binding mismatch'):
            swapped = [{**r, 'project': 'phone'} for r in inventory()['regressions']]
            evidence.validate_browser_inventory(inventory(regressions=swapped), source)
        with self.assertRaisesRegex(ValueError, 'schema'):
            evidence.validate_browser_inventory(inventory(schema=1), source)

    @patch.dict(os.environ, {'GITHUB_SHA': TARGET, 'GITHUB_REPOSITORY': 'owner/repo',
                            'GITHUB_RUN_ID': '42', 'GITHUB_RUN_ATTEMPT': '2',
                            'GITHUB_EVENT_NAME': 'workflow_dispatch'})
    def test_impact_paths_preserve_unicode_whitespace_and_renamed_sources(self):
        with tempfile.TemporaryDirectory(prefix='verification-paths-') as directory:
            root = Path(directory)
            production_git = evidence.git
            empty_hooks = root / 'empty-hooks'
            empty_hooks.mkdir()
            def git(*args):
                # Filter at call time so injected overrides exercise isolation.
                git_env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
                with patch.dict(os.environ, git_env, clear=True):
                    return production_git('-c', f'core.hooksPath={empty_hooks}', '-C', str(root), *args)
            redirected = root / 'must-not-be-a-repository'
            with patch.dict(os.environ, {'GIT_DIR': str(redirected), 'GIT_WORK_TREE': str(redirected),
                                        'GIT_INDEX_FILE': str(redirected / 'index')}):
                git('init', '-q')
            self.assertTrue((root / '.git').is_dir())
            self.assertFalse(redirected.exists())
            rejecting_hooks = root / '.git/rejecting-hooks'
            rejecting_hooks.mkdir()
            hook = rejecting_hooks / 'pre-commit'
            hook.write_text('#!/bin/sh\nexit 1\n')
            hook.chmod(0o700)
            # Repository config outranks global config; the command override
            # must suppress even this stronger rejecting hook configuration.
            git('config', 'core.hooksPath', str(rejecting_hooks))
            source = root / 'anteroom-ios/Sources/Foo.swift'
            source.parent.mkdir(parents=True)
            source.write_text('synthetic native source')
            git('add', '.')
            git('-c', 'user.name=Verification', '-c', 'user.email=verification@example.invalid',
                '-c', 'commit.gpgsign=false', 'commit', '-qm', 'Base fixture')
            base = git('rev-parse', 'HEAD').strip()
            (root / 'archive').mkdir()
            source.rename(root / 'archive/Foo.swift')
            unusual = 'anteroom-ios/Sources/Café\nTail .swift '
            (root / unusual).write_text('another synthetic source')
            expected_native = {'anteroom-ios/Sources/Foo.swift', unusual}
            if sys.platform.startswith('linux'):
                raw_name = os.fsdecode(b'anteroom-ios/Sources/byte-\xff.swift')
                (root / raw_name).write_text('synthetic raw-byte filename')
                expected_native.add(raw_name)
            git('add', '.')
            git('-c', 'user.name=Verification', '-c', 'user.email=verification@example.invalid',
                '-c', 'commit.gpgsign=false', 'commit', '-qm', 'Rename and add unusual path')
            # Pin rename/quoting settings so the old bug is demonstrated on all hosts.
            git('config', 'diff.renames', 'true')
            git('config', 'core.quotePath', 'true')
            legacy = git('diff', '--name-only', f'{base}..HEAD').splitlines()
            self.assertNotIn(unusual, legacy)
            self.assertNotIn('anteroom-ios/Sources/Foo.swift', legacy)
            def mixed_git(*args):
                if args[0] == 'diff':
                    self.assertEqual(args[1:4], ('--name-only', '--no-renames', '-z'))
                    return git(*args[:-1], f'{base}..HEAD')
                return self.fake_git(*args)
            with patch.object(evidence, 'git', mixed_git):
                result = evidence.prepare(TARGET, BASE)
            self.assertEqual(set(result['native_changes']), expected_native)

    @patch.dict(os.environ, {'GITHUB_SHA': TARGET, 'GITHUB_EVENT_NAME': 'workflow_dispatch'})
    def test_wrong_target_nonfirstparent_same_or_reversed_span_fails(self):
        with patch.object(evidence, 'git', self.fake_git):
            for target, base in ((BASE, TARGET), (TARGET, TARGET), (TARGET, 'd'*40)):
                with self.assertRaises(ValueError):
                    evidence.prepare(target, base)

    def test_foreign_repo_wrong_event_sha_workflow_and_old_attempt_fail(self):
        manifest = {**MANIFEST, 'repository': 'owner/repo'}
        good = {'head_sha': TARGET, 'event': 'workflow_dispatch', 'run_attempt': 2,
                'path': evidence.WORKFLOW, 'repository': {'full_name': 'owner/repo'}}
        evidence.validate_run(good, manifest)
        for key, value in (('head_sha', BASE), ('event', 'push'), ('event', 'pull_request'),
                           ('path', '.github/workflows/ci.yml'), ('run_attempt', 1),
                           ('repository', {'full_name': 'foreign/repo'})):
            with self.subTest(key=key), self.assertRaises(ValueError):
                evidence.validate_run({**good, key: value}, manifest)

    def test_manual_workflow_has_no_release_or_production_privileges(self):
        text = (ROOT / evidence.WORKFLOW).read_text()
        self.assertIn('name: Descendant verification', text)
        self.assertIn('  workflow_dispatch:', text)
        for forbidden in ('  push:', '  pull_request:', '  workflow_run:', 'secrets:', 'environment:',
                          'contents: write', 'actions: write', 'id-token:', 'flyctl', 'alembic', 'deploy-hosted', 'secrets: inherit'):
            self.assertNotIn(forbidden, text)
        self.assertIn('full_verification: true', text)
        self.assertEqual(text.count('ref: ${{ github.sha }}'), 2)
        self.assertIn('needs: [prepare, checks]', text)
        self.assertIn('actions: read', text)
        self.assertIn('name: verification-browser-${{ github.run_id }}-${{ github.run_attempt }}', text)
        self.assertIn('--browser browser-evidence/verification-browser.json', text)
        ci = (ROOT / '.github/workflows/ci.yml').read_text()
        self.assertIn('  workflow_call:', ci)
        self.assertIn('default: false', ci)
        self.assertIn('if [ "$FULL_VERIFICATION" = "true" ]; then base=""; fi', ci)
        self.assertEqual(ci.count('VERIFICATION_DATABASE:'), 2)
        for job in ('studio-browser', 'studio-backend', 'studio-backend-postgres'):
            block = ci.split('  ' + job + ':\n', 1)[1].split('    strategy:', 1)[0]
            self.assertNotIn('runner.temp', block)
        self.assertEqual(ci.count('if: success() && inputs.full_verification'), 3)
        self.assertIn('VERIFICATION_BROWSER_INVENTORY_PATH:', ci)
        self.assertIn('name: verification-browser-${{ github.run_id }}-${{ github.run_attempt }}', ci)
        self.assertIn('python3 .github/scripts/test-verification-evidence.py', ci)
        self.assertIn('python ../.github/scripts/test-verification-inventory.py', ci)

    def test_receipt_cli_only_reads_api_and_cannot_consume_approvals(self):
        text = Path(evidence.__file__).read_text()
        self.assertIn("['gh', 'api', f'repos/{repo}/{path}']", text)
        for forbidden in ('--method', 'workflow_dispatch', 'deployments', 'gh pr merge'):
            if forbidden != 'workflow_dispatch':
                self.assertNotIn(forbidden, text)


class CollectorContract(unittest.TestCase):
    def setUp(self):
        # Load hooks with a fake decorator, without importing pytest or its plugins.
        fake = ModuleType('pytest')
        fake.hookimpl = lambda **kwargs: (lambda fn: fn)
        spec = importlib.util.spec_from_file_location('inventory_under_test', Path(__file__).with_name('verification_inventory.py'))
        self.plugin = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'pytest': fake}):
            spec.loader.exec_module(self.plugin)

    def test_collection_records_full_before_split_and_selected_after(self):
        items = [SimpleNamespace(nodeid='one'), SimpleNamespace(nodeid='two')]
        hook = self.plugin.pytest_collection_modifyitems(items)
        next(hook)
        items.pop()
        with self.assertRaises(StopIteration):
            next(hook)
        self.assertEqual(len(self.plugin.state.expected), 2)
        self.assertEqual(len(self.plugin.state.selected), 1)

    def test_subtest_skip_cannot_disguise_parent_outcome(self):
        p = self.plugin
        p.pytest_runtest_logreport(SimpleNamespace(nodeid='one', when='call', passed=False, skipped=True, context='subtest'))
        p.pytest_runtest_logreport(SimpleNamespace(nodeid='one', when='call', passed=True, skipped=False))
        self.assertEqual(p.state.passed, {evidence.digest('one')})
        self.assertFalse(p.state.skipped)

    def test_teardown_skip_replaces_pass_without_conflicting_outcomes(self):
        p = self.plugin
        p.pytest_runtest_logreport(SimpleNamespace(nodeid='one', when='call', passed=True, skipped=False))
        p.pytest_runtest_logreport(SimpleNamespace(nodeid='one', when='teardown', passed=False, skipped=True))
        self.assertFalse(p.state.passed)
        self.assertEqual(p.state.skipped, {evidence.digest('one')})

    def test_successful_teardown_keeps_call_pass(self):
        p = self.plugin
        p.pytest_runtest_logreport(SimpleNamespace(nodeid='one', when='call', passed=True, skipped=False))
        p.pytest_runtest_logreport(SimpleNamespace(nodeid='one', when='teardown', passed=True, skipped=False))
        self.assertEqual(p.state.passed, {evidence.digest('one')})
        self.assertFalse(p.state.skipped)

    def test_normal_worker_without_payload_invalidates_inventory(self):
        self.plugin.pytest_testnodedown(SimpleNamespace(workeroutput={}), None)
        self.assertTrue(self.plugin.state.invalid)
        self.assertFalse(self.plugin.state.workers)

    def test_worker_loss_prevents_inventory(self):
        p = self.plugin
        p.pytest_testnodedown(SimpleNamespace(), 'worker died')
        with patch.object(p, 'snapshot', side_effect=AssertionError('must not publish')):
            p.pytest_sessionfinish(SimpleNamespace(config=SimpleNamespace()), 0)
        self.assertTrue(p.state.invalid)

    def test_failed_session_never_writes_inventory(self):
        with patch.object(self.plugin, 'snapshot', side_effect=AssertionError('must not publish')):
            self.plugin.pytest_sessionfinish(SimpleNamespace(config=SimpleNamespace()), 1)

    def test_worker_inventory_is_transferred_not_written_by_worker(self):
        config = SimpleNamespace(workerinput={}, workeroutput={})
        self.plugin.pytest_sessionfinish(SimpleNamespace(config=config), 0)
        self.assertIn('verification_inventory', config.workeroutput)

    def test_disagreeing_workers_fail(self):
        p = self.plugin
        p.state.workers = [{'expected': ['a'], 'selected': ['a']}, {'expected': ['b'], 'selected': ['a']}]
        with self.assertRaises(RuntimeError):
            p.pytest_sessionfinish(SimpleNamespace(config=SimpleNamespace()), 0)


if __name__ == '__main__':
    unittest.main()
