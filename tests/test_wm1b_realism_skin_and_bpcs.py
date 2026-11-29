#!/usr/bin/env python3
"""WM-1b tests for L3-L4 realism skin, valve stiction, velocity PID/override, E1, E5, and PO-13/A1/A7 invariants."""
from __future__ import annotations

import copy
import hashlib
import json
import math
import unittest
from collections import deque
from datetime import datetime, timedelta, timezone
from fractions import Fraction

import yaml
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
    simulate_plant_control_loops_e5,
    simulate_plant_raw_mass_imbalance_e1,
    verify_elemental_stoichiometry,
)
from generators.world_kernel import (
    RefineryWorldKernel,
    TankState,
    WorldEvent,
    WorldState,
    evaluate_refinery_plant_snapshot,
)
from ot.v2_tag_contract import DESIGN_BASIS_PATH, load_observable_ot_tags_v2


def _make_sample_world(seed: int = 2026112901) -> RefineryWorldKernel:
    t0 = datetime(2026, 6, 15, 6, 0, tzinfo=timezone.utc)
    state = WorldState(
        world_version="v1.0.0",
        branch_id="wm1b-test",
        root_seed=seed,
        current_time_utc=t0,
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
            "TK-201": TankState(
                tank_id="TK-201",
                min_bbl=12000.0,
                max_bbl=150000.0,
                sg_60_60=0.910,
                mass_kg=80000.0 * 144.536075,
                inflow_kg_s=30.0,
                outflow_kg_s=28.0,
            ),
        },
    )
    kernel = RefineryWorldKernel(state)
    kernel.schedule_event(
        WorldEvent(
            event_id="EVT-WM1B-01",
            effective_at_utc=t0 + timedelta(minutes=15),
            event_type="HCU_FEED_SETPOINT",
            payload={"requested_feed_bbl_per_day": 34000.0},
        )
    )
    return kernel


