#!/usr/bin/env python3
"""Observable-Only Industrial Telemetry Service for PPC Workspace API (WM-1c, WM-1d, WM-2).

Strictly observable runtime module: depends exclusively on `ot/` modules and observable golden
fixtures (verified mechanically by AST import scans and `physical_graph.py`).

Serves four observable surfaces over the existing FastAPI workspace container (zero new containers):
1. SDT Historian Trend (`ot/sdt_historian.py`, C4 compression vs linear reconstruction).
2. ISA-18.2 Alarm Console (`ot/alarm_manager.py`, active + shelved alarms, RBAC-gated ack/shelve/unshelve).
3. Isolated IEC 61511 SIS Status (`ot/sis_safety.py`, strictly read-only 2oo3 voting status).
4. Observable Validation Summary (`fixtures/golden/wm1_level_e_validation_evidence.json` and
   `fixtures/golden/wm2_fcc_validation_evidence.json` when present).
"""
from __future__ import annotations

import json
import math
import threading
import time
from pathlib import Path
from typing import Any, Callable

from ot.alarm_manager import ISA182AlarmManager, STATE_SHELVED
from ot.sdt_historian import (
    QUALITY_GOOD,
    CompressionConfig,
    HistorianSample,
    TwoStageHistorianCompressor,
    reconstruct_linear,
    verify_sdt_bounds,
)
from ot.sis_safety import (
    DEFAULT_REFINERY_A_SIF_CONFIGS,
    DEGRADED_POLICY_1OO2_THEN_TRIP,
    IsolatedSafetyInstrumentedSystem,
    SafetyChannelReading,
)
from ot.v2_tag_contract import evaluate_e4_alarm_priority_mix, load_observable_ot_tags_v2

REPO_ROOT = Path(__file__).resolve().parents[1]

ALLOWED_ALARM_CONSOLE_ROLES: frozenset[str] = frozenset(
    {
        "Shift Supervisor",
        "Refinery Operations Manager",
        "VP Supply and Operations",
    }
)


def _ensure_alarm_operator_authorized(ctx: dict[str, Any]) -> str:
    """Enforce RBAC on ISA-18.2 alarm acknowledge/shelve/unshelve actions (agents and non-ops denied)."""
    if bool(ctx.get("is_agent", False)):
        raise PermissionError("AI agents cannot acknowledge, shelve, or unshelve ISA-18.2 plant alarms")
    roles = set(ctx.get("roles", ()))
    if not (roles & ALLOWED_ALARM_CONSOLE_ROLES):
        raise PermissionError(f"Role(s) {sorted(roles)} not authorized for ISA-18.2 alarm console actions")
    return str(ctx.get("username") or ctx.get("user_id") or "operator")


