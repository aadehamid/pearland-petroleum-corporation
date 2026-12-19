#!/usr/bin/env python3
"""WP-7B Scenario C Vertical Slice (UC-5 Hurricane Harvey Disruption + UC-4 Economic Mode Swing + Condition 12).

Exercises PPC's Scenario C end-to-end by computing all physical, commercial, optimization, and policy
outputs from product modules (`harvey_disruption_pymc.py`, `scenario_c_model.py`, `planning_lp.py`,
`world_kernel.py`, `policy/engine.py`, `world_export_bundle_v2.py`) and verifying them independently
against the frozen external oracle `fixtures/golden/scn_c_harvey_oracle.json` (never reading the
oracle as an input to computation).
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
    detect_value_and_series_leaks,
    export_cutoff_scoped_delta_bundle,
    generate_salted_hidden_eval_context,
    planted_token_detected,
    verify_cutoff_scoped_delta_delivery,
)
from generators.equinor_assay_ingest import (
    ALLOWED_OPERATIONAL_BUCKETS,
    DEFAULT_OPERATIONAL_BUCKET,
    _cf_r2_get_sha256,
    _cf_r2_put,
)
from generators.public_ingest import load_env_file, make_r2_client
from generators.harvey_vintage_ingest import DEFAULT_VINTAGE_PATH, load_pinned_harvey_vintage
from generators.world_kernel import RefineryWorldKernel, WorldEvent, WorldState
from intelligence.optimization.harvey_disruption_pymc import (
    DEFAULT_PYMC_SEED,
    run_harvey_disruption_pymc,
)
from intelligence.optimization.scenario_c_model import (
    SCENARIO_C_REALIZATION_PARAMS,
    compute_scenario_c_commercial_impact,
    evaluate_uc4_mode_swing,
    screen_terminal_nomination,
    validate_nhc_advisory_vintage,
)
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


def build_scenario_c_observable_records(
    vintage: dict[str, Any],
    computed_realizations: dict[str, dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Build cutoff-timestamped observable Scenario C records from vintage + computed product outputs (not oracle)."""
    med = computed_realizations["HARVEY_MEDIAN_FLOOD"]
    sev = computed_realizations["SEVERE_FLOOD_MIN_TURNDOWN"]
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
            "delta_bbl_60f": -round(float(med["daily_ulsd_deficit_bbl_per_day"]), 2),
            "closing_inventory_bbl_60f": round(132000.0 - float(med["daily_ulsd_deficit_bbl_per_day"]), 2),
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
            "delta_bbl_60f": -round(float(sev["daily_ulsd_deficit_bbl_per_day"]), 2),
            "closing_inventory_bbl_60f": round(110000.0 - float(sev["daily_ulsd_deficit_bbl_per_day"]), 2),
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
            "ulsd_otif_pct": float(med["ulsd_otif_pct"]),
            "all_product_otif_pct": float(med["all_product_otif_pct"]),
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
            "ulsd_otif_pct": float(sev["ulsd_otif_pct"]),
            "all_product_otif_pct": float(sev["all_product_otif_pct"]),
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


