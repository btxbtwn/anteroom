"""Seller-scoped buyer inbox: messages, incoming offers, pricing and confirmed replies.

Buyer names, message bodies and offers never leave this database and the seller's
own inbox responses. Nothing here logs payloads or sends anything without a
confirmed request; a reply is journaled before the marketplace call and is never
retried automatically.
"""
from __future__ import annotations

import asyncio
import logging
import re
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

import httpx
from sqlalchemy import and_, func, select, text, update
from sqlalchemy.orm import Session

from anteroom.models.buyer_inbox import (
    MARKETPLACES,
    BuyerInboxMessage,
    BuyerInboxOfferAction,
    BuyerInboxReply,
    BuyerInboxSource,
    BuyerInboxThread,
    BuyerOfferApproval,
    BuyerOfferRule,
    BuyerOfferRuleDecision,
)
from anteroom.models.conversation import Conversation
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.listing_promotion import MarketplaceOfferFloor
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.services import ebay_buyer_inbox

log = logging.getLogger("anteroom.buyer_inbox")

READ_TIMEOUT_S = 90
REPLY_TIMEOUT_S = 60
MAX_THREADS = 200
MAX_MESSAGES = 200
MAX_BODY = 4000
MAX_BUYER = 200
MAX_TITLE = 500
INBOX_CAPABILITY = "marketplace.buyer_inbox"
OFFER_ACTION_CAPABILITY = "marketplace.buyer_offer_actions"
OFFER_ACTION_MARKETPLACES = ("ebay", "poshmark", "mercari", "depop")
OFFER_ACTION_TIMEOUT_S = 60
OFFER_ACTION_LABELS = {"accept": "Accept", "decline": "Decline", "counter": "Counter"}
# Typical marketplace selling fees, used only for the offer estimate shown in the inbox.
FEES = {
    "ebay": (Decimal("0.1325"), 30),
    "etsy": (Decimal("0.095"), 25),
    "poshmark": (Decimal("0.20"), 0),
    "mercari": (Decimal("0.10"), 0),
    "depop": (Decimal("0.10"), 30),
}
_SYNC_LOCKS: dict[tuple[str, str], threading.RLock] = {}
_SYNC_LOCKS_GUARD = threading.Lock()


class InboxError(ValueError):
    pass


class OfferActionError(InboxError):
    """A refused offer action before anything was sent to the marketplace."""


class OfferRuleError(InboxError):
    """A refused offer rule save or approval change."""


@dataclass(frozen=True)
class CapturedMessage:
    external_id: str
    from_buyer: bool
    kind: str
    body: str | None
    offer_amount_cents: int | None
    currency: str | None
    unread: bool
    created_at: datetime


@dataclass(frozen=True)
class CapturedThread:
    external_id: str
    buyer: str | None
    listing_id: str | None
    listing_title: str | None
    messages: tuple[CapturedMessage, ...]


def _text(value: object, limit: int, *, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise InboxError("missing text")
        return None
    if not isinstance(value, str):
        raise InboxError("unreadable text")
    if any(ord(char) < 32 and char not in "\n\t" for char in value):
        raise InboxError("unreadable text")
    text = value.strip()
    if len(text) > limit:
        raise InboxError("text too long")
    if required and not text:
        raise InboxError("empty text")
    return text


def _identifier(value: object, limit: int = 256) -> str:
    if not isinstance(value, str):
        raise InboxError("unreadable identifier")
    text = value.strip()
    if not text or len(text) > limit or any(ord(char) < 32 for char in text):
        raise InboxError("unreadable identifier")
    return text


def _moment(value: object) -> datetime:
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise InboxError("unreadable date") from exc
        return parsed.astimezone(UTC).replace(tzinfo=None) if parsed.tzinfo else parsed
    raise InboxError("missing date")


def parse_capture(raw: object) -> list[CapturedThread]:
    if not isinstance(raw, dict) or raw.get("ok") is not True or not isinstance(raw.get("threads"), list):
        raise InboxError("unreadable inbox")
    if len(raw["threads"]) > MAX_THREADS:
        raise InboxError("too many threads")
    threads: list[CapturedThread] = []
    seen_threads: set[str] = set()
    for item in raw["threads"]:
        if not isinstance(item, dict):
            raise InboxError("unreadable thread")
        external_id = _identifier(item.get("id"))
        if external_id in seen_threads:
            raise InboxError("duplicate thread")
        seen_threads.add(external_id)
        buyer = _text(item.get("buyer"), MAX_BUYER)
        listing_id = _text(item.get("listing_id"), 256)
        listing_title = _text(item.get("listing_title"), MAX_TITLE)
        messages_raw = item.get("messages")
        if not isinstance(messages_raw, list) or len(messages_raw) > MAX_MESSAGES:
            raise InboxError("unreadable messages")
        messages: list[CapturedMessage] = []
        seen_messages: set[str] = set()
        for message in messages_raw:
            if not isinstance(message, dict):
                raise InboxError("unreadable message")
            external_message_id = _identifier(message.get("id"))
            if external_message_id in seen_messages:
                raise InboxError("duplicate message")
            seen_messages.add(external_message_id)
            kind = message.get("kind") or "message"
            if kind not in ("message", "offer"):
                raise InboxError("unreadable message kind")
            from_buyer = message.get("from_buyer")
            if not isinstance(from_buyer, bool):
                raise InboxError("unreadable sender")
            body = _text(message.get("body"), MAX_BODY)
            offer_cents = message.get("offer_amount_cents")
            currency = message.get("currency")
            if kind == "offer":
                if type(offer_cents) is not int or offer_cents <= 0 or offer_cents > 100_000_000:
                    raise InboxError("unreadable offer")
                if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
                    raise InboxError("unreadable currency")
            else:
                offer_cents = None
                currency = None
            unread = message.get("unread") is True
            messages.append(CapturedMessage(
                external_message_id, from_buyer, kind, body, offer_cents, currency, unread,
                _moment(message.get("created_at")),
            ))
        messages.sort(key=lambda row: (row.created_at, row.external_id))
        if messages:
            threads.append(CapturedThread(external_id, buyer or None, listing_id or None,
                                          listing_title or None, tuple(messages)))
    return threads


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else None


def _owner(db: Session) -> str:
    owner = getattr(db, "user_id", None)
    if isinstance(owner, str) and owner:
        return owner
    from anteroom.models.ownership import LOCAL_USER_ID
    from anteroom.services.service_context import current

    context = current()
    if context is not None and context.seller_id:
        return str(context.seller_id)
    return LOCAL_USER_ID


def _sync_lock(owner: str, marketplace: str) -> threading.RLock:
    with _SYNC_LOCKS_GUARD:
        return _SYNC_LOCKS.setdefault((owner, marketplace), threading.RLock())


@contextmanager
def _serialize_sync(db: Session, owner: str, marketplace: str):
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key)::bigint)"),
                   {"key": f"buyer-inbox:{owner}:{marketplace}"})
        yield
    else:
        with _sync_lock(owner, marketplace):
            yield


@contextmanager
def _serialize_offer_action(db: Session, owner: str, message_id: str):
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key)::bigint)"),
                   {"key": f"buyer-offer:{owner}:{message_id}"})
        yield
    else:
        with _sync_lock(owner, f"offer-action:{message_id}"):
            yield


def _source_row(db: Session, marketplace: str) -> BuyerInboxSource | None:
    owner = _owner(db)
    return db.scalar(select(BuyerInboxSource).where(
        BuyerInboxSource.user_id == owner, BuyerInboxSource.marketplace == marketplace,
    ))


def _set_source(db: Session, marketplace: str, state: str, *, error_code: str | None = None,
                success: bool = False, now: datetime) -> None:
    owner = _owner(db)
    row = _source_row(db, marketplace)
    if row is None:
        row = BuyerInboxSource(user_id=owner, marketplace=marketplace, state=state)
        db.add(row)
    row.state = state
    row.error_code = error_code
    row.last_attempt_at = now
    if success:
        row.last_success_at = now


def _listing_links(db: Session, marketplace: str, listing_ids: set[str]) -> dict[str, str]:
    owner = _owner(db)
    if not listing_ids:
        return {}
    rows = db.execute(select(MarketplaceListing.listing_id, MarketplaceListing.conversation_id).where(
        MarketplaceListing.user_id == owner, MarketplaceListing.marketplace == marketplace,
        MarketplaceListing.listing_id.in_(listing_ids),
    )).all()
    return {str(listing_id): str(conversation_id) for listing_id, conversation_id in rows if listing_id}


