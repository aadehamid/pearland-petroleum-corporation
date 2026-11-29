#!/usr/bin/env python3
"""WM-1b Deterministic L3-L4 Realism Skin, Valve Stiction, Velocity PID/Override, and E1/E5 Evaluators.

Governing ADRs: ADR-0070, ADR-0071 (PO-13, A1, A2, A7, B2, C1, C2, C3, E1, E5).
Strictly read-only over canonical WorldState: never mutates canonical checkpoints, events, or KPIs.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Mapping, Sequence

import numpy as np

from generators.world_kernel import evaluate_refinery_plant_snapshot, paired_rng

QUALITY_GOOD = "0x00000000"
QUALITY_UNCERTAIN = "0x40000000"
QUALITY_BAD = "0x80000000"


@dataclass(frozen=True)
class TagSensorPriors:
    tag_id: str
    eu_min: float
    eu_max: float
    sample_seconds: int = 60
    white_noise_pct_span: float = 0.0
    static_bias_pct_span: float = 0.0
    drift_pct_span_per_day: float = 0.0
    recal_interval_days: int = 180
    thermowell_tau_seconds: float = 0.0
    analyzer_dead_time_seconds: int = 0
    sample_hold_seconds: int = 0
    frozen_fault_rate_per_year: float = 0.0
    bad_fault_rate_per_year: float = 0.0
    spike_fault_rate_per_year: float = 0.0

    def __post_init__(self) -> None:
        if self.sample_seconds <= 0:
            raise ValueError(f"sample_seconds must be > 0, got {self.sample_seconds}")
        if self.analyzer_dead_time_seconds < 0 or (self.analyzer_dead_time_seconds % self.sample_seconds != 0):
            raise ValueError(
                f"analyzer_dead_time_seconds ({self.analyzer_dead_time_seconds}) must be a non-negative "
                f"whole multiple of sample_seconds ({self.sample_seconds})"
            )
        if self.sample_hold_seconds < 0:
            raise ValueError(f"sample_hold_seconds must be >= 0, got {self.sample_hold_seconds}")

    @property
    def span(self) -> float:
        return self.eu_max - self.eu_min


@dataclass(frozen=True)
class MeasuredSample:
    tag_id: str
    step_index: int
    truth_value: float
    measured_value: float
    quality_code: str
    fault_mode: str = "NONE"


class TagSensorModel:
    """Deterministic per-tag L4 sensor imperfection model (PO-13, B2, C1).

    Uses two semantic-keyed paired RNG streams (`wm1:skin:{tag_id}` for noise/drift and
    `wm1:skin_fault:{tag_id}` for rare faults) strictly disjoint from kernel streams so
    toggling noise never shifts fault timing. Null priors yield measured == truth identically.
    """

    def __init__(self, priors: TagSensorPriors, root_seed: int) -> None:
        self.priors = priors
        self.root_seed = int(root_seed)
        self._rng = paired_rng(self.root_seed, f"wm1:skin:{priors.tag_id}")
        self._fault_rng = paired_rng(self.root_seed, f"wm1:skin_fault:{priors.tag_id}")
        self._step = 0
        self._lag_state: float | None = None
        self._dead_steps = int(priors.analyzer_dead_time_seconds // priors.sample_seconds)
        self._delay_buf: deque[float] = deque()
        self._hold_steps = (
            max(1, int(priors.sample_hold_seconds // priors.sample_seconds))
            if priors.sample_hold_seconds > 0
            else 1
        )
        self._held_value: float | None = None
        self._drift_offset = 0.0
        self._frozen_remaining = 0
        self._frozen_value: float | None = None
        self._bad_remaining = 0

    def is_null_skin(self) -> bool:
        p = self.priors
        return (
            p.white_noise_pct_span == 0.0
            and p.static_bias_pct_span == 0.0
            and p.drift_pct_span_per_day == 0.0
            and p.thermowell_tau_seconds == 0.0
            and p.analyzer_dead_time_seconds == 0
            and p.sample_hold_seconds == 0
            and p.frozen_fault_rate_per_year == 0.0
            and p.bad_fault_rate_per_year == 0.0
            and p.spike_fault_rate_per_year == 0.0
        )

    def step(self, truth_value: float) -> MeasuredSample:
        p = self.priors
        idx = self._step
        self._step += 1

        if self.is_null_skin():
            return MeasuredSample(
                tag_id=p.tag_id,
                step_index=idx,
                truth_value=float(truth_value),
                measured_value=float(truth_value),
                quality_code=QUALITY_GOOD,
                fault_mode="NONE",
            )

        # 1. Exact first-order thermowell lag: y_k = y_{k-1} + (1 - exp(-dt/tau))*(x_k - y_{k-1})
        x = float(truth_value)
        if p.thermowell_tau_seconds > 0.0:
            if self._lag_state is None:
                self._lag_state = x
            else:
                alpha = 1.0 - math.exp(-float(p.sample_seconds) / float(p.thermowell_tau_seconds))
                self._lag_state = self._lag_state + alpha * (x - self._lag_state)
            lagged = self._lag_state
        else:
            lagged = x

        # 2. Exact whole-sample analyzer dead time
        if self._dead_steps > 0:
            if not self._delay_buf:
                for _ in range(self._dead_steps):
                    self._delay_buf.append(lagged)
            delayed = self._delay_buf.popleft()
            self._delay_buf.append(lagged)
        else:
            delayed = lagged

        # 3. Sample-and-hold (online GC / sulfur analyzer cycle)
        if self._hold_steps > 1:
            if self._held_value is None or (idx % self._hold_steps == 0):
                self._held_value = delayed
            sampled = self._held_value
        else:
            sampled = delayed

        # 4. Random-walk drift with periodic recalibration reset + static bias + white noise
        dt_days = float(p.sample_seconds) / 86400.0
        steps_per_recal = max(1, int(round(p.recal_interval_days / dt_days)))
        if idx > 0 and idx % steps_per_recal == 0:
            self._drift_offset = 0.0
        if p.drift_pct_span_per_day > 0.0:
            sigma_drift = (p.drift_pct_span_per_day / 100.0) * p.span * math.sqrt(dt_days)
            self._drift_offset += float(self._rng.normal(0.0, sigma_drift))

        bias_eu = (p.static_bias_pct_span / 100.0) * p.span
        noise_eu = 0.0
        if p.white_noise_pct_span > 0.0:
            noise_eu = float(self._rng.normal(0.0, (p.white_noise_pct_span / 100.0) * p.span))

        val = sampled + bias_eu + self._drift_offset + noise_eu
        quality = QUALITY_GOOD
        fault = "NONE"

        # 5. Rare Poisson transmitter failure modes on dedicated fault RNG stream
        dt_years = float(p.sample_seconds) / (365.0 * 86400.0)
        if self._bad_remaining > 0:
            self._bad_remaining -= 1
            return MeasuredSample(p.tag_id, idx, float(truth_value), p.eu_min, QUALITY_BAD, "BAD_SIGNAL")
        if self._frozen_remaining > 0:
            self._frozen_remaining -= 1
            assert self._frozen_value is not None
            return MeasuredSample(p.tag_id, idx, float(truth_value), self._frozen_value, QUALITY_UNCERTAIN, "FROZEN")

        if p.bad_fault_rate_per_year > 0.0 and float(self._fault_rng.random()) < (
            1.0 - math.exp(-p.bad_fault_rate_per_year * dt_years)
        ):
            self._bad_remaining = int(self._fault_rng.integers(3, 15))
            return MeasuredSample(p.tag_id, idx, float(truth_value), p.eu_min, QUALITY_BAD, "BAD_SIGNAL")
        if p.frozen_fault_rate_per_year > 0.0 and float(self._fault_rng.random()) < (
            1.0 - math.exp(-p.frozen_fault_rate_per_year * dt_years)
        ):
            self._frozen_remaining = int(self._fault_rng.integers(5, 30))
            self._frozen_value = val
            return MeasuredSample(p.tag_id, idx, float(truth_value), val, QUALITY_UNCERTAIN, "FROZEN")
        if p.spike_fault_rate_per_year > 0.0 and float(self._fault_rng.random()) < (
            1.0 - math.exp(-p.spike_fault_rate_per_year * dt_years)
        ):
            spike_sign = 1.0 if float(self._fault_rng.random()) >= 0.5 else -1.0
            val = val + spike_sign * 0.08 * p.span
            fault = "SPIKE"
            if val < p.eu_min or val > p.eu_max:
                val = float(max(p.eu_min, min(p.eu_max, val)))
                quality = QUALITY_UNCERTAIN

        return MeasuredSample(
            tag_id=p.tag_id,
            step_index=idx,
            truth_value=float(truth_value),
            measured_value=float(val),
            quality_code=quality,
            fault_mode=fault,
        )


class ChoudhuryValveStiction:
    """Two-parameter (S, J) control-valve stiction model (Choudhury, Thornhill, Shah 2005; ADR-0071 C2).

    Implements both breakaway modes of Choudhury et al. (2005):
    - Direction reversal (or initial breakaway from rest): must overcome full S = deadband + stickband.
    - Stop then resume in the SAME direction: must overcome only slip jump J (deadband already traversed).
    """

    def __init__(self, s_pct: float, j_pct: float, initial_position: float = 50.0) -> None:
        if s_pct < 0.0 or j_pct < 0.0 or j_pct > s_pct:
            raise ValueError(f"Invalid stiction parameters: require 0 <= J <= S, got S={s_pct}, J={j_pct}")
        self.s_pct = float(s_pct)
        self.j_pct = float(j_pct)
        self.x = float(max(0.0, min(100.0, initial_position)))
        self._u_prev = self.x
        self._u_stuck = self.x
        self._last_move_dir = 0
        self._stopped_mid_stroke = False
        self._stuck = True

    def step(self, u_cmd: float) -> float:
        u = float(max(0.0, min(100.0, u_cmd)))
        if self.s_pct == 0.0 and self.j_pct == 0.0:
            self.x = u
            self._u_prev = u
            self._u_stuck = u
            self._stuck = False
            self._stopped_mid_stroke = False
            return self.x

        du = u - self._u_prev
        d_now = 1 if du > 1e-12 else (-1 if du < -1e-12 else 0)

        # Boundary saturation immediately moves stem to stop
        if u <= 0.0 or u >= 100.0:
            self.x = u
            self._u_prev = u
            self._u_stuck = u
            if d_now != 0:
                self._last_move_dir = d_now
            self._stuck = True
            self._stopped_mid_stroke = False
            return self.x

        # Pause (du == 0) or reversal re-sticks the valve at the previous command
        if not self._stuck:
            if d_now == 0:
                self._stuck = True
                self._u_stuck = self._u_prev
                self._stopped_mid_stroke = True
            elif self._last_move_dir != 0 and d_now != self._last_move_dir:
                self._stuck = True
                self._u_stuck = self._u_prev
                self._stopped_mid_stroke = False

        d_band = (self.s_pct - self.j_pct) / 2.0
        if self._stuck:
            accum = u - self._u_stuck
            accum_dir = 1 if accum > 1e-12 else (-1 if accum < -1e-12 else 0)
            # Same-direction resume after a mid-stroke stop requires only J; reversal requires full S
            threshold = (
                self.j_pct
                if (self._stopped_mid_stroke and accum_dir != 0 and accum_dir == self._last_move_dir)
                else self.s_pct
            )
            if abs(accum) >= threshold and accum_dir != 0:
                sign = 1.0 if accum > 0.0 else -1.0
                self.x = max(0.0, min(100.0, u - sign * d_band))
                self._stuck = False
                self._stopped_mid_stroke = False
                self._last_move_dir = accum_dir
        else:
            sign = 1.0 if self._last_move_dir >= 0 else -1.0
            self.x = max(0.0, min(100.0, u - sign * d_band))

        self._u_prev = u
        return self.x


class FirstOrderActuator:
    """First-order rate-limited valve actuator with fail-safe trip position."""

    def __init__(
        self,
        tau_seconds: float,
        rate_limit_pct_per_s: float,
        fail_position_pct: float = 0.0,
        initial_position: float = 50.0,
    ) -> None:
        if rate_limit_pct_per_s <= 0.0:
            raise ValueError(f"rate_limit_pct_per_s must be > 0, got {rate_limit_pct_per_s}")
        self.tau_seconds = float(max(0.0, tau_seconds))
        self.rate_limit_pct_per_s = float(rate_limit_pct_per_s)
        self.fail_position_pct = float(max(0.0, min(100.0, fail_position_pct)))
        self.position = float(max(0.0, min(100.0, initial_position)))

    def step(self, target_pct: float, dt_seconds: float, tripped: bool = False) -> float:
        cmd = self.fail_position_pct if tripped else float(max(0.0, min(100.0, target_pct)))
        if self.tau_seconds > 0.0:
            alpha = 1.0 - math.exp(-float(dt_seconds) / self.tau_seconds)
            desired = self.position + alpha * (cmd - self.position)
        else:
            desired = cmd
        max_delta = self.rate_limit_pct_per_s * float(dt_seconds)
        delta = max(-max_delta, min(max_delta, desired - self.position))
        self.position = float(max(0.0, min(100.0, self.position + delta)))
        return self.position


class VelocityPIDController:
    """Velocity-form PID controller with derivative-on-measurement, anti-windup, and bumpless transfer (C3)."""

    def __init__(
        self,
        kc: float,
        tau_i_seconds: float,
        tau_d_seconds: float,
        dt_seconds: float,
        u_min: float = 0.0,
        u_max: float = 100.0,
        initial_output: float = 50.0,
        mode: str = "AUTO",
    ) -> None:
        self.kc = float(kc)
        self.tau_i = float(tau_i_seconds)
        self.tau_d = float(tau_d_seconds)
        self.dt = float(dt_seconds)
        self.u_min = float(u_min)
        self.u_max = float(u_max)
        self.u = float(max(self.u_min, min(self.u_max, initial_output)))
        self.mode = mode.upper()
        self._e_prev: float | None = None
        self._pv_prev: float | None = None
        self._pv_prev2: float | None = None

    def set_mode(self, new_mode: str, current_pv: float, current_sp: float, manual_output: float | None = None) -> None:
        """Bumpless mode transfer between MANUAL and AUTO/CASCADE (ADR-0071 C3)."""
        target = new_mode.upper()
        if target not in ("AUTO", "MANUAL", "CASCADE"):
            raise ValueError(f"Unsupported controller mode: {new_mode!r}")
        if manual_output is not None:
            self.u = float(max(self.u_min, min(self.u_max, manual_output)))
        self._e_prev = float(current_sp) - float(current_pv)
        self._pv_prev = float(current_pv)
        self._pv_prev2 = float(current_pv)
        self.mode = target

    def track_external_output(self, selected_u: float) -> None:
        """External reset feedback for override selectors (prevents windup on inactive controller)."""
        self.u = float(max(self.u_min, min(self.u_max, selected_u)))

    def step(self, pv: float, sp: float, manual_output: float | None = None) -> float:
        pv_f = float(pv)
        sp_f = float(sp)
        e = sp_f - pv_f

        if self.mode == "MANUAL":
            if manual_output is not None:
                self.u = float(max(self.u_min, min(self.u_max, manual_output)))
            self._e_prev = e
            self._pv_prev2 = self._pv_prev if self._pv_prev is not None else pv_f
            self._pv_prev = pv_f
            return self.u

        if self._e_prev is None:
            self._e_prev = e
            self._pv_prev = pv_f
            self._pv_prev2 = pv_f

        p_term = e - self._e_prev
        i_term = (self.dt / self.tau_i) * e if self.tau_i > 0.0 else 0.0
        d_term = (
            -(self.tau_d / self.dt) * (pv_f - 2.0 * self._pv_prev + self._pv_prev2)
            if self.tau_d > 0.0
            else 0.0
        )
        du = self.kc * (p_term + i_term + d_term)
        self.u = float(max(self.u_min, min(self.u_max, self.u + du)))

        self._e_prev = e
        self._pv_prev2 = self._pv_prev
        self._pv_prev = pv_f
        return self.u


class LowDPOverrideSelector:
    """Low-select override combining primary ROT controller and low slide-valve dP controller."""

    def __init__(self, primary: VelocityPIDController, override: VelocityPIDController) -> None:
        self.primary = primary
        self.override = override
        self.active_controller = "PRIMARY"

    def step(self, primary_pv: float, primary_sp: float, dp_pv: float, dp_min_sp: float) -> tuple[float, str]:
        u_prim = self.primary.step(primary_pv, primary_sp)
        u_ovrd = self.override.step(dp_pv, dp_min_sp)
        if u_ovrd < u_prim:
            selected = u_ovrd
            self.active_controller = "LOW_DP_OVERRIDE"
        else:
            selected = u_prim
            self.active_controller = "PRIMARY"
        self.primary.track_external_output(selected)
        self.override.track_external_output(selected)
        return selected, self.active_controller


def verify_elemental_stoichiometry(
    element_matrix: Sequence[Sequence[Fraction | int | float]],
    nu_matrix: Sequence[Sequence[Fraction | int | float]],
    rel_tol: float = 1e-12,
) -> dict[str, Any]:
    """Verify elemental conservation E * nu == 0 (ADR-0071 A7)."""
    n_elem = len(element_matrix)
    n_species = len(element_matrix[0]) if n_elem else 0
    if len(nu_matrix) != n_species:
        raise ValueError(f"Dimension mismatch: E is {n_elem}x{n_species}, nu has {len(nu_matrix)} rows")
    n_rxn = len(nu_matrix[0]) if n_species else 0

    all_exact = all(
        isinstance(x, (int, Fraction))
        for row in (*element_matrix, *nu_matrix)
        for x in row
    )

    if all_exact:
        max_res = Fraction(0)
        residuals: list[list[str]] = []
        for i in range(n_elem):
            r_row: list[str] = []
            for j in range(n_rxn):
                s = sum(Fraction(element_matrix[i][k]) * Fraction(nu_matrix[k][j]) for k in range(n_species))
                if abs(s) > max_res:
                    max_res = abs(s)
                r_row.append(str(s))
            residuals.append(r_row)
        return {
            "exact_rational": True,
            "passed": max_res == 0,
            "max_residual": float(max_res),
            "residuals": residuals,
        }

    e_arr = np.asarray(element_matrix, dtype=float)
    nu_arr = np.asarray(nu_matrix, dtype=float)
    prod = e_arr @ nu_arr
    scale = max(1.0, float(np.max(np.abs(e_arr)) * np.max(np.abs(nu_arr))))
    max_rel = float(np.max(np.abs(prod))) / scale
    return {
        "exact_rational": False,
        "passed": max_rel <= rel_tol,
        "max_relative_residual": max_rel,
    }


def evaluate_harris_and_oscillation(
    error_series: Sequence[float],
    dead_time_samples: int,
    ar_order: int = 12,
) -> dict[str, Any]:
    """Compute Desborough-Harris index eta and Thornhill (2003) ACF regularity r (ADR-0071 Condition 2.7)."""
    e = np.asarray(error_series, dtype=float)
    e = e - float(np.mean(e))
    var_e = float(np.var(e))
    if var_e <= 1e-18 or len(e) < max(64, dead_time_samples + ar_order + 10):
        return {
            "harris_eta": 0.0,
            "oscillation_r": 0.0,
            "zero_crossing_intervals": 0,
            "is_poor": False,
            "is_oscillating": False,
            "flagged": False,
        }

    d = max(1, int(dead_time_samples))
    p = min(ar_order, len(e) - d - 5)
    n_rows = len(e) - d - p + 1
    y = e[d + p - 1 :]
    X = np.column_stack([e[p - 1 - k : p - 1 - k + n_rows] for k in range(p)])
    coef, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ coef
    var_mv = min(var_e, float(np.var(resid)))
    eta = max(0.0, min(1.0, 1.0 - var_mv / var_e))

    n = len(e)
    nfft = 1 << (2 * n - 1).bit_length()
    f_e = np.fft.rfft(e, n=nfft)
    acf_full = np.fft.irfft(f_e * np.conj(f_e), n=nfft)[: n // 2]
    acf = acf_full / max(1e-18, float(acf_full[0]))

    crossings: list[float] = []
    for k in range(len(acf) - 1):
        a0, a1 = float(acf[k]), float(acf[k + 1])
        if (a0 > 0.0 and a1 <= 0.0) or (a0 < 0.0 and a1 >= 0.0):
            frac = abs(a0) / max(1e-18, abs(a0) + abs(a1))
            crossings.append(float(k) + frac)

    intervals = np.diff(crossings) if len(crossings) >= 2 else np.array([], dtype=float)
    if len(intervals) >= 10:
        use = intervals[: min(len(intervals), 40)]
        mean_tp = float(np.mean(use))
        std_tp = float(np.std(use, ddof=1))
        reg_r = float("inf") if std_tp <= 1e-12 else (mean_tp / (3.0 * std_tp))
    else:
        reg_r = 0.0

    is_poor = eta >= 0.7
    is_osc = (len(intervals) >= 10) and (reg_r > 1.0)
    return {
        "harris_eta": round(eta, 4),
        "oscillation_r": round(min(reg_r, 999.0), 4),
        "zero_crossing_intervals": int(len(intervals)),
        "is_poor": bool(is_poor),
        "is_oscillating": bool(is_osc),
        "flagged": bool(is_poor or is_osc),
    }


def simulate_plant_raw_mass_imbalance_e1(
    design_basis: Mapping[str, Any],
    plant_priors: Mapping[str, Any],
    cdu_feed_tag_prior: Mapping[str, Any],
    seeds: Sequence[int],
    days: int = 30,
) -> dict[str, Any]:
    """Simulate E1 raw daily plant mass imbalance over >=30 days x 5 seeds using the real EQ-01..EQ-08 kernel.

    Each day runs evaluate_refinery_plant_snapshot() on refinery_a_design_basis.yaml (proving A1
    true mass/sulfur conservation <= 1e-9), then passes true daily plant mass-in and mass-out
    through TagSensorModel driven strictly by hidden plant_meter_balance_priors + tag priors.
    """
    slate = design_basis["crude_slate"]
    nom_bbl = float(slate["nominal_charge_bbl_per_day"])
    min_bbl = float(slate["min_charge_bbl_per_day"])
    max_bbl = float(slate["max_charge_bbl_per_day"])
    blend = dict(slate["design_blend_vol_frac"])

    feed_bias = float(plant_priors["crude_feed_meter_bias_pct"])
    prod_bias = float(plant_priors["product_meter_bias_pct"])
    drift_pct_day = float(plant_priors["daily_drift_sigma_pct"])
    flow_noise_pct = float(cdu_feed_tag_prior["white_noise_pct_span"])
    recal_days = int(cdu_feed_tag_prior["recal_interval_days"])

    # Compute nominal plant mass-in to set physical EU meter spans
    nom_snap = evaluate_refinery_plant_snapshot(design_basis)
    nom_mass_t = float(nom_snap["plant_balance"]["mass_in_t_per_day"])
    meter_eu_max = round(nom_mass_t * (max_bbl / nom_bbl) * 1.05, 2)

    per_seed: list[dict[str, Any]] = []
    medians: list[float] = []
    p95s: list[float] = []
    max_truth_mass_rel_res = 0.0
    max_truth_sulfur_rel_res = 0.0

    for seed in seeds:
        sched_rng = paired_rng(int(seed), "wm1:e1:daily_charge_schedule")
        # Feed and product plant-totalizer meters modeled via TagSensorModel (1 daily totalizer step = 86400 s)
        feed_meter = TagSensorModel(
            TagSensorPriors(
                tag_id="REFA.PLANT.MASS_IN.DAILY",
                eu_min=0.0,
                eu_max=meter_eu_max,
                sample_seconds=86400,
                white_noise_pct_span=flow_noise_pct / math.sqrt(1440.0),
                static_bias_pct_span=feed_bias,
                drift_pct_span_per_day=drift_pct_day * 0.25,
                recal_interval_days=recal_days,
            ),
            root_seed=int(seed),
        )
        prod_meter = TagSensorModel(
            TagSensorPriors(
                tag_id="REFA.PLANT.MASS_OUT.DAILY",
                eu_min=0.0,
                eu_max=meter_eu_max,
                sample_seconds=86400,
                white_noise_pct_span=flow_noise_pct / math.sqrt(1440.0),
                static_bias_pct_span=prod_bias,
                drift_pct_span_per_day=drift_pct_day * 0.25,
                recal_interval_days=recal_days,
            ),
            root_seed=int(seed),
        )

        daily_imbalances_pct: list[float] = []
        for _day in range(days):
            # Mild day-to-day charge variation inside the locked ADR-0054 [min_bbl, max_bbl] envelope
            day_bbl = float(max(min_bbl, min(max_bbl, nom_bbl * (1.0 + float(sched_rng.normal(0.0, 0.02))))))
            crude_feeds = {aid: day_bbl * float(frac) for aid, frac in blend.items()}
            snap = evaluate_refinery_plant_snapshot(design_basis, crude_feeds_bbl_per_day=crude_feeds)
            pb = snap["plant_balance"]
            true_in = float(pb["mass_in_t_per_day"])
            true_out = float(pb["mass_out_t_per_day"])
            max_truth_mass_rel_res = max(max_truth_mass_rel_res, float(pb["mass_relative_residual"]))
            max_truth_sulfur_rel_res = max(max_truth_sulfur_rel_res, float(pb["sulfur_relative_residual"]))

            meas_in = feed_meter.step(true_in).measured_value
            meas_out = prod_meter.step(true_out).measured_value
            imbalance_pct = 100.0 * abs(meas_in - meas_out) / max(1.0, meas_in)
            daily_imbalances_pct.append(imbalance_pct)

        med = float(np.median(daily_imbalances_pct))
        p95 = float(np.percentile(daily_imbalances_pct, 95))
        medians.append(med)
        p95s.append(p95)
        per_seed.append({
            "seed": int(seed),
            "days": int(days),
            "median_imbalance_pct": round(med, 4),
            "p95_imbalance_pct": round(p95, 4),
        })

    median_across_seeds = float(np.median(medians))
    p95_across_seeds = float(np.median(p95s))
    passed = (
        1.0 <= median_across_seeds <= 3.0
        and p95_across_seeds <= 5.0
        and max_truth_mass_rel_res <= 1e-9
        and max_truth_sulfur_rel_res <= 1e-9
    )
    return {
        "passed": passed,
        "median_daily_imbalance_pct": round(median_across_seeds, 4),
        "p95_daily_imbalance_pct": round(p95_across_seeds, 4),
        "max_truth_mass_relative_residual": max_truth_mass_rel_res,
        "max_truth_sulfur_relative_residual": max_truth_sulfur_rel_res,
        "per_seed": per_seed,
    }


def _simulate_single_auto_loop(
    loop: Mapping[str, Any],
    root_seed: int,
    n_samples: int = 1440,
    max_window_multiplier: int = 4,
    enable_stiction: bool = True,
) -> dict[str, Any]:
    """Simulate one automatic loop on a neutral FOPDT plant (NEVER branches on health_label).

    Automatically extends the sample window up to `max_window_multiplier * n_samples` if fewer
    than 10 ACF zero-crossing intervals fit in `n_samples` (ADR-0071 Condition 2.7).
    """
    lid = str(loop["loop_id"])
    rng = paired_rng(int(root_seed), f"wm1:e5:loop:{lid}")
    d = int(loop["dead_time_samples"])
    dt = float(loop["sample_seconds"])

    pid = VelocityPIDController(
        kc=float(loop["kc"]),
        tau_i_seconds=float(loop["tau_i_seconds"]),
        tau_d_seconds=float(loop["tau_d_seconds"]),
        dt_seconds=dt,
        initial_output=50.0,
        mode="AUTO",
    )
    s_pct = float(loop["stiction_s_pct"]) if enable_stiction else 0.0
    j_pct = float(loop["stiction_j_pct"]) if enable_stiction else 0.0
    valve = ChoudhuryValveStiction(s_pct=s_pct, j_pct=j_pct, initial_position=50.0)
    actuator = FirstOrderActuator(
        tau_seconds=float(loop["actuator_tau_seconds"]),
        rate_limit_pct_per_s=float(loop["rate_limit_pct_per_s"]),
        fail_position_pct=float(loop["fail_position_pct"]),
        initial_position=50.0,
    )

    # Identical neutral FOPDT process dynamics and disturbance across EVERY automatic loop
    kp_plant = 0.30
    tau_p = 420.0
    alpha_p = 1.0 - math.exp(-dt / tau_p)
    delay_q: deque[float] = deque([50.0] * d, maxlen=d)
    sp = 50.0
    y = 50.0
    dist = 0.0

    warmup = 240
    errors: list[float] = []
    u_hist: list[float] = []

    def _run_steps(count: int, record: bool) -> None:
        nonlocal y, dist
        for _ in range(count):
            dist = 0.35 * dist + float(rng.normal(0.0, 0.08))
            pv = y + dist + float(rng.normal(0.0, 0.06))
            u_cmd = pid.step(pv, sp)
            v_pos = valve.step(u_cmd)
            a_pos = actuator.step(v_pos, dt)
            delayed_a = delay_q[0]
            delay_q.append(a_pos)
            y = y + alpha_p * ((50.0 + kp_plant * (delayed_a - 50.0)) - y)
            if record:
                errors.append(sp - pv)
                u_hist.append(u_cmd)

    _run_steps(warmup, record=False)
    _run_steps(n_samples, record=True)
    metrics = evaluate_harris_and_oscillation(errors, dead_time_samples=d)

    # Condition 2.7: extend window if fewer than 10 ACF zero-crossing intervals fit
    extensions = 1
    while metrics["zero_crossing_intervals"] < 10 and extensions < max_window_multiplier:
        _run_steps(n_samples, record=True)
        metrics = evaluate_harris_and_oscillation(errors, dead_time_samples=d)
        extensions += 1

    rail_pct = 100.0 * sum(1 for u in u_hist if u <= 0.1 or u >= 99.9) / max(1, len(u_hist))
    return {
        "loop_id": lid,
        "samples_evaluated": len(errors),
        "output_rail_pct": round(rail_pct, 2),
        **metrics,
    }


def simulate_plant_control_loops_e5(
    control_loops: Sequence[Mapping[str, Any]],
    seeds: Sequence[int],
    n_samples: int = 1440,
    enable_stiction: bool = True,
) -> dict[str, Any]:
    """Evaluate E5 loop health across all 5 pre-registered seeds (ADR-0071 Conditions 2.7 & 2.8).

    The simulator never reads `health_label` to generate data; `health_label` is used ONLY
    after simulation to score detector recall and false-positive rate.
    """
    per_seed: list[dict[str, Any]] = []
    recalls: list[float] = []
    fps: list[float] = []
    poor_pcts: list[float] = []
    max_rail_pct = 0.0

    manual_count = sum(1 for l in control_loops if str(l["mode"]).upper() == "MANUAL")
    total_loops = len(control_loops)
    manual_pct = 100.0 * manual_count / max(1, total_loops)

    for seed in seeds:
        auto_results: list[dict[str, Any]] = []
        for loop in control_loops:
            if str(loop["mode"]).upper() == "MANUAL":
                continue
            sim = _simulate_single_auto_loop(
                loop,
                root_seed=int(seed),
                n_samples=n_samples,
                enable_stiction=enable_stiction,
            )
            max_rail_pct = max(max_rail_pct, float(sim["output_rail_pct"]))
            auto_results.append({
                "hidden_health_label": str(loop["health_label"]),
                **sim,
            })

        auto_count = len(auto_results)
        flagged = [r for r in auto_results if r["flagged"]]
        hidden_poor = [r for r in auto_results if r["hidden_health_label"] == "poor_oscillating"]
        hidden_healthy = [r for r in auto_results if r["hidden_health_label"] == "healthy"]

        recall = sum(1 for r in hidden_poor if r["flagged"]) / len(hidden_poor) if hidden_poor else 1.0
        fp_rate = sum(1 for r in hidden_healthy if r["flagged"]) / len(hidden_healthy) if hidden_healthy else 0.0
        poor_pct = 100.0 * len(flagged) / max(1, auto_count)

        recalls.append(recall)
        fps.append(fp_rate)
        poor_pcts.append(poor_pct)
        per_seed.append({
            "seed": int(seed),
            "flagged_poor_or_oscillating": len(flagged),
            "poor_or_oscillating_pct": round(poor_pct, 2),
            "hidden_poor_recall": round(recall, 4),
            "hidden_healthy_false_positive_rate": round(fp_rate, 4),
            "loops": auto_results,
        })

    med_recall = float(np.median(recalls))
    med_fp = float(np.median(fps))
    med_poor_pct = float(np.median(poor_pcts))

    passed = (
        5.0 <= manual_pct <= 15.0
        and 20.0 <= med_poor_pct <= 40.0
        and med_recall >= 0.80
        and med_fp <= 0.10
        and max_rail_pct < 5.0
    )
    return {
        "passed": passed,
        "total_loops": total_loops,
        "manual_loops": manual_count,
        "manual_pct": round(manual_pct, 2),
        "median_poor_or_oscillating_pct": round(med_poor_pct, 2),
        "median_hidden_poor_recall": round(med_recall, 4),
        "median_hidden_healthy_false_positive_rate": round(med_fp, 4),
        "max_output_rail_pct": round(max_rail_pct, 2),
        "per_seed": per_seed,
    }
