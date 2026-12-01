"""An upgrade removes Depop Cloud credentials and keeps the sign-in audit."""
from datetime import UTC, datetime

from alembic import command
from sqlalchemy import MetaData, Table, select, text

from test_seller_ownership import migration_config, migration_engine  # noqa: F401

SELLER = "11111111-1111-4111-8111-111111111111"
OTHER_SELLER = "44444444-4444-4444-8444-444444444444"
SECRETS = {
    "depop": "22222222-2222-4222-8222-222222222222",
    "poshmark": "33333333-3333-4333-8333-333333333333",
}


def test_upgrade_removes_depop_cloud_sessions_and_their_secrets(migration_engine):  # noqa: F811
    engine = migration_engine
    config = migration_config(engine)
    command.upgrade(config, "5d83c1a9f4e2-1")
    postgres = engine.dialect.name == "postgresql"
    previous = MetaData()
    sessions = Table("cloud_marketplace_sessions", previous, autoload_with=engine)
    journals = Table("cloud_operation_journals", previous, autoload_with=engine)
    references = Table("user_secret_references", previous, autoload_with=engine)
    audit = Table("cloud_session_audit", previous, autoload_with=engine)
    now = datetime.now(UTC)
    with engine.begin() as connection:
        if postgres:
            connection.execute(text("CREATE SCHEMA IF NOT EXISTS vault"))
            connection.execute(text("CREATE TABLE IF NOT EXISTS vault.secrets (id uuid PRIMARY KEY, name text)"))
        for market, secret_id in SECRETS.items():
            slot = f"cloud-session-{market}"
            if postgres:
                connection.execute(
                    text("INSERT INTO vault.secrets (id, name) VALUES (:id, :name)"),
                    {"id": secret_id, "name": f"anteroom:{SELLER}:{slot}"},
                )
            connection.execute(sessions.insert(), {
                "id": f"session-{market}", "user_id": SELLER, "marketplace": market,
                "state": "connected", "updated_at": now,
            })
            connection.execute(journals.insert(), {
                "id": f"journal-{market}", "user_id": SELLER, "marketplace": market,
                "journal_key": f"promotion_{market}", "payload": {"finished": True}, "updated_at": now,
            })
            connection.execute(references.insert(), {
                "id": f"ref-{market}", "user_id": SELLER, "account": slot, "secret_id": secret_id,
            })
            connection.execute(audit.insert(), {
                "id": f"audit-{market}", "user_id": SELLER, "marketplace": market,
                "event": "connect", "created_at": now,
            })
        # A stale reference to a different seller's secret must not delete it.
        connection.execute(references.insert(), {
            "id": "ref-stale", "user_id": OTHER_SELLER, "account": "cloud-session-depop",
            "secret_id": SECRETS["poshmark"],
        })

    command.upgrade(config, "head")
    with engine.connect() as connection:
        assert connection.scalars(select(sessions.c.marketplace)).all() == ["poshmark"]
        assert connection.scalars(select(journals.c.marketplace)).all() == ["poshmark"]
        assert connection.scalars(select(references.c.account)).all() == ["cloud-session-poshmark"]
        assert set(connection.scalars(select(audit.c.marketplace))) == {"depop", "poshmark"}
        if postgres:
            assert connection.scalars(text("SELECT name FROM vault.secrets")).all() == [
                f"anteroom:{SELLER}:cloud-session-poshmark",
            ]
