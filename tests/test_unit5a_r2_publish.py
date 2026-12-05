"""Tests for ADR-0081 Step 4: additive Unit 5A observable R2 upload receipt and read-back proof."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
import unittest

from evaluations.unit5a_r2_publish import (
    DEFAULT_RECEIPT_PATH,
    HIDDEN_BUCKET,
    _guard_standard_env_only,
    verify_committed_receipt,
    verify_live_r2_readback,
)
from evaluations.wp7a_sibling_runtime_interop import canonical_json_sha256
from generators.unit5a_ot_context_bundle import OBSERVABLE_BUCKET, STANDARD_R2_ENV_PATH, UNIT5A_TAR_R2_PREFIX


def _redigest(doc: dict) -> dict:
    body = {k: v for k, v in doc.items() if k != "evidence_sha256"}
    body["evidence_sha256"] = canonical_json_sha256(body)
    return body


class TestUnit5AR2PublishReceipt(unittest.TestCase):
    def test_committed_receipt_integrity_and_step3_parity(self):
        rec = verify_committed_receipt(DEFAULT_RECEIPT_PATH)
        self.assertTrue(rec["passed"])
        self.assertEqual(rec["r2_bucket"], OBSERVABLE_BUCKET)
        self.assertEqual(rec["r2_prefix"], f"{UNIT5A_TAR_R2_PREFIX}/")
        self.assertEqual(rec["hidden_bucket"], HIDDEN_BUCKET)
        self.assertEqual(rec["uploaded_count"], 10)
        self.assertEqual(rec["leak_scan"]["leaks"], 0)
        self.assertEqual(rec["leak_scan"]["scanned_files"], 10)
        self.assertEqual(rec["leak_scan"]["raw_byte_v2_files"], 5)
        self.assertEqual(rec["leak_scan"]["decompressed_container_v2_files"], 5)
        self.assertTrue(rec["prefix_reconciled_exact_10_keys"])
        hid = rec["hidden_bucket_isolation_proof"]
        self.assertEqual(hid["head_bucket_http_status"], 403)
        self.assertEqual(hid["list_objects_http_status"], 403)
        self.assertEqual(hid["put_object_http_status"], 403)
        self.assertTrue(hid["hidden_bucket_write_denied_http_403"])

    def test_fail_closed_tamper_and_hidden_env_guard(self):
        with self.assertRaises(ValueError):
            _guard_standard_env_only(Path.home() / ".config" / "ppc" / "r2-hidden.env")

        rec = verify_committed_receipt(DEFAULT_RECEIPT_PATH)
        with tempfile.TemporaryDirectory(prefix="u5a-r2-tamper-") as td:
            td_path = Path(td)
            # 1) Digest mismatch without re-digesting
            bad_path = td_path / "bad_digest.json"
            bad = copy.deepcopy(rec)
            first_key = sorted(bad["uploaded_objects"].keys())[0]
            bad["uploaded_objects"][first_key]["readback_sha256"] = "0" * 64
            bad_path.write_text(json.dumps(bad), encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_committed_receipt(bad_path)

            # 2) Swapping two artifact_ids even after re-digesting must fail closed
            swap = copy.deepcopy(rec)
            csv_key = f"{UNIT5A_TAR_R2_PREFIX}/unit-5a-master-blinds-list.csv"
            pdf_key = f"{UNIT5A_TAR_R2_PREFIX}/memo-wm3-catalyst-eor-r5101-r5102.pdf"
            swap["uploaded_objects"][csv_key]["artifact_id"], swap["uploaded_objects"][pdf_key]["artifact_id"] = (
                swap["uploaded_objects"][pdf_key]["artifact_id"],
                swap["uploaded_objects"][csv_key]["artifact_id"],
            )
            swap_path = td_path / "swap.json"
            swap_path.write_text(json.dumps(_redigest(swap)), encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_committed_receipt(swap_path)

            # 3) Forged credential_source even after re-digesting must fail closed
            bad_cred = copy.deepcopy(rec)
            bad_cred["hidden_bucket_isolation_proof"]["credential_source"] = "~/.config/ppc/r2-hidden.env"
            cred_path = td_path / "bad_cred.json"
            cred_path.write_text(json.dumps(_redigest(bad_cred)), encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_committed_receipt(cred_path)

            # 4) Forged leak-scan mode split even after re-digesting must fail closed
            bad_split = copy.deepcopy(rec)
            bad_split["leak_scan"]["raw_byte_v2_files"] = 10
            bad_split["leak_scan"]["decompressed_container_v2_files"] = 0
            split_path = td_path / "bad_split.json"
            split_path.write_text(json.dumps(_redigest(bad_split)), encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_committed_receipt(split_path)

    def test_live_r2_readback_and_hidden_403_when_standard_env_present(self):
        if not STANDARD_R2_ENV_PATH.is_file():
            self.skipTest("Live R2 read-back verification requires ~/.config/ppc/r2-standard.env")
        res = verify_live_r2_readback(receipt_path=DEFAULT_RECEIPT_PATH, r2_env_path=STANDARD_R2_ENV_PATH)
        self.assertTrue(res["passed"])
        self.assertEqual(res["verified_keys"], 10)
        self.assertEqual(res["hidden_bucket_isolation_proof"]["head_bucket_http_status"], 403)
        self.assertEqual(res["hidden_bucket_isolation_proof"]["list_objects_http_status"], 403)
        self.assertEqual(res["hidden_bucket_isolation_proof"]["put_object_http_status"], 403)


if __name__ == "__main__":
    unittest.main()
