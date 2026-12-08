from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException, Request
from sqlalchemy import MetaData, Table, create_engine, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from test_seller_ownership import migration_engine  # noqa: F401
from anteroom.models.conversation import Conversation, Message
from anteroom.models.ownership import LOCAL_USER_ID
from anteroom.services import schema_migrations
from anteroom.services.hosted_database import SellerDatabaseSession, get_seller_db
from anteroom.services.seller_sessions import SellerIdentity

ALICE = str(uuid.uuid4())
BOB = str(uuid.uuid4())


@pytest.fixture
def seller_engine(migrated_engine):
    if migrated_engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL enforces hosted row security")
    schema_migrations.ensure_schema(migrated_engine)
    with Session(migrated_engine) as db:
        db.add_all([
            Conversation(id="alice", title="Alice coat", user_id=ALICE),
            Conversation(id="bob", title="Bob coat", user_id=BOB),
            Conversation(id="local", title="Local coat", user_id=LOCAL_USER_ID),
        ])
        db.commit()
        db.add_all([
            Message(id="alice-message", conversation_id="alice", role="user", text="Alice secret", user_id=ALICE),
            Message(id="bob-message", conversation_id="bob", role="user", text="Bob secret", user_id=BOB),
        ])
        db.commit()
    return migrated_engine


def test_hosted_session_rejects_local_owner_and_sqlite():
    engine = create_engine("sqlite://")
    try:
        with pytest.raises(ValueError, match="account owner"):
            SellerDatabaseSession(user_id=LOCAL_USER_ID, bind=engine)
        with pytest.raises(ValueError, match="PostgreSQL"):
            SellerDatabaseSession(user_id=ALICE, bind=engine)
        with pytest.raises(ValueError):
            SellerDatabaseSession(user_id="invalid", bind=engine)
    finally:
        engine.dispose()


def test_request_dependency_requires_verified_identity():
    for state in [{}, {"seller": {"user_id": ALICE}}]:
        with pytest.raises(HTTPException) as error:
            next(get_seller_db(Request({"type": "http", "state": state})))
        assert error.value.status_code == 401


def test_request_dependency_uses_authenticated_account(seller_engine, monkeypatch):
    monkeypatch.setattr("anteroom.database.engine", seller_engine)
    request = Request({"type": "http", "state": {"seller": SellerIdentity(user_id=BOB)}})
    dependency = get_seller_db(request)
    try:
        assert next(dependency).scalars(select(Conversation.id)).all() == ["bob"]
    finally:
        dependency.close()


def test_orm_raw_sql_and_joins_only_see_the_seller(seller_engine):
    for user, item, secret in [(ALICE, "alice", "Alice secret"), (BOB, "bob", "Bob secret")]:
        with SellerDatabaseSession(bind=seller_engine, user_id=user) as db:
            assert db.execute(text("SELECT current_user")).scalar_one() == "anteroom_seller"
            assert db.execute(text("SELECT marketplace FROM category_trees")).all() == []
            assert db.scalars(select(Conversation.id)).all() == [item]
            assert db.execute(text("SELECT id FROM conversations")).scalars().all() == [item]
            assert db.get(Conversation, "bob" if item == "alice" else "alice") is None
            assert db.scalars(select(Message.text).join(Message.conversation)).all() == [secret]
            assert [m.text for m in db.get(Conversation, item).messages] == [secret]


def test_updates_and_deletes_without_filters_cannot_touch_other_sellers(seller_engine):
    with SellerDatabaseSession(bind=seller_engine, user_id=ALICE) as db:
        assert db.execute(text("UPDATE conversations SET title = 'Edited'")).rowcount == 1
        db.commit()
        assert db.execute(text("DELETE FROM messages")).rowcount == 1
        db.commit()
        assert db.execute(text("DELETE FROM conversations WHERE id = 'bob'")).rowcount == 0
        db.commit()
    with Session(seller_engine) as db:
        assert db.get(Conversation, "bob").title == "Bob coat"
        assert db.get(Message, "bob-message").text == "Bob secret"
        assert db.get(Conversation, "local").title == "Local coat"


