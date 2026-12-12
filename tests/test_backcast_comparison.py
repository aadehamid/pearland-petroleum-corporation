"""UC-3 counterexamples. A changed quote, release or capacity is not a dispatch decision."""
from dataclasses import replace
from pathlib import Path
import unittest
import hashlib
import json
import math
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
            self.plan, .442, .034, replace(self.alt, **changes), assumed_delta_usd_per_day=-125000.,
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
                self.assertEqual(r["execution_and_exogenous_residual_usd_per_day"], -76782.88)
                self.assertEqual(r["identity_residual_usd_per_day"], 0)

    def test_unchanged_rates_cannot_create_a_penny(self):
        # HiGHS 1.16.1 with Pyomo 6.11.0 returns 1775207.645 for this objective.
        # The same quantities sum to 1775207.6450000003 in Python.
        plan = replace(self.plan, price_jet=94.0000078861905)
        alt = replace(self.alt, price_jet=plan.price_jet, price_ulsd=104., fixed_hcu_bpd=20085)
        r = run_uc3_three_way_backcast(plan, .442, .034, alt, assumed_delta_usd_per_day=-125000.)
        self.assertEqual(r["rate_changes"], [])
        self.assertEqual(r["quote_effect_usd_per_day"], 0.)
        self.assertEqual(r["pi_common_alt_usd_per_day"], r["pi_quoted_alt_usd_per_day"])

    def test_archived_solver_precision_and_genuine_flow_drift(self):
        ref, alt = bc.replay_scenario_a_quotes()
        x = ref["setpoints"]["ulsd_bpd"]
        alt["setpoints"]["ulsd_bpd"] = math.nextafter(x, math.inf)
        with patch.object(bc, "solve_planning_lp", side_effect=[ref, alt]):
            bc.replay_scenario_a_quotes()
        alt["setpoints"]["ulsd_bpd"] = x + .0001
        with patch.object(bc, "solve_planning_lp", side_effect=[ref, alt]), self.assertRaises(ValueError):
            bc.replay_scenario_a_quotes()

    def test_walkthrough_and_log_reuse_the_replay_amounts(self):
        directory = Path(__file__).resolve().parents[1] / "docs/enterprise-architecture/08-implementation"
        guide = (directory / "PPC-GUIDE-001_System_Walkthrough_and_Build_Story.md").read_text()
        log = (directory / "PPC-LOG-001_Program_Build_and_Decision_Log.md").read_text()
        row = next(line for line in log.splitlines() if "| Scenario A margin comparison |" in line)
        r = self.replay()
        before, after = bc.replay_scenario_a_quotes()
        for title, key in (
            ("Recalibration", "lp_calibration_effect"),
            ("Operating difference", "operating_difference"),
            ("Unexplained", "execution_and_exogenous_residual"),
            ("Assumed difference from plan", "total_delta"),
        ):
            amount = format(r[key + "_usd_per_day"], ",.2f").replace("-", "−")
            self.assertIn(f"| {title} | {amount} |", guide)
        issued = after["margin_usd_per_day"] - before["margin_usd_per_day"]
        comparison = r["quote_effect_usd_per_day"]
        self.assertIn(f"**{comparison:,.2f} USD/day**", guide)
        self.assertIn(f"**{issued:,.2f} USD/day**", guide)
        self.assertIn(f"${issued:,.2f} daily difference in the original report and ${comparison:,.2f}", row)
        self.assertIn(f'{r["cases"]["candidate"]["setpoints"]["ulsd_bpd"]:,.5f} bbl/day', guide)

    def test_issued_quote_retains_the_old_basis(self):
        reference, alt = bc.replay_scenario_a_quotes()
        self.assertEqual(reference["setpoints"].keys(), alt["setpoints"].keys())
        for key, value in reference["setpoints"].items():
            self.assertAlmostEqual(value, alt["setpoints"][key], delta=1e-7)
        self.assertEqual(alt["setpoints"]["ulsd_bpd"], 53738.75)
        self.assertAlmostEqual(alt["margin_usd_per_day"] - reference["margin_usd_per_day"], 107477.50)
        current = self.replay()
        self.assertNotEqual(reference["input_digest"], current["cases"]["recal_plan"]["input_digest"])
        q = dict(current["quote_basis"])
        digest = q.pop("sha256")
        self.assertEqual(digest, hashlib.sha256(json.dumps(q, sort_keys=True, separators=(",", ":")).encode()).hexdigest())
        candidate = current["cases"]["candidate"]
        self.assertEqual(q["case_id"], candidate["case_id"])
        self.assertEqual(q["dispatch_input_digest"], candidate["input_digest"])
        self.assertEqual(q["setpoints"], candidate["setpoints"])
        quoted = bc.planning_margin(replace(self.plan, **q["rates"]), q["setpoints"])
        self.assertEqual(round(quoted, 2), current["pi_quoted_alt_usd_per_day"])
        self.assertNotEqual(candidate["case_id"], alt["case_id"])
        self.assertNotEqual(current["cases"]["recal_plan"]["case_id"], reference["case_id"])
        self.assertNotEqual(digest, alt["input_digest"])
        self.assertNotEqual(digest, self.replay(price_ulsd=105)["quote_basis"]["sha256"])
        self.assertEqual(current["quote_effect_usd_per_day"], 107294.39)

    def test_slice1_replays_the_issued_calibration_only(self):
        original = bc.solve_planning_lp(self.plan)
        with patch.object(bc, "nominal_design", side_effect=AssertionError("live coefficients in archive")):
            self.assertEqual(bc.replay_slice1_calibration(self.plan, original, .75),
                             {"po12b_proven": True, "backcast_identity_residual": 0.})
            self.assertFalse(bc.replay_slice1_calibration(self.plan, original, .6)["po12b_proven"])
            with self.assertRaises(ValueError):
                bc.replay_slice1_calibration(self.alt, original, .75)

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
        self.assertEqual(r["pi_recal_plan_usd_per_day"], 2158354.88)
        for cut, short in (("VGO", 117.02395041), ("NAPHTHA", 79.08628564), ("KEROSENE", 42.84639403),
                           ("AGO", 71.07677821), ("VACUUM_RESIDUE", 61.16344803)):
            orig = r["cut_balance"]["orig_plan"][cut]
            self.assertFalse(orig["covered"])
            self.assertAlmostEqual(orig["shortfall_bpd"], short)
            for name in ("recal_plan", "candidate"):
                check = r["cut_balance"][name][cut]
                self.assertAlmostEqual(check["available_bpd"], orig["available_bpd"])
                self.assertTrue(check["covered"])
                self.assertEqual(check["shortfall_bpd"], 0)
        self.assertEqual(r["cut_balance"]["orig_plan"]["VGO"]["required_bpd"], 58450.0)
        _, rates = bc.nominal_design(bc.DESIGN_BASIS.read_bytes())
        with self.assertRaises(ValueError):
            self.replay(cut_yields=replace(rates, VGO=(.4, .4, .4)))
        with self.assertRaises(ValueError):
            replace(self.plan, cut_yields=(.4, .4, .4))
        for bad in ((True, 0., 0.), (.4, .3), (.3, .4, float("nan")), (1.1, .1, .2), [.3, .4, .5]):
            with self.assertRaises(ValueError):
                replace(rates, AGO=bad)

    def test_real_issued_flows_fail_the_nominal_cut_check(self):
        original, _ = bc.replay_scenario_a_quotes()
        basis, rates = bc.nominal_design(bc.DESIGN_BASIS.read_bytes())
        ref = replace(self.alt, cut_yields=rates, price_ulsd=104.)
        drift = bc.assay_cut_balance(original["setpoints"], ref, basis)
        self.assertEqual(len(drift), 5)
        self.assertTrue(all(not row["covered"] for row in drift.values()))
        # Independently exercise the boundary on a rounded solver output.
        q = bc.solve_planning_lp(ref)["setpoints"]
        bound = bc.assay_cut_balance(q, ref, basis)["VGO"]["available_bpd"]
        q["fcc_feed_bpd"] = math.nextafter(bound + 1e-7 - q["hcu_feed_bpd"], math.inf)
        self.assertTrue(bc.assay_cut_balance(q, ref, basis)["VGO"]["covered"])
        q["fcc_feed_bpd"] += 1e-7
        self.assertFalse(bc.assay_cut_balance(q, ref, basis)["VGO"]["covered"])

    def test_either_feed_failure_blocks_comparison(self):
        original = bc.assay_cut_balance
        for cut in ("VGO", "NAPHTHA", "KEROSENE", "AGO", "VACUUM_RESIDUE"):
            for fail, label in ((2, "RECALIBRATED"), (3, "CANDIDATE")):
                indices = iter((1, 2, 3))

                def reduced_supply(flows, inputs, basis):
                    result = original(flows, inputs, basis)
                    if next(indices) == fail:
                        row = result[cut]
                        row.update(covered=False, shortfall_bpd=1., available_bpd=row["required_bpd"] - 1.)
                    return result

                with patch.object(bc, "assay_cut_balance", reduced_supply):
                    r = self.replay()
                self.assertEqual(r["comparison_status"], "INCOMPARABLE")
                self.assertEqual(r["comparison_issues"], [f"{label}_{cut}_SHORTFALL"])
                self.assertIsNone(r["operating_difference_usd_per_day"])
                self.assertIsNone(r["pi_common_alt_usd_per_day"])
                self.assertIsNone(r["execution_and_exogenous_residual_usd_per_day"])
                self.assertEqual(r["unattributed_after_calibration_usd_per_day"], -76782.88)
                self.assertEqual(r["identity_residual_usd_per_day"], 0)
                if fail == 2:
                    self.assertFalse(r["po12b_nonzero_calibration_proven"])

    def test_synthetic_scalar_and_assumption_are_distinct(self):
        supplied = run_uc3_three_way_backcast(self.plan, .442, .034, self.alt, 2081572.)
        self.assertEqual(supplied["provenance_class"], "ESTIMATED")
        self.assertEqual(supplied["realized_margin_basis"], "SYNTHETIC")
        self.assertEqual(supplied["pi_actual_usd_per_day"], 2081572.)
        self.assertIsNone(supplied["assumed_outcome_usd_per_day"])
        self.assertEqual(supplied["case_order"][-1], "supplied_synthetic_outcome")
        self.assertIsNone(supplied["decision_time_opportunity_usd_per_day"])
        assumed = self.replay()
        self.assertIsNone(assumed["pi_actual_usd_per_day"])
        self.assertEqual(assumed["assumed_outcome_usd_per_day"], 2081572.)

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
