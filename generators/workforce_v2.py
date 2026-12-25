"""Deterministic generator of the PPC World Model v2 workforce slice (``workforce_v2``).

Decision: ADR-0093. The slice holds eleven entities (``Person``, ``OrgUnit``, ``Organization``,
``Role``, ``Position``, ``Assignment``, ``ReportingLine``, ``Delegation``, ``ShiftRoster``,
``AuthorityPolicy`` and ``SourceUserIdentity``), the Access Grants that the organizational
messiness cases need, and those six cases themselves. It holds no ratings, goals, skills or
promotions. Those stay in ``enterprise-people-graph``.

Everything is code. The same seed gives the same bytes on every machine, because each choice
that looks random is a SHA-256 digest of the seed and a key. Every person is synthetic. The
names that frozen artifacts already use are kept, so the ``PPC-018`` personas and the Unit 5A
authorities map to people here, and the two people named Priya Nair get two identifiers.

Run ``python3 generators/workforce_v2.py --write`` to write the fixture and ``--check`` to
compare it with a fresh run.
"""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from integration.v2 import world_calendar as cal  # noqa: E402
from integration.v2.clocks import micros_to_utc_z, utc_z_to_micros  # noqa: E402

SEED = "ppc-workforce-v2/1"
SLICE_VERSION = "1.0.0"
FIXTURE_PATH = REPO_ROOT / "fixtures" / "golden" / "workforce_v2.json"
RECORDED_BEFORE_OPEN_UTC = "2025-06-24T14:00:00.000000Z"
EMPLOYER = "ORG-PPC"
CREWS = ("A", "B", "C", "D")
ANY_ACTION = "*"
ROSTER_CYCLE_DAYS = 8

ORG_IRI = "http://www.w3.org/ns/org#"
# The one namespace of the issued release downstream-ontology-1.0.1 (ds-business-process/1.0). Its party and
# organization modules declare their classes directly under it.
PARTY_IRI = "https://w3id.org/ds-bp/ontology/"
ORGM_IRI = PARTY_IRI

# (role name, role group). The groups are the ones the owner's answer on issue 218 lists.
ROLES: tuple[tuple[str, str], ...] = (
    ("Refinery Operations Manager", "Operations"),
    ("Shift Supervisor", "Operations"),
    ("Lead Operator", "Operations"),
    ("Area Operations Authority", "Operations"),
    ("TAR Manager", "Maintenance and TAR"),
    ("Maintenance Engineer", "Maintenance and TAR"),
    ("Reliability Engineer", "Maintenance and TAR"),
    ("Lead Scheduler", "Maintenance and TAR"),
    ("Materials and Logistics Lead", "Maintenance and TAR"),
    ("Process Safety Lead", "Safety and Inspection"),
    ("Lead Inspection Engineer", "Safety and Inspection"),
    ("Laboratory Supervisor", "Lab and LIMS"),
    ("Lab Coordinator", "Lab and LIMS"),
    ("VP Supply and Operations", "Supply, Planning and Scheduling"),
    ("Supply Planner", "Supply, Planning and Scheduling"),
    ("Product Scheduler", "Supply, Planning and Scheduling"),
    ("Commercial Manager", "Commercial and Trading"),
    ("Physical Trader", "Commercial and Trading"),
    ("Finance Controller", "Finance, Credit and Control"),
    ("Credit Manager", "Finance, Credit and Control"),
    ("Credit Analyst", "Finance, Credit and Control"),
    ("Risk Analyst", "Assurance, Risk and Audit"),
    ("Internal Auditor", "Assurance, Risk and Audit"),
    ("VCO CI Manager", "Assurance, Risk and Audit"),
    ("Data Engineer", "Data and IT"),
    ("IDENTITY_STEWARD", "Identity stewardship"),
    ("Contractor Reviewer", "Contractor review"),
)

ORG_UNITS: tuple[tuple[str, str], ...] = (
    ("OU-EXEC", "Supply and Operations Leadership"),
    ("OU-OPS", "Refinery Operations"),
    ("OU-MNT", "Maintenance and Reliability"),
    ("OU-TAR", "Turnaround"),
    ("OU-HSE", "Process Safety and Inspection"),
    ("OU-LAB", "Quality and LIMS"),
    ("OU-SUP", "Supply and Planning"),
    ("OU-LOG", "Logistics and Scheduling"),
    ("OU-COM", "Commercial"),
    ("OU-FIN", "Finance and Credit"),
    ("OU-ASR", "Enterprise Risk and Assurance"),
    ("OU-DAT", "Data and Technology"),
)

# Contractor organizations and the site craft caps come from the frozen Unit 5A v2 bundle.
CONTRACTORS: tuple[tuple[str, str], ...] = (
    ("CONT-5A-MECH", "Gulf Coast Mechanical Services (Synthetic)"),
    ("CONT-5A-CAT", "Bayou Specialty Catalysts (Synthetic)"),
    ("CONT-5A-NDE", "PADD-3 NDE & Rotating Services (Synthetic)"),
)
CRAFT_DAILY_CAPS: dict[str, int] = {
    "boilermaker": 92,
    "pipefitter": 64,
    "welder": 40,
    "millwright": 26,
    "e_and_i": 24,
    "scaffolder": 38,
    "inspector": 28,
    "operator": 24,
}

