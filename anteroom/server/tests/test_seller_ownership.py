from __future__ import annotations

from datetime import UTC, datetime
import uuid

from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from anteroom.database import Base, load_models, make_engine
from anteroom.models.conversation import Conversation
from anteroom.models.ownership import LOCAL_USER_ID, SellerOwned
from anteroom.services import backups, schema_migrations

PREVIOUS_REVISION = "3ec056c582ed"
CURRENT_REVISION = schema_migrations.head_revision()
SHARED_TABLES = {"category_trees", "category_tree_nodes", "sourcing_lots"}
# Global operator accounting is not public taxonomy. Its migration denies
# seller access; test_error_email_budget exercises those Postgres permissions.
OPERATOR_TABLES = {"error_email_state", "error_email_groups", "error_email_occurrences"}


@pytest.fixture
def migration_engine(tmp_path, monkeypatch):
    """Use the suite's database dialect, but never migrate its shared database."""
    from anteroom.database import engine as application_engine

    monkeypatch.setattr(backups, "BACKUPS_DIR", str(tmp_path / "backups"))
    if application_engine.dialect.name == "sqlite":
        engine = make_engine(f"sqlite:///{tmp_path / 'ownership.db'}")
        yield engine
        engine.dispose()
        return

    name = "ownership_migration_" + uuid.uuid4().hex
    admin = application_engine.execution_options(isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(sa.text(f'CREATE DATABASE "{name}"'))
    engine = make_engine(application_engine.url.set(database=name).render_as_string(hide_password=False))
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(sa.text(f'DROP DATABASE "{name}" WITH (FORCE)'))


def migration_config(engine):
    return schema_migrations.alembic_config(engine.url.render_as_string(hide_password=False))


def seed_previous_release(engine):
    now = datetime.now(UTC)
    rows = {
        "conversations": {"id": "kept-item", "title": "Vintage coat", "notes": "Keep my notes"},
        "messages": {"id": "kept-message", "conversation_id": "kept-item", "role": "user", "text": "Keep the measurements",
                     "photo_fingerprint": "a" * 64},
        "photos": {"id": "kept-photo", "conversation_id": "kept-item", "original_filename": "coat.jpg",
                   "stored_filename": "kept-photo.jpg", "mime_type": "image/jpeg", "size_bytes": 1024, "display_order": 0},
        "listing_revisions": {"id": "kept-revision", "conversation_id": "kept-item",
                              "listing_json": {"title": "Vintage coat", "price": 42}, "source": "seller"},
        "listings": {"conversation_id": "kept-item", "current_revision_id": "kept-revision"},
        "jobs": {"id": "kept-job", "conversation_id": "kept-item", "approved_revision_id": "kept-revision",
                 "listing_snapshot": {"title": "Vintage coat"}, "status": "completed"},
        "job_events": {"id": "kept-event", "job_id": "kept-job", "sequence": 0, "event_type": "saved_draft"},
        "marketplace_sales": {"id": "kept-sale", "marketplace": "ebay", "order_id": "order-1", "line_id": "line-1",
                              "conversation_id": "kept-item", "state": "new", "received_at": now},
        "assistant_threads": {"id": "kept-thread", "title": "My shop", "created_at": now, "updated_at": now},
        "assistant_messages": {"id": "kept-assistant-message", "thread_id": "kept-thread", "role": "user",
                               "text": "Keep my shop history", "created_at": now},
    }
    metadata = sa.MetaData()
    with engine.begin() as connection:
        for name, values in rows.items():
            table = sa.Table(name, metadata, autoload_with=connection)
            connection.execute(table.insert().values(**values))
    return rows


# Columns a later revision added to jobs, as an upgraded row reads them.
JOB_LEASE_DEFAULTS = {"lease_owner": None, "leased_until": None, "cancel_requested": False, "requested_by": None}
# Revision d0e4f3a92b68: Finished items from older builds stay the seller's decision.
# Revision e5c2a8f4d1b7 adds the star, off for every existing item.
CONVERSATION_SETTLEMENT_DEFAULTS = {
    "settled_by_seller": True,
    "favorite": False,
    "stock_location_id": None,
    "edit_flag_reason": None,
}
# A photo reading from before notes were recorded is not reused by a retry.
MESSAGE_NOTES_DEFAULTS = {"notes_fingerprint": None}
# Revision c7e4a9b2f108: Sales from older builds start without a connection reference until synced.
MARKETPLACE_SALE_CONNECTION_DEFAULTS = {"connection_id": None}
# Revision e7b2c4d9f1a8: photos added before attribution existed have no uploader or EXIF date.
PHOTO_UPLOAD_DEFAULTS = {"uploaded_by": None, "upload_surface": None, "taken_at": None}
# Revision c2d9f4a8e103: Draft scheduling is opt-in and off by default.
LISTING_SCHEDULE_DEFAULTS = {
    "ready_to_list": False,
    "scheduled_publish_at": None,
    "scheduled_marketplaces": None,
    "scheduled_revision_id": None,
    "scheduled_confirmed_at": None,
    "scheduled_status": None,
    "scheduled_error": None,
    "scheduled_content_digest": None,
    "scheduled_requested_by": None,
    "scheduled_ebay_ad_rate": None,
    "scheduled_mode": None,
    "scheduled_queue_position": None,
    # Revision a9c4e7f1b2d6: the scheduling MCP agent identity, blank on older drafts.
    "scheduled_agent_ref": None,
    # Revision e7c3a1f9b2d4: no draft starts on hold.
    "draft_hold_reason": None,
}


def read_rows(engine, names):
    with engine.connect() as connection:
        metadata = sa.MetaData()
        return {
            name: [dict(row) for row in connection.execute(sa.select(sa.Table(name, metadata, autoload_with=connection))).mappings()]
            for name in names
        }


def test_every_model_has_explicit_seller_operator_or_public_taxonomy_ownership():
    load_models()
    shared = set()
    for mapper in Base.registry.mappers:
        table = mapper.local_table
        if not issubclass(mapper.class_, SellerOwned):
            shared.add(table.name)
            continue
        assert not table.c.user_id.nullable
        assert table.c.user_id.index
    assert shared == SHARED_TABLES | OPERATOR_TABLES


def test_previous_release_upgrade_preserves_records_and_constraints(engine_at_revision):
    engine = engine_at_revision(PREVIOUS_REVISION)
    names = seed_previous_release(engine)
    before = read_rows(engine, names)
    inspector = sa.inspect(engine)
    foreign_keys = {name: inspector.get_foreign_keys(name) for name in inspector.get_table_names()}
    old_indexes = {name: {index["name"] for index in inspector.get_indexes(name) if not index.get("duplicates_constraint")} for name in inspector.get_table_names()}

    assert schema_migrations.ensure_schema(engine) == CURRENT_REVISION
    assert schema_migrations.recorded_revision(engine) == CURRENT_REVISION
    after = read_rows(engine, names)
    for name, rows in before.items():
        assert after[name] == [dict(row, user_id=LOCAL_USER_ID,
                                   **({"inventory_quantity": None, "etsy_eligible": False, "normalized_hash": None, "generation_feedback": None, "inventory_fields": {
                                       "sku": None, "price": 42, "quantity": None, "cost": None, "brand": None,
                                       "category_path": None, "title": "Vintage coat", "type": None,
                                       "season": None, "material": None,
                                   }} if name == "listing_revisions" else {}), **(JOB_LEASE_DEFAULTS if name == "jobs" else {}),
                                   **(CONVERSATION_SETTLEMENT_DEFAULTS if name == "conversations" else {}),
                                   **(LISTING_SCHEDULE_DEFAULTS if name == "listings" else {}),
                                   **(MESSAGE_NOTES_DEFAULTS if name == "messages" else {}),
                                   **({"visuals": None} if name == "assistant_messages" else {}),
                                   **(MARKETPLACE_SALE_CONNECTION_DEFAULTS if name == "marketplace_sales" else {}),
                                   **(PHOTO_UPLOAD_DEFAULTS if name == "photos" else {})) for row in rows]

    inspector = sa.inspect(engine)
    for table in Base.metadata.tables.values():
        columns = {column["name"]: column for column in inspector.get_columns(table.name)}
        indexes = {index["name"] for index in inspector.get_indexes(table.name)}
        assert old_indexes.get(table.name, set()) <= indexes
        assert all(key in inspector.get_foreign_keys(table.name) for key in foreign_keys.get(table.name, []))
        if table.name in SHARED_TABLES | OPERATOR_TABLES:
            assert "user_id" not in columns
        else:
            assert not columns["user_id"]["nullable"]
            assert f"ix_{table.name}_user_id" in indexes
    with engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
    # Reopening a migrated install must leave its records and ownership alone.
    assert schema_migrations.ensure_schema(engine) == CURRENT_REVISION
    assert read_rows(engine, names) == after


def test_fresh_database_supports_local_and_explicit_seller_ownership(migration_engine):
    engine = migration_engine
    schema_migrations.ensure_schema(engine)
    seller = str(uuid.uuid4())
    with Session(engine) as db:
        db.add_all([Conversation(id="local", title="Local draft"),
                    Conversation(id="account", title="Account draft", user_id=seller)])
        db.commit()
        assert db.get(Conversation, "local").user_id == LOCAL_USER_ID
        assert db.get(Conversation, "account").user_id == seller
    # Existing SQL writers also keep working; an explicit NULL never does.
    with engine.begin() as connection:
        connection.execute(sa.text("INSERT INTO conversations (id, title) VALUES ('raw', 'SQL draft')"))
        assert connection.execute(sa.text("SELECT user_id FROM conversations WHERE id = 'raw'")).scalar_one() == LOCAL_USER_ID
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(sa.text("INSERT INTO conversations (id, user_id) VALUES ('unowned', NULL)"))


@pytest.mark.sqlite_only("only Mac SQLite databases predate Alembic")
def test_pre_alembic_database_gets_ownership_without_losing_rows(engine_at_revision):
    engine = engine_at_revision(PREVIOUS_REVISION)
    names = seed_previous_release(engine)
    before = read_rows(engine, names)
    with engine.begin() as connection:
        connection.execute(sa.text("DROP TABLE alembic_version"))
        # Adoption must handle a mix of old and newly created tables.
        connection.execute(sa.text("DROP TABLE similar_item_reviews"))
    assert schema_migrations.ensure_schema(engine) == CURRENT_REVISION
    for name, rows in before.items():
        assert read_rows(engine, [name])[name] == [dict(row, user_id=LOCAL_USER_ID,
            **({"inventory_quantity": None, "etsy_eligible": False, "normalized_hash": None, "generation_feedback": None, "inventory_fields": {
                "sku": None, "price": 42, "quantity": None, "cost": None, "brand": None,
                "category_path": None, "title": "Vintage coat", "type": None,
                "season": None, "material": None,
            }} if name == "listing_revisions" else {}), **(JOB_LEASE_DEFAULTS if name == "jobs" else {}),
                                   **(CONVERSATION_SETTLEMENT_DEFAULTS if name == "conversations" else {}),
                                   **(LISTING_SCHEDULE_DEFAULTS if name == "listings" else {}),
                                   **(MESSAGE_NOTES_DEFAULTS if name == "messages" else {}),
                                   **({"visuals": None} if name == "assistant_messages" else {}),
                                   **(MARKETPLACE_SALE_CONNECTION_DEFAULTS if name == "marketplace_sales" else {}),
                                   **(PHOTO_UPLOAD_DEFAULTS if name == "photos" else {})) for row in rows]
    assert schema_migrations.recorded_revision(engine) == CURRENT_REVISION
    assert len(backups.list_snapshots(backups.BACKUPS_DIR)) == 1


@pytest.mark.sqlite_only("snapshots are written for local SQLite upgrades")
def test_upgrade_snapshot_keeps_the_previous_schema(engine_at_revision, tmp_path):
    engine = engine_at_revision(PREVIOUS_REVISION)
    names = seed_previous_release(engine)
    before = read_rows(engine, names)
    schema_migrations.ensure_schema(engine)
    snapshot = backups.list_snapshots(backups.BACKUPS_DIR)[0]
    restored = backups.decompress_snapshot(snapshot.path, tmp_path / "restored.db")
    snapshot_engine = make_engine(f"sqlite:///{restored}")
    try:
        assert read_rows(snapshot_engine, names) == before
        assert schema_migrations.recorded_revision(snapshot_engine) == PREVIOUS_REVISION
    finally:
        snapshot_engine.dispose()


def test_hosted_due_owners_include_schedule_and_relist_only_sellers(engine_at_revision):
    from anteroom.services.hosted_automation_scheduler import due_owners
    from anteroom.database import engine as application_engine

    if application_engine.dialect.name != "postgresql":
        pytest.skip("Hosted discovery requires PostgreSQL")
    engine = engine_at_revision("8580524be7de")
    schema_migrations.ensure_schema(engine)
    drafts, relist, disabled = (str(uuid.uuid4()) for _ in range(3))
    with engine.begin() as db:
        db.execute(sa.text("INSERT INTO conversations (id, user_id) VALUES ('due-draft', :owner)"), {"owner": drafts})
        db.execute(sa.text("""
            INSERT INTO listings (user_id, conversation_id, ready_to_list, scheduled_status,
                                  scheduled_confirmed_at, scheduled_publish_at)
            VALUES (:owner, 'due-draft', true, 'scheduled', now(), (now() AT TIME ZONE 'utc') - interval '1 minute')
        """), {"owner": drafts})
        db.execute(sa.text("""
            INSERT INTO marketplace_relist_rules (id, user_id, marketplace, enabled, filters, created_at, updated_at)
            VALUES ('enabled', :enabled, 'poshmark', true, '{}', now(), now()),
                   ('disabled', :disabled, 'poshmark', false, '{}', now(), now())
        """), {"enabled": relist, "disabled": disabled})
        assert not db.scalar(sa.text("""
            SELECT has_function_privilege('anteroom_seller', 'anteroom_private.due_automation_owners()', 'EXECUTE')
        """))
    assert set(due_owners(engine)) == {drafts, relist}
