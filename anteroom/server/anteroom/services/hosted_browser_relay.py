"""The seller's own Chrome on the web: their signed-in Anteroom tab relays to their Bridge.

The hosted API cannot reach a browser. Instead, the seller's open Anteroom page
asks for the next command meant for its Chrome, hands it to the Bridge through
the connected content script, and posts the Bridge's reply back. Each seller has
their own relay, so a command only ever reaches the browser of the account that
started it.

Only the marketplace commands a seller starts go through here: an approved
List, Update or Save draft (``marketplace.execute``), reading what one did
(``marketplace.result``), a confirmed Delist (``marketplace.delete``), and
cancelling one (``job.cancel``). Each command carries a signed approval
(``bridge_approvals``) that the Bridge checks before it runs it (an older Bridge, writes only). Besides those, a few named commands do what
the Mac does outside its listing actions: reads that fill the seller's editor
the sign-in status and Sign in of Settings → Connections, and the Chrome
inventory import's reads of the seller's own active listings. Each is a fixed
command with fixed inputs; none takes a URL or a
script. A command waits in the relay only while the tab is answering; when no
tab has asked recently, Chrome counts as disconnected and the action is refused
before it starts.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from collections import deque

from anteroom.services import bridge_approvals
from anteroom.services.marketplace_diagnostics import failure_context
from anteroom.services.marketplace_errors import report_exception, report_result
from anteroom.services.extension_connection import MARKETPLACE_ACTIONS, MARKETPLACE_REGIONS, ReplyWaits, needs_regional_bridge

logger = logging.getLogger(__name__)

# Each named read has its own Bridge capability, so a later read never changes
# what an existing name promises (docs/cloud-extension.md).
# Checking which marketplaces Chrome is signed in to, and opening one's sign-in page there.
MARKETPLACE_SESSIONS = "marketplace.sessions"
# Reading the seller's own active listings to import them.
MARKETPLACE_IMPORT = "marketplace.import"
SALES_HISTORY = "marketplace.sales_history"
MARKETPLACE_PROMOTIONS = "marketplace.promotions"
MARKETPLACE_FORM_READ = "marketplace.form.read"
# The Bridge version that first declares each capability, and what it lets the web do.
NEEDS = {MARKETPLACE_ACTIONS: ("0.2.40", "list on this marketplace"),
         MARKETPLACE_SESSIONS: ("0.2.44", "check marketplace sign-in"),
         MARKETPLACE_IMPORT: ("0.2.53", "import your listings"),
         SALES_HISTORY: ("0.2.47", "read marketplace orders"),
         MARKETPLACE_PROMOTIONS: ("0.2.52", "share listings and send offers"),
         MARKETPLACE_FORM_READ: ("0.2.99", "refresh marketplace form choices")}

# Each command, and the capability the Bridge must declare to receive it.
COMMANDS = {"marketplace.execute": MARKETPLACE_ACTIONS, "marketplace.result": MARKETPLACE_ACTIONS,
            "marketplace.delete": MARKETPLACE_ACTIONS, "job.cancel": MARKETPLACE_ACTIONS,
            "marketplace.sessions": MARKETPLACE_SESSIONS, "marketplace.connect": MARKETPLACE_SESSIONS,
            "marketplace.import.page": MARKETPLACE_IMPORT, "marketplace.import.listing": MARKETPLACE_IMPORT,
            "marketplace.form": MARKETPLACE_FORM_READ,
            "marketplace.sales_history": SALES_HISTORY,
            "marketplace.promotion_check": MARKETPLACE_PROMOTIONS, "marketplace.promote": MARKETPLACE_PROMOTIONS,
            "marketplace.promotion_result": MARKETPLACE_PROMOTIONS, "marketplace.like_events": MARKETPLACE_PROMOTIONS}
# A relayed command's fields (``CloudMarketplaceProtocol.command`` in the Bridge).
CONTRACT = ("type", "job_id", "message_id", "payload")
# How long a tab stays connected after it last asked or beat. A background tab's
# timers can run as rarely as once a minute in Chrome, so this outlasts that.
SEEN_FOR_S = 90.0
# A relay no tab has polled on this process. Monotonic time starts near zero
# when a Machine boots, so 0.0 would read as seen for its first SEEN_FOR_S.
NEVER_SEEN = float("-inf")
# Empty /next requests deliberately wait this long for a command.
WAIT_S = 20.0
# The longest any caller waits on one relayed Chrome command: a sales-history read
# pages through older orders for up to 20 minutes. A forwarded command carries its
# caller's own deadline, so the internal routes accept anything up to this.
LONGEST_WAIT_S = 20 * 60
# Commands whose timing is kept until their reply; older ones are dropped.
SENT_KEPT = 200
# Commands that run under a ``jobs`` row and record relay timing on it.
# Promotion previews (``marketplace.promotion_check``) and like-feed polls
# (``marketplace.like_events``) carry synthetic IDs for the Bridge protocol,
# never a ``jobs`` row.
TIMED_COMMANDS = frozenset({
    "marketplace.execute",
    "marketplace.result",
    "marketplace.delete",
    "marketplace.promote",
    "marketplace.promotion_result",
})
NON_JOB_ID_PREFIXES = ("promotion-", "likes-", "chrome-account:", "cloud-account:")


def _tracks_job_timing(command: dict) -> bool:
    command_type = command.get("type")
    job_id = command.get("job_id")
    if not isinstance(job_id, str) or not job_id or not command.get("message_id"):
        return False
    if command_type not in TIMED_COMMANDS or job_id.startswith(NON_JOB_ID_PREFIXES):
        return False
    payload = command.get("payload")
    if command_type == "marketplace.promote" and isinstance(payload, dict) and payload.get("listing_id") == "__account__":
        return False
    return True


class BrowserRelay(ReplyWaits):
    def __init__(self, owner: str | None = None):
        super().__init__()
        self.owner = owner
        self._outbox: deque[dict] = deque()
        self._ready = asyncio.Event()
        self._seen_at = NEVER_SEEN
        self._capabilities: frozenset[str] = frozenset()
        self._version: str | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._last_reconnect_at: float | None = None
        # When each job's command was queued and handed to the page, by message id.
        self._sent: dict[str, dict] = {}

    def _can(self, capability: str) -> bool:
        return capability in self._capabilities and time.monotonic() - self._seen_at < SEEN_FOR_S

    @property
    def capabilities(self) -> frozenset[str]:
        return self._capabilities

    @property
    def version(self) -> str | None:
        return self._version if time.monotonic() - self._seen_at < SEEN_FOR_S else None

    @property
    def connected(self) -> bool:
        if self._can(MARKETPLACE_ACTIONS):
            return True
        from anteroom.services.device_routes import remote_fresh
        return remote_fresh(self.owner, 'chrome')

    def is_locally_active(self) -> bool:
        """True when a tab on THIS process recently polled with an actionable capability. In-memory only."""
        actionable = (MARKETPLACE_ACTIONS, MARKETPLACE_PROMOTIONS, SALES_HISTORY)
        return (time.monotonic() - self._seen_at < SEEN_FOR_S) and any(cap in self._capabilities for cap in actionable)

    def note_seen(self, capabilities: set[str], version: str | None = None) -> bool:
        """Record that this seller's Chrome tab is active.

        Returns True when the tab transitioned from disconnected to connected
        with at least one actionable capability (actions, promotions, or sales).
        """
        actionable = (MARKETPLACE_ACTIONS, MARKETPLACE_PROMOTIONS, SALES_HISTORY)
        now = time.monotonic()
        with self._reply_lock:
            was_connected = (now - self._seen_at < SEEN_FOR_S) and any(cap in self._capabilities for cap in actionable)
            self._seen_at = now
            self._capabilities = frozenset(capabilities)
            if version is not None:
                cleaned = version.strip()
                self._version = cleaned or None
            now_connected = any(cap in self._capabilities for cap in actionable)
        return not was_connected and now_connected

    def note_reconnect_handshake(self, now: float | None = None) -> bool:
        """True when a reconnect stands on its own rather than flapping inside RECONNECT_SETTLE_SEC."""
        from anteroom.services.extension_connection import RECONNECT_SETTLE_SEC

        moment = time.monotonic() if now is None else now
        previous = self._last_reconnect_at
        self._last_reconnect_at = moment
        return previous is None or (moment - previous) >= RECONNECT_SETTLE_SEC

    def refusal(self, capability: str = MARKETPLACE_ACTIONS) -> str | None:
        """Why this seller's Chrome cannot take a command needing ``capability`` now, or None."""
        if self._local_refusal(capability) is None:
            return None
        from anteroom.services.device_routes import remote_fresh
        if remote_fresh(self.owner, 'chrome'):
            return None
        return self._local_refusal(capability)

    def _local_refusal(self, capability: str) -> str | None:
        # A tab that declared nothing has not connected a Bridge yet. Name a
        # version only when a Bridge declared reads but not the one needed.
        with self._reply_lock:
            seen_at, capabilities = self._seen_at, self._capabilities
        if time.monotonic() - seen_at >= SEEN_FOR_S or not capabilities:
            return CHROME_DISCONNECTED
        if capability not in capabilities:
            version, purpose = NEEDS[capability]
            return f"Update Anteroom Bridge in Chrome to {version} or later to {purpose} from the web."
        return None

    def resolve_wait(self, request_id: str, payload: dict) -> None:
        # Timed promotions wait on the background loop, while the tab replies
        # on the web loop. A future must be completed on the loop that owns it.
        future = self._waits.get(request_id)
        if future is not None and not future.get_loop().is_closed():
            future.get_loop().call_soon_threadsafe(super().resolve_wait, request_id, payload)

    async def deliver_local(self, message: dict) -> bool:
        loop = self._loop
        if loop is not None and loop is not asyncio.get_running_loop():
            if loop.is_closed():
                return False
            return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(self.deliver_local(message), loop))
        command_type = str(message.get("type"))
        if needs_regional_bridge(command_type, message.get("payload") or {}) and not self._can(MARKETPLACE_REGIONS):
            return False
        capability = COMMANDS.get(command_type)
        if capability is None or not self._can(capability):
            return False
        # The page and Bridge take exactly these fields; the socket envelope's others stay here.
        command = {key: message.get(key) for key in CONTRACT}
        if command["type"] == "job.cancel":
            # Nothing waits for a cancel's reply, but the page still needs an id to carry it by.
            request_id = uuid.uuid4().hex
            command.update(message_id=request_id, payload={**(command["payload"] or {}), "request_id": request_id})
        with self._reply_lock:
            self._outbox.append(command)
            message_id = command.get("message_id")
            if _tracks_job_timing(command) and isinstance(message_id, str):
                while len(self._sent) >= SENT_KEPT:
                    self._sent.pop(next(iter(self._sent)))
                self._sent[message_id] = {"job_id": command["job_id"], "type": command["type"],
                                          "queued": time.monotonic()}
        self._ready.set()
        return True

    def timing(self, request_id: str) -> dict | None:
        """How long a job's command waited for the page and for Chrome's reply, in ms. Once per command."""
        sent = self._sent.pop(request_id, None)
        if sent is None:
            return None
        now = time.monotonic()
        delivered = sent.get("delivered", now)
        return {"job_id": sent["job_id"], "type": sent["type"], "queued_ms": round((delivered - sent["queued"]) * 1000),
                "total_ms": round((now - sent["queued"]) * 1000)}

    async def send_message(self, message: dict) -> bool:
        if await self.deliver_local(message):
            return True
        from anteroom.services.device_routes import RoutingUnavailable, forward_target, post
        try:
            target = await forward_target(self.owner, 'chrome')
        except RoutingUnavailable:
            return False
        if target is None:
            return False
        try:
            payload = await post(target, '/internal/browser-relay/send',
                                 {'user_id': self.owner, 'message': message}, timeout=10)
        except RoutingUnavailable:
            return False
        return payload.get('sent') is True

    async def next_message(self, capabilities: set[str], timeout: float, *, on_reconnect=None,
                           version: str | None = None) -> dict | None:
        """The next command for this seller's Chrome, waiting up to ``timeout`` seconds."""
        if self.note_seen(capabilities, version=version) and on_reconnect is not None:
            on_reconnect()
        self._loop = asyncio.get_running_loop()
        deadline = time.monotonic() + timeout
        command: dict | None = None
        while True:
            with self._reply_lock:
                index = next((index for index, queued in enumerate(self._outbox)
                              if COMMANDS.get(str(queued.get("type"))) in capabilities
                              and (MARKETPLACE_REGIONS in capabilities
                                   or not needs_regional_bridge(str(queued.get("type")), queued.get("payload") or {}))), None)
                if index is not None:
                    command = self._outbox[index]
                    del self._outbox[index]
            if command is not None:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            self._ready.clear()
            try:
                await asyncio.wait_for(self._ready.wait(), remaining)
            except TimeoutError:
                return None
            finally:
                self._seen_at = time.monotonic()
        assert command is not None
        if (sent := self._sent.get(str(command.get("message_id")))) is not None:
            sent["delivered"] = time.monotonic()
        # Signed as the page takes it, so the approval's few minutes start now.
        photos = None
        if (bridge_approvals.signs_every_command(capabilities)
                and command.get("type") in bridge_approvals.PHOTO_COMMANDS and command.get("job_id")):
            try:
                photos = await approved_photo_hashes(str(command["job_id"]))
            except asyncio.CancelledError:
                # The page went away while the photos were read: the next poll takes the command.
                with self._reply_lock:
                    self._outbox.appendleft(command)
                raise
        try:
            linked = await with_video_link(command)
        except asyncio.CancelledError:
            # The same for its video link: the next poll takes the command.
            with self._reply_lock:
                self._outbox.appendleft(command)
            raise
        return bridge_approvals.signed(self.owner, linked, capabilities, photos)

    async def read_local(self, command: str, payload: dict, timeout: float) -> dict:
        """One named command other than a marketplace action, run in the seller's Chrome,
        and the Bridge's reply. Raises ``ChromeReadError`` when Chrome cannot take it or
        does not answer in time."""
        capability = COMMANDS.get(command)
        if capability is None or capability == MARKETPLACE_ACTIONS or command == "marketplace.promote":
            raise ValueError(f"{command} is not a relayed read.")
        if refusal := self._local_refusal(capability):
            raise ChromeReadError(refusal)
        loop = self._loop
        if loop is not None and loop is not asyncio.get_running_loop():
            if loop.is_closed():
                raise ChromeReadError("Open Anteroom in Chrome and connect Chrome first.")
            return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(self.read_local(command, payload, timeout), loop))
        request_id = uuid.uuid4().hex
        waiter = self.register_wait(request_id)
        if not await self.deliver_local({"type": command, "job_id": None, "message_id": request_id,
                                         "payload": {**payload, "request_id": request_id}}):
            self.cancel_wait(request_id)
            raise ChromeReadError(CHROME_DISCONNECTED)
        try:
            reply = await asyncio.wait_for(waiter, timeout)
        except TimeoutError:
            raise ChromeReadError("Chrome did not answer in time. Try again.") from None
        finally:
            self.cancel_wait(request_id)
            with self._reply_lock:
                self._outbox = deque(item for item in self._outbox if item.get('message_id') != request_id)
        return reply if isinstance(reply, dict) else {"ok": False}

    async def request_local(self, message: dict, timeout: float) -> dict:
        """Send one command and wait for Chrome's reply on this process."""
        request_id = message.get("message_id")
        if not isinstance(request_id, str):
            raise ChromeReadError("Chrome did not answer in time. Try again.")
        waiter = self.register_wait(request_id, message.get("job_id"))
        try:
            if not await self.deliver_local(message):
                raise ChromeReadError(CHROME_DISCONNECTED)
            result = await asyncio.wait_for(waiter, timeout)
        except TimeoutError:
            raise ChromeReadError("Chrome did not answer in time. Try again.") from None
        finally:
            self.cancel_wait(request_id)
            with self._reply_lock:
                self._outbox = deque(item for item in self._outbox if item.get("message_id") != request_id)
        return result if isinstance(result, dict) else {"ok": False}

    async def read(self, command: str, payload: dict, timeout: float) -> dict:
        started = time.monotonic()
        marketplace = str(payload.get('marketplace') or 'chrome')
        try:
            result = await self._read(command, payload, timeout)
        except Exception as exc:
            report_exception(marketplace, command, exc, context=failure_context(
                command, payload, None, time.monotonic() - started, timeout))
            raise
        report_result(marketplace, command, result, context=failure_context(
            command, payload, result, time.monotonic() - started, timeout))
        return result

    async def _read(self, command: str, payload: dict, timeout: float) -> dict:
        try:
            return await self.read_local(command, payload, timeout)
        except ChromeReadError as local_error:
            from anteroom.services.device_routes import RoutingUnavailable, forward_target, post
            try:
                target = await forward_target(self.owner, 'chrome')
            except RoutingUnavailable:
                raise local_error from None
            if target is None:
                raise
            try:
                body = await post(target, '/internal/browser-relay/read', {
                    'user_id': self.owner, 'command': command, 'payload': payload, 'timeout': timeout,
                }, timeout=timeout + 5)
            except RoutingUnavailable:
                raise local_error from None
            if not body.get('ok'):
                raise ChromeReadError(body.get('error') or 'Chrome did not answer in time. Try again.') from None
            reply = body.get('reply')
            return reply if isinstance(reply, dict) else {"ok": False}


