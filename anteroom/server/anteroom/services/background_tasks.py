"""Durable queue for draft generation, draft chat and assistant answers, with fenced worker leases."""
from __future__ import annotations

import uuid

from sqlalchemy import and_, delete, event, func, insert, or_, select, text, update
from sqlalchemy.orm import aliased
from fastapi import HTTPException

from anteroom.models.background_task import BackgroundTask, BackgroundTaskEvent
from anteroom.models.conversation import Conversation, new_id
from anteroom.services.service_context import current

DRAFT_KINDS = frozenset({'generate', 'chat'})
ASSISTANT = 'assistant'
ACTIVE = ('queued', 'running')
# How often a running task stores its progress. Each store is a short
# transaction on a shared pooled connection, and wakes every open stream on the
# task (services/task_signals.py), which then reads it. Streams and the idle
# draft worker also read this often while that notice listener is down.
EVENT_INTERVAL = .5
# After this long, a task with no sign of worker progress can release its draft.
UNCLAIMED_LIMIT_S = 300
WORKER_UNAVAILABLE = 'The draft worker is unavailable; try again shortly.'


class TaskLeaseExpired(RuntimeError):
    def __init__(self):
        super().__init__('This task no longer owns the draft. Refresh to see its saved state.')


class TaskStopped(TaskLeaseExpired):
    """The seller stopped the task: an expected end, not a failure."""


def _lost(db, task_id):
    if db.scalar(select(BackgroundTask.status).where(BackgroundTask.id == task_id)) == 'cancelled':
        return TaskStopped()
    return TaskLeaseExpired()


def require_idle(db, conversation_id):
    # Share the submission lock so a manual save cannot race a queued task.
    if db.scalar(select(Conversation.id).where(Conversation.id == conversation_id).with_for_update()) is None:
        raise HTTPException(404, 'Listing not found')
    if db.scalar(select(BackgroundTask.id).where(
            BackgroundTask.conversation_id == conversation_id, BackgroundTask.status.in_(ACTIVE)).limit(1)):
        raise HTTPException(409, 'Wait for the draft task to finish, or stop it before editing.',
                            headers={'X-Anteroom-Reason': 'draft_busy'})


def check_idle(db, conversation_id):
    """Unlocked pre-check before slow I/O; pair with require_idle inside the short commit transaction."""
    if db.scalar(select(Conversation.id).where(Conversation.id == conversation_id)) is None:
        raise HTTPException(404, 'Listing not found')
    if db.scalar(select(BackgroundTask.id).where(
            BackgroundTask.conversation_id == conversation_id, BackgroundTask.status.in_(ACTIVE)).limit(1)):
        raise HTTPException(409, 'Wait for the draft task to finish, or stop it before editing.',
                            headers={'X-Anteroom-Reason': 'draft_busy'})


def draft_payload(db, conversation_id, text='', attachments=()):
    """The inputs a draft task checks again before it starts, so a changed draft is never overwritten."""
    from anteroom.repositories.queries import ConversationRepo
    from anteroom.services.listing_generate import photo_fingerprint

    repo = ConversationRepo(db)
    row = repo.get(conversation_id)
    return {'revision_id': repo.current_revision_id(conversation_id) or '',
            'photos': photo_fingerprint(repo.get_photos(conversation_id)), 'notes': (row.notes if row else '') or '',
            'text': text, 'attachments': list(attachments)}


def _wake_worker_on_commit(db):
    """Start this process's idle worker when the new task commits.

    Another process's worker hears it from Postgres (services/task_signals.py).
    """
    from anteroom.services import task_signals

    event.listen(db, 'after_commit', lambda _session: task_signals.queued(), once=True)


def enqueue(db, conversation_id, kind, payload):
    if kind not in DRAFT_KINDS:
        raise ValueError('Only draft generation and chat may enter the background queue')
    # A conversation lock serializes submissions across tabs and Machines.
    row = db.scalar(select(Conversation).where(Conversation.id == conversation_id).with_for_update())
    if row is None:
        raise HTTPException(404, 'Listing not found')
    existing = db.scalar(select(BackgroundTask).where(
        BackgroundTask.conversation_id == conversation_id, BackgroundTask.status.in_(ACTIVE)))
    if existing is not None:
        raise HTTPException(409, 'Wait for the current draft task to finish')
    task = BackgroundTask(
        id=new_id(),
        user_id=row.user_id,
        conversation_id=conversation_id,
        kind=kind,
        payload=payload,
    )
    if kind == 'generate':
        from anteroom.services import subscriptions

        subscriptions.charge_ai_listing(db, conversation_id, reference_id=task.id)
    db.add(task)
    _wake_worker_on_commit(db)
    db.commit()
    return task


