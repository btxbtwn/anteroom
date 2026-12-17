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
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from anteroom.models.buyer_inbox import (
    MARKETPLACES,
    BuyerInboxMessage,
    BuyerInboxReply,
    BuyerInboxSource,
    BuyerInboxThread,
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
        return _apply_capture_locked(db, owner, marketplace, threads, observed)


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
    }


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
        "listing": {
            "conversation_id": thread.conversation_id, "listing_id": thread.listing_id,
            "title": title, "price_cents": price_cents, "cost_cents": cost_cents,
            "floor_cents": floor_cents, "notes": notes,
        },
    }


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
            if isinstance(exc, EbayFailure) and (exc.http_status in (401, 403) or exc.status in (401, 403)):
                return ReplyOutcome("failed", "signed_out")
            if isinstance(exc, EbayFailure) and exc.status and 400 <= exc.status < 500:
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