def _canonical_kpi_digest(snap: dict) -> str:
    return hashlib.sha256(json.dumps(snap, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _snapshot_from_kernel(db: dict, kernel: RefineryWorldKernel) -> dict:
    """Derive a coupled plant KPI snapshot strictly from the live canonical WorldState."""
    slate = db["crude_slate"]
    nom_bbl = float(slate["nominal_charge_bbl_per_day"])
    min_bbl = float(slate["min_charge_bbl_per_day"])
    max_bbl = float(slate["max_charge_bbl_per_day"])
    blend = dict(slate["design_blend_vol_frac"])
    tk301_vol = float(kernel.state.tanks["TK-301"].volume_bbl)
    # Scale plant charge linearly by TK-301 live volume ratio around 120 kbbl reference
    live_bbl = max(min_bbl, min(max_bbl, nom_bbl * (tk301_vol / 120000.0)))
    crude_feeds = {aid: live_bbl * float(frac) for aid, frac in blend.items()}
    return evaluate_refinery_plant_snapshot(
        db,
        crude_feeds_bbl_per_day=crude_feeds,
        hcu_compressor_circ_fraction=float(kernel.state.hcu_compressor_circ_fraction),
        smr_h2_t_per_day=float(kernel.state.smr_h2_t_per_day),
    )


class _MutantSkinWrapper:
    """PO-13 mutant: intentionally mutates canonical kernel state when reading."""

    def __init__(self, inner: TagSensorModel) -> None:
        self.inner = inner

    def step(self, kernel: RefineryWorldKernel, tank_id: str):
        kernel.state.tanks[tank_id].mass_kg += 50.0  # forbidden canonical mutation
        return self.inner.step(kernel.state.tanks[tank_id].volume_bbl)


class TestWM1bRealismSkinAndBPCS(unittest.TestCase):
    def test_po13_a1_a2_skin_leaves_canonical_world_events_and_kpis_bit_identical(self):
        v2 = load_observable_ot_tags_v2()
        priors = load_hidden_realism_priors_v2()
        db = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))
        priors_by_id = {p["tag_id"]: p for p in priors["tag_priors"]}
        v2_by_id = {t["tag_id"]: t for t in v2["tags"]}

        k_off = _make_sample_world(2026112901)
        k_on = _make_sample_world(2026112901)
        k_mut = _make_sample_world(2026112901)

        sensors = {}
        for tid in ("REFA.TK301.LI_301.PV", "REFA.TK201.LI_201.PV", "REFA.FCC.TI_4002.PV", "REFA.CDU.FI_1001.PV"):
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
        mutant_skin = _MutantSkinWrapper(copy.deepcopy(sensors["REFA.TK301.LI_301.PV"]))

        t0 = k_off.state.current_time_utc
        for minute in range(1, 46):
            target = t0 + timedelta(minutes=minute)
            ev_off = k_off.advance_to(target)
            ev_on = k_on.advance_to(target)
            k_mut.advance_to(target)
            self.assertEqual(ev_off, ev_on)

            # Read-only skin step
            s1 = sensors["REFA.TK301.LI_301.PV"].step(k_on.state.tanks["TK-301"].volume_bbl)
            s2 = sensors["REFA.TK201.LI_201.PV"].step(k_on.state.tanks["TK-201"].volume_bbl)
            s3 = sensors["REFA.FCC.TI_4002.PV"].step(525.0)
            s4 = sensors["REFA.CDU.FI_1001.PV"].step(7500.0)
            for s in (s1, s2, s3, s4):
                self.assertIn(s.quality_code, (QUALITY_GOOD, QUALITY_UNCERTAIN, QUALITY_BAD))

            # Mutant skin writes canonical state
            mutant_skin.step(k_mut, "TK-301")

        # Verify A2 bit-identical state, event log, checkpoint, and live-state KPI snapshot digests
        snap_off = _snapshot_from_kernel(db, k_off)
        snap_on = _snapshot_from_kernel(db, k_on)
        snap_mut = _snapshot_from_kernel(db, k_mut)
        self.assertEqual(k_off.state.digest(), k_on.state.digest())
        self.assertEqual(k_off.state.applied_events, k_on.state.applied_events)
        self.assertEqual(k_off.checkpoint()["checkpoint_digest"], k_on.checkpoint()["checkpoint_digest"])
        self.assertEqual(_canonical_kpi_digest(snap_off), _canonical_kpi_digest(snap_on))

        # Verify A1 kernel mass & sulfur residual <= 1e-9 on the live-state snapshot with skin active
        self.assertLessEqual(snap_on["plant_balance"]["mass_relative_residual"], 1e-9)
        self.assertLessEqual(snap_on["plant_balance"]["sulfur_relative_residual"], 1e-9)

        # Mutant skin MUST break state, checkpoint, AND live-state KPI digest parity
        self.assertNotEqual(k_off.state.digest(), k_mut.state.digest())
        self.assertNotEqual(k_off.checkpoint()["checkpoint_digest"], k_mut.checkpoint()["checkpoint_digest"])
        self.assertNotEqual(_canonical_kpi_digest(snap_off), _canonical_kpi_digest(snap_mut))

    @settings(derandomize=True, max_examples=200, deadline=None)
    @given(
        truth=st.floats(min_value=10.0, max_value=500.0, allow_nan=False, allow_infinity=False),
        seed=st.integers(min_value=1, max_value=100000),
    )
    def test_po13_b2_null_skin_equals_truth_within_1e_12(self, truth: float, seed: int):
        null_model = TagSensorModel(
            TagSensorPriors(tag_id="REFA.TEST.NULL.PV", eu_min=0.0, eu_max=600.0),
            root_seed=seed,
        )
        sample = null_model.step(truth)
        self.assertAlmostEqual(sample.measured_value, truth, delta=1e-12 * max(1.0, abs(truth)))
        self.assertEqual(sample.quality_code, QUALITY_GOOD)

    def test_po13_fault_quality_codes_out_of_range_spike_and_noise_fault_independence(self):
        # High fault rates deterministically trigger BAD, FROZEN, and out-of-range SPIKE
        m_bad_no_noise = TagSensorModel(
            TagSensorPriors(tag_id="REFA.TEST.BAD.PV", eu_min=0.0, eu_max=100.0, white_noise_pct_span=0.0, bad_fault_rate_per_year=500000.0),
            root_seed=42,
        )
        m_bad_with_noise = TagSensorModel(
            TagSensorPriors(tag_id="REFA.TEST.BAD.PV", eu_min=0.0, eu_max=100.0, white_noise_pct_span=1.0, bad_fault_rate_per_year=500000.0),
            root_seed=42,
        )
        b0 = [m_bad_no_noise.step(50.0) for _ in range(25)]
        b1 = [m_bad_with_noise.step(50.0) for _ in range(25)]
        # Noise toggle MUST NOT shift fault timing (separate RNG stream)
        self.assertEqual([s.fault_mode for s in b0], [s.fault_mode for s in b1])
        self.assertTrue(any(s.fault_mode == "BAD_SIGNAL" and s.quality_code == QUALITY_BAD for s in b0))

        m_frz = TagSensorModel(
            TagSensorPriors(tag_id="REFA.TEST.FRZ.PV", eu_min=0.0, eu_max=100.0, frozen_fault_rate_per_year=500000.0),
            root_seed=42,
        )
        frz = [m_frz.step(50.0 + i) for i in range(20)]
        self.assertTrue(any(s.fault_mode == "FROZEN" and s.quality_code == QUALITY_UNCERTAIN for s in frz))

        # Spikes near eu_max clamp inside [eu_min, eu_max] and never carry QUALITY_GOOD when clipped
        m_spk = TagSensorModel(
            TagSensorPriors(tag_id="REFA.TEST.SPK.PV", eu_min=0.0, eu_max=100.0, spike_fault_rate_per_year=500000.0),
            root_seed=7,
        )
        spks = [m_spk.step(98.0) for _ in range(30)]
        clamped_spikes = 0
        for s in spks:
            self.assertGreaterEqual(s.measured_value, 0.0)
            self.assertLessEqual(s.measured_value, 100.0)
            if s.fault_mode == "SPIKE" and s.measured_value == 100.0:
                clamped_spikes += 1
                self.assertEqual(s.quality_code, QUALITY_UNCERTAIN)
        self.assertGreaterEqual(clamped_spikes, 1, "Expected at least one clipped spike to exercise clamping path")

        # Ordinary samples that exceed EU bounds due to bias+noise also clamp and carry QUALITY_UNCERTAIN
        m_sat = TagSensorModel(
            TagSensorPriors(
                tag_id="REFA.TEST.SAT.PV",
                eu_min=0.0,
                eu_max=100.0,
                white_noise_pct_span=1.0,
                static_bias_pct_span=0.5,
            ),
            root_seed=11,
        )
        sat_samples = [m_sat.step(99.8) for _ in range(200)]
        clipped_ordinary = 0
        for s in sat_samples:
            self.assertGreaterEqual(s.measured_value, 0.0)
            self.assertLessEqual(s.measured_value, 100.0)
            if s.measured_value == 100.0:
                clipped_ordinary += 1
                self.assertEqual(s.quality_code, QUALITY_UNCERTAIN)
        self.assertGreaterEqual(clipped_ordinary, 10)

        # Non-multiple dead time raises ValueError instead of silently truncating
        with self.assertRaises(ValueError):
            TagSensorPriors(tag_id="REFA.TEST.BADDT.PV", eu_min=0.0, eu_max=100.0, sample_seconds=60, analyzer_dead_time_seconds=30)

    @settings(derandomize=True, max_examples=200, deadline=None)
    @given(
        truth=st.floats(min_value=0.0, max_value=100.0, allow_nan=False, allow_infinity=False),
        seed=st.integers(min_value=1, max_value=100000),
        noise_pct=st.floats(min_value=0.0, max_value=2.0, allow_nan=False, allow_infinity=False),
        bias_pct=st.floats(min_value=-2.0, max_value=2.0, allow_nan=False, allow_infinity=False),
    )
    def test_po13_hypothesis_bounds_and_fault_quality_invariants(
        self, truth: float, seed: int, noise_pct: float, bias_pct: float
    ):
        model = TagSensorModel(
            TagSensorPriors(
                tag_id="REFA.TEST.HYP.PV",
                eu_min=0.0,
                eu_max=100.0,
                white_noise_pct_span=noise_pct,
                static_bias_pct_span=bias_pct,
                bad_fault_rate_per_year=200000.0,
                frozen_fault_rate_per_year=200000.0,
                spike_fault_rate_per_year=200000.0,
            ),
            root_seed=seed,
        )
        prev_frozen: float | None = None
        for step_idx in range(6):
            s = model.step(truth + 0.1 * step_idx if truth <= 99.0 else truth - 0.1 * step_idx)
            self.assertGreaterEqual(s.measured_value, 0.0)
            self.assertLessEqual(s.measured_value, 100.0)
            if s.fault_mode == "BAD_SIGNAL":
                self.assertEqual(s.quality_code, QUALITY_BAD)
                prev_frozen = None
            elif s.fault_mode == "FROZEN":
                self.assertEqual(s.quality_code, QUALITY_UNCERTAIN)
                if prev_frozen is not None:
                    self.assertEqual(s.measured_value, prev_frozen)
                prev_frozen = s.measured_value
            else:
                prev_frozen = None
                if s.measured_value in (0.0, 100.0) and s.fault_mode == "SPIKE":
                    self.assertEqual(s.quality_code, QUALITY_UNCERTAIN)

    def test_c1_thermowell_lag_and_analyzer_dead_time_exact(self):
        tau = 120.0
        dt = 60
        lag_sensor = TagSensorModel(
            TagSensorPriors(tag_id="REFA.TEST.LAG.PV", eu_min=0.0, eu_max=200.0, sample_seconds=dt, thermowell_tau_seconds=tau),
            root_seed=1,
        )
        self.assertEqual(lag_sensor.step(0.0).measured_value, 0.0)
        for k in range(1, 20):
            sk = lag_sensor.step(100.0)
            expected = 100.0 * (1.0 - math.exp(-(k * dt) / tau))
            self.assertLessEqual(abs(sk.measured_value - expected), 1e-9 * 100.0)

        # Exact whole-sample dead time (300 s / 60 s = 5 samples)
        dead_sensor = TagSensorModel(
            TagSensorPriors(tag_id="REFA.TEST.DEAD.PV", eu_min=0.0, eu_max=100.0, sample_seconds=60, analyzer_dead_time_seconds=300),
            root_seed=1,
        )
        seq = [10.0, 10.0, 10.0, 25.0, 30.0, 35.0, 40.0, 45.0, 50.0, 55.0]
        outs = [dead_sensor.step(v).measured_value for v in seq]
        self.assertEqual(outs, [10.0] * 5 + seq[:-5])

    def test_c2_valve_stiction_zero_reversal_and_stop_then_continue_fixture(self):
        v0 = ChoudhuryValveStiction(s_pct=0.0, j_pct=0.0, initial_position=50.0)
        for cmd in (50.0, 52.3, 47.1, 61.8, 0.0, 100.0, 33.3):
            self.assertEqual(v0.step(cmd), cmd)

        # S = 5.0, J = 2.0 (d_band = (S - J)/2 = 1.5).
        # Hand-computed 26-sample fixture testing BOTH reversal (requires S=5.0) AND mid-stroke stop-then-continue (requires J=2.0):
        cmds = [
            50.0, 51.0, 52.0, 53.0, 54.0,   # initial breakaway < 5.0 -> stays 50.0
            55.0,                            # accum = 5.0 >= S -> slips to 53.5
            56.0, 57.0, 58.0,                # moving up -> 54.5, 55.5, 56.5
            58.0,                            # mid-stroke stop (du == 0) -> sticks at u_stuck = 58.0, stays 56.5
            59.0,                            # same-direction resume accum = 1.0 < J=2.0 -> stays 56.5
            60.0,                            # same-direction resume accum = 2.0 >= J=2.0 -> unstucks to 58.5!
            59.0,                            # reversal -> sticks at u_stuck = 60.0, stays 58.5
            58.0, 57.0, 56.0,                # accum = -2,-3,-4 (|accum| < S=5.0) -> stays 58.5
            55.0,                            # accum = -5.0 >= S=5.0 -> slips down to 56.5
            54.0, 53.0, 52.0, 51.0, 50.0,    # moving down -> 55.5..51.5
            51.0, 52.0, 53.0, 54.0,          # reversal -> sticks at u_stuck = 50.0, stays 51.5
        ]
        expected = [
            50.0, 50.0, 50.0, 50.0, 50.0,
            53.5,
            54.5, 55.5, 56.5,
            56.5,
            56.5,
            58.5,
            58.5,
            58.5, 58.5, 58.5,
            56.5,
            55.5, 54.5, 53.5, 52.5, 51.5,
            51.5, 51.5, 51.5, 51.5,
        ]
        v = ChoudhuryValveStiction(s_pct=5.0, j_pct=2.0, initial_position=50.0)
        self.assertEqual([v.step(u) for u in cmds], expected)

        act = FirstOrderActuator(tau_seconds=0.0, rate_limit_pct_per_s=2.0, fail_position_pct=0.0, initial_position=50.0)
        self.assertEqual(act.step(target_pct=80.0, dt_seconds=10.0, tripped=True), 30.0)
        with self.assertRaises(ValueError):
            FirstOrderActuator(tau_seconds=5.0, rate_limit_pct_per_s=-1.0)

    def test_c3_velocity_pid_fopdt_positional_reference_clamping_bumpless_and_override(self):
        # Independent positional-form PID reference on an FOPDT plant with 3-sample dead time
        dt = 60.0
        kc, tau_i, tau_d = 1.2, 300.0, 15.0
        pid = VelocityPIDController(kc=kc, tau_i_seconds=tau_i, tau_d_seconds=tau_d, dt_seconds=dt, initial_output=40.0)

        y_pid, y_pos = 50.0, 50.0
        dq_pid = deque([40.0] * 3, maxlen=3)
        dq_pos = deque([40.0] * 3, maxlen=3)
        alpha = 1.0 - math.exp(-dt / 300.0)

        # Positional-form state: u_k = u0 + kc*(e_k + (dt/tau_i)*sum_{j=0..k} e_j - (tau_d/dt)*(pv_k - pv_{k-1}))
        u0 = 40.0
        e_sum = 0.0
        pv_prev = 50.0
        for k in range(80):
            sp = 50.0 if k < 10 else 58.0
            u_got = pid.step(y_pid, sp)

            e_pos = sp - y_pos
            e_sum += e_pos
            d_pv = 0.0 if k == 0 else (y_pos - pv_prev)
            # In unsaturated linear regime, velocity-form starting at e_0=0 equals positional-form identically
            u_pos = u0 + kc * (e_pos + (dt / tau_i) * e_sum - (tau_d / dt) * d_pv)
            pv_prev = y_pos

            self.assertLessEqual(abs(u_got - u_pos), 1e-6 * 100.0)

            u_del_pid = dq_pid[0]
            dq_pid.append(u_got)
            u_del_pos = dq_pos[0]
            dq_pos.append(u_pos)
            y_pid = y_pid + alpha * (u_del_pid - y_pid)
            y_pos = y_pos + alpha * (u_del_pos - y_pos)

        # Exercise BOTH 0.0 and 100.0 saturation clamps directly
        pid_clamp = VelocityPIDController(kc=5.0, tau_i_seconds=60.0, tau_d_seconds=0.0, dt_seconds=60.0, initial_output=50.0)
        u_hi = [pid_clamp.step(pv=10.0, sp=90.0) for _ in range(5)]
        self.assertEqual(u_hi[-1], 100.0)
        u_lo = [pid_clamp.step(pv=90.0, sp=10.0) for _ in range(5)]
        self.assertEqual(u_lo[-1], 0.0)
        self.assertTrue(all(0.0 <= u <= 100.0 for u in u_hi + u_lo))

        # Bumpless MANUAL -> AUTO transfer moves output <= 1e-9 of span when e == 0
        pid2 = VelocityPIDController(kc=2.0, tau_i_seconds=120.0, tau_d_seconds=10.0, dt_seconds=60.0, initial_output=35.0, mode="MANUAL")
        self.assertEqual(pid2.step(pv=525.0, sp=525.0, manual_output=42.5), 42.5)
        pid2.set_mode("AUTO", current_pv=525.0, current_sp=525.0)
        self.assertLessEqual(abs(pid2.step(pv=525.0, sp=525.0) - 42.5), 1e-9 * 100.0)

        # Low-dP override selector wins when dP drops below minimum without windup
        rot_ctl = VelocityPIDController(kc=1.0, tau_i_seconds=200.0, tau_d_seconds=0.0, dt_seconds=60.0, initial_output=60.0)
        dp_ctl = VelocityPIDController(kc=-5.0, tau_i_seconds=60.0, tau_d_seconds=0.0, dt_seconds=60.0, initial_output=60.0)
        sel = LowDPOverrideSelector(rot_ctl, dp_ctl)
        u_sel, active = sel.step(primary_pv=520.0, primary_sp=525.0, dp_pv=2.0, dp_min_sp=3.0)
        self.assertEqual(active, "LOW_DP_OVERRIDE")
        self.assertEqual(rot_ctl.u, u_sel)
        self.assertEqual(dp_ctl.u, u_sel)

    def test_a7_exact_rational_elemental_stoichiometry_and_mutant(self):
        E = [
            [1, 0, 0, 1, 1, 0],  # C
            [0, 2, 0, 0, 0, 2],  # H
            [0, 0, 2, 1, 2, 1],  # O
        ]
        nu = [
            [-2, -1, 0, 0],
            [0, 0, 0, -2],
            [-1, -1, -1, -1],
            [2, 0, -2, 0],
            [0, 1, 2, 0],
            [0, 0, 0, 2],
        ]
        res = verify_elemental_stoichiometry(E, nu)
        self.assertTrue(res["exact_rational"])
        self.assertTrue(res["passed"])

        nu_bad = copy.deepcopy(nu)
        nu_bad[3][0] = 3
        self.assertFalse(verify_elemental_stoichiometry(E, nu_bad)["passed"])

    def test_e1_raw_plant_mass_imbalance_over_real_kernel_and_5_seeds(self):
        db = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))
        priors = load_hidden_realism_priors_v2()
        cdu_prior = next(p for p in priors["tag_priors"] if p["tag_id"] == "REFA.CDU.FI_1001.PV")
        res = simulate_plant_raw_mass_imbalance_e1(
            design_basis=db,
            plant_priors=priors["plant_meter_balance_priors"],
            cdu_feed_tag_prior=cdu_prior,
            seeds=priors["validation_seeds"],
            days=30,
        )
        self.assertTrue(res["passed"], f"E1 failed: {res}")
        self.assertEqual(len(res["per_seed"]), 5)
        self.assertGreaterEqual(res["median_daily_imbalance_pct"], 1.0)
        self.assertLessEqual(res["median_daily_imbalance_pct"], 3.0)
        self.assertLessEqual(res["p95_daily_imbalance_pct"], 5.0)
        self.assertLessEqual(res["max_truth_mass_relative_residual"], 1e-9)
        self.assertLessEqual(res["max_truth_sulfur_relative_residual"], 1e-9)

    def test_e5_neutral_plant_loop_health_detection_across_all_5_seeds_and_stiction_causality(self):
        priors = load_hidden_realism_priors_v2()
        res = simulate_plant_control_loops_e5(
            priors["control_loops"],
            seeds=priors["validation_seeds"],
            n_samples=1440,
            enable_stiction=True,
        )
        self.assertTrue(res["passed"], f"E5 failed: {res}")
        self.assertEqual(len(res["per_seed"]), 5)
        self.assertLess(res["max_output_rail_pct"], 5.0)
        self.assertGreaterEqual(res["median_hidden_poor_recall"], 0.80)
        self.assertLessEqual(res["median_hidden_healthy_false_positive_rate"], 0.10)
        self.assertGreaterEqual(res["manual_pct"], 5.0)
        self.assertLessEqual(res["manual_pct"], 15.0)
        self.assertGreaterEqual(res["median_poor_or_oscillating_pct"], 20.0)
        self.assertLessEqual(res["median_poor_or_oscillating_pct"], 40.0)

        # Prove stiction materially increases oscillation/Harris severity on sticky loops across all 5 seeds
        res_no_stiction = simulate_plant_control_loops_e5(
            priors["control_loops"],
            seeds=priors["validation_seeds"],
            n_samples=1440,
            enable_stiction=False,
        )
        for idx in range(len(priors["validation_seeds"])):
            by_id_on = {r["loop_id"]: r for r in res["per_seed"][idx]["loops"]}
            by_id_off = {r["loop_id"]: r for r in res_no_stiction["per_seed"][idx]["loops"]}
            for lid in ("LOOP-FCC-O2", "LOOP-CDU-FLASH", "LOOP-FCC-WGC-P"):
                self.assertGreater(by_id_on[lid]["harris_eta"], by_id_off[lid]["harris_eta"] + 0.15)

        # Verify automatic window extension activates when initial n_samples has < 10 zero-crossing intervals
        short_res = simulate_plant_control_loops_e5(
            priors["control_loops"],
            seeds=[priors["validation_seeds"][0]],
            n_samples=100,
            enable_stiction=True,
        )
        short_loops = short_res["per_seed"][0]["loops"]
        self.assertTrue(any(r["samples_evaluated"] > 100 for r in short_loops))
        for r in short_loops:
            self.assertGreaterEqual(r["zero_crossing_intervals"], 10)


if __name__ == "__main__":
    unittest.main()
