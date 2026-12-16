"""Likely duplicates among the seller's items, for the seller to review.

Anteroom's take on Vendoo's Duplicate Finder. Two items are suggested when they
share a photo file or a SKU, or when the Chrome import's title matcher reads
their titles as the same item and their brand and size do not disagree. Cover
photos that look alike (a 64-bit difference hash a few bits apart) rank a pair
higher but never suggest one alone: sellers shoot every item on the same
backdrop, so different garments hash close together.

Finding changes nothing. Merge and dismiss happen only when the seller asks,
and neither deletes nor delists anything: a merge moves the other item's
marketplace links and sales onto the one kept, adds its labels, and moves it to
Finished with a note of where it went.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, cast

from rapidfuzz import fuzz as _rapidfuzz
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from anteroom.services import listing_persistence
from anteroom.database import json_value
from anteroom.services.chrome_import import (
    MATCH_THRESHOLD,
    title_tokens,
)
from anteroom.services.photo_store import photo_store

# Bits two cover hashes may differ by and still look like the same shot.
PHOTO_DISTANCE = 6
MAX_PAIRS = 200
# A picture or SKU on more items than this is a stock shot or placeholder, not a duplicate.
_SHARED_LIMIT = 6
# Words on more items than this ("women", "size") say nothing about a match on their own.
_COMMON_WORD_SHARE = 0.15
# Titles Anteroom gives an item before it has one of its own.
_UNTITLED = {"", "new listing", "untitled listing", "imported from vendoo"}


class MergeError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


@dataclass
class _Item:
    id: str
    title: str
    status: str
    brand: str
    size: str
    price: float | None
    sku: str
    cover_id: str | None = None
    cover_checksum: str | None = None
    checksums: set[str] = field(default_factory=set)


def difference_hash(path: Path) -> str | None:
    """A 64-bit difference hash of an image as 16 hex digits, or None when it cannot be read."""
    from PIL import Image, ImageOps

    try:
        with Image.open(path) as image:
            image.draft("L", (64, 64))
            small = ImageOps.exif_transpose(image).convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    pixels = small.tobytes()
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = bits << 1 | (pixels[row * 9 + col] > pixels[row * 9 + col + 1])
    return f"{bits:016x}"


def _fingerprints(db: Session, photos: dict[str, str], *, compute: bool = True) -> dict[str, int]:
    """Cover hashes by checksum, optionally computing and saving ones not seen before."""
    from anteroom.models.similar_item import PhotoFingerprint

    known = {
        row.checksum: row.dhash
        for row in db.query(PhotoFingerprint).filter(PhotoFingerprint.checksum.in_(list(photos))).all()
    } if photos else {}
    if compute:
        added = False
        for checksum, stored in photos.items():
            if checksum in known:
                continue
            try:
                known[checksum] = difference_hash(photo_store().local_path(stored))
            except (FileNotFoundError, ValueError):
                continue
            db.add(PhotoFingerprint(checksum=checksum, dhash=known[checksum]))
            added = True
        if added:
            db.commit()
    return {checksum: int(value, 16) for checksum, value in known.items() if value}


def _attach_shared_checksums(db: Session, items: dict[str, _Item], merged_ids: set[str]) -> None:
    """Attach only photo checksums shared by 2.._SHARED_LIMIT items, without sorting photos."""
    from anteroom.models.conversation import Photo

    if not items:
        return
    grouped = (
        select(Photo.checksum)
        .where(Photo.checksum.is_not(None), Photo.checksum != "")
        .group_by(Photo.checksum)
    )
    if merged_ids and len(merged_ids) <= 500:
        grouped = grouped.where(Photo.conversation_id.notin_(sorted(merged_ids)))
        max_owners = _SHARED_LIMIT
    else:
        max_owners = _SHARED_LIMIT + len(merged_ids)
    distinct_convs = func.count(func.distinct(Photo.conversation_id))
    shared_checksums = grouped.having(distinct_convs > 1, distinct_convs <= max_owners).subquery()

    rows = db.execute(
        select(Photo.conversation_id, Photo.checksum)
        .distinct()
        .where(Photo.checksum.in_(select(shared_checksums.c.checksum)))
    ).all()
    for conv_id, checksum in rows:
        item = items.get(conv_id)
        if item is not None and checksum:
            item.checksums.add(checksum)


def _attach_covers(db: Session, items: dict[str, _Item], conv_ids: set[str]) -> None:
    """Attach each requested item's cover photo (first non-marketplace photo with a checksum)."""
    from anteroom.models.conversation import Photo

    if not conv_ids:
        return
    ordered = sorted(conv_ids)
    for start in range(0, len(ordered), 500):
        batch = ordered[start : start + 500]
        ranked = (
            select(
                Photo.conversation_id,
                Photo.id,
                Photo.checksum,
                func.row_number()
                .over(
                    partition_by=Photo.conversation_id,
                    order_by=(Photo.display_order, Photo.created_at, Photo.id),
                )
                .label("position"),
            )
            .where(
                Photo.conversation_id.in_(batch),
                Photo.marketplace.is_(None),
                Photo.checksum.is_not(None),
                Photo.checksum != "",
            )
            .subquery()
        )
        rows = db.execute(
            select(ranked.c.conversation_id, ranked.c.id, ranked.c.checksum)
            .where(ranked.c.position == 1)
        ).all()
        for conv_id, photo_id, checksum in rows:
            item = items.get(conv_id)
            if item is not None:
                item.cover_id = photo_id
                item.cover_checksum = checksum


