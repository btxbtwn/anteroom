import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

from sqlalchemy import event
from sqlalchemy.orm import Session

from anteroom.models.conversation import Conversation
from anteroom.models.marketplace_sale import MarketplaceSale
from anteroom.models.seller_change import SellerChange, TOPIC_BY_TABLE
from anteroom.services import hosted_read_snapshots, inventory_analytics
from test_hosted_drafts import BOB, cloud, headers  # noqa: F401
from test_seller_ownership import migration_engine  # noqa: F401
from test_seller_sessions import USER_ID, jwks, signing_keys  # noqa: F401


def test_unrelated_feed_write_skips_whole_shop_queries(cloud, signing_keys):  # noqa: F811
    client, engine = cloud
    auth = headers(signing_keys)
    paths = ('/api/conversations',)
    with Session(engine) as db:
        db.add_all(Conversation(user_id=USER_ID, id=f'i{i}', title='Sample', notes='x' * 1440)
                   for i in range(1400))
        db.add_all(MarketplaceSale(user_id=USER_ID, marketplace='ebay', order_id=str(i), line_id='1',
                                   conversation_id=f'i{i}', state='matched') for i in range(730))
        db.commit()

    def poll():
        responses = [client.get(path, headers=auth) for path in paths]
        assert all(response.status_code == 200 for response in responses)
        return [response.json() for response in responses]

    rows = []

    def count(_conn, cursor, statement, *_args):
        # Every item's notes (only the keys these screens read), or every sale.
        if 'conversations.notes' in statement or 'FROM marketplace_sales' in statement:
            rows.append(cursor.rowcount)

    event.listen(engine, 'after_cursor_execute', count)
    try:
        # Prove the observer recognizes each full read before checking the warm path.
        baseline = poll()
        assert 1400 in rows and 730 in rows
        assert poll() == baseline
        with Session(engine) as db:
            db.add(SellerChange(user_id=USER_ID, topic='assistant', changed_at=datetime.now(UTC)))
            db.commit()
        rows.clear()
        assert poll() == baseline
    finally:
        event.remove(engine, 'after_cursor_execute', count)
    assert rows == []


# The hosted whole-shop reads kept as snapshots, by kind.
WHOLE_SHOP_SNAPSHOTS = (
    ('home', '/api/home?timezone=UTC'),
    ('analytics', '/api/analytics?range=30d'),
    ('overview', '/api/analytics/overview?start=2026-06-01&end=2026-11-29'),
    ('ledger', '/api/sales-ledger?start=2026-06-01&end=2026-11-29&q=&attention=all&sort=newest&page=1'),
    ('profit', '/api/business-expenses/profit-and-loss?start=2026-06-01&end=2026-11-29&mode=cash'),
)


def test_snapshot_topics_cover_observed_seller_reads(cloud, signing_keys):  # noqa: F811
    client, engine = cloud
    alice = headers(signing_keys)
    assert client.post('/api/drafts', headers=alice, json={'title': 'Probe tee'}).status_code == 201
    statements = []

    def listener(_conn, _cursor, statement, *_args):
        statements.append(statement)

    for name, path in [('inventory', '/api/conversations'), ('still_listed', '/api/marketplace-sales/still-listed'),
                       *WHOLE_SHOP_SNAPSHOTS]:
        client.get(path, headers=alice)
        client.app.state.seller_reads.completed.clear()
        inventory_analytics._inputs_cache.clear()  # Observe the full read, not the kept one.
        statements.clear()
        event.listen(engine, 'before_cursor_execute', listener)
        try:
            assert client.get(path, headers=alice).status_code == 200
        finally:
            event.remove(engine, 'before_cursor_execute', listener)
        tables = {table for statement in statements
                  for table in re.findall(r'\b(?:FROM|JOIN|UPDATE|INTO)\s+"?(\w+)', statement, re.IGNORECASE)}
        read_topics = {TOPIC_BY_TABLE[table] for table in tables if table in TOPIC_BY_TABLE}
        assert read_topics - {None} == set(hosted_read_snapshots._SIDEBAR_TOPICS[name])
        if name in ('analytics', 'ledger', 'profit'):
            sales = [statement for statement in statements if 'FROM marketplace_sales' in statement]
            assert len(sales) == 1 and 'JOIN conversations' in sales[0]