# position key -> (role, org unit, organization, reports-to position key or None)
_POSITIONS: tuple[tuple[str, str, str, str, str | None], ...] = (
    ("VP", "VP Supply and Operations", "OU-EXEC", EMPLOYER, None),
    ("ROM", "Refinery Operations Manager", "OU-OPS", EMPLOYER, "VP"),
    ("SS-A", "Shift Supervisor", "OU-OPS", EMPLOYER, "ROM"),
    ("SS-B", "Shift Supervisor", "OU-OPS", EMPLOYER, "ROM"),
    ("SS-C", "Shift Supervisor", "OU-OPS", EMPLOYER, "ROM"),
    ("SS-D", "Shift Supervisor", "OU-OPS", EMPLOYER, "ROM"),
    ("LO-A", "Lead Operator", "OU-OPS", EMPLOYER, "SS-A"),
    ("LO-B", "Lead Operator", "OU-OPS", EMPLOYER, "SS-B"),
    ("LO-C", "Lead Operator", "OU-OPS", EMPLOYER, "SS-C"),
    ("LO-D", "Lead Operator", "OU-OPS", EMPLOYER, "SS-D"),
    ("AOA", "Area Operations Authority", "OU-OPS", EMPLOYER, "ROM"),
    ("TARM", "TAR Manager", "OU-TAR", EMPLOYER, "ROM"),
    ("ME", "Maintenance Engineer", "OU-MNT", EMPLOYER, "TARM"),
    ("RE", "Reliability Engineer", "OU-MNT", EMPLOYER, "TARM"),
    ("LS", "Lead Scheduler", "OU-TAR", EMPLOYER, "TARM"),
    ("MLL", "Materials and Logistics Lead", "OU-TAR", EMPLOYER, "TARM"),
    ("PSL", "Process Safety Lead", "OU-HSE", EMPLOYER, "ROM"),
    ("LIE", "Lead Inspection Engineer", "OU-HSE", EMPLOYER, "PSL"),
    ("LABSUP", "Laboratory Supervisor", "OU-LAB", EMPLOYER, "ROM"),
    ("LABCO", "Lab Coordinator", "OU-LAB", EMPLOYER, "LABSUP"),
    ("SP", "Supply Planner", "OU-SUP", EMPLOYER, "VP"),
    ("PS", "Product Scheduler", "OU-LOG", EMPLOYER, "VP"),
    ("CM", "Commercial Manager", "OU-COM", EMPLOYER, "VP"),
    ("PT", "Physical Trader", "OU-COM", EMPLOYER, "CM"),
    ("FC", "Finance Controller", "OU-FIN", EMPLOYER, "VP"),
    ("CRM", "Credit Manager", "OU-FIN", EMPLOYER, "FC"),
    ("CRA", "Credit Analyst", "OU-FIN", EMPLOYER, "CRM"),
    ("RA", "Risk Analyst", "OU-ASR", EMPLOYER, "VP"),
    ("IA", "Internal Auditor", "OU-ASR", EMPLOYER, "VP"),
    ("VCO", "VCO CI Manager", "OU-ASR", EMPLOYER, "VP"),
    ("DE", "Data Engineer", "OU-DAT", EMPLOYER, "VCO"),
    ("IDS", "IDENTITY_STEWARD", "OU-DAT", EMPLOYER, "VP"),
    ("CR-MECH", "Contractor Reviewer", "OU-TAR", "CONT-5A-MECH", "TARM"),
    ("CR-CAT", "Contractor Reviewer", "OU-TAR", "CONT-5A-CAT", "TARM"),
    ("CR-NDE", "Contractor Reviewer", "OU-TAR", "CONT-5A-NDE", "TARM"),
)

# person key -> (display name, where the name comes from)
_PEOPLE: tuple[tuple[str, str, str], ...] = (
    ("vsolis", "Victor Solis", "PPC-018"),
    ("cjenkins", "Carla Jenkins", "PPC-018"),
    ("dmorales", "Devon Morales", "PPC-018"),
    ("thaddad", "Tariq Haddad", "PPC-018"),
    ("hlindqvist", "Hannah Lindqvist", "PPC-018"),
    ("mvance", "Marcus Vance", "PPC-018"),
    ("pnair-sched", "Priya Nair", "PPC-018"),
    ("erostova", "Elena Rostova", "PPC-018"),
    ("gwhitaker", "Grant Whitaker", "PPC-018"),
    ("ksato", "Kenji Sato", "PPC-018"),
    ("nokafor", "Nadia Okafor", "PPC-018"),
    ("ogallagher", "Owen Gallagher", "PPC-018"),
    ("ralvarez", "Rachel Alvarez", "PPC-018"),
    ("spatel", "Samira Patel", "PPC-018"),
    ("evance", "Elena Vance", "unit5a-v2"),
    ("mcole", "Marcus Cole", "unit5a-v2"),
    ("pnair-psl", "Priya Nair", "unit5a-v2"),
    ("dokafor", "David Okafor", "unit5a-v2"),
    ("hlind", "Hannah Lind", "unit5a-v2"),
    ("cmendez", "Carlos Mendez", "unit5a-v2"),
    ("rcho", "Rachel Cho", "unit5a-v2"),
    ("lortega", "Luis Ortega", "workforce_v2"),
    ("abello", "Aisha Bello", "workforce_v2"),
    ("tkowal", "Tomasz Kowal", "workforce_v2"),
    ("mtanaka", "Mei Tanaka", "workforce_v2"),
    ("jsalinas", "Jorge Salinas", "workforce_v2"),
    ("blawson", "Brent Lawson", "workforce_v2"),
    ("ichukwu", "Ifeoma Chukwu", "workforce_v2"),
    ("wbrandt", "Walter Brandt", "workforce_v2"),
    ("adeshmukh", "Anjali Deshmukh", "workforce_v2"),
    ("hmarsh", "Helen Marsh", "workforce_v2"),
    ("pvos", "Pieter Vos", "workforce_v2"),
    ("dhutchins", "Dale Hutchins", "workforce_v2"),
    ("yprice", "Yolanda Price", "workforce_v2"),
    ("rmenon", "Ravi Menon", "workforce_v2"),
)

# Days on which an assignment starts or ends inside the world. None means the world's edge.
_LAWSON_LAST_DAY = date(2026, 8, 15)
_CHUKWU_FIRST_DAY = date(2026, 9, 1)
_LAB_VACANT_FROM = date(2027, 1, 11)
_LAB_VACANT_UNTIL = date(2027, 2, 1)

