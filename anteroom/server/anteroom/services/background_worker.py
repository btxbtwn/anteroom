"""Run claimed draft tasks and assistant answers using the canonical services."""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
import traceback
from sqlalchemy.exc import SQLAlchemyError

from anteroom.models.background_task import BackgroundTask
from anteroom.repositories.queries import ConversationRepo
from anteroom.services import background_tasks as queue
from anteroom.services.hosted_context import for_seller
from anteroom.services.background_loop import BackgroundLoop
from anteroom.services.service_context import current, use

DEFAULT_WORKER_CONCURRENCY = 4

# Handlers for queued work that is not a draft task, by kind. The assistant's
# route registers its answer here, so this service never imports a route.
_handlers = {}


def _worker_concurrency(override: int | None = None) -> int:
    if override is not None:
        return max(1, int(override))
    raw = os.environ.get("ANTEROOM_WORKER_CONCURRENCY")
    if raw is None or not raw.strip():
        return DEFAULT_WORKER_CONCURRENCY
    try:
        return max(1, int(raw.strip()))
    except ValueError:
        logging.getLogger(__name__).warning(
            "Invalid ANTEROOM_WORKER_CONCURRENCY=%r; using default %d", raw, DEFAULT_WORKER_CONCURRENCY,
        )
        return DEFAULT_WORKER_CONCURRENCY


def register(kind, handler):
    """``handler(task_id, token, task)`` runs one claimed task and completes or fails it itself."""
    _handlers[kind] = handler


def _claimed_task(db, task_id, token):
    """The claimed task's listing, kind, payload and handler, checked against its lease and draft."""
    from anteroom.services.listing_generate import photo_fingerprint

    task = db.get(BackgroundTask, task_id)
    queue.check_write_lease(db, task_id, token)
    if task is None:
        raise queue.TaskLeaseExpired()
    conversation_id, kind, payload = task.conversation_id, task.kind, task.payload
    handler = _handlers.get(kind)
    if kind == "floor_refresh":
        from anteroom.services.listing_refresh import hosted_handler

        handler = hosted_handler
    if handler is not None:
        # The handler runs after this session closes, with the row detached:
        # reading an attribute a rollback expired would check a connection
        # out again and hold it for the whole model answer.
        db.expunge(task)
    else:
        if conversation_id is None:
            raise ValueError('A draft task needs its listing')
        repo = ConversationRepo(db)
        conversation = repo.get(conversation_id)
        if (conversation is None
                or (repo.current_revision_id(conversation_id) or '') != payload['revision_id']
                or photo_fingerprint(repo.get_photos(conversation_id)) != payload['photos']
                or (conversation.notes or '') != payload['notes']):
            raise RuntimeError('The draft changed before this task started. Review it and retry.')
    # Release the lease lock before waiting for a provider. Every save
    # obtains it again at commit through SellerDatabaseSession.
    db.rollback()
    return conversation_id, kind, payload, handler, task


class _ReportedDraftTaskFailure(RuntimeError):
    """The stream already emitted and logged the failure; settle the task without a duplicate ERROR alert."""


async def _execute(task_id, token):
    """Run one claimed task. Returns True when the handler already completed it."""
    from anteroom.database import in_worker_session
    from anteroom.routes.chat import ChatMessage, generate_listing, run_message

    context = current()
    if context is None:
        raise RuntimeError("Hosted draft work requires a seller context")
    await asyncio.to_thread(context.settings.read)
    conversation_id, kind, payload, handler, task = await in_worker_session(_claimed_task, task_id, token)
    if handler is not None:
        return await handler(task_id, token, task)
    assert conversation_id is not None  # a draft task without one was refused above
    if kind == 'generate':
        if payload.get('reads'):
            await _read_before_generating(task_id, token, conversation_id, payload['reads'])
        response = await generate_listing(conversation_id)
    elif kind == 'chat':
        response = await run_message(conversation_id, ChatMessage(text=payload['text']),
                                     stored_attachments=payload.get('attachments', []))
    else:
        raise ValueError('Unsupported draft task')
    frames, flushed_at, failed = [], time.monotonic(), False
    async for frame in response.body_iterator:
        if isinstance(frame, (bytes, memoryview)):
            frame = bytes(frame).decode('utf-8')
        # The durable stream closes only after all draft preparation finishes.
        if frame == 'data: [DONE]\n\n':
            continue
        if frame.startswith('event: error\n') or frame.startswith('data: Error:'):
            failed = True
        if frame.strip() and not frame.startswith(':'):
            frames.append(frame)
        if frames and time.monotonic() - flushed_at >= queue.EVENT_INTERVAL:
            await asyncio.to_thread(queue.append_events, task_id, token, frames)
            frames, flushed_at = [], time.monotonic()
    await asyncio.to_thread(queue.append_events, task_id, token, frames)
    while context.spawned_tasks:
        await asyncio.gather(*list(context.spawned_tasks), return_exceptions=False)
        await asyncio.sleep(0)
    if failed:
        raise _ReportedDraftTaskFailure('The draft task failed. Review the conversation before retrying.')
    return False