def claim(engine):
    """Called by the trusted worker, before entering the claimed seller scope."""
    token = str(uuid.uuid4())
    with engine.begin() as connection:
        row = connection.execute(text('SELECT * FROM anteroom_private.claim_background_task(:token)'),
                                 {'token': token}).first()
    return (row.task_id, row.owner_id, token) if row else None


def _sessions():
    context = current()
    if context is None:
        raise RuntimeError('Background work requires a verified seller context')
    return context.session_factory


def renew(task_id, token):
    with _sessions()() as db:
        # Lease metadata is not a listing edit. Broadcasting each heartbeat
        # makes every open device refetch its editor while generation runs.
        db.info['quiet_changes'] = True
        changed = db.execute(update(BackgroundTask).where(
            BackgroundTask.id == task_id, BackgroundTask.status == 'running',
            BackgroundTask.lease_token == token, BackgroundTask.leased_until > func.now(),
        ).values(leased_until=func.now() + text("interval '2 minutes'"), updated_at=func.now())).rowcount
        db.commit()
        if changed != 1:
            raise _lost(db, task_id)


def _lock_conversation(db, conversation_id):
    """Lock the draft before the task row so commits match worker save order.

    ``FOR NO KEY UPDATE`` serializes against a worker's conversation update
    without blocking a message insert's foreign-key ``KEY SHARE`` lock.
    """
    if conversation_id is not None:
        db.scalar(
            select(Conversation.id).where(Conversation.id == conversation_id)
            .with_for_update(key_share=True)
        )


def finish(task_id, token, *, error=None):
    with _sessions()() as db:
        target = db.execute(
            select(BackgroundTask.conversation_id).where(BackgroundTask.id == task_id)
        ).first()
        _lock_conversation(db, target.conversation_id if target is not None else None)
        finished = db.execute(update(BackgroundTask).where(
            BackgroundTask.id == task_id, BackgroundTask.status == 'running',
            BackgroundTask.lease_token == token, BackgroundTask.leased_until > func.now(),
        ).values(status='failed' if error else 'completed', error=error,
                 lease_token=None, leased_until=None, updated_at=func.now())
            .returning(BackgroundTask.id, BackgroundTask.conversation_id, BackgroundTask.kind, BackgroundTask.user_id)).first()
        if finished is None:
            db.rollback()
            raise _lost(db, task_id)
        if finished.conversation_id is not None:
            db.execute(update(Conversation).where(Conversation.id == finished.conversation_id, Conversation.status == 'in_progress')
                       .values(status='draft'))
        if error is not None and finished.kind == 'generate' and finished.conversation_id is not None:
            from anteroom.services import subscriptions

            subscriptions.refund_ai_listing(db, finished.conversation_id, finished.id, user_id=finished.user_id)
        # The task has settled; drop the lease marker so this terminal commit
        # announces `listings` once to every open tab.
        db.info.pop('background_lease', None)
        db.commit()


def expire_unclaimed(db, task_id):
    """Free a long-queued draft if its seller's worker has stopped making progress.

    A worker claim and this transition cannot both update the same queued task.
    """
    peer = aliased(BackgroundTask)
    worker_progress = select(peer.id).where(
        peer.user_id == BackgroundTask.user_id,
        or_(
            and_(peer.status == 'running', peer.leased_until > func.now()),
            # A slot may be between finishing one draft and claiming the next.
            and_(peer.status == 'completed', peer.updated_at > func.now() - text("interval '2 minutes'")),
        ),
    ).correlate(BackgroundTask).exists()
    target = db.execute(
        select(BackgroundTask.conversation_id).where(BackgroundTask.id == task_id)
    ).first()
    _lock_conversation(db, target.conversation_id if target is not None else None)
    expired = db.execute(update(BackgroundTask).where(
        BackgroundTask.id == task_id, BackgroundTask.status == 'queued',
        BackgroundTask.created_at < func.now() - text(f"interval '{UNCLAIMED_LIMIT_S} seconds'"),
        ~worker_progress,
    ).values(status='failed', error=WORKER_UNAVAILABLE, updated_at=func.now())
        .returning(BackgroundTask.conversation_id, BackgroundTask.kind, BackgroundTask.user_id)).first()
    if expired is not None and expired.conversation_id is not None:
        db.execute(update(Conversation).where(Conversation.id == expired.conversation_id, Conversation.status == 'in_progress')
                   .values(status='draft'))
    if expired is not None and expired.kind == 'generate' and expired.conversation_id is not None:
        from anteroom.services import subscriptions

        subscriptions.refund_ai_listing(db, expired.conversation_id, task_id, user_id=expired.user_id)
    db.commit()
    return expired is not None


