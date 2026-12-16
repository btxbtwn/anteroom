"""Tests for actor_id scoping of Vault secrets, actor email, account deletion, and device routes (#2561)."""
from __future__ import annotations

import json
import uuid
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from anteroom.models.ownership import LOCAL_USER_ID
from anteroom.services import device_routes
from anteroom.services.hosted_context import VaultSecretStore
from anteroom.services.hosted_database import SellerDatabaseSession
from anteroom.services.service_context import ServiceContext, use

OWNER = str(uuid.uuid4())
MEMBER = str(uuid.uuid4())


def _install_vault_standin(engine) -> None:
    with engine.begin() as conn:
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


def _install_auth_and_storage_standin(engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("""
            CREATE SCHEMA IF NOT EXISTS auth;
            CREATE TABLE IF NOT EXISTS auth.users (
                id uuid PRIMARY KEY,
                email text,
                email_confirmed_at timestamptz
            );
            CREATE SCHEMA IF NOT EXISTS storage;
            CREATE TABLE IF NOT EXISTS storage.objects (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                bucket_id text NOT NULL,
                name text NOT NULL
            );
        """))


def _sqlstate(exc_info: pytest.ExceptionInfo[DBAPIError]) -> str | None:
    orig = exc_info.value.orig
    return getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)


def test_seller_session_rejects_local_actor_id(migrated_engine):
    if migrated_engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL enforces hosted actor scoping")
    with pytest.raises(ValueError, match="verified actor"):
        SellerDatabaseSession(user_id=OWNER, actor_id=LOCAL_USER_ID, bind=migrated_engine)


def test_actor_id_claims_fallback_and_fail_closed(migrated_engine):
    if migrated_engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL enforces hosted actor scoping")
    _install_vault_standin(migrated_engine)

    # Single-seller session sets both sub and actor to OWNER.
    with SellerDatabaseSession(user_id=OWNER, bind=migrated_engine) as db:
        claims = json.loads(db.scalar(text("SELECT current_setting('request.jwt.claims', true)")) or "{}")
        assert claims == {"sub": OWNER, "actor": OWNER}

    # Legacy claims with only sub (no actor) still fall back to sub cleanly.
    with migrated_engine.begin() as conn:
        conn.execute(
            text("SELECT set_config('role', 'anteroom_seller', true), set_config('request.jwt.claims', :claims, true)"),
            {"claims": json.dumps({"sub": OWNER})},
        )
        conn.execute(text("SELECT anteroom_private.secret_write('legacy-slot', 'legacy-val')"))
        assert conn.scalar(text("SELECT anteroom_private.secret_read('legacy-slot')")) == "legacy-val"

    # Malformed or LOCAL_USER_ID actor claim must fail closed (42501), never fall back to sub.
    for bad_actor in ("not-a-uuid", LOCAL_USER_ID):
        with migrated_engine.begin() as conn:
            conn.execute(
                text("SELECT set_config('role', 'anteroom_seller', true), set_config('request.jwt.claims', :claims, true)"),
                {"claims": json.dumps({"sub": OWNER, "actor": bad_actor})},
            )
            with pytest.raises(DBAPIError) as exc_info:
                conn.scalar(text("SELECT anteroom_private.secret_read('legacy-slot')"))
            assert _sqlstate(exc_info) == "42501"


def test_vault_secrets_isolate_by_actor_when_sub_differs(migrated_engine):
    if migrated_engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL enforces hosted actor scoping")
    _install_vault_standin(migrated_engine)

    owner_store = VaultSecretStore(
        lambda: SellerDatabaseSession(user_id=OWNER, bind=migrated_engine),
        OWNER,
    )
    member_in_owner_ws = VaultSecretStore(
        lambda: SellerDatabaseSession(user_id=OWNER, actor_id=MEMBER, bind=migrated_engine),
        MEMBER,
    )

    owner_store.set("ebay-oauth", "owner-secret")
    assert owner_store.get_fresh("ebay-oauth") == "owner-secret"

    # Member inside OWNER's workspace cannot see OWNER's secret or reference row.
    assert member_in_owner_ws.get_fresh("ebay-oauth") is None
    with SellerDatabaseSession(user_id=OWNER, actor_id=MEMBER, bind=migrated_engine) as db:
        refs = db.execute(text("SELECT user_id, account FROM user_secret_references")).all()
        assert refs == []

    # Member writing the same slot stores under MEMBER without touching OWNER.
    member_in_owner_ws.set("ebay-oauth", "member-secret")
    assert member_in_owner_ws.get_fresh("ebay-oauth") == "member-secret"
    assert owner_store.get_fresh("ebay-oauth") == "owner-secret"

    # Member deleting their secret leaves OWNER's secret intact.
    member_in_owner_ws.delete("ebay-oauth")
    assert member_in_owner_ws.get_fresh("ebay-oauth") is None
    assert owner_store.get_fresh("ebay-oauth") == "owner-secret"


def test_seller_email_address_returns_actor_email_not_workspace_owner(migrated_engine):
    if migrated_engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL enforces hosted actor scoping")
    _install_auth_and_storage_standin(migrated_engine)

    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO auth.users (id, email, email_confirmed_at) VALUES "
                "(:owner, 'owner@example.com', now()), (:member, 'member@example.com', now())"
            ),
            {"owner": OWNER, "member": MEMBER},
        )

    with SellerDatabaseSession(user_id=OWNER, bind=migrated_engine) as db:
        assert db.scalar(text("SELECT anteroom_private.seller_email_address()")) == "owner@example.com"

    with SellerDatabaseSession(user_id=OWNER, actor_id=MEMBER, bind=migrated_engine) as db:
        assert db.scalar(text("SELECT anteroom_private.seller_email_address()")) == "member@example.com"


