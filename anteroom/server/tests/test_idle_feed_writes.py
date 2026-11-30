"""Timed checks that find nothing new announce no seller change (#2496).

The hosted worker checks each connected shop every minute or so. Every open
tab re-reads the screens a topic covers when ``seller_changes`` moves, and the
sidebar rebuilds the whole shop (``inventory``). A check that only restamped
when it last looked moved ``settings`` (every cloud marketplace call stamps
the session's last use) and ``sales`` (every order-history read restamps the
open orders it saw), so an idle tab rebuilt the shop about once a minute.

Before this change (origin/main at a72e0a9bc, this file's shop on local
Postgres 16): each sale-check pass with nothing new moved ``settings`` and
``sales``; each cloud promotion pass moved ``settings``; an idle tab with the
checks ticking for five minutes built the inventory snapshot 6 times.
"""
import asyncio
import dataclasses
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from anteroom.models.seller_change import SellerChange
from test_cloud_marketplace_sessions import _FakeVault, _sample_cookies
from test_hosted_drafts import cloud, headers  # noqa: F401
from test_seller_ownership import migration_engine  # noqa: F401
from test_seller_sessions import USER_ID, jwks, signing_keys  # noqa: F401
from test_worker_pass_egress import LIVE, SOLD, _post, _seed

# The open orders every order-history read returns again until they settle.
OPEN = [i for i in range(SOLD) if i % 3 == 1][-12:]


def _order(i: int, now: datetime, **changes) -> dict:
    return {'order_id': f'order-{i}', 'status': 'paid', 'currency': 'USD', 'final': False,
            'sold_at': (now - timedelta(days=1)).isoformat() + 'Z', 'totals': {'item_revenue': '45.00'},
            'lines': [{'line_id': f'line-{i}', 'listing_id': _post(i)}], **changes}


@pytest.fixture
def shop(cloud, monkeypatch):  # noqa: F811
    """The egress tests' shop, with a connected Poshmark cloud session and its checks stubbed at the marketplace."""
    from anteroom.database import SessionLocal
    from anteroom.models.promotion_automation import PromotionAutomation
    from anteroom.services import (chrome_sales, cloud_marketplace, cloud_sessions, hosted_context, inventory_analytics,
                                   sale_delist_followup)
    from anteroom.services.service_context import use

    client, engine = cloud
    now = datetime.now(UTC).replace(tzinfo=None)
    _seed(engine, now)
    with Session(engine) as db:
        # The offer rule ran its round; the next is not due yet.
        db.get(PromotionAutomation, 'offer-rule').next_run_at = now + timedelta(minutes=10)
        db.commit()
    vault = _FakeVault()
    real_for_seller = hosted_context.for_seller

    def for_seller(seller_id, *args, **kwargs):
        return dataclasses.replace(real_for_seller(seller_id, *args, **kwargs), secrets=vault.bind(seller_id))

    for module in ('hosted_context', 'hosted_sale_checks', 'hosted_sales_scheduler', 'hosted_promotion_scheduler',
                   'hosted_automation_scheduler'):
        monkeypatch.setattr(f'anteroom.services.{module}.for_seller', for_seller)
    monkeypatch.setenv('ANTEROOM_CLOUD_MARKETPLACES', 'poshmark')
    monkeypatch.setenv('ANTEROOM_PROCESS_ROLE', 'worker')
    with use(for_seller(USER_ID)):
        with SessionLocal() as db:
            cloud_sessions.save_uploaded_session(db, 'poshmark', _sample_cookies(), 'UA/1.0')
    market = {'orders': [_order(i, now) for i in OPEN], 'likes': [], 'calls': []}

    async def run(marketplace, seller_id, job_id, run_payload, timeout):
        kind = run_payload['command']['type']
        market['calls'].append(kind)
        result = {'marketplace.like_events': {'ok': True, 'events': market['likes']},
                  'marketplace.sales_history': {'ok': True, 'orders': market['orders']},
                  'marketplace.promotion_check': {'ok': True, 'price_cents': 4500, 'like_count': 0}}[kind]
        return {'result': result, 'cookies_changed': False}

    monkeypatch.setattr(cloud_marketplace, '_run_subprocess', run)
    monkeypatch.setattr(chrome_sales, 'sale_detection_enabled', lambda *_args: True)
    monkeypatch.setattr('anteroom.services.hosted_sales_scheduler.get_marketplace_accounts', lambda: {})
    chrome_sales._next.clear()
    sale_delist_followup._next.clear()
    # Kept per seller ID, which every test shares: start from this shop's own reads.
    inventory_analytics._inputs_cache.clear()
    return client, engine, now, market


