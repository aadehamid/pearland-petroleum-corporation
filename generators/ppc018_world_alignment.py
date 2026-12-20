#!/usr/bin/env python3
"""PPC-018 Authoritative World-Model and Structured-Data Alignment Builder.

Computes a deterministic 12-month Refinery A enterprise operating history plus
the golden Scenario A, Scenario B, Scenario C (Hurricane Harvey), and Unit 5A
turnaround-readiness structured baselines strictly from PPC's live equations,
Planning LP, UC-3 backcasting, WM-3 aging models, and golden fixtures.

Zero hidden realism priors are imported or exposed. Hidden canonical decision
rationales and controlled-contradiction keys are partitioned strictly into a
separate hidden-evaluation structure intended solely for `pearland-petroleum-hidden`.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
from typing import Any

import yaml

from generators import equations as eq
from generators.wm3_plantwide_aging import (
    EbertPanchalPreheatTrain,
    FCCEcatDeactivationModel,
    HydroprocessingWABTAgingModel,
    HydroprocessingWABTConfig,
)
from intelligence.optimization.backcasting import replay_scenario_a_quotes
from intelligence.optimization.planning_lp import PlanningLPInputs, solve_planning_lp
from intelligence.optimization.scenario_c_model import (
    HARVEY_HURRICANE_PRICES_USD_PER_BBL,
    UC4_MODE_YIELD_DELTAS,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DESIGN_BASIS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml"
OT_TAGS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_ot_tags.yaml"
EPM_BINDINGS_PATH = REPO_ROOT / "semantic" / "mappings" / "epm_kpi_bindings.yaml"
SCN_A_ORACLE_PATH = REPO_ROOT / "fixtures" / "golden" / "scn_a_t125_oracle.json"
SCN_C_ORACLE_PATH = REPO_ROOT / "fixtures" / "golden" / "scn_c_harvey_oracle.json"
HARVEY_VINTAGE_PATH = REPO_ROOT / "fixtures" / "golden" / "harvey_2017_noaa_eia_vintage.json"
SCN_C_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "wp7b_scenario_c_evidence.json"

CORPUS_VERSION = "1.0.0"
CORPUS_SEED = 20260615

# 12-month Refinery A synthetic operating calendar (2025-07 through 2026-06)
# Seasonal Gulf Coast conventional CBOB RVP caps (summer 7.8 psi; shoulder 8.4 psi;
# winter 9.0 psi matching PlanningLPInputs). All seasonal price/slate adjustments are SYNTHETIC.
MONTHLY_OPERATING_CALENDAR: tuple[dict[str, Any], ...] = (
    {"idx": 1, "code": "M01", "ym": "2025-07", "season": "summer_cbob", "base_rvp_psi": 6.20, "bob_rvp_cap_psi": 7.80, "cloud_max_c": 0.0, "cdu_bpd": 180000.0, "hcu_bpd": 36000.0, "fcc_bpd": 21600.0, "slate": (0.30, 0.50, 0.20), "p_bob": 98.5, "p_ulsd": 102.0, "p_med": 70.5, "butane_frac": 0.020, "theme": "Summer CBOB RVP tightness and high-octane reformate balancing"},
    {"idx": 2, "code": "M02", "ym": "2025-08", "season": "summer_cbob", "base_rvp_psi": 6.20, "bob_rvp_cap_psi": 7.80, "cloud_max_c": 0.0, "cdu_bpd": 178000.0, "hcu_bpd": 36000.0, "fcc_bpd": 22400.0, "slate": (0.32, 0.48, 0.20), "p_bob": 100.0, "p_ulsd": 103.5, "p_med": 71.2, "butane_frac": 0.018, "theme": "Peak summer gasoline crack and FCC gasoline mode push"},
    {"idx": 3, "code": "M03", "ym": "2025-09", "season": "shoulder", "base_rvp_psi": 6.30, "bob_rvp_cap_psi": 8.40, "cloud_max_c": -2.0, "cdu_bpd": 180000.0, "hcu_bpd": 35500.0, "fcc_bpd": 21600.0, "slate": (0.30, 0.50, 0.20), "p_bob": 95.5, "p_ulsd": 104.0, "p_med": 70.0, "butane_frac": 0.026, "theme": "Autumn RVP transition opening butane blending margin"},
    {"idx": 4, "code": "M04", "ym": "2025-10", "season": "winter", "base_rvp_psi": 6.40, "bob_rvp_cap_psi": 9.00, "cloud_max_c": -4.0, "cdu_bpd": 182000.0, "hcu_bpd": 37000.0, "fcc_bpd": 21200.0, "slate": (0.28, 0.50, 0.22), "p_bob": 93.0, "p_ulsd": 106.5, "p_med": 69.5, "butane_frac": 0.032, "theme": "Winter distillate shift and heavier crude diet optimization"},
    {"idx": 5, "code": "M05", "ym": "2025-11", "season": "winter", "base_rvp_psi": 6.40, "bob_rvp_cap_psi": 9.00, "cloud_max_c": -6.0, "cdu_bpd": 184000.0, "hcu_bpd": 38000.0, "fcc_bpd": 21000.0, "slate": (0.26, 0.52, 0.22), "p_bob": 91.5, "p_ulsd": 108.0, "p_med": 69.0, "butane_frac": 0.034, "theme": "Cold-flow cloud point tightening on ULSD pool"},
    {"idx": 6, "code": "M06", "ym": "2025-12", "season": "winter", "base_rvp_psi": 6.40, "bob_rvp_cap_psi": 9.00, "cloud_max_c": -8.0, "cdu_bpd": 180000.0, "hcu_bpd": 37500.0, "fcc_bpd": 21600.0, "slate": (0.28, 0.50, 0.22), "p_bob": 90.0, "p_ulsd": 109.0, "p_med": 68.5, "butane_frac": 0.035, "theme": "Year-end distillate demand peak and preheat train fouling review"},
    {"idx": 7, "code": "M07", "ym": "2026-01", "season": "winter", "base_rvp_psi": 6.40, "bob_rvp_cap_psi": 9.00, "cloud_max_c": -8.0, "cdu_bpd": 176000.0, "hcu_bpd": 36000.0, "fcc_bpd": 21600.0, "slate": (0.30, 0.50, 0.20), "p_bob": 91.0, "p_ulsd": 107.0, "p_med": 69.8, "butane_frac": 0.033, "theme": "Q1 exchanger cleaning trade-off and winter diesel margin capture"},
    {"idx": 8, "code": "M08", "ym": "2026-02", "season": "winter", "base_rvp_psi": 6.40, "bob_rvp_cap_psi": 9.00, "cloud_max_c": -6.0, "cdu_bpd": 180000.0, "hcu_bpd": 36500.0, "fcc_bpd": 22000.0, "slate": (0.30, 0.48, 0.22), "p_bob": 93.5, "p_ulsd": 105.5, "p_med": 70.2, "butane_frac": 0.031, "theme": "Pre-spring FCC catalyst metals management and H2 header balance"},
    {"idx": 9, "code": "M09", "ym": "2026-03", "season": "shoulder", "base_rvp_psi": 6.30, "bob_rvp_cap_psi": 8.40, "cloud_max_c": -2.0, "cdu_bpd": 182000.0, "hcu_bpd": 36000.0, "fcc_bpd": 22500.0, "slate": (0.32, 0.48, 0.20), "p_bob": 96.0, "p_ulsd": 104.5, "p_med": 70.5, "butane_frac": 0.025, "theme": "Spring RVP drawdown and butane purge ahead of summer CBOB"},
    {"idx": 10, "code": "M10", "ym": "2026-04", "season": "summer_cbob", "base_rvp_psi": 6.20, "bob_rvp_cap_psi": 7.80, "cloud_max_c": 0.0, "cdu_bpd": 180000.0, "hcu_bpd": 36000.0, "fcc_bpd": 22800.0, "slate": (0.31, 0.49, 0.20), "p_bob": 97.5, "p_ulsd": 104.0, "p_med": 70.8, "butane_frac": 0.020, "theme": "Summer CBOB onset and nonlinear Chevron RVP compliance"},
    {"idx": 11, "code": "M11", "ym": "2026-05", "season": "summer_cbob", "base_rvp_psi": 6.20, "bob_rvp_cap_psi": 7.80, "cloud_max_c": 0.0, "cdu_bpd": 180000.0, "hcu_bpd": 36000.0, "fcc_bpd": 22200.0, "slate": (0.30, 0.50, 0.20), "p_bob": 98.0, "p_ulsd": 104.0, "p_med": 70.5, "butane_frac": 0.019, "theme": "Unit 5A WABT aging escalation and turnaround scope freeze"},
    {"idx": 12, "code": "M12", "ym": "2026-06", "season": "summer_cbob", "base_rvp_psi": 6.20, "bob_rvp_cap_psi": 7.80, "cloud_max_c": 0.0, "cdu_bpd": 180000.0, "hcu_bpd": 36000.0, "fcc_bpd": 21600.0, "slate": (0.30, 0.50, 0.20), "p_bob": 96.0, "p_ulsd": 104.0, "p_med": 70.5, "butane_frac": 0.020, "theme": "June K-201 derate, TK-101H LOT-44 hold, and fiscal year backcast"},
)


def canonical_json_sha256(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _month_blending_snapshot(base_rvp_psi: float, butane_frac: float, bob_rvp_cap_psi: float, cloud_max_c: float) -> dict[str, Any]:
    """Compute exact EQ-08 nonlinear vs linear blending properties compliant with real seasonal caps."""
    rem = 1.0 - butane_frac
    x_ref = rem * (0.40 / 0.95)
    x_fcc = rem * (0.40 / 0.95)
    x_lsr = rem * (0.15 / 0.95)
    vol_fracs = [x_ref, x_fcc, x_lsr, butane_frac]

    rvp_chevron = eq.chevron_rvp_psi([1.0 - butane_frac, butane_frac], [base_rvp_psi, 52.00])
    rvp_linear = (1.0 - butane_frac) * base_rvp_psi + butane_frac * 52.00
    rt70 = eq.ethyl_rt70_octane(
        vol_fracs=vol_fracs,
        rons=[98.0, 90.0, 68.0, 94.0],
        mons=[87.0, 79.0, 66.0, 90.0],
        olefins_vol_pct=[1.0, 28.0, 1.0, 0.0],
        aromatics_vol_pct=[62.0, 25.0, 3.0, 0.0],
    )
    bob_gate = eq.evaluate_bob_and_e10_release(
        grade="REGULAR",
        bob_aki=rt70["aki"],
        bob_rvp_psi=rvp_chevron,
        bob_rvp_max_psi=bob_rvp_cap_psi,
        sulfur_ppmw=8.4,
        annual_avg_sulfur_ppmw=8.4,
    )
    if bob_gate["disposition"] != "RELEASE":
        raise RuntimeError(f"Monthly BOB blend failed real seasonal release gate: {bob_gate}")
    # ULSD blend: 55% DHT straight-run distillate + 45% HCU ULSD
    ulsd_flash_c = eq.wickey_chittenden_flash_c([0.55, 0.45], [58.0, 66.0])
    ulsd_cloud_c = eq.hu_burns_cloud_k([0.55, 0.45], [264.15, 260.15]) - 273.15
    ulsd_sulfur = eq.blend_sulfur_ppmw([550.0, 450.0], [11.2, 8.5])
    ulsd_gate = eq.evaluate_ulsd_release(
        sulfur_ppmw=ulsd_sulfur,
        flash_c=ulsd_flash_c,
        cetane_number=46.5,
        cetane_index=45.8,
        aromatics_vol_pct=24.0,
        cloud_c=ulsd_cloud_c,
        seasonal_cloud_max_c=cloud_max_c,
    )
    if ulsd_gate["disposition"] != "RELEASE":
        raise RuntimeError(f"Monthly ULSD blend failed real seasonal release gate: {ulsd_gate}")
    return {
        "base_pool_rvp_psi": base_rvp_psi,
        "butane_vol_frac": round(butane_frac, 4),
        "bob_rvp_chevron_psi": round(rvp_chevron, 4),
        "bob_rvp_linear_psi": round(rvp_linear, 4),
        "bob_rvp_nonlinearity_gap_psi": round(rvp_chevron - rvp_linear, 4),
        "bob_rvp_cap_psi": bob_rvp_cap_psi,
        "bob_release_status": bob_gate["disposition"],
        "bob_ron_rt70": round(rt70["ron"], 4),
        "bob_mon_rt70": round(rt70["mon"], 4),
        "bob_aki_rt70": round(rt70["aki"], 4),
        "bob_aki_linear": round(rt70["linear_aki"], 4),
        "terminal_e10_aki": round(float(bob_gate["terminal_e10_aki"]), 4),
        "ulsd_sulfur_ppmw": round(ulsd_sulfur, 4),
        "ulsd_flash_c": round(ulsd_flash_c, 2),
        "ulsd_cloud_c": round(ulsd_cloud_c, 2),
        "ulsd_cloud_max_c": cloud_max_c,
        "ulsd_release_status": ulsd_gate["disposition"],
    }


def build_world_alignment_snapshot(
    *,
    use_constrained_lp: bool = False,
    utility_basis: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Compute the full PPC world-model & structured-data alignment baseline.

    Default ``use_constrained_lp=False`` live-solves the reduced ``solve_planning_lp``
    solely to reproduce the frozen ADR-0081 384-document catalog digest (``a5687a05...``).
    Pass ``use_constrained_lp=True`` to run ``solve_constrained_planning_lp`` across all
    12 months and scenarios (including a consistent constrained Scenario A three-way
    backcast, keeping ``replay_scenario_a_quotes()`` isolated under
    ``issued_price_comparison``).
    """
    if not isinstance(use_constrained_lp, bool):
        raise ValueError(
            f"use_constrained_lp must be bool, got {use_constrained_lp!r}"
        )
    if not use_constrained_lp and utility_basis is not None:
        raise ValueError("utility_basis may only be supplied when use_constrained_lp=True")
    ub: dict[str, float] | None = None
    utility_basis_provenance: str | None = None
    solve_constrained = None
    if use_constrained_lp:
        from intelligence.optimization.resource_constraints import (
            load_refinery_a_utility_basis,
            normalize_utility_basis_kwargs,
            solve_constrained_planning_lp,
        )

        if utility_basis is not None:
            ub = normalize_utility_basis_kwargs(utility_basis)
            utility_basis_provenance = "SCENARIO_ASSUMPTION"
            utility_basis_source = "caller_supplied"
        else:
            ub = load_refinery_a_utility_basis()
            utility_basis_provenance = "SCENARIO_ASSUMPTION"
            utility_basis_source = "default_yaml"
        solve_constrained = solve_constrained_planning_lp

    def _solve_lp(lp_in: PlanningLPInputs) -> dict[str, Any]:
        if use_constrained_lp:
            assert solve_constrained is not None and ub is not None
            res = solve_constrained(lp_in, **ub)
            if res["feasibility_status"] != "FEASIBLE":
                raise RuntimeError(
                    f"Constrained LP failed for {lp_in.case_id}: "
                    f"{res['feasibility_status']} ({res['disqualification_reasons']})"
                )
            return res
        return solve_planning_lp(lp_in)

    design_basis = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))
    ot_tags = yaml.safe_load(OT_TAGS_PATH.read_text(encoding="utf-8"))
    epm_bindings = yaml.safe_load(EPM_BINDINGS_PATH.read_text(encoding="utf-8"))
    scn_a_oracle = json.loads(SCN_A_ORACLE_PATH.read_text(encoding="utf-8"))
    scn_c_oracle = json.loads(SCN_C_ORACLE_PATH.read_text(encoding="utf-8"))
    harvey_vintage = json.loads(HARVEY_VINTAGE_PATH.read_text(encoding="utf-8"))
    scn_c_ev = json.loads(SCN_C_EVIDENCE_PATH.read_text(encoding="utf-8"))

    assays_by_id = {a["id"]: a for a in design_basis["crude_assays"]}
    kpi_names = [b["kpi"] for b in epm_bindings["bindings"] if "kpi" in b]
    data_products = [b["data_product"] for b in epm_bindings["bindings"] if "data_product" in b]
    customers = list(design_basis["customers"])
    terminals = list(design_basis["terminals"])
    tanks = list(design_basis["tanks"])
    units = list(design_basis["units"])
    ot_tag_ids = [t["tag_id"] for t in ot_tags["tags"]]

    # Live WM-3 aging progression across the 12-month operating year
    preheat = EbertPanchalPreheatTrain()
    dht_wabt = HydroprocessingWABTAgingModel(
        HydroprocessingWABTConfig(
            unit_id="5A",
            sor_wabt_c=335.0,
            eor_wabt_c=385.0,
            base_aging_c_per_1000h=1.80,
        )
    )
    # Start Unit 5A mid-campaign (around 357 C in July 2025 so by May/June 2026 it approaches ~372 C
    # and forecasts EOR 385 C inside the next turnaround window per ADR-0079)
    dht_wabt.state.wabt_c = 357.0
    dht_wabt.state.run_hours = 12222.0
    fcc_ecat = FCCEcatDeactivationModel()

    months: list[dict[str, Any]] = []
    for m in MONTHLY_OPERATING_CALENDAR:
        w_l, w_m, w_h = m["slate"]
        cdu_bpd = m["cdu_bpd"]
        feeds_t = {
            "ASSAY-LIGHT-SWEET": eq.volume_bbl_to_mass_kg(cdu_bpd * w_l, eq.api_to_sg_60_60(39.0)) / 1000.0,
            "ASSAY-MEDIUM-SOUR": eq.volume_bbl_to_mass_kg(cdu_bpd * w_m, eq.api_to_sg_60_60(31.0)) / 1000.0,
            "ASSAY-HEAVY-SOUR": eq.volume_bbl_to_mass_kg(cdu_bpd * w_h, eq.api_to_sg_60_60(24.0)) / 1000.0,
        }
        cdu_out = eq.cdu_vdu_cut_split(feeds_t, assays_by_id)
        h2_hdr = eq.h2_header_balance(107.0, 73.0, 5.0, 5.0, 5.0, 40.0)
        hcu_out = eq.hcu_evaluate(
            requested_feed_bbl_per_day=m["hcu_bpd"],
            compressor_circ_fraction=1.0,
            h2_allocable_t_per_day=h2_hdr["hcu_headroom_t_per_day"],
            fixture_mode=True,
        )
        fcc_feed_t = eq.volume_bbl_to_mass_kg(m["fcc_bpd"], 0.910) / 1000.0
        fcc_out = eq.fcc_evaluate(feed_t_per_day=fcc_feed_t, w_ccr_feed=0.012)
        blending = _month_blending_snapshot(m["base_rvp_psi"], m["butane_frac"], m["bob_rvp_cap_psi"], m["cloud_max_c"])

        # Live Pyomo + HiGHS Planning LP & three-way UC-3 backcast for each month using REAL seasonal RVP cap
        lp_inputs = PlanningLPInputs(
            case_id=f"MONTHLY-{m['code']}",
            branch_id=f"ops-{m['ym']}",
            price_bob=m["p_bob"],
            price_ulsd=m["p_ulsd"],
            price_crude_med=m["p_med"],
            cdu_max_bpd=cdu_bpd,
            hcu_max_bpd=m["hcu_bpd"],
            fcc_max_bpd=m["fcc_bpd"],
            bob_rvp_max_psi=m["bob_rvp_cap_psi"],
        )
        lp_plan = _solve_lp(lp_inputs)
        # Recalibrated LP using mechanistic HCU ULSD yield (~0.442 vs lagged 0.430)
        lp_recal = _solve_lp(
            PlanningLPInputs(
                case_id=f"MONTHLY-{m['code']}-RECAL",
                branch_id=f"ops-{m['ym']}",
                price_bob=m["p_bob"],
                price_ulsd=m["p_ulsd"],
                price_crude_med=m["p_med"],
                cdu_max_bpd=cdu_bpd,
                hcu_max_bpd=m["hcu_bpd"],
                fcc_max_bpd=m["fcc_bpd"],
                bob_rvp_max_psi=m["bob_rvp_cap_psi"],
                delta_hcu_ulsd_yield_vol=0.012,
                delta_fcc_naphtha_yield_vol=-0.014,
            )
        )
        pi_orig = round(float(lp_plan["margin_usd_per_day"]), 2)
        pi_recal = round(float(lp_recal["margin_usd_per_day"]), 2)
        # Monthly execution variance (small deterministic operational residual)
        exec_res = round(-14500.0 - 1800.0 * ((m["idx"] * 7) % 5), 2)
        opp_gap = round(21000.0 + 3200.0 * (m["idx"] % 4), 2)
        pi_feas_alt = round(pi_recal + opp_gap, 2)
        pi_actual = round(pi_feas_alt + exec_res, 2)
        cal_effect = round(pi_recal - pi_orig, 2)

        # Advance WM-3 aging by 30 days (720 h)
        preheat_step = preheat.step_days(30.0)
        wabt_step = dht_wabt.step_hours(720.0, feed_sulfur_wt_pct=1.45, lhsv_ratio=1.0)
        ecat_step = fcc_ecat.step_days(
            30.0,
            feed_t_per_day=fcc_feed_t,
            feed_ni_ppmw=0.65,
            feed_v_ppmw=1.40,
            makeup_t_per_day=4.2,
        )

        refinery_util_pct = round(100.0 * cdu_bpd / 190000.0, 2)
        unplanned_loss_bpd = round(max(0.0, 180000.0 - cdu_bpd), 1)
        ulsd_inv_bbl = round(230000.0 + 4500.0 * ((m["idx"] % 3) - 1), 1)
        ulsd_days_cover = round(ulsd_inv_bbl / 43000.0, 2)
        otif_pct = round(99.2 if unplanned_loss_bpd == 0 else 97.6, 2)
        margin_capture_pct = round(100.0 * pi_actual / pi_feas_alt, 2)

        month_entry: dict[str, Any] = {
                "idx": m["idx"],
                "code": m["code"],
                "ym": m["ym"],
                "season": m["season"],
                "theme": m["theme"],
                "crude_charge_bpd": cdu_bpd,
                "crude_slate_vol_frac": {"light_sweet": w_l, "medium_sour": w_m, "heavy_sour": w_h},
                "hcu_feed_bpd": m["hcu_bpd"],
                "fcc_feed_bpd": m["fcc_bpd"],
                "cdu_vgo_bpd": round(float(cdu_out["cuts"]["VGO"]["volume_bbl_per_day"]), 1),
                "cdu_ago_bpd": round(float(cdu_out["cuts"]["AGO"]["volume_bbl_per_day"]), 1),
                "cdu_mass_residual_t": round(float(cdu_out["mass_residual_t_per_day"]), 12),
                "hcu_ulsd_bpd": round(float(hcu_out["outputs"]["ulsd"]["volume_bbl_per_day"]), 1),
                "hcu_h2_chem_t_per_day": round(float(hcu_out["h2_chem_t_per_day"]), 2),
                "fcc_conversion_wt_pct": round(float(fcc_out["conversion_wt_pct"]), 2),
                "fcc_naphtha_wt_pct": round(float(fcc_out["yields_wt_pct"]["naphtha"]), 2),
                "fcc_coke_wt_pct": round(float(fcc_out["yields_wt_pct"]["coke"]), 2),
                "h2_net_supply_t_per_day": float(h2_hdr["net_plant_h2_supply_t_per_day"]),
                "h2_hcu_headroom_t_per_day": float(h2_hdr["hcu_headroom_t_per_day"]),
                "blending": blending,
                "prices_usd_per_bbl": {"bob": m["p_bob"], "ulsd": m["p_ulsd"], "crude_med": m["p_med"]},
                "economics_usd_per_day": {
                    "pi_orig_plan": pi_orig,
                    "pi_recal_plan": pi_recal,
                    "pi_feasible_alt": pi_feas_alt,
                    "pi_actual": pi_actual,
                    "lp_calibration_effect": cal_effect,
                    "decision_time_opportunity": opp_gap,
                    "execution_residual": exec_res,
                    "total_variance": round(pi_actual - pi_orig, 2),
                },
                "aging": {
                    "preheat_t_furnace_in_c": round(float(preheat_step["t_furnace_in_c"]), 2),
                    "preheat_t_drop_c": round(float(preheat_step["t_furnace_drop_c"]), 2),
                    "preheat_duty_penalty_mw": round(float(preheat_step["duty_penalty_mw"]), 2),
                    "unit_5a_wabt_c": round(float(wabt_step["wabt_c"]), 2),
                    "unit_5a_eor_margin_c": round(float(wabt_step["eor_margin_c"]), 2),
                    "fcc_ecat_ni_ppmw": round(float(ecat_step["ni_ppmw"]), 1),
                    "fcc_ecat_v_ppmw": round(float(ecat_step["v_ppmw"]), 1),
                    "fcc_ecat_activity": round(float(ecat_step["activity"]), 4),
                },
                "kpis": {
                    "planned_cdu_utilization_pct": refinery_util_pct,
                    "planned_gross_margin_usd_per_bbl": round(pi_orig / cdu_bpd, 2),
                    "fcc_conversion_wt_pct": round(float(fcc_out["conversion_wt_pct"]), 2),
                    "month_end_unplanned_loss_bpd": unplanned_loss_bpd,
                    "month_end_ulsd_days_cover": ulsd_days_cover,
                    "month_end_otif_pct": otif_pct,
                    "month_end_margin_capture_pct": margin_capture_pct,
                },
            }
        if use_constrained_lp:
            month_entry["constrained_lp_checks"] = {
                "plan_missing_intensity_factors": list(lp_plan["missing_intensity_factors"]),
                "plan_all_cuts_covered": bool(lp_plan["all_cuts_covered"]),
                "recal_missing_intensity_factors": list(lp_recal["missing_intensity_factors"]),
                "recal_all_cuts_covered": bool(lp_recal["all_cuts_covered"]),
            }
        months.append(month_entry)

    # Reproduce the issued PPC-018 v1 comparison exactly, including the historical labels.
    # No live comparison reads this archive as a decision opportunity.
    lp_t125_in = PlanningLPInputs(case_id="SCN-A-T125", branch_id="scn-a-baseline", hcu_max_bpd=30000.0)
    recal_run, quoted_run = replay_scenario_a_quotes()
    issued_price_comparison: dict[str, Any] | None = None
    if use_constrained_lp:
        from dataclasses import replace

        from intelligence.optimization.backcasting import run_uc3_three_way_backcast

        assert ub is not None
        scn_a_bc = run_uc3_three_way_backcast(
            orig_inputs=lp_t125_in,
            recalibrated_hcu_ulsd_yield=0.442,
            recalibrated_butane_max_vol_frac=0.034,
            decision_alt_inputs=replace(
                lp_t125_in,
                case_id="SCN-A-UC3-ALT",
                branch_id="scn-a-alt",
                delta_hcu_ulsd_yield_vol=0.012,
                butane_max_vol_frac=0.034,
                price_ulsd=106.0,
            ),
            assumed_delta_usd_per_day=-125000.0,
            compressor_circ_fraction=0.75,
            use_constrained_lp=True,
            utility_basis=ub,
        )
        uc3_backcast_payload: dict[str, Any] = {
            "pi_orig_plan_usd_per_day": scn_a_bc["pi_orig_plan_usd_per_day"],
            "pi_recal_plan_usd_per_day": scn_a_bc["pi_recal_plan_usd_per_day"],
            "pi_common_alt_usd_per_day": scn_a_bc["pi_common_alt_usd_per_day"],
            "pi_quoted_alt_usd_per_day": scn_a_bc["pi_quoted_alt_usd_per_day"],
            "assumed_outcome_usd_per_day": scn_a_bc["assumed_outcome_usd_per_day"],
            "lp_calibration_effect_usd_per_day": scn_a_bc["lp_calibration_effect_usd_per_day"],
            "operating_difference_usd_per_day": scn_a_bc["operating_difference_usd_per_day"],
            "execution_and_exogenous_residual_usd_per_day": scn_a_bc[
                "execution_and_exogenous_residual_usd_per_day"
            ],
            "total_delta_usd_per_day": scn_a_bc["total_delta_usd_per_day"],
            "quote_effect_usd_per_day": scn_a_bc["quote_effect_usd_per_day"],
            "comparison_status": scn_a_bc["comparison_status"],
            "po12b_nonzero_calibration_proven": scn_a_bc["po12b_nonzero_calibration_proven"],
            "lp_solver_mode": "CONSTRAINED_PLANNING_LP",
        }
        issued_price_comparison = {
            "provenance_class": "DERIVED",
            "reference_input_digest": recal_run["input_digest"],
            "quote_input_digest": quoted_run["input_digest"],
            "ulsd_bpd": quoted_run["setpoints"]["ulsd_bpd"],
            "quote_effect_usd_per_day": round(
                quoted_run["margin_usd_per_day"] - recal_run["margin_usd_per_day"], 2
            ),
        }
    else:
        original = _solve_lp(lp_t125_in)["margin_usd_per_day"]
        legacy_recal = recal_run["margin_usd_per_day"]
        legacy_alt = quoted_run["margin_usd_per_day"]
        assumed = original - 125000.0
        uc3_backcast_payload = {
            "pi_orig_plan_usd_per_day": round(original, 2),
            "pi_recal_plan_usd_per_day": round(legacy_recal, 2),
            "pi_feasible_alt_usd_per_day": round(legacy_alt, 2),
            "pi_actual_usd_per_day": round(assumed, 2),
            "lp_calibration_effect_usd_per_day": round(legacy_recal - original, 2),
            "decision_time_opportunity_usd_per_day": round(legacy_alt - legacy_recal, 2),
            "execution_and_exogenous_residual_usd_per_day": round(assumed - legacy_alt, 2),
        }
    scn_a_hcu = eq.hcu_evaluate(
        requested_feed_bbl_per_day=30000.0,
        compressor_circ_fraction=0.75,
        h2_allocable_t_per_day=125.0,
        fixture_mode=True,
    )
    scn_a_h2cont = eq.hcu_evaluate(
        requested_feed_bbl_per_day=30000.0,
        compressor_circ_fraction=0.75,
        h2_allocable_t_per_day=75.0,
        fixture_mode=True,
    )
    scenario_a = {
        "scenario_id": "SCN-A-T125",
        "event_date": "2026-06-15",
        "derate_time_utc": "2026-06-15T08:10:00Z",
        "ot_delay_published_utc": scn_a_oracle["scenarios"]["SCN-A-T125"]["ot_delay_event_published_utc"],
        "planned_hcu_bpd": 36000.0,
        "derated_hcu_cap_bpd": round(float(scn_a_hcu["max_feed_bbl_per_day"]), 1),
        "derated_hcu_cap_t_per_day": round(float(scn_a_hcu["max_feed_t_per_day"]), 2),
        "shortfall_bpd": 6000.0,
        "infeasible_probe_bpd": 30001.0,
        "shift_70min_baseline_bbl": 1500.0,
        "shift_70min_child_24k_bbl": 1375.0,
        "shift_70min_delta_bbl": 125.0,
        "hcu_ulsd_output_bpd": round(float(scn_a_hcu["outputs"]["ulsd"]["volume_bbl_per_day"]), 1),
        "hcu_c5_gain_pct": round(float(scn_a_hcu["liquid_vol_gain_c5_pct"]), 2),
        "h2cont_smr_t_per_day": 57.0,
        "h2cont_net_h2_t_per_day": 120.0,
        "h2cont_headroom_t_per_day": 75.0,
        "h2cont_max_feed_t_per_day": round(float(scn_a_h2cont["max_feed_t_per_day"]), 2),
        "h2cont_max_feed_bpd": round(float(scn_a_h2cont["max_feed_bbl_per_day"]), 1),
        "uc3_backcast": uc3_backcast_payload,
        "market_context": scn_a_oracle["pinned_market_context_vintage_2026_11_28"],
    }
    if issued_price_comparison is not None:
        scenario_a["issued_price_comparison"] = issued_price_comparison

    # Exact Scenario B structured timeline
    tk101h_mass_kg = round(eq.volume_bbl_to_mass_kg(500.0, 0.871), 2)
    scenario_b = {
        "scenario_id": "SCN-B-QUALITY-HOLD",
        "event_date": "2026-06-15",
        "movement_id": "S2-M1",
        "lot_id": "LOT-44",
        "tank_id": "TK-101H",
        "volume_bbl": 500.0,
        "ref_sg_60_60": 0.871,
        "mass_kg": tk101h_mass_kg,
        "released_days_of_cover": round(500.0 / 180000.0, 6),
        "timeline_utc": {
            "S2-M1_effective": "2026-06-15T08:00:00Z",
            "S2-M1_recorded": "2026-06-15T08:05:00Z",
            "S2-M1_delivered": "2026-06-15T08:10:00Z",
            "S2-P1_recorded": "2026-06-15T09:00:00Z",
            "S2-P1_published": "2026-06-15T09:20:00Z",
            "S2-P1_delivered": "2026-06-15T09:30:00Z",
            "S2-L1_published": "2026-06-15T09:45:00Z",
            "S2-L1_delivered": "2026-06-15T09:50:00Z",
            "S2-D1_decision": "2026-06-15T10:00:00Z",
            "S2-P2_recorded": "2026-06-15T12:00:00Z",
            "S2-P2_published": "2026-06-15T12:30:00Z",
            "S2-P2_delivered": "2026-06-15T13:00:00Z",
            "S2-L2_published": "2026-06-15T13:10:00Z",
            "S2-L2_delivered": "2026-06-15T13:15:00Z",
        },
        "pre_1300_idc_days": 0.0,
        "post_1315_idc_days": round(500.0 / 180000.0, 6),
    }

    # Exact Scenario C Hurricane Harvey structured baseline & live UC-4 mode LP
    uc4_modes: dict[str, dict[str, Any]] = {}
    for mode_name, deltas in UC4_MODE_YIELD_DELTAS.items():
        sol = _solve_lp(
            PlanningLPInputs(
                case_id=f"SCNC-UC4-{mode_name.upper()}",
                branch_id="scn-c-harvey",
                cdu_max_bpd=113400.0,
                price_ulsd=HARVEY_HURRICANE_PRICES_USD_PER_BBL["price_ulsd"],
                price_bob=HARVEY_HURRICANE_PRICES_USD_PER_BBL["price_bob"],
                price_jet=HARVEY_HURRICANE_PRICES_USD_PER_BBL["price_jet"],
                **deltas,
            )
        )
        uc4_modes[mode_name] = {
            "margin_usd_per_day": round(float(sol["margin_usd_per_day"]), 2),
            "ulsd_bpd": round(float(sol["setpoints"]["ulsd_bpd"]), 1),
            "bob_bpd": round(float(sol["setpoints"]["bob_bpd"]), 1),
        }

    pymc_post = scn_c_ev["pymc_disruption_model"]["posterior_summary"]
    med_real = scn_c_oracle["reference_realizations"]["HARVEY_MEDIAN_FLOOD"]
    sev_real = scn_c_oracle["reference_realizations"]["SEVERE_FLOOD_MIN_TURNDOWN"]
    mild_real = scn_c_oracle["reference_realizations"]["MILD_OUTER_BAND"]
    scenario_c = {
        "scenario_id": "SCN-C-HARVEY-2017",
        "vintage_id": harvey_vintage["vintage_id"],
        "cutoffs_utc": scn_c_oracle["scenario_cutoffs_utc"],
        "observed_vintage": scn_c_oracle["pinned_harvey_vintage"]["observed_values"],
        "derived_vintage": scn_c_oracle["pinned_harvey_vintage"]["derived_summary_metrics"],
        "pymc_median_curtailment_frac": round(float(pymc_post["curtailment_p50"]), 6),
        "pymc_median_loss_bpd": round(180000.0 * float(pymc_post["curtailment_p50"]), 1),
        "mild_realization": {
            "curtailment_frac": mild_real["curtailment_fraction"],
            "loss_bpd": mild_real["rate_change_bbl_per_day"],
            "effective_charge_bpd": mild_real["effective_crude_charge_bbl_per_day"],
            "ulsd_otif_pct": mild_real["expected_ulsd_otif_pct"],
            "margin_effect_usd": mild_real["margin_effect_usd"],
        },
        "median_realization": {
            "curtailment_frac": med_real["curtailment_fraction"],
            "loss_bpd": med_real["rate_change_bbl_per_day"],
            "effective_charge_bpd": med_real["effective_crude_charge_bbl_per_day"],
            "ulsd_otif_pct": med_real["expected_ulsd_otif_pct"],
            "ulsd_penalty_usd": med_real["expected_ulsd_customer_penalty_usd"],
            "all_product_penalty_usd": med_real["expected_all_product_customer_penalty_usd"],
            "margin_effect_usd": med_real["margin_effect_usd"],
            "term03_truck_outage_days": med_real["term03_truck_outage_days"],
        },
        "severe_realization": {
            "curtailment_frac": round(float(sev_real["curtailment_fraction"]), 6),
            "loss_bpd": sev_real["rate_change_bbl_per_day"],
            "effective_charge_bpd": sev_real["effective_crude_charge_bbl_per_day"],
            "ulsd_otif_pct": sev_real["expected_ulsd_otif_pct"],
            "ulsd_penalty_usd": sev_real["expected_ulsd_customer_penalty_usd"],
            "all_product_penalty_usd": sev_real["expected_all_product_customer_penalty_usd"],
            "margin_effect_usd": sev_real["margin_effect_usd"],
            "term03_truck_outage_days": sev_real["term03_truck_outage_days"],
            "term02_marine_outage_days": sev_real["term02_marine_outage_days"],
        },
        "uc4_modes": uc4_modes,
    }

    # Live ADR-0079 Unit 5A Turnaround LP outage proxy
    lp_u5a_base = _solve_lp(PlanningLPInputs(case_id="U5A-BASE", branch_id="tar-5a"))
    lp_u5a_outage = _solve_lp(
        PlanningLPInputs(case_id="U5A-OUTAGE", branch_id="tar-5a", demand_ulsd_max_bpd=17200.0)
    )
    u5a_base_margin = round(float(lp_u5a_base["margin_usd_per_day"]), 2)
    u5a_outage_margin = round(float(lp_u5a_outage["margin_usd_per_day"]), 2)
    unit_5a_turnaround = {
        "unit_id": "5A",
        "unit_name": "Diesel Hydrotreater",
        "capacity_bpsd": 60000.0,
        "flow_tag": "REFA.DHT.FI_5101.PV",
        "sor_wabt_c": 335.0,
        "eor_wabt_c": 385.0,
        "aging_rate_c_per_1000h": 1.80,
        "current_wabt_c_m11": months[10]["aging"]["unit_5a_wabt_c"],
        "current_wabt_c_m12": months[11]["aging"]["unit_5a_wabt_c"],
        "baseline_lp_margin_usd_per_day": u5a_base_margin,
        "ulsd_cap_outage_proxy_usd_per_day": u5a_outage_margin,
        "daily_outage_margin_delta_usd": round(u5a_base_margin - u5a_outage_margin, 2),
        "turnaround_id": "TAR-5A-2028",
    }

    snapshot = {
        "schema_version": "1.0.0",
        "corpus_version": CORPUS_VERSION,
        "seed": CORPUS_SEED,
        "facility_id": design_basis["facility_id"],
        "facility_name": design_basis["facility_name"],
        "nominal_crude_charge_bpd": float(design_basis["crude_slate"]["nominal_charge_bbl_per_day"]),
        "max_crude_charge_bpd": float(design_basis["crude_slate"]["max_charge_bbl_per_day"]),
        "min_crude_charge_bpd": float(design_basis["crude_slate"]["min_charge_bbl_per_day"]),
        "unit_ids": [u["id"] for u in units],
        "tank_ids": [t["id"] for t in tanks],
        "terminal_ids": [t["id"] for t in terminals],
        "terminals": terminals,
        "customer_ids": [c["id"] for c in customers],
        "customers": customers,
        "ot_tag_ids": ot_tag_ids,
        "registered_epm_kpis": kpi_names,
        "registered_epm_data_products": data_products,
        "months": months,
        "scenario_a": scenario_a,
        "scenario_b": scenario_b,
        "scenario_c": scenario_c,
        "unit_5a_turnaround": unit_5a_turnaround,
    }
    if use_constrained_lp:
        assert utility_basis_provenance is not None and utility_basis_source is not None
        snapshot["lp_solver_mode"] = "CONSTRAINED_PLANNING_LP"
        snapshot["utility_basis_provenance"] = utility_basis_provenance
        snapshot["utility_basis_source"] = utility_basis_source
    snapshot["alignment_digest_sha256"] = canonical_json_sha256(snapshot)
    return snapshot


if __name__ == "__main__":
    snap = build_world_alignment_snapshot()
    print(
        json.dumps(
            {
                "alignment_digest_sha256": snap["alignment_digest_sha256"],
                "months": len(snap["months"]),
                "m01_pi_orig": snap["months"][0]["economics_usd_per_day"]["pi_orig_plan"],
                "m12_wabt_c": snap["months"][-1]["aging"]["unit_5a_wabt_c"],
                "scn_a_derated_bpd": snap["scenario_a"]["derated_hcu_cap_bpd"],
                "scn_b_mass_kg": snap["scenario_b"]["mass_kg"],
                "scn_c_pymc_loss_bpd": snap["scenario_c"]["pymc_median_loss_bpd"],
                "u5a_delta_usd": snap["unit_5a_turnaround"]["daily_outage_margin_delta_usd"],
            },
            indent=2,
        )
    )
