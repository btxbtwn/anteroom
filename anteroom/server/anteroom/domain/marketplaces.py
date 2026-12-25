"""Canonical direct-marketplace types, display names, and listing record shapes."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, TypedDict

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

MARKETPLACE_DISPLAY_NAMES: dict[DirectMarketplace, str] = {
    "ebay": "eBay",
    "etsy": "Etsy",
    "poshmark": "Poshmark",
    "mercari": "Mercari",
    "depop": "Depop",
}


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
