"""Durable mail accounting, batching and relay backoff on disposable databases."""
import logging
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine

from anteroom.repositories.error_email import EmailStore
from anteroom.services.error_alerts import build_report
from anteroom.services.error_email_delivery import EmailDelivery, EmailDeliveryError, classify_failure


@pytest.fixture
def store(tmp_path):
    from anteroom.database import engine as configured
    if configured.dialect.name == 'postgresql':
        store = EmailStore(configured)
        with configured.begin() as connection:
            connection.execute(store.groups.delete())
            connection.execute(store.table.update().values(payload={}))
        yield store
        return
    engine = create_engine(f"sqlite:///{tmp_path / 'mail.db'}", connect_args={'timeout': 30})
    table = EmailStore(engine).table
    table.create(engine)
    EmailStore(engine).groups.create(engine)
    from anteroom.repositories.error_impact import occurrences
    occurrences.create(engine)
    with engine.begin() as connection:
        connection.execute(table.insert().values(id=1, payload={}))
    yield EmailStore(engine)
    engine.dispose()


def report(level=logging.ERROR, line=1):
    return build_report(logging.LogRecord('anteroom.jobs', level, '/jobs.py', line, 'failed', (), None))


def test_muted_group_counts_occurrences_and_resumes_at_expiry(store):
    sent, now = [], [100.0]
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=10, clock=lambda: now[0])
    item = report()
    delivery.add(item)
    delivery.tick()
    assert store.triage('ERROR', item['fingerprint'], status='muted', muted_until=200, note='Investigating')
    now[0] = 199
    delivery.add(item)
    delivery.tick()
    assert len(sent) == 1
    assert store.list_groups('muted')[0]['count'] == 2
    now[0] = 200
    delivery.add(item)
    delivery.tick()
    assert len(sent) == 2
    group = store.list_groups('open')[0]
    assert group['count'] == 3
    assert group['muted_until'] is None
    assert group['note'] == 'Investigating'


def test_timed_mute_holds_queued_mail_after_expiry_until_a_new_occurrence(store):
    sent, now = [], [100.0]
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=10, clock=lambda: now[0])
    item = report()
    delivery.add(item)
    assert store.triage('ERROR', item['fingerprint'], status='muted', muted_until=200, note='Investigating')

    now[0] = 201
    delivery.tick()
    assert not sent
    assert delivery.status()['pending'] == 1
    assert store.list_groups('muted')[0]['count'] == 1

    delivery.add(item)
    delivery.tick()
    assert len(sent) == 1
    assert '2 occurrences' in sent[0][1]
    assert delivery.status()['pending'] == 0
    assert store.list_groups('open')[0]['note'] == 'Investigating'


def test_resolved_group_only_alerts_on_newer_release(store):
    sent = []
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=10, clock=lambda: 100)
    item = report()
    item['environment']['release'] = 'v1.2.9'
    delivery.add(item)
    delivery.tick()
    assert store.triage('ERROR', item['fingerprint'], status='resolved', resolved_at=100, resolved_release='v1.2.9')
    for release in ('1.2.9', '1.2.8', None, 'unknown'):
        item = report()
        item['environment']['release'] = release
        delivery.add(item)
        delivery.tick()
    assert len(sent) == 1
    assert store.list_groups('resolved')[0]['count'] == 5
    item['environment']['release'] = '1.2.10'
    delivery.add(item)
    late = report()
    late['environment']['release'] = '1.2.8'
    delivery.add(late)
    delivery.tick()
    assert sent[1][0].startswith('[Regression]')
    assert 'v1.2.9' in sent[1][1]
    assert '1.2.10' in sent[1][1]
    assert store.list_groups('open')[0]['last_release'] == '1.2.8'


def test_warnings_wait_a_day_while_repeat_errors_send_hourly(store):
    sent, now = [], [100.0]
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=10, clock=lambda: now[0])
    delivery.add(report())
    delivery.tick()
    delivery.add(report())
    delivery.add(report(logging.WARNING))
    now[0] += 3600
    delivery.tick()
    assert len(sent) == 2 and 'ERROR' in sent[-1][0]
    now[0] = 100 + 86400 - 1
    delivery.tick()
    assert len(sent) == 2
    now[0] += 1
    delivery.tick()
    assert len(sent) == 3 and 'Warnings' in sent[-1][0]


def test_regression_stays_eligible_if_an_older_send_completes_first(store):
    sent = []
    item = report()
    item['environment']['release'] = '1.2.9'

    def send(*args):
        sent.append(args)
        store.triage('ERROR', item['fingerprint'], status='resolved', resolved_at=100, resolved_release='1.2.9')
        regression = report()
        regression['environment']['release'] = '1.2.10'
        delivery.add(regression)
        delivery.tick()

    delivery = EmailDelivery(store, send, daily_limit=10, clock=lambda: 100)
    delivery.add(item)
    delivery.tick()
    assert len(sent) == 1
    delivery.send = lambda *args: sent.append(args)
    delivery.tick()
    assert sent[1][0].startswith('[Regression]')
    assert delivery.status()['pending'] == 0


