"""An idle draft worker leaves the queue alone until a task is committed to it."""
import asyncio
import threading
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import MetaData, Table, select, text, update
from sqlalchemy.orm import Session

from test_seller_ownership import migration_config, migration_engine  # noqa: F401
from test_task_signals import ALICE, BOB, hosted, running_task, wait_until  # noqa: F401
from anteroom.database import Base, load_models, make_engine
from anteroom.models.assistant import AssistantThread
from anteroom.models.background_task import BackgroundTask
from anteroom.models.conversation import Conversation, new_id
from anteroom.models.seller_change import SellerChange
from anteroom.services import background_tasks as queue, background_worker, schema_migrations, task_signals
from anteroom.services.hosted_database import SellerDatabaseSession


@asynccontextmanager
async def running_worker(monkeypatch, engine, claim):
    """``serve`` with ``claim`` counted and claimed tasks recorded instead of run."""
    claims, started = [], []

    def counted(bind):
        claims.append(time.monotonic())
        return claim(bind)

    async def run_claimed(task_id, *_claimed, **_kwargs):
        started.append(task_id)

    monkeypatch.setattr(background_worker.queue, 'claim', counted)
    monkeypatch.setattr(background_worker, 'run_claimed', run_claimed)
    stopping = threading.Event()
    worker = asyncio.create_task(background_worker.serve(engine, stopping))
    try:
        yield claims, started
        stopping.set()
        await asyncio.wait_for(worker, 1)
    finally:
        stopping.set()
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


def test_an_idle_worker_barely_reads_the_queue(monkeypatch):
    async def scenario():
        async with running_worker(monkeypatch, None, lambda _engine: None) as (claims, _started):
            await asyncio.sleep(1.5)
        return len(claims)

    # Polling every 0.25 s read the queue about six times in this window.
    assert asyncio.run(scenario()) == 1


def test_an_idle_worker_reads_again_after_the_fallback(monkeypatch):
    monkeypatch.setattr(task_signals, 'FALLBACK_S', .5)
    jobs = []

    async def scenario():
        async with running_worker(monkeypatch, None, lambda _engine: jobs.pop() if jobs else None) as (claims, started):
            await wait_until(lambda: claims)
            jobs.append(('unannounced', ALICE, 'lease'))  # queued with nothing to announce it
            await wait_until(lambda: started == ['unannounced'], 2)

    asyncio.run(scenario())


def test_a_worker_whose_listener_is_down_reads_as_often_as_open_streams(monkeypatch):
    monkeypatch.setattr(task_signals, 'FALLBACK_S', 30.0)
    jobs = []
    # Nothing listens on port 1, so this process never hears another's notice.
    signals = task_signals.start('postgresql+psycopg://nobody@127.0.0.1:1/none')

    async def scenario():
        async with running_worker(monkeypatch, None, lambda _engine: jobs.pop() if jobs else None) as (claims, started):
            await wait_until(lambda: claims)
            jobs.append(('unheard', ALICE, 'lease'))
            await wait_until(lambda: started == ['unheard'], 1.5)

    try:
        assert not signals.connected
        asyncio.run(scenario())
    finally:
        task_signals.stop()


def _enqueue_draft(db):
    conversation = Conversation(title='Coat')
    db.add(conversation)
    db.commit()
    return queue.enqueue(db, conversation.id, 'chat', {}).id


def _ask_assistant(db):
    thread = AssistantThread()
    db.add(thread)
    db.flush()
    task = queue.add_answer(db, thread.id, {'question': 'What sold?'})
    db.commit()
    return task.id


