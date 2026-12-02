#!/usr/bin/env python3
"""Tests for Live Upstream ECE Replay over the 384-Document R2 PPC-018 Corpus.

Always runs hermetic fail-closed verification of the committed digest-pinned
evidence (`fixtures/golden/ppc018_ece_live_replay_evidence.json`), mutation tests
on the verifier (including re-signed contradictory summaries), URI/cutoff guard
unit tests, and read-only cleanliness checks on the sibling ECE repository.
Set `PPC_RUN_LIVE_ECE_CORPUS_REPLAY=1` to re-execute the full 384-document R2
download, native round-trip parse, 27-cutoff upstream ECE replay, and 4 negative
control probes live.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from evaluations.ppc018_ece_live_replay import (
    DEFAULT_OUTPUT_PATH,
    OBSERVABLE_BUCKET,
    STANDARD_R2_ENV_PATH,
    _all_timestamps_le_cutoff,
    _is_ingestion_lag_boundary,
    _r2_key_from_uri,
    run_live_ece_corpus_replay,
    verify_committed_replay_evidence,
)
from evaluations.wp7a_sibling_runtime_interop import (
    canonical_json_sha256,
    discover_sibling_repos,
)


def _resign(doc: dict) -> dict:
    out = copy.deepcopy(doc)
    out["evidence_sha256"] = canonical_json_sha256(out, exclude_key="evidence_sha256")
    return out


class TestPpc018EceLiveReplay(unittest.TestCase):
    def test_committed_replay_evidence_hermetic_verification_passes(self) -> None:
        res = verify_committed_replay_evidence(DEFAULT_OUTPUT_PATH)
        self.assertTrue(res["passed"], f"Committed ECE live replay check failed: {res}")
        self.assertTrue(all(res["checks"].values()))

    def test_committed_replay_evidence_fails_closed_on_mutations(self) -> None:
        original = json.loads(DEFAULT_OUTPUT_PATH.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory(prefix="ppc018-ece-neg-") as tmp:
            tmp_dir = Path(tmp)

            def _assert_fails(name: str, mutated: dict, expected_check: str) -> None:
                p = tmp_dir / f"{name}.json"
                p.write_text(json.dumps(mutated), encoding="utf-8")
                r = verify_committed_replay_evidence(p)
                self.assertFalse(r["passed"], f"Mutation {name} unexpectedly passed: {r}")
                self.assertFalse(
                    r["checks"][expected_check],
                    f"Mutation {name} did not trip {expected_check}: {r}",
                )

            # 1. Tampered field without updating digest fails digest_verified
            m1 = copy.deepcopy(original)
            m1["r2_live_native_verification"]["documents_downloaded_and_sha256_verified"] = 383
            _assert_fails("bad_digest", m1, "digest_verified")

            # 2. Re-signed with non-zero or float observable leak fails zero_observable_leaks
            m2a = copy.deepcopy(original)
            m2a["pre_handoff_observable_leak_scan"]["total_observable_leaks"] = 1
            _assert_fails("int_leak", _resign(m2a), "zero_observable_leaks")

            m2b = copy.deepcopy(original)
            m2b["pre_handoff_observable_leak_scan"]["total_observable_leaks"] = 0.25
            _assert_fails("float_leak", _resign(m2b), "zero_observable_leaks")

            # 3. Re-signed with wrong ECE commit fails pinned_ece_commit_matches
            m3 = copy.deepcopy(original)
            m3["upstream_ece"]["runtime_commit"] = "0" * 40
            _assert_fails("wrong_ece_commit", _resign(m3), "pinned_ece_commit_matches")

            # 4. Re-signed claiming hidden bucket access fails observable_bucket_only_no_hidden_access
            m4 = copy.deepcopy(original)
            m4["source_corpus_evidence"]["hidden_bucket_accessed"] = True
            _assert_fails("hidden_access", _resign(m4), "observable_bucket_only_no_hidden_access")

            # 5. Re-signed with a failed negative control fails all_4_negative_controls_rejected
            m5 = copy.deepcopy(original)
            m5["negative_control_probes"]["ingestion_lag_boundary_item_rejected"] = False
            _assert_fails("failed_negative", _resign(m5), "all_4_negative_controls_rejected")

            # 6. Re-signed with incomplete corpus coverage fails all_27_ece_cutoffs_and_384_items_passed
            m6 = copy.deepcopy(original)
            m6["ece_cutoff_replay_summary"]["unique_corpus_evidence_items_ingested_by_ece"] = 383
            _assert_fails("incomplete_coverage", _resign(m6), "all_27_ece_cutoffs_and_384_items_passed")

            # 7. Re-signed containing a local absolute path fails no_local_absolute_paths
            m7 = copy.deepcopy(original)
            m7["status"] = "/Users/example/leak"
            _assert_fails("abs_path_leak", _resign(m7), "no_local_absolute_paths")

            # 8. Re-signed with mismatched ingestion-lag total vs sum of per-cutoff rows fails
            m8 = copy.deepcopy(original)
            m8["ece_cutoff_replay_summary"]["total_ingestion_lag_60s_boundary_items_excluded"] = 61
            _assert_fails("lag_sum_mismatch", _resign(m8), "all_27_ece_cutoffs_and_384_items_passed")

            # 8b. Re-signed with BOTH row count and total shifted together (61 != 62) also fails
            m8b = copy.deepcopy(original)
            m8b["ece_cutoff_replay_summary"]["cutoffs"][0]["ingestion_lag_60s_excluded_count"] -= 1
            m8b["ece_cutoff_replay_summary"]["total_ingestion_lag_60s_boundary_items_excluded"] -= 1
            _assert_fails("lag_both_shifted_to_61", _resign(m8b), "all_27_ece_cutoffs_and_384_items_passed")

            # 9. Re-signed with a non-canonical decision_id fails canonical 27-ID check
            m9 = copy.deepcopy(original)
            m9["ece_cutoff_replay_summary"]["cutoffs"][0]["decision_id"] = "DEC-FAKE-01"
            _assert_fails("noncanonical_decision_id", _resign(m9), "all_27_ece_cutoffs_and_384_items_passed")

            # 10. Re-signed with duplicated ece_report_sha256 across cutoffs fails distinct-digest check
            m10 = copy.deepcopy(original)
            m10["ece_cutoff_replay_summary"]["cutoffs"][1]["ece_report_sha256"] = (
                m10["ece_cutoff_replay_summary"]["cutoffs"][0]["ece_report_sha256"]
            )
            _assert_fails("duplicate_report_hash", _resign(m10), "all_27_ece_cutoffs_and_384_items_passed")

            # 11. Re-signed with drifted by_format count vs ppc018_unstructured_corpus_evidence.json fails
            m11 = copy.deepcopy(original)
            m11["r2_live_native_verification"]["by_format"]["pdf"] -= 1
            m11["r2_live_native_verification"]["by_format"]["txt"] += 1
            _assert_fails("drifted_format_counts", _resign(m11), "r2_384_native_verification_complete")

    def test_uri_and_cutoff_timestamp_guards(self) -> None:
        self.assertEqual(
            _r2_key_from_uri(f"r2://{OBSERVABLE_BUCKET}/raw/documents/ppc018/v1.0.0/a.pdf", OBSERVABLE_BUCKET),
            "raw/documents/ppc018/v1.0.0/a.pdf",
        )
        with self.assertRaises(ValueError):
            _r2_key_from_uri("r2://pearland-petroleum-hidden/evaluation/hidden/key.json", OBSERVABLE_BUCKET)
        with self.assertRaises(ValueError):
            _r2_key_from_uri(f"r2://{OBSERVABLE_BUCKET}/raw/../evaluation/hidden/x.json", OBSERVABLE_BUCKET)

        pre_item = {
            "timestamps": {
                "authored_at": "2026-06-15T09:45:00Z",
                "effective_from": "2026-06-15T09:45:00Z",
                "recorded_at": "2026-06-15T09:45:00Z",
                "published_at": "2026-06-15T09:45:00Z",
                "ingested_at": "2026-06-15T09:51:00Z",
            }
        }
        lag_item = {
            "timestamps": {
                "authored_at": "2026-06-15T10:00:00Z",
                "effective_from": "2026-06-15T10:00:00Z",
                "recorded_at": "2026-06-15T10:00:00Z",
                "published_at": "2026-06-15T10:00:00Z",
                "ingested_at": "2026-06-15T10:01:00Z",
            }
        }
        self.assertTrue(_all_timestamps_le_cutoff(pre_item, "2026-06-15T10:00:00Z"))
        self.assertFalse(_is_ingestion_lag_boundary(pre_item, "2026-06-15T10:00:00Z"))
        self.assertFalse(_all_timestamps_le_cutoff(lag_item, "2026-06-15T10:00:00Z"))
        self.assertTrue(_is_ingestion_lag_boundary(lag_item, "2026-06-15T10:00:00Z"))

    def test_optional_live_r2_and_ece_replay(self) -> None:
        if os.environ.get("PPC_RUN_LIVE_ECE_CORPUS_REPLAY") != "1":
            self.skipTest("Set PPC_RUN_LIVE_ECE_CORPUS_REPLAY=1 to run live 384-doc R2 + upstream ECE replay")
        repos, _missing = discover_sibling_repos()
        ece_dir = repos.get("ece")
        if ece_dir is None or not STANDARD_R2_ENV_PATH.is_file():
            self.skipTest("Sibling ECE checkout or ~/.config/ppc/r2-standard.env not available locally")
        doc = run_live_ece_corpus_replay(ece_repo_dir=ece_dir)
        self.assertTrue(doc["passed"])
        self.assertEqual(doc["r2_live_native_verification"]["documents_downloaded_and_sha256_verified"], 384)
        self.assertEqual(doc["ece_cutoff_replay_summary"]["unique_corpus_evidence_items_ingested_by_ece"], 384)
        self.assertEqual(doc["pre_handoff_observable_leak_scan"]["total_observable_leaks"], 0)
        # Ensure public sibling ECE repo stayed completely untouched
        st = subprocess.run(
            ["git", "--no-optional-locks", "status", "--porcelain"],
            cwd=ece_dir,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(st.stdout.strip(), "", f"Public sibling ECE repo modified: {st.stdout}")


if __name__ == "__main__":
    unittest.main()
