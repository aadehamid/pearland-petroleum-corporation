#!/usr/bin/env python3
"""ASTM-Calibrated LIMS Engine (E6), 06:00/18:00 Shift Handover Logs, and CMMS Work Orders (WM-1c).

Takes realism priors as explicit arguments (never imports hidden loaders directly).
Uses `paired_rng` from `generators/realism_skin.py` for deterministic, seed-isolated streams.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

import numpy as np

from generators.realism_skin import paired_rng
from ot.alarm_manager import AlarmEvent


CHICAGO_TZ = ZoneInfo("America/Chicago")


@dataclass(frozen=True)
class LimsMethodPrior:
    """ASTM repeatability/reproducibility LIMS method parameters."""

    method_id: str
    property: str
    unit: str
    reproducibility_r: float
    reporting_resolution: float
    min_turnaround_minutes: int
    max_turnaround_minutes: int
    retest_probability: float

    def __post_init__(self) -> None:
        if self.reproducibility_r <= 0.0:
            raise ValueError(f"reproducibility_r must be > 0 for {self.method_id}")
        if self.reporting_resolution <= 0.0:
            raise ValueError(f"reporting_resolution must be > 0 for {self.method_id}")
        if self.min_turnaround_minutes <= 0 or self.max_turnaround_minutes < self.min_turnaround_minutes:
            raise ValueError(f"Invalid turnaround bounds for {self.method_id}")
        if not (0.0 <= self.retest_probability < 0.5):
            raise ValueError(f"Invalid retest_probability for {self.method_id}")

    @property
    def sigma_reproducibility(self) -> float:
        return self.reproducibility_r / 2.77

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "LimsMethodPrior":
        return cls(
            method_id=str(d["method_id"]),
            property=str(d["property"]),
            unit=str(d["unit"]),
            reproducibility_r=float(d["reproducibility_r"]),
            reporting_resolution=float(d["reporting_resolution"]),
            min_turnaround_minutes=int(d["min_turnaround_minutes"]),
            max_turnaround_minutes=int(d["max_turnaround_minutes"]),
            retest_probability=float(d["retest_probability"]),
        )


@dataclass(frozen=True)
class LimsSampleRecord:
    """Observable LIMS lab record with strict ASTM multi-timestamp workflow."""

    sample_id: str
    method_id: str
    property: str
    unit: str
    stream_or_tank_id: str
    reported_value: float
    status: str  # APPROVED | RETEST_REQUIRED
    sampled_at_utc: str
    received_at_utc: str
    tested_at_utc: str
    approved_at_utc: str
    turnaround_minutes: float
    parent_sample_id: str | None = None
    provenance_class: str = "SYNTHETIC"


def _round_to_resolution(value: float, resolution: float) -> float:
    decimals = max(0, int(math.ceil(-math.log10(resolution)))) if resolution < 1.0 else 0
    return round(round(value / resolution) * resolution, decimals)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class AstmLimsSimulator:
    """Deterministic ASTM-calibrated LIMS simulator (sigma = R / 2.77, reporting resolution, retests)."""

    def __init__(self, method_priors: Sequence[Mapping[str, Any]], root_seed: int) -> None:
        self.methods: dict[str, LimsMethodPrior] = {
            str(m["method_id"]): LimsMethodPrior.from_dict(m) for m in method_priors
        }
        self.root_seed = int(root_seed)
        self._rng_by_method = {
            mid: paired_rng(self.root_seed, f"wm1:lims:{mid}") for mid in self.methods
        }
        self._seq = 0

    def draw_sample(
        self,
        method_id: str,
        stream_or_tank_id: str,
        true_value: float,
        sampled_at_utc: datetime,
    ) -> list[LimsSampleRecord]:
        """Generate one LIMS observation (or initial RETEST_REQUIRED + APPROVED retest pair)."""
        m = self.methods[method_id]
        rng = self._rng_by_method[method_id]
        if sampled_at_utc.tzinfo is None:
            sampled_at_utc = sampled_at_utc.replace(tzinfo=timezone.utc)

        records: list[LimsSampleRecord] = []
        is_retest = float(rng.random()) < m.retest_probability

        def _make_record(
            base_sampled: datetime,
            status: str,
            err_scale: float,
            parent_id: str | None = None,
        ) -> LimsSampleRecord:
            self._seq += 1
            sid = f"LIMS-{method_id}-{self._seq:06d}"
            total_min = float(rng.uniform(m.min_turnaround_minutes, m.max_turnaround_minutes))
            # Strict positive monotonic intervals summing to total_min
            recv_frac = float(rng.uniform(0.15, 0.30))
            test_frac = float(rng.uniform(0.45, 0.65))
            received_dt = base_sampled + timedelta(minutes=total_min * recv_frac)
            tested_dt = base_sampled + timedelta(minutes=total_min * (recv_frac + test_frac))
            approved_dt = base_sampled + timedelta(minutes=total_min)

            noise = float(rng.normal(0.0, m.sigma_reproducibility * err_scale))
            val = max(0.0, _round_to_resolution(float(true_value) + noise, m.reporting_resolution))
            return LimsSampleRecord(
                sample_id=sid,
                method_id=m.method_id,
                property=m.property,
                unit=m.unit,
                stream_or_tank_id=str(stream_or_tank_id),
                reported_value=val,
                status=status,
                sampled_at_utc=_iso_utc(base_sampled),
                received_at_utc=_iso_utc(received_dt),
                tested_at_utc=_iso_utc(tested_dt),
                approved_at_utc=_iso_utc(approved_dt),
                turnaround_minutes=round(total_min, 2),
                parent_sample_id=parent_id,
            )

        if is_retest:
            # Initial out-of-control outlier flagged for retest, followed by approved retest
            first = _make_record(sampled_at_utc, status="RETEST_REQUIRED", err_scale=2.2, parent_id=None)
            records.append(first)
            retest_start = datetime.fromisoformat(first.approved_at_utc.replace("Z", "+00:00")) + timedelta(minutes=5)
            second = _make_record(retest_start, status="APPROVED", err_scale=1.0, parent_id=first.sample_id)
            records.append(second)
        else:
            records.append(_make_record(sampled_at_utc, status="APPROVED", err_scale=1.0, parent_id=None))

        return records


def evaluate_lims_astm_e6(
    lims_methods: Sequence[Mapping[str, Any]],
    seeds: Sequence[int],
    samples_per_method: int = 250,
) -> dict[str, Any]:
    """Evaluate E6 ASTM LIMS scatter across >= 200 approved samples per method and all 5 seeds."""
    nominal_truths = {
        "ASTM_D2699": 91.5,  # Regular BOB RON
        "ASTM_D5191": 6.4,   # Houston summer BOB RVP (psi)
        "ASTM_D5453": 10.5,  # ULSD sulfur (ppmw)
        "ASTM_D613": 52.0,   # ULSD cetane number
    }
    base_dt = datetime(2026, 6, 1, 6, 0, tzinfo=timezone.utc)
    per_method_ratios: dict[str, list[float]] = {str(m["method_id"]): [] for m in lims_methods}
    timestamp_violations = 0
    turnaround_violations = 0
    retest_count = 0

    for seed in seeds:
        sim = AstmLimsSimulator(lims_methods, root_seed=int(seed))
        for m in lims_methods:
            mid = str(m["method_id"])
            mp = LimsMethodPrior.from_dict(m)
            truth_base = nominal_truths.get(mid, 50.0)
            residuals: list[float] = []
            for k in range(samples_per_method):
                # Mild deterministic variation around nominal product quality
                truth_k = truth_base + 0.3 * math.sin(0.1 * k)
                recs = sim.draw_sample(mid, "TK-201", truth_k, base_dt + timedelta(hours=k))
                for rec in recs:
                    t_s = datetime.fromisoformat(rec.sampled_at_utc.replace("Z", "+00:00"))
                    t_r = datetime.fromisoformat(rec.received_at_utc.replace("Z", "+00:00"))
                    t_t = datetime.fromisoformat(rec.tested_at_utc.replace("Z", "+00:00"))
                    t_a = datetime.fromisoformat(rec.approved_at_utc.replace("Z", "+00:00"))
                    if not (t_s < t_r < t_t < t_a):
                        timestamp_violations += 1
                    ta_min = (t_a - t_s).total_seconds() / 60.0
                    if ta_min < mp.min_turnaround_minutes - 1e-6 or ta_min > mp.max_turnaround_minutes + 1e-6:
                        turnaround_violations += 1
                    if rec.status == "RETEST_REQUIRED":
                        retest_count += 1
                    elif rec.status == "APPROVED":
                        residuals.append(rec.reported_value - truth_k)
            emp_std = float(np.std(residuals, ddof=1))
            ratio = emp_std / mp.sigma_reproducibility
            per_method_ratios[mid].append(ratio)

    method_summary: dict[str, Any] = {}
    all_ok = timestamp_violations == 0 and turnaround_violations == 0
    for m in lims_methods:
        mid = str(m["method_id"])
        med_ratio = float(np.median(per_method_ratios[mid]))
        passed_m = 0.85 <= med_ratio <= 1.15
        if not passed_m:
            all_ok = False
        method_summary[mid] = {
            "median_std_over_astm_sigma": round(med_ratio, 4),
            "per_seed_ratios": [round(r, 4) for r in per_method_ratios[mid]],
            "passed": passed_m,
        }

    return {
        "passed": all_ok,
        "samples_per_method_per_seed": int(samples_per_method),
        "timestamp_violations": timestamp_violations,
        "turnaround_violations": turnaround_violations,
        "retest_events_observed": retest_count,
        "methods": method_summary,
    }


def human_round_setpoint(value: float, increment: float = 0.5) -> float:
    """Snap an operator setpoint adjustment to a human-preferred increment (e.g., 0.5 or 1.0 EU)."""
    if increment <= 0.0:
        raise ValueError("increment must be > 0")
    return round(round(value / increment) * increment, 4)


def generate_shift_handover_logs(
    start_utc: datetime,
    num_shifts: int,
    alarm_events: Sequence[AlarmEvent],
    lims_records: Sequence[LimsSampleRecord],
    root_seed: int,
    epoch_start_utc: datetime | None = None,
) -> list[dict[str, Any]]:
    """Generate correlated 06:00 and 18:00 America/Chicago shift handover logs."""
    if start_utc.tzinfo is None:
        start_utc = start_utc.replace(tzinfo=timezone.utc)
    epoch = epoch_start_utc or start_utc
    if epoch.tzinfo is None:
        epoch = epoch.replace(tzinfo=timezone.utc)
    epoch_ts = epoch.timestamp()

    # Align first shift boundary to the next 06:00 or 18:00 America/Chicago
    local = start_utc.astimezone(CHICAGO_TZ)
    if local.hour < 6:
        first_local = local.replace(hour=6, minute=0, second=0, microsecond=0)
    elif local.hour < 18:
        first_local = local.replace(hour=18, minute=0, second=0, microsecond=0)
    else:
        first_local = (local + timedelta(days=1)).replace(hour=6, minute=0, second=0, microsecond=0)

    rng = paired_rng(int(root_seed), "wm1:ops:shift_handover")
    crews = ["CREW-A", "CREW-B", "CREW-C", "CREW-D"]
    logs: list[dict[str, Any]] = []

    for i in range(num_shifts):
        shift_end_local = first_local + timedelta(hours=12 * i)
        shift_start_local = shift_end_local - timedelta(hours=12)
        s_start_s = shift_start_local.astimezone(timezone.utc).timestamp() - epoch_ts
        s_end_s = shift_end_local.astimezone(timezone.utc).timestamp() - epoch_ts

        shift_alarms = [
            e for e in alarm_events if e.event_type == "ACTIVATED" and s_start_s <= e.timestamp_s < s_end_s
        ]
        shift_lims = [
            r
            for r in lims_records
            if r.status == "APPROVED"
            and shift_start_local.astimezone(timezone.utc)
            <= datetime.fromisoformat(r.approved_at_utc.replace("Z", "+00:00"))
            < shift_end_local.astimezone(timezone.utc)
        ]

        # Human-rounded operator setpoint trim (FCC riser temp 0.5 degC increment, CDU charge 50 bbl/h)
        fcc_sp = human_round_setpoint(525.0 + float(rng.normal(0.0, 1.2)), increment=0.5)
        cdu_sp = human_round_setpoint(7500.0 + float(rng.normal(0.0, 80.0)), increment=50.0)

        logs.append(
            {
                "handover_id": f"SH-{shift_end_local.strftime('%Y%m%d-%H%M')}",
                "handover_local_time": shift_end_local.isoformat(),
                "handover_utc": _iso_utc(shift_end_local.astimezone(timezone.utc)),
                "shift_type": "DAY_TO_NIGHT" if shift_end_local.hour == 18 else "NIGHT_TO_DAY",
                "outgoing_crew": crews[i % len(crews)],
                "incoming_crew": crews[(i + 1) % len(crews)],
                "alarms_activated_in_shift": len(shift_alarms),
                "top_alarm_ids": sorted({e.alarm_id for e in shift_alarms})[:5],
                "approved_lims_count": len(shift_lims),
                "operator_setpoint_trims": [
                    {"tag_id": "REFA.FCC.TIC_4002.SP", "setpoint_eu": fcc_sp, "increment": 0.5},
                    {"tag_id": "REFA.CDU.FIC_1001.SP", "setpoint_eu": cdu_sp, "increment": 50.0},
                ],
                "provenance_class": "SYNTHETIC",
            }
        )
    return logs


def generate_correlated_cmms_work_orders(
    alarm_events: Sequence[AlarmEvent],
    standing_alarm_ids: Sequence[str],
    epoch_start_utc: datetime,
    repeat_threshold: int = 3,
    repeat_window_seconds: float = 86400.0,
) -> list[dict[str, Any]]:
    """Create CMMS maintenance work orders correlated to repeat/chattering or standing alarms."""
    if epoch_start_utc.tzinfo is None:
        epoch_start_utc = epoch_start_utc.replace(tzinfo=timezone.utc)
    base_ts = epoch_start_utc.timestamp()

    by_alarm: dict[str, list[AlarmEvent]] = {}
    for ev in alarm_events:
        if ev.event_type == "ACTIVATED":
            by_alarm.setdefault(ev.alarm_id, []).append(ev)

    work_orders: list[dict[str, Any]] = []
    seen_triggers: set[str] = set()
    seq = 0

    for aid, evs in sorted(by_alarm.items()):
        evs_sorted = sorted(evs, key=lambda e: e.timestamp_s)
        # Check repeat count within any 24h sliding window
        triggered_ev: AlarmEvent | None = None
        for idx, ev in enumerate(evs_sorted):
            in_win = [x for x in evs_sorted[: idx + 1] if (ev.timestamp_s - x.timestamp_s) <= repeat_window_seconds]
            if len(in_win) >= repeat_threshold:
                triggered_ev = ev
                break
        if triggered_ev is not None:
            seq += 1
            seen_triggers.add(aid)
            created_dt = datetime.fromtimestamp(base_ts + triggered_ev.timestamp_s + 900.0, tz=timezone.utc)
            work_orders.append(
                {
                    "work_order_id": f"WO-{created_dt.strftime('%Y%m%d')}-{seq:04d}",
                    "equipment_id": triggered_ev.equipment_id,
                    "tag_id": triggered_ev.tag_id,
                    "trigger_alarm_id": aid,
                    "trigger_reason": "REPEAT_ALARM",
                    "priority": "URGENT" if triggered_ev.priority == "HIGH" else "NORMAL",
                    "trigger_at_s": triggered_ev.timestamp_s,
                    "created_at_utc": _iso_utc(created_dt),
                    "status": "OPEN",
                    "provenance_class": "SYNTHETIC",
                }
            )

    for aid in sorted(set(standing_alarm_ids) - seen_triggers):
        evs = by_alarm.get(aid, [])
        if not evs:
            continue
        ev_last = sorted(evs, key=lambda e: e.timestamp_s)[-1]
        seq += 1
        created_dt = datetime.fromtimestamp(base_ts + ev_last.timestamp_s + 86400.0, tz=timezone.utc)
        work_orders.append(
            {
                "work_order_id": f"WO-{created_dt.strftime('%Y%m%d')}-{seq:04d}",
                "equipment_id": ev_last.equipment_id,
                "tag_id": ev_last.tag_id,
                "trigger_alarm_id": aid,
                "trigger_reason": "STANDING_ALARM_OVER_24H",
                "priority": "URGENT" if ev_last.priority == "HIGH" else "NORMAL",
                "trigger_at_s": ev_last.timestamp_s,
                "created_at_utc": _iso_utc(created_dt),
                "status": "SCHEDULED",
                "provenance_class": "SYNTHETIC",
            }
        )

    return work_orders