def apply_capture(db: Session, marketplace: str, threads: list[CapturedThread], observed: datetime) -> dict:
    """Store one seller's captured marketplace inbox and refresh source state."""
    if marketplace not in MARKETPLACES:
        raise InboxError("unsupported marketplace")
    owner = _owner(db)
    with _serialize_sync(db, owner, marketplace):
        result = _apply_capture_locked(db, owner, marketplace, threads, observed)
        evaluate_offer_rules(db, owner, observed, commit=True)
        return result


def _apply_capture_locked(db: Session, owner: str, marketplace: str,
                          threads: list[CapturedThread], observed: datetime) -> dict:
    links = _listing_links(db, marketplace, {thread.listing_id for thread in threads if thread.listing_id})
    existing = {
        row.external_thread_id: row
        for row in db.scalars(select(BuyerInboxThread).where(
            BuyerInboxThread.user_id == owner, BuyerInboxThread.marketplace == marketplace,
        ))
    }
    new_threads = 0
    new_messages = 0
    for captured in threads:
        row = existing.get(captured.external_id)
        if row is None:
            row = BuyerInboxThread(
                user_id=owner, marketplace=marketplace, external_thread_id=captured.external_id,
                buyer_name=captured.buyer, listing_id=captured.listing_id, listing_title=captured.listing_title,
                conversation_id=links.get(captured.listing_id or ""), unread_count=0,
                last_activity_at=captured.messages[-1].created_at if captured.messages else None,
                created_at=observed, updated_at=observed,
            )
            db.add(row)
            db.flush()
            existing[captured.external_id] = row
            new_threads += 1
        else:
            if captured.buyer:
                row.buyer_name = captured.buyer
            if captured.listing_id:
                row.listing_id = captured.listing_id
                if captured.listing_id in links:
                    row.conversation_id = links[captured.listing_id]
            if captured.listing_title:
                row.listing_title = captured.listing_title
            row.updated_at = observed
        known = set(db.scalars(select(BuyerInboxMessage.external_message_id).where(
            BuyerInboxMessage.user_id == owner, BuyerInboxMessage.thread_id == row.id,
        )))
        for message in captured.messages:
            if message.external_id in known:
                continue
            db.add(BuyerInboxMessage(
                user_id=owner, thread_id=row.id, external_message_id=message.external_id,
                direction="buyer" if message.from_buyer else "seller", kind=message.kind,
                body=message.body, offer_amount_cents=message.offer_amount_cents,
                currency=message.currency, unread=message.unread and message.from_buyer,
                created_at=message.created_at,
            ))
            new_messages += 1
        db.flush()
        row.unread_count = len(db.scalars(select(BuyerInboxMessage.id).where(
            BuyerInboxMessage.user_id == owner, BuyerInboxMessage.thread_id == row.id,
            BuyerInboxMessage.unread.is_(True), BuyerInboxMessage.direction == "buyer",
        )).all())
        latest = captured.messages[-1].created_at if captured.messages else None
        if latest is not None and (row.last_activity_at is None or latest > row.last_activity_at):
            row.last_activity_at = latest
    _set_source(db, marketplace, "connected", success=True, now=observed)
    db.commit()
    return {"ok": True, "marketplace": marketplace, "threads": new_threads, "messages": new_messages}


def mark_source_error(db: Session, marketplace: str, state: str, error_code: str, now: datetime) -> None:
    owner = _owner(db)
    with _serialize_sync(db, owner, marketplace):
        _set_source(db, marketplace, state, error_code=error_code[:32], now=now)
        db.commit()


def source_states(session_factory=None) -> dict[str, str]:
    """Return this seller's stored inbox source state per marketplace."""
    if session_factory is None:
        from anteroom.database import SessionLocal
        session_factory = SessionLocal
    with session_factory() as db:
        owner = _owner(db)
        rows = db.execute(select(BuyerInboxSource.marketplace, BuyerInboxSource.state).where(
            BuyerInboxSource.user_id == owner,
        )).all()
        return {marketplace: state for marketplace, state in rows}


async def _capture_raw(marketplace: str) -> dict:
    if marketplace == "ebay":
        return await ebay_buyer_inbox.capture()
    from anteroom.services import browser_bridge, cloud_marketplace, cloud_sessions
    from anteroom.services.hosted_browser_relay import relay_for
    from anteroom.services.service_context import current

    use_cloud = await asyncio.to_thread(cloud_sessions.has_active_session, marketplace)
    payload = {"marketplace": marketplace}
    if marketplace == "poshmark":
        from anteroom.services.seller_region import seller_region

        if (await asyncio.to_thread(seller_region)).country == "CA":
            payload["seller_region"] = "CA"
    if use_cloud:
        return await cloud_marketplace.execute(
            marketplace, {"type": "marketplace.buyer_inbox", "payload": payload}, timeout=READ_TIMEOUT_S,
        )
    context = current()
    if context is not None:
        return await relay_for(context.acting_user_id).read(
            "marketplace.buyer_inbox", payload, READ_TIMEOUT_S)
    from anteroom.services.extension_connection import current_extension

    manager = current_extension()
    if not manager.connected:
        raise browser_bridge.BrowserBridgeError("Connect Chrome first.")
    if INBOX_CAPABILITY not in manager.capabilities:
        raise browser_bridge.BrowserBridgeError("Update Anteroom Bridge in Chrome to read your buyer inbox from the web.")
    return await browser_bridge.request(
        SimpleNamespace(id=None), "marketplace.buyer_inbox",
        payload, timeout=READ_TIMEOUT_S,
    )


def _source_failure(error: Exception) -> tuple[str, str]:
    from anteroom.services import browser_bridge, cloud_marketplace
    from anteroom.services.ebay_client import EbayFailure
    from anteroom.services.hosted_browser_relay import ChromeReadError
    from anteroom.services.marketplace_accounts import SignInRequired

    if isinstance(error, SignInRequired):
        return "signed_out", "signed_out"
    if isinstance(error, EbayFailure):
        if error.http_status in (401, 403) or error.code == "signed_out":
            return "signed_out", "signed_out"
        return "error", "rejected"
    if isinstance(error, (ChromeReadError, browser_bridge.BrowserBridgeError,
                          cloud_marketplace.CloudExecutionUnavailable)):
        text = str(error)
        if "Update Anteroom Bridge" in text:
            return "unavailable", "bridge_update"
        return ("unavailable", "chrome_disconnected") if "Chrome" in text else ("unavailable", "unavailable")
    if isinstance(error, TimeoutError):
        return "error", "timeout"
    if isinstance(error, httpx.TimeoutException):
        return "error", "timeout"
    if isinstance(error, httpx.HTTPError):
        return "error", "network"
    return "error", "network"


async def sync_marketplace(marketplace: str, *, session_factory=None, now: datetime | None = None) -> dict:
    """Read one marketplace's buyer inbox and store it. Nothing on the marketplace changes."""
    if marketplace not in MARKETPLACES:
        return {"marketplace": marketplace, "ok": False, "state": "error", "error_code": "unsupported"}
    observed = now or _now()
    if session_factory is None:
        from anteroom.database import SessionLocal
        session_factory = SessionLocal
    from anteroom.services import browser_bridge, cloud_marketplace, cloud_sessions
    from anteroom.services.ebay_client import EbayFailure
    from anteroom.services.hosted_browser_relay import ChromeReadError
    from anteroom.services.marketplace_accounts import SignInRequired
    from anteroom.services.marketplace_errors import background_operation

    with background_operation("marketplace.buyer_inbox"):
        try:
            async with asyncio.timeout(READ_TIMEOUT_S):
                raw = await _capture_raw(marketplace)
        except (SignInRequired, EbayFailure, ChromeReadError, browser_bridge.BrowserBridgeError,
                cloud_marketplace.CloudExecutionUnavailable, cloud_sessions.CloudSessionError,
                httpx.HTTPError, TimeoutError, OSError, ValueError, KeyError, TypeError) as exc:
            state, code = _source_failure(exc)
            await asyncio.to_thread(_mark_error, session_factory, marketplace, state, code, observed)
            log.info("buyer inbox %s read failed (%s)", marketplace, code)
            return {"marketplace": marketplace, "ok": False, "state": state, "error_code": code}
    if not isinstance(raw, dict) or raw.get("ok") is not True:
        raw_code = raw.get("error_code") if isinstance(raw, dict) else None
        code: str = raw_code if isinstance(raw_code, str) and raw_code else "network"
        state = "signed_out" if code == "signed_out" else "unavailable" if code in ("unavailable", "not_supported", "chrome_disconnected") else "error"
        await asyncio.to_thread(_mark_error, session_factory, marketplace, state, code, observed)
        log.info("buyer inbox %s read refused (%s)", marketplace, code[:32])
        return {"marketplace": marketplace, "ok": False, "state": state, "error_code": code[:32]}
    try:
        threads = parse_capture(raw)
    except InboxError:
        await asyncio.to_thread(_mark_error, session_factory, marketplace, "error", "schema_drift", observed)
        log.info("buyer inbox %s returned unreadable data", marketplace)
        return {"marketplace": marketplace, "ok": False, "state": "error", "error_code": "schema_drift"}
    result = await asyncio.to_thread(_store_capture, session_factory, marketplace, threads, observed)
    log.info("buyer inbox %s read: %s threads, %s messages", marketplace, result["threads"], result["messages"])
    return result


