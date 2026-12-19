"""Account-scoped, transient inference calls to an outbound-connected Mac.

Draft persistence remains in the durable draft worker. Like an upstream model
request, an inference call fails if its connection disappears; it is not replayed.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import threading
import time
import uuid
from collections import OrderedDict, deque
from typing import Literal

from anteroom.services.provider_deadlines import CALL_DEADLINE_SEC, operation_stalled, provider_label

OPERATIONS = frozenset({'analyze_photos', 'chat', 'vision_chat', 'structured_chat', 'quick_chat', 'web_search'})
SUBSCRIPTIONS = frozenset({'chatgpt', 'claude'})
VISION_OPERATIONS = frozenset({'analyze_photos', 'vision_chat'})
# The Mac's own provider deadlines (provider_deadlines on the Mac) end a call
# within CALL_DEADLINE_SEC and say why; this wait only has to outlast them.
INVOKE_DEADLINE_SEC = CALL_DEADLINE_SEC + 30
# How long the Mac's poll waits for a call before it answers that there is none.
POLL_WAIT_S = 20.0

# Why a call failed on the Mac. The Mac sends only one of these words, never
# the provider's own error text, so nothing private crosses to the server.
_FAILURES = {
    'rate_limited': '{label} on your computer hit its usage limit. Wait a few minutes, then retry, or choose another provider.',
    'stalled': '{label} on your computer stopped responding. Retry, or choose another provider.',
    'signed_out': '{label} on your computer is signed out. Sign in again in Anteroom on your computer, then retry.',
    'rejected': '{label} on your computer rejected the request. Retry, or choose another provider.',
    'unavailable': 'Your computer could not reach {label}. Check that the computer is online, then retry.',
    'paused': 'AI requests are paused in Anteroom on your computer. Resume them there, then retry.',
    'failed': '{label} on your computer could not complete the request. Retry, or choose another provider.',
}
ErrorKind = Literal['rate_limited', 'stalled', 'signed_out', 'rejected', 'unavailable', 'paused', 'failed']
# Why a forwarded call failed before the Mac answered.
NOT_TAKEN, NO_REPLY = 'not_taken', 'no_reply'


class MacUnavailable(RuntimeError):
    def __init__(self, *, forwarding=False):
        problem = ('Anteroom could not reach the Mac connection for this account.' if forwarding else
                   'The selected subscription is not available through this account’s Mac connection.')
        super().__init__(problem + ' Provider sign-in on the Mac and its Anteroom account connection are separate. '
                         'On the Mac, open Account → My Account using the same Anteroom account, and check the selected '
                         'subscription in Settings → Providers. Keep Anteroom open and the Mac awake and online. '
                         'You do not need to copy or import listings to connect.')


class MacCallFailed(RuntimeError):
    """The Mac took the call and its subscription failed, for a known reason."""

    def __init__(self, kind, provider=''):
        self.kind = kind
        super().__init__(_FAILURES[kind].format(label=provider_label(provider)))


def _failure(kind, provider=''):
    """The exception for a failed reply from the Mac."""
    if kind in _FAILURES:
        return MacCallFailed(kind, provider)
    # Removal note: Macs before this release reply with only ``failed: True``
    # and no ``error``. Until every Mac has updated, that still reads as the Mac
    # being unavailable. Remove this fallback, and make ``error`` required on
    # /api/mac-ai/reply, after 2027-02-01.
    return MacUnavailable()


def _mac_label(provider):
    return f'{provider_label(provider)} on your computer'


class MacInference:
    def __init__(self, owner=None):
        self.owner = owner
        self.condition = threading.Condition()
        self.worker = None
        self.seen = 0.0
        self.created_at = time.monotonic()
        self.models = {}
        self.outbox = deque()
        self.pending = {}

    def _local(self):
        with self.condition:
            return self.worker is not None and time.monotonic() - self.seen < MAC_STALE_SECONDS

    @property
    def connected(self):
        if self._local():
            return True
        from anteroom.services.device_routes import remote_fresh
        return remote_fresh(self.owner, 'mac')

    def ready(self, provider):
        return self._local() and provider in self.models

    def poll(self, worker, models, available=True, timeout=20):
        with self.condition:
            if self.worker != worker and self.connected:
                raise MacUnavailable()
            if self.worker != worker:
                for future in self.pending.values():
                    if not future.done():
                        try:
                            future.set_exception(MacUnavailable())
                        except concurrent.futures.InvalidStateError:
                            pass
                self.pending.clear()
                self.outbox.clear()
            self.worker, self.models, self.seen = worker, models, time.monotonic()
            if available:
                self.condition.wait_for(lambda: bool(self.outbox) or self.worker != worker, timeout)
            if self.worker != worker:
                return None
            self.seen = time.monotonic()
            while available and self.outbox:
                command = self.outbox.popleft()
                if command['id'] in self.pending:
                    return command
            return None

    def reply(self, worker, identity, result, failed, error=None):
        with self.condition:
            if worker != self.worker:
                return False
            future = self.pending.get(identity)
            if future is None or future.done():
                return False
            try:
                if failed:
                    future.set_exception(_failure(error))
                else:
                    future.set_result(result)
            except concurrent.futures.InvalidStateError:
                return False
            return True

    def model_for(self, provider, operation):
        """The model the connected Mac uses for this operation, when this process holds it."""
        models = self.models.get(provider) or {}
        return models.get('vision_model' if operation in VISION_OPERATIONS else 'listing_model') or ''

    async def invoke(self, operation, args, kwargs, provider):
        """Run one call on the Mac and record it in the current generation's model calls."""
        if provider not in SUBSCRIPTIONS or operation not in OPERATIONS:
            raise ValueError('Unsupported subscription operation')
        from anteroom.services import model_usage

        with model_usage.observe(provider, self.model_for(provider, operation)) as call:
            result, model = await self.call(operation, args, kwargs, provider)
            if model:
                call.record['model'] = model
            return result

    async def call(self, operation, args, kwargs, provider):
        """The Mac's result and the model that produced it, forwarding to the process holding the Mac."""
        from anteroom.services.device_routes import RoutingUnavailable, forward_target, post
        try:
            target = await forward_target(self.owner, 'mac')
        except RoutingUnavailable:
            raise MacUnavailable(forwarding=True) from None
        if target is not None:
            try:
                payload = await post(target, '/internal/mac-inference/invoke', {
                    'user_id': self.owner, 'provider': provider, 'operation': operation, 'args': args, 'kwargs': kwargs,
                }, timeout=INVOKE_DEADLINE_SEC + 10)
            except RoutingUnavailable:
                raise MacUnavailable(forwarding=True) from None
            if not payload.get('ok'):
                kind = payload.get('error')
                if kind == NO_REPLY:
                    raise operation_stalled(_mac_label(provider), operation, INVOKE_DEADLINE_SEC)
                raise _failure(kind, provider)
            return payload.get('result'), payload.get('model') or ''
        identity = uuid.uuid4().hex
        future = concurrent.futures.Future()
        with self.condition:
            # No other process holds this Mac, so only a local one can take it.
            if not self.ready(provider):
                raise MacUnavailable()
            self.pending[identity] = future
            self.outbox.append({'id': identity, 'provider': provider, 'operation': operation, 'args': args, 'kwargs': kwargs})
            self.condition.notify_all()
        try:
            result = await asyncio.wait_for(asyncio.wrap_future(future), INVOKE_DEADLINE_SEC)
            return result, self.model_for(provider, operation)
        except MacCallFailed as failure:
            raise MacCallFailed(failure.kind, provider) from None
        except TimeoutError:
            with self.condition:
                taken = all(command['id'] != identity for command in self.outbox)
            if not taken:
                # The Mac never picked the call up.
                raise MacUnavailable() from None
            raise operation_stalled(_mac_label(provider), operation, INVOKE_DEADLINE_SEC) from None
        finally:
            with self.condition:
                self.pending.pop(identity, None)
                self.outbox = deque(command for command in self.outbox if command['id'] != identity)


