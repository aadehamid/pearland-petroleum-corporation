"""The 36-month PPC World Model v2 calendar: business days, shifts and month closes.

Decision: ADR-0092. Property ID: ``WM2-CAL-02``.

The Canonical World runs from ``2025-07-01T05:00:00Z`` (Chicago midnight) through the business
day ``2028-06-30``. A business day starts at ``00:00 America/Chicago`` and lasts 23, 24 or 25
hours. Two shifts start at ``06:00`` and ``18:00`` Chicago time. The day shift always lasts 12
hours. The night shift lasts 11 or 13 hours when the clock changes during it.

Every boundary is a UTC instant, written as a strict UTC ``Z`` string or as whole microseconds
since 1970. Chicago wall time is used only to find a boundary, through
:mod:`integration.v2.clocks`, which carries the United States rule in force since 2007. The
module reads no time-zone database, so the tests can compare it with the IANA database as an
independent source.

Scenario C (``scn-c-harvey-2017``) keeps its real 2017 dates on a separate ``Branch`` and is not
part of the monthly close chain.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Iterable, Iterator, NamedTuple

from integration.v2.clocks import (
    micros_to_utc_z,
    parse_chicago,
    project_chicago,
    utc_z_to_micros,
)

HOUR_MICROS = 3_600_000_000

WORLD_FIRST_BUSINESS_DAY = date(2025, 7, 1)
WORLD_LAST_BUSINESS_DAY = date(2028, 6, 30)
WORLD_OPEN_UTC = "2025-07-01T05:00:00.000000Z"
# The world ends when its last business day ends. The instant itself is outside the world.
WORLD_END_UTC = "2028-07-01T05:00:00.000000Z"
NOW_CHECKPOINT_UTC = "2028-04-01T05:00:00.000000Z"
WORLD_BUSINESS_DAY_COUNT = 1096
WORLD_MONTH_COUNT = 36

CANONICAL_BRANCH_ID = "canonical"
HARVEY_BRANCH_ID = "scn-c-harvey-2017"
HARVEY_FIRST_DAY = date(2017, 8, 24)
HARVEY_LAST_DAY = date(2017, 8, 31)

DAY_SHIFT = "DAY"
NIGHT_SHIFT = "NIGHT"
SHIFT_KINDS: tuple[str, ...] = (DAY_SHIFT, NIGHT_SHIFT)
DAY_SHIFT_START_HOUR = 6
NIGHT_SHIFT_START_HOUR = 18

# First and last month of each data split (ADR-0092 and specification 257, section 2).
DATA_SPLITS: tuple[tuple[str, str, str], ...] = (
    ("development", "2025-07", "2026-08"),
    ("validation", "2026-09", "2028-03"),
    ("r25_holdout", "2028-04", "2028-06"),
)

# Business days on which America/Chicago changes its clock, with the length of the day.
DST_BUSINESS_DAYS: tuple[tuple[date, int], ...] = (
    (date(2025, 11, 2), 25),
    (date(2026, 3, 8), 23),
    (date(2026, 11, 1), 25),
    (date(2027, 3, 14), 23),
    (date(2027, 11, 7), 25),
    (date(2028, 3, 12), 23),
)


class Shift(NamedTuple):
    """One shift. A night shift is named by the business day on which it starts."""

    start_day: date
    kind: str


def _require_day(day: date) -> None:
    if type(day) is not date:
        raise ValueError("Expected a datetime.date")


# The Chicago rule of integration.v2.clocks covers the years 2007 to 9998. A business day or
# a shift needs the start of the next day too, so the last day that has both ends is one
# day before the end of that range.
FIRST_BUSINESS_DAY_SUPPORTED = date(2007, 1, 1)
LAST_BUSINESS_DAY_SUPPORTED = date(9998, 12, 30)


def _require_business_day(day: date) -> None:
    _require_day(day)
    if not FIRST_BUSINESS_DAY_SUPPORTED <= day <= LAST_BUSINESS_DAY_SUPPORTED:
        raise ValueError(
            f"Business days are supported from {FIRST_BUSINESS_DAY_SUPPORTED.isoformat()} "
            f"to {LAST_BUSINESS_DAY_SUPPORTED.isoformat()}"
        )


def chicago_wall_hour_to_micros(day: date, hour: int) -> int:
    """Return the UTC instant of ``hour``:00 Chicago time on ``day``, in microseconds.

    Only the hours that start a business day or a shift are accepted (0, 6 and 18). The clock
    changes at 02:00, so each of these wall times exists exactly once on every day.
    """
    _require_day(day)
    # False equals 0 in Python. A boolean is no hour.
    if type(hour) is not int or hour not in (0, DAY_SHIFT_START_HOUR, NIGHT_SHIFT_START_HOUR):
        raise ValueError("Only the hours 0, 6 and 18 start a business day or a shift")
    wall = f"{day.isoformat()}T{hour:02d}:00:00.000000"
    found: list[str] = []
    for offset in ("-05:00", "-06:00"):
        try:
            utc_z, _fold = parse_chicago(wall + offset)
        except ValueError:
            continue
        found.append(utc_z)
    if len(found) != 1:
        raise ValueError("The wall time does not name exactly one instant")
    return utc_z_to_micros(found[0])


def business_day_bounds_micros(day: date) -> tuple[int, int]:
    """Return ``[start, end)`` of the business day in UTC microseconds."""
    _require_business_day(day)
    return chicago_wall_hour_to_micros(day, 0), chicago_wall_hour_to_micros(day + timedelta(days=1), 0)


def business_day_bounds(day: date) -> tuple[str, str]:
    """Return ``[start, end)`` of the business day as UTC ``Z`` strings."""
    start, end = business_day_bounds_micros(day)
    return micros_to_utc_z(start), micros_to_utc_z(end)


def business_day_hours(day: date) -> int:
    """Return 23, 24 or 25: the length of the business day in hours."""
    start, end = business_day_bounds_micros(day)
    return (end - start) // HOUR_MICROS


def business_day_of(ts_utc: str) -> date:
    """Return the business day that contains the UTC instant.

    An instant whose business day is outside the supported range raises ``ValueError``, so
    every day this returns has bounds.
    """
    day = date.fromisoformat(project_chicago(ts_utc).local[:10])
    _require_business_day(day)
    return day


def shift_kind_of_local_hour(hour: int) -> str:
    """Return the kind of shift on duty during a Chicago wall-clock hour (0 to 23)."""
    if type(hour) is not int or not 0 <= hour <= 23:
        raise ValueError("Expected a wall-clock hour from 0 to 23")
    return DAY_SHIFT if DAY_SHIFT_START_HOUR <= hour < NIGHT_SHIFT_START_HOUR else NIGHT_SHIFT


def shift_bounds_micros(start_day: date, kind: str) -> tuple[int, int]:
    """Return ``[start, end)`` of a shift in UTC microseconds."""
    _require_business_day(start_day)
    if kind == DAY_SHIFT:
        return (
            chicago_wall_hour_to_micros(start_day, DAY_SHIFT_START_HOUR),
            chicago_wall_hour_to_micros(start_day, NIGHT_SHIFT_START_HOUR),
        )
    if kind == NIGHT_SHIFT:
        return (
            chicago_wall_hour_to_micros(start_day, NIGHT_SHIFT_START_HOUR),
            chicago_wall_hour_to_micros(start_day + timedelta(days=1), DAY_SHIFT_START_HOUR),
        )
    raise ValueError("Shift kind must be DAY or NIGHT")


def shift_bounds(start_day: date, kind: str) -> tuple[str, str]:
    """Return ``[start, end)`` of a shift as UTC ``Z`` strings."""
    start, end = shift_bounds_micros(start_day, kind)
    return micros_to_utc_z(start), micros_to_utc_z(end)


def shift_hours(start_day: date, kind: str) -> int:
    """Return 11, 12 or 13: the length of the shift in hours."""
    start, end = shift_bounds_micros(start_day, kind)
    return (end - start) // HOUR_MICROS


def shift_of(ts_utc: str) -> Shift:
    """Return the shift on duty at the UTC instant.

    An instant whose shift starts on a day outside the supported range raises ``ValueError``,
    so every shift this returns has bounds.
    """
    local = project_chicago(ts_utc).local
    day = date.fromisoformat(local[:10])
    hour = int(local[11:13])
    if shift_kind_of_local_hour(hour) == NIGHT_SHIFT and hour < NIGHT_SHIFT_START_HOUR:
        # Before 06:00 the night shift that started on the previous day is still on duty.
        day -= timedelta(days=1)
    _require_business_day(day)
    return Shift(day, shift_kind_of_local_hour(hour))


def world_business_days() -> Iterator[date]:
    """Yield every business day of the Canonical World in order."""
    day = WORLD_FIRST_BUSINESS_DAY
    while day <= WORLD_LAST_BUSINESS_DAY:
        yield day
        day += timedelta(days=1)


def in_world(ts_utc: str) -> bool:
    """True when the instant lies in ``[WORLD_OPEN_UTC, WORLD_END_UTC)``."""
    return utc_z_to_micros(WORLD_OPEN_UTC) <= utc_z_to_micros(ts_utc) < utc_z_to_micros(WORLD_END_UTC)


def _period_parts(period: str) -> tuple[int, int]:
    if (
        not isinstance(period, str)
        or len(period) != 7
        or period[4] != "-"
        or not (period[:4] + period[5:]).isascii()
        or not (period[:4] + period[5:]).isdigit()
    ):
        raise ValueError("Expected a period written as YYYY-MM")
    year, month = int(period[:4]), int(period[5:])
    if not 1 <= month <= 12:
        raise ValueError("Expected a month from 01 to 12")
    return year, month


def _next_month(year: int, month: int) -> tuple[int, int]:
    return (year + 1, 1) if month == 12 else (year, month + 1)


def period_of(ts_utc: str) -> str:
    """Return the accounting period ``YYYY-MM`` of the business day that contains the instant."""
    return business_day_of(ts_utc).isoformat()[:7]


def world_periods() -> tuple[str, ...]:
    """Return the 36 accounting periods of the Canonical World in order."""
    periods: list[str] = []
    year, month = WORLD_FIRST_BUSINESS_DAY.year, WORLD_FIRST_BUSINESS_DAY.month
    while (year, month) <= (WORLD_LAST_BUSINESS_DAY.year, WORLD_LAST_BUSINESS_DAY.month):
        periods.append(f"{year:04d}-{month:02d}")
        year, month = _next_month(year, month)
    return tuple(periods)


def month_close_at_utc(period: str) -> str:
    """Return ``close_at_utc`` of a period: the instant its last business day ends.

    The close is a hard cutoff. A record made at or after this instant does not belong to the
    period's first close.
    """
    next_first = date(*_next_month(*_period_parts(period)), 1)
    return micros_to_utc_z(chicago_wall_hour_to_micros(next_first, 0))


def data_split_of(period: str) -> str:
    """Return the data split of a world period: development, validation or r25_holdout."""
    _period_parts(period)
    for name, first, last in DATA_SPLITS:
        if first <= period <= last:
            return name
    raise ValueError("The period is outside the Canonical World")


def in_close_chain(branch_id: str) -> bool:
    """Only the canonical timeline feeds the monthly close chain. Scenario C does not."""
    return branch_id == CANONICAL_BRANCH_ID


def hourly_bucket_starts(day: date) -> tuple[str, ...]:
    """Return the start of every one-hour bucket of the business day: 23, 24 or 25 of them."""
    start, end = business_day_bounds_micros(day)
    return tuple(micros_to_utc_z(at) for at in range(start, end, HOUR_MICROS))


def hour_bucket_micros(day_start: int, at: int) -> int:
    """Return the start of the one-hour bucket that holds ``at``, counted from the day's start.

    Buckets are counted in elapsed time, never in wall-clock hours, so the repeated hour of a
    25-hour day gets two buckets. Both arguments are whole numbers of microseconds. A boolean
    or a fraction is refused.
    """
    if type(day_start) is not int or type(at) is not int:
        raise ValueError("Expected whole numbers of microseconds")
    return day_start + ((at - day_start) // HOUR_MICROS) * HOUR_MICROS


def _require_whole_amount(amount: int) -> None:
    # True adds up as 1 in Python and nan never compares. A rollup adds whole numbers only.
    if type(amount) is not int:
        raise ValueError("A rollup adds whole numbers")


def hourly_rollup(records: Iterable[tuple[str, int]], day: date) -> tuple[tuple[str, int], ...]:
    """Add up ``(ts_utc, amount)`` records of one business day into its one-hour buckets.

    A bucket is one hour of UTC time, named by its start. On a 25-hour day the wall-clock hour
    from 01:00 to 02:00 happens twice, and the two hours stay two buckets. Records outside the
    day are ignored. An amount is a whole number: a boolean or a fraction is refused, inside
    the day or outside it.
    """
    start, end = business_day_bounds_micros(day)
    totals = {at: 0 for at in range(start, end, HOUR_MICROS)}
    for ts_utc, amount in records:
        _require_whole_amount(amount)
        at = utc_z_to_micros(ts_utc)
        if start <= at < end:
            totals[hour_bucket_micros(start, at)] += amount
    return tuple((micros_to_utc_z(at), totals[at]) for at in sorted(totals))


def business_day_rollup(records: Iterable[tuple[str, int]]) -> dict[str, int]:
    """Add up ``(ts_utc, amount)`` records by business day, keyed ``YYYY-MM-DD``. An amount is a whole number."""
    totals: dict[str, int] = {}
    for ts_utc, amount in records:
        _require_whole_amount(amount)
        key = business_day_of(ts_utc).isoformat()
        totals[key] = totals.get(key, 0) + amount
    return totals
