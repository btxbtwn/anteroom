"""Marketplace leaf schemas Studio can answer without a browser.

A leaf's field schema comes from the cache (``category_field_schemas``), from
the seeded category trees, or, for Mercari, from the public sizes file. eBay
and Etsy forms add their live API schema on top in ``direct_categories``.
"""
from __future__ import annotations

import json
import logging
from collections import defaultdict
from pathlib import Path
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from anteroom.config import DATA_DIR
from anteroom.models.catalog import CategoryTreeNode
from anteroom.services.vendoo_specifics import MERCARI_STATIC_URL, FieldSpec, mercari_specifics

log = logging.getLogger("anteroom.leaf_schemas")

LOOKUP_TIMEOUT_SEC = 10.0
# Condition and colour encodings learned from the seller's own items. Direct
# listing reads it to encode a marketplace form; nothing writes it any more.
SCHEMA_FILE = "vendoo-item-schema.json"
_schema_cache: tuple[Path, int, int, dict[str, Any]] | None = None


def schema_path() -> Path:
    return Path(DATA_DIR) / SCHEMA_FILE


def load_schema() -> dict[str, Any] | None:
    global _schema_cache
    path = schema_path()
    try:
        stat = path.stat()
    except OSError:
        return None
    cached = _schema_cache
    if cached is not None and cached[0] == path and cached[1] == stat.st_mtime_ns and cached[2] == stat.st_size:
        return cached[3]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    _schema_cache = (path, stat.st_mtime_ns, stat.st_size, data)
    return data


def tree_leaf(marketplace: str, path: str, *, db=None) -> dict[str, Any] | None:
    """Exact leaf from the seeded tree, when present."""
    from anteroom.database import SessionLocal
    from anteroom.services.vendoo_categories import path_parts

    wanted = " > ".join(path_parts(path))
    if not wanted:
        return None
    key = (marketplace, wanted)
    try:
        if db is not None:
            with db.begin_nested():
                return tree_leaves(db, {key}).get(key)
        with SessionLocal() as session:
            return tree_leaves(session, {key}).get(key)
    except SQLAlchemyError:
        return None


def tree_leaves(db: Session, keys: set[tuple[str, str]]) -> dict[tuple[str, str], dict[str, Any]]:
    """Read requested leaves and their ancestors together, using exact normalized paths."""
    from anteroom.services.vendoo_categories import path_parts

    if not keys:
        return {}
    paths: dict[str, set[str]] = defaultdict(set)
    for marketplace, path in keys:
        paths[marketplace].add(path)
    node = CategoryTreeNode.__table__
    # Some Mercari nodes marked as leaves have children, so the sell form
    # treats them as parents.
    leaves = select(node).where(
        or_(*(and_(node.c.marketplace == market, node.c.path.in_(wanted)) for market, wanted in paths.items())),
        node.c.is_leaf.is_(True),
        or_(node.c.marketplace != "mercari", node.c.has_children.is_(False)),
    ).cte("requested_leaves")
    tree = select(leaves).cte("leaf_ancestors", recursive=True)
    # UNION also terminates if a stored parent chain has a cycle.
    tree = tree.union(select(node).join(tree, and_(
        node.c.marketplace == tree.c.marketplace, node.c.category_id == tree.c.parent_id,
    )))
    rows = db.execute(select(tree).order_by(tree.c.category_id)).all()
    parents = {(row.marketplace, row.category_id): row.parent_id for row in rows}
    hits: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        key = (row.marketplace, row.path)
        if key not in keys or key in hits or not row.is_leaf or (row.marketplace == "mercari" and row.has_children):
            continue
        chain: list[str] = []
        seen = {row.category_id}
        parent = row.parent_id
        while parent and not parent.startswith("__") and parent not in {"root", "0"}:
            chain.append(parent)
            if parent in seen:
                break
            seen.add(parent)
            parent = parents.get((row.marketplace, parent))
        # The same shape as a category_search hit.
        hits[key] = {
            "id": row.category_id,
            "is_leaf": True,
            "has_children": bool(row.has_children),
            "last_subcategory_label": row.label,
            "all_category_label": path_parts(row.path),
            "parent_category_id_path": list(reversed(chain)),
        }
    return hits


async def mercari_fields(category_id: str) -> dict[str, FieldSpec]:
    """Mercari's size options for one category, from Vendoo's static asset.

    Needs no Vendoo session and no extension — the file is public — so this is
    a plain server-side fetch rather than a browser round trip.
    """
    import httpx

    try:
        async with httpx.AsyncClient(timeout=LOOKUP_TIMEOUT_SEC) as client:
            res = await client.get(MERCARI_STATIC_URL, headers={"Accept-Encoding": "gzip"})
            res.raise_for_status()
            master = res.json()
    except Exception as exc:  # noqa: BLE001 - a missing schema is not fatal
        log.info("No Mercari size data: %s", exc)
        return {}
    return mercari_specifics(master, category_id)


async def leaf_specifics(marketplace: str, category_id: str) -> dict[str, FieldSpec]:
    """One marketplace leaf's schema: cached, else Mercari's public file, else empty."""
    from anteroom.services.category_fields import load_fields, save_fields

    if not category_id:
        return {}
    cached = load_fields(marketplace, category_id)
    if cached is not None or marketplace != "mercari":
        return cached or {}
    specs = await mercari_fields(category_id)
    if specs:
        save_fields(marketplace, category_id, specs)
    return specs
