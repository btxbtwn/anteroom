"""Stock locations in the hosted account: kept per seller, and an item is placed only in its own seller's location."""
from test_hosted_drafts import BOB, cloud, headers  # noqa: F401
from test_seller_ownership import migration_engine  # noqa: F401
from test_seller_sessions import jwks, signing_keys  # noqa: F401


def test_a_seller_places_an_item_and_another_seller_cannot_see_or_use_the_location(cloud, signing_keys):  # noqa: F811
    client, _engine = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)
    made = client.post('/api/stock-locations', headers=alice, json={'name': 'City A', 'postal_code': '71101'})
    assert made.status_code == 200, made.text
    location = made.json()['locations'][0]

    born = client.post('/api/conversations', headers=alice, json={'title': 'Tee', 'stock_location_id': location['id']})
    assert born.status_code == 200, born.text
    item = born.json()
    assert item['stock_location_id'] == location['id']
    assert client.get('/api/stock-locations', headers=alice).json()['locations'][0]['items'] == 1

    cleared = client.patch('/api/conversations/' + item['id'], headers=alice, json={'stock_location_id': None})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()['stock_location_id'] is None
    placed = client.patch('/api/conversations/' + item['id'], headers=alice, json={'stock_location_id': location['id']})
    assert placed.json()['stock_location_id'] == location['id']
    assert client.patch('/api/conversations/' + item['id'], headers=alice,
                        json={'stock_location_id': 'missing'}).status_code == 404

    # Another seller sees none of it and cannot place their own item there.
    assert client.get('/api/stock-locations', headers=bob).json()['locations'] == []
    theirs = client.post('/api/conversations', headers=bob, json={'title': 'Hat'}).json()
    assert client.patch('/api/conversations/' + theirs['id'], headers=bob,
                        json={'stock_location_id': location['id']}).status_code == 404
    assert client.post('/api/conversations', headers=bob,
                       json={'title': 'Hat', 'stock_location_id': location['id']}).status_code == 404
    assert client.patch('/api/stock-locations/' + location['id'], headers=bob,
                        json={'name': 'Taken', 'postal_code': '70112'}).status_code == 404
    assert client.delete('/api/stock-locations/' + location['id'], headers=bob).status_code == 404
