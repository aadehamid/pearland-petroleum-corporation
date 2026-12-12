"""Unit 5A planning records. Keep publication, work scope and approval independent.

These records belong to the two existing observable projections. Page references
use the logical publication clock of the locked Unit 5A context catalog.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from generators.unit5a_access import REVISION
from generators.unit5a_plant_spec import ENVELOPE_BLOCK_VALVE_SPECS

Row = dict[str, Any]
EVENT = "TAR-5A-2028"
CALENDAR = "CAL-5A-24X7"
RT_CALENDAR = "CAL-5A-NIGHT-RT"
SHIFT_HOURS = 12
START = "2028-05-01T06:00:00Z"
END = "2028-05-29T06:00:00Z"
DATA_DATE = "2028-03-15T00:00:00Z"
BASELINE = "BL-TAR-5A-2028-REV1"
ORDER = "WO-5A-2028-0147"
PACK = "WP-5A-E5101B-REV1"
INSPECTION = "Lead Inspection Engineer"
OPERATIONS = "Area Operations Authority"
SAFETY = "Process Safety Lead"
SCHEDULER = "Lead Scheduler"
MATERIALS = "Materials & Logistics Lead"
MANAGER = "TAR Manager"
MANAGER_NAME = "Elena Vance (Synthetic)"
SPARE = "RSV-5A-0147-01"
# Intersection of the ERP grants and the supporting document grants.
DOCUMENT_ROLES = ("Planner", "Operator", "Shift Supervisor", "Risk Analyst", "Auditor")

# DOC-PDF-04, pp. 1-2. The first repair is on a line, not on the exchanger shell.
_REPAIRS = [
    (157, "510-P-0412", "Transfer line clamp", "Replace the thinned spool and record weld examination."),
    (147, "E-5101B", "Shell inlet injection clamp", "Record permanent flange restoration and test evidence."),
    (16, "E-5104", "16 temporary tube plugs", "Replace plugged tubes and document the pressure test."),
    (160, "H-5101", "North convection patch", "Record the permanent refractory rebuild."),
    (53, "C-5101", "Tray clip and weld box clamp", "Document tray clip replacement and permanent repair."),
    (58, "D-5102", "Boot drain composite wrap", "Document the engineered permanent repair."),
    (77, "K-5101", "Suction drain clamp", "Record permanent restoration at overhaul."),
    (36, "A-5101", "Bay 2 header seal injection", "Record permanent header seal repair."),
]

# DOC-PDF-05, p. 2. Each row describes a pair to review, never an approved merge.
_PAIRS = [
    ("A-5101", 34, 35), ("C-5101", 53, 54), ("C-5102", 56, 57),
    ("D-5102", 58, 59), ("E-5101B", 15, 21), ("E-5102", 18, 27),
    ("E-5103", 19, 28), ("E-5104", 16, 20), ("H-5101", 42, 43),
]
_BANK = ["E-5101A", "E-5101B", "E-5101C"]
# Scope labels and dated allowances come from pp. 2-3. Coverage expands each
# named structure into its users in this revision of the planning register.
_SCAFFOLDS = [
    ("Reactor top heads", ["R-5101", "R-5102"], 1450),
    ("Stripper upper manways", ["C-5101", "E-5103"], 1120),
    ("Air cooler header boxes", ["A-5101"], 980),
    ("Feed/effluent exchanger bank", _BANK, 1260),
    ("Charge heater convection deck", ["H-5101"], 890),
    ("Separator platforms", ["D-5102", "D-5103"], 740),
    ("Amine scrubber manways", ["C-5102", "D-5104"], 680),
]
_ACCESS = [
    ("Exchanger crane pad", [*_BANK, "E-5102", "E-5104"], 1620),
    ("Reactor catalyst crane and hopper", ["R-5101", "R-5102"], 1380),
    ("Compressor overhead rigging", ["K-5101", "KT-5101", "K-5102A", "K-5102B"], 940),
]
_ISOLATIONS = {
    "ENV-510-01": ("Feed", 576), "ENV-510-02": ("HP reaction loop", 1548),
    "ENV-510-03": ("Recycle gas", 648), "ENV-510-04": ("Makeup gas", 504),
    "ENV-510-05": ("LP separation", 432), "ENV-510-06": ("Stripper", 936),
}


def _request(number: int) -> str:
    return f"WR-5A-{number:04d}"


def _record(kind: str, identifier: str, owner: str, published: str, *,
            effective: str | None = None, **fields: Any) -> Row:
    return {
        "kind": kind, "record_id": identifier, "revision": 1, "event_id": EVENT,
        "provenance": "SYNTHETIC", "owner_role": owner, "allowed_roles": list(DOCUMENT_ROLES),
        "effective_at_utc": effective or published, "published_at_utc": published, **fields,
    }


def _obligations(master: Row) -> Row:
    lines = {r["line_number"]: r["parent_equipment"] for r in master["piping_segments"]}
    return _record(
        "repairs", "REG-5A-2025-TR", MANAGER, "2025-05-15T15:00:00Z",
        effective="2025-05-15T14:00:00Z", source_id="DOC-PDF-04", prior_event_id="TAR-5A-2025",
        entries=[{
            "repair_id": f"TR-510-{i:02d}", "request_id": _request(number),
            "equipment_tag": lines.get(tag, tag), "affected_item": tag, "condition": issue,
            "closure_requirement": action, "page": 1 if i <= 3 else 2,
            "installed_date": None, "closed_by": None, "disposition_id": None,
        } for i, (number, tag, issue, action) in enumerate(_REPAIRS, 1)],
        disposition_page=2, authority=MANAGER, technical_custodian=INSPECTION, amendments=[],
    )


def _board() -> Row:
    allocations = []
    for kind, prefix, page, entries, rate in [
        ("scaffold", "SCAF", 2, _SCAFFOLDS, 195), ("access", "ACC", 3, _ACCESS, 275),
    ]:
        for i, (name, tags, hours) in enumerate(entries, 1):
            allocations.append({
                "id": f"CL-{prefix}-{i:02d}", "kind": kind, "name": name, "equipment_tags": list(tags),
                "hours": hours, "cost_usd": hours * rate, "rate_usd_h": rate, "page": page,
            })
    for envelope, valves in ENVELOPE_BLOCK_VALVE_SPECS:
        name, hours = _ISOLATIONS[envelope]
        allocations.append({
            "id": envelope, "kind": "isolation", "name": name,
            "equipment_tags": sorted({v[1] for v in valves}), "boundary_valves": len(valves),
            "hours": hours, "cost_usd": 225 * hours, "rate_usd_h": 225,
            "page": 2 if envelope <= "ENV-510-03" else 3,
        })
    return _record(
        "board", "DRB-5A-2027-11", MANAGER, "2027-11-05T19:00:00Z",
        effective="2027-11-05T18:00:00Z", source_id="DOC-PDF-05",
        basis="Shared planning allocation per setup", allocations=allocations,
        duplicates=[{
            "id": f"DUP-{i:02d}", "equipment_tag": tag, "page": 2,
            "request_ids": [_request(a), _request(b)], "decision": None,
        } for i, (tag, a, b) in enumerate(_PAIRS, 1)],
        worked_example={
            "page": 4, "reference": "CR-5A-LIVE-N3", "status": "illustration_only",
            "direct_hours": 140, "direct_cost_usd": 32900, "shared_hours": 420,
        },
    )


def _estimate_basis() -> Row:
    # The original workshop envelope is a cost challenge. Daily headcounts
    # cannot establish event capacity without crew commitments and productive time.
    trades = [
        ("boilermaker", 235, 14000, "boilermaker"),
        ("pipefitter", 225, 12000, "pipefitter"),
        ("scaffolder", 195, 6500, "scaffolder"),
        ("millwright", 245, 4500, "millwright"),
        ("instrument_tech", 240, 4000, "e_and_i"),
        ("inspector_nde", 260, 3500, "inspector"),
        ("crane_rigging", 275, 2500, None),
        ("catalyst_specialist", 295, 3000, None),
    ]
    return _record(
        "estimate_basis", "EST-5A-2028-01", MANAGER, "2027-04-01T00:00:00Z",
        authority="planning_only", budget_usd=22000000, currency="USD", calendar_id=CALENDAR,
        capacity_basis="workshop_stress_test", source="Unit 5A original frozen work list exercise",
        basis="Test direct hours and one charge per active setup against each craft limit. "
              "The separate $22 million budget can pass while crafts exceed their limits.",
        productive_hours_per_person=None, crew_commitments=None, financial_approval=None,
        daily_trade_basis="Related trade only. No conversion to productive availability.",
        crafts=[{"craft": name, "rate_usd_h": rate, "event_hours": hours, "daily_trade": daily}
                for name, rate, hours, daily in trades],
    )


def _order(master: Row) -> Row:
    asset = next(e for e in master["major_equipment"] if e["tag"] == "E-5101B")
    return _record(
        "work_order", ORDER, INSPECTION, "2028-02-01T00:00:00Z",
        equipment_tag=asset["tag"], functional_location=asset["functional_location"],
        revision_id=PACK, request_ids=[_request(147)], relationship="pending_planner_confirmation",
        status="approved_for_planning", release_authority=None,
        approved_by=MANAGER_NAME, approval_role=MANAGER, approved_at_utc="2028-02-01T00:00:00Z",
        approval_scope="Prepare this revision and plan spare availability only.",
        spare_requirement={
            "id": SPARE, "step_id": "S30", "item_code": "REFA-U5A-MAT-002",
            "use": "availability_only", "installation_disposition_id": None,
            "reason": "Have a spare available for reinstatement if inspection finds tube damage. "
                      "Installation requires a separate inspection disposition and scope approval.",
        },
        previous_pack_id="WP-5A-E5101B-2025", repair_id="TR-510-02",
        drawing={"sheet": asset["sheet"], "revision": "1"},
        procedure={"id": "PPC-5A-EX-014", "revision": "2", "title": "Exchanger inspection and restoration review"},
        moc={"screening": "pending", "owner_role": SAFETY, "decision_id": None},
        steps=[
            {"step_id": "S10", "title": "Reconcile the shell inlet repair with the bundle scope",
             "basis": ["drawing", "repair"], "hold": True, "owner_role": OPERATIONS,
             "evidence": "Confirmed tag, approved work boundary, isolation and access review"},
            {"step_id": "S20", "title": "Review tube and baffle corrosion before reinstatement",
             "basis": ["drawing", "procedure", "finding"], "hold": True, "owner_role": INSPECTION,
             "evidence": "Inspection report and signed disposition of findings"},
            {"step_id": "S30", "title": "Check permanent restoration of the shell inlet",
             "basis": ["drawing", "procedure", "repair"], "hold": True, "owner_role": INSPECTION,
             "evidence": "Flange restoration, test record and repair closure reference"},
        ],
        finding={"actual_id": "ACT-2025-04", "step_id": "S20", "decision": "adopted",
                 "decision_role": INSPECTION, "adopted_in": PACK, "comparable_outcome_id": None,
                 "change": "Add tube and baffle condition to the inspection hold point."},
    )


def _shift_start(shift: int) -> str:
    instant = datetime.fromisoformat(START.replace("Z", "+00:00")) + timedelta(hours=SHIFT_HOURS * (shift - 1))
    return instant.strftime("%Y-%m-%dT%H:%M:%SZ")


def _materials(orders: list[Row], items: list[Row]) -> Row:
    by_code = {r["item_code"]: r for r in items}
    by_po = {r["po_number"]: r for r in orders}
    lines = []
    for number, shift, step, required, stocked in [
        ("PO-REF-A-2027-0104", 33, "S30", True, 0),
        ("PO-REF-A-2028-0149", 20, "S20", False, 1),
    ]:
        po = by_po[number]
        item = by_code[po["item_code"]]
        lines.append({
            "po_number": number, "item_code": item["item_code"], "name": item["item_name"],
            "step_id": step, "basis_id": SPARE if required else None, "required": required, "quantity": 1, "unit": item["stock_uom"],
            "reserved_qty": stocked, "received_qty": stocked, "staged_qty": stocked,
            "location": po["warehouse"], "promise_at_utc": po["promised_eta_utc"],
            "need_at_utc": _shift_start(shift), "source": "purchase_order", "substitution_approval": None,
        })
    return _record("materials", "KIT-5A-0147-01", MATERIALS, "2028-03-20T00:00:00Z",
                   order_id=ORDER, revision_id=PACK, lines=lines)


def _drills() -> Row:
    return _record(
        "drills", "EX-5A-PLANNING-01", MANAGER, "2028-03-20T00:00:00Z",
        scope="separate_exercise",
        setup={
            "id": "EX-5A-ACCESS-01", "name": "Optional exchanger bay survey access",
            "basis": "One independent eight-hour survey platform setup for a three-person scaffold crew",
            "hours": 24, "rate_usd_h": 195, "cost_usd": 4680,
            "users": [{"id": f"EX-5A-JOB-{i}", "equipment_tag": tag, "mandatory": False}
                      for i, tag in enumerate(("E-5101A", "E-5101C"), 1)],
        },
        tag_cases=[
            {"id": "EX-5A-TAG-1", "title": "Check tubes", "equipment_text": "Feed/effluent exchanger bank", "area": "510-C"},
            {"id": "EX-5A-TAG-2", "title": "Check tubes", "equipment_text": "Middle shell of the feed/effluent bank", "area": "510-C"},
            {"id": "EX-5A-TAG-3", "title": "Check tubes", "equipment_text": "E-4101B", "area": "510-C"},
            {"id": "EX-5A-TAG-4", "title": "Check tubes", "equipment_text": "E-5099", "area": "510-C"},
            {"id": "EX-5A-TAG-5", "title": "Check tubes", "equipment_text": "E-5101C, middle shell", "area": "510-C"},
        ],
    )


def review_records(master: Row, orders: list[Row], items: list[Row]) -> list[Row]:
    return [
        _obligations(master),
        _record("calendar", "CAL-5A-2028-REV1", SCHEDULER, "2027-04-01T00:00:00Z",
                calendar_id=CALENDAR, timezone="UTC", window_start_utc=START, window_end_utc=END,
                freeze_target_utc="2028-03-15T23:59:59Z", actual_freeze_utc=None,
                supersedes={"planned_start": "2028-10-01", "freeze_target": "2027-10-01"}),
        _estimate_basis(),
        _record("challenge", "DRB-5A-0171", MANAGER, "2027-09-17T16:30:00Z",
                effective="2027-09-17T15:30:00Z", source_id="DOC-PDF-02", page=3,
                request_id=_request(171), equipment_tag="E-5101C", decision=None,
                reason="Discretionary scope with high inspection risk and a reliability driver",
                required_review="Explicit decision by the decision review board", valid_until_utc=START),
        _board(), _order(master),
        _record("assignments", "LINK-5A-0147-01", SCHEDULER, DATA_DATE,
                order_id=ORDER, revision_id=PACK, baseline_id=BASELINE, links=[
                    {"step_id": "S10", "activity_id": "ACT-5A-130", "purpose": "Bundle pull"},
                    {"step_id": "S20", "activity_id": "ACT-5A-140", "purpose": "Inspection and disposition",
                     "method_review": {"status": "unresolved", "owner_role": INSPECTION,
                                       "issue": "Reconcile the request for eddy current testing with the "
                                                "IRIS and weld overlay activity. No overlay is authorized."}},
                    {"step_id": "S30", "activity_id": "ACT-5A-160", "purpose": "Reinstatement"},
                ]),
        _materials(orders, items), _drills(),
    ]


HEADER_FIELDS = (
    "baseline_id", "calendar_id", "calendars", "event_id", "unit_id", "site_code",
    "provenance", "timestamp_basis", "data_date_utc", "published_at_utc", "evidence_revision",
    "window_start_utc", "window_end_utc", "total_shifts", "shift_hours", "allowed_roles",
)
_AREAS = {
    "RT-ZONE-5A-01": ("510-C", "510-D"), "CR-5A-01": ("510-B", "510-C"),
    "SCF-5A-01": ("510-B", "510-C"),
}


def _intersections(schedule: Row, zone: Row, source: str) -> list[Row]:
    overlaps = []
    for activity in schedule["activities"]:
        aid = activity["activity_id"]
        if aid == source or activity["area"] not in zone["affected_areas"]:
            continue
        start = max(activity["current_start_shift"], zone["active_start_shift"])
        end = min(activity["current_finish_shift"], zone["active_end_shift"])
        if start <= end:
            permits = [p["permit_id"] for p in schedule["permits"]
                       if p["activity_id"] == aid and p["start_shift"] <= end and p["end_shift"] >= start]
            overlaps.append({"activity_id": aid, "area": activity["area"], "start_shift": start,
                             "end_shift": end, "permit_ids": permits})
    return overlaps


def enrich_schedule(schedule: Row, roles: list[str]) -> None:
    """Add planning relationships. A P6 label cannot change an isolation boundary."""
    for resource in schedule["logistics_objects"]:
        resource["affected_areas"] = list(_AREAS.get(resource["object_id"], (resource["area"],)))
    # The existing schedule uses work-front names for these three envelope IDs
    # that do not agree with the names in the issued valve register.
    conflicts = {"ACT-5A-040": "ENV-510-03", "ACT-5A-050": "ENV-510-04", "ACT-5A-060": "ENV-510-05"}
    for activity in schedule["activities"]:
        key = conflicts.get(activity["activity_id"])
        if key:
            activity["boundary_review"] = {
                "envelope_id": key, "register_scope": _ISOLATIONS[key][0],
                "owner_role": OPERATIONS, "status": "reconcile_before_use",
            }
    zone = next(o for o in schedule["logistics_objects"] if o["type"] == "radiography_exclusion")
    permit = next(p for p in schedule["permits"] if p["permit_type"] == "radiography")
    start, end = zone["active_start_shift"], zone["active_end_shift"]
    transfers = ["ACT-5A-130", "ACT-5A-160"]
    overlaps = _intersections(schedule, zone, permit["activity_id"])
    next_move = min((a["current_start_shift"] for a in schedule["activities"]
                     if a["activity_id"] in transfers and a["current_start_shift"] > end), default=None)
    review = _record(
        "shift_review", "SIMOPS-5A-01", OPERATIONS, DATA_DATE,
        baseline_id=BASELINE, calendar_id=CALENDAR, status="review_required",
        start_shift=start, end_shift=end, affected_areas=list(zone["affected_areas"]),
        activity_calendar_id=RT_CALENDAR, active_shifts=[i for i in range(start, end + 1) if i % 2 == 0],
        overlaps=overlaps,
        resource_id=zone["object_id"], activity_id=permit["activity_id"], permit_id=permit["permit_id"],
        expires_at_utc=_shift_start(zone["active_end_shift"] + 1),
        reviewers=[OPERATIONS, SAFETY], clearance=None, reviewed_by=None, reviewed_at_utc=None,
        invalidate_on=["baseline", "resource window", "permit", "route"],
        route={
            "route_id": "PATH-5A-01", "from": "CR-5A-01", "to": "LAY-5A-01",
            "activity_ids": transfers, "next_transfer_shift": next_move,
            "overlapping_activity_ids": [o["activity_id"] for o in overlaps if o["activity_id"] in transfers],
            "subject": "Exchanger bundle transfer", "alternate": None,
            "geometry": {"status": "unverified", "coordinate_system": None, "bundle_length_m": None,
                         "pull_direction": None, "surveyed_obstacles": None, "clearance_envelope": None},
            "restriction": "Recheck access with Operations if either move shifts into the review window.",
        },
    )
    review["allowed_roles"] = list(roles)
    schedule.update({
        "evidence_revision": REVISION, "event_id": EVENT, "calendar_id": CALENDAR,
        "baseline_id": BASELINE, "data_date_utc": DATA_DATE, "published_at_utc": DATA_DATE,
        "window_start_utc": START, "window_end_utc": END, "allowed_roles": list(roles),
        "shift_reviews": [review],
    })


def validate_review(erp: Row, schedule: Row, people: Row, master: Row) -> None:
    """Check cross-file references and time windows, including the authored source itself."""
    def require(ok: bool, problem: str) -> None:
        if not ok:
            raise ValueError(f"Invalid Unit 5A review evidence: {problem}")

    rows = {r["kind"]: r for r in erp["review_records"]}
    authorities = {p["role"] for p in people["authorities"]}
    equipment = {e["tag"]: e for e in master["major_equipment"]}
    require(all(r["owner_role"] in authorities for r in rows.values()), "unknown owner")
    require(all(r["effective_at_utc"] <= r["published_at_utc"] for r in rows.values()), "publication")
    require(all(r["equipment_tag"] in equipment for r in rows["repairs"]["entries"]), "repair tag")
    require(all(t["daily_trade"] is None or t["daily_trade"] in people["craft_daily_caps"]
                for t in rows["estimate_basis"]["crafts"]), "trade reference")
    allocations = rows["board"]["allocations"]
    require(all(set(a["equipment_tags"]) <= equipment.keys() for a in allocations), "allocation coverage")
    require(sum(a["hours"] for a in allocations) == 15704 and
            sum(a["cost_usd"] for a in allocations) == 3516800, "minutes pp. 2-3")
    craft = {r["craft"]: r for r in rows["estimate_basis"]["crafts"]}
    require(sum(r["event_hours"] for r in craft.values()) == 50000 and
            sum(r["event_hours"] * r["rate_usd_h"] for r in craft.values()) == 11802500, "workshop capacity")
    for kind, trade, expected in [("scaffold", "scaffolder", 620), ("access", "crane_rigging", 1440)]:
        demand = sum(s["hours"] for s in allocations if s["kind"] == kind)
        require(demand - craft[trade]["event_hours"] == expected, "shared work above craft limit")
    order = rows["work_order"]
    require(any(p["role"] == order["approval_role"] and p["display_name"] == order["approved_by"]
                and p.get("can_approve_planning_order") is True for p in people["authorities"])
            and people["published_at_utc"] <= order["approved_at_utc"] <= order["published_at_utc"]
            and order["release_authority"] is None, "planning authority")
    spare = order["spare_requirement"]
    require(spare["use"] == "availability_only" and spare["installation_disposition_id"] is None
            and any(line["required"] and line["basis_id"] == spare["id"] and line["item_code"] == spare["item_code"]
                    and line["step_id"] == spare["step_id"] for line in rows["materials"]["lines"]), "spare basis")
    tag = order["equipment_tag"]
    require(equipment[tag]["sheet"] == order["drawing"]["sheet"], "drawing")
    require(any(r["repair_id"] == order["repair_id"] and r["equipment_tag"] == tag
                and r["request_id"] in order["request_ids"] for r in rows["repairs"]["entries"]), "repair link")
    require(any(r["actual_id"] == order["finding"]["actual_id"] and r["equipment_tag"] == tag
                and r["published_at_utc"] <= order["published_at_utc"]
                for r in erp["historical_actuals_2025"]), "finding")
    require(_shift_start(schedule["total_shifts"] + 1) == schedule["window_end_utc"], "calendar")
    require(all(schedule[k] == rows["calendar"][k] for k in
                ("calendar_id", "event_id", "window_start_utc", "window_end_utc")), "premise")
    activities = {a["activity_id"]: a for a in schedule["activities"]}
    steps = {s["step_id"] for s in order["steps"]}
    assigned = {link["step_id"]: activities.get(link["activity_id"]) for link in rows["assignments"]["links"]}
    require(steps == assigned.keys() and all(
        a and tag in a["equipment_tags"] and a["published_at_utc"] <= rows["assignments"]["published_at_utc"]
        for a in assigned.values()), "activity scope")
    pos = {po["po_number"]: po for po in erp["purchase_orders"]}
    for line in rows["materials"]["lines"]:
        po = pos[line["po_number"]]
        require(po["equipment_tag"] == tag and po["status_published_at_utc"] <= rows["materials"]["published_at_utc"]
                and (po["kitting_status"] == "Kitted") == (line["staged_qty"] == line["quantity"])
                and 0 <= line["staged_qty"] <= line["reserved_qty"] <= line["received_qty"] <= line["quantity"],
                "material status")
        require(line["need_at_utc"] == _shift_start(assigned[line["step_id"]]["current_start_shift"]), "need date")
    review, = schedule["shift_reviews"]
    route = review["route"]
    objects = {r["object_id"]: r for r in schedule["logistics_objects"]}
    require({route["from"], route["to"], review["resource_id"]} <= objects.keys(), "transfer route")
    require(set(route["activity_ids"]) <= {a["activity_id"] for a in assigned.values()}, "transfer assignment")
    zone = objects[review["resource_id"]]
    start, end = zone["active_start_shift"], zone["active_end_shift"]
    require((review["start_shift"], review["end_shift"], review["affected_areas"]) ==
            (start, end, zone["affected_areas"]) and review["expires_at_utc"] == _shift_start(end + 1)
            and review["calendar_id"] == CALENDAR and review["activity_calendar_id"] == RT_CALENDAR
            and review["active_shifts"] == [24, 26, 28], "exclusion review")
    require(review["overlaps"] == _intersections(schedule, zone, review["activity_id"]), "work overlap")
    transfers = [activities[key] for key in route["activity_ids"]]
    require(route["overlapping_activity_ids"] == [a["activity_id"] for a in transfers
            if a["current_finish_shift"] >= start and a["current_start_shift"] <= end], "route overlap")
    require(route["next_transfer_shift"] == min((a["current_start_shift"] for a in transfers
            if a["current_start_shift"] > end), default=None), "next transfer")
    require(set(review["reviewers"]) <= authorities and review["clearance"] is None, "clearance role")
    require(any(p["permit_id"] == review["permit_id"] and p["activity_id"] == review["activity_id"]
                for p in schedule["permits"]), "planned permit")
