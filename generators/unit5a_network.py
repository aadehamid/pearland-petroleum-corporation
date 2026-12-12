"""Publish a synthetic, role-scoped shift network alongside the unchanged Unit 5A issue."""

from __future__ import annotations

import argparse
from pathlib import Path

from evaluations.v2_boundary_audit import scan_observable_bytes_v2
from generators.unit5a_cpm import capacity_gaps, solve
from generators.unit5a_review import (
    BASELINE,
    CALENDAR,
    DATA_DATE,
    EVENT,
    REVISION,
    RT_CALENDAR,
    SCHEDULER,
)
from generators.unit5a_v2_domain_bundle import (
    _canonical_json,
    _sha256_bytes,
    record_delivery,
    verify_unit5a_v2_bundle,
)

SOURCE_SHA256 = "d70af85c778bf8abba2f51b7c24142bec1425535a77472338b44dcda52d8ae51"

# The lead scheduler's scenario. Each link has a reason independent of date order.
# SS on early work fronts covers preparation only. No link is a field release.
_LINKS = (
    (10, 20, "SS", 2, "Stage the feed surge crew during the unit sweep."),
    (10, 30, "SS", 3, "Stage reactor and exchanger crews during the last planned sweep shift."),
    (10, 40, "SS", 3, "Prepare the heater work front during the sweep. Reconcile the boundary."),
    (10, 50, "FS", 0, "Wait for the unit sweep. Reconcile the separator boundary."),
    (10, 60, "FS", 0, "Wait for the unit sweep. Reconcile the compressor boundary."),
    (10, 70, "FS", 0, "Wait for the unit sweep before stripper preparation."),
    (30, 80, "SS", 2, "Plan shared scaffold staging after reactor area preparation starts."),
    (30, 90, "FS", 0, "Check the guard reactor boundary before the catalyst campaign."),
    (30, 100, "FS", 0, "Check the main reactor boundary before the catalyst campaign."),
    (80, 90, "SS", 2, "Reserve the first section of the shared scaffold for reactor access."),
    (80, 100, "SS", 2, "Reserve the first section of the shared scaffold for reactor access."),
    (100, 110, "FS", 0, "Inspect the main reactor after catalyst removal."),
    (110, 120, "FS", 0, "Allow for inspection and repairs before reload."),
    (30, 130, "FS", 0, "Check the exchanger work front before the bundle pull."),
    (80, 130, "FS", 0, "Plan full access before bringing in the bundle crane."),
    (130, 140, "FS", 0, "The inspection requires the removed bundle."),
    (130, 150, "SS", 1, "Stagger access to adjacent exchangers after the first crane shift."),
    (140, 160, "FS", 0, "Complete the bundle inspection and repair before return."),
    (40, 170, "FS", 0, "Confirm the heater work front. The envelope discrepancy remains open."),
    (170, 180, "FS", 0, "Inspect the heater before planning the repair."),
    (60, 190, "FS", 1, "Reserve one shift for compressor handover and review of the boundary."),
    (70, 200, "FS", 3, "Reserve three shifts for stripper access and trade staging."),
    (140, 210, "SS", 4, "Allow four shifts to identify exchanger joints for the night review."),
    (180, 210, "SS", 2, "Allow two shifts to identify heater joints for the night review."),
    (50, 220, "FS", 5, "Allow five shifts for cooler access staging and boundary review."),
    (30, 230, "FS", 0, "Include the reactor work front in the valve campaign review."),
    (50, 230, "FS", 0, "Include the separator work front in the valve campaign review."),
    (70, 230, "FS", 7, "Reserve seven shifts for the shared valve bench campaign to mobilize."),
    *((n, 240, "FS", 0, "Include this work front in mechanical completion walkdowns.")
      for n in (20, 90, 120, 150, 160, 180, 190, 200, 210, 220, 230)),
    (240, 250, "FS", 0, "Close the mechanical completion review before reinstatement."),
    (250, 260, "FS", 0, "Collect reinstatement evidence for the final Operations review."),
)