def test_account_deletion_isolates_to_actor_and_refuses_workspace_fence_for_non_owner(migrated_engine):
    if migrated_engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL enforces hosted actor scoping")
    _install_vault_standin(migrated_engine)
    _install_auth_and_storage_standin(migrated_engine)

    with migrated_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO auth.users (id, email, email_confirmed_at) VALUES "
                "(:owner, 'owner@example.com', now()), (:member, 'member@example.com', now())"
            ),
            {"owner": OWNER, "member": MEMBER},
        )
        conn.execute(
            text(
                "INSERT INTO storage.objects (bucket_id, name) VALUES "
                "('anteroom-photos', :owner_key), ('anteroom-photos', :member_key)"
            ),
            {"owner_key": f"{OWNER}/draft-1/a.jpg", "member_key": f"{MEMBER}/draft-2/b.jpg"},
        )
        conn.execute(
            text(
                "SELECT anteroom_private.note_device_route(:owner, 'chrome', 'mach1', 'http://127.0.0.1:4318', 60), "
                "anteroom_private.note_device_route(:member, 'chrome', 'mach2', 'http://127.0.0.1:4319', 60)"
            ),
            {"owner": OWNER, "member": MEMBER},
        )

    VaultSecretStore(lambda: SellerDatabaseSession(user_id=OWNER, bind=migrated_engine), OWNER).set(
        "ai-api-keys", "owner-key",
    )
    VaultSecretStore(
        lambda: SellerDatabaseSession(user_id=OWNER, actor_id=MEMBER, bind=migrated_engine), MEMBER,
    ).set("ai-api-keys", "member-key")

    # Non-owner member (sub=OWNER, actor=MEMBER) must be refused on photo listing / staging / finishing deletion.
    with SellerDatabaseSession(user_id=OWNER, actor_id=MEMBER, bind=migrated_engine) as db:
        for fn in (
            "SELECT anteroom_private.account_photo_keys()",
            "SELECT anteroom_private.stage_account_deletion()",
            "SELECT anteroom_private.finish_account_deletion()",
        ):
            with pytest.raises(DBAPIError) as exc_info, db.begin_nested():
                db.execute(text(fn)).all()
            assert _sqlstate(exc_info) == "42501"

        # Direct delete_account() deletes ONLY MEMBER's Vault secret, secret refs, device route, and auth.users row.
        db.execute(text("SELECT anteroom_private.delete_account()"))
        db.commit()

    with migrated_engine.connect() as conn:
        remaining_users = set(conn.execute(text("SELECT id::text FROM auth.users")).scalars().all())
        assert remaining_users == {OWNER}
        remaining_routes = set(conn.execute(text("SELECT user_id::text FROM anteroom_private.device_routes")).scalars().all())
        assert remaining_routes == {OWNER}
        remaining_secrets = set(conn.execute(text("SELECT name FROM vault.secrets")).scalars().all())
        assert remaining_secrets == {f"anteroom:{OWNER}:ai-api-keys"}
        cleanup_rows = conn.execute(text("SELECT user_id::text FROM anteroom_private.account_cleanup")).all()
        assert cleanup_rows == []

    # Single-seller / owner deletion (sub == actor == OWNER) still works normally.
    with SellerDatabaseSession(user_id=OWNER, bind=migrated_engine) as db:
        staged_keys = db.execute(text("SELECT anteroom_private.stage_account_deletion()")).scalars().all()
        assert staged_keys == [f"{OWNER}/draft-1/a.jpg"]
        db.execute(text("SELECT anteroom_private.finish_account_deletion()"))
        db.commit()

    with migrated_engine.connect() as conn:
        assert conn.execute(text("SELECT id::text FROM auth.users")).all() == []
        assert conn.execute(text("SELECT name FROM vault.secrets")).all() == []
        assert conn.execute(text("SELECT user_id::text FROM anteroom_private.device_routes")).all() == []


def test_device_routes_key_by_actor_id_in_relay_routes(monkeypatch):
    """Browser relay and Mac inference routes key device_routes by acting_user_id, not workspace seller_id."""
    from anteroom.routes import hosted_browser_relay, mac_inference

    seen_calls: list[tuple[str, str]] = []

    def fake_claim(owner: str, device: str, engine=None):
        seen_calls.append((owner, device))
        return device_routes.DeviceRoute(machine_id="mach1", base_url="http://127.0.0.1:4318", owned=True)

    monkeypatch.setattr(hosted_browser_relay, "claim", fake_claim)
    monkeypatch.setattr(mac_inference, "claim", fake_claim)

    ctx = ServiceContext(
        seller_id=OWNER,
        actor_id=MEMBER,
        session_factory=MagicMock(),
        settings=MagicMock(),
        secrets=MagicMock(),
        photos=MagicMock(),
    )
    with use(ctx):
        assert hosted_browser_relay._pinned(claim_route=True) is None
        assert mac_inference._pinned("mac", claim_route=True) is None
        assert hosted_browser_relay._relay().owner == MEMBER
        assert mac_inference.relay().owner == MEMBER

    assert seen_calls == [(MEMBER, "chrome"), (MEMBER, "mac")]