def _mark_error(session_factory, marketplace: str, state: str, code: str, observed: datetime) -> None:
    with session_factory() as db:
        mark_source_error(db, marketplace, state, code, observed)


def _store_capture(session_factory, marketplace: str, threads: list[CapturedThread], observed: datetime) -> dict:
    with session_factory() as db:
        return apply_capture(db, marketplace, threads, observed)


def _cents(value: object) -> int | None:
    if value is None:
        return None
    try:
        amount = Decimal(str(value).strip().replace("$", "").replace(",", ""))
    except InvalidOperation:
        return None
    return int((amount * 100).quantize(Decimal("1"))) if amount.is_finite() and amount >= 0 else None


def _listing_values(db: Session, thread: BuyerInboxThread) -> tuple[int | None, int | None, int | None, str, str]:
    owner = _owner(db)
    price_cents = cost_cents = None
    title = thread.listing_title
    notes = ""
    if thread.conversation_id:
        conv = db.get(Conversation, thread.conversation_id)
        if conv is not None and conv.user_id == owner:
            title = conv.title or title
            notes = conv.notes or ""
            row = db.execute(select(ListingRevision.listing_json).join(
                Listing, Listing.current_revision_id == ListingRevision.id,
            ).where(
                Listing.user_id == owner, Listing.conversation_id == thread.conversation_id,
                ListingRevision.user_id == owner,
            ).limit(1)).first()
            if row and isinstance(row[0], dict):
                price_cents = _cents(row[0].get("price"))
                cost_cents = _cents(row[0].get("cost"))
    floor = None
    if thread.listing_id or thread.conversation_id:
        query = select(MarketplaceOfferFloor).where(
            MarketplaceOfferFloor.user_id == owner, MarketplaceOfferFloor.marketplace == thread.marketplace,
        )
        if thread.listing_id:
            query = query.where(MarketplaceOfferFloor.listing_id == thread.listing_id)
        elif thread.conversation_id:
            query = query.where(MarketplaceOfferFloor.conversation_id == thread.conversation_id)
        floor_row = db.scalar(query.limit(1))
        floor = floor_row.floor_cents if floor_row is not None else None
    return price_cents, cost_cents, floor, notes, (title or "Untitled listing")


def _valuation(marketplace: str, amount_cents: int, *, listing_price_cents: int | None,
               cost_cents: int | None, floor_cents: int | None, currency: str | None) -> dict:
    rate, fixed = FEES.get(marketplace, (Decimal("0.10"), 0))
    fees = int((Decimal(amount_cents) * rate).quantize(Decimal("1"), rounding="ROUND_HALF_UP")) + fixed
    net = amount_cents - fees
    actions = _offer_action_options(
        marketplace, floor_cents=floor_cents, listing_price_cents=listing_price_cents,
        offer_amount_cents=amount_cents,
    )
    return {
        "listing_price_cents": listing_price_cents,
        "offer_amount_cents": amount_cents,
        "floor_cents": floor_cents,
        "cost_cents": cost_cents,
        "estimated_fees_cents": fees,
        "estimated_net_cents": net,
        "estimated_profit_cents": net - cost_cents if cost_cents is not None else None,
        "below_floor": floor_cents is not None and amount_cents < floor_cents,
        "currency": currency or "USD",
        **actions,
    }


def _offer_action_options(marketplace: str, *, floor_cents: int | None,
                          listing_price_cents: int | None, offer_amount_cents: int) -> dict:
    if marketplace not in OFFER_ACTION_MARKETPLACES:
        return {
            "can_accept": False, "can_decline": False, "can_counter": False,
            "counter_min_cents": None, "counter_max_cents": None,
            "action_note": "Offer actions are not available on this marketplace.",
        }
    if floor_cents is None:
        return {
            "can_accept": True, "can_decline": True, "can_counter": False,
            "counter_min_cents": None, "counter_max_cents": None,
            "action_note": "Set an offer floor before countering.",
        }
    minimum = max(floor_cents, offer_amount_cents + 1)
    maximum = listing_price_cents
    can_counter = maximum is None or maximum >= minimum
    note = None
    if not can_counter:
        note = "Your floor is above the listing price, so this offer cannot be countered."
    return {
        "can_accept": True, "can_decline": True, "can_counter": can_counter,
        "counter_min_cents": minimum if can_counter else None,
        "counter_max_cents": maximum if can_counter else None,
        "action_note": note,
    }


def _offer_action_view(row: BuyerInboxOfferAction) -> dict:
    return {
        "id": row.id, "thread_id": row.thread_id, "message_id": row.message_id,
        "marketplace": row.marketplace, "action": row.action,
        "offer_amount_cents": row.offer_amount_cents,
        "counter_amount_cents": row.counter_amount_cents,
        "floor_cents": row.floor_cents, "listing_price_cents": row.listing_price_cents,
        "currency": row.currency, "client_request_id": row.client_request_id,
        "status": row.status, "error_class": row.error_class,
        "external_receipt_id": row.external_receipt_id,
        "created_at": _iso(row.created_at), "finished_at": _iso(row.finished_at),
    }


def _dollars(cents: int) -> str:
    return f"${cents / 100:.2f}"


def _external_offer_id(external_message_id: str, marketplace: str) -> str:
    if marketplace == "ebay" and external_message_id.startswith("offer:"):
        return external_message_id[6:]
    if external_message_id.startswith("offer-"):
        return external_message_id[6:]
    return external_message_id


def _message_view(row: BuyerInboxMessage, marketplace: str, price_cents, cost_cents, floor_cents) -> dict:
    offer = None
    if row.kind == "offer" and row.offer_amount_cents:
        offer = _valuation(marketplace, row.offer_amount_cents, listing_price_cents=price_cents,
                           cost_cents=cost_cents, floor_cents=floor_cents, currency=row.currency)
    return {
        "id": row.id, "external_message_id": row.external_message_id, "direction": row.direction,
        "kind": row.kind, "body": row.body, "offer_amount_cents": row.offer_amount_cents,
        "currency": row.currency, "unread": bool(row.unread), "created_at": _iso(row.created_at),
        "offer": offer,
    }


def _source_view(row: BuyerInboxSource) -> dict:
    return {
        "marketplace": row.marketplace, "state": row.state, "error_code": row.error_code,
        "last_success_at": _iso(row.last_success_at), "last_attempt_at": _iso(row.last_attempt_at),
    }


