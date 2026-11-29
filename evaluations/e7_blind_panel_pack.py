#!/usr/bin/env python3
"""E7 Blind Engineer Panel Pack Builder, Leak Auditor, and Two-Bucket R2 Publisher (ADR-0057, ADR-0070, ADR-0074 D-04).

Packages a blinded 20-episode (10 held-out real + 10 synthetic post-14-day burn-in) 6-day evaluation
pack matching the PPC-REVIEW-004 §5 (`E7`) pack structure (packs drawn from the public MIT archive
are marked `STAGING_PUBLIC_BENCHMARK_PACK` with `formal_e7_protocol_qualified: false`):
- Draws 10 non-overlapping 6-day (864-row) real segments from the pinned MIT `CEP-FCC-Benchmark`
  archive strictly disjoint from all committed segments (`normal_30d` and `control_30d`), chosen via
  OS CSPRNG (`secrets.SystemRandom`) so no committed source file reveals the chosen offsets.
- Generates 10 synthetic 6-day episodes (days 15 to 20 after a 14-day burn-in) from `WM-2`
  `simulate_wm2_30d_industrial_run(..., skin_on=True)` seeded via full 256-bit OS CSPRNG salted
  HMAC-SHA256 seeds (`evaluations/world_export_bundle_v2.py:generate_salted_hidden_eval_context`).
- Randomizes episode order (`E7-EP-01`..`E7-EP-20`) with `secrets.SystemRandom` and withholds the
  real/synthetic base rate from the observable pack.
- Enforces strict observable-pack key allowlists and fail-closed v2 boundary + value/series leak
  scans (`scan_observable_bytes_v2` and `detect_value_and_series_leaks`) before any upload.
- Refuses to overwrite an existing live panel in R2 unless `allow_overwrite=True` is passed, and
  publishes via `cf r2 objects put` in hidden-first order:
  1. Ground-truth answer key + raw 256-bit salts + held-out offsets -> EXCLUSIVELY
     `pearland-petroleum-hidden` (`evaluation/hidden/e7_blind_panel/<panel_id>/e7_blind_eval_answer_key.json`)
     with immediate round-trip SHA-256 verification.
  2. Observable blind pack -> `pearland-petroleum-corp`
     (`exports/world_bundle/e7_blind_panel/<panel_id>/e7_blind_eval_pack.json`)
     with round-trip SHA-256 verification.
- Commits ONLY the non-secret publication attestation (`fixtures/golden/wm2_e7_r2_publication_evidence.json`).
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import hmac
import io
import json
from pathlib import Path
import secrets
import subprocess
import tempfile
from typing import Any, Mapping, Sequence
import zipfile

import numpy as np

from evaluations.v2_boundary_audit import load_hidden_realism_priors_v2, scan_observable_bytes_v2
from evaluations.wm2_fcc_validation import (
    MAPPING_PATH,
    _zscore_columns,
    simulate_wm2_30d_industrial_run,
)
from evaluations.world_export_bundle_v2 import (
    detect_value_and_series_leaks,
    generate_salted_hidden_eval_context,
    verify_salted_hidden_eval_commitment,
)
from generators.fcc_dynamic_dae import U_NOM, build_fcc_casadi_dae, solve_steady_state_mumps

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "wm2_e7_r2_publication_evidence.json"
DEFAULT_PANEL_ID = "PPC-E7-PANEL-WM2-20261129"
OBSERVABLE_BUCKET = "pearland-petroleum-corp"
HIDDEN_BUCKET = "pearland-petroleum-hidden"
EPISODE_BLOCK_ROWS = 864  # 6 days at 10-minute sample interval
BURN_IN_ROWS = 14 * 144  # 14 days at 10-minute sample interval
ANSWER_KEY_CANARY = "PPC_HIDDEN_E7_BLIND_PANEL_ANSWER_KEY_DO_NOT_EXPORT"
SEED_DERIVATION_SCHEME = "HMAC-SHA256-256BIT-FULL-PER-EPISODE"
OBSERVABLE_INSTRUCTIONS_TEXT = (
    "Classify each episode E7-EP-01..E7-EP-20 as REAL or SYNTHETIC independently from the "
    "provided telemetry alone, without matching or correlating against external public datasets. "
    "Passing E7 requires <= 60% pooled accuracy across >= 3 independent reviewers."
)

ALLOWED_PACK_KEYS: frozenset[str] = frozenset(
    {
        "schema_version",
        "panel_id",
        "created_at_utc",
        "provenance_class",
        "purpose",
        "instructions",
        "episode_count",
        "episode_duration_days",
        "base_rate_withheld",
        "episodes",
    }
)
ALLOWED_EPISODE_KEYS: frozenset[str] = frozenset(
    {
        "episode_id",
        "horizon_days",
        "sample_interval_minutes",
        "columns",
        "zscored_series",
    }
)
E7_EXTRA_FORBIDDEN_MARKERS: tuple[str, ...] = (
    ANSWER_KEY_CANARY,
    "ground_truth_label",
    "benchmark_row_start",
    "benchmark_row_end",
    "derived_seed",
    "seed_salt_hex",
    "heldout_segment_index",
    "synthetic_index",
    "answer_key",
    "salted_hidden_eval_context",
    "preregistered_seed_salt_sha256",
    "e7_blind_eval_answer_key",
    "pearland-petroleum-hidden",
    "evaluation/hidden",
    "Feature_",
)

NORMAL_OPERATION_FILTER_CRITERIA: dict[str, Any] = {
    "all_finite": True,
    "min_column_std": 1e-6,
    "max_mean_z_from_archive": 2.0,
    "max_std_ratio_to_archive": 3.0,
}


def validate_observable_e7_pack_schema(observable_pack: Mapping[str, Any]) -> None:
    """Enforce exact allowed keys on the observable E7 pack and every episode."""
    pack_keys = set(observable_pack.keys())
    if pack_keys != ALLOWED_PACK_KEYS:
        extra = sorted(pack_keys - ALLOWED_PACK_KEYS)
        missing = sorted(ALLOWED_PACK_KEYS - pack_keys)
        raise ValueError(f"Observable E7 pack keys mismatch: extra={extra}, missing={missing}")
    episodes = observable_pack.get("episodes")
    if not isinstance(episodes, list) or not episodes:
        raise ValueError("Observable E7 pack must contain a non-empty list of episodes")
    for idx, ep in enumerate(episodes):
        if not isinstance(ep, Mapping):
            raise ValueError(f"Episode at index {idx} is not a mapping")
        ep_keys = set(ep.keys())
        if ep_keys != ALLOWED_EPISODE_KEYS:
            extra = sorted(ep_keys - ALLOWED_EPISODE_KEYS)
            missing = sorted(ALLOWED_EPISODE_KEYS - ep_keys)
            raise ValueError(f"Episode {idx} keys mismatch: extra={extra}, missing={missing}")


def scan_observable_e7_pack(
    observable_pack: Mapping[str, Any],
    *,
    obs_bytes: bytes,
    salted_secret_record: Mapping[str, Any],
    seed_salt_raw_hex: Sequence[str],
    hidden_provenance_series: Mapping[str, Sequence[float]] | None = None,
) -> dict[str, Any]:
    """Run strict schema check + v2 boundary marker scan + value/series leak detection."""
    validate_observable_e7_pack_schema(observable_pack)
    v2_hits = scan_observable_bytes_v2(obs_bytes)
    extra_secret_tokens = list(E7_EXTRA_FORBIDDEN_MARKERS) + list(seed_salt_raw_hex)
    v2_leak_report = detect_value_and_series_leaks(
        {"e7_blind_eval_pack.json": obs_bytes},
        hidden_series=dict(hidden_provenance_series or {}),
        hidden_secret_tokens=extra_secret_tokens,
        hidden_secret_record=salted_secret_record,
    )
    total_findings = len(v2_hits) + len(v2_leak_report["findings"])
    if v2_hits or not v2_leak_report["passed"]:
        raise RuntimeError(
            f"Leak scan failed on E7 observable pack: v2_hits={v2_hits}, report={v2_leak_report}"
        )
    return {
        "v2_hits": v2_hits,
        "v2_leak_report": v2_leak_report,
        "total_findings": total_findings,
    }


def _passes_normal_operation_filter(
    seg: np.ndarray,
    archive_mean: np.ndarray,
    archive_std: np.ndarray,
) -> bool:
    """Normal-operation window screen rejecting flatlines, off-envelope upsets, and trip-variance excursions.

    Intentionally avoids any hard cap on within-window z-score magnitude or tightly controlled
    low-variance steady operation so published z-scored episodes carry no artificial real-vs-synthetic cue.
    """
    if not np.all(np.isfinite(seg)):
        return False
    seg_std = np.std(seg, axis=0)
    if np.any(seg_std <= float(NORMAL_OPERATION_FILTER_CRITERIA["min_column_std"])):
        return False
    seg_mean = np.mean(seg, axis=0)
    mean_z = np.abs(seg_mean - archive_mean) / np.maximum(archive_std, 1e-9)
    if np.any(mean_z > float(NORMAL_OPERATION_FILTER_CRITERIA["max_mean_z_from_archive"])):
        return False
    std_ratio = seg_std / np.maximum(archive_std, 1e-9)
    if np.any(std_ratio > float(NORMAL_OPERATION_FILTER_CRITERIA["max_std_ratio_to_archive"])):
        return False
    return True


def load_heldout_cep_segments(
    benchmark_zip_path: Path,
    *,
    n_segments: int = 10,
    rng: Any | None = None,
    mapping_path: Path = MAPPING_PATH,
) -> tuple[list[tuple[int, np.ndarray]], list[str], str, dict[str, int]]:
    """Load `n_segments` disjoint held-out normal-operation 6-day real segments from the pinned archive."""
    mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
    bench_cols = [str(m["benchmark_column"]) for m in mapping["mapped_tags"]]
    ppc_tag_cols = [str(m["ppc_tag_id"]) for m in mapping["mapped_tags"]]
    expected_inner_sha = str(mapping["upstream_zip_sha256"])
    committed_block_rows = int(mapping.get("local_slice_block_rows", EPISODE_BLOCK_ROWS))
    used_intervals = [
        (int(s), int(s) + committed_block_rows)
        for s in (list(mapping["local_slice_segment_starts"]) + list(mapping["local_control_segment_starts"]))
    ]

    with zipfile.ZipFile(benchmark_zip_path) as outer:
        inner_candidates = [n for n in outer.namelist() if n.endswith("fcc_normalized_data.csv.zip")]
        if not inner_candidates:
            raise FileNotFoundError(f"fcc_normalized_data.csv.zip not found in {benchmark_zip_path}")
        inner_bytes = outer.read(inner_candidates[0])
        actual_inner_sha = hashlib.sha256(inner_bytes).hexdigest()
        if actual_inner_sha != expected_inner_sha:
            raise ValueError(
                f"CEP-FCC-Benchmark inner zip SHA-256 mismatch: expected {expected_inner_sha}, got {actual_inner_sha}"
            )
        with zipfile.ZipFile(io.BytesIO(inner_bytes)) as inner:
            csv_names = [n for n in inner.namelist() if n.endswith(".csv")]
            with inner.open(csv_names[0]) as fh:
                reader = csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8"))
                rows = [[float(r[c]) for c in bench_cols] for r in reader]

    arr = np.asarray(rows, dtype=float)
    n_rows = len(arr)
    archive_mean = np.mean(arr, axis=0)
    archive_std = np.std(arr, axis=0)

    def _overlaps_any(start: int, end: int, intervals: Sequence[tuple[int, int]]) -> bool:
        return any(not (end <= u_start or u_end <= start) for u_start, u_end in intervals)

    # Candidate stride of 1,000 rows ensures crisp separation across the 104,000-row archive
    screened = 0
    candidates: list[int] = []
    for start in range(500, n_rows - EPISODE_BLOCK_ROWS, 1000):
        if _overlaps_any(start, start + EPISODE_BLOCK_ROWS, used_intervals):
            continue
        screened += 1
        seg = arr[start : start + EPISODE_BLOCK_ROWS]
        if seg.shape == (EPISODE_BLOCK_ROWS, len(bench_cols)) and _passes_normal_operation_filter(
            seg, archive_mean, archive_std
        ):
            candidates.append(start)

    sys_rng = rng if rng is not None else secrets.SystemRandom()
    sys_rng.shuffle(candidates)
    chosen: list[tuple[int, np.ndarray]] = []
    chosen_intervals: list[tuple[int, int]] = []
    for start in candidates:
        end = start + EPISODE_BLOCK_ROWS
        if _overlaps_any(start, end, chosen_intervals):
            continue
        chosen.append((start, arr[start:end].copy()))
        chosen_intervals.append((start, end))
        if len(chosen) == n_segments:
            break

    if len(chosen) < n_segments:
        raise RuntimeError(
            f"Could only find {len(chosen)} disjoint normal-operation held-out segments "
            f"(screened={screened}, passed_filter={len(candidates)}); needed {n_segments}"
        )
    filter_stats = {
        "disjoint_windows_screened": screened,
        "windows_passing_normal_operation_filter": len(candidates),
        "segments_selected": len(chosen),
    }
    return chosen, ppc_tag_cols, actual_inner_sha, filter_stats


def build_e7_blind_panel_artifacts(
    *,
    benchmark_zip_path: Path,
    panel_id: str = DEFAULT_PANEL_ID,
    n_real: int = 10,
    n_synthetic: int = 10,
    mapping_path: Path = MAPPING_PATH,
    simulator_fn: Any | None = None,
) -> dict[str, Any]:
    """Assemble the 20-episode E7 observable pack, salted hidden answer key, and leak audit."""
    if n_real < 10 or n_synthetic < 10 or n_real != n_synthetic:
        raise ValueError(f"E7 requires balanced >= 10 REAL and >= 10 SYNTHETIC episodes; got {n_real}/{n_synthetic}")

    sys_rng = secrets.SystemRandom()
    real_segments, cols, inner_zip_sha, normal_filter_stats = load_heldout_cep_segments(
        benchmark_zip_path, n_segments=n_real, rng=sys_rng, mapping_path=mapping_path
    )
    if simulator_fn is None:
        priors = load_hidden_realism_priors_v2()
        wm2_priors = priors["wm2_fcc_campaign_priors"]
        dae_bundle = build_fcc_casadi_dae()
        ss = solve_steady_state_mumps(U_NOM, dae_bundle=dae_bundle)
    else:
        wm2_priors = None
        dae_bundle = None
        ss = None

    # Generate 256-bit OS CSPRNG salted hidden context + 10 full 256-bit salted synthetic seeds
    salted_ctx = generate_salted_hidden_eval_context(
        run_id=panel_id,
        base_label="ppc-e7-blind-panel-v2",
    )
    if not verify_salted_hidden_eval_commitment(
        salted_ctx["public_commitment"], salted_ctx["hidden_secret_record"]
    ):
        raise RuntimeError("Salted hidden evaluation context commitment self-check failed")

    master_seed_bytes = bytes.fromhex(str(salted_ctx["hidden_secret_record"]["derived_seed_hex"]))

    # Derive one 256-bit per-episode seed salt hash for PPC-REVIEW-004 pre-registration
    seed_salt_raw_hex: list[str] = []
    seed_salt_sha256: list[str] = []
    real_starts_series: list[float] = []
    synth_seed_low32_series: list[float] = []
    items: list[tuple[str, dict[str, Any], np.ndarray]] = []

    for idx_r, (seg_start, seg_arr) in enumerate(real_segments):
        real_starts_series.append(float(seg_start))
        items.append(
            (
                "REAL",
                {
                    "source_type": "REAL_CEP_FCC_HELDOUT",
                    "heldout_segment_index": idx_r + 1,
                    "benchmark_row_start": int(seg_start),
                    "benchmark_row_end": int(seg_start + EPISODE_BLOCK_ROWS),
                },
                _zscore_columns(seg_arr),
            )
        )

    for idx_s in range(n_synthetic):
        ep_salt = secrets.token_bytes(32)
        ep_salt_hex = ep_salt.hex()
        ep_salt_digest = hashlib.sha256(ep_salt).hexdigest()
        seed_salt_raw_hex.append(ep_salt_hex)
        seed_salt_sha256.append(ep_salt_digest)
        ep_hmac = hmac.new(
            master_seed_bytes,
            f"{panel_id}:e7_synth_{idx_s + 1:02d}:{ep_salt_hex}".encode("utf-8"),
            hashlib.sha256,
        ).digest()
        derived_seed = int.from_bytes(ep_hmac, "big")
        synth_seed_low32_series.append(float(derived_seed & 0xFFFFFFFF))
        if simulator_fn is None:
            sim_arr = simulate_wm2_30d_industrial_run(
                seed=derived_seed,
                n_steps=BURN_IN_ROWS + EPISODE_BLOCK_ROWS,
                dt_seconds=600.0,
                skin_on=True,
                dae_bundle=dae_bundle,
                ss=ss,
                wm2_priors=wm2_priors,
            )
        else:
            sim_arr = simulator_fn(seed=derived_seed, n_steps=BURN_IN_ROWS + EPISODE_BLOCK_ROWS)
        post_burn = sim_arr[BURN_IN_ROWS : BURN_IN_ROWS + EPISODE_BLOCK_ROWS]
        items.append(
            (
                "SYNTHETIC",
                {
                    "source_type": "SYNTHETIC_PPC_WM2_POST_14D_BURNIN",
                    "synthetic_index": idx_s + 1,
                    "derived_seed_256bit": str(derived_seed),
                    "seed_salt_hex": ep_salt_hex,
                    "seed_salt_sha256": ep_salt_digest,
                    "burn_in_days": 14,
                },
                _zscore_columns(post_burn),
            )
        )

    # CSPRNG permutation so order reveals nothing about ground-truth class
    indices = list(range(len(items)))
    sys_rng.shuffle(indices)

    observable_episodes: list[dict[str, Any]] = []
    answer_key_rows: list[dict[str, Any]] = []
    for slot, item_idx in enumerate(indices):
        label, prov, zmat = items[item_idx]
        ep_id = f"E7-EP-{slot + 1:02d}"
        hourly = np.round(zmat[::6], 4).tolist()
        observable_episodes.append(
            {
                "episode_id": ep_id,
                "horizon_days": 6,
                "sample_interval_minutes": 60,
                "columns": cols,
                "zscored_series": hourly,
            }
        )
        answer_key_rows.append(
            {
                "episode_id": ep_id,
                "ground_truth_label": label,
                "provenance": prov,
            }
        )

    created_at_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    observable_pack = {
        "schema_version": "2.0.0",
        "panel_id": panel_id,
        "created_at_utc": created_at_utc,
        "provenance_class": "DERIVED",
        "purpose": (
            "Blinded 20-episode 6-day FCC telemetry evaluation pack "
            "(base rate withheld per PPC-REVIEW-004 and ADR-0074 D-04; see attestation for qualification scope)."
        ),
        "instructions": OBSERVABLE_INSTRUCTIONS_TEXT,
        "episode_count": len(observable_episodes),
        "episode_duration_days": 6,
        "base_rate_withheld": True,
        "episodes": observable_episodes,
    }
    hidden_answer_key = {
        "schema_version": "2.0.0",
        "panel_id": panel_id,
        "created_at_utc": created_at_utc,
        "canary": ANSWER_KEY_CANARY,
        "upstream_benchmark_zip_sha256": inner_zip_sha,
        "salted_hidden_eval_context": salted_ctx,
        "preregistered_seed_salt_sha256": seed_salt_sha256,
        "answer_key": answer_key_rows,
    }

    obs_bytes = (json.dumps(observable_pack, indent=2, sort_keys=True) + "\n").encode("utf-8")
    hidden_bytes = (json.dumps(hidden_answer_key, indent=2, sort_keys=True) + "\n").encode("utf-8")

    # Fail-closed schema & leak scans BEFORE any upload
    scan_res = scan_observable_e7_pack(
        observable_pack,
        obs_bytes=obs_bytes,
        salted_secret_record=salted_ctx["hidden_secret_record"],
        seed_salt_raw_hex=seed_salt_raw_hex,
        hidden_provenance_series={
            "heldout_benchmark_row_starts": real_starts_series,
            "synthetic_derived_seed_low32": synth_seed_low32_series,
        },
    )

    return {
        "panel_id": panel_id,
        "created_at_utc": created_at_utc,
        "upstream_benchmark_zip_sha256": inner_zip_sha,
        "observable_tag_columns": cols,
        "normal_operation_filter_stats": normal_filter_stats,
        "observable_pack": observable_pack,
        "observable_bytes": obs_bytes,
        "observable_sha256": hashlib.sha256(obs_bytes).hexdigest(),
        "hidden_bytes": hidden_bytes,
        "hidden_sha256": hashlib.sha256(hidden_bytes).hexdigest(),
        "salted_context_commitment_sha256": str(salted_ctx["public_commitment"]["commitment_sha256"]),
        "preregistered_seed_salt_sha256": seed_salt_sha256,
        "episode_ids": [ep["episode_id"] for ep in observable_episodes],
        "leak_scan_findings": scan_res["total_findings"],
    }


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


def _cf_r2_put(bucket: str, key: str, file_path: Path, content_type: str = "application/json") -> dict[str, Any]:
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


def publish_e7_panel_to_r2(
    *,
    benchmark_zip_path: Path,
    panel_id: str = DEFAULT_PANEL_ID,
    evidence_path: Path = DEFAULT_EVIDENCE_PATH,
    allow_overwrite: bool = False,
    mapping_path: Path = MAPPING_PATH,
    simulator_fn: Any | None = None,
) -> dict[str, Any]:
    """Build, leak-scan, upload hidden-first to two R2 buckets via `cf`, verify SHA-256, and record attestation."""
    obs_key = f"exports/world_bundle/e7_blind_panel/{panel_id}/e7_blind_eval_pack.json"
    hidden_key = f"evaluation/hidden/e7_blind_panel/{panel_id}/e7_blind_eval_answer_key.json"

    if not allow_overwrite:
        if _cf_r2_object_exists(HIDDEN_BUCKET, hidden_key) or _cf_r2_object_exists(OBSERVABLE_BUCKET, obs_key):
            raise FileExistsError(
                f"E7 panel {panel_id!r} already exists in R2; choose a new --panel-id or pass --allow-overwrite"
            )

    built = build_e7_blind_panel_artifacts(
        benchmark_zip_path=benchmark_zip_path,
        panel_id=panel_id,
        mapping_path=mapping_path,
        simulator_fn=simulator_fn,
    )

    with tempfile.TemporaryDirectory(prefix="ppc-e7-r2-upload-") as td:
        tdir = Path(td)
        obs_file = tdir / "e7_blind_eval_pack.json"
        hid_file = tdir / "e7_blind_eval_answer_key.json"
        obs_file.write_bytes(built["observable_bytes"])
        hid_file.write_bytes(built["hidden_bytes"])

        # Upload and verify HIDDEN answer key FIRST so no observable pack exists without its key
        hid_put = _cf_r2_put(HIDDEN_BUCKET, hidden_key, hid_file)
        hid_rt_sha, hid_rt_len = _cf_r2_get_sha256(HIDDEN_BUCKET, hidden_key)
        if hid_rt_sha != built["hidden_sha256"] or hid_rt_len != len(built["hidden_bytes"]):
            raise RuntimeError("Hidden E7 answer key round-trip SHA-256 mismatch")

        obs_put = _cf_r2_put(OBSERVABLE_BUCKET, obs_key, obs_file)
        obs_rt_sha, obs_rt_len = _cf_r2_get_sha256(OBSERVABLE_BUCKET, obs_key)
        if obs_rt_sha != built["observable_sha256"] or obs_rt_len != len(built["observable_bytes"]):
            raise RuntimeError("Observable E7 pack round-trip SHA-256 mismatch")

    attestation: dict[str, Any] = {
        "schema_version": "2.0.0",
        "panel_id": panel_id,
        "created_at_utc": built["created_at_utc"],
        "provenance_class": "DERIVED",
        "governing_adrs": ["ADR-0057", "ADR-0070", "ADR-0073", "ADR-0074"],
        "upstream_benchmark_commit": "e93bf3da7cf3262a262deacec5d6a1cead63f410",
        "upstream_benchmark_zip_sha256": built["upstream_benchmark_zip_sha256"],
        "heldout_segments_disjoint_from_git_slices": True,
        "heldout_segment_indices_stored_exclusively_in_hidden_r2": True,
        "observable_tag_columns": built["observable_tag_columns"],
        "normal_operation_filter": {
            "criteria": NORMAL_OPERATION_FILTER_CRITERIA,
            "stats": built["normal_operation_filter_stats"],
        },
        "source_archive_disclosure": {
            "panel_stage": "STAGING_PUBLIC_BENCHMARK_PACK",
            "formal_e7_protocol_qualified": False,
            "non_committed_outside_ppc_repo": True,
            "upstream_archive_public_mit": True,
            "formal_e7_panel_executed": False,
            "blocking_protocol_gaps": [
                "real_episodes_drawn_from_public_mit_archive_matchable_via_zip",
                "normal_operation_filter_is_statistical_envelope_not_labelled_plant_log",
            ],
            "resolution_before_formal_e7": (
                "Prepared under ADR-0074 D-04 as a staging two-bucket R2 pipeline pack from non-committed "
                "windows of the pinned public MIT CEP-FCC-Benchmark archive with anonymized PPC tag labels "
                "and statistical envelope filtering. It does NOT qualify as a formal E7 pre-registration "
                "under PPC-REVIEW-004 section 5. Before running a formal E7 panel, either supply a private "
                "non-public normal-operation historian archive via --benchmark-zip and a matching pinned "
                "--mapping-path, or record an owner ADR amending PPC-REVIEW-004 section 5."
            ),
        },
        "observable_r2_publication": {
            "bucket": OBSERVABLE_BUCKET,
            "object_key": obs_key,
            "bytes": obs_rt_len,
            "sha256": obs_rt_sha,
            "etag": obs_put.get("etag"),
            "round_trip_verified": True,
        },
        "hidden_answer_key_r2_publication": {
            "bucket": HIDDEN_BUCKET,
            "object_key": hidden_key,
            "bytes": hid_rt_len,
            "sha256": hid_rt_sha,
            "etag": hid_put.get("etag"),
            "round_trip_verified": True,
        },
        "salted_context_commitment_sha256": built["salted_context_commitment_sha256"],
        "seed_derivation_scheme": SEED_DERIVATION_SCHEME,
        "observable_instructions_sha256": hashlib.sha256(OBSERVABLE_INSTRUCTIONS_TEXT.encode("utf-8")).hexdigest(),
        "leak_scan_findings": built["leak_scan_findings"],
        "e7_protocol_template": {
            "episode_ids": built["episode_ids"],
            "episode_duration_days": 6,
            "synthetic_burn_in_days": 14,
            "base_rate_withheld": True,
            "answer_key_r2_bucket": HIDDEN_BUCKET,
            "answer_key_prefix": f"evaluation/hidden/e7_blind_panel/{panel_id}/",
            "preregistered_seed_salt_sha256": built["preregistered_seed_salt_sha256"],
            "min_independent_reviewers": 3,
            "max_pooled_detection_accuracy": 0.60,
        },
    }
    canonical = json.dumps(attestation, sort_keys=True, separators=(",", ":")).encode("utf-8")
    attestation["evidence_digest_sha256"] = hashlib.sha256(canonical).hexdigest()
    evidence_path.write_text(json.dumps(attestation, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return attestation


def main() -> int:
    parser = argparse.ArgumentParser(description="Build and publish E7 blind engineer panel pack to R2.")
    parser.add_argument("--benchmark-zip", required=True, type=Path, help="Path to pinned benchmark archive zip.")
    parser.add_argument("--mapping-path", default=MAPPING_PATH, type=Path, help="Path to pinned benchmark mapping JSON.")
    parser.add_argument("--panel-id", default=DEFAULT_PANEL_ID)
    parser.add_argument("--allow-overwrite", action="store_true", help="Allow overwriting an existing R2 panel.")
    args = parser.parse_args()
    att = publish_e7_panel_to_r2(
        benchmark_zip_path=args.benchmark_zip,
        panel_id=args.panel_id,
        allow_overwrite=args.allow_overwrite,
        mapping_path=args.mapping_path,
    )
    print(
        f"E7 blind panel published: panel={att['panel_id']} "
        f"obs={att['observable_r2_publication']['sha256'][:12]} "
        f"hid={att['hidden_answer_key_r2_publication']['sha256'][:12]} "
        f"leaks={att['leak_scan_findings']} digest={att['evidence_digest_sha256']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
