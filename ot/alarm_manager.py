#!/usr/bin/env python3
"""ISA-18.2 / IEC 62682 Alarm Management Engine & E2/E3/E4 KPI Evaluator (WM-1c, ADR-0070, ADR-0071).

Observable-only runtime OT module: NEVER imports or references hidden realism priors.
Consumes observable alarm schedules from `fixtures/golden/refinery_a_ot_tags_v2.yaml` via `ot/v2_tag_contract.py`.

Implements:
- ISA-18.2 alarm state machine: NORMAL, UNACK_ACTIVE, ACK_ACTIVE, RTN_UNACK, SHELVED, SUPPRESSED
- Deadband hysteresis (HI/HIHI clear at setpoint - deadband; LO/LOLO clear at setpoint + deadband)
- Continuous on-delay and off-delay timers
- Shelving with automatic expiry and operator acknowledgment / suppression
- Per-console 10-minute alarm flood detector (starts > 10 activations/10 min; ends < 5 activations/10 min)
- E2 (alarms/day/console), E3 (standing > 24 h, chattering >= 3 activations/min, % time in flood),
  and E4 (priority distribution vs 80/15/5% within +/- 5 pp) KPI evaluation.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Any, Mapping, Sequence


STATE_NORMAL = "NORMAL"
STATE_UNACK_ACTIVE = "UNACK_ACTIVE"
STATE_ACK_ACTIVE = "ACK_ACTIVE"
STATE_RTN_UNACK = "RTN_UNACK"
STATE_SHELVED = "SHELVED"
STATE_SUPPRESSED = "SUPPRESSED"


@dataclass(frozen=True)
class AlarmConfig:
    """Observable ISA-18.2 alarm configuration attached to a v2 tag."""

    alarm_id: str
    tag_id: str
    equipment_id: str
    direction: str  # HIHI | HI | LO | LOLO
    setpoint: float
    priority: str  # LOW | MEDIUM | HIGH
    deadband: float
    on_delay_seconds: int
    off_delay_seconds: int
    console_id: str

    def __post_init__(self) -> None:
        if self.direction not in ("HIHI", "HI", "LO", "LOLO"):
            raise ValueError(f"Unsupported alarm direction {self.direction!r} on {self.alarm_id}")
        if self.priority not in ("LOW", "MEDIUM", "HIGH"):
            raise ValueError(f"Unsupported alarm priority {self.priority!r} on {self.alarm_id}")
        if self.deadband < 0.0:
            raise ValueError(f"Negative deadband on {self.alarm_id}")
        if self.on_delay_seconds < 0 or self.off_delay_seconds < 0:
            raise ValueError(f"Negative delay on {self.alarm_id}")

    def is_violated(self, value: float) -> bool:
        if self.direction in ("HI", "HIHI"):
            return value >= self.setpoint
        return value <= self.setpoint

    def is_cleared(self, value: float) -> bool:
        if self.direction in ("HI", "HIHI"):
            return value <= (self.setpoint - self.deadband)
        return value >= (self.setpoint + self.deadband)


@dataclass(frozen=True)
class AlarmEvent:
    """Append-only ISA-18.2 alarm journal record."""

    event_seq: int
    timestamp_s: float
    alarm_id: str
    tag_id: str
    equipment_id: str
    console_id: str
    priority: str
    direction: str
    event_type: str  # ACTIVATED | ACKNOWLEDGED | RTN | CLEARED | SHELVED | UNSHELVED | SUPPRESSED | UNSUPPRESSED
    from_state: str
    to_state: str
    value: float | None = None
    setpoint: float | None = None
    operator_id: str | None = None
    reason: str | None = None


@dataclass
class _AlarmRuntime:
    config: AlarmConfig
    state: str = STATE_NORMAL
    condition_active: bool = False
    violation_started_s: float | None = None
    clear_started_s: float | None = None
    activated_at_s: float | None = None
    shelved_until_s: float | None = None
    activation_count: int = 0
    last_value: float | None = None


class ISA182AlarmManager:
    """Deterministic ISA-18.2 alarm processor and console KPI tracker."""

    def __init__(self, alarm_configs: Sequence[AlarmConfig]) -> None:
        self._configs: dict[str, AlarmConfig] = {}
        self._by_tag: dict[str, list[str]] = {}
        self._rt: dict[str, _AlarmRuntime] = {}
        for cfg in alarm_configs:
            if cfg.alarm_id in self._configs:
                raise ValueError(f"Duplicate alarm_id {cfg.alarm_id!r}")
            self._configs[cfg.alarm_id] = cfg
            self._by_tag.setdefault(cfg.tag_id, []).append(cfg.alarm_id)
            self._rt[cfg.alarm_id] = _AlarmRuntime(config=cfg)
        self._events: list[AlarmEvent] = []
        self._last_ts_by_tag: dict[str, float] = {}

    @classmethod
    def from_v2_tag_contract(cls, contract: Mapping[str, Any]) -> "ISA182AlarmManager":
        configs: list[AlarmConfig] = []
        for tag in contract.get("tags", []):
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
        return cls(configs)

    @property
    def events(self) -> list[AlarmEvent]:
        return list(self._events)

    def get_state(self, alarm_id: str) -> str:
        return self._rt[alarm_id].state

    def list_active(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for aid, rt in sorted(self._rt.items()):
            if rt.state in (STATE_UNACK_ACTIVE, STATE_ACK_ACTIVE, STATE_RTN_UNACK):
                out.append(
                    {
                        "alarm_id": aid,
                        "tag_id": rt.config.tag_id,
                        "equipment_id": rt.config.equipment_id,
                        "console_id": rt.config.console_id,
                        "priority": rt.config.priority,
                        "direction": rt.config.direction,
                        "state": rt.state,
                        "setpoint": rt.config.setpoint,
                        "last_value": rt.last_value,
                        "activated_at_s": rt.activated_at_s,
                        "activation_count": rt.activation_count,
                    }
                )
        return out

    def _emit(
        self,
        rt: _AlarmRuntime,
        timestamp_s: float,
        event_type: str,
        from_state: str,
        to_state: str,
        value: float | None = None,
        operator_id: str | None = None,
        reason: str | None = None,
    ) -> AlarmEvent:
        ev = AlarmEvent(
            event_seq=len(self._events) + 1,
            timestamp_s=float(timestamp_s),
            alarm_id=rt.config.alarm_id,
            tag_id=rt.config.tag_id,
            equipment_id=rt.config.equipment_id,
            console_id=rt.config.console_id,
            priority=rt.config.priority,
            direction=rt.config.direction,
            event_type=event_type,
            from_state=from_state,
            to_state=to_state,
            value=value,
            setpoint=rt.config.setpoint,
            operator_id=operator_id,
            reason=reason,
        )
        self._events.append(ev)
        return ev

    def process_sample(
        self,
        tag_id: str,
        timestamp_s: float,
        value: float,
        quality_code: str = "0x00000000",
    ) -> list[AlarmEvent]:
        """Evaluate all ISA-18.2 alarms attached to `tag_id` at monotonic `timestamp_s`."""
        ts = float(timestamp_s)
        prev_ts = self._last_ts_by_tag.get(tag_id)
        if prev_ts is not None and ts < prev_ts:
            raise ValueError(f"Non-monotonic alarm timestamp on {tag_id}: {ts} < {prev_ts}")
        self._last_ts_by_tag[tag_id] = ts

        emitted: list[AlarmEvent] = []
        # Bad quality freezes alarm state transitions (no false process alarms on failed transmitter)
        if quality_code == "0x80000000":
            return emitted

        for aid in self._by_tag.get(tag_id, ()):
            rt = self._rt[aid]
            rt.last_value = float(value)

            # Check automatic shelve expiration
            if rt.state == STATE_SHELVED and rt.shelved_until_s is not None and ts >= rt.shelved_until_s:
                prev_st = rt.state
                rt.shelved_until_s = None
                rt.state = STATE_UNACK_ACTIVE if rt.condition_active else STATE_NORMAL
                if rt.state == STATE_UNACK_ACTIVE:
                    rt.activated_at_s = ts
                    rt.activation_count += 1
                emitted.append(self._emit(rt, ts, "UNSHELVED", prev_st, rt.state, value=value, reason="SHELVE_EXPIRED"))

            if rt.state in (STATE_SHELVED, STATE_SUPPRESSED):
                # Track underlying process condition quietly without annunciating while shelved/suppressed
                if not rt.condition_active and rt.config.is_violated(value):
                    if rt.violation_started_s is None:
                        rt.violation_started_s = ts
                    if ts - rt.violation_started_s >= rt.config.on_delay_seconds:
                        rt.condition_active = True
                        rt.clear_started_s = None
                elif rt.condition_active and rt.config.is_cleared(value):
                    if rt.clear_started_s is None:
                        rt.clear_started_s = ts
                    if ts - rt.clear_started_s >= rt.config.off_delay_seconds:
                        rt.condition_active = False
                        rt.violation_started_s = None
                else:
                    if not rt.condition_active:
                        rt.violation_started_s = None
                    else:
                        rt.clear_started_s = None
                continue

            # Normal or active ISA-18.2 transitions
            if not rt.condition_active:
                if rt.config.is_violated(value):
                    if rt.violation_started_s is None:
                        rt.violation_started_s = ts
                    if ts - rt.violation_started_s >= rt.config.on_delay_seconds:
                        prev_st = rt.state
                        rt.condition_active = True
                        rt.clear_started_s = None
                        rt.activated_at_s = ts
                        rt.activation_count += 1
                        rt.state = STATE_UNACK_ACTIVE
                        emitted.append(self._emit(rt, ts, "ACTIVATED", prev_st, rt.state, value=value))
                else:
                    rt.violation_started_s = None
            else:
                if rt.config.is_cleared(value):
                    if rt.clear_started_s is None:
                        rt.clear_started_s = ts
                    if ts - rt.clear_started_s >= rt.config.off_delay_seconds:
                        prev_st = rt.state
                        rt.condition_active = False
                        rt.violation_started_s = None
                        if rt.state == STATE_ACK_ACTIVE:
                            rt.state = STATE_NORMAL
                            rt.activated_at_s = None
                            emitted.append(self._emit(rt, ts, "CLEARED", prev_st, rt.state, value=value))
                        elif rt.state == STATE_UNACK_ACTIVE:
                            rt.state = STATE_RTN_UNACK
                            emitted.append(self._emit(rt, ts, "RTN", prev_st, rt.state, value=value))
                else:
                    rt.clear_started_s = None

        return emitted

    def acknowledge(self, alarm_id: str, operator_id: str, timestamp_s: float) -> AlarmEvent | None:
        rt = self._rt[alarm_id]
        prev_st = rt.state
        if prev_st == STATE_UNACK_ACTIVE:
            rt.state = STATE_ACK_ACTIVE
            return self._emit(rt, timestamp_s, "ACKNOWLEDGED", prev_st, rt.state, value=rt.last_value, operator_id=operator_id)
        if prev_st == STATE_RTN_UNACK:
            rt.state = STATE_NORMAL
            rt.activated_at_s = None
            return self._emit(rt, timestamp_s, "ACKNOWLEDGED", prev_st, rt.state, value=rt.last_value, operator_id=operator_id)
        return None

    def shelve(
        self,
        alarm_id: str,
        operator_id: str,
        timestamp_s: float,
        duration_seconds: float,
        reason: str = "OPERATOR_SHELVE",
    ) -> AlarmEvent:
        if duration_seconds <= 0.0:
            raise ValueError("Shelve duration must be > 0 seconds")
        rt = self._rt[alarm_id]
        prev_st = rt.state
        rt.state = STATE_SHELVED
        rt.shelved_until_s = float(timestamp_s) + float(duration_seconds)
        return self._emit(rt, timestamp_s, "SHELVED", prev_st, rt.state, value=rt.last_value, operator_id=operator_id, reason=reason)

    def unshelve(self, alarm_id: str, operator_id: str, timestamp_s: float) -> AlarmEvent | None:
        rt = self._rt[alarm_id]
        if rt.state != STATE_SHELVED:
            return None
        prev_st = rt.state
        rt.shelved_until_s = None
        rt.state = STATE_UNACK_ACTIVE if rt.condition_active else STATE_NORMAL
        if rt.state == STATE_UNACK_ACTIVE:
            rt.activated_at_s = float(timestamp_s)
            rt.activation_count += 1
        return self._emit(rt, timestamp_s, "UNSHELVED", prev_st, rt.state, value=rt.last_value, operator_id=operator_id)

    def suppress(self, alarm_id: str, operator_id: str, timestamp_s: float, reason: str = "OUT_OF_SERVICE") -> AlarmEvent:
        rt = self._rt[alarm_id]
        prev_st = rt.state
        rt.state = STATE_SUPPRESSED
        rt.shelved_until_s = None
        return self._emit(rt, timestamp_s, "SUPPRESSED", prev_st, rt.state, value=rt.last_value, operator_id=operator_id, reason=reason)

    def unsuppress(self, alarm_id: str, operator_id: str, timestamp_s: float) -> AlarmEvent | None:
        rt = self._rt[alarm_id]
        if rt.state != STATE_SUPPRESSED:
            return None
        prev_st = rt.state
        rt.state = STATE_UNACK_ACTIVE if rt.condition_active else STATE_NORMAL
        return self._emit(rt, timestamp_s, "UNSUPPRESSED", prev_st, rt.state, value=rt.last_value, operator_id=operator_id)

    def evaluate_isa182_kpis(self, start_s: float, end_s: float) -> dict[str, Any]:
        """Compute ISA-18.2 E2, E3, and E4 metrics over `[start_s, end_s]`."""
        duration_s = max(1.0, float(end_s) - float(start_s))
        duration_days = duration_s / 86400.0
        consoles = sorted({c.console_id for c in self._configs.values()})

        activations = [
            e for e in self._events if e.event_type == "ACTIVATED" and start_s <= e.timestamp_s <= end_s
        ]

        # E2: Mean alarms per console per day
        per_console_counts = {cid: 0 for cid in consoles}
        per_console_ts: dict[str, list[float]] = {cid: [] for cid in consoles}
        for ev in activations:
            per_console_counts[ev.console_id] = per_console_counts.get(ev.console_id, 0) + 1
            per_console_ts.setdefault(ev.console_id, []).append(ev.timestamp_s)

        per_console_daily = {
            cid: round(cnt / duration_days, 3) for cid, cnt in per_console_counts.items()
        }
        mean_alarms_per_console_per_day = (
            sum(per_console_daily.values()) / max(1, len(per_console_daily))
        )

        # E3a: Flood detection (> 10 activations in 10 min starts flood; < 5 ends flood)
        flood_episodes: list[dict[str, Any]] = []
        total_flood_seconds = 0.0
        for cid, ts_list in per_console_ts.items():
            eps = detect_isa182_floods(ts_list, console_id=cid, end_s=end_s)
            flood_episodes.extend(eps)
            total_flood_seconds += sum(ep["duration_seconds"] for ep in eps)
        pct_time_in_flood = 100.0 * total_flood_seconds / (duration_s * max(1, len(consoles)))

        # E3b: Standing alarms (> 24 h active at end_s)
        standing_alarm_ids = sorted(
            aid
            for aid, rt in self._rt.items()
            if rt.condition_active and rt.activated_at_s is not None and (end_s - rt.activated_at_s) > 86400.0
        )

        # E3c: Chattering alarms (>= 3 activations of same alarm_id in any 60 s window)
        chattering_alarm_ids: list[str] = []
        by_alarm_ts: dict[str, list[float]] = {}
        for ev in activations:
            by_alarm_ts.setdefault(ev.alarm_id, []).append(ev.timestamp_s)
        for aid, ts_list in sorted(by_alarm_ts.items()):
            win: deque[float] = deque()
            is_chatter = False
            for t in sorted(ts_list):
                win.append(t)
                while win and (t - win[0]) > 60.0:
                    win.popleft()
                if len(win) >= 3:
                    is_chatter = True
                    break
            if is_chatter:
                chattering_alarm_ids.append(aid)

        # E4: Configured priority mix vs 80/15/5% within +/- 5 pp
        total_cfg = max(1, len(self._configs))
        cfg_counts = {"LOW": 0, "MEDIUM": 0, "HIGH": 0}
        for cfg in self._configs.values():
            cfg_counts[cfg.priority] += 1
        cfg_pct = {k: round(100.0 * v / total_cfg, 2) for k, v in cfg_counts.items()}
        e4_passed = (
            abs(cfg_pct["LOW"] - 80.0) <= 5.0
            and abs(cfg_pct["MEDIUM"] - 15.0) <= 5.0
            and abs(cfg_pct["HIGH"] - 5.0) <= 5.0
        )

        return {
            "duration_days": round(duration_days, 4),
            "total_activations": len(activations),
            "per_console_alarms_per_day": per_console_daily,
            "mean_alarms_per_console_per_day": round(mean_alarms_per_console_per_day, 3),
            "e2_under_150_per_console_day": all(v <= 150.0 for v in per_console_daily.values()),
            "standing_alarm_ids": standing_alarm_ids,
            "standing_alarm_count": len(standing_alarm_ids),
            "chattering_alarm_ids": chattering_alarm_ids,
            "chattering_alarm_count": len(chattering_alarm_ids),
            "flood_episodes": flood_episodes,
            "flood_episode_count": len(flood_episodes),
            "pct_time_in_flood": round(pct_time_in_flood, 4),
            "configured_priority_pct": cfg_pct,
            "e4_priority_mix_passed": e4_passed,
        }


def detect_isa182_floods(
    activation_timestamps_s: Sequence[float],
    console_id: str,
    end_s: float | None = None,
    window_seconds: float = 600.0,
    start_threshold_exclusive: int = 10,
    end_threshold_exclusive: int = 5,
) -> list[dict[str, Any]]:
    """Detect ISA-18.2 alarm floods: starts when > 10 alarms / 10 min, ends when < 5 alarms / 10 min."""
    ts = sorted(float(t) for t in activation_timestamps_s)
    if not ts:
        return []

    episodes: list[dict[str, Any]] = []
    in_flood = False
    flood_start = 0.0
    peak_rate = 0

    # Evaluate sliding 10-minute counts at every activation timestamp and at candidate window-expiry points
    check_times = sorted(set(ts + [t + window_seconds + 1e-6 for t in ts]))
    if end_s is not None:
        check_times = [t for t in check_times if t <= end_s + 1e-6]
        if not check_times or check_times[-1] < end_s:
            check_times.append(float(end_s))

    left = 0
    right = 0
    n = len(ts)
    for t_now in check_times:
        while right < n and ts[right] <= t_now + 1e-9:
            right += 1
        while left < right and ts[left] < t_now - window_seconds - 1e-9:
            left += 1
        count_in_win = right - left
        if not in_flood and count_in_win > start_threshold_exclusive:
            in_flood = True
            flood_start = t_now
            peak_rate = count_in_win
        elif in_flood:
            peak_rate = max(peak_rate, count_in_win)
            if count_in_win < end_threshold_exclusive:
                episodes.append(
                    {
                        "console_id": console_id,
                        "start_s": round(flood_start, 3),
                        "end_s": round(t_now, 3),
                        "duration_seconds": round(max(0.0, t_now - flood_start), 3),
                        "peak_alarms_per_10min": int(peak_rate),
                    }
                )
                in_flood = False
                peak_rate = 0

    if in_flood:
        final_t = float(end_s) if end_s is not None else ts[-1]
        episodes.append(
            {
                "console_id": console_id,
                "start_s": round(flood_start, 3),
                "end_s": round(max(flood_start, final_t), 3),
                "duration_seconds": round(max(0.0, final_t - flood_start), 3),
                "peak_alarms_per_10min": int(peak_rate),
            }
        )
    return episodes
