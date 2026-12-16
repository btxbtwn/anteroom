"""Seller-scoped automations and relisting on the web."""
import asyncio
from datetime import timedelta

from sqlalchemy.orm import Session

from test_hosted_drafts import BOB, cloud, headers  # noqa: F401
from test_seller_ownership import migration_engine  # noqa: F401
from test_seller_sessions import USER_ID, jwks, signing_keys  # noqa: F401
from anteroom.models.automation import Automation
from anteroom.models.background_task import BackgroundTask
from anteroom.models.conversation import utcnow
from anteroom.models.job import Job
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.services import automation_actions, hosted_automation_scheduler
from anteroom.services.hosted_context import for_seller
from anteroom.services.service_context import use


def item(client, auth, title, price):
    identity = client.post('/api/conversations', headers=auth, json={'title': title}).json()['id']
    response = client.put('/api/conversations/' + identity + '/listing', headers=auth, json={
        'listing': {'title': title, 'price': price}, 'expected_revision_id': ''})
    assert response.status_code == 200, response.text
    return identity


def task(identity, actions, **extra):
    return {'name': 'Markdown', 'timezone': 'UTC', 'schedule': {'kind': 'daily', 'time': '09:00'},
            'filters': {'conversation_ids': [identity]}, 'actions': actions, 'marketplaces': ['ebay'], **extra}


def test_web_automations_run_per_seller_and_only_propose_marketplace_writes(cloud, signing_keys):  # noqa: F811
    client, engine = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    coat, bobs = item(client, alice, 'Alice coat', 100), item(client, bob, 'Bob coat', 100)
    price = [{'type': 'price', 'mode': 'percent', 'value': 10, 'floor': 15, 'repeat': 'once'}]
    assert client.get('/api/automations').status_code == 401
    assert 'automations' in client.get('/api/runtime', headers=alice).json()['views']
    preview = client.post('/api/automations/preview', headers=alice, json=task(coat, price))
    assert preview.status_code == 200, preview.text
    assert preview.json()['count'] == 1
    # Another seller's item is not selectable.
    assert client.post('/api/automations/preview', headers=alice, json=task(bobs, price)).json()['count'] == 0
    created = client.post('/api/automations', headers=alice, json=task(coat, price, activate=True))
    assert created.status_code == 200, created.text
    delist = client.post('/api/automations', headers=alice, json=task(coat, [{'type': 'delist'}], activate=True)).json()
    bobs_task = client.post('/api/automations', headers=bob, json=task(bobs, price, activate=True)).json()
    assert [row['id'] for row in client.get('/api/automations', headers=bob).json()] == [bobs_task['id']]
    assert client.get('/api/errors', headers=alice).json() == []

    with Session(engine) as db:
        for identity in (created.json()['id'], delist['id']):
            db.get(Automation, identity).next_run_at = utcnow() - timedelta(minutes=1)
        db.commit()
    assert hosted_automation_scheduler.due_owners(engine) == [USER_ID]
    asyncio.run(hosted_automation_scheduler.run_owner(USER_ID))
    assert hosted_automation_scheduler.due_owners(engine) == []
    assert client.get('/api/conversations/' + coat + '/listing', headers=alice).json()['listing']['price'] == 90
    assert client.get('/api/conversations/' + bobs + '/listing', headers=bob).json()['listing']['price'] == 100
    # A draft is not live, so the delist task proposes nothing. Propose one as a run would.
    from anteroom.database import SessionLocal
    from anteroom.services import automations
    with use(for_seller(USER_ID)), SessionLocal() as db:
        automations.enqueue_approval(db, db.get(Automation, delist['id']), None, {'conversation_id': coat, 'title': 'Alice coat'},
                                     None, ['ebay'], 'delist')
        db.commit()
    approvals = client.get('/api/automations/approvals', headers=alice).json()
    assert [row['action'] for row in approvals] == ['delist']
    assert client.get('/api/automations/approvals', headers=bob).json() == []
    row = approvals[0]
    refused = client.post('/api/automations/approvals/' + row['id'] + '/approve', headers=alice, json={
        'confirm': True, 'action': row['action'], 'marketplaces': row['marketplaces'],
        'revision_id': row['revision_id'], 'review_token': row['review_token']})
    assert refused.status_code == 409
    assert client.post('/api/automations/approvals/bulk-approve', headers=alice, json={}).status_code == 409
    dismissed = client.post('/api/automations/approvals/' + row['id'] + '/dismiss', headers=alice)
    assert dismissed.status_code == 200, dismissed.text
    assert dismissed.json()['state'] == 'dismissed'
    assert client.get('/api/automations/approvals', headers=alice).json() == []
    assert client.post('/api/automations/approvals/' + row['id'] + '/dismiss', headers=bob).status_code == 404
    with Session(engine) as db:
        # Only the run's own job-log record, as on the Mac. No marketplace job was started.
        assert [(job.status, job.current_step) for job in db.query(Job)] == [('completed', 'automation')]


