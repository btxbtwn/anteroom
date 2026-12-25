"""The shared editor's actual HTTP contracts run under two seller identities."""
import io

import pytest
from PIL import Image
from sqlalchemy import event
from sqlalchemy.orm import Session

from test_hosted_drafts import BOB, cloud, headers  # noqa: F401
from test_hosted_native_forms import with_choice_lists
from test_seller_ownership import migration_engine  # noqa: F401
from test_seller_sessions import USER_ID, jwks, signing_keys  # noqa: F401
from anteroom.models.conversation import Photo
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.seller_change import SellerChange
from anteroom.services import hosted_photos


def test_hosted_save_reuses_current_revision_and_still_notifies_seller(cloud, signing_keys):  # noqa: F811
    client, engine = cloud
    auth = headers(signing_keys)
    identity = client.post('/api/conversations', headers=auth, json={'title': 'Coat'}).json()['id']
    path = f'/api/conversations/{identity}/listing'
    first = client.put(path, headers=auth, json={
        'expected_revision_id': '', 'listing': {'title': 'Coat', 'price': 40},
    })
    assert first.status_code == 200, first.text
    saved = first.json()
    with Session(engine) as db:
        current = db.get(Listing, identity)
        current.validation_status = 'error'
        current.scheduled_status = 'scheduled'
        current.scheduled_revision_id = saved['revision_id']
        db.commit()
        previous_updated_at = current.updated_at
        previous_change = db.get(SellerChange, (USER_ID, 'listings')).changed_at

    second = client.put(path, headers=auth, json={
        'expected_revision_id': saved['revision_id'], 'listing': {**saved['listing'], 'price': 40.0},
    })
    assert second.status_code == 200, second.text
    assert second.json() == saved
    with Session(engine) as db:
        current = db.get(Listing, identity)
        assert current.updated_at > previous_updated_at
        assert current.validation_status is None
        # #2309: a no-op save keeps the publish schedule intact.
        assert current.scheduled_status == 'scheduled'
        assert db.get(SellerChange, (USER_ID, 'listings')).changed_at > previous_change
        assert db.query(ListingRevision).filter_by(conversation_id=identity).count() == 1

    changed = client.put(path, headers=auth, json={
        'expected_revision_id': saved['revision_id'], 'listing': {**saved['listing'], 'price': 50},
    })
    assert changed.status_code == 200, changed.text
    assert changed.json()['revision_id'] != saved['revision_id']
    with Session(engine) as db:
        current = db.get(Listing, identity)
        assert current.scheduled_status != 'scheduled'
    assert client.get(path, headers=auth).json()['revision_count'] == 2
    assert client.put(path, headers=auth, json={
        'expected_revision_id': saved['revision_id'], 'listing': changed.json()['listing'],
    }).status_code == 409


def test_hosted_revision_history_reads_only_summary_fields(cloud, signing_keys):  # noqa: F811
    client, engine = cloud
    auth = headers(signing_keys)
    identity = client.post('/api/conversations', headers=auth, json={'title': 'Coat'}).json()['id']
    path = f'/api/conversations/{identity}'
    with Session(engine) as db:
        db.add_all([
            ListingRevision(id='earlier', conversation_id=identity, user_id=USER_ID, source='import',
                            parent_revision_id='missing', listing_json={'description': 'x' * 100_000}),
            ListingRevision(id='later', conversation_id=identity, user_id=USER_ID, source='user_form',
                            parent_revision_id='earlier', listing_json={'title': 'Coat'}),
        ])
        db.commit()

    statements = []

    def capture(_conn, cursor, statement, *_args):
        if 'FROM listing_revisions' in statement:
            statements.append((statement, len(cursor.description)))

    event.listen(engine, 'after_cursor_execute', capture)
    try:
        response = client.get(f'{path}/revisions', headers=auth)
    finally:
        event.remove(engine, 'after_cursor_execute', capture)
    assert response.status_code == 200, response.text
    assert [(row['id'], row['source'], row['parent_revision_id'], row['title']) for row in response.json()] == [
        ('later', 'user_form', 'earlier', 'Coat'),
        ('earlier', 'import', None, ''),
    ]
    assert len(statements) == 1
    statement, columns = statements[0]
    assert 'listing_revisions.listing_json' not in statement
    assert columns == 5
    assert client.get(f'{path}/revisions', headers=headers(signing_keys, BOB)).status_code == 404


@pytest.mark.parametrize('enabled', [True, False])
def test_mercari_minimum_edit_and_clear_preserve_legacy_toggle(cloud, signing_keys, enabled):  # noqa: F811
    client, _engine = cloud
    auth = headers(signing_keys)
    identity = client.post('/api/conversations', headers=auth, json={'title': 'Coat'}).json()['id']
    path = f'/api/conversations/{identity}/listing'
    listing = {'title': 'Coat', 'price': 40, 'mercari_specifics': {'smartPricing': enabled}}
    revision_id = ''
    for smart, expected in (
        (enabled, enabled),
        ({'minimumPrice': 21.25}, {'enabled': enabled, 'minimumPrice': 21.25}),
        ({'enabled': enabled, 'minimumPrice': None}, {'enabled': enabled, 'minimumPrice': None}),
    ):
        listing['mercari_specifics']['smartPricing'] = smart
        response = client.put(path, headers=auth, json={'expected_revision_id': revision_id, 'listing': listing})
        assert response.status_code == 200, response.text
        revision_id = response.json()['revision_id']
        saved = client.get(path, headers=auth).json()['listing']
        assert saved['mercari_specifics']['smartPricing'] == expected
        assert saved['price'] == 40


def test_manual_general_changes_follow_across_marketplaces_and_keep_own_edits(cloud, signing_keys):  # noqa: F811
    from anteroom.services.seller_overrides import MARKETPLACES

    client, _engine = cloud
    auth = headers(signing_keys)
    identity = client.post('/api/conversations', headers=auth, json={'title': 'Manual test'}).json()['id']
    path = f'/api/conversations/{identity}/listing'
    listing = {'title': 'Old title', 'description': 'Old description', 'brand': 'Hanes', 'price': 25,
               **{f'{m}_specifics': {'title': 'Old title'} for m in MARKETPLACES}}
    first = client.put(path, headers=auth, json={'expected_revision_id': '', 'listing': listing})
    assert first.status_code == 200
    listing = first.json()['listing']
    listing['title'] = 'New title'
    second = client.put(path, headers=auth, json={'expected_revision_id': first.json()['revision_id'], 'listing': listing})
    assert second.status_code == 200
    saved = second.json()['listing']
    for market in MARKETPLACES:
        assert saved.get(f'{market}_specifics', {}).get('title', saved['title']) == 'New title'
    saved['poshmark_specifics'] = {**saved.get('poshmark_specifics', {}), 'title': 'My Poshmark title'}
    third = client.put(path, headers=auth, json={'expected_revision_id': second.json()['revision_id'], 'listing': saved})
    assert third.status_code == 200
    saved = third.json()['listing']
    saved['title'] = 'Another general title'
    fourth = client.put(path, headers=auth, json={'expected_revision_id': third.json()['revision_id'], 'listing': saved})
    assert fourth.status_code == 200
    assert fourth.json()['listing']['poshmark_specifics']['title'] == 'My Poshmark title'


@pytest.mark.parametrize(('quantity', 'expected'), [(1, 'sold'), (3, 'active')])
def test_paid_sales_reconcile_hosted_inventory_status(cloud, signing_keys, quantity, expected):  # noqa: F811
    from datetime import datetime

    from anteroom.models.conversation import Conversation
    from anteroom.models.marketplace_sale import MarketplaceSale

    client, engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Recent eBay sale',
        'notes': '{"vendooStatus":"active"}'}).json()['id']
    with Session(engine) as db:
        db.get(Conversation, identity).status = 'active'
        db.add(ListingRevision(conversation_id=identity, user_id=USER_ID, source='agent',
            inventory_quantity=quantity, listing_json={'title': 'Recent eBay sale', 'quantity': quantity}))
        db.add(MarketplaceSale(user_id=USER_ID, conversation_id=identity, marketplace='ebay',
            order_id='recent-order', line_id='recent-line', quantity=1, sold_at=datetime.now()))
        db.commit()
    summary = client.get('/api/conversations', headers=alice).json()[0]
    assert summary['status'] == expected
    assert bool(summary['settled_at']) == (expected == 'sold')
    assert client.get(f'/api/conversations/{identity}', headers=alice).json()['status'] == expected
    assert client.get('/api/conversations', headers=headers(signing_keys, BOB)).json() == []
    with Session(engine) as db:
        assert db.get(Conversation, identity).status == expected


def test_missing_sale_badge_matches_ledger_and_clears_after_correction(cloud, signing_keys):  # noqa: F811
    from datetime import datetime

    from anteroom.models.conversation import Conversation
    from anteroom.models.marketplace_sale import MarketplaceSale

    client, engine = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Sold coat'}).json()['id']
    with Session(engine) as db:
        db.get(Conversation, identity).status = 'sold'
        sale = MarketplaceSale(user_id=USER_ID, conversation_id=identity, marketplace='ebay',
            order_id='badge-order', line_id='coat', sold_at=datetime.now(), quantity=1,
            financials={'currency': 'USD', 'item_revenue': '40', 'shipping_credit': '0',
                        'refunds': '0', 'shipping_cost': '4', 'item_cost': '5'})
        db.add(sale)
        db.commit()
        sale_id = sale.id
    summary = client.get('/api/conversations', headers=alice).json()[0]
    assert summary['status'] == 'sold'
    assert summary['missing_sale_data'] == ['fees']
    assert client.get(f'/api/conversations/{identity}', headers=alice).json()['missing_sale_data'] == ['fees']
    assert client.get('/api/conversations', headers=bob).json() == []
    assert client.get(f'/api/conversations/{identity}', headers=bob).status_code == 404
    with Session(engine) as db:
        sale = db.get(MarketplaceSale, sale_id)
        sale.financials = {**sale.financials, 'fees': '8'}
        db.commit()
    assert client.get('/api/conversations', headers=alice).json()[0]['missing_sale_data'] == []
    assert client.get(f'/api/conversations/{identity}', headers=alice).json()['missing_sale_data'] == []


