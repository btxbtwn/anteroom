"""Real Postgres coverage: never substitute an in-memory SQLite engine."""
from datetime import datetime
import uuid
from unittest.mock import Mock

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from anteroom.models.ebay_offer import EbayOfferAttempt, EbayOfferRule
from anteroom.models.listing_promotion import ListingPromotion
from anteroom.repositories.offer_analytics import ebay_counts, promotion_counts
from anteroom.services.hosted_database import SellerDatabaseSession
from anteroom.services.service_context import ServiceContext, use
from anteroom.services.offer_analytics import offer_analytics


@pytest.fixture
def pg_engine_at(engine_at_revision):
    from anteroom.database import engine as application_engine

    if application_engine.dialect.name != 'postgresql':
        pytest.skip('Requires real PostgreSQL migration and RLS execution')
    return engine_at_revision


def seed(db, seller, counts):
    now = datetime(2026, 11, 16, 12)
    rule = EbayOfferRule(user_id=seller, account_id='account', listing_id='listing', discount_percent=10, minimum_price_cents=100)
    db.add(rule)
    db.flush()
    for count in counts:
        db.add(EbayOfferAttempt(user_id=seller, rule_id=rule.id, current_price_cents=1000, offer_price_cents=900,
            discount_percent=10, minimum_price_cents=100, state='sent', recipient_count=count,
            created_at=now, sent_at=now, expires_at=now))
        db.add(ListingPromotion(user_id=seller, batch_id='batch', marketplace='mercari', action='offer',
            listing_id='listing', state='done', confirmation='recipients_created', recipient_count=count,
            created_at=now, sent_at=now, expires_at=now))


def test_postgres_aggregates_and_rls_exclude_other_seller_even_with_wrong_predicate(pg_engine_at):
    # SellerDatabaseSession checks RLS for all current models, not just this migration.
    pg_engine = pg_engine_at('head')
    alice, bob = str(uuid.uuid4()), str(uuid.uuid4())
    with Session(pg_engine) as db:
        seed(db, alice, [2, 5, 0, -100])
        db.add(ListingPromotion(user_id=alice, batch_id='missing', marketplace='mercari', action='offer',
            listing_id='listing', state='done', confirmation='recipients_created', recipient_count=None,
            created_at=datetime(2026, 11, 16, 12), sent_at=datetime(2026, 11, 16, 12), expires_at=datetime(2026, 11, 17)))
        seed(db, bob, [99])
        db.commit()
    for seller, expected, sends, unverified, other in [(alice, 7, 2, 2, bob), (bob, 99, 1, 0, alice)]:
        with SellerDatabaseSession(bind=pg_engine, user_id=seller) as db:
            assert db.execute(text('SELECT current_user')).scalar_one() == 'anteroom_seller'
            # RLS must hold even if the repository's explicit owner predicate is wrong.
            assert ebay_counts(db, other, datetime(2026, 11, 16), datetime(2026, 11, 17)) == []
            assert promotion_counts(db, other, datetime(2026, 11, 16), datetime(2026, 11, 17)) == []
            context = ServiceContext(seller_id=seller, session_factory=Mock(), settings=Mock(), secrets=Mock(), photos=Mock())
            with use(context):
                result = offer_analytics(db, start=datetime(2026, 11, 16).date(), end=datetime(2026, 11, 16).date(), timezone='UTC')
            for row in (result['marketplaces'][0], result['marketplaces'][2]):
                missing = 1 if seller == alice and row['marketplace'] == 'mercari' else 0
                assert (row['confirmed_recipients'], row['confirmed_sends'], row['unverified']) == (expected, sends, unverified + missing)
            assert set(db.scalars(select(EbayOfferAttempt.user_id))) == {seller}
