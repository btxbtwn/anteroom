from __future__ import annotations

from datetime import datetime, UTC, timedelta
import uuid

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from test_seller_ownership import migration_engine, migration_config, read_rows  # noqa: F401
from anteroom.database import Base, load_models
from anteroom.models.conversation import Conversation
from anteroom.models.listing_copy import ListingCopyReceipt
from anteroom.models.similar_item import PhotoFingerprint
from anteroom.services import schema_migrations
from anteroom.services.hosted_database import SellerDatabaseSession
from anteroom.services.listing_copy import copy_result, completed_copy

ALICE, BOB = str(uuid.uuid4()), str(uuid.uuid4())
PREVIOUS_REVISION = "9664651bec7c"

# User-chosen/external identities may be identical in independent shops.
CASES = [
    ("category_schemas", dict(general_path="Clothing", marketplace="ebay", category_path="Coats", fields=[])),
    ("category_field_schemas", dict(marketplace="ebay", category_id="123", fields=[])),
    ("category_nodes", dict(marketplace="ebay", path="Clothing/Coats", parent_path="Clothing", label="Coats")),
    ("diagnostic_runs", dict(observation_id="observation", job_id="job", step="fill", collector_version="1", mode="test")),
    ("ebay_offer_rules", dict(account_id="account", listing_id="123", discount_percent=10, minimum_price_cents=1000)),
    ("field_registry", dict(marketplace="ebay", category_path="Coats", normalized_label="brand")),
    ("marketplace_offer_floors", dict(marketplace="ebay", listing_id="123", floor_cents=1000)),
    ("marketplace_sales", dict(marketplace="ebay", order_id="order", line_id="line")),
    ("photo_fingerprints", dict(checksum="same-photo", dhash="a" * 16)),
    ("listing_copy_receipts", dict(request_id="same-request", fingerprint="basis", source_id="source")),
    ("ebay_actions", dict(account_id="account", kind="offer", resource_id="123", fingerprint="basis", state="sending",
                          expires_at=datetime.now(UTC) + timedelta(hours=1))),
]

PLAID_CASES = [
    ("plaid_connections", dict(institution_id="bank", institution_name="Bank", environment="sandbox", accounts=[])),
    ("plaid_transactions", dict(import_key="transaction", imported_revision=1)),
]


def owned_values(values, seller):
    return values | ({"job_id": f"job-{seller}"} if "job_id" in values else {})


def seed_sellers(engine):
    load_models()
    with engine.begin() as connection:
        for seller in (ALICE, BOB):
            connection.execute(sa.text("INSERT INTO conversations (id, user_id) VALUES (:item, :seller)"),
                               {"item": f"item-{seller}", "seller": seller})
            connection.execute(sa.text("INSERT INTO jobs (id, conversation_id, user_id, approved_revision_id, listing_snapshot) "
                                       "VALUES (:job, :item, :seller, 'revision', '{}')"),
                               {"job": f"job-{seller}", "item": f"item-{seller}", "seller": seller})


def prepare(engine, revision="head"):
    load_models()
    command.upgrade(migration_config(engine), revision)
    seed_sellers(engine)


@pytest.mark.parametrize("table_name,values", CASES + PLAID_CASES, ids=[case[0] for case in CASES + PLAID_CASES])
def test_independent_shops_can_reuse_keys_but_same_shop_cannot(migrated_engine, table_name, values):
    engine = migrated_engine
    seed_sellers(engine)
    table = Base.metadata.tables[table_name]
    for seller in [ALICE, BOB]:
        with engine.begin() as connection:
            connection.execute(table.insert().values(**owned_values(values, seller), user_id=seller))
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(table.insert().values(**owned_values(values, ALICE), user_id=ALICE))
    with engine.connect() as connection:
        assert connection.scalar(sa.select(sa.func.count()).select_from(table)) == 2


