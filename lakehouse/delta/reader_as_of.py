#!/usr/bin/env python3
"""INFO-001 §3 Reader-as-of Selection Engine & DATA-001 §2 L1/X1 Release Resolver (WP-3, PO-08).

Enforces strict temporal and authorization non-interference matching `check_package.py` fixtures:
- Parses all ISO-8601 timestamps as timezone-aware UTC datetimes (never lexicographic string compare).
- Eligibility requires ALL of:
  1. Active ALLOW grant (with no matching DENY) for `(reader_role, channel, purpose)` whose
     `recorded_at_utc <= cutoff` and whose validity window covers `cutoff`.
  2. `recorded_at_utc <= cutoff` AND `published_at_utc <= cutoff`.
  3. A `DeliveryReceipt` for `(publication_id, reader_role, channel)` with `published_at <= delivered_at <= cutoff`.
  4. An explicit published `ReleaseEvent` (`PUBLISHED`/`SUPERSEDED`) that has NOT been effectively retracted
     by an authorized, delivered retraction event at or before `cutoff` (`DATA-001 §2` L1/X1; earlier
     cutoffs retain the published release; unmapped releases fail closed).
  5. When `event_time_utc` is supplied, the publication's effective window `[effective_at_utc, effective_end_utc)`
     covers `event_time_utc`.
- Selects by immutable `supersession_ordinal` within `(subject_key, branch_id)` — rejecting cycles,
  forked successors, duplicate ordinals (`NON_UNIQUE`), invalid/overlapping intervals, or inconsistent
  multi-row snapshots rather than guessing by delivery time.
- Evaluates whole-publication eligibility (all rows of a `publication_id`) before reading
  `event_time_utc`, so a gap in a newer eligible publication returns `UNRESOLVED` and never revives
  a stale earlier publication, while multi-row snapshots matching `PPC-INFO-001 §3` resolve cleanly.
- Checks reader grant eligibility before checking subject existence, and returns opaque `UNRESOLVED`
  (never `UNKNOWN`) whenever no eligible publication exists so missing, future, or restricted records
  remain indistinguishable to every reader.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence


def parse_utc_timestamp(ts: str) -> datetime:
    """Reject times that cannot be represented exactly at the reader's microsecond resolution."""
    if not isinstance(ts, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:[.,][0-9]{1,6})?)?"
        r"(?:Z|[+-][0-9]{2}:?[0-5][0-9])", ts.strip()
    ):
        raise ValueError("Expected a timezone-aware timestamp with at most six fractional digits")
    try:
        return datetime.fromisoformat(ts.strip().replace("Z", "+00:00")).astimezone(timezone.utc)
    except OverflowError as exc:
        raise ValueError("Timestamp outside UTC range") from exc


def require_utc(instant: datetime) -> datetime:
    """Return an aware datetime as UTC. Reject a naive, nonexistent or ambiguous local time."""
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    if instant.astimezone(timezone.utc).astimezone(instant.tzinfo).replace(tzinfo=None) != instant.replace(tzinfo=None):
        raise ValueError("nonexistent DST datetime (spring-forward gap) is rejected")
    if instant.fold != 0:
        raise ValueError("ambiguous DST datetime (fold != 0) is rejected")
    if instant.replace(fold=0).utcoffset() != instant.replace(fold=1).utcoffset():
        raise ValueError("ambiguous DST datetime (fall-back overlap) is rejected")
    return instant.astimezone(timezone.utc)


@dataclass(frozen=True)
class AccessGrant:
    role: str
    channel: str
    purpose: str
    valid_from_utc: str
    valid_until_utc: str | None = None
    effect: str = "ALLOW"  # ALLOW | DENY
    recorded_at_utc: str | None = None

    def __post_init__(self) -> None:
        if self.effect not in ("ALLOW", "DENY"):
            raise ValueError(f"AccessGrant.effect must be 'ALLOW' or 'DENY', got {self.effect!r}")


@dataclass(frozen=True)
class DeliveryReceipt:
    publication_id: str
    recipient_role: str
    channel: str
    delivered_at_utc: str


