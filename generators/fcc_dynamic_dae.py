#!/usr/bin/env python3
"""Dynamic Fluid Catalytic Cracking (FCC) Complex — Reduced-Order Index-1 DAE in CasADi + SUNDIALS IDAS (WM-2).

Governing authorities: ADR-0070 (PYTHON_CASADI_IDAS, MUMPS-only Ipopt), ADR-0071 (A3-A7, B3, C5-C6, PO-16..PO-18),
and ADR-0073 (honest model scope and PO-16..PO-18 status).
Zero paid, MATLAB, AGPL, GPL, or HSL linear-solver dependencies:
- Integrator: CasADi + SUNDIALS IDAS (BSD-3), scaled O(1) variables, rtol=1e-8, atol=1e-10 (A3).
- Steady-state solver: CasADi + Ipopt with `ipopt.linear_solver = "mumps"` only (verified via Ipopt convergence status).

Reduced-order physical scope (10 differential states, 8 algebraic variables):
- Lumped algebraic riser with two exact rational C/H/S-conserving reaction channels (`A7`: E*nu == 0 in
  exact Fraction arithmetic; `A4`: integrated mass, C, H, and S closure <= 1e-6, energy closure <= 1e-4).
- Single-bed regenerator thermal & Weisz-Goodwin coke burn-off balance coupled to riser heat transfer.
- Standpipe/regenerated-catalyst slide-valve hydraulics driving catalyst circulation and cat-to-oil ratio.
- First-order lags to equilibrium correlations for flue-gas O2, dilute-phase CO, and main-fractionator
  overhead pumparound temperature; pressure relaxation around nominal setpoints; decoupled stripper catalyst
  holdup; linear wet-gas compressor flow (no trayed fractionator flash or compressor surge curve yet).
"""
from __future__ import annotations

from fractions import Fraction
import importlib.util
import itertools
import math
import time
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import casadi as ca
import numpy as np
from scipy.optimize import curve_fit

from generators.realism_skin import LowDPOverrideSelector, VelocityPIDController, verify_elemental_stoichiometry


# Versioned nominal scaling constants (all scaled states/algebraics are O(1), ADR-0071 A3)
X_NAMES: tuple[str, ...] = (
    "T_rxr_c",
    "T_reg_c",
    "C_rc",
    "C_sc",
    "O2_fg",
    "CO_fg_ppmv",
    "P_rxr_barg",
    "P_reg_barg",
    "T_frac_top_c",
    "W_cat_strip_kg",
)
X_NOM = np.array([525.0, 705.0, 0.0012, 0.0094, 0.022, 180.0, 2.15, 2.45, 128.0, 14000.0], dtype=float)

Z_NAMES: tuple[str, ...] = (
    "F_cat_kg_s",
    "CTO",
    "y_VGO",
    "y_naphtha",
    "y_lpg",
    "y_drygas",
    "y_coke",
    "F_wgc_kg_s",
)
Z_NOM = np.array([250.0, 6.5, 0.2646, 0.4766, 0.1647, 0.0412, 0.0530, 8.2], dtype=float)

U_NAMES: tuple[str, ...] = (
    "F_oil_kg_s",
    "u_sv",
    "F_air_kg_s",
    "T_feed_c",
    "w_ccr",
    "T_amb_c",
    "u_fgv",
    "u_wgc",
)
U_NOM = np.array([38.4637, 0.50, 26.5, 225.0, 0.025, 25.0, 0.50, 0.72], dtype=float)

# Exact rational elemental wt fractions (C, H, S; sum = 1 per species) for 6 chemical species:
# [VGO_feed, aromatic_LCO_slurry, naphtha, lpg, drygas_H2S, coke].
# Unreacted VGO and cracked aromatic LCO+slurry both exit in the heavy cycle oil lump (y_VGO = y_unr + y_lco_sl).
SPECIES_NAMES: tuple[str, ...] = ("VGO", "LCO_sl", "naphtha", "lpg", "drygas", "coke")
SPECIES_ELEMENT_FRAC: dict[str, tuple[Fraction, Fraction, Fraction]] = {
    "VGO": (Fraction(8580, 10000), Fraction(1220, 10000), Fraction(200, 10000)),
    "LCO_sl": (Fraction(8900, 10000), Fraction(600, 10000), Fraction(500, 10000)),
    "naphtha": (Fraction(8680, 10000), Fraction(1300, 10000), Fraction(20, 10000)),
    "lpg": (Fraction(8240, 10000), Fraction(1755, 10000), Fraction(5, 10000)),
    "drygas": (Fraction(6800, 10000), Fraction(1700, 10000), Fraction(1500, 10000)),
    "coke": (Fraction(9150, 10000), Fraction(650, 10000), Fraction(200, 10000)),
}


def _solve_exact_3x3_fraction(
    a_mat: Sequence[Sequence[Fraction]],
    b_vec: Sequence[Fraction],
) -> tuple[Fraction, Fraction, Fraction]:
    """Exact Gaussian elimination in `fractions.Fraction` for 3-element (C, H, S) stoichiometry."""
    m = [list(a_mat[i]) + [b_vec[i]] for i in range(3)]
    for col in range(3):
        piv = next(r for r in range(col, 3) if m[r][col] != 0)
        m[col], m[piv] = m[piv], m[col]
        div = m[col][col]
        m[col] = [x / div for x in m[col]]
        for r in range(3):
            if r != col:
                fac = m[r][col]
                m[r] = [m[r][c] - fac * m[col][c] for c in range(4)]
    return (m[0][3], m[1][3], m[2][3])


