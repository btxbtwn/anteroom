from datetime import datetime
import hashlib
import json
import threading
from typing import Any, cast
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from sqlalchemy.orm import Session

from anteroom import request_phases
from anteroom.database import get_db
from anteroom.models.catalog import (
    CategoryNode,
    CategorySchema,
    CategoryTree,
    CategoryTreeNode,
)
from anteroom.services.category_tree_seed import bundled_trees

router = APIRouter(prefix="/api/catalog", tags=["catalog"])

# Complete category trees (eBay alone has ~20.5k rows) only change when an
# operator imports a new seed, which versions the node content as well as its metadata. Cache the
# encoded JSON per engine and marketplace so repeated picker loads do not scan
# and serialize 20k ORM rows on every request.
_TREE_CACHE_LOCK = threading.Lock()
_TreeVersion = tuple[datetime, str | None, str | None]
_TREE_CACHE: WeakKeyDictionary[Any, dict[str, tuple[_TreeVersion, bytes, str]]] = WeakKeyDictionary()
_DROPDOWN_CACHE: WeakKeyDictionary[Any, tuple[_TreeVersion, bytes, str]] = WeakKeyDictionary()


def _etag_matches(header: str | None, etag: str) -> bool:
    if not isinstance(header, str) or not header.strip():
        return False
    target = etag.removeprefix("W/")
    for candidate in header.split(","):
        cleaned = candidate.strip()
        if cleaned == "*" or cleaned.removeprefix("W/") == target:
            return True
    return False


def _tree_nodes(db: Session, marketplace: str) -> tuple[Any, list]:
    """The tree's (status, updated_at, source, content_hash) and its nodes in picker order."""
    seeded = bundled_trees(db, marketplace)
    if seeded is not None:
        # The version row names the content_hash these shipped nodes have.
        tree = seeded.trees[marketplace]
        return (
            (tree.status, tree.updated_at, tree.source, tree.content_hash),
            # Pickers list categories as sent: alphabetical whatever the case.
            [node[1:] for node in sorted(seeded.nodes, key=lambda node: node.path.casefold())],
        )
    rows = (
        db.query(
            CategoryTreeNode.category_id,
            CategoryTreeNode.parent_id,
            CategoryTreeNode.path,
            CategoryTreeNode.label,
            CategoryTreeNode.is_leaf,
            CategoryTreeNode.has_children,
            CategoryTree.status,
            CategoryTree.updated_at,
            CategoryTree.source,
            CategoryTree.content_hash,
        )
        .select_from(CategoryTree)
        .outerjoin(CategoryTreeNode, CategoryTreeNode.marketplace == CategoryTree.marketplace)
        .filter(CategoryTree.marketplace == marketplace)
        .order_by(CategoryTreeNode.path)
        .all()
    )
    # A single statement binds the cache version to the nodes' snapshot, even
    # under READ COMMITTED and when a seed is imported and then restored.
    return (
        rows[0][6:] if rows else (None, None, None, None),
        [row[:6] for row in rows if row[0] is not None],
    )


