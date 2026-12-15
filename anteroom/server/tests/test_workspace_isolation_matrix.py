"""Dynamic multi-seller isolation test matrix across all user_id tables and hosted surfaces (#2552)."""
from __future__ import annotations

import importlib
import re
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy import Table, text
from sqlalchemy.exc import DBAPIError

from anteroom.database import Base, load_models
from anteroom.services.hosted_context import VaultSecretStore
from anteroom.services.hosted_database import SellerDatabaseSession

ALICE = str(uuid.uuid4())
BOB = str(uuid.uuid4())
STRANGER = str(uuid.uuid4())
SELLERS = (ALICE, BOB, STRANGER)


def _assert_insufficient_privilege(exc_info: pytest.ExceptionInfo[DBAPIError]) -> None:
    """Confirm Postgres rejected the write via RLS or privilege check (SQLSTATE 42501), not a data/unique error."""
    orig = exc_info.value.orig
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    assert sqlstate == "42501", f"Expected SQLSTATE 42501 (insufficient_privilege), got {sqlstate!r}: {exc_info.value}"


def _check_constraint_value(table: Table, col_name: str) -> Any | None:
    """Return a value satisfying simple IN (...) or BETWEEN lo AND hi check constraints on col_name."""
    escaped = re.escape(col_name)
    for constraint in table.constraints:
        if not isinstance(constraint, sa.CheckConstraint):
            continue
        sql = str(constraint.sqltext)
        in_match = re.search(rf"\b{escaped}\s+IN\s*\(\s*'([^']+)'", sql, re.IGNORECASE)
        if in_match:
            return in_match.group(1)
        between_match = re.search(
            rf"\b{escaped}\s+BETWEEN\s+(-?\d+)\s+AND\s+(-?\d+)", sql, re.IGNORECASE,
        )
        if between_match:
            return int(between_match.group(1))
    return None


def _column_value(
    table: Table,
    col: Any,
    seller_id: str,
    seller_index: int,
    seeded_pk: dict[tuple[str, str], dict[str, Any]],
) -> Any:
    """Synthesize a valid value for ``col`` satisfying FKs, types, and NOT NULL/UNIQUE constraints."""
    if col.name == "user_id":
        return seller_id

    # Respect foreign keys first so composite (user_id, parent_id) FKs stay within the same seller.
    for fk in col.foreign_keys:
        parent_table = fk.column.table.name
        parent_col = fk.column.name
        parent_row = seeded_pk.get((parent_table, seller_id))
        if parent_row is not None and parent_col in parent_row:
            return parent_row[parent_col]
        if col.nullable:
            return None

    if col.nullable and not col.primary_key:
        return None

    constrained = _check_constraint_value(table, col.name)
    if constrained is not None:
        return constrained

    col_type = col.type
    suffix = f"{seller_index}-{uuid.uuid4().hex[:8]}"
    if isinstance(col_type, sa.Uuid) or col_type.__class__.__name__.lower() == "uuid":
        return str(uuid.uuid4())
    if isinstance(col_type, sa.Boolean):
        return False
    if isinstance(col_type, (sa.Integer, sa.BigInteger, sa.SmallInteger)):
        if col.primary_key and col.autoincrement is not False:
            return None
        return 1 + seller_index
    if isinstance(col_type, (sa.Numeric, sa.Float)):
        return Decimal("10.00") if isinstance(col_type, sa.Numeric) else 10.0
    if isinstance(col_type, sa.DateTime):
        return datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC).replace(tzinfo=None)
    if isinstance(col_type, sa.Date):
        return date(2026, 12, 1)
    if isinstance(col_type, sa.JSON):
        return {}
    if isinstance(col_type, sa.LargeBinary):
        return b"x"
    # String / Text / UUID-as-string
    max_len = getattr(col_type, "length", None)
    if col.name in {"marketplace", "platform"}:
        val = "ebay"
    elif col.name == "currency":
        val = "USD"
    elif col.name == "country":
        val = "US"
    elif col.name == "state":
        val = "active"
    elif col.name == "status":
        val = "active"
    elif col.name == "kind":
        val = "test"
    elif col.name == "role":
        val = "user"
    elif col.name == "mode":
        val = "standard"
    elif col.name == "direction":
        val = "outbound"
    else:
        val = f"{table.name[:8]}-{col.name[:8]}-{suffix}"
    if isinstance(max_len, int) and max_len > 0:
        val = val[:max_len]
    return val