# (person key, position key, first day or None, day after the last day or None)
_ASSIGNMENTS: tuple[tuple[str, str, date | None, date | None], ...] = (
    ("hmarsh", "VP", None, None),
    ("vsolis", "ROM", None, None),
    ("cjenkins", "SS-A", None, None),
    ("lortega", "SS-B", None, None),
    ("abello", "SS-C", None, None),
    ("tkowal", "SS-D", None, None),
    ("dmorales", "LO-A", None, None),
    ("mtanaka", "LO-B", None, None),
    ("jsalinas", "LO-C", None, None),
    ("blawson", "LO-D", None, _LAWSON_LAST_DAY + timedelta(days=1)),
    ("ichukwu", "LO-D", _CHUKWU_FIRST_DAY, None),
    ("mcole", "AOA", None, None),
    ("evance", "TARM", None, None),
    ("thaddad", "ME", None, None),
    ("hlindqvist", "RE", None, None),
    ("cmendez", "LS", None, None),
    ("hlind", "MLL", None, None),
    ("pnair-psl", "PSL", None, None),
    ("dokafor", "LIE", None, None),
    ("wbrandt", "LABSUP", None, _LAB_VACANT_FROM),
    ("adeshmukh", "LABSUP", _LAB_VACANT_UNTIL, None),
    ("spatel", "LABCO", None, None),
    ("mvance", "SP", None, None),
    ("pnair-sched", "PS", None, None),
    ("gwhitaker", "CM", None, None),
    ("erostova", "PT", None, None),
    ("rcho", "FC", None, None),
    ("rcho", "CRM", None, None),
    ("nokafor", "CRA", None, None),
    ("ksato", "RA", None, None),
    ("pvos", "IA", None, None),
    ("ralvarez", "VCO", None, None),
    ("ralvarez", "IDS", None, None),
    ("ogallagher", "DE", None, None),
    ("dhutchins", "CR-MECH", None, None),
    ("yprice", "CR-CAT", None, None),
    ("rmenon", "CR-NDE", None, None),
)

# (authority, action class or None, role, owner domain)
_POLICIES: tuple[tuple[str, str | None, str, str], ...] = (
    ("ISSUE_ACCESS_GRANT", None, "IDENTITY_STEWARD", "Access and Grants"),
    ("ISSUE_RELEASE_AUTHORIZATION", None, "Laboratory Supervisor", "Lab and Quality"),
    ("ISSUE_RELEASE_AUTHORIZATION", None, "Lab Coordinator", "Lab and Quality"),
    ("ISSUE_OPERATIONAL_PERMIT", None, "Area Operations Authority", "Maintenance and TAR"),
    ("ISSUE_OPERATIONAL_PERMIT", None, "Process Safety Lead", "Maintenance and TAR"),
    ("ISSUE_OPERATIONAL_PERMIT", None, "TAR Manager", "Maintenance and TAR"),
    ("APPROVE_ACTION", "STAGED_L3_L4_WRITE", "Shift Supervisor", "Plant and Physics"),
    ("APPROVE_ACTION", "OPERATING_PLAN_CHANGE", "Refinery Operations Manager", "Plant and Physics"),
    ("APPROVE_ACTION", "COMMERCIAL_COMMITMENT", "Commercial Manager", "Commercial and CRM"),
    ("APPROVE_ACTION", "SUPPLY_PLAN_CHANGE", "VP Supply and Operations", "Supply Chain and Logistics"),
    ("APPROVE_ACTION", "CREDIT_LIMIT_OVERRIDE", "Credit Manager", "Finance and GL"),
    ("APPROVE_ACTION", "TURNAROUND_PLANNING_ORDER", "TAR Manager", "Maintenance and TAR"),
    ("APPROVE_ACTION", "DISPATCH_SCHEDULE_CHANGE", "Product Scheduler", "Supply Chain and Logistics"),
    ("APPROVE_ACTION", "IDENTITY_MAPPING", "IDENTITY_STEWARD", "Workforce and Authority"),
)

# role -> datasets the role may read on the workspace channel
_ROLE_READS: dict[str, tuple[str, ...]] = {
    "Refinery Operations Manager": ("ot_history", "cmms", "lims", "schedule", "erp"),
    "Shift Supervisor": ("ot_history", "cmms", "lims", "schedule"),
    "Lead Operator": ("ot_history", "cmms", "schedule"),
    "Area Operations Authority": ("ot_history", "cmms", "schedule"),
    "TAR Manager": ("cmms", "schedule", "erp", "tar_p6"),
    "Maintenance Engineer": ("cmms", "ot_history", "tar_p6"),
    "Reliability Engineer": ("cmms", "ot_history"),
    "Lead Scheduler": ("tar_p6", "schedule", "cmms"),
    "Materials and Logistics Lead": ("erp", "tar_p6"),
    "Process Safety Lead": ("cmms", "ot_history", "tar_p6"),
    "Lead Inspection Engineer": ("cmms", "tar_p6"),
    "Laboratory Supervisor": ("lims", "schedule"),
    "Lab Coordinator": ("lims",),
    "VP Supply and Operations": ("schedule", "erp", "commercial", "finance"),
    "Supply Planner": ("schedule", "erp", "commercial"),
    "Product Scheduler": ("schedule", "lims", "commercial"),
    "Commercial Manager": ("commercial", "schedule", "finance"),
    "Physical Trader": ("commercial", "schedule"),
    "Finance Controller": ("finance", "erp", "commercial"),
    "Credit Manager": ("finance", "commercial"),
    "Credit Analyst": ("finance", "commercial"),
    "Risk Analyst": ("finance", "commercial", "schedule"),
    "Internal Auditor": ("finance", "erp", "cmms", "lims", "schedule", "commercial"),
    "VCO CI Manager": ("schedule", "erp", "commercial"),
    "Data Engineer": ("erp", "cmms", "lims", "schedule", "commercial", "ot_history"),
    "IDENTITY_STEWARD": ("erp", "cmms", "tar_p6"),
    "Contractor Reviewer": ("tar_p6",),
}