@pytest.mark.parametrize('submit', [_enqueue_draft, _ask_assistant])
def test_a_task_queued_in_this_process_starts_at_once(tmp_path, monkeypatch, submit):
    monkeypatch.setattr(task_signals, 'FALLBACK_S', 30.0)
    load_models()
    engine = make_engine(f"sqlite:///{tmp_path / 'queue.db'}")
    Base.metadata.create_all(engine)

    def claim(bind):
        # The real claim is a Postgres function.
        with Session(bind) as db:
            task = db.scalar(select(BackgroundTask).where(BackgroundTask.status == 'queued'))
            if task is None:
                return None
            task.status = 'running'
            db.commit()
            return task.id, ALICE, 'lease'

    def submit_task():
        with Session(engine) as db:
            return submit(db)

    async def scenario():
        async with running_worker(monkeypatch, engine, claim) as (claims, started):
            await wait_until(lambda: claims)
            await asyncio.sleep(.3)
            began = time.monotonic()
            task_id = await asyncio.to_thread(submit_task)
            await wait_until(lambda: started == [task_id], 5)
            return time.monotonic() - began

    try:
        assert asyncio.run(scenario()) < 1
    finally:
        engine.dispose()


def _insert_as_another_process(engine, kind):
    """Commit a queued task without this process's queue code, as the web Machine does for the worker."""
    with SellerDatabaseSession(user_id=ALICE, bind=engine) as db:
        if kind == 'assistant':
            thread = AssistantThread()
            db.add(thread)
            db.flush()
            task = BackgroundTask(kind=kind, assistant_thread_id=thread.id, payload={})
        else:
            conversation = Conversation(title='Coat')
            db.add(conversation)
            db.flush()
            task = BackgroundTask(kind=kind, conversation_id=conversation.id, payload={})
        db.add(task)
        db.commit()
        return task.id


@pytest.mark.parametrize('kind', ['generate', 'assistant'])
def test_a_task_queued_by_another_process_wakes_the_worker(hosted, monkeypatch, kind):  # noqa: F811
    # The fallback is far away, so only a notice can explain a prompt start.
    monkeypatch.setattr(task_signals, 'FALLBACK_S', 30.0)
    signals = task_signals.start(hosted.url)
    claim = queue.claim

    async def scenario():
        await wait_until(lambda: signals.connected)
        async with running_worker(monkeypatch, hosted, claim) as (claims, started):
            await wait_until(lambda: claims)
            await asyncio.sleep(.5)
            seen = len(claims)
            await asyncio.sleep(1.5)
            idle = len(claims) - seen
            began = time.monotonic()
            task_id = await asyncio.to_thread(_insert_as_another_process, hosted, kind)
            await wait_until(lambda: started == [task_id], 5)
            return idle, time.monotonic() - began

    idle, woke = asyncio.run(scenario())
    assert idle == 0
    assert woke < 1


def test_a_queue_notice_sweeps_an_expired_lease_after_upgrading(engine_at_revision, monkeypatch):
    from anteroom.database import engine as application_engine

    if application_engine.dialect.name != 'postgresql':
        pytest.skip('Task notices need Postgres')
    engine = engine_at_revision('b4e2d9c71a05')
    # Seed through the historical tables: the current Conversation model names
    # columns added by later revisions (edit_flag_reason).
    with Session(engine) as db:
        conversations = Table("conversations", MetaData(), autoload_with=db.connection())
        draft_id = db.execute(
            conversations.insert().values(id=new_id(), title="Coat", status="draft", user_id=BOB)
            .returning(conversations.c.id)
        ).scalar_one()
        db.add(BackgroundTask(user_id=BOB, conversation_id=draft_id, kind="generate"))
        db.commit()
    interrupted_id, claimed_owner, _token = queue.claim(engine)
    assert claimed_owner == BOB
    listings_changed = select(SellerChange.changed_at).where(
        SellerChange.user_id == BOB, SellerChange.topic == 'listings',
    )
    # The schema is still at an old revision, so row security for seller tables
    # added since is not installed yet; prepare the task as the owner, as running_task does.
    changed_before = datetime(2026, 1, 1, tzinfo=UTC)
    with Session(engine) as db:
        assert db.execute(
            update(conversations)
            .where(conversations.c.id == draft_id, conversations.c.user_id == BOB)
            .values(status="in_progress")
        ).rowcount == 1
        db.add(SellerChange(user_id=BOB, topic='listings', changed_at=changed_before))
        db.commit()
        assert db.scalar(listings_changed) == changed_before

    schema_migrations.ensure_schema(engine)
    monkeypatch.setattr(task_signals, 'FALLBACK_S', 30.0)
    signals = task_signals.start(engine.url)
    idle = threading.Event()
    claim = queue.claim

    def observe_claim(bind):
        claimed = claim(bind)
        if claimed is None:
            idle.set()
        return claimed

    def expire_lease():
        with engine.begin() as db:
            db.execute(update(BackgroundTask).where(BackgroundTask.id == interrupted_id)
                       .values(leased_until=text("now() - interval '1 minute'")))

    async def scenario():
        await wait_until(lambda: signals.connected)
        async with running_worker(monkeypatch, engine, observe_claim) as (_claims, started):
            await wait_until(idle.is_set)
            await asyncio.to_thread(expire_lease)
            task_id = await asyncio.to_thread(_insert_as_another_process, engine, 'chat')
            await wait_until(lambda: started == [task_id], 5)

    try:
        asyncio.run(scenario())
    finally:
        task_signals.stop()

    with SellerDatabaseSession(user_id=BOB, bind=engine) as db:
        interrupted = db.get(BackgroundTask, interrupted_id)
        assert interrupted.status == 'failed'
        assert interrupted.lease_token is None
        assert db.get(Conversation, draft_id).status == 'draft'
        assert db.scalar(listings_changed) > changed_before


