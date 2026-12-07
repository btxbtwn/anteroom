import gzip
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from anteroom import category_trees_cli
from anteroom.routes import catalog
from anteroom.services import agent_categories, catalog_index, category_tree_seed
from anteroom.services.category_tree import MARKETPLACES
from anteroom.services.category_tree_seed import (
    ensure_seeded_category_trees,
    export_seed,
    import_seed,
    seed_matches,
    trees_complete,
)


class CategoryTreeSeedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.source = self.root / "source.db"
        self.target = self.root / "target.db"
        self.seed = self.root / "seed.json.gz"
        import sqlite3

        con = sqlite3.connect(self.source)
        con.executescript(
            """
            CREATE TABLE category_trees (
                marketplace VARCHAR NOT NULL PRIMARY KEY,
                roots_loaded BOOLEAN NOT NULL,
                status VARCHAR NOT NULL,
                error VARCHAR,
                source VARCHAR,
                updated_at DATETIME,
                content_hash VARCHAR
            );
            CREATE TABLE category_tree_nodes (
                marketplace VARCHAR NOT NULL,
                category_id VARCHAR NOT NULL,
                parent_id VARCHAR NOT NULL,
                path VARCHAR NOT NULL,
                label VARCHAR NOT NULL,
                is_leaf BOOLEAN NOT NULL,
                has_children BOOLEAN NOT NULL,
                children_loaded BOOLEAN NOT NULL,
                PRIMARY KEY (marketplace, category_id)
            );
            """
        )
        for marketplace in MARKETPLACES:
            con.execute(
                "INSERT INTO category_trees VALUES (?, 1, 'complete', NULL, 'seed-test', '2026-01-01', NULL)",
                (marketplace,),
            )
            con.execute(
                "INSERT INTO category_tree_nodes VALUES (?, ?, '__root', ?, ?, 1, 0, 1)",
                (marketplace, f"{marketplace}-root", marketplace.title(), marketplace.title()),
            )
        con.commit()
        con.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_export_requires_complete_trees(self):
        import sqlite3

        con = sqlite3.connect(self.source)
        con.execute("UPDATE category_trees SET status='paused' WHERE marketplace='ebay'")
        con.commit()
        con.close()
        with self.assertRaisesRegex(RuntimeError, "Incomplete marketplaces: ebay"):
            export_seed(self.source, self.seed)

    def test_round_trip_replaces_trees_and_marks_complete(self):
        result = export_seed(self.source, self.seed)
        self.assertEqual(result["nodes"], len(MARKETPLACES))
        self.assertTrue(self.seed.is_file())
        payload = json.loads(gzip.decompress(self.seed.read_bytes()))
        self.assertEqual(payload["version"], 1)
        self.assertEqual(set(payload["node_counts"]), set(MARKETPLACES))

        import sqlite3

        con = sqlite3.connect(self.target)
        con.execute(
            "CREATE TABLE category_trees (marketplace VARCHAR PRIMARY KEY, roots_loaded BOOLEAN, "
            "status VARCHAR, error VARCHAR, source VARCHAR, updated_at DATETIME, content_hash VARCHAR)"
        )
        con.execute(
            "CREATE TABLE category_tree_nodes (marketplace VARCHAR, category_id VARCHAR, "
            "parent_id VARCHAR, path VARCHAR, label VARCHAR, is_leaf BOOLEAN, "
            "has_children BOOLEAN, children_loaded BOOLEAN, PRIMARY KEY (marketplace, category_id))"
        )
        con.execute(
            "INSERT INTO category_trees VALUES ('ebay', 0, 'pending', 'old', NULL, NULL, NULL)"
        )
        con.execute(
            "INSERT INTO category_tree_nodes VALUES ('ebay', 'stale', '__root', 'Stale', 'Stale', 1, 0, 1)"
        )
        con.commit()
        con.close()

        imported = import_seed(self.target, self.seed)
        self.assertTrue(all(status == "complete" for status in imported["statuses"].values()))
        self.assertEqual(imported["node_counts"]["ebay"], 1)

        con = sqlite3.connect(self.target)
        stale = con.execute(
            "SELECT COUNT(*) FROM category_tree_nodes WHERE category_id='stale'"
        ).fetchone()[0]
        self.assertEqual(stale, 0)
        self.assertEqual(
            con.execute("SELECT COUNT(*) FROM category_trees").fetchone()[0],
            len(MARKETPLACES),
        )
        con.close()

    def test_category_tree_releases_connection_before_encoding(self):
        from sqlalchemy import create_engine

        engine = create_engine(f"sqlite:///{self.source}")
        encode = json.dumps
        try:
            with Session(engine) as db:
                def encode_after_read(*args, **kwargs):
                    self.assertFalse(db.in_transaction(), "category encoding held the read transaction")
                    return encode(*args, **kwargs)

                with patch.object(catalog.json, "dumps", side_effect=encode_after_read):
                    response = catalog.categories("general", None, db)
                self.assertEqual(json.loads(response.body)["nodes"][0]["label"], "General")
        finally:
            engine.dispose()

    def test_changed_nodes_invalidate_response_with_unchanged_seed_metadata(self):
        from sqlalchemy import create_engine

        from anteroom.routes.catalog import categories, _serialize_tree_nodes

        export_seed(self.source, self.seed)
        import_seed(self.target, self.seed)
        engine = create_engine(f"sqlite:///{self.target}")

        def response(etag=None):
            with Session(engine) as db:
                return categories("ebay", etag, db)

        try:
            with patch("anteroom.routes.catalog._serialize_tree_nodes", wraps=_serialize_tree_nodes) as serialize:
                first = response()
                etag = first.headers["etag"]
                import_seed(self.target, self.seed)
                self.assertEqual(response(etag).status_code, 304)
                self.assertEqual(serialize.call_count, 1)

                payload = json.loads(gzip.decompress(self.seed.read_bytes()))
                for node in payload["category_tree_nodes"]:
                    if node["marketplace"] == "ebay":
                        node["label"] = "Changed label"
                self.seed.write_bytes(gzip.compress(json.dumps(payload).encode()))
                import_seed(self.target, self.seed)
                refreshed = response(etag)
                self.assertEqual(refreshed.status_code, 200)
                self.assertNotEqual(refreshed.headers["etag"], etag)
                self.assertEqual(json.loads(refreshed.body)["nodes"][0]["label"], "Changed label")
                self.assertEqual(serialize.call_count, 2)
                self.assertTrue(seed_matches(self.target, self.seed))
        finally:
            engine.dispose()

    def test_seed_restore_cannot_reuse_a_body_cached_under_another_snapshot(self):
        from sqlalchemy import create_engine

        export_seed(self.source, self.seed)
        import_seed(self.target, self.seed)
        other = self.root / "other.json"
        payload = json.loads(gzip.decompress(self.seed.read_bytes()))
        for node in payload["category_tree_nodes"]:
            if node["marketplace"] == "ebay":
                node["label"] = "Seed B"
        other.write_text(json.dumps(payload))
        engine = create_engine(f"sqlite:///{self.target}")
        serialize = catalog._serialize_tree_nodes

        def interleaved(db, marketplace, **kwargs):
            import_seed(self.target, other)
            result = serialize(db, marketplace, **kwargs)
            import_seed(self.target, self.seed)
            return result

        try:
            with patch.object(catalog, "_serialize_tree_nodes", side_effect=interleaved):
                with Session(engine) as db:
                    first = catalog.categories("ebay", None, db)
            self.assertEqual(json.loads(first.body)["nodes"][0]["label"], "Seed B")
            with Session(engine) as db:
                restored = catalog.categories("ebay", None, db)
            self.assertEqual(json.loads(restored.body)["nodes"][0]["label"], "Ebay")
        finally:
            engine.dispose()

    def test_ensure_imports_when_incomplete_and_skips_when_complete(self):
        export_seed(self.source, self.seed)
        self.assertIsNone(ensure_seeded_category_trees(self.source, self.seed))
        self.assertTrue(trees_complete(self.source))

        result = ensure_seeded_category_trees(self.target, self.seed)
        self.assertIsNotNone(result)
        self.assertTrue(trees_complete(self.target))
        self.assertIsNone(ensure_seeded_category_trees(self.target, self.seed))

    def test_seed_matches_compares_the_database_rows_with_the_seed(self):
        import sqlite3

        export_seed(self.source, self.seed)
        self.assertFalse(seed_matches(self.target, self.seed))
        import_seed(self.target, self.seed)
        self.assertTrue(seed_matches(self.target, self.seed))

        # A changed label, a changed tree timestamp or an extra node all count.
        for statement in (
            "UPDATE category_tree_nodes SET label='Renamed' WHERE marketplace='ebay'",
            "UPDATE category_trees SET updated_at='2026-02-02 00:00:00.000000' WHERE marketplace='etsy'",
            "INSERT INTO category_tree_nodes VALUES ('ebay', 'extra', '__root', 'Extra', 'Extra', 1, 0, 1)",
        ):
            import_seed(self.target, self.seed)
            con = sqlite3.connect(self.target)
            con.execute(statement)
            con.commit()
            con.close()
            self.assertFalse(seed_matches(self.target, self.seed), statement)

    def test_import_if_changed_leaves_a_matching_database_alone(self):
        export_seed(self.source, self.seed)
        argv = ["import", "--if-changed", "--db", str(self.target), "--seed", str(self.seed)]
        with patch("anteroom.category_trees_cli.import_seed", wraps=import_seed) as imported:
            with redirect_stdout(io.StringIO()):
                self.assertEqual(category_trees_cli.main(argv), 0)
            self.assertEqual(imported.call_count, 1)
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(category_trees_cli.main(argv), 0)
            self.assertEqual(imported.call_count, 1)
        self.assertTrue(json.loads(out.getvalue())["unchanged"])


