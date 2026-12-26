"""The existing application's account-scoped HTTP contract.

Every query uses the verified seller session. No desktop services are imported
or started, and no request accepts an owner, file path or operational identity.
"""
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, update
from sqlalchemy.orm import defer

from anteroom.models.conversation import Conversation, Message, Photo
from anteroom.models.job import ACTIVE_JOB_STATUSES, Job
from anteroom.models.listing import Listing, ListingRevision
from anteroom.models.marketplace_listing import LIVE_STATES
from anteroom.services.photo_roles import roles_for_conversation
from anteroom.services.validation import etsy_eligible, validate_listing
from anteroom.repositories import hosted_drafts
from anteroom.repositories.queries import ConversationRepo, ListingRepo, scheduled_publish_at_column
from anteroom.routes import api_contract as contract
from anteroom.routes.api_contract import CONFLICT, NOT_FOUND, REFUSED
from anteroom.routes.hosted_direct_listing import ACTION_MARKETPLACES
from anteroom.services import generation_feedback, listing_quality, user_settings
from anteroom.services.hosted_database import get_seller_db, in_seller_session
from anteroom.services.hosted_limits import bounded_route_class
from anteroom.services.hosted_listing_contract import editable_listing, stored_listing_fields
from anteroom.services.inventory_facets import scheduled_publish_iso
from anteroom.version import app_version

# Listing saves, UI prefs, and metadata writes; photos upload through dedicated photo routes.
MAX_WORKSPACE_BODY_BYTES = 2 * 1024 * 1024

router = APIRouter(
    prefix='/api',
    route_class=bounded_route_class(lambda: MAX_WORKSPACE_BODY_BYTES, too_large_detail='Request body is too large'),
)


def conversation(db, identity, *, lock=False):
    row = db.get(Conversation, identity, with_for_update=True if lock else None)
    if row is None:
        raise HTTPException(404, 'Listing not found')
    return row


def assert_idle(db, identity):
    from anteroom.services.background_tasks import require_idle
    require_idle(db, identity)
    if db.scalar(select(Job.id).where(Job.conversation_id == identity, Job.status.in_(ACTIVE_JOB_STATUSES)).limit(1)):
        raise HTTPException(409, 'Wait for the current listing action to finish')


def check_stock_location(db, location_id):
    if location_id:
        from anteroom.services import stock_locations
        if stock_locations.get_location(db, location_id) is None:
            raise HTTPException(404, 'Location not found')


def iso(value):
    return value.isoformat() if value else None


def conversation_response(row, listing=None, direct=None, *, notes=None, include_notes=True, missing_sale_data=None, sold=None,
                          price_drift=None, price_floor_hits=None, scheduled_publish_at=None, is_etsy_eligible=None,
                          draft_hold_reason=None):
    """One inventory row. ``notes`` are the parsed notes when the caller deferred loading them.

    ``sold`` is the item's status from its sales: the Sold tab sorts by its
    sale date, the one Analytics shows.
    """
    from anteroom.services.imported_listing import imported_fields
    from anteroom.services.vendoo_import import parse_notes

    if notes is None:
        notes = parse_notes(row.notes)
    result = {'id': row.id, 'title': row.title, 'status': row.status,
            'scheduled_publish_at': scheduled_publish_iso(scheduled_publish_at),
            'draft_hold_reason': draft_hold_reason,
            'stock_location_id': row.stock_location_id, 'settled_at': iso(row.settled_at), 'unsettled_at': iso(row.unsettled_at),
            'created_at': iso(row.created_at) or '', 'updated_at': iso(row.updated_at) or '',
            'sku': (listing or {}).get('sku'), 'price': (listing or {}).get('price'),
            'quantity': (listing or {}).get('quantity'),
            'etsy_eligible': (
                bool(is_etsy_eligible)
                if is_etsy_eligible is not None
                else (etsy_eligible(listing) if listing is not None else True)
            ),
            'direct_marketplaces': [market for market, record in (direct or {}).items() if record['state'] in LIVE_STATES],
            'direct_records': direct or {},
            'sold_marketplaces': list(sold.sold_on) if sold else [],
            'units_sold': sold.units_sold if sold else 0,
            'sold_at': sold.sold_at.isoformat() if sold and sold.sold_at else None,
            'missing_sale_data': missing_sale_data or [],
            'inactive_marketplaces': [market for market, record in (direct or {}).items() if record.get('inactive')],
            'price_drift': price_drift or [], 'price_floor_hits': price_floor_hits or [],
            'favorite': bool(row.favorite), 'edit_flag_reason': row.edit_flag_reason, **imported_fields(notes, direct or {})}
    if include_notes:
        result['notes'] = row.notes
    return result


class _Unset:
    pass


_UNSET = _Unset()


def _scheduled_publish_at(listing: Listing | None) -> datetime | None:
    if (
        listing is not None
        and listing.scheduled_status == 'scheduled'
        and listing.scheduled_revision_id is not None
        and listing.scheduled_revision_id == listing.current_revision_id
    ):
        return listing.scheduled_publish_at
    return None


def _message_response(row, identity: str) -> dict:
    return {'id': row.id, 'conversation_id': identity, 'role': row.role, 'text': row.text,
            'provider': row.provider, 'model': row.model, 'created_at': row.created_at,
            'attachments': row.attachments or []}


def listing_response(
    db,
    identity,
    *,
    conv=None,
    photo_count=None,
    photos=None,
    revision: ListingRevision | None | _Unset = _UNSET,
    messages=None,
):
    resolved_revision: ListingRevision | None = (
        hosted_drafts.current_fields_revision(db, identity)
        if isinstance(revision, _Unset)
        else revision
    )
    raw = resolved_revision.listing_json if resolved_revision and isinstance(resolved_revision.listing_json, dict) else {}
    payload = stored_listing_fields(raw)
    if 'title' not in payload:
        payload['title'] = (conv.title if conv is not None else conversation(db, identity).title) or ''
    if photos is None:
        photos = list(db.scalars(
            select(Photo).where(Photo.conversation_id == identity).order_by(Photo.display_order, Photo.id)
        ))
    count = photo_count if photo_count is not None else len(photos)
    import copy
    validation = validate_listing(copy.deepcopy(payload), count, require_photos=True,
                                  photo_roles=roles_for_conversation(db, identity, photos, messages=messages))
    return {'conversation_id': identity, 'current_revision_id': resolved_revision.id if resolved_revision else None,
            'listing': payload, 'revision_count': db.scalar(select(func.count()).select_from(ListingRevision)
                .where(ListingRevision.conversation_id == identity)), 'can_send': validation.can_send,
            'errors': validation.errors, 'warnings': validation.warnings, 'etsy_eligible': etsy_eligible(payload)}


