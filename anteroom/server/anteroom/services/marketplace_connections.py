"""Verified marketplace connections, backfill, and ended listing history."""
from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from anteroom.models.conversation import Conversation
from anteroom.models.marketplace_connection import MarketplaceConnection, MarketplaceListingHistory
from anteroom.models.marketplace_listing import LIVE_STATES, MarketplaceListing
from anteroom.models.marketplace_sale import PAID_STATUSES, MarketplaceSale
from anteroom.models.ownership import LOCAL_USER_ID
from anteroom.services import keychain
from anteroom.services.marketplace_identity import listing_id as listing_id_from_url
from anteroom.services.vendoo_import import parse_notes

log = logging.getLogger("anteroom.marketplace_connections")

TRACKED_MARKETPLACES = ("ebay", "etsy")
BROWSER_MARKETPLACES = ("poshmark", "depop", "mercari")
ALL_TRACKED_MARKETPLACES = TRACKED_MARKETPLACES + BROWSER_MARKETPLACES
NAMES = {"ebay": "eBay", "etsy": "Etsy", "poshmark": "Poshmark", "depop": "Depop", "mercari": "Mercari"}
_BROWSER_ID_PATTERNS = {
    "poshmark": re.compile(r"^[a-f0-9]{24}$"),
    "depop": re.compile(r"^\d{1,20}$"),
    "mercari": re.compile(r"^\d{1,20}$"),
}


class DifferentSellerError(RuntimeError):
    """Raised when signing in to a marketplace as a different seller than the connected one."""

    def __init__(self, message: str, *, expected_account_id: str, actual_account_id: str):
        super().__init__(message)
        self.expected_account_id = expected_account_id
        self.actual_account_id = actual_account_id


def _owner(db: Session) -> str:
    seller_id = getattr(db, "user_id", None)
    if isinstance(seller_id, str) and seller_id:
        return seller_id
    from anteroom.services.service_context import current

    context = current()
    return context.seller_id if context is not None else LOCAL_USER_ID


