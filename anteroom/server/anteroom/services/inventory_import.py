"""Shared local import lifecycle. Marketplace ownership is verified by the caller."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
import threading
import time
from typing import NamedTuple
from weakref import WeakValueDictionary

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from anteroom.config import MAX_PHOTO_COUNT
from anteroom.database import in_worker_session
from anteroom.repositories import inventory_imports
from anteroom.repositories.queries import ConversationRepo
from anteroom.services import import_reviews, photos
from anteroom.services.photo_store import photo_store
from anteroom.services.api_job_lock import start_gate
from anteroom.services.relay_sales import matching_listings, reconcile_unmatched
from anteroom.services.safe_fetch import DOWNLOAD_TIMEOUT_SEC, fetch_public, is_image_type
from anteroom.services.service_context import current


class ImportConflict(ValueError):
    pass


class LinkError(ValueError):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code


def owner(db: Session, marketplace: str, listing_id: str):
    matches = list({conv.id: conv for conv in [*matching_listings(db, marketplace, listing_id),
                                             *inventory_imports.owners_by_id(db, marketplace, listing_id)]}.values())
    if len(matches) > 1:
        raise ImportConflict("This listing matches more than one Anteroom item. Resolve the duplicate inventory first.")
    return matches[0] if matches else None


def owners_for_listings(
    db: Session, marketplace: str, listing_ids: list[str],
) -> dict[str, list[str]]:
    """Batch-resolve owning conversation IDs for a page of marketplace listing IDs.

    Mirrors ``owner(db, marketplace, listing_id)`` across direct records,
    ended listing history, journaled Etsy draft URLs, and seller notes in 3
    constant SQL queries instead of O(rows) LIKE scans.
    """
    from sqlalchemy import select

    from anteroom.models.conversation import Conversation
    from anteroom.models.marketplace_connection import MarketplaceListingHistory
    from anteroom.models.marketplace_listing import MarketplaceListing
    from anteroom.services.marketplace_identity import listing_id as listing_id_from_url
    from anteroom.services.vendoo_import import parse_notes

    norm = (lambda value: value.lower()) if marketplace == "poshmark" else (lambda value: value)
    wanted_by_norm: dict[str, list[str]] = {}
    for raw_id in listing_ids:
        if not raw_id:
            continue
        wanted_by_norm.setdefault(norm(raw_id), []).append(raw_id)
    if not wanted_by_norm:
        return {}

    etsy_draft_url_to_id: dict[str, str] = {}
    if marketplace == "etsy":
        for lid in listing_ids:
            if lid:
                etsy_draft_url_to_id[f"https://www.etsy.com/your/shops/me/listing-editor/edit/{lid}"] = lid
                etsy_draft_url_to_id[f"https://www.etsy.com/your/shops/me/listing-editor/edit/{lid}/"] = lid

    # Track matching conversation IDs per normalized listing ID, preserving existence checks.
    hits_by_norm: dict[str, set[str]] = {key: set() for key in wanted_by_norm}

    def record(candidate: str | None, conv_id: str | None) -> None:
        if not candidate or not conv_id:
            return
        key = norm(candidate)
        bucket = hits_by_norm.get(key)
        if bucket is not None:
            bucket.add(conv_id)

    for conv_id, lid, ebay_id, url, draft_url in db.execute(
        select(
            MarketplaceListing.conversation_id,
            MarketplaceListing.listing_id,
            MarketplaceListing.ebay_listing_id,
            MarketplaceListing.listing_url,
            MarketplaceListing.draft_url,
        ).where(MarketplaceListing.marketplace == marketplace)
    ):
        record(lid, conv_id)
        record(ebay_id, conv_id)
        if url:
            record(listing_id_from_url(marketplace, url), conv_id)
        if etsy_draft_url_to_id and draft_url:
            matched_etsy = etsy_draft_url_to_id.get(draft_url)
            if matched_etsy:
                record(matched_etsy, conv_id)

    for conv_id, lid, ebay_id, url in db.execute(
        select(
            MarketplaceListingHistory.conversation_id,
            MarketplaceListingHistory.listing_id,
            MarketplaceListingHistory.ebay_listing_id,
            MarketplaceListingHistory.listing_url,
        ).where(MarketplaceListingHistory.marketplace == marketplace)
    ):
        record(lid, conv_id)
        record(ebay_id, conv_id)
        if url:
            record(listing_id_from_url(marketplace, url), conv_id)

    for conv_id, raw_notes in db.execute(
        select(Conversation.id, Conversation.notes).where(Conversation.notes.isnot(None), Conversation.notes != "")
    ):
        if not isinstance(raw_notes, str):
            continue
        if "vendooListingUrls" not in raw_notes and "marketplaceMarks" not in raw_notes:
            continue
        notes = parse_notes(raw_notes)
        urls = notes.get("vendooListingUrls") or {}
        marks = notes.get("marketplaceMarks") or {}
        mark = marks.get(marketplace) if isinstance(marks, dict) else None
        linked = (
            urls.get(marketplace) if isinstance(urls, dict) else None,
            mark.get("url") if isinstance(mark, dict) and mark.get("state") == "listed" else None,
        )
        for url in linked:
            if url:
                record(listing_id_from_url(marketplace, url), conv_id)

    # Filter out any orphaned MarketplaceListing / History rows whose Conversation was deleted.
    all_conv_ids = {cid for bucket in hits_by_norm.values() for cid in bucket}
    existing_convs: set[str] = set()
    if all_conv_ids:
        existing_convs = set(db.scalars(select(Conversation.id).where(Conversation.id.in_(all_conv_ids))))

    out: dict[str, list[str]] = {}
    for key, raw_ids in wanted_by_norm.items():
        valid = sorted(cid for cid in hits_by_norm[key] if cid in existing_convs)
        for raw_id in raw_ids:
            out[raw_id] = valid
    return out


async def download_photos(urls: list[str], collection_id: str) -> list[dict]:
    limit = asyncio.Semaphore(4)
    async with httpx.AsyncClient(timeout=DOWNLOAD_TIMEOUT_SEC, follow_redirects=False, trust_env=False) as client:
        async def download(index: int, url: str):
            async with limit:
                try:
                    content, content_type, _ = await fetch_public(client, url, accept=is_image_type)
                    return await asyncio.to_thread(photos.process_bytes, content, f"import-{index + 1}.jpg", content_type, collection_id=collection_id)
                except (httpx.HTTPError, ValueError, OSError):
                    return None
        result = await asyncio.gather(*(download(index, url) for index, url in enumerate(urls[:MAX_PHOTO_COUNT])))
    return [meta for meta in result if meta]


def _result(db: Session, conv_id: str, listing_id: str, *, reused: bool, warnings: list[str]) -> dict:
    return {"conversation_id": conv_id, "listing_id": listing_id, "reused": reused,
            "photo_count": len(ConversationRepo(db).get_photos(conv_id)), "warnings": warnings}


_REUSED = "Already in Anteroom. Existing edits and photos were kept."


class _Compared(NamedTuple):
    """What the first match check saw: each item's title, and the items whose titles read like the listing."""
    titles: dict[str, str | None]
    close: frozenset[str]


