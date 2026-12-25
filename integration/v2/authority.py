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

def _whole(value: Any) -> bool:
    """True for a whole number, the only kind of value that is an instant or a duration here."""
    return type(value) is int


def in_half_open(valid_from: int, valid_until: Optional[int], at: int) -> bool:
    """True when ``valid_from <= at < valid_until``. ``None`` means the interval has no end.

    An instant is a whole number of microseconds. Any other value, such as a text, a boolean
    or a number that is not whole, lies in no interval.
    """
    if not (_whole(valid_from) and _whole(at) and (valid_until is None or _whole(valid_until))):
        return False
    return valid_from <= at and (valid_until is None or at < valid_until)


def revocation_start(recorded_at: int, effective_at: int) -> int:
    """A revocation starts at the later of its effective time and its own recording.

    Both are whole numbers of microseconds. Any other value is refused, because a comparison
    with a value such as ``nan`` would silently pick the other clock.
    """
    if not (_whole(recorded_at) and _whole(effective_at)):
        raise ValueError("Expected whole numbers of microseconds")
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
    never revoked. A grant with a clock that is not a whole number does not count.
    """
    if not (_whole(recorded_at) and _whole(cutoff) and (revoked_from is None or _whole(revoked_from))):
        return False
    if recorded_at > cutoff:
        return False
    if not in_half_open(valid_from, valid_until, cutoff):
        return False
    return revoked_from is None or cutoff < revoked_from


def combine_effects(any_allow: bool, any_deny: bool) -> str:
    """Default deny, and ``DENY`` wins over ``ALLOW``.

    Only the boolean ``False`` says that nothing denies and only the boolean ``True`` says
    that something allows, so a text such as ``"false"`` or a number opens nothing.
    """
    if any_deny is not False:
        return DENY
    return ALLOW if any_allow is True else DENY


def session_usable(session_cutoff: int, session_expires_at: int, server_now: int) -> bool:
    """A session works until it expires, and its cutoff is never later than the server's clock.

    A session with a clock that is not a whole number does not work.
    """
    if not (_whole(session_cutoff) and _whole(session_expires_at) and _whole(server_now)):
        return False
    return server_now < session_expires_at and session_cutoff <= server_now


def bound_cutoff(requested_cutoff: int, session_cutoff: int) -> int:
    """The cutoff a request is answered at: never later than the session's own cutoff.

    A cutoff that is not a whole number of microseconds is refused and is never replaced by
    the other one.
    """
    if not (_whole(requested_cutoff) and _whole(session_cutoff)):
        raise ValueError("Expected whole numbers of microseconds")
    return requested_cutoff if requested_cutoff <= session_cutoff else session_cutoff


_CLOCK_FIELDS: tuple[str, ...] = ("recorded_at_utc", "valid_from_utc", "valid_until_utc")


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


def record_in_force(record: Mapping[str, Any], cutoff: int, *, revocable: bool = True) -> bool:
    """:func:`grant_in_force` for a stored record with UTC ``Z`` clocks.

    A record that lacks one of its three clocks is not in force. ``valid_until_utc`` must be
    present even when the interval has no end, where its value is ``None``: a record that
    leaves the field out does not become open-ended. The same holds for ``revocation`` on a
    record that can be revoked. Pass ``revocable=False`` for an assignment or a reporting
    line, which end only by their ``valid_until_utc``. ``revocable`` is one of the two
    booleans: with any other value, such as ``None`` or ``0``, no record is in force.
    """
    if type(revocable) is not bool:
        return False
    if any(field not in record for field in _CLOCK_FIELDS):
        return False
    if revocable and "revocation" not in record:
        return False
    return grant_in_force(
        utc_z_to_micros(record["recorded_at_utc"]),
        utc_z_to_micros(record["valid_from_utc"]),
        _micros(record, "valid_until_utc"),
        _revoked_from(record) if revocable else None,
        cutoff,
    )


def _named(value: Any) -> bool:
    """True for a text that is not blank and has no outer spaces: the only kind of value that names something.

    A request for ``" finance "`` names nothing. Otherwise it would miss a DENY for ``finance``
    and still match a wildcard ALLOW.
    """
    return isinstance(value, str) and bool(value) and value == value.strip()


def _name_list(values: Any) -> bool:
    """True for a collection of names. One text is not a collection of names."""
    return isinstance(values, (list, tuple, set, frozenset))


def is_name_list(values: Any) -> bool:
    """True for a list, tuple or set. One text and a mapping are no list of names."""
    return _name_list(values)


def _name_key(value: str) -> str:
    """The form two names of an action, resource, channel or role are compared in."""
    return value.strip().casefold()


def _matches(pattern: Any, value: Any) -> bool:
    """True when the pattern of a grant covers the action, resource or channel of a request.

    A request names one thing. A request that names nothing matches no grant, the wildcard
    included, and neither does a request for ``*``, which would match the wildcard grants and
    miss every DENY that names one thing. Letter case does not make another name, so a
    request for ``FINANCE`` cannot miss a DENY for ``finance``. Outer spaces in the pattern do
    not make another pattern either, so a DENY stored as ``" * "`` still covers everything.
    :func:`grant_matches` lets only a cleanly written grant allow.
    """
    if not _named(value) or value == ANY or not isinstance(pattern, str):
        return False
    return _name_key(pattern) in (ANY, _name_key(value))


def _cleanly_written(grant: Mapping[str, Any]) -> bool:
    """True when the principal, action, resource and channel of a grant are names with no outer spaces."""
    return all(_named(value) for value in (grant["principal"]["id"], grant["action"], grant["resource"], grant["channel"]))


def person_key(value: Any) -> Optional[str]:
    """Return a person identifier in the form two identifiers are compared in, or ``None``.

    Outer spaces and letter case do not count, as in the write-back contract of
    :func:`integration.v2.contracts.same_actor`. A value that is not text, an empty value and
    ``UNRESOLVED`` in any letter case name nobody and give ``None``.
    """
    if not isinstance(value, str):
        return None
    key = value.strip().casefold()
    return None if not key or key == UNRESOLVED.casefold() else key


def grant_matches(
    grant: Mapping[str, Any],
    person_id: str,
    role_names: Collection[str],
    action: str,
    resource: str,
    channel: str,
) -> bool:
    """True when the grant names this principal and this action, resource and channel.

    A grant that denies is read loosely and a grant that allows is read strictly. Outer spaces
    and letter case in a stored DENY never make it miss the request it was written for, and
    that holds for the kind of its principal too: a DENY for a ``" person "`` binds that
    person. An ALLOW counts only when it is written cleanly, so a stored ``" * "`` opens
    nothing and neither does an ALLOW for a ``"person"``.
    """
    principal = grant["principal"]
    allows = grant.get("effect") == ALLOW
    if allows and not _cleanly_written(grant):
        return False
    kind = principal["kind"]
    if not allows and isinstance(kind, str):
        kind = kind.strip().upper()
    if kind == "PERSON":
        # Compared as the contract compares actors, so a DENY for PER-101 also binds "per-101 ".
        wanted = person_key(principal["id"])
        named = wanted is not None and wanted == person_key(person_id)
    else:
        # One text is not a collection of role names: "Supervisor" is not in "Shift Supervisor".
        # Letter case does not make another role, so a DENY for a role binds every spelling of it.
        named = (
            kind == "ROLE"
            and isinstance(principal["id"], str)
            and bool(principal["id"].strip())
            and _name_list(role_names)
            and _name_key(principal["id"]) in {_name_key(name) for name in role_names if _named(name)}
        )
    return (
        named
        and _matches(grant["action"], action)
        and _matches(grant["resource"], resource)
        and _matches(grant["channel"], channel)
    )


def _is_access_grant(record_kind: Any, *, exactly: bool) -> bool:
    """True for the kind ``ACCESS_GRANT``. Without ``exactly``, outer spaces and letter case do not make another kind."""
    if exactly:
        return record_kind == ACCESS_GRANT
    return isinstance(record_kind, str) and _name_key(record_kind) == _name_key(ACCESS_GRANT)


def lacks_a_clock(record: Mapping[str, Any], *, revocable: bool = True) -> bool:
    """True when a record leaves out one of its three clocks or its ``revocation`` field.

    Nobody can tell when such a record holds. It never gives anything, and where a record in
    force would refuse something, it refuses too. A record of a kind that is never revoked,
    such as an assignment, has no ``revocation`` field: pass ``revocable=False`` for it.
    Only the two booleans say whether a record can be revoked. With any other value the
    record counts as lacking a clock, so it gives nothing and refuses what it would refuse.
    """
    if type(revocable) is not bool:
        return True
    fields = (*_CLOCK_FIELDS, "revocation") if revocable else _CLOCK_FIELDS
    return any(field not in record for field in fields)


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
    that person holds at the cutoff. A requester whose identity did not resolve is denied, and
    so is a request whose ``role_names`` is one text instead of a collection of names, or
    holds an entry that names no role, such as a blank or a name with outer spaces.
    Only records of kind ``ACCESS_GRANT`` count. A Release Authorization or an Operational
    Permit in the list gives no access. A request whose cutoff or session clock is not a
    whole number is denied.

    A record that allows is read strictly and a record that denies is read loosely, as
    :func:`grant_matches` reads them. An ALLOW counts only with the exact kind ``ACCESS_GRANT``
    and all of its clocks. A DENY counts under any spelling of that kind, and a DENY that
    lacks a clock or its ``revocation`` field still denies, because nobody can tell when it
    stopped.
    """
    if person_key(person_id) is None or not _name_list(role_names):
        return DENY
    # A role entry that names nothing could hide a role that a DENY binds.
    if not all(_named(name) for name in role_names):
        return DENY
    # A cutoff that is no whole number asks for no instant. It is not rounded to the session's cutoff.
    if not _whole(requested_cutoff) or not session_usable(session_cutoff, session_expires_at, server_now):
        return DENY
    cutoff = bound_cutoff(requested_cutoff, session_cutoff)
    any_allow = False
    any_deny = False
    for grant in grants:
        allows = grant.get("effect") == ALLOW
        if not _is_access_grant(grant.get("record_kind"), exactly=allows):
            continue
        if not grant_matches(grant, person_id, role_names, action, resource, channel):
            continue
        if not record_in_force(grant, cutoff) and (allows or not lacks_a_clock(grant)):
            continue
        if allows:
            any_allow = True
        else:
            # Any effect other than ALLOW denies, so an unknown effect can never open access.
            any_deny = True
    return combine_effects(any_allow, any_deny)


