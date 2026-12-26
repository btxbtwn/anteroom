"""The shared category trees, loaded by the operator command, back the web pickers."""
import json
from types import SimpleNamespace

import pytest

from test_hosted_drafts import cloud, headers  # noqa: F401
from test_seller_sessions import jwks, signing_keys  # noqa: F401
from anteroom import category_trees_cli
from anteroom.services import catalog_index
from anteroom.services.category_tree import MARKETPLACES
from anteroom.services.category_tree_seed import SEED_VERSION

LEAVES = {
    'general': ('g-coat', 'Women > Clothing > Coats'),
    'ebay': ('57988', "Clothing, Shoes & Accessories > Women > Women's Clothing > Coats, Jackets & Vests"),
    'depop': ('womenswear_coats', 'Womenswear > Coats'),
}


def seed(tmp_path):
    nodes = []
    for marketplace in MARKETPLACES:
        category_id, path = LEAVES.get(marketplace, (marketplace + '-leaf', marketplace.title() + ' > Coats'))
        parent = path.split(' > ')[0]
        nodes += [
            {'marketplace': marketplace, 'category_id': marketplace + '-root', 'parent_id': '__root', 'path': parent,
             'label': parent, 'is_leaf': False, 'has_children': True},
            {'marketplace': marketplace, 'category_id': category_id, 'parent_id': marketplace + '-root', 'path': path,
             'label': path.split(' > ')[-1], 'is_leaf': True, 'has_children': False},
        ]
    path = tmp_path / 'seed.json'
    path.write_text(json.dumps({'version': SEED_VERSION, 'category_tree_nodes': nodes,
                                'category_trees': [{'marketplace': name, 'updated_at': '2026-01-01 00:00:00',
                                                    'source': 'test'} for name in MARKETPLACES]}))
    return path


def test_loaded_trees_enable_verified_category_pickers_and_bulk_writes(cloud, signing_keys, tmp_path, monkeypatch, capsys):  # noqa: F811
    client, engine = cloud
    alice = headers(signing_keys)
    # Keep the background Semble build out of this test; search uses the verified lexical path.
    monkeypatch.setattr(catalog_index, '_kick_rebuild', lambda: None)
    assert 'catalog_categories' not in client.get('/api/runtime', headers=alice).json()['features']
    assert client.get('/api/catalog/categories?marketplace=depop').status_code == 401

    monkeypatch.setenv('ANTEROOM_TEST_MIGRATION_URL', engine.url.render_as_string(hide_password=False))
    assert category_trees_cli.main(['import', '--database-url-env', 'ANTEROOM_TEST_MIGRATION_URL', '--seed', str(seed(tmp_path))]) == 0
    output = capsys.readouterr().out
    assert 'postgresql' not in output and json.loads(output)['db'] == 'ANTEROOM_TEST_MIGRATION_URL'

    assert 'catalog_categories' in client.get('/api/runtime', headers=alice).json()['features']
    tree = client.get('/api/catalog/categories?marketplace=ebay', headers=alice)
    assert tree.status_code == 200, tree.text
    assert tree.json()['complete'] and LEAVES['ebay'][0] in {node['id'] for node in tree.json()['nodes']}
    # A seller on another eBay site searches that site's categories instead of the US tree.
    assert client.put('/api/settings/seller-region', headers=alice, json={'country': 'GB'}).status_code == 200
    abroad = client.get('/api/catalog/categories?marketplace=ebay', headers=alice).json()
    assert abroad['nodes'] == [] and abroad['complete'] is False
    assert client.get('/api/catalog/categories?marketplace=depop', headers=alice).json()['nodes']
    assert client.put('/api/settings/seller-region', headers=alice, json={'country': 'US'}).status_code == 200
    found = client.get('/api/catalog/search', headers=alice, params={'q': 'womenswear coats', 'marketplace': 'depop', 'kind': 'category'})
    assert found.status_code == 200, found.text
    assert [row['id'] for row in found.json()['results']] == [LEAVES['depop'][0]]

    identity = client.post('/api/conversations', headers=alice, json={'title': 'Coat'}).json()['id']
    assert client.put('/api/conversations/' + identity + '/listing', headers=alice, json={
        'listing': {'title': 'Coat', 'price': 40}, 'expected_revision_id': ''}).status_code == 200
    ebay_path = LEAVES['ebay'][1].replace(' > ', ' › ')
    edits = {'category': {'general': LEAVES['general'][0], 'depop': LEAVES['depop'][0],
                          'ebay': {'id': LEAVES['ebay'][0], 'path': ebay_path}}}
    endpoint = '/api/listings/bulk-edit'
    for forged in ({'ebay': {'id': '123', 'path': 'Unverified category'}},
                   {'ebay': {'id': LEAVES['ebay'][0], 'path': 'Some other path'}},
                   {'general': 'general-root'}):
        assert client.post(endpoint + '/preview', headers=alice, json={
            'conversation_ids': [identity], 'edits': {'category': forged}}).status_code == 400
    preview = client.post(endpoint + '/preview', headers=alice, json={'conversation_ids': [identity], 'edits': edits})
    assert preview.status_code == 200, preview.text
    row = preview.json()['rows'][0]
    assert not row['skip_reason'], row
    fields = ('conversation_id', 'expected_revision_id', 'expected_basis', 'expected_result')
    applied = client.post(endpoint + '/apply', headers=alice, json={'edits': edits, 'rows': [{key: row[key] for key in fields}]})
    assert applied.status_code == 200 and len(applied.json()['applied']) == 1, applied.text
    listing = client.get('/api/conversations/' + identity + '/listing', headers=alice).json()['listing']
    assert listing['category_path'] == LEAVES['general'][1]
    assert listing['direct_category_ids']['ebay'] == LEAVES['ebay'][0]
    assert listing['direct_category_ids']['depop'] == LEAVES['depop'][0]