def test_web_regenerate_action_queues_the_sellers_draft_task(cloud, signing_keys, monkeypatch):  # noqa: F811
    client, engine = cloud
    alice = headers(signing_keys)
    coat = item(client, alice, 'Alice coat', 100)
    from anteroom.repositories.queries import ConversationRepo
    from anteroom.services import listing_provider
    monkeypatch.setattr(listing_provider, 'get_listing_provider', lambda: object())
    monkeypatch.setattr(ConversationRepo, 'get_photos', lambda self, conv_id: [object()])
    monkeypatch.setattr(automation_actions, 'IDLE_TIMEOUT_S', 0)
    from anteroom.services import background_tasks
    monkeypatch.setattr(background_tasks, 'draft_payload', lambda db, conv_id, *a: {'revision_id': '', 'photos': [], 'notes': '', 'text': '', 'attachments': []})
    with use(for_seller(USER_ID)):
        result = asyncio.run(automation_actions._regenerate(coat))
    assert result == {'ok': False, 'error': 'Regenerate was still running when this automation stopped waiting.'}
    with Session(engine) as db:
        assert [(row.conversation_id, row.kind, row.status) for row in db.query(BackgroundTask)] == [(coat, 'generate', 'queued')]


def test_web_run_due_relists_uses_the_signed_in_sellers_opt_in_rules(cloud, signing_keys):  # noqa: F811
    client, engine = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    coat = item(client, alice, 'Alice coat', 100)
    with Session(engine) as db:
        db.add(MarketplaceListing(
            user_id=USER_ID, conversation_id=coat, marketplace='poshmark', state='published',
            listing_id='5f0000000000000000000001',
            listing_url='https://poshmark.com/listing/5f0000000000000000000001',
            listed_at=utcnow() - timedelta(days=90),
            listed_price=100, inventory_observation={'has_active_offer': True},
        ))
        db.commit()

    run_path = '/api/automations/auto-relist/run'
    assert client.post(run_path).status_code == 401
    disabled = client.post(run_path, headers=alice)
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()['outcomes'] == []

    enabled = client.put('/api/automations/auto-relist/poshmark', headers=alice, json={
        'enabled': True, 'confirm': True,
    })
    assert enabled.status_code == 200, enabled.text
    response = client.post(run_path, headers=alice)
    assert response.status_code == 200, response.text
    (outcome,) = response.json()['outcomes']
    assert outcome['conversation_id'] == coat
    # A buyer offer no longer holds the relist back; with no marketplace
    # connected in the test, the delete itself is what fails.
    assert outcome['status'] == 'failed'
    (log,) = client.get('/api/automations/auto-relist/logs', headers=alice).json()['logs']
    assert log['conversation_id'] == coat
    assert log['status'] == 'failed'

    other_seller = client.post(run_path, headers=bob)
    assert other_seller.status_code == 200, other_seller.text
    assert other_seller.json()['outcomes'] == []


def test_web_draft_schedule_routes_are_served_and_seller_scoped(cloud, signing_keys):  # noqa: F811
    client, _engine = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    coat = item(client, alice, 'Alice coat', 100)
    path = '/api/conversations/' + coat + '/schedule'
    assert client.get(path).status_code == 401
    state = client.get(path, headers=alice)
    assert state.status_code == 200, state.text
    assert state.json()['ready_to_list'] is False
    # Another seller cannot see or change it.
    assert client.get(path, headers=bob).status_code == 404
    assert client.put(path + '/ready', headers=bob, json={'ready_to_list': True}).status_code == 404
    # A draft without photos is refused with the reason, not a missing route.
    refused = client.put(path + '/ready', headers=alice, json={'ready_to_list': True})
    assert refused.status_code == 400, refused.text
    assert 'not valid yet' in refused.json()['detail']
    unconfirmed = client.post(path, headers=alice, json={'publish_at': '2099-01-01T00:00:00Z', 'marketplaces': ['ebay']})
    assert unconfirmed.status_code == 400, unconfirmed.text
    assert client.delete(path, headers=alice).status_code == 200


