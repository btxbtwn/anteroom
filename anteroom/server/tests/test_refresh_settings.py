import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import MetaData, Table, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from anteroom.database import get_db
from anteroom.models import automation
from anteroom.models.conversation import Conversation, utcnow
from anteroom.routes import automations, hosted_automations
from anteroom.services import auto_relist, schema_migrations


def test_existing_enabled_rules_upgrade_with_refresh_off(engine_at_revision):
    engine = engine_at_revision("a2f6c9d4e812")
    with engine.begin() as conn:
        rules = Table("marketplace_relist_rules", MetaData(), autoload_with=conn)
        cadence = Table("relist_schedule_cadences", MetaData(), autoload_with=conn)
        timestamps = dict(created_at=utcnow(), updated_at=utcnow())
        conn.execute(rules.insert().values(
            id="rule", marketplace="mercari", enabled=True, daily_cap=3, filters={},
            price_floor=20, price_adjust_mode="amount", price_adjust_value=2, **timestamps,
        ))
        conn.execute(cadence.insert().values(id="cadence", enabled=False, weekdays=[1], **timestamps))

    schema_migrations.ensure_schema(engine)
    with Session(engine) as db:
        rule = db.query(automation.MarketplaceRelistRule).one()
        assert rule.enabled and not rule.refresh_enabled
        assert rule.daily_cap == 3 and rule.replace_locked_copy
        assert rule.max_refresh_cycles == rule.max_regenerations_per_day == 1
        assert db.query(automation.RelistScheduleCadence).one().preparation_daily_cap == 10


def test_refresh_storage(migrated_engine):
    assert "listing_refreshes" in inspect(migrated_engine).get_table_names()
    with Session(migrated_engine) as db:
        first, second = Conversation(title="First"), Conversation(title="Second")
        db.add_all([first, second])
        db.flush()
        refresh = automation.ListingRefresh(
            conversation_id=first.id, source_revision_id="rev", input_fingerprint="hash", status="pending",
        )
        db.add(refresh)
        db.flush()
        assert refresh.attempts == 0
        db.add(automation.MarketplaceRefresh(
            conversation_id=second.id, refresh_id=refresh.id, marketplace="mercari",
            listing_id="listing", source_revision_id="rev", status="pending",
        ))
        with pytest.raises(IntegrityError):
            db.commit()


def test_refresh_defaults(migrated_engine):
    with Session(migrated_engine) as db:
        for rule in auto_relist.list_rules(db):
            assert rule["refresh_enabled"] is False
            assert rule["replace_locked_copy"] is True
            assert rule["max_refresh_cycles"] == rule["max_regenerations_per_day"] == 1
        assert auto_relist.get_cadence(db)["preparation_daily_cap"] == 10


@pytest.mark.parametrize("router", [automations.router, hosted_automations.router])
def test_refresh_api(migrated_engine, router):
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    path = "/api/automations/auto-relist"
    with Session(migrated_engine) as db:
        app.dependency_overrides[get_db] = lambda: db
        rule = dict(enabled=True, confirm=True, price_floor=10, price_adjust_mode="amount",
                    price_adjust_value=2, daily_cap=2, refresh_enabled=True, replace_locked_copy=False,
                    max_refresh_cycles=3, max_regenerations_per_day=2)
        for override in (
            {"enabled": False}, {"confirm": False}, {"confirm": "true"}, {"refresh_enabled": 1},
            {"price_floor": 0}, {"price_floor": None}, {"price_adjust_mode": None},
            {"max_refresh_cycles": 4}, {"max_refresh_cycles": 0}, {"max_regenerations_per_day": 3},
            {"max_regenerations_per_day": 0},
        ):
            response = client.put(path + "/mercari", json=rule | override)
            assert response.status_code in (400, 422), response.text
        saved = client.put(path + "/mercari", json=rule)
        assert saved.status_code == 200, saved.text
        assert all(saved.json()[key] == value for key, value in rule.items() if key != "confirm")
        db.add(Conversation(id="coat", title="Coat"))
        db.flush()
        db.add(automation.ListingRefresh(
            id="source", conversation_id="coat", source_revision_id="rev", input_fingerprint="hash", status="ready",
        ))
        db.flush()
        db.add(automation.MarketplaceRefresh(
            id="item", conversation_id="coat", refresh_id="source", marketplace="mercari",
            listing_id="listing", source_revision_id="rev", status="review_needed", reason="cycle_cap_reached",
        ))
        db.commit()
        assert client.get(path + "/refreshes").json()["items"][0]["id"] == "item"
        extra = path + "/refreshes/item/extra-cycle"
        assert client.post(extra, json={"confirm": "true"}).status_code == 422
        assert client.post(extra, json={"confirm": False}).status_code == 409
        assert client.post(extra, json={"confirm": True}).json() == {"ok": True}
        assert client.post(extra, json={"confirm": True}).status_code == 409
        assert db.query(automation.MarketplaceRefresh).one().extra_cycles == 1
        assert not client.put(path + "/mercari", json={"enabled": True, "confirm": True}).json()["refresh_enabled"]

        cadence = dict(enabled=False, window_start="09:00", window_end="17:00", weekdays=[1], timezone="UTC")
        assert client.put(path + "/cadence", json=cadence | {"preparation_daily_cap": 0}).status_code == 422
        result = client.put(path + "/cadence", json=cadence | {"preparation_daily_cap": 7})
        assert result.json()["preparation_daily_cap"] == 7
        assert client.put(path + "/cadence", json=cadence).json()["preparation_daily_cap"] == 7
        assert client.get(path + "/cadence").json()["preparation_daily_cap"] == 7
