"""What an item's live marketplaces are behind on, and going back to what they show.

``unsent_edits`` says which items moved on since they were last listed. This
names, per live marketplace, the fields that differ between the revision that
marketplace was written from and the item's current revision, and can put an
item back to that sent revision. Nothing here contacts a marketplace.
"""
from __future__ import annotations

import copy
import threading
from typing import Any, Literal, cast

from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from anteroom.models.automation import ListingRefresh, MarketplaceRefresh, MarketplaceRelistRule
from anteroom.models.conversation import Conversation
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.listing_evidence import ListingCorrection
from anteroom.models.marketplace_listing import MarketplaceListing
from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
from anteroom.repositories.queries import ConversationRepo, ListingRepo, RevisionConflict
from anteroom.services import listing_editor, unsent_edits as unsent_edits_module
from anteroom.services.hosted_listing_contract import MARKETS, ROOTS, without_operational_keys
from anteroom.services.price_markdown import listing_busy
from anteroom.services.seller_overrides import CANONICAL_PRICE, PRICE_FOLLOWERS, get_path, locked_paths, price_number
from anteroom.services.unsent_edits import normalized_listing_hash, register_invalidation_hook

# Keys whose children are named after a marketplace (``ebay``, ``ebay_path``, ``ebay_suggested``).
_PER_MARKET_CHILDREN = ("direct_category_ids", "marketplace_photos")
# The seller's own bookkeeping: never sent, so never behind, and kept when edits are discarded.
_PRIVATE = ("labels", "cost")
# Internal lock metadata is never sent to marketplaces either, though discard restores it from the sent revision.
_IGNORED_DIFF_KEYS = frozenset((*_PRIVATE, "seller_fields"))

_MARKET_DIFF_LOCK = threading.Lock()
_DiffKey = tuple[str, str, str, str | None]
_MARKET_DIFF_CACHE: dict[_DiffKey, bool] = {}
_MARKET_DIFF_GENERATION = 0
_MARKET_DIFF_MAX = 20_000


def _invalidate_marketplace_diffs(revision_id: str) -> None:
    global _MARKET_DIFF_GENERATION
    with _MARKET_DIFF_LOCK:
        _MARKET_DIFF_GENERATION += 1
        stale = [key for key in _MARKET_DIFF_CACHE if revision_id in (key[0], key[1], key[3])]
        for key in stale:
            _MARKET_DIFF_CACHE.pop(key, None)


register_invalidation_hook(_invalidate_marketplace_diffs)


class PendingEditsError(ValueError):
    """A discard the seller has to sort out first: nothing live, or the item is busy."""


def _comparable(listing: dict | None) -> dict[str, Any]:
    raw = listing if isinstance(listing, dict) else {}
    # A dict in gives a dict out; the helper is typed for any JSON value.
    return cast(dict[str, Any], without_operational_keys(
        {key: value for key, value in raw.items() if key in ROOTS and key not in _IGNORED_DIFF_KEYS}))


def _comparable_for_marketplace(listing: dict | None, marketplace: str) -> dict[str, Any]:
    """The fields ``marketplace`` actually displays, with its effective price folded into ``price``."""
    raw = listing if isinstance(listing, dict) else {}
    shaped = _comparable(raw)
    price_path = CANONICAL_PRICE.get(marketplace)
    if price_path:
        # Read the revision's own stored price without re-evaluating today's pricing rules
        # against historical revisions.
        stored_market_price = price_number(get_path(raw, price_path))
        bucket_name, _, field_name = price_path.partition(".")
        bucket = shaped.get(bucket_name)
        if isinstance(bucket, dict):
            if field_name in bucket:
                bucket = dict(bucket)
                bucket.pop(field_name, None)
            if bucket:
                shaped[bucket_name] = bucket
            else:
                shaped.pop(bucket_name, None)
        effective = stored_market_price if stored_market_price is not None else price_number(raw.get("price"))
        if effective is not None:
            shaped["price"] = effective
    return shaped