def inbox_list(db: Session, *, limit: int = 100) -> dict:
    owner = _owner(db)
    sources = list(db.scalars(select(BuyerInboxSource).where(
        BuyerInboxSource.user_id == owner,
    ).order_by(BuyerInboxSource.marketplace)))
    threads = list(db.scalars(select(BuyerInboxThread).where(
        BuyerInboxThread.user_id == owner,
    ).order_by(BuyerInboxThread.last_activity_at.desc(), BuyerInboxThread.updated_at.desc()).limit(limit)))
    summaries = []
    for thread in threads:
        price_cents, cost_cents, floor_cents, _notes, title = _listing_values(db, thread)
        latest = db.scalar(select(BuyerInboxMessage).where(
            BuyerInboxMessage.user_id == owner, BuyerInboxMessage.thread_id == thread.id,
        ).order_by(BuyerInboxMessage.created_at.desc(), BuyerInboxMessage.id.desc()).limit(1))
        latest_offer = db.scalar(select(BuyerInboxMessage).where(
            BuyerInboxMessage.user_id == owner, BuyerInboxMessage.thread_id == thread.id,
            BuyerInboxMessage.kind == "offer",
        ).order_by(BuyerInboxMessage.created_at.desc(), BuyerInboxMessage.id.desc()).limit(1))
        summaries.append({
            "id": thread.id, "marketplace": thread.marketplace, "buyer": thread.buyer_name,
            "conversation_id": thread.conversation_id, "listing_id": thread.listing_id,
            "listing_title": title, "unread_count": thread.unread_count,
            "last_activity_at": _iso(thread.last_activity_at),
            "latest_message": _message_view(latest, thread.marketplace, price_cents, cost_cents, floor_cents)
            if latest is not None else None,
            "latest_offer": _valuation(thread.marketplace, latest_offer.offer_amount_cents,
                                       listing_price_cents=price_cents, cost_cents=cost_cents,
                                       floor_cents=floor_cents, currency=latest_offer.currency)
            if latest_offer is not None and latest_offer.offer_amount_cents else None,
        })
    return {
        "sources": [_source_view(row) for row in sources],
        "threads": summaries,
        "unread_total": int(db.scalar(select(func.coalesce(func.sum(BuyerInboxThread.unread_count), 0)).where(
            BuyerInboxThread.user_id == owner,
        )) or 0),
    }


def thread_detail(db: Session, thread_id: str, *, mark_read: bool = False) -> dict | None:
    owner = _owner(db)
    thread = db.scalar(select(BuyerInboxThread).where(
        BuyerInboxThread.user_id == owner, BuyerInboxThread.id == thread_id,
    ))
    if thread is None:
        return None
    price_cents, cost_cents, floor_cents, notes, title = _listing_values(db, thread)
    messages = list(db.scalars(select(BuyerInboxMessage).where(
        BuyerInboxMessage.user_id == owner, BuyerInboxMessage.thread_id == thread.id,
    ).order_by(BuyerInboxMessage.created_at, BuyerInboxMessage.id)))
    replies = list(db.scalars(select(BuyerInboxReply).where(
        BuyerInboxReply.user_id == owner, BuyerInboxReply.thread_id == thread.id,
    ).order_by(BuyerInboxReply.created_at, BuyerInboxReply.id)))
    offer_actions = list(db.scalars(select(BuyerInboxOfferAction).where(
        BuyerInboxOfferAction.user_id == owner, BuyerInboxOfferAction.thread_id == thread.id,
    ).order_by(BuyerInboxOfferAction.created_at, BuyerInboxOfferAction.id)))
    offer_decisions = list(db.scalars(select(BuyerOfferRuleDecision).where(
        BuyerOfferRuleDecision.user_id == owner, BuyerOfferRuleDecision.thread_id == thread.id,
    ).order_by(BuyerOfferRuleDecision.created_at, BuyerOfferRuleDecision.id)))
    if mark_read:
        db.execute(update(BuyerInboxMessage).where(
            BuyerInboxMessage.user_id == owner, BuyerInboxMessage.thread_id == thread.id,
            BuyerInboxMessage.unread.is_(True),
        ).values(unread=False))
        thread.unread_count = 0
        db.commit()
    return {
        "thread": {
            "id": thread.id, "marketplace": thread.marketplace, "buyer": thread.buyer_name,
            "conversation_id": thread.conversation_id, "listing_id": thread.listing_id,
            "listing_title": title, "unread_count": thread.unread_count,
            "last_activity_at": _iso(thread.last_activity_at),
        },
        "messages": [_message_view(row, thread.marketplace, price_cents, cost_cents, floor_cents)
                     for row in messages],
        "replies": [{
            "id": row.id, "client_request_id": row.client_request_id, "body": row.body,
            "status": row.status, "error_class": row.error_class,
            "external_message_id": row.external_message_id,
            "created_at": _iso(row.created_at), "sent_at": _iso(row.sent_at),
        } for row in replies],
        "offer_actions": [_offer_action_view(row) for row in offer_actions],
        "offer_decisions": [_decision_view(row) for row in offer_decisions],
        "listing": {
            "conversation_id": thread.conversation_id, "listing_id": thread.listing_id,
            "title": title, "price_cents": price_cents, "cost_cents": cost_cents,
            "floor_cents": floor_cents, "notes": notes,
        },
    }


def prepare_offer_action(
    db: Session, thread_id: str, message_id: str, *, action: str,
    counter_amount_cents: int | None, client_request_id: str,
    floor_override_cents: int | None = None,
) -> dict | None:
    owner = _owner(db)
    request_id = _identifier(client_request_id, 64)
    with _serialize_offer_action(db, owner, message_id):
        return _prepare_offer_action_locked(
            db, owner, request_id, thread_id, message_id, action, counter_amount_cents,
            floor_override_cents=floor_override_cents,
        )


def _prepare_offer_action_locked(
    db: Session, owner: str, request_id: str, thread_id: str, message_id: str,
    action: str, counter_amount_cents: int | None,
    *, floor_override_cents: int | None = None, approval_id: str | None = None,
) -> dict | None:
    thread = db.scalar(select(BuyerInboxThread).where(
        BuyerInboxThread.user_id == owner, BuyerInboxThread.id == thread_id,
    ))
    message = db.scalar(select(BuyerInboxMessage).where(
        BuyerInboxMessage.user_id == owner, BuyerInboxMessage.thread_id == thread_id,
        BuyerInboxMessage.id == message_id,
    )) if thread is not None else None
    if thread is None or message is None:
        return None
    existing = db.scalar(select(BuyerInboxOfferAction).where(
        BuyerInboxOfferAction.user_id == owner,
        BuyerInboxOfferAction.client_request_id == request_id,
    ))
    if existing is not None:
        if existing.thread_id != thread.id or existing.message_id != message.id:
            raise OfferActionError("This request id belongs to another offer action.")
        return {"existing": True, "action": _offer_action_view(existing)}
    if action not in OFFER_ACTION_LABELS:
        raise OfferActionError("Choose accept, decline or counter.")
    if thread.marketplace not in OFFER_ACTION_MARKETPLACES:
        raise OfferActionError("Offer actions are not available on this marketplace.")
    if message.kind != "offer" or message.direction != "buyer" or not message.offer_amount_cents:
        raise OfferActionError("This message is not an incoming buyer offer.")
    if not thread.listing_id:
        raise OfferActionError("This offer is missing its marketplace listing.")
    blocking = db.scalar(select(BuyerInboxOfferAction.id).where(
        BuyerInboxOfferAction.user_id == owner,
        BuyerInboxOfferAction.thread_id == thread.id,
        BuyerInboxOfferAction.message_id == message.id,
        BuyerInboxOfferAction.status.in_(("pending", "sent", "unconfirmed")),
    ).limit(1))
    if blocking is not None:
        raise OfferActionError(
            "This offer already has an action waiting, confirmed or unconfirmed. Check the marketplace before acting again."
        )
    price_cents, _cost_cents, saved_floor_cents, _notes, _title = _listing_values(db, thread)
    if floor_override_cents is not None:
        floor_cents = (
            max(floor_override_cents, saved_floor_cents)
            if saved_floor_cents is not None else floor_override_cents
        )
    else:
        floor_cents = saved_floor_cents
    offer_cents = message.offer_amount_cents
    currency = message.currency or "USD"
    if action == "counter":
        if type(counter_amount_cents) is not int or counter_amount_cents <= 0 or counter_amount_cents > 100_000_000:
            raise OfferActionError("Enter a valid counter amount.")
        if floor_cents is None:
            raise OfferActionError("Set a saved offer floor for this listing before countering.")
        if counter_amount_cents < floor_cents:
            raise OfferActionError(f"Counter must be at least your saved floor of {_dollars(floor_cents)}.")
        if counter_amount_cents <= offer_cents:
            raise OfferActionError("Counter must be more than the buyer's offer.")
        if price_cents is not None and counter_amount_cents > price_cents:
            raise OfferActionError(f"Counter cannot be more than the listing price of {_dollars(price_cents)}.")
        options = _offer_action_options(
            thread.marketplace, floor_cents=floor_cents,
            listing_price_cents=price_cents, offer_amount_cents=offer_cents,
        )
        if not options["can_counter"]:
            raise OfferActionError(options.get("action_note") or "This offer cannot be countered within your floor.")
    elif counter_amount_cents is not None:
        raise OfferActionError("Only a counter offer has an amount.")
    row = BuyerInboxOfferAction(
        user_id=owner, thread_id=thread.id, message_id=message.id,
        marketplace=thread.marketplace, listing_id=thread.listing_id, action=action,
        offer_amount_cents=offer_cents,
        counter_amount_cents=counter_amount_cents if action == "counter" else None,
        currency=currency, floor_cents=floor_cents, listing_price_cents=price_cents,
        client_request_id=request_id, status="pending", created_at=_now(),
    )
    db.add(row)
    db.flush()
    if approval_id is None:
        pending_approvals = list(db.scalars(select(BuyerOfferApproval).where(
            BuyerOfferApproval.user_id == owner,
            BuyerOfferApproval.thread_id == thread.id,
            BuyerOfferApproval.message_id == message.id,
            BuyerOfferApproval.status == "pending",
        )))
        for approval in pending_approvals:
            approval.status = "approved"
            approval.action_id = row.id
            approval.decided_at = _now()
            approval.decided_by = "seller"
    db.commit()
    return {
        "existing": False, "action_id": row.id, "action": action,
        "approval_id": approval_id,
        "marketplace": thread.marketplace, "listing_id": thread.listing_id,
        "external_thread_id": thread.external_thread_id,
        "external_message_id": message.external_message_id,
        "offer_amount_cents": offer_cents,
        "counter_amount_cents": row.counter_amount_cents,
        "currency": currency,
    }