def _insert_row_for_seller(
    conn: sa.Connection,
    table: Table,
    seller_id: str,
    seller_index: int,
    seeded_pk: dict[tuple[str, str], dict[str, Any]],
    generated_cols: set[tuple[str, str]],
) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for col in table.columns:
        if col.computed is not None or (table.name, col.name) in generated_cols:
            continue
        val = _column_value(table, col, seller_id, seller_index, seeded_pk)
        if val is None and col.primary_key and isinstance(col.type, (sa.Integer, sa.BigInteger, sa.SmallInteger)):
            continue
        if val is None and (col.default is not None or col.server_default is not None):
            continue
        values[col.name] = val
    returning_cols = [col for col in table.primary_key.columns]
    stmt = table.insert().values(**values).returning(*returning_cols)
    res = conn.execute(stmt).mappings().one()
    pk_map = dict(res)
    seeded_pk[(table.name, seller_id)] = pk_map
    return {**values, **pk_map}


def test_dynamic_rls_isolation_matrix_across_all_user_id_tables(migrated_engine):
    """Every SellerOwned (user_id) table in Base.metadata must enforce strict 3-seller RLS isolation."""
    if migrated_engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL enforces hosted row security")

    load_models()
    user_tables = [table for table in Base.metadata.sorted_tables if "user_id" in table.c]
    assert len(user_tables) >= 40, f"Expected all SellerOwned tables to load, got {len(user_tables)}"

    # 1. Verify every user_id table has ENABLE ROW LEVEL SECURITY and a RESTRICTIVE policy.
    with migrated_engine.connect() as conn:
        rls_enabled = {
            row.relname: bool(row.relrowsecurity)
            for row in conn.execute(
                text(
                    "SELECT c.relname, c.relrowsecurity "
                    "FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' AND c.relkind = 'r'"
                )
            )
        }
        restrictive_tables = {
            row.tablename
            for row in conn.execute(
                text(
                    "SELECT DISTINCT tablename FROM pg_policies "
                    "WHERE schemaname = 'public' AND permissive = 'RESTRICTIVE'"
                )
            )
        }
        generated_cols = {
            (row.table_name, row.column_name)
            for row in conn.execute(
                text(
                    "SELECT table_name, column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND is_generated = 'ALWAYS'"
                )
            )
        }
        seller_delete_tables = {
            row.table_name
            for row in conn.execute(
                text(
                    "SELECT table_name FROM information_schema.role_table_grants "
                    "WHERE grantee = 'anteroom_seller' AND table_schema = 'public' AND privilege_type = 'DELETE'"
                )
            )
        }
        seller_update_tables = {
            row.table_name
            for row in conn.execute(
                text(
                    "SELECT table_name FROM information_schema.role_table_grants "
                    "WHERE grantee = 'anteroom_seller' AND table_schema = 'public' AND privilege_type = 'UPDATE'"
                )
            )
        }
        for table in user_tables:
            assert rls_enabled.get(table.name) is True, f"Table {table.name} must have ENABLE ROW LEVEL SECURITY"
            assert table.name in restrictive_tables, f"Table {table.name} is missing a RESTRICTIVE RLS policy"

    # 2. Seed one row per seller (ALICE, BOB, STRANGER) into every user_id table in topological order.
    seeded_pk: dict[tuple[str, str], dict[str, Any]] = {}
    seeded_rows: dict[tuple[str, str], dict[str, Any]] = {}
    with migrated_engine.begin() as conn:
        for table in user_tables:
            for idx, seller_id in enumerate(SELLERS):
                seeded_rows[(table.name, seller_id)] = _insert_row_for_seller(
                    conn, table, seller_id, idx, seeded_pk, generated_cols,
                )

    # 3. For each of ALICE, BOB, and STRANGER, verify SELECT isolation and cross-seller INSERT refusal on every table.
    for idx, seller_id in enumerate(SELLERS):
        other_seller = SELLERS[(idx + 1) % len(SELLERS)]
        with SellerDatabaseSession(bind=migrated_engine, user_id=seller_id) as db:
            for table in user_tables:
                seen_owners = {
                    row[0]
                    for row in db.execute(sa.select(table.c.user_id)).all()
                }
                assert seen_owners == {seller_id}, (
                    f"RLS leak on {table.name} for seller {seller_id}: saw owners {seen_owners}"
                )

                # Attempt to spoof an INSERT for another seller -> must be rejected by RLS WITH CHECK.
                spoof_values: dict[str, Any] = {}
                for col in table.columns:
                    if col.computed is not None or (table.name, col.name) in generated_cols:
                        continue
                    if col.name == "user_id":
                        spoof_values[col.name] = other_seller
                        continue
                    val = _column_value(table, col, other_seller, idx + 10, seeded_pk)
                    if val is None and col.primary_key and isinstance(col.type, (sa.Integer, sa.BigInteger, sa.SmallInteger)):
                        continue
                    if val is None and (col.default is not None or col.server_default is not None):
                        continue
                    spoof_values[col.name] = val
                with pytest.raises(DBAPIError) as insert_exc, db.begin_nested():
                    db.execute(table.insert().values(**spoof_values))
                _assert_insufficient_privilege(insert_exc)

                # Attempt to transfer ownership via UPDATE or update another seller's row -> must be blocked.
                with pytest.raises(DBAPIError) as transfer_exc, db.begin_nested():
                    db.execute(table.update().values(user_id=other_seller))
                _assert_insufficient_privilege(transfer_exc)

                if table.name in seller_update_tables:
                    res = db.execute(table.update().where(table.c.user_id == other_seller).values(user_id=seller_id))
                    rowcount = getattr(res, "rowcount", None)
                    assert rowcount == 0, (
                        f"Cross-seller UPDATE matched {rowcount} rows on {table.name} for {seller_id}"
                    )
                else:
                    with pytest.raises(DBAPIError) as upd_exc, db.begin_nested():
                        db.execute(table.update().where(table.c.user_id == other_seller).values(user_id=seller_id))
                    _assert_insufficient_privilege(upd_exc)

    # 4. Verify unfiltered DELETE as ALICE deletes only ALICE's rows across deletable tables (reverse topo order)
    #    and is refused on non-deletable tables (e.g. user_secret_references), leaving BOB and STRANGER untouched.
    with SellerDatabaseSession(bind=migrated_engine, user_id=ALICE) as db:
        for table in reversed(user_tables):
            if table.name in seller_delete_tables:
                db.execute(table.delete())
            else:
                with pytest.raises(DBAPIError) as del_exc, db.begin_nested():
                    db.execute(table.delete())
                _assert_insufficient_privilege(del_exc)
        db.commit()
        # Committing table deletes writes a fresh change-feed row for ALICE via SQLAlchemy hooks;
        # clear ALICE's seller_changes in a follow-up statement to prove DELETE isolation there too.
        for table in user_tables:
            if table.name == "seller_changes" and table.name in seller_delete_tables:
                db.execute(table.delete())
        db.commit()

    with migrated_engine.connect() as conn:
        for table in user_tables:
            remaining_owners = {row[0] for row in conn.execute(sa.select(table.c.user_id)).all()}
            expected = {BOB, STRANGER} if table.name in seller_delete_tables else {ALICE, BOB, STRANGER}
            assert remaining_owners == expected, (
                f"Unfiltered DELETE as ALICE affected wrong sellers on {table.name}: "
                f"remaining={remaining_owners}, expected={expected}"
            )