async def _read_before_generating(task_id, token, conversation_id, reads):
    """Reads an agent asked for (``generate_listings``) run first; their outcome is journaled with the task.

    A failed or ambiguous read still lets the draft generate from what Item Details
    hold; only a Stop or a lost lease ends the task here.
    """
    from anteroom.services import mcp_generation_tools, mcp_reading_tools

    status = f'event: status\ndata: {mcp_reading_tools.READING_LABEL}\n\n'
    await asyncio.to_thread(queue.append_events, task_id, token, [status])
    outcome = await mcp_reading_tools.read_before_generating(
        conversation_id, size_tag=bool(reads.get('size_tag')), measurements=bool(reads.get('measurements')),
        garment=reads.get('garment'))
    await asyncio.to_thread(queue.append_events, task_id, token, [mcp_generation_tools.reading_frame(outcome)])


HEARTBEAT_INTERVAL_S = 20.0
HEARTBEAT_RETRY_S = 5.0
LEASE_DURATION_S = 120.0


async def run_claimed(task_id, owner, token, *, heartbeat_loop: BackgroundLoop):
    with use(for_seller(owner, task_lease=(task_id, token))) as context:
        work = asyncio.create_task(_execute(task_id, token))
        completed = threading.Event()

        async def heartbeat():
            last_renewed = time.monotonic()
            delay = HEARTBEAT_INTERVAL_S
            last_error: SQLAlchemyError | None = None
            while not completed.is_set():
                await asyncio.sleep(delay)
                if completed.is_set():
                    break
                attempt_started = time.monotonic()
                remaining = LEASE_DURATION_S - (attempt_started - last_renewed)
                if remaining <= 0:
                    raise last_error or queue.TaskLeaseExpired()
                try:
                    await asyncio.wait_for(asyncio.to_thread(queue.renew, task_id, token), timeout=remaining)
                except TimeoutError:
                    if last_error is not None:
                        raise last_error from None
                    raise queue.TaskLeaseExpired() from None
                except SQLAlchemyError as exc:
                    last_error = exc
                    elapsed = time.monotonic() - last_renewed
                    if elapsed >= LEASE_DURATION_S:
                        raise
                    # Transient DB contention (statement/pool timeout) should not abort
                    # an in-flight draft while its 2-minute lease is still valid.
                    logging.getLogger(__name__).warning(
                        'Draft task lease renewal failed temporarily (%s); retrying',
                        type(exc).__name__,
                    )
                    delay = min(HEARTBEAT_RETRY_S, max(0.0, LEASE_DURATION_S - elapsed))
                else:
                    # PostgreSQL now() reflects transaction start, so anchor the
                    # next retry budget conservatively before queue.renew began.
                    last_renewed = attempt_started
                    last_error = None
                    delay = HEARTBEAT_INTERVAL_S

        # Canonical generation still makes synchronous database calls. Its
        # event loop may block, but lease renewal must keep running for every
        # draft, in that draft's captured seller context.
        pulse = asyncio.wrap_future(heartbeat_loop.run(heartbeat()))
        try:
            done, _pending = await asyncio.wait({work, pulse}, return_when=asyncio.FIRST_COMPLETED)
            if pulse in done:
                pulse.result()
            if not await work:
                await asyncio.to_thread(queue.finish, task_id, token)
        except asyncio.CancelledError:
            # On shutdown the durable lease expires; never mark an incomplete
            # draft complete or silently replay it after a process restart.
            raise
        except queue.TaskStopped:
            context.task_outcome['stop'] = 'cancelled'
            # Stop already settled the task and freed the draft; just end the work.
            logging.getLogger(__name__).info('Draft task stopped by the seller')
        except queue.TaskLeaseExpired:
            context.task_outcome['stop'] = 'lease_lost'
            # Terminal saves revoke the lease too. This worker no longer owns
            # the row and must not try to mark it failed. Actual expiry is
            # settled by the queue's claim sweep, without replaying work.
            logging.getLogger(__name__).warning('Draft task lease lost; stopping worker')
        except _ReportedDraftTaskFailure:
            context.task_outcome['stop'] = 'error'
            logging.getLogger(__name__).info('Draft task finished with a reported stream error')
            work.cancel()
            try:
                await asyncio.to_thread(queue.finish, task_id, token,
                                        error='The draft task stopped. Review the saved draft and try again.')
            except queue.TaskLeaseExpired:
                pass
        except Exception as exc:
            context.task_outcome['stop'] = 'error'
            # Exception messages and formatted tracebacks can include private
            # SQL parameters. Record only the type and source locations.
            locations = ' > '.join(f'{frame.filename.rsplit("/", 1)[-1]}:{frame.lineno}:{frame.name}'
                                   for frame in traceback.extract_tb(exc.__traceback__))
            logging.getLogger(__name__).error('Draft task failed (%s at %s)', type(exc).__name__, locations)
            work.cancel()
            try:
                await asyncio.to_thread(queue.finish, task_id, token,
                                        error='The draft task stopped. Review the saved draft and try again.')
            except queue.TaskLeaseExpired:
                pass
        finally:
            completed.set()
            pending = {work, pulse, *context.spawned_tasks}
            for task in pending:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)


