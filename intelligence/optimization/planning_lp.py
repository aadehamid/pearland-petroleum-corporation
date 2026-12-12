#!/usr/bin/env python3
"""Deliberately reduced Pyomo + HiGHS Planning LP for Refinery A v1 (WP-3A, EQ-09, ADR-0048).

Intentionally kept structurally reduced compared to the mechanistic World Kernel
(EQ-01..EQ-08):
- Linear base-plus-delta unit yield vectors (no 4-lump ODE integration)
- Linear volume-weighted blend indices for RVP and octane (no Chevron RVP^1.25
  or Ethyl RT-70 nonlinear interactions)
- Vintage-pinned lagged crude assays

This deliberate structural gap guarantees that UC-3 three-way backcasting isolates
a genuine, measurable LP calibration effect (`PO-12b`, `ENG-V08a`).
"""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

import pyomo.environ as pyo

ALLOWED_PROVENANCE_CLASSES = frozenset(
    {"OBSERVED", "DERIVED", "ESTIMATED", "SYNTHETIC", "SCENARIO_ASSUMPTION"}
)


BOB_BASE_PSI = 6.80
BUTANE_PSI = 52.0
# Each row has light, medium and heavy coefficients in that order.
GradeRates = tuple[float, float, float]


@dataclass(frozen=True)
class CutYields:
    VGO: GradeRates
    NAPHTHA: GradeRates
    KEROSENE: GradeRates
    AGO: GradeRates
    VACUUM_RESIDUE: GradeRates

    def __post_init__(self) -> None:
        for name, row in vars(self).items():
            if not isinstance(row, tuple) or len(row) != 3 or any(
                not 0 <= _require_finite_number(name, value) <= 1 for value in row
            ):
                raise ValueError(f"Expected three {name} yield fractions")


YIELD_PAIRS = (
    ("delta_hcu_ulsd_yield_vol", "hcu_ulsd_yield_vol"),
    ("delta_hcu_jet_yield_vol", "hcu_jet_yield_vol"),
    ("delta_hcu_naphtha_yield_vol", "hcu_naphtha_yield_vol"),
    ("delta_fcc_naphtha_yield_vol", "fcc_naphtha_yield_vol"),
    ("delta_fcc_lco_yield_vol", "fcc_lco_yield_vol"),
    ("delta_fcc_slurry_yield_vol", "fcc_slurry_yield_vol"),
)


