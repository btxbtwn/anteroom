from sqlalchemy.orm import Session

from test_hosted_drafts import BOB, cloud, headers  # noqa: F401
from test_seller_ownership import migration_engine  # noqa: F401
from test_seller_sessions import USER_ID, jwks, signing_keys  # noqa: F401
from anteroom.models.background_task import BackgroundTask
from anteroom.models.conversation import Conversation


def test_reviewed_bulk_delete_removes_only_owned_unsent_idle_drafts(cloud, signing_keys):  # noqa: F811
    client, engine = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)

    def item(auth, title):
        return client.post('/api/conversations', headers=auth, json={'title': title}).json()['id']

    first, busy, sent, stale = (item(alice, name) for name in ('First', 'Busy', 'Sent', 'Stale'))
    foreign = item(bob, 'Bob private coat')
    with Session(engine) as db:
        db.get(Conversation, sent).status = 'active'
        task = BackgroundTask(user_id=USER_ID, conversation_id=busy, kind='chat', payload={})
        db.add(task)
        db.commit()
        task_id = task.id
    endpoint = '/api/listings/bulk-delete'
    request = {'conversation_ids': [first, busy, sent, stale, foreign]}
    assert client.post(endpoint + '/preview', json=request).status_code == 401
    preview = client.post(endpoint + '/preview', headers=alice, json=request)
    assert preview.status_code == 200, preview.text
    assert 'Bob private coat' not in preview.text
    rows = {row['conversation_id']: row for row in preview.json()['rows']}
    assert rows[first]['review_token'] and not rows[first]['skip_reason']
    assert rows[stale]['review_token']
    for skipped in (busy, sent, foreign):
        assert rows[skipped]['skip_reason'] and rows[skipped]['review_token'] is None
    reviewed = [{'conversation_id': key, 'review_token': rows[key]['review_token']} for key in (first, stale)]
    assert client.post(endpoint + '/delete', headers=alice, json={'rows': reviewed}).status_code == 400
    assert client.post(endpoint + '/delete', headers=bob, json={'rows': reviewed, 'confirm': True}).json()['deleted'] == []
    assert client.patch('/api/conversations/' + stale, headers=alice, json={'title': 'Renamed'}).status_code == 200
    with Session(engine) as db:
        db.get(BackgroundTask, task_id).status = 'cancelled'
        db.commit()
    forged = [*reviewed, {'conversation_id': busy, 'review_token': '0' * 64}]
    result = client.post(endpoint + '/delete', headers=alice, json={'rows': forged, 'confirm': True})
    assert result.status_code == 200, result.text
    assert result.json()['deleted'] == [first]
    assert {row['conversation_id'] for row in result.json()['skipped']} == {stale, busy}
    assert client.get('/api/conversations/' + first, headers=alice).status_code == 404
    for kept in (busy, sent, stale):
        assert client.get('/api/conversations/' + kept, headers=alice).status_code == 200
    assert client.get('/api/conversations/' + foreign, headers=bob).status_code == 200
    assert 'bulk_delete' in client.get('/api/runtime', headers=alice).json()['features']


def test_an_edited_draft_can_be_deleted_alone_or_in_bulk(cloud, signing_keys):  # noqa: F811
    from anteroom.models.listing_evidence import ListingCorrection

    client, engine = cloud
    alice = headers(signing_keys)
    single, bulk = (client.post('/api/conversations', headers=alice, json={'title': name}).json()['id']
                    for name in ('Edited single', 'Edited bulk'))
    with Session(engine) as db:
        # An editor save records the seller's correction against the draft.
        for identity in (single, bulk):
            db.add(ListingCorrection(user_id=USER_ID, conversation_id=identity, revision_id='r1', category_path='',
                                     brand='Levi', changes={'brand': {'before': 'Levis', 'after': 'Levi'}}))
        db.commit()
    removed = client.delete('/api/conversations/' + single, headers=alice)
    assert removed.status_code == 200, removed.text
    endpoint = '/api/listings/bulk-delete'
    preview = client.post(endpoint + '/preview', headers=alice, json={'conversation_ids': [bulk]}).json()['rows'][0]
    result = client.post(endpoint + '/delete', headers=alice, json={
        'rows': [{'conversation_id': bulk, 'review_token': preview['review_token']}], 'confirm': True})
    assert result.status_code == 200, result.text
    assert result.json()['deleted'] == [bulk]
    for identity in (single, bulk):
        assert client.get('/api/conversations/' + identity, headers=alice).status_code == 404
    with Session(engine) as db:
        assert db.query(ListingCorrection).filter(ListingCorrection.conversation_id.in_([single, bulk])).count() == 0


