"""Authority rules of PPC World Model v2. Property ID: ``WM2-AUTH-01``.

Decision: ADR-0093. Three kinds of authority exist, and none stands in for another:

- An **Access Grant** lets a principal read data or request an action. The Access and Grants
  domain owns it.
- A **Release Authorization** clears one lot to leave ``QUALITY_HOLD``. Lab and Quality owns it.
- An **Operational Permit** clears plant or turnaround work (LOTO, MOC, SIMOPS and similar).
  Maintenance and turnaround owns it.

The rules are pure functions. Times are whole microseconds since 1970 in UTC, as
:func:`integration.v2.clocks.utc_z_to_micros` returns them, so two instants compare as
integers and a Chicago clock change cannot reorder them.

Rules, each from the owner's recorded answers on issue 218:

1. Default deny. With no grant in force the answer is ``DENY``.
2. ``DENY`` wins over ``ALLOW``.
3. A validity interval is half-open: ``valid_from <= t < valid_until``.
4. A record counts only when ``recorded_at <= cutoff``. A grant dated back before its own
   recording gives nothing before the recording.
5. A revocation is not retroactive. It starts at the later of its effective time and its own
   recording, so a decision replayed at an earlier cutoff gets the answer it got then.
6. The server binds the cutoff to the session. A request cannot look later than its session.
7. The approver is a human and is another person than the proposer.
8. No write-back reaches control levels 0 to 2. Levels 3 and 4 take a staged proposal that a
   human approved.
"""
from __future__ import annotations

from typing import Any, Collection, Iterable, Mapping, Optional, Sequence

from integration.v2.clocks import utc_z_to_micros

ALLOW = "ALLOW"
DENY = "DENY"
UNRESOLVED = "UNRESOLVED"

ACCESS_GRANT = "ACCESS_GRANT"
RELEASE_AUTHORIZATION = "RELEASE_AUTHORIZATION"
OPERATIONAL_PERMIT = "OPERATIONAL_PERMIT"
AUTHORITY_KINDS: tuple[str, ...] = (ACCESS_GRANT, RELEASE_AUTHORIZATION, OPERATIONAL_PERMIT)

# What each class of action needs. Every action needs an Access Grant.
ACTION_REQUIREMENTS: Mapping[str, frozenset[str]] = {
    "READ": frozenset({ACCESS_GRANT}),
    "REQUEST_ACTION": frozenset({ACCESS_GRANT}),
    "LOT_DISPATCH": frozenset({ACCESS_GRANT, RELEASE_AUTHORIZATION}),
    "WORK_EXECUTION": frozenset({ACCESS_GRANT, OPERATIONAL_PERMIT}),
    "HOT_WORK_ON_RELEASED_LOT_SYSTEM": frozenset(AUTHORITY_KINDS),
}

PENDING = "PENDING"
ESCALATED = "ESCALATED"
EXPIRED = "EXPIRED"
DECIDED = "DECIDED"

PERMIT_IN_FORCE_STATUS = "ISSUED"
ANY = "*"

R22_RECORD_TYPES: tuple[str, ...] = (
    "eligible_principals",
    "read_receipt",
    "relied_on_evidence",
    "authorization_decision",
    "executed_action",
)
R22_SIDE_RECORD_TYPES: tuple[str, ...] = ("dissent", "override")


# ---------------------------------------------------------------------------------------
# Intervals, grants and sessions
# ---------------------------------------------------------------------------------------

def in_half_open(valid_from: int, valid_until: Optional[int], at: int) -> bool:
    """True when ``valid_from <= at < valid_until``. ``None`` means the interval has no end."""
    return valid_from <= at and (valid_until is None or at < valid_until)


def revocation_start(recorded_at: int, effective_at: int) -> int:
    """A revocation starts at the later of its effective time and its own recording."""
    return recorded_at if recorded_at >= effective_at else effective_at


def grant_in_force(
    recorded_at: int,
    valid_from: int,
    valid_until: Optional[int],
    revoked_from: Optional[int],
    cutoff: int,
) -> bool:
    """True when a grant counts at ``cutoff``.

    ``revoked_from`` is the result of :func:`revocation_start`, or ``None`` when the grant was
    never revoked.
    """
    if recorded_at > cutoff:
        return False
    if not in_half_open(valid_from, valid_until, cutoff):
        return False
    return revoked_from is None or cutoff < revoked_from


def combine_effects(any_allow: bool, any_deny: bool) -> str:
    """Default deny, and ``DENY`` wins over ``ALLOW``."""
    if any_deny:
        return DENY
    return ALLOW if any_allow else DENY