# A shop the size the hosting audit measured: 1,400 items whose notes carry
# measurements and the seller's own text (about 1.4 KB each) beside the short
# keys the sidebar reads, and 730 sales.
SHOP_ITEMS, SHOP_SALES = 1400, 730
# Bytes Postgres sent for one cold build of /api/conversations plus
# /api/suggestions on origin/main at d6e600be1, before the reads were narrowed
# (11,322 rows; measured with this test's shop on local Postgres 16).
MAIN_COLD_BUILD_BYTES = 6_296_235


def _seed_shop(engine):
    from anteroom.models.listing import Listing, ListingRevision

    start = datetime(2026, 6, 1, tzinfo=UTC)
    with Session(engine) as db:
        for i in range(SHOP_ITEMS):
            sold = i < SHOP_SALES
            notes = {
                'sellerNotes': f'Bin {i % 40}. ' + 'Small mark near the hem, see photo 4. ' * 24,
                'measurements': {'pit_to_pit': '21', 'length': '28', 'sleeve': '24', 'shoulder': '18', 'waist': '16'},
                'descriptionMeasurements': 'Pit to pit 21 in, length 28 in, sleeve 24 in, shoulder 18 in.',
                'packageDimensions': {'length': 12, 'width': 10, 'height': 3, 'weight_oz': 14},
                'nativeMarketplaceDrafts': {'poshmark': {'saved_at': start.isoformat(), 'fields': ['size', 'brand']}},
                'vendooStatus': 'sold' if sold else 'active',
                'vendooMarketplaces': ['ebay', 'poshmark'],
                'vendooLabels': f'Bin {i % 40}',
                'vendooDates': {'listed': (start - timedelta(days=i % 90)).isoformat(),
                                **({'sold': (start + timedelta(days=i % 120)).isoformat()} if sold else {})},
                'vendooListingUrls': {'ebay': f'https://www.ebay.com/itm/{100000 + i}'},
                'marketplaceMarks': {'poshmark': {'state': 'sold', 'at': start.isoformat()}} if i % 50 == 0 else {},
            }
            db.add(Conversation(user_id=USER_ID, id=f'item-{i}', title=f'Vintage jacket {i}',
                                status='sold' if sold else 'active', notes=json.dumps(notes)))
            db.add(ListingRevision(user_id=USER_ID, id=f'rev-{i}', conversation_id=f'item-{i}', source='import',
                                   listing_json={'title': f'Vintage jacket {i}', 'price': 40 + i % 30, 'cost': 8,
                                                     'brand': ('Levi', 'Carhartt', 'Patagonia')[i % 3],
                                                     'category_path': 'Men > Coats & Jackets'}))
            db.add(Listing(user_id=USER_ID, conversation_id=f'item-{i}', current_revision_id=f'rev-{i}'))
        db.flush()
        for i in range(SHOP_SALES):
            # A mix the missing-sale-data check reads differently: complete,
            # partial, none recorded, a Vendoo copy beside its order, a
            # refund, and an order no item is linked to.
            financials = ({'currency': 'USD', 'item_revenue': '45', 'fees': '6.1', 'shipping_cost': '0',
                           'shipping_credit': '0', 'item_cost': '8', 'refunds': None} if i % 3 == 0 else
                          {'currency': 'USD', 'item_revenue': '45', 'source': 'vendoo'} if i % 3 == 1 else None)
            db.add(MarketplaceSale(user_id=USER_ID, marketplace=('ebay', 'poshmark', 'depop')[i % 3],
                                   order_id=f'order-{i}', line_id=f'line-{i}', listing_id=str(100000 + i),
                                   conversation_id=None if i % 97 == 0 else f'item-{i}',
                                   source='vendoo' if i % 3 == 1 else 'marketplace', quantity=1,
                                   order_status='refunded' if i % 41 == 0 else 'paid', financials=financials,
                                   sold_at=start + timedelta(days=i % 120), state='matched'))
        db.commit()