def test_generated_category_provenance_does_not_block_editor_refresh(cloud, signing_keys):  # noqa: F811
    client, engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'New draft'}).json()['id']
    with Session(engine) as db:
        revision = ListingRevision(conversation_id=identity, user_id=USER_ID, source='agent', listing_json={
            'title': 'Generated coat',
            'direct_category_ids': {'ebay': '123', 'ebay_path': 'Clothing > Coats', 'query': 'coat search provenance'},
        })
        db.add(revision)
        db.flush()
        revision_id = revision.id
        db.add(Listing(conversation_id=identity, user_id=USER_ID, current_revision_id=revision_id))
        db.commit()
    path = '/api/conversations/' + identity
    for suffix in ['/listing', '/revisions/' + revision_id]:
        response = client.get(path + suffix, headers=alice)
        assert response.status_code == 200, response.text
        fields = response.json()['listing']
        assert fields['title'] == 'Generated coat'
        assert fields['direct_category_ids'] == {'ebay': '123', 'ebay_path': 'Clothing > Coats'}
    rejected = client.put(path + '/listing', headers=alice, json={
        'listing': {'direct_category_ids': {'query': 'client-supplied provenance'}},
        'expected_revision_id': revision_id,
    })
    assert rejected.status_code == 422


def test_poshmark_category_choice_saves_and_reloads_its_native_form(cloud, signing_keys):  # noqa: F811
    client, _engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Coat'}).json()['id']
    path = '/api/conversations/' + identity
    initial = client.put(path + '/listing', headers=alice, json={'listing': {'title': 'Coat'}, 'expected_revision_id': ''})
    assert initial.status_code == 200, initial.text
    form_path = path + '/native-marketplaces/poshmark/form'
    response = client.get(form_path, headers=alice)
    assert response.status_code == 200, response.text
    category = next(row for row in with_choice_lists(client, response.json(), alice)['fields']
                    if row['path'] == 'direct_category_ids.poshmark')
    picked = next(iter(category['option_values'].values()))
    payload = {'title': 'Coat', 'direct_category_ids': {'poshmark': picked}}
    saved = client.put(path + '/listing', headers=alice, json={'listing': payload, 'expected_revision_id': initial.json()['revision_id']})
    assert saved.status_code == 200, saved.text
    assert client.get(path + '/listing', headers=alice).json()['listing']['direct_category_ids']['poshmark'] == picked
    refreshed = client.get(form_path, headers=alice)
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()['category_id'] == picked


def test_full_editor_saves_history_and_preserves_existing_draft(cloud, signing_keys):  # noqa: F811
    client, engine = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    old = client.post('/api/drafts', headers=alice, json={'title': 'Coat', 'notes': 'Keep every measurement'}).json()
    path = '/api/conversations/' + old['id']
    assert client.get(path, headers=alice).json()['notes'] == 'Keep every measurement'
    assert client.get('/api/conversations', headers=bob).json() == []
    for suffix in ['', '/listing', '/messages', '/activity', '/photos', '/revisions', '/marketplace-listings']:
        assert client.get(path + suffix, headers=bob).status_code == 404
        assert client.get(path + suffix).status_code == 401
    fields = {'title': 'Wool coat', 'description': 'Checked', 'price': 42, 'quantity': 2, 'brand': 'Pendleton'}
    saved = client.put(path + '/listing', headers=alice, json={'listing': fields, 'expected_revision_id': ''})
    assert saved.status_code == 200, saved.text
    summary = client.get('/api/conversations', headers=alice).json()[0]
    assert summary['price'] == 42
    assert summary['quantity'] == 2
    assert 'notes' not in summary
    first = saved.json()['revision_id']
    # The values the seller just set come back as theirs, so the editor keeps them apart from followers (#2007).
    assert saved.json()['listing'] == {**fields, 'seller_fields': ['brand', 'description', 'price', 'title']}
    assert client.put(path + '/listing', headers=alice, json={'listing': fields, 'expected_revision_id': ''}).status_code == 409
    second = client.put(path + '/listing', headers=alice, json={'listing': {**fields, 'price': 44}, 'expected_revision_id': first}).json()['revision_id']
    history = client.get(path + '/revisions', headers=alice).json()
    assert len(history) == 2
    restored = client.post(path + '/revisions/' + first + '/restore', headers=alice, json={'expected_revision_id': second})
    assert restored.status_code == 200, restored.text
    assert client.get(path + '/listing', headers=alice).json()['listing']['price'] == 42
    assert client.get(path + '/revisions/' + first, headers=bob).status_code == 404
    with Session(engine) as db:
        row = db.get(ListingRevision, first)
        assert row.user_id == USER_ID
        assert row.inventory_quantity == 2
    assert client.get(path, headers=alice).json()['notes'] == 'Keep every measurement'


def test_revision_and_operational_id_injection_is_refused(cloud, signing_keys):  # noqa: F811
    client, engine = cloud
    alice = headers(signing_keys)
    first = client.post('/api/conversations', headers=alice, json={'title': 'One'}).json()['id']
    second = client.post('/api/conversations', headers=alice, json={'title': 'Two'}).json()['id']
    path = '/api/conversations/' + first
    for fields in [{'user_id': BOB}, {'ebay_specifics': {'listing_id': 'another'}}, {'direct_category_ids': {'user_id': BOB}}, {'poshmark_specifics': {'cookie': 'secret'}}]:
        assert client.put(path + '/listing', headers=alice, json={'listing': fields, 'expected_revision_id': ''}).status_code == 422
    saved = client.put('/api/conversations/' + second + '/listing', headers=alice, json={'listing': {'title': 'Other'}, 'expected_revision_id': ''}).json()
    revision_id = saved['revision_id']
    assert client.get(path + '/revisions/' + revision_id, headers=alice).status_code == 404
    assert client.post(path + '/revisions/' + revision_id + '/restore', headers=alice, json={'expected_revision_id': ''}).status_code == 404
    # Legacy soft references cannot expose another conversation's revision,
    # even when it belongs to the same seller.
    with Session(engine) as db:
        db.add(Listing(user_id=USER_ID, conversation_id=first, current_revision_id=revision_id))
        db.commit()
    assert client.get(path + '/listing', headers=alice).json()['listing']['title'] == 'One'
    assert client.put(path + '/listing', headers=alice, json={'listing': {'title': 'Changed'}, 'expected_revision_id': revision_id}).status_code == 409


def test_account_preferences_do_not_share_settings(cloud, signing_keys):  # noqa: F811
    client, _ = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    assert client.put('/api/settings/ui', headers=alice, json={'theme': 'light', 'jev_field_review': True}).status_code == 200
    assert client.put('/api/settings/ui', headers=alice, json={'listing_names': 'sku'}).status_code == 200
    assert client.get('/api/settings/ui', headers=alice).json()['theme'] == 'light'
    assert client.get('/api/settings/ui', headers=bob).json()['theme'] == 'system'
    assert client.get('/api/settings/ui', headers=alice).json()['jev_field_review'] is True
    assert client.get('/api/settings/ui', headers=bob).json()['jev_field_review'] is False
    assert client.put('/api/settings/ui', headers=alice, json={'vendoo_enabled': True}).status_code == 422
    assert client.put('/api/settings/ui', headers=alice, json={'user_id': BOB}).status_code == 422


def test_shared_photo_contract_remains_private(cloud, signing_keys, monkeypatch):  # noqa: F811
    client, engine = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Coat'}).json()['id']
    stored = {}
    def storage(method, key, token, data=None, **_kw):
        assert key.startswith(USER_ID + '/' + identity + '/')
        assert token == alice['Authorization'].partition(' ')[2]
        if method == 'POST':
            stored[key] = data
        if method == 'DELETE':
            # Storage deletes a photo together with its kept thumbnails.
            for name in hosted_photos.with_renditions(key):
                stored.pop(name, None)
        return stored.get(key, b'')
    monkeypatch.setattr(hosted_photos, 'storage_call', storage)
    image = io.BytesIO()
    Image.new('RGB', (200, 100), 'red').save(image, 'JPEG')
    uploaded = client.post('/api/drafts/' + identity + '/photos', headers=alice, content=image.getvalue())
    assert uploaded.status_code == 201, uploaded.text
    photo = uploaded.json()['id']
    path = '/api/conversations/' + identity + '/photos'
    cover_url = client.get('/api/conversations', headers=alice).json()[0]['cover_photo_url']
    assert cover_url.startswith('/api/photos/' + photo + '/thumb?size=96&v=')
    rows = client.get(path, headers=alice).json()
    assert rows[0]['id'] == photo
    selection = {'title': 'My coat', 'marketplace_photos': {'poshmark': [photo]}}
    saved = client.put('/api/conversations/' + identity + '/listing', headers=alice,
                       json={'listing': selection, 'expected_revision_id': ''})
    assert saved.status_code == 200, saved.text
    other = client.post('/api/conversations', headers=bob, json={'title': 'Bob item'}).json()['id']
    assert client.put('/api/conversations/' + other + '/listing', headers=bob,
                      json={'listing': selection, 'expected_revision_id': ''}).status_code == 422
    assert client.get(rows[0]['url'], headers=alice).status_code == 200
    assert client.get(rows[0]['url'], headers=bob).status_code == 404
    assert client.get('/api/photos/' + photo + '/thumb', headers=bob).status_code == 404
    thumb = client.get('/api/photos/' + photo + '/thumb?size=96', headers=alice)
    assert thumb.status_code == 200
    with Image.open(io.BytesIO(thumb.content)) as result:
        assert result.size == (96, 48)
    assert client.patch(path + '/order', headers=alice, json=[photo]).status_code == 200
    assert client.patch(path + '/order', headers=alice, json=[photo, photo]).status_code == 422
    assert client.patch(path + '/order', headers=bob, json=[photo]).status_code == 404
    assert client.delete(path + '/' + photo, headers=bob).status_code == 404
    assert client.delete(path + '/' + photo, headers=alice).status_code == 200
    listing_path = '/api/conversations/' + identity + '/listing'
    remaining = client.get(listing_path, headers=alice).json()
    assert remaining['listing']['marketplace_photos']['poshmark'] == []
    assert client.put(listing_path, headers=alice, json={'listing': remaining['listing'],
        'expected_revision_id': remaining['current_revision_id']}).status_code == 200
    with Session(engine) as db:
        assert db.get(Photo, photo) is None
    assert stored == {}


