"""Editable listing values only; operational identities belong to server records."""
from fastapi import HTTPException
from pydantic import ValidationError

from anteroom.services.hosted_fields import DraftFields

MARKETS = frozenset({'ebay', 'poshmark', 'mercari', 'depop', 'etsy'})

# `seller_fields` names the values the seller set: the editor shows a marketplace
# price that follows General apart from one set on that marketplace. A save can
# only add to the saved list (`prepare_user_listing` unions both).
ROOTS = frozenset(DraftFields.model_fields) | {'title', 'originalPrice', 'tags', 'material', 'style', 'care', 'flaws', 'measurements', 'direct_category_ids', 'marketplace_photos', 'seller_fields'} | {f'{market}_specifics' for market in MARKETS}
BLOCKED = frozenset({'userid', 'conversationid', 'revisionid', 'parentrevisionid', 'apikey', 'token', 'accesstoken', 'refreshtoken',
                     'authorization', 'cookie', 'cookies', 'password', 'headers', 'postid', 'listingid', 'draftid', 'itemid',
                     'storedfilename', 'sourcefilename', 'filename', 'filepath', 'url', 'listingurl', 'drafturl', 'vendooitemid'})


def stored_listing_fields(raw):
    """Project a server-generated revision onto the editable client contract."""
    payload = {key: value for key, value in raw.items() if key in ROOTS}
    # Generation and imports store a blank text field as null; the editor
    # edits it as an empty string.
    for name, field in DraftFields.model_fields.items():
        if payload.get(name, '') is None and field.default == '':
            payload[name] = ''
    categories = payload.get('direct_category_ids')
    if isinstance(categories, dict):
        # Generation keeps its search query beside the chosen categories.
        # That provenance is server-owned, not an editable category identity.
        payload['direct_category_ids'] = {
            key: value for key, value in categories.items() if category_key(key, value)
        }
    if 'seller_fields' in payload:
        # Read only what a save may send back, so an odd stored entry never stops the listing opening.
        locks = payload['seller_fields']
        payload['seller_fields'] = [path for path in locks if seller_field(path)][:MAX_SELLER_FIELDS] \
            if isinstance(locks, list) else []
    return editable_listing(without_operational_keys(payload))


MAX_SELLER_FIELDS = 2000


def seller_field(path):
    return isinstance(path, str) and 0 < len(path) <= 200


def category_key(key, value):
    """A marketplace's category id or path, or `<market>_suggested`: true when Anteroom picked the closest option."""
    if key.endswith('_suggested'):
        return key.removesuffix('_suggested') in MARKETS and value is True
    return key in MARKETS or key.removesuffix('_path') in MARKETS


def operational_key(key):
    normalized = ''.join(character for character in key.lower() if character.isalnum())
    return key.startswith('_') or len(key) > 100 or normalized in BLOCKED


def without_operational_keys(value):
    """Drop server-owned keys (imported live links, internal markers) a client may not edit."""
    if isinstance(value, dict):
        return {key: without_operational_keys(item) for key, item in value.items() if not operational_key(key)}
    if isinstance(value, list):
        return [without_operational_keys(item) for item in value]
    return value


def editable_listing(raw):
    if not isinstance(raw, dict) or any(key not in ROOTS for key in raw):
        raise HTTPException(422, 'Only listing fields can be saved')
    categories = raw.get('direct_category_ids')
    if categories is not None and (not isinstance(categories, dict) or any(
        not category_key(key, value) for key, value in categories.items())):
        raise HTTPException(422, 'Only marketplace category identities can be supplied')
    try:
        DraftFields.model_validate({key: value for key, value in raw.items() if key in DraftFields.model_fields})
    except ValidationError:
        raise HTTPException(422, 'Enter valid General listing values') from None
    if raw.get('title') is not None and (not isinstance(raw['title'], str) or len(raw['title']) > 200):
        raise HTTPException(422, 'Enter a title of up to 200 characters')
    locks = raw.get('seller_fields')
    if locks is not None and (not isinstance(locks, list) or len(locks) > MAX_SELLER_FIELDS
                              or not all(seller_field(path) for path in locks)):
        raise HTTPException(422, 'Protected fields must be a list of field names')
    nodes = 0

    def validate(value, depth=0):
        nonlocal nodes
        nodes += 1
        if depth > 8 or nodes > 10000:
            raise HTTPException(422, 'Listing fields exceed the size limit')
        if value is None or isinstance(value, bool):
            return
        if isinstance(value, str):
            if len(value) > 20000:
                raise HTTPException(422, 'A listing field is too long')
            return
        if isinstance(value, int | float):
            import math
            if not math.isfinite(value):
                raise HTTPException(422, 'Enter a finite number')
            return
        if isinstance(value, list):
            for item in value:
                validate(item, depth + 1)
            return
        if isinstance(value, dict):
            for key, item in value.items():
                if operational_key(key):
                    raise HTTPException(422, 'Operational fields cannot be supplied')
                validate(item, depth + 1)
            return
        raise HTTPException(422, 'Unsupported listing value')

    validate(raw)
    return raw


