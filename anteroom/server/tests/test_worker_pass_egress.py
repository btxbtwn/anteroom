"""What the hosted worker's timed promotion, auto-relist and sales passes pull from the database.

The worker runs these passes for each connected seller every few minutes, so
a pass that rereads whole listings, items or job history for every live item
pays for it again on every cycle (#2494). Rows and bytes are counted the way
``test_snapshot_egress`` counts them, on Postgres. The same code runs on the
Mac's SQLite in ``test_promotion_automations`` and
``test_draft_scheduling_and_auto_relist``.

Before this change (origin/main at d6e600be1, this file's shop on local
Postgres 16), one pass read:

- promotion pass, nothing new: 3,502 rows, 1,775,337 bytes (every non-sold
  item's whole row and notes, every live item's job event payloads and whole
  listing records, and the rule's own row once per listing);
- promotion pass, three new likes: 5,717 rows, 3,719,875 bytes;
- auto-relist pass: 2,765 rows, 25,381,005 bytes with nothing due and
  25,384,497 with twenty due (every non-sold item's whole listing,
  ``listing_json`` included, before its age was checked);
- sales-history pass, steady state: 495 rows, 192,400 bytes.
"""
import asyncio
import json
import re
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, insert, select
from sqlalchemy.orm import Session

from anteroom.models.conversation import Conversation
from test_hosted_drafts import cloud  # noqa: F401
from test_seller_ownership import migration_engine  # noqa: F401
from test_seller_sessions import USER_ID, jwks, signing_keys  # noqa: F401

# 1,400 items, 730 sold; 300 live on Poshmark: 250 listed by Anteroom, 50 imported from Vendoo.
SHOP_ITEMS, SOLD, NATIVE, IMPORTED = 1400, 730, 250, 50
LIVE = range(SOLD, SOLD + NATIVE + IMPORTED)
RECENT_ORDERS = 40
LISTING_JSON_BYTES = 35_000
# A whole stored listing, a whole job event, a whole item or a whole listing record in a select list.
WHOLE = re.compile(r'^SELECT .*(listing_revisions\.listing_json|job_events\.payload(?: AS \w+)?,'
                   r'|conversations\.notes(?: AS \w+)?, conversations\.status|marketplace_listings\.ebay_images).* FROM ')


def _post(i: int) -> str:
    return f'{i:024x}'


