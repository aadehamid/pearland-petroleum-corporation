#!/usr/bin/env python3
"""Tests for PR-7.5: Fail-closed R6 qualification harness, PO-01..PO-12b audit, and WM-3 blind Turing pack."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from typing import Any
from unittest.mock import patch

import numpy as np

from scripts.build_world_model_compendium import build_compendium
from evaluations import po01_po12b_audit as po_audit
from evaluations import r6_qualification as r6
from evaluations import wm3_turing_test_pack as wm3_turing
from evaluations.v2_boundary_audit import scan_observable_bytes_v2


class _FakeS3Body:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def read(self) -> bytes:
        return self._data


class _FakeHiddenS3Client:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str = "") -> dict[str, Any]:
        self.objects[(Bucket, Key)] = bytes(Body)
        return {"ETag": f'"{hashlib.md5(Body).hexdigest()}"'}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        return {"Body": _FakeS3Body(self.objects[(Bucket, Key)])}


class _FakeDeniedError(Exception):
    def __init__(self) -> None:
        super().__init__("AccessDenied")
        self.response = {
            "Error": {"Code": "AccessDenied"},
            "ResponseMetadata": {"HTTPStatusCode": 403},
        }


class _FakeStandardS3Client:
    def __init__(self, *, allow_access: bool = False) -> None:
        self._allow = allow_access

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if not self._allow:
            raise _FakeDeniedError()
        return {"Body": _FakeS3Body(b"{}")}


class TestPR75R6POAuditAndWM3Turing(unittest.TestCase):
    def test_r6_qualification_provisional_cap_and_fail_closed_mutants(self) -> None:
        report = r6.evaluate_r6_qualification()
        self.assertTrue(report["all_six_verify_families_passed"])
        self.assertEqual(report["failing_families"], [])
        self.assertEqual(report["qualification_verdict"], "QUALIFIED_PROVISIONAL")
        self.assertEqual(report["upstream_release_gate"]["blocking_adapters"], ["epm"])
        self.assertFalse(report["upstream_release_gate"]["full_qualified_allowed"])
        self.assertEqual(report["adr_0068_condition_11_status"], "CLOSED")
        self.assertEqual(report["adr_0068_condition_12_status"], "CLOSED")
        self.assertEqual(
            report["wm3_gate_status"],
            "PROMOTED_PROVISIONAL_SINGLE_REVIEWER_TURING (ADR-0078)",
        )
        self.assertTrue(report["wm3_promoted"])

        # Committed golden file matches live recomputed digest and verdict
        committed = json.loads(r6.DEFAULT_OUTPUT_PATH.read_text(encoding="utf-8"))
        self.assertEqual(
            committed["evidence_digest_sha256"],
            r6.canonical_json_sha256(committed, exclude_key="evidence_digest_sha256"),
        )
        self.assertEqual(committed["qualification_verdict"], "QUALIFIED_PROVISIONAL")
        self.assertEqual(committed["evidence_digest_sha256"], report["evidence_digest_sha256"])

        # Mutation 1: downgrading ECE while upgrading EPM (still 3 of 4 approved) STILL caps at QUALIFIED_PROVISIONAL
        adapters = r6.load_upstream_adapters()
        adapters["epm"] = {
            **adapters["epm"],
            "maturity_status": "APPROVED_UPSTREAM_RELEASE",
            "qualification_cap": "QUALIFIED",
            "approved_upstream_release": "ds-business-process/1.0",
            "pending_upstream_dependencies": [],
        }
        adapters["ece"] = {
            **adapters["ece"],
            "maturity_status": "PROVISIONAL_COMMIT_PIN",
            "qualification_cap": "QUALIFIED_PROVISIONAL",
            "approved_upstream_release": None,
            "pending_upstream_dependencies": ["injected provisional pin"],
        }
        partial = r6.evaluate_r6_qualification(adapters_override=adapters)
        self.assertEqual(partial["qualification_verdict"], "QUALIFIED_PROVISIONAL")
        self.assertEqual(partial["upstream_release_gate"]["blocking_adapters"], ["ece"])

        # Mutation 2: upgrading ALL 4 adapters unlocks full QUALIFIED
        adapters["ece"] = r6.load_upstream_adapters()["ece"]
        full = r6.evaluate_r6_qualification(adapters_override=adapters)
        self.assertEqual(full["qualification_verdict"], "QUALIFIED")
        self.assertTrue(full["upstream_release_gate"]["full_qualified_allowed"])
        self.assertEqual(full["upstream_release_gate"]["blocking_adapters"], [])

        # Mutation 3: failing ANY single VERIFY-001 family drops verdict to FAILED even with all 4 adapters approved
        failed_fam = r6.evaluate_r6_qualification(
            adapters_override=adapters,
            families_override={"platform": {"family": "platform", "passed": False, "checks": {"injected_fail": False}}},
        )
        self.assertEqual(failed_fam["qualification_verdict"], "FAILED")
        self.assertEqual(failed_fam["failing_families"], ["platform"])

        # Mutation 4: tampering with golden evidence digests (ECE or WM-2 metrics) forces FAILED
        with tempfile.TemporaryDirectory(prefix="ppc-r6-tamper-") as td:
            tgolden = Path(td) / "golden"
            shutil.copytree(r6.GOLDEN_DIR, tgolden)
            ece_path = tgolden / "wp7b_blind_ece_eval_evidence.json"
            tampered = json.loads(ece_path.read_text(encoding="utf-8"))
            tampered["run_id"] = "tampered-run-id"
            ece_path.write_text(json.dumps(tampered, indent=2), encoding="utf-8")
            tampered_res = r6.evaluate_r6_qualification(golden_dir=tgolden)
            self.assertEqual(tampered_res["qualification_verdict"], "FAILED")
            self.assertIn("evidence_and_action", tampered_res["failing_families"])

        with tempfile.TemporaryDirectory(prefix="ppc-r6-tamper-wm2-") as td:
            tgolden = Path(td) / "golden"
            shutil.copytree(r6.GOLDEN_DIR, tgolden)
            wm2_path = tgolden / "wm2_fcc_validation_evidence.json"
            tampered_wm2 = json.loads(wm2_path.read_text(encoding="utf-8"))
            tampered_wm2["ipopt_return_status"] = "Tampered_Status"
            wm2_path.write_text(json.dumps(tampered_wm2, indent=2), encoding="utf-8")
            tampered_wm2_res = r6.evaluate_r6_qualification(golden_dir=tgolden)
            self.assertEqual(tampered_wm2_res["qualification_verdict"], "FAILED")
            self.assertIn("world_and_engineering", tampered_wm2_res["failing_families"])
            self.assertFalse(tampered_wm2_res["verify_001_families"]["world_and_engineering"]["checks"]["wm2_promoted_strict"])

    def test_po01_po12b_audit_verified_and_owner_signed_off_adr0078(self) -> None:
        audit = po_audit.build_po01_po12b_audit()
        self.assertEqual(audit["obligation_count"], 12)
        self.assertEqual([o["po_id"] for o in audit["obligations"]], list(po_audit.TARGET_PO_IDS))
        self.assertTrue(audit["all_artifacts_and_symbols_verified"])
        self.assertEqual(audit["self_promoted_count"], 0)
        self.assertFalse(audit["owner_signoff_required"])
        self.assertEqual(audit["owner_signoff_adr"], "ADR-0078")
        for row in audit["obligations"]:
            self.assertFalse(row["currently_planned_in_register"], f"{row['po_id']} still planned after ADR-0078")
            self.assertTrue(row["owner_signed_off_in_register"], f"{row['po_id']} not accepted in PPC-REVIEW-004")
            self.assertIn("ADR-0078", row["ppc_review_004_current_status"])
            self.assertFalse(row["self_promoted"])
            self.assertEqual(row["recommended_owner_action"], "OWNER_SIGNED_OFF_ADR_0078")
            self.assertGreaterEqual(len(row["verified_artifacts"]), 1)
            for art in row["verified_artifacts"]:
                self.assertEqual(len(art["sha256"]), 64)

        committed = json.loads(po_audit.DEFAULT_OUTPUT_PATH.read_text(encoding="utf-8"))
        self.assertEqual(
            committed["audit_digest_sha256"],
            po_audit.canonical_json_sha256(committed, exclude_key="audit_digest_sha256"),
        )
        self.assertEqual(committed["audit_digest_sha256"], audit["audit_digest_sha256"])

        changes = po_audit.verify_current_inputs(audit)
        self.assertIn("verification/quint/po03_idempotency.qnt", changes)
        self.assertIn("tests/test_wp2_integration.py", changes)

    def test_compendium_separates_owner_approval_from_changed_inputs(self):
        page = build_compendium()
        approved = page.split('<table id="po-table">')[1].split('</table>')[0]
        inputs = json.loads(po_audit.CURRENT_INPUTS.read_text(encoding="utf-8"))
        archived = json.loads(po_audit.DEFAULT_OUTPUT_PATH.read_text(encoding="utf-8"))
        for path, digest in inputs.items():
            self.assertNotIn(digest[:12], approved, path)
        changed = page.split('id="changed-inputs"')[1].split('</div>')[0]
        self.assertIn("await owner review", changed)
        for path, digest in inputs.items():
            self.assertIn(path, changed)
            self.assertIn(digest[:12], changed)
        for row in archived["obligations"]:
            artifact = row["verified_artifacts"][0]
            if artifact["path"].endswith(".qnt"):
                self.assertIn(artifact["sha256"][:12], approved, row["po_id"])

    def test_historical_audit_and_current_inputs_reject_independent_drift(self) -> None:
        audit = po_audit.build_po01_po12b_audit()
        with tempfile.TemporaryDirectory() as tmp:
            forged = Path(tmp) / "changed.json"
            forged.write_text("{}", encoding="utf-8")
            with patch.object(po_audit, "CURRENT_INPUTS", forged):
                with self.assertRaisesRegex(ValueError, "Current proof inputs"):
                    po_audit.verify_current_inputs(audit)
            altered = po_audit._archived_inputs()
            altered[po_audit.DEFAULT_OUTPUT_PATH.relative_to(po_audit.REPO_ROOT)] += b" "
            with patch.object(po_audit, "_archived_inputs", return_value=altered):
                with self.assertRaisesRegex(ValueError, "archived evidence"):
                    po_audit.build_po01_po12b_audit()

    def test_wm3_blind_turing_pack_offline_build_leak_guards_and_committed_integrity(self) -> None:
        def fake_sim(*, seed: int, n_steps: int) -> np.ndarray:
            rng = np.random.default_rng(int(seed) & ((1 << 63) - 1))
            t = np.linspace(0.0, 20.0, n_steps)
            cols = [
                38.5 + 0.8 * np.sin(0.5 * t) + rng.normal(0.0, 0.3, n_steps),
                245.0 + 3.0 * np.cos(0.4 * t) + rng.normal(0.0, 1.2, n_steps),
                2.1 + 0.2 * np.sin(0.3 * t) + rng.normal(0.0, 0.08, n_steps),
                120.0 + 15.0 * np.sin(0.2 * t) + rng.normal(0.0, 5.0, n_steps),
                525.0 + 1.5 * np.sin(0.35 * t) + rng.normal(0.0, 0.4, n_steps),
                225.0 + 2.0 * np.cos(0.25 * t) + rng.normal(0.0, 0.5, n_steps),
                705.0 + 2.5 * np.sin(0.2 * t) + rng.normal(0.0, 0.7, n_steps),
                6.35 + 0.12 * np.cos(0.3 * t) + rng.normal(0.0, 0.04, n_steps),
            ]
            return np.column_stack(cols)

        def fake_real_loader(*, n_segments: int, rng: Any) -> tuple[list[tuple[int, np.ndarray]], list[str], str, dict[str, int]]:
            mapping = json.loads(wm3_turing.MAPPING_PATH.read_text(encoding="utf-8"))
            cols = [str(m["ppc_tag_id"]) for m in mapping["mapped_tags"]]
            segs: list[tuple[int, np.ndarray]] = []
            for idx in range(n_segments):
                r = np.random.default_rng(9000 + idx)
                t = np.linspace(0.0, 12.0, wm3_turing.EPISODE_BLOCK_ROWS)
                mat = np.column_stack([np.sin((idx + 1) * 0.25 * t + c) + r.normal(0.0, 0.35, t.size) for c in range(8)])
                segs.append((55000 + idx * 3000, mat))
            return segs, cols, "0" * 64, {"segments_selected": n_segments}

        fake_hid = _FakeHiddenS3Client()
        fake_std_ok = _FakeStandardS3Client(allow_access=False)
        fake_std_bad = _FakeStandardS3Client(allow_access=True)

        with tempfile.TemporaryDirectory(prefix="ppc-wm3-turing-") as td:
            tdir = Path(td)
            pack_out = tdir / "pack.json"
            att_out = tdir / "att.json"
            att = wm3_turing.publish_wm3_blind_turing_pack(
                panel_id="TEST-WM3-TURING",
                pack_path=pack_out,
                attestation_path=att_out,
                hidden_s3_client=fake_hid,
                standard_s3_client=fake_std_ok,
                simulator_fn=fake_sim,
                real_segments_loader=fake_real_loader,
            )
            self.assertEqual(att["episode_count"], 10)
            self.assertEqual(att["leak_scan_findings"], 0)
            self.assertTrue(att["heldout_segments_disjoint_from_all_committed_git_slices"])
            self.assertTrue(att["heldout_segment_indices_stored_exclusively_in_hidden_r2"])
            self.assertFalse(att["wm3_promoted"])
            self.assertFalse(att["formal_e7_protocol_qualified"])
            self.assertEqual(att["wm3_gate_status"], "MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL")
            self.assertTrue(att["hidden_answer_key_r2_receipt"]["credential_boundary_403_verified"])

            pack = json.loads(pack_out.read_text(encoding="utf-8"))
            wm3_turing.validate_observable_turing_pack_schema(pack)
            self.assertTrue(pack["base_rate_withheld"])
            self.assertEqual(len(pack["episodes"]), 10)
            for ep in pack["episodes"]:
                self.assertEqual(len(ep["zscored_series"]), 144)
                self.assertEqual(len(ep["columns"]), 8)

            # Verify hidden answer key holds balanced 5 REAL + 5 SYNTHETIC
            hid_key = att["hidden_answer_key_r2_receipt"]["object_key"]
            key_doc = json.loads(fake_hid.objects[(wm3_turing.HIDDEN_BUCKET, hid_key)].decode("utf-8"))
            labels = [row["ground_truth_label"] for row in key_doc["answer_key"]]
            self.assertEqual(labels.count("REAL"), 5)
            self.assertEqual(labels.count("SYNTHETIC"), 5)

            # Standard credential unexpectedly allowed MUST fail closed
            with self.assertRaises(RuntimeError):
                wm3_turing.upload_hidden_turing_key_and_verify_403(
                    panel_id="TEST-WM3-TURING-BAD",
                    hidden_bytes=b'{"canary": "test"}',
                    hidden_s3_client=fake_hid,
                    standard_s3_client=fake_std_bad,
                )

            # Positive control: planting ANY committed Git parquet window MUST fail closed
            committed_windows = wm3_turing._load_all_committed_git_hourly_windows()
            leaked_pack = json.loads(pack_out.read_text(encoding="utf-8"))
            leaked_pack["episodes"][0]["zscored_series"] = committed_windows[0][1].tolist()
            with self.assertRaises(RuntimeError):
                wm3_turing.verify_no_committed_slice_match(leaked_pack)

            # Planted forbidden marker inside observable pack MUST be caught fail-closed
            poisoned_pack = dict(pack)
            poisoned_pack["purpose"] = "leaked ground_truth_label pearland-petroleum-hidden Feature_09"
            poisoned_bytes = json.dumps(poisoned_pack).encode("utf-8")
            with self.assertRaises(RuntimeError):
                wm3_turing.scan_observable_turing_pack(
                    poisoned_pack,
                    obs_bytes=poisoned_bytes,
                    salted_secret_record={"salt_hex": "a" * 64, "derived_seed_hex": "b" * 64},
                    seed_salt_raw_hex=[],
                )

        # Verify committed observable pack + live R2 hidden attestation integrity & zero Git-slice overlap
        obs_bytes = wm3_turing.DEFAULT_PACK_PATH.read_bytes()
        obs_text = obs_bytes.decode("utf-8")
        obs_doc = json.loads(obs_text)
        wm3_turing.validate_observable_turing_pack_schema(obs_doc)
        self.assertEqual(scan_observable_bytes_v2(obs_bytes), [])
        for marker in wm3_turing.FORBIDDEN_OBSERVABLE_MARKERS:
            self.assertNotIn(marker, obs_text)
        disjoint_res = wm3_turing.verify_no_committed_slice_match(obs_doc)
        self.assertTrue(disjoint_res["disjoint_from_all_committed_git_slices"])
        self.assertLess(disjoint_res["max_abs_corr_to_committed_slices"], 0.85)
        self.assertEqual(obs_doc["episode_count"], 10)
        self.assertTrue(obs_doc["base_rate_withheld"])

        att_doc = json.loads(wm3_turing.DEFAULT_ATTESTATION_PATH.read_text(encoding="utf-8"))
        self.assertEqual(
            att_doc["evidence_digest_sha256"],
            wm3_turing.canonical_json_sha256(att_doc, exclude_key="evidence_digest_sha256"),
        )
        self.assertEqual(att_doc["observable_pack_sha256"], hashlib.sha256(obs_bytes).hexdigest())
        self.assertTrue(att_doc["heldout_segments_disjoint_from_all_committed_git_slices"])
        self.assertTrue(att_doc["heldout_segment_indices_stored_exclusively_in_hidden_r2"])
        self.assertFalse(att_doc["wm3_promoted"])
        self.assertFalse(att_doc["formal_e7_protocol_qualified"])
        self.assertEqual(att_doc["wm3_gate_status"], "MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL")
        self.assertEqual(att_doc["hidden_answer_key_r2_receipt"]["probe_mode"], "LIVE_R2_S3")
        self.assertTrue(att_doc["hidden_answer_key_r2_receipt"]["credential_boundary_403_verified"])
        self.assertTrue(att_doc["hidden_answer_key_r2_receipt"]["round_trip_verified"])


if __name__ == "__main__":
    unittest.main()