MAC_STALE_SECONDS = 45
_RELAY_KEEP = 256
_relays: OrderedDict[str, MacInference] = OrderedDict()
_lock = threading.Lock()


def _relay_in_use(relay: MacInference, now: float) -> bool:
    with relay.condition:
        if relay.outbox:
            return True
        if any(not future.done() for future in relay.pending.values()):
            return True
        return relay.worker is not None and now - relay.seen < MAC_STALE_SECONDS


def _relay_evictable(relay: MacInference, now: float) -> bool:
    with relay.condition:
        if relay.outbox:
            return False
        if any(not future.done() for future in relay.pending.values()):
            return False
        if relay.worker is not None:
            return now - relay.seen >= MAC_STALE_SECONDS
        return now - relay.created_at >= MAC_STALE_SECONDS


def _relay_move_to_end(owner: str) -> None:
    move = getattr(_relays, "move_to_end", None)
    if callable(move):
        move(owner)


def existing_relay(owner):
    """Observe a relay without creating one, changing a heartbeat or starting work."""
    with _lock:
        relay = _relays.get(owner)
        if relay is not None:
            _relay_move_to_end(owner)
        return relay


def relay_for(owner):
    moment = time.monotonic()
    with _lock:
        relay = _relays.get(owner)
        if relay is not None:
            _relay_move_to_end(owner)
            return relay
        stale = [key for key, item in _relays.items() if _relay_evictable(item, moment)]
        for key in stale:
            _relays.pop(key, None)
        relay = MacInference(owner)
        _relays[owner] = relay
        if len(_relays) > _RELAY_KEEP:
            for key in list(_relays):
                if len(_relays) <= _RELAY_KEEP:
                    break
                if key == owner:
                    continue
                if not _relay_in_use(_relays[key], moment):
                    _relays.pop(key, None)
        return relay