def test_hosted_edit_unschedules_a_scheduled_draft(cloud, signing_keys):  # noqa: F811
    """Scheduled Draft Publishing: saving an edit on the web or iPhone
    unschedules the draft at once, so nothing still reads scheduled and the
    unreviewed revision never publishes."""
    from anteroom.models.listing import Listing
    from anteroom.routes.api_contract import DraftSchedule

    client, engine = cloud
    alice = headers(signing_keys)
    coat = item(client, alice, 'Alice coat', 100)
    path = '/api/conversations/' + coat + '/schedule'
    with Session(engine) as db:
        listing = db.get(Listing, coat)
        listing.ready_to_list = True
        listing.scheduled_publish_at = utcnow() + timedelta(days=1)
        listing.scheduled_marketplaces = ['poshmark']
        listing.scheduled_revision_id = listing.current_revision_id
        listing.scheduled_confirmed_at = utcnow()
        listing.scheduled_status = 'scheduled'
        revision = listing.current_revision_id
        db.commit()
    scheduled = DraftSchedule.model_validate(client.get(path, headers=alice).json())
    assert scheduled.scheduled_marketplaces == ['poshmark'] and scheduled.scheduled_publish_at

    saved = client.put('/api/conversations/' + coat + '/listing', headers=alice, json={
        'listing': {'title': 'Alice coat, edited', 'price': 100}, 'expected_revision_id': revision})
    assert saved.status_code == 200, saved.text
    after = DraftSchedule.model_validate(client.get(path, headers=alice).json())
    assert after.scheduled_publish_at is None and after.scheduled_marketplaces == []
    assert after.ready_to_list is True


def test_hosted_photo_mutations_unschedule_a_scheduled_draft(cloud, signing_keys, monkeypatch):  # noqa: F811
    """#2638: uploading, reordering, or deleting a photo (via either route, including
    when remove_photo_selections writes a new revision) unschedules a hosted draft."""
    import io
    from PIL import Image
    from anteroom.models.automation import ScheduledPublishLog
    from anteroom.models.listing import Listing
    from anteroom.routes.api_contract import DraftSchedule
    from anteroom.services import hosted_photos

    client, engine = cloud
    alice = headers(signing_keys)
    stored: dict[str, bytes] = {}

    def fake_storage(method, key, _token, data=None, **_kwargs):
        if method == 'POST':
            stored[key] = data
            return b''
        if method == 'DELETE':
            stored.pop(key, None)
            return b''
        return stored[key]

    monkeypatch.setattr(hosted_photos, 'storage_call', fake_storage)
    monkeypatch.setattr(hosted_photos, 'store_thumbnails', lambda *_a, **_kw: None)

    def jpeg_bytes(color):
        buf = io.BytesIO()
        Image.new('RGB', (40, 40), color).save(buf, format='JPEG')
        return buf.getvalue()

    coat = item(client, alice, 'Alice coat', 100)
    sched_path = f'/api/conversations/{coat}/schedule'

    def schedule_now():
        with Session(engine) as db:
            listing = db.get(Listing, coat)
            listing.ready_to_list = True
            listing.scheduled_publish_at = utcnow() + timedelta(days=1)
            listing.scheduled_marketplaces = ['poshmark']
            listing.scheduled_revision_id = listing.current_revision_id
            listing.scheduled_confirmed_at = utcnow()
            listing.scheduled_status = 'scheduled'
            listing.scheduled_error = None
            db.commit()

    def assert_unscheduled_for_photos():
        after = DraftSchedule.model_validate(client.get(sched_path, headers=alice).json())
        assert after.scheduled_publish_at is None
        assert after.scheduled_status is None
        assert after.scheduled_marketplaces == []
        assert after.ready_to_list is True
        with Session(engine) as db:
            log = (
                db.query(ScheduledPublishLog)
                .filter_by(conversation_id=coat, status='unscheduled')
                .order_by(ScheduledPublishLog.created_at.desc())
                .first()
            )
            assert log is not None
            assert 'Photos changed after scheduling' in (log.error or '')

    # Seed two photos first.
    p1 = client.post(f'/api/drafts/{coat}/photos', headers=alice, content=jpeg_bytes('red')).json()['id']
    p2 = client.post(f'/api/drafts/{coat}/photos', headers=alice, content=jpeg_bytes('blue')).json()['id']

    # 1. Uploading a photo unschedules.
    schedule_now()
    up = client.post(f'/api/drafts/{coat}/photos', headers=alice, content=jpeg_bytes('green'))
    assert up.status_code == 201, up.text
    p3 = up.json()['id']
    assert_unscheduled_for_photos()

    # 2. Reordering photos unschedules.
    schedule_now()
    reordered = client.patch(f'/api/conversations/{coat}/photos/order', headers=alice, json=[p3, p1, p2])
    assert reordered.status_code == 200, reordered.text
    assert_unscheduled_for_photos()

    # 3. Deleting a photo via /api/conversations/{id}/photos/{photo_id} (with marketplace_photos selection) unschedules.
    rev_id = client.get(f'/api/conversations/{coat}/listing', headers=alice).json()['current_revision_id']
    saved = client.put(
        f'/api/conversations/{coat}/listing',
        headers=alice,
        json={'expected_revision_id': rev_id, 'listing': {'title': 'Alice coat', 'price': 100, 'marketplace_photos': {'poshmark': [p3, p1]}}},
    )
    assert saved.status_code == 200, saved.text
    schedule_now()
    del_ws = client.delete(f'/api/conversations/{coat}/photos/{p3}', headers=alice)
    assert del_ws.status_code == 200, del_ws.text
    assert_unscheduled_for_photos()

    # 4. Deleting a photo via /api/drafts/{id}/photos/{photo_id} unschedules.
    schedule_now()
    del_draft = client.delete(f'/api/drafts/{coat}/photos/{p2}', headers=alice)
    assert del_draft.status_code == 204, del_draft.text
    assert_unscheduled_for_photos()


