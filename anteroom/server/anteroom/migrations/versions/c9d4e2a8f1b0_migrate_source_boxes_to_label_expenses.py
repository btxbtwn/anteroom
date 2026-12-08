"""Migrate bought source boxes into label-linked inventory purchase expenses

Consolidates legacy ``source_boxes`` rows into ``business_expenses`` rows
(``category = 'inventory_purchases'`` with a matching ``label``) and appends
that label to ``conversations.notes.vendooLabels`` for every linked listing.

Per the two-release expand/contract deploy rule (``deploy/fly/README.md``),
this revision migrates the data and clears ``conversations.box_id`` and
``source_boxes`` rows without dropping the schema objects yet. A follow-up
contract revision with ``CONTRACT_AFTER`` drops ``conversations.box_id`` and
``source_boxes`` once this release is live.

Revision ID: c9d4e2a8f1b0
Revises: b8e3f5a1c2d4
Create Date: 2026-12-07 22:05:00.000000
"""
from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
import json
import uuid

from alembic import op
import sqlalchemy as sa


revision = 'c9d4e2a8f1b0'
down_revision = 'b8e3f5a1c2d4'
branch_labels = None
depends_on = None

MAX_LABEL_LENGTH = 100
STORE_NAMES = {
    'raghouse': 'Raghouse',
    'tvf': 'Thrift Vintage Fashion',
    'papercrane': 'PaperCrane',
}


def _store_display(raw: object) -> str:
    text = str(raw or '').strip()
    if not text:
        return ''
    return STORE_NAMES.get(text.casefold(), text)


def _clean_label_part(raw: object) -> str:
    return ' '.join(str(raw or '').replace(',', ' ').split())


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rstrip()


def _parse_date(value: object, fallback: object) -> date:
    for candidate in (value, fallback):
        if isinstance(candidate, datetime):
            return candidate.date()
        if isinstance(candidate, date):
            return candidate
        if isinstance(candidate, str) and candidate.strip():
            text = candidate.strip()
            try:
                return datetime.fromisoformat(text.replace('Z', '+00:00')).date()
            except ValueError:
                try:
                    return date.fromisoformat(text[:10])
                except ValueError:
                    continue
    return datetime.now(UTC).date()


def _round_cents(price: object, shipping: object) -> int:
    total = Decimal(str(price or 0)) + Decimal(str(shipping or 0))
    return int((total * Decimal(100)).to_integral_value(rounding=ROUND_HALF_UP))


def _box_label(
    store: object,
    title: object,
    box_id: str,
    incurred: date,
    used_keys: set[str],
    conv_label_boxes: dict[str, set[str | None]] | None = None,
) -> str:
    def _is_available(candidate: str) -> bool:
        key = candidate.casefold()
        if key in used_keys:
            return False
        if conv_label_boxes:
            owners = conv_label_boxes.get(key)
            if owners and any(owner != box_id for owner in owners):
                return False
        return True

    vendor = _clean_label_part(_store_display(store))
    clean_title = _clean_label_part(title)
    if vendor and clean_title:
        if clean_title.casefold().startswith(vendor.casefold()):
            base = clean_title
        else:
            base = f'{vendor} · {clean_title}'
    else:
        base = vendor or clean_title or f'Box {box_id[:8]}'
    candidate = _truncate(base, MAX_LABEL_LENGTH)
    if _is_available(candidate):
        used_keys.add(candidate.casefold())
        return candidate

    suffix = f' ({incurred.isoformat()})'
    dated = f'{_truncate(base, MAX_LABEL_LENGTH - len(suffix))}{suffix}'
    if _is_available(dated):
        used_keys.add(dated.casefold())
        return dated

    counter = 2
    while True:
        numbered_suffix = f' ({incurred.isoformat()} #{counter})'
        numbered = f'{_truncate(base, MAX_LABEL_LENGTH - len(numbered_suffix))}{numbered_suffix}'
        if _is_available(numbered):
            used_keys.add(numbered.casefold())
            return numbered
        counter += 1


def _box_notes(url: object, pieces: object, unsellable: object) -> str:
    details: list[str] = []
    if pieces is not None:
        details.append(f'{pieces} pieces')
    if unsellable:
        details.append(f'{unsellable} unsellable')
    if isinstance(url, str) and url.strip():
        details.append(url.strip())
    if not details:
        return 'Migrated from bought box.'
    return ('Migrated from bought box · ' + ' · '.join(details))[:4096]


