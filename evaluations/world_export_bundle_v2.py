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
  3. Documented limits (outside this PR's scope): affine-rescaled decimated or non-contiguous subsets
     (at any column size), permuted copies rounded coarser than `1e-6` relative (or >1e-4 z-score),
     non-linear monotonic transforms (e.g. `log`/`exp`), rounded (>1e-12) non-contiguous copies inside
     >4x columns, multi-label offsets (>1), non-comma CSV delimiters, and large-scale runtime/false-positive
     calibration on 43k+ live R2 rows (must be measured before live R2 re-certification).
  4. Order- and contiguity-independent hidden realism-prior multiset matching.
  5. Full 256-bit CSPRNG-salted hidden evaluation context (`secrets.token_bytes(32)` default) with
     `verify_salted_hidden_eval_commitment()` and automatic secret-record token scanning.
- Condition 12:
  Per-cutoff (`as_of_utc`) observable Parquet + EPM KPI fixture exporter and fail-closed verifier
  matching SCENARIO-001 §3 (`tank_movements.parquet`, `assay_publications.parquet`, `kpi_facts.parquet`,
  `epm_kpi_fixture.json` with registered `"kpis"` key, `cutoff_manifest.json` with relative paths only),
  rejecting missing files, subdirectories, unexpected entries, missing timestamps, post-cutoff rows,
  digest mismatches, and Parquet-vs-JSON value mismatches.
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
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from evaluations.v2_boundary_audit import scan_observable_bytes_v2, v2_forbidden_observable_markers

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
    """Parse an ISO-8601 UTC timestamp strictly into a timezone-aware UTC datetime."""
    if not isinstance(ts, str) or not ts.strip():
        raise ValueError(f"Expected non-empty ISO-8601 UTC string, got {ts!r}")
    norm = ts.strip()
    if norm.endswith("Z"):
        norm = norm[:-1] + "+00:00"
    dt = datetime.fromisoformat(norm)
    if dt.tzinfo is None:
        raise ValueError(f"Timestamp must include explicit timezone/UTC offset: {ts!r}")
    return dt.astimezone(timezone.utc)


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
    all_nums: list[float] = []
    table = pq.read_table(io.BytesIO(buf))
    col_pylists: list[list[Any]] = []
    for name in table.column_names:
        pyvals = table.column(name).to_pylist()
        col_pylists.append(pyvals)
        # If column holds list/tuple rows (e.g. list<double> pairs [[i, h_i], ...]), pass whole column so 2D transpose runs
        if any(isinstance(v, (list, tuple)) for v in pyvals):
            nested_buckets: dict[str, list[float]] = {}
            _collect_nested_struct_fields(pyvals, f"{rel_path}::{name}", nested_buckets, all_nums)
            for nk, nv in nested_buckets.items():
                if any(math.isfinite(x) for x in nv):
                    series[nk] = np.asarray(nv, dtype=float)
            continue

        parsed: list[float] = []
        any_finite = False
        nested_buckets = {}
        for v in pyvals:
            f = _try_parse_float(v)
            if f is not None:
                parsed.append(f)
                all_nums.append(f)
                any_finite = True
            elif v is None:
                parsed.append(float("nan"))
            elif isinstance(v, Mapping):
                parsed.append(float("nan"))
                _collect_nested_struct_fields(v, f"{rel_path}::{name}", nested_buckets, all_nums)
            else:
                parsed.append(float("nan"))
        if any_finite:
            series[f"{rel_path}::{name}"] = np.asarray(parsed, dtype=float)
        for nk, nv in nested_buckets.items():
            if any(math.isfinite(x) for x in nv):
                series[nk] = np.asarray(nv, dtype=float)

    # Emit row-major series for wide Parquet tables (>= 8 numeric columns; skip non-numeric text cells!)
    if len(col_pylists) >= 8 and table.num_rows > 0:
        for r_idx in range(table.num_rows):
            row_vals: list[float] = []
            fin_cnt = 0
            for col in col_pylists:
                cell = col[r_idx]
                f = _try_parse_float(cell)
                if f is not None:
                    row_vals.append(f)
                    fin_cnt += 1
                elif cell is None or (isinstance(cell, str) and not cell.strip()):
                    row_vals.append(float("nan"))
            if fin_cnt >= 8:
                series[f"{rel_path}::row[{r_idx}]"] = np.asarray(row_vals, dtype=float)

    return series, np.asarray(all_nums, dtype=float)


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
    for i in range(n - m + 1):
        window = obs_vec[i : i + m]
        if not np.all(np.isfinite(window)):
            continue
        if float(np.max(np.abs(window - pattern) / denom)) <= rel_tol:
            return True
    return False


def _sorted_overlap_count(a: np.ndarray, b: np.ndarray, rel_tol: float) -> int:
    """O(n log n) two-pointer multiset overlap count between two finite 1D arrays within rel_tol."""
    sa = np.sort(a[np.isfinite(a)])
    sb = np.sort(b[np.isfinite(b)])
    i = 0
    j = 0
    na = len(sa)
    nb = len(sb)
    matched = 0
    while i < na and j < nb:
        va = float(sa[i])
        vb = float(sb[j])
        tol = rel_tol * max(1.0, abs(vb))
        if abs(va - vb) <= tol:
            matched += 1
            i += 1
            j += 1
        elif va < vb - tol:
            i += 1
        else:
            j += 1
    return matched


def _multiset_containment_match(all_file_nums: np.ndarray, pattern: np.ndarray, rel_tol: float) -> bool:
    """Order- and contiguity-independent multiset containment check for hidden realism-prior vectors."""
    if len(pattern) < 4 or len(all_file_nums) < len(pattern) or float(np.std(pattern)) <= 1e-12:
        return False
    return _sorted_overlap_count(all_file_nums, pattern, rel_tol) == len(pattern)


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
        marker_hits = list(scan_observable_bytes_v2(buf, markers=all_markers))
        if rel_path.lower().endswith(".parquet") or buf.startswith(b"PAR1"):
            try:
                tbl = pq.read_table(io.BytesIO(buf))
                for col_name in tbl.column_names:
                    col = tbl.column(col_name)
                    if pa.types.is_string(col.type) or pa.types.is_large_string(col.type) or pa.types.is_binary(col.type):
                        for cell in col.to_pylist():
                            if cell is not None:
                                raw_cell = cell if isinstance(cell, bytes) else str(cell).encode("utf-8")
                                marker_hits.extend(scan_observable_bytes_v2(raw_cell, markers=all_markers))
            except Exception as exc:
                marker_hits.append(f"PARQUET_CELL_SCAN_ERROR_UNSCANNED: {exc}")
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
            file_all_nums[rel_path] = all_nums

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
                        m = len(h_arr)
                        for start in range(len(obs_arr) - m + 1):
                            obs_win = obs_arr[start : start + m]
                            abs_r = _aligned_affine_match(obs_win, h_arr, affine_corr_threshold)
                            if abs_r is not None:
                                findings.append({
                                    "kind": "SUPERSET_AFFINE_SERIES_LEAK",
                                    "observable_series": obs_key,
                                    "hidden_series": h_name,
                                    "window_start": start,
                                    "abs_pearson_r": round(abs_r, 8),
                                })
                                matched_obs = True
                                break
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
                overlap = _sorted_overlap_count(all_nums, h_arr, eff_tol)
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
                if _multiset_containment_match(all_nums, fp_arr, prior_subseq_rel_tol):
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
            for fname in ("tank_movements.parquet", "assay_publications.parquet", "kpi_facts.parquet", "epm_kpi_fixture.json"):
                fpath = cdir / fname
                entry = artifacts_map.get(fname)
                if not isinstance(entry, Mapping):
                    violations.append(f"cutoff_manifest.json missing artifact digest for {fname}")
                else:
                    rel_p = str(entry.get("relative_path", ""))
                    if not rel_p or rel_p.startswith("/") or ".." in Path(rel_p).parts:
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
