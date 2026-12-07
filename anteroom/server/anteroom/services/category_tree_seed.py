"""Export and import the six marketplace category trees (no listings or secrets).

Each export and import function takes the database as an Engine, or as a SQLite
file path for the CLI, which works on the packaged Mac app's file.

The seed also ships inside every build, so a reader that needs a whole tree uses
``bundled_trees`` and downloads the node rows only when the database differs.
"""
from __future__ import annotations

import hashlib
import gzip
import json
import threading
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, UTC
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple, cast

from sqlalchemy import (
    Boolean, Engine, Integer, Table, create_engine, delete, func, inspect, insert, literal, select,
)
from sqlalchemy import cast as sql_cast
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.engine import Row
from sqlalchemy.orm import Session

from anteroom.services.category_tree import MARKETPLACES

SEED_VERSION = 1
SEED_NAME = "category-trees-seed.json.gz"
PACKAGED_DB = Path.home() / "Library" / "Application Support" / "Anteroom" / "anteroom.db"
INSERT_BATCH = 5000
# Between the values of one node, and between nodes, in a tree's digest.
_FIELD_BREAK = "\x1f"
_ROW_BREAK = "\x1e"


def default_seed_path() -> Path:
    from anteroom.config import resource_root

    bundled = resource_root() / "data" / SEED_NAME
    if bundled.is_file():
        return bundled
    return Path(__file__).resolve().parents[3] / "data" / SEED_NAME


@lru_cache(maxsize=1)
def general_category_paths() -> dict[str, bool]:
    """Every General category path, case-folded, mapped to whether it is final (no subcategories).

    Read once from the seed the trees are loaded from.
    """
    payload = _read_seed(default_seed_path())
    return {
        node["path"].casefold(): bool(node.get("is_leaf")) and not node.get("has_children")
        for node in payload["category_tree_nodes"]
        if node["marketplace"] == "general"
    }


def default_db_path() -> Path:
    """Packaged Mac app DB path (CLI default)."""
    return PACKAGED_DB


def _tables() -> tuple[Table, Table]:
    from anteroom.models.catalog import CategoryTree, CategoryTreeNode

    return cast(Table, CategoryTree.__table__), cast(Table, CategoryTreeNode.__table__)


def _engine(target: Engine | Path | None) -> Engine:
    if target is None:
        from anteroom.database import engine

        return engine
    if isinstance(target, Engine):
        return target
    return create_engine(f"sqlite:///{target}")


def _has_tables(engine: Engine, *names: str) -> bool:
    existing = set(inspect(engine).get_table_names())
    return all(name in existing for name in names)


def trees_complete(target: Engine | Path | None = None) -> bool:
    if isinstance(target, Path) and not target.is_file():
        return False
    engine = _engine(target)
    if not _has_tables(engine, "category_trees"):
        return False
    trees, _nodes = _tables()
    with engine.connect() as connection:
        rows = dict(connection.execute(
            select(trees.c.marketplace, trees.c.status).where(trees.c.marketplace.in_(MARKETPLACES))
        ).all())
    return all(rows.get(marketplace) == "complete" for marketplace in MARKETPLACES)


def ensure_seeded_category_trees(
    target: Engine | Path | None = None,
    seed_path: Path | None = None,
) -> dict | None:
    """Import the bundled seed when any of the six trees is missing or incomplete."""
    if trees_complete(target):
        return None
    seed = seed_path or default_seed_path()
    if not seed.is_file():
        return None
    return import_seed(target, seed)


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _moment(value) -> datetime:
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return _utcnow()


def _read_seed(path: Path) -> dict:
    raw = path.read_bytes()
    if path.suffix == ".gz" or raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    payload = json.loads(raw.decode("utf-8"))
    if payload.get("version") != SEED_VERSION:
        raise ValueError(f"Unsupported seed version: {payload.get('version')!r}")
    trees = payload.get("category_trees")
    nodes = payload.get("category_tree_nodes")
    if not isinstance(trees, list) or not isinstance(nodes, list):
        raise ValueError("Seed must include category_trees and category_tree_nodes lists")
    return payload