def settle_offer_action(
    db: Session, action_id: str, status: str, error_class: str | None = None,
    external_receipt_id: str | None = None,
) -> dict | None:
    owner = _owner(db)
    row = db.scalar(select(BuyerInboxOfferAction).where(
        BuyerInboxOfferAction.user_id == owner, BuyerInboxOfferAction.id == action_id,
    ))
    if row is None:
        return None
    row.status = status
    row.error_class = error_class[:32] if error_class else None
    row.external_receipt_id = external_receipt_id
    if status in ("sent", "failed", "unconfirmed"):
        row.finished_at = _now()
    db.commit()
    return _offer_action_view(row)


def _rule_view(row: BuyerOfferRule | None, marketplace: str) -> dict:
    if row is None:
        return {
            "marketplace": marketplace, "configured": False, "enabled": False,
            "floor_cents": None, "counter_band_min_cents": None, "counter_band_max_cents": None,
            "below_band_action": "decline", "confirmed_at": None, "updated_at": None,
        }
    return {
        "marketplace": row.marketplace, "configured": True, "enabled": row.enabled,
        "floor_cents": row.floor_cents, "counter_band_min_cents": row.counter_band_min_cents,
        "counter_band_max_cents": row.counter_band_max_cents,
        "below_band_action": row.below_band_action,
        "confirmed_at": _iso(row.confirmed_at), "updated_at": _iso(row.updated_at),
    }


def _decision_view(row: BuyerOfferRuleDecision) -> dict:
    return {
        "id": row.id, "rule_id": row.rule_id, "thread_id": row.thread_id,
        "message_id": row.message_id, "marketplace": row.marketplace,
        "listing_id": row.listing_id, "offer_amount_cents": row.offer_amount_cents,
        "counter_amount_cents": row.counter_amount_cents, "floor_cents": row.floor_cents,
        "listing_price_cents": row.listing_price_cents, "currency": row.currency or "USD",
        "recommendation": row.recommendation, "reason": row.reason, "detail": row.detail,
        "created_at": _iso(row.created_at),
    }


def _approval_view(row: BuyerOfferApproval, action: BuyerInboxOfferAction | None = None) -> dict:
    return {
        "id": row.id, "rule_id": row.rule_id, "decision_id": row.decision_id,
        "thread_id": row.thread_id, "message_id": row.message_id,
        "marketplace": row.marketplace, "conversation_id": row.conversation_id,
        "listing_id": row.listing_id, "title": row.title, "action": row.action,
        "offer_amount_cents": row.offer_amount_cents,
        "counter_amount_cents": row.counter_amount_cents, "floor_cents": row.floor_cents,
        "listing_price_cents": row.listing_price_cents, "currency": row.currency or "USD",
        "reason": row.reason, "detail": row.detail, "status": row.status,
        "action_id": row.action_id,
        "linked_action": _offer_action_view(action) if action is not None else None,
        "created_at": _iso(row.created_at), "decided_at": _iso(row.decided_at),
    }


def _approval_action(db: Session, owner: str, row: BuyerOfferApproval) -> BuyerInboxOfferAction | None:
    if not row.action_id:
        return None
    return db.scalar(select(BuyerInboxOfferAction).where(
        BuyerInboxOfferAction.user_id == owner, BuyerInboxOfferAction.id == row.action_id,
    ))


def offer_rules(db: Session) -> dict:
    owner = _owner(db)
    rows = {
        row.marketplace: row for row in db.scalars(select(BuyerOfferRule).where(
            BuyerOfferRule.user_id == owner,
        ))
    }
    return {"rules": [_rule_view(rows.get(marketplace), marketplace)
                      for marketplace in OFFER_ACTION_MARKETPLACES]}


def save_offer_rule(
    db: Session, marketplace: str, *, floor_cents: int | None,
    counter_band_min_cents: int, counter_band_max_cents: int,
    below_band_action: str, enabled: bool, confirm: bool,
) -> dict:
    owner = _owner(db)
    if marketplace not in OFFER_ACTION_MARKETPLACES:
        raise OfferRuleError("Offer rules are available for eBay, Poshmark, Mercari and Depop.")
    if floor_cents is not None and (
        type(floor_cents) is not int or floor_cents <= 0 or floor_cents > 100_000_000
    ):
        raise OfferRuleError("Enter a valid shared floor amount.")
    if (type(counter_band_min_cents) is not int or type(counter_band_max_cents) is not int
            or counter_band_min_cents <= 0 or counter_band_max_cents <= 0
            or counter_band_max_cents > 100_000_000):
        raise OfferRuleError("Enter a valid counter band.")
    if counter_band_min_cents > counter_band_max_cents:
        raise OfferRuleError("The counter band minimum cannot be more than its maximum.")
    if below_band_action not in ("decline", "leave_unanswered"):
        raise OfferRuleError("Choose decline or leave unanswered for offers below the band.")
    if enabled and confirm is not True:
        raise OfferRuleError("Confirm you understand what this offer rule will do before turning it on.")
    row = db.scalar(select(BuyerOfferRule).where(
        BuyerOfferRule.user_id == owner, BuyerOfferRule.marketplace == marketplace,
    ))
    now = _now()
    if row is None:
        row = BuyerOfferRule(user_id=owner, marketplace=marketplace, created_at=now)
        db.add(row)
    row.floor_cents = floor_cents
    row.counter_band_min_cents = counter_band_min_cents
    row.counter_band_max_cents = counter_band_max_cents
    row.below_band_action = below_band_action
    row.enabled = bool(enabled)
    row.confirmed_at = now if enabled else None
    row.updated_at = now
    db.commit()
    evaluate_offer_rules(db, owner, now, commit=True)
    return _rule_view(row, marketplace)


def evaluate_offer_rules(
    db: Session, owner: str | None = None, now: datetime | None = None, *, commit: bool = True,
) -> dict:
    resolved_owner = owner or _owner(db)
    observed = now or _now()
    with _serialize_offer_action(db, resolved_owner, "rules"):
        return _evaluate_offer_rules_locked(db, resolved_owner, observed, commit=commit)


