"""The live quantity per marketplace that the inventory table shows."""
from datetime import UTC, datetime

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import MetaData, Table, select

from test_seller_ownership import migration_config, migration_engine  # noqa: F401
from anteroom.database import Base
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.services.seller_overrides import quantity_for


@pytest.mark.parametrize(
    ("marketplace", "listing", "expected"),
    [
        ("ebay", {"quantity": 3}, 3),
        ("ebay", {"quantity": 3, "ebay_specifics": {"variations": {"rows": [
            {"quantity": 2}, {"quantity": 4},
        ]}}}, 6),
        ("poshmark", {"quantity": 3}, 3),
        ("poshmark", {"quantity": 3, "poshmark_specifics": {"multiItem": "false"}}, 1),
        ("poshmark", {"quantity": 3, "poshmark_specifics": {"multiItem": "true", "inventoryRows": [
            {"quantity": 2}, {"quantity": 3},
        ]}}, 5),
        ("poshmark", {"quantity": 3, "poshmark_specifics": {"inventoryRows": [{"quantity": 1}]}}, 1),
        ("mercari", {"quantity": 3}, 1),
        ("depop", {"quantity": 3}, 3),
        ("etsy", {"quantity": 3}, 3),
        ("etsy", {}, 1),
    ],
)
def test_quantity_for_mirrors_each_marketplaces_quantity_rules(marketplace, listing, expected):
    assert quantity_for(listing, marketplace) == expected


def test_upgrade_backfills_live_listings_with_the_quantity_they_were_sent(engine_at_revision):
    engine = engine_at_revision("ca4d82e917f6")
    config = migration_config(engine)
    listing = {
        "title": "Coat", "quantity": 4,
        "ebay_specifics": {"variations": {"rows": [{"quantity": 2}, {"quantity": 1}]}},
        "poshmark_specifics": {"multiItem": "false"},
    }
    now = datetime.now(UTC).replace(tzinfo=None)
    with engine.begin() as connection:
        tables = {name: Table(name, MetaData(), autoload_with=connection)
                  for name in ("conversations", "listing_revisions", "marketplace_listings")}
        connection.execute(tables["conversations"].insert().values(id="item", title="Coat"))
        connection.execute(tables["conversations"].insert().values(id="manual-item", title="Hand-linked coat"))
        connection.execute(tables["listing_revisions"].insert().values(
            id="revision", conversation_id="item", source="test", listing_json=listing))
        rows = [
            ("ebay", "item", "ebay", "published", "revision"),
            ("posh", "item", "poshmark", "published", "revision"),
            ("mercari", "item", "mercari", "published", "revision"),
            ("depop", "item", "depop", "pending_review", "revision"),
            ("etsy", "item", "etsy", "draft", "revision"),
            ("manual", "manual-item", "depop", "published", None),
        ]
        for row_id, conversation_id, marketplace, state, revision_id in rows:
            connection.execute(tables["marketplace_listings"].insert().values(
                id=row_id, conversation_id=conversation_id, marketplace=marketplace, state=state, revision_id=revision_id,
                created_at=now, updated_at=now))
    command.upgrade(config, "head")
    with engine.connect() as connection:
        quantities = dict(connection.execute(select(MarketplaceListing.id, MarketplaceListing.listed_quantity)).all())
        # eBay's variations total 3, Poshmark Single Item is 1, Mercari sells one each,
        # Depop sends General's 4; drafts and hand-linked listings stay unknown.
        assert quantities == {"ebay": 3, "posh": 1, "mercari": 1, "depop": 4, "etsy": None, "manual": None}
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
