from concurrent.futures import ThreadPoolExecutor
import asyncio
import threading
from unittest.mock import MagicMock

import pytest

from test_hosted_drafts import cloud, headers  # noqa: F401
from test_seller_ownership import migration_engine  # noqa: F401
from test_seller_sessions import USER_ID, jwks, signing_keys  # noqa: F401
from anteroom.services import hosted_read_snapshots as snapshots
from anteroom.services.service_context import ServiceContext, use


def context(owner):
    return ServiceContext(owner, MagicMock(), MagicMock(), MagicMock(), MagicMock())


def test_shared_build_survives_disconnect_and_keeps_sellers_separate(monkeypatch):
    cache = snapshots.SellerReadSnapshots()
    entered, release, checked = threading.Event(), threading.Event(), threading.Event()
    versions, builds = [], []

    def version(owner, _name):
        versions.append(owner.seller_id)
        if len(versions) >= 10:
            checked.set()
        return 1

    def load(owner, read):
        builds.append(owner.seller_id)
        entered.set()
        assert release.wait(5)
        return {'owner': owner.seller_id}

    monkeypatch.setattr(snapshots, '_version', version)
    monkeypatch.setattr(snapshots, '_load', load)

    async def run():
        with use(context('alice')):
            first = asyncio.create_task(cache.read('inventory', lambda db: None))
            assert await asyncio.to_thread(entered.wait, 3)
            peers = [asyncio.create_task(cache.read('inventory', lambda db: None)) for _ in range(9)]
            try:
                assert await asyncio.to_thread(checked.wait, 3)
                first.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await first
            finally:
                release.set()
            assert await asyncio.gather(*peers) == [{'owner': 'alice'}] * 9
            assert builds == ['alice']
        with use(context('bob')):
            assert await cache.read('inventory', lambda db: None) == {'owner': 'bob'}
        assert builds == ['alice', 'bob']

    asyncio.run(run())


def test_change_during_build_is_not_cached_and_failed_reads_can_retry(monkeypatch):
    from fastapi import HTTPException
    from sqlalchemy.exc import SQLAlchemyError

    cache = snapshots.SellerReadSnapshots()
    versions = [0]
    monkeypatch.setattr(snapshots, '_version', lambda *_: versions[0])
    monkeypatch.setattr(snapshots, '_load', lambda owner, read: read(owner))

    def changing(_db):
        versions[0] += 1
        return 'older snapshot'

    def broken(_db):
        raise SQLAlchemyError('private diagnostic')

    async def run():
        with use(context('alice')):
            assert await cache.read('inventory', changing) == 'older snapshot'
            assert not cache.completed
            assert await cache.read('inventory', lambda db: 'fresh') == 'fresh'
            with pytest.raises(HTTPException) as error:
                await cache.read('analytics', broken)
            assert error.value.status_code == 503
            assert 'private diagnostic' not in error.value.detail
            assert await cache.read('analytics', lambda db: 'retried') == 'retried'
            assert not cache.pending

    asyncio.run(run())


def test_time_based_reads_refresh_without_rebuilding_unchanged_inventory(monkeypatch):
    cache = snapshots.SellerReadSnapshots()
    clock, builds = [0], []
    monkeypatch.setattr(snapshots, '_version', lambda *_: 1)
    monkeypatch.setattr(snapshots, 'monotonic', lambda: clock[0])

    def load(owner, read):
        builds.append(True)
        return len(builds)

    monkeypatch.setattr(snapshots, '_load', load)

    async def run():
        with use(context('alice')):
            assert await cache.read('inventory', lambda db: None) == 1
            assert await cache.read('still_listed', lambda db: None, refresh_seconds=60) == 2
            clock[0] = 61
            assert await cache.read('inventory', lambda db: None) == 1
            assert await cache.read('still_listed', lambda db: None, refresh_seconds=60) == 3

    asyncio.run(run())


