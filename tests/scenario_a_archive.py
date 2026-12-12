"""Replay the historical Slice 1 fixture only for offline integrity checks."""
from hashlib import sha256

from evaluations.scenario_a_slice import run_scenario_a_walkthrough
from evaluations.scenario_b_slice import run_scenario_b_walkthrough
from evaluations.wp8b_and_r5_qualification import (
    DEFAULT_BRANCH_ID, DEFAULT_BUNDLE_ID, DEFAULT_CREATED_AT_UTC, DEFAULT_WORLD_VERSION,
    _assemble_slice1, _canonical_json_bytes,
)


def replay_archived_slice1():
    scn_a = run_scenario_a_walkthrough(replay_issued_calibration=True)
    ece_scn_a_payload = _canonical_json_bytes(
        {
            "schema_version": "1.0.0",
            "dossier_id": "DOSSIER-SCN-A-T125-PLANNER",
            "scenario_id": scn_a["scenario_id"],
            "branch_id": scn_a["branch_id"],
            "reader_role": "Planner",
            "reader_cutoff_utc": "2026-06-15T08:16:00Z",
            "provenance_class": "DERIVED",
            "release_manifest_sha256": scn_a["lakehouse_and_reader"]["release_manifest_sha256"],
            "reader_0815_status": scn_a["lakehouse_and_reader"]["reader_0815_status"],
            "reader_0816_status": scn_a["lakehouse_and_reader"]["reader_0816_status"],
            "reader_0816_publication_id": scn_a["lakehouse_and_reader"]["reader_0816_publication_id"],
            "planning_lp_summary": scn_a["planning_lp_and_backcast"],
            "policy_gate_summary": scn_a["agent_and_policy"],
            "relate_wasm_explorer": scn_a["relate_wasm_explorer"],
        }
    )
    if sha256(ece_scn_a_payload).hexdigest() != "16d882f9782285d09cea1a6d07cc83fd8bff02c1df9b46e88bca96f57e16bd5b":
        raise ValueError("Archived Scenario A bytes changed")
    return _assemble_slice1(
        bundle_id=DEFAULT_BUNDLE_ID, world_version=DEFAULT_WORLD_VERSION, branch_id=DEFAULT_BRANCH_ID,
        root_seed=42, created_at_utc=DEFAULT_CREATED_AT_UTC,
        scn_a=scn_a, scn_b=run_scenario_b_walkthrough(),
        dossier_name="ece_scenario_a_dossier", ece_scn_a_payload=ece_scn_a_payload,
    )
