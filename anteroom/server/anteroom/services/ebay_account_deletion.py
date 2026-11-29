"""Delete what Anteroom holds about an eBay account eBay reports deleted.

eBay's Marketplace Account Deletion policy asks every app to delete the data
it holds about an eBay user once eBay says the account is closed. The relay
routes that notification only to the seller whose connected eBay account it
names, and Anteroom by design keeps no buyer details from eBay (no names,
addresses or messages: see the ``marketplace_sale``, ``ebay_action`` and
``ebay_offer`` models). What it does hold about the seller's eBay account, and
deletes here:

- the eBay sign-in: tokens, the eBay user ID and username (Keychain or Vault);
- the eBay business policies and item locations kept for the listing form;
- each item's eBay listing record (eBay listing, offer and SKU IDs, eBay photo
  URLs, eBay's messages);
- the eBay action receipts and the eBay offer rules, approvals and sends kept
  under that account's ID.

The seller's own items, photos and listing text stay: they are the seller's
work, not data from eBay. So does the sales ledger (order and line numbers,
dates, amounts), the seller's record of their own income, which tax rules
require them to keep; it holds no buyer details.

Runs in a worker thread: the reads and deletes are Keychain or Vault calls and
database writes. Deleting the sign-in comes last, so a failure part way leaves
the account connected and the relay's retry runs the whole purge again. Once
the sign-in is gone, a replayed notification finds no matching account and
does nothing.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import cast

from sqlalchemy import CursorResult, delete, or_, select
from sqlalchemy.orm import Session

from anteroom.models.ebay_action import EbayAction
from anteroom.models.ebay_offer import EbayOfferAttempt, EbayOfferPolicy, EbayOfferRule
from anteroom.models.marketplace_connection import MarketplaceListingHistory
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.services import marketplace_connections, saved_choices
from anteroom.services.keychain import delete_connection_tokens, delete_marketplace_account, get_marketplace_accounts

EBAY_CHOICES = "ebay-policies"
log = logging.getLogger(__name__)


def purge(user_id: str | None, session_factory: Callable[[], Session]) -> bool:
    """Delete this eBay account's data if it is the connected one. Returns whether it was."""
    account = get_marketplace_accounts().get("ebay") or {}
    if not user_id or str(account.get("accountId") or "") != user_id:
        log.info("eBay reported an account closed that is not the connected one; nothing to delete")
        return False
    conn_ids: list[str] = []
    with session_factory() as db:
        def deleted(statement) -> int:
            return cast(CursorResult, db.execute(statement)).rowcount

        conn = marketplace_connections.connection_for_account(db, "ebay", user_id)
        listing_filter = (
            (MarketplaceListing.marketplace == "ebay")
            & or_(MarketplaceListing.connection_id == conn.id, MarketplaceListing.connection_id.is_(None))
            if conn is not None
            else (MarketplaceListing.marketplace == "ebay")
        )
        history_filter = (
            (MarketplaceListingHistory.marketplace == "ebay")
            & (MarketplaceListingHistory.connection_id == conn.id)
            if conn is not None
            else (MarketplaceListingHistory.marketplace == "ebay") & MarketplaceListingHistory.connection_id.is_(None)
        )
        rules = select(EbayOfferRule.id).where(EbayOfferRule.account_id == user_id)
        counts = {
            "offer sends": deleted(delete(EbayOfferAttempt).where(EbayOfferAttempt.rule_id.in_(rules))),
            "offer rules": deleted(delete(EbayOfferRule).where(EbayOfferRule.account_id == user_id)),
            "offer approvals": deleted(delete(EbayOfferPolicy).where(EbayOfferPolicy.account_id == user_id)),
            "action receipts": deleted(delete(EbayAction).where(EbayAction.account_id == user_id)),
            "listing records": deleted(delete(MarketplaceListing).where(listing_filter)),
            "listing history": deleted(delete(MarketplaceListingHistory).where(history_filter)),
        }
        conn_ids = marketplace_connections.mark_disconnected(db, "ebay", user_id)
        db.commit()
    if saved_choices.saved(EBAY_CHOICES, user_id) is not None:
        saved_choices.forget(EBAY_CHOICES)
    token_ids = set(conn_ids)
    if account.get("connectionId"):
        token_ids.add(str(account["connectionId"]))
    for conn_id in token_ids:
        delete_connection_tokens(conn_id)
    delete_marketplace_account("ebay")
    log.warning("eBay reported the connected account closed; deleted its sign-in, saved eBay policies and %s",
                ", ".join(f"{count} {name}" for name, count in counts.items()))
    return True