def test_photo_edits_preserve_private_original_and_reset_after_reload(cloud, signing_keys, monkeypatch):  # noqa: F811
    client, engine = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Photo editing'}).json()['id']
    stored = {}

    def storage(method, key, token, data=None, **_kw):
        assert key.startswith(f'{USER_ID}/{identity}/')
        assert token == alice['Authorization'].partition(' ')[2]
        if method == 'POST':
            stored[key] = data
        if method == 'DELETE':
            for name in hosted_photos.with_renditions(key):
                stored.pop(name, None)
        return stored.get(key, b'')

    monkeypatch.setattr(hosted_photos, 'storage_call', storage)
    image = io.BytesIO()
    Image.new('RGB', (200, 100), 'red').save(image, 'JPEG')
    uploaded = client.post(f'/api/drafts/{identity}/photos', headers=alice, content=image.getvalue()).json()
    photo_id = uploaded['id']
    path = f'/api/conversations/{identity}/photos/{photo_id}'
    original_key = next(iter(stored))
    assert client.post(path + '/rotate', headers=bob, json={'degrees': 90}).status_code == 404
    rotated = client.post(path + '/rotate', headers=alice, json={'degrees': 90})
    assert rotated.status_code == 200, rotated.text
    assert (rotated.json()['width'], rotated.json()['height']) == (100, 200)
    # Uploading and editing also keep thumbnails beside each photo (#2710, #2934); count the photos.
    def photo_keys():
        return [key for key in stored if '.t' not in key.rsplit('/', 1)[-1]]

    assert len(photo_keys()) == 2
    assert original_key in stored
    url = client.get(f'/api/conversations/{identity}/photos', headers=alice).json()[0]['url']
    assert '?v=' in url
    with Image.open(io.BytesIO(client.get(url, headers=alice).content)) as result:
        assert result.size == (100, 200)
    assert client.get(rotated.json()['url'], headers=bob).status_code == 404
    assert client.post(path + '/edits/preview', headers=bob, json={'brightness': 10}).status_code == 404
    preview = client.post(path + '/edits/preview', headers=alice, json={'brightness': 10})
    assert preview.status_code == 200, preview.text
    reset = client.delete(path + '/edits', headers=alice)
    assert reset.status_code == 200, reset.text
    assert (reset.json()['width'], reset.json()['height']) == (200, 100)
    assert photo_keys() == [original_key]
    with Session(engine) as db:
        photo = db.get(Photo, photo_id)
        assert photo.source_filename is None
        assert photo.stored_filename == original_key


def test_heic_and_marketplace_photos_keep_the_desktop_limits_independent(cloud, signing_keys, monkeypatch):  # noqa: F811
    client, engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'HEIC photos'}).json()['id']
    with Session(engine) as db:
        db.add_all(Photo(user_id=USER_ID, conversation_id=identity, original_filename='item.jpg',
                         stored_filename=f'{USER_ID}/{identity}/{index:032x}.jpg',
                         mime_type='image/jpeg', size_bytes=1, display_order=index)
                   for index in range(hosted_photos.MAX_PHOTOS))
        db.commit()
    stored = {}
    def storage(method, key, token, data=None, **_kw):
        assert key.startswith(f'{USER_ID}/{identity}/')
        assert token == alice['Authorization'].partition(' ')[2]
        if method == 'POST':
            stored[key] = data
        return stored.get(key, b'')
    monkeypatch.setattr(hosted_photos, 'storage_call', storage)
    image, exif = io.BytesIO(), Image.Exif()
    exif[0x0112] = 6
    Image.new('RGB', (120, 80), 'red').save(image, 'HEIF', exif=exif.tobytes())
    path = f'/api/drafts/{identity}/photos'
    assert client.post(path, headers=alice, content=image.getvalue()).status_code == 422
    uploaded = client.post(path + '?marketplace=ebay', headers=alice, content=image.getvalue())
    assert uploaded.status_code == 201, uploaded.text
    assert (uploaded.json()['width'], uploaded.json()['height']) == (80, 120)
    with Image.open(io.BytesIO(next(iter(stored.values())))) as result:
        assert result.format == 'JPEG'
        assert not result.getexif()
    assert len(client.get(f'/api/conversations/{identity}/photos', headers=alice).json()) == hosted_photos.MAX_PHOTOS
    assert len(client.get(f'/api/conversations/{identity}/photos?marketplace=ebay', headers=alice).json()) == 1
    invalid_pick = {'title': 'HEIC photos', 'marketplace_photos': {'poshmark': [uploaded.json()['id']]}}
    assert client.put(f'/api/conversations/{identity}/listing', headers=alice,
                      json={'listing': invalid_pick, 'expected_revision_id': ''}).status_code == 422


def test_delete_only_removes_the_sellers_unsent_draft(cloud, signing_keys):  # noqa: F811
    client, _ = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Remove me'}).json()['id']
    path = '/api/conversations/' + identity
    assert client.delete(path, headers=bob).status_code == 404
    assert client.get(path, headers=alice).status_code == 200
    assert client.delete(path, headers=alice).json() == {'ok': True, 'deleted_jobs': 0, 'deleted_photos': 0}
    assert client.get(path, headers=alice).status_code == 404


def test_cover_thumbnails_are_made_once(cloud, signing_keys, monkeypatch):  # noqa: F811
    # Scrolling the inventory asks for the same covers again and again. Each
    # ask must not download and resize the full photo from Storage again.
    client, _engine = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Coat'}).json()['id']
    stored, reads = {}, []

    def storage(method, key, _token, data=None, **_kw):
        if method == 'POST':
            stored[key] = data
        if method == 'GET' and not key.endswith(('.t96.jpg', '.t192.jpg')):
            reads.append(key)
        return stored.get(key, b'')
    monkeypatch.setattr(hosted_photos, 'storage_call', storage)
    image = io.BytesIO()
    Image.new('RGB', (2400, 1200), 'red').save(image, 'JPEG')
    photo = client.post('/api/drafts/' + identity + '/photos', headers=alice, content=image.getvalue()).json()['id']
    cover_url = client.get('/api/conversations', headers=alice).json()[0]['cover_photo_url']

    first = client.get(cover_url, headers=alice)
    again = client.get(cover_url, headers=alice)

    assert first.status_code == again.status_code == 200
    assert first.content == again.content
    with Image.open(io.BytesIO(first.content)) as result:
        assert result.size == (96, 48)
    # Upload pre-generated the kept thumbnails, so neither 96px nor 192px reads the full photo (#2710).
    assert reads == []
    # The cache never answers for a seller who does not own the photo.
    assert client.get(cover_url, headers=bob).status_code == 404
    assert client.get('/api/photos/' + photo + '/thumb?size=192', headers=alice).status_code == 200
    assert reads == []


def test_upload_succeeds_even_if_thumbnail_pregeneration_fails(cloud, signing_keys, monkeypatch):  # noqa: F811
    """A Storage hiccup while uploading pre-generated thumbnails must not fail the photo upload (#2710)."""
    from fastapi import HTTPException

    client, _engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Coat'}).json()['id']
    stored = {}

    def storage(method, key, _token, data=None, **_kw):
        if method == 'POST':
            if '.t' in key:
                raise HTTPException(503, 'Storage temporarily unavailable')
            stored[key] = data
        return stored.get(key, b'')

    monkeypatch.setattr(hosted_photos, 'storage_call', storage)
    image = io.BytesIO()
    Image.new('RGB', (400, 200), 'blue').save(image, 'JPEG')
    uploaded = client.post('/api/drafts/' + identity + '/photos', headers=alice, content=image.getvalue())
    assert uploaded.status_code == 201
    photo = uploaded.json()['id']
    assert len(stored) == 1
    thumb = client.get('/api/photos/' + photo + '/thumb?size=96', headers=alice)
    assert thumb.status_code == 200


def test_upload_answers_before_thumbnails_reach_storage(migration_engine, jwks, signing_keys, monkeypatch):  # noqa: F811
    """The saved photo is answered without waiting for thumbnail writes to Storage (#2710)."""
    import threading

    from fastapi.testclient import TestClient
    from test_hosted_drafts import PROJECT_URL
    from anteroom.hosted import create_app
    from anteroom.services import schema_migrations

    if migration_engine.dialect.name != 'postgresql':
        pytest.skip('Hosted data routes require PostgreSQL')
    schema_migrations.ensure_schema(migration_engine)
    monkeypatch.setattr('anteroom.database.engine', migration_engine)
    app = create_app(PROJECT_URL)
    answered = threading.Event()

    async def watch_upload(scope, receive, send):
        upload = scope['type'] == 'http' and scope['method'] == 'POST' and scope['path'].endswith('/photos')

        async def watched(message):
            await send(message)
            if upload and message['type'] == 'http.response.body' and not message.get('more_body'):
                answered.set()
        await app(scope, receive, watched)

    stored, answered_first = {}, []

    def storage(method, key, _token, data=None, **_kw):
        if method == 'POST':
            if '.t' in key.rsplit('/', 1)[-1]:
                # A thumbnail write: the seller must already have the 201 by now.
                answered_first.append(answered.wait(5))
            stored[key] = data
        return stored.get(key, b'')

    monkeypatch.setattr(hosted_photos, 'storage_call', storage)
    image = io.BytesIO()
    Image.new('RGB', (400, 200), 'green').save(image, 'JPEG')
    with TestClient(watch_upload) as client:
        alice = headers(signing_keys)
        identity = client.post('/api/conversations', headers=alice, json={'title': 'Coat'}).json()['id']
        uploaded = client.post('/api/drafts/' + identity + '/photos', headers=alice, content=image.getvalue())

    assert uploaded.status_code == 201
    assert answered_first == [True] * len(hosted_photos.KEPT_THUMB_SIZES)


