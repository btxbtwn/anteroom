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
    with engine.begin() as connection:
        for minutes, owner in ran.items():
            connection.execute(MarketplaceRelistRule.__table__.insert().values(
                id=f"rule-{minutes}", user_id=owner, marketplace="poshmark", enabled=True,
                last_run_at=now - timedelta(minutes=minutes),
            ))

    assert AUTO_RELIST_TICK_INTERVAL == timedelta(minutes=30)
    assert _due_owners(engine) == {ran[40]}

    command.downgrade(config, BEFORE)
    assert _due_owners(engine) == {ran[10], ran[40]}

    command.upgrade(config, "head")
    assert _due_owners(engine) == {ran[40]}
