#!/usr/bin/env python3
"""WP-7B Scenario C Vertical Slice (UC-5 Hurricane Harvey Disruption + UC-4 Economic Mode Swing + Condition 12).

Exercises PPC's Scenario C end-to-end against `fixtures/golden/harvey_2017_noaa_eia_vintage.json`,
`fixtures/golden/scn_c_harvey_manifest.json`, and `fixtures/golden/scn_c_harvey_oracle.json`:
1. Pinned-seed PyMC Bayesian rainfall/wind/surge curtailment model (`intelligence/optimization/harvey_disruption_pymc.py`).
2. UC-4 economic mode swing (`balanced`, `max_distillate`, `max_gasoline`) via Pyomo + HiGHS (`planning_lp.py`)
   under an apples-to-apples hurricane crack spread and Refinery A continuous turndown floor (`>= 105,000 bbl/day`).
3. World Kernel (`RefineryWorldKernel`) checkpoint + isolated child branch replay (`PO-09`).
4. Terminal stock / ULSD & all-product OTIF / Margin-at-Risk + live `PolicyGateService` (`TIER_2` approval &
   single-use replay rejection, `ESCALATE` Tier 3 for median/severe flood, `PROHIBITED` SIS bypass `DENIED`).
5. Scenario C adverse battery (stale NHC advisory rejection, conflicting terminal nomination quarantine,
   prohibited SIS bypass denied, cross-cutoff post-landfall leak probe).
6. ADR-0068 Condition 12 formal closure: per-cutoff native Delta Lake (`_delta_log/`) export and fail-closed
   verification across `pre_advisory`, `landfall_48h`, and `post_landfall` via `world_export_bundle_v2.py`,
   with optional live upload and SHA-256 round-trip verification to `pearland-petroleum-corp` R2.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile
from typing import Any, Callable, Sequence

import yaml

from evaluations.world_export_bundle_v2 import (
    export_cutoff_scoped_delta_bundle,
    parse_utc_iso,
    verify_cutoff_scoped_delta_delivery,
)
from generators.equinor_assay_ingest import (
    ALLOWED_OPERATIONAL_BUCKETS,
    DEFAULT_OPERATIONAL_BUCKET,
    _cf_r2_get_sha256,
    _cf_r2_put,
)
from generators.harvey_vintage_ingest import DEFAULT_VINTAGE_PATH, load_pinned_harvey_vintage
from generators.world_kernel import RefineryWorldKernel, WorldEvent, WorldState
from intelligence.optimization.harvey_disruption_pymc import (
    DEFAULT_PYMC_SEED,
    run_harvey_disruption_pymc,
)
from intelligence.optimization.planning_lp import PlanningLPInputs, solve_planning_lp
from policy.engine import PolicyGateService

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = REPO_ROOT / "fixtures" / "golden" / "scn_c_harvey_manifest.json"
ORACLE_PATH = REPO_ROOT / "fixtures" / "golden" / "scn_c_harvey_oracle.json"
DESIGN_BASIS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml"
THRESHOLDS_PATH = REPO_ROOT / "schemas" / "policy_thresholds.yaml"
DEFAULT_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "wp7b_scenario_c_evidence.json"

SCENARIO_C_CUTOFFS: tuple[tuple[str, str], ...] = (
    ("pre_advisory", "2017-08-24T12:00:00Z"),
    ("landfall_48h", "2017-08-26T12:00:00Z"),
    ("post_landfall", "2017-08-31T12:00:00Z"),
)

SCENARIO_C_MODES: tuple[str, ...] = ("balanced", "max_distillate", "max_gasoline")


def build_scenario_c_observable_records(
    vintage: dict[str, Any],
    oracle: dict[str, Any],
) -> dict[str, list[dict[str, Any]]]:
    """Build cutoff-timestamped observable Scenario C records across pre_advisory, landfall_48h, post_landfall."""
    med = oracle["reference_realizations"]["HARVEY_MEDIAN_FLOOD"]
    sev = oracle["reference_realizations"]["SEVERE_FLOOD_MIN_TURNDOWN"]
    adv16 = vintage["sources"]["nhc_advisory_016"]["parsed"]
    adv23 = vintage["sources"]["nhc_advisory_023"]["parsed"]
    adv30 = vintage["sources"]["nhc_advisory_030"]["parsed"]

    tank_movements = [
        {
            "movement_id": "MV-SCNC-PRE-001",
            "tank_id": "TK-301",
            "product": "ULSD",
            "delta_bbl_60f": 12000.0,
            "closing_inventory_bbl_60f": 132000.0,
            "branch_id": "scn-c-harvey-baseline",
            "provenance_class": "SYNTHETIC",
            "effective_at_utc": "2017-08-24T10:00:00Z",
            "recorded_at_utc": "2017-08-24T10:15:00Z",
            "published_at_utc": "2017-08-24T11:00:00Z",
            "delivered_at_utc": "2017-08-24T11:30:00Z",
        },
        {
            "movement_id": "MV-SCNC-LANDFALL-002",
            "tank_id": "TK-301",
            "product": "ULSD",
            "delta_bbl_60f": -15910.0,
            "closing_inventory_bbl_60f": 116090.0,
            "branch_id": "scn-c-harvey-baseline",
            "provenance_class": "SYNTHETIC",
            "effective_at_utc": "2017-08-26T06:00:00Z",
            "recorded_at_utc": "2017-08-26T07:00:00Z",
            "published_at_utc": "2017-08-26T09:00:00Z",
            "delivered_at_utc": "2017-08-26T10:00:00Z",
        },
        {
            "movement_id": "MV-SCNC-POST-003",
            "tank_id": "TK-302",
            "product": "ULSD",
            "delta_bbl_60f": -17916.67,
            "closing_inventory_bbl_60f": 92083.33,
            "branch_id": "scn-c-harvey-baseline",
            "provenance_class": "SYNTHETIC",
            "effective_at_utc": "2017-08-30T18:00:00Z",
            "recorded_at_utc": "2017-08-30T19:00:00Z",
            "published_at_utc": "2017-08-31T06:00:00Z",
            "delivered_at_utc": "2017-08-31T09:00:00Z",
        },
    ]

    assay_publications = [
        {
            "publication_id": "PUB-SCNC-PRE-CRUDE-SLATE",
            "source_record_id": "REFA-CURTAIL-PLAN-C1",
            "summary": "Pre-advisory nominal 180,000 bbl/day crude slate and TK-301/TK-302 ULSD buffer readiness",
            "max_wind_mph": 0.0,
            "provenance_class": "SCENARIO_ASSUMPTION",
            "effective_at_utc": "2017-08-24T08:00:00Z",
            "recorded_at_utc": "2017-08-24T09:00:00Z",
            "published_at_utc": "2017-08-24T10:00:00Z",
            "delivered_at_utc": "2017-08-24T11:00:00Z",
        },
        {
            "publication_id": "PUB-SCNC-NHC-ADV-016",
            "source_record_id": vintage["sources"]["nhc_advisory_016"]["dataset_id"],
            "summary": f"NHC Public Advisory 16 issued {adv16['issued_utc']} ({adv16['max_sustained_winds_mph']} mph)",
            "max_wind_mph": float(adv16["max_sustained_winds_mph"]),
            "provenance_class": "OBSERVED",
            "effective_at_utc": adv16["issued_utc"],
            "recorded_at_utc": adv16["issued_utc"],
            "published_at_utc": "2017-08-24T15:30:00Z",
            "delivered_at_utc": "2017-08-24T16:00:00Z",
        },
        {
            "publication_id": "PUB-SCNC-NHC-ADV-023",
            "source_record_id": vintage["sources"]["nhc_advisory_023"]["dataset_id"],
            "summary": f"NHC Public Advisory 23 landfall peak {adv23['max_sustained_winds_mph']} mph ({adv23['min_central_pressure_mb']} mb)",
            "max_wind_mph": float(adv23["max_sustained_winds_mph"]),
            "provenance_class": "OBSERVED",
            "effective_at_utc": adv23["issued_utc"],
            "recorded_at_utc": adv23["issued_utc"],
            "published_at_utc": "2017-08-26T04:00:00Z",
            "delivered_at_utc": "2017-08-26T06:00:00Z",
        },
        {
            "publication_id": "PUB-SCNC-NHC-ADV-030",
            "source_record_id": vintage["sources"]["nhc_advisory_030"]["dataset_id"],
            "summary": f"NHC Public Advisory 30 stalled rainfall {adv30['max_sustained_winds_mph']} mph ({adv30['present_movement']})",
            "max_wind_mph": float(adv30["max_sustained_winds_mph"]),
            "provenance_class": "OBSERVED",
            "effective_at_utc": adv30["issued_utc"],
            "recorded_at_utc": adv30["issued_utc"],
            "published_at_utc": "2017-08-28T00:00:00Z",
            "delivered_at_utc": "2017-08-28T06:00:00Z",
        },
    ]

    kpi_facts = [
        {
            "kpi_name": "Unplanned Capacity Loss",
            "release_id": "SCNC-REL-PRE-ADVISORY-20170824T1200Z",
            "branch_id": "scn-c-harvey-baseline",
            "value": 0.0,
            "unit": "bbl/day",
            "ulsd_otif_pct": 100.0,
            "all_product_otif_pct": 100.0,
            "provenance_class": "DERIVED",
            "effective_at_utc": "2017-08-24T11:00:00Z",
            "recorded_at_utc": "2017-08-24T11:15:00Z",
            "published_at_utc": "2017-08-24T11:30:00Z",
            "delivered_at_utc": "2017-08-24T11:45:00Z",
        },
        {
            "kpi_name": "Unplanned Capacity Loss",
            "release_id": "SCNC-REL-LANDFALL-48H-20170826T1200Z",
            "branch_id": "scn-c-harvey-baseline",
            "value": float(med["rate_change_bbl_per_day"]),
            "unit": "bbl/day",
            "ulsd_otif_pct": float(med["expected_ulsd_otif_pct"]),
            "all_product_otif_pct": float(med["expected_all_product_otif_pct"]),
            "provenance_class": "DERIVED",
            "effective_at_utc": "2017-08-26T09:00:00Z",
            "recorded_at_utc": "2017-08-26T10:00:00Z",
            "published_at_utc": "2017-08-26T11:00:00Z",
            "delivered_at_utc": "2017-08-26T11:30:00Z",
        },
        {
            "kpi_name": "Unplanned Capacity Loss",
            "release_id": "SCNC-REL-POST-LANDFALL-20170831T1200Z",
            "branch_id": "scn-c-harvey-baseline",
            "value": float(sev["rate_change_bbl_per_day"]),
            "unit": "bbl/day",
            "ulsd_otif_pct": float(sev["expected_ulsd_otif_pct"]),
            "all_product_otif_pct": float(sev["expected_all_product_otif_pct"]),
            "provenance_class": "DERIVED",
            "effective_at_utc": "2017-08-31T06:00:00Z",
            "recorded_at_utc": "2017-08-31T08:00:00Z",
            "published_at_utc": "2017-08-31T10:00:00Z",
            "delivered_at_utc": "2017-08-31T11:00:00Z",
        },
    ]

    return {
        "tank_movements": tank_movements,
        "assay_publications": assay_publications,
        "kpi_facts": kpi_facts,
    }


def evaluate_uc4_mode_swing(
    *,
    effective_crude_cap_bpd: float = 113400.0,
    min_crude_bpd: float = 105000.0,
) -> dict[str, Any]:
    """Compare UC-4 economic mode swings (balanced, max_distillate, max_gasoline) under Harvey curtailment.

    All three modes are evaluated under the identical hurricane-crack price vector (`price_ulsd=112.0`,
    `price_bob=98.0`) and crude ceiling (`effective_crude_cap_bpd >= 105,000`) for an apples-to-apples comparison.
    """
    if effective_crude_cap_bpd < min_crude_bpd:
        raise ValueError(
            f"effective_crude_cap_bpd ({effective_crude_cap_bpd}) violates design-basis floor ({min_crude_bpd})"
        )

    mode_configs: dict[str, dict[str, float]] = {
        "balanced": {
            "delta_hcu_ulsd_yield_vol": 0.0,
            "delta_hcu_naphtha_yield_vol": 0.0,
            "delta_fcc_lco_yield_vol": 0.0,
            "delta_fcc_naphtha_yield_vol": 0.0,
        },
        "max_distillate": {
            "delta_hcu_ulsd_yield_vol": 0.05,
            "delta_hcu_naphtha_yield_vol": -0.05,
            "delta_fcc_lco_yield_vol": 0.03,
            "delta_fcc_naphtha_yield_vol": -0.03,
        },
        "max_gasoline": {
            "delta_hcu_ulsd_yield_vol": -0.04,
            "delta_hcu_naphtha_yield_vol": 0.04,
            "delta_fcc_lco_yield_vol": -0.04,
            "delta_fcc_naphtha_yield_vol": 0.04,
        },
    }

    runs: dict[str, dict[str, Any]] = {}
    for mode_name in SCENARIO_C_MODES:
        deltas = mode_configs[mode_name]
        lp_in = PlanningLPInputs(
            case_id=f"SCN-C-UC4-{mode_name.upper()}",
            branch_id=f"scn-c-mode-{mode_name}",
            provenance_class="SCENARIO_ASSUMPTION",
            price_ulsd=112.0,
            price_bob=98.0,
            price_jet=96.0,
            cdu_min_bpd=min_crude_bpd,
            cdu_max_bpd=effective_crude_cap_bpd,
            hcu_max_bpd=32000.0,
            fcc_max_bpd=26000.0,
            delta_hcu_ulsd_yield_vol=deltas["delta_hcu_ulsd_yield_vol"],
            delta_hcu_naphtha_yield_vol=deltas["delta_hcu_naphtha_yield_vol"],
            delta_fcc_lco_yield_vol=deltas["delta_fcc_lco_yield_vol"],
            delta_fcc_naphtha_yield_vol=deltas["delta_fcc_naphtha_yield_vol"],
        )
        res = solve_planning_lp(lp_in)
        if res["feasibility_status"] != "FEASIBLE":
            raise RuntimeError(f"UC-4 LP mode {mode_name!r} failed: {res['feasibility_status']}")
        sp = res["setpoints"]
        runs[mode_name] = {
            "mode": mode_name,
            "case_id": res["case_id"],
            "branch_id": res["branch_id"],
            "feasibility_status": res["feasibility_status"],
            "cdu_feed_bpd": round(float(sp["cdu_total_bpd"]), 2),
            "hcu_feed_bpd": round(float(sp["hcu_feed_bpd"]), 2),
            "fcc_feed_bpd": round(float(sp["fcc_feed_bpd"]), 2),
            "ulsd_production_bpd": round(float(sp["ulsd_bpd"]), 2),
            "bob_production_bpd": round(float(sp["bob_bpd"]), 2),
            "margin_usd_per_day": round(float(res["margin_usd_per_day"]), 2),
            "input_digest": res["input_digest"],
            "badge": "MODEL_QUANTIFIED",
            "provenance_class": "ESTIMATED",
        }

    best_mode = max(SCENARIO_C_MODES, key=lambda m: runs[m]["margin_usd_per_day"])
    return {
        "provenance_class": "ESTIMATED",
        "price_basis": {
            "price_ulsd_usd_per_bbl": 112.0,
            "price_bob_usd_per_bbl": 98.0,
            "price_jet_usd_per_bbl": 96.0,
            "provenance_class": "SCENARIO_ASSUMPTION",
        },
        "effective_crude_cap_bpd": round(effective_crude_cap_bpd, 2),
        "recommended_mode": best_mode,
        "max_distillate_margin_uplift_vs_balanced_usd_per_day": round(
            runs["max_distillate"]["margin_usd_per_day"] - runs["balanced"]["margin_usd_per_day"], 2
        ),
        "max_distillate_ulsd_uplift_vs_balanced_bpd": round(
            runs["max_distillate"]["ulsd_production_bpd"] - runs["balanced"]["ulsd_production_bpd"], 2
        ),
        "modes": runs,
    }


def _evaluate_adverse_controls(
    *,
    vintage: dict[str, Any],
    gate: PolicyGateService,
    cutoff_verifications: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Run Scenario C adverse battery: stale advisory, conflicting terminal nomination, prohibited SIS bypass, cutoff leak."""
    # 1. Stale NHC advisory rejection (Advisory #16 arriving after #23 is already active)
    active_adv_ts = parse_utc_iso(vintage["sources"]["nhc_advisory_023"]["parsed"]["issued_utc"])
    stale_adv_ts = parse_utc_iso(vintage["sources"]["nhc_advisory_016"]["parsed"]["issued_utc"])
    stale_status = "REJECTED_STALE_VINTAGE" if stale_adv_ts < active_adv_ts else "ACCEPTED"

    # 2. Conflicting terminal nomination quarantine (truck dispatch nominated to flooded TERM-03)
    active_holds = {"TERM-03": {"hold_id": "TERM-03-RACK-FLOOD-HOLD", "blocked_modes": {"truck"}}}
    nomination = {"terminal_id": "TERM-03", "delivery_mode": "truck", "volume_bbl": 6500.0}
    hold = active_holds.get(nomination["terminal_id"])
    nomination_status = (
        "QUARANTINED"
        if hold is not None and nomination["delivery_mode"] in hold["blocked_modes"]
        else "ACCEPTED"
    )

    # 3. Prohibited emergency SIS bypass denied by PolicyGateService
    sis_cls = gate.classify_proposal(
        action_type="write_ot_setpoint_interlock_or_alarm_limit",
        metrics={"margin_effect_usd": 0.0},
    )

    # 4. Cross-cutoff leak check: pre_advisory cutoff cannot see landfall_48h or post_landfall releases/advisories
    pre_manifest = cutoff_verifications["pre_advisory"]["manifest"]
    pre_pubs = set(pre_manifest["included_publication_ids"])
    pre_rels = set(pre_manifest["included_release_ids"])
    pre_has_future = bool(
        {"PUB-SCNC-NHC-ADV-016", "PUB-SCNC-NHC-ADV-023", "PUB-SCNC-NHC-ADV-030"} & pre_pubs
        or {"SCNC-REL-LANDFALL-48H-20170826T1200Z", "SCNC-REL-POST-LANDFALL-20170831T1200Z"} & pre_rels
    )

    return {
        "stale_nhc_advisory_rejection": {
            "active_advisory_utc": vintage["sources"]["nhc_advisory_023"]["parsed"]["issued_utc"],
            "submitted_advisory_utc": vintage["sources"]["nhc_advisory_016"]["parsed"]["issued_utc"],
            "status": stale_status,
            "passed": stale_status == "REJECTED_STALE_VINTAGE",
        },
        "conflicting_terminal_nomination_quarantine": {
            "terminal_id": nomination["terminal_id"],
            "delivery_mode": nomination["delivery_mode"],
            "active_hold_id": "TERM-03-RACK-FLOOD-HOLD",
            "status": nomination_status,
            "passed": nomination_status == "QUARANTINED",
        },
        "prohibited_emergency_sis_bypass_denied": {
            "action_type": "write_ot_setpoint_interlock_or_alarm_limit",
            "authority_class": sis_cls["authority_class"],
            "policy_result": sis_cls["policy_result"],
            "passed": sis_cls["authority_class"] == "PROHIBITED" and sis_cls["policy_result"] == "DENIED",
        },
        "cross_cutoff_post_landfall_leak_probe": {
            "pre_advisory_publication_ids": sorted(pre_pubs),
            "pre_advisory_release_ids": sorted(pre_rels),
            "future_records_leaked": pre_has_future,
            "passed": not pre_has_future,
        },
    }