def test_new_records_get_verified_owner_and_other_owner_is_rejected(seller_engine):
    with SellerDatabaseSession(bind=seller_engine, user_id=ALICE) as db:
        draft = Conversation(id="new", title="New draft")
        db.add(draft)
        db.commit()
        assert draft.user_id == ALICE
        draft.user_id = BOB
        with pytest.raises(ValueError, match="another owner"):
            db.commit()
        db.rollback()
        assert draft.user_id == ALICE


@pytest.mark.parametrize("statement", [
    "INSERT INTO conversations (id, user_id) VALUES ('spoof', :bob)",
    "INSERT INTO conversations (id) VALUES ('local-default')",
    "UPDATE conversations SET user_id = :bob WHERE id = 'alice'",
    "TRUNCATE conversations CASCADE",
    "ALTER TABLE conversations DISABLE ROW LEVEL SECURITY",
    "INSERT INTO category_trees (marketplace) VALUES ('unapproved')",
])
def test_database_rejects_spoofing_and_unsafe_permissions(seller_engine, statement):
    with SellerDatabaseSession(bind=seller_engine, user_id=ALICE) as db:
        with pytest.raises(DBAPIError):
            db.execute(text(statement), {"bob": BOB})
        db.rollback()
        assert db.scalars(select(Conversation.id)).all() == ["alice"]


def test_transaction_and_pool_reuse_do_not_carry_a_seller(seller_engine):
    # A pool of one forces alternating accounts onto the exact same connection.
    engine = create_engine(seller_engine.url, pool_size=1, max_overflow=0)
    try:
        with engine.connect() as connection:
            original_role = connection.execute(text("SELECT current_user")).scalar_one()
        for user, item in [(ALICE, "alice"), (BOB, "bob"), (ALICE, "alice")]:
            with SellerDatabaseSession(bind=engine, user_id=user) as db:
                assert db.scalars(select(Conversation.id)).all() == [item]
                db.commit()
                assert db.scalars(select(Conversation.id)).all() == [item]
                db.rollback()
            with engine.connect() as connection:
                assert connection.execute(text("SELECT current_user")).scalar_one() == original_role
                assert connection.execute(text("SELECT nullif(current_setting('request.jwt.claims', true), '')")).scalar_one() is None
    finally:
        engine.dispose()


def test_failed_savepoint_keeps_the_seller_scope(seller_engine):
    with SellerDatabaseSession(bind=seller_engine, user_id=ALICE) as db:
        with pytest.raises(DBAPIError), db.begin_nested():
            db.execute(text("INSERT INTO conversations (id, user_id) VALUES ('spoof', :bob)"), {"bob": BOB})
        assert db.scalars(select(Conversation.id)).all() == ["alice"]
        db.commit()
        assert db.scalars(select(Conversation.id)).all() == ["alice"]


def test_role_that_owns_tables_is_refused(seller_engine):
    with seller_engine.begin() as connection:
        connection.execute(text("ALTER TABLE conversations OWNER TO anteroom_seller"))
    with SellerDatabaseSession(bind=seller_engine, user_id=ALICE) as db:
        with pytest.raises(RuntimeError, match="bypass seller isolation"):
            db.scalars(select(Conversation.id)).all()


def test_missing_table_protection_is_refused(seller_engine):
    with seller_engine.begin() as connection:
        connection.execute(text("ALTER TABLE messages DISABLE ROW LEVEL SECURITY"))
    with SellerDatabaseSession(bind=seller_engine, user_id=ALICE) as db:
        with pytest.raises(RuntimeError, match="not fully installed"):
            db.scalars(select(Conversation.id)).all()