# ---------------------------------------------------------------------------------------
# Release Authorization and Operational Permit
# ---------------------------------------------------------------------------------------

def issued_by_another(record: Mapping[str, Any]) -> bool:
    """True when the issuer of a release or permit and the person who asked are two people.

    Both must be resolved. A record that names no requester or no issuer counts as issued by
    its own requester.
    """
    requester = person_key(record.get("requested_by_person_id"))
    issuer = person_key(record.get("issuer_person_id"))
    return requester is not None and issuer is not None and requester != issuer


def lot_release_in_force(
    releases: Iterable[Mapping[str, Any]],
    *,
    lot_id: str,
    disposition: str,
    at: int,
    issuer_roles: Collection[str],
) -> bool:
    """True when a Release Authorization clears ``lot_id`` for ``disposition`` at ``at``.

    ``issuer_roles`` are the Lab and Quality roles that may issue one. A release clears only
    the disposition it names, so a release for blending does not clear a dispatch. A release
    that its own requester issued clears nothing. The function takes no assay result: a
    passing assay clears nothing without the release record. A record of another kind in the
    list clears nothing, and so does a release that names no issuer role. A request that names no lot or no disposition is cleared by nothing,
    and ``issuer_roles`` given as one text names no role.
    """
    if not (_named(lot_id) and _named(disposition) and _name_list(issuer_roles)):
        return False
    for release in releases:
        if release.get("record_kind") != RELEASE_AUTHORIZATION:
            continue
        if release.get("lot_id") != lot_id or release.get("disposition") != disposition:
            continue
        if not _named(release.get("issuer_role")) or release["issuer_role"] not in issuer_roles:
            continue
        if not issued_by_another(release):
            continue
        if record_in_force(release, at):
            return True
    return False