@pytest.mark.parametrize("warm_index", [False, True])
def test_catalog_search_keeps_legacy_listing_rules_private(
    cloud, signing_keys, tmp_path, monkeypatch, warm_index,  # noqa: F811
):
    client, _ = cloud
    alice = headers(signing_keys)
    # Older builds may have cached these documents on disk or in a Semble index.
    rule = "kind: skill\nid: rule\npath: listing-rules.md\n\nSample Color private writing guideline"
    catalog_index._write_text(tmp_path / "skills" / "rule.md", rule)
    catalog_index._write_option_doc(tmp_path, "depop", "Sample Color", ["Blue"], "fixture")
    index = None
    if warm_index:
        contents = [rule, *(path.read_text() for path in (tmp_path / "options").rglob("*.md"))]
        hits = [SimpleNamespace(chunk=SimpleNamespace(content=content), score=1.0) for content in contents]
        index = SimpleNamespace(search=lambda *_args, **_kwargs: hits)
    monkeypatch.setattr(catalog_index, "catalog_docs_dir", lambda: tmp_path)
    monkeypatch.setattr(catalog_index, "ensure_catalog_index", lambda _db: None)
    monkeypatch.setattr(catalog_index, "_state", lambda: SimpleNamespace(index=index))

    response = client.get("/api/catalog/search", headers=alice, params={"q": "Sample Color"})
    assert response.status_code == 200, response.text
    results = response.json()["results"]
    assert all(hit["kind"] != "skill" for hit in results)
    assert any(hit.get("options") == ["Blue"] for hit in results)
    direct = client.get("/api/catalog/search", headers=alice, params={"q": "Sample Color", "kind": "skill"})
    assert direct.status_code == 400


def test_seller_index_state_persists_and_hosted_lookups_never_build_inline(monkeypatch):
    import uuid

    from anteroom.services.hosted_context import for_seller
    from anteroom.services.service_context import use

    alice, bob = str(uuid.uuid4()), str(uuid.uuid4())
    assert for_seller(alice).catalog is for_seller(alice).catalog
    assert for_seller(alice).catalog is not for_seller(bob).catalog
    kicked = []
    monkeypatch.setattr(catalog_index, 'fingerprint', lambda db: {'categories': 1})
    monkeypatch.setattr(catalog_index, '_kick_rebuild', lambda: kicked.append(True))
    monkeypatch.setattr(catalog_index, 'rebuild_catalog_index', lambda db: (_ for _ in ()).throw(AssertionError('built inline')))
    with use(for_seller(alice)):
        assert catalog_index.ensure_catalog_index(None)['rebuilt'] is False
    assert kicked == [True]


