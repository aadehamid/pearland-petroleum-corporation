#!/usr/bin/env python3
"""Tests for J16 (#137): material, energy, and utility limits constraining simulated plans."""
from __future__ import annotations

import itertools
import math
import unittest

from generators import equations as eq
from intelligence.optimization.resource_constraints import (
    BOILER_EFFICIENCY,
    SMR_GAS_PER_H2_KG_PER_KG,
    SRU_CAPACITY_T_PER_DAY,
    SRU_RECOVERY_FRAC,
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
    sweep_fcc_108_envelope,
    verify_allocation_conservation,
)


class TestJ16MonthlyPlanAndRoutes(unittest.TestCase):
    def test_m01_and_all_12_months_reproduce_assay_cut_shortfalls(self) -> None:
        m01_audit = audit_monthly_plan_constraints(month_index=1)
        self.assertEqual(len(m01_audit["months"]), 1)
        self.assertEqual(m01_audit["months"][0]["code"], "M01")
        m01_sf = m01_audit["months"][0]["shortfalls_bpd"]
        for cut, expected in (
            ("VGO", 110.317),
            ("NAPHTHA", 75.683),
            ("KEROSENE", 40.844),
            ("AGO", 67.673),
            ("VACUUM_RESIDUE", 57.059),
        ):
            self.assertIn(cut, m01_sf)
            self.assertAlmostEqual(m01_sf[cut], expected, delta=0.05)
        # Missing D08 prices must stay UNKNOWN_PRICE with None total cost.
        m01_report = m01_audit["reports"][0]
        self.assertFalse(m01_report.feasible)
        self.assertEqual(m01_report.cost_status, "UNKNOWN_PRICE")
        self.assertIsNone(m01_report.total_cost_usd)

        # Full 12-month trace (M01..M12).
        full = audit_monthly_plan_constraints(month_index=None)
        self.assertEqual(len(full["months"]), 12)
        expected_codes = tuple(f"M{i:02d}" for i in range(1, 13))
        self.assertEqual(tuple(m["code"] for m in full["months"]), expected_codes)
        self.assertTrue(full["any_shortfall"])
        self.assertEqual(full["shortfall_months"], expected_codes)
        # Verify LAGGED_CUTS exceeds EQ-04 nominal_design on every cut (column loss ignored by LP).
        for cut_name, rec in full["lagged_vs_eq04_cut_deltas"].items():
            for delta in rec["delta"]:
                self.assertGreater(delta, 0.0, msg=f"Expected lagged > EQ-04 on {cut_name}")

    def test_route_and_treatment_eligibility_blocks_untreated_and_bypass(self) -> None:
        ok, reasons = check_plan_route_and_treatment(
            grade="ULSD", route="TK-301->TERM-01", treatment="DHT_HYDROTREATED"
        )
        self.assertTrue(ok)
        self.assertEqual(reasons, ())

        # Untreated LSR blocked for gasoline BOB.
        ok_lsr, r_lsr = check_plan_route_and_treatment(
            grade="REGULAR",
            route="TK-303->TERM-01",
            treatment="UNTREATED_LSR",
            contains_untreated_lsr=True,
        )
        self.assertFalse(ok_lsr)
        self.assertIn("UNTREATED_LSR_FORBIDDEN", r_lsr)
        self.assertIn("FORBIDDEN_TREATMENT:UNTREATED_LSR", r_lsr)

        # Unhydrotreated LCO blocked for ULSD.
        ok_lco, r_lco = check_plan_route_and_treatment(
            grade="ULSD",
            route="TK-301->TERM-01",
            treatment="UNHYDROTREATED_LCO",
            contains_unhydrotreated_lco=True,
        )
        self.assertFalse(ok_lco)
        self.assertIn("UNHYDROTREATED_LCO_FORBIDDEN", r_lco)
        self.assertIn("FORBIDDEN_TREATMENT:UNHYDROTREATED_LCO", r_lco)

        # Bypass and unapproved routes rejected.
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
        self.assertFalse(rep.feasible)
        self.assertIsNotNone(rep.limiting_constraint)
        self.assertIn("UNIT_OUTAGE:SMR", rep.disqualification_reasons)
        self.assertIn("UNSERVED_OPTIONAL:HCU", rep.disqualification_reasons)
        self.assertEqual(rep.utility_ledgers["h2"]["smr_effective_t_per_day"], 0.0)
        self.assertIn("H2:HCU", rep.unserved_by_consumer)
        self.assertIn("H2_HEADROOM_T_PER_DAY", rep.inventory_delta)

        hcu_out = audit_monthly_plan_constraints(month_index=1, outage_unit="HCU")
        hcu_rep = hcu_out["reports"][0]
        self.assertFalse(hcu_rep.feasible)
        self.assertIn("UNIT_OUTAGE:HCU", hcu_rep.disqualification_reasons)
        self.assertLess(hcu_rep.inventory_delta["OUTAGE_CAPACITY_LOSS_BPD"], 0.0)


