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
            self.assertTrue(rep["sdt_bounds_passed"])
            self.assertTrue(rep["independent_sdt_audit_passed"])
            self.assertEqual(rep["series_diff_violations"], [])
            self.assertTrue(rep["alarm_reference_parity_passed"])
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

        # Kernel truth perturbation breaks canonical digest parity.
        t0 = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
        k_base = _build_kernel_for_seed(DEFAULT_SEEDS[0], t0)
        k_pert = _build_kernel_for_seed(DEFAULT_SEEDS[0], t0)
        k_pert.state.tanks["TK-301"].mass_kg += 1.0
        k_base.advance_to(t0 + timedelta(minutes=10))
        k_pert.advance_to(t0 + timedelta(minutes=10))
        self.assertNotEqual(k_base.state.digest(), k_pert.state.digest())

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


if __name__ == "__main__":
    unittest.main()