# The rest run against the seed this build ships, as a hosted deploy does (#2782).


@pytest.fixture
def shipped(migrated_engine):
    import_seed(migrated_engine)
    return migrated_engine


def _node_reads(engine):
    """Each SELECT on category_tree_nodes, with the rows Postgres sent back for it."""
    reads = []

    def record(_connection, cursor, statement, *_rest):
        if "category_tree_nodes" in statement and statement.lstrip().upper().startswith("SELECT"):
            reads.append((statement, cursor.rowcount))

    event.listen(engine, "after_cursor_execute", record)
    return reads


def _only_counted(reads) -> bool:
    return all("count(" in statement for statement, _rows in reads)


def _change(engine, statement: str) -> None:
    with engine.begin() as connection:
        connection.execute(text(statement))


_ONE_EBAY_NODE = (
    "marketplace='ebay' AND category_id="
    "(SELECT min(category_id) FROM category_tree_nodes WHERE marketplace='ebay')"
)


def test_a_matching_postgres_database_is_checked_without_downloading_its_nodes(shipped):
    if shipped.dialect.name != "postgresql":
        pytest.skip("a SQLite file is local, so its rows are compared directly")
    reads = _node_reads(shipped)

    assert seed_matches(shipped)

    assert reads
    assert sum(rows for _statement, rows in reads) <= 2 * len(MARKETPLACES)


