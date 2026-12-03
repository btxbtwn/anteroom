"""Regression tests for field_registry caching and slim automation listing reads (#2653)."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker

from anteroom.database import Base, load_models
from anteroom.models.conversation import Conversation
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.models.registry import FieldRegistry
from anteroom.repositories.queries import RegistryRepo
from anteroom.services import automations, category_fields, schema_migrations  # noqa: F401
from anteroom.services.hosted_database import SellerDatabaseSession
from anteroom.services.registry import RegistryService
from test_seller_ownership import migration_engine  # noqa: F401

NOW = datetime(2026, 12, 2, 16, 0, tzinfo=UTC)


@pytest.fixture
def local_db(tmp_path):
    load_models()
    engine = create_engine(f"sqlite:///{tmp_path / 'reg.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    yield engine, factory
    engine.dispose()


def _sql_statements(engine, fn):
    seen: list[str] = []

    def record(_conn, _cursor, statement, *_args):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        result = fn()
    finally:
        event.remove(engine, "before_cursor_execute", record)
    return seen, result


def test_field_registry_cache_reuses_reads_and_invalidates_on_writes(local_db):
    engine, factory = local_db
    with factory() as db:
        RegistryRepo(db).upsert_schema_fields(
            "poshmark", "Women > Tops",
            [{"label": "Neckline", "controlType": "dropdown", "options": ["Crew", "V-Neck"]}],
        )
        db.commit()

    # First read populates the cache; repeated reads across fresh RegistryService instances hit DB 0 times.
    with factory() as db:
        stmts1, _ = _sql_statements(engine, lambda: (
            RegistryService(db).normalize_value("poshmark", "neckline", "crew", "Women > Tops"),
            RegistryService(db).merge_learned_fields({"category_path": "Women > Tops"}),
            RegistryService(db).generation_context("Women > Tops"),
            RegistryRepo(db).fields_for_categories({"Women > Tops"}),
        ))
    assert any("field_registry" in s for s in stmts1)

    with factory() as db:
        stmts2, (norm, added, ctx, preloaded) = _sql_statements(engine, lambda: (
            RegistryService(db).normalize_value("poshmark", "neckline", "v-neck", "Women > Tops"),
            RegistryService(db).merge_learned_fields({"category_path": "Women > Tops"}),
            RegistryService(db).generation_context("Women > Tops"),
            RegistryRepo(db).fields_for_categories({"Women > Tops"}),
        ))
    assert [s for s in stmts2 if "field_registry" in s] == []
    assert norm == ("V-Neck", True, "")
    assert added == ["poshmark_specifics.neckline"]
    assert "poshmark" in ctx and "V-Neck" in ctx
    assert len(preloaded) == 1

    # Direct ORM insert invalidates cache immediately on commit (and uncommitted writes are visible in-session).
    with factory() as db:
        db.add(FieldRegistry(
            marketplace="depop", category_path=None, normalized_label="material",
            known_options=["Cotton", "Wool"],
        ))
        db.flush()
        assert RegistryService(db).normalize_value("depop", "material", "wool") == ("Wool", True, "")
        db.commit()

    with factory() as db:
        assert RegistryService(db).normalize_value("depop", "material", "cotton") == ("Cotton", True, "")


def test_field_registry_cache_is_strictly_isolated_between_sellers(migration_engine):  # noqa: F811
    if migration_engine.dialect.name != "postgresql":
        pytest.skip("Seller isolation requires PostgreSQL")
    with migration_engine.begin() as conn:
        for role in ("authenticated", "anon"):
            conn.execute(text(f"DO $$ BEGIN CREATE ROLE {role} NOLOGIN; "
                              "EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL; END $$"))
    schema_migrations.ensure_schema(migration_engine)
    alice, bob = str(uuid.uuid4()), str(uuid.uuid4())

    with SellerDatabaseSession(bind=migration_engine, user_id=alice) as db:
        RegistryRepo(db).upsert_schema_fields(
            "poshmark", None, [{"label": "Brand", "controlType": "dropdown", "options": ["AliceBrand"]}],
        )
        db.commit()
    with SellerDatabaseSession(bind=migration_engine, user_id=bob) as db:
        RegistryRepo(db).upsert_schema_fields(
            "poshmark", None, [{"label": "Brand", "controlType": "dropdown", "options": ["BobBrand"]}],
        )
        db.commit()

    with SellerDatabaseSession(bind=migration_engine, user_id=alice) as db:
        assert RegistryRepo(db).valid_options().get(("poshmark", "brand")) == ["AliceBrand"]
    with SellerDatabaseSession(bind=migration_engine, user_id=bob) as db:
        assert RegistryRepo(db).valid_options().get(("poshmark", "brand")) == ["BobBrand"]


def test_automations_select_items_and_original_price_avoid_full_listing_json(local_db):
    from anteroom.models.listing import Listing, ListingRevision

    engine, factory = local_db
    with factory() as db:
        import json
        conv = Conversation(
            id="c1", title="Vintage Jacket", status="active",
            notes=json.dumps({"vendooDates": {"listed": (NOW - timedelta(days=45)).isoformat()}}),
        )
        db.add(conv)
        db.flush()
        db.add(ListingRevision(
            id="r1", conversation_id="c1", source="test",
            listing_json={"title": "Vintage Jacket", "price": 80, "brand": "Levi", "category_path": "Men > Jackets"},
            created_at=NOW - timedelta(days=50),
        ))
        db.add(ListingRevision(
            id="r2", conversation_id="c1", source="user_form", parent_revision_id="r1",
            listing_json={
                "title": "Vintage Jacket", "price": 64, "brand": "Levi", "department": "Men",
                "category_path": "Men > Jackets", "tags": ["denim", "vintage"],
                "poshmark_specifics": {"categoryPath": ["Men", "Jackets & Coats"]},
                "_native_forms": {"ebay": {"huge": "x" * 5000}},
            },
            created_at=NOW - timedelta(days=10),
        ))
        db.add(Listing(conversation_id="c1", current_revision_id="r2"))
        db.add(MarketplaceListing(
            conversation_id="c1", marketplace="ebay", state="published", listing_id="e1",
            created_at=NOW - timedelta(days=45), updated_at=NOW - timedelta(days=45),
        ))
        db.commit()

    # 1. Without department/category/brand filters: zero references to listing_json at all.
    spec = {
        "marketplaces": ["ebay"],
        "filters": {"min_age_days": 30},
        "actions": [{"type": "price", "mode": "percent", "value": 25, "floor": 20}],
    }
    with factory() as db:
        stmts, items = _sql_statements(engine, lambda: automations.select_items(db, spec, NOW))
    assert len(items) == 1
    assert items[0]["include"] is True, items[0]
    assert items[0]["original_price"] == 80.0
    assert items[0]["price"] == 64.0
    assert [s for s in stmts if "listing_revisions.listing_json" in s] == []

    # 2. With department/category/brand filters: extracts only JSON subpaths, never whole listing_json.
    filtered_spec = {
        "marketplaces": ["ebay"],
        "filters": {"min_age_days": 30, "department": "men", "category": "coats", "brand": "levi"},
        "actions": [{"type": "price", "mode": "percent", "value": 25, "floor": 20}],
    }
    with factory() as db:
        stmts_f, items_f = _sql_statements(engine, lambda: automations.select_items(db, filtered_spec, NOW))
    assert len(items_f) == 1
    assert items_f[0]["include"] is True, items_f[0]
    # Must never select bare `listing_revisions.listing_json AS` (whole blob).
    assert [s for s in stmts_f if "listing_revisions.listing_json AS" in s] == []


def test_automations_filtered_select_items_on_postgres_avoids_whole_listing_json(migration_engine):  # noqa: F811
    if migration_engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL JSONB extraction test")
    import json
    from anteroom.models.listing import Listing, ListingRevision

    with migration_engine.begin() as conn:
        for role in ("authenticated", "anon"):
            conn.execute(text(f"DO $$ BEGIN CREATE ROLE {role} NOLOGIN; "
                              "EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL; END $$"))
    schema_migrations.ensure_schema(migration_engine)
    seller = str(uuid.uuid4())
    with SellerDatabaseSession(bind=migration_engine, user_id=seller) as db:
        db.add(Conversation(
            id="pg-c1", title="Vintage Jacket", status="active",
            notes=json.dumps({"vendooDates": {"listed": (NOW - timedelta(days=45)).isoformat()}}),
        ))
        db.flush()
        db.add(ListingRevision(
            id="pg-r1", conversation_id="pg-c1", source="test",
            listing_json={"title": "Vintage Jacket", "price": 80, "brand": "Levi", "category_path": "Men > Jackets"},
            created_at=NOW - timedelta(days=50),
        ))
        db.add(ListingRevision(
            id="pg-r2", conversation_id="pg-c1", source="user_form", parent_revision_id="pg-r1",
            listing_json={
                "title": "Vintage Jacket", "price": 64, "brand": "Levi", "department": "Men",
                "category_path": "Men > Jackets", "tags": ["denim", "vintage"],
                "poshmark_specifics": {"categoryPath": ["Men", "Jackets & Coats"]},
                "_native_forms": {"ebay": {"huge": "x" * 20_000}},
            },
            created_at=NOW - timedelta(days=10),
        ))
        db.add(Listing(conversation_id="pg-c1", current_revision_id="pg-r2"))
        db.add(MarketplaceListing(
            conversation_id="pg-c1", marketplace="ebay", state="published", listing_id="e1",
            created_at=NOW - timedelta(days=45), updated_at=NOW - timedelta(days=45),
        ))
        db.commit()

    spec = {
        "marketplaces": ["ebay"],
        "filters": {"min_age_days": 30, "department": "men", "category": "coats", "brand": "levi"},
        "actions": [{"type": "price", "mode": "percent", "value": 25, "floor": 20}],
    }
    with SellerDatabaseSession(bind=migration_engine, user_id=seller) as db:
        stmts, items = _sql_statements(migration_engine, lambda: automations.select_items(db, spec, NOW))
    assert len(items) == 1
    assert items[0]["include"] is True, items[0]
    assert items[0]["original_price"] == 80.0
    assert [s for s in stmts if "listing_revisions.listing_json AS" in s] == []