def session_usable(session_cutoff: int, session_expires_at: int, server_now: int) -> bool:
    """A session works until it expires, and its cutoff is never later than the server's clock."""
    return server_now < session_expires_at and session_cutoff <= server_now


def bound_cutoff(requested_cutoff: int, session_cutoff: int) -> int:
    """The cutoff a request is answered at: never later than the session's own cutoff."""
    return requested_cutoff if requested_cutoff <= session_cutoff else session_cutoff


def _micros(record: Mapping[str, Any], key: str) -> Optional[int]:
    value = record.get(key)
    return None if value is None else utc_z_to_micros(value)


def _revoked_from(record: Mapping[str, Any]) -> Optional[int]:
    revocation = record.get("revocation")
    if revocation is None:
        return None
    return revocation_start(
        utc_z_to_micros(revocation["recorded_at_utc"]), utc_z_to_micros(revocation["effective_at_utc"])
    )


def record_in_force(record: Mapping[str, Any], cutoff: int) -> bool:
    """:func:`grant_in_force` for a stored record with UTC ``Z`` clocks."""
    return grant_in_force(
        utc_z_to_micros(record["recorded_at_utc"]),
        utc_z_to_micros(record["valid_from_utc"]),
        _micros(record, "valid_until_utc"),
        _revoked_from(record),
        cutoff,
    )


def _matches(pattern: str, value: str) -> bool:
    return pattern == ANY or pattern == value


def grant_matches(
    grant: Mapping[str, Any],
    person_id: str,
    role_names: Collection[str],
    action: str,
    resource: str,
    channel: str,
) -> bool:
    """True when the grant names this principal and this action, resource and channel."""
    principal = grant["principal"]
    named = (
        principal["id"] == person_id
        if principal["kind"] == "PERSON"
        else principal["kind"] == "ROLE" and principal["id"] in role_names
    )
    return (
        named
        and _matches(grant["action"], action)
        and _matches(grant["resource"], resource)
        and _matches(grant["channel"], channel)
    )


def access_decision(
    grants: Iterable[Mapping[str, Any]],
    *,
    person_id: str,
    role_names: Collection[str],
    action: str,
    resource: str,
    channel: str,
    requested_cutoff: int,
    session_cutoff: int,
    session_expires_at: int,
    server_now: int,
) -> str:
    """Answer one access request with ``ALLOW`` or ``DENY``.

    ``person_id`` is the canonical identifier of the requester and ``role_names`` are the roles
    that person holds at the cutoff. A requester whose identity did not resolve is denied.
    Only records of kind ``ACCESS_GRANT`` count. A Release Authorization or an Operational
    Permit in the list gives no access.
    """
    if person_id == UNRESOLVED or not person_id:
        return DENY
    if not session_usable(session_cutoff, session_expires_at, server_now):
        return DENY
    cutoff = bound_cutoff(requested_cutoff, session_cutoff)
    any_allow = False
    any_deny = False
    for grant in grants:
        if grant.get("record_kind") != ACCESS_GRANT:
            continue
        if not grant_matches(grant, person_id, role_names, action, resource, channel):
            continue
        if not record_in_force(grant, cutoff):
            continue
        if grant["effect"] == ALLOW:
            any_allow = True
        else:
            # Any effect other than ALLOW denies, so an unknown effect can never open access.
            any_deny = True
    return combine_effects(any_allow, any_deny)


# ---------------------------------------------------------------------------------------
# Release Authorization and Operational Permit
# ---------------------------------------------------------------------------------------

def lot_release_in_force(
    releases: Iterable[Mapping[str, Any]],
    *,
    lot_id: str,
    at: int,
    issuer_roles: Collection[str],
) -> bool:
    """True when a Release Authorization clears ``lot_id`` at ``at``.

    ``issuer_roles`` are the Lab and Quality roles that may issue one. The function takes no
    assay result: a passing assay clears nothing without the release record. A record of
    another kind in the list clears nothing.
    """
    for release in releases:
        if release.get("record_kind") != RELEASE_AUTHORIZATION:
            continue
        if release["lot_id"] != lot_id or release["issuer_role"] not in issuer_roles:
            continue
        if record_in_force(release, at):
            return True
    return False


def permit_in_force(
    permits: Iterable[Mapping[str, Any]],
    *,
    permit_type: str,
    equipment_tag: str,
    at: int,
    issuer_roles: Collection[str],
) -> bool:
    """True when an issued Operational Permit of this type covers the equipment at ``at``."""
    for permit in permits:
        if permit.get("record_kind") != OPERATIONAL_PERMIT:
            continue
        if permit["status"] != PERMIT_IN_FORCE_STATUS or permit["issuer_role"] not in issuer_roles:
            continue
        if permit["permit_type"] != permit_type or permit["equipment_tag"] != equipment_tag:
            continue
        if record_in_force(permit, at):
            return True
    return False