def _load_sizes(db: Session, conv_ids: set[str]) -> dict[str, str]:
    """Read ``size`` from ``listing_json`` only for candidate/matched items."""
    from anteroom.models.listing import Listing, ListingRevision

    if not conv_ids:
        return {}
    sizes: dict[str, str] = {}
    ordered = sorted(conv_ids)
    for start in range(0, len(ordered), 500):
        batch = ordered[start : start + 500]
        rows = (
            db.query(
                Listing.conversation_id,
                json_value(ListingRevision.listing_json, "size"),
            )
            .join(ListingRevision, ListingRevision.id == Listing.current_revision_id)
            .filter(Listing.conversation_id.in_(batch))
            .all()
        )
        for conv_id, size in rows:
            sizes[conv_id] = str(size or "").strip()
    return sizes


def _load(
    db: Session,
    *,
    include_covers: bool = True,
    preloaded_facets: dict[str, tuple[Any, Any]] | None = None,
    preloaded_conversations: list[tuple[str, Any, Any, Any]] | None = None,
) -> dict[str, _Item]:
    from anteroom.models.conversation import Conversation
    from anteroom.models.listing import Listing, ListingRevision
    from anteroom.services.vendoo_import import parse_notes

    # Read brand and price from small stored inventory_fields instead of decompressing
    # full TOASTed listing_json blobs for the entire shop.
    if preloaded_facets is not None:
        facets = preloaded_facets
    else:
        facets = {
            conv_id: (brand, price)
            for conv_id, brand, price in db.query(
                Listing.conversation_id,
                json_value(ListingRevision.inventory_fields, "brand"),
                json_value(ListingRevision.inventory_fields, "price"),
            ).join(ListingRevision, ListingRevision.id == Listing.current_revision_id).all()
        }
    items: dict[str, _Item] = {}
    merged_ids: set[str] = set()
    conv_rows = (
        preloaded_conversations
        if preloaded_conversations is not None
        else db.query(
            Conversation.id, Conversation.title, Conversation.status, Conversation.notes
        ).all()
    )
    for conv_id, title, status, notes_raw in conv_rows:
        notes = notes_raw if isinstance(notes_raw, dict) else parse_notes(notes_raw)
        if notes.get("mergedInto"):
            merged_ids.add(conv_id)
            continue
        brand, price = facets.get(conv_id, (None, None))
        try:
            amount = float(price) if price not in (None, "") else None
        except (TypeError, ValueError):
            amount = None
        items[conv_id] = _Item(
            id=conv_id,
            title=str(title or "").strip(),
            status=str(status or "draft"),
            brand=str(brand or "").strip(),
            size="",
            price=amount,
            sku=str(notes.get("sku") or "").strip(),
        )
    _attach_shared_checksums(db, items, merged_ids)
    if include_covers:
        _attach_covers(db, items, set(items))
    return items


