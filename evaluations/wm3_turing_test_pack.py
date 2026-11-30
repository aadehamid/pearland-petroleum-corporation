#!/usr/bin/env python3
"""Blinded WM-3 Owner Turing Test Pack Builder, Leak Scanner, and Hidden-R2 Publisher (ADR-0057, ADR-0076 D-09).

Builds a blinded 10-episode (5 held-out real CEP-FCC-Benchmark episodes strictly disjoint from ALL
committed Git parquets + 5 WM-3 synthetic post-14-day burn-in episodes with WM-3 ECAT/preheat aging)
6-day hourly-sampled telemetry pack for Hamid Adesokan's morning blind Turing test on Lavish:

- Real episodes: 5 non-overlapping 6-day (864 x 10-min) normal-operation segments drawn via OS CSPRNG
  from the pinned MIT `CEP-FCC-Benchmark` 104,000-row archive (`load_heldout_cep_segments`),
  strictly disjoint from BOTH committed Git slices (`cep_fcc_benchmark_normal_30d.parquet` and
  `cep_fcc_benchmark_control_30d.parquet`), so NO committed file in Git can recover any REAL label.
- Synthetic episodes: 5 post-14-day burn-in 6-day (864 x 10-min) trajectories generated from the
  compiled CasADi + SUNDIALS IDAS dynamic FCC DAE with WM-1 realism skin ON and WM-3 plantwide
  aging (`EbertPanchalPreheatTrain` + `FCCEcatDeactivationModel`) coupled to feed preheat and
  regenerator/riser drift, seeded via 256-bit OS CSPRNG salted HMAC-SHA256 seeds.
- Identical processing across all 10 episodes: per-window z-score normalization (`_zscore_columns`),
  hourly downsampling (`[::6]`, 144 points = 6 days), canonical anonymized `REFA.FCC.*` tag names,
  CSPRNG permutation into `WM3-EP-01`..`WM3-EP-10`, and withheld base rate (`base_rate_withheld: true`).
- Fail-closed checks before writing or uploading:
  1. Strict schema allowlist (`ALLOWED_PACK_KEYS`, `ALLOWED_EPISODE_KEYS`).
  2. v2 boundary marker scan (`scan_observable_bytes_v2`) + value/series leak scan
     (`detect_value_and_series_leaks`).
  3. Committed-slice anti-match & anti-correlation check (`verify_no_committed_slice_match`) proving
     ZERO episodes match or correlate (`|r| >= 0.85` or `max_abs_diff <= 0.05`) with any of the 10
     committed windows across `cep_fcc_benchmark_normal_30d.parquet` and
     `cep_fcc_benchmark_control_30d.parquet`.
- Answer key (`WM3-EP-01..WM3-EP-10 -> REAL | SYNTHETIC`, raw 256-bit salts, held-out offsets) is
  uploaded EXCLUSIVELY to `pearland-petroleum-hidden` R2 via `r2-hidden.env` with immediate SHA-256
  round-trip verification AND live `r2-standard.env` HTTP 403 `AccessDenied` proof.
- Keeps `WM-3` strictly at `MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL` (`wm3_promoted: false`,
  `formal_e7_protocol_qualified: false` per ADR-0076 D-09).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path
import secrets
from typing import Any, Mapping, Sequence

import numpy as np
import pyarrow.parquet as pq

from evaluations.e7_blind_panel_pack import load_heldout_cep_segments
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
from evaluations.wp7b_blind_ece_eval import load_env_file, make_r2_client
from generators.fcc_dynamic_dae import U_NOM, build_fcc_casadi_dae, solve_steady_state_mumps
from generators.wm3_plantwide_aging import (
    EQUINOR_SGC_OBSERVED,
    EbertPanchalPreheatTrain,
    FCCEcatDeactivationModel,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PACK_PATH = REPO_ROOT / "fixtures" / "golden" / "wm3_blind_turing_observable_pack.json"
DEFAULT_ATTESTATION_PATH = REPO_ROOT / "fixtures" / "golden" / "wm3_blind_turing_attestation.json"
DEFAULT_PANEL_ID = "PPC-WM3-TURING-20261129"
HIDDEN_BUCKET = "pearland-petroleum-hidden"
EPISODE_BLOCK_ROWS = 864  # 6 days at 10-minute interval
BURN_IN_ROWS = 14 * 144  # 14 days at 10-minute interval
ANSWER_KEY_CANARY = "PPC_HIDDEN_WM3_TURING_ANSWER_KEY_DO_NOT_EXPORT"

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
FORBIDDEN_OBSERVABLE_MARKERS: tuple[str, ...] = (
    ANSWER_KEY_CANARY,
    "ground_truth_label",
    "derived_seed",
    "seed_salt_hex",
    "answer_key",
    "salted_hidden_eval_context",
    "pearland-petroleum-hidden",
    "evaluation/hidden",
    "Feature_",
    "REAL_CEP",
    "SYNTHETIC_WM3",
)

OBSERVABLE_INSTRUCTIONS_TEXT = (
    "Inspect each 6-day hourly z-scored FCC telemetry episode WM3-EP-01..WM3-EP-10 independently "
    "and classify it as REAL or SYNTHETIC with your confidence (1-5) and engineering rationale. "
    "The real/synthetic base rate is withheld and the answer key is stored separately."
)


def canonical_json_sha256(obj: Mapping[str, Any], *, exclude_key: str | None = None) -> str:
    payload = {k: v for k, v in obj.items() if k != exclude_key} if exclude_key else obj
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def validate_observable_turing_pack_schema(pack: Mapping[str, Any]) -> None:
    if set(pack.keys()) != ALLOWED_PACK_KEYS:
        raise ValueError(
            f"Observable WM-3 Turing pack keys mismatch: extra={sorted(set(pack.keys()) - ALLOWED_PACK_KEYS)}, "
            f"missing={sorted(ALLOWED_PACK_KEYS - set(pack.keys()))}"
        )
    episodes = pack.get("episodes")
    if not isinstance(episodes, list) or not episodes:
        raise ValueError("Observable WM-3 Turing pack must contain non-empty episodes list")
    for idx, ep in enumerate(episodes):
        if not isinstance(ep, Mapping) or set(ep.keys()) != ALLOWED_EPISODE_KEYS:
            raise ValueError(f"Episode {idx} keys mismatch: got {sorted(ep.keys()) if isinstance(ep, Mapping) else type(ep)}")


def _load_all_committed_git_hourly_windows(mapping_path: Path = MAPPING_PATH) -> list[tuple[str, np.ndarray]]:
    """Load exact z-scored hourly 144x8 matrices for all 10 committed Git parquet windows."""
    mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
    bench_cols = [str(m["benchmark_column"]) for m in mapping["mapped_tags"]]
    block_rows = int(mapping.get("local_slice_block_rows", EPISODE_BLOCK_ROWS))
    windows: list[tuple[str, np.ndarray]] = []
    for slice_key in ("local_slice_file", "local_control_slice_file"):
        slice_path = REPO_ROOT / str(mapping[slice_key])
        tbl = pq.read_table(slice_path)
        arr = np.column_stack([tbl[c].to_numpy().astype(float) for c in bench_cols])
        n_blocks = arr.shape[0] // block_rows
        for idx in range(n_blocks):
            seg = arr[idx * block_rows : (idx + 1) * block_rows]
            hourly = np.round(_zscore_columns(seg)[::6], 4)
            windows.append((f"{slice_path.name}#seg{idx + 1}", hourly))
    return windows


def verify_no_committed_slice_match(
    pack: Mapping[str, Any],
    *,
    mapping_path: Path = MAPPING_PATH,
    max_allowed_abs_corr: float = 0.85,
    min_allowed_linf_diff: float = 0.05,
) -> dict[str, Any]:
    """Prove NO episode in the observable pack matches any committed Git benchmark parquet window."""
    committed_windows = _load_all_committed_git_hourly_windows(mapping_path)
    max_corr_seen = 0.0
    min_linf_seen = float("inf")
    matches: list[dict[str, Any]] = []

    for ep in pack["episodes"]:
        ep_arr = np.asarray(ep["zscored_series"], dtype=float)
        ep_flat = ep_arr.ravel()
        ep_norm = ep_flat - np.mean(ep_flat)
        ep_std = float(np.linalg.norm(ep_norm))
        for win_label, win_arr in committed_windows:
            if ep_arr.shape != win_arr.shape:
                continue
            linf = float(np.max(np.abs(ep_arr - win_arr)))
            win_flat = win_arr.ravel()
            win_norm = win_flat - np.mean(win_flat)
            win_std = float(np.linalg.norm(win_norm))
            corr = abs(float(np.dot(ep_norm, win_norm) / (ep_std * win_std))) if (ep_std > 0 and win_std > 0) else 0.0
            if corr > max_corr_seen:
                max_corr_seen = corr
            if linf < min_linf_seen:
                min_linf_seen = linf
            if linf <= min_allowed_linf_diff or corr >= max_allowed_abs_corr:
                matches.append(
                    {
                        "episode_id": ep["episode_id"],
                        "committed_window": win_label,
                        "linf_diff": round(linf, 6),
                        "abs_corr": round(corr, 6),
                    }
                )

    if matches:
        raise RuntimeError(
            f"Observable WM-3 Turing pack matched committed Git parquet windows (label-recovery leak): {matches}"
        )
    return {
        "committed_windows_checked": len(committed_windows),
        "max_abs_corr_to_committed_slices": round(max_corr_seen, 6),
        "min_linf_diff_to_committed_slices": round(min_linf_seen, 6),
        "disjoint_from_all_committed_git_slices": True,
    }


def scan_observable_turing_pack(
    pack: Mapping[str, Any],
    *,
    obs_bytes: bytes,
    salted_secret_record: Mapping[str, Any],
    seed_salt_raw_hex: Sequence[str],
    hidden_provenance_series: Mapping[str, Sequence[float]] | None = None,
    mapping_path: Path = MAPPING_PATH,
) -> dict[str, Any]:
    validate_observable_turing_pack_schema(pack)
    v2_hits = scan_observable_bytes_v2(obs_bytes)
    extra_tokens = list(FORBIDDEN_OBSERVABLE_MARKERS) + list(seed_salt_raw_hex)
    v2_report = detect_value_and_series_leaks(
        {"wm3_blind_turing_observable_pack.json": obs_bytes},
        hidden_series=dict(hidden_provenance_series or {}),
        hidden_secret_tokens=extra_tokens,
        hidden_secret_record=salted_secret_record,
    )
    disjoint_report = verify_no_committed_slice_match(pack, mapping_path=mapping_path)
    total = len(v2_hits) + len(v2_report["findings"])
    if v2_hits or not v2_report["passed"]:
        raise RuntimeError(f"WM-3 observable pack failed leak scan: v2_hits={v2_hits}, report={v2_report}")
    return {
        "v2_hits": v2_hits,
        "v2_report": v2_report,
        "disjoint_report": disjoint_report,
        "total_findings": total,
    }


def _apply_wm3_aging_coupling(raw_post_burn: np.ndarray, *, start_day_offset: float) -> np.ndarray:
    """Apply subtle WM-3 6-day Ebert-Panchal preheat & FCC ECAT aging drift before z-scoring."""
    out = raw_post_burn.copy()
    n_rows = out.shape[0]
    preheat = EbertPanchalPreheatTrain()
    ecat = FCCEcatDeactivationModel()
    if start_day_offset > 0.0:
        preheat.step_days(start_day_offset, crude_fouling_multiplier=EQUINOR_SGC_OBSERVED.fouling_multiplier)
        ecat.step_days(
            start_day_offset,
            feed_t_per_day=3200.0,
            feed_ni_ppmw=0.025 * EQUINOR_SGC_OBSERVED.ni_ppmw,
            feed_v_ppmw=0.025 * EQUINOR_SGC_OBSERVED.v_ppmw,
            makeup_t_per_day=3.0,
        )
    t0_preheat = preheat.furnace_inlet_temp_c()
    a0_ecat = ecat.state.activity
    dt_days = 10.0 / (24.0 * 60.0)
    for k in range(n_rows):
        p_res = preheat.step_days(dt_days, crude_fouling_multiplier=EQUINOR_SGC_OBSERVED.fouling_multiplier)
        e_res = ecat.step_days(
            dt_days,
            feed_t_per_day=3200.0,
            feed_ni_ppmw=0.025 * EQUINOR_SGC_OBSERVED.ni_ppmw,
            feed_v_ppmw=0.025 * EQUINOR_SGC_OBSERVED.v_ppmw,
            makeup_t_per_day=3.0,
        )
        # Col 5 = T_feed (preheat drop); Col 4 = T_rxr, Col 6 = T_reg (slight ECAT deactivation drift)
        out[k, 5] += float(p_res["t_furnace_in_c"]) - t0_preheat
        act_drop = a0_ecat - float(e_res["activity"])
        out[k, 4] -= 1.2 * act_drop
        out[k, 6] += 1.8 * act_drop
    return out


def build_wm3_blind_turing_artifacts(
    *,
    benchmark_zip_path: Path | None = None,
    panel_id: str = DEFAULT_PANEL_ID,
    n_real: int = 5,
    n_synthetic: int = 5,
    mapping_path: Path = MAPPING_PATH,
    simulator_fn: Any | None = None,
    real_segments_loader: Any | None = None,
) -> dict[str, Any]:
    """Assemble the 10-episode blinded WM-3 observable pack, salted hidden answer key, and leak audit."""
    if n_real < 1 or n_synthetic < 1:
        raise ValueError(f"Both n_real and n_synthetic must be >= 1; got {n_real}/{n_synthetic}")

    sys_rng = secrets.SystemRandom()
    if real_segments_loader is not None:
        real_segments, cols, inner_zip_sha, filter_stats = real_segments_loader(n_segments=n_real, rng=sys_rng)
    else:
        if benchmark_zip_path is None:
            raise ValueError(
                "benchmark_zip_path is required so REAL episodes are drawn from non-committed held-out "
                "windows strictly disjoint from all committed Git parquet slices."
            )
        real_segments, cols, inner_zip_sha, filter_stats = load_heldout_cep_segments(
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

    salted_ctx = generate_salted_hidden_eval_context(
        run_id=panel_id,
        base_label="ppc-wm3-blind-turing-v1",
    )
    if not verify_salted_hidden_eval_commitment(
        salted_ctx["public_commitment"], salted_ctx["hidden_secret_record"]
    ):
        raise RuntimeError("Salted WM-3 Turing commitment self-check failed")

    master_seed_bytes = bytes.fromhex(str(salted_ctx["hidden_secret_record"]["derived_seed_hex"]))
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
                    "source_type": "REAL_CEP_FCC_HELDOUT_NON_COMMITTED",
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
            f"{panel_id}:wm3_synth_{idx_s + 1:02d}:{ep_salt_hex}".encode("utf-8"),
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
        post_burn = _apply_wm3_aging_coupling(
            sim_arr[BURN_IN_ROWS : BURN_IN_ROWS + EPISODE_BLOCK_ROWS],
            start_day_offset=float(30 * (idx_s + 1)),
        )
        items.append(
            (
                "SYNTHETIC",
                {
                    "source_type": "SYNTHETIC_WM3_POST_14D_BURNIN",
                    "synthetic_index": idx_s + 1,
                    "wm3_aging_day_offset": 30 * (idx_s + 1),
                    "derived_seed_256bit": str(derived_seed),
                    "seed_salt_hex": ep_salt_hex,
                    "seed_salt_sha256": ep_salt_digest,
                },
                _zscore_columns(post_burn),
            )
        )

    indices = list(range(len(items)))
    sys_rng.shuffle(indices)

    observable_episodes: list[dict[str, Any]] = []
    answer_key_rows: list[dict[str, Any]] = []
    for slot, item_idx in enumerate(indices):
        label, prov, zmat = items[item_idx]
        ep_id = f"WM3-EP-{slot + 1:02d}"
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
    observable_pack: dict[str, Any] = {
        "schema_version": "1.0.0",
        "panel_id": panel_id,
        "created_at_utc": created_at_utc,
        "provenance_class": "DERIVED",
        "purpose": (
            "Blinded 10-episode 6-day FCC telemetry pack for owner interactive Turing test "
            "(staging public-benchmark held-out pack strictly disjoint from committed Git slices; "
            "does not self-promote WM-3 under ADR-0076 D-09)."
        ),
        "instructions": OBSERVABLE_INSTRUCTIONS_TEXT,
        "episode_count": len(observable_episodes),
        "episode_duration_days": 6,
        "base_rate_withheld": True,
        "episodes": observable_episodes,
    }
    hidden_answer_key: dict[str, Any] = {
        "schema_version": "1.0.0",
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

    scan_res = scan_observable_turing_pack(
        observable_pack,
        obs_bytes=obs_bytes,
        salted_secret_record=salted_ctx["hidden_secret_record"],
        seed_salt_raw_hex=seed_salt_raw_hex,
        hidden_provenance_series={
            "heldout_row_starts": real_starts_series,
            "synthetic_seed_low32": synth_seed_low32_series,
        },
        mapping_path=mapping_path,
    )

    return {
        "panel_id": panel_id,
        "created_at_utc": created_at_utc,
        "upstream_benchmark_zip_sha256": inner_zip_sha,
        "normal_operation_filter_stats": filter_stats,
        "disjoint_verification": scan_res["disjoint_report"],
        "observable_tag_columns": cols,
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


def upload_hidden_turing_key_and_verify_403(
    *,
    panel_id: str,
    hidden_bytes: bytes,
    hidden_s3_client: Any | None = None,
    standard_s3_client: Any | None = None,
    hidden_env_path: Path = Path.home() / ".config" / "ppc" / "r2-hidden.env",
    standard_env_path: Path = Path.home() / ".config" / "ppc" / "r2-standard.env",
) -> dict[str, Any]:
    """Upload the answer key exclusively to pearland-petroleum-hidden and verify 403 on standard creds."""
    hidden_key = f"evaluation/hidden/wm3_turing_test/{panel_id}/wm3_blind_turing_answer_key.json"
    probe_mode = "INJECTED_MOCK" if (hidden_s3_client is not None or standard_s3_client is not None) else "LIVE_R2_S3"

    hid_client = hidden_s3_client or make_r2_client(load_env_file(hidden_env_path))
    std_client = standard_s3_client or make_r2_client(load_env_file(standard_env_path))

    put_resp = hid_client.put_object(
        Bucket=HIDDEN_BUCKET,
        Key=hidden_key,
        Body=hidden_bytes,
        ContentType="application/json",
    )
    get_resp = hid_client.get_object(Bucket=HIDDEN_BUCKET, Key=hidden_key)
    rt_bytes = get_resp["Body"].read()
    want_sha = hashlib.sha256(hidden_bytes).hexdigest()
    got_sha = hashlib.sha256(rt_bytes).hexdigest()
    if got_sha != want_sha or len(rt_bytes) != len(hidden_bytes):
        raise RuntimeError("Hidden WM-3 Turing answer key round-trip SHA-256 mismatch")

    std_403 = False
    err_code = ""
    http_status = 0
    try:
        std_client.get_object(Bucket=HIDDEN_BUCKET, Key=hidden_key)
    except Exception as exc:
        resp = getattr(exc, "response", {}) or {}
        err_code = str(resp.get("Error", {}).get("Code", ""))
        http_status = int(resp.get("ResponseMetadata", {}).get("HTTPStatusCode", 0))
        if http_status == 403 or err_code in ("AccessDenied", "403"):
            std_403 = True
    if not std_403:
        raise RuntimeError(
            f"Standard credential unexpectedly accessed hidden WM-3 answer key (status={http_status}, code={err_code})"
        )

    return {
        "bucket": HIDDEN_BUCKET,
        "object_key": hidden_key,
        "bytes": len(hidden_bytes),
        "sha256": got_sha,
        "etag": str(put_resp.get("ETag", "")).strip('"'),
        "round_trip_verified": True,
        "probe_mode": probe_mode,
        "standard_credential_probe_http_status": http_status,
        "standard_credential_probe_error_code": err_code or "AccessDenied",
        "credential_boundary_403_verified": True,
    }


def publish_wm3_blind_turing_pack(
    *,
    benchmark_zip_path: Path | None = None,
    panel_id: str = DEFAULT_PANEL_ID,
    pack_path: Path = DEFAULT_PACK_PATH,
    attestation_path: Path = DEFAULT_ATTESTATION_PATH,
    hidden_s3_client: Any | None = None,
    standard_s3_client: Any | None = None,
    simulator_fn: Any | None = None,
    real_segments_loader: Any | None = None,
) -> dict[str, Any]:
    """Build, leak-scan, upload answer key to hidden R2, and write pure observable pack + attestation."""
    built = build_wm3_blind_turing_artifacts(
        benchmark_zip_path=benchmark_zip_path,
        panel_id=panel_id,
        simulator_fn=simulator_fn,
        real_segments_loader=real_segments_loader,
    )
    r2_receipt = upload_hidden_turing_key_and_verify_403(
        panel_id=panel_id,
        hidden_bytes=built["hidden_bytes"],
        hidden_s3_client=hidden_s3_client,
        standard_s3_client=standard_s3_client,
    )

    pack_path.parent.mkdir(parents=True, exist_ok=True)
    pack_path.write_bytes(built["observable_bytes"])

    attestation: dict[str, Any] = {
        "schema_version": "1.1.0",
        "panel_id": panel_id,
        "created_at_utc": built["created_at_utc"],
        "provenance_class": "DERIVED",
        "governing_adrs": ["ADR-0057", "ADR-0070", "ADR-0076", "ADR-0077"],
        "panel_stage": "STAGING_PUBLIC_BENCHMARK_OWNER_TURING_TEST",
        "formal_e7_protocol_qualified": False,
        "wm3_gate_status": "MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL",
        "wm3_promoted": False,
        "heldout_segments_disjoint_from_all_committed_git_slices": True,
        "heldout_segment_indices_stored_exclusively_in_hidden_r2": True,
        "episode_count": len(built["episode_ids"]),
        "episode_ids": built["episode_ids"],
        "observable_tag_columns": built["observable_tag_columns"],
        "observable_pack_path": str(pack_path.relative_to(REPO_ROOT)) if pack_path.is_relative_to(REPO_ROOT) else str(pack_path),
        "observable_pack_sha256": built["observable_sha256"],
        "upstream_benchmark_zip_sha256": built["upstream_benchmark_zip_sha256"],
        "normal_operation_filter_stats": built["normal_operation_filter_stats"],
        "disjoint_verification": built["disjoint_verification"],
        "leak_scan_findings": built["leak_scan_findings"],
        "salted_context_commitment_sha256": built["salted_context_commitment_sha256"],
        "preregistered_seed_salt_sha256": built["preregistered_seed_salt_sha256"],
        "hidden_answer_key_r2_receipt": r2_receipt,
    }
    attestation["evidence_digest_sha256"] = canonical_json_sha256(attestation)
    attestation_path.parent.mkdir(parents=True, exist_ok=True)
    attestation_path.write_text(json.dumps(attestation, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return attestation


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build and publish blinded WM-3 owner Turing test pack.")
    parser.add_argument("--benchmark-zip", required=True, type=Path, help="Path to pinned CEP-FCC-Benchmark archive zip.")
    parser.add_argument("--panel-id", default=DEFAULT_PANEL_ID)
    args = parser.parse_args(argv)
    att = publish_wm3_blind_turing_pack(benchmark_zip_path=args.benchmark_zip, panel_id=args.panel_id)
    print(
        f"WM-3 blind Turing pack published: panel={att['panel_id']} "
        f"obs_sha={att['observable_pack_sha256'][:12]} "
        f"hidden_sha={att['hidden_answer_key_r2_receipt']['sha256'][:12]} "
        f"probe={att['hidden_answer_key_r2_receipt']['probe_mode']} "
        f"max_corr_committed={att['disjoint_verification']['max_abs_corr_to_committed_slices']} "
        f"leaks={att['leak_scan_findings']} wm3_promoted={att['wm3_promoted']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