def _require_finite_number(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{name} must be a finite number, got {value!r}")
    return float(value)


LAGGED_CUTS = CutYields(
    VGO=(0.270, 0.335, 0.3575),
    NAPHTHA=(0.260, 0.170, 0.085),
    KEROSENE=(0.130, 0.100, 0.055),
    AGO=(0.210, 0.170, 0.110),
    VACUUM_RESIDUE=(0.100, 0.205, 0.3875),
)


@dataclass(frozen=True)
class PlanningLPInputs:
    case_id: str
    branch_id: str
    provenance_class: str = "SCENARIO_ASSUMPTION"
    # Crude prices ($/bbl)
    price_crude_light: float = 74.0
    price_crude_med: float = 70.5
    price_crude_heavy: float = 65.0
    # Product prices ($/bbl)
    price_bob: float = 96.0
    price_ulsd: float = 104.0
    price_jet: float = 94.0
    price_resid: float = 61.0
    price_butane: float = 42.0
    # Operating / utility costs ($/bbl feed or $/t H2)
    cost_h2_per_t: float = 1650.0
    cost_var_cdu_per_bbl: float = 1.25
    cost_var_hcu_per_bbl: float = 3.40
    cost_var_fcc_per_bbl: float = 2.80
    # Active unit & utility bounds
    cdu_min_bpd: float = 105000.0
    cdu_max_bpd: float = 190000.0
    hcu_max_bpd: float = 40000.0
    hcu_min_bpd: float = 0.0
    fcc_max_bpd: float = 30000.0
    h2_hcu_headroom_t_per_day: float = 125.0
    hcu_h2_intensity_t_per_kbbl: float = 2.8907  # linear planning factor (t H2 per 1000 bbl VGO)
    # Linearized base-plus-delta planning yield factors (deliberately lagged/reduced vs nonlinear kernel)
    hcu_ulsd_yield_vol: float = 0.430   # base lagged planning estimate (mechanistic slate ~0.442)
    delta_hcu_ulsd_yield_vol: float = 0.0
    hcu_jet_yield_vol: float = 0.225
    delta_hcu_jet_yield_vol: float = 0.0
    hcu_naphtha_yield_vol: float = 0.310
    delta_hcu_naphtha_yield_vol: float = 0.0
    fcc_naphtha_yield_vol: float = 0.510
    delta_fcc_naphtha_yield_vol: float = 0.0
    fcc_lco_yield_vol: float = 0.175
    delta_fcc_lco_yield_vol: float = 0.0
    fcc_slurry_yield_vol: float = 0.075
    delta_fcc_slurry_yield_vol: float = 0.0
    # Linearized gasoline blend constraints (deliberately linear RVP & AKI!)
    bob_rvp_max_psi: float = 9.00
    bob_aki_min: float = 84.2
    butane_max_vol_frac: float = 0.06
    # Forced HCU feed (for feasibility rejection tests like 30,001 bbl/day)
    fixed_hcu_bpd: float | None = None
    # Demand caps (bbl/day)
    demand_ulsd_max_bpd: float = 85000.0
    demand_bob_max_bpd: float = 95000.0
    # Only a recalibration replaces the lagged light, medium and heavy VGO coefficients.
    cut_yields: CutYields | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.case_id, str) or not self.case_id.strip():
            raise ValueError("case_id must be a non-empty string")
        if not isinstance(self.branch_id, str) or not self.branch_id.strip():
            raise ValueError("branch_id must be a non-empty string")
        if self.provenance_class not in ALLOWED_PROVENANCE_CLASSES:
            raise ValueError(
                f"provenance_class must be one of {sorted(ALLOWED_PROVENANCE_CLASSES)}, got {self.provenance_class!r}"
            )
        non_negative_fields = (
            "price_crude_light",
            "price_crude_med",
            "price_crude_heavy",
            "price_bob",
            "price_ulsd",
            "price_jet",
            "price_resid",
            "price_butane",
            "cost_h2_per_t",
            "cost_var_cdu_per_bbl",
            "cost_var_hcu_per_bbl",
            "cost_var_fcc_per_bbl",
            "cdu_min_bpd",
            "cdu_max_bpd",
            "hcu_max_bpd",
            "hcu_min_bpd",
            "fcc_max_bpd",
            "h2_hcu_headroom_t_per_day",
            "hcu_ulsd_yield_vol",
            "hcu_jet_yield_vol",
            "hcu_naphtha_yield_vol",
            "fcc_naphtha_yield_vol",
            "fcc_lco_yield_vol",
            "fcc_slurry_yield_vol",
            "bob_aki_min",
            "butane_max_vol_frac",
            "demand_ulsd_max_bpd",
            "demand_bob_max_bpd",
        )
        for field_name in non_negative_fields:
            val = _require_finite_number(field_name, getattr(self, field_name))
            if val < 0.0:
                raise ValueError(f"{field_name} must be non-negative, got {val!r}")
        for delta_field, base_field in YIELD_PAIRS:
            dv = _require_finite_number(delta_field, getattr(self, delta_field))
            if float(getattr(self, base_field)) + dv < 0.0:
                raise ValueError(f"{base_field} + {delta_field} must be non-negative")
        if _require_finite_number("bob_rvp_max_psi", self.bob_rvp_max_psi) <= 0.0:
            raise ValueError("bob_rvp_max_psi must be positive")
        if _require_finite_number("hcu_h2_intensity_t_per_kbbl", self.hcu_h2_intensity_t_per_kbbl) <= 0.0:
            raise ValueError("hcu_h2_intensity_t_per_kbbl must be positive")
        if self.butane_max_vol_frac > 1.0:
            raise ValueError("butane_max_vol_frac must be <= 1.0")
        if self.cdu_min_bpd > self.cdu_max_bpd:
            raise ValueError("cdu_min_bpd must be <= cdu_max_bpd")
        if self.hcu_min_bpd > self.hcu_max_bpd:
            raise ValueError("hcu_min_bpd must be <= hcu_max_bpd")
        if self.fixed_hcu_bpd is not None:
            _require_finite_number("fixed_hcu_bpd", self.fixed_hcu_bpd)

        if self.cut_yields is not None and not isinstance(self.cut_yields, CutYields):
            raise ValueError("Supply one complete cut matrix for a calibrated case")

    def input_digest(self) -> str:
        record = asdict(self)
        if self.cut_yields is None:
            del record["cut_yields"]  # The original planning runs predate the optional calibration.
        return hashlib.sha256(
            json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        ).hexdigest()


# EQ-09. Hydrogen is in tonnes/day. All other quantities are in barrels/day.
REVENUE = (
    ("price_bob", "bob_bpd"), ("price_ulsd", "ulsd_bpd"),
    ("price_jet", "jet_bpd"), ("price_resid", "resid_bpd"),
)
FEED = (
    ("price_crude_light", "crude_light_bpd"), ("price_crude_med", "crude_med_bpd"),
    ("price_crude_heavy", "crude_heavy_bpd"), ("price_butane", "butane_to_bob_bpd"),
)
VARIABLE = (
    ("cost_var_cdu_per_bbl", "cdu_total_bpd"), ("cost_var_hcu_per_bbl", "hcu_feed_bpd"),
    ("cost_var_fcc_per_bbl", "fcc_feed_bpd"), ("cost_h2_per_t", "h2_used_hcu_t_per_day"),
)
VALUATION_TERMS = REVENUE + FEED + VARIABLE


