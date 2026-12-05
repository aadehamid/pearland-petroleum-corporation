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
from generators.unit5a_ot_context_bundle import OBSERVABLE_BUCKET, STANDARD_R2_ENV_PATH, UNIT5A_TAR_R2_PREFIX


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
        self.assertTrue(rec["prefix_reconciled_exact_10_keys"])
        hid = rec["hidden_bucket_isolation_proof"]
        self.assertEqual(hid["head_bucket_http_status"], 403)
        self.assertEqual(hid["list_objects_http_status"], 403)
        self.assertTrue(hid["zero_hidden_writes_verified"])

    def test_fail_closed_tamper_and_hidden_env_guard(self):
        with self.assertRaises(ValueError):
            _guard_standard_env_only(Path.home() / ".config" / "ppc" / "r2-hidden.env")

        rec = verify_committed_receipt(DEFAULT_RECEIPT_PATH)
        with tempfile.TemporaryDirectory(prefix="u5a-r2-tamper-") as td:
            bad_path = Path(td) / "bad_receipt.json"
            bad = copy.deepcopy(rec)
            first_key = sorted(bad["uploaded_objects"].keys())[0]
            bad["uploaded_objects"][first_key]["readback_sha256"] = "0" * 64
            bad_path.write_text(json.dumps(bad), encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_committed_receipt(bad_path)

    def test_live_r2_readback_and_hidden_403_when_standard_env_present(self):
        if not STANDARD_R2_ENV_PATH.is_file():
            self.skipTest("Live R2 read-back verification requires ~/.config/ppc/r2-standard.env")
        res = verify_live_r2_readback(receipt_path=DEFAULT_RECEIPT_PATH, r2_env_path=STANDARD_R2_ENV_PATH)
        self.assertTrue(res["passed"])
        self.assertEqual(res["verified_keys"], 10)
        self.assertEqual(res["hidden_bucket_isolation_proof"]["head_bucket_http_status"], 403)
        self.assertEqual(res["hidden_bucket_isolation_proof"]["list_objects_http_status"], 403)


if __name__ == "__main__":
    unittest.main()