def _bytes_sent(engine, read):
    """What ``read`` pulled from Postgres: result rows and the bytes of their values."""
    sent = {'rows': 0, 'bytes': 0}

    def count(_conn, cursor, *_args):
        result = getattr(cursor, 'pgresult', None)
        if result is None or not result.ntuples:
            return
        sent['rows'] += result.ntuples
        sent['bytes'] += sum(len(result.get_value(row, column) or b'')
                             for row in range(result.ntuples) for column in range(result.nfields))

    event.listen(engine, 'after_cursor_execute', count)
    try:
        value = read()
    finally:
        event.remove(engine, 'after_cursor_execute', count)
    return sent, value


def _cold_build(client, auth):
    client.app.state.seller_reads.completed.clear()
    inventory_analytics._inputs_cache.clear()
    responses = [client.get(path, headers=auth) for path in ('/api/conversations', '/api/suggestions')]
    assert all(response.status_code == 200 for response in responses)
    assert responses[1].json() == {'suggestions': []}
    return [response.json() for response in responses]


def test_a_cold_sidebar_build_sends_a_fraction_of_the_shop(cloud, signing_keys, monkeypatch):  # noqa: F811
    client, engine = cloud
    auth = headers(signing_keys)
    _seed_shop(engine)
    _cold_build(client, auth)  # Settings, archive marker and pool warm-up are not part of the comparison.
    sent, narrowed = _bytes_sent(engine, lambda: _cold_build(client, auth))
    print(f'cold build: {sent["rows"]} rows, {sent["bytes"]} bytes')
    assert len(narrowed[0]) == SHOP_ITEMS
    assert sent['bytes'] <= 0.3 * MAIN_COLD_BUILD_BYTES

    # The same build reading every item's whole notes answers the same.
    from anteroom.repositories import note_fields as module

    whole = lambda notes, _bind, *_keys: notes  # noqa: E731
    monkeypatch.setattr(module, 'note_fields', whole)
    full, whole_notes = _bytes_sent(engine, lambda: _cold_build(client, auth))
    assert whole_notes == narrowed
    assert full['bytes'] > 2 * sent['bytes']


def test_missing_sale_data_from_paid_lines_matches_the_whole_ledger(cloud):  # noqa: F811
    from anteroom.services.hosted_database import SellerDatabaseSession
    from anteroom.services.inventory_analytics import _read_analytics_inputs, rows_from_inputs
    from anteroom.services.sales_records import (
        missing_from_paid_lines, missing_from_records, read_sale_lines, records_from_lines)

    _client, engine = cloud
    _seed_shop(engine)
    with SellerDatabaseSession(user_id=USER_ID, bind=engine) as db:
        inputs = _read_analytics_inputs(db, None)
        rows = rows_from_inputs(inputs)
        whole = missing_from_records(records_from_lines(read_sale_lines(db), rows))
        assert whole and missing_from_paid_lines(inputs.paid, rows) == whole


# The whole-shop analytics read is kept per hosted seller and versioned by the
# change feed its seller session writes with every commit.

def _seller_shop(engine):
    from anteroom.services.hosted_context import for_seller
    from anteroom.services.hosted_database import SellerDatabaseSession
    from anteroom.services.service_context import use

    context = use(for_seller(USER_ID))
    context.__enter__()
    db = SellerDatabaseSession(user_id=USER_ID, bind=engine)
    sold = Conversation(title='Imported tee', status='sold', notes=json.dumps({
        'vendooStatus': 'sold', 'vendooLabels': 'Shelf 1', 'sellerNotes': 'Long text ' * 50}))
    db.add(sold)
    db.flush()
    db.add(MarketplaceSale(marketplace='depop', order_id='cache-1', line_id='l1', listing_id='shop-tee',
                           conversation_id=sold.id, quantity=1, order_status='paid'))
    db.commit()
    return context, db, sold


def _statements(engine, read):
    statements = []

    def record(_conn, _cursor, statement, *_args):
        statements.append(statement)

    event.listen(engine, 'before_cursor_execute', record)
    try:
        value = read()
    finally:
        event.remove(engine, 'before_cursor_execute', record)
    return statements, value


def _other_session(engine):
    from anteroom.services.hosted_database import SellerDatabaseSession

    return SellerDatabaseSession(user_id=USER_ID, bind=engine)


