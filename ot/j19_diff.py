"""Standalone J19 Historian, Alarm, and Series-Difference Verification Helpers.

Observable-only stdlib module (no external dependencies, no hidden realism imports).
Provides an independent piecewise-linear + quality-boundary audit reference using
`bisect`, a difference classifier separating physical changes from historian
compression / missing quality transitions / reordering, and trip-window-aware
ISA-18.2 E3 flood evaluation.
"""
from __future__ import annotations

import bisect
import math
from typing import Any, Mapping, Sequence


def _unpack_sample(sample: Any) -> tuple[float, float, str]:
    if isinstance(sample, tuple) and len(sample) == 3:
        return float(sample[0]), float(sample[1]), str(sample[2])
    return float(sample.t_seconds), float(sample.value), str(sample.quality_code)


def _values_close(a: float, b: float, abs_tol: float, rel_tol: float) -> bool:
    if not (math.isfinite(a) and math.isfinite(b)):
        return False
    return abs(a - b) <= max(abs_tol, rel_tol * max(abs(a), abs(b)))


def _independent_eval_at(
    arch_ts: Sequence[float],
    arch_vals: Sequence[float],
    arch_qs: Sequence[str],
    tq: float,
) -> float:
    """Evaluate a sorted, non-empty archive at timestamp `tq` using `bisect_right`."""
    idx = bisect.bisect_right(arch_ts, tq) - 1
    if idx < 0:
        return arch_vals[0]
    if idx + 1 >= len(arch_ts) or tq <= arch_ts[idx]:
        return arch_vals[idx]
    if arch_qs[idx + 1] != arch_qs[idx]:
        return arch_vals[idx]
    dt = arch_ts[idx + 1] - arch_ts[idx]
    if dt <= 0.0:
        return arch_vals[idx]
    frac = (tq - arch_ts[idx]) / dt
    return arch_vals[idx] + frac * (arch_vals[idx + 1] - arch_vals[idx])


def _validate_strictly_increasing(
    pts: Sequence[tuple[float, float, str]], label: str
) -> None:
    if not pts:
        return
    t0 = pts[0][0]
    if not math.isfinite(t0):
        raise ValueError(f"Non-finite timestamp in {label} at index 0: {t0!r}")
    for i in range(1, len(pts)):
        ti = pts[i][0]
        if not math.isfinite(ti):
            raise ValueError(f"Non-finite timestamp in {label} at index {i}: {ti!r}")
        if ti <= pts[i - 1][0]:
            raise ValueError(
                f"Non-strictly-increasing timestamps in {label} at index {i}: "
                f"{ti} <= {pts[i - 1][0]}"
            )