@pytest.mark.parametrize('fails_first', [False, True])
def test_regression_send_preserves_latest_trace_arriving_during_smtp(store, fails_first):
    sent, now = [], [100.0]
    item = report()
    item['environment']['release'] = '1.2.9'
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=10, clock=lambda: now[0])
    delivery.add(item)
    delivery.tick()
    store.triage('ERROR', item['fingerprint'], status='resolved', resolved_at=100, resolved_release='1.2.9')
    newer = report()
    newer['environment']['release'] = '1.2.10'
    newer['stack'] = 'Trace that triggered regression'
    delivery.add(newer)

    def send(*args):
        sent.append(args)
        late = report()
        late['environment']['release'] = '1.2.9'
        late['stack'] = 'Different trace during SMTP'
        delivery.add(late)
        if fails_first:
            raise OSError('transient relay failure')

    delivery.send = send
    delivery.tick()
    assert 'Trace that triggered regression' in sent[-1][1]
    assert delivery.status()['pending'] == (2 if fails_first else 1)
    delivery.send = lambda *args: sent.append(args)
    now[0] += 301 if fails_first else 3600
    delivery.tick()
    assert 'Different trace during SMTP' in sent[-1][1]
    assert ('Trace that triggered regression' in sent[-1][1]) is fails_first
    assert delivery.status()['pending'] == 0


def test_delayed_activation_does_not_start_with_an_expired_smtp_lease(store, monkeypatch):
    from anteroom.repositories.error_email import EmailTransaction

    clock, sent = [100.0], []
    old_policy = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=10,
                               clock=lambda: clock[0], enable_lifecycle=False)
    old_policy.add(report())
    seed = EmailTransaction.seed_pending_issues

    def slow_seed(transaction):
        seed(transaction)
        clock[0] += 121

    def send(*args):
        sent.append(args)
        assert store.read()['lease_until'] == clock[0] + 120
        old_policy.tick()

    monkeypatch.setattr(EmailTransaction, 'seed_pending_issues', slow_seed)
    EmailDelivery(store, send, daily_limit=10, clock=lambda: clock[0]).tick()
    assert len(sent) == 1


def test_quota_pause_preserves_critical_and_regression_first_alerts(store):
    sent, now = [], [100.0]
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=10, clock=lambda: now[0])
    original = report()
    original['environment']['release'] = '1.2.9'
    delivery.add(original)
    delivery.tick()
    store.triage('ERROR', original['fingerprint'], status='resolved', resolved_at=100, resolved_release='1.2.9')
    regression = report()
    regression['environment']['release'] = '1.2.10'
    delivery.add(regression)

    def quota(*_):
        raise EmailDeliveryError(status_code=429, error_name='daily_quota_exceeded')

    delivery.send = quota
    delivery.tick()
    assert delivery.status()['state'] == 'quota_paused'
    assert delivery.status()['used'] == 2
    delivery.add(report(logging.CRITICAL, line=2))
    delivery.add(report(logging.WARNING, line=3))
    delivery.send = lambda *args: sent.append(args)
    now[0] += 86399
    delivery.tick()
    assert len(sent) == 1
    assert delivery.status()['pending'] == 3
    now[0] += 1
    delivery.tick()
    assert sent[-1][0].startswith('[Regression]')
    assert 'Severity     CRITICAL' in sent[-1][1]
    assert 'Previously resolved on release 1.2.9' in sent[-1][1]
    assert delivery.status()['pending'] == 1


def test_indefinite_mute_holds_pending_mail_until_reopened(store):
    sent = []
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=10, clock=lambda: 100)
    item = report()
    delivery.add(item)
    store.triage('ERROR', item['fingerprint'], status='muted')
    delivery.add(item)
    delivery.tick()
    assert not sent
    assert store.list_groups('muted')[0]['count'] == 2
    store.triage('ERROR', item['fingerprint'], status='open')
    delivery.tick()
    assert len(sent) == 1 and '1 occurrences' in sent[0][1]


def test_unconfigured_budget_retains_reports_without_sending(store):
    sent = []
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=0)
    delivery.add(report())
    delivery.tick()
    assert sent == []
    assert delivery.status()['state'] == 'needs_budget'
    assert delivery.status()['pending'] == 1


def test_nul_in_error_report_does_not_block_later_delivery(store):
    sent = []
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=10, clock=lambda: 100)
    broken = report()
    broken['title'] = 'Invalid\x00text'
    broken['environment']['release'] = 'invalid\x00release'
    broken['stack'] = 'Example\x00stack'
    delivery.add(broken)
    delivery.add(report(line=2))
    delivery.tick()
    assert len(sent) == 1 and '2 occurrences' in sent[0][1]
    assert 'Invalid�text' in sent[0][1] and 'Example�stack' in sent[0][1]
    assert len(store.list_groups('open')) == 2


def test_budget_survives_restart_and_is_shared_across_concurrent_workers(store):
    sent = []
    workers = [EmailDelivery(store, lambda *args: sent.append(args), daily_limit=4) for _ in range(8)]
    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(lambda item: (item[1].add(report(line=item[0])), item[1].tick()), enumerate(workers)))
    assert len(sent) <= 4
    restarted = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=4)
    for i in range(20):
        restarted.add(report(line=100+i))
        restarted.tick()
    assert len(sent) == 4
    assert restarted.status()['used'] == 4
    assert restarted.status()['pending'] > 0


