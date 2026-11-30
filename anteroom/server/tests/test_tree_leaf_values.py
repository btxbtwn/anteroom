from sqlalchemy import event, insert
from sqlalchemy.orm import Session

from test_seller_ownership import migration_engine  # noqa: F401
from anteroom.models.catalog import CategoryTree, CategoryTreeNode
from anteroom.services import schema_migrations
from anteroom.services.agent_categories import tree_leaves


def test_tree_leaves_returns_terminal_values_without_hydrating_the_tree(migration_engine):  # noqa: F811
    schema_migrations.ensure_schema(migration_engine)
    with Session(migration_engine) as db:
        db.add_all([CategoryTree(marketplace=market) for market in ('ebay', 'etsy', 'depop')])
        db.execute(insert(CategoryTreeNode), [
            {'marketplace': market, 'category_id': identity, 'parent_id': '',
             'path': path, 'label': path, 'is_leaf': leaf, 'has_children': children}
            for market, identity, path, leaf, children in [
                ('ebay', 'leaf', 'Clothing > Shirts', True, False),
                ('ebay', 'flagged', 'Clothing > Tops', True, True),
                ('ebay', 'terminal', 'Clothing > Tees', False, False),
                ('etsy', 'other', 'Clothing > Other', True, False),
                ('mercari', 'orphan', 'Missing tree > Leaf', True, False),
                *[('ebay', f'branch-{number}', f'Branch {number}', False, True) for number in range(1000)],
            ]
        ])
        db.commit()

    loaded = []

    def record_load(node, _context):
        loaded.append(node.category_id)

    event.listen(CategoryTreeNode, 'load', record_load)
    try:
        with Session(migration_engine) as db:
            assert sorted(tree_leaves(db, 'ebay'), key=lambda row: row['id']) == [
                {'id': 'flagged', 'path': 'Clothing > Tops'},
                {'id': 'leaf', 'path': 'Clothing > Shirts'},
                {'id': 'terminal', 'path': 'Clothing > Tees'},
            ]
            assert tree_leaves(db, 'etsy') == [{'id': 'other', 'path': 'Clothing > Other'}]
            assert tree_leaves(db, 'depop') == []
            assert tree_leaves(db, 'mercari') == []
    finally:
        event.remove(CategoryTreeNode, 'load', record_load)
    assert loaded == [], 'Concurrent worker reads must not hydrate every category node just to return leaf IDs and paths'


def _node_reads(engine):
    """Count statements that read category_tree_nodes on ``engine``."""
    reads = []

    def record(_connection, _cursor, statement, *_rest):
        if 'category_tree_nodes' in statement and statement.lstrip().upper().startswith('SELECT'):
            reads.append(statement)

    event.listen(engine, 'before_cursor_execute', record)
    return reads, lambda: event.remove(engine, 'before_cursor_execute', record)


def _tree(db, marketplace, content_hash, leaves):
    tree = db.get(CategoryTree, marketplace)
    if tree is None:
        tree = CategoryTree(marketplace=marketplace)
        db.add(tree)
    tree.content_hash = content_hash
    db.query(CategoryTreeNode).filter_by(marketplace=marketplace).delete()
    db.flush()
    db.execute(insert(CategoryTreeNode), [
        {'marketplace': marketplace, 'category_id': identity, 'parent_id': '', 'path': path, 'label': path,
         'is_leaf': True, 'has_children': False}
        for identity, path in leaves
    ])
    db.commit()


def test_a_stamped_tree_is_read_once_until_its_version_changes(migration_engine, monkeypatch):  # noqa: F811
    from anteroom.services import agent_categories

    monkeypatch.setattr(agent_categories, '_leaves', {})
    schema_migrations.ensure_schema(migration_engine)
    with Session(migration_engine) as db:
        _tree(db, 'ebay', 'version-1', [('1', 'Clothing > Shirts'), ('2', 'Clothing > Jeans')])
    reads, stop = _node_reads(migration_engine)
    try:
        with Session(migration_engine) as db:
            first = tree_leaves(db, 'ebay')
        with Session(migration_engine) as db:
            second = tree_leaves(db, 'ebay')
        assert sorted(first, key=lambda row: row['id']) == [
            {'id': '1', 'path': 'Clothing > Shirts'}, {'id': '2', 'path': 'Clothing > Jeans'}]
        assert second == first
        assert len(reads) == 1, 'the second call for the same version did not read the leaves again'

        # A caller that reorders or trims its list does not change what the next caller gets.
        second.clear()
        with Session(migration_engine) as db:
            assert tree_leaves(db, 'ebay') == first
        assert len(reads) == 1

        with Session(migration_engine) as db:
            _tree(db, 'ebay', 'version-2', [('3', 'Clothing > Coats')])
        del reads[:]
        with Session(migration_engine) as db:
            assert tree_leaves(db, 'ebay') == [{'id': '3', 'path': 'Clothing > Coats'}]
            assert tree_leaves(db, 'ebay') == [{'id': '3', 'path': 'Clothing > Coats'}]
        assert len(reads) == 1, 'a new version is read once'
    finally:
        stop()


def test_each_marketplace_keeps_its_own_leaves(migration_engine, monkeypatch):  # noqa: F811
    from anteroom.services import agent_categories

    monkeypatch.setattr(agent_categories, '_leaves', {})
    schema_migrations.ensure_schema(migration_engine)
    with Session(migration_engine) as db:
        # The same version text on two trees must not share rows.
        _tree(db, 'ebay', 'same', [('1', 'Clothing > Shirts')])
        _tree(db, 'etsy', 'same', [('9', 'Clothing > Tops')])
    with Session(migration_engine) as db:
        assert tree_leaves(db, 'ebay') == [{'id': '1', 'path': 'Clothing > Shirts'}]
        assert tree_leaves(db, 'etsy') == [{'id': '9', 'path': 'Clothing > Tops'}]
        assert tree_leaves(db, 'ebay') == [{'id': '1', 'path': 'Clothing > Shirts'}]


def test_a_tree_with_no_version_is_read_every_time(migration_engine, monkeypatch):  # noqa: F811
    from anteroom.services import agent_categories

    monkeypatch.setattr(agent_categories, '_leaves', {})
    schema_migrations.ensure_schema(migration_engine)
    with Session(migration_engine) as db:
        _tree(db, 'ebay', None, [('1', 'Clothing > Shirts')])
    reads, stop = _node_reads(migration_engine)
    try:
        with Session(migration_engine) as db:
            assert tree_leaves(db, 'ebay') == [{'id': '1', 'path': 'Clothing > Shirts'}]
        # Nothing stamps a hand-written tree, so a change to it must show at once.
        with Session(migration_engine) as db:
            db.execute(insert(CategoryTreeNode), [{'marketplace': 'ebay', 'category_id': '2', 'parent_id': '',
                'path': 'Clothing > Jeans', 'label': 'Jeans', 'is_leaf': True, 'has_children': False}])
            db.commit()
        with Session(migration_engine) as db:
            assert len(tree_leaves(db, 'ebay')) == 2
        assert len(reads) == 2
        assert agent_categories._leaves == {}
    finally:
        stop()
