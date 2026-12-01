#!/usr/bin/env python3
"""Tests for WP-7A Live Cross-Repository Runtime Interoperability (ICE, ECE, EDI; EPM untouched).

Always runs hermetic verification of the committed digest-verified evidence artifact,
fail-closed mutation tests on the verifier and pre-handoff leak scanner, and adapter-boundary
checks (so GitHub Actions CI needs zero network access or sibling clones). Automatically runs
all three live sibling runtimes (ICE + Mosquitto, ECE CLI, EDI M2 ledger) whenever the sibling
repositories containing their pinned commits are present locally.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from evaluations.wp7a_sibling_runtime_interop import (
    DEFAULT_OUTPUT_PATH,
    ECE_RUNTIME_COMMIT,
    EDI_RUNTIME_COMMIT,
    ICE_RUNTIME_COMMIT,
    _assert_zero_observable_leaks,
    canonical_json_sha256,
    discover_sibling_repos,
    find_mosquitto_binary,
    run_all_sibling_runtime_interop,
    verify_committed_interop_evidence,
)


class TestWp7aSiblingRuntimeInterop(unittest.TestCase):
    def test_committed_evidence_hermetic_verification_passes(self) -> None:
        res = verify_committed_interop_evidence(DEFAULT_OUTPUT_PATH)
        self.assertTrue(res["passed"], f"Committed evidence check failed: {res}")
        self.assertTrue(all(res["checks"].values()))

    def test_committed_evidence_verifier_fails_closed_on_mutations(self) -> None:
        original = json.loads(DEFAULT_OUTPUT_PATH.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory(prefix="ppc-interop-neg-") as tmp:
            tmp_dir = Path(tmp)

            # 1. Tampered field without updating evidence_sha256 must fail digest check.
            tampered_digest = copy.deepcopy(original)
            tampered_digest["total_negative_mutations_rejected"] = 9
            p1 = tmp_dir / "bad_digest.json"
            p1.write_text(json.dumps(tampered_digest), encoding="utf-8")
            r1 = verify_committed_interop_evidence(p1)
            self.assertFalse(r1["passed"])
            self.assertFalse(r1["checks"]["digest_verified"])

            # 2. Re-signed evidence with non-zero observable leak must fail zero_observable_leaks.
            leaked = copy.deepcopy(original)
            leaked["total_observable_leaks"] = 1
            leaked["evidence_sha256"] = canonical_json_sha256(leaked, exclude_key="evidence_sha256")
            p2 = tmp_dir / "leaked.json"
            p2.write_text(json.dumps(leaked), encoding="utf-8")
            r2 = verify_committed_interop_evidence(p2)
            self.assertFalse(r2["passed"])
            self.assertFalse(r2["checks"]["zero_observable_leaks"])

            # 3. Re-signed evidence with wrong pinned commit must fail pinned_commits_match.
            bad_pin = copy.deepcopy(original)
            bad_pin["pinned_runtime_commits"]["ece"] = "0" * 40
            bad_pin["evidence_sha256"] = canonical_json_sha256(bad_pin, exclude_key="evidence_sha256")
            p3 = tmp_dir / "bad_pin.json"
            p3.write_text(json.dumps(bad_pin), encoding="utf-8")
            r3 = verify_committed_interop_evidence(p3)
            self.assertFalse(r3["passed"])
            self.assertFalse(r3["checks"]["pinned_commits_match"])

            # 4. Re-signed evidence claiming EPM promoted prematurely must fail epm_kept_provisional.
            bad_epm = copy.deepcopy(original)
            bad_epm["epm_boundary_status"]["epm_maturity_status"] = "APPROVED_UPSTREAM_RELEASE"
            bad_epm["evidence_sha256"] = canonical_json_sha256(bad_epm, exclude_key="evidence_sha256")
            p4 = tmp_dir / "bad_epm.json"
            p4.write_text(json.dumps(bad_epm), encoding="utf-8")
            r4 = verify_committed_interop_evidence(p4)
            self.assertFalse(r4["passed"])
            self.assertFalse(r4["checks"]["epm_kept_provisional"])

    def test_pre_handoff_leak_scanner_blocks_hidden_markers(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "Observable leak scan failed"):
            _assert_zero_observable_leaks(
                {"observable/bad.json": b'{"note": "PPC-HIDDEN-SCOREKEY-deadbeef"}'},
                stage_label="TEST",
                extra_markers=("PPC-HIDDEN-SCOREKEY-deadbeef",),
            )
        with self.assertRaisesRegex(RuntimeError, "Observable leak scan failed"):
            _assert_zero_observable_leaks(
                {"observable/bad_prior.json": b'{"white_noise_pct_span": 0.5}'},
                stage_label="TEST",
            )

    def test_live_sibling_runtimes_when_local_repos_present(self) -> None:
        found, unavailable = discover_sibling_repos()
        if unavailable:
            self.skipTest(
                f"Hermetic CI / local sibling repos unavailable ({unavailable}); "
                "committed evidence verified above."
            )

        def _git_status_snapshot(repo_path: Path) -> str:
            proc = subprocess.run(
                ["git", "--no-optional-locks", "status", "--porcelain"],
                cwd=repo_path,
                capture_output=True,
                text=True,
                check=True,
            )
            return proc.stdout

        before_sibling_status = {name: _git_status_snapshot(path) for name, path in found.items()}
        has_mosquitto = find_mosquitto_binary() is not None
        live = run_all_sibling_runtime_interop(require_mosquitto=has_mosquitto)
        after_sibling_status = {name: _git_status_snapshot(path) for name, path in found.items()}
        self.assertEqual(
            before_sibling_status,
            after_sibling_status,
            "Live interop runner must never modify any sibling repository working tree",
        )
        self.assertTrue(live["passed"])
        self.assertEqual(live["overall_status"], "PASSED_3_OF_4_SIBLING_RUNTIMES_EPM_PENDING")
        self.assertEqual(live["total_observable_leaks"], 0)
        self.assertEqual(live["total_negative_mutations_rejected"], 10)
        self.assertEqual(live["pinned_runtime_commits"]["ice"], ICE_RUNTIME_COMMIT)
        self.assertEqual(live["pinned_runtime_commits"]["ece"], ECE_RUNTIME_COMMIT)
        self.assertEqual(live["pinned_runtime_commits"]["edi"], EDI_RUNTIME_COMMIT)
        self.assertEqual(live["siblings"]["ice"]["conformed_tag_count"], 22)
        self.assertEqual(live["siblings"]["ece"]["cutoffs_evaluated"], 5)
        self.assertEqual(live["siblings"]["edi"]["cfg0_node_count"], 40)
        self.assertEqual(live["siblings"]["edi"]["cfg0_edge_count"], 45)
        self.assertTrue(live["siblings"]["edi"]["rollback_restored_cfg0_snapshot"])

        committed = json.loads(DEFAULT_OUTPUT_PATH.read_text(encoding="utf-8"))
        # Verify live run reproduces committed evidence deterministically (allowing only local Mosquitto version string differences).
        live_cmp = copy.deepcopy(live)
        committed_cmp = copy.deepcopy(committed)
        live_cmp.pop("evidence_sha256", None)
        committed_cmp.pop("evidence_sha256", None)
        live_cmp["siblings"]["ice"].pop("mosquitto_version", None)
        committed_cmp["siblings"]["ice"].pop("mosquitto_version", None)
        if not has_mosquitto:
            live_cmp["siblings"]["ice"].pop("live_mosquitto", None)
            committed_cmp["siblings"]["ice"].pop("live_mosquitto", None)
        self.assertEqual(live_cmp, committed_cmp)


if __name__ == "__main__":
    unittest.main()