def _seed(engine, now):
    from anteroom.models.job import Job, JobEvent
    from anteroom.models.listing import Listing, ListingRevision
    from anteroom.models.listing_promotion import ListingPromotion
    from anteroom.models.marketplace_listing import MarketplaceListing
    from anteroom.models.marketplace_sale import MarketplaceSale
    from anteroom.models.promotion_automation import PromotionAutomation

    listed = now - timedelta(days=90)
    padding = 'Measurements and condition notes. ' * (LISTING_JSON_BYTES // 34)
    with Session(engine) as db:
        db.add(PromotionAutomation(
            id='offer-rule', user_id=USER_ID, name='Offers', marketplace='poshmark', action='offer', enabled=True,
            scope='all', discount_percent=10, min_likes=1, like_events_since=now - timedelta(hours=1),
            next_run_at=now - timedelta(minutes=1)))
        db.flush()
        conversations, revisions, listings, rows, jobs, events, sales, checks = [], [], [], [], [], [], [], []
        for i in range(SHOP_ITEMS):
            sold = i < SOLD
            native = SOLD <= i < SOLD + NATIVE or (sold and i % 3 == 1)
            notes = {
                'sellerNotes': f'Bin {i % 40}. ' + 'Small mark near the hem, see photo 4. ' * 24,
                'vendooStatus': 'sold' if sold else 'active',
                'vendooMarketplaces': ['ebay', 'poshmark'],
                'vendooDates': {'listed': (listed - timedelta(minutes=i)).isoformat()},
                **({'vendooListingUrls': {'poshmark': f'https://poshmark.com/listing/Jacket-{_post(i)}'}}
                   if i in LIVE and not native else {}),
            }
            conversations.append(dict(user_id=USER_ID, id=f'item-{i}', title=f'Vintage jacket {i}',
                                      status='sold' if sold else 'active', notes=json.dumps(notes)))
            revisions.append(dict(user_id=USER_ID, id=f'rev-{i}', conversation_id=f'item-{i}', source='import',
                                  listing_json={'title': f'Vintage jacket {i}', 'price': 40 + i % 30, 'quantity': 1,
                                                'description': padding}))
            listings.append(dict(user_id=USER_ID, conversation_id=f'item-{i}', current_revision_id=f'rev-{i}'))
            if native:
                rows.append(dict(user_id=USER_ID, id=f'posh-{i}', conversation_id=f'item-{i}', marketplace='poshmark',
                                 state='published', listing_id=_post(i), revision_id=f'rev-{i}',
                                 listing_url=f'https://poshmark.com/listing/Jacket-{_post(i)}',
                                 listed_price=40 + i % 30, ebay_images=['x' * 400],
                                 created_at=listed, updated_at=listed))
                jobs.append(dict(id=f'job-{i}', user_id=USER_ID, conversation_id=f'item-{i}',
                                 approved_revision_id=f'rev-{i}', listing_snapshot={'description': padding},
                                 status='completed', current_step='native_poshmark_list',
                                 created_at=listed, updated_at=listed))
                events.append(dict(job_id=f'job-{i}', user_id=USER_ID, event_type='native_result', created_at=listed,
                                   payload={'ok': True, 'action': 'list', 'state': 'published',
                                            'marketplace': 'poshmark', 'log': 'x' * 2000}))
            if sold and i % 3 == 1:
                sales.append(dict(user_id=USER_ID, id=f'sale-{i}', marketplace='poshmark', order_id=f'order-{i}',
                                  line_id=f'line-{i}', listing_id=_post(i), conversation_id=f'item-{i}',
                                  source='marketplace', quantity=1, order_status='paid', state='matched',
                                  financials={'currency': 'USD', 'item_revenue': '45', 'order_final': i % 2 == 0},
                                  sold_at=now - timedelta(days=i % 60)))
            if i in LIVE:
                # The rule checked every live listing in the last week and found no new likes.
                checks.append(dict(id=f'check-{i}', batch_id='earlier', user_id=USER_ID, conversation_id=f'item-{i}',
                                   automation_id='offer-rule', marketplace='poshmark', action='offer',
                                   listing_id=_post(i), state='skipped', like_count=0, title=f'Vintage jacket {i}',
                                   note='fewer likes than the rule needs', created_at=now - timedelta(days=2),
                                   expires_at=now - timedelta(days=2)))
        for table, values in ((Conversation, conversations), (ListingRevision, revisions), (Listing, listings),
                              (MarketplaceListing, rows), (Job, jobs), (JobEvent, events),
                              (MarketplaceSale, sales), (ListingPromotion, checks)):
            db.execute(insert(table), values)
        db.commit()


class Sent:
    """Rows and bytes Postgres sent, by statement."""

    def __init__(self, engine):
        self.engine = engine
        self.bytes: Counter = Counter()
        self.rows: Counter = Counter()

    def __enter__(self):
        event.listen(self.engine, 'after_cursor_execute', self.count)
        return self

    def __exit__(self, *_exc):
        event.remove(self.engine, 'after_cursor_execute', self.count)

    def count(self, _conn, cursor, statement, *_args):
        result = getattr(cursor, 'pgresult', None)
        if result is None or not result.ntuples:
            return
        key = re.sub(r'\s+', ' ', statement)
        self.rows[key] += result.ntuples
        self.bytes[key] += sum(len(result.get_value(row, column) or b'')
                               for row in range(result.ntuples) for column in range(result.nfields))

    @property
    def total(self) -> tuple[int, int]:
        return sum(self.rows.values()), sum(self.bytes.values())

    def whole_rows(self) -> dict[str, int]:
        return {key[:200]: rows for key, rows in self.rows.items() if WHOLE.search(key)}

    def rows_from(self, table: str) -> int:
        return sum(rows for key, rows in self.rows.items() if re.search(rf'\bFROM {table}\b', key))

    def report(self, name):
        rows, size = self.total
        print('\n'.join([f'{name}: {rows} rows, {size} bytes',
                         *(f'  {self.rows[key]:6d} rows {size:10d} B  {key[:150]}'
                           for key, size in self.bytes.most_common(8))]))


def _cloud_marketplace(monkeypatch, answers):
    from anteroom.services import cloud_marketplace, cloud_sessions

    calls = []

    async def execute(marketplace, command, timeout):
        calls.append((command['type'], command.get('payload', {}).get('listing_id')))
        return answers[command['type']](command)

    monkeypatch.setattr(cloud_marketplace, 'execute', execute)
    monkeypatch.setattr(cloud_sessions, 'has_active_write_session', lambda *_args, **_kw: True)
    monkeypatch.setattr(cloud_sessions, 'has_active_session', lambda *_args, **_kw: True)
    return calls


@pytest.mark.parametrize('liked', [0, 3], ids=['nothing-new', 'new-likes'])
def test_a_promotion_pass_reads_only_the_fields_it_uses(cloud, monkeypatch, liked):  # noqa: F811
    from anteroom.models.listing_promotion import ListingPromotion
    from anteroom.models.promotion_automation import PromotionRun
    from anteroom.services import hosted_promotion_scheduler as scheduler

    _, engine = cloud
    now = datetime.now(UTC).replace(tzinfo=None)
    _seed(engine, now)
    # Two Anteroom listings and one imported from Vendoo were liked.
    posts = [_post(SOLD), _post(SOLD + 1), _post(SOLD + NATIVE)][:liked]
    likes = [{'listing_id': post, 'at': (now - timedelta(minutes=2)).isoformat() + 'Z'} for post in posts]
    calls = _cloud_marketplace(monkeypatch, {
        'marketplace.like_events': lambda _command: {'ok': True, 'events': likes},
        'marketplace.promotion_check': lambda _command: {'ok': True, 'price_cents': 4500, 'like_count': 0},
    })
    with Sent(engine) as sent:
        asyncio.run(scheduler.check_cloud_seller(USER_ID, ('poshmark',), {USER_ID}))
    sent.report(f'promotion pass ({liked} liked)')

    # The same marketplace reads and the same journal as before the reads were narrowed.
    assert calls == [('marketplace.like_events', None), *(('marketplace.promotion_check', post) for post in posts)]
    with Session(engine) as db:
        runs = db.query(PromotionRun).order_by(PromotionRun.started_at).all()
        # The liked listings are read; then the timed round passes over every listing still waiting for a like.
        assert [(run.sent, run.skipped, run.failed) for run in runs] == [(0, liked, 0)] * bool(liked) + [
            (0, NATIVE + IMPORTED, 0)]
        assert runs[-1].note == f'Skipped: no new likes since the last check ({NATIVE + IMPORTED}).'
        checked = db.scalars(select(ListingPromotion.listing_id).where(ListingPromotion.batch_id != 'earlier'))
        assert sorted(checked) == sorted(posts)

    rows, size = sent.total
    # Whole items and listing records only for the listings it read on the marketplace.
    assert sum(sent.whole_rows().values()) <= 3 * liked, sent.whole_rows()
    # The rule is read a few times per round (before: once more for every listing it passed over),
    # and again only for each listing it reads on the marketplace.
    assert sent.rows_from('promotion_automations') <= 8 + 3 * liked
    assert size <= (250_000 if not liked else 600_000), (rows, size)


@pytest.mark.parametrize(('min_age_days', 'filters'), [(120, {}), (30, {}), (30, {'keywords': ['jacket']})],
                         ids=['nothing-due', 'all-due', 'all-due-keyword-filter'])
def test_an_auto_relist_pass_reads_listings_only_for_items_it_relists(cloud, monkeypatch, min_age_days, filters):  # noqa: F811
    from anteroom.models.automation import MarketplaceRelistRule
    from anteroom.services import auto_relist
    from anteroom.services.hosted_context import for_seller
    from anteroom.services.service_context import use

    _, engine = cloud
    now = datetime.now(UTC).replace(tzinfo=None)
    _seed(engine, now)
    with Session(engine) as db:
        db.add(MarketplaceRelistRule(user_id=USER_ID, marketplace='poshmark', enabled=True, min_age_days=min_age_days,
                                     daily_cap=20, filters=filters))
        db.commit()
    with use(for_seller(USER_ID)):
        with Sent(engine) as sent:
            plan = asyncio.run(auto_relist.run_auto_relist(dry_run=True))
    sent.report(f'auto-relist pass (min age {min_age_days} days, filters {filters})')

    # The oldest listed first, up to the daily cap.
    oldest = sorted(LIVE, reverse=True)[:20] if min_age_days < 90 else []
    assert [entry['conversation_id'] for entry in plan] == [f'item-{i}' for i in oldest]
    assert [entry['old_price'] for entry in plan] == [40 + i % 30 for i in oldest]

    rows, size = sent.total
    # Whole listings only for the imported items in the plan, whose price is on the listing,
    # or for every planned item when a keyword filter reads its description.
    assert sum(sent.whole_rows().values()) == sent.rows_from('listing_revisions') <= len(plan), sent.whole_rows()
    assert size <= 300_000 + sent.rows_from('listing_revisions') * (LISTING_JSON_BYTES + 1000), (rows, size)


@pytest.mark.parametrize('fresh', [0, 2], ids=['nothing-new', 'new-sale'])
def test_a_sales_history_pass_reads_only_the_orders_it_was_sent(cloud, monkeypatch, fresh):  # noqa: F811
    from anteroom.services import chrome_sales, marketplace_accounts
    from anteroom.services.hosted_context import for_seller
    from anteroom.services.service_context import use

    _, engine = cloud
    now = datetime.now(UTC).replace(tzinfo=None)
    _seed(engine, now)
    recorded = [i for i in range(SOLD) if i % 3 == 1][-RECENT_ORDERS:]
    orders = [{'order_id': f'order-{i}', 'status': 'paid', 'currency': 'USD', 'final': True,
               'sold_at': (now - timedelta(days=1)).isoformat() + 'Z', 'totals': {'item_revenue': '45.00'},
               'lines': [{'line_id': f'line-{i}', 'listing_id': _post(i)}]} for i in [*recorded, *LIVE[:fresh]]]
    calls = _cloud_marketplace(monkeypatch, {
        'marketplace.sales_history': lambda _command: {'ok': True, 'orders': orders},
    })
    monkeypatch.setattr(chrome_sales, 'sale_detection_enabled', lambda *_args: True)
    monkeypatch.setattr(marketplace_accounts, 'announce_sales', lambda *_args, **_kw: asyncio.sleep(0))
    with use(for_seller(USER_ID)):
        # The first pass keeps Vendoo's imported sales once; every later pass is the steady state.
        chrome_sales._next.clear()
        asyncio.run(chrome_sales.check_due(marketplaces=('poshmark',)))
        chrome_sales._next.clear()
        with Sent(engine) as sent:
            asyncio.run(chrome_sales.check_due(marketplaces=('poshmark',)))
    sent.report(f'sales-history pass ({fresh} new)')
    assert [kind for kind, _listing in calls] == ['marketplace.sales_history'] * 2

    rows, size = sent.total
    # Each order line it was sent and the shop's settled order list; never a listing or the whole shop.
    assert sent.rows_from('listing_revisions') == 0
    assert sent.rows_from('conversations') <= 2 * (RECENT_ORDERS + fresh)
    assert size <= 250_000, (rows, size)


def test_a_publish_date_counts_only_a_confirmed_native_result(migration_engine):  # noqa: F811
    """Postgres reads four keys of each result; SQLite reads it whole. Both count only ``"ok": true``."""
    from anteroom.models.job import Job, JobEvent
    from anteroom.services import schema_migrations
    from anteroom.services.automation_age import ListedIndex

    schema_migrations.ensure_schema(migration_engine)
    at = datetime(2026, 9, 1)
    payloads = {
        'confirmed': {'ok': True, 'action': 'list', 'state': 'published', 'marketplace': 'poshmark', 'log': 'x' * 999},
        'pending': {'ok': True, 'action': 'publish', 'state': 'pending_review', 'marketplace': 'Poshmark'},
        'one': {'ok': 1, 'action': 'list', 'state': 'published', 'marketplace': 'poshmark'},
        'text': {'ok': 'true', 'action': 'list', 'state': 'published', 'marketplace': 'poshmark'},
        'failed': {'ok': False, 'action': 'list', 'state': 'published', 'marketplace': 'poshmark'},
        'saved': {'ok': True, 'action': 'save_draft', 'state': 'draft', 'marketplace': 'poshmark'},
        'list': ['ok', True], 'empty': None,
    }
    with Session(migration_engine) as db:
        db.add_all(Conversation(user_id=USER_ID, id=name, title=name) for name in payloads)
        db.flush()
        db.add_all(Job(user_id=USER_ID, id=f'job-{name}', conversation_id=name, approved_revision_id='r',
                       listing_snapshot={}, status='completed', current_step='x', created_at=at, updated_at=at)
                   for name in payloads)
        db.flush()
        db.add_all(JobEvent(user_id=USER_ID, job_id=f'job-{name}', event_type='native_result', created_at=at,
                            payload=payload) for name, payload in payloads.items())
        db.commit()
        index = ListedIndex()
        index.load(db, payloads)
    assert index.publishes == {name: {'poshmark': at.replace(tzinfo=UTC)} for name in ('confirmed', 'pending')}


def test_a_rule_turned_off_before_its_skipped_listings_stops_the_round(cloud, monkeypatch):  # noqa: F811
    """One check covers a run of skipped listings, and the first of them is still checked."""
    from anteroom.models.promotion_automation import PromotionAutomation, PromotionRun
    from anteroom.services import hosted_promotion_scheduler as scheduler, promotion_automations

    _, engine = cloud
    now = datetime.now(UTC).replace(tzinfo=None)
    _seed(engine, now)
    _cloud_marketplace(monkeypatch, {'marketplace.like_events': lambda _command: {'ok': True, 'events': []}})
    prepare = promotion_automations._prepare_round

    def prepare_then_turn_off(db, automation_id, *args):
        prepared = prepare(db, automation_id, *args)
        with Session(engine) as other:
            other.get(PromotionAutomation, automation_id).enabled = False
            other.commit()
        return prepared

    monkeypatch.setattr(promotion_automations, '_prepare_round', prepare_then_turn_off)
    asyncio.run(scheduler.check_cloud_seller(USER_ID, ('poshmark',), {USER_ID}))
    with Session(engine) as db:
        [run] = db.query(PromotionRun).all()
        assert (run.sent, run.skipped, run.failed, run.note) == (0, 0, 0, 'Turned off during the round.')


def test_a_sale_delist_followup_sweep_skips_unchanged_shops_and_reads_narrow_columns(cloud):  # noqa: F811
    """Cold follow-up sweep uses narrow projections and skips vendoo/seller sales; unchanged sweeps only check seller_changes."""
    from anteroom.models.marketplace_sale import MarketplaceSale
    from anteroom.services import sale_delist_followup as followup
    from anteroom.services.hosted_context import for_seller
    from anteroom.services.service_context import use

    _, engine = cloud
    now = datetime.now(UTC).replace(tzinfo=None)
    _seed(engine, now)
    # Add recent vendoo and seller sales on live items: still_listed(detected_only=True) must never load them.
    with Session(engine) as db:
        db.add_all([
            MarketplaceSale(
                user_id=USER_ID, id='sale-vendoo-recent', marketplace='ebay', order_id='vo-1', line_id='vl-1',
                listing_id='990001', conversation_id=f'item-{SOLD}', source='vendoo', quantity=1,
                order_status='paid', state='matched', sold_at=now - timedelta(days=1), received_at=now - timedelta(days=1),
            ),
            MarketplaceSale(
                user_id=USER_ID, id='sale-seller-recent', marketplace='depop', order_id='so-1', line_id='sl-1',
                listing_id='d-recent', conversation_id=f'item-{SOLD + 1}', source='seller', quantity=1,
                order_status='paid', state='matched', sold_at=now - timedelta(days=1), received_at=now - timedelta(days=1),
            ),
        ])
        db.commit()

    context = for_seller(USER_ID)
    with use(context):
        # Cold sweep: reads only marketplace-detected sales in window, with narrow conversation/listing columns.
        with Sent(engine) as cold:
            with context.session_factory() as db:
                assert followup._sweep(db, act=True) == []
        cold.report('sale-delist follow-up (cold)')
        assert cold.whole_rows() == {}, cold.whole_rows()
        # Vendoo and seller sales were excluded in SQL, not fetched and dropped in Python.
        assert not any(
            'marketplace_sales.source IN' in sql and 'vendoo' in sql
            for sql in cold.rows
        )

        # Steady-state unchanged sweep: skips still_listed completely, reading only seller_changes.
        with Sent(engine) as warm:
            with context.session_factory() as db:
                assert followup._sweep(db, act=True) == []
        warm.report('sale-delist follow-up (steady-state)')
        rows, size = warm.total
        assert warm.rows_from('marketplace_sales') == 0
        assert warm.rows_from('conversations') == 0
        assert warm.rows_from('marketplace_listings') == 0
        assert warm.rows_from('listings') == 0
        assert warm.rows_from('listing_revisions') == 0
        assert warm.rows_from('seller_changes') <= 3
        assert size <= 500, (rows, size)


def test_a_sale_delist_followup_sweep_wakes_on_changes_setting_flip_and_deadlines(cloud, monkeypatch):  # noqa: F811
    """A cached quiet sweep still wakes immediately on a sale, listing edit, setting flip, retry, stale delete, or busy job."""
    from anteroom.models.job import Job
    from anteroom.models.marketplace_listing import MarketplaceListing
    from anteroom.models.marketplace_sale import MarketplaceSale
    from anteroom.models.user_preference import UserPreference
    from anteroom.services import sale_delist_followup as followup
    from anteroom.services.hosted_context import for_seller
    from anteroom.services.service_context import use
    from anteroom.services.vendoo_import import merge_notes

    _, engine = cloud
    base = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    clock = [base]
    monkeypatch.setattr(followup, '_now', lambda: clock[0])

    context = for_seller(USER_ID)
    with use(context):
        with context.session_factory() as db:
            conv = Conversation(
                title='Vintage denim jacket',
                status='active',
                notes=json.dumps({
                    'sellerNotes': 'Heavy notes ' * 100,
                    'vendooListingUrls': {
                        'ebay': 'https://www.ebay.com/itm/111222333444',
                        'poshmark': 'https://poshmark.com/listing/Denim-0000000000000000000000aa',
                        'depop': 'https://www.depop.com/products/shop-denim-jacket-1234/',
                    },
                }),
            )
            db.add(conv)
            db.flush()
            conv_id = conv.id
            db.add(MarketplaceListing(
                conversation_id=conv_id, marketplace='ebay', state='published',
                listing_id='111222333444', listing_url='https://www.ebay.com/itm/111222333444',
                listed_at=(base - timedelta(days=5)).replace(tzinfo=None),
                ebay_images=['x' * 500],
            ))
            db.commit()

        # 1. Initial quiet sweep (no sales yet): warms cache with act=False.
        with context.session_factory() as db:
            assert followup._sweep(db, act=False) == []
        with Sent(engine) as skipped:
            with context.session_factory() as db:
                assert followup._sweep(db, act=False) == []
        assert skipped.rows_from('marketplace_sales') == 0

        # 2. New marketplace sale commits ('sales' topic): wakes sweep immediately and pins targets even with act=False.
        with context.session_factory() as db:
            sale = MarketplaceSale(
                marketplace='depop', order_id='depop-1', line_id='depop-1-line',
                listing_id='shop-denim-jacket-1234', conversation_id=conv_id,
                source='marketplace', quantity=1, order_status='paid', state='new',
                sold_at=(base - timedelta(minutes=2)).replace(tzinfo=None),
                received_at=(base - timedelta(minutes=2)).replace(tzinfo=None),
            )
            db.add(sale)
            db.commit()
            sale_id = sale.id
        with context.session_factory() as db:
            assert followup._sweep(db, act=False) == []
        # Second sweep with act=False warms the post-pin version, third sweep skips.
        with context.session_factory() as db:
            assert followup._sweep(db, act=False) == []
        with Sent(engine) as skipped_off:
            with context.session_factory() as db:
                assert followup._sweep(db, act=False) == []
        assert skipped_off.rows_from('marketplace_sales') == 0

        # 3. Flipping act False -> True wakes immediately even without a seller_changes bump.
        with context.session_factory() as db:
            due = followup._sweep(db, act=True)
        assert due == [(conv_id, sale_id, {'ebay': '111222333444', 'poshmark': '0000000000000000000000aa'})]

        # 4. Failed delist waits until at + retry_after(attempts), skipping intermediate sweeps and waking on time.
        failed_at = base
        with context.session_factory() as db:
            row = db.get(Conversation, conv_id)
            assert row is not None
            row.notes = merge_notes(row.notes, {'marketplaceDelists': {
                'ebay': {'state': 'failed', 'listing_id': '111222333444', 'attempts': 1, 'at': failed_at.isoformat()},
                'poshmark': {'state': 'deleted', 'listing_id': '0000000000000000000000aa', 'at': failed_at.isoformat()},
            }})
            db.commit()
        clock[0] = failed_at + timedelta(minutes=1)
        with context.session_factory() as db:
            assert followup._sweep(db, act=True) == []
        # Before the 5-minute retry deadline: skips still_listed.
        clock[0] = failed_at + timedelta(minutes=4)
        with Sent(engine) as before_retry:
            with context.session_factory() as db:
                assert followup._sweep(db, act=True) == []
        assert before_retry.rows_from('marketplace_sales') == 0
        # At the 5-minute retry deadline: wakes without any seller_changes update.
        clock[0] = failed_at + timedelta(minutes=5)
        with context.session_factory() as db:
            assert followup._sweep(db, act=True) == [(conv_id, sale_id, {'ebay': '111222333444'})]

        # 5. Stale 'deleting' waits until at + STALE_DELETING, skipping intermediate sweeps and waking on time.
        deleting_at = clock[0]
        with context.session_factory() as db:
            row = db.get(Conversation, conv_id)
            assert row is not None
            row.notes = merge_notes(row.notes, {'marketplaceDelists': {
                'ebay': {'state': 'deleting', 'listing_id': '111222333444', 'at': deleting_at.isoformat()},
                'poshmark': {'state': 'deleted', 'listing_id': '0000000000000000000000aa', 'at': failed_at.isoformat()},
            }})
            db.commit()
        clock[0] = deleting_at + timedelta(minutes=1)
        with context.session_factory() as db:
            assert followup._sweep(db, act=True) == []
        clock[0] = deleting_at + timedelta(minutes=9)
        with Sent(engine) as before_stale:
            with context.session_factory() as db:
                assert followup._sweep(db, act=True) == []
        assert before_stale.rows_from('marketplace_sales') == 0
        clock[0] = deleting_at + timedelta(minutes=10)
        with context.session_factory() as db:
            assert followup._sweep(db, act=True) == [(conv_id, sale_id, {'ebay': '111222333444'})]

        # 6. A busy native_delist job defers the item without suppressing the next sweep once the job finishes.
        with context.session_factory() as db:
            job = Job(
                conversation_id=conv_id, approved_revision_id='rev-1', listing_snapshot={},
                status='dispatched', current_step='native_delist',
            )
            db.add(job)
            db.commit()
            job_id = job.id
        with context.session_factory() as db:
            assert followup._sweep(db, act=True) == []
        with context.session_factory() as db:
            db.get(Job, job_id).status = 'completed'
            db.commit()
        clock[0] = clock[0] + timedelta(minutes=1)
        with context.session_factory() as db:
            assert followup._sweep(db, act=True) == [(conv_id, sale_id, {'ebay': '111222333444'})]

        # 7. Listing resolved ('listings' topic) goes quiet; a settings update ('settings' topic) wakes the sweep.
        with context.session_factory() as db:
            row = db.get(Conversation, conv_id)
            assert row is not None
            row.notes = merge_notes(row.notes, {'marketplaceDelists': {
                'ebay': {'state': 'deleted', 'listing_id': '111222333444', 'at': clock[0].isoformat()},
                'poshmark': {'state': 'deleted', 'listing_id': '0000000000000000000000aa', 'at': failed_at.isoformat()},
            }})
            db.commit()
        with context.session_factory() as db:
            assert followup._sweep(db, act=True) == []
        with Sent(engine) as quiet_again:
            with context.session_factory() as db:
                assert followup._sweep(db, act=True) == []
        assert quiet_again.rows_from('marketplace_sales') == 0

        with context.session_factory() as db:
            db.add(UserPreference(key='settings', value={'autodelist_on_sale': True}))
            db.commit()
        with Sent(engine) as after_settings:
            with context.session_factory() as db:
                assert followup._sweep(db, act=True) == []
        assert after_settings.rows_from('marketplace_sales') >= 1
