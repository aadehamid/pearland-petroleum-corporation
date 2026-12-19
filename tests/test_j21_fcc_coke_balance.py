#!/usr/bin/env python3
"""J21 (issue #141) tests: coupled two-stock FCC coke balance, V12/V15/V23, and boundaries."""
from __future__ import annotations

import math
import unittest
from unittest import mock

from generators.equations import fcc_evaluate as real_fcc_evaluate
from generators.equations import volume_bbl_to_mass_kg
from generators.fcc_coke_stock_balance import (
    COUPLED_BALANCE_BOUNDARY,
    OWNER_DECISION_STATUS,
    SUPPORTED_PRODUCTION_BOUNDARY,
    CokeBalanceError,
    CoupledBalanceScenarioSpec,
    _nan_propagating_max,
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
    def test_pure_contract_helpers_reject_bool_nan_inf_large_ints_and_invalid_domains(self) -> None:
        bad_floats = (
            True,
            False,
            float("nan"),
            float("inf"),
            float("-inf"),
            -1.0,
            (1 << 53) + 1,
            -(1 << 53) - 1,
            10**400,
        )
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

        # PO-17 gate summary shortfall checks
        self.assertTrue(check_po17_gate_summary(243, 481, 121, 8, 3.2, 0)["passed"])
        self.assertFalse(check_po17_gate_summary(242, 481, 121, 8, 3.2, 0)["passed"])
        self.assertFalse(check_po17_gate_summary(243, 481, 120, 8, 3.2, 0)["passed"])
        self.assertFalse(check_po17_gate_summary(243, 481, 121, 8, 0.5, 0)["passed"])
        self.assertFalse(check_po17_gate_summary(243, 481, 121, 8, 1.1e8, 0)["passed"])
        self.assertFalse(check_po17_gate_summary(243, 481, 121, 8, 3.2, 1)["passed"])

        dm_s, dm_r, f_sr, f_rs = coupled_coke_stock_rates(2.0, 1.5, 250.0, 260.0, 0.0012, 0.0094)
        self.assertAlmostEqual(dm_s + dm_r, 0.5, places=12)
        self.assertAlmostEqual(f_sr, 260.0 * 0.0094, places=12)
        self.assertAlmostEqual(f_rs, 0.30, places=12)
        self.assertTrue(check_coke_stock_conservation(10.0, -5.0, 100.0, 95.0, 1000.0)["passed"])
        self.assertFalse(check_coke_stock_conservation(10.0, -5.0, 100.0, 90.0, 1000.0)["passed"])
        self.assertTrue(detect_shared_flux_mismatch(2.35, 2.35)["passed"])
        self.assertTrue(detect_shared_flux_mismatch(2.35, 2.35 + 1e-6)["mismatch_detected"])

    def test_v12_coupled_two_stock_balance_and_mutants(self) -> None:
        scenarios = (
            CoupledBalanceScenarioSpec(name="steady", delta_u_sv=0.0, horizon_s=3600.0, dt_coarse_s=10.0, dt_fine_s=5.0),
            CoupledBalanceScenarioSpec(name="forward_step", delta_u_sv=0.02, horizon_s=3600.0, dt_coarse_s=10.0, dt_fine_s=5.0),
            CoupledBalanceScenarioSpec(name="reverse_step", delta_u_sv=-0.02, horizon_s=7200.0, dt_coarse_s=10.0, dt_fine_s=5.0),
            CoupledBalanceScenarioSpec(
                name="non_nominal_w_strip",
                delta_u_sv=0.0,
                horizon_s=3600.0,
                dt_coarse_s=10.0,
                dt_fine_s=5.0,
                initial_w_strip_kg=15000.0,
            ),
        )
        res = run_v12_coupled_coke_balance_check(scenarios=scenarios)
        self.assertTrue(res["passed"], res)
        self.assertEqual(res["supported_production_boundary"], SUPPORTED_PRODUCTION_BOUNDARY)
        self.assertEqual(res["coupled_balance_boundary"], COUPLED_BALANCE_BOUNDARY)
        self.assertEqual(res["owner_decision_status"], OWNER_DECISION_STATUS)
        self.assertEqual(res["provenance_class"], "DERIVED")
        self.assertAlmostEqual(res["implied_delay_inventory_kg"], 23750.0, places=6)
        self.assertAlmostEqual(res["nominal_stripper_holdup_kg"], 14000.0, places=6)

        for sc_name in ("steady", "forward_step", "reverse_step", "non_nominal_w_strip"):
            sc = res["scenarios"][sc_name]
            with self.subTest(scenario=sc_name):
                self.assertTrue(sc["passed"], sc)
                self.assertGreaterEqual(sc["horizon_s"], 3600.0)
                c = sc["coarse"]
                self.assertTrue(c["a7_exact_stoichiometry_passed"])
                self.assertLessEqual(c["max_flux_mismatch_rate_kg_s"], 1e-12)
                self.assertTrue(c["flux_check_peak"]["passed"])
                self.assertLessEqual(c["coke_stock_conservation_quad"]["rel_error"], 1e-6)
                self.assertLessEqual(c["strip_stock_rel_error"], 1e-6)
                self.assertLessEqual(c["reg_stock_rel_error"], 1e-6)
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

        # Dynamic W_strip(t) starts at 15,000 kg and relaxes cleanly toward 14,000 kg
        ws_c = res["scenarios"]["non_nominal_w_strip"]["coarse"]
        self.assertAlmostEqual(ws_c["w_strip_initial_kg"], 15000.0, places=6)
        self.assertAlmostEqual(ws_c["w_strip_final_kg"], 14000.0, places=1)

        # Transient steps expose the genuine boundary difference vs the delay-signal production DAE
        fwd_gap = res["scenarios"]["forward_step"]["production_dae_boundary_gap"]
        rev_gap = res["scenarios"]["reverse_step"]["production_dae_boundary_gap"]
        self.assertGreater(fwd_gap["peak_abs_c_sc_diff"], 1e-5)
        self.assertGreater(rev_gap["peak_abs_c_sc_diff"], 1e-5)
        self.assertGreater(fwd_gap["peak_abs_m_strip_diff_kg"], 0.1)

        # Deliberate mutant 1: flipped coke burn sign must raise CokeBalanceError with diagnostic
        with self.assertRaises(CokeBalanceError) as ctx_sign:
            run_v12_coupled_coke_balance_check(flip_coke_burn_sign=True)
        self.assertFalse(ctx_sign.exception.diagnostic["coke_stock_conservation_quad"]["passed"])

        # Deliberate mutant 2: constant mismatched shared flux must raise CokeBalanceError
        with self.assertRaises(CokeBalanceError) as ctx_flux:
            run_v12_coupled_coke_balance_check(mismatch_shared_flux_kg_s=0.05)
        self.assertTrue(ctx_flux.exception.diagnostic["flux_check_rate"]["mismatch_detected"])

        # Deliberate mutant 3: negative flux_sr_in must raise CokeBalanceError (not raw ValueError)
        with self.assertRaises(CokeBalanceError) as ctx_neg:
            run_v12_coupled_coke_balance_check(
                scenarios=(CoupledBalanceScenarioSpec("neg_flux", 0.0, 60.0, 60.0, 30.0),),
                mismatch_shared_flux_kg_s=-3.0,
            )
        self.assertIn("flux_in_reg", ctx_neg.exception.diagnostic["error"])

        # Same negative flux with raise_on_failure=False must return passed=False without KeyError
        neg_res = run_v12_coupled_coke_balance_check(
            scenarios=(CoupledBalanceScenarioSpec("neg_flux", 0.0, 60.0, 60.0, 30.0),),
            mismatch_shared_flux_kg_s=-3.0,
            raise_on_failure=False,
        )
        self.assertFalse(neg_res["passed"])
        self.assertFalse(neg_res["scenarios"]["neg_flux"]["passed"])
        self.assertIn("flux_in_reg", neg_res["scenarios"]["neg_flux"]["coarse"]["error"])
        self.assertFalse(neg_res["scenarios"]["neg_flux"]["grid_refinement"]["refined_strictly_better_or_equal"])

        # Deliberate mutant 4: zero-integral transient mismatch pulse returns to 0 at end
        # but must still fail peak flux mismatch gate
        with self.assertRaises(CokeBalanceError) as ctx_pulse:
            run_v12_coupled_coke_balance_check(
                scenarios=(CoupledBalanceScenarioSpec("pulse", 0.0, 600.0, 60.0, 30.0),),
                transient_flux_mismatch_pulse_kg_s=0.05,
            )
        self.assertTrue(ctx_pulse.exception.diagnostic["flux_check_rate"]["passed"])
        self.assertFalse(ctx_pulse.exception.diagnostic["flux_check_peak"]["passed"])
        self.assertGreater(ctx_pulse.exception.diagnostic["max_flux_mismatch_rate_kg_s"], 0.04)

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
        self.assertLessEqual(res["max_c5_alg_res_inf"], 1e-8)
        self.assertLessEqual(res["max_grid_alg_res_inf"], 1e-8)
        self.assertGreater(res["max_grid_unaligned_init_res_inf"], 1e-8)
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
        self.assertEqual(res["c6_sample_counts"], [121, 121, 121])
        self.assertTrue(res["c6_prefix_ok"])
        for diff in res["c6_prefix_max_diffs"]:
            self.assertLessEqual(diff, 1e-8)
        self.assertTrue(res["c6_median_budget"]["passed"])
        self.assertLessEqual(res["c6_median_wall_s"], 720.0)

        # Deliberate mutant 1: dropped sample fails PO-17 summary gate
        m_drop = run_v15_po17_c5_c6_check(drop_last_sample_mutant=True)
        self.assertFalse(m_drop["passed"])
        self.assertFalse(m_drop["po17_gate_summary"]["passed"])
        self.assertEqual(m_drop["po17_gate_summary"]["traj_samples"], 480)

        # Deliberate mutant 2: duplicated algebraic equation fails structural and observed rank
        m_dup = run_v15_po17_c5_c6_check(duplicate_equation_mutant=True)
        self.assertFalse(m_dup["passed"])
        self.assertLess(m_dup["structural_rank_sprank"], 8)
        self.assertLess(m_dup["po17_gate_summary"]["min_rank"], 8)

        # Deliberate mutant 3: misaligned U_NOM z0 passed into u_step fails initial residual gate
        m_init = run_v15_po17_c5_c6_check(use_misaligned_init_mutant=True)
        self.assertFalse(m_init["passed"])
        self.assertFalse(m_init["aligned_init_gate"]["passed"])

        # Deliberate mutant 4: fewer than 3 C6 runs fails overall gate
        m_runs = run_v15_po17_c5_c6_check(c6_runs=2)
        self.assertFalse(m_runs["passed"])
        self.assertEqual(len(m_runs["c6_wall_times_s"]), 2)

    def test_v23_108_case_eq06_envelope_full_nominal_and_mutants(self) -> None:
        # Full-capacity sweep (30,000 bbl/day = 4,336.08 t/day)
        res = run_v23_eq06_envelope_check()
        self.assertTrue(res["passed"], res)
        self.assertEqual(res["cases_total"], 108)
        self.assertEqual(res["feasible_count"], 24)
        self.assertEqual(res["infeasible_count"], 84)
        self.assertEqual(res["heat_feasible_count"], 98)
        self.assertEqual(res["heat_deficit_count"], 10)
        self.assertEqual(res["coke_violation_count"], 75)
        self.assertEqual(res["lump_failures"], [])
        self.assertEqual(res["energy_failures"], [])
        self.assertEqual(res["feasibility_mismatches"], [])
        self.assertEqual(res["supported_production_boundary"], SUPPORTED_PRODUCTION_BOUNDARY)
        self.assertEqual(res["owner_decision_status"], OWNER_DECISION_STATUS)
        self.assertEqual(res["provenance_class"], "DERIVED")

        for case in res["cases"]:
            self.assertTrue(case["lumps_ok"], case)
            self.assertLessEqual(case["lump_sum_err"], 1e-9)
            self.assertLessEqual(case["energy_rel_err"], 1e-4)

        # Nominal-feed sweep (21,600 bbl/day = 3,121.98 t/day): ceiling stays 7% of 30,000 bbl/day
        nom_feed_t_day = volume_bbl_to_mass_kg(21600.0, 0.910) / 1000.0
        res_nom = run_v23_eq06_envelope_check(feed_t_per_day=nom_feed_t_day)
        self.assertTrue(res_nom["passed"], res_nom)
        self.assertEqual(res_nom["cases_total"], 108)
        self.assertAlmostEqual(res_nom["feed_t_day"], nom_feed_t_day, places=6)
        self.assertAlmostEqual(res_nom["max_feed_t_day"], res["max_feed_t_day"], places=6)
        self.assertEqual(res_nom["feasible_count"], 44)
        self.assertEqual(res_nom["infeasible_count"], 64)
        self.assertEqual(res_nom["heat_feasible_count"], 98)
        self.assertEqual(res_nom["heat_deficit_count"], 10)
        self.assertEqual(res_nom["coke_violation_count"], 54)
        self.assertEqual(res_nom["feasibility_mismatches"], [])
        self.assertEqual(res_nom["energy_failures"], [])
        for case in res_nom["cases"]:
            self.assertTrue(case["lumps_ok"], case)
            self.assertLessEqual(case["lump_sum_err"], 1e-9)
            self.assertLessEqual(case["energy_rel_err"], 1e-4)

        # NaN propagation check (direct helper + mocked fcc_evaluate returning NaN q_coke_release_kw)
        self.assertTrue(math.isnan(_nan_propagating_max(0.0, float("nan"))))
        self.assertTrue(math.isnan(_nan_propagating_max(float("nan"), 1.0)))
        self.assertEqual(_nan_propagating_max(0.0, float("inf")), float("inf"))

        def _nan_q_release(*args, **kwargs):
            out = real_fcc_evaluate(*args, **kwargs)
            out["q_coke_release_kw"] = float("nan")
            return out

        with mock.patch("generators.equations.fcc_evaluate", side_effect=_nan_q_release):
            m_nan = run_v23_eq06_envelope_check()
        self.assertFalse(m_nan["passed"])
        self.assertEqual(len(m_nan["energy_failures"]), 108)
        self.assertTrue(all(math.isnan(row["energy_rel_err"]) for row in m_nan["energy_failures"]))

        # Deliberate mutant 1: flipped rate sign violates lump conservation/nonnegativity
        m_sign = run_v23_eq06_envelope_check(flip_rate_sign_mutant=True)
        self.assertFalse(m_sign["passed"])
        self.assertGreater(len(m_sign["lump_failures"]), 0)

        # Deliberate mutant 2: lowered coke ceiling rejects nominal feasible case
        m_coke = run_v23_eq06_envelope_check(coke_ceiling_mutant=True)
        self.assertFalse(m_coke["passed"])
        self.assertGreater(m_coke["coke_violation_count"], res["coke_violation_count"])

        # Deliberate mutant 3: injected heat deficit fails independent energy balance and nominal case
        m_heat = run_v23_eq06_envelope_check(heat_deficit_mutant=True)
        self.assertFalse(m_heat["passed"])
        self.assertGreater(m_heat["heat_deficit_count"], res["heat_deficit_count"])
        self.assertGreater(len(m_heat["energy_failures"]), 0)


if __name__ == "__main__":
    unittest.main()