def validate_media(db, conversation_id, listing, *, photos=None):
    """Media selectors name saved assets on this item, never another row's IDs."""
    from sqlalchemy import select
    from anteroom.models.conversation import Photo
    from anteroom.services.marketplace_media import PHOTO_LIMITS

    picks = listing.get('marketplace_photos')
    if picks is not None:
        if not isinstance(picks, dict) or any(market not in PHOTO_LIMITS for market in picks):
            raise HTTPException(422, 'Choose photos for a supported marketplace')
        for identifiers in picks.values():
            if (not isinstance(identifiers, list) or len(identifiers) > 100
                    or any(not isinstance(value, str) for value in identifiers)
                    or len(set(identifiers)) != len(identifiers)):
                raise HTTPException(422, 'Choose each photo once, in the order to send it')
        all_ids = {identifier for identifiers in picks.values() for identifier in identifiers}
        if all_ids:
            if photos is not None:
                photo_markets = {photo.id: photo.marketplace for photo in photos}
            else:
                photo_markets = dict(db.execute(select(Photo.id, Photo.marketplace).where(
                    Photo.conversation_id == conversation_id, Photo.id.in_(all_ids),
                )).all())
            for market, identifiers in picks.items():
                if any(
                    identifier not in photo_markets
                    or photo_markets[identifier] not in (None, market)
                    for identifier in identifiers
                ):
                    raise HTTPException(422, 'Choose photos from this listing and marketplace form')
    for market in MARKETS:
        values = listing.get(f'{market}_specifics')
        if values is not None and not isinstance(values, dict):
            raise HTTPException(422, 'Marketplace fields must be an object')
        video_id = (values or {}).get('videoId')
        if video_id:
            from anteroom.models.listing_video import ListingVideo
            from anteroom.services.listing_videos import VIDEO_MARKETPLACES
            if market not in VIDEO_MARKETPLACES:
                raise HTTPException(422, 'This marketplace does not take listing videos')
            if not isinstance(video_id, str) or db.scalar(select(ListingVideo.id).where(
                    ListingVideo.id == video_id, ListingVideo.conversation_id == conversation_id)) is None:
                raise HTTPException(422, 'Choose a video from this listing')


def remove_photo_selections(db, conversation_id, photo_id):
    """Keep the current form picks usable after an explicitly deleted photo."""
    import copy
    from sqlalchemy import select
    from anteroom.models.listing import Listing, ListingRevision

    listing = db.get(Listing, conversation_id)
    if listing is None or not listing.current_revision_id:
        return
    revision = db.scalar(select(ListingRevision).where(ListingRevision.id == listing.current_revision_id,
                                                       ListingRevision.conversation_id == conversation_id))
    if revision is None or not isinstance(revision.listing_json, dict):
        return
    payload = copy.deepcopy(revision.listing_json)
    picks = payload.get('marketplace_photos')
    if not isinstance(picks, dict):
        return
    changed = False
    for market, identifiers in list(picks.items()):
        if isinstance(identifiers, list) and photo_id in identifiers:
            picks[market] = [value for value in identifiers if value != photo_id]
            changed = True
    if changed:
        from anteroom.services.etsy_fields import etsy_eligible
        from anteroom.services.unsent_edits import normalized_listing_hash

        updated = ListingRevision(
            conversation_id=conversation_id, listing_json=payload,
            normalized_hash=normalized_listing_hash(payload),
            etsy_eligible=etsy_eligible(payload),
            source='photo_removed', parent_revision_id=revision.id,
        )
        db.add(updated)
        db.flush()
        listing.current_revision_id = updated.id
        listing.validation_status = None
        listing.validation_errors = None
        from anteroom.services.listing_quality import record_revision

        record_revision(db, revision, updated)
        from anteroom.services import item_events

        item_events.record_revision_event(
            db,
            conversation_id,
            before=revision.listing_json,
            after=payload,
            previous_revision_id=revision.id,
            revision_id=updated.id,
            source='photo_removed',
        )