def _install_fake_bucket(monkeypatch, engine, *, on_request=None):
    """Fake Supabase Storage behind hosted_photos._storage, tracking objects and DB checkout state."""
    import json as _json
    import threading
    import httpx
    from sqlalchemy import event as sa_event

    monkeypatch.setenv('SUPABASE_URL', 'https://project.supabase.co')
    monkeypatch.setenv('SUPABASE_PUBLISHABLE_KEY', 'publishable')
    objects: dict[str, bytes] = {}
    calls: list[tuple[str, str, bool]] = []
    lock = threading.Lock()
    active_conns: set = set()

    def on_checkout(conn, *_args):
        active_conns.add(conn)

    def on_checkin(conn, *_args):
        active_conns.discard(conn)

    sa_event.listen(engine, 'checkout', on_checkout)
    sa_event.listen(engine, 'checkin', on_checkin)

    def handle(request: httpx.Request) -> httpx.Response:
        prefix = f'/storage/v1/object/{hosted_photos.BUCKET}'
        if on_request is not None:
            on_request(request)
        with lock:
            held_db = bool(active_conns)
            if request.method == 'DELETE':
                prefixes = _json.loads(request.content)['prefixes']
                calls.append(('DELETE', ','.join(prefixes), held_db))
                for name in prefixes:
                    objects.pop(name, None)
                return httpx.Response(200, json=[])
            key = request.url.path.removeprefix(prefix + '/')
            calls.append((request.method, key, held_db))
            if request.method == 'POST':
                objects[key] = request.content
                return httpx.Response(200, json={'Key': key})
            if key not in objects:
                return httpx.Response(404, json={'error': 'not_found'})
            return httpx.Response(200, content=objects[key])

    monkeypatch.setattr(hosted_photos, '_storage', httpx.Client(transport=httpx.MockTransport(handle)))
    return objects, calls, lambda: (
        sa_event.remove(engine, 'checkout', on_checkout),
        sa_event.remove(engine, 'checkin', on_checkin),
    )


def test_delayed_thumbnail_pregeneration_after_delete_leaves_no_orphans(cloud, signing_keys, monkeypatch):  # noqa: F811
    """Deleting a photo before its post-201 thumbnail task runs must not recreate orphaned renditions (#2710)."""
    from fastapi import BackgroundTasks

    from anteroom.services import hosted_photo_cache

    client, engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Coat'}).json()['id']
    objects, calls, detach = _install_fake_bucket(monkeypatch, engine)
    deferred = []
    real_add_task = BackgroundTasks.add_task

    def defer_thumbs(self, func, *args, **kwargs):
        if func is hosted_photos.store_thumbnails:
            deferred.append((func, args, kwargs))
            return
        real_add_task(self, func, *args, **kwargs)

    monkeypatch.setattr(BackgroundTasks, 'add_task', defer_thumbs)
    try:
        image = io.BytesIO()
        Image.new('RGB', (400, 200), 'blue').save(image, 'JPEG')
        uploaded = client.post(f'/api/drafts/{identity}/photos', headers=alice, content=image.getvalue())
        assert uploaded.status_code == 201, uploaded.text
        photo_id = uploaded.json()['id']
        assert len(deferred) == 1
        assert len(objects) == 1
        photo_key = next(iter(objects))

        # Seller deletes immediately after 201, before the background task runs.
        assert client.delete(f'/api/drafts/{identity}/photos/{photo_id}', headers=alice).status_code == 204
        assert objects == {}

        # Now the delayed background task runs: it must see the photo is gone and write nothing.
        func, args, kwargs = deferred[0]
        func(*args, **kwargs)

        assert objects == {}, f'Orphaned renditions left in Storage: {sorted(objects)}'
        assert not any(k[0] == photo_key for k in hosted_photos._thumbs)
        for size in hosted_photos.KEPT_THUMB_SIZES:
            assert hosted_photo_cache.cache().read(hosted_photos.rendition_key(photo_key, size), USER_ID) is None
        assert all(not held_db for _method, _key, held_db in calls), calls
    finally:
        detach()


def test_concurrent_delete_during_thumbnail_pregeneration_cleans_up_renditions(cloud, signing_keys, monkeypatch):  # noqa: F811
    """A delete that races mid-flight with post-201 thumbnail writes must leave zero orphaned renditions (#2710)."""
    import threading
    from fastapi import BackgroundTasks

    from anteroom.services import hosted_photo_cache

    client, engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Coat'}).json()['id']
    thumb_started = threading.Event()
    allow_thumb_write = threading.Event()
    deferred = []
    real_add_task = BackgroundTasks.add_task

    def defer_thumbs(self, func, *args, **kwargs):
        if func is hosted_photos.store_thumbnails:
            deferred.append((func, args, kwargs))
            return
        real_add_task(self, func, *args, **kwargs)

    def pause_first_thumb(request):
        if request.method == 'POST' and '.t' in request.url.path.rsplit('/', 1)[-1]:
            thumb_started.set()
            assert allow_thumb_write.wait(10), 'timed out waiting for concurrent delete'

    objects, calls, detach = _install_fake_bucket(monkeypatch, engine, on_request=pause_first_thumb)
    monkeypatch.setattr(BackgroundTasks, 'add_task', defer_thumbs)
    try:
        image = io.BytesIO()
        Image.new('RGB', (400, 200), 'purple').save(image, 'JPEG')
        uploaded = client.post(f'/api/drafts/{identity}/photos', headers=alice, content=image.getvalue())
        assert uploaded.status_code == 201, uploaded.text
        photo_id = uploaded.json()['id']
        photo_key = next(iter(objects))

        func, args, kwargs = deferred[0]
        worker = threading.Thread(target=func, args=args, kwargs=kwargs)
        worker.start()
        assert thumb_started.wait(10), 'background pre-generation never started writing'

        # Delete commits and clears Storage while the thumbnail POSTs are paused mid-flight.
        assert client.delete(f'/api/drafts/{identity}/photos/{photo_id}', headers=alice).status_code == 204
        allow_thumb_write.set()
        worker.join(timeout=10)
        assert not worker.is_alive()

        assert objects == {}, f'Late thumbnail writes left orphaned renditions in Storage: {sorted(objects)}'
        assert not any(k[0] == photo_key for k in hosted_photos._thumbs)
        for size in hosted_photos.KEPT_THUMB_SIZES:
            assert hosted_photo_cache.cache().read(hosted_photos.rendition_key(photo_key, size), USER_ID) is None
        assert all(not held_db for _method, _key, held_db in calls), calls
    finally:
        allow_thumb_write.set()
        detach()


def test_delayed_thumbnail_pregeneration_after_photo_replace_preserves_source_and_leaves_no_orphans(cloud, signing_keys, monkeypatch):  # noqa: F811
    """Rotating/replacing a photo before or during post-201 pregen cleans up old renditions without deleting source_filename (#2710)."""
    import threading
    from fastapi import BackgroundTasks

    client, engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Coat'}).json()['id']
    thumb_started = threading.Event()
    allow_thumb_write = threading.Event()
    deferred = []
    real_add_task = BackgroundTasks.add_task

    def defer_thumbs(self, func, *args, **kwargs):
        if func is hosted_photos.store_thumbnails:
            deferred.append((func, args, kwargs))
            return
        real_add_task(self, func, *args, **kwargs)

    original_prefix = ''

    def pause_first_thumb(request):
        name = request.url.path.rsplit('/', 1)[-1]
        if request.method == 'POST' and original_prefix and name.startswith(original_prefix) and '.t' in name:
            thumb_started.set()
            assert allow_thumb_write.wait(10), 'timed out waiting for concurrent rotate'

    objects, calls, detach = _install_fake_bucket(monkeypatch, engine, on_request=pause_first_thumb)
    monkeypatch.setattr(BackgroundTasks, 'add_task', defer_thumbs)
    try:
        image = io.BytesIO()
        Image.new('RGB', (200, 100), 'orange').save(image, 'JPEG')
        uploaded = client.post(f'/api/drafts/{identity}/photos', headers=alice, content=image.getvalue())
        assert uploaded.status_code == 201, uploaded.text
        photo_id = uploaded.json()['id']
        original_key = next(iter(objects))
        original_prefix = original_key.rsplit('/', 1)[-1][:-4] + '.t'

        func, args, kwargs = deferred[0]
        worker = threading.Thread(target=func, args=args, kwargs=kwargs)
        worker.start()
        assert thumb_started.wait(10)

        # Rotate replaces stored_filename with a new edited key while keeping original_key as source_filename.
        rotated = client.post(f'/api/conversations/{identity}/photos/{photo_id}/rotate', headers=alice, json={'degrees': 90})
        assert rotated.status_code == 200, rotated.text
        allow_thumb_write.set()
        worker.join(timeout=10)
        assert not worker.is_alive()

        old_renditions = {hosted_photos.rendition_key(original_key, size) for size in hosted_photos.KEPT_THUMB_SIZES}
        assert not (old_renditions & set(objects)), f'Old renditions left behind: {sorted(old_renditions & set(objects))}'
        assert original_key in objects, 'Parent source_filename object must not be deleted by rendition cleanup'
        photo_keys = [key for key in objects if '.t' not in key.rsplit('/', 1)[-1]]
        assert len(photo_keys) == 2  # original source_filename + new rotated stored_filename
        assert all(not held_db for _method, _key, held_db in calls), calls
    finally:
        allow_thumb_write.set()
        detach()