@router.get('/runtime', response_model=contract.WorkspaceRuntime)
def runtime(request: Request, db=Depends(get_seller_db, scope="function")):
    from anteroom.services.category_tree import categories_ready
    from anteroom.services.hosted_provider import managed_ai_enabled
    from anteroom.services.photoroom import managed_photoroom_enabled
    from anteroom.routes.hosted_tasks import drafts_run, schedules_run
    generation, scheduled = drafts_run(request.app), schedules_run(request.app)
    return {'mode': 'hosted', 'features': ['inventory', 'listing_fields', 'photos', 'preferences', 'photo_edits', 'photo_studio', 'listing_videos', 'bulk_actions', 'bulk_edit', 'bulk_copy', 'bulk_delete', 'bulk_markdowns', 'assistant', 'account_deletion']
            + (['managed_ai'] if managed_ai_enabled() else [])
            + (['managed_photoroom'] if managed_photoroom_enabled() else [])
            + (['marketplace_sessions'] if scheduled else [])
            + (['marketplace_actions'] if scheduled else [])
            + (['generation', 'chat_attachments', 'bulk_regenerate'] if generation else [])
            + (['catalog_categories'] if categories_ready(db) else [])
            + (['ebay_offers'] if scheduled else []),
            'views': ['home', 'listings', 'analytics', 'settings', 'automations', 'assistant', 'marketplaces'], 'marketplace_forms': ['poshmark', 'depop', 'mercari', 'ebay', 'etsy'],
            # eBay and Etsy list through their APIs, the rest through the seller's Chrome; a restart's held slot needs the job watchdog.
            'action_marketplaces': list(ACTION_MARKETPLACES) if scheduled else []}


@router.get('/status')
def status(db=Depends(get_seller_db, scope="function")):
    from anteroom.services.listing_provider import provider_is_configured
    active = db.scalars(select(Job.id).where(Job.status.in_(ACTIVE_JOB_STATUSES)).limit(1)).first()
    return {'version': app_version(), 'provider_configured': provider_is_configured(), 'extension_connected': False,
            'active_job_id': active, 'conversations': db.scalar(select(func.count()).select_from(Conversation)),
            'database_ok': True, 'packaged': False, 'chrome_available': False, 'setup_guide_dismissed': True}


@router.get('/conversations', response_model=list[contract.ConversationSummary])
async def list_conversations(request: Request):
    return await request.app.state.seller_reads.read_response(
        request, 'inventory', inventory_response, response_model=list[contract.ConversationSummary],
    )


# Compatibility shim for installed iPhone builds whose InventoryModel.reload()
# calls GET /api/suggestions unconditionally. Replaced by: nothing (Suggestions
# was removed in #2438). Remove after 2027-01-31 once older iPhone releases have
# aged out. Reads no database rows.
@router.get('/suggestions')
def suggestions():
    return {'suggestions': []}


