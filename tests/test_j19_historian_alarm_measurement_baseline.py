#!/usr/bin/env python3
"""J19 Verification: Historian, Alarm, and Measurement Behavior vs Independent Baseline.

Covers:
- 5-seed recorded-world replay (2026112901..2026112905) across all 47 v2 tags at
  contract `sample_seconds`, asserting null-prior relative error <= 1e-12, zero
  canonical world/KPI digest change, SDT CompDev/CompMax bounds, and E3 < 1% outside
  declared trip windows.
- References committed WM-1 Level E E1 imbalance (5-seed median 2.46% / p95 3.56%)
  without modifying `fixtures/golden/wm1_level_e_validation_evidence.json`.
- Negative and mutant controls:
  (a) dropped QUALITY_BAD sample on an interpolated chord -> `missing_quality_transitions`
  (b) reversed `query_timestamps` -> raises ValueError & `reordered_samples`
  (c) hidden truth perturbation -> `physical_changes` & breaks digest parity
  (d) deliberately active/positive alarm control (excursion + flood burst) + trip-window exclusion
  (e) valid interior compressed point -> classified solely as `compressed_samples`
"""
from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from evaluations.j19_baseline_verification import (
    DEFAULT_SEEDS,
    _build_kernel_for_seed,
    _compute_kpi_snapshot_digest,
    independent_alarm_reference,
    record_world_baseline,
    replay_measurement_layer,
)
from generators.world_kernel import evaluate_refinery_plant_snapshot
from ot.alarm_manager import AlarmConfig, AlarmEvent, ISA182AlarmManager
from ot.j19_diff import (
    classify_series_differences,
    evaluate_e3_outside_trip_windows,
    independent_reconstruct_and_audit,
)
from ot.sdt_historian import (
    HistorianSample,
    QUALITY_BAD,
    QUALITY_GOOD,
    reconstruct_linear,
    verify_sdt_bounds,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
DESIGN_BASIS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml"
WM1_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "wm1_level_e_validation_evidence.json"


class TestJ19HistorianAlarmMeasurementBaseline(unittest.TestCase):
    def test_five_seed_recorded_world_replay_null_and_full(self):
        # Verify committed WM-1 evidence stays intact and records the E1 baseline (2.46% / 3.56%).
        wm1 = json.loads(WM1_EVIDENCE_PATH.read_text(encoding="utf-8"))
        e1 = wm1["level_e_operational_realism"]["e1_raw_plant_mass_imbalance"]
        self.assertAlmostEqual(float(e1["median_daily_imbalance_pct"]), 2.4617, places=2)
        self.assertAlmostEqual(float(e1["p95_daily_imbalance_pct"]), 3.5583, places=2)
        self.assertEqual(tuple(wm1["validation_seeds"]), DEFAULT_SEEDS)

        baseline = record_world_baseline(seeds=DEFAULT_SEEDS, duration_seconds=3600)
        self.assertEqual(baseline.seeds, DEFAULT_SEEDS)
        self.assertEqual(len(baseline.tag_ids), 47)

        report = replay_measurement_layer(baseline)
        self.assertTrue(report["all_passed"], f"J19 replay failed: {report}")
        self.assertTrue(report["digests_unchanged"])
        self.assertEqual(report["tag_count"], 47)
        self.assertEqual(report["seed_count"], 5)
        self.assertLessEqual(report["global_max_null_relative_error"], 1e-12)

        import yaml

        db = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))
        t0 = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
        import hashlib

        for sb, rep in zip(baseline.per_seed, report["per_seed"]):
            self.assertLessEqual(rep["max_null_relative_error"], 1e-12)
            self.assertTrue(rep["seed_digests_unchanged"])
            self.assertEqual(rep["off_state_digest"], rep["state_digest"])
            self.assertEqual(rep["off_checkpoint_digest"], rep["checkpoint_digest"])
            self.assertEqual(rep["off_kpi_snapshot_digest"], rep["kpi_snapshot_digest"])
            self.assertTrue(rep["sdt_bounds_passed"])
            self.assertTrue(rep["independent_sdt_audit_passed"])
            self.assertEqual(rep["series_diff_violations"], [])
            self.assertTrue(rep["alarm_reference_parity_passed"])
            self.assertGreater(rep["indep_total_activations"], 0)
            self.assertEqual(rep["mgr_total_activations"], rep["indep_total_activations"])
            self.assertTrue(rep["e3_outside_trip_windows"]["e3_flood_bins_under_1pct"])
            self.assertLess(rep["e3_outside_trip_windows"]["pct_10min_bins_in_flood"], 1.0)

            # Confirm fresh kernel without replay matches recorded canonical digests exactly.
            k_fresh = _build_kernel_for_seed(sb.seed, t0)
            k_fresh.advance_to(t0 + timedelta(seconds=baseline.duration_seconds - 60))
            self.assertEqual(k_fresh.state.digest(), sb.state_digest)
            self.assertEqual(k_fresh.checkpoint()["checkpoint_digest"], sb.checkpoint_digest)
            plant_snap = evaluate_refinery_plant_snapshot(
                db,
                hcu_compressor_circ_fraction=float(k_fresh.state.hcu_compressor_circ_fraction),
                smr_h2_t_per_day=float(k_fresh.state.smr_h2_t_per_day),
            )
            kpi_snap = {
                "plant_balance": plant_snap["plant_balance"],
                "volume_gain_summary": plant_snap["volume_gain_summary"],
                "hcu_planned_feed_bbl_per_day": float(k_fresh.state.hcu_planned_feed_bbl_per_day),
                "hcu_cumulative_processed_bbl": float(k_fresh.state.hcu_cumulative_processed_bbl),
                "hcu_cumulative_processed_t": float(k_fresh.state.hcu_cumulative_processed_t),
            }
            snap_digest = hashlib.sha256(
                json.dumps(kpi_snap, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
            ).hexdigest()
            self.assertEqual(snap_digest, sb.kpi_snapshot_digest)

    def test_mutant_a_removed_quality_bad_sample_on_interpolated_chord(self):
        raw = [
            HistorianSample("REFA.TEST.PV", 0.0, 100.0, QUALITY_GOOD),
            HistorianSample("REFA.TEST.PV", 60.0, 105.0, QUALITY_BAD),
            HistorianSample("REFA.TEST.PV", 120.0, 110.0, QUALITY_GOOD),
        ]
        dropped_bad = [raw[0], raw[2]]

        diff = classify_series_differences(raw, dropped_bad)
        self.assertGreater(len(diff["missing_quality_transitions"]), 0)
        self.assertEqual(diff["missing_quality_transitions"][0]["t_seconds"], 60.0)
        self.assertEqual(diff["missing_quality_transitions"][0]["expected_quality"], QUALITY_BAD)

        audit = independent_reconstruct_and_audit(
            raw,
            dropped_bad,
            [0.0, 60.0, 120.0],
            comp_dev_eu=10.0,
            comp_max_seconds=300.0,
        )
        self.assertFalse(audit["passed"])
        self.assertFalse(audit["quality_transitions_ok"])
        self.assertGreater(len(audit["missing_quality_transitions"]), 0)

    def test_mutant_b_reversed_query_timestamps_raise_and_classify_reordered(self):
        archived = [
            HistorianSample("REFA.TEST.PV", 0.0, 10.0, QUALITY_GOOD),
            HistorianSample("REFA.TEST.PV", 60.0, 20.0, QUALITY_GOOD),
            HistorianSample("REFA.TEST.PV", 120.0, 30.0, QUALITY_GOOD),
        ]
        with self.assertRaises(ValueError):
            reconstruct_linear(archived, [100.0, 10.0])

        with self.assertRaises(ValueError):
            independent_reconstruct_and_audit(
                archived,
                archived,
                [100.0, 10.0],
                comp_dev_eu=1.0,
                comp_max_seconds=300.0,
            )

        with self.assertRaises(ValueError):
            reconstruct_linear(archived, [0.0, float("nan")])

        reversed_obs = [archived[2], archived[1], archived[0]]
        diff = classify_series_differences(archived, reversed_obs)
        self.assertGreater(len(diff["reordered_samples"]), 0)
        self.assertEqual(diff["missing_samples"], [])
        self.assertEqual(diff["missing_quality_transitions"], [])
        self.assertEqual(diff["compressed_samples"], [])
        self.assertEqual(diff["physical_changes"], [])

    def test_mutant_c_hidden_truth_perturbation_caught_and_breaks_digest(self):
        ref = [
            HistorianSample("REFA.TEST.PV", 0.0, 50.0, QUALITY_GOOD),
            HistorianSample("REFA.TEST.PV", 60.0, 55.0, QUALITY_GOOD),
            HistorianSample("REFA.TEST.PV", 120.0, 60.0, QUALITY_GOOD),
        ]
        perturbed = [
            ref[0],
            HistorianSample("REFA.TEST.PV", 60.0, 55.5, QUALITY_GOOD),
            ref[2],
        ]
        diff = classify_series_differences(ref, perturbed)
        self.assertEqual(len(diff["physical_changes"]), 1)
        self.assertEqual(diff["physical_changes"][0]["t_seconds"], 60.0)
        self.assertAlmostEqual(diff["physical_changes"][0]["delta"], 0.5, places=12)

        # Kernel truth perturbation breaks canonical state, checkpoint, AND KPI snapshot digests.
        import yaml

        db = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))
        t0 = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
        k_base = _build_kernel_for_seed(DEFAULT_SEEDS[0], t0)
        k_pert = _build_kernel_for_seed(DEFAULT_SEEDS[0], t0)
        k_pert.state.hcu_compressor_circ_fraction = 0.85
        k_base.advance_to(t0 + timedelta(minutes=10))
        k_pert.advance_to(t0 + timedelta(minutes=10))
        self.assertNotEqual(k_base.state.digest(), k_pert.state.digest())
        self.assertNotEqual(k_base.checkpoint()["checkpoint_digest"], k_pert.checkpoint()["checkpoint_digest"])
        self.assertNotEqual(
            _compute_kpi_snapshot_digest(db, k_base),
            _compute_kpi_snapshot_digest(db, k_pert),
        )

    def test_mutant_d_positive_alarm_control_and_trip_window_exclusion(self):
        cfgs = [
            AlarmConfig(
                alarm_id=f"ALM-POS-{i}",
                tag_id=f"T.{i}",
                equipment_id="EQ-1",
                direction="HI",
                setpoint=100.0,
                priority="LOW",
                deadband=5.0,
                on_delay_seconds=0,
                off_delay_seconds=0,
                console_id="CONSOLE-1",
            )
            for i in range(12)
        ]
        mgr = ISA182AlarmManager(cfgs)
        samples: list[HistorianSample] = []

        # Create a 12-alarm flood burst inside declared trip window [1200, 1800].
        for i, cfg in enumerate(cfgs):
            s = HistorianSample(cfg.tag_id, 1210.0 + i * 5.0, 110.0, QUALITY_GOOD)
            samples.append(s)
            mgr.process_sample(s.tag_id, s.t_seconds, s.value, s.quality_code)

        # Clear one alarm and trigger a single excursion outside trip windows (at t=2400).
        s_clr = HistorianSample(cfgs[0].tag_id, 1900.0, 90.0, QUALITY_GOOD)
        s_exc = HistorianSample(cfgs[0].tag_id, 2400.0, 105.0, QUALITY_GOOD)
        for s in (s_clr, s_exc):
            samples.append(s)
            mgr.process_sample(s.tag_id, s.t_seconds, s.value, s.quality_code)

        indep = independent_alarm_reference(samples, cfgs, start_s=0.0, end_s=3600.0)
        self.assertGreater(indep["total_activations"], 0)
        self.assertEqual(indep["total_activations"], 13)
        self.assertEqual(indep["flood_bins_total"], 1)

        mgr_acts = [e for e in mgr.events if e.event_type == "ACTIVATED"]
        self.assertEqual(len(mgr_acts), indep["total_activations"])

        # Empty-output stub fails positive control parity.
        stub_events: list[AlarmEvent] = []
        self.assertNotEqual(len(stub_events), indep["total_activations"])

        # Without trip exclusion, the burst creates 1 flood bin (> 1%).
        e3_all = evaluate_e3_outside_trip_windows(
            mgr.events, [], start_s=0.0, end_s=3600.0, consoles=["CONSOLE-1"]
        )
        self.assertTrue(e3_all["had_active_activations"])
        self.assertEqual(e3_all["flood_bins_total"], 1)
        self.assertFalse(e3_all["e3_flood_bins_under_1pct"])

        # With declared trip window [1200, 1800], only the single post-trip excursion remains.
        e3_clean = evaluate_e3_outside_trip_windows(
            mgr.events, [(1200.0, 1800.0)], start_s=0.0, end_s=3600.0, consoles=["CONSOLE-1"]
        )
        self.assertTrue(e3_clean["had_active_activations"])
        self.assertEqual(e3_clean["excluded_trip_activations"], 12)
        self.assertEqual(e3_clean["active_activations_outside_trips"], 1)
        self.assertEqual(e3_clean["flood_bins_total"], 0)
        self.assertTrue(e3_clean["e3_flood_bins_under_1pct"])

    def test_mutant_e_valid_interior_compressed_point(self):
        raw = [
            HistorianSample("REFA.TEST.PV", 0.0, 10.0, QUALITY_GOOD),
            HistorianSample("REFA.TEST.PV", 60.0, 15.0, QUALITY_GOOD),
            HistorianSample("REFA.TEST.PV", 120.0, 20.0, QUALITY_GOOD),
        ]
        compressed = [raw[0], raw[2]]
        diff = classify_series_differences(raw, compressed)
        self.assertEqual(len(diff["compressed_samples"]), 1)
        self.assertEqual(diff["compressed_samples"][0]["t_seconds"], 60.0)
        self.assertEqual(diff["missing_samples"], [])
        self.assertEqual(diff["missing_quality_transitions"], [])
        self.assertEqual(diff["reordered_samples"], [])
        self.assertEqual(diff["physical_changes"], [])

        audit = independent_reconstruct_and_audit(
            raw,
            compressed,
            [0.0, 60.0, 120.0],
            comp_dev_eu=0.5,
            comp_max_seconds=300.0,
        )
        self.assertTrue(audit["passed"])
        self.assertEqual(audit["reconstructed"], [10.0, 15.0, 20.0])

    def test_regression_duplicate_timestamps_caught_in_classify(self):
        ref = [
            HistorianSample("T", 0.0, 10.0, QUALITY_GOOD),
            HistorianSample("T", 60.0, 20.0, QUALITY_GOOD),
        ]
        corrupt_obs = [
            HistorianSample("T", 0.0, 10.0, QUALITY_GOOD),
            HistorianSample("T", 60.0, 999.0, QUALITY_BAD),
            HistorianSample("T", 60.0, 20.0, QUALITY_GOOD),
        ]
        diff = classify_series_differences(ref, corrupt_obs)
        self.assertTrue(any(r["reason"] == "duplicate_timestamp" for r in diff["reordered_samples"]))
        self.assertGreaterEqual(len(diff["missing_quality_transitions"]), 1)
        self.assertGreaterEqual(len(diff["physical_changes"]), 1)

        # Out-of-order duplicate [0, 60, 0] also flags duplicate_timestamp.
        out_of_order_dup = [
            HistorianSample("T", 0.0, 10.0, QUALITY_GOOD),
            HistorianSample("T", 60.0, 20.0, QUALITY_GOOD),
            HistorianSample("T", 0.0, 10.0, QUALITY_GOOD),
        ]
        diff2 = classify_series_differences(ref, out_of_order_dup)
        reasons = {r["reason"] for r in diff2["reordered_samples"]}
        self.assertIn("decreasing_timestamp", reasons)
        self.assertIn("duplicate_timestamp", reasons)

    def test_regression_quality_audit_non_transition_and_sdt_bounds_nan(self):
        # All-BAD raw archived as GOOD must FAIL both independent audit and verify_sdt_bounds.
        raw_all_bad = [
            HistorianSample("T", 0.0, 100.0, QUALITY_BAD),
            HistorianSample("T", 60.0, 100.0, QUALITY_BAD),
            HistorianSample("T", 120.0, 100.0, QUALITY_BAD),
        ]
        arch_all_good = [
            HistorianSample("T", 0.0, 100.0, QUALITY_GOOD),
            HistorianSample("T", 120.0, 100.0, QUALITY_GOOD),
        ]
        self.assertFalse(
            independent_reconstruct_and_audit(
                raw_all_bad, arch_all_good, [0.0, 60.0, 120.0], comp_dev_eu=1.0, comp_max_seconds=300.0
            )["passed"]
        )
        self.assertFalse(verify_sdt_bounds(raw_all_bad, arch_all_good, 1.0, 300)["passed"])

        # Tail flip BAD -> GOOD after GOOD -> BAD transition must FAIL.
        raw_tail_bad = [
            HistorianSample("T", 0.0, 100.0, QUALITY_GOOD),
            HistorianSample("T", 60.0, 100.0, QUALITY_BAD),
            HistorianSample("T", 120.0, 100.0, QUALITY_BAD),
        ]
        arch_tail_good = [
            HistorianSample("T", 0.0, 100.0, QUALITY_GOOD),
            HistorianSample("T", 60.0, 100.0, QUALITY_BAD),
            HistorianSample("T", 120.0, 100.0, QUALITY_GOOD),
        ]
        self.assertFalse(
            independent_reconstruct_and_audit(
                raw_tail_bad, arch_tail_good, [0.0, 60.0, 120.0], comp_dev_eu=1.0, comp_max_seconds=300.0
            )["passed"]
        )
        self.assertFalse(verify_sdt_bounds(raw_tail_bad, arch_tail_good, 1.0, 300)["passed"])

        # Spurious BAD injected inside all-GOOD raw must FAIL.
        raw_all_good = [
            HistorianSample("T", 0.0, 100.0, QUALITY_GOOD),
            HistorianSample("T", 60.0, 100.0, QUALITY_GOOD),
            HistorianSample("T", 120.0, 100.0, QUALITY_GOOD),
        ]
        arch_spurious_bad = [
            HistorianSample("T", 0.0, 100.0, QUALITY_GOOD),
            HistorianSample("T", 60.0, 100.0, QUALITY_BAD),
            HistorianSample("T", 120.0, 100.0, QUALITY_GOOD),
        ]
        self.assertFalse(
            independent_reconstruct_and_audit(
                raw_all_good, arch_spurious_bad, [0.0, 60.0, 120.0], comp_dev_eu=1.0, comp_max_seconds=300.0
            )["passed"]
        )
        self.assertFalse(verify_sdt_bounds(raw_all_good, arch_spurious_bad, 1.0, 300)["passed"])

        # Spurious BAD strictly between raw timestamps must FAIL.
        raw_sparse_good = [
            HistorianSample("T", 0.0, 100.0, QUALITY_GOOD),
            HistorianSample("T", 120.0, 100.0, QUALITY_GOOD),
        ]
        self.assertFalse(
            independent_reconstruct_and_audit(
                raw_sparse_good, arch_spurious_bad, [0.0, 120.0], comp_dev_eu=1.0, comp_max_seconds=300.0
            )["passed"]
        )
        self.assertFalse(verify_sdt_bounds(raw_sparse_good, arch_spurious_bad, 1.0, 300)["passed"])

        # NaN raw value must fail verify_sdt_bounds and incomplete endpoint coverage must fail.
        raw_nan = [HistorianSample("T", 0.0, float("nan"), QUALITY_GOOD)]
        self.assertFalse(verify_sdt_bounds(raw_nan, [raw_all_good[0]], 1.0, 300)["passed"])
        self.assertFalse(verify_sdt_bounds(raw_all_good, [raw_all_good[0], raw_all_good[1]], 1.0, 300)["passed"])

    def test_regression_e3_trip_windows_dict_events_nan_and_endpoint_bin(self):
        cfgs = [
            AlarmConfig(f"ALM-EP-{i}", f"TE.{i}", "EQ", "HI", 100.0, "LOW", 5.0, 0, 0, "C1")
            for i in range(11)
        ]
        # 10 activations in [3000, 3540] and 11th right at end_s=3600.0 -> flood in bin 5.
        samples = [
            HistorianSample(cfgs[i].tag_id, 3000.0 + i * 60.0, 110.0, QUALITY_GOOD)
            for i in range(11)
        ]
        mgr = ISA182AlarmManager(cfgs)
        for s in samples:
            mgr.process_sample(s.tag_id, s.t_seconds, s.value, s.quality_code)

        indep = independent_alarm_reference(samples, cfgs, start_s=0.0, end_s=3600.0)
        mgr_kpis = mgr.evaluate_isa182_kpis(start_s=0.0, end_s=3600.0)
        e3_from_objs = evaluate_e3_outside_trip_windows(
            mgr.events, [], start_s=0.0, end_s=3600.0, consoles=["C1"]
        )
        e3_from_dicts = evaluate_e3_outside_trip_windows(
            indep["activations"], [], start_s=0.0, end_s=3600.0, consoles=["C1"]
        )
        self.assertEqual(indep["flood_bins_total"], 1)
        self.assertFalse(mgr_kpis["e3_flood_bins_under_1pct"])
        self.assertEqual(e3_from_objs["flood_bins_total"], 1)
        self.assertEqual(e3_from_dicts["flood_bins_total"], 1)
        self.assertEqual(e3_from_dicts["total_activations"], 11)

        # 100% excluded horizon must fail closed with ValueError.
        with self.assertRaises(ValueError):
            evaluate_e3_outside_trip_windows(
                mgr.events, [(0.0, 3600.0)], start_s=0.0, end_s=3600.0, consoles=["C1"]
            )

        # NaN timestamp_s must fail closed with ValueError.
        with self.assertRaises(ValueError):
            evaluate_e3_outside_trip_windows(
                [{"event_type": "ACTIVATED", "timestamp_s": float("nan"), "console_id": "C1"}],
                [],
                start_s=0.0,
                end_s=3600.0,
                consoles=["C1"],
            )

    def test_regression_independent_alarm_reference_and_alarm_config_guards(self):
        cfg = AlarmConfig("ALM-DUP", "T1", "EQ", "HI", 100.0, "LOW", 1.0, 0, 0, "C1")
        with self.assertRaises(ValueError):
            independent_alarm_reference([], [cfg, cfg])

        with self.assertRaises(ValueError):
            independent_alarm_reference(
                [
                    HistorianSample("T1", 100.0, 90.0, QUALITY_GOOD),
                    HistorianSample("T1", 50.0, 110.0, QUALITY_GOOD),
                ],
                [cfg],
            )

        # AlarmConfig must reject zero, sub-ULP, and non-finite deadband/setpoint.
        for bad_sp, bad_db in (
            (100.0, 0.0),
            (100.0, -1.0),
            (100.0, 1e-16),  # sub-ULP at 100.0
            (100.0, float("nan")),
            (float("nan"), 1.0),
            (float("inf"), 1.0),
        ):
            with self.assertRaises(ValueError):
                AlarmConfig("ALM-BAD", "T1", "EQ", "HI", bad_sp, "LOW", bad_db, 0, 0, "C1")

    def test_regression_aligned_sdt_slope_tolerance_long_chord(self):
        # Small-span tag with comp_max_seconds=28800 and error just inside comp_dev_eu + dt*1e-12.
        comp_dev_eu = 0.04
        comp_max_seconds = 28800
        sdt_tol_eps = max(1e-9, float(comp_max_seconds) * 1e-12 * 2.0)
        boundary_err = 2.0e-8  # > 1e-9 but < 28800 * 1e-12 * 2 = 5.76e-8
        raw = [
            HistorianSample("REFA.SMALL.PV", 0.0, 4.0, QUALITY_GOOD),
            HistorianSample("REFA.SMALL.PV", 14400.0, 4.0 + comp_dev_eu + boundary_err, QUALITY_GOOD),
            HistorianSample("REFA.SMALL.PV", 28800.0, 4.0, QUALITY_GOOD),
        ]
        archived = [raw[0], raw[2]]

        # Misaligned abs_tol=1e-12 falsely flags missing_samples.
        misaligned = classify_series_differences(raw, archived, comp_dev_eu=comp_dev_eu)
        self.assertEqual(len(misaligned["missing_samples"]), 1)

        # Aligned tolerance passes verify_sdt_bounds, independent audit, and classifier together.
        self.assertTrue(
            verify_sdt_bounds(raw, archived, comp_dev_eu, comp_max_seconds, tol_eps=sdt_tol_eps)["passed"]
        )
        self.assertTrue(
            independent_reconstruct_and_audit(
                raw,
                archived,
                [s.t_seconds for s in raw],
                comp_dev_eu=comp_dev_eu,
                comp_max_seconds=comp_max_seconds,
                tol_eps=sdt_tol_eps,
            )["passed"]
        )
        aligned = classify_series_differences(
            raw, archived, abs_tol=sdt_tol_eps, comp_dev_eu=comp_dev_eu
        )
        self.assertEqual(aligned["missing_samples"], [])
        self.assertEqual(len(aligned["compressed_samples"]), 1)


if __name__ == "__main__":
    unittest.main()
