#!/usr/bin/env python3
"""Tests for WM-3 Tier 3 Plantwide Slow Transients, Aging, PR Thermo, PO-19, and Hold-Out Crude Switch."""
from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from evaluations.wm3_acceptance_checks import verify_wm3_holdout_crude_element_balance
from evaluations.wm3_validation import (
    DEFAULT_EVIDENCE_PATH,
    GENERATOR_PATH,
    REPO_ROOT,
    run_wm3_plantwide_validation,
)
from generators.wm3_plantwide_aging import (
    EQUINOR_BAKKEN,
    EQUINOR_MARS,
    SOUTHERN_GREEN_CANYON,
    CrudeElementalAssay,
    EbertPanchalPreheatTrain,
    FCCEcatDeactivationModel,
    HydroprocessingWABTAgingModel,
    HydroprocessingWABTConfig,
    PO19SafetyViolation,
    PO19TankCertAndCrudeSwitchSM,
    TabulatedPengRobinsonThermo,
    blend_assays_by_mass,
    simulate_level_c_holdout_crude_switch_transient,
    simulate_wm3_plantwide_campaign,
)


class TestWM3PlantwideAging(unittest.TestCase):
    def test_ebert_panchal_annual_band_cleaning_and_shear_physics(self) -> None:
        train = EbertPanchalPreheatTrain()
        t0 = train.furnace_inlet_temp_c()
        for _ in range(365):
            step = train.step_days(1.0)
        self.assertGreaterEqual(step["t_furnace_drop_c"], 8.0)
        self.assertLessEqual(step["t_furnace_drop_c"], 11.0)
        self.assertGreater(train.state.cumulative_fuel_penalty_mwh, 0.0)

        cleaned = train.clean_exchanger(recovery_fraction=1.0)
        self.assertAlmostEqual(cleaned["t_furnace_in_c"], t0, places=9)
        self.assertEqual(train.state.rf_m2_k_w, 0.0)

        low = EbertPanchalPreheatTrain()
        high = EbertPanchalPreheatTrain()
        for _ in range(180):
            r_lo = low.step_days(1.0, tau_w_pa=8.0)
            r_hi = high.step_days(1.0, tau_w_pa=35.0)
        self.assertGreater(r_lo["t_furnace_drop_c"], r_hi["t_furnace_drop_c"])

        with self.assertRaises(ValueError):
            train.step_days(0.0)
        with self.assertRaises(ValueError):
            train.clean_exchanger(recovery_fraction=0.0)

    def test_hydroprocessing_wabt_aging_eor_and_regeneration(self) -> None:
        hcu = HydroprocessingWABTAgingModel(
            HydroprocessingWABTConfig(
                unit_id="4B",
                sor_wabt_c=372.0,
                eor_wabt_c=415.0,
                base_aging_c_per_1000h=2.40,
            )
        )
        res = hcu.step_hours(1000.0, feed_sulfur_wt_pct=1.50)
        delta = res["wabt_c"] - 372.0
        self.assertGreaterEqual(delta, 1.0)
        self.assertLessEqual(delta, 5.0)
        self.assertGreater(
            hcu.effective_rate_c_per_1000h(feed_sulfur_wt_pct=2.45),
            hcu.effective_rate_c_per_1000h(feed_sulfur_wt_pct=0.12),
        )
        eor = hcu.step_hours(50_000.0, feed_sulfur_wt_pct=2.45)
        self.assertTrue(eor["eor_reached"])
        self.assertAlmostEqual(eor["wabt_c"], 415.0, places=9)

        reg = hcu.regenerate_catalyst()
        self.assertAlmostEqual(reg["wabt_c"], 372.0, places=9)
        self.assertFalse(hcu.state.eor_reached)

        with self.assertRaises(ValueError):
            HydroprocessingWABTAgingModel(
                HydroprocessingWABTConfig(
                    unit_id="BAD", sor_wabt_c=372.0, eor_wabt_c=415.0, base_aging_c_per_1000h=6.5
                )
            )

    def test_fcc_ecat_metals_deactivation_and_makeup_recovery(self) -> None:
        low_m = FCCEcatDeactivationModel()
        high_m = FCCEcatDeactivationModel()
        for _ in range(90):
            r_lo = low_m.step_days(1.0, feed_t_per_day=3200.0, feed_ni_ppmw=0.775, feed_v_ppmw=2.20, makeup_t_per_day=2.4)
            r_hi = high_m.step_days(1.0, feed_t_per_day=3200.0, feed_ni_ppmw=0.775, feed_v_ppmw=2.20, makeup_t_per_day=4.5)
        self.assertGreater(r_lo["ni_ppmw"], r_hi["ni_ppmw"])
        self.assertGreater(r_lo["v_ppmw"], r_hi["v_ppmw"])
        self.assertGreater(r_hi["activity"], r_lo["activity"])
        self.assertGreater(r_lo["h2_coke_selectivity_factor"], r_hi["h2_coke_selectivity_factor"])

    def test_tabulated_peng_robinson_accuracy_monotonicity_and_fail_closed_box(self) -> None:
        pr = TabulatedPengRobinsonThermo()
        # Check vapor fraction monotonicity with T at 5 bar
        vfs = [pr.lookup(t_k, 5.0e5)["vapor_fraction"] for t_k in (370.0, 430.0, 490.0, 550.0, 620.0)]
        self.assertEqual(vfs, sorted(vfs))
        self.assertLess(vfs[0], 0.1)
        self.assertGreater(vfs[-1], 0.9)

        # Off-grid interior check against live FlashVL
        tab = pr.lookup(515.0, 6.5e5)
        ex = pr.flash_exact(515.0, 6.5e5)
        self.assertLess(abs(tab["vapor_fraction"] - ex["vapor_fraction"]), 0.035)
        self.assertLess(abs(tab["enthalpy_j_mol"] - ex["enthalpy_j_mol"]) / pr.h_span_j_mol, 0.01)

        # Out-of-box queries fail closed
        with self.assertRaises(ValueError):
            pr.lookup(350.0, 5.0e5)
        with self.assertRaises(ValueError):
            pr.lookup(480.0, 30.0e5)

    def test_po19_state_machine_mirrors_quint_and_rejects_all_mutants(self) -> None:
        # Confirm Quint spec constants match Python mirror
        qnt = (REPO_ROOT / "verification" / "quint" / "po19_tank_cert_and_crude_switch.qnt").read_text(encoding="utf-8")
        self.assertIn(f"pure val MAX_SWITCH_STEPS: int = {PO19TankCertAndCrudeSwitchSM.MAX_SWITCH_STEPS}", qnt)

        sm = PO19TankCertAndCrudeSwitchSM(initial_feeder=1)
        # Cannot switch to uncertified receiving Tank 2
        snap = asdict(sm.state)
        with self.assertRaises(PO19SafetyViolation):
            sm.line_up_switch(from_tank=1, to_tank=2)
        self.assertEqual(asdict(sm.state), snap)

        # Certify Tank 2 through full PO-07 lifecycle
        sm.finish_receive(2)
        sm.take_sample(2)
        sm.assay_result(2, pass_spec=False)
        self.assertEqual(sm.state.t2_state, "QUALITY_HOLD")
        with self.assertRaises(PO19SafetyViolation):
            sm.toggle_dispatch(2, open_req=True)

        sm.assay_result(2, pass_spec=True)
        sm.line_up_switch(from_tank=1, to_tank=2)

        # Close-before-open mutant rejected with zero mutation
        snap = asdict(sm.state)
        with self.assertRaises(PO19SafetyViolation):
            sm.complete_switch()
        self.assertEqual(asdict(sm.state), snap)

        # Double-switch mutant rejected with zero mutation
        with self.assertRaises(PO19SafetyViolation):
            sm.line_up_switch(from_tank=1, to_tank=2)
        self.assertEqual(asdict(sm.state), snap)

        # Make-before-break overlap -> complete
        sm.open_incoming_overlap()
        self.assertTrue(sm.state.t1_valve_open and sm.state.t2_valve_open)
        sm.complete_switch()
        self.assertEqual(sm.state.switch_state, "COMPLETE")
        self.assertTrue(sm.state.t2_valve_open and not sm.state.t1_valve_open)
        self.assertTrue(all(sm.check_invariants().values()))

        # Safe abort from LINED_UP restores outgoing Tank 2
        sm.line_up_switch(from_tank=2, to_tank=1)
        sm.abort_switch()
        self.assertEqual(sm.state.switch_state, "ABORTED")
        self.assertTrue(sm.state.t2_valve_open and not sm.state.t1_valve_open)

    def test_holdout_crude_assays_campaign_and_level_c_chsno_closure(self) -> None:
        blend = blend_assays_by_mass([(EQUINOR_MARS, 0.5), (EQUINOR_BAKKEN, 0.5)])
        self.assertAlmostEqual(sum(blend.element_vector[sp] for sp in ("C", "H", "S", "N", "O")), 1.0, places=12)
        with self.assertRaises(ValueError):
            CrudeElementalAssay(
                assay_id="BAD",
                name="Bad Sum",
                api_gravity=30.0,
                c_wt_frac=0.85,
                h_wt_frac=0.10,
                s_wt_frac=0.01,
                n_wt_frac=0.01,
                o_wt_frac=0.01,
                ccr_wt_pct=1.0,
                ni_ppmw=1.0,
                v_ppmw=1.0,
                vgo_wt_frac=0.3,
                resid_wt_frac=0.2,
                fouling_multiplier=1.0,
            )

        camp = simulate_wm3_plantwide_campaign()
        bal = verify_wm3_holdout_crude_element_balance(camp["window_records"])
        self.assertTrue(bal["passed"], bal)
        self.assertEqual(bal["windows_checked"], 4)
        self.assertGreater(camp["post_clean_t_furnace_c"], camp["pre_clean_t_furnace_c"])
        self.assertGreater(camp["post_switch_snapshot"]["fcc_v_ppmw"], camp["pre_switch_snapshot"]["fcc_v_ppmw"])
        self.assertLess(camp["post_switch_snapshot"]["fcc_activity"], camp["pre_switch_snapshot"]["fcc_activity"])

        lc = simulate_level_c_holdout_crude_switch_transient()
        bal_lc = verify_wm3_holdout_crude_element_balance([lc["window_record"]])
        self.assertTrue(bal_lc["passed"], bal_lc)
        self.assertTrue(lc["sulfur_monotone_non_decreasing"])
        self.assertTrue(lc["api_monotone_non_increasing"])
        self.assertAlmostEqual(lc["final_sulfur_wt_pct"], SOUTHERN_GREEN_CANYON.s_wt_frac * 100.0, delta=0.02)

    def test_committed_wm3_validation_evidence_digest_and_reproducible_parity(self) -> None:
        committed = json.loads(DEFAULT_EVIDENCE_PATH.read_text(encoding="utf-8"))

        # Verify canonical digest
        copy = {k: v for k, v in committed.items() if k != "evidence_digest_sha256"}
        canonical = json.dumps(copy, sort_keys=True, separators=(",", ":")).encode("utf-8")
        self.assertEqual(committed["evidence_digest_sha256"], hashlib.sha256(canonical).hexdigest())

        # Verify cryptographic SHA-256 pins to generator and validator code
        self.assertEqual(committed["generator_sha256"], hashlib.sha256(GENERATOR_PATH.read_bytes()).hexdigest())
        val_path = REPO_ROOT / committed["validator_path"]
        self.assertEqual(committed["validator_sha256"], hashlib.sha256(val_path.read_bytes()).hexdigest())

        # Verify honest gate status (WM-3 NOT promoted until formal human E7 panel runs)
        self.assertEqual(committed["provenance_class"], "DERIVED")
        self.assertTrue(committed["wm3_model_mechanistic_gates_passed"])
        self.assertFalse(committed["formal_e7_blind_panel_executed"])
        self.assertFalse(committed["wm3_promoted"])
        self.assertEqual(committed["wm3_gate_status"], "MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL")
        self.assertFalse(committed["po20_exit_report"]["surrogate_shipped"])
        self.assertEqual(committed["po20_exit_report"]["po20_register_status"], "planned")

        # Live reproduction passes all gates, matches committed values within cross-platform tolerance,
        # and is bit-identical across repeated runs on the same platform (PPC-REVIEW-004 A8).
        with tempfile.TemporaryDirectory(prefix="ppc-wm3-repro-") as td:
            repro1 = run_wm3_plantwide_validation(Path(td) / "repro1.json")
            repro2 = run_wm3_plantwide_validation(Path(td) / "repro2.json")
        self.assertEqual(repro1["evidence_digest_sha256"], repro2["evidence_digest_sha256"])
        self.assertTrue(repro1["wm3_model_mechanistic_gates_passed"])
        self.assertEqual(repro1["wm3_gate_status"], committed["wm3_gate_status"])
        self.assertAlmostEqual(
            repro1["ebert_panchal_preheat_fouling"]["annual_drop_c_per_yr"],
            committed["ebert_panchal_preheat_fouling"]["annual_drop_c_per_yr"],
            delta=1e-4,
        )
        self.assertAlmostEqual(
            repro1["hydroprocessing_wabt_aging"]["hcu_4b_delta_c_per_1000h"],
            committed["hydroprocessing_wabt_aging"]["hcu_4b_delta_c_per_1000h"],
            delta=1e-4,
        )
        self.assertAlmostEqual(
            repro1["tabulated_peng_robinson_thermo"]["max_vf_abs_error"],
            committed["tabulated_peng_robinson_thermo"]["max_vf_abs_error"],
            delta=1e-4,
        )
        self.assertAlmostEqual(
            repro1["tabulated_peng_robinson_thermo"]["max_enthalpy_span_error"],
            committed["tabulated_peng_robinson_thermo"]["max_enthalpy_span_error"],
            delta=1e-4,
        )
        self.assertTrue(repro1["holdout_180d_plantwide_campaign"]["chsno_balance_check"]["passed"])
        self.assertTrue(repro1["level_c_holdout_sgc_crude_switch"]["chsno_balance_check"]["passed"])


if __name__ == "__main__":
    unittest.main()