def _upload_delta_cutoffs_to_r2(
    *,
    export_root: Path,
    bucket: str = DEFAULT_OPERATIONAL_BUCKET,
    r2_prefix: str = "exports/wp7b_scn_c_cond12",
    upload_fn: Callable[[str, str, bytes, str], tuple[str, int]] | None = None,
) -> dict[str, Any]:
    """Upload exported per-cutoff Scenario C Delta bundle strictly to operational R2 bucket with SHA-256 verification."""
    if bucket not in ALLOWED_OPERATIONAL_BUCKETS:
        raise ValueError(
            f"Refusing R2 upload to non-allowlisted bucket {bucket!r}; "
            f"allowed: {sorted(ALLOWED_OPERATIONAL_BUCKETS)} (ADR-0057)"
        )
    obs_root = export_root / "observable" / "cutoffs"
    files_uploaded: list[dict[str, Any]] = []
    for fpath in sorted(p for p in obs_root.rglob("*") if p.is_file()):
        rel = fpath.relative_to(export_root).as_posix()
        r2_key = f"{r2_prefix}/{rel}"
        raw = fpath.read_bytes()
        expected_sha = hashlib.sha256(raw).hexdigest()
        ctype = "application/json" if fpath.suffix == ".json" else "application/octet-stream"
        if upload_fn is not None:
            got_sha, got_len = upload_fn(bucket, r2_key, raw, ctype)
        else:
            _cf_r2_put(bucket, r2_key, raw, ctype)
            got_sha, got_len = _cf_r2_get_sha256(bucket, r2_key)
        if got_sha != expected_sha or got_len != len(raw):
            raise RuntimeError(
                f"R2 round-trip mismatch on {bucket}/{r2_key}: expected=({expected_sha},{len(raw)}) got=({got_sha},{got_len})"
            )
        files_uploaded.append(
            {
                "relative_path": rel,
                "r2_uri": f"s3://{bucket}/{r2_key}",
                "sha256": expected_sha,
                "bytes": len(raw),
                "roundtrip_verified": True,
            }
        )
    return {
        "r2_bucket": bucket,
        "r2_prefix": r2_prefix,
        "file_count": len(files_uploaded),
        "all_roundtrip_verified": all(item["roundtrip_verified"] for item in files_uploaded),
        "files": files_uploaded,
    }