def inventory_response(db):
    from anteroom.models.background_task import BackgroundTask
    from anteroom.services.background_tasks import ACTIVE
    from anteroom.services.hosted_read_snapshots import snapshot_step

    # The shared sidebar filters stored inventory status. Reconcile it from
    # listings and paid sales just as the desktop list endpoint does.
    from anteroom.services.inventory_analytics import read_analytics_inputs, rows_from_inputs

    with snapshot_step(db, 'analytics'):
        analytics = read_analytics_inputs(db)
        # The sales are used after this session commits and closes; keep their
        # values with them rather than have the commit expire them.
        for line in analytics.paid:
            if line in db:
                db.expunge(line)
    sidebar = select(Conversation).options(defer(Conversation.notes)).order_by(
        Conversation.updated_at.desc(), Conversation.id.desc())
    # The sidebar rows leave notes unloaded. Reuse the compact notes already parsed for Analytics.
    notes = {identity: parsed for identity, _title, _status, parsed in analytics.conversations}
    with snapshot_step(db, 'conversations'):
        # Read the sidebar rows and worker ownership together so reconciliation
        # can reuse them. The worker can own a draft on another Machine.
        busy = select(BackgroundTask.id).where(
            BackgroundTask.conversation_id == Conversation.id,
            BackgroundTask.user_id == Conversation.user_id,
            BackgroundTask.status.in_(ACTIVE),
        ).exists()
        loaded = db.execute(sidebar.add_columns(busy)).all()
        rows = [row for row, _busy in loaded]
    with snapshot_step(db, 'reconcile'):
        repaired = ConversationRepo(db).reconcile_item_statuses(
            [row for row, busy_now in loaded if not busy_now and row.id in analytics.statuses],
            notes, analytics.statuses)
        if repaired:
            # The database's UTC values and recency order can change on repair.
            rows = db.scalars(sidebar.execution_options(populate_existing=True)).all()
    # Keep the existing sidebar's complete-list contract; it filters and
    # virtualizes locally. No historical pointers or fallback file URLs escape.
    reconciled = {row.id: row.status for row in rows}
    # Another device may create or delete a draft between these committed reads.
    # The inputs are shared with other requests: replace them, never change them.
    analytics = replace(analytics, conversations=[(identity, title, reconciled.get(identity, status), notes)
                                                  for identity, title, status, notes in analytics.conversations])
    with snapshot_step(db, 'covers'):
        ordered = select(Photo.conversation_id, Photo.id, Photo.checksum, func.row_number().over(
            partition_by=Photo.conversation_id, order_by=(Photo.display_order, Photo.id)).label('position')).where(
                Photo.marketplace.is_(None)).subquery()
        covers = {identity: (photo_id, checksum) for identity, photo_id, checksum in db.execute(
            select(ordered.c.conversation_id, ordered.c.id, ordered.c.checksum).where(ordered.c.position == 1))}
    with snapshot_step(db, 'listings'):
        current = {}
        revisions: dict[str, str] = {}
        scheduled: dict[str, datetime] = {}
        held: dict[str, str] = {}
        etsy_ok: dict[str, bool] = {}
        fields = ListingRevision.inventory_fields
        # Only the small stored fields a row shows, never listing_json.
        for identity, revision_id, joined, sku, price, quantity, eligible, publish_at, hold in db.execute(select(
                Listing.conversation_id, Listing.current_revision_id, ListingRevision.id,
                fields['sku'], fields['price'], fields['quantity'], ListingRevision.etsy_eligible,
                scheduled_publish_at_column, Listing.draft_hold_reason).outerjoin(
                ListingRevision, (ListingRevision.id == Listing.current_revision_id)
                & (ListingRevision.conversation_id == Listing.conversation_id)
                & (ListingRevision.user_id == Listing.user_id))):
            if revision_id:
                revisions[identity] = revision_id
            if publish_at is not None:
                scheduled[identity] = publish_at
            if hold:
                held[identity] = hold
            if joined is not None:
                current[identity] = {'sku': sku,
                                     'price': float(price) if price is not None else None,
                                     'quantity': int(quantity) if quantity is not None else None}
                if eligible is not None:
                    etsy_ok[identity] = bool(eligible)
    from anteroom.repositories.marketplace_listings import MarketplaceListingRepo

    with snapshot_step(db, 'direct'):
        direct, live_revs = MarketplaceListingRepo(db).summaries_and_live_revisions()
    from anteroom.services.pending_edits import pending_edit_ids

    with snapshot_step(db, 'unsent'):
        unsent = pending_edit_ids(db, rows, revisions, commit_backfill=True, preloaded_live_revisions=live_revs)
    from anteroom.services import bundles
    from anteroom.services.price_consistency import DriftReader
    from anteroom.services.price_floor import PriceFloorReader

    with snapshot_step(db, 'prices'):
        from anteroom.models.marketplace_listing import LIVE_STATES

        live_conv_ids = {
            row.id for row in rows
            if any(
                isinstance(record, dict) and record.get('state') in LIVE_STATES
                for record in direct.get(row.id, {}).values()
            )
        }
        base_prices = {conv_id: item.get('price') for conv_id, item in current.items()}
        drift = DriftReader(db, live_conv_ids=live_conv_ids, base_prices=base_prices)
        floor_conv_ids = {
            row.id for row in rows
            if any(
                isinstance(record, dict) and record.get('state') in LIVE_STATES and not record.get('inactive')
                for record in direct.get(row.id, {}).values()
            )
        }
        floor_hits = PriceFloorReader(db, conv_ids=floor_conv_ids)
        bundle_info = bundles.bundle_summaries(db, {row.id for row in rows})
    # Ledger validation, cost allocation and hashing are CPU work over loaded
    # values. Keep scarce connections available while that work runs.
    db.close()
    with snapshot_step(db, 'assemble'):
        from anteroom.services.sales_records import missing_from_paid_lines

        # The analytics inputs hold every paid line; the rest of the ledger never counts here.
        financials_cache: dict[str, tuple[dict | None, bool]] = {}
        analytics_rows = rows_from_inputs(analytics, financials_cache=financials_cache)
        missing = missing_from_paid_lines(analytics.paid, analytics_rows, financials_cache=financials_cache)
        summaries = []
        for row in rows:
            sold = analytics.statuses.get(row.id)
            summary = conversation_response(row, current.get(row.id), direct.get(row.id), notes=notes.get(row.id, {}), include_notes=False,
                                            missing_sale_data=missing.get(row.id, []), sold=sold,
                                            price_drift=drift.drift(row.id, direct.get(row.id)),
                                            price_floor_hits=floor_hits.hits(
                                                row.id, direct.get(row.id),
                                                sold_marketplaces=sold.sold_on if sold else (),
                                            ),
                                            scheduled_publish_at=scheduled.get(row.id),
                                            is_etsy_eligible=etsy_ok.get(row.id, True),
                                            draft_hold_reason=held.get(row.id))
            summary['unsent_edits'] = row.id in unsent
            if row.id in bundle_info:
                summary.update(bundle_info[row.id])
            if row.id in covers:
                from anteroom.services.photos import cover_thumb_url
                summary['cover_photo_url'] = cover_thumb_url(*covers[row.id])
            summaries.append(summary)
    return summaries


@router.post('/conversations', response_model=contract.Conversation, responses=NOT_FOUND)
def create_conversation(body: contract.ConversationInput, db=Depends(get_seller_db, scope="function")):
    # Legacy box_id is accepted on ConversationInput through 2027-01-07 for older iOS builds and ignored.
    check_stock_location(db, body.stock_location_id)
    row = Conversation(title=body.title or 'New Listing', notes=body.notes or '',
                       stock_location_id=body.stock_location_id, status='draft')
    db.add(row)
    db.commit()
    db.refresh(row)
    return conversation_response(row)


@router.get('/conversations/{identity}', response_model=contract.Conversation, responses=NOT_FOUND)
def get_conversation(identity: str, db=Depends(get_seller_db, scope="function")):
    from anteroom.services.item_status import status_for
    from anteroom.services.sales_records import missing_by_conversation
    from anteroom.services.vendoo_import import parse_notes

    from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
    from anteroom.services.price_consistency import DriftReader
    from anteroom.services.price_floor import PriceFloorReader

    row = conversation(db, identity)
    listing_row, revision = hosted_drafts.current_listing_and_revision(db, identity)
    listing_data = revision.listing_json if revision and isinstance(revision.listing_json, dict) else None
    drift = DriftReader(db, identity)
    floor_hits = PriceFloorReader(db, identity)
    direct = MarketplaceListingRepo(db).summaries(identity).get(identity, {})
    sold = status_for(db, identity, parse_notes(row.notes))
    from anteroom.services import bundles

    payload = conversation_response(row, listing=listing_data, direct=direct, missing_sale_data=missing_by_conversation(db, identity).get(identity, []),
                                    sold=sold,
                                    price_drift=drift.drift(identity, direct),
                                    price_floor_hits=floor_hits.hits(
                                        identity, direct, sold_marketplaces=sold.sold_on if sold else (),
                                    ),
                                    scheduled_publish_at=_scheduled_publish_at(listing_row),
                                    draft_hold_reason=listing_row.draft_hold_reason if listing_row is not None else None)
    if info := bundles.bundle_summaries(db, {identity}).get(identity):
        payload.update(info)
    return payload