class ObservableTelemetryService:
    """Thread-safe observable telemetry facade backed exclusively by `ot/` and `fixtures/golden/`."""

    def __init__(
        self,
        repo_root: Path = REPO_ROOT,
        clock_seconds: Callable[[], float] | None = None,
    ) -> None:
        self._repo_root = Path(repo_root)
        self._lock = threading.RLock()
        self._clock_fn = clock_seconds or time.monotonic
        self._clock_origin = float(self._clock_fn())
        self._base_sim_s = 3600.0
        self._contract = load_observable_ot_tags_v2()
        self._tags_by_id: dict[str, dict[str, Any]] = {
            str(tag["tag_id"]): dict(tag) for tag in self._contract.get("tags", ())
        }
        self._e4_mix = evaluate_e4_alarm_priority_mix(self._contract)

        self._alarm_mgr = ISA182AlarmManager.from_v2_tag_contract(self._contract)
        self._shelved_meta: dict[str, dict[str, Any]] = {}
        self._seed_initial_observable_alarms()

        self._sis = IsolatedSafetyInstrumentedSystem(DEFAULT_REFINERY_A_SIF_CONFIGS)
        self._seed_nominal_sis_scans()

    def _now_s(self) -> float:
        elapsed = max(0.0, float(self._clock_fn()) - self._clock_origin)
        return self._base_sim_s + elapsed

    def _tick_alarms(self) -> float:
        now_s = self._now_s()
        self._alarm_mgr.tick(now_s)
        for aid in list(self._shelved_meta.keys()):
            if self._alarm_mgr.get_state(aid) != STATE_SHELVED:
                self._shelved_meta.pop(aid, None)
        return now_s

    def _seed_initial_observable_alarms(self) -> None:
        """Seed deterministic synthetic excursions so operators have active alarms to inspect/ack/shelve."""
        seeded = 0
        for tag in self._contract.get("tags", ()):
            alarms = tag.get("alarms") or []
            if not alarms:
                continue
            tag_id = str(tag["tag_id"])
            for alm in alarms:
                if seeded >= 4:
                    return
                direction = str(alm["direction"])
                sp = float(alm["setpoint"])
                on_delay = int(alm.get("on_delay_seconds", 0))
                excursion = sp + 1.5 if direction in ("HI", "HIHI") else sp - 1.5
                self._alarm_mgr.process_sample(tag_id, 1000.0, excursion, QUALITY_GOOD)
                self._alarm_mgr.process_sample(tag_id, 1000.0 + max(60.0, on_delay + 5.0), excursion, QUALITY_GOOD)
                seeded += 1
                break

    def _seed_nominal_sis_scans(self) -> None:
        """Scan healthy nominal 2oo3 field channels for every SIF (all NORMAL, no trip demanded)."""
        for idx, cfg in enumerate(DEFAULT_REFINERY_A_SIF_CONFIGS):
            nominal = cfg.trip_setpoint - 35.0 if cfg.direction == "HIHI" else cfg.trip_setpoint + 12.0
            readings = [
                SafetyChannelReading("CH1", nominal, is_bad=False),
                SafetyChannelReading("CH2", nominal + 0.1, is_bad=False),
                SafetyChannelReading("CH3", nominal - 0.1, is_bad=False),
            ]
            self._sis.evaluate_sif(cfg.sif_id, readings, step_index=idx)

    def get_sdt_trend(self, tag_id: str | None = None, horizon_minutes: int = 120) -> dict[str, Any]:
        """Return observable raw vs SDT-compressed and linearly reconstructed historian trend (C4)."""
        if horizon_minutes < 10 or horizon_minutes > 720:
            raise ValueError("horizon_minutes must be between 10 and 720")

        numeric_tags = [
            tid
            for tid, t in self._tags_by_id.items()
            if isinstance(t.get("eu_range"), list) and len(t["eu_range"]) == 2
        ]
        selected_id = tag_id or ("REFA.FCC.TI_4002.PV" if "REFA.FCC.TI_4002.PV" in self._tags_by_id else numeric_tags[0])
        if selected_id not in self._tags_by_id:
            raise KeyError(f"Unknown observable v2 tag_id: {selected_id!r}")

        tag = self._tags_by_id[selected_id]
        cfg = CompressionConfig.from_v2_tag(tag)
        mid = 0.5 * (cfg.eu_min + cfg.eu_max)
        amp = 0.08 * cfg.span

        raw_samples: list[HistorianSample] = []
        timestamps: list[float] = []
        for m in range(horizon_minutes + 1):
            t_s = float(m * 60)
            step = 0.04 * cfg.span if m >= horizon_minutes // 2 else 0.0
            val = mid + amp * math.sin(2.0 * math.pi * m / 55.0) + 0.025 * cfg.span * math.cos(2.0 * math.pi * m / 17.0) + step
            val = max(cfg.eu_min, min(cfg.eu_max, val))
            raw_samples.append(HistorianSample(tag_id=selected_id, t_seconds=t_s, value=round(val, 4), quality_code=QUALITY_GOOD))
            timestamps.append(t_s)

        compressor = TwoStageHistorianCompressor(cfg)
        archived, stats = compressor.compress(raw_samples)
        reconstructed = reconstruct_linear(archived, timestamps)
        c4_check = verify_sdt_bounds(raw_samples, archived, cfg.comp_dev_eu, cfg.comp_max_seconds)

        return {
            "provenance_class": "SYNTHETIC",
            "tag_id": selected_id,
            "description": str(tag.get("property") or selected_id),
            "unit": str(tag.get("native_unit") or ""),
            "eu_range": [cfg.eu_min, cfg.eu_max],
            "exception_dev_pct": cfg.exception_dev_pct,
            "comp_dev_pct": cfg.comp_dev_pct,
            "comp_dev_eu": round(cfg.comp_dev_eu, 6),
            "comp_max_seconds": cfg.comp_max_seconds,
            "horizon_minutes": horizon_minutes,
            "available_tags": numeric_tags[:24],
            "compression_stats": stats,
            "c4_verification": c4_check,
            "raw_points": [{"t_min": round(s.t_seconds / 60.0, 2), "value": s.value, "quality": s.quality_code} for s in raw_samples],
            "archived_points": [{"t_min": round(s.t_seconds / 60.0, 2), "value": s.value, "quality": s.quality_code} for s in archived],
            "reconstructed_points": [
                {"t_min": round(t_s / 60.0, 2), "value": round(v, 4)} for t_s, v in zip(timestamps, reconstructed)
            ],
        }

    def get_alarms(self) -> dict[str, Any]:
        """Return active + shelved ISA-18.2 alarms (expiring elapsed shelves via monotonic clock) and E4 mix."""
        with self._lock:
            self._tick_alarms()
            active = self._alarm_mgr.list_active()
            shelved = [
                {**meta, "state": self._alarm_mgr.get_state(aid)}
                for aid, meta in sorted(self._shelved_meta.items())
                if self._alarm_mgr.get_state(aid) == STATE_SHELVED
            ]
            recent_events = [
                {
                    "event_seq": ev.event_seq,
                    "timestamp_s": ev.timestamp_s,
                    "alarm_id": ev.alarm_id,
                    "tag_id": ev.tag_id,
                    "console_id": ev.console_id,
                    "priority": ev.priority,
                    "direction": ev.direction,
                    "event_type": ev.event_type,
                    "from_state": ev.from_state,
                    "to_state": ev.to_state,
                    "operator_id": ev.operator_id,
                    "reason": ev.reason,
                }
                for ev in self._alarm_mgr.events[-30:]
            ]
            return {
                "provenance_class": "SYNTHETIC",
                "active_count": len(active),
                "active_alarms": active,
                "shelved_count": len(shelved),
                "shelved_alarms": shelved,
                "recent_events": recent_events,
                "e4_priority_mix": self._e4_mix,
            }

    def acknowledge_alarm(self, alarm_id: str, *, ctx: dict[str, Any]) -> dict[str, Any]:
        """RBAC-protected ISA-18.2 alarm acknowledgment."""
        operator_id = _ensure_alarm_operator_authorized(ctx)
        with self._lock:
            now_s = self._tick_alarms()
            try:
                self._alarm_mgr.get_state(alarm_id)
            except KeyError as exc:
                raise KeyError(f"Unknown alarm_id: {alarm_id!r}") from exc
            ev = self._alarm_mgr.acknowledge(alarm_id, operator_id=operator_id, timestamp_s=now_s)
            return {
                "alarm_id": alarm_id,
                "acknowledged": ev is not None,
                "state": self._alarm_mgr.get_state(alarm_id),
                "operator_id": operator_id,
            }

    def shelve_alarm(
        self,
        alarm_id: str,
        *,
        ctx: dict[str, Any],
        duration_seconds: float = 1800.0,
        reason: str = "OPERATOR_SHELVE",
    ) -> dict[str, Any]:
        """RBAC-protected ISA-18.2 time-bounded alarm shelving (automatically expires after duration_seconds)."""
        operator_id = _ensure_alarm_operator_authorized(ctx)
        if not math.isfinite(duration_seconds) or duration_seconds < 60.0 or duration_seconds > 86400.0:
            raise ValueError("duration_seconds must be between 60 and 86400 seconds")
        with self._lock:
            now_s = self._tick_alarms()
            try:
                self._alarm_mgr.get_state(alarm_id)
            except KeyError as exc:
                raise KeyError(f"Unknown alarm_id: {alarm_id!r}") from exc
            ev = self._alarm_mgr.shelve(
                alarm_id,
                operator_id=operator_id,
                timestamp_s=now_s,
                duration_seconds=duration_seconds,
                reason=reason.strip() or "OPERATOR_SHELVE",
            )
            self._shelved_meta[alarm_id] = {
                "alarm_id": alarm_id,
                "tag_id": ev.tag_id,
                "priority": ev.priority,
                "direction": ev.direction,
                "operator_id": operator_id,
                "duration_seconds": duration_seconds,
                "reason": ev.reason,
            }
            return {
                "alarm_id": alarm_id,
                "shelved": True,
                "state": ev.to_state,
                "duration_seconds": duration_seconds,
                "operator_id": operator_id,
                "reason": ev.reason,
            }

    def unshelve_alarm(self, alarm_id: str, *, ctx: dict[str, Any]) -> dict[str, Any]:
        """RBAC-protected ISA-18.2 alarm unshelving so shelved alarms can return cleanly."""
        operator_id = _ensure_alarm_operator_authorized(ctx)
        with self._lock:
            now_s = self._tick_alarms()
            try:
                self._alarm_mgr.get_state(alarm_id)
            except KeyError as exc:
                raise KeyError(f"Unknown alarm_id: {alarm_id!r}") from exc
            ev = self._alarm_mgr.unshelve(alarm_id, operator_id=operator_id, timestamp_s=now_s)
            self._shelved_meta.pop(alarm_id, None)
            return {
                "alarm_id": alarm_id,
                "unshelved": ev is not None,
                "state": self._alarm_mgr.get_state(alarm_id),
                "operator_id": operator_id,
            }

    def get_sis_status(self) -> dict[str, Any]:
        """Strictly read-only isolated IEC 61511 SIS 2oo3 status (no BPCS/workspace write path)."""
        with self._lock:
            functions = self._sis.get_status()
            return {
                "provenance_class": "SCENARIO_ASSUMPTION",
                "isolation_policy": "READ_ONLY_BPCS_ISOLATED_IEC_61511",
                "degraded_voting_policy": DEGRADED_POLICY_1OO2_THEN_TRIP,
                "sif_count": len(functions),
                "functions": functions,
            }

    def get_validation_summary(self) -> dict[str, Any]:
        """Read-only summary of observable WM-1 and WM-2 golden validation evidence."""
        wm1_path = self._repo_root / "fixtures" / "golden" / "wm1_level_e_validation_evidence.json"
        wm2_path = self._repo_root / "fixtures" / "golden" / "wm2_fcc_validation_evidence.json"

        wm1_summary: dict[str, Any] = {"available": False}
        if wm1_path.exists():
            d1 = json.loads(wm1_path.read_text(encoding="utf-8"))
            le = d1.get("level_e_operational_realism", {})
            alm_e = le.get("e2_e3_e4_isa182_alarms", {})
            po_wm1 = d1.get("proof_obligations_wm1", {})
            wm1_summary = {
                "available": True,
                "work_package": d1.get("work_package"),
                "all_gates_passed": d1.get("all_wm1_gates_passed"),
                "e1_median_daily_imbalance_pct": le.get("e1_raw_plant_mass_imbalance", {}).get("median_daily_imbalance_pct"),
                "e3_e4_passed": bool(alm_e.get("e3_passed") and alm_e.get("e4_passed")),
                "e5_loop_health_passed": le.get("e5_control_loop_health", {}).get("passed"),
                "e6_lims_scatter_passed": le.get("e6_astm_lims_scatter", {}).get("passed"),
                "po14_sis_passed": po_wm1.get("PO-14", {}).get("runtime_smoke_passed"),
                "evidence_digest_sha256": d1.get("evidence_digest_sha256"),
            }

        wm2_summary: dict[str, Any] = {"available": False}
        if wm2_path.exists():
            d2 = json.loads(wm2_path.read_text(encoding="utf-8"))
            lc = d2.get("level_c_dynamic_step_and_speed", {})
            ld = d2.get("level_d_cep_fcc_benchmark", {})
            la = d2.get("level_a_numerical_assurance", {})
            wm2_summary = {
                "available": True,
                "work_package": d2.get("work_package"),
                "wm2_gate_status": d2.get("wm2_gate_status"),
                "ci_levels_ac_passed": d2.get("ci_levels_ac_passed"),
                "all_wm2_gates_strict_passed": d2.get("all_wm2_gates_strict_passed"),
                "c5_two_time_scale": {
                    "passed": lc.get("c5_passed"),
                    "tau_f_min": lc.get("tau_f_min"),
                    "tau_s_min": lc.get("tau_s_min"),
                    "amplification_A": lc.get("amplification_A"),
                    "r_squared": lc.get("r_squared"),
                },
                "c6_realtime_speedup": lc.get("c6_realtime_speedup"),
                "po17_structural_rank_sprank": la.get("po17_index1_jacobian", {}).get("structural_rank_sprank"),
                "d2_median_frac_within_0_5_decade": ld.get("d2_median_frac_within_0_5_decade"),
                "d2_median_max_decade_diff": ld.get("d2_median_max_decade_diff"),
                "d3_median_lr_auc": ld.get("d3_median_lr_auc"),
                "d3_median_gb_auc": ld.get("d3_median_gb_auc"),
                "d3_real_vs_real_control": ld.get("d3_real_vs_real_control"),
                "evidence_digest_sha256": d2.get("evidence_digest_sha256"),
            }

        return {
            "provenance_class": "DERIVED",
            "wm1_level_e": wm1_summary,
            "wm2_dynamic_fcc": wm2_summary,
        }
