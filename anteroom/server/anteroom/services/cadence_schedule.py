"""Shared daily-cadence window validation, slot allocation, and singleton persistence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from anteroom.models.conversation import new_id

DEFAULT_CADENCE_WINDOW_START = "09:00"
DEFAULT_CADENCE_WINDOW_END = "17:00"
DEFAULT_CADENCE_WEEKDAYS = (0, 1, 2, 3, 4, 5, 6)
MAX_CADENCE_SEARCH_DAYS = 3650


@dataclass(frozen=True)
class CadenceWindowConfig:
    window_start: str
    window_end: str
    weekdays: tuple[int, ...]
    timezone: str
    start_next_day: bool
    configured: bool
    enabled: bool = False
    daily_limit: int = 0


def validate_hhmm(value: str, label: str, err_cls: type[Exception]) -> tuple[str, int]:
    raw = str(value or "").strip()
    parts = raw.split(":")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        raise err_cls(f"{label} must be a 24-hour time like 09:00.")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise err_cls(f"{label} must be between 00:00 and 23:59.")
    return f"{hour:02d}:{minute:02d}", hour * 60 + minute


def validate_weekdays(
    weekdays: list[int] | tuple[int, ...],
    empty_message: str,
    err_cls: type[Exception],
) -> tuple[int, ...]:
    cleaned: set[int] = set()
    for day in weekdays or []:
        if isinstance(day, bool) or not isinstance(day, int) or not (0 <= day <= 6):
            raise err_cls("Active days must be weekdays from Monday (0) through Sunday (6).")
        cleaned.add(day)
    if not cleaned:
        raise err_cls(empty_message)
    return tuple(sorted(cleaned))


def validate_timezone(tz_name: str | None, err_cls: type[Exception]) -> tuple[str, ZoneInfo]:
    name = str(tz_name or "UTC").strip() or "UTC"
    try:
        return name, ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise err_cls(f"Unsupported timezone: {name}") from exc


def resolve_safe_timezone(tz_name: str | None) -> str:
    if not tz_name:
        return "UTC"
    try:
        resolved, _ = validate_timezone(tz_name, ValueError)
        return resolved
    except ValueError:
        return "UTC"


def validate_cadence_window(
    *,
    window_start: str,
    window_end: str,
    weekdays: list[int] | tuple[int, ...],
    timezone: str,
    empty_days_message: str,
    err_cls: type[Exception],
) -> tuple[str, str, tuple[int, ...], str]:
    start_str, start_min = validate_hhmm(window_start, "Window start", err_cls)
    end_str, end_min = validate_hhmm(window_end, "Window end", err_cls)
    if end_min < start_min:
        raise err_cls("Window end time must be at or after the window start time.")
    days = validate_weekdays(weekdays, empty_days_message, err_cls)
    tz_name, _ = validate_timezone(timezone, err_cls)
    return start_str, end_str, days, tz_name


def normalize_cadence_weekdays(raw: Any, default: tuple[int, ...] = DEFAULT_CADENCE_WEEKDAYS) -> tuple[int, ...]:
    days = tuple(sorted({d for d in (raw or []) if isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 6}))
    return days or default


def local_date(naive_utc: datetime, tz: ZoneInfo) -> date:
    return naive_utc.replace(tzinfo=UTC).astimezone(tz).date()


def local_day_bounds_utc(day_local: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    day_start = datetime(day_local.year, day_local.month, day_local.day, 0, 0, tzinfo=tz).astimezone(UTC).replace(tzinfo=None)
    next_day = day_local + timedelta(days=1)
    day_end = datetime(next_day.year, next_day.month, next_day.day, 0, 0, tzinfo=tz).astimezone(UTC).replace(tzinfo=None)
    return day_start, day_end


def day_slots(
    day: date,
    daily_limit: int,
    window_start: str,
    window_end: str,
    tz: ZoneInfo,
    err_cls: type[Exception] = ValueError,
) -> list[datetime]:
    """Return ``daily_limit`` naive-UTC datetimes evenly spaced across ``window_start..window_end`` on ``day``."""
    _, start_min = validate_hhmm(window_start, "Window start", err_cls)
    _, end_min = validate_hhmm(window_end, "Window end", err_cls)
    span = max(0, end_min - start_min)
    offsets = [0] if daily_limit <= 1 else [round(i * span / (daily_limit - 1)) for i in range(daily_limit)]
    slots: list[datetime] = []
    for offset in offsets:
        hour, minute = divmod(start_min + offset, 60)
        local_dt = datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)
        slots.append(local_dt.astimezone(UTC).replace(tzinfo=None))
    return slots


def open_slots_for_day(
    day: date,
    daily_limit: int,
    cfg: CadenceWindowConfig,
    tz: ZoneInfo,
    moment: datetime,
    occupied_times: list[datetime],
    *,
    extra_used: int = 0,
    err_cls: type[Exception] = ValueError,
) -> list[datetime]:
    capacity = max(0, daily_limit - (len(occupied_times) + extra_used))
    if capacity <= 0:
        return []
    future_slots = [slot for slot in day_slots(day, daily_limit, cfg.window_start, cfg.window_end, tz, err_cls) if slot > moment]
    if not future_slots:
        return []
    occupied_minutes = {(t.year, t.month, t.day, t.hour, t.minute) for t in occupied_times}
    non_colliding = [slot for slot in future_slots if (slot.year, slot.month, slot.day, slot.hour, slot.minute) not in occupied_minutes]
    colliding = [slot for slot in future_slots if (slot.year, slot.month, slot.day, slot.hour, slot.minute) in occupied_minutes]
    return sorted((non_colliding + colliding)[:capacity])


def allocate_cadence_slots(
    cfg: CadenceWindowConfig,
    *,
    daily_limit: int,
    count: int,
    moment: datetime,
    occupied_by_day: dict[date, list[datetime]],
    done_today: int,
    err_cls: type[Exception],
    horizon_error: str,
) -> list[datetime]:
    if count <= 0:
        return []
    _, tz = validate_timezone(cfg.timezone, err_cls)
    today_local = local_date(moment, tz)
    cursor = today_local + timedelta(days=1) if cfg.start_next_day else today_local
    allocated: list[datetime] = []
    for _ in range(MAX_CADENCE_SEARCH_DAYS):
        if cursor.weekday() in cfg.weekdays:
            extra_used = done_today if cursor == today_local else 0
            day_open = open_slots_for_day(
                cursor, daily_limit, cfg, tz, moment, occupied_by_day.get(cursor, []), extra_used=extra_used, err_cls=err_cls,
            )
            for slot in day_open:
                allocated.append(slot)
                if len(allocated) >= count:
                    return allocated
        cursor += timedelta(days=1)
    raise err_cls(horizon_error)


def lock_seller_cadence(db: Session, lock_prefix: str) -> None:
    """Serialize cadence reflows per seller until the transaction ends (Postgres only)."""
    bind = db.get_bind()
    if bind is None or bind.dialect.name != "postgresql":
        return
    owner = getattr(db, "user_id", None) or "local"
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:identity, 0))"),
        {"identity": f"{lock_prefix}:{owner}"},
    )


def upsert_cadence_row[RowT](db: Session, model_cls: type[RowT], values: dict[str, Any], moment: datetime) -> RowT:
    row = db.query(model_cls).with_for_update().first()
    if row is None:
        try:
            with db.begin_nested():
                row = model_cls(id=new_id(), created_at=moment, updated_at=moment, **values)  # type: ignore[call-arg]
                db.add(row)
                db.flush()
            return row
        except IntegrityError:
            row = db.query(model_cls).with_for_update().first()
            if row is None:
                raise
    for key, value in values.items():
        setattr(row, key, value)
    row.updated_at = moment  # type: ignore[attr-defined]
    db.flush()
    return row