def test_an_unchanged_shop_is_not_read_again_and_any_change_is(cloud):  # noqa: F811
    from anteroom.services.inventory_analytics import read_analytics_inputs, rows_from_inputs

    _client, engine = cloud
    context, db, sold = _seller_shop(engine)
    try:
        first = read_analytics_inputs(db)
        again, kept = _statements(engine, lambda: read_analytics_inputs(db))
        assert not [statement for statement in again
                    if 'FROM conversations' in statement or 'FROM marketplace_sales' in statement]
        assert kept.conversations is first.conversations
        # Only the feed and the busy items are asked; no table is hashed.
        assert not [statement for statement in again if 'hashtext' in statement]

        # A changed note, a new sale and a removed sale each read the shop again.
        notes = json.loads(sold.notes)
        notes['vendooLabels'] = 'Shelf 2'
        sold.notes = json.dumps(notes)
        db.commit()
        changed = read_analytics_inputs(db)
        assert changed.conversations is not first.conversations
        rows = {row.conversation_id: row for row in rows_from_inputs(changed)}
        assert rows[sold.id].labels == ('Shelf 2',)
        assert 'sellerNotes' not in dict((row[0], row[3]) for row in changed.conversations)[sold.id]

        sale = db.query(MarketplaceSale).filter_by(order_id='cache-1').one()
        db.delete(sale)
        db.commit()
        removed = read_analytics_inputs(db)
        assert removed.conversations is not changed.conversations
        assert sale.id not in [line.id for line in removed.sales.get(sold.id, [])]
        # A topic these inputs do not read keeps them.
        db.add(SellerChange(topic='assistant', changed_at=datetime.now(UTC)))
        db.commit()
        assert read_analytics_inputs(db).conversations is removed.conversations
    finally:
        db.close()
        context.__exit__(None, None, None)


def test_a_sessions_uncommitted_writes_are_never_kept(cloud):  # noqa: F811
    from anteroom.services.inventory_analytics import read_analytics_inputs

    _client, engine = cloud
    context, db, sold = _seller_shop(engine)
    try:
        read_analytics_inputs(db)
        db.commit()
        sale = db.query(MarketplaceSale).filter_by(conversation_id=sold.id).first()
        sale_id = sale.id
        db.delete(sale)
        db.flush()
        assert sale_id not in [line.id for line in read_analytics_inputs(db).sales.get(sold.id, [])]
        db.rollback()
        assert sale_id in [line.id for line in read_analytics_inputs(db).sales.get(sold.id, [])]
    finally:
        db.close()
        context.__exit__(None, None, None)


def test_a_sale_this_session_loaded_earlier_is_never_kept(cloud):  # noqa: F811
    from anteroom.services.inventory_analytics import read_analytics_inputs

    _client, engine = cloud
    context, db, sold = _seller_shop(engine)
    try:
        read_analytics_inputs(db)
        db.commit()
        held = db.query(MarketplaceSale).filter_by(order_id='cache-1').one()
        with _other_session(engine) as other:
            other.query(MarketplaceSale).filter_by(id=held.id).one().quantity = 3
            other.commit()
        # This session's copy still says 1; what it reads must not reach anyone else.
        read_analytics_inputs(db)
        with _other_session(engine) as fresh:
            lines = read_analytics_inputs(fresh).sales[sold.id]
        assert next(line.quantity for line in lines if line.id == held.id) == 3
    finally:
        db.close()
        context.__exit__(None, None, None)


def test_kept_sales_are_attached_to_no_session_and_wrappers_are_the_callers(cloud):  # noqa: F811
    from anteroom.services.inventory_analytics import read_analytics_inputs

    _client, engine = cloud
    context, db, sold = _seller_shop(engine)
    try:
        inputs = read_analytics_inputs(db)
        lines = inputs.sales[sold.id]
        assert lines and not any(line in db for line in lines) and not any(line in db for line in inputs.paid)
        assert {line.id for line in inputs.paid} >= {line.id for line in lines}
        original = inputs.conversations
        inputs.conversations = []
        assert read_analytics_inputs(db).conversations == original
        db.close()
        assert lines[0].order_id == 'cache-1' and isinstance(lines[0].is_order_backed, bool)
    finally:
        db.close()
        context.__exit__(None, None, None)