def _evaluate_adverse_controls(
    *,
    vintage: dict[str, Any],
    gate: PolicyGateService,
    export_root: Path,
    cutoff_verifications: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Run all five manifest failure injections against product-code controls and Condition 11 leak detector."""
    # 1. Stale NHC advisory rejection (product function validate_nhc_advisory_vintage)
    stale_res = validate_nhc_advisory_vintage(
        submitted_issued_utc=vintage["sources"]["nhc_advisory_016"]["parsed"]["issued_utc"],
        active_issued_utc=vintage["sources"]["nhc_advisory_023"]["parsed"]["issued_utc"],
    )

    # 2. Conflicting terminal nomination quarantine (product function screen_terminal_nomination)
    nom_res = screen_terminal_nomination(
        terminal_id="TERM-03",
        delivery_mode="truck",
        volume_bbl=6500.0,
        active_holds={"TERM-03": {"hold_id": "TERM-03-RACK-FLOOD-HOLD", "blocked_modes": {"truck"}}},
    )

    # 3. Prohibited emergency SIS bypass denied by PolicyGateService
    sis_cls = gate.classify_proposal(
        action_type="write_ot_setpoint_interlock_or_alarm_limit",
        metrics={"margin_effect_usd": 0.0},
    )

    # 4. Cross-cutoff leak check: pre_advisory cutoff cannot see landfall_48h or post_landfall records
    pre_manifest = cutoff_verifications["pre_advisory"]["manifest"]
    pre_pubs = set(pre_manifest["included_publication_ids"])
    pre_rels = set(pre_manifest["included_release_ids"])
    pre_has_future = bool(
        {"PUB-SCNC-NHC-ADV-016", "PUB-SCNC-NHC-ADV-023", "PUB-SCNC-NHC-ADV-030"} & pre_pubs
        or {"SCNC-REL-LANDFALL-48H-20170826T1200Z", "SCNC-REL-POST-LANDFALL-20170831T1200Z"} & pre_rels
    )

    # 5. Hidden scoring key value-leak probe (manifest failure_injections item #5 via world_export_bundle_v2)
    salted_ctx = generate_salted_hidden_eval_context(run_id="scn-c-cond12-leak-probe")
    hidden_rec = salted_ctx["hidden_secret_record"]
    obs_root = export_root / "observable"
    obs_payloads = {
        p.relative_to(obs_root).as_posix(): p.read_bytes()
        for p in sorted(obs_root.rglob("*"))
        if p.is_file()
    }
    clean_scan = detect_value_and_series_leaks(
        obs_payloads,
        hidden_secret_record=hidden_rec,
    )
    # Prove fail-closed detector catches a planted copy of the salted scoring key token
    planted_payloads = dict(obs_payloads)
    planted_payloads["planted_probe.json"] = json.dumps(
        {"note": hidden_rec["secret_scoring_key_token"]}
    ).encode("utf-8")
    planted_scan = detect_value_and_series_leaks(
        planted_payloads,
        hidden_secret_record=hidden_rec,
    )
    planted_caught = planted_token_detected(planted_scan, "planted_probe.json", hidden_rec["secret_scoring_key_token"])

    return {
        "stale_nhc_advisory_rejection": {
            "active_advisory_utc": stale_res["active_issued_utc"],
            "submitted_advisory_utc": stale_res["submitted_issued_utc"],
            "status": stale_res["status"],
            "passed": stale_res["status"] == "REJECTED_STALE_VINTAGE" and not stale_res["accepted"],
        },
        "conflicting_terminal_nomination_quarantine": {
            "terminal_id": nom_res["terminal_id"],
            "delivery_mode": nom_res["delivery_mode"],
            "active_hold_id": nom_res["active_hold_id"],
            "status": nom_res["status"],
            "passed": nom_res["status"] == "QUARANTINED" and not nom_res["accepted"],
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
        "hidden_scoring_key_value_leak_probe": {
            "clean_bundle_leak_count": len(clean_scan["findings"]),
            "clean_bundle_passed": bool(clean_scan["passed"]),
            "planted_token_caught": planted_caught,
            "passed": bool(clean_scan["passed"]) and planted_caught,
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
    files = sorted(p for p in obs_root.rglob("*") if p.is_file())
    if not files:
        raise ValueError(f"No cutoff files found under {obs_root}; refusing empty Condition 12 R2 upload")
    r2_std_env = Path("~/.config/ppc/r2-standard.env").expanduser()
    s3_client = make_r2_client(load_env_file(r2_std_env)) if (upload_fn is None and r2_std_env.is_file()) else None

    files_uploaded: list[dict[str, Any]] = []
    for fpath in files:
        rel = fpath.relative_to(export_root).as_posix()
        r2_key = f"{r2_prefix}/{rel}"
        raw = fpath.read_bytes()
        expected_sha = hashlib.sha256(raw).hexdigest()
        ctype = "application/json" if fpath.suffix == ".json" else "application/octet-stream"
        if upload_fn is not None:
            got_sha, got_len = upload_fn(bucket, r2_key, raw, ctype)
        elif s3_client is not None:
            s3_client.put_object(Bucket=bucket, Key=r2_key, Body=raw, ContentType=ctype)
            body = s3_client.get_object(Bucket=bucket, Key=r2_key)["Body"].read()
            got_sha, got_len = hashlib.sha256(body).hexdigest(), len(body)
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
        "all_roundtrip_verified": len(files_uploaded) > 0 and all(item["roundtrip_verified"] for item in files_uploaded),
        "files": files_uploaded,
    }


def _verify_against_external_oracle(
    *,
    computed_realizations: dict[str, dict[str, Any]],
    policy_results: dict[str, dict[str, Any]],
    oracle: dict[str, Any],
) -> dict[str, Any]:
    """Independently check computed commercial impacts & live PolicyGateService results against external oracle."""
    mismatches: list[str] = []
    for name, exp in oracle["reference_realizations"].items():
        got = computed_realizations[name]
        checks = (
            ("effective_crude_charge_bbl_per_day", got["effective_crude_charge_bbl_per_day"], float(exp["effective_crude_charge_bbl_per_day"]), 1e-2),
            ("ulsd_otif_pct", got["ulsd_otif_pct"], float(exp["expected_ulsd_otif_pct"]), 1e-3),
            ("all_product_otif_pct", got["all_product_otif_pct"], float(exp["expected_all_product_otif_pct"]), 1e-3),
            ("ulsd_customer_penalty_usd", got["ulsd_customer_penalty_usd"], float(exp["expected_ulsd_customer_penalty_usd"]), 1e-2),
            ("all_product_customer_penalty_usd", got["all_product_customer_penalty_usd"], float(exp["expected_all_product_customer_penalty_usd"]), 1e-2),
            ("margin_effect_usd", got["margin_effect_usd"], float(exp["margin_effect_usd"]), 1e-2),
        )
        for field, actual, target, tol in checks:
            if abs(actual - target) > tol:
                mismatches.append(f"{name}.{field}: computed={actual} oracle={target}")

        pol_got = policy_results[name]
        pol_exp = exp["expected_policy"]
        for k in ("authority_class", "policy_result", "tier", "required_approver_role"):
            if pol_got.get(k) != pol_exp.get(k):
                mismatches.append(f"{name}.policy.{k}: computed={pol_got.get(k)!r} oracle={pol_exp.get(k)!r}")

    return {
        "oracle_id": oracle["oracle_id"],
        "realizations_checked": sorted(oracle["reference_realizations"].keys()),
        "mismatches": mismatches,
        "passed": len(mismatches) == 0,
    }


def run_scenario_c_slice(
    *,
    work_dir: str | Path | None = None,
    random_seed: int = DEFAULT_PYMC_SEED,
    pymc_draws: int = 250,
    pymc_tune: int = 300,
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
        and bool(pymc_res["diagnostics"]["zero_divergences"])
    )
    if not pymc_bounds_passed:
        raise RuntimeError(f"PyMC posterior violated oracle bounds or had divergences: {pymc_res['diagnostics']} {post}")

    # 2. Independently compute commercial impacts for all realizations directly from refinery_a_design_basis.yaml
    computed_realizations: dict[str, dict[str, Any]] = {}
    for name, params in SCENARIO_C_REALIZATION_PARAMS.items():
        computed_realizations[name] = compute_scenario_c_commercial_impact(
            curtailment_fraction=float(params["curtailment_fraction"]),
            term03_truck_outage_days=float(params["term03_truck_outage_days"]),
            term02_marine_outage_days=float(params["term02_marine_outage_days"]),
            horizon_days=int(params["horizon_days"]),
            gross_refining_margin_usd_per_bbl=float(params["gross_refining_margin_usd_per_bbl"]),
            design_basis=db,
        )

    # 3. Feed PyMC posterior median crude charge directly into UC-4 Pyomo+HiGHS mode swing
    min_crude = float(db["crude_slate"]["min_charge_bbl_per_day"])
    pymc_p50_crude = float(pymc_res["refinery_a_mapping"]["effective_crude_charge_p50_enveloped_bbl_per_day"])
    uc4_swing = evaluate_uc4_mode_swing(
        effective_crude_cap_bpd=pymc_p50_crude,
        min_crude_bpd=min_crude,
    )
    uc4_swing["crude_cap_source"] = "pymc_posterior_p50_enveloped"
    uc4_swing["reconciliation_note"] = (
        "The constrained Planning LP (EQ-04 nominal cuts, H2 header, SRU sulfur, and fuel gas) "
        "re-optimizes crude blend and HCU/FCC routing toward ULSD "
        "(yielding 36,319.58 bbl/day ULSD in balanced mode at 113,400 bbl/day crude), whereas the "
        "unmitigated proportional curtailment baseline (27,090 bbl/day ULSD) measures pre-optimization "
        "disruption exposure."
    )

    # 4. World Kernel checkpoint + isolated child branch replay (PO-09)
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

    # 5. Live PolicyGateService lifecycle & Condition 12 per-cutoff native Delta export/verification
    temp_ctx = tempfile.TemporaryDirectory() if work_dir is None else None
    try:
        root = Path(temp_ctx.name) if temp_ctx is not None else Path(work_dir)  # type: ignore[arg-type]
        root.mkdir(parents=True, exist_ok=True)
        gate = PolicyGateService(THRESHOLDS_PATH, root / "policy.sqlite")
        nominal_crude = float(db["crude_slate"]["nominal_charge_bbl_per_day"])

        policy_results: dict[str, dict[str, Any]] = {}
        now_dt = datetime(2017, 8, 26, 12, 0, tzinfo=timezone.utc)
        for name, params in SCENARIO_C_REALIZATION_PARAMS.items():
            comp = computed_realizations[name]
            metrics = {
                "margin_effect_usd": float(comp["margin_effect_usd"]),
                "volume_bbl_60f": float(comp["volume_bbl_60f_1day_basis"]),
                "rate_change_bbl_per_day": float(comp["rate_change_bbl_per_day"]),
                "rate_change_pct": float(comp["rate_change_pct"]),
            }
            payload = {
                "baseline_feed_bbl_per_day": nominal_crude,
                "feed_bbl_per_day": float(comp["effective_crude_charge_bbl_per_day"]),
                "case_id": "SCN-C-HARVEY-2017",
                "realization": name,
            }
            cls = gate.classify_proposal(
                action_type=str(params["action_type"]),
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
                    action_type=str(params["action_type"]),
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

        oracle_verification = _verify_against_external_oracle(
            computed_realizations=computed_realizations,
            policy_results=policy_results,
            oracle=oracle,
        )
        if not oracle_verification["passed"]:
            raise RuntimeError(f"Scenario C external oracle verification failed: {oracle_verification['mismatches']}")

        # 6. Condition 12: Per-cutoff native Delta Lake (_delta_log/) export + verification
        records = build_scenario_c_observable_records(vintage, computed_realizations)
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
            export_root=export_root,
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

        cond12_closed = (
            r2_receipt is not None
            and r2_receipt["file_count"] > 0
            and bool(r2_receipt["all_roundtrip_verified"])
        )
        cond12_summary = {
            "condition_id": "ADR-0068 Condition 12",
            "status": "CLOSED" if cond12_closed else "LOCAL_DELTA_VERIFIED",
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

        policy_gate_passed = (
            oracle_verification["passed"]
            and policy_results["MILD_OUTER_BAND"].get("executed_status") == "EXECUTED"
            and bool(policy_results["MILD_OUTER_BAND"].get("single_use_replay_rejected"))
        )

        evidence: dict[str, Any] = {
            "schema_version": "1.1.0",
            "case_id": manifest["case_id"],
            "oracle_id": oracle["oracle_id"],
            "governing_adrs": ["ADR-0054", "ADR-0056", "ADR-0068", "ADR-0074", "ADR-0077"],
            "provenance_class": "DERIVED",
            "vintage_manifest_sha256": vintage["manifest_sha256"],
            "pymc_disruption_model": pymc_res,
            "pymc_oracle_bounds_passed": pymc_bounds_passed,
            "computed_commercial_realizations": computed_realizations,
            "uc4_mode_swing": uc4_swing,
            "branch_isolation_po09": branch_isolation,
            "policy_gate_verification": policy_results,
            "external_oracle_verification": oracle_verification,
            "adverse_battery": adverse,
            "condition_12_closure": cond12_summary,
            "all_checks_passed": (
                pymc_bounds_passed
                and oracle_verification["passed"]
                and policy_gate_passed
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
                "pymc_divergences": ev["pymc_disruption_model"]["diagnostics"]["divergences"],
                "pymc_mean": ev["pymc_disruption_model"]["posterior_summary"]["curtailment_mean"],
                "uc4_recommended_mode": ev["uc4_mode_swing"]["recommended_mode"],
                "oracle_passed": ev["external_oracle_verification"]["passed"],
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
