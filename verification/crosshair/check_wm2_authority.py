"""CrossHair checks for the World Model v2 authority rules.

Property ``WM2-AUTH-01`` (issue 265, ADR-0093). Each postcondition states the rule in its own
words, so CrossHair compares the code with the rule on every input in the stated domain. The
rules are default deny, DENY over ALLOW, half-open validity, no effect before recording, no
retroactive revocation, session-bound cutoffs, three kinds of authority that never replace
each other, maker-checker, and no write-back to control levels 0 to 2.

Zero counterexamples is a bounded check, not a proof (ADR-0090).
"""
from __future__ import annotations

from integration.v2.authority import (
    access_decision,
    approval_state,
    authority_decision,
    bound_cutoff,
    combine_effects,
    grant_in_force,
    maker_checker_problems,
    ot_write_decision,
    revocation_start,
    session_usable,
)
from integration.v2.clocks import utc_z_to_micros

_ACTION_CLASSES = (
    "READ",
    "REQUEST_ACTION",
    "LOT_DISPATCH",
    "WORK_EXECUTION",
    "HOT_WORK_ON_RELEASED_LOT_SYSTEM",
    "NOT_A_CLASS",
)
_PEOPLE = ("PER-101", "PER-102", "UNRESOLVED")
_AT = "2026-01-15T00:00:00.000000Z"


def _grant(grant_id: str, effect: str, principal_kind: str, principal: str, valid_until) -> dict:
    return {
        "record_kind": "ACCESS_GRANT",
        "grant_id": grant_id,
        "principal": {"kind": principal_kind, "id": principal},
        "action": "READ",
        "resource": "finance",
        "channel": "workspace",
        "effect": effect,
        "recorded_at_utc": "2026-01-01T00:00:00.000000Z",
        "valid_from_utc": "2026-01-02T00:00:00.000000Z",
        "valid_until_utc": valid_until,
        "revocation": None,
    }


def prop_grant_counts_exactly_inside_its_interval(
    recorded: int, start: int, has_end: bool, end: int, is_revoked: bool, revoked: int, cutoff: int
) -> bool:
    """
    post: _ == (recorded <= cutoff and start <= cutoff and (not has_end or cutoff < end) and (not is_revoked or cutoff < revoked))
    """
    return grant_in_force(recorded, start, end if has_end else None, revoked if is_revoked else None, cutoff)


def prop_revocation_is_never_retroactive(recorded: int, effective: int) -> int:
    """
    post: _ >= recorded and _ >= effective
    post: _ == recorded or _ == effective
    """
    return revocation_start(recorded, effective)


def prop_expiry_boundary(offset: int) -> bool:
    """
    pre: -3 <= offset <= 3
    post: _ == (offset < 0)
    """
    return grant_in_force(10, 20, 200, None, 200 + offset)


def prop_backdated_grant_boundary(offset: int) -> bool:
    """
    pre: -3 <= offset <= 3
    post: _ == (offset >= 0)
    """
    return grant_in_force(150, 100, None, None, 150 + offset)


def prop_backdated_revocation_boundary(offset: int) -> bool:
    """
    pre: -3 <= offset <= 3
    post: _ == (offset < 0)
    """
    return grant_in_force(10, 20, None, revocation_start(100, 50), 100 + offset)


def prop_deny_wins_and_default_is_deny(any_allow: bool, any_deny: bool) -> str:
    """
    post: _ == ("ALLOW" if any_allow and not any_deny else "DENY")
    """
    return combine_effects(any_allow, any_deny)


def prop_cutoff_never_later_than_the_session(requested: int, session: int) -> int:
    """
    post: _ <= session and _ <= requested
    post: _ == session or _ == requested
    """
    return bound_cutoff(requested, session)


def prop_session_works_until_it_expires(session_cutoff: int, expires: int, now: int) -> bool:
    """
    post: _ == (now < expires and session_cutoff <= now)
    """
    return session_usable(session_cutoff, expires, now)


def prop_no_authority_replaces_another_boundary(row: int, access: bool, release: bool, permit: bool) -> str:
    """
    pre: 0 <= row <= 5
    post: _ == ("ALLOW" if row <= 4 and access and (release or row not in (2, 4)) and (permit or row not in (3, 4)) else "DENY")
    """
    return authority_decision(_ACTION_CLASSES[row], access, release, permit)


def prop_no_write_below_level_three_boundary(level: int, autonomous: bool, human_approved: bool) -> str:
    """
    pre: -1 <= level <= 5
    post: _ == ("ALLOW" if 3 <= level <= 4 and human_approved and not autonomous else "DENY")
    """
    return ot_write_decision(level, autonomous, human_approved)


def prop_maker_checker_boundary(proposer: int, approver: int, approver_is_human: bool) -> bool:
    """
    pre: 0 <= proposer <= 2 and 0 <= approver <= 2
    post: _ == (approver_is_human and proposer != approver and proposer != 2 and approver != 2)
    """
    return maker_checker_problems(_PEOPLE[proposer], _PEOPLE[approver], approver_is_human) == []


def prop_request_cannot_stay_pending_past_expiry(
    requested: int, waited: int, escalate_after: int, extra: int, decided: bool
) -> str:
    """
    pre: waited >= 0 and escalate_after >= 0 and extra >= 0
    post: (_ == "DECIDED") == decided
    post: decided or (_ == "EXPIRED") == (waited >= escalate_after + extra)
    post: decided or (_ == "PENDING") == (waited < escalate_after and waited < escalate_after + extra)
    """
    return approval_state(requested, requested + waited, escalate_after, escalate_after + extra, decided)


def prop_deny_over_allow_in_any_order_boundary(deny_first: bool, deny_ended: bool, is_contractor: bool) -> str:
    """
    post: _ == ("DENY" if is_contractor and not deny_ended else "ALLOW")
    """
    allow = _grant("AG-1", "ALLOW", "PERSON", "PER-101", None)
    deny = _grant(
        "AG-2", "DENY", "ROLE", "Contractor Reviewer", "2026-01-10T00:00:00.000000Z" if deny_ended else None
    )
    at = utc_z_to_micros(_AT)
    return access_decision(
        [deny, allow] if deny_first else [allow, deny],
        person_id="PER-101",
        role_names=("Contractor Reviewer",) if is_contractor else ("Lead Operator",),
        action="READ",
        resource="finance",
        channel="workspace",
        requested_cutoff=at,
        session_cutoff=at,
        session_expires_at=at + 1,
        server_now=at,
    )