def permit_in_force(
    permits: Iterable[Mapping[str, Any]],
    *,
    permit_type: str,
    equipment_tag: str,
    area: str,
    work_order_id: Optional[str],
    at: int,
    issuer_roles: Collection[str],
) -> bool:
    """True when an issued Operational Permit covers this work at ``at``.

    The permit must name the same permit type, equipment, area and work order as the work.
    ``work_order_id`` is ``None`` for work that has no work order, and only a permit that
    names none covers it. A permit that its own requester issued covers nothing, and so does
    a permit that names no issuer role. Work that
    names no permit type, equipment or area is covered by nothing, and ``issuer_roles`` given
    as one text names no role.
    """
    if not (_named(permit_type) and _named(equipment_tag) and _named(area) and _name_list(issuer_roles)):
        return False
    if work_order_id is not None and not _named(work_order_id):
        return False
    for permit in permits:
        if permit.get("record_kind") != OPERATIONAL_PERMIT:
            continue
        # A permit that leaves a field out covers nothing: "work_order_id" must be present,
        # with the value None, on a permit for work that has no work order.
        if any(field not in permit for field in ("status", "issuer_role", "permit_type", "equipment_tag", "area", "work_order_id")):
            continue
        if permit["status"] != PERMIT_IN_FORCE_STATUS:
            continue
        if not _named(permit["issuer_role"]) or permit["issuer_role"] not in issuer_roles:
            continue
        if permit["permit_type"] != permit_type or permit["equipment_tag"] != equipment_tag:
            continue
        if permit["area"] != area or permit["work_order_id"] != work_order_id:
            continue
        if not issued_by_another(permit):
            continue
        if record_in_force(permit, at):
            return True
    return False


