"""CrossHair checks for the World Model v2 business days, shifts and hourly buckets.

Property ``WM2-CAL-02`` (issue 265, ADR-0092). Each postcondition states the rule in its own
words. The expected values of the six clock-change days are copied from the hand-built table
in ``fixtures/golden/wm2_chicago_shift_matrix.json``; the tests compare every other day of the
world with the IANA time zone database.

Zero counterexamples is a bounded check, not a proof (ADR-0090).
"""
from __future__ import annotations

from datetime import date

from integration.v2.world_calendar import (
    business_day_bounds,
    business_day_hours,
    data_split_of,
    hour_bucket_micros,
    month_close_at_utc,
    shift_bounds,
    shift_hours,
    shift_kind_of_local_hour,
)

_HOUR = 3_600_000_000
_DST_DAYS = (
    (date(2025, 11, 2), 25, "2025-11-02T05:00:00.000000Z", "2025-11-03T06:00:00.000000Z"),
    (date(2026, 3, 8), 23, "2026-03-08T06:00:00.000000Z", "2026-03-09T05:00:00.000000Z"),
    (date(2026, 11, 1), 25, "2026-11-01T05:00:00.000000Z", "2026-11-02T06:00:00.000000Z"),
    (date(2027, 3, 14), 23, "2027-03-14T06:00:00.000000Z", "2027-03-15T05:00:00.000000Z"),
    (date(2027, 11, 7), 25, "2027-11-07T05:00:00.000000Z", "2027-11-08T06:00:00.000000Z"),
    (date(2028, 3, 12), 23, "2028-03-12T06:00:00.000000Z", "2028-03-13T05:00:00.000000Z"),
)
_DST_NIGHT_SHIFTS = (
    (date(2025, 11, 1), 13, "2025-11-01T23:00:00.000000Z", "2025-11-02T12:00:00.000000Z"),
    (date(2026, 3, 7), 11, "2026-03-08T00:00:00.000000Z", "2026-03-08T11:00:00.000000Z"),
    (date(2026, 10, 31), 13, "2026-10-31T23:00:00.000000Z", "2026-11-01T12:00:00.000000Z"),
    (date(2027, 3, 13), 11, "2027-03-14T00:00:00.000000Z", "2027-03-14T11:00:00.000000Z"),
    (date(2027, 11, 6), 13, "2027-11-06T23:00:00.000000Z", "2027-11-07T12:00:00.000000Z"),
    (date(2028, 3, 11), 11, "2028-03-12T00:00:00.000000Z", "2028-03-12T11:00:00.000000Z"),
)
_SPLITS = (
    ("2025-07", "development"),
    ("2026-08", "development"),
    ("2026-09", "validation"),
    ("2028-03", "validation"),
    ("2028-04", "r25_holdout"),
    ("2028-06", "r25_holdout"),
)
_OUTSIDE = ("2025-06", "2028-07", "2017-08", "2026-13", "2026-6")
_CLOSES = (
    ("2025-07", "2025-08-01T05:00:00.000000Z"),
    ("2025-10", "2025-11-01T05:00:00.000000Z"),
    ("2025-11", "2025-12-01T06:00:00.000000Z"),
    ("2026-02", "2026-03-01T06:00:00.000000Z"),
    ("2026-03", "2026-04-01T05:00:00.000000Z"),
    ("2028-06", "2028-07-01T05:00:00.000000Z"),
)


def _refused(period: str) -> bool:
    try:
        data_split_of(period)
    except ValueError:
        return True
    return False


def prop_shift_changes_at_06_and_18(hour: int) -> str:
    """
    pre: 0 <= hour <= 23
    post: _ == ("DAY" if 6 <= hour <= 17 else "NIGHT")
    """
    return shift_kind_of_local_hour(hour)


def prop_hour_bucket_holds_its_instant(day_start: int, at: int) -> int:
    """
    pre: 0 <= day_start <= at
    post: day_start <= _ <= at < _ + 3600000000
    post: (_ - day_start) % 3600000000 == 0
    """
    return hour_bucket_micros(day_start, at)


def prop_repeated_hour_has_two_buckets_boundary(offset: int) -> bool:
    """
    pre: 0 <= offset <= 3599999999
    post: __return__
    """
    day_start = 5 * _HOUR
    first_pass = hour_bucket_micros(day_start, 6 * _HOUR + offset)
    second_pass = hour_bucket_micros(day_start, 7 * _HOUR + offset)
    return first_pass == 6 * _HOUR and second_pass == 7 * _HOUR


def prop_clock_change_day_boundary(row: int) -> bool:
    """
    pre: 0 <= row <= 5
    post: __return__
    """
    day, hours, start, end = _DST_DAYS[row]
    return business_day_hours(day) == hours and business_day_bounds(day) == (start, end)


def prop_clock_change_night_shift_boundary(row: int) -> bool:
    """
    pre: 0 <= row <= 5
    post: __return__
    """
    start_day, hours, start, end = _DST_NIGHT_SHIFTS[row]
    night = shift_hours(start_day, "NIGHT") == hours and shift_bounds(start_day, "NIGHT") == (start, end)
    return night and shift_hours(start_day, "DAY") == 12


def prop_data_split_boundary(row: int) -> bool:
    """
    pre: 0 <= row <= 5
    post: __return__
    """
    period, split = _SPLITS[row]
    return data_split_of(period) == split


def prop_period_outside_the_world_boundary(row: int) -> bool:
    """
    pre: 0 <= row <= 4
    post: __return__
    """
    return _refused(_OUTSIDE[row])


def prop_month_close_boundary(row: int) -> bool:
    """
    pre: 0 <= row <= 5
    post: __return__
    """
    period, close = _CLOSES[row]
    return month_close_at_utc(period) == close
