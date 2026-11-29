#!/usr/bin/env python3
"""Isolated Fail-Closed Tests for ADR-0068 Conditions 11 & 12 (evaluations/world_export_bundle_v2.py)."""
from __future__ import annotations

from decimal import Decimal
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from evaluations.world_export_bundle_v2 import (
    build_canonical_scenario_b_observable_records,
    detect_value_and_series_leaks,
    export_cutoff_scoped_observable_bundle,
    generate_salted_hidden_eval_context,
    verify_cutoff_scoped_delivery,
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


if __name__ == "__main__":
    unittest.main()