def test_warning_digest_waits_and_leaves_budget_for_errors(store):
    sent, now = [], [100.0]
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=4, clock=lambda: now[0])
    for i in range(10):
        delivery.add(report(logging.WARNING, i))
    delivery.tick()
    assert not sent
    now[0] += 86000
    for line in (101, 102, 103):
        delivery.add(report(line=line))
        delivery.tick()
    now[0] += 400
    delivery.tick()
    assert len(sent) == 3
    assert delivery.status()['pending'] == 10
    delivery.add(report())
    delivery.tick()
    assert len(sent) == 4


def test_quota_rejection_pauses_every_worker_without_discarding_reports(store):
    now, attempts = [100.0], []

    def reject(*args):
        attempts.append(args)
        raise EmailDeliveryError(status_code=429, error_name='daily_quota_exceeded')

    delivery = EmailDelivery(store, reject, daily_limit=20, clock=lambda: now[0])
    delivery.add(report())
    delivery.tick()
    restarted = EmailDelivery(store, reject, daily_limit=20, clock=lambda: now[0])
    restarted.add(report(line=2))
    restarted.tick()
    assert len(attempts) == 1
    assert restarted.status()['state'] == 'quota_paused'
    assert restarted.status()['pending'] == 2
    now[0] += 86401
    restarted.tick()
    assert len(attempts) == 2


def test_rolling_budget_expires_and_failed_sends_count_conservatively(store):
    now = [100.0]
    delivery = EmailDelivery(store, lambda *args: None, daily_limit=1, clock=lambda: now[0])
    delivery.add(report())
    delivery.tick()
    delivery.add(report(line=2))
    delivery.tick()
    assert delivery.status()['used'] == 1
    now[0] += 86401
    delivery.tick()
    assert delivery.status()['pending'] == 0
    assert delivery.status()['used'] == 1


def test_consecutive_failures_back_off_across_senders_and_reset_after_success(store):
    now = [100.0]

    def fail(*_):
        raise OSError('transient relay failure')

    first = EmailDelivery(store, fail, daily_limit=20, clock=lambda: now[0])
    second = EmailDelivery(store, fail, daily_limit=20, clock=lambda: now[0])
    first.add(report())
    for attempt, delay in enumerate((300, 600, 1200, 2400, 3600, 3600), 1):
        sender = first if attempt % 2 else second
        sender.tick()
        assert store.read()['paused_until'] == now[0] + delay
        assert sender.status()['used'] == attempt
        now[0] += delay - 1
        sender.tick()
        assert sender.status()['used'] == attempt
        now[0] += 1

    second.send = lambda *_: None
    second.tick()
    assert second.status()['pending'] == 0
    first.add(report(line=2))
    first.tick()
    assert store.read()['paused_until'] == now[0] + 300
    assert first.status()['used'] == 8


def test_resend_error_classification_covers_quota_rate_limit_auth_and_config():
    assert classify_failure(EmailDeliveryError(status_code=429, error_name='daily_quota_exceeded')) == (
        'quota_paused', 'Resend 429: email quota exceeded', 86400)
    assert classify_failure(EmailDeliveryError(status_code=429, error_name='monthly_quota_exceeded')) == (
        'quota_paused', 'Resend 429: email quota exceeded', 86400)
    assert classify_failure(EmailDeliveryError(status_code=429, error_name='rate_limit_exceeded', retry_after=900)) == (
        'delivery_failed', 'Resend 429: rate limit exceeded', 900)
    assert classify_failure(EmailDeliveryError(status_code=403, error_name='validation_error')) == (
        'delivery_failed', 'Resend 403: authentication or domain rejected', 3600)
    assert classify_failure(EmailDeliveryError(status_code=503)) == (
        'delivery_failed', 'Resend 503: provider unavailable', 300)
    assert classify_failure(EmailDeliveryError(not_configured=True)) == (
        'delivery_failed', 'Resend API key not configured', 300)


def test_missing_resend_key_does_not_burn_daily_budget_and_recovers_when_configured(store):
    from anteroom.services.error_email_delivery import reserve_direct_send

    now, configured, sent = [100.0], [False], []
    delivery = EmailDelivery(
        store,
        lambda *args: sent.append(args),
        daily_limit=10,
        clock=lambda: now[0],
        is_configured=lambda: configured[0],
    )
    delivery.add(report())
    for step in range(5):
        if step:
            now[0] += 301
        delivery.tick()

    assert sent == []
    assert delivery.status()['used'] == 0
    assert delivery.status()['pending'] == 1
    assert delivery.status()['state'] == 'delivery_failed'
    assert delivery.status()['last_error'] == 'Resend API key not configured'
    assert store.read()['attempts'] == []

    # Direct sends (feedback / database watch) also skip burning budget while unconfigured.
    assert reserve_direct_send(store, 10, clock=lambda: now[0], is_configured=lambda: False) is False
    assert store.read()['attempts'] == []

    # Once the key is configured, delivery resumes immediately without waiting out the 5-minute pause.
    configured[0] = True
    delivery.tick()
    assert len(sent) == 1
    assert delivery.status()['used'] == 1
    assert delivery.status()['pending'] == 0
    assert delivery.status()['state'] == 'ready'
    assert reserve_direct_send(store, 10, clock=lambda: now[0], is_configured=lambda: True) is True
    assert len(store.read()['attempts']) == 2