def test_cover_thumbnails_survive_a_new_server_process(cloud, signing_keys, monkeypatch):  # noqa: F811
    # Every deploy starts a new process with an empty memory cache. A cover made
    # before must come from Storage, not be remade from the full photo.
    client, _engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Coat'}).json()['id']
    stored, reads, deletes = {}, [], []

    def storage(method, key, _token, data=None, **_kw):
        if method == 'POST':
            stored[key] = data
        if method == 'GET':
            reads.append(key)
        if method == 'DELETE':
            # Storage deletes a photo together with its kept thumbnails.
            deletes.extend(hosted_photos.with_renditions(key))
            for name in hosted_photos.with_renditions(key):
                stored.pop(name, None)
        return stored.get(key, b'')
    monkeypatch.setattr(hosted_photos, 'storage_call', storage)
    image = io.BytesIO()
    Image.new('RGB', (2400, 1200), 'red').save(image, 'JPEG')
    photo = client.post('/api/drafts/' + identity + '/photos', headers=alice, content=image.getvalue()).json()['id']
    original = next(key for key in stored if not key.endswith('.t96.jpg'))
    cover_url = client.get('/api/conversations', headers=alice).json()[0]['cover_photo_url']

    first = client.get(cover_url, headers=alice)
    assert hosted_photos.rendition_key(original, 96) in stored
    hosted_photos._thumbs.clear()
    reads.clear()
    after_deploy = client.get(cover_url, headers=alice)

    assert after_deploy.status_code == 200
    assert after_deploy.content == first.content
    assert reads == [hosted_photos.rendition_key(original, 96)]
    # Deleting the photo deletes its kept thumbnails with it.
    assert client.delete('/api/drafts/' + identity + '/photos/' + photo, headers=alice).status_code == 204
    assert hosted_photos.rendition_key(original, 96) in deletes
    assert not stored


def test_phone_photo_tiles_are_kept_like_covers(cloud, signing_keys, monkeypatch):  # noqa: F811
    # The iPhone editor's tiles are 384 px. Remaking each from the full photo
    # after every deploy left the seller watching tiles fill in one at a time.
    client, _engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Coat'}).json()['id']
    stored, reads = {}, []

    def storage(method, key, _token, data=None, **_kw):
        if method == 'POST':
            stored[key] = data
        if method == 'GET':
            reads.append(key)
        return stored.get(key, b'')
    monkeypatch.setattr(hosted_photos, 'storage_call', storage)
    image = io.BytesIO()
    Image.new('RGB', (2400, 1200), 'red').save(image, 'JPEG')
    photo = client.post('/api/drafts/' + identity + '/photos', headers=alice, content=image.getvalue()).json()['id']
    original = next(key for key in stored if '.t' not in key)

    first = client.get('/api/photos/' + photo + '/thumb?size=384', headers=alice)
    with Image.open(io.BytesIO(first.content)) as result:
        assert result.size == (384, 192)
    hosted_photos._thumbs.clear()
    reads.clear()
    after_deploy = client.get('/api/photos/' + photo + '/thumb?size=384', headers=alice)
    assert after_deploy.content == first.content
    assert reads == [hosted_photos.rendition_key(original, 384)]


def test_job_list_skips_the_listing_snapshot(cloud, signing_keys):  # noqa: F811
    # Each job keeps a full listing copy (tens of kilobytes). The list shows
    # status only, so it should not read those copies on every request.
    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    from anteroom.models.job import Job

    client, engine = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Coat'}).json()['id']
    with Session(engine) as db:
        db.add(Job(id='job-1', conversation_id=identity, approved_revision_id='rev', user_id=USER_ID,
            listing_snapshot={'title': 'Coat', 'description': 'x' * 50000}, status='completed'))
        db.commit()
    statements = []
    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    event.listen(Engine, 'before_cursor_execute', record)
    try:
        listed = client.get('/api/jobs', headers=alice)
        scoped = client.get('/api/jobs', headers=alice, params={'conversation_id': identity})
    finally:
        event.remove(Engine, 'before_cursor_execute', record)
    assert listed.status_code == 200, listed.text
    assert [row['id'] for row in listed.json()] == ['job-1']
    assert listed.json()[0]['listing_title'] == 'Coat'
    assert scoped.json() == listed.json()
    assert 'listing_snapshot' not in listed.json()[0]
    job_reads = [statement for statement in statements if 'FROM jobs' in statement]
    assert job_reads
    assert not any('listing_snapshot' in statement for statement in job_reads), job_reads
    assert client.get('/api/jobs', headers=bob).json() == []


def test_screen_matches_core_reads_and_refuses_other_sellers(cloud, signing_keys):  # noqa: F811
    client, _engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Coat'}).json()['id']
    path = '/api/conversations/' + identity
    from sqlalchemy import event
    statements = []

    def record(_connection, _cursor, statement, *_args):
        statements.append(statement)

    event.listen(_engine, 'before_cursor_execute', record)
    try:
        response = client.get(path + '/screen', headers=alice)
    finally:
        event.remove(_engine, 'before_cursor_execute', record)
    # One ownership read, one photos read, one marketplace_listings read; activity reuses messages.
    assert sum('FROM conversations' in sql for sql in statements) == 1
    assert sum('FROM messages' in sql for sql in statements) == 1
    assert sum('FROM photos' in sql for sql in statements) == 1
    assert sum('FROM marketplace_listings' in sql for sql in statements) == 1
    assert response.status_code == 200, response.text
    for key, suffix in [('conversation', ''), ('listing', '/listing'), ('photos', '/photos'),
                        ('messages', '/messages'), ('activity', '/activity'),
                        ('marketplace_listings', '/marketplace-listings'),
                        ('native_marketplaces', '/native-marketplaces')]:
        assert response.json()[key] == client.get(path + suffix, headers=alice).json(), key
    assert response.json()['jobs'] == client.get('/api/jobs', params={'conversation_id': identity}, headers=alice).json()
    assert response.json()['marketplace_sales'] == client.get(
        '/api/marketplace-sales', params={'state': 'new', 'conversation_id': identity}, headers=alice,
    ).json()
    assert client.get(path + '/screen', headers=headers(signing_keys, BOB)).status_code == 404
    assert client.get(path + '/screen').status_code == 401


def test_save_listing_commits_in_a_single_transaction(cloud, signing_keys):  # noqa: F811
    from sqlalchemy import event

    client, engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Coat'}).json()['id']
    path = f'/api/conversations/{identity}/listing'
    first = client.put(path, headers=alice, json={'expected_revision_id': '', 'listing': {'title': 'Coat', 'price': 25}})
    assert first.status_code == 200, first.text

    statements: list[str] = []

    def record(_conn, _cursor, statement, *_args):
        statements.append(statement)

    event.listen(engine, 'before_cursor_execute', record)
    try:
        second = client.put(
            path,
            headers=alice,
            json={'expected_revision_id': first.json()['revision_id'], 'listing': {'title': 'Wool coat', 'price': 35}},
        )
    finally:
        event.remove(engine, 'before_cursor_execute', record)
    assert second.status_code == 200, second.text
    assert second.json()['listing']['title'] == 'Wool coat'
    assert second.json()['listing']['price'] == 35
    # Only one transaction (one set_config for RLS) and no post-commit reload of listing_revisions.
    assert sum('set_config' in sql for sql in statements) == 1, statements
    assert sum('FROM listing_revisions' in sql for sql in statements) <= 1, statements



def test_thumbnails_are_kept_by_the_browser_and_read_one_row(cloud, signing_keys, monkeypatch):  # noqa: F811
    """A photo's thumbnail URL changes with the photo, so the browser keeps it. Each
    query is a network round trip on the hosted database, so a thumbnail reads one row."""
    from sqlalchemy import event

    client, engine = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Coat'}).json()['id']
    stored = {}

    def storage(method, key, token, data=None, **_kw):
        if method == 'POST':
            stored[key] = data
        return stored.get(key, b'')
    monkeypatch.setattr(hosted_photos, 'storage_call', storage)
    image = io.BytesIO()
    Image.new('RGB', (200, 100), 'red').save(image, 'JPEG')
    assert client.post('/api/drafts/' + identity + '/photos', headers=alice, content=image.getvalue()).status_code == 201
    cover = client.get('/api/conversations', headers=alice).json()[0]['cover_photo_url']
    photo = cover.split('/')[3]
    queries = []
    listen = lambda *args: queries.append(args[2])  # noqa: E731
    event.listen(engine, 'before_cursor_execute', listen)
    try:
        kept = client.get(cover, headers=alice)
    finally:
        event.remove(engine, 'before_cursor_execute', listen)
    assert kept.status_code == 200
    assert 'immutable' in kept.headers['cache-control'] and 'private' in kept.headers['cache-control']
    assert len([query for query in queries if 'photos' in query]) == 1, queries
    # Without the photo's version the URL could outlive the photo.
    unversioned = client.get('/api/photos/' + photo + '/thumb?size=96', headers=alice)
    assert unversioned.status_code == 200 and 'immutable' not in unversioned.headers.get('cache-control', '')
    assert client.get(cover, headers=bob).status_code == 404


def test_full_size_photo_bytes_cache_headers_require_matching_version(cloud, signing_keys, monkeypatch):  # noqa: F811
    """Full-size photo reads are immutable only when `?v=` matches the photo's current version."""
    client, _engine = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Coat'}).json()['id']
    stored = {}

    def storage(method, key, token, data=None, **_kw):
        if method == 'POST':
            stored[key] = data
        return stored.get(key, b'')
    monkeypatch.setattr(hosted_photos, 'storage_call', storage)
    image = io.BytesIO()
    Image.new('RGB', (200, 100), 'red').save(image, 'JPEG')
    uploaded = client.post('/api/drafts/' + identity + '/photos', headers=alice, content=image.getvalue())
    assert uploaded.status_code == 201, uploaded.text
    photo = uploaded.json()
    versioned_url = photo['url']
    base_url, _, query = versioned_url.partition('?')
    assert query.startswith('v=') and len(query) > 2

    # Matching version: immutable private cache scoped by Authorization.
    matching = client.get(versioned_url, headers=alice)
    assert matching.status_code == 200
    assert matching.headers['cache-control'] == 'private, max-age=31536000, immutable'
    assert matching.headers.get('vary') == 'Authorization'

    # Stale, missing or empty version: must fall back to no-store.
    for uncached_url in (base_url + '?v=staleversion', base_url, base_url + '?v='):
        response = client.get(uncached_url, headers=alice)
        assert response.status_code == 200
        assert response.headers['cache-control'] == 'no-store'
        assert 'Authorization' not in response.headers.get('vary', '')

    # Direct /api/photos/{id} delegates to photo_bytes and follows the same rule.
    by_id_matching = client.get(f"/api/photos/{photo['id']}?{query}", headers=alice)
    assert by_id_matching.status_code == 200
    assert by_id_matching.headers['cache-control'] == 'private, max-age=31536000, immutable'
    assert by_id_matching.headers.get('vary') == 'Authorization'
    by_id_missing = client.get(f"/api/photos/{photo['id']}", headers=alice)
    assert by_id_missing.status_code == 200
    assert by_id_missing.headers['cache-control'] == 'no-store'

    # Another seller cannot read Alice's photo even with the matching version URL.
    assert client.get(versioned_url, headers=bob).status_code == 404

    # After editing/rotating, the old version URL is stale (no-store) and the new URL is immutable.
    rotated = client.post(f"/api/conversations/{identity}/photos/{photo['id']}/rotate",
                          headers=alice, json={'degrees': 90})
    assert rotated.status_code == 200, rotated.text
    new_url = rotated.json()['url']
    assert new_url != versioned_url
    stale_after_edit = client.get(versioned_url, headers=alice)
    assert stale_after_edit.status_code == 200
    assert stale_after_edit.headers['cache-control'] == 'no-store'
    fresh_after_edit = client.get(new_url, headers=alice)
    assert fresh_after_edit.status_code == 200
    assert fresh_after_edit.headers['cache-control'] == 'private, max-age=31536000, immutable'
    assert fresh_after_edit.headers.get('vary') == 'Authorization'