@router.patch('/conversations/{identity}', response_model=contract.Conversation, responses={**REFUSED, **NOT_FOUND, **CONFLICT})
def edit_conversation(identity: str, body: contract.ConversationInput, db=Depends(get_seller_db, scope="function")):
    row = conversation(db, identity, lock=True)
    assert_idle(db, identity)
    changes = body.model_dump(exclude_unset=True)
    # Legacy box_id is accepted on ConversationInput through 2027-01-07 for older iOS builds and ignored.
    changes.pop('box_id', None)
    note_changes = changes.pop('note_changes', None)
    if 'stock_location_id' in changes:
        from anteroom.services import stock_locations
        try:
            stock_locations.assign_location(db, row, changes.pop('stock_location_id'))
        except LookupError as exc:
            raise HTTPException(404, 'Location not found') from exc
    for key, value in changes.items():
        setattr(row, key, value)
    if note_changes:
        from anteroom.services.vendoo_import import merge_note_changes
        row.notes = merge_note_changes(row.notes, note_changes)
    db.commit()
    db.refresh(row)
    return conversation_response(row)


@router.put('/conversations/{identity}/favorite', response_model=contract.FavoriteResult, responses=NOT_FOUND)
def set_favorite(identity: str, body: contract.FavoriteInput, db=Depends(get_seller_db, scope="function")):
    from anteroom.repositories.queries import ConversationRepo

    # Not an edit, so a busy item can still be starred.
    if not ConversationRepo(db).set_favorites([identity], body.favorite):
        raise HTTPException(404, 'Listing not found')
    return {'id': identity, 'favorite': body.favorite}


@router.put('/conversations/edit-flags', response_model=list[contract.EditFlagResult])
def set_edit_flags(body: contract.EditFlagsInput, db=Depends(get_seller_db, scope="function")):
    from anteroom.repositories.queries import ConversationRepo

    return ConversationRepo(db).set_edit_flags(body.ids, body.flagged, body.reason)


@router.get('/conversations/{identity}/screen')
def listing_screen(identity: str, db=Depends(get_seller_db, scope="function")):
    """Editor and marketplace panel reads share one seller transaction."""
    import copy
    from anteroom.repositories.marketplace_listings import MarketplaceListingRepo
    from anteroom.routes.marketplace_accounts import conversation_new_sales
    from anteroom.services import marketplace_delist, native_marketplaces

    # Keep the owned row alive in the identity map for the constituent reads.
    row = conversation(db, identity)
    all_photos = db.scalars(
        select(Photo).where(Photo.conversation_id == identity).order_by(Photo.display_order, Photo.id)
    ).all()
    general_photos = [photo_response(photo) for photo in all_photos if photo.marketplace is None]
    message_rows = db.scalars(
        select(Message).where(Message.conversation_id == identity).order_by(Message.created_at, Message.id)
    ).all()
    loaded_messages = [_message_response(msg, identity) for msg in message_rows]
    listing_row, current_revision = hosted_drafts.current_listing_and_revision(db, identity)
    listing_doc = listing_response(
        db,
        identity,
        conv=row,
        photo_count=len(all_photos),
        photos=all_photos,
        revision=current_revision,
        messages=message_rows,
    )
    native_records = MarketplaceListingRepo(db).for_conversation(identity)
    mp_listings = marketplace_delist.listings(db, identity, conv=row, native=native_records)
    native_status = native_marketplaces.status(identity, db, conv=row, records=copy.deepcopy(native_records))
    mp_sales = conversation_new_sales(db, row, mp_listings)
    # The contract parts read exactly as their own routes answer them, so a
    # client can seed those reads from this one.
    publish_at = _scheduled_publish_at(listing_row)
    hold = listing_row.draft_hold_reason if listing_row is not None else None
    job_rows = db.scalars(select(Job).options(defer(Job.listing_snapshot, raiseload=True)).where(
        Job.conversation_id == identity).order_by(Job.created_at.desc()).limit(100)).all()
    loaded_jobs = [job_response(job, row.title) for job in job_rows]
    preloaded_active_jobs = (
        [job for job in job_rows if job.status in ACTIVE_JOB_STATUSES]
        if len(job_rows) < 100
        else None
    )
    payload = {
        'conversation': contract.Conversation.model_validate(
            conversation_response(
                row,
                listing=listing_doc['listing'] if listing_doc['current_revision_id'] else None,
                scheduled_publish_at=publish_at,
                draft_hold_reason=hold,
            )).model_dump(mode='json'),
        'listing': contract.ListingDocument.model_validate(listing_doc).model_dump(mode='json'),
        'photos': [contract.ListingPhoto.model_validate(photo).model_dump(mode='json') for photo in general_photos],
        'messages': loaded_messages,
        'jobs': loaded_jobs,
        'activity': activity_response(
            db,
            identity,
            len(loaded_messages),
            loaded_messages[-1]['id'] if loaded_messages else None,
            active_jobs=preloaded_active_jobs,
            current_revision_id=current_revision.id if current_revision is not None else None,
        ),
        'marketplace_listings': mp_listings,
        'native_marketplaces': native_status,
        'marketplace_sales': mp_sales,
    }
    # The DTO is fully materialized. Encoding and sending it need no transaction.
    db.close()
    return payload


@router.get('/generation-feedback')
def generation_feedback_summary(db=Depends(get_seller_db, scope="function")):
    return generation_feedback.feedback_summary(db)


@router.get('/conversations/{identity}/generation-feedback')
def get_generation_feedback(identity: str, db=Depends(get_seller_db, scope="function")):
    conversation(db, identity)
    return generation_feedback.feedback_for(db, identity)


@router.put('/conversations/{identity}/generation-feedback')
def put_generation_feedback(identity: str, body: generation_feedback.FeedbackInput,
                            db=Depends(get_seller_db, scope="function")):
    conversation(db, identity, lock=True)
    return generation_feedback.save_feedback(db, identity, body)