def _serialize_tree_nodes(db: Session, marketplace: str) -> tuple[bytes, str, _TreeVersion | None]:
    with request_phases.measure('db_read_ms'):
        (status, updated_at, source, content_hash), nodes = _tree_nodes(db, marketplace)
        # The reads returned scalar rows. Release the connection before building
        # and encoding a response that can contain tens of thousands of nodes.
        db.rollback()
    version = (updated_at, source, content_hash) if status == "complete" and updated_at is not None else None
    with request_phases.measure('encode_ms'):
        body = json.dumps(
            {
                "coverage": "tree",
                "complete": status == "complete",
                "nodes": [
                    {
                        "id": category_id,
                        "parent_id": parent_id,
                        "path": path,
                        "label": label,
                        "is_leaf": is_leaf,
                        "has_children": has_children,
                    }
                    for category_id, parent_id, path, label, is_leaf, has_children in nodes
                ],
            },
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        etag = f'"{hashlib.sha256(body).hexdigest()[:16]}"'
    return body, etag, version


@router.get("/categories")
def categories(
    marketplace: str = "general",
    if_none_match: str | None = Header(default=None),
    db: Session = Depends(get_db, scope="function"),
):
    from anteroom.services.seller_region import seller_region

    if marketplace == "ebay" and seller_region(db=db).country != "US":
        # The synced tree is eBay US's. Sellers on another eBay site search
        # that site's categories instead, as the web picker does.
        return {"coverage": "observed", "complete": False, "nodes": []}
    tree = db.get(CategoryTree, marketplace)
    if tree:
        bind = db.get_bind()
        engine = getattr(bind, "engine", bind)
        version = (tree.updated_at, tree.source, tree.content_hash) if tree.status == "complete" and tree.updated_at is not None else None
        cached = None
        if version is not None:
            with _TREE_CACHE_LOCK:
                cached = _TREE_CACHE.get(engine, {}).get(marketplace)
        if cached is not None and cached[0] == version:
            _, body, etag = cached
        else:
            body, etag, version = _serialize_tree_nodes(db, marketplace)
            if version is None:
                return Response(body, media_type="application/json")
            with _TREE_CACHE_LOCK:
                by_marketplace = _TREE_CACHE.get(engine)
                if by_marketplace is None:
                    by_marketplace = {}
                    _TREE_CACHE[engine] = by_marketplace
                by_marketplace[marketplace] = (version, body, etag)
        headers = {"Cache-Control": "private, no-cache", "ETag": etag}
        if _etag_matches(if_none_match, etag):
            return Response(status_code=304, headers=headers)
        return Response(body, media_type="application/json", headers=headers)
    rows = db.query(CategoryNode).filter_by(marketplace=marketplace).order_by(CategoryNode.path).all()
    return {"coverage": "observed", "complete": False, "nodes": [{
        "path": row.path, "parent_path": row.parent_path, "label": row.label,
        "observed_at": cast(datetime, row.observed_at).isoformat(),
    } for row in rows]}


@router.get("/search")
def search(
    q: str,
    marketplace: str | None = None,
    kind: str = "all",
    top_k: int = 15,
    db: Session = Depends(get_db, scope="function"),
):
    from anteroom.services.catalog_index import SEARCH_KINDS, search_catalog

    query = q.strip()
    if not query:
        raise HTTPException(400, "q is required")
    if kind not in SEARCH_KINDS:
        raise HTTPException(400, "kind must be category, schema, option, fill, or all")
    top_k = max(1, min(top_k, 50))
    try:
        hits = search_catalog(db, query, marketplace=marketplace or None, kind=kind, top_k=top_k)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"query": query, "kind": kind, "marketplace": marketplace, "results": hits}


def _depop_dropdown_state(db: Session) -> tuple[_TreeVersion | None, list[str]]:
    """The Depop tree version (when complete) and its leaf product-type slugs."""
    from anteroom.services.category_tree import depop_product_types, product_type_slugs

    seeded = bundled_trees(db, "depop")
    if seeded is not None:
        tree = seeded.trees["depop"]
        version = (
            (tree.updated_at, tree.source, tree.content_hash)
            if tree.status == "complete" and tree.updated_at is not None
            else None
        )
        return version, product_type_slugs(node.category_id for node in seeded.nodes if node.is_leaf)

    rows = (
        db.query(
            CategoryTreeNode.category_id,
            CategoryTree.status,
            CategoryTree.updated_at,
            CategoryTree.source,
            CategoryTree.content_hash,
        )
        .select_from(CategoryTree)
        .outerjoin(
            CategoryTreeNode,
            (CategoryTreeNode.marketplace == CategoryTree.marketplace) & CategoryTreeNode.is_leaf.is_(True),
        )
        .filter(CategoryTree.marketplace == "depop")
        .all()
    )
    if rows:
        status, updated_at, source, content_hash = rows[0][1:]
        version = (updated_at, source, content_hash) if status == "complete" and updated_at is not None else None
        return version, product_type_slugs(row[0] for row in rows if row[0] is not None)
    return None, depop_product_types(db)


