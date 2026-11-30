#!/usr/bin/env python3
"""Tests for WM-3 Tier 3 Plantwide Slow Transients, Aging, PR Thermo, PO-19, and Hold-Out Crude Switch."""
from __future__ import annotations

from collections import deque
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
import generators.wm3_plantwide_aging as wm3_mod
from generators.wm3_plantwide_aging import (
    EQUINOR_BAKKEN_OBSERVED,
    EQUINOR_MARS_OBSERVED,
    EQUINOR_SGC_OBSERVED,
    CrudeElementalAssay,
    EbertPanchalPreheatTrain,
    FCCEcatDeactivationModel,
    HydroprocessingWABTAgingModel,
    HydroprocessingWABTConfig,
    PO19SafetyViolation,
    PO19State,
    PO19TankCertAndCrudeSwitchSM,
    TabulatedPengRobinsonThermo,
    blend_assays_by_mass,
    compute_cdu_independent_product_streams,
    compute_fcc_independent_product_streams,
    compute_hcu_independent_product_streams,
    simulate_holdout_sgc_crude_switch_transient,
    simulate_wm3_plantwide_campaign,
)


def _po19_state_key(st: PO19State) -> tuple:
    return (
        st.t1_state,
        st.t1_certified,
        st.t1_receiving,
        st.t1_valve_open,
        st.t1_dispatch_open,
        st.t2_state,
        st.t2_certified,
        st.t2_receiving,
        st.t2_valve_open,
        st.t2_dispatch_open,
        st.cdu_running,
        st.switch_state,
        st.switch_from,
        st.switch_to,
        st.active_switches,
        st.switch_age,
    )