def _extract_labels(raw_notes: str | None) -> list[str]:
    if not raw_notes or not raw_notes.strip():
        return []
    try:
        loaded = json.loads(raw_notes)
    except (TypeError, ValueError):
        return []
    if not isinstance(loaded, dict):
        return []
    existing_raw = loaded.get('vendooLabels')
    if isinstance(existing_raw, str):
        return [part.strip() for part in existing_raw.split(',') if part.strip()]
    if isinstance(existing_raw, list):
        return [str(part).strip() for part in existing_raw if str(part).strip()]
    return []


def _append_label(raw_notes: str | None, label: str) -> str:
    parsed: dict[str, object]
    if not raw_notes or not raw_notes.strip():
        parsed = {}
    else:
        try:
            loaded = json.loads(raw_notes)
            parsed = loaded if isinstance(loaded, dict) else {'sellerNotes': raw_notes.strip()}
        except (TypeError, ValueError):
            parsed = {'sellerNotes': raw_notes.strip()}
    existing = _extract_labels(raw_notes)
    if not any(item.casefold() == label.casefold() for item in existing):
        existing.append(label)
    parsed['vendooLabels'] = ', '.join(existing)
    return json.dumps(parsed)


def _has_seller_role(bind: sa.Connection) -> bool:
    return bind.execute(sa.text("SELECT 1 FROM pg_roles WHERE rolname = 'anteroom_seller'")).first() is not None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table('source_boxes') or not inspector.has_table('business_expenses'):
        return

    if bind.dialect.name == 'postgresql':
        # Serialize with any in-flight legacy POST/PATCH /api/boxes from the
        # previous release (allows concurrent SELECTs), then revoke seller
        # writes on source_boxes before migrating and emptying the table so
        # no unmigrated box can be created during the hosted rollout overlap.
        op.execute('LOCK TABLE public.source_boxes IN EXCLUSIVE MODE')
        if _has_seller_role(bind):
            op.execute('REVOKE INSERT, UPDATE ON public.source_boxes FROM anteroom_seller')

    source_boxes = sa.table(
        'source_boxes',
        sa.column('id', sa.String),
        sa.column('user_id', sa.String),
        sa.column('store', sa.String),
        sa.column('title', sa.String),
        sa.column('url', sa.String),
        sa.column('price', sa.Float),
        sa.column('shipping', sa.Float),
        sa.column('pieces', sa.Integer),
        sa.column('unsellable', sa.Integer),
        sa.column('bought_at', sa.DateTime),
        sa.column('created_at', sa.DateTime),
    )
    business_expenses = sa.table(
        'business_expenses',
        sa.column('id', sa.String),
        sa.column('user_id', sa.String),
        sa.column('revision', sa.Integer),
        sa.column('incurred_date', sa.Date),
        sa.column('amount_cents', sa.BigInteger),
        sa.column('currency', sa.String),
        sa.column('category', sa.String),
        sa.column('vendor', sa.String),
        sa.column('description', sa.String),
        sa.column('notes', sa.Text),
        sa.column('accounting_type', sa.String),
        sa.column('import_source', sa.String),
        sa.column('import_key', sa.String),
        sa.column('label', sa.String),
    )
    conversations = sa.table(
        'conversations',
        sa.column('id', sa.String),
        sa.column('user_id', sa.String),
        sa.column('notes', sa.Text),
        sa.column('box_id', sa.String),
    )

    boxes = bind.execute(
        sa.select(
            source_boxes.c.id,
            source_boxes.c.user_id,
            source_boxes.c.store,
            source_boxes.c.title,
            source_boxes.c.url,
            source_boxes.c.price,
            source_boxes.c.shipping,
            source_boxes.c.pieces,
            source_boxes.c.unsellable,
            source_boxes.c.bought_at,
            source_boxes.c.created_at,
        ).order_by(source_boxes.c.user_id, source_boxes.c.bought_at, source_boxes.c.id)
    ).all()

    if not boxes:
        bind.execute(sa.update(conversations).where(conversations.c.box_id.is_not(None)).values(box_id=None))
        return

    # Pre-seed existing non-box expense labels per seller so migrated boxes
    # never silently merge into an unrelated pre-existing label expense pool.
    used_labels_by_user: dict[str, set[str]] = {}
    existing_box_labels: dict[tuple[str, str], str] = {}
    existing_expense_rows = bind.execute(
        sa.select(
            business_expenses.c.user_id,
            business_expenses.c.import_key,
            business_expenses.c.label,
        ).where(business_expenses.c.label.is_not(None))
    ).all()
    for exp_user_id, exp_import_key, exp_label in existing_expense_rows:
        cleaned = str(exp_label or '').strip()
        if not cleaned:
            continue
        uid = str(exp_user_id)
        used_labels_by_user.setdefault(uid, set()).add(cleaned.casefold())
        if isinstance(exp_import_key, str) and exp_import_key.startswith('box:'):
            existing_box_labels[(uid, exp_import_key)] = cleaned

    # Also track labels already worn by existing conversations per seller so a
    # migrated box never adopts a label worn by unrelated items (which would
    # pull those items into the box's COG pool), while still allowing reuse
    # when only items inside that same box already wear the label.
    conv_label_boxes_by_user: dict[str, dict[str, set[str | None]]] = {}
    box_user_ids = sorted({str(row.user_id) for row in boxes})
    existing_conv_rows = bind.execute(
        sa.select(
            conversations.c.user_id,
            conversations.c.box_id,
            conversations.c.notes,
        ).where(
            conversations.c.user_id.in_(box_user_ids),
            conversations.c.notes.is_not(None),
        )
    ).all()
    for conv_user_id, conv_box_id, conv_notes in existing_conv_rows:
        uid = str(conv_user_id)
        owner_box = str(conv_box_id) if conv_box_id is not None else None
        user_conv_labels = conv_label_boxes_by_user.setdefault(uid, {})
        for existing_label in _extract_labels(conv_notes):
            user_conv_labels.setdefault(existing_label.casefold(), set()).add(owner_box)

    for row in boxes:
        box_id = str(row.id)
        user_id = str(row.user_id)
        used = used_labels_by_user.setdefault(user_id, set())
        user_conv_labels = conv_label_boxes_by_user.get(user_id)
        incurred = _parse_date(row.bought_at, row.created_at)
        import_key = f'box:{box_id}'[:64]
        existing_label = existing_box_labels.get((user_id, import_key))
        label = existing_label or _box_label(
            row.store,
            row.title,
            box_id,
            incurred,
            used,
            user_conv_labels,
        )
        amount_cents = _round_cents(row.price, row.shipping)

        if amount_cents > 0 and existing_label is None:
            exists = bind.execute(
                sa.select(business_expenses.c.id).where(
                    business_expenses.c.user_id == user_id,
                    business_expenses.c.import_key == import_key,
                )
            ).first()
            if exists is None:
                vendor = _store_display(row.store)[:256]
                description = str(row.title or '').strip()[:512]
                bind.execute(
                    sa.insert(business_expenses).values(
                        id=str(uuid.uuid4()),
                        user_id=user_id,
                        revision=1,
                        incurred_date=incurred,
                        amount_cents=amount_cents,
                        currency='USD',
                        category='inventory_purchases',
                        vendor=vendor,
                        description=description,
                        notes=_box_notes(row.url, row.pieces, row.unsellable),
                        accounting_type='inventory_purchase',
                        import_source='manual',
                        import_key=import_key,
                        label=label,
                    )
                )

        linked = bind.execute(
            sa.select(conversations.c.id, conversations.c.notes).where(
                conversations.c.user_id == user_id,
                conversations.c.box_id == box_id,
            )
        ).all()
        for conv_row in linked:
            updated_notes = _append_label(conv_row.notes, label)
            bind.execute(
                sa.update(conversations)
                .where(conversations.c.id == conv_row.id)
                .values(notes=updated_notes, box_id=None)
            )

    # Clear any orphaned box_id pointers and empty source_boxes so no older
    # release still overlapping during deploy double-counts boxes in Cash P&L.
    bind.execute(sa.update(conversations).where(conversations.c.box_id.is_not(None)).values(box_id=None))
    bind.execute(sa.delete(source_boxes))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == 'postgresql':
        inspector = sa.inspect(bind)
        if inspector.has_table('source_boxes') and _has_seller_role(bind):
            op.execute('GRANT INSERT, UPDATE ON public.source_boxes TO anteroom_seller')