def authority_decision(action_class: str, access: bool, release: bool, permit: bool) -> str:
    """``ALLOW`` only when every kind of authority the action class needs is present.

    An unknown action class is denied. A kind the class does not need changes nothing, so it
    can never replace a kind that is missing.
    """
    required = ACTION_REQUIREMENTS.get(action_class)
    if required is None:
        return DENY
    held = {ACCESS_GRANT: access, RELEASE_AUTHORIZATION: release, OPERATIONAL_PERMIT: permit}
    return ALLOW if all(held[kind] for kind in required) else DENY


# ---------------------------------------------------------------------------------------
# Maker-checker, control levels and delegation
# ---------------------------------------------------------------------------------------

def maker_checker_problems(proposer_person_id: str, approver_person_id: str, approver_is_human: bool) -> list[str]:
    """Return why this approver may not approve this proposer's action. Empty means it may.

    Both identifiers are canonical ``PER-`` identifiers. One person with two roles, or with
    two native logins, is still one person here.
    """
    found: list[str] = []
    if not proposer_person_id or proposer_person_id == UNRESOLVED:
        found.append("proposer: identity is not resolved")
    if not approver_person_id or approver_person_id == UNRESOLVED:
        found.append("approver: identity is not resolved")
    if approver_is_human is not True:
        found.append("approver: must be a human")
    if not found and proposer_person_id == approver_person_id:
        found.append("approver: the approver is the proposer")
    return found


def ot_write_decision(control_level: int, autonomous: bool, human_approved: bool) -> str:
    """Answer a write-back to a control-system level (0 to 4).

    Levels 0 to 2 take no write-back. Levels 3 and 4 take a staged proposal that a human
    approved. An autonomous write is denied at every level.
    """
    if type(control_level) is not int or not 0 <= control_level <= 4:
        return DENY
    if control_level <= 2 or autonomous:
        return DENY
    return ALLOW if human_approved else DENY


def delegation_in_force(delegation: Mapping[str, Any], *, at: int, delegator_holds_assignment: bool) -> bool:
    """True when the delegation lets the delegate act at ``at``.

    A delegation gives only what its delegator holds, so it stops when the delegator's own
    assignment stops.
    """
    return delegator_holds_assignment and record_in_force(delegation, at)


def acting_for_problems(
    delegations: Sequence[Mapping[str, Any]],
    *,
    acting_for_assignment_id: str,
    delegate_person_id: str,
    policy_id: str,
    at: int,
    delegator_holds_assignment: bool,
) -> list[str]:
    """Return why ``delegate_person_id`` may not act for the assignment under ``policy_id`` at ``at``.

    A delegation covers only the policies it lists, and only the person it names.
    """
    for delegation in delegations:
        if (
            delegation["delegator_assignment_id"] == acting_for_assignment_id
            and delegation["delegate_person_id"] == delegate_person_id
            and policy_id in delegation["policy_ids"]
            and delegation_in_force(delegation, at=at, delegator_holds_assignment=delegator_holds_assignment)
        ):
            return []
    return [f"acting_for_assignment_id: no delegation in force for {acting_for_assignment_id}"]


def approval_state(requested_at: int, now: int, escalate_after: int, expire_after: int, decided: bool) -> str:
    """Return the state of an approval request at ``now``.

    A request that nobody decided escalates after ``escalate_after`` microseconds and expires
    after ``expire_after``. It cannot stay pending past its expiry.
    """
    if escalate_after < 0 or expire_after < escalate_after:
        raise ValueError("Expected 0 <= escalate_after <= expire_after")
    if decided:
        return DECIDED
    waited = now - requested_at
    if waited >= expire_after:
        return EXPIRED
    return ESCALATED if waited >= escalate_after else PENDING


# ---------------------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------------------

def resolve_identity(
    identities: Iterable[Mapping[str, Any]], *, source_system: str, native_handle: str, at: int
) -> str:
    """Return the ``PER-`` identifier a native handle names at ``at``, or ``UNRESOLVED``.

    A handle resolves only when exactly one mapping is in force. A handle nobody mapped, a
    recycled login between its two holders, and a handle two mappings claim at once all give
    ``UNRESOLVED``. Handles compare without regard to letter case, as login names do.
    """
    wanted = native_handle.strip().casefold()
    found: set[str] = set()
    for identity in identities:
        if identity["source_system"] != source_system:
            continue
        if identity["native_handle"].strip().casefold() != wanted:
            continue
        if record_in_force(identity, at):
            found.add(identity["person_id"])
    return next(iter(found)) if len(found) == 1 else UNRESOLVED


