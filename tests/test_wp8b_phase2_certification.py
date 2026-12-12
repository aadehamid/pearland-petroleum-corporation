#!/usr/bin/env python3
"""Offline deterministic tests for Phase 2 WP-8B two-bucket R2 certification and Live-Stack R5 RunEvidence."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import unittest
from pathlib import Path

import jsonschema

from evaluations.scenario_a_dossier import PHASE2_DRAFT
from evaluations.world_export_bundle_v1 import audit_observable_for_hidden_leaks
from evaluations.wp8b_and_r5_qualification import BUNDLE_SCHEMA_PATH
from evaluations.wp8b_phase2_certification import (
    LIVE_R5_EXECUTION_PATH,
    PHASE2_BUNDLE_ID,
    PHASE2_BUNDLE_MANIFEST_PATH,
    PHASE2_QUALIFICATION_ENVELOPE,
    PHASE2_R2_UPLOAD_EVIDENCE_PATH,
    PHASE2_R5_EVIDENCE_PATH,
    PHASE2_SMOKE_EVIDENCE_PATH,
    WP8A_PERSISTENT_EVIDENCE_PATH,
    _build_split_scenario_b_dossiers,
    assemble_phase2_world_export_bundle,
    build_phase2_live_r5_run_evidence,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
REVIEW_007_REL = (
    "docs/enterprise-architecture/independent-review/"
    "PPC-REVIEW-007_Phase2_LiveStack_R5_WP8A_WP8B_Qualification_Report.md"
)


def _canonical_sha256(obj: object) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _assert_no_secrets(tc: unittest.TestCase, raw_text: str) -> None:
    for forbidden in (
        "SECRET_ACCESS_KEY",
        "dapi",
        "r2.cloudflarestorage.com",
        "cloud.databricks.com",
        "Authorization",
        "Bearer",
    ):
        tc.assertNotIn(forbidden, raw_text)
    tc.assertIsNone(re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", raw_text))


class TestWP8BPhase2Certification(unittest.TestCase):
    def test_phase2_offline_bundle_assembly_real_delta_split_dossiers_and_full_hidden(self):
        bundle, obs_payloads, hid_payloads, _, scn_b = assemble_phase2_world_export_bundle()
        schema = json.loads(BUNDLE_SCHEMA_PATH.read_text(encoding="utf-8"))
        jsonschema.validate(instance=bundle, schema=schema)
        self.assertEqual(bundle["bundle_id"], PHASE2_DRAFT)
        self.assertEqual(bundle["qualification_verdict"], "DRAFT")
        self.assertEqual(bundle["leak_audit"]["status"], "PASSED")
        self.assertEqual(bundle["leak_audit"]["hidden_fields_found_in_observable"], 0)

        # delta_tables MUST contain real Parquet and _delta_log JSON files (zero plain JSON substitutes)
        delta_paths = [ref["path"] for ref in bundle["observable"]["delta_tables"]]
        self.assertTrue(any(p.endswith(".parquet") for p in delta_paths), delta_paths)
        self.assertTrue(any("/_delta_log/" in p and p.endswith(".json") for p in delta_paths), delta_paths)
        self.assertFalse(any(p.endswith("delta_kpi_facts.json") for p in delta_paths))

        # Scenario B dossiers MUST be split strictly by cutoff (10:00 vs 13:15)
        obs_prefix = f"exports/world_bundle/observable/{PHASE2_DRAFT}"
        text_1000 = obs_payloads[f"{obs_prefix}/ece_scenario_b_dossier_1000_s2_d1.json"].decode("utf-8")
        text_1315 = obs_payloads[f"{obs_prefix}/ece_scenario_b_dossier_1315_restated.json"].decode("utf-8")
        for forbidden_future in ("S2-P2", "S2-L2", "13:05", "13:12", "13:15"):
            self.assertNotIn(forbidden_future, text_1000)
        self.assertIn("S2-P1", text_1000)
        self.assertIn("S2-L1", text_1000)
        self.assertIn("S2-P2", text_1315)
        self.assertIn("S2-L2", text_1315)

        # Injecting a future token into the 10:00 view MUST fail closed
        poisoned_b = copy.deepcopy(scn_b)
        poisoned_b["decision_s2_d1_1000"]["release_id"] = "S2-L2"
        with self.assertRaises(RuntimeError):
            _build_split_scenario_b_dossiers(poisoned_b)

        # Full hidden-truth payloads MUST be substantive (> 5 KB each) and disjoint from observable/
        self.assertEqual(len(hid_payloads), 2)
        for k, raw in hid_payloads.items():
            self.assertTrue(k.startswith(f"evaluation/hidden/world_bundle/{PHASE2_DRAFT}/"))
            self.assertNotIn(k, obs_payloads)
            self.assertGreater(len(raw), 5000, k)

        # Direct leak audit across all observable payloads (including real Snappy Parquet) MUST pass
        direct = audit_observable_for_hidden_leaks(obs_payloads)
        self.assertEqual(direct["leak_audit"]["status"], "PASSED", direct["findings"])
        self.assertEqual(direct["leak_audit"]["hidden_fields_found_in_observable"], 0)

    def test_committed_phase2_wp8b_and_r5_live_evidence_integrity_and_cross_digests(self):
        schema = json.loads(BUNDLE_SCHEMA_PATH.read_text(encoding="utf-8"))

        # 1. Phase 2 WorldExportBundle v1 manifest
        manifest_raw = PHASE2_BUNDLE_MANIFEST_PATH.read_text(encoding="utf-8")
        _assert_no_secrets(self, manifest_raw)
        manifest = json.loads(manifest_raw)
        jsonschema.validate(instance=manifest, schema=schema)
        self.assertEqual(manifest["bundle_id"], PHASE2_BUNDLE_ID)
        self.assertEqual(manifest["qualification_verdict"], "QUALIFIED_PROVISIONAL")
        self.assertEqual(manifest["leak_audit"]["status"], "PASSED")
        self.assertEqual(manifest["leak_audit"]["hidden_fields_found_in_observable"], 0)
        delta_paths = [ref["path"] for ref in manifest["observable"]["delta_tables"]]
        self.assertTrue(any(p.endswith(".snappy.parquet") for p in delta_paths))
        self.assertTrue(any(p.endswith("/_delta_log/00000000000000000003.json") for p in delta_paths))
        dossier_names = [ref["name"] for ref in manifest["observable"]["ece_evidence_dossiers"]]
        self.assertEqual(
            dossier_names,
            [
                "ece_scenario_a_dossier",
                "ece_scenario_b_dossier_1000_s2_d1",
                "ece_scenario_b_dossier_1315_restated",
            ],
        )
        for hid_list in (
            manifest["hidden_truth"]["canonical_world_snapshots"],
            manifest["hidden_truth"]["evaluation_scoring_keys"],
        ):
            self.assertGreater(hid_list[0]["size_bytes"], 5000)

        # 2. Pinned-commit sister-repo smoke evidence
        smoke_raw = PHASE2_SMOKE_EVIDENCE_PATH.read_text(encoding="utf-8")
        _assert_no_secrets(self, smoke_raw)
        smoke = json.loads(smoke_raw)
        smoke_rec = smoke.pop("evidence_sha256")
        self.assertEqual(smoke_rec, _canonical_sha256(smoke))
        self.assertTrue(smoke["all_artifacts_read_at_pinned_commit"])
        self.assertTrue(smoke["all_sister_repo_smoke_checks_passed"])
        self.assertFalse(smoke["ppc_git_tracked_dirty"])
        self.assertEqual(set(smoke["sister_repos"].keys()), {"EPM", "ICE", "EDI", "ECE"})
        total_arts = 0
        for r in smoke["sister_repos"].values():
            self.assertTrue(r["read_strictly_at_pinned_commit"])
            self.assertEqual(r["smoke_check"]["status"], "PASSED")
            for a in r["consumed_artifacts"]:
                self.assertTrue(a["read_at_pinned_commit"])
                total_arts += 1
        self.assertEqual(total_arts, 13)
        self.assertTrue(smoke["sister_repos"]["EDI"]["smoke_check"]["negative_mutation_rejected"])
        self.assertTrue(smoke["sister_repos"]["ECE"]["smoke_check"]["scenario_b_1000_zero_future_tokens"])

        # 3. Live two-bucket Cloudflare R2 upload + HTTP 403 isolation evidence
        r2_raw = PHASE2_R2_UPLOAD_EVIDENCE_PATH.read_text(encoding="utf-8")
        _assert_no_secrets(self, r2_raw)
        r2 = json.loads(r2_raw)
        r2_rec = r2.pop("evidence_sha256")
        self.assertEqual(r2_rec, _canonical_sha256(r2))
        self.assertEqual(r2["status"], "PASSED")
        self.assertFalse(r2["ppc_git_tracked_dirty"])
        self.assertEqual(r2["observable_upload"]["r2_bucket"], "pearland-petroleum-corp")
        self.assertTrue(r2["observable_upload"]["all_readbacks_verified"])
        self.assertEqual(r2["observable_upload"]["duckdb_readonly_delta_scan_row_count"], 10)
        self.assertEqual(r2["hidden_upload"]["r2_bucket"], "pearland-petroleum-hidden")
        self.assertTrue(r2["hidden_upload"]["separate_credential_boundary"])
        self.assertTrue(r2["hidden_upload"]["all_readbacks_verified"])
        self.assertTrue(r2["all_isolation_checks_http_403"])
        self.assertGreaterEqual(len(r2["cross_bucket_isolation_checks"]), 3)

        # Cross-digest parity across PR #56 (WP-5), PR #57 (WP-8A), and PR #58 (WP-8B exported Delta)
        live_r5 = json.loads(LIVE_R5_EXECUTION_PATH.read_text(encoding="utf-8"))
        wp8a_closed = json.loads(WP8A_PERSISTENT_EVIDENCE_PATH.read_text(encoding="utf-8"))
        wp5_kpi_sha = live_r5["persistent_wp5_r2_delta"]["recomputed_kpis_sha256"]
        self.assertEqual(wp8a_closed["recomputed_kpis_sha256"], wp5_kpi_sha)
        self.assertEqual(r2["observable_upload"]["duckdb_readonly_recomputed_kpis_sha256"], wp5_kpi_sha)

        # 4. Phase 2 live-stack R5 RunEvidence (ADR-0068 / PPC-REVIEW-007)
        r5_raw = PHASE2_R5_EVIDENCE_PATH.read_text(encoding="utf-8")
        _assert_no_secrets(self, r5_raw)
        r5 = json.loads(r5_raw)
        r5_rec = r5.pop("evidence_sha256")
        self.assertEqual(r5_rec, _canonical_sha256(r5))
        self.assertEqual(r5["qualification_envelope"], PHASE2_QUALIFICATION_ENVELOPE)
        self.assertEqual(r5["status"], "PASSED_PHASE2_LIVE_R5_WP8A_WP8B_CHECKS")
        self.assertFalse(r5["r5_gate_closed"])
        self.assertFalse(r5["code_config_model_digests"]["git_tracked_dirty"])
        self.assertEqual(r5["decision"], "APPROVED_PROVISIONAL_WITH_CONDITIONS")
        self.assertEqual(r5["reviewer"]["ruling_adr"], "ADR-0068")
        self.assertEqual(r5["reviewer"]["review_record_path"], REVIEW_007_REL)
        self.assertTrue((REPO_ROOT / REVIEW_007_REL).is_file())
        self.assertEqual(
            r5["actual_output"]["wp4b_r4_volume_wal_binlog_litestream_r2_drill"]["qualification_verdict"],
            "DRAFT",
        )
        self.assertTrue(
            r5["actual_output"]["wp4b_r4_volume_wal_binlog_litestream_r2_drill"]["owner_signoff_required"]
        )
        self.assertEqual(
            r5["actual_output"]["wp5_scenario_a_deterministic_gate"]["qualification_verdict"],
            "DRAFT",
        )
        self.assertTrue(bool(r5["actual_output"]["wp5_scenario_a_deterministic_gate"]["qualification_note"]))
        self.assertEqual(
            r5["actual_output"]["live_stack_scenario_a_and_b_and_dev_r5_06"]["dev_r5_06_execution_scope"],
            "IN_PROCESS_OFFLINE_CI_SAFE",
        )
        self.assertTrue(r5["actual_output"]["wp8a_persistent_wp5_dagster_parity"]["wp8a_exit_criterion_met"])
        self.assertTrue(r5["actual_output"]["wp8b_certified_world_export_bundle_v1"]["r2_hidden_bucket_403_verified"])
        rescan = r5["actual_output"]["wp8b_certified_world_export_bundle_v1"]["fixed_parquet_scanner_r2_rescan"]
        self.assertEqual(rescan["objects_scanned"], 13)
        self.assertEqual(rescan["status"], "PASSED")
        self.assertEqual(rescan["hidden_fields_found_in_observable"], 0)
        self.assertEqual({d["id"] for d in r5["deviations"]}, {"DEV-R5-01", "DEV-R5-05", "DEV-R5-06"})
        self.assertEqual(
            {d["id"] for d in r5["closed_phase1_deviations"]},
            {"DEV-R5-02", "DEV-R5-03", "DEV-R5-04"},
        )

    def test_phase2_r5_builder_fails_closed_on_all_seven_f4_consistency_mutations(self):
        from evaluations.scenario_a_slice import run_scenario_a_walkthrough
        from evaluations.scenario_b_slice import run_scenario_b_walkthrough

        manifest = json.loads(PHASE2_BUNDLE_MANIFEST_PATH.read_text(encoding="utf-8"))
        smoke = json.loads(PHASE2_SMOKE_EVIDENCE_PATH.read_text(encoding="utf-8"))
        r2 = json.loads(PHASE2_R2_UPLOAD_EVIDENCE_PATH.read_text(encoding="utf-8"))
        scn_a = run_scenario_a_walkthrough()
        scn_b = run_scenario_b_walkthrough()

        baseline = build_phase2_live_r5_run_evidence(
            bundle_manifest=manifest,
            sister_repo_smoke=smoke,
            r2_upload_evidence=r2,
            scenario_a_evidence=scn_a,
            scenario_b_evidence=scn_b,
        )
        self.assertEqual(baseline["mode"], "LOCAL_REGRESSION")
        self.assertEqual(baseline["status"], "PASSED_LOCAL_REGRESSION")
        self.assertIsNone(baseline["reviewer"])
        self.assertEqual(baseline["decision"], "NOT_EVALUATED")
        self.assertFalse(baseline["r5_gate_closed"])

        mutations = [
            ("isolation_http_200_with_summary_true", lambda m, s, u: u["cross_bucket_isolation_checks"][0].__setitem__("http_status", 200)),
            ("empty_isolation_checks_list", lambda m, s, u: u.__setitem__("cross_bucket_isolation_checks", [])),
            ("r2_cites_different_manifest_digest", lambda m, s, u: u.__setitem__("bundle_manifest_sha256", "0" * 64)),
            ("smoke_cites_different_leak_digest", lambda m, s, u: s.__setitem__("bundle_leak_audit_sha256", "0" * 64)),
            ("smoke_repo_failed_with_summary_true", lambda m, s, u: s["sister_repos"]["EDI"]["smoke_check"].__setitem__("status", "FAILED")),
            ("manifest_pins_differ_from_adapters", lambda m, s, u: m["upstream_adapter_pins"][0].__setitem__("pinned_commit", "deadbeef")),
            ("manifest_hidden_ref_differs_from_upload", lambda m, s, u: m["hidden_truth"]["canonical_world_snapshots"][0].__setitem__("sha256", "f" * 64)),
        ]
        for name, mutate in mutations:
            m_bad = copy.deepcopy(manifest)
            s_bad = copy.deepcopy(smoke)
            u_bad = copy.deepcopy(r2)
            mutate(m_bad, s_bad, u_bad)
            res = build_phase2_live_r5_run_evidence(
                bundle_manifest=m_bad,
                sister_repo_smoke=s_bad,
                r2_upload_evidence=u_bad,
                scenario_a_evidence=scn_a,
                scenario_b_evidence=scn_b,
            )
            self.assertEqual(res["status"], "FAILED", name)
            self.assertEqual(res["logs"]["wp8b_two_bucket_r2_and_pinned_smoke"], "FAILED", name)


if __name__ == "__main__":
    unittest.main()
