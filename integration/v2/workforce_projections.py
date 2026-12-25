"""Read-only consumer views of the ``workforce_v2`` slice.

Decision: ADR-0093. Each consumer kept its own role list before version 2: fourteen
``PPC-018`` personas, seven Unit 5A roles and seven Unit 5A authorities, and three lowercase
Backcasting roles. The views here are computed from the one slice, so no consumer needs a list
of its own. The frozen files those consumers already hold are not changed. Each view is a new
object, so a caller that edits one changes nothing in the slice.

The crosswalks below say which canonical role a consumer's own role name means. They are part
of the workforce slice's contract, not of any consumer.
"""
from __future__ import annotations

from typing import Any, Mapping

from integration.v2 import authority, workforce
from integration.v2.clocks import utc_z_to_micros

# PPC-018 persona role -> canonical role. Thirteen names are unchanged.
PPC018_ROLE_CROSSWALK: Mapping[str, str] = {
    "Refinery Operator": "Lead Operator",
    "Shift Supervisor": "Shift Supervisor",
    "Maintenance Engineer": "Maintenance Engineer",
    "Reliability Engineer": "Reliability Engineer",
    "Supply Planner": "Supply Planner",
    "Product Scheduler": "Product Scheduler",
    "Physical Trader": "Physical Trader",
    "Commercial Manager": "Commercial Manager",
    "Risk Analyst": "Risk Analyst",
    "Credit Analyst": "Credit Analyst",
    "Data Engineer": "Data Engineer",
    "VCO CI Manager": "VCO CI Manager",
    "Refinery Operations Manager": "Refinery Operations Manager",
    "Lab Coordinator": "Lab Coordinator",
}
# Unit 5A review role -> the canonical roles that fill it.
UNIT5A_ROLE_CROSSWALK: Mapping[str, tuple[str, ...]] = {
    "Planner": ("Lead Scheduler", "Materials and Logistics Lead"),
    "Operator": ("Lead Operator", "Area Operations Authority"),
    "Shift Supervisor": ("Shift Supervisor",),
    "Risk Analyst": ("Risk Analyst", "Process Safety Lead", "Lead Inspection Engineer"),
    "Auditor": ("Internal Auditor", "Finance Controller"),
    "TAR Manager": ("TAR Manager",),
    "Contractor Reviewer": ("Contractor Reviewer",),
}
# Unit 5A named authority -> canonical role.
UNIT5A_AUTHORITY_CROSSWALK: Mapping[str, str] = {
    "TAR Manager": "TAR Manager",
    "Area Operations Authority": "Area Operations Authority",
    "Process Safety Lead": "Process Safety Lead",
    "Lead Inspection Engineer": "Lead Inspection Engineer",
    "Materials & Logistics Lead": "Materials and Logistics Lead",
    "Lead Scheduler": "Lead Scheduler",
    "Finance Controller": "Finance Controller",
}
# Backcasting role -> the canonical roles that fill it.
BACKCASTING_ROLE_CROSSWALK: Mapping[str, tuple[str, ...]] = {
    "planner": ("Supply Planner", "Product Scheduler", "Lead Scheduler"),
    "controller": ("Finance Controller", "Credit Manager"),
    "assurance": ("Risk Analyst", "Internal Auditor"),
}
NATIVE_SYSTEMS: tuple[str, ...] = ("erpnext", "cmms", "tar_p6")


def _named_assignments(slice_data: Mapping[str, Any], at_utc: str) -> list[Mapping[str, Any]]:
    """Return the assignments in force that name a person. One that names ``UNRESOLVED`` names nobody."""
    return [
        row for row in workforce.assignments_at(slice_data, at_utc)
        if authority.person_key(row["person_id"]) is not None
    ]


def _people_by_role(slice_data: Mapping[str, Any], at_utc: str) -> dict[str, list[str]]:
    """Return role name -> the sorted identifiers of the people who hold it at the instant."""
    positions = workforce.seat_roles(slice_data)
    held: dict[str, set[str]] = {row["role_name"]: set() for row in slice_data["roles"]}
    for assignment in _named_assignments(slice_data, at_utc):
        held[positions[assignment["position_id"]]].add(assignment["person_id"])
    return {role: sorted(people) for role, people in held.items()}


