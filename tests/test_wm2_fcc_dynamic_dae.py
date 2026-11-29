#!/usr/bin/env python3
"""WM-2 Dynamic FCC DAE Unit, Formal Assurance (PO-16..PO-18), A4/A7, and Level A-D Tests."""
from __future__ import annotations

import ast
import hashlib
import json
import time
import unittest
from pathlib import Path

import numpy as np
import yaml

from evaluations.v2_boundary_audit import scan_observable_bytes_v2
from evaluations.wm2_fcc_validation import (
    DEFAULT_BLIND_KEY_PATH,
    DEFAULT_BLIND_PACK_PATH,
    DEFAULT_EVIDENCE_PATH,
    FCC_KG_S_TO_BBL_H,
    _load_cep_benchmark,
    compute_welch_octave_band_powers,
    evaluate_d3_contiguous_c2st,
    simulate_wm2_30d_industrial_run,
)
from ot.alarm_manager import ISA182AlarmManager
from ot.opcua_sparkplug_v2 import QUALITY_GOOD
from ot.sdt_historian import CompressionConfig, HistorianSample, TwoStageHistorianCompressor, verify_sdt_bounds
from ot.v2_tag_contract import load_observable_ot_tags_v2
from generators.fcc_dynamic_dae import (
    U_NOM,
    X_NOM,
    build_fcc_casadi_dae,
    evaluate_c5_slide_valve_step,
    simulate_fcc_trajectory,
    solve_steady_state_mumps,
    verify_a7_rational_stoichiometry,
    verify_po16_mms_order_and_tolerance,
    verify_po17_index1_jacobian_grid,
    verify_po18_arrhenius_simplex_and_flash_bounds,
)
from generators.world_kernel import evaluate_refinery_plant_snapshot

REPO_ROOT = Path(__file__).resolve().parent.parent
DESIGN_BASIS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml"