def test_http_deadline_closes_stalled_connection_before_lease_expires(store, monkeypatch):
    import socket
    import time

    from anteroom.services import error_alerts

    def stall_http_response(listener):
        with listener.accept()[0] as peer:
            peer.settimeout(3)
            # Drain request bytes and hold the socket open with no response until the client aborts.
            while peer.recv(4096):
                pass

    with socket.create_server(('127.0.0.1', 0)) as listener, ThreadPoolExecutor(max_workers=1) as server:
        listener.settimeout(3)
        port = listener.getsockname()[1]
        monkeypatch.setenv('ANTEROOM_RESEND_API_KEY', '_'.join(('re', 'test', '0123456789abcdef')))
        monkeypatch.setattr(error_alerts, 'RESEND_API_URL', f'http://127.0.0.1:{port}/emails')
        monkeypatch.setattr(error_alerts, 'EMAIL_SEND_DEADLINE', 0.2, raising=False)
        relay = server.submit(stall_http_response, listener)
        leases = []

        def send(subject, body):
            state = store.read()
            assert len(state['attempts']) == 1
            leases.append(state['lease_until'])
            error_alerts.send_email(subject, body, timeout=2)

        delivery = EmailDelivery(store, send, daily_limit=10)
        delivery.add(report())
        started = time.monotonic()
        delivery.tick()
        assert time.monotonic() - started < 1.5
        assert time.time() < leases[0]
        relay.result(timeout=3)

    assert store.read()['lease_until'] == 0
    assert delivery.status()['pending'] == 1
    assert delivery.status()['used'] == 1
    assert delivery.status()['last_error'] == 'TimeoutError'


def test_slow_send_does_not_hold_a_connection_or_lose_new_occurrences(store):
    import threading

    entered, finish = threading.Event(), threading.Event()

    def send(*args):
        entered.set()
        assert finish.wait(5)

    delivery = EmailDelivery(store, send, daily_limit=10)
    delivery.add(report())
    with ThreadPoolExecutor(max_workers=1) as executor:
        task = executor.submit(delivery.tick)
        assert entered.wait(5)
        try:
            delivery.add(report())
            delivery.add(report(line=2))
            assert delivery.status()['pending'] == 3
        finally:
            finish.set()
        task.result()
    assert delivery.status()['pending'] == 2


def test_errors_do_not_wait_for_a_warning_with_the_same_fingerprint(store):
    sent = []
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=10)
    delivery.add(report(logging.WARNING))
    delivery.add(report(logging.ERROR))
    delivery.tick()
    assert len(sent) == 1
    assert 'ERROR' in sent[0][0]
    assert delivery.status()['pending'] == 1


def test_operator_storage_is_inaccessible_to_seller_role(store):
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    if store.engine.dialect.name != 'postgresql':
        pytest.skip('Postgres role enforcement')
    with store.engine.begin() as connection:
        connection.execute(text('SET LOCAL ROLE anteroom_seller'))
        with pytest.raises(DBAPIError, match='permission denied'):
            connection.execute(text('SELECT payload FROM error_email_state'))
    with store.engine.begin() as connection:
        assert connection.scalar(text("SELECT relrowsecurity FROM pg_class WHERE oid='error_email_state'::regclass"))
        if connection.scalar(text("SELECT 1 FROM pg_roles WHERE rolname='anteroom_api'")):
            connection.execute(text('SET LOCAL ROLE anteroom_api'))
            assert connection.execute(text('SELECT id FROM error_email_state')).scalar_one() == 1
            assert connection.execute(text('UPDATE error_email_state SET payload=payload WHERE id=1')).rowcount == 1


def test_warning_backlog_is_bounded_per_message_and_waits_for_next_digest(store):
    now, sent = [100.0], []
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=20, clock=lambda: now[0])
    for line in range(25):
        delivery.add(report(logging.WARNING, line=line))
    now[0] += 86400
    delivery.tick()
    delivery.tick()
    assert len(sent) == 1
    assert '20 occurrences' in sent[0][1]
    assert delivery.status()['pending'] == 5
    now[0] += 86400
    delivery.tick()
    assert len(sent) == 2
    assert delivery.status()['pending'] == 0


def test_crash_reservation_survives_restart_and_is_counted_again_on_retry(store):
    class ProcessStopped(BaseException):
        pass

    now, sent = [100.0], []

    def crash(*args):
        raise ProcessStopped()

    delivery = EmailDelivery(store, crash, daily_limit=4, clock=lambda: now[0])
    delivery.add(report())
    with pytest.raises(ProcessStopped):
        delivery.tick()
    restarted = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=4, clock=lambda: now[0])
    restarted.tick()
    assert not sent
    assert restarted.status()['used'] == 1
    now[0] += 121
    restarted.tick()
    assert len(sent) == 1
    assert restarted.status()['used'] == 2
    assert restarted.status()['pending'] == 0


def test_transient_delivery_recovers_without_another_error_arriving(store):
    now, attempts = [100.0], []

    def send(*args):
        attempts.append(args)
        if len(attempts) == 1:
            raise OSError('temporary network failure')

    delivery = EmailDelivery(store, send, daily_limit=4, clock=lambda: now[0])
    delivery.add(report())
    delivery.tick()
    now[0] += 299
    delivery.tick()
    assert len(attempts) == 1
    now[0] += 2
    delivery.tick()
    assert len(attempts) == 2
    assert delivery.status()['state'] == 'ready'
    assert delivery.status()['used'] == 2
    assert delivery.status()['pending'] == 0


