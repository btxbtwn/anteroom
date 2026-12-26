"""Record Poshmark listing activity and structured automation pause state.

Adds internal freshness timestamps to marketplace_listings and structured
pause fields to promotion_automations. Existing rows are backfilled from
confirmed Anteroom records; rows with no evidence get the migration time as
their tracking baseline so rollout does not alert every old listing at once.

Revision ID: c9a4f2d7e1b6
Revises: b4e7c2a9d1f3
Create Date: 2026-12-18 13:00:00.000000
"""
from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime
import re

from alembic import op
import sqlalchemy as sa


revision = "c9a4f2d7e1b6"
down_revision = "b4e7c2a9d1f3"
branch_labels = None
depends_on = None

LIVE_STATES = ("published", "pending_review")
PAUSE_TEXT_CODES = (
    ("cloud session", "cloud_disconnected"),
    ("check before sharing", "challenge"),
    ("captcha", "challenge"),
    ("verification", "challenge"),
    ("sign in", "signed_out"),
    ("signed out", "signed_out"),
    ("limiting", "rate_limited"),
    ("not confirmed", "unconfirmed"),
)

listings = sa.table(
    "marketplace_listings",
    sa.column("id", sa.String),
    sa.column("conversation_id", sa.String),
    sa.column("marketplace", sa.String),
    sa.column("state", sa.String),
    sa.column("listing_id", sa.String),
    sa.column("listing_url", sa.String),
    sa.column("listed_at", sa.DateTime),
    sa.column("last_shared_at", sa.DateTime),
    sa.column("last_activity_at", sa.DateTime),
)
promotions = sa.table(
    "listing_promotions",
    sa.column("conversation_id", sa.String),
    sa.column("listing_id", sa.String),
    sa.column("marketplace", sa.String),
    sa.column("action", sa.String),
    sa.column("state", sa.String),
    sa.column("sent_at", sa.DateTime),
    sa.column("finished_at", sa.DateTime),
)
jobs = sa.table(
    "jobs",
    sa.column("conversation_id", sa.String),
    sa.column("current_step", sa.String),
    sa.column("status", sa.String),
    sa.column("created_at", sa.DateTime),
    sa.column("updated_at", sa.DateTime),
)
relist_logs = sa.table(
    "marketplace_relist_logs",
    sa.column("conversation_id", sa.String),
    sa.column("marketplace", sa.String),
    sa.column("status", sa.String),
    sa.column("created_at", sa.DateTime),
)
automations = sa.table(
    "promotion_automations",
    sa.column("id", sa.String),
    sa.column("enabled", sa.Boolean),
    sa.column("paused_reason", sa.String),
    sa.column("paused_at", sa.DateTime),
    sa.column("pause_code", sa.String),
    sa.column("created_at", sa.DateTime),
    sa.column("updated_at", sa.DateTime),
)


def _columns(bind, table_name: str) -> set[str]:
    return {column["name"] for column in sa.inspect(bind).get_columns(table_name)}


def _indexes(bind, table_name: str) -> set[str]:
    return {index["name"] for index in sa.inspect(bind).get_indexes(table_name)}


def _dt(value) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, datetime):
        try:
            value = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


def _later(*values: datetime | None) -> datetime | None:
    present = [value for value in values if value is not None]
    return max(present) if present else None


_POSHMARK_LISTING_ID = re.compile(r"/listing/(?:[^/]*-)?([a-fA-F0-9]{24})")


def _listing_key(conversation_id, listing_id, listing_url) -> tuple[str, str] | None:
    if not conversation_id:
        return None
    if listing_id:
        return str(conversation_id), str(listing_id)
    match = _POSHMARK_LISTING_ID.search(str(listing_url or ""))
    if match:
        return str(conversation_id), match.group(1).lower()
    return None


def _backfill_activity(connection, now: datetime) -> None:
    promotion_activity: dict[tuple[str, str], datetime] = {}
    promotion_shared: dict[tuple[str, str], datetime] = {}
    for conversation_id, listing_id, action, sent_at, finished_at in connection.execute(
        sa.select(
            promotions.c.conversation_id,
            promotions.c.listing_id,
            promotions.c.action,
            promotions.c.sent_at,
            promotions.c.finished_at,
        ).where(
            promotions.c.marketplace == "poshmark",
            promotions.c.state == "done",
            promotions.c.conversation_id.isnot(None),
            promotions.c.listing_id.isnot(None),
            promotions.c.listing_id != "__account__",
            promotions.c.action.in_(("share", "offer", "bundle_offer")),
        )
    ):
        when = _later(_dt(sent_at), _dt(finished_at))
        if when is None:
            continue
        key = (str(conversation_id), str(listing_id))
        promotion_activity[key] = _later(promotion_activity.get(key), when) or when
        if action == "share":
            promotion_shared[key] = _later(promotion_shared.get(key), when) or when

    job_activity: dict[str, datetime] = {}
    for conversation_id, updated_at, created_at in connection.execute(
        sa.select(jobs.c.conversation_id, jobs.c.updated_at, jobs.c.created_at).where(
            jobs.c.status == "completed",
            jobs.c.current_step.in_(
                ("native_poshmark_publish", "native_poshmark_list", "native_poshmark_update")
            ),
        )
    ):
        if not conversation_id:
            continue
        when = _later(_dt(updated_at), _dt(created_at))
        if when is not None:
            key = str(conversation_id)
            job_activity[key] = _later(job_activity.get(key), when) or when

    relist_activity: dict[str, datetime] = {}
    for conversation_id, created_at in connection.execute(
        sa.select(relist_logs.c.conversation_id, relist_logs.c.created_at).where(
            relist_logs.c.marketplace == "poshmark",
            relist_logs.c.status == "completed",
        )
    ):
        if conversation_id and (when := _dt(created_at)) is not None:
            key = str(conversation_id)
            relist_activity[key] = _later(relist_activity.get(key), when) or when

    for row_id, conversation_id, listing_id, listing_url, listed_at, last_shared_at, last_activity_at in connection.execute(
        sa.select(
            listings.c.id,
            listings.c.conversation_id,
            listings.c.listing_id,
            listings.c.listing_url,
            listings.c.listed_at,
            listings.c.last_shared_at,
            listings.c.last_activity_at,
        ).where(listings.c.marketplace == "poshmark")
    ):
        key = _listing_key(conversation_id, listing_id, listing_url)
        if last_activity_at is not None and (last_shared_at is not None or key is None):
            continue
        listed = _dt(listed_at)
        evidence = _later(
            promotion_activity.get(key) if key else None,
            job_activity.get(str(conversation_id)) if conversation_id else None,
            relist_activity.get(str(conversation_id)) if conversation_id else None,
        )
        if evidence is not None and listed is not None and listed > evidence:
            evidence = listed
        activity = _later(_dt(last_activity_at), evidence) if evidence is not None else _dt(last_activity_at)
        if activity is None:
            activity = now
        share = _later(_dt(last_shared_at), promotion_shared.get(key) if key else None)
        if share is not None and listed is not None and share < listed:
            share = _dt(last_shared_at)
        values: dict = {}
        if last_activity_at != activity:
            values["last_activity_at"] = activity
        if last_shared_at != share:
            values["last_shared_at"] = share
        if values:
            connection.execute(sa.update(listings).where(listings.c.id == row_id).values(**values))


