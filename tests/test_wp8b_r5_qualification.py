#!/usr/bin/env python3
"""Offline deterministic tests for WP-8B WorldExportBundle v1, sister-repo smoke evidence, and R5 RunEvidence."""
from __future__ import annotations

import hashlib
import json
import re
import unittest
from pathlib import Path

import jsonschema

from evaluations.wp8b_and_r5_qualification import (
    BUNDLE_SCHEMA_PATH,
    CFG0_PATH,
    assemble_slice1_world_export_bundle,
    project_cfg0_to_edi_canonical_world,
)
from evaluations.world_export_bundle_v1 import audit_observable_for_hidden_leaks

REPO_ROOT = Path(__file__).resolve().parents[1]
BUNDLE_OUT = REPO_ROOT / "fixtures" / "golden" / "wp8b_world_export_bundle_v1_manifest.json"
SMOKE_OUT = REPO_ROOT / "fixtures" / "golden" / "wp8b_sister_repo_smoke_evidence.json"
R5_OUT = REPO_ROOT / "fixtures" / "golden" / "r5_slice1_run_evidence.json"


def _canonical_sha256(obj: object) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


class TestWP8BAndR5Qualification(unittest.TestCase):
    def test_wp8b_live_assembly_matches_committed_manifest_with_zero_leaks(self):
        bundle, obs_payloads, _, _ = assemble_slice1_world_export_bundle()
        schema = json.loads(BUNDLE_SCHEMA_PATH.read_text(encoding="utf-8"))
        jsonschema.validate(instance=bundle, schema=schema)
        self.assertEqual(bundle["qualification_verdict"], "QUALIFIED_PROVISIONAL")
        self.assertEqual(bundle["leak_audit"]["status"], "PASSED")
        self.assertEqual(bundle["leak_audit"]["hidden_fields_found_in_observable"], 0)
        self.assertEqual(len(bundle["upstream_adapter_pins"]), 4)
        self.assertTrue(
            all(p["maturity_status"] == "PROVISIONAL_COMMIT_PIN" for p in bundle["upstream_adapter_pins"])
        )

        # Direct audit over every assembled observable payload must report zero hidden markers
        direct = audit_observable_for_hidden_leaks(obs_payloads)
        self.assertEqual(direct["leak_audit"]["status"], "PASSED")
        self.assertEqual(direct["leak_audit"]["hidden_fields_found_in_observable"], 0)

        # EDI projection of CFG-0 must remain well-formed
        cfg0 = json.loads(CFG0_PATH.read_text(encoding="utf-8"))
        projected = project_cfg0_to_edi_canonical_world(cfg0)
        self.assertEqual(projected["schema_version"], 1)
        self.assertEqual(projected["tag_context"], "SITE-REF-A")
        self.assertEqual(len(projected["edges"]["FLOW"]), len(cfg0["piping_connections"]))

        # Committed manifest must validate against schema and match live observable digests
        committed = json.loads(BUNDLE_OUT.read_text(encoding="utf-8"))
        jsonschema.validate(instance=committed, schema=schema)
        self.assertEqual(committed["bundle_id"], bundle["bundle_id"])
        self.assertEqual(committed["observable"], bundle["observable"])
        self.assertEqual(committed["hidden_truth"], bundle["hidden_truth"])
        self.assertEqual(committed["leak_audit"]["audit_sha256"], bundle["leak_audit"]["audit_sha256"])

    def test_wp8b_sister_repo_smoke_evidence_integrity_and_zero_secrets(self):
        raw_text = SMOKE_OUT.read_text(encoding="utf-8")
        for forbidden in ("SECRET_ACCESS_KEY", "dapi", "r2.cloudflarestorage.com", "Authorization", "Bearer"):
            self.assertNotIn(forbidden, raw_text)
        self.assertIsNone(re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", raw_text))
        smoke = json.loads(raw_text)
        recorded = smoke.pop("evidence_sha256")
        self.assertEqual(recorded, _canonical_sha256(smoke))
        self.assertTrue(smoke["all_sister_repo_smoke_checks_passed"])
        self.assertFalse(smoke["ppc_git_tracked_dirty"])
        self.assertEqual(set(smoke["sister_repos"].keys()), {"EPM", "ICE", "EDI", "ECE"})
        for repo_data in smoke["sister_repos"].values():
            self.assertTrue(repo_data["readonly_mode"])
            self.assertTrue(repo_data["observable_partition_only"])
            self.assertEqual(repo_data["smoke_check"]["status"], "PASSED")
            self.assertRegex(repo_data["observed_local_head_commit"], r"^[0-9a-f]{40}$")
        self.assertTrue(smoke["sister_repos"]["EDI"]["smoke_check"]["schema_valid"])

    def test_r5_run_evidence_integrity_honest_gates_and_verify001_fields(self):
        raw_text = R5_OUT.read_text(encoding="utf-8")
        for forbidden in ("SECRET_ACCESS_KEY", "dapi", "r2.cloudflarestorage.com", "Authorization", "Bearer"):
            self.assertNotIn(forbidden, raw_text)
        self.assertIsNone(re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", raw_text))
        ev = json.loads(raw_text)
        recorded = ev.pop("evidence_sha256")
        self.assertEqual(recorded, _canonical_sha256(ev))

        # PPC-VERIFY-001 §1 required RunEvidence fields
        for required_key in (
            "run_id",
            "case_id",
            "status",
            "fixture_digest",
            "branch_id",
            "upstream_release_pins",
            "environment",
            "code_config_model_digests",
            "command",
            "decision_timestamp_utc",
            "actual_output",
            "logs",
            "deviations",
            "reviewer",
            "decision",
        ):
            self.assertIn(required_key, ev)

        self.assertEqual(ev["status"], "PASSED_INTERNAL_R5_CHECKS")
        self.assertFalse(ev["code_config_model_digests"]["git_tracked_dirty"])
        self.assertRegex(ev["code_config_model_digests"]["git_commit"], r"^[0-9a-f]{40}$")
        # Honest gate boundaries: R4 stays DRAFT/owner-required and WP-8A stays exit=False
        self.assertEqual(ev["actual_output"]["wp4b_r4_live_r2_drill_reference"]["qualification_verdict"], "DRAFT")
        self.assertTrue(ev["actual_output"]["wp4b_r4_live_r2_drill_reference"]["owner_signoff_required"])
        self.assertFalse(ev["actual_output"]["wp8a_databricks_fixture_parity_reference"]["wp8a_exit_criterion_met"])
        self.assertEqual(ev["actual_output"]["wp8b_world_export_bundle_v1"]["leak_audit_status"], "PASSED")
        self.assertEqual(ev["actual_output"]["wp8b_world_export_bundle_v1"]["hidden_fields_found_in_observable"], 0)
        self.assertEqual(ev["actual_output"]["wp5b_relate_wasm_and_neo4j_parity"]["live_neo4j_vs_relate_wasm_status"], "EXECUTED_MATCH")
        self.assertTrue(ev["actual_output"]["wp6_scenario_b"]["replay_exact_match"])
        self.assertEqual(ev["actual_output"]["quint_ci_verification"]["spec_count"], 5)
        self.assertNotEqual(ev["decision"], "PENDING_CLAUDE_FABLE_5_2_REVIEW")


if __name__ == "__main__":
    unittest.main()