def _connected_at(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value
    if isinstance(value, (int, float)) and value > 0:
        return datetime.fromtimestamp(value, UTC).replace(tzinfo=None)
    return datetime.now(UTC).replace(tzinfo=None)


def active_connection(db: Session, marketplace: str) -> MarketplaceConnection | None:
    """Return the active verified connection for ``marketplace``, if any."""
    owner = _owner(db)
    return db.scalars(
        select(MarketplaceConnection)
        .where(
            MarketplaceConnection.user_id == owner,
            MarketplaceConnection.marketplace == marketplace,
            MarketplaceConnection.status == "active",
        )
        .order_by(MarketplaceConnection.connected_at.desc())
    ).first()


def connection_for_account(db: Session, marketplace: str, account_id: str) -> MarketplaceConnection | None:
    owner = _owner(db)
    return db.scalars(
        select(MarketplaceConnection).where(
            MarketplaceConnection.user_id == owner,
            MarketplaceConnection.marketplace == marketplace,
            MarketplaceConnection.account_id == str(account_id),
        )
    ).first()


def connection_by_id(
    db: Session,
    connection_id: str,
    marketplace: str | None = None,
) -> MarketplaceConnection | None:
    """Return the seller's ``MarketplaceConnection`` matching ``connection_id``, if any."""
    owner = _owner(db)
    predicates = [
        MarketplaceConnection.user_id == owner,
        MarketplaceConnection.id == str(connection_id),
    ]
    if marketplace is not None:
        predicates.append(MarketplaceConnection.marketplace == marketplace)
    return db.scalars(select(MarketplaceConnection).where(*predicates)).first()


def resolve_connection(
    db: Session,
    marketplace: str,
    *,
    connection: MarketplaceConnection | None = None,
    connection_id: str | None = None,
) -> MarketplaceConnection | None:
    """Resolve an active ``MarketplaceConnection`` from the database without touching Keychain/Vault.

    Callers should close ``db`` before calling :func:`load_connection_tokens` so hosted
    Postgres requests never hold two pooled connections at once.
    """
    if connection is not None:
        if connection.marketplace != marketplace or connection.status != "active":
            return None
        conn = connection_by_id(db, connection.id, marketplace)
        if conn is None or conn.status != "active" or conn.account_id != connection.account_id:
            return None
        return conn
    if connection_id is not None:
        conn = connection_by_id(db, connection_id, marketplace)
        if conn is None or conn.status != "active":
            return None
        return conn
    return active_connection(db, marketplace)


def load_connection_tokens(conn: MarketplaceConnection) -> dict:
    """Read OAuth tokens for ``conn`` from its per-connection slot (copying matching legacy slot once)."""
    tokens = keychain.get_connection_tokens(conn.id)
    if isinstance(tokens, dict) and tokens.get("accessToken"):
        return tokens

    legacy_accounts = keychain.get_marketplace_accounts()
    legacy = legacy_accounts.get(conn.marketplace) if isinstance(legacy_accounts, dict) else None
    if (
        isinstance(legacy, dict)
        and str(legacy.get("accountId") or "") == conn.account_id
        and legacy.get("accessToken")
    ):
        migrated = {**legacy, "connectionId": conn.id}
        try:
            keychain.set_connection_tokens(conn.id, migrated)
        except Exception:  # noqa: BLE001 - best-effort one-time copy
            log.debug("could not copy legacy tokens into connection slot %s", conn.id, exc_info=True)
        return migrated
    return tokens if isinstance(tokens, dict) else {}


def backfill_records(db: Session, connection: MarketplaceConnection) -> None:
    """Stamp ``connection_id`` on legacy listings and sales that predate connections."""
    owner = _owner(db)
    listing_pred = [
        MarketplaceListing.user_id == owner,
        MarketplaceListing.marketplace == connection.marketplace,
        MarketplaceListing.connection_id.is_(None),
    ]
    if connection.marketplace == "etsy":
        listing_pred.append(
            or_(
                MarketplaceListing.etsy_shop_id.is_(None),
                MarketplaceListing.etsy_shop_id == connection.account_id,
            )
        )
    sale_pred = [
        MarketplaceSale.user_id == owner,
        MarketplaceSale.marketplace == connection.marketplace,
        MarketplaceSale.connection_id.is_(None),
    ]
    # Looked for first: this runs on every timed check, and on a hosted account
    # an update announces its topic to every open screen even when it matches
    # no rows (#2496).
    if db.scalar(select(MarketplaceListing.id).where(*listing_pred).limit(1)) is not None:
        db.execute(
            update(MarketplaceListing)
            .where(*listing_pred)
            .values(connection_id=connection.id)
            .execution_options(synchronize_session=False)
        )
    if db.scalar(select(MarketplaceSale.id).where(*sale_pred).limit(1)) is not None:
        db.execute(
            update(MarketplaceSale)
            .where(*sale_pred)
            .values(connection_id=connection.id)
            .execution_options(synchronize_session=False)
        )


def sync_from_credentials(
    db: Session,
    marketplace: str | None = None,
    *,
    accounts: dict[str, dict] | None = None,
) -> dict[str, MarketplaceConnection]:
    """Ensure DB connection rows exist for currently saved credentials and backfill NULL links.

    Safe to call repeatedly; never overwrites an active connection with a different seller.
    """
    if accounts is None:
        try:
            accounts = keychain.get_marketplace_accounts()
        except Exception:  # noqa: BLE001 - Keychain unavailable during offline migration tests
            return {}
    targets = (marketplace,) if marketplace else TRACKED_MARKETPLACES
    synced: dict[str, MarketplaceConnection] = {}
    changed = False
    owner = _owner(db)
    for name in targets:
        if name not in TRACKED_MARKETPLACES:
            continue
        account = accounts.get(name) if isinstance(accounts, dict) else None
        if not isinstance(account, dict) or not str(account.get("accountId") or ""):
            if isinstance(accounts, dict) and name not in accounts:
                stale = active_connection(db, name)
                if stale is not None:
                    stale.status = "disconnected"
                    stale.disconnected_at = datetime.now(UTC).replace(tzinfo=None)
                    changed = True
            continue
        account_id = str(account.get("accountId") or "")
        existing_active = active_connection(db, name)
        if existing_active is not None and existing_active.account_id != account_id:
            synced[name] = existing_active
            continue
        conn = connection_for_account(db, name, account_id)
        label = str(account.get("label")) if account.get("label") else None
        external_user_id = str(account.get("userId")) if account.get("userId") else None
        connected_at = _connected_at(account.get("connectedAt"))
        if conn is None:
            conn = MarketplaceConnection(
                user_id=owner,
                marketplace=name,
                account_id=account_id,
                external_user_id=external_user_id,
                label=label,
                status="active",
                connected_at=connected_at,
                disconnected_at=None,
            )
            db.add(conn)
            db.flush()
            changed = True
        else:
            if conn.status != "active":
                conn.status = "active"
                conn.disconnected_at = None
                changed = True
            if label and conn.label != label:
                conn.label = label
                changed = True
            if external_user_id and conn.external_user_id != external_user_id:
                conn.external_user_id = external_user_id
                changed = True
        backfill_records(db, conn)
        changed = True
        synced[name] = conn
    if changed:
        db.commit()
    # Mirror tokens under connection-keyed slot after committing DB changes (only when accountId matches).
    for name, conn in synced.items():
        account = accounts.get(name) if isinstance(accounts, dict) else None
        if (
            isinstance(account, dict)
            and str(account.get("accountId") or "") == conn.account_id
            and account.get("accessToken")
            and keychain.get_connection_tokens(conn.id) is None
        ):
            try:
                keychain.set_connection_tokens(conn.id, {**account, "connectionId": conn.id})
            except Exception:  # noqa: BLE001 - best-effort mirror for legacy reads
                log.debug("could not mirror tokens for %s connection %s", name, conn.id, exc_info=True)
    return synced


def active_connection_id(
    db: Session,
    marketplace: str,
    *,
    account_id: str | None = None,
    accounts: dict[str, dict] | None = None,
) -> str | None:
    """Resolve the active connection ID for ``marketplace``, syncing legacy credentials if needed."""
    if marketplace not in ALL_TRACKED_MARKETPLACES:
        return None
    if account_id:
        conn = connection_for_account(db, marketplace, account_id)
        if conn is not None:
            return conn.id
    conn = active_connection(db, marketplace)
    if conn is None and marketplace in TRACKED_MARKETPLACES:
        synced = sync_from_credentials(db, marketplace, accounts=accounts)
        conn = synced.get(marketplace)
    if conn is None:
        return None
    if account_id and conn.account_id != str(account_id):
        return None
    return conn.id


def valid_browser_account_id(marketplace: str, account_id: Any) -> str | None:
    """Return the validated immutable browser-marketplace account ID, or None."""
    pattern = _BROWSER_ID_PATTERNS.get(marketplace)
    if pattern is None:
        return None
    cleaned = str(account_id or "").strip()
    return cleaned if cleaned and pattern.fullmatch(cleaned) else None


def record_browser_account(
    db: Session,
    marketplace: str,
    account_id: Any,
    *,
    label: str | None = None,
    allow_switch: bool = False,
    commit: bool = True,
) -> MarketplaceConnection | None:
    """Persist a verified browser-marketplace account ID.

    Passive session checks keep ``allow_switch=False`` so switching Chrome to another
    account never silently overwrites the pinned connection. Explicit seller-initiated
    reconnects pass ``allow_switch=True`` to disconnect the previous active connection
    (retaining its history) and activate the newly signed-in account.
    """
    cleaned = valid_browser_account_id(marketplace, account_id)
    if not cleaned:
        return None
    owner = _owner(db)
    existing_active = active_connection(db, marketplace)
    now = datetime.now(UTC).replace(tzinfo=None)
    changed = False
    if existing_active is not None and existing_active.account_id != cleaned:
        if not allow_switch:
            return existing_active
        existing_active.status = "disconnected"
        existing_active.disconnected_at = now
        changed = True
    conn = connection_for_account(db, marketplace, cleaned)
    clean_label = str(label).strip()[:80] if isinstance(label, str) and label.strip() else None
    if conn is None:
        conn = MarketplaceConnection(
            user_id=owner,
            marketplace=marketplace,
            account_id=cleaned,
            external_user_id=cleaned,
            label=clean_label,
            status="active",
            connected_at=now,
            disconnected_at=None,
        )
        try:
            with db.begin_nested():
                db.add(conn)
                db.flush()
        except IntegrityError:
            conn = connection_for_account(db, marketplace, cleaned) or active_connection(db, marketplace)
            if conn is None:
                return None
        else:
            backfill_records(db, conn)
            changed = True
    else:
        if conn.status != "active":
            conn.status = "active"
            conn.disconnected_at = None
            conn.connected_at = now
            changed = True
        if clean_label and conn.label != clean_label:
            conn.label = clean_label
            changed = True
    if changed and commit:
        db.commit()
        db.refresh(conn)
    return conn


def expected_account_id(
    db: Session,
    marketplace: str,
    *,
    connection_id: str | None = None,
) -> str | None:
    """Return the expected immutable account ID for ``marketplace`` (pinned connection or active connection)."""
    if marketplace not in ALL_TRACKED_MARKETPLACES:
        return None
    owner = _owner(db)
    if connection_id:
        conn = db.scalars(
            select(MarketplaceConnection).where(
                MarketplaceConnection.user_id == owner,
                MarketplaceConnection.id == connection_id,
                MarketplaceConnection.marketplace == marketplace,
            )
        ).first()
        if conn is not None and conn.account_id:
            return conn.account_id
    conn = active_connection(db, marketplace)
    return conn.account_id if conn is not None and conn.account_id else None


def record_sign_in(db: Session, marketplace: str, account: dict) -> MarketplaceConnection:
    """Record a completed OAuth sign-in, refusing a different seller while one is active."""
    account_id = str(account.get("accountId") or "").strip()
    if not account_id:
        raise ValueError(f"Missing verified {NAMES.get(marketplace, marketplace)} account identity.")
    owner = _owner(db)
    existing_active = active_connection(db, marketplace)
    if existing_active is not None and existing_active.account_id != account_id:
        label = existing_active.label or existing_active.account_id
        pretty = NAMES.get(marketplace, marketplace)
        raise DifferentSellerError(
            f"Signed in to a different {pretty} account. Currently connected as {label}. "
            f"Sign in as {label}, or disconnect {pretty} first.",
            expected_account_id=existing_active.account_id,
            actual_account_id=account_id,
        )
    conn = connection_for_account(db, marketplace, account_id)
    now = _connected_at(account.get("connectedAt"))
    label = str(account.get("label")) if account.get("label") else None
    external_user_id = str(account.get("userId")) if account.get("userId") else None
    if conn is None:
        conn = MarketplaceConnection(
            user_id=owner,
            marketplace=marketplace,
            account_id=account_id,
            external_user_id=external_user_id,
            label=label,
            status="active",
            connected_at=now,
            disconnected_at=None,
        )
        db.add(conn)
        db.flush()
    else:
        conn.status = "active"
        conn.label = label or conn.label
        conn.external_user_id = external_user_id or conn.external_user_id
        conn.connected_at = now
        conn.disconnected_at = None
    backfill_records(db, conn)
    db.commit()
    db.refresh(conn)
    return conn


def mark_disconnected(
    db: Session,
    marketplace: str,
    account_id: str | None = None,
    *,
    commit: bool = True,
) -> list[str]:
    """Mark matching active connection(s) disconnected, retaining history references."""
    owner = _owner(db)
    query = select(MarketplaceConnection).where(
        MarketplaceConnection.user_id == owner,
        MarketplaceConnection.marketplace == marketplace,
        MarketplaceConnection.status == "active",
    )
    if account_id:
        query = query.where(MarketplaceConnection.account_id == str(account_id))
    rows = list(db.scalars(query).all())
    if not rows:
        return []
    now = datetime.now(UTC).replace(tzinfo=None)
    ids: list[str] = []
    for row in rows:
        row.status = "disconnected"
        row.disconnected_at = now
        ids.append(row.id)
    if commit:
        db.commit()
    return ids


def verify_active_account(db: Session, marketplace: str, expected_account_id: str) -> bool:
    """True only when the DB records an active connection for ``marketplace`` matching ``expected_account_id``."""
    owner = _owner(db)
    active = list(
        db.scalars(
            select(MarketplaceConnection).where(
                MarketplaceConnection.user_id == owner,
                MarketplaceConnection.marketplace == marketplace,
                MarketplaceConnection.status == "active",
            )
        ).all()
    )
    return any(row.account_id == str(expected_account_id) for row in active)


def verify_connection(
    db: Session,
    connection_id: str,
    marketplace: str,
    expected_account_id: str,
    *,
    expected_connected_at: datetime | None = None,
) -> bool:
    """True only when ``connection_id`` is active for ``marketplace`` with matching account (and connected_at)."""
    row = connection_by_id(db, connection_id, marketplace)
    if row is None or row.status != "active" or row.account_id != str(expected_account_id):
        return False
    if expected_connected_at is not None and row.connected_at != expected_connected_at:
        return False
    return True


def archive_listing(
    db: Session,
    row: MarketplaceListing,
    *,
    end_reason: str = "delisted",
    deleted_id: str | None = None,
) -> MarketplaceListingHistory | None:
    """Persist an ended/replaced listing's marketplace IDs before clearing or overwriting the row."""
    resolved_id = (
        str(deleted_id)
        if deleted_id
        else row.listing_id
        or row.ebay_listing_id
        or listing_id_from_url(row.marketplace, row.listing_url)
    )
    if not (resolved_id or row.listing_url or row.ebay_offer_id or row.ebay_sku):
        return None
    conn_id = row.connection_id
    if conn_id is None and row.marketplace in ALL_TRACKED_MARKETPLACES:
        conn_id = active_connection_id(
            db,
            row.marketplace,
            account_id=row.etsy_shop_id if row.marketplace == "etsy" else None,
        )
    entry = MarketplaceListingHistory(
        user_id=row.user_id,
        conversation_id=row.conversation_id,
        marketplace=row.marketplace,
        connection_id=conn_id,
        listing_id=resolved_id,
        listing_url=row.listing_url,
        ebay_sku=row.ebay_sku,
        ebay_offer_id=row.ebay_offer_id,
        ebay_listing_id=row.ebay_listing_id,
        etsy_shop_id=row.etsy_shop_id,
        listed_price=row.listed_price,
        listed_at=row.listed_at,
        ended_at=datetime.now(UTC).replace(tzinfo=None),
        end_reason=end_reason,
    )
    db.add(entry)
    db.flush()
    return entry


def listing_history(
    db: Session,
    conversation_id: str,
    marketplace: str | None = None,
) -> list[dict[str, Any]]:
    """Return retained ended/replaced listing history for an item, newest first."""
    owner = _owner(db)
    query = (
        select(MarketplaceListingHistory, MarketplaceConnection)
        .outerjoin(
            MarketplaceConnection,
            and_(
                MarketplaceConnection.id == MarketplaceListingHistory.connection_id,
                MarketplaceConnection.user_id == owner,
            ),
        )
        .where(
            MarketplaceListingHistory.user_id == owner,
            MarketplaceListingHistory.conversation_id == conversation_id,
        )
        .order_by(MarketplaceListingHistory.ended_at.desc(), MarketplaceListingHistory.id.desc())
    )
    if marketplace:
        query = query.where(MarketplaceListingHistory.marketplace == marketplace)
    out: list[dict[str, Any]] = []
    for entry, conn in db.execute(query).all():
        out.append({
            "id": entry.id,
            "conversationId": entry.conversation_id,
            "marketplace": entry.marketplace,
            "connectionId": entry.connection_id,
            "accountId": conn.account_id if conn is not None else entry.etsy_shop_id,
            "accountLabel": conn.label if conn is not None else None,
            "listingId": entry.listing_id,
            "listingUrl": entry.listing_url,
            "ebaySku": entry.ebay_sku,
            "ebayOfferId": entry.ebay_offer_id,
            "ebayListingId": entry.ebay_listing_id,
            "etsyShopId": entry.etsy_shop_id,
            "listedPrice": entry.listed_price,
            "listedAt": (entry.listed_at.replace(tzinfo=UTC).isoformat() if entry.listed_at else None),
            "endedAt": entry.ended_at.replace(tzinfo=UTC).isoformat(),
            "endReason": entry.end_reason,
        })
    return out


_EVENT_PRIORITY = {
    "sold": 4,
    "already_gone": 3,
    "delisted": 3,
    "marked_not_listed": 3,
    "relisted": 2,
    "listed": 1,
}


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _parse_iso_utc(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return _as_utc(value)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return _as_utc(parsed)


def marketplace_timeline(
    db: Session,
    conversation_id: str,
    marketplace: str | None = None,
) -> list[dict[str, Any]]:
    """Chronological (newest-first) listed, relisted, delisted, and sold events for an item."""
    owner = _owner(db)
    target_market = marketplace.lower() if marketplace else None
    events: list[tuple[datetime, int, str, dict[str, Any]]] = []

    def add_event(
        *,
        event_id: str,
        market: str,
        kind: str,
        at: datetime | None,
        listing_id: str | None = None,
        listing_url: str | None = None,
        price: float | None = None,
        current: bool = False,
    ) -> None:
        if at is None:
            return
        if target_market and market != target_market:
            return
        payload: dict[str, Any] = {
            "id": event_id,
            "marketplace": market,
            "type": kind,
            "at": at.isoformat(),
        }
        if listing_id:
            payload["listingId"] = listing_id
        if listing_url:
            payload["listingUrl"] = listing_url
        if price is not None:
            payload["price"] = price
        if current:
            payload["current"] = True
        events.append((at, _EVENT_PRIORITY.get(kind, 0), event_id, payload))

    # 1. Archived ended/replaced listing cycles from marketplace_listing_history.
    hist_query = select(MarketplaceListingHistory).where(
        MarketplaceListingHistory.user_id == owner,
        MarketplaceListingHistory.conversation_id == conversation_id,
    )
    if target_market:
        hist_query = hist_query.where(MarketplaceListingHistory.marketplace == target_market)
    archived_delists: list[tuple[str, str | None, datetime, dict[str, Any]]] = []
    listed_markets: set[str] = set()
    for entry in db.scalars(hist_query).all():
        end_kind = "relisted" if entry.end_reason == "relisted" else "delisted"
        ended_at = _as_utc(entry.ended_at)
        add_event(
            event_id=f"history-end-{entry.id}",
            market=entry.marketplace,
            kind=end_kind,
            at=ended_at,
            listing_id=entry.listing_id,
            listing_url=entry.listing_url,
            price=entry.listed_price,
        )
        if end_kind == "delisted" and ended_at is not None and events:
            archived_delists.append((entry.marketplace, entry.listing_id, ended_at, events[-1][3]))
        if entry.listed_at is not None:
            listed_markets.add(entry.marketplace)
            add_event(
                event_id=f"history-start-{entry.id}",
                market=entry.marketplace,
                kind="listed",
                at=_as_utc(entry.listed_at),
                listing_id=entry.listing_id,
                listing_url=entry.listing_url,
                price=entry.listed_price,
            )

    # 2. Currently live direct marketplace listings.
    live_query = select(MarketplaceListing).where(
        MarketplaceListing.user_id == owner,
        MarketplaceListing.conversation_id == conversation_id,
        MarketplaceListing.state.in_(LIVE_STATES),
    )
    if target_market:
        live_query = live_query.where(MarketplaceListing.marketplace == target_market)
    live_listed_markets: set[str] = set()
    for row in db.scalars(live_query).all():
        if row.listed_at is None:
            continue
        live_listed_markets.add(row.marketplace)
        listed_markets.add(row.marketplace)
        resolved_id = row.listing_id or row.ebay_listing_id or listing_id_from_url(row.marketplace, row.listing_url)
        add_event(
            event_id=f"live-{row.id}",
            market=row.marketplace,
            kind="listed",
            at=_as_utc(row.listed_at),
            listing_id=resolved_id,
            listing_url=row.listing_url,
            price=row.listed_price,
            current=True,
        )

    # 3. Recorded paid marketplace sales.
    sale_query = select(MarketplaceSale).where(
        MarketplaceSale.user_id == owner,
        MarketplaceSale.conversation_id == conversation_id,
        MarketplaceSale.order_status.in_(PAID_STATUSES),
    )
    if target_market:
        sale_query = sale_query.where(MarketplaceSale.marketplace == target_market)
    sold_markets: set[str] = set()
    for sale in db.scalars(sale_query).all():
        sold_at = _as_utc(sale.sold_at or sale.received_at)
        if sold_at is None:
            continue
        sold_markets.add(sale.marketplace)
        add_event(
            event_id=f"sale-{sale.id}",
            market=sale.marketplace,
            kind="sold",
            at=sold_at,
            listing_id=sale.listing_id,
        )

    # 4. Fallback receipts in conversation notes (legacy delists, seller marks, Vendoo dates).
    conv = db.scalars(
        select(Conversation).where(
            Conversation.user_id == owner,
            Conversation.id == conversation_id,
        )
    ).first()
    notes = parse_notes(conv.notes) if conv is not None else {}

    delists = notes.get("marketplaceDelists")
    if isinstance(delists, dict):
        for market_raw, record in delists.items():
            market = str(market_raw).lower()
            if not isinstance(record, dict) or record.get("state") != "deleted":
                continue
            delist_at = _parse_iso_utc(record.get("at"))
            lid = str(record.get("listing_id") or "") or None
            already = record.get("already") is True
            matched_archived = None
            for arch_market, arch_lid, arch_at, arch_payload in archived_delists:
                if arch_market != market:
                    continue
                if (lid and arch_lid and lid == arch_lid) or (
                    delist_at is not None and abs((delist_at - arch_at).total_seconds()) <= 5
                ):
                    matched_archived = arch_payload
                    break
            if matched_archived is not None:
                if already:
                    matched_archived["type"] = "already_gone"
                continue
            if delist_at is not None:
                add_event(
                    event_id=f"note-delist-{market}-{delist_at.isoformat()}",
                    market=market,
                    kind="already_gone" if already else "delisted",
                    at=delist_at,
                    listing_id=lid,
                    listing_url=str(record.get("url") or "") or None,
                )

    marks = notes.get("marketplaceMarks")
    if isinstance(marks, dict):
        for market_raw, mark in marks.items():
            market = str(market_raw).lower()
            if not isinstance(mark, dict):
                continue
            mark_at = _parse_iso_utc(mark.get("at"))
            if mark_at is None:
                continue
            state = mark.get("state")
            if state == "listed" and market not in live_listed_markets:
                url = str(mark.get("url") or "") or None
                listed_markets.add(market)
                add_event(
                    event_id=f"mark-listed-{market}-{mark_at.isoformat()}",
                    market=market,
                    kind="listed",
                    at=mark_at,
                    listing_id=listing_id_from_url(market, url),
                    listing_url=url,
                )
            elif state == "not_listed":
                add_event(
                    event_id=f"mark-not-listed-{market}-{mark_at.isoformat()}",
                    market=market,
                    kind="marked_not_listed",
                    at=mark_at,
                    listing_id=str(mark.get("listing_id") or "") or None,
                )
            elif state == "sold" and market not in sold_markets:
                sold_markets.add(market)
                add_event(
                    event_id=f"mark-sold-{market}-{mark_at.isoformat()}",
                    market=market,
                    kind="sold",
                    at=mark_at,
                )

    vendoo_dates = notes.get("vendooDates")
    vendoo_urls = notes.get("vendooListingUrls")
    if not isinstance(vendoo_urls, dict):
        vendoo_urls = {}
    if isinstance(vendoo_dates, dict):
        listed_by = vendoo_dates.get("listedByMarketplace")
        if isinstance(listed_by, dict):
            for market_raw, when in listed_by.items():
                market = str(market_raw).lower()
                if market in listed_markets:
                    continue
                listed_at = _parse_iso_utc(when)
                if listed_at is not None:
                    url = str(vendoo_urls.get(market) or vendoo_urls.get(market_raw) or "") or None
                    add_event(
                        event_id=f"vendoo-listed-{market}",
                        market=market,
                        kind="listed",
                        at=listed_at,
                        listing_id=listing_id_from_url(market, url),
                        listing_url=url,
                    )
        sold_by = vendoo_dates.get("soldByMarketplace")
        if isinstance(sold_by, dict):
            for market_raw, when in sold_by.items():
                market = str(market_raw).lower()
                if market in sold_markets:
                    continue
                sold_at = _parse_iso_utc(when)
                if sold_at is not None:
                    add_event(
                        event_id=f"vendoo-sold-{market}",
                        market=market,
                        kind="sold",
                        at=sold_at,
                    )

    events.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    return [item[3] for item in events]