_MAINTENANCE_GROUPS = {"Operations", "Maintenance and TAR", "Safety and Inspection", "Contractor review"}
_TERMINAL_ROLES = {"Shift Supervisor", "Lead Operator", "Product Scheduler"}
_P6_ROLES = {
    "TAR Manager", "Lead Scheduler", "Materials and Logistics Lead", "Maintenance Engineer",
    "Process Safety Lead", "Lead Inspection Engineer", "Contractor Reviewer", "IDENTITY_STEWARD",
}


def _digest(*parts: str) -> str:
    return hashlib.sha256("|".join((SEED,) + parts).encode("utf-8")).hexdigest()


def _number(low: int, high: int, *parts: str) -> int:
    """A whole number from ``low`` to ``high`` that depends only on the seed and the key."""
    return low + int(_digest(*parts)[:12], 16) % (high - low + 1)


def _midnight(day: date) -> str:
    return cal.business_day_bounds(day)[0]


def _later(ts_utc: str, hours: int) -> str:
    return micros_to_utc_z(utc_z_to_micros(ts_utc) + hours * cal.HOUR_MICROS)


def _start(day: date | None) -> str:
    return cal.WORLD_OPEN_UTC if day is None else _midnight(day)


def _end(day: date | None) -> str | None:
    return None if day is None else _midnight(day)


def crew_on_shift(day: date, kind: str) -> str:
    """Return the crew (A to D) that works the shift starting on ``day``.

    Each crew works two day shifts, two night shifts and then has four days off. The crews
    start two days apart, so every shift has exactly one crew.
    """
    if kind not in cal.SHIFT_KINDS:
        raise ValueError("Shift kind must be DAY or NIGHT")
    index = (day - cal.WORLD_FIRST_BUSINESS_DAY).days
    wanted = (0, 1) if kind == cal.DAY_SHIFT else (2, 3)
    for crew_index, crew in enumerate(CREWS):
        if (index - 2 * crew_index) % ROSTER_CYCLE_DAYS in wanted:
            return crew
    raise AssertionError("the roster leaves a shift without a crew")


def _native_handles(key: str, name: str, role_names: list[str], groups: set[str], contractor: bool) -> dict[str, str]:
    """Return the logins one person has. They differ from system to system, as real ones do."""
    first, last = name.split(" ")[0], name.split(" ")[-1]
    suffix = "2" if key == "pnair-psl" else ""
    handles: dict[str, str] = {}
    if contractor:
        handles["email"] = f"{first}.{last}@contractor.example".lower()
    else:
        handles["hr"] = f"E-{_number(10000, 99999, 'hr', key)}"
        handles["email"] = f"{first}.{last}{suffix}@pearland-petro.example".lower()
        handles["erpnext"] = f"{first[0]}{last}{suffix}".upper()
    if groups & _MAINTENANCE_GROUPS:
        handles["cmms"] = f"{last}{first[0]}{_number(10, 99, 'cmms', key)}".lower()
    if set(role_names) & _P6_ROLES:
        handles["tar_p6"] = f"{last[:5]}{first[0]}{suffix}".upper()
    if "Lab and LIMS" in groups:
        handles["refinery_lims"] = f"LIMS-{first[0]}{last[0]}{_number(100, 999, 'lims', key)}"
    if set(role_names) & _TERMINAL_ROLES:
        handles["tas"] = f"tas_{first[0]}{last}".lower()
    return handles