def _pause_code(reason: str | None) -> str:
    lowered = str(reason or "").lower()
    for text, code in PAUSE_TEXT_CODES:
        if text in lowered:
            return code
    return "paused"


def _backfill_pauses(connection) -> None:
    for row_id, enabled, reason, paused_at, pause_code, created_at, updated_at in connection.execute(
        sa.select(
            automations.c.id,
            automations.c.enabled,
            automations.c.paused_reason,
            automations.c.paused_at,
            automations.c.pause_code,
            automations.c.created_at,
            automations.c.updated_at,
        )
    ):
        values: dict = {}
        if enabled:
            if paused_at is not None:
                values["paused_at"] = None
            if pause_code is not None:
                values["pause_code"] = None
        elif reason:
            stamp = _later(_dt(updated_at), _dt(created_at))
            if paused_at is None and stamp is not None:
                values["paused_at"] = stamp
            if pause_code is None:
                values["pause_code"] = _pause_code(reason)
        else:
            if pause_code != "seller":
                values["pause_code"] = "seller"
            if paused_at is not None:
                values["paused_at"] = None
        if values:
            connection.execute(sa.update(automations).where(automations.c.id == row_id).values(**values))


def upgrade() -> None:
    bind = op.get_bind()
    listing_columns = _columns(bind, "marketplace_listings")
    if "last_shared_at" not in listing_columns:
        op.add_column("marketplace_listings", sa.Column("last_shared_at", sa.DateTime(), nullable=True))
    if "last_activity_at" not in listing_columns:
        op.add_column("marketplace_listings", sa.Column("last_activity_at", sa.DateTime(), nullable=True))
    automation_columns = _columns(bind, "promotion_automations")
    if "paused_at" not in automation_columns:
        op.add_column("promotion_automations", sa.Column("paused_at", sa.DateTime(), nullable=True))
    if "pause_code" not in automation_columns:
        op.add_column("promotion_automations", sa.Column("pause_code", sa.String(32), nullable=True))

    listing_index = "ix_marketplace_listings_poshmark_activity"
    activity_index = "ix_promotion_automations_poshmark_share_pause"
    add_listing_index = listing_index not in _indexes(bind, "marketplace_listings")
    add_activity_index = activity_index not in _indexes(bind, "promotion_automations")
    postgres = bind.dialect.name == "postgresql"
    with op.get_context().autocommit_block() if postgres else nullcontext():
        if add_listing_index:
            op.create_index(
                listing_index,
                "marketplace_listings",
                ["user_id", "marketplace", "state", "last_activity_at"],
                postgresql_concurrently=True,
            )
        if add_activity_index:
            predicate = sa.text("marketplace = 'poshmark' AND action = 'share'")
            op.create_index(
                activity_index,
                "promotion_automations",
                ["user_id", "marketplace", "action", "enabled", "paused_at"],
                postgresql_concurrently=True,
                postgresql_where=predicate,
                sqlite_where=predicate,
            )

    now = datetime.now(UTC).replace(tzinfo=None)
    _backfill_activity(bind, now)
    _backfill_pauses(bind)


def downgrade() -> None:
    bind = op.get_bind()
    if "ix_promotion_automations_poshmark_share_pause" in _indexes(bind, "promotion_automations"):
        op.drop_index("ix_promotion_automations_poshmark_share_pause", table_name="promotion_automations")
    if "ix_marketplace_listings_poshmark_activity" in _indexes(bind, "marketplace_listings"):
        op.drop_index("ix_marketplace_listings_poshmark_activity", table_name="marketplace_listings")
    listing_columns = _columns(bind, "marketplace_listings")
    automation_columns = _columns(bind, "promotion_automations")
    with op.batch_alter_table("marketplace_listings") as batch:
        for column in ("last_shared_at", "last_activity_at"):
            if column in listing_columns:
                batch.drop_column(column)
    with op.batch_alter_table("promotion_automations") as batch:
        for column in ("paused_at", "pause_code"):
            if column in automation_columns:
                batch.drop_column(column)