def _match(db: Session, marketplace: str, listing_id: str, snapshot: dict,
           compared: _Compared | None = None) -> tuple[dict | None, _Compared]:
    """An item that looks like this listing, which import all leaves for the seller instead of duplicating it.

    The full comparison runs before the seller's import lock. Given what it saw, the one inside the lock scores only
    items added or retitled since, and checks the close ones again, since one may have left this marketplace.
    """
    from anteroom.models.conversation import Conversation
    from anteroom.services.chrome_import import close_titles, suggested_match, title_tokens

    titles: dict[str, str | None] = dict(db.query(Conversation.id, Conversation.title).all())
    title = str(snapshot.get("title") or "")
    changed = titles.items() if compared is None else [
        (conv_id, local) for conv_id, local in titles.items()
        if conv_id not in compared.titles or compared.titles[conv_id] != local or conv_id in compared.close]
    items = [(conv_id, local, title_tokens(local)) for conv_id, local in changed if local and local.strip()]
    value = snapshot.get("price")
    price = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
    close_hits = close_titles(title, items) if items else []
    match = suggested_match(db, marketplace, listing_id, title, price, items, precomputed_close=close_hits) if close_hits else None
    close = frozenset(conv_id for _, conv_id, _ in close_hits) if compared is None else compared.close
    if match:
        # Kept for the seller to review on any device, and for their assistant.
        import_reviews.hold(db, marketplace, listing_id, title, price, match)
    return match, _Compared(titles, close)