def _names(slice_data: Mapping[str, Any]) -> dict[str, str]:
    return {row["person_id"]: row["display_name"] for row in slice_data["persons"]}


def _header(view: str, at_utc: str, slice_data: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "view": view, "source_slice": slice_data["slice_id"], "source_slice_version": slice_data["slice_version"],
        "as_of_utc": at_utc, "read_only": True, "provenance_class": "DERIVED",
    }


def _filled_by(
    crosswalk: Mapping[str, tuple[str, ...]], by_role: Mapping[str, list[str]]
) -> list[dict[str, Any]]:
    """One row per consumer role: the canonical roles it stands for and the people who hold them."""
    return [
        {"role": role, "canonical_roles": list(canonical),
         "person_ids": sorted({person for name in canonical for person in by_role[name]})}
        for role, canonical in crosswalk.items()
    ]


def unit5a_tar_view(slice_data: Mapping[str, Any], at_utc: str) -> dict[str, Any]:
    """The Unit 5A and turnaround view: review roles, named authorities, contractors and craft caps."""
    by_role = _people_by_role(slice_data, at_utc)
    names = _names(slice_data)
    contractor_people = {
        row["organization_id"]: [] for row in slice_data["organizations"] if row["kind"] == "CONTRACTOR"
    }
    positions = {row["position_id"]: row for row in slice_data["positions"]}
    for assignment in _named_assignments(slice_data, at_utc):
        organization = positions[assignment["position_id"]]["organization_id"]
        if organization in contractor_people:
            contractor_people[organization].append(assignment["person_id"])
    return {
        **_header("unit5a_tar", at_utc, slice_data),
        "allowed_roles": _filled_by(UNIT5A_ROLE_CROSSWALK, by_role),
        "authorities": [
            {"role": role, "canonical_role": canonical,
             "holders": [{"person_id": person, "display_name": names[person]} for person in by_role[canonical]]}
            for role, canonical in UNIT5A_AUTHORITY_CROSSWALK.items()
        ],
        "contractors": [
            {"contractor_id": row["organization_id"], "name": row["name"],
             "review_lane_role": "Contractor Reviewer", "reviewer_person_ids": sorted(contractor_people[row["organization_id"]])}
            for row in slice_data["organizations"] if row["kind"] == "CONTRACTOR"
        ],
        "craft_daily_caps": dict(slice_data["craft_daily_caps"]),
    }


def backcasting_view(slice_data: Mapping[str, Any], at_utc: str) -> dict[str, Any]:
    """The Backcasting view: its three lowercase roles and the people who fill them."""
    by_role = _people_by_role(slice_data, at_utc)
    return {
        **_header("backcasting", at_utc, slice_data),
        "roles": _filled_by(BACKCASTING_ROLE_CROSSWALK, by_role),
    }


def ece_view(slice_data: Mapping[str, Any], at_utc: str) -> dict[str, Any]:
    """The ECE view: every role, the people who may author under it and their PER identifiers.

    ``visibility`` turns a list of role names into one row per role. Version 2 never joins
    role names with commas.
    """
    by_role = _people_by_role(slice_data, at_utc)
    names = _names(slice_data)
    return {
        **_header("ece", at_utc, slice_data),
        "roles": [
            {"role_id": row["role_id"], "role_name": row["role_name"], "role_group": row["role_group"],
             "author_person_ids": by_role[row["role_name"]]}
            for row in slice_data["roles"]
        ],
        "authors": [
            {"person_id": person, "display_name": names[person]}
            for person in sorted({person for people in by_role.values() for person in people})
        ],
    }


def ece_visibility(slice_data: Mapping[str, Any], visible_role_names: list[str]) -> list[dict[str, Any]]:
    """Return one visibility row per role of the catalog for a record that these roles may see."""
    return authority.visibility_rows(visible_role_names, [row["role_name"] for row in slice_data["roles"]])