@dataclass(frozen=True)
class ReleaseEvent:
    release_id: str
    status: str  # PUBLISHED | SUPERSEDED | RETRACTED
    published_at_utc: str
    delivered_at_utc: str
    authorized_at_utc: str


@dataclass(frozen=True)
class PublicationRecord:
    publication_id: str
    subject_key: str
    branch_id: str
    release_id: str
    supersession_ordinal: int
    effective_at_utc: str
    recorded_at_utc: str
    published_at_utc: str
    allowed_roles: tuple[str, ...]
    supersedes_publication_id: str | None
    payload: Mapping[str, Any]
    provenance_class: str = "SYNTHETIC"
    effective_end_utc: str | None = None


def _snapshot_signature(p: PublicationRecord) -> tuple[Any, ...]:
    """Return canonical snapshot-level identity metadata that all rows of a publication must share."""
    return (
        p.release_id,
        p.supersession_ordinal,
        p.supersedes_publication_id,
        parse_utc_timestamp(p.recorded_at_utc),
        parse_utc_timestamp(p.published_at_utc),
        tuple(sorted(p.allowed_roles)),
    )


def _validate_supersession_chain(
    grouped: Mapping[str, Sequence[PublicationRecord]],
) -> str | None:
    """Return an error tag if eligible publication snapshots have a cycle, fork, tie, or invalid ordinal."""
    by_id: dict[str, PublicationRecord] = {}
    children_of: dict[str, list[str]] = {}
    for pid, rows in grouped.items():
        first = rows[0]
        if first.supersession_ordinal < 0:
            return "INVALID_ORDINAL"
        sig = _snapshot_signature(first)
        for row in rows[1:]:
            if _snapshot_signature(row) != sig:
                return "INCOMPLETE_PUBLICATION"
        by_id[pid] = first
        if first.supersedes_publication_id is not None:
            children_of.setdefault(first.supersedes_publication_id, []).append(pid)
            if len(children_of[first.supersedes_publication_id]) > 1:
                return "FORKED_SUCCESSOR"

    # Detect cycles via walk
    for pid in by_id:
        seen: set[str] = set()
        cur: str | None = pid
        while cur is not None:
            if cur in seen:
                return "SUPERSESSION_CYCLE"
            seen.add(cur)
            node = by_id.get(cur)
            if node is None:
                break
            cur = node.supersedes_publication_id

    # Reject inverted or equal ordinals along any explicit supersession link between eligible snapshots.
    for pid, first in by_id.items():
        parent_id = first.supersedes_publication_id
        if parent_id is not None and parent_id in by_id:
            if first.supersession_ordinal <= by_id[parent_id].supersession_ordinal:
                return "INVALID_ORDINAL_ORDER"

    # Reject duplicate supersession ordinals across distinct publication IDs (even below the top ordinal).
    seen_ordinals: dict[int, str] = {}
    for pid, first in by_id.items():
        prev_pid = seen_ordinals.get(first.supersession_ordinal)
        if prev_pid is not None and prev_pid != pid:
            return "NON_UNIQUE"
        seen_ordinals[first.supersession_ordinal] = pid
    return None


def _validate_publication_intervals(rows: Sequence[PublicationRecord]) -> str | None:
    """Verify every row has a non-empty half-open interval and no two rows overlap."""
    intervals: list[tuple[datetime, datetime | None]] = []
    for row in rows:
        start = parse_utc_timestamp(row.effective_at_utc)
        end = parse_utc_timestamp(row.effective_end_utc) if row.effective_end_utc is not None else None
        if end is not None and end <= start:
            return "INVALID_INTERVAL"
        intervals.append((start, end))

    intervals.sort(key=lambda iv: (iv[0], iv[1] is None, iv[1] or iv[0]))
    for i in range(1, len(intervals)):
        _prev_start, prev_end = intervals[i - 1]
        cur_start, _cur_end = intervals[i]
        if prev_end is None or cur_start < prev_end:
            return "OVERLAPPING_INTERVAL"
    return None


