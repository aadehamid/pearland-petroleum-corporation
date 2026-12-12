"""UC-3 counterexamples. A changed quote, release or capacity is not a dispatch decision."""
from dataclasses import replace
import unittest
from unittest.mock import patch

from intelligence.optimization import backcasting as bc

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
        for price in (106, 0, 5, 103, 104, 105, 400):
            with self.subTest(price=price):
                r = self.replay(price_ulsd=price)
                self.assertIsNone(r["decision_time_opportunity_usd_per_day"])
                self.assertFalse(r["schedule_recommended"])
                flows = r["cases"]["candidate"]["setpoints"]
                self.assertEqual(r["cases"]["recal_plan"]["setpoints"], flows)
                self.assertEqual(r["comparison_status"], "MODEL_COMPARISON")
                self.assertEqual(r["operating_difference_usd_per_day"], 0)
                self.assertAlmostEqual(r["quote_effect_usd_per_day"], (price - 104)*flows["ulsd_bpd"], delta=.010001)
                self.assertEqual(r["execution_and_exogenous_residual_usd_per_day"], -99675.99)
                self.assertEqual(r["identity_residual_usd_per_day"], 0)

    def test_issued_quote_retains_the_old_basis(self):
        reference, alt = bc.replay_scenario_a_quotes()
        self.assertEqual(reference["setpoints"], alt["setpoints"])
        self.assertEqual(alt["setpoints"]["ulsd_bpd"], 53738.75)
        self.assertAlmostEqual(alt["margin_usd_per_day"] - reference["margin_usd_per_day"], 107477.50)
        current = self.replay()
        self.assertNotEqual(reference["input_digest"], current["cases"]["recal_plan"]["input_digest"])
        self.assertEqual(current["quote_input_digest"], alt["input_digest"])
        self.assertEqual(current["quote_effect_usd_per_day"], 107436.54)

    def test_restricted_schedule_is_revalued_on_the_same_terms(self):
        operating = dict(cdu_min_bpd=190000, fcc_max_bpd=28332)
        r = run_uc3_three_way_backcast(
            replace(self.plan, **operating), .442, .034,
            replace(self.alt, **operating, fixed_hcu_bpd=24000, price_ulsd=106, cost_h2_per_t=1651),
            assumed_delta_usd_per_day=0,
        )
        self.assertIsNone(r["unattributed_after_calibration_usd_per_day"])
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
                self.assertEqual(r["identity_residual_usd_per_day"], 0)
                self.assertEqual(r["case_order"], ["orig_plan", "recal_plan", "assumed_outcome"])
                self.assertIsNone(r["decision_time_opportunity_usd_per_day"])
                self.assertTrue(r["comparison_issues"])
                self.assertIn("candidate", r["cases"])
                if "hcu_max_bpd" in change or "butane_max_vol_frac" in change:
                    self.assertFalse(r["candidate_closed_loop"]["closed_loop_feasible"])

    def test_nominal_supply_recalibration_and_limits(self):
        r = self.replay()
        self.assertIsNone(r["pi_feasible_alt_usd_per_day"])
        self.assertEqual(r["pi_common_alt_usd_per_day"], r["pi_recal_plan_usd_per_day"])
        self.assertEqual(r["pi_recal_plan_usd_per_day"], 2181247.99)
        orig = r["vgo_balance"]["orig_plan"]
        self.assertEqual(orig["required_bpd"], 58450.0)
        self.assertFalse(orig["covered"])
        self.assertAlmostEqual(orig["shortfall_bpd"], 117.023950408664)
        for name in ("recal_plan", "candidate"):
            check = r["vgo_balance"][name]
            self.assertAlmostEqual(check["available_bpd"], 58332.976049591336)
            self.assertTrue(check["covered"])
            self.assertEqual(check["shortfall_bpd"], 0)
        with self.assertRaises(ValueError):
            self.replay(vgo_yields_vol=(.4, .4, .4))
        for bad in ((True, 0., 0.), (.4, .3), (.3, .4, float("nan")), (1.1, .1, .2), [.3, .4, .5]):
            with self.assertRaises(ValueError):
                replace(self.plan, vgo_yields_vol=bad)

    def test_either_feed_failure_blocks_comparison(self):
        # Inject a supply discrepancy after HiGHS so the independent screen must catch it.
        original = bc.assay_vgo_balance
        for fail, label in ((2, "RECALIBRATED"), (3, "CANDIDATE")):
            indices = iter((1, 2, 3))
            def reduced_supply(flows, basis):
                result = original(flows, basis)
                if next(indices) == fail:
                    result.update(covered=False, shortfall_bpd=1., available_bpd=result["required_bpd"] - 1.)
                return result

            with patch.object(bc, "assay_vgo_balance", reduced_supply):
                r = self.replay()
            self.assertEqual(r["comparison_status"], "INCOMPARABLE")
            self.assertEqual(r["comparison_issues"], [label + "_VGO_SHORTFALL"])
            self.assertIsNone(r["operating_difference_usd_per_day"])
            self.assertIsNone(r["pi_common_alt_usd_per_day"])
            self.assertIsNone(r["execution_and_exogenous_residual_usd_per_day"])
            self.assertEqual(r["unattributed_after_calibration_usd_per_day"], -99675.99)
            self.assertEqual(r["identity_residual_usd_per_day"], 0)
            if fail == 2:
                self.assertFalse(r["po12b_nonzero_calibration_proven"])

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