@pytest.mark.parametrize('level', [logging.ERROR, logging.WARNING])
def test_unconfigured_budget_preserves_every_unsent_group(store, level):
    delivery = EmailDelivery(store, lambda *args: None, daily_limit=0)
    reports = [report(level, line=line) for line in range(80)]
    reports.append(report(logging.WARNING if level == logging.ERROR else logging.ERROR, line=9999))
    for item in reports:
        delivery.add(item)
    delivery.tick()
    groups = store.read()['groups']
    assert set(groups) == {item['severity'] + ':' + item['fingerprint'] for item in reports}
    assert delivery.status()['pending'] == len(reports)
    assert delivery.status()['state'] == 'needs_budget'


@pytest.mark.parametrize('fail_send', [False, True])
def test_add_during_send_preserves_backlog_and_occurrence_counts(store, fail_send):
    sent = []
    initial = [report(line=line) for line in range(50)]
    added = [report(line=line) for line in range(50, 70)]

    def send(*args):
        sent.append(args)
        for item in added:
            delivery.add(item)
        delivery.add(initial[0])
        if fail_send:
            raise OSError('temporary network failure')

    delivery = EmailDelivery(store, send, daily_limit=10, clock=lambda: 100.0)
    for item in initial:
        delivery.add(item)
    delivery.tick()
    groups = store.read()['groups']
    expected = initial + added if fail_send else [initial[0], *initial[20:], *added]
    assert set(groups) == {item['severity'] + ':' + item['fingerprint'] for item in expected}
    first_key = initial[0]['severity'] + ':' + initial[0]['fingerprint']
    assert groups[first_key]['count'] == (2 if fail_send else 1)
    assert delivery.status()['pending'] == (71 if fail_send else 51)
    assert len(sent) == 1
    assert store.read()['lease_until'] == 0


def test_report_and_status_do_not_select_the_shared_backlog(store):
    from sqlalchemy import event

    delivery = EmailDelivery(store, lambda *args: None, daily_limit=0)
    for line in range(100):
        delivery.add(report(logging.WARNING, line=line))
    statements = []

    def record_query(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith('SELECT'):
            statements.append(statement)

    event.listen(store.engine, 'before_cursor_execute', record_query)
    try:
        delivery.add(report(logging.WARNING, line=1))
        assert delivery.status()['pending'] == 101
        delivery.tick()
    finally:
        event.remove(store.engine, 'before_cursor_execute', record_query)
    assert statements
    assert not any('SELECT error_email_state.payload ' in statement for statement in statements), statements


def test_staggered_repeats_share_one_hourly_digest_across_workers(store):
    now, sent = [100.0], []
    workers = [EmailDelivery(store, lambda *args: sent.append(args), daily_limit=100,
                             clock=lambda: now[0]) for _ in range(8)]
    for line in range(3):
        workers[0].add(report(line=line))
    workers[0].tick()
    for line in range(3):
        now[0] += 300
        workers[0].add(report(line=line))
        workers[0].tick()
    assert len(sent) == 1
    now[0] = 3700
    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(lambda worker: worker.tick(), workers))
    assert len(sent) == 2
    assert '3 occurrences in 3 groups' in sent[-1][1]
    workers[0].add(report())
    now[0] += 901
    workers[-1].tick()
    assert len(sent) == 2
    assert workers[-1].status()['pending'] == 1


def test_new_critical_bypasses_repeat_backlog_without_postponing_digest(store):
    now, sent = [100.0], []
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=100, clock=lambda: now[0])
    for line in range(21):
        delivery.add(report(line=line))
    delivery.tick()
    delivery.tick()
    for line in range(21):
        delivery.add(report(line=line))
    now[0] = 3700
    critical = report(logging.CRITICAL, line=999)
    delivery.add(critical)
    delivery.tick()
    assert critical['location'] in sent[-1][1]
    assert '1 occurrences in 1 groups' in sent[-1][1]
    delivery.tick()
    assert '20 occurrences in 20 groups' in sent[-1][1]
    delivery.tick()
    assert len(sent) == 4
    assert delivery.status()['pending'] == 1
    # New first alerts do not slide the shared repeat deadline forward.
    now[0] = 7000
    another = report(logging.CRITICAL, line=1000)
    delivery.add(another)
    delivery.tick()
    assert another['location'] in sent[-1][1]
    now[0] = 7300
    delivery.tick()
    assert delivery.status()['pending'] == 0


def test_staggered_first_sends_cannot_start_separate_repeat_timers(store):
    now, sent = [100.0], []
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=100, clock=lambda: now[0])
    for line in range(3):
        now[0] = 100.0 + line * 300
        delivery.add(report(line=line))
        delivery.tick()
    assert len(sent) == 3  # New fingerprints remain prompt.
    for line in range(3):
        delivery.add(report(line=line))
    now[0] = 3700
    delivery.tick()
    assert len(sent) == 4
    for at in (4000, 4300):
        now[0] = at
        delivery.tick()
        assert len(sent) == 4
    delivery.add(report(line=0))
    now[0] = 7300
    delivery.tick()
    assert len(sent) == 5
    assert '3 occurrences in 3 groups' in sent[-1][1]
    assert delivery.status()['pending'] == 0


