"""Draft lease locks are acquired at commit, not held across a save's slow work."""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, select, update
from sqlalchemy.orm import Session

# Load the app modules up front: lazy imports in another thread can register
# Session listeners while the worker thread commits.
import anteroom.main  # noqa: F401
from anteroom.models.background_task import BackgroundTask, BackgroundTaskEvent
from anteroom.models.conversation import Conversation, Message
from anteroom.services import background_tasks as queue
from anteroom.services import hosted_database, service_context
from test_hosted_service_storage import storage  # noqa: F401
from test_service_context import runtime


def _seed_task(engine, *, status='running', token='lease-token') -> tuple[str, str]:
    conversation_id, task_id = uuid.uuid4().hex, uuid.uuid4().hex
    with Session(engine) as db:
        db.add(Conversation(id=conversation_id, title='Draft'))
        db.add(BackgroundTask(
            id=task_id,
            conversation_id=conversation_id,
            kind='generate',
            status=status,
            payload={},
            lease_token=token if status == 'running' else None,
            leased_until=datetime.now(UTC) + timedelta(minutes=2) if status == 'running' else None,
        ))
        db.commit()
    return conversation_id, task_id


def _claimed_draft(storage):  # noqa: F811
    engine, sessions = storage
    owner = str(uuid.uuid4())
    with sessions(owner)() as db:
        conversation = Conversation(title='Draft')
        db.add(conversation)
        db.commit()
        conversation_id = conversation.id
        task_id = queue.enqueue(db, conversation_id, 'generate', {}).id
    claimed, claimed_owner, token = queue.claim(engine)
    assert (claimed, claimed_owner) == (task_id, owner)
    return engine, sessions, owner, conversation_id, task_id, token


def test_worker_flush_does_not_take_the_lease_lock_until_commit(migrated_engine, monkeypatch):
    conversation_id, task_id = _seed_task(migrated_engine)
    checked = []
    real_check = queue.check_write_lease

    def recording_check(db, tid, token):
        checked.append((tid, token))
        real_check(db, tid, token)

    monkeypatch.setattr(queue, 'check_write_lease', recording_check)

    with Session(migrated_engine) as db:
        db.info['background_lease'] = (task_id, 'lease-token')
        conversation = db.get(Conversation, conversation_id)
        conversation.title = 'Changed during generation'
        hosted_database._mark_background_write(db)
        db.flush()
        assert checked == [], 'A flush must not hold the background_tasks row lock while the save continues'
        hosted_database._check_commit_lease(db)
        assert checked == [(task_id, 'lease-token')]
        hosted_database._check_commit_lease(db)
        assert checked == [(task_id, 'lease-token')], 'A transaction checks its lease once'
        db.commit()

    with Session(migrated_engine) as db:
        assert db.query(Conversation).one().title == 'Changed during generation'


def test_commit_lease_check_rolls_back_a_stale_worker_save(migrated_engine):
    conversation_id, task_id = _seed_task(migrated_engine, status='cancelled')
    with Session(migrated_engine) as db:
        db.info['background_lease'] = (task_id, 'lease-token')
        conversation = db.get(Conversation, conversation_id)
        conversation.title = 'Stale write from a stopped worker'
        hosted_database._mark_background_write(db)
        db.flush()
        with pytest.raises(queue.TaskStopped):
            hosted_database._publish_changes(db)
        db.rollback()

    with Session(migrated_engine) as db:
        assert db.get(Conversation, conversation_id).title == 'Draft'


def test_explicit_lease_check_and_commit_check_take_one_lock(migrated_engine):
    conversation_id, task_id = _seed_task(migrated_engine)
    statements = []

    def record(_connection, _cursor, statement, *_args):
        if 'FROM background_tasks' in statement and 'lease_token' in statement:
            statements.append(statement)

    event.listen(migrated_engine, 'before_cursor_execute', record)
    try:
        with Session(migrated_engine) as db:
            db.info['background_lease'] = (task_id, 'lease-token')
            queue.check_write_lease(db, task_id, 'lease-token')
            conversation = db.get(Conversation, conversation_id)
            conversation.title = 'Saved after an explicit lease check'
            hosted_database._mark_background_write(db)
            hosted_database._publish_changes(db)
            db.commit()
    finally:
        event.remove(migrated_engine, 'before_cursor_execute', record)

    assert len(statements) == 1
    with Session(migrated_engine) as db:
        assert db.get(Conversation, conversation_id).title == 'Saved after an explicit lease check'


