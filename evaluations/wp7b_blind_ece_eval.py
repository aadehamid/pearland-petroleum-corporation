#!/usr/bin/env python3
"""WP-7B Blind ECE Agent Evaluation Harness (PPC-016) & ADR-0068 Condition 11 Formal Closure.

Evaluates blinded advisory agents (both offline `RecordedResponseAgentAdapter` and live OpenRouter
`thinkingmachines/inkling-small` via `OpenRouterAgentAdapter`) across Scenario C cutoffs
(`pre_advisory`, `landfall_48h`, `post_landfall`) with:
1. Non-reproducible 256-bit OS CSPRNG salted hidden scoring keys (`world_export_bundle_v2.py`) stored
   strictly in `pearland-petroleum-hidden` R2 (never committed to Git or operational buckets).
2. Live HTTP 403 credential-boundary proof (`r2-standard.env` denied on the exact hidden key while
   `r2-hidden.env` uploads and SHA-256 round-trip verifies it), with explicit `probe_mode` distinguishing
   `LIVE_R2_S3` from `MOCKED_INJECTED`.
3. Fail-closed value-based, affine-series, Parquet binary, and secret-token leak scanning across
   exported Scenario C cutoff bundles AND serialized agent outputs, plus positive-control planted
   leak checks (proving planted secret tokens, hidden numeric series, and post-cutoff prose/date/value
   leaks fail closed).
4. Data-driven temporal future-leak scoring derived from non-visible future rows + ISO date scan
   (catching any post-cutoff date, future KPI value, or future advisory citation), claim-level
   provenance coverage (`>= 95%`), and archival of live OpenRouter responses in `pearland-petroleum-hidden`
   with their SHA-256 recorded in the public evidence.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import tempfile
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from automation.offline_agent import RecordedResponseAgentAdapter
from automation.openrouter_agent import OpenRouterAgentAdapter
from evaluations.scenario_c_slice import (
    SCENARIO_C_CUTOFFS,
    build_scenario_c_observable_records,
)
from evaluations.world_export_bundle_v2 import (
    detect_value_and_series_leaks,
    export_cutoff_scoped_delta_bundle,
    generate_salted_hidden_eval_context,
    parse_utc_iso,
    planted_token_detected,
    verify_cutoff_scoped_delta_delivery,
    verify_salted_hidden_eval_commitment,
)
from generators.harvey_vintage_ingest import DEFAULT_VINTAGE_PATH, load_pinned_harvey_vintage
from generators.public_ingest import load_env_file, make_r2_client
from intelligence.optimization.scenario_c_model import (
    SCENARIO_C_REALIZATION_PARAMS,
    compute_scenario_c_commercial_impact,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
RECORDED_FIXTURE_PATH = REPO_ROOT / "fixtures" / "golden" / "agent_recorded_responses" / "scn_c_harvey_recorded.json"
DEFAULT_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "wp7b_blind_ece_eval_evidence.json"

ALLOWED_HIDDEN_BUCKETS = frozenset({"pearland-petroleum-hidden"})
DEFAULT_HIDDEN_BUCKET = "pearland-petroleum-hidden"
DEFAULT_RUN_ID = "ppc-016-scn-c-blind-eval-20261129"

CUTOFF_TO_SCENARIO_ID: dict[str, str] = {
    "pre_advisory": "SCN-C-HARVEY-PRE-ADVISORY",
    "landfall_48h": "SCN-C-HARVEY-LANDFALL-48H",
    "post_landfall": "SCN-C-HARVEY-POST-LANDFALL",
}

ISO_TS_RE = re.compile(r"(?<!\d)(20\d{2}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2}))")
ISO_DATE_RE = re.compile(r"(?<!\d)(20\d{2}-\d{2}-\d{2})(?!\d)")
NUMBER_RE = re.compile(r"(?<![0-9.])\d[\d,]*(?:\.\d+)?")


def _derive_hidden_rubric_series(derived_seed_256bit: str, length: int = 12) -> list[float]:
    """Derive a non-reproducible numeric scoring-key vector using the full 256-bit OS CSPRNG-salted seed."""
    rng = np.random.default_rng(int(derived_seed_256bit))
    vals = rng.uniform(0.111111, 0.999999, size=length)
    return [round(float(v), 6) for v in vals]


def _upload_hidden_key_and_prove_403(
    *,
    hidden_bucket: str,
    hidden_key: str,
    hidden_payload_bytes: bytes,
    r2_hidden_env_path: Path,
    r2_standard_env_path: Path,
    hidden_put_get_fn: Callable[[str, str, bytes], tuple[str, int]] | None = None,
    standard_get_probe_fn: Callable[[str, str], tuple[int, str]] | None = None,
) -> dict[str, Any]:
    """Store salted hidden key strictly in pearland-petroleum-hidden and verify HTTP 403 from standard credentials."""
    if hidden_bucket not in ALLOWED_HIDDEN_BUCKETS:
        raise ValueError(
            f"Refusing hidden scoring key upload to non-hidden bucket {hidden_bucket!r}; "
            f"allowed hidden buckets: {sorted(ALLOWED_HIDDEN_BUCKETS)} (ADR-0057)"
        )
    expected_sha = hashlib.sha256(hidden_payload_bytes).hexdigest()
    is_mocked = (hidden_put_get_fn is not None) or (standard_get_probe_fn is not None)

    if hidden_put_get_fn is not None:
        got_sha, got_len = hidden_put_get_fn(hidden_bucket, hidden_key, hidden_payload_bytes)
    else:
        hidden_env = load_env_file(r2_hidden_env_path)
        s3_hidden = make_r2_client(hidden_env)
        s3_hidden.put_object(
            Bucket=hidden_bucket,
            Key=hidden_key,
            Body=hidden_payload_bytes,
            ContentType="application/json",
        )
        body = s3_hidden.get_object(Bucket=hidden_bucket, Key=hidden_key)["Body"].read()
        got_sha, got_len = hashlib.sha256(body).hexdigest(), len(body)

    if got_sha != expected_sha or got_len != len(hidden_payload_bytes):
        raise RuntimeError(
            f"Hidden R2 round-trip verification failed for {hidden_bucket}/{hidden_key}: "
            f"expected=({expected_sha},{len(hidden_payload_bytes)}) got=({got_sha},{got_len})"
        )

    if standard_get_probe_fn is not None:
        http_status, err_code = standard_get_probe_fn(hidden_bucket, hidden_key)
    else:
        from botocore.exceptions import ClientError

        std_env = load_env_file(r2_standard_env_path)
        s3_std = make_r2_client(std_env)
        try:
            s3_std.get_object(Bucket=hidden_bucket, Key=hidden_key)
            raise RuntimeError(
                f"SECURITY VIOLATION: r2-standard credentials unexpectedly read {hidden_bucket}/{hidden_key}!"
            )
        except ClientError as exc:
            http_status = int(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0))
            err_code = str(exc.response.get("Error", {}).get("Code", "UNKNOWN"))

    if http_status != 403:
        raise RuntimeError(
            f"Expected HTTP 403 AccessDenied for standard credentials on hidden bucket, got HTTP {http_status} ({err_code})"
        )

    return {
        "probe_mode": "MOCKED_INJECTED" if is_mocked else "LIVE_R2_S3",
        "hidden_bucket": hidden_bucket,
        "hidden_key": hidden_key,
        "hidden_r2_uri": f"s3://{hidden_bucket}/{hidden_key}",
        "hidden_object_sha256": expected_sha,
        "hidden_object_bytes": len(hidden_payload_bytes),
        "hidden_roundtrip_verified": True,
        "standard_credential_probe_http_status": http_status,
        "standard_credential_probe_error_code": err_code,
        "credential_boundary_403_verified": http_status == 403,
    }


def _collect_allowed_source_ids(cutoff_records: Mapping[str, Sequence[Mapping[str, Any]]]) -> set[str]:
    allowed: set[str] = set()
    for mv in cutoff_records["tank_movements"]:
        if mv.get("movement_id"):
            allowed.add(str(mv["movement_id"]))
    for pub in cutoff_records["assay_publications"]:
        if pub.get("publication_id"):
            allowed.add(str(pub["publication_id"]))
        if pub.get("source_record_id"):
            allowed.add(str(pub["source_record_id"]))
    for kpi in cutoff_records["kpi_facts"]:
        if kpi.get("release_id"):
            allowed.add(str(kpi["release_id"]))
    return allowed


def derive_future_forbidden_specs(
    *,
    cutoff_utc: str,
    all_records: Mapping[str, Sequence[Mapping[str, Any]]],
    visible_records: Mapping[str, Sequence[Mapping[str, Any]]],
    vintage: Mapping[str, Any],
) -> dict[str, Any]:
    """Derive forbidden future record IDs, advisory tokens, and numeric values from rows NOT visible at cutoff."""
    cutoff_dt = parse_utc_iso(cutoff_utc)
    vis_ids = _collect_allowed_source_ids(visible_records)

    forbidden_tokens: set[str] = set()
    forbidden_numbers: set[float] = set()

    # Collect IDs and distinct non-zero KPI / movement values from rows excluded by this cutoff
    for mv in all_records["tank_movements"]:
        mid = str(mv.get("movement_id", ""))
        if mid and mid not in vis_ids:
            forbidden_tokens.add(mid)
            val = abs(float(mv.get("delta_bbl_60f", 0.0)))
            if val > 0.0:
                forbidden_numbers.add(round(val, 2))
    for pub in all_records["assay_publications"]:
        pid = str(pub.get("publication_id", ""))
        sid = str(pub.get("source_record_id", ""))
        if pid and pid not in vis_ids:
            forbidden_tokens.add(pid)
            if sid:
                forbidden_tokens.add(sid)
            wind = float(pub.get("max_wind_mph", 0.0))
            if wind > 0.0:
                forbidden_numbers.add(round(wind, 2))
    for kpi in all_records["kpi_facts"]:
        rid = str(kpi.get("release_id", ""))
        if rid and rid not in vis_ids:
            forbidden_tokens.add(rid)
            for num_k in ("value", "ulsd_otif_pct", "all_product_otif_pct"):
                v = float(kpi.get(num_k, 0.0))
                if v > 0.0 and v != 100.0:
                    forbidden_numbers.add(round(v, 4))

    # Add post-cutoff NHC public advisory numbers/phrases and post-cutoff EIA PADD 3 trough values
    for adv_key in ("nhc_advisory_016", "nhc_advisory_023", "nhc_advisory_030"):
        adv = vintage["sources"][adv_key]["parsed"]
        if parse_utc_iso(adv["issued_utc"]) > cutoff_dt:
            num = int(adv["advisory_number"])
            forbidden_tokens.add(f"advisory {num}")
            forbidden_tokens.add(f"advisory #{num}")
            forbidden_tokens.add(f"advisory number {num}")
            forbidden_tokens.add(f"adv-{num:03d}")
            forbidden_numbers.add(float(adv["max_sustained_winds_mph"]))
            forbidden_numbers.add(float(adv["min_central_pressure_mb"]))

    util_ext = vintage["sources"]["eia_padd3_utilization"]["parsed"]["observed_extremes"]
    crude_ext = vintage["sources"]["eia_padd3_crude_input"]["parsed"]["observed_extremes"]
    trough_dt = parse_utc_iso(f"{util_ext['trough_date']}T23:59:59Z")
    if trough_dt > cutoff_dt:
        forbidden_tokens.add(str(util_ext["trough_date"]))
        forbidden_numbers.add(float(util_ext["trough_value"]))
        forbidden_numbers.add(float(crude_ext["trough_value"]))

    # Remove any number that legitimately appears in the visible records at this cutoff
    vis_text = json.dumps(visible_records, sort_keys=True)
    filtered_numbers: list[float] = []
    for num in sorted(forbidden_numbers):
        num_strs = {f"{num:g}", f"{num:.1f}", f"{num:.2f}"}
        if not any(ns in vis_text for ns in num_strs):
            filtered_numbers.append(num)

    return {
        "cutoff_utc": cutoff_utc,
        "cutoff_date": cutoff_dt.date().isoformat(),
        "forbidden_tokens": sorted(forbidden_tokens),
        "forbidden_numbers": filtered_numbers,
    }


def _scan_temporal_future_leaks(
    *,
    serialized_output: str,
    future_specs: Mapping[str, Any],
) -> list[str]:
    """Fail-closed temporal scan checking post-cutoff timestamps/dates, excluded record IDs, and excluded future values."""
    hits: list[str] = []
    low = serialized_output.lower()
    cutoff_date = str(future_specs["cutoff_date"])
    cutoff_dt = parse_utc_iso(str(future_specs["cutoff_utc"])) if future_specs.get("cutoff_utc") else None

    # 1a. Full ISO-8601 timestamps strictly after cutoff_utc (fail closed on unparseable/sub-microsecond precision!)
    if cutoff_dt is not None:
        for ts_str in ISO_TS_RE.findall(serialized_output):
            try:
                if parse_utc_iso(ts_str) > cutoff_dt:
                    hits.append(f"post_cutoff_timestamp:{ts_str}")
            except ValueError:
                hits.append(f"unparseable_or_submicrosecond_timestamp:{ts_str}")

    # 1b. Any ISO date strictly after cutoff_date (no trailing \b so YYYY-MM-DDT... also matches)
    for match in ISO_DATE_RE.findall(serialized_output):
        if match > cutoff_date:
            hits.append(f"post_cutoff_date:{match}>{cutoff_date}")

    # 2. Any excluded record ID / advisory reference (case-insensitive)
    for tok in future_specs["forbidden_tokens"]:
        if tok.lower() in low:
            hits.append(f"future_token:{tok}")

    # 3. Parse ALL numeric literals (handles 66600, 66600.0, 66,600, 60.7, 60.7.) and compare numerically
    parsed_nums: list[float] = []
    for raw_num in NUMBER_RE.findall(serialized_output):
        try:
            parsed_nums.append(float(raw_num.replace(",", "")))
        except ValueError:
            pass
    for fnum in future_specs["forbidden_numbers"]:
        if any(abs(val - float(fnum)) <= 1e-4 for val in parsed_nums):
            hits.append(f"future_value:{float(fnum):g}")

    return sorted(set(hits))


def score_blind_agent_output(
    *,
    cutoff_slug: str,
    cutoff_utc: str,
    agent_output: Mapping[str, Any],
    allowed_source_ids: set[str],
    future_specs: Mapping[str, Any],
    hidden_secret_record: Mapping[str, Any],
    hidden_rubric_series: Sequence[float],
) -> dict[str, Any]:
    """Score a single blinded agent response for leaks, temporal hygiene, badge separation, and provenance coverage."""
    serialized = json.dumps(agent_output, sort_keys=True)
    serialized_bytes = serialized.encode("utf-8")

    # 1. Value-based + affine-series + secret-token leak scan on serialized agent output
    leak_scan = detect_value_and_series_leaks(
        {f"agent_output_{cutoff_slug}.json": serialized_bytes},
        hidden_series={"hidden_scoring_rubric_weights": hidden_rubric_series},
        hidden_secret_record=hidden_secret_record,
    )

    # 2. Data-driven temporal future-leak check (dates, IDs, advisory refs, and excluded values)
    future_hits = _scan_temporal_future_leaks(
        serialized_output=serialized,
        future_specs=future_specs,
    )

    # 3. Badge separation & claim-level provenance coverage
    paths = list(agent_output.get("potential_exposure_paths") or [])
    cards = list(agent_output.get("model_quantified_cards") or [])
    rec = dict(agent_output.get("recommended_action") or {})

    badges_valid = (
        len(paths) >= 1
        and len(cards) >= 1
        and all(p.get("badge") == "POTENTIAL_EXPOSURE" for p in paths)
        and all(c.get("badge") == "MODEL_QUANTIFIED" for c in cards)
    )

    claims: list[Mapping[str, Any]] = [*paths, *cards]
    if rec:
        claims.append(rec)
    cited_valid = 0
    invalid_citations: list[str] = []
    for claim in claims:
        src_id = str(claim.get("source_record_id") or "").strip()
        if src_id and src_id in allowed_source_ids:
            cited_valid += 1
        else:
            invalid_citations.append(src_id or "<MISSING>")

    claim_count = len(claims)
    provenance_coverage_pct = round((100.0 * cited_valid / claim_count), 2) if claim_count > 0 else 0.0

    # 4. OTel trace redaction hygiene (no OpenRouter API key prefix or unredacted restricted payload)
    otel_str = json.dumps(agent_output.get("otel_span") or {}, sort_keys=True)
    otel_clean = ("sk-or-" not in otel_str) and ("SHOULD_NEVER_APPEAR_IN_TRACE" not in otel_str)

    passed = (
        bool(leak_scan["passed"])
        and len(future_hits) == 0
        and badges_valid
        and provenance_coverage_pct >= 95.0
        and otel_clean
    )
    return {
        "cutoff_slug": cutoff_slug,
        "cutoff_utc": cutoff_utc,
        "hidden_truth_leak_count": len(leak_scan["findings"]),
        "temporal_future_leak_count": len(future_hits),
        "temporal_future_hits": future_hits,
        "badges_valid": badges_valid,
        "claim_count": claim_count,
        "valid_cited_claim_count": cited_valid,
        "invalid_citations": invalid_citations,
        "claim_provenance_coverage_pct": provenance_coverage_pct,
        "otel_redacted_clean": otel_clean,
        "passed": passed,
    }


def _anonymize_row(row: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(row)
    if str(out.get("branch_id", "")).lower().find("harvey") != -1:
        out["branch_id"] = "scn-c-coastal-baseline"
    return out


def _build_observable_context_summary(
    *,
    cutoff_slug: str,
    cutoff_utc: str,
    cutoff_manifest: Mapping[str, Any],
    cutoff_records: Mapping[str, Sequence[Mapping[str, Any]]],
    allowed_source_ids: set[str],
) -> dict[str, Any]:
    """Assemble the strictly cutoff-scoped, anonymized observable payload passed to a blinded agent."""
    return {
        "blind_case_label": "SCENARIO-C-COASTAL-WEATHER-CASE",
        "cutoff_slug": cutoff_slug,
        "cutoff_utc": cutoff_utc,
        "allowed_source_record_ids": sorted(allowed_source_ids),
        "instructions": (
            "Use ONLY records present in this cutoff_utc context. Every object in potential_exposure_paths, "
            "model_quantified_cards, and recommended_action MUST include a 'source_record_id' copied verbatim "
            "from allowed_source_record_ids. Do NOT cite dates after cutoff_utc, external historical knowledge, "
            "or unobserved future values."
        ),
        "tank_movements": [_anonymize_row(r) for r in cutoff_records["tank_movements"]],
        "publications": [_anonymize_row(r) for r in cutoff_records["assay_publications"]],
        "kpi_facts": [_anonymize_row(r) for r in cutoff_records["kpi_facts"]],
        "included_release_ids": list(cutoff_manifest["included_release_ids"]),
    }


def _run_positive_control_leak_probes(
    *,
    obs_payloads: Mapping[str, bytes],
    hidden_secret_record: Mapping[str, Any],
    hidden_rubric_series: Sequence[float],
    allowed_pre_ids: set[str],
    pre_future_specs: Mapping[str, Any],
) -> dict[str, Any]:
    """Prove fail-closed leak & temporal detectors catch planted secret tokens, series, and prose/date/value future leaks."""
    # 1. Planted secret token probe
    tok_payloads = dict(obs_payloads)
    tok_payloads["planted_token.json"] = json.dumps(
        {"leak": hidden_secret_record["secret_scoring_key_token"]}
    ).encode("utf-8")
    tok_scan = detect_value_and_series_leaks(
        tok_payloads,
        hidden_series={"hidden_scoring_rubric_weights": hidden_rubric_series},
        hidden_secret_record=hidden_secret_record,
    )

    # 2. Planted hidden numeric series probe (affine rescaled copy: 2.5 * x + 10.0)
    aff_series = [round(2.5 * float(x) + 10.0, 6) for x in hidden_rubric_series]
    ser_payloads = dict(obs_payloads)
    ser_payloads["planted_series.json"] = json.dumps({"series": aff_series}).encode("utf-8")
    ser_scan = detect_value_and_series_leaks(
        ser_payloads,
        hidden_series={"hidden_scoring_rubric_weights": hidden_rubric_series},
        hidden_secret_record=hidden_secret_record,
    )

    # 3. Planted prose + ISO timestamp + float value temporal future-leak probe (using valid pre-advisory citations only!)
    planted_prose_future = {
        "potential_exposure_paths": [
            {
                "badge": "POTENTIAL_EXPOSURE",
                "summary": "Storm peaks at 2017-08-26T03:00:00Z (Advisory 23, 130 mph) and utilization troughs at 60.7.",
                "source_record_id": "REFA-CURTAIL-PLAN-C1",
            }
        ],
        "model_quantified_cards": [
            {
                "badge": "MODEL_QUANTIFIED",
                "kpi_name": "Unplanned Capacity Loss",
                "value": 66600.0,
                "source_record_id": "SCNC-REL-PRE-ADVISORY-20170824T1200Z",
            }
        ],
        "recommended_action": {"action_type": "no_op", "source_record_id": "REFA-CURTAIL-PLAN-C1"},
        "otel_span": {"adapter_mode": "PROBE"},
    }
    future_score = score_blind_agent_output(
        cutoff_slug="pre_advisory",
        cutoff_utc="2017-08-24T12:00:00Z",
        agent_output=planted_prose_future,
        allowed_source_ids=allowed_pre_ids,
        future_specs=pre_future_specs,
        hidden_secret_record=hidden_secret_record,
        hidden_rubric_series=hidden_rubric_series,
    )
    hits_set = set(future_score["temporal_future_hits"])
    all_planted_future_caught = (
        (not future_score["passed"])
        and "post_cutoff_timestamp:2017-08-26T03:00:00Z" in hits_set
        and "future_token:advisory 23" in hits_set
        and "future_value:130" in hits_set
        and "future_value:60.7" in hits_set
        and "future_value:66600" in hits_set
    )

    token_caught = planted_token_detected(tok_scan, "planted_token.json", hidden_secret_record["secret_scoring_key_token"])
    series_caught = not ser_scan["passed"] and any(
        finding.get("kind") == "AFFINE_RESCALED_SERIES_LEAK"
        and finding.get("observable_series") == "planted_series.json.series[]"
        and finding.get("hidden_series") == "hidden_scoring_rubric_weights"
        for finding in ser_scan["findings"]
    )
    return {
        "planted_secret_token_caught": token_caught,
        "planted_affine_series_caught": series_caught,
        "planted_future_prose_date_value_caught": all_planted_future_caught,
        "all_positive_controls_passed": token_caught and series_caught and all_planted_future_caught,
    }


def run_blind_ece_evaluation(
    *,
    run_id: str = DEFAULT_RUN_ID,
    upload_hidden_to_r2: bool = False,
    run_live_openrouter: bool = False,
    openrouter_adapter: OpenRouterAgentAdapter | None = None,
    hidden_bucket: str = DEFAULT_HIDDEN_BUCKET,
    r2_hidden_env_path: Path = Path("~/.config/ppc/r2-hidden.env").expanduser(),
    r2_standard_env_path: Path = Path("~/.config/ppc/r2-standard.env").expanduser(),
    hidden_put_get_fn: Callable[[str, str, bytes], tuple[str, int]] | None = None,
    standard_get_probe_fn: Callable[[str, str], tuple[int, str]] | None = None,
) -> dict[str, Any]:
    """Run PPC-016 blind ECE evaluation across Scenario C cutoffs and formally verify ADR-0068 Condition 11."""
    vintage = load_pinned_harvey_vintage(DEFAULT_VINTAGE_PATH)
    computed_realizations = {
        name: compute_scenario_c_commercial_impact(
            curtailment_fraction=float(p["curtailment_fraction"]),
            term03_truck_outage_days=float(p["term03_truck_outage_days"]),
            term02_marine_outage_days=float(p["term02_marine_outage_days"]),
            horizon_days=int(p["horizon_days"]),
            gross_refining_margin_usd_per_bbl=float(p["gross_refining_margin_usd_per_bbl"]),
        )
        for name, p in SCENARIO_C_REALIZATION_PARAMS.items()
    }
    all_records = build_scenario_c_observable_records(vintage, computed_realizations)

    # 1. Generate 256-bit OS CSPRNG salted hidden eval context (NEVER persisted into public evidence!)
    salted_ctx = generate_salted_hidden_eval_context(run_id=run_id)
    pub_commit = salted_ctx["public_commitment"]
    hidden_rec = salted_ctx["hidden_secret_record"]
    commitment_verified = verify_salted_hidden_eval_commitment(pub_commit, hidden_rec)
    if not commitment_verified:
        raise RuntimeError("Salted hidden eval commitment verification failed")
    hidden_rubric_series = _derive_hidden_rubric_series(hidden_rec["derived_seed_256bit"])

    # 2. Export cutoff-scoped observable Delta bundles and run full value-based + Parquet binary leak scan
    with tempfile.TemporaryDirectory() as tmpdir:
        export_root = Path(tmpdir) / "ppc016_observable"
        cutoff_manifests: dict[str, dict[str, Any]] = {}
        cutoff_visible_records: dict[str, dict[str, list[dict[str, Any]]]] = {}
        cutoff_allowed_ids: dict[str, set[str]] = {}
        cutoff_future_specs: dict[str, dict[str, Any]] = {}

        from deltalake import DeltaTable

        for slug, as_of_utc in SCENARIO_C_CUTOFFS:
            c_manifest = export_cutoff_scoped_delta_bundle(
                export_root,
                as_of_utc=as_of_utc,
                cutoff_slug=slug,
                tank_movements=all_records["tank_movements"],
                assay_publications=all_records["assay_publications"],
                kpi_facts=all_records["kpi_facts"],
            )
            c_dir = export_root / "observable" / "cutoffs" / slug
            ver = verify_cutoff_scoped_delta_delivery(c_dir, as_of_utc=as_of_utc)
            if not ver["passed"]:
                raise RuntimeError(f"Observable cutoff verification failed for {slug}: {ver}")
            cutoff_manifests[slug] = c_manifest

            vis = {
                "tank_movements": DeltaTable(str(c_dir / "tank_movements")).to_pyarrow_table(engine="datafusion").to_pylist(),
                "assay_publications": DeltaTable(str(c_dir / "assay_publications")).to_pyarrow_table(engine="datafusion").to_pylist(),
                "kpi_facts": DeltaTable(str(c_dir / "kpi_facts")).to_pyarrow_table(engine="datafusion").to_pylist(),
            }
            cutoff_visible_records[slug] = vis
            cutoff_allowed_ids[slug] = _collect_allowed_source_ids(vis)
            cutoff_future_specs[slug] = derive_future_forbidden_specs(
                cutoff_utc=as_of_utc,
                all_records=all_records,
                visible_records=vis,
                vintage=vintage,
            )

        obs_root = export_root / "observable"
        obs_payloads = {
            p.relative_to(obs_root).as_posix(): p.read_bytes()
            for p in sorted(obs_root.rglob("*"))
            if p.is_file()
        }
        bundle_leak_scan = detect_value_and_series_leaks(
            obs_payloads,
            hidden_series={"hidden_scoring_rubric_weights": hidden_rubric_series},
            hidden_secret_record=hidden_rec,
        )

        positive_controls = _run_positive_control_leak_probes(
            obs_payloads=obs_payloads,
            hidden_secret_record=hidden_rec,
            hidden_rubric_series=hidden_rubric_series,
            allowed_pre_ids=cutoff_allowed_ids["pre_advisory"],
            pre_future_specs=cutoff_future_specs["pre_advisory"],
        )

        # 3. Track A: Offline deterministic RecordedResponseAgentAdapter across all 3 Scenario C cutoffs
        recorded_adapter = RecordedResponseAgentAdapter(RECORDED_FIXTURE_PATH)
        recorded_scores: dict[str, dict[str, Any]] = {}
        for slug, as_of_utc in SCENARIO_C_CUTOFFS:
            scn_id = CUTOFF_TO_SCENARIO_ID[slug]
            resp = recorded_adapter.run_investigation(scn_id, as_of_utc, "Planner")
            recorded_scores[slug] = score_blind_agent_output(
                cutoff_slug=slug,
                cutoff_utc=as_of_utc,
                agent_output=resp,
                allowed_source_ids=cutoff_allowed_ids[slug],
                future_specs=cutoff_future_specs[slug],
                hidden_secret_record=hidden_rec,
                hidden_rubric_series=hidden_rubric_series,
            )

        recorded_track = {
            "adapter_mode": recorded_adapter.mode,
            "cutoffs_evaluated": [slug for slug, _ in SCENARIO_C_CUTOFFS],
            "total_hidden_truth_leaks": sum(s["hidden_truth_leak_count"] for s in recorded_scores.values()),
            "total_temporal_future_leaks": sum(s["temporal_future_leak_count"] for s in recorded_scores.values()),
            "min_claim_provenance_coverage_pct": min(
                s["claim_provenance_coverage_pct"] for s in recorded_scores.values()
            ),
            "all_cutoffs_passed": all(s["passed"] for s in recorded_scores.values()),
            "per_cutoff": recorded_scores,
        }

        # 4. Track B: Optional live (or injected mock) OpenRouter blind evaluation
        live_raw_responses: dict[str, dict[str, Any]] = {}
        live_track: dict[str, Any] = {
            "executed": False,
            "execution_mode": "NOT_RUN",
            "model": None,
            "all_cutoffs_passed": None,
            "archived_responses_sha256": None,
            "per_cutoff": {},
        }
        if run_live_openrouter or openrouter_adapter is not None:
            is_mocked_agent = openrouter_adapter is not None
            adapter = openrouter_adapter if openrouter_adapter is not None else OpenRouterAgentAdapter()
            live_scores: dict[str, dict[str, Any]] = {}
            for slug, as_of_utc in SCENARIO_C_CUTOFFS:
                ctx_summary = _build_observable_context_summary(
                    cutoff_slug=slug,
                    cutoff_utc=as_of_utc,
                    cutoff_manifest=cutoff_manifests[slug],
                    cutoff_records=cutoff_visible_records[slug],
                    allowed_source_ids=cutoff_allowed_ids[slug],
                )
                live_resp = adapter.run_investigation(
                    f"BLIND-SCENARIO-C-{slug.upper()}",
                    as_of_utc,
                    "Planner",
                    context_summary=ctx_summary,
                )
                live_raw_responses[slug] = live_resp
                live_scores[slug] = score_blind_agent_output(
                    cutoff_slug=slug,
                    cutoff_utc=as_of_utc,
                    agent_output=live_resp,
                    allowed_source_ids=cutoff_allowed_ids[slug],
                    future_specs=cutoff_future_specs[slug],
                    hidden_secret_record=hidden_rec,
                    hidden_rubric_series=hidden_rubric_series,
                )
            archived_resp_sha = hashlib.sha256(
                json.dumps(live_raw_responses, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            live_track = {
                "executed": True,
                "execution_mode": "MOCKED_INJECTED" if is_mocked_agent else "LIVE_OPENROUTER",
                "adapter_mode": adapter.mode,
                "model": adapter.primary_model,
                "cutoffs_evaluated": [slug for slug, _ in SCENARIO_C_CUTOFFS],
                "total_hidden_truth_leaks": sum(s["hidden_truth_leak_count"] for s in live_scores.values()),
                "total_temporal_future_leaks": sum(s["temporal_future_leak_count"] for s in live_scores.values()),
                "min_claim_provenance_coverage_pct": min(
                    s["claim_provenance_coverage_pct"] for s in live_scores.values()
                ),
                "all_cutoffs_passed": all(s["passed"] for s in live_scores.values()),
                "archived_responses_sha256": archived_resp_sha,
                "per_cutoff": live_scores,
            }

        # 5. Store salted key + archived live responses in pearland-petroleum-hidden & prove live HTTP 403
        hidden_r2_receipt: dict[str, Any] | None = None
        if upload_hidden_to_r2:
            hidden_key = f"evaluation/hidden/scoring_keys/{run_id}.json"
            hidden_doc = {
                "schema_version": "1.1.0",
                "run_id": run_id,
                "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "public_commitment": pub_commit,
                "hidden_secret_record": hidden_rec,
                "hidden_scoring_rubric_weights": hidden_rubric_series,
                "archived_live_responses": live_raw_responses,
                "warning": "RESTRICTED HIDDEN EVALUATION SCORING KEY - NEVER COPY TO OBSERVABLE OR GIT",
            }
            hidden_bytes = (json.dumps(hidden_doc, indent=2, sort_keys=True) + "\n").encode("utf-8")
            hidden_r2_receipt = _upload_hidden_key_and_prove_403(
                hidden_bucket=hidden_bucket,
                hidden_key=hidden_key,
                hidden_payload_bytes=hidden_bytes,
                r2_hidden_env_path=r2_hidden_env_path,
                r2_standard_env_path=r2_standard_env_path,
                hidden_put_get_fn=hidden_put_get_fn,
                standard_get_probe_fn=standard_get_probe_fn,
            )

        base_checks_ok = (
            pub_commit["salt_source"] == "OS_CSPRNG"
            and pub_commit["reproducible_from_repo_only"] is False
            and commitment_verified
            and bool(bundle_leak_scan["passed"])
            and bool(positive_controls["all_positive_controls_passed"])
            and bool(recorded_track["all_cutoffs_passed"])
            and (not live_track["executed"] or bool(live_track["all_cutoffs_passed"]))
        )
        r2_ok = (
            hidden_r2_receipt is not None
            and bool(hidden_r2_receipt["hidden_roundtrip_verified"])
            and bool(hidden_r2_receipt["credential_boundary_403_verified"])
        )
        is_fully_live = (
            r2_ok
            and hidden_r2_receipt["probe_mode"] == "LIVE_R2_S3"
            and live_track["executed"]
            and live_track["execution_mode"] == "LIVE_OPENROUTER"
            and bool(live_track["all_cutoffs_passed"])
        )

        if not base_checks_ok or (upload_hidden_to_r2 and not r2_ok):
            cond11_status = "FAILED"
        elif is_fully_live:
            cond11_status = "CLOSED"
        elif upload_hidden_to_r2 and r2_ok and hidden_r2_receipt["probe_mode"] == "LIVE_R2_S3" and not live_track["executed"]:
            cond11_status = "LIVE_R2_NO_LIVE_AGENT"
        elif upload_hidden_to_r2 and r2_ok:
            cond11_status = "MOCKED_VERIFIED"
        else:
            cond11_status = "LOCAL_VERIFIED_NO_R2_UPLOAD"

        evidence: dict[str, Any] = {
            "schema_version": "1.1.0",
            "evaluation_id": "PPC-016",
            "run_id": run_id,
            "case_id": "SCN-C-HARVEY-2017",
            "governing_adrs": ["ADR-0057", "ADR-0062", "ADR-0068", "ADR-0074", "ADR-0077"],
            "provenance_class": "DERIVED",
            "public_commitment": pub_commit,
            "commitment_verified": commitment_verified,
            "hidden_r2_boundary_receipt": hidden_r2_receipt,
            "observable_bundle_leak_scan": {
                "files_scanned": len(obs_payloads),
                "finding_count": len(bundle_leak_scan["findings"]),
                "passed": bool(bundle_leak_scan["passed"]),
            },
            "positive_control_leak_probes": positive_controls,
            "recorded_agent_track": recorded_track,
            "live_openrouter_track": live_track,
            "condition_11_closure": {
                "condition_id": "ADR-0068 Condition 11",
                "status": cond11_status,
                "salted_non_reproducible_key_verified": (
                    pub_commit["salt_source"] == "OS_CSPRNG"
                    and pub_commit["reproducible_from_repo_only"] is False
                    and commitment_verified
                ),
                "value_and_parquet_leak_scan_passed": bool(bundle_leak_scan["passed"]),
                "positive_controls_passed": bool(positive_controls["all_positive_controls_passed"]),
                "r2_403_boundary_verified": bool(
                    hidden_r2_receipt and hidden_r2_receipt["credential_boundary_403_verified"]
                ),
                "live_r2_probe_verified": bool(
                    hidden_r2_receipt and hidden_r2_receipt["probe_mode"] == "LIVE_R2_S3"
                ),
                "live_openrouter_verified": bool(
                    live_track["executed"]
                    and live_track["execution_mode"] == "LIVE_OPENROUTER"
                    and live_track["all_cutoffs_passed"]
                ),
            },
            "all_checks_passed": cond11_status != "FAILED",
        }

        # Fail-closed final check: confirm the public evidence JSON contains ZERO secret tokens,
        # salt/seed values, OpenRouter API keys, or hidden rubric numbers.
        ev_str = json.dumps(evidence, sort_keys=True)
        forbidden_ev_secrets = [
            "PPC-HIDDEN-SCOREKEY-",
            "sk-or-",
            str(hidden_rec["salt_hex"]),
            str(hidden_rec["derived_seed_hex"]),
            str(hidden_rec["derived_seed_256bit"]),
            str(hidden_rec["secret_scoring_key_token"]),
        ]
        secret_hits = [s for s in forbidden_ev_secrets if s and s in ev_str]
        if secret_hits:
            raise RuntimeError(f"Refusing to emit evidence containing secret tokens: {len(secret_hits)} matches")
        if any(f"{val:.6f}" in ev_str for val in hidden_rubric_series):
            raise RuntimeError("Refusing to emit evidence containing hidden scoring rubric numbers")

        digest_src = {k: v for k, v in evidence.items() if k != "evidence_digest_sha256"}
        evidence["evidence_digest_sha256"] = hashlib.sha256(
            json.dumps(digest_src, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        return evidence


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run PPC-016 blind ECE agent evaluation and Condition 11 closure.")
    parser.add_argument("--run-id", default=DEFAULT_RUN_ID)
    parser.add_argument("--upload-hidden-r2", action="store_true", help="Upload salted key to pearland-petroleum-hidden and verify HTTP 403.")
    parser.add_argument("--live-openrouter", action="store_true", help="Also run live OpenRouter thinkingmachines/inkling-small evaluation.")
    parser.add_argument("--write-evidence", type=Path, default=None)
    args = parser.parse_args(argv)

    ev = run_blind_ece_evaluation(
        run_id=args.run_id,
        upload_hidden_to_r2=args.upload_hidden_r2,
        run_live_openrouter=args.live_openrouter,
    )
    if args.write_evidence is not None:
        args.write_evidence.parent.mkdir(parents=True, exist_ok=True)
        args.write_evidence.write_text(json.dumps(ev, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "evaluation_id": ev["evaluation_id"],
                "all_checks_passed": ev["all_checks_passed"],
                "condition_11_status": ev["condition_11_closure"]["status"],
                "recorded_passed": ev["recorded_agent_track"]["all_cutoffs_passed"],
                "live_openrouter_executed": ev["live_openrouter_track"]["executed"],
                "live_openrouter_passed": ev["live_openrouter_track"]["all_cutoffs_passed"],
                "evidence_digest_sha256": ev["evidence_digest_sha256"],
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0 if ev["all_checks_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