@router.get('/conversations/{identity}/listing', response_model=contract.ListingDocument, responses=NOT_FOUND)
def get_listing(identity: str, db=Depends(get_seller_db, scope="function")):
    row = conversation(db, identity)
    return listing_response(db, identity, conv=row)


@router.put('/conversations/{identity}/listing', response_model=contract.ListingSaveResult, responses={**NOT_FOUND, **CONFLICT})
def save_listing(identity: str, body: contract.ListingSave, db=Depends(get_seller_db, scope="function")):
    return _save_listing(identity, body, db)


def _save_listing(identity: str, body: contract.ListingSave, db, *, restore: bool = False):
    import copy
    payload = copy.deepcopy(editable_listing(body.listing))
    conv = conversation(db, identity, lock=True)
    assert_idle(db, identity)
    photos = list(db.scalars(
        select(Photo).where(Photo.conversation_id == identity).order_by(Photo.display_order, Photo.id)
    ))
    from anteroom.services.hosted_listing_contract import validate_media
    validate_media(db, identity, payload, photos=photos)
    current, before = hosted_drafts.current_listing_and_revision(db, identity)
    # Inspect the protected pointer as well as the joined revision so a corrupt
    # soft reference cannot be silently replaced as if no listing existed.
    expected = current.current_revision_id if current else ''
    if body.expected_revision_id != (expected or ''):
        raise HTTPException(409, 'This listing changed on another device. Reload before saving again.')
    if current and expected and before is None:
        raise HTTPException(409, 'This listing needs its revision link repaired before editing.')
    from anteroom.services.agent_categories import match_general_category
    from anteroom.services.mercari_form import preserve_smart_pricing_toggle
    from anteroom.services.seller_overrides import prepare_user_listing

    previous = before.listing_json if before else {}
    preserve_smart_pricing_toggle(previous, payload)
    prepare_user_listing(previous, payload)
    from anteroom.services.ebay_listing_promotion import selection
    from anteroom.services.listing_result import ListingProblem

    try:
        selection(payload)
    except ListingProblem as exc:
        raise HTTPException(422, str(exc)) from exc
    match_general_category(db, previous, payload)
    from anteroom.services.listing_persistence import revision_matches, touch_revision
    from anteroom.services.unsent_edits import normalized_listing_hash

    digest = normalized_listing_hash(payload)
    if before is not None and revision_matches(before, payload, digest):
        if not touch_revision(db, identity, before.id):
            raise HTTPException(409, 'This listing changed on another device. Reload before saving again.')
        revision = before
        payload = before.listing_json
    else:
        revision = ListingRepo(db).insert_revision(identity, payload, 'restore' if restore else 'user_form',
            parent_revision_id=before.id if before else None, normalized_hash=digest,
            etsy_eligible=etsy_eligible(payload))
    if current is None:
        current = Listing(conversation_id=identity)
        db.add(current)
    current.current_revision_id = revision.id
    current.validation_status = None
    current.validation_errors = None
    # Scheduled Draft Publishing: an edit unschedules the draft in this same
    # save, so unreviewed changes never publish and nothing still reads scheduled.
    # A no-op save that reused the current revision changed nothing.
    if revision is not before:
        from anteroom.services.draft_scheduling import unschedule_on_edit
        unschedule_on_edit(db, identity)
    title = payload.get('title') or conv.title
    db.execute(update(Conversation).where(Conversation.id == identity).values(
        title=title,
        updated_at=datetime.now(UTC).replace(tzinfo=None)))
    # Compute validation inside this transaction so saving never opens a second
    # transaction (BEGIN + set_config + revision reload + counts) after commit.
    stored = stored_listing_fields(payload)
    if 'title' not in stored:
        stored['title'] = title or ''
    validation = validate_listing(copy.deepcopy(stored), len(photos), require_photos=True,
                                  photo_roles=roles_for_conversation(db, identity, photos))
    revision_id = revision.id
    if revision is not before:
        # A reused revision saved nothing new, so there is nothing to record.
        listing_quality.record_revision(db, before, revision, seller_input=body.listing, restore=restore)
        from anteroom.services import item_events

        item_events.record_revision_event(
            db,
            identity,
            before=before.listing_json if before is not None and isinstance(before.listing_json, dict) else {},
            after=revision.listing_json if isinstance(revision.listing_json, dict) else payload,
            previous_revision_id=before.id if before is not None else None,
            revision_id=revision.id,
            source='restore' if restore else 'user_form',
        )
    db.commit()
    return {'ok': True, 'revision_id': revision_id, 'listing': stored,
            'validation': {'valid': not validation.errors, 'can_send': validation.can_send,
                           'errors': validation.errors, 'warnings': validation.warnings, 'info': []},
            'etsy_eligible': etsy_eligible(stored)}


@router.get('/conversations/{identity}/messages')
def messages(identity: str, db=Depends(get_seller_db, scope="function")):
    conversation(db, identity)
    rows = db.scalars(select(Message).where(Message.conversation_id == identity).order_by(Message.created_at, Message.id)).all()
    return [_message_response(row, identity) for row in rows]


@router.get('/conversations/{identity}/activity')
def activity(identity: str, db=Depends(get_seller_db, scope="function")):
    conversation(db, identity)
    count = db.scalar(select(func.count()).select_from(Message).where(Message.conversation_id == identity))
    last = db.scalar(select(Message.id).where(Message.conversation_id == identity).order_by(Message.created_at.desc()).limit(1))
    return activity_response(db, identity, count, last)


def activity_response(
    db,
    identity,
    count,
    last,
    *,
    active_jobs=None,
    current_revision_id: str | None | _Unset = _UNSET,
):
    # Status only: each job's listing copy can be megabytes, and this polls every second while busy.
    if active_jobs is None:
        active_jobs = db.scalars(
            select(Job)
            .options(defer(Job.listing_snapshot, raiseload=True))
            .where(Job.conversation_id == identity, Job.status.in_(ACTIVE_JOB_STATUSES))
            .order_by(Job.created_at.desc())
        ).all()
    from anteroom.models.background_task import BackgroundTask
    tasks = db.scalars(select(BackgroundTask).where(
        BackgroundTask.conversation_id == identity, BackgroundTask.status.in_(('queued', 'running')))).all()
    labels = [f'{row.kind}: {row.status}' for row in tasks]
    from anteroom.services.native_marketplaces import is_direct_action, step_label

    items = [step_label(str(row.current_step or '')) or row.current_step or row.status for row in active_jobs]
    writing = bool(tasks) or any(not is_direct_action(str(row.current_step or '')) for row in active_jobs)
    revision_id = (
        hosted_drafts.current_fields_revision_id(db, identity)
        if isinstance(current_revision_id, _Unset)
        else current_revision_id
    )
    return {'busy': bool(active_jobs or tasks), 'writing': writing, 'items': items + labels,
            'message_count': count, 'last_message_id': last, 'agents': [],
            'listing_revision_id': revision_id}


class UiInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    theme: Literal['dark', 'light', 'system'] | None = None
    jev_field_review: bool | None = None
    listing_names: Literal['title', 'sku'] | None = None
    settled_shelf_expanded: bool | None = None
    stale_listing_days: int | None = Field(None, ge=15, le=120)
    recent_vendoo_labels: list[str] | None = Field(None, max_length=12)
    remember_labels: Annotated[str, Field(max_length=2000)] | Annotated[list[str], Field(max_length=200)] | None = None
    restore_labels: list[str] | None = Field(None, max_length=500)
    forget_label: str | None = Field(None, max_length=200)
    model_favorites: list[dict] | None = Field(None, max_length=500)
    label_colors: dict[str, Literal["gray", "red", "orange", "yellow", "green", "teal", "blue", "purple", "pink"]] | None = Field(None, max_length=200)


@router.get('/settings/ui')
def ui(db=Depends(get_seller_db, scope="function")):
    return {'ok': True, **user_settings.get_ui_prefs()}


@router.put('/settings/ui')
def save_ui(body: UiInput, db=Depends(get_seller_db, scope="function")):
    from anteroom.routes.settings import UiPrefsConfig, put_ui_prefs
    put_ui_prefs(UiPrefsConfig(**body.model_dump(exclude_unset=True, exclude_none=True)))
    return ui(db)



def job_response(row, listing_title: str | None = None):
    return {
        **{key: getattr(row, key) for key in ('id', 'conversation_id', 'approved_revision_id', 'status',
            'current_step', 'attempt_count', 'last_error', 'created_at', 'updated_at')},
        'listing_title': listing_title or '',
    }


@router.get('/jobs')
def jobs(conversation_id: str | None = None, db=Depends(get_seller_db, scope="function")):
    # The list shows status only; each job's listing copy is tens of kilobytes.
    if conversation_id:
        row = conversation(db, conversation_id)
        rows = db.scalars(select(Job).options(defer(Job.listing_snapshot, raiseload=True)).where(
            Job.conversation_id == conversation_id).order_by(Job.created_at.desc()).limit(100)).all()
        return [job_response(job, row.title) for job in rows]
    rows = db.execute(select(Job, Conversation.title).outerjoin(
        Conversation, (Conversation.id == Job.conversation_id) & (Conversation.user_id == Job.user_id),
    ).options(defer(Job.listing_snapshot, raiseload=True)).order_by(Job.created_at.desc()).limit(100)).all()
    return [job_response(job, title) for job, title in rows]


@router.get('/jobs/queue')
def queue(db=Depends(get_seller_db, scope="function")):
    rows = db.execute(select(Job, Conversation.title).outerjoin(
        Conversation, (Conversation.id == Job.conversation_id) & (Conversation.user_id == Job.user_id),
    ).options(defer(Job.listing_snapshot, raiseload=True)).where(
        Job.status.in_(ACTIVE_JOB_STATUSES)).order_by(Job.created_at)).all()
    return {'work': [], 'jobs': [job_response(job, title) for job, title in rows]}


@router.get('/conversations/{identity}/regenerate-details')
def regenerate_details(identity: str, db=Depends(get_seller_db, scope="function")):
    """The Item Details Regenerate will start from, for the bulk review. Nothing is saved."""
    from anteroom.services.hosted_listing_delete import carried_notes
    row = conversation(db, identity)
    return {'notes': carried_notes(db, identity, row.notes)}


class ResetInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    keep_inputs: bool = False


@router.post('/conversations/{identity}/reset')
def reset_conversation(identity: str, request: Request, body: ResetInput | None = None, db=Depends(get_seller_db, scope="function")):
    """Clear, or with keep_inputs Regenerate's wipe. Never contacts a marketplace."""
    from anteroom.services import hosted_listing_delete
    from anteroom.services.hidden_fields import clear_listing_hidden_fields
    conversation(db, identity, lock=True)
    assert_idle(db, identity)
    try:
        keys = hosted_listing_delete.reset_unsent_draft(db, identity, keep_inputs=bool(body and body.keep_inputs))
    except ValueError as error:
        raise HTTPException(409, str(error)) from None
    db.commit()
    hosted_listing_delete.release(keys, request.headers['authorization'].partition(' ')[2])
    clear_listing_hidden_fields(identity)
    return conversation_response(conversation(db, identity))



def photo_response(row):
    return {'id': row.id, 'conversation_id': row.conversation_id, 'original_filename': row.original_filename,
            'mime_type': row.mime_type, 'size_bytes': row.size_bytes, 'display_order': row.display_order,
            'width': row.width, 'height': row.height, 'created_at': iso(row.created_at) or '', 'edits': row.edits,
            'marketplace': row.marketplace,
            'url': f'/api/conversations/{row.conversation_id}/photos/{row.id}/bytes'
                + (f'?v={row.checksum[:12]}' if row.checksum else '')}


def owned_photo(db, identity, photo_id):
    conversation(db, identity)
    row = db.scalar(select(Photo).where(Photo.conversation_id == identity, Photo.id == photo_id))
    if row is None:
        raise HTTPException(404, 'Photo not found')
    from anteroom.services.hosted_photos import check_key
    check_key(row.stored_filename, db.user_id, identity)
    return row


@router.get('/conversations/{identity}/photos', response_model=list[contract.ListingPhoto], responses=NOT_FOUND)
def photos(identity: str, marketplace: str | None = None, db=Depends(get_seller_db, scope="function")):
    conversation(db, identity)
    statement = select(Photo).where(Photo.conversation_id == identity)
    statement = statement.where(Photo.marketplace == marketplace) if marketplace else statement.where(Photo.marketplace.is_(None))
    return [photo_response(row) for row in db.scalars(statement.order_by(Photo.display_order, Photo.id)).all()]


