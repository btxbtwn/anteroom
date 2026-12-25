"""Semantic search over the Anteroom catalog and fill helpers via Semble."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from contextvars import copy_context
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from anteroom.config import extension_source_dir, skills_dir, user_data_root
from anteroom.models.catalog import CategorySchema, CategoryTree, CategoryTreeNode
from anteroom.services.category_tree import MARKETPLACES
from anteroom.services.category_tree_seed import bundled_trees

log = logging.getLogger("anteroom.catalog_index")

SEARCH_KINDS = frozenset({"category", "schema", "option", "fill", "all"})

_INDEX_LOCK = threading.RLock()
# Serializes the slow materialize + tokenize. Not the same lock readers take:
# a category sync rebuilds tens of thousands of docs, and holding the reader
# lock across that freezes the event loop (Regenerate sits on "Clearing…").
_REBUILD_LOCK = threading.Lock()
_rebuild_gate = threading.Lock()


# Public category trees (CategoryTree / CategoryTreeNode) are identical for
# every seller, so keep one shared Semble index in memory and on disk instead
# of duplicating ~31k category leaves per hosted seller.
@dataclass
class _SharedCategoryState:
    index: Any = None
    fingerprint: str | None = None
    trees_fp: str | None = None
    root: str | None = None


_SHARED_CATEGORIES = _SharedCategoryState()


# Docs index contents can include seller-observed CategorySchema rows, so
# hosted executions keep their own docs state and materialized docs dir.
@dataclass
class CatalogIndexState:
    index: Any = None
    fingerprint: str | None = None
    stale: bool = False
    checked_at: float = 0.0
    rebuilding: bool = False


_LOCAL_STATE = CatalogIndexState()
FINGERPRINT_RECHECK_SEC = 30.0


def _state() -> CatalogIndexState:
    from anteroom.services.service_context import current
    context = current()
    if context is not None:
        if context.catalog is None:
            raise RuntimeError('Seller execution has no catalog state')
        return context.catalog
    return _LOCAL_STATE


def _shared_catalog_root() -> Path:
    return user_data_root() / 'catalog-index'


def _catalog_root() -> Path:
    from anteroom.services.service_context import current
    context = current()
    root = user_data_root()
    if context is not None:
        from uuid import UUID
        root = root / 'sellers' / str(UUID(context.seller_id))
    return root / 'catalog-index'


_META_RE = re.compile(
    r"^kind:\s*(?P<kind>\S+)\s*$"
    r"|^marketplace:\s*(?P<marketplace>\S+)\s*$"
    r"|^id:\s*(?P<id>.+?)\s*$"
    r"|^path:\s*(?P<path>.+?)\s*$"
    r"|^general_path:\s*(?P<general_path>.+?)\s*$"
    r"|^field:\s*(?P<field>.+?)\s*$"
    r"|^symbol:\s*(?P<symbol>.+?)\s*$"
    r"|^line:\s*(?P<line>\d+)\s*$"
    r"|^title:\s*(?P<title>.+?)\s*$",
    re.M,
)
_HEADING_RE = re.compile(r"(?m)^#{1,3}\s+.+$")
_FILL_FN_RE = re.compile(
    r"(?m)^(?:async\s+)?function\s+(fill\w*|select\w*|set\w*Field\w*|choose\w*|(?:ebay|etsy|poshmark|mercari|depop)\w*)\s*\("
    r"|^(?:const|let|var)\s+(fill\w*|select\w*|set\w*Field\w*)\s*=\s*(?:async\s*)?(?:function|\()"
)
_FORM_MARKETPLACE = {
    "vendoo": "general",
    "general": "general",
    "ebay": "ebay",
    "poshmark": "poshmark",
    "mercari": "mercari",
    "depop": "depop",
    "etsy": "etsy",
}


def catalog_docs_dir() -> Path:
    """Seller-scoped schema, option and fill docs."""
    return _catalog_root() / "docs"


def category_docs_dir() -> Path:
    """One doc per public category leaf, shared across sellers and indexed once."""
    return _shared_catalog_root() / "category-docs"


def category_index_dir() -> Path:
    """The saved Semble index of ``category_docs_dir``, shared across sellers."""
    return _shared_catalog_root() / "categories.semble"


def catalog_meta_path() -> Path:
    return _catalog_root() / "fingerprint.json"


def mark_catalog_index_stale() -> None:

    with _INDEX_LOCK:
        _state().stale = True
        _state().checked_at = 0.0


def reset_catalog_index_cache() -> None:
    """Drop the in-memory index (tests and forced rebuilds)."""

    with _INDEX_LOCK:
        _state().checked_at = 0.0
        _state().index = None
        _state().fingerprint = None
        _state().stale = True
        _SHARED_CATEGORIES.index = None
        _SHARED_CATEGORIES.fingerprint = None
        _SHARED_CATEGORIES.root = None


def _safe_stem(value: str) -> str:
    return hashlib.sha1(str(value or "").encode("utf-8"), usedforsecurity=False).hexdigest()[:20]


def _file_stamp(path: Path) -> str:
    if not path.is_file():
        return "missing"
    stat = path.stat()
    return f"{stat.st_mtime_ns}:{stat.st_size}"


def _leaf_rows(db: Session, marketplace: str | None = None):
    """Every final category, or one marketplace's, with its marketplace, id, path and label."""
    seeded = bundled_trees(db, marketplace)
    if seeded is not None:
        return (node for node in seeded.nodes if node.is_leaf and not node.has_children)
    query = db.query(CategoryTreeNode).filter(
        CategoryTreeNode.is_leaf.is_(True),
        CategoryTreeNode.has_children.is_(False),
    )
    if marketplace:
        query = query.filter_by(marketplace=marketplace)
    # Scalar columns, not tens of thousands of tracked ORM objects, streamed so
    # a cold-index fallback has bounded row memory.
    return query.with_entities(
        CategoryTreeNode.marketplace, CategoryTreeNode.category_id,
        CategoryTreeNode.path, CategoryTreeNode.label,
    ).yield_per(1000)


def _dropdown_path() -> Path:
    return skills_dir() / "list-this" / "references" / "anteroom-dropdown-options.json"


