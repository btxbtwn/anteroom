"""Freeze and shrink the allowlist of test files that bypass migrated_engine with raw SQLite.

In Postgres CI (``ANTEROOM_TEST_DATABASE_URL`` set), a test that builds its own
``create_engine("sqlite...")``, ``memory_engine()``, or ``Base.metadata.create_all(...)``
silently runs against SQLite instead of Postgres. New database tests must use the
``migrated_engine`` fixture (or explicitly mark ``@pytest.mark.sqlite_only`` when
testing SQLite-specific Mac behavior).
"""
from __future__ import annotations

import os
from pathlib import Path
import re

TESTS_ROOT = Path(__file__).resolve().parent

RAW_SQLITE_PATTERN = re.compile(
    r'create_engine\(\s*f?["\']sqlite:|memory_engine\(|Base\.metadata\.create_all\('
)

# Critical suites migrated onto migrated_engine so Postgres CI genuinely runs them on Postgres.
MIGRATED_CRITICAL_SUITES = frozenset(
    {
        "test_marketplace_delist.py",
        "test_sale_delist_followup.py",
        "test_sale_quantity_sync_and_tracker.py",
        "test_draft_scheduling_and_auto_relist.py",
        "test_subscriptions.py",
        "test_backend_db_sessions_locks.py",
    }
)

# Shrink-only allowlist of legacy test files that still construct raw SQLite engines.
# Never add new entries here: use `migrated_engine` or `@pytest.mark.sqlite_only`.
# When migrating a file off raw SQLite, remove it from this set.
RAW_SQLITE_ALLOWLIST = frozenset(
    {
        "test_account_move.py",
        "test_ad_spend.py",
        "test_agent_categories.py",
        "test_api_usage.py",
        "test_assistant_memory.py",
        "test_async_service_sessions.py",
        "test_audit_fixes.py",
        "test_auto_relist_cadence.py",
        "test_automations.py",
        "test_backend_hardening_4a.py",
        "test_background_worker_wake.py",
        "test_blank_draft_discard.py",
        "test_bottoms_sizes.py",
        "test_bridge_approvals.py",
        "test_browser_session.py",
        "test_bulk_delete.py",
        "test_bulk_edit.py",
        "test_bulk_marketplace.py",
        "test_business_assistant.py",
        "test_catalog_fingerprint_recheck.py",
        "test_catalog_index_process.py",
        "test_category_fields.py",
        "test_category_lookup.py",
        "test_category_ranking.py",
        "test_category_tree.py",
        "test_category_tree_seed.py",
        "test_chat_attachments.py",
        "test_chat_field_context.py",
        "test_chat_lease_loss.py",
        "test_chat_measurements.py",
        "test_chat_routes.py",
        "test_chrome_import.py",
        "test_chrome_listing.py",
        "test_chrome_sales.py",
        "test_conversation_activity.py",
        "test_conversation_note_changes.py",
        "test_conversation_notes_recency.py",
        "test_conversation_rename.py",
        "test_conversation_reset.py",
        "test_conversation_status.py",
        "test_conversations_settled.py",
        "test_database_watch.py",
        "test_direct_categories.py",
        "test_draft_generation_audit_2804.py",
        "test_ebay_account_deletion.py",
        "test_ebay_import.py",
        "test_ebay_offers.py",
        "test_ebay_workspace.py",
        "test_editor_safety.py",
        "test_endpoint_loop_checkouts.py",
        "test_error_alerts.py",
        "test_error_email_budget.py",
        "test_error_email_storage.py",
        "test_etsy_eligibility.py",
        "test_etsy_form.py",
        "test_etsy_import.py",
        "test_etsy_listings.py",
        "test_extension_disconnect_retry.py",
        "test_extension_duplicate_copy.py",
        "test_extension_fill_speed.py",
        "test_extension_reconnect.py",
        "test_external_call_deadlines.py",
        "test_facebook_removed.py",
        "test_fill_log.py",
        "test_form_loading_performance.py",
        "test_generated_weight.py",
        "test_generation_comps_opt_in.py",
        "test_generation_feedback.py",
        "test_generation_finish_cancel.py",
        "test_generation_history.py",
        "test_generation_quality.py",
        "test_generation_reuse.py",
        "test_generation_safety.py",
        "test_generation_speed.py",
        "test_hosted_connection_lifetimes.py",
        "test_hosted_read_snapshots.py",
        "test_hosted_seller_email.py",
        "test_hosted_workspace.py",
        "test_inventory_cover_query.py",
        "test_inventory_guardrails.py",
        "test_jev_review.py",
        "test_job_cancel_route.py",
        "test_job_watchdog.py",
        "test_jobs_dispatch.py",
        "test_jobs_list_conversation.py",
        "test_listing_check_matches_publish.py",
        "test_listing_copy.py",
        "test_listing_evidence.py",
        "test_listing_facets.py",
        "test_listing_field_defaults.py",
        "test_listing_field_gaps.py",
        "test_listing_generate.py",
        "test_listing_promotions.py",
        "test_listing_read_cost.py",
        "test_listing_readiness.py",
        "test_listing_sheet.py",
        "test_listing_videos.py",
        "test_locked_size_generation.py",
        "test_marketplace_error_clears.py",
        "test_marketplace_media.py",
        "test_marketplace_statuses.py",
        "test_measure_read.py",
        "test_message_stamps_conversation.py",
        "test_model_usage.py",
        "test_native_contract.py",
        "test_native_editor.py",
        "test_native_field_fill.py",
        "test_native_marketplaces.py",
        "test_offer_analytics.py",
        "test_optional_vendoo.py",
        "test_order_history.py",
        "test_photo_display_order.py",
        "test_photo_edits.py",
        "test_photo_flaw_review.py",
        "test_photo_studio.py",
        "test_photo_thumbnails.py",
        "test_plaid_expenses.py",
        "test_pool_diagnostics.py",
        "test_preflight_shared_build.py",
        "test_promotion_automations.py",
        "test_registry.py",
        "test_registry_and_automation_egress.py",
        "test_relay_sales.py",
        "test_request_timing.py",
        "test_rotate_photo.py",
        "test_sale_calendar.py",
        "test_sale_events.py",
        "test_sale_notifications.py",
        "test_sale_stand_ins.py",
        "test_sales_ledger.py",
        "test_sales_reconciliation.py",
        "test_sandbox.py",
        "test_sandbox_offer_activity.py",
        "test_scheduled_draft_cadence.py",
        "test_schema_covers_platforms.py",
        "test_schema_drift.py",
        "test_schema_migrations.py",
        "test_schema_options.py",
        "test_sell_through.py",
        "test_seller_email_settings.py",
        "test_seller_isolation.py",
        "test_shipping_presets.py",
        "test_size_tag_read.py",
        "test_sku_guard.py",
        "test_unavailable_form_keeps_answers.py",
        "test_upload_photos.py",
        "test_version_rollback.py",
        "test_waterfall_and_poshmark_bot.py",
        "test_worker_sessions.py",
    }
)


