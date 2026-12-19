#!/usr/bin/env python3
"""Isolated Fail-Closed Tests for ADR-0068 Conditions 11 & 12 (evaluations/world_export_bundle_v2.py)."""
from __future__ import annotations

from decimal import Decimal
import base64
import gzip
import hashlib
import io
import json
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from evaluations import phase2_v2_r2_publisher as p2_pub
from evaluations.v2_boundary_audit import scan_observable_bytes_v2
from evaluations.world_export_bundle_v2 import (
    benchmark_43k_row_leak_detector,
    build_canonical_scenario_b_observable_records,
    detect_value_and_series_leaks,
    export_cutoff_scoped_delta_bundle,
    export_cutoff_scoped_observable_bundle,
    generate_salted_hidden_eval_context,
    planted_token_detected,
    verify_cutoff_scoped_delivery,
    verify_cutoff_scoped_delta_delivery,
    verify_salted_hidden_eval_commitment,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _parquet_bytes(columns: dict[str, list]) -> bytes:
    buf = io.BytesIO()
    pq.write_table(pa.table(columns), buf)
    return buf.getvalue()


def _rehash_manifest(cutoff_dir: Path) -> None:
    """Update cutoff_manifest.json digests/sizes after mutating a file so non-digest checks are tested in isolation."""
    mpath = cutoff_dir / "cutoff_manifest.json"
    m = json.loads(mpath.read_text(encoding="utf-8"))
    for fname in ("tank_movements.parquet", "assay_publications.parquet", "kpi_facts.parquet", "epm_kpi_fixture.json"):
        fpath = cutoff_dir / fname
        if fpath.is_file() and fname in m["artifacts"]:
            raw = fpath.read_bytes()
            m["artifacts"][fname]["sha256"] = hashlib.sha256(raw).hexdigest()
            m["artifacts"][fname]["bytes"] = len(raw)
    mpath.write_text(json.dumps(m, indent=2, sort_keys=True) + "\n", encoding="utf-8")


class TestWorldExportBundleV2Conditions11And12(unittest.TestCase):
    def test_positive_control_must_match_the_marker_in_the_planted_file(self) -> None:
        scan = {"passed": False, "findings": [
            {"kind": "SECRET_TOKEN_OR_MARKER_LEAK", "observable_path": "plant.json",
             "matched_markers": ["DECODE_DEPTH_EXCEEDED_UNSCANNED"]},
            {"kind": "SECRET_TOKEN_OR_MARKER_LEAK", "observable_path": "other.json",
             "matched_markers": ["synthetic-probe"]},
        ]}
        self.assertFalse(planted_token_detected(scan, "plant.json", "synthetic-probe"))
        self.assertTrue(planted_token_detected(scan, "other.json", "synthetic-probe"))

    def test_clean_metadata_does_not_exhaust_decode_depth(self) -> None:
        # Synthetic identifier and inventory field, not an evaluation secret.
        metadata = {"sha256": "0275ced0dcedf4e1a567a5b19724241be382659a152c3b22ebfb8a914819a3cd"}
        for field in ("sha256", "other"):
            payload = json.dumps({field: metadata["sha256"]}).encode()
            scan = detect_value_and_series_leaks({"cutoff_manifest.json": payload})
            self.assertTrue(scan["passed"], scan["findings"])
        self.assertEqual(scan_observable_bytes_v2("a5b20fb2-34f3-41cf-b099-f08b2906e32c"), [])
        metadata["note"] = base64.b64encode(gzip.compress(b"hidden_truth", mtime=0)).decode()
        scan = detect_value_and_series_leaks({"cutoff_manifest.json": json.dumps(metadata).encode()})
        self.assertIn("hidden_truth", scan["findings"][0]["matched_markers"])

    def test_complete_layers_still_fail_closed_at_limit(self) -> None:
        for encode in (base64.b64encode, lambda x: gzip.compress(x, mtime=0)):
            payload = b"ordinary synthetic metadata"
            for _ in range(9):
                payload = encode(payload)
            self.assertIn("DECODE_DEPTH_EXCEEDED_UNSCANNED", scan_observable_bytes_v2(payload))

    def test_recovered_members_still_expose_split_marker_and_corruption(self) -> None:
        from evaluations.v2_boundary_audit import _partial_outputs
        complete = gzip.compress(b"hidden_", mtime=0) + gzip.compress(b"truth", mtime=0)
        self.assertNotIn(b"hidden_truth", _partial_outputs(complete))
        for joined in (complete, zlib.compress(b"hidden_") + zlib.compress(b"truth")):
            with self.subTest(header=joined[:2]):
                self.assertNotIn(b"hidden_truth", _partial_outputs(joined + b"trailing"))
        truncated = complete[:-3]
        self.assertIn(b"hidden_truth", _partial_outputs(truncated))
        self.assertIn(b"hidden_truth", _partial_outputs(b"\x03\x00" + truncated))
        raw = zlib.compress(b"hidden_")[2:-4] + zlib.compress(b"truth")[2:-4]
        self.assertNotIn(b"hidden_truth", _partial_outputs(raw + b"trailing"))
        hits = scan_observable_bytes_v2(truncated)
        self.assertIn("hidden_truth", hits)
        self.assertIn("DECOMPRESSION_ERROR_UNSCANNED", hits)

    def test_recovery_work_is_bounded(self) -> None:
        # A partial inflate produces a long run of ASCII digits with many distinct decodings.
        payload = json.dumps({
            "sha256": "54be6025c4a674d372204a435c112c4a88b5744f3945d6a98311daff35973f88",
            "id": "ccd02822-0aec-4718-a36f-33488e7ca9c0",
        })
        with mock.patch("evaluations.v2_boundary_audit._MAX_SCAN_BUFFERS", 1):
            self.assertIn("DECOMPRESSION_BUDGET_EXCEEDED_UNSCANNED", scan_observable_bytes_v2(payload))
        self.assertEqual(scan_observable_bytes_v2(payload), [])

    def test_scan_budget_stops_before_decoding_the_next_buffer(self) -> None:
        from evaluations import v2_boundary_audit as audit
        payload = base64.b64encode(b"ordinary synthetic metadata")
        for limit, value in (("_MAX_SCAN_BYTES", len(payload)), ("_MAX_SCAN_BUFFERS", 1)):
            with self.subTest(limit=limit), mock.patch.object(audit, limit, value), \
                    mock.patch.object(audit, "_decode_one_layer", wraps=audit._decode_one_layer) as decode:
                self.assertIn("DECOMPRESSION_BUDGET_EXCEEDED_UNSCANNED", scan_observable_bytes_v2(payload))
                self.assertEqual(decode.call_count, 1)

    def test_recovered_path_can_reach_shared_content_at_a_shallower_depth(self) -> None:
        from evaluations import v2_boundary_audit as audit
        # Both paths reach the same content. The longer path consists of fragments.
        edges = {b"root": [b"one", b"frag1"], b"one": [b"shared"],
                 b"frag1": [b"frag2"], b"frag2": [b"shared"], b"shared": [b"end"]}
        fragments = {b"root": {b"frag1"}, b"frag1": {b"frag2"}, b"frag2": {b"shared"}}

        def decode(buf, *, speculative):
            return [(child, True) for child in edges.get(buf, [])], False, False

        with mock.patch.object(audit, "_MAX_LAYERS", 2), \
                mock.patch.object(audit, "_decode_one_layer", side_effect=decode), \
                mock.patch.object(audit, "_partial_outputs", side_effect=lambda b: fragments.get(b, set())):
            self.assertEqual(scan_observable_bytes_v2(b"root", markers=("end",)), ["end"])

    def test_depth_limit_does_not_depend_on_sibling_order(self) -> None:
        from evaluations import v2_boundary_audit as audit
        edges = {b"one": [b"end"], b"two": [b"frag"], b"frag": [b"end"]}
        fragments = {b"two": {b"frag"}, b"frag": {b"end"}}

        def decode(buf, *, speculative):
            return [(child, True) for child in edges.get(buf, [])], False, False

        with mock.patch.object(audit, "_MAX_LAYERS", 1), \
                mock.patch.object(audit, "_decode_one_layer", side_effect=decode), \
                mock.patch.object(audit, "_partial_outputs", side_effect=lambda b: fragments.get(b, set())):
            for order in ([b"one", b"two"], [b"two", b"one"]):
                edges[b"root"] = order
                self.assertEqual(scan_observable_bytes_v2(b"root", markers=("end",)), ["end"])

    def test_v1_bundle_markers_untouched(self) -> None:
        from evaluations.world_export_bundle_v1 import FORBIDDEN_OBSERVABLE_MARKERS

        self.assertEqual(len(FORBIDDEN_OBSERVABLE_MARKERS), 9)
        self.assertIn("evaluation/hidden", FORBIDDEN_OBSERVABLE_MARKERS)

    def test_condition11_salted_256bit_csprng_and_commitment_verification(self) -> None:
        with mock.patch("evaluations.world_export_bundle_v2.secrets.token_bytes", wraps=__import__("secrets").token_bytes) as spy:
            ctx_a = generate_salted_hidden_eval_context(run_id="EVAL-RUN-001")
            ctx_b = generate_salted_hidden_eval_context(run_id="EVAL-RUN-001")
            self.assertEqual(spy.call_count, 2)

        self.assertEqual(ctx_a["public_commitment"]["salt_source"], "OS_CSPRNG")
        self.assertIs(ctx_a["public_commitment"]["reproducible_from_repo_only"], False)
        self.assertTrue(verify_salted_hidden_eval_commitment(ctx_a["public_commitment"], ctx_a["hidden_secret_record"]))
        self.assertFalse(verify_salted_hidden_eval_commitment(ctx_a["public_commitment"], ctx_b["hidden_secret_record"]))
        # Prove full 256-bit seed produces distinct RNG outputs in np.random.default_rng(SeedSequence)
        draw_a = float(np.random.default_rng(np.random.SeedSequence(int(ctx_a["hidden_secret_record"]["derived_seed_256bit"]))).random())
        draw_b = float(np.random.default_rng(np.random.SeedSequence(int(ctx_b["hidden_secret_record"]["derived_seed_256bit"]))).random())
        self.assertNotEqual(draw_a, draw_b)

        fixed_salt = b"0123456789abcdef0123456789abcdef"
        det = generate_salted_hidden_eval_context(run_id="EVAL-DET", salt_bytes=fixed_salt)
        self.assertEqual(det["public_commitment"]["salt_source"], "CALLER_SUPPLIED")
        self.assertIsNone(det["public_commitment"]["reproducible_from_repo_only"])
        self.assertTrue(verify_salted_hidden_eval_commitment(det["public_commitment"], det["hidden_secret_record"]))

    def test_condition11_order_independent_priors_nested_ndjson_parquet_and_fail_closed(self) -> None:
        rng = np.random.default_rng(20261129)
        t = np.arange(40, dtype=float)
        hidden_truth_temp = 528.0 + 3.5 * np.sin(0.2 * t) + 0.4 * rng.normal(size=40)
        clean_obs_flow = 38.5 + 1.2 * np.cos(0.11 * t) + 0.8 * rng.normal(size=40)
        hidden_prior_vec = [0.9978, 0.005, 0.009, 0.24, 0.93]
        ctx = generate_salted_hidden_eval_context(run_id="LEAK-TEST-01")
        sec = ctx["hidden_secret_record"]

        # Clean multi-format payloads pass with 0 findings (including constant column + short skipped input recorded)
        csv_clean = "idx,flow\n" + "\n".join(f"{i},{v:.4f}" for i, v in enumerate(clean_obs_flow)) + "\n"
        ndjson_clean = "\n".join(json.dumps({"commitInfo": {"version": i, "val": float(v)}}) for i, v in enumerate(clean_obs_flow))
        res_clean = detect_value_and_series_leaks(
            {
                "observable/tags.parquet": _parquet_bytes({"flow": clean_obs_flow.tolist(), "const_flag": [1.0] * 40}),
                "observable/summary.json": json.dumps({"series": clean_obs_flow.tolist()}).encode("utf-8"),
                "observable/tags.csv": csv_clean.encode("utf-8"),
                "observable/_delta_log/000000.json": ndjson_clean.encode("utf-8"),
            },
            hidden_series={"fcc_true_t_rxr": hidden_truth_temp.tolist(), "too_short": [1.0, 2.0, 3.0]},
            hidden_prior_fingerprints={"cdu_disturbance_priors": hidden_prior_vec},
            hidden_secret_record=sec,
        )
        self.assertTrue(res_clean["passed"], res_clean)
        self.assertEqual(len(res_clean["skipped_hidden_inputs"]), 1)

        # N1a: sort_keys=True JSON dict with extra interleaved key MUST catch prior fingerprint
        sorted_prior_json = json.dumps(
            {"a_extra": 42.0, "jump_prob": 0.009, "jump_sigma": 0.24, "phi": 0.9978, "sigma_base": 0.005, "smooth_phi": 0.93},
            sort_keys=True,
        ).encode("utf-8")
        r_n1a = detect_value_and_series_leaks({"observable/p.json": sorted_prior_json}, hidden_prior_fingerprints={"cdu": hidden_prior_vec})
        self.assertFalse(r_n1a["passed"])
        self.assertEqual(r_n1a["findings"][0]["kind"], "HIDDEN_PRIOR_FINGERPRINT_LEAK")

        # N1b: 1-row CSV with one prior per column MUST catch prior fingerprint
        one_row_csv = "a,b,c,d,e\n0.93,0.005,0.9978,0.24,0.009\n".encode("utf-8")
        r_n1b = detect_value_and_series_leaks({"observable/p.csv": one_row_csv}, hidden_prior_fingerprints={"cdu": hidden_prior_vec})
        self.assertFalse(r_n1b["passed"])
        self.assertEqual(r_n1b["findings"][0]["kind"], "HIDDEN_PRIOR_FINGERPRINT_LEAK")

        # N2a: Nested NDJSON path `commitInfo.val` leaking hidden series MUST be caught
        ndjson_leak = "\n".join(json.dumps({"commitInfo": {"version": i, "val": float(v)}}) for i, v in enumerate(hidden_truth_temp))
        r_n2a = detect_value_and_series_leaks(
            {"observable/_delta_log/000001.json": ndjson_leak.encode("utf-8")},
            hidden_series={"fcc_true_t_rxr": hidden_truth_temp.tolist()},
        )
        self.assertFalse(r_n2a["passed"])

        # N2b: BOTH column-major [[t, v], ...] AND row-major [hidden_40, other_40] 2D arrays MUST be caught (B3)
        row_arr = json.dumps([[i, float(1.8 * v + 32.0)] for i, v in enumerate(hidden_truth_temp)]).encode("utf-8")
        r_n2b = detect_value_and_series_leaks(
            {"observable/rows.json": row_arr},
            hidden_series={"fcc_true_t_rxr": hidden_truth_temp.tolist()},
        )
        self.assertFalse(r_n2b["passed"])

        row_major = json.dumps({"series": [hidden_truth_temp.tolist(), clean_obs_flow.tolist()]}).encode("utf-8")
        r_n2c = detect_value_and_series_leaks(
            {"observable/row_major.json": row_major},
            hidden_series={"fcc_true_t_rxr": hidden_truth_temp.tolist()},
        )
        self.assertFalse(r_n2c["passed"])

        # R5-B1: 39-of-40 rescaled Parquet list<double> pairs, 39-of-40 rescaled wide 1-row CSV,
        # decimated h[::2] copy, duplicate CSV headers, and duplicate JSON keys MUST all fail with specific kinds!
        pq_pairs_39 = _parquet_bytes({"pairs": [[float(i), float(1.8 * v + 32.0)] for i, v in enumerate(hidden_truth_temp[:39])]})
        r_pq_pairs = detect_value_and_series_leaks({"observable/pairs.parquet": pq_pairs_39}, hidden_series={"h": hidden_truth_temp.tolist()})
        self.assertFalse(r_pq_pairs["passed"])
        self.assertEqual(r_pq_pairs["findings"][0]["kind"], "SUBSET_SLICE_SERIES_LEAK")

        wide_csv_39 = (",".join(f"c{i}" for i in range(39)) + "\n" + ",".join(f"{1.8 * v + 32.0:.6f}" for v in hidden_truth_temp[:39]) + "\n").encode("utf-8")
        r_wide_39 = detect_value_and_series_leaks({"observable/wide.csv": wide_csv_39}, hidden_series={"h": hidden_truth_temp.tolist()})
        self.assertFalse(r_wide_39["passed"])
        self.assertEqual(r_wide_39["findings"][0]["kind"], "SUBSET_SLICE_SERIES_LEAK")

        r_decim = detect_value_and_series_leaks(
            {"observable/decim.parquet": _parquet_bytes({"evens": hidden_truth_temp[::2].tolist()})},
            hidden_series={"h": hidden_truth_temp.tolist()},
        )
        self.assertFalse(r_decim["passed"])
        self.assertEqual(r_decim["findings"][0]["kind"], "DECIMATED_SUBSET_SERIES_VALUE_LEAK")

        dup_hdr_csv = ("x,x\n" + "\n".join(f"{v:.6f},{c:.6f}" for v, c in zip(hidden_truth_temp, clean_obs_flow)) + "\n").encode("utf-8")
        r_dup_csv = detect_value_and_series_leaks({"observable/dup.csv": dup_hdr_csv}, hidden_series={"h": hidden_truth_temp.tolist()})
        self.assertFalse(r_dup_csv["passed"])
        self.assertEqual(r_dup_csv["findings"][0]["kind"], "EXACT_OR_PERMUTED_SERIES_VALUE_LEAK")

        r_dup_json = detect_value_and_series_leaks({"observable/dup.json": b'{"x":[1,2,3],"x":[4,5,6]}'})
        self.assertFalse(r_dup_json["passed"])
        self.assertEqual(r_dup_json["findings"][0]["kind"], "UNSCANNED_PAYLOAD_ERROR")

        # R6-B1: Leading text label column in wide CSV + null-padded decimated Parquet column MUST be caught!
        labeled_wide_csv = (
            "tag," + ",".join(f"c{i}" for i in range(39)) + "\n"
            + "FCC_T," + ",".join(f"{1.8 * v + 32.0:.6f}" for v in hidden_truth_temp[:39]) + "\n"
        ).encode("utf-8")
        r_lbl = detect_value_and_series_leaks({"observable/lbl.csv": labeled_wide_csv}, hidden_series={"h": hidden_truth_temp.tolist()})
        self.assertFalse(r_lbl["passed"])
        self.assertEqual(r_lbl["findings"][0]["kind"], "SUBSET_SLICE_SERIES_LEAK")

        padded_decim = _parquet_bytes({"p": hidden_truth_temp[::2].tolist() + [None] * 20})
        r_pad = detect_value_and_series_leaks({"observable/pad.parquet": padded_decim}, hidden_series={"h": hidden_truth_temp.tolist()})
        self.assertFalse(r_pad["passed"])
        self.assertEqual(r_pad["findings"][0]["kind"], "DECIMATED_SUBSET_SERIES_VALUE_LEAK")

        # R6-B2: Keyed JSON object, 41-row shuffled+padded column, Parquet pairs with a null row, and wide Parquet row!
        keyed_obj = json.dumps({f"t{i:02d}": float(v) for i, v in enumerate(hidden_truth_temp)}).encode("utf-8")
        r_keyed = detect_value_and_series_leaks({"observable/keyed.json": keyed_obj}, hidden_series={"h": hidden_truth_temp.tolist()})
        self.assertFalse(r_keyed["passed"])
        self.assertEqual(r_keyed["findings"][0]["kind"], "EXACT_OR_PERMUTED_SERIES_VALUE_LEAK")

        shuf_41 = hidden_truth_temp.copy().tolist()
        rng.shuffle(shuf_41)
        shuf_41.append(999.0)
        r_shuf41 = detect_value_and_series_leaks(
            {"observable/shuf41.parquet": _parquet_bytes({"s": shuf_41})}, hidden_series={"h": hidden_truth_temp.tolist()}
        )
        self.assertFalse(r_shuf41["passed"])
        self.assertEqual(r_shuf41["findings"][0]["kind"], "PARTIAL_OR_OUTLIER_SERIES_VALUE_OVERLAP_LEAK")

        pq_pairs_null = _parquet_bytes({"pairs": [None if i == 3 else [float(i), float(1.8 * v + 32.0)] for i, v in enumerate(hidden_truth_temp)]})
        r_pq_null = detect_value_and_series_leaks({"observable/pnull.parquet": pq_pairs_null}, hidden_series={"h": hidden_truth_temp.tolist()})
        self.assertFalse(r_pq_null["passed"])
        self.assertEqual(r_pq_null["findings"][0]["kind"], "AFFINE_RESCALED_SERIES_LEAK")

        wide_pq = _parquet_bytes({"tag": ["FCC_T"], **{f"c{i}": [float(v)] for i, v in enumerate(hidden_truth_temp[:39])}})
        r_wide_pq = detect_value_and_series_leaks({"observable/wide.parquet": wide_pq}, hidden_series={"h": hidden_truth_temp.tolist()})
        self.assertFalse(r_wide_pq["passed"])
        self.assertEqual(r_wide_pq["findings"][0]["kind"], "SUBSET_SLICE_SERIES_LEAK")

        # R7-B1: Equal-length column with 1 foreign outlier (sentinel 999.0) & wide row with numeric label MUST fail!
        leak_outlier = hidden_truth_temp.copy()
        leak_outlier[3] = 999.0
        r_out = detect_value_and_series_leaks(
            {"observable/out.parquet": _parquet_bytes({"s": leak_outlier.tolist()})}, hidden_series={"h": hidden_truth_temp.tolist()}
        )
        self.assertFalse(r_out["passed"])
        self.assertIn(r_out["findings"][0]["kind"], {"AFFINE_RESCALED_SERIES_LEAK", "PARTIAL_OR_OUTLIER_SERIES_VALUE_OVERLAP_LEAK"})

        # R7-B2: Dict of records (orient='index', rescaled) AND ragged 2D row list (rescaled) MUST fail!
        idx_obj = {str(i): {"t": i, "v": float(1.8 * v + 32.0)} for i, v in enumerate(hidden_truth_temp)}
        r_idx = detect_value_and_series_leaks(
            {"observable/idx.json": json.dumps(idx_obj).encode("utf-8")}, hidden_series={"h": hidden_truth_temp.tolist()}
        )
        self.assertFalse(r_idx["passed"])
        self.assertEqual(r_idx["findings"][0]["kind"], "AFFINE_RESCALED_SERIES_LEAK")

        ragged_2d = [[i, float(1.8 * v + 32.0)] if i < 39 else [i, float(1.8 * v + 32.0), 0.0] for i, v in enumerate(hidden_truth_temp)]
        r_rag = detect_value_and_series_leaks(
            {"observable/rag.json": json.dumps(ragged_2d).encode("utf-8")}, hidden_series={"h": hidden_truth_temp.tolist()}
        )
        self.assertFalse(r_rag["passed"])
        self.assertEqual(r_rag["findings"][0]["kind"], "AFFINE_RESCALED_SERIES_LEAK")

        # R8-B1: Rescaled column with -999.0 outlier AND wide row with numeric label `101` + 39 rescaled values!
        rescaled_outlier = 1.8 * hidden_truth_temp.copy() + 32.0
        rescaled_outlier[3] = -999.0
        r_ro = detect_value_and_series_leaks(
            {"observable/ro.parquet": _parquet_bytes({"s": rescaled_outlier.tolist()})}, hidden_series={"h": hidden_truth_temp.tolist()}
        )
        self.assertFalse(r_ro["passed"])
        self.assertEqual(r_ro["findings"][0]["kind"], "AFFINE_RESCALED_SERIES_LEAK")

        num_lbl_csv = (
            "tag," + ",".join(f"c{i}" for i in range(39)) + "\n"
            + "101," + ",".join(f"{1.8 * v + 32.0:.6f}" for v in hidden_truth_temp[:39]) + "\n"
        ).encode("utf-8")
        r_nl = detect_value_and_series_leaks({"observable/nl.csv": num_lbl_csv}, hidden_series={"h": hidden_truth_temp.tolist()})
        self.assertFalse(r_nl["passed"])
        self.assertEqual(r_nl["findings"][0]["kind"], "AFFINE_RESCALED_SERIES_LEAK")

        # R8-B2: dict-of-rows, 2D rows + "EOF" string sentinel, and 2-level nested dict-of-records!
        for name, payload in (
            ("dict_rows.json", {str(i): [i, float(1.8 * v + 32.0)] for i, v in enumerate(hidden_truth_temp)}),
            ("rows_eof.json", [[i, float(1.8 * v + 32.0)] for i, v in enumerate(hidden_truth_temp)] + ["EOF"]),
            ("deep_idx.json", {"data": {str(i): {"m": {"v": float(1.8 * v + 32.0)}} for i, v in enumerate(hidden_truth_temp)}}),
        ):
            res_b2 = detect_value_and_series_leaks(
                {f"observable/{name}": json.dumps(payload).encode("utf-8")}, hidden_series={"h": hidden_truth_temp.tolist()}
            )
            self.assertFalse(res_b2["passed"], name)

        # R8-B3: 200-value (>4x) stride-5 interleaved exact copy MUST fail at tight 1e-12 tolerance
        long_col = np.column_stack(
            [hidden_truth_temp, clean_obs_flow, clean_obs_flow + 1.0, clean_obs_flow + 2.0, clean_obs_flow + 3.0]
        ).ravel()
        r_long = detect_value_and_series_leaks(
            {"observable/long.parquet": _parquet_bytes({"value": long_col.tolist()})}, hidden_series={"h": hidden_truth_temp.tolist()}
        )
        self.assertFalse(r_long["passed"])

        # R9-B1: Mixed 2D list containing non-list scalar rows, mapping rows, NDJSON array+record lines, and prior scalars!
        r_mix_s = detect_value_and_series_leaks(
            {"observable/ms.json": json.dumps({"series": [[0, 0], [1, 1], *hidden_truth_temp.tolist()]}).encode("utf-8")},
            hidden_series={"h": hidden_truth_temp.tolist()},
        )
        self.assertFalse(r_mix_s["passed"])
        r_mix_m = detect_value_and_series_leaks(
            {"observable/mm.json": json.dumps([[0, 0], [1, 1], {"v": hidden_truth_temp.tolist()}]).encode("utf-8")},
            hidden_series={"h": hidden_truth_temp.tolist()},
        )
        self.assertFalse(r_mix_m["passed"])
        nd_mix = "[0,0]\n[1,1]\n" + "\n".join(json.dumps({"v": float(v)}) for v in hidden_truth_temp)
        r_mix_nd = detect_value_and_series_leaks(
            {"observable/mnd.jsonl": nd_mix.encode("utf-8")}, hidden_series={"h": hidden_truth_temp.tolist()}
        )
        self.assertFalse(r_mix_nd["passed"])
        r_mix_p = detect_value_and_series_leaks(
            {"observable/mp.json": json.dumps({"p": [[0, 1], [2, 3], *hidden_prior_vec]}).encode("utf-8")},
            hidden_prior_fingerprints={"cdu": hidden_prior_vec},
        )
        self.assertFalse(r_mix_p["passed"])

        # Tiny-MAD clean observable series (std ~ 1e-6) must NOT false-positive as an affine leak!
        tiny_clean = (500.0 + 1e-6 * np.sin(0.3 * t)).tolist()
        r_tiny = detect_value_and_series_leaks(
            {"observable/tiny.parquet": _parquet_bytes({"v": tiny_clean})}, hidden_series={"h": hidden_truth_temp.tolist()}
        )
        self.assertTrue(r_tiny["passed"], r_tiny)

        # Generated 18-cell matrix: (exact, permuted, affine) x (none, outlier, gap) x (column, records)
        for transform in ("exact", "permuted", "affine"):
            for damage in ("none", "outlier", "gap"):
                arr: list[float | None] = list(hidden_truth_temp.tolist())
                if transform == "affine":
                    arr = [1.8 * float(x) + 32.0 for x in arr]
                elif transform == "permuted":
                    tmp_arr = np.asarray(arr, dtype=float)
                    rng.shuffle(tmp_arr)
                    arr = tmp_arr.tolist()
                if damage == "outlier":
                    arr[5] = -999.0
                elif damage == "gap":
                    arr[5] = None
                r_col = detect_value_and_series_leaks(
                    {"observable/m.parquet": _parquet_bytes({"v": arr})}, hidden_series={"h": hidden_truth_temp.tolist()}
                )
                self.assertFalse(r_col["passed"], f"Matrix fail: {transform}/{damage}/column")
                r_rec = detect_value_and_series_leaks(
                    {"observable/m.json": json.dumps([{"v": x} for x in arr]).encode("utf-8")},
                    hidden_series={"h": hidden_truth_temp.tolist()},
                )
                self.assertFalse(r_rec["passed"], f"Matrix fail: {transform}/{damage}/records")

        # B4: Parquet with null preservation, string-encoded numbers, and Decimal column
        with_null = [None if i == 5 else f"{v:.6f}" for i, v in enumerate(hidden_truth_temp)]
        r_null_str = detect_value_and_series_leaks(
            {"observable/str_null.parquet": _parquet_bytes({"s": with_null})},
            hidden_series={"fcc_true_t_rxr": hidden_truth_temp.tolist()},
        )
        self.assertFalse(r_null_str["passed"])

        dec_col = [Decimal(f"{v:.4f}") for v in hidden_truth_temp]
        r_dec = detect_value_and_series_leaks(
            {"observable/dec.parquet": _parquet_bytes({"d": dec_col})},
            hidden_series={"fcc_true_t_rxr": hidden_truth_temp.tolist()},
        )
        self.assertFalse(r_dec["passed"])

        # Permuted + rescaled + static prefix + derived_seed_hex via hidden_secret_record
        pr = 1.8 * hidden_truth_temp.copy() + 32.0
        rng.shuffle(pr)
        self.assertFalse(
            detect_value_and_series_leaks(
                {"observable/pr.parquet": _parquet_bytes({"x": pr.tolist()})},
                hidden_series={"fcc_true_t_rxr": hidden_truth_temp.tolist()},
            )["passed"]
        )
        self.assertFalse(
            detect_value_and_series_leaks(
                {"observable/seed.json": json.dumps({"note": sec["derived_seed_hex"]}).encode("utf-8")},
                hidden_secret_record=sec,
            )["passed"]
        )
        self.assertFalse(
            detect_value_and_series_leaks({"observable/pref.json": json.dumps({"note": "PPC-HIDDEN-SCOREKEY-abc"}).encode("utf-8")})["passed"]
        )

        # B3 fail-closed: corrupt Parquet, corrupt JSON, corrupt CSV, and unsupported .bin ALL fail closed
        for bad_path, bad_bytes in (
            ("observable/bad.parquet", b"PAR1corrupt"),
            ("observable/bad.json", b"{not valid json"),
            ("observable/bad.csv", b""),
            ("observable/blob.bin", b"\x00\x01\x02\x03"),
        ):
            r_bad = detect_value_and_series_leaks({bad_path: bad_bytes})
            self.assertFalse(r_bad["passed"], bad_path)
            self.assertTrue(any(f["kind"] == "UNSCANNED_PAYLOAD_ERROR" for f in r_bad["findings"]), r_bad)

    def test_condition12_isolated_cutoffs_and_mutants(self) -> None:
        records = build_canonical_scenario_b_observable_records()

        # Exporter rejects missing required timestamp
        bad_kpi = [dict(records["kpi_facts"][0])]
        del bad_kpi[0]["delivered_at_utc"]
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                export_cutoff_scoped_observable_bundle(
                    tmp, as_of_utc="2026-06-15T10:00:00Z", cutoff_slug="bad",
                    tank_movements=records["tank_movements"], assay_publications=records["assay_publications"], kpi_facts=bad_kpi,
                )

        # Clean cutoffs: 07:30Z (empty schema preserved), 10:00Z, 13:12Z (blocks S2-L2), 13:15Z + compose with leak detector
        with tempfile.TemporaryDirectory() as tmp:
            for ts, slug, exp_pubs, exp_rels in (
                ("2026-06-15T07:30:00Z", "scn_b_0730z", [], []),
                ("2026-06-15T10:00:00Z", "scn_b_1000z", ["S2-P1"], ["S2-L1"]),
                ("2026-06-15T13:12:00Z", "scn_b_1312z", ["S2-P1", "S2-P2"], ["S2-L1"]),
                ("2026-06-15T13:15:00Z", "scn_b_1315z", ["S2-P1", "S2-P2"], ["S2-L1", "S2-L2"]),
            ):
                m = export_cutoff_scoped_observable_bundle(tmp, as_of_utc=ts, cutoff_slug=slug, **records)
                self.assertEqual(m["included_publication_ids"], exp_pubs)
                self.assertEqual(m["included_release_ids"], exp_rels)
                cdir = Path(tmp) / "observable" / "cutoffs" / slug
                chk = verify_cutoff_scoped_delivery(cdir, as_of_utc=ts)
                self.assertTrue(chk["passed"], chk)
                # Compose Condition 11 leak detector over Condition 12 exported cutoff files
                payloads = {f"{slug}/{p.name}": p.read_bytes() for p in cdir.iterdir() if p.is_file()}
                self.assertTrue(detect_value_and_series_leaks(payloads)["passed"])

        # Isolated Mutant 1: post-cutoff row injected WITH rehashed manifest -> caught specifically by timestamp violation!
        with tempfile.TemporaryDirectory() as tmp:
            export_cutoff_scoped_observable_bundle(tmp, as_of_utc="2026-06-15T10:00:00Z", cutoff_slug="m1", **records)
            cdir = Path(tmp) / "observable" / "cutoffs" / "m1"
            pq.write_table(pa.Table.from_pylist(records["kpi_facts"]), cdir / "kpi_facts.parquet")
            _rehash_manifest(cdir)
            chk = verify_cutoff_scoped_delivery(cdir, as_of_utc="2026-06-15T10:00:00Z")
            self.assertFalse(chk["passed"])
            self.assertTrue(any("> as_of_utc=" in v for v in chk["violations"]), chk["violations"])

        # Isolated Mutant 2: missing `delivered_at_utc` WITH rehashed manifest -> caught specifically by missing timestamp!
        with tempfile.TemporaryDirectory() as tmp:
            export_cutoff_scoped_observable_bundle(tmp, as_of_utc="2026-06-15T13:15:00Z", cutoff_slug="m2", **records)
            cdir = Path(tmp) / "observable" / "cutoffs" / "m2"
            epm = json.loads((cdir / "epm_kpi_fixture.json").read_text(encoding="utf-8"))
            del epm["kpis"][0]["delivered_at_utc"]
            (cdir / "epm_kpi_fixture.json").write_text(json.dumps(epm), encoding="utf-8")
            _rehash_manifest(cdir)
            chk = verify_cutoff_scoped_delivery(cdir, as_of_utc="2026-06-15T13:15:00Z")
            self.assertFalse(chk["passed"])
            self.assertTrue(any("missing required timestamp field 'delivered_at_utc'" in v for v in chk["violations"]), chk["violations"])

        # Isolated Mutant 3: subdirectory containing hidden post-cutoff data (N3) -> rejected!
        with tempfile.TemporaryDirectory() as tmp:
            export_cutoff_scoped_observable_bundle(tmp, as_of_utc="2026-06-15T10:00:00Z", cutoff_slug="m3", **records)
            cdir = Path(tmp) / "observable" / "cutoffs" / "m3"
            (cdir / "extra").mkdir()
            chk = verify_cutoff_scoped_delivery(cdir, as_of_utc="2026-06-15T10:00:00Z")
            self.assertFalse(chk["passed"])
            self.assertTrue(any("non-file entry" in v for v in chk["violations"]), chk["violations"])

        # Isolated Mutant 4: Parquet-vs-JSON value parity mismatch WITH rehashed manifest -> caught specifically by parity check!
        with tempfile.TemporaryDirectory() as tmp:
            export_cutoff_scoped_observable_bundle(tmp, as_of_utc="2026-06-15T13:15:00Z", cutoff_slug="m4", **records)
            cdir = Path(tmp) / "observable" / "cutoffs" / "m4"
            epm = json.loads((cdir / "epm_kpi_fixture.json").read_text(encoding="utf-8"))
            epm["kpis"][1]["value"] = 999.0
            (cdir / "epm_kpi_fixture.json").write_text(json.dumps(epm), encoding="utf-8")
            _rehash_manifest(cdir)
            chk = verify_cutoff_scoped_delivery(cdir, as_of_utc="2026-06-15T13:15:00Z")
            self.assertFalse(chk["passed"])
            self.assertTrue(any("parity mismatch" in v for v in chk["violations"]), chk["violations"])

        # Isolated Mutant 5: missing required Parquet artifact
        with tempfile.TemporaryDirectory() as tmp:
            export_cutoff_scoped_observable_bundle(tmp, as_of_utc="2026-06-15T10:00:00Z", cutoff_slug="m5", **records)
            cdir = Path(tmp) / "observable" / "cutoffs" / "m5"
            (cdir / "tank_movements.parquet").unlink()
            chk = verify_cutoff_scoped_delivery(cdir, as_of_utc="2026-06-15T10:00:00Z")
            self.assertFalse(chk["passed"])
            self.assertTrue(any("Missing required cutoff artifacts" in v for v in chk["violations"]), chk["violations"])

        # Isolated Mutant 6: raw SHA-256 digest tampering without rehashing manifest
        with tempfile.TemporaryDirectory() as tmp:
            export_cutoff_scoped_observable_bundle(tmp, as_of_utc="2026-06-15T10:00:00Z", cutoff_slug="m6", **records)
            cdir = Path(tmp) / "observable" / "cutoffs" / "m6"
            (cdir / "epm_kpi_fixture.json").write_text((cdir / "epm_kpi_fixture.json").read_text(encoding="utf-8") + " ", encoding="utf-8")
            chk = verify_cutoff_scoped_delivery(cdir, as_of_utc="2026-06-15T10:00:00Z")
            self.assertFalse(chk["passed"])
            self.assertTrue(any("SHA-256 mismatch" in v for v in chk["violations"]), chk["violations"])

        # Isolated Mutant 7: empty {} manifest or empty {} epm_kpi_fixture.json MUST fail closed (B1)
        with tempfile.TemporaryDirectory() as tmp:
            export_cutoff_scoped_observable_bundle(tmp, as_of_utc="2026-06-15T10:00:00Z", cutoff_slug="m7a", **records)
            cdir = Path(tmp) / "observable" / "cutoffs" / "m7a"
            (cdir / "cutoff_manifest.json").write_text("{}\n", encoding="utf-8")
            chk = verify_cutoff_scoped_delivery(cdir, as_of_utc="2026-06-15T10:00:00Z")
            self.assertFalse(chk["passed"])
            self.assertTrue(any("as_of_utc" in v for v in chk["violations"]), chk["violations"])

        with tempfile.TemporaryDirectory() as tmp:
            export_cutoff_scoped_observable_bundle(tmp, as_of_utc="2026-06-15T10:00:00Z", cutoff_slug="m7b", **records)
            cdir = Path(tmp) / "observable" / "cutoffs" / "m7b"
            (cdir / "epm_kpi_fixture.json").write_text("{}\n", encoding="utf-8")
            _rehash_manifest(cdir)
            chk = verify_cutoff_scoped_delivery(cdir, as_of_utc="2026-06-15T10:00:00Z")
            self.assertFalse(chk["passed"])
            self.assertTrue(any("missing required list key 'kpis'" in v for v in chk["violations"]), chk["violations"])

        # Isolated Mutant 8: JSON NaN value OR altered non-value field (`unit`) caught by full parity / strict JSON (B2)
        with tempfile.TemporaryDirectory() as tmp:
            export_cutoff_scoped_observable_bundle(tmp, as_of_utc="2026-06-15T13:15:00Z", cutoff_slug="m8a", **records)
            cdir = Path(tmp) / "observable" / "cutoffs" / "m8a"
            raw_epm = (cdir / "epm_kpi_fixture.json").read_text(encoding="utf-8").replace('"value": 0.0', '"value": NaN')
            (cdir / "epm_kpi_fixture.json").write_text(raw_epm, encoding="utf-8")
            _rehash_manifest(cdir)
            chk = verify_cutoff_scoped_delivery(cdir, as_of_utc="2026-06-15T13:15:00Z")
            self.assertFalse(chk["passed"])
            self.assertTrue(any("Non-finite JSON constant" in v for v in chk["violations"]), chk["violations"])

        with tempfile.TemporaryDirectory() as tmp:
            export_cutoff_scoped_observable_bundle(tmp, as_of_utc="2026-06-15T13:15:00Z", cutoff_slug="m8b", **records)
            cdir = Path(tmp) / "observable" / "cutoffs" / "m8b"
            epm = json.loads((cdir / "epm_kpi_fixture.json").read_text(encoding="utf-8"))
            epm["kpis"][0]["unit"] = "hours"
            (cdir / "epm_kpi_fixture.json").write_text(json.dumps(epm), encoding="utf-8")
            _rehash_manifest(cdir)
            chk = verify_cutoff_scoped_delivery(cdir, as_of_utc="2026-06-15T13:15:00Z")
            self.assertFalse(chk["passed"])
            self.assertTrue(any("parity mismatch" in v for v in chk["violations"]), chk["violations"])

    def test_condition11_43k_row_scale_calibration_zero_fp_and_full_recall(self) -> None:
        res = benchmark_43k_row_leak_detector(n_rows=43200, seed=20261129)
        self.assertTrue(res["passed"], res)
        self.assertEqual(res["clean_finding_count"], 0)
        self.assertEqual(res["false_positive_rate"], 0.0)
        self.assertEqual(res["recall_cases_detected"], 5)
        self.assertEqual(res["injected_leak_recall"], 1.0)
        # Guard against >60s uncalibrated regression while allowing shared CI runner variance (~6.4s observed on ubuntu-latest)
        self.assertLess(res["clean_elapsed_seconds"], 20.0)

        # Edge cases caught in 43,200-row columns: 1e7 DC offset, 1e30 early sentinel, and 35% outlier corruption
        rng = np.random.default_rng(77)
        h8 = np.array([1.2, 3.8, 0.5, 4.1, 2.9, 5.4, 1.7, 3.3], dtype=float)
        col_dc = 1e7 + rng.normal(0.0, 2.0, size=43200)
        col_dc[20000:20008] = 1e7 + 2.5 * h8 + 11.0
        r_dc = detect_value_and_series_leaks(
            {"observable/dc.parquet": _parquet_bytes({"v": col_dc.tolist()})},
            hidden_series={"h8": h8.tolist()},
        )
        self.assertFalse(r_dc["passed"], "Failed to catch 8-point affine leak on 1e7 DC column")

        col_sent = rng.normal(0.0, 2.0, size=43200)
        col_sent[5] = 1e30
        col_sent[25000:25008] = 1.7 * h8 - 4.0
        r_sent = detect_value_and_series_leaks(
            {"observable/sent.parquet": _parquet_bytes({"v": col_sent.tolist()})},
            hidden_series={"h8": h8.tolist()},
        )
        self.assertFalse(r_sent["passed"], "Failed to catch 8-point affine leak after 1e30 sentinel")

        h60 = 515.0 + 4.0 * np.sin(0.31 * np.arange(60)) + rng.normal(0.0, 0.7, size=60)
        col_out = rng.normal(500.0, 5.0, size=43200)
        corrupted = 1.9 * h60 + 25.0
        # Corrupt 21 of 60 points (35% outliers) while 39 points stay exact affine
        corrupted[::3] += 900.0
        col_out[15000:15060] = corrupted
        r_out = detect_value_and_series_leaks(
            {"observable/out35.parquet": _parquet_bytes({"v": col_out.tolist()})},
            hidden_series={"h60": h60.tolist()},
        )
        self.assertFalse(r_out["passed"], "Failed to catch 60-point affine leak with 35% outliers")

    def test_condition12_native_delta_cutoffs_and_mutants(self) -> None:
        from deltalake import DeltaTable, write_deltalake

        def _rehash_delta_manifest(cdir: Path, slug: str) -> None:
            mpath = cdir / "cutoff_manifest.json"
            m = json.loads(mpath.read_text(encoding="utf-8"))
            new_files: dict[str, dict[str, object]] = {}
            for p in sorted(f for f in cdir.rglob("*") if f.is_file()):
                rel = p.relative_to(cdir).as_posix()
                if rel == "cutoff_manifest.json":
                    continue
                raw = p.read_bytes()
                new_files[rel] = {
                    "relative_path": f"observable/cutoffs/{slug}/{rel}",
                    "bytes": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                }
            m["files"] = new_files
            mpath.write_text(json.dumps(m, indent=2, sort_keys=True) + "\n", encoding="utf-8")

        records = build_canonical_scenario_b_observable_records()
        expected = [
            ("cutoff_0730z", "2026-06-15T07:30:00Z", 0, [], []),
            ("cutoff_1000z", "2026-06-15T10:00:00Z", 1, ["S2-P1"], ["S2-L1"]),
            ("cutoff_1312z", "2026-06-15T13:12:00Z", 1, ["S2-P1", "S2-P2"], ["S2-L1"]),
            ("cutoff_1315z", "2026-06-15T13:15:00Z", 1, ["S2-P1", "S2-P2"], ["S2-L1", "S2-L2"]),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for slug, as_of, exp_mov, exp_pubs, exp_rels in expected:
                m = export_cutoff_scoped_delta_bundle(tmp, as_of_utc=as_of, cutoff_slug=slug, **records)
                self.assertEqual(m["delivery_format"], "delta")
                self.assertEqual(m["tank_movements_count"], exp_mov)
                self.assertEqual(m["included_publication_ids"], exp_pubs)
                self.assertEqual(m["included_release_ids"], exp_rels)

                cdir = Path(tmp) / "observable" / "cutoffs" / slug
                vrep = verify_cutoff_scoped_delta_delivery(cdir, as_of_utc=as_of)
                self.assertTrue(vrep["passed"], vrep)
                self.assertEqual(vrep["delta_tables_verified"], 3)

                dt_kpi = DeltaTable(str(cdir / "kpi_facts"))
                self.assertEqual(dt_kpi.version(), 0)
                self.assertEqual(len(dt_kpi.to_pyarrow_table(engine="datafusion").to_pylist()), len(exp_rels))
                self.assertTrue((cdir / "kpi_facts" / "_delta_log" / "00000000000000000000.json").is_file())

            # Double export into same cutoff directory (13:15Z then 07:30Z) MUST leave clean version-0 empty table
            export_cutoff_scoped_delta_bundle(tmp, as_of_utc="2026-06-15T13:15:00Z", cutoff_slug="dbl", **records)
            export_cutoff_scoped_delta_bundle(tmp, as_of_utc="2026-06-15T07:30:00Z", cutoff_slug="dbl", **records)
            cdbl = Path(tmp) / "observable" / "cutoffs" / "dbl"
            v_dbl = verify_cutoff_scoped_delta_delivery(cdbl, as_of_utc="2026-06-15T07:30:00Z")
            self.assertTrue(v_dbl["passed"], v_dbl)
            self.assertEqual(DeltaTable(str(cdbl / "kpi_facts")).version(), 0)
            self.assertEqual(list((cdbl / "kpi_facts").rglob("*.parquet")), [])

            # Mutant A: unattested extra file inside a Delta cutoff fails closed
            c1000 = Path(tmp) / "observable" / "cutoffs" / "cutoff_1000z"
            (c1000 / "kpi_facts" / "rogue.txt").write_text("rogue", encoding="utf-8")
            m_a = verify_cutoff_scoped_delta_delivery(c1000, as_of_utc="2026-06-15T10:00:00Z")
            self.assertFalse(m_a["passed"])
            self.assertTrue(any("Unattested files" in v for v in m_a["violations"]), m_a["violations"])
            (c1000 / "kpi_facts" / "rogue.txt").unlink()

            # Mutant B: deleting _delta_log JSON fails closed
            log_path = c1000 / "tank_movements" / "_delta_log" / "00000000000000000000.json"
            saved_log = log_path.read_bytes()
            log_path.unlink()
            m_b = verify_cutoff_scoped_delta_delivery(c1000, as_of_utc="2026-06-15T10:00:00Z")
            self.assertFalse(m_b["passed"])
            self.assertTrue(any("_delta_log" in v for v in m_b["violations"]), m_b["violations"])
            log_path.write_bytes(saved_log)

            # Mutant C: post-cutoff row in fresh version-0 Delta table with regenerated manifest fails on as_of_utc
            export_cutoff_scoped_delta_bundle(tmp, as_of_utc="2026-06-15T13:12:00Z", cutoff_slug="mc", **records)
            cmc = Path(tmp) / "observable" / "cutoffs" / "mc"
            import shutil as _shutil

            _shutil.rmtree(cmc / "kpi_facts")
            write_deltalake(str(cmc / "kpi_facts"), pa.Table.from_pylist(records["kpi_facts"]), mode="overwrite")
            _rehash_delta_manifest(cmc, "mc")
            m_c = verify_cutoff_scoped_delta_delivery(cmc, as_of_utc="2026-06-15T13:12:00Z")
            self.assertFalse(m_c["passed"])
            self.assertTrue(any("as_of_utc" in v for v in m_c["violations"]), m_c["violations"])

            # Mutant D: Delta version 1 time-travel history (old post-cutoff rows in v0, empty v1) fails closed
            export_cutoff_scoped_delta_bundle(tmp, as_of_utc="2026-06-15T13:15:00Z", cutoff_slug="md", **records)
            cmd = Path(tmp) / "observable" / "cutoffs" / "md"
            empty_kpi = pa.Table.from_pylist([], schema=pa.Table.from_pylist(records["kpi_facts"]).schema)
            write_deltalake(str(cmd / "kpi_facts"), empty_kpi, mode="overwrite")
            _rehash_delta_manifest(cmd, "md")
            m_d = verify_cutoff_scoped_delta_delivery(cmd, as_of_utc="2026-06-15T13:15:00Z")
            self.assertFalse(m_d["passed"])
            self.assertTrue(any("version" in v or "00000000000000000000.json" in v for v in m_d["violations"]), m_d["violations"])

            # Mutant E: orphan Parquet / non-.parquet (.pq, .csv, .PARQUET) files with regenerated manifest fail closed
            export_cutoff_scoped_delta_bundle(tmp, as_of_utc="2026-06-15T10:00:00Z", cutoff_slug="me", **records)
            cme = Path(tmp) / "observable" / "cutoffs" / "me"
            for rogue_name in ("orphan_leak.parquet", "orphan.pq", "ORPHAN.PARQUET", "leak.csv"):
                rogue_p = cme / "kpi_facts" / rogue_name
                if rogue_name.endswith(".csv"):
                    rogue_p.write_text("release_id\nS2-L2\n", encoding="utf-8")
                else:
                    pq.write_table(pa.Table.from_pylist(records["kpi_facts"]), rogue_p)
                _rehash_delta_manifest(cme, "me")
                m_e = verify_cutoff_scoped_delta_delivery(cme, as_of_utc="2026-06-15T10:00:00Z")
                self.assertFalse(m_e["passed"], f"Failed to reject orphan {rogue_name}")
                self.assertTrue(any("Orphan or mismatched files" in v for v in m_e["violations"]), m_e["violations"])
                rogue_p.unlink()

            # Mutant G: file:// URI and ../ traversal in add.path fail closed even with matching local filename
            for slug_g, bad_prefix in (("mg_uri", "file:///tmp/outside/"), ("mg_trav", "../../../../outside/")):
                export_cutoff_scoped_delta_bundle(tmp, as_of_utc="2026-06-15T10:00:00Z", cutoff_slug=slug_g, **records)
                cmg = Path(tmp) / "observable" / "cutoffs" / slug_g
                log_g = cmg / "kpi_facts" / "_delta_log" / "00000000000000000000.json"
                lines_g = []
                for ln in log_g.read_text(encoding="utf-8").splitlines():
                    obj = json.loads(ln)
                    if "add" in obj:
                        obj["add"]["path"] = bad_prefix + obj["add"]["path"]
                    lines_g.append(json.dumps(obj))
                log_g.write_text("\n".join(lines_g) + "\n", encoding="utf-8")
                _rehash_delta_manifest(cmg, slug_g)
                m_g = verify_cutoff_scoped_delta_delivery(cmg, as_of_utc="2026-06-15T10:00:00Z")
                self.assertFalse(m_g["passed"], f"Failed to reject {bad_prefix}")
                self.assertTrue(any("bare .parquet filename" in v for v in m_g["violations"]), m_g["violations"])

            # Mutant H: inline deletionVector / readerVersion 3 hiding post-cutoff row in physical Parquet fails closed
            export_cutoff_scoped_delta_bundle(tmp, as_of_utc="2026-06-15T10:00:00Z", cutoff_slug="mh", **records)
            cmh = Path(tmp) / "observable" / "cutoffs" / "mh"
            log_h = cmh / "kpi_facts" / "_delta_log" / "00000000000000000000.json"
            part_h = next((cmh / "kpi_facts").glob("*.parquet"))
            pq.write_table(pa.Table.from_pylist(records["kpi_facts"]), part_h)
            lines_h = []
            for ln in log_h.read_text(encoding="utf-8").splitlines():
                obj = json.loads(ln)
                if "protocol" in obj:
                    obj["protocol"]["minReaderVersion"] = 3
                    obj["protocol"]["minWriterVersion"] = 7
                    obj["protocol"]["readerFeatures"] = ["deletionVectors"]
                    obj["protocol"]["writerFeatures"] = ["deletionVectors"]
                if "add" in obj:
                    obj["add"]["deletionVector"] = {
                        "storageType": "i",
                        "pathOrInlineDv": "wi5b=00001000000000000001",
                        "sizeInBytes": 16,
                        "cardinality": 1,
                    }
                lines_h.append(json.dumps(obj))
            log_h.write_text("\n".join(lines_h) + "\n", encoding="utf-8")
            _rehash_delta_manifest(cmh, "mh")
            m_h = verify_cutoff_scoped_delta_delivery(cmh, as_of_utc="2026-06-15T10:00:00Z")
            self.assertFalse(m_h["passed"])
            self.assertTrue(any("minReaderVersion == 1" in v for v in m_h["violations"]), m_h["violations"])
            self.assertTrue(any("deletionVector" in v for v in m_h["violations"]), m_h["violations"])
            self.assertTrue(any("as_of_utc" in v for v in m_h["violations"]), m_h["violations"])

            # Mutant F: Delta/JSON KPI field parity mismatch + bad manifest metadata + extra empty subdir
            export_cutoff_scoped_delta_bundle(tmp, as_of_utc="2026-06-15T13:15:00Z", cutoff_slug="mf", **records)
            cmf = Path(tmp) / "observable" / "cutoffs" / "mf"
            epm = json.loads((cmf / "epm_kpi_fixture.json").read_text(encoding="utf-8"))
            epm["kpis"][0]["unit"] = "hours"
            (cmf / "epm_kpi_fixture.json").write_text(json.dumps(epm), encoding="utf-8")
            (cmf / "kpi_facts" / "extra_empty_dir").mkdir()
            mf_m = json.loads((cmf / "cutoff_manifest.json").read_text(encoding="utf-8"))
            mf_m["included_release_ids"] = ["WRONG"]
            mf_m["delta_tables"]["kpi_facts"]["row_count"] = 99
            (cmf / "cutoff_manifest.json").write_text(json.dumps(mf_m), encoding="utf-8")
            _rehash_delta_manifest(cmf, "mf")
            m_f = verify_cutoff_scoped_delta_delivery(cmf, as_of_utc="2026-06-15T13:15:00Z")
            self.assertFalse(m_f["passed"])
            self.assertTrue(any("parity mismatch" in v for v in m_f["violations"]), m_f["violations"])
            self.assertTrue(any("included_release_ids" in v for v in m_f["violations"]), m_f["violations"])
            self.assertTrue(any("row_count mismatch" in v for v in m_f["violations"]), m_f["violations"])
            self.assertTrue(any("Unexpected subdirectory" in v for v in m_f["violations"]), m_f["violations"])

    def test_phase2_v2_r2_attestation_integrity_and_mocked_hidden_first_publisher(self) -> None:
        raw_text = p2_pub.DEFAULT_EVIDENCE_PATH.read_text(encoding="utf-8")
        att = json.loads(raw_text)

        # Canonical digest check
        att_copy = {k: v for k, v in att.items() if k != "evidence_digest_sha256"}
        canonical = json.dumps(att_copy, sort_keys=True, separators=(",", ":")).encode("utf-8")
        self.assertEqual(att["evidence_digest_sha256"], hashlib.sha256(canonical).hexdigest())

        # Verify calibration, Delta cutoffs, leak scan, and R2 bucket separation
        self.assertEqual(att["delivery_format"], "delta")
        self.assertTrue(att["calibration_43k_row_scale"]["passed"])
        self.assertEqual(att["calibration_43k_row_scale"]["false_positive_rate"], 0.0)
        self.assertEqual(att["calibration_43k_row_scale"]["injected_leak_recall"], 1.0)
        self.assertEqual(att["leak_scan_summary"]["finding_count"], 0)
        self.assertEqual(att["hidden_r2_publication"]["bucket"], "pearland-petroleum-hidden")
        self.assertTrue(att["hidden_r2_publication"]["round_trip_verified"])
        self.assertEqual(att["observable_r2_publication"]["bucket"], "pearland-petroleum-corp")
        self.assertEqual(att["observable_r2_publication"]["delta_log_objects_uploaded"], 12)
        self.assertTrue(att["observable_r2_publication"]["all_objects_round_trip_verified"])

        # Zero secret fields in committed attestation
        for forbidden in (
            p2_pub.HIDDEN_CONTEXT_CANARY,
            "salt_hex",
            "derived_seed_hex",
            "derived_seed_256bit",
            "PPC-HIDDEN-SCOREKEY-",
        ):
            self.assertNotIn(forbidden, raw_text)

        # Mocked publisher run: hidden-first order, overwrite guard, and [10007] vs [10006] check
        stored: dict[tuple[str, str], bytes] = {}
        put_order: list[tuple[str, str]] = []

        def _fake_exists(bucket: str, key: str) -> bool:
            return (bucket, key) in stored

        def _fake_put(bucket: str, key: str, file_path: Path, content_type: str) -> dict[str, str]:
            raw = file_path.read_bytes()
            stored[(bucket, key)] = raw
            put_order.append((bucket, key))
            return {"etag": hashlib.md5(raw).hexdigest()}

        def _fake_get_sha(bucket: str, key: str) -> tuple[str, int]:
            raw = stored[(bucket, key)]
            return hashlib.sha256(raw).hexdigest(), len(raw)

        with tempfile.TemporaryDirectory() as td:
            out_ev = Path(td) / "v2_ev.json"
            with (
                mock.patch.object(p2_pub, "_cf_r2_object_exists", side_effect=_fake_exists),
                mock.patch.object(p2_pub, "_cf_r2_put", side_effect=_fake_put),
                mock.patch.object(p2_pub, "_cf_r2_get_sha256", side_effect=_fake_get_sha),
            ):
                pub_att = p2_pub.publish_phase2_v2_delta_bundle_to_r2(
                    bundle_id="PPC-V2-UNIT-MOCK",
                    evidence_path=out_ev,
                    run_43k_calibration=False,
                )
                self.assertEqual(put_order[0][0], "pearland-petroleum-hidden")
                self.assertTrue(all(b == "pearland-petroleum-corp" for b, _ in put_order[1:]))
                self.assertEqual(pub_att["observable_r2_publication"]["delta_log_objects_uploaded"], 12)

                # Overwrite refusal before any new put
                cnt_before = len(put_order)
                with self.assertRaises(FileExistsError):
                    p2_pub.publish_phase2_v2_delta_bundle_to_r2(
                        bundle_id="PPC-V2-UNIT-MOCK",
                        evidence_path=out_ev,
                        run_43k_calibration=False,
                    )
                self.assertEqual(len(put_order), cnt_before)

        fake_10007 = mock.Mock(returncode=1, stderr=b"Error: [10007] The specified key does not exist.")
        with mock.patch.object(p2_pub.subprocess, "run", return_value=fake_10007):
            self.assertFalse(p2_pub._cf_r2_object_exists("pearland-petroleum-hidden", "missing"))
        fake_10006 = mock.Mock(returncode=1, stderr=b"Error: [10006] The specified bucket does not exist.")
        with mock.patch.object(p2_pub.subprocess, "run", return_value=fake_10006):
            with self.assertRaises(RuntimeError):
                p2_pub._cf_r2_object_exists("pearland-petroleum-hidden", "missing")

    def test_j07_submicrosecond_rejection_and_flat_manifest_parity(self) -> None:
        from evaluations.world_export_bundle_v2 import parse_utc_iso

        # Sub-microsecond timestamps must raise rather than silently truncate in Python 3.12+.
        with self.assertRaises(ValueError):
            parse_utc_iso("2026-06-15T08:00:00.1234567Z")

        records = build_canonical_scenario_b_observable_records()
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                export_cutoff_scoped_observable_bundle(
                    tmp,
                    as_of_utc="2026-06-15T10:00:00.1234567Z",
                    cutoff_slug="bad_ts",
                    **records,
                )

            export_cutoff_scoped_observable_bundle(
                tmp, as_of_utc="2026-06-15T10:00:00Z", cutoff_slug="c", **records
            )
            cdir = Path(tmp) / "observable" / "cutoffs" / "c"
            mpath = cdir / "cutoff_manifest.json"
            original = json.loads(mpath.read_text(encoding="utf-8"))

            # Extra manifest entry rejected.
            bad_extra = json.loads(json.dumps(original))
            bad_extra["artifacts"]["ghost.parquet"] = {
                "relative_path": "observable/cutoffs/c/ghost.parquet",
                "bytes": 0,
                "sha256": "0" * 64,
            }
            mpath.write_text(json.dumps(bad_extra), encoding="utf-8")
            chk = verify_cutoff_scoped_delivery(cdir, as_of_utc="2026-06-15T10:00:00Z")
            self.assertFalse(chk["passed"])
            self.assertTrue(any("extra artifact entries" in v for v in chk["violations"]), chk["violations"])

            # Wrong included_publication_ids / included_release_ids rejected.
            bad_ids = json.loads(json.dumps(original))
            bad_ids["included_publication_ids"] = ["WRONG"]
            bad_ids["included_release_ids"] = ["WRONG"]
            mpath.write_text(json.dumps(bad_ids), encoding="utf-8")
            chk = verify_cutoff_scoped_delivery(cdir, as_of_utc="2026-06-15T10:00:00Z")
            self.assertFalse(chk["passed"])
            self.assertTrue(any("included_publication_ids" in v for v in chk["violations"]), chk["violations"])
            self.assertTrue(any("included_release_ids" in v for v in chk["violations"]), chk["violations"])

            # Mismatched filename, URI scheme, backslash, and cross-cutoff slug rejected on flat verifier.
            for bad_path in (
                "observable/cutoffs/c/other.parquet",
                "file:///tmp/evil/kpi_facts.parquet",
                "observable/cutoffs/wrong_slug/kpi_facts.parquet",
                "observable\\cutoffs\\c\\kpi_facts.parquet",
            ):
                bad_rel = json.loads(json.dumps(original))
                bad_rel["artifacts"]["kpi_facts.parquet"]["relative_path"] = bad_path
                mpath.write_text(json.dumps(bad_rel), encoding="utf-8")
                chk = verify_cutoff_scoped_delivery(cdir, as_of_utc="2026-06-15T10:00:00Z")
                self.assertFalse(chk["passed"], bad_path)
                self.assertTrue(any("invalid relative_path" in v for v in chk["violations"]), chk["violations"])

            # Unmodified bundle still passes cleanly.
            mpath.write_text(json.dumps(original), encoding="utf-8")
            self.assertTrue(verify_cutoff_scoped_delivery(cdir, as_of_utc="2026-06-15T10:00:00Z")["passed"])

            # Sibling Delta cutoff verifier enforces the same exact relative_path contract.
            export_cutoff_scoped_delta_bundle(
                tmp, as_of_utc="2026-06-15T10:00:00Z", cutoff_slug="d", **records
            )
            ddir = Path(tmp) / "observable" / "cutoffs" / "d"
            dmpath = ddir / "cutoff_manifest.json"
            dorig = json.loads(dmpath.read_text(encoding="utf-8"))
            for bad_path in (
                "observable/cutoffs/d/other.json",
                "file:///tmp/evil/epm_kpi_fixture.json",
                "observable/cutoffs/wrong_slug/epm_kpi_fixture.json",
            ):
                bad_d = json.loads(json.dumps(dorig))
                bad_d["files"]["epm_kpi_fixture.json"]["relative_path"] = bad_path
                dmpath.write_text(json.dumps(bad_d), encoding="utf-8")
                dchk = verify_cutoff_scoped_delta_delivery(ddir, as_of_utc="2026-06-15T10:00:00Z")
                self.assertFalse(dchk["passed"], bad_path)
                self.assertTrue(any("relative_path" in v for v in dchk["violations"]), dchk["violations"])
            dmpath.write_text(json.dumps(dorig), encoding="utf-8")
            self.assertTrue(verify_cutoff_scoped_delta_delivery(ddir, as_of_utc="2026-06-15T10:00:00Z")["passed"])

            # delta_tables relative_dir, file lists, extra keys, and epm_kpi_fixture.json cutoff_slug are enforced.
            bad_d_dir = json.loads(json.dumps(dorig))
            bad_d_dir["delta_tables"]["kpi_facts"]["relative_dir"] = "file:///tmp/evil/kpi_facts"
            bad_d_dir["delta_tables"]["kpi_facts"]["parquet_files"] = ["kpi_facts/wrong.parquet"]
            bad_d_dir["delta_tables"]["extra_tbl"] = {}
            dmpath.write_text(json.dumps(bad_d_dir), encoding="utf-8")
            dchk = verify_cutoff_scoped_delta_delivery(ddir, as_of_utc="2026-06-15T10:00:00Z")
            self.assertFalse(dchk["passed"])
            self.assertTrue(any("relative_dir" in v for v in dchk["violations"]), dchk["violations"])
            self.assertTrue(any("parquet_files" in v for v in dchk["violations"]), dchk["violations"])
            self.assertTrue(any("extra keys" in v for v in dchk["violations"]), dchk["violations"])
            dmpath.write_text(json.dumps(dorig), encoding="utf-8")

            # Tampered cutoff_slug in epm_kpi_fixture.json (even with rehashed manifest) fails closed.
            epm_path = ddir / "epm_kpi_fixture.json"
            epm_orig = epm_path.read_bytes()
            epm_bad = json.loads(epm_orig.decode("utf-8"))
            epm_bad["cutoff_slug"] = "other_slug"
            epm_bad_bytes = json.dumps(epm_bad, indent=2, sort_keys=True).encode("utf-8")
            epm_path.write_bytes(epm_bad_bytes)
            bad_slug_m = json.loads(json.dumps(dorig))
            bad_slug_m["files"]["epm_kpi_fixture.json"]["bytes"] = len(epm_bad_bytes)
            bad_slug_m["files"]["epm_kpi_fixture.json"]["sha256"] = hashlib.sha256(epm_bad_bytes).hexdigest()
            dmpath.write_text(json.dumps(bad_slug_m), encoding="utf-8")
            dchk = verify_cutoff_scoped_delta_delivery(ddir, as_of_utc="2026-06-15T10:00:00Z")
            self.assertFalse(dchk["passed"])
            self.assertTrue(any("cutoff_slug" in v for v in dchk["violations"]), dchk["violations"])

            # unit5a_access.py stays importable standalone without lakehouse/ on sys.path.
            import importlib.util
            import sys
            src_path = Path(__file__).resolve().parents[1] / "generators" / "unit5a_access.py"
            saved_lakehouse = {k: sys.modules.pop(k) for k in list(sys.modules) if k == "lakehouse" or k.startswith("lakehouse.")}
            saved_meta_path = list(sys.meta_path)
            try:
                class _BlockLakehouse:
                    @classmethod
                    def find_spec(cls, fullname, path, target=None):
                        if fullname == "lakehouse" or fullname.startswith("lakehouse."):
                            raise ModuleNotFoundError("blocked for standalone test")
                        return None
                sys.meta_path.insert(0, _BlockLakehouse)
                spec = importlib.util.spec_from_file_location("_unit5a_access_standalone", src_path)
                mod = importlib.util.module_from_spec(spec)
                assert spec.loader is not None
                spec.loader.exec_module(mod)
                self.assertIsNotNone(mod.instant("2026-06-15T10:00:00Z").tzinfo)
                with self.assertRaises(ValueError):
                    mod.instant("2026-06-15T10:00:00.1234567Z")
            finally:
                sys.meta_path[:] = saved_meta_path
                sys.modules.update(saved_lakehouse)


if __name__ == "__main__":
    unittest.main()