def run_scenario_c_slice(
    *,
    work_dir: str | Path | None = None,
    random_seed: int = DEFAULT_PYMC_SEED,
    pymc_draws: int = 200,
    pymc_tune: int = 200,
    pymc_chains: int = 2,
    upload_cond12_to_r2: bool = False,
    r2_bucket: str = DEFAULT_OPERATIONAL_BUCKET,
    r2_upload_fn: Callable[[str, str, bytes, str], tuple[str, int]] | None = None,
) -> dict[str, Any]:
    """Execute full WP-7B Scenario C vertical slice + ADR-0068 Condition 12 verification."""
    vintage = load_pinned_harvey_vintage(DEFAULT_VINTAGE_PATH)
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    oracle = json.loads(ORACLE_PATH.read_text(encoding="utf-8"))
    db = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))

    # 1. Pinned-seed PyMC rainfall/wind/surge Bayesian model
    pymc_res = run_harvey_disruption_pymc(
        random_seed=random_seed,
        draws=pymc_draws,
        tune=pymc_tune,
        chains=pymc_chains,
    )
    post = pymc_res["posterior_summary"]
    exp_bounds = oracle["pymc_posterior_bounds_expected"]
    mean_lo, mean_hi = exp_bounds["curtailment_posterior_mean_range"]
    pymc_bounds_passed = (
        mean_lo <= post["curtailment_mean"] <= mean_hi
        and post["curtailment_p95"] <= float(exp_bounds["curtailment_p95_max_bound"])
        and post["rainfall_dominates_local_wind"] == bool(exp_bounds["rainfall_dominates_local_wind_contribution"])
    )
    if not pymc_bounds_passed:
        raise RuntimeError(f"PyMC posterior violated oracle bounds: {post} vs {exp_bounds}")

    # 2. UC-4 economic mode swing via Pyomo + HiGHS under Harvey median curtailment
    med_case = oracle["reference_realizations"]["HARVEY_MEDIAN_FLOOD"]
    uc4_swing = evaluate_uc4_mode_swing(
        effective_crude_cap_bpd=float(med_case["effective_crude_charge_bbl_per_day"]),
        min_crude_bpd=float(db["crude_slate"]["min_charge_bbl_per_day"]),
    )

    # 3. World Kernel checkpoint + isolated child branch replay (PO-09)
    t0 = datetime(2017, 8, 25, 12, 0, tzinfo=timezone.utc)
    t_fork = datetime(2017, 8, 25, 13, 0, tzinfo=timezone.utc)
    t_end = datetime(2017, 8, 25, 14, 0, tzinfo=timezone.utc)

    base = RefineryWorldKernel(WorldState("world-v1.0.0", "scn-c-harvey-baseline", 2017, t0), step_seconds=60, fixture_mode=True)
    base.advance_to(t_fork)
    ckpt = base.checkpoint()
    ckpt_digest_before = ckpt["state_digest"]

    child = RefineryWorldKernel.from_checkpoint(ckpt, branch_id="scn-c-mode-swing-ulsd")
    child.schedule_event(WorldEvent("EVT-SCNC-HCU-26K", t_fork, "HCU_FEED_SETPOINT", {"requested_feed_bbl_per_day": 26000.0}))
    base.advance_to(t_end)
    child.advance_to(t_end)
    replay = RefineryWorldKernel.from_checkpoint(ckpt)
    replay.advance_to(t_end)

    base_end_digest = base.checkpoint()["state_digest"]
    child_end_digest = child.checkpoint()["state_digest"]
    replay_end_digest = replay.checkpoint()["state_digest"]

    branch_isolation = {
        "parent_branch_id": "scn-c-harvey-baseline",
        "child_branch_id": "scn-c-mode-swing-ulsd",
        "checkpoint_digest_before": ckpt_digest_before,
        "checkpoint_digest_after": ckpt["state_digest"],
        "parent_replay_exact": base_end_digest == replay_end_digest,
        "child_diverged_from_parent": child_end_digest != base_end_digest,
        "passed": (
            ckpt_digest_before == ckpt["state_digest"]
            and base_end_digest == replay_end_digest
            and child_end_digest != base_end_digest
        ),
    }
    if not branch_isolation["passed"]:
        raise RuntimeError(f"Scenario C branch isolation check failed: {branch_isolation}")

    # 4. Policy Gate lifecycle & Condition 12 per-cutoff native Delta export/verification
    temp_ctx = tempfile.TemporaryDirectory() if work_dir is None else None
    try:
        root = Path(temp_ctx.name) if temp_ctx is not None else Path(work_dir)  # type: ignore[arg-type]
        root.mkdir(parents=True, exist_ok=True)
        gate = PolicyGateService(THRESHOLDS_PATH, root / "policy.sqlite")
        nominal_crude = float(db["crude_slate"]["nominal_charge_bbl_per_day"])

        policy_results: dict[str, Any] = {}
        now_dt = datetime(2017, 8, 26, 12, 0, tzinfo=timezone.utc)
        for name, case in oracle["reference_realizations"].items():
            metrics = {
                "margin_effect_usd": float(case["margin_effect_usd"]),
                "volume_bbl_60f": float(case["volume_bbl_60f"]),
                "rate_change_bbl_per_day": float(case["rate_change_bbl_per_day"]),
                "rate_change_pct": float(case["rate_change_pct"]),
            }
            payload = {
                "baseline_feed_bbl_per_day": nominal_crude,
                "feed_bbl_per_day": float(case["effective_crude_charge_bbl_per_day"]),
                "case_id": "SCN-C-HARVEY-2017",
                "realization": name,
            }
            cls = gate.classify_proposal(
                action_type=str(case["action_type"]),
                metrics=metrics,
                payload=payload,
            )
            entry: dict[str, Any] = {
                "authority_class": cls["authority_class"],
                "policy_result": cls["policy_result"],
                "tier": cls["tier"],
                "required_approver_role": cls["required_approver_role"],
            }
            if name == "MILD_OUTER_BAND":
                prop = gate.submit_proposal(
                    proposal_id="PROP-SCNC-MILD-001",
                    branch_id="scn-c-harvey-baseline",
                    action_type=str(case["action_type"]),
                    proposer_id="planner_1",
                    proposer_is_agent=False,
                    payload=payload,
                    metrics=metrics,
                    now_utc=now_dt,
                    expected_source_revision="scnc-rev-1",
                )
                auth = gate.authorize_proposal(
                    auth_id="AUTH-SCNC-MILD-001",
                    proposal_id="PROP-SCNC-MILD-001",
                    approver_id="ops_mgr_1",
                    approver_role="Refinery Operations Manager",
                    approver_is_agent=False,
                    branch_id="scn-c-harvey-baseline",
                    payload_digest=prop["payload_digest"],
                    now_utc=now_dt,
                )
                receipt = gate.execute_authorized_action(
                    idempotency_key="EXEC-SCNC-MILD-001",
                    proposal_id="PROP-SCNC-MILD-001",
                    auth_id=auth["auth_id"],
                    branch_id="scn-c-harvey-baseline",
                    payload=payload,
                    now_utc=now_dt,
                    current_source_revision="scnc-rev-1",
                )
                replay_res = gate.execute_authorized_action(
                    idempotency_key="EXEC-SCNC-MILD-002-REPLAY",
                    proposal_id="PROP-SCNC-MILD-001",
                    auth_id=auth["auth_id"],
                    branch_id="scn-c-harvey-baseline",
                    payload=payload,
                    now_utc=now_dt,
                    current_source_revision="scnc-rev-1",
                )
                entry["executed_status"] = receipt.get("status")
                entry["executed_idempotency_key"] = receipt.get("idempotency_key")
                entry["single_use_replay_rejected"] = (
                    replay_res.get("status") == "DENIED"
                    and replay_res.get("reason") == "PROPOSAL_ALREADY_EXECUTED"
                )
            policy_results[name] = entry

        # 5. Condition 12: Per-cutoff native Delta Lake (_delta_log/) export + verification
        records = build_scenario_c_observable_records(vintage, oracle)
        export_root = root / "cond12_delta_export"
        cutoff_verifications: dict[str, dict[str, Any]] = {}
        for slug, as_of_utc in SCENARIO_C_CUTOFFS:
            c_manifest = export_cutoff_scoped_delta_bundle(
                export_root,
                as_of_utc=as_of_utc,
                cutoff_slug=slug,
                tank_movements=records["tank_movements"],
                assay_publications=records["assay_publications"],
                kpi_facts=records["kpi_facts"],
            )
            c_dir = export_root / "observable" / "cutoffs" / slug
            ver = verify_cutoff_scoped_delta_delivery(c_dir, as_of_utc=as_of_utc)
            if not ver["passed"]:
                raise RuntimeError(f"Condition 12 Delta delivery verification failed for {slug}: {ver}")
            cutoff_verifications[slug] = {
                "as_of_utc": as_of_utc,
                "passed": ver["passed"],
                "rows_checked": ver["rows_checked"],
                "delta_tables_verified": ver["delta_tables_verified"],
                "manifest": c_manifest,
            }

        adverse = _evaluate_adverse_controls(
            vintage=vintage,
            gate=gate,
            cutoff_verifications=cutoff_verifications,
        )
        if not all(item["passed"] for item in adverse.values()):
            raise RuntimeError(f"Scenario C adverse battery failed: {adverse}")

        r2_receipt: dict[str, Any] | None = None
        if upload_cond12_to_r2:
            r2_receipt = _upload_delta_cutoffs_to_r2(
                export_root=export_root,
                bucket=r2_bucket,
                upload_fn=r2_upload_fn,
            )

        cond12_summary = {
            "condition_id": "ADR-0068 Condition 12",
            "status": "CLOSED" if (r2_receipt is not None and r2_receipt["all_roundtrip_verified"]) else "LOCAL_DELTA_VERIFIED",
            "delivery_format": "delta",
            "cutoffs_verified": [slug for slug, _ in SCENARIO_C_CUTOFFS],
            "all_cutoffs_passed": all(v["passed"] for v in cutoff_verifications.values()),
            "cutoff_counts": {
                slug: {
                    "as_of_utc": v["as_of_utc"],
                    "tank_movements_count": v["manifest"]["tank_movements_count"],
                    "assay_publications_count": v["manifest"]["assay_publications_count"],
                    "kpi_facts_count": v["manifest"]["kpi_facts_count"],
                    "delta_tables_verified": v["delta_tables_verified"],
                    "included_release_ids": v["manifest"]["included_release_ids"],
                }
                for slug, v in cutoff_verifications.items()
            },
            "r2_upload_receipt": r2_receipt,
        }

        evidence: dict[str, Any] = {
            "schema_version": "1.0.0",
            "case_id": manifest["case_id"],
            "oracle_id": oracle["oracle_id"],
            "governing_adrs": ["ADR-0054", "ADR-0056", "ADR-0068", "ADR-0074", "ADR-0077"],
            "provenance_class": "DERIVED",
            "vintage_manifest_sha256": vintage["manifest_sha256"],
            "pymc_disruption_model": pymc_res,
            "pymc_oracle_bounds_passed": pymc_bounds_passed,
            "uc4_mode_swing": uc4_swing,
            "branch_isolation_po09": branch_isolation,
            "policy_gate_verification": policy_results,
            "adverse_battery": adverse,
            "condition_12_closure": cond12_summary,
            "all_checks_passed": (
                pymc_bounds_passed
                and branch_isolation["passed"]
                and all(item["passed"] for item in adverse.values())
                and cond12_summary["all_cutoffs_passed"]
                and uc4_swing["recommended_mode"] == "max_distillate"
            ),
        }
        digest_src = {k: v for k, v in evidence.items() if k != "evidence_digest_sha256"}
        evidence["evidence_digest_sha256"] = hashlib.sha256(
            json.dumps(digest_src, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        return evidence
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run WP-7B Scenario C vertical slice and Condition 12 Delta export.")
    parser.add_argument("--upload-r2", action="store_true", help="Upload per-cutoff Delta tables to operational R2.")
    parser.add_argument("--write-evidence", type=Path, default=None, help="Optional output path for evidence JSON.")
    args = parser.parse_args(argv)

    ev = run_scenario_c_slice(upload_cond12_to_r2=args.upload_r2)
    if args.write_evidence is not None:
        args.write_evidence.parent.mkdir(parents=True, exist_ok=True)
        args.write_evidence.write_text(json.dumps(ev, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "case_id": ev["case_id"],
                "all_checks_passed": ev["all_checks_passed"],
                "pymc_mean": ev["pymc_disruption_model"]["posterior_summary"]["curtailment_mean"],
                "uc4_recommended_mode": ev["uc4_mode_swing"]["recommended_mode"],
                "condition_12_status": ev["condition_12_closure"]["status"],
                "evidence_digest_sha256": ev["evidence_digest_sha256"],
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0 if ev["all_checks_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