def _changes(live: dict, new: dict, path: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for key in sorted(set(live) | set(new), key=str):
        before, after = live.get(key), new.get(key)
        if (isinstance(before, dict) and (isinstance(after, dict) or after is None)) or (
            isinstance(after, dict) and before is None
        ):
            out.extend(_changes(before or {}, after or {}, (*path, key)))
        elif before != after and not (before in (None, "") and after in (None, "")):
            out.append({"field": ".".join((*path, key)), "live": copy.deepcopy(before), "new": copy.deepcopy(after)})
    return out


def _concerns(marketplace: str, field: str) -> bool:
    """Whether a changed field is part of what ``marketplace`` shows."""
    root, _, rest = field.partition(".")
    if root.endswith("_specifics"):
        return root == f"{marketplace}_specifics"
    if root in _PER_MARKET_CHILDREN and rest:
        child = rest.split(".", 1)[0].removesuffix("_path").removesuffix("_suggested")
        return child not in MARKETS or child == marketplace
    return True


def marketplace_changes(live: dict | None, new: dict | None, marketplace: str) -> list[dict[str, Any]]:
    """Fields that actually changed for ``marketplace`` between ``live`` and ``new``."""
    before = _comparable_for_marketplace(live, marketplace)
    after = _comparable_for_marketplace(new, marketplace)
    return [c for c in _changes(before, after) if _concerns(marketplace, c["field"])]


def classify_marketplace_changes(
    changes: list[dict] | None, refresh_changes: list[dict] | None = None,
) -> Literal["synced", "manual_pending", "refresh_pending"]:
    """Only an authorized refresh matching each field's old and new values explains a diff."""
    if changes == []:
        return "synced"
    if changes and refresh_changes:
        delta = {change["field"]: change for change in refresh_changes}
        if all(delta.get(change["field"]) == change for change in changes):
            return "refresh_pending"
    return "manual_pending"


def _candidates(
    db: Session, conversations: list, revisions: dict[str, str], *,
    commit_backfill: bool = False, preloaded_live_revisions: dict[str, set[str]] | None = None,
) -> set[str]:
    ids = {conv.id for conv in conversations if conv.id in revisions}
    candidates = unsent_edits_module.unsent_edits(
        db, conversations, revisions, commit_backfill=commit_backfill,
        preloaded_live_revisions=preloaded_live_revisions,
    )
    # The hash filter has no pair to compare when the sent revision is unknown.
    # Include those refreshes for the same live-record check as known revisions.
    if ids - candidates:
        refresh, live = ListingRefresh, MarketplaceListing
        query = (
            select(refresh.conversation_id, refresh.published_revision_id)
            .join(live, (live.conversation_id == refresh.conversation_id) & (live.user_id == refresh.user_id))
            .where(refresh.published_revision_id.is_not(None), live.revision_id.is_(None))
        )
        if len(ids) == 1:
            query = query.where(refresh.conversation_id == next(iter(ids)))
        candidates.update(cid for cid, rev in db.execute(query) if cid in ids and revisions[cid] == rev)
    return candidates


def _refresh_parents(
    db: Session, records: list[MarketplaceListing], revisions: dict[str, str],
) -> dict[tuple[str, str], str]:
    """Recheck ownership, authorization and live identity on every read, outside the diff cache."""
    live = {
        (rec.conversation_id, rec.marketplace): rec.listing_id
        for rec in records if rec.listing_id and rec.revision_id and rec.revision_id != revisions.get(rec.conversation_id)
    }
    if not live:
        return {}
    market, refresh, rule = MarketplaceRefresh, ListingRefresh, MarketplaceRelistRule
    rev = ListingRevision
    parent = aliased(ListingRevision)
    query = (
        select(market.conversation_id, market.marketplace, market.listing_id, rev.id, parent.id)
        .select_from(market)
        .join(rule, (rule.user_id == market.user_id) & (rule.marketplace == market.marketplace))
        .join(refresh, (refresh.id == market.refresh_id) & (refresh.user_id == market.user_id)
              & (refresh.conversation_id == market.conversation_id))
        .join(rev, (rev.id == market.source_revision_id) & (rev.user_id == market.user_id)
              & (rev.conversation_id == market.conversation_id))
        .join(parent, (parent.id == rev.parent_revision_id) & (parent.user_id == rev.user_id)
              & (parent.conversation_id == rev.conversation_id))
        .where(
            market.conversation_id.in_({conv_id for conv_id, _ in live}),
            market.status.in_(("queued", "preparing", "staged", "executing")),
            rule.enabled.is_(True), rule.refresh_enabled.is_(True),
            refresh.published_revision_id == rev.id, rev.source == "auto_relist_refresh",
        )
    )
    return {
        (conv_id, name): parent_id
        for conv_id, name, listing_id, rev_id, parent_id in db.execute(query)
        if listing_id and live.get((conv_id, name)) == listing_id and revisions.get(conv_id) == rev_id
    }


def _refresh_changes(bodies: dict[str, dict], current: str, parent: str | None, market: str) -> list[dict] | None:
    if parent and parent in bodies and current in bodies:
        return marketplace_changes(bodies[parent], bodies[current], market)
    return None


def pending_edit_ids(
    db: Session,
    conversations: list,
    revisions: dict[str, str],
    *,
    commit_backfill: bool = False,
    preloaded_live_revisions: dict[str, set[str]] | None = None,
) -> set[str]:
    """Conversation IDs with manual edits pending on at least one live marketplace.

    Uses ``unsent_edits`` as a fast stored-hash pre-filter, then checks
    ``marketplace_changes`` per live marketplace (cached by revision pair +
    marketplace) so private edits (labels, cost, seller_fields) or changes to
    another marketplace's specifics do not trigger false-positive unsent alerts.
    """
    candidates = _candidates(
        db,
        conversations,
        revisions,
        commit_backfill=commit_backfill,
        preloaded_live_revisions=preloaded_live_revisions,
    )
    if not candidates:
        return set()

    records = MarketplaceListingRepo(db).live_records(conv_ids=candidates)
    parents = _refresh_parents(db, records, revisions)
    keys_by_conv: dict[str, list[_DiffKey]] = {}
    unknown_sent: set[str] = set()
    for rec in records:
        conv_id = rec.conversation_id
        current_rev = revisions.get(conv_id)
        if not current_rev:
            continue
        sent = rec.revision_id
        if not sent:
            unknown_sent.add(conv_id)
            continue
        if sent == current_rev:
            continue
        parent = parents.get((conv_id, rec.marketplace))
        keys_by_conv.setdefault(conv_id, []).append((current_rev, sent, rec.marketplace, parent))

    wanted = {
        key
        for conv_id, group in keys_by_conv.items()
        if conv_id not in unknown_sent
        for key in group
    }
    with _MARKET_DIFF_LOCK:
        generation = _MARKET_DIFF_GENERATION
        cached = {key: _MARKET_DIFF_CACHE[key] for key in wanted if key in _MARKET_DIFF_CACHE}
        uncached = wanted - cached.keys()
        if len(_MARKET_DIFF_CACHE) + len(uncached) > _MARKET_DIFF_MAX:
            _MARKET_DIFF_CACHE.clear()
            cached.clear()
            uncached = wanted

    if uncached:
        needed_revs = {rev for current_rev, sent_rev, _, parent in uncached for rev in (current_rev, sent_rev, parent) if rev}
        bodies = ListingRepo(db).revision_bodies(needed_revs)
        resolved: dict[_DiffKey, bool] = {}
        for key in uncached:
            current_rev, sent_rev, marketplace, parent = key
            changes = None
            if sent_rev in bodies and current_rev in bodies:
                changes = marketplace_changes(bodies[sent_rev], bodies[current_rev], marketplace)
            delta = _refresh_changes(bodies, current_rev, parent, marketplace)
            resolved[key] = classify_marketplace_changes(changes, delta) == "manual_pending"
        cached.update(resolved)
        with _MARKET_DIFF_LOCK:
            if _MARKET_DIFF_GENERATION == generation:
                if len(_MARKET_DIFF_CACHE) + len(resolved) > _MARKET_DIFF_MAX:
                    _MARKET_DIFF_CACHE.clear()
                _MARKET_DIFF_CACHE.update(resolved)

    behind = set(unknown_sent)
    for conv_id, group in keys_by_conv.items():
        if conv_id in behind:
            continue
        if any(cached[key] for key in group):
            behind.add(conv_id)
    return behind


def pending_edits(db: Session, conversation_id: str | None = None) -> list[dict[str, Any]]:
    """Items with local edits their live marketplaces do not show yet, newest edit first."""
    query = select(Conversation).order_by(Conversation.updated_at.desc(), Conversation.id.desc())
    if conversation_id:
        query = query.where(Conversation.id == conversation_id)
    convs = list(db.scalars(query).all())
    current = {
        conv_id: rev_id
        for conv_id, rev_id in db.execute(select(Listing.conversation_id, Listing.current_revision_id)).all()
        if rev_id
    }
    unsent = _candidates(db, convs, current)
    if not unsent:
        return []
    records = MarketplaceListingRepo(db).live_records(conv_ids=unsent)
    parents = _refresh_parents(db, records, current)
    wanted = set(parents.values()) | {current[conv_id] for conv_id in unsent} | {
        rec.revision_id for rec in records if rec.conversation_id in unsent and rec.revision_id
    }
    bodies = ListingRepo(db).revision_bodies(wanted)
    hashes = {rev_id: normalized_listing_hash(body) for rev_id, body in bodies.items()}

    items: list[dict[str, Any]] = []
    for conv in convs:
        if conv.id not in unsent:
            continue
        rev_id = current[conv.id]
        raw_now = bodies.get(rev_id)
        now = _comparable(raw_now)
        behind: list[dict[str, Any]] = []
        for rec in sorted((r for r in records if r.conversation_id == conv.id), key=lambda r: r.marketplace):
            sent = rec.revision_id
            if sent and (sent == rev_id or (hashes.get(sent) and hashes[sent] == hashes.get(rev_id))):
                continue
            changes = None
            if sent and sent in bodies and raw_now is not None:
                changes = marketplace_changes(bodies[sent], raw_now, rec.marketplace)
            delta = _refresh_changes(bodies, rev_id, parents.get((conv.id, rec.marketplace)), rec.marketplace)
            classification = classify_marketplace_changes(changes, delta)
            if classification == "synced":
                continue
            behind.append({
                "marketplace": rec.marketplace,
                "classification": classification,
                "live_revision_id": sent,
                "listing_url": rec.listing_url,
                # None when Anteroom does not know which version the marketplace was sent.
                "changes": changes,
            })
        if behind:
            items.append({
                "conversation_id": conv.id,
                "title": str(now.get("title") or conv.title or "Untitled"),
                "revision_id": rev_id,
                "updated_at": conv.updated_at.isoformat() if conv.updated_at else None,
                "marketplaces": behind,
            })
    return items


def _restore_fields(current: dict, sent: dict[str, dict], *, restore_general: bool) -> dict:
    restored = copy.deepcopy(current)
    market_locks = {market: locked_paths(source) for market, source in sent.items()}
    owners: dict[str, str] = {}
    shared: set[str] = set()

    def restore(source: dict, root: str, child: str | None = None) -> None:
        target = restored if child is None else restored.get(root)
        values = source if child is None else source.get(root)
        key = child or root
        if isinstance(values, dict) and key in values:
            if not isinstance(target, dict):
                target = restored[root] = {}
            target[key] = copy.deepcopy(values[key])
        elif isinstance(target, dict) and key in target:
            del target[key]
            if child is not None and not target:
                restored.pop(root)

    for market, source in sent.items():
        root = f"{market}_specifics"
        owners[root] = market
        restore(source, root)
        for suffix in ("", "_path", "_suggested"):
            owners[f"direct_category_ids.{market}{suffix}"] = market
            restore(source, "direct_category_ids", market + suffix)
        owners[f"marketplace_photos.{market}"] = market
        restore(source, "marketplace_photos", market)
        for path in set(current.get(PRICE_FOLLOWERS) or {}) | set(source.get(PRICE_FOLLOWERS) or {}):
            if path.startswith(root + "."):
                restore(source, PRICE_FOLLOWERS, path)

    if restore_general:
        first = next(iter(sent.values()))
        missing = object()
        for root in ROOTS.difference(_IGNORED_DIFF_KEYS, _PER_MARKET_CHILDREN):
            if not root.endswith("_specifics") and all(
                body.get(root, missing) == first.get(root, missing) for body in sent.values()
            ):
                shared.add(root)
                restore(first, root)

    # Follow each restored field's lock. Keep today's lock if General versions disagree about it.
    original = locked_paths(current)
    locks = original.copy()
    for path in original.union(*market_locks.values()):
        root, _, rest = path.partition(".")
        key = f"{root}.{rest.partition('.')[0]}" if root in _PER_MARKET_CHILDREN else root
        if key in owners:
            locked = path in market_locks[owners[key]]
        elif root in shared:
            choices = {path in paths for paths in market_locks.values()}
            if len(choices) != 1:
                continue
            locked = choices.pop()
        else:
            continue
        if locked:
            locks.add(path)
        else:
            locks.discard(path)
    if locks != original:
        if locks:
            restored["seller_fields"] = sorted(locks)
        else:
            restored.pop("seller_fields", None)
    return restored


def discard_pending_edits(
    db: Session, conv_id: str, *, expected_revision_id: str, marketplace: str | None = None,
) -> dict[str, Any]:
    """Restore marketplace fields from their own sent versions, keeping disputed General values."""
    if ConversationRepo(db).get(conv_id) is None:
        raise PendingEditsError("Listing not found.")
    listing = db.get(Listing, conv_id)
    current_id = listing.current_revision_id if listing else None
    if not current_id or current_id != expected_revision_id:
        raise RevisionConflict("This listing changed since you read it. Read it again before discarding its edits.")
    if listing_busy(conv_id, db):
        raise PendingEditsError("Wait for the active listing job or background task to finish before discarding edits.")

    records = MarketplaceListingRepo(db).live_records(conv_id)
    if marketplace:
        records = [rec for rec in records if rec.marketplace == marketplace]
    if not records:
        where = f"on {marketplace}" if marketplace else "on any marketplace"
        raise PendingEditsError(f"This item is not live {where} through Anteroom, so there is no sent version to go back to.")
    ids = {rec.marketplace: rec.revision_id for rec in records if rec.revision_id}
    bodies = ListingRepo(db).revision_bodies(set(ids.values()) | {current_id})
    sources = {market: rev for market, rev in ids.items() if rev in bodies}
    if not sources or current_id not in bodies:
        raise PendingEditsError("The version last sent to this item's marketplaces is no longer stored.")
    current_json = bodies[current_id]
    restored = _restore_fields(
        current_json, {market: bodies[rev] for market, rev in sources.items()},
        restore_general=marketplace is None and len(sources) == len(records),
    )
    provenance = {
        "restored_from_revision_ids": sources,
        "restored_from_revision_id": next(iter(sources.values())) if len(set(sources.values())) == 1 else None,
    }
    if current_json == restored:
        return {"discarded": False, "revision_id": current_id, **provenance, "listing": current_json}

    saved = listing_editor.save_listing_edit(
        conv_id, restored, db, source="restore",
        expected_revision_id=expected_revision_id, commit=False, verbatim=True,
    )
    # Going back is not a correction for generation to learn from.
    db.query(ListingCorrection).filter_by(revision_id=saved["revision_id"]).update({"source": "restore"})
    db.commit()
    return {"discarded": True, "revision_id": saved["revision_id"], **provenance,
            "listing": saved["listing"], "validation": saved["validation"]}
