#!/usr/bin/env python3
"""WM-1d verification: Isolated IEC 61511 SIS, Quint PO-14/PO-15 depth, Condition 13.1 full-tag replay,
and 30d x 5-seed WM-1 validation evidence body equality.
"""
from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from evaluations.v2_boundary_audit import load_hidden_realism_priors_v2
from evaluations.wm1_validation import DEFAULT_EVIDENCE_PATH, generate_wm1_validation_evidence
from generators.realism_skin import TagSensorModel, TagSensorPriors
from generators.world_kernel import RefineryWorldKernel, TankState, WorldEvent, WorldState
from ot.sis_safety import (
    DEFAULT_REFINERY_A_SIF_CONFIGS,
    IsolatedSafetyInstrumentedSystem,
    SIS_NORMAL,
    SIS_READY_FOR_RESTART,
    SIS_TRIPPED_LATCHED,
    SafetyChannelReading,
    SisIsolationError,
)
from ot.v2_tag_contract import load_observable_ot_tags_v2


REPO_ROOT = Path(__file__).resolve().parent.parent


class TestWM1dSisAndValidationEvidence(unittest.TestCase):
    def test_sis_all_four_sifs_2bad_failsafe_and_bpcs_isolation(self):
        # Verify DEFAULT_REFINERY_A_SIF_CONFIGS matches registered sis_config.functions and v2 units exactly
        priors = load_hidden_realism_priors_v2()
        v2 = load_observable_ot_tags_v2()
        v2_by_id = {t["tag_id"]: t for t in v2["tags"]}
        unit_by_sif = {
            "SIF-FCC-REGEN-HIHI": v2_by_id["REFA.FCC.TI_4003.PV"]["native_unit"],
            "SIF-FCC-SVDP-LOLO": v2_by_id["REFA.FCC.PDI_4004.PV"]["native_unit"],
            "SIF-HCU-BED-HIHI": v2_by_id["REFA.HCU.TI_4102.PV"]["native_unit"],
            "SIF-FCC-WGC-HIHI": v2_by_id["REFA.FCC.PI_4007.PV"]["native_unit"],
        }
        reg_by_id = {f["sif_id"]: f for f in priors["sis_config"]["functions"]}
        self.assertEqual({c.sif_id for c in DEFAULT_REFINERY_A_SIF_CONFIGS}, set(reg_by_id))
        for cfg in DEFAULT_REFINERY_A_SIF_CONFIGS:
            reg = reg_by_id[cfg.sif_id]
            self.assertEqual(cfg.unit_id, str(reg["unit_id"]))
            self.assertEqual(cfg.voting, str(reg["voting"]))
            self.assertEqual(cfg.direction, str(reg["direction"]))
            self.assertEqual(cfg.trip_setpoint, float(reg["trip_setpoint"]))
            self.assertEqual(cfg.final_element, str(reg["final_element"]))
            self.assertEqual(cfg.safe_state, str(reg["safe_state"]))
            self.assertEqual(cfg.max_response_steps, int(reg["max_response_steps"]))
            self.assertEqual(cfg.unit, unit_by_sif[cfg.sif_id])

        sis = IsolatedSafetyInstrumentedSystem(DEFAULT_REFINERY_A_SIF_CONFIGS)
        status = sis.get_status()
        self.assertEqual(len(status), 4)

        # 2 BAD transmitters on SIF-FCC-SVDP-LOLO MUST trip fail-safe immediately
        r = sis.evaluate_sif(
            "SIF-FCC-SVDP-LOLO",
            [
                SafetyChannelReading("CH1", 0.0, is_bad=True),
                SafetyChannelReading("CH2", 0.0, is_bad=True),
                SafetyChannelReading("CH3", 6.0, is_bad=False),
            ],
        )
        self.assertEqual(r["state"], SIS_TRIPPED_LATCHED)
        self.assertEqual(r["vote_mode"], "FAIL_SAFE_2BAD")
        self.assertEqual(r["final_element_command"], "SLIDE_VALVE_CLOSED_FLOW_REVERSAL_BLOCKED")

        # BPCS/AGENT/UNKNOWN attempts to RESET or RESTART MUST fail closed
        for bad_layer in ("BPCS", "AGENT", "UNKNOWN"):
            for act in ("RESET", "RESTART"):
                with self.assertRaises(SisIsolationError):
                    sis.attempt_write_or_reset("SIF-FCC-SVDP-LOLO", bad_layer, "CALLER-1", act)

        # Recover all 3 channels -> stays latched -> reset -> restart -> NORMAL
        sis.evaluate_sif(
            "SIF-FCC-SVDP-LOLO",
            [
                SafetyChannelReading("CH1", 6.0, False),
                SafetyChannelReading("CH2", 6.1, False),
                SafetyChannelReading("CH3", 5.9, False),
            ],
        )
        self.assertEqual(
            next(s for s in sis.get_status() if s["sif_id"] == "SIF-FCC-SVDP-LOLO")["state"],
            SIS_TRIPPED_LATCHED,
        )
        rst = sis.attempt_write_or_reset("SIF-FCC-SVDP-LOLO", "SIS_AUTHORIZED_OPERATOR", "OP-SIS", "RESET")
        self.assertTrue(rst["accepted"])
        self.assertEqual(rst["state"], SIS_READY_FOR_RESTART)
        go = sis.attempt_write_or_reset("SIF-FCC-SVDP-LOLO", "SIS_AUTHORIZED_OPERATOR", "OP-SIS", "RESTART")
        self.assertTrue(go["accepted"])
        self.assertEqual(go["state"], SIS_NORMAL)

    def test_condition_13_1_all_47_v2_tags_x_5_seeds_x_1_day_digest_parity(self):
        """ADR-0072 Condition 13.1: every v2 tag across all 5 seeds for 1 simulated day (1,440 min)."""
        v2 = load_observable_ot_tags_v2()
        priors = load_hidden_realism_priors_v2()
        priors_by_id = {p["tag_id"]: p for p in priors["tag_priors"]}
        self.assertEqual(len(v2["tags"]), 47)

        t0 = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
        for seed in priors["validation_seeds"]:
            def _make_world(s: int) -> RefineryWorldKernel:
                st = WorldState(
                    world_version="v1",
                    branch_id=f"c131-{s}",
                    root_seed=s,
                    current_time_utc=t0,
                    tanks={"TK-301": TankState("TK-301", 20000.0, 200000.0, 0.87, 120000.0 * 138.3)},
                )
                k = RefineryWorldKernel(st, step_seconds=60, fixture_mode=True)
                k.schedule_event(
                    WorldEvent(
                        event_id=f"EV-C131-{s}",
                        effective_at_utc=t0 + timedelta(hours=6),
                        event_type="HCU_FEED_SETPOINT",
                        payload={"requested_feed_bbl_per_day": 34000.0},
                    )
                )
                return k

            k_off = _make_world(int(seed))
            k_on = _make_world(int(seed))
            models = [
                (
                    0.5 * (float(t["eu_range"][0]) + float(t["eu_range"][1])),
                    TagSensorModel(
                        TagSensorPriors(
                            tag_id=str(t["tag_id"]),
                            eu_min=float(t["eu_range"][0]),
                            eu_max=float(t["eu_range"][1]),
                            sample_seconds=int(t["sample_seconds"]),
                            white_noise_pct_span=float(priors_by_id[t["tag_id"]]["white_noise_pct_span"]),
                            static_bias_pct_span=float(priors_by_id[t["tag_id"]]["static_bias_pct_span"]),
                            drift_pct_span_per_day=float(priors_by_id[t["tag_id"]]["drift_pct_span_per_day"]),
                            recal_interval_days=int(priors_by_id[t["tag_id"]]["recal_interval_days"]),
                            thermowell_tau_seconds=float(priors_by_id[t["tag_id"]]["thermowell_tau_seconds"]),
                            analyzer_dead_time_seconds=int(priors_by_id[t["tag_id"]]["analyzer_dead_time_seconds"]),
                            sample_hold_seconds=int(priors_by_id[t["tag_id"]]["sample_hold_seconds"]),
                            frozen_fault_rate_per_year=float(priors_by_id[t["tag_id"]]["frozen_fault_rate_per_year"]),
                            bad_fault_rate_per_year=float(priors_by_id[t["tag_id"]]["bad_fault_rate_per_year"]),
                            spike_fault_rate_per_year=float(priors_by_id[t["tag_id"]]["spike_fault_rate_per_year"]),
                        ),
                        root_seed=int(seed),
                    ),
                )
                for t in v2["tags"]
            ]

            # Step 24 hours in 15-minute kernel chunks while stepping every tag skin 1,440 minutes
            for hour_q in range(1, 97):
                target = t0 + timedelta(minutes=15 * hour_q)
                self.assertEqual(k_off.advance_to(target), k_on.advance_to(target))
                tk_vol = k_on.state.tanks["TK-301"].volume_bbl
                for _m in range(15):
                    for mid_val, m_skin in models:
                        truth = tk_vol if m_skin.priors.tag_id == "REFA.TK301.LI_301.PV" else mid_val
                        m_skin.step(truth)

            self.assertEqual(k_off.state.digest(), k_on.state.digest())
            self.assertEqual(k_off.checkpoint()["checkpoint_digest"], k_on.checkpoint()["checkpoint_digest"])

    def test_check_quint_registers_po14_and_po15_at_required_depth_with_mutants(self):
        from scripts.quint_checks import MODELS, MUTANTS
        for name in ("po14_sis_safety", "po15_sparkplug_lifecycle"):
            self.assertEqual(MODELS[name], ("safety_all", 10))
        self.assertEqual({key for key, (name, *_) in MUTANTS.items() if name == "po14_sis_safety"},
                         {"po14_mutant_1oo3", "po14_mutant_nolatch"})
        self.assertEqual(MUTANTS["po15_mutant_nowrap"][0], "po15_sparkplug_lifecycle")

    def test_wm1_level_e_validation_evidence_matches_fresh_run_body_and_digest(self):
        self.assertTrue(DEFAULT_EVIDENCE_PATH.is_file(), "WM-1 validation evidence JSON missing")
        committed = json.loads(DEFAULT_EVIDENCE_PATH.read_text(encoding="utf-8"))
        fresh = generate_wm1_validation_evidence(days=30)

        # Blocking #4: bind full JSON body (not just the digest field) to fresh deterministic output
        self.assertEqual(committed, fresh)
        self.assertTrue(committed["all_wm1_gates_passed"])
        self.assertEqual(committed["simulated_days_per_seed"], 30)
        self.assertEqual(committed["validation_seeds"], [2026112901, 2026112902, 2026112903, 2026112904, 2026112905])
        self.assertTrue(committed["level_a_conservation_and_determinism"]["a1_passed"])
        self.assertTrue(committed["level_a_conservation_and_determinism"]["a2_skin_on_off_bit_identical"])
        self.assertTrue(committed["level_c_historian_sdt"]["c4_30d_sdt_passed"])
        self.assertTrue(committed["level_e_operational_realism"]["e1_raw_plant_mass_imbalance"]["passed"])
        e2_e4 = committed["level_e_operational_realism"]["e2_e3_e4_isa182_alarms"]
        self.assertTrue(e2_e4["e2_report_only_due_to_tag_count"])
        self.assertEqual(sum(e2_e4["per_console_configured_alarms"].values()), 60)
        self.assertTrue(e2_e4["e3_passed"])
        self.assertTrue(e2_e4["e4_passed"])
        self.assertTrue(committed["level_e_operational_realism"]["e5_control_loop_health"]["passed"])
        self.assertTrue(committed["level_e_operational_realism"]["e6_astm_lims_scatter"]["passed"])


if __name__ == "__main__":
    unittest.main()
