#!/usr/bin/env python3
"""Offline tests for owner R4 (WP-4B) and R5 (Slice 1) QUALIFIED_PROVISIONAL closure record (ADR-0069)."""
from __future__ import annotations

import copy
import json
import re
import unittest

from evaluations.r4_r5_owner_closure import (
    ADR_0069_PATH,
    CLOSURE_OUT_PATH,
    LIVE_R5_PATH,
    OWNER_ANSWERS_PATH,
    PPC_REVIEW_007_PATH,
    R5_PHASE2_PATH,
    WP4B_PATH,
    WP8A_CLOSED_PATH,
    WP8B_MANIFEST_PATH,
    WP8B_R2_PATH,
    WP8B_SMOKE_PATH,
    _canonical_sha256,
    _file_sha256,
    _verify_self_digest,
    build_owner_r4_r5_closure_record,
    evaluate_owner_closure_gates,
)


class TestOwnerR4R5Closure(unittest.TestCase):
    def test_committed_owner_closure_record_integrity_and_lineage(self):
        raw_text = CLOSURE_OUT_PATH.read_text(encoding="utf-8")
        for forbidden in (
            "SECRET_ACCESS_KEY",
            "dapi",
            "r2.cloudflarestorage.com",
            "cloud.databricks.com",
            "Authorization",
            "Bearer",
        ):
            self.assertNotIn(forbidden, raw_text)
        self.assertIsNone(re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", raw_text))

        rec = json.loads(raw_text)
        recorded = rec.pop("evidence_sha256")
        self.assertEqual(recorded, _canonical_sha256(rec))

        self.assertEqual(rec["status"], "R4_AND_R5_CLOSED_QUALIFIED_PROVISIONAL")
        self.assertEqual(rec["governing_adr"], "ADR-0069")
        self.assertFalse(rec["git_tracked_dirty"])
        self.assertRegex(rec["git_commit"], r"^[0-9a-f]{40}$")

        # Gate outcomes and QUALIFIED_PROVISIONAL ceiling
        self.assertTrue(rec["gate_statuses"]["r4_wp4b"]["gate_closed"])
        self.assertEqual(rec["gate_statuses"]["r4_wp4b"]["qualification_verdict"], "QUALIFIED_PROVISIONAL")
        self.assertTrue(rec["gate_statuses"]["dev_r5_06"]["accepted_in_process"])
        self.assertTrue(rec["gate_statuses"]["r5_slice1"]["gate_closed"])
        self.assertEqual(rec["gate_statuses"]["r5_slice1"]["qualification_verdict"], "QUALIFIED_PROVISIONAL")
        self.assertEqual(rec["gate_statuses"]["r5_slice1"]["qualification_ceiling"], "QUALIFIED_PROVISIONAL")
        self.assertTrue(rec["gate_statuses"]["wp8a_databricks_parity"]["gate_closed"])
        self.assertTrue(rec["gate_statuses"]["wp8b_world_export_bundle_v1"]["certified_provisional"])
        self.assertTrue(rec["gate_statuses"]["wp7_and_ontology"]["held"])

        # All bound digests MUST match files on disk bit-for-bit
        _, wp4b_sha = _verify_self_digest(WP4B_PATH)
        _, live_r5_sha = _verify_self_digest(LIVE_R5_PATH)
        _, wp8a_sha = _verify_self_digest(WP8A_CLOSED_PATH)
        wp8b_manifest_sha = _canonical_sha256(json.loads(WP8B_MANIFEST_PATH.read_text(encoding="utf-8")))
        _, wp8b_smoke_sha = _verify_self_digest(WP8B_SMOKE_PATH)
        _, wp8b_r2_sha = _verify_self_digest(WP8B_R2_PATH)
        _, r5_phase2_sha = _verify_self_digest(R5_PHASE2_PATH)

        bound = rec["bound_evidence_digests"]
        self.assertEqual(bound["wp4b_local_compose_qualification_evidence_sha256"], wp4b_sha)
        self.assertEqual(bound["live_slice1_r5_execution_evidence_sha256"], live_r5_sha)
        self.assertEqual(bound["wp8a_persistent_wp5_dagster_parity_evidence_sha256"], wp8a_sha)
        self.assertEqual(bound["wp8b_phase2_world_export_bundle_v1_manifest_sha256"], wp8b_manifest_sha)
        self.assertEqual(bound["wp8b_phase2_sister_repo_smoke_evidence_sha256"], wp8b_smoke_sha)
        self.assertEqual(bound["wp8b_phase2_r2_two_bucket_upload_evidence_sha256"], wp8b_r2_sha)
        self.assertEqual(bound["r5_phase2_live_stack_run_evidence_sha256"], r5_phase2_sha)

        self.assertEqual(rec["owner_rulings"]["adr_0069_sha256"], _file_sha256(ADR_0069_PATH))
        self.assertEqual(rec["owner_rulings"]["source_answers_sha256"], _file_sha256(OWNER_ANSWERS_PATH))
        self.assertEqual(rec["owner_rulings"]["ppc_review_007_sha256"], _file_sha256(PPC_REVIEW_007_PATH))

        # Rebuilding at the committed git_commit MUST reproduce the committed record bit-for-bit,
        # pinning owner tokens, decision timestamp, retained Conditions 10-13, and every status field.
        rebuilt = build_owner_r4_r5_closure_record(
            decision_timestamp_utc=rec["decision_timestamp_utc"],
            ppc_git_state=(rec["git_commit"], rec["git_tracked_dirty"]),
        )
        committed_full = json.loads(raw_text)
        self.assertEqual(rebuilt, committed_full)

    def test_owner_closure_gates_fail_closed_on_missing_approval_or_evidence_drift(self):
        wp4b, wp4b_sha = _verify_self_digest(WP4B_PATH)
        live_r5, live_r5_sha = _verify_self_digest(LIVE_R5_PATH)
        wp8a, wp8a_sha = _verify_self_digest(WP8A_CLOSED_PATH)
        wp8b_m = json.loads(WP8B_MANIFEST_PATH.read_text(encoding="utf-8"))
        wp8b_m_sha = _canonical_sha256(wp8b_m)
        wp8b_s, wp8b_s_sha = _verify_self_digest(WP8B_SMOKE_PATH)
        wp8b_r, wp8b_r_sha = _verify_self_digest(WP8B_R2_PATH)
        r5, _ = _verify_self_digest(R5_PHASE2_PATH)

        base_kwargs = dict(
            wp4b=wp4b,
            wp4b_sha=wp4b_sha,
            live_r5=live_r5,
            live_r5_sha=live_r5_sha,
            wp8a_closed=wp8a,
            wp8a_closed_sha=wp8a_sha,
            wp8b_manifest=wp8b_m,
            wp8b_manifest_sha=wp8b_m_sha,
            wp8b_smoke=wp8b_s,
            wp8b_smoke_sha=wp8b_s_sha,
            wp8b_r2=wp8b_r,
            wp8b_r2_sha=wp8b_r_sha,
            r5_phase2=r5,
            r4_signoff="APPROVE_R4",
            dev_r5_06_scope="ACCEPT_IN_PROCESS_CLOSE_R5",
            wp7_hold="KEEP_WP7_HELD",
        )
        ok = evaluate_owner_closure_gates(**base_kwargs)
        self.assertTrue(ok["r4_gate_closed"])
        self.assertTrue(ok["r5_gate_closed"])
        self.assertTrue(ok["wp7_held"])

        # Copying the original review fields and recomputing a local digest cannot confer authority.
        for override in ({"mode": "LOCAL_REGRESSION"}, {"run_id": "unreviewed"}):
            alt = {**r5, **override}
            for resign in (False, True):
                if resign:
                    alt["evidence_sha256"] = _canonical_sha256({k: v for k, v in alt.items() if k != "evidence_sha256"})
                with self.subTest(override=override, resign=resign):
                    gates = evaluate_owner_closure_gates(**{**base_kwargs, "r5_phase2": alt})
                    self.assertFalse(gates["r5_standin_review_ok"])
                    self.assertFalse(gates["r5_gate_closed"])

        # Holding R4 MUST keep BOTH R4 and R5 open
        hold_r4 = evaluate_owner_closure_gates(**{**base_kwargs, "r4_signoff": "HOLD_R4_REQUEST_CHANGES"})
        self.assertFalse(hold_r4["r4_gate_closed"])
        self.assertFalse(hold_r4["r5_gate_closed"])

        # Deferring DEV-R5-06 closes R4 but MUST keep R5 open
        defer_dev = evaluate_owner_closure_gates(**{**base_kwargs, "dev_r5_06_scope": "DEFER_DEV_R5_06"})
        self.assertTrue(defer_dev["r4_gate_closed"])
        self.assertFalse(defer_dev["r5_gate_closed"])

        # Failed WP-4B drill MUST fail both R4 and R5 even with APPROVE_R4
        bad_wp4b = copy.deepcopy(wp4b)
        bad_wp4b["status"] = "FAILED"
        res_bad_wp4b = evaluate_owner_closure_gates(**{**base_kwargs, "wp4b": bad_wp4b})
        self.assertFalse(res_bad_wp4b["r4_gate_closed"])
        self.assertFalse(res_bad_wp4b["r5_gate_closed"])

        # Unclosed WP-8A MUST keep R5 open
        bad_wp8a = copy.deepcopy(wp8a)
        bad_wp8a["wp8a_exit_criterion_met"] = False
        res_bad_wp8a = evaluate_owner_closure_gates(**{**base_kwargs, "wp8a_closed": bad_wp8a})
        self.assertFalse(res_bad_wp8a["r5_gate_closed"])

        # Held stand-in review OR digest mismatch MUST keep R5 open
        bad_r5 = copy.deepcopy(r5)
        bad_r5["decision"] = "HOLD"
        self.assertFalse(evaluate_owner_closure_gates(**{**base_kwargs, "r5_phase2": bad_r5})["r5_gate_closed"])

        drifted_r5 = copy.deepcopy(r5)
        drifted_r5["code_config_model_digests"]["wp4b_volume_drill_evidence_sha256"] = "0" * 64
        self.assertFalse(evaluate_owner_closure_gates(**{**base_kwargs, "r5_phase2": drifted_r5})["r5_gate_closed"])

        # Failed Parquet R2 re-scan MUST keep R5 open
        bad_rescan = copy.deepcopy(r5)
        bad_rescan["actual_output"]["wp8b_certified_world_export_bundle_v1"]["fixed_parquet_scanner_r2_rescan"][
            "hidden_fields_found_in_observable"
        ] = 1
        self.assertFalse(evaluate_owner_closure_gates(**{**base_kwargs, "r5_phase2": bad_rescan})["r5_gate_closed"])

        # Failed WP-8B R2 isolation MUST keep R5 open
        bad_wp8b_r2 = copy.deepcopy(wp8b_r)
        bad_wp8b_r2["all_isolation_checks_http_403"] = False
        self.assertFalse(evaluate_owner_closure_gates(**{**base_kwargs, "wp8b_r2": bad_wp8b_r2})["r5_gate_closed"])

        # Builder fail-closed status fields when R4 is held
        held_rec = build_owner_r4_r5_closure_record(
            r4_signoff="HOLD_R4_REQUEST_CHANGES",
            ppc_git_state=("0" * 40, False),
        )
        self.assertEqual(held_rec["status"], "OPEN")
        self.assertEqual(held_rec["gate_statuses"]["r4_wp4b"]["qualification_verdict"], "DRAFT")
        self.assertIsNone(held_rec["gate_statuses"]["r4_wp4b"]["closed_by"])
        self.assertEqual(held_rec["gate_statuses"]["r5_slice1"]["qualification_verdict"], "DRAFT")
        self.assertIsNone(held_rec["gate_statuses"]["r5_slice1"]["closed_by"])

        # Releasing WP-7 hold MUST keep the Slice 1 ADR-0069 closure record OPEN
        unheld_wp7_rec = build_owner_r4_r5_closure_record(
            wp7_hold="READY_FOR_WP7_DISCUSSION",
            ppc_git_state=("0" * 40, False),
        )
        self.assertEqual(unheld_wp7_rec["status"], "OPEN")
        self.assertFalse(unheld_wp7_rec["gate_statuses"]["wp7_and_ontology"]["held"])


if __name__ == "__main__":
    unittest.main()
