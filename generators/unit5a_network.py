"""Publish a synthetic, role-scoped shift network alongside the unchanged Unit 5A issue."""

from __future__ import annotations

import argparse
from pathlib import Path

from evaluations.v2_boundary_audit import scan_observable_bytes_v2
from generators.unit5a_cpm import trial_input_digest
from generators.unit5a_network_access import SOURCE_SHA256, check_plan
from generators.unit5a_review import (
    BASELINE,
    CALENDAR,
    DATA_DATE,
    EVENT,
    OPERATIONS,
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

# The lead scheduler's scenario. Each link has a reason independent of date order.
# Preserve the source dates. Three overlaps require explicit Operations holds.
_LINKS = (
    (10, 20, "SS", 2, "Issued feed surge installation overlaps the sweep. Hold for Operations."),
    (10, 30, "SS", 3, "Issued reactor installation overlaps the sweep. Hold for Operations."),
    (10, 40, "SS", 3, "Issued heater installation overlaps the sweep. Hold for Operations and reconcile the boundary."),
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


def build(source: Path) -> dict:
    docs = verify_unit5a_v2_bundle(source, expected_manifest_sha256=SOURCE_SHA256,
                                  scan_hidden_canaries=True)["verified_docs"]
    plan = docs["schedule/unit5a-p6-baseline.json"]
    people = docs["people/unit5a-epg-roles.json"]
    review, = plan["shift_reviews"]
    roles = sorted(set.intersection(*(set(row["allowed_roles"]) for row in
                     (people, plan, review, *plan["activities"], *plan["permits"], *plan["logistics_objects"]))))
    batches = {}
    record_delivery(batches, "network", DATA_DATE, roles)
    doc = {
        "id": "U5A-NET-01", "event_id": EVENT, "baseline_id": BASELINE, "evidence_revision": REVISION,
        "provenance": "SYNTHETIC", "classification": "SCENARIO_ASSUMPTION",
        "trial_input_sha256": trial_input_digest(plan),
        "daily_limits": people["craft_daily_caps"],
        # These are planning checks, never an extension of the underlying permit.
        "permit_checks": {p["permit_id"]: ([_id(n) for n in
                           (30, 80, 90, 100, 110, 120, 130, 140, 150, 160, 210, 230, 240, 250)]
                           if p["permit_id"] == "LOTO-5A-ENV02" else [p["activity_id"]])
                          for p in plan["permits"]},
        "source_holds": [{"activity_id": _id(n), "prerequisite": _id(10), "reviewer": OPERATIONS,
                          "reason": "Installation starts before the unit sweep finishes. Hold for Operations."}
                         for n in (20, 30, 40)],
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
    doc["coverage_gaps"] = check_plan(doc, plan, people)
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
