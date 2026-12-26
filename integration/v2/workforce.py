"""Reading and checking the ``workforce_v2`` slice, and answering who may act when.

Decision: ADR-0093. Property ID: ``WM2-AUTH-01``. The slice is the JSON document that
``generators/workforce_v2.py`` writes. This module validates it, answers questions about it
at one instant, and runs a request from a native login through identity resolution, role
lookup and the access rules of :mod:`integration.v2.authority`.

Every question reads a valid slice only. :func:`reads_a_valid_slice` stands before each public
function that takes a slice, here and in :mod:`integration.v2.workforce_projections`, and
raises ``ValueError`` for a slice that :func:`record_problems` refuses. So the functions
below it rely on the rules of the schema and of ``_reference_problems`` and repeat none.
"""
from __future__ import annotations

import json
from contextvars import ContextVar
from datetime import date
from functools import lru_cache, wraps
from inspect import signature
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from integration.v2 import authority, clocks
from integration.v2 import world_calendar as cal

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_DIR = REPO_ROOT / "schemas" / "v2"
SLICE_PATH = REPO_ROOT / "fixtures" / "golden" / "workforce_v2.json"
RECORD_SCHEMAS: tuple[str, ...] = (
    "workforce_v2",
    "access_grant",
    "release_authorization",
    "operational_permit",
    "r22_decision_record",
)
_SUPPORT_SCHEMAS: tuple[str, ...] = ("common", "workforce_v2_role")
SESSION_HOURS = 8

# Counts the owner fixed for the six organizational messiness cases (issue 235, ADR-0093).
MESSINESS_COUNTS: Mapping[str, int] = {
    "valid_delegations": 6,
    "expired_delegations": 2,
    "dst_shifts": 6,
    "expired_grants": 4,
    "revoked_grants": 3,
    "backdated_grants": 2,
    "unauthorized_attempts": 6,
    "contractor_cross_boundary_attempts": 2,
    "wrong_role_approval_attempts": 2,
    "self_approval_attempts": 2,
    "recycled_logins": 2,
    "orphan_handles": 2,
    "dual_hatted": 2,
    "vacant_seat_min_days": 14,
    "min_handles_per_person": 2,
}


