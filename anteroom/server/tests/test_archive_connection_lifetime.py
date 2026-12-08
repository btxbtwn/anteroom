"""Archive-marker checks reuse their caller's transaction, without pool saturation."""
from contextlib import contextmanager
from unittest.mock import MagicMock

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from test_hosted_drafts import BOB, cloud, headers  # noqa: F401
from test_seller_sessions import USER_ID, jwks, signing_keys  # noqa: F401
from anteroom.models.conversation import Conversation
from anteroom.models.user_preference import UserPreference
from anteroom.services import inventory_analytics, schema_migrations
from anteroom.services.hosted_context import HostedSettingsStore
from anteroom.services.hosted_database import SellerDatabaseSession
from anteroom.services.service_context import ServiceContext, current, use
from anteroom.services.vendoo_sales_archive import ARCHIVED_KEY, ensure_archived


@contextmanager
def seller_checkouts(engine):
    """Count real simultaneous checkouts; leave capacity and timeout unchanged."""
    active = set()
    counts = {'peak': 0, 'settings_reads': 0}

    def checkout(connection, record, proxy):
        try:
            context = current()
        except RuntimeError:
            context = None  # A hosted lifespan worker has no request context.
        if context is not None:
            active.add(id(record))
            counts['peak'] = max(counts['peak'], len(active))

    def checkin(connection, record):
        active.discard(id(record))

    def statement(connection, cursor, sql, parameters, execution, many):
        if sql.lstrip().upper().startswith('SELECT') and 'user_preferences' in sql:
            counts['settings_reads'] += 1

    listeners = [('checkout', checkout), ('checkin', checkin), ('before_cursor_execute', statement)]
    for name, listener in listeners:
        event.listen(engine, name, listener)
    try:
        yield counts
        assert not active, 'The caller must release its connection when its session ends'
    finally:
        for name, listener in listeners:
            event.remove(engine, name, listener)


@pytest.fixture(params=[True, False], ids=['autoflush', 'no-autoflush'])
def archived_conversations(migrated_engine, request):
    engine = migrated_engine
    schema_migrations.ensure_schema(engine)
    with Session(engine) as db:
        db.add(UserPreference(user_id=USER_ID, key='settings', value={ARCHIVED_KEY: 'already archived'}))
        db.add(Conversation(id='kept-conv', user_id=USER_ID, title='Kept item', status='draft'))
        db.commit()

    def sessions():
        if engine.dialect.name == 'postgresql':
            return SellerDatabaseSession(bind=engine, user_id=USER_ID, autoflush=request.param)
        return Session(engine, autoflush=request.param)

    context = ServiceContext(USER_ID, sessions, HostedSettingsStore(sessions), MagicMock(), MagicMock())
    return engine, sessions, context


def test_analytics_marker_read_does_not_checkout_beside_its_existing_read(archived_conversations):
    engine, sessions, context = archived_conversations
    with seller_checkouts(engine) as counts:
        with use(context), sessions() as db:
            first = inventory_analytics.load_rows(db)
            second = inventory_analytics.load_rows(db)
            assert first == second
            assert [row.conversation_id for row in first] == ['kept-conv']
        assert counts['settings_reads'] == 1, 'Keep the execution settings snapshot memoized'
        assert counts['peak'] == 1, 'An archive marker must not require a second simultaneous connection'


def test_archived_marker_check_preserves_the_callers_pending_changes(archived_conversations):
    engine, sessions, context = archived_conversations
    with use(context), sessions() as db:
        conv = db.scalars(select(Conversation).where(Conversation.id == 'kept-conv')).one()
        transaction = db.get_transaction()
        conv.title = 'Uncommitted edit'
        pending = Conversation(id='pending-conv', user_id=USER_ID, title='Pending', status='draft')
        db.add(pending)
        ensure_archived(db)
        assert db.get_transaction() is transaction
        assert conv in db.dirty and pending in db.new
        assert conv.title == 'Uncommitted edit'
        db.rollback()
    with Session(engine) as db:
        assert db.scalars(select(Conversation.title).where(Conversation.id == 'kept-conv')).one() == 'Kept item'
        assert db.get(Conversation, 'pending-conv') is None


@pytest.mark.parametrize('already_archived', [True, False], ids=['saved-marker', 'first-archive'])
def test_hosted_analytics_marker_check_is_seller_scoped_without_nested_checkout(
    cloud, signing_keys, already_archived,  # noqa: F811
):
    client, engine = cloud
    with Session(engine) as db:
        for owner, name in [(USER_ID, 'Alice'), (BOB, 'Bob')]:
            db.add(UserPreference(user_id=owner, key='settings',
                                  value={ARCHIVED_KEY: 'already archived'} if already_archived else {}))
            db.add(Conversation(id=name, user_id=owner, title=name, status='draft'))
        db.commit()
    with seller_checkouts(engine) as counts:
        for owner, _name in [(USER_ID, 'Alice'), (BOB, 'Bob')]:
            response = client.get('/api/analytics', headers=headers(signing_keys, owner))
            assert response.status_code == 200, response.text
            assert response.json()['inventory']['draft'] == 1
        assert counts['peak'] == 1, 'An analytics read must not reserve another connection for its marker'
    # First-run archival must still durably mark each seller independently.
    with Session(engine) as db:
        settings = dict(db.execute(select(UserPreference.user_id, UserPreference.value)).all())
    assert settings[USER_ID][ARCHIVED_KEY]
    assert settings[BOB][ARCHIVED_KEY]