def test_savepoint_rollback_forgets_the_lease_check(storage):  # noqa: F811
    engine, sessions, owner, conversation_id, task_id, token = _claimed_draft(storage)
    with sessions(owner)() as db:
        db.info['background_lease'] = (task_id, token)
        conversation = db.get(Conversation, conversation_id)
        conversation.title = 'Outer write from the worker'
        hosted_database._mark_background_write(db)
        try:
            with db.begin_nested():
                hosted_database._mark_background_write(db)
                queue.check_write_lease(db, task_id, token)
                raise RuntimeError('rollback this savepoint')
        except RuntimeError:
            pass
        db.execute(update(BackgroundTask).where(BackgroundTask.id == task_id).values(status='cancelled'))
        with pytest.raises(queue.TaskStopped):
            db.commit()
        db.rollback()
    with sessions(owner)() as db:
        assert db.get(Conversation, conversation_id).title == 'Draft'


def test_cancel_and_conversation_save_do_not_deadlock(storage):  # noqa: F811
    engine, sessions, owner, conversation_id, task_id, token = _claimed_draft(storage)
    flushed, release = threading.Event(), threading.Event()
    errors: list[BaseException] = []
    committed = threading.Event()

    def save():
        try:
            with sessions(owner)() as db:
                db.info['background_lease'] = (task_id, token)
                conversation = db.get(Conversation, conversation_id)
                conversation.title = 'Saved while Stop waits'
                db.flush()
                flushed.set()
                assert release.wait(10), 'test did not release the save'
                db.commit()
                committed.set()
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    save_thread = threading.Thread(target=save, name='draft-save')
    save_thread.start()
    try:
        assert flushed.wait(5), 'save did not flush its conversation update'
        cancel_thread = threading.Thread(
            target=lambda: _cancel(sessions, owner, task_id, errors), name='draft-cancel',
        )
        cancel_thread.start()
        time.sleep(0.3)
        release.set()
        cancel_thread.join(10)
        save_thread.join(10)
    except BaseException:
        release.set()
        cancel_thread = locals().get('cancel_thread')
        if cancel_thread is not None:
            cancel_thread.join(10)
        save_thread.join(10)
        raise
    assert not errors, errors
    assert not save_thread.is_alive() and not cancel_thread.is_alive()
    assert committed.is_set(), 'Conversation save holds its row lock before pausing, so it commits first'
    with sessions(owner)() as db:
        assert db.get(BackgroundTask, task_id).status == 'cancelled'
        assert db.get(Conversation, conversation_id).status == 'draft'


def _cancel(sessions, owner, task_id, errors):
    try:
        with sessions(owner)() as db:
            queue.cancel(db, task_id)
    except BaseException as exc:  # noqa: BLE001 - surfaced by caller
        errors.append(exc)


def test_lease_renewal_does_not_wait_for_post_flush_save_work(storage):  # noqa: F811
    """Deterministic overlap: a save pauses after flushing, renewal must still finish at once."""
    engine, sessions, owner, conversation_id, task_id, token = _claimed_draft(storage)
    flushed, release = threading.Event(), threading.Event()
    errors: list[BaseException] = []
    worker_committed = threading.Event()

    def save():
        try:
            with sessions(owner)() as db:
                db.info['background_lease'] = (task_id, token)
                conversation = db.get(Conversation, conversation_id)
                conversation.title = 'Saved while the lease renewed'
                db.flush()
                flushed.set()
                assert release.wait(10), 'test did not release the save'
                db.commit()
                worker_committed.set()
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    save_thread = threading.Thread(target=save, name='draft-save')
    save_thread.start()
    try:
        assert flushed.wait(5), 'save did not reach its post-flush pause'
        with sessions(owner)() as db:
            before = db.get(BackgroundTask, task_id).leased_until

        def renew():
            try:
                with service_context.use(replace(runtime(owner), session_factory=sessions(owner))):
                    queue.renew(task_id, token)
            except BaseException as exc:  # noqa: BLE001 - surfaced below
                errors.append(exc)

        started = time.monotonic()
        renew_thread = threading.Thread(target=renew, name='draft-renew')
        renew_thread.start()
        renew_thread.join(2.0)
        elapsed = time.monotonic() - started
        renewed_while_paused = not renew_thread.is_alive()
        release.set()
        renew_thread.join(10)
        save_thread.join(10)
    except BaseException:
        release.set()
        save_thread.join(10)
        raise

    assert not errors, errors
    assert renewed_while_paused, 'Lease renewal waited for the save transaction after its flush'
    assert elapsed < 1.5, f'Lease renewal took {elapsed:.2f}s while a save was paused after flush'
    assert worker_committed.is_set()
    with sessions(owner)() as db:
        task = db.get(BackgroundTask, task_id)
        assert task.status == 'running'
        assert task.leased_until > before
        assert db.get(Conversation, conversation_id).title == 'Saved while the lease renewed'