class TestWM2DynamicFCCDAE(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dae_bundle = build_fcc_casadi_dae()
        cls.ss = solve_steady_state_mumps(U_NOM, dae_bundle=cls.dae_bundle)
        cls.c5_1e8 = evaluate_c5_slide_valve_step(dae_bundle=cls.dae_bundle, rtol=1e-8, atol=1e-10)
        cls.mapping, cls.mapping_sha, cls.cols, cls.real_norm, cls.real_ctrl, cls.bp_med = _load_cep_benchmark()

    def test_a7_rational_stoichiometry_and_closed_loop_pid(self) -> None:
        a7 = verify_a7_rational_stoichiometry()
        self.assertTrue(a7["passed"], a7)
        self.assertTrue(a7["exact_rational_mode"])
        self.assertEqual(a7["exact_rational_residuals"], [["0", "0"], ["0", "0"], ["0", "0"]])
        self.assertEqual(a7["reaction_mass_sums"], ["0", "0"])

        # Exercise closed-loop velocity PID + LowDPOverrideSelector branch vs open-loop on cooler feed disturbance
        u_dist = U_NOM.copy()
        u_dist[3] -= 8.0  # cooler feed preheat disturbance (should cause PRIMARY ROT PID to OPEN u_sv)
        t_sp = float(self.ss["state"]["T_rxr_c"])
        traj_ol = simulate_fcc_trajectory(
            [u_dist for _ in range(30)],
            dt_seconds=60.0,
            x0_scaled=self.ss["xs_ss"],
            z0_scaled=self.ss["zs_ss"],
            dae_bundle=self.dae_bundle,
            closed_loop=False,
        )
        traj_cl = simulate_fcc_trajectory(
            [u_dist for _ in range(30)],
            dt_seconds=60.0,
            x0_scaled=self.ss["xs_ss"],
            z0_scaled=self.ss["zs_ss"],
            dae_bundle=self.dae_bundle,
            closed_loop=True,
            t_rxr_sp_c=t_sp,
        )
        self.assertLessEqual(traj_cl["max_mass_rel_residual"], 1e-6)
        self.assertLessEqual(traj_cl["carbon_rel_residual"], 1e-6)
        self.assertLessEqual(traj_cl["hydrogen_rel_residual"], 1e-6)
        self.assertLessEqual(traj_cl["sulfur_rel_residual"], 1e-6)
        # At healthy dP (~1.06 bar > 0.35 bar), PRIMARY ROT controller must be selected, u_sv must RISE,
        # and closed-loop ROT error must be strictly smaller than open-loop ROT error!
        self.assertTrue(all(ctrl == "PRIMARY" for ctrl in traj_cl["active_controllers"]), traj_cl["active_controllers"])
        self.assertGreater(float(traj_cl["u_phys"][-1, 1]), float(U_NOM[1]) + 1e-3)
        err_ol = abs(float(traj_ol["x_phys"][-1, 0]) - t_sp)
        err_cl = abs(float(traj_cl["x_phys"][-1, 0]) - t_sp)
        self.assertLess(err_cl, err_ol, f"Closed-loop error {err_cl:.4f} C should beat open-loop {err_ol:.4f} C")

        # Low-dP override protection: drop P_reg so dP < 0.35 bar -> LOW_DP_OVERRIDE must take over and close u_sv
        xs_low_dp = self.ss["xs_ss"].copy()
        p_rxr_bar = float(self.ss["xs_ss"][6] * X_NOM[6])
        xs_low_dp[7] = (p_rxr_bar - float(self.dae_bundle["params"].dP_head_bar) + 0.15) / X_NOM[7]
        traj_ovrd = simulate_fcc_trajectory(
            [u_dist for _ in range(5)],
            dt_seconds=60.0,
            x0_scaled=xs_low_dp,
            z0_scaled=self.ss["zs_ss"],
            dae_bundle=self.dae_bundle,
            closed_loop=True,
            t_rxr_sp_c=t_sp,
        )
        self.assertIn("LOW_DP_OVERRIDE", traj_ovrd["active_controllers"])
        self.assertLess(float(traj_ovrd["u_phys"][0, 1]), float(U_NOM[1]))

    def test_b3_steady_state_mumps_only_and_slice1_yield_parity(self) -> None:
        self.assertEqual(self.ss["linear_solver"], "mumps")
        self.assertIn(self.ss["ipopt_return_status"], {"Solve_Succeeded", "Solved_To_Acceptable_Level"})
        tree = ast.parse((REPO_ROOT / "generators" / "fcc_dynamic_dae.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                val = node.value.lower().strip()
                self.assertNotIn(val, {"ma27", "ma57", "ma86", "ma97", "hsl"}, f"Forbidden HSL solver string '{val}'")

        self.assertLessEqual(self.ss["max_xdot_scaled_inf"], 1e-8)
        self.assertGreaterEqual(self.ss["state"]["T_rxr_c"], 480.0)
        self.assertLessEqual(self.ss["state"]["T_rxr_c"], 560.0)
        self.assertGreaterEqual(self.ss["state"]["T_reg_c"], 650.0)
        self.assertLessEqual(self.ss["state"]["T_reg_c"], 760.0)
        self.assertLessEqual(self.ss["state"]["y_coke"] * 100.0, 7.0)

        db = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))
        s1_y = evaluate_refinery_plant_snapshot(db)["fcc"]["yields_wt_pct"]
        self.assertLessEqual(abs(self.ss["state"]["y_naphtha"] * 100.0 - float(s1_y["naphtha"])), 1.0)
        self.assertLessEqual(abs(self.ss["state"]["y_lpg"] * 100.0 - float(s1_y["lpg"])), 1.0)
        self.assertLessEqual(abs(self.ss["state"]["y_drygas"] * 100.0 - float(s1_y["dry_gas"])), 1.0)
        self.assertLessEqual(abs(self.ss["state"]["y_coke"] * 100.0 - float(s1_y["coke"])), 1.0)
        self.assertLessEqual(
            abs(self.ss["state"]["y_VGO"] * 100.0 - (float(s1_y["lco"]) + float(s1_y["slurry"]))),
            1.0,
        )

    def test_a3_a4_c5_c6_dynamic_step_closure_and_speed(self) -> None:
        self.assertTrue(self.c5_1e8["passed"], self.c5_1e8)
        self.assertGreaterEqual(self.c5_1e8["tau_f_min"], 1.0)
        self.assertLessEqual(self.c5_1e8["tau_f_min"], 4.0)
        self.assertGreaterEqual(self.c5_1e8["tau_s_min"], 60.0)
        self.assertLessEqual(self.c5_1e8["tau_s_min"], 120.0)
        self.assertGreaterEqual(self.c5_1e8["amplification_A"], 1.7)
        self.assertLessEqual(self.c5_1e8["amplification_A"], 2.5)
        self.assertGreaterEqual(self.c5_1e8["r_squared"], 0.99)

        # A4 integrated mass, C, H, S, and energy closure
        self.assertLessEqual(self.c5_1e8["max_mass_rel_residual"], 1e-6)
        self.assertLessEqual(self.c5_1e8["carbon_rel_residual"], 1e-6)
        self.assertLessEqual(self.c5_1e8["hydrogen_rel_residual"], 1e-6)
        self.assertLessEqual(self.c5_1e8["sulfur_rel_residual"], 1e-6)
        self.assertLessEqual(self.c5_1e8["energy_rel_residual"], 1e-4)

        # A3 tolerance sensitivity (rtol=1e-8 vs 1e-10 <= 1% drift)
        c5_1e10 = evaluate_c5_slide_valve_step(dae_bundle=self.dae_bundle, rtol=1e-10, atol=1e-12)
        for key in ("tau_f_min", "tau_s_min", "amplification_A"):
            rel_drift = abs(self.c5_1e8[key] - c5_1e10[key]) / max(1e-9, abs(c5_1e10[key]))
            self.assertLessEqual(rel_drift, 0.01, f"A3 drift on {key}: {rel_drift}")

        # C6 runtime >= 10x real time for 2-hour window
        u_step = U_NOM.copy()
        u_step[1] += 0.02
        t0 = time.perf_counter()
        simulate_fcc_trajectory(
            [u_step for _ in range(120)],
            dt_seconds=60.0,
            x0_scaled=self.ss["xs_ss"],
            z0_scaled=self.ss["zs_ss"],
            dae_bundle=self.dae_bundle,
        )
        wall = time.perf_counter() - t0
        self.assertLessEqual(wall, 720.0, f"C6 wall time exceeded 10x real-time budget: {wall}s")

    def test_po16_production_dae_mms_and_wrong_source_mutant(self) -> None:
        good = verify_po16_mms_order_and_tolerance(dae_bundle=self.dae_bundle, wrong_source_mutant=False)
        self.assertTrue(good["production_dae_time_mms_passed"], good)
        self.assertTrue(good["exercises_production_fcc_dae"])
        self.assertEqual(good["po16_register_status"], "accepted with conditions")
        self.assertGreaterEqual(good["idas_drop_1e4_to_1e6"], 10.0)
        self.assertGreaterEqual(good["idas_drop_1e6_to_1e8"], 10.0)
        self.assertLessEqual(good["idas_rtol_rel_errors"]["1e-08"], 1e-6)

        mutant = verify_po16_mms_order_and_tolerance(dae_bundle=self.dae_bundle, wrong_source_mutant=True)
        self.assertFalse(mutant["production_dae_time_mms_passed"], "PO-16 wrong-source mutant must fail")
        self.assertEqual(mutant["po16_register_status"], "failed")

    def test_po17_index1_sprank_243_distinct_points_and_duplicate_mutant(self) -> None:
        axes = self.mapping["po17_operating_grid"]["axes"]
        good = verify_po17_index1_jacobian_grid(axes, dae_bundle=self.dae_bundle, c5_result=self.c5_1e8)
        self.assertTrue(good["passed"], good)
        self.assertEqual(good["grid_points_checked"], 243)
        self.assertEqual(good["distinct_consistent_operating_points"], 243)
        self.assertEqual(good["trajectory_samples_checked"], 481)
        self.assertEqual(good["structural_rank_sprank"], 8)
        self.assertEqual(good["min_observed_rank"], 8)
        self.assertLessEqual(good["max_condition_number_2norm"], 1e8)
        self.assertEqual(good["idas_init_failures"], 0)

        mutant = verify_po17_index1_jacobian_grid(
            axes,
            dae_bundle=self.dae_bundle,
            c5_result=self.c5_1e8,
            duplicate_equation_mutant=True,
        )
        self.assertFalse(mutant["passed"], "PO-17 duplicate-equation mutant must fail")
        self.assertLess(mutant["structural_rank_sprank"], 8)
        self.assertLess(mutant["min_observed_rank"], 8)

    def test_po18_float_precheck_and_sign_flip_mutant(self) -> None:
        good = verify_po18_arrhenius_simplex_and_flash_bounds(flip_activation_energy_mutant=False)
        self.assertTrue(good["precheck_passed"], good)
        self.assertEqual(good["po18_register_status"], "planned")
        self.assertTrue(good["main_fractionator_flash_not_in_reduced_order_dae"])

        mutant = verify_po18_arrhenius_simplex_and_flash_bounds(flip_activation_energy_mutant=True)
        self.assertFalse(mutant["precheck_passed"], "PO-18 sign-flipped activation energy mutant must fail")

    def test_level_d_evidence_live_d3_reproduction_and_blind_pack_v2_scan(self) -> None:
        self.assertGreaterEqual(len(self.cols), 6)
        mapped_vars = {m["ppc_state_key"] for m in self.mapping["mapped_tags"]}
        self.assertIn("T_rxr_c", mapped_vars)
        self.assertIn("T_reg_c", mapped_vars)
        self.assertTrue((REPO_ROOT / "fixtures" / "golden" / "cep_fcc_benchmark_LICENSE.txt").exists())

        ev = json.loads(DEFAULT_EVIDENCE_PATH.read_text(encoding="utf-8"))
        self.assertTrue(ev["ci_levels_ac_passed"])
        self.assertTrue(ev["all_wm2_gates_strict_passed"])
        self.assertEqual(ev["wm2_gate_status"], "PROMOTED (ADR-0075)")
        self.assertEqual(ev["ipopt_linear_solver"], "mumps")
        ld = ev["level_d_cep_fcc_benchmark"]
        self.assertEqual(ld["d1_mapping_file_sha256"], self.mapping_sha)
        self.assertTrue(ld["d2_passed"])
        self.assertGreaterEqual(ld["d2_median_frac_within_0_5_decade"], 0.80)
        self.assertLessEqual(ld["d2_median_max_decade_diff"], 1.0)
        self.assertTrue(ld["d3_lr_passed"])
        self.assertLessEqual(ld["d3_median_lr_auc"], ld["d3_lr_ceiling"])
        self.assertTrue(ld["d3_gb_passed"])
        self.assertLessEqual(ld["d3_median_gb_auc"], ld["d3_gb_ceiling"])
        self.assertTrue(ld["d3_strict_passed"])
        self.assertTrue(ld["d3_power_check_passed"])
        self.assertGreaterEqual(ld["d3_skin_off_power_check"]["lr_mean_auc"], 0.90)
        self.assertGreaterEqual(ld["d3_skin_off_power_check"]["gb_mean_auc"], 0.90)

        le = ev["level_e_operational_realism"]
        self.assertTrue(le["passed"])
        self.assertEqual(le["simulated_days_per_seed"], 30)
        self.assertTrue(le["e1_raw_plant_mass_imbalance"]["passed"])
        self.assertTrue(le["e2_e3_e4_isa182_alarms"]["e3_passed"])
        self.assertTrue(le["e2_e3_e4_isa182_alarms"]["e4_passed"])
        self.assertTrue(le["c4_fcc_sdt_compression"]["passed"])
        self.assertTrue(le["e5_control_loop_health"]["passed"])
        self.assertTrue(le["e6_astm_lims_scatter"]["passed"])

        # Canonical digest integrity (excluding non-deterministic wall-clock timing)
        digest_obj = json.loads(json.dumps(ev))
        digest_obj.pop("evidence_digest_sha256", None)
        digest_obj["level_c_dynamic_step_and_speed"].pop("c6_2h_median_wall_seconds", None)
        digest_obj["level_c_dynamic_step_and_speed"].pop("c6_realtime_speedup", None)
        recomputed = hashlib.sha256(
            json.dumps(digest_obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        self.assertEqual(ev["evidence_digest_sha256"], recomputed)

        # Live reproduction of disjoint REAL-vs-REAL control (Finding 7)
        seed0 = int(ev["validation_seeds"][0])
        ctrl_live = evaluate_d3_contiguous_c2st(self.real_norm, self.real_ctrl, seed=seed0)
        self.assertAlmostEqual(ctrl_live["lr_mean_auc"], ld["d3_real_vs_real_control"]["lr_mean_auc"], delta=0.005)
        self.assertAlmostEqual(ctrl_live["gb_mean_auc"], ld["d3_real_vs_real_control"]["gb_mean_auc"], delta=0.005)

        # Live reproduction of seed-1 D2, skin-on D3, and skin-off D3 power check (Finding 7)
        sim0 = simulate_wm2_30d_industrial_run(seed=seed0, skin_on=True, dae_bundle=self.dae_bundle, ss=self.ss)
        psd0 = compute_welch_octave_band_powers(sim0, dt_seconds=600.0)
        diff0 = np.abs(np.log10(psd0 / self.bp_med))
        self.assertAlmostEqual(float(np.mean(diff0 <= 0.5)), ld["d2_per_seed"][0]["frac_cells_within_0_5_decade"], delta=0.005)
        self.assertAlmostEqual(float(np.max(diff0)), ld["d2_per_seed"][0]["max_decade_diff"], delta=0.005)

        d3_live0 = evaluate_d3_contiguous_c2st(self.real_norm, sim0, seed=seed0)
        self.assertAlmostEqual(d3_live0["lr_mean_auc"], ld["d3_per_seed"][0]["lr_mean_auc"], delta=0.005)
        self.assertAlmostEqual(d3_live0["gb_mean_auc"], ld["d3_per_seed"][0]["gb_mean_auc"], delta=0.005)

        sim_off = simulate_wm2_30d_industrial_run(seed=seed0, skin_on=False, dae_bundle=self.dae_bundle, ss=self.ss)
        c2st_off = evaluate_d3_contiguous_c2st(self.real_norm, sim_off, seed=seed0)
        self.assertGreaterEqual(c2st_off["lr_mean_auc"], 0.90)
        self.assertGreaterEqual(c2st_off["gb_mean_auc"], 0.90)

        # Live reproduction of seed-1 WM-2 Level E FCC alarm & C4 SDT metrics from sim0
        v2 = load_observable_ot_tags_v2()
        tags_by_id = {t["tag_id"]: t for t in v2["tags"]}
        mgr0 = ISA182AlarmManager.from_v2_tag_contract(v2)
        raw_rxr0 = []
        raw_reg0 = []
        for k in range(len(sim0)):
            t_s = float(k) * 600.0
            mgr0.process_sample("REFA.FCC.FI_4001.PV", t_s, float(sim0[k, 0]) * FCC_KG_S_TO_BBL_H, QUALITY_GOOD)
            mgr0.process_sample("REFA.FCC.AI_4005.PV", t_s, float(sim0[k, 2]), QUALITY_GOOD)
            mgr0.process_sample("REFA.FCC.TI_4002.PV", t_s, float(sim0[k, 4]), QUALITY_GOOD)
            mgr0.process_sample("REFA.FCC.TI_4003.PV", t_s, float(sim0[k, 6]), QUALITY_GOOD)
            raw_rxr0.append(HistorianSample("REFA.FCC.TI_4002.PV", t_s, float(sim0[k, 4]), QUALITY_GOOD))
            raw_reg0.append(HistorianSample("REFA.FCC.TI_4003.PV", t_s, float(sim0[k, 6]), QUALITY_GOOD))
        kpis0 = mgr0.evaluate_isa182_kpis(start_s=0.0, end_s=30.0 * 86400.0)
        self.assertEqual(kpis0["total_activations"], le["e2_e3_e4_isa182_alarms"]["per_seed"][0]["total_activations"])
        self.assertEqual(
            kpis0["pct_10min_bins_in_flood"],
            le["e2_e3_e4_isa182_alarms"]["per_seed"][0]["pct_10min_bins_in_flood"],
        )
        rxr_cfg0 = CompressionConfig.from_v2_tag(tags_by_id["REFA.FCC.TI_4002.PV"])
        reg_cfg0 = CompressionConfig.from_v2_tag(tags_by_id["REFA.FCC.TI_4003.PV"])
        arch_rxr0, stats_rxr0 = TwoStageHistorianCompressor(rxr_cfg0, strict_comp_dev_budget=True).compress(raw_rxr0)
        arch_reg0, stats_reg0 = TwoStageHistorianCompressor(reg_cfg0, strict_comp_dev_budget=True).compress(raw_reg0)
        audit_rxr0 = verify_sdt_bounds(raw_rxr0, arch_rxr0, rxr_cfg0.comp_dev_eu, rxr_cfg0.comp_max_seconds)
        audit_reg0 = verify_sdt_bounds(raw_reg0, arch_reg0, reg_cfg0.comp_dev_eu, reg_cfg0.comp_max_seconds)
        self.assertTrue(audit_rxr0["passed"])
        self.assertTrue(audit_reg0["passed"])
        self.assertEqual(stats_rxr0["compression_ratio"], le["c4_fcc_sdt_compression"]["per_seed"][0]["rxr_compression_ratio"])
        self.assertEqual(stats_reg0["compression_ratio"], le["c4_fcc_sdt_compression"]["per_seed"][0]["reg_compression_ratio"])

        # Full v2 boundary scan on blinded trial pack (including hidden canary & source labels)
        pack_bytes = DEFAULT_BLIND_PACK_PATH.read_bytes()
        hits = scan_observable_bytes_v2(pack_bytes)
        self.assertEqual(hits, [], f"Blinded trial pack leaked forbidden v2 markers: {hits}")
        pack_obj = json.loads(pack_bytes.decode("utf-8"))
        self.assertEqual(len(pack_obj["episodes"]), 10)
        self.assertEqual(pack_obj["provenance_class"], "DERIVED")
        self.assertNotIn("5 real", pack_obj["purpose"].lower())

        key_obj = json.loads(DEFAULT_BLIND_KEY_PATH.read_text(encoding="utf-8"))
        self.assertEqual(key_obj["canary"], "PPC_HIDDEN_WM2_BLIND_EVAL_KEY_DO_NOT_EXPORT")
        sources = [row["ground_truth_source"] for row in key_obj["answer_key"]]
        self.assertEqual(sources.count("REAL_CEP_FCC"), 5)
        self.assertEqual(sources.count("SYNTHETIC_PPC_WM2"), 5)


if __name__ == "__main__":
    unittest.main()