def test_complete_category_trees_are_cached_per_version_and_invalidated_on_reimport(
    cloud, signing_keys, tmp_path, monkeypatch,  # noqa: F811
):
    from sqlalchemy import event

    client, engine = cloud
    alice = headers(signing_keys)
    monkeypatch.setenv('ANTEROOM_TEST_MIGRATION_URL', engine.url.render_as_string(hide_password=False))
    seed_path = seed(tmp_path)
    assert category_trees_cli.main(['import', '--database-url-env', 'ANTEROOM_TEST_MIGRATION_URL', '--seed', str(seed_path)]) == 0

    node_queries: list[str] = []

    def count_node_queries(_conn, _cursor, statement, *_args):
        if 'category_tree_nodes' in statement.lower():
            node_queries.append(statement)

    event.listen(engine, 'before_cursor_execute', count_node_queries)
    try:
        first = client.get('/api/catalog/categories?marketplace=ebay', headers=alice)
        assert first.status_code == 200, first.text
        etag = first.headers.get('etag')
        assert etag
        assert len(node_queries) == 1

        second = client.get('/api/catalog/categories?marketplace=ebay', headers=alice)
        assert second.status_code == 200
        assert second.json() == first.json()
        assert second.headers.get('etag') == etag
        assert len(node_queries) == 1  # served from cache without scanning category_tree_nodes

        not_modified = client.get(
            '/api/catalog/categories?marketplace=ebay',
            headers={**alice, 'If-None-Match': etag},
        )
        assert not_modified.status_code == 304
        assert len(node_queries) == 1

        # An identical import keeps the response cached, even across CLI engines.
        assert category_trees_cli.main(['import', '--database-url-env', 'ANTEROOM_TEST_MIGRATION_URL', '--seed', str(seed_path)]) == 0
        unchanged = client.get('/api/catalog/categories?marketplace=ebay',
                               headers={**alice, 'If-None-Match': etag})
        assert unchanged.status_code == 304
        assert len(node_queries) == 1

        # Changed nodes invalidate the cache even with identical seed metadata.
        updated = json.loads(seed_path.read_text())
        updated['category_tree_nodes'].append({
            'marketplace': 'ebay',
            'category_id': '999999',
            'parent_id': 'ebay-root',
            'path': 'Clothing, Shoes & Accessories > New Leaf',
            'label': 'New Leaf',
            'is_leaf': True,
            'has_children': False,
        })
        seed_path2 = tmp_path / 'seed2.json'
        seed_path2.write_text(json.dumps(updated))
        assert category_trees_cli.main(['import', '--database-url-env', 'ANTEROOM_TEST_MIGRATION_URL', '--seed', str(seed_path2)]) == 0

        refreshed = client.get(
            '/api/catalog/categories?marketplace=ebay',
            headers={**alice, 'If-None-Match': etag},
        )
        assert refreshed.status_code == 200
        assert refreshed.headers.get('etag') != etag
        assert '999999' in {node['id'] for node in refreshed.json()['nodes']}
        assert len(node_queries) == 2
    finally:
        event.remove(engine, 'before_cursor_execute', count_node_queries)


def test_seed_restore_cannot_reuse_mismatched_cached_nodes(cloud, signing_keys, tmp_path, monkeypatch):  # noqa: F811
    from anteroom.routes import catalog
    from anteroom.services.category_tree_seed import import_seed

    client, engine = cloud
    alice = headers(signing_keys)
    original = seed(tmp_path)
    import_seed(engine, original)
    payload = json.loads(original.read_text())
    for node in payload['category_tree_nodes']:
        if node['marketplace'] == 'ebay':
            node['label'] = 'Seed B'
    other = tmp_path / 'other.json'
    other.write_text(json.dumps(payload))
    serialize = catalog._serialize_tree_nodes

    def interleaved(db, marketplace, **kwargs):
        import_seed(engine, other)
        result = serialize(db, marketplace, **kwargs)
        import_seed(engine, original)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(catalog, '_serialize_tree_nodes', interleaved)
        first = client.get('/api/catalog/categories?marketplace=ebay', headers=alice)
    assert first.status_code == 200
    assert {node['label'] for node in first.json()['nodes']} == {'Seed B'}
    restored = client.get('/api/catalog/categories?marketplace=ebay', headers=alice)
    assert restored.status_code == 200
    assert restored.headers['etag'] != first.headers['etag']
    assert 'Seed B' not in {node['label'] for node in restored.json()['nodes']}