def test_three_seller_storage_isolation_with_sandbox_sellers(monkeypatch):
    """ANTEROOM_SANDBOX_SELLERS=3 yields 3 distinct sellers whose Storage keys cannot cross."""
    from anteroom import hosted_sandbox

    monkeypatch.setenv("ANTEROOM_SANDBOX_SELLERS", "3")
    try:
        reloaded = importlib.reload(hosted_sandbox)
        assert list(reloaded.ACCOUNTS) == [
            "alice@sandbox.test",
            "bob@sandbox.test",
            "seller3@sandbox.test",
        ]
        local = reloaded.LocalSupabase()
        with TestClient(local.app) as client:
            tokens: dict[str, tuple[str, str]] = {}
            for email in reloaded.ACCOUNTS:
                resp = client.post(
                    "/auth/v1/token?grant_type=password",
                    json={"email": email, "password": "sandbox"},
                )
                assert resp.status_code == 200
                body = resp.json()
                tokens[email] = (body["user"]["id"], body["access_token"])

            # Each seller uploads their own photo key; only that seller can read it.
            for owner_email, (owner_id, owner_token) in tokens.items():
                key = f"{owner_id}/draft-1/photo.jpg"
                payload = f"photo-of-{owner_email}".encode()
                put = client.post(
                    f"/storage/v1/object/anteroom-photos/{key}",
                    content=payload,
                    headers={"Authorization": f"Bearer {owner_token}"},
                )
                assert put.status_code == 200
                own_get = client.get(
                    f"/storage/v1/object/anteroom-photos/{key}",
                    headers={"Authorization": f"Bearer {owner_token}"},
                )
                assert own_get.status_code == 200 and own_get.content == payload
                for other_email, (_other_id, other_token) in tokens.items():
                    if other_email == owner_email:
                        continue
                    denied = client.get(
                        f"/storage/v1/object/anteroom-photos/{key}",
                        headers={"Authorization": f"Bearer {other_token}"},
                    )
                    assert denied.status_code in {401, 403, 404}
                    denied_put = client.post(
                        f"/storage/v1/object/anteroom-photos/{key}",
                        content=b"hijack",
                        headers={"Authorization": f"Bearer {other_token}"},
                    )
                    assert denied_put.status_code in {401, 403, 404}
    finally:
        monkeypatch.delenv("ANTEROOM_SANDBOX_SELLERS", raising=False)
        importlib.reload(hosted_sandbox)