def test_previously_listed_unlisted_and_failed_drafts_can_be_deleted_on_hosted(cloud, signing_keys):  # noqa: F811
    import json
    from anteroom.models.diagnostics import DiagnosticRun, FieldObservation
    from anteroom.models.fill_log import FillLogEntry
    from anteroom.models.job import Job, JobEvent
    from anteroom.models.marketplace_listing import MarketplaceListing

    client, engine = cloud
    alice = headers(signing_keys)
    unlisted_single = client.post('/api/conversations', headers=alice, json={'title': 'Unlisted jacket'}).json()['id']
    unlisted_bulk = client.post('/api/conversations', headers=alice, json={'title': 'Failed draft coat'}).json()['id']

    with Session(engine) as db:
        # 1. Previously listed on eBay, then unlisted (conv.status still 'active' prior to list reconciliation),
        # with full job/diagnostic/fill-log history.
        conv = db.get(Conversation, unlisted_single)
        conv.status = 'active'
        conv.notes = json.dumps({
            'marketplaceDelists': {'ebay': {'state': 'deleted', 'listing_id': '123456789012'}},
        })
        job = Job(user_id=USER_ID, conversation_id=unlisted_single, approved_revision_id='r1',
                  listing_snapshot={}, status='completed')
        db.add(job)
        db.flush()
        db.add(JobEvent(user_id=USER_ID, job_id=job.id, event_type='completed', payload={'ok': True}))
        db.add(FillLogEntry(user_id=USER_ID, job_id=job.id, conversation_id=unlisted_single,
                            step='fill', marketplace='ebay', field='title', status='filled'))
        diag = DiagnosticRun(user_id=USER_ID, job_id=job.id, observation_id='obs-1',
                             step='fill', collector_version='1', mode='direct')
        db.add(diag)
        db.flush()
        db.add(FieldObservation(user_id=USER_ID, diagnostic_run_id=diag.id, observation_id='obs-1', label='Title'))
        db.add(MarketplaceListing(user_id=USER_ID, conversation_id=unlisted_single, marketplace='ebay',
                                  state='not_saved', job_id=job.id))

        # 2. Failed publish that left a private eBay draft behind.
        failed_job = Job(user_id=USER_ID, conversation_id=unlisted_bulk, approved_revision_id='r2',
                         listing_snapshot={}, status='failed', last_error='Publish failed')
        db.add(failed_job)
        db.flush()
        db.add(MarketplaceListing(user_id=USER_ID, conversation_id=unlisted_bulk, marketplace='ebay',
                                  state='draft', draft_url='https://www.ebay.com/sl/draft/999', job_id=failed_job.id))
        db.commit()

    # Single delete succeeds and reports the deleted job.
    removed = client.delete('/api/conversations/' + unlisted_single, headers=alice)
    assert removed.status_code == 200, removed.text
    assert removed.json()['deleted_jobs'] == 1
    assert client.get('/api/conversations/' + unlisted_single, headers=alice).status_code == 404

    # Bulk preview allows the private-draft item and warns about the private marketplace draft.
    endpoint = '/api/listings/bulk-delete'
    row = client.post(endpoint + '/preview', headers=alice, json={'conversation_ids': [unlisted_bulk]}).json()['rows'][0]
    assert row['skip_reason'] is None and row['review_token']
    assert 'private draft' in (row['warning'] or '').lower()
    assert 'eBay' in (row['warning'] or '')

    result = client.post(endpoint + '/delete', headers=alice, json={
        'rows': [{'conversation_id': unlisted_bulk, 'review_token': row['review_token']}], 'confirm': True,
    })
    assert result.status_code == 200, result.text
    assert result.json()['deleted'] == [unlisted_bulk]
    assert client.get('/api/conversations/' + unlisted_bulk, headers=alice).status_code == 404


