#!/usr/bin/env python3
"""Tests for J14 (#135): time-grid-stable tank integrator and control state."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from fractions import Fraction
import json
import math
import unittest

from generators import equations as eq
from generators.time_grid_integrator import (
    BlockLatch,
    IntervalControlState,
    build_chicago_dst_utc_window,
    check_grid_parity,
    constant_rate_parity_snapshot,
    evaluate_nonlinear_blend_rvp,
    evaluate_nonlinear_fcc,
    integrate_linear_ramp_segment,
    integrate_piecewise_linear_schedule,
    solve_earliest_quadratic_crossing,
)


def _exact_ramp_integral(r0: Fraction, slope: Fraction, dt: Fraction) -> Fraction:
    return r0 * dt + Fraction(1, 2) * slope * dt * dt


class TestQuadraticCrossingSolver(unittest.TestCase):
    def test_linear_and_quadratic_exact_roots(self) -> None:
        # Linear: 500 + 5*t = 600 -> t = 20
        self.assertAlmostEqual(
            solve_earliest_quadratic_crossing(500.0, 600.0, 0.0, 5.0, 60.0), 20.0, places=12
        )
        # Quadratic: 0.5*2*t^2 - 10*t + 16 = (t-2)(t-8) = 0 -> earliest root t = 2
        self.assertAlmostEqual(
            solve_earliest_quadratic_crossing(16.0, 0.0, 2.0, -10.0, 10.0), 2.0, places=12
        )
        # Starting exactly on bound excludes t=0 and returns second root t=10
        self.assertAlmostEqual(
            solve_earliest_quadratic_crossing(1000.0, 1000.0, 1.0, -5.0, 20.0), 10.0, places=12
        )
        # No root inside (0, dt_s]
        self.assertIsNone(solve_earliest_quadratic_crossing(500.0, 600.0, 0.0, 0.0, 60.0))
        self.assertIsNone(solve_earliest_quadratic_crossing(500.0, 600.0, 0.0, 1.0, 60.0))
        self.assertIsNone(solve_earliest_quadratic_crossing(500.0, 600.0, -1.0, 0.0, 60.0))

    def test_overflow_and_invalid_inputs_fail_closed(self) -> None:
        # Huge coefficients do not raise OverflowError or produce NaN.
        res = solve_earliest_quadratic_crossing(1e300, -1e300, 1e300, -2e300, 10.0)
        if res is not None:
            self.assertTrue(math.isfinite(res))
            self.assertGreater(res, 0.0)
            self.assertLessEqual(res, 10.0)
        with self.assertRaises(ValueError):
            solve_earliest_quadratic_crossing(True, 100.0, 0.0, 1.0, 10.0)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            solve_earliest_quadratic_crossing(0.0, 100.0, float("nan"), 1.0, 10.0)
        with self.assertRaises(ValueError):
            solve_earliest_quadratic_crossing(0.0, 100.0, 0.0, 1.0, 0.0)


class TestClosedFormRampAndSimultaneousEvents(unittest.TestCase):
    def test_two_crossings_and_mid_interval_limit_change_exact_fraction(self) -> None:
        """Exact analytical Fraction oracle: MAX crossing, ramp reversal, limit step, MIN crossing.

        Segment 1: t in [0, 30], bounds [0, 1000], opening = 950.
          in(t) = 20 - 1*t (hits 0 at t=20; use piecewise or safe slope!)
        Let's choose strictly non-negative linear rates across both segments:
          Segment 1: t in [0, 20], bounds [0, 1000], opening = 900.
            in(t) = 20 - t  (>= 0 on [0, 20])
            out(t) = 5      (constant)
            loss(t) = 0
            Net rate: b = 15, a = -1.
            m(t) = 900 + 15t - 0.5t^2.
            Reaches MAX=1000 when 0.5t^2 - 15t + 100 = 0 -> (t - 10)(t - 20) = 0 -> t1 = 10.
            From t=10 to t=15: in(t) - out(t) = 15 - t >= 0, so tank rides MAX under 'throttle'.
            At t=15: in(t) = 5 = out(t), net rate turns negative!
            From t=15 to t=20: tank drains freely below MAX:
              m(20) = 1000 - integral_{15}^{20} (t - 15) dt = 1000 - 12.5 = 987.5.
          Segment 2: t in [20, 40], limit step raises MIN from 0 to 900 (valid since 900 <= 987.5 <= 1000)!
            in(t) = 0, out(t) = 10, loss(t) = 0.
            Net rate = -10. Reaches MIN=900 at t2 = 20 + (987.5 - 900)/10 = 28.75!
            From t=28.75 to t=40: rides MIN=900 with throttle (accepted_out = 0, unaccepted_out = 112.5).
        """
        schedule = [
            {
                "t_start_s": 0.0,
                "t_end_s": 20.0,
                "min_kg": 0.0,
                "max_kg": 1000.0,
                "in0": 20.0,
                "in_slope": -1.0,
                "out0": 5.0,
                "out_slope": 0.0,
                "loss0": 0.0,
                "loss_slope": 0.0,
            },
            {
                "t_start_s": 20.0,
                "t_end_s": 40.0,
                "min_kg": 900.0,
                "max_kg": 1000.0,
                "in0": 0.0,
                "in_slope": 0.0,
                "out0": 10.0,
                "out_slope": 0.0,
                "loss0": 0.0,
                "loss_slope": 0.0,
            },
        ]
        res = integrate_piecewise_linear_schedule(900.0, schedule, rule="throttle")

        # Exact Fraction arithmetic oracle
        in_seg1_0_10 = _exact_ramp_integral(Fraction(20), Fraction(-1), Fraction(10))  # 150
        in_seg1_10_15 = _exact_ramp_integral(Fraction(10), Fraction(-1), Fraction(5))  # 37.5
        out_seg1_10_15 = Fraction(5) * Fraction(5)  # 25
        throttled_exact = in_seg1_10_15 - out_seg1_10_15  # 12.5
        in_seg1_15_20 = _exact_ramp_integral(Fraction(5), Fraction(-1), Fraction(5))  # 12.5
        out_seg1_0_20 = Fraction(5) * Fraction(20)  # 100
        m20_exact = Fraction(1000) + in_seg1_15_20 - Fraction(25)  # 987.5
        t2_exact = Fraction(20) + (m20_exact - Fraction(900)) / Fraction(10)  # 28.75
        acc_out_exact = out_seg1_0_20 + (m20_exact - Fraction(900))  # 187.5
        unacc_out_exact = Fraction(10) * (Fraction(40) - t2_exact)  # 112.5
        acc_in_exact = in_seg1_0_10 + out_seg1_10_15 + in_seg1_15_20  # 187.5

        self.assertEqual(res["crossing_bounds"], ["MAX", "MIN"])
        self.assertEqual(len(res["crossing_times_s"]), 2)
        self.assertLessEqual(abs(res["crossing_times_s"][0] - 10.0), 1e-6)
        self.assertLessEqual(abs(res["crossing_times_s"][1] - float(t2_exact)), 1e-6)
        self.assertAlmostEqual(res["closing_kg"], 900.0, places=9)
        self.assertAlmostEqual(res["accepted_kg"], float(acc_in_exact), places=9)
        self.assertAlmostEqual(res["throttled_or_deferred_kg"], float(throttled_exact), places=9)
        self.assertAlmostEqual(res["accepted_outflow_kg"], float(acc_out_exact), places=9)
        self.assertAlmostEqual(res["unaccepted_outflow_kg"], float(unacc_out_exact), places=9)
        self.assertAlmostEqual(res["mass_residual_kg"], 0.0, places=9)

    def test_simultaneous_knot_limit_change_and_contact(self) -> None:
        """At t=10: tank reaches 800, limit max_kg drops 1000->800, and inflow rate jumps 10->20."""
        schedule = [
            {
                "t_start_s": 0.0,
                "t_end_s": 10.0,
                "min_kg": 0.0,
                "max_kg": 1000.0,
                "in0": 10.0,
                "in_slope": 0.0,
                "out0": 0.0,
                "out_slope": 0.0,
                "loss0": 0.0,
                "loss_slope": 0.0,
            },
            {
                "t_start_s": 10.0,
                "t_end_s": 20.0,
                "min_kg": 0.0,
                "max_kg": 800.0,  # simultaneous limit step exactly touching mass=800
                "in0": 20.0,
                "in_slope": 0.0,
                "out0": 5.0,
                "out_slope": 0.0,
                "loss0": 0.0,
                "loss_slope": 0.0,
            },
        ]
        res = integrate_piecewise_linear_schedule(700.0, schedule, rule="divert")
        self.assertEqual(res["crossing_bounds"], ["MAX"])
        self.assertAlmostEqual(res["crossing_times_s"][0], 10.0, places=9)
        self.assertAlmostEqual(res["closing_kg"], 800.0, places=9)
        self.assertAlmostEqual(res["accepted_kg"], 150.0, places=9)  # 100 + 50
        self.assertAlmostEqual(res["diverted_kg"], 150.0, places=9)  # (20-5)*10
        self.assertAlmostEqual(res["accepted_outflow_kg"], 50.0, places=9)
        self.assertAlmostEqual(res["mass_residual_kg"], 0.0, places=9)

    def test_block_latch_draining_to_min_in_single_segment(self) -> None:
        """Under block rule at MAX, inflow stays blocked while draining all the way to MIN."""
        res = integrate_linear_ramp_segment(
            opening_kg=950.0,
            min_kg=900.0,
            max_kg=1000.0,
            in0=10.0,
            in_slope=0.0,
            out0=5.0,
            out_slope=0.0,
            loss0=0.0,
            loss_slope=0.0,
            dt_s=60.0,
            rule="block",
        )
        # Hits MAX at t=10; drains 100 kg at 5 kg/s -> hits MIN=900 at t=30; holds MIN on [30, 60].
        self.assertEqual(res["crossing_bounds"], ["MAX", "MIN"])
        self.assertAlmostEqual(res["crossing_times_s"][0], 10.0, places=9)
        self.assertAlmostEqual(res["crossing_times_s"][1], 30.0, places=9)
        self.assertAlmostEqual(res["closing_kg"], 900.0, places=9)
        self.assertAlmostEqual(res["accepted_kg"], 100.0, places=9)
        self.assertAlmostEqual(res["blocked_kg"], 500.0, places=9)
        self.assertAlmostEqual(res["accepted_outflow_kg"], 150.0, places=9)
        self.assertAlmostEqual(res["blocked_outflow_kg"], 150.0, places=9)
        self.assertAlmostEqual(res["mass_residual_kg"], 0.0, places=9)


class TestGridParityAndNonlinearOutputs(unittest.TestCase):
    def _run_interval_grid(
        self,
        start_utc: datetime,
        end_utc: datetime,
        step_seconds: float,
        *,
        rule: str = "block",
    ) -> dict:
        state = IntervalControlState(
            clock_utc=start_utc.isoformat(),
            tank_masses_kg={"TK-1": 900.0, "TK-2": 500.0},
            tank_bounds_kg={"TK-1": (0.0, 1000.0), "TK-2": (0.0, 2000.0)},
            control_interval_s=60.0,
        )

        def profile_fn(tank_id: str, t0: float, t1: float) -> dict[str, float]:
            # Periodic 60s ramp within every control interval.
            local = t0 % 60.0
            if tank_id == "TK-1":
                if local < 30.0:
                    return {
                        "in0": 8.0 + 0.1 * local,
                        "in_slope": 0.1,
                        "out0": 2.0,
                        "out_slope": 0.0,
                        "loss0": 0.1,
                        "loss_slope": 0.0,
                    }
                return {
                    "in0": 11.0 - 0.2 * (local - 30.0),
                    "in_slope": -0.2,
                    "out0": 3.0,
                    "out_slope": 0.0,
                    "loss0": 0.1,
                    "loss_slope": 0.0,
                }
            return {
                "in0": 4.0,
                "in_slope": 0.0,
                "out0": 2.0,
                "out_slope": 0.0,
                "loss0": 0.05,
                "loss_slope": 0.0,
            }

        def controller(snap: dict) -> dict:
            tk1 = snap["tank_masses_kg"]["TK-1"]
            return {"mode": "HIGH_LEVEL_GUARD" if tk1 >= 950.0 else "NORMAL"}

        res = state.advance_to(
            end_utc,
            step_seconds=step_seconds,
            tank_profiles=profile_fn,
            controller_fn=controller,
            rule=rule,
            knot_times_s=[30.0 + 60.0 * k for k in range(int((end_utc - start_utc).total_seconds() // 60) + 1)],
        )
        # Feed interval totals into nonlinear EQ-08 Chevron RVP and EQ-06 FCC unit models.
        acc = max(1.0, res["cumulative_dispositions"]["accepted_kg"])
        blk = max(0.0, res["cumulative_dispositions"]["blocked_kg"])
        butane_frac = min(0.10, 0.01 + 0.05 * (blk / (acc + blk)))
        rvp_psi = evaluate_nonlinear_blend_rvp([1.0 - butane_frac, butane_frac], [5.6, 52.0])
        fcc = evaluate_nonlinear_fcc(feed_t_per_day=3000.0 + 0.01 * acc)
        return {
            "start_utc": start_utc.isoformat(),
            "end_utc": end_utc.isoformat(),
            "tank_totals": {
                **res["tank_masses_kg"],
                **res["cumulative_dispositions"],
            },
            "nonlinear_outputs": {
                "chevron_rvp_psi": rvp_psi,
                "fcc_conversion_wt_pct": float(fcc["conversion_wt_pct"]),
            },
            "crossing_times_s": [ev["elapsed_s"] for ev in res["crossing_events"]],
            "decisions": [d["mode"] for d in res["decisions"]],
            "controller_call_count": res["controller_call_count"],
        }

    def test_grid_parity_60s_10s_1s_across_all_dispositions_and_nonlinear(self) -> None:
        start = datetime(2026, 6, 15, 11, 0, 0, tzinfo=timezone.utc)
        end = start + timedelta(minutes=5)
        for rule in ("throttle", "divert", "block"):
            grids = {
                f"{dt}s": self._run_interval_grid(start, end, float(dt), rule=rule)
                for dt in (60, 10, 1)
            }
            parity = check_grid_parity(grids)
            self.assertTrue(parity["ok"], f"{rule}: {parity['reasons']}")
            self.assertEqual(parity["decision_flips"], 0)
            self.assertLessEqual(parity["max_tank_rel_drift"], 1e-9)
            self.assertLessEqual(parity["max_nonlinear_rel_drift"], 1e-4)
            self.assertLessEqual(parity["max_crossing_abs_drift_s"], 1e-6)
            for label, g in grids.items():
                self.assertEqual(g["controller_call_count"], 5, label)

    def test_chicago_dst_23h_24h_25h_across_60_10_1s(self) -> None:
        cases = [
            ("2026-03-07", 23.0),
            ("2026-06-15", 24.0),
            ("2026-10-31", 25.0),
        ]
        for local_date, expected_hours in cases:
            start_utc, end_utc, elapsed_h = build_chicago_dst_utc_window(local_date, start_hour_local=6)
            self.assertEqual(elapsed_h, expected_hours, local_date)
            total_s = int(elapsed_h * 3600)
            expected_calls = total_s // 60

            grids = {}
            for dt in (60, 10, 1):
                state = IntervalControlState(
                    clock_utc=start_utc.isoformat(),
                    tank_masses_kg={"TK-1": 500.0},
                    tank_bounds_kg={"TK-1": (0.0, 10_000_000.0)},
                    control_interval_s=60.0,
                )
                res = state.advance_to(
                    end_utc,
                    step_seconds=float(dt),
                    tank_profiles={"TK-1": {"in0": 2.0, "in_slope": 0.0, "out0": 1.0, "out_slope": 0.0}},
                    controller_fn=lambda snap: {"action": "STEADY"},
                    rule="throttle",
                )
                self.assertEqual(res["controller_call_count"], expected_calls)
                grids[f"{dt}s"] = {
                    "start_utc": start_utc.isoformat(),
                    "end_utc": end_utc.isoformat(),
                    "tank_totals": {
                        **res["tank_masses_kg"],
                        **res["cumulative_dispositions"],
                    },
                    "nonlinear_outputs": {},
                    "crossing_times_s": [],
                    "decisions": [d["action"] for d in res["decisions"]],
                }
            parity = check_grid_parity(grids)
            self.assertTrue(parity["ok"], f"{local_date}: {parity['reasons']}")
            self.assertAlmostEqual(
                grids["60s"]["tank_totals"]["TK-1"], 500.0 + float(total_s), places=6
            )


class TestSubstepCheckpointAndController(unittest.TestCase):
    def test_mid_interval_checkpoint_restart_preserves_latch_and_single_call(self) -> None:
        t0 = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
        t_mid = t0 + timedelta(seconds=23)
        t_end = t0 + timedelta(seconds=60)
        profiles = {"TK-1": {"in0": 10.0, "in_slope": 0.0, "out0": 5.0, "out_slope": 0.0}}

        calls = {"count": 0}

        def ctrl(snap: dict) -> dict:
            calls["count"] += 1
            return {"mode": "AUTO_BLOCK"}

        # Baseline single 60s step
        base = IntervalControlState(
            clock_utc=t0.isoformat(),
            tank_masses_kg={"TK-1": 950.0},
            tank_bounds_kg={"TK-1": (0.0, 1000.0)},
            control_interval_s=60.0,
        )
        base_res = base.advance_to(t_end, step_seconds=60.0, tank_profiles=profiles, controller_fn=ctrl, rule="block")
        self.assertEqual(calls["count"], 1)
        self.assertEqual(base_res["controller_call_count"], 1)

        # Split run: 1s substeps to t+23s (latch triggered at t+10s), checkpoint, restore, finish to t+60s.
        calls["count"] = 0
        part = IntervalControlState(
            clock_utc=t0.isoformat(),
            tank_masses_kg={"TK-1": 950.0},
            tank_bounds_kg={"TK-1": (0.0, 1000.0)},
            control_interval_s=60.0,
        )
        part.advance_to(t_mid, step_seconds=1.0, tank_profiles=profiles, controller_fn=ctrl, rule="block")
        self.assertEqual(part.controller_call_count, 1)
        self.assertIn("TK-1", part.active_blocks)
        self.assertEqual(part.active_blocks["TK-1"].bound, "MAX")
        self.assertAlmostEqual(part.active_blocks["TK-1"].latched_at_s, 10.0, places=9)
        self.assertAlmostEqual(part.active_blocks["TK-1"].expires_at_s, 60.0, places=9)

        ckpt = part.to_checkpoint_bytes()
        restored = IntervalControlState.from_checkpoint_bytes(ckpt)
        self.assertIn("TK-1", restored.active_blocks)
        split_res = restored.advance_to(t_end, step_seconds=1.0, tank_profiles=profiles, controller_fn=ctrl, rule="block")

        self.assertEqual(calls["count"], 1, "controller must not be re-invoked after mid-interval restart")
        self.assertEqual(split_res["controller_call_count"], 1)
        self.assertEqual(split_res["active_blocks"], {})
        parity = check_grid_parity({
            "60s": {
                "start_utc": t0.isoformat(),
                "end_utc": t_end.isoformat(),
                "tank_totals": {**base_res["tank_masses_kg"], **base_res["cumulative_dispositions"]},
                "crossing_times_s": [e["elapsed_s"] for e in base_res["crossing_events"]],
                "decisions": [d["mode"] for d in base_res["decisions"]],
            },
            "1s_restarted": {
                "start_utc": t0.isoformat(),
                "end_utc": t_end.isoformat(),
                "tank_totals": {**split_res["tank_masses_kg"], **split_res["cumulative_dispositions"]},
                "crossing_times_s": [e["elapsed_s"] for e in split_res["crossing_events"]],
                "decisions": [d["mode"] for d in split_res["decisions"]],
            },
        })
        self.assertTrue(parity["ok"], parity["reasons"])

    def test_tampered_or_noncanonical_checkpoint_fails_closed(self) -> None:
        t0 = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
        st = IntervalControlState(
            clock_utc=t0.isoformat(),
            tank_masses_kg={"TK-1": 500.0},
            tank_bounds_kg={"TK-1": (0.0, 1000.0)},
        )
        raw = st.to_checkpoint_bytes()
        obj = json.loads(raw)

        # Tampered field without digest update
        tampered = dict(obj)
        tampered["controller_call_count"] = 99
        with self.assertRaises(ValueError):
            IntervalControlState.from_checkpoint_bytes(
                json.dumps(tampered, sort_keys=True, separators=(",", ":")).encode("utf-8")
            )

        # Non-canonical whitespace with valid digest
        with self.assertRaises(ValueError):
            IntervalControlState.from_checkpoint_bytes(
                json.dumps(obj, sort_keys=True, indent=2).encode("utf-8")
            )

        # Invalid schema
        bad_schema = dict(obj)
        bad_schema["schema"] = "wrong/1"
        with self.assertRaises(ValueError):
            IntervalControlState.from_checkpoint_bytes(
                json.dumps(bad_schema, sort_keys=True, separators=(",", ":")).encode("utf-8")
            )


class TestConstantRateParityAndNegativeControls(unittest.TestCase):
    def test_zero_slope_parity_with_j13_and_eq02(self) -> None:
        cases = [
            (900.0, 0.0, 1000.0, 10.0, 2.0, 0.5, 60.0),   # MAX crossing
            (100.0, 0.0, 1000.0, 1.0, 10.0, 0.5, 60.0),   # MIN crossing
            (500.0, 0.0, 1000.0, 4.0, 2.0, 0.5, 60.0),    # no crossing
        ]
        for op, lo, hi, q_in, q_out, q_loss, dt in cases:
            for rule in ("throttle", "divert", "block"):
                snap = constant_rate_parity_snapshot(op, lo, hi, q_in, q_out, q_loss, dt, rule)
                j14, j13, eq02 = snap["j14"], snap["j13"], snap["eq02"]
                for key in (
                    "closing_kg",
                    "accepted_kg",
                    "throttled_or_deferred_kg",
                    "diverted_kg",
                    "blocked_kg",
                    "accepted_outflow_kg",
                    "unaccepted_outflow_kg",
                    "blocked_outflow_kg",
                    "loss_kg",
                ):
                    self.assertAlmostEqual(j14[key], j13[key], places=9, msg=f"{rule} {key}")
                self.assertEqual(j14["crossing_occurred"], j13["crossing_occurred"])
                self.assertEqual(j14["crossing_bound"], j13["crossing_bound"])
                if j14["crossing_occurred"]:
                    self.assertAlmostEqual(j14["crossing_time_s"], j13["crossing_time_s"], places=9)
                    self.assertAlmostEqual(j14["crossing_time_s"], eq02.crossing_time_s, places=9)
                self.assertAlmostEqual(j14["closing_kg"], eq02.closing_mass_kg, places=9)
                self.assertAlmostEqual(j14["accepted_kg"], eq02.accepted_inflow_kg, places=9)
                self.assertAlmostEqual(j14["accepted_outflow_kg"], eq02.accepted_outflow_kg, places=9)
                self.assertAlmostEqual(j14["loss_kg"], eq02.loss_kg, places=9)

    def test_planted_integration_error_negative_controls_fail_parity(self) -> None:
        t0 = "2026-06-15T11:00:00+00:00"
        t1 = "2026-06-15T11:01:00+00:00"

        # Exact reference: ramp segment hits MAX=1000 at t=10 under block rule.
        ref = integrate_linear_ramp_segment(
            opening_kg=950.0,
            min_kg=0.0,
            max_kg=1000.0,
            in0=10.0,
            in_slope=0.1,
            out0=5.0,
            out_slope=0.0,
            loss0=0.0,
            loss_slope=0.0,
            dt_s=60.0,
            rule="block",
            t_offset_s=0.0,
            block_expires_at_s=60.0,
            tank_id="TK-1",
        )
        ref_entry = {
            "start_utc": t0,
            "end_utc": t1,
            "tank_totals": {
                "closing_kg": ref["closing_kg"],
                "accepted_kg": ref["accepted_kg"],
                "blocked_kg": ref["blocked_kg"],
            },
            "crossing_times_s": ref["crossing_times_s"],
            "decisions": ["BLOCK"],
        }

        # Planted error 1: unsplit endpoint Euler clip (drops crossing time and miscomputes accepted/closing).
        euler_in = (10.0 + 0.5 * 0.1 * 60.0) * 60.0
        euler_out = 5.0 * 60.0
        euler_closing = min(1000.0, 950.0 + euler_in - euler_out)
        unsplit = {
            "start_utc": t0,
            "end_utc": t1,
            "tank_totals": {
                "closing_kg": euler_closing,
                "accepted_kg": euler_in,
                "blocked_kg": 0.0,
            },
            "crossing_times_s": [],
            "decisions": ["HOLD"],
        }
        res_unsplit = check_grid_parity({"ref": ref_entry, "unsplit": unsplit})
        self.assertFalse(res_unsplit["ok"])

        # Planted error 2: dropped quadratic ramp term (uses in_slope=0.0 instead of 0.1).
        dropped_quad = integrate_linear_ramp_segment(
            opening_kg=950.0,
            min_kg=0.0,
            max_kg=1000.0,
            in0=10.0,
            in_slope=0.0,
            out0=5.0,
            out_slope=0.0,
            loss0=0.0,
            loss_slope=0.0,
            dt_s=60.0,
            rule="block",
            t_offset_s=0.0,
            block_expires_at_s=60.0,
            tank_id="TK-1",
        )
        dropped_entry = {
            "start_utc": t0,
            "end_utc": t1,
            "tank_totals": {
                "closing_kg": dropped_quad["closing_kg"],
                "accepted_kg": dropped_quad["accepted_kg"],
                "blocked_kg": dropped_quad["blocked_kg"],
            },
            "crossing_times_s": dropped_quad["crossing_times_s"],
            "decisions": ["BLOCK"],
        }
        res_quad = check_grid_parity({"ref": ref_entry, "dropped_quad": dropped_entry})
        self.assertFalse(res_quad["ok"])

        # Planted error 3: prematurely released block latch at t=20 instead of t=60.
        p1 = integrate_linear_ramp_segment(
            opening_kg=950.0,
            min_kg=0.0,
            max_kg=1000.0,
            in0=10.0,
            in_slope=0.1,
            out0=5.0,
            out_slope=0.0,
            loss0=0.0,
            loss_slope=0.0,
            dt_s=20.0,
            rule="block",
            t_offset_s=0.0,
            block_expires_at_s=60.0,
            tank_id="TK-1",
        )
        p2_bad = integrate_linear_ramp_segment(
            opening_kg=p1["closing_kg"],
            min_kg=0.0,
            max_kg=1000.0,
            in0=12.0,
            in_slope=0.1,
            out0=5.0,
            out_slope=0.0,
            loss0=0.0,
            loss_slope=0.0,
            dt_s=40.0,
            rule="block",
            active_block=None,  # prematurely dropped!
            t_offset_s=20.0,
            block_expires_at_s=60.0,
            tank_id="TK-1",
        )
        released_entry = {
            "start_utc": t0,
            "end_utc": t1,
            "tank_totals": {
                "closing_kg": p2_bad["closing_kg"],
                "accepted_kg": p1["accepted_kg"] + p2_bad["accepted_kg"],
                "blocked_kg": p1["blocked_kg"] + p2_bad["blocked_kg"],
            },
            "crossing_times_s": p1["crossing_times_s"] + p2_bad["crossing_times_s"],
            "decisions": ["BLOCK"],
        }
        res_latch = check_grid_parity({"ref": ref_entry, "early_release": released_entry})
        self.assertFalse(res_latch["ok"])


class TestReviewRegressionFixes(unittest.TestCase):
    def test_finding1_min_loss_crossover_rising_and_falling_grid_parity(self) -> None:
        """Rising and falling r_in(t) == r_loss(t) crossovers stay conserved and grid-invariant."""
        profiles = [
            # Rising inflow crosses loss0=2.0 at t=20s after hitting MIN.
            ("rising", 100.0, 0.0, 0.1, 10.0, 0.0, 2.0, 0.0),
            # Falling inflow crosses loss0=2.0 at t=40s while pinned at MIN.
            ("falling", 0.0, 6.0, -0.1, 10.0, 0.0, 2.0, 0.0),
        ]
        t0 = "2026-06-15T11:00:00+00:00"
        t1 = "2026-06-15T11:01:00+00:00"
        for name, op, in0, in_s, out0, out_s, loss0, loss_s in profiles:
            for rule in ("throttle", "block"):
                whole = integrate_linear_ramp_segment(
                    opening_kg=op, min_kg=0.0, max_kg=1000.0,
                    in0=in0, in_slope=in_s, out0=out0, out_slope=out_s,
                    loss0=loss0, loss_slope=loss_s, dt_s=60.0, rule=rule,
                    t_offset_s=0.0, block_expires_at_s=60.0, tank_id="TK-1",
                )
                self.assertAlmostEqual(whole["mass_residual_kg"], 0.0, places=9, msg=f"{name}/{rule}")
                disp_sum = (
                    whole["accepted_kg"] + whole["throttled_or_deferred_kg"]
                    + whole["diverted_kg"] + whole["blocked_kg"]
                )
                self.assertAlmostEqual(disp_sum, whole["requested_inflow_kg"], places=9, msg=f"{name}/{rule}")
                self.assertGreaterEqual(whole["closing_kg"], 0.0)
                self.assertLessEqual(whole["closing_kg"], 1000.0)

                # Subdivide into 1s steps carrying BlockLatch and clamped bound.
                m = op
                latch = None
                clamped = None
                totals = {k: 0.0 for k in (
                    "accepted_kg", "throttled_or_deferred_kg", "diverted_kg", "blocked_kg",
                    "accepted_outflow_kg", "unaccepted_outflow_kg", "blocked_outflow_kg", "loss_kg",
                )}
                crossings: list[float] = []
                for sec in range(60):
                    t_s = float(sec)
                    step = integrate_linear_ramp_segment(
                        opening_kg=m, min_kg=0.0, max_kg=1000.0,
                        in0=in0 + in_s * t_s, in_slope=in_s,
                        out0=out0 + out_s * t_s, out_slope=out_s,
                        loss0=loss0 + loss_s * t_s, loss_slope=loss_s,
                        dt_s=1.0, rule=rule, active_block=latch,
                        t_offset_s=t_s, block_expires_at_s=60.0, tank_id="TK-1",
                        initial_clamped_bound=clamped,
                    )
                    m = step["closing_kg"]
                    latch = step["active_block"]
                    clamped = step["ending_clamped_bound"]
                    for k in totals:
                        totals[k] += step[k]
                    crossings.extend(step["crossing_times_s"])

                parity = check_grid_parity({
                    "60s": {
                        "start_utc": t0, "end_utc": t1,
                        "tank_totals": {"closing_kg": whole["closing_kg"], **{k: whole[k] for k in totals}},
                        "crossing_times_s": whole["crossing_times_s"],
                        "decisions": [rule],
                    },
                    "1s": {
                        "start_utc": t0, "end_utc": t1,
                        "tank_totals": {"closing_kg": m, **totals},
                        "crossing_times_s": crossings,
                        "decisions": [rule],
                    },
                })
                self.assertTrue(parity["ok"], f"{name}/{rule}: {parity['reasons']}")

    def test_finding1_sub_time_eps_crossover_midpoint_sign(self) -> None:
        """When 0 < u_cross <= time_eps at MIN, midpoint sign classifies the true regime."""
        # Rising past crossover: d_loss_0 = -1e-16, d_loss_s = +1.0 -> u_cross = 1e-16 < time_eps.
        # Over (0, 10) r_in > r_loss almost everywhere, so MIN_BLOCK must refill instead of pinning at 0.
        latch = BlockLatch(bound="MIN", rule="block", latched_at_s=0.0, expires_at_s=10.0, tank_id="TK-1")
        rising_blk = integrate_linear_ramp_segment(
            opening_kg=0.0, min_kg=0.0, max_kg=1000.0,
            in0=2.0 - 1e-16, in_slope=1.0, out0=5.0, out_slope=0.0,
            loss0=2.0, loss_slope=0.0, dt_s=10.0, rule="block",
            active_block=latch, t_offset_s=0.0, block_expires_at_s=10.0, tank_id="TK-1",
        )
        self.assertAlmostEqual(rising_blk["closing_kg"], 50.0, places=9)
        self.assertAlmostEqual(rising_blk["mass_residual_kg"], 0.0, places=9)

        # Falling past crossover: d_loss_0 = +1e-16, d_loss_s = -1.0 -> u_cross = 1e-16 < time_eps.
        # Over (0, 1) r_in < r_loss almost everywhere, so MIN_CLAMP must cap loss to inflow with zero residual.
        falling_clamp = integrate_linear_ramp_segment(
            opening_kg=0.0, min_kg=0.0, max_kg=1000.0,
            in0=2.0 + 1e-16, in_slope=-1.0, out0=5.0, out_slope=0.0,
            loss0=2.0, loss_slope=0.0, dt_s=1.0, rule="throttle",
            initial_clamped_bound="MIN",
        )
        self.assertAlmostEqual(falling_clamp["closing_kg"], 0.0, places=9)
        self.assertAlmostEqual(falling_clamp["loss_kg"], falling_clamp["accepted_kg"], places=9)
        self.assertAlmostEqual(falling_clamp["mass_residual_kg"], 0.0, places=9)

    def test_finding2_schedule_block_latch_persists_without_explicit_expiry(self) -> None:
        """integrate_piecewise_linear_schedule defaults latch expiry to final t_end_s."""
        schedule = [
            {
                "t_start_s": 0.0, "t_end_s": 30.0,
                "min_kg": 0.0, "max_kg": 1000.0,
                "in0": 10.0, "in_slope": 0.0, "out0": 5.0, "out_slope": 0.0,
                "loss0": 0.0, "loss_slope": 0.0,
            },
            {
                "t_start_s": 30.0, "t_end_s": 60.0,
                "min_kg": 0.0, "max_kg": 1000.0,
                "in0": 10.0, "in_slope": 0.0, "out0": 5.0, "out_slope": 0.0,
                "loss0": 0.0, "loss_slope": 0.0,
            },
        ]
        res = integrate_piecewise_linear_schedule(950.0, schedule, rule="block")
        self.assertEqual(res["crossing_bounds"], ["MAX"])
        self.assertEqual(len(res["crossing_times_s"]), 1)
        self.assertAlmostEqual(res["crossing_times_s"][0], 10.0, places=9)
        self.assertAlmostEqual(res["closing_kg"], 750.0, places=9)
        self.assertAlmostEqual(res["blocked_kg"], 500.0, places=9)
        self.assertAlmostEqual(res["accepted_kg"], 100.0, places=9)
        self.assertIsNone(res["active_block"])

    def test_finding3_advance_to_rejects_sub_microsecond_step_and_knot(self) -> None:
        """advance_to fails closed instead of silently truncating below target_utc."""
        t0 = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
        t1 = t0 + timedelta(seconds=10)
        profiles = {"TK-1": {"in0": 1.0, "in_slope": 0.0, "out0": 0.0, "out_slope": 0.0}}

        st_step = IntervalControlState(
            clock_utc=t0.isoformat(),
            tank_masses_kg={"TK-1": 100.0},
            tank_bounds_kg={"TK-1": (0.0, 1000.0)},
        )
        with self.assertRaises(ValueError):
            st_step.advance_to(
                t1, step_seconds=1e-7, tank_profiles=profiles, controller_fn=lambda s: {"m": "OK"}
            )

        st_knot = IntervalControlState(
            clock_utc=t0.isoformat(),
            tank_masses_kg={"TK-1": 100.0},
            tank_bounds_kg={"TK-1": (0.0, 1000.0)},
        )
        with self.assertRaises(ValueError):
            st_knot.advance_to(
                t1, step_seconds=1.0, tank_profiles=profiles,
                controller_fn=lambda s: {"m": "OK"}, knot_times_s=[1e-7],
            )

    def test_finding4_short_substep_max_and_min_no_oscillation(self) -> None:
        """Short substeps where u_leave <= time_eps do not oscillate between FREE and CLAMP."""
        res_max = integrate_linear_ramp_segment(
            opening_kg=1000.0, min_kg=0.0, max_kg=1000.0,
            in0=1.0, in_slope=-10000.0, out0=1.0 - 2e-12, out_slope=0.0,
            loss0=0.0, loss_slope=0.0, dt_s=1e-4, rule="throttle",
        )
        self.assertAlmostEqual(res_max["closing_kg"], 999.99995, places=9)
        self.assertAlmostEqual(res_max["mass_residual_kg"], 0.0, places=9)
        self.assertGreaterEqual(res_max["closing_kg"], 0.0)
        self.assertLessEqual(res_max["closing_kg"], 1000.0)

        res_min = integrate_linear_ramp_segment(
            opening_kg=0.0, min_kg=0.0, max_kg=1000.0,
            in0=1.0 - 2e-12, in_slope=10000.0, out0=1.0, out_slope=0.0,
            loss0=0.0, loss_slope=0.0, dt_s=1e-4, rule="throttle",
        )
        self.assertAlmostEqual(res_min["closing_kg"], 0.00005, places=9)
        self.assertAlmostEqual(res_min["mass_residual_kg"], 0.0, places=9)
        self.assertGreaterEqual(res_min["closing_kg"], 0.0)
        self.assertLessEqual(res_min["closing_kg"], 1000.0)

    def test_check_grid_parity_parses_utc_and_checks_all_pairs(self) -> None:
        """Malformed UTC bounds fail closed; non-reference grids are checked pairwise."""
        bad_utc = check_grid_parity({
            "60s": {"start_utc": "not-a-timestamp", "end_utc": "also-bad", "tank_totals": {"TK-1": 1.0}},
            "1s": {"start_utc": "not-a-timestamp", "end_utc": "also-bad", "tank_totals": {"TK-1": 1.0}},
        })
        self.assertFalse(bad_utc["ok"])

        t0 = "2026-06-15T11:00:00+00:00"
        t1 = "2026-06-15T11:01:00+00:00"
        # Both g1 and g2 are within 1e-9 of g0, but 1.6e-9 apart from each other.
        pairwise = check_grid_parity({
            "g0": {"start_utc": t0, "end_utc": t1, "tank_totals": {"TK-1": 1.0}},
            "g1": {"start_utc": t0, "end_utc": t1, "tank_totals": {"TK-1": 1.0 + 0.8e-9}},
            "g2": {"start_utc": t0, "end_utc": t1, "tank_totals": {"TK-1": 1.0 - 0.8e-9}},
        })
        self.assertFalse(pairwise["ok"])

    def test_dst_windows_with_crossings_and_block_latch_parity(self) -> None:
        """Full 23h/25h DST windows match expectations; 10-min probes across 02:00 local stay parity-clean."""
        cases = (
            ("2026-03-07", 23.0, "2026-03-08T07:55:00+00:00", "2026-03-08T08:05:00+00:00"),
            ("2026-10-31", 25.0, "2026-11-01T06:55:00+00:00", "2026-11-01T07:05:00+00:00"),
        )
        for local_date, expected_h, probe_start_iso, probe_end_iso in cases:
            start_utc, end_utc, elapsed_h = build_chicago_dst_utc_window(local_date, start_hour_local=6)
            self.assertEqual(elapsed_h, expected_h)
            probe_start = datetime.fromisoformat(probe_start_iso)
            probe_end = datetime.fromisoformat(probe_end_iso)
            self.assertTrue(start_utc <= probe_start < probe_end <= end_utc)
            grids = {}
            for dt in (60, 10, 1):
                st = IntervalControlState(
                    clock_utc=probe_start.isoformat(),
                    tank_masses_kg={"TK-1": 950.0},
                    tank_bounds_kg={"TK-1": (0.0, 1000.0)},
                    control_interval_s=60.0,
                )
                res = st.advance_to(
                    probe_end,
                    step_seconds=float(dt),
                    tank_profiles={"TK-1": {"in0": 10.0, "in_slope": 0.0, "out0": 5.0, "out_slope": 0.0}},
                    controller_fn=lambda s: {"mode": "GUARD" if s["tank_masses_kg"]["TK-1"] >= 900.0 else "REFILL"},
                    rule="block",
                )
                self.assertTrue(res["crossing_events"], f"{local_date}/{dt}s expected crossings")
                grids[f"{dt}s"] = {
                    "start_utc": probe_start.isoformat(),
                    "end_utc": probe_end.isoformat(),
                    "tank_totals": {**res["tank_masses_kg"], **res["cumulative_dispositions"]},
                    "crossing_times_s": [ev["elapsed_s"] for ev in res["crossing_events"]],
                    "decisions": [d["mode"] for d in res["decisions"]],
                }
            parity = check_grid_parity(grids)
            self.assertTrue(parity["ok"], f"{local_date}: {parity['reasons']}")

    def test_round2_exact_sign_no_net_eps_deadband(self) -> None:
        """Exact sign comparisons avoid bound-overshoot crashes, false latches, and mass residuals."""
        # Case 1a: constant tiny positive net rate at MAX under throttle (plus gentle out_slope).
        for out_slope in (0.0, 1e-15):
            r = integrate_linear_ramp_segment(
                opening_kg=1000.0, min_kg=0.0, max_kg=1000.0,
                in0=1000.0 + 5e-10, in_slope=0.0, out0=1000.0, out_slope=out_slope,
                loss0=0.0, loss_slope=0.0, dt_s=60.0, rule="throttle",
            )
            self.assertAlmostEqual(r["closing_kg"], 1000.0, places=9)
            self.assertAlmostEqual(r["mass_residual_kg"], 0.0, places=9)
            self.assertGreater(r["throttled_or_deferred_kg"], 0.0)

        # Case 1b: mirror at MIN under throttle.
        r_min = integrate_linear_ramp_segment(
            opening_kg=0.0, min_kg=0.0, max_kg=1000.0,
            in0=1000.0, in_slope=0.0, out0=1000.0 + 5e-10, out_slope=0.0,
            loss0=0.0, loss_slope=0.0, dt_s=60.0, rule="throttle",
        )
        self.assertAlmostEqual(r_min["closing_kg"], 0.0, places=9)
        self.assertAlmostEqual(r_min["mass_residual_kg"], 0.0, places=9)
        self.assertGreater(r_min["unaccepted_outflow_kg"], 0.0)

        # Case 2: strictly draining at MAX with tiny opposite-sign slope must NOT falsely latch or gain mass.
        for rule in ("block", "throttle"):
            r2 = integrate_linear_ramp_segment(
                opening_kg=1000.0, min_kg=0.0, max_kg=1000.0,
                in0=1000.0 - 5e-10, in_slope=1e-15, out0=1000.0, out_slope=0.0,
                loss0=0.0, loss_slope=0.0, dt_s=60.0, rule=rule,
            )
            self.assertEqual(r2["blocked_kg"], 0.0, rule)
            self.assertEqual(r2["throttled_or_deferred_kg"], 0.0, rule)
            self.assertFalse(r2["crossing_occurred"], rule)
            self.assertLess(r2["closing_kg"], 1000.0, rule)
            self.assertAlmostEqual(r2["mass_residual_kg"], 0.0, places=9, msg=rule)

        # Case 3: zero-headroom tank with tiny negative net rate enters MIN_CLAMP cleanly.
        r3 = integrate_linear_ramp_segment(
            opening_kg=100.0, min_kg=100.0, max_kg=100.0,
            in0=1000.0 - 5e-10, in_slope=0.0, out0=1000.0, out_slope=0.0,
            loss0=0.0, loss_slope=0.0, dt_s=60.0, rule="throttle",
        )
        self.assertAlmostEqual(r3["closing_kg"], 100.0, places=9)
        self.assertAlmostEqual(r3["mass_residual_kg"], 0.0, places=9)
        self.assertGreater(r3["unaccepted_outflow_kg"], 0.0)

    def test_round2_zero_headroom_short_substep_no_oscillation(self) -> None:
        """Zero-headroom tanks apply the same u_leave <= time_eps oscillation guard."""
        r_max = integrate_linear_ramp_segment(
            opening_kg=100.0, min_kg=100.0, max_kg=100.0,
            in0=1.0, in_slope=-10000.0, out0=1.0 - 2e-12, out_slope=0.0,
            loss0=0.0, loss_slope=0.0, dt_s=1e-4, rule="throttle",
        )
        self.assertAlmostEqual(r_max["closing_kg"], 100.0, places=9)
        self.assertAlmostEqual(r_max["mass_residual_kg"], 0.0, places=9)
        self.assertAlmostEqual(r_max["unaccepted_outflow_kg"], 5e-5, places=9)

        r_min = integrate_linear_ramp_segment(
            opening_kg=100.0, min_kg=100.0, max_kg=100.0,
            in0=1.0 - 2e-12, in_slope=10000.0, out0=1.0, out_slope=0.0,
            loss0=0.0, loss_slope=0.0, dt_s=1e-4, rule="throttle",
        )
        self.assertAlmostEqual(r_min["closing_kg"], 100.0, places=9)
        self.assertAlmostEqual(r_min["mass_residual_kg"], 0.0, places=9)
        self.assertAlmostEqual(r_min["throttled_or_deferred_kg"], 5e-5, places=9)

    def test_round3_exact_bound_contact_no_mass_eps_snap(self) -> None:
        """Exact bound contact avoids premature snapping inside mass_eps bands."""
        # 1. Grid parity (60s vs 1s) when opening sits just below max_kg within 1.8e-9 kg.
        t0 = "2026-06-15T11:00:00+00:00"
        t1 = "2026-06-15T11:01:00+00:00"
        op1 = 1000.0 - 1.8e-9
        in1 = 1000.0 + 5e-10
        whole = integrate_linear_ramp_segment(
            opening_kg=op1, min_kg=0.0, max_kg=1000.0,
            in0=in1, in_slope=0.0, out0=1000.0, out_slope=0.0,
            loss0=0.0, loss_slope=0.0, dt_s=60.0, rule="block",
            t_offset_s=0.0, block_expires_at_s=60.0, tank_id="TK-1",
        )
        t_star_f64 = (1000.0 - op1) / (in1 - 1000.0)
        self.assertEqual(whole["crossing_bounds"], ["MAX", "MIN"])
        self.assertAlmostEqual(whole["crossing_times_s"][0], t_star_f64, places=9)
        self.assertAlmostEqual(whole["crossing_times_s"][1], t_star_f64 + 1.0, places=9)
        self.assertAlmostEqual(whole["accepted_kg"], in1 * t_star_f64, places=6)
        self.assertAlmostEqual(whole["accepted_outflow_kg"], 1000.0 * (t_star_f64 + 1.0), places=6)

        m = op1
        latch = None
        acc_in = 0.0
        acc_out = 0.0
        blk = 0.0
        crossings: list[float] = []
        for sec in range(60):
            st = integrate_linear_ramp_segment(
                opening_kg=m, min_kg=0.0, max_kg=1000.0,
                in0=in1, in_slope=0.0, out0=1000.0, out_slope=0.0,
                loss0=0.0, loss_slope=0.0, dt_s=1.0, rule="block",
                active_block=latch, t_offset_s=float(sec), block_expires_at_s=60.0, tank_id="TK-1",
            )
            m = st["closing_kg"]
            latch = st["active_block"]
            acc_in += st["accepted_kg"]
            acc_out += st["accepted_outflow_kg"]
            blk += st["blocked_kg"]
            crossings.extend(st["crossing_times_s"])
        parity = check_grid_parity({
            "60s": {
                "start_utc": t0, "end_utc": t1,
                "tank_totals": {
                    "closing_kg": whole["closing_kg"],
                    "accepted_kg": whole["accepted_kg"],
                    "accepted_outflow_kg": whole["accepted_outflow_kg"],
                    "blocked_kg": whole["blocked_kg"],
                },
                "crossing_times_s": whole["crossing_times_s"],
                "decisions": ["block"],
            },
            "1s": {
                "start_utc": t0, "end_utc": t1,
                "tank_totals": {
                    "closing_kg": m,
                    "accepted_kg": acc_in,
                    "accepted_outflow_kg": acc_out,
                    "blocked_kg": blk,
                },
                "crossing_times_s": crossings,
                "decisions": ["block"],
            },
        })
        self.assertTrue(parity["ok"], parity["reasons"])

        # 2. No false crossing or MAX_BLOCK latch when mass stays strictly below max_kg.
        snap = constant_rate_parity_snapshot(
            1000.0 - 5e-10, 0.0, 1000.0, 1000.0 + 1e-12, 1000.0, 0.0, 60.0, "block"
        )
        j14, j13, eq02 = snap["j14"], snap["j13"], snap["eq02"]
        self.assertFalse(j14["crossing_occurred"])
        self.assertEqual(j14["blocked_kg"], 0.0)
        self.assertIsNone(j14["active_block"])
        self.assertEqual(j14["crossing_occurred"], j13["crossing_occurred"])
        self.assertAlmostEqual(j14["closing_kg"], eq02.closing_mass_kg, places=9)

        # 3. Large-tank mass conservation (1e9 - 5e-4 is strictly inside [0, 1e9]).
        large = integrate_linear_ramp_segment(
            opening_kg=1e9 - 5e-4, min_kg=0.0, max_kg=1e9,
            in0=1.0, in_slope=0.0, out0=0.0, out_slope=0.0,
            loss0=0.0, loss_slope=0.0, dt_s=1.0, rule="throttle",
        )
        expected_large_dt = 1e9 - (1e9 - 5e-4)
        self.assertTrue(large["crossing_occurred"])
        self.assertAlmostEqual(large["crossing_times_s"][0], expected_large_dt, places=12)
        self.assertAlmostEqual(large["crossing_times_s"][0], 5e-4, places=6)
        self.assertAlmostEqual(large["closing_kg"], 1e9, places=9)
        self.assertLess(abs(large["mass_residual_kg"]), 1e-6)
        self.assertAlmostEqual(large["accepted_kg"], expected_large_dt, places=12)
        self.assertAlmostEqual(large["throttled_or_deferred_kg"], 1.0 - expected_large_dt, places=12)

        # 4. MAX_BLOCK starting strictly inside (lo, lo + 1e-12 * hi) drains to lo and records MIN crossing.
        max_latch = BlockLatch(bound="MAX", rule="block", latched_at_s=0.0, expires_at_s=10.0, tank_id="TK-1")
        draining = integrate_linear_ramp_segment(
            opening_kg=5e-10, min_kg=0.0, max_kg=1000.0,
            in0=2.0, in_slope=0.0, out0=1e-9, out_slope=0.0,
            loss0=0.0, loss_slope=0.0, dt_s=10.0, rule="block",
            active_block=max_latch, t_offset_s=0.0, block_expires_at_s=10.0, tank_id="TK-1",
        )
        self.assertEqual(draining["crossing_bounds"], ["MIN"])
        self.assertAlmostEqual(draining["crossing_times_s"][0], 0.5, places=9)
        self.assertAlmostEqual(draining["closing_kg"], 0.0, places=9)
        self.assertAlmostEqual(draining["accepted_outflow_kg"], 5e-10, places=15)

        # Symmetric MIN_BLOCK starting strictly inside (hi - 1e-12 * hi, hi) refills to hi and records MAX crossing.
        min_latch = BlockLatch(bound="MIN", rule="block", latched_at_s=0.0, expires_at_s=10.0, tank_id="TK-1")
        filling = integrate_linear_ramp_segment(
            opening_kg=1000.0 - 5e-10, min_kg=0.0, max_kg=1000.0,
            in0=1e-9, in_slope=0.0, out0=2.0, out_slope=0.0,
            loss0=0.0, loss_slope=0.0, dt_s=10.0, rule="block",
            active_block=min_latch, t_offset_s=0.0, block_expires_at_s=10.0, tank_id="TK-1",
        )
        expected_fill_dt = (1000.0 - (1000.0 - 5e-10)) / 1e-9
        self.assertEqual(filling["crossing_bounds"], ["MAX"])
        self.assertAlmostEqual(filling["crossing_times_s"][0], expected_fill_dt, places=12)
        self.assertAlmostEqual(filling["closing_kg"], 1000.0, places=9)
        self.assertAlmostEqual(filling["accepted_kg"], 1e-9 * expected_fill_dt, places=15)


if __name__ == "__main__":
    unittest.main()