def _wants_signed_url(request: Request) -> bool:
    from anteroom.services.hosted_photos import SIGNED_URL_CONTENT_TYPE

    accept = request.headers.get('accept', '')
    return any(
        part.split(';', 1)[0].strip().lower() == SIGNED_URL_CONTENT_TYPE
        for part in accept.split(',')
    )


def _signed_url_response(url: str, expires_in: int) -> JSONResponse:
    from anteroom.services.hosted_photos import SIGNED_URL_CONTENT_TYPE

    body = contract.SignedPhotoUrlResponse(url=url, expires_in=expires_in).model_dump(mode='json')
    return JSONResponse(
        body,
        media_type=SIGNED_URL_CONTENT_TYPE,
        headers={'Cache-Control': 'no-store'},
    )


@router.get('/conversations/{identity}/photos/{photo_id}/bytes', responses=contract.SIGNED_PHOTO_RESPONSES)
def photo_bytes(identity: str, photo_id: str, request: Request, v: str = '',
                db=Depends(get_seller_db, scope="function")):
    from anteroom.services.hosted_photos import PhotoObjectMissing, SignedUrlUnavailable, signed_url, storage_call
    row = owned_photo(db, identity, photo_id)
    key, version = row.stored_filename, row.checksum
    # Ownership was verified above. Storage can be slow, so release this read
    # transaction before its network I/O; retain only the checked object key.
    db.rollback()
    token = request.headers['authorization'].partition(' ')[2]
    owner = request.state.seller.user_id
    wants_signed = _wants_signed_url(request)
    if wants_signed:
        try:
            url, expires_in = signed_url(key, token, owner=owner)
            return _signed_url_response(url, expires_in)
        except PhotoObjectMissing:
            raise HTTPException(404, 'Photo not found') from None
        except SignedUrlUnavailable:
            pass
    data = storage_call('GET', key, token, owner=owner)
    # The URL names this version of the photo, so the browser keeps it for this sign-in.
    kept = not wants_signed and bool(v) and v == (version or '')[:12]
    return Response(data, media_type='image/jpeg', headers={'Cache-Control': 'private, max-age=31536000, immutable',
                                                           'Vary': 'Authorization'} if kept else None)


@router.get('/photos/{photo_id}', responses=contract.SIGNED_PHOTO_RESPONSES)
def photo_by_id(photo_id: str, request: Request, v: str = '', db=Depends(get_seller_db, scope="function")):
    row = db.get(Photo, photo_id)
    if row is None:
        raise HTTPException(404, 'Photo not found')
    return photo_bytes(row.conversation_id, photo_id, request, v=v, db=db)


@router.delete('/conversations/{identity}/photos/{photo_id}')
def delete_photo(identity: str, photo_id: str, request: Request, db=Depends(get_seller_db, scope="function")):
    from anteroom.services.hosted_photos import check_key, storage_call
    conversation(db, identity, lock=True)
    assert_idle(db, identity)
    row = owned_photo(db, identity, photo_id)
    from anteroom.services.photo_edits import studio_key
    keys = {row.stored_filename}
    for kept in (row.source_filename, studio_key(row.edits)):
        if kept:
            check_key(kept, db.user_id, identity)
            keys.add(kept)
    from anteroom.services.hosted_listing_contract import remove_photo_selections
    from anteroom.services import item_events
    remove_photo_selections(db, identity, photo_id)
    marketplace = row.marketplace
    original_filename = row.original_filename
    db.delete(row)
    item_events.record_event(
        db,
        identity,
        "photo_removed",
        marketplace=marketplace,
        payload={"photo_id": photo_id, "original_filename": original_filename},
    )
    from anteroom.services.draft_scheduling import unschedule_on_edit
    unschedule_on_edit(db, identity, reason="Photos changed after scheduling; review and reschedule before publishing.")
    db.commit()
    # The durable deletion wins. A temporary Storage outage may leave a private
    # orphan for cleanup; it cannot resurrect the photo or delete another owner.
    for key in keys:
        try:
            storage_call('DELETE', key, request.headers['authorization'].partition(' ')[2])
        except HTTPException:
            continue
    return {'ok': True}


@router.patch('/conversations/{identity}/photos/order')
def order_photos(identity: str, body: list[str], db=Depends(get_seller_db, scope="function")):
    conversation(db, identity, lock=True)
    assert_idle(db, identity)
    if len(body) > 30:
        raise HTTPException(422, 'Too many photos')
    rows = db.scalars(select(Photo).where(Photo.conversation_id == identity, Photo.marketplace.is_(None))).all()
    if len(set(body)) != len(body) or set(body) != {row.id for row in rows}:
        raise HTTPException(422, 'Choose each photo from this listing exactly once')
    positions = {photo_id: index for index, photo_id in enumerate(body)}
    for row in rows:
        row.display_order = positions[row.id]
    from anteroom.services.draft_scheduling import unschedule_on_edit
    unschedule_on_edit(db, identity, reason="Photos changed after scheduling; review and reschedule before publishing.")
    db.commit()
    return {'ok': True}


@router.get('/marketplace-media')
def media_rules():
    from anteroom.services.marketplace_media import rules
    return rules()



@router.get('/photos/{photo_id}/thumb', responses=contract.SIGNED_PHOTO_RESPONSES)
def photo_thumbnail(photo_id: str, request: Request, size: int = Query(192, ge=32, le=512), v: str = '',
                    db=Depends(get_seller_db, scope="function")):
    from anteroom.services.hosted_photos import (
        check_key,
        has_pending_memory_thumbnail,
        thumbnail,
        thumbnail_signed_url,
    )
    # One row: row security limits it to the seller, and the key must sit under their draft.
    row = db.execute(select(Photo.conversation_id, Photo.stored_filename, Photo.checksum)
                     .where(Photo.id == photo_id)).first()
    if row is None:
        raise HTTPException(404, 'Photo not found')
    check_key(row.stored_filename, db.user_id, row.conversation_id)
    key, version = row.stored_filename, row.checksum
    # Release the read transaction before Storage I/O, as photo_bytes does.
    db.rollback()
    token = request.headers['authorization'].partition(' ')[2]
    owner = request.state.seller.user_id
    wants_signed = _wants_signed_url(request)
    if wants_signed and not has_pending_memory_thumbnail(key, version, size):
        signed = thumbnail_signed_url(key, size, token, owner=owner)
        if signed is not None:
            return _signed_url_response(*signed)
    data = thumbnail(key, version, size, token, owner=owner)
    # The URL names this version of the photo, so the browser keeps it for this sign-in.
    kept = not wants_signed and bool(v) and v == (version or '')[:12]
    return Response(data, media_type='image/jpeg', headers={'Cache-Control': 'private, max-age=31536000, immutable',
                                                           'Vary': 'Authorization'} if kept else None)


