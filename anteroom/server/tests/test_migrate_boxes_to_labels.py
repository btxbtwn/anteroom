"""Tests for migrating bought SourceBoxes into label-linked inventory expenses (#2681)."""
from __future__ import annotations

from datetime import date, datetime
import json

from alembic import command
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from test_hosted_drafts import cloud  # noqa: F401
from test_seller_ownership import migration_config, migration_engine  # noqa: F401
from test_seller_sessions import jwks, signing_keys  # noqa: F401
from anteroom.models.business_expense import BusinessExpense
from anteroom.models.ownership import LOCAL_USER_ID
from anteroom.models.sourcing import SourceBox
from anteroom.services import inventory_analytics, label_costs, profit_and_loss, schema_migrations

PREVIOUS = "b8e3f5a1c2d4"
REVISION = "c9d4e2a8f1b0"
SELLER_A = "11111111-1111-1111-1111-111111111111"
SELLER_B = "22222222-2222-2222-2222-222222222222"


def test_source_boxes_migrate_to_label_expenses_and_conversation_labels(migration_engine):  # noqa: F811
    config = schema_migrations.alembic_config(migration_engine.url.render_as_string(hide_password=False))
    command.upgrade(config, PREVIOUS)

    with Session(migration_engine) as db:
        # Pre-existing inventory expense with label "Thrift Vintage Fashion · Denim Lot" for Seller B
        # must not be silently merged with Seller B's legacy box of the same name.
        db.add(BusinessExpense(
            id="exp-existing-b",
            user_id=SELLER_B,
            incurred_date=date(2026, 2, 1),
            amount_cents=2500,
            currency="USD",
            category="inventory_purchases",
            vendor="TVF",
            description="Existing expense",
            notes="",
            accounting_type="inventory_purchase",
            import_source="manual",
            label="Thrift Vintage Fashion · Denim Lot",
        ))
        # Seller A: regular box with price + shipping, plus colliding second box name, plus zero-cost box
        db.add_all([
            SourceBox(
                id="box-a1",
                user_id=SELLER_A,
                store="raghouse",
                title="Vintage Tees, Fall",
                url="https://example.com/box-a1",
                price=80.0,
                shipping=20.0,
                pieces=5,
                unsellable=1,
                bought_at=datetime(2026, 3, 10, 14, 0, 0),
            ),
            SourceBox(
                id="box-a2",
                user_id=SELLER_A,
                store="raghouse",
                title="Vintage Tees, Fall",
                price=45.50,
                shipping=4.50,
                bought_at=datetime(2026, 4, 2, 9, 0, 0),
            ),
            SourceBox(
                id="box-a-free",
                user_id=SELLER_A,
                store="Friend",
                title="Freebies",
                price=0.0,
                shipping=0.0,
                bought_at=datetime(2026, 4, 5, 9, 0, 0),
            ),
            # Seller A: box whose generated name collides with a label already
            # worn by an unrelated unboxed listing (must disambiguate so the
            # unrelated item is never pulled into the migrated COG pool)
            SourceBox(
                id="box-a-conflict",
                user_id=SELLER_A,
                store="raghouse",
                title="Unrelated Tag",
                price=40.0,
                shipping=0.0,
                bought_at=datetime(2026, 4, 8, 9, 0, 0),
            ),
            # Seller B: same title as Seller A to verify per-seller isolation
            SourceBox(
                id="box-b1",
                user_id=SELLER_B,
                store="tvf",
                title="Denim Lot",
                price=60.0,
                shipping=0.0,
                bought_at=datetime(2026, 3, 12, 12, 0, 0),
            ),
        ])
        db.flush()

        # Seed the historical schema without columns introduced by later migrations.
        conversations = sa.Table("conversations", sa.MetaData(), autoload_with=db.connection())
        created_at = datetime(2026, 3, 1, 12, 0, 0)
        db.execute(conversations.insert().values(status="draft", created_at=created_at, updated_at=created_at), [
            # Two listings in box-a1: one with existing labels + notes, one already wearing the label case-insensitively
            dict(
                id="conv-a1",
                user_id=SELLER_A,
                title="Tee 1",
                notes=json.dumps({"sellerNotes": "Clean fade", "vendooLabels": "Bin 4"}),
                box_id="box-a1",
            ),
            dict(
                id="conv-a2",
                user_id=SELLER_A,
                title="Tee 2",
                notes=json.dumps({"vendooLabels": "raghouse · vintage tees fall, Ready"}),
                box_id="box-a1",
            ),
            # Listing in colliding second box
            dict(
                id="conv-a3",
                user_id=SELLER_A,
                title="Tee 3",
                notes="Plain text note",
                box_id="box-a2",
            ),
            # Listing in free box
            dict(
                id="conv-a4",
                user_id=SELLER_A,
                title="Free Tee",
                notes="",
                box_id="box-a-free",
            ),
            # Unrelated unboxed listing already wearing "Raghouse · Unrelated Tag"
            dict(
                id="conv-a-unrelated",
                user_id=SELLER_A,
                title="Unrelated Tee",
                notes=json.dumps({"vendooLabels": "Raghouse · Unrelated Tag"}),
                box_id=None,
            ),
            # Listing inside box-a-conflict
            dict(
                id="conv-a-conflict",
                user_id=SELLER_A,
                title="Box Conflict Tee",
                notes="",
                box_id="box-a-conflict",
            ),
            # Seller B listing
            dict(
                id="conv-b1",
                user_id=SELLER_B,
                title="Jeans",
                notes="",
                box_id="box-b1",
            ),
        ])
        db.commit()

    command.upgrade(config, REVISION)

    with Session(migration_engine) as db:
        # All source_boxes rows cleared and all box_id pointers nulled
        assert db.query(SourceBox).count() == 0
        conversations = sa.Table("conversations", sa.MetaData(), autoload_with=db.connection())
        assert db.scalar(sa.select(sa.func.count()).select_from(conversations).where(
            conversations.c.box_id.is_not(None),
        )) == 0

        expenses = {
            row.import_key: row
            for row in db.query(BusinessExpense).all()
            if row.import_key is not None
        }
        # Free ($0) box does not create a zero-cent expense
        assert set(expenses.keys()) == {"box:box-a1", "box:box-a2", "box:box-a-conflict", "box:box-b1"}

        exp_a1 = expenses["box:box-a1"]
        assert exp_a1.user_id == SELLER_A
        assert exp_a1.category == "inventory_purchases"
        assert exp_a1.accounting_type == "inventory_purchase"
        assert exp_a1.amount_cents == 10000
        assert exp_a1.currency == "USD"
        assert exp_a1.incurred_date == date(2026, 3, 10)
        assert exp_a1.vendor == "Raghouse"
        assert exp_a1.description == "Vintage Tees, Fall"
        assert exp_a1.label == "Raghouse · Vintage Tees Fall"
        assert "," not in (exp_a1.label or "")
        assert "5 pieces" in exp_a1.notes
        assert "1 unsellable" in exp_a1.notes
        assert "https://example.com/box-a1" in exp_a1.notes

        exp_a2 = expenses["box:box-a2"]
        assert exp_a2.amount_cents == 5000
        assert exp_a2.incurred_date == date(2026, 4, 2)
        assert exp_a2.label == "Raghouse · Vintage Tees Fall (2026-04-02)"

        exp_conflict = expenses["box:box-a-conflict"]
        assert exp_conflict.amount_cents == 4000
        # Disambiguated from the unrelated conversation wearing "Raghouse · Unrelated Tag"
        assert exp_conflict.label == "Raghouse · Unrelated Tag (2026-04-08)"

        exp_b1 = expenses["box:box-b1"]
        assert exp_b1.user_id == SELLER_B
        assert exp_b1.vendor == "Thrift Vintage Fashion"
        # Disambiguated from Seller B's pre-existing expense label so COG pools never silently merge
        assert exp_b1.label == "Thrift Vintage Fashion · Denim Lot (2026-03-12)"
        assert exp_b1.amount_cents == 6000

        # Conversation notes preserved and labels appended without duplicates
        notes_by_id = dict(db.execute(sa.select(conversations.c.id, conversations.c.notes)).tuples().all())
        c1_notes = json.loads(notes_by_id["conv-a1"] or "{}")
        assert c1_notes["sellerNotes"] == "Clean fade"
        assert c1_notes["vendooLabels"] == "Bin 4, Raghouse · Vintage Tees Fall"

        c2_notes = json.loads(notes_by_id["conv-a2"] or "{}")
        assert c2_notes["vendooLabels"] == "raghouse · vintage tees fall, Ready"

        c3_notes = json.loads(notes_by_id["conv-a3"] or "{}")
        assert c3_notes["sellerNotes"] == "Plain text note"
        assert c3_notes["vendooLabels"] == "Raghouse · Vintage Tees Fall (2026-04-02)"

        c4_notes = json.loads(notes_by_id["conv-a4"] or "{}")
        assert c4_notes["vendooLabels"] == "Friend · Freebies"

        c_unrelated_notes = json.loads(notes_by_id["conv-a-unrelated"] or "{}")
        assert c_unrelated_notes["vendooLabels"] == "Raghouse · Unrelated Tag"

        c_conflict_notes = json.loads(notes_by_id["conv-a-conflict"] or "{}")
        assert c_conflict_notes["vendooLabels"] == "Raghouse · Unrelated Tag (2026-04-08)"

        cb_notes = json.loads(notes_by_id["conv-b1"] or "{}")
        assert cb_notes["vendooLabels"] == "Thrift Vintage Fashion · Denim Lot (2026-03-12)"