def grant_allows(
    grants: Sequence[AccessGrant],
    role: str,
    channel: str,
    purpose: str,
    cutoff: datetime,
) -> bool:
    applicable: list[AccessGrant] = []
    for g in grants:
        if g.effect not in ("ALLOW", "DENY"):
            raise ValueError(f"AccessGrant.effect must be 'ALLOW' or 'DENY', got {g.effect!r}")
        if g.role != role or g.channel != channel or g.purpose != purpose:
            continue
        # Missing recording time cannot establish permission or let an ALLOW override an undated DENY.
        if not g.recorded_at_utc:
            if g.effect == "DENY":
                return False
            continue
        rec_at = parse_utc_timestamp(g.recorded_at_utc)
        if rec_at > cutoff:
            continue
        start = parse_utc_timestamp(g.valid_from_utc)
        end = parse_utc_timestamp(g.valid_until_utc) if g.valid_until_utc is not None else None
        if end is not None and end <= start:
            if g.effect == "DENY":
                return False
            continue
        if start <= cutoff and (end is None or cutoff < end):
            applicable.append(g)
    if not applicable:
        return False
    if any(g.effect == "DENY" for g in applicable):
        return False
    return any(g.effect == "ALLOW" for g in applicable)


def _release_is_active_at_cutoff(
    release_id: str,
    release_events: Sequence[ReleaseEvent],
    cutoff: datetime,
) -> bool:
    """Return True iff release_id was published/delivered/authorized by cutoff and NOT retracted by cutoff.

    Fail-closed: an unmapped release (no matching PUBLISHED/SUPERSEDED event by cutoff) returns False.
    Per DATA-001 §2 L1/X1, a retraction takes effect ONLY if the retraction event was published,
    delivered, and authorized at or before cutoff; earlier cutoffs retain the published release.
    """
    matching = [e for e in release_events if e.release_id == release_id]
    if not matching:
        return False

    published_ok = any(
        e.status in ("PUBLISHED", "SUPERSEDED")
        and parse_utc_timestamp(e.published_at_utc) <= cutoff
        and parse_utc_timestamp(e.delivered_at_utc) <= cutoff
        and parse_utc_timestamp(e.authorized_at_utc) <= cutoff
        for e in matching
    )
    if not published_ok:
        return False

    retracted_by_cutoff = any(
        e.status == "RETRACTED"
        and parse_utc_timestamp(e.published_at_utc) <= cutoff
        and parse_utc_timestamp(e.delivered_at_utc) <= cutoff
        and parse_utc_timestamp(e.authorized_at_utc) <= cutoff
        for e in matching
    )
    return not retracted_by_cutoff