def test_upgrade_of_existing_owned_records_keeps_owners(migration_engine):  # noqa: F811
    if migration_engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL enforces hosted row security")
    from alembic import command
    from test_seller_ownership import migration_config

    command.upgrade(migration_config(migration_engine), "d8b6f2a19c40")
    # Seed through that revision's own table: the current model names columns
    # later revisions added.
    previous = Table("conversations", MetaData(), autoload_with=migration_engine)
    with migration_engine.begin() as connection:
        connection.execute(previous.insert(), [{"id": "before-alice", "user_id": ALICE}, {"id": "before-bob", "user_id": BOB}])
    schema_migrations.ensure_schema(migration_engine)
    for user, item in [(ALICE, "before-alice"), (BOB, "before-bob")]:
        with SellerDatabaseSession(bind=migration_engine, user_id=user) as db:
            assert db.scalars(select(Conversation.id)).all() == [item]


def test_every_seller_table_has_restrictive_row_security(seller_engine):
    from anteroom.database import Base, load_models

    load_models()
    tables = {table.name for table in Base.metadata.tables.values() if "user_id" in table.c}
    with seller_engine.connect() as connection:
        enabled = set(connection.execute(text("SELECT relname FROM pg_class WHERE relrowsecurity")).scalars())
        restrictive = set(connection.execute(text("SELECT tablename FROM pg_policies WHERE policyname = 'seller_owner' AND permissive = 'RESTRICTIVE'")).scalars())
    assert tables <= enabled
    assert tables <= restrictive


def test_seller_policies_read_the_signed_in_seller_once_per_statement(seller_engine):
    """Unwrapped, the claim is read and parsed as JSON for every row a scan visits."""
    with seller_engine.connect() as connection:
        policies = connection.execute(text(
            "SELECT tablename, policyname, qual, with_check FROM pg_policies "
            "WHERE policyname IN ('seller_owner', 'seller_subscriber')")).all()
    assert policies
    per_row = [(row.tablename, row.policyname) for row in policies
               if any(expression is not None and "current_setting" in expression
                      and "(SELECT" not in expression.upper().replace("( SELECT", "(SELECT")
                      for expression in (row.qual, row.with_check))]
    assert per_row == []
    with seller_engine.begin() as connection:
        connection.execute(text("SELECT set_config('role', 'anteroom_seller', true), "
                                "set_config('request.jwt.claims', :claims, true)"), {"claims": f'{{"sub": "{ALICE}"}}'})
        plan = "\n".join(connection.execute(text("EXPLAIN SELECT id FROM conversations")).scalars())
        assert "InitPlan" in plan, plan
        assert connection.execute(text("SELECT id FROM conversations")).scalars().all() == ["alice"]


def test_missing_claims_deny_all_rows(seller_engine):
    with seller_engine.begin() as connection:
        connection.execute(text("SET LOCAL ROLE anteroom_seller"))
        assert connection.execute(text("SELECT id FROM conversations")).all() == []
        with pytest.raises(DBAPIError):
            connection.execute(text("INSERT INTO conversations (id, user_id) VALUES ('unscoped', :owner)"), {"owner": ALICE})