def test_a_missed_queue_notice_only_delays_the_start_until_the_fallback(hosted, monkeypatch):  # noqa: F811
    monkeypatch.setattr(task_signals, 'FALLBACK_S', 1.0)
    signals = task_signals.start(hosted.url)
    claim = queue.claim

    async def scenario():
        await wait_until(lambda: signals.connected)
        monkeypatch.setattr(task_signals, 'queued', lambda: None)
        async with running_worker(monkeypatch, hosted, claim) as (claims, started):
            await wait_until(lambda: claims)
            task_id = await asyncio.to_thread(_insert_as_another_process, hosted, 'chat')
            await wait_until(lambda: started == [task_id], 3)

    asyncio.run(scenario())


def test_the_queue_notice_carries_nothing_and_fires_once_per_transaction(hosted):  # noqa: F811
    import psycopg

    with psycopg.connect(task_signals.listen_url(hosted.url), autocommit=True) as listener:
        listener.execute(f'LISTEN {task_signals.QUEUE_CHANNEL}')
        with SellerDatabaseSession(user_id=ALICE, bind=hosted) as db:
            for _ in range(2):
                conversation = Conversation(title='Coat')
                db.add(conversation)
                db.flush()
                db.add(BackgroundTask(kind='chat', conversation_id=conversation.id, payload={}))
            db.commit()
        # Claiming changes a status; that is not new work.
        assert queue.claim(hosted) is not None
        notices = [notice.payload for notice in listener.notifies(timeout=1)]
    assert notices == ['']


@pytest.mark.parametrize('role', ['web', 'worker'])
def test_each_hosted_process_listens_on_postgres(monkeypatch, role):
    from anteroom.database import engine
    from anteroom.hosted import create_app

    if engine.dialect.name != 'postgresql':
        pytest.skip('Task notices need Postgres')
    listening = []

    async def worker(_engine, stopping):
        while not stopping.is_set():
            await asyncio.sleep(.01)

    async def no_schedulers(*_args):
        pass

    monkeypatch.setenv('ANTEROOM_BACKGROUND_WORKER', '1')
    monkeypatch.setenv('ANTEROOM_PROCESS_ROLE', role)
    monkeypatch.setattr(task_signals, 'start', lambda url: listening.append(url))
    monkeypatch.setattr(background_worker, 'serve', worker)
    monkeypatch.setattr('anteroom.services.process_handoff.lead', no_schedulers)
    with TestClient(create_app('https://example.supabase.co')):
        pass
    assert listening == [engine.url]