async def _settle():
    from anteroom.services import sale_delist_followup

    await asyncio.sleep(0)
    while sale_delist_followup._tasks:
        await asyncio.gather(*list(sale_delist_followup._tasks))


async def _sale_check():
    """The worker's cloud sale check, then the Mac-less sales inbox pass, as each runs every 30 seconds."""
    from anteroom.services import chrome_sales, hosted_sale_checks, hosted_sales_scheduler, sale_delist_followup

    # Each shop's next read and the sold-item follow-up are due again.
    chrome_sales._next.clear()
    sale_delist_followup._next.clear()
    await hosted_sale_checks.check_cloud_seller(USER_ID, ('poshmark',))
    await _settle()
    sale_delist_followup._next.clear()
    await hosted_sales_scheduler.check_owner(USER_ID, {})
    await _settle()


async def _promotion_check():
    """The worker's cloud promotion pass: recent likes read, no round due."""
    from anteroom.services import hosted_promotion_scheduler

    await hosted_promotion_scheduler.check_cloud_seller(USER_ID, ('poshmark',), {USER_ID}, None)


async def _chrome_promotion_check():
    from anteroom.services import hosted_promotion_scheduler

    await hosted_promotion_scheduler.check_ready_sellers({USER_ID})


async def _automation_check():
    from anteroom.services.hosted_automation_scheduler import run_owner

    await run_owner(USER_ID)


PASSES = {'sale check': _sale_check, 'cloud promotions': _promotion_check,
          'chrome promotions': _chrome_promotion_check, 'automations': _automation_check}


def feed(engine) -> dict[str, datetime]:
    with Session(engine) as db:
        return {row.topic: row.changed_at for row in db.scalars(select(SellerChange).where(SellerChange.user_id == USER_ID))}


@pytest.mark.parametrize('name', PASSES)
def test_a_timed_pass_that_finds_nothing_new_announces_nothing(shop, name):
    _, engine, _, market = shop
    run = PASSES[name]
    asyncio.run(run())  # A first pass may record what it learned (Vendoo's sales kept once, a rule's start).
    before = feed(engine)
    asyncio.run(run())
    asyncio.run(run())
    assert feed(engine) == before
    if name in {'sale check', 'cloud promotions'}:
        # The passes did read the marketplace each time.
        assert market['calls'].count('marketplace.like_events' if name == 'cloud promotions'
                                     else 'marketplace.sales_history') == 3


def test_linking_records_to_a_connection_announces_only_when_it_links_some(shop):
    """Each timed check re-runs the link of older records to the shop's connection; with none left it is silent."""
    from anteroom.database import SessionLocal
    from anteroom.services import hosted_context, marketplace_connections
    from anteroom.services.service_context import use

    _, engine, _, _ = shop

    def sync():
        with use(hosted_context.for_seller(USER_ID)), SessionLocal() as db:
            linked = marketplace_connections.sync_from_credentials(db, 'ebay', accounts={'ebay': {'accountId': 'shop-1'}})
            db.commit()
            return set(linked)

    assert sync() == {'ebay'}  # Saves the connection and links what predates it, and says so.
    before = feed(engine)
    assert sync() == {'ebay'}
    assert sync() == {'ebay'}
    assert feed(engine) == before


@pytest.mark.parametrize('change', ['new sale', 'cancelled', 'new amounts'])
def test_a_sale_check_that_finds_a_change_announces_it_at_once(shop, monkeypatch, change):
    from anteroom.models.marketplace_sale import MarketplaceSale
    from anteroom.services import marketplace_accounts

    _, engine, now, market = shop
    announced = []

    async def announce(sale_ids, **_kwargs):
        announced.extend(sale_ids)

    monkeypatch.setattr(marketplace_accounts, 'announce_sales', announce)
    asyncio.run(_sale_check())
    before = feed(engine)
    with Session(engine) as db:
        revision = db.scalar(select(MarketplaceSale.financial_revision).where(MarketplaceSale.order_id == f'order-{OPEN[0]}'))
    if change == 'new sale':
        market['orders'].append(_order(LIVE[0], now, sold_at=(now - timedelta(minutes=5)).isoformat() + 'Z'))
    elif change == 'cancelled':
        market['orders'][0] = _order(OPEN[0], now, status='cancelled')
    else:
        market['orders'][0] = _order(OPEN[0], now, totals={'item_revenue': '39.00'})
    asyncio.run(_sale_check())
    after = feed(engine)
    assert after['sales'] > before['sales']
    assert {topic for topic in after if after[topic] != before.get(topic)} <= {'sales', 'listings', 'settings'}
    with Session(engine) as db:
        if change == 'new sale':
            assert len(announced) == 1
            assert db.get(MarketplaceSale, announced[0]).listing_id == _post(LIVE[0])
        else:
            sale = db.scalars(select(MarketplaceSale).where(MarketplaceSale.order_id == f'order-{OPEN[0]}')).one()
            assert sale.order_status == ('cancelled' if change == 'cancelled' else 'paid')
            assert sale.financial_revision == revision + 1
            assert announced == []


