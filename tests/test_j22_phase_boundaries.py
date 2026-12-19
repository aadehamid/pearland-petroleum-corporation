#!/usr/bin/env python3
"""Tests for PPC issue #142 (J22): phase-boundary detection and guarded thermo (V20/V21)."""
from __future__ import annotations

import json
import math
import unittest

from generators.phase_boundary_guard import (
    C8_LIMITS,
    DREAL4_LIVE_STATUS,
    M3_PER_BBL,
    WATER_DENSITY_60F_KG_M3,
    WM3_EVIDENCE_PATH,
    _nan_propagating_max,
    audit_pr_phase_boundaries,
    check_po18_proof_box,
    classify_cell_phase_boundary,
    classify_rachford_rice_state,
    evaluate_guarded_thermo,
    mix_specific_volume_60f,
    require_finite_real,
    select_representative_pr_cells,
    solve_rachford_rice_bracketed,
    verify_minute_180_sgc_accounting,
    verify_po18_committed_evidence,
)
from generators.wm3_plantwide_aging import (
    EQUINOR_BAKKEN_OBSERVED,
    EQUINOR_MARS_OBSERVED,
    EQUINOR_SGC_OBSERVED,
    TabulatedPengRobinsonThermo,
    blend_assays_by_mass,
    simulate_holdout_sgc_crude_switch_transient,
)