CHROME_DISCONNECTED = "Open Anteroom in Chrome on your computer and connect Chrome first."


class ChromeReadError(RuntimeError):
    pass


async def with_video_link(command: dict) -> dict:
    """The command with a short-lived ``download_url`` for its listing video, for a Poshmark listing.

    The web app has no loopback server for the Bridge to read the video from, so it
    reads the seller's private Storage object through a signed link minted as the
    page takes the command; the approval signs the link with the rest. When the
    link cannot be made the command goes without it, and the Bridge says it could
    not load the video.
    """
    payload = command.get("payload")
    if not isinstance(payload, dict):
        return command
    video = payload.get("video")
    if command.get("type") != "marketplace.execute" or not isinstance(video, dict) or video.get("download_url"):
        return command
    key = video.get("stored_filename")
    if not isinstance(key, str) or not key:
        return command
    from anteroom.services import hosted_videos
    try:
        url = await asyncio.to_thread(hosted_videos.signed_url, key)
    except Exception:  # noqa: BLE001 - the Bridge reports the missing video
        logger.warning("Could not make a link to the listing video for a relayed command.", exc_info=True)
        return command
    return {**command, "payload": {**payload, "video": {**video, "download_url": url}}}


async def approved_photo_hashes(job_id: str) -> list[dict]:
    """The SHA-256 of each photo approved for ``job_id``, which the Bridge checks the relayed bytes against.

    When the database cannot answer, the approval names no photos, so the Bridge
    refuses the command if photos come with it and the seller can try again."""
    from sqlalchemy.exc import SQLAlchemyError

    from anteroom.database import in_worker_session
    try:
        return await in_worker_session(bridge_approvals.photo_hashes, job_id)
    except SQLAlchemyError:
        logger.warning("Could not read the approved photos of job %s to sign its command.", job_id, exc_info=True)
        return []