def _build_exact_rational_stoichiometry() -> dict[str, Any]:
    """Construct two positive rational cracking/coking reaction channels satisfying E * nu == 0 exactly (A7)."""
    e = SPECIES_ELEMENT_FRAC
    # Reaction 1 (primary cracking): 1 VGO -> a_nap*naphtha + a_lpg*lpg + a_dg*drygas + a_lco*LCO_sl
    a_lpg = Fraction(12, 100)
    a_nap, a_dg, a_lco = _solve_exact_3x3_fraction(
        [[e["naphtha"][k], e["drygas"][k], e["LCO_sl"][k]] for k in range(3)],
        [e["VGO"][k] - a_lpg * e["lpg"][k] for k in range(3)],
    )
    # Reaction 2 (coking): 1 VGO -> b_ck*coke + b_lpg*lpg + b_dg*drygas + b_lco*LCO_sl
    b_lco = Fraction(10, 100)
    b_ck, b_lpg, b_dg = _solve_exact_3x3_fraction(
        [[e["coke"][k], e["lpg"][k], e["drygas"][k]] for k in range(3)],
        [e["VGO"][k] - b_lco * e["LCO_sl"][k] for k in range(3)],
    )

    # Columns correspond to SPECIES_NAMES = (VGO, LCO_sl, naphtha, lpg, drygas, coke)
    e_matrix = [[e[sp][k] for sp in SPECIES_NAMES] for k in range(3)]
    nu_matrix = [
        [Fraction(-1), Fraction(-1)],
        [a_lco, b_lco],
        [a_nap, Fraction(0)],
        [a_lpg, b_lpg],
        [a_dg, b_dg],
        [Fraction(0), b_ck],
    ]
    return {
        "e_matrix": e_matrix,
        "nu_matrix": nu_matrix,
        "r1": {"naphtha": a_nap, "lpg": a_lpg, "drygas": a_dg, "LCO_sl": a_lco},
        "r2": {"coke": b_ck, "lpg": b_lpg, "drygas": b_dg, "LCO_sl": b_lco},
    }


FCC_STOICH = _build_exact_rational_stoichiometry()


def verify_a7_rational_stoichiometry() -> dict[str, Any]:
    """ADR-0071 A7: Verify E * nu == 0 identically in exact rational arithmetic across C, H, S, and mass."""
    stoich_res = verify_elemental_stoichiometry(FCC_STOICH["e_matrix"], FCC_STOICH["nu_matrix"])
    mass_sums = [sum(FCC_STOICH["nu_matrix"][i][r] for i in range(len(SPECIES_NAMES))) for r in range(2)]
    all_products_positive = all(v > 0 for v in FCC_STOICH["r1"].values()) and all(
        v > 0 for v in FCC_STOICH["r2"].values()
    )
    passed = bool(stoich_res["passed"]) and all(ms == 0 for ms in mass_sums) and all_products_positive
    return {
        "passed": passed,
        "exact_rational_mode": bool(stoich_res.get("exact_rational", True)),
        "exact_rational_residuals": stoich_res.get("residuals", []),
        "reaction_mass_sums": [str(ms) for ms in mass_sums],
        "all_product_coefficients_positive": all_products_positive,
    }


@dataclass(frozen=True)
class FccModelParameters:
    """Calibrated mechanistic parameters anchored to Slice 1 nominal yields and APMonitor dynamics."""

    cp_cat: float = 1.15            # kJ/(kg*K)
    cp_oil: float = 2.60            # kJ/(kg*K)
    cp_air: float = 1.05            # kJ/(kg*K)
    dH_crack: float = 490.0         # kJ/kg converted VGO (endothermic)
    dH_coke_burn: float = 34500.0   # kJ/kg coke burned (exothermic, ~70.3 MW at 2.04 kg/s)
    C_riser_kJ_K: float = 100000.0  # effective riser + disengager + cyclone thermal mass (~2.2 min fast leg)
    C_reg_kJ_K: float = 220000.0    # effective regenerator dense-bed + refractory mass (~85 min slow leg)
    M_cat_reg_kg: float = 165000.0  # regenerator dense-bed catalyst inventory
    tau_strip_s: float = 95.0       # stripper catalyst residence time
    tau_O2_s: float = 360.0         # flue-gas O2 residence + analyzer response
    tau_CO_s: float = 240.0         # dilute-phase CO kinetics time scale
    tau_P_rxr_s: float = 45.0       # reactor vapor holdup pressure lag
    tau_P_reg_s: float = 55.0       # regenerator vapor holdup pressure lag
    tau_frac_s: float = 1080.0      # main fractionator overhead pumparound thermal lag (18 min)
    k_sv: float = 500.0             # regenerated catalyst slide valve conductance (kg/s at dP=1 bar)
    dP_head_bar: float = 0.70       # standpipe hydrostatic catalyst head (bar)
    E_crack_R: float = 6800.0       # K, effective riser cracking activation temperature
    E_coke_R: float = 5200.0        # K, catalytic coke formation activation temperature
    E_burn_R: float = 14500.0       # K, Weisz-Goodwin coke combustion activation temperature
    alpha_deact: float = 22.0       # catalyst carbon deactivation coefficient


