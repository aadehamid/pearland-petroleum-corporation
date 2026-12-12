"""UC-3 counterexamples. A changed quote, release or capacity is not a dispatch decision."""
from dataclasses import replace
import unittest

from intelligence.optimization.backcasting import run_uc3_three_way_backcast
from intelligence.optimization.planning_lp import PlanningLPInputs


class BackcastComparison(unittest.TestCase):
    plan = PlanningLPInputs(case_id="SCN-A-T125", branch_id="scn-a-baseline", hcu_max_bpd=30000.0)
    alt = replace(plan, case_id="SCN-A-UC3-ALT", branch_id="scn-a-alt",
                  delta_hcu_ulsd_yield_vol=.012, butane_max_vol_frac=.034, price_ulsd=106.0)

    def replay(self, **changes):
        return run_uc3_three_way_backcast(
            self.plan, .442, .034, replace(self.alt, **changes), 2081572.0,
            compressor_circ_fraction=.75, rvp_cap_psi=9.0,
        )

    def test_same_dispatch_never_earns_a_price_change(self):
        for price in (106, 103, 104, 105):
            with self.subTest(price=price):
                r = self.replay(price_ulsd=price)
                self.assertIsNone(r["decision_time_opportunity_usd_per_day"])
                self.assertEqual(r["cases"]["recal_plan"]["setpoints"], r["cases"]["candidate"]["setpoints"])
                self.assertEqual(r["comparison_status"], "MODEL_COMPARISON")
                self.assertEqual(r["operating_difference_usd_per_day"], 0)
                self.assertEqual(r["quote_effect_usd_per_day"], (price - 104) * 53738.75)
                self.assertEqual(r["execution_and_exogenous_residual_usd_per_day"], -107856.47)
                self.assertEqual(r["identity_residual_usd_per_day"], 0)

    def test_restricted_schedule_is_revalued_on_the_same_terms(self):
        r = self.replay(fixed_hcu_bpd=24000, price_ulsd=106, cost_h2_per_t=1651)
        self.assertEqual(r["comparison_status"], "MODEL_COMPARISON")
        flows = r["cases"]["candidate"]["setpoints"]
        self.assertEqual(flows["hcu_feed_bpd"], 24000)
        self.assertLess(r["operating_difference_usd_per_day"], 0)
        self.assertAlmostEqual(r["quote_effect_usd_per_day"],
                               2 * flows["ulsd_bpd"] - flows["h2_used_hcu_t_per_day"], delta=.01)
        self.assertIsNone(r["decision_time_opportunity_usd_per_day"])
        self.assertEqual(r["identity_residual_usd_per_day"], 0)

    def test_cap_yield_and_blend_changes_cannot_enter_the_bridge(self):
        for change in (dict(hcu_max_bpd=36000), dict(delta_hcu_ulsd_yield_vol=.02),
                       dict(butane_max_vol_frac=.06), dict(demand_bob_max_bpd=94000),
                       dict(h2_hcu_headroom_t_per_day=100)):
            with self.subTest(change=change):
                r = self.replay(**change)
                self.assertEqual(r["comparison_status"], "INCOMPARABLE")
                self.assertIsNone(r["operating_difference_usd_per_day"])
                self.assertIsNone(r["pi_feasible_alt_usd_per_day"])
                self.assertIsNone(r["identity_residual_usd_per_day"])
                self.assertIsNone(r["decision_time_opportunity_usd_per_day"])
                self.assertTrue(r["comparison_issues"])
                self.assertIn("candidate", r["cases"])
                if "hcu_max_bpd" in change or "butane_max_vol_frac" in change:
                    self.assertFalse(r["candidate_closed_loop"]["closed_loop_feasible"])

    def test_reduced_comparison_is_not_a_physical_clearance(self):
        r = self.replay()
        self.assertIsNone(r["pi_feasible_alt_usd_per_day"])
        self.assertEqual(r["pi_common_alt_usd_per_day"], 2189428.47)
        for name in ("orig_plan", "recal_plan", "candidate"):
            check = r["vgo_balance"][name]
            self.assertEqual(check["required_bpd"], 58450.0)
            self.assertAlmostEqual(check["available_bpd"], 58332.976049591336)
            self.assertFalse(check["covered"])
            self.assertAlmostEqual(check["shortfall_bpd"], 117.023950408664)
        # The solver cuts crude as well if only FCC capacity changes.
        less_fcc = run_uc3_three_way_backcast(
            replace(self.plan, fcc_max_bpd=28332.), .442, .034,
            replace(self.alt, fcc_max_bpd=28332.), assumed_delta_usd_per_day=0,
        )
        self.assertFalse(less_fcc["vgo_balance"]["candidate"]["covered"])
        # Hold the original charge too, then recheck actual gas oil production.
        inputs = replace(self.plan, cdu_min_bpd=190000., fcc_max_bpd=28332.)
        candidate = replace(self.alt, cdu_min_bpd=190000., fcc_max_bpd=28332.)
        trial = run_uc3_three_way_backcast(inputs, .442, .034, candidate, assumed_delta_usd_per_day=0)
        self.assertTrue(trial["vgo_balance"]["candidate"]["covered"])
        self.assertEqual(trial["vgo_balance"]["candidate"]["shortfall_bpd"], 0.)
        self.assertIsNone(trial["decision_time_opportunity_usd_per_day"])

    def test_distinct_identifiers_and_retained_commitments(self):
        for case in (self.plan.case_id, self.plan.case_id + "-RECAL"):
            self.assertIn("DUPLICATE_CASE_ID", self.replay(case_id=case)["comparison_issues"])
        for fixed in (None, 20000):
            b = run_uc3_three_way_backcast(
                replace(self.plan, fixed_hcu_bpd=24000), .442, .034,
                replace(self.alt, fixed_hcu_bpd=fixed), assumed_delta_usd_per_day=0,
            )
            self.assertIn("FIXED_COMMITMENT_CHANGED", b["comparison_issues"])
            self.assertIsNone(b["operating_difference_usd_per_day"])

    def test_no_relaxing_vapor_pressure_or_relabeling_a_synthetic_close(self):
        loose = run_uc3_three_way_backcast(
            self.plan, .442, .06, replace(self.alt, butane_max_vol_frac=.06),
            assumed_delta_usd_per_day=-125000., rvp_cap_psi=20.,
        )
        self.assertIn("CANDIDATE_WP1_FAILED", loose["comparison_issues"])
        self.assertIsNone(loose["pi_common_alt_usd_per_day"])
        self.assertEqual(self.replay()["realized_margin_basis"], "SCENARIO_ASSUMPTION")
        for args in ({}, dict(assumed_delta_usd_per_day=0, actual_realized_margin_usd_per_day=0),
                     dict(assumed_delta_usd_per_day=True), dict(actual_realized_margin_usd_per_day=float("inf"))):
            with self.assertRaises(ValueError):
                run_uc3_three_way_backcast(self.plan, .442, .034, self.alt, **args)