def export_seed(source: Engine | Path, seed_path: Path) -> dict:
    """Write only category_trees + category_tree_nodes for the six marketplaces."""
    if isinstance(source, Path) and not source.is_file():
        raise FileNotFoundError(f"Database not found: {source}")
    engine = _engine(source)
    if not _has_tables(engine, "category_trees", "category_tree_nodes"):
        raise RuntimeError(f"{engine.url} has no category tree tables")
    trees_table, nodes_table = _tables()
    with engine.connect() as connection:
        trees = []
        for row in connection.execute(
            select(
                trees_table.c.marketplace, trees_table.c.roots_loaded, trees_table.c.status,
                trees_table.c.error, trees_table.c.source, trees_table.c.updated_at,
            ).where(trees_table.c.marketplace.in_(MARKETPLACES)).order_by(trees_table.c.marketplace)
        ).mappings():
            item = dict(row)
            item["roots_loaded"] = bool(item["roots_loaded"])
            stamp = item["updated_at"]
            item["updated_at"] = stamp.isoformat(sep=" ") if isinstance(stamp, datetime) else stamp
            trees.append(item)
        found = {tree["marketplace"] for tree in trees}
        missing = [mp for mp in MARKETPLACES if mp not in found]
        if missing:
            raise RuntimeError("Missing marketplaces in category_trees: " + ", ".join(missing))
        incomplete = [tree["marketplace"] for tree in trees if tree["status"] != "complete"]
        if incomplete:
            raise RuntimeError("Incomplete marketplaces: " + ", ".join(incomplete))
        nodes = []
        for row in connection.execute(
            select(
                nodes_table.c.marketplace, nodes_table.c.category_id, nodes_table.c.parent_id,
                nodes_table.c.path, nodes_table.c.label, nodes_table.c.is_leaf,
                nodes_table.c.has_children, nodes_table.c.children_loaded,
            ).where(nodes_table.c.marketplace.in_(MARKETPLACES))
            .order_by(nodes_table.c.marketplace, nodes_table.c.path)
        ).mappings():
            item = dict(row)
            for key in ("is_leaf", "has_children", "children_loaded"):
                item[key] = bool(item[key])
            nodes.append(item)
    counts = {mp: 0 for mp in MARKETPLACES}
    for node in nodes:
        counts[node["marketplace"]] += 1
    empty = [mp for mp, count in counts.items() if count == 0]
    if empty:
        raise RuntimeError("Marketplaces with zero nodes: " + ", ".join(empty))
    payload = {
        "version": SEED_VERSION,
        "marketplaces": list(MARKETPLACES),
        "exported_at": _utcnow().isoformat(sep=" "),
        "node_counts": counts,
        "category_trees": trees,
        "category_tree_nodes": nodes,
    }

    seed_path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if seed_path.suffix == ".gz" or str(seed_path).endswith(".json.gz"):
        seed_path.write_bytes(gzip.compress(body, compresslevel=9))
    else:
        seed_path.write_bytes(body)
    return {"seed": str(seed_path), "node_counts": counts, "nodes": len(nodes)}