def _evaluate_offer_rules_locked(
    db: Session, owner: str, observed: datetime, *, commit: bool,
) -> dict:
    rules = {
        row.marketplace: row for row in db.scalars(select(BuyerOfferRule).where(
            BuyerOfferRule.user_id == owner, BuyerOfferRule.enabled.is_(True),
            BuyerOfferRule.marketplace.in_(OFFER_ACTION_MARKETPLACES),
        ))
    }
    counts = {"decisions": 0, "approvals": 0}
    if not rules:
        return counts
    decided_messages = set(db.scalars(select(BuyerOfferRuleDecision.message_id).where(
        BuyerOfferRuleDecision.user_id == owner,
    )))
    rows = db.execute(select(BuyerInboxMessage, BuyerInboxThread).join(
        BuyerInboxThread,
        and_(
            BuyerInboxThread.user_id == BuyerInboxMessage.user_id,
            BuyerInboxThread.id == BuyerInboxMessage.thread_id,
        ),
    ).where(
        BuyerInboxMessage.user_id == owner,
        BuyerInboxMessage.kind == "offer",
        BuyerInboxMessage.direction == "buyer",
        BuyerInboxThread.marketplace.in_(list(rules)),
    ).order_by(BuyerInboxMessage.created_at.desc(), BuyerInboxMessage.id).limit(500)).all()
    for message, thread in rows:
        if message.id in decided_messages:
            continue
        rule = rules[thread.marketplace]
        offer_cents = message.offer_amount_cents
        if offer_cents is None:
            continue
        existing_action = db.scalar(select(BuyerInboxOfferAction.id).where(
            BuyerInboxOfferAction.user_id == owner,
            BuyerInboxOfferAction.thread_id == thread.id,
            BuyerInboxOfferAction.message_id == message.id,
        ).limit(1))
        price_cents, _cost, item_floor, _notes, title = _listing_values(db, thread)
        if existing_action is not None:
            recommendation, counter_cents = "none", None
            reason = "action_already_recorded"
            detail = "This offer already has a recorded offer action."
            floor_cents = item_floor if item_floor is not None else rule.floor_cents
        else:
            effective_floor = item_floor if item_floor is not None else rule.floor_cents
            floor_cents = effective_floor
            if effective_floor is None:
                recommendation, counter_cents = "none", None
                reason = "missing_floor"
                detail = "No saved item floor or shared rule floor is set."
            elif offer_cents >= effective_floor:
                recommendation, counter_cents = "accept", None
                reason = "at_or_above_floor"
                detail = f"Offer is at or above the {_dollars(effective_floor)} floor."
            elif rule.counter_band_min_cents <= offer_cents <= rule.counter_band_max_cents:
                if price_cents is not None and effective_floor > price_cents:
                    recommendation, counter_cents = "none", None
                    reason = "floor_above_listing_price"
                    detail = (
                        f"The {_dollars(effective_floor)} floor is above the "
                        f"{_dollars(price_cents)} listing price."
                    )
                else:
                    recommendation, counter_cents = "counter", effective_floor
                    reason = "inside_counter_band"
                    detail = (
                        f"Offer is inside your counter band; counter at the "
                        f"{_dollars(effective_floor)} floor."
                    )
            elif offer_cents < rule.counter_band_min_cents:
                recommendation = "decline" if rule.below_band_action == "decline" else "leave_unanswered"
                counter_cents = None
                reason = "below_counter_band"
                detail = f"Offer is below your {_dollars(rule.counter_band_min_cents)} minimum."
            else:
                recommendation, counter_cents = "decline", None
                reason = "below_floor_outside_counter_band"
                detail = (
                    f"Offer is below your {_dollars(effective_floor)} floor and "
                    "outside your counter band."
                )
        decision = BuyerOfferRuleDecision(
            user_id=owner, rule_id=rule.id, thread_id=thread.id, message_id=message.id,
            marketplace=thread.marketplace, listing_id=thread.listing_id,
            offer_amount_cents=offer_cents, counter_amount_cents=counter_cents,
            floor_cents=floor_cents, listing_price_cents=price_cents,
            currency=message.currency or "USD", recommendation=recommendation,
            reason=reason, detail=detail, created_at=observed,
        )
        db.add(decision)
        db.flush()
        decided_messages.add(message.id)
        counts["decisions"] += 1
        if recommendation in ("accept", "decline", "counter"):
            db.add(BuyerOfferApproval(
                user_id=owner, rule_id=rule.id, decision_id=decision.id,
                thread_id=thread.id, message_id=message.id, marketplace=thread.marketplace,
                listing_id=thread.listing_id, conversation_id=thread.conversation_id,
                title=thread.listing_title or title, action=recommendation,
                offer_amount_cents=offer_cents, counter_amount_cents=counter_cents,
                floor_cents=floor_cents, listing_price_cents=price_cents,
                currency=message.currency or "USD", reason=reason, detail=detail,
                status="pending", created_at=observed,
            ))
            counts["approvals"] += 1
    db.flush()
    if commit:
        db.commit()
    return counts


def offer_approvals(db: Session, status: str = "pending") -> dict:
    owner = _owner(db)
    if status not in ("pending", "approved", "dismissed", "all"):
        raise OfferRuleError("Choose pending, approved, dismissed or all approvals.")
    query = select(BuyerOfferApproval).where(BuyerOfferApproval.user_id == owner)
    if status != "all":
        query = query.where(BuyerOfferApproval.status == status)
    rows = list(db.scalars(query.order_by(BuyerOfferApproval.created_at.desc(), BuyerOfferApproval.id).limit(200)))
    return {"approvals": [
        _approval_view(row, _approval_action(db, owner, row)) for row in rows
    ]}


def prepare_approval_action(db: Session, approval_id: str, client_request_id: str) -> dict | None:
    owner = _owner(db)
    request_id = _identifier(client_request_id, 64)
    approval = db.scalar(select(BuyerOfferApproval).where(
        BuyerOfferApproval.user_id == owner, BuyerOfferApproval.id == approval_id,
    ))
    if approval is None:
        return None
    with _serialize_offer_action(db, owner, approval.message_id):
        approval = db.scalar(select(BuyerOfferApproval).where(
            BuyerOfferApproval.user_id == owner, BuyerOfferApproval.id == approval_id,
        ))
        if approval is None:
            return None
        if approval.status == "dismissed":
            raise OfferActionError("This offer approval was dismissed.")
        linked = _approval_action(db, owner, approval)
        if approval.status == "approved":
            return {
                "existing": True, "approval": _approval_view(approval, linked),
                "action": _offer_action_view(linked) if linked is not None else None,
            }
        thread = db.scalar(select(BuyerInboxThread).where(
            BuyerInboxThread.user_id == owner, BuyerInboxThread.id == approval.thread_id,
        ))
        if thread is None:
            raise OfferActionError("This buyer offer no longer exists.")
        _price, _cost, saved_floor, _notes, _title = _listing_values(db, thread)
        current_floor = saved_floor
        if current_floor is None:
            rule = db.scalar(select(BuyerOfferRule).where(
                BuyerOfferRule.user_id == owner, BuyerOfferRule.id == approval.rule_id,
            ))
            current_floor = rule.floor_cents if rule is not None else None
        snapshot_floor = approval.floor_cents if approval.floor_cents is not None else 0
        if current_floor is not None and current_floor > snapshot_floor:
            raise OfferActionError(
                f"Your floor is now {_dollars(current_floor)}; this approval was computed for the "
                f"older {_dollars(snapshot_floor)} floor. Dismiss it and review the offer again."
            )
        prepared = _prepare_offer_action_locked(
            db, owner, request_id, approval.thread_id, approval.message_id,
            approval.action, approval.counter_amount_cents,
            floor_override_cents=approval.floor_cents, approval_id=approval.id,
        )
        if prepared is None:
            raise OfferActionError("This buyer offer no longer exists.")
        if prepared.get("existing"):
            action = db.scalar(select(BuyerInboxOfferAction).where(
                BuyerInboxOfferAction.user_id == owner,
                BuyerInboxOfferAction.id == prepared["action"]["id"],
            ))
            if action is not None:
                approval.action_id = action.id
            if action is not None and action.status in ("sent", "unconfirmed"):
                approval.status = "approved"
                approval.decided_at = _now()
                approval.decided_by = "seller"
            db.commit()
            return {
                "existing": True, "approval": _approval_view(approval, action),
                "action": _offer_action_view(action) if action is not None else None,
            }
        approval = db.scalar(select(BuyerOfferApproval).where(
            BuyerOfferApproval.user_id == owner, BuyerOfferApproval.id == approval_id,
        ))
        if approval is None:
            return None
        approval.action_id = prepared["action_id"]
        db.commit()
        prepared["approval"] = _approval_view(approval, None)
        return prepared


def settle_offer_approval(
    db: Session, approval_id: str, action_id: str, status: str,
    error_class: str | None = None, external_receipt_id: str | None = None,
) -> dict | None:
    owner = _owner(db)
    approval = db.scalar(select(BuyerOfferApproval).where(
        BuyerOfferApproval.user_id == owner, BuyerOfferApproval.id == approval_id,
    ))
    action = db.scalar(select(BuyerInboxOfferAction).where(
        BuyerInboxOfferAction.user_id == owner, BuyerInboxOfferAction.id == action_id,
    ))
    if approval is None or action is None:
        return None
    action.status = status
    action.error_class = error_class[:32] if error_class else None
    action.external_receipt_id = external_receipt_id
    if status in ("sent", "failed", "unconfirmed"):
        action.finished_at = _now()
    approval.action_id = action.id
    if approval.status != "dismissed":
        if status in ("sent", "unconfirmed"):
            approval.status = "approved"
            approval.decided_at = _now()
            approval.decided_by = "seller"
        else:
            approval.status = "pending"
            approval.decided_at = None
            approval.decided_by = None
    db.commit()
    return {
        "approval": _approval_view(approval, action),
        "action": _offer_action_view(action),
        "sent": status == "sent",
    }