def _po19_all_actions(sm: PO19TankCertAndCrudeSwitchSM):
    return (
        lambda: sm.start_receive(1),
        lambda: sm.finish_receive(1),
        lambda: sm.take_sample(1),
        lambda: sm.assay_result(1, pass_spec=True),
        lambda: sm.assay_result(1, pass_spec=False),
        lambda: sm.start_receive(2),
        lambda: sm.finish_receive(2),
        lambda: sm.take_sample(2),
        lambda: sm.assay_result(2, pass_spec=True),
        lambda: sm.assay_result(2, pass_spec=False),
        lambda: sm.toggle_dispatch(1, open_req=True),
        lambda: sm.toggle_dispatch(1, open_req=False),
        lambda: sm.toggle_dispatch(2, open_req=True),
        lambda: sm.toggle_dispatch(2, open_req=False),
        lambda: sm.line_up_switch(from_tank=1, to_tank=2),
        lambda: sm.line_up_switch(from_tank=2, to_tank=1),
        lambda: sm.switch_equalize_hold(),
        lambda: sm.open_incoming_overlap(),
        lambda: sm.complete_switch(),
        lambda: sm.abort_switch(),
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

    def test_hydroprocessing_wabt_aging_bounded_rates_eor_and_regeneration(self) -> None:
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
        # Effective rate stays clamped inside [1.0, 5.0] across extreme valid inputs
        for s_wt in (0.0, 0.12, 2.45, 8.0):
            for lhsv in (0.25, 1.0, 2.5):
                r = hcu.effective_rate_c_per_1000h(feed_sulfur_wt_pct=s_wt, lhsv_ratio=lhsv)
                self.assertGreaterEqual(r, 1.0)
                self.assertLessEqual(r, 5.0)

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
        with self.assertRaises(ValueError):
            hcu.effective_rate_c_per_1000h(feed_sulfur_wt_pct=1.0, lhsv_ratio=5.0)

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
        vfs = [pr.lookup(t_k, 5.0e5)["vapor_fraction"] for t_k in (370.0, 430.0, 490.0, 550.0, 620.0)]
        self.assertEqual(vfs, sorted(vfs))
        self.assertLess(vfs[0], 0.1)
        self.assertGreater(vfs[-1], 0.9)

        tab = pr.lookup(515.0, 6.5e5)
        ex = pr.flash_exact(515.0, 6.5e5)
        self.assertLess(abs(tab["vapor_fraction"] - ex["vapor_fraction"]), 0.05)
        self.assertLess(abs(tab["enthalpy_j_mol"] - ex["enthalpy_j_mol"]) / pr.h_span_j_mol, 0.01)

        with self.assertRaises(ValueError):
            pr.lookup(350.0, 5.0e5)
        with self.assertRaises(ValueError):
            pr.lookup(480.0, 30.0e5)
        with self.assertRaises(ValueError):
            pr.lookup(float("nan"), 5.0e5)

    def test_po19_exhaustive_reachable_state_space_and_mutants(self) -> None:
        qnt = (REPO_ROOT / "verification" / "quint" / "po19_tank_cert_and_crude_switch.qnt").read_text(encoding="utf-8")
        self.assertIn(f"pure val MAX_SWITCH_STEPS: int = {PO19TankCertAndCrudeSwitchSM.MAX_SWITCH_STEPS}", qnt)

        # Exhaustive BFS across ALL reachable states from both initial_feeder=1 and initial_feeder=2
        visited: set[tuple] = set()
        queue: deque[PO19State] = deque()
        transitions = 0
        for init_f in (1, 2):
            sm0 = PO19TankCertAndCrudeSwitchSM(initial_feeder=init_f)
            k0 = _po19_state_key(sm0.state)
            if k0 not in visited:
                visited.add(k0)
                queue.append(PO19State(**asdict(sm0.state)))

        while queue:
            cur = queue.popleft()
            sm_probe = PO19TankCertAndCrudeSwitchSM(initial_feeder=1)
            sm_probe.state = PO19State(**asdict(cur))
            self.assertTrue(all(sm_probe.check_invariants().values()))
            for idx in range(20):
                sm_step = PO19TankCertAndCrudeSwitchSM(initial_feeder=1)
                sm_step.state = PO19State(**asdict(cur))
                before = asdict(sm_step.state)
                try:
                    _po19_all_actions(sm_step)[idx]()
                except PO19SafetyViolation:
                    # Failed guard must leave state untouched
                    self.assertEqual(asdict(sm_step.state), before)
                    continue
                transitions += 1
                self.assertTrue(all(sm_step.check_invariants().values()))
                nk = _po19_state_key(sm_step.state)
                if nk not in visited:
                    visited.add(nk)
                    queue.append(PO19State(**asdict(sm_step.state)))

        # Exact Quint reachable state-space count: 80 reachable states, 308 legal transitions
        self.assertEqual(len(visited), 80)
        self.assertEqual(transitions, 308)

        # Verify each of the 5 invariants is falsifiable on a corrupted state
        sm = PO19TankCertAndCrudeSwitchSM(initial_feeder=1)
        sm.state.t1_certified = False
        self.assertFalse(sm.check_invariants()["no_uncertified_tank_feeds_or_dispatches"])

        sm = PO19TankCertAndCrudeSwitchSM(initial_feeder=1)
        sm.state.t1_valve_open = False
        self.assertFalse(sm.check_invariants()["cdu_always_has_open_feed_tank"])

        sm = PO19TankCertAndCrudeSwitchSM(initial_feeder=1)
        sm.state.active_switches = 2
        self.assertFalse(sm.check_invariants()["at_most_one_switch_active"])

        sm = PO19TankCertAndCrudeSwitchSM(initial_feeder=1)
        sm.state.t1_receiving = True
        self.assertFalse(sm.check_invariants()["no_simultaneous_receive_and_feed"])

        sm = PO19TankCertAndCrudeSwitchSM(initial_feeder=1)
        sm.state.switch_state = "LINED_UP"
        sm.state.switch_age = 4
        self.assertFalse(sm.check_invariants()["switch_bounded_completion_or_abort"])

    def test_independent_product_streams_and_holdout_crude_switch_chsno_closure(self) -> None:
        # Confirm unused PR #77 aliases were removed per ADR-0076 D-10
        for removed in ("EQUINOR_BAKKEN", "EQUINOR_MARS", "SOUTHERN_GREEN_CANYON"):
            self.assertFalse(hasattr(wm3_mod, removed), f"Unused alias {removed} should be removed")

        blend = blend_assays_by_mass([(EQUINOR_MARS_OBSERVED, 0.5), (EQUINOR_BAKKEN_OBSERVED, 0.5)])
        self.assertAlmostEqual(sum(blend.element_vector[sp] for sp in ("C", "H", "S", "N", "O")), 1.0, places=12)
        self.assertEqual(EQUINOR_MARS_OBSERVED.provenance_class, "OBSERVED")
        self.assertEqual(EQUINOR_BAKKEN_OBSERVED.provenance_class, "OBSERVED")
        self.assertEqual(EQUINOR_SGC_OBSERVED.provenance_class, "OBSERVED")
        self.assertEqual(blend.provenance_class, "DERIVED")

        # Independent product streams close and are falsifiable on corruption
        feed = {"mass": 1000.0, "C": 843.2, "H": 127.8, "S": 25.2, "N": 2.0, "O": 1.8}
        cdu_s = compute_cdu_independent_product_streams(feed, EQUINOR_SGC_OBSERVED.cut_yields_wt_frac)
        self.assertEqual(len(cdu_s), 7)
        fcc_s = compute_fcc_independent_product_streams(feed, ecat_activity=0.68, h2_coke_selectivity_factor=1.2)
        self.assertEqual(len(fcc_s), 6)
        hcu_s = compute_hcu_independent_product_streams(feed, h2_chemical_uptake_kg=20.0)
        self.assertEqual(len(hcu_s), 6)
        self.assertGreater(hcu_s["H2S_NH3_H2O_ACID_GAS"]["S"], 0.99 * feed["S"])

        # Corrupt one FCC lump and verify balance check fails
        fcc_s["FCC_NAPHTHA"]["S"] += 0.2
        corrupt_out = {sp: sum(st[sp] for st in fcc_s.values()) for sp in feed}
        bad_chk = verify_wm3_holdout_crude_element_balance(
            [
                {
                    "control_volume_id": "FCC-MUTANT",
                    "mass_thru_kg": 1000.0,
                    "balances": {
                        sp: {"in_kg": feed[sp], "out_kg": corrupt_out[sp], "accum_kg": 0.0, "loss_kg": 0.0}
                        for sp in feed
                    },
                }
            ]
        )
        self.assertFalse(bad_chk["passed"])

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
                cut_yields_wt_frac=(0.02, 0.05, 0.11, 0.10, 0.17, 0.35, 0.20),
                fouling_multiplier=1.0,
            )

        camp = simulate_wm3_plantwide_campaign()
        bal = verify_wm3_holdout_crude_element_balance(camp["window_records"])
        self.assertTrue(bal["passed"], bal)
        self.assertEqual(bal["windows_checked"], 4)
        self.assertGreater(camp["post_clean_t_furnace_c"], camp["pre_clean_t_furnace_c"])
        self.assertGreater(camp["post_clean_flash_vf"], camp["pre_clean_flash_vf"])
        self.assertGreater(camp["post_switch_snapshot"]["fcc_v_ppmw"], camp["pre_switch_snapshot"]["fcc_v_ppmw"])
        self.assertLess(camp["post_switch_snapshot"]["fcc_activity"], camp["pre_switch_snapshot"]["fcc_activity"])

        tr = simulate_holdout_sgc_crude_switch_transient()
        bal_tr = verify_wm3_holdout_crude_element_balance([tr["window_record"]])
        self.assertTrue(bal_tr["passed"], bal_tr)
        self.assertTrue(tr["sulfur_monotone_non_decreasing"])
        self.assertTrue(tr["api_monotone_non_increasing"])
        self.assertAlmostEqual(tr["final_sulfur_wt_pct"], EQUINOR_SGC_OBSERVED.s_wt_frac * 100.0, delta=0.02)
        self.assertAlmostEqual(tr["final_api_gravity"], EQUINOR_SGC_OBSERVED.api_gravity, delta=0.01)

    def test_adr0075_wm2_prerequisite_refusal_and_evidence_reproducible_parity(self) -> None:
        # Verify ADR-0075 prerequisite refuses unpromoted WM-2 evidence and writes nothing
        with tempfile.TemporaryDirectory(prefix="ppc-wm3-prereq-") as td:
            td_path = Path(td)
            fake_wm2 = td_path / "held_wm2.json"
            out_ev = td_path / "should_not_exist.json"
            fake_wm2.write_text(
                json.dumps({"wm2_gate_status": "HELD", "all_wm2_gates_strict_passed": False}),
                encoding="utf-8",
            )
            with self.assertRaises(RuntimeError):
                run_wm3_plantwide_validation(out_ev, wm2_evidence_path=fake_wm2)
            self.assertFalse(out_ev.exists())

        committed = json.loads(DEFAULT_EVIDENCE_PATH.read_text(encoding="utf-8"))
        copy = {k: v for k, v in committed.items() if k != "evidence_digest_sha256"}
        canonical = json.dumps(copy, sort_keys=True, separators=(",", ":")).encode("utf-8")
        self.assertEqual(committed["evidence_digest_sha256"], hashlib.sha256(canonical).hexdigest())

        self.assertEqual(committed["generator_sha256"], hashlib.sha256(GENERATOR_PATH.read_bytes()).hexdigest())
        val_path = REPO_ROOT / committed["validator_path"]
        self.assertEqual(committed["validator_sha256"], hashlib.sha256(val_path.read_bytes()).hexdigest())

        self.assertEqual(committed["provenance_class"], "DERIVED")
        self.assertEqual(committed["holdout_assay_provenance_class"], "OBSERVED")
        self.assertEqual(
            committed["holdout_sgc_crude_switch_transient"]["validation_tier"],
            "LEVEL_C_C7_REGISTERED",
        )
        self.assertEqual(
            committed["tabulated_peng_robinson_thermo"]["validation_tier"],
            "LEVEL_C_C8_REGISTERED",
        )
        self.assertIn("tabulated Peng-Robinson lookup", committed["po20_exit_report"]["rationale"])
        self.assertTrue(committed["wm3_model_mechanistic_gates_passed"])
        self.assertFalse(committed["formal_e7_blind_panel_executed"])
        self.assertTrue(committed["wm3_promoted"])
        self.assertEqual(
            committed["wm3_gate_status"],
            "PROMOTED_PROVISIONAL_SINGLE_REVIEWER_TURING (ADR-0078)",
        )
        self.assertEqual(committed["wm3_provisional_promotion_adr"], "ADR-0078")
        self.assertEqual(committed["wm3_owner_blind_turing_record"]["correct"], 3)
        self.assertEqual(committed["wm3_owner_blind_turing_record"]["total"], 10)
        self.assertEqual(len(committed["promotion_blockers"]), 1)
        self.assertFalse(committed["po20_exit_report"]["surrogate_shipped"])
        self.assertEqual(committed["po20_exit_report"]["po20_register_status"], "planned")
        self.assertEqual(committed["tabulated_peng_robinson_thermo"]["all_cell_centers_tested"], 880)
        self.assertEqual(committed["po19_state_machine_verification"]["po19_quint_max_steps"], 12)
        self.assertEqual(
            committed["po19_state_machine_verification"]["po19_register_status"],
            "accepted with conditions",
        )

        # Live reproduction: bit-identical on the same platform, tight cross-platform tolerance vs committed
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
            repro1["tabulated_peng_robinson_thermo"]["max_vf_abs_error"],
            committed["tabulated_peng_robinson_thermo"]["max_vf_abs_error"],
            delta=1e-4,
        )
        self.assertTrue(repro1["holdout_180d_plantwide_campaign"]["chsno_balance_check"]["passed"])
        self.assertTrue(repro1["holdout_sgc_crude_switch_transient"]["chsno_balance_check"]["passed"])


if __name__ == "__main__":
    unittest.main()
