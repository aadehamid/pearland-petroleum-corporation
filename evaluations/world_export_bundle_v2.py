#!/usr/bin/env python3
"""ADR-0068 Conditions 11 & 12 Reusable Verification Library: Value-Based Leak Detection, Salted Hidden Seeds, and Per-Cutoff Delivery.

Extends (without modifying) `evaluations/world_export_bundle_v1.py`. Provides the reusable library,
verifier, and fail-closed test suite preparing for future Condition 11 & 12 closure on live R2 bundles:
- Condition 11 (Supported detection matrix & documented limits):
  1. Fail-closed value-based and numeric-series leak detection across Parquet, JSON, NDJSON
     (`_delta_log/*.json`), and comma-delimited CSV payloads.
  2. Verified detection coverage (`tests/test_world_export_bundle_v2.py`):
     - Generated 18-cell matrix: `(exact, permuted, affine) x (none, single outlier, single gap)`
       across tabular `column` and JSON `records` layouts.
     - Targeted layout/damage checks: `±1` offset / leading text or numeric label on wide single-row
       CSV/Parquet, contiguous prefix subsets (exact and affine), exact decimated subsets (`h[::2]`),
       arbitrarily nested index-keyed mappings (`dict` of dicts/rows), ragged/mixed 2D row arrays
       (including scalar and mapping rows mixed with list rows), and bit-exact overlap at `1e-12`
       relative tolerance above `4 * len(hidden)`.
  3. Documented limits & 43k-row calibration (`ADR-0074` `D-05`): affine-rescaled decimated or
     non-contiguous subsets (at any column size), permuted copies rounded coarser than `1e-6`
     relative (or >1e-4 z-score), non-linear monotonic transforms (e.g. `log`/`exp`), rounded
     (>1e-12) non-contiguous copies inside >4x columns, multi-label offsets (>1), non-comma
     CSV delimiters, row-major extraction on tall Parquet tables (>1,024 rows; column-wise and
     file-wide multiset checks still run), and recursive decompression of raw numeric Parquet
     data pages (all string/binary/nested cells and schema/field/footer metadata ARE recursively
     decoded) remain outside scope. On tall columns (>2,000 sliding windows), the multi-stride
     sign-of-difference pre-screener loses recall on heavy random-outlier corruption (35%–45%
     corrupted points; short columns <=2,000 windows test every window directly). 43,200-row
     Parquet scale calibration is implemented in `benchmark_43k_row_leak_detector()` via chunked
     centered-window / FFT screening, unique-cell string scans, and binary-search multiset overlap
     (0 findings on the clean synthetic 43,200-row table and 5/5 planted leaks detected).
  4. Order- and contiguity-independent hidden realism-prior multiset matching.
  5. Full 256-bit CSPRNG-salted hidden evaluation context (`secrets.token_bytes(32)` default) with
     `verify_salted_hidden_eval_commitment()` and automatic secret-record token scanning.
- Condition 12:
  Both flat per-cutoff Parquet (`export_cutoff_scoped_observable_bundle` / `verify_cutoff_scoped_delivery`)
  and native Delta Lake `_delta_log/` per-cutoff (`export_cutoff_scoped_delta_bundle` /
  `verify_cutoff_scoped_delta_delivery`, `ADR-0074` `D-05`) exporters and fail-closed verifiers
  matching SCENARIO-001 §3 (`tank_movements`, `assay_publications`, `kpi_facts`,
  `epm_kpi_fixture.json` with registered `"kpis"` key, `cutoff_manifest.json` with relative paths only),
  rejecting missing files/Delta logs, unexpected entries, missing timestamps, post-cutoff rows,
  digest mismatches, and Delta/Parquet-vs-JSON value mismatches.
"""
from __future__ import annotations

import csv
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import hmac
import io
import json
import math
import secrets
import shutil
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from evaluations.v2_boundary_audit import scan_observable_bytes_v2, v2_forbidden_observable_markers
from lakehouse.delta.reader_as_of import parse_utc_timestamp

REQUIRED_TIMESTAMP_FIELDS: tuple[str, ...] = (
    "effective_at_utc",
    "recorded_at_utc",
    "published_at_utc",
    "delivered_at_utc",
)

STATIC_SECRET_PREFIX_MARKERS: tuple[str, ...] = ("PPC-HIDDEN-SCOREKEY-",)

REQUIRED_CUTOFF_ARTIFACTS: tuple[str, ...] = (
    "tank_movements.parquet",
    "assay_publications.parquet",
    "kpi_facts.parquet",
    "epm_kpi_fixture.json",
    "cutoff_manifest.json",
)


