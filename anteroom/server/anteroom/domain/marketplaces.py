"""Canonical direct-marketplace types, display names, and listing record shapes."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, TypedDict, TypeGuard

DirectMarketplace = Literal["ebay", "etsy", "poshmark", "mercari", "depop"]
DIRECT_MARKETPLACES: tuple[DirectMarketplace, ...] = (
    "ebay",
    "etsy",
    "poshmark",
    "mercari",
    "depop",
)
DIRECT_MARKETPLACE_SET: frozenset[DirectMarketplace] = frozenset(DIRECT_MARKETPLACES)

ListingState = Literal[
    "not_saved",
    "draft",
    "saving",
    "publishing",
    "updating",
    "unknown",
    "published",
    "pending_review",
]

ACTIVE_LISTING_STATES: frozenset[ListingState] = frozenset(
    {"published", "pending_review"}
)
IN_FLIGHT_LISTING_STATES: frozenset[ListingState] = frozenset(
    {"saving", "publishing", "updating"}
)

MARKETPLACE_DISPLAY_NAMES: dict[DirectMarketplace, str] = {
    "ebay": "eBay",
    "etsy": "Etsy",
    "poshmark": "Poshmark",
    "mercari": "Mercari",
    "depop": "Depop",
}


def is_direct_marketplace(value: object) -> TypeGuard[DirectMarketplace]:
    """Return True when value is a canonical lowercase direct-marketplace slug."""
    return isinstance(value, str) and value in DIRECT_MARKETPLACE_SET


def normalize_direct_marketplace(value: object) -> DirectMarketplace | None:
    """Normalize a marketplace slug (trim + lowercase) or return None if unsupported."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower()
    if is_direct_marketplace(cleaned):
        return cleaned
    return None


def marketplace_display_name(marketplace: DirectMarketplace) -> str:
    """Return the seller-facing display name for a canonical direct marketplace."""
    return MARKETPLACE_DISPLAY_NAMES[marketplace]


def is_active_listing_state(state: str | None) -> bool:
    """Return True when a marketplace listing state represents a live/pending listing."""
    return state in ACTIVE_LISTING_STATES


class MarketplaceListingRecord(TypedDict, total=False):
    """Typed shape of a direct marketplace listing record serialized by MarketplaceListingRepo."""

    user_id: str
    connection_id: str | None
    state: ListingState
    action: str | None
    job_id: str | None
    operation_id: str | None
    executor: str | None
    revision_id: str | None
    previous_revision_id: str | None
    draft_url: str | None
    listing_url: str | None
    listing_id: str | None
    error: str | None
    error_code: str | None
    error_fields: Any
    marketplace_message: str | None
    retry_after: str | datetime | None
    ebay_sku: str | None
    ebay_offer_id: str | None
    ebay_listing_id: str | None
    ebay_inventory_written: bool | None
    ebay_images: Any
    ebay_group_key: str | None
    ebay_variant_offers: Any
    ebay_promotion: Any
    etsy_shop_id: str | None
    etsy_pending_write: str | None
    etsy_photo_ids: Any
    etsy_image_ids: Any
    etsy_image_checksums: Any
    etsy_photos_complete: bool | None
    etsy_shipping_profile_id: str | None
    etsy_readiness_state_id: str | None
    storage: str | None
    local_draft_id: str | None
    photo_ids: Any
    sellwild_category_id: int | None
    sellwild_condition_id: int | None
    listed_price: float | None
    listed_quantity: int | None
    listed_at: str | datetime | None
    inventory_observation: Any
