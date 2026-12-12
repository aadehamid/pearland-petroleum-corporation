"""UC-3 proofs use the live bridge, objective and generated Pyomo constraints.

Z3 reasons over exact decimal coefficients and integer cents. The point checks
link the results to HiGHS at solver tolerance, without claiming floating-point
equivalence or site-wide feasibility.
"""
from dataclasses import fields, replace
from decimal import Decimal, ROUND_HALF_EVEN
from fractions import Fraction
from itertools import product
from types import SimpleNamespace
import unittest

from hypothesis import given, settings, strategies as st
import pyomo.environ as pyo
from pyomo.repn import generate_standard_repn
import yaml
import z3

from generators import equations as eq
from intelligence.optimization import backcasting as bc
from intelligence.optimization.backcasting import DESIGN_BASIS, margin_bridge, run_uc3_three_way_backcast
from intelligence.optimization.planning_lp import (
    PlanningLPInputs, planning_margin, planning_problem, solve_planning_lp,
)

ORIG = PlanningLPInputs("SCN-A-T125", "scn-a-baseline", hcu_max_bpd=30000.0)
RECAL = replace(ORIG, case_id="SCN-A-T125-RECAL", delta_hcu_ulsd_yield_vol=.442 - .430, butane_max_vol_frac=.034)
ALT = replace(RECAL, case_id="SCN-A-UC3-ALT", branch_id="scn-a-alt", delta_hcu_ulsd_yield_vol=.012, price_ulsd=106.)


def calibrated_inputs():
    _, rates = bc.nominal_design(DESIGN_BASIS.read_bytes())
    return (replace(RECAL, case_id="SCN-A-T125-RECAL-EQ04", cut_yields=rates),
            replace(ALT, case_id="SCN-A-UC3-ALT-EQ04", price_ulsd=ORIG.price_ulsd, cut_yields=rates))


def nominal_cut_yields():
    """Reconstruct EQ-04 independently at nominal cut points, without overlap.

    The common density and barrel factors cancel. Every cut is an assay knot.
    """
    basis = yaml.safe_load(DESIGN_BASIS.read_bytes())
    design = basis["crude_slate"]
    loss = Fraction(str(design["column_loss_wt_pct"])) / 100
    yields = {}
    for assay in basis["crude_assays"]:
        raw = {t: Fraction(str(volume)) / 100 for volume, t in assay["tbp_points_vol_pct_c"]}
        points = [0] + [raw[t] for t in design["tbp_cut_points_c"]] + [1]
        cuts = assay["cuts"]
        volumes = {c["name"]: end - start for c, start, end in zip(cuts, points[:-1], points[1:], strict=True)}
        sg = Fraction("141.5") / (Fraction("131.5") + Fraction(str(assay["target_api_gravity"])))
        avg = sum(volumes[c["name"]] * Fraction(str(c["sg_60_60"])) for c in cuts)
        factor = sg * (1 - loss) / avg
        yields[assay["id"]] = {
            "VGO": volumes["VGO"] * factor,
            "NAPHTHA": (volumes["LSR"] + volumes["HEAVY_NAPHTHA"]) * factor,
            "KEROSENE": volumes["KEROSENE"] * factor,
            "AGO": volumes["AGO"] * factor,
            "VACUUM_RESIDUE": volumes["VACUUM_RESIDUE"] * factor,
        }
    return yields


def exact_problem(inputs):
    """Translate each active row. Reject any non-continuous variable or nonlinear term."""
    m, flows = planning_problem(inputs)
    s = z3.SolverFor("QF_LRA")
    variables = {}

    def number(n):
        return z3.RealVal(str(pyo.value(n)))

    def expression(expr):
        repn = generate_standard_repn(expr)
        if not repn.is_linear():
            raise ValueError("nonlinear planning model")
        return number(repn.constant) + sum(
            number(c) * variables[v.name] for v, c in zip(repn.linear_vars, repn.linear_coefs, strict=True)
        )

    for v in m.component_data_objects(pyo.Var, active=True):
        if not v.is_continuous() or v.fixed:
            raise ValueError(v.name)
        variables[v.name] = x = z3.Real(v.name)
        if v.lb is not None:
            s.add(x >= number(v.lb))
        if v.ub is not None:
            s.add(x <= number(v.ub))
    for row in m.component_data_objects(pyo.Constraint, active=True):
        body = expression(row.body)
        if row.lower is not None:
            s.add(body >= number(row.lower))
        if row.upper is not None:
            s.add(body <= number(row.upper))
    if not m.obj.active or m.obj.sense != pyo.maximize:
        raise ValueError("expected a maximization")
    return s, expression(m.obj.expr), {k: expression(v) for k, v in flows.items()}


