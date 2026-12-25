"""UTC clocks, America/Chicago projection and cutoff predicates for PPC World Model v2.

Decisions: ADR-0092 (strict UTC ``Z`` microseconds, ``America/Chicago`` numeric offsets and
``fold == 1``), ADR-0095 and ADR-0097 (seven artifact lifecycle clocks, seven event and query
clocks, ``ingested_at_utc <= cutoff_utc`` visibility with ``delivered_at_utc`` kept for the
60-second lag audit). Property ID: ``WM2-CAL-01``.

Everything here is pure standard-library Python. The Chicago offset comes from the United
States rule in force since 2007 (second Sunday of March, first Sunday of November), so the
module needs no time-zone database. Years before 2007 are rejected.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Mapping, NamedTuple

ARTIFACT_LIFECYCLE_CLOCKS: tuple[str, ...] = (
    "authored_at_utc",
    "effective_from_utc",
    "effective_to_utc",
    "recorded_at_utc",
    "published_at_utc",
    "delivered_at_utc",
    "ingested_at_utc",
)
EVENT_QUERY_CLOCKS: tuple[str, ...] = (
    "effective_at_utc",
    "observed_at_utc",
    "recorded_at_utc",
    "published_at_utc",
    "delivered_at_utc",
    "ingested_at_utc",
    "cutoff_utc",
)
# A record reaches each stage only after the one before it.
PIPELINE_CLOCK_CHAIN: tuple[str, ...] = (
    "recorded_at_utc",
    "published_at_utc",
    "delivered_at_utc",
    "ingested_at_utc",
)

CHICAGO_TIME_ZONE = "America/Chicago"
CHICAGO_RULE_FIRST_YEAR = 2007
INGEST_LAG_AUDIT_MICROS = 60_000_000

VISIBLE = "VISIBLE"
DELIVERED_NOT_INGESTED = "DELIVERED_NOT_INGESTED"
NOT_DELIVERED = "NOT_DELIVERED"

_FIELDS = r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})\.([0-9]{6})"
_UTC_Z_RE = re.compile(_FIELDS + "Z", re.ASCII)
_CHICAGO_RE = re.compile(_FIELDS + r"(-05:00|-06:00)", re.ASCII)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_HOUR = timedelta(hours=1)


class ChicagoTime(NamedTuple):
    """One UTC instant shown on the America/Chicago wall clock."""

    local: str
    utc_offset: str
    fold: int


def _fields_to_utc(match: re.Match[str]) -> datetime:
    year, month, day, hour, minute, second, micro = (int(part) for part in match.groups()[:7])
    return datetime(year, month, day, hour, minute, second, micro, tzinfo=timezone.utc)


def parse_utc_z(ts: str) -> datetime:
    """Accept only ``YYYY-MM-DDTHH:MM:SS.ffffffZ`` and return the aware UTC instant."""
    if not isinstance(ts, str):
        raise ValueError("Expected a UTC Z timestamp string")
    match = _UTC_Z_RE.fullmatch(ts)
    if not match:
        raise ValueError("Expected YYYY-MM-DDTHH:MM:SS.ffffffZ with six fractional digits")
    return _fields_to_utc(match)


def format_utc_z(instant: datetime) -> str:
    """Write an aware UTC datetime as ``YYYY-MM-DDTHH:MM:SS.ffffffZ``."""
    if not isinstance(instant, datetime) or instant.utcoffset() != timedelta(0):
        raise ValueError("Expected an aware UTC datetime")
    return (
        f"{instant.year:04d}-{instant.month:02d}-{instant.day:02d}T"
        f"{instant.hour:02d}:{instant.minute:02d}:{instant.second:02d}.{instant.microsecond:06d}Z"
    )


def utc_z_to_micros(ts: str) -> int:
    """Return whole microseconds since 1970-01-01T00:00:00.000000Z."""
    delta = parse_utc_z(ts) - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


def micros_to_utc_z(micros: int) -> str:
    if type(micros) is not int:
        raise ValueError("Expected integer microseconds")
    try:
        return format_utc_z(_EPOCH + timedelta(microseconds=micros))
    except OverflowError as exc:
        raise ValueError("Timestamp outside the supported range") from exc


def _nth_sunday(year: int, month: int, nth: int) -> int:
    first_weekday = date(year, month, 1).weekday()  # Monday is 0, Sunday is 6
    return 1 + (6 - first_weekday) % 7 + 7 * (nth - 1)


def chicago_dst_window_utc(year: int) -> tuple[datetime, datetime]:
    """Return the UTC instants when daylight time starts and ends in ``year``."""
    if type(year) is not int or year < CHICAGO_RULE_FIRST_YEAR or year > 9998:
        raise ValueError(f"America/Chicago rule is supported for {CHICAGO_RULE_FIRST_YEAR} to 9998")
    # 02:00 CST is 08:00 UTC. 02:00 CDT is 07:00 UTC.
    start = datetime(year, 3, _nth_sunday(year, 3, 2), 8, tzinfo=timezone.utc)
    end = datetime(year, 11, _nth_sunday(year, 11, 1), 7, tzinfo=timezone.utc)
    return start, end


def chicago_utc_offset_hours(instant: datetime) -> int:
    """Return -5 during daylight time and -6 during standard time."""
    if not isinstance(instant, datetime) or instant.utcoffset() != timedelta(0):
        raise ValueError("Expected an aware UTC datetime")
    start, end = chicago_dst_window_utc(instant.year)
    return -5 if start <= instant < end else -6


def project_chicago(ts_utc: str) -> ChicagoTime:
    """Show a UTC Z timestamp on the Chicago wall clock with its numeric offset and fold."""
    instant = parse_utc_z(ts_utc)
    offset_hours = chicago_utc_offset_hours(instant)
    _start, end = chicago_dst_window_utc(instant.year)
    # The hour after daylight time ends repeats the wall-clock hour 01:00 to 02:00.
    fold = 1 if end <= instant < end + _HOUR else 0
    wall = instant + timedelta(hours=offset_hours)
    offset_text = "-05:00" if offset_hours == -5 else "-06:00"
    local = (
        f"{wall.year:04d}-{wall.month:02d}-{wall.day:02d}T"
        f"{wall.hour:02d}:{wall.minute:02d}:{wall.second:02d}.{wall.microsecond:06d}{offset_text}"
    )
    return ChicagoTime(local, offset_text, fold)


def parse_chicago(ts_local: str) -> tuple[str, int]:
    """Read a Chicago wall-clock timestamp and return ``(utc_z, fold)``.

    The numeric offset must be the one in force in America/Chicago at that instant. A wall
    time that the spring change skips, or an offset from the wrong season, is rejected.
    """
    if not isinstance(ts_local, str):
        raise ValueError("Expected an America/Chicago timestamp string")
    match = _CHICAGO_RE.fullmatch(ts_local)
    if not match:
        raise ValueError("Expected YYYY-MM-DDTHH:MM:SS.ffffff with offset -05:00 or -06:00")
    offset_text = match.group(8)
    wall = _fields_to_utc(match)
    try:
        instant = wall + timedelta(hours=5 if offset_text == "-05:00" else 6)
    except OverflowError as exc:
        raise ValueError("Timestamp outside the supported range") from exc
    utc_z = format_utc_z(instant)
    projected = project_chicago(utc_z)
    if projected.utc_offset != offset_text:
        raise ValueError("Offset is not in force in America/Chicago at this instant")
    return utc_z, projected.fold


def visible_at_cutoff_micros(ingested_micros: int, cutoff_micros: int) -> bool:
    """A record is visible when the reader's system ingested it at or before the cutoff."""
    return ingested_micros <= cutoff_micros


