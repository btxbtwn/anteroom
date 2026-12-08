"""Property-based tests for draft_scheduling and auto_relist cadence slot allocation across IANA DST transitions."""
from __future__ import annotations

from collections import Counter
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from hypothesis import given, settings
from hypothesis import strategies as st

from anteroom.services import auto_relist, draft_scheduling

_SETTINGS = settings(derandomize=True, database=None, max_examples=120, deadline=None)

# IANA zones covering US/EU/Southern-Hemisphere DST transitions, half-hour offsets, and UTC.
_TIMEZONES = (
    "UTC",
    "America/New_York",
    "America/Chicago",
    "America/Los_Angeles",
    "America/Phoenix",
    "Europe/London",
    "Europe/Berlin",
    "Australia/Sydney",
    "Australia/Lord_Howe",
    "Asia/Kolkata",
)

# Anchor dates bracketing 2026 DST spring-forward and fall-back transitions across hemispheres.
_DST_ANCHOR_DATES = (
    date(2026, 3, 7),   # day before US spring-forward (2026-03-08)
    date(2026, 3, 8),   # US spring-forward
    date(2026, 3, 29),  # EU spring-forward
    date(2026, 4, 5),   # Australia fall-back
    date(2026, 10, 4),  # Australia spring-forward
    date(2026, 10, 25), # EU fall-back
    date(2026, 10, 31), # day before US fall-back (2026-11-01)
    date(2026, 11, 1),  # US fall-back
)


def _hhmm(minutes: int) -> str:
    h, m = divmod(minutes, 60)
    return f"{h:02d}:{m:02d}"


@st.composite
def _window_st(draw):
    start_min = draw(st.integers(min_value=0, max_value=23 * 60 + 50))
    end_min = draw(st.integers(min_value=start_min, max_value=23 * 60 + 59))
    return _hhmm(start_min), _hhmm(end_min)


@st.composite
def _weekdays_st(draw):
    days = draw(st.sets(st.integers(min_value=0, max_value=6), min_size=1, max_size=7))
    return tuple(sorted(days))


@st.composite
def _moment_st(draw):
    anchor = draw(st.sampled_from(_DST_ANCHOR_DATES))
    offset_hours = draw(st.integers(min_value=0, max_value=47))
    offset_minutes = draw(st.integers(min_value=0, max_value=59))
    return datetime(anchor.year, anchor.month, anchor.day, 0, 0) + timedelta(
        hours=offset_hours, minutes=offset_minutes
    )


@_SETTINGS
@given(
    tz_name=st.sampled_from(_TIMEZONES),
    window=_window_st(),
    weekdays=_weekdays_st(),
    daily_limit=st.integers(min_value=1, max_value=draft_scheduling.MAX_BULK_SCHEDULE),
    count=st.integers(min_value=1, max_value=35),
    moment=_moment_st(),
    start_next_day=st.booleans(),
    published_today=st.integers(min_value=0, max_value=10),
)
def test_draft_cadence_slot_allocation_invariants(
    tz_name, window, weekdays, daily_limit, count, moment, start_next_day, published_today
):
    window_start, window_end = window
    cfg = draft_scheduling._CadenceConfig(
        daily_limit=daily_limit,
        window_start=window_start,
        window_end=window_end,
        weekdays=weekdays,
        timezone=tz_name,
        start_next_day=start_next_day,
        configured=True,
    )
    slots = draft_scheduling._allocate_slots(
        cfg,
        count=count,
        moment=moment,
        occupied_by_day={},
        published_today=published_today,
    )
    assert len(slots) == count
    tz = ZoneInfo(tz_name)
    today_local = draft_scheduling._local_date(moment, tz)

    # Every allocated slot must be strictly in the future, naive UTC, and monotonic.
    for slot in slots:
        assert slot.tzinfo is None
        assert slot > moment
    assert slots == sorted(slots)

    # Local weekday and daily cap invariants (respecting daily_limit <= 100 and published_today).
    per_local_day: Counter[date] = Counter()
    for slot in slots:
        local_day = slot.replace(tzinfo=UTC).astimezone(tz).date()
        assert local_day.weekday() in weekdays
        if start_next_day:
            assert local_day > today_local
        else:
            assert local_day >= today_local
        per_local_day[local_day] += 1

    for local_day, used in per_local_day.items():
        extra = published_today if local_day == today_local else 0
        assert used + extra <= daily_limit
        assert used <= draft_scheduling.MAX_BULK_SCHEDULE


@_SETTINGS
@given(
    tz_name=st.sampled_from(_TIMEZONES),
    window=_window_st(),
    weekdays=_weekdays_st(),
    daily_limit=st.integers(min_value=1, max_value=auto_relist.MAX_DAILY_CAP),
    count=st.integers(min_value=1, max_value=35),
    moment=_moment_st(),
    start_next_day=st.booleans(),
    done_today=st.integers(min_value=0, max_value=10),
)
def test_auto_relist_cadence_slot_allocation_invariants(
    tz_name, window, weekdays, daily_limit, count, moment, start_next_day, done_today
):
    window_start, window_end = window
    cfg = auto_relist._RelistCadenceConfig(
        enabled=True,
        window_start=window_start,
        window_end=window_end,
        weekdays=weekdays,
        timezone=tz_name,
        start_next_day=start_next_day,
        configured=True,
    )
    slots = auto_relist._allocate_relist_slots(
        cfg,
        daily_limit=daily_limit,
        count=count,
        moment=moment,
        occupied_by_day={},
        done_today=done_today,
    )
    assert len(slots) == count
    tz = ZoneInfo(tz_name)
    today_local = auto_relist._local_date(moment, tz)

    for slot in slots:
        assert slot.tzinfo is None
        assert slot > moment
    assert slots == sorted(slots)

    per_local_day: Counter[date] = Counter()
    for slot in slots:
        local_day = slot.replace(tzinfo=UTC).astimezone(tz).date()
        assert local_day.weekday() in weekdays
        if start_next_day:
            assert local_day > today_local
        else:
            assert local_day >= today_local
        per_local_day[local_day] += 1

    for local_day, used in per_local_day.items():
        extra = done_today if local_day == today_local else 0
        assert used + extra <= daily_limit
        assert used <= auto_relist.MAX_DAILY_CAP


@_SETTINGS
@given(
    tz_name=st.sampled_from(("America/New_York", "Europe/Berlin", "Australia/Sydney")),
    dst_day=st.sampled_from((date(2026, 3, 8), date(2026, 11, 1), date(2026, 3, 29), date(2026, 10, 25))),
    daily_limit=st.integers(min_value=1, max_value=24),
)
def test_day_slots_over_dst_gap_and_fold_window_produces_valid_utc_slots(tz_name, dst_day, daily_limit):
    """Window 00:30..04:30 straddles every 01:00-03:00 DST gap and fold without errors or extra slots."""
    tz = ZoneInfo(tz_name)
    draft_slots = draft_scheduling._day_slots(dst_day, daily_limit, "00:30", "04:30", tz)
    relist_slots = auto_relist._day_slots(dst_day, daily_limit, "00:30", "04:30", tz)
    assert len(draft_slots) == daily_limit
    assert relist_slots == draft_slots
    for slot in draft_slots:
        assert slot.tzinfo is None
        # Round-trip into the target timezone stays on dst_day.
        assert slot.replace(tzinfo=UTC).astimezone(tz).date() == dst_day