def test_inventory_refreshes_share_work_until_the_seller_data_changes(cloud, signing_keys, monkeypatch):  # noqa: F811
    from anteroom.services import inventory_analytics

    client, _engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/drafts', headers=alice, json={'title': 'Original tee'}).json()['id']
    # Finish one-time archive/settlement work before measuring ordinary reads.
    assert client.get('/api/conversations', headers=alice).status_code == 200
    assert client.get('/api/conversations', headers=alice).status_code == 200
    original = inventory_analytics.read_analytics_inputs
    calls = []

    def read(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(inventory_analytics, 'read_analytics_inputs', read)
    with ThreadPoolExecutor(max_workers=8) as executor:
        responses = list(executor.map(lambda _: client.get('/api/conversations', headers=alice), range(8)))
    assert [response.status_code for response in responses] == [200] * 8
    assert not calls, 'Unchanged inventory must reuse the already-computed seller snapshot'
    client.app.state.seller_reads.completed.clear()
    with ThreadPoolExecutor(max_workers=8) as executor:
        responses = list(executor.map(lambda _: client.get('/api/conversations', headers=alice), range(8)))
    assert [response.status_code for response in responses] == [200] * 8
    assert len(calls) == 1, 'Concurrent cold reads must share one inventory build'
    assert client.patch(f'/api/conversations/{identity}', headers=alice, json={'title': 'Edited tee'}).status_code == 200
    fresh = client.get('/api/conversations', headers=alice)
    assert fresh.json()[0]['title'] == 'Edited tee'
    assert len(calls) == 2, 'A committed change must rebuild the snapshot'


def test_hosted_attention_uses_the_snapshot_cache_until_something_changes(request, monkeypatch):
    from anteroom.services import home_dashboard

    client, _engine = request.getfixturevalue("cloud")
    keys = request.getfixturevalue("signing_keys")
    alice = headers(keys)
    monkeypatch.setitem(snapshots.REBUILD_SECONDS, 'attention', 0.0)
    original = home_dashboard.attention_inbox
    calls: list[int] = []

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(home_dashboard, 'attention_inbox', counted)
    first = client.get('/api/home/attention', headers=alice)
    assert first.status_code == 200, first.text
    assert len(calls) == 1
    second = client.get('/api/home/attention', headers=alice)
    assert second.status_code == 200
    assert second.json() == first.json()
    assert len(calls) == 1, 'unchanged attention must come from the snapshot'
    assert client.post('/api/drafts', headers=alice, json={'title': 'New attention item'}).status_code == 201
    changed = client.get('/api/home/attention', headers=alice)
    assert changed.status_code == 200
    assert len(calls) == 2, 'a committed change must rebuild the attention snapshot'


def test_busy_membership_changes_the_version_but_lease_renewals_do_not(cloud, signing_keys):  # noqa: F811
    from datetime import UTC, datetime, timedelta
    from sqlalchemy.orm import Session

    from anteroom.models.background_task import BackgroundTask
    from anteroom.services.hosted_context import for_seller

    client, engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/drafts', headers=alice, json={'title': 'Busy tee'}).json()['id']
    owner = for_seller(USER_ID)
    idle = snapshots._version(owner, 'inventory')
    # The trusted worker also uses SQL outside SellerDatabaseSession. Cache
    # correctness cannot depend exclusively on ORM feed notifications.
    with Session(engine) as db:
        task = BackgroundTask(user_id=USER_ID, conversation_id=identity, kind='chat', payload={})
        db.add(task)
        db.commit()
        task_id = task.id
    busy = snapshots._version(owner, 'inventory')
    assert busy != idle
    with Session(engine) as db:
        task = db.get(BackgroundTask, task_id)
        task.status = 'running'
        task.leased_until = datetime.now(UTC) + timedelta(minutes=2)
        db.commit()
    assert snapshots._version(owner, 'inventory') == busy
    with Session(engine) as db:
        db.get(BackgroundTask, task_id).status = 'cancelled'
        db.commit()
    assert snapshots._version(owner, 'inventory') == idle


def test_version_check_uses_one_statement(cloud, signing_keys):  # noqa: F811
    from sqlalchemy import event

    from anteroom.services.hosted_context import for_seller

    _client, engine = cloud
    owner = for_seller(USER_ID)
    snapshots._version(owner, 'inventory')
    statements: list[str] = []

    def record(_conn, _cursor, statement, *_args):
        if 'seller_changes' in statement or 'background_tasks' in statement:
            statements.append(statement)

    event.listen(engine, 'before_cursor_execute', record)
    try:
        snapshots._version(owner, 'inventory')
    finally:
        event.remove(engine, 'before_cursor_execute', record)
    assert len(statements) == 1, statements
    assert 'seller_changes' in statements[0] and 'background_tasks' in statements[0]


def test_inventory_read_keeps_a_draft_busy_on_another_process(cloud, signing_keys):  # noqa: F811
    from datetime import UTC, datetime, timedelta
    from sqlalchemy.orm import Session

    from anteroom.models.background_task import BackgroundTask
    from anteroom.models.conversation import Conversation

    client, engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/drafts', headers=alice, json={'title': 'Generating tee'}).json()['id']
    with Session(engine) as db:
        db.get(Conversation, identity).status = 'in_progress'
        db.add(BackgroundTask(user_id=USER_ID, conversation_id=identity, kind='generate', status='running',
                              leased_until=datetime.now(UTC) + timedelta(minutes=2)))
        db.commit()

    response = client.get('/api/conversations', headers=alice)
    assert response.status_code == 200, response.text
    assert response.json()[0]['status'] == 'in_progress'
    with Session(engine) as db:
        assert db.get(Conversation, identity).status == 'in_progress'


def timed(read):
    """Run one snapshot read the way a request does; return its slow-line fields."""
    from anteroom.services import request_timing

    async def run():
        fields = {}
        token = request_timing._details.set(fields)
        try:
            return await read(), fields
        finally:
            request_timing._details.reset(token)
    return run()


def test_slow_line_separates_waiting_on_a_discarded_build_from_rebuilding(monkeypatch):
    # The second tab observed a commit the older build had not started with.
    cache = snapshots.SellerReadSnapshots()
    versions, checks, entered, release = [0], [], threading.Event(), threading.Event()

    def version(_owner, _name):
        checks.append(True)
        return versions[0]

    def load(owner, read):
        if read == 'committing':
            entered.set()
            assert release.wait(5)
            versions[0] += 1
        return ['row'] * 11

    monkeypatch.setattr(snapshots, '_version', version)
    monkeypatch.setattr(snapshots, '_load', load)

    async def run():
        with use(context('alice')):
            first = asyncio.create_task(timed(lambda: cache.read('inventory', 'committing')))
            assert await asyncio.to_thread(entered.wait, 3)
            versions[0] += 1
            second = asyncio.create_task(timed(lambda: cache.read('inventory', 'plain')))
            while len(checks) < 2:
                await asyncio.sleep(0.001)
            # The second tab is now waiting on the first build.
            await asyncio.sleep(0.05)
            release.set()
            (_rows, built), (_again, waited) = await first, await second
            (_cached, hit) = await timed(lambda: cache.read('inventory', 'plain'))
        return built, waited, hit

    built, waited, hit = asyncio.run(run())
    assert {key: built[key] for key in ('checks', 'waits', 'stale_peers', 'builds', 'uncached', 'rows_le')} == {
        'checks': 1, 'waits': 0, 'stale_peers': 0, 'builds': 1, 'uncached': 1, 'rows_le': 100}
    assert {key: waited[key] for key in ('checks', 'waits', 'stale_peers', 'builds', 'uncached')} == {
        'checks': 2, 'waits': 1, 'stale_peers': 1, 'builds': 1, 'uncached': 0}
    assert waited['wait_ms'] >= 40
    assert {key: hit[key] for key in ('checks', 'waits', 'builds', 'build_total_ms', 'rows_le')} == {
        'checks': 1, 'waits': 0, 'builds': 0, 'build_total_ms': 0, 'rows_le': 0}
    # Same field names whatever happened, all numeric except the fixed read
    # name and pool use: alert grouping strips digits, so one route stays one
    # group and no seller or listing detail reaches the line.
    assert list(built) == list(waited) == list(hit)
    for fields in (built, waited, hit):
        assert fields['snapshot'] == 'inventory'
        assert all(isinstance(value, int) for key, value in fields.items()
                   if key not in ('snapshot', 'pool_start', 'pool_end'))
        assert 'alice' not in repr(fields)


def test_parallel_reads_share_a_build_even_when_writes_keep_it_out_of_cache(monkeypatch):
    cache = snapshots.SellerReadSnapshots()
    entered, release = threading.Event(), threading.Event()
    checks, builds = [], []
    version = [0]

    def check(_owner, _name):
        return version[0]

    in_thread = snapshots._in_thread

    async def track_check(function, *args):
        result = await in_thread(function, *args)
        if function is check:
            checks.append(True)
        return result

    def load(_owner, _read):
        builds.append(True)
        entered.set()
        assert release.wait(5)
        version[0] += 1
        return 'inventory'

    monkeypatch.setattr(snapshots, '_version', check)
    monkeypatch.setattr(snapshots, '_load', load)
    monkeypatch.setattr(snapshots, '_in_thread', track_check)

    async def run():
        with use(context('alice')):
            first = asyncio.create_task(cache.read('inventory', lambda _: None))
            assert await asyncio.to_thread(entered.wait, 3)
            peers = [asyncio.create_task(cache.read('inventory', lambda _: None)) for _ in range(5)]
            try:
                async with asyncio.timeout(3):
                    while len(checks) < 6:
                        await asyncio.sleep(0.001)
            finally:
                release.set()
            assert await asyncio.gather(first, *peers) == ['inventory'] * 6
            assert not cache.completed
            assert len(builds) == 1
            assert await cache.read('inventory', lambda _: None) == 'inventory'
            assert len(builds) == 2

    asyncio.run(run())


def test_load_splits_connection_database_and_assembly_time_and_counts_commits(monkeypatch):
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session

    engine = create_engine('sqlite://')
    clock = [0.0]
    monkeypatch.setattr(snapshots, 'perf_counter', lambda: clock[0])
    owner = ServiceContext('alice', lambda: Session(engine), MagicMock(), MagicMock(), MagicMock())

    def read(db):
        clock[0] += 2  # status corrections, then a commit
        db.execute(text('select 1'))
        db.commit()
        clock[0] += 3  # remaining reads, then the connection is released
        db.execute(text('select 1'))
        db.close()
        clock[0] += 4  # response assembly without a connection
        return ['row']

    phases = {}
    token = snapshots._build_phases.set(phases)
    try:
        assert snapshots._load(owner, read) == ['row']
    finally:
        snapshots._build_phases.reset(token)
    assert phases == {'commits': 1, 'connect': 0.0, 'db': 5.0, 'assemble': 4.0}


def test_inventory_slow_line_reports_a_real_seller_build(cloud, signing_keys, monkeypatch, caplog):  # noqa: F811
    import logging
    import re

    from sqlalchemy.orm import Session

    from anteroom import database
    from anteroom.models.conversation import Conversation
    from anteroom.services import request_timing
    from anteroom.services.hosted_database import SellerDatabaseSession

    client, engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/drafts', headers=alice, json={'title': 'Phase tee'}).json()['id']
    # Finish one-time archive/settlement work before measuring ordinary reads.
    assert client.get('/api/conversations', headers=alice).status_code == 200
    assert client.get('/api/conversations', headers=alice).status_code == 200
    sessions, original = [], snapshots._watch

    def watch(db, phases):
        sessions.append((type(db), db.get_bind() is database.engine))
        original(db, phases)

    monkeypatch.setattr(snapshots, '_watch', watch)
    monkeypatch.setattr(request_timing, 'SLOW_SECONDS', 0)
    # A leftover busy label with nothing generating: the inventory build's
    # status reconcile corrects it and commits. Written outside the seller
    # session, so no feed row; drop the cached snapshot to force a build.
    with Session(engine) as db:
        db.get(Conversation, identity).status = 'in_progress'
        db.commit()
    client.app.state.seller_reads.completed.clear()

    def fields():
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger=request_timing.__name__):
            assert client.get('/api/conversations', headers=alice).status_code == 200
        [line] = [record.getMessage() for record in caplog.records
                  if record.name == request_timing.__name__ and ' /api/conversations ' in record.getMessage()]
        assert identity not in line and USER_ID not in line
        return dict(field.split('=') for field in line.split()[6:])

    corrected, rebuilt, hit = fields(), fields(), fields()
    # The real build ran on a seller session bound to the engine whose pool
    # the line reports.
    assert sessions == [(SellerDatabaseSession, True), (SellerDatabaseSession, True)]
    # Tests run on NullPool; hosted runs a DiagnosticQueuePool (see the next test).
    size = getattr(engine.pool, 'size', None)
    pool = rf'\d+/{size()}' if callable(size) else '0/0'
    for line in (corrected, rebuilt, hit):
        assert line['snapshot'] == 'inventory'
        assert re.fullmatch(pool, line['pool_start']) and re.fullmatch(pool, line['pool_end'])
    # The correction's commit moved the change vector, so that build was not
    # cached and the next read built again without committing.
    assert (corrected['builds'], corrected['uncached'], corrected['rows_le']) == ('1', '1', '10')
    assert int(corrected['build_commits']) >= 1
    assert (rebuilt['builds'], rebuilt['uncached'], rebuilt['build_commits']) == ('1', '0', '0')
    assert (hit['builds'], hit['waits'], hit['build_total_ms']) == ('0', '0', '0')
    for step in snapshots.INVENTORY_STEPS:
        assert int(rebuilt[f'inv_{step}_ms']) >= 0
        assert int(rebuilt[f'inv_{step}_orm_calls']) >= 0
        assert hit[f'inv_{step}_ms'] == hit[f'inv_{step}_orm_calls'] == '0'
    assert int(rebuilt['inv_conversations_orm_calls']) == 1
    assert int(rebuilt['inv_covers_orm_calls']) == 1
    assert rebuilt['inv_assemble_orm_calls'] == '0'
    for line in (corrected, rebuilt):
        phases = [int(line[f'build_{phase}_ms']) for phase in ('connect', 'db', 'assemble', 'recheck')]
        assert all(value >= 0 for value in phases)
        assert sum(phases) <= int(line['build_total_ms']) + len(phases)  # rounding


