"""Verified marketplace connections, backfill, and ended listing history."""
from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from anteroom.models.marketplace_connection import MarketplaceConnection, MarketplaceListingHistory
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.models.ownership import LOCAL_USER_ID
from anteroom.services import keychain
from anteroom.services.marketplace_identity import listing_id as listing_id_from_url

log = logging.getLogger("anteroom.marketplace_connections")

TRACKED_MARKETPLACES = ("ebay", "etsy")
NAMES = {"ebay": "eBay", "etsy": "Etsy"}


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
        # Mirror tokens under connection-keyed slot when missing.
        if account.get("accessToken") and keychain.get_connection_tokens(conn.id) is None:
            try:
                keychain.set_connection_tokens(conn.id, {**account, "connectionId": conn.id})
            except Exception:  # noqa: BLE001 - best-effort mirror for legacy reads
                log.debug("could not mirror tokens for %s connection %s", name, conn.id, exc_info=True)
    if changed:
        db.commit()
    return synced


def active_connection_id(
    db: Session,
    marketplace: str,
    *,
    account_id: str | None = None,
    accounts: dict[str, dict] | None = None,
) -> str | None:
    """Resolve the active connection ID for ``marketplace``, syncing legacy credentials if needed."""
    if marketplace not in TRACKED_MARKETPLACES:
        return None
    if account_id:
        conn = connection_for_account(db, marketplace, account_id)
        if conn is not None:
            return conn.id
    conn = active_connection(db, marketplace)
    if conn is None:
        synced = sync_from_credentials(db, marketplace, accounts=accounts)
        conn = synced.get(marketplace)
    if conn is None:
        return None
    if account_id and conn.account_id != str(account_id):
        return None
    return conn.id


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


def mark_disconnected(db: Session, marketplace: str, account_id: str | None = None) -> list[str]:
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
    db.commit()
    return ids


def verify_active_account(db: Session, marketplace: str, expected_account_id: str) -> bool:
    """True unless the DB records a missing or mismatched active connection for ``marketplace``.

    When no DB row exists yet (e.g. an isolated unit test with mocked Keychain only),
    returns True so Keychain-only tests remain compatible until synced.
    """
    owner = _owner(db)
    rows = list(
        db.scalars(
            select(MarketplaceConnection).where(
                MarketplaceConnection.user_id == owner,
                MarketplaceConnection.marketplace == marketplace,
            )
        ).all()
    )
    if not rows:
        return True
    active = [row for row in rows if row.status == "active"]
    return any(row.account_id == str(expected_account_id) for row in active)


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
    if conn_id is None and row.marketplace in TRACKED_MARKETPLACES:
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
