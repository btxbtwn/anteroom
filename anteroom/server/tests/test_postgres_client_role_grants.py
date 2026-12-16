"""Supabase client roles must not hold direct grants on hosted application tables (#2520)."""
from __future__ import annotations

import pytest
from sqlalchemy import text

from test_seller_ownership import migration_engine  # noqa: F401
from anteroom.database import Base, load_models
from anteroom.services import schema_migrations

PREVIOUS_GRANT_REVISION = "e5b8c3d1f2a7"
CLIENT_ROLES = ("anon", "authenticated")
FORBIDDEN_TABLE_PRIVILEGES = (
    "SELECT",
    "INSERT",
    "UPDATE",
    "DELETE",
    "TRUNCATE",
    "REFERENCES",
    "TRIGGER",
)
FORBIDDEN_SEQUENCE_PRIVILEGES = ("USAGE", "SELECT", "UPDATE")
REALTIME_TABLE = "seller_changes"


def _ensure_client_roles(engine) -> None:
    with engine.begin() as connection:
        for role in CLIENT_ROLES:
            connection.execute(text(
                f"DO $$ BEGIN CREATE ROLE {role} NOLOGIN; "
                "EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL; END $$"
            ))


def _grant_broad_existing_privileges(engine) -> None:
    with engine.begin() as connection:
        tables = connection.execute(text("""
            SELECT c.relname
            FROM pg_class AS c
            JOIN pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
        """)).scalars().all()
        sequences = connection.execute(text("""
            SELECT c.relname
            FROM pg_class AS c
            JOIN pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind = 'S'
        """)).scalars().all()
        for table in tables:
            connection.execute(text(
                f'GRANT ALL PRIVILEGES ON TABLE public."{table}" TO PUBLIC, anon, authenticated'
            ))
        for sequence in sequences:
            connection.execute(text(
                f'GRANT ALL PRIVILEGES ON SEQUENCE public."{sequence}" TO PUBLIC, anon, authenticated'
            ))


def _grant_broad_default_privileges(engine) -> None:
    with engine.begin() as connection:
        connection.execute(text(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO PUBLIC, anon, authenticated"
        ))
        connection.execute(text(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO PUBLIC, anon, authenticated"
        ))


def _clear_default_privileges(engine) -> None:
    with engine.begin() as connection:
        connection.execute(text(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM PUBLIC, anon, authenticated"
        ))
        connection.execute(text(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM PUBLIC, anon, authenticated"
        ))


def _public_tables(connection) -> set[str]:
    return set(connection.execute(text("""
        SELECT c.relname
        FROM pg_class AS c
        JOIN pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
    """)).scalars().all())


def _public_sequences(connection) -> set[str]:
    return set(connection.execute(text("""
        SELECT c.relname
        FROM pg_class AS c
        JOIN pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind = 'S'
    """)).scalars().all())


def _qualified(name: str) -> str:
    return 'public."' + name.replace('"', '""') + '"'


def _table_privilege(connection, role: str, table: str, privilege: str) -> bool:
    return bool(connection.scalar(
        text("SELECT has_table_privilege(CAST(:role AS text), CAST(:object AS text), CAST(:privilege AS text))"),
        {"role": role, "object": _qualified(table), "privilege": privilege},
    ))


def _sequence_privilege(connection, role: str, sequence: str, privilege: str) -> bool:
    return bool(connection.scalar(
        text("SELECT has_sequence_privilege(CAST(:role AS text), CAST(:object AS text), CAST(:privilege AS text))"),
        {"role": role, "object": _qualified(sequence), "privilege": privilege},
    ))


def _assert_no_client_grants(engine, *, realtime_read: bool) -> None:
    load_models()
    expected = {table.name for table in Base.metadata.tables.values()} | {"alembic_version"}
    with engine.connect() as connection:
        tables = _public_tables(connection)
        sequences = _public_sequences(connection)
        assert expected <= tables, f"Migrations did not create expected public tables: {sorted(expected - tables)}"
        for role in (*CLIENT_ROLES, "public"):
            for table in sorted(tables):
                for privilege in FORBIDDEN_TABLE_PRIVILEGES:
                    if (
                        role == "authenticated"
                        and table == REALTIME_TABLE
                        and privilege == "SELECT"
                    ):
                        continue
                    assert not _table_privilege(connection, role, table, privilege), (
                        f"{role} still holds {privilege} on public.{table}"
                    )
            for sequence in sorted(sequences):
                for privilege in FORBIDDEN_SEQUENCE_PRIVILEGES:
                    assert not _sequence_privilege(connection, role, sequence, privilege), (
                        f"{role} still holds {privilege} on public.{sequence}"
                    )
        if realtime_read:
            assert _table_privilege(connection, "authenticated", REALTIME_TABLE, "SELECT")
        # New tables created after the migration must not inherit broad
        # client-role defaults in public.
        connection.execute(text("CREATE TABLE public.client_grant_probe (id serial primary key)"))
        try:
            for role in (*CLIENT_ROLES, "public"):
                assert not _table_privilege(connection, role, "client_grant_probe", "SELECT")
                assert not _table_privilege(connection, role, "client_grant_probe", "TRUNCATE")
                assert not _sequence_privilege(connection, role, "client_grant_probe_id_seq", "USAGE")
        finally:
            connection.execute(text("DROP TABLE public.client_grant_probe"))
            connection.commit()


def test_fresh_database_revokes_supabase_client_grants(migration_engine):  # noqa: F811
    engine = migration_engine
    if engine.dialect.name != "postgresql":
        pytest.skip("Postgres role privileges")
    _ensure_client_roles(engine)
    try:
        _grant_broad_default_privileges(engine)
        assert schema_migrations.ensure_schema(engine) == schema_migrations.head_revision()
        _assert_no_client_grants(engine, realtime_read=True)
    finally:
        _clear_default_privileges(engine)


def test_upgrade_revokes_existing_and_inherited_client_grants(engine_at_revision):
    engine = engine_at_revision(PREVIOUS_GRANT_REVISION)
    if engine.dialect.name != "postgresql":
        pytest.skip("Postgres role privileges")
    _ensure_client_roles(engine)
    try:
        _grant_broad_existing_privileges(engine)
        _grant_broad_default_privileges(engine)
        with engine.connect() as connection:
            assert "bundle_components" in _public_tables(connection)
            assert _table_privilege(connection, "anon", "conversations", "TRUNCATE")
            assert _table_privilege(connection, "anon", "bundle_components", "TRUNCATE")
            assert _table_privilege(connection, "authenticated", "bundle_components", "INSERT")
        assert schema_migrations.ensure_schema(engine) == schema_migrations.head_revision()
        _assert_no_client_grants(engine, realtime_read=True)
    finally:
        _clear_default_privileges(engine)