def _serialize_dropdown_options(db: Session) -> tuple[bytes, str, _TreeVersion | None]:
    from anteroom.models.listing_values import marketplace_dropdown_forms
    from anteroom.services.bottoms_sizes import WOMENS_NUMERIC

    with request_phases.measure('db_read_ms'):
        version, product_types = _depop_dropdown_state(db)
        db.rollback()
    with request_phases.measure('encode_ms'):
        forms = {marketplace: dict(fields) for marketplace, fields in marketplace_dropdown_forms().items()}
        # General stores the tag. The Vendoo reference was captured on a men's
        # category and does not cover numeric apparel sizes.
        general = forms.setdefault("vendoo", {})
        general["usSize"] = list(dict.fromkeys([*general.get("usSize", []), *WOMENS_NUMERIC]))
        if product_types:
            forms.setdefault("depop", {})["productType"] = product_types
        body = json.dumps(
            {"forms": forms},
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        etag = f'"{hashlib.sha256(body).hexdigest()[:16]}"'
    return body, etag, version


@router.get("/dropdown-options")
def dropdown_options(
    if_none_match: str | None = Header(default=None),
    db: Session = Depends(get_db, scope="function"),
):
    """Static Vendoo dropdown lists from the skill reference scrape.

    Used by the Forms editor when a category schema has not been cached yet, so
    sellers can pick valid condition / style / shipping values without guessing.
    Depop product types come from the category tree: each leaf id's suffix.
    """
    tree = db.get(CategoryTree, "depop")
    bind = db.get_bind()
    engine = getattr(bind, "engine", bind)
    version = (
        (tree.updated_at, tree.source, tree.content_hash)
        if tree is not None and tree.status == "complete" and tree.updated_at is not None
        else None
    )
    cached = None
    if version is not None:
        with _TREE_CACHE_LOCK:
            cached = _DROPDOWN_CACHE.get(engine)
    if cached is not None and cached[0] == version:
        _, body, etag = cached
    else:
        body, etag, version = _serialize_dropdown_options(db)
        if version is not None:
            with _TREE_CACHE_LOCK:
                _DROPDOWN_CACHE[engine] = (version, body, etag)
    headers = {"Cache-Control": "private, no-cache", "ETag": etag}
    if _etag_matches(if_none_match, etag):
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)


@router.get("/fields")
def fields(marketplace: str, category_id: str):
    """Vendoo's field list for one marketplace category.

    Every field that category renders, including the optional ones it unlocks,
    with ``required``, ``multi`` and the coded options each accepts. Served from
    the cache the create path fills, so this needs no Chrome session.
    """
    from anteroom.services.category_fields import load_rows

    rows = load_rows(marketplace, category_id)
    if rows is None:
        raise HTTPException(
            404,
            f"No cached field schema for {marketplace} category {category_id}. "
            "Create or refresh a listing in that category to fetch it.",
        )
    return {
        "marketplace": marketplace,
        "category_id": category_id,
        "required": [row["key"] for row in rows if row.get("required")],
        "fields": rows,
    }


@router.get("/schema")
def schema(category_path: str, db: Session = Depends(get_db, scope="function")):
    rows = db.query(CategorySchema).filter_by(general_path=category_path).all()
    return {row.marketplace: {"category_path": row.category_path, "fields": row.fields,
                             "observed_at": cast(datetime, row.observed_at).isoformat()} for row in rows}


@router.get("/choice-lists/{name}")
def choice_list(name: str, v: str = ""):
    """A marketplace choice list a form names. Its URL carries the version, so the browser keeps it."""
    from anteroom.services.choice_lists import choice_list as read

    listed = read(name)
    if listed is None:
        raise HTTPException(404, "Unknown choice list")
    body, version = listed
    cache = "private, max-age=31536000, immutable" if v == version else "no-cache"
    return Response(
        body,
        media_type="application/json",
        headers={"Cache-Control": cache, "X-Choice-List-Version": version},
    )
