#!/usr/bin/env python3
"""Tests for J17 (#138): Scenario A end-to-end capacity change trace."""
from __future__ import annotations

import json
import unittest

from evaluations.j17_scenario_a_trace import (
    compare_cutoff_views_byte_identical,
    d02_record_is_complete,
    effective_cap_at_execution,
    is_execution_window_open,
    is_feed_within_cap,
    pair_mass_residual_ok,
    run_j17_scenario_a_trace,
)


class TestJ17ScenarioATrace(unittest.TestCase):
    def test_pure_window_and_cap_contracts(self) -> None:
        self.assertFalse(is_execution_window_open(100, 99, 200))
        self.assertTrue(is_execution_window_open(100, 100, 200))
        self.assertTrue(is_execution_window_open(100, 199, 200))
        self.assertFalse(is_execution_window_open(100, 200, 200))
        self.assertFalse(is_execution_window_open(200, 200, 100))
        self.assertFalse(is_execution_window_open(True, 100, 200))  # type: ignore[arg-type]

        # Observed speed kept separate from assumed cap fraction
        self.assertEqual(effective_cap_at_execution(75.0, 30000.0, 40000.0, 35000.0), 30000.0)
        self.assertEqual(effective_cap_at_execution(10.0, 30000.0, 40000.0, 35000.0), 30000.0)
        self.assertEqual(effective_cap_at_execution(75.0, 29750.0, 40000.0, 35000.0), 29750.0)
        with self.assertRaises(ValueError):
            effective_cap_at_execution(125.0, 30000.0, 40000.0, 35000.0)
        with self.assertRaises(ValueError):
            effective_cap_at_execution(75.0, -1.0, 40000.0, 35000.0)

        self.assertTrue(is_feed_within_cap(28500.0, 30000.0))
        self.assertTrue(is_feed_within_cap(30000.0, 30000.0))
        self.assertFalse(is_feed_within_cap(30001.0, 30000.0))
        self.assertFalse(is_feed_within_cap(float("nan"), 30000.0))
        self.assertFalse(is_feed_within_cap(True, 30000.0))  # type: ignore[arg-type]

    def test_pure_conservation_d02_and_cutoff_bytes(self) -> None:
        self.assertTrue(pair_mass_residual_ok(1000.0, 900.0, 80.0, 20.0))
        self.assertFalse(pair_mass_residual_ok(1000.0, 900.0, 80.0, 19.9))
        self.assertFalse(pair_mass_residual_ok(1e308, 1e308, 0.0, 0.0))
        self.assertTrue(compare_cutoff_views_byte_identical(b"abc", b"abc"))
        self.assertFalse(compare_cutoff_views_byte_identical(b"abc", b"abd"))
        self.assertFalse(compare_cutoff_views_byte_identical("abc", b"abc"))  # type: ignore[arg-type]

        valid_d02 = {
            "event_id": "EVT-1",
            "unit_id": "4B",
            "revision": "rev-42",
            "receipt_id": "RCP-1",
            "rate_before_bpd": 30000.0,
            "rate_after_bpd": 27000.0,
            "setpoint_bpd": 28500.0,
            "observed_value": 75.0,
            "quality": "Good",
            "sample_age_s": 15.0,
            "calibrated_range": [0.0, 100.0],
            "cap_reason": "DERATE",
            "destination": "TERM-01",
            "cumulative_accepted_mass_kg": 180000.0,
            "work_order_id": "WO-1",
            "work_order_revision": "r1",
            "work_order_at_utc": "2026-06-15T08:25:00Z",
            "handover_ack_id": "ACK-1",
            "handover_ack_at_utc": "2026-06-15T08:14:00Z",
        }
        self.assertTrue(d02_record_is_complete(valid_d02))
        missing = dict(valid_d02)
        del missing["handover_ack_id"]
        self.assertFalse(d02_record_is_complete(missing))
        bad_range = {**valid_d02, "calibrated_range": [100.0, 100.0]}
        self.assertFalse(d02_record_is_complete(bad_range))

    def test_end_to_end_j17_trace(self) -> None:
        trace = run_j17_scenario_a_trace()
        # Agent-consumable JSON round-trip
        round_trip = json.loads(json.dumps(trace))
        self.assertEqual(round_trip["trace_digest"], trace["trace_digest"])
        self.assertEqual(trace["event_id"], "EVT-SCNA-HCU-001")
        self.assertEqual(trace["revision"], "rev-42")

        st = trace["stages"]
        s1 = st["stage1_source_and_d02"]
        self.assertTrue(s1["d02_complete"])
        self.assertTrue(s1["speed_separate_from_capacity_fraction"])
        self.assertTrue(s1["handover_visible_at_0816"])
        self.assertFalse(s1["work_order_0825_visible_at_0816"])

        s2 = st["stage2_cutoff_views"]
        self.assertTrue(s2["pre_cutoff_changed_view"])
        self.assertTrue(s2["post_cutoff_view_byte_identical"])

        s3 = st["stage3_historical_totals"]
        self.assertEqual(s3["baseline_0910_feed_bbl"], 1500.0)
        self.assertEqual(s3["child_0910_feed_bbl"], 1375.0)
        self.assertEqual(s3["feed_delta_bbl"], 125.0)
        self.assertAlmostEqual(s3["tank_delta_bbl"], 55.25, places=9)

        s4 = st["stage4_v11_parent_isolation"]
        self.assertTrue(s4["parent_unchanged"])
        self.assertTrue(s4["matches_independent_run"])
        self.assertTrue(s4["child_a_distinct"])
        self.assertTrue(s4["child_b_distinct"])
        self.assertTrue(s4["grandchild_distinct"])
        self.assertTrue(s4["corrupt_checkpoint_rejected"])

        s5 = st["stage5_cap_bounds_j16"]
        self.assertTrue(s5["proposed_within_cap"])
        self.assertFalse(s5["probe_within_cap"])
        self.assertTrue(s5["tightening_monotonic"])

        s6 = st["stage6_v05_paired_transfers"]
        self.assertTrue(s6["r_norm_reconciled"])
        self.assertTrue(s6["r_delay_reconciled"])
        self.assertTrue(s6["pair_mass_residual_ok"])
        self.assertEqual(s6["second_leg_failure_reason"], "DESTINATION_FULL")
        self.assertTrue(s6["second_leg_atomic_rollback"])
        self.assertTrue(s6["j14_constant_rate_parity_ok"])

        s7 = st["stage7_v04_authorized_effects"]
        self.assertTrue(s7["early_denied"])
        self.assertTrue(s7["late_denied"])
        self.assertTrue(s7["revision_mismatch_denied"])
        self.assertTrue(s7["branch_mismatch_denied"])
        self.assertTrue(s7["quantity_mutation_denied"])
        self.assertTrue(s7["zero_effects_before_valid_exec"])
        self.assertEqual(s7["race_statuses"], ["EXECUTED", "IDEMPOTENT_REPLAY"])
        self.assertTrue(s7["single_effect_after_race"])
        self.assertEqual(s7["replay_at_expiry_minus_1us"], "IDEMPOTENT_REPLAY")
        self.assertTrue(s7["execution_cap_recheck_passed"])


if __name__ == "__main__":
    unittest.main()