def planning_margin(inputs: PlanningLPInputs, flows: Mapping[str, Any]) -> Any:
    """Value Pyomo expressions or a fixed dispatch with exactly the same reduced objective."""
    def subtotal(pairs):
        return sum(getattr(inputs, rate) * flows[quantity] for rate, quantity in pairs)

    return subtotal(REVENUE) - subtotal(FEED) - subtotal(VARIABLE)


def planning_problem(inputs: PlanningLPInputs) -> tuple[pyo.ConcreteModel, dict[str, Any]]:
    """Build the same linear program for HiGHS and independent exact-arithmetic checks."""
    m = pyo.ConcreteModel(name=f"ppc_planning_lp_{inputs.case_id}")

    # Decision variables (bbl/day)
    m.crude_light = pyo.Var(domain=pyo.NonNegativeReals, bounds=(0, 80000))
    m.crude_med = pyo.Var(domain=pyo.NonNegativeReals, bounds=(0, 120000))
    m.crude_heavy = pyo.Var(domain=pyo.NonNegativeReals, bounds=(0, 60000))

    m.vgo_to_hcu = pyo.Var(domain=pyo.NonNegativeReals, bounds=(inputs.hcu_min_bpd, inputs.hcu_max_bpd))
    m.vgo_to_fcc = pyo.Var(domain=pyo.NonNegativeReals, bounds=(0, inputs.fcc_max_bpd))

    m.butane_to_bob = pyo.Var(domain=pyo.NonNegativeReals, bounds=(0, 10000))
    m.bob_prod = pyo.Var(domain=pyo.NonNegativeReals, bounds=(0, inputs.demand_bob_max_bpd))
    m.ulsd_prod = pyo.Var(domain=pyo.NonNegativeReals, bounds=(0, inputs.demand_ulsd_max_bpd))
    m.jet_prod = pyo.Var(domain=pyo.NonNegativeReals)
    m.resid_prod = pyo.Var(domain=pyo.NonNegativeReals)

    # Total crude charge bounds
    cdu_total = m.crude_light + m.crude_med + m.crude_heavy
    m.c_cdu_min = pyo.Constraint(expr=cdu_total >= inputs.cdu_min_bpd)
    m.c_cdu_max = pyo.Constraint(expr=cdu_total <= inputs.cdu_max_bpd)

    def volume(row):
        light, medium, heavy = row
        return light * m.crude_light + medium * m.crude_med + heavy * m.crude_heavy

    cuts = inputs.cut_yields or LAGGED_CUTS
    vgo_avail = volume(cuts.VGO)
    m.c_vgo_bal = pyo.Constraint(expr=m.vgo_to_hcu + m.vgo_to_fcc <= vgo_avail)

    # Optional fixed HCU feed constraint (for infeasibility testing)
    if inputs.fixed_hcu_bpd is not None:
        m.c_hcu_fixed = pyo.Constraint(expr=m.vgo_to_hcu == inputs.fixed_hcu_bpd)

    # Shared H2 headroom constraint (EQ-07 linear approximation)
    h2_used_hcu = (m.vgo_to_hcu / 1000.0) * inputs.hcu_h2_intensity_t_per_kbbl
    m.c_h2_headroom = pyo.Constraint(expr=h2_used_hcu <= inputs.h2_hcu_headroom_t_per_day)

    # Straight-run naphtha, distillate, jet, resid balances
    sr_naphtha = volume(cuts.NAPHTHA)
    sr_kero = volume(cuts.KEROSENE)
    sr_ago = volume(cuts.AGO)
    sr_resid = volume(cuts.VACUUM_RESIDUE)

    eff_hcu_naphtha = inputs.hcu_naphtha_yield_vol + inputs.delta_hcu_naphtha_yield_vol
    eff_hcu_ulsd = inputs.hcu_ulsd_yield_vol + inputs.delta_hcu_ulsd_yield_vol
    eff_hcu_jet = inputs.hcu_jet_yield_vol + inputs.delta_hcu_jet_yield_vol
    eff_fcc_naphtha = inputs.fcc_naphtha_yield_vol + inputs.delta_fcc_naphtha_yield_vol
    eff_fcc_lco = inputs.fcc_lco_yield_vol + inputs.delta_fcc_lco_yield_vol
    eff_fcc_slurry = inputs.fcc_slurry_yield_vol + inputs.delta_fcc_slurry_yield_vol

    bob_base = sr_naphtha + eff_hcu_naphtha * m.vgo_to_hcu + eff_fcc_naphtha * m.vgo_to_fcc
    m.c_bob_bal = pyo.Constraint(expr=m.bob_prod == bob_base + m.butane_to_bob)
    m.c_butane_cap = pyo.Constraint(expr=m.butane_to_bob <= inputs.butane_max_vol_frac * m.bob_prod)

    # Deliberately LINEAR RVP blending (6.80 psi base, 52.0 psi n-butane) -> structurally diverges from Chevron RVP^1.25!
    m.c_rvp_linear = pyo.Constraint(
        expr=BOB_BASE_PSI * bob_base + BUTANE_PSI * m.butane_to_bob <= inputs.bob_rvp_max_psi * m.bob_prod
    )
    # Deliberately LINEAR AKI blending (85.45 base, 92.0 butane)
    m.c_aki_linear = pyo.Constraint(
        expr=85.45 * bob_base + 92.0 * m.butane_to_bob >= inputs.bob_aki_min * m.bob_prod
    )

    m.c_ulsd_bal = pyo.Constraint(
        expr=m.ulsd_prod <= sr_ago + eff_hcu_ulsd * m.vgo_to_hcu + eff_fcc_lco * m.vgo_to_fcc
    )
    m.c_jet_bal = pyo.Constraint(expr=m.jet_prod == sr_kero + eff_hcu_jet * m.vgo_to_hcu)
    m.c_resid_bal = pyo.Constraint(expr=m.resid_prod == sr_resid + eff_fcc_slurry * m.vgo_to_fcc)

    # Use the same quantity map for the objective and the returned solution.
    flows = {
        "crude_light_bpd": m.crude_light,
        "crude_med_bpd": m.crude_med,
        "crude_heavy_bpd": m.crude_heavy,
        "cdu_total_bpd": cdu_total,
        "hcu_feed_bpd": m.vgo_to_hcu,
        "fcc_feed_bpd": m.vgo_to_fcc,
        "bob_bpd": m.bob_prod,
        "butane_to_bob_bpd": m.butane_to_bob,
        "ulsd_bpd": m.ulsd_prod,
        "jet_bpd": m.jet_prod,
        "resid_bpd": m.resid_prod,
        "h2_used_hcu_t_per_day": h2_used_hcu,
    }
    m.obj = pyo.Objective(expr=planning_margin(inputs, flows), sense=pyo.maximize)

    return m, flows