async def serve(engine, stopping, *, max_concurrency: int | None = None):
    from anteroom.services import shared_http, task_signals, worker_pressure

    shared_http.keep_connection_on_this_loop()
    limit = _worker_concurrency(max_concurrency)
    slots = asyncio.Semaphore(limit)
    active: set[asyncio.Task] = set()
    heartbeats = BackgroundLoop('anteroom-draft-leases')

    def settled(task):
        active.discard(task)
        worker_pressure.set_gauge('drafts', len(active))
        slots.release()
        if not task.cancelled() and task.exception() is not None:
            # Exception text can contain private database parameters.
            logging.getLogger(__name__).error('Draft task worker stopped unexpectedly')

    try:
        with task_signals.subscribe_queue() as new_task:
            while not stopping.is_set():
                # Acquire a concurrency slot before claiming so queued tasks stay
                # unclaimed instead of sitting claimed and expiring their lease.
                if slots.locked():
                    if active:
                        if any(task.done() for task in active):
                            await asyncio.sleep(0)
                        else:
                            await asyncio.wait(active, timeout=0.25, return_when=asyncio.FIRST_COMPLETED)
                    else:
                        await asyncio.sleep(0)
                    continue
                await slots.acquire()
                handed_off = False
                unavailable = False
                try:
                    if stopping.is_set():
                        break
                    # A task queued during the claim wakes the wait below.
                    new_task.clear()
                    try:
                        claimed = await asyncio.to_thread(queue.claim, engine)
                    except SQLAlchemyError:
                        # Retry queue availability, never a claimed task or marketplace action.
                        logging.getLogger(__name__).warning('Draft queue database is temporarily unavailable')
                        unavailable = True
                        claimed = None
                    if claimed is not None:
                        task = asyncio.create_task(run_claimed(*claimed, heartbeat_loop=heartbeats))
                        active.add(task)
                        worker_pressure.set_gauge('drafts', len(active))
                        task.add_done_callback(settled)
                        handed_off = True
                finally:
                    if not handed_off:
                        slots.release()
                if unavailable:
                    await asyncio.sleep(5.0)
                elif claimed is None:
                    await new_task.wait(stopping)
        # Stop claiming on shutdown, but let every claimed draft save first.
        await asyncio.gather(*active, return_exceptions=True)
    finally:
        remaining = list(active)
        for task in remaining:
            task.cancel()
        await asyncio.gather(*remaining, return_exceptions=True)
        await asyncio.to_thread(heartbeats.stop)
        await shared_http.close_connection()