def native_systems_view(slice_data: Mapping[str, Any], at_utc: str) -> dict[str, Any]:
    """The ERP, CMMS and P6 view: the login each person has in each of those systems.

    A login that no mapping covers at the instant is not listed, and neither is a login that
    two people claim at the instant. A consumer that looks one up and does not find it treats
    it as ``UNRESOLVED``, which is what :func:`integration.v2.authority.resolve_identity`
    answers for both. The view asks that function for every login, so it lists a login only
    for the person the resolver names, and it leaves out a login that a mapping under another
    spelling of the system or a mapping without a clock keeps ``UNRESOLVED``. A mapping to
    nobody, such as one whose person is the text ``UNRESOLVED``, lists no login.
    """
    at = utc_z_to_micros(at_utc)
    claims: dict[tuple[str, str], dict[str, str]] = {}
    for row in slice_data["source_user_identities"]:
        if authority.person_key(row["person_id"]) is None:
            continue
        if row["source_system"] in NATIVE_SYSTEMS and authority.record_in_force(row, at):
            key = (row["source_system"], row["native_handle"].strip().casefold())
            claims.setdefault(key, {})[row["person_id"]] = row["native_handle"]
    systems: dict[str, list[dict[str, str]]] = {system: [] for system in NATIVE_SYSTEMS}
    for (system, _handle), people in sorted(claims.items()):
        for person_id, native_handle in people.items():
            resolved = authority.resolve_identity(
                slice_data["source_user_identities"], source_system=system, native_handle=native_handle, at=at
            )
            if resolved == person_id:
                systems[system].append({"native_handle": native_handle, "person_id": person_id})
    return {**_header("native_systems", at_utc, slice_data), "systems": systems}


VIEWS = {
    "unit5a_tar": unit5a_tar_view,
    "backcasting": backcasting_view,
    "ece": ece_view,
    "native_systems": native_systems_view,
}


def view_problems(slice_data: Mapping[str, Any], view: Mapping[str, Any]) -> list[str]:
    """Check the people and roles a view names against the slice it came from.

    An empty list means every name agrees. Checked are: every person identifier is text and
    names a person of the slice, every display name that stands beside a person identifier is
    that person's name in the slice (so one identifier never carries two names), every role
    name is a role of the slice, and no native login is listed for two people. The fields
    that hold names are ``person_id``, ``person_ids``, ``author_person_ids``,
    ``reviewer_person_ids``, ``canonical_role``, ``canonical_roles``, ``role_name`` and
    ``review_lane_role``. A field for one name holds one text, and a field for several holds a
    list of texts: an object, a nested list or one text in the place of a list is reported.
    Whether a person holds a role at the instant of the view is not checked here.
    """
    names = {row["person_id"]: row["display_name"] for row in slice_data["persons"]}
    roles = {row["role_name"] for row in slice_data["roles"]}
    # A key in the first tuple of a pair holds one name, a key in the second holds a list of names.
    person_fields = (("person_id",), ("person_ids", "author_person_ids", "reviewer_person_ids"))
    role_fields = (("canonical_role", "role_name", "review_lane_role"), ("canonical_roles",))
    found: list[str] = []

    def check_names(key: str, value: Any, fields: tuple[tuple[str, ...], tuple[str, ...]], known: Any, kind: str) -> None:
        if key in fields[1] and not isinstance(value, list):
            found.append(f"{key}: {value} is not a list of names")
            return
        for item in value if key in fields[1] else [value]:
            if not isinstance(item, str) or item not in known:
                found.append(f"{key}: {item} is not a {kind} of the slice")

    def walk(value: Any, key: str) -> None:
        # A name field is checked first, whatever shape its value has, so an object or a list
        # in the place of a name is reported and never walked past.
        if key in person_fields[0] + person_fields[1]:
            check_names(key, value, person_fields, names, "person")
        elif key in role_fields[0] + role_fields[1]:
            check_names(key, value, role_fields, roles, "role")
        elif isinstance(value, Mapping):
            person = value.get("person_id")
            # An identifier that is no person of the slice is reported by its own field above.
            if "display_name" in value and isinstance(person, str) and person in names and value["display_name"] != names[person]:
                found.append(f"display_name: {value['display_name']} is not the name of {person}")
            for name in value:
                walk(value[name], str(name))
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item, key)

    walk(view, "")
    for system, logins in (view.get("systems") or {}).items():
        handles = [row["native_handle"].strip().casefold() for row in logins]
        for handle in sorted({handle for handle in handles if handles.count(handle) > 1}):
            found.append(f"systems.{system}: the login {handle} is listed more than once")
    return found