def test_activity_names_a_running_marketplace_action_for_the_seller(cloud, signing_keys):  # noqa: F811
    from anteroom.models.job import Job

    client, engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Tee'}).json()['id']
    with Session(engine) as db:
        db.add(Job(id='job-1', conversation_id=identity, approved_revision_id='rev', user_id=USER_ID,
                   listing_snapshot={}, status='dispatched', current_step='native_poshmark_list'))
        db.commit()
    activity = client.get(f'/api/conversations/{identity}/activity', headers=alice).json()
    assert activity['busy'] is True
    # Listing on one marketplace never locks List on the others.
    assert activity['writing'] is False
    assert activity['items'] == ['Poshmark: Listing…']


def test_hosted_activity_reports_the_listing_revision_for_background_saves(cloud, signing_keys):  # noqa: F811
    client, _engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Coat'}).json()['id']
    path = f'/api/conversations/{identity}/listing'
    self_activity = f'/api/conversations/{identity}/activity'
    assert client.get(self_activity, headers=alice).json()['listing_revision_id'] is None
    first = client.put(path, headers=alice, json={'expected_revision_id': '', 'listing': {'title': 'AI title'}})
    assert first.status_code == 200, first.text
    assert client.get(self_activity, headers=alice).json()['listing_revision_id'] == first.json()['revision_id']
    # A background save finished before the next activity check: busy is false,
    # but the revision moved and an edit carrying the old one is still refused.
    final = client.put(path, headers=alice, json={
        'expected_revision_id': first.json()['revision_id'], 'listing': {'title': 'Final title'},
    })
    assert final.status_code == 200, final.text
    activity = client.get(self_activity, headers=alice).json()
    assert activity['busy'] is False
    assert activity['listing_revision_id'] == final.json()['revision_id']
    stale = client.put(path, headers=alice, json={
        'expected_revision_id': first.json()['revision_id'], 'listing': {'title': 'Seller edit'},
    })
    assert stale.status_code == 409
    saved = client.put(path, headers=alice, json={
        'expected_revision_id': final.json()['revision_id'], 'listing': {'title': 'Seller edit'},
    })
    assert saved.status_code == 200, saved.text
    assert client.get(self_activity, headers=alice).json()['listing_revision_id'] == saved.json()['revision_id']


def test_general_category_fills_each_marketplace_category_on_a_hosted_save(cloud, signing_keys, monkeypatch):  # noqa: F811
    """The iPhone and web app save through this route: a new General category fills each form's own category."""
    from unittest.mock import AsyncMock

    from anteroom.services import direct_categories

    # The save never waits on a marketplace: it matches against the lists Anteroom already holds.
    monkeypatch.setattr(direct_categories, '_ebay_leaf', AsyncMock(side_effect=AssertionError('eBay call')))
    monkeypatch.setattr(direct_categories, '_etsy_leaf', AsyncMock(side_effect=AssertionError('Etsy call')))
    client, _engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Tee'}).json()['id']
    path = f'/api/conversations/{identity}/listing'
    first = client.put(path, headers=alice, json={'expected_revision_id': '', 'listing': {'title': 'Nike tee'}})
    assert first.status_code == 200, first.text
    tee = "Clothing, Shoes & Accessories > Men > Men's Clothing > Shirts > T-Shirts"
    saved = client.put(path, headers=alice, json={'expected_revision_id': first.json()['revision_id'],
                                                  'listing': {**first.json()['listing'], 'category_path': tee}})
    assert saved.status_code == 200, saved.text
    categories = saved.json()['listing'].get('direct_category_ids') or {}
    assert categories.get('depop') == 'menswear_tshirts'
    assert categories.get('mercari')
    assert categories.get('poshmark')


def test_hosted_inventory_reports_unsent_edits(cloud, signing_keys):  # noqa: F811
    from anteroom.models.marketplace_listing import MarketplaceListing
    from anteroom.services.hosted_revision_retention import _step
    from test_revision_retention import seed_older_copies

    client, engine = cloud
    auth = headers(signing_keys)
    identity = client.post('/api/conversations', headers=auth, json={'title': 'Edited item'}).json()['id']
    path = f'/api/conversations/{identity}/listing'
    first = client.put(path, headers=auth, json={'expected_revision_id': '', 'listing': {'title': 'Original', 'price': 25}}).json()
    with Session(engine) as db:
        db.add(MarketplaceListing(user_id=USER_ID, conversation_id=identity, marketplace='ebay',
                                  state='published', revision_id=first['revision_id']))
        db.commit()
    def row():
        return next(row for row in client.get('/api/conversations', headers=auth).json() if row['id'] == identity)
    assert row()['unsent_edits'] is False
    saved = client.put(path, headers=auth, json={'expected_revision_id': first['revision_id'],
        'listing': {**first['listing'], 'price': 30}})
    assert saved.status_code == 200
    with Session(engine) as db:
        original = db.get_one(ListingRevision, first['revision_id'])
        seed_older_copies(db, original)
    assert _step(engine, USER_ID, "") == identity
    assert row()['unsent_edits'] is True
    history_url = f'/api/conversations/{identity}/revisions'
    assert len(client.get(history_url, headers=auth).json()) == 23
    published = client.get(f'{history_url}/{first["revision_id"]}', headers=auth)
    assert published.status_code == 200
    assert published.json()['listing']['price'] == 25
    assert client.get('/api/conversations', headers=headers(signing_keys, BOB)).json() == []


def test_discard_blank_removes_only_an_untouched_new_listing(cloud, signing_keys):  # noqa: F811
    client, _ = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    blank = client.post('/api/conversations', headers=alice, json={'title': 'New Listing'}).json()['id']
    typed = client.post('/api/conversations', headers=alice, json={'title': 'New Listing'}).json()['id']
    assert client.patch('/api/conversations/' + typed, headers=alice, json={'notes': 'Stain on cuff'}).status_code == 200
    assert client.post(f'/api/conversations/{blank}/discard-blank', headers=bob).status_code == 404
    assert client.post(f'/api/conversations/{blank}/discard-blank', headers=alice).json() == {'discarded': True}
    assert client.get('/api/conversations/' + blank, headers=alice).status_code == 404
    assert client.post(f'/api/conversations/{typed}/discard-blank', headers=alice).json() == {'discarded': False}
    assert client.get('/api/conversations/' + typed, headers=alice).status_code == 200


def test_active_job_polls_skip_the_listing_snapshot(cloud, signing_keys):  # noqa: F811
    # The queue and a listing's activity poll every second or two while a job
    # runs. They show status only; a job's listing copy can be megabytes.
    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    from anteroom.models.job import Job

    client, engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Coat'}).json()['id']
    with Session(engine) as db:
        db.add(Job(id='job-1', conversation_id=identity, approved_revision_id='rev', user_id=USER_ID,
            listing_snapshot={'title': 'Coat', 'description': 'x' * 50000}, status='queued',
            current_step='native_ebay_publish'))
        db.commit()
    statements = []
    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    event.listen(Engine, 'before_cursor_execute', record)
    try:
        queue = client.get('/api/jobs/queue', headers=alice)
        activity = client.get(f'/api/conversations/{identity}/activity', headers=alice)
    finally:
        event.remove(Engine, 'before_cursor_execute', record)
    assert queue.status_code == 200, queue.text
    assert [row['id'] for row in queue.json()['jobs']] == ['job-1']
    assert queue.json()['jobs'][0]['listing_title'] == 'Coat'
    assert activity.status_code == 200, activity.text
    assert activity.json()['busy'] is True
    job_reads = [statement for statement in statements if 'FROM jobs' in statement]
    assert job_reads
    assert not any('listing_snapshot' in statement for statement in job_reads), job_reads


def test_delete_draft_photo_removes_source_object_too(monkeypatch):
    """Deleting an edited draft photo deletes both its edited stored key and its original source key."""
    from types import SimpleNamespace
    from fastapi import HTTPException
    from sqlalchemy import create_engine

    from anteroom.database import Base, load_models
    from anteroom.models.conversation import Conversation, Photo
    from anteroom.routes import hosted_photos as hosted_photos_route

    load_models()
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    draft_id = 'draft000src1'
    stored_key = hosted_photos.new_key(USER_ID, draft_id)
    source_key = hosted_photos.new_key(USER_ID, draft_id)
    with Session(engine) as db:
        db.add(Conversation(id=draft_id, user_id=USER_ID, title='Jacket', status='draft'))
        db.flush()
        db.add(Photo(
            id='photo000src1',
            conversation_id=draft_id,
            user_id=USER_ID,
            original_filename='jacket.jpg',
            stored_filename=stored_key,
            source_filename=source_key,
            mime_type='image/jpeg',
            size_bytes=123,
        ))
        db.commit()

    deleted: list[str] = []

    def fake_storage_call(method, key, token, data=None, **_kw):
        assert method == 'DELETE' and token == 'tok-123'
        deleted.append(key)
        if len(deleted) == 1:
            raise HTTPException(503, 'Temporary outage on first key')
        return b''

    monkeypatch.setattr(hosted_photos, 'storage_call', fake_storage_call)
    fake_request = SimpleNamespace(headers={'authorization': 'Bearer tok-123'})

    try:
        with Session(engine) as db:
            db.user_id = USER_ID
            response = hosted_photos_route.delete_photo(draft_id, 'photo000src1', fake_request, db)
            assert response.status_code == 204
            assert db.get(Photo, 'photo000src1') is None
    finally:
        engine.dispose()

    assert set(deleted) == {stored_key, source_key}