def _seed_rows(seed_path: Path) -> tuple[list[dict], list[dict]]:
    """The category_trees and category_tree_nodes rows an import of this seed writes."""
    if not seed_path.is_file():
        raise FileNotFoundError(f"Seed not found: {seed_path}")
    payload = _read_seed(seed_path)
    by_marketplace = {tree["marketplace"]: tree for tree in payload["category_trees"]}
    missing = [mp for mp in MARKETPLACES if mp not in by_marketplace]
    if missing:
        raise RuntimeError("Seed missing marketplaces: " + ", ".join(missing))
    now = _utcnow()
    trees = [
        {
            "marketplace": marketplace,
            "roots_loaded": bool(by_marketplace[marketplace].get("roots_loaded", True)),
            "status": "complete",
            "error": None,
            "source": by_marketplace[marketplace].get("source"),
            "updated_at": _moment(by_marketplace[marketplace].get("updated_at") or now),
        }
        for marketplace in MARKETPLACES
    ]
    nodes = [
        {
            "marketplace": node["marketplace"],
            "category_id": node["category_id"],
            "parent_id": node["parent_id"],
            "path": node["path"],
            "label": node["label"],
            "is_leaf": bool(node["is_leaf"]),
            "has_children": bool(node["has_children"]),
            "children_loaded": bool(node.get("children_loaded", True)),
        }
        for node in payload["category_tree_nodes"]
        if node["marketplace"] in MARKETPLACES
    ]
    # Persist a content version independently of the seed's timestamp/source.
    # CLI imports run outside the API process and cannot clear its memory cache.
    for tree in trees:
        content = sorted(
            (node for node in nodes if node["marketplace"] == tree["marketplace"]),
            key=lambda node: node["category_id"],
        )
        tree["content_hash"] = hashlib.sha256(
            json.dumps(content, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    return trees, nodes


def _canonical(rows, columns: tuple[str, ...]) -> list[tuple]:
    booleans = {"roots_loaded", "is_leaf", "has_children", "children_loaded"}
    return sorted(
        tuple(bool(row[name]) if name in booleans else row[name] for name in columns)
        for row in rows
    )


def _digest_columns(nodes_table: Table) -> list:
    return [column for column in nodes_table.c if column.name != "marketplace"]


def _seed_digests(nodes: list[dict], nodes_table: Table) -> dict[str, str]:
    """What ``_digest_query`` answers for a database holding exactly these rows."""
    columns = [(column.name, isinstance(column.type, Boolean)) for column in _digest_columns(nodes_table)]
    lines: dict[str, list[str]] = {}
    # Code point order, which is what COLLATE "C" gives for UTF-8 text.
    for node in sorted(nodes, key=lambda node: node["category_id"]):
        lines.setdefault(node["marketplace"], []).append(_FIELD_BREAK.join(
            str(int(node[name])) if boolean else node[name] for name, boolean in columns
        ))
    return {
        marketplace: hashlib.md5(_ROW_BREAK.join(rows).encode(), usedforsecurity=False).hexdigest()
        for marketplace, rows in lines.items()
    }


def _digest_query(nodes_table: Table):
    """One Postgres row per marketplace summing up every value of every node."""
    line = func.concat_ws(_FIELD_BREAK, *(
        sql_cast(column, Integer) if isinstance(column.type, Boolean) else column
        for column in _digest_columns(nodes_table)
    ))
    ordered = aggregate_order_by(literal(_ROW_BREAK), nodes_table.c.category_id.collate("C"))
    return select(
        nodes_table.c.marketplace, func.md5(func.string_agg(line, ordered))
    ).group_by(nodes_table.c.marketplace)


def _count_query(nodes_table: Table):
    return select(nodes_table.c.marketplace, func.count()).group_by(nodes_table.c.marketplace)


def seed_matches(target: Engine | Path | None, seed_path: Path | None = None) -> bool:
    """True when the database holds exactly the rows an import of this seed would write.

    The hosted deploy compares the database itself with the seed, so whether a
    refresh is needed never depends on which earlier deploy imported what.
    Postgres sums up its nodes itself: reading all of them for every deploy was
    19 MB of database egress each time (#2782). A SQLite file is local, so its
    rows are compared directly.
    """
    seed_trees, seed_nodes = _seed_rows(seed_path or default_seed_path())
    if isinstance(target, Path) and not target.is_file():
        return False
    engine = _engine(target)
    if not _has_tables(engine, "category_trees", "category_tree_nodes"):
        return False
    trees_table, nodes_table = _tables()
    tree_columns = tuple(trees_table.c.keys())
    node_columns = tuple(nodes_table.c.keys())
    with engine.connect() as connection:
        trees = connection.execute(select(*trees_table.c)).mappings().all()
        if _canonical(trees, tree_columns) != _canonical(seed_trees, tree_columns):
            return False
        counts = dict(connection.execute(_count_query(nodes_table)).all())
        if counts != Counter(node["marketplace"] for node in seed_nodes):
            return False
        if engine.dialect.name == "postgresql":
            digests = dict(connection.execute(_digest_query(nodes_table)).all())
            return digests == _seed_digests(seed_nodes, nodes_table)
        nodes = connection.execute(select(*nodes_table.c)).mappings().all()
    return _canonical(nodes, node_columns) == _canonical(seed_nodes, node_columns)


class SeedNode(NamedTuple):
    marketplace: str
    category_id: str
    parent_id: str
    path: str
    label: str
    is_leaf: bool
    has_children: bool


@dataclass(frozen=True)
class _BundledSeed:
    content_hashes: dict[str, str]
    # Per marketplace, in the order an import writes them.
    nodes: dict[str, tuple[SeedNode, ...]]


_bundled_lock = threading.Lock()


@lru_cache(maxsize=1)
def _load_bundled_seed(path: Path) -> _BundledSeed:
    trees, rows = _seed_rows(path)
    nodes: dict[str, list[SeedNode]] = {marketplace: [] for marketplace in MARKETPLACES}
    for row in rows:
        nodes[row["marketplace"]].append(SeedNode(*(row[name] for name in SeedNode._fields)))
    return _BundledSeed(
        {tree["marketplace"]: tree["content_hash"] for tree in trees},
        {marketplace: tuple(found) for marketplace, found in nodes.items()},
    )


def _bundled_seed() -> _BundledSeed | None:
    path = default_seed_path()
    if not path.is_file():
        return None
    # Concurrent first readers would otherwise each parse the whole seed.
    with _bundled_lock:
        return _load_bundled_seed(path)


@dataclass(frozen=True)
class BundledTrees:
    # The database's category_trees rows that the nodes stand in for.
    trees: dict[str, Row]
    nodes: tuple[SeedNode, ...]


def bundled_trees(db: Session, marketplace: str | None = None) -> BundledTrees | None:
    """One tree's nodes, or all six trees', from the seed that ships with this build.

    None when the database holds something else, so the caller reads its rows.
    Asks only for each tree's version and node count.
    """
    if marketplace and marketplace not in MARKETPLACES:
        return None
    wanted = (marketplace,) if marketplace else MARKETPLACES
    trees_table, nodes_table = _tables()
    tree_query = select(
        trees_table.c.marketplace, trees_table.c.status, trees_table.c.content_hash,
        trees_table.c.source, trees_table.c.updated_at,
    )
    count_query = _count_query(nodes_table)
    if marketplace:
        tree_query = tree_query.where(trees_table.c.marketplace == marketplace)
        count_query = count_query.where(nodes_table.c.marketplace == marketplace)
    trees = {row.marketplace: row for row in db.execute(tree_query)}
    if trees.keys() != set(wanted) or any(
        tree.status != "complete" or not tree.content_hash for tree in trees.values()
    ):
        return None
    # Parsed only now: a database no seed import stamped can never match it.
    seed = _bundled_seed()
    if seed is None or any(tree.content_hash != seed.content_hashes[name] for name, tree in trees.items()):
        return None
    if dict(db.execute(count_query).all()) != {name: len(seed.nodes[name]) for name in wanted}:
        return None
    return BundledTrees(trees, tuple(node for name in wanted for node in seed.nodes[name]))


def import_seed(target: Engine | Path | None, seed_path: Path | None = None) -> dict:
    """Replace category_trees / category_tree_nodes and mark all six marketplaces complete."""
    seed_path = seed_path or default_seed_path()
    trees, rows = _seed_rows(seed_path)

    if isinstance(target, Path):
        target.parent.mkdir(parents=True, exist_ok=True)
    engine = _engine(target)
    trees_table, nodes_table = _tables()
    # The app's database already has these from its migrations; a bare file
    # the CLI points at may not.
    trees_table.metadata.create_all(engine, tables=[trees_table, nodes_table])
    with engine.begin() as connection:
        connection.execute(delete(nodes_table))
        connection.execute(delete(trees_table))
        connection.execute(insert(trees_table), trees)
        for start in range(0, len(rows), INSERT_BATCH):
            connection.execute(insert(nodes_table), rows[start:start + INSERT_BATCH])
        counts = dict(connection.execute(_count_query(nodes_table)).all())
        statuses = dict(connection.execute(select(trees_table.c.marketplace, trees_table.c.status)).all())
    counts = {mp: counts.get(mp, 0) for mp in MARKETPLACES}
    statuses = {mp: statuses.get(mp) for mp in MARKETPLACES}

    incomplete = [mp for mp, status in statuses.items() if status != "complete"]
    if incomplete:
        raise RuntimeError("Import left incomplete marketplaces: " + ", ".join(incomplete))
    return {"db": str(engine.url), "seed": str(seed_path), "node_counts": counts, "statuses": statuses}