def build_slice() -> dict[str, Any]:
    """Build the whole slice. The result is plain JSON data."""
    role_ids = {name: f"ROLE-{index:02d}" for index, (name, _group) in enumerate(ROLES, 1)}
    role_groups = dict(ROLES)
    roles = [
        {
            "role_id": role_ids[name], "role_name": name, "role_group": group,
            "aligned_class_iri": ORG_IRI + "Role", "party_role_class_iri": PARTY_IRI + "PartyRole",
            "provenance_class": "SYNTHETIC",
        }
        for name, group in ROLES
    ]
    organizations = [{
        "organization_id": EMPLOYER, "name": "Pearland Petroleum Corporation (Synthetic)", "kind": "EMPLOYER",
        "aligned_class_iri": ORG_IRI + "FormalOrganization", "party_class_iri": PARTY_IRI + "Organization",
        "provenance_class": "SYNTHETIC",
    }] + [
        {
            "organization_id": identifier, "name": name, "kind": "CONTRACTOR",
            "aligned_class_iri": ORG_IRI + "FormalOrganization", "party_class_iri": PARTY_IRI + "Organization",
            "provenance_class": "SYNTHETIC",
        }
        for identifier, name in CONTRACTORS
    ]
    org_units = [
        {
            "org_unit_id": identifier, "name": name, "organization_id": EMPLOYER,
            "aligned_class_iri": ORG_IRI + "OrganizationalUnit", "provenance_class": "SYNTHETIC",
        }
        for identifier, name in ORG_UNITS
    ]
    position_ids = {key: f"POS-{key}" for key, *_rest in _POSITIONS}
    positions = [
        {
            "position_id": position_ids[key], "role_id": role_ids[role], "role_name": role,
            "org_unit_id": unit, "organization_id": organization,
            "crew": key[-1] if key.startswith(("SS-", "LO-")) else None,
            "aligned_class_iri": ORG_IRI + "Post", "provenance_class": "SYNTHETIC",
        }
        for key, role, unit, organization, _manager in _POSITIONS
    ]
    position_role = {key: role for key, role, *_rest in _POSITIONS}
    position_org = {key: organization for key, _role, _unit, organization, _manager in _POSITIONS}

    # Opaque person identifiers: the order comes from a digest, so an identifier says nothing
    # about the name, the role or the order of hiring.
    ranked = sorted(_PEOPLE, key=lambda person: _digest("person", person[0]))
    person_ids = {key: f"PER-{101 + rank:03d}" for rank, (key, _name, _source) in enumerate(ranked)}
    persons = sorted(
        (
            {
                "person_id": person_ids[key], "display_name": name, "name_source": source,
                "aligned_class_iri": PARTY_IRI + "Person", "provenance_class": "SYNTHETIC",
            }
            for key, name, source in _PEOPLE
        ),
        key=lambda person: person["person_id"],
    )
    names = {key: name for key, name, _source in _PEOPLE}

    assignments = []
    assignment_ids: dict[tuple[str, str], str] = {}
    for index, (person, position, first, after_last) in enumerate(_ASSIGNMENTS, 1):
        assignment_id = f"ASG-{index:03d}"
        assignment_ids[(person, position)] = assignment_id
        assignments.append({
            "assignment_id": assignment_id, "person_id": person_ids[person],
            "position_id": position_ids[position],
            "valid_from_utc": _start(first), "valid_until_utc": _end(after_last),
            "recorded_at_utc": RECORDED_BEFORE_OPEN_UTC if first is None else _later(_midnight(first), -72),
            "employment_status": "ENDED" if after_last is not None else "ACTIVE",
            "employment_type": "CONTRACTOR" if position_org[position] != EMPLOYER else "EMPLOYEE",
            "aligned_class_iri": ORG_IRI + "Membership", "provenance_class": "SYNTHETIC",
        })

    reporting_lines = []
    for key, _role, _unit, _organization, manager in _POSITIONS:
        if manager is None:
            continue
        reporting_lines.append({
            "reporting_line_id": f"RL-{len(reporting_lines) + 1:03d}", "kind": "LINE",
            "from_position_id": position_ids[key], "to_position_id": position_ids[manager],
            "valid_from_utc": cal.WORLD_OPEN_UTC, "valid_until_utc": None,
            "recorded_at_utc": RECORDED_BEFORE_OPEN_UTC, "provenance_class": "SYNTHETIC",
        })
    acting_line_id = f"RL-{len(reporting_lines) + 1:03d}"
    reporting_lines.append({
        "reporting_line_id": acting_line_id, "kind": "ACTING",
        "from_position_id": position_ids["LABCO"], "to_position_id": position_ids["ROM"],
        "valid_from_utc": _midnight(_LAB_VACANT_FROM), "valid_until_utc": _midnight(_LAB_VACANT_UNTIL),
        "recorded_at_utc": _later(_midnight(_LAB_VACANT_FROM), -24), "provenance_class": "SYNTHETIC",
    })

    policies = []
    policy_ids: dict[tuple[str, str | None, str], str] = {}
    for index, (authority, action_class, role, domain) in enumerate(_POLICIES, 1):
        policy_id = f"AP-{index:02d}"
        policy_ids[(authority, action_class, role)] = policy_id
        policies.append({
            "policy_id": policy_id, "authority": authority, "action_class": action_class,
            "role_id": role_ids[role], "role_name": role, "owner_domain": domain,
            "requires_other_approver": True, "approver_must_be_human": True,
            "design_time_raci_class_iri": ORGM_IRI + "ResponsibilityAssignment",
            "provenance_class": "SYNTHETIC",
        })

    # Case 1: out-of-office delegations. Six are used while in force. Two are used after they ended.
    delegation_plan = (
        ("vsolis", "ROM", "mcole", ("APPROVE_ACTION", "OPERATING_PLAN_CHANGE", "Refinery Operations Manager"),
         date(2025, 12, 22), date(2026, 1, 5), "OUT_OF_OFFICE", "VALID"),
        ("gwhitaker", "CM", "erostova", ("APPROVE_ACTION", "COMMERCIAL_COMMITMENT", "Commercial Manager"),
         date(2026, 3, 16), date(2026, 3, 23), "OUT_OF_OFFICE", "VALID"),
        ("evance", "TARM", "cmendez", ("APPROVE_ACTION", "TURNAROUND_PLANNING_ORDER", "TAR Manager"),
         date(2026, 7, 6), date(2026, 7, 20), "OUT_OF_OFFICE", "VALID"),
        ("pnair-sched", "PS", "mvance", ("APPROVE_ACTION", "DISPATCH_SCHEDULE_CHANGE", "Product Scheduler"),
         date(2026, 6, 15), date(2026, 6, 18), "SICK_LEAVE", "VALID"),
        ("mcole", "AOA", "cjenkins", ("ISSUE_OPERATIONAL_PERMIT", None, "Area Operations Authority"),
         date(2027, 8, 9), date(2027, 8, 16), "OUT_OF_OFFICE", "VALID"),
        ("hmarsh", "VP", "vsolis", ("APPROVE_ACTION", "SUPPLY_PLAN_CHANGE", "VP Supply and Operations"),
         date(2028, 2, 14), date(2028, 2, 21), "OUT_OF_OFFICE", "VALID"),
        ("rcho", "CRM", "nokafor", ("APPROVE_ACTION", "CREDIT_LIMIT_OVERRIDE", "Credit Manager"),
         date(2026, 9, 8), date(2026, 9, 12), "SICK_LEAVE", "EXPIRED"),
        ("pnair-psl", "PSL", "dokafor", ("ISSUE_OPERATIONAL_PERMIT", None, "Process Safety Lead"),
         date(2027, 11, 1), date(2027, 11, 8), "OUT_OF_OFFICE", "EXPIRED"),
    )
    delegations, delegation_cases = [], []
    for index, (delegator, position, delegate, policy, first, after_last, reason, case) in enumerate(delegation_plan, 1):
        delegation_id = f"DEL-{index:02d}"
        valid_from, valid_until = _midnight(first), _midnight(after_last)
        delegations.append({
            "delegation_id": delegation_id,
            "delegator_assignment_id": assignment_ids[(delegator, position)],
            "delegate_person_id": person_ids[delegate], "policy_ids": [policy_ids[policy]],
            "reason": reason, "valid_from_utc": valid_from, "valid_until_utc": valid_until,
            "recorded_at_utc": _later(valid_from, -18), "revocation": None, "provenance_class": "SYNTHETIC",
        })
        # A valid one is used on its second day. An expired one is used at the instant it ended
        # and again a day later. The interval is half-open, so both uses are refused.
        delegation_cases.append({
            "delegation_id": delegation_id, "case": case,
            "used_at_utc": [_later(valid_from, 34)] if case == "VALID" else [valid_until, _later(valid_until, 24)],
            "expected_in_force": case == "VALID",
        })

    # Case 2: the six night shifts during which the Chicago clock changes.
    dst_shifts = []
    for day, _hours in cal.DST_BUSINESS_DAYS:
        start_day = day - timedelta(days=1)
        start_utc, end_utc = cal.shift_bounds(start_day, cal.NIGHT_SHIFT)
        crew, next_crew = crew_on_shift(start_day, cal.NIGHT_SHIFT), crew_on_shift(day, cal.DAY_SHIFT)
        dst_shifts.append({
            "shift_start_day": start_day.isoformat(), "kind": cal.NIGHT_SHIFT, "crew": crew,
            "start_utc": start_utc, "end_utc": end_utc, "hours": cal.shift_hours(start_day, cal.NIGHT_SHIFT),
            "supervisor_position_id": position_ids[f"SS-{crew}"],
            "handoff_to_crew": next_crew, "handoff_to_supervisor_position_id": position_ids[f"SS-{next_crew}"],
            "handoff_at_utc": end_utc,
        })
    shift_roster = {
        "roster_id": "ROSTER-REF-A-4CREW", "time_zone": "America/Chicago",
        "day_shift_start_local": "06:00", "night_shift_start_local": "18:00",
        "anchor_business_day": cal.WORLD_FIRST_BUSINESS_DAY.isoformat(), "cycle_days": ROSTER_CYCLE_DAYS,
        "crew_cycles": [
            {
                "crew": crew, "cycle_offset_days": 2 * index,
                "pattern": [cal.DAY_SHIFT, cal.DAY_SHIFT, cal.NIGHT_SHIFT, cal.NIGHT_SHIFT, "OFF", "OFF", "OFF", "OFF"],
                "supervisor_position_id": position_ids[f"SS-{crew}"],
                "lead_operator_position_id": position_ids[f"LO-{crew}"],
            }
            for index, crew in enumerate(CREWS)
        ],
        "dst_night_shifts": dst_shifts, "provenance_class": "SYNTHETIC",
    }

    # Case 5: native handles. Every person has at least two, and they differ between systems.
    person_roles: dict[str, list[str]] = {}
    person_contractor: dict[str, bool] = {}
    for person, position, _first, _after_last in _ASSIGNMENTS:
        person_roles.setdefault(person, []).append(position_role[position])
        person_contractor[person] = position_org[position] != EMPLOYER
    spans: dict[str, tuple[str, str | None]] = {}
    for person, _position, first, after_last in _ASSIGNMENTS:
        start, end = _start(first), _end(after_last)
        known = spans.get(person)
        spans[person] = (start, end) if known is None else (min(known[0], start), None if None in (known[1], end) else max(known[1], end))
    identities = []

    def identity(person_id: str, system: str, handle: str, start: str, end: str | None) -> dict[str, Any]:
        return {
            "person_id": person_id, "source_system": system, "native_handle": handle,
            "valid_from_utc": start, "valid_until_utc": end,
            "recorded_at_utc": RECORDED_BEFORE_OPEN_UTC if start == cal.WORLD_OPEN_UTC else _later(start, -48),
            "revocation": None, "aligned_class_iri": PARTY_IRI + "ExternalIdentifier",
            "provenance_class": "SYNTHETIC",
        }

    def assignment_span(holder: str, position: str) -> tuple[str, str | None]:
        return next(
            (_start(first), _end(after)) for person, pos, first, after in _ASSIGNMENTS if (person, pos) == (holder, position)
        )

    for key, name, _source in _PEOPLE:
        groups = {role_groups[role] for role in person_roles[key]}
        handles = _native_handles(key, name, person_roles[key], groups, person_contractor[key])
        for system in sorted(handles):
            identities.append(identity(person_ids[key], system, handles[system], *spans[key]))
    # Two recycled logins: a login named after a post passes from one holder to the next.
    recycled = (
        ("cmms", "leadop_d", "blawson", "ichukwu", "LO-D"),
        ("refinery_lims", "LABSUP1", "wbrandt", "adeshmukh", "LABSUP"),
    )
    recycled_cases = []
    for system, handle, first_holder, second_holder, position in recycled:
        first_span = assignment_span(first_holder, position)
        second_span = assignment_span(second_holder, position)
        for holder, span in ((first_holder, first_span), (second_holder, second_span)):
            identities.append(identity(person_ids[holder], system, handle, *span))
        assert first_span[1] is not None
        recycled_cases.append({
            "source_system": system, "native_handle": handle,
            "first_person_id": person_ids[first_holder], "second_person_id": person_ids[second_holder],
            "first_holder_until_utc": first_span[1], "second_holder_from_utc": second_span[0],
            "gap_probe_utc": _later(first_span[1], 36),
        })
    identities.sort(key=lambda row: (row["source_system"], row["native_handle"].casefold(), row["valid_from_utc"]))
    for index, identity in enumerate(identities, 1):
        identity["identity_id"] = f"SUI-{index:03d}"
    orphan_handles = [
        {"source_system": "cmms", "native_handle": "jsmith_tmp", "seen_at_utc": "2026-11-03T15:20:00.000000Z"},
        {"source_system": "erpnext", "native_handle": "SVC_MIGRATE7", "seen_at_utc": "2027-05-19T02:10:00.000000Z"},
    ]

    # Baseline Access Grants: each role may read its own datasets on the workspace channel.
    grants: list[dict[str, Any]] = []

    def grant(principal_kind: str, principal: str, action: str, resource: str, effect: str,
              recorded: str, valid_from: str, valid_until: str | None, revocation: dict[str, str] | None = None) -> str:
        grant_id = f"AG-{len(grants) + 1:03d}"
        grants.append({
            "record_kind": "ACCESS_GRANT", "grant_id": grant_id,
            "principal": {"kind": principal_kind, "id": principal},
            "action": action, "resource": resource, "channel": "workspace", "effect": effect,
            "recorded_at_utc": recorded, "valid_from_utc": valid_from, "valid_until_utc": valid_until,
            "revocation": revocation, "issuer_role": "IDENTITY_STEWARD", "provenance_class": "SYNTHETIC",
        })
        return grant_id

    for role, _group in ROLES:
        for resource in _ROLE_READS[role]:
            grant("ROLE", role, "READ", resource, "ALLOW", RECORDED_BEFORE_OPEN_UTC, cal.WORLD_OPEN_UTC, None)
    contractor_finance_deny = grant(
        "ROLE", "Contractor Reviewer", ANY_ACTION, "finance", "DENY", RECORDED_BEFORE_OPEN_UTC, cal.WORLD_OPEN_UTC, None)
    mistaken_allow = grant(
        "PERSON", person_ids["dhutchins"], "READ", "finance", "ALLOW",
        "2026-05-04T15:00:00.000000Z", "2026-05-04T15:00:00.000000Z", None)

    # Case 3: four expired, three revoked and two backdated person grants.
    grant_cases = []
    expired_plan = (
        ("dmorales", "lims", date(2025, 9, 1), date(2025, 10, 1)),
        ("thaddad", "erp", date(2026, 2, 2), date(2026, 3, 2)),
        ("yprice", "cmms", date(2026, 10, 5), date(2026, 10, 19)),
        ("ksato", "tar_p6", date(2027, 6, 7), date(2027, 7, 5)),
    )
    for person, resource, first, after_last in expired_plan:
        valid_from, valid_until = _midnight(first), _midnight(after_last)
        grant_id = grant("PERSON", person_ids[person], "READ", resource, "ALLOW", _later(valid_from, -20), valid_from, valid_until)
        grant_cases.append({
            "grant_id": grant_id, "case": "EXPIRED", "person_id": person_ids[person], "action": "READ", "resource": resource,
            "probes": [
                {"at_utc": _later(valid_until, -1), "expected": "ALLOW"},
                {"at_utc": valid_until, "expected": "DENY"},
                {"at_utc": _later(valid_until, 240), "expected": "DENY"},
            ],
        })
    revoked_plan = (
        # (person, resource, first day, revocation recorded after N hours, effective N hours after the start)
        ("erostova", "finance", date(2026, 4, 6), 200, 200),
        ("rmenon", "cmms", date(2027, 3, 1), 500, 400),
        ("ogallagher", "finance", date(2027, 9, 6), 300, 12),
    )
    for person, resource, first, recorded_after, effective_after in revoked_plan:
        valid_from = _midnight(first)
        revocation = {"recorded_at_utc": _later(valid_from, recorded_after), "effective_at_utc": _later(valid_from, effective_after)}
        grant_id = grant("PERSON", person_ids[person], "READ", resource, "ALLOW", _later(valid_from, -20), valid_from, None, revocation)
        starts = _later(valid_from, max(recorded_after, effective_after))
        grant_cases.append({
            "grant_id": grant_id, "case": "REVOKED", "person_id": person_ids[person], "action": "READ", "resource": resource,
            "probes": [
                # One microsecond before the revocation starts the grant still counts, even
                # when the revocation names an earlier effective time.
                {"at_utc": micros_to_utc_z(utc_z_to_micros(starts) - 1), "expected": "ALLOW"},
                {"at_utc": starts, "expected": "DENY"},
                {"at_utc": _later(starts, 100), "expected": "DENY"},
            ],
        })
    backdated_plan = (
        ("hlind", "cmms", date(2026, 8, 3), 96),
        ("pvos", "ot_history", date(2027, 4, 5), 240),
    )
    for person, resource, first, recorded_after in backdated_plan:
        valid_from = _midnight(first)
        recorded = _later(valid_from, recorded_after)
        grant_id = grant("PERSON", person_ids[person], "READ", resource, "ALLOW", recorded, valid_from, None)
        grant_cases.append({
            "grant_id": grant_id, "case": "BACKDATED", "person_id": person_ids[person], "action": "READ", "resource": resource,
            "probes": [
                {"at_utc": _later(valid_from, 1), "expected": "DENY"},
                {"at_utc": micros_to_utc_z(utc_z_to_micros(recorded) - 1), "expected": "DENY"},
                {"at_utc": recorded, "expected": "ALLOW"},
            ],
        })

    def handle_of(person: str, system: str) -> str:
        return next(row["native_handle"] for row in identities if row["person_id"] == person_ids[person] and row["source_system"] == system)

    # Case 4: six attempts that must all be denied, two of each kind the owner fixed.
    def crossing(person: str, system: str, resource: str, at_utc: str, reason: str) -> dict:
        return {"kind": "CONTRACTOR_CROSS_BOUNDARY", "source_system": system, "native_handle": handle_of(person, system),
                "action": "READ", "resource": resource, "channel": "workspace", "at_utc": at_utc, "reason_class": reason}

    def approval(kind: str, authority: str, action_class: str | None, proposer: str, approver: str, at_utc: str, reason: str) -> dict:
        return {"kind": kind, "authority": authority, "action_class": action_class,
                "proposer_person_id": person_ids[proposer], "approver_person_id": person_ids[approver],
                "at_utc": at_utc, "reason_class": reason}

    in_lab_vacancy = _later(_midnight(_LAB_VACANT_FROM), 9 * 24 + 9)
    attempts = [
        crossing("dhutchins", "email", "finance", "2026-05-06T16:00:00.000000Z", "CONTRACTOR_DENY_WINS_OVER_ALLOW"),
        crossing("yprice", "tar_p6", "commercial", "2027-04-12T18:45:00.000000Z", "CONTRACTOR_NO_GRANT"),
        # A trader is in no role that the credit policy names.
        approval("WRONG_ROLE_APPROVAL", "APPROVE_ACTION", "CREDIT_LIMIT_OVERRIDE", "nokafor", "erostova",
                 "2026-06-15T14:30:00.000000Z", "APPROVER_ROLE_NOT_NAMED_BY_POLICY"),
        # The acting line points at the operations manager, who is outside Lab and Quality.
        approval("WRONG_ROLE_APPROVAL", "ISSUE_RELEASE_AUTHORIZATION", None, "pnair-sched", "vsolis",
                 in_lab_vacancy, "LINE_MANAGER_OUTSIDE_LAB_AND_QUALITY"),
        approval("SELF_APPROVAL", "APPROVE_ACTION", "CREDIT_LIMIT_OVERRIDE", "rcho", "rcho",
                 "2026-10-14T15:00:00.000000Z", "DUAL_HATTED_PROPOSER_IS_APPROVER"),
        approval("SELF_APPROVAL", "ISSUE_RELEASE_AUTHORIZATION", None, "spatel", "spatel",
                 _later(in_lab_vacancy, 1), "REQUESTER_IS_ISSUER"),
    ]
    for index, attempt in enumerate(attempts, 1):
        attempt.update({"attempt_id": f"UA-{index:02d}", "expected_decision": "DENY"})

    steward = person_ids["ralvarez"]
    return {
        "schema_version": "2.0.0", "slice_id": "workforce_v2", "slice_version": SLICE_VERSION,
        "generator": {"module": "generators/workforce_v2.py", "seed": SEED},
        "provenance_class": "SYNTHETIC",
        "world_window": {"opens_at_utc": cal.WORLD_OPEN_UTC, "ends_at_utc": cal.WORLD_END_UTC},
        "standards": {"org": ORG_IRI, "party": PARTY_IRI, "design_time_raci": ORGM_IRI + "ResponsibilityAssignment"},
        "governance": {
            "real_repository_identity_steward": "OWNER_PENDING",
            "adr_0056_ownership": "OWNER_PENDING",
            "simulation_identity_steward": {
                "label": "SYNTHETIC Site Identity Steward", "role_name": "IDENTITY_STEWARD",
                "person_id": steward, "provenance_class": "SYNTHETIC",
            },
        },
        "organizations": organizations, "org_units": org_units, "roles": roles, "positions": positions,
        "persons": persons, "assignments": assignments, "reporting_lines": reporting_lines,
        "delegations": delegations, "shift_roster": shift_roster, "authority_policies": policies,
        "source_user_identities": identities,
        "craft_daily_caps": dict(CRAFT_DAILY_CAPS),
        "access_grants": grants,
        "messiness": {
            "delegations": delegation_cases,
            "dst_shift_days": [row["shift_start_day"] for row in dst_shifts],
            "access_grants": grant_cases,
            "deny_over_allow": {"deny_grant_id": contractor_finance_deny, "allow_grant_id": mistaken_allow},
            "unauthorized_attempts": attempts,
            "recycled_logins": recycled_cases,
            "orphan_handles": orphan_handles,
            "dual_hatted": [
                {"person_id": person_ids["rcho"], "position_ids": [position_ids["FC"], position_ids["CRM"]]},
                {"person_id": person_ids["ralvarez"], "position_ids": [position_ids["VCO"], position_ids["IDS"]]},
            ],
            "vacant_seat": {
                "position_id": position_ids["LABSUP"],
                "vacant_from_utc": _midnight(_LAB_VACANT_FROM), "vacant_until_utc": _midnight(_LAB_VACANT_UNTIL),
                "days": (_LAB_VACANT_UNTIL - _LAB_VACANT_FROM).days, "acting_reporting_line_id": acting_line_id,
            },
            "same_name_people": [
                {"display_name": "Priya Nair", "person_ids": sorted([person_ids["pnair-sched"], person_ids["pnair-psl"]])},
            ],
            "similar_name_people": [
                {"display_names": [names["hlindqvist"], names["hlind"]],
                 "person_ids": [person_ids["hlindqvist"], person_ids["hlind"]]},
            ],
        },
    }



def render(slice_data: dict[str, Any]) -> str:
    return json.dumps(slice_data, indent=1, ensure_ascii=True) + "\n"


def main(argv: list[str]) -> int:
    text = render(build_slice())
    if argv == ["--write"]:
        FIXTURE_PATH.write_text(text, encoding="utf-8")
        print(f"Wrote {FIXTURE_PATH.relative_to(REPO_ROOT).as_posix()}")
        return 0
    if argv == ["--check"]:
        if not FIXTURE_PATH.is_file() or FIXTURE_PATH.read_text(encoding="utf-8") != text:
            print(f"DRIFT {FIXTURE_PATH.relative_to(REPO_ROOT).as_posix()}: run generators/workforce_v2.py --write")
            return 1
        print(f"ok  {FIXTURE_PATH.relative_to(REPO_ROOT).as_posix()}")
        return 0
    print("usage: workforce_v2.py --write | --check", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