def test_a_marketplace_price_the_seller_set_stays_theirs_on_the_website(cloud, signing_keys):  # noqa: F811
    """The editor tells a price the seller set on Depop from one following General by
    the saved locks, so the website must read them back and accept them on save (#2007)."""
    client, _engine = cloud
    auth = headers(signing_keys)
    identity = client.post('/api/conversations', headers=auth, json={'title': 'Tee'}).json()['id']
    path = f'/api/conversations/{identity}/listing'
    first = client.put(path, headers=auth, json={'expected_revision_id': '', 'listing': {'title': 'Tee', 'price': 12}})
    assert first.status_code == 200, first.text
    own = {'title': 'Tee', 'price': 12, 'depop_specifics': {'price': 10.8}}
    second = client.put(path, headers=auth, json={'expected_revision_id': first.json()['revision_id'], 'listing': own})
    assert second.status_code == 200, second.text
    assert 'depop_specifics.price' in second.json()['listing']['seller_fields']
    read = client.get(path, headers=auth).json()['listing']
    assert 'depop_specifics.price' in read['seller_fields']
    # The editor sends the listing back as it read it.
    again = client.put(path, headers=auth, json={'expected_revision_id': second.json()['revision_id'],
                                                  'listing': {**read, 'title': 'Graphic tee'}})
    assert again.status_code == 200, again.text
    assert client.get(path, headers=auth).json()['listing']['depop_specifics']['price'] == 10.8
    for bad in ('depop_specifics.price', [1], ['x' * 300]):
        refused = client.put(path, headers=auth, json={'expected_revision_id': again.json()['revision_id'],
                                                       'listing': {**read, 'seller_fields': bad}})
        assert refused.status_code == 422, bad


def test_hosted_restore_records_restore_source_and_edit_records_user_form(cloud, signing_keys):  # noqa: F811
    """#2690: hosted restore writes revision source='restore'; ordinary edit writes source='user_form'."""
    client, engine = cloud
    auth = headers(signing_keys)
    identity = client.post('/api/conversations', headers=auth, json={'title': 'Original Tee'}).json()['id']
    with Session(engine) as db:
        model_rev = ListingRevision(
            id='model_rev_1',
            conversation_id=identity,
            user_id=USER_ID,
            source='model',
            listing_json={'title': 'Original Tee', 'price': 25},
        )
        db.add(model_rev)
        db.add(Listing(conversation_id=identity, user_id=USER_ID, current_revision_id=model_rev.id))
        db.commit()

    edited = client.put(
        f'/api/conversations/{identity}/listing',
        headers=auth,
        json={'expected_revision_id': 'model_rev_1', 'listing': {'title': 'Edited Tee', 'price': 30}},
    )
    assert edited.status_code == 200, edited.text
    edited_rev_id = edited.json()['revision_id']

    restored = client.post(
        f'/api/conversations/{identity}/revisions/model_rev_1/restore',
        headers=auth,
        json={'expected_revision_id': edited_rev_id},
    )
    assert restored.status_code == 200, restored.text
    restored_rev_id = restored.json()['revision_id']

    history = client.get(f'/api/conversations/{identity}/revisions', headers=auth)
    assert history.status_code == 200, history.text
    by_id = {row['id']: row['source'] for row in history.json()}
    assert by_id[restored_rev_id] == 'restore'
    assert by_id[edited_rev_id] == 'user_form'
    assert by_id['model_rev_1'] == 'model'


def test_hosted_conversations_return_actual_etsy_eligible(cloud, signing_keys):  # noqa: F811
    """#2659: hosted GET /api/conversations and GET /api/conversations/{id} return actual etsy_eligible."""
    client, _engine = cloud
    auth = headers(signing_keys)

    modern_id = client.post('/api/conversations', headers=auth, json={'title': 'Modern Shirt'}).json()['id']
    modern_save = client.put(
        f'/api/conversations/{modern_id}/listing',
        headers=auth,
        json={
            'expected_revision_id': '',
            'listing': {'title': 'Modern Shirt', 'price': 20, 'etsy_specifics': {'whenMade': '2020 - 2026 (Recently)'}},
        },
    )
    assert modern_save.status_code == 200, modern_save.text
    assert modern_save.json()['etsy_eligible'] is False

    vintage_id = client.post('/api/conversations', headers=auth, json={'title': 'Vintage Shirt'}).json()['id']
    vintage_save = client.put(
        f'/api/conversations/{vintage_id}/listing',
        headers=auth,
        json={
            'expected_revision_id': '',
            'listing': {'title': 'Vintage Shirt', 'price': 45, 'etsy_specifics': {'whenMade': '1990s'}},
        },
    )
    assert vintage_save.status_code == 200, vintage_save.text
    assert vintage_save.json()['etsy_eligible'] is True

    listing_modern = client.get(f'/api/conversations/{modern_id}/listing', headers=auth).json()
    listing_vintage = client.get(f'/api/conversations/{vintage_id}/listing', headers=auth).json()
    assert listing_modern['etsy_eligible'] is False
    assert listing_vintage['etsy_eligible'] is True

    items = {row['id']: row for row in client.get('/api/conversations', headers=auth).json()}
    assert items[modern_id]['etsy_eligible'] is False
    assert items[vintage_id]['etsy_eligible'] is True

    assert client.get(f'/api/conversations/{modern_id}', headers=auth).json()['etsy_eligible'] is False
    assert client.get(f'/api/conversations/{vintage_id}', headers=auth).json()['etsy_eligible'] is True

    assert client.get(f'/api/conversations/{modern_id}/screen', headers=auth).json()['conversation']['etsy_eligible'] is False
    assert client.get(f'/api/conversations/{vintage_id}/screen', headers=auth).json()['conversation']['etsy_eligible'] is True


def test_screen_batches_queries_and_matches_core_reads_under_hosted_leases(cloud, signing_keys, monkeypatch):  # noqa: F811
    from datetime import UTC, datetime, timedelta

    from anteroom.models.conversation import Message
    from anteroom.models.job import Job
    from anteroom.models.marketplace_listing import MarketplaceListing
    from anteroom.services import api_job_lock
    from anteroom.services.listing_generate import photo_fingerprint

    client, engine = cloud
    alice = headers(signing_keys)
    leases = api_job_lock.JobLeases('fly-machine-1', heartbeat=False)
    monkeypatch.setattr(api_job_lock, '_process', leases)

    identity = client.post('/api/conversations', headers=alice, json={'title': 'Vintage Jacket'}).json()['id']
    path = f'/api/conversations/{identity}'

    # Put a tag photo first and a front photo second so system analysis triggers a cover warning.
    p1 = Photo(
        id='p-tag', conversation_id=identity, user_id=USER_ID, original_filename='img1.jpg',
        stored_filename=f'{USER_ID}/{identity}/p-tag.jpg', mime_type='image/jpeg', size_bytes=100,
        display_order=0, checksum='aaa111222333',
    )
    p2 = Photo(
        id='p-front', conversation_id=identity, user_id=USER_ID, original_filename='img2.jpg',
        stored_filename=f'{USER_ID}/{identity}/p-front.jpg', mime_type='image/jpeg', size_bytes=100,
        display_order=1, checksum='bbb111222333',
    )
    fp = photo_fingerprint([p1, p2])
    now = datetime.now(UTC).replace(tzinfo=None)
    future_lease = now + timedelta(minutes=5)
    expired_lease = now - timedelta(minutes=5)

    saved = client.put(f'{path}/listing', headers=alice, json={
        'expected_revision_id': '',
        'listing': {'title': 'Vintage Jacket', 'price': 45},
    })
    assert saved.status_code == 200, saved.text
    rev_id = saved.json()['revision_id']
    publish_at = now + timedelta(days=2)

    with Session(engine) as db:
        db.add_all([p1, p2])
        db.add_all([
            Message(id='m-user', conversation_id=identity, user_id=USER_ID, role='user', text='Draft this'),
            Message(
                id='m-sys', conversation_id=identity, user_id=USER_ID, role='system',
                text='Photo analysis:\n- photos checked for flaws: 1 tag; 2 front',
                photo_fingerprint=fp,
            ),
        ])
        for idx, market in enumerate(('ebay', 'etsy', 'poshmark', 'mercari', 'depop')):
            job_id = f'job-{market}'
            created = now - timedelta(seconds=idx)
            if market == 'ebay':
                # Active remote lease on another machine -> running=True.
                job = Job(
                    id=job_id, conversation_id=identity, user_id=USER_ID, approved_revision_id='rev-seed',
                    listing_snapshot={}, status='dispatched', current_step='native_ebay_list',
                    lease_owner='fly-machine-2', leased_until=future_lease,
                    created_at=created, updated_at=created,
                )
            elif market == 'etsy':
                # Expired remote lease -> running=False.
                job = Job(
                    id=job_id, conversation_id=identity, user_id=USER_ID, approved_revision_id='rev-seed',
                    listing_snapshot={}, status='dispatched', current_step='native_etsy_list',
                    lease_owner='fly-machine-2', leased_until=expired_lease,
                    created_at=created, updated_at=created,
                )
            else:
                job = Job(
                    id=job_id, conversation_id=identity, user_id=USER_ID, approved_revision_id='rev-seed',
                    listing_snapshot={}, status='completed', current_step=f'native_{market}_list',
                    created_at=created, updated_at=created,
                )
            db.add(job)
            db.add(MarketplaceListing(
                conversation_id=identity, user_id=USER_ID, marketplace=market,
                state='published', listing_id=f'ext-{idx}', listing_url=f'https://example.com/{market}/{idx}',
                job_id=job_id,
            ))
        row = db.get(Listing, identity)
        assert row is not None
        row.scheduled_status = 'scheduled'
        row.scheduled_revision_id = rev_id
        row.scheduled_publish_at = publish_at
        row.draft_hold_reason = 'Check collar'
        db.commit()

    # Verify JobLeases.running_ids directly on this DB as well.
    with Session(engine) as db:
        assert leases.running_ids(db, ['job-ebay', 'job-etsy', 'job-poshmark', 'missing']) == {'job-ebay'}
        assert leases.running_ids(db, []) == set()

    statements: list[str] = []

    def record(_conn, _cursor, statement, *_args):
        statements.append(statement)

    event.listen(engine, 'before_cursor_execute', record)
    try:
        response = client.get(f'{path}/screen', headers=alice)
    finally:
        event.remove(engine, 'before_cursor_execute', record)

    assert response.status_code == 200, response.text
    body = response.json()

    # Bounded query assertions: single messages read, single listings read, batched job lease read,
    # and reused jobs/revision_id in activity_response.
    assert sum('FROM messages' in sql for sql in statements) == 1, statements
    assert sum('FROM listings' in sql for sql in statements) == 1, statements
    assert sum('FROM jobs' in sql for sql in statements) <= 3, statements  # 1 batched lease + 1 job list + 1 requested_by for active ebay job
    assert sum('SELECT jobs.id, jobs.status, jobs.lease_owner, jobs.leased_until' in sql for sql in statements) == 1, statements
    assert not any('SELECT jobs.status, jobs.lease_owner, jobs.leased_until' in sql for sql in statements), statements
    assert sum('FROM listing_revisions' in sql for sql in statements) <= 1, statements  # count(*) only; revision came from listings outerjoin

    assert body['conversation']['draft_hold_reason'] == 'Check collar'
    assert body['conversation']['scheduled_publish_at'] is not None
    assert body['native_marketplaces']['ebay']['running'] is True
    assert body['native_marketplaces']['etsy']['running'] is False
    assert any('Make photo 2 the cover' in w['message'] for w in body['listing']['warnings'])

    # Full parity with individual endpoints.
    for key, suffix in (
        ('listing', '/listing'),
        ('photos', '/photos'),
        ('messages', '/messages'),
        ('activity', '/activity'),
        ('marketplace_listings', '/marketplace-listings'),
        ('native_marketplaces', '/native-marketplaces'),
    ):
        assert body[key] == client.get(path + suffix, headers=alice).json(), key
    assert body['jobs'] == client.get('/api/jobs', params={'conversation_id': identity}, headers=alice).json()
    assert body['marketplace_sales'] == client.get(
        '/api/marketplace-sales', params={'state': 'new', 'conversation_id': identity}, headers=alice,
    ).json()