def test_upgrade_keeps_all_keyed_records_and_matches_models(migration_engine):  # noqa: F811
    engine = migration_engine
    prepare(engine, PREVIOUS_REVISION)
    with engine.begin() as connection:
        for name, values in CASES:
            table = Base.metadata.tables[name]
            connection.execute(table.insert().values(**owned_values(values, ALICE), user_id=ALICE))
    names = [name for name, _ in CASES]
    before = read_rows(engine, names)
    schema_migrations.ensure_schema(engine)
    after = read_rows(engine, names)
    for row in after["ebay_actions"]:
        assert row.pop("ad_listing_ids") is None
    for row in after["ebay_offer_rules"]:
        assert row.pop("waterfall_steps") is None
    for row in after["marketplace_sales"]:
        assert row.pop("connection_id") is None
    assert after == before
    with engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
    for name, values in CASES:
        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(Base.metadata.tables[name].insert().values(**owned_values(values, ALICE), user_id=ALICE))
        with engine.begin() as connection:
            connection.execute(Base.metadata.tables[name].insert().values(**owned_values(values, BOB), user_id=BOB))


def test_hosted_copy_receipts_and_photo_identity_are_separate_per_seller(migrated_engine):
    engine = migrated_engine
    if engine.dialect.name != "postgresql":
        pytest.skip("Hosted sessions require PostgreSQL")
    seed_sellers(engine)
    for seller, item in [(ALICE, "alice-copy"), (BOB, "bob-copy")]:
        with SellerDatabaseSession(bind=engine, user_id=seller) as db:
            db.add(Conversation(id=item))
            db.commit()
            db.add_all([ListingCopyReceipt(request_id="same-request", fingerprint="basis", source_id="source", conversation_id=item),
                        PhotoFingerprint(checksum="same-photo", dhash=item)])
            db.commit()
    for seller, item in [(ALICE, "alice-copy"), (BOB, "bob-copy")]:
        with SellerDatabaseSession(bind=engine, user_id=seller) as db:
            assert copy_result(db, "source", "same-request") == item
            assert completed_copy(db, "listing", "source", "same-request", "basis") == item
            assert db.query(PhotoFingerprint).one().dhash == item
            assert db.get(PhotoFingerprint, {"user_id": seller, "checksum": "same-photo"}).dhash == item


def test_hosted_ebay_in_flight_lock_is_per_seller(migrated_engine):
    engine = migrated_engine
    if engine.dialect.name != "postgresql":
        pytest.skip("Hosted sessions require PostgreSQL")
    seed_sellers(engine)
    table = Base.metadata.tables["ebay_actions"]
    values = dict(CASES[-1][1])
    for seller in [ALICE, BOB]:
        with SellerDatabaseSession(bind=engine, user_id=seller) as db:
            db.execute(table.insert().values(**values, user_id=seller))
            db.commit()
    with SellerDatabaseSession(bind=engine, user_id=ALICE) as db:
        with pytest.raises(IntegrityError):
            db.execute(table.insert().values(**values, user_id=ALICE))
        db.rollback()
        assert len(db.execute(sa.select(table)).all()) == 1


@pytest.mark.sqlite_only("only desktop SQLite databases predate Alembic")
def test_pre_alembic_key_upgrade_preserves_diagnostic_children(migration_engine):  # noqa: F811
    engine = migration_engine
    prepare(engine, PREVIOUS_REVISION)
    with engine.begin() as connection:
        run = Base.metadata.tables["diagnostic_runs"]
        observation = Base.metadata.tables["field_observations"]
        connection.execute(run.insert().values(id="run", **(CASES[3][1] | {"job_id": f"job-{ALICE}", "user_id": ALICE})))
        connection.execute(observation.insert().values(id="field", diagnostic_run_id="run", observation_id="field-id", user_id=ALICE))
        connection.execute(sa.text("DROP TABLE alembic_version"))
    before = read_rows(engine, ["diagnostic_runs", "field_observations"])
    schema_migrations.ensure_schema(engine)
    assert read_rows(engine, before) == before
    with engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
