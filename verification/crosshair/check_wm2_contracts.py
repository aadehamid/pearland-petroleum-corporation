"""CrossHair checks for the World Model v2 clocks, cutoff rule and hidden prefix rule.

Properties ``WM2-CAL-01`` and ``WM2-SCH-01`` (issue 264, ADR-0092, ADR-0096, ADR-0097).
Each postcondition states the rule in its own words, so CrossHair compares the code with the
rule on every input in the stated domain. The expected Chicago values are copied from the
hand-computed transition table in ``fixtures/golden/wm2_chicago_dst_transitions.json``.

Zero counterexamples is a bounded check, not a proof (ADR-0090).
"""
from __future__ import annotations

from evaluations.v2_r2_prefix_map import hidden_v2_prefix_ok
from integration.v2.clocks import (
    classify_visibility_micros,
    ingest_lag_within_audit_micros,
    parse_chicago,
    parse_utc_z,
    project_chicago,
    visible_at_cutoff_micros,
)

_DELIVERED = 1_781_500_000_000_000
_INGESTED = _DELIVERED + 60_000_000
_FALL_BACK = (
    ("2025-11-02T06:30:00.000000Z", "2025-11-02T01:30:00.000000-05:00", 0),
    ("2025-11-02T07:30:00.000000Z", "2025-11-02T01:30:00.000000-06:00", 1),
    ("2026-11-01T06:30:00.000000Z", "2026-11-01T01:30:00.000000-05:00", 0),
    ("2026-11-01T07:30:00.000000Z", "2026-11-01T01:30:00.000000-06:00", 1),
    ("2027-11-07T06:30:00.000000Z", "2027-11-07T01:30:00.000000-05:00", 0),
    ("2027-11-07T07:30:00.000000Z", "2027-11-07T01:30:00.000000-06:00", 1),
)
_SPRING_FORWARD = (
    ("2026-03-08T07:59:59.999999Z", "2026-03-08T01:59:59.999999-06:00"),
    ("2026-03-08T08:00:00.000000Z", "2026-03-08T03:00:00.000000-05:00"),
    ("2027-03-14T07:59:59.999999Z", "2027-03-14T01:59:59.999999-06:00"),
    ("2027-03-14T08:00:00.000000Z", "2027-03-14T03:00:00.000000-05:00"),
    ("2028-03-12T07:59:59.999999Z", "2028-03-12T01:59:59.999999-06:00"),
    ("2028-03-12T08:00:00.000000Z", "2028-03-12T03:00:00.000000-05:00"),
)
_NOT_IN_FORCE = (
    "2026-03-08T02:30:00.000000-06:00",
    "2026-03-08T02:30:00.000000-05:00",
    "2025-11-02T02:30:00.000000-05:00",
    "2026-07-01T12:00:00.000000-06:00",
    "2026-01-15T12:00:00.000000-05:00",
    "2028-03-12T02:00:00.000000-06:00",
)
_NOT_UTC_Z = (
    "2026-06-15T12:00:00Z",
    "2026-06-15T12:00:00.000000",
    "2026-06-15T12:00:00.000000+00:00",
    "2026-06-15T07:00:00.000000-05:00",
    "2026-06-15 12:00:00.000000Z",
    "2026-06-15T12:00:00.0000000Z",
    "2026-06-15T24:00:00.000000Z",
    "2026-02-30T12:00:00.000000Z",
    "2026-06-15T12:00:00.000000Z\n",
    "2026-06-15T12:00:60.000000Z",
)
_PREFIXES = (
    ("evaluation/hidden/v2/priors/", True),
    ("evaluation/hidden/v2/cache/kimi_v2/", True),
    ("evaluation/hidden/priors/", False),
    ("evaluation/hidden/v2", False),
    ("evaluation/hidden/v2/../priors/", False),
    ("evaluation/hidden/v2x/priors/", False),
    ("cache/kimi_v2/", False),
    ("/evaluation/hidden/v2/priors/", False),
)


def _rejects(parser, text: str) -> bool:
    try:
        parser(text)
    except ValueError:
        return True
    return False


def prop_visible_exactly_when_ingested_by_cutoff(ingested: int, cutoff: int) -> bool:
    """
    post: _ == (ingested <= cutoff)
    """
    return visible_at_cutoff_micros(ingested, cutoff)


def prop_visibility_classes_follow_the_rule(delivered: int, ingested: int, cutoff: int) -> str:
    """
    pre: delivered <= ingested
    post: (_ == "VISIBLE") == (ingested <= cutoff)
    post: (_ == "DELIVERED_NOT_INGESTED") == (delivered <= cutoff < ingested)
    post: (_ == "NOT_DELIVERED") == (cutoff < delivered)
    """
    return classify_visibility_micros(delivered, ingested, cutoff)


def prop_sixty_second_cutoff_boundary(offset: int) -> str:
    """
    pre: -3 <= offset <= 3
    post: _ == ("VISIBLE" if offset >= 0 else "DELIVERED_NOT_INGESTED")
    """
    return classify_visibility_micros(_DELIVERED, _INGESTED, _INGESTED + offset)


def prop_ingest_lag_audit_boundary(lag: int) -> bool:
    """
    post: _ == (0 <= lag <= 60000000)
    """
    return ingest_lag_within_audit_micros(_DELIVERED, _DELIVERED + lag)


def prop_fall_back_fold_boundary(row: int) -> bool:
    """
    pre: 0 <= row <= 5
    post: __return__
    """
    utc, local, fold = _FALL_BACK[row]
    shown = project_chicago(utc)
    return shown.local == local and shown.fold == fold and parse_chicago(local) == (utc, fold)


def prop_spring_forward_boundary(row: int) -> bool:
    """
    pre: 0 <= row <= 5
    post: __return__
    """
    utc, local = _SPRING_FORWARD[row]
    shown = project_chicago(utc)
    return shown.local == local and shown.fold == 0 and parse_chicago(local) == (utc, 0)


def prop_offset_not_in_force_boundary(row: int) -> bool:
    """
    pre: 0 <= row <= 5
    post: __return__
    """
    return _rejects(parse_chicago, _NOT_IN_FORCE[row])


def prop_non_utc_z_rejected_boundary(row: int) -> bool:
    """
    pre: 0 <= row <= 9
    post: __return__
    """
    return _rejects(parse_utc_z, _NOT_UTC_Z[row])


def prop_hidden_v2_prefix_boundary(row: int) -> bool:
    """
    pre: 0 <= row <= 7
    post: __return__
    """
    prefix, expected = _PREFIXES[row]
    return hidden_v2_prefix_ok(prefix) == expected