def _held(listing_id: str, match: dict) -> dict:
    return {"conversation_id": None, "listing_id": listing_id, "reused": False, "photo_count": 0, "warnings": [], "match": match}


def _reused(db: Session, marketplace: str, listing_id: str) -> dict | None:
    existing = owner(db, marketplace, listing_id)
    return _result(db, existing.id, listing_id, reused=True, warnings=[_REUSED]) if existing else None


# Live SQLite guards only, one per seller; PostgreSQL coordinates through its transaction.
_import_locks: WeakValueDictionary[str, threading.Lock] = WeakValueDictionary()
_import_locks_gate = threading.Lock()


@contextmanager
def _import_guard(db: Session) -> Iterator[None]:
    """One import-all save at a time per seller, from the match check through the commit.

    Two marketplaces importing at once then never both create the same item. Other sellers do not
    wait: on Postgres the lock is the seller's own transaction advisory lock, released at commit.
    """
    context = current()
    seller = context.seller_id if context else "local"
    if db.get_bind().dialect.name == "postgresql":
        # create_import commits while this transaction lock is held. A waiting
        # connection's following reads see the committed item (READ COMMITTED).
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:identity, 0))"),
                   {"identity": f"anteroom-inventory-import:{seller}"})
        yield
    else:
        with _import_locks_gate:
            lock = _import_locks.get(seller)
            if lock is None:
                lock = threading.Lock()
                _import_locks[seller] = lock
        with lock:
            yield


def _create(db: Session, marketplace: str, listing_id: str, snapshot: dict, urls: list[str], downloaded: list[dict],
            binding: dict | None, target_id: str, kept: dict, compared: _Compared | None) -> dict:
    if compared is None:
        return _save(db, marketplace, listing_id, snapshot, urls, downloaded, binding, target_id, kept)
    with _import_guard(db):
        if reused := _reused(db, marketplace, listing_id):
            return reused
        # Checked again: another import may have saved a matching item, or one may have left this marketplace.
        if match := _match(db, marketplace, listing_id, snapshot, compared)[0]:
            return _held(listing_id, match)
        return _save(db, marketplace, listing_id, snapshot, urls, downloaded, binding, target_id, kept)


def _save(db: Session, marketplace: str, listing_id: str, snapshot: dict, urls: list[str], downloaded: list[dict],
          binding: dict | None, target_id: str, kept: dict) -> dict:
    with start_gate():
        if reused := _reused(db, marketplace, listing_id):
            return reused
        from anteroom.services.seller_overrides import quantity_for
        from anteroom.services.unsent_edits import normalized_listing_hash

        conv = inventory_imports.create_import(
            db, marketplace, snapshot, listing_id, downloaded, binding,
            identity=target_id, normalized_hash=normalized_listing_hash(snapshot),
            listed_quantity=quantity_for(snapshot, marketplace),
        )
        kept["photos"] = True
    # Imported as its own item: nothing about this listing is left to review.
    import_reviews.resolve(db, marketplace, listing_id)
    db.commit()
    warnings = []
    if len(downloaded) < len(urls):
        warnings.append(f"Imported {len(downloaded)} of {len(urls)} photos. Add the missing photos before crosslisting.")
    elif not downloaded:
        warnings.append("The marketplace did not provide photos. Add photos before crosslisting.")
    reconcile_unmatched(db, conversation_id=conv.id)
    return _result(db, conv.id, listing_id, reused=False, warnings=warnings)


