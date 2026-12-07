"""Real PostgreSQL coverage for Auto-Relist cadence wakeups and RLS isolation (#2795)."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from alembic import command

from anteroom.models.automation import (
    MarketplaceRelistRule,
    MarketplaceRelistSchedule,
    RelistScheduleCadence,
)
from anteroom.models.conversation import Conversation
from anteroom.services.hosted_database import SellerDatabaseSession
from test_seller_ownership import migration_config, migration_engine  # noqa: F401


def _due_owners(engine) -> set[str]:
    with engine.begin() as connection:
        return set(connection.scalars(sa.text("SELECT owner_id FROM anteroom_private.due_automation_owners()")))


def test_due_owners_wakes_immediately_for_due_cadence_relist_slot_without_thrashing(migration_engine):  # noqa: F811
    engine = migration_engine
    if engine.dialect.name != "postgresql":
        pytest.skip("due_automation_owners() exists only on the hosted Postgres database")
    config = migration_config(engine)
    command.upgrade(config, "head")

    now = datetime.now(UTC).replace(tzinfo=None)
    due_owner = str(uuid.uuid4())
    future_owner = str(uuid.uuid4())
    already_checked_owner = str(uuid.uuid4())
    disabled_cadence_owner = str(uuid.uuid4())

    with engine.begin() as connection:
        for owner, conv_id, cadence_on, last_run, slot_at in (
            # Rule ran 10m ago (within 30m interval), slot became due 1m ago -> MUST wake!
            (due_owner, "conv-due", True, now - timedelta(minutes=10), now - timedelta(minutes=1)),
            # Rule ran 10m ago, slot is 10m in the future -> must NOT wake.
            (future_owner, "conv-future", True, now - timedelta(minutes=10), now + timedelta(minutes=10)),
            # Slot was due 5m ago, rule already ran 1m ago (e.g. Chrome offline) -> must NOT thrash.
            (already_checked_owner, "conv-checked", True, now - timedelta(minutes=1), now - timedelta(minutes=5)),
            # Cadence disabled, rule ran 10m ago -> must NOT wake via schedule table.
            (disabled_cadence_owner, "conv-off", False, now - timedelta(minutes=10), now - timedelta(minutes=1)),
        ):
            connection.execute(Conversation.__table__.insert().values(
                id=conv_id, user_id=owner, title=f"Item {conv_id}", status="listed",
                created_at=now, updated_at=now,
            ))
            connection.execute(MarketplaceRelistRule.__table__.insert().values(
                id=f"rule-{owner}", user_id=owner, marketplace="poshmark", enabled=True,
                last_run_at=last_run, filters={}, created_at=now, updated_at=now,
            ))
            connection.execute(RelistScheduleCadence.__table__.insert().values(
                id=f"cad-{owner}", user_id=owner, enabled=cadence_on,
                window_start="09:00", window_end="17:00", weekdays=[0, 1, 2, 3, 4, 5, 6],
                timezone="UTC", start_next_day=False, created_at=now, updated_at=now,
            ))
            connection.execute(MarketplaceRelistSchedule.__table__.insert().values(
                id=f"sched-{owner}", user_id=owner, conversation_id=conv_id, marketplace="poshmark",
                listing_id=f"listing-{conv_id}", scheduled_for=slot_at, queue_position=1,
                status="scheduled", created_at=now, updated_at=now,
            ))

    assert _due_owners(engine) == {due_owner}


def test_relist_cadence_and_schedule_tables_are_seller_isolated_under_rls(migration_engine):  # noqa: F811
    engine = migration_engine
    if engine.dialect.name != "postgresql":
        pytest.skip("RLS seller isolation is enforced on PostgreSQL")
    config = migration_config(engine)
    command.upgrade(config, "head")

    alice = str(uuid.uuid4())
    bob = str(uuid.uuid4())
    now = datetime.now(UTC).replace(tzinfo=None)

    with SellerDatabaseSession(bind=engine, user_id=alice) as db:
        db.add(Conversation(id="alice-item", title="Alice Jacket", status="listed"))
        db.flush()
        db.add(RelistScheduleCadence(
            id="alice-cadence", enabled=True, window_start="10:00", window_end="16:00",
            weekdays=[0, 1, 2, 3, 4], timezone="America/Chicago", start_next_day=False,
            created_at=now, updated_at=now,
        ))
        db.add(MarketplaceRelistSchedule(
            id="alice-sched", conversation_id="alice-item", marketplace="poshmark",
            listing_id="posh-1", scheduled_for=now + timedelta(hours=1), queue_position=1,
            status="scheduled", created_at=now, updated_at=now,
        ))
        db.commit()

    with SellerDatabaseSession(bind=engine, user_id=bob) as db:
        assert db.query(RelistScheduleCadence).all() == []
        assert db.query(MarketplaceRelistSchedule).all() == []


def test_concurrent_skip_and_sync_serialize_without_deadlock_or_duplicate(migration_engine):  # noqa: F811
    from concurrent.futures import ThreadPoolExecutor

    from anteroom.models.listing import Listing, ListingRevision
    from anteroom.models.marketplace_listing import MarketplaceListing
    from anteroom.services import auto_relist

    engine = migration_engine
    if engine.dialect.name != "postgresql":
        pytest.skip("Advisory lock serialization is enforced on PostgreSQL")
    config = migration_config(engine)
    command.upgrade(config, "head")

    owner = str(uuid.uuid4())
    now = datetime(2026, 12, 7, 14, 0, 0)  # Monday 08:00 Chicago

    with SellerDatabaseSession(bind=engine, user_id=owner) as db:
        for idx in range(3):
            conv_id = f"pg-conv-{idx}"
            rev_id = f"pg-rev-{idx}"
            db.add(Conversation(id=conv_id, title=f"Item {idx}", status="listed", created_at=now, updated_at=now))
            db.flush()
            db.add(ListingRevision(id=rev_id, conversation_id=conv_id, listing_json={"title": f"Item {idx}", "price": 40.0}, source="seller"))
            db.flush()
            db.add(Listing(conversation_id=conv_id, current_revision_id=rev_id))
            db.add(MarketplaceListing(
                id=f"pg-ml-{idx}", conversation_id=conv_id, marketplace="poshmark", state="published",
                listing_id=f"5f000000000000000000050{idx}",
                listing_url=f"https://poshmark.com/listing/5f000000000000000000050{idx}",
                listed_at=now - timedelta(days=50 - idx), listed_price=40.0,
            ))
        db.add(MarketplaceRelistRule(id="pg-rule", marketplace="poshmark", enabled=True, min_age_days=30, daily_cap=2))
        db.commit()
        auto_relist.save_cadence(
            db, enabled=True, window_start="09:00", window_end="17:00",
            weekdays=[0, 1, 2, 3, 4, 5, 6], timezone="America/Chicago", start_next_day=False, now=now,
        )
        first_schedule_id = auto_relist.list_scheduled_relists(db)[0]["id"]

    def _do_skip():
        with SellerDatabaseSession(bind=engine, user_id=owner) as db:
            return auto_relist.skip_scheduled_relist(db, first_schedule_id, now=now)

    def _do_sync():
        with SellerDatabaseSession(bind=engine, user_id=owner) as db:
            return auto_relist.sync_relist_schedules(db, marketplace="poshmark", now=now, commit=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_do_skip)
        f2 = pool.submit(_do_sync)
        assert f1.result()["ok"] is True
        assert f2.result() >= 0

    with SellerDatabaseSession(bind=engine, user_id=owner) as db:
        remaining = auto_relist.list_scheduled_relists(db)
        assert len(remaining) == 2
        assert all(row["id"] != first_schedule_id for row in remaining)
