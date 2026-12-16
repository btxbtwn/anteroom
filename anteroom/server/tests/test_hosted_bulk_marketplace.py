from test_hosted_drafts import BOB, cloud, headers  # noqa: F401
from test_seller_ownership import migration_engine  # noqa: F401
from test_seller_sessions import USER_ID, jwks, signing_keys  # noqa: F401

from anteroom.services import bulk_marketplace


def _draft(client, auth, title, price=40):
    identity = client.post('/api/conversations', headers=auth, json={'title': title}).json()['id']
    response = client.put('/api/conversations/' + identity + '/listing', headers=auth, json={
        'listing': {'title': title, 'price': price}, 'expected_revision_id': '',
    })
    assert response.status_code == 200, response.text
    return identity, response.json()['revision_id']


def test_hosted_bulk_marketplace_actions_are_owned_named_and_confirmed(cloud, signing_keys, monkeypatch):  # noqa: F811
    client, _engine = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    first, first_revision = _draft(client, alice, 'Alice coat')
    foreign, _foreign_revision = _draft(client, bob, 'Bob private coat')
    endpoint = '/api/listings/marketplace-actions'

    assert client.post(endpoint + '/preview', json={
        'conversation_ids': [first], 'action': 'list', 'marketplaces': ['ebay'],
    }).status_code == 401
    preview = client.post(endpoint + '/preview', headers=alice, json={
        'conversation_ids': [first, foreign], 'action': 'list', 'marketplaces': ['ebay'],
    })
    assert preview.status_code == 200, preview.text
    assert 'Bob private coat' not in preview.text
    rows = preview.json()['rows']
    assert rows[0]['marketplaces'] == ['ebay'] and rows[0]['review_token']
    assert rows[0]['revision_id'] == first_revision
    assert rows[1]['skip_reason']
    body = {
        'conversation_id': first, 'action': 'list', 'marketplaces': ['ebay'],
        'revision_id': first_revision, 'review_token': rows[0]['review_token'], 'confirm': True,
    }
    # A marketplace action names its exact marketplaces and needs confirm.
    assert client.post(endpoint + '/perform', headers=alice, json={**body, 'confirm': False}).status_code == 400
    assert client.post(endpoint + '/perform', headers=alice, json={
        **body, 'marketplaces': ['ebay', 'poshmark'],
    }).status_code == 409
    assert client.post(endpoint + '/perform', headers=bob, json=body).status_code in (404, 409)

    dispatched = []

    async def fake_dispatch(_body):
        dispatched.append((_body.conversation_id, _body.action, tuple(_body.marketplaces), _body.confirm))
        return {'ok': True, 'state': 'published'}

    monkeypatch.setattr(bulk_marketplace, '_dispatch', fake_dispatch)
    response = client.post(endpoint + '/perform', headers=alice, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['ok'] is True
    assert result['results'] == [{'marketplace': 'ebay', 'ok': True, 'state': 'published', 'error': None}]
    assert dispatched == [(first, 'list', ('ebay',), True)]


def test_hosted_runtime_offers_marketplace_actions_when_schedulers_run(cloud, signing_keys, monkeypatch):  # noqa: F811
    client, _engine = cloud
    alice = headers(signing_keys)
    monkeypatch.setattr('anteroom.routes.hosted_tasks.schedules_run', lambda _app: True)
    runtime = client.get('/api/runtime', headers=alice).json()
    assert 'marketplace_actions' in runtime['features']
    assert runtime['action_marketplaces'] == ['ebay', 'etsy', 'poshmark', 'mercari', 'depop']
