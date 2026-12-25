"""Backfill Poshmark activity and pause state without a day-one alert storm."""
from __future__ import annotations

from datetime import UTC, datetime

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import inspect, text

from anteroom.database import Base
from anteroom.services import schema_migrations


def test_upgrade_backfills_activity_and_pause_state(engine_at_revision):
    engine = engine_at_revision("b4e7c2a9d1f3")
    config = schema_migrations.alembic_config(engine.url.render_as_string(hide_password=False))
    with engine.begin() as connection:
        for conv_id, title in (
            ("c1", "No evidence"), ("c2", "Shared"), ("c3", "Relisted"), ("c4", "Relist log"),
            ("c5", "URL only"),
        ):
            connection.execute(text(
                "INSERT INTO conversations (id, title, status) VALUES (:id, :title, 'active')"
            ), {"id": conv_id, "title": title})
        for row_id, conv_id, listing_id in (
            ("ml1", "c1", "posh-a"),
            ("ml2", "c2", "posh-b"),
            ("ml3", "c3", "posh-c"),
            ("ml4", "c4", "posh-d"),
        ):
            connection.execute(text(
                "INSERT INTO marketplace_listings (id, conversation_id, marketplace, state, listing_id, "
                "listed_at, listed_price, created_at, updated_at) VALUES "
                "(:id, :conv_id, 'poshmark', 'published', :listing_id, :listed_at, 40.0, '2026-09-01', '2026-09-01')"
            ), {
                "id": row_id,
                "conv_id": conv_id,
                "listing_id": listing_id,
                "listed_at": "2026-11-01" if conv_id == "c3" else "2026-09-01",
            })
        connection.execute(text(
            "INSERT INTO marketplace_listings (id, conversation_id, marketplace, state, listing_url, "
            "listed_at, listed_price, created_at, updated_at) VALUES "
            "('ml5', 'c5', 'poshmark', 'published', "
            "'https://poshmark.com/listing/0123456789abcdef01234567', '2026-09-01', 40.0, '2026-09-01', '2026-09-01')"
        ))
        connection.execute(text(
            "INSERT INTO listing_promotions (id, batch_id, conversation_id, marketplace, action, listing_id, "
            "state, created_at, expires_at, sent_at) VALUES "
            "('p1', 'b1', 'c2', 'poshmark', 'share', 'posh-b', 'done', '2026-10-01', '2026-10-01', :sent_at)"
        ), {"sent_at": "2026-09-30T20:00:00-05:00" if engine.dialect.name == "sqlite" else "2026-10-01 01:00:00"})
        connection.execute(text(
            "INSERT INTO listing_promotions (id, batch_id, conversation_id, marketplace, action, listing_id, "
            "state, created_at, expires_at, sent_at) VALUES "
            "('p2', 'b2', 'c5', 'poshmark', 'share', '0123456789abcdef01234567', 'done', "
            "'2026-10-05', '2026-10-05', '2026-10-05')"
        ))
        connection.execute(text(
            "INSERT INTO jobs (id, conversation_id, approved_revision_id, listing_snapshot, status, current_step, "
            "created_at, updated_at) VALUES "
            "('j1', 'c3', 'r1', '{}', 'completed', 'native_poshmark_update', '2026-10-15', '2026-10-15')"
        ))
        connection.execute(text(
            "INSERT INTO marketplace_relist_logs (id, conversation_id, marketplace, status, created_at) VALUES "
            "('rl1', 'c4', 'poshmark', 'completed', '2026-10-20')"
        ))
        for row_id, enabled, reason, updated in (
            ("a1", False, "Paused: Poshmark asked for a check before sharing.", "2026-12-01"),
            ("a2", False, None, "2026-12-01"),
            ("a3", True, None, "2026-12-01"),
        ):
            connection.execute(text(
                "INSERT INTO promotion_automations (id, marketplace, action, name, enabled, scope, "
                "conversation_ids, excluded_ids, min_days_listed, paused_reason, created_at, updated_at) VALUES "
                "(:id, 'poshmark', 'share', :id, :enabled, 'all', '[]', '[]', 0, :reason, '2026-11-01', :updated)"
            ), {"id": row_id, "enabled": enabled, "reason": reason, "updated": updated})

    before = datetime.now(UTC).replace(tzinfo=None)
    command.upgrade(config, "head")
    with engine.connect() as connection:
        listings = {
            row.id: row
            for row in connection.execute(text(
                "SELECT id, last_activity_at, last_shared_at FROM marketplace_listings"
            )).mappings()
        }
        baseline = datetime.fromisoformat(str(listings["ml1"]["last_activity_at"]))
        assert baseline >= before
        assert datetime.fromisoformat(str(listings["ml2"]["last_activity_at"])) == datetime(2026, 10, 1, 1)
        assert listings["ml2"]["last_shared_at"] and str(listings["ml2"]["last_shared_at"]).startswith("2026-10-01")
        assert listings["ml3"]["last_activity_at"] and str(listings["ml3"]["last_activity_at"]).startswith("2026-11-01")
        assert listings["ml4"]["last_activity_at"] and str(listings["ml4"]["last_activity_at"]).startswith("2026-10-20")
        assert listings["ml5"]["last_activity_at"] and str(listings["ml5"]["last_activity_at"]).startswith("2026-10-05")
        assert listings["ml5"]["last_shared_at"] and str(listings["ml5"]["last_shared_at"]).startswith("2026-10-05")

        pauses = {
            row.id: row
            for row in connection.execute(text(
                "SELECT id, paused_at, pause_code FROM promotion_automations"
            )).mappings()
        }
        assert pauses["a1"]["pause_code"] == "challenge"
        assert str(pauses["a1"]["paused_at"]).startswith("2026-12-01")
        assert pauses["a2"]["pause_code"] == "seller"
        assert pauses["a2"]["paused_at"] is None
        assert pauses["a3"]["pause_code"] is None and pauses["a3"]["paused_at"] is None

        indexes = {index["name"] for index in inspect(connection).get_indexes("marketplace_listings")}
        assert "ix_marketplace_listings_poshmark_activity" in indexes
        automation_indexes = {index["name"] for index in inspect(connection).get_indexes("promotion_automations")}
        assert "ix_promotion_automations_poshmark_share_pause" in automation_indexes
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []

    command.downgrade(config, "b4e7c2a9d1f3")
    with engine.connect() as connection:
        listing_columns = {column["name"] for column in inspect(connection).get_columns("marketplace_listings")}
        automation_columns = {column["name"] for column in inspect(connection).get_columns("promotion_automations")}
        assert "last_activity_at" not in listing_columns and "last_shared_at" not in listing_columns
        assert "paused_at" not in automation_columns and "pause_code" not in automation_columns
    command.upgrade(config, "head")
    with engine.connect() as connection:
        assert "last_activity_at" in {column["name"] for column in inspect(connection).get_columns("marketplace_listings")}