class MacSubscriptionProvider:
    def __init__(self, relay, provider, *, owner=None):
        if relay is None and owner is None:
            raise ValueError('A subscription provider needs its seller')
        self._relay = relay
        self._owner = owner
        self.name = provider
        self.base_url = 'https://api.openai.com/v1' if provider == 'chatgpt' else 'https://api.anthropic.com'
        models = relay.models.get(provider, {}) if relay is not None else {}
        self.vision_model = models.get('vision_model', '')
        self.listing_model = models.get('listing_model', '')

    @property
    def relay(self):
        # Provider selection and Settings status only inspect metadata. Create
        # a relay only when an explicitly requested operation uses it.
        if self._relay is None:
            self._relay = relay_for(self._owner)
        return self._relay

    async def test_connection(self):
        # Exercise the selected subscription, rather than only its heartbeat.
        await self.relay.invoke('chat', [[{'role': 'user', 'content': 'Reply OK.'}]], {'stream': False}, self.name)
        return True

    async def analyze_photos(self, photo_paths, **kwargs):
        from anteroom.providers.xiaomi_mimo import encode_images
        images = await encode_images(photo_paths, kwargs.pop('max_side', 1600))
        return await self.relay.invoke('analyze_photos', [images], kwargs, self.name)

    async def chat(self, messages, stream=True):
        async for chunk in self._stream('chat', [messages], {'stream': stream}):
            yield chunk

    async def vision_chat(self, messages):
        async for chunk in self._stream('vision_chat', [messages], {}):
            yield chunk

    async def structured_chat(self, messages, schema):
        async for chunk in self._stream('structured_chat', [messages, schema], {}):
            yield chunk

    async def quick_chat(self, messages):
        # Claude's local provider implements quick requests through chat,
        # matching listing_generate's handling of this optional capability.
        operation, kwargs = ('chat', {'stream': False}) if self.name == 'claude' else ('quick_chat', {})
        async for chunk in self._stream(operation, [messages], kwargs):
            yield chunk

    async def _stream(self, operation, args, kwargs):
        from anteroom.providers.xiaomi_mimo import StreamChunk
        result = await self.relay.invoke(operation, args, kwargs, self.name)
        if not isinstance(result, list):
            raise MacUnavailable()
        for item in result:
            if not isinstance(item, dict) or not isinstance(item.get('text'), str) or not isinstance(item.get('kind'), str):
                raise MacUnavailable()
            yield StreamChunk(item['text'], item['kind'])

    async def web_search(self, messages):
        return await self.relay.invoke('web_search', [messages], {}, self.name)