def authority_decision(action_class: str, access: bool, release: bool, permit: bool) -> str:
    """``ALLOW`` only when every kind of authority the action class needs is present.

    An unknown action class is denied. A kind the class does not need changes nothing, so it
    can never replace a kind that is missing. Only the boolean ``True`` says a kind is present.
    """
    required = ACTION_REQUIREMENTS.get(action_class) if isinstance(action_class, str) else None
    if required is None:
        return DENY
    held = {ACCESS_GRANT: access, RELEASE_AUTHORIZATION: release, OPERATIONAL_PERMIT: permit}
    return ALLOW if all(held[kind] is True for kind in required) else DENY


# ---------------------------------------------------------------------------------------
# Maker-checker, control levels and delegation
# ---------------------------------------------------------------------------------------

def maker_checker_problems(proposer_person_id: str, approver_person_id: str, approver_is_human: bool) -> list[str]:
    """Return why this approver may not approve this proposer's action. Empty means it may.

    Both identifiers are canonical ``PER-`` identifiers. One person with two roles, or with
    two native logins, is still one person here. The two are compared as :func:`person_key`
    gives them, so letter case and outer spaces do not make one person two.
    """
    found: list[str] = []
    proposer, approver = person_key(proposer_person_id), person_key(approver_person_id)
    if proposer is None:
        found.append("proposer: identity is not resolved")
    if approver is None:
        found.append("approver: identity is not resolved")
    if approver_is_human is not True:
        found.append("approver: must be a human")
    if not found and proposer == approver:
        found.append("approver: the approver is the proposer")
    return found


