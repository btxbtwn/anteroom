"""eBay's synced category tree is eBay US's. Sellers on another eBay site search their own site instead."""
from fastapi.testclient import TestClient

from anteroom.database import SessionLocal
from anteroom.main import app
from anteroom.models.catalog import CategoryNode
from anteroom.services.seller_region import set_seller_region


def _observe(marketplace: str, path: str) -> None:
    parent = path.rsplit(" > ", 1)[0]
    with SessionLocal() as db:
        db.add(CategoryNode(marketplace=marketplace, path=path, parent_path=parent, label=path.rsplit(" > ", 1)[-1]))
        db.commit()


def test_ebay_category_tree_is_offered_only_to_us_sellers():
    _observe("ebay", "Clothing > Women > Coats")
    _observe("depop", "Womenswear > Coats")
    client = TestClient(app)
    try:
        set_seller_region("US")
        us = client.get("/api/catalog/categories", params={"marketplace": "ebay"})
        assert us.status_code == 200
        assert [node["path"] for node in us.json()["nodes"]] == ["Clothing > Women > Coats"]

        set_seller_region("GB")
        gb = client.get("/api/catalog/categories", params={"marketplace": "ebay"})
        assert gb.status_code == 200
        # No US categories, and not complete: the iPhone picker then searches eBay's own site.
        assert gb.json()["nodes"] == []
        assert gb.json()["complete"] is False
        depop = client.get("/api/catalog/categories", params={"marketplace": "depop"})
        assert [node["path"] for node in depop.json()["nodes"]] == ["Womenswear > Coats"]
    finally:
        set_seller_region("US")


def test_dropdown_options_etag_304_and_depop_tree_invalidation():
    from datetime import UTC, datetime

    from sqlalchemy import event

    from anteroom.database import engine
    from anteroom.models.catalog import CategoryTree, CategoryTreeNode

    with SessionLocal() as db:
        db.merge(CategoryTree(
            marketplace="depop",
            status="complete",
            source="test",
            content_hash="hash-v1",
            updated_at=datetime(2026, 1, 1, tzinfo=UTC),
        ))
        db.merge(CategoryTreeNode(
            marketplace="depop",
            category_id="womenswear_coats",
            parent_id="depop-root",
            path="Womenswear > Coats",
            label="Coats",
            is_leaf=True,
            has_children=False,
        ))
        db.commit()

    client = TestClient(app)
    node_queries: list[str] = []

    def count_node_queries(_conn, _cursor, statement, *_args):
        if "category_tree_nodes" in statement.lower():
            node_queries.append(statement)

    event.listen(engine, "before_cursor_execute", count_node_queries)
    try:
        first = client.get("/api/catalog/dropdown-options")
        assert first.status_code == 200, first.text
        etag = first.headers.get("etag")
        assert etag
        assert first.headers.get("cache-control") == "private, no-cache"
        assert "coats" in first.json()["forms"]["depop"]["productType"]
        assert len(node_queries) == 1

        second = client.get("/api/catalog/dropdown-options")
        assert second.status_code == 200
        assert second.headers.get("etag") == etag
        assert second.json() == first.json()
        assert len(node_queries) == 1

        not_modified = client.get("/api/catalog/dropdown-options", headers={"If-None-Match": etag})
        assert not_modified.status_code == 304
        assert not_modified.content == b""
        assert not_modified.headers.get("etag") == etag
        assert not_modified.headers.get("cache-control") == "private, no-cache"
        assert len(node_queries) == 1

        # Updating the Depop CategoryTree version + leaf nodes invalidates the ETag immediately.
        with SessionLocal() as db:
            db.merge(CategoryTree(
                marketplace="depop",
                status="complete",
                source="test",
                content_hash="hash-v2",
                updated_at=datetime(2026, 1, 2, tzinfo=UTC),
            ))
            db.merge(CategoryTreeNode(
                marketplace="depop",
                category_id="womenswear_cardigans",
                parent_id="depop-root",
                path="Womenswear > Cardigans",
                label="Cardigans",
                is_leaf=True,
                has_children=False,
            ))
            db.commit()

        node_queries.clear()
        refreshed = client.get("/api/catalog/dropdown-options", headers={"If-None-Match": etag})
        assert refreshed.status_code == 200
        new_etag = refreshed.headers.get("etag")
        assert new_etag and new_etag != etag
        assert "cardigans" in refreshed.json()["forms"]["depop"]["productType"]
        assert len(node_queries) == 1

        revalidated = client.get("/api/catalog/dropdown-options", headers={"If-None-Match": new_etag})
        assert revalidated.status_code == 304
        assert len(node_queries) == 1
    finally:
        event.remove(engine, "before_cursor_execute", count_node_queries)
