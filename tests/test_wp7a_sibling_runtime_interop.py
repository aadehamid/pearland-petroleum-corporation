#!/usr/bin/env python3
"""Tests for WP-7A Live Cross-Repository Runtime Interoperability (ICE, ECE, EDI; EPM untouched).

Always runs hermetic verification of the committed digest-verified evidence artifact,
fail-closed mutation tests on the verifier (including contradictory re-signed summaries)
and pre-handoff leak scanner (plain and JSON-escaped markers), and adapter-boundary checks.
Automatically executes all three live sibling runtimes (ICE + Mosquitto, ECE CLI, EDI M2
ledger) whenever the sibling repositories containing their pinned commits are present locally.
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
    run_all_sibling_runtime_interop,
    verify_committed_interop_evidence,
)


def _resign(doc: dict) -> dict:
    out = copy.deepcopy(doc)
    out["evidence_sha256"] = canonical_json_sha256(out, exclude_key="evidence_sha256")
    return out


class TestWp7aSiblingRuntimeInterop(unittest.TestCase):
    def test_committed_evidence_hermetic_verification_passes(self) -> None:
        res = verify_committed_interop_evidence(DEFAULT_OUTPUT_PATH)
        self.assertTrue(res["passed"], f"Committed evidence check failed: {res}")
        self.assertTrue(all(res["checks"].values()))

    def test_committed_evidence_verifier_fails_closed_on_mutations(self) -> None:
        original = json.loads(DEFAULT_OUTPUT_PATH.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory(prefix="ppc-interop-neg-") as tmp:
            tmp_dir = Path(tmp)

            def _check_mut(name: str, doc: dict, expected_failed_check: str) -> None:
                p = tmp_dir / f"{name}.json"
                p.write_text(json.dumps(doc), encoding="utf-8")
                r = verify_committed_interop_evidence(p)
                self.assertFalse(r["passed"], f"Mutation {name} unexpectedly passed: {r}")
                self.assertFalse(
                    r["checks"][expected_failed_check],
                    f"Mutation {name} did not trip {expected_failed_check}: {r}",
                )

            # 1. Tampered field without updating evidence_sha256 fails digest_verified.
            m1 = copy.deepcopy(original)
            m1["total_negative_mutations_rejected"] = 9
            _check_mut("bad_digest", m1, "digest_verified")

            # 2. Re-signed evidence with non-zero observable leak or float/string coercion fails zero_observable_leaks.
            m2 = copy.deepcopy(original)
            m2["total_observable_leaks"] = 1
            _check_mut("leaked", _resign(m2), "zero_observable_leaks")

            m2b = copy.deepcopy(original)
            m2b["total_observable_leaks"] = 0.4
            _check_mut("float_leak", _resign(m2b), "zero_observable_leaks")

            m2c = copy.deepcopy(original)
            m2c["pre_handoff_observable_leak_scans"] = []
            _check_mut("empty_scans", _resign(m2c), "zero_observable_leaks")

            # 3. Re-signed evidence with wrong pinned commit fails pinned_commits_match.
            m3 = copy.deepcopy(original)
            m3["pinned_runtime_commits"]["ece"] = "0" * 40
            _check_mut("bad_pin", _resign(m3), "pinned_commits_match")

            # 4. Re-signed evidence claiming EPM promoted prematurely fails epm_kept_provisional.
            m4 = copy.deepcopy(original)
            m4["epm_boundary_status"]["epm_maturity_status"] = "APPROVED_UPSTREAM_RELEASE"
            _check_mut("bad_epm", _resign(m4), "epm_kept_provisional")

            # 5. Re-signed contradictory summaries must all fail closed.
            m5 = copy.deepcopy(original)
            m5["siblings"]["ice"]["negative_mutations_rejected"]["unknown_plc_tag_rejected"] = False
            _check_mut("false_per_mutation", _resign(m5), "ten_negative_mutations_rejected")

            m6 = copy.deepcopy(original)
            m6["siblings"]["ice"]["live_mosquitto"]["executed"] = False
            _check_mut("mosquitto_not_executed", _resign(m6), "ice_live_22_tags_and_mosquitto")

            m7 = copy.deepcopy(original)
            m7["siblings"]["ece"]["cutoff_results"] = []
            _check_mut("empty_ece_cutoffs", _resign(m7), "ece_live_5_cutoffs")

            m8 = copy.deepcopy(original)
            m8["siblings"]["edi"]["bitemporal_checks"] = {}
            _check_mut("empty_bitemporal", _resign(m8), "edi_live_m2_cfg0_and_rollback")

    def test_pre_handoff_leak_scanner_blocks_plain_and_json_escaped_markers(self) -> None:
        # Plain hidden canary and realism-prior marker.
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
        # JSON Unicode-escaped hidden canary value and escaped realism-prior key must also fail closed.
        with self.assertRaisesRegex(RuntimeError, "Observable leak scan failed"):
            _assert_zero_observable_leaks(
                {"observable/escaped_val.json": b'{"note": "\\u0050PC-HIDDEN-SCOREKEY-deadbeef"}'},
                stage_label="TEST",
                extra_markers=("PPC-HIDDEN-SCOREKEY-deadbeef",),
            )
        with self.assertRaisesRegex(RuntimeError, "Observable leak scan failed"):
            _assert_zero_observable_leaks(
                {"observable/escaped_key.json": b'{"\\u0077hite_noise_pct_span": 0.5}'},
                stage_label="TEST",
            )
        # Malformed JSON must fail closed rather than skipping decoded marker inspection.
        with self.assertRaisesRegex(RuntimeError, "Malformed JSON artifact"):
            _assert_zero_observable_leaks(
                {"observable/malformed.json": b'{"note": "unterminated'},
                stage_label="TEST",
            )
        # Nested JSON string carrying Unicode-escaped hidden canary must also fail closed.
        with self.assertRaisesRegex(RuntimeError, "Observable leak scan failed"):
            _assert_zero_observable_leaks(
                {"observable/nested.json": b'{"note": "{\\"k\\": \\"\\\\u0050PC-HIDDEN-SCOREKEY-deadbeef\\"}"}'},
                stage_label="TEST",
                extra_markers=("PPC-HIDDEN-SCOREKEY-deadbeef",),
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
                ["git", "--no-optional-locks", "status", "--porcelain", "--ignored"],
                cwd=repo_path,
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            return proc.stdout

        before_sibling_status = {name: _git_status_snapshot(path) for name, path in found.items()}
        # Require live Mosquitto when sibling repos are present so the live broker check never skips silently.
        live = run_all_sibling_runtime_interop(require_mosquitto=True)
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
        self.assertTrue(live["siblings"]["ice"]["live_mosquitto"]["executed"])
        self.assertTrue(live["siblings"]["ice"]["live_mosquitto"]["passed"])
        self.assertEqual(live["siblings"]["ece"]["cutoffs_evaluated"], 5)
        self.assertEqual(live["siblings"]["edi"]["cfg0_node_count"], 40)
        self.assertEqual(live["siblings"]["edi"]["cfg0_edge_count"], 45)
        self.assertTrue(live["siblings"]["edi"]["rollback_restored_cfg0_snapshot"])

        committed = json.loads(DEFAULT_OUTPUT_PATH.read_text(encoding="utf-8"))
        live_cmp = copy.deepcopy(live)
        committed_cmp = copy.deepcopy(committed)
        live_cmp.pop("evidence_sha256", None)
        committed_cmp.pop("evidence_sha256", None)
        live_cmp["siblings"]["ice"].pop("mosquitto_version", None)
        committed_cmp["siblings"]["ice"].pop("mosquitto_version", None)
        self.assertEqual(live_cmp, committed_cmp)


if __name__ == "__main__":
    unittest.main()