def test_cancelled_task_rolls_back_a_worker_save_paused_after_flush(storage):  # noqa: F811
    engine, sessions, owner, conversation_id, task_id, token = _claimed_draft(storage)
    flushed, release = threading.Event(), threading.Event()
    outcome: list[str] = []

    def save():
        try:
            with sessions(owner)() as db:
                db.info['background_lease'] = (task_id, token)
                db.add(Message(conversation_id=conversation_id, role='assistant', text='stale worker message'))
                db.flush()
                flushed.set()
                assert release.wait(10), 'test did not release the save'
                try:
                    db.commit()
                    outcome.append('committed')
                except queue.TaskStopped as exc:
                    outcome.append(type(exc).__name__)
                    db.rollback()
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            outcome.append(f'unexpected: {type(exc).__name__}: {exc}')

    save_thread = threading.Thread(target=save, name='draft-save')
    save_thread.start()
    try:
        assert flushed.wait(5), 'save did not reach its post-flush pause'

        def cancel():
            with sessions(owner)() as db:
                queue.cancel(db, task_id)

        cancel_thread = threading.Thread(target=cancel, name='draft-cancel')
        cancel_thread.start()
        cancel_thread.join(5.0)
        cancelled_while_paused = not cancel_thread.is_alive()
        release.set()
        cancel_thread.join(10)
        save_thread.join(10)
    except BaseException:
        release.set()
        save_thread.join(10)
        raise

    assert cancelled_while_paused, 'Cancellation waited for the save transaction after its flush'
    assert outcome == ['TaskStopped'], outcome
    with sessions(owner)() as db:
        assert db.get(BackgroundTask, task_id).status == 'cancelled'
        assert db.scalars(select(Message.id).where(Message.conversation_id == conversation_id)).all() == []


def test_overlapping_draft_saves_and_lease_ops_stay_below_timeout(storage):  # noqa: F811
    """Overlapping saves with slow post-flush work never stall renewals or lease checks."""
    engine, sessions, owner, conversation_id, task_id, token = _claimed_draft(storage)
    errors: list[BaseException] = []
    renew_latencies: list[float] = []
    check_latencies: list[float] = []
    saves = 4

    def save(index: int):
        try:
            with sessions(owner)() as db:
                db.info['background_lease'] = (task_id, token)
                db.add(Message(conversation_id=conversation_id, role='assistant', text=f'save {index}'))
                db.flush()
                # Stand-in for the rest of a real save transaction (validation,
                # quality accounting, related reads) after its first flush.
                time.sleep(0.2)
                db.commit()
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    def renew():
        try:
            with service_context.use(replace(runtime(owner), session_factory=sessions(owner))):
                for _ in range(6):
                    started = time.monotonic()
                    queue.renew(task_id, token)
                    renew_latencies.append(time.monotonic() - started)
                    time.sleep(0.02)
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    def append():
        try:
            with service_context.use(replace(runtime(owner), session_factory=sessions(owner))):
                for index in range(6):
                    started = time.monotonic()
                    queue.append_events(task_id, token, [f'data: progress {index}\n\n'])
                    check_latencies.append(time.monotonic() - started)
                    time.sleep(0.02)
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=save, args=(index,), name=f'draft-save-{index}') for index in range(saves)]
    threads += [threading.Thread(target=renew, name='draft-renew'),
                threading.Thread(target=append, name='draft-check')]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    assert all(not thread.is_alive() for thread in threads)
    assert not errors, errors
    assert renew_latencies and check_latencies
    assert max(renew_latencies) < 2.0, f'renew max {max(renew_latencies):.2f}s'
    assert max(check_latencies) < 2.0, f'lease check max {max(check_latencies):.2f}s'
    with sessions(owner)() as db:
        assert db.get(BackgroundTask, task_id).status == 'running'
        messages = db.scalars(select(Message.id).where(Message.conversation_id == conversation_id)).all()
        assert len(messages) == saves
        events = db.scalars(select(BackgroundTaskEvent.id).where(BackgroundTaskEvent.task_id == task_id)).all()
        assert len(events) == 6
