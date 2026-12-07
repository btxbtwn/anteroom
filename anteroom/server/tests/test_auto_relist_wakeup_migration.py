"""The hosted automation clock wakes an idle Auto-Relist owner every 30 minutes, not every 5 (#2780)."""
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from alembic import command

from anteroom.models.automation import MarketplaceRelistRule
from anteroom.services.auto_relist import AUTO_RELIST_TICK_INTERVAL
from test_seller_ownership import migration_config, migration_engine  # noqa: F401

BEFORE = "ac6be9b5e355"


def _due_owners(engine) -> set[str]:
    with engine.begin() as connection:
        return set(connection.scalars(sa.text("SELECT owner_id FROM anteroom_private.due_automation_owners()")))


def test_due_owners_wait_the_relist_interval_and_downgrade_restores_five_minutes(migration_engine):  # noqa: F811
    engine = migration_engine
    if engine.dialect.name != "postgresql":
        pytest.skip("due_automation_owners() exists only on the hosted Postgres database")
    config = migration_config(engine)
    command.upgrade(config, "head")
    now = datetime.now(UTC).replace(tzinfo=None)
    ran = {minutes: str(uuid.uuid4()) for minutes in (10, 40)}
    ebay_narrow_due = str(uuid.uuid4())
    ebay_narrow_fresh = str(uuid.uuid4())
    ebay_default_due = str(uuid.uuid4())
    ebay_default_fresh = str(uuid.uuid4())
    ebay_wide_fresh = str(uuid.uuid4())
    with engine.begin() as connection:
        for minutes, owner in ran.items():
            connection.execute(MarketplaceRelistRule.__table__.insert().values(
                id=f"rule-{minutes}", user_id=owner, marketplace="poshmark", enabled=True,
                last_run_at=now - timedelta(minutes=minutes),
            ))
        # eBay with a 5-minute GTC recreate window wakes every 2 minutes so it never skips the window.
        connection.execute(MarketplaceRelistRule.__table__.insert().values(
            id="ebay-narrow-due", user_id=ebay_narrow_due, marketplace="ebay", enabled=True,
            ebay_recreate_before_gtc_minutes=5, last_run_at=now - timedelta(minutes=3),
        ))
        connection.execute(MarketplaceRelistRule.__table__.insert().values(
            id="ebay-narrow-fresh", user_id=ebay_narrow_fresh, marketplace="ebay", enabled=True,
            ebay_recreate_before_gtc_minutes=5, last_run_at=now - timedelta(minutes=1),
        ))
        # eBay with the default 30-minute window wakes every 15 minutes.
        connection.execute(MarketplaceRelistRule.__table__.insert().values(
            id="ebay-default-due", user_id=ebay_default_due, marketplace="ebay", enabled=True,
            ebay_recreate_before_gtc_minutes=30, last_run_at=now - timedelta(minutes=16),
        ))
        connection.execute(MarketplaceRelistRule.__table__.insert().values(
            id="ebay-default-fresh", user_id=ebay_default_fresh, marketplace="ebay", enabled=True,
            ebay_recreate_before_gtc_minutes=30, last_run_at=now - timedelta(minutes=10),
        ))
        # eBay with a 60+ minute window caps at 30 minutes.
        connection.execute(MarketplaceRelistRule.__table__.insert().values(
            id="ebay-wide-fresh", user_id=ebay_wide_fresh, marketplace="ebay", enabled=True,
            ebay_recreate_before_gtc_minutes=60, last_run_at=now - timedelta(minutes=20),
        ))

    expected_upgraded = {ran[40], ebay_narrow_due, ebay_default_due}
    assert AUTO_RELIST_TICK_INTERVAL == timedelta(minutes=30)
    assert _due_owners(engine) == expected_upgraded

    command.downgrade(config, BEFORE)
    assert _due_owners(engine) == {ran[10], ran[40], ebay_default_due, ebay_default_fresh, ebay_wide_fresh}

    command.upgrade(config, "head")
    assert _due_owners(engine) == expected_upgraded