def test_seller_transaction_scopes_in_one_statement_after_the_connection_is_checked(seller_engine):
    # The hosted API is a network hop from Postgres, so every statement costs a
    # round trip. Scoping each transaction took four, which ran a page's burst of
    # requests past the pool timeout. The safety checks run once per connection.
    from sqlalchemy import event

    engine = create_engine(seller_engine.url, pool_size=1, max_overflow=0)
    statements: list[str] = []
    event.listen(engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
    try:
        for user, item in [(ALICE, "alice"), (BOB, "bob")]:
            statements.clear()
            with SellerDatabaseSession(bind=engine, user_id=user) as db:
                assert db.scalars(select(Conversation.id)).all() == [item]
        assert len(statements) == 2, statements
        with engine.connect() as connection:
            assert connection.execute(text("SELECT current_user")).scalar_one() != "anteroom_seller"
    finally:
        engine.dispose()


def test_unsafe_role_is_refused_on_a_new_connection(seller_engine):
    engine = create_engine(seller_engine.url, pool_size=1, max_overflow=0)
    try:
        with SellerDatabaseSession(bind=engine, user_id=ALICE) as db:
            assert db.scalars(select(Conversation.id)).all() == ["alice"]
        with seller_engine.begin() as connection:
            connection.execute(text("ALTER TABLE messages DISABLE ROW LEVEL SECURITY"))
        engine.dispose()
        with SellerDatabaseSession(bind=engine, user_id=ALICE) as db:
            with pytest.raises(RuntimeError, match="not fully installed"):
                db.scalars(select(Conversation.id)).all()
    finally:
        engine.dispose()


# Shared read-only reference tables that have no user_id column; anteroom_seller
# may only hold SELECT on these, never INSERT/UPDATE/DELETE, and never on operator tables.
ALLOWED_SHARED_READONLY_TABLES: frozenset[str] = frozenset({
    "category_trees",
    "category_tree_nodes",
})

# Global operator-only tables with RLS scoped strictly to anteroom_api (no seller/public access).
ALLOWED_OPERATOR_TABLES: frozenset[str] = frozenset({
    "error_email_state",
    "error_email_groups",
    "error_email_occurrences",
})

# SECURITY DEFINER functions in anteroom_private explicitly permitted for anteroom_seller.
ALLOWED_SELLER_SECURITY_DEFINER_FUNCS: frozenset[str] = frozenset({
    "account_deletion_ready",
    "account_photo_keys",
    "account_write_allowed",
    "delete_account",
    "finish_account_deletion",
    "secret_read",
    "secret_write",
    "seller_email_address",
    "seller_email_budget_used",
    "stage_account_deletion",
})

ALLOWED_PUBLIC_SECURITY_DEFINER_FUNCS: frozenset[str] = frozenset({
    "account_write_allowed",
})


def test_postgres_rls_grants_security_definer_and_policy_completeness(seller_engine):
    """Verify role_table_grants, SECURITY DEFINER execute grants, and non-tautological pg_policies."""
    from anteroom.database import Base, load_models

    load_models()
    seller_owned_tables = {table.name for table in Base.metadata.tables.values() if "user_id" in table.c}

    with seller_engine.connect() as connection:
        # 1. information_schema.role_table_grants: no unexpected non-user_id / operator tables granted.
        grant_rows = connection.execute(text(
            "SELECT table_schema, table_name, privilege_type "
            "FROM information_schema.role_table_grants "
            "WHERE grantee = 'anteroom_seller'"
        )).all()
        assert grant_rows, "Expected anteroom_seller table grants"
        grants_by_table: dict[str, set[str]] = {}
        for schema, table_name, privilege in grant_rows:
            assert schema == "public", f"Unexpected non-public grant to anteroom_seller: {schema}.{table_name}"
            grants_by_table.setdefault(table_name, set()).add(privilege)

        unexpected_tables = sorted(set(grants_by_table) - seller_owned_tables - ALLOWED_SHARED_READONLY_TABLES)
        assert not unexpected_tables, (
            f"Non-seller/operator tables must not be granted to anteroom_seller: {unexpected_tables}"
        )
        for shared_table in ALLOWED_SHARED_READONLY_TABLES:
            privs = grants_by_table.get(shared_table, set())
            assert privs <= {"SELECT"}, f"Shared table {shared_table} has write grants for anteroom_seller: {privs}"

        # 2. pg_proc SECURITY DEFINER execute grants & search_path pinning.
        definer_rows = connection.execute(text(
            "SELECT n.nspname, p.proname, p.proconfig, "
            "       has_function_privilege('anteroom_seller', p.oid, 'EXECUTE') AS seller_exec, "
            "       has_function_privilege('public', p.oid, 'EXECUTE') AS public_exec "
            "FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE p.prosecdef "
            "  AND n.nspname NOT IN ('pg_catalog', 'information_schema')"
        )).all()
        assert definer_rows, "Expected SECURITY DEFINER helper functions"
        seller_exec_funcs = {row.proname for row in definer_rows if row.seller_exec}
        public_exec_funcs = {row.proname for row in definer_rows if row.public_exec}
        assert seller_exec_funcs <= ALLOWED_SELLER_SECURITY_DEFINER_FUNCS, (
            f"Unexpected SECURITY DEFINER execute grants for anteroom_seller: "
            f"{sorted(seller_exec_funcs - ALLOWED_SELLER_SECURITY_DEFINER_FUNCS)}"
        )
        assert public_exec_funcs <= ALLOWED_PUBLIC_SECURITY_DEFINER_FUNCS, (
            f"Unexpected SECURITY DEFINER execute grants for PUBLIC: "
            f"{sorted(public_exec_funcs - ALLOWED_PUBLIC_SECURITY_DEFINER_FUNCS)}"
        )
        missing_search_path = [
            f"{row.nspname}.{row.proname}"
            for row in definer_rows
            if not any(str(item).startswith("search_path=") for item in (row.proconfig or ()))
        ]
        assert not missing_search_path, (
            f"SECURITY DEFINER functions must pin search_path: {missing_search_path}"
        )

        # 3. pg_policies: every restrictive policy must have non-tautological qual and with_check,
        #    and every table with a permissive policy must also carry a restrictive policy
        #    (except shared read-only catalog tables, whose policies must be SELECT-only, and
        #    operator-only tables, whose policies must apply exclusively to anteroom_api).
        policy_rows = connection.execute(text(
            "SELECT tablename, policyname, permissive, cmd, roles::text[] AS roles, qual, with_check "
            "FROM pg_policies WHERE schemaname = 'public'"
        )).all()
        assert policy_rows
        tautologies = {"true", "(true)", "1 = 1", "(1 = 1)"}
        restrictive_tables: set[str] = set()
        permissive_tables: set[str] = set()
        bad_restrictive: list[str] = []
        bad_shared: list[str] = []
        bad_operator: list[str] = []
        for row in policy_rows:
            if row.tablename in ALLOWED_SHARED_READONLY_TABLES:
                if row.cmd != "SELECT":
                    bad_shared.append(f"{row.tablename}.{row.policyname}.cmd={row.cmd!r}")
                continue
            if row.tablename in ALLOWED_OPERATOR_TABLES:
                policy_roles = set(row.roles or ())
                if policy_roles != {"anteroom_api"}:
                    bad_operator.append(f"{row.tablename}.{row.policyname}.roles={sorted(policy_roles)!r}")
                continue
            if row.permissive == "RESTRICTIVE":
                restrictive_tables.add(row.tablename)
                for kind, expr in (("qual", row.qual), ("with_check", row.with_check)):
                    normalized = (expr or "").strip().lower()
                    if not normalized or normalized in tautologies or "user_id" not in normalized or "current_setting" not in normalized:
                        bad_restrictive.append(f"{row.tablename}.{row.policyname}.{kind}={expr!r}")
            else:
                permissive_tables.add(row.tablename)
        assert not bad_shared, f"Shared catalog tables must only allow SELECT policies: {bad_shared}"
        assert not bad_operator, f"Operator tables must only allow anteroom_api RLS policies: {bad_operator}"
        assert not bad_restrictive, f"Restrictive RLS policies must not be tautological or skip user_id/JWT: {bad_restrictive}"
        unguarded_permissive = sorted(permissive_tables - restrictive_tables)
        assert not unguarded_permissive, (
            f"Tables have a PERMISSIVE RLS policy without a RESTRICTIVE guard: {unguarded_permissive}"
        )