def ot_write_decision(control_level: int, autonomous: bool, human_approved: bool) -> str:
    """Answer a write-back to a control-system level (0 to 4).

    Levels 0 to 2 take no write-back. Levels 3 and 4 take a staged proposal that a human
    approved. An autonomous write is denied at every level. Only the boolean ``False`` says
    the write is not autonomous and only the boolean ``True`` says a human approved it, so a
    text such as ``"false"`` or a number opens nothing.
    """
    if type(control_level) is not int or not 0 <= control_level <= 4:
        return DENY
    if control_level <= 2 or autonomous is not False:
        return DENY
    return ALLOW if human_approved is True else DENY


def delegation_in_force(delegation: Mapping[str, Any], *, at: int, delegator_holds_assignment: bool) -> bool:
    """True when the delegation lets the delegate act at ``at``.

    A delegation gives only what its delegator holds, so it stops when the delegator's own
    assignment stops. Only the boolean ``True`` says the delegator holds the assignment.
    """
    return delegator_holds_assignment is True and record_in_force(delegation, at)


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

    A delegation covers only the policies it lists, and only the person it names. The
    delegate is compared as :func:`person_key` gives a person, and a delegate whose identity
    is not resolved acts for nobody. A ``policy_ids`` value that is one text lists no policy,
    and a request that names no assignment or no policy is covered by no delegation.
    """
    delegate = person_key(delegate_person_id)
    if delegate is None:
        return ["delegate_person_id: identity is not resolved"]
    if not _named(acting_for_assignment_id):
        return ["acting_for_assignment_id: names no assignment"]
    if not _named(policy_id):
        return ["policy_id: names no policy"]
    for delegation in delegations:
        if (
            delegation["delegator_assignment_id"] == acting_for_assignment_id
            and person_key(delegation["delegate_person_id"]) == delegate
            and _name_list(delegation["policy_ids"])
            and policy_id in delegation["policy_ids"]
            and delegation_in_force(delegation, at=at, delegator_holds_assignment=delegator_holds_assignment)
        ):
            return []
    return [f"acting_for_assignment_id: no delegation in force for {acting_for_assignment_id}"]


def approval_state(requested_at: int, now: int, escalate_after: int, expire_after: int, decided: bool) -> str:
    """Return the state of an approval request at ``now``.

    A request that nobody decided escalates after ``escalate_after`` microseconds and expires
    after ``expire_after``. It cannot stay pending past its expiry. Only the boolean ``True``
    says the request was decided, so a text such as ``"false"`` does not stop the clock.
    """
    if not all(_whole(value) for value in (requested_at, now, escalate_after, expire_after)):
        raise ValueError("Expected whole numbers of microseconds")
    if escalate_after < 0 or expire_after < escalate_after:
        raise ValueError("Expected 0 <= escalate_after <= expire_after")
    if decided is True:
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
    ``UNRESOLVED``. Handles compare without regard to letter case, as login names do. A
    request that names no source system or no handle, and a mapping that names nobody, give
    ``UNRESOLVED`` too.

    A mapping counts toward a collision more easily than it resolves. A mapping stored under
    another spelling of the source system, such as ``" CMMS "``, still collides with a mapping
    of the same handle, and never resolves the handle by itself. A mapping of the handle that
    lacks a clock or its ``revocation`` field makes the handle ``UNRESOLVED``, because nobody
    can tell when that mapping holds. So does a mapping of the same system whose handle is no
    text, because it may be a mapping of this handle, and a mapping in force whose person is
    no text, because it names somebody nobody can read.
    """
    if not _named(source_system) or not isinstance(native_handle, str) or not native_handle.strip():
        return UNRESOLVED
    wanted = native_handle.strip().casefold()
    system = _name_key(source_system)
    found: set[str] = set()
    cleanly_stored = True
    for identity in identities:
        stored = identity["source_system"]
        if not isinstance(stored, str) or _name_key(stored) != system:
            continue
        handle = identity["native_handle"]
        if not isinstance(handle, str):
            return UNRESOLVED
        if handle.strip().casefold() != wanted:
            continue
        if lacks_a_clock(identity):
            return UNRESOLVED
        if record_in_force(identity, at):
            if not isinstance(identity["person_id"], str):
                return UNRESOLVED
            found.add(identity["person_id"])
            cleanly_stored = cleanly_stored and stored == source_system
    if len(found) != 1 or not cleanly_stored:
        return UNRESOLVED
    person = next(iter(found))
    return person if person_key(person) is not None else UNRESOLVED


