import importlib.util
import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import event
from sqlalchemy.orm import Session

from test_hosted_drafts import BOB, cloud, headers  # noqa: F401
from test_seller_ownership import migration_engine  # noqa: F401
from test_seller_sessions import USER_ID, jwks, signing_keys  # noqa: F401
from anteroom.models.conversation import Conversation
from anteroom.models.listing import Listing


def test_hosted_suggestions_compatibility_route_reads_no_database_rows(cloud, signing_keys):  # noqa: F811
    client, engine = cloud
    alice, bob = headers(signing_keys), headers(signing_keys, BOB)

    # Seed active stale items so any real query would return rows.
    listed = (datetime.now(UTC) - timedelta(days=90)).isoformat()
    for auth, title in ((alice, 'Alice coat'), (bob, 'Bob coat')):
        identity = client.post('/api/conversations', headers=auth, json={'title': title}).json()['id']
        saved = client.put('/api/conversations/' + identity + '/listing', headers=auth, json={
            'listing': {'title': title, 'price': 40}, 'expected_revision_id': '',
        })
        assert saved.status_code == 200
        with Session(engine) as db:
            conv = db.get(Conversation, identity)
            conv.status = 'active'
            conv.notes = json.dumps({'vendooMarketplaces': ['ebay'], 'vendooDates': {'listed': listed}})
            db.get(Listing, identity).validation_status = 'valid'
            db.commit()

    assert client.get('/api/suggestions').status_code == 401
    runtime = client.get('/api/runtime', headers=alice).json()
    assert 'suggestions' not in runtime['features']
    assert 'assistant' in runtime['features']
    assert importlib.util.find_spec('anteroom.services.suggestions') is None

    queries: list[str] = []

    def capture(_conn, _cursor, statement, *_args):
        queries.append(statement)

    event.listen(engine, 'before_cursor_execute', capture)
    try:
        alice_feed = client.get('/api/suggestions', headers=alice)
        bob_feed = client.get('/api/suggestions', headers=bob)
    finally:
        event.remove(engine, 'before_cursor_execute', capture)

    assert alice_feed.status_code == 200, alice_feed.text
    assert alice_feed.json() == {'suggestions': []}
    assert bob_feed.status_code == 200, bob_feed.text
    assert bob_feed.json() == {'suggestions': []}
    assert queries == []
    assert client.post('/api/suggestions', headers=alice, json={}).status_code == 405