def build_fcc_casadi_dae(params: FccModelParameters | None = None) -> dict[str, Any]:
    """Construct the scaled symbolic CasADi Index-1 DAE (`x_dot = f(x,z,u)`, `0 = g(x,z,u)`)."""
    p = params or FccModelParameters()
    r1 = {k: float(v) for k, v in FCC_STOICH["r1"].items()}
    r2 = {k: float(v) for k, v in FCC_STOICH["r2"].items()}

    xs = ca.SX.sym("xs", len(X_NAMES))
    zs = ca.SX.sym("zs", len(Z_NAMES))
    us = ca.SX.sym("us", len(U_NAMES))

    # Unscale to physical SI/process units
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

    # 1. Regenerated catalyst standpipe + slide-valve hydraulics (smooth positive dP)
    dP_sv = P_reg - P_rxr + p.dP_head_bar
    dP_sv_pos = 0.5 * (dP_sv + ca.sqrt(dP_sv * dP_sv + 1e-4))
    F_cat_alg = p.k_sv * u_sv * ca.sqrt(dP_sv_pos)
    CTO_alg = F_cat / ca.fmax(1.0, F_oil)

    # 2. Riser cracking & coking reaction extents (xi_1, xi_2) on exact rational C/H/S-conserving stoichiometry
    phi_act = ca.exp(-p.alpha_deact * ca.fmax(0.0, C_rc))
    arr_crack = ca.exp(p.E_crack_R * (1.0 / T_rxr_ref_K - 1.0 / T_rxr_K))
    arr_coke = ca.exp(p.E_coke_R * (1.0 / T_rxr_ref_K - 1.0 / T_rxr_K))

    # Nominal targets: xi_1_nom = 0.7845 -> y_nap = 0.4766; xi_2_nom = 0.1405 -> y_ck = 0.0530
    # Langmuir-Hinshelwood adsorption damping keeps positive thermal feedback loop gain L in [0.41, 0.60]
    k_coke_raw = (0.65 + 0.35 * (w_ccr / 0.025)) * ((CTO / 6.5) ** 0.28) * arr_coke * (phi_act / math.exp(-p.alpha_deact * 0.0012))
    xi_2 = 0.1405 * (0.72 + 0.28 * k_coke_raw)
    xi_2 = 0.25 * ca.tanh(xi_2 / 0.25) * (0.1405 / (0.25 * math.tanh(0.1405 / 0.25)))

    sev_crack = 10.47 * ((CTO / 6.5) ** 0.65) * arr_crack * (phi_act / math.exp(-p.alpha_deact * 0.0012))
    frac_crack = sev_crack / (1.0 + sev_crack)
    xi_1 = (1.0 - xi_2) * frac_crack

    # Exact linear combination of rational reaction channels R1 & R2 (guarantees mass, C, H, S closure == 0!)
    y_vgo_unr = 1.0 - xi_1 - xi_2
    y_lco_sl = xi_1 * r1["LCO_sl"] + xi_2 * r2["LCO_sl"]
    y_vgo_alg = y_vgo_unr + y_lco_sl
    y_nap_alg = xi_1 * r1["naphtha"]
    y_lpg_alg = xi_1 * r1["lpg"] + xi_2 * r2["lpg"]
    y_dg_alg = xi_1 * r1["drygas"] + xi_2 * r2["drygas"]
    y_ck_alg = xi_2 * r2["coke"]

    # 3. Wet gas compressor suction flow (linearized valve/pressure conductance; no surge limit)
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

    # 4. Differential equations f(x, z, u)
    r_coke_make = F_oil * y_ck
    C_sc_eq = C_rc + r_coke_make / ca.fmax(10.0, F_cat)
    dC_sc_dt = (C_sc_eq - C_sc) / p.tau_strip_s

    arr_burn = ca.exp(p.E_burn_R * (1.0 / T_reg_ref_K - 1.0 / T_reg_K))
    F_air_eff = F_air * (298.15 / (T_amb + 273.15)) ** 0.30
    O2_pos = 0.5 * (O2_fg + ca.sqrt(O2_fg * O2_fg + 1e-8))
    r_coke_burn = 0.46807 * p.M_cat_reg_kg * ca.fmax(1e-6, C_rc) * O2_pos * arr_burn
    dC_rc_dt = (F_cat * (C_sc - C_rc) - r_coke_burn) / p.M_cat_reg_kg

    # Riser + disengager energy balance (fast leg ~2.2 min)
    Q_cat_transfer = F_cat * p.cp_cat * (T_reg - T_rxr)
    Q_oil_heat = F_oil * p.cp_oil * (T_rxr - T_feed)
    Q_crack_endo = F_oil * p.dH_crack * (1.0 - y_vgo)
    Q_loss_rxr_eff = 7886.0 + 12.0 * (T_rxr - 525.0)
    dT_rxr_dt = (Q_cat_transfer - Q_oil_heat - Q_crack_endo - Q_loss_rxr_eff) / p.C_riser_kJ_K

    # Single-bed regenerator energy balance (slow leg ~85 min)
    T_air_blower_out = T_amb + 120.0
    Q_coke_rel = r_coke_burn * p.dH_coke_burn
    Q_air_heat = F_air_eff * p.cp_air * (T_reg - T_air_blower_out)
    Q_loss_reg_eff = 3013.0 + 35.0 * (T_reg - 705.0)
    dT_reg_dt = (Q_coke_rel - Q_cat_transfer - Q_air_heat - Q_loss_reg_eff) / p.C_reg_kJ_K

    # First-order lags to equilibrium correlations for O2, CO, and fractionator overhead temperature
    O2_eq = 0.022 + 0.0045 * (F_air_eff - 26.5) - 0.032 * (r_coke_burn - 2.0389)
    dO2_dt = (O2_eq - O2_fg) / p.tau_O2_s

    CO_eq = 180.0 * ca.exp(-22.0 * (O2_fg - 0.022)) * ca.exp(0.012 * (T_reg - 705.0))
    dCO_dt = (CO_eq - CO_fg) / p.tau_CO_s

    # Pressure relaxation around nominal setpoints
    dP_rxr_dt = 0.035 * (F_gas_gen - F_wgc) - (P_rxr - 2.15) / p.tau_P_rxr_s
    F_flue_out = 47.4009 * u_fgv * ca.sqrt(ca.fmax(0.1, P_reg - 1.0))
    F_flue_gen = F_air_eff + r_coke_burn
    dP_reg_dt = 0.022 * (F_flue_gen - F_flue_out) - (P_reg - 2.45) / p.tau_P_reg_s

    T_frac_eq = 128.0 + 0.14 * (T_rxr - 525.0) + 18.0 * (y_nap - 0.47658)
    dT_frac_dt = (T_frac_eq - T_frac) / p.tau_frac_s

    # Decoupled self-regulating stripper catalyst holdup
    F_cat_sc = F_cat + 0.012 * (W_strip - 14000.0)
    dW_strip_dt = F_cat - F_cat_sc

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

    J_gz = ca.jacobian(g_scaled, zs)
    jac_fn = ca.Function("J_gz", [xs, zs, us], [J_gz])
    alg_eval_fn = ca.Function(
        "fcc_alg_eval",
        [xs, zs, us],
        [
            ca.vertcat(F_cat_alg, CTO_alg, y_vgo_alg, y_nap_alg, y_lpg_alg, y_dg_alg, y_ck_alg, F_wgc_alg) / ca.DM(Z_NOM),
            y_vgo_unr,
            y_lco_sl,
        ],
    )
    rhs_fn = ca.Function("fcc_rhs", [xs, zs, us], [f_scaled, g_scaled, r_coke_burn, Q_coke_rel, Q_cat_transfer])
    species_fn = ca.Function(
        "fcc_species",
        [xs, zs, us],
        [ca.vertcat(y_vgo_unr, y_lco_sl, y_nap_alg, y_lpg_alg, y_dg_alg, y_ck_alg)],
    )

    return {
        "xs": xs,
        "zs": zs,
        "us": us,
        "f_scaled": f_scaled,
        "g_scaled": g_scaled,
        "J_gz_sym": J_gz,
        "jac_fn": jac_fn,
        "alg_eval_fn": alg_eval_fn,
        "rhs_fn": rhs_fn,
        "species_fn": species_fn,
        "params": p,
    }