# ---------------------------------------------------------------------------------------
# Decision history (R22) and per-role visibility
# ---------------------------------------------------------------------------------------

R22_OUTCOMES: tuple[str, ...] = ("APPROVED", "DENIED")


def _recorded_at(record: Mapping[str, Any]) -> int:
    return utc_z_to_micros(record["recorded_at_utc"])


def _who(record: Mapping[str, Any]) -> Optional[str]:
    return person_key(record["person_id"])


def _eligible_people(records: Iterable[Mapping[str, Any]]) -> set[str]:
    """Return the people the ``eligible_principals`` records name.

    A ``principal_person_ids`` value that is not a list of names, such as one text, names nobody.
    """
    eligible: set[str] = set()
    for record in records:
        if record["record_type"] == "eligible_principals" and _name_list(record["principal_person_ids"]):
            eligible.update(key for key in map(person_key, record["principal_person_ids"]) if key is not None)
    return eligible


def _first_reads(records: Iterable[Mapping[str, Any]]) -> dict[tuple[Optional[str], str], int]:
    """Return the first time each person read each revision. A later re-read does not hide it."""
    first_read: dict[tuple[Optional[str], str], int] = {}
    for record in records:
        # A receipt that names no revision is a read of nothing. A list in that field is not hashed.
        if record["record_type"] == "read_receipt" and _named(record["evidence_revision_id"]):
            key = (_who(record), record["evidence_revision_id"])
            first_read[key] = min(_recorded_at(record), first_read.get(key, _recorded_at(record)))
    return first_read


def _read_before_relying(record: Mapping[str, Any], first_read: Mapping[tuple[Optional[str], str], int]) -> bool:
    """True when the person of a reliance record had read that revision no later than the record.

    A record that names no person or no evidence revision relies on nothing that was read.
    """
    if _who(record) is None or not _named(record["evidence_revision_id"]):
        return False
    read_at = first_read.get((_who(record), record["evidence_revision_id"]))
    return read_at is not None and read_at <= _recorded_at(record)


def _one_named_decision(records: Sequence[Mapping[str, Any]]) -> bool:
    """True when every record belongs to one decision and that decision has a name."""
    decisions = [record["decision_id"] for record in records]
    return bool(decisions) and all(_named(name) and name == decisions[0] for name in decisions)


