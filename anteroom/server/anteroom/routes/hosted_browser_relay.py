"""The seller's Anteroom tab relays marketplace commands to their Chrome and posts back replies."""
import asyncio
import os
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError

from anteroom.routes import jobs
from anteroom.services import extension_connection, process_handoff
from anteroom.services.device_routes import claim, lookup, replay_instance
from anteroom.services.hosted_browser_relay import WAIT_S, relay_for
from anteroom.services.hosted_limits import bounded_route_class
from anteroom.services.service_context import current
from anteroom.services.request_timing import note, reply_step

# Chrome replies carry marketplace page data or sales history, never unbounded blobs.
MAX_RELAY_BODY_BYTES = 16 * 1024 * 1024

router = APIRouter(
    prefix='/api/browser-relay',
    route_class=bounded_route_class(lambda: MAX_RELAY_BODY_BYTES, too_large_detail='Relay payload is too large'),
)
# Settings → Connections: which marketplaces the seller's Chrome is signed in to, as on the Mac.
sessions_router = APIRouter()
sessions_router.add_api_route('/api/marketplaces/sessions', extension_connection.marketplace_sessions, methods=['GET'])
sessions_router.add_api_route('/api/marketplaces/{marketplace}/connect', extension_connection.connect_marketplace, methods=['POST'])


def _relay():
    context = current()
    if context is None:
        raise HTTPException(404, 'Not found')
    return relay_for(context.acting_user_id)


def _pinned(*, claim_route: bool):
    context = current()
    if context is None:
        return None
    try:
        route = claim(context.acting_user_id, 'chrome') if claim_route else lookup(context.acting_user_id, 'chrome')
    except SQLAlchemyError:
        return None
    instance = replay_instance(route)
    if instance is None:
        return None
    return Response(status_code=409, headers={'fly-replay': f'instance={instance}'})


def _maybe_schedule_reconnect(relay, capabilities: set[str]) -> None:
    if os.environ.get('ANTEROOM_BACKGROUND_WORKER') != '1':
        return
    context = current()
    if context is None:
        return
    from anteroom.services import extension_reconnect

    extension_reconnect.schedule_hosted_reconnect(context.seller_id, frozenset(capabilities), relay=relay)


@router.get('/next')
async def next_command(capabilities: str = Query('', max_length=400), version: str | None = Query(None, max_length=32)):
    """The next command for this seller's Chrome. Waits up to 20 seconds; 204 when there is none."""
    if pinned := await asyncio.to_thread(_pinned, claim_route=True):
        return pinned
    if process_handoff.draining():
        return Response(status_code=204)
    caps = {item for item in capabilities.split(',') if item}
    relay = _relay()
    message = await relay.next_message(caps, WAIT_S, on_reconnect=lambda: _maybe_schedule_reconnect(relay, caps),
                                       version=version)
    return message if message is not None else Response(status_code=204)


class Heartbeat(BaseModel):
    model_config = ConfigDict(extra='forbid')
    # Transition: Bridges <= 0.2.114 still advertise retired 'vendoo.drafts' in heartbeats; remove after 2027-02-01.
    capabilities: list[Literal['marketplace.actions', 'marketplace.regions',
                               'marketplace.sessions', 'marketplace.sales_history',
                               'marketplace.promotions', 'marketplace.import', 'marketplace.form.read', 'vendoo.drafts',
                               'marketplace.signed_approvals', 'marketplace.signed_commands',
                               'marketplace.cloud_connect', 'marketplace.buyer_inbox',
                               'marketplace.buyer_offer_actions']] = Field(max_length=14)
    version: str | None = Field(default=None, max_length=32)


@router.post('/heartbeat')
async def heartbeat(body: Heartbeat):
    """A connected tab remains present while Chrome is busy answering a long command."""
    if pinned := await asyncio.to_thread(_pinned, claim_route=True):
        return pinned
    caps: set[str] = {str(item) for item in body.capabilities}
    relay = _relay()
    if relay.note_seen(caps, version=body.version):
        _maybe_schedule_reconnect(relay, caps)
    return {'ok': True}


class PageTiming(BaseModel):
    """What the page measured for one command: reading its photos, and Chrome running it."""
    model_config = ConfigDict(extra='forbid')
    photos_ms: int = Field(ge=0, le=3_600_000)
    photo_bytes: int = Field(ge=0, le=500_000_000)
    chrome_ms: int = Field(ge=0, le=3_600_000)


class Reply(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: str = Field(pattern=r'^[0-9a-f]{32}$')
    payload: dict
    timing: PageTiming | None = None


def _record_timing(timing: dict) -> None:
    """Keep where a marketplace command's time went on its job, so a slow listing can be read later."""
    from sqlalchemy import select

    from anteroom.database import SessionLocal
    from anteroom.models.job import Job
    from anteroom.repositories.queries import JobRepo

    job_id = timing.pop('job_id', None)
    if not job_id:
        return
    with SessionLocal() as db:
        if db.scalar(select(Job.id).where(Job.id == job_id)) is None:
            return
        JobRepo(db).add_event(job_id, 'relay_timing', timing['type'], timing)


@router.post('/replies')
async def post_reply(body: Reply):
    """Chrome's answer to one command this seller's relay sent. Resolved on the event
    loop that awaits it, so the waiting action wakes at once."""
    note(relay_lookup_ms=0, relay_lookup_calls=0, relay_persist_ms=0, relay_persist_calls=0)
    with reply_step('lookup'):
        pinned = await asyncio.to_thread(_pinned, claim_route=False)
    if pinned:
        return pinned
    relay = _relay()
    if not relay.is_waiting(body.request_id):
        raise HTTPException(404, 'Nothing is waiting for this reply.')
    if (timing := relay.timing(body.request_id)) is not None:
        if body.timing is not None:
            timing.update(body.timing.model_dump())
        try:
            with reply_step('persist'):
                await asyncio.to_thread(_record_timing, timing)
        except SQLAlchemyError:
            pass  # Timing is diagnostic; the reply still goes through.
    relay.resolve_wait(body.request_id, body.payload)
    return {'ok': True}


# The Bridge uploads a job's approved photos, read here with the seller's session.
router.add_api_route('/jobs/{job_id}/photos/{photo_id}', jobs.serve_job_photo, methods=['GET'])
