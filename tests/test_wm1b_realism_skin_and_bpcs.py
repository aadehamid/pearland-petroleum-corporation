#!/usr/bin/env python3
"""WM-1b tests for L3-L4 realism skin, valve stiction, velocity PID/override, E1, E5, and PO-13/A7 invariants."""
from __future__ import annotations

import copy
import math
import unittest
from datetime import datetime, timedelta, timezone
from fractions import Fraction

from hypothesis import given, settings, strategies as st

from evaluations.v2_boundary_audit import load_hidden_realism_priors_v2
from generators.realism_skin import (
    QUALITY_BAD,
    QUALITY_GOOD,
    QUALITY_UNCERTAIN,
    ChoudhuryValveStiction,
    FirstOrderActuator,
    LowDPOverrideSelector,
    TagSensorModel,
    TagSensorPriors,
    VelocityPIDController,
    evaluate_harris_and_oscillation,
    simulate_plant_control_loops_e5,
    simulate_plant_raw_mass_imbalance_e1,
    verify_elemental_stoichiometry,
)
from generators.world_kernel import RefineryWorldKernel, TankState, WorldState
from ot.v2_tag_contract import load_observable_ot_tags_v2


def _make_sample_world(seed: int = 2026112901) -> RefineryWorldKernel:
    state = WorldState(
        world_version="v1.0.0",
        branch_id="wm1b-test",
        root_seed=seed,
        current_time_utc=datetime(2026, 6, 15, 6, 0, tzinfo=timezone.utc),
        tanks={
            "TK-301": TankState(
                tank_id="TK-301",
                min_bbl=15000.0,
                max_bbl=200000.0,
                sg_60_60=0.840,
                mass_kg=100000.0 * 133.417915,
                inflow_kg_s=45.0,
                outflow_kg_s=42.0,
            ),
        },
    )
    return RefineryWorldKernel(state)