def test_three_seller_realtime_feed_and_device_route_isolation(migrated_engine, monkeypatch):
    """Realtime change feed and device_routes stay strictly isolated across Alice, Bob, and Stranger."""
    if migrated_engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL enforces hosted realtime and device route isolation")

    monkeypatch.setenv("FLY_MACHINE_ID", "machine0")

    # 1. Realtime change feed (seller_changes) reflects only the authenticated seller's own writes.
    from anteroom.models.conversation import Conversation
    from anteroom.services import hosted_read_snapshots

    with SellerDatabaseSession(bind=migrated_engine, user_id=ALICE) as db:
        db.add(Conversation(id="rt-alice-1", title="Alice Realtime Item"))
        db.commit()
        alice_topics, _ = hosted_read_snapshots.seller_changes(db)
        assert any(topic == "listings" for topic, _ in alice_topics), f"Expected listings topic, got {alice_topics!r}"

    for other in (BOB, STRANGER):
        with SellerDatabaseSession(bind=migrated_engine, user_id=other) as db:
            other_changes = hosted_read_snapshots.seller_changes(db)
            assert other_changes == ((), ()), f"Seller {other} saw non-empty change feed: {other_changes!r}"

    # 2. device_routes keys strictly by (owner, device) so Alice, Bob, and Stranger never collide.
    from anteroom.services import device_routes

    device_id = "chrome"
    for idx, seller_id in enumerate(SELLERS):
        machine_id = f"machine{idx}"
        base_url = f"http://127.0.0.1:{4318 + idx}"
        with migrated_engine.begin() as conn:
            res = conn.execute(
                text(
                    "SELECT machine_id, base_url, owned "
                    "FROM anteroom_private.note_device_route(:owner, :device, :machine, :url, 60)"
                ),
                {
                    "owner": seller_id,
                    "device": device_id,
                    "machine": machine_id,
                    "url": base_url,
                },
            ).one()
            assert res.machine_id == machine_id
            assert res.owned is True

    for idx, seller_id in enumerate(SELLERS):
        route = device_routes.lookup(seller_id, device_id, engine=migrated_engine)
        assert route is not None
        assert route.machine_id == f"machine{idx}"
        assert route.base_url == f"http://127.0.0.1:{4318 + idx}"


def test_three_seller_vault_secret_isolation(migrated_engine):
    """Vault secrets under the same logical key stay strictly isolated across Alice, Bob, and Stranger."""
    if migrated_engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL enforces hosted Vault isolation")

    # Minimal Vault stand-in matching Supabase Vault's SQL signatures (no pgcrypto extension required).
    with migrated_engine.begin() as conn:
        conn.execute(text("""
            CREATE SCHEMA IF NOT EXISTS vault;
            CREATE TABLE IF NOT EXISTS vault.secrets (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                name text UNIQUE,
                secret bytea
            );
            CREATE OR REPLACE VIEW vault.decrypted_secrets AS
                SELECT id, name, convert_from(secret, 'UTF8') AS decrypted_secret FROM vault.secrets;
            CREATE OR REPLACE FUNCTION vault.create_secret(value text, name text, description text) RETURNS uuid
                LANGUAGE sql SET search_path='' AS $$
                INSERT INTO vault.secrets(name, secret) VALUES(name, convert_to(value, 'UTF8')) RETURNING id $$;
            CREATE OR REPLACE FUNCTION vault.update_secret(
                identity uuid, value text, new_name text, description text
            ) RETURNS void
                LANGUAGE sql SET search_path='' AS $$
                UPDATE vault.secrets SET secret=convert_to(value, 'UTF8'), name=new_name WHERE id=identity $$;
        """))

    def make_store(owner_id: str) -> VaultSecretStore:
        return VaultSecretStore(lambda: SellerDatabaseSession(user_id=owner_id, bind=migrated_engine), owner_id)

    for idx, seller_id in enumerate(SELLERS):
        make_store(seller_id).set("ebay-oauth", f"secret-for-seller-{idx}")

    for idx, seller_id in enumerate(SELLERS):
        assert make_store(seller_id).get("ebay-oauth") == f"secret-for-seller-{idx}"

    # Deleting Alice's secret leaves Bob's and Stranger's untouched.
    make_store(ALICE).delete("ebay-oauth")
    assert make_store(ALICE).get("ebay-oauth") is None
    assert make_store(BOB).get("ebay-oauth") == "secret-for-seller-1"
    assert make_store(STRANGER).get("ebay-oauth") == "secret-for-seller-2"