def _skill_files() -> list[Path]:
    root = skills_dir() / "list-this"
    files = [root / "SKILL.md"]
    refs = root / "references"
    if refs.is_dir():
        files.extend(sorted(p for p in refs.glob("*.md") if p.is_file()))
    return [p for p in files if p.is_file()]


def _extension_script_files() -> list[Path]:
    root = extension_source_dir()
    paths = [root / "background.js"] if (root / "background.js").is_file() else []
    paths.extend(sorted((root / "background").glob("*.js")))
    return paths


def fingerprint(db: Session) -> dict[str, Any]:
    """Cheap catalog version for index rebuild checks.

    Uses each tree's stored ``content_hash`` instead of counting leaves.
    Leaf counts scan tens of thousands of shared rows; under bulk regenerate
    they hit the hosted 15s statement timeout and abort generation.
    """
    trees = {}
    for marketplace in MARKETPLACES:
        tree = db.get(CategoryTree, marketplace)
        trees[marketplace] = {
            "status": tree.status if tree else "missing",
            "updated_at": tree.updated_at.isoformat() if tree and tree.updated_at else None,
            "content_hash": tree.content_hash if tree else None,
        }
    return {
        "trees": trees,
        "schemas": db.query(CategorySchema).count(),
        "dropdown": _file_stamp(_dropdown_path()),
        "extension": {str(path): _file_stamp(path) for path in _extension_script_files()},
    }