def test_sold_items_are_blocked_and_recheck_stops_newly_sold_or_live_items(cloud, signing_keys):  # noqa: F811
    from anteroom.models.job import Job
    from anteroom.models.marketplace_listing import MarketplaceListing
    from anteroom.models.marketplace_sale import MarketplaceSale

    client, engine = cloud
    alice = headers(signing_keys)
    sold_draft = client.post('/api/conversations', headers=alice, json={'title': 'Multi-qty partial sale'}).json()['id']
    becomes_sold = client.post('/api/conversations', headers=alice, json={'title': 'Sells during review'}).json()['id']
    becomes_live = client.post('/api/conversations', headers=alice, json={'title': 'Goes live during review'}).json()['id']
    becomes_busy = client.post('/api/conversations', headers=alice, json={'title': 'Starts job during review'}).json()['id']

    with Session(engine) as db:
        # Row still says 'draft' (e.g. stock left), but a paid sale exists -> hard block.
        db.add(MarketplaceSale(user_id=USER_ID, conversation_id=sold_draft, marketplace='ebay',
                               order_id='ord-1', line_id='line-1', order_status='paid'))
        db.commit()

    # Single delete blocks sold item and preserves sale record.
    refused = client.delete('/api/conversations/' + sold_draft, headers=alice)
    assert refused.status_code == 409, refused.text
    assert 'sales' in refused.json()['detail'].lower()

    # Bulk preview blocks sold_draft, allows the other three.
    endpoint = '/api/listings/bulk-delete'
    preview = client.post(endpoint + '/preview', headers=alice, json={
        'conversation_ids': [sold_draft, becomes_sold, becomes_live, becomes_busy],
    })
    assert preview.status_code == 200, preview.text
    rows = {row['conversation_id']: row for row in preview.json()['rows']}
    assert rows[sold_draft]['review_token'] is None and 'sales' in rows[sold_draft]['skip_reason'].lower()
    for cid in (becomes_sold, becomes_live, becomes_busy):
        assert rows[cid]['review_token'] and rows[cid]['skip_reason'] is None

    # Between review and final confirmation, each item changes state.
    with Session(engine) as db:
        db.add(MarketplaceSale(user_id=USER_ID, conversation_id=becomes_sold, marketplace='poshmark',
                               order_id='ord-2', line_id='line-2', order_status='paid'))
        db.add(MarketplaceListing(user_id=USER_ID, conversation_id=becomes_live, marketplace='ebay',
                                  state='published', listing_id='live-99',
                                  listing_url='https://www.ebay.com/itm/123456789012'))
        db.add(Job(user_id=USER_ID, conversation_id=becomes_busy, approved_revision_id='r',
                   listing_snapshot={}, status='dispatched'))
        db.commit()

    result = client.post(endpoint + '/delete', headers=alice, json={
        'rows': [{'conversation_id': cid, 'review_token': rows[cid]['review_token']}
                 for cid in (becomes_sold, becomes_live, becomes_busy)],
        'confirm': True,
    })
    assert result.status_code == 200, result.text
    assert result.json()['deleted'] == []
    reasons = {entry['conversation_id']: entry['reason'] for entry in result.json()['skipped']}
    assert 'sales' in reasons[becomes_sold].lower()
    assert 'eBay' in reasons[becomes_live]
    assert 'job' in reasons[becomes_busy].lower()

    with Session(engine) as db:
        assert db.query(MarketplaceSale).filter_by(conversation_id=sold_draft).count() == 1
        assert db.query(MarketplaceSale).filter_by(conversation_id=becomes_sold).count() == 1