def test_a_row_written_twice_in_one_transaction_is_read_as_committed(cloud):  # noqa: F811
    from anteroom.services.inventory_analytics import read_analytics_inputs

    _client, engine = cloud
    context, db, sold = _seller_shop(engine)
    try:
        db.autoflush = True
        sold.notes = json.dumps({'vendooLabels': 'First'})
        db.flush()
        read_analytics_inputs(db)
        sold.notes = json.dumps({'vendooLabels': 'Second'})
        db.commit()
        with _other_session(engine) as fresh:
            notes = {row[0]: row[3] for row in read_analytics_inputs(fresh).conversations}
        assert notes[sold.id].get('vendooLabels') == 'Second'
    finally:
        db.close()
        context.__exit__(None, None, None)


def test_the_inventory_build_uses_its_own_version_for_the_analytics_read(cloud, signing_keys):  # noqa: F811
    client, engine = cloud
    auth = headers(signing_keys)
    assert client.post('/api/drafts', headers=auth, json={'title': 'Probe tee'}).status_code == 201
    client.get('/api/conversations', headers=auth)
    client.app.state.seller_reads.completed.clear()
    inventory_analytics._inputs_cache.clear()
    statements, response = _statements(engine, lambda: client.get('/api/conversations', headers=auth))
    assert response.status_code == 200
    # The snapshot's version check and its recheck; the analytics read inside asks nothing more.
    assert len([statement for statement in statements if 'FROM seller_changes' in statement]) == 2
    # And no second read of the sales ledger with item titles.
    assert not [statement for statement in statements if 'FROM marketplace_sales LEFT OUTER JOIN' in statement]
    # Reconciliation and the response use the same conversation entities.
    assert sum(statement.startswith('SELECT conversations.id, conversations.title, conversations.status, '
                                    'conversations.box_id, conversations.stock_location_id')
               for statement in statements) == 1
    client.app.state.seller_reads.completed.clear()
    again, response = _statements(engine, lambda: client.get('/api/conversations', headers=auth))
    assert response.status_code == 200
    assert not [statement for statement in again if 'pg_input_is_valid(conversations.notes' in statement]


# Every whole-shop read an open screen repeats, on a timer or after each change.
REPEATED_READS = (
    '/api/status', '/api/conversations', '/api/jobs/queue', '/api/marketplace-sales/still-listed',
    *(path for _name, path in WHOLE_SHOP_SNAPSHOTS),
)
# Before this change (origin/main at b8156e217, this test's shop on local
# Postgres 16), rows Postgres sent for one repeat request with nothing changed:
# /api/home 5,619 (2.39 MB), /api/analytics and /api/sales-ledger 762 each
# (252 KB, every sale). The others already sent the feed only (3 to 12 rows).


def test_every_repeated_whole_shop_read_costs_a_version_check(cloud, signing_keys, monkeypatch):  # noqa: F811
    client, engine = cloud
    auth = headers(signing_keys)
    _seed_shop(engine)
    sent = {}
    now = [0.]
    monkeypatch.setattr(hosted_read_snapshots, 'monotonic', lambda: now[0])
    for path in REPEATED_READS:
        # The first read also settles one-time archive work.
        for _ in range(2):
            assert client.get(path, headers=auth).status_code == 200
        if path.startswith('/api/sales-ledger'):
            now[0] += 61  # Explicit date ranges have no time-based refresh.
        sent[path], status = _bytes_sent(engine, lambda path=path: client.get(path, headers=auth).status_code)
        assert status == 200
    print('\n'.join(f'repeat {path}: {value["rows"]} rows, {value["bytes"]} bytes' for path, value in sent.items()))
    # The change feed and the busy items, never the shop's rows.
    assert {path: value for path, value in sent.items() if value['rows'] > 15 or value['bytes'] > 1000} == {}