def solve_steady_state_mumps(
    u_phys: Sequence[float] | None = None,
    dae_bundle: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Solve exact FCC DAE steady state `f=0, g=0` using CasADi Ipopt with `MUMPS` ONLY (zero HSL)."""
    b = dae_bundle or build_fcc_casadi_dae()
    u_vec = np.asarray(U_NOM if u_phys is None else u_phys, dtype=float)
    us_val = u_vec / U_NOM

    w = ca.vertcat(b["xs"], b["zs"])
    res = ca.vertcat(
        ca.substitute(b["f_scaled"], b["us"], ca.DM(us_val)),
        ca.substitute(b["g_scaled"], b["us"], ca.DM(us_val)),
    )
    nlp = {"x": w, "f": ca.sumsqr(res), "g": res}
    opts = {
        "ipopt.linear_solver": "mumps",
        "ipopt.tol": 1e-12,
        "ipopt.constr_viol_tol": 1e-12,
        "ipopt.print_level": 0,
        "print_time": 0,
    }
    solver = ca.nlpsol("fcc_ss_mumps", "ipopt", nlp, opts)
    w0 = np.ones(len(X_NAMES) + len(Z_NAMES), dtype=float)
    lbw = np.full_like(w0, 0.05)
    ubw = np.full_like(w0, 5.0)
    lbw[2], ubw[2] = 0.01, 20.0
    lbw[4], ubw[4] = 0.01, 10.0
    lbw[5], ubw[5] = 0.005, 50.0
    sol = solver(x0=w0, lbx=lbw, ubx=ubw, lbg=0.0, ubg=0.0)
    stats = solver.stats()
    return_status = str(stats.get("return_status", "UNKNOWN"))
    if return_status not in {"Solve_Succeeded", "Solved_To_Acceptable_Level"}:
        raise RuntimeError(f"Ipopt MUMPS steady-state solve failed with status '{return_status}'")

    w_opt = np.asarray(sol["x"], dtype=float).ravel()
    xs_ss = w_opt[: len(X_NAMES)]
    zs_ss = w_opt[len(X_NAMES) :]

    f_val, g_val, r_burn, q_coke, q_cat = b["rhs_fn"](xs_ss, zs_ss, us_val)
    f_arr = np.asarray(f_val, dtype=float).ravel()
    g_arr = np.asarray(g_val, dtype=float).ravel()

    x_phys = xs_ss * X_NOM
    z_phys = zs_ss * Z_NOM
    state = {**{k: float(v) for k, v in zip(X_NAMES, x_phys)}, **{k: float(v) for k, v in zip(Z_NAMES, z_phys)}}
    return {
        "linear_solver": "mumps",
        "ipopt_return_status": return_status,
        "xs_ss": xs_ss,
        "zs_ss": zs_ss,
        "us": us_val,
        "x_phys": x_phys,
        "z_phys": z_phys,
        "u_phys": u_vec,
        "max_xdot_scaled_inf": float(np.max(np.abs(f_arr))),
        "max_alg_scaled_inf": float(np.max(np.abs(g_arr))),
        "r_coke_burn_kg_s": float(r_burn),
        "q_coke_kw": float(q_coke),
        "q_cat_kw": float(q_cat),
        "state": state,
    }


def make_idas_integrator(
    dt_seconds: float,
    dae_bundle: dict[str, Any] | None = None,
    rtol: float = 1e-8,
    atol: float = 1e-10,
):
    """Build a compiled CasADi SUNDIALS IDAS integrator on scaled O(1) variables (ADR-0071 A3)."""
    b = dae_bundle or build_fcc_casadi_dae()
    dae = {
        "x": b["xs"],
        "z": b["zs"],
        "p": b["us"],
        "ode": b["f_scaled"],
        "alg": b["g_scaled"],
    }
    return ca.integrator(
        f"fcc_idas_{int(dt_seconds)}s",
        "idas",
        dae,
        0.0,
        float(dt_seconds),
        {"reltol": float(rtol), "abstol": float(atol)},
    )


def simulate_fcc_trajectory(
    u_schedule: Sequence[Sequence[float]],
    dt_seconds: float = 60.0,
    x0_scaled: np.ndarray | None = None,
    z0_scaled: np.ndarray | None = None,
    rtol: float = 1e-8,
    atol: float = 1e-10,
    dae_bundle: dict[str, Any] | None = None,
    closed_loop: bool = False,
    t_rxr_sp_c: float = 525.0,
) -> dict[str, Any]:
    """Integrate the dynamic FCC DAE over `u_schedule` via SUNDIALS IDAS, computing A4 mass/C/H/S/energy closure."""
    b = dae_bundle or build_fcc_casadi_dae()
    if x0_scaled is None or z0_scaled is None:
        ss = solve_steady_state_mumps(u_schedule[0], dae_bundle=b)
        xs_cur = ss["xs_ss"].copy()
        zs_cur = ss["zs_ss"].copy()
    else:
        xs_cur = np.asarray(x0_scaled, dtype=float).copy()
        zs_cur = np.asarray(z0_scaled, dtype=float).copy()

    integ = make_idas_integrator(dt_seconds=dt_seconds, dae_bundle=b, rtol=rtol, atol=atol)

    u_sv_init_pct = float(u_schedule[0][1]) * 100.0
    # Primary ROT controller is reverse-acting (kc > 0: low T_rxr opens slide valve to increase hot catalyst flow).
    # Low-dP override controller is direct-acting (kc < 0: healthy dP > 0.35 bar drives output high so PRIMARY wins
    # min-select; low dP < 0.35 bar drives output down to close the slide valve and prevent catalyst reversal).
    pid_t = VelocityPIDController(
        kc=0.35, tau_i_seconds=900.0, tau_d_seconds=0.0, dt_seconds=dt_seconds,
        u_min=30.0, u_max=75.0, initial_output=u_sv_init_pct,
    )
    pid_dp = VelocityPIDController(
        kc=-3.0, tau_i_seconds=180.0, tau_d_seconds=0.0, dt_seconds=dt_seconds,
        u_min=30.0, u_max=75.0, initial_output=u_sv_init_pct,
    )
    override_selector = LowDPOverrideSelector(primary=pid_t, override=pid_dp)
    active_controllers: list[str] = []

    n = len(u_schedule)
    xs_hist = np.zeros((n + 1, len(X_NAMES)), dtype=float)
    zs_hist = np.zeros((n + 1, len(Z_NAMES)), dtype=float)
    us_hist = np.zeros((n, len(U_NAMES)), dtype=float)
    xs_hist[0] = xs_cur
    zs_hist[0] = zs_cur

    t_wall_start = time.perf_counter()
    for k in range(n):
        u_k = np.asarray(u_schedule[k], dtype=float).copy()
        if closed_loop:
            t_rxr_now = float(xs_cur[0] * X_NOM[0])
            dp_bar = float(xs_cur[7] * X_NOM[7] - xs_cur[6] * X_NOM[6] + b["params"].dP_head_bar)
            u_sv_pct, active_ctrl = override_selector.step(
                primary_pv=t_rxr_now,
                primary_sp=t_rxr_sp_c,
                dp_pv=dp_bar,
                dp_min_sp=0.35,
            )
            active_controllers.append(active_ctrl)
            u_k[1] = float(max(0.30, min(0.75, u_sv_pct / 100.0)))

        us_k = u_k / U_NOM
        us_hist[k] = us_k
        res = integ(x0=xs_cur, z0=zs_cur, p=us_k)
        xs_cur = np.asarray(res["xf"], dtype=float).ravel()
        zs_cur = np.asarray(res["zf"], dtype=float).ravel()
        xs_hist[k + 1] = xs_cur
        zs_hist[k + 1] = zs_cur

    wall_s = time.perf_counter() - t_wall_start
    x_phys = xs_hist * X_NOM[None, :]
    z_phys = zs_hist * Z_NOM[None, :]
    u_phys = us_hist * U_NOM[None, :]

    # A4 integrated mass and elemental C, H, S conservation across the 6 chemical species
    e_flt = np.array([[float(SPECIES_ELEMENT_FRAC[sp][el]) for sp in SPECIES_NAMES] for el in range(3)], dtype=float)
    w_feed_chs = e_flt[:, 0]  # VGO feed C, H, S wt fractions
    feed_oil_kg = float(np.sum(u_phys[:, 0]) * dt_seconds)
    feed_chs_kg = feed_oil_kg * w_feed_chs
    prod_chs_kg = np.zeros(3, dtype=float)
    prod_mass_kg = 0.0
    for k in range(n):
        m_step = float(u_phys[k, 0]) * dt_seconds
        sp_vec = np.asarray(b["species_fn"](xs_hist[k + 1], zs_hist[k + 1], us_hist[k]), dtype=float).ravel()
        prod_mass_kg += m_step * float(np.sum(sp_vec))
        prod_chs_kg += m_step * (e_flt @ sp_vec)

    mass_rel_res = abs(prod_mass_kg - feed_oil_kg) / max(1.0, feed_oil_kg)
    c_rel_res = float(abs(prod_chs_kg[0] - feed_chs_kg[0]) / max(1.0, feed_chs_kg[0]))
    h_rel_res = float(abs(prod_chs_kg[1] - feed_chs_kg[1]) / max(1.0, feed_chs_kg[1]))
    s_rel_res = float(abs(prod_chs_kg[2] - feed_chs_kg[2]) / max(1.0, feed_chs_kg[2]))

    # Integrated energy residual over the riser + regenerator coupled heat balance
    c_riser = b["params"].C_riser_kJ_K
    c_reg = b["params"].C_reg_kJ_K
    delta_U_kJ = c_riser * (x_phys[-1, 0] - x_phys[0, 0]) + c_reg * (x_phys[-1, 1] - x_phys[0, 1])
    q_in_kJ = 0.0
    q_out_kJ = 0.0
    for k in range(n):
        for idx, wt in ((k, 0.5), (k + 1, 0.5)):
            _, _, _, q_coke, _ = b["rhs_fn"](xs_hist[idx], zs_hist[idx], us_hist[k])
            u_k = u_phys[k]
            T_rxr_i = x_phys[idx, 0]
            T_reg_i = x_phys[idx, 1]
            y_vgo_i = z_phys[idx, 2]
            F_air_eff = u_k[2] * (298.15 / (u_k[5] + 273.15)) ** 0.30
            q_in_kJ += wt * dt_seconds * float(q_coke)
            q_out_kJ += wt * dt_seconds * (
                u_k[0] * b["params"].cp_oil * (T_rxr_i - u_k[3])
                + u_k[0] * b["params"].dH_crack * (1.0 - y_vgo_i)
                + (7886.0 + 12.0 * (T_rxr_i - 525.0))
                + F_air_eff * b["params"].cp_air * (T_reg_i - (u_k[5] + 120.0))
                + (3013.0 + 35.0 * (T_reg_i - 705.0))
            )
    energy_rel_res = abs((q_in_kJ - q_out_kJ) - delta_U_kJ) / max(1.0, abs(q_in_kJ))

    return {
        "dt_seconds": dt_seconds,
        "steps": n,
        "sim_seconds": n * dt_seconds,
        "wall_seconds": wall_s,
        "realtime_speedup": (n * dt_seconds) / max(1e-6, wall_s),
        "xs_hist": xs_hist,
        "zs_hist": zs_hist,
        "x_phys": x_phys,
        "z_phys": z_phys,
        "u_phys": u_phys,
        "feed_oil_kg": feed_oil_kg,
        "a4_control_volume": "riser_product_stoichiometry_and_converter_energy",
        "active_controllers": active_controllers,
        "max_mass_rel_residual": float(mass_rel_res),
        "carbon_rel_residual": c_rel_res,
        "hydrogen_rel_residual": h_rel_res,
        "sulfur_rel_residual": s_rel_res,
        "energy_rel_residual": float(energy_rel_res),
    }


def evaluate_c5_slide_valve_step(
    dae_bundle: dict[str, Any] | None = None,
    step_delta_u_sv: float = 0.02,
    horizon_minutes: int = 480,
    rtol: float = 1e-8,
    atol: float = 1e-10,
) -> dict[str, Any]:
    """Run ADR-0071 Condition 2.2 C5 step test (+2% RCSV in manual, 480 min) and fit two-time-scale model."""
    b = dae_bundle or build_fcc_casadi_dae()
    ss = solve_steady_state_mumps(U_NOM, dae_bundle=b)
    u_step = U_NOM.copy()
    u_step[1] = U_NOM[1] + float(step_delta_u_sv)

    traj = simulate_fcc_trajectory(
        u_schedule=[u_step for _ in range(horizon_minutes)],
        dt_seconds=60.0,
        x0_scaled=ss["xs_ss"],
        z0_scaled=ss["zs_ss"],
        rtol=rtol,
        atol=atol,
        dae_bundle=b,
        closed_loop=False,
    )
    t_min = np.arange(horizon_minutes + 1, dtype=float)
    dT = traj["x_phys"][:, 0] - traj["x_phys"][0, 0]

    def _two_exp(t, af, tauf, as_, taus):
        return af * (1.0 - np.exp(-t / tauf)) + as_ * (1.0 - np.exp(-t / taus))

    popt, _ = curve_fit(
        _two_exp,
        t_min,
        dT,
        p0=[float(dT[5]), 2.5, float(dT[-1] - dT[5]), 85.0],
        bounds=([0.05, 0.2, 0.05, 15.0], [30.0, 20.0, 40.0, 300.0]),
        maxfev=20000,
    )
    af, tauf, as_, taus = [float(v) for v in popt]
    pred = _two_exp(t_min, af, tauf, as_, taus)
    ss_res = float(np.sum((dT - pred) ** 2))
    ss_tot = float(np.sum((dT - float(np.mean(dT))) ** 2))
    r2 = 1.0 - ss_res / max(1e-18, ss_tot)
    amp = (af + as_) / af
    loop_gain = 1.0 - (1.0 / amp)

    passed = (1.0 <= tauf <= 4.0) and (60.0 <= taus <= 120.0) and (1.7 <= amp <= 2.5) and (r2 >= 0.99)
    return {
        "passed": passed,
        "a_f_degC": round(af, 4),
        "tau_f_min": round(tauf, 4),
        "a_s_degC": round(as_, 4),
        "tau_s_min": round(taus, 4),
        "amplification_A": round(amp, 4),
        "loop_gain_L": round(loop_gain, 4),
        "r_squared": round(r2, 6),
        "final_delta_T_rxr_degC": round(float(dT[-1]), 4),
        "final_delta_T_reg_degC": round(float(traj["x_phys"][-1, 1] - traj["x_phys"][0, 1]), 4),
        "wall_seconds": round(traj["wall_seconds"], 4),
        "realtime_speedup": round(traj["realtime_speedup"], 1),
        "max_mass_rel_residual": traj["max_mass_rel_residual"],
        "carbon_rel_residual": traj["carbon_rel_residual"],
        "hydrogen_rel_residual": traj["hydrogen_rel_residual"],
        "sulfur_rel_residual": traj["sulfur_rel_residual"],
        "energy_rel_residual": traj["energy_rel_residual"],
        "t_min": t_min.tolist(),
        "delta_T_rxr_degC": [round(float(v), 5) for v in dT],
        "xs_hist": traj["xs_hist"],
        "zs_hist": traj["zs_hist"],
        "us_hist": traj["u_phys"] / U_NOM[None, :],
    }


def verify_po16_mms_order_and_tolerance(
    dae_bundle: dict[str, Any] | None = None,
    wrong_source_mutant: bool = False,
) -> dict[str, Any]:
    """PO-16 / A5: MMS tolerance refinement DIRECTLY on the production `build_fcc_casadi_dae()` residual.

    Injects exact analytic manufactured source terms `q_x(t) = dx_mms/dt - f_scaled(x_mms, z_mms, u_nom)`
    and `q_z(t) = -g_scaled(x_mms, z_mms, u_nom)` into the production 10-state / 8-algebraic FCC DAE and
    verifies IDAS convergence across `rtol in {1e-4, 1e-6, 1e-8}` against the analytic manufactured trajectory.
    Because the reduced-order riser is lumped (no axial spatial grid), `PO-16` remains `planned` per ADR-0073
    until either a 1D axial riser is discretized or the owner amends the register row.
    """
    b = dae_bundle or build_fcc_casadi_dae()
    ss = solve_steady_state_mumps(U_NOM, dae_bundle=b)
    t_sym = ca.SX.sym("t")
    om = 2.0 * math.pi / 1200.0  # 20-min smooth periodic excitation for crisp IDAS rtol convergence

    # Smooth analytic manufactured solution around steady state across all 10 differential and 8 algebraic vars
    amps_x = np.array([0.02, 0.015, 0.03, 0.025, 0.03, 0.04, 0.015, 0.015, 0.02, 0.01], dtype=float)
    amps_z = np.array([0.02, 0.02, 0.015, 0.015, 0.02, 0.02, 0.02, 0.015], dtype=float)
    xs_mms = ca.DM(ss["xs_ss"]) + ca.DM(amps_x) * ca.sin(om * t_sym)
    dxs_mms_dt = ca.DM(amps_x) * om * ca.cos(om * t_sym)
    zs_mms = ca.DM(ss["zs_ss"]) + ca.DM(amps_z) * ca.sin(om * t_sym)
    us_nom = ca.DM(np.ones(len(U_NAMES), dtype=float))

    # Evaluate production FCC residual at manufactured trajectory to form exact source terms q_x(t), q_z(t)
    f_at_mms = ca.substitute(
        b["f_scaled"],
        ca.vertcat(b["xs"], b["zs"], b["us"]),
        ca.vertcat(xs_mms, zs_mms, us_nom),
    )
    g_at_mms = ca.substitute(
        b["g_scaled"],
        ca.vertcat(b["xs"], b["zs"], b["us"]),
        ca.vertcat(xs_mms, zs_mms, us_nom),
    )
    q_x = dxs_mms_dt - f_at_mms
    q_z = -g_at_mms
    if wrong_source_mutant:
        # Registered PO-16 mutant: corrupt the riser energy balance source term in the production residual
        q_x = q_x + ca.DM([1.0e-4] + [0.0] * (len(X_NAMES) - 1))

    f_prod = ca.substitute(b["f_scaled"], b["us"], us_nom) + q_x
    g_prod = ca.substitute(b["g_scaled"], b["us"], us_nom) + q_z

    dae_mms = {"t": t_sym, "x": b["xs"], "z": b["zs"], "ode": f_prod, "alg": g_prod}
    sample_times = [300.0, 600.0, 900.0, 1200.0]

    rtol_errors: dict[str, float] = {}
    for idx, rt in enumerate((1e-4, 1e-6, 1e-8)):
        F = ca.integrator(
            f"fcc_prod_mms_rtol_{idx}", "idas", dae_mms, 0.0, sample_times, {"reltol": rt, "abstol": rt * 1e-2}
        )
        r = F(x0=ss["xs_ss"], z0=ss["zs_ss"])
        xf_mat = np.asarray(r["xf"], dtype=float)
        zf_mat = np.asarray(r["zf"], dtype=float)
        max_err = 0.0
        for j, t_val in enumerate(sample_times):
            xs_exact = ss["xs_ss"] + amps_x * math.sin(om * t_val)
            zs_exact = ss["zs_ss"] + amps_z * math.sin(om * t_val)
            xf_j = xf_mat[:, j].ravel()
            zf_j = zf_mat[:, j].ravel()
            err_x = float(np.max(np.abs(xf_j - xs_exact) / np.maximum(1.0, np.abs(xs_exact))))
            err_z = float(np.max(np.abs(zf_j - zs_exact) / np.maximum(1.0, np.abs(zs_exact))))
            max_err = max(max_err, err_x, err_z)
        rtol_errors[f"{rt:.0e}"] = max_err

    drop_1 = rtol_errors["1e-04"] / max(1e-18, rtol_errors["1e-06"])
    drop_2 = rtol_errors["1e-06"] / max(1e-18, rtol_errors["1e-08"])
    time_mms_passed = (drop_1 >= 10.0) and (drop_2 >= 10.0) and (rtol_errors["1e-08"] <= 1e-6)
    return {
        "production_dae_time_mms_passed": time_mms_passed,
        "po16_register_status": "planned",
        "riser_formulation": "lumped_algebraic_riser (no axial spatial grid; PO-16 stays planned per ADR-0073 pending 1D axial riser or owner register amendment)",
        "exercises_production_fcc_dae": True,
        "idas_rtol_rel_errors": rtol_errors,
        "idas_drop_1e4_to_1e6": round(drop_1, 2),
        "idas_drop_1e6_to_1e8": round(drop_2, 2),
    }


def verify_po17_index1_jacobian_grid(
    grid_axes: Mapping[str, Sequence[float]],
    dae_bundle: dict[str, Any] | None = None,
    c5_result: dict[str, Any] | None = None,
    duplicate_equation_mutant: bool = False,
) -> dict[str, Any]:
    """PO-17 / A6: Structural rank (`ca.sprank`, Condition 17.1) + SVD cond across 243 consistent grid points + all 481 C5 samples."""
    b = dae_bundle or build_fcc_casadi_dae()
    n_z = len(Z_NAMES)
    if duplicate_equation_mutant:
        # Registered PO-17 mutant: replace last algebraic equation with duplicate of first -> structurally & numerically singular!
        g_mut = ca.vertcat(b["g_scaled"][:-1], b["g_scaled"][0])
        J_sym = ca.jacobian(g_mut, b["zs"])
        jac_fn = ca.Function("J_gz_mut", [b["xs"], b["zs"], b["us"]], [J_sym])
    else:
        J_sym = b["J_gz_sym"]
        jac_fn = b["jac_fn"]

    structural_rank = int(ca.sprank(J_sym))

    pts = list(
        itertools.product(
            grid_axes["F_oil_kg_s"],
            grid_axes["u_sv"],
            grid_axes["F_air_kg_s"],
            grid_axes["T_feed_c"],
            grid_axes["w_ccr"],
        )
    )
    min_rank = n_z
    max_cond = 0.0
    idas_init_failures = 0
    distinct_z_hashes: set[tuple[float, ...]] = set()

    # Evaluate each of the 243 grid points at its own consistent operating state (600 s IDAS step from nominal)
    ss_nom = solve_steady_state_mumps(U_NOM, dae_bundle=b)
    integ_grid = make_idas_integrator(dt_seconds=600.0, dae_bundle=b, rtol=1e-8, atol=1e-10)
    xs_0 = ss_nom["xs_ss"]
    zs_0 = ss_nom["zs_ss"]

    for f_oil, u_sv, f_air, t_feed, w_ccr in pts:
        u_pt = U_NOM.copy()
        u_pt[0], u_pt[1], u_pt[2], u_pt[3], u_pt[4] = f_oil, u_sv, f_air, t_feed, w_ccr
        us_pt = u_pt / U_NOM
        try:
            res_pt = integ_grid(x0=xs_0, z0=zs_0, p=us_pt)
            xs_pt = np.asarray(res_pt["xf"], dtype=float).ravel()
            zs_pt = np.asarray(res_pt["zf"], dtype=float).ravel()
        except RuntimeError:
            idas_init_failures += 1
            xs_pt = xs_0
            zs_pt = zs_0

        distinct_z_hashes.add(tuple(np.round(zs_pt, 6).tolist()))
        J = np.asarray(jac_fn(xs_pt, zs_pt, us_pt), dtype=float)
        svals = np.linalg.svd(J, compute_uv=False)
        rank = int(np.sum(svals > 1e-10))
        cond = float(svals[0] / svals[-1]) if svals[-1] > 1e-15 else float("inf")
        min_rank = min(min_rank, rank)
        max_cond = max(max_cond, cond)

    # Check ALL 481 samples (0..480 min) along the C5 trajectory (which also covers all 121 samples of C6!)
    traj_samples_checked = 0
    if c5_result is not None and "xs_hist" in c5_result:
        xs_h = c5_result["xs_hist"]
        zs_h = c5_result["zs_hist"]
        us_h = c5_result["us_hist"]
        for k in range(len(xs_h)):
            us_k = us_h[min(k, len(us_h) - 1)]
            J = np.asarray(jac_fn(xs_h[k], zs_h[k], us_k), dtype=float)
            svals = np.linalg.svd(J, compute_uv=False)
            rank = int(np.sum(svals > 1e-10))
            cond = float(svals[0] / svals[-1]) if svals[-1] > 1e-15 else float("inf")
            min_rank = min(min_rank, rank)
            max_cond = max(max_cond, cond)
            traj_samples_checked += 1

    passed = (
        (len(pts) >= 243)
        and (structural_rank == n_z)
        and (min_rank == n_z)
        and (max_cond <= 1e8)
        and (idas_init_failures == 0)
        and (len(distinct_z_hashes) == len(pts))
        and (c5_result is None or traj_samples_checked >= 481)
    )
    return {
        "passed": passed,
        "grid_points_checked": len(pts),
        "distinct_consistent_operating_points": len(distinct_z_hashes),
        "trajectory_samples_checked": traj_samples_checked,
        "expected_rank": n_z,
        "structural_rank_sprank": structural_rank,
        "min_observed_rank": min_rank,
        "max_condition_number_2norm": round(max_cond, 4) if math.isfinite(max_cond) else None,
        "idas_init_failures": idas_init_failures,
    }


def verify_po18_arrhenius_simplex_and_flash_bounds(flip_activation_energy_mutant: bool = False) -> dict[str, Any]:
    """PO-18 / FV4 preliminary float-endpoint precheck (NOT formal acceptance; PO-18 stays `planned` until dReal4).

    Probes `importlib.util.find_spec("dreal")` dynamically and evaluates Arrhenius positivity/monotonicity
    and lump simplex bounds on the production model's own parameters across the declared EU box
    (`T_rxr in [480, 560] degC`, `T_reg in [650, 760] degC`).
    """
    dreal_found = importlib.util.find_spec("dreal") is not None
    p = FccModelParameters()
    e_cr = -p.E_crack_R if flip_activation_energy_mutant else p.E_crack_R
    e_ck = -p.E_coke_R if flip_activation_energy_mutant else p.E_coke_R
    e_bn = -p.E_burn_R if flip_activation_energy_mutant else p.E_burn_R

    T_rxr_box_K = (480.0 + 273.15, 560.0 + 273.15)
    T_reg_box_K = (650.0 + 273.15, 760.0 + 273.15)
    T_rxr_ref_K = 525.0 + 273.15
    T_reg_ref_K = 705.0 + 273.15

    # Derivative dk/dT = k(T) * (E/R) / T^2 > 0 iff E/R > 0 and k(T) > 0
    k_cr_lo = math.exp(e_cr * (1.0 / T_rxr_ref_K - 1.0 / T_rxr_box_K[0]))
    k_cr_hi = math.exp(e_cr * (1.0 / T_rxr_ref_K - 1.0 / T_rxr_box_K[1]))
    dk_cr_min = min(k_cr_lo, k_cr_hi) * e_cr / (T_rxr_box_K[1] ** 2)

    k_ck_lo = math.exp(e_ck * (1.0 / T_rxr_ref_K - 1.0 / T_rxr_box_K[0]))
    k_ck_hi = math.exp(e_ck * (1.0 / T_rxr_ref_K - 1.0 / T_rxr_box_K[1]))
    dk_ck_min = min(k_ck_lo, k_ck_hi) * e_ck / (T_rxr_box_K[1] ** 2)

    k_bn_lo = math.exp(e_bn * (1.0 / T_reg_ref_K - 1.0 / T_reg_box_K[0]))
    k_bn_hi = math.exp(e_bn * (1.0 / T_reg_ref_K - 1.0 / T_reg_box_K[1]))
    dk_bn_min = min(k_bn_lo, k_bn_hi) * e_bn / (T_reg_box_K[1] ** 2)

    arrhenius_ok = (
        (min(k_cr_lo, k_cr_hi) > 0.0)
        and (dk_cr_min > 0.0)
        and (min(k_ck_lo, k_ck_hi) > 0.0)
        and (dk_ck_min > 0.0)
        and (min(k_bn_lo, k_bn_hi) > 0.0)
        and (dk_bn_min > 0.0)
    )

    # Evaluate production algebraic yields at box corners to check simplex membership y_i in [0, 1], sum == 1
    b_check = build_fcc_casadi_dae(
        FccModelParameters(E_crack_R=e_cr, E_coke_R=e_ck, E_burn_R=e_bn)
    )
    simplex_corners_ok = True
    for t_rxr in (480.0, 525.0, 560.0):
        for c_rc in (0.0004, 0.0012, 0.0040):
            xs_c = np.ones(len(X_NAMES), dtype=float)
            xs_c[0] = t_rxr / X_NOM[0]
            xs_c[2] = c_rc / X_NOM[2]
            z_alg_s, y_unr, y_lco = b_check["alg_eval_fn"](
                xs_c, np.ones(len(Z_NAMES), dtype=float), np.ones(len(U_NAMES), dtype=float)
            )
            z_alg = np.asarray(z_alg_s, dtype=float).ravel() * Z_NOM
            y_lumps = z_alg[2:7]
            if not (
                np.all(y_lumps >= 0.0)
                and np.all(y_lumps <= 1.0)
                and abs(float(np.sum(y_lumps)) - 1.0) <= 1e-12
                and float(y_unr) >= 0.0
                and float(y_lco) >= 0.0
            ):
                simplex_corners_ok = False

    return {
        "precheck_passed": arrhenius_ok and simplex_corners_ok,
        "po18_register_status": "planned",
        "dreal4_available_in_env": dreal_found,
        "verification_method": (
            "float_endpoint_precheck_only (not formal PO-18 acceptance; dReal4 unsat at delta<=1e-3 required)"
        ),
        "arrhenius_positive_and_increasing": arrhenius_ok,
        "production_simplex_corners_in_bounds": simplex_corners_ok,
        "main_fractionator_flash_not_in_reduced_order_dae": True,
    }