def dismiss_offer_approval(db: Session, approval_id: str) -> dict | None:
    owner = _owner(db)
    approval = db.scalar(select(BuyerOfferApproval).where(
        BuyerOfferApproval.user_id == owner, BuyerOfferApproval.id == approval_id,
    ))
    if approval is None:
        return None
    with _serialize_offer_action(db, owner, approval.message_id):
        approval = db.scalar(select(BuyerOfferApproval).where(
            BuyerOfferApproval.user_id == owner, BuyerOfferApproval.id == approval_id,
        ))
        if approval is None:
            return None
        if approval.status == "dismissed":
            return _approval_view(approval, _approval_action(db, owner, approval))
        linked = _approval_action(db, owner, approval)
        active = db.scalar(select(BuyerInboxOfferAction.id).where(
            BuyerInboxOfferAction.user_id == owner,
            BuyerInboxOfferAction.thread_id == approval.thread_id,
            BuyerInboxOfferAction.message_id == approval.message_id,
            BuyerInboxOfferAction.status.in_(("pending", "sent", "unconfirmed")),
        ).limit(1))
        if approval.status == "approved" or active is not None or (
            linked is not None and linked.status in ("pending", "sent", "unconfirmed")
        ):
            raise OfferActionError("This offer approval was already approved or is being sent.")
        approval.status = "dismissed"
        approval.decided_at = _now()
        approval.decided_by = "seller"
        db.commit()
        return _approval_view(approval, linked)


def prepare_reply(db: Session, thread_id: str, *, message: str, client_request_id: str) -> dict | None:
    owner = _owner(db)
    thread = db.scalar(select(BuyerInboxThread).where(
        BuyerInboxThread.user_id == owner, BuyerInboxThread.id == thread_id,
    ))
    if thread is None:
        return None
    existing = db.scalar(select(BuyerInboxReply).where(
        BuyerInboxReply.user_id == owner, BuyerInboxReply.client_request_id == client_request_id,
    ))
    if existing is not None:
        return {"existing": True, "reply_id": existing.id, "status": existing.status,
                "error_class": existing.error_class, "external_message_id": existing.external_message_id}
    body = _text(message, MAX_BODY, required=True)
    request_id = _identifier(client_request_id, 64)
    if not body:
        raise InboxError("empty reply")
    reply = BuyerInboxReply(
        user_id=owner, thread_id=thread.id, client_request_id=request_id, body=body,
        status="pending", created_at=_now(),
    )
    db.add(reply)
    db.commit()
    return {
        "existing": False, "reply_id": reply.id, "status": reply.status, "error_class": None,
        "external_message_id": None, "body": body, "marketplace": thread.marketplace,
        "external_thread_id": thread.external_thread_id, "listing_id": thread.listing_id,
        "buyer_name": thread.buyer_name,
    }


def settle_reply(db: Session, reply_id: str, status: str, error_class: str | None = None,
                 external_message_id: str | None = None) -> dict | None:
    owner = _owner(db)
    reply = db.scalar(select(BuyerInboxReply).where(
        BuyerInboxReply.user_id == owner, BuyerInboxReply.id == reply_id,
    ))
    if reply is None:
        return None
    reply.status = status
    reply.error_class = error_class[:32] if error_class else None
    reply.external_message_id = external_message_id
    if status == "sent":
        sent_at = _now()
        reply.sent_at = sent_at
        thread = db.scalar(select(BuyerInboxThread).where(
            BuyerInboxThread.user_id == owner, BuyerInboxThread.id == reply.thread_id,
        ))
        if thread is not None:
            external_id = external_message_id or f"reply:{reply.id}"
            if not db.scalar(select(BuyerInboxMessage.id).where(
                BuyerInboxMessage.user_id == owner, BuyerInboxMessage.thread_id == thread.id,
                BuyerInboxMessage.external_message_id == external_id,
            )):
                message_at = (max(sent_at, thread.last_activity_at + timedelta(microseconds=1))
                              if thread.last_activity_at else sent_at)
                db.add(BuyerInboxMessage(
                    user_id=owner, thread_id=thread.id, external_message_id=external_id,
                    direction="seller", kind="message", body=reply.body, unread=False,
                    created_at=message_at,
                ))
            thread.last_activity_at = (max(sent_at, thread.last_activity_at + timedelta(microseconds=1))
                                       if thread.last_activity_at else sent_at)
            thread.updated_at = sent_at
    db.commit()
    return {"id": reply.id, "status": reply.status, "error_class": reply.error_class,
            "external_message_id": reply.external_message_id, "sent_at": reply.sent_at}


@dataclass(frozen=True)
class ReplyOutcome:
    status: str
    error_class: str | None = None
    external_message_id: str | None = None


@dataclass(frozen=True)
class OfferActionOutcome:
    status: str
    error_class: str | None = None
    external_receipt_id: str | None = None


