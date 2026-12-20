#!/usr/bin/env python3
"""Tests for J17 (#138): Scenario A end-to-end capacity change trace."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import unittest
from zoneinfo import ZoneInfo

from evaluations.j17_scenario_a_trace import (
    APPLIED_EVENT_ID,
    TRACE_EVENT_ID,
    TRACE_FEED_DESTINATION,
    TRACE_REVISION,
    _dt_to_us,
    compare_cutoff_views_byte_identical,
    d02_record_is_complete,
    effective_cap_at_execution,
    execute_with_cap_recheck,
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

        # Observed speed kept separate from assumed cap fraction; range matches REFA.HCU.K201.SI_4110.PV [0.0, 110.0]
        self.assertEqual(effective_cap_at_execution(75.0, 30000.0, 40000.0, 35000.0), 30000.0)
        self.assertEqual(effective_cap_at_execution(10.0, 30000.0, 40000.0, 35000.0), 30000.0)
        self.assertEqual(effective_cap_at_execution(110.0, 30000.0, 40000.0, 35000.0), 30000.0)
        self.assertEqual(effective_cap_at_execution(75.0, 29750.0, 40000.0, 35000.0), 29750.0)
        for bad_speed in (110.1, 115.0, 125.0):
            with self.assertRaises(ValueError):
                effective_cap_at_execution(bad_speed, 30000.0, 40000.0, 35000.0)
        with self.assertRaises(ValueError):
            effective_cap_at_execution(75.0, -1.0, 40000.0, 35000.0)

        self.assertTrue(is_feed_within_cap(28500.0, 30000.0))
        self.assertTrue(is_feed_within_cap(30000.0, 30000.0))
        self.assertFalse(is_feed_within_cap(30001.0, 30000.0))
        self.assertFalse(is_feed_within_cap(float("nan"), 30000.0))
        self.assertFalse(is_feed_within_cap(float("inf"), 30000.0))
        self.assertFalse(is_feed_within_cap(True, 30000.0))  # type: ignore[arg-type]

        # _dt_to_us rejects naive datetimes, DST fall-back overlaps (fold=0/fold=1), and spring-forward gaps
        with self.assertRaises(ValueError):
            _dt_to_us(datetime(2026, 6, 15, 8, 40, 0))
        with self.assertRaisesRegex(ValueError, "fall-back overlap"):
            _dt_to_us(datetime(2026, 11, 1, 1, 30, 0, tzinfo=ZoneInfo("America/Chicago"), fold=0))
        with self.assertRaisesRegex(ValueError, "fold != 0"):
            _dt_to_us(datetime(2026, 11, 1, 1, 30, 0, tzinfo=ZoneInfo("America/Chicago"), fold=1))
        with self.assertRaisesRegex(ValueError, "spring-forward gap"):
            _dt_to_us(datetime(2026, 3, 8, 2, 30, 0, tzinfo=ZoneInfo("America/Chicago")))
        tz_plus2 = timezone(timedelta(hours=2))
        self.assertEqual(
            _dt_to_us(datetime(2026, 6, 15, 10, 40, 0, tzinfo=tz_plus2)),
            _dt_to_us(datetime(2026, 6, 15, 8, 40, 0, tzinfo=timezone.utc)),
        )

        # Direct execute_with_cap_recheck window denial checks (no deps required)
        t_auth = datetime(2026, 6, 15, 8, 41, 0, tzinfo=timezone.utc)
        t_exp = datetime(2026, 6, 15, 9, 10, 0, tzinfo=timezone.utc)
        self.assertEqual(
            execute_with_cap_recheck(
                None, idempotency_key="K", proposal_id="P", auth_id="A", branch_id="b",
                payload={"feed_bbl_per_day": 100.0}, auth_at_utc=t_auth,
                now_utc=t_auth - timedelta(microseconds=1), expiry_utc=t_exp,
                current_source_revision="r", effective_cap_bpd=200.0,
            ),
            {"status": "DENIED", "reason": "AUTHORIZATION_NOT_YET_VALID"},
        )
        self.assertEqual(
            execute_with_cap_recheck(
                None, idempotency_key="K", proposal_id="P", auth_id="A", branch_id="b",
                payload={"feed_bbl_per_day": 100.0}, auth_at_utc=t_auth,
                now_utc=t_exp, expiry_utc=t_exp,
                current_source_revision="r", effective_cap_bpd=200.0,
            ),
            {"status": "DENIED", "reason": "AUTHORIZATION_EXPIRED"},
        )

    def test_pure_conservation_d02_and_cutoff_bytes(self) -> None:
        self.assertTrue(pair_mass_residual_ok(1000.0, 900.0, 80.0, 20.0))
        # Negative transit_delta_kg is valid when transit drains
        self.assertTrue(pair_mass_residual_ok(50.0, 100.0, -50.0, 0.0))
        # Negative loss/debit/credit must fail closed (no mass fabrication)
        self.assertFalse(pair_mass_residual_ok(100.0, 200.0, 0.0, -100.0))
        self.assertFalse(pair_mass_residual_ok(-1000.0, -900.0, -80.0, -20.0))
        # throughput <= 1.0 regime (floor tolerance = 1e-9)
        self.assertTrue(pair_mass_residual_ok(0.5, 0.5, 0.0, 0.0))
        self.assertFalse(pair_mass_residual_ok(0.5, 0.5 + 1e-8, 0.0, 0.0))
        self.assertFalse(pair_mass_residual_ok(1000.0, 900.0, 80.0, 19.9))
        # Exact Fraction arithmetic has no intermediate overflow at 1e297/1e308; inf is rejected
        self.assertTrue(pair_mass_residual_ok(1e297, 1e297, 0.0, 0.0))
        self.assertTrue(pair_mass_residual_ok(1e308, 1e308, 0.0, 0.0))
        self.assertFalse(pair_mass_residual_ok(float("inf"), float("inf"), 0.0, 0.0))
        # Exact Fraction boundary cases (zero pico-kg rounding loss)
        self.assertFalse(pair_mass_residual_ok(0.25 + 1.0004e-9, 0.25, 0.0, 0.0))
        self.assertFalse(pair_mass_residual_ok(0.501e-12, 334.499e-12, 334.499e-12, 333.499e-12))
        self.assertTrue(pair_mass_residual_ok(0.499e-12, 333.501e-12, 333.501e-12, 332.501e-12))
        self.assertFalse(pair_mass_residual_ok(100.0, 100.0, 0.0, -1e-13))
        self.assertFalse(pair_mass_residual_ok(1.0 + 2.0004e-9, 1.0, 0.0, 0.0))
        # Signed zero loss is accepted when balanced
        self.assertTrue(pair_mass_residual_ok(100.0, 100.0, 0.0, -0.0))
        # Finding 3 blind-spot guards:
        # 1) Negative transit_delta_kg with nonzero residual kills dropping abs(tdf)
        #    (and asymmetric d=1.5e-6 vs c=1000.0 kills replacing throughput with 2 * df).
        self.assertTrue(pair_mass_residual_ok(1.5e-6, 1000.0, -1000.0, 0.0))
        # 2) Individual negative debit_kg or credit_kg (balanced otherwise) must fail closed.
        self.assertFalse(pair_mass_residual_ok(-10.0, 10.0, -20.0, 0.0))
        self.assertFalse(pair_mass_residual_ok(10.0, -10.0, 20.0, 0.0))
        # 3) Intermediate throughput (1 < throughput < 2000) with 1e-9 < residual <= 1e-9 * throughput
        #    kills changing `throughput > 1` to `throughput > 1000`.
        self.assertTrue(pair_mass_residual_ok(50.0 + 5e-8, 50.0, 0.0, 0.0))
        # 4) Negative transit_delta_kg on line 116 distinguishes d + c + |td| + ls from 2 * df;
        #    this c == 0, td == 100.0 pair checks that |td| enters throughput (bound 2e-7 vs 1e-7).
        self.assertTrue(pair_mass_residual_ok(100.0 + 1.5e-7, 0.0, 100.0, 0.0))
        self.assertFalse(pair_mass_residual_ok(100.0 + 2.5e-7, 0.0, 100.0, 0.0))
        # 5) False, NaN, inf, and -inf in every slot individually (other slots 0.0) fail closed.
        for bad_val in (
            False,
            float("nan"),
            float("inf"),
            float("-inf"),
        ):
            for slot in range(4):
                args = [0.0, 0.0, 0.0, 0.0]
                args[slot] = bad_val
                self.assertFalse(pair_mass_residual_ok(*args))  # type: ignore[arg-type]
        # Balanced per-slot checks for True and abs(int) > 2**53 so removing the bool or
        # safe-int guard yields residual == 0 and would return True.
        over_int = (1 << 53) + 1
        big = float(1 << 53)
        for balanced_bad in (
            (True, 1.0, 0.0, 0.0),
            (1.0, True, 0.0, 0.0),
            (1.0, 0.0, True, 0.0),
            (1.0, 0.0, 0.0, True),
            (over_int, big, 0.0, 0.0),
            (big, over_int, 0.0, 0.0),
            (big, 0.0, over_int, 0.0),
            (big, 0.0, 0.0, over_int),
            (0.0, big, -over_int, 0.0),
            (-over_int, 0.0, 0.0, 0.0),
            (0.0, -over_int, 0.0, 0.0),
            (0.0, 0.0, 0.0, -over_int),
        ):
            self.assertFalse(pair_mass_residual_ok(*balanced_bad))  # type: ignore[arg-type]

        self.assertTrue(compare_cutoff_views_byte_identical(b"abc", b"abc"))
        self.assertFalse(compare_cutoff_views_byte_identical(b"abc", b"abd"))
        self.assertFalse(compare_cutoff_views_byte_identical("abc", b"abc"))  # type: ignore[arg-type]

        valid_d02 = {
            "event_id": "EVT-1",
            "unit_id": "4B",
            "revision": "rev-42",
            "receipt_id": "RCP-1",
            "rate_before_bpd": 36000.0,
            "rate_after_bpd": 30000.0,
            "setpoint_bpd": 28500.0,
            "observed_value": 75.0,
            "quality": "Good",
            "sample_age_s": 15.0,
            "calibrated_range": [0.0, 110.0],
            "cap_reason": "DERATE",
            "destination": "TERM-01",
            "cumulative_accepted_mass_kg": 620.0,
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
        # Reject invalid, naive, 7-digit fractional, and non-ASCII Unicode-digit UTC timestamps
        for bad_ts in (
            "not-a-date",
            "2026-06-15T08:25:00",
            "2026-06-15T08:25:00.1234567Z",
            "\u0662\u0660\u0662\u0666-\u0660\u0666-\u0661\u0665T\u0660\u0668:\u0662\u0665:\u0660\u0660Z",
        ):
            self.assertFalse(d02_record_is_complete({**valid_d02, "work_order_at_utc": bad_ts}))
            self.assertFalse(d02_record_is_complete({**valid_d02, "handover_ack_at_utc": bad_ts}))

    def test_end_to_end_j17_trace(self) -> None:
        trace = run_j17_scenario_a_trace()
        round_trip = json.loads(json.dumps(trace))
        self.assertEqual(round_trip["trace_digest"], trace["trace_digest"])
        self.assertEqual(trace["event_id"], TRACE_EVENT_ID)
        self.assertEqual(trace["event_id"], "EVT-DERATE-K201")
        self.assertEqual(trace["revision"], TRACE_REVISION)
        self.assertRegex(trace["checked_revision"], r"^[0-9a-f]{40}$")
        self.assertIsInstance(trace["checked_revision_dirty"], bool)
        self.assertEqual(trace["first_failing_example"]["event_id"], TRACE_EVENT_ID)
        self.assertEqual(trace["first_failing_example"]["status"], "DENIED")
        self.assertEqual(trace["first_failing_example"]["reason"], "PHYSICAL_CAP_EXCEEDED")
        self.assertFalse(trace["first_failing_example"]["applied_to_stage3_branch"])
        self.assertEqual(trace["passing_control"]["event_id"], TRACE_EVENT_ID)
        self.assertEqual(trace["passing_control"]["applied_event_id"], APPLIED_EVENT_ID)
        self.assertTrue(trace["passing_control"]["applied_to_stage3_branch"])
        self.assertEqual(trace["passing_control"]["effects_after"], 1)
        self.assertEqual(trace["passing_control"]["receipts_after"], 1)
        self.assertIsInstance(trace["checks_not_run"], list)
        self.assertGreaterEqual(len(trace["checks_not_run"]), 6)
        self.assertIn("separate_shift_log_table_persistence_not_in_scenario_a_slice", trace["checks_not_run"])
        self.assertIn(
            "unbounded_formal_proofs_for_all_crosshair_checks_6_bounded_interval_searches_and_5_finite_cases",
            trace["checks_not_run"],
        )

        st = trace["stages"]
        self.assertEqual(len(st), 8)
        for stage_key in (
            "stage1_source_and_d02",
            "stage2_cutoff_views",
            "stage3_historical_totals",
            "stage5_cap_bounds_j16",
            "stage6_v05_paired_transfers",
            "stage7_v04_authorized_effects",
        ):
            self.assertEqual(st[stage_key]["event_id"], TRACE_EVENT_ID)
            self.assertEqual(st[stage_key]["revision"], TRACE_REVISION)

        s0 = st["stage0_scenario_a_slice"]
        self.assertEqual(s0["event_id"], TRACE_EVENT_ID)
        self.assertEqual(s0["source_revision"], 1)
        self.assertEqual(s0["delivery_revision"], "rev1")
        self.assertNotIn("revision", s0)
        self.assertEqual(s0["branch_id"], "scn-a-baseline")
        self.assertIn(TRACE_EVENT_ID, s0["delta_hcu_event_ids"])
        self.assertEqual(s0["delta_hcu_delivery_keys"], ["refinery_sqlite:scn-a-baseline:unit:4B:rev1"])
        self.assertTrue(any(r["event_id"] == TRACE_EVENT_ID for r in s0["delta_hcu_events_rows"]))
        self.assertTrue(any(r["kpi_name"] == "Unplanned Capacity Loss" for r in s0["delta_kpi_rows"]))
        self.assertEqual(s0["ot_tag_id"], "REFA.HCU.K201.SI_4110.PV")
        self.assertEqual(s0["ot_visible_at_0815_count"], 0)
        self.assertEqual(s0["ot_visible_at_0816_count"], 1)
        self.assertEqual(s0["inbox_first"], "APPLIED")
        self.assertEqual(s0["inbox_duplicate"], "IDEMPOTENT_DUPLICATE")
        self.assertEqual(s0["delta_publish"], "PUBLISHED")
        self.assertEqual(s0["reader_0815_status"], "UNRESOLVED")
        self.assertEqual(s0["reader_0816_status"], "RESOLVED")
        self.assertEqual(s0["reader_0816_publication_id"], "SCN-A-P1")
        for digest_key in ("release_manifest_sha256", "planner_package_sha256", "slice_evidence_sha256"):
            self.assertRegex(s0[digest_key], r"^[0-9a-f]{64}$")

        s1 = st["stage1_source_and_d02"]
        self.assertTrue(s1["d02_complete"])
        self.assertEqual(s1["d02_record"]["event_id"], TRACE_EVENT_ID)
        self.assertEqual(s1["d02_record"]["destination"], TRACE_FEED_DESTINATION)
        self.assertEqual(s1["d02_record"]["rate_before_bpd"], 36000.0)
        self.assertEqual(s1["d02_record"]["rate_after_bpd"], 30000.0)
        self.assertEqual(s1["d02_record"]["calibrated_range"], [0.0, 110.0])
        self.assertTrue(s1["speed_separate_from_capacity_fraction"])
        self.assertTrue(s1["handover_visible_at_0816"])
        self.assertFalse(s1["work_order_0825_visible_at_0816"])

        s2 = st["stage2_cutoff_views"]
        self.assertEqual(s2["publication_id"], "SCN-A-P1")
        self.assertEqual(s2["subject_key"], "unit:4B:derate")
        self.assertEqual(s2["publication_event_id"], TRACE_EVENT_ID)
        self.assertEqual(s2["publication_event_revision"], TRACE_REVISION)
        self.assertEqual(s2["post_cutoff_event_revision_injected"], "rev-43-post")
        self.assertTrue(s2["raw_reader_post_payload_byte_identical"])
        self.assertTrue(s2["post_cutoff_view_non_vacuous"])
        self.assertEqual(s2["baseline_view_status"], "RESOLVED")
        self.assertEqual(s2["pre_cutoff_view_status"], "RESOLVED")
        self.assertEqual(s2["pre_cutoff_cap_in_view"], 29750.0)
        self.assertTrue(s2["pre_cutoff_changed_view"])
        self.assertTrue(s2["post_cutoff_view_byte_identical"])

        s3 = st["stage3_historical_totals"]
        self.assertEqual(s3["oracle_provenance_class"], "SYNTHETIC")
        self.assertEqual(s3["yield_ulsd_provenance_class"], "SCENARIO_ASSUMPTION")
        self.assertAlmostEqual(s3["baseline_0910_feed_bbl"], s3["oracle_baseline_bbl"], places=9)
        self.assertAlmostEqual(s3["child_0910_feed_bbl"], s3["oracle_child_bbl"], places=9)
        self.assertAlmostEqual(s3["feed_delta_bbl"], s3["oracle_delta_bbl"], places=9)
        self.assertAlmostEqual(s3["baseline_0910_feed_bbl"], 1500.0, places=9)
        self.assertAlmostEqual(s3["child_0910_feed_bbl"], 1375.0, places=9)
        self.assertAlmostEqual(s3["feed_delta_bbl"], 125.0, places=9)
        self.assertAlmostEqual(s3["tank_delta_bbl"], 55.25, places=9)

        s4 = st["stage4_v11_parent_isolation"]
        self.assertTrue(s4["parent_unchanged_during_forks"])
        self.assertTrue(s4["child_a_unchanged_after_grandchild"])
        self.assertTrue(s4["child_b_unchanged_after_grandchild"])
        self.assertTrue(s4["child_a_distinct"])
        self.assertTrue(s4["child_b_distinct"])
        self.assertTrue(s4["grandchild_distinct"])
        self.assertTrue(s4["corrupt_checkpoint_rejected"])

        s5 = st["stage5_cap_bounds_j16"]
        self.assertTrue(s5["j16_base_feasible"])
        self.assertTrue(s5["proposed_within_cap"])
        self.assertFalse(s5["probe_within_cap"])
        self.assertFalse(s5["j16_probe_feasible"])
        self.assertTrue(s5["j16_strictly_tightened"])
        self.assertGreater(s5["j16_max_feed_t_per_day"], 4000.0)
        self.assertEqual(s5["j16_tightened_max_feed_t_per_day"], 2500.0)

        s6 = st["stage6_v05_paired_transfers"]
        self.assertEqual(s1["d02_record"]["cumulative_accepted_mass_kg"], s6["cumulative_accepted_mass_kg"])
        self.assertEqual(s6["source"], "TK-301")
        self.assertEqual(s6["destination"], "TERM-01")
        self.assertAlmostEqual(s6["stage3_ulsd_bbl"], 663.0, places=9)
        self.assertAlmostEqual(s6["cumulative_accepted_mass_kg"], 88456.07777827913, places=6)
        self.assertTrue(s6["hcu_dispatch_reconciled"])
        self.assertTrue(s6["hcu_dispatch_pair_mass_ok"])
        nc = s6["negative_controls"]
        self.assertEqual(nc["nc_accepted_mass_kg"], 620.0)
        self.assertEqual(nc["nc_diverted_mass_kg"], 391.0)
        self.assertTrue(nc["r_norm_reconciled"])
        self.assertTrue(nc["r_delay_reconciled"])
        self.assertTrue(nc["r_norm_pair_mass_ok"])
        self.assertTrue(nc["r_delay_pair_mass_ok"])
        self.assertEqual(nc["second_leg_failure_reason"], "DESTINATION_FULL")
        self.assertTrue(nc["second_leg_atomic_rollback"])
        self.assertTrue(nc["j14_constant_rate_parity_ok"])

        s7 = st["stage7_v04_authorized_effects"]
        self.assertEqual(s7["early_reason"], "AUTHORIZATION_NOT_YET_VALID")
        self.assertEqual(s7["late_reason"], "AUTHORIZATION_EXPIRED")
        self.assertEqual(s7["revision_reason"], "SOURCE_REVISION_STALE")
        self.assertEqual(s7["branch_reason"], "CROSS_BRANCH_EXECUTION_FORBIDDEN")
        self.assertEqual(s7["quantity_reason"], "MUTATED_PAYLOAD_REJECTED")
        self.assertEqual(s7["cap_exceeded_reason"], "PHYSICAL_CAP_EXCEEDED")
        self.assertTrue(s7["early_no_receipt_leak"])
        self.assertTrue(s7["late_no_receipt_leak"])
        self.assertTrue(s7["zero_effects_before_valid_exec"])
        self.assertEqual(s7["race_statuses"], ["EXECUTED", "IDEMPOTENT_REPLAY"])
        self.assertEqual(s7["effects_after_race"], 1)
        self.assertEqual(s7["receipts_after_race"], 1)
        self.assertEqual(s7["replay_at_expiry_minus_1us"], "IDEMPOTENT_REPLAY")
        self.assertTrue(s7["execution_cap_recheck_passed"])
        self.assertEqual(s7["branch_id"], "scn-a-baseline")
        self.assertEqual(s7["db_proposal_branch_ids"], ["scn-a-baseline"])
        self.assertEqual(s7["db_receipt_branch_ids"], ["scn-a-baseline"])
        self.assertTrue(s7["apply_window_open"])
        self.assertTrue(s7["applied_to_stage3_branch"])
        self.assertEqual(s7["applied_branch_id"], "scn-a-baseline")
        self.assertEqual(s7["applied_event_id"], APPLIED_EVENT_ID)
        self.assertEqual(s7["applied_event_id"], "EVT-DERATE-K201-APPLY")
        self.assertTrue(s7["source_derate_event_present_in_applied_kernel"])
        self.assertTrue(s7["applied_event_id_present_in_applied_kernel"])
        self.assertEqual(s7["applied_feed_bpd"], 28500.0)
        self.assertTrue(s7["stage3_parent_unchanged"])
        self.assertNotEqual(s7["applied_state_digest"], s7["pre_apply_state_digest"])

        # Explicit checked_revision override validation matches J26 fail-closed contract
        with self.assertRaises(ValueError):
            run_j17_scenario_a_trace(checked_revision="not-a-sha")
        with self.assertRaises(ValueError):
            run_j17_scenario_a_trace(checked_revision_dirty=False)

    def test_infeasible_proposed_feed_blocked_before_commit(self) -> None:
        trace = run_j17_scenario_a_trace(proposed_feed_bpd=30001.0)
        s7 = trace["stages"]["stage7_v04_authorized_effects"]
        self.assertFalse(s7["execution_cap_recheck_passed"])
        self.assertFalse(s7["applied_to_stage3_branch"])
        self.assertIsNone(s7["applied_event_id"])
        self.assertFalse(s7["source_derate_event_present_in_applied_kernel"])
        self.assertFalse(s7["applied_event_id_present_in_applied_kernel"])
        self.assertIsNone(s7["applied_feed_bpd"])
        self.assertEqual(s7["applied_state_digest"], s7["pre_apply_state_digest"])
        self.assertTrue(s7["stage3_parent_unchanged"])
        self.assertTrue(trace["passing_control"]["applied_to_stage3_branch"])
        self.assertEqual(trace["first_failing_example"]["status"], "DENIED")

        # cap_before_cutoff_bpd == 0.0 yields opaque UNRESOLVED in decision_view
        trace_s2_zero = run_j17_scenario_a_trace(cap_before_cutoff_bpd=0.0)
        s2_zero = trace_s2_zero["stages"]["stage2_cutoff_views"]
        self.assertEqual(s2_zero["pre_cutoff_view_status"], "UNRESOLVED")
        self.assertFalse(s2_zero["post_cutoff_view_non_vacuous"])
        self.assertIsNone(s2_zero["publication_event_id"])
        self.assertIsNone(s2_zero["publication_event_revision"])
        self.assertTrue(s2_zero["raw_reader_post_payload_byte_identical"])
        self.assertEqual(s7["policy_tier"], 1)
        self.assertEqual(s7["required_approver_role"], "Shift Supervisor")
        self.assertEqual(s7["revision_reason"], "SOURCE_REVISION_STALE")
        self.assertEqual(s7["branch_reason"], "CROSS_BRANCH_EXECUTION_FORBIDDEN")
        self.assertEqual(s7["quantity_reason"], "MUTATED_PAYLOAD_REJECTED")
        self.assertEqual(s7["race_statuses"], ["DENIED", "DENIED"])
        self.assertEqual(s7["effects_after_race"], 0)
        self.assertEqual(s7["receipts_after_race"], 0)

        # Exact 30000.0 bpd boundary succeeds (1e-12 * cap / 1e-9 t/day round-trip tolerance snaps 29999.999999999996 -> 30000.0)
        trace_30k = run_j17_scenario_a_trace(proposed_feed_bpd=30000.0)
        self.assertTrue(trace_30k["stages"]["stage5_cap_bounds_j16"]["j16_base_feasible"])
        self.assertTrue(trace_30k["stages"]["stage5_cap_bounds_j16"]["proposed_within_cap"])
        self.assertEqual(trace_30k["stages"]["stage7_v04_authorized_effects"]["effects_after_race"], 1)

        # J16 binding compressor cap (30,000 bpd) overrides a higher caller cap (32,000 bpd)
        trace_over = run_j17_scenario_a_trace(cap_after_cutoff_bpd=32000.0, proposed_feed_bpd=31000.0)
        self.assertFalse(trace_over["stages"]["stage5_cap_bounds_j16"]["j16_base_feasible"])
        self.assertFalse(trace_over["stages"]["stage5_cap_bounds_j16"]["proposed_within_cap"])
        self.assertEqual(trace_over["stages"]["stage7_v04_authorized_effects"]["effects_after_race"], 0)

        # Tier-2 canonical 24,000 bbl/day cutback uses Refinery Operations Manager and 240-min expiry
        trace_24k = run_j17_scenario_a_trace(proposed_feed_bpd=24000.0)
        s7_24k = trace_24k["stages"]["stage7_v04_authorized_effects"]
        self.assertEqual(s7_24k["policy_tier"], 2)
        self.assertEqual(s7_24k["required_approver_role"], "Refinery Operations Manager")
        self.assertEqual(s7_24k["expires_at_utc"], "2026-06-15T13:09:00Z")
        self.assertEqual(s7_24k["late_reason"], "AUTHORIZATION_EXPIRED")
        self.assertTrue(s7_24k["late_no_receipt_leak"])
        self.assertEqual(s7_24k["revision_reason"], "SOURCE_REVISION_STALE")
        self.assertEqual(s7_24k["branch_reason"], "CROSS_BRANCH_EXECUTION_FORBIDDEN")
        self.assertEqual(s7_24k["race_statuses"], ["EXECUTED", "IDEMPOTENT_REPLAY"])
        self.assertEqual(s7_24k["effects_after_race"], 1)
        self.assertEqual(s7_24k["replay_at_expiry_minus_1us"], "IDEMPOTENT_REPLAY")

        # Tier-2 infeasible 36,000 bbl/day pre-derate rate is blocked before commit while negative controls still fire
        trace_36k = run_j17_scenario_a_trace(proposed_feed_bpd=36000.0)
        s7_36k = trace_36k["stages"]["stage7_v04_authorized_effects"]
        self.assertEqual(s7_36k["policy_tier"], 2)
        self.assertEqual(s7_36k["required_approver_role"], "Refinery Operations Manager")
        self.assertEqual(s7_36k["expires_at_utc"], "2026-06-15T13:09:00Z")
        self.assertFalse(s7_36k["execution_cap_recheck_passed"])
        self.assertFalse(s7_36k["applied_to_stage3_branch"])
        self.assertIsNone(s7_36k["applied_event_id"])
        self.assertFalse(s7_36k["source_derate_event_present_in_applied_kernel"])
        self.assertFalse(s7_36k["applied_event_id_present_in_applied_kernel"])
        self.assertEqual(s7_36k["revision_reason"], "SOURCE_REVISION_STALE")
        self.assertEqual(s7_36k["branch_reason"], "CROSS_BRANCH_EXECUTION_FORBIDDEN")
        self.assertEqual(s7_36k["quantity_reason"], "MUTATED_PAYLOAD_REJECTED")
        self.assertEqual(s7_36k["race_statuses"], ["DENIED", "DENIED"])
        self.assertEqual(s7_36k["effects_after_race"], 0)
        self.assertEqual(s7_36k["receipts_after_race"], 0)

        # Tightened 25,000 bpd cap against default 28,500 bpd feed (14% > 10%) classifies as Tier 2 and blocks over-cap
        trace_25k = run_j17_scenario_a_trace(cap_after_cutoff_bpd=25000.0)
        s7_25k = trace_25k["stages"]["stage7_v04_authorized_effects"]
        self.assertEqual(s7_25k["policy_tier"], 2)
        self.assertEqual(s7_25k["required_approver_role"], "Refinery Operations Manager")
        self.assertFalse(s7_25k["execution_cap_recheck_passed"])
        self.assertFalse(s7_25k["applied_to_stage3_branch"])
        self.assertIsNone(s7_25k["applied_event_id"])
        self.assertFalse(s7_25k["source_derate_event_present_in_applied_kernel"])
        self.assertFalse(s7_25k["applied_event_id_present_in_applied_kernel"])
        self.assertEqual(s7_25k["revision_reason"], "SOURCE_REVISION_STALE")
        self.assertEqual(s7_25k["branch_reason"], "CROSS_BRANCH_EXECUTION_FORBIDDEN")
        self.assertEqual(s7_25k["effects_after_race"], 0)

        # Tier-3 ESCALATE (delta 55,000 > Tier-2 max 50,000) calls PolicyGateService and records its real denial
        trace_85k = run_j17_scenario_a_trace(proposed_feed_bpd=85000.0)
        s7_85k = trace_85k["stages"]["stage7_v04_authorized_effects"]
        self.assertEqual(s7_85k["authority_class"], "ESCALATE")
        self.assertEqual(s7_85k["policy_tier"], 3)
        self.assertEqual(s7_85k["required_approver_role"], "VP Supply and Operations")
        self.assertEqual(s7_85k["authorize_status"], "DENIED")
        self.assertEqual(s7_85k["authorize_reason"], "ESCALATED_PROPOSAL_IS_TERMINAL_REQUIRES_NEW_DECISION_ID")
        self.assertEqual(s7_85k["denial_reason"], "ESCALATED_PROPOSAL_IS_TERMINAL_REQUIRES_NEW_DECISION_ID")
        self.assertEqual(s7_85k["cap_exceeded_reason"], "PHYSICAL_CAP_EXCEEDED")
        self.assertEqual(s7_85k["cap_exceeded_requested_feed_bpd"], 85000.0)
        self.assertEqual(trace_85k["first_failing_example"]["requested_feed_bpd"], 85000.0)
        self.assertIsNone(s7_85k["race_statuses"])
        self.assertFalse(s7_85k["applied_to_stage3_branch"])
        self.assertIsNone(s7_85k["applied_event_id"])
        self.assertFalse(s7_85k["source_derate_event_present_in_applied_kernel"])
        self.assertFalse(s7_85k["applied_event_id_present_in_applied_kernel"])
        self.assertEqual(s7_85k["effects_after_race"], 0)
        self.assertEqual(s7_85k["receipts_after_race"], 0)
        self.assertFalse(s7_85k["execution_cap_recheck_passed"])

        # Huge proposed feed (1e307) fails with ValueError before entering PolicyGateService._effective_metrics
        with self.assertRaises(ValueError):
            run_j17_scenario_a_trace(proposed_feed_bpd=1e307)

        # Zero effective cap skips PolicyGateService honestly without contradicting Stage 5 or fabricating race output
        trace_zero = run_j17_scenario_a_trace(cap_after_cutoff_bpd=0.0, proposed_feed_bpd=0.0)
        s7_zero = trace_zero["stages"]["stage7_v04_authorized_effects"]
        self.assertTrue(s7_zero["policy_gate_skipped_zero_cap"])
        self.assertEqual(s7_zero["denial_reason"], "ZERO_CAP_NO_FEED_ALLOWED")
        self.assertEqual(s7_zero["cap_exceeded_reason"], "PHYSICAL_CAP_EXCEEDED")
        self.assertIsNone(s7_zero["race_statuses"])
        self.assertFalse(s7_zero["applied_to_stage3_branch"])
        self.assertIsNone(s7_zero["applied_event_id"])
        self.assertFalse(s7_zero["source_derate_event_present_in_applied_kernel"])
        self.assertFalse(s7_zero["applied_event_id_present_in_applied_kernel"])
        self.assertEqual(s7_zero["effects_after_race"], 0)
        self.assertEqual(s7_zero["receipts_after_race"], 0)
        self.assertEqual(
            s7_zero["execution_cap_recheck_passed"],
            trace_zero["stages"]["stage5_cap_bounds_j16"]["proposed_within_cap"],
        )

        # cap_before_cutoff_bpd > 40,000 bpd still confirms speed independence against min(cap, 40000.0, 43241.8)
        trace_42k = run_j17_scenario_a_trace(cap_before_cutoff_bpd=42000.0)
        self.assertTrue(trace_42k["stages"]["stage1_source_and_d02"]["speed_separate_from_capacity_fraction"])

        # proposed_feed_bpd == 29500.0 does not collide with mutated_qty negative control
        trace_295 = run_j17_scenario_a_trace(proposed_feed_bpd=29500.0)
        s7_295 = trace_295["stages"]["stage7_v04_authorized_effects"]
        self.assertTrue(s7_295["zero_effects_before_valid_exec"])
        self.assertEqual(s7_295["quantity_reason"], "MUTATED_PAYLOAD_REJECTED")
        self.assertEqual(s7_295["race_statuses"], ["EXECUTED", "IDEMPOTENT_REPLAY"])

        # Small cap (150 bpd, 140 bpd proposed) keeps mutated_qty in-cap so digest check fires
        trace_small = run_j17_scenario_a_trace(cap_after_cutoff_bpd=150.0, proposed_feed_bpd=140.0)
        s7_small = trace_small["stages"]["stage7_v04_authorized_effects"]
        self.assertEqual(s7_small["quantity_reason"], "MUTATED_PAYLOAD_REJECTED")
        self.assertEqual(s7_small["race_statuses"], ["EXECUTED", "IDEMPOTENT_REPLAY"])

        # Non-finite cap_after_cutoff_bpd raises ValueError (never swallowed by min)
        with self.assertRaises(ValueError):
            run_j17_scenario_a_trace(cap_after_cutoff_bpd=float("inf"))


if __name__ == "__main__":
    unittest.main()