@router.get('/conversations/{identity}/revisions')
def revisions(identity: str, db=Depends(get_seller_db, scope="function")):
    conversation(db, identity)
    rows = ListingRepo(db).revision_summaries(identity)
    ids = {row.id for row in rows}
    return [{'id': row.id, 'source': row.source, 'created_at': row.created_at,
             'parent_revision_id': row.parent_revision_id if row.parent_revision_id in ids else None,
             'title': row.title if row.title is not None else ''} for row in rows]


def owned_revision(db, identity, revision_id):
    conversation(db, identity)
    row = db.scalar(select(ListingRevision).where(ListingRevision.id == revision_id,
                                                 ListingRevision.conversation_id == identity))
    if row is None:
        raise HTTPException(404, 'Revision not found')
    return row


@router.get('/conversations/{identity}/revisions/{revision_id}')
def get_revision(identity: str, revision_id: str, db=Depends(get_seller_db, scope="function")):
    row = owned_revision(db, identity, revision_id)
    return {'id': row.id, 'listing': stored_listing_fields(row.listing_json)}


class RestoreInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    expected_revision_id: str = Field(max_length=100)


@router.post('/conversations/{identity}/revisions/{revision_id}/restore')
def restore_revision(identity: str, revision_id: str, body: RestoreInput, db=Depends(get_seller_db, scope="function")):
    earlier = get_revision(identity, revision_id, db)
    result = _save_listing(identity, contract.ListingSave(listing=earlier['listing'], expected_revision_id=body.expected_revision_id),
                           db, restore=True)
    return {'ok': True, 'revision_id': result['revision_id']}


@router.delete('/conversations/{identity}', response_model=contract.DeleteConversationResult, responses={**REFUSED, **NOT_FOUND, **CONFLICT})
def delete_conversation(identity: str, request: Request, db=Depends(get_seller_db, scope="function")):
    from anteroom.services import hosted_listing_delete
    conversation(db, identity, lock=True)
    assert_idle(db, identity)
    photos = db.scalar(select(func.count()).select_from(Photo).where(Photo.conversation_id == identity))
    try:
        keys, deleted_jobs = hosted_listing_delete.remove_draft(db, identity)
    except ValueError as error:
        raise HTTPException(409, str(error)) from None
    db.commit()
    hosted_listing_delete.release(keys, request.headers['authorization'].partition(' ')[2])
    return {'ok': True, 'deleted_jobs': deleted_jobs, 'deleted_photos': photos}


@router.post('/conversations/{identity}/discard-blank')
def discard_blank_conversation(identity: str, request: Request, db=Depends(get_seller_db, scope="function")):
    """Delete a new listing the seller left without adding anything; keep it otherwise."""
    from anteroom.services import blank_drafts, hosted_listing_delete
    row = conversation(db, identity, lock=True)
    if not blank_drafts.is_blank(db, row):
        return {'discarded': False}
    try:
        keys, _deleted_jobs = hosted_listing_delete.remove_draft(db, identity)
    except ValueError:
        # Something is running on it, so it is not untouched.
        db.rollback()
        return {'discarded': False}
    db.commit()
    hosted_listing_delete.release(keys, request.headers['authorization'].partition(' ')[2])
    return {'discarded': True}


def _hosted_form_snapshot(db, identity: str, marketplace: str, revision_id: str | None):
    from anteroom.services.native_editor import form_snapshot

    current = db.get(Listing, identity)
    if current and current.current_revision_id and hosted_drafts.current_fields_revision(db, identity) is None:
        raise HTTPException(409, 'This listing needs its revision link repaired before editing.')
    return form_snapshot(db, identity, marketplace, revision_id)


@router.post('/conversations/{conv_id}/native-marketplaces/{marketplace}/form/refresh',
             response_model=contract.FormRefreshResult, responses=contract.FORM_REFRESH_ERRORS)
async def refresh_native_catalog_form(
    conv_id: str,
    marketplace: Literal['poshmark', 'depop', 'mercari', 'ebay', 'etsy'],
    body: contract.FormRefreshInput,
    request: Request,
):
    from anteroom.services.native_editor import build_form, form_snapshot, save_refreshed_form
    from anteroom.services.native_marketplaces import NativeMarketplaceError

    try:
        inputs = await in_seller_session(request, form_snapshot, conv_id, marketplace, body.revision_id)
        with inputs.cached_context():
            form = await build_form(inputs.snapshot, inputs.listing_json, marketplace, refresh=True)
        return await in_seller_session(request, save_refreshed_form, conv_id, marketplace, body.revision_id, form)
    except NativeMarketplaceError as error:
        raise HTTPException(error.status_code, str(error)) from None


@router.get('/conversations/{identity}/native-marketplaces/{marketplace}/form')
async def native_catalog_form(
    identity: str,
    marketplace: Literal['poshmark', 'depop', 'mercari', 'ebay', 'etsy'],
    request: Request,
    revision_id: str | None = None,
):
    from anteroom.services.choice_lists import share
    from anteroom.services.native_editor import build_form
    from anteroom.services.native_marketplaces import NativeMarketplaceError

    # Finish the DB snapshot and release the pooled Postgres connection before
    # awaiting Mercari, eBay or Etsy on the server loop (reusing shared_http).
    try:
        inputs = await in_seller_session(request, _hosted_form_snapshot, identity, marketplace, revision_id)
        with inputs.cached_context():
            form = await build_form(inputs.snapshot, inputs.listing_json, marketplace)
        return share(form)
    except NativeMarketplaceError as error:
        raise HTTPException(error.status_code, str(error)) from None