@lru_cache(maxsize=None)
def _schema(name: str) -> Mapping[str, Any]:
    if name not in RECORD_SCHEMAS + _SUPPORT_SCHEMAS:
        raise ValueError(f"Unknown workforce schema {name!r}")
    return json.loads((SCHEMA_DIR / f"{name}.schema.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def _validator(name: str):
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource

    resources = []
    for other in RECORD_SCHEMAS + _SUPPORT_SCHEMAS:
        schema = _schema(other)
        Draft202012Validator.check_schema(schema)
        resources.append((schema["$id"], Resource.from_contents(schema)))
    return Draft202012Validator(_schema(name), registry=Registry().with_resources(resources))


def _timestamp_problems(value: Any, path: str, key: str = "") -> list[str]:
    """Report every ``*_utc`` value that is not a real instant the Chicago rule covers.

    ``key`` is the name of the property the value sits under. The items of a list keep the
    name of the list.
    """
    found: list[str] = []
    if isinstance(value, Mapping):
        for name in sorted(value):
            found.extend(_timestamp_problems(value[name], f"{path}.{name}" if path else str(name), str(name)))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(_timestamp_problems(item, f"{path}.{index}", key))
    elif isinstance(value, str) and key.endswith("_utc"):
        try:
            clocks.project_chicago(value)
        except ValueError as exc:
            found.append(f"{path}: {exc}")
    return found


def _interval_problems(value: Any, path: str) -> list[str]:
    """Report every record whose validity interval is empty or runs backwards."""
    found: list[str] = []
    if isinstance(value, Mapping):
        start, end = value.get("valid_from_utc"), value.get("valid_until_utc")
        if isinstance(start, str) and isinstance(end, str):
            try:
                if clocks.utc_z_to_micros(end) <= clocks.utc_z_to_micros(start):
                    found.append(f"{path}.valid_until_utc: not later than valid_from_utc")
            except ValueError:
                pass  # the timestamp check reports the value
        for key in sorted(value):
            found.extend(_interval_problems(value[key], f"{path}.{key}" if path else str(key)))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(_interval_problems(item, f"{path}.{index}"))
    return found


def _key_problems(value: Any, path: str) -> list[str]:
    """Report every key that is not text. JSON has no other kind, and a schema pattern passes over one."""
    found: list[str] = []
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                found.append(f"{path or '<record>'}: {key!r} is a key that is not text")
            found.extend(_key_problems(item, f"{path}.{key}" if path else str(key)))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(_key_problems(item, f"{path}.{index}"))
    return found


def record_problems(name: str, record: Any) -> list[str]:
    """Return every reason the record fails schema ``name``. An empty list means it is valid."""
    if name not in RECORD_SCHEMAS:
        raise ValueError(f"Unknown workforce schema {name!r}")
    not_text = _key_problems(record, "")
    if not_text:
        return not_text
    found = sorted(
        f"{'.'.join(str(part) for part in error.absolute_path) or '<record>'}: {error.message}"
        for error in _validator(name).iter_errors(record)
    )
    if not isinstance(record, Mapping):
        return found or ["<record>: expected an object"]
    found.extend(_timestamp_problems(record, ""))
    found.extend(_interval_problems(record, ""))
    if not found and name == "workforce_v2":
        found.extend(_reference_problems(record))
    if not found and name in ("release_authorization", "operational_permit"):
        if not authority.issued_by_another(record):
            found.append("issuer_person_id: the issuer is the person who asked")
    return found


def load_slice() -> dict[str, Any]:
    """Read the committed slice and refuse it when it is not valid."""
    slice_data = json.loads(SLICE_PATH.read_text(encoding="utf-8"))
    problems = record_problems("workforce_v2", slice_data)
    if problems:
        raise ValueError("; ".join(problems[:10]))
    return slice_data


def _unique(rows: Sequence[Mapping[str, Any]], key: str, found: list[str]) -> set[str]:
    values = [row[key] for row in rows]
    if len(values) != len(set(values)):
        found.append(f"{key}: an identifier is used twice")
    return set(values)


def _reference_problems(slice_data: Mapping[str, Any]) -> list[str]:
    found: list[str] = []
    organizations = _unique(slice_data["organizations"], "organization_id", found)
    units = _unique(slice_data["org_units"], "org_unit_id", found)
    role_names = {row["role_id"]: row["role_name"] for row in slice_data["roles"]}
    _unique(slice_data["roles"], "role_id", found)
    if len(set(role_names.values())) != len(role_names):
        found.append("role_name: a role is listed twice")
    if sorted(role_names.values()) != sorted(_schema("workforce_v2_role")["enum"]):
        found.append("roles: not the role catalog of workforce_v2_role.schema.json")
    positions = _unique(slice_data["positions"], "position_id", found)
    persons = _unique(slice_data["persons"], "person_id", found)
    _unique(slice_data["assignments"], "assignment_id", found)
    policies = _unique(slice_data["authority_policies"], "policy_id", found)
    lines = _unique(slice_data["reporting_lines"], "reporting_line_id", found)
    grants = _unique(slice_data["access_grants"], "grant_id", found)
    delegations = _unique(slice_data["delegations"], "delegation_id", found)
    _unique(slice_data["source_user_identities"], "identity_id", found)
    for unit in slice_data["org_units"]:
        if unit["organization_id"] not in organizations:
            found.append(f"{unit['org_unit_id']}: unknown organization")
    for position in slice_data["positions"]:
        if role_names.get(position["role_id"]) != position["role_name"]:
            found.append(f"{position['position_id']}: role_id and role_name disagree")
        if position["org_unit_id"] not in units or position["organization_id"] not in organizations:
            found.append(f"{position['position_id']}: unknown org unit or organization")
    for policy in slice_data["authority_policies"]:
        if role_names.get(policy["role_id"]) != policy["role_name"]:
            found.append(f"{policy['policy_id']}: role_id and role_name disagree")
    for assignment in slice_data["assignments"]:
        if assignment["person_id"] not in persons or assignment["position_id"] not in positions:
            found.append(f"{assignment['assignment_id']}: unknown person or position")
    # Sorted by seat and start, two assignments of one seat overlap when the later starts before
    # the earlier ends. An assignment whose end is null has no end.
    in_order = sorted(slice_data["assignments"], key=lambda row: (row["position_id"], row["valid_from_utc"]))
    for earlier, later in zip(in_order, in_order[1:]):
        ends = earlier["valid_until_utc"]
        if earlier["position_id"] == later["position_id"] and (ends is None or later["valid_from_utc"] < ends):
            found.append(f"{later['position_id']}: two people hold the position at once")
    for line in slice_data["reporting_lines"]:
        if line["from_position_id"] not in positions or line["to_position_id"] not in positions:
            found.append(f"{line['reporting_line_id']}: unknown position")
        if line["from_position_id"] == line["to_position_id"]:
            found.append(f"{line['reporting_line_id']}: a position reports to itself")
    position_roles = {row["position_id"]: row["role_name"] for row in slice_data["positions"]}
    assignment_rows = {row["assignment_id"]: row for row in slice_data["assignments"]}
    policy_roles = {row["policy_id"]: row["role_name"] for row in slice_data["authority_policies"]}
    for delegation in slice_data["delegations"]:
        delegator = assignment_rows.get(delegation["delegator_assignment_id"])
        if delegator is None or delegation["delegate_person_id"] not in persons:
            found.append(f"{delegation['delegation_id']}: unknown assignment or person")
        elif authority.person_key(delegation["delegate_person_id"]) == authority.person_key(delegator["person_id"]):
            found.append(f"{delegation['delegation_id']}: the delegate is the delegator")
        if not set(delegation["policy_ids"]) <= policies:
            found.append(f"{delegation['delegation_id']}: unknown policy")
        elif delegator is not None:
            # A delegation gives only what its delegator holds: the policy rows of that seat's role.
            held_role = position_roles.get(delegator["position_id"])
            for policy_id in delegation["policy_ids"]:
                if policy_roles[policy_id] != held_role:
                    found.append(f"{delegation['delegation_id']}: {policy_id} is not a policy of the delegator's role")
    for identity in slice_data["source_user_identities"]:
        if identity["person_id"] not in persons:
            found.append(f"{identity['identity_id']}: unknown person")
    for grant in slice_data["access_grants"]:
        principal = grant["principal"]
        known = persons if principal["kind"] == "PERSON" else set(role_names.values())
        if principal["id"] not in known:
            found.append(f"{grant['grant_id']}: unknown principal")
    for crew in slice_data["shift_roster"]["crew_cycles"]:
        if crew["supervisor_position_id"] not in positions or crew["lead_operator_position_id"] not in positions:
            found.append(f"crew {crew['crew']}: unknown position")
    messiness = slice_data["messiness"]
    for case in messiness["delegations"]:
        if case["delegation_id"] not in delegations:
            found.append(f"messiness: unknown delegation {case['delegation_id']}")
    for case in messiness["access_grants"]:
        if case["grant_id"] not in grants or case["person_id"] not in persons:
            found.append(f"messiness: unknown grant or person in {case['grant_id']}")
    for attempt in messiness["unauthorized_attempts"]:
        named = {attempt.get("proposer_person_id"), attempt.get("approver_person_id")} - {None}
        if not named <= persons:
            found.append(f"messiness: unknown person in {attempt['attempt_id']}")
    if not {messiness["deny_over_allow"]["deny_grant_id"], messiness["deny_over_allow"]["allow_grant_id"]} <= grants:
        found.append("messiness: unknown grant in deny_over_allow")
    if messiness["vacant_seat"]["position_id"] not in positions or messiness["vacant_seat"]["acting_reporting_line_id"] not in lines:
        found.append("messiness: unknown position or reporting line in vacant_seat")
    steward = slice_data["governance"]["simulation_identity_steward"]["person_id"]
    if steward not in persons:
        found.append("governance: the simulation steward is not a person of the slice")
    return found


# ---------------------------------------------------------------------------------------
# The gate before every question
# ---------------------------------------------------------------------------------------

# The copy of the slice that the question now being answered reads. Outside a question it is no slice at all.
_ANSWERING: ContextVar[Any] = ContextVar("workforce_slice_being_read", default=object())


@lru_cache(maxsize=8)
def _text_problems(text: str) -> tuple[str, ...]:
    """Return every reason the slice this JSON text holds is not valid. Only the reasons are remembered."""
    return tuple(record_problems("workforce_v2", json.loads(text)))


def _checked(slice_data: Any) -> dict[str, Any]:
    """Return a new copy of the slice, or raise ``ValueError`` when the slice is not valid.

    The verdict is remembered by content, so a slice that is edited is checked again. JSON text
    turns a key such as ``True`` into ``"true"`` and a tuple into a list. A slice that the text
    changes is refused, so the slice that was checked is the one the caller gave.
    """
    try:
        text = json.dumps(slice_data, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"the workforce slice is not valid: {exc}") from exc
    own_copy = json.loads(text)
    if own_copy != slice_data:
        raise ValueError("the workforce slice is not valid: it holds a key or a value that JSON text cannot carry unchanged")
    problems = _text_problems(text)
    if problems:
        raise ValueError("the workforce slice is not valid: " + "; ".join(problems[:10]))
    return own_copy


def reads_a_valid_slice(question: Callable[..., Any]) -> Callable[..., Any]:
    """Let a question about a slice, its first argument, answer from a valid slice only.

    Each call reads its own copy, so a caller that edits an answer changes no later answer. A
    question that another question asks gets the copy that question reads, and it is not checked
    twice. A copy kept after the question ended is checked again like any other slice.

    The gate stops a slice nobody checked. It does not stop code of the same process that is
    written to get round it, such as a call of a private name or a question that edits its slice.
    """
    @wraps(question)
    def ask(slice_data: Any, *args: Any, **kwargs: Any) -> Any:
        if slice_data is _ANSWERING.get():
            return question(slice_data, *args, **kwargs)
        checked = _checked(slice_data)
        token = _ANSWERING.set(checked)
        try:
            return question(checked, *args, **kwargs)
        finally:
            _ANSWERING.reset(token)
    # wraps leaves the function without its gate on __wrapped__. Only its signature is kept.
    ask.__signature__ = signature(question)  # type: ignore[attr-defined]
    del ask.__wrapped__
    return ask


# ---------------------------------------------------------------------------------------
# Questions about the slice at one instant
# ---------------------------------------------------------------------------------------

@reads_a_valid_slice
def assignments_at(slice_data: Mapping[str, Any], at_utc: str) -> list[Mapping[str, Any]]:
    """Return the assignments in force at the instant."""
    at = clocks.utc_z_to_micros(at_utc)
    return [row for row in slice_data["assignments"] if authority.record_in_force(row, at, revocable=False)]


@reads_a_valid_slice
def seat_roles(slice_data: Mapping[str, Any]) -> dict[str, str]:
    """Return position -> the role name of that seat."""
    return {row["position_id"]: row["role_name"] for row in slice_data["positions"]}


@reads_a_valid_slice
def roles_at(slice_data: Mapping[str, Any], person_id: str, at_utc: str) -> frozenset[str]:
    """Return the role names a person holds at the instant. A dual-hatted person holds two.

    The person is compared as :func:`integration.v2.authority.person_key` gives a person, so
    ``per-127`` holds the roles of ``PER-127`` and a DENY for one of those roles binds both
    spellings. An identifier that names nobody holds no role.
    """
    wanted = authority.person_key(person_id)
    if wanted is None:
        return frozenset()
    positions = seat_roles(slice_data)
    return frozenset(
        positions[row["position_id"]]
        for row in assignments_at(slice_data, at_utc)
        if authority.person_key(row["person_id"]) == wanted
    )


@reads_a_valid_slice
def holder_at(slice_data: Mapping[str, Any], position_id: str, at_utc: str) -> Mapping[str, Any] | None:
    """Return the assignment that fills a position at the instant, or ``None`` when it is vacant.

    A valid slice has one assignment of a position at a time. A seat the slice does not have
    is an error, so an unknown seat is never taken for a vacant one.
    """
    if position_id not in seat_roles(slice_data):
        raise ValueError(f"{position_id}: not a position of the slice")
    return next((row for row in assignments_at(slice_data, at_utc) if row["position_id"] == position_id), None)


@reads_a_valid_slice
def absent_at(slice_data: Mapping[str, Any], assignment_id: str, at_utc: str) -> bool:
    """True when the holder is out of office: a delegation of this assignment is in force.

    An assignment the slice does not have is an error, so its holder is never taken for present.
    """
    if assignment_id not in {row["assignment_id"] for row in slice_data["assignments"]}:
        raise ValueError(f"{assignment_id}: not an assignment of the slice")
    at = clocks.utc_z_to_micros(at_utc)
    return any(
        row["delegator_assignment_id"] == assignment_id and authority.record_in_force(row, at)
        for row in slice_data["delegations"]
    )


@reads_a_valid_slice
def reports_to(slice_data: Mapping[str, Any], position_id: str, at_utc: str) -> str | None:
    """Return the seat that a seat reports to at the instant, or ``None`` for the top seat.

    An acting line in force comes before the standing line. This is the path an undecided
    request escalates along: it says who is told. It gives that seat no authority to decide
    the request, which :func:`approval_route` answers. A seat the slice does not have is an
    error, so an unknown seat is never taken for the top seat.
    """
    if position_id not in {row["position_id"] for row in slice_data["positions"]}:
        raise ValueError(f"{position_id}: not a position of the slice")
    at = clocks.utc_z_to_micros(at_utc)
    lines = [
        row for row in slice_data["reporting_lines"]
        if row["from_position_id"] == position_id and authority.record_in_force(row, at, revocable=False)
    ]
    for kind in ("ACTING", "LINE"):
        targets = sorted({row["to_position_id"] for row in lines if row["kind"] == kind})
        if len(targets) > 1:
            raise ValueError(f"{position_id}: two {kind} reporting lines are in force at once")
        if targets:
            return targets[0]
    return None


@reads_a_valid_slice
def resolve_person(slice_data: Mapping[str, Any], source_system: str, native_handle: str, at_utc: str) -> str:
    """Return the person a native login names at the instant, or ``UNRESOLVED``."""
    return authority.resolve_identity(
        slice_data["source_user_identities"],
        source_system=source_system,
        native_handle=native_handle,
        at=clocks.utc_z_to_micros(at_utc),
    )


@reads_a_valid_slice
def access_for_person(
    slice_data: Mapping[str, Any], *, person_id: str, action: str, resource: str, channel: str, at_utc: str
) -> str:
    """Answer an access request from a person whose identity is already resolved.

    The person's roles at that instant are looked up and the Access Grants decide. The session
    starts at the request and lasts eight hours.
    """
    at = clocks.utc_z_to_micros(at_utc)
    return authority.access_decision(
        slice_data["access_grants"],
        person_id=person_id,
        role_names=roles_at(slice_data, person_id, at_utc),
        action=action,
        resource=resource,
        channel=channel,
        requested_cutoff=at,
        session_cutoff=at,
        session_expires_at=at + SESSION_HOURS * cal.HOUR_MICROS,
        server_now=at,
    )


@reads_a_valid_slice
def access_for_login(
    slice_data: Mapping[str, Any],
    *,
    source_system: str,
    native_handle: str,
    action: str,
    resource: str,
    channel: str,
    at_utc: str,
) -> str:
    """Answer an access request that arrives under a native login at ``at_utc``.

    The login is resolved to a person first. A login that names nobody gives ``UNRESOLVED``,
    which holds no role and is denied.
    """
    return access_for_person(
        slice_data,
        person_id=resolve_person(slice_data, source_system, native_handle, at_utc),
        action=action,
        resource=resource,
        channel=channel,
        at_utc=at_utc,
    )


@reads_a_valid_slice
def issuer_roles(slice_data: Mapping[str, Any], authority_name: str) -> frozenset[str]:
    """Return the roles that an AuthorityPolicy lets issue one kind of authority."""
    return frozenset(
        row["role_name"] for row in slice_data["authority_policies"] if row["authority"] == authority_name
    )


def _deciders(
    slice_data: Mapping[str, Any], position_id: str, policy_ids: set[str], at_utc: str
) -> list[tuple[str, str]]:
    """Return ``(person_id, via)`` for the people who decide at one seat, in slice order.

    A present holder decides. For an absent holder, each delegate whose delegation is in
    force and covers one of the policy rows decides, as long as the delegate still holds an
    assignment of their own. A vacant seat gives nobody.
    """
    holder = holder_at(slice_data, position_id, at_utc)
    if holder is None:
        return []
    if not absent_at(slice_data, holder["assignment_id"], at_utc):
        return [(holder["person_id"], "HOLDER")]
    at = clocks.utc_z_to_micros(at_utc)
    return [
        (delegation["delegate_person_id"], "DELEGATE")
        for delegation in slice_data["delegations"]
        if delegation["delegator_assignment_id"] == holder["assignment_id"]
        and policy_ids & set(delegation["policy_ids"])
        and authority.delegation_in_force(
            delegation, at=at, delegator_holds_assignment=authority.record_in_force(holder, at, revocable=False)
        )
        and roles_at(slice_data, delegation["delegate_person_id"], at_utc)
    ]


@reads_a_valid_slice
def approval_route(
    slice_data: Mapping[str, Any],
    authority_name: str,
    action_class: str | None,
    at_utc: str,
    proposer_person_id: str,
) -> list[dict[str, str]]:
    """Return the people who may decide one kind of request at the instant, in seat order.

    ``authority_name`` and ``action_class`` select the AuthorityPolicy rows that apply. Only a
    seat whose role one of those rows names decides. A holder who is present decides. For a
    holder who is out of office, each delegate with a delegation in force decides. A valid
    slice delegates only the policy rows of the delegator's own role. A vacant seat and an
    absent holder without a delegate give nobody. The proposer never decides.

    A reporting line gives nobody the authority to decide. The write-back contract binds an
    authorization to the approver role its proposal names, so a line manager in another role
    cannot stand in, and a manager outside Lab and Quality never issues a release. An empty
    list means nobody may decide, and the request expires.
    """
    rows = [
        row for row in slice_data["authority_policies"]
        if (row["authority"], row["action_class"]) == (authority_name, action_class)
    ]
    policy_ids = {row["policy_id"] for row in rows}
    roles = {row["role_name"] for row in rows}
    route: list[dict[str, str]] = []
    # Compared as the rules compare people, so the proposer is left out in any spelling.
    seen_people = {authority.person_key(proposer_person_id)}
    seats = seat_roles(slice_data)
    for position_id in sorted(seats):
        if seats[position_id] not in roles:
            continue  # no policy row gives the role of this seat this authority
        for person_id, via in _deciders(slice_data, position_id, policy_ids, at_utc):
            if authority.person_key(person_id) not in seen_people:
                seen_people.add(authority.person_key(person_id))
                route.append({"person_id": person_id, "via": via, "position_id": position_id})
    return route


@reads_a_valid_slice
def deciding_roles(
    slice_data: Mapping[str, Any],
    authority_name: str,
    action_class: str | None,
    at_utc: str,
    *,
    proposer_person_id: str,
    person_id: str,
) -> frozenset[str]:
    """Return every role in which one person may decide one kind of request at the instant.

    The approval route lists a person once, at the first seat. A person who holds one seat and
    stands in for the absent holder of another decides in both roles, and this names both. The
    proposer decides in none.
    """
    person = authority.person_key(person_id)
    if person is None or person == authority.person_key(proposer_person_id):
        return frozenset()
    rows = [
        row for row in slice_data["authority_policies"]
        if (row["authority"], row["action_class"]) == (authority_name, action_class)
    ]
    policy_ids, named = {row["policy_id"] for row in rows}, {row["role_name"] for row in rows}
    return frozenset(
        role for position_id, role in seat_roles(slice_data).items()
        if role in named and any(
            authority.person_key(decider) == person for decider, _via in _deciders(slice_data, position_id, policy_ids, at_utc)
        )
    )


@reads_a_valid_slice
def approval_decision(
    slice_data: Mapping[str, Any],
    *,
    authority_name: str,
    action_class: str | None,
    proposer_person_id: str,
    approver_person_id: str,
    approver_is_human: bool,
    at_utc: str,
) -> str:
    """Answer whether one person may decide another person's request at the instant.

    ``ALLOW`` needs both: the approver is a human and another person than the proposer, and
    the approver is on the approval route for this kind of request at the instant.
    """
    if authority.maker_checker_problems(proposer_person_id, approver_person_id, approver_is_human):
        return authority.DENY
    route = approval_route(slice_data, authority_name, action_class, at_utc, proposer_person_id)
    # Compared as the rules compare people. The check above already refused an unresolved approver.
    approver = authority.person_key(approver_person_id)
    on_route = any(authority.person_key(step["person_id"]) == approver for step in route)
    return authority.ALLOW if on_route else authority.DENY


@reads_a_valid_slice
def crew_on_shift(slice_data: Mapping[str, Any], day: date, kind: str) -> str:
    """Return the crew that works the shift starting on ``day``, read from the roster."""
    roster = slice_data["shift_roster"]
    index = (day - date.fromisoformat(roster["anchor_business_day"])).days
    working = [
        crew["crew"]
        for crew in roster["crew_cycles"]
        if crew["pattern"][(index - crew["cycle_offset_days"]) % roster["cycle_days"]] == kind
    ]
    if len(working) != 1:
        raise ValueError(f"{day.isoformat()} {kind}: expected exactly one crew, found {working}")
    return working[0]


@reads_a_valid_slice
def messiness_counts(slice_data: Mapping[str, Any]) -> dict[str, int]:
    """Count the six organizational messiness cases as the slice records them."""
    messiness = slice_data["messiness"]
    handles: dict[str, set[tuple[str, str]]] = {row["person_id"]: set() for row in slice_data["persons"]}
    for identity in slice_data["source_user_identities"]:
        handles[identity["person_id"]].add((identity["source_system"], identity["native_handle"].casefold()))
    divergent = min(len({handle for _system, handle in found}) for found in handles.values())
    cases = [case["case"] for case in messiness["access_grants"]]
    attempt_kinds = [attempt["kind"] for attempt in messiness["unauthorized_attempts"]]
    return {
        "valid_delegations": sum(case["case"] == "VALID" for case in messiness["delegations"]),
        "expired_delegations": sum(case["case"] == "EXPIRED" for case in messiness["delegations"]),
        "dst_shifts": len(slice_data["shift_roster"]["dst_night_shifts"]),
        "expired_grants": cases.count("EXPIRED"),
        "revoked_grants": cases.count("REVOKED"),
        "backdated_grants": cases.count("BACKDATED"),
        "unauthorized_attempts": len(messiness["unauthorized_attempts"]),
        "contractor_cross_boundary_attempts": attempt_kinds.count("CONTRACTOR_CROSS_BOUNDARY"),
        "wrong_role_approval_attempts": attempt_kinds.count("WRONG_ROLE_APPROVAL"),
        "self_approval_attempts": attempt_kinds.count("SELF_APPROVAL"),
        "recycled_logins": len(messiness["recycled_logins"]),
        "orphan_handles": len(messiness["orphan_handles"]),
        "dual_hatted": len(messiness["dual_hatted"]),
        "vacant_seat_min_days": messiness["vacant_seat"]["days"],
        "min_handles_per_person": divergent,
    }

