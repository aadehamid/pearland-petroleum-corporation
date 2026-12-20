#!/usr/bin/env python3
"""Tests for J16 (#137): material, energy, and utility limits constraining simulated plans."""
from __future__ import annotations

import itertools
import math
import sys
import tempfile
import time
import unittest
from fractions import Fraction
from pathlib import Path
from types import MappingProxyType

from generators import equations as eq
from intelligence.optimization.resource_constraints import (
    BOILER_EFFICIENCY,
    SMR_GAS_PER_H2_KG_PER_KG,
    SRU_CAPACITY_T_PER_DAY,
    SRU_RECOVERY_FRAC,
    UtilityBasis,
    UtilityDemand,
    UtilityPriceBook,
    allocate_shared_utility,
    audit_monthly_plan_constraints,
    check_plan_route_and_treatment,
    detect_world_kernel_factor_discrepancies,
    evaluate_h2_ledger,
    evaluate_hcu_independent_bounds,
    evaluate_steam_fuel_power_sru_accounts,
    evaluate_utility_cost,
    load_refinery_a_utility_basis,
    solve_constrained_planning_lp,
    sweep_fcc_108_envelope,
    validate_utility_basis,
    verify_allocation_conservation,
)


class TestJ16MonthlyPlanAndRoutes(unittest.TestCase):
    def test_m01_and_all_12_months_reproduce_assay_cut_shortfalls(self) -> None:
        m01_audit = audit_monthly_plan_constraints(month_index=1)
        self.assertEqual(m01_audit["provenance_class"], "SCENARIO_ASSUMPTION")
        self.assertEqual(len(m01_audit["months"]), 1)
        self.assertEqual(m01_audit["months"][0]["code"], "M01")
        m01_sf = m01_audit["months"][0]["shortfalls_bpd"]
        # Primary constrained LP enforces EQ-04 nominal cuts inside HiGHS: zero active shortfalls.
        self.assertEqual(m01_sf, {})
        m01_report = m01_audit["reports"][0]
        # Unconstrained baseline diagnostic still reproduces the original assay cut shortfalls.
        m01_diag_sf = m01_report.utility_ledgers["baseline_lp_diagnostic"]["cut_shortfalls_bpd"]
        for cut, expected in (
            ("VGO", 110.317),
            ("NAPHTHA", 75.683),
            ("KEROSENE", 40.844),
            ("AGO", 67.673),
            ("VACUUM_RESIDUE", 57.059),
        ):
            self.assertIn(cut, m01_diag_sf)
            self.assertAlmostEqual(m01_diag_sf[cut], expected, delta=0.05)
        self.assertEqual(m01_report.provenance_class, "DERIVED")
        self.assertTrue(m01_report.feasible)
        self.assertEqual(m01_report.cost_status, "UNKNOWN_PRICE")
        self.assertIsNone(m01_report.total_cost_usd)
        self.assertIn("hcu_bounds", m01_report.utility_ledgers)
        self.assertIn("fcc_nominal", m01_report.utility_ledgers)
        self.assertEqual(m01_report.utility_ledgers["utilities"]["missing_intensity_factors"], ())
        self.assertEqual(m01_report.utility_ledgers["constrained_lp"]["missing_intensity_factors"], ())

        # Full 12-month trace (M01..M12).
        full = audit_monthly_plan_constraints(month_index=None)
        self.assertEqual(len(full["months"]), 12)
        expected_codes = tuple(f"M{i:02d}" for i in range(1, 13))
        self.assertEqual(tuple(m["code"] for m in full["months"]), expected_codes)
        self.assertFalse(full["any_shortfall"])
        self.assertEqual(full["shortfall_months"], ())
        for mrec in full["months"]:
            self.assertEqual(mrec["shortfalls_bpd"], {})
            self.assertTrue(mrec["constrained_lp"]["all_cuts_covered"])
            self.assertEqual(mrec["constrained_lp"]["missing_intensity_factors"], ())
            self.assertTrue(mrec["report"].utility_ledgers["baseline_lp_diagnostic"]["cut_shortfalls_bpd"])
        for cut_name, rec in full["lagged_vs_eq04_cut_deltas"].items():
            for delta in rec["delta"]:
                self.assertGreater(delta, 0.0, msg=f"Expected lagged > EQ-04 on {cut_name}")

    def test_route_and_treatment_eligibility_blocks_untreated_and_bypass(self) -> None:
        ok, reasons = check_plan_route_and_treatment(
            grade="ULSD", route="TK-301->TERM-01", treatment="DHT_HYDROTREATED"
        )
        self.assertTrue(ok)
        self.assertEqual(reasons, ())

        ok_lsr, r_lsr = check_plan_route_and_treatment(
            grade="REGULAR",
            route="TK-303->TERM-01",
            treatment="UNTREATED_LSR",
            contains_untreated_lsr=True,
        )
        self.assertFalse(ok_lsr)
        self.assertIn("UNTREATED_LSR_FORBIDDEN", r_lsr)
        self.assertIn("FORBIDDEN_TREATMENT:UNTREATED_LSR", r_lsr)

        ok_lco, r_lco = check_plan_route_and_treatment(
            grade="ULSD",
            route="TK-301->TERM-01",
            treatment="UNHYDROTREATED_LCO",
            contains_unhydrotreated_lco=True,
        )
        self.assertFalse(ok_lco)
        self.assertIn("UNHYDROTREATED_LCO_FORBIDDEN", r_lco)
        self.assertIn("FORBIDDEN_TREATMENT:UNHYDROTREATED_LCO", r_lco)

        ok_byp, r_byp = check_plan_route_and_treatment(
            grade="ULSD", route="BYPASS->TERM-01", treatment="DHT_HYDROTREATED"
        )
        self.assertFalse(ok_byp)
        self.assertIn("UNAPPROVED_ROUTE:BYPASS->TERM-01", r_byp)

        ok_dst, r_dst = check_plan_route_and_treatment(
            grade="CRUDE_FEEDSTOCK", route="TK-101H->TERM-01", treatment="CRUDE_ASSAY_VERIFIED"
        )
        self.assertFalse(ok_dst)
        self.assertIn("UNAPPROVED_ROUTE:TK-101H->TERM-01", r_dst)

    def test_unit_outage_reports_limiting_constraint_unserved_and_inventory_delta(self) -> None:
        smr_out = audit_monthly_plan_constraints(month_index=1, outage_unit="SMR")
        rep = smr_out["reports"][0]
        self.assertEqual(rep.provenance_class, "SCENARIO_ASSUMPTION")
        self.assertFalse(rep.feasible)
        self.assertEqual(rep.limiting_constraint, "OUTAGE:SMR")
        self.assertEqual(rep.utility_ledgers["h2"]["smr_effective_t_per_day"], 0.0)
        self.assertTrue(rep.utility_ledgers["h2"]["feasible"])
        self.assertLessEqual(rep.utility_ledgers["constrained_lp"]["setpoints"]["h2_used_hcu_t_per_day"], 18.0 + 1e-6)
        self.assertGreater(rep.utility_ledgers["baseline_lp_diagnostic"]["hcu_h2_req_t_per_day"], 18.0)
        self.assertIn("UNIT_OUTAGE:SMR", rep.disqualification_reasons)
        self.assertIn("OUTAGE_SMR_CAPACITY_LOSS_T_PER_DAY", rep.inventory_delta)
        self.assertIn("H2_HEADROOM_T_PER_DAY", rep.inventory_delta)
        self.assertLessEqual(rep.utility_ledgers["utilities"]["h2_consumed_t_per_day"], 73.0)
        self.assertAlmostEqual(
            rep.utility_ledgers["utilities"]["h2_consumed_t_per_day"],
            sum(rep.utility_ledgers["h2"]["allocated_by_consumer"].values()),
            places=9,
        )

        hcu_out = audit_monthly_plan_constraints(month_index=1, outage_unit="HCU")
        hcu_rep = hcu_out["reports"][0]
        self.assertFalse(hcu_rep.feasible)
        self.assertEqual(hcu_rep.limiting_constraint, "OUTAGE:HCU")
        self.assertIn("UNIT_OUTAGE:HCU", hcu_rep.disqualification_reasons)
        self.assertLess(hcu_rep.inventory_delta["OUTAGE_CAPACITY_LOSS_BPD"], 0.0)

        dht_out = audit_monthly_plan_constraints(month_index=1, outage_unit="DHT")
        dht_rep = dht_out["reports"][0]
        self.assertFalse(dht_rep.feasible)
        self.assertEqual(dht_rep.limiting_constraint, "OUTAGE:DHT")
        self.assertIn("UNIT_OUTAGE:DHT", dht_rep.disqualification_reasons)
        self.assertNotIn("UNHYDROTREATED_LCO_FORBIDDEN", dht_rep.disqualification_reasons)
        self.assertNotIn("ULSD:DHT_OUTAGE", dht_rep.unserved_by_consumer)
        dht_sp = dht_rep.utility_ledgers["constrained_lp"]["setpoints"]
        self.assertLessEqual(dht_sp["ulsd_bpd"], 0.430 * dht_sp["hcu_feed_bpd"] + 1e-4)

        # Invalid/unknown outage_unit fails loudly.
        with self.assertRaisesRegex(ValueError, "UNKNOWN_OUTAGE_UNIT"):
            audit_monthly_plan_constraints(month_index=1, outage_unit="TYPO")
        with self.assertRaisesRegex(ValueError, "INVALID_OUTAGE_UNIT"):
            audit_monthly_plan_constraints(month_index=1, outage_unit=123)  # type: ignore[arg-type]

    def test_constrained_lp_enforces_cuts_h2_outages_and_utilities_in_highs(self) -> None:
        from intelligence.optimization.planning_lp import PlanningLPInputs

        # 1. M01 constrained LP enforces EQ-04 assay cuts directly inside HiGHS and derives SRU sulfur from crude slate.
        m01 = audit_monthly_plan_constraints(month_index=1)
        clp = m01["months"][0]["constrained_lp"]
        self.assertEqual(clp["feasibility_status"], "FEASIBLE")
        self.assertTrue(clp["all_cuts_covered"])
        self.assertAlmostEqual(clp["pre_h2_headroom_t_per_day"], 125.0, places=9)
        self.assertNotAlmostEqual(clp["sulfur_to_sru_t_per_day"], 120.0, places=2)
        self.assertAlmostEqual(
            m01["reports"][0].utility_ledgers["utilities"]["sru"]["sulfur_in_t_per_day"],
            clp["sulfur_to_sru_t_per_day"],
            places=6,
        )
        # Default audit loads the SCENARIO_ASSUMPTION utility basis (no omitted steam/power).
        self.assertEqual(m01["reports"][0].utility_ledgers["utilities"]["missing_intensity_factors"], ())
        self.assertEqual(clp["missing_intensity_factors"], ())
        self.assertIsNotNone(clp["steam_demand_t_per_day"])
        self.assertIsNotNone(clp["power_demand_mw"])

        # Explicit opt-out reports missing D08 steam/power intensity factors instead of faking 0.0.
        m01_no_ub = audit_monthly_plan_constraints(month_index=1, use_default_utility_basis=False)
        self.assertFalse(m01_no_ub["reports"][0].feasible)
        missing = m01_no_ub["reports"][0].utility_ledgers["utilities"]["missing_intensity_factors"]
        self.assertIn("steam_demand_t_per_day", missing)
        self.assertIn("power_intensity_mw", missing)

        # Default solve_constrained_planning_lp loads the utility basis when groups are omitted,
        # while partial groups and explicit use_default_utility_basis=False stay fail-closed.
        scn_a_lp_in = PlanningLPInputs(
            case_id="SCN-A-T125-DEFAULT-UB",
            branch_id="scn-a-t125",
            price_bob=96.0,
            price_ulsd=108.0,
            price_crude_med=72.0,
            cdu_max_bpd=190_000.0,
            hcu_max_bpd=30_000.0,
            fcc_max_bpd=62_000.0,
            bob_rvp_max_psi=9.0,
        )
        t125_default = solve_constrained_planning_lp(scn_a_lp_in)
        self.assertEqual(t125_default["feasibility_status"], "FEASIBLE")
        self.assertEqual(t125_default["missing_intensity_factors"], ())
        self.assertAlmostEqual(t125_default["steam_demand_t_per_day"], 2850.0, places=6)
        self.assertAlmostEqual(t125_default["power_demand_mw"], 66.5, places=6)
        partial_default = solve_constrained_planning_lp(scn_a_lp_in, steam_intensity_t_per_kbbl=15.0)
        self.assertEqual(partial_default["feasibility_status"], "INFEASIBLE")
        self.assertIn("MISSING_FACTOR:steam_available_t_per_day", partial_default["disqualification_reasons"])
        t125_opt_out = solve_constrained_planning_lp(scn_a_lp_in, use_default_utility_basis=False)
        self.assertIn("steam_intensity_t_per_kbbl", t125_opt_out["missing_intensity_factors"])
        self.assertIn("power_intensity_mw_per_kbbl", t125_opt_out["missing_intensity_factors"])
        with self.assertRaisesRegex(ValueError, "use_default_utility_basis must be bool"):
            solve_constrained_planning_lp(scn_a_lp_in, use_default_utility_basis="true")  # type: ignore[arg-type]

        # compute_constrained_lp_input_digest matches solve_constrained_planning_lp defaults for both modes.
        from intelligence.optimization.resource_constraints import compute_constrained_lp_input_digest
        self.assertEqual(
            t125_default["input_digest"],
            compute_constrained_lp_input_digest(t125_default["base_lp_input_digest"]),
        )
        self.assertEqual(
            t125_opt_out["input_digest"],
            compute_constrained_lp_input_digest(
                t125_opt_out["base_lp_input_digest"], use_default_utility_basis=False
            ),
        )

        # 2. SMR outage constrains the LP itself before HiGHS solves (headroom drops 125 -> 18 t/day).
        smr = audit_monthly_plan_constraints(month_index=1, outage_unit="SMR")
        sclp = smr["months"][0]["constrained_lp"]
        self.assertEqual(sclp["feasibility_status"], "FEASIBLE")
        self.assertAlmostEqual(sclp["pre_h2_headroom_t_per_day"], 18.0, places=9)
        self.assertLessEqual(sclp["setpoints"]["h2_used_hcu_t_per_day"], 18.0 + 1e-6)
        self.assertLess(sclp["setpoints"]["hcu_feed_bpd"], 6230.0)

        # Mandatory H2 deficit under SMR outage disqualifies the constrained LP directly.
        smr_infeas = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="SMR-DEFICIT", branch_id="b"),
            outage_unit="SMR",
            reformer_h2_t_per_day=40.0,
        )
        self.assertEqual(smr_infeas["feasibility_status"], "INFEASIBLE")
        self.assertIsNone(smr_infeas["setpoints"])

        # 3. Tight power, steam, fuel gas, and SRU limits curtail or disqualify the LP directly inside HiGHS.
        pwr_tight = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="PWR-TIGHT", branch_id="b"),
            power_intensity_mw_per_kbbl=0.2,
            power_available_mw=25.0,
        )
        self.assertEqual(pwr_tight["feasibility_status"], "FEASIBLE")
        self.assertLessEqual(pwr_tight["setpoints"]["cdu_total_bpd"], 125000.0 + 1e-3)
        self.assertLessEqual(pwr_tight["power_demand_mw"], 25.0 + 1e-6)

        pwr_infeas = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="PWR-FAIL", branch_id="b"),
            power_intensity_mw_per_kbbl=0.2,
            power_available_mw=15.0,
        )
        self.assertEqual(pwr_infeas["feasibility_status"], "INFEASIBLE")

        steam_tight = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="STEAM-TIGHT", branch_id="b"),
            steam_intensity_t_per_kbbl=10.0,
            steam_available_t_per_day=1200.0,
            fuel_gas_boiler_lhv_ratio=0.05,
        )
        self.assertEqual(steam_tight["feasibility_status"], "FEASIBLE")
        self.assertLessEqual(steam_tight["steam_demand_t_per_day"], 1200.0 + 1e-6)
        self.assertNotIn("fuel_gas_boiler_lhv_ratio", steam_tight["missing_intensity_factors"])

        # Non-degenerate minimum required SMR H2 tracks solved HCU H2 and respects 54.0 t/day floor.
        self.assertAlmostEqual(
            clp["smr_h2_needed_t_per_day"],
            max(54.0, 55.0 + clp["setpoints"]["h2_used_hcu_t_per_day"] - 73.0),
            places=6,
        )

        # Missing boiler LHV ratio fails closed (INFEASIBLE, setpoints=None) instead of defaulting boiler fuel to 0.0.
        steam_no_lhv = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="STEAM-NO-LHV", branch_id="b"),
            steam_intensity_t_per_kbbl=10.0,
            steam_available_t_per_day=1200.0,
        )
        self.assertEqual(steam_no_lhv["feasibility_status"], "INFEASIBLE")
        self.assertIsNone(steam_no_lhv["setpoints"])
        self.assertIn("fuel_gas_boiler_lhv_ratio", steam_no_lhv["missing_intensity_factors"])
        self.assertIn("MISSING_FACTOR:fuel_gas_boiler_lhv_ratio", steam_no_lhv["disqualification_reasons"])

        # Outage-masked parameters are validated before masking (no NaN/inf/bool/negative bypass).
        for bad_val in (math.nan, math.inf, -1.0, True):
            with self.assertRaises(ValueError):
                solve_constrained_planning_lp(
                    PlanningLPInputs(case_id="SMR-BAD", branch_id="b"),
                    outage_unit="SMR",
                    smr_h2_t_per_day=bad_val,  # type: ignore[arg-type]
                )
            with self.assertRaises(ValueError):
                solve_constrained_planning_lp(
                    PlanningLPInputs(case_id="DHT-BAD", branch_id="b"),
                    outage_unit="DHT",
                    dht_h2_t_per_day=bad_val,  # type: ignore[arg-type]
                )

        # Online SMR turndown floor (54.0 t/day -> 189.0 t/day fuel gas): 150.0 is INFEASIBLE, 250.0 curtails legally.
        fg_below_floor = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="FG-BELOW-FLOOR", branch_id="b"),
            fuel_gas_available_t_per_day=150.0,
            use_default_utility_basis=False,
        )
        self.assertEqual(fg_below_floor["feasibility_status"], "INFEASIBLE")

        fg_tight = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="FG-TIGHT", branch_id="b"),
            fuel_gas_available_t_per_day=250.0,
            use_default_utility_basis=False,
        )
        self.assertEqual(fg_tight["feasibility_status"], "FEASIBLE")
        self.assertGreaterEqual(fg_tight["smr_h2_needed_t_per_day"], 54.0 - 1e-6)
        self.assertLessEqual(fg_tight["smr_h2_needed_t_per_day"] * SMR_GAS_PER_H2_KG_PER_KG, 250.0 + 1e-6)
        self.assertLess(fg_tight["setpoints"]["hcu_feed_bpd"], 36000.0)

        # DHT outage unconditionally solves FEASIBLE with ULSD capped at HCU output and excludes AGO sulfur from SRU.
        dht_clp = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="DHT-OUT", branch_id="b"),
            outage_unit="DHT",
        )
        self.assertEqual(dht_clp["provenance_class"], "SCENARIO_ASSUMPTION")
        self.assertEqual(dht_clp["output_provenance_class"], "ESTIMATED")
        self.assertEqual(dht_clp["feasibility_status"], "FEASIBLE")
        self.assertLessEqual(
            dht_clp["setpoints"]["ulsd_bpd"],
            0.430 * dht_clp["setpoints"]["hcu_feed_bpd"] + 1e-4,
        )
        import yaml
        from intelligence.optimization.resource_constraints import (
            DESIGN_BASIS_PATH,
            _lp_crude_sulfur_t_per_bbl,
        )
        basis = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))
        sl_v, sm_v, sh_v = _lp_crude_sulfur_t_per_bbl(basis, cuts_routed_to_sru=("VGO",))
        sl_va, sm_va, sh_va = _lp_crude_sulfur_t_per_bbl(basis, cuts_routed_to_sru=("VGO", "AGO"))
        sp_d = dht_clp["setpoints"]
        exp_vgo_s = sl_v * sp_d["crude_light_bpd"] + sm_v * sp_d["crude_med_bpd"] + sh_v * sp_d["crude_heavy_bpd"]
        exp_both_s = sl_va * sp_d["crude_light_bpd"] + sm_va * sp_d["crude_med_bpd"] + sh_va * sp_d["crude_heavy_bpd"]
        self.assertAlmostEqual(dht_clp["sulfur_to_sru_t_per_day"], exp_vgo_s, places=6)
        self.assertLess(dht_clp["sulfur_to_sru_t_per_day"], exp_both_s)

        # Provenance and digest sensitivity across utility/outage parameters.
        self.assertEqual(m01["months"][0]["constrained_lp"]["provenance_class"], "ESTIMATED")
        self.assertEqual(m01["months"][0]["constrained_lp"]["output_provenance_class"], "ESTIMATED")
        self.assertNotEqual(fg_tight["input_digest"], fg_below_floor["input_digest"])
        self.assertNotEqual(fg_tight["input_digest"], pwr_tight["input_digest"])

        # Audit utility accounts stay consistent with ONE plan (no cross-plan mixing or fake MISSING_FACTOR).
        audit_fg = audit_monthly_plan_constraints(
            month_index=1, fuel_gas_available_t_per_day=250.0, use_default_utility_basis=False
        )
        u_fg = audit_fg["reports"][0].utility_ledgers["utilities"]
        self.assertEqual(u_fg["utility_account_plan_source"], "CONSTRAINED_LP")
        self.assertTrue(u_fg["fuel_gas_allocation"]["feasible"])

        audit_pwr_inf = audit_monthly_plan_constraints(
            month_index=1,
            steam_intensity_t_per_kbbl=10.0,
            steam_available_t_per_day=2000.0,
            fuel_gas_boiler_lhv_ratio=0.05,
            power_intensity_mw_per_kbbl=0.2,
            power_available_mw=15.0,
        )
        rep_pi = audit_pwr_inf["reports"][0]
        u_pi = rep_pi.utility_ledgers["utilities"]
        self.assertEqual(u_pi["utility_account_plan_source"], "CONSTRAINED_LP_INFEASIBLE")
        self.assertEqual(u_pi["status"], "INFEASIBLE")
        self.assertEqual(u_pi["cost_status"], "UNAVAILABLE_INFEASIBLE_PLAN")
        self.assertFalse(u_pi["feasible"])
        self.assertEqual(rep_pi.limiting_constraint, "POWER_CAP_EXCEEDED")
        self.assertIsNone(rep_pi.utility_ledgers["fcc_nominal"]["coke_burned_t_per_day"])
        self.assertIsNone(rep_pi.utility_ledgers["fcc_nominal"]["energy_residual_rel"])
        self.assertEqual(u_pi["missing_intensity_factors"], ())
        self.assertIn("POWER_CAP_EXCEEDED", rep_pi.disqualification_reasons)

        # Infeasible LP with omitted D08 factors keeps canonical MISSING_FACTOR:* tags matching the feasible path.
        audit_fg_inf = audit_monthly_plan_constraints(
            month_index=1, fuel_gas_available_t_per_day=150.0, use_default_utility_basis=False
        )
        rep_fg_inf = audit_fg_inf["reports"][0]
        u_fg_inf = rep_fg_inf.utility_ledgers["utilities"]
        self.assertIn("steam_demand_t_per_day", u_fg_inf["missing_intensity_factors"])
        self.assertIn("power_intensity_mw", u_fg_inf["missing_intensity_factors"])
        self.assertIn("MISSING_FACTOR:steam_demand_t_per_day", u_fg_inf["disqualification_reasons"])
        self.assertIn("MISSING_FACTOR:power_intensity_mw", u_fg_inf["disqualification_reasons"])
        self.assertIn("MISSING_FACTOR:steam_demand_t_per_day", rep_fg_inf.disqualification_reasons)
        self.assertIn("MISSING_FACTOR:power_intensity_mw", rep_fg_inf.disqualification_reasons)
        self.assertNotIn("MISSING_FACTOR:steam_intensity_t_per_kbbl", rep_fg_inf.disqualification_reasons)
        self.assertNotIn("MISSING_FACTOR:power_intensity_mw_per_kbbl", rep_fg_inf.disqualification_reasons)

        # Partial missing steam_available_t_per_day keeps its canonical name (never mislabeled steam_demand).
        audit_st_part = audit_monthly_plan_constraints(
            month_index=1,
            steam_intensity_t_per_kbbl=10.0,
            fuel_gas_boiler_lhv_ratio=0.05,
            use_default_utility_basis=False,
        )
        rep_st_part = audit_st_part["reports"][0]
        u_st_part = rep_st_part.utility_ledgers["utilities"]
        self.assertIn("steam_available_t_per_day", u_st_part["missing_intensity_factors"])
        self.assertNotIn("steam_demand_t_per_day", u_st_part["missing_intensity_factors"])
        self.assertIn("MISSING_FACTOR:steam_available_t_per_day", rep_st_part.disqualification_reasons)
        self.assertNotIn("MISSING_FACTOR:steam_demand_t_per_day", rep_st_part.disqualification_reasons)
        self.assertIn(rep_st_part.limiting_constraint, rep_st_part.disqualification_reasons)

        # Partial inputs whose raw LP names differ from canonical utility names must not leak into limiting_constraint.
        _steam_ok = {
            "steam_intensity_t_per_kbbl": 10.0,
            "steam_available_t_per_day": 2000.0,
            "fuel_gas_boiler_lhv_ratio": 0.05,
        }
        for kwargs, expected_limiting, expected_tag in (
            ({"power_intensity_mw_per_kbbl": 0.2}, "MISSING_FACTOR:steam_demand_t_per_day", "MISSING_FACTOR:power_supply_or_demand_mw"),
            ({**_steam_ok, "power_intensity_mw_per_kbbl": 0.2}, "MISSING_FACTOR:power_supply_or_demand_mw", "MISSING_FACTOR:power_supply_or_demand_mw"),
            ({**_steam_ok, "power_available_mw": 25.0}, "MISSING_FACTOR:power_supply_or_demand_mw", "MISSING_FACTOR:power_supply_or_demand_mw"),
            ({"steam_available_t_per_day": 1200.0}, "MISSING_FACTOR:steam_demand_t_per_day", "MISSING_FACTOR:steam_demand_t_per_day"),
        ):
            with self.subTest(partial_kwargs=kwargs):
                part_rep = audit_monthly_plan_constraints(
                    month_index=1, use_default_utility_basis=False, **kwargs
                )["reports"][0]
                part_u = part_rep.utility_ledgers["utilities"]
                self.assertEqual(part_rep.limiting_constraint, expected_limiting)
                self.assertEqual(part_u["limiting_constraint"], expected_limiting)
                self.assertEqual(part_rep.utility_ledgers["hcu_bounds"]["binding_constraint"], expected_limiting)
                self.assertIn(expected_tag, part_rep.disqualification_reasons)
                self.assertIn(expected_tag, part_u["disqualification_reasons"])
                self.assertNotIn("MISSING_FACTOR:power_intensity_mw_per_kbbl", part_rep.disqualification_reasons)
                self.assertNotIn("MISSING_FACTOR:power_available_mw", part_rep.disqualification_reasons)

        # Infeasible LP under SMR outage + mandatory H2 deficit preserves unserved H2 and headroom.
        audit_smr_def = audit_monthly_plan_constraints(
            month_index=1, outage_unit="SMR", reformer_h2_t_per_day=40.0
        )
        rep_smr_def = audit_smr_def["reports"][0]
        self.assertFalse(rep_smr_def.feasible)
        self.assertIn("H2:DHT", rep_smr_def.unserved_by_consumer)
        self.assertAlmostEqual(rep_smr_def.unserved_by_consumer["H2:DHT"], 15.0, places=6)
        self.assertIn("H2_HEADROOM_T_PER_DAY", rep_smr_def.inventory_delta)
        self.assertIn("MANDATORY_DEFICIT:DHT", rep_smr_def.disqualification_reasons)

        # Upfront validation rejects invalid sulfur_to_sru_t_per_day and price_book even when LP is infeasible.
        for bad_s in (math.nan, -10.0, True):
            with self.assertRaises(ValueError):
                audit_monthly_plan_constraints(
                    month_index=1,
                    fuel_gas_available_t_per_day=150.0,
                    sulfur_to_sru_t_per_day=bad_s,  # type: ignore[arg-type]
                )
        with self.assertRaises(TypeError):
            audit_monthly_plan_constraints(
                month_index=1,
                fuel_gas_available_t_per_day=150.0,
                price_book="not-a-book",  # type: ignore[arg-type]
            )
        audit_sru_over = audit_monthly_plan_constraints(
            month_index=1,
            fuel_gas_available_t_per_day=150.0,
            sulfur_to_sru_t_per_day=300.0,
            use_default_utility_basis=False,
        )
        rep_sru_over = audit_sru_over["reports"][0]
        u_sru_over_reasons = rep_sru_over.utility_ledgers["utilities"]["disqualification_reasons"]
        self.assertIn("SRU_CAPACITY_EXCEEDED", rep_sru_over.disqualification_reasons)
        self.assertLess(
            u_sru_over_reasons.index("SRU_CAPACITY_EXCEEDED"),
            u_sru_over_reasons.index("MISSING_FACTOR:steam_demand_t_per_day"),
        )
        # Hard physical SRU violation takes precedence over missing optional factors in limiting_constraint.
        rep_sru_part = audit_monthly_plan_constraints(
            month_index=1,
            power_intensity_mw_per_kbbl=0.2,
            sulfur_to_sru_t_per_day=300.0,
            use_default_utility_basis=False,
        )["reports"][0]
        self.assertEqual(rep_sru_part.limiting_constraint, "SRU_CAPACITY_EXCEEDED")
        self.assertEqual(rep_sru_part.utility_ledgers["utilities"]["limiting_constraint"], "SRU_CAPACITY_EXCEEDED")
        self.assertEqual(rep_sru_part.utility_ledgers["hcu_bounds"]["binding_constraint"], "SRU_CAPACITY_EXCEEDED")

        # Exact-Fraction cap check enforces eff_inputs.h2_hcu_headroom_t_per_day even if smr_h2_t_per_day is higher.
        # HCU intensity = 0.0028907 t/bbl -> 75.0 / 0.0028907 bpd hits 75.0 t/day; +5e-8 t/day must reject.
        from intelligence.optimization.planning_lp import PlanningLPInputs as _PLP
        h2_int = _PLP(case_id="X", branch_id="b").hcu_h2_intensity_t_per_kbbl / 1000.0
        h2_over_bpd = (75.0 + 5e-8) / h2_int
        h2_slack = solve_constrained_planning_lp(
            _PLP(case_id="H2-SLACK", branch_id="b", hcu_max_bpd=30000.0, h2_hcu_headroom_t_per_day=75.0, fixed_hcu_bpd=h2_over_bpd),
            smr_h2_t_per_day=107.0,
        )
        self.assertEqual(h2_slack["feasibility_status"], "INFEASIBLE")
        self.assertIsNone(h2_slack["setpoints"])

        # Sub-tolerance perturbation (+1e-10 t/day << HiGHS 1e-7 primal slack) also rejects pre-solve.
        h2_sub_ulp = solve_constrained_planning_lp(
            _PLP(
                case_id="H2-SUB-ULP",
                branch_id="b",
                hcu_max_bpd=30000.0,
                h2_hcu_headroom_t_per_day=75.0,
                fixed_hcu_bpd=(75.0 + 1e-10) / h2_int,
            ),
            smr_h2_t_per_day=107.0,
        )
        self.assertEqual(h2_sub_ulp["feasibility_status"], "INFEASIBLE")
        self.assertEqual(h2_sub_ulp["termination_condition"], "pre_solve_h2_headroom_exceeded")
        h2_smr_sub_ulp = solve_constrained_planning_lp(
            _PLP(
                case_id="H2-SMR-SUB-ULP",
                branch_id="b",
                hcu_max_bpd=30000.0,
                fixed_hcu_bpd=(18.0 + 1e-10) / h2_int,
            ),
            outage_unit="SMR",
        )
        self.assertEqual(h2_smr_sub_ulp["feasibility_status"], "INFEASIBLE")
        self.assertEqual(h2_smr_sub_ulp["termination_condition"], "pre_solve_h2_headroom_exceeded")

        # Exact Fraction fuel-gas conservation counterexample (fg_cap=246.0, heater_fg=1 - 7*2^-47).
        audit_ulp = audit_monthly_plan_constraints(
            month_index=1,
            fuel_gas_available_t_per_day=246.0,
            heater_fuel_gas_t_per_day=1.0 - 7.0 * 2.0**-47,
            use_default_utility_basis=False,
        )
        clp_ulp = audit_ulp["months"][0]["constrained_lp"]
        u_ulp = audit_ulp["reports"][0].utility_ledgers["utilities"]
        self.assertEqual(clp_ulp["feasibility_status"], "FEASIBLE")
        self.assertEqual(clp_ulp["smr_h2_needed_t_per_day"], 70.0)
        self.assertTrue(u_ulp["fuel_gas_allocation"]["feasible"])

        # Mandatory H2 floor above turndown (70.0 t/day -> 245.0 t/day fuel gas) rejects 245.0 - 5e-8.
        fg_mand_slack = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="FG-MAND-SLACK", branch_id="b"),
            reformer_h2_t_per_day=0.0,
            dht_h2_t_per_day=55.0,
            fuel_gas_available_t_per_day=245.0 - 5e-8,
            use_default_utility_basis=False,
        )
        self.assertEqual(fg_mand_slack["feasibility_status"], "INFEASIBLE")
        self.assertIsNone(fg_mand_slack["setpoints"])

        # Sub-turndown fuel gas within HiGHS 1e-7 slack fails closed (189.0 - 5e-8 < 3.5 * 54.0).
        fg_slack = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="FG-SLACK", branch_id="b"),
            fuel_gas_available_t_per_day=189.0 - 5e-8,
            use_default_utility_basis=False,
        )
        self.assertEqual(fg_slack["feasibility_status"], "INFEASIBLE")
        self.assertIsNone(fg_slack["setpoints"])

        # Steam & power caps 5e-8 below cdu_min_bpd demand fail closed.
        steam_slack = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="STEAM-SLACK", branch_id="b"),
            steam_intensity_t_per_kbbl=10.0,
            steam_available_t_per_day=1050.0 - 5e-8,
            fuel_gas_boiler_lhv_ratio=0.05,
        )
        self.assertEqual(steam_slack["feasibility_status"], "INFEASIBLE")
        self.assertEqual(steam_slack["termination_condition"], "pre_solve_steam_cap_exceeded")
        pwr_slack = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="PWR-SLACK", branch_id="b"),
            power_intensity_mw_per_kbbl=0.2,
            power_available_mw=21.0 - 5e-8,
        )
        self.assertEqual(pwr_slack["feasibility_status"], "INFEASIBLE")
        self.assertEqual(pwr_slack["termination_condition"], "pre_solve_power_cap_exceeded")

        # SRU cap 5e-8 below minimum possible crude-slate sulfur at cdu_min_bpd fails closed.
        min_sru_val = 80000.0 * sl_va + 25000.0 * sm_va
        sru_slack = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="SRU-SLACK", branch_id="b"),
            sru_capacity_t_per_day=min_sru_val - 5e-8,
        )
        self.assertEqual(sru_slack["feasibility_status"], "INFEASIBLE")
        self.assertEqual(sru_slack["termination_condition"], "pre_solve_sru_cap_exceeded")

        # H2 supply 5e-8 below fixed_hcu_bpd floor fails closed (never mutates h2_used below min_hcu_h2_t).
        h2_floor_slack = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="H2-FLOOR-SLACK", branch_id="b", fixed_hcu_bpd=30000.0),
            smr_h2_t_per_day=68.721 - 5e-8,
            use_default_utility_basis=False,
        )
        self.assertEqual(h2_floor_slack["feasibility_status"], "INFEASIBLE")
        self.assertIsNone(h2_floor_slack["setpoints"])

        # Exact Fraction mandatory_h2_t rounding counterexample (49 + 2^-47 + 15 > 64.0) with paired feasible control.
        h2_ulp_ok = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="H2-ULP-OK", branch_id="b"),
            reformer_h2_t_per_day=0.0,
            dht_h2_t_per_day=49.0,
            fuel_gas_available_t_per_day=224.0,
            use_default_utility_basis=False,
        )
        self.assertEqual(h2_ulp_ok["feasibility_status"], "FEASIBLE")
        h2_ulp_round = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="H2-ULP-ROUND", branch_id="b"),
            reformer_h2_t_per_day=0.0,
            dht_h2_t_per_day=49.0 + 2.0**-47,
            fuel_gas_available_t_per_day=224.0,
            use_default_utility_basis=False,
        )
        self.assertEqual(h2_ulp_round["feasibility_status"], "INFEASIBLE")

        # Pre-solve boiler fuel-gas floor catches sub-minimum fuel gas even during SMR outage.
        smr_boiler_slack = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="SMR-BOILER-SLACK", branch_id="b"),
            outage_unit="SMR",
            steam_intensity_t_per_kbbl=1000.0,
            steam_available_t_per_day=200000.0,
            fuel_gas_boiler_lhv_ratio=1.0,
            fuel_gas_available_t_per_day=105000.0 / 0.88 - 5e-8,
        )
        self.assertEqual(smr_boiler_slack["feasibility_status"], "INFEASIBLE")
        self.assertEqual(smr_boiler_slack["termination_condition"], "pre_solve_fuel_gas_cap_exceeded")

        # Odd-LSB fixed_hcu_bpd=31000.0 stays FEASIBLE (rounds smr_needed_val up past float(smr+reformer) loss).
        hcu_31k = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="HCU-31K", branch_id="b", fixed_hcu_bpd=31000.0),
        )
        self.assertEqual(hcu_31k["feasibility_status"], "FEASIBLE")
        self.assertAlmostEqual(hcu_31k["setpoints"]["hcu_feed_bpd"], 31000.0, places=3)

        # Online SMR below turndown with ample reformer H2 reports pre_solve_smr_bounds_infeasible (no MANDATORY_H2_SHORTFALL).
        smr_turndown = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="SMR-TURNDOWN", branch_id="b"),
            smr_h2_t_per_day=50.0,
        )
        self.assertEqual(smr_turndown["feasibility_status"], "INFEASIBLE")
        self.assertEqual(smr_turndown["termination_condition"], "pre_solve_smr_bounds_infeasible")
        self.assertIn("SMR_BELOW_MIN_TURNDOWN", smr_turndown["disqualification_reasons"])
        self.assertNotIn("MANDATORY_H2_SHORTFALL", smr_turndown["disqualification_reasons"])

        # All half-specified steam/power utility pairs (including 0.0 intensity) fail closed (INFEASIBLE, setpoints=None).
        for kwargs in (
            {"steam_intensity_t_per_kbbl": 10.0, "fuel_gas_boiler_lhv_ratio": 0.05},
            {"steam_intensity_t_per_kbbl": 0.0, "steam_available_t_per_day": 100.0},
            {"steam_available_t_per_day": 100.0},
            {"power_intensity_mw_per_kbbl": 0.2},
            {"power_intensity_mw_per_kbbl": 0.0},
            {"power_available_mw": 5.0},
        ):
            res_partial = solve_constrained_planning_lp(
                PlanningLPInputs(case_id="PARTIAL-UTIL", branch_id="b"), **kwargs
            )
            self.assertEqual(res_partial["feasibility_status"], "INFEASIBLE", msg=f"kwargs={kwargs}")
            self.assertIsNone(res_partial["setpoints"], msg=f"kwargs={kwargs}")

        sru_infeas = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="SRU-FAIL", branch_id="b"),
            sru_capacity_t_per_day=50.0,
        )
        self.assertEqual(sru_infeas["feasibility_status"], "INFEASIBLE")