def test_migration_blocks_legacy_source_box_writes_from_seller_role(migration_engine):  # noqa: F811
    if migration_engine.dialect.name != "postgresql":
        pytest.skip("Hosted seller role privileges require PostgreSQL")
    from anteroom.services.hosted_database import SellerDatabaseSession

    config = schema_migrations.alembic_config(migration_engine.url.render_as_string(hide_password=False))
    command.upgrade(config, "head")

    with SellerDatabaseSession(user_id=SELLER_A, bind=migration_engine) as db:
        # SELECT and DELETE stay permitted for legacy reads and account deletion.
        assert db.execute(sa.text("SELECT id FROM source_boxes")).all() == []
        assert db.execute(sa.text("DELETE FROM source_boxes WHERE user_id = :owner"), {"owner": SELLER_A}).rowcount == 0
        # INSERT and UPDATE are revoked so an overlapping previous release cannot
        # create unmigrated boxes after the one-shot migration commits.
        with pytest.raises(DBAPIError, match="permission denied"):
            db.execute(
                sa.text("INSERT INTO source_boxes (id, user_id, store, title) VALUES ('late', :owner, 'raghouse', 'Late')"),
                {"owner": SELLER_A},
            )
        db.rollback()
        with pytest.raises(DBAPIError, match="permission denied"):
            db.execute(
                sa.text("UPDATE source_boxes SET title = 'Edited' WHERE user_id = :owner"),
                {"owner": SELLER_A},
            )
        db.rollback()

    # Downgrade restores INSERT/UPDATE privileges cleanly.
    command.downgrade(config, PREVIOUS)
    with migration_engine.begin() as connection:
        connection.execute(sa.text("SET LOCAL ROLE anteroom_seller"))
        connection.execute(
            sa.text("SELECT set_config('request.jwt.claims', :claims, true)"),
            {"claims": json.dumps({"sub": SELLER_A})},
        )
        connection.execute(
            sa.text(
                "INSERT INTO source_boxes (id, user_id, store, title, price, shipping, bought_at) "
                "VALUES ('restored', :owner, 'raghouse', 'Restored', 0, 0, CURRENT_TIMESTAMP)"
            ),
            {"owner": SELLER_A},
        )
        assert connection.execute(sa.text("SELECT id FROM source_boxes WHERE id = 'restored'")).scalar() == "restored"