def solve_planning_lp(inputs: PlanningLPInputs) -> dict[str, Any]:
    """Solve the reduced Refinery A Planning LP with Pyomo + HiGHS (feasibility tol 1e-7)."""
    m, flows = planning_problem(inputs)
    solver = pyo.SolverFactory("appsi_highs")
    solver.highs_options["primal_feasibility_tolerance"] = 1e-7
    solver.highs_options["dual_feasibility_tolerance"] = 1e-7
    res = solver.solve(m, load_solutions=False)

    term = str(res.solver.termination_condition)
    if res.solver.termination_condition != pyo.TerminationCondition.optimal:
        if res.solver.termination_condition in (
            pyo.TerminationCondition.infeasible,
            pyo.TerminationCondition.infeasibleOrUnbounded,
        ):
            status = "INFEASIBLE"
        elif res.solver.termination_condition == pyo.TerminationCondition.unbounded:
            status = "UNBOUNDED"
        else:
            status = "NON_OPTIMAL"
        return {
            "case_id": inputs.case_id,
            "branch_id": inputs.branch_id,
            "method_class": "PLANNING_LP",
            "output_provenance_class": "ESTIMATED",
            "feasibility_status": status,
            "termination_condition": term,
            "margin_usd_per_day": None,
            "setpoints": None,
            "input_digest": inputs.input_digest(),
        }

    m.solutions.load_from(res)
    setpoints = {name: float(pyo.value(expr)) for name, expr in flows.items()}
    bob_v = setpoints["bob_bpd"]
    but_frac = setpoints["butane_to_bob_bpd"] / bob_v if bob_v > 0.0 else 0.0
    setpoints["butane_vol_frac"] = but_frac
    setpoints["linear_bob_rvp_psi"] = BOB_BASE_PSI * (1.0 - but_frac) + BUTANE_PSI * but_frac
    return {
        "case_id": inputs.case_id,
        "branch_id": inputs.branch_id,
        "method_class": "PLANNING_LP",
        "output_provenance_class": "ESTIMATED",
        "feasibility_status": "FEASIBLE",
        "termination_condition": term,
        "margin_usd_per_day": float(pyo.value(m.obj)),
        "setpoints": setpoints,
        "input_digest": inputs.input_digest(),
    }