def parse_utc_iso(ts: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp strictly at microsecond resolution without silent truncation."""
    return parse_utc_timestamp(ts)


def _compute_commitment_sha256(
    *,
    run_id: str,
    base_label: str,
    salt: bytes,
    seed_digest: bytes,
    secret_scoring_key_token: str,
) -> str:
    return hashlib.sha256(
        json.dumps(
            {
                "run_id": run_id,
                "base_label": base_label,
                "salt_sha256": hashlib.sha256(salt).hexdigest(),
                "derived_seed_sha256": hashlib.sha256(seed_digest).hexdigest(),
                "secret_scoring_key_sha256": hashlib.sha256(secret_scoring_key_token.encode("utf-8")).hexdigest(),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def generate_salted_hidden_eval_context(
    *,
    run_id: str,
    base_label: str = "ppc-hidden-eval-v2",
    salt_bytes: bytes | None = None,
) -> dict[str, Any]:
    """Generate a 256-bit salted hidden evaluation seed & secret scoring token (ADR-0068 Condition 11)."""
    if salt_bytes is None:
        salt = secrets.token_bytes(32)
        salt_source = "OS_CSPRNG"
        reproducible_from_repo_only: bool | None = False
    else:
        if len(salt_bytes) < 16:
            raise ValueError("salt_bytes must be at least 16 bytes")
        salt = bytes(salt_bytes)
        salt_source = "CALLER_SUPPLIED"
        reproducible_from_repo_only = None

    seed_digest = hmac.new(salt, f"{base_label}:seed:{run_id}".encode("utf-8"), hashlib.sha256).digest()
    derived_seed_256bit = int.from_bytes(seed_digest, "big")
    derived_seed_hex = seed_digest.hex()
    token_digest = hmac.new(salt, f"{base_label}:score_key:{run_id}".encode("utf-8"), hashlib.sha256).hexdigest()
    secret_scoring_key_token = f"PPC-HIDDEN-SCOREKEY-{token_digest[:32]}"
    commitment_sha256 = _compute_commitment_sha256(
        run_id=run_id,
        base_label=base_label,
        salt=salt,
        seed_digest=seed_digest,
        secret_scoring_key_token=secret_scoring_key_token,
    )

    return {
        "public_commitment": {
            "scheme": "HMAC-SHA256-256BIT-SALTED-V2",
            "run_id": run_id,
            "base_label": base_label,
            "salt_source": salt_source,
            "commitment_sha256": commitment_sha256,
            "reproducible_from_repo_only": reproducible_from_repo_only,
        },
        "hidden_secret_record": {
            "run_id": run_id,
            "base_label": base_label,
            "salt_source": salt_source,
            "salt_hex": salt.hex(),
            "derived_seed_hex": derived_seed_hex,
            "derived_seed_256bit": str(derived_seed_256bit),
            "secret_scoring_key_token": secret_scoring_key_token,
            "storage_bucket": "pearland-petroleum-hidden",
            "storage_prefix": f"evaluation/hidden/{run_id}_secret_context.json",
        },
    }


def verify_salted_hidden_eval_commitment(
    public_commitment: Mapping[str, Any],
    hidden_secret_record: Mapping[str, Any],
) -> bool:
    """Verify that a hidden secret record matches its published SHA-256 commitment."""
    try:
        salt = bytes.fromhex(str(hidden_secret_record["salt_hex"]))
        run_id = str(public_commitment["run_id"])
        base_label = str(public_commitment["base_label"])
        seed_digest = hmac.new(salt, f"{base_label}:seed:{run_id}".encode("utf-8"), hashlib.sha256).digest()
        token_digest = hmac.new(salt, f"{base_label}:score_key:{run_id}".encode("utf-8"), hashlib.sha256).hexdigest()
        expected_token = f"PPC-HIDDEN-SCOREKEY-{token_digest[:32]}"
        if hidden_secret_record.get("run_id") != run_id or hidden_secret_record.get("base_label") != base_label:
            return False
        if hidden_secret_record.get("derived_seed_hex") != seed_digest.hex():
            return False
        if str(hidden_secret_record.get("derived_seed_256bit")) != str(int.from_bytes(seed_digest, "big")):
            return False
        if hidden_secret_record.get("secret_scoring_key_token") != expected_token:
            return False
        expected_commit = _compute_commitment_sha256(
            run_id=run_id,
            base_label=base_label,
            salt=salt,
            seed_digest=seed_digest,
            secret_scoring_key_token=expected_token,
        )
        return hmac.compare_digest(str(public_commitment.get("commitment_sha256", "")), expected_commit)
    except Exception:
        return False


def _try_parse_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float, Decimal)):
        f = float(val)
        return f if math.isfinite(f) else None
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        try:
            f = float(s)
        except ValueError:
            return None
        return f if math.isfinite(f) else None
    return None


def _reject_nonfinite_json(token: str) -> Any:
    raise ValueError(f"Non-finite JSON constant rejected: {token!r}")


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"Duplicate JSON object key rejected: {k!r}")
        out[k] = v
    return out


def _strict_json_loads(text: str) -> Any:
    return json.loads(text, object_pairs_hook=_reject_duplicate_json_keys, parse_constant=_reject_nonfinite_json)


def _collect_nested_struct_fields(
    node: Any,
    path: str,
    buckets: dict[str, list[float]],
    all_nums: list[float],
) -> None:
    """Recursively group leaf numeric values by normalized path, plus sibling scalar vectors and 2D arrays."""
    f = _try_parse_float(node)
    if f is not None:
        buckets.setdefault(path, []).append(f)
        all_nums.append(f)
        return
    if isinstance(node, Mapping):
        direct_scalars: list[float] = []
        container_vals = [v for v in node.values() if isinstance(v, (Mapping, list, tuple))]
        if len(container_vals) >= 2:
            # Treat mapping keys identically to list indices to any depth (dict-of-dicts, dict-of-rows, nested records)
            _collect_nested_struct_fields(container_vals, f"{path}.*", buckets, [])
        for k, v in node.items():
            fv = _try_parse_float(v)
            if fv is not None:
                direct_scalars.append(fv)
            _collect_nested_struct_fields(v, f"{path}.{k}" if path else str(k), buckets, all_nums)
        if len(direct_scalars) >= 8:
            buckets[f"{path}.__obj_scalars__#{len(buckets)}"] = direct_scalars
        return
    if isinstance(node, (list, tuple)):
        # Detect 2D row arrays (allowing ragged row widths AND non-list/None sentinel rows padded as all-NaN)
        list_rows = [row for row in node if isinstance(row, (list, tuple))]
        if len(list_rows) >= 2:
            max_width = max(len(row) for row in list_rows)
            if max_width >= 2:
                col_lists: list[list[float]] = [[] for _ in range(max_width)]
                for r_idx, row in enumerate(node):
                    if not isinstance(row, (list, tuple)):
                        for c_idx in range(max_width):
                            col_lists[c_idx].append(float("nan"))
                        # Never drop non-list rows: scan scalars and recurse into container rows!
                        if row is not None:
                            _collect_nested_struct_fields(row, f"{path}[]", buckets, all_nums)
                        continue
                    row_nums: list[float] = []
                    for c_idx in range(max_width):
                        if c_idx >= len(row):
                            col_lists[c_idx].append(float("nan"))
                            continue
                        cell = row[c_idx]
                        cf = _try_parse_float(cell)
                        if cf is not None:
                            col_lists[c_idx].append(cf)
                            row_nums.append(cf)
                            all_nums.append(cf)
                        else:
                            col_lists[c_idx].append(float("nan"))
                            if cell is None or (isinstance(cell, str) and not cell.strip()):
                                row_nums.append(float("nan"))
                            if isinstance(cell, (Mapping, list, tuple)):
                                _collect_nested_struct_fields(cell, f"{path}[*][{c_idx}]", buckets, all_nums)
                    if any(math.isfinite(x) for x in row_nums):
                        buckets.setdefault(f"{path}[{r_idx}][*]", []).extend(row_nums)
                for c_idx, vals in enumerate(col_lists):
                    if any(math.isfinite(x) for x in vals):
                        buckets.setdefault(f"{path}[*][{c_idx}]", []).extend(vals)
                return
        for item in node:
            if item is None:
                buckets.setdefault(f"{path}[]", []).append(float("nan"))
            else:
                _collect_nested_struct_fields(item, f"{path}[]", buckets, all_nums)


def _extract_numeric_series_from_parquet(buf: bytes, rel_path: str) -> tuple[dict[str, np.ndarray], np.ndarray]:
    series: dict[str, np.ndarray] = {}
    all_num_chunks: list[np.ndarray] = []
    all_nums_scalar: list[float] = []
    table = pq.read_table(io.BytesIO(buf))
    col_pylists: list[list[Any]] = []
    numeric_col_count = 0

    for name in table.column_names:
        col = table.column(name)
        ctype = col.type
        # Fast zero-copy-friendly numpy path for primitive numeric Parquet columns (43k+ row scale)
        if pa.types.is_floating(ctype) or pa.types.is_integer(ctype):
            arr = col.to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
            fin = arr[np.isfinite(arr)]
            if len(fin) > 0:
                series[f"{rel_path}::{name}"] = arr
                all_num_chunks.append(fin)
                numeric_col_count += 1
            if table.num_rows <= 1024:
                col_pylists.append(col.to_pylist())
            continue

        # Fast path for string/binary columns: deduplicate unique values first before float parsing
        if pa.types.is_string(ctype) or pa.types.is_large_string(ctype) or pa.types.is_binary(ctype):
            pyvals = col.to_pylist()
            if table.num_rows <= 1024:
                col_pylists.append(pyvals)
            unique_vals = set(v for v in pyvals if v is not None)
            if not any(_try_parse_float(v) is not None for v in unique_vals):
                continue
            parsed = [f if (f := _try_parse_float(v)) is not None else float("nan") for v in pyvals]
            arr = np.asarray(parsed, dtype=float)
            fin = arr[np.isfinite(arr)]
            if len(fin) > 0:
                series[f"{rel_path}::{name}"] = arr
                all_num_chunks.append(fin)
                numeric_col_count += 1
            continue

        pyvals = col.to_pylist()
        if table.num_rows <= 1024:
            col_pylists.append(pyvals)
        # If column holds list/tuple rows (e.g. list<double> pairs [[i, h_i], ...]), pass whole column so 2D transpose runs
        if any(isinstance(v, (list, tuple)) for v in pyvals):
            nested_buckets: dict[str, list[float]] = {}
            _collect_nested_struct_fields(pyvals, f"{rel_path}::{name}", nested_buckets, all_nums_scalar)
            for nk, nv in nested_buckets.items():
                if any(math.isfinite(x) for x in nv):
                    series[nk] = np.asarray(nv, dtype=float)
            continue

        parsed = []
        any_finite = False
        nested_buckets = {}
        for v in pyvals:
            f = _try_parse_float(v)
            if f is not None:
                parsed.append(f)
                all_nums_scalar.append(f)
                any_finite = True
            elif v is None:
                parsed.append(float("nan"))
            elif isinstance(v, Mapping):
                parsed.append(float("nan"))
                _collect_nested_struct_fields(v, f"{rel_path}::{name}", nested_buckets, all_nums_scalar)
            else:
                parsed.append(float("nan"))
        if any_finite:
            series[f"{rel_path}::{name}"] = np.asarray(parsed, dtype=float)
            numeric_col_count += 1
        for nk, nv in nested_buckets.items():
            if any(math.isfinite(x) for x in nv):
                series[nk] = np.asarray(nv, dtype=float)

    # Emit row-major series for wide/transposed Parquet tables (<= 1,024 rows and >= 8 numeric columns)
    if numeric_col_count >= 8 and len(col_pylists) >= 8 and 0 < table.num_rows <= 1024:
        for r_idx in range(table.num_rows):
            row_vals: list[float] = []
            fin_cnt = 0
            for col_vals in col_pylists:
                cell = col_vals[r_idx]
                f = _try_parse_float(cell)
                if f is not None:
                    row_vals.append(f)
                    fin_cnt += 1
                elif cell is None or (isinstance(cell, str) and not cell.strip()):
                    row_vals.append(float("nan"))
            if fin_cnt >= 8:
                series[f"{rel_path}::row[{r_idx}]"] = np.asarray(row_vals, dtype=float)

    if all_nums_scalar:
        all_num_chunks.append(np.asarray(all_nums_scalar, dtype=float))
    all_nums_arr = np.concatenate(all_num_chunks) if all_num_chunks else np.asarray([], dtype=float)
    return series, all_nums_arr


def _extract_numeric_series_from_json_or_ndjson(buf: bytes, rel_path: str) -> tuple[dict[str, np.ndarray], np.ndarray]:
    text = buf.decode("utf-8")
    buckets: dict[str, list[float]] = {}
    all_nums: list[float] = []
    try:
        obj = _strict_json_loads(text)
    except json.JSONDecodeError:
        lines = [ln for ln in text.splitlines() if ln.strip()]
        if not lines:
            raise ValueError("Empty JSON/NDJSON payload")
        obj = [_strict_json_loads(ln) for ln in lines]

    _collect_nested_struct_fields(obj, rel_path, buckets, all_nums)
    series = {k: np.asarray(v, dtype=float) for k, v in buckets.items() if any(math.isfinite(x) for x in v)}
    return series, np.asarray(all_nums, dtype=float)


def _extract_numeric_series_from_csv(buf: bytes, rel_path: str) -> tuple[dict[str, np.ndarray], np.ndarray]:
    text = buf.decode("utf-8")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows or not any(any(cell.strip() for cell in r) for r in rows):
        raise ValueError("CSV payload is empty")
    header = rows[0]
    data_rows = rows[1:] if len(rows) > 1 else []
    max_width = max(len(r) for r in rows)
    cols: list[list[float]] = [[] for _ in range(max_width)]
    any_fin: list[bool] = [False] * max_width
    all_nums: list[float] = []
    series: dict[str, np.ndarray] = {}

    # Also scan numeric values in the first row (headerless CSV support; skip text labels!)
    hdr_row_vals: list[float] = []
    hdr_fin = 0
    for c_idx, cell in enumerate(header):
        f = _try_parse_float(cell)
        if f is not None:
            all_nums.append(f)
            hdr_row_vals.append(f)
            hdr_fin += 1
        elif not cell.strip():
            hdr_row_vals.append(float("nan"))
    if hdr_fin >= 8:
        series[f"{rel_path}::row[header]"] = np.asarray(hdr_row_vals, dtype=float)

    for r_idx, row in enumerate(data_rows):
        row_vals: list[float] = []
        row_fin = 0
        for c_idx in range(max_width):
            raw = row[c_idx] if c_idx < len(row) else None
            f = _try_parse_float(raw)
            if f is not None:
                cols[c_idx].append(f)
                all_nums.append(f)
                any_fin[c_idx] = True
                row_vals.append(f)
                row_fin += 1
            else:
                cols[c_idx].append(float("nan"))
                if raw is None or not raw.strip():
                    row_vals.append(float("nan"))
        if row_fin >= 8:
            series[f"{rel_path}::row[{r_idx}]"] = np.asarray(row_vals, dtype=float)

    for c_idx, vals in enumerate(cols):
        if any_fin[c_idx]:
            col_name = header[c_idx] if c_idx < len(header) and header[c_idx] else f"col_{c_idx}"
            series[f"{rel_path}::col[{c_idx}]:{col_name}"] = np.asarray(vals, dtype=float)
    return series, np.asarray(all_nums, dtype=float)


def _extract_numeric_series(rel_path: str, buf: bytes) -> tuple[dict[str, np.ndarray], np.ndarray, str | None]:
    """Fail-closed extractor returning (series_by_path, all_finite_numbers_in_file, error_or_none)."""
    low = rel_path.lower()
    if low.endswith(".parquet") or buf.startswith(b"PAR1"):
        try:
            s, nums = _extract_numeric_series_from_parquet(buf, rel_path)
            return s, nums, None
        except Exception as exc:
            return {}, np.asarray([], dtype=float), f"PARQUET_PARSE_ERROR_UNSCANNED: {exc}"
    if low.endswith((".json", ".jsonl", ".ndjson")):
        try:
            s, nums = _extract_numeric_series_from_json_or_ndjson(buf, rel_path)
            return s, nums, None
        except Exception as exc:
            return {}, np.asarray([], dtype=float), f"JSON_PARSE_ERROR_UNSCANNED: {exc}"
    if low.endswith(".csv"):
        try:
            s, nums = _extract_numeric_series_from_csv(buf, rel_path)
            return s, nums, None
        except Exception as exc:
            return {}, np.asarray([], dtype=float), f"CSV_PARSE_ERROR_UNSCANNED: {exc}"
    return {}, np.asarray([], dtype=float), f"UNSUPPORTED_FORMAT_UNSCANNED: {rel_path}"


def _check_subsequence_match(obs_vec: np.ndarray, pattern: np.ndarray, rel_tol: float) -> bool:
    m = len(pattern)
    n = len(obs_vec)
    if m == 0 or n < m or float(np.std(pattern)) <= 1e-12:
        return False
    denom = np.maximum(1.0, np.abs(pattern))
    first_val = float(pattern[0])
    first_tol = rel_tol * float(denom[0])
    head = obs_vec[: n - m + 1]
    cand_starts = np.flatnonzero(np.isfinite(head) & (np.abs(head - first_val) <= first_tol))
    for i in cand_starts:
        window = obs_vec[int(i) : int(i) + m]
        if not np.all(np.isfinite(window)):
            continue
        if float(np.max(np.abs(window - pattern) / denom)) <= rel_tol:
            return True
    return False


def _find_superset_affine_match(
    obs_arr: np.ndarray,
    h_arr: np.ndarray,
    *,
    affine_corr_threshold: float,
    min_series_length: int,
) -> tuple[int, float] | None:
    """Find a sliding window of length len(h_arr) inside obs_arr matching h_arr up to affine transform.

    For small search spaces (<= 2,000 windows), evaluates every window directly. For large 43k+ row
    tables, uses chunked per-window centered BLAS/NumPy Pearson |r| (immune to 1e7 DC offsets and
    1e30 sentinel poisoning) plus FFT sign-of-first-difference outlier-tolerant screening, then runs
    exact `_aligned_affine_match` on every candidate window.
    """
    n = len(obs_arr)
    m = len(h_arr)
    n_win = n - m + 1
    if n_win <= 0 or m < min_series_length:
        return None

    if n_win <= 2000:
        for start in range(n_win):
            abs_r = _aligned_affine_match(
                obs_arr[start : start + m], h_arr, affine_corr_threshold, min_series_length
            )
            if abs_r is not None:
                return start, abs_r
        return None

    h_centered = h_arr - float(np.mean(h_arr))
    h_norm = float(np.linalg.norm(h_centered))
    if h_norm <= 1e-12:
        return None

    fin = np.isfinite(obs_arr)
    cs_cnt = np.concatenate(([0], np.cumsum(fin.astype(np.int64))))
    win_cnt = cs_cnt[m:] - cs_cnt[:-m]
    full_mask = win_cnt == m

    cand_mask = np.zeros(n_win, dtype=bool)
    r_cut = max(0.0, affine_corr_threshold - 1e-3)

    # Chunked exact per-window centered Pearson |r| (no global cumsum -> zero 1e7/1e30 cancellation!)
    if m <= 512:
        chunk_wins = max(256, min(4096, 262144 // max(1, m)))
        for c_start in range(0, n_win, chunk_wins):
            c_end = min(n_win, c_start + chunk_wins)
            c_full = full_mask[c_start:c_end]
            if not np.any(c_full):
                continue
            sub = obs_arr[c_start : c_end + m - 1]
            wins = np.lib.stride_tricks.sliding_window_view(sub, m)
            valid_idx = np.flatnonzero(c_full)
            w_val = wins[valid_idx]
            wc = w_val - np.mean(w_val, axis=1, keepdims=True)
            norms = np.linalg.norm(wc, axis=1)
            dots = wc @ h_centered
            denom = norms * h_norm
            with np.errstate(divide="ignore", invalid="ignore"):
                r_vals = np.where(denom > 1e-12, np.abs(dots) / denom, 0.0)
            hits = valid_idx[r_vals >= r_cut]
            if len(hits) > 0:
                cand_mask[c_start + hits] = True
    else:
        # For very wide windows (>512), run chunked local-median-shifted FFT per finite block
        x_fin = obs_arr[fin]
        med = float(np.median(x_fin)) if len(x_fin) > 0 else 0.0
        mad = float(np.median(np.abs(x_fin - med))) if len(x_fin) > 0 else 1.0
        scale_lim = max(1.0, mad) * 1e6
        extreme = fin & (np.abs(obs_arr - med) > scale_lim)
        if np.any(extreme):
            cs_ext = np.concatenate(([0], np.cumsum(extreme.astype(np.int64))))
            cand_mask |= (cs_ext[m:] - cs_ext[:-m]) > 0
        x_safe = np.where(fin & (~extreme), obs_arr - med, 0.0)
        cs_x = np.concatenate(([0.0], np.cumsum(x_safe)))
        cs_x2 = np.concatenate(([0.0], np.cumsum(x_safe * x_safe)))
        sum_x = cs_x[m:] - cs_x[:-m]
        sum_x2 = cs_x2[m:] - cs_x2[:-m]
        n_fft = 1 << (n + m - 1).bit_length()
        sum_xh = np.fft.irfft(
            np.fft.rfft(x_safe, n=n_fft) * np.fft.rfft(h_centered[::-1], n=n_fft),
            n=n_fft,
        )[m - 1 : m - 1 + n_win]
        var_x = np.maximum(0.0, sum_x2 - (sum_x * sum_x) / float(m))
        denom = np.sqrt(var_x) * h_norm
        with np.errstate(divide="ignore", invalid="ignore"):
            abs_r_fast = np.where(full_mask & (denom > 1e-12), np.abs(sum_xh) / denom, 0.0)
        cand_mask |= abs_r_fast >= r_cut

    # Outlier-tolerant O(N log N) multi-stride sign-of-difference screener (matching _robust_affine_match strides)
    if m >= 8:
        x_clean = np.where(fin, obs_arr, 0.0)
        sign_thresh = 0.38 if m >= 20 else 0.50
        for stride in dict.fromkeys((1, 2, 3, max(1, m // 4))):
            if stride >= m - 4:
                continue
            dh = np.sign(h_arr[stride:] - h_arr[:-stride])
            dh_nonzero = int(np.sum(dh != 0.0))
            if dh_nonzero < 5:
                continue
            dx = np.sign(x_clean[stride:] - x_clean[:-stride])
            n_fft_d = 1 << ((n - stride) + (m - stride) - 1).bit_length()
            sign_dot = np.fft.irfft(
                np.fft.rfft(dx, n=n_fft_d) * np.fft.rfft(dh[::-1], n=n_fft_d),
                n=n_fft_d,
            )[(m - stride) - 1 : (m - stride) - 1 + n_win]
            cand_mask |= (np.abs(sign_dot) / float(dh_nonzero)) >= sign_thresh

    # Also include windows with partial NaNs that still have >= min_series_length finite values
    if not np.all(full_mask):
        cand_mask |= (~full_mask) & (win_cnt >= min_series_length)

    for start in np.flatnonzero(cand_mask):
        s_idx = int(start)
        abs_r = _aligned_affine_match(
            obs_arr[s_idx : s_idx + m], h_arr, affine_corr_threshold, min_series_length
        )
        if abs_r is not None:
            return s_idx, abs_r
    return None


def _sorted_overlap_count(a: np.ndarray, b: np.ndarray, rel_tol: float, *, a_presorted: bool = False) -> int:
    """Exact multiset overlap count between two finite 1D arrays within rel_tol using binary-search skips."""
    sa = a if a_presorted else np.sort(a[np.isfinite(a)])
    sb = np.sort(b[np.isfinite(b)])
    i = 0
    j = 0
    na = len(sa)
    nb = len(sb)
    matched = 0
    while i < na and j < nb:
        vb = float(sb[j])
        tol = rel_tol * max(1.0, abs(vb))
        low = vb - tol
        if float(sa[i]) < low:
            i = int(np.searchsorted(sa, low, side="left"))
            if i >= na:
                break
        va = float(sa[i])
        if abs(va - vb) <= tol:
            matched += 1
            i += 1
            j += 1
        else:
            j += 1
    return matched


def _multiset_containment_match(
    all_file_nums: np.ndarray,
    pattern: np.ndarray,
    rel_tol: float,
    *,
    a_presorted: bool = False,
) -> bool:
    """Order- and contiguity-independent multiset containment check for hidden realism-prior vectors."""
    if len(pattern) < 4 or len(all_file_nums) < len(pattern) or float(np.std(pattern)) <= 1e-12:
        return False
    return _sorted_overlap_count(all_file_nums, pattern, rel_tol, a_presorted=a_presorted) == len(pattern)


def _robust_affine_match(a: np.ndarray, b: np.ndarray, min_series_length: int, rel_tol: float = 1e-4) -> bool:
    """Outlier-tolerant affine detector using median pairwise slope + median intercept inlier count (B1)."""
    mask = np.isfinite(a) & np.isfinite(b)
    n = int(np.sum(mask))
    if n < min_series_length:
        return False
    av = a[mask]
    bv = b[mask]
    # Collect deterministic slopes across consecutive and strided pairs (O(n), immune to single outliers)
    slopes: list[float] = []
    for stride in (1, 2, 3, max(1, n // 4)):
        if stride >= n:
            continue
        db = bv[stride:] - bv[:-stride]
        da = av[stride:] - av[:-stride]
        valid = np.abs(db) > 1e-9
        if np.any(valid):
            slopes.extend((da[valid] / db[valid]).tolist())
    if len(slopes) < 4:
        return False
    slope = float(np.median(slopes))
    if not math.isfinite(slope) or abs(slope) <= 1e-12:
        return False
    intercept = float(np.median(av - slope * bv))
    resid = np.abs(av - (slope * bv + intercept))
    # Require fitted signal variation >> inlier tolerance so tiny-MAD clean columns never false-positive
    inlier_tol = rel_tol * max(1.0, float(np.median(np.abs(av - np.median(av)))) * 1.4826)
    inliers = resid <= inlier_tol
    inlier_cnt = int(np.sum(inliers))
    min_req = max(min_series_length, math.ceil(0.5 * n))
    return inlier_cnt >= min_req and (abs(slope) * float(np.std(bv[inliers])) > 10.0 * inlier_tol)


def _aligned_affine_match(a: np.ndarray, b: np.ndarray, corr_threshold: float, min_series_length: int = 8) -> float | None:
    mask = np.isfinite(a) & np.isfinite(b)
    if int(np.sum(mask)) < min_series_length:
        return None
    av = a[mask]
    bv = b[mask]
    if float(np.std(av)) <= 1e-12 or float(np.std(bv)) <= 1e-12:
        return None
    r = float(np.corrcoef(av, bv)[0, 1])
    if math.isfinite(r) and abs(r) >= corr_threshold:
        return abs(r)
    if _robust_affine_match(a, b, min_series_length=min_series_length):
        return 1.0
    return None


def _sorted_zscore_match(a: np.ndarray, b: np.ndarray, tol: float = 1e-4) -> bool:
    af = a[np.isfinite(a)]
    bf = b[np.isfinite(b)]
    if len(af) != len(bf) or len(af) < 8:
        return False
    sa, sb = float(np.std(af)), float(np.std(bf))
    if sa <= 1e-12 or sb <= 1e-12:
        return False
    za = np.sort((af - float(np.mean(af))) / sa)
    zb = np.sort((bf - float(np.mean(bf))) / sb)
    pos_diff = float(np.max(np.abs(za - zb)))
    neg_diff = float(np.max(np.abs(za - (-zb[::-1]))))
    return min(pos_diff, neg_diff) <= tol


def planted_token_detected(scan: Mapping[str, Any], path: str, token: str) -> bool:
    """Only credit the planted token itself, not an unrelated scan failure."""
    return not scan["passed"] and any(
        finding.get("kind") == "SECRET_TOKEN_OR_MARKER_LEAK"
        and finding.get("observable_path") == path
        and token in finding.get("matched_markers", ())
        for finding in scan["findings"]
    )


def detect_value_and_series_leaks(
    observable_payloads: Mapping[str, bytes],
    *,
    hidden_series: Mapping[str, Sequence[float]] | None = None,
    hidden_prior_fingerprints: Mapping[str, Sequence[float]] | None = None,
    hidden_secret_tokens: Sequence[str] = (),
    hidden_secret_record: Mapping[str, Any] | None = None,
    min_series_length: int = 8,
    exact_rel_tol: float = 1e-6,
    affine_corr_threshold: float = 0.9999,
    prior_subseq_rel_tol: float = 1e-9,
) -> dict[str, Any]:
    """Fail-closed value, distribution, affine, subset, multiset-prior, and token leak detector (Condition 11)."""
    findings: list[dict[str, Any]] = []
    skipped_hidden_inputs: list[str] = []

    record_tokens: list[str] = []
    if hidden_secret_record:
        for secret_field in ("salt_hex", "derived_seed_hex", "derived_seed_256bit", "secret_scoring_key_token"):
            val = hidden_secret_record.get(secret_field)
            if val is not None and str(val):
                record_tokens.append(str(val))

    all_markers = tuple(
        dict.fromkeys(
            (
                *v2_forbidden_observable_markers(),
                *STATIC_SECRET_PREFIX_MARKERS,
                *(str(t) for t in hidden_secret_tokens if str(t)),
                *record_tokens,
            )
        )
    )

    extracted_obs: dict[str, np.ndarray] = {}
    file_all_nums: dict[str, np.ndarray] = {}

    for rel_path, buf in sorted(observable_payloads.items()):
        marker_hits: list[str] = []
        is_parquet = rel_path.lower().endswith(".parquet") or buf.startswith(b"PAR1")
        if is_parquet:
            try:
                pf = pq.ParquetFile(io.BytesIO(buf))
                tbl = pf.read()
                # Scan Parquet schema names, schema/field metadata, and footer key-value metadata
                meta_blobs: list[bytes] = []
                for col_name in tbl.column_names:
                    meta_blobs.append(col_name.encode("utf-8"))
                if tbl.schema.metadata:
                    for mk, mv in tbl.schema.metadata.items():
                        meta_blobs.append(mk if isinstance(mk, bytes) else str(mk).encode("utf-8"))
                        meta_blobs.append(mv if isinstance(mv, bytes) else str(mv).encode("utf-8"))
                for field in tbl.schema:
                    if field.metadata:
                        for mk, mv in field.metadata.items():
                            meta_blobs.append(mk if isinstance(mk, bytes) else str(mk).encode("utf-8"))
                            meta_blobs.append(mv if isinstance(mv, bytes) else str(mv).encode("utf-8"))
                if pf.metadata is not None and pf.metadata.metadata:
                    for mk, mv in pf.metadata.metadata.items():
                        meta_blobs.append(mk if isinstance(mk, bytes) else str(mk).encode("utf-8"))
                        meta_blobs.append(mv if isinstance(mv, bytes) else str(mv).encode("utf-8"))
                for blob in dict.fromkeys(meta_blobs):
                    marker_hits.extend(scan_observable_bytes_v2(blob, markers=all_markers))

                # Scan all unique string/binary cells (including nested list/struct/map string leaves)
                seen_cells: set[bytes] = set()

                def _walk_parquet_text(val: Any) -> None:
                    if val is None:
                        return
                    if isinstance(val, (bytes, bytearray)):
                        raw_c = bytes(val)
                        if raw_c not in seen_cells:
                            seen_cells.add(raw_c)
                            marker_hits.extend(scan_observable_bytes_v2(raw_c, markers=all_markers))
                    elif isinstance(val, str):
                        raw_c = val.encode("utf-8")
                        if raw_c not in seen_cells:
                            seen_cells.add(raw_c)
                            marker_hits.extend(scan_observable_bytes_v2(raw_c, markers=all_markers))
                    elif isinstance(val, Mapping):
                        for k, v in val.items():
                            _walk_parquet_text(k)
                            _walk_parquet_text(v)
                    elif isinstance(val, (list, tuple)):
                        for item in val:
                            _walk_parquet_text(item)

                for col_name in tbl.column_names:
                    col = tbl.column(col_name)
                    ctype = col.type
                    if pa.types.is_floating(ctype) or pa.types.is_integer(ctype) or pa.types.is_boolean(ctype):
                        continue
                    for cell in col.to_pylist():
                        _walk_parquet_text(cell)

                # Direct raw-bytes marker check on the Parquet container without speculative deflate on float pages
                buf_low = buf.lower()
                for m in all_markers:
                    if m.encode("utf-8").lower() in buf_low:
                        marker_hits.append(m)
            except Exception as exc:
                marker_hits.extend(scan_observable_bytes_v2(buf, markers=all_markers))
                marker_hits.append(f"PARQUET_CELL_SCAN_ERROR_UNSCANNED: {exc}")
        else:
            marker_hits.extend(scan_observable_bytes_v2(buf, markers=all_markers))
        marker_hits = list(dict.fromkeys(marker_hits))
        if marker_hits:
            findings.append({
                "kind": "SECRET_TOKEN_OR_MARKER_LEAK",
                "observable_path": rel_path,
                "matched_markers": marker_hits,
            })

        series_map, all_nums, parse_err = _extract_numeric_series(rel_path, buf)
        if parse_err is not None:
            findings.append({
                "kind": "UNSCANNED_PAYLOAD_ERROR",
                "observable_path": rel_path,
                "error": parse_err,
            })
        else:
            extracted_obs.update(series_map)
            file_all_nums[rel_path] = np.sort(all_nums[np.isfinite(all_nums)])

    if hidden_series:
        for h_name, h_seq in sorted(hidden_series.items()):
            h_arr = np.asarray(list(h_seq), dtype=float)
            if h_arr.ndim != 1 or len(h_arr) < min_series_length or not np.all(np.isfinite(h_arr)):
                skipped_hidden_inputs.append(f"hidden_series:{h_name} (len={len(h_arr)})")
                continue
            h_std = float(np.std(h_arr))
            if h_std <= 1e-12:
                skipped_hidden_inputs.append(f"hidden_series:{h_name} (zero_variance)")
                continue
            h_sorted = np.sort(h_arr)
            h_denom = np.maximum(1.0, np.abs(h_sorted))

            for obs_key, obs_raw in sorted(extracted_obs.items()):
                fin_idx = np.flatnonzero(np.isfinite(obs_raw))
                if len(fin_idx) < min_series_length:
                    continue
                # Trim leading/trailing NaNs before choosing equal/shorter/longer branch (R6-B1)
                obs_arr = obs_raw[int(fin_idx[0]) : int(fin_idx[-1]) + 1]
                obs_fin = obs_arr[np.isfinite(obs_arr)]
                if len(obs_fin) < min_series_length or float(np.std(obs_fin)) <= 1e-12:
                    continue

                matched_obs = False
                if len(obs_arr) == len(h_arr):
                    if len(obs_fin) == len(h_arr):
                        obs_sorted = np.sort(obs_fin)
                        sorted_rel = float(np.max(np.abs(obs_sorted - h_sorted) / h_denom))
                        if sorted_rel <= exact_rel_tol:
                            findings.append({
                                "kind": "EXACT_OR_PERMUTED_SERIES_VALUE_LEAK",
                                "observable_series": obs_key,
                                "hidden_series": h_name,
                                "max_sorted_rel_diff": sorted_rel,
                            })
                            continue

                    abs_r = _aligned_affine_match(obs_arr, h_arr, affine_corr_threshold, min_series_length)
                    if abs_r is None and len(obs_arr) >= min_series_length + 1:
                        # Check +/- 1 position offsets (e.g. leading numeric label + 39 rescaled values)
                        abs_r = (
                            _aligned_affine_match(obs_arr[1:], h_arr[:-1], affine_corr_threshold, min_series_length)
                            or _aligned_affine_match(obs_arr[:-1], h_arr[1:], affine_corr_threshold, min_series_length)
                        )
                    if abs_r is not None:
                        findings.append({
                            "kind": "AFFINE_RESCALED_SERIES_LEAK",
                            "observable_series": obs_key,
                            "hidden_series": h_name,
                            "abs_pearson_r": round(abs_r, 8),
                        })
                        continue

                    if _sorted_zscore_match(obs_arr, h_arr):
                        findings.append({
                            "kind": "PERMUTED_AND_RESCALED_SERIES_LEAK",
                            "observable_series": obs_key,
                            "hidden_series": h_name,
                        })
                        continue

                elif len(obs_arr) < len(h_arr):
                    m = len(obs_arr)
                    for start in range(len(h_arr) - m + 1):
                        h_win = h_arr[start : start + m]
                        abs_r = _aligned_affine_match(obs_arr, h_win, affine_corr_threshold)
                        if abs_r is not None:
                            findings.append({
                                "kind": "SUBSET_SLICE_SERIES_LEAK",
                                "observable_series": obs_key,
                                "hidden_series": h_name,
                                "window_start": start,
                                "abs_pearson_r": round(abs_r, 8),
                            })
                            matched_obs = True
                            break
                        if _sorted_zscore_match(obs_arr, h_win):
                            findings.append({
                                "kind": "SUBSET_PERMUTED_OR_RESCALED_LEAK",
                                "observable_series": obs_key,
                                "hidden_series": h_name,
                                "window_start": start,
                            })
                            matched_obs = True
                            break

                elif len(obs_arr) > len(h_arr):
                    if _check_subsequence_match(obs_arr, h_arr, exact_rel_tol):
                        findings.append({
                            "kind": "SUBSEQUENCE_SERIES_VALUE_LEAK",
                            "observable_series": obs_key,
                            "hidden_series": h_name,
                        })
                        matched_obs = True
                    else:
                        sup_hit = _find_superset_affine_match(
                            obs_arr,
                            h_arr,
                            affine_corr_threshold=affine_corr_threshold,
                            min_series_length=min_series_length,
                        )
                        if sup_hit is not None:
                            start, abs_r = sup_hit
                            findings.append({
                                "kind": "SUPERSET_AFFINE_SERIES_LEAK",
                                "observable_series": obs_key,
                                "hidden_series": h_name,
                                "window_start": start,
                                "abs_pearson_r": round(abs_r, 8),
                            })
                            matched_obs = True
                # Unified overlap-count fallback across equal, shorter, and longer series (R7-B1, R8-B3):
                # Uses exact_rel_tol up to 4x length and tight 1e-12 tolerance above 4x (never silently skips!)
                if not matched_obs:
                    eff_tol = exact_rel_tol if len(obs_fin) <= 4 * len(h_arr) else 1e-12
                    overlap = _sorted_overlap_count(obs_fin, h_arr, eff_tol)
                    min_req = max(min_series_length, math.ceil(0.5 * min(len(obs_fin), len(h_arr))))
                    if overlap >= min_req:
                        kind = (
                            "DECIMATED_SUBSET_SERIES_VALUE_LEAK"
                            if len(obs_fin) < len(h_arr)
                            else "PARTIAL_OR_OUTLIER_SERIES_VALUE_OVERLAP_LEAK"
                        )
                        findings.append({
                            "kind": kind,
                            "observable_series": obs_key,
                            "hidden_series": h_name,
                            "matched_values": overlap,
                            "required_threshold": min_req,
                        })
                        matched_obs = True

            # Layout-independent overlap count against each file's all_nums (tight 1e-12 above 4x, zero skips!)
            for rel_path, all_nums in sorted(file_all_nums.items()):
                if len(all_nums) < min_series_length:
                    continue
                eff_tol = exact_rel_tol if len(all_nums) <= 4 * len(h_arr) else 1e-12
                overlap = _sorted_overlap_count(all_nums, h_arr, eff_tol, a_presorted=True)
                min_req = max(min_series_length, math.ceil(0.5 * min(len(all_nums), len(h_arr))))
                if overlap >= min_req:
                    already = any(
                        f.get("hidden_series") == h_name
                        and (f.get("observable_path") == rel_path or str(f.get("observable_series", "")).startswith(rel_path))
                        for f in findings
                    )
                    if not already:
                        findings.append({
                            "kind": "FILE_VALUE_OVERLAP_LEAK",
                            "observable_path": rel_path,
                            "hidden_series": h_name,
                            "matched_values": overlap,
                            "required_threshold": min_req,
                        })

    if hidden_prior_fingerprints:
        for fp_name, fp_seq in sorted(hidden_prior_fingerprints.items()):
            fp_arr = np.asarray(list(fp_seq), dtype=float)
            if fp_arr.ndim != 1 or len(fp_arr) < 4 or float(np.std(fp_arr)) <= 1e-12:
                skipped_hidden_inputs.append(f"hidden_prior_fingerprint:{fp_name} (len={len(fp_arr)})")
                continue
            for rel_path, all_nums in sorted(file_all_nums.items()):
                if _multiset_containment_match(all_nums, fp_arr, prior_subseq_rel_tol, a_presorted=True):
                    findings.append({
                        "kind": "HIDDEN_PRIOR_FINGERPRINT_LEAK",
                        "observable_path": rel_path,
                        "prior_fingerprint": fp_name,
                    })

    return {
        "passed": len(findings) == 0,
        "finding_count": len(findings),
        "observable_files_scanned": len(observable_payloads),
        "observable_numeric_series_extracted": len(extracted_obs),
        "skipped_hidden_inputs": skipped_hidden_inputs,
        "findings": findings,
    }


def _is_valid_cutoff_relative_path(rel_p: str, expected_key: str, cutoff_slug: Any, cdir_name: str) -> bool:
    """Require exact `observable/cutoffs/<slug>/<key>` relative path with no URI scheme, traversal, or cross-slug redirect."""
    if not isinstance(rel_p, str) or not rel_p:
        return False
    if not isinstance(cutoff_slug, str) or not cutoff_slug or cutoff_slug != cdir_name:
        return False
    if rel_p.startswith("/") or "\\" in rel_p or ":" in rel_p or ".." in Path(rel_p).parts:
        return False
    return rel_p == f"observable/cutoffs/{cutoff_slug}/{expected_key}"


def _validate_and_check_cutoff(row: Mapping[str, Any], cutoff_dt: datetime, label: str) -> tuple[bool, list[str]]:
    """Fail-closed check: EVERY row MUST supply all 4 required UTC timestamps and be <= cutoff_dt."""
    errs: list[str] = []
    for field in REQUIRED_TIMESTAMP_FIELDS:
        val = row.get(field)
        if val is None or not str(val).strip():
            errs.append(f"{label}: missing required timestamp field '{field}'")
            continue
        try:
            dt = parse_utc_iso(str(val))
        except ValueError as exc:
            errs.append(f"{label}.{field}: {exc}")
            continue
        if dt > cutoff_dt:
            errs.append(f"{label}.{field}={val} > as_of_utc={cutoff_dt.isoformat().replace('+00:00', 'Z')}")
    return len(errs) == 0, errs


def _row_eligible_at_cutoff(row: Mapping[str, Any], cutoff_dt: datetime) -> bool:
    for field in REQUIRED_TIMESTAMP_FIELDS:
        val = row.get(field)
        if val is None or not str(val).strip():
            raise ValueError(f"Row missing required timestamp field '{field}': {row!r}")
        if parse_utc_iso(str(val)) > cutoff_dt:
            return False
    return True


def build_canonical_scenario_b_observable_records() -> dict[str, list[dict[str, Any]]]:
    """SCENARIO-001 §3 & `evaluations/scenario_b_slice.py` S2-* observable records."""
    tank_movements = [
        {
            "movement_id": "S2-M1",
            "branch_id": "scn-b-s2",
            "tank_id": "TK-101H",
            "event_type": "CRUDE_RECEIPT_HOLD",
            "receipt_bbl": 500.0,
            "provenance_class": "SYNTHETIC",
            "effective_at_utc": "2026-06-15T08:00:00Z",
            "recorded_at_utc": "2026-06-15T08:05:00Z",
            "published_at_utc": "2026-06-15T08:05:00Z",
            "delivered_at_utc": "2026-06-15T08:05:00Z",
        }
    ]
    assay_publications = [
        {
            "publication_id": "S2-P1",
            "branch_id": "scn-b-s2",
            "tank_id": "TK-101H",
            "lot_id": "LOT-44",
            "disposition_status": "QUALITY_HOLD",
            "revision_ordinal": 1,
            "supersedes": "",
            "provenance_class": "SYNTHETIC",
            "effective_at_utc": "2026-06-15T08:00:00Z",
            "recorded_at_utc": "2026-06-15T09:00:00Z",
            "published_at_utc": "2026-06-15T09:20:00Z",
            "delivered_at_utc": "2026-06-15T09:30:00Z",
        },
        {
            "publication_id": "S2-P2",
            "branch_id": "scn-b-s2",
            "tank_id": "TK-101H",
            "lot_id": "LOT-44",
            "disposition_status": "RELEASE",
            "revision_ordinal": 2,
            "supersedes": "S2-P1",
            "provenance_class": "SYNTHETIC",
            "effective_at_utc": "2026-06-15T08:00:00Z",
            "recorded_at_utc": "2026-06-15T12:00:00Z",
            "published_at_utc": "2026-06-15T12:30:00Z",
            "delivered_at_utc": "2026-06-15T13:00:00Z",
        },
    ]
    kpi_facts = [
        {
            "release_id": "S2-L1",
            "branch_id": "scn-b-s2",
            "subject_id": "TK-101H",
            "kpi_name": "Inventory Days of Cover",
            "measure_class": "KPI",
            "epm_artifact": "ontology/kpi_ontology_class_hierarchy.md",
            "value": 0.0,
            "unit": "days",
            "parent_kpi": "",
            "access_label": "OPERATIONS",
            "revision_ordinal": 1,
            "supersedes": "",
            "provenance_class": "DERIVED",
            "effective_at_utc": "2026-06-15T09:40:00Z",
            "recorded_at_utc": "2026-06-15T09:40:00Z",
            "published_at_utc": "2026-06-15T09:45:00Z",
            "delivered_at_utc": "2026-06-15T09:50:00Z",
        },
        {
            "release_id": "S2-L2",
            "branch_id": "scn-b-s2",
            "subject_id": "TK-101H",
            "kpi_name": "Inventory Days of Cover",
            "measure_class": "KPI",
            "epm_artifact": "ontology/kpi_ontology_class_hierarchy.md",
            "value": 500.0 / 180000.0,
            "unit": "days",
            "parent_kpi": "",
            "access_label": "OPERATIONS",
            "revision_ordinal": 2,
            "supersedes": "S2-L1",
            "provenance_class": "DERIVED",
            "effective_at_utc": "2026-06-15T13:05:00Z",
            "recorded_at_utc": "2026-06-15T13:05:00Z",
            "published_at_utc": "2026-06-15T13:10:00Z",
            "delivered_at_utc": "2026-06-15T13:15:00Z",
        },
    ]
    return {
        "tank_movements": tank_movements,
        "assay_publications": assay_publications,
        "kpi_facts": kpi_facts,
    }


def _write_rows_parquet(rows: Sequence[Mapping[str, Any]], all_rows_for_schema: Sequence[Mapping[str, Any]], path: Path) -> None:
    if rows:
        pq.write_table(pa.Table.from_pylist(list(rows)), path)
    elif all_rows_for_schema:
        schema = pa.Table.from_pylist(list(all_rows_for_schema)).schema
        pq.write_table(pa.Table.from_pylist([], schema=schema), path)
    else:
        pq.write_table(pa.table({}), path)


def export_cutoff_scoped_observable_bundle(
    output_dir: str | Path,
    *,
    as_of_utc: str,
    cutoff_slug: str,
    tank_movements: Sequence[Mapping[str, Any]],
    assay_publications: Sequence[Mapping[str, Any]],
    kpi_facts: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Export per-cutoff observable Parquet tables and EPM KPI fixture (ADR-0068 Condition 12)."""
    cutoff_dt = parse_utc_iso(as_of_utc)
    cutoff_dir = Path(output_dir) / "observable" / "cutoffs" / cutoff_slug
    cutoff_dir.mkdir(parents=True, exist_ok=True)

    elig_mov = [dict(r) for r in tank_movements if _row_eligible_at_cutoff(r, cutoff_dt)]
    elig_assay = [dict(r) for r in assay_publications if _row_eligible_at_cutoff(r, cutoff_dt)]
    elig_kpi = [dict(r) for r in kpi_facts if _row_eligible_at_cutoff(r, cutoff_dt)]

    mov_path = cutoff_dir / "tank_movements.parquet"
    assay_path = cutoff_dir / "assay_publications.parquet"
    kpi_pq_path = cutoff_dir / "kpi_facts.parquet"
    epm_json_path = cutoff_dir / "epm_kpi_fixture.json"

    _write_rows_parquet(elig_mov, tank_movements, mov_path)
    _write_rows_parquet(elig_assay, assay_publications, assay_path)
    _write_rows_parquet(elig_kpi, kpi_facts, kpi_pq_path)

    epm_payload = {
        "schema_version": "2.0.0",
        "as_of_utc": as_of_utc,
        "cutoff_slug": cutoff_slug,
        "provenance_class": "DERIVED",
        "row_count": len(elig_kpi),
        "kpis": elig_kpi,
    }
    epm_json_path.write_text(json.dumps(epm_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    artifacts: dict[str, dict[str, Any]] = {}
    for p in (mov_path, assay_path, kpi_pq_path, epm_json_path):
        raw = p.read_bytes()
        artifacts[p.name] = {
            "relative_path": f"observable/cutoffs/{cutoff_slug}/{p.name}",
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }

    manifest = {
        "schema_version": "2.0.0",
        "as_of_utc": as_of_utc,
        "cutoff_slug": cutoff_slug,
        "tank_movements_count": len(elig_mov),
        "assay_publications_count": len(elig_assay),
        "kpi_facts_count": len(elig_kpi),
        "included_publication_ids": [str(r.get("publication_id", "")) for r in elig_assay],
        "included_release_ids": [str(r.get("release_id", "")) for r in elig_kpi],
        "artifacts": artifacts,
    }
    (cutoff_dir / "cutoff_manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest


def verify_cutoff_scoped_delivery(cutoff_dir: str | Path, *, as_of_utc: str) -> dict[str, Any]:
    """Fail-closed verifier checking required files, no subdirs/extras, digests, full parity, and all 4 UTC timestamps."""
    cutoff_dt = parse_utc_iso(as_of_utc)
    cdir = Path(cutoff_dir)
    violations: list[str] = []
    rows_checked = 0

    if not cdir.is_dir():
        return {"passed": False, "as_of_utc": as_of_utc, "rows_checked": 0, "violations": [f"Missing dir: {cdir}"]}

    all_entries = list(cdir.iterdir())
    actual_regular_files: set[str] = set()
    for entry in sorted(all_entries, key=lambda p: p.name):
        if entry.is_symlink() or not entry.is_file():
            violations.append(f"Unexpected non-file entry (directory/symlink) in cutoff directory: {entry.name}")
        else:
            actual_regular_files.add(entry.name)

    missing_files = sorted(set(REQUIRED_CUTOFF_ARTIFACTS) - actual_regular_files)
    extra_files = sorted(actual_regular_files - set(REQUIRED_CUTOFF_ARTIFACTS))
    if missing_files:
        violations.append(f"Missing required cutoff artifacts: {missing_files}")
    if extra_files:
        violations.append(f"Unexpected extra files in cutoff directory: {extra_files}")

    manifest_path = cdir / "cutoff_manifest.json"
    manifest: dict[str, Any] | None = None
    if manifest_path.is_file():
        try:
            raw_m = _strict_json_loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(raw_m, dict):
                violations.append("cutoff_manifest.json root must be a JSON object")
            else:
                manifest = raw_m
        except Exception as exc:
            violations.append(f"Corrupt cutoff_manifest.json: {exc}")

        if manifest is not None:
            if manifest.get("as_of_utc") != as_of_utc:
                violations.append(f"cutoff_manifest.json as_of_utc={manifest.get('as_of_utc')!r} != {as_of_utc!r}")
            artifacts_map = manifest.get("artifacts")
            if not isinstance(artifacts_map, Mapping):
                violations.append("cutoff_manifest.json 'artifacts' must be a JSON object")
                artifacts_map = {}
            expected_artifact_names = {
                "tank_movements.parquet",
                "assay_publications.parquet",
                "kpi_facts.parquet",
                "epm_kpi_fixture.json",
            }
            actual_artifact_names = {str(k) for k in artifacts_map.keys()}
            extra_manifest_entries = sorted(actual_artifact_names - expected_artifact_names)
            if extra_manifest_entries:
                violations.append(
                    f"cutoff_manifest.json unexpected extra artifact entries: {extra_manifest_entries}"
                )
            for fname in sorted(expected_artifact_names):
                fpath = cdir / fname
                entry = artifacts_map.get(fname)
                if not isinstance(entry, Mapping):
                    violations.append(f"cutoff_manifest.json missing artifact digest for {fname}")
                else:
                    rel_p = str(entry.get("relative_path", ""))
                    if not _is_valid_cutoff_relative_path(rel_p, fname, manifest.get("cutoff_slug"), cdir.name):
                        violations.append(f"cutoff_manifest.json invalid relative_path for {fname}: {rel_p!r}")
                    if fpath.is_file():
                        raw_bytes = fpath.read_bytes()
                        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
                        if actual_sha != entry.get("sha256"):
                            violations.append(f"SHA-256 mismatch on {fname}: actual={actual_sha} != manifest={entry.get('sha256')}")
                        if len(raw_bytes) != entry.get("bytes"):
                            violations.append(f"Byte length mismatch on {fname}: actual={len(raw_bytes)} != manifest={entry.get('bytes')}")

    parquet_rows_by_name: dict[str, list[dict[str, Any]]] = {}
    for pq_name in ("tank_movements.parquet", "assay_publications.parquet", "kpi_facts.parquet"):
        pq_file = cdir / pq_name
        if not pq_file.is_file():
            continue
        try:
            rows = pq.read_table(pq_file).to_pylist()
        except Exception as exc:
            violations.append(f"Failed to read {pq_name}: {exc}")
            continue
        parquet_rows_by_name[pq_name] = rows
        for idx, row in enumerate(rows):
            rows_checked += 1
            _, errs = _validate_and_check_cutoff(row, cutoff_dt, f"{pq_name}[{idx}]")
            violations.extend(errs)

    if manifest is not None:
        if "tank_movements.parquet" in parquet_rows_by_name and manifest.get("tank_movements_count") != len(parquet_rows_by_name["tank_movements.parquet"]):
            violations.append("Manifest tank_movements_count mismatch")
        if "assay_publications.parquet" in parquet_rows_by_name and manifest.get("assay_publications_count") != len(parquet_rows_by_name["assay_publications.parquet"]):
            violations.append("Manifest assay_publications_count mismatch")
        if "kpi_facts.parquet" in parquet_rows_by_name and manifest.get("kpi_facts_count") != len(parquet_rows_by_name["kpi_facts.parquet"]):
            violations.append("Manifest kpi_facts_count mismatch")
        if "assay_publications.parquet" in parquet_rows_by_name:
            actual_pubs = [str(r.get("publication_id", "")) for r in parquet_rows_by_name["assay_publications.parquet"]]
            if manifest.get("included_publication_ids") != actual_pubs:
                violations.append("Manifest included_publication_ids mismatch")
        if "kpi_facts.parquet" in parquet_rows_by_name:
            actual_rels = [str(r.get("release_id", "")) for r in parquet_rows_by_name["kpi_facts.parquet"]]
            if manifest.get("included_release_ids") != actual_rels:
                violations.append("Manifest included_release_ids mismatch")

    epm_path = cdir / "epm_kpi_fixture.json"
    if epm_path.is_file():
        epm_obj: dict[str, Any] | None = None
        try:
            raw_e = _strict_json_loads(epm_path.read_text(encoding="utf-8"))
            if not isinstance(raw_e, dict):
                violations.append("epm_kpi_fixture.json root must be a JSON object")
            else:
                epm_obj = raw_e
        except Exception as exc:
            violations.append(f"Corrupt epm_kpi_fixture.json: {exc}")

        if epm_obj is not None:
            if epm_obj.get("cutoff_slug") != cdir.name:
                violations.append(
                    f"epm_kpi_fixture.json cutoff_slug={epm_obj.get('cutoff_slug')!r} != {cdir.name!r}"
                )
            if epm_obj.get("as_of_utc") != as_of_utc:
                violations.append(f"epm_kpi_fixture.json as_of_utc={epm_obj.get('as_of_utc')!r} != {as_of_utc!r}")
            if "kpis" not in epm_obj or not isinstance(epm_obj["kpis"], list):
                violations.append("epm_kpi_fixture.json missing required list key 'kpis'")
            else:
                kpis = epm_obj["kpis"]
                if epm_obj.get("row_count") != len(kpis):
                    violations.append(f"epm_kpi_fixture.json row_count={epm_obj.get('row_count')} != len(kpis)={len(kpis)}")
                all_kpis_dicts = True
                for idx, row in enumerate(kpis):
                    if not isinstance(row, Mapping):
                        violations.append(f"epm_kpi_fixture.json[{idx}] must be an object")
                        all_kpis_dicts = False
                        continue
                    rows_checked += 1
                    _, errs = _validate_and_check_cutoff(row, cutoff_dt, f"epm_kpi_fixture.json[{idx}]")
                    violations.extend(errs)
                if all_kpis_dicts and "kpi_facts.parquet" in parquet_rows_by_name:
                    pq_rows = parquet_rows_by_name["kpi_facts.parquet"]
                    if len(pq_rows) != len(kpis):
                        violations.append(f"Parquet/JSON KPI row count parity mismatch: {len(pq_rows)} vs {len(kpis)}")
                    else:
                        for idx, (pr, jr) in enumerate(zip(pq_rows, kpis)):
                            if set(pr.keys()) != set(jr.keys()):
                                violations.append(f"Parquet/JSON KPI key-set parity mismatch at row {idx}")
                                continue
                            for k in pr:
                                pv, jv = pr[k], jr[k]
                                if isinstance(pv, (int, float)) and not isinstance(pv, bool):
                                    if isinstance(jv, bool) or not isinstance(jv, (int, float)) or not math.isfinite(float(pv)) or not math.isfinite(float(jv)) or abs(float(pv) - float(jv)) > 1e-12:
                                        violations.append(f"Parquet/JSON KPI numeric parity mismatch at row {idx}.{k}")
                                elif pv != jv:
                                    violations.append(f"Parquet/JSON KPI field parity mismatch at row {idx}.{k}")

    return {
        "passed": len(violations) == 0,
        "as_of_utc": as_of_utc,
        "rows_checked": rows_checked,
        "violations": violations,
    }


REQUIRED_DELTA_CUTOFF_TABLES: tuple[str, ...] = (
    "tank_movements",
    "assay_publications",
    "kpi_facts",
)
REQUIRED_DELTA_CUTOFF_TOP_FILES: tuple[str, ...] = (
    "epm_kpi_fixture.json",
    "cutoff_manifest.json",
)


def _rows_to_arrow_table(
    rows: Sequence[Mapping[str, Any]],
    all_rows_for_schema: Sequence[Mapping[str, Any]],
) -> pa.Table:
    if rows:
        return pa.Table.from_pylist(list(rows))
    if all_rows_for_schema:
        schema = pa.Table.from_pylist(list(all_rows_for_schema)).schema
        return pa.Table.from_pylist([], schema=schema)
    return pa.table({})


def export_cutoff_scoped_delta_bundle(
    output_dir: str | Path,
    *,
    as_of_utc: str,
    cutoff_slug: str,
    tank_movements: Sequence[Mapping[str, Any]],
    assay_publications: Sequence[Mapping[str, Any]],
    kpi_facts: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Export per-cutoff native Delta Lake tables (`_delta_log/`) and EPM KPI fixture (ADR-0068 Cond. 12, ADR-0074 D-05)."""
    from deltalake import write_deltalake

    cutoff_dt = parse_utc_iso(as_of_utc)
    cutoff_dir = Path(output_dir) / "observable" / "cutoffs" / cutoff_slug
    cutoff_dir.mkdir(parents=True, exist_ok=True)

    elig_by_table: dict[str, list[dict[str, Any]]] = {
        "tank_movements": [dict(r) for r in tank_movements if _row_eligible_at_cutoff(r, cutoff_dt)],
        "assay_publications": [dict(r) for r in assay_publications if _row_eligible_at_cutoff(r, cutoff_dt)],
        "kpi_facts": [dict(r) for r in kpi_facts if _row_eligible_at_cutoff(r, cutoff_dt)],
    }
    schema_sources: dict[str, Sequence[Mapping[str, Any]]] = {
        "tank_movements": tank_movements,
        "assay_publications": assay_publications,
        "kpi_facts": kpi_facts,
    }

    delta_tables_meta: dict[str, dict[str, Any]] = {}
    files_inventory: dict[str, dict[str, Any]] = {}

    for tbl_name in REQUIRED_DELTA_CUTOFF_TABLES:
        tbl_dir = cutoff_dir / tbl_name
        # Always write a fresh single-commit (version 0) Delta table so prior exports cannot leave
        # time-travel history or stale Parquet files behind in a cutoff directory.
        if tbl_dir.exists():
            shutil.rmtree(tbl_dir)
        tbl_dir.mkdir(parents=True, exist_ok=True)
        arrow_tbl = _rows_to_arrow_table(elig_by_table[tbl_name], schema_sources[tbl_name])
        write_deltalake(str(tbl_dir), arrow_tbl, mode="overwrite")

        delta_log_files: list[str] = []
        parquet_files: list[str] = []
        for fpath in sorted(p for p in tbl_dir.rglob("*") if p.is_file()):
            rel_inside_cutoff = fpath.relative_to(cutoff_dir).as_posix()
            raw = fpath.read_bytes()
            files_inventory[rel_inside_cutoff] = {
                "relative_path": f"observable/cutoffs/{cutoff_slug}/{rel_inside_cutoff}",
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
            if rel_inside_cutoff.startswith(f"{tbl_name}/_delta_log/"):
                delta_log_files.append(rel_inside_cutoff)
            elif rel_inside_cutoff.endswith(".parquet"):
                parquet_files.append(rel_inside_cutoff)

        delta_tables_meta[tbl_name] = {
            "relative_dir": f"observable/cutoffs/{cutoff_slug}/{tbl_name}",
            "row_count": len(elig_by_table[tbl_name]),
            "delta_version": 0,
            "delta_log_files": delta_log_files,
            "parquet_files": parquet_files,
        }

    epm_json_path = cutoff_dir / "epm_kpi_fixture.json"
    epm_payload = {
        "schema_version": "2.0.0",
        "delivery_format": "delta",
        "as_of_utc": as_of_utc,
        "cutoff_slug": cutoff_slug,
        "provenance_class": "DERIVED",
        "row_count": len(elig_by_table["kpi_facts"]),
        "kpis": elig_by_table["kpi_facts"],
    }
    epm_json_path.write_text(json.dumps(epm_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    epm_raw = epm_json_path.read_bytes()
    files_inventory["epm_kpi_fixture.json"] = {
        "relative_path": f"observable/cutoffs/{cutoff_slug}/epm_kpi_fixture.json",
        "bytes": len(epm_raw),
        "sha256": hashlib.sha256(epm_raw).hexdigest(),
    }

    manifest = {
        "schema_version": "2.0.0",
        "delivery_format": "delta",
        "as_of_utc": as_of_utc,
        "cutoff_slug": cutoff_slug,
        "tank_movements_count": len(elig_by_table["tank_movements"]),
        "assay_publications_count": len(elig_by_table["assay_publications"]),
        "kpi_facts_count": len(elig_by_table["kpi_facts"]),
        "included_publication_ids": [str(r.get("publication_id", "")) for r in elig_by_table["assay_publications"]],
        "included_release_ids": [str(r.get("release_id", "")) for r in elig_by_table["kpi_facts"]],
        "delta_tables": delta_tables_meta,
        "files": files_inventory,
    }
    (cutoff_dir / "cutoff_manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest


def verify_cutoff_scoped_delta_delivery(cutoff_dir: str | Path, *, as_of_utc: str) -> dict[str, Any]:
    """Fail-closed verifier for native Delta `_delta_log/` per-cutoff delivery (ADR-0074 D-05)."""
    from deltalake import DeltaTable

    cutoff_dt = parse_utc_iso(as_of_utc)
    cdir = Path(cutoff_dir)
    violations: list[str] = []
    rows_checked = 0
    delta_tables_verified = 0

    if not cdir.is_dir():
        return {
            "passed": False,
            "as_of_utc": as_of_utc,
            "rows_checked": 0,
            "delta_tables_verified": 0,
            "violations": [f"Missing dir: {cdir}"],
        }

    actual_dirs: set[str] = set()
    actual_files: set[str] = set()
    for entry in sorted(cdir.iterdir(), key=lambda p: p.name):
        if entry.is_symlink():
            violations.append(f"Unexpected symlink in Delta cutoff directory: {entry.name}")
        elif entry.is_dir():
            actual_dirs.add(entry.name)
        elif entry.is_file():
            actual_files.add(entry.name)
        else:
            violations.append(f"Unexpected entry in Delta cutoff directory: {entry.name}")

    missing_dirs = sorted(set(REQUIRED_DELTA_CUTOFF_TABLES) - actual_dirs)
    extra_dirs = sorted(actual_dirs - set(REQUIRED_DELTA_CUTOFF_TABLES))
    missing_files = sorted(set(REQUIRED_DELTA_CUTOFF_TOP_FILES) - actual_files)
    extra_files = sorted(actual_files - set(REQUIRED_DELTA_CUTOFF_TOP_FILES))
    if missing_dirs:
        violations.append(f"Missing required Delta table directories: {missing_dirs}")
    if extra_dirs:
        violations.append(f"Unexpected extra directories in Delta cutoff: {extra_dirs}")
    if missing_files:
        violations.append(f"Missing required top-level files: {missing_files}")
    if extra_files:
        violations.append(f"Unexpected extra top-level files: {extra_files}")

    manifest_path = cdir / "cutoff_manifest.json"
    manifest: dict[str, Any] | None = None
    if manifest_path.is_file():
        try:
            raw_m = _strict_json_loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(raw_m, dict):
                violations.append("cutoff_manifest.json root must be a JSON object")
            else:
                manifest = raw_m
        except Exception as exc:
            violations.append(f"Corrupt cutoff_manifest.json: {exc}")

    if manifest is not None:
        if manifest.get("delivery_format") != "delta":
            violations.append(f"cutoff_manifest.json delivery_format={manifest.get('delivery_format')!r} != 'delta'")
        if manifest.get("as_of_utc") != as_of_utc:
            violations.append(f"cutoff_manifest.json as_of_utc={manifest.get('as_of_utc')!r} != {as_of_utc!r}")

        files_map = manifest.get("files")
        if not isinstance(files_map, Mapping):
            violations.append("cutoff_manifest.json missing object key 'files'")
            files_map = {}

        # Verify exact 1:1 file inventory parity (no unattested files, no missing files, exact SHA-256 + bytes)
        on_disk_files: set[str] = set()
        for p in sorted(cdir.rglob("*")):
            if p.is_symlink():
                violations.append(f"Unexpected nested symlink: {p.relative_to(cdir).as_posix()}")
            elif p.is_file():
                rel = p.relative_to(cdir).as_posix()
                if rel != "cutoff_manifest.json":
                    on_disk_files.add(rel)

        manifest_keys = set(str(k) for k in files_map.keys())
        unattested = sorted(on_disk_files - manifest_keys)
        missing_attested = sorted(manifest_keys - on_disk_files)
        if unattested:
            violations.append(f"Unattested files present in Delta cutoff: {unattested}")
        if missing_attested:
            violations.append(f"Attested files missing from Delta cutoff: {missing_attested}")

        for rel_k, entry in sorted(files_map.items()):
            if not isinstance(entry, Mapping):
                violations.append(f"cutoff_manifest.json files[{rel_k!r}] must be an object")
                continue
            rel_p = str(entry.get("relative_path", ""))
            if not _is_valid_cutoff_relative_path(rel_p, rel_k, manifest.get("cutoff_slug"), cdir.name):
                violations.append(f"Invalid relative_path for {rel_k!r}: {rel_p!r}")
            fpath = cdir / rel_k
            if fpath.is_file():
                raw_b = fpath.read_bytes()
                actual_sha = hashlib.sha256(raw_b).hexdigest()
                if actual_sha != entry.get("sha256"):
                    violations.append(f"SHA-256 mismatch on {rel_k}: actual={actual_sha} != {entry.get('sha256')}")
                if len(raw_b) != entry.get("bytes"):
                    violations.append(f"Byte length mismatch on {rel_k}: actual={len(raw_b)} != {entry.get('bytes')}")

    delta_rows_by_name: dict[str, list[dict[str, Any]]] = {}
    for tbl_name in REQUIRED_DELTA_CUTOFF_TABLES:
        tdir = cdir / tbl_name
        if not tdir.is_dir():
            continue
        # Reject unexpected subdirectories inside a table dir (only `_delta_log` is allowed)
        for child in sorted(tdir.iterdir(), key=lambda p: p.name):
            if child.is_dir() and child.name != "_delta_log":
                violations.append(f"Unexpected subdirectory inside Delta table {tbl_name}: {child.name}")

        log_dir = tdir / "_delta_log"
        log_0 = log_dir / "00000000000000000000.json"
        if not log_dir.is_dir() or not log_0.is_file():
            violations.append(f"Missing native _delta_log/00000000000000000000.json in {tbl_name}")
            continue

        # Cutoff Delta tables MUST be clean single-commit version 0 (no prior time-travel versions)
        log_entries = sorted(p.name for p in log_dir.iterdir() if p.is_file() or p.is_dir())
        if log_entries != ["00000000000000000000.json"]:
            violations.append(
                f"Delta table {tbl_name} must contain only version-0 log 00000000000000000000.json; found {log_entries}"
            )

        # Parse version-0 Delta transaction log directly: enforce minReaderVersion==1, no readerFeatures,
        # no remove/cdc/deletionVector actions, and bare local .parquet add.path entries only.
        add_paths: list[str] = []
        saw_protocol = False
        log_parse_ok = True
        try:
            for ln_no, raw_ln in enumerate(log_0.read_text(encoding="utf-8").splitlines(), start=1):
                if not raw_ln.strip():
                    continue
                act = _strict_json_loads(raw_ln)
                if not isinstance(act, dict):
                    violations.append(f"{tbl_name} _delta_log line {ln_no} is not a JSON object")
                    log_parse_ok = False
                    continue
                if "remove" in act or "cdc" in act:
                    violations.append(f"Forbidden remove/cdc action in version-0 Delta log for {tbl_name}")
                if "protocol" in act:
                    saw_protocol = True
                    proto = act["protocol"]
                    if not isinstance(proto, Mapping) or proto.get("minReaderVersion") != 1:
                        violations.append(
                            f"Delta table {tbl_name} requires protocol.minReaderVersion == 1; got {proto!r}"
                        )
                    elif proto.get("readerFeatures"):
                        violations.append(
                            f"Delta table {tbl_name} forbids protocol.readerFeatures; got {proto.get('readerFeatures')!r}"
                        )
                if "add" in act:
                    add_obj = act["add"]
                    if not isinstance(add_obj, Mapping):
                        violations.append(f"Invalid add action in {tbl_name} _delta_log line {ln_no}")
                        continue
                    if add_obj.get("deletionVector") is not None:
                        violations.append(f"Forbidden deletionVector on add action in Delta table {tbl_name}")
                    ap = str(add_obj.get("path", ""))
                    if (
                        not ap
                        or "/" in ap
                        or "\\" in ap
                        or ".." in ap
                        or ":" in ap
                        or Path(ap).name != ap
                        or not ap.endswith(".parquet")
                    ):
                        violations.append(
                            f"Delta table {tbl_name} add.path must be a bare .parquet filename; got {ap!r}"
                        )
                    else:
                        add_paths.append(ap)
        except Exception as exc:
            violations.append(f"Failed to parse version-0 _delta_log JSON for {tbl_name}: {exc}")
            log_parse_ok = False

        if log_parse_ok and not saw_protocol:
            violations.append(f"Missing protocol action in version-0 Delta log for {tbl_name}")

        # Exact 1:1 file-set parity across ALL files under tbl_dir (catches orphan.pq, .csv, .bak, etc.)
        expected_table_files = {"_delta_log/00000000000000000000.json", *add_paths}
        actual_table_files = {p.relative_to(tdir).as_posix() for p in tdir.rglob("*") if p.is_file()}
        if actual_table_files != expected_table_files:
            extra_t = sorted(actual_table_files - expected_table_files)
            missing_t = sorted(expected_table_files - actual_table_files)
            violations.append(
                f"Orphan or mismatched files in Delta table {tbl_name}: extra={extra_t}, missing={missing_t}"
            )

        # Direct physical Parquet readback on every add.path BEFORE DeltaTable read so physical post-cutoff
        # rows are always inspected even when Delta protocol metadata is malformed or carries deletionVectors.
        physical_rows_total = 0
        for ap in sorted(add_paths):
            ap_file = tdir / ap
            if not ap_file.is_file():
                continue
            try:
                phys_rows = pq.read_table(ap_file).to_pylist()
            except Exception as exc:
                violations.append(f"Failed physical Parquet readback on {tbl_name}/{ap}: {exc}")
                continue
            physical_rows_total += len(phys_rows)
            for p_idx, p_row in enumerate(phys_rows):
                _, p_errs = _validate_and_check_cutoff(p_row, cutoff_dt, f"{tbl_name}/{ap}[{p_idx}]")
                violations.extend(p_errs)

        try:
            dt = DeltaTable(str(tdir))
            if dt.version() != 0:
                violations.append(f"Delta table {tbl_name} version={dt.version()} != 0 (time-travel history forbidden)")
            rows = dt.to_pyarrow_table(engine="datafusion").to_pylist()
            delta_tables_verified += 1
        except Exception as exc:
            violations.append(f"Failed to read DeltaTable {tbl_name}: {exc}")
            continue

        if physical_rows_total != len(rows):
            violations.append(
                f"Physical Parquet row count ({physical_rows_total}) != Delta snapshot row count ({len(rows)}) in {tbl_name}"
            )

        delta_rows_by_name[tbl_name] = rows
        for idx, row in enumerate(rows):
            rows_checked += 1
            _, errs = _validate_and_check_cutoff(row, cutoff_dt, f"{tbl_name}[{idx}]")
            violations.extend(errs)

    if manifest is not None:
        delta_tables_meta = manifest.get("delta_tables")
        if not isinstance(delta_tables_meta, Mapping):
            violations.append("cutoff_manifest.json missing object key 'delta_tables'")
        else:
            extra_dt_keys = sorted(set(str(k) for k in delta_tables_meta.keys()) - set(REQUIRED_DELTA_CUTOFF_TABLES))
            if extra_dt_keys:
                violations.append(f"cutoff_manifest.json delta_tables unexpected extra keys: {extra_dt_keys}")
            for tbl_name in REQUIRED_DELTA_CUTOFF_TABLES:
                tmeta = delta_tables_meta.get(tbl_name)
                if not isinstance(tmeta, Mapping):
                    violations.append(f"cutoff_manifest.json delta_tables missing {tbl_name!r}")
                else:
                    rel_dir = str(tmeta.get("relative_dir", ""))
                    if not _is_valid_cutoff_relative_path(rel_dir, tbl_name, manifest.get("cutoff_slug"), cdir.name):
                        violations.append(f"Manifest delta_tables[{tbl_name!r}].relative_dir invalid: {rel_dir!r}")
                    tdir = cdir / tbl_name
                    if tdir.is_dir():
                        actual_logs = sorted(
                            p.relative_to(cdir).as_posix()
                            for p in (tdir / "_delta_log").iterdir()
                            if p.is_file()
                        ) if (tdir / "_delta_log").is_dir() else []
                        actual_pqs = sorted(
                            p.relative_to(cdir).as_posix()
                            for p in tdir.glob("*.parquet")
                            if p.is_file()
                        )
                        if tmeta.get("delta_log_files") != actual_logs:
                            violations.append(f"Manifest delta_tables[{tbl_name!r}].delta_log_files mismatch")
                        if tmeta.get("parquet_files") != actual_pqs:
                            violations.append(f"Manifest delta_tables[{tbl_name!r}].parquet_files mismatch")
                    if tbl_name in delta_rows_by_name:
                        if tmeta.get("row_count") != len(delta_rows_by_name[tbl_name]):
                            violations.append(f"Manifest delta_tables[{tbl_name!r}].row_count mismatch")
                        if tmeta.get("delta_version") != 0:
                            violations.append(f"Manifest delta_tables[{tbl_name!r}].delta_version != 0")

        for tbl_name, count_key in (
            ("tank_movements", "tank_movements_count"),
            ("assay_publications", "assay_publications_count"),
            ("kpi_facts", "kpi_facts_count"),
        ):
            if tbl_name in delta_rows_by_name and manifest.get(count_key) != len(delta_rows_by_name[tbl_name]):
                violations.append(f"Manifest {count_key} mismatch")

        if "assay_publications" in delta_rows_by_name:
            actual_pubs = [str(r.get("publication_id", "")) for r in delta_rows_by_name["assay_publications"]]
            if manifest.get("included_publication_ids") != actual_pubs:
                violations.append("Manifest included_publication_ids mismatch")
        if "kpi_facts" in delta_rows_by_name:
            actual_rels = [str(r.get("release_id", "")) for r in delta_rows_by_name["kpi_facts"]]
            if manifest.get("included_release_ids") != actual_rels:
                violations.append("Manifest included_release_ids mismatch")

    epm_path = cdir / "epm_kpi_fixture.json"
    if epm_path.is_file():
        epm_obj: dict[str, Any] | None = None
        try:
            raw_e = _strict_json_loads(epm_path.read_text(encoding="utf-8"))
            if not isinstance(raw_e, dict):
                violations.append("epm_kpi_fixture.json root must be a JSON object")
            else:
                epm_obj = raw_e
        except Exception as exc:
            violations.append(f"Corrupt epm_kpi_fixture.json: {exc}")

        if epm_obj is not None:
            if epm_obj.get("cutoff_slug") != cdir.name:
                violations.append(
                    f"epm_kpi_fixture.json cutoff_slug={epm_obj.get('cutoff_slug')!r} != {cdir.name!r}"
                )
            if epm_obj.get("as_of_utc") != as_of_utc:
                violations.append(f"epm_kpi_fixture.json as_of_utc={epm_obj.get('as_of_utc')!r} != {as_of_utc!r}")
            kpis = epm_obj.get("kpis")
            if not isinstance(kpis, list):
                violations.append("epm_kpi_fixture.json missing list key 'kpis'")
            else:
                if epm_obj.get("row_count") != len(kpis):
                    violations.append(f"epm_kpi_fixture.json row_count mismatch")
                all_dicts = True
                for idx, row in enumerate(kpis):
                    if not isinstance(row, Mapping):
                        violations.append(f"epm_kpi_fixture.json[{idx}] must be an object")
                        all_dicts = False
                        continue
                    rows_checked += 1
                    _, errs = _validate_and_check_cutoff(row, cutoff_dt, f"epm_kpi_fixture.json[{idx}]")
                    violations.extend(errs)
                if all_dicts and "kpi_facts" in delta_rows_by_name:
                    dt_rows = delta_rows_by_name["kpi_facts"]
                    if len(dt_rows) != len(kpis):
                        violations.append(f"Delta/JSON KPI row count parity mismatch: {len(dt_rows)} vs {len(kpis)}")
                    else:
                        for idx, (dr, jr) in enumerate(zip(dt_rows, kpis)):
                            if set(dr.keys()) != set(jr.keys()):
                                violations.append(f"Delta/JSON KPI key-set parity mismatch at row {idx}")
                                continue
                            for k in dr:
                                dv, jv = dr[k], jr[k]
                                if isinstance(dv, (int, float)) and not isinstance(dv, bool):
                                    if (
                                        isinstance(jv, bool)
                                        or not isinstance(jv, (int, float))
                                        or not math.isfinite(float(dv))
                                        or not math.isfinite(float(jv))
                                        or abs(float(dv) - float(jv)) > 1e-12
                                    ):
                                        violations.append(f"Delta/JSON KPI numeric parity mismatch at row {idx}.{k}")
                                elif dv != jv:
                                    violations.append(f"Delta/JSON KPI field parity mismatch at row {idx}.{k}")

    return {
        "passed": len(violations) == 0,
        "as_of_utc": as_of_utc,
        "rows_checked": rows_checked,
        "delta_tables_verified": delta_tables_verified,
        "violations": violations,
    }


def benchmark_43k_row_leak_detector(
    *,
    n_rows: int = 43200,
    seed: int = 20261129,
) -> dict[str, Any]:
    """Calibrate Condition 11 leak detector runtime, false-positive rate, and recall at 43,000+ row scale (ADR-0074 D-05)."""
    rng = np.random.default_rng(seed)
    t = np.arange(n_rows, dtype=float)

    # Realistic 8-tag refinery historian Parquet payload (43,200 rows = 30 days @ 1 min)
    def _ar1(base: float, amp: float, phi: float, sigma: float) -> np.ndarray:
        eps = rng.normal(0.0, sigma, size=n_rows)
        out = np.empty(n_rows, dtype=float)
        cur = 0.0
        for i in range(n_rows):
            cur = phi * cur + eps[i]
            out[i] = base + amp * math.sin(2.0 * math.pi * i / 1440.0) + cur
        return out

    clean_cols: dict[str, Any] = {
        "row_idx": list(range(n_rows)),
        "tag_status": ["GOOD"] * n_rows,
        "fi_4001_pv": _ar1(38.5, 0.8, 0.985, 0.09),
        "ti_4002_pv": _ar1(526.0, 1.4, 0.990, 0.12),
        "ti_4003_pv": _ar1(696.0, 2.0, 0.992, 0.18),
        "ai_4006_pv": _ar1(2.2, 0.15, 0.970, 0.03),
        "pi_4001_pv": _ar1(1.85, 0.04, 0.980, 0.008),
        "cto_4001_pv": _ar1(6.1, 0.25, 0.985, 0.04),
    }

    def _to_pq(cols_dict: Mapping[str, Any]) -> bytes:
        buf = io.BytesIO()
        pq.write_table(pa.table({k: (v.tolist() if isinstance(v, np.ndarray) else v) for k, v in cols_dict.items()}), buf)
        return buf.getvalue()

    clean_pq = _to_pq(clean_cols)

    # Independent hidden truth series (60-step & 200-step) + realism prior vector + 256-bit salted record
    hidden_60 = 515.0 + 4.2 * np.sin(0.31 * np.arange(60)) + rng.normal(0.0, 0.65, size=60)
    hidden_200 = 680.0 + 6.0 * np.cos(0.17 * np.arange(200)) + rng.normal(0.0, 0.95, size=200)
    hidden_prior_vec = [0.9978, 0.0051, 0.0092, 0.2417, 0.9311]
    salted_ctx = generate_salted_hidden_eval_context(
        run_id="CALIBRATION-43K",
        base_label="ppc-43k-calibration-v2",
        salt_bytes=hashlib.sha256(f"calibration-43k-{seed}".encode("utf-8")).digest(),
    )
    sec_rec = salted_ctx["hidden_secret_record"]

    hidden_series = {
        "hidden_true_t_rxr_60": hidden_60.tolist(),
        "hidden_true_t_reg_200": hidden_200.tolist(),
    }
    hidden_priors = {"wm2_realism_prior_vector": hidden_prior_vec}

    # 1. Clean 43,200-row false-positive calibration
    t0 = time.perf_counter()
    clean_rep = detect_value_and_series_leaks(
        {"observable/historian_43k.parquet": clean_pq},
        hidden_series=hidden_series,
        hidden_prior_fingerprints=hidden_priors,
        hidden_secret_record=sec_rec,
    )
    clean_elapsed_s = time.perf_counter() - t0

    # 2. Five planted-leak recall cases inside 43,200-row Parquet tables
    recall_cases: list[dict[str, Any]] = []

    # Case A: exact embedded 60-row slice at row 21,500
    cols_a = {k: (v.copy() if isinstance(v, np.ndarray) else list(v)) for k, v in clean_cols.items()}
    cols_a["ti_4002_pv"][21500:21560] = hidden_60
    t_a = time.perf_counter()
    rep_a = detect_value_and_series_leaks(
        {"observable/leak_exact_43k.parquet": _to_pq(cols_a)},
        hidden_series=hidden_series,
        hidden_prior_fingerprints=hidden_priors,
        hidden_secret_record=sec_rec,
    )
    recall_cases.append({
        "case": "exact_embedded_slice_row_21500",
        "detected": not rep_a["passed"],
        "finding_kinds": sorted({f["kind"] for f in rep_a["findings"]}),
        "elapsed_seconds": round(time.perf_counter() - t_a, 4),
    })

    # Case B: affine-rescaled 200-row slice at row 30,000
    cols_b = {k: (v.copy() if isinstance(v, np.ndarray) else list(v)) for k, v in clean_cols.items()}
    cols_b["ti_4003_pv"][30000:30200] = 1.8 * hidden_200 + 32.0
    t_b = time.perf_counter()
    rep_b = detect_value_and_series_leaks(
        {"observable/leak_affine_43k.parquet": _to_pq(cols_b)},
        hidden_series=hidden_series,
        hidden_prior_fingerprints=hidden_priors,
        hidden_secret_record=sec_rec,
    )
    recall_cases.append({
        "case": "affine_rescaled_slice_row_30000",
        "detected": not rep_b["passed"],
        "finding_kinds": sorted({f["kind"] for f in rep_b["findings"]}),
        "elapsed_seconds": round(time.perf_counter() - t_b, 4),
    })

    # Case C: affine-rescaled 60-row slice with a +500 outlier spike at row 12,000
    cols_c = {k: (v.copy() if isinstance(v, np.ndarray) else list(v)) for k, v in clean_cols.items()}
    leaked_c = 2.5 * hidden_60 - 110.0
    leaked_c[17] += 500.0
    cols_c["fi_4001_pv"][12000:12060] = leaked_c
    t_c = time.perf_counter()
    rep_c = detect_value_and_series_leaks(
        {"observable/leak_affine_outlier_43k.parquet": _to_pq(cols_c)},
        hidden_series=hidden_series,
        hidden_prior_fingerprints=hidden_priors,
        hidden_secret_record=sec_rec,
    )
    recall_cases.append({
        "case": "affine_rescaled_with_outlier_row_12000",
        "detected": not rep_c["passed"],
        "finding_kinds": sorted({f["kind"] for f in rep_c["findings"]}),
        "elapsed_seconds": round(time.perf_counter() - t_c, 4),
    })

    # Case D: hidden secret token in string column at row 40,000
    cols_d = {k: (v.copy() if isinstance(v, np.ndarray) else list(v)) for k, v in clean_cols.items()}
    cols_d["tag_status"][40000] = str(sec_rec["secret_scoring_key_token"])
    t_d = time.perf_counter()
    rep_d = detect_value_and_series_leaks(
        {"observable/leak_secret_token_43k.parquet": _to_pq(cols_d)},
        hidden_series=hidden_series,
        hidden_prior_fingerprints=hidden_priors,
        hidden_secret_record=sec_rec,
    )
    recall_cases.append({
        "case": "secret_scoring_token_row_40000",
        "detected": not rep_d["passed"],
        "finding_kinds": sorted({f["kind"] for f in rep_d["findings"]}),
        "elapsed_seconds": round(time.perf_counter() - t_d, 4),
    })

    # Case E: hidden realism prior vector scattered across 5 numeric columns
    cols_e = {k: (v.copy() if isinstance(v, np.ndarray) else list(v)) for k, v in clean_cols.items()}
    for col_name, pv in zip(("fi_4001_pv", "ti_4002_pv", "ti_4003_pv", "ai_4006_pv", "pi_4001_pv"), hidden_prior_vec):
        cols_e[col_name][5000] = pv
    t_e = time.perf_counter()
    rep_e = detect_value_and_series_leaks(
        {"observable/leak_prior_multiset_43k.parquet": _to_pq(cols_e)},
        hidden_series=hidden_series,
        hidden_prior_fingerprints=hidden_priors,
        hidden_secret_record=sec_rec,
    )
    recall_cases.append({
        "case": "hidden_prior_fingerprint_row_5000",
        "detected": not rep_e["passed"],
        "finding_kinds": sorted({f["kind"] for f in rep_e["findings"]}),
        "elapsed_seconds": round(time.perf_counter() - t_e, 4),
    })

    detected_count = sum(1 for c in recall_cases if c["detected"])
    return {
        "n_rows": n_rows,
        "numeric_columns": 7,
        "clean_parquet_bytes": len(clean_pq),
        "clean_elapsed_seconds": round(clean_elapsed_s, 4),
        "clean_finding_count": clean_rep["finding_count"],
        "false_positive_rate": 0.0 if clean_rep["passed"] else 1.0,
        "recall_cases_total": len(recall_cases),
        "recall_cases_detected": detected_count,
        "injected_leak_recall": round(detected_count / len(recall_cases), 4),
        "recall_cases": recall_cases,
        "passed": clean_rep["passed"] and detected_count == len(recall_cases),
    }


def validate_upstream_v1_contracts(**kwargs: Any) -> dict[str, Any]:
    """Run WP-7A machine-readable v1.0.0 schema validation for EDI, ECE, and ICE (EPM provisional)."""
    from evaluations.wp7a_upstream_v1_contracts import validate_upstream_v1_contracts as _validate

    return _validate(**kwargs)


def write_wp7a_upstream_v1_contract_evidence(**kwargs: Any) -> dict[str, Any]:
    """Write digest-verified WP-7A v1.0.0 upstream contract validation evidence."""
    from evaluations.wp7a_upstream_v1_contracts import (
        write_wp7a_upstream_v1_contract_evidence as _write,
    )

    return _write(**kwargs)
