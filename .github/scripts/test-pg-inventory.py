"""Small protocol and xdist probes; never import application fixtures."""
import copy
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pg_inventory_contract import SHARD_COUNT, validate_profile, validate_workers

SCRIPTS = Path(__file__).resolve().parent


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def record(selected, total=4):
    return {'provenance': {'commit': 'a' * 40, 'lock_sha256': 'b' * 64, 'run_id': '1', 'attempt': '1',
                           'worker_count': '2', 'python': '3.12.16', 'pytest': '9.2.0', 'pytest-xdist': '3.8.0', 'pytest-split': '0.11.0'},
            'full': [digest(str(i)) for i in range(total)], 'selected': [digest(str(i)) for i in selected]}


class InventoryTests(unittest.TestCase):
    def test_worker_agreement_missing_duplicate_unknown_and_order(self):
        good = record([0, 1])
        self.assertEqual(validate_workers([good, copy.deepcopy(good)]), good)
        for records in ([], [None], [good, record([2, 3])]):
            with self.assertRaises(ValueError):
                validate_workers(records)
        for field, value in [('full', good['full'] + good['full'][:1]),
                             ('selected', good['selected'] + good['selected'][:1]),
                             ('selected', [digest('unknown')]), ('selected', []),
                             ('selected', list(reversed(good['selected']))), ('full', ['PRIVATE_SENTINEL'])]:
            bad = copy.deepcopy(good)
            bad[field] = value
            with self.assertRaises(ValueError):
                validate_workers([bad])

    def test_cross_shard_union_and_observations_fail_closed(self):
        shards = [record([i]) for i in range(4)]
        profiles = [{key: .1 for key in item['selected']} for item in shards]
        self.assertEqual(validate_profile(shards, profiles, shards[0]['provenance'], expected_shards=4), 4)
        for case, inventories in [('overlap', [record([0, 1]), *shards[1:]]),
                                  ('incomplete', [record([0]), record([1]), record([2]), record([2])])]:
            observations = [dict.fromkeys(item['selected'], .1) for item in inventories]
            with self.subTest(coverage=case), self.assertRaisesRegex(ValueError, '^Shard union is incomplete or overlaps$'):
                validate_profile(inventories, observations, shards[0]['provenance'], expected_shards=4)
        for inventories, observations in [(shards[:3], profiles), (shards, []),
                                         (shards, [{}, *profiles[1:]]),
                                         (shards, [{digest('unknown'): .1}, *profiles[1:]])]:
            with self.assertRaises(ValueError):
                validate_profile(inventories, observations, shards[0]['provenance'], expected_shards=4)
        for value in (float('nan'), float('inf'), -1, True, 'PRIVATE_SENTINEL'):
            bad = copy.deepcopy(profiles)
            bad[0][shards[0]['selected'][0]] = value
            with self.assertRaises(ValueError):
                validate_profile(shards, bad, shards[0]['provenance'], expected_shards=4)
        for field in shards[0]['provenance']:
            bad = copy.deepcopy(shards[1])
            bad['provenance'][field] = 'different'
            with self.assertRaises(ValueError):
                validate_profile([shards[0], bad, shards[2], shards[3]], profiles, shards[0]['provenance'], expected_shards=4)

    def test_reused_successful_shards_allow_only_same_run_head_lock_and_bounded_attempts(self):
        for attempts in ((2, 2, 2, 2), (1, 2, 1, 2), (1, 1, 1, 1)):
            inventories = [record([i]) for i in range(4)]
            for item, attempt in zip(inventories, attempts, strict=True):
                item['provenance']['attempt'] = str(attempt)
            profiles = [dict.fromkeys(item['selected'], .1) for item in inventories]
            expected = {**inventories[0]['provenance'], 'attempt': '2'}
            self.assertEqual(validate_profile(inventories, profiles, expected, expected_shards=4), 4)
            for field, value in [('attempt', '0'), ('attempt', '3'), ('commit', 'c' * 40),
                                 ('lock_sha256', 'd' * 64), ('run_id', '99')]:
                bad = copy.deepcopy(inventories)
                bad[0]['provenance'][field] = value
                with self.assertRaises(ValueError):
                    validate_profile(bad, profiles, expected, expected_shards=4)

    def test_real_xdist_collection_hashes_without_changing_selection(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'uv.lock').write_text('synthetic lock\n')
            total_tests = SHARD_COUNT * 2
            (root / 'test_sample.py').write_text(f'import pytest\n@pytest.mark.parametrize("i", range({total_tests}), ids=["PRIVATE_SENTINEL" + str(i) for i in range({total_tests})])\ndef test_sample(i):\n    assert i >= 0\n')
            subprocess.run(['git', 'init', '-q', str(root)], check=True)
            subprocess.run(['git', '-C', str(root), '-c', 'user.name=Probe', '-c', 'user.email=probe@example.com',
                            'commit', '--allow-empty', '-qm', 'probe'], check=True)
            inventories, profiles = [], []
            for group in range(1, SHARD_COUNT + 1):
                inventory, durations = root / f'inventory-{group}.json', root / f'durations-{group}.json'
                result = self.probe(root, inventory, durations, group, verification=True)
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertNotIn('PRIVATE_SENTINEL', inventory.read_text())
                item = json.loads(inventory.read_text())
                raw = json.loads(durations.read_text())
                hashed = {digest(key): value for key, value in raw.items()}
                self.assertEqual(item['selected'], [digest(f'test_sample.py::test_sample[PRIVATE_SENTINEL{i}]')
                                                   for i in range((group - 1) * 2, group * 2)])
                verification = json.loads((root / f'verification-{group}.json').read_text())
                self.assertEqual(verification['expected'], sorted(item['full']))
                self.assertEqual(verification['selected'], sorted(item['selected']))
                self.assertEqual(verification['passed'], sorted(item['selected']))
                self.assertEqual(verification['skipped'], [])
                self.assertEqual(verification['target'], item['provenance']['commit'])
                self.assertEqual(verification['run_id'], item['provenance']['run_id'])
                self.assertEqual(verification['attempt'], item['provenance']['attempt'])
                self.assertNotIn('PRIVATE_SENTINEL', (root / f'verification-{group}.json').read_text())
                inventories.append(item)
                profiles.append(hashed)
            self.assertEqual(validate_profile(inventories, profiles, inventories[0]['provenance']), total_tests)
            zero = root / 'zero.json'
            self.assertNotEqual(self.probe(root, zero, root / 'zero-durations.json', 1, workers=0).returncode, 0)
            self.assertFalse(zero.exists())
            (root / 'test_sample.py').write_text('import os\ndef test_crash():\n    if os.environ["PYTEST_XDIST_WORKER"] == "gw0":\n        os._exit(1)\ndef test_other():\n    pass\n')
            crashed = root / 'crash.json'
            self.assertNotEqual(self.probe(root, crashed, root / 'crash-durations.json', 1).returncode, 0)
            self.assertFalse(crashed.exists())
            (root / 'test_sample.py').write_text('def test_failure():\n    assert False, "PRIVATE_SENTINEL"\n')
            output = root / 'failed-inventory.json'
            self.assertNotEqual(self.probe(root, output, root / 'failed-durations.json', 1).returncode, 0)
            self.assertFalse(output.exists())
            (root / 'test_sample.py').write_text('def test_broken(:\n')
            self.assertNotEqual(self.probe(root, output, root / 'broken-durations.json', 1).returncode, 0)
            self.assertFalse(output.exists())

    def test_cli_requires_both_exact_artifacts_and_hides_payload_errors(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            lock = root / 'uv.lock'
            lock.write_text('synthetic lock')
            items = [record([i], total=SHARD_COUNT) for i in range(SHARD_COUNT)]
            for group, item in enumerate(items, 1):
                item['provenance']['lock_sha256'] = hashlib.sha256(lock.read_bytes()).hexdigest()
                directory = root / str(group)
                directory.mkdir()
                (directory / 'inventory.json').write_text(json.dumps(item))
                (directory / 'durations.json').write_text(json.dumps(dict.fromkeys(item['selected'], .1)))
            command = [sys.executable, str(SCRIPTS / 'verify-pg-inventories.py'), '--directory', str(root),
                       '--commit', 'a' * 40, '--lock', str(lock), '--run-id', '1', '--attempt', '2',
                       '--dependency-result', 'success']
            def run():
                return subprocess.run(command, check=False, capture_output=True, text=True, timeout=10)
            self.assertEqual(run().returncode, 0)
            payload = root / '2/durations.json'
            for state in ('failure', 'cancelled', 'skipped'):
                self.assertNotEqual(subprocess.run(command[:-1] + [state], check=False, capture_output=True).returncode, 0)
            payload.write_text('{PRIVATE_SENTINEL')
            result = run()
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('PRIVATE_SENTINEL', result.stderr)
            self.assertNotIn('Traceback', result.stderr)
            payload.unlink()
            self.assertNotEqual(run().returncode, 0)
            self.assertNotEqual(subprocess.run(command[:-1] + ['2'], check=False, capture_output=True).returncode, 0)

    def test_workflow_keeps_gate_and_fences_current_run_downloads(self):
        text = (SCRIPTS.parent / 'workflows/ci.yml').read_text()
        aggregate = text.split('\n  ci:\n', 1)[1]
        self.assertLess(aggregate.index('run: python3 .github/scripts/required-checks.py'), aggregate.index('actions/download-artifact@'))
        self.assertEqual(aggregate.count('actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333'), SHARD_COUNT)
        self.assertEqual(aggregate.count("if: needs.changes.outputs.backend == 'true'"), SHARD_COUNT + 1)
        for shard in range(1, SHARD_COUNT + 1):
            self.assertIn('name: pg-duration-observations-${{ github.run_id }}-' + str(shard), aggregate)
        postgres = text.split('  studio-backend-postgres:', 1)[1].split('  extension:', 1)[0]
        self.assertIn('overwrite: true', postgres)
        self.assertIn('name: pg-duration-observations-${{ github.run_id }}-${{ matrix.group }}', postgres)
        self.assertLess(postgres.index('- id: postgres-tests'), postgres.index('Hash Postgres test identifiers'))
        self.assertLess(postgres.index('Hash Postgres test identifiers'), postgres.index('actions/upload-artifact@'))
        self.assertNotIn('continue-on-error:', postgres)
        self.assertNotIn('if: always()', postgres)
        self.assertIn("if: success() && steps.postgres-tests.outcome == 'success'", postgres)
        self.assertIn('--dependency-result "${{ needs.studio-backend-postgres.result }}"', aggregate)
        self.assertNotIn('pattern:', aggregate)
        self.assertNotIn('github-token:', aggregate)
        self.assertNotIn('repository:', aggregate)
        self.assertNotIn('run-id:', aggregate.split('      - name: Verify exact')[0].replace('# No token/repository/run-id override:', ''))

    @staticmethod
    def probe(root, inventory, durations, group, workers=2, verification=False):
        env = {**os.environ, 'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1', 'PYTHONPATH': str(SCRIPTS),
               'PG_INVENTORY_PATH': str(inventory), 'GITHUB_RUN_ID': '1', 'GITHUB_RUN_ATTEMPT': '1',
               'PYTEST_PLUGINS': 'verification_inventory' if verification else '',
               'VERIFICATION_DATABASE': 'postgres', 'VERIFICATION_GROUP': str(group),
               'VERIFICATION_INVENTORY_PATH': str(root / f'verification-{group}.json')}
        return subprocess.run([sys.executable, '-m', 'pytest', '-q', '-n', str(workers), '--max-worker-restart=1', '-p', 'xdist.plugin',
                               '-p', 'pytest_split.plugin', '-p', 'pg_inventory', '--splits', str(SHARD_COUNT), '--group', str(group),
                               '--store-durations', '--clean-durations', '--durations-path', str(durations)],
                              cwd=root, env=env, check=False, text=True, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=30)


if __name__ == '__main__':
    unittest.main()
