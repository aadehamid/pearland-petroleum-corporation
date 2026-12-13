#!/usr/bin/env python3
"""Offline deterministic tests for WP-8B WorldExportBundle v1, sister-repo smoke evidence, and R5 RunEvidence."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import unittest
from pathlib import Path
from unittest.mock import patch

import jsonschema

from evaluations.wp8b_and_r5_qualification import (
    BUNDLE_SCHEMA_PATH,
    CFG0_PATH,
    QUALIFICATION_ENVELOPE,
    build_r5_slice1_run_evidence,
    project_cfg0_to_edi_canonical_world,
)
from tests.scenario_a_archive import replay_archived_slice1
from evaluations.world_export_bundle_v1 import audit_observable_for_hidden_leaks

REPO_ROOT = Path(__file__).resolve().parents[1]
BUNDLE_OUT = REPO_ROOT / "fixtures" / "golden" / "wp8b_world_export_bundle_v1_manifest.json"
SMOKE_OUT = REPO_ROOT / "fixtures" / "golden" / "wp8b_sister_repo_smoke_evidence.json"
R5_OUT = REPO_ROOT / "fixtures" / "golden" / "r5_slice1_run_evidence.json"
REVIEW_DOC_REL = (
    "docs/enterprise-architecture/independent-review/"
    "PPC-REVIEW-006_R5_Slice1_RunEvidence_and_WP8B_Qualification_Report.md"
)


def _canonical_sha256(obj: object) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


class TestWP8BAndR5Qualification(unittest.TestCase):
    def test_replay_cannot_promote_synthetic_approval_labels(self):
        claims = [
            {
                "upstream_repo_slug": f"example/{name}",
                "pinned_commit": "1" * 40,
                "adapter_version": "1.0.0",
                "maturity_status": "APPROVED_UPSTREAM_RELEASE",
            }
            for name in ("epm", "ice", "edi", "ece")
        ]
        with patch("evaluations.wp8b_and_r5_qualification.load_upstream_adapter_manifests", return_value=claims):
            bundle, *_ = replay_archived_slice1()
        self.assertEqual(bundle["leak_audit"]["status"], "PASSED")
        self.assertEqual(bundle["qualification_verdict"], "QUALIFIED_PROVISIONAL")
        self.assertEqual([p["upstream_repo"] for p in bundle["upstream_adapter_pins"]],
                         [c["upstream_repo_slug"] for c in claims])

    def test_wp8b_archival_replay_matches_committed_manifest_with_zero_leaks(self):
        bundle, obs_payloads, _, _ = replay_archived_slice1()
        schema = json.loads(BUNDLE_SCHEMA_PATH.read_text(encoding="utf-8"))
        jsonschema.validate(instance=bundle, schema=schema)
        self.assertEqual(bundle["qualification_verdict"], "QUALIFIED_PROVISIONAL")
        self.assertEqual(bundle["leak_audit"]["status"], "PASSED")
        self.assertEqual(bundle["leak_audit"]["hidden_fields_found_in_observable"], 0)
        self.assertEqual(len(bundle["upstream_adapter_pins"]), 4)
        pin_status = {p["upstream_repo"]: p["maturity_status"] for p in bundle["upstream_adapter_pins"]}
        self.assertEqual(pin_status["aadehamid/enterprise-performance-model"], "PROVISIONAL_COMMIT_PIN")
        self.assertEqual(pin_status["aadehamid/industrial-context-engineering"], "APPROVED_UPSTREAM_RELEASE")
        self.assertEqual(pin_status["aadehamid/engineering-drawing-intelligence"], "APPROVED_UPSTREAM_RELEASE")
        self.assertEqual(pin_status["aadehamid/enterprise-context-engineering"], "APPROVED_UPSTREAM_RELEASE")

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

        # PPC-VERIFY-001 §1 required RunEvidence fields + ADR-0066 envelope fields
        for required_key in (
            "run_id",
            "case_id",
            "qualification_envelope",
            "r5_gate_closed",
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
        self.assertEqual(ev["qualification_envelope"], QUALIFICATION_ENVELOPE)
        self.assertFalse(ev["r5_gate_closed"])
        self.assertFalse(ev["code_config_model_digests"]["git_tracked_dirty"])
        self.assertRegex(ev["code_config_model_digests"]["git_commit"], r"^[0-9a-f]{40}$")

        # ADR-0066 Condition 1: Scenario A DRAFT verdict and note are preserved verbatim
        self.assertEqual(ev["actual_output"]["wp5_scenario_a"]["qualification_verdict"], "DRAFT")
        self.assertTrue(bool(ev["actual_output"]["wp5_scenario_a"]["qualification_note"]))

        # Honest gate boundaries: R4 stays DRAFT/owner-required and WP-8A stays exit=False
        self.assertEqual(ev["actual_output"]["wp4b_r4_live_r2_drill_reference"]["qualification_verdict"], "DRAFT")
        self.assertTrue(ev["actual_output"]["wp4b_r4_live_r2_drill_reference"]["owner_signoff_required"])
        self.assertFalse(ev["actual_output"]["wp8a_databricks_fixture_parity_reference"]["wp8a_exit_criterion_met"])
        self.assertEqual(ev["actual_output"]["wp8b_world_export_bundle_v1"]["leak_audit_status"], "PASSED")
        self.assertEqual(ev["actual_output"]["wp8b_world_export_bundle_v1"]["hidden_fields_found_in_observable"], 0)
        self.assertEqual(
            ev["actual_output"]["wp5b_relate_wasm_and_neo4j_parity"]["live_neo4j_vs_relate_wasm_status"],
            "EXECUTED_MATCH",
        )
        self.assertTrue(ev["actual_output"]["wp6_scenario_b"]["replay_exact_match"])
        self.assertEqual(ev["actual_output"]["quint_ci_verification"]["spec_count"], 5)

        # ADR-0066 Condition 3 & 4: unexercised adverse cases deviation & exact stand-in disposition
        dev_ids = {d["id"] for d in ev["deviations"]}
        self.assertIn("DEV-R5-06", dev_ids)
        self.assertEqual(ev["decision"], "APPROVED_PROVISIONAL_WITH_CONDITIONS")
        self.assertEqual(ev["reviewer"]["review_record_path"], REVIEW_DOC_REL)
        self.assertTrue((REPO_ROOT / REVIEW_DOC_REL).is_file())

    def test_r5_status_fails_closed_on_any_adverse_regression(self):
        _, _, scn_a, scn_b = replay_archived_slice1()
        bundle = json.loads(BUNDLE_OUT.read_bytes())
        baseline = build_r5_slice1_run_evidence(
            bundle_manifest=bundle,
            sister_repo_smoke=None,
            scenario_a_evidence=scn_a,
            scenario_b_evidence=scn_b,
        )
        self.assertEqual(baseline["mode"], "LOCAL_REGRESSION")
        self.assertEqual(baseline["status"], "PASSED_LOCAL_REGRESSION")
        self.assertIsNone(baseline["reviewer"])
        self.assertEqual(baseline["decision"], "NOT_EVALUATED")
        self.assertFalse(baseline["r5_gate_closed"])
        self.assertEqual(baseline["logs"]["scenario_a_slice"], "PASSED")
        self.assertEqual(baseline["logs"]["scenario_b_slice"], "PASSED")

        scn_a_mutations = [
            ("forged_agent_authorized", lambda a: a["agent_and_policy"].__setitem__("agent_forged_auth_status", "AUTHORIZED")),
            ("probe_30001_feasible", lambda a: a["world_kernel"].__setitem__("t125_30001_feasible", True)),
            ("ot_visible_at_0815", lambda a: a["ot_and_integration"].__setitem__("ot_visible_at_0815_count", 1)),
            ("guest_sees_node", lambda a: a["relate_wasm_explorer"].__setitem__("guest_node_count", 1)),
            ("missing_checkpoint_immutable", lambda a: a["world_kernel"].pop("checkpoint_immutable", None)),
            ("missing_otel_redacted", lambda a: a["agent_and_policy"].pop("otel_restricted_redacted", None)),
            ("missing_guest_card_count", lambda a: a["relate_wasm_explorer"].pop("guest_card_count", None)),
        ]
        for name, mutate in scn_a_mutations:
            bad_a = copy.deepcopy(scn_a)
            mutate(bad_a)
            res = build_r5_slice1_run_evidence(
                bundle_manifest=bundle,
                sister_repo_smoke=None,
                scenario_a_evidence=bad_a,
                scenario_b_evidence=scn_b,
            )
            self.assertEqual(res["status"], "FAILED", name)
            self.assertEqual(res["logs"]["scenario_a_slice"], "FAILED", name)
            self.assertEqual(res["logs"]["scenario_b_slice"], "PASSED", name)

        scn_b_mutations = [
            ("unauthorized_view_resolved", lambda b: b["unauthorized_view"].__setitem__("status", "RESOLVED")),
            ("tank_mass_residual_123kg", lambda b: b.__setitem__("tank_mass_residual_kg", 123.0)),
            ("duplicate_applied", lambda b: b["m1_outcomes"].__setitem__("duplicate", "APPLIED")),
            ("missing_pre_release_status", lambda b: b["pre_receipt_0925"].pop("release_status", None)),
            ("missing_d1_status", lambda b: b["decision_s2_d1_1000"].pop("status", None)),
            ("missing_restated_status", lambda b: b["restated_1315"].pop("status", None)),
            ("missing_unauth_release_status", lambda b: b["unauthorized_view"].pop("release_status", None)),
            ("missing_unauth_payload_key", lambda b: b["unauthorized_view"].pop("payload", None)),
        ]
        for name, mutate in scn_b_mutations:
            bad_b = copy.deepcopy(scn_b)
            mutate(bad_b)
            res = build_r5_slice1_run_evidence(
                bundle_manifest=bundle,
                sister_repo_smoke=None,
                scenario_a_evidence=scn_a,
                scenario_b_evidence=bad_b,
            )
            self.assertEqual(res["status"], "FAILED", name)
            self.assertEqual(res["logs"]["scenario_a_slice"], "PASSED", name)
            self.assertEqual(res["logs"]["scenario_b_slice"], "FAILED", name)


if __name__ == "__main__":
    unittest.main()