def select_reader_as_of(
    *,
    subject_key: str,
    branch_id: str,
    reader_role: str,
    reader_cutoff_utc: str,
    publications: Sequence[PublicationRecord],
    release_events: Sequence[ReleaseEvent],
    receipts: Sequence[DeliveryReceipt],
    grants: Sequence[AccessGrant],
    channel: str = "portal",
    purpose: str = "operations",
    event_time_utc: str | None = None,
) -> dict[str, Any]:
    """Select the single authoritative publication visible to (reader_role, channel, purpose, cutoff)."""
    cutoff = parse_utc_timestamp(reader_cutoff_utc)
    event_dt = parse_utc_timestamp(event_time_utc) if event_time_utc is not None else None
    unresolved = {
        "status": "UNRESOLVED",
        "subject_key": subject_key,
        "branch_id": branch_id,
        "reader_cutoff_utc": reader_cutoff_utc,
        "publication_id": None,
        "payload": None,
    }

    # Check grant eligibility at cutoff FIRST so unauthorized readers never learn existence or chain metadata (PO-08)
    if not grant_allows(grants, reader_role, channel, purpose, cutoff):
        return unresolved

    branch_pubs = [p for p in publications if p.subject_key == subject_key and p.branch_id == branch_id]
    if not branch_pubs:
        return unresolved

    # Group by publication_id so whole-publication eligibility applies across all rows of a snapshot (INFO-001 §3).
    grouped: dict[str, list[PublicationRecord]] = {}
    for p in branch_pubs:
        grouped.setdefault(p.publication_id, []).append(p)

    eligible_groups: dict[str, list[PublicationRecord]] = {}
    for pid, rows in grouped.items():
        all_rows_eligible = True
        for p in rows:
            if reader_role not in p.allowed_roles:
                all_rows_eligible = False
                break
            rec_dt = parse_utc_timestamp(p.recorded_at_utc)
            pub_dt = parse_utc_timestamp(p.published_at_utc)
            if rec_dt > cutoff or pub_dt > cutoff or rec_dt > pub_dt:
                all_rows_eligible = False
                break
            has_receipt = any(
                r.publication_id == p.publication_id
                and r.recipient_role == reader_role
                and r.channel == channel
                and pub_dt <= parse_utc_timestamp(r.delivered_at_utc) <= cutoff
                for r in receipts
            )
            if not has_receipt:
                all_rows_eligible = False
                break
            if not _release_is_active_at_cutoff(p.release_id, release_events, cutoff):
                all_rows_eligible = False
                break
        if all_rows_eligible:
            eligible_groups[pid] = rows

    if not eligible_groups:
        return unresolved

    # Check supersession chain integrity strictly over ELIGIBLE publications so future/ineligible forks never leak (PO-08)
    chain_err = _validate_supersession_chain(eligible_groups)
    if chain_err is not None:
        return {
            "status": "NON_UNIQUE" if chain_err == "NON_UNIQUE" else "REJECTED_CHAIN",
            "reason": chain_err,
            "subject_key": subject_key,
            "branch_id": branch_id,
            "reader_cutoff_utc": reader_cutoff_utc,
            "publication_id": None,
            "payload": None,
        }

    # Select the winning publication BEFORE inspecting event_time_utc so a gap never revives a stale version.
    highest_ordinal = max(rows[0].supersession_ordinal for rows in eligible_groups.values())
    top_pids = [pid for pid, rows in eligible_groups.items() if rows[0].supersession_ordinal == highest_ordinal]
    if len(top_pids) != 1:
        return {
            "status": "NON_UNIQUE",
            "subject_key": subject_key,
            "branch_id": branch_id,
            "reader_cutoff_utc": reader_cutoff_utc,
            "publication_id": None,
            "payload": None,
        }

    winning_rows = eligible_groups[top_pids[0]]
    interval_err = _validate_publication_intervals(winning_rows)
    if interval_err is not None:
        return {
            "status": "NON_UNIQUE" if interval_err == "OVERLAPPING_INTERVAL" else "REJECTED_CHAIN",
            "reason": interval_err,
            "subject_key": subject_key,
            "branch_id": branch_id,
            "reader_cutoff_utc": reader_cutoff_utc,
            "publication_id": None,
            "payload": None,
        }

    if event_dt is not None:
        matching_rows = [
            p
            for p in winning_rows
            if parse_utc_timestamp(p.effective_at_utc) <= event_dt
            and (p.effective_end_utc is None or event_dt < parse_utc_timestamp(p.effective_end_utc))
        ]
        if not matching_rows:
            return unresolved
        if len(matching_rows) != 1:
            return {
                "status": "NON_UNIQUE",
                "reason": "OVERLAPPING_INTERVAL",
                "subject_key": subject_key,
                "branch_id": branch_id,
                "reader_cutoff_utc": reader_cutoff_utc,
                "publication_id": None,
                "payload": None,
            }
        chosen = matching_rows[0]
    else:
        if len(winning_rows) != 1:
            return {
                "status": "NON_UNIQUE",
                "reason": "MULTIPLE_ROWS_WITHOUT_EVENT_TIME",
                "subject_key": subject_key,
                "branch_id": branch_id,
                "reader_cutoff_utc": reader_cutoff_utc,
                "publication_id": None,
                "payload": None,
            }
        chosen = winning_rows[0]

    return {
        "status": "RESOLVED",
        "subject_key": subject_key,
        "branch_id": branch_id,
        "reader_cutoff_utc": reader_cutoff_utc,
        "publication_id": chosen.publication_id,
        "supersession_ordinal": chosen.supersession_ordinal,
        "release_id": chosen.release_id,
        "effective_at_utc": chosen.effective_at_utc,
        "published_at_utc": chosen.published_at_utc,
        "provenance_class": chosen.provenance_class,
        "payload": dict(chosen.payload),
    }