def test_due_warnings_are_not_starved_by_repeats_but_keep_error_reserve(store):
    now, sent = [100.0], []
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=4, clock=lambda: now[0])
    delivery.add(report(logging.WARNING))
    now[0] += 82800
    delivery.add(report())
    delivery.tick()
    delivery.add(report())
    now[0] += 3600
    delivery.tick()
    assert 'Warnings' in sent[-1][0]
    delivery.tick()
    assert delivery.status()['pending'] == 0
    delivery.add(report(logging.WARNING))
    delivery.tick()
    assert len(sent) == 3  # The last slot belongs to errors.
    delivery.add(report(logging.CRITICAL, line=2))
    delivery.tick()
    assert len(sent) == 4
    assert delivery.status()['pending'] == 1


@pytest.mark.parametrize('fail_send', [False, True])
def test_repeat_digest_preserves_arrivals_latest_trace_and_attempts(store, fail_send):
    now, sent = [100.0], []
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=100, clock=lambda: now[0])
    original = report(logging.CRITICAL)
    delivery.add(original)
    delivery.tick()
    delivery.add(original)
    latest = {**original, 'message': 'latest diagnostic', 'stack': 'latest trace'}

    def send(*args):
        sent.append(args)
        delivery.add(latest)
        if fail_send:
            raise OSError('temporary network failure')

    delivery.send = send
    now[0] += 3600
    delivery.tick()
    state = store.read()
    group = state['groups']['CRITICAL:' + original['fingerprint']]
    assert group['count'] == (2 if fail_send else 1)
    assert group['report'] == latest
    assert len(state['attempts']) == 2
    assert state['lease_until'] == 0
    delivery.send = lambda *args: sent.append(args)
    now[0] += 301 if fail_send else 3600
    delivery.tick()
    assert 'latest diagnostic' in sent[-1][1]
    assert 'latest trace' in sent[-1][1]
    assert delivery.status()['pending'] == 0


def test_pending_repeats_do_not_become_first_alerts_after_day_long_pause(store):
    now, sent = [100.0], []
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=100, clock=lambda: now[0])
    delivery.add(report())
    delivery.tick()
    delivery.add(report())
    now[0] += 86401
    with store.transaction() as transaction:
        transaction.state['error_digest_after'] = now[0] + 300
    delivery.tick()
    assert len(sent) == 1
    now[0] += 300
    delivery.tick()
    assert len(sent) == 2


def test_legacy_fifteen_minute_due_time_cannot_bypass_hourly_repeat_policy(store):
    now, sent = [100.0], []
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=100, clock=lambda: now[0])
    original = report()
    delivery.add(original)
    delivery.tick()
    delivery.add(original)
    with store.transaction() as transaction:
        transaction.state.pop('error_digest_after')
        key = 'ERROR:' + original['fingerprint']
        group, last = transaction.get_group(key)
        group['due'] = 1000.0  # Already-queued data from the previous release.
        transaction.put_group(key, group, last)
    now[0] = 1001
    delivery.tick()
    assert len(sent) == 1
    now[0] = 3700
    delivery.tick()
    assert len(sent) == 2


def test_continuous_recurrences_preserve_every_count_with_bounded_mail_volume(store):
    now, sent = [100.0], []
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=100, clock=lambda: now[0])
    for line in range(3):
        delivery.add(report(line=line))
    delivery.tick()
    for minute in range(1, 181):
        now[0] = 100.0 + minute * 60
        for line in range(3):
            delivery.add(report(line=line))
            delivery.tick()
    assert len(sent) == 4  # First alert plus three shared hourly digests.
    assert delivery.status()['pending'] == 2  # Arrivals after the final reservation stay queued.
    assert sum(int(body.split()[0]) for _, body in sent) + delivery.status()['pending'] == 543


def test_crashed_repeat_reservation_preserves_lease_metadata_and_recovery(store):
    class ProcessStopped(BaseException):
        pass

    now, sent = [100.0], []
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=100, clock=lambda: now[0])
    delivery.add(report())
    delivery.tick()
    delivery.add(report())
    with store.transaction() as transaction:
        transaction.state['local_archive_discards'] = {'existing-operation': {'removed': 7}}

    def crash(*args):
        raise ProcessStopped()

    delivery.send = crash
    now[0] += 3600
    with pytest.raises(ProcessStopped):
        delivery.tick()
    restarted = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=100, clock=lambda: now[0])
    restarted.tick()
    assert len(sent) == 1
    assert restarted.status()['used'] == 2
    now[0] += 121
    restarted.tick()
    assert len(sent) == 2
    assert restarted.status()['pending'] == 0
    assert restarted.status()['used'] == 3
    assert store.read()['local_archive_discards'] == {'existing-operation': {'removed': 7}}


def test_outbox_caps_pending_groups_evicts_warnings_for_errors_and_reports_overflow(store):
    now, sent = [100.0], []
    delivery = EmailDelivery(
        store, lambda *args: sent.append(args), daily_limit=10, clock=lambda: now[0], max_pending_groups=3,
    )
    # Fill outbox with 3 distinct warnings.
    w1, w2, w3 = (report(logging.WARNING, line=i) for i in (1, 2, 3))
    delivery.add_many([w1, w1, w2, w3])
    assert len(store.read()['groups']) == 3
    assert delivery.status()['overflow_dropped'] == 0

    # A 4th distinct warning is counted as overflow instead of growing the outbox.
    delivery.add(report(logging.WARNING, line=4))
    assert len(store.read()['groups']) == 3
    assert delivery.status()['overflow_dropped'] == 1

    # Updating an already-queued group still succeeds at the cap.
    delivery.add(w2)
    assert store.read()['groups']['WARNING:' + w2['fingerprint']]['count'] == 2
    assert delivery.status()['overflow_dropped'] == 1

    # An ERROR arriving at the cap evicts the oldest warning (w1, count=2) instead of dropping the error.
    e1 = report(logging.ERROR, line=100)
    delivery.add(e1)
    groups = store.read()['groups']
    assert len(groups) == 3
    assert 'ERROR:' + e1['fingerprint'] in groups
    assert 'WARNING:' + w1['fingerprint'] not in groups
    assert delivery.status()['overflow_dropped'] == 3  # 1 dropped warning + 2 occurrences from evicted w1

    # Sending the next email includes the overflow notice and clears the reported count.
    delivery.tick()
    assert len(sent) == 1
    assert '3 additional alerts were omitted' in sent[0][1]
    assert delivery.status()['overflow_dropped'] == 0