def test_concurrent_profit_reads_share_a_build_and_see_committed_expenses(cloud, signing_keys, monkeypatch):  # noqa: F811
    from anteroom.services import profit_and_loss

    client, engine = cloud
    alice = headers(signing_keys)
    bob = headers(signing_keys, BOB)
    path = '/api/business-expenses/profit-and-loss?start=2026-06-01&end=2026-11-29'
    _seed_shop(engine)
    assert client.get('/api/conversations', headers=alice).status_code == 200  # Finish the one-time archive.
    entered, checked, release = threading.Event(), threading.Event(), threading.Event()
    builds, checks = [], []
    original_report = profit_and_loss.report
    original_version = hosted_read_snapshots._version

    def report(db, *args, **kwargs):
        if db.user_id == USER_ID:
            builds.append(1)
            entered.set()
            assert release.wait(10)
        return original_report(db, *args, **kwargs)

    def version(context, name):
        result = original_version(context, name)
        if context.seller_id == USER_ID:
            checks.append(1)
            if len(checks) == 4:
                checked.set()
        return result

    monkeypatch.setattr(profit_and_loss, 'report', report)
    monkeypatch.setattr(hosted_read_snapshots, '_version', version)
    with ThreadPoolExecutor(4) as pool:
        futures = [pool.submit(client.get, path, headers=alice)]
        try:
            assert entered.wait(10)
            futures.extend(pool.submit(client.get, path, headers=alice) for _ in range(3))
            assert checked.wait(10)
            other = client.get(path, headers=bob)
            assert other.status_code == 200 and other.json() == []
        finally:
            release.set()
        responses = [future.result(timeout=10) for future in futures]
    assert all(response.status_code == 200 for response in responses)
    before = responses[0].json()
    assert before and all(response.json() == before for response in responses)
    assert builds == [1]
    expense = client.post('/api/business-expenses', headers=alice, json={
        'incurred_date': '2026-07-01', 'category': 'shipping_supplies', 'amount_cents': 1234,
    })
    assert expense.status_code == 201, expense.text
    updated = client.get(path, headers=alice)
    assert updated.status_code == 200
    usd = next(report for report in updated.json() if report['currency'] == 'USD')
    assert {'label': 'Operating Expenses', 'amount_cents': 1234} in usd['lines']
    assert client.get(path, headers=bob).json() == []


def test_photos_and_job_progress_rebuild_only_the_screens_that_show_them(cloud, signing_keys, monkeypatch):  # noqa: F811
    client, engine = cloud
    # Only changes count here, not the reads that also refresh on the clock.
    monkeypatch.setattr(hosted_read_snapshots, 'monotonic', lambda: 0.0)
    auth = headers(signing_keys)
    _seed_shop(engine)
    kept = ('/api/marketplace-sales/still-listed', *(path for name, path in WHOLE_SHOP_SNAPSHOTS if name != 'home'))
    shop_rows = []

    def count(_conn, cursor, statement, *_args):
        # Rows of the shop itself, not the feed or a new connection's role checks.
        if re.search(r'\bFROM (conversations|listings|listing_revisions|marketplace_listings|marketplace_sales)\b',
                     statement):
            shop_rows.append((cursor.rowcount, statement[:120]))

    # Two passes over every read: the first settles one-time archive work.
    for _ in range(2):
        for path in kept:
            assert client.get(path, headers=auth).status_code == 200
    event.listen(engine, 'after_cursor_execute', count)
    try:
        for topic in ('photos', 'jobs'):
            with Session(engine) as db:
                db.merge(SellerChange(user_id=USER_ID, topic=topic, changed_at=datetime.now(UTC)))
                db.commit()
            for path in kept:
                assert client.get(path, headers=auth).status_code == 200
                assert shop_rows == [], (topic, path, shop_rows)
    finally:
        event.remove(engine, 'after_cursor_execute', count)