class TestJ16V17SharedUtilityAndH2Ledger(unittest.TestCase):
    def test_demand_permutation_invariance_mixed_resource_and_overflow_safety(self) -> None:
        demands = (
            UtilityDemand("DHT_A", "H2", 30.0, mandatory=True, priority=1),
            UtilityDemand("DHT_B", "H2", 20.0, mandatory=True, priority=1),
            UtilityDemand("NHT", "H2", 10.0, mandatory=True, priority=0),
            UtilityDemand("SWING", "H2", 50.0, mandatory=False, priority=2),
        )
        baseline = allocate_shared_utility(50.0, 5.0, demands)
        self.assertFalse(baseline.feasible)
        self.assertTrue(baseline.no_double_allocation)
        self.assertLessEqual(
            sum(baseline.allocated_by_consumer.values()) + baseline.effective_loss, 50.0
        )
        for perm in itertools.permutations(demands):
            r = allocate_shared_utility(50.0, 5.0, perm)
            self.assertEqual(r.allocated_by_consumer, baseline.allocated_by_consumer)
            self.assertEqual(r.unserved_by_consumer, baseline.unserved_by_consumer)
            self.assertEqual(r.feasible, baseline.feasible)
            self.assertEqual(r.limiting_constraint, baseline.limiting_constraint)

        # Reject mixed resources inside one shared utility allocation.
        with self.assertRaisesRegex(ValueError, "MIXED_RESOURCE_DEMANDS"):
            allocate_shared_utility(
                100.0,
                5.0,
                (
                    UtilityDemand("A", "H2", 10.0, mandatory=True, priority=0),
                    UtilityDemand("B", "STEAM", 10.0, mandatory=True, priority=0),
                ),
            )

        # Large finite demands (1e308 each) must not overflow group_req to inf and allocate zero.
        big = allocate_shared_utility(
            100.0,
            0.0,
            (
                UtilityDemand("BIG_A", "H2", 1e308, mandatory=False, priority=0),
                UtilityDemand("BIG_B", "H2", 1e308, mandatory=False, priority=0),
            ),
        )
        self.assertAlmostEqual(big.allocated_by_consumer["BIG_A"], 50.0, places=9)
        self.assertAlmostEqual(big.allocated_by_consumer["BIG_B"], 50.0, places=9)

        # Conservation trim must never penalize mandatory Z_MAND over optional A_OPT.
        trim_check = allocate_shared_utility(
            0.3,
            0.0,
            (
                UtilityDemand("Z_MAND", "H2", 0.1, mandatory=True, priority=0),
                UtilityDemand("A_OPT", "H2", 0.2, mandatory=False, priority=2),
            ),
        )
        self.assertTrue(trim_check.feasible)
        self.assertEqual(trim_check.allocated_by_consumer["Z_MAND"], 0.1)
        self.assertTrue(trim_check.no_double_allocation)

        # Round-2 Finding 1 regression: float_info.max minus huge loss must not overflow overshoot to inf.
        avail_max = sys.float_info.max
        loss_huge = float(2**1022 + 3 * 2**970)
        extreme = allocate_shared_utility(
            avail_max,
            loss_huge,
            (
                UtilityDemand("MAND", "H2", 1.0, mandatory=True, priority=0),
                UtilityDemand("OPT", "H2", avail_max, mandatory=False, priority=1),
            ),
        )
        self.assertTrue(extreme.feasible)
        self.assertEqual(extreme.allocated_by_consumer["MAND"], 1.0)
        self.assertTrue(extreme.no_double_allocation)

        # Round-3 Counterexample A: sub-half-ULP mandatory demands + huge loss + float_info.max optional.
        q_small_big = float(2**969)
        cx_a = allocate_shared_utility(
            avail_max,
            loss_huge,
            (
                UtilityDemand("A", "H2", q_small_big, mandatory=True, priority=0),
                UtilityDemand("B", "H2", q_small_big, mandatory=True, priority=1),
                UtilityDemand("C", "H2", q_small_big, mandatory=True, priority=2),
                UtilityDemand("D", "H2", q_small_big, mandatory=True, priority=3),
                UtilityDemand("E", "H2", avail_max, mandatory=False, priority=4),
            ),
        )
        total_a = sum(cx_a.allocated_by_consumer[k] for k in sorted(cx_a.allocated_by_consumer))
        self.assertTrue(cx_a.feasible)
        self.assertTrue(cx_a.no_double_allocation)
        self.assertTrue(math.isfinite(total_a + cx_a.effective_loss))
        self.assertLessEqual(total_a + cx_a.effective_loss, avail_max)

        # Round-3 Counterexample B: loss = 0.0, two sub-half-ULP mandatory + float_info.max optional.
        cx_b = allocate_shared_utility(
            avail_max,
            0.0,
            (
                UtilityDemand("A", "H2", q_small_big, mandatory=True, priority=0),
                UtilityDemand("B", "H2", q_small_big, mandatory=True, priority=1),
                UtilityDemand("C", "H2", avail_max, mandatory=False, priority=2),
            ),
        )
        total_b = sum(cx_b.allocated_by_consumer[k] for k in sorted(cx_b.allocated_by_consumer))
        self.assertTrue(cx_b.feasible)
        self.assertTrue(cx_b.no_double_allocation)
        self.assertTrue(math.isfinite(total_b))
        self.assertLessEqual(total_b, avail_max)

        # Round-3 Counterexample C: 1.0 + 2**-52 with four 3 * 2**-55 mandatory + optional.
        avail_c = 1.0 + 2.0**-52
        q_c = 3.0 * 2.0**-55
        cx_c = allocate_shared_utility(
            avail_c,
            0.0,
            (
                UtilityDemand("A", "H2", q_c, mandatory=True, priority=0),
                UtilityDemand("B", "H2", q_c, mandatory=True, priority=1),
                UtilityDemand("C", "H2", q_c, mandatory=True, priority=2),
                UtilityDemand("D", "H2", q_c, mandatory=True, priority=3),
                UtilityDemand("E", "H2", avail_c, mandatory=False, priority=4),
            ),
        )
        total_c = sum(cx_c.allocated_by_consumer[k] for k in sorted(cx_c.allocated_by_consumer))
        self.assertTrue(cx_c.feasible)
        self.assertTrue(cx_c.no_double_allocation)
        self.assertLessEqual(total_c, avail_c)

        # Round-4 Finding 1 regressions: both hang counterexamples finish cleanly in < 1 ms.
        t0 = time.perf_counter()
        hang_1 = allocate_shared_utility(
            1.0 + 2.0**-51,
            0.0,
            (
                UtilityDemand("A", "H2", 1.0, mandatory=True, priority=0),
                UtilityDemand("B", "H2", 2.0**-53 + 2.0**-60, mandatory=True, priority=1),
                UtilityDemand("C", "H2", 2.0**-53 + 2.0**-60, mandatory=True, priority=2),
                UtilityDemand("D", "H2", 2.0**-53 + 2.0**-60, mandatory=True, priority=3),
                UtilityDemand("Z", "H2", 1e-20, mandatory=False, priority=4),
            ),
        )
        hang_2 = allocate_shared_utility(
            avail_max,
            0.0,
            (
                UtilityDemand("A", "H2", avail_max - 2.0 * 2.0**971, mandatory=True, priority=0),
                UtilityDemand("B", "H2", float(2**970 + 2**963), mandatory=True, priority=1),
                UtilityDemand("C", "H2", float(2**970 + 2**963), mandatory=True, priority=2),
                UtilityDemand("D", "H2", float(2**970 + 2**963), mandatory=True, priority=3),
                UtilityDemand("Z", "H2", 1.0, mandatory=False, priority=4),
            ),
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(elapsed_ms, 50.0)
        for res, av in ((hang_1, 1.0 + 2.0**-51), (hang_2, avail_max)):
            self.assertTrue(res.no_double_allocation)
            exact_sum = sum((Fraction(v) for v in res.allocated_by_consumer.values()), Fraction(0))
            self.assertLessEqual(exact_sum, Fraction(av))

        # Round-4 Finding 2 regressions: renamed "0_E" / "0_C" sorting first + 1e16 absorption.
        for label, av, ls, dms in (
            (
                "cx_a_0e",
                avail_max,
                loss_huge,
                (
                    UtilityDemand("A", "H2", q_small_big, mandatory=True, priority=0),
                    UtilityDemand("B", "H2", q_small_big, mandatory=True, priority=1),
                    UtilityDemand("C", "H2", q_small_big, mandatory=True, priority=2),
                    UtilityDemand("D", "H2", q_small_big, mandatory=True, priority=3),
                    UtilityDemand("0_E", "H2", avail_max, mandatory=False, priority=4),
                ),
            ),
            (
                "cx_b_0c",
                avail_max,
                0.0,
                (
                    UtilityDemand("A", "H2", q_small_big, mandatory=True, priority=0),
                    UtilityDemand("B", "H2", q_small_big, mandatory=True, priority=1),
                    UtilityDemand("0_C", "H2", avail_max, mandatory=False, priority=2),
                ),
            ),
            (
                "cx_c_0e",
                avail_c,
                0.0,
                (
                    UtilityDemand("A", "H2", q_c, mandatory=True, priority=0),
                    UtilityDemand("B", "H2", q_c, mandatory=True, priority=1),
                    UtilityDemand("C", "H2", q_c, mandatory=True, priority=2),
                    UtilityDemand("D", "H2", q_c, mandatory=True, priority=3),
                    UtilityDemand("0_E", "H2", avail_c, mandatory=False, priority=4),
                ),
            ),
        ):
            with self.subTest(case=label):
                r = allocate_shared_utility(av, ls, dms)
                self.assertTrue(r.feasible)
                self.assertTrue(r.no_double_allocation)
                exact_tot = sum((Fraction(v) for v in r.allocated_by_consumer.values()), Fraction(0))
                self.assertLessEqual(exact_tot + Fraction(ls), Fraction(av))

        big_1e16_demands = [UtilityDemand("A_BIG", "H2", 1e16, mandatory=True, priority=0)] + [
            UtilityDemand(f"B{i:03d}", "H2", 1.0, mandatory=False, priority=1) for i in range(1, 101)
        ]
        r_1e16 = allocate_shared_utility(1e16, 0.0, big_1e16_demands)
        exact_1e16 = sum((Fraction(v) for v in r_1e16.allocated_by_consumer.values()), Fraction(0))
        self.assertLessEqual(exact_1e16, Fraction(1e16))
        self.assertTrue(r_1e16.feasible)

        # verify_allocation_conservation must catch 1e16 + 100*1.0 in BOTH pair orders.
        pairs_fwd = [("A_BIG", 1e16)] + [(f"B{i:03d}", 1.0) for i in range(1, 101)]
        pairs_rev = list(reversed(pairs_fwd))
        self.assertEqual(
            verify_allocation_conservation(1e16, 0.0, pairs_fwd),
            (False, ("SUPPLY_OVERALLOCATED",)),
        )
        self.assertEqual(
            verify_allocation_conservation(1e16, 0.0, pairs_rev),
            (False, ("SUPPLY_OVERALLOCATED",)),
        )

        # Round-5 priority-isolation regressions: unsatisfied tier rounding dust never leaks lower.
        no_leak = allocate_shared_utility(
            51.0,
            5.0,
            (
                UtilityDemand("NHT", "H2", 10.0, mandatory=True, priority=0),
                UtilityDemand("DHT_A", "H2", 30.0, mandatory=True, priority=1),
                UtilityDemand("DHT_B", "H2", 20.0, mandatory=True, priority=1),
                UtilityDemand("SWING", "H2", 50.0, mandatory=False, priority=2),
            ),
        )
        self.assertEqual(no_leak.allocated_by_consumer["SWING"], 0.0)
        self.assertGreater(no_leak.unserved_by_consumer["DHT_A"], 0.0)

        h2_no_leak = evaluate_h2_ledger(54.0, 0.0, 30.0, 20.0, 18.0, 1e-15, 0.0)
        self.assertEqual(h2_no_leak["allocated_by_consumer"]["DHT"], 0.0)
        self.assertEqual(h2_no_leak["unserved_by_consumer"]["DHT"], 1e-15)
        self.assertEqual(h2_no_leak["hcu_headroom_t_per_day"], 0.0)

        h2_no_leak_hcu = evaluate_h2_ledger(54.0, 0.0, 30.0, 20.0, 18.0, 1e-15, 2e-15)
        self.assertEqual(h2_no_leak_hcu["hcu_headroom_t_per_day"], 0.0)
        self.assertEqual(h2_no_leak_hcu["allocated_by_consumer"]["HCU"], 0.0)

        h2_no_leak_big = evaluate_h2_ledger(7e15, 0.0, 3e15, 6e15, 0.0, 0.0, 1.0, smr_max_t=1e16)
        self.assertEqual(h2_no_leak_big["hcu_headroom_t_per_day"], 0.0)
        self.assertEqual(h2_no_leak_big["allocated_by_consumer"]["HCU"], 0.0)

        subnormal = allocate_shared_utility(
            5e-324,
            0.0,
            (
                UtilityDemand("P0_A", "H2", 1.0, mandatory=True, priority=0),
                UtilityDemand("P0_B", "H2", 1.0, mandatory=True, priority=0),
                UtilityDemand("P1", "H2", 5e-324, mandatory=False, priority=1),
            ),
        )
        self.assertEqual(subnormal.allocated_by_consumer["P1"], 0.0)
        self.assertEqual(subnormal.unserved_by_consumer["P1"], 5e-324)

    def test_scn_a_t125_and_h2cont_and_no_upward_smr_clamping(self) -> None:
        t125 = evaluate_h2_ledger(107.0, 73.0, 5.0, 5.0, 5.0, 40.0, 86.72)
        self.assertEqual(t125["provenance_class"], "DERIVED")
        self.assertTrue(t125["feasible"])
        self.assertAlmostEqual(t125["hcu_headroom_t_per_day"], 125.0, places=9)
        self.assertTrue(t125["no_double_allocation"])

        h2cont = evaluate_h2_ledger(57.0, 73.0, 5.0, 5.0, 5.0, 40.0, 75.0)
        self.assertTrue(h2cont["feasible"])
        self.assertAlmostEqual(h2cont["hcu_headroom_t_per_day"], 75.0, places=9)
        self.assertTrue(h2cont["no_double_allocation"])

        # Finding 1 regression: smr_t=0.0 MUST NOT fabricate 54 t/day of phantom H2!
        zero_smr = evaluate_h2_ledger(0.0, 73.0, 5.0, 5.0, 5.0, 40.0, 100.0)
        self.assertFalse(zero_smr["feasible"])
        self.assertEqual(zero_smr["smr_effective_t_per_day"], 0.0)
        self.assertEqual(zero_smr["gross_supply_t_per_day"], 73.0)
        self.assertAlmostEqual(zero_smr["hcu_headroom_t_per_day"], 18.0, places=9)
        self.assertIn("SMR_BELOW_MIN_TURNDOWN", zero_smr["disqualification_reasons"])
        self.assertEqual(zero_smr["limiting_constraint"], "SMR_BELOW_MIN_TURNDOWN")

        # Finding 1 regression: mandatory deficit at smr_t=10.0, ref=0.0 MUST stay infeasible.
        low_def = evaluate_h2_ledger(10.0, 0.0, 5.0, 5.0, 5.0, 35.0, 0.0)
        self.assertFalse(low_def["feasible"])
        self.assertEqual(low_def["gross_supply_t_per_day"], 10.0)
        self.assertIn("MANDATORY_DEFICIT:DHT", low_def["disqualification_reasons"])

        # Finding 1 regression: ramp checked against unclamped smr_t.
        ramp_drop = evaluate_h2_ledger(
            10.0, 73.0, 5.0, 5.0, 5.0, 40.0, 0.0, prev_smr_t=54.0, dt_min=1.0
        )
        self.assertFalse(ramp_drop["smr_ramp_feasible"])
        self.assertFalse(ramp_drop["smr_bounds_ok"])
        self.assertIn("SMR_RAMP_LIMIT_EXCEEDED", ramp_drop["disqualification_reasons"])

        ramp_rise_ok = evaluate_h2_ledger(
            10.0, 73.0, 5.0, 5.0, 5.0, 40.0, 0.0, prev_smr_t=0.0, dt_min=5.0
        )
        self.assertTrue(ramp_rise_ok["smr_ramp_feasible"])
        self.assertFalse(ramp_rise_ok["smr_bounds_ok"])
        self.assertIn("SMR_BELOW_MIN_TURNDOWN", ramp_rise_ok["disqualification_reasons"])
        self.assertNotIn("SMR_RAMP_LIMIT_EXCEEDED", ramp_rise_ok["disqualification_reasons"])

        # Finding 2 regression: extra_demands deducts from hcu_headroom_t_per_day and rejects non-H2.
        with_extra = evaluate_h2_ledger(
            107.0,
            73.0,
            5.0,
            5.0,
            5.0,
            40.0,
            95.0,
            extra_demands=(UtilityDemand("EXTRA_HDT", "H2", 30.0, mandatory=True, priority=1),),
        )
        self.assertAlmostEqual(with_extra["hcu_headroom_t_per_day"], 95.0, places=9)

        with self.assertRaisesRegex(ValueError, "NON_H2_DEMAND"):
            evaluate_h2_ledger(
                107.0,
                73.0,
                5.0,
                5.0,
                5.0,
                40.0,
                50.0,
                extra_demands=(UtilityDemand("BAD_STEAM", "STEAM", 10.0, mandatory=True, priority=1),),
            )

        # SMR 2%/min ramp inside [54, 120].
        ramp_fail = evaluate_h2_ledger(
            107.0, 73.0, 5.0, 5.0, 5.0, 40.0, 60.0, prev_smr_t=57.0, dt_min=5.0
        )
        self.assertFalse(ramp_fail["feasible"])
        self.assertFalse(ramp_fail["smr_ramp_feasible"])
        self.assertAlmostEqual(ramp_fail["smr_effective_t_per_day"], 69.0, places=9)

        # Supply below header loss fails closed.
        loss_inf = allocate_shared_utility(
            3.0, 5.0, (UtilityDemand("NHT", "H2", 1.0, mandatory=True, priority=0),)
        )
        self.assertFalse(loss_inf.feasible)
        self.assertEqual(loss_inf.limiting_constraint, "HEADER_LOSS_EXCEEDS_SUPPLY")
        self.assertIn("SUPPLY_BELOW_LOSS", loss_inf.disqualification_reasons)

    def test_double_allocation_and_strict_conservation_negative_controls(self) -> None:
        with self.assertRaisesRegex(ValueError, "DUPLICATE_CONSUMER_ID"):
            evaluate_h2_ledger(
                107.0,
                73.0,
                5.0,
                5.0,
                5.0,
                40.0,
                50.0,
                extra_demands=(UtilityDemand("DHT", "H2", 40.0, mandatory=True, priority=1),),
            )
        ok_dup, dup_reasons = verify_allocation_conservation(
            180.0, 5.0, (("DHT", 40.0), ("DHT", 40.0))
        )
        self.assertFalse(ok_dup)
        self.assertIn("DOUBLE_ALLOCATION_CONSUMER:DHT", dup_reasons)

        # Strict conservation check rejects even tiny 5e-10 over-allocation.
        ok_tiny_over, tiny_reasons = verify_allocation_conservation(
            100.0, 5.0, (("A", 60.0), ("B", 35.0 + 5e-10))
        )
        self.assertFalse(ok_tiny_over)
        self.assertIn("SUPPLY_OVERALLOCATED", tiny_reasons)

        with self.assertRaises(ValueError):
            allocate_shared_utility(True, 5.0, ())  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            allocate_shared_utility(math.nan, 5.0, ())


class TestJ16UtilityPricingAndAccounts(unittest.TestCase):
    def test_missing_price_overflow_and_duplicate_keys(self) -> None:
        status, total = evaluate_utility_cost(
            {"h2": 100.0, "steam": 50.0},
            UtilityPriceBook(h2=1650.0, steam=None),
        )
        self.assertEqual(status, "UNKNOWN_PRICE")
        self.assertIsNone(total)

        status_ok, total_ok = evaluate_utility_cost(
            {"h2": 10.0, "steam": 0.0, "sulfur_credit": 2.0},
            UtilityPriceBook(h2=1650.0, steam=None, sulfur_credit=115.0),
        )
        self.assertEqual(status_ok, "PRICED")
        self.assertAlmostEqual(total_ok, 10.0 * 1650.0 - 2.0 * 115.0, places=9)

        # Finding 5 regressions: overflow, case-variant duplicate keys, non-string keys.
        with self.assertRaisesRegex(ValueError, "NONFINITE_COST_TERM"):
            evaluate_utility_cost({"h2": 1e308}, UtilityPriceBook(h2=10.0))
        with self.assertRaisesRegex(ValueError, "DUPLICATE_COST_KEY"):
            evaluate_utility_cost({"h2": 10.0, "H2": 10.0}, UtilityPriceBook(h2=100.0))
        with self.assertRaises(ValueError):
            evaluate_utility_cost({1: 5.0, "h2": 10.0}, UtilityPriceBook(h2=100.0))  # type: ignore[dict-item]

    def test_steam_fuel_power_sru_accounts_fail_closed_and_price_allocated(self) -> None:
        acct = evaluate_steam_fuel_power_sru_accounts(
            smr_h2_t_per_day=100.0,
            steam_demand_t_per_day=100.0,
            steam_available_t_per_day=120.0,
            fuel_gas_available_t_per_day=600.0,
            fuel_gas_boiler_lhv_ratio=0.08,
            fuel_gas_fired_heater_t_per_day=120.0,
            power_demand_mw=25.0,
            power_available_mw=30.0,
            sulfur_to_sru_t_per_day=150.0,
            h2_consumed_t_per_day=120.0,
            price_book=UtilityPriceBook(
                h2=1650.0, steam=25.0, fuel_gas=220.0, power=65.0, sulfur_credit=115.0
            ),
        )
        self.assertEqual(acct["provenance_class"], "DERIVED")
        self.assertTrue(acct["feasible"])
        self.assertEqual(acct["parameters"]["boiler_efficiency"], BOILER_EFFICIENCY)
        self.assertEqual(acct["parameters"]["smr_gas_per_h2"], SMR_GAS_PER_H2_KG_PER_KG)
        self.assertEqual(acct["parameters"]["sru_capacity_t_per_day"], SRU_CAPACITY_T_PER_DAY)
        self.assertEqual(acct["parameters"]["sru_recovery_frac"], SRU_RECOVERY_FRAC)
        self.assertAlmostEqual(acct["smr_gas_t_per_day"], 350.0, places=9)
        self.assertAlmostEqual(acct["boiler_fuel_gas_t_per_day"], (100.0 * 0.08) / 0.88, places=9)
        self.assertAlmostEqual(acct["sru"]["sulfur_recovered_t_per_day"], 150.0 * 0.995, places=9)
        self.assertEqual(acct["cost_status"], "PRICED")
        self.assertIsNotNone(acct["total_cost_usd"])

        # Finding 6 regression: missing boiler ratio / steam supply / power MUST fail closed.
        missing = evaluate_steam_fuel_power_sru_accounts(
            smr_h2_t_per_day=100.0,
            steam_demand_t_per_day=500.0,
            fuel_gas_available_t_per_day=350.0,
            sulfur_to_sru_t_per_day=100.0,
        )
        self.assertFalse(missing["feasible"])
        self.assertEqual(missing["status"], "UNKNOWN_CONSTRAINTS")
        self.assertEqual(missing["cost_status"], "UNKNOWN_PRICE")
        self.assertIsNone(missing["total_cost_usd"])
        self.assertIn("fuel_gas_boiler_lhv_ratio", missing["missing_intensity_factors"])
        self.assertIn("steam_available_t_per_day", missing["missing_intensity_factors"])
        self.assertIn("power_intensity_mw", missing["missing_intensity_factors"])

        # Zero boiler LHV ratio rejected.
        with self.assertRaises(ValueError):
            evaluate_steam_fuel_power_sru_accounts(
                smr_h2_t_per_day=100.0,
                steam_demand_t_per_day=100.0,
                fuel_gas_available_t_per_day=500.0,
                fuel_gas_boiler_lhv_ratio=0.0,
            )

        # Short steam/power prices ONLY allocated quantities, never unserved request.
        short = evaluate_steam_fuel_power_sru_accounts(
            smr_h2_t_per_day=0.0,
            steam_demand_t_per_day=100.0,
            steam_available_t_per_day=60.0,
            fuel_gas_available_t_per_day=100.0,
            fuel_gas_boiler_lhv_ratio=0.08,
            power_demand_mw=10.0,
            power_available_mw=5.0,
            sulfur_to_sru_t_per_day=0.0,
            price_book=UtilityPriceBook(h2=0.0, steam=20.0, fuel_gas=10.0, power=50.0, sulfur_credit=0.0),
        )
        self.assertFalse(short["feasible"])
        expected_fg = (100.0 * 0.08) / 0.88
        self.assertAlmostEqual(
            short["total_cost_usd"],
            60.0 * 20.0 + expected_fg * 10.0 + (5.0 * 24.0) * 50.0,
            places=9,
        )

        # Round-2 Finding 4 regression: strict SRU capacity check (no +1e-9 slack).
        sru_tiny = evaluate_steam_fuel_power_sru_accounts(
            smr_h2_t_per_day=0.0,
            steam_demand_t_per_day=0.0,
            fuel_gas_available_t_per_day=100.0,
            power_demand_mw=0.0,
            power_available_mw=10.0,
            sulfur_to_sru_t_per_day=250.0 + 5e-10,
        )
        self.assertFalse(sru_tiny["sru"]["feasible"])
        self.assertGreater(sru_tiny["sru"]["unprocessed_sulfur_t_per_day"], 0.0)
        self.assertFalse(sru_tiny["feasible"])
        self.assertEqual(sru_tiny["limiting_constraint"], "SRU_CAPACITY_EXCEEDED")


class TestJ16V22HcuAndV23Fcc(unittest.TestCase):
    def test_v22_hcu_polytropic_head_tightening_and_parameter_guards(self) -> None:
        base = evaluate_hcu_independent_bounds(
            requested_feed_bbl_per_day=30000.0,
            mech_cap_bbl_per_day=40000.0,
            compressor_circ_fraction=0.75,
            h2_allocable_t_per_day=125.0,
            feed_available_t_per_day=5000.0,
            downstream_cap_t_per_day=5000.0,
            quench_cap_t_per_day=4800.0,
        )
        self.assertEqual(base["provenance_class"], "DERIVED")
        self.assertTrue(base["feasible"])
        self.assertAlmostEqual(
            base["polytropic_head_j_kg"], 107_450.2, delta=107_450.2 * 0.005
        )
        base_cap = base["max_feed_t_per_day"]
        tightened_cases = (
            evaluate_hcu_independent_bounds(mech_cap_bbl_per_day=25000.0),
            evaluate_hcu_independent_bounds(compressor_circ_fraction=0.60),
            evaluate_hcu_independent_bounds(h2_allocable_t_per_day=75.0),
            evaluate_hcu_independent_bounds(feed_available_t_per_day=3200.0),
            evaluate_hcu_independent_bounds(downstream_cap_t_per_day=3100.0),
            evaluate_hcu_independent_bounds(quench_cap_t_per_day=3000.0),
        )
        for case in tightened_cases:
            self.assertLessEqual(case["max_feed_t_per_day"], base_cap + 1e-9)

        # Finding 4 regressions: extra_bounds cannot relax physical caps; unphysical inputs rejected.
        relaxed = evaluate_hcu_independent_bounds(
            requested_feed_bbl_per_day=40000.0,
            compressor_circ_fraction=0.75,
            extra_bounds_t_per_day={"compressor_circulation_cap": 10000.0},
        )
        self.assertFalse(relaxed["feasible"])
        self.assertAlmostEqual(relaxed["max_feed_t_per_day"], base_cap, places=6)

        with self.assertRaises(ValueError):
            evaluate_hcu_independent_bounds(compressor_circ_fraction=1.2)
        with self.assertRaises(ValueError):
            evaluate_hcu_independent_bounds(k_gamma=1.0)
        with self.assertRaises(ValueError):
            evaluate_hcu_independent_bounds(p1_bar=160.0, p2_bar=130.0)

    def test_v23_fcc_108_case_envelope_sweep_and_rejections(self) -> None:
        sweep = sweep_fcc_108_envelope()
        self.assertEqual(sweep["provenance_class"], "SYNTHETIC")
        self.assertEqual(sweep["case_count"], 108)
        self.assertTrue(sweep["all_lumps_nonneg_and_sum_ok"])
        self.assertLessEqual(sweep["max_lump_sum_error"], 1e-9)
        self.assertTrue(sweep["all_heat_feasible_energy_ok"])
        self.assertLessEqual(sweep["max_energy_residual_heat_feasible"], 1e-4)
        self.assertGreater(sweep["feasible_count"], 0)
        self.assertGreater(sweep["coke_exceeded_count"], 0)
        self.assertGreater(sweep["heat_deficit_count"], 0)
        self.assertEqual(
            sum(
                1
                for c in sweep["cases"]
                if not c["coke_ceiling_ok"] or not c["heat_balance_feasible"]
            ),
            sum(1 for c in sweep["cases"] if not c["feasible"]),
        )

        with self.assertRaises(ValueError):
            sweep_fcc_108_envelope(feed_t_per_day=-100.0)

        max_feed_t = eq.volume_bbl_to_mass_kg(30000.0, 0.910) / 1000.0
        coke_bad = eq.fcc_evaluate(feed_t_per_day=max_feed_t, w_ccr_feed=0.20)
        self.assertFalse(coke_bad["feasible"])
        self.assertGreater(coke_bad["streams_t_per_day"]["coke_burned"], coke_bad["coke_burn_ceiling_t_per_day"])

        heat_bad = eq.fcc_evaluate(
            feed_t_per_day=3100.0, w_ccr_feed=0.0, t_rxr_c=495.0, t_regen_c=740.0, cat_to_oil=9.0
        )
        self.assertFalse(heat_bad["heat_balance_feasible"])
        self.assertFalse(heat_bad["feasible"])


class TestJ16WorldKernelFactorDiscrepancies(unittest.TestCase):
    def test_reports_nht_and_fcc_hds_uptake_discrepancies_and_fails_closed(self) -> None:
        discs = detect_world_kernel_factor_discrepancies()
        by_unit = {d["unit_id"]: d for d in discs}
        self.assertEqual(set(by_unit), {"5D", "5B"})

        nht = by_unit["5D"]
        self.assertAlmostEqual(nht["world_kernel_value"], 0.0015, places=9)
        self.assertAlmostEqual(nht["design_basis_yaml_value"], 0.00135, places=9)
        self.assertEqual(nht["source_status"], "UNMUTATED_FROZEN_BASELINE")

        fds = by_unit["5B"]
        self.assertAlmostEqual(fds["world_kernel_value"], 0.0038, places=9)
        self.assertAlmostEqual(fds["design_basis_yaml_value"], 0.0032, places=9)
        self.assertEqual(fds["source_status"], "UNMUTATED_FROZEN_BASELINE")

        # Finding 8 regression: extraction failure raises ValueError instead of returning ().
        with tempfile.TemporaryDirectory() as tmp:
            fake_kernel = Path(tmp) / "world_kernel.py"
            fake_kernel.write_text("x = 1.0\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "FACTOR_EXTRACTION_FAILED"):
                detect_world_kernel_factor_discrepancies(world_kernel_path=fake_kernel)


class TestJ16UtilityBasisAndCallerIntegration(unittest.TestCase):
    def test_utility_basis_yaml_validates_and_rejects_insufficient_capacities(self) -> None:
        ub = load_refinery_a_utility_basis()
        self.assertEqual(
            set(ub),
            {
                "steam_intensity_t_per_kbbl",
                "steam_available_t_per_day",
                "fuel_gas_boiler_lhv_ratio",
                "fuel_gas_available_t_per_day",
                "power_intensity_mw_per_kbbl",
                "power_available_mw",
            },
        )
        basis = UtilityBasis(**ub)
        ok, reasons = validate_utility_basis(basis)
        self.assertTrue(ok)
        self.assertEqual(reasons, ())

        bad_steam = UtilityBasis(**{**ub, "steam_available_t_per_day": 2800.0})
        ok_s, r_s = validate_utility_basis(bad_steam)
        self.assertFalse(ok_s)
        self.assertIn("STEAM_BASIS_INSUFFICIENT_AT_MAX", r_s)

        bad_pwr = UtilityBasis(**{**ub, "power_available_mw": 65.0})
        ok_p, r_p = validate_utility_basis(bad_pwr)
        self.assertFalse(ok_p)
        self.assertIn("POWER_BASIS_INSUFFICIENT_AT_MAX", r_p)

        bad_fg = UtilityBasis(**{**ub, "fuel_gas_available_t_per_day": 600.0})
        ok_f, r_f = validate_utility_basis(bad_fg)
        self.assertFalse(ok_f)
        self.assertIn("FUEL_GAS_BASIS_INSUFFICIENT_AT_MAX", r_f)

    def test_utility_basis_makes_scn_a_and_12_months_feasible_and_binds_on_derates(self) -> None:
        from intelligence.optimization.planning_lp import PlanningLPInputs

        ub = load_refinery_a_utility_basis()
        t125 = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="SCN-A-T125-UB", branch_id="b", hcu_max_bpd=30000.0),
            **ub,
        )
        self.assertEqual(t125["feasibility_status"], "FEASIBLE")
        self.assertEqual(t125["missing_intensity_factors"], ())
        self.assertTrue(t125["all_cuts_covered"])

        h2cont = solve_constrained_planning_lp(
            PlanningLPInputs(
                case_id="SCN-A-H2CONT-UB",
                branch_id="b",
                hcu_max_bpd=30000.0,
                h2_hcu_headroom_t_per_day=75.0,
            ),
            smr_h2_t_per_day=57.0,
            **ub,
        )
        self.assertEqual(h2cont["feasibility_status"], "FEASIBLE")
        self.assertEqual(h2cont["missing_intensity_factors"], ())
        self.assertEqual(h2cont["pre_h2_headroom_t_per_day"], 75.0)

        # Tight steam, power, and fuel-gas derates curtail or disqualify.
        tight_steam = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="ST-CURTAIL", branch_id="b", hcu_max_bpd=30000.0),
            **{**ub, "steam_available_t_per_day": 1800.0},
        )
        self.assertEqual(tight_steam["feasibility_status"], "FEASIBLE")
        self.assertLessEqual(tight_steam["setpoints"]["cdu_total_bpd"], 120000.0 + 1e-4)

        inf_power = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="PWR-INF", branch_id="b", hcu_max_bpd=30000.0),
            **{**ub, "power_available_mw": 30.0},
        )
        self.assertEqual(inf_power["feasibility_status"], "INFEASIBLE")
        self.assertIn("POWER_CAP_EXCEEDED", inf_power["disqualification_reasons"])

        inf_fg = solve_constrained_planning_lp(
            PlanningLPInputs(case_id="FG-INF", branch_id="b", hcu_max_bpd=30000.0),
            **{**ub, "fuel_gas_available_t_per_day": 250.0},
        )
        self.assertEqual(inf_fg["feasibility_status"], "INFEASIBLE")
        self.assertIn("FUEL_GAS_CAP_EXCEEDED", inf_fg["disqualification_reasons"])

        # All 12 months feasible with zero missing intensity factors under default utility basis.
        full = audit_monthly_plan_constraints(month_index=None, use_default_utility_basis=True)
        self.assertEqual(len(full["reports"]), 12)
        for rec, rep in zip(full["months"], full["reports"]):
            with self.subTest(month=rec["code"]):
                self.assertTrue(rep.feasible, msg=f"{rec['code']}: {rep.disqualification_reasons}")
                self.assertEqual(rep.utility_ledgers["constrained_lp"]["missing_intensity_factors"], ())
                self.assertEqual(rep.utility_ledgers["utilities"]["missing_intensity_factors"], ())
                self.assertTrue(rep.utility_ledgers["constrained_lp"]["all_cuts_covered"])

    def test_backcast_and_ppc018_constrained_modes_preserve_sealed_baselines(self) -> None:
        from dataclasses import replace

        from generators.ppc018_world_alignment import build_world_alignment_snapshot
        from intelligence.optimization.backcasting import (
            evaluate_lp_setpoints_in_wp1_physics,
            run_uc3_three_way_backcast,
        )
        from intelligence.optimization.planning_lp import PlanningLPInputs

        ub = load_refinery_a_utility_basis()
        orig_in = PlanningLPInputs(case_id="SCN-A-T125", branch_id="scn-a-baseline", hcu_max_bpd=30000.0)
        alt_in = PlanningLPInputs(
            case_id="SCN-A-UC3-ALT",
            branch_id="scn-a-alt",
            hcu_max_bpd=30000.0,
            delta_hcu_ulsd_yield_vol=0.012,
            butane_max_vol_frac=0.034,
            price_ulsd=106.0,
        )
        bc = run_uc3_three_way_backcast(
            orig_inputs=orig_in,
            recalibrated_hcu_ulsd_yield=0.442,
            recalibrated_butane_max_vol_frac=0.034,
            decision_alt_inputs=alt_in,
            assumed_delta_usd_per_day=-125000.0,
            compressor_circ_fraction=0.75,
            use_constrained_lp=True,
            utility_basis=ub,
        )
        self.assertEqual(bc["comparison_status"], "MODEL_COMPARISON")
        self.assertTrue(bc["po12b_nonzero_calibration_proven"])
        for case_key in ("orig_plan", "recal_plan", "candidate"):
            self.assertEqual(bc["cases"][case_key]["method_class"], "CONSTRAINED_PLANNING_LP")
            self.assertEqual(bc["cases"][case_key]["missing_intensity_factors"], ())
        self.assertEqual(
            bc["quote_basis"]["dispatch_input_digest"],
            bc["cases"]["candidate"]["input_digest"],
        )
        for cut in ("VGO", "NAPHTHA", "KEROSENE", "AGO", "VACUUM_RESIDUE"):
            self.assertFalse(bc["cut_balance"]["orig_plan"][cut]["covered"])
            self.assertTrue(bc["cut_balance"]["recal_plan"][cut]["covered"])
            self.assertTrue(bc["cut_balance"]["candidate"][cut]["covered"])

        # Finding 3 regressions: raw_lp_input_digest lets default use_nominal_eq04_cuts=True
        # and tightened headroom pass cleanly; omitting expected_input_digest,
        # expected_outage_unit, or expected_effective_h2_headroom_t_per_day individually (or
        # supplying any of them on an unconstrained PLANNING_LP result) raises ValueError.
        from intelligence.optimization.backcasting import margin_bridge, nominal_design
        from intelligence.optimization.planning_lp import solve_planning_lp
        from intelligence.optimization.resource_constraints import (
            ALLOWED_PROVENANCE_CLASSES,
            DEFAULT_CONSTRAINED_H2_KWARGS,
            DESIGN_BASIS_PATH,
            compute_constrained_lp_input_digest,
        )

        _, nom_rates = nominal_design(DESIGN_BASIS_PATH.read_bytes())
        default_constrained = solve_constrained_planning_lp(orig_in, **ub)
        default_expected_digest = compute_constrained_lp_input_digest(
            replace(orig_in, h2_hcu_headroom_t_per_day=125.0, cut_yields=nom_rates).input_digest(),
            outage_unit=None,
            use_nominal_eq04_cuts=True,
            **ub,
        )
        # Omitting each constrained expectation kwarg individually raises ValueError.
        with self.assertRaisesRegex(ValueError, "expected_input_digest"):
            evaluate_lp_setpoints_in_wp1_physics(
                default_constrained,
                orig_in,
                0.75,
                expected_outage_unit=None,
                expected_effective_h2_headroom_t_per_day=125.0,
            )
        with self.assertRaisesRegex(ValueError, "expected_outage_unit"):
            evaluate_lp_setpoints_in_wp1_physics(
                default_constrained,
                orig_in,
                0.75,
                expected_input_digest=default_expected_digest,
                expected_effective_h2_headroom_t_per_day=125.0,
            )
        with self.assertRaisesRegex(ValueError, "expected_effective_h2_headroom_t_per_day"):
            evaluate_lp_setpoints_in_wp1_physics(
                default_constrained,
                orig_in,
                0.75,
                expected_input_digest=default_expected_digest,
                expected_outage_unit=None,
            )

        # Passing any constrained expectation kwarg on an unconstrained PLANNING_LP result raises.
        unconstrained_res = solve_planning_lp(orig_in)
        for extra_kw in (
            {"expected_input_digest": default_expected_digest},
            {"expected_outage_unit": None},
            {"expected_outage_unit": "HCU"},
            {"expected_effective_h2_headroom_t_per_day": 125.0},
        ):
            with self.subTest(extra_kw=extra_kw):
                with self.assertRaisesRegex(ValueError, "unconstrained PLANNING_LP"):
                    evaluate_lp_setpoints_in_wp1_physics(
                        unconstrained_res, orig_in, 0.75, **extra_kw
                    )

        # Negative and non-finite ulsd_bpd fail closed even outside DHT outage and on PLANNING_LP.
        neg_ulsd_unconstrained = {
            **unconstrained_res,
            "setpoints": {**unconstrained_res["setpoints"], "ulsd_bpd": -1000.0},
        }
        neg_ulsd_unc_chk = evaluate_lp_setpoints_in_wp1_physics(neg_ulsd_unconstrained, orig_in, 0.75)
        self.assertFalse(neg_ulsd_unc_chk["closed_loop_feasible"])
        self.assertTrue(any("NEGATIVE_ULSD_OUTPUT" in v for v in neg_ulsd_unc_chk["violations"]))
        nan_ulsd_unconstrained = {
            **unconstrained_res,
            "setpoints": {**unconstrained_res["setpoints"], "ulsd_bpd": float("nan")},
        }
        with self.assertRaises(ValueError):
            evaluate_lp_setpoints_in_wp1_physics(nan_ulsd_unconstrained, orig_in, 0.75)

        neg_ulsd_nondht = {
            **default_constrained,
            "setpoints": {**default_constrained["setpoints"], "ulsd_bpd": -1000.0},
        }
        neg_ulsd_nondht_chk = evaluate_lp_setpoints_in_wp1_physics(
            neg_ulsd_nondht,
            orig_in,
            0.75,
            expected_input_digest=default_expected_digest,
            expected_outage_unit=None,
            expected_effective_h2_headroom_t_per_day=125.0,
        )
        self.assertFalse(neg_ulsd_nondht_chk["closed_loop_feasible"])
        self.assertTrue(any("NEGATIVE_ULSD_OUTPUT" in v for v in neg_ulsd_nondht_chk["violations"]))
        nan_ulsd_nondht = {
            **default_constrained,
            "setpoints": {**default_constrained["setpoints"], "ulsd_bpd": float("nan")},
        }
        with self.assertRaises(ValueError):
            evaluate_lp_setpoints_in_wp1_physics(
                nan_ulsd_nondht,
                orig_in,
                0.75,
                expected_input_digest=default_expected_digest,
                expected_outage_unit=None,
                expected_effective_h2_headroom_t_per_day=125.0,
            )

        # Reject unsupported/unnormalized method_class values (including explicit None).
        for bad_mc in ("constrained_planning_lp", "UNKNOWN_LP", None):
            with self.subTest(bad_mc=bad_mc):
                with self.assertRaisesRegex(ValueError, "Unsupported method_class"):
                    evaluate_lp_setpoints_in_wp1_physics(
                        {**unconstrained_res, "method_class": bad_mc}, orig_in, 0.75
                    )

        # Sibling bool guards: margin_bridge comparable and fixture_mode reject non-bools.
        with self.assertRaises(ValueError):
            margin_bridge(1, 2, 3, 4, 5, comparable="false")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            evaluate_hcu_independent_bounds(fixture_mode="false")  # type: ignore[arg-type]

        wp1_ok = evaluate_lp_setpoints_in_wp1_physics(
            default_constrained,
            orig_in,
            0.75,
            expected_input_digest=default_expected_digest,
            expected_outage_unit=None,
            expected_effective_h2_headroom_t_per_day=125.0,
        )
        self.assertIn("closed_loop_feasible", wp1_ok)

        orig_130 = replace(orig_in, h2_hcu_headroom_t_per_day=130.0)
        alt_130 = replace(alt_in, h2_hcu_headroom_t_per_day=130.0)
        bc_130 = run_uc3_three_way_backcast(
            orig_inputs=orig_130,
            recalibrated_hcu_ulsd_yield=0.442,
            recalibrated_butane_max_vol_frac=0.034,
            decision_alt_inputs=alt_130,
            assumed_delta_usd_per_day=-125000.0,
            compressor_circ_fraction=0.75,
            use_constrained_lp=True,
            utility_basis=ub,
        )
        self.assertEqual(bc_130["comparison_status"], "MODEL_COMPARISON")
        self.assertEqual(bc_130["orig_closed_loop"]["effective_h2_allocable_t_per_day"], 125.0)

        # SMR 57 t/day tightens effective H2 to 75.0 t/day; use calibrated butane_max_vol_frac=0.034
        # and hcu_max_bpd=25000.0 (inside exact mechanistic 25,945.08 bpd H2 cap) so checks are
        # non-vacuous (zero violations on the untampered baseline).
        cal_in = replace(orig_in, butane_max_vol_frac=0.034, hcu_max_bpd=25000.0)
        h2cont_res = solve_constrained_planning_lp(cal_in, smr_h2_t_per_day=57.0, **ub)
        h2cont_digest = compute_constrained_lp_input_digest(
            replace(cal_in, h2_hcu_headroom_t_per_day=75.0, cut_yields=nom_rates).input_digest(),
            smr_h2_t_per_day=57.0,
            outage_unit=None,
            use_nominal_eq04_cuts=True,
            **ub,
        )
        h2cont_ok = evaluate_lp_setpoints_in_wp1_physics(
            h2cont_res,
            cal_in,
            0.75,
            expected_input_digest=h2cont_digest,
            expected_outage_unit=None,
            expected_effective_h2_headroom_t_per_day=75.0,
        )
        self.assertTrue(h2cont_ok["closed_loop_feasible"])
        self.assertEqual(h2cont_ok["violations"], [])
        self.assertEqual(h2cont_ok["effective_h2_allocable_t_per_day"], 75.0)

        # Inflating effective_h2_headroom_t_per_day from 75.0 back to 125.0 (keeping input_digest intact) MUST raise.
        inflated_h2 = {**h2cont_res, "effective_h2_headroom_t_per_day": 125.0}
        with self.assertRaisesRegex(ValueError, "effective_h2_headroom_t_per_day"):
            evaluate_lp_setpoints_in_wp1_physics(
                inflated_h2,
                cal_in,
                0.75,
                expected_input_digest=h2cont_digest,
                expected_outage_unit=None,
                expected_effective_h2_headroom_t_per_day=75.0,
            )

        # Tampered reported H2 (90.0 > 75.0), negative reported H2, and higher intensity (3.5 * 24 = 84.0 > 75.0).
        tampered_h2_rep = {
            **h2cont_res,
            "setpoints": {**h2cont_res["setpoints"], "h2_used_hcu_t_per_day": 90.0},
        }
        rep_chk = evaluate_lp_setpoints_in_wp1_physics(
            tampered_h2_rep,
            cal_in,
            0.75,
            expected_input_digest=h2cont_digest,
            expected_outage_unit=None,
            expected_effective_h2_headroom_t_per_day=75.0,
        )
        self.assertFalse(rep_chk["closed_loop_feasible"])
        self.assertTrue(any("H2_REPORTED_HEADROOM_EXCEEDED" in v for v in rep_chk["violations"]))

        neg_h2_rep = {
            **h2cont_res,
            "setpoints": {**h2cont_res["setpoints"], "h2_used_hcu_t_per_day": -10.0},
        }
        neg_h2_chk = evaluate_lp_setpoints_in_wp1_physics(
            neg_h2_rep,
            cal_in,
            0.75,
            expected_input_digest=h2cont_digest,
            expected_outage_unit=None,
            expected_effective_h2_headroom_t_per_day=75.0,
        )
        self.assertFalse(neg_h2_chk["closed_loop_feasible"])
        self.assertTrue(any("NEGATIVE_H2_USED" in v for v in neg_h2_chk["violations"]))

        neg_fcc_rep = {
            **h2cont_res,
            "setpoints": {**h2cont_res["setpoints"], "fcc_feed_bpd": -1000.0},
        }
        neg_fcc_chk = evaluate_lp_setpoints_in_wp1_physics(
            neg_fcc_rep,
            cal_in,
            0.75,
            expected_input_digest=h2cont_digest,
            expected_outage_unit=None,
            expected_effective_h2_headroom_t_per_day=75.0,
        )
        self.assertFalse(neg_fcc_chk["closed_loop_feasible"])
        self.assertTrue(any("NEGATIVE_FCC_FEED" in v for v in neg_fcc_chk["violations"]))

        high_int_in = replace(cal_in, hcu_h2_intensity_t_per_kbbl=3.5)
        high_int_res = solve_constrained_planning_lp(high_int_in, smr_h2_t_per_day=57.0, **ub)
        high_int_digest = compute_constrained_lp_input_digest(
            replace(high_int_in, h2_hcu_headroom_t_per_day=75.0, cut_yields=nom_rates).input_digest(),
            smr_h2_t_per_day=57.0,
            outage_unit=None,
            use_nominal_eq04_cuts=True,
            **ub,
        )
        tampered_24k = {
            **high_int_res,
            "setpoints": {**high_int_res["setpoints"], "hcu_feed_bpd": 24000.0},
        }
        int_chk = evaluate_lp_setpoints_in_wp1_physics(
            tampered_24k,
            high_int_in,
            0.75,
            expected_input_digest=high_int_digest,
            expected_outage_unit=None,
            expected_effective_h2_headroom_t_per_day=75.0,
        )
        self.assertFalse(int_chk["closed_loop_feasible"])
        self.assertTrue(any("H2_SCENARIO_HEADROOM_EXCEEDED" in v for v in int_chk["violations"]))

        # HCU, FCC, and DHT outages pass untampered baselines cleanly and emit their specific tags when tampered.
        for outage_code, eff_override, sp_key, expected_tag in (
            ("HCU", {"hcu_max_bpd": 0.0}, "hcu_feed_bpd", "HCU_OUTAGE_VIOLATION"),
            ("FCC", {"fcc_max_bpd": 0.0}, "fcc_feed_bpd", "FCC_OUTAGE_VIOLATION"),
        ):
            out_res = solve_constrained_planning_lp(cal_in, outage_unit=outage_code, **ub)
            self.assertEqual(out_res["outage_unit"], outage_code)
            out_digest = compute_constrained_lp_input_digest(
                replace(
                    cal_in,
                    h2_hcu_headroom_t_per_day=125.0,
                    cut_yields=nom_rates,
                    **eff_override,
                ).input_digest(),
                outage_unit=outage_code,
                use_nominal_eq04_cuts=True,
                **ub,
            )
            out_ok = evaluate_lp_setpoints_in_wp1_physics(
                out_res,
                cal_in,
                0.75,
                expected_input_digest=out_digest,
                expected_outage_unit=outage_code,
                expected_effective_h2_headroom_t_per_day=125.0,
            )
            self.assertTrue(out_ok["closed_loop_feasible"])
            self.assertEqual(out_ok["violations"], [])

            # Tampering outage_unit from HCU/FCC to None (keeping input_digest intact) MUST raise.
            tampered_none = {**out_res, "outage_unit": None}
            with self.assertRaisesRegex(ValueError, "outage_unit"):
                evaluate_lp_setpoints_in_wp1_physics(
                    tampered_none,
                    cal_in,
                    0.75,
                    expected_input_digest=out_digest,
                    expected_outage_unit=outage_code,
                    expected_effective_h2_headroom_t_per_day=125.0,
                )

            tampered_out = {
                **out_res,
                "setpoints": {**out_res["setpoints"], sp_key: 1000.0},
            }
            out_chk = evaluate_lp_setpoints_in_wp1_physics(
                tampered_out,
                cal_in,
                0.75,
                expected_input_digest=out_digest,
                expected_outage_unit=outage_code,
                expected_effective_h2_headroom_t_per_day=125.0,
            )
            self.assertFalse(out_chk["closed_loop_feasible"])
            self.assertTrue(any(expected_tag in v for v in out_chk["violations"]))

        dht_cal_res = solve_constrained_planning_lp(cal_in, outage_unit="DHT", **ub)
        dht_digest = compute_constrained_lp_input_digest(
            replace(cal_in, h2_hcu_headroom_t_per_day=125.0, cut_yields=nom_rates).input_digest(),
            outage_unit="DHT",
            use_nominal_eq04_cuts=True,
            **ub,
        )
        dht_ok = evaluate_lp_setpoints_in_wp1_physics(
            dht_cal_res,
            cal_in,
            0.75,
            expected_input_digest=dht_digest,
            expected_outage_unit="DHT",
            expected_effective_h2_headroom_t_per_day=125.0,
        )
        self.assertTrue(dht_ok["closed_loop_feasible"])
        self.assertEqual(dht_ok["violations"], [])

        # Missing ulsd_bpd under DHT outage raises ValueError (not KeyError).
        dht_no_ulsd = {
            **dht_cal_res,
            "setpoints": {k: v for k, v in dht_cal_res["setpoints"].items() if k != "ulsd_bpd"},
        }
        with self.assertRaisesRegex(ValueError, "ulsd_bpd"):
            evaluate_lp_setpoints_in_wp1_physics(
                dht_no_ulsd,
                cal_in,
                0.75,
                expected_input_digest=dht_digest,
                expected_outage_unit="DHT",
                expected_effective_h2_headroom_t_per_day=125.0,
            )

        # Negative ulsd_bpd under DHT outage fails closed with NEGATIVE_ULSD_OUTPUT.
        neg_ulsd_dht = {
            **dht_cal_res,
            "setpoints": {**dht_cal_res["setpoints"], "ulsd_bpd": -1000.0},
        }
        neg_ulsd_chk = evaluate_lp_setpoints_in_wp1_physics(
            neg_ulsd_dht,
            cal_in,
            0.75,
            expected_input_digest=dht_digest,
            expected_outage_unit="DHT",
            expected_effective_h2_headroom_t_per_day=125.0,
        )
        self.assertFalse(neg_ulsd_chk["closed_loop_feasible"])
        self.assertTrue(any("NEGATIVE_ULSD_OUTPUT" in v for v in neg_ulsd_chk["violations"]))

        tampered_dht = {
            **dht_cal_res,
            "setpoints": {
                **dht_cal_res["setpoints"],
                "ulsd_bpd": dht_cal_res["setpoints"]["ulsd_bpd"] + 5000.0,
            },
        }
        dht_chk = evaluate_lp_setpoints_in_wp1_physics(
            tampered_dht,
            cal_in,
            0.75,
            expected_input_digest=dht_digest,
            expected_outage_unit="DHT",
            expected_effective_h2_headroom_t_per_day=125.0,
        )
        self.assertFalse(dht_chk["closed_loop_feasible"])
        self.assertTrue(any("DHT_OUTAGE_ULSD_BYPASS" in v for v in dht_chk["violations"]))

        # Missing required keys and unnormalized outage_unit raise ValueError.
        for missing_key in ("effective_h2_headroom_t_per_day", "outage_unit"):
            stripped = {k: v for k, v in h2cont_res.items() if k != missing_key}
            with self.assertRaises(ValueError):
                evaluate_lp_setpoints_in_wp1_physics(
                    stripped,
                    cal_in,
                    0.75,
                    expected_input_digest=h2cont_digest,
                    expected_outage_unit=None,
                    expected_effective_h2_headroom_t_per_day=75.0,
                )
        bad_lower_outage = {**h2cont_res, "outage_unit": "hcu"}
        with self.assertRaisesRegex(ValueError, "INVALID_OUTAGE_UNIT"):
            evaluate_lp_setpoints_in_wp1_physics(
                bad_lower_outage,
                cal_in,
                0.75,
                expected_input_digest=h2cont_digest,
                expected_outage_unit=None,
                expected_effective_h2_headroom_t_per_day=75.0,
            )

        # DEFAULT_CONSTRAINED_H2_KWARGS is immutable and sibling boolean flags reject non-bools.
        with self.assertRaises(TypeError):
            DEFAULT_CONSTRAINED_H2_KWARGS["smr_h2_t_per_day"] = 0.0  # type: ignore[index]
        from intelligence.optimization.resource_constraints import normalize_utility_basis_kwargs

        with self.assertRaises(ValueError):
            run_uc3_three_way_backcast(
                orig_inputs=orig_in,
                recalibrated_hcu_ulsd_yield=0.442,
                recalibrated_butane_max_vol_frac=0.034,
                decision_alt_inputs=alt_in,
                assumed_delta_usd_per_day=-125000.0,
                compressor_circ_fraction=0.75,
                use_constrained_lp="false",  # type: ignore[arg-type]
            )
        with self.assertRaises(ValueError):
            build_world_alignment_snapshot(use_constrained_lp="false")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            audit_monthly_plan_constraints(month_index=1, use_default_utility_basis="false")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            normalize_utility_basis_kwargs(ub, validate_envelope=0)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            load_refinery_a_utility_basis(validate_envelope=0)  # type: ignore[arg-type]

        # compute_constrained_lp_input_digest rejects non-bool use_nominal_eq04_cuts and invalid outage_unit.
        with self.assertRaises(ValueError):
            compute_constrained_lp_input_digest(
                h2cont_res["base_lp_input_digest"], use_nominal_eq04_cuts="false", **ub  # type: ignore[arg-type]
            )
        with self.assertRaisesRegex(ValueError, "UNKNOWN_OUTAGE_UNIT"):
            compute_constrained_lp_input_digest(
                h2cont_res["base_lp_input_digest"], outage_unit="TYPO", **ub
            )
        self.assertEqual(
            compute_constrained_lp_input_digest(
                h2cont_res["base_lp_input_digest"], outage_unit=" hcu ", **ub
            ),
            compute_constrained_lp_input_digest(
                h2cont_res["base_lp_input_digest"], outage_unit="HCU", **ub
            ),
        )

        dht_down = solve_constrained_planning_lp(orig_in, outage_unit="DHT", **ub)
        with self.assertRaises(ValueError):
            evaluate_lp_setpoints_in_wp1_physics(
                dht_down,
                orig_in,
                0.75,
                expected_input_digest=default_expected_digest,
                expected_outage_unit=None,
                expected_effective_h2_headroom_t_per_day=125.0,
            )

        # Finding 4 regression: same base vertex with different utility_basis produces distinct quote_basis.
        ub_alt = {**ub, "steam_available_t_per_day": 3300.0}
        bc_ub_alt = run_uc3_three_way_backcast(
            orig_inputs=orig_in,
            recalibrated_hcu_ulsd_yield=0.442,
            recalibrated_butane_max_vol_frac=0.034,
            decision_alt_inputs=alt_in,
            assumed_delta_usd_per_day=-125000.0,
            compressor_circ_fraction=0.75,
            use_constrained_lp=True,
            utility_basis=ub_alt,
        )
        self.assertNotEqual(
            bc["quote_basis"]["dispatch_input_digest"],
            bc_ub_alt["quote_basis"]["dispatch_input_digest"],
        )
        self.assertNotEqual(bc["quote_basis"]["sha256"], bc_ub_alt["quote_basis"]["sha256"])

        # Finding 5 regressions: strict utility_basis validation on both functions.
        for bad_ub in ({}, {**ub, "outage_unit": "SMR"}, {**ub, "use_nominal_eq04_cuts": False}):
            with self.subTest(bad_ub=bad_ub):
                with self.assertRaises(ValueError):
                    run_uc3_three_way_backcast(
                        orig_inputs=orig_in,
                        recalibrated_hcu_ulsd_yield=0.442,
                        recalibrated_butane_max_vol_frac=0.034,
                        decision_alt_inputs=alt_in,
                        assumed_delta_usd_per_day=-125000.0,
                        compressor_circ_fraction=0.75,
                        use_constrained_lp=True,
                        utility_basis=bad_ub,
                    )
                with self.assertRaises(ValueError):
                    build_world_alignment_snapshot(use_constrained_lp=True, utility_basis=bad_ub)
        with self.assertRaises(ValueError):
            run_uc3_three_way_backcast(
                orig_inputs=orig_in,
                recalibrated_hcu_ulsd_yield=0.442,
                recalibrated_butane_max_vol_frac=0.034,
                decision_alt_inputs=alt_in,
                assumed_delta_usd_per_day=-125000.0,
                compressor_circ_fraction=0.75,
                use_constrained_lp=False,
                utility_basis=ub,
            )
        with self.assertRaises(ValueError):
            build_world_alignment_snapshot(use_constrained_lp=False, utility_basis=ub)

        # Default PPC-018 alignment snapshot stays frozen (ADR-0081).
        default_snap = build_world_alignment_snapshot()
        self.assertTrue(default_snap["alignment_digest_sha256"].startswith("461e7ba6"))
        self.assertNotIn("lp_solver_mode", default_snap)
        self.assertNotIn("issued_price_comparison", default_snap["scenario_a"])

        # Constrained PPC-018 alignment mode with default YAML tags SCENARIO_ASSUMPTION and uses
        # consistent constrained uc3_backcast (replay_scenario_a_quotes isolated in issued_price_comparison).
        c_snap = build_world_alignment_snapshot(use_constrained_lp=True)
        self.assertEqual(c_snap["lp_solver_mode"], "CONSTRAINED_PLANNING_LP")
        self.assertEqual(c_snap["utility_basis_provenance"], "SCENARIO_ASSUMPTION")
        self.assertIn(c_snap["utility_basis_provenance"], ALLOWED_PROVENANCE_CLASSES)
        self.assertEqual(c_snap["utility_basis_source"], "default_yaml")
        self.assertEqual(len(c_snap["months"]), 12)
        for m in c_snap["months"]:
            chk = m["constrained_lp_checks"]
            self.assertEqual(chk["plan_missing_intensity_factors"], [])
            self.assertTrue(chk["plan_all_cuts_covered"])
            self.assertEqual(chk["recal_missing_intensity_factors"], [])
            self.assertTrue(chk["recal_all_cuts_covered"])
        scn_a_bc = c_snap["scenario_a"]["uc3_backcast"]
        self.assertEqual(scn_a_bc["lp_solver_mode"], "CONSTRAINED_PLANNING_LP")
        self.assertEqual(scn_a_bc["comparison_status"], "MODEL_COMPARISON")
        self.assertTrue(scn_a_bc["po12b_nonzero_calibration_proven"])
        self.assertAlmostEqual(
            scn_a_bc["lp_calibration_effect_usd_per_day"]
            + scn_a_bc["operating_difference_usd_per_day"]
            + scn_a_bc["execution_and_exogenous_residual_usd_per_day"],
            scn_a_bc["total_delta_usd_per_day"],
            places=2,
        )
        self.assertIn("issued_price_comparison", c_snap["scenario_a"])
        self.assertEqual(
            c_snap["scenario_a"]["issued_price_comparison"]["quote_effect_usd_per_day"],
            107477.50,
        )

        # build_corpus_catalog must fail closed on constrained snapshots (ADR-0081).
        from generators.ppc018_corpus_catalog import build_corpus_catalog

        with self.assertRaisesRegex(ValueError, "use_constrained_lp=False"):
            build_corpus_catalog(c_snap)
        with self.assertRaisesRegex(ValueError, "use_constrained_lp=False"):
            build_corpus_catalog(None)  # type: ignore[arg-type]
        minimal_ok_bc = {"pi_feasible_alt_usd_per_day": 0.0}
        for key in ("lp_solver_mode", "lp_mode"):
            for bad_mode in ("CONSTRAINED_PLANNING_LP", "constrained_planning_lp", "UNKNOWN_LP", None):
                with self.subTest(level="snapshot", key=key, bad_mode=bad_mode):
                    with self.assertRaisesRegex(ValueError, "use_constrained_lp=False"):
                        build_corpus_catalog({key: bad_mode, "scenario_a": {"uc3_backcast": minimal_ok_bc}})
                with self.subTest(level="snapshot_proxy", key=key, bad_mode=bad_mode):
                    with self.assertRaisesRegex(ValueError, "use_constrained_lp=False"):
                        build_corpus_catalog(
                            MappingProxyType({key: bad_mode, "scenario_a": {"uc3_backcast": minimal_ok_bc}})
                        )
                with self.subTest(level="uc3_backcast", key=key, bad_mode=bad_mode):
                    with self.assertRaisesRegex(ValueError, "use_constrained_lp=False"):
                        build_corpus_catalog({"scenario_a": {"uc3_backcast": {**minimal_ok_bc, key: bad_mode}}})
                with self.subTest(level="uc3_backcast_proxy", key=key, bad_mode=bad_mode):
                    with self.assertRaisesRegex(ValueError, "use_constrained_lp=False"):
                        build_corpus_catalog(
                            MappingProxyType(
                                {"scenario_a": MappingProxyType({"uc3_backcast": MappingProxyType({**minimal_ok_bc, key: bad_mode})})}
                            )
                        )
        for bad_pi in (None, True, False, float("nan"), float("inf"), 10**400, "0.0"):
            with self.subTest(bad_pi=bad_pi):
                with self.assertRaisesRegex(ValueError, "use_constrained_lp=False"):
                    build_corpus_catalog({"scenario_a": {"uc3_backcast": {"pi_feasible_alt_usd_per_day": bad_pi}}})

        def _freeze(obj):
            if isinstance(obj, dict):
                return MappingProxyType({k: _freeze(v) for k, v in obj.items()})
            if isinstance(obj, (list, tuple)):
                return tuple(_freeze(v) for v in obj)
            return obj

        default_digest = build_corpus_catalog(default_snap)["catalog_digest_sha256"]
        self.assertTrue(default_digest.startswith("a5687a05"))

        # Positive controls: explicit PLANNING_LP on dict and deeply frozen MappingProxyType/tuple,
        # at both snapshot and scenario_a.uc3_backcast levels, preserve the ADR-0081 digest without mutation.
        for key in ("lp_solver_mode", "lp_mode"):
            cases = [
                ("snapshot_dict", {**default_snap, key: "PLANNING_LP"}),
                ("snapshot_proxy", _freeze({**default_snap, key: "PLANNING_LP"})),
                (
                    "uc3_backcast_dict",
                    {
                        **default_snap,
                        "scenario_a": {
                            **default_snap["scenario_a"],
                            "uc3_backcast": {**default_snap["scenario_a"]["uc3_backcast"], key: "PLANNING_LP"},
                        },
                    },
                ),
                (
                    "uc3_backcast_proxy",
                    _freeze(
                        {
                            **default_snap,
                            "scenario_a": {
                                **default_snap["scenario_a"],
                                "uc3_backcast": {**default_snap["scenario_a"]["uc3_backcast"], key: "PLANNING_LP"},
                            },
                        }
                    ),
                ),
            ]
            for label, cand in cases:
                with self.subTest(positive_control=label, key=key):
                    cat_ok = build_corpus_catalog(cand)
                    self.assertEqual(len(cat_ok["observable_catalog"]["documents"]), 384)
                    self.assertEqual(cat_ok["catalog_digest_sha256"], default_digest)
                    if label.startswith("uc3_backcast"):
                        self.assertEqual(cand["scenario_a"]["uc3_backcast"][key], "PLANNING_LP")

        # Caller-supplied utility_basis keeps governed provenance and records utility_basis_source.
        c_snap_custom = build_world_alignment_snapshot(use_constrained_lp=True, utility_basis=ub_alt)
        self.assertEqual(c_snap_custom["utility_basis_provenance"], "SCENARIO_ASSUMPTION")
        self.assertIn(c_snap_custom["utility_basis_provenance"], ALLOWED_PROVENANCE_CLASSES)
        self.assertEqual(c_snap_custom["utility_basis_source"], "caller_supplied")


if __name__ == "__main__":
    unittest.main()