def test_add_many_persists_a_burst_in_one_transaction(store):
    tx_count = 0
    original_tx = store.transaction

    def counted_tx():
        nonlocal tx_count
        tx_count += 1
        return original_tx()

    store.transaction = counted_tx
    delivery = EmailDelivery(store, lambda *args: None, daily_limit=0)
    delivery.add_many([report(logging.ERROR, line=i) for i in range(15)])
    assert tx_count == 1
    assert delivery.status()['pending'] == 15


def test_alert_handler_prefers_errors_over_warnings_when_queue_is_full(store):
    import threading
    from anteroom.services.error_alerts import AlertHandler

    started = threading.Event()
    release = threading.Event()
    seen: list[list[dict]] = []

    class BlockingDelivery:
        def add_many(self, batch):
            seen.append(list(batch))
            started.set()
            release.wait(2)

        def tick(self):
            return None

    h = AlertHandler(lambda *args: None, store=store, daily_limit=0, max_queue=3)
    h.delivery = BlockingDelivery()
    try:
        # First record triggers BlockingDelivery.add_many and parks the worker thread.
        h.emit(logging.LogRecord('anteroom.jobs', logging.WARNING, '/jobs.py', 1, 'w0', (), None))
        assert started.wait(2)
        # Fill the 3-slot in-memory buffer with warnings, then emit a real ERROR.
        for line in (2, 3, 4):
            h.emit(logging.LogRecord('anteroom.jobs', logging.WARNING, '/jobs.py', line, f'w{line}', (), None))
        h.emit(logging.LogRecord('anteroom.jobs', logging.ERROR, '/jobs.py', 99, 'boom', (), None))
        assert h.dropped == 1
        release.set()
    finally:
        h.close()

    all_reports = [item for batch in seen for item in batch]
    assert any(item['severity'] == 'ERROR' and item['message'] == 'boom' for item in all_reports)


@pytest.mark.parametrize('disconnect', [False, True])
def test_alert_handler_drops_only_the_report_that_fails_storage(store, monkeypatch, disconnect):
    import threading

    from anteroom.repositories.error_email import EmailTransaction
    from anteroom.services.error_alerts import AlertHandler

    put_group = EmailTransaction.put_group
    retries = []

    def reject_one(transaction, key, group, last_sent, **issue):
        if group:
            if group['report']['message'] == 'bad data':
                raise ValueError('invalid diagnostic')
            if disconnect and group['report']['message'] == 'after' and not retries:
                raise ConnectionError('lost connection while recovering the batch')
        put_group(transaction, key, group, last_sent, **issue)

    monkeypatch.setattr(EmailTransaction, 'put_group', reject_one)
    delivered = threading.Event()
    messages = []

    def send(_subject, body):
        messages.append(body)
        delivered.set()

    handler = AlertHandler(send, store=store, daily_limit=10)
    try:
        with handler._cond:
            monkeypatch.setattr(handler.stopping, 'wait', retries.append)
            for line, message in enumerate(('before', 'bad data', 'after'), 1):
                handler.emit(logging.LogRecord('anteroom.test', logging.ERROR, '/test.py', line, message, (), None))
        assert delivered.wait(3)
    finally:
        handler.close()
    assert handler.dropped == 1
    assert retries == ([30] if disconnect else [])
    body, = messages
    assert '2 occurrences in 2 groups' in body
    assert 'before' in body and 'after' in body and 'bad data' not in body


def test_error_during_inflight_warning_digest_does_not_evict_leased_warnings_or_break_completion(store):
    now, sent = [100.0], []
    delivery = EmailDelivery(
        store, lambda *args: None, daily_limit=10, clock=lambda: now[0], max_pending_groups=2,
    )
    w1, w2 = report(logging.WARNING, line=1), report(logging.WARNING, line=2)
    delivery.add_many([w1, w2])
    # Advance past the warning digest gate so both warnings are selected and leased.
    now[0] += 86401

    error = report(logging.ERROR, line=99)

    def send_and_add_error(subject, body):
        sent.append((subject, body))
        # While w1 and w2 are leased in flight, an ERROR arrives at the cap.
        delivery.add(error)

    delivery.send = send_and_add_error
    delivery.tick()
    assert len(sent) == 1
    # Both in-flight warnings were reconciled cleanly, lease was released, and
    # the next tick does not duplicate the already-sent warnings.
    assert delivery.status()['pending'] == 0
    assert store.read()['lease_until'] == 0
    assert delivery.status()['overflow_dropped'] == 1

    delivery.send = lambda *args: sent.append(args)
    delivery.tick()
    assert len(sent) == 1


