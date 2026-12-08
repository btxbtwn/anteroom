"""Runtime authorization choke-point for external marketplace writes.

Every external marketplace publish, update, save-draft, or delist call must
carry a sealed ``MarketplaceWritePermit`` minted exclusively by one of the
approved entry gates:

1. ``for_save_draft`` — draft-only writes (never publishes).
2. ``for_seller_confirm`` — explicit seller-confirmed ad-hoc publish/update/delist.
3. ``for_sale_delist_followup`` — opt-in post-sale delist (Exception 1).
4. ``for_scheduled_draft`` — opt-in scheduled draft publish (Exception 2).
5. ``for_auto_relist`` — opt-in unattended Auto-Relist / eBay recreate (Exception 3).
6. ``for_mcp`` — seller-permitted MCP marketplace tool call (Exception 4).

Any lower-level caller attempting an external write without a valid sealed
permit raises ``InvariantViolationError`` (logged at ``CRITICAL``) before any
network or Chrome call leaves the process.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BeforeValidator

log = logging.getLogger(__name__)


def _require_strict_true(value: object) -> Literal[True]:
    if value is not True:
        raise ValueError("confirm must be boolean true")
    return True


StrictTrue = Annotated[Literal[True], BeforeValidator(_require_strict_true)]

PermitSource = Literal[
    "save_draft",
    "seller_confirm",
    "sale_delist_followup",
    "scheduled_draft",
    "auto_relist",
    "mcp_authorized",
]
PermitAction = Literal["save_draft", "list", "publish", "update", "delist"]

_VALID_ACTIONS: frozenset[str] = frozenset({"save_draft", "list", "publish", "update", "delist"})
_CONFIRMED_ACTIONS: frozenset[str] = frozenset({"list", "publish", "update", "delist"})


class InvariantViolationError(RuntimeError):
    """Raised when an external marketplace write lacks a valid authorization permit."""


class _PermitSeal:
    """Private module token ensuring permits can only be minted by factory functions here."""


_SEAL = _PermitSeal()


@dataclass(frozen=True, slots=True)
class MarketplaceWritePermit:
    source: PermitSource
    marketplace: str
    action: PermitAction
    conversation_id: str
    confirm: bool
    job_id: str | None = None
    expected_listing_id: str | None = None
    requested_by: str | None = None
    relist_rule_id: str | None = None
    sale_id: str | None = None
    _seal: object = None


def _validate_marketplace(marketplace: str) -> str:
    clean = str(marketplace or "").strip().lower()
    if not clean or clean == "all":
        raise InvariantViolationError(f"Marketplace write permit requires an explicit named marketplace, got {marketplace!r}.")
    return clean


def _validate_action(action: str) -> PermitAction:
    if action not in _VALID_ACTIONS:
        raise InvariantViolationError(f"Unknown marketplace write action: {action!r}.")
    return action  # type: ignore[return-value]


def for_save_draft(
    marketplace: str,
    conversation_id: str,
    *,
    job_id: str | None = None,
    requested_by: str | None = None,
) -> MarketplaceWritePermit:
    return MarketplaceWritePermit(
        source="save_draft",
        marketplace=_validate_marketplace(marketplace),
        action="save_draft",
        conversation_id=conversation_id,
        confirm=False,
        job_id=job_id,
        requested_by=requested_by,
        _seal=_SEAL,
    )


def for_seller_confirm(
    marketplace: str,
    action: PermitAction,
    conversation_id: str,
    *,
    confirm: bool,
    job_id: str | None = None,
    expected_listing_id: str | None = None,
) -> MarketplaceWritePermit:
    checked_action = _validate_action(action)
    if checked_action in _CONFIRMED_ACTIONS and confirm is not True:
        raise InvariantViolationError(f"Seller-confirmed {checked_action} on {marketplace} requires confirm=True.")
    return MarketplaceWritePermit(
        source="seller_confirm",
        marketplace=_validate_marketplace(marketplace),
        action=checked_action,
        conversation_id=conversation_id,
        confirm=confirm is True,
        job_id=job_id,
        expected_listing_id=expected_listing_id,
        _seal=_SEAL,
    )


def for_sale_delist_followup(
    marketplace: str,
    conversation_id: str,
    *,
    sale_id: str,
    expected_listing_id: str,
    job_id: str | None = None,
) -> MarketplaceWritePermit:
    if not sale_id or not expected_listing_id:
        raise InvariantViolationError("Post-sale delist permit requires sale_id and pinned expected_listing_id.")
    return MarketplaceWritePermit(
        source="sale_delist_followup",
        marketplace=_validate_marketplace(marketplace),
        action="delist",
        conversation_id=conversation_id,
        confirm=True,
        job_id=job_id,
        expected_listing_id=expected_listing_id,
        sale_id=sale_id,
        _seal=_SEAL,
    )


def for_scheduled_draft(
    marketplace: str,
    action: PermitAction,
    conversation_id: str,
    *,
    confirmed_at: object,
    job_id: str | None = None,
) -> MarketplaceWritePermit:
    checked_action = _validate_action(action)
    if not confirmed_at:
        raise InvariantViolationError("Scheduled draft publish permit requires recorded confirmation timestamp.")
    return MarketplaceWritePermit(
        source="scheduled_draft",
        marketplace=_validate_marketplace(marketplace),
        action=checked_action,
        conversation_id=conversation_id,
        confirm=True,
        job_id=job_id,
        _seal=_SEAL,
    )


def for_auto_relist(
    marketplace: str,
    action: PermitAction,
    conversation_id: str,
    *,
    relist_rule_id: str,
    job_id: str | None = None,
    expected_listing_id: str | None = None,
) -> MarketplaceWritePermit:
    checked_action = _validate_action(action)
    if not relist_rule_id:
        raise InvariantViolationError("Auto-Relist permit requires an enabled relist_rule_id.")
    return MarketplaceWritePermit(
        source="auto_relist",
        marketplace=_validate_marketplace(marketplace),
        action=checked_action,
        conversation_id=conversation_id,
        confirm=True,
        job_id=job_id,
        expected_listing_id=expected_listing_id,
        relist_rule_id=relist_rule_id,
        _seal=_SEAL,
    )


def for_mcp(
    marketplace: str,
    action: PermitAction,
    conversation_id: str,
    *,
    requested_by: str,
    confirm: bool,
    job_id: str | None = None,
    expected_listing_id: str | None = None,
) -> MarketplaceWritePermit:
    checked_action = _validate_action(action)
    if not requested_by or not requested_by.startswith("mcp:"):
        raise InvariantViolationError("MCP marketplace permit requires requested_by starting with 'mcp:'.")
    if checked_action in _CONFIRMED_ACTIONS and confirm is not True:
        raise InvariantViolationError(f"MCP {checked_action} on {marketplace} requires confirm=True.")
    return MarketplaceWritePermit(
        source="mcp_authorized",
        marketplace=_validate_marketplace(marketplace),
        action=checked_action,
        conversation_id=conversation_id,
        confirm=confirm is True,
        job_id=job_id,
        expected_listing_id=expected_listing_id,
        requested_by=requested_by,
        _seal=_SEAL,
    )


def require_permit(
    permit: MarketplaceWritePermit | None,
    *,
    marketplace: str,
    action: PermitAction,
    listing_id: str | None = None,
) -> MarketplaceWritePermit:
    """Verify ``permit`` right before an external marketplace write executes."""
    clean_market = str(marketplace or "").strip().lower()
    if not isinstance(permit, MarketplaceWritePermit) or permit._seal is not _SEAL:
        log.critical("Blocked unsealed external marketplace write: marketplace=%s action=%s", clean_market, action)
        raise InvariantViolationError(f"Missing valid MarketplaceWritePermit for {action} on {clean_market}.")
    if permit.marketplace != clean_market:
        log.critical(
            "Blocked mismatched-marketplace write permit: permit=%s target=%s action=%s",
            permit.marketplace, clean_market, action,
        )
        raise InvariantViolationError(
            f"MarketplaceWritePermit for {permit.marketplace} cannot authorize {action} on {clean_market}."
        )
    if permit.action != action:
        log.critical(
            "Blocked mismatched-action write permit: permit=%s target=%s marketplace=%s",
            permit.action, action, clean_market,
        )
        raise InvariantViolationError(
            f"MarketplaceWritePermit for {permit.action} cannot authorize {action} on {clean_market}."
        )
    if action in _CONFIRMED_ACTIONS and permit.confirm is not True:
        log.critical("Blocked unconfirmed external marketplace write: marketplace=%s action=%s", clean_market, action)
        raise InvariantViolationError(f"External {action} on {clean_market} requires confirm=True.")
    if permit.expected_listing_id is not None and listing_id is not None and permit.expected_listing_id != listing_id:
        log.critical(
            "Blocked listing-id drift on external write: marketplace=%s action=%s",
            clean_market, action,
        )
        raise InvariantViolationError(
            f"MarketplaceWritePermit pinned listing_id {permit.expected_listing_id} does not match target {listing_id}."
        )
    return permit