async def deliver_offer_action(prepared: dict) -> OfferActionOutcome:
    """Send one journaled offer action at most once. Lost replies stay unconfirmed."""
    marketplace = prepared["marketplace"]
    action = prepared["action"]
    offer_id = _external_offer_id(prepared["external_message_id"], marketplace)
    if marketplace == "ebay":
        try:
            try:
                receipt = await asyncio.wait_for(
                    ebay_buyer_inbox.respond_to_offer(
                        action=action, offer_id=offer_id,
                        item_id=str(prepared.get("listing_id") or ""),
                        counter_amount_cents=prepared.get("counter_amount_cents"),
                        currency=str(prepared.get("currency") or "USD"),
                    ),
                    timeout=OFFER_ACTION_TIMEOUT_S,
                )
            except TimeoutError:
                return OfferActionOutcome("unconfirmed", "unconfirmed")
            return OfferActionOutcome("sent", None, receipt)
        except (TimeoutError, OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
            from anteroom.services.ebay_client import EbayFailure
            from anteroom.services.marketplace_accounts import SignInRequired

            if isinstance(exc, SignInRequired):
                return OfferActionOutcome("failed", "signed_out")
            if isinstance(exc, EbayFailure):
                if exc.code == "signed_out" or exc.http_status in (401, 403) or exc.status in (401, 403):
                    return OfferActionOutcome("failed", "signed_out")
                if exc.code == "rate_limited" or exc.status == 429 or exc.http_status == 429:
                    return OfferActionOutcome("failed", "rate_limited")
                if exc.code == "rejected":
                    return OfferActionOutcome("failed", "rejected")
                if (exc.status and 400 <= exc.status < 500) or (
                    exc.http_status and 400 <= exc.http_status < 500
                ):
                    return OfferActionOutcome("failed", "rejected")
            return OfferActionOutcome("unconfirmed", "unconfirmed")
    from anteroom.services import browser_bridge, cloud_marketplace, cloud_sessions
    from anteroom.services.service_context import current
    from anteroom.services.hosted_browser_relay import ChromeReadError

    payload: dict[str, object] = {
        "marketplace": marketplace, "action": "buyer_offer_action", "decision": action,
        "listing_id": prepared.get("listing_id") or prepared["external_thread_id"],
        "thread_id": prepared["external_thread_id"], "offer_id": offer_id,
        "offer_message_id": prepared["external_message_id"],
        "offer_amount_cents": prepared["offer_amount_cents"],
        "currency": prepared.get("currency") or "USD",
        "confirm": True, "client_request_id": prepared.get("action_id"),
    }
    if prepared.get("counter_amount_cents") is not None:
        payload["counter_amount_cents"] = prepared["counter_amount_cents"]
    if marketplace == "poshmark":
        from anteroom.services.seller_region import seller_region

        if (await asyncio.to_thread(seller_region)).country == "CA":
            payload["seller_region"] = "CA"
    try:
        async with asyncio.timeout(OFFER_ACTION_TIMEOUT_S):
            use_cloud = await asyncio.to_thread(cloud_sessions.has_active_session, marketplace)
            if use_cloud:
                raw = await cloud_marketplace.execute(
                    marketplace, {"type": "marketplace.buyer_offer_action", "payload": payload},
                    timeout=OFFER_ACTION_TIMEOUT_S,
                )
            else:
                context = current()
                if context is None:
                    from anteroom.services.extension_connection import current_extension

                    manager = current_extension()
                    if not manager.connected:
                        return OfferActionOutcome("failed", "unavailable")
                    if OFFER_ACTION_CAPABILITY not in manager.capabilities:
                        return OfferActionOutcome("failed", "bridge_update")
                raw = await browser_bridge.request(
                    SimpleNamespace(id=f"buyer-offer-{prepared['action_id']}"),
                    "marketplace.buyer_offer_action", payload, timeout=OFFER_ACTION_TIMEOUT_S,
                )
    except (TimeoutError, browser_bridge.BrowserBridgeError, ChromeReadError,
            cloud_marketplace.CloudExecutionUnavailable, cloud_sessions.CloudSessionError,
            OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        if isinstance(exc, (TimeoutError, cloud_marketplace.CloudExecutionUncertain)):
            return OfferActionOutcome("unconfirmed", "unconfirmed")
        if isinstance(exc, (ChromeReadError, browser_bridge.BrowserBridgeError,
                            cloud_marketplace.CloudExecutionUnavailable, cloud_sessions.CloudSessionError)):
            if "Update Anteroom Bridge" in str(exc):
                return OfferActionOutcome("failed", "bridge_update")
            return OfferActionOutcome("failed", "unavailable")
        return OfferActionOutcome("unconfirmed", "unconfirmed")
    if not isinstance(raw, dict):
        return OfferActionOutcome("unconfirmed", "unconfirmed")
    if raw.get("ok") is True:
        receipt = raw.get("external_receipt_id") or raw.get("external_message_id") or offer_id
        return OfferActionOutcome(
            "sent", None, str(receipt) if isinstance(receipt, (str, int)) and str(receipt) else None,
        )
    code = raw.get("error_code")
    if code in ("signed_out", "challenge"):
        return OfferActionOutcome("failed", "signed_out")
    if code in ("rejected", "rate_limited", "schema_drift"):
        return OfferActionOutcome("failed", str(code))
    return OfferActionOutcome("unconfirmed", "unconfirmed")


async def deliver_reply(prepared: dict) -> ReplyOutcome:
    """Send one journaled reply exactly once. Lost replies stay unconfirmed, never retried."""
    marketplace = prepared["marketplace"]
    if marketplace == "ebay":
        try:
            try:
                receipt = await asyncio.wait_for(
                    ebay_buyer_inbox.send_reply(prepared["external_thread_id"], prepared["body"]),
                    timeout=REPLY_TIMEOUT_S,
                )
            except TimeoutError:
                return ReplyOutcome("unconfirmed", "unconfirmed")
            return ReplyOutcome("sent", None, receipt)
        except (TimeoutError, OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
            from anteroom.services.ebay_client import EbayFailure
            from anteroom.services.marketplace_accounts import SignInRequired

            if isinstance(exc, SignInRequired):
                return ReplyOutcome("failed", "signed_out")
            if isinstance(exc, EbayFailure):
                if exc.code == "signed_out" or exc.http_status in (401, 403) or exc.status in (401, 403):
                    return ReplyOutcome("failed", "signed_out")
                if exc.code == "rate_limited" or exc.status == 429 or exc.http_status == 429:
                    return ReplyOutcome("failed", "rate_limited")
                if exc.code == "rejected":
                    return ReplyOutcome("failed", "rejected")
                if (exc.status and 400 <= exc.status < 500) or (
                    exc.http_status and 400 <= exc.http_status < 500
                ):
                    return ReplyOutcome("failed", "rejected")
            return ReplyOutcome("unconfirmed", "unconfirmed")
    from anteroom.services import browser_bridge, cloud_marketplace, cloud_sessions
    from anteroom.services.service_context import current
    payload = {
        "marketplace": marketplace, "action": "buyer_inbox_reply",
        "listing_id": prepared.get("listing_id") or prepared["external_thread_id"],
        "thread_id": prepared["external_thread_id"], "message": prepared["body"],
        "confirm": True, "client_request_id": prepared.get("reply_id"),
    }
    if marketplace == "poshmark":
        from anteroom.services.seller_region import seller_region

        if (await asyncio.to_thread(seller_region)).country == "CA":
            payload["seller_region"] = "CA"
    try:
        async with asyncio.timeout(REPLY_TIMEOUT_S):
            use_cloud = await asyncio.to_thread(cloud_sessions.has_active_session, marketplace)
            if use_cloud:
                raw = await cloud_marketplace.execute(
                    marketplace, {"type": "marketplace.buyer_inbox.reply", "payload": payload},
                    timeout=REPLY_TIMEOUT_S,
                )
            else:
                context = current()
                if context is None:
                    from anteroom.services.extension_connection import current_extension

                    manager = current_extension()
                    if not manager.connected:
                        return ReplyOutcome("failed", "unavailable")
                    if INBOX_CAPABILITY not in manager.capabilities:
                        return ReplyOutcome("failed", "bridge_update")
                raw = await browser_bridge.request(
                    SimpleNamespace(id=f"buyer-reply-{prepared['reply_id']}"),
                    "marketplace.buyer_inbox.reply", payload, timeout=REPLY_TIMEOUT_S,
                )
    except (TimeoutError, browser_bridge.BrowserBridgeError, cloud_marketplace.CloudExecutionUnavailable,
            cloud_sessions.CloudSessionError, OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        from anteroom.services import browser_bridge, cloud_marketplace
        from anteroom.services.hosted_browser_relay import ChromeReadError

        if isinstance(exc, (TimeoutError, cloud_marketplace.CloudExecutionUncertain)):
            return ReplyOutcome("unconfirmed", "unconfirmed")
        if isinstance(exc, (ChromeReadError, browser_bridge.BrowserBridgeError,
                            cloud_marketplace.CloudExecutionUnavailable)):
            return ReplyOutcome("failed", "unavailable")
        return ReplyOutcome("unconfirmed", "unconfirmed")
    if not isinstance(raw, dict):
        return ReplyOutcome("unconfirmed", "unconfirmed")
    if raw.get("ok") is True:
        receipt = raw.get("external_message_id")
        return ReplyOutcome("sent", None, str(receipt) if isinstance(receipt, (str, int)) and str(receipt) else None)
    code = raw.get("error_code")
    if code == "signed_out":
        return ReplyOutcome("failed", "signed_out")
    if code in ("rejected", "rate_limited", "schema_drift"):
        return ReplyOutcome("failed", str(code))
    return ReplyOutcome("unconfirmed", "unconfirmed")


def draft_messages(db: Session, thread_id: str, tone: str = "friendly") -> list[dict] | None:
    """Build an AI draft prompt from listing facts, seller notes and the buyer's latest message."""
    detail = thread_detail(db, thread_id)
    if detail is None:
        return None
    thread = detail["thread"]
    listing = detail["listing"]
    buyer_messages = [row for row in detail["messages"] if row["direction"] == "buyer" and row["body"]]
    latest = buyer_messages[-1]["body"] if buyer_messages else ""
    facts = [
        f"Item: {listing.get('title') or 'Untitled listing'}",
        f"Marketplace: {thread['marketplace']}",
        f"Asking price: {listing.get('price_cents')} cents" if listing.get("price_cents") is not None else "Asking price: not recorded",
    ]
    if listing.get("notes"):
        facts.append(f"Seller notes: {str(listing['notes'])[:1200]}")
    if detail["messages"]:
        recent = []
        for row in detail["messages"][-6:]:
            text = row["body"] or f"offer of {row['offer_amount_cents']} cents"
            recent.append(f"{row['direction']}: {text}")
        facts.append("Recent conversation:\n" + "\n".join(recent))
    if latest:
        facts.append(f"Buyer's latest message: {latest[:1200]}")
    return [
        {"role": "system", "content": (
            "Write one concise, honest reply to a buyer from a reseller. Use only the listing facts and seller notes "
            "provided; never invent measurements, condition, shipping, discounts or promises. Do not include links or "
            "markdown. Return only the reply text, ready for the seller to review and send."
        )},
        {"role": "user", "content": f"Tone: {tone or 'friendly'}\n" + "\n".join(facts)},
    ]
