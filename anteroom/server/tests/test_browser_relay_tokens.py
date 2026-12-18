"""Scoped hosted browser relay tokens: minted per seller, stored hashed, revocable."""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy.orm import Session

from anteroom.models.browser_relay import BrowserRelayToken
from anteroom.models.conversation import utcnow
from anteroom.services import browser_relay_tokens
from anteroom.services.hosted_database import SellerDatabaseSession
from anteroom.services.service_context import ServiceContext, use

OWNER = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"


@pytest.fixture
def relay_env(migrated_engine):
    engine = migrated_engine

    def sessions():
        if engine.dialect.name == "postgresql":
            return SellerDatabaseSession(user_id=OWNER, bind=engine)
        return Session(engine)

    context = ServiceContext(
        seller_id=OWNER, session_factory=sessions, settings=None, secrets=None, photos=None,
    )
    return engine, context


def _mint(context, account=OWNER):
    with use(context), context.session_factory() as db:
        return browser_relay_tokens.mint_token(db, account)


def test_token_is_stored_hashed_and_authenticates_only_active_seller_token(relay_env):
    engine, context = relay_env
    minted = _mint(context)
    token = minted["token"]
    assert token.startswith(f"{OWNER}.")
    with use(context), context.session_factory() as db:
        row = db.query(BrowserRelayToken).one()
        assert row.user_id == OWNER
        assert row.token_hash == browser_relay_tokens._hash(token.split(".", 1)[1])
        assert token not in row.token_hash
    identity = browser_relay_tokens.authenticate(engine, token)
    assert identity is not None and identity.seller_id == OWNER and identity.account_id == OWNER
    assert browser_relay_tokens.authenticate(engine, token.replace(OWNER, OTHER)) is None
    assert browser_relay_tokens.authenticate(engine, token[:-1] + "x") is None
    assert browser_relay_tokens.authenticate(engine, "not-a-token") is None


def test_expired_revoked_and_foreign_tokens_are_refused(relay_env):
    engine, context = relay_env
    token = _mint(context)["token"]
    second = _mint(context)["token"]
    assert second != token
    assert browser_relay_tokens.revoke(engine, token) is True
    assert browser_relay_tokens.revoke(engine, token) is False
    assert browser_relay_tokens.authenticate(engine, token) is None
    assert browser_relay_tokens.authenticate(engine, second) is not None
    with use(context), context.session_factory() as db:
        rows = db.query(BrowserRelayToken).order_by(BrowserRelayToken.created_at).all()
        rows[1].expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
    assert browser_relay_tokens.authenticate(engine, second) is None


def test_mint_requires_the_signed_in_seller_and_hosted_context(relay_env):
    engine, context = relay_env
    other_actor = ServiceContext(
        seller_id=OWNER, session_factory=context.session_factory, settings=None,
        secrets=None, photos=None, actor_id=OTHER,
    )
    with use(other_actor), other_actor.session_factory() as db:
        with pytest.raises(browser_relay_tokens.BrowserRelayTokenError):
            browser_relay_tokens.mint_token(db, OWNER)
        with pytest.raises(browser_relay_tokens.BrowserRelayTokenError):
            browser_relay_tokens.mint_token(db, OTHER + "-bad")
    with pytest.raises(browser_relay_tokens.BrowserRelayTokenError):
        with context.session_factory() as db:
            browser_relay_tokens.mint_token(db, OWNER)
    with use(context), context.session_factory() as db:
        with pytest.raises(browser_relay_tokens.BrowserRelayTokenError):
            browser_relay_tokens.mint_token(db, OTHER)
        with pytest.raises(browser_relay_tokens.BrowserRelayTokenError):
            browser_relay_tokens.mint_token(db, "00000000-0000-0000-0000-000000000000")