def _agree(left: str, right: str) -> bool:
    return not left or not right or left.casefold() == right.casefold()


def _reviewed(db: Session) -> set[tuple[str, str]]:
    from anteroom.models.similar_item import SimilarItemReview

    return {(first, second) for first, second in db.query(SimilarItemReview.first_id, SimilarItemReview.second_id)}


def _pair(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a < b else (b, a)


def _title_similarity_precomputed(
    left_tokens: set[str],
    left_sorted: str,
    right_tokens: set[str],
    right_sorted: str,
) -> float:
    """Exact ``chrome_import.title_similarity`` using pre-tokenized strings and LCS upper-bound pruning.

    ``SequenceMatcher.ratio()`` counts greedy contiguous matching blocks whose sum is
    always ``<= LCS(left_sorted, right_sorted)``, and ``rapidfuzz.fuzz.ratio`` computes
    ``100 * 2 * LCS / (len1 + len2)`` in C++. When both token overlap and the LCS upper
    bound are below ``MATCH_THRESHOLD``, ``title_similarity`` is strictly below threshold.
    Otherwise exact ``SequenceMatcher.ratio()`` is computed so scores are bit-for-bit identical.
    """
    if not left_tokens or not right_tokens:
        return 0.0
    overlap = 2.0 * len(left_tokens & right_tokens) / (len(left_tokens) + len(right_tokens))
    if overlap < MATCH_THRESHOLD:
        total_len = len(left_sorted) + len(right_sorted)
        min_len = len(left_sorted) if len(left_sorted) < len(right_sorted) else len(right_sorted)
        if total_len == 0 or (2.0 * min_len / total_len) < MATCH_THRESHOLD:
            return 0.0
        # Exact LCS upper bound (1e-6 margin guards IEEE-754 rounding at the boundary).
        if _rapidfuzz.ratio(left_sorted, right_sorted, score_cutoff=MATCH_THRESHOLD * 100.0 - 1e-4) == 0.0:
            return 0.0
    seq_ratio = SequenceMatcher(None, left_sorted, right_sorted).ratio()
    return seq_ratio if seq_ratio >= overlap else overlap


def find_similar(
    db: Session, *, compute_fingerprints: bool = True, limit: int | None = None,
    include_beyond_limit: Callable[[str, str], bool] | None = None,
    preloaded_facets: dict[str, tuple[Any, Any]] | None = None,
    preloaded_conversations: list[tuple[str, Any, Any, Any]] | None = None,
    preloaded_reviewed: set[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Pairs worth a look, most alike first. Reads and optionally fingerprints photos; changes no item."""
    from anteroom.models.conversation import Photo
    from anteroom.services.photos import cover_thumb_url

    if limit is None:
        limit = MAX_PAIRS

    items = _load(
        db,
        include_covers=False,
        preloaded_facets=preloaded_facets,
        preloaded_conversations=preloaded_conversations,
    )
    skip = preloaded_reviewed if preloaded_reviewed is not None else _reviewed(db)
    found: dict[tuple[str, str], dict[str, Any]] = {}

    def note(a: str, b: str, reason: str, score: float, **extra: Any) -> None:
        key = _pair(a, b)
        if a == b or key in skip:
            return
        entry = found.setdefault(key, {"reasons": [], "score": 0.0})
        if reason not in entry["reasons"]:
            entry["reasons"].append(reason)
        entry["score"] = max(entry["score"], score)
        entry.update(extra)

    by_checksum: dict[str, list[str]] = defaultdict(list)
    by_sku: dict[str, list[str]] = defaultdict(list)
    for item in items.values():
        for checksum in item.checksums:
            by_checksum[checksum].append(item.id)
        if item.sku:
            by_sku[item.sku.casefold()].append(item.id)
    for reason, groups in (("same_photo", by_checksum), ("same_sku", by_sku)):
        for owners in groups.values():
            if 1 < len(owners) <= _SHARED_LIMIT:
                for index, first in enumerate(owners):
                    for second in owners[index + 1:]:
                        note(first, second, reason, 1.0)

    # Sort titled items by id so index order i < j guarantees conv_id[i] < conv_id[j].
    titled_ids = sorted(item.id for item in items.values() if item.title.casefold() not in _UNTITLED)
    n_titled = len(titled_ids)
    tokens_list: list[set[str]] = []
    sorted_str_list: list[str] = []
    brand_cf_list: list[str] = []
    by_word: dict[str, list[int]] = defaultdict(list)
    for idx, conv_id in enumerate(titled_ids):
        item = items[conv_id]
        words = title_tokens(item.title)
        tokens_list.append(words)
        sorted_str_list.append(" ".join(sorted(words)) if words else "")
        brand_cf_list.append(item.brand.casefold())
        for word in words:
            by_word[word].append(idx)

    common = max(20, int(n_titled * _COMMON_WORD_SHARE))
    # Partition each word's owners by normalized brand so only brand-agreeing pairs
    # (same brand, or at least one unbranded) are enumerated. Packed int key avoids
    # allocating hundreds of thousands of (str, str) tuples.
    shift = max(20, n_titled.bit_length())
    mask = (1 << shift) - 1
    shared: dict[int, int] = defaultdict(int)
    for owners in by_word.values():
        if len(owners) > common or len(owners) < 2:
            continue
        by_brand: dict[str, list[int]] = {}
        for idx in owners:
            by_brand.setdefault(brand_cf_list[idx], []).append(idx)
        unbranded = by_brand.pop("", None)
        for group in by_brand.values():
            glen = len(group)
            if glen > 1:
                for p in range(glen):
                    i = group[p]
                    base_i = i << shift
                    for q in range(p + 1, glen):
                        shared[base_i | group[q]] += 1
        if unbranded:
            ulen = len(unbranded)
            for p in range(ulen):
                i = unbranded[p]
                base_i = i << shift
                for q in range(p + 1, ulen):
                    shared[base_i | unbranded[q]] += 1
            for group in by_brand.values():
                for u in unbranded:
                    for b in group:
                        key = (u << shift) | b if u < b else (b << shift) | u
                        shared[key] += 1

    title_candidates: list[tuple[str, str, float]] = []
    for packed, count in shared.items():
        i = packed >> shift
        j = packed & mask
        tok_i = tokens_list[i]
        tok_j = tokens_list[j]
        li = len(tok_i)
        lj = len(tok_j)
        min_req = 2
        if li < min_req:
            min_req = li
        if lj < min_req:
            min_req = lj
        if count < min_req:
            continue
        first = titled_ids[i]
        second = titled_ids[j]
        if (first, second) in skip:
            continue
        score = _title_similarity_precomputed(tok_i, sorted_str_list[i], tok_j, sorted_str_list[j])
        if score >= MATCH_THRESHOLD:
            title_candidates.append((first, second, score))

    # Fetch size from listing_json only for matched or title-candidate items.
    size_ids = {conv_id for pair in found for conv_id in pair} | {
        conv_id for first, second, _score in title_candidates for conv_id in (first, second)
    }
    if size_ids:
        for conv_id, size in _load_sizes(db, size_ids).items():
            items[conv_id].size = size

    for first, second, score in title_candidates:
        if _agree(items[first].size, items[second].size):
            note(first, second, "similar_title", round(score, 2), title_score=round(score, 2))

    found_ids = {conv_id for pair in found for conv_id in pair}
    _attach_covers(db, items, found_ids)

    covers = {items[conv_id].cover_checksum for conv_id in found_ids} - {None}
    if covers and compute_fingerprints:
        stored = dict(
            db.query(Photo.checksum, Photo.stored_filename).filter(Photo.checksum.in_(covers)).all()
        )
    else:
        stored = dict.fromkeys(covers, "")
    hashes = _fingerprints(db, cast(dict[str, str], stored), compute=compute_fingerprints)
    for (first, second), entry in found.items():
        first_checksum, second_checksum = items[first].cover_checksum, items[second].cover_checksum
        left = hashes.get(first_checksum) if first_checksum is not None else None
        right = hashes.get(second_checksum) if second_checksum is not None else None
        if left is None or right is None or "same_photo" in entry["reasons"]:
            continue
        distance = (left ^ right).bit_count()
        if distance <= PHOTO_DISTANCE:
            entry["reasons"].append("similar_photo")
            entry["photo_distance"] = distance

    def describe(item: _Item) -> dict[str, Any]:
        return {
            "id": item.id,
            "title": item.title or "Untitled listing",
            "status": item.status,
            "brand": item.brand or None,
            "size": item.size or None,
            "price": item.price,
            "sku": item.sku or None,
            "cover_url": cover_thumb_url(item.cover_id, item.cover_checksum) if item.cover_id else None,
        }

    ranked = sorted(
        found.items(),
        key=lambda entry: (-entry[1]["score"], -len(entry[1]["reasons"]), entry[0]),
    )
    selected = ranked[:limit]
    if include_beyond_limit is not None:
        selected = []
        active = 0
        for pair, entry in ranked:
            if include_beyond_limit(*pair):
                selected.append((pair, entry))
            elif active < limit:
                selected.append((pair, entry))
                active += 1
    return {
        "total": len(ranked),
        "pairs": [
            {
                "first": describe(items[first]),
                "second": describe(items[second]),
                "reasons": entry["reasons"],
                "score": entry["score"],
                "photo_distance": entry.get("photo_distance"),
                "title_score": entry.get("title_score"),
            }
            for (first, second), entry in selected
        ],
    }


def _decision(db: Session, a: str, b: str) -> str | None:
    from anteroom.models.similar_item import SimilarItemReview

    first, second = _pair(a, b)
    row = db.query(SimilarItemReview).filter_by(first_id=first, second_id=second).one_or_none()
    return row.decision if row is not None else None


def _record(db: Session, a: str, b: str, decision: str, kept_id: str | None = None) -> None:
    from anteroom.models.similar_item import SimilarItemReview

    first, second = _pair(a, b)
    row = db.query(SimilarItemReview).filter_by(first_id=first, second_id=second).one_or_none()
    if row is None:
        db.add(SimilarItemReview(first_id=first, second_id=second, decision=decision, kept_id=kept_id))
    else:
        row.decision, row.kept_id = decision, kept_id


def dismiss(db: Session, first_id: str, second_id: str) -> None:
    """The seller says these are different items: stop suggesting the pair."""
    from anteroom.models.conversation import Conversation

    if first_id == second_id or db.get(Conversation, first_id) is None or db.get(Conversation, second_id) is None:
        raise MergeError(404, "One of these items no longer exists.")
    if _decision(db, first_id, second_id) == "merged":
        # A stale screen must not turn a merge into "not duplicates".
        raise MergeError(409, "These items were already merged.")
    _record(db, first_id, second_id, "dismissed")
    db.commit()


def merge(db: Session, keep_id: str, merge_id: str) -> dict[str, Any]:
    """Fold ``merge_id`` into ``keep_id`` at the seller's request.

    Moves its marketplace links and sales-ledger lines and adds its labels.
    The merged item stays, moved to Finished with ``mergedInto`` in its notes,
    for the seller to delete if they want. Nothing is delisted.
    """
    from anteroom.models.conversation import Conversation, utcnow
    from anteroom.models.listing import Listing, ListingRevision
    from anteroom.models.marketplace_listing import MarketplaceListing
    from anteroom.models.marketplace_sale import MarketplaceSale
    from anteroom.repositories.queries import (
        BUSY_LISTING_STATUSES,
        RevisionConflict,
        _settle,
    )
    from anteroom.services.native_marketplaces import NAMES, running_marketplace
    from anteroom.services.vendoo_import import (
        merge_notes,
        parse_notes,
        split_vendoo_labels,
    )

    if keep_id == merge_id:
        raise MergeError(400, "Pick two different items to merge.")
    # Use the same row locks as hosted draft submissions. Take both in ID order
    # so simultaneous reversed merges cannot deadlock.
    rows = db.scalars(select(Conversation).where(Conversation.id.in_([keep_id, merge_id]))
                      .order_by(Conversation.id).with_for_update()).all()
    owned = {row.id: row for row in rows}
    keep, other = owned.get(keep_id), owned.get(merge_id)
    if keep is None or other is None:
        raise MergeError(404, "One of these items no longer exists.")
    from anteroom.models.background_task import BackgroundTask
    if db.scalar(select(BackgroundTask.id).where(
            BackgroundTask.conversation_id.in_([keep_id, merge_id]),
            BackgroundTask.status.in_(("queued", "running"))).limit(1)):
        raise MergeError(409, "Wait for the draft task to finish, or stop it before merging.")
    if parse_notes(other.notes).get("mergedInto") or parse_notes(keep.notes).get("mergedInto"):
        raise MergeError(409, "One of these items was already merged.")
    for conv in (keep, other):
        busy = running_marketplace(db, conv.id)
        if conv.status in BUSY_LISTING_STATUSES or busy:
            where = f" on {busy}" if busy else ""
            raise MergeError(409, f"Wait for “{conv.title or 'Untitled listing'}” to finish listing{where} before merging.")

    links = db.query(MarketplaceListing).filter_by(conversation_id=merge_id).all()
    kept_markets = {row.marketplace for row in db.query(MarketplaceListing.marketplace).filter_by(conversation_id=keep_id)}
    clash = sorted(NAMES.get(row.marketplace, row.marketplace) for row in links if row.marketplace in kept_markets)
    if clash:
        raise MergeError(409, f"Both items have a {', '.join(clash)} listing. Clear one of them, then merge.")
    for row in links:
        row.conversation_id = keep_id
    sales = db.query(MarketplaceSale).filter_by(conversation_id=merge_id).all()
    for line in sales:
        line.conversation_id = keep_id

    kept_labels = split_vendoo_labels(parse_notes(keep.notes).get("vendooLabels"))
    added = [
        label for label in split_vendoo_labels(parse_notes(other.notes).get("vendooLabels"))
        if label.casefold() not in {kept.casefold() for kept in kept_labels}
    ]
    label_revision = None
    if added:
        labels = [*kept_labels, *added]
        keep.notes = merge_notes(keep.notes, {"vendooLabels": ", ".join(labels)})
        current = db.get(Listing, keep_id)
        revision = db.get(ListingRevision, current.current_revision_id) if current and current.current_revision_id else None
        if revision is not None and isinstance(revision.listing_json, dict):
            label_revision = (revision.id, {**revision.listing_json, "labels": labels})

    now = utcnow()
    other.notes = merge_notes(other.notes, {"mergedInto": keep_id})
    _settle(other, now, force=True)
    keep.updated_at = now
    _record(db, keep_id, merge_id, "merged", kept_id=keep_id)
    if label_revision:
        revision_id, body = label_revision
        try:
            # Commit the new revision and the links, sales and merge decision
            # together. A concurrent editor save rolls the entire merge back.
            listing_persistence.save_revision(db, keep_id, body, source="merge", parent_revision_id=revision_id,
                                          expected_revision_id=revision_id)
        except RevisionConflict as exc:
            raise MergeError(409, "This listing changed while merging. Review it and try again.") from exc
    else:
        db.commit()
    return {
        "kept_id": keep_id,
        "merged_id": merge_id,
        "marketplaces": sorted(row.marketplace for row in links),
        "sales": len(sales),
        "labels": added,
    }
