#!/usr/bin/env python3
"""J21 (issue #141) tests: coupled two-stock FCC coke balance, V12/V15/V23, and boundaries."""
from __future__ import annotations

import unittest

from generators.fcc_coke_stock_balance import (
    COUPLED_BALANCE_BOUNDARY,
    OWNER_DECISION_STATUS,
    SUPPORTED_PRODUCTION_BOUNDARY,
    CokeBalanceError,
    check_c6_median_budget,
    check_coke_stock_conservation,
    check_fcc_coke_burn_ceiling,
    check_initial_residual_gate,
    check_po17_gate_summary,
    coke_stock_mass,
    coupled_coke_stock_rates,
    detect_shared_flux_mismatch,
    run_v12_coupled_coke_balance_check,
    run_v15_po17_c5_c6_check,
    run_v23_eq06_envelope_check,
)


class TestJ21FCCCokeContracts(unittest.TestCase):
    def test_pure_contract_helpers_reject_bool_nan_inf_and_invalid_domains(self) -> None:
        bad_floats = (True, False, float("nan"), float("inf"), float("-inf"), -1.0)
        for bad in bad_floats:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    coke_stock_mass(bad, 0.01)
                with self.assertRaises(ValueError):
                    coke_stock_mass(14000.0, bad)
                with self.assertRaises(ValueError):
                    check_initial_residual_gate(bad)
                with self.assertRaises(ValueError):
                    check_c6_median_budget(bad)
                with self.assertRaises(ValueError):
                    check_fcc_coke_burn_ceiling(bad, 4340.0)
                with self.assertRaises(ValueError):
                    detect_shared_flux_mismatch(bad, 1.0)

        with self.assertRaises(ValueError):
            coke_stock_mass(14000.0, 1.01)
        with self.assertRaises(ValueError):
            coupled_coke_stock_rates(2.0, 2.0, 250.0, 250.0, 0.001, 1.5)
        with self.assertRaises(ValueError):
            check_coke_stock_conservation(0.0, 0.0, 100.0, 100.0, 0.0)
        with self.assertRaises(ValueError):
            check_po17_gate_summary(True, 481, 121, 8, 3.2, 0)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            check_po17_gate_summary(243, 481, 121, 8, float("nan"), 0)

        dm_s, dm_r, f_sr, f_rs = coupled_coke_stock_rates(2.0, 1.5, 250.0, 250.0, 0.0012, 0.0094)
        self.assertAlmostEqual(dm_s + dm_r, 0.5, places=12)
        self.assertAlmostEqual(f_sr, 2.35, places=12)
        self.assertAlmostEqual(f_rs, 0.30, places=12)
        self.assertTrue(check_coke_stock_conservation(10.0, -5.0, 100.0, 95.0, 1000.0)["passed"])
        self.assertFalse(check_coke_stock_conservation(10.0, -5.0, 100.0, 90.0, 1000.0)["passed"])
        self.assertTrue(detect_shared_flux_mismatch(2.35, 2.35)["passed"])
        self.assertTrue(detect_shared_flux_mismatch(2.35, 2.35 + 1e-6)["mismatch_detected"])

    def test_v12_coupled_two_stock_balance_and_mutants(self) -> None:
        res = run_v12_coupled_coke_balance_check()
        self.assertTrue(res["passed"], res)
        self.assertEqual(res["supported_production_boundary"], SUPPORTED_PRODUCTION_BOUNDARY)
        self.assertEqual(res["coupled_balance_boundary"], COUPLED_BALANCE_BOUNDARY)
        self.assertEqual(res["owner_decision_status"], OWNER_DECISION_STATUS)
        self.assertEqual(res["provenance_class"], "DERIVED")
        self.assertAlmostEqual(res["implied_delay_inventory_kg"], 23750.0, places=6)
        self.assertAlmostEqual(res["nominal_stripper_holdup_kg"], 14000.0, places=6)

        for sc_name in ("steady", "forward_step", "reverse_step"):
            sc = res["scenarios"][sc_name]
            with self.subTest(scenario=sc_name):
                self.assertTrue(sc["passed"], sc)
                self.assertGreaterEqual(sc["horizon_s"], 3600.0)
                c = sc["coarse"]
                self.assertTrue(c["a7_exact_stoichiometry_passed"])
                self.assertLessEqual(c["coke_stock_conservation_quad"]["rel_error"], 1e-6)
                self.assertLessEqual(c["riser_mass_rel_error"], 1e-6)
                self.assertLessEqual(c["carbon_rel_error"], 1e-6)
                self.assertLessEqual(c["hydrogen_rel_error"], 1e-6)
                self.assertLessEqual(c["sulfur_rel_error"], 1e-6)
                self.assertLessEqual(c["energy_rel_error_quad"], 1e-4)
                gr = sc["grid_refinement"]
                self.assertTrue(gr["refined_strictly_better_or_equal"], gr)
                self.assertLessEqual(gr["final_state_max_rel_diff"], 1e-6)
                gap = sc["production_dae_boundary_gap"]
                self.assertEqual(gap["production_boundary"], SUPPORTED_PRODUCTION_BOUNDARY)
                self.assertEqual(gap["coupled_boundary"], COUPLED_BALANCE_BOUNDARY)

        # Transient steps expose the genuine boundary difference vs the delay-signal production DAE
        fwd_gap = res["scenarios"]["forward_step"]["production_dae_boundary_gap"]
        rev_gap = res["scenarios"]["reverse_step"]["production_dae_boundary_gap"]
        self.assertGreater(fwd_gap["peak_abs_c_sc_diff"], 1e-5)
        self.assertGreater(rev_gap["peak_abs_c_sc_diff"], 1e-5)
        self.assertGreater(fwd_gap["peak_abs_m_strip_diff_kg"], 0.1)

        # Deliberate mutant 1: flipped coke burn sign must raise with diagnostic
        with self.assertRaises(CokeBalanceError) as ctx_sign:
            run_v12_coupled_coke_balance_check(flip_coke_burn_sign=True)
        self.assertFalse(ctx_sign.exception.diagnostic["coke_stock_conservation_quad"]["passed"])

        # Deliberate mutant 2: mismatched shared flux must raise with diagnostic
        with self.assertRaises(CokeBalanceError) as ctx_flux:
            run_v12_coupled_coke_balance_check(mismatch_shared_flux_kg_s=0.05)
        self.assertTrue(ctx_flux.exception.diagnostic["flux_check_rate"]["mismatch_detected"])

    def test_v15_po17_c5_c6_consistent_init_and_mutants(self) -> None:
        res = run_v15_po17_c5_c6_check()
        self.assertTrue(res["passed"], res)
        self.assertEqual(res["supported_production_boundary"], SUPPORTED_PRODUCTION_BOUNDARY)
        self.assertEqual(res["owner_decision_status"], OWNER_DECISION_STATUS)
        self.assertEqual(res["provenance_class"], "DERIVED")
        self.assertTrue(res["aligned_init_gate"]["passed"])
        self.assertLessEqual(res["aligned_init_gate"]["max_scaled_res"], 1e-8)
        self.assertFalse(res["misaligned_u_nom_init_gate"]["passed"])
        self.assertGreater(res["misaligned_u_nom_init_gate"]["max_scaled_res"], 1e-8)
        self.assertEqual(res["structural_rank_sprank"], 8)
        self.assertEqual(res["distinct_consistent_operating_points"], 243)
        po17 = res["po17_gate_summary"]
        self.assertTrue(po17["passed"], po17)
        self.assertEqual(po17["grid_points"], 243)
        self.assertEqual(po17["traj_samples"], 481)
        self.assertEqual(po17["prefix_samples"], 121)
        self.assertEqual(po17["min_rank"], 8)
        self.assertLessEqual(po17["max_cond"], 1e8)
        self.assertEqual(po17["init_failures"], 0)
        self.assertEqual(len(res["c6_wall_times_s"]), 3)
        self.assertTrue(res["c6_median_budget"]["passed"])
        self.assertLessEqual(res["c6_median_wall_s"], 720.0)

        # Deliberate mutant 1: dropped sample fails PO-17 summary gate
        m_drop = run_v15_po17_c5_c6_check(drop_last_sample_mutant=True, c6_runs=1)
        self.assertFalse(m_drop["passed"])
        self.assertFalse(m_drop["po17_gate_summary"]["passed"])
        self.assertEqual(m_drop["po17_gate_summary"]["traj_samples"], 480)

        # Deliberate mutant 2: duplicated algebraic equation fails structural and observed rank
        m_dup = run_v15_po17_c5_c6_check(duplicate_equation_mutant=True, c6_runs=1)
        self.assertFalse(m_dup["passed"])
        self.assertLess(m_dup["structural_rank_sprank"], 8)
        self.assertLess(m_dup["po17_gate_summary"]["min_rank"], 8)

        # Deliberate mutant 3: misaligned U_NOM z0 passed into u_step fails initial residual gate
        m_init = run_v15_po17_c5_c6_check(use_misaligned_init_mutant=True, c6_runs=1)
        self.assertFalse(m_init["passed"])
        self.assertFalse(m_init["aligned_init_gate"]["passed"])

    def test_v23_108_case_eq06_envelope_and_mutants(self) -> None:
        res = run_v23_eq06_envelope_check()
        self.assertTrue(res["passed"], res)
        self.assertEqual(res["cases_total"], 108)
        self.assertGreater(res["feasible_count"], 0)
        self.assertGreater(res["infeasible_count"], 0)
        self.assertEqual(res["feasible_count"] + res["infeasible_count"], 108)
        self.assertGreater(res["heat_deficit_count"], 0)
        self.assertGreater(res["coke_violation_count"], 0)
        self.assertEqual(len(res["lump_failures"]), 0)
        self.assertEqual(len(res["energy_failures"]), 0)
        self.assertEqual(res["supported_production_boundary"], SUPPORTED_PRODUCTION_BOUNDARY)
        self.assertEqual(res["owner_decision_status"], OWNER_DECISION_STATUS)
        self.assertEqual(res["provenance_class"], "DERIVED")

        # Verify every reported lump sum error is <= 1e-9 and heat-feasible energy error <= 1e-4
        for case in res["cases"]:
            self.assertTrue(case["lumps_ok"], case)
            self.assertLessEqual(case["lump_sum_err"], 1e-9)
            if case["heat_balance_feasible"]:
                self.assertLessEqual(case["energy_rel_err"], 1e-4)

        # Deliberate mutant 1: flipped rate sign violates lump conservation/nonnegativity
        m_sign = run_v23_eq06_envelope_check(flip_rate_sign_mutant=True)
        self.assertFalse(m_sign["passed"])
        self.assertGreater(len(m_sign["lump_failures"]), 0)

        # Deliberate mutant 2: lowered coke ceiling rejects nominal feasible case
        m_coke = run_v23_eq06_envelope_check(coke_ceiling_mutant=True)
        self.assertFalse(m_coke["passed"])
        self.assertGreater(m_coke["coke_violation_count"], res["coke_violation_count"])

        # Deliberate mutant 3: injected heat deficit rejects nominal feasible case
        m_heat = run_v23_eq06_envelope_check(heat_deficit_mutant=True)
        self.assertFalse(m_heat["passed"])
        self.assertGreater(m_heat["heat_deficit_count"], res["heat_deficit_count"])


if __name__ == "__main__":
    unittest.main()