class TestWM1bRealismSkinAndBPCS(unittest.TestCase):
    def test_po13_a2_skin_leaves_canonical_world_bit_identical_and_catches_mutant(self):
        v2 = load_observable_ot_tags_v2()
        priors = load_hidden_realism_priors_v2()
        priors_by_id = {p["tag_id"]: p for p in priors["tag_priors"]}
        v2_by_id = {t["tag_id"]: t for t in v2["tags"]}

        k_off = _make_sample_world(2026112901)
        k_on = _make_sample_world(2026112901)

        # Build sensor models for two active tags
        sensors = {}
        for tid in ("REFA.TK301.LI_301.PV", "REFA.FCC.TI_4002.PV"):
            t = v2_by_id[tid]
            p = priors_by_id[tid]
            sensors[tid] = TagSensorModel(
                TagSensorPriors(
                    tag_id=tid,
                    eu_min=float(t["eu_range"][0]),
                    eu_max=float(t["eu_range"][1]),
                    sample_seconds=int(t["sample_seconds"]),
                    white_noise_pct_span=float(p["white_noise_pct_span"]),
                    static_bias_pct_span=float(p["static_bias_pct_span"]),
                    drift_pct_span_per_day=float(p["drift_pct_span_per_day"]),
                    recal_interval_days=int(p["recal_interval_days"]),
                    thermowell_tau_seconds=float(p["thermowell_tau_seconds"]),
                    analyzer_dead_time_seconds=int(p["analyzer_dead_time_seconds"]),
                    sample_hold_seconds=int(p["sample_hold_seconds"]),
                    frozen_fault_rate_per_year=float(p["frozen_fault_rate_per_year"]),
                    bad_fault_rate_per_year=float(p["bad_fault_rate_per_year"]),
                    spike_fault_rate_per_year=float(p["spike_fault_rate_per_year"]),
                ),
                root_seed=2026112901,
            )

        t0 = k_off.state.current_time_utc
        for minute in range(1, 31):
            target = t0 + timedelta(minutes=minute)
            k_off.advance_to(target)
            k_on.advance_to(target)
            # Skin reads canonical truth only and never writes WorldState
            s_tk = sensors["REFA.TK301.LI_301.PV"].step(k_on.state.tanks["TK-301"].volume_bbl)
            s_rot = sensors["REFA.FCC.TI_4002.PV"].step(525.0)
            self.assertIn(s_tk.quality_code, (QUALITY_GOOD, QUALITY_UNCERTAIN, QUALITY_BAD))
            self.assertIn(s_rot.quality_code, (QUALITY_GOOD, QUALITY_UNCERTAIN, QUALITY_BAD))

        self.assertEqual(k_off.state.digest(), k_on.state.digest())
        self.assertEqual(k_off.checkpoint()["checkpoint_digest"], k_on.checkpoint()["checkpoint_digest"])

        # PO-13 mutant test: a rogue skin mutating canonical state MUST break digest parity
        k_mutant = copy.deepcopy(k_on)
        k_mutant.state.tanks["TK-301"].mass_kg += 1e-3
        self.assertNotEqual(k_off.state.digest(), k_mutant.state.digest())
        self.assertNotEqual(k_off.checkpoint()["checkpoint_digest"], k_mutant.checkpoint()["checkpoint_digest"])

    @settings(derandomize=True, max_examples=200, deadline=None)
    @given(
        truth=st.floats(min_value=10.0, max_value=500.0, allow_nan=False, allow_infinity=False),
        seed=st.integers(min_value=1, max_value=100000),
    )
    def test_po13_b2_null_skin_equals_truth_within_1e_12_and_faults_set_non_good_quality(self, truth: float, seed: int):
        null_model = TagSensorModel(
            TagSensorPriors(tag_id="REFA.TEST.NULL.PV", eu_min=0.0, eu_max=600.0),
            root_seed=seed,
        )
        sample = null_model.step(truth)
        self.assertAlmostEqual(sample.measured_value, truth, delta=1e-12 * max(1.0, abs(truth)))
        self.assertEqual(sample.quality_code, QUALITY_GOOD)

    def test_po13_frozen_and_bad_faults_carry_non_good_quality(self):
        # High fault rates to deterministically trigger both BAD and FROZEN states
        m_bad = TagSensorModel(
            TagSensorPriors(tag_id="REFA.TEST.BAD.PV", eu_min=0.0, eu_max=100.0, bad_fault_rate_per_year=500000.0),
            root_seed=42,
        )
        m_frz = TagSensorModel(
            TagSensorPriors(tag_id="REFA.TEST.FRZ.PV", eu_min=0.0, eu_max=100.0, frozen_fault_rate_per_year=500000.0),
            root_seed=42,
        )
        bad_samples = [m_bad.step(50.0 + i) for i in range(20)]
        frz_samples = [m_frz.step(50.0 + i) for i in range(20)]
        self.assertTrue(any(s.fault_mode == "BAD_SIGNAL" and s.quality_code == QUALITY_BAD for s in bad_samples))
        self.assertTrue(any(s.fault_mode == "FROZEN" and s.quality_code == QUALITY_UNCERTAIN for s in frz_samples))
        for s in bad_samples + frz_samples:
            if s.fault_mode in ("BAD_SIGNAL", "FROZEN"):
                self.assertNotEqual(s.quality_code, QUALITY_GOOD)

    def test_c1_thermowell_lag_and_analyzer_dead_time_exact(self):
        # Thermowell lag: step from 0 to 100 at sample 1, tau = 120s, dt = 60s
        tau = 120.0
        dt = 60
        lag_sensor = TagSensorModel(
            TagSensorPriors(tag_id="REFA.TEST.LAG.PV", eu_min=0.0, eu_max=200.0, sample_seconds=dt, thermowell_tau_seconds=tau),
            root_seed=1,
        )
        s0 = lag_sensor.step(0.0)
        self.assertEqual(s0.measured_value, 0.0)
        for k in range(1, 20):
            sk = lag_sensor.step(100.0)
            expected = 100.0 * (1.0 - math.exp(-(k * dt) / tau))
            self.assertLessEqual(abs(sk.measured_value - expected), 1e-9 * 100.0)

        # Exact whole-sample dead time (1800s / 60s = 30 samples)
        dead_sensor = TagSensorModel(
            TagSensorPriors(tag_id="REFA.TEST.DEAD.PV", eu_min=0.0, eu_max=100.0, sample_seconds=60, analyzer_dead_time_seconds=300),
            root_seed=1,
        )
        seq = [10.0, 10.0, 10.0, 25.0, 30.0, 35.0, 40.0, 45.0, 50.0, 55.0]
        outs = [dead_sensor.step(v).measured_value for v in seq]
        # Dead time = 5 samples: first 5 outputs are initial value 10.0, then exact shifted seq[:-5]
        expected_dead = [10.0] * 5 + seq[:-5]
        self.assertEqual(outs, expected_dead)

    def test_c2_valve_stiction_zero_exact_and_24_sample_hand_computed_fixture(self):
        # S = J = 0 -> exact identity
        v0 = ChoudhuryValveStiction(s_pct=0.0, j_pct=0.0, initial_position=50.0)
        for cmd in (50.0, 52.3, 47.1, 61.8, 0.0, 100.0, 33.3):
            self.assertEqual(v0.step(cmd), cmd)

        # S = 5.0, J = 2.0 (deadband offset d = (S - J)/2 = 1.5)
        # Hand-computed 24-sample triangular ramp fixture starting stuck at 50.0:
        cmds = [
            50.0, 51.0, 52.0, 53.0, 54.0,  # accum < 5 -> stays at 50.0
            55.0,                           # accum = 5.0 >= S -> unstucks, x = 55.0 - 1.5 = 53.5
            56.0, 57.0, 58.0, 59.0, 60.0,   # moving up -> x = u - 1.5 -> 54.5..58.5
            59.0,                           # reversal -> re-sticks at u_stuck = 60.0, x stays 58.5
            58.0, 57.0, 56.0,               # accum = -2,-3,-4 (|accum| < 5) -> stays 58.5
            55.0,                           # accum = -5.0 >= S -> unstucks down, x = 55.0 + 1.5 = 56.5
            54.0, 53.0, 52.0, 51.0, 50.0,   # moving down -> x = u + 1.5 -> 55.5..51.5
            51.0, 52.0, 53.0,               # reversal -> re-sticks at u_stuck = 50.0, stays 51.5
        ]
        expected = [
            50.0, 50.0, 50.0, 50.0, 50.0,
            53.5,
            54.5, 55.5, 56.5, 57.5, 58.5,
            58.5,
            58.5, 58.5, 58.5,
            56.5,
            55.5, 54.5, 53.5, 52.5, 51.5,
            51.5, 51.5, 51.5,
        ]
        v = ChoudhuryValveStiction(s_pct=5.0, j_pct=2.0, initial_position=50.0)
        got = [v.step(u) for u in cmds]
        self.assertEqual(got, expected)

        # Actuator fail-safe trip moves toward fail_position_pct within rate limit
        act = FirstOrderActuator(tau_seconds=0.0, rate_limit_pct_per_s=2.0, fail_position_pct=0.0, initial_position=50.0)
        pos1 = act.step(target_pct=80.0, dt_seconds=10.0, tripped=True)
        self.assertEqual(pos1, 30.0)

    def test_c3_velocity_pid_reference_parity_bumpless_transfer_and_override(self):
        dt = 60.0
        kc, tau_i, tau_d = 1.5, 300.0, 15.0
        pid = VelocityPIDController(kc=kc, tau_i_seconds=tau_i, tau_d_seconds=tau_d, dt_seconds=dt, initial_output=40.0)

        # Independent reference FOPDT simulation
        y_pid, y_ref = 50.0, 50.0
        u_ref = 40.0
        e_prev = 0.0
        pv_prev = 50.0
        pv_prev2 = 50.0
        alpha = 1.0 - math.exp(-dt / 240.0)

        for k in range(60):
            sp = 50.0 if k < 10 else 60.0
            u_got = pid.step(y_pid, sp)

            e = sp - y_ref
            if k == 0:
                e_prev, pv_prev, pv_prev2 = e, y_ref, y_ref
            du_ref = kc * ((e - e_prev) + (dt / tau_i) * e - (tau_d / dt) * (y_ref - 2.0 * pv_prev + pv_prev2))
            u_ref = max(0.0, min(100.0, u_ref + du_ref))
            e_prev, pv_prev2, pv_prev = e, pv_prev, y_ref

            self.assertLessEqual(abs(u_got - u_ref), 1e-6 * 100.0)
            self.assertGreaterEqual(u_got, 0.0)
            self.assertLessEqual(u_got, 100.0)

            y_pid = y_pid + alpha * (u_got - y_pid)
            y_ref = y_ref + alpha * (u_ref - y_ref)

        # Bumpless MANUAL -> AUTO transfer moves output <= 1e-9 of span when e == 0
        pid2 = VelocityPIDController(kc=2.0, tau_i_seconds=120.0, tau_d_seconds=10.0, dt_seconds=60.0, initial_output=35.0, mode="MANUAL")
        u_man = pid2.step(pv=525.0, sp=525.0, manual_output=42.5)
        self.assertEqual(u_man, 42.5)
        pid2.set_mode("AUTO", current_pv=525.0, current_sp=525.0)
        u_auto = pid2.step(pv=525.0, sp=525.0)
        self.assertLessEqual(abs(u_auto - 42.5), 1e-9 * 100.0)

        # Low-dP override selector wins when dP drops below minimum without windup
        rot_ctl = VelocityPIDController(kc=1.0, tau_i_seconds=200.0, tau_d_seconds=0.0, dt_seconds=60.0, initial_output=60.0)
        dp_ctl = VelocityPIDController(kc=-5.0, tau_i_seconds=60.0, tau_d_seconds=0.0, dt_seconds=60.0, initial_output=60.0)
        sel = LowDPOverrideSelector(rot_ctl, dp_ctl)
        # ROT below SP wants more valve (u_prim rises), but dP=2.0 < 3.0 wants valve closed (u_ovrd falls)
        u_sel, active = sel.step(primary_pv=520.0, primary_sp=525.0, dp_pv=2.0, dp_min_sp=3.0)
        self.assertEqual(active, "LOW_DP_OVERRIDE")
        self.assertEqual(rot_ctl.u, u_sel)
        self.assertEqual(dp_ctl.u, u_sel)

    def test_a7_exact_rational_elemental_stoichiometry_and_mutant(self):
        # Regenerator combustion: 2 C + O2 -> 2 CO; C + O2 -> CO2; 2 CO + O2 -> 2 CO2; 2 H2 + O2 -> 2 H2O
        # Species order: [C, H2, O2, CO, CO2, H2O]
        # Elements rows: [C, H, O]
        E = [
            [1, 0, 0, 1, 1, 0],  # C
            [0, 2, 0, 0, 0, 2],  # H
            [0, 0, 2, 1, 2, 1],  # O
        ]
        nu = [
            [-2, -1, 0, 0],   # C
            [0, 0, 0, -2],    # H2
            [-1, -1, -1, -1], # O2
            [2, 0, -2, 0],    # CO
            [0, 1, 2, 0],     # CO2
            [0, 0, 0, 2],     # H2O
        ]
        res = verify_elemental_stoichiometry(E, nu)
        self.assertTrue(res["exact_rational"])
        self.assertTrue(res["passed"])

        # Mutant violating carbon conservation MUST fail
        nu_bad = copy.deepcopy(nu)
        nu_bad[3][0] = 3  # 2 C + O2 -> 3 CO (impossible)
        self.assertFalse(verify_elemental_stoichiometry(E, nu_bad)["passed"])

    def test_e1_raw_plant_mass_imbalance_across_5_pre_registered_seeds(self):
        priors = load_hidden_realism_priors_v2()
        res = simulate_plant_raw_mass_imbalance_e1(
            priors["plant_meter_balance_priors"],
            seeds=priors["validation_seeds"],
            days=30,
        )
        self.assertTrue(res["passed"], f"E1 failed: {res}")
        self.assertGreaterEqual(res["median_daily_imbalance_pct"], 1.0)
        self.assertLessEqual(res["median_daily_imbalance_pct"], 3.0)
        self.assertLessEqual(res["p95_daily_imbalance_pct"], 5.0)
        self.assertLessEqual(res["max_truth_relative_residual"], 1e-9)

    def test_e5_harris_and_oscillation_loop_health_detection_across_all_10_loops(self):
        priors = load_hidden_realism_priors_v2()
        res = simulate_plant_control_loops_e5(
            priors["control_loops"],
            root_seed=priors["validation_seeds"][0],
            n_samples=1440,
        )
        self.assertTrue(res["passed"], f"E5 failed: {res}")
        self.assertGreaterEqual(res["hidden_poor_recall"], 0.80)
        self.assertLessEqual(res["hidden_healthy_false_positive_rate"], 0.10)
        self.assertGreaterEqual(res["manual_pct"], 5.0)
        self.assertLessEqual(res["manual_pct"], 15.0)
        self.assertGreaterEqual(res["poor_or_oscillating_pct"], 20.0)
        self.assertLessEqual(res["poor_or_oscillating_pct"], 40.0)


if __name__ == "__main__":
    unittest.main()
