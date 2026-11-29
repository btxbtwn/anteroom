import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest


def _wait_for_sandbox(process, port, log_path, startup_marker=None):
    deadline = time.monotonic() + 30
    last_error = None
    while time.monotonic() < deadline:
        code = process.poll()
        assert code is None, f'Sandbox exited before readiness (exit={code}):\n{log_path.read_text()}'
        if startup_marker is not None:
            if startup_marker.exists():
                return
        else:
            try:
                with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=1) as response:
                    if json.load(response)['sandbox']:
                        return
            except (urllib.error.URLError, TimeoutError, ConnectionResetError) as error:
                last_error = repr(error)
        code = process.poll()
        assert code is None, f'Sandbox exited during readiness (exit={code}):\n{log_path.read_text()}'
        time.sleep(.05)
    raise AssertionError(f'Sandbox did not start within 30 seconds; last probe={last_error}:\n{log_path.read_text()}')


@pytest.mark.parametrize('phase', ['startup', 'running', 'cleanup'])
def test_termination_cleans_private_database_before_exiting(tmp_path, phase):
    marker = tmp_path / 'cleaned'
    root_marker = tmp_path / 'sandbox-root'
    script = '''
import asyncio
import sys
import time
from pathlib import Path
import pgserver.postgres_server as postgres_server
from fastapi import FastAPI
from anteroom import database, hosted, sandbox_seed
from anteroom.services import category_tree_seed

def wait_for_release():
    deadline = time.monotonic() + 60
    while not Path(sys.argv[6]).exists():
        if time.monotonic() > deadline:
            raise RuntimeError('Test did not release the resource lifecycle')
        time.sleep(.01)

class PrivatePostgres:
    def __init__(self, path, **kwargs):
        Path(sys.argv[3]).write_text(str(Path(path).parent))
        if sys.argv[4] == 'startup':
            wait_for_release()
    def get_uri(self):
        return 'sqlite://'
    def cleanup(self):
        Path(sys.argv[5]).touch()
        if sys.argv[4] == 'cleanup':
            wait_for_release()
        Path(sys.argv[2]).write_text('cleaned')

postgres_server.get_server = PrivatePostgres
database.init_db = lambda: None
category_tree_seed.import_seed = lambda engine: None
hosted.create_app = lambda *args, **kwargs: FastAPI()
sandbox_seed.seed_hosted = lambda url: None
from anteroom.hosted_sandbox import serve
asyncio.run(serve(int(sys.argv[1])))
'''
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    env = dict(os.environ, ANTEROOM_SANDBOX='1', ANTEROOM_DATABASE_URL=f'sqlite:///{tmp_path / "bootstrap.db"}',
               ANTEROOM_DATA_DIR=str(tmp_path / 'data'))
    env.pop('ANTEROOM_TEST_DATABASE_URL', None)
    cleanup_started = tmp_path / 'cleanup-started'
    release = tmp_path / 'release'
    with (tmp_path / 'server.log').open('w+') as log:
        process = subprocess.Popen([sys.executable, '-c', script, str(port), str(marker), str(root_marker),
                                    phase, str(cleanup_started), str(release)],
                                   env=env, stdout=log, stderr=log)
        try:
            _wait_for_sandbox(process, port, tmp_path / 'server.log',
                              root_marker if phase == 'startup' else None)
            assert root_marker.exists()
            process.terminate()
            if phase == 'startup':
                release.touch()
            if phase == 'cleanup':
                deadline = time.monotonic() + 15
                while not cleanup_started.exists() and time.monotonic() < deadline:
                    time.sleep(.05)
                assert cleanup_started.exists()
                process.terminate()
                release.touch()
            process.wait(timeout=15)
            assert marker.exists(), 'Termination skipped private Postgres cleanup'
            assert process.returncode == 0
            assert not Path(root_marker.read_text()).exists()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            if root_marker.exists():
                root = Path(root_marker.read_text())
                if root.exists():
                    assert root.name.startswith('anteroom-hosted-sandbox-')
                    shutil.rmtree(root)


def test_readiness_requires_health_after_a_connection_reset(tmp_path, monkeypatch):
    import io
    from types import SimpleNamespace
    log = tmp_path / 'server.log'
    log.write_text('starting')
    probes = iter([ConnectionResetError('startup reset'), '{"sandbox": false}', '{"sandbox": true}'])
    calls = []
    def probe(url, timeout):
        calls.append((url, timeout))
        value = next(probes)
        if isinstance(value, Exception):
            raise value
        return io.StringIO(value)
    monkeypatch.setattr(urllib.request, 'urlopen', probe)
    monkeypatch.setattr(time, 'sleep', lambda _: None)
    _wait_for_sandbox(SimpleNamespace(poll=lambda: None), 1234, log)
    assert len(calls) == 3
    assert all(timeout == 1 for _, timeout in calls)


def test_readiness_fails_on_child_exit_after_reset_with_diagnostics(tmp_path, monkeypatch):
    from types import SimpleNamespace
    log = tmp_path / 'server.log'
    log.write_text('child startup traceback')
    polls = iter([None, 7])
    def probe(*args, **kwargs):
        raise ConnectionResetError('startup reset')
    monkeypatch.setattr(urllib.request, 'urlopen', probe)
    _wait = SimpleNamespace(poll=lambda: next(polls))
    with pytest.raises(AssertionError, match='exit=7.*') as failure:
        _wait_for_sandbox(_wait, 1234, log)
    assert 'child startup traceback' in str(failure.value)


def test_readiness_keeps_the_original_deadline_and_reports_last_probe(tmp_path, monkeypatch):
    from types import SimpleNamespace
    log = tmp_path / 'server.log'
    log.write_text('still starting')
    ticks = iter([0, 0, 30])
    def probe(*args, **kwargs):
        raise ConnectionResetError('startup reset')
    monkeypatch.setattr(time, 'monotonic', lambda: next(ticks))
    monkeypatch.setattr(time, 'sleep', lambda _: None)
    monkeypatch.setattr(urllib.request, 'urlopen', probe)
    with pytest.raises(AssertionError, match='within 30 seconds') as failure:
        _wait_for_sandbox(SimpleNamespace(poll=lambda: None), 1234, log)
    assert 'ConnectionResetError' in str(failure.value)
    assert 'still starting' in str(failure.value)
