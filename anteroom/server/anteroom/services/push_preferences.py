"""Read and save the seller's explicit push notification preferences."""
from __future__ import annotations

from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import case, func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from anteroom.models.conversation import utcnow
from anteroom.models.ownership import LOCAL_USER_ID
from anteroom.models.push_notification import SellerPushPreference

PushAlertKind = Literal[
    "item_sold",
    "still_listed",
    "expired_session",
    "relist_gap",
    "failed_job",
    "pending_approval",
    "price_floor_hit",
    "return_review",
    "buyer_offer",
    "buyer_message",
]


class SellerPushPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    kinds: dict[str, bool] = Field(default_factory=dict)

    @field_validator("kinds")
    @classmethod
    def validate_kinds(cls, kinds: dict[str, bool]) -> dict[str, bool]:
        if set(kinds) - set(get_args(PushAlertKind)):
            raise ValueError("Choose a supported push alert.")
        return kinds


def read_preferences(db: Session) -> SellerPushPreferences:
    row = db.get(SellerPushPreference, getattr(db, "user_id", LOCAL_USER_ID))
    return SellerPushPreferences.model_validate(row, from_attributes=True) if row is not None else SellerPushPreferences()


def save_preferences(db: Session, preferences: SellerPushPreferences) -> None:
    owner = getattr(db, "user_id", LOCAL_USER_ID)
    moment = utcnow()
    active = preferences.enabled and any(preferences.kinds.values())
    sold_enabled = preferences.enabled and bool(preferences.kinds.get("item_sold"))
    values = {
        **preferences.model_dump(),
        "updated_at": moment,
        "next_check_at": moment if active else None,
        "sales_started_at": moment if sold_enabled else None,
    }
    changes = dict(values)
    if sold_enabled:
        changes["sales_started_at"] = case(
            (SellerPushPreference.enabled.is_(True),
             func.coalesce(SellerPushPreference.sales_started_at, moment)),
            else_=moment,
        )
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    statement = insert(SellerPushPreference).values(user_id=owner, **values)
    db.execute(statement.on_conflict_do_update(
        index_elements=[SellerPushPreference.user_id], set_=changes,
    ))
    db.commit()


def account_can_receive_push(db: Session, owner: str) -> bool:
    if db.get_bind().dialect.name != "postgresql":
        return True
    from sqlalchemy import text

    return bool(db.scalar(text("SELECT anteroom_private.account_write_allowed(:owner)"), {"owner": owner}))
