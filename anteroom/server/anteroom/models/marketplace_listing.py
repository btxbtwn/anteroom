"""What Anteroom knows about one item's direct listing on one marketplace.

One row per item and marketplace, written only by the direct List, Update,
Check and Reset paths and by the seller's marks. It used to be a JSON blob in
the conversation's notes, where Clear, Regenerate and any stale copy of the
notes sent back by the editor could erase or roll it back. The marketplace IDs
here are what make a retry reuse the same listing instead of creating another.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from anteroom.database import Base
from anteroom.models.conversation import new_id, utcnow
from anteroom.models.ownership import SellerOwned

# not_saved and draft are resting states the seller can List from; published
# and pending_review are live; the rest mean an action is running or its result
# is unconfirmed.
STATES = ("not_saved", "draft", "saving", "publishing", "updating", "unknown", "published", "pending_review")
BUSY_STATES = ("saving", "publishing", "updating")
UNSETTLED_STATES = (*BUSY_STATES, "unknown")
# Published, or submitted and waiting on the marketplace. Inventory treats both as listed.
LIVE_STATES = ("published", "pending_review")
# Warnings saved on a live listing that do not mean the listing failed to publish.
NON_FAILURE_WARNING_CODES = frozenset({"ebay_promotion_unconfirmed"})


class MarketplaceListing(SellerOwned, Base):
    __tablename__ = "marketplace_listings"
    __table_args__ = (
        Index(
            "uq_marketplace_listings_item_connection",
            "conversation_id",
            "marketplace",
            "connection_id",
            unique=True,
            sqlite_where=text("connection_id IS NOT NULL"),
            postgresql_where=text("connection_id IS NOT NULL"),
        ),
        Index(
            "uq_marketplace_listings_item_unconnected",
            "conversation_id",
            "marketplace",
            unique=True,
            sqlite_where=text("connection_id IS NULL"),
            postgresql_where=text("connection_id IS NULL"),
        ),
        Index(
            "uq_marketplace_listings_active_item",
            "conversation_id",
            "marketplace",
            unique=True,
            sqlite_where=text("state IN ('saving', 'publishing', 'updating', 'unknown', 'published', 'pending_review')"),
            postgresql_where=text("state IN ('saving', 'publishing', 'updating', 'unknown', 'published', 'pending_review')"),
        ),
        Index(
            "ix_marketplace_listings_poshmark_activity",
            "user_id",
            "marketplace",
            "state",
            "last_activity_at",
        ),
        Index(
            "ix_marketplace_listings_owner_market_listing",
            "user_id",
            "marketplace",
            "listing_id",
        ),
        ForeignKeyConstraint(["user_id", "conversation_id"], ["conversations.user_id", "conversations.id"],
            name="fk_marketplace_listings_seller_conversation_id", deferrable=True, initially="DEFERRED"),
        ForeignKeyConstraint(["user_id", "connection_id"], ["marketplace_connections.user_id", "marketplace_connections.id"],
            name="fk_marketplace_listings_seller_connection_id", deferrable=True, initially="DEFERRED"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id, nullable=False)
    conversation_id: Mapped[str] = mapped_column(String, ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True)
    marketplace: Mapped[str] = mapped_column(String, nullable=False)
    connection_id: Mapped[str | None] = mapped_column(
        String,
        ForeignKey("marketplace_connections.id", ondelete="SET NULL", name="fk_marketplace_listings_connection_id"),
        nullable=True,
        index=True,
    )
    state: Mapped[str] = mapped_column(String, nullable=False, default="not_saved")
    # The last action and the job that ran it. Not a foreign key: Clear keeps
    # the jobs these rows name, and deleting the item deletes both.
    action: Mapped[str | None] = mapped_column(String, nullable=True)
    job_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    # The id Chrome or Cloud journals the action under; each step of a List has its own.
    operation_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # Which executor started the active or last action ("cloud" or "chrome"); pins recovery/cancel.
    executor: Mapped[str | None] = mapped_column(String(16), nullable=True)
    revision_id: Mapped[str | None] = mapped_column(String, nullable=True)
    previous_revision_id: Mapped[str | None] = mapped_column(String, nullable=True)
    draft_url: Mapped[str | None] = mapped_column(String, nullable=True)
    listing_url: Mapped[str | None] = mapped_column(String, nullable=True)
    # The live listing an Update writes onto.
    listing_id: Mapped[str | None] = mapped_column(String, nullable=True)

    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String, nullable=True)
    error_fields: Mapped[Any] = mapped_column(JSON, nullable=True)
    marketplace_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    retry_after: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    ebay_sku: Mapped[str | None] = mapped_column(String, nullable=True)
    ebay_offer_id: Mapped[str | None] = mapped_column(String, nullable=True)
    ebay_listing_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # Set before the inventory item is first written: from then on the SKU is this item's.
    ebay_inventory_written: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # [{"photo_id", "checksum", "url"}] in listing order.
    ebay_images: Mapped[Any] = mapped_column(JSON, nullable=True)
    # A listing with variations: its inventory item group, and {variation SKU: offer ID}.
    ebay_group_key: Mapped[str | None] = mapped_column(String, nullable=True)
    ebay_variant_offers: Mapped[Any] = mapped_column(JSON, nullable=True)
    # Listing and campaign pinned before creating a form-managed ad, including lost replies.
    ebay_promotion: Mapped[Any] = mapped_column(JSON, nullable=True)

    etsy_shop_id: Mapped[str | None] = mapped_column(String, nullable=True)
    etsy_pending_write: Mapped[str | None] = mapped_column(String, nullable=True)
    etsy_photo_ids: Mapped[Any] = mapped_column(JSON, nullable=True)
    # {photo_id: listing_image_id}
    etsy_image_ids: Mapped[Any] = mapped_column(JSON, nullable=True)
    # {photo_id: checksum} of each uploaded file, so an edited photo is uploaded again.
    etsy_image_checksums: Mapped[Any] = mapped_column(JSON, nullable=True)
    etsy_photos_complete: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    etsy_shipping_profile_id: Mapped[str | None] = mapped_column(String, nullable=True)
    etsy_readiness_state_id: Mapped[str | None] = mapped_column(String, nullable=True)

    storage: Mapped[str | None] = mapped_column(String, nullable=True)
    local_draft_id: Mapped[str | None] = mapped_column(String, nullable=True)
    photo_ids: Mapped[Any] = mapped_column(JSON, nullable=True)
    # Unused since Sellwild was removed; columns kept so existing DBs stay readable without a migration.
    sellwild_category_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sellwild_condition_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # The price the live listing has: what the last confirmed List or Update
    # sent, a verified read of the marketplace, or the imported listing's own.
    # Null when unknown, such as a listing the seller linked by hand.
    listed_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    # The quantity the live listing has: what the last confirmed List or Update
    # sent, a verified read of the marketplace, or the imported listing's own.
    # Null when unknown, such as a listing the seller linked by hand.
    listed_quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Only a price write advances this; unrelated row updates are not price evidence.
    price_recorded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # When Anteroom's last confirmed List put this listing up. An Update keeps
    # it; a relist replaces it. Null for a listing the seller linked by hand.
    listed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Internal Poshmark freshness timestamps. They are not serialized in FIELDS:
    # alerts use them locally, and the public listing record stays unchanged.
    # Nullable for legacy rows; migration backfills a baseline for every row.
    last_shared_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_activity_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=utcnow)

    # Latest verified direct inventory read; listing identity and read-start time
    # keep a later sale or replacement link from reusing stale stock.
    inventory_observation: Mapped[Any] = mapped_column(JSON, nullable=True)
    removal_check_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


# The fields services read and write as a plain dict.
FIELDS = tuple(
    column.name for column in MarketplaceListing.__table__.columns
    if column.name not in {
        "id", "conversation_id", "marketplace", "created_at", "updated_at", "price_recorded_at",
        "removal_check_at", "last_shared_at", "last_activity_at",
    }
)
