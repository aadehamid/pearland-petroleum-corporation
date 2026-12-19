#!/usr/bin/env python3
"""J19 Independent Baseline Verification for Historian, Alarm, and Measurement Layers.

Records immutable canonical RefineryWorldKernel traces and digests across the 5
pre-registered seeds (2026112901..2026112905), then replays the recorded trace
through:
1. Null measurement priors (relative error <= 1e-12 on all 47 v2 tags), and
2. Full realism priors + TwoStageHistorianCompressor + ISA182AlarmManager.

Verifies zero canonical world/KPI digest change, SDT CompDev/CompMax/quality-transition
invariants via the standalone `ot.j19_diff.independent_reconstruct_and_audit`, and
alarm transitions/flood bins via `independent_alarm_reference` (never reading
`ISA182AlarmManager._events`).
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

import yaml

from evaluations.v2_boundary_audit import load_hidden_realism_priors_v2
from generators.realism_skin import TagSensorModel, TagSensorPriors
from generators.world_kernel import (
    RefineryWorldKernel,
    TankState,
    WorldEvent,
    WorldState,
    evaluate_refinery_plant_snapshot,
)
from ot.alarm_manager import (
    AlarmConfig,
    ISA182AlarmManager,
    STATE_NORMAL,
    STATE_RTN_UNACK,
    STATE_UNACK_ACTIVE,
)
from ot.j19_diff import (
    classify_series_differences,
    evaluate_e3_outside_trip_windows,
    independent_reconstruct_and_audit,
)
from ot.sdt_historian import (
    CompressionConfig,
    HistorianSample,
    QUALITY_BAD,
    QUALITY_GOOD,
    TwoStageHistorianCompressor,
    verify_sdt_bounds,
)
from ot.v2_tag_contract import load_observable_ot_tags_v2


REPO_ROOT = Path(__file__).resolve().parent.parent
DESIGN_BASIS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml"
DEFAULT_SEEDS: tuple[int, ...] = (2026112901, 2026112902, 2026112903, 2026112904, 2026112905)


@dataclass(frozen=True)
class SeedWorldBaseline:
    """Immutable recorded trace and digests for a single kernel seed."""

    seed: int
    duration_seconds: int
    state_digest: str
    checkpoint_digest: str
    kpi_snapshot_digest: str
    traces: tuple[tuple[str, tuple[tuple[float, float], ...]], ...]

    def trace_map(self) -> dict[str, tuple[tuple[float, float], ...]]:
        return dict(self.traces)


@dataclass(frozen=True)
class WorldBaselineBundle:
    """Immutable recorded baseline across all requested seeds."""

    seeds: tuple[int, ...]
    duration_seconds: int
    epoch_start_iso: str
    tag_ids: tuple[str, ...]
    per_seed: tuple[SeedWorldBaseline, ...]


def _canonical_sha256(obj: Any) -> str:
    payload = json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _build_kernel_for_seed(seed: int, t0: datetime) -> RefineryWorldKernel:
    st = WorldState(
        world_version="v1",
        branch_id=f"j19-baseline-{seed}",
        root_seed=int(seed),
        current_time_utc=t0,
        tanks={"TK-301": TankState("TK-301", 20000.0, 200000.0, 0.87, 120000.0 * 138.3)},
    )
    kernel = RefineryWorldKernel(st, step_seconds=60, fixture_mode=True)
    kernel.schedule_event(
        WorldEvent(
            event_id=f"EV-J19-{seed}",
            effective_at_utc=t0 + timedelta(minutes=30),
            event_type="HCU_FEED_SETPOINT",
            payload={"requested_feed_bbl_per_day": 34000.0},
        )
    )
    return kernel


def _compute_kpi_snapshot_digest(db: Mapping[str, Any], kernel: RefineryWorldKernel) -> str:
    plant_snapshot = evaluate_refinery_plant_snapshot(
        db,
        hcu_compressor_circ_fraction=float(kernel.state.hcu_compressor_circ_fraction),
        smr_h2_t_per_day=float(kernel.state.smr_h2_t_per_day),
    )
    kpi_snapshot = {
        "plant_balance": plant_snapshot["plant_balance"],
        "volume_gain_summary": plant_snapshot["volume_gain_summary"],
        "hcu_planned_feed_bbl_per_day": float(kernel.state.hcu_planned_feed_bbl_per_day),
        "hcu_cumulative_processed_bbl": float(kernel.state.hcu_cumulative_processed_bbl),
        "hcu_cumulative_processed_t": float(kernel.state.hcu_cumulative_processed_t),
    }
    return _canonical_sha256(kpi_snapshot)


def _tag_truth_value(tag: Mapping[str, Any], tk_vol: float, hcu_feed_bph: float) -> float:
    tid = str(tag["tag_id"])
    lo, hi = float(tag["eu_range"][0]), float(tag["eu_range"][1])
    if tid == "REFA.TK301.LI_301.PV":
        return max(lo, min(hi, tk_vol))
    if tid == "REFA.HCU.FI_4101.PV":
        return max(lo, min(hi, hcu_feed_bph))
    return 0.5 * (lo + hi)


def _alarm_configs_from_v2(v2: Mapping[str, Any]) -> list[AlarmConfig]:
    configs: list[AlarmConfig] = []
    for tag in v2.get("tags", []):
        tag_id = str(tag["tag_id"])
        eq_id = str(tag["equipment_id"])
        for alm in tag.get("alarms", []):
            configs.append(
                AlarmConfig(
                    alarm_id=str(alm["alarm_id"]),
                    tag_id=tag_id,
                    equipment_id=eq_id,
                    direction=str(alm["direction"]),
                    setpoint=float(alm["setpoint"]),
                    priority=str(alm["priority"]),
                    deadband=float(alm["deadband"]),
                    on_delay_seconds=int(alm["on_delay_seconds"]),
                    off_delay_seconds=int(alm["off_delay_seconds"]),
                    console_id=str(alm["console_id"]),
                )
            )
    return configs


def _null_sensor_priors(tag: Mapping[str, Any]) -> TagSensorPriors:
    return TagSensorPriors(
        tag_id=str(tag["tag_id"]),
        eu_min=float(tag["eu_range"][0]),
        eu_max=float(tag["eu_range"][1]),
        sample_seconds=int(tag["sample_seconds"]),
        white_noise_pct_span=0.0,
        static_bias_pct_span=0.0,
        drift_pct_span_per_day=0.0,
        recal_interval_days=180,
        thermowell_tau_seconds=0.0,
        analyzer_dead_time_seconds=0,
        sample_hold_seconds=0,
        frozen_fault_rate_per_year=0.0,
        bad_fault_rate_per_year=0.0,
        spike_fault_rate_per_year=0.0,
    )


def _full_sensor_priors(tag: Mapping[str, Any], prior: Mapping[str, Any]) -> TagSensorPriors:
    return TagSensorPriors(
        tag_id=str(tag["tag_id"]),
        eu_min=float(tag["eu_range"][0]),
        eu_max=float(tag["eu_range"][1]),
        sample_seconds=int(tag["sample_seconds"]),
        white_noise_pct_span=float(prior["white_noise_pct_span"]),
        static_bias_pct_span=float(prior["static_bias_pct_span"]),
        drift_pct_span_per_day=float(prior["drift_pct_span_per_day"]),
        recal_interval_days=int(prior["recal_interval_days"]),
        thermowell_tau_seconds=float(prior["thermowell_tau_seconds"]),
        analyzer_dead_time_seconds=int(prior["analyzer_dead_time_seconds"]),
        sample_hold_seconds=int(prior["sample_hold_seconds"]),
        frozen_fault_rate_per_year=float(prior["frozen_fault_rate_per_year"]),
        bad_fault_rate_per_year=float(prior["bad_fault_rate_per_year"]),
        spike_fault_rate_per_year=float(prior["spike_fault_rate_per_year"]),
    )


def record_world_baseline(
    seeds: Sequence[int] = DEFAULT_SEEDS,
    *,
    duration_seconds: int = 3600,
    v2_contract: Mapping[str, Any] | None = None,
) -> WorldBaselineBundle:
    """Run `RefineryWorldKernel` once per seed and capture immutable truth traces and digests."""
    if duration_seconds <= 0 or duration_seconds % 60 != 0:
        raise ValueError("duration_seconds must be a positive multiple of 60")
    v2 = dict(v2_contract) if v2_contract is not None else load_observable_ot_tags_v2()
    db = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))
    t0 = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
    n_minutes = duration_seconds // 60
    tags = list(v2["tags"])
    tag_ids = tuple(str(t["tag_id"]) for t in tags)

    per_seed: list[SeedWorldBaseline] = []
    for raw_seed in seeds:
        seed = int(raw_seed)
        kernel = _build_kernel_for_seed(seed, t0)
        trace_lists: dict[str, list[tuple[float, float]]] = {str(t["tag_id"]): [] for t in tags}

        # Step canonical world at 60 s intervals and sample each tag at its contract sample_seconds.
        for minute in range(n_minutes):
            t_min_s = float(minute * 60)
            target = t0 + timedelta(seconds=int(t_min_s))
            if minute > 0:
                kernel.advance_to(target)
            tk_vol = float(kernel.state.tanks["TK-301"].volume_bbl)
            hcu_feed_bph = float(kernel.state.hcu_planned_feed_bbl_per_day) / 24.0
            for tag in tags:
                tid = str(tag["tag_id"])
                dt = int(tag["sample_seconds"])
                base_val = _tag_truth_value(tag, tk_vol, hcu_feed_bph)
                if dt == 60:
                    trace_lists[tid].append((t_min_s, base_val))
                else:
                    steps_in_min = 60 // dt
                    for sub in range(steps_in_min):
                        t_s = t_min_s + float(sub * dt)
                        trace_lists[tid].append((t_s, base_val))

        per_seed.append(
            SeedWorldBaseline(
                seed=seed,
                duration_seconds=int(duration_seconds),
                state_digest=kernel.state.digest(),
                checkpoint_digest=kernel.checkpoint()["checkpoint_digest"],
                kpi_snapshot_digest=_compute_kpi_snapshot_digest(db, kernel),
                traces=tuple((tid, tuple(trace_lists[tid])) for tid in tag_ids),
            )
        )

    return WorldBaselineBundle(
        seeds=tuple(int(s) for s in seeds),
        duration_seconds=int(duration_seconds),
        epoch_start_iso=t0.isoformat().replace("+00:00", "Z"),
        tag_ids=tag_ids,
        per_seed=tuple(per_seed),
    )


def independent_alarm_reference(
    samples: Sequence[Any],
    alarm_configs: Sequence[AlarmConfig],
    *,
    start_s: float | None = None,
    end_s: float | None = None,
) -> dict[str, Any]:
    """Standalone ISA-18.2 alarm transition & flood-bin evaluator.

    Does NOT use `ISA182AlarmManager` or read `ISA182AlarmManager._events`.
    Expects samples as `HistorianSample` objects or `(tag_id, t_seconds, value, quality_code)` tuples.
    """
    by_tag: dict[str, list[AlarmConfig]] = {}
    rt: dict[str, dict[str, Any]] = {}
    for cfg in alarm_configs:
        if cfg.alarm_id in rt:
            raise ValueError(f"Duplicate alarm_id {cfg.alarm_id!r}")
        if not math.isfinite(cfg.setpoint):
            raise ValueError(f"Non-finite setpoint {cfg.setpoint!r} on {cfg.alarm_id}")
        if not math.isfinite(cfg.deadband) or cfg.deadband <= 0.0:
            raise ValueError(f"Deadband must be finite and > 0, got {cfg.deadband!r} on {cfg.alarm_id}")
        if cfg.direction in ("HI", "HIHI"):
            clear_threshold = cfg.setpoint - cfg.deadband
            if not math.isfinite(clear_threshold):
                raise ValueError(
                    f"Non-finite clear threshold {clear_threshold!r} for setpoint {cfg.setpoint!r}, "
                    f"deadband {cfg.deadband!r} on {cfg.alarm_id}"
                )
            if clear_threshold >= cfg.setpoint:
                raise ValueError(
                    f"Sub-ULP deadband {cfg.deadband!r} at setpoint {cfg.setpoint!r} on {cfg.alarm_id}"
                )
        else:
            clear_threshold = cfg.setpoint + cfg.deadband
            if not math.isfinite(clear_threshold):
                raise ValueError(
                    f"Non-finite clear threshold {clear_threshold!r} for setpoint {cfg.setpoint!r}, "
                    f"deadband {cfg.deadband!r} on {cfg.alarm_id}"
                )
            if clear_threshold <= cfg.setpoint:
                raise ValueError(
                    f"Sub-ULP deadband {cfg.deadband!r} at setpoint {cfg.setpoint!r} on {cfg.alarm_id}"
                )
        by_tag.setdefault(cfg.tag_id, []).append(cfg)
        rt[cfg.alarm_id] = {
            "state": STATE_NORMAL,
            "condition_active": False,
            "violation_started_s": None,
            "clear_started_s": None,
        }

    norm_samples: list[tuple[str, float, float, str]] = []
    for s in samples:
        if isinstance(s, tuple) and len(s) == 4:
            norm_samples.append((str(s[0]), float(s[1]), float(s[2]), str(s[3])))
        else:
            norm_samples.append((str(s.tag_id), float(s.t_seconds), float(s.value), str(s.quality_code)))

    transitions: list[dict[str, Any]] = []
    activations: list[dict[str, Any]] = []
    last_ts_by_tag: dict[str, float] = {}
    t_min: float | None = None
    t_max: float | None = None

    for tag_id, ts, val, qual in norm_samples:
        if not math.isfinite(ts):
            raise ValueError(f"Non-finite sample timestamp on {tag_id}: {ts!r}")
        prev_ts = last_ts_by_tag.get(tag_id)
        if prev_ts is not None and ts < prev_ts:
            raise ValueError(f"Non-monotonic alarm timestamp on {tag_id}: {ts} < {prev_ts}")
        last_ts_by_tag[tag_id] = ts
        if t_min is None or ts < t_min:
            t_min = ts
        if t_max is None or ts > t_max:
            t_max = ts
        if qual == QUALITY_BAD:
            continue
        for cfg in by_tag.get(tag_id, ()):
            st = rt[cfg.alarm_id]
            violated = (val >= cfg.setpoint) if cfg.direction in ("HI", "HIHI") else (val <= cfg.setpoint)
            cleared = (
                (val <= cfg.setpoint - cfg.deadband)
                if cfg.direction in ("HI", "HIHI")
                else (val >= cfg.setpoint + cfg.deadband)
            )
            if not st["condition_active"]:
                if violated:
                    if st["violation_started_s"] is None:
                        st["violation_started_s"] = ts
                    if ts - st["violation_started_s"] >= cfg.on_delay_seconds:
                        prev_state = st["state"]
                        st["condition_active"] = True
                        st["clear_started_s"] = None
                        st["state"] = STATE_UNACK_ACTIVE
                        rec = {
                            "timestamp_s": ts,
                            "alarm_id": cfg.alarm_id,
                            "tag_id": tag_id,
                            "console_id": cfg.console_id,
                            "event_type": "ACTIVATED",
                            "from_state": prev_state,
                            "to_state": STATE_UNACK_ACTIVE,
                            "value": val,
                        }
                        transitions.append(rec)
                        activations.append(rec)
                else:
                    st["violation_started_s"] = None
            else:
                if cleared:
                    if st["clear_started_s"] is None:
                        st["clear_started_s"] = ts
                    if ts - st["clear_started_s"] >= cfg.off_delay_seconds:
                        prev_state = st["state"]
                        st["condition_active"] = False
                        st["violation_started_s"] = None
                        st["state"] = STATE_RTN_UNACK
                        transitions.append(
                            {
                                "timestamp_s": ts,
                                "alarm_id": cfg.alarm_id,
                                "tag_id": tag_id,
                                "console_id": cfg.console_id,
                                "event_type": "RTN",
                                "from_state": prev_state,
                                "to_state": STATE_RTN_UNACK,
                                "value": val,
                            }
                        )
                else:
                    st["clear_started_s"] = None

    s_bound = float(start_s) if start_s is not None else (0.0 if t_min is None else t_min)
    e_bound = float(end_s) if end_s is not None else (s_bound + 600.0 if t_max is None else max(t_max, s_bound + 1.0))
    if not (math.isfinite(s_bound) and math.isfinite(e_bound)) or e_bound <= s_bound:
        raise ValueError(f"Invalid evaluation horizon: [{s_bound!r}, {e_bound!r}]")

    consoles = sorted({cfg.console_id for cfg in alarm_configs})
    act_by_console: dict[str, list[float]] = {cid: [] for cid in consoles}
    flood_bins_by_console: dict[str, list[int]] = {cid: [] for cid in consoles}
    for act in activations:
        ts = act["timestamp_s"]
        if s_bound <= ts <= e_bound:
            act_by_console.setdefault(act["console_id"], []).append(ts)

    duration_s = e_bound - s_bound
    if not math.isfinite(duration_s):
        raise ValueError(f"Non-finite evaluation horizon duration for [{s_bound!r}, {e_bound!r}]")
    duration_s = max(1.0, duration_s)
    total_bins = max(1, int(math.ceil(duration_s / 600.0)))
    for cid, ts_list in act_by_console.items():
        counts: dict[int, int] = {}
        for ts in ts_list:
            b = int((ts - s_bound) // 600.0)
            if b == total_bins and ts == e_bound:
                b = total_bins - 1
            counts[b] = counts.get(b, 0) + 1
        flood_bins_by_console[cid] = sorted(b for b, cnt in counts.items() if cnt > 10)

    active_alarm_ids = sorted(
        aid for aid, st in rt.items() if st["state"] in (STATE_UNACK_ACTIVE, STATE_RTN_UNACK)
    )
    return {
        "transitions": transitions,
        "activations": activations,
        "total_activations": len(activations),
        "activation_timestamps_by_console": act_by_console,
        "flood_bins_by_console": flood_bins_by_console,
        "flood_bins_total": sum(len(v) for v in flood_bins_by_console.values()),
        "active_alarm_ids": active_alarm_ids,
    }


def _bundle_digest(baseline: WorldBaselineBundle) -> str:
    return _canonical_sha256(
        [
            {
                "seed": sb.seed,
                "state_digest": sb.state_digest,
                "checkpoint_digest": sb.checkpoint_digest,
                "kpi_snapshot_digest": sb.kpi_snapshot_digest,
            }
            for sb in baseline.per_seed
        ]
    )


def replay_measurement_layer(
    baseline: WorldBaselineBundle,
    *,
    v2_contract: Mapping[str, Any] | None = None,
    hidden_priors: Mapping[str, Any] | None = None,
    trip_windows_by_seed: Mapping[int, Sequence[tuple[float, float]]] | None = None,
) -> dict[str, Any]:
    """Run live `RefineryWorldKernel` side-by-side (`k_off` vs `k_on`) with null and full
    measurement layers, SDT compression/audit, and ISA-18.2 alarm parity."""
    v2 = dict(v2_contract) if v2_contract is not None else load_observable_ot_tags_v2()
    priors = dict(hidden_priors) if hidden_priors is not None else load_hidden_realism_priors_v2()
    db = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))
    t0 = datetime.fromisoformat(baseline.epoch_start_iso.replace("Z", "+00:00"))
    n_minutes = baseline.duration_seconds // 60
    tags_by_id = {str(t["tag_id"]): t for t in v2["tags"]}
    priors_by_id = {str(p["tag_id"]): p for p in priors["tag_priors"]}
    alarm_configs = _alarm_configs_from_v2(v2)
    consoles = sorted({c.console_id for c in alarm_configs})

    digest_before = _bundle_digest(baseline)
    live_on_entries: list[dict[str, Any]] = []
    per_seed_reports: list[dict[str, Any]] = []
    global_max_null_rel_err = 0.0

    for sb in baseline.per_seed:
        tmap = sb.trace_map()
        max_null_rel_err = 0.0
        null_quality_ok = True
        tag_sdt_passed = True
        tag_indep_passed = True
        tag_diff_violations: list[str] = []
        full_samples_for_alarms: list[HistorianSample] = []

        # Step live canonical kernels side-by-side: k_off (no measurement layer) vs k_on (active).
        k_off = _build_kernel_for_seed(sb.seed, t0)
        k_on = _build_kernel_for_seed(sb.seed, t0)
        null_skins = {tid: TagSensorModel(_null_sensor_priors(tags_by_id[tid]), root_seed=sb.seed) for tid in baseline.tag_ids}
        full_skins = {
            tid: TagSensorModel(_full_sensor_priors(tags_by_id[tid], priors_by_id[tid]), root_seed=sb.seed)
            for tid in baseline.tag_ids
        }
        raw_hist_by_tag: dict[str, list[HistorianSample]] = {tid: [] for tid in baseline.tag_ids}
        events_matched = True
        live_trace_matched = True

        for minute in range(n_minutes):
            t_min_s = float(minute * 60)
            target = t0 + timedelta(seconds=int(t_min_s))
            if minute > 0:
                ev_off = k_off.advance_to(target)
                ev_on = k_on.advance_to(target)
                if ev_off != ev_on:
                    events_matched = False
            tk_vol = float(k_on.state.tanks["TK-301"].volume_bbl)
            hcu_feed_bph = float(k_on.state.hcu_planned_feed_bbl_per_day) / 24.0
            for tid in baseline.tag_ids:
                tag = tags_by_id[tid]
                dt = int(tag["sample_seconds"])
                truth = _tag_truth_value(tag, tk_vol, hcu_feed_bph)
                steps_in_min = 1 if dt == 60 else (60 // dt)
                for sub in range(steps_in_min):
                    t_s = t_min_s + float(sub * dt)
                    idx = minute * steps_in_min + sub
                    rec_t, rec_v = tmap[tid][idx]
                    if rec_t != t_s or rec_v != truth:
                        live_trace_matched = False
                    ms_null = null_skins[tid].step(truth)
                    if ms_null.quality_code != QUALITY_GOOD:
                        null_quality_ok = False
                    rel_err = abs(ms_null.measured_value - truth) / (abs(truth) if abs(truth) > 0.0 else 1.0)
                    if not math.isfinite(rel_err):
                        max_null_rel_err = math.inf
                    elif rel_err > max_null_rel_err:
                        max_null_rel_err = rel_err
                    ms_full = full_skins[tid].step(truth)
                    hs = HistorianSample(tid, float(t_s), float(ms_full.measured_value), str(ms_full.quality_code))
                    raw_hist_by_tag[tid].append(hs)
                    full_samples_for_alarms.append(hs)

        off_state_digest = k_off.state.digest()
        off_ckpt_digest = k_off.checkpoint()["checkpoint_digest"]
        off_kpi_digest = _compute_kpi_snapshot_digest(db, k_off)
        on_state_digest = k_on.state.digest()
        on_ckpt_digest = k_on.checkpoint()["checkpoint_digest"]
        on_kpi_digest = _compute_kpi_snapshot_digest(db, k_on)
        live_on_entries.append(
            {
                "seed": sb.seed,
                "state_digest": on_state_digest,
                "checkpoint_digest": on_ckpt_digest,
                "kpi_snapshot_digest": on_kpi_digest,
            }
        )
        seed_digests_ok = (
            events_matched
            and live_trace_matched
            and off_state_digest == on_state_digest == sb.state_digest
            and off_ckpt_digest == on_ckpt_digest == sb.checkpoint_digest
            and off_kpi_digest == on_kpi_digest == sb.kpi_snapshot_digest
        )

        # Compress and audit every v2 tag using aligned tolerance covering SDT slope eps * comp_max_seconds.
        for tid in baseline.tag_ids:
            tag = tags_by_id[tid]
            raw_hist = raw_hist_by_tag[tid]
            cfg = CompressionConfig.from_v2_tag(tag)
            sdt_tol_eps = max(1e-9, float(cfg.comp_max_seconds) * 1e-12 * 2.0)
            archived, _stats = TwoStageHistorianCompressor(cfg, strict_comp_dev_budget=True).compress(raw_hist)
            sdt_check = verify_sdt_bounds(
                raw_hist, archived, cfg.comp_dev_eu, cfg.comp_max_seconds, tol_eps=sdt_tol_eps
            )
            if not sdt_check["passed"]:
                tag_sdt_passed = False

            query_ts = [s.t_seconds for s in raw_hist]
            indep = independent_reconstruct_and_audit(
                raw_hist,
                archived,
                query_ts,
                comp_dev_eu=cfg.comp_dev_eu,
                comp_max_seconds=cfg.comp_max_seconds,
                tol_eps=sdt_tol_eps,
            )
            if not indep["passed"]:
                tag_indep_passed = False

            diff = classify_series_differences(
                raw_hist, archived, abs_tol=sdt_tol_eps, comp_dev_eu=cfg.comp_dev_eu
            )
            for bucket in ("missing_samples", "missing_quality_transitions", "reordered_samples", "physical_changes"):
                if diff[bucket]:
                    tag_diff_violations.append(f"{tid}:{bucket}={len(diff[bucket])}")

        if not math.isfinite(max_null_rel_err) or max_null_rel_err > global_max_null_rel_err:
            global_max_null_rel_err = max_null_rel_err

        # Feed time-ordered samples through ISA182AlarmManager and independent reference.
        full_samples_for_alarms.sort(key=lambda s: (s.t_seconds, s.tag_id))
        mgr = ISA182AlarmManager(alarm_configs)
        for s in full_samples_for_alarms:
            mgr.process_sample(s.tag_id, s.t_seconds, s.value, s.quality_code)

        trip_windows = (trip_windows_by_seed or {}).get(sb.seed, ())
        mgr_kpis = mgr.evaluate_isa182_kpis(start_s=0.0, end_s=float(baseline.duration_seconds))
        e3_outside = evaluate_e3_outside_trip_windows(
            mgr.events,
            trip_windows,
            start_s=0.0,
            end_s=float(baseline.duration_seconds),
            consoles=consoles,
        )
        indep_alarm = independent_alarm_reference(
            full_samples_for_alarms,
            alarm_configs,
            start_s=0.0,
            end_s=float(baseline.duration_seconds),
        )

        mgr_act_sig = [
            (e.timestamp_s, e.alarm_id, e.event_type)
            for e in mgr.events
            if e.event_type in ("ACTIVATED", "RTN")
        ]
        indep_act_sig = [
            (t["timestamp_s"], t["alarm_id"], t["event_type"])
            for t in indep_alarm["transitions"]
        ]
        alarm_parity_passed = mgr_act_sig == indep_act_sig

        per_seed_reports.append(
            {
                "seed": sb.seed,
                "state_digest": on_state_digest,
                "checkpoint_digest": on_ckpt_digest,
                "kpi_snapshot_digest": on_kpi_digest,
                "off_state_digest": off_state_digest,
                "off_checkpoint_digest": off_ckpt_digest,
                "off_kpi_snapshot_digest": off_kpi_digest,
                "seed_digests_unchanged": seed_digests_ok,
                "max_null_relative_error": max_null_rel_err,
                "null_quality_ok": null_quality_ok,
                "sdt_bounds_passed": tag_sdt_passed,
                "independent_sdt_audit_passed": tag_indep_passed,
                "series_diff_violations": tag_diff_violations,
                "alarm_reference_parity_passed": alarm_parity_passed,
                "mgr_total_activations": mgr_kpis["total_activations"],
                "indep_total_activations": indep_alarm["total_activations"],
                "e3_outside_trip_windows": e3_outside,
            }
        )

    digest_after = _canonical_sha256(live_on_entries)
    digests_unchanged = (digest_before == digest_after) and all(
        r["seed_digests_unchanged"] for r in per_seed_reports
    )
    all_passed = (
        digests_unchanged
        and math.isfinite(global_max_null_rel_err)
        and global_max_null_rel_err <= 1e-12
        and all(
            r["null_quality_ok"]
            and r["sdt_bounds_passed"]
            and r["independent_sdt_audit_passed"]
            and not r["series_diff_violations"]
            and r["alarm_reference_parity_passed"]
            and r["e3_outside_trip_windows"]["e3_flood_bins_under_1pct"]
            for r in per_seed_reports
        )
    )
    return {
        "all_passed": all_passed,
        "tag_count": len(baseline.tag_ids),
        "seed_count": len(baseline.seeds),
        "baseline_digest_before": digest_before,
        "baseline_digest_after": digest_after,
        "digests_unchanged": digests_unchanged,
        "global_max_null_relative_error": global_max_null_rel_err,
        "per_seed": per_seed_reports,
    }


def main() -> None:
    baseline = record_world_baseline(seeds=DEFAULT_SEEDS, duration_seconds=3600)
    report = replay_measurement_layer(baseline)
    print(
        json.dumps(
            {
                "all_passed": report["all_passed"],
                "tag_count": report["tag_count"],
                "seed_count": report["seed_count"],
                "digests_unchanged": report["digests_unchanged"],
                "global_max_null_relative_error": report["global_max_null_relative_error"],
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