class BackcastProofs(unittest.TestCase):
    def test_exact_cent_identity_and_price_separation(self):
        plan, recal, common, quote, outcome = z3.Ints("plan recal common quote outcome")
        b = margin_bridge(plan, recal, common, quote, outcome, comparable=True)
        blocked = margin_bridge(plan, recal, common, quote, outcome, comparable=False)
        self.assertIsNone(blocked["operating_difference"])
        self.assertIsNone(blocked["execution_and_exogenous_residual"])
        self.assertIsNone(b["unattributed_after_calibration"])
        s = z3.Solver()
        s.add(z3.Or(
            b["lp_calibration_effect"] != recal - plan,
            b["operating_difference"] != common - recal,
            b["quote_effect"] != quote - common,
            b["execution_and_exogenous_residual"] != outcome - common,
            b["total_delta"] != outcome - plan,
            b["identity_residual"] != 0,
            blocked["identity_residual"] != 0,
            blocked["unattributed_after_calibration"] != outcome - recal,
            blocked["quote_effect"] != quote - common,
            z3.And(common == recal, b["operating_difference"] != 0),
            b["operating_difference"] + b["quote_effect"] != quote - recal,
        ))
        self.assertEqual(s.check(), z3.unsat)

    def test_symbolic_objective_and_repricing(self):
        # Independent signs and units. A swapped quantity or omitted cost must break the proof.
        rates = {f.name: z3.Real(f.name) for f in fields(ORIG) if f.name.startswith(("price_", "cost_"))}
        r = SimpleNamespace(**rates)
        _, keys = planning_problem(ORIG)
        q = {k: z3.Real(k) for k in keys}
        total = planning_margin(r, q)
        expected = (
            r.price_bob*q["bob_bpd"] + r.price_jet*q["jet_bpd"]
            + r.price_ulsd*q["ulsd_bpd"] + r.price_resid*q["resid_bpd"]
            - r.price_crude_med*q["crude_med_bpd"] - r.price_crude_light*q["crude_light_bpd"]
            - r.price_crude_heavy*q["crude_heavy_bpd"] - r.price_butane*q["butane_to_bob_bpd"]
            - r.cost_var_cdu_per_bbl*q["cdu_total_bpd"] - r.cost_var_fcc_per_bbl*q["fcc_feed_bpd"]
            - r.cost_var_hcu_per_bbl*q["hcu_feed_bpd"] - r.cost_h2_per_t*q["h2_used_hcu_t_per_day"]
        )
        premium = z3.Real("premium")
        changed = SimpleNamespace(**{**rates, "price_ulsd": r.price_ulsd + premium})
        s = z3.SolverFor("QF_NRA")
        s.add(z3.Or(total != expected, planning_margin(changed, q) - total != premium*q["ulsd_bpd"]))
        self.assertEqual(s.check(), z3.unsat)

    def test_exact_bounds_on_scenario_a_solves(self):
        recal, candidate = calibrated_inputs()
        live = run_uc3_three_way_backcast(ORIG, .442, .034, ALT, assumed_delta_usd_per_day=-125000)
        for key, case in (("orig_plan", ORIG), ("recal_plan", recal), ("candidate", candidate)):
            self.assertEqual(live["cases"][key], solve_planning_lp(case))
        self.assertEqual(bc.replay_scenario_a_quotes(), (solve_planning_lp(RECAL), solve_planning_lp(ALT)))
        for case in (ORIG, RECAL, ALT, recal, candidate, replace(candidate, fixed_hcu_bpd=24000),
                     replace(ORIG, h2_hcu_headroom_t_per_day=75)):
            with self.subTest(case=case):
                s, margin, flows = exact_problem(case)
                solution = solve_planning_lp(case)
                target = z3.RealVal(str(solution["margin_usd_per_day"]))
                half_cent = z3.RealVal("0.005")
                s.push()
                for k, flow in flows.items():
                    s.add(z3.Abs(flow - z3.RealVal(str(solution["setpoints"][k]))) <= z3.RealVal("0.0000001"))
                s.add(z3.Abs(margin - target) < half_cent)
                self.assertEqual(s.check(), z3.sat)
                s.pop()
                s.add(margin >= target + half_cent)
                self.assertEqual(s.check(), z3.unsat)
        s, _, _ = exact_problem(replace(ORIG, fixed_hcu_bpd=30001))
        self.assertEqual(s.check(), z3.unsat)

    def test_nominal_feed_supply_at_the_optimum(self):
        rates = nominal_cut_yields()
        basis = yaml.safe_load(DESIGN_BASIS.read_bytes())
        recal, candidate = calibrated_inputs()
        for case, covered in (
            (recal, True), (candidate, True), (ORIG, False),
            (RECAL, False), (ALT, False),
            (replace(ALT, fcc_max_bpd=28332), False),
            (replace(ALT, fcc_max_bpd=28332, cdu_min_bpd=190000), True),
        ):
            with self.subTest(case=case):
                s, objective, q = exact_problem(case)
                actual = solve_planning_lp(case)
                s.add(objective >= z3.RealVal(str(actual["margin_usd_per_day"])) - z3.RealVal("0.005"))
                self.assertEqual(s.check(), z3.sat)
                screen = bc.assay_cut_balance(actual["setpoints"], case, basis)
                self.assertEqual(screen["VGO"]["covered"], covered)
                # A cap that repairs VGO alone still leaves other cuts short.
                self.assertEqual(set(screen), {"VGO", "NAPHTHA", "KEROSENE", "AGO", "VACUUM_RESIDUE"})
                for cut, draw in bc.required_cuts(q, case).items():
                    available = sum(z3.RealVal(str(rates[key][cut])) * q[flow] for key, flow in bc.CRUDE_FEEDS)
                    self.assertEqual(screen[cut]["covered"], covered if cut == "VGO" else case.cut_yields is not None)
                    s.push()
                    s.add((draw <= available) != screen[cut]["covered"])
                    self.assertEqual(s.check(), z3.unsat, cut)
                    s.pop()

    def test_no_overdraw_for_any_feasible_slate(self):
        rates = nominal_cut_yields()
        for case in calibrated_inputs():
            s, _, q = exact_problem(case)
            self.assertEqual(s.check(), z3.sat)
            # Independent, fixed Scenario A conversion factors, including its diesel recalibration.
            hcu, fcc = q["hcu_feed_bpd"], q["fcc_feed_bpd"]
            need = {
                "VGO": hcu + fcc,
                "NAPHTHA": q["bob_bpd"] - q["butane_to_bob_bpd"] - .310*hcu - .510*fcc,
                "KEROSENE": q["jet_bpd"] - .225*hcu,
                "AGO": q["ulsd_bpd"] - .442*hcu - .175*fcc,
                "VACUUM_RESIDUE": q["resid_bpd"] - .075*fcc,
            }
            for cut, coefficients in vars(case.cut_yields).items():
                for (key, _), y in zip(bc.CRUDE_FEEDS, coefficients, strict=True):
                    gap = rates[key][cut] - Fraction(str(y))
                    self.assertGreaterEqual(gap, 0)
                    self.assertLess(gap, Fraction(1, 10**12))
            draws = bc.required_cuts(q, case)
            self.assertEqual(set(draws), set(need))
            for cut, quantity in need.items():
                available = sum(z3.RealVal(str(rates[key][cut])) * q[flow] for key, flow in bc.CRUDE_FEEDS)
                s.push()
                s.add(z3.Or(quantity > available, draws[cut] != quantity))
                self.assertEqual(s.check(), z3.unsat, cut)
                s.pop()

    def test_chevron_blend_limit_with_exact_root_bounds(self):
        # RVP <= 9 iff (1-x)*6.8^(5/4) + x*52^(5/4) <= 9^(5/4).
        # Bracket the three positive roots with rational intervals, then
        # prove the worst ends still separate the corrected and original LPs.
        roots = []
        bounds = []
        self.assertEqual((bc.BOB_BASE_PSI, bc.BUTANE_PSI, RECAL.bob_rvp_max_psi), (6.8, 52., 9.))
        for pressure, name in ((str(bc.BOB_BASE_PSI), "base"), (str(bc.BUTANE_PSI), "butane"),
                               (str(RECAL.bob_rvp_max_psi), "cap")):
            p = Fraction(pressure)
            n = int(float(p)**1.25 * 10**6)
            lo, hi = Fraction(n, 10**6), Fraction(n+1, 10**6)
            self.assertLessEqual(lo**4, p**5)
            self.assertGreater(hi**4, p**5)
            root = z3.Real(name)
            bounds.extend([root >= z3.RealVal(str(lo)), root <= z3.RealVal(str(hi))])
            roots.append(root)
        base, butane, cap = roots
        x = z3.Real("fraction")
        index = (1-x)*base + x*butane
        s = z3.SolverFor("QF_NRA")
        s.add(*bounds, x >= 0, x <= 1)
        self.assertEqual(s.check(), z3.sat)
        s.add(z3.Or(z3.And(x <= z3.RealVal("0.034000001"), index > cap),
                    z3.And(x >= z3.RealVal("0.0486"), index <= cap)))
        self.assertEqual(s.check(), z3.unsat)
        for case, valid in ((ORIG, False), (calibrated_inputs()[0], True), (calibrated_inputs()[1], True)):
            solution = solve_planning_lp(case)
            xb = solution["setpoints"]["butane_vol_frac"]
            screen = bc.evaluate_lp_setpoints_in_wp1_physics(solution, case, .75)
            self.assertTrue(xb <= .034000001 if valid else xb >= .0486)
            self.assertEqual(screen["closed_loop_feasible"], valid)
            self.assertEqual(screen["chevron_rvp_psi"], eq.chevron_rvp_psi([1-xb, xb], [6.8, 52.]))
            self.assertEqual(screen["chevron_rvp_psi"] <= case.bob_rvp_max_psi, valid)

    def test_all_screen_combinations_and_operating_inputs(self):
        # Exhaust the live gate over independent truth values, including mixed failures.
        for flags in product((False, True), repeat=7):
            unique, same, committed, r_ok, a_ok, r_feed, a_feed = flags
            ref = replace(RECAL, fixed_hcu_bpd=24000)
            alt = replace(ALT, case_id=ALT.case_id if unique else ref.case_id,
                          fixed_hcu_bpd=24000 if committed else None, fcc_max_bpd=30000 if same else 29500)
            issues = bc._comparison_issues(ref, alt, {"closed_loop_feasible": r_ok},
                {"closed_loop_feasible": a_ok},
                {"recal_plan": {"VGO": {"covered": r_feed}}, "candidate": {"VGO": {"covered": a_feed}}})
            self.assertEqual(not issues, all(flags))
            result = margin_bridge(1, 2, 3, 4, 5, comparable=not issues)
            self.assertEqual(result["operating_difference"] is not None, all(flags))
            self.assertEqual(result["identity_residual"], 0)
        for field in fields(RECAL):
            name = field.name
            old = getattr(RECAL, name)
            if not isinstance(old, float):
                continue
            other = replace(RECAL, **{name: old + .00001})
            self.assertEqual(bc._operating_basis(RECAL) == bc._operating_basis(other),
                             name.startswith(("price_", "cost_")), name)

    @settings(max_examples=240, deadline=None, derandomize=True)
    @given(mills=st.integers(-10**12, 10**12))
    def test_signed_cent_rounding(self, mills):
        expected = (Decimal(mills) / 10).to_integral_value(rounding=ROUND_HALF_EVEN)
        self.assertEqual(bc._cents(mills / 1000), expected)

    @settings(max_examples=20, deadline=None, derandomize=True)
    @given(price=st.integers(9700, 11200), hcu=st.integers(18000, 30000))
    def test_runtime_against_fixed_dispatch(self, price, hcu):
        alt = replace(ALT, fixed_hcu_bpd=hcu, price_ulsd=price/100)
        b = run_uc3_three_way_backcast(ORIG, .442, .034, alt, assumed_delta_usd_per_day=-125000)
        self.assertEqual(b["comparison_status"], "MODEL_COMPARISON")
        q = b["cases"]["candidate"]["setpoints"]
        self.assertAlmostEqual(b["quote_effect_usd_per_day"], (price/100-104)*q["ulsd_bpd"], delta=.010001)
        self.assertAlmostEqual(b["pi_common_alt_usd_per_day"], planning_margin(RECAL, q), delta=.005001)
        self.assertLessEqual(b["operating_difference_usd_per_day"], 0)
        self.assertIsNone(b["decision_time_opportunity_usd_per_day"])
        self.assertEqual(b["identity_residual_usd_per_day"], 0)
