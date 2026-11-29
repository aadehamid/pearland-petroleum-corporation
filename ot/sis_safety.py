#!/usr/bin/env python3
"""Isolated IEC 61511 Safety Instrumented System (SIS) & IEC 62881 Cause-and-Effect Matrix (WM-1d, PO-14).

Observable-only runtime OT module: NEVER imports or references hidden realism priors.
Implements:
- Independent 2oo3 safety voting with explicit degraded-voting policy
  (`DEGRADE_TO_1OO2_ON_SINGLE_BAD_TRIP_ON_TWO_BAD`).
- Non-finite (`NaN`, `+/-inf`) transmitter readings are unconditionally treated as BAD
  (fail-safe per ADR-0072 Condition 14.1).
- IEC 62881 Cause-and-Effect Matrix totality and non-contradiction validator (`resolve_effects`).
- Caller-declared simulation boundary for BPCS isolation (ADR-0072 Condition 14.4): in this
  in-process simulation, callers identify their control layer (`actor_layer`); any caller other
  than `SIS_AUTHORIZED_OPERATOR` is rejected with `SisIsolationError` and logged.
- Latching trip/reset/restart state machine (`NORMAL -> TRIPPED_LATCHED -> READY_FOR_RESTART -> NORMAL`)
  requiring cause clearance plus authorized SIS operator reset and explicit restart confirmation.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Sequence


SIS_NORMAL = "NORMAL"
SIS_TRIPPED_LATCHED = "TRIPPED_LATCHED"
SIS_READY_FOR_RESTART = "READY_FOR_RESTART"

DEGRADED_POLICY_1OO2_THEN_TRIP = "DEGRADE_TO_1OO2_ON_SINGLE_BAD_TRIP_ON_TWO_BAD"


class SisIsolationError(PermissionError):
    """Raised whenever BPCS or an unauthorized actor attempts to reset or restart SIS state."""


class CauseAndEffectError(ValueError):
    """Raised when an IEC 62881 Cause-and-Effect matrix is incomplete or contradictory."""


@dataclass(frozen=True)
class SafetyChannelReading:
    """Single independent SIS field transmitter reading (isolated from BPCS transmitters)."""

    channel_id: str  # CH1 | CH2 | CH3
    value: float
    is_bad: bool = False


@dataclass(frozen=True)
class SifConfig:
    """Observable IEC 61511 Safety Instrumented Function specification."""

    sif_id: str
    unit_id: str
    voting: str  # "2oo3"
    direction: str  # HIHI | LOLO
    trip_setpoint: float
    unit: str
    final_element: str
    safe_state: str
    max_response_steps: int = 2
    degraded_voting_policy: str = DEGRADED_POLICY_1OO2_THEN_TRIP
    provenance_class: str = "SCENARIO_ASSUMPTION"

    def __post_init__(self) -> None:
        if self.voting != "2oo3":
            raise ValueError(f"Only 2oo3 voting is supported in Refinery A SIS, got {self.voting!r}")
        if self.direction not in ("HIHI", "LOLO"):
            raise ValueError(f"Unsupported SIF direction {self.direction!r} on {self.sif_id}")
        if self.max_response_steps < 1:
            raise ValueError(f"max_response_steps must be >= 1 on {self.sif_id}")
        if self.degraded_voting_policy != DEGRADED_POLICY_1OO2_THEN_TRIP:
            raise ValueError(f"Unsupported degraded voting policy: {self.degraded_voting_policy!r}")

    def channel_violated(self, value: float) -> bool:
        if not math.isfinite(float(value)):
            return False
        if self.direction == "HIHI":
            return value >= self.trip_setpoint
        return value <= self.trip_setpoint


DEFAULT_REFINERY_A_SIF_CONFIGS: tuple[SifConfig, ...] = (
    SifConfig(
        sif_id="SIF-FCC-REGEN-HIHI",
        unit_id="4A",
        voting="2oo3",
        direction="HIHI",
        trip_setpoint=755.0,
        unit="degC",
        final_element="XV-4001-FEED-CUT",
        safe_state="CLOSED_FEED_AND_MIN_AIR",
        max_response_steps=2,
    ),
    SifConfig(
        sif_id="SIF-FCC-SVDP-LOLO",
        unit_id="4A",
        voting="2oo3",
        direction="LOLO",
        trip_setpoint=2.0,
        unit="psi",
        final_element="XV-4002-RCSV-SHUT",
        safe_state="SLIDE_VALVE_CLOSED_FLOW_REVERSAL_BLOCKED",
        max_response_steps=1,
    ),
    SifConfig(
        sif_id="SIF-HCU-BED-HIHI",
        unit_id="4B",
        voting="2oo3",
        direction="HIHI",
        trip_setpoint=430.0,
        unit="degC",
        final_element="XV-4101-DEPRESSURE-QUENCH",
        safe_state="EMERGENCY_QUENCH_AND_FEED_TRIP",
        max_response_steps=2,
    ),
    SifConfig(
        sif_id="SIF-FCC-WGC-HIHI",
        unit_id="4A",
        voting="2oo3",
        direction="HIHI",
        trip_setpoint=3.6,
        unit="barg",
        final_element="XV-4003-WGC-TRIP",
        safe_state="COMPRESSOR_TRIP_AND_FLARE_RELIEF",
        max_response_steps=1,
    ),
)


def evaluate_2oo3_vote(
    violated: tuple[bool, bool, bool],
    bad: tuple[bool, bool, bool],
    policy: str = DEGRADED_POLICY_1OO2_THEN_TRIP,
) -> tuple[bool, str]:
    """Pure 2oo3 degraded voter matching IEC 61511 and PO-14 formal Z3/Quint proofs.

    Returns `(trip_active, vote_mode)`:
    - 0 bad channels: `2oo3` -> trip iff >= 2 channels violated
    - 1 bad channel:  `1oo2_DEGRADED` -> trip iff >= 1 healthy channel violated
    - >= 2 bad:       `FAIL_SAFE_2BAD` -> trip immediately (`True`)
    """
    if policy != DEGRADED_POLICY_1OO2_THEN_TRIP:
        raise ValueError(f"Unsupported degraded voting policy: {policy!r}")
    bad_count = sum(1 for b in bad if b)
    if bad_count >= 2:
        return True, "FAIL_SAFE_2BAD"
    healthy_violations = sum(1 for v, b in zip(violated, bad) if (not b) and v)
    if bad_count == 1:
        return (healthy_violations >= 1), "1oo2_DEGRADED"
    return (healthy_violations >= 2), "2oo3"


class CauseAndEffectMatrix:
    """IEC 62881 Cause-and-Effect Matrix with totality and non-contradiction checks."""

    def __init__(self, sif_configs: Sequence[SifConfig]) -> None:
        if not sif_configs:
            raise CauseAndEffectError("Cause-and-Effect matrix cannot be empty")
        self.by_cause: dict[str, SifConfig] = {}
        self.final_element_safe_state: dict[str, str] = {}
        for cfg in sif_configs:
            if cfg.sif_id in self.by_cause:
                raise CauseAndEffectError(f"Duplicate cause sif_id {cfg.sif_id!r}")
            if not cfg.final_element or not cfg.safe_state:
                raise CauseAndEffectError(f"Incomplete effect mapping on {cfg.sif_id!r}")
            prev_safe = self.final_element_safe_state.get(cfg.final_element)
            if prev_safe is not None and prev_safe != cfg.safe_state:
                raise CauseAndEffectError(
                    f"Contradictory safe states on final element {cfg.final_element!r}: "
                    f"{prev_safe!r} vs {cfg.safe_state!r}"
                )
            self.by_cause[cfg.sif_id] = cfg
            self.final_element_safe_state[cfg.final_element] = cfg.safe_state

    def resolve_effects(self, active_safe_sif_ids: Sequence[str]) -> dict[str, str]:
        """Map active latched/resetting SIF causes to final-element commands."""
        commands: dict[str, str] = {fe: "RUN_NORMAL" for fe in self.final_element_safe_state}
        for sid in active_safe_sif_ids:
            if sid not in self.by_cause:
                raise CauseAndEffectError(f"Unknown SIF cause {sid!r}")
            cfg = self.by_cause[sid]
            commands[cfg.final_element] = cfg.safe_state
        return commands


@dataclass
class _SifRuntime:
    config: SifConfig
    state: str = SIS_NORMAL
    cause_active: bool = False
    vote_mode: str = "2oo3"
    trip_count: int = 0
    last_trip_step: int | None = None


class IsolatedSafetyInstrumentedSystem:
    """Isolated IEC 61511 SIS runtime enforcing PO-14 safety and caller-declared BPCS isolation."""

    def __init__(self, sif_configs: Sequence[SifConfig] = DEFAULT_REFINERY_A_SIF_CONFIGS) -> None:
        self.matrix = CauseAndEffectMatrix(sif_configs)
        self._rt: dict[str, _SifRuntime] = {
            cfg.sif_id: _SifRuntime(config=cfg) for cfg in sif_configs
        }
        self._step_counter = 0
        self._audit_log: list[dict[str, Any]] = []

    @property
    def audit_log(self) -> list[dict[str, Any]]:
        return list(self._audit_log)

    def _active_safe_sifs(self) -> list[str]:
        return [
            sid
            for sid, rt in self._rt.items()
            if rt.state in (SIS_TRIPPED_LATCHED, SIS_READY_FOR_RESTART)
        ]

    def resolve_final_elements(self) -> dict[str, str]:
        """Resolve unified final-element commands through the IEC 62881 Cause-and-Effect matrix."""
        return self.matrix.resolve_effects(self._active_safe_sifs())

    def get_status(self) -> list[dict[str, Any]]:
        """Read-only observable SIS status view (safe for BPCS/UI read-only display)."""
        fe_commands = self.resolve_final_elements()
        out: list[dict[str, Any]] = []
        for sid, rt in sorted(self._rt.items()):
            out.append(
                {
                    "sif_id": sid,
                    "unit_id": rt.config.unit_id,
                    "voting": rt.config.voting,
                    "direction": rt.config.direction,
                    "trip_setpoint": rt.config.trip_setpoint,
                    "unit": rt.config.unit,
                    "final_element": rt.config.final_element,
                    "safe_state": rt.config.safe_state,
                    "state": rt.state,
                    "cause_active": rt.cause_active,
                    "vote_mode": rt.vote_mode,
                    "final_element_command": fe_commands[rt.config.final_element],
                    "trip_count": rt.trip_count,
                    "provenance_class": rt.config.provenance_class,
                }
            )
        return out

    def evaluate_sif(
        self,
        sif_id: str,
        readings: Sequence[SafetyChannelReading],
        step_index: int | None = None,
    ) -> dict[str, Any]:
        """Scan 3 independent safety channels for `sif_id` and execute latching trip if voted."""
        if len(readings) != 3:
            raise ValueError(f"SIF {sif_id} requires exactly 3 independent safety channels, got {len(readings)}")
        if len({r.channel_id for r in readings}) != 3:
            raise ValueError(f"SIF {sif_id} channel_ids must be distinct")

        rt = self._rt[sif_id]
        self._step_counter = int(step_index) if step_index is not None else (self._step_counter + 1)
        # Condition 14.1: non-finite (NaN / +/-inf) values unconditionally count as BAD
        bad = tuple(bool(r.is_bad) or (not math.isfinite(float(r.value))) for r in readings)
        violated = tuple(
            False if is_b else rt.config.channel_violated(float(r.value))
            for r, is_b in zip(readings, bad)
        )
        trip_voted, vote_mode = evaluate_2oo3_vote(violated, bad, policy=rt.config.degraded_voting_policy)

        rt.cause_active = trip_voted
        rt.vote_mode = vote_mode

        if trip_voted and rt.state != SIS_TRIPPED_LATCHED:
            rt.state = SIS_TRIPPED_LATCHED
            rt.trip_count += 1
            rt.last_trip_step = self._step_counter
            fe_cmd = self.resolve_final_elements()[rt.config.final_element]
            self._audit_log.append(
                {
                    "step": self._step_counter,
                    "sif_id": sif_id,
                    "event": "TRIP_LATCHED",
                    "vote_mode": vote_mode,
                    "final_element": rt.config.final_element,
                    "command": fe_cmd,
                }
            )

        fe_commands = self.resolve_final_elements()
        return {
            "sif_id": sif_id,
            "state": rt.state,
            "cause_active": rt.cause_active,
            "vote_mode": rt.vote_mode,
            "final_element_command": fe_commands[rt.config.final_element],
        }

    def attempt_write_or_reset(
        self,
        sif_id: str,
        actor_layer: str,
        actor_id: str,
        action: str,  # RESET | RESTART
    ) -> dict[str, Any]:
        """Controlled SIS reset/restart gate rejecting all non-SIS callers with SisIsolationError."""
        if actor_layer != "SIS_AUTHORIZED_OPERATOR":
            self._audit_log.append(
                {
                    "step": self._step_counter,
                    "sif_id": sif_id,
                    "event": "ISOLATION_DENIED",
                    "actor_layer": actor_layer,
                    "actor_id": actor_id,
                    "action": action,
                }
            )
            raise SisIsolationError(
                f"PO-14 violation blocked: actor_layer={actor_layer!r} ({actor_id}) cannot perform {action!r} on {sif_id}"
            )

        rt = self._rt[sif_id]
        if action == "RESET":
            if rt.state != SIS_TRIPPED_LATCHED:
                return {"accepted": False, "reason": "NOT_LATCHED", "state": rt.state}
            if rt.cause_active:
                self._audit_log.append(
                    {
                        "step": self._step_counter,
                        "sif_id": sif_id,
                        "event": "RESET_DENIED_CAUSE_ACTIVE",
                        "actor_id": actor_id,
                    }
                )
                return {"accepted": False, "reason": "CAUSE_STILL_ACTIVE", "state": rt.state}
            rt.state = SIS_READY_FOR_RESTART
            fe_cmd = self.resolve_final_elements()[rt.config.final_element]
            self._audit_log.append(
                {
                    "step": self._step_counter,
                    "sif_id": sif_id,
                    "event": "RESET_ACCEPTED",
                    "actor_id": actor_id,
                    "state": rt.state,
                }
            )
            return {"accepted": True, "state": rt.state, "final_element_command": fe_cmd}

        if action == "RESTART":
            if rt.state != SIS_READY_FOR_RESTART:
                return {"accepted": False, "reason": "NOT_READY_FOR_RESTART", "state": rt.state}
            rt.state = SIS_NORMAL
            fe_cmd = self.resolve_final_elements()[rt.config.final_element]
            self._audit_log.append(
                {
                    "step": self._step_counter,
                    "sif_id": sif_id,
                    "event": "RESTART_CONFIRMED",
                    "actor_id": actor_id,
                    "state": rt.state,
                }
            )
            return {"accepted": True, "state": rt.state, "final_element_command": fe_cmd}

        raise ValueError(f"Unsupported SIS action {action!r}")