# The activity work front and the published object must cover the same area.
_RESOURCES = {
    80: ["SCF-5A-01"], 90: ["SCF-5A-01"], 100: ["SCF-5A-01"],
    110: ["SCF-5A-01"], 120: ["SCF-5A-01"],
    130: ["CR-5A-01", "LAY-5A-01"], 140: ["LAY-5A-01"], 150: ["SCF-5A-01"],
    160: ["CR-5A-01", "LAY-5A-01"], 200: ["CR-5A-02"], 210: ["RT-ZONE-5A-01"],
}


def _id(n: int) -> str:
    return f"ACT-5A-{n:03d}"


def _link(u, v, kind, lag, reason):
    link = {"predecessor": _id(u), "successor": _id(v), "kind": kind, "lag": lag, "reason": reason}
    if u == 80 and kind == "SS":
        link["required_person_shifts"] = 32
    return link


def _task(activity, night_id):
    key = activity["activity_id"]
    number = int(key.split("-")[-1])
    people = activity["headcount_per_shift"]
    rotations = ("night",) if key == night_id else ("day", "night")
    count = 4 if number == 80 else 1
    assignments = [{"crew_id": f"U5A-{number:03d}-{pattern[0].upper()}{seq}",
                    "trade": activity["primary_craft"], "rotation": pattern, "people": people // count}
                   for pattern in rotations for seq in range(1, count + 1)]
    task = {
        "activity_id": key, "assignments": assignments, "resources": _RESOURCES.get(number, []),
        "calendar_id": RT_CALENDAR if key == night_id else CALENDAR,
        "not_before_shift": 9 if number == 170 else 1,
    }
    if number == 170:
        task["constraint"] = "The heater inspection service first mobilizes on shift 9."
    if number == 80:
        task["reduced_coverage"] = {
            "crews_per_shift": count, "people_per_crew": people // count,
            "basis": "Fixed effort. Each complete crew adds the same output. No backfill or overtime.",
        }
    return task


def _require(valid, reason):
    if not valid:
        raise ValueError(f"Invalid Unit 5A network: {reason}")


def _check_plan(doc: dict, plan: dict, people: dict) -> list[dict]:
    """Prove both schedules, including shift parity, assignments and inherited constraints."""
    _require(doc["source_manifest_sha256"] == SOURCE_SHA256 and doc["baseline_id"] == plan["baseline_id"] == BASELINE
             and doc["event_id"] == plan["event_id"] == EVENT
             and doc["evidence_revision"] == plan["evidence_revision"] == REVISION
             and doc["published_at_utc"] == doc["schedule_at_utc"] == plan["published_at_utc"] == DATA_DATE
             and doc["people_at_utc"] == people["published_at_utc"] <= DATA_DATE, "source issue")
    _require(doc["owner_role"] == SCHEDULER and any(r["role"] == SCHEDULER for r in people["authorities"])
             and doc["release_authority"] is None, "planning authority")
    _require(doc["start_activity"] == _id(10) and doc["handback_activity"] == _id(260)
             and doc["classification"] == "SCENARIO_ASSUMPTION" and doc["provenance"] == "SYNTHETIC",
             "purpose and endpoints")
    _require(doc["calendar_steps"] == {c["calendar_id"]: 2 // c["shifts_per_day"] for c in plan["calendars"]},
             "calendars")
    review, = plan["shift_reviews"]
    resources = {r["object_id"]: r for r in plan["logistics_objects"]}
    rows = {a["activity_id"]: a for a in plan["activities"]}
    _require(set(rows) == {t["activity_id"] for t in doc["tasks"]}, "activity coverage")
    crews = set()
    for task in doc["tasks"]:
        row = rows[task["activity_id"]]
        _require(type(task["not_before_shift"]) is int and task["not_before_shift"] >= 1
                 and (task["not_before_shift"] == 1 or task.get("constraint")), "start constraint")
        _require(task["calendar_id"] == (review["activity_calendar_id"] if row["activity_id"] == review["activity_id"]
                                         else plan["calendar_id"]), "activity calendar")
        _require(all(r in resources and row["area"] in resources[r]["affected_areas"] for r in task["resources"]),
                 "resource area")
        totals = {"day": 0, "night": 0}
        for a in task["assignments"]:
            _require(a["crew_id"] not in crews and a["rotation"] in totals and type(a["people"]) is int
                     and a["people"] > 0 and a["trade"] == row["primary_craft"]
                     and a["trade"] in people["craft_daily_caps"], "crew identity, role or size")
            crews.add(a["crew_id"])
            totals[a["rotation"]] += a["people"]
        n = row["headcount_per_shift"]
        _require(totals == {"day": 0 if task["calendar_id"] == RT_CALENDAR else n, "night": n}, "shift coverage")
        rule = task.get("reduced_coverage")
        if rule:
            _require(rule["crews_per_shift"] * rule["people_per_crew"] == n
                     and all(a["people"] == rule["people_per_crew"] for a in task["assignments"]),
                     "productivity basis")

    for link in doc["links"]:
        threshold = link.get("required_person_shifts")
        if threshold is not None:
            _require(link["kind"] == "SS" and type(threshold) is int and threshold > 0, "partial handoff")
    current = solve(doc, plan["activities"])
    for basis, windows in (("baseline", solve(doc, plan["activities"], basis="baseline")), ("current", current)):
        for key, slot in windows.items():
            row = rows[key]
            _require((slot.first, slot.last) == (row[basis + "_start_shift"], row[basis + "_finish_shift"])
                     and (slot.float_shifts == 0) == row["is_critical"], f"{basis} {key}")
        _require(list(windows[review["activity_id"]].load) == review["active_shifts"], "night schedule")
        for task in doc["tasks"]:
            slot = windows[task["activity_id"]]
            for resource in task["resources"]:
                r = resources[resource]
                _require(r["active_start_shift"] <= slot.first <= slot.last <= r["active_end_shift"], "resource dates")
    return capacity_gaps(current, plan["activities"], people["craft_daily_caps"], plan["total_shifts"])


def validate(doc: dict, plan: dict, people: dict) -> None:
    _require(doc["coverage_gaps"] == _check_plan(doc, plan, people), "unfilled person-shifts")


def build(source: Path) -> dict:
    docs = verify_unit5a_v2_bundle(source, expected_manifest_sha256=SOURCE_SHA256,
                                  scan_hidden_canaries=False)["verified_docs"]
    plan = docs["schedule/unit5a-p6-baseline.json"]
    people = docs["people/unit5a-epg-roles.json"]
    review, = plan["shift_reviews"]
    roles = sorted(set.intersection(*(set(row["allowed_roles"]) for row in
                     (people, plan, review, *plan["activities"], *plan["logistics_objects"]))))
    batches = {}
    record_delivery(batches, "network", DATA_DATE, roles)
    doc = {
        "id": "U5A-NET-01", "event_id": EVENT, "baseline_id": BASELINE, "evidence_revision": REVISION,
        "provenance": "SYNTHETIC", "classification": "SCENARIO_ASSUMPTION",
        "source_manifest_sha256": SOURCE_SHA256, "owner_role": SCHEDULER, "release_authority": None,
        "published_at_utc": DATA_DATE, "schedule_at_utc": plan["published_at_utc"],
        "people_at_utc": people["published_at_utc"], "deliveries": {"network": batches}, "allowed_roles": roles,
        "start_activity": _id(10), "handback_activity": _id(260),
        "calendar_steps": {CALENDAR: 1, RT_CALENDAR: 2},
        "crew_basis": "Each ID covers a planned trade position or team on one rotation. Staffing remains unconfirmed.",
        "logic_basis": "Lags use elapsed shifts. Operations must review every partial handoff and boundary.",
        "links": [_link(*link) for link in _LINKS],
        "tasks": [_task(a, review["activity_id"]) for a in plan["activities"]],
    }
    doc["coverage_gaps"] = _check_plan(doc, plan, people)
    return doc


def publish(source: Path, output: Path) -> str:
    if output.resolve().is_relative_to(source.resolve()):
        raise ValueError("Keep the sealed Unit 5A source unchanged")
    raw = _canonical_json(build(source)).encode()
    if scan_observable_bytes_v2(raw):
        raise ValueError("Unit 5A network failed the observable boundary check")
    with output.open("xb") as f:
        f.write(raw)
    return _sha256_bytes(raw)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(publish(args.source, args.output))