def test_screen_and_get_conversation_preserve_hold_when_current_revision_is_none(cloud, signing_keys):  # noqa: F811
    from datetime import UTC, datetime, timedelta

    client, engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Hold Draft'}).json()['id']
    path = f'/api/conversations/{identity}'

    with Session(engine) as db:
        db.add(Listing(
            conversation_id=identity,
            user_id=USER_ID,
            current_revision_id=None,
            draft_hold_reason='Needs measurement',
            # SQL NULL = NULL is false; scheduled_publish_at must remain None even with both revision ids null.
            scheduled_status='scheduled',
            scheduled_revision_id=None,
            scheduled_publish_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(days=1),
        ))
        db.commit()

    screen = client.get(f'{path}/screen', headers=alice)
    assert screen.status_code == 200, screen.text
    assert screen.json()['conversation']['draft_hold_reason'] == 'Needs measurement'
    assert screen.json()['conversation']['scheduled_publish_at'] is None
    assert screen.json()['activity']['listing_revision_id'] is None

    statements: list[str] = []

    def record(_conn, _cursor, statement, *_args):
        statements.append(statement)

    event.listen(engine, 'before_cursor_execute', record)
    try:
        conv = client.get(path, headers=alice)
    finally:
        event.remove(engine, 'before_cursor_execute', record)
    assert conv.status_code == 200, conv.text
    assert conv.json()['draft_hold_reason'] == 'Needs measurement'
    assert conv.json()['scheduled_publish_at'] is None
    assert sum('listings.draft_hold_reason' in sql for sql in statements) == 1, statements


def test_screen_falls_back_to_active_jobs_query_when_job_history_hits_100(cloud, signing_keys):  # noqa: F811
    from datetime import UTC, datetime, timedelta

    from anteroom.models.job import Job

    client, engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Busy History'}).json()['id']
    path = f'/api/conversations/{identity}'

    base = datetime.now(UTC).replace(tzinfo=None)
    with Session(engine) as db:
        # 1 older active job + 100 newer completed jobs -> active job is outside the limit(100) window.
        db.add(Job(
            id='job-old-active', conversation_id=identity, user_id=USER_ID, approved_revision_id='rev-0',
            listing_snapshot={}, status='dispatched', current_step='native_poshmark_list',
            created_at=base - timedelta(minutes=200), updated_at=base - timedelta(minutes=200),
        ))
        db.add_all([
            Job(
                id=f'job-done-{i:03d}', conversation_id=identity, user_id=USER_ID, approved_revision_id='rev-0',
                listing_snapshot={}, status='completed', current_step='native_ebay_list',
                created_at=base - timedelta(minutes=100 - i), updated_at=base - timedelta(minutes=100 - i),
            )
            for i in range(100)
        ])
        db.commit()

    screen = client.get(f'{path}/screen', headers=alice)
    assert screen.status_code == 200, screen.text
    body = screen.json()
    assert len(body['jobs']) == 100
    assert body['activity']['busy'] is True
    assert any('Poshmark' in item for item in body['activity']['items'])
    assert body['activity'] == client.get(f'{path}/activity', headers=alice).json()


def test_save_listing_batches_photo_and_listing_reads_and_preserves_validate_media_422_order(cloud, signing_keys):  # noqa: F811
    client, engine = cloud
    alice = headers(signing_keys)
    identity = client.post('/api/conversations', headers=alice, json={'title': 'Jacket'}).json()['id']
    path = f'/api/conversations/{identity}/listing'

    with Session(engine) as db:
        db.add_all([
            Photo(
                id='p1', conversation_id=identity, user_id=USER_ID, original_filename='front.jpg',
                stored_filename=f'{USER_ID}/{identity}/p1.jpg', mime_type='image/jpeg', size_bytes=100,
                display_order=0, checksum='aaa111222333',
            ),
            Photo(
                id='p2', conversation_id=identity, user_id=USER_ID, original_filename='back.jpg',
                stored_filename=f'{USER_ID}/{identity}/p2.jpg', mime_type='image/jpeg', size_bytes=100,
                display_order=1, checksum='bbb111222333',
            ),
            Photo(
                id='p-posh', conversation_id=identity, user_id=USER_ID, original_filename='posh.jpg',
                stored_filename=f'{USER_ID}/{identity}/p-posh.jpg', mime_type='image/jpeg', size_bytes=100,
                display_order=2, checksum='ccc111222333', marketplace='poshmark',
            ),
        ])
        db.commit()

    first = client.put(path, headers=alice, json={
        'expected_revision_id': '',
        'listing': {
            'title': 'Jacket',
            'price': 40,
            'marketplace_photos': {
                m: ['p1', 'p2'] for m in ('ebay', 'etsy', 'poshmark', 'mercari', 'depop')
            },
        },
    })
    assert first.status_code == 200, first.text
    rev_id = first.json()['revision_id']

    statements: list[str] = []

    def record(_conn, _cursor, statement, *_args):
        statements.append(statement)

    event.listen(engine, 'before_cursor_execute', record)
    try:
        second = client.put(path, headers=alice, json={
            'expected_revision_id': rev_id,
            'listing': {
                'title': 'Denim Jacket',
                'price': 55,
                'marketplace_photos': {
                    m: ['p1', 'p2'] for m in ('ebay', 'etsy', 'poshmark', 'mercari', 'depop')
                },
            },
        })
    finally:
        event.remove(engine, 'before_cursor_execute', record)

    assert second.status_code == 200, second.text
    rev_id = second.json()['revision_id']
    # Photos loaded once (not 5 per-marketplace checks + 1 validation reload) and Listing+Revision joined once.
    assert sum('FROM photos' in sql for sql in statements) == 1, statements
    assert sum('FROM listing_revisions' in sql for sql in statements) == 0, statements
    assert len(statements) <= 16, statements

    # Structural validation runs BEFORE DB photo existence checks.
    bad_shape = client.put(path, headers=alice, json={
        'expected_revision_id': rev_id,
        'listing': {
            'title': 'Denim Jacket',
            'price': 55,
            'marketplace_photos': {'ebay': ['nonexistent-photo'], 'poshmark': ['p1', 'p1']},
        },
    })
    assert bad_shape.status_code == 422
    assert bad_shape.json()['detail'] == 'Choose each photo once, in the order to send it'

    # Unknown photo ID and cross-marketplace photo ID are still rejected with the exact 422 message.
    missing = client.put(path, headers=alice, json={
        'expected_revision_id': rev_id,
        'listing': {
            'title': 'Denim Jacket',
            'price': 55,
            'marketplace_photos': {'ebay': ['nonexistent-photo']},
        },
    })
    assert missing.status_code == 422
    assert missing.json()['detail'] == 'Choose photos from this listing and marketplace form'

    wrong_market = client.put(path, headers=alice, json={
        'expected_revision_id': rev_id,
        'listing': {
            'title': 'Denim Jacket',
            'price': 55,
            'marketplace_photos': {'ebay': ['p-posh']},
        },
    })
    assert wrong_market.status_code == 422
    assert wrong_market.json()['detail'] == 'Choose photos from this listing and marketplace form'