@pytest.mark.parametrize("drift", [
    f"UPDATE category_tree_nodes SET label=label || ' ' WHERE {_ONE_EBAY_NODE}",
    f"UPDATE category_tree_nodes SET parent_id='moved' WHERE {_ONE_EBAY_NODE}",
    f"UPDATE category_tree_nodes SET children_loaded=NOT children_loaded WHERE {_ONE_EBAY_NODE}",
    f"UPDATE category_tree_nodes SET category_id='renumbered' WHERE {_ONE_EBAY_NODE}",
    f"DELETE FROM category_tree_nodes WHERE {_ONE_EBAY_NODE}",
    "INSERT INTO category_tree_nodes VALUES "
    "('ebay', 'extra', '__root', 'Extra', 'Extra', true, false, true)",
    "UPDATE category_trees SET content_hash='other' WHERE marketplace='ebay'",
])
def test_any_drift_from_the_seed_is_found_even_with_an_unchanged_hash(shipped, drift):
    assert seed_matches(shipped)
    _change(shipped, drift)
    assert not seed_matches(shipped)


def _category_index_rows(db):
    return sorted(catalog_index._category_rows(db))


def _fallback_hits(db):
    return catalog_index._lexical_fallback(
        db, "men shirts", marketplace="ebay", kind="category", top_k=25, path_prefix="",
    )


def _agent_leaves(db):
    return sorted(agent_categories.tree_leaves(db, "ebay"), key=lambda leaf: leaf["id"])


def _picker_nodes(db):
    body = json.loads(catalog.categories("mercari", None, db).body)
    assert body["complete"]
    return sorted(body["nodes"], key=lambda node: node["id"])


_READERS = [
    (_category_index_rows, "ebay"),
    (_fallback_hits, "ebay"),
    (_agent_leaves, "ebay"),
    (_picker_nodes, "mercari"),
]


@pytest.mark.parametrize(("read", "marketplace"), _READERS)
@pytest.mark.parametrize("difference", [
    "UPDATE category_trees SET content_hash='other' WHERE marketplace='{}'",
    "INSERT INTO category_tree_nodes VALUES "
    "('{}', 'extra', '__root', 'Men > Extra shirts', 'Extra shirts', true, false, true)",
])
def test_whole_tree_readers_download_nodes_only_when_the_database_differs(shipped, read, marketplace, difference):
    reads = _node_reads(shipped)
    with Session(shipped) as db:
        from_seed = read(db)
    assert from_seed
    assert _only_counted(reads)

    _change(shipped, difference.format(marketplace))
    # A freshly started process: nothing kept in memory from the first read.
    agent_categories._leaves.clear()
    catalog._TREE_CACHE.clear()
    del reads[:]
    with Session(shipped) as db:
        from_database = read(db)
    assert not _only_counted(reads)
    if difference.startswith("UPDATE"):
        # Same nodes under another version: both sources answer alike.
        assert from_database == from_seed


def test_without_a_bundled_seed_the_database_is_read(shipped, tmp_path, monkeypatch):
    monkeypatch.setattr(category_tree_seed, "default_seed_path", lambda: tmp_path / "absent.json.gz")
    reads = _node_reads(shipped)
    with Session(shipped) as db:
        assert catalog_index._category_rows(db)
    assert not _only_counted(reads)


def test_a_tree_the_build_did_not_ship_sends_the_whole_index_to_the_database(shipped):
    _change(shipped, "INSERT INTO category_trees (marketplace, roots_loaded, status) "
                     "VALUES ('vinted', true, 'complete')")
    reads = _node_reads(shipped)
    with Session(shipped) as db:
        assert catalog_index._category_rows(db)
    assert not _only_counted(reads)


def test_the_picker_keeps_an_alphabetical_order_when_served_from_the_seed(shipped):
    with Session(shipped) as db:
        nodes = json.loads(catalog.categories("mercari", None, db).body)["nodes"]
    paths = [node["path"].casefold() for node in nodes]
    assert paths == sorted(paths)


if __name__ == "__main__":
    unittest.main()