def test_pool_use_reads_the_hosted_queue_pool_without_a_query(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    from anteroom.database_pool import DiagnosticQueuePool

    hosted = create_engine('sqlite://', poolclass=DiagnosticQueuePool, pool_size=3, max_overflow=2)
    monkeypatch.setattr('anteroom.database.engine', hosted)
    assert snapshots._pool_use() == '0/3'
    with hosted.connect():
        assert snapshots._pool_use() == '1/3'
    assert snapshots._pool_use() == '0/3'
    monkeypatch.setattr('anteroom.database.engine', create_engine('sqlite://', poolclass=NullPool))
    assert snapshots._pool_use() == '0/0'


def test_snapshot_step_counts_are_parameter_free_and_removed_after_failure(monkeypatch):
    from sqlalchemy import create_engine, select, literal
    from sqlalchemy.orm import Session

    phases = {}
    token = snapshots._build_phases.set(phases)
    clock = iter((1.0, 1.25, 2.0, 2.5))
    monkeypatch.setattr(snapshots, 'perf_counter', lambda: next(clock))
    engine = create_engine('sqlite://')
    try:
        with Session(engine) as db:
            with snapshots.snapshot_step(db, 'conversations'):
                assert db.scalar(select(literal('private seller title'))) == 'private seller title'
            with pytest.raises(RuntimeError, match='private failure'):
                with snapshots.snapshot_step(db, 'covers'):
                    db.scalar(select(literal('private photo id')))
                    raise RuntimeError('private failure')
            db.scalar(select(literal('later private value')))
        assert phases == {'step_conversations_ms': 250, 'step_conversations_orm_calls': 1,
                          'step_covers_ms': 500, 'step_covers_orm_calls': 1}
        assert 'private' not in repr(phases)
    finally:
        snapshots._build_phases.reset(token)
        engine.dispose()


def test_snapshot_step_is_inert_outside_a_snapshot_build():
    with snapshots.snapshot_step(None, 'analytics'):
        pass
    phases = {}
    token = snapshots._build_phases.set(phases)
    try:
        with snapshots.snapshot_step(None, 'private dynamic name'):
            pass
        assert phases == {}
    finally:
        snapshots._build_phases.reset(token)


@pytest.mark.parametrize('snapshot,step,prefix', [('inventory', 'listings', 'inv')])
def test_step_diagnostics_follow_shared_build_and_reset_on_cache_hit(monkeypatch, snapshot, step, prefix):
    from dataclasses import replace
    from sqlalchemy import create_engine, literal, select
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import NullPool

    engine = create_engine('sqlite://', poolclass=NullPool)

    owner = replace(context('private seller identity'), session_factory=sessionmaker(engine))
    cache, reports = snapshots.SellerReadSnapshots(), []
    monkeypatch.setattr(snapshots, '_version', lambda *_: 1)
    monkeypatch.setattr(snapshots, 'note', lambda **fields: reports.append(fields))

    def read(db):
        with snapshots.snapshot_step(db, step):
            return db.scalar(select(literal('private listing contents')))

    async def run():
        with use(owner):
            assert await cache.read(snapshot, read) == 'private listing contents'
            assert await cache.read(snapshot, read) == 'private listing contents'

    try:
        asyncio.run(run())
        built, hit = reports
        assert built[f'{prefix}_{step}_orm_calls'] == 1
        assert built[f'{prefix}_covers_orm_calls'] == 0
        assert all(value == 0 for key, value in hit.items() if key.startswith(f'{prefix}_'))
        assert 'private' not in repr(reports)
    finally:
        engine.dispose()


def test_snapshot_step_parallel_sessions_do_not_mix_diagnostics():
    from sqlalchemy import create_engine, literal, select
    from sqlalchemy.orm import Session

    def run(calls):
        engine = create_engine('sqlite://')
        phases = {}
        token = snapshots._build_phases.set(phases)
        try:
            with Session(engine) as db, snapshots.snapshot_step(db, 'analytics'):
                for _ in range(calls):
                    db.scalar(select(literal('private parameter')))
            return phases['step_analytics_orm_calls']
        finally:
            snapshots._build_phases.reset(token)
            engine.dispose()

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert list(workers.map(run, (1, 3))) == [1, 3]


def test_open_screens_share_one_still_listed_read_per_seller(cloud, signing_keys, monkeypatch):  # noqa: F811
    from anteroom.services import sale_delist_followup
    from test_hosted_drafts import BOB

    client, _engine = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    version, checks, asked, reads = snapshots._version, [], threading.Event(), []

    def counted(owner, name):
        checks.append(True)
        if len(checks) >= 6:
            asked.set()
        return version(owner, name)

    monkeypatch.setattr(snapshots, '_version', counted)

    def still_listed(db):
        reads.append(True)
        # Hold the read until every open screen has asked for it.
        asked.wait(3)
        return [{'saleId': f'sale-{len(reads)}'}]

    monkeypatch.setattr(sale_delist_followup, 'still_listed', still_listed)
    with ThreadPoolExecutor(max_workers=6) as executor:
        responses = list(executor.map(
            lambda _: client.get('/api/marketplace-sales/still-listed', headers=alice), range(6)))
    assert [response.status_code for response in responses] == [200] * 6
    assert len(reads) == 1, 'Concurrent still-listed requests must share one database read'
    assert all(response.json() == responses[0].json() for response in responses)
    assert responses[0].json() == {'items': [{'saleId': 'sale-1'}], 'autodelist': False}
    # Another seller never receives the first seller's result.
    other = client.get('/api/marketplace-sales/still-listed', headers=bob)
    assert other.json()['items'] == [{'saleId': 'sale-2'}]
    assert len(reads) == 2


def test_a_burst_of_changes_rebuilds_once_per_interval_for_every_open_client(monkeypatch):
    cache = snapshots.SellerReadSnapshots()
    interval = 0.2
    monkeypatch.setattr(snapshots, 'REBUILD_SECONDS', {'inventory': interval})
    version, builds, late = [0], [], []
    monkeypatch.setattr(snapshots, '_version', lambda *_: version[0])

    def load(_owner, _read):
        builds.append(version[0])
        return version[0]

    monkeypatch.setattr(snapshots, '_load', load)

    async def run():
        loop = asyncio.get_running_loop()
        with use(context('alice')):
            async def upload():
                # Fifty photos, one commit every 20 ms.
                for _ in range(50):
                    version[0] += 1
                    await asyncio.sleep(0.02)

            async def screen(writer):
                # Every open tab and phone asks again after each change it hears about.
                while not writer.done():
                    asked = version[0]
                    if await cache.read('inventory', lambda db: None) < asked:
                        late.append(asked)
                    await asyncio.sleep(0.01)

            started = loop.time()
            writer = asyncio.create_task(upload())
            await asyncio.gather(writer, *(screen(writer) for _ in range(4)))
            # The read after the last change sees it.
            assert await cache.read('inventory', lambda db: None) == 50
            return loop.time() - started

    elapsed = asyncio.run(run())
    assert not late, 'No answer may be older than the request that asked for it'
    assert len(builds) <= elapsed / interval + 2, (len(builds), elapsed)
    assert len(builds) < 15
    # A burst that ends is built once more, with nothing waiting after it.
    assert builds[-1] == 50


def test_the_interval_holds_one_seller_and_never_another(monkeypatch):
    cache = snapshots.SellerReadSnapshots()
    monkeypatch.setattr(snapshots, 'REBUILD_SECONDS', {'inventory': 30})
    version, builds = [0], []
    monkeypatch.setattr(snapshots, '_version', lambda owner, _name: (owner.seller_id, version[0]))
    monkeypatch.setattr(snapshots, '_load', lambda owner, _read: builds.append(owner.seller_id) or owner.seller_id)

    async def run():
        with use(context('alice')):
            assert await cache.read('inventory', lambda db: None) == 'alice'
        version[0] += 1
        with use(context('alice')):
            held = asyncio.create_task(cache.read('inventory', lambda db: None))
            await asyncio.sleep(0.05)
            assert not held.done()
        with use(context('bob')):
            assert await asyncio.wait_for(cache.read('inventory', lambda db: None), 1) == 'bob'
        held.cancel()

    asyncio.run(run())
    assert builds == ['alice', 'bob']


def test_a_failed_build_holds_no_one(monkeypatch):
    from fastapi import HTTPException

    cache = snapshots.SellerReadSnapshots()
    monkeypatch.setattr(snapshots, 'REBUILD_SECONDS', {'analytics': 30})
    monkeypatch.setattr(snapshots, '_version', lambda *_: 1)
    monkeypatch.setattr(snapshots, '_load', lambda owner, read: read(owner))

    def refused(_db):
        raise HTTPException(400, 'Unknown analytics range')

    async def run():
        with use(context('alice')):
            for _ in range(2):
                with pytest.raises(HTTPException):
                    await asyncio.wait_for(cache.read('analytics:soon', refused), 1)
            assert await asyncio.wait_for(cache.read('analytics:soon', lambda db: 'figures'), 1) == 'figures'

    asyncio.run(run())


def test_read_response_returns_etag_304_and_isolates_sellers(monkeypatch):
    from starlette.requests import Request

    cache = snapshots.SellerReadSnapshots()
    version = {'alice': (('listings', 'v1'), ()), 'bob': (('listings', 'v1'), ())}
    builds = []
    monkeypatch.setattr(snapshots, '_version', lambda owner, _name: version[owner.seller_id])
    monkeypatch.setattr(snapshots, '_load', lambda owner, read: read(owner))

    def req(if_none_match: str | None = None) -> Request:
        headers = [(b'if-none-match', if_none_match.encode())] if if_none_match else []
        return Request({'type': 'http', 'method': 'GET', 'path': '/api/conversations', 'headers': headers})

    def load(owner):
        builds.append(owner.seller_id)
        return [{'id': f'{owner.seller_id}-1', 'v': version[owner.seller_id][0][1]}]

    async def run():
        with use(context('alice')):
            first = await cache.read_response(req(), 'inventory', load)
            assert first.status_code == 200
            assert first.headers['cache-control'] == 'no-store'
            etag = first.headers['etag']
            assert len(builds) == 1

            # Repeat with matching ETag returns 304 and empty body without rebuilding.
            second = await cache.read_response(req(etag), 'inventory', load)
            assert second.status_code == 304
            assert second.body == b''
            assert second.headers['etag'] == etag
            assert len(builds) == 1

            # Repeat without If-None-Match reuses pre-serialized JSON bytes.
            third = await cache.read_response(req(), 'inventory', load)
            assert third.status_code == 200
            assert third.body == first.body
            assert len(builds) == 1

        # Seller Bob with Alice's ETag must never receive 304 or Alice's bytes.
        with use(context('bob')):
            bob_resp = await cache.read_response(req(etag), 'inventory', load)
            assert bob_resp.status_code == 200
            assert b'bob-1' in bob_resp.body
            assert bob_resp.headers['etag'] != etag

        # Version bump invalidates Alice's ETag immediately.
        version['alice'] = (('listings', 'v2'), ())
        with use(context('alice')):
            updated = await cache.read_response(req(etag), 'inventory', load)
            assert updated.status_code == 200
            assert b'v2' in updated.body
            assert updated.headers['etag'] != etag

    asyncio.run(run())


def test_read_response_changes_etag_when_refresh_seconds_payload_changes_without_version_bump(monkeypatch):
    from starlette.requests import Request

    cache = snapshots.SellerReadSnapshots()
    now = [100.0]
    day_state = ['day-1']
    builds: list[str] = []

    monkeypatch.setattr(snapshots, 'monotonic', lambda: now[0])
    monkeypatch.setattr(snapshots, '_version', lambda _owner, _name: (('home', 'v1'), ()))
    monkeypatch.setattr(snapshots, '_load', lambda owner, fn: fn(owner))

    def load(_owner):
        builds.append(day_state[0])
        return {'today': day_state[0]}

    def req(if_none_match: str | None = None) -> Request:
        raw_headers = [(b'if-none-match', if_none_match.encode())] if if_none_match else []
        return Request({'type': 'http', 'method': 'GET', 'path': '/api/home', 'headers': raw_headers})

    async def run():
        with use(context('alice')):
            first = await cache.read_response(req(), 'home', load, refresh_seconds=60.0)
            assert first.status_code == 200
            assert b'day-1' in first.body
            etag1 = first.headers['etag']
            assert len(builds) == 1

            # Within refresh_seconds: 304 without rebuilding.
            now[0] = 130.0
            cached_304 = await cache.read_response(req(etag1), 'home', load, refresh_seconds=60.0)
            assert cached_304.status_code == 304
            assert cached_304.headers['etag'] == etag1
            assert len(builds) == 1

            # refresh_seconds expires with the SAME DB version, but time-based payload changed.
            now[0] = 200.0
            day_state[0] = 'day-2'
            refreshed = await cache.read_response(req(etag1), 'home', load, refresh_seconds=60.0)
            assert refreshed.status_code == 200
            assert b'day-2' in refreshed.body
            etag2 = refreshed.headers['etag']
            assert etag2 != etag1
            assert len(builds) == 2

            # Subsequent poll with the old ETag still gets 200 + day-2; new ETag gets 304.
            stale_poll = await cache.read_response(req(etag1), 'home', load, refresh_seconds=60.0)
            assert stale_poll.status_code == 200
            assert b'day-2' in stale_poll.body
            assert stale_poll.headers['etag'] == etag2

            fresh_poll = await cache.read_response(req(etag2), 'home', load, refresh_seconds=60.0)
            assert fresh_poll.status_code == 304
            assert fresh_poll.headers['etag'] == etag2
            assert len(builds) == 2

            # If refresh_seconds expires again and payload is unchanged, returns 304 with etag2.
            now[0] = 300.0
            unchanged = await cache.read_response(req(etag2), 'home', load, refresh_seconds=60.0)
            assert unchanged.status_code == 304
            assert unchanged.headers['etag'] == etag2
            assert len(builds) == 3

            # Clearing completed invalidates serialized cache so cold reads rebuild.
            cache.completed.clear()
            cold = await cache.read_response(req(), 'home', load, refresh_seconds=60.0)
            assert cold.status_code == 200
            assert len(builds) == 4

    asyncio.run(run())


def test_read_response_tolerates_lru_eviction_during_version_probe(monkeypatch):
    from starlette.requests import Request

    cache = snapshots.SellerReadSnapshots()
    evict_next = [False]

    def version(_owner, _name):
        if evict_next[0]:
            # Simulate another seller's build evicting this entry while _version runs.
            cache.completed.clear()
            cache.serialized.clear()
        return (('inventory', 'v1'), ())

    monkeypatch.setattr(snapshots, '_version', version)
    monkeypatch.setattr(snapshots, '_load', lambda owner, fn: fn(owner))

    def req(if_none_match: str | None = None) -> Request:
        raw_headers = [(b'if-none-match', if_none_match.encode())] if if_none_match else []
        return Request({'type': 'http', 'method': 'GET', 'path': '/api/conversations', 'headers': raw_headers})

    async def run():
        with use(context('alice')):
            first = await cache.read_response(req(), 'inventory', lambda _owner: [{'id': '1'}])
            assert first.status_code == 200
            etag = first.headers['etag']

            # Eviction mid-version-probe on a 304 fast-path must not raise KeyError.
            evict_next[0] = True
            resp_304 = await cache.read_response(req(etag), 'inventory', lambda _owner: [{'id': '1'}])
            assert resp_304.status_code == 304
            assert resp_304.headers['etag'] == etag

            # Repopulate and test eviction mid-version-probe on a 200 cached-bytes fast-path.
            evict_next[0] = False
            warm = await cache.read_response(req(), 'inventory', lambda _owner: [{'id': '1'}])
            assert warm.status_code == 200

            evict_next[0] = True
            resp_200 = await cache.read_response(req(), 'inventory', lambda _owner: [{'id': '1'}])
            assert resp_200.status_code == 200
            assert resp_200.body == first.body

    asyncio.run(run())


def test_idle_snapshots_are_evicted_from_lru_head_while_active_snapshots_stay_cached(monkeypatch):
    cache = snapshots.SellerReadSnapshots()
    clock, builds = [0.0], []
    monkeypatch.setattr(snapshots, '_version', lambda *_: 1)
    monkeypatch.setattr(snapshots, 'monotonic', lambda: clock[0])

    def load(owner, _read):
        builds.append(owner.seller_id)
        return len(builds)

    monkeypatch.setattr(snapshots, '_load', load)

    async def run():
        with use(context('alice')):
            assert await cache.read('inventory', lambda db: None) == 1
        with use(context('bob')):
            assert await cache.read('inventory', lambda db: None) == 2

        # Alice keeps polling before IDLE_TTL_SECONDS; Bob goes idle.
        clock[0] = snapshots.IDLE_TTL_SECONDS * 0.6
        with use(context('alice')):
            assert await cache.read('inventory', lambda db: None) == 1

        # Past IDLE_TTL_SECONDS since Bob's last read (and since Alice's built_at):
        # Alice's active snapshot stays cached without thrashing, while Bob's is swept.
        clock[0] = snapshots.IDLE_TTL_SECONDS + 1.0
        with use(context('alice')):
            assert await cache.read('inventory', lambda db: None) == 1
        assert ('bob', 'inventory') not in cache.completed
        assert ('alice', 'inventory') in cache.completed

        # Writing a new snapshot also sweeps entries that went idle past IDLE_TTL_SECONDS.
        clock[0] += snapshots.IDLE_TTL_SECONDS + 1.0
        with use(context('carol')):
            assert await cache.read('inventory', lambda db: None) == 3
        assert list(cache.completed) == [('carol', 'inventory')]

        # refresh_seconds still honors built_at rather than last_accessed.
        with use(context('carol')):
            assert await cache.read('still_listed', lambda db: None, refresh_seconds=60) == 4
            clock[0] += 40.0
            assert await cache.read('still_listed', lambda db: None, refresh_seconds=60) == 4
            clock[0] += 21.0
            assert await cache.read('still_listed', lambda db: None, refresh_seconds=60) == 5

    asyncio.run(run())
    assert builds == ['alice', 'bob', 'carol', 'carol', 'carol']


def test_read_response_refreshes_idle_ttl_and_evicts_idle_serialized_payloads(monkeypatch):
    from starlette.requests import Request

    cache = snapshots.SellerReadSnapshots()
    clock, builds = [0.0], []
    monkeypatch.setattr(snapshots, '_version', lambda *_: (('listings', 'v1'), ()))
    monkeypatch.setattr(snapshots, 'monotonic', lambda: clock[0])

    def load(owner, _read):
        builds.append(owner.seller_id)
        return [{'owner': owner.seller_id, 'build': len(builds)}]

    monkeypatch.setattr(snapshots, '_load', load)

    def req(if_none_match: str | None = None) -> Request:
        raw_headers = [(b'if-none-match', if_none_match.encode())] if if_none_match else []
        return Request({'type': 'http', 'method': 'GET', 'path': '/api/conversations', 'headers': raw_headers})

    async def run():
        with use(context('alice')):
            alice_resp = await cache.read_response(req(), 'inventory', lambda db: None)
            alice_etag = alice_resp.headers['etag']
        with use(context('bob')):
            await cache.read_response(req(), 'inventory', lambda db: None)

        # Alice polls via read_response fast-path before IDLE_TTL_SECONDS; Bob goes idle.
        clock[0] = snapshots.IDLE_TTL_SECONDS * 0.6
        with use(context('alice')):
            hit = await cache.read_response(req(alice_etag), 'inventory', lambda db: None)
            assert hit.status_code == 304

        # Past IDLE_TTL_SECONDS since Bob's last read: Bob's completed AND serialized
        # entries are evicted while Alice stays warm on the 304 fast-path.
        clock[0] = snapshots.IDLE_TTL_SECONDS + 1.0
        with use(context('alice')):
            still_warm = await cache.read_response(req(alice_etag), 'inventory', lambda db: None)
            assert still_warm.status_code == 304
        assert ('bob', 'inventory') not in cache.completed
        assert ('bob', 'inventory') not in cache.serialized
        assert ('alice', 'inventory') in cache.completed
        assert ('alice', 'inventory') in cache.serialized

    asyncio.run(run())
    assert builds == ['alice', 'bob']
