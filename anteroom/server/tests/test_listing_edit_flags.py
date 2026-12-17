from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import MetaData, Table
from sqlalchemy.orm import Session

from test_hosted_drafts import BOB, cloud, headers  # noqa: F401
from test_seller_ownership import migration_config, migration_engine  # noqa: F401
from test_seller_sessions import jwks, signing_keys  # noqa: F401

from anteroom.main import app
from anteroom.models.conversation import Conversation


def test_flags_round_trip_and_bulk_flagging_keeps_an_existing_reason():
    client = TestClient(app)
    first = client.post("/api/conversations", json={"title": "First pair"}).json()
    second = client.post("/api/conversations", json={"title": "Second pair"}).json()
    url = "/api/conversations/edit-flags"
    assert client.put(url, json={"ids": [first["id"]], "flagged": True, "reason": " Fix photos "}).status_code == 200
    response = client.put(url, json={"ids": [first["id"], second["id"]], "flagged": True})
    assert response.json() == [
        {"id": first["id"], "edit_flag_reason": "Fix photos"},
        {"id": second["id"], "edit_flag_reason": ""},
    ]
    rows = {row["id"]: row for row in client.get("/api/conversations").json()}
    assert rows[first["id"]]["edit_flag_reason"] == "Fix photos"
    assert rows[first["id"]]["updated_at"] == first["updated_at"]
    assert rows[second["id"]]["edit_flag_reason"] == ""
    assert client.put(url, json={"ids": [first["id"], second["id"]], "flagged": False}).status_code == 200
    assert client.get(f"/api/conversations/{first['id']}").json()["edit_flag_reason"] is None


def test_hosted_flags_only_update_the_authenticated_sellers_items(cloud, signing_keys):  # noqa: F811
    client, _ = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    alice_id = client.post("/api/conversations", headers=alice, json={"title": "Alice’s jeans"}).json()["id"]
    bob_id = client.post("/api/conversations", headers=bob, json={"title": "Bob’s jeans"}).json()["id"]
    assert client.get("/api/conversations", headers=alice).json()[0]["edit_flag_reason"] is None
    response = client.put("/api/conversations/edit-flags", headers=alice,
                          json={"ids": [alice_id, bob_id], "flagged": True, "reason": "Check SKU"})
    assert response.status_code == 200, response.text
    assert response.json() == [{"id": alice_id, "edit_flag_reason": "Check SKU"}]
    assert client.get("/api/conversations", headers=alice).json()[0]["edit_flag_reason"] == "Check SKU"
    assert client.get(f"/api/conversations/{bob_id}", headers=bob).json()["edit_flag_reason"] is None


def test_previous_release_listings_upgrade_without_a_flag(migration_engine):  # noqa: F811
    config = migration_config(migration_engine)
    command.upgrade(config, "d9e2b7c4a1f3")
    conversations = Table("conversations", MetaData(), autoload_with=migration_engine)
    with migration_engine.begin() as connection:
        connection.execute(conversations.insert(), {"id": "legacy", "title": "Older listing", "status": "draft"})
    command.upgrade(config, "head")
    with Session(migration_engine) as db:
        listing = db.get(Conversation, "legacy")
        assert listing is not None and listing.edit_flag_reason is None