def test_a_restamp_that_puts_seller_amounts_up_for_review_announces_it(shop):
    from anteroom.models.marketplace_sale import MarketplaceSale
    from anteroom.services.sales_ledger import financial_values, order_basis

    _, engine, _, _ = shop
    asyncio.run(_sale_check())
    with Session(engine) as db:
        sale = db.scalars(select(MarketplaceSale).where(MarketplaceSale.order_id == f'order-{OPEN[0]}')).one()
        # The seller corrected the amounts on this open order.
        sale.financials = {**sale.financials, 'item_revenue': '40.00', 'order_basis': order_basis(sale),
                           'source': 'seller'}
        db.commit()
        assert financial_values(sale)[1] is False
    before = feed(engine)
    asyncio.run(_sale_check())
    after = feed(engine)
    assert after['sales'] > before['sales']
    with Session(engine) as db:
        sale = db.scalars(select(MarketplaceSale).where(MarketplaceSale.order_id == f'order-{OPEN[0]}')).one()
        assert sale.financials['item_revenue'] == '40.00'
        assert financial_values(sale)[1] is True
    # Already up for review: the next unchanged read announces nothing.
    asyncio.run(_sale_check())
    assert feed(engine) == after


def test_a_promotion_pass_that_finds_a_like_announces_it(shop):
    _, engine, now, market = shop
    asyncio.run(_promotion_check())
    before = feed(engine)
    market['likes'] = [{'listing_id': _post(LIVE[0]), 'at': (now - timedelta(minutes=2)).isoformat() + 'Z'}]
    asyncio.run(_promotion_check())
    assert feed(engine)['automations'] > before.get('automations', datetime.min.replace(tzinfo=UTC))
    assert 'marketplace.promotion_check' in market['calls']


def test_a_cloud_session_that_signs_out_still_announces_settings(shop, monkeypatch):
    from anteroom.models.cloud_session import CloudMarketplaceSession
    from anteroom.services import cloud_marketplace

    _, engine, _, market = shop
    asyncio.run(_promotion_check())
    before = feed(engine)

    async def signed_out(*_args):
        return {'result': {'ok': False, 'error_code': 'signed_out', 'error': 'Sign in again.'}}

    monkeypatch.setattr(cloud_marketplace, '_run_subprocess', signed_out)
    asyncio.run(_promotion_check())
    assert feed(engine)['settings'] > before['settings']
    with Session(engine) as db:
        assert db.scalars(select(CloudMarketplaceSession.state)).one() == 'expired'


def test_an_idle_tab_builds_the_inventory_once_in_five_minutes(shop, signing_keys, monkeypatch):  # noqa: F811
    from anteroom.services import hosted_read_snapshots

    client, _, _, _ = shop
    # Count builds, not the five-second spacing between them.
    monkeypatch.setitem(hosted_read_snapshots.REBUILD_SECONDS, 'inventory', 0.0)
    builds = []
    load = hosted_read_snapshots._load

    def counted(context, read):
        known = hosted_read_snapshots._build_version.get()
        if known and known[1] == hosted_read_snapshots._SIDEBAR_TOPICS['inventory']:
            builds.append(known[2])
        return load(context, read)

    monkeypatch.setattr(hosted_read_snapshots, '_load', counted)
    auth = headers(signing_keys)
    # The shop as an earlier visit left it: the first list reconciles the
    # seeded items' statuses once, and the worker was already running.
    assert client.get('/api/conversations', headers=auth).status_code == 200
    asyncio.run(_sale_check())
    asyncio.run(_promotion_check())
    builds.clear()
    first = client.get('/api/conversations', headers=auth)
    assert first.status_code == 200
    for _minute in range(5):
        # Each minute: two sale checks (every 30 s), one promotion pass and two automation ticks.
        for run in (_sale_check, _promotion_check, _sale_check, _automation_check, _automation_check):
            asyncio.run(run())
        response = client.get('/api/conversations', headers=auth)
        assert response.status_code == 200
        assert response.json() == first.json()
    assert len(builds) == 1
