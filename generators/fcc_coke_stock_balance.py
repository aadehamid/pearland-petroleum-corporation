#!/usr/bin/env python3
"""Coupled two-stock FCC coke balance, V12/V15/V23 verifiers, and pure contracts (J21 / issue #141).

Governing context:
- ADR-0070 (CasADi + SUNDIALS IDAS, MUMPS-only Ipopt)
- ADR-0071 (A3-A7, B3, C5-C6, PO-16..PO-18)
- ADR-0073 (honest model scope)
- ADR-0090 (CrossHair symbolic checks on pure-Python contracts)

This module intentionally keeps top-level imports restricted to the Python standard
library so CrossHair can import and symbolically check the contract helpers without
loading C extensions. Heavy runtime dependencies (`numpy`, `casadi`, `scipy`,
`generators.fcc_dynamic_dae`, `generators.equations`) are imported lazily inside
the runtime verification functions.

Balance boundaries:
1. `riser_product_stoichiometry_and_converter_energy` (unchanged production boundary
   in `generators/fcc_dynamic_dae.py`):
   Tracks lumped riser product stoichiometry (`VGO`, `LCO_sl`, `naphtha`, `lpg`,
   `drygas`, `coke`) and riser+regenerator converter energy. In that model,
   `dC_sc_dt = (C_sc_eq - C_sc) / tau_strip_s` is a first-order delay signal with
   `tau_strip_s = 95.0 s`, implying `F_cat * tau_strip_s = 23,750 kg` at nominal
   `F_cat = 250 kg/s`, whereas `W_cat_strip_kg = 14,000 kg`.
2. `coupled_two_stock_coke_balance` (this module's dynamic two-stock check):
   Tracks dynamic stripper catalyst holdup `W_strip(t)` with outlet flow
   `F_cat_sc(t) = F_cat + 0.012 * (W_strip - 14,000.0)` and two explicit coke mass stocks:
   - Stripper coke stock: `M_strip_coke(t) = W_strip(t) * C_sc(t)` [kg]
   - Regenerator coke stock: `M_reg_coke(t) = M_cat_reg * C_rc(t)` [kg]
   Connected by ONE shared mass flux in each direction:
   - `F_coke_sr = F_cat_sc(t) * C_sc(t)` [kg/s] (stripper out -> regenerator in)
   - `F_coke_rs = F_cat * C_rc(t)` [kg/s] (regenerator out -> riser/stripper in)
   So:
   - `dW_strip/dt = F_cat - F_cat_sc`
   - `dM_strip_coke/dt = r_coke_make + F_coke_rs - F_coke_sr`
   - `dC_sc/dt = (dM_strip_coke/dt - C_sc * dW_strip/dt) / W_strip`
   - `dM_reg_coke/dt = F_coke_sr - F_coke_rs - r_coke_burn`
   - `d(M_strip_coke + M_reg_coke)/dt = r_coke_make - r_coke_burn`

Owner decision status:
- `OWNER_DECISION_STATUS = "OPEN_STRIPPER_STATE_INTERPRETATION"`
- No ADR or owner ruling resolves whether `C_sc` is a physical stock or a first-order
  delay signal. Production `generators/fcc_dynamic_dae.py` remains unchanged.

State variables and units (matching `generators/fcc_dynamic_dae.py`):
- `T_rxr_c` [degC], `T_reg_c` [degC], `C_rc` [kg coke / kg cat], `C_sc` [kg coke / kg cat]
- `O2_fg` [mol/mol], `CO_fg_ppmv` [ppmv], `P_rxr_barg` [barg], `P_reg_barg` [barg]
- `T_frac_top_c` [degC], `W_cat_strip_kg` [kg]
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import itertools
import math
import statistics
import time
from typing import Any, Mapping, Sequence


SUPPORTED_PRODUCTION_BOUNDARY = "riser_product_stoichiometry_and_converter_energy"
COUPLED_BALANCE_BOUNDARY = "coupled_two_stock_coke_balance"
OWNER_DECISION_STATUS = "OPEN_STRIPPER_STATE_INTERPRETATION"
PROVENANCE_DERIVED = "DERIVED"
PROVENANCE_SYNTHETIC = "SYNTHETIC"

PO17_REGISTERED_GRID_AXES: dict[str, tuple[float, ...]] = {
    "F_oil_kg_s": (32.0, 38.4637, 44.0),
    "u_sv": (0.42, 0.50, 0.58),
    "F_air_kg_s": (22.0, 26.5, 31.0),
    "T_feed_c": (205.0, 225.0, 245.0),
    "w_ccr": (0.015, 0.025, 0.038),
}

V23_T_RXR_C: tuple[float, ...] = (495.0, 522.5, 550.0)
V23_T_REGEN_C: tuple[float, ...] = (670.0, 705.0, 740.0)
V23_CTO: tuple[float, ...] = (4.0, 6.5, 9.0)
V23_W_CCR: tuple[float, ...] = (0.0, 0.05, 0.12, 0.25)

NOMINAL_STRIPPER_HOLDUP_KG = 14000.0
NOMINAL_REGEN_HOLDUP_KG = 165000.0
NOMINAL_TAU_STRIP_S = 95.0
NOMINAL_F_CAT_KG_S = 250.0


class CokeBalanceError(ValueError):
    """Raised when a coke stock balance, domain, sign, or shared-flux check fails."""

    def __init__(self, message: str, diagnostic: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.diagnostic: dict[str, Any] = dict(diagnostic) if diagnostic is not None else {}


@dataclass(frozen=True)
class CoupledBalanceScenarioSpec:
    """One dynamic integration scenario for V12."""

    name: str
    delta_u_sv: float
    horizon_s: float
    dt_coarse_s: float = 10.0
    dt_fine_s: float = 5.0
    initial_w_strip_kg: float | None = None


# ---------------------------------------------------------------------------
# Pure-Python stdlib contract helpers (CrossHair-compatible, ADR-0090)
# ---------------------------------------------------------------------------


def _require_finite_float(
    name: str,
    value: float,
    *,
    allow_zero: bool = True,
    allow_negative: bool = False,
    max_value: float | None = None,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a real number, not {type(value).__name__}")
    if isinstance(value, int) and abs(value) > (1 << 53):
        raise ValueError(f"{name} int exceeds exact IEEE-754 float64 range (+-2^53), got {value!r}")
    val = float(value)
    if not math.isfinite(val):
        raise ValueError(f"{name} must be finite, got {value!r}")
    if not allow_negative and val < 0.0:
        raise ValueError(f"{name} must be non-negative, got {val!r}")
    if not allow_zero and val == 0.0:
        raise ValueError(f"{name} must be non-zero, got {val!r}")
    if max_value is not None and val > max_value:
        raise ValueError(f"{name} must be <= {max_value!r}, got {val!r}")
    return val


def _nan_propagating_max(*values: float) -> float:
    """Return the maximum of `values`, returning `NaN` immediately if any operand is `NaN`."""
    best = float("-inf")
    for raw in values:
        val = float(raw)
        if math.isnan(val):
            return float("nan")
        if val > best:
            best = val
    return best


def _require_nonneg_int(name: str, value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an int, not {type(value).__name__}")
    if value < 0:
        raise ValueError(f"{name} must be non-negative, got {value!r}")
    return value


def coke_stock_mass(cat_holdup_kg: float, coke_loading: float) -> float:
    """Compute stored coke mass [kg] = catalyst holdup [kg] * coke loading [kg coke / kg cat]."""
    holdup = _require_finite_float("cat_holdup_kg", cat_holdup_kg, allow_zero=True, allow_negative=False)
    loading = _require_finite_float(
        "coke_loading", coke_loading, allow_zero=True, allow_negative=False, max_value=1.0
    )
    mass = holdup * loading
    if not math.isfinite(mass):
        raise ValueError(f"coke_stock_mass overflowed for ({holdup!r}, {loading!r})")
    return mass


def coupled_coke_stock_rates(
    r_coke_make_kg_s: float,
    r_coke_burn_kg_s: float,
    f_cat_rc_kg_s: float,
    f_cat_sc_kg_s: float,
    c_rc: float,
    c_sc: float,
) -> tuple[float, float, float, float]:
    """Compute coupled stripper/regenerator coke mass rates using ONE shared flux per direction.

    Returns `(dM_strip, dM_reg, shared_flux_sr, shared_flux_rs)` in kg/s:
    - `shared_flux_sr = f_cat_sc_kg_s * c_sc` (stripper -> regenerator)
    - `shared_flux_rs = f_cat_rc_kg_s * c_rc` (regenerator -> riser/stripper)
    - `dM_strip = r_coke_make_kg_s + shared_flux_rs - shared_flux_sr`
    - `dM_reg = shared_flux_sr - shared_flux_rs - r_coke_burn_kg_s`
    """
    make = _require_finite_float("r_coke_make_kg_s", r_coke_make_kg_s)
    burn = _require_finite_float("r_coke_burn_kg_s", r_coke_burn_kg_s)
    f_rc = _require_finite_float("f_cat_rc_kg_s", f_cat_rc_kg_s)
    f_sc = _require_finite_float("f_cat_sc_kg_s", f_cat_sc_kg_s)
    c_rc_v = _require_finite_float("c_rc", c_rc, max_value=1.0)
    c_sc_v = _require_finite_float("c_sc", c_sc, max_value=1.0)

    shared_flux_sr = f_sc * c_sc_v
    shared_flux_rs = f_rc * c_rc_v
    dm_strip = make + shared_flux_rs - shared_flux_sr
    dm_reg = shared_flux_sr - shared_flux_rs - burn
    for label, val in (
        ("shared_flux_sr", shared_flux_sr),
        ("shared_flux_rs", shared_flux_rs),
        ("dm_strip", dm_strip),
        ("dm_reg", dm_reg),
    ):
        if not math.isfinite(val):
            raise ValueError(f"{label} overflowed to non-finite value {val!r}")
    return (dm_strip, dm_reg, shared_flux_sr, shared_flux_rs)


def check_coke_stock_conservation(
    delta_m_strip: float,
    delta_m_reg: float,
    int_make: float,
    int_burn: float,
    ref_feed_kg: float,
    *,
    rel_tol: float = 1e-6,
) -> dict[str, Any]:
    """Check integrated two-stock coke mass conservation relative to reference feed mass."""
    dm_s = _require_finite_float("delta_m_strip", delta_m_strip, allow_negative=True)
    dm_r = _require_finite_float("delta_m_reg", delta_m_reg, allow_negative=True)
    make = _require_finite_float("int_make", int_make)
    burn = _require_finite_float("int_burn", int_burn)
    feed = _require_finite_float("ref_feed_kg", ref_feed_kg, allow_zero=False)
    tol = _require_finite_float("rel_tol", rel_tol)

    delta_total = dm_s + dm_r
    net_source = make - burn
    residual_kg = delta_total - net_source
    rel_error = abs(residual_kg) / feed
    passed = math.isfinite(residual_kg) and math.isfinite(rel_error) and rel_error <= tol
    return {
        "passed": passed,
        "residual_kg": residual_kg,
        "rel_error": rel_error,
        "rel_tol": tol,
        "ref_feed_kg": feed,
        "delta_total_kg": delta_total,
        "net_source_kg": net_source,
    }


def detect_shared_flux_mismatch(
    flux_out_strip: float,
    flux_in_reg: float,
    *,
    abs_tol: float = 1e-12,
) -> dict[str, Any]:
    """Verify the stripper-to-regenerator coke mass flux matches identically on both sides."""
    f_out = _require_finite_float("flux_out_strip", flux_out_strip)
    f_in = _require_finite_float("flux_in_reg", flux_in_reg)
    tol = _require_finite_float("abs_tol", abs_tol)
    abs_mismatch = abs(f_out - f_in)
    passed = math.isfinite(abs_mismatch) and abs_mismatch <= tol
    return {
        "passed": passed,
        "mismatch_detected": not passed,
        "abs_mismatch": abs_mismatch,
        "abs_tol": tol,
    }


def check_initial_residual_gate(max_scaled_res: float, *, tol: float = 1e-8) -> dict[str, Any]:
    """Check initial algebraic scaled residual `||g(x0, z0, u0)||_inf <= tol`."""
    res = _require_finite_float("max_scaled_res", max_scaled_res)
    tol_v = _require_finite_float("tol", tol)
    return {
        "passed": res <= tol_v,
        "max_scaled_res": res,
        "tol": tol_v,
    }


def check_c6_median_budget(wall_s: float, *, max_s: float = 720.0) -> dict[str, Any]:
    """Check C6 median wall time for a 2-hour simulation against the 10x real-time budget."""
    wall = _require_finite_float("wall_s", wall_s)
    budget = _require_finite_float("max_s", max_s, allow_zero=False)
    return {
        "passed": wall <= budget,
        "wall_s": wall,
        "max_s": budget,
    }


def check_po17_gate_summary(
    grid_points: int,
    traj_samples: int,
    prefix_samples: int,
    min_rank: int,
    max_cond: float,
    init_failures: int,
) -> dict[str, Any]:
    """Check PO-17 / C5 / C6 summary gates against registered minimum thresholds."""
    gp = _require_nonneg_int("grid_points", grid_points)
    ts = _require_nonneg_int("traj_samples", traj_samples)
    ps = _require_nonneg_int("prefix_samples", prefix_samples)
    mr = _require_nonneg_int("min_rank", min_rank)
    mc = _require_finite_float("max_cond", max_cond, allow_zero=False)
    inf_fail = _require_nonneg_int("init_failures", init_failures)

    failures: list[str] = []
    if gp < 243:
        failures.append(f"grid_points={gp} < 243")
    if ts < 481:
        failures.append(f"traj_samples={ts} < 481")
    if ps < 121:
        failures.append(f"prefix_samples={ps} < 121")
    if mr != 8:
        failures.append(f"min_rank={mr} != 8")
    if mc < 1.0 or mc > 1e8:
        failures.append(f"max_cond={mc!r} outside [1.0, 1e8]")
    if inf_fail != 0:
        failures.append(f"init_failures={inf_fail} != 0")

    return {
        "passed": len(failures) == 0,
        "failures": failures,
        "grid_points": gp,
        "traj_samples": ts,
        "prefix_samples": ps,
        "min_rank": mr,
        "max_cond": mc,
        "init_failures": inf_fail,
    }


def check_fcc_coke_burn_ceiling(
    burn_rate_t_day: float,
    max_feed_t_day: float,
    *,
    max_fraction: float = 0.07,
) -> dict[str, Any]:
    """Check FCC coke burn rate against the maximum fraction of reference feed mass rate."""
    burn = _require_finite_float("burn_rate_t_day", burn_rate_t_day)
    max_feed = _require_finite_float("max_feed_t_day", max_feed_t_day, allow_zero=False)
    frac_cap = _require_finite_float("max_fraction", max_fraction, max_value=1.0)
    ceiling = frac_cap * max_feed
    burn_frac = burn / max_feed
    passed = math.isfinite(ceiling) and math.isfinite(burn_frac) and burn <= ceiling
    return {
        "passed": passed,
        "burn_rate_t_day": burn,
        "ceiling_t_day": ceiling,
        "burn_fraction": burn_frac,
        "max_fraction": frac_cap,
    }


def _metadata_envelope() -> dict[str, str]:
    return {
        "supported_production_boundary": SUPPORTED_PRODUCTION_BOUNDARY,
        "coupled_balance_boundary": COUPLED_BALANCE_BOUNDARY,
        "owner_decision_status": OWNER_DECISION_STATUS,
        "provenance_class": PROVENANCE_DERIVED,
    }


# ---------------------------------------------------------------------------
# V12: Dynamic coupled two-stock FCC coke balance integrator & boundary check
# ---------------------------------------------------------------------------


def _build_coupled_two_stock_dae(
    *,
    flip_coke_burn_sign: bool = False,
    mismatch_shared_flux_kg_s: float = 0.0,
    transient_flux_mismatch_pulse_kg_s: float = 0.0,
    horizon_s: float = 3600.0,
) -> dict[str, Any]:
    """Build the coupled two-stock CasADi Index-1 DAE with quadrature states."""
    import casadi as ca
    import numpy as np

    from generators.fcc_dynamic_dae import (
        FCC_STOICH,
        FccModelParameters,
        SPECIES_NAMES,
        U_NAMES,
        U_NOM,
        X_NAMES,
        X_NOM,
        Z_NAMES,
        Z_NOM,
    )

    p = FccModelParameters()
    r1 = {k: float(v) for k, v in FCC_STOICH["r1"].items()}
    r2 = {k: float(v) for k, v in FCC_STOICH["r2"].items()}

    t_sym = ca.SX.sym("t")
    xs = ca.SX.sym("xs", len(X_NAMES))
    zs = ca.SX.sym("zs", len(Z_NAMES))
    us = ca.SX.sym("us", len(U_NAMES))

    x = xs * ca.DM(X_NOM)
    z = zs * ca.DM(Z_NOM)
    u = us * ca.DM(U_NOM)

    T_rxr, T_reg, C_rc, C_sc, O2_fg, CO_fg, P_rxr, P_reg, T_frac, W_strip = [x[i] for i in range(10)]
    F_cat, CTO, y_vgo, y_nap, y_lpg, y_dg, y_ck, F_wgc = [z[i] for i in range(8)]
    F_oil, u_sv, F_air, T_feed, w_ccr, T_amb, u_fgv, u_wgc = [u[i] for i in range(8)]

    T_rxr_K = T_rxr + 273.15
    T_reg_K = T_reg + 273.15
    T_rxr_ref_K = 525.0 + 273.15
    T_reg_ref_K = 705.0 + 273.15

    # Slide valve hydraulics and riser kinetics (identical to production DAE)
    dP_sv = P_reg - P_rxr + p.dP_head_bar
    dP_sv_pos = 0.5 * (dP_sv + ca.sqrt(dP_sv * dP_sv + 1e-4))
    F_cat_alg = p.k_sv * u_sv * ca.sqrt(dP_sv_pos)
    CTO_alg = F_cat / ca.fmax(1.0, F_oil)

    phi_act = ca.exp(-p.alpha_deact * ca.fmax(0.0, C_rc))
    arr_crack = ca.exp(p.E_crack_R * (1.0 / T_rxr_ref_K - 1.0 / T_rxr_K))
    arr_coke = ca.exp(p.E_coke_R * (1.0 / T_rxr_ref_K - 1.0 / T_rxr_K))

    k_coke_raw = (
        (0.65 + 0.35 * (w_ccr / 0.025))
        * ((CTO / 6.5) ** 0.28)
        * arr_coke
        * (phi_act / math.exp(-p.alpha_deact * 0.0012))
    )
    xi_2 = 0.1405 * (0.72 + 0.28 * k_coke_raw)
    xi_2 = 0.25 * ca.tanh(xi_2 / 0.25) * (0.1405 / (0.25 * math.tanh(0.1405 / 0.25)))

    sev_crack = 10.47 * ((CTO / 6.5) ** 0.65) * arr_crack * (phi_act / math.exp(-p.alpha_deact * 0.0012))
    frac_crack = sev_crack / (1.0 + sev_crack)
    xi_1 = (1.0 - xi_2) * frac_crack

    y_vgo_unr = 1.0 - xi_1 - xi_2
    y_lco_sl = xi_1 * r1["LCO_sl"] + xi_2 * r2["LCO_sl"]
    y_vgo_alg = y_vgo_unr + y_lco_sl
    y_nap_alg = xi_1 * r1["naphtha"]
    y_lpg_alg = xi_1 * r1["lpg"] + xi_2 * r2["lpg"]
    y_dg_alg = xi_1 * r1["drygas"] + xi_2 * r2["drygas"]
    y_ck_alg = xi_2 * r2["coke"]

    F_gas_gen = F_oil * (y_lpg + y_dg)
    F_wgc_alg = 8.2 * (u_wgc / 0.72) * ca.sqrt(ca.fmax(0.2, P_rxr / 2.15))

    g_phys = ca.vertcat(
        F_cat - F_cat_alg,
        CTO - CTO_alg,
        y_vgo - y_vgo_alg,
        y_nap - y_nap_alg,
        y_lpg - y_lpg_alg,
        y_dg - y_dg_alg,
        y_ck - y_ck_alg,
        F_wgc - F_wgc_alg,
    )
    g_scaled = g_phys / ca.DM(Z_NOM)

    # Coupled two-stock coke balance with dynamic stripper holdup W_strip(t)
    # and regenerator holdup M_cat_reg = 165,000 kg connected by ONE shared mass flux each way.
    r_coke_make = F_oil * y_ck
    arr_burn = ca.exp(p.E_burn_R * (1.0 / T_reg_ref_K - 1.0 / T_reg_K))
    F_air_eff = F_air * (298.15 / (T_amb + 273.15)) ** 0.30
    O2_pos = 0.5 * (O2_fg + ca.sqrt(O2_fg * O2_fg + 1e-8))
    r_coke_burn = 0.46807 * p.M_cat_reg_kg * ca.fmax(1e-6, C_rc) * O2_pos * arr_burn

    F_cat_sc = F_cat + 0.012 * (W_strip - NOMINAL_STRIPPER_HOLDUP_KG)
    dW_strip_dt = F_cat - F_cat_sc

    # Smooth zero-integral transient mismatch pulse (0 at t=0 and t=horizon_s) for fault testing
    transient_mismatch = float(transient_flux_mismatch_pulse_kg_s) * ca.sin(
        2.0 * math.pi * t_sym / max(1.0, float(horizon_s))
    )

    # Shared coke mass fluxes coupled directly to F_cat_sc(t) and F_cat(t)
    flux_sr_out = F_cat_sc * C_sc
    flux_sr_in = flux_sr_out + float(mismatch_shared_flux_kg_s) + transient_mismatch
    flux_rs = F_cat * C_rc
    burn_term_reg = r_coke_burn if flip_coke_burn_sign else -r_coke_burn

    dM_strip_dt = r_coke_make + flux_rs - flux_sr_out
    dM_reg_dt = flux_sr_in - flux_rs + burn_term_reg
    # Product rule: d(W_strip * C_sc)/dt = W_strip * dC_sc/dt + C_sc * dW_strip/dt
    dC_sc_dt = (dM_strip_dt - C_sc * dW_strip_dt) / ca.fmax(1.0, W_strip)
    dC_rc_dt = dM_reg_dt / p.M_cat_reg_kg

    # Converter energy balances (identical to production DAE)
    Q_cat_transfer = F_cat * p.cp_cat * (T_reg - T_rxr)
    Q_oil_heat = F_oil * p.cp_oil * (T_rxr - T_feed)
    Q_crack_endo = F_oil * p.dH_crack * (1.0 - y_vgo)
    Q_loss_rxr_eff = 7886.0 + 12.0 * (T_rxr - 525.0)
    dT_rxr_dt = (Q_cat_transfer - Q_oil_heat - Q_crack_endo - Q_loss_rxr_eff) / p.C_riser_kJ_K

    T_air_blower_out = T_amb + 120.0
    Q_coke_rel = r_coke_burn * p.dH_coke_burn
    Q_air_heat = F_air_eff * p.cp_air * (T_reg - T_air_blower_out)
    Q_loss_reg_eff = 3013.0 + 35.0 * (T_reg - 705.0)
    dT_reg_dt = (Q_coke_rel - Q_cat_transfer - Q_air_heat - Q_loss_reg_eff) / p.C_reg_kJ_K

    O2_eq = 0.022 + 0.0045 * (F_air_eff - 26.5) - 0.032 * (r_coke_burn - 2.0389)
    dO2_dt = (O2_eq - O2_fg) / p.tau_O2_s

    CO_eq = 180.0 * ca.exp(-22.0 * (O2_fg - 0.022)) * ca.exp(0.012 * (T_reg - 705.0))
    dCO_dt = (CO_eq - CO_fg) / p.tau_CO_s

    dP_rxr_dt = 0.035 * (F_gas_gen - F_wgc) - (P_rxr - 2.15) / p.tau_P_rxr_s
    F_flue_out = 47.4009 * u_fgv * ca.sqrt(ca.fmax(0.1, P_reg - 1.0))
    F_flue_gen = F_air_eff + r_coke_burn
    dP_reg_dt = 0.022 * (F_flue_gen - F_flue_out) - (P_reg - 2.45) / p.tau_P_reg_s

    T_frac_eq = 128.0 + 0.14 * (T_rxr - 525.0) + 18.0 * (y_nap - 0.47658)
    dT_frac_dt = (T_frac_eq - T_frac) / p.tau_frac_s

    f_phys = ca.vertcat(
        dT_rxr_dt,
        dT_reg_dt,
        dC_rc_dt,
        dC_sc_dt,
        dO2_dt,
        dCO_dt,
        dP_rxr_dt,
        dP_reg_dt,
        dT_frac_dt,
        dW_strip_dt,
    )
    f_scaled = f_phys / ca.DM(X_NOM)

    # Exact IDAS quadratures for integrated mass, coke fluxes, species, and energy
    q_out_kw = Q_oil_heat + Q_crack_endo + Q_loss_rxr_eff + Q_air_heat + Q_loss_reg_eff
    quad = ca.vertcat(
        r_coke_make,
        r_coke_burn,
        flux_sr_out,
        flux_sr_in,
        flux_rs,
        F_oil,
        F_oil * y_vgo_unr,
        F_oil * y_lco_sl,
        F_oil * y_nap_alg,
        F_oil * y_lpg_alg,
        F_oil * y_dg_alg,
        F_oil * y_ck_alg,
        Q_coke_rel,
        q_out_kw,
    )

    flux_fn = ca.Function(
        "coupled_flux_fn",
        [t_sym, xs, zs, us],
        [
            r_coke_make,
            r_coke_burn,
            flux_sr_out,
            flux_sr_in,
            flux_rs,
            Q_coke_rel,
            q_out_kw,
            F_cat,
        ],
    )
    return {
        "t": t_sym,
        "xs": xs,
        "zs": zs,
        "us": us,
        "f_scaled": f_scaled,
        "g_scaled": g_scaled,
        "quad": quad,
        "flux_fn": flux_fn,
        "params": p,
        "species_names": SPECIES_NAMES,
        "flip_coke_burn_sign": flip_coke_burn_sign,
        "mismatch_shared_flux_kg_s": float(mismatch_shared_flux_kg_s),
        "transient_flux_mismatch_pulse_kg_s": float(transient_flux_mismatch_pulse_kg_s),
    }


def _solve_consistent_z(
    b: Mapping[str, Any],
    xs0: Any,
    zs_guess: Any,
    us0: Any,
    *,
    label: str = "consistent_z_init",
) -> tuple[Any, float]:
    """Solve `g(xs0, zs, us0) = 0` for `zs` using CasADi Newton rootfinder and return `(zs, ||g||_inf)`."""
    import casadi as ca
    import numpy as np

    xs_dm = ca.DM(np.asarray(xs0, dtype=float))
    us_dm = ca.DM(np.asarray(us0, dtype=float))
    z_sym = b["zs"]
    g_sub = ca.substitute(
        b["g_scaled"],
        ca.vertcat(b["xs"], b["us"]),
        ca.vertcat(xs_dm, us_dm),
    )
    g_fn = ca.Function(f"{label}_g", [z_sym], [g_sub])
    rf = ca.rootfinder(f"{label}_rf", "newton", g_fn, {"abstol": 1e-13, "error_on_fail": False})
    z_sol = np.asarray(rf(np.asarray(zs_guess, dtype=float)), dtype=float).ravel()
    res_inf = float(np.max(np.abs(np.asarray(g_fn(z_sol), dtype=float).ravel())))
    return z_sol, res_inf


def _integrate_coupled_window(
    cb: Mapping[str, Any],
    xs0: Any,
    zs_guess: Any,
    u_phys: Any,
    horizon_s: float,
    dt_s: float,
    *,
    rtol: float = 1e-9,
    atol: float = 1e-11,
    raise_on_failure: bool = True,
) -> dict[str, Any]:
    """Integrate one coupled two-stock dynamic window and verify all balances."""
    import casadi as ca
    import numpy as np

    from generators.fcc_dynamic_dae import (
        SPECIES_ELEMENT_FRAC,
        SPECIES_NAMES,
        U_NOM,
        X_NOM,
        Z_NOM,
        verify_a7_rational_stoichiometry,
    )

    n_steps = int(round(horizon_s / dt_s))
    if abs(n_steps * dt_s - horizon_s) > 1e-9 or n_steps <= 0:
        raise ValueError(f"horizon_s={horizon_s} must be a positive multiple of dt_s={dt_s}")

    u_vec = np.asarray(u_phys, dtype=float)
    us_vec = u_vec / U_NOM
    xs_cur = np.asarray(xs0, dtype=float).copy()
    zs_cur, init_res_inf = _solve_consistent_z(cb, xs_cur, zs_guess, us_vec, label="v12_init")
    try:
        init_gate = check_initial_residual_gate(init_res_inf, tol=1e-8)
    except ValueError as exc:
        diag = {
            "horizon_s": float(horizon_s),
            "dt_s": float(dt_s),
            "steps": n_steps,
            "init_residual_gate": {"passed": False, "max_scaled_res": None, "tol": 1e-8},
            "coke_stock_conservation_trap": None,
            "energy_rel_error_trap": None,
            "error": str(exc),
        }
        if raise_on_failure:
            raise CokeBalanceError(f"V12 initial residual domain error: {exc}", diagnostic=diag) from exc
        return {
            **diag,
            "passed": False,
            "x_phys": np.full((n_steps + 1, len(X_NOM)), float("nan"), dtype=float),
            "z_phys": np.full((n_steps + 1, len(Z_NOM)), float("nan"), dtype=float),
        }

    dae = {
        "t": cb["t"],
        "x": cb["xs"],
        "z": cb["zs"],
        "p": cb["us"],
        "ode": cb["f_scaled"],
        "alg": cb["g_scaled"],
        "quad": cb["quad"],
    }
    integ = ca.integrator(
        f"fcc_coupled_idas_{int(round(dt_s * 1000))}",
        "idas",
        dae,
        0.0,
        float(dt_s),
        {"reltol": float(rtol), "abstol": float(atol)},
    )

    xs_hist = np.zeros((n_steps + 1, len(X_NOM)), dtype=float)
    zs_hist = np.zeros((n_steps + 1, len(Z_NOM)), dtype=float)
    qf_total = np.zeros(int(cb["quad"].shape[0]), dtype=float)
    xs_hist[0] = xs_cur
    zs_hist[0] = zs_cur

    trap_make = 0.0
    trap_burn = 0.0
    trap_flux_sr_out = 0.0
    trap_flux_sr_in = 0.0
    trap_q_in = 0.0
    trap_q_out = 0.0
    max_flux_mismatch_rate = 0.0

    # Shift time inside each step when transient pulse is active by evaluating flux_fn at t_k
    prev_vals = [float(v) for v in cb["flux_fn"](0.0, xs_cur, zs_cur, us_vec)]
    t_eval_list = [0.0]
    for k in range(n_steps):
        t_k = float(k) * dt_s
        t_kp1 = float(k + 1) * dt_s
        if cb.get("transient_flux_mismatch_pulse_kg_s", 0.0) != 0.0:
            # Compile step-specific time-shifted DAE so IDAS integrates the true pulse over [t_k, t_kp1]
            t_loc = cb["t"]
            step_dae = {
                "t": t_loc,
                "x": cb["xs"],
                "z": cb["zs"],
                "p": cb["us"],
                "ode": ca.substitute(cb["f_scaled"], t_loc, t_loc + t_k),
                "alg": ca.substitute(cb["g_scaled"], t_loc, t_loc + t_k),
                "quad": ca.substitute(cb["quad"], t_loc, t_loc + t_k),
            }
            step_integ = ca.integrator(
                f"fcc_coupled_pulse_{k}",
                "idas",
                step_dae,
                0.0,
                float(dt_s),
                {"reltol": float(rtol), "abstol": float(atol)},
            )
            res = step_integ(x0=xs_cur, z0=zs_cur, p=us_vec)
        else:
            res = integ(x0=xs_cur, z0=zs_cur, p=us_vec)
        xs_cur = np.asarray(res["xf"], dtype=float).ravel()
        zs_cur = np.asarray(res["zf"], dtype=float).ravel()
        qf_total += np.asarray(res["qf"], dtype=float).ravel()
        xs_hist[k + 1] = xs_cur
        zs_hist[k + 1] = zs_cur
        t_eval_list.append(t_kp1)

        cur_vals = [float(v) for v in cb["flux_fn"](t_kp1, xs_cur, zs_cur, us_vec)]
        trap_make += 0.5 * dt_s * (prev_vals[0] + cur_vals[0])
        trap_burn += 0.5 * dt_s * (prev_vals[1] + cur_vals[1])
        trap_flux_sr_out += 0.5 * dt_s * (prev_vals[2] + cur_vals[2])
        trap_flux_sr_in += 0.5 * dt_s * (prev_vals[3] + cur_vals[3])
        trap_q_in += 0.5 * dt_s * (prev_vals[5] + cur_vals[5])
        trap_q_out += 0.5 * dt_s * (prev_vals[6] + cur_vals[6])
        max_flux_mismatch_rate = _nan_propagating_max(
            max_flux_mismatch_rate,
            abs(cur_vals[2] - cur_vals[3]),
            abs(prev_vals[2] - prev_vals[3]),
        )
        prev_vals = cur_vals

    x_phys = xs_hist * X_NOM[None, :]
    int_make, int_burn, int_sr_out, int_sr_in, int_rs, int_feed_oil = [float(qf_total[i]) for i in range(6)]
    sp_masses = np.array([float(qf_total[6 + i]) for i in range(6)], dtype=float)
    int_q_in, int_q_out = float(qf_total[12]), float(qf_total[13])

    try:
        # Use dynamic W_strip(t) (state index 9) coupled to F_cat_sc(t)
        m_strip_0 = coke_stock_mass(float(x_phys[0, 9]), float(x_phys[0, 3]))
        m_strip_f = coke_stock_mass(float(x_phys[-1, 9]), float(x_phys[-1, 3]))
        m_reg_0 = coke_stock_mass(cb["params"].M_cat_reg_kg, float(x_phys[0, 2]))
        m_reg_f = coke_stock_mass(cb["params"].M_cat_reg_kg, float(x_phys[-1, 2]))
        delta_m_strip = m_strip_f - m_strip_0
        delta_m_reg = m_reg_f - m_reg_0

        # Shared-flux match checks: final rate, peak rate across ALL steps, and integrated flux
        flux_check_rate = detect_shared_flux_mismatch(prev_vals[2], prev_vals[3], abs_tol=1e-12)
        flux_check_int = detect_shared_flux_mismatch(int_sr_out, int_sr_in, abs_tol=1e-9)
        flux_check_peak = detect_shared_flux_mismatch(max_flux_mismatch_rate, 0.0, abs_tol=1e-12)

        coke_cons_quad = check_coke_stock_conservation(
            delta_m_strip, delta_m_reg, int_make, int_burn, int_feed_oil, rel_tol=1e-6
        )
        coke_cons_trap = check_coke_stock_conservation(
            delta_m_strip, delta_m_reg, trap_make, trap_burn, int_feed_oil, rel_tol=1e-6
        )
    except ValueError as exc:
        diag = {
            "horizon_s": float(horizon_s),
            "dt_s": float(dt_s),
            "steps": n_steps,
            "init_residual_gate": init_gate,
            "max_flux_mismatch_rate_kg_s": max_flux_mismatch_rate,
            "final_flux_sr_out_kg_s": prev_vals[2],
            "final_flux_sr_in_kg_s": prev_vals[3],
            "int_shared_flux_sr_out_kg": int_sr_out,
            "int_shared_flux_sr_in_kg": int_sr_in,
            "error": str(exc),
        }
        if raise_on_failure:
            raise CokeBalanceError(f"V12 domain/flux error: {exc}", diagnostic=diag) from exc
        return {
            **diag,
            "passed": False,
            "coke_stock_conservation_trap": None,
            "energy_rel_error_trap": None,
            "x_phys": x_phys,
            "z_phys": zs_hist * Z_NOM[None, :],
        }
    # Individual stock closures
    strip_res_kg = delta_m_strip - (int_make + int_rs - int_sr_out)
    reg_res_kg = delta_m_reg - (int_sr_in - int_rs - int_burn)
    strip_rel_err = abs(strip_res_kg) / max(1.0, int_feed_oil)
    reg_rel_err = abs(reg_res_kg) / max(1.0, int_feed_oil)

    # Riser product mass and C/H/S elemental tracking (from exact rational species stoichiometry)
    e_flt = np.array(
        [[float(SPECIES_ELEMENT_FRAC[sp][el]) for sp in SPECIES_NAMES] for el in range(3)],
        dtype=float,
    )
    feed_chs_kg = int_feed_oil * e_flt[:, 0]
    prod_mass_kg = float(np.sum(sp_masses))
    prod_chs_kg = e_flt @ sp_masses
    mass_rel_err = abs(prod_mass_kg - int_feed_oil) / max(1.0, int_feed_oil)
    c_rel_err = float(abs(prod_chs_kg[0] - feed_chs_kg[0]) / max(1.0, feed_chs_kg[0]))
    h_rel_err = float(abs(prod_chs_kg[1] - feed_chs_kg[1]) / max(1.0, feed_chs_kg[1]))
    s_rel_err = float(abs(prod_chs_kg[2] - feed_chs_kg[2]) / max(1.0, feed_chs_kg[2]))

    # Converter energy balance
    delta_u_kj = (
        cb["params"].C_riser_kJ_K * (float(x_phys[-1, 0]) - float(x_phys[0, 0]))
        + cb["params"].C_reg_kJ_K * (float(x_phys[-1, 1]) - float(x_phys[0, 1]))
    )
    energy_rel_err = abs((int_q_in - int_q_out) - delta_u_kj) / max(1.0, abs(int_q_in))
    trap_energy_rel_err = abs((trap_q_in - trap_q_out) - delta_u_kj) / max(1.0, abs(trap_q_in))

    a7 = verify_a7_rational_stoichiometry()
    passed = (
        init_gate["passed"]
        and flux_check_rate["passed"]
        and flux_check_int["passed"]
        and flux_check_peak["passed"]
        and max_flux_mismatch_rate <= 1e-12
        and coke_cons_quad["passed"]
        and strip_rel_err <= 1e-6
        and reg_rel_err <= 1e-6
        and mass_rel_err <= 1e-6
        and c_rel_err <= 1e-6
        and h_rel_err <= 1e-6
        and s_rel_err <= 1e-6
        and energy_rel_err <= 1e-4
        and bool(a7["passed"])
    )

    result = {
        "passed": passed,
        "horizon_s": float(horizon_s),
        "dt_s": float(dt_s),
        "steps": n_steps,
        "init_residual_gate": init_gate,
        "w_strip_initial_kg": float(x_phys[0, 9]),
        "w_strip_final_kg": float(x_phys[-1, 9]),
        "m_strip_coke_initial_kg": m_strip_0,
        "m_strip_coke_final_kg": m_strip_f,
        "m_reg_coke_initial_kg": m_reg_0,
        "m_reg_coke_final_kg": m_reg_f,
        "delta_m_strip_kg": delta_m_strip,
        "delta_m_reg_kg": delta_m_reg,
        "int_coke_make_kg": int_make,
        "int_coke_burn_kg": int_burn,
        "int_shared_flux_sr_out_kg": int_sr_out,
        "int_shared_flux_sr_in_kg": int_sr_in,
        "int_shared_flux_rs_kg": int_rs,
        "int_feed_oil_kg": int_feed_oil,
        "max_flux_mismatch_rate_kg_s": max_flux_mismatch_rate,
        "flux_check_rate": flux_check_rate,
        "flux_check_peak": flux_check_peak,
        "flux_check_integrated": flux_check_int,
        "coke_stock_conservation_quad": coke_cons_quad,
        "coke_stock_conservation_trap": coke_cons_trap,
        "strip_stock_rel_error": strip_rel_err,
        "reg_stock_rel_error": reg_rel_err,
        "riser_mass_rel_error": mass_rel_err,
        "carbon_rel_error": c_rel_err,
        "hydrogen_rel_error": h_rel_err,
        "sulfur_rel_error": s_rel_err,
        "energy_rel_error_quad": energy_rel_err,
        "energy_rel_error_trap": trap_energy_rel_err,
        "a7_exact_stoichiometry_passed": bool(a7["passed"]),
        "x_phys": x_phys,
        "z_phys": zs_hist * Z_NOM[None, :],
    }
    if not passed and raise_on_failure:
        raise CokeBalanceError(
            "V12 coupled two-stock coke balance check failed",
            diagnostic={k: v for k, v in result.items() if k not in {"x_phys", "z_phys"}},
        )
    return result


def run_v12_coupled_coke_balance_check(
    *,
    scenarios: Sequence[CoupledBalanceScenarioSpec] | None = None,
    flip_coke_burn_sign: bool = False,
    mismatch_shared_flux_kg_s: float = 0.0,
    transient_flux_mismatch_pulse_kg_s: float = 0.0,
    raise_on_failure: bool = True,
) -> dict[str, Any]:
    """Run V12 dynamic coupled two-stock verification and compare with unchanged production DAE."""
    import numpy as np

    from generators.fcc_dynamic_dae import (
        U_NOM,
        X_NOM,
        build_fcc_casadi_dae,
        simulate_fcc_trajectory,
        solve_steady_state_mumps,
    )

    if scenarios is None:
        scenarios = (
            CoupledBalanceScenarioSpec(name="steady", delta_u_sv=0.0, horizon_s=3600.0, dt_coarse_s=10.0, dt_fine_s=5.0),
            CoupledBalanceScenarioSpec(name="forward_step", delta_u_sv=0.02, horizon_s=3600.0, dt_coarse_s=10.0, dt_fine_s=5.0),
            CoupledBalanceScenarioSpec(name="reverse_step", delta_u_sv=-0.02, horizon_s=7200.0, dt_coarse_s=10.0, dt_fine_s=5.0),
        )

    prod_dae = build_fcc_casadi_dae()
    ss_nom = solve_steady_state_mumps(U_NOM, dae_bundle=prod_dae)

    scenario_reports: dict[str, Any] = {}
    all_passed = True
    for sc in scenarios:
        cb = _build_coupled_two_stock_dae(
            flip_coke_burn_sign=flip_coke_burn_sign,
            mismatch_shared_flux_kg_s=mismatch_shared_flux_kg_s,
            transient_flux_mismatch_pulse_kg_s=transient_flux_mismatch_pulse_kg_s,
            horizon_s=sc.horizon_s,
        )
        u_sc = U_NOM.copy()
        u_sc[1] = float(U_NOM[1]) + float(sc.delta_u_sv)
        xs_start = ss_nom["xs_ss"].copy()
        if sc.initial_w_strip_kg is not None:
            xs_start[9] = float(sc.initial_w_strip_kg) / float(X_NOM[9])
        coarse = _integrate_coupled_window(
            cb, xs_start, ss_nom["zs_ss"], u_sc, sc.horizon_s, sc.dt_coarse_s, raise_on_failure=raise_on_failure
        )
        fine = _integrate_coupled_window(
            cb, xs_start, ss_nom["zs_ss"], u_sc, sc.horizon_s, sc.dt_fine_s, raise_on_failure=raise_on_failure
        )

        # Grid-refinement check: compare final coupled states on dt=10s vs dt=5s and discrete trap residual
        final_state_rel_diff = float(
            np.max(
                np.abs(fine["x_phys"][-1] - coarse["x_phys"][-1])
                / np.maximum(1.0, np.abs(fine["x_phys"][-1]))
            )
        )
        trap_coke_coarse_obj = coarse.get("coke_stock_conservation_trap")
        trap_coke_fine_obj = fine.get("coke_stock_conservation_trap")
        trap_coke_coarse = trap_coke_coarse_obj["rel_error"] if isinstance(trap_coke_coarse_obj, Mapping) else None
        trap_coke_fine = trap_coke_fine_obj["rel_error"] if isinstance(trap_coke_fine_obj, Mapping) else None
        trap_energy_coarse = coarse.get("energy_rel_error_trap")
        trap_energy_fine = fine.get("energy_rel_error_trap")

        # Compare against unchanged production DAE boundary (`riser_product_stoichiometry_and_converter_energy`)
        n_prod = int(round(sc.horizon_s / sc.dt_coarse_s))
        prod_traj = simulate_fcc_trajectory(
            u_schedule=[u_sc for _ in range(n_prod)],
            dt_seconds=sc.dt_coarse_s,
            x0_scaled=xs_start,
            z0_scaled=ss_nom["zs_ss"],
            rtol=1e-9,
            atol=1e-11,
            dae_bundle=prod_dae,
        )
        delta_c_sc = np.abs(coarse["x_phys"][:, 3] - prod_traj["x_phys"][:, 3])
        delta_t_rxr = np.abs(coarse["x_phys"][:, 0] - prod_traj["x_phys"][:, 0])
        delta_t_reg = np.abs(coarse["x_phys"][:, 1] - prod_traj["x_phys"][:, 1])
        peak_c_sc_diff = float(np.max(delta_c_sc))
        peak_m_strip_diff_kg = float(
            np.max(
                np.abs(
                    coarse["x_phys"][:, 9] * coarse["x_phys"][:, 3]
                    - prod_traj["x_phys"][:, 9] * prod_traj["x_phys"][:, 3]
                )
            )
        )

        refinement_ok = bool(
            trap_coke_coarse is not None
            and trap_coke_fine is not None
            and trap_energy_coarse is not None
            and trap_energy_fine is not None
            and math.isfinite(trap_coke_coarse)
            and math.isfinite(trap_coke_fine)
            and math.isfinite(trap_energy_coarse)
            and math.isfinite(trap_energy_fine)
            and trap_coke_fine <= trap_coke_coarse + 1e-12
            and trap_energy_fine <= trap_energy_coarse + 1e-12
        )
        sc_passed = bool(
            coarse["passed"]
            and fine["passed"]
            and math.isfinite(final_state_rel_diff)
            and final_state_rel_diff <= 1e-6
            and refinement_ok
        )
        all_passed = all_passed and sc_passed
        scenario_reports[sc.name] = {
            "passed": sc_passed,
            "horizon_s": sc.horizon_s,
            "delta_u_sv": sc.delta_u_sv,
            "dt_coarse_s": sc.dt_coarse_s,
            "dt_fine_s": sc.dt_fine_s,
            "coarse": {k: v for k, v in coarse.items() if k not in {"x_phys", "z_phys"}},
            "fine": {k: v for k, v in fine.items() if k not in {"x_phys", "z_phys"}},
            "grid_refinement": {
                "final_state_max_rel_diff": final_state_rel_diff,
                "trap_coke_rel_error_coarse": trap_coke_coarse,
                "trap_coke_rel_error_fine": trap_coke_fine,
                "trap_energy_rel_error_coarse": trap_energy_coarse,
                "trap_energy_rel_error_fine": trap_energy_fine,
                "refined_strictly_better_or_equal": refinement_ok,
            },
            "production_dae_boundary_gap": {
                "production_boundary": SUPPORTED_PRODUCTION_BOUNDARY,
                "coupled_boundary": COUPLED_BALANCE_BOUNDARY,
                "implied_delay_inventory_kg": NOMINAL_F_CAT_KG_S * NOMINAL_TAU_STRIP_S,
                "nominal_stripper_holdup_kg": NOMINAL_STRIPPER_HOLDUP_KG,
                "inventory_ratio_delay_over_holdup": (NOMINAL_F_CAT_KG_S * NOMINAL_TAU_STRIP_S)
                / NOMINAL_STRIPPER_HOLDUP_KG,
                "peak_abs_c_sc_diff": peak_c_sc_diff,
                "peak_abs_m_strip_diff_kg": peak_m_strip_diff_kg,
                "peak_abs_t_rxr_diff_c": float(np.max(delta_t_rxr)),
                "peak_abs_t_reg_diff_c": float(np.max(delta_t_reg)),
            },
        }

    return {
        **_metadata_envelope(),
        "check_id": "V12",
        "passed": all_passed,
        "flip_coke_burn_sign": flip_coke_burn_sign,
        "mismatch_shared_flux_kg_s": float(mismatch_shared_flux_kg_s),
        "transient_flux_mismatch_pulse_kg_s": float(transient_flux_mismatch_pulse_kg_s),
        "scenarios": scenario_reports,
        "implied_delay_inventory_kg": NOMINAL_F_CAT_KG_S * NOMINAL_TAU_STRIP_S,
        "nominal_stripper_holdup_kg": NOMINAL_STRIPPER_HOLDUP_KG,
    }


# ---------------------------------------------------------------------------
# V15: PO-17 / C5 / C6 consistent-state & 3-run timing verifier
# ---------------------------------------------------------------------------


def run_v15_po17_c5_c6_check(
    *,
    drop_last_sample_mutant: bool = False,
    duplicate_equation_mutant: bool = False,
    use_misaligned_init_mutant: bool = False,
    grid_axes: Mapping[str, Sequence[float]] | None = None,
    c6_runs: int = 3,
) -> dict[str, Any]:
    """Run V15 PO-17 / C5 / C6 consistent-state, 243-point grid, 481-sample, and 3-run C6 timing checks."""
    import casadi as ca
    import numpy as np

    from generators.fcc_dynamic_dae import (
        U_NOM,
        Z_NAMES,
        build_fcc_casadi_dae,
        make_idas_integrator,
        simulate_fcc_trajectory,
        solve_steady_state_mumps,
    )

    if c6_runs < 1:
        raise ValueError(f"c6_runs must be >= 1, got {c6_runs}")

    axes = dict(PO17_REGISTERED_GRID_AXES if grid_axes is None else grid_axes)
    b = build_fcc_casadi_dae()
    ss_nom = solve_steady_state_mumps(U_NOM, dae_bundle=b)

    u_step = U_NOM.copy()
    u_step[1] = float(U_NOM[1]) + 0.02
    us_step = u_step / U_NOM

    # 1. Measure misaligned U_NOM z0 residual under u_step (must FAIL gate!)
    g_misaligned = np.asarray(b["rhs_fn"](ss_nom["xs_ss"], ss_nom["zs_ss"], us_step)[1], dtype=float).ravel()
    misaligned_res_inf = float(np.max(np.abs(g_misaligned)))
    misaligned_gate = check_initial_residual_gate(misaligned_res_inf, tol=1e-8)

    # 2. Compute aligned consistent z0 for (x0, u_step)
    if use_misaligned_init_mutant:
        z0_step = ss_nom["zs_ss"].copy()
        aligned_res_inf = misaligned_res_inf
    else:
        z0_step, aligned_res_inf = _solve_consistent_z(
            b, ss_nom["xs_ss"], ss_nom["zs_ss"], us_step, label="v15_u_step"
        )
    init_gate = check_initial_residual_gate(aligned_res_inf, tol=1e-8)

    # 3. Structural rank & Jacobian evaluation (with optional duplicate-equation mutant)
    n_z = len(Z_NAMES)
    if duplicate_equation_mutant:
        g_mut = ca.vertcat(b["g_scaled"][:-1], b["g_scaled"][0])
        J_sym = ca.jacobian(g_mut, b["zs"])
        jac_fn = ca.Function("J_gz_v15_mut", [b["xs"], b["zs"], b["us"]], [J_sym])
    else:
        J_sym = b["J_gz_sym"]
        jac_fn = b["jac_fn"]
    structural_rank = int(ca.sprank(J_sym))

    # 4. 243-point registered 5D grid
    pts = list(
        itertools.product(
            axes["F_oil_kg_s"],
            axes["u_sv"],
            axes["F_air_kg_s"],
            axes["T_feed_c"],
            axes["w_ccr"],
        )
    )
    integ_grid = make_idas_integrator(dt_seconds=600.0, dae_bundle=b, rtol=1e-8, atol=1e-10)
    min_rank = n_z
    max_cond = 0.0
    max_grid_alg_res_inf = 0.0
    max_grid_unaligned_init_res_inf = 0.0
    idas_init_failures = 0
    failure_records: list[dict[str, Any]] = []
    distinct_z: set[tuple[float, ...]] = set()

    for idx, (f_oil, u_sv, f_air, t_feed, w_ccr) in enumerate(pts):
        u_pt = U_NOM.copy()
        u_pt[0], u_pt[1], u_pt[2], u_pt[3], u_pt[4] = f_oil, u_sv, f_air, t_feed, w_ccr
        us_pt = u_pt / U_NOM
        g_unaligned = np.asarray(b["rhs_fn"](ss_nom["xs_ss"], ss_nom["zs_ss"], us_pt)[1], dtype=float).ravel()
        max_grid_unaligned_init_res_inf = _nan_propagating_max(
            max_grid_unaligned_init_res_inf, float(np.max(np.abs(g_unaligned)))
        )
        try:
            res_pt = integ_grid(x0=ss_nom["xs_ss"], z0=ss_nom["zs_ss"], p=us_pt)
            xs_pt = np.asarray(res_pt["xf"], dtype=float).ravel()
            zs_pt = np.asarray(res_pt["zf"], dtype=float).ravel()
        except RuntimeError as exc:
            idas_init_failures += 1
            failure_records.append({"grid_index": idx, "u_pt": [float(v) for v in u_pt], "error": str(exc)})
            xs_pt = ss_nom["xs_ss"]
            zs_pt = ss_nom["zs_ss"]

        g_pt = np.asarray(b["rhs_fn"](xs_pt, zs_pt, us_pt)[1], dtype=float).ravel()
        max_grid_alg_res_inf = _nan_propagating_max(max_grid_alg_res_inf, float(np.max(np.abs(g_pt))))
        distinct_z.add(tuple(np.round(zs_pt, 6).tolist()))
        J = np.asarray(jac_fn(xs_pt, zs_pt, us_pt), dtype=float)
        svals = np.linalg.svd(J, compute_uv=False)
        rank = int(np.sum(svals > 1e-10))
        cond = float(svals[0] / svals[-1]) if svals[-1] > 1e-15 else float("inf")
        min_rank = min(min_rank, rank)
        max_cond = max(max_cond, cond)

    # 5. C5 480-minute trajectory (481 samples) starting from consistent u_step init
    c5_traj = simulate_fcc_trajectory(
        u_schedule=[u_step for _ in range(480)],
        dt_seconds=60.0,
        x0_scaled=ss_nom["xs_ss"],
        z0_scaled=z0_step,
        rtol=1e-8,
        atol=1e-10,
        dae_bundle=b,
    )
    n_traj = len(c5_traj["xs_hist"]) - (1 if drop_last_sample_mutant else 0)
    prefix_samples = min(121, n_traj)
    max_c5_alg_res_inf = 0.0
    for k in range(n_traj):
        g_k = np.asarray(b["rhs_fn"](c5_traj["xs_hist"][k], c5_traj["zs_hist"][k], us_step)[1], dtype=float).ravel()
        max_c5_alg_res_inf = _nan_propagating_max(max_c5_alg_res_inf, float(np.max(np.abs(g_k))))
        J = np.asarray(jac_fn(c5_traj["xs_hist"][k], c5_traj["zs_hist"][k], us_step), dtype=float)
        svals = np.linalg.svd(J, compute_uv=False)
        rank = int(np.sum(svals > 1e-10))
        cond = float(svals[0] / svals[-1]) if svals[-1] > 1e-15 else float("inf")
        min_rank = min(min_rank, rank)
        max_cond = max(max_cond, cond)

    # 6. Independent 2-hour C6 timing runs (3 independent runs, median <= 720 s, exact 121-sample prefix match)
    c6_wall_times: list[float] = []
    c6_sample_counts: list[int] = []
    c6_prefix_max_diffs: list[float] = []
    c6_errors: list[str] = []
    for run_idx in range(c6_runs):
        try:
            t0 = time.perf_counter()
            c6_traj = simulate_fcc_trajectory(
                u_schedule=[u_step for _ in range(120)],
                dt_seconds=60.0,
                x0_scaled=ss_nom["xs_ss"],
                z0_scaled=z0_step,
                rtol=1e-8,
                atol=1e-10,
                dae_bundle=b,
            )
            c6_wall_times.append(time.perf_counter() - t0)
            n_c6 = len(c6_traj["xs_hist"])
            c6_sample_counts.append(n_c6)
            if n_c6 == 121 and len(c5_traj["xs_hist"]) >= 121:
                dx = float(np.max(np.abs(c6_traj["xs_hist"] - c5_traj["xs_hist"][:121])))
                dz = float(np.max(np.abs(c6_traj["zs_hist"] - c5_traj["zs_hist"][:121])))
                c6_prefix_max_diffs.append(_nan_propagating_max(dx, dz))
            else:
                c6_prefix_max_diffs.append(float("inf"))
        except RuntimeError as exc:
            c6_errors.append(f"run_{run_idx}: {exc}")

    c6_prefix_ok = (
        len(c6_sample_counts) == c6_runs
        and all(n == 121 for n in c6_sample_counts)
        and all(math.isfinite(d) and d <= 1e-8 for d in c6_prefix_max_diffs)
    )
    median_wall_s = float(statistics.median(c6_wall_times)) if c6_wall_times else float("inf")
    c6_budget = (
        check_c6_median_budget(median_wall_s, max_s=720.0)
        if math.isfinite(median_wall_s)
        else {"passed": False, "wall_s": None, "max_s": 720.0}
    )

    po17_gate = check_po17_gate_summary(
        grid_points=len(pts),
        traj_samples=n_traj,
        prefix_samples=prefix_samples,
        min_rank=min_rank,
        max_cond=max_cond if math.isfinite(max_cond) else 1e12,
        init_failures=idas_init_failures,
    )
    passed = (
        init_gate["passed"]
        and (not misaligned_gate["passed"])
        and max_c5_alg_res_inf <= 1e-8
        and max_grid_alg_res_inf <= 1e-8
        and structural_rank == n_z
        and len(distinct_z) == len(pts)
        and po17_gate["passed"]
        and len(c6_wall_times) >= 3
        and c6_prefix_ok
        and c6_budget["passed"]
        and len(c6_errors) == 0
    )

    return {
        **_metadata_envelope(),
        "check_id": "V15",
        "passed": passed,
        "aligned_init_gate": init_gate,
        "misaligned_u_nom_init_gate": misaligned_gate,
        "max_c5_alg_res_inf": max_c5_alg_res_inf,
        "max_grid_alg_res_inf": max_grid_alg_res_inf,
        "max_grid_unaligned_init_res_inf": max_grid_unaligned_init_res_inf,
        "expected_rank": n_z,
        "structural_rank_sprank": structural_rank,
        "distinct_consistent_operating_points": len(distinct_z),
        "po17_gate_summary": po17_gate,
        "failure_records": failure_records,
        "c6_wall_times_s": c6_wall_times,
        "c6_sample_counts": c6_sample_counts,
        "c6_prefix_max_diffs": c6_prefix_max_diffs,
        "c6_prefix_ok": c6_prefix_ok,
        "c6_median_wall_s": median_wall_s if math.isfinite(median_wall_s) else None,
        "c6_median_budget": c6_budget,
        "c6_errors": c6_errors,
        "mutants": {
            "drop_last_sample_mutant": drop_last_sample_mutant,
            "duplicate_equation_mutant": duplicate_equation_mutant,
            "use_misaligned_init_mutant": use_misaligned_init_mutant,
        },
    }


# ---------------------------------------------------------------------------
# V23: Independent 108-case EQ-06 FCC envelope cross-check
# ---------------------------------------------------------------------------


def run_v23_eq06_envelope_check(
    *,
    feed_t_per_day: float | None = None,
    max_feed_bbl_per_day: float = 30000.0,
    feed_sg_60_60: float = 0.910,
    max_coke_fraction: float = 0.07,
    flip_rate_sign_mutant: bool = False,
    coke_ceiling_mutant: bool = False,
    heat_deficit_mutant: bool = False,
) -> dict[str, Any]:
    """Cross-check the 108-case EQ-06 FCC envelope directly via `generators/equations.py:fcc_evaluate`."""
    from generators.equations import (
        FCC_WP1_CALIBRATED_KINETICS,
        fcc_evaluate,
        volume_bbl_to_mass_kg,
    )

    max_feed_t_day = volume_bbl_to_mass_kg(max_feed_bbl_per_day, feed_sg_60_60) / 1000.0
    actual_feed_t_day = max_feed_t_day if feed_t_per_day is None else _require_finite_float(
        "feed_t_per_day", feed_t_per_day, allow_zero=False
    )
    effective_max_coke_frac = 0.02 if coke_ceiling_mutant else max_coke_fraction
    kinetics = None
    if flip_rate_sign_mutant:
        kinetics = dict(FCC_WP1_CALIBRATED_KINETICS)
        for key in ("k1", "k2", "k3", "k4"):
            kinetics[key] = -float(kinetics[key])

    cases: list[dict[str, Any]] = []
    feasible_count = 0
    heat_feasible_count = 0
    heat_deficit_count = 0
    coke_violation_count = 0
    lump_failures: list[dict[str, Any]] = []
    energy_failures: list[dict[str, Any]] = []
    coke_ceiling_violations: list[dict[str, Any]] = []
    feasibility_mismatches: list[dict[str, Any]] = []
    slack_boundary_notes: list[dict[str, Any]] = []

    for t_rxr, t_regen, cto, w_ccr in itertools.product(V23_T_RXR_C, V23_T_REGEN_C, V23_CTO, V23_W_CCR):
        res = fcc_evaluate(
            feed_t_per_day=actual_feed_t_day,
            w_ccr_feed=w_ccr,
            t_rxr_c=t_rxr,
            t_regen_c=t_regen,
            cat_to_oil=cto,
            max_feed_bbl_per_day=max_feed_bbl_per_day,
            feed_sg_60_60=feed_sg_60_60,
            kinetics=kinetics,
        )
        lumps = res["lumps"]
        y_vals = [float(lumps["y_A"]), float(lumps["y_B"]), float(lumps["y_C"]), float(lumps["y_D"])]
        lumps_nonneg = all(math.isfinite(y) and y >= -1e-12 for y in y_vals) and all(y >= 0.0 for y in y_vals)
        lump_sum_err = abs(sum(y_vals) - 1.0)
        lumps_ok = lumps_nonneg and lump_sum_err <= 1e-9

        # Independently recompute EQ-06 converter heat balance from inputs and lump yield y_D
        # (never trusting res["q_rxr_needed_kw"] or res["q_coke_release_kw"] directly).
        m_feed_kg_s = actual_feed_t_day * 1000.0 / 86400.0
        m_coke_indep_kg_s = actual_feed_t_day * float(lumps["y_D"]) * 1000.0 / 86400.0
        m_cat_indep_kg_s = cto * m_feed_kg_s
        q_needed_indep_kw = m_cat_indep_kg_s * 1.15 * (t_regen - t_rxr) + (50000.0 if heat_deficit_mutant else 0.0)
        q_release_indep_kw = m_coke_indep_kg_s * 34500.0
        q_surplus_indep_kw = q_release_indep_kw - q_needed_indep_kw
        heat_ok = math.isfinite(q_surplus_indep_kw) and q_surplus_indep_kw >= -1e-6

        q_needed_rel_diff = abs(float(res["q_rxr_needed_kw"]) - q_needed_indep_kw) / max(1.0, abs(q_needed_indep_kw))
        q_release_rel_diff = abs(float(res["q_coke_release_kw"]) - q_release_indep_kw) / max(1.0, abs(q_release_indep_kw))
        q_surplus_rel_diff = abs(float(res["q_flue_and_loss_kw"]) - q_surplus_indep_kw) / max(1.0, abs(q_release_indep_kw))
        energy_rel_err = _nan_propagating_max(q_needed_rel_diff, q_release_rel_diff, q_surplus_rel_diff)

        burn_rate = float(res["streams_t_per_day"]["coke_burned"])
        expected_burn_rate = actual_feed_t_day * float(lumps["y_D"])
        coke_burn_rel_diff = abs(burn_rate - expected_burn_rate) / max(1.0, abs(expected_burn_rate))
        try:
            coke_check = check_fcc_coke_burn_ceiling(
                burn_rate, max_feed_t_day, max_fraction=effective_max_coke_frac
            )
        except ValueError as exc:
            coke_check = {
                "passed": False,
                "burn_rate_t_day": burn_rate,
                "ceiling_t_day": effective_max_coke_frac * max_feed_t_day,
                "burn_fraction": float("nan"),
                "max_fraction": effective_max_coke_frac,
                "error": str(exc),
            }

        if heat_ok:
            heat_feasible_count += 1
        else:
            heat_deficit_count += 1

        # Independently check energy balance and coke burn consistency on ALL 108 cases (including heat deficits)
        if (not math.isfinite(energy_rel_err)) or energy_rel_err > 1e-4:
            energy_failures.append(
                {
                    "t_rxr": t_rxr,
                    "t_regen": t_regen,
                    "cto": cto,
                    "w_ccr": w_ccr,
                    "energy_rel_err": energy_rel_err,
                    "q_needed_rel_diff": q_needed_rel_diff,
                    "q_release_rel_diff": q_release_rel_diff,
                    "q_surplus_rel_diff": q_surplus_rel_diff,
                }
            )
        if (not heat_deficit_mutant) and (bool(res["heat_balance_feasible"]) != heat_ok):
            feasibility_mismatches.append(
                {
                    "t_rxr": t_rxr,
                    "t_regen": t_regen,
                    "cto": cto,
                    "w_ccr": w_ccr,
                    "kind": "heat_balance_feasible_mismatch",
                    "res_heat_balance_feasible": bool(res["heat_balance_feasible"]),
                    "indep_heat_ok": heat_ok,
                }
            )
        if (not math.isfinite(coke_burn_rel_diff)) or coke_burn_rel_diff > 1e-9:
            feasibility_mismatches.append(
                {
                    "t_rxr": t_rxr,
                    "t_regen": t_regen,
                    "cto": cto,
                    "w_ccr": w_ccr,
                    "kind": "coke_burned_mass_mismatch",
                    "coke_burn_t_day": burn_rate,
                    "expected_burn_t_day": expected_burn_rate,
                    "rel_diff": coke_burn_rel_diff,
                }
            )

        if not lumps_ok:
            lump_failures.append(
                {
                    "t_rxr": t_rxr,
                    "t_regen": t_regen,
                    "cto": cto,
                    "w_ccr": w_ccr,
                    "lumps": y_vals,
                    "sum_err": lump_sum_err,
                }
            )
        if not coke_check["passed"]:
            coke_violation_count += 1
            coke_ceiling_violations.append(
                {
                    "t_rxr": t_rxr,
                    "t_regen": t_regen,
                    "cto": cto,
                    "w_ccr": w_ccr,
                    "burn_rate_t_day": burn_rate,
                    "ceiling_t_day": coke_check["ceiling_t_day"],
                }
            )

        # Cross-check res["feasible"] against independent (heat_ok and coke_check["passed"])
        indep_feasible = (actual_feed_t_day <= max_feed_t_day + 1e-9) and heat_ok and coke_check["passed"]
        if bool(res["feasible"]) != indep_feasible and abs(effective_max_coke_frac - 0.07) <= 1e-12 and not heat_deficit_mutant:
            # Check for known 1e-9 slack difference in equations.py:813
            coke_gap = burn_rate - coke_check["ceiling_t_day"]
            if 0.0 < coke_gap <= 1e-9 and heat_ok:
                slack_boundary_notes.append(
                    {"t_rxr": t_rxr, "t_regen": t_regen, "cto": cto, "w_ccr": w_ccr, "coke_gap_t_day": coke_gap}
                )
            else:
                feasibility_mismatches.append(
                    {
                        "t_rxr": t_rxr,
                        "t_regen": t_regen,
                        "cto": cto,
                        "w_ccr": w_ccr,
                        "res_feasible": bool(res["feasible"]),
                        "indep_feasible": indep_feasible,
                        "heat_ok": heat_ok,
                        "coke_ok": coke_check["passed"],
                    }
                )

        case_feasible = bool(res["feasible"]) and heat_ok and coke_check["passed"] and lumps_ok
        if case_feasible:
            feasible_count += 1

        cases.append(
            {
                "t_rxr_c": t_rxr,
                "t_regen_c": t_regen,
                "cto": cto,
                "w_ccr": w_ccr,
                "feasible": case_feasible,
                "res_feasible": bool(res["feasible"]),
                "heat_balance_feasible": heat_ok,
                "coke_ceiling_passed": coke_check["passed"],
                "lumps_ok": lumps_ok,
                "lump_sum_err": lump_sum_err,
                "energy_rel_err": energy_rel_err,
                "coke_burn_t_day": burn_rate,
                "coke_fraction": coke_check["burn_fraction"],
            }
        )

    # Compute baseline coke burn and heat balance at the nominal center point
    # (522.5 C, 705.0 C, CTO=6.5, w_ccr=0.0) — without inspecting mutant flags.
    nominal_case = next(
        c
        for c in cases
        if c["t_rxr_c"] == 522.5 and c["t_regen_c"] == 705.0 and c["cto"] == 6.5 and c["w_ccr"] == 0.0
    )

    passed = (
        len(cases) == 108
        and len(lump_failures) == 0
        and len(energy_failures) == 0
        and len(feasibility_mismatches) == 0
        and heat_feasible_count > 0
        and feasible_count > 0
        and nominal_case["feasible"]
        and nominal_case["heat_balance_feasible"]
        and nominal_case["coke_ceiling_passed"]
        and nominal_case["lumps_ok"]
    )

    return {
        **_metadata_envelope(),
        "check_id": "V23",
        "passed": passed,
        "cases_total": len(cases),
        "feasible_count": feasible_count,
        "infeasible_count": len(cases) - feasible_count,
        "heat_feasible_count": heat_feasible_count,
        "heat_deficit_count": heat_deficit_count,
        "coke_violation_count": coke_violation_count,
        "feed_t_day": actual_feed_t_day,
        "max_feed_bbl_per_day": max_feed_bbl_per_day,
        "max_feed_t_day": max_feed_t_day,
        "max_coke_fraction": effective_max_coke_frac,
        "lump_failures": lump_failures,
        "energy_failures": energy_failures,
        "coke_ceiling_violations": coke_ceiling_violations,
        "feasibility_mismatches": feasibility_mismatches,
        "slack_boundary_notes": slack_boundary_notes,
        "cases": cases,
        "mutants": {
            "flip_rate_sign_mutant": flip_rate_sign_mutant,
            "coke_ceiling_mutant": coke_ceiling_mutant,
            "heat_deficit_mutant": heat_deficit_mutant,
        },
    }