class TestJ16V17SharedUtilityAndH2Ledger(unittest.TestCase):
    def test_demand_permutation_invariance_and_conservation(self) -> None:
        demands = (
            UtilityDemand("DHT_A", "H2", 30.0, mandatory=True, priority=1),
            UtilityDemand("DHT_B", "H2", 20.0, mandatory=True, priority=1),
            UtilityDemand("NHT", "H2", 10.0, mandatory=True, priority=0),
            UtilityDemand("SWING", "H2", 50.0, mandatory=False, priority=2),
        )
        baseline = allocate_shared_utility(50.0, 5.0, demands)
        self.assertFalse(baseline.feasible)
        self.assertTrue(baseline.no_double_allocation)
        self.assertAlmostEqual(
            sum(baseline.allocated_by_consumer.values()) + baseline.effective_loss, 50.0, places=12
        )
        # Every permutation must yield identical allocations, deficits, and feasibility.
        for perm in itertools.permutations(demands):
            r = allocate_shared_utility(50.0, 5.0, perm)
            self.assertEqual(r.allocated_by_consumer, baseline.allocated_by_consumer)
            self.assertEqual(r.unserved_by_consumer, baseline.unserved_by_consumer)
            self.assertEqual(r.feasible, baseline.feasible)
            self.assertEqual(r.limiting_constraint, baseline.limiting_constraint)

    def test_scn_a_t125_and_h2cont_and_smr_ramp_and_mandatory_deficit(self) -> None:
        t125 = evaluate_h2_ledger(107.0, 73.0, 5.0, 5.0, 5.0, 40.0, 86.72)
        self.assertTrue(t125["feasible"])
        self.assertAlmostEqual(t125["hcu_headroom_t_per_day"], 125.0, places=9)
        self.assertTrue(t125["no_double_allocation"])

        h2cont = evaluate_h2_ledger(57.0, 73.0, 5.0, 5.0, 5.0, 40.0, 75.0)
        self.assertTrue(h2cont["feasible"])
        self.assertAlmostEqual(h2cont["hcu_headroom_t_per_day"], 75.0, places=9)
        self.assertTrue(h2cont["no_double_allocation"])

        # SMR 2%/min ramp on 120 t/day nameplate = 2.4 t/day per minute.
        ramp_fail = evaluate_h2_ledger(
            107.0, 73.0, 5.0, 5.0, 5.0, 40.0, 60.0, prev_smr_t=57.0, dt_min=5.0
        )
        self.assertFalse(ramp_fail["feasible"])
        self.assertFalse(ramp_fail["smr_ramp_feasible"])
        self.assertAlmostEqual(ramp_fail["smr_effective_t_per_day"], 69.0, places=9)
        self.assertIn("SMR_RAMP_LIMIT_EXCEEDED", ramp_fail["disqualification_reasons"])

        # Mandatory deficit disqualifies candidate even when optional HCU is zero.
        deficit = evaluate_h2_ledger(54.0, 10.0, 5.0, 5.0, 5.0, 60.0, 0.0)
        self.assertFalse(deficit["feasible"])
        self.assertEqual(deficit["status"], "INFEASIBLE")
        self.assertGreater(deficit["unserved_by_consumer"]["DHT"], 0.0)
        self.assertIn("MANDATORY_DEFICIT:DHT", deficit["disqualification_reasons"])

        # Supply below header loss fails closed.
        loss_inf = allocate_shared_utility(
            3.0, 5.0, (UtilityDemand("NHT", "H2", 1.0, mandatory=True, priority=0),)
        )
        self.assertFalse(loss_inf.feasible)
        self.assertEqual(loss_inf.limiting_constraint, "HEADER_LOSS_EXCEEDS_SUPPLY")
        self.assertIn("SUPPLY_BELOW_LOSS", loss_inf.disqualification_reasons)

    def test_double_allocation_and_count_twice_negative_controls(self) -> None:
        # Duplicate consumer ID inside allocate_shared_utility / evaluate_h2_ledger raises ValueError.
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

        ok_over, over_reasons = verify_allocation_conservation(
            100.0, 5.0, (("A", 60.0), ("B", 40.0))
        )
        self.assertFalse(ok_over)
        self.assertIn("SUPPLY_OVERALLOCATED", over_reasons)

        # Reject bool and non-finite inputs loudly.
        with self.assertRaises(ValueError):
            allocate_shared_utility(True, 5.0, ())  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            allocate_shared_utility(math.nan, 5.0, ())