async def save_owned_listing(marketplace: str, listing_id: str, snapshot: dict, urls: list[str],
                             verify_connection: Callable[[], None], *, binding: dict | None = None,
                             unless_matched: bool = False) -> dict:
    """Save an already verified listing; reuse an existing local identity without overwriting it.

    With ``unless_matched`` (import all), a listing that looks like an existing
    item is not saved: the result names the match for the seller to review.
    Database steps run on worker threads with their own sessions, none open while photos download.
    """
    await asyncio.to_thread(verify_connection)
    if reused := await in_worker_session(_reused, marketplace, listing_id):
        return reused
    compared = None
    if unless_matched:
        match, compared = await in_worker_session(_match, marketplace, listing_id, snapshot)
        if match:
            return _held(listing_id, match)
    urls = list(dict.fromkeys(url for url in urls if isinstance(url, str) and url))
    from anteroom.models.conversation import new_id
    target_id = new_id()
    downloaded = await download_photos(urls, target_id)
    kept = {"photos": False}
    try:
        await asyncio.to_thread(verify_connection)
        # Finish the save even if the request goes away, so its photos are either kept or deleted.
        return await asyncio.shield(in_worker_session(
            _create, marketplace, listing_id, snapshot, urls, downloaded, binding, target_id, kept, compared))
    finally:
        if not kept["photos"]:
            for meta in downloaded:
                photo_store().delete(meta["stored_filename"])


_NAMES = {"ebay": "eBay", "etsy": "Etsy", "poshmark": "Poshmark", "mercari": "Mercari", "depop": "Depop"}


async def link_owned_listing(marketplace: str, listing_id: str, conversation_id: str,
                             verify: Callable[[], Awaitable[None]], *, deadline: float | None = None) -> dict:
    """Record that an existing item is live on this marketplace listing.

    Only the link is written: the item's edits and photos stay as they are, and
    the marketplace is only read. ``verify`` checks the listing is still the
    seller's and still for sale, and raises when it is not. No session is open
    while it runs.

    With ``deadline`` (a ``time.monotonic()`` value), ``verify`` is cut off then
    with ``TimeoutError`` and nothing is written. Once it has passed, the link
    is a local database step: it runs to its end (it writes in several commits
    and cannot be stopped halfway), so the result returned is what was saved.
    """
    existing = await in_worker_session(_link_target, marketplace, listing_id, conversation_id)
    if not existing:
        if deadline is None:
            await verify()
        else:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            await asyncio.wait_for(verify(), timeout=remaining)
    return await in_worker_session(_link, marketplace, listing_id, conversation_id, existing)


def _link_target(db: Session, marketplace: str, listing_id: str, conversation_id: str) -> bool:
    """Whether the item already holds this listing. Raises when it cannot be linked."""
    from anteroom.services.marketplace_delist import listings

    name = _NAMES.get(marketplace, marketplace)
    if not ConversationRepo(db).get(conversation_id):
        raise LinkError(404, "That Anteroom item no longer exists.")
    try:
        existing = owner(db, marketplace, listing_id)
    except ImportConflict as exc:
        raise LinkError(409, str(exc)) from exc
    if existing and existing.id != conversation_id:
        raise LinkError(409, "This listing is already linked to another Anteroom item.")
    if not existing:
        current = listings(db, conversation_id).get(marketplace) or {}
        if current.get("listing_id") and current["listing_id"] != listing_id:
            raise LinkError(409, f"This item is already linked to another {name} listing.")
    return existing is not None


def _link(db: Session, marketplace: str, listing_id: str, conversation_id: str, existing: bool) -> dict:
    from anteroom.services.marketplace_delist import DelistError, mark
    from anteroom.services.marketplace_identity import public_listing_url

    if not existing:
        try:
            mark(db, conversation_id, marketplace, "listed", public_listing_url(marketplace, listing_id))
        except DelistError as exc:
            raise LinkError(exc.status_code, str(exc)) from exc
    import_reviews.resolve(db, marketplace, listing_id)
    db.commit()
    return {"conversation_id": conversation_id, "listing_id": listing_id, "reused": True, "linked": True,
            "photo_count": len(ConversationRepo(db).get_photos(conversation_id)),
            "warnings": [] if existing else ["Linked to the existing item. Its edits and photos were kept."]}
