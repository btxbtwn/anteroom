"""The hosted change feed: when each part of a seller's data last changed.

Other devices subscribe to this table through Supabase Realtime and re-read
the matching screens. A row holds only a topic name and a time, never data.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, PrimaryKeyConstraint, String
from sqlalchemy.orm import Mapped, mapped_column

from anteroom.database import Base
from anteroom.models.ownership import SellerOwned


class SellerChange(SellerOwned, Base):
    __tablename__ = "seller_changes"
    __table_args__ = (PrimaryKeyConstraint("user_id", "topic", name="pk_seller_changes"),)
    topic: Mapped[str] = mapped_column(String(32), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


# Every seller table names the topic a write to it announces. None means the
# table holds caches, diagnostics or progress that other screens do not show.
# The web client maps the same topic names to the screens it refreshes
# (src/api/liveUpdates.ts).
TOPIC_BY_TABLE: dict[str, str | None] = {
    "conversations": "listings",
    "listings": "listings",
    "listing_revisions": "listings",
    "listing_copy_receipts": "listings",
    "listing_videos": "listings",
    "marketplace_listings": "listings",
    "marketplace_listing_history": "listings",
    "marketplace_connections": "settings",
    "messages": "listings",
    "similar_item_reviews": "listings",
    "import_reviews": "listings",
    "background_tasks": "listings",
    "photos": "photos",
    "jobs": "jobs",
    # Step-by-step job progress logs: active jobs announce on `jobs` itself, and
    # whole-shop screens do not read job_events (#2651).
    "job_events": None,
    # Append-only item attribution log; screens read the item itself, not this table.
    "item_events": None,
    "fill_log_entries": "jobs",
    "user_preferences": "settings",
    "user_secret_references": "settings",
    "cloud_marketplace_sessions": "settings",
    "browser_relay_tokens": None,
    "mcp_access_tokens": "settings",
    "mcp_oauth_connections": "settings",
    "mcp_feedback": None,
    "mcp_photo_uploads": None,
    "seller_goals": "settings",
    # The email scheduler updates the next check regularly. Those writes do not refresh other screens.
    "seller_email_preferences": None,
    "seller_email_deliveries": None,
    "seller_push_preferences": None,
    "seller_push_devices": None,
    "seller_push_deliveries": None,
    "buyer_inbox_threads": "inbox",
    "buyer_inbox_messages": "inbox",
    "buyer_inbox_replies": "inbox",
    "buyer_inbox_offer_actions": "inbox",
    "buyer_offer_rules": "inbox",
    "buyer_offer_rule_decisions": "inbox",
    "buyer_offer_approvals": "inbox",
    "buyer_inbox_sources": None,
    "attention_dismissals": "settings",
    "listing_templates": "settings",
    "assistant_threads": "assistant",
    "assistant_messages": "assistant",
    "assistant_memories": "assistant",
    "marketplace_sales": "sales",
    "marketplace_sale_checks": "sales",
    "sale_returns": "sales",
    "bundle_components": "listings",
    "sale_sync_events": "sales",
    "business_expenses": "sales",
    "plaid_connections": "sales",
    "plaid_transactions": "sales",
    "sale_events": "sales",
    "sale_snapshots": "sales",
    "ad_spend": "sales",
    "automations": "automations",
    "automation_applications": "automations",
    "automation_approvals": "automations",
    "automation_relist_gaps": "automations",
    "automation_runs": "automations",
    "item_price_baselines": "automations",
    "scheduled_publish_logs": "automations",
    "draft_schedule_cadences": "automations",
    "relist_schedule_cadences": "automations",
    "marketplace_relist_rules": "automations",
    "marketplace_relist_schedules": "automations",
    "marketplace_relist_logs": "automations",
    "listing_refreshes": "automations",
    "marketplace_refreshes": "automations",
    "ebay_actions": "automations",
    "ebay_offer_attempts": "automations",
    "ebay_offer_policies": "automations",
    "ebay_offer_rules": "automations",
    "listing_promotions": "promotions",
    "marketplace_offer_floors": "promotions",
    "promotion_automations": "promotions",
    "promotion_runs": "promotions",
    "source_boxes": "sales",
    "stock_locations": "settings",
    # Streamed generation progress: the device running it already polls live.
    "background_task_events": None,
    "cloud_operation_journals": None,
    # A sign-in in progress; the device that started it watches it itself.
    "marketplace_sign_ins": None,
    "cloud_session_audit": None,
    "category_field_schemas": None,
    "category_nodes": None,
    "category_schemas": None,
    "diagnostic_runs": None,
    "field_observations": None,
    "field_registry": None,
    "generation_timings": None,
    "api_usage_events": None,
    "listing_quality_attempts": None,
    "seller_plans": "settings",
    "plan_usage_events": None,
    "listing_corrections": None,
    "photo_fingerprints": None,
    "vendoo_draft_cache": None,
    "seller_changes": None,
}

# Stamps a timed check writes on every pass, even when it found nothing new.
# An update that changes only these announces no topic: no screen shows them,
# and announcing them made each open tab rebuild the whole shop once a minute
# (#2496). A column named with keys is JSON: only those keys inside it are
# stamps, and a change to any other key still announces.
UNANNOUNCED: dict[str, dict[str, tuple[str, ...] | None]] = {
    # Every cloud marketplace call notes when the session was last used.
    "cloud_marketplace_sessions": {"last_used_at": None, "updated_at": None},
    # Every scheduled auto-relist check stamps last_run_at even when nothing is due.
    "marketplace_relist_rules": {"last_run_at": None, "updated_at": None},
    # Every order-history read notes when it saw each open order, and the
    # order's amounts note when and against which reading they were saved.
    "marketplace_sales": {"order_observed_at": None, "financials": ("updated_at", "order_basis", "fee_parser_version")},
    # Every timed sale check records its success; that stamp is not a listing change.
    "marketplace_sale_checks": {"last_success_at": None, "updated_at": None},
}