def classify_visibility_micros(delivered_micros: int, ingested_micros: int, cutoff_micros: int) -> str:
    """Separate a visible record from one delivered but not yet ingested at the cutoff."""
    if ingested_micros < delivered_micros:
        raise ValueError("ingested_at_utc is earlier than delivered_at_utc")
    if visible_at_cutoff_micros(ingested_micros, cutoff_micros):
        return VISIBLE
    if delivered_micros <= cutoff_micros:
        return DELIVERED_NOT_INGESTED
    return NOT_DELIVERED


def ingest_lag_within_audit_micros(delivered_micros: int, ingested_micros: int) -> bool:
    """True when ingestion follows delivery by no more than 60 seconds."""
    return 0 <= ingested_micros - delivered_micros <= INGEST_LAG_AUDIT_MICROS


def classify_visibility(delivered_at_utc: str | None, ingested_at_utc: str | None, cutoff_utc: str) -> str:
    """String form of :func:`classify_visibility_micros`. ``None`` means the stage has not happened."""
    cutoff = utc_z_to_micros(cutoff_utc)
    if delivered_at_utc is None:
        if ingested_at_utc is not None:
            raise ValueError("ingested_at_utc is set without delivered_at_utc")
        return NOT_DELIVERED
    delivered = utc_z_to_micros(delivered_at_utc)
    if ingested_at_utc is None:
        return DELIVERED_NOT_INGESTED if delivered <= cutoff else NOT_DELIVERED
    return classify_visibility_micros(delivered, utc_z_to_micros(ingested_at_utc), cutoff)


def clock_problems(clocks: Mapping[str, object], allowed: tuple[str, ...]) -> list[str]:
    """Return every clock-name, format and order problem. An empty list means the set is sound."""
    problems: list[str] = []
    micros: dict[str, int] = {}
    for name in sorted(clocks):
        value = clocks[name]
        if name not in allowed:
            problems.append(f"{name}: not one of the allowed clocks")
            continue
        if value is None:
            continue
        try:
            micros[name] = utc_z_to_micros(value)  # type: ignore[arg-type]
        except ValueError as exc:
            problems.append(f"{name}: {exc}")
    previous: str | None = None
    gap: str | None = None
    for name in PIPELINE_CLOCK_CHAIN:
        if name not in allowed:
            continue
        if name not in micros:
            gap = gap or name
            continue
        if gap is not None:
            problems.append(f"{name}: set while {gap} is missing")
        if previous is not None and micros[name] < micros[previous]:
            problems.append(f"{name}: earlier than {previous}")
        previous = name
    start, stop = micros.get("effective_from_utc"), micros.get("effective_to_utc")
    if start is not None and stop is not None and stop <= start:
        problems.append("effective_to_utc: not later than effective_from_utc")
    return problems