def _find_raw_sqlite_test_files(root: Path = TESTS_ROOT) -> set[str]:
    found: set[str] = set()
    for path in sorted(root.rglob("test_*.py")):
        if path.name == Path(__file__).name:
            continue
        text = path.read_text(encoding="utf-8")
        if RAW_SQLITE_PATTERN.search(text) and "pytest.mark.sqlite_only" not in text:
            found.add(path.relative_to(root).as_posix())
    return found


def test_no_new_raw_sqlite_test_files_and_allowlist_stays_shrunk():
    found = _find_raw_sqlite_test_files()
    unexpected = sorted(found - RAW_SQLITE_ALLOWLIST)
    assert not unexpected, (
        "New test files must use `migrated_engine` (or `@pytest.mark.sqlite_only` for SQLite-specific behavior) "
        f"instead of raw create_engine('sqlite...') / memory_engine() / Base.metadata.create_all(): {unexpected}"
    )
    stale = sorted(RAW_SQLITE_ALLOWLIST - found)
    assert not stale, (
        "Remove migrated/deleted test files from RAW_SQLITE_ALLOWLIST in test_postgres_test_fidelity.py "
        f"to keep the allowlist shrinking: {stale}"
    )


def test_critical_migrated_suites_are_excluded_from_raw_sqlite_allowlist():
    overlap = MIGRATED_CRITICAL_SUITES & RAW_SQLITE_ALLOWLIST
    assert not overlap, f"Migrated critical suites must not be in RAW_SQLITE_ALLOWLIST: {sorted(overlap)}"
    for rel in sorted(MIGRATED_CRITICAL_SUITES):
        path = TESTS_ROOT / rel
        assert path.exists(), f"Expected migrated suite missing: {rel}"
        text = path.read_text(encoding="utf-8")
        assert not RAW_SQLITE_PATTERN.search(text), f"{rel} still constructs a raw SQLite engine"


def test_migrated_engine_uses_postgres_under_postgres_ci(migrated_engine):
    if os.environ.get("ANTEROOM_TEST_DATABASE_URL"):
        assert migrated_engine.dialect.name == "postgresql"
    else:
        assert migrated_engine.dialect.name == "sqlite"