# ---------------------------------------------------------------------------------------
# Decision history (R22) and per-role visibility
# ---------------------------------------------------------------------------------------

def relied_evidence(records: Iterable[Mapping[str, Any]]) -> frozenset[str]:
    """Return the evidence revisions the decision relied on.

    Only a ``relied_on_evidence`` record says so. A read receipt, a delivery or an Access
    Grant never does.
    """
    return frozenset(
        record["evidence_revision_id"] for record in records if record["record_type"] == "relied_on_evidence"
    )


def r22_problems(records: Sequence[Mapping[str, Any]]) -> list[str]:
    """Check the dated records of one decision. An empty list means the history is sound."""
    found: list[str] = []
    decisions = {record["decision_id"] for record in records}
    if len(decisions) != 1:
        return ["decision_id: the records belong to more than one decision"]
    identifiers = [record["record_id"] for record in records]
    if len(identifiers) != len(set(identifiers)):
        found.append("record_id: two records share an identifier")
    by_type: dict[str, list[Mapping[str, Any]]] = {}
    for record in records:
        by_type.setdefault(record["record_type"], []).append(record)
    for record_type in sorted(by_type):
        if record_type not in R22_RECORD_TYPES + R22_SIDE_RECORD_TYPES:
            found.append(f"record_type: {record_type} is not a decision record")
    eligible: set[str] = set()
    for record in by_type.get("eligible_principals", []):
        eligible.update(record["principal_person_ids"])
    reads = {
        (record["person_id"], record["evidence_revision_id"]): utc_z_to_micros(record["recorded_at_utc"])
        for record in by_type.get("read_receipt", [])
    }
    for record in by_type.get("relied_on_evidence", []):
        read_at = reads.get((record["person_id"], record["evidence_revision_id"]))
        if read_at is None or read_at > utc_z_to_micros(record["recorded_at_utc"]):
            found.append(f"{record['record_id']}: relies on evidence the person had not read")
    decisions_made = by_type.get("authorization_decision", [])
    if len(decisions_made) > 1:
        found.append("authorization_decision: more than one for this decision")
    if not decisions_made and by_type.get("executed_action"):
        found.append("executed_action: no authorization_decision")
    for decision in decisions_made:
        if not by_type.get("eligible_principals"):
            found.append(f"{decision['record_id']}: no eligible_principals record")
        elif decision["person_id"] not in eligible:
            found.append(f"{decision['record_id']}: the decider is not an eligible principal")
        decided_at = utc_z_to_micros(decision["recorded_at_utc"])
        for action in by_type.get("executed_action", []):
            if decision["outcome"] != "APPROVED":
                found.append(f"{action['record_id']}: executed without an approval")
            elif utc_z_to_micros(action["recorded_at_utc"]) < decided_at:
                found.append(f"{action['record_id']}: executed before the authorization_decision")
    dissents = {record["record_id"] for record in by_type.get("dissent", [])}
    for record in by_type.get("override", []):
        if record["overrides_record_id"] not in dissents and record["overrides_record_id"] not in identifiers:
            found.append(f"{record['record_id']}: overrides a record that is not in this decision")
    return found


def role_scope_problems(visible_role_names: Any, role_catalog: Collection[str]) -> list[str]:
    """Check a per-role visibility list. Version 2 lists roles one by one, never comma-joined."""
    if isinstance(visible_role_names, str) or not isinstance(visible_role_names, (list, tuple)):
        return ["visible_roles: expected a list with one role name per entry"]
    found: list[str] = []
    for name in visible_role_names:
        if not isinstance(name, str) or "," in name:
            found.append("visible_roles: an entry joins several roles")
        elif name not in role_catalog:
            found.append(f"visible_roles: {name} is not a workforce_v2 role")
    if len(set(visible_role_names)) != len(visible_role_names):
        found.append("visible_roles: a role is listed twice")
    return found


def visibility_rows(visible_role_names: Sequence[str], role_catalog: Sequence[str]) -> list[dict[str, Any]]:
    """Return one row per catalog role that says whether that role may see the record."""
    problems = role_scope_problems(visible_role_names, role_catalog)
    if problems:
        raise ValueError("; ".join(problems))
    visible = set(visible_role_names)
    return [{"role_name": name, "visible": name in visible} for name in role_catalog]