def cancel(db, task_id):
    row = db.scalar(
        select(BackgroundTask).where(BackgroundTask.id == task_id)
    )
    if row is None:
        raise HTTPException(404, 'Task not found')
    _lock_conversation(db, row.conversation_id)
    row = db.scalar(
        select(BackgroundTask)
        .where(BackgroundTask.id == task_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise HTTPException(404, 'Task not found')
    if row.status in ACTIVE:
        was_queued = row.status == 'queued'
        row.status, row.lease_token, row.leased_until = 'cancelled', None, None
        db.execute(update(Conversation).where(Conversation.id == row.conversation_id, Conversation.status == 'in_progress')
                   .values(status='draft'))
        if was_queued and row.kind == 'generate' and row.conversation_id is not None:
            from anteroom.services import subscriptions

            subscriptions.refund_ai_listing(db, row.conversation_id, row.id, user_id=row.user_id)
        db.commit()
    return row


def check_write_lease(db, task_id, token):
    # Called in the writing transaction. Cancellation/expiry and the last save
    # serialize on this lock, so a replaced worker cannot keep writing later.
    valid = db.scalar(select(BackgroundTask.id).where(
        BackgroundTask.id == task_id, BackgroundTask.status == 'running',
        BackgroundTask.lease_token == token, BackgroundTask.leased_until > func.now(),
    ).with_for_update())
    if valid is None:
        raise _lost(db, task_id)
    # SellerDatabaseSession checks again at commit unless this transaction
    # already holds the lease lock (services/hosted_database._check_commit_lease).
    db.info['background_lease_checked'] = (task_id, token)


def _add_events(db, task_id, frames):
    """Insert ``frames`` after the task's last event, in one statement.

    The caller holds the task's row lock (check_write_lease), so no other
    writer numbers events for it meanwhile. A Core insert does not flush, so
    SellerDatabaseSession.before_flush neither checks the lease nor assigns
    the owner here: the caller checks the lease, and row security checks the
    owner given below.
    """
    if not frames:
        return
    last = (select(func.coalesce(func.max(BackgroundTaskEvent.sequence), 0))
            .where(BackgroundTaskEvent.task_id == task_id).scalar_subquery())
    db.execute(insert(BackgroundTaskEvent).values([
        {'id': new_id(), 'user_id': db.user_id, 'task_id': task_id, 'sequence': last + offset, 'data': frame}
        for offset, frame in enumerate(frames, 1)
    ]))


def append_events(task_id, token, frames):
    if not frames:
        return
    with _sessions()() as db:
        check_write_lease(db, task_id, token)
        _add_events(db, task_id, frames)
        db.commit()


def delete_history(db, conversation_id):
    require_idle(db, conversation_id)
    task_ids = select(BackgroundTask.id).where(BackgroundTask.conversation_id == conversation_id)
    db.execute(delete(BackgroundTaskEvent).where(BackgroundTaskEvent.task_id.in_(task_ids)))
    db.execute(delete(BackgroundTask).where(BackgroundTask.conversation_id == conversation_id))


def add_answer(db, thread_id, payload):
    """Queue the seller's assistant answer in the caller's transaction.

    A second active answer for the same seller fails that transaction's commit
    (``uq_background_tasks_one_assistant_answer``).
    """
    task = BackgroundTask(kind=ASSISTANT, assistant_thread_id=thread_id, payload=payload)
    db.add(task)
    _wake_worker_on_commit(db)
    return task


def active_answer(db, *, lock=False):
    statement = select(BackgroundTask).where(BackgroundTask.kind == ASSISTANT, BackgroundTask.status.in_(ACTIVE))
    return db.scalar(statement.with_for_update() if lock else statement)


def latest_answer(db, thread_id):
    return db.scalar(select(BackgroundTask).where(
        BackgroundTask.kind == ASSISTANT, BackgroundTask.assistant_thread_id == thread_id,
    ).order_by(BackgroundTask.created_at.desc(), BackgroundTask.id.desc()).limit(1))


def complete_in(db, task_id, token, frames=(), *, error=None):
    """Write the last events and settle the task in the caller's transaction.

    The caller commits its own save with this, so a saved answer is never also
    left running to be marked interrupted. The task row stays locked until
    that commit, so a Stop cannot slip in between.
    """
    check_write_lease(db, task_id, token)
    _add_events(db, task_id, frames)
    db.execute(update(BackgroundTask).where(BackgroundTask.id == task_id).values(
        status='failed' if error else 'completed', error=error,
        lease_token=None, leased_until=None, updated_at=func.now()))
    # Later flushes in this transaction belong to the completed task.
    db.info.pop('background_lease', None)


def journal(db, task_id):
    return list(db.scalars(select(BackgroundTaskEvent.data).where(BackgroundTaskEvent.task_id == task_id)
                           .order_by(BackgroundTaskEvent.sequence)))


def delete_answers(db, thread_id):
    task_ids = select(BackgroundTask.id).where(BackgroundTask.assistant_thread_id == thread_id)
    db.execute(delete(BackgroundTaskEvent).where(BackgroundTaskEvent.task_id.in_(task_ids)))
    db.execute(delete(BackgroundTask).where(BackgroundTask.assistant_thread_id == thread_id))