def relied_evidence(records: Iterable[Mapping[str, Any]]) -> frozenset[str]:
    """Return the evidence revisions the decision relied on.

    Only a ``relied_on_evidence`` record says so. A read receipt, a delivery or an Access
    Grant never does. A reliance record counts only when its person is an eligible principal
    who had read that revision no later. Once the decision is on record, it also counts only
    when the person who decided recorded it, no later than the decision: what another
    eligible person relied on, and what anyone recorded afterward, is not what the decision
    relied on. While the decision is still open, reliance counts as it is recorded.

    Once the decision is on record, nothing recorded after it changes the answer. That holds
    for the ``eligible_principals`` records too: a person who is named eligible only after the
    decision was not eligible when it was made.

    The records of one decision are expected. Records of two decisions give the empty set,
    because the question has no single answer, and so do records that name no decision. The
    same holds when two people recorded the earliest decision at the same instant, when the
    earliest decision is neither ``APPROVED`` nor ``DENIED``, and when a record has a type the
    history does not know, such as ``"Authorization_Decision"``.
    """
    rows = list(records)
    if not _one_named_decision(rows):
        return frozenset()
    # A record of a type the history does not know may be a decision under another spelling.
    if any(record["record_type"] not in R22_RECORD_TYPES + R22_SIDE_RECORD_TYPES for record in rows):
        return frozenset()
    decisions = sorted(
        (record for record in rows if record["record_type"] == "authorization_decision"), key=_recorded_at
    )
    decided_at = _recorded_at(decisions[0]) if decisions else None
    # A later decision record is a problem that r22_problems reports. The earliest counts here.
    earliest = [record for record in decisions if _recorded_at(record) == decided_at]
    deciders = {_who(record) for record in earliest}
    if len(deciders) > 1:
        return frozenset()
    if any(record["outcome"] not in R22_OUTCOMES for record in earliest):
        return frozenset()
    eligible = _eligible_people(record for record in rows if decided_at is None or _recorded_at(record) <= decided_at)
    first_read = _first_reads(rows)
    return frozenset(
        record["evidence_revision_id"]
        for record in rows
        if record["record_type"] == "relied_on_evidence"
        and _who(record) in eligible
        and _read_before_relying(record, first_read)
        and (decided_at is None or (_who(record) in deciders and _recorded_at(record) <= decided_at))
    )


def r22_missing_record_types(records: Iterable[Mapping[str, Any]]) -> list[str]:
    """Return which of the five dated records the decision does not have yet, in their order."""
    present = [record["record_type"] for record in records]
    return [record_type for record_type in R22_RECORD_TYPES if record_type not in present]