def classify_series_differences(
    reference: Sequence[Any],
    observed: Sequence[Any],
    *,
    abs_tol: float = 1e-12,
    rel_tol: float = 1e-12,
    comp_dev_eu: float | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Classify differences between a reference and observed timestamped series.

    Returns separate buckets for:
    - `missing_samples`
    - `missing_quality_transitions`
    - `reordered_samples`
    - `compressed_samples`
    - `physical_changes`
    """
    if abs_tol < 0.0 or not math.isfinite(abs_tol):
        raise ValueError(f"abs_tol must be finite and >= 0, got {abs_tol!r}")
    if rel_tol < 0.0 or not math.isfinite(rel_tol):
        raise ValueError(f"rel_tol must be finite and >= 0, got {rel_tol!r}")
    if comp_dev_eu is not None and (comp_dev_eu < 0.0 or not math.isfinite(comp_dev_eu)):
        raise ValueError(f"comp_dev_eu must be finite and >= 0, got {comp_dev_eu!r}")

    ref_pts = [_unpack_sample(s) for s in reference]
    obs_pts = [_unpack_sample(s) for s in observed]

    missing_samples: list[dict[str, Any]] = []
    missing_quality_transitions: list[dict[str, Any]] = []
    reordered_samples: list[dict[str, Any]] = []
    compressed_samples: list[dict[str, Any]] = []
    physical_changes: list[dict[str, Any]] = []

    for series_name, pts in (("reference", ref_pts), ("observed", obs_pts)):
        prev_t: float | None = None
        seen_t: set[float] = set()
        for idx, (t, _v, _q) in enumerate(pts):
            if not math.isfinite(t):
                reordered_samples.append(
                    {"series": series_name, "index": idx, "t_seconds": t, "reason": "non_finite"}
                )
                continue
            if prev_t is not None and t < prev_t:
                reordered_samples.append(
                    {
                        "series": series_name,
                        "index": idx,
                        "t_seconds": t,
                        "prev_t_seconds": prev_t,
                        "reason": "decreasing_timestamp",
                    }
                )
            if t in seen_t:
                reordered_samples.append(
                    {
                        "series": series_name,
                        "index": idx,
                        "t_seconds": t,
                        "prev_t_seconds": prev_t,
                        "reason": "duplicate_timestamp",
                    }
                )
            seen_t.add(t)
            prev_t = t

    ref_sorted = sorted((p for p in ref_pts if math.isfinite(p[0])), key=lambda p: p[0])
    obs_sorted = sorted((p for p in obs_pts if math.isfinite(p[0])), key=lambda p: p[0])

    ref_entries: dict[float, list[tuple[float, str]]] = {}
    for t, v, q in ref_sorted:
        ref_entries.setdefault(t, []).append((v, q))
    obs_entries: dict[float, list[tuple[float, str]]] = {}
    for t, v, q in obs_sorted:
        obs_entries.setdefault(t, []).append((v, q))

    # Build deduplicated timestamp grids keeping the first occurrence for bracket evaluation.
    ref_unique: list[tuple[float, float, str]] = [
        (t, entries[0][0], entries[0][1]) for t, entries in ref_entries.items()
    ]
    obs_unique: list[tuple[float, float, str]] = [
        (t, entries[0][0], entries[0][1]) for t, entries in obs_entries.items()
    ]

    obs_ts = [t for t, _v, _q in obs_unique]
    obs_vals = [v for _t, v, _q in obs_unique]
    obs_qs = [q for _t, _v, q in obs_unique]

    # Identify every quality transition timestamp in the reference series.
    ref_transition_ts: set[float] = set()
    for i in range(1, len(ref_unique)):
        if ref_unique[i][2] != ref_unique[i - 1][2]:
            ref_transition_ts.add(ref_unique[i][0])

    interp_abs_tol = abs_tol if comp_dev_eu is None else comp_dev_eu + abs_tol

    for i, (t, ref_v, ref_q) in enumerate(ref_unique):
        if t in obs_entries:
            for obs_v, obs_q in obs_entries[t]:
                if obs_q != ref_q:
                    missing_quality_transitions.append(
                        {
                            "t_seconds": t,
                            "expected_quality": ref_q,
                            "observed_quality": obs_q,
                            "reason": "quality_mismatch",
                        }
                    )
                if not _values_close(ref_v, obs_v, abs_tol, rel_tol):
                    physical_changes.append(
                        {
                            "t_seconds": t,
                            "reference_value": ref_v,
                            "observed_value": obs_v,
                            "delta": obs_v - ref_v if (math.isfinite(obs_v) and math.isfinite(ref_v)) else None,
                        }
                    )
            continue

        # Timestamp is missing from observed.
        if t in ref_transition_ts:
            missing_quality_transitions.append(
                {
                    "t_seconds": t,
                    "expected_quality": ref_q,
                    "observed_quality": None,
                    "reason": "dropped_quality_transition",
                }
            )
            continue

        is_interior = 0 < i < (len(ref_unique) - 1)
        if is_interior and obs_ts:
            pos = bisect.bisect_right(obs_ts, t) - 1
            has_same_quality_bracket = (
                0 <= pos
                and pos + 1 < len(obs_ts)
                and obs_qs[pos] == ref_q
                and obs_qs[pos + 1] == ref_q
            )
            if has_same_quality_bracket:
                interp_v = _independent_eval_at(obs_ts, obs_vals, obs_qs, t)
                if _values_close(ref_v, interp_v, interp_abs_tol, rel_tol):
                    compressed_samples.append(
                        {
                            "t_seconds": t,
                            "reference_value": ref_v,
                            "interpolated_value": interp_v,
                            "abs_error": abs(interp_v - ref_v),
                        }
                    )
                    continue

        missing_samples.append(
            {
                "t_seconds": t,
                "reference_value": ref_v,
                "quality_code": ref_q,
            }
        )

    for t, obs_v, obs_q in obs_sorted:
        if t not in ref_entries:
            physical_changes.append(
                {
                    "t_seconds": t,
                    "reference_value": None,
                    "observed_value": obs_v,
                    "quality_code": obs_q,
                    "reason": "unexpected_observed_sample",
                }
            )

    return {
        "missing_samples": missing_samples,
        "missing_quality_transitions": missing_quality_transitions,
        "reordered_samples": reordered_samples,
        "compressed_samples": compressed_samples,
        "physical_changes": physical_changes,
    }


def independent_reconstruct_and_audit(
    raw: Sequence[Any],
    archived: Sequence[Any],
    query_timestamps: Sequence[float],
    *,
    comp_dev_eu: float,
    comp_max_seconds: float,
    tol_eps: float = 1e-9,
) -> dict[str, Any]:
    """Standalone `bisect`-based piecewise-linear reconstruction and SDT audit.

    Does NOT call into `ot.sdt_historian.reconstruct_linear` or `verify_sdt_bounds`.
    Checks monotonic queries, CompDev, CompMax, first/last timestamp coverage,
    and exact preservation of every raw quality transition.
    """
    if comp_dev_eu < 0.0 or not math.isfinite(comp_dev_eu):
        raise ValueError(f"comp_dev_eu must be finite and >= 0, got {comp_dev_eu!r}")
    if comp_max_seconds <= 0.0 or not math.isfinite(comp_max_seconds):
        raise ValueError(f"comp_max_seconds must be finite and > 0, got {comp_max_seconds!r}")
    if tol_eps < 0.0 or not math.isfinite(tol_eps):
        raise ValueError(f"tol_eps must be finite and >= 0, got {tol_eps!r}")

    arch_pts = [_unpack_sample(s) for s in archived]
    if not arch_pts:
        raise ValueError("Cannot reconstruct from an empty archive")
    _validate_strictly_increasing(arch_pts, "archived")

    raw_pts = [_unpack_sample(s) for s in raw]
    _validate_strictly_increasing(raw_pts, "raw")

    q_ts: list[float] = []
    prev_q: float | None = None
    for idx, tq in enumerate(query_timestamps):
        t_val = float(tq)
        if not math.isfinite(t_val):
            raise ValueError(f"Non-finite query timestamp at index {idx}: {tq!r}")
        if prev_q is not None and t_val < prev_q:
            raise ValueError(f"Decreasing query timestamp at index {idx}: {t_val} < {prev_q}")
        prev_q = t_val
        q_ts.append(t_val)

    arch_ts = [t for t, _v, _q in arch_pts]
    arch_vals = [v for _t, v, _q in arch_pts]
    arch_qs = [q for _t, _v, q in arch_pts]
    arch_map = {t: q for t, _v, q in arch_pts}

    reconstructed = [_independent_eval_at(arch_ts, arch_vals, arch_qs, tq) for tq in q_ts]

    if not raw_pts:
        return {
            "reconstructed": reconstructed,
            "passed": True,
            "first_timestamp_covered": True,
            "last_timestamp_covered": True,
            "max_abs_error_eu": 0.0,
            "comp_dev_eu": float(comp_dev_eu),
            "comp_dev_ok": True,
            "max_archive_gap_seconds": 0.0,
            "comp_max_seconds": float(comp_max_seconds),
            "comp_max_ok": True,
            "quality_transition_count": 0,
            "missing_quality_transitions": [],
            "quality_transitions_ok": True,
            "raw_count": 0,
            "archived_count": len(arch_pts),
        }

    first_covered = arch_ts[0] <= raw_pts[0][0]
    last_covered = arch_ts[-1] >= raw_pts[-1][0]

    max_err = 0.0
    for t, raw_v, _raw_q in raw_pts:
        recon_v = _independent_eval_at(arch_ts, arch_vals, arch_qs, t)
        err = abs(recon_v - raw_v)
        if err > max_err or not math.isfinite(err):
            max_err = err

    gaps = [arch_ts[i + 1] - arch_ts[i] for i in range(len(arch_ts) - 1)]
    max_gap = max(gaps) if gaps else 0.0

    missing_transitions: list[dict[str, Any]] = []
    flagged_quality_ts: set[float] = set()
    transition_count = 0
    for i in range(1, len(raw_pts)):
        prev_t, _prev_v, prev_q_code = raw_pts[i - 1]
        cur_t, _cur_v, cur_q_code = raw_pts[i]
        if cur_q_code != prev_q_code:
            transition_count += 1
            if cur_t not in arch_map:
                flagged_quality_ts.add(cur_t)
                missing_transitions.append(
                    {
                        "t_seconds": cur_t,
                        "from_quality": prev_q_code,
                        "to_quality": cur_q_code,
                        "reason": "missing_transition_timestamp",
                    }
                )
            elif arch_map[cur_t] != cur_q_code:
                flagged_quality_ts.add(cur_t)
                missing_transitions.append(
                    {
                        "t_seconds": cur_t,
                        "from_quality": prev_q_code,
                        "to_quality": cur_q_code,
                        "observed_quality": arch_map[cur_t],
                        "reason": "quality_code_mismatch",
                    }
                )
            else:
                # Ensure the immediately preceding archived sample preserves the old quality code.
                pos = bisect.bisect_left(arch_ts, cur_t)
                if pos == 0 or arch_qs[pos - 1] != prev_q_code:
                    flagged_quality_ts.add(cur_t)
                    missing_transitions.append(
                        {
                            "t_seconds": cur_t,
                            "prev_raw_t_seconds": prev_t,
                            "from_quality": prev_q_code,
                            "observed_prev_quality": arch_qs[pos - 1] if pos > 0 else None,
                            "reason": "pre_transition_quality_mismatch",
                        }
                    )

    # Check step-hold quality parity at every raw sample timestamp (catches all-BAD archived as GOOD
    # and flipped non-transition / tail quality codes).
    for t, _raw_v, raw_q in raw_pts:
        if t in flagged_quality_ts:
            continue
        pos = bisect.bisect_right(arch_ts, t) - 1
        obs_q = arch_qs[pos] if pos >= 0 else None
        if obs_q != raw_q:
            flagged_quality_ts.add(t)
            missing_transitions.append(
                {
                    "t_seconds": t,
                    "expected_quality": raw_q,
                    "observed_quality": obs_q,
                    "reason": "sample_quality_mismatch",
                }
            )

    # Check archived samples inside the raw span for spurious quality codes not matching raw hold.
    raw_ts = [t for t, _v, _q in raw_pts]
    raw_qs = [q for _t, _v, q in raw_pts]
    for at, _av, aq in arch_pts:
        if at in flagged_quality_ts:
            continue
        if raw_ts[0] <= at <= raw_ts[-1]:
            rpos = bisect.bisect_right(raw_ts, at) - 1
            if rpos >= 0 and aq != raw_qs[rpos]:
                flagged_quality_ts.add(at)
                missing_transitions.append(
                    {
                        "t_seconds": at,
                        "expected_quality": raw_qs[rpos],
                        "observed_quality": aq,
                        "reason": "spurious_archive_quality",
                    }
                )

    comp_dev_ok = math.isfinite(max_err) and (max_err <= comp_dev_eu + tol_eps)
    comp_max_ok = math.isfinite(max_gap) and (max_gap <= comp_max_seconds + tol_eps)
    transitions_ok = len(missing_transitions) == 0

    return {
        "reconstructed": reconstructed,
        "passed": first_covered and last_covered and comp_dev_ok and comp_max_ok and transitions_ok,
        "first_timestamp_covered": first_covered,
        "last_timestamp_covered": last_covered,
        "max_abs_error_eu": max_err,
        "comp_dev_eu": float(comp_dev_eu),
        "comp_dev_ok": comp_dev_ok,
        "max_archive_gap_seconds": max_gap,
        "comp_max_seconds": float(comp_max_seconds),
        "comp_max_ok": comp_max_ok,
        "quality_transition_count": transition_count,
        "missing_quality_transitions": missing_transitions,
        "quality_transitions_ok": transitions_ok,
        "raw_count": len(raw_pts),
        "archived_count": len(arch_pts),
    }


def _merge_windows(windows: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
    valid: list[tuple[float, float]] = []
    for start, end in windows:
        s, e = float(start), float(end)
        if not (math.isfinite(s) and math.isfinite(e)):
            raise ValueError(f"Non-finite trip window: ({start!r}, {end!r})")
        if e < s:
            raise ValueError(f"Invalid trip window with end < start: ({s}, {e})")
        valid.append((s, e))
    if not valid:
        return []
    valid.sort()
    merged: list[tuple[float, float]] = [valid[0]]
    for s, e in valid[1:]:
        prev_s, prev_e = merged[-1]
        if s <= prev_e:
            merged[-1] = (prev_s, max(prev_e, e))
        else:
            merged.append((s, e))
    return merged


def _in_windows(ts: float, merged_windows: Sequence[tuple[float, float]]) -> bool:
    for s, e in merged_windows:
        if s <= ts <= e:
            return True
    return False


def _bin_fully_covered(
    bin_start: float, bin_end: float, merged_windows: Sequence[tuple[float, float]]
) -> bool:
    for s, e in merged_windows:
        if s <= bin_start and e >= bin_end:
            return True
    return False


def _event_field(ev: Any, name: str) -> Any:
    if isinstance(ev, Mapping):
        return ev.get(name)
    return getattr(ev, name, None)


def evaluate_e3_outside_trip_windows(
    events: Sequence[Any],
    trip_windows: Sequence[tuple[float, float]],
    *,
    start_s: float,
    end_s: float,
    consoles: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Compute ISA-18.2 E3 10-minute flood share excluding declared `[t_start, t_end]` trip windows."""
    if not (math.isfinite(start_s) and math.isfinite(end_s)) or end_s <= start_s:
        raise ValueError(f"Invalid evaluation horizon: [{start_s!r}, {end_s!r}]")
    merged = _merge_windows(trip_windows)

    if consoles is not None:
        validated_consoles: set[str] = set()
        for c in consoles:
            if not isinstance(c, str) or not c.strip():
                raise ValueError(f"Invalid console entry in consoles: {c!r}")
            validated_consoles.add(c)
        explicit_consoles: list[str] | None = sorted(validated_consoles)
    else:
        explicit_consoles = None
    explicit_console_set = set(explicit_consoles) if explicit_consoles is not None else None

    in_horizon_activations: list[tuple[float, str]] = []
    for ev in events:
        if _event_field(ev, "event_type") != "ACTIVATED":
            continue
        raw_ts = _event_field(ev, "timestamp_s")
        if raw_ts is None:
            raise ValueError(f"Missing timestamp_s on ACTIVATED event: {ev!r}")
        ts = float(raw_ts)
        if not math.isfinite(ts):
            raise ValueError(f"Non-finite timestamp_s on ACTIVATED event: {raw_ts!r}")
        if start_s <= ts <= end_s:
            cid = _event_field(ev, "console_id")
            if not isinstance(cid, str) or not cid.strip():
                raise ValueError(f"Missing or invalid console_id on ACTIVATED event: {ev!r}")
            if explicit_console_set is not None and cid not in explicit_console_set:
                raise ValueError(
                    f"Unlisted console_id {cid!r} not in declared consoles {explicit_consoles!r}"
                )
            in_horizon_activations.append((ts, cid))

    outside_activations: list[tuple[float, str]] = []
    excluded_count = 0
    for ts, cid in in_horizon_activations:
        if _in_windows(ts, merged):
            excluded_count += 1
        else:
            outside_activations.append((ts, cid))

    console_list = (
        explicit_consoles
        if explicit_consoles is not None
        else sorted({cid for _ts, cid in in_horizon_activations})
    )
    num_consoles = max(1, len(console_list))

    duration_s = float(end_s) - float(start_s)
    if not math.isfinite(duration_s):
        raise ValueError(f"Non-finite evaluation horizon duration for [{start_s!r}, {end_s!r}]")
    total_bins = max(1, int(math.ceil(duration_s / 600.0)))
    eligible_bins = 0
    eligible_bin_indices: set[int] = set()
    for b in range(total_bins):
        b_start = float(start_s) + b * 600.0
        b_end = min(float(end_s), b_start + 600.0)
        if not _bin_fully_covered(b_start, b_end, merged):
            eligible_bins += 1
            eligible_bin_indices.add(b)

    if eligible_bins == 0:
        raise ValueError(
            "All 10-minute bins in evaluation horizon are excluded by trip_windows; no eligible bins remain"
        )

    bin_counts: dict[tuple[str, int], int] = {}
    for ts, cid in outside_activations:
        b = int((ts - float(start_s)) // 600.0)
        if b == total_bins and ts == float(end_s):
            b = total_bins - 1
        if b in eligible_bin_indices:
            key = (cid, b)
            bin_counts[key] = bin_counts.get(key, 0) + 1

    flood_bins_total = sum(1 for count in bin_counts.values() if count > 10)
    total_console_bins = eligible_bins * num_consoles
    pct_10min_bins_in_flood = 100.0 * flood_bins_total / total_console_bins

    return {
        "start_s": float(start_s),
        "end_s": float(end_s),
        "trip_windows": [[s, e] for s, e in merged],
        "total_activations": len(in_horizon_activations),
        "excluded_trip_activations": excluded_count,
        "active_activations_outside_trips": len(outside_activations),
        "had_active_activations": len(outside_activations) > 0,
        "had_any_activations": len(in_horizon_activations) > 0,
        "consoles": console_list,
        "eligible_10min_bins": eligible_bins,
        "total_console_bins": total_console_bins,
        "flood_bins_total": flood_bins_total,
        "pct_10min_bins_in_flood": round(pct_10min_bins_in_flood, 4),
        "e3_flood_bins_under_1pct": pct_10min_bins_in_flood < 1.0,
    }