class TestJ16UtilityPricingAndAccounts(unittest.TestCase):
    def test_missing_price_stays_unknown_never_zero(self) -> None:
        status, total = evaluate_utility_cost(
            {"h2": 100.0, "steam": 50.0},
            UtilityPriceBook(h2=1650.0, steam=None),
        )
        self.assertEqual(status, "UNKNOWN_PRICE")
        self.assertIsNone(total)

        # Zero consumed quantity does not require a price.
        status_ok, total_ok = evaluate_utility_cost(
            {"h2": 10.0, "steam": 0.0, "sulfur_credit": 2.0},
            UtilityPriceBook(h2=1650.0, steam=None, sulfur_credit=115.0),
        )
        self.assertEqual(status_ok, "PRICED")
        self.assertAlmostEqual(total_ok, 10.0 * 1650.0 - 2.0 * 115.0, places=9)

    def test_steam_fuel_power_sru_accounts_use_design_basis_constants(self) -> None:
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

        # Missing D08 price book -> UNKNOWN_PRICE / None; SRU overload -> INFEASIBLE.
        over = evaluate_steam_fuel_power_sru_accounts(
            smr_h2_t_per_day=100.0,
            steam_demand_t_per_day=100.0,
            fuel_gas_available_t_per_day=600.0,
            sulfur_to_sru_t_per_day=260.0,
        )
        self.assertFalse(over["feasible"])
        self.assertEqual(over["limiting_constraint"], "SRU_CAPACITY_EXCEEDED")
        self.assertAlmostEqual(over["unserved_by_consumer"]["SRU"], 10.0, places=9)
        self.assertEqual(over["cost_status"], "UNKNOWN_PRICE")
        self.assertIsNone(over["total_cost_usd"])


class TestJ16V22HcuAndV23Fcc(unittest.TestCase):
    def test_v22_hcu_polytropic_head_and_tightening_monotonicity(self) -> None:
        base = evaluate_hcu_independent_bounds(
            requested_feed_bbl_per_day=30000.0,
            mech_cap_bbl_per_day=40000.0,
            compressor_circ_fraction=0.75,
            h2_allocable_t_per_day=125.0,
            feed_available_t_per_day=5000.0,
            downstream_cap_t_per_day=5000.0,
            quench_cap_t_per_day=4800.0,
        )
        self.assertTrue(base["feasible"])
        self.assertAlmostEqual(
            base["polytropic_head_j_kg"], 107_450.2, delta=107_450.2 * 0.005
        )
        # Tightening every individual bound never increases maximum feed capacity.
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

    def test_v23_fcc_108_case_envelope_sweep_and_rejections(self) -> None:
        sweep = sweep_fcc_108_envelope()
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

        # Infeasible rate-sign rejection.
        with self.assertRaises(ValueError):
            sweep_fcc_108_envelope(feed_t_per_day=-100.0)

        # Explicit coke-ceiling rejection at high CCR + full 30k bpd charge.
        max_feed_t = eq.volume_bbl_to_mass_kg(30000.0, 0.910) / 1000.0
        coke_bad = eq.fcc_evaluate(feed_t_per_day=max_feed_t, w_ccr_feed=0.20)
        self.assertFalse(coke_bad["feasible"])
        self.assertGreater(coke_bad["streams_t_per_day"]["coke_burned"], coke_bad["coke_burn_ceiling_t_per_day"])

        # Explicit heat-deficit rejection at low T_rxr, high T_regen, high cat-to-oil, zero CCR.
        heat_bad = eq.fcc_evaluate(
            feed_t_per_day=3100.0, w_ccr_feed=0.0, t_rxr_c=495.0, t_regen_c=740.0, cat_to_oil=9.0
        )
        self.assertFalse(heat_bad["heat_balance_feasible"])
        self.assertFalse(heat_bad["feasible"])


class TestJ16WorldKernelFactorDiscrepancies(unittest.TestCase):
    def test_reports_nht_and_fcc_hds_uptake_discrepancies_without_mutating_baseline(self) -> None:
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


if __name__ == "__main__":
    unittest.main()
