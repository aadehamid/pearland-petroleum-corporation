#!/usr/bin/env python3
"""Phase 2 WorldExportBundle v2 Delta `_delta_log/` Builder, 43k Calibration Runner, and Two-Bucket R2 Publisher (ADR-0068 Cond. 11-12, ADR-0074 D-05).

Builds and certifies the Phase 2 v2 observable bundle (`PPC-BUNDLE-V2-SLICE1-PHASE2-20261129`) without
modifying any v1 exporter or Slice 1 golden file:
- Runs `benchmark_43k_row_leak_detector(n_rows=43200)` and enforces 0 false positives and 100% recall.
- Emits native Delta Lake tables (`_delta_log/00000000000000000000.json` + snappy Parquet) plus
  `epm_kpi_fixture.json` and `cutoff_manifest.json` for all four Scenario B cutoffs:
  `07:30Z`, `10:00Z`, `13:12Z`, and `13:15Z`.
- Verifies every cutoff directory fail-closed via `verify_cutoff_scoped_delta_delivery`.
- Generates a 256-bit OS CSPRNG salted hidden evaluation context (`generate_salted_hidden_eval_context`).
- Scans every observable object (Delta logs, Parquet files, EPM fixtures, manifests) with
  `detect_value_and_series_leaks` before any upload.
- Publishes hidden-first to Cloudflare R2 via `cf -q r2 objects put` with `[10007]` overwrite guards:
  1. Salted hidden context -> EXCLUSIVELY `pearland-petroleum-hidden`
     (`evaluation/hidden/world_bundle/<bundle_id>/hidden_eval_secret_context.json`) + SHA-256 readback.
  2. All observable Delta cutoff files + `bundle_manifest.json` -> `pearland-petroleum-corp`
     (`exports/world_bundle/observable/<bundle_id>/...`) + SHA-256 readback on every object.
- Commits only the non-secret certification record `fixtures/golden/wp8b_phase2_v2_r2_certification_evidence.json`.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from typing import Any

from evaluations.v2_boundary_audit import load_hidden_realism_priors_v2
from evaluations.world_export_bundle_v2 import (
    benchmark_43k_row_leak_detector,
    build_canonical_scenario_b_observable_records,
    detect_value_and_series_leaks,
    export_cutoff_scoped_delta_bundle,
    generate_salted_hidden_eval_context,
    verify_cutoff_scoped_delta_delivery,
    verify_salted_hidden_eval_commitment,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BUNDLE_ID = "PPC-BUNDLE-V2-SLICE1-PHASE2-20261129"
DEFAULT_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "wp8b_phase2_v2_r2_certification_evidence.json"
OBSERVABLE_BUCKET = "pearland-petroleum-corp"
HIDDEN_BUCKET = "pearland-petroleum-hidden"
HIDDEN_CONTEXT_CANARY = "PPC_HIDDEN_PHASE2_V2_BUNDLE_SECRET_CONTEXT_DO_NOT_EXPORT"

SCENARIO_B_CUTOFFS: tuple[tuple[str, str], ...] = (
    ("cutoff_0730z", "2026-06-15T07:30:00Z"),
    ("cutoff_1000z", "2026-06-15T10:00:00Z"),
    ("cutoff_1312z", "2026-06-15T13:12:00Z"),
    ("cutoff_1315z", "2026-06-15T13:15:00Z"),
)


def _content_type_for(rel_path: str) -> str:
    low = rel_path.lower()
    if low.endswith(".parquet"):
        return "application/octet-stream"
    if low.endswith(".json"):
        return "application/json"
    return "application/octet-stream"


def _cf_r2_object_exists(bucket: str, key: str) -> bool:
    proc = subprocess.run(
        ["cf", "-q", "r2", "objects", "get", key, "--bucket-name", bucket],
        capture_output=True,
        check=False,
        timeout=60,
    )
    if proc.returncode == 0:
        return True
    err = proc.stderr.decode("utf-8", "replace").lower()
    if "[10007]" in err or "the specified key does not exist" in err:
        return False
    raise RuntimeError(f"cf r2 existence check failed for {bucket}/{key} (exit {proc.returncode}): {err.strip()}")


def _cf_r2_put(bucket: str, key: str, file_path: Path, content_type: str) -> dict[str, Any]:
    proc = subprocess.run(
        [
            "cf",
            "-q",
            "r2",
            "objects",
            "put",
            key,
            "--bucket-name",
            bucket,
            "--file",
            str(file_path),
            "--content-type",
            content_type,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"cf r2 objects put failed for {bucket}/{key}: {proc.stderr.strip()}")
    return json.loads(proc.stdout)


def _cf_r2_get_sha256(bucket: str, key: str) -> tuple[str, int]:
    proc = subprocess.run(
        ["cf", "-q", "r2", "objects", "get", key, "--bucket-name", bucket],
        capture_output=True,
        check=False,
        timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"cf r2 objects get failed for {bucket}/{key}: {proc.stderr.decode('utf-8', 'replace')}")
    return hashlib.sha256(proc.stdout).hexdigest(), len(proc.stdout)


def _extract_hidden_prior_fingerprints() -> dict[str, list[float]]:
    """Build numeric fingerprint vectors from hidden realism priors for Condition 11 leak auditing."""
    priors = load_hidden_realism_priors_v2()
    wm2 = priors["wm2_fcc_campaign_priors"]["input_disturbances"]
    fingerprints: dict[str, list[float]] = {}
    for key in ("cdu", "f_oil_ex", "t_feed_ex", "u_sv_trim", "f_air_trim"):
        block = wm2.get(key, {})
        vec = [float(v) for v in block.values() if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if len(vec) >= 4:
            fingerprints[f"wm2_disturbance_{key}"] = vec
    return fingerprints


def build_phase2_v2_delta_bundle(
    work_dir: Path,
    *,
    bundle_id: str = DEFAULT_BUNDLE_ID,
    run_43k_calibration: bool = True,
) -> dict[str, Any]:
    """Assemble, Delta-verify, and Condition 11 leak-audit the Phase 2 v2 Delta bundle."""
    calibration: dict[str, Any] | None = None
    if run_43k_calibration:
        calibration = benchmark_43k_row_leak_detector(n_rows=43200, seed=20261129)
        if not calibration["passed"]:
            raise RuntimeError(f"43k leak-detector calibration failed: {calibration}")

    records = build_canonical_scenario_b_observable_records()
    created_at_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    cutoff_summaries: dict[str, dict[str, Any]] = {}
    for slug, as_of_utc in SCENARIO_B_CUTOFFS:
        manifest = export_cutoff_scoped_delta_bundle(
            work_dir,
            as_of_utc=as_of_utc,
            cutoff_slug=slug,
            tank_movements=records["tank_movements"],
            assay_publications=records["assay_publications"],
            kpi_facts=records["kpi_facts"],
        )
        cdir = work_dir / "observable" / "cutoffs" / slug
        vrep = verify_cutoff_scoped_delta_delivery(cdir, as_of_utc=as_of_utc)
        if not vrep["passed"]:
            raise RuntimeError(f"Delta cutoff verification failed for {slug}: {vrep['violations']}")
        cutoff_summaries[slug] = {
            "as_of_utc": as_of_utc,
            "delivery_format": "delta",
            "tank_movements_count": manifest["tank_movements_count"],
            "assay_publications_count": manifest["assay_publications_count"],
            "kpi_facts_count": manifest["kpi_facts_count"],
            "included_publication_ids": manifest["included_publication_ids"],
            "included_release_ids": manifest["included_release_ids"],
            "delta_tables_verified": vrep["delta_tables_verified"],
            "rows_checked": vrep["rows_checked"],
            "file_count": len(manifest["files"]) + 1,
        }

    salted_ctx = generate_salted_hidden_eval_context(
        run_id=bundle_id,
        base_label="ppc-phase2-v2-delta-bundle",
    )
    if not verify_salted_hidden_eval_commitment(
        salted_ctx["public_commitment"], salted_ctx["hidden_secret_record"]
    ):
        raise RuntimeError("Salted hidden evaluation commitment verification failed")

    # Write top-level observable bundle_manifest.json (contains ONLY public commitment, never secrets)
    obs_root = work_dir / "observable"
    obs_files_pre = sorted(p for p in obs_root.rglob("*") if p.is_file())
    bundle_manifest = {
        "schema_version": "2.0.0",
        "bundle_id": bundle_id,
        "created_at_utc": created_at_utc,
        "provenance_class": "DERIVED",
        "delivery_format": "delta",
        "governing_adrs": ["ADR-0057", "ADR-0068", "ADR-0074"],
        "salted_hidden_eval_commitment": salted_ctx["public_commitment"],
        "cutoffs": cutoff_summaries,
        "observable_file_digests": {
            p.relative_to(obs_root).as_posix(): {
                "bytes": p.stat().st_size,
                "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
            }
            for p in obs_files_pre
        },
    }
    manifest_path = obs_root / "bundle_manifest.json"
    manifest_path.write_text(json.dumps(bundle_manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    # Gather EVERY observable file bytes for fail-closed Condition 11 leak scan
    observable_payloads: dict[str, bytes] = {}
    for p in sorted(f for f in obs_root.rglob("*") if f.is_file()):
        rel = p.relative_to(obs_root).as_posix()
        observable_payloads[rel] = p.read_bytes()

    hidden_payload_obj = {
        "schema_version": "2.0.0",
        "bundle_id": bundle_id,
        "created_at_utc": created_at_utc,
        "canary": HIDDEN_CONTEXT_CANARY,
        "salted_hidden_eval_context": salted_ctx,
    }
    hidden_bytes = (json.dumps(hidden_payload_obj, indent=2, sort_keys=True) + "\n").encode("utf-8")

    leak_report = detect_value_and_series_leaks(
        observable_payloads,
        hidden_series={},
        hidden_prior_fingerprints=_extract_hidden_prior_fingerprints(),
        hidden_secret_tokens=[HIDDEN_CONTEXT_CANARY],
        hidden_secret_record=salted_ctx["hidden_secret_record"],
    )
    if not leak_report["passed"]:
        raise RuntimeError(f"Condition 11 leak scan failed on Phase 2 v2 bundle: {leak_report['findings']}")

    return {
        "bundle_id": bundle_id,
        "created_at_utc": created_at_utc,
        "calibration_43k": calibration,
        "cutoff_summaries": cutoff_summaries,
        "salted_public_commitment": salted_ctx["public_commitment"],
        "observable_payloads": observable_payloads,
        "hidden_bytes": hidden_bytes,
        "hidden_sha256": hashlib.sha256(hidden_bytes).hexdigest(),
        "leak_report": {
            "passed": leak_report["passed"],
            "finding_count": leak_report["finding_count"],
            "observable_files_scanned": leak_report["observable_files_scanned"],
            "observable_numeric_series_extracted": leak_report["observable_numeric_series_extracted"],
        },
    }


def publish_phase2_v2_delta_bundle_to_r2(
    *,
    bundle_id: str = DEFAULT_BUNDLE_ID,
    evidence_path: Path = DEFAULT_EVIDENCE_PATH,
    allow_overwrite: bool = False,
    run_43k_calibration: bool = True,
) -> dict[str, Any]:
    """Build, leak-scan, publish hidden-first to both R2 buckets, verify SHA-256 readback, and write evidence."""
    hidden_key = f"evaluation/hidden/world_bundle/{bundle_id}/hidden_eval_secret_context.json"
    obs_prefix = f"exports/world_bundle/observable/{bundle_id}"
    obs_manifest_key = f"{obs_prefix}/bundle_manifest.json"

    if not allow_overwrite:
        if _cf_r2_object_exists(HIDDEN_BUCKET, hidden_key) or _cf_r2_object_exists(OBSERVABLE_BUCKET, obs_manifest_key):
            raise FileExistsError(
                f"Phase 2 v2 bundle {bundle_id!r} already exists in R2; choose a new --bundle-id or pass --allow-overwrite"
            )

    with tempfile.TemporaryDirectory(prefix="ppc-phase2-v2-delta-") as td:
        tdir = Path(td)
        built = build_phase2_v2_delta_bundle(
            tdir,
            bundle_id=bundle_id,
            run_43k_calibration=run_43k_calibration,
        )

        # Step 1: Upload and round-trip verify HIDDEN context FIRST
        hid_file = tdir / "hidden_eval_secret_context.json"
        hid_file.write_bytes(built["hidden_bytes"])
        hid_put = _cf_r2_put(HIDDEN_BUCKET, hidden_key, hid_file, "application/json")
        hid_rt_sha, hid_rt_len = _cf_r2_get_sha256(HIDDEN_BUCKET, hidden_key)
        if hid_rt_sha != built["hidden_sha256"] or hid_rt_len != len(built["hidden_bytes"]):
            raise RuntimeError("Hidden v2 secret context round-trip SHA-256 mismatch")

        # Step 2: Upload and round-trip verify EVERY observable file (Delta logs, Parquet, EPM JSON, manifests)
        obs_root = tdir / "observable"
        uploaded_obs_objects: list[dict[str, Any]] = []
        delta_log_count = 0
        parquet_count = 0

        for rel_path, raw_bytes in sorted(built["observable_payloads"].items()):
            r2_key = f"{obs_prefix}/{rel_path}"
            local_file = obs_root / rel_path
            put_res = _cf_r2_put(OBSERVABLE_BUCKET, r2_key, local_file, _content_type_for(rel_path))
            rt_sha, rt_len = _cf_r2_get_sha256(OBSERVABLE_BUCKET, r2_key)
            expected_sha = hashlib.sha256(raw_bytes).hexdigest()
            if rt_sha != expected_sha or rt_len != len(raw_bytes):
                raise RuntimeError(f"Observable R2 round-trip SHA-256 mismatch for {r2_key}")
            if "/_delta_log/" in rel_path:
                delta_log_count += 1
            elif rel_path.endswith(".parquet"):
                parquet_count += 1
            uploaded_obs_objects.append(
                {
                    "relative_path": rel_path,
                    "object_key": r2_key,
                    "bytes": rt_len,
                    "sha256": rt_sha,
                    "etag": put_res.get("etag"),
                    "round_trip_verified": True,
                }
            )

    attestation: dict[str, Any] = {
        "schema_version": "2.0.0",
        "bundle_id": bundle_id,
        "created_at_utc": built["created_at_utc"],
        "provenance_class": "DERIVED",
        "delivery_format": "delta",
        "governing_adrs": ["ADR-0057", "ADR-0068", "ADR-0074"],
        "conditions_addressed": ["ADR-0068 Condition 11", "ADR-0068 Condition 12"],
        "calibration_43k_row_scale": built["calibration_43k"],
        "leak_scan_summary": built["leak_report"],
        "salted_hidden_eval_commitment": built["salted_public_commitment"],
        "cutoffs": built["cutoff_summaries"],
        "hidden_r2_publication": {
            "bucket": HIDDEN_BUCKET,
            "object_key": hidden_key,
            "bytes": hid_rt_len,
            "sha256": hid_rt_sha,
            "etag": hid_put.get("etag"),
            "round_trip_verified": True,
        },
        "observable_r2_publication": {
            "bucket": OBSERVABLE_BUCKET,
            "prefix": f"{obs_prefix}/",
            "total_objects_uploaded": len(uploaded_obs_objects),
            "delta_log_objects_uploaded": delta_log_count,
            "parquet_objects_uploaded": parquet_count,
            "all_objects_round_trip_verified": all(o["round_trip_verified"] for o in uploaded_obs_objects),
            "objects": uploaded_obs_objects,
        },
    }
    canonical = json.dumps(attestation, sort_keys=True, separators=(",", ":")).encode("utf-8")
    attestation["evidence_digest_sha256"] = hashlib.sha256(canonical).hexdigest()
    evidence_path.write_text(json.dumps(attestation, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return attestation


def main() -> int:
    parser = argparse.ArgumentParser(description="Calibrate and publish Phase 2 v2 Delta cutoff bundle to R2.")
    parser.add_argument("--bundle-id", default=DEFAULT_BUNDLE_ID)
    parser.add_argument("--allow-overwrite", action="store_true")
    args = parser.parse_args()
    att = publish_phase2_v2_delta_bundle_to_r2(bundle_id=args.bundle_id, allow_overwrite=args.allow_overwrite)
    obs = att["observable_r2_publication"]
    cal = att["calibration_43k_row_scale"]
    print(
        f"Phase 2 v2 Delta bundle published: bundle={att['bundle_id']} "
        f"obs_objects={obs['total_objects_uploaded']} delta_logs={obs['delta_log_objects_uploaded']} "
        f"43k_clean_s={cal['clean_elapsed_seconds']} 43k_fp={cal['false_positive_rate']} "
        f"43k_recall={cal['injected_leak_recall']} leaks={att['leak_scan_summary']['finding_count']} "
        f"digest={att['evidence_digest_sha256']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
