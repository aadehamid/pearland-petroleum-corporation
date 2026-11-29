#!/usr/bin/env python3
"""WM-1 Level A-E Validation Evidence Generator (30 Simulated Days x 5 Pre-Registered Seeds).

Governing authorities: ADR-0070, ADR-0071 (Conditions 1.5, 2.5-2.8), PPC-REVIEW-004 v1.2.0.
Runs in the evaluation harness (`evaluations/`) so hidden realism priors stay strictly outside
observable runtime pipeline folders (`ot/`, `integration/`, `lakehouse/`, `api/`, `apps/`,
`automation/`, `source-systems/`).
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from evaluations.v2_boundary_audit import load_hidden_realism_priors_v2
from generators.lims_and_ops import evaluate_lims_astm_e6
from generators.realism_skin import (
    TagSensorModel,
    TagSensorPriors,
    paired_rng,
    simulate_plant_control_loops_e5,
    simulate_plant_raw_mass_imbalance_e1,
    verify_elemental_stoichiometry,
)
from generators.world_kernel import RefineryWorldKernel, TankState, WorldEvent, WorldState
from ot.alarm_manager import ISA182AlarmManager
from ot.opcua_sparkplug_v2 import QUALITY_GOOD, SparkplugBOutagePublisherV2, verify_sparkplug_trace
from ot.sdt_historian import CompressionConfig, HistorianSample, TwoStageHistorianCompressor, verify_sdt_bounds
from ot.sis_safety import DEFAULT_REFINERY_A_SIF_CONFIGS, IsolatedSafetyInstrumentedSystem, SafetyChannelReading
from ot.v2_tag_contract import load_observable_ot_tags_v2


REPO_ROOT = Path(__file__).resolve().parent.parent
DESIGN_BASIS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml"
DEFAULT_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "wm1_level_e_validation_evidence.json"


def _run_e2_e3_e4_30_day_x_5_seeds(v2: dict[str, Any], priors: dict[str, Any], seeds: list[int], days: int = 30) -> dict[str, Any]:
    """Run a 30-day nominal operation alarm & SDT simulation across all 5 pre-registered seeds."""
    # Sample at 10-minute intervals across 30 days (4,320 steps/seed) across representative tags
    n_steps = days * 144
    dt_s = 600.0
    tags_by_id = {t["tag_id"]: t for t in v2["tags"]}
    priors_by_id = {p["tag_id"]: p for p in priors["tag_priors"]}
    monitored = [
        ("REFA.CDU.FI_1001.PV", 7500.0, 120.0),
        ("REFA.CDU.TI_1002.PV", 362.0, 4.0),
        ("REFA.FCC.FI_4001.PV", 1150.0, 35.0),
        ("REFA.FCC.TI_4002.PV", 525.0, 3.5),
        ("REFA.FCC.TI_4003.PV", 705.0, 6.0),
        ("REFA.FCC.PDI_4004.PV", 6.0, 0.4),
        ("REFA.HCU.TI_4102.PV", 395.0, 3.5),
    ]

    per_seed_alarm: list[dict[str, Any]] = []
    per_seed_sdt: list[dict[str, Any]] = []
    for seed in seeds:
        mgr = ISA182AlarmManager.from_v2_tag_contract(v2)
        rng = paired_rng(int(seed), "wm1:val:nominal_30d")
        sensors = {}
        raw_fcc: list[HistorianSample] = []

        for tid, _nom, _sig in monitored:
            t = tags_by_id[tid]
            p = priors_by_id[tid]
            sensors[tid] = TagSensorModel(
                TagSensorPriors(
                    tag_id=tid,
                    eu_min=float(t["eu_range"][0]),
                    eu_max=float(t["eu_range"][1]),
                    sample_seconds=int(dt_s),
                    white_noise_pct_span=float(p["white_noise_pct_span"]),
                    static_bias_pct_span=float(p["static_bias_pct_span"]),
                    drift_pct_span_per_day=float(p["drift_pct_span_per_day"]),
                    recal_interval_days=int(p["recal_interval_days"]),
                    thermowell_tau_seconds=float(p["thermowell_tau_seconds"]),
                    analyzer_dead_time_seconds=0,
                    sample_hold_seconds=0,
                    frozen_fault_rate_per_year=float(p["frozen_fault_rate_per_year"]),
                    bad_fault_rate_per_year=float(p["bad_fault_rate_per_year"]),
                    spike_fault_rate_per_year=float(p["spike_fault_rate_per_year"]),
                ),
                root_seed=int(seed),
            )

        states = {tid: nom for tid, nom, _sig in monitored}
        for k in range(n_steps):
            t_s = float(k) * dt_s
            for tid, nom, sig in monitored:
                # Mean-reverting OU process around nominal steady state (normal operation, outside trips)
                states[tid] = nom + 0.85 * (states[tid] - nom) + float(rng.normal(0.0, sig * 0.5))
                s = sensors[tid].step(states[tid])
                mgr.process_sample(tid, t_s, s.measured_value, s.quality_code)
                if tid == "REFA.FCC.TI_4002.PV":
                    raw_fcc.append(HistorianSample(tid, t_s, s.measured_value, s.quality_code))

        kpis = mgr.evaluate_isa182_kpis(start_s=0.0, end_s=float(days) * 86400.0)
        per_seed_alarm.append(
            {
                "seed": int(seed),
                "total_activations": kpis["total_activations"],
                "mean_alarms_per_10min_per_console": kpis["mean_alarms_per_10min_per_console"],
                "pct_10min_bins_in_flood": kpis["pct_10min_bins_in_flood"],
                "e3_flood_bins_under_1pct": kpis["e3_flood_bins_under_1pct"],
                "e4_priority_mix_passed": kpis["e4_priority_mix_passed"],
                "configured_priority_pct": kpis["configured_priority_pct"],
            }
        )

        fcc_cfg = CompressionConfig.from_v2_tag(tags_by_id["REFA.FCC.TI_4002.PV"])
        arch, stats = TwoStageHistorianCompressor(fcc_cfg, strict_comp_dev_budget=True).compress(raw_fcc)
        sdt_audit = verify_sdt_bounds(raw_fcc, arch, fcc_cfg.comp_dev_eu, fcc_cfg.comp_max_seconds)
        per_seed_sdt.append(
            {
                "seed": int(seed),
                "passed": sdt_audit["passed"],
                "max_abs_error_eu": round(sdt_audit["max_abs_error_eu"], 6),
                "comp_dev_eu": sdt_audit["comp_dev_eu"],
                "max_archive_gap_seconds": sdt_audit["max_archive_gap_seconds"],
                "compression_ratio": stats["compression_ratio"],
            }
        )

    per_console_cfg: dict[str, int] = {}
    for tag in v2.get("tags", []):
        for alm in tag.get("alarms", []):
            cid = str(alm["console_id"])
            per_console_cfg[cid] = per_console_cfg.get(cid, 0) + 1
    e2_report_only = any(cnt < 150 for cnt in per_console_cfg.values())

    med_flood_pct = float(np.median([r["pct_10min_bins_in_flood"] for r in per_seed_alarm]))
    med_rate_10m = float(np.median([r["mean_alarms_per_10min_per_console"] for r in per_seed_alarm]))
    return {
        "driver_provenance_class": "SCENARIO_ASSUMPTION",
        "per_console_configured_alarms": dict(sorted(per_console_cfg.items())),
        "e2_report_only_due_to_tag_count": e2_report_only,
        "median_alarms_per_10min_per_console": round(med_rate_10m, 4),
        "e3_median_pct_10min_bins_in_flood": round(med_flood_pct, 4),
        "e3_passed": med_flood_pct < 1.0,
        "e4_passed": all(r["e4_priority_mix_passed"] for r in per_seed_alarm),
        "e4_configured_priority_pct": per_seed_alarm[0]["configured_priority_pct"],
        "c4_30d_sdt_passed": all(r["passed"] for r in per_seed_sdt),
        "c4_median_compression_ratio": round(float(np.median([r["compression_ratio"] for r in per_seed_sdt])), 3),
        "per_seed_alarms": per_seed_alarm,
        "per_seed_sdt": per_seed_sdt,
    }


def generate_wm1_validation_evidence(days: int = 30) -> dict[str, Any]:
    """Run the full WM-1 Level A-E validation battery over `days` x 5 pre-registered seeds."""
    v2 = load_observable_ot_tags_v2()
    priors = load_hidden_realism_priors_v2()
    db = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))
    seeds = [int(s) for s in priors["validation_seeds"]]
    cdu_prior = next(p for p in priors["tag_priors"] if p["tag_id"] == "REFA.CDU.FI_1001.PV")

    # A2: Canonical kernel determinism with realism skin on vs off
    t0 = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
    def _make_world(seed: int) -> RefineryWorldKernel:
        st = WorldState(
            world_version="v1",
            branch_id="wm1-val",
            root_seed=seed,
            current_time_utc=t0,
            tanks={"TK-301": TankState("TK-301", 20000.0, 200000.0, 0.87, 120000.0 * 138.3)},
        )
        k = RefineryWorldKernel(st, step_seconds=60, fixture_mode=True)
        k.schedule_event(
            WorldEvent(
                event_id="EV-VAL-1",
                effective_at_utc=t0 + timedelta(minutes=15),
                event_type="HCU_FEED_SETPOINT",
                payload={"requested_feed_bbl_per_day": 34000.0},
            )
        )
        return k

    k_off = _make_world(seeds[0])
    k_on = _make_world(seeds[0])
    skin_tk = TagSensorModel(TagSensorPriors("REFA.TK301.LI_301.PV", 0.0, 200000.0, white_noise_pct_span=0.5), seeds[0])
    for m in range(1, 31):
        k_off.advance_to(t0 + timedelta(minutes=m))
        k_on.advance_to(t0 + timedelta(minutes=m))
        skin_tk.step(k_on.state.tanks["TK-301"].volume_bbl)
    a2_bit_identical = (k_off.state.digest() == k_on.state.digest()) and (
        k_off.checkpoint()["checkpoint_digest"] == k_on.checkpoint()["checkpoint_digest"]
    )

    # A7: Exact rational stoichiometry check (FCC regenerator C, H2, O2, CO, CO2, H2O)
    a7 = verify_elemental_stoichiometry(
        [[1, 0, 0, 1, 1, 0], [0, 2, 0, 0, 0, 2], [0, 0, 2, 1, 2, 1]],
        [[-2, -1, 0, 0], [0, 0, 0, -2], [-1, -1, -1, -1], [2, 0, -2, 0], [0, 1, 2, 0], [0, 0, 0, 2]],
    )

    # E1: Raw plant mass imbalance (30 days x 5 seeds)
    e1 = simulate_plant_raw_mass_imbalance_e1(
        design_basis=db,
        plant_priors=priors["plant_meter_balance_priors"],
        cdu_feed_tag_prior=cdu_prior,
        seeds=seeds,
        days=days,
    )

    # E2/E3/E4 + C4 over 30 days x 5 seeds
    alarms_and_sdt = _run_e2_e3_e4_30_day_x_5_seeds(v2, priors, seeds, days=days)

    # E5: Neutral FOPDT loop health across all 5 seeds
    e5 = simulate_plant_control_loops_e5(priors["control_loops"], seeds=seeds, n_samples=1440, enable_stiction=True)

    # E6: ASTM LIMS scatter across all 4 methods x 5 seeds x 250 samples
    e6 = evaluate_lims_astm_e6(priors["lims_methods"], seeds=seeds, samples_per_method=250)

    # PO-14 runtime smoke + PO-15 Sparkplug B trace check
    sis = IsolatedSafetyInstrumentedSystem(DEFAULT_REFINERY_A_SIF_CONFIGS)
    sis_r = sis.evaluate_sif(
        "SIF-FCC-REGEN-HIHI",
        [SafetyChannelReading("CH1", 760.0), SafetyChannelReading("CH2", 762.0), SafetyChannelReading("CH3", 705.0)],
    )
    sp = SparkplugBOutagePublisherV2(v2)
    sp.connect(0.0)
    sp.publish_sample("REFA.CDU.FI_1001.PV", 7500.0, QUALITY_GOOD, 60.0)
    sp.publish_sample("REFA.CDU.TI_1002.PV", 360.0, QUALITY_GOOD, 120.0)
    sp.disconnect_outage(180.0, emit_ddeath=True)
    sp.connect(240.0)
    po15_audit = verify_sparkplug_trace(sp.frames, observed_samples=sp.observed_samples)

    raw_mass_res = float(e1["max_truth_mass_relative_residual"])
    raw_sulfur_res = float(e1["max_truth_sulfur_relative_residual"])
    a1_passed = (raw_mass_res <= 1e-9) and (raw_sulfur_res <= 1e-9)
    e1_portable = {
        **e1,
        "max_truth_mass_relative_residual": round(raw_mass_res, 12),
        "max_truth_sulfur_relative_residual": round(raw_sulfur_res, 12),
    }

    all_passed = all(
        [
            a1_passed,
            a2_bit_identical,
            a7["passed"],
            e1["passed"],
            alarms_and_sdt["c4_30d_sdt_passed"],
            alarms_and_sdt["e3_passed"],
            alarms_and_sdt["e4_passed"],
            e5["passed"],
            e6["passed"],
            sis_r["state"] == "TRIPPED_LATCHED",
            po15_audit["passed"],
        ]
    )

    payload: dict[str, Any] = {
        "schema_version": "2.0.0",
        "work_package": "WM-1",
        "provenance_class": "SYNTHETIC",
        "simulated_days_per_seed": int(days),
        "validation_seeds": seeds,
        "all_wm1_gates_passed": all_passed,
        "level_a_conservation_and_determinism": {
            "a1_max_truth_mass_relative_residual": round(raw_mass_res, 12),
            "a1_max_truth_sulfur_relative_residual": round(raw_sulfur_res, 12),
            "a1_passed": a1_passed,
            "a2_skin_on_off_bit_identical": a2_bit_identical,
            "a7_exact_rational_stoichiometry_passed": a7["passed"],
        },
        "level_c_historian_sdt": {
            "c4_30d_sdt_passed": alarms_and_sdt["c4_30d_sdt_passed"],
            "c4_median_compression_ratio": alarms_and_sdt["c4_median_compression_ratio"],
            "per_seed": alarms_and_sdt["per_seed_sdt"],
        },
        "level_e_operational_realism": {
            "e1_raw_plant_mass_imbalance": e1_portable,
            "e2_e3_e4_isa182_alarms": {
                "driver_provenance_class": alarms_and_sdt["driver_provenance_class"],
                "per_console_configured_alarms": alarms_and_sdt["per_console_configured_alarms"],
                "e2_report_only_due_to_tag_count": alarms_and_sdt["e2_report_only_due_to_tag_count"],
                "median_alarms_per_10min_per_console": alarms_and_sdt["median_alarms_per_10min_per_console"],
                "e3_median_pct_10min_bins_in_flood": alarms_and_sdt["e3_median_pct_10min_bins_in_flood"],
                "e3_passed": alarms_and_sdt["e3_passed"],
                "e4_configured_priority_pct": alarms_and_sdt["e4_configured_priority_pct"],
                "e4_passed": alarms_and_sdt["e4_passed"],
                "per_seed": alarms_and_sdt["per_seed_alarms"],
            },
            "e5_control_loop_health": {
                "passed": e5["passed"],
                "total_loops": e5["total_loops"],
                "manual_pct": e5["manual_pct"],
                "median_poor_or_oscillating_pct": e5["median_poor_or_oscillating_pct"],
                "median_hidden_poor_recall": e5["median_hidden_poor_recall"],
                "median_hidden_healthy_false_positive_rate": e5["median_hidden_healthy_false_positive_rate"],
                "max_output_rail_pct": e5["max_output_rail_pct"],
                "per_seed": [
                    {
                        "seed": s["seed"],
                        "poor_or_oscillating_pct": s["poor_or_oscillating_pct"],
                        "hidden_poor_recall": s["hidden_poor_recall"],
                        "hidden_healthy_false_positive_rate": s["hidden_healthy_false_positive_rate"],
                    }
                    for s in e5["per_seed"]
                ],
            },
            "e6_astm_lims_scatter": e6,
        },
        "proof_obligations_wm1": {
            "PO-13": {
                "formal_ci_gate": "scripts/check.sh (tests/test_wm1b_realism_skin_and_bpcs.py + tests/test_wm1d_sis_and_wm1_validation.py)",
                "runtime_smoke_passed": a2_bit_identical,
            },
            "PO-14": {
                "formal_ci_gate": "scripts/check.sh (verification/z3/test_sis_safety_z3.py) + scripts/check_quint.sh (po14_sis_safety.qnt + 2 mutants)",
                "quint_spec": "verification/quint/po14_sis_safety.qnt",
                "quint_min_steps": 10,
                "z3_suite": "verification/z3/test_sis_safety_z3.py",
                "runtime_smoke_passed": sis_r["state"] == "TRIPPED_LATCHED",
            },
            "PO-15": {
                "formal_ci_gate": "scripts/check.sh (tests/test_wm1c_sdt_alarms_lims_ot.py) + scripts/check_quint.sh (po15_sparkplug_lifecycle.qnt)",
                "quint_spec": "verification/quint/po15_sparkplug_lifecycle.qnt",
                "quint_min_steps": 10,
                "runtime_smoke_passed": po15_audit["passed"],
            },
        },
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    payload["evidence_digest_sha256"] = hashlib.sha256(canonical).hexdigest()
    return payload


def write_wm1_validation_evidence(output_path: Path = DEFAULT_EVIDENCE_PATH, days: int = 30) -> dict[str, Any]:
    evidence = generate_wm1_validation_evidence(days=days)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return evidence


if __name__ == "__main__":
    ev = write_wm1_validation_evidence()
    print(f"WM-1 validation evidence written: all_wm1_gates_passed={ev['all_wm1_gates_passed']} digest={ev['evidence_digest_sha256']}")