def test_dropdown_options_cached_with_etag_304_and_invalidated_on_depop_reimport(
    cloud, signing_keys, tmp_path, monkeypatch,  # noqa: F811
):
    from sqlalchemy import event

    client, engine = cloud
    alice = headers(signing_keys)
    monkeypatch.setenv('ANTEROOM_TEST_MIGRATION_URL', engine.url.render_as_string(hide_password=False))
    seed_path = seed(tmp_path)
    assert category_trees_cli.main(['import', '--database-url-env', 'ANTEROOM_TEST_MIGRATION_URL', '--seed', str(seed_path)]) == 0

    node_queries: list[str] = []

    def count_node_queries(_conn, _cursor, statement, *_args):
        if 'category_tree_nodes' in statement.lower():
            node_queries.append(statement)

    event.listen(engine, 'before_cursor_execute', count_node_queries)
    try:
        first = client.get('/api/catalog/dropdown-options', headers=alice)
        assert first.status_code == 200, first.text
        etag = first.headers.get('etag')
        assert etag
        assert first.headers.get('cache-control') == 'private, no-cache'
        assert 'coats' in first.json()['forms']['depop']['productType']
        assert len(node_queries) == 1

        second = client.get('/api/catalog/dropdown-options', headers=alice)
        assert second.status_code == 200
        assert second.json() == first.json()
        assert second.headers.get('etag') == etag
        assert len(node_queries) == 1  # served from cache without scanning category_tree_nodes

        not_modified = client.get(
            '/api/catalog/dropdown-options',
            headers={**alice, 'If-None-Match': etag},
        )
        assert not_modified.status_code == 304
        assert not_modified.content == b''
        assert not_modified.headers.get('etag') == etag
        assert not_modified.headers.get('cache-control') == 'private, no-cache'
        assert len(node_queries) == 1

        # An identical re-import keeps the cached ETag and avoids re-scanning nodes.
        assert category_trees_cli.main(['import', '--database-url-env', 'ANTEROOM_TEST_MIGRATION_URL', '--seed', str(seed_path)]) == 0
        unchanged = client.get(
            '/api/catalog/dropdown-options',
            headers={**alice, 'If-None-Match': etag},
        )
        assert unchanged.status_code == 304
        assert len(node_queries) == 1

        # Importing a new Depop leaf invalidates the cached dropdown options immediately.
        updated = json.loads(seed_path.read_text())
        updated['category_tree_nodes'].append({
            'marketplace': 'depop',
            'category_id': 'womenswear_cardigans',
            'parent_id': 'depop-root',
            'path': 'Womenswear > Cardigans',
            'label': 'Cardigans',
            'is_leaf': True,
            'has_children': False,
        })
        seed_path2 = tmp_path / 'seed2.json'
        seed_path2.write_text(json.dumps(updated))
        assert category_trees_cli.main(['import', '--database-url-env', 'ANTEROOM_TEST_MIGRATION_URL', '--seed', str(seed_path2)]) == 0

        refreshed = client.get(
            '/api/catalog/dropdown-options',
            headers={**alice, 'If-None-Match': etag},
        )
        assert refreshed.status_code == 200
        new_etag = refreshed.headers.get('etag')
        assert new_etag and new_etag != etag
        assert 'cardigans' in refreshed.json()['forms']['depop']['productType']
        assert len(node_queries) == 2

        revalidated = client.get(
            '/api/catalog/dropdown-options',
            headers={**alice, 'If-None-Match': new_etag},
        )
        assert revalidated.status_code == 304
        assert len(node_queries) == 2
    finally:
        event.remove(engine, 'before_cursor_execute', count_node_queries)
