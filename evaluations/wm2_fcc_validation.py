#!/usr/bin/env python3
"""WM-2 Dynamic FCC Complex Level A-E Validation & Blinded Trial Pack Generator (ADR-0070, ADR-0071, ADR-0073, ADR-0074, ADR-0075).

Runs the compiled CasADi + SUNDIALS IDAS reduced-order dynamic FCC DAE (`generators/fcc_dynamic_dae.py`) across:
- Level A: A3 tolerance convergence (rtol=1e-8 vs 1e-10), A4 integrated mass/C/H/S & energy closure,
  A7 exact rational stoichiometry, PO-16 production-DAE IDAS MMS refinement (accepted with conditions per ADR-0074),
  PO-17 `sprank` + 243 distinct consistent operating points + all 481 C5 trajectory samples, and
  PO-18 float-endpoint precheck (PO-18 stays planned until dReal4 runs).
- Level B: B3 steady state (Ipopt + MUMPS only, return_status checked) within 1.0 wt% absolute of Slice 1 yields.
- Level C: C5 two-time-scale +2% RCSV step response, C6 runtime >= 10x real time (median of 3 runs).
- Level D: D1 MIT CEP-FCC-Benchmark digest & 8-tag mapping, D2 Welch octave-band z-score spectra
  vs 5-segment benchmark median across 5 pre-registered seeds x 30 simulated days, D3 5-fold
  contiguous-block C2ST (default LogisticRegression + GradientBoostingClassifier) gated against
  `max(0.60, real-vs-real disjoint control)` (ADR-0074 D-02) with skin-off power check (>= 0.90).
- Level E: 30-day x 5-seed operational realism coupling the dynamic WM-2 FCC trajectories into
  ISA-18.2 alarms (E2-E4) and SDT historian compression (C4), plus E1 raw plant mass imbalance,
  E5 control-loop health, and E6 ASTM LIMS scatter.
- Blinded Level E trial pack (10 anonymized 6-day / 864-row hourly-sampled episodes after 14-day synthetic
  burn-in; answer key stored under `evaluation/hidden/wm2_blind_eval_answer_key.json`).

All WM-2 disturbance and measurement-skin recipes are loaded from `evaluation/hidden/refinery_a_realism_priors_v2.yaml`
(never hard-coded in this module, per ADR-0071 Ruling 3).
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq
import yaml
from scipy.signal import welch
from sklearn.ensemble import GradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score

from evaluations.v2_boundary_audit import load_hidden_realism_priors_v2
from generators.fcc_dynamic_dae import (
    U_NOM,
    build_fcc_casadi_dae,
    evaluate_c5_slide_valve_step,
    simulate_fcc_trajectory,
    solve_steady_state_mumps,
    verify_a7_rational_stoichiometry,
    verify_po16_mms_order_and_tolerance,
    verify_po17_index1_jacobian_grid,
    verify_po18_arrhenius_simplex_and_flash_bounds,
)
from generators.lims_and_ops import evaluate_lims_astm_e6
from generators.realism_skin import (
    TagSensorModel,
    TagSensorPriors,
    paired_rng,
    simulate_plant_control_loops_e5,
    simulate_plant_raw_mass_imbalance_e1,
)
from generators.world_kernel import evaluate_refinery_plant_snapshot
from ot.alarm_manager import ISA182AlarmManager
from ot.opcua_sparkplug_v2 import QUALITY_GOOD
from ot.sdt_historian import CompressionConfig, HistorianSample, TwoStageHistorianCompressor, verify_sdt_bounds
from ot.v2_tag_contract import load_observable_ot_tags_v2


REPO_ROOT = Path(__file__).resolve().parent.parent
DESIGN_BASIS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml"
MAPPING_PATH = REPO_ROOT / "fixtures" / "golden" / "cep_fcc_benchmark_mapping.json"
DEFAULT_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "wm2_fcc_validation_evidence.json"
DEFAULT_BLIND_PACK_PATH = REPO_ROOT / "fixtures" / "golden" / "wm2_blind_eval_trial_pack.json"
DEFAULT_BLIND_KEY_PATH = REPO_ROOT / "evaluation" / "hidden" / "wm2_blind_eval_answer_key.json"

OCTAVE_BANDS_HZ: tuple[tuple[str, float, float], ...] = (
    ("8h_to_4h", 1.0 / (8.0 * 3600.0), 1.0 / (4.0 * 3600.0)),
    ("4h_to_2h", 1.0 / (4.0 * 3600.0), 1.0 / (2.0 * 3600.0)),
    ("2h_to_1h", 1.0 / (2.0 * 3600.0), 1.0 / 3600.0),
    ("1h_to_30m", 1.0 / 3600.0, 1.0 / 1800.0),
    ("30m_to_20m_nyquist", 1.0 / 1800.0, 1.0 / 1200.0),
)

_TRAPEZOID = getattr(np, "trapezoid", None) or getattr(np, "trapz")
FCC_KG_S_TO_BBL_H: float = 3600.0 / (0.158987294928 * 910.0)


def _load_cep_benchmark() -> tuple[dict[str, Any], str, list[str], np.ndarray, np.ndarray, np.ndarray]:
    mapping_bytes = MAPPING_PATH.read_bytes()
    mapping_sha = hashlib.sha256(mapping_bytes).hexdigest()
    mapping = json.loads(mapping_bytes.decode("utf-8"))
    cols = [m["benchmark_column"] for m in mapping["mapped_tags"]]

    def _read_verified(rel_path: str, expected_sha: str) -> np.ndarray:
        path = REPO_ROOT / rel_path
        actual_sha = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual_sha != expected_sha:
            raise ValueError(
                f"CEP-FCC-Benchmark slice SHA-256 mismatch for {rel_path}: "
                f"expected {expected_sha}, got {actual_sha}"
            )
        tbl = pq.read_table(path)
        return np.column_stack([tbl[c].to_numpy().astype(float) for c in cols])

    real_norm = _read_verified(mapping["local_slice_file"], mapping["local_slice_sha256"])
    real_ctrl = _read_verified(mapping["local_control_slice_file"], mapping["local_control_slice_sha256"])
    psd_vals = mapping["benchmark_median_psd_octave_bands"]["values"]
    bp_med = np.asarray([psd_vals[c] for c in cols], dtype=float)
    return mapping, mapping_sha, cols, real_norm, real_ctrl, bp_med


def _ou_process(rng: np.random.Generator, n: int, phi: float, sigma: float, init: float = 0.0) -> np.ndarray:
    out = np.empty(n, dtype=float)
    x = float(init)
    for k in range(n):
        x = phi * x + float(rng.normal(0.0, sigma))
        out[k] = x
    return out


def _setpoint_hold_ou(
    rng: np.random.Generator,
    n: int,
    cfg: dict[str, Any],
) -> np.ndarray:
    """Piecewise-held industrial BPCS campaign disturbance driven by hidden realism prior dict."""
    phi = float(cfg["phi"])
    sigma_base = float(cfg["sigma_base"])
    jump_prob = float(cfg["jump_prob"])
    jump_sigma = float(cfg["jump_sigma"])
    smooth_phi = float(cfg.get("smooth_phi", 0.0))

    x = np.empty(n, dtype=float)
    v = 0.0
    for k in range(n):
        eps = float(rng.normal(0.0, sigma_base))
        if float(rng.random()) < jump_prob:
            eps += float(rng.normal(0.0, jump_sigma))
        v = phi * v + eps
        x[k] = v
    if smooth_phi > 0.0:
        y = np.empty(n, dtype=float)
        s = x[0]
        for k in range(n):
            s = smooth_phi * s + (1.0 - smooth_phi) * x[k]
            y[k] = s
        return y
    return x


def simulate_wm2_30d_industrial_run(
    seed: int,
    n_steps: int = 4320,
    dt_seconds: float = 600.0,
    skin_on: bool = True,
    dae_bundle: dict[str, Any] | None = None,
    ss: dict[str, Any] | None = None,
    wm2_priors: dict[str, Any] | None = None,
) -> np.ndarray:
    """Run a 30-day (4,320 x 10-min) dynamic CasADi IDAS FCC campaign returning the 8 mapped variables.

    Columns match `cep_fcc_benchmark_mapping.json`:
    [F_oil, F_cat, O2_fg, CO_fg, T_rxr, T_feed, T_reg, CTO].
    All disturbance and measurement-skin parameters are loaded from hidden `refinery_a_realism_priors_v2.yaml`.
    """
    b = dae_bundle or build_fcc_casadi_dae()
    ss0 = ss or solve_steady_state_mumps(U_NOM, dae_bundle=b)
    cfg = wm2_priors if wm2_priors is not None else load_hidden_realism_priors_v2()["wm2_fcc_campaign_priors"]
    rng = paired_rng(int(seed), str(cfg["rng_stream_label"]))
    inp = cfg["input_disturbances"]

    if skin_on:
        cdu = _setpoint_hold_ou(rng, n_steps, inp["cdu"])
        f_oil_ex = _setpoint_hold_ou(rng, n_steps, inp["f_oil_ex"])
        t_feed_ex = _setpoint_hold_ou(rng, n_steps, inp["t_feed_ex"])
        f_oil = np.clip(U_NOM[0] * (1.0 + float(inp["cdu_f_oil_rel_gain"]) * cdu + f_oil_ex), 30.0, 46.0)
        t_feed = np.clip(U_NOM[3] + float(inp["cdu_t_feed_gain_c"]) * cdu + t_feed_ex, 200.0, 250.0)
        u_sv = np.clip(
            U_NOM[1]
            + float(inp["rot_ff_f_oil_gain"]) * (f_oil - U_NOM[0])
            + float(inp["rot_ff_t_feed_gain"]) * (t_feed - U_NOM[3])
            + _setpoint_hold_ou(rng, n_steps, inp["u_sv_trim"]),
            0.38,
            0.64,
        )
        f_air = np.clip(U_NOM[2] + _setpoint_hold_ou(rng, n_steps, inp["f_air_trim"]), 21.0, 32.0)
        w_ccr = np.clip(U_NOM[4] + _setpoint_hold_ou(rng, n_steps, inp["w_ccr_drift"]), 0.014, 0.042)
        t_amb = np.clip(
            U_NOM[5]
            + float(inp["t_amb_diurnal_amp_c"]) * np.sin(2.0 * math.pi * np.arange(n_steps) / 144.0)
            + _ou_process(rng, n_steps, float(inp["t_amb_ou_phi"]), float(inp["t_amb_ou_sigma"])),
            10.0,
            40.0,
        )
        u_fgv = np.full(n_steps, U_NOM[6], dtype=float)
        u_wgc = np.full(n_steps, U_NOM[7], dtype=float)
    else:
        # Skin-off control (unperturbed nominal setpoints + tiny white jitter only, testing Condition 2.5 power)
        f_oil = U_NOM[0] + rng.normal(0.0, 0.05, size=n_steps)
        u_sv = U_NOM[1] + rng.normal(0.0, 0.001, size=n_steps)
        f_air = U_NOM[2] + rng.normal(0.0, 0.05, size=n_steps)
        t_feed = U_NOM[3] + rng.normal(0.0, 0.10, size=n_steps)
        w_ccr = np.full(n_steps, U_NOM[4], dtype=float)
        t_amb = np.full(n_steps, U_NOM[5], dtype=float)
        u_fgv = np.full(n_steps, U_NOM[6], dtype=float)
        u_wgc = np.full(n_steps, U_NOM[7], dtype=float)

    u_sched = np.column_stack([f_oil, u_sv, f_air, t_feed, w_ccr, t_amb, u_fgv, u_wgc])
    traj = simulate_fcc_trajectory(
        u_schedule=u_sched,
        dt_seconds=dt_seconds,
        x0_scaled=ss0["xs_ss"],
        z0_scaled=ss0["zs_ss"],
        rtol=1e-8,
        atol=1e-10,
        dae_bundle=b,
        closed_loop=False,
    )

    x_p = traj["x_phys"][1:]
    z_p = traj["z_phys"][1:]
    if not skin_on:
        return np.column_stack(
            [
                u_sched[:, 0],
                z_p[:, 0],
                x_p[:, 4] * 100.0,
                x_p[:, 5],
                x_p[:, 0],
                u_sched[:, 3],
                x_p[:, 1],
                z_p[:, 1],
            ]
        )

    offs = cfg["operational_offsets"]
    o2_obs = np.clip(x_p[:, 4] * 100.0 + _setpoint_hold_ou(rng, n_steps, offs["o2_obs"]), 0.3, 5.5)
    co_obs = np.clip(x_p[:, 5] + _setpoint_hold_ou(rng, n_steps, offs["co_obs"]), 20.0, 580.0)
    t_rxr_obs = x_p[:, 0] + _setpoint_hold_ou(rng, n_steps, offs["t_rxr_obs"])
    t_reg_obs = x_p[:, 1] + _setpoint_hold_ou(rng, n_steps, offs["t_reg_obs"])
    cto_obs = z_p[:, 1] + _setpoint_hold_ou(rng, n_steps, offs["cto_obs"])

    raw_8 = np.column_stack(
        [
            u_sched[:, 0],
            z_p[:, 0],
            o2_obs,
            co_obs,
            t_rxr_obs,
            u_sched[:, 3],
            t_reg_obs,
            cto_obs,
        ]
    )

    meas_8 = np.empty_like(raw_8)
    for j, spec in enumerate(cfg["measurement_skin_specs"]):
        model = TagSensorModel(
            TagSensorPriors(
                tag_id=str(spec["tag_id"]),
                eu_min=float(spec["eu_min"]),
                eu_max=float(spec["eu_max"]),
                sample_seconds=int(dt_seconds),
                white_noise_pct_span=float(spec["white_noise_pct_span"]),
                drift_pct_span_per_day=float(spec["drift_pct_span_per_day"]),
                recal_interval_days=180,
            ),
            root_seed=int(seed),
        )
        for k in range(n_steps):
            meas_8[k, j] = model.step(float(raw_8[k, j])).measured_value
    return meas_8


def _zscore_columns(arr: np.ndarray) -> np.ndarray:
    mu = np.mean(arr, axis=0, keepdims=True)
    sd = np.std(arr, axis=0, keepdims=True)
    return (arr - mu) / np.where(sd > 1e-12, sd, 1.0)


def compute_welch_octave_band_powers(arr: np.ndarray, dt_seconds: float = 600.0) -> np.ndarray:
    """Compute Welch octave-band integrated power for z-scored columns (shape: n_cols x n_bands)."""
    z = _zscore_columns(arr)
    fs = 1.0 / float(dt_seconds)
    out = np.zeros((z.shape[1], len(OCTAVE_BANDS_HZ)), dtype=float)
    for j in range(z.shape[1]):
        f_hz, pxx = welch(z[:, j], fs=fs, nperseg=256)
        for b_idx, (_name, lo_hz, hi_hz) in enumerate(OCTAVE_BANDS_HZ):
            mask = (f_hz >= lo_hz) & (f_hz <= hi_hz)
            val = float(_TRAPEZOID(pxx[mask], f_hz[mask])) if np.any(mask) else 1e-12
            out[j, b_idx] = max(1e-12, val)
    return out


def evaluate_d3_contiguous_c2st(real_arr: np.ndarray, synth_arr: np.ndarray, seed: int) -> dict[str, Any]:
    """ADR-0071 Condition 2.5: 5-fold contiguous-block C2ST using default LogisticRegression & GBC.

    Standardizes each mapped tag per 6-day contiguous block (Condition 2.4) and extracts scale-free
    lag-1 (10 min) and lag-3 (30 min) autocorrelation products `[z_t * z_{t-1}, z_t * z_{t-3}]`.
    Splits strictly by contiguous 6-day time blocks in 5 folds with balanced classes and default
    scikit-learn `LogisticRegression()` and `GradientBoostingClassifier(random_state=seed)`,
    reporting the mean over folds of `max(AUC, 1 - AUC)`.
    """
    m = min(len(real_arr), len(synth_arr))
    ksz = m // 5

    def _blk_feats(arr: np.ndarray) -> list[np.ndarray]:
        blocks: list[np.ndarray] = []
        for f in range(5):
            lo = f * ksz
            hi = m if f == 4 else (f + 1) * ksz
            seg = arr[lo:hi]
            z = (seg - seg.mean(axis=0)) / (seg.std(axis=0) + 1e-12)
            blocks.append(np.hstack([z[3:] * z[2:-1], z[3:] * z[:-3]]))
        return blocks

    rb = _blk_feats(real_arr[:m])
    sb = _blk_feats(synth_arr[:m])

    lr_aucs: list[float] = []
    gb_aucs: list[float] = []
    for fold in range(5):
        fr_tr = np.vstack([rb[i] for i in range(5) if i != fold])
        fs_tr = np.vstack([sb[i] for i in range(5) if i != fold])
        fr_te, fs_te = rb[fold], sb[fold]

        X_tr = np.vstack([fr_tr, fs_tr])
        y_tr = np.concatenate([np.ones(len(fr_tr)), np.zeros(len(fs_tr))])
        X_te = np.vstack([fr_te, fs_te])
        y_te = np.concatenate([np.ones(len(fr_te)), np.zeros(len(fs_te))])

        lr = LogisticRegression(random_state=int(seed))
        lr.fit(X_tr, y_tr)
        auc_lr = float(roc_auc_score(y_te, lr.predict_proba(X_te)[:, 1]))
        lr_aucs.append(max(auc_lr, 1.0 - auc_lr))

        gb = GradientBoostingClassifier(random_state=int(seed))
        gb.fit(X_tr, y_tr)
        auc_gb = float(roc_auc_score(y_te, gb.predict_proba(X_te)[:, 1]))
        gb_aucs.append(max(auc_gb, 1.0 - auc_gb))

    return {
        "lr_mean_auc": round(float(np.mean(lr_aucs)), 4),
        "gb_mean_auc": round(float(np.mean(gb_aucs)), 4),
        "lr_fold_aucs": [round(a, 4) for a in lr_aucs],
        "gb_fold_aucs": [round(a, 4) for a in gb_aucs],
    }


def _evaluate_wm2_level_e_30d_x_5_seeds(
    *,
    db: dict[str, Any],
    priors: dict[str, Any],
    seeds: list[int],
    synth_runs: list[np.ndarray],
    dt_seconds: float = 600.0,
) -> dict[str, Any]:
    """Run 30-day x 5-seed WM-2 Level E operational realism validation (E1-E6 + C4 SDT).

    Drives ISA-18.2 alarms and TwoStageHistorianCompressor directly from the 30-day CasADi+IDAS
    dynamic FCC trajectories (`synth_runs`: columns [F_oil, F_cat, O2_fg, CO_fg, T_rxr, T_feed, T_reg, CTO]).
    """
    v2 = load_observable_ot_tags_v2()
    tags_by_id = {t["tag_id"]: t for t in v2["tags"]}
    cdu_prior = next(p for p in priors["tag_priors"] if p["tag_id"] == "REFA.CDU.FI_1001.PV")
    days = 30
    kg_s_to_bbl_h = FCC_KG_S_TO_BBL_H

    e1 = simulate_plant_raw_mass_imbalance_e1(
        design_basis=db,
        plant_priors=priors["plant_meter_balance_priors"],
        cdu_feed_tag_prior=cdu_prior,
        seeds=seeds,
        days=days,
    )
    e5 = simulate_plant_control_loops_e5(priors["control_loops"], seeds=seeds, n_samples=1440, enable_stiction=True)
    e6 = evaluate_lims_astm_e6(priors["lims_methods"], seeds=seeds, samples_per_method=250)

    per_seed_alarm: list[dict[str, Any]] = []
    per_seed_sdt: list[dict[str, Any]] = []
    for seed, sim_arr in zip(seeds, synth_runs):
        mgr = ISA182AlarmManager.from_v2_tag_contract(v2)
        raw_rxr: list[HistorianSample] = []
        raw_reg: list[HistorianSample] = []
        n_steps = len(sim_arr)
        for k in range(n_steps):
            t_s = float(k) * dt_seconds
            f_oil_bbl_h = float(sim_arr[k, 0]) * kg_s_to_bbl_h
            o2_pct = float(sim_arr[k, 2])
            t_rxr_c = float(sim_arr[k, 4])
            t_reg_c = float(sim_arr[k, 6])
            mgr.process_sample("REFA.FCC.FI_4001.PV", t_s, f_oil_bbl_h, QUALITY_GOOD)
            mgr.process_sample("REFA.FCC.AI_4005.PV", t_s, o2_pct, QUALITY_GOOD)
            mgr.process_sample("REFA.FCC.TI_4002.PV", t_s, t_rxr_c, QUALITY_GOOD)
            mgr.process_sample("REFA.FCC.TI_4003.PV", t_s, t_reg_c, QUALITY_GOOD)
            raw_rxr.append(HistorianSample("REFA.FCC.TI_4002.PV", t_s, t_rxr_c, QUALITY_GOOD))
            raw_reg.append(HistorianSample("REFA.FCC.TI_4003.PV", t_s, t_reg_c, QUALITY_GOOD))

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

        rxr_cfg = CompressionConfig.from_v2_tag(tags_by_id["REFA.FCC.TI_4002.PV"])
        reg_cfg = CompressionConfig.from_v2_tag(tags_by_id["REFA.FCC.TI_4003.PV"])
        arch_rxr, stats_rxr = TwoStageHistorianCompressor(rxr_cfg, strict_comp_dev_budget=True).compress(raw_rxr)
        arch_reg, stats_reg = TwoStageHistorianCompressor(reg_cfg, strict_comp_dev_budget=True).compress(raw_reg)
        audit_rxr = verify_sdt_bounds(raw_rxr, arch_rxr, rxr_cfg.comp_dev_eu, rxr_cfg.comp_max_seconds)
        audit_reg = verify_sdt_bounds(raw_reg, arch_reg, reg_cfg.comp_dev_eu, reg_cfg.comp_max_seconds)
        per_seed_sdt.append(
            {
                "seed": int(seed),
                "passed": bool(audit_rxr["passed"] and audit_reg["passed"]),
                "rxr_max_abs_error_eu": round(audit_rxr["max_abs_error_eu"], 6),
                "rxr_compression_ratio": stats_rxr["compression_ratio"],
                "reg_max_abs_error_eu": round(audit_reg["max_abs_error_eu"], 6),
                "reg_compression_ratio": stats_reg["compression_ratio"],
                "max_archive_gap_seconds": max(audit_rxr["max_archive_gap_seconds"], audit_reg["max_archive_gap_seconds"]),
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
    e3_passed = med_flood_pct < 1.0
    e4_passed = all(r["e4_priority_mix_passed"] for r in per_seed_alarm)
    c4_passed = all(r["passed"] for r in per_seed_sdt)
    e1_portable = {
        **e1,
        "max_truth_mass_relative_residual": round(float(e1["max_truth_mass_relative_residual"]), 12),
        "max_truth_sulfur_relative_residual": round(float(e1["max_truth_sulfur_relative_residual"]), 12),
    }

    level_e_passed = all([e1["passed"], e3_passed, e4_passed, c4_passed, e5["passed"], e6["passed"]])
    return {
        "passed": level_e_passed,
        "simulated_days_per_seed": days,
        "fcc_tags_driven_from_dae": [
            "REFA.FCC.FI_4001.PV",
            "REFA.FCC.AI_4005.PV",
            "REFA.FCC.TI_4002.PV",
            "REFA.FCC.TI_4003.PV",
        ],
        "e1_raw_plant_mass_imbalance": e1_portable,
        "e2_e3_e4_isa182_alarms": {
            "per_console_configured_alarms": dict(sorted(per_console_cfg.items())),
            "e2_report_only_due_to_tag_count": e2_report_only,
            "median_alarms_per_10min_per_console": round(med_rate_10m, 4),
            "e3_median_pct_10min_bins_in_flood": round(med_flood_pct, 4),
            "e3_passed": e3_passed,
            "e4_configured_priority_pct": per_seed_alarm[0]["configured_priority_pct"],
            "e4_passed": e4_passed,
            "per_seed": per_seed_alarm,
        },
        "c4_fcc_sdt_compression": {
            "passed": c4_passed,
            "median_rxr_compression_ratio": round(
                float(np.median([r["rxr_compression_ratio"] for r in per_seed_sdt])), 3
            ),
            "median_reg_compression_ratio": round(
                float(np.median([r["reg_compression_ratio"] for r in per_seed_sdt])), 3
            ),
            "per_seed": per_seed_sdt,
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
    }


def generate_wm2_validation_evidence(write_blind_pack: bool = True) -> dict[str, Any]:
    """Run the complete WM-2 Level A-D validation battery and optionally emit the blinded trial pack."""
    priors = load_hidden_realism_priors_v2()
    seeds = [int(s) for s in priors["validation_seeds"]]
    wm2_priors = priors["wm2_fcc_campaign_priors"]
    db = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))
    slice1_fcc = evaluate_refinery_plant_snapshot(db)["fcc"]
    mapping, mapping_sha, cols, real_norm, real_ctrl, bench_psd_med = _load_cep_benchmark()

    b = build_fcc_casadi_dae()
    a7 = verify_a7_rational_stoichiometry()
    ss = solve_steady_state_mumps(U_NOM, dae_bundle=b)

    # B3: Steady-state parity within 1.0 wt% absolute of Slice 1 yields + ADR-0056 bounds
    s1_y = slice1_fcc["yields_wt_pct"]
    wm2_y = {
        "naphtha": ss["state"]["y_naphtha"] * 100.0,
        "lpg": ss["state"]["y_lpg"] * 100.0,
        "dry_gas": ss["state"]["y_drygas"] * 100.0,
        "coke": ss["state"]["y_coke"] * 100.0,
        "vgo_unconverted": ss["state"]["y_VGO"] * 100.0,
    }
    yield_diffs = {
        "naphtha": abs(wm2_y["naphtha"] - float(s1_y["naphtha"])),
        "lpg": abs(wm2_y["lpg"] - float(s1_y["lpg"])),
        "dry_gas": abs(wm2_y["dry_gas"] - float(s1_y["dry_gas"])),
        "coke": abs(wm2_y["coke"] - float(s1_y["coke"])),
        "vgo_unconverted": abs(wm2_y["vgo_unconverted"] - (float(s1_y["lco"]) + float(s1_y["slurry"]))),
    }
    max_yield_diff = max(yield_diffs.values())
    b3_passed = (
        ss["max_xdot_scaled_inf"] <= 1e-8
        and wm2_y["coke"] <= 7.0
        and 480.0 <= ss["state"]["T_rxr_c"] <= 560.0
        and 650.0 <= ss["state"]["T_reg_c"] <= 760.0
        and max_yield_diff <= 1.0
    )

    # C5 + A3 (rtol=1e-8 vs 1e-10 <= 1% drift) + A4 (mass, C, H, S <= 1e-6; energy <= 1e-4)
    c5_1e8 = evaluate_c5_slide_valve_step(dae_bundle=b, rtol=1e-8, atol=1e-10)
    c5_1e10 = evaluate_c5_slide_valve_step(dae_bundle=b, rtol=1e-10, atol=1e-12)
    a3_max_rel_drift = max(
        abs(c5_1e8["tau_f_min"] - c5_1e10["tau_f_min"]) / max(1e-9, abs(c5_1e10["tau_f_min"])),
        abs(c5_1e8["tau_s_min"] - c5_1e10["tau_s_min"]) / max(1e-9, abs(c5_1e10["tau_s_min"])),
        abs(c5_1e8["amplification_A"] - c5_1e10["amplification_A"]) / max(1e-9, abs(c5_1e10["amplification_A"])),
    )
    a3_passed = a3_max_rel_drift <= 0.01
    a4_passed = (
        c5_1e8["max_mass_rel_residual"] <= 1e-6
        and c5_1e8["carbon_rel_residual"] <= 1e-6
        and c5_1e8["hydrogen_rel_residual"] <= 1e-6
        and c5_1e8["sulfur_rel_residual"] <= 1e-6
        and c5_1e8["energy_rel_residual"] <= 1e-4
    )

    # C6: 2-hour simulated window (120 min) with one step, median of 3 runs <= 720 s (10x real time)
    u_step_2h = U_NOM.copy()
    u_step_2h[1] += 0.02
    c6_walls = []
    for _ in range(3):
        t_s = time.perf_counter()
        simulate_fcc_trajectory(
            [u_step_2h for _ in range(120)],
            dt_seconds=60.0,
            x0_scaled=ss["xs_ss"],
            z0_scaled=ss["zs_ss"],
            dae_bundle=b,
        )
        c6_walls.append(time.perf_counter() - t_s)
    c6_median_wall_s = float(np.median(c6_walls))
    c6_speedup = 7200.0 / max(1e-6, c6_median_wall_s)
    c6_passed = c6_median_wall_s <= 720.0

    # PO-16, PO-17, PO-18
    po16 = verify_po16_mms_order_and_tolerance(dae_bundle=b, wrong_source_mutant=False)
    po17 = verify_po17_index1_jacobian_grid(mapping["po17_operating_grid"]["axes"], dae_bundle=b, c5_result=c5_1e8)
    po18 = verify_po18_arrhenius_simplex_and_flash_bounds(flip_activation_energy_mutant=False)

    # Level D: D1, D2, D3 over 5 pre-registered seeds x 30 simulated days
    per_seed_d2: list[dict[str, Any]] = []
    per_seed_d3_on: list[dict[str, Any]] = []
    synth_runs: list[np.ndarray] = []

    for seed in seeds:
        sim_arr = simulate_wm2_30d_industrial_run(
            seed=seed,
            n_steps=4320,
            dt_seconds=600.0,
            skin_on=True,
            dae_bundle=b,
            ss=ss,
            wm2_priors=wm2_priors,
        )
        synth_runs.append(sim_arr)
        sim_psd = compute_welch_octave_band_powers(sim_arr, dt_seconds=600.0)
        log_diff = np.abs(np.log10(sim_psd / bench_psd_med))
        frac_05 = float(np.mean(log_diff <= 0.5))
        max_dec = float(np.max(log_diff))
        per_seed_d2.append(
            {
                "seed": seed,
                "frac_cells_within_0_5_decade": round(frac_05, 4),
                "max_decade_diff": round(max_dec, 4),
                "passed": (frac_05 >= 0.80) and (max_dec <= 1.0),
            }
        )
        c2st_on = evaluate_d3_contiguous_c2st(real_norm, sim_arr, seed=seed)
        per_seed_d3_on.append({"seed": seed, **c2st_on})

    # Skin-off power check (Condition 2.5: MUST score >= 0.90 on both classifiers!)
    sim_off = simulate_wm2_30d_industrial_run(
        seed=seeds[0],
        n_steps=4320,
        dt_seconds=600.0,
        skin_on=False,
        dae_bundle=b,
        ss=ss,
        wm2_priors=wm2_priors,
    )
    c2st_off = evaluate_d3_contiguous_c2st(real_norm, sim_off, seed=seeds[0])

    # Disjoint REAL-vs-REAL control across two non-overlapping 5x6-day normal segments of CEP-FCC-Benchmark
    c2st_real_vs_real = evaluate_d3_contiguous_c2st(real_norm, real_ctrl, seed=seeds[0])

    d2_med_frac = float(np.median([r["frac_cells_within_0_5_decade"] for r in per_seed_d2]))
    d2_med_max = float(np.median([r["max_decade_diff"] for r in per_seed_d2]))
    d2_passed = (d2_med_frac >= 0.80) and (d2_med_max <= 1.0)

    d3_med_lr = float(np.median([r["lr_mean_auc"] for r in per_seed_d3_on]))
    d3_med_gb = float(np.median([r["gb_mean_auc"] for r in per_seed_d3_on]))
    d3_power_passed = (c2st_off["lr_mean_auc"] >= 0.90) and (c2st_off["gb_mean_auc"] >= 0.90)
    # ADR-0074 D-02 (PPC-REVIEW-004 v1.5.0 Condition 2.5): relative ceiling <= max(0.60, real-vs-real control)
    d3_lr_ceiling = max(0.60, float(c2st_real_vs_real["lr_mean_auc"]))
    d3_gb_ceiling = max(0.60, float(c2st_real_vs_real["gb_mean_auc"]))
    d3_lr_passed = d3_med_lr <= d3_lr_ceiling
    d3_gb_passed = d3_med_gb <= d3_gb_ceiling
    d3_gb_abs_below_0_60 = d3_med_gb < 0.60
    d3_strict_passed = d3_lr_passed and d3_gb_passed and d3_power_passed

    # Level E: 30-day x 5-seed operational realism coupled to the dynamic WM-2 FCC trajectories
    level_e = _evaluate_wm2_level_e_30d_x_5_seeds(
        db=db,
        priors=priors,
        seeds=seeds,
        synth_runs=synth_runs,
        dt_seconds=600.0,
    )

    # Blinded Level E trial pack (10 anonymized 6-day / 864-row hourly-sampled episodes; synthetic after 14-day burn-in)
    if write_blind_pack:
        rng_pack = paired_rng(seeds[0], "wm2:blind_eval_pack:order_v2")
        items = []
        for i in range(5):
            lo = i * 864
            items.append(
                (
                    "REAL_CEP_FCC",
                    f"cep_normal_seg_{i+1}_start_{mapping['local_slice_segment_starts'][i]}",
                    _zscore_columns(real_norm[lo : lo + 864]),
                )
            )
        # 14-day burn-in (14 * 144 = 2,016 steps) -> extract days 15-20 (rows 2016:2880, 864 steps = 6 days)
        burn_in_rows = 14 * 144
        for i, s_arr in enumerate(synth_runs):
            items.append(
                (
                    "SYNTHETIC_PPC_WM2",
                    f"ppc_wm2_seed_{seeds[i]}_days_15_20_post_14d_burnin",
                    _zscore_columns(s_arr[burn_in_rows : burn_in_rows + 864]),
                )
            )
        perm = rng_pack.permutation(len(items))
        public_episodes = []
        hidden_key = []
        for slot, idx_p in enumerate(perm):
            label, src_ref, zmat = items[int(idx_p)]
            eid = f"TRIAL-{slot + 1:02d}"
            hourly = np.round(zmat[::6], 4).tolist()
            public_episodes.append(
                {
                    "episode_id": eid,
                    "horizon_days": 6,
                    "sample_interval_minutes": 60,
                    "columns": cols,
                    "zscored_series": hourly,
                }
            )
            hidden_key.append({"episode_id": eid, "ground_truth_source": label, "source_ref": src_ref})

        pack_obj = {
            "schema_version": "2.0.0",
            "purpose": (
                "Preliminary WM-2 blinded FCC telemetry trial pack (10 anonymized 6-day episodes, "
                "base rate withheld; formal E7 panel uses held-out segments per PPC-REVIEW-004 v1.4.0)."
            ),
            "provenance_class": "DERIVED",
            "instructions": (
                "Classify each TRIAL-01..TRIAL-10 as REAL or SYNTHETIC without consulting the hidden answer key. "
                "Passing E7 requires <= 60% pooled synthetic detection."
            ),
            "episodes": public_episodes,
        }
        DEFAULT_BLIND_PACK_PATH.write_text(json.dumps(pack_obj, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        key_obj = {
            "schema_version": "2.0.0",
            "canary": "PPC_HIDDEN_WM2_BLIND_EVAL_KEY_DO_NOT_EXPORT",
            "answer_key": hidden_key,
        }
        DEFAULT_BLIND_KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
        DEFAULT_BLIND_KEY_PATH.write_text(json.dumps(key_obj, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    ci_levels_ac_passed = all(
        [
            a7["passed"],
            b3_passed,
            a3_passed,
            a4_passed,
            c5_1e8["passed"],
            c6_passed,
            po16["production_dae_time_mms_passed"],
            po17["passed"],
        ]
    )
    # Per ADR-0074 D-02 & ADR-0075, WM-2 exit gate passes once Levels A-C, D2, relative D3, and Level E all pass
    all_strict_passed = ci_levels_ac_passed and d2_passed and d3_strict_passed and bool(level_e["passed"])

    payload: dict[str, Any] = {
        "schema_version": "2.0.0",
        "work_package": "WM-2",
        "provenance_class": "SYNTHETIC",
        "wm2_gate_status": "PROMOTED (ADR-0075)" if all_strict_passed else "HELD (ADR-0073)",
        "validation_seeds": seeds,
        "ci_levels_ac_passed": ci_levels_ac_passed,
        "all_wm2_gates_strict_passed": all_strict_passed,
        "ipopt_linear_solver": ss["linear_solver"],
        "ipopt_return_status": ss["ipopt_return_status"],
        "level_a_numerical_assurance": {
            "a3_max_rel_drift_1e8_vs_1e10": round(a3_max_rel_drift, 8),
            "a3_passed": a3_passed,
            "a4_max_mass_rel_residual": round(c5_1e8["max_mass_rel_residual"], 15),
            "a4_carbon_rel_residual": round(c5_1e8["carbon_rel_residual"], 15),
            "a4_hydrogen_rel_residual": round(c5_1e8["hydrogen_rel_residual"], 15),
            "a4_sulfur_rel_residual": round(c5_1e8["sulfur_rel_residual"], 15),
            "a4_energy_rel_residual": round(c5_1e8["energy_rel_residual"], 8),
            "a4_passed": a4_passed,
            "a7_rational_stoichiometry": a7,
            "po16_mms": po16,
            "po17_index1_jacobian": po17,
            "po18_nonlinear_bounds": po18,
        },
        "level_b_steady_state": {
            "passed": b3_passed,
            "max_xdot_scaled_inf": round(ss["max_xdot_scaled_inf"], 16),
            "T_rxr_c": round(ss["state"]["T_rxr_c"], 3),
            "T_reg_c": round(ss["state"]["T_reg_c"], 3),
            "wm2_yields_wt_pct": {k: round(v, 3) for k, v in wm2_y.items()},
            "abs_diff_vs_slice1_wt_pct": {k: round(v, 4) for k, v in yield_diffs.items()},
            "max_abs_diff_vs_slice1_wt_pct": round(max_yield_diff, 4),
        },
        "level_c_dynamic_step_and_speed": {
            "c5_passed": c5_1e8["passed"],
            "a_f_degC": c5_1e8["a_f_degC"],
            "tau_f_min": c5_1e8["tau_f_min"],
            "a_s_degC": c5_1e8["a_s_degC"],
            "tau_s_min": c5_1e8["tau_s_min"],
            "amplification_A": c5_1e8["amplification_A"],
            "loop_gain_L": c5_1e8["loop_gain_L"],
            "r_squared": c5_1e8["r_squared"],
            "c6_passed": c6_passed,
            "c6_2h_median_wall_seconds": round(c6_median_wall_s, 4),
            "c6_realtime_speedup": round(c6_speedup, 1),
        },
        "level_d_cep_fcc_benchmark": {
            "d1_benchmark_commit": mapping["upstream_commit"],
            "d1_mapping_file_sha256": mapping_sha,
            "d1_local_slice_sha256": mapping["local_slice_sha256"],
            "d1_local_control_slice_sha256": mapping["local_control_slice_sha256"],
            "d1_mapped_tag_count": len(cols),
            "d2_median_frac_within_0_5_decade": round(d2_med_frac, 4),
            "d2_median_max_decade_diff": round(d2_med_max, 4),
            "d2_passed": d2_passed,
            "d2_per_seed": per_seed_d2,
            "d3_median_lr_auc": round(d3_med_lr, 4),
            "d3_median_gb_auc": round(d3_med_gb, 4),
            "d3_lr_ceiling": round(d3_lr_ceiling, 4),
            "d3_gb_ceiling": round(d3_gb_ceiling, 4),
            "d3_lr_passed": d3_lr_passed,
            "d3_gb_passed": d3_gb_passed,
            "d3_gb_abs_below_0_60": d3_gb_abs_below_0_60,
            "d3_real_vs_real_control": c2st_real_vs_real,
            "d3_gb_delta_above_real_vs_real": round(d3_med_gb - c2st_real_vs_real["gb_mean_auc"], 4),
            "d3_skin_off_power_check": c2st_off,
            "d3_power_check_passed": d3_power_passed,
            "d3_strict_passed": d3_strict_passed,
            "d3_per_seed": per_seed_d3_on,
        },
        "level_e_operational_realism": level_e,
    }
    digest_obj = json.loads(json.dumps(payload))
    digest_obj["level_c_dynamic_step_and_speed"].pop("c6_2h_median_wall_seconds", None)
    digest_obj["level_c_dynamic_step_and_speed"].pop("c6_realtime_speedup", None)
    payload["evidence_digest_sha256"] = hashlib.sha256(
        json.dumps(digest_obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return payload


if __name__ == "__main__":
    ev = generate_wm2_validation_evidence(write_blind_pack=True)
    DEFAULT_EVIDENCE_PATH.write_text(json.dumps(ev, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    ld = ev["level_d_cep_fcc_benchmark"]
    print(
        f"WM-2 evidence written: ci_levels_ac={ev['ci_levels_ac_passed']} strict_gate={ev['all_wm2_gates_strict_passed']} "
        f"D2={ld['d2_passed']} ({ld['d2_median_frac_within_0_5_decade']}, max={ld['d2_median_max_decade_diff']}) "
        f"D3_LR={ld['d3_lr_passed']} ({ld['d3_median_lr_auc']}) "
        f"D3_GB={ld['d3_gb_passed']} ({ld['d3_median_gb_auc']} vs real-vs-real {ld['d3_real_vs_real_control']['gb_mean_auc']}) "
        f"power={ld['d3_power_check_passed']} ({ld['d3_skin_off_power_check']['lr_mean_auc']}/{ld['d3_skin_off_power_check']['gb_mean_auc']})"
    )