def _write_text(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def _write_category_doc(root: Path, marketplace: str, category_id: str, path: str, label: str) -> None:
    _write_text(
        root / "categories" / marketplace / f"{_safe_stem(category_id)}.md",
        "\n".join([
            "kind: category",
            f"marketplace: {marketplace}",
            f"id: {category_id}",
            f"path: {path}",
            f"label: {label}",
            "",
            path,
        ]),
    )


def _write_schema_doc(root: Path, row: Any) -> None:
    fields = row.fields if isinstance(row.fields, list) else []
    labels = []
    for field in fields:
        if not isinstance(field, dict):
            continue
        label = str(field.get("label") or field.get("key") or "").strip()
        if label:
            labels.append(label)
    _write_text(
        root / "schemas" / row.marketplace / f"{_safe_stem(row.id or row.general_path)}.md",
        "\n".join([
            "kind: schema",
            f"marketplace: {row.marketplace}",
            f"id: {row.id}",
            f"general_path: {row.general_path}",
            f"path: {row.category_path}",
            "",
            row.general_path,
            row.category_path,
            "fields: " + ", ".join(labels),
        ]),
    )


def _option_labels(raw: Any) -> list[str]:
    labels: list[str] = []
    if not isinstance(raw, list):
        return labels
    for option in raw:
        if isinstance(option, dict):
            label = str(option.get("label") or option.get("value") or "").strip()
        else:
            label = str(option).strip()
        if label and label not in labels:
            labels.append(label)
    return labels


def _write_option_doc(root: Path, marketplace: str, field: str, options: list[str], source: str) -> None:
    if not options:
        return
    option_id = f"{marketplace}:{field}:{source}"
    listed = "; ".join(options[:80])
    if len(options) > 80:
        listed += "; …"
    _write_text(
        root / "options" / marketplace / f"{_safe_stem(option_id)}.md",
        "\n".join([
            "kind: option",
            f"marketplace: {marketplace}",
            f"field: {field}",
            f"id: {option_id}",
            f"source: {source}",
            f"options_json: {json.dumps(options, ensure_ascii=False)}",
            "",
            f"{marketplace} {field} dropdown options",
            listed,
        ]),
    )


def _materialize_dropdown_options(root: Path) -> int:
    path = _dropdown_path()
    if not path.is_file():
        return 0
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        log.exception("failed to read dropdown options at %s", path)
        return 0
    count = 0
    forms = payload.get("forms") if isinstance(payload, dict) else {}
    if not isinstance(forms, dict):
        return 0
    for form_name, fields in forms.items():
        marketplace = _FORM_MARKETPLACE.get(str(form_name).casefold(), str(form_name))
        if not isinstance(fields, dict):
            continue
        for field, options in fields.items():
            labels = _option_labels(options)
            if not labels:
                continue
            _write_option_doc(root, marketplace, str(field), labels, "dropdown_json")
            count += 1
    return count


def _chunk_markdown(text: str) -> list[tuple[str, str]]:
    text = str(text or "").strip()
    if not text:
        return []
    matches = list(_HEADING_RE.finditer(text))
    if not matches:
        return [("Overview", text)]
    chunks: list[tuple[str, str]] = []
    if matches[0].start() > 0:
        preface = text[: matches[0].start()].strip()
        if preface:
            chunks.append(("Overview", preface))
    for index, match in enumerate(matches):
        title = match.group(0).lstrip("#").strip() or f"Section {index + 1}"
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        body = text[match.start():end].strip()
        if body:
            chunks.append((title, body))
    return chunks


def _marketplace_from_script(path: Path) -> str:
    name = path.stem.casefold().split("-")[0]
    if name in MARKETPLACES or name == "vendoo":
        return "general" if name == "vendoo" else name
    return "extension"


def _materialize_fill_helpers(root: Path) -> int:
    count = 0
    for path in _extension_script_files():
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        rel = path.name
        try:
            rel = str(path.relative_to(extension_source_dir()))
        except ValueError:
            pass
        marketplace = _marketplace_from_script(path)
        for match in _FILL_FN_RE.finditer(text):
            symbol = next((group for group in match.groups() if group), "")
            if not symbol:
                continue
            line = text.count("\n", 0, match.start()) + 1
            snippet = text[match.start(): match.start() + 500].strip()
            helper_id = f"{rel}:{symbol}:{line}"
            _write_text(
                root / "fill" / marketplace / f"{_safe_stem(helper_id)}.md",
                "\n".join([
                    "kind: fill",
                    f"marketplace: {marketplace}",
                    f"id: {helper_id}",
                    f"path: {rel}",
                    f"symbol: {symbol}",
                    f"line: {line}",
                    f"field: {symbol}",
                    "",
                    f"Fill helper {symbol} in {rel}",
                    snippet,
                ]),
            )
            count += 1
    return count


def _fresh_dir(docs: Path) -> None:
    if docs.exists():
        # Replace atomically-ish so concurrent rebuilds do not race on rmtree.
        stale = docs.with_name(docs.name + ".stale")
        if stale.exists():
            shutil.rmtree(stale, ignore_errors=True)
        try:
            docs.replace(stale)
        except OSError:
            shutil.rmtree(docs, ignore_errors=True)
        else:
            shutil.rmtree(stale, ignore_errors=True)
    docs.mkdir(parents=True, exist_ok=True)


@dataclass(frozen=True)
class _SchemaRow:
    id: str | None
    marketplace: str
    general_path: str
    category_path: str
    fields: Any


@dataclass(frozen=True)
class CatalogSnapshot:
    """Everything a rebuild reads from the database, held in memory.

    Writing tens of thousands of docs and tokenizing them takes minutes; the
    rows they come from take a moment to read. Building from a snapshot keeps
    a pooled connection out only for the reads.
    """

    fingerprint: dict[str, Any]
    category_rows: list[tuple[str, str, str, str]]
    schema_rows: list[_SchemaRow]


def _category_rows(db: Session) -> list[tuple[str, str, str, str]]:
    return [(row.marketplace, row.category_id, row.path, row.label) for row in _leaf_rows(db)]


def _schema_rows(db: Session) -> list[_SchemaRow]:
    return [
        _SchemaRow(row.id, row.marketplace, row.general_path, row.category_path, row.fields)
        for row in db.query(
            CategorySchema.id, CategorySchema.marketplace, CategorySchema.general_path,
            CategorySchema.category_path, CategorySchema.fields,
        ).order_by(CategorySchema.marketplace, CategorySchema.general_path)
    ]


def _write_category_docs(rows: list[tuple[str, str, str, str]], root: Path | None = None) -> Path:
    docs = root or category_docs_dir()
    _fresh_dir(docs)
    for marketplace, category_id, path, label in rows:
        _write_category_doc(docs, marketplace, category_id, path, label)
    return docs


def _write_catalog_docs(rows: list[_SchemaRow], root: Path | None = None) -> Path:
    docs = root or catalog_docs_dir()
    _fresh_dir(docs)
    for row in rows:
        _write_schema_doc(docs, row)
        for field in (row.fields if isinstance(row.fields, list) else []):
            if not isinstance(field, dict):
                continue
            label = str(field.get("label") or field.get("key") or "").strip()
            options = _option_labels(field.get("options"))
            if label and options:
                _write_option_doc(docs, row.marketplace, label, options, f"schema:{row.general_path}")
    _materialize_dropdown_options(docs)
    _materialize_fill_helpers(docs)
    return docs


def _load_semble_index(docs: Path):
    try:
        from semble import ContentType, SembleIndex
    except ImportError:
        log.warning("semble is not installed; catalog search will use lexical fallback")
        return None
    return SembleIndex.from_path(str(docs), content=ContentType.DOCS)


def _has_shared_categories() -> bool:
    """Caller holds ``_INDEX_LOCK``."""
    return (
        _SHARED_CATEGORIES.index is not None
        and _SHARED_CATEGORIES.root == str(category_index_dir())
    )


def _index_needs_rebuild(fp_text: str, trees_fp_text: str | None = None) -> bool:
    """Caller holds ``_INDEX_LOCK``."""
    meta = catalog_meta_path()
    cached = meta.read_text(encoding="utf-8") if meta.is_file() else None
    has_index = _state().index is not None or _has_shared_categories()
    if _state().stale or not has_index or _state().fingerprint != fp_text or cached != fp_text:
        return True
    if trees_fp_text is not None and (
        _SHARED_CATEGORIES.root != str(category_index_dir())
        or _SHARED_CATEGORIES.trees_fp != trees_fp_text
    ):
        return True
    return False


def _publish_index(
    index,
    fp_text: str,
    *,
    categories: Any = None,
    category_fingerprint: str | None = None,
    category_root: str | None = None,
    mark_current: bool = True,
) -> None:
    with _INDEX_LOCK:
        _state().index = index
        if mark_current:
            _state().fingerprint = fp_text
            _state().stale = False
            catalog_meta_path().parent.mkdir(parents=True, exist_ok=True)
            catalog_meta_path().write_text(fp_text, encoding="utf-8")
        else:
            _state().stale = True
            _state().checked_at = 0.0
        if category_fingerprint is not None:
            _SHARED_CATEGORIES.index = categories
            _SHARED_CATEGORIES.fingerprint = category_fingerprint
            try:
                _SHARED_CATEGORIES.trees_fp = json.dumps(
                    json.loads(category_fingerprint).get("trees", {}), sort_keys=True,
                )
            except (ValueError, AttributeError):
                _SHARED_CATEGORIES.trees_fp = None
            _SHARED_CATEGORIES.root = category_root or str(category_index_dir())


def _index_docs(docs: Path):
    if not any(docs.rglob("*.md")):
        return None
    try:
        return _load_semble_index(docs)
    except Exception:
        log.exception("failed to open Semble catalog index at %s; using lexical fallback", docs)
        return None


def _category_trees_version(
    fp_trees: dict[str, Any], rows: list[tuple[str, str, str, str]],
) -> str:
    """Version the leaf index from tree metadata and a compact digest of the leaves.

    ``fingerprint`` stays cheap (content_hash). An explicit rebuild after a
    node write still refreshes when leaf ids, paths, or labels changed, even if
    a test or writer left content_hash alone.
    """
    digest = hashlib.sha256()
    for marketplace, category_id, path, label in sorted(rows):
        digest.update(f"{marketplace}\x00{category_id}\x00{path}\x00{label}\n".encode())
    return json.dumps({
        "trees": fp_trees,
        "leaves_sha256": digest.hexdigest(),
        "leaf_count": len(rows),
    }, sort_keys=True)


def _load_saved_category_index(saved: Path, trees_text: str) -> tuple[Any, bool]:
    """Load a matching published index, recovering a backup if promotion stopped early."""
    # Staging was never published. Only the backup can replace an absent canonical index.
    candidates = (saved,) if saved.exists() else saved.parent.glob(".categories-semble-old-*")
    for candidate in candidates:
        try:
            stamp = candidate / "studio-fingerprint.json"
            if not (stamp.is_file() and stamp.read_text(encoding="utf-8") == trees_text):
                continue
            from semble import SembleIndex

            index = SembleIndex.load_from_disk(candidate)
        except Exception:
            log.warning("saved category index unreadable at %s", candidate, exc_info=True)
            continue
        if candidate != saved:
            try:
                candidate.rename(saved)
            except OSError:
                log.warning("could not restore category index backup at %s", candidate, exc_info=True)
        return index, True
    return None, False


def _save_category_index(index, saved: Path, trees_text: str) -> None:
    """Promote a complete index while keeping the previous index available for recovery."""
    saved.parent.mkdir(parents=True, exist_ok=True)
    # The rebuild lock (held by the parent for hosted builds) serializes promotions.
    orphaned = list(saved.parent.glob(".categories-semble-*"))
    staging = Path(tempfile.mkdtemp(prefix=".categories-semble-", dir=saved.parent))
    backup: Path | None = None
    try:
        index.save(staging)
        (staging / "studio-fingerprint.json").write_text(trees_text, encoding="utf-8")
        if saved.exists():
            backup = saved.parent / f".categories-semble-old-{uuid.uuid4().hex}"
            saved.rename(backup)
        staging.rename(saved)
    except Exception:
        if backup is not None and backup.exists() and not saved.exists():
            backup.rename(saved)
        shutil.rmtree(staging, ignore_errors=True)
        raise
    if backup is not None:
        orphaned.append(backup)
    for artifact in orphaned:
        shutil.rmtree(artifact, ignore_errors=True)


def _reuse_shared_categories(saved: Path, trees_text: str) -> tuple[Any, bool]:
    """Reuse the shared category index from memory or disk when up to date.

    Returns ``(categories, needs_build)``.
    """
    saved_root = str(saved)
    with _INDEX_LOCK:
        if _SHARED_CATEGORIES.root == saved_root and _SHARED_CATEGORIES.fingerprint == trees_text:
            return _SHARED_CATEGORIES.index, False
    loaded, hit = _load_saved_category_index(saved, trees_text)
    if hit:
        return loaded, False
    return None, True


def _category_index(rows: list[tuple[str, str, str, str]], trees_text: str):
    """The shared category-leaf index: from memory, else from disk, else built and saved.

    Caller holds ``_REBUILD_LOCK``.
    """
    saved = category_index_dir()
    cached, needs_build = _reuse_shared_categories(saved, trees_text)
    if not needs_build:
        return cached
    if not rows:
        shutil.rmtree(saved, ignore_errors=True)
        return None
    index = _index_docs(_write_category_docs(rows))
    if index is not None:
        try:
            _save_category_index(index, saved, trees_text)
        except Exception:
            log.warning("could not save category index", exc_info=True)
    return index


def catalog_snapshot(db: Session) -> CatalogSnapshot:
    return CatalogSnapshot(fingerprint(db), _category_rows(db), _schema_rows(db))


def _build_unlocked(
    snapshot: CatalogSnapshot,
    *,
    build_categories: bool = True,
    category_count: int | None = None,
) -> dict[str, Any]:
    """Materialize and tokenize without holding the reader lock or a connection.

    Caller holds ``_REBUILD_LOCK``. Publishing the finished index is the only
    moment readers wait, and that wait is a pointer swap.
    """
    fp = snapshot.fingerprint
    saved_root = str(category_index_dir())
    trees_text = _category_trees_version(fp.get("trees", {}), snapshot.category_rows) if build_categories else None
    categories = _category_index(snapshot.category_rows, trees_text) if build_categories and trees_text is not None else None
    docs = _write_catalog_docs(snapshot.schema_rows)
    docs_index = _index_docs(docs)
    fp_text = json.dumps(fp, sort_keys=True)
    # Never stamp a failed Semble build on non-empty rows as up-to-date.
    categories_failed = build_categories and bool(snapshot.category_rows) and categories is None
    publish_cat_fp = trees_text if build_categories and trees_text is not None and not categories_failed else None
    _publish_index(
        docs_index,
        fp_text,
        categories=categories,
        category_fingerprint=publish_cat_fp,
        category_root=saved_root,
        mark_current=not categories_failed,
    )
    counts = {
        "categories": len(snapshot.category_rows) if category_count is None else category_count,
        **{
            name: sum(1 for _ in (docs / name).rglob("*.md")) if (docs / name).exists() else 0
            for name in ("schemas", "options", "fill")
        },
    }
    log.info("catalog index rebuilt: %s", counts)
    return {"ok": True, "fingerprint": fp, "docs": str(docs), "counts": counts}


def rebuild_catalog_index(db: Session) -> dict[str, Any]:
    """Export catalog and fill docs and rebuild the Semble index."""
    return build_catalog_index(lambda: catalog_snapshot(db))


def build_catalog_index(read_snapshot: Callable[[], CatalogSnapshot]) -> dict[str, Any]:
    from anteroom.services.service_context import current

    with _REBUILD_LOCK:
        # A queued build must read after the previous publication so it cannot
        # replace the shared category index with a snapshot from before it waited.
        snapshot = read_snapshot()
        context = current()
        if context is not None:
            return _build_hosted(snapshot, context.seller_id)
        return _build_unlocked(snapshot)


# A child that hangs is killed and the build fails, so ``rebuilding`` clears
# and the next search starts a fresh build. 31,300 category leaves (about the
# size of every marketplace tree together) built in 87 s on a loaded 6-core
# Linux machine; a niced child on a shared Fly vCPU gets ten times that.
HOSTED_BUILD_TIMEOUT_SEC = 900


def _build_hosted(snapshot: CatalogSnapshot, owner: str) -> dict[str, Any]:
    """Tokenize in a lower-priority process, then publish the completed index.

    The child receives plain catalog data, never a session, token or lease.
    Keeping its Python interpreter separate prevents tokenization from holding
    the API's GIL. The OS also gives interactive work priority on one vCPU.
    The public category-leaf index is built once per tree version and shared
    in memory and on disk across hosted sellers; only seller-scoped docs are
    built per seller.
    """
    saved = category_index_dir()
    saved_root = str(saved)
    trees_text = _category_trees_version(snapshot.fingerprint.get("trees", {}), snapshot.category_rows)
    categories, build_categories = _reuse_shared_categories(saved, trees_text)

    root = _catalog_root()
    root.mkdir(parents=True, exist_ok=True)
    worker_input = {
        'fingerprint': snapshot.fingerprint,
        'category_rows': snapshot.category_rows if build_categories else [],
        'category_count': len(snapshot.category_rows),
        'schema_rows': [asdict(row) for row in snapshot.schema_rows],
        'build_categories': build_categories,
    }
    with tempfile.TemporaryDirectory(prefix='build-', dir=root) as directory:
        output = Path(directory)
        from anteroom.services import worker_pressure

        worker_pressure.add_gauge('catalog_builds', 1)
        try:
            subprocess.run(
                [sys.executable, '-m', 'anteroom.services.catalog_index_worker', owner, directory],
                input=json.dumps(worker_input), text=True, check=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=HOSTED_BUILD_TIMEOUT_SEC,
            )
        finally:
            worker_pressure.add_gauge('catalog_builds', -1)
        result = json.loads((output / 'result.json').read_text())
        docs_indexed = bool(result.pop('indexed'))
        result.pop('categories_indexed', None)
        docs_index = None
        if docs_indexed:
            from semble import SembleIndex

            docs_index = SembleIndex.load_from_disk(output / 'index')
        publish_cat_fp: str | None = trees_text
        categories_failed = False
        if build_categories:
            if not snapshot.category_rows:
                categories = None
            else:
                loaded, hit = _load_saved_category_index(saved, trees_text)
                if hit:
                    categories = loaded
                else:
                    # Save or tokenization failed; keep any previous shared index
                    # intact and leave seller state stale so the next check retries.
                    publish_cat_fp = None
                    categories_failed = True
        _publish_index(
            docs_index,
            json.dumps(snapshot.fingerprint, sort_keys=True),
            categories=categories,
            category_fingerprint=publish_cat_fp,
            category_root=saved_root,
            mark_current=not categories_failed,
        )
        return result


def _kick_rebuild() -> None:
    """Rebuild on a daemon thread so the event loop can keep serving requests."""

    with _rebuild_gate:
        if _state().rebuilding:
            return
        _state().rebuilding = True

    def read_snapshot() -> CatalogSnapshot:
        from anteroom.database import SessionLocal

        with SessionLocal() as session:
            return catalog_snapshot(session)

    def run() -> None:
        try:
            # The session closes before the slow build starts.
            build_catalog_index(read_snapshot)
        except Exception:
            log.exception("catalog index rebuild failed")
        finally:
            with _rebuild_gate:
                _state().rebuilding = False

    execution = copy_context()
    threading.Thread(target=lambda: execution.run(run), name="catalog-index-rebuild", daemon=True).start()


def ensure_catalog_index(db: Session) -> dict[str, Any]:
    """Rebuild only when fingerprint is stale or the in-memory index is missing.

    On the event loop this never waits. Category sync tokenizes every leaf;
    blocking here froze Regenerate on "Clearing chat and generated fields…"
    for as long as that build took. Search uses the previous index, or the
    lexical fallback, until the background rebuild publishes.
    """

    with _INDEX_LOCK:
        recently_matched = (
            not _state().stale
            and _state().fingerprint is not None
            and (_state().index is not None or _has_shared_categories())
            and time.monotonic() - _state().checked_at < FINGERPRINT_RECHECK_SEC
        )
    if recently_matched:
        return {"ok": True, "rebuilt": False}
    fp = fingerprint(db)
    fp_text = json.dumps(fp, sort_keys=True)
    trees_fp_text = json.dumps(fp.get("trees", {}), sort_keys=True)
    with _INDEX_LOCK:
        needs = _index_needs_rebuild(fp_text, trees_fp_text)
        if not needs:
            _state().checked_at = time.monotonic()
    if not needs:
        return {"ok": True, "rebuilt": False, "fingerprint": fp}
    from anteroom.services.service_context import current
    # A hosted request or draft task never waits minutes for a seller's index;
    # search uses the lexical fallback until the background build publishes.
    hosted = current() is not None
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        if hosted:
            _kick_rebuild()
            return {"ok": True, "rebuilt": False, "fingerprint": fp}
        result = rebuild_catalog_index(db)
        result["rebuilt"] = True
        return result
    _kick_rebuild()
    return {"ok": True, "rebuilt": False, "fingerprint": fp}


def _parse_doc(content: str) -> dict[str, str]:
    parsed = {
        "kind": "", "marketplace": "", "id": "", "path": "", "general_path": "",
        "field": "", "symbol": "", "line": "", "title": "",
    }
    for match in _META_RE.finditer(content or ""):
        for key, value in match.groupdict().items():
            if value is not None:
                parsed[key] = value.strip()
    options_match = re.search(r"^options_json:\s*(.+)\s*$", content or "", re.M)
    if options_match:
        parsed["options_json"] = options_match.group(1).strip()
    return parsed


def _body_after_meta(content: str) -> str:
    lines = str(content or "").splitlines()
    for index, line in enumerate(lines):
        if not line.strip():
            return "\n".join(lines[index + 1:]).strip()
    return str(content or "").strip()


def _format_category_node(node: CategoryTreeNode | None, path_prefix: str = "") -> dict | None:
    if node is None or not node.is_leaf or node.has_children:
        return None
    if path_prefix and not node.path.startswith(path_prefix.rstrip() + " >") and node.path != path_prefix:
        return None
    return {
        "kind": "category",
        "marketplace": node.marketplace,
        "id": node.category_id,
        "path": node.path,
        "label": node.label,
    }


def _format_schema_row(row: CategorySchema | None) -> dict | None:
    if row is None:
        return None
    return {
        "kind": "schema",
        "marketplace": row.marketplace,
        "id": row.id,
        "path": row.category_path,
        "general_path": row.general_path,
        "fields": row.fields if isinstance(row.fields, list) else [],
    }


def _load_category_nodes(
    db: Session,
    pairs: Iterable[tuple[str, str]],
) -> dict[tuple[str, str], CategoryTreeNode]:
    """Batch-load CategoryTreeNode rows by (marketplace, category_id) without tuple IN."""
    by_mp: dict[str, set[str]] = {}
    for mp, category_id in pairs:
        if mp and category_id:
            by_mp.setdefault(mp, set()).add(category_id)
    if not by_mp:
        return {}
    predicates = [
        and_(CategoryTreeNode.marketplace == mp, CategoryTreeNode.category_id.in_(ids))
        for mp, ids in by_mp.items()
    ]
    condition = predicates[0] if len(predicates) == 1 else or_(*predicates)
    rows = db.query(CategoryTreeNode).filter(condition).all()
    return {(row.marketplace, row.category_id): row for row in rows}


def _load_category_schemas(
    db: Session,
    requests: Iterable[tuple[str, str]],
) -> tuple[dict[str, CategorySchema], dict[str, CategorySchema]]:
    """Batch-load CategorySchema rows by PK, falling back to general_path only for misses."""
    req_list = list(requests)
    schema_ids = {schema_id for schema_id, _general_path in req_list if schema_id}
    by_id: dict[str, CategorySchema] = {}
    if schema_ids:
        for row in db.query(CategorySchema).filter(CategorySchema.id.in_(schema_ids)).all():
            by_id[row.id] = row

    fallback_paths = {
        general_path
        for schema_id, general_path in req_list
        if general_path and (not schema_id or schema_id not in by_id)
    }
    by_general_path: dict[str, CategorySchema] = {}
    if fallback_paths:
        for row in db.query(CategorySchema).filter(CategorySchema.general_path.in_(fallback_paths)).all():
            by_general_path.setdefault(row.general_path, row)
    return by_id, by_general_path


def _verify_category(db: Session, marketplace: str, category_id: str, path_prefix: str = "") -> dict | None:
    return _format_category_node(db.get(CategoryTreeNode, (marketplace, category_id)), path_prefix)


def _verify_schema(db: Session, schema_id: str, general_path: str = "") -> dict | None:
    row = None
    if schema_id:
        row = db.get(CategorySchema, schema_id)
    if row is None and general_path:
        row = db.query(CategorySchema).filter_by(general_path=general_path).first()
    return _format_schema_row(row)


def _verify_option(meta: dict[str, str], content: str) -> dict | None:
    field = meta.get("field") or ""
    marketplace = meta.get("marketplace") or ""
    if not field or not marketplace:
        return None
    options: list[str] = []
    raw = meta.get("options_json") or ""
    if raw:
        try:
            parsed = json.loads(raw)
            options = _option_labels(parsed)
        except (ValueError, TypeError):
            options = []
    if not options:
        return None
    return {
        "kind": "option",
        "marketplace": marketplace,
        "id": meta.get("id") or f"{marketplace}:{field}",
        "field": field,
        "options": options,
        "path": field,
        "snippet": _body_after_meta(content)[:500],
    }


def _verify_fill(meta: dict[str, str], content: str) -> dict | None:
    path = meta.get("path") or ""
    symbol = meta.get("symbol") or ""
    if not path or not symbol:
        return None
    line = int(meta["line"]) if str(meta.get("line") or "").isdigit() else 0
    return {
        "kind": "fill",
        "id": meta.get("id") or f"{path}:{symbol}",
        "marketplace": meta.get("marketplace") or "extension",
        "path": path,
        "symbol": symbol,
        "line": line,
        "field": meta.get("field") or symbol,
        "snippet": _body_after_meta(content)[:800],
    }


def _verify_hit(db: Session | None, meta: dict[str, str], content: str, path_prefix: str) -> dict | None:
    kind = meta.get("kind") or ""
    if kind == "category":
        if db is None:
            return None
        return _verify_category(db, meta.get("marketplace") or "", meta.get("id") or "", path_prefix)
    if kind == "schema":
        if db is None:
            return None
        return _verify_schema(db, meta.get("id") or "", meta.get("general_path") or "")
    if kind == "option":
        return _verify_option(meta, content)
    if kind == "fill":
        return _verify_fill(meta, content)
    return None


def _lexical_docs(
    query: str,
    *,
    marketplace: str | None,
    kind: str,
    top_k: int,
) -> list[dict]:
    docs = catalog_docs_dir()
    if not docs.is_dir():
        return []
    tokens = [token.casefold() for token in re.findall(r"[a-z0-9']+", query.casefold()) if len(token) > 1]
    hits: list[tuple[int, dict]] = []
    # Categories and schemas rank from the database in _lexical_fallback.
    folders = {
        "option": ["options"],
        "fill": ["fill"],
        "all": ["options", "fill"],
    }.get(kind, [])
    for folder in folders:
        base = docs / folder
        if not base.exists():
            continue
        for path in base.rglob("*.md"):
            try:
                content = path.read_text(encoding="utf-8")
            except OSError:
                continue
            meta = _parse_doc(content)
            mp = meta.get("marketplace") or ""
            if marketplace and mp and mp != marketplace:
                continue
            hay = content.casefold()
            score = sum(hay.count(token) for token in tokens) if tokens else 0
            if tokens and score <= 0:
                continue
            verified = _verify_hit(None, meta, content, "")  # type: ignore[arg-type]
            if not verified:
                continue
            verified["score"] = float(score)
            hits.append((score, verified))
    hits.sort(key=lambda item: (-item[0], item[1].get("id") or ""))
    return [item for _, item in hits[:top_k]]


# Tokens that pollute category search when the query is a raw photo-analysis dump.
_LEXICAL_STOPWORDS = frozenset({
    "photo", "photos", "photograph", "photographed", "photography", "analysis", "detailed",
    "images", "image", "background", "visible", "appears", "appear", "seller", "details",
    "json", "condition", "notes", "please", "classify", "product", "type", "across",
    "marketplaces", "additional", "observations", "lighting", "wrinkles", "removed",
    "pair", "flat", "white", "show", "shows", "shown", "item", "based", "about",
    "the", "and", "with", "from", "this", "that", "for", "are", "was", "were", "have",
})


def _lexical_tokens(query: str) -> list[str]:
    return [
        token.casefold()
        for token in re.findall(r"[a-z0-9']+", str(query or "").casefold())
        if len(token) > 1 and token.casefold() not in _LEXICAL_STOPWORDS
    ]


def _singular_token(word: str) -> str:
    if len(word) > 3 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("ses", "xes", "zes", "ches", "shes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


# The bundled taxonomy has about 28k distinct leaf paths. Keep one traversal
# reusable across drafts, with a fixed memory bound rather than an unbounded cache.
@lru_cache(maxsize=32768)
def _path_words(path: str) -> frozenset[str]:
    # Pure text, shared across searches: concurrent cold-index drafts used to
    # tokenize the same taxonomy repeatedly while holding pooled connections.
    return frozenset(_singular_token(word) for word in re.findall(r"[a-z0-9']+", path.casefold()))


@lru_cache(maxsize=256)
def _query_words(tokens: tuple[str, ...]) -> frozenset[str]:
    return frozenset(_singular_token(token) for token in tokens)


def _whole_word_score(path: str, tokens: list[str]) -> int:
    """Score by whole path words only — substring \"tee\" must not hit Teepees."""
    return len(_query_words(tuple(tokens)) & _path_words(path or ""))


def _lexical_fallback(
    db: Session,
    query: str,
    *,
    marketplace: str | None,
    kind: str,
    top_k: int,
    path_prefix: str,
) -> list[dict]:
    """Whole-word rank when the Semble index is empty or returns nothing."""
    tokens = _lexical_tokens(query)
    hits: list[tuple[int, dict]] = []
    if kind in {"category", "all"}:
        for node in _leaf_rows(db, marketplace):
            if path_prefix and not node.path.startswith(path_prefix.rstrip() + " >") and node.path != path_prefix:
                continue
            score = _whole_word_score(node.path or "", tokens) if tokens else 0
            if tokens and score <= 0:
                continue
            hits.append((score, {
                "kind": "category",
                "marketplace": node.marketplace,
                "id": node.category_id,
                "path": node.path,
                "label": node.label,
                "score": float(score),
            }))
    if kind in {"schema", "all"}:
        q = db.query(CategorySchema)
        if marketplace:
            q = q.filter_by(marketplace=marketplace)
        for row in q.all():
            hay = f"{row.general_path} {row.category_path}"
            score = _whole_word_score(hay, tokens) if tokens else 0
            if tokens and score <= 0:
                continue
            hits.append((score, {
                "kind": "schema",
                "marketplace": row.marketplace,
                "id": row.id,
                "path": row.category_path,
                "general_path": row.general_path,
                "fields": row.fields if isinstance(row.fields, list) else [],
                "score": float(score),
            }))
    if kind in {"option", "fill", "all"}:
        for hit in _lexical_docs(query, marketplace=marketplace, kind=kind if kind != "all" else "all", top_k=top_k):
            hits.append((int(hit.get("score") or 0), hit))
    hits.sort(key=lambda item: (-item[0], item[1].get("path") or item[1].get("id") or ""))
    return [item for _, item in hits[:top_k]]


def search_catalog(
    db: Session,
    query: str,
    *,
    marketplace: str | None = None,
    kind: str = "all",
    top_k: int = 15,
    path_prefix: str = "",
    ensure: bool = True,
) -> list[dict]:
    """Return verified catalog hits for a natural-language or path-like query."""
    query = str(query or "").strip()
    kind = str(kind or "all").strip().lower()
    if kind not in SEARCH_KINDS:
        raise ValueError("kind must be category, schema, option, fill, or all")
    if not query:
        return []
    if ensure:
        ensure_catalog_index(db)

    with _INDEX_LOCK:
        docs_index = _state().index
        cat_index = _SHARED_CATEGORIES.index if _has_shared_categories() else None
    indexes = []
    if kind == "category":
        if cat_index is not None:
            indexes.append(cat_index)
        elif docs_index is not None:
            indexes.append(docs_index)
    elif kind == "all":
        if cat_index is not None:
            indexes.append(cat_index)
        if docs_index is not None:
            indexes.append(docs_index)
    elif docs_index is not None:
        indexes.append(docs_index)

    results: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    failed_indexes: set[int] = set()

    if indexes:
        raw = []
        fetch_k = max(top_k * 4, top_k)
        for index in indexes:
            try:
                raw.extend(index.search(query, top_k=fetch_k))
            except Exception:
                failed_indexes.add(id(index))
                log.exception("semble catalog search failed; using lexical fallback")
        if len(indexes) > 1:
            raw.sort(key=lambda item: -float(getattr(item, "score", 0.0) or 0.0))
        parsed_hits: list[tuple[Any, dict[str, str], str]] = []
        cat_pairs: list[tuple[str, str]] = []
        schema_reqs: list[tuple[str, str]] = []
        for item in raw:
            chunk = getattr(item, "chunk", None)
            content = getattr(chunk, "content", "") if chunk is not None else ""
            meta = _parse_doc(content)
            hit_kind = meta.get("kind") or ""
            if kind != "all" and hit_kind != kind:
                continue
            mp = meta.get("marketplace") or ""
            if marketplace and mp and mp != marketplace:
                continue
            parsed_hits.append((item, meta, content))
            if hit_kind == "category":
                cat_pairs.append((mp, meta.get("id") or ""))
            elif hit_kind == "schema":
                schema_reqs.append((meta.get("id") or "", meta.get("general_path") or ""))

        nodes_by_key = _load_category_nodes(db, cat_pairs) if cat_pairs else {}
        schemas_by_id, schemas_by_path = _load_category_schemas(db, schema_reqs) if schema_reqs else ({}, {})

        for item, meta, content in parsed_hits:
            hit_kind = meta.get("kind") or ""
            if hit_kind == "category":
                node = nodes_by_key.get((meta.get("marketplace") or "", meta.get("id") or ""))
                verified = _format_category_node(node, path_prefix)
            elif hit_kind == "schema":
                schema_id = meta.get("id") or ""
                general_path = meta.get("general_path") or ""
                row = schemas_by_id.get(schema_id) if schema_id else None
                if row is None and general_path:
                    row = schemas_by_path.get(general_path)
                verified = _format_schema_row(row)
            else:
                verified = _verify_hit(None, meta, content, path_prefix)
            if not verified:
                continue
            key = (verified["kind"], verified.get("marketplace") or "", verified.get("id") or verified.get("path") or "")
            if key in seen:
                continue
            seen.add(key)
            verified["score"] = float(getattr(item, "score", 0.0) or 0.0)
            results.append(verified)
            if len(results) >= top_k:
                break

    if kind == "all" and results:
        missing_docs = docs_index is None or id(docs_index) in failed_indexes
        missing_categories = cat_index is None or id(cat_index) in failed_indexes
        if missing_docs or missing_categories:
            supplement: list[dict] = []
            if missing_categories:
                supplement.extend(_lexical_fallback(
                    db, query, marketplace=marketplace, kind="category", top_k=top_k, path_prefix=path_prefix,
                ))
            if missing_docs:
                supplement.extend(_lexical_fallback(
                    db, query, marketplace=marketplace, kind="schema", top_k=top_k, path_prefix=path_prefix,
                ))
                supplement.extend(_lexical_docs(
                    query, marketplace=marketplace, kind="all", top_k=top_k,
                ))
            for verified in supplement:
                key = (
                    verified["kind"],
                    verified.get("marketplace") or "",
                    verified.get("id") or verified.get("path") or "",
                )
                if key in seen:
                    continue
                seen.add(key)
                results.append(verified)
                if len(results) >= top_k:
                    break

    if not results:
        return _lexical_fallback(
            db, query, marketplace=marketplace, kind=kind, top_k=top_k, path_prefix=path_prefix,
        )
    return results[:top_k]


def relevant_skill_rules(db: Session | None, query: str, *, max_chars: int = 20000, top_k: int = 8) -> str:
    """Pack complete canonical sections after always-on policies and formulas."""
    from anteroom.services.skill_formulas import with_pinned_formulas

    budget = max_chars - (len(with_pinned_formulas("x", max_chars=max_chars)) - 1)
    return with_pinned_formulas(_ranked_sections(query, budget=budget, top_k=top_k), max_chars=max_chars)


# Retrieved sections a marketplace field fill gets after the listing policy.
FIELD_FILL_SECTION_CHARS = 8000


def field_fill_rules(db: Session | None, query: str, *, etsy: bool = False, ebay: bool = False) -> str:
    """Listing policy and the sections ranked for these form fields, without the copy formulas.

    A field fill never writes a title, description or price, so the title,
    description and pricing formulas stay out. The size rules are always in,
    since every form has size fields; the Etsy "when made" policy is included
    only when an Etsy field is being filled, and the eBay Outer Shell Material
    rule only when an eBay field is.
    """
    from anteroom.services.skill_formulas import (
        core_listing_rules,
        etsy_when_made_rules,
        outer_shell_rules,
        size_rules,
    )

    policy = "\n\n".join([
        *([etsy_when_made_rules()] if etsy else []),
        core_listing_rules(),
        size_rules(),
        *([outer_shell_rules()] if ebay else []),
    ])
    sections = _ranked_sections(query, budget=FIELD_FILL_SECTION_CHARS)
    return policy + (f"\n\n--- Additional listing rules ---\n\n{sections}" if sections else "")


def _ranked_sections(query: str, *, budget: int, top_k: int = 8) -> str:
    """Complete canonical sections ranked for ``query``, at most ``budget`` characters, pinned ones excluded."""
    from anteroom.services.skill_formulas import with_pinned_formulas
    from anteroom.services.text_retrieval import rank_texts

    documents = []
    seen = set()
    pinned = with_pinned_formulas("", max_chars=10**9)
    for path in _skill_files():
        for title, body in _chunk_markdown(path.read_text(encoding="utf-8")):
            if body in seen or body in pinned:
                continue
            # Formula children and mandatory policies are already pinned from
            # their canonical source. Do not spend retrieval slots on them.
            normalized_title = str(title).casefold()
            if normalized_title in {
                "formula reference", "title formula",
                "description formula (preserve line breaks)", "pricing formula",
                "etsy when made estimation", "input requirements", "rules",
            } or normalized_title.startswith("description formula"):
                continue
            seen.add(body)
            documents.append((title, body))
    ranked = rank_texts(query, [f"{title}\n{body}" for title, body in documents])
    chosen = []
    used = 0
    for index, _score in ranked:
        body = documents[index][1]
        if used + len(body) + 4 <= budget:
            chosen.append(body)
            used += len(body) + 4
        if len(chosen) >= top_k:
            break
    return "\n\n".join(chosen)




def fill_helpers_for_fields(
    db: Session,
    fields: list[dict],
    *,
    top_k: int = 3,
) -> list[dict]:
    """Find extension fill helpers related to failed/uncertain fill-log fields."""
    hints: list[dict] = []
    seen: set[str] = set()
    for field in fields:
        if not isinstance(field, dict):
            continue
        name = str(field.get("field") or "").strip()
        marketplace = str(field.get("marketplace") or "").strip()
        status = str(field.get("status") or "").strip().casefold()
        if not name or status not in {"failed", "invalid", "not_found", "uncertain", "skipped"}:
            continue
        query = f"{marketplace} {name} fill"
        for hit in search_catalog(db, query, marketplace=marketplace or None, kind="fill", top_k=top_k):
            helper_id = str(hit.get("id") or "")
            if helper_id in seen:
                continue
            seen.add(helper_id)
            hints.append({
                "field": name,
                "marketplace": marketplace,
                "symbol": hit.get("symbol"),
                "path": hit.get("path"),
                "line": hit.get("line"),
                "snippet": hit.get("snippet"),
                "score": hit.get("score"),
            })
    return hints
