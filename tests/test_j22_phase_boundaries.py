#!/usr/bin/env python3
"""Tests for PPC issue #142 (J22): phase-boundary detection and guarded thermo (V20/V21)."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import tempfile
import unittest

from generators.phase_boundary_guard import (
    C8_LIMITS,
    M3_PER_BBL,
    PO18_EVIDENCE_PATH,
    WATER_DENSITY_60F_KG_M3,
    WM3_EVIDENCE_PATH,
    _nan_propagating_max,
    audit_pr_phase_boundaries,
    check_po18_proof_box,
    classify_cell_phase_boundary,
    classify_rachford_rice_state,
    evaluate_guarded_thermo,
    evaluate_pr_thermo_guarded,
    lookup_pr_cell_crossing,
    mix_specific_volume_60f,
    require_finite_real,
    run_guarded_wm3_plantwide_campaign,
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
        # Strict JSON serialization succeeds (non-finite floats sanitized to strings)
        json.dumps(bad_num["rejected_samples"], allow_nan=False)

        # Also check strict JSON serialization on +/-inf and huge int rejected samples
        bad_inf = check_po18_proof_box(float("inf"), float("-inf"), 0.0012, 10**400, 0.025)
        self.assertFalse(bad_inf["in_domain"])
        self.assertEqual(len(bad_inf["rejected_samples"]), 3)
        json.dumps(bad_inf["rejected_samples"], allow_nan=False)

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

        # Unconverged Rachford-Rice iteration budget must raise ValueError, never return partial root
        with self.assertRaises(ValueError):
            solve_rachford_rice_bracketed(0.1, 20.0, 0.05, max_iter=1)

        # Non-negative residuals for k2 <= 0 invalid bounds
        for bad_k2, expected_res in ((0.0, 0.0), (-5.0, 5.0)):
            with self.subTest(bad_k2=bad_k2):
                res = classify_rachford_rice_state(0.5, 2.0, bad_k2)
                self.assertEqual(res["state"], "unbracketed_invalid")
                self.assertGreaterEqual(res["rejected_samples"][0]["residual"], 0.0)
                self.assertEqual(res["rejected_samples"][0]["residual"], expected_res)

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
        self.assertTrue(ev_check["dreal4_live_status"].startswith("NOT_RUN_DOCKER_"))

        # Explicit docker_status override is respected
        ov = verify_po18_committed_evidence(docker_status="NOT_RUN_CUSTOM")
        self.assertEqual(ov["dreal4_live_status"], "NOT_RUN_CUSTOM")

        # Tamper tests: solver_image_digest, solver_version, exit_code, smt2_sha256
        base = json.loads(PO18_EVIDENCE_PATH.read_text(encoding="utf-8"))

        def _write_resigned(tmp_path: Path, data: dict) -> Path:
            payload = {k: v for k, v in data.items() if k != "evidence_digest_sha256"}
            payload["evidence_digest_sha256"] = hashlib.sha256(
                json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            out = tmp_path / "tampered.json"
            out.write_text(json.dumps(payload), encoding="utf-8")
            return out

        with tempfile.TemporaryDirectory(prefix="j22-po18-tamper-") as td:
            td_path = Path(td)
            t1 = json.loads(json.dumps(base))
            t1["solver_image_digest"] = "dreal/dreal4@sha256:" + "0" * 64
            r1 = verify_po18_committed_evidence(_write_resigned(td_path, t1))
            self.assertFalse(r1["passed"])
            self.assertTrue(any("solver_image_digest" in e for e in r1["errors"]))

            t2 = json.loads(json.dumps(base))
            t2["solver_version"] = "dReal v9.99.0"
            r2 = verify_po18_committed_evidence(_write_resigned(td_path, t2))
            self.assertFalse(r2["passed"])
            self.assertTrue(any("solver_version" in e for e in r2["errors"]))

            t3 = json.loads(json.dumps(base))
            t3["checks"]["arrhenius_positivity_and_monotonicity"]["exit_code"] = 1
            r3 = verify_po18_committed_evidence(_write_resigned(td_path, t3))
            self.assertFalse(r3["passed"])
            self.assertTrue(any("exit_code" in e for e in r3["errors"]))

            t4 = json.loads(json.dumps(base))
            t4["checks"]["rachford_rice_flash_uniqueness"]["smt2_sha256"] = "a" * 64
            r4 = verify_po18_committed_evidence(_write_resigned(td_path, t4))
            self.assertFalse(r4["passed"])
            self.assertFalse(r4["query_sha256_verified"])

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
        # 4-cell boundary-stress sample passes pointwise ceilings, NOT full-grid p95 distribution limit
        self.assertTrue(summary["pointwise_ceilings_passed"], summary)
        self.assertGreater(summary["p95_density_rel_error"], C8_LIMITS["p95_density_rel_error"])
        self.assertFalse(summary["full_c8_limits_passed"])
        self.assertFalse(summary["c8_limits_passed"])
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
        self.assertEqual(oob_with_fb["phase"], "out_of_box")

        # density_sensitive + near_boundary / transition band (without and with fallback)
        def _near_bubble_lookup(_t: float, _p: float) -> dict[str, float]:
            return {"vapor_fraction": 0.02, "enthalpy_j_mol": 1000.0, "density_kg_m3": 450.0}

        nb_no_fb = evaluate_guarded_thermo(
            500.0,
            6.0e5,
            lookup_fn=_near_bubble_lookup,
            direct_flash_fn=None,
            density_sensitive=True,
        )
        self.assertFalse(nb_no_fb["decision_available"])
        self.assertEqual(nb_no_fb["status"], "DECISION_UNAVAILABLE_NO_FALLBACK")
        self.assertEqual(nb_no_fb["phase"], "near_phase_boundary")

        nb_with_fb = evaluate_guarded_thermo(
            500.0,
            6.0e5,
            lookup_fn=_near_bubble_lookup,
            direct_flash_fn=pr.flash_exact,
            density_sensitive=True,
            near_boundary=True,
        )
        self.assertTrue(nb_with_fb["decision_available"])
        self.assertEqual(nb_with_fb["status"], "DIRECT_FLASH_NEAR_BOUNDARY")
        self.assertEqual(nb_with_fb["phase"], "near_phase_boundary")
        self.assertTrue(nb_with_fb["fallback_used"])

        # Invalid callback outputs fail closed cleanly
        for bad_out in (
            {"vapor_fraction": -0.2, "enthalpy_j_mol": 1000.0, "density_kg_m3": 100.0},
            {"vapor_fraction": 0.5, "enthalpy_j_mol": 1000.0, "density_kg_m3": float("nan")},
            {"vapor_fraction": 0.5, "enthalpy_j_mol": 1000.0, "density_kg_m3": -10.0},
            {"vapor_fraction": 0.5, "enthalpy_j_mol": float("inf"), "density_kg_m3": 100.0},
        ):
            with self.subTest(bad_out=bad_out):
                rej_cb = evaluate_guarded_thermo(
                    500.0,
                    6.0e5,
                    lookup_fn=lambda _t, _p, _o=bad_out: _o,
                    direct_flash_fn=pr.flash_exact,
                )
                self.assertFalse(rej_cb["decision_available"])
                self.assertEqual(rej_cb["status"], "REJECTED_INVALID_CALLBACK_OUTPUT")
                self.assertTrue(rej_cb["rejected_samples"])
                json.dumps(rej_cb["rejected_samples"], allow_nan=False)

                rej_fb = evaluate_guarded_thermo(
                    500.0,
                    6.0e5,
                    lookup_fn=pr.lookup,
                    direct_flash_fn=lambda _t, _p, _o=bad_out: _o,
                    crosses_phase=True,
                )
                self.assertFalse(rej_fb["decision_available"])
                self.assertEqual(rej_fb["status"], "REJECTED_INVALID_CALLBACK_OUTPUT")
                self.assertTrue(rej_fb["rejected_samples"])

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

        # Tiny SG underflow / 0.0 * inf overflow must raise ValueError cleanly
        with self.assertRaises(ValueError):
            mix_specific_volume_60f(1e-310, to_assay.sg_60_60, 1.0)
        with self.assertRaises(ValueError):
            mix_specific_volume_60f(1e-310, to_assay.sg_60_60, 0.5)

        # Reject bool target_minute / rel_tol
        with self.assertRaises(ValueError):
            verify_minute_180_sgc_accounting(target_minute=True)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            verify_minute_180_sgc_accounting(rel_tol=False)  # type: ignore[arg-type]

        replay = verify_minute_180_sgc_accounting(target_minute=180, rel_tol=1e-9)
        self.assertTrue(replay["passed"], replay)
        self.assertTrue(replay["compared_to_wm3_sim"])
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

    def test_neon_high_round2_regressions(self) -> None:
        # 1. density_sensitive + near_boundary bypasses lookup_fn (even if lookup_fn fails/raises)
        def _boom_lookup(_t: float, _p: float) -> dict[str, float]:
            raise AssertionError("lookup_fn must not be called when density_sensitive and near_boundary")

        def _ok_direct(_t: float, _p: float) -> dict[str, float]:
            return {"vapor_fraction": 0.02, "density_kg_m3": 680.0, "enthalpy_j_mol": 1.2e4}

        res_direct = evaluate_guarded_thermo(
            450.0,
            5.0e5,
            lookup_fn=_boom_lookup,
            direct_flash_fn=_ok_direct,
            density_sensitive=True,
            near_boundary=True,
        )
        self.assertTrue(res_direct["decision_available"])
        self.assertEqual(res_direct["status"], "DIRECT_FLASH_NEAR_BOUNDARY")
        self.assertTrue(res_direct["fallback_used"])

        res_no_fb = evaluate_guarded_thermo(
            450.0,
            5.0e5,
            lookup_fn=_boom_lookup,
            direct_flash_fn=None,
            density_sensitive=True,
            near_boundary=True,
        )
        self.assertFalse(res_no_fb["decision_available"])
        self.assertEqual(res_no_fb["status"], "DECISION_UNAVAILABLE_NO_FALLBACK")

        # 2. target_minute < 180 fails closed instead of fabricating 0.0 errors / passed=True
        early = verify_minute_180_sgc_accounting(target_minute=150, rel_tol=1e-9)
        self.assertFalse(early["passed"])
        self.assertFalse(early["compared_to_wm3_sim"])
        self.assertIsNone(early["sg_rel_error"])
        self.assertIsNone(early["api_abs_error"])

        # 3. select_representative_pr_cells selects straddles_phase_change and rejects NaN density
        import numpy as np
        from types import SimpleNamespace
        from generators.phase_boundary_guard import select_representative_pr_cells

        straddle_thermo = SimpleNamespace(
            vf_grid=np.array([[0.0, 1.0], [0.0, 1.0]]),
            rho_grid_kg_m3=np.array([[700.0, 10.0], [700.0, 10.0]]),
        )
        sel = select_representative_pr_cells(straddle_thermo)
        self.assertEqual(sel["straddling_bubble_knee"], (0, 0))

        nan_thermo = SimpleNamespace(
            vf_grid=np.array([[0.0, 0.5], [0.0, 0.5]]),
            rho_grid_kg_m3=np.array([[700.0, float("nan")], [700.0, 50.0]]),
        )
        with self.assertRaises(ValueError):
            select_representative_pr_cells(nan_thermo)

        subnormal_thermo = SimpleNamespace(
            vf_grid=np.array([[0.0, 0.5], [0.0, 0.5]]),
            rho_grid_kg_m3=np.array([[100.0, 1e-310], [100.0, 50.0]]),
        )
        with self.assertRaises(ValueError):
            select_representative_pr_cells(subnormal_thermo)

        # 3b. audit_pr_phase_boundaries rejects non-finite callback outputs fail-closed
        from generators.phase_boundary_guard import audit_pr_phase_boundaries

        nan_audit_thermo = SimpleNamespace(
            t_grid_k=np.array([400.0, 410.0]),
            p_grid_pa=np.array([5.0e5, 6.0e5]),
            ln_p_grid=np.log(np.array([5.0e5, 6.0e5])),
            vf_grid=np.array([[0.0, 0.5], [0.0, 0.5]]),
            rho_grid_kg_m3=np.array([[700.0, 50.0], [700.0, 50.0]]),
            h_span_j_mol=1.0e4,
            bounds={"t_min_k": 400.0, "t_max_k": 410.0, "p_min_pa": 5.0e5, "p_max_pa": 6.0e5},
            lookup=lambda _t, _p: {"vapor_fraction": 0.25, "density_kg_m3": float("nan"), "enthalpy_j_mol": 1.0e4},
            flash_exact=lambda _t, _p: {"vapor_fraction": 0.25, "density_kg_m3": 300.0, "enthalpy_j_mol": 1.0e4},
        )
        with self.assertRaises(ValueError):
            audit_pr_phase_boundaries(nan_audit_thermo, selected_cells=[(0, 0)])

        # 4. solve_rachford_rice_bracketed refuses to report converged=True above tol=0.0
        with self.assertRaises(ValueError):
            solve_rachford_rice_bracketed(0.95, 20.0, 0.05, tol=0.0)

    def test_guarded_wm3_campaign_adapter_and_500k_12bar_bubble_knee(self) -> None:
        # generators/wm3_plantwide_aging.py stays byte-identical to its ADR-0079 / WM-3 pin.
        wm3_path = Path(__file__).resolve().parent.parent / "generators" / "wm3_plantwide_aging.py"
        wm3_sha = hashlib.sha256(wm3_path.read_bytes()).hexdigest()
        self.assertEqual(
            wm3_sha,
            "8ea41f03f6afd119a77a7bc26d4dbdc64a8468dc0a576332484dbf67ec22beec",
        )

        pr = TabulatedPengRobinsonThermo()

        # At (500 K, 12e5 Pa), table lookup interpolates across the bubble knee (~17.9% density error).
        cell_info = lookup_pr_cell_crossing(pr, 500.0, 12.0e5)
        self.assertEqual(cell_info["cell"], [22, 15])
        self.assertTrue(cell_info["crosses_phase"])
        self.assertEqual(cell_info["phase_class"], "crosses_bubble")

        tab = pr.lookup(500.0, 12.0e5)
        ex = pr.flash_exact(500.0, 12.0e5)
        self.assertGreater(abs(tab["density_kg_m3"] - ex["density_kg_m3"]) / ex["density_kg_m3"], 0.15)

        guarded = evaluate_pr_thermo_guarded(pr, 500.0, 12.0e5, density_sensitive=True, allow_direct_flash=True)
        self.assertTrue(guarded["decision_available"])
        self.assertTrue(guarded["fallback_used"])
        self.assertEqual(guarded["status"], "DIRECT_FLASH_PHASE_CROSSING")
        self.assertAlmostEqual(guarded["properties"]["density_kg_m3"], ex["density_kg_m3"], places=12)
        self.assertAlmostEqual(guarded["properties"]["vapor_fraction"], ex["vapor_fraction"], places=12)

        no_fb = evaluate_pr_thermo_guarded(pr, 500.0, 12.0e5, density_sensitive=True, allow_direct_flash=False)
        self.assertFalse(no_fb["decision_available"])
        self.assertEqual(no_fb["status"], "DECISION_UNAVAILABLE_NO_FALLBACK")

        # Guarded WM-3 campaign routes through _GuardedPRThermoAdapter without modifying wm3_plantwide_aging.py.
        camp_12 = run_guarded_wm3_plantwide_campaign(pr_thermo=pr, cdu_flash_pressure_pa=12.0e5)
        s12 = camp_12["phase_boundary_guard_summary"]
        self.assertEqual(s12["calls_count"], 182)
        self.assertEqual(s12["straddling_count"], 0)
        self.assertEqual(s12["direct_flash_count"], 0)
        self.assertEqual(s12["statuses"], {"TABLE_LOOKUP_OK": 182})

        camp_25 = run_guarded_wm3_plantwide_campaign(pr_thermo=pr, cdu_flash_pressure_pa=25.0e5)
        s25 = camp_25["phase_boundary_guard_summary"]
        self.assertEqual(s25["calls_count"], 182)
        self.assertEqual(s25["straddling_count"], 182)
        self.assertEqual(s25["direct_flash_count"], 182)
        self.assertEqual(s25["statuses"], {"DIRECT_FLASH_PHASE_CROSSING": 182})
        # Snapshot density matches direct flash_exact rather than interpolated lookup.
        post_t_k = camp_25["post_switch_snapshot"]["t_furnace_in_c"] + 273.15
        ex_post = pr.flash_exact(post_t_k, 25.0e5)
        self.assertAlmostEqual(
            camp_25["post_switch_snapshot"]["cdu_flash_density_kg_m3"],
            ex_post["density_kg_m3"],
            places=12,
        )

        # Disabling fallback on a straddling campaign fails closed.
        with self.assertRaises(ValueError):
            run_guarded_wm3_plantwide_campaign(
                pr_thermo=pr,
                cdu_flash_pressure_pa=25.0e5,
                allow_direct_flash=False,
            )

    def test_guarded_pr_integrity_and_fail_closed_regressions(self) -> None:
        from types import SimpleNamespace

        lookup_calls = 0

        def _counting_lookup(_t: float, _p: float) -> dict[str, float]:
            nonlocal lookup_calls
            lookup_calls += 1
            return {"vapor_fraction": 0.5, "enthalpy_j_mol": 1000.0, "density_kg_m3": 200.0}

        def _ok_flash(_t: float, _p: float) -> dict[str, float]:
            return {"vapor_fraction": 0.5, "enthalpy_j_mol": 1000.0, "density_kg_m3": 210.0}

        def _make_tbl(**overrides: object) -> SimpleNamespace:
            base: dict[str, object] = {
                "t_grid_k": [360.0, 500.0, 640.0],
                "p_grid_pa": [1.0e5, 10.0e5, 25.0e5],
                "ln_p_grid": [math.log(1.0e5), math.log(10.0e5), math.log(25.0e5)],
                "vf_grid": [
                    [0.0, 0.0, 0.0],
                    [0.5, 0.5, 0.5],
                    [1.0, 1.0, 1.0],
                ],
                "bounds": {"t_min_k": 360.0, "t_max_k": 640.0, "p_min_pa": 1.0e5, "p_max_pa": 25.0e5},
                "lookup": _counting_lookup,
                "flash_exact": _ok_flash,
            }
            base.update(overrides)
            return SimpleNamespace(**base)

        valid_tbl = _make_tbl()

        # 1. Invalid ep_tol rejected upfront for both in-box and out-of-box (T, P)
        for bad_tol in (0.5, -1.0, float("nan"), True):
            for t_q in (450.0, 300.0):
                with self.subTest(bad_tol=bad_tol, t_q=t_q):
                    with self.assertRaises(ValueError):
                        lookup_pr_cell_crossing(valid_tbl, t_q, 5.0e5, ep_tol=bad_tol)  # type: ignore[arg-type]
                    with self.assertRaises(ValueError):
                        evaluate_pr_thermo_guarded(
                            valid_tbl,
                            t_q,
                            5.0e5,
                            density_sensitive=False,
                            allow_direct_flash=False,
                            ep_tol=bad_tol,  # type: ignore[arg-type]
                        )
        self.assertEqual(lookup_calls, 0)

        # 2. Corrupt / malformed grids fail closed and never call lookup
        bad_grids = [
            _make_tbl(t_grid_k=[360.0], vf_grid=[[0.0, 0.0, 0.0]]),
            _make_tbl(ln_p_grid=[math.log(1.0e5), math.log(25.0e5)]),
            _make_tbl(t_grid_k=[360.0, 640.0, 500.0]),
            _make_tbl(p_grid_pa=[1.0e5, 25.0e5, 10.0e5]),
            _make_tbl(t_grid_k=[360.0, float("nan"), 640.0]),
            _make_tbl(p_grid_pa=[1.0e5, float("nan"), 25.0e5]),
            _make_tbl(vf_grid=[[0.0, float("nan"), 0.0], [0.5, 0.5, 0.5], [1.0, 1.0, 1.0]]),
            _make_tbl(vf_grid=[[0.0, 0.0], [0.5, 0.5], [1.0, 1.0]]),
        ]
        for idx, bad_tbl in enumerate(bad_grids):
            with self.subTest(grid_idx=idx):
                with self.assertRaises(ValueError):
                    lookup_pr_cell_crossing(bad_tbl, 450.0, 5.0e5)
                with self.assertRaises(ValueError):
                    evaluate_pr_thermo_guarded(
                        bad_tbl,
                        450.0,
                        5.0e5,
                        density_sensitive=False,
                        allow_direct_flash=False,
                    )
        self.assertEqual(lookup_calls, 0)

        # 3. Bounds wider than grid span use tighter intersection and cannot bypass out-of-box guard
        wide_tbl = _make_tbl(
            bounds={"t_min_k": 300.0, "t_max_k": 700.0, "p_min_pa": 0.5e5, "p_max_pa": 30.0e5}
        )
        oob = evaluate_pr_thermo_guarded(
            wide_tbl,
            350.0,
            5.0e5,
            density_sensitive=False,
            allow_direct_flash=False,
        )
        self.assertFalse(oob["decision_available"])
        self.assertTrue(oob["extrapolated"])
        self.assertEqual(oob["status"], "DECISION_UNAVAILABLE_NO_FALLBACK")
        self.assertEqual(oob["cell_info"]["provenance_class"], "DERIVED")
        self.assertEqual(lookup_calls, 0)

        # 4. Invalid (T, P) returns REJECTED_INVALID_INPUT with DERIVED cell_info
        for bad_t, bad_p in ((float("nan"), 5.0e5), (-10.0, 5.0e5), (500.0, 0.0)):
            with self.subTest(bad_t=bad_t, bad_p=bad_p):
                rej = evaluate_pr_thermo_guarded(valid_tbl, bad_t, bad_p)
                self.assertFalse(rej["decision_available"])
                self.assertEqual(rej["status"], "REJECTED_INVALID_INPUT")
                self.assertEqual(rej["cell_info"]["provenance_class"], "DERIVED")
        self.assertEqual(lookup_calls, 0)

        # 5. Mismatched monotone ln_p_grid (e.g. ln(p_bar)) and negative t_grid_k rejected
        ln_bar_tbl = _make_tbl(ln_p_grid=[math.log(1.0), math.log(10.0), math.log(25.0)])
        neg_t_tbl = _make_tbl(t_grid_k=[-100.0, 500.0, 640.0])
        for bad_tbl in (ln_bar_tbl, neg_t_tbl):
            with self.assertRaises(ValueError):
                lookup_pr_cell_crossing(bad_tbl, 500.0, 5.0e5)
            with self.assertRaises(ValueError):
                evaluate_pr_thermo_guarded(bad_tbl, 500.0, 5.0e5)
        self.assertEqual(lookup_calls, 0)

        # 6. Narrower bounds than grid span synthesize out_of_box (not straddling) and avoid double counting
        from generators.phase_boundary_guard import _GuardedPRThermoAdapter

        narrow_tbl = _make_tbl(
            bounds={"t_min_k": 400.0, "t_max_k": 640.0, "p_min_pa": 1.0e5, "p_max_pa": 25.0e5}
        )
        narrow_res = evaluate_pr_thermo_guarded(narrow_tbl, 380.0, 5.0e5, allow_direct_flash=True)
        self.assertTrue(narrow_res["extrapolated"])
        self.assertTrue(narrow_res["cell_info"]["out_of_box"])
        self.assertFalse(narrow_res["cell_info"]["crosses_phase"])
        self.assertEqual(narrow_res["cell_info"]["phase_class"], "out_of_box")

        adapter = _GuardedPRThermoAdapter(narrow_tbl, density_sensitive=True, allow_direct_flash=True)
        adapter.lookup(380.0, 5.0e5)
        summary = adapter.summary()
        self.assertEqual(summary["extrapolated_count"], 1)
        self.assertEqual(summary["straddling_count"], 0)
        self.assertEqual(lookup_calls, 0)

        # 7. audit_pr_phase_boundaries rejects negative/zero/infinite h_span_j_mol and
        #    select_representative_pr_cells rejects mismatched rho_grid shape or degenerate (1, 3) grid
        import numpy as np

        for bad_h_span in (-1.0, float("inf"), 0.0):
            with self.subTest(bad_h_span=bad_h_span):
                bad_audit_tbl = _make_tbl(h_span_j_mol=bad_h_span)
                with self.assertRaises(ValueError):
                    audit_pr_phase_boundaries(bad_audit_tbl, [(0, 0)])

        bad_rho_tbl = SimpleNamespace(
            vf_grid=np.array([[0.0, 0.5], [0.0, 0.5]]),
            rho_grid_kg_m3=np.array([[700.0, 50.0, 10.0], [700.0, 50.0, 10.0]]),
        )
        with self.assertRaises(ValueError):
            select_representative_pr_cells(bad_rho_tbl)

        degen_tbl = SimpleNamespace(
            vf_grid=[[0.0, 0.5, 1.0]],
            rho_grid_kg_m3=[[700.0, 200.0, 50.0]],
        )
        with self.assertRaises(ValueError):
            select_representative_pr_cells(degen_tbl)

        # 8. List-backed table works in audit_pr_phase_boundaries; bool corner & bad callback outputs fail closed
        ok_list_tbl = _make_tbl(h_span_j_mol=1000.0)
        ok_list_audit = audit_pr_phase_boundaries(ok_list_tbl, [(0, 0)])
        self.assertEqual(ok_list_audit["summary"]["cells_audited"], 1)

        bool_corner_tbl = _make_tbl(
            h_span_j_mol=1000.0,
            vf_grid=[[False, 0.0, 0.0], [0.5, 0.5, 0.5], [1.0, 1.0, 1.0]],
        )
        with self.assertRaises(ValueError):
            audit_pr_phase_boundaries(bool_corner_tbl, [(0, 0)])

        for bad_cb_out in (
            {"vapor_fraction": 0.5, "enthalpy_j_mol": 1000.0, "density_kg_m3": -100.0},
            {"vapor_fraction": 1.5, "enthalpy_j_mol": 1000.0, "density_kg_m3": 200.0},
        ):
            with self.subTest(bad_cb_out=bad_cb_out):
                bad_cb_tbl = _make_tbl(h_span_j_mol=1000.0, lookup=lambda _t, _p, _o=bad_cb_out: _o)
                with self.assertRaises(ValueError):
                    audit_pr_phase_boundaries(bad_cb_tbl, [(0, 0)])

        # 9. Narrow-bounds cell rejected in audit_pr_phase_boundaries; wider-bounds adapter returns effective box
        narrow_audit_tbl = _make_tbl(
            h_span_j_mol=1000.0,
            bounds={"t_min_k": 400.0, "t_max_k": 640.0, "p_min_pa": 1.0e5, "p_max_pa": 25.0e5},
        )
        with self.assertRaises(ValueError):
            audit_pr_phase_boundaries(narrow_audit_tbl, [(0, 0)])

        wide_adapter = _GuardedPRThermoAdapter(wide_tbl, density_sensitive=True, allow_direct_flash=True)
        self.assertEqual(
            wide_adapter.bounds,
            {"t_min_k": 360.0, "t_max_k": 640.0, "p_min_pa": 1.0e5, "p_max_pa": 25.0e5},
        )

        # 10. lookup_pr_cell_crossing enforces intersected effective bounds & rejects malformed bounds
        narrow_lookup = lookup_pr_cell_crossing(narrow_audit_tbl, 380.0, 5.0e5)
        self.assertTrue(narrow_lookup["out_of_box"])
        self.assertIsNone(narrow_lookup["cell"])
        self.assertFalse(narrow_lookup["crosses_phase"])
        bad_bounds_tbl = _make_tbl(
            bounds={"t_min_k": 640.0, "t_max_k": 360.0, "p_min_pa": 1.0e5, "p_max_pa": 25.0e5}
        )
        with self.assertRaises(ValueError):
            lookup_pr_cell_crossing(bad_bounds_tbl, 500.0, 5.0e5)

        # select_representative_pr_cells skips cells outside narrower effective bounds
        narrow_sel_tbl = _make_tbl(
            rho_grid_kg_m3=[[700.0, 700.0, 700.0], [200.0, 200.0, 200.0], [50.0, 50.0, 50.0]],
            bounds={"t_min_k": 500.0, "t_max_k": 640.0, "p_min_pa": 1.0e5, "p_max_pa": 25.0e5},
        )
        sel_narrow = select_representative_pr_cells(narrow_sel_tbl)
        self.assertTrue(sel_narrow)
        for coord in sel_narrow.values():
            self.assertGreaterEqual(coord[0], 1)

        # 11. Non-2D / non-list vf_grid values rejected by _validate_pr_grid
        for bad_vf in (["01", "10", "11"], {"01": 0, "10": 1, "11": 2}, None, [0.0, 0.5]):
            with self.subTest(bad_vf=bad_vf):
                with self.assertRaises(ValueError):
                    lookup_pr_cell_crossing(_make_tbl(vf_grid=bad_vf), 500.0, 5.0e5)

        # 12. bool and float cell indices rejected in audit_pr_phase_boundaries
        for bad_cell in ((False, False), (0.0, 0.0)):
            with self.subTest(bad_cell=bad_cell):
                with self.assertRaises(ValueError):
                    audit_pr_phase_boundaries(ok_list_tbl, [bad_cell])  # type: ignore[list-item]

        # 13. Non-mapping callback output, h_err overflow, and bad adapter.flash_exact fail closed
        none_res = evaluate_guarded_thermo(
            500.0,
            5.0e5,
            lookup_fn=lambda _t, _p: None,  # type: ignore[return-value]
            direct_flash_fn=lambda _t, _p: None,  # type: ignore[return-value]
        )
        self.assertFalse(none_res["decision_available"])
        self.assertEqual(none_res["status"], "REJECTED_INVALID_CALLBACK_OUTPUT")

        none_fb = evaluate_guarded_thermo(
            500.0,
            5.0e5,
            lookup_fn=_counting_lookup,
            direct_flash_fn=lambda _t, _p: None,  # type: ignore[return-value]
            crosses_phase=True,
        )
        self.assertFalse(none_fb["decision_available"])
        self.assertEqual(none_fb["status"], "REJECTED_INVALID_CALLBACK_OUTPUT")

        ovf_tbl = _make_tbl(
            h_span_j_mol=1.0,
            lookup=lambda _t, _p: {"vapor_fraction": 0.5, "enthalpy_j_mol": 1e308, "density_kg_m3": 200.0},
            flash_exact=lambda _t, _p: {"vapor_fraction": 0.5, "enthalpy_j_mol": -1e308, "density_kg_m3": 200.0},
        )
        with self.assertRaises(ValueError):
            audit_pr_phase_boundaries(ovf_tbl, [(0, 0)])

        bad_flash_adapter = _GuardedPRThermoAdapter(
            _make_tbl(flash_exact=lambda _t, _p: None),
            density_sensitive=True,
            allow_direct_flash=True,
        )
        with self.assertRaises(ValueError):
            bad_flash_adapter.flash_exact(500.0, 5.0e5)
        with self.assertRaises(ValueError):
            bad_flash_adapter.flash_exact(-10.0, 5.0e5)

        # 14. Overflow-safe median/p95 at 1e308, clamped p_mid under shifted ln_p_grid, and bad bounds mapping
        big_rho_tbl = _make_tbl(
            h_span_j_mol=1000.0,
            lookup=lambda _t, _p: {"vapor_fraction": 0.5, "enthalpy_j_mol": 1000.0, "density_kg_m3": 1.0e308},
            flash_exact=lambda _t, _p: {"vapor_fraction": 0.5, "enthalpy_j_mol": 1000.0, "density_kg_m3": 1.0},
        )
        big_audit = audit_pr_phase_boundaries(big_rho_tbl, [(0, 0), (0, 1)])
        self.assertTrue(math.isfinite(big_audit["summary"]["median_density_rel_error"]))
        self.assertTrue(math.isfinite(big_audit["summary"]["p95_density_rel_error"]))

        # 14b. Shifted ln_p_grid (5x cell-width shift) is rejected; tiny shift across boundary cannot bypass guard
        p0_s = 1.0e5
        p1_s = 1.0e5 * (1.0 + 1e-10)
        shifted_ln_p = [math.log(p0_s) + 5e-10, math.log(p1_s) + 5e-10, math.log(2.0e5)]
        vf_straddle = [[0.0, 0.5, 0.5], [0.0, 1.0, 1.0], [0.0, 1.0, 1.0]]

        def _make_lnp_interp(t_ax: list[float], lnp_ax: list[float], vf_mat: list[list[float]]):
            import bisect as _b

            def _interp(t_q: float, p_q: float) -> dict[str, float]:
                lp = math.log(p_q)
                if not (t_ax[0] <= t_q <= t_ax[-1] and lnp_ax[0] <= lp <= lnp_ax[-1]):
                    raise ValueError(f"Interpolator OOB: T={t_q}, lnP={lp}")
                ii = max(0, min(_b.bisect_right(t_ax, t_q) - 1, len(t_ax) - 2))
                jj = max(0, min(_b.bisect_right(lnp_ax, lp) - 1, len(lnp_ax) - 2))
                ft = (t_q - t_ax[ii]) / (t_ax[ii + 1] - t_ax[ii])
                fp = (lp - lnp_ax[jj]) / (lnp_ax[jj + 1] - lnp_ax[jj])
                v = (
                    (1 - ft) * (1 - fp) * vf_mat[ii][jj]
                    + (1 - ft) * fp * vf_mat[ii][jj + 1]
                    + ft * (1 - fp) * vf_mat[ii + 1][jj]
                    + ft * fp * vf_mat[ii + 1][jj + 1]
                )
                return {"vapor_fraction": v, "enthalpy_j_mol": 1000.0, "density_kg_m3": 200.0}

            return _interp

        t_ax_s = [360.0, 500.0, 640.0]
        shifted_ln_tbl = _make_tbl(
            t_grid_k=t_ax_s,
            p_grid_pa=[p0_s, p1_s, 2.0e5],
            ln_p_grid=shifted_ln_p,
            vf_grid=vf_straddle,
            h_span_j_mol=1000.0,
            lookup=_make_lnp_interp(t_ax_s, shifted_ln_p, vf_straddle),
        )
        with self.assertRaises(ValueError):
            lookup_pr_cell_crossing(shifted_ln_tbl, 500.0, p1_s * (1.0 + 2e-10))
        with self.assertRaises(ValueError):
            evaluate_pr_thermo_guarded(shifted_ln_tbl, 500.0, p1_s * (1.0 + 2e-10), allow_direct_flash=False)
        with self.assertRaises(ValueError):
            audit_pr_phase_boundaries(shifted_ln_tbl, [(0, 0)])

        # Tightened IEEE-754 drift bound rejects 2e-12, 2-cell (3e-14 / +6e-14), and 4-cell (2e-14 / +8e-14) drifts
        p0_t = 1.0e5
        p1_t = 1.0e5 * (1.0 + 1e-11)
        tiny_ln_p = [math.log(p0_t) + 2e-12, math.log(p1_t) + 2e-12, math.log(2.0e5)]
        tiny_tbl = _make_tbl(
            t_grid_k=t_ax_s,
            p_grid_pa=[p0_t, p1_t, 2.0e5],
            ln_p_grid=tiny_ln_p,
            vf_grid=vf_straddle,
            h_span_j_mol=1000.0,
            lookup=_make_lnp_interp(t_ax_s, tiny_ln_p, vf_straddle),
        )
        with self.assertRaises(ValueError):
            lookup_pr_cell_crossing(tiny_tbl, 500.0, p1_t * (1.0 + 1e-12))

        p_2cell = [1.0e5, 1.0e5 * math.exp(3e-14), 2.0e5]
        tbl_2cell = _make_tbl(
            t_grid_k=t_ax_s,
            p_grid_pa=p_2cell,
            ln_p_grid=[math.log(p_2cell[0]) + 6e-14, math.log(p_2cell[1]) + 6e-14, math.log(p_2cell[2])],
            vf_grid=vf_straddle,
        )
        with self.assertRaises(ValueError):
            lookup_pr_cell_crossing(tbl_2cell, 500.0, p_2cell[1])

        p_4cell = [1.0e5, 1.0e5 * math.exp(2e-14), 2.0e5]
        tbl_4cell = _make_tbl(
            t_grid_k=t_ax_s,
            p_grid_pa=p_4cell,
            ln_p_grid=[math.log(p_4cell[0]) + 8e-14, math.log(p_4cell[1]) + 8e-14, math.log(p_4cell[2])],
            vf_grid=vf_straddle,
        )
        with self.assertRaises(ValueError):
            lookup_pr_cell_crossing(tbl_4cell, 500.0, p_4cell[1])

        # Genuine 1-ULP shifted ln_p_grid exercises effective-bounds tightening, audit rejection, and cell union
        p0_u = 1.0e5
        p1_u = 1.0e5 * (1.0 + 1e-11)
        ulp_ln_p = [
            math.nextafter(math.log(p0_u), math.inf),
            math.nextafter(math.log(p1_u), math.inf),
            math.log(2.0e5),
        ]
        ulp_tbl = _make_tbl(
            t_grid_k=t_ax_s,
            p_grid_pa=[p0_u, p1_u, 2.0e5],
            ln_p_grid=ulp_ln_p,
            vf_grid=vf_straddle,
            h_span_j_mol=1000.0,
            lookup=_make_lnp_interp(t_ax_s, ulp_ln_p, vf_straddle),
        )
        ulp_oob = lookup_pr_cell_crossing(ulp_tbl, 500.0, p0_u)
        self.assertTrue(ulp_oob["out_of_box"])
        ulp_fb = evaluate_pr_thermo_guarded(ulp_tbl, 500.0, p0_u, allow_direct_flash=True)
        self.assertEqual(ulp_fb["status"], "DIRECT_FLASH_OUT_OF_BOX")
        ulp_nofb = evaluate_pr_thermo_guarded(ulp_tbl, 500.0, p0_u, allow_direct_flash=False)
        self.assertEqual(ulp_nofb["status"], "DECISION_UNAVAILABLE_NO_FALLBACK")

        ulp_adapter = _GuardedPRThermoAdapter(ulp_tbl, density_sensitive=True, allow_direct_flash=True)
        p_min_eff = ulp_adapter.bounds["p_min_pa"]
        self.assertGreater(p_min_eff, p0_u)
        ulp_adapter.lookup(500.0, p_min_eff)

        for cell_idx in ((0, 0), (1, 1)):
            with self.subTest(ulp_audit_cell=cell_idx):
                with self.assertRaises(ValueError):
                    audit_pr_phase_boundaries(ulp_tbl, [cell_idx])

        # select_representative_pr_cells skips columns whose nodes shifted inward by 1 ULP
        ulp_tbl.rho_grid_kg_m3 = [[700.0, 200.0, 50.0], [700.0, 200.0, 50.0], [700.0, 200.0, 50.0]]
        ulp_sel = select_representative_pr_cells(ulp_tbl)
        self.assertEqual(ulp_sel, {})

        # Non-straddling (pure liquid) table with ln_p_grid[0] shifted UP 1 ULP and ln_p_grid[-1] DOWN 1 ULP
        pure_liq_vf = [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
        pure_p = [1.0e5, 5.0e5, 2.0e6]
        pure_ln_p = [
            math.nextafter(math.log(pure_p[0]), math.inf),
            math.log(pure_p[1]),
            math.nextafter(math.log(pure_p[2]), -math.inf),
        ]
        pure_calls = 0
        raw_pure_interp = _make_lnp_interp(t_ax_s, pure_ln_p, pure_liq_vf)

        def _counting_pure_interp(t_q: float, p_q: float) -> dict[str, float]:
            nonlocal pure_calls
            pure_calls += 1
            return raw_pure_interp(t_q, p_q)

        pure_tbl = _make_tbl(
            t_grid_k=t_ax_s,
            p_grid_pa=pure_p,
            ln_p_grid=pure_ln_p,
            vf_grid=pure_liq_vf,
            bounds={"t_min_k": 360.0, "t_max_k": 640.0, "p_min_pa": pure_p[0], "p_max_pa": pure_p[-1]},
            h_span_j_mol=1000.0,
            lookup=_counting_pure_interp,
        )
        pure_adapter = _GuardedPRThermoAdapter(pure_tbl, density_sensitive=True, allow_direct_flash=True)
        pure_bounds = pure_adapter.bounds
        self.assertGreater(pure_bounds["p_min_pa"], pure_p[0])
        self.assertLess(pure_bounds["p_max_pa"], pure_p[-1])
        pure_adapter.lookup(500.0, pure_bounds["p_min_pa"])
        pure_adapter.lookup(500.0, pure_bounds["p_max_pa"])
        self.assertEqual(pure_calls, 2)
        self.assertEqual(pure_adapter.summary()["statuses"], {"TABLE_LOOKUP_OK": 2})
        self.assertTrue(lookup_pr_cell_crossing(pure_tbl, 500.0, pure_p[0])["out_of_box"])
        self.assertTrue(lookup_pr_cell_crossing(pure_tbl, 500.0, pure_p[-1])["out_of_box"])

        # 1-ULP interior crossing point: p_val > p1_u (col 1 pure vapor), math.log(p_val) < ulp_ln_p[1] (col 0 straddling)
        p_edge = math.nextafter(p1_u, math.inf)
        self.assertLess(math.log(p_edge), ulp_ln_p[1])
        ulp_cls = lookup_pr_cell_crossing(ulp_tbl, 500.0, p_edge)
        self.assertTrue(ulp_cls["crosses_phase"], ulp_cls)
        ulp_grd = evaluate_pr_thermo_guarded(ulp_tbl, 500.0, p_edge, allow_direct_flash=False)
        self.assertFalse(ulp_grd["decision_available"])
        self.assertEqual(ulp_grd["status"], "DECISION_UNAVAILABLE_NO_FALLBACK")

        for bad_bounds in (None, [], {"t_min_k": 360.0, "t_max_k": 640.0}):
            with self.subTest(bad_bounds=bad_bounds):
                with self.assertRaises(ValueError):
                    lookup_pr_cell_crossing(_make_tbl(bounds=bad_bounds), 500.0, 5.0e5)

        partial_mock = SimpleNamespace(
            t_grid_k=[360.0, 500.0, 640.0],
            p_grid_pa=[1.0e5, 10.0e5, 25.0e5],
            vf_grid=[[0.0, 0.0, 0.0], [0.5, 0.5, 0.5], [1.0, 1.0, 1.0]],
            rho_grid_kg_m3=[[700.0, 700.0, 700.0], [200.0, 200.0, 200.0], [50.0, 50.0, 50.0]],
            bounds={"t_min_k": 500.0, "t_max_k": 640.0, "p_min_pa": 1.0e5, "p_max_pa": 25.0e5},
        )
        sel_partial = select_representative_pr_cells(partial_mock)
        self.assertTrue(sel_partial)
        self.assertTrue(all(coord[0] >= 1 for coord in sel_partial.values()), sel_partial)
        partial_bad = SimpleNamespace(**{**partial_mock.__dict__, "bounds": None})
        with self.assertRaises(ValueError):
            select_representative_pr_cells(partial_bad)

        # 15. Incomplete metadata combinations and None/non-iterable axes raise ValueError (not TypeError)
        base_vf = [[0.0, 0.0, 0.0], [0.5, 0.5, 0.5], [1.0, 1.0, 1.0]]
        base_rho = [[700.0, 700.0, 700.0], [200.0, 200.0, 200.0], [50.0, 50.0, 50.0]]
        for label, incomplete in (
            ("bounds_only", SimpleNamespace(vf_grid=base_vf, rho_grid_kg_m3=base_rho, bounds=partial_mock.bounds)),
            ("axes_no_bounds", SimpleNamespace(vf_grid=base_vf, rho_grid_kg_m3=base_rho, t_grid_k=partial_mock.t_grid_k, p_grid_pa=partial_mock.p_grid_pa)),
            ("ln_p_only", SimpleNamespace(vf_grid=base_vf, rho_grid_kg_m3=base_rho, ln_p_grid=[math.log(1e5), math.log(10e5), math.log(25e5)])),
        ):
            with self.subTest(incomplete=label):
                with self.assertRaises(ValueError):
                    select_representative_pr_cells(incomplete)

        for bad_axis in (None, 123, "abc", {"a": 1.0}):
            for axis_name in ("t_grid_k", "p_grid_pa", "ln_p_grid"):
                with self.subTest(axis_name=axis_name, bad_axis=bad_axis):
                    bad_ax_tbl = _make_tbl(**{axis_name: bad_axis})
                    with self.assertRaises(ValueError):
                        lookup_pr_cell_crossing(bad_ax_tbl, 500.0, 5.0e5)
                    with self.assertRaises(ValueError):
                        evaluate_pr_thermo_guarded(bad_ax_tbl, 500.0, 5.0e5)
                    bad_ax_tbl.rho_grid_kg_m3 = base_rho
                    with self.assertRaises(ValueError):
                        select_representative_pr_cells(bad_ax_tbl)


if __name__ == "__main__":
    unittest.main()