_relays: dict[str, BrowserRelay] = {}
_lock = threading.Lock()


def relay_for(seller_id: str) -> BrowserRelay:
    with _lock:
        relay = _relays.get(seller_id)
        if relay is None:
            relay = BrowserRelay(seller_id)
            _relays[seller_id] = relay
        return relay

def _relay_evictable_locked(relay: BrowserRelay, now: float) -> bool:
    if now - relay._seen_at < SEEN_FOR_S:
        return False
    if relay._outbox:
        return False
    return not any(not future.done() for future in relay._waits.values())


def _relay_evictable(relay: BrowserRelay, now: float) -> bool:
    with relay._reply_lock:
        return _relay_evictable_locked(relay, now)


def prune_stale_relays(now: float | None = None) -> int:
    """Forget relays whose tab stopped polling here and is not connected elsewhere."""
    from anteroom.services.device_routes import remote_fresh

    moment = time.monotonic() if now is None else now
    with _lock:
        relays = list(_relays.items())
    candidates = [(seller, relay) for seller, relay in relays if _relay_evictable(relay, moment)]
    removed = 0
    for seller, relay in candidates:
        if remote_fresh(seller, 'chrome'):
            continue
        # Hold the relay state lock continuously across the final check and
        # registry removal, so a reconnect/command enqueued meanwhile is safe.
        with relay._reply_lock:
            if not _relay_evictable_locked(relay, time.monotonic()):
                continue
            with _lock:
                if _relays.get(seller) is relay:
                    _relays.pop(seller, None)
                    removed += 1
    return removed


def ready_sellers(capability: str) -> list[str]:
    """Sellers with a recently connected tab and the required Bridge capability."""
    prune_stale_relays()
    with _lock:
        relays = list(_relays.items())
    return [seller for seller, relay in relays if relay.refusal(capability) is None]