def test_error_recurring_after_24h_before_expire_sent_mails_immediately(store):
    now, sent = [100.0], []
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=10, clock=lambda: now[0])
    first_error = report(logging.ERROR, line=1)
    other_error = report(logging.ERROR, line=2)

    delivery.add(first_error)
    delivery.tick()
    delivery.add(other_error)
    delivery.tick()
    assert len(sent) == 2

    # Just before 24h, another error's repeat digest advances the shared hourly repeat gate.
    now[0] = 100.0 + 86400 - 10
    delivery.add(other_error)
    delivery.tick()
    assert len(sent) == 3

    # Just after 24h, the first error recurs before any worker tick has run expire_sent.
    # Its send history is already expired, so it must mail at once as a first alert.
    now[0] = 100.0 + 86400 + 1
    delivery.add(first_error)
    delivery.tick()
    assert len(sent) == 4


def test_idle_tick_performs_single_read_without_write_transactions(store):
    from sqlalchemy import event

    now, sent = [1000.0], []
    delivery = EmailDelivery(store, lambda *args: sent.append(args), daily_limit=100, clock=lambda: now[0])
    # First tick on a fresh store activates lifecycle once; afterwards idle ticks are pure reads.
    delivery.tick()

    statements: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.strip())

    event.listen(store.engine, 'before_cursor_execute', record)
    try:
        # Completely empty queue: 1 lightweight read, 0 writes or locks.
        delivery.tick()
        assert len(statements) == 1
        assert statements[0].upper().startswith('SELECT')
        assert not any(
            kw in statements[0].upper()
            for kw in ('INSERT', 'UPDATE', 'DELETE', 'FOR UPDATE', 'BEGIN IMMEDIATE')
        )

        # Queued future-due warning and muted error: still 1 lightweight read, 0 writes.
        event.remove(store.engine, 'before_cursor_execute', record)
        delivery.add(report(logging.WARNING, line=1))
        muted = report(logging.ERROR, line=2)
        delivery.add(muted)
        assert store.triage('ERROR', muted['fingerprint'], status='muted')
        statements.clear()
        event.listen(store.engine, 'before_cursor_execute', record)

        delivery.tick()
        assert len(statements) == 1
        assert statements[0].upper().startswith('SELECT')
        assert not any(
            kw in statements[0].upper()
            for kw in ('INSERT', 'UPDATE', 'DELETE', 'FOR UPDATE', 'BEGIN IMMEDIATE')
        )
        assert sent == []
    finally:
        if event.contains(store.engine, 'before_cursor_execute', record):
            event.remove(store.engine, 'before_cursor_execute', record)

    # Once the warning becomes due, tick() delivers promptly.
    now[0] += 86400
    delivery.tick()
    assert len(sent) == 1
    assert 'Warnings' in sent[0][0]


def test_error_sent_webhook_fires_only_for_committed_error_flushes_and_isolates_failures(store):
    from sqlalchemy import select

    now, sent, webhooks = [100.0], [], []
    observed_last_sent: list[float | None] = []

    def on_error_sent(payload):
        webhooks.append(payload)
        # DB transaction must already be committed and unlocked before the webhook runs.
        with store.engine.connect() as conn:
            observed_last_sent.append(conn.scalar(
                select(store.groups.c.last_sent).where(store.groups.c.fingerprint == payload['groups'][0]['fingerprint'])
            ))

    delivery = EmailDelivery(
        store, lambda *args: sent.append(args), daily_limit=10, clock=lambda: now[0], on_error_sent=on_error_sent,
    )
    item = report(logging.ERROR, line=42)
    item['environment']['release'] = 'v0.1.1653-13adae23'
    item['message'] = 'secret seller payload'
    delivery.add(item)
    delivery.tick()

    assert len(sent) == 1
    assert len(webhooks) == 1
    assert observed_last_sent == [100.0]
    payload = webhooks[0]
    assert payload['event'] == 'error_email_sent'
    assert isinstance(payload['delivery_id'], str) and len(payload['delivery_id']) == 32
    assert payload['sent_at'] == 100.0
    assert payload['groups'] == [{
        'fingerprint': f"ERROR:{item['fingerprint']}",
        'last_sent': 100.0,
        'release': 'v0.1.1653-13adae23',
        'count': 1,
        'regressed_from': None,
    }]
    assert 'secret seller payload' not in str(payload)

    # Warnings must never trigger the error webhook.
    delivery.add(report(logging.WARNING, line=43))
    now[0] += 86401
    delivery.tick()
    assert len(sent) == 2
    assert len(webhooks) == 1

    # Failed email sends must not trigger the webhook.
    def fail_send(*_args):
        raise EmailDeliveryError(status_code=503, error_name='unavailable')

    delivery.send = fail_send
    delivery.add(report(logging.ERROR, line=44))
    delivery.tick()
    assert len(webhooks) == 1

    # Webhook failures must never fail email delivery or pause the outbox.
    now[0] += 3601
    delivery.send = lambda *args: sent.append(args)
    delivery.on_error_sent = lambda _payload: (_ for _ in ()).throw(RuntimeError('webhook down'))
    delivery.tick()
    assert len(sent) == 3
    status = delivery.status()
    assert status['state'] == 'ready'
    assert status['last_error'] is None
    assert status['pending'] == 0