class TestJ22PhaseBoundaries(unittest.TestCase):
    def test_strict_finite_real_and_nan_propagating_max(self) -> None:
        self.assertEqual(require_finite_real(0), 0.0)
        self.assertEqual(require_finite_real(1 << 53), float(1 << 53))
        self.assertEqual(require_finite_real(-(1 << 53)), float(-(1 << 53)))
        self.assertEqual(require_finite_real(3.5), 3.5)

        for bad in (
            True,
            False,
            float("nan"),
            float("inf"),
            float("-inf"),
            (1 << 53) + 1,
            -(1 << 53) - 1,
            10**400,
            "1.0",
            None,
        ):
            with self.subTest(bad=repr(bad)[:40]), self.assertRaises(ValueError):
                require_finite_real(bad, "x")

        self.assertTrue(math.isnan(_nan_propagating_max([0.0, float("nan")])))
        self.assertTrue(math.isnan(_nan_propagating_max([float("nan"), 1.0])))
        self.assertEqual(_nan_propagating_max([0.0, 2.5, 1.0]), 2.5)
        with self.assertRaises(ValueError):
            _nan_propagating_max([])

    def test_v20_po18_proof_box_and_rachford_rice_states(self) -> None:
        inside = check_po18_proof_box(520.0, 705.0, 0.0012, 6.5, 0.025)
        self.assertTrue(inside["in_domain"])
        self.assertTrue(all(inside["domain_mask"].values()))
        self.assertEqual(inside["rejected_samples"], [])
        self.assertEqual(inside["max_boundary_residual"], 0.0)

        # Trajectory samples outside PO-18 proof box
        outside = check_po18_proof_box(470.0, 770.0, 0.0060, 2.0, 0.060)
        self.assertFalse(outside["in_domain"])
        self.assertEqual(len(outside["rejected_samples"]), 5)
        for sample in outside["rejected_samples"]:
            self.assertIn("input", sample)
            self.assertIn("residual", sample)
            self.assertIn("reason", sample)
            self.assertGreater(sample["residual"], 0.0)
        self.assertTrue(math.isclose(outside["max_boundary_residual"], 10.0, rel_tol=1e-12))

        bad_num = check_po18_proof_box(float("nan"), 705.0, 0.0012, 6.5, True)  # type: ignore[arg-type]
        self.assertFalse(bad_num["in_domain"])
        self.assertTrue(math.isnan(bad_num["max_boundary_residual"]))
        self.assertEqual(len(bad_num["rejected_samples"]), 2)

        # Exact mutually exclusive binary Rachford-Rice states
        sub = classify_rachford_rice_state(0.2, 1.5, 0.5)
        self.assertEqual(sub["state"], "subcooled_liquid")
        self.assertIsNone(sub["bracket"])
        self.assertLess(sub["f0"], 0.0)

        sup = classify_rachford_rice_state(0.8, 4.0, 0.8)
        self.assertEqual(sup["state"], "superheated_vapor")
        self.assertIsNone(sup["bracket"])
        self.assertGreater(sup["f1"], 0.0)

        bub = classify_rachford_rice_state(0.5, 1.5, 0.5)
        self.assertEqual(bub["state"], "bubble_endpoint")
        self.assertEqual(bub["bracket"], [0.0, 0.0])
        bub_sol = solve_rachford_rice_bracketed(0.5, 1.5, 0.5)
        self.assertEqual(bub_sol["vapor_fraction"], 0.0)
        self.assertEqual(bub_sol["phase"], "bubble_endpoint")

        dew = classify_rachford_rice_state(0.25, 4.0, 0.8)
        self.assertEqual(dew["state"], "dew_endpoint")
        self.assertEqual(dew["bracket"], [1.0, 1.0])
        dew_sol = solve_rachford_rice_bracketed(0.25, 4.0, 0.8)
        self.assertEqual(dew_sol["vapor_fraction"], 1.0)
        self.assertEqual(dew_sol["phase"], "dew_endpoint")

        # Symmetric two-phase case: exact root V = 0.5
        two = classify_rachford_rice_state(0.5, 4.0, 0.25)
        self.assertEqual(two["state"], "bracketed_two_phase")
        self.assertEqual(two["bracket"], [0.0, 1.0])
        sol = solve_rachford_rice_bracketed(0.5, 4.0, 0.25)
        self.assertEqual(sol["phase"], "bracketed_two_phase")
        self.assertAlmostEqual(sol["vapor_fraction"], 0.5, places=12)
        self.assertLessEqual(abs(sol["f_residual"]), 1e-12)
        self.assertLess(sol["df_dv"], 0.0)
        for key in ("vapor_fraction", "f_residual", "df_dv", "phase", "bracket", "input_domain", "basis"):
            self.assertIn(key, sol)

        # Unbracketed / invalid K and out-of-domain z1 / K
        for z1, k1, k2, expected_state in (
            (0.5, 0.9, 0.5, "unbracketed_invalid"),
            (0.5, 2.0, 1.2, "unbracketed_invalid"),
            (0.5, -2.0, 0.5, "unbracketed_invalid"),
            (0.5, 2.0, 0.0, "unbracketed_invalid"),
            (0.01, 4.0, 0.25, "out_of_domain"),
            (0.5, 25.0, 0.25, "out_of_domain"),
            (0.5, 4.0, 0.01, "out_of_domain"),
            (float("nan"), 4.0, 0.25, "out_of_domain"),
            (True, 4.0, 0.25, "out_of_domain"),
        ):
            with self.subTest(z1=z1, k1=k1, k2=k2):
                res = classify_rachford_rice_state(z1, k1, k2)  # type: ignore[arg-type]
                self.assertEqual(res["state"], expected_state)
                self.assertIsNone(res["bracket"])
                self.assertTrue(res["rejected_samples"])
                for sample in res["rejected_samples"]:
                    self.assertIn("input", sample)
                    self.assertIn("residual", sample)
                    self.assertIn("reason", sample)
                with self.assertRaises(ValueError):
                    solve_rachford_rice_bracketed(z1, k1, k2)  # type: ignore[arg-type]

    def test_v20_committed_po18_dreal4_evidence_pins(self) -> None:
        ev_check = verify_po18_committed_evidence()
        self.assertTrue(ev_check["passed"], ev_check)
        self.assertEqual(ev_check["unsat_count"], 4)
        self.assertEqual(ev_check["delta_sat_count"], 1)
        self.assertLessEqual(ev_check["precision_delta"], 1e-3)
        self.assertEqual(ev_check["po18_register_status"], "accepted with conditions")
        self.assertTrue(ev_check["query_sha256_verified"])
        self.assertTrue(ev_check["trayed_model_reverify_note_present"])
        self.assertEqual(ev_check["dreal4_live_status"], DREAL4_LIVE_STATUS)
        self.assertEqual(ev_check["dreal4_live_status"], "NOT_RUN_DOCKER_DAEMON_STOPPED")

    def test_v21_live_pr_phase_boundary_audit_and_guards(self) -> None:
        # Unit checks on cell phase-boundary classifier
        self.assertEqual(classify_cell_phase_boundary((0.0, 0.0, 0.0, 0.0))["phase_class"], "pure_liquid")
        self.assertFalse(classify_cell_phase_boundary((0.0, 0.0, 0.0, 0.0))["crosses_phase"])
        self.assertEqual(classify_cell_phase_boundary((1.0, 1.0, 1.0, 1.0))["phase_class"], "pure_vapor")
        self.assertEqual(classify_cell_phase_boundary((0.2, 0.3, 0.4, 0.5))["phase_class"], "two_phase_interior")
        self.assertFalse(classify_cell_phase_boundary((0.2, 0.3, 0.4, 0.5))["crosses_phase"])
        self.assertEqual(classify_cell_phase_boundary((0.0, 0.0, 0.1, 0.2))["phase_class"], "crosses_bubble")
        self.assertTrue(classify_cell_phase_boundary((0.0, 0.0, 0.1, 0.2))["crosses_phase"])
        self.assertEqual(classify_cell_phase_boundary((0.8, 0.9, 1.0, 1.0))["phase_class"], "crosses_dew")
        self.assertTrue(classify_cell_phase_boundary((0.8, 0.9, 1.0, 1.0))["crosses_phase"])
        self.assertEqual(classify_cell_phase_boundary((0.0, 0.0, 1.0, 1.0))["phase_class"], "straddles_phase_change")
        self.assertTrue(classify_cell_phase_boundary((0.0, 0.0, 1.0, 1.0))["crosses_phase"])

        for bad_vfs in ((), (-0.1, 0.5), (0.5, 1.1), (0.5, float("nan")), (True, 0.5)):
            with self.subTest(bad_vfs=bad_vfs), self.assertRaises(ValueError):
                classify_cell_phase_boundary(bad_vfs)  # type: ignore[arg-type]

        pr = TabulatedPengRobinsonThermo()
        selected = select_representative_pr_cells(pr)
        for key in ("liquid", "vapor", "endpoint", "straddling_bubble_knee"):
            self.assertIn(key, selected, f"Missing representative cell {key}")
        self.assertEqual(len(set(selected.values())), 4, f"Expected 4 distinct cells, got {selected}")

        audit = audit_pr_phase_boundaries(pr, list(selected.values()))
        summary = audit["summary"]
        self.assertEqual(summary["cells_audited"], len(selected))
        self.assertEqual(summary["points_audited"], 9 * len(selected))
        self.assertGreaterEqual(summary["straddling_cells_count"], 1)
        self.assertTrue(summary["c8_limits_passed"], summary)
        self.assertLessEqual(summary["max_vf_abs_error"], C8_LIMITS["max_vf_abs_error"])
        self.assertLessEqual(summary["max_enthalpy_span_error"], C8_LIMITS["max_enthalpy_span_error"])
        self.assertLessEqual(summary["max_density_rel_error"], C8_LIMITS["max_density_rel_error_at_bubble_knee"])

        # Disabling fallback on density-sensitive straddling cell fails closed
        knee_cell = selected["straddling_bubble_knee"]
        knee_report = next(c for c in audit["cells"] if tuple(c["cell"]) == knee_cell)
        self.assertTrue(knee_report["classification"]["crosses_phase"])
        self.assertFalse(knee_report["no_fallback_decision_available"])
        self.assertEqual(knee_report["no_fallback_status"], "DECISION_UNAVAILABLE_NO_FALLBACK")

        # Direct guarded-evaluator checks: with fallback, without fallback, out-of-box, non-positive (T, P)
        i, j = knee_cell
        t_mid = 0.5 * (float(pr.t_grid_k[i]) + float(pr.t_grid_k[i + 1]))
        p_mid = math.exp(0.5 * (float(pr.ln_p_grid[j]) + float(pr.ln_p_grid[j + 1])))

        no_fb = evaluate_guarded_thermo(
            t_mid,
            p_mid,
            lookup_fn=pr.lookup,
            direct_flash_fn=None,
            density_sensitive=True,
            crosses_phase=True,
        )
        self.assertFalse(no_fb["decision_available"])
        self.assertEqual(no_fb["status"], "DECISION_UNAVAILABLE_NO_FALLBACK")
        self.assertFalse(no_fb["fallback_used"])
        self.assertTrue(no_fb["rejected_samples"])

        with_fb = evaluate_guarded_thermo(
            t_mid,
            p_mid,
            lookup_fn=pr.lookup,
            direct_flash_fn=pr.flash_exact,
            density_sensitive=True,
            crosses_phase=True,
        )
        self.assertTrue(with_fb["decision_available"])
        self.assertTrue(with_fb["fallback_used"])
        self.assertEqual(with_fb["provenance_class"], "DERIVED")
        for key in ("phase", "bracket", "input_domain", "basis", "fallback_used", "extrapolated", "provenance_class"):
            self.assertIn(key, with_fb)

        oob_no_fb = evaluate_guarded_thermo(300.0, 5.0e5, lookup_fn=pr.lookup, direct_flash_fn=None)
        self.assertFalse(oob_no_fb["decision_available"])
        self.assertTrue(oob_no_fb["extrapolated"])
        self.assertEqual(oob_no_fb["status"], "DECISION_UNAVAILABLE_NO_FALLBACK")
        self.assertTrue(oob_no_fb["rejected_samples"])
        self.assertGreater(oob_no_fb["rejected_samples"][0]["residual"], 0.0)

        oob_with_fb = evaluate_guarded_thermo(355.0, 5.0e5, lookup_fn=pr.lookup, direct_flash_fn=pr.flash_exact)
        self.assertTrue(oob_with_fb["decision_available"])
        self.assertTrue(oob_with_fb["extrapolated"])
        self.assertTrue(oob_with_fb["fallback_used"])

        for bad_t, bad_p in ((0.0, 5.0e5), (-10.0, 5.0e5), (500.0, 0.0), (500.0, -1.0), (float("nan"), 5.0e5), (True, 5.0e5)):
            with self.subTest(bad_t=bad_t, bad_p=bad_p):
                rej = evaluate_guarded_thermo(bad_t, bad_p, lookup_fn=pr.lookup, direct_flash_fn=pr.flash_exact)  # type: ignore[arg-type]
                self.assertFalse(rej["decision_available"])
                self.assertEqual(rej["status"], "REJECTED_INVALID_INPUT")
                self.assertTrue(rej["rejected_samples"])
                for sample in rej["rejected_samples"]:
                    self.assertIn("input", sample)
                    self.assertIn("residual", sample)
                    self.assertIn("reason", sample)

        # Verify C7/C8 limits against committed WM-3 evidence JSON
        wm3_ev = json.loads(WM3_EVIDENCE_PATH.read_text(encoding="utf-8"))
        pr_ev = wm3_ev["tabulated_peng_robinson_thermo"]
        self.assertTrue(pr_ev["passed"])
        self.assertLessEqual(pr_ev["max_vf_abs_error"], C8_LIMITS["max_vf_abs_error"])
        self.assertLessEqual(pr_ev["max_enthalpy_span_error"], C8_LIMITS["max_enthalpy_span_error"])
        self.assertLessEqual(pr_ev["median_density_rel_error"], C8_LIMITS["median_density_rel_error"])
        self.assertLessEqual(pr_ev["p95_density_rel_error"], C8_LIMITS["p95_density_rel_error"])
        self.assertLessEqual(
            pr_ev["max_density_rel_error_at_bubble_knee"],
            C8_LIMITS["max_density_rel_error_at_bubble_knee"],
        )
        c7_ev = wm3_ev["holdout_sgc_crude_switch_transient"]
        self.assertTrue(c7_ev["passed"])
        self.assertTrue(c7_ev["chsno_balance_check"]["passed"])
        self.assertEqual(c7_ev["chsno_balance_check"]["rel_tol"], 1e-9)

    def test_v21_specific_volume_mixing_and_minute_180_sgc_replay(self) -> None:
        from_assay = blend_assays_by_mass([(EQUINOR_MARS_OBSERVED, 0.5), (EQUINOR_BAKKEN_OBSERVED, 0.5)])
        to_assay = EQUINOR_SGC_OBSERVED

        mix_half = mix_specific_volume_60f(from_assay.sg_60_60, to_assay.sg_60_60, 0.5)
        expected_v = 0.5 / from_assay.sg_60_60 + 0.5 / to_assay.sg_60_60
        self.assertAlmostEqual(mix_half["v_spec_rel"], expected_v, places=15)
        self.assertAlmostEqual(mix_half["sg_60_60"], 1.0 / expected_v, places=15)
        self.assertAlmostEqual(
            mix_half["ref_kg_per_bbl_water_60f"],
            M3_PER_BBL * WATER_DENSITY_60F_KG_M3,
            places=15,
        )

        replay = verify_minute_180_sgc_accounting(target_minute=180, rel_tol=1e-9)
        self.assertTrue(replay["passed"], replay)
        self.assertTrue(replay["ref_factor_exact"])
        self.assertLessEqual(replay["sg_rel_error"], 1e-9)
        self.assertLessEqual(replay["max_species_rel_residual"], 1e-9)
        self.assertEqual(len(replay["outlet_cuts"]), 7)

        # Full transient agrees in monotonicity and target SGC properties
        tr = simulate_holdout_sgc_crude_switch_transient()
        self.assertTrue(tr["sulfur_monotone_non_decreasing"])
        self.assertTrue(tr["api_monotone_non_increasing"])
        self.assertLess(replay["api_gravity"], tr["initial_api_gravity"])
        self.assertGreater(replay["api_gravity"], tr["final_api_gravity"])

        # Corrupted-cut mutant breaks C/H/S/N/O closure
        corrupt = verify_minute_180_sgc_accounting(target_minute=180, corrupt_cut="VGO", rel_tol=1e-9)
        self.assertFalse(corrupt["passed"])
        self.assertFalse(corrupt["balance_check"]["passed"])
        self.assertGreater(corrupt["max_species_rel_residual"], 1e-9)


if __name__ == "__main__":
    unittest.main()