def r22_problems(records: Sequence[Mapping[str, Any]]) -> list[str]:
    """Check the dated records of one decision. An empty list means the history is sound.

    A history may still be open, so a record that has not arrived yet is no problem by
    itself: :func:`r22_missing_record_types` lists those. What is checked is that every
    record has what must come before it:

    - Reliance on evidence needs a read receipt by the same person for the same revision,
      recorded no later, and the person is an eligible principal. Reliance is recorded no
      later than the decision it belongs to.
    - A decision is ``APPROVED`` or ``DENIED``. It needs the eligible principals on record no
      later than itself, and a decider among them. An approval also needs evidence its
      decider relied on, recorded no later.
    - An executed action needs an approval recorded no later than itself. So an executed
      action is sound only when all five record types are present.
    - An override names a dissent of this decision that was recorded no later than itself.

    The records belong to one decision that has a name. People are compared as
    :func:`person_key` gives them, and a record that names nobody matches nobody. An
    ``eligible_principals`` record whose people are not given as a list is reported and names
    nobody. So is a record whose identifier or type is no text.
    """
    found: list[str] = []
    if not _one_named_decision(records):
        return ["decision_id: expected the records of exactly one decision"]
    identifiers = [record["record_id"] for record in records]
    if not all(map(_named, identifiers)):
        return ["record_id: a record has no identifier that is a name"]
    if len(identifiers) != len(set(identifiers)):
        found.append("record_id: two records share an identifier")
    by_type: dict[str, list[Mapping[str, Any]]] = {}
    unknown: set[str] = set()
    for record in records:
        # A type that is no text cannot be a key, so a type is looked up before it becomes one.
        if record["record_type"] in R22_RECORD_TYPES + R22_SIDE_RECORD_TYPES:
            by_type.setdefault(record["record_type"], []).append(record)
        else:
            unknown.add(str(record["record_type"]))
    found.extend(f"record_type: {record_type} is not a decision record" for record_type in sorted(unknown))

    at, who = _recorded_at, _who
    principals = by_type.get("eligible_principals", [])
    for record in principals:
        if not _name_list(record["principal_person_ids"]):
            found.append(f"{record['record_id']}: principal_person_ids is not a list of people")
    eligible = _eligible_people(records)
    first_read = _first_reads(records)
    reliance = by_type.get("relied_on_evidence", [])
    for record in reliance:
        if not _read_before_relying(record, first_read):
            found.append(f"{record['record_id']}: relies on evidence the person had not read")
        if who(record) not in eligible:
            found.append(f"{record['record_id']}: the person who relied on it is not an eligible principal")
    decisions_made = by_type.get("authorization_decision", [])
    actions = by_type.get("executed_action", [])
    if len(decisions_made) > 1:
        found.append("authorization_decision: more than one for this decision")
    if not decisions_made and actions:
        found.append("executed_action: no authorization_decision")
    for decision in decisions_made:
        decided_at = at(decision)
        if decision["outcome"] not in R22_OUTCOMES:
            found.append(f"{decision['record_id']}: the outcome is neither APPROVED nor DENIED")
        if not principals:
            found.append(f"{decision['record_id']}: no eligible_principals record")
        elif who(decision) not in eligible:
            found.append(f"{decision['record_id']}: the decider is not an eligible principal")
        if any(at(record) > decided_at for record in principals):
            found.append(f"{decision['record_id']}: decided before the eligible principals were recorded")
        if decision["outcome"] == "APPROVED" and not any(
            who(record) is not None and who(record) == who(decision) and at(record) <= decided_at for record in reliance
        ):
            found.append(f"{decision['record_id']}: approved without evidence the decider relied on")
        for record in reliance:
            if at(record) > decided_at:
                found.append(f"{record['record_id']}: reliance recorded after the authorization_decision")
        for action in actions:
            if decision["outcome"] != "APPROVED":
                found.append(f"{action['record_id']}: executed without an approval")
            elif at(action) < decided_at:
                found.append(f"{action['record_id']}: executed before the authorization_decision")
    dissents = {record["record_id"]: at(record) for record in by_type.get("dissent", [])}
    for record in by_type.get("override", []):
        overridden = record["overrides_record_id"]
        dissent_at = dissents.get(overridden) if isinstance(overridden, str) else None
        if dissent_at is None:
            found.append(f"{record['record_id']}: overrides a record that is not a dissent of this decision")
        elif dissent_at > at(record):
            found.append(f"{record['record_id']}: overrides a dissent that was recorded later")
    return found


def role_scope_problems(visible_role_names: Any, role_catalog: Collection[str]) -> list[str]:
    """Check a per-role visibility list. Version 2 lists roles one by one, never comma-joined.

    ``role_catalog`` is a collection of role names too: one text is not a catalog.
    """
    if isinstance(visible_role_names, str) or not isinstance(visible_role_names, (list, tuple)):
        return ["visible_roles: expected a list with one role name per entry"]
    if not _name_list(role_catalog):
        return ["role_catalog: expected a collection with one role name per entry"]
    found: list[str] = []
    for name in visible_role_names:
        if not isinstance(name, str) or "," in name:
            found.append("visible_roles: an entry joins several roles")
        elif name not in role_catalog:
            found.append(f"visible_roles: {name} is not a workforce_v2 role")
    names = [name for name in visible_role_names if isinstance(name, str)]
    if len(set(names)) != len(names):
        found.append("visible_roles: a role is listed twice")
    return found


def visibility_rows(visible_role_names: Sequence[str], role_catalog: Sequence[str]) -> list[dict[str, Any]]:
    """Return one row per catalog role that says whether that role may see the record."""
    problems = role_scope_problems(visible_role_names, role_catalog)
    if problems:
        raise ValueError("; ".join(problems))
    visible = set(visible_role_names)
    return [{"role_name": name, "visible": name in visible} for name in role_catalog]