def test_migrated_box_feeds_label_cog_and_cash_pnl_without_double_counting(tmp_path):
    url = f"sqlite:///{tmp_path / 'migrate_boxes.db'}"
    config = schema_migrations.alembic_config(url)
    command.upgrade(config, PREVIOUS)
    engine = sa.create_engine(url)
    try:
        with Session(engine) as db:
            db.add(SourceBox(
                id="box-1",
                store="raghouse",
                title="Spring Jackets",
                price=90.0,
                shipping=10.0,
                pieces=2,
                bought_at=datetime(2026, 3, 15, 12, 0, 0),
            ))
            db.flush()
            conversations = sa.Table("conversations", sa.MetaData(), autoload_with=db.connection())
            created_at = datetime(2026, 3, 15, 12, 0, 0)
            for idx in (1, 2):
                conversation_id = f"c-{idx}"
                title = f"Jacket {idx}"
                db.execute(conversations.insert().values(
                    id=conversation_id,
                    user_id=LOCAL_USER_ID,
                    title=title,
                    status="active",
                    notes="",
                    box_id="box-1",
                    created_at=created_at,
                    updated_at=created_at,
                ))
                rev_id = f"rev-{idx}"
                db.execute(
                    sa.text(
                        "INSERT INTO listing_revisions "
                        "(id, conversation_id, listing_json, source, created_at, user_id) "
                        "VALUES (:id, :cid, :payload, 'test', :created_at, :uid)"
                    ),
                    {
                        "id": rev_id,
                        "cid": conversation_id,
                        "payload": json.dumps({"title": title, "price": 80}),
                        "created_at": datetime(2026, 3, 15, 12, 0, 0),
                        "uid": "00000000-0000-0000-0000-000000000000",
                    },
                )
                # Insert the old-schema row without current model columns added later.
                db.execute(
                    sa.text(
                        "INSERT INTO listings (conversation_id, current_revision_id, user_id) "
                        "VALUES (:cid, :rid, :uid)"
                    ),
                    {"cid": conversation_id, "rid": rev_id, "uid": "00000000-0000-0000-0000-000000000000"},
                )
                db.execute(
                    sa.text(
                        "INSERT INTO marketplace_listings "
                        "(id, conversation_id, marketplace, state, listing_id, revision_id, listed_price, "
                        "created_at, updated_at, user_id) "
                        "VALUES (:id, :cid, 'ebay', 'published', :lid, :rid, 80, :now, :now, :uid)"
                    ),
                    {
                        "id": f"ml-{idx}",
                        "cid": conversation_id,
                        "lid": f"eb-{idx}",
                        "rid": rev_id,
                        "now": datetime(2026, 3, 15, 12, 0, 0),
                        "uid": "00000000-0000-0000-0000-000000000000",
                    },
                )
            db.commit()

        command.upgrade(config, "head")

        with Session(engine) as db:
            # Label expense pool automatically calculates $50/item ($100 / 2 items)
            snapshot = label_costs.load_label_cost_snapshot(db)
            assert snapshot.unit_cost_for_item("c-1", "USD") == 50.0
            assert snapshot.unit_cost_for_item("c-2", "USD") == 50.0

            # Inventory analytics resolves $50 cost from the migrated label expense pool
            rows = {row.conversation_id: row for row in inventory_analytics.load_rows(db)}
            assert rows["c-1"].cost == 50.0
            assert rows["c-2"].cost == 50.0

            # Cash P&L counts the $100 purchase exactly once (no SourceBox double-count)
            reports = profit_and_loss.report(db, date(2026, 1, 1), date(2026, 6, 30), "cash")
            assert len(reports) == 1
            lines = {line.label: line.amount_cents for line in reports[0].lines}
            assert lines["Inventory Purchases"] == 10000
    finally:
        engine.dispose()


def test_hosted_conversations_tolerate_legacy_box_id_during_transition_window(cloud, signing_keys):  # noqa: F811
    from test_hosted_drafts import headers

    client, _engine = cloud
    alice = headers(signing_keys)
    created = client.post("/api/conversations", headers=alice, json={"title": "Coat", "box_id": "legacy-box-1"})
    assert created.status_code == 200, created.text
    payload = created.json()
    assert "box_id" not in payload
    conv_id = payload["id"]

    updated = client.patch(f"/api/conversations/{conv_id}", headers=alice, json={"title": "Winter Coat", "box_id": None})
    assert updated.status_code == 200, updated.text
    assert updated.json()["title"] == "Winter Coat"
    assert "box_id" not in updated.json()