def test_web_draft_schedule_cadence_is_seller_scoped(cloud, signing_keys):  # noqa: F811
    client, _engine = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    path = '/api/automations/scheduled-drafts/cadence'
    assert client.get(path).status_code == 401
    saved = client.put(path, headers=alice, json={
        'daily_limit': 3,
        'window_start': '10:00',
        'window_end': '16:00',
        'weekdays': [0, 1, 2, 3, 4],
        'timezone': 'America/Chicago',
        'start_next_day': True,
    })
    assert saved.status_code == 200, saved.text
    assert saved.json()['configured'] is True
    assert saved.json()['daily_limit'] == 3

    # Another seller still sees unconfigured defaults, isolated by RLS.
    bob_view = client.get(path, headers=bob)
    assert bob_view.status_code == 200, bob_view.text
    assert bob_view.json()['configured'] is False
    assert bob_view.json()['daily_limit'] == 5


def test_web_auto_relist_cadence_and_scheduled_are_seller_scoped(cloud, signing_keys):  # noqa: F811
    client, _engine = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    cadence_path = '/api/automations/auto-relist/cadence'
    scheduled_path = '/api/automations/auto-relist/scheduled'
    assert client.get(cadence_path).status_code == 401
    assert client.get(scheduled_path).status_code == 401

    saved = client.put(cadence_path, headers=alice, json={
        'enabled': True,
        'window_start': '10:00',
        'window_end': '16:00',
        'weekdays': [0, 1, 2, 3, 4],
        'timezone': 'America/Chicago',
        'start_next_day': False,
    })
    assert saved.status_code == 200, saved.text
    assert saved.json()['configured'] is True
    assert saved.json()['enabled'] is True
    assert saved.json()['window_start'] == '10:00'

    bob_view = client.get(cadence_path, headers=bob)
    assert bob_view.status_code == 200, bob_view.text
    assert bob_view.json()['configured'] is False
    assert bob_view.json()['enabled'] is False

    bob_sched = client.get(scheduled_path, headers=bob)
    assert bob_sched.status_code == 200, bob_sched.text
    assert bob_sched.json()['scheduled'] == []
