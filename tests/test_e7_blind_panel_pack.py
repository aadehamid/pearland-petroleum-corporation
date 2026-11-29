"""Tests for E7 blind engineer panel pack builder, leak boundary, and R2 publication attestation (ADR-0074 D-04)."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import random
import tempfile
import unittest
from unittest import mock
import zipfile

import numpy as np

from evaluations import e7_blind_panel_pack as e7_mod
from evaluations.e7_blind_panel_pack import (
    ANSWER_KEY_CANARY,
    DEFAULT_EVIDENCE_PATH,
    EPISODE_BLOCK_ROWS,
    HIDDEN_BUCKET,
    OBSERVABLE_BUCKET,
    REPO_ROOT,
    build_e7_blind_panel_artifacts,
    load_heldout_cep_segments,
    publish_e7_panel_to_r2,
    scan_observable_e7_pack,
)
from evaluations.wm2_fcc_validation import MAPPING_PATH
from evaluations.wm3_acceptance_checks import evaluate_e7_blind_panel_results
from evaluations.world_export_bundle_v2 import (
    generate_salted_hidden_eval_context,
    verify_salted_hidden_eval_commitment,
)

REVIEW_004_PATH = (
    REPO_ROOT
    / "docs"
    / "enterprise-architecture"
    / "independent-review"
    / "PPC-REVIEW-004_Proof_Obligation_and_Validation_Register.md"
)


def _make_synthetic_benchmark_fixture(td: Path) -> tuple[Path, Path, str, list[str], list[int], int]:
    """Create a synthetic CEP-FCC-Benchmark outer zip + matching temporary mapping JSON."""
    mapping = json.loads(MAPPING_PATH.read_text(encoding="utf-8"))
    cols = [str(m["benchmark_column"]) for m in mapping["mapped_tags"]]
    committed_block_rows = int(mapping.get("local_slice_block_rows", EPISODE_BLOCK_ROWS))
    used_starts = [int(s) for s in mapping["local_slice_segment_starts"]] + [
        int(s) for s in mapping["local_control_segment_starts"]
    ]

    rng_np = np.random.default_rng(1234)
    n_rows = 104000
    header = ",".join(cols) + "\n"
    vals = rng_np.normal(0.0, 1.0, size=(n_rows, len(cols)))
    csv_lines = [header] + [",".join(f"{v:.3f}" for v in r) + "\n" for r in vals]
    csv_bytes = "".join(csv_lines).encode("utf-8")

    inner_buf = io.BytesIO()
    with zipfile.ZipFile(inner_buf, "w", compression=zipfile.ZIP_STORED) as inner_zf:
        inner_zf.writestr("fcc_normalized_data.csv", csv_bytes)
    inner_bytes = inner_buf.getvalue()
    inner_sha = hashlib.sha256(inner_bytes).hexdigest()

    outer_path = td / "synthetic_cep.zip"
    with zipfile.ZipFile(outer_path, "w", compression=zipfile.ZIP_STORED) as outer_zf:
        outer_zf.writestr("repo/data/fcc_normalized_data.csv.zip", inner_bytes)

    patched_mapping = dict(mapping)
    patched_mapping["upstream_zip_sha256"] = inner_sha
    tmp_mapping = td / "cep_mapping.json"
    tmp_mapping.write_text(json.dumps(patched_mapping), encoding="utf-8")
    return outer_path, tmp_mapping, inner_sha, cols, used_starts, committed_block_rows


class TestE7BlindPanelPack(unittest.TestCase):
    def test_r2_publication_attestation_integrity_register_and_no_secrets(self) -> None:
        raw_text = DEFAULT_EVIDENCE_PATH.read_text(encoding="utf-8")
        att = json.loads(raw_text)

        # Canonical digest check
        att_copy = {k: v for k, v in att.items() if k != "evidence_digest_sha256"}
        canonical = json.dumps(att_copy, sort_keys=True, separators=(",", ":")).encode("utf-8")
        self.assertEqual(att["evidence_digest_sha256"], hashlib.sha256(canonical).hexdigest())

        # Publication metadata checks tied directly to current builder constants
        self.assertEqual(att["panel_id"], "PPC-E7-PANEL-WM2-20261129")
        self.assertEqual(att["leak_scan_findings"], 0)
        self.assertEqual(att["seed_derivation_scheme"], e7_mod.SEED_DERIVATION_SCHEME)
        self.assertEqual(att["normal_operation_filter"]["criteria"], e7_mod.NORMAL_OPERATION_FILTER_CRITERIA)
        expected_instr_sha = hashlib.sha256(e7_mod.OBSERVABLE_INSTRUCTIONS_TEXT.encode("utf-8")).hexdigest()
        self.assertEqual(att["observable_instructions_sha256"], expected_instr_sha)
        self.assertTrue(att["heldout_segments_disjoint_from_git_slices"])
        self.assertTrue(att["heldout_segment_indices_stored_exclusively_in_hidden_r2"])
        disc = att["source_archive_disclosure"]
        self.assertEqual(disc["panel_stage"], "STAGING_PUBLIC_BENCHMARK_PACK")
        self.assertFalse(disc["formal_e7_protocol_qualified"])
        self.assertFalse(disc["formal_e7_panel_executed"])
        self.assertEqual(len(disc["blocking_protocol_gaps"]), 2)

        obs = att["observable_r2_publication"]
        hid = att["hidden_answer_key_r2_publication"]
        self.assertEqual(obs["bucket"], OBSERVABLE_BUCKET)
        self.assertTrue(obs["object_key"].startswith("exports/world_bundle/e7_blind_panel/"))
        self.assertTrue(obs["round_trip_verified"])
        self.assertGreater(obs["bytes"], 100000)

        self.assertEqual(hid["bucket"], HIDDEN_BUCKET)
        self.assertTrue(hid["object_key"].startswith("evaluation/hidden/e7_blind_panel/"))
        self.assertTrue(hid["round_trip_verified"])
        self.assertGreater(hid["bytes"], 1000)
        self.assertNotEqual(obs["sha256"], hid["sha256"])

        # Pre-registered digests and panel ID appear in PPC-REVIEW-004
        reg_text = REVIEW_004_PATH.read_text(encoding="utf-8")
        self.assertIn(att["panel_id"], reg_text)
        self.assertIn(att["evidence_digest_sha256"], reg_text)
        self.assertIn(att["salted_context_commitment_sha256"], reg_text)
        self.assertIn(att["observable_instructions_sha256"], reg_text)
        self.assertIn(obs["sha256"], reg_text)
        self.assertIn(hid["sha256"], reg_text)
        for digest in att["e7_protocol_template"]["preregistered_seed_salt_sha256"]:
            self.assertIn(digest, reg_text)

        # Zero ground truth, offsets, raw salts, or secret tokens in committed file
        for forbidden in (
            ANSWER_KEY_CANARY,
            "benchmark_row_start",
            "benchmark_row_end",
            "ground_truth_label",
            "salt_hex",
            "seed_salt_hex",
            "derived_seed_hex",
            "PPC-HIDDEN-SCOREKEY-",
            "REAL_CEP_FCC",
            "SYNTHETIC_PPC_WM2",
        ):
            self.assertNotIn(forbidden, raw_text)

    def test_e7_protocol_template_compatible_with_evaluator(self) -> None:
        att = json.loads(DEFAULT_EVIDENCE_PATH.read_text(encoding="utf-8"))
        tpl = dict(att["e7_protocol_template"])
        self.assertEqual(len(tpl["episode_ids"]), 20)
        self.assertEqual(len(tpl["preregistered_seed_salt_sha256"]), 10)
        self.assertTrue(tpl["base_rate_withheld"])

        protocol = {
            **tpl,
            "reviewer_ids": ["ENG-EXT-01", "ENG-EXT-02", "ENG-EXT-03"],
            "model_author_ids": ["AUTHOR-PPC-01"],
        }
        judgments = []
        for r_id in protocol["reviewer_ids"]:
            for idx, ep_id in enumerate(protocol["episode_ids"]):
                truth = "REAL" if idx < 10 else "SYNTHETIC"
                pred = truth if idx % 2 == 0 else ("SYNTHETIC" if truth == "REAL" else "REAL")
                judgments.append(
                    {
                        "reviewer_id": r_id,
                        "episode_id": ep_id,
                        "predicted_label": pred,
                        "ground_truth_label": truth,
                    }
                )

        res = evaluate_e7_blind_panel_results(protocol, judgments)
        self.assertTrue(res["protocol_valid"], res["errors"])
        self.assertTrue(res["passed"])
        self.assertAlmostEqual(res["pooled_detection_accuracy"], 0.5, places=6)

    def test_heldout_segment_selection_strictly_disjoint_and_sha_checked(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ppc-e7-zip-test-") as td:
            outer_path, tmp_mapping, inner_sha, _bench_cols, used_starts, committed_len = (
                _make_synthetic_benchmark_fixture(Path(td))
            )
            expected_ppc_tags = [
                str(m["ppc_tag_id"]) for m in json.loads(tmp_mapping.read_text(encoding="utf-8"))["mapped_tags"]
            ]

            # Fail-closed when SHA-256 does not match pinned upstream digest
            with self.assertRaises(ValueError):
                load_heldout_cep_segments(outer_path, n_segments=10, rng=random.Random(7))

            # Succeeds with matching mapping_path, returns PPC tag IDs, and excludes all committed intervals
            chosen, chosen_cols, actual_sha, filter_stats = load_heldout_cep_segments(
                outer_path, n_segments=10, rng=random.Random(7), mapping_path=tmp_mapping
            )

        self.assertEqual(actual_sha, inner_sha)
        self.assertEqual(chosen_cols, expected_ppc_tags)
        self.assertTrue(all(c.startswith("REFA.FCC.") for c in chosen_cols))
        self.assertEqual(len(chosen), 10)
        self.assertGreaterEqual(filter_stats["windows_passing_normal_operation_filter"], 10)
        chosen_starts = [s for s, _ in chosen]
        for s in chosen_starts:
            for u in used_starts:
                self.assertTrue(
                    s + EPISODE_BLOCK_ROWS <= u or u + committed_len <= s,
                    f"Held-out start {s} overlaps committed interval [{u}, {u + committed_len})",
                )
        for i, s1 in enumerate(chosen_starts):
            for s2 in chosen_starts[i + 1 :]:
                self.assertTrue(
                    s1 + EPISODE_BLOCK_ROWS <= s2 or s2 + EPISODE_BLOCK_ROWS <= s1,
                    f"Held-out starts {s1} and {s2} overlap",
                )

    def test_normal_operation_filter_rejects_upset_variance_and_flatline_windows(self) -> None:
        rng = np.random.default_rng(42)
        archive_mean = np.zeros(8)
        archive_std = np.ones(8)
        normal_win = rng.normal(0.0, 1.0, size=(EPISODE_BLOCK_ROWS, 8))
        self.assertTrue(e7_mod._passes_normal_operation_filter(normal_win, archive_mean, archive_std))

        # Tightly controlled low-variance steady operation is allowed (no lower variance-ratio cutoff)
        steady_win = normal_win * 0.05
        self.assertTrue(e7_mod._passes_normal_operation_filter(steady_win, archive_mean, archive_std))

        # Extreme trip/fault variance explosion rejected
        high_var_win = normal_win * 4.0
        self.assertFalse(e7_mod._passes_normal_operation_filter(high_var_win, archive_mean, archive_std))

        # Sustained off-envelope upset mean rejected
        upset_win = normal_win + 3.0
        self.assertFalse(e7_mod._passes_normal_operation_filter(upset_win, archive_mean, archive_std))

        # Flatlined sensor rejected
        flat_win = normal_win.copy()
        flat_win[:, 2] = 0.0
        self.assertFalse(e7_mod._passes_normal_operation_filter(flat_win, archive_mean, archive_std))

    def test_builder_and_publisher_hidden_first_overwrite_guard_and_leak_block(self) -> None:
        seen_seeds: list[int] = []

        def _stub_sim(*, seed: int, n_steps: int) -> np.ndarray:
            seen_seeds.append(seed)
            rng = np.random.default_rng(seed)
            return rng.normal(0.0, 1.0, size=(n_steps, 8))

        with tempfile.TemporaryDirectory(prefix="ppc-e7-pub-test-") as td:
            tdir = Path(td)
            outer_path, tmp_mapping, _sha, _cols, _used, _clen = _make_synthetic_benchmark_fixture(tdir)
            out_evidence = tdir / "attestation.json"

            stored: dict[tuple[str, str], bytes] = {}
            put_order: list[tuple[str, str]] = []

            def _fake_exists(bucket: str, key: str) -> bool:
                return (bucket, key) in stored

            def _fake_put(bucket: str, key: str, file_path: Path, content_type: str = "application/json") -> dict[str, str]:
                raw = file_path.read_bytes()
                stored[(bucket, key)] = raw
                put_order.append((bucket, key))
                return {"etag": hashlib.md5(raw).hexdigest()}

            def _fake_get_sha(bucket: str, key: str) -> tuple[str, int]:
                raw = stored[(bucket, key)]
                return hashlib.sha256(raw).hexdigest(), len(raw)

            with (
                mock.patch.object(e7_mod, "_cf_r2_object_exists", side_effect=_fake_exists),
                mock.patch.object(e7_mod, "_cf_r2_put", side_effect=_fake_put),
                mock.patch.object(e7_mod, "_cf_r2_get_sha256", side_effect=_fake_get_sha),
            ):
                att = publish_e7_panel_to_r2(
                    benchmark_zip_path=outer_path,
                    panel_id="PPC-E7-UNIT-MOCK",
                    evidence_path=out_evidence,
                    mapping_path=tmp_mapping,
                    simulator_fn=_stub_sim,
                )

                # Full 256-bit seeds delivered to simulator (not truncated to 31 bits)
                self.assertEqual(len(seen_seeds), 10)
                self.assertTrue(any(s.bit_length() > 128 for s in seen_seeds))

                # Hidden answer key uploaded strictly BEFORE observable pack
                self.assertEqual(len(put_order), 2)
                self.assertEqual(put_order[0][0], HIDDEN_BUCKET)
                self.assertEqual(put_order[1][0], OBSERVABLE_BUCKET)
                self.assertEqual(att["leak_scan_findings"], 0)
                self.assertTrue(out_evidence.exists())

                # Re-running with same panel_id refuses to overwrite before any put
                put_count_before = len(put_order)
                with self.assertRaises(FileExistsError):
                    publish_e7_panel_to_r2(
                        benchmark_zip_path=outer_path,
                        panel_id="PPC-E7-UNIT-MOCK",
                        evidence_path=out_evidence,
                        mapping_path=tmp_mapping,
                        simulator_fn=_stub_sim,
                    )
                self.assertEqual(len(put_order), put_count_before)

                # A seeded leak raises inside builder BEFORE any put call is reached
                def _bad_scan(*args, **kwargs):
                    raise RuntimeError("seeded leak")

                with mock.patch.object(e7_mod, "scan_observable_e7_pack", side_effect=_bad_scan):
                    with self.assertRaises(RuntimeError):
                        publish_e7_panel_to_r2(
                            benchmark_zip_path=outer_path,
                            panel_id="PPC-E7-UNIT-LEAK",
                            evidence_path=out_evidence,
                            mapping_path=tmp_mapping,
                            simulator_fn=_stub_sim,
                        )
                self.assertEqual(len(put_order), put_count_before)

    def test_scan_observable_e7_pack_rejects_answer_key_fields_and_secrets(self) -> None:
        salted_ctx = generate_salted_hidden_eval_context(
            run_id="PPC-E7-SCAN-TEST",
            base_label="ppc-e7-blind-panel-v2",
        )
        self.assertTrue(
            verify_salted_hidden_eval_commitment(
                salted_ctx["public_commitment"], salted_ctx["hidden_secret_record"]
            )
        )

        valid_pack = {
            "schema_version": "2.0.0",
            "panel_id": "PPC-E7-SCAN-TEST",
            "created_at_utc": "2026-11-29T00:00:00Z",
            "provenance_class": "DERIVED",
            "purpose": "Unit test",
            "instructions": "Classify independently without external datasets.",
            "episode_count": 1,
            "episode_duration_days": 6,
            "base_rate_withheld": True,
            "episodes": [
                {
                    "episode_id": "E7-EP-01",
                    "horizon_days": 6,
                    "sample_interval_minutes": 60,
                    "columns": ["F_oil"],
                    "zscored_series": [[0.1], [-0.1]],
                }
            ],
        }
        valid_bytes = json.dumps(valid_pack).encode("utf-8")
        res = scan_observable_e7_pack(
            valid_pack,
            obs_bytes=valid_bytes,
            salted_secret_record=salted_ctx["hidden_secret_record"],
            seed_salt_raw_hex=[],
        )
        self.assertEqual(res["total_findings"], 0)

        # Case 1: extra answer-key field on an episode -> rejected by schema allowlist
        bad_ep_pack = json.loads(valid_bytes)
        bad_ep_pack["episodes"][0]["ground_truth_label"] = "REAL"
        with self.assertRaises(ValueError):
            scan_observable_e7_pack(
                bad_ep_pack,
                obs_bytes=json.dumps(bad_ep_pack).encode("utf-8"),
                salted_secret_record=salted_ctx["hidden_secret_record"],
                seed_salt_raw_hex=[],
            )

        # Case 2: answer-key marker, raw benchmark column name, or salt hidden in text -> rejected
        for leaked_token in (
            "ground_truth_label",
            "benchmark_row_start",
            "derived_seed",
            "Feature_01",
            "Feature_99",
            ANSWER_KEY_CANARY,
            salted_ctx["hidden_secret_record"]["salt_hex"],
        ):
            bad_str_pack = json.loads(valid_bytes)
            bad_str_pack["instructions"] = f"Notes: {leaked_token}"
            with self.assertRaises(RuntimeError, msg=f"Failed to reject {leaked_token}"):
                scan_observable_e7_pack(
                    bad_str_pack,
                    obs_bytes=json.dumps(bad_str_pack).encode("utf-8"),
                    salted_secret_record=salted_ctx["hidden_secret_record"],
                    seed_salt_raw_hex=[],
                )

    def test_r2_existence_check_fails_closed_on_auth_or_network_error(self) -> None:
        fake_10007 = mock.Mock(returncode=1, stderr=b"Error: [10007] The specified key does not exist.")
        with mock.patch.object(e7_mod.subprocess, "run", return_value=fake_10007):
            self.assertFalse(e7_mod._cf_r2_object_exists(HIDDEN_BUCKET, "evaluation/hidden/missing.json"))

        # Missing bucket ([10006]) or auth error with '404' in URL must raise, not return False
        for err_bytes in (
            b"Error: 401 Unauthorized invalid token on /panel-404/key.json",
            b"Error: [10006] The specified bucket does not exist.",
        ):
            fake_err = mock.Mock(returncode=1, stderr=err_bytes)
            with mock.patch.object(e7_mod.subprocess, "run", return_value=fake_err):
                with self.assertRaises(RuntimeError):
                    e7_mod._cf_r2_object_exists(HIDDEN_BUCKET, "evaluation/hidden/panel-404/key.json")


if __name__ == "__main__":
    unittest.main()
