"""Read and save the seller's explicit email preferences."""
from __future__ import annotations

from typing import Literal, get_args
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import case, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from anteroom.models.automation import DraftScheduleCadence
from anteroom.models.conversation import utcnow
from anteroom.models.ownership import LOCAL_USER_ID
from anteroom.models.seller_email import SellerEmailPreference
from anteroom.services.seller_email_content import EmailAppearance

EmailAlertKind = Literal[
    "item_sold", "still_listed", "expired_session", "relist_gap", "scheduled_waiting", "daily_digest", "weekly_review",
]
EmailAlertMode = Literal["off", "instant", "daily", "weekly"]


class SellerEmailPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    kinds: dict[str, EmailAlertMode] = Field(default_factory=dict)
    format: Literal["html", "plain"] = "html"
    include_sku: bool = False
    include_prices: bool = False
    include_marketplace_status: bool = False
    digest_hour: int = Field(default=8, ge=0, le=23)
    weekly_review_day: int = Field(default=0, ge=0, le=6)

    timezone: str | None = Field(default=None, max_length=64)

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                ZoneInfo(value)
            except (ZoneInfoNotFoundError, ValueError) as exc:
                raise ValueError("Choose an IANA time zone.") from exc
        return value

    @field_validator("kinds")
    @classmethod
    def validate_modes(cls, kinds: dict[str, EmailAlertMode]) -> dict[str, EmailAlertMode]:
        if set(kinds) - set(get_args(EmailAlertKind)):
            raise ValueError("Choose a supported email alert.")
        for kind, mode in kinds.items():
            if kind == "weekly_review":
                if mode not in ("off", "weekly"):
                    raise ValueError("The weekly business review can only be off or weekly.")
            elif mode == "weekly":
                raise ValueError("Only the weekly business review can use a weekly schedule.")
        if kinds.get("daily_digest") == "instant":
            raise ValueError("The daily summary can only be sent as a digest.")
        return kinds

    def appearance(self) -> EmailAppearance:
        return EmailAppearance(self.format, self.include_sku, self.include_prices, self.include_marketplace_status)


def cadence_timezone(db: Session, owner: str) -> str | None:
    return db.scalar(select(DraftScheduleCadence.timezone).where(DraftScheduleCadence.user_id == owner))


def read_preferences(db: Session) -> SellerEmailPreferences:
    row = db.get(SellerEmailPreference, getattr(db, "user_id", LOCAL_USER_ID))
    return SellerEmailPreferences.model_validate(row, from_attributes=True) if row is not None else SellerEmailPreferences()


def save_preferences(db: Session, preferences: SellerEmailPreferences) -> None:
    owner = getattr(db, "user_id", LOCAL_USER_ID)
    existing = db.get(SellerEmailPreference, owner)
    moment = utcnow()
    active = preferences.enabled and any(mode != "off" for mode in preferences.kinds.values())
    sold_enabled = preferences.enabled and preferences.kinds.get("item_sold", "off") != "off"
    values = {**preferences.model_dump(), "updated_at": moment,
              "next_check_at": moment if active else None, "sales_started_at": moment if sold_enabled else None}
    changes = dict(values)
    if existing is not None and "weekly_review_day" not in preferences.model_fields_set:
        values.pop("weekly_review_day", None)
        changes.pop("weekly_review_day", None)
    if sold_enabled:
        changes["sales_started_at"] = case(
            (SellerEmailPreference.enabled.is_(True), func.coalesce(SellerEmailPreference.sales_started_at, moment)),
            else_=moment,
        )
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    statement = insert(SellerEmailPreference).values(user_id=owner, **values)
    db.execute(statement.on_conflict_do_update(index_elements=[SellerEmailPreference.user_id], set_=changes))
    db.commit()


def verified_address(db: Session) -> str | None:
    if db.get_bind().dialect.name != "postgresql":
        return None
    address = db.scalar(text("SELECT anteroom_private.seller_email_address()"))
    return address if isinstance(address, str) and address else None


def account_can_receive_email(db: Session, owner: str) -> bool:
    return db.get_bind().dialect.name != "postgresql" or bool(db.scalar(
        text("SELECT anteroom_private.account_write_allowed(:owner)"), {"owner": owner},
    ))


def unsubscribe(owner: str) -> None:
    from anteroom.services.hosted_context import for_seller

    with for_seller(owner).session_factory() as db:
        if not account_can_receive_email(db, owner):
            return
        db.execute(
            update(SellerEmailPreference)
            .where(SellerEmailPreference.user_id == owner, SellerEmailPreference.enabled.is_(True))
            .values(enabled=False, next_check_at=None, updated_at=utcnow())
        )
        db.commit()