def test_promotion_round_does_not_rebuild_inventory_snapshot(cloud, signing_keys):  # noqa: F811
    """Promotion rounds announce on `promotions`, never invalidating /api/conversations (#2984)."""
    from anteroom.models.listing_promotion import ListingPromotion
    from anteroom.models.promotion_automation import PromotionAutomation, PromotionRun
    from anteroom.services.hosted_database import SellerDatabaseSession

    client, engine = cloud
    auth = headers(signing_keys)
    now = datetime.now(UTC).replace(tzinfo=None)
    with Session(engine) as db:
        db.add(Conversation(user_id=USER_ID, id='p1', title='Vintage Tee', status='active'))
        db.add(PromotionAutomation(
            user_id=USER_ID, id='pa1', marketplace='poshmark', action='share',
            name='Closet share', enabled=True,
        ))
        db.commit()

    # Warm the inventory snapshot.
    assert client.get('/api/conversations', headers=auth).status_code == 200
    assert client.get('/api/conversations', headers=auth).status_code == 200

    # Simulate a completed promotion round writing PromotionRun + ListingPromotion.
    with SellerDatabaseSession(bind=engine, user_id=USER_ID) as db:
        db.add(PromotionRun(automation_id='pa1', started_at=now, finished_at=now, sent=1))
        db.add(ListingPromotion(
            batch_id='b1', conversation_id='p1', marketplace='poshmark', action='share',
            listing_id='posh-1', title='Vintage Tee', automation_id='pa1', state='sent',
            sent_at=now, expires_at=now + timedelta(minutes=10),
        ))
        db.commit()

    shop_queries = []

    def count(_conn, _cursor, statement, *_args):
        if re.search(r'\bFROM (conversations|listings|listing_revisions)\b', statement):
            shop_queries.append(statement[:120])

    event.listen(engine, 'after_cursor_execute', count)
    try:
        assert client.get('/api/conversations', headers=auth).status_code == 200
    finally:
        event.remove(engine, 'after_cursor_execute', count)
    assert shop_queries == [], shop_queries


def test_marketplace_sales_batches_and_reuses_hosted_snapshot(cloud, signing_keys):  # noqa: F811
    """GET /api/marketplace-sales batches item lookups and reuses seller_reads when unchanged (#2984)."""
    client, engine = cloud
    auth = headers(signing_keys)
    with Session(engine) as db:
        for i in range(6):
            db.add(Conversation(user_id=USER_ID, id=f's{i}', title=f'Item {i}', status='active'))
            db.add(MarketplaceSale(
                user_id=USER_ID, marketplace='ebay', order_id=f'ord-{i}', line_id='1',
                conversation_id=f's{i}', state='new', order_status='paid',
            ))
        db.commit()

    statements = []

    def listener(_conn, _cursor, statement, *_args):
        statements.append(statement)

    event.listen(engine, 'before_cursor_execute', listener)
    try:
        first = client.get('/api/marketplace-sales', headers=auth)
        assert first.status_code == 200
        assert len(first.json()['sales']) == 6
        # Batched reads: never one marketplace_listings query per sold item.
        ml_queries = [s for s in statements if 'FROM marketplace_listings' in s]
        assert len(ml_queries) <= 2, f'expected batched marketplace_listings read, got {len(ml_queries)}'

        statements.clear()
        second = client.get('/api/marketplace-sales', headers=auth)
        assert second.status_code == 200
        assert second.json() == first.json()
        sales_queries = [s for s in statements if 'FROM marketplace_sales' in s]
        assert sales_queries == [], f'expected warm snapshot hit, got {len(sales_queries)} sales queries'
    finally:
        event.remove(engine, 'before_cursor_execute', listener)


def test_still_listed_reuses_snapshot_past_one_minute(cloud, signing_keys, monkeypatch):  # noqa: F811
    """GET /api/marketplace-sales/still-listed keeps its cached snapshot well past 60s when unchanged (#3027)."""
    client, engine = cloud
    auth = headers(signing_keys)
    clock = [1000.0]
    monkeypatch.setattr(hosted_read_snapshots, 'monotonic', lambda: clock[0])

    assert client.get('/api/marketplace-sales/still-listed', headers=auth).status_code == 200

    statements = []

    def listener(_conn, _cursor, statement, *_args):
        statements.append(statement)

    event.listen(engine, 'before_cursor_execute', listener)
    try:
        # 2 minutes later with no sales/listings/settings changes: warm snapshot hit.
        clock[0] = 1120.0
        assert client.get('/api/marketplace-sales/still-listed', headers=auth).status_code == 200
        sales_queries = [s for s in statements if 'FROM marketplace_sales' in s]
        assert sales_queries == [], f'expected warm still_listed hit at +120s, got {len(sales_queries)}'

        # Past the 30-minute window TTL: refreshes from Postgres.
        clock[0] = 2801.0
        assert client.get('/api/marketplace-sales/still-listed', headers=auth).status_code == 200
        sales_queries = [s for s in statements if 'FROM marketplace_sales' in s]
        assert len(sales_queries) == 1
    finally:
        event.remove(engine, 'before_cursor_execute', listener)
