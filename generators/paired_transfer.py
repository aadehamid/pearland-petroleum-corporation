#!/usr/bin/env python3
"""Atomic paired-side inventory transfer companion module (J13 / #134).

Wraps `RefineryWorldKernel`, `generators/equations.py`, and J12's
`gate_operation_on_edi_adoption` without modifying the `_MODEL`-hashed kernel
files. Top-level imports stay pure Python so CrossHair symbolic checks can
import and verify the contract helpers directly with zero numpy/hashlib/sqlite3
overhead.

Design guarantees:
- Both sides of every transfer (source, optional transit queue, loss, optional
  diversion sink, and destination) are validated before any clock advance or
  state mutation.
- On any failure (empty source, full destination, stopped unit, failed J08
  certification, failed EQ-03 hydraulics, missing/expired J12 EDI adoption,
  route absent from active EDI topology, invalid second-leg rate, idempotency
  conflict, or balance violation), the full pre-batch state (clock, transit
  queue, committed movements, route ledgers, element balances, and kernel
  checkpoint bytes) stays byte-identical.
- Mass and sulfur conservation satisfy V05 tolerance
  `1e-9 * max(1.0, throughput_kg)`, while `0.0 <= sulfur_kg <= mass_kg` is
  enforced strictly (exact `0.0` at `mass_kg == 0.0`).
"""
from __future__ import annotations

import base64
import copy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import math
from typing import Any, Mapping, Sequence


CROSSING_RULES = ("throttle", "divert", "block")
OPERATING_STATES = ("RUNNING", "STOPPED")
LEDGER_ACCOUNTS = ("source", "destination", "transit", "loss", "diversion")


# ----------------------------------------------------------------------------
# Pure validation and equality helpers (CrossHair-friendly)
# ----------------------------------------------------------------------------

def _is_finite_real(value: Any) -> bool:
    """Return True only for non-bool finite floats or ints exact in float64."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return abs(value) <= (1 << 53)
    if isinstance(value, float):
        return math.isfinite(value)
    return False


def _as_finite_float(value: Any, label: str) -> float:
    if not _is_finite_real(value):
        raise ValueError(f"{label} must be a non-bool finite real number, got {value!r}")
    return float(value)


def _require_nonblank_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{label} must be a non-empty, unpadded string")
    value.encode("utf-8")
    return value


def _parse_utc_iso(value: str, label: str) -> datetime:
    _require_nonblank_str(value, label)
    norm = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        dt = datetime.fromisoformat(norm)
    except ValueError as exc:
        raise ValueError(f"{label} must be a valid ISO-8601 UTC timestamp") from exc
    if dt.tzinfo is None or dt.utcoffset() != timedelta(0) or dt.fold:
        raise ValueError(f"{label} must be an unambiguous UTC timestamp")
    return dt.astimezone(timezone.utc)


def _canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _bindings_equal(left: Any, right: Any) -> bool:
    """Strict recursive equality distinguishing bool from int and key presence."""
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        if not (_is_finite_real(left) and _is_finite_real(right)):
            return False
        return float(left) == float(right)
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        if len(left) != len(right):
            return False
        for k, lv in left.items():
            if k not in right:
                return False
            if not _bindings_equal(lv, right[k]):
                return False
        return True
    if isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
        if len(left) != len(right):
            return False
        return all(_bindings_equal(a, b) for a, b in zip(left, right))
    return type(left) is type(right) and left == right


def _validate_json_mapping(mapping: Mapping[str, Any], label: str) -> dict[str, Any]:
    if not isinstance(mapping, Mapping):
        raise ValueError(f"{label} must be a mapping")
    out: dict[str, Any] = {}
    for k, v in mapping.items():
        key = _require_nonblank_str(k, f"{label} key")
        if key in out:
            raise ValueError(f"{label} contains colliding key {key!r}")
        if isinstance(v, float) and not math.isfinite(v):
            raise ValueError(f"{label}[{key!r}] must be finite")
        out[key] = copy.deepcopy(v)
    return out


# ----------------------------------------------------------------------------
# Pure CrossHair-friendly contract functions
# ----------------------------------------------------------------------------

def check_sulfur_bounds(mass_kg: float, sulfur_kg: float) -> bool:
    """Check `0.0 <= sulfur_kg <= mass_kg` strictly, with exact zero at zero mass."""
    if not _is_finite_real(mass_kg) or not _is_finite_real(sulfur_kg):
        return False
    m = float(mass_kg)
    s = float(sulfur_kg)
    if m < 0.0 or s < 0.0:
        return False
    if m == 0.0:
        return s == 0.0
    return s <= m


def check_route_conservation(
    opening_kg: float,
    receipts_kg: float,
    issues_kg: float,
    losses_kg: float,
    closing_kg: float,
    *,
    throughput_kg: float | None = None,
    label: str = "mass",
) -> dict[str, Any]:
    """Check `|(opening + receipts - issues - losses) - closing| <= 1e-9 * max(1.0, throughput_kg)`."""
    op = _as_finite_float(opening_kg, f"{label}.opening_kg")
    rc = _as_finite_float(receipts_kg, f"{label}.receipts_kg")
    iss = _as_finite_float(issues_kg, f"{label}.issues_kg")
    ls = _as_finite_float(losses_kg, f"{label}.losses_kg")
    cl = _as_finite_float(closing_kg, f"{label}.closing_kg")
    if throughput_kg is None:
        tp = abs(rc) + abs(iss) + abs(ls)
    else:
        tp = _as_finite_float(throughput_kg, f"{label}.throughput_kg")
        if tp < 0.0:
            raise ValueError(f"{label}.throughput_kg must be non-negative")
    expected_closing = op + rc - iss - ls
    residual = cl - expected_closing
    tol = 1e-9 * (tp if tp > 1.0 else 1.0)
    ok = abs(residual) <= tol
    return {
        "ok": ok,
        "label": label,
        "expected_closing_kg": expected_closing,
        "closing_kg": cl,
        "residual_kg": residual,
        "tolerance_kg": tol,
        "throughput_kg": tp,
    }


def compute_four_dispositions(
    opening_kg: float,
    min_kg: float,
    max_kg: float,
    inflow_kg_s: float,
    outflow_kg_s: float,
    loss_kg_s: float,
    dt_s: float,
    rule: str,
) -> dict[str, Any]:
    """Compute exact analytical crossing `t*` and all four inflow dispositions.

    Matches `generators.equations.step_tank_with_exact_crossing` analytically
    for `t*`, closing mass, accepted inflow/outflow, and loss, while splitting
    unaccepted inflow into `throttled_or_deferred_kg`, `diverted_kg`, and
    `blocked_kg`.
    """
    op = _as_finite_float(opening_kg, "opening_kg")
    lo = _as_finite_float(min_kg, "min_kg")
    hi = _as_finite_float(max_kg, "max_kg")
    q_in = _as_finite_float(inflow_kg_s, "inflow_kg_s")
    q_out = _as_finite_float(outflow_kg_s, "outflow_kg_s")
    q_loss = _as_finite_float(loss_kg_s, "loss_kg_s")
    dt = _as_finite_float(dt_s, "dt_s")

    if dt <= 0.0:
        raise ValueError("dt_s must be positive")
    if q_in < 0.0 or q_out < 0.0 or q_loss < 0.0:
        raise ValueError("Flow and loss rates must be non-negative")
    if lo < 0.0 or hi < lo:
        raise ValueError("Invalid tank bounds")
    if op < lo or op > hi:
        raise ValueError("opening_kg outside [min_kg, max_kg]")
    if rule not in CROSSING_RULES:
        raise ValueError(f"Unsupported crossing rule: {rule!r}")

    req_in = q_in * dt
    req_out = q_out * dt
    net_rate = q_in - q_out - q_loss
    unconstrained_end = op + net_rate * dt

    crossing_bound: str | None = None
    t_star: float | None = None

    if net_rate > 0.0 and unconstrained_end > hi:
        crossing_bound = "MAX"
        t_star = (hi - op) / net_rate
        if t_star < 0.0:
            t_star = 0.0
    elif net_rate < 0.0 and unconstrained_end < lo:
        crossing_bound = "MIN"
        t_star = (lo - op) / net_rate
        if t_star < 0.0:
            t_star = 0.0

    if crossing_bound is None or t_star is None:
        acc_in = req_in
        acc_out = req_out
        loss = q_loss * dt
        closing = unconstrained_end
        if closing < lo:
            closing = lo
        elif closing > hi:
            closing = hi
        residual = closing - (op + acc_in - acc_out - loss)
        return {
            "opening_kg": op,
            "closing_kg": closing,
            "accepted_kg": acc_in,
            "throttled_or_deferred_kg": 0.0,
            "diverted_kg": 0.0,
            "blocked_kg": 0.0,
            "accepted_outflow_kg": acc_out,
            "unaccepted_outflow_kg": 0.0,
            "blocked_outflow_kg": 0.0,
            "loss_kg": loss,
            "requested_inflow_kg": req_in,
            "requested_outflow_kg": req_out,
            "mass_residual_kg": residual,
            "crossing_occurred": False,
            "crossing_time_s": None,
            "crossing_bound": None,
            "rule_applied": "none",
        }

    dt_rem = dt - t_star
    in_1 = q_in * t_star
    out_1 = q_out * t_star
    loss_1 = q_loss * t_star

    throttled = 0.0
    diverted = 0.0
    blocked = 0.0
    blocked_out = 0.0
    unaccepted_out = 0.0

    if crossing_bound == "MAX":
        if rule == "block":
            in_2 = 0.0
            avail_drain = hi - lo if hi > lo else 0.0
            req_drain = (q_out + q_loss) * dt_rem
            scale = min(1.0, avail_drain / req_drain) if req_drain > 0.0 else 1.0
            out_2 = q_out * dt_rem * scale
            loss_2 = q_loss * dt_rem * scale
            blocked = q_in * dt_rem
            blocked_out = q_out * dt_rem - out_2
            unaccepted_out = blocked_out
            acc_in = in_1 + in_2
            acc_out = out_1 + out_2
            loss = loss_1 + loss_2
            closing = op + acc_in - acc_out - loss
        else:
            cap_in_rate = q_in if q_in < (q_out + q_loss) else (q_out + q_loss)
            in_2 = cap_in_rate * dt_rem
            out_2 = q_out * dt_rem
            loss_2 = q_loss * dt_rem
            excess_in = (q_in - cap_in_rate) * dt_rem
            if rule == "throttle":
                throttled = excess_in
            else:
                diverted = excess_in
            acc_in = in_1 + in_2
            acc_out = out_1 + out_2
            loss = loss_1 + loss_2
            closing = hi
    else:  # MIN bound
        eff_loss_rate = q_loss if q_loss < q_in else q_in
        if rule == "block":
            avail_fill = hi - lo if hi > lo else 0.0
            loss_2 = eff_loss_rate * dt_rem
            req_in_2 = q_in * dt_rem
            in_2 = req_in_2 if req_in_2 < (avail_fill + loss_2) else (avail_fill + loss_2)
            out_2 = 0.0
            blocked = req_in_2 - in_2
            blocked_out = q_out * dt_rem
            unaccepted_out = blocked_out
            acc_in = in_1 + in_2
            acc_out = out_1 + out_2
            loss = loss_1 + loss_2
            closing = op + acc_in - acc_out - loss
        else:
            cap_out_rate = (q_in - eff_loss_rate) if q_in > eff_loss_rate else 0.0
            in_2 = q_in * dt_rem
            out_2 = cap_out_rate * dt_rem
            loss_2 = eff_loss_rate * dt_rem
            unaccepted_out = (q_out - cap_out_rate) * dt_rem
            acc_in = in_1 + in_2
            acc_out = out_1 + out_2
            loss = loss_1 + loss_2
            closing = lo

    residual = closing - (op + acc_in - acc_out - loss)
    return {
        "opening_kg": op,
        "closing_kg": closing,
        "accepted_kg": acc_in,
        "throttled_or_deferred_kg": throttled,
        "diverted_kg": diverted,
        "blocked_kg": blocked,
        "accepted_outflow_kg": acc_out,
        "unaccepted_outflow_kg": unaccepted_out,
        "blocked_outflow_kg": blocked_out,
        "loss_kg": loss,
        "requested_inflow_kg": req_in,
        "requested_outflow_kg": req_out,
        "mass_residual_kg": residual,
        "crossing_occurred": True,
        "crossing_time_s": t_star,
        "crossing_bound": crossing_bound,
        "rule_applied": rule,
    }


def validate_leg_preconditions(
    *,
    movement_id: str,
    route_id: str,
    source_id: str,
    destination_id: str,
    requested_rate_kg_s: float,
    duration_s: float,
    sulfur_wt_frac: float,
    sg_60_60: float,
    transit_delay_s: float,
    loss_fraction: float,
    crossing_rule: str,
    operating_state: str,
    certification_passed: bool,
) -> list[str]:
    """Return all precondition rejection codes for a single transfer leg (empty list = valid)."""
    reasons: list[str] = []
    for label, val in (
        ("MOVEMENT_ID", movement_id),
        ("ROUTE_ID", route_id),
        ("SOURCE_ID", source_id),
        ("DESTINATION_ID", destination_id),
    ):
        if not isinstance(val, str) or not val or val != val.strip():
            reasons.append(f"INVALID_{label}")
    if (
        isinstance(source_id, str)
        and isinstance(destination_id, str)
        and source_id != ""
        and source_id == destination_id
    ):
        reasons.append("SELF_LOOP_ROUTE")
    if not _is_finite_real(requested_rate_kg_s) or float(requested_rate_kg_s) <= 0.0:
        reasons.append("INVALID_RATE")
    if not _is_finite_real(duration_s) or float(duration_s) <= 0.0:
        reasons.append("INVALID_DURATION")
    if operating_state != "RUNNING":
        reasons.append("UNIT_NOT_RUNNING")
    if not _is_finite_real(sulfur_wt_frac) or not (0.0 <= float(sulfur_wt_frac) <= 1.0):
        reasons.append("INVALID_SULFUR_FRAC")
    if not _is_finite_real(sg_60_60) or float(sg_60_60) <= 0.0:
        reasons.append("INVALID_SG")
    if not _is_finite_real(transit_delay_s) or float(transit_delay_s) < 0.0:
        reasons.append("INVALID_TRANSIT_DELAY")
    if not _is_finite_real(loss_fraction) or not (0.0 <= float(loss_fraction) < 1.0):
        reasons.append("INVALID_LOSS_FRACTION")
    if crossing_rule not in CROSSING_RULES:
        reasons.append("INVALID_CROSSING_RULE")
    if certification_passed is not True:
        reasons.append("CERTIFICATION_FAILED")
    return reasons


def classify_movement_idempotency(
    existing_binding: Mapping[str, Any] | None,
    incoming_binding: Mapping[str, Any],
) -> str:
    """Classify a movement ID delivery as `NEW`, `REPLAY`, or `CONFLICT`."""
    if existing_binding is None:
        return "NEW"
    if _bindings_equal(existing_binding, incoming_binding):
        return "REPLAY"
    return "CONFLICT"


# ----------------------------------------------------------------------------
# Strictly validated canonical dataclasses
# ----------------------------------------------------------------------------

@dataclass(frozen=True)
class BalancePair:
    mass_kg: float = 0.0
    sulfur_kg: float = 0.0

    def __post_init__(self) -> None:
        m = _as_finite_float(self.mass_kg, "BalancePair.mass_kg")
        s = _as_finite_float(self.sulfur_kg, "BalancePair.sulfur_kg")
        if m < 0.0 or s < 0.0:
            raise ValueError("BalancePair quantities must be non-negative")
        if m == 0.0 and s != 0.0:
            raise ValueError("BalancePair sulfur_kg must be 0.0 when mass_kg is 0.0")
        if s > m:
            raise ValueError("BalancePair sulfur_kg cannot exceed mass_kg")
        object.__setattr__(self, "mass_kg", m)
        object.__setattr__(self, "sulfur_kg", s)

    def add(self, mass_kg: float, sulfur_kg: float) -> "BalancePair":
        return BalancePair(self.mass_kg + mass_kg, self.sulfur_kg + sulfur_kg)

    def to_dict(self) -> dict[str, float]:
        return {"mass_kg": self.mass_kg, "sulfur_kg": self.sulfur_kg}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "BalancePair":
        if not isinstance(data, Mapping) or set(data.keys()) != {"mass_kg", "sulfur_kg"}:
            raise ValueError("BalancePair requires exact keys {'mass_kg', 'sulfur_kg'}")
        return cls(mass_kg=data["mass_kg"], sulfur_kg=data["sulfur_kg"])


@dataclass(frozen=True)
class RouteSpec:
    route_id: str
    source_id: str
    destination_id: str
    transit_delay_s: float = 0.0
    loss_fraction: float = 0.0
    diversion_sink_id: str | None = None
    allowed_grade: str = "ULSD"
    line_params: dict[str, float] | None = None

    def __post_init__(self) -> None:
        rid = _require_nonblank_str(self.route_id, "route_id")
        src = _require_nonblank_str(self.source_id, "source_id")
        dst = _require_nonblank_str(self.destination_id, "destination_id")
        if src == dst:
            raise ValueError(f"Route {rid!r} cannot be a self-loop on {src!r}")
        delay = _as_finite_float(self.transit_delay_s, "transit_delay_s")
        if delay < 0.0:
            raise ValueError("transit_delay_s must be >= 0.0")
        loss = _as_finite_float(self.loss_fraction, "loss_fraction")
        if not (0.0 <= loss < 1.0):
            raise ValueError("loss_fraction must be in [0.0, 1.0)")
        sink: str | None = None
        if self.diversion_sink_id is not None:
            sink = _require_nonblank_str(self.diversion_sink_id, "diversion_sink_id")
            if sink == src or sink == dst:
                raise ValueError("diversion_sink_id must differ from source_id and destination_id")
        grade = _require_nonblank_str(self.allowed_grade, "allowed_grade")
        lp: dict[str, float] | None = None
        if self.line_params is not None:
            if not isinstance(self.line_params, Mapping):
                raise ValueError("line_params must be a mapping")
            lp = {}
            for k, v in self.line_params.items():
                key = _require_nonblank_str(k, "line_params key")
                if key in lp:
                    raise ValueError(f"Duplicate line_params key {key!r}")
                lp[key] = _as_finite_float(v, f"line_params[{key!r}]")
        object.__setattr__(self, "route_id", rid)
        object.__setattr__(self, "source_id", src)
        object.__setattr__(self, "destination_id", dst)
        object.__setattr__(self, "transit_delay_s", delay)
        object.__setattr__(self, "loss_fraction", loss)
        object.__setattr__(self, "diversion_sink_id", sink)
        object.__setattr__(self, "allowed_grade", grade)
        object.__setattr__(self, "line_params", lp)

    def to_dict(self) -> dict[str, Any]:
        return {
            "route_id": self.route_id,
            "source_id": self.source_id,
            "destination_id": self.destination_id,
            "transit_delay_s": self.transit_delay_s,
            "loss_fraction": self.loss_fraction,
            "diversion_sink_id": self.diversion_sink_id,
            "allowed_grade": self.allowed_grade,
            "line_params": copy.deepcopy(self.line_params),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RouteSpec":
        if not isinstance(data, Mapping):
            raise ValueError("RouteSpec must be a mapping")
        return cls(
            route_id=data["route_id"],
            source_id=data["source_id"],
            destination_id=data["destination_id"],
            transit_delay_s=data.get("transit_delay_s", 0.0),
            loss_fraction=data.get("loss_fraction", 0.0),
            diversion_sink_id=data.get("diversion_sink_id"),
            allowed_grade=data.get("allowed_grade", "ULSD"),
            line_params=data.get("line_params"),
        )


@dataclass(frozen=True)
class TransferLeg:
    movement_id: str
    route_id: str
    requested_rate_kg_s: float
    duration_s: float
    sulfur_wt_frac: float
    sg_60_60: float
    crossing_rule: str = "block"
    operating_state: str = "RUNNING"
    certification_passed: bool = True
    certification_kwargs: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        mid = _require_nonblank_str(self.movement_id, "movement_id")
        rid = _require_nonblank_str(self.route_id, "route_id")
        rate = _as_finite_float(self.requested_rate_kg_s, "requested_rate_kg_s")
        dur = _as_finite_float(self.duration_s, "duration_s")
        sulf = _as_finite_float(self.sulfur_wt_frac, "sulfur_wt_frac")
        if not (0.0 <= sulf <= 1.0):
            raise ValueError("sulfur_wt_frac must be in [0.0, 1.0]")
        sg = _as_finite_float(self.sg_60_60, "sg_60_60")
        if sg <= 0.0:
            raise ValueError("sg_60_60 must be > 0.0")
        if self.crossing_rule not in CROSSING_RULES:
            raise ValueError(f"crossing_rule must be one of {CROSSING_RULES}")
        if self.operating_state not in OPERATING_STATES:
            raise ValueError(f"operating_state must be one of {OPERATING_STATES}")
        if type(self.certification_passed) is not bool:
            raise ValueError("certification_passed must be a strict bool")
        cert_kw: dict[str, Any] | None = None
        if self.certification_kwargs is not None:
            cert_kw = _validate_json_mapping(self.certification_kwargs, "certification_kwargs")
            # Ensure JSON serializability upfront.
            _canonical_json_bytes(cert_kw)
        object.__setattr__(self, "movement_id", mid)
        object.__setattr__(self, "route_id", rid)
        object.__setattr__(self, "requested_rate_kg_s", rate)
        object.__setattr__(self, "duration_s", dur)
        object.__setattr__(self, "sulfur_wt_frac", sulf)
        object.__setattr__(self, "sg_60_60", sg)
        object.__setattr__(self, "certification_kwargs", cert_kw)

    def to_dict(self) -> dict[str, Any]:
        return {
            "movement_id": self.movement_id,
            "route_id": self.route_id,
            "requested_rate_kg_s": self.requested_rate_kg_s,
            "duration_s": self.duration_s,
            "sulfur_wt_frac": self.sulfur_wt_frac,
            "sg_60_60": self.sg_60_60,
            "crossing_rule": self.crossing_rule,
            "operating_state": self.operating_state,
            "certification_passed": self.certification_passed,
            "certification_kwargs": copy.deepcopy(self.certification_kwargs),
        }


@dataclass(frozen=True)
class TransitEntry:
    movement_id: str
    route_id: str
    mass_kg: float
    sulfur_kg: float
    depart_time_utc: str
    arrive_time_utc: str

    def __post_init__(self) -> None:
        mid = _require_nonblank_str(self.movement_id, "movement_id")
        rid = _require_nonblank_str(self.route_id, "route_id")
        m = _as_finite_float(self.mass_kg, "TransitEntry.mass_kg")
        s = _as_finite_float(self.sulfur_kg, "TransitEntry.sulfur_kg")
        if m <= 0.0:
            raise ValueError("TransitEntry.mass_kg must be > 0.0")
        if not check_sulfur_bounds(m, s):
            raise ValueError("TransitEntry.sulfur_kg must satisfy 0.0 <= sulfur_kg <= mass_kg")
        t_dep = _parse_utc_iso(self.depart_time_utc, "depart_time_utc")
        t_arr = _parse_utc_iso(self.arrive_time_utc, "arrive_time_utc")
        if t_arr < t_dep:
            raise ValueError("TransitEntry arrive_time_utc cannot precede depart_time_utc")
        object.__setattr__(self, "movement_id", mid)
        object.__setattr__(self, "route_id", rid)
        object.__setattr__(self, "mass_kg", m)
        object.__setattr__(self, "sulfur_kg", s)
        object.__setattr__(self, "depart_time_utc", t_dep.isoformat())
        object.__setattr__(self, "arrive_time_utc", t_arr.isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "movement_id": self.movement_id,
            "route_id": self.route_id,
            "mass_kg": self.mass_kg,
            "sulfur_kg": self.sulfur_kg,
            "depart_time_utc": self.depart_time_utc,
            "arrive_time_utc": self.arrive_time_utc,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TransitEntry":
        if not isinstance(data, Mapping):
            raise ValueError("TransitEntry must be a mapping")
        return cls(
            movement_id=data["movement_id"],
            route_id=data["route_id"],
            mass_kg=data["mass_kg"],
            sulfur_kg=data["sulfur_kg"],
            depart_time_utc=data["depart_time_utc"],
            arrive_time_utc=data["arrive_time_utc"],
        )


@dataclass
class AccountLedger:
    opening: BalancePair = field(default_factory=BalancePair)
    receipts: BalancePair = field(default_factory=BalancePair)
    issues: BalancePair = field(default_factory=BalancePair)
    losses: BalancePair = field(default_factory=BalancePair)
    diverted: BalancePair = field(default_factory=BalancePair)
    blocked: BalancePair = field(default_factory=BalancePair)
    deferred_or_throttled: BalancePair = field(default_factory=BalancePair)
    transit_in: BalancePair = field(default_factory=BalancePair)
    transit_out: BalancePair = field(default_factory=BalancePair)
    closing: BalancePair = field(default_factory=BalancePair)

    def __post_init__(self) -> None:
        for fname in (
            "opening",
            "receipts",
            "issues",
            "losses",
            "diverted",
            "blocked",
            "deferred_or_throttled",
            "transit_in",
            "transit_out",
            "closing",
        ):
            val = getattr(self, fname)
            if type(val) is not BalancePair:
                raise ValueError(f"AccountLedger.{fname} must be a BalancePair")

    def to_dict(self) -> dict[str, dict[str, float]]:
        return {
            "opening": self.opening.to_dict(),
            "receipts": self.receipts.to_dict(),
            "issues": self.issues.to_dict(),
            "losses": self.losses.to_dict(),
            "diverted": self.diverted.to_dict(),
            "blocked": self.blocked.to_dict(),
            "deferred_or_throttled": self.deferred_or_throttled.to_dict(),
            "transit_in": self.transit_in.to_dict(),
            "transit_out": self.transit_out.to_dict(),
            "closing": self.closing.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "AccountLedger":
        expected = {
            "opening",
            "receipts",
            "issues",
            "losses",
            "diverted",
            "blocked",
            "deferred_or_throttled",
            "transit_in",
            "transit_out",
            "closing",
        }
        if not isinstance(data, Mapping) or set(data.keys()) != expected:
            raise ValueError("AccountLedger has unexpected or missing keys")
        return cls(**{k: BalancePair.from_dict(data[k]) for k in expected})


# ----------------------------------------------------------------------------
# State container + canonical checkpoint serialization
# ----------------------------------------------------------------------------

def _empty_route_ledgers(
    src_mass: float,
    src_sulfur: float,
    dst_mass: float,
    dst_sulfur: float,
    div_mass: float = 0.0,
    div_sulfur: float = 0.0,
) -> dict[str, AccountLedger]:
    return {
        "source": AccountLedger(
            opening=BalancePair(src_mass, src_sulfur),
            closing=BalancePair(src_mass, src_sulfur),
        ),
        "destination": AccountLedger(
            opening=BalancePair(dst_mass, dst_sulfur),
            closing=BalancePair(dst_mass, dst_sulfur),
        ),
        "transit": AccountLedger(),
        "loss": AccountLedger(),
        "diversion": AccountLedger(
            opening=BalancePair(div_mass, div_sulfur),
            closing=BalancePair(div_mass, div_sulfur),
        ),
    }


def _recompute_tank_ledger_closing(
    ledger: AccountLedger,
    *,
    mass_kg: float,
    sulfur_kg: float,
) -> None:
    ledger.closing = BalancePair(mass_kg, sulfur_kg)


class PairedTransferState:
    """Wrapper state combining `RefineryWorldKernel` with paired-transfer ledgers."""

    def __init__(
        self,
        kernel: Any,
        *,
        transit_queue: list[TransitEntry] | None = None,
        committed_movements: dict[str, dict[str, Any]] | None = None,
        route_ledgers: dict[str, dict[str, AccountLedger]] | None = None,
        element_balances: dict[str, float] | None = None,
        clock_utc: str | None = None,
        route_endpoints: dict[str, dict[str, str | None]] | None = None,
    ) -> None:
        self.kernel = kernel
        self.transit_queue: list[TransitEntry] = list(transit_queue) if transit_queue is not None else []
        self.committed_movements: dict[str, dict[str, Any]] = (
            copy.deepcopy(committed_movements) if committed_movements is not None else {}
        )
        self.route_ledgers: dict[str, dict[str, AccountLedger]] = (
            copy.deepcopy(route_ledgers) if route_ledgers is not None else {}
        )
        self.route_endpoints: dict[str, dict[str, str | None]] = (
            copy.deepcopy(route_endpoints) if route_endpoints is not None else {}
        )
        if element_balances is None:
            self.element_balances = {tid: 0.0 for tid in sorted(kernel.state.tanks)}
        else:
            eb: dict[str, float] = {}
            for tid, s_val in element_balances.items():
                key = _require_nonblank_str(tid, "element_balances tank_id")
                if key in eb:
                    raise ValueError(f"Duplicate element_balances key {key!r}")
                if key not in kernel.state.tanks:
                    raise ValueError(f"element_balances references unknown tank {key!r}")
                sf = _as_finite_float(s_val, f"element_balances[{key!r}]")
                if not check_sulfur_bounds(kernel.state.tanks[key].mass_kg, sf):
                    raise ValueError(f"element_balances[{key!r}] violates 0 <= sulfur <= mass")
                eb[key] = sf
            for tid in kernel.state.tanks:
                eb.setdefault(tid, 0.0)
            self.element_balances = eb
        raw_clock = clock_utc if clock_utc is not None else kernel.state.current_time_utc.isoformat()
        self.clock_utc: str = _parse_utc_iso(raw_clock, "clock_utc").isoformat()

    def _envelope_payload(self) -> dict[str, Any]:
        kernel_b64 = base64.b64encode(self.kernel.checkpoint_bytes()).decode("ascii")
        return {
            "schema": "ppc-paired-transfer/1",
            "kernel_checkpoint_b64": kernel_b64,
            "clock_utc": self.clock_utc,
            "transit_queue": [entry.to_dict() for entry in self.transit_queue],
            "committed_movements": copy.deepcopy(self.committed_movements),
            "route_ledgers": {
                rid: {acct: led.to_dict() for acct, led in sorted(accts.items())}
                for rid, accts in sorted(self.route_ledgers.items())
            },
            "route_endpoints": {
                rid: copy.deepcopy(meta) for rid, meta in sorted(self.route_endpoints.items())
            },
            "element_balances": {
                tid: float(val) for tid, val in sorted(self.element_balances.items())
            },
        }

    def to_checkpoint_bytes(self) -> bytes:
        import hashlib

        payload = self._envelope_payload()
        digest = hashlib.sha256(_canonical_json_bytes(payload)).hexdigest()
        envelope = {**payload, "envelope_digest": digest}
        return _canonical_json_bytes(envelope)

    @classmethod
    def from_checkpoint_bytes(
        cls,
        data: bytes,
        branch_id: str | None = None,
    ) -> "PairedTransferState":
        import hashlib
        from generators.world_kernel import RefineryWorldKernel

        if not isinstance(data, (bytes, bytearray)):
            raise ValueError("Checkpoint data must be bytes")
        raw = json.loads(data)
        if not isinstance(raw, dict) or raw.get("schema") != "ppc-paired-transfer/1":
            raise ValueError("Invalid paired transfer checkpoint schema")
        expected_digest = raw.pop("envelope_digest", None)
        if not isinstance(expected_digest, str):
            raise ValueError("Missing envelope_digest")
        actual_digest = hashlib.sha256(_canonical_json_bytes(raw)).hexdigest()
        if actual_digest != expected_digest:
            raise ValueError("Paired transfer checkpoint integrity violation")
        if _canonical_json_bytes({**raw, "envelope_digest": expected_digest}) != bytes(data):
            raise ValueError("Noncanonical paired transfer checkpoint bytes")

        kernel_bytes = base64.b64decode(raw["kernel_checkpoint_b64"].encode("ascii"), validate=True)
        kernel = RefineryWorldKernel.from_checkpoint_bytes(kernel_bytes, branch_id=branch_id)
        queue = [TransitEntry.from_dict(item) for item in raw["transit_queue"]]
        committed = raw["committed_movements"]
        if not isinstance(committed, dict):
            raise ValueError("committed_movements must be a dict")
        ledgers: dict[str, dict[str, AccountLedger]] = {}
        for rid, accts in raw["route_ledgers"].items():
            _require_nonblank_str(rid, "route_id")
            if not isinstance(accts, dict) or set(accts.keys()) != set(LEDGER_ACCOUNTS):
                raise ValueError(f"route_ledgers[{rid!r}] has unexpected accounts")
            ledgers[rid] = {acct: AccountLedger.from_dict(accts[acct]) for acct in LEDGER_ACCOUNTS}
        endpoints = raw.get("route_endpoints", {})
        if not isinstance(endpoints, dict):
            raise ValueError("route_endpoints must be a dict")
        return cls(
            kernel=kernel,
            transit_queue=queue,
            committed_movements=committed,
            route_ledgers=ledgers,
            element_balances=raw["element_balances"],
            clock_utc=raw["clock_utc"],
            route_endpoints=endpoints,
        )


def _restore_in_place(state: PairedTransferState, snap: dict[str, Any]) -> None:
    from generators.world_kernel import RefineryWorldKernel

    restored_kernel = RefineryWorldKernel.from_checkpoint_bytes(snap["kernel_bytes"])
    state.kernel.state = restored_kernel.state
    state.kernel.step_seconds = restored_kernel.step_seconds
    state.kernel.fixture_mode = restored_kernel.fixture_mode
    state.kernel._scheduled = restored_kernel._scheduled
    state.transit_queue = copy.deepcopy(snap["transit_queue"])
    state.committed_movements = copy.deepcopy(snap["committed_movements"])
    state.route_ledgers = copy.deepcopy(snap["route_ledgers"])
    state.route_endpoints = copy.deepcopy(snap["route_endpoints"])
    state.element_balances = copy.deepcopy(snap["element_balances"])
    state.clock_utc = snap["clock_utc"]


def _movement_binding(leg: TransferLeg, route: RouteSpec) -> dict[str, Any]:
    return {
        "movement_id": leg.movement_id,
        "route_id": leg.route_id,
        "source_id": route.source_id,
        "destination_id": route.destination_id,
        "requested_rate_kg_s": leg.requested_rate_kg_s,
        "duration_s": leg.duration_s,
        "sulfur_wt_frac": leg.sulfur_wt_frac,
        "sg_60_60": leg.sg_60_60,
        "crossing_rule": leg.crossing_rule,
        "operating_state": leg.operating_state,
        "certification_passed": leg.certification_passed,
        "certification_kwargs": copy.deepcopy(leg.certification_kwargs),
        "transit_delay_s": route.transit_delay_s,
        "loss_fraction": route.loss_fraction,
        "diversion_sink_id": route.diversion_sink_id,
        "allowed_grade": route.allowed_grade,
    }


def _ensure_route_ledger(
    state: PairedTransferState,
    route: RouteSpec,
) -> dict[str, AccountLedger]:
    if route.route_id not in state.route_ledgers:
        src = state.kernel.state.tanks[route.source_id]
        dst = state.kernel.state.tanks[route.destination_id]
        src_s = state.element_balances.get(route.source_id, 0.0)
        dst_s = state.element_balances.get(route.destination_id, 0.0)
        div_m = 0.0
        div_s = 0.0
        if route.diversion_sink_id is not None and route.diversion_sink_id in state.kernel.state.tanks:
            div_m = state.kernel.state.tanks[route.diversion_sink_id].mass_kg
            div_s = state.element_balances.get(route.diversion_sink_id, 0.0)
        state.route_ledgers[route.route_id] = _empty_route_ledgers(
            src.mass_kg, src_s, dst.mass_kg, dst_s, div_m, div_s
        )
        state.route_endpoints[route.route_id] = {
            "source_id": route.source_id,
            "destination_id": route.destination_id,
            "diversion_sink_id": route.diversion_sink_id,
        }
    return state.route_ledgers[route.route_id]


def _settle_arrivals(
    state: PairedTransferState,
    candidate_clock_dt: datetime,
    routes: Mapping[str, RouteSpec],
) -> tuple[list[dict[str, Any]], set[str], str | None, dict[str, Any]]:
    """Deliver transit entries with `arrive_time_utc <= candidate_clock_dt`.

    Returns `(arrivals, touched_routes, error_reason, error_details)`.
    """
    arrivals: list[dict[str, Any]] = []
    touched: set[str] = set()
    remaining: list[TransitEntry] = []

    for entry in state.transit_queue:
        t_arr = _parse_utc_iso(entry.arrive_time_utc, "arrive_time_utc")
        if t_arr > candidate_clock_dt:
            remaining.append(entry)
            continue

        route = routes.get(entry.route_id)
        if route is None:
            return [], touched, "UNKNOWN_ROUTE_FOR_ARRIVAL", {"route_id": entry.route_id, "movement_id": entry.movement_id}
        dst_id = route.destination_id
        if dst_id not in state.kernel.state.tanks:
            return [], touched, "UNKNOWN_DESTINATION_TANK", {"tank_id": dst_id, "movement_id": entry.movement_id}
        dst = state.kernel.state.tanks[dst_id]
        room = dst.max_mass_kg - dst.mass_kg
        ledgers = _ensure_route_ledger(state, route)
        touched.add(route.route_id)

        if entry.mass_kg <= room:
            dst_mass_new = dst.mass_kg + entry.mass_kg
            dst_sulf_new = state.element_balances.get(dst_id, 0.0) + entry.sulfur_kg
            if not check_sulfur_bounds(dst_mass_new, dst_sulf_new):
                return [], touched, "SULFUR_BALANCE_VIOLATION", {"tank_id": dst_id, "movement_id": entry.movement_id}
            dst.mass_kg = dst_mass_new
            state.element_balances[dst_id] = dst_sulf_new
            ledgers["transit"].issues = ledgers["transit"].issues.add(entry.mass_kg, entry.sulfur_kg)
            ledgers["transit"].transit_out = ledgers["transit"].transit_out.add(entry.mass_kg, entry.sulfur_kg)
            ledgers["transit"].closing = BalancePair(
                max(0.0, ledgers["transit"].closing.mass_kg - entry.mass_kg),
                max(0.0, ledgers["transit"].closing.sulfur_kg - entry.sulfur_kg),
            )
            if ledgers["transit"].closing.mass_kg == 0.0 and ledgers["transit"].closing.sulfur_kg != 0.0:
                ledgers["transit"].closing = BalancePair(0.0, 0.0)
            ledgers["destination"].receipts = ledgers["destination"].receipts.add(entry.mass_kg, entry.sulfur_kg)
            _recompute_tank_ledger_closing(ledgers["destination"], mass_kg=dst_mass_new, sulfur_kg=dst_sulf_new)
            arrivals.append({
                "movement_id": entry.movement_id,
                "route_id": entry.route_id,
                "destination_id": dst_id,
                "accepted_kg": entry.mass_kg,
                "diverted_kg": 0.0,
                "sulfur_kg": entry.sulfur_kg,
                "arrive_time_utc": entry.arrive_time_utc,
            })
        elif route.diversion_sink_id is not None and route.diversion_sink_id in state.kernel.state.tanks:
            accepted = max(0.0, room)
            frac = accepted / entry.mass_kg if entry.mass_kg > 0.0 else 0.0
            acc_sulf = entry.sulfur_kg * frac
            diverted = entry.mass_kg - accepted
            div_sulf = entry.sulfur_kg - acc_sulf
            sink_id = route.diversion_sink_id
            sink = state.kernel.state.tanks[sink_id]
            if diverted > sink.max_mass_kg - sink.mass_kg:
                return [], touched, "DIVERSION_SINK_FULL", {"tank_id": sink_id, "movement_id": entry.movement_id}
            dst_mass_new = dst.max_mass_kg
            dst_sulf_new = state.element_balances.get(dst_id, 0.0) + acc_sulf
            sink_mass_new = sink.mass_kg + diverted
            sink_sulf_new = state.element_balances.get(sink_id, 0.0) + div_sulf
            if not check_sulfur_bounds(dst_mass_new, dst_sulf_new) or not check_sulfur_bounds(sink_mass_new, sink_sulf_new):
                return [], touched, "SULFUR_BALANCE_VIOLATION", {"movement_id": entry.movement_id}
            dst.mass_kg = dst_mass_new
            sink.mass_kg = sink_mass_new
            state.element_balances[dst_id] = dst_sulf_new
            state.element_balances[sink_id] = sink_sulf_new
            ledgers["transit"].issues = ledgers["transit"].issues.add(entry.mass_kg, entry.sulfur_kg)
            ledgers["transit"].transit_out = ledgers["transit"].transit_out.add(entry.mass_kg, entry.sulfur_kg)
            ledgers["transit"].closing = BalancePair(
                max(0.0, ledgers["transit"].closing.mass_kg - entry.mass_kg),
                max(0.0, ledgers["transit"].closing.sulfur_kg - entry.sulfur_kg),
            )
            if ledgers["transit"].closing.mass_kg == 0.0 and ledgers["transit"].closing.sulfur_kg != 0.0:
                ledgers["transit"].closing = BalancePair(0.0, 0.0)
            ledgers["destination"].receipts = ledgers["destination"].receipts.add(accepted, acc_sulf)
            ledgers["destination"].diverted = ledgers["destination"].diverted.add(diverted, div_sulf)
            _recompute_tank_ledger_closing(ledgers["destination"], mass_kg=dst_mass_new, sulfur_kg=dst_sulf_new)
            ledgers["diversion"].receipts = ledgers["diversion"].receipts.add(diverted, div_sulf)
            _recompute_tank_ledger_closing(ledgers["diversion"], mass_kg=sink_mass_new, sulfur_kg=sink_sulf_new)
            arrivals.append({
                "movement_id": entry.movement_id,
                "route_id": entry.route_id,
                "destination_id": dst_id,
                "accepted_kg": accepted,
                "diverted_kg": diverted,
                "sulfur_kg": entry.sulfur_kg,
                "arrive_time_utc": entry.arrive_time_utc,
            })
        else:
            return [], touched, "DESTINATION_FULL_ON_ARRIVAL", {
                "movement_id": entry.movement_id,
                "route_id": entry.route_id,
                "destination_id": dst_id,
                "arriving_kg": entry.mass_kg,
                "available_room_kg": room,
            }

    state.transit_queue = remaining
    return arrivals, touched, None, {}


def reconcile_route(state: PairedTransferState, route_id: str) -> dict[str, Any]:
    """Independently verify mass and sulfur conservation across all 5 accounts of a route."""
    _require_nonblank_str(route_id, "route_id")
    if route_id not in state.route_ledgers:
        raise KeyError(f"No ledger recorded for route {route_id!r}")
    ledgers = state.route_ledgers[route_id]
    endpoints = state.route_endpoints.get(route_id, {})

    account_checks: dict[str, dict[str, Any]] = {}
    all_ok = True

    total_op_m = 0.0
    total_cl_m = 0.0
    total_loss_m = 0.0
    total_tp_m = 0.0

    total_op_s = 0.0
    total_cl_s = 0.0
    total_loss_s = 0.0
    total_tp_s = 0.0

    for acct_name in LEDGER_ACCOUNTS:
        led = ledgers[acct_name]
        # Loss account accumulates losses as receipts.
        m_chk = check_route_conservation(
            led.opening.mass_kg,
            led.receipts.mass_kg,
            led.issues.mass_kg,
            led.losses.mass_kg,
            led.closing.mass_kg,
            label=f"{route_id}.{acct_name}.mass",
        )
        s_chk = check_route_conservation(
            led.opening.sulfur_kg,
            led.receipts.sulfur_kg,
            led.issues.sulfur_kg,
            led.losses.sulfur_kg,
            led.closing.sulfur_kg,
            label=f"{route_id}.{acct_name}.sulfur",
        )
        sulfur_ok = check_sulfur_bounds(led.closing.mass_kg, led.closing.sulfur_kg)
        tank_match = True
        tank_id = None
        if acct_name == "source":
            tank_id = endpoints.get("source_id")
        elif acct_name == "destination":
            tank_id = endpoints.get("destination_id")
        elif acct_name == "diversion":
            tank_id = endpoints.get("diversion_sink_id")
        if tank_id is not None and tank_id in state.kernel.state.tanks:
            tank_mass = state.kernel.state.tanks[tank_id].mass_kg
            tank_sulf = state.element_balances.get(tank_id, 0.0)
            tank_match = (
                abs(led.closing.mass_kg - tank_mass) <= 1e-9 * max(1.0, abs(tank_mass))
                and abs(led.closing.sulfur_kg - tank_sulf) <= 1e-9 * max(1.0, abs(tank_sulf))
            )

        acct_ok = bool(m_chk["ok"] and s_chk["ok"] and sulfur_ok and tank_match)
        if not acct_ok:
            all_ok = False
        account_checks[acct_name] = {
            "ok": acct_ok,
            "mass": m_chk,
            "sulfur": s_chk,
            "sulfur_bounds_ok": sulfur_ok,
            "tank_match_ok": tank_match,
        }

        if acct_name != "loss":
            total_op_m += led.opening.mass_kg
            total_cl_m += led.closing.mass_kg
            total_op_s += led.opening.sulfur_kg
            total_cl_s += led.closing.sulfur_kg
        else:
            total_loss_m += led.closing.mass_kg
            total_loss_s += led.closing.sulfur_kg
        total_tp_m += led.receipts.mass_kg + led.issues.mass_kg
        total_tp_s += led.receipts.sulfur_kg + led.issues.sulfur_kg

    # Route-wide identity: sum(non-loss opening) - total_loss == sum(non-loss closing)
    route_m_chk = check_route_conservation(
        total_op_m,
        0.0,
        0.0,
        total_loss_m,
        total_cl_m,
        throughput_kg=total_tp_m,
        label=f"{route_id}.route.mass",
    )
    route_s_chk = check_route_conservation(
        total_op_s,
        0.0,
        0.0,
        total_loss_s,
        total_cl_s,
        throughput_kg=total_tp_s,
        label=f"{route_id}.route.sulfur",
    )
    route_ok = bool(all_ok and route_m_chk["ok"] and route_s_chk["ok"])
    return {
        "ok": route_ok,
        "route_id": route_id,
        "accounts": account_checks,
        "route_mass": route_m_chk,
        "route_sulfur": route_s_chk,
    }


def _check_edi_gate_and_topology(
    edi_registry: Any,
    *,
    world_id: str | None,
    branch_id: str | None,
    as_of_utc: str,
    routes: Mapping[str, RouteSpec],
    referenced_route_ids: set[str],
) -> tuple[str | None, dict[str, Any]]:
    from integration.edi_adoption import gate_operation_on_edi_adoption

    if not isinstance(world_id, str) or not world_id.strip():
        return "MISSING_WORLD_ID", {}
    if not isinstance(branch_id, str) or not branch_id.strip():
        return "MISSING_BRANCH_ID", {}
    gate = gate_operation_on_edi_adoption(
        edi_registry,
        world_id=world_id,
        branch_id=branch_id,
        as_of_utc=as_of_utc,
    )
    if gate.get("status") != "ALLOWED":
        return str(gate.get("status", "DENIED_MISSING_EDI_ADOPTION")), gate

    active_cfg = gate.get("active_configuration_id")
    row = edi_registry.conn.execute(
        """
        SELECT configuration_id, adopted_digest, topology_json
        FROM edi_branch_history
        WHERE world_id = ? AND branch_id = ?
        ORDER BY history_id DESC
        LIMIT 1
        """,
        (world_id, branch_id),
    ).fetchone()
    if row is None or str(row["configuration_id"]) != str(active_cfg):
        return "MISSING_ACTIVE_EDI_TOPOLOGY", {"world_id": world_id, "branch_id": branch_id}
    try:
        topo = json.loads(row["topology_json"])
    except (TypeError, ValueError) as exc:
        return "INVALID_ACTIVE_EDI_TOPOLOGY", {"error": str(exc)}
    if not isinstance(topo, Mapping):
        return "INVALID_ACTIVE_EDI_TOPOLOGY", {}
    conns = topo.get("piping_connections")
    if not isinstance(conns, list):
        return "INVALID_ACTIVE_EDI_TOPOLOGY", {}
    active_edges: set[tuple[str, str]] = set()
    for conn in conns:
        if isinstance(conn, Mapping):
            src = conn.get("from")
            dst = conn.get("to")
            if isinstance(src, str) and isinstance(dst, str):
                active_edges.add((src, dst))

    route_ids_to_check = referenced_route_ids if referenced_route_ids else set(routes.keys())
    for rid in sorted(route_ids_to_check):
        route = routes.get(rid)
        if route is None:
            continue
        edge = (route.source_id, route.destination_id)
        if edge not in active_edges:
            return "ROUTE_NOT_IN_ACTIVE_EDI_TOPOLOGY", {
                "route_id": rid,
                "source_id": route.source_id,
                "destination_id": route.destination_id,
            }
    return None, {"edi_gate": gate}


def apply_transfer_batch(
    state: PairedTransferState,
    legs: Sequence[TransferLeg],
    *,
    routes: Mapping[str, RouteSpec],
    edi_registry: Any | None = None,
    world_id: str | None = None,
    branch_id: str | None = None,
    as_of_utc: str | None = None,
    advance_clock_s: float = 0.0,
) -> dict[str, Any]:
    """Validate and atomically apply a batch of paired inventory transfer legs.

    On any validation, gate, capacity, hydraulics, certification, idempotency,
    or conservation failure, `state` (including `kernel.checkpoint_bytes()`,
    `transit_queue`, `committed_movements`, `route_ledgers`, `element_balances`,
    and `clock_utc`) is restored byte-identically.
    """
    from generators import equations as eq

    pre_bytes = state.to_checkpoint_bytes()
    snap = {
        "kernel_bytes": state.kernel.checkpoint_bytes(),
        "transit_queue": copy.deepcopy(state.transit_queue),
        "committed_movements": copy.deepcopy(state.committed_movements),
        "route_ledgers": copy.deepcopy(state.route_ledgers),
        "route_endpoints": copy.deepcopy(state.route_endpoints),
        "element_balances": copy.deepcopy(state.element_balances),
        "clock_utc": state.clock_utc,
    }

    def _abort(reason: str, *, movement_id: str | None = None, details: dict[str, Any] | None = None) -> dict[str, Any]:
        _restore_in_place(state, snap)
        return {
            "status": "REJECTED",
            "reason": reason,
            "movement_id": movement_id,
            "details": details or {},
            "receipts": [],
            "arrivals": [],
            "reconciliations": {},
            "checkpoint_bytes_unchanged": state.to_checkpoint_bytes() == pre_bytes,
        }

    # Validate routes dictionary for key collisions and types
    if not isinstance(routes, Mapping):
        return _abort("INVALID_ROUTES_MAPPING")
    for key, route in routes.items():
        if not isinstance(route, RouteSpec) or key != route.route_id:
            return _abort("ROUTE_KEY_COLLISION", details={"key": key})

    adv_s = _as_finite_float(advance_clock_s, "advance_clock_s")
    if adv_s < 0.0:
        return _abort("INVALID_ADVANCE_CLOCK")

    # J12 EDI adoption and active topology check
    referenced_rids = {leg.route_id for leg in legs if isinstance(leg, TransferLeg) and leg.route_id in routes}
    if edi_registry is not None:
        eff_as_of = as_of_utc if as_of_utc is not None else state.clock_utc
        edi_err, edi_details = _check_edi_gate_and_topology(
            edi_registry,
            world_id=world_id,
            branch_id=branch_id,
            as_of_utc=eff_as_of,
            routes=routes,
            referenced_route_ids=referenced_rids,
        )
        if edi_err is not None:
            return _abort(edi_err, details=edi_details)

    # Validate every leg strictly before executing or advancing the clock
    current_clock_dt = _parse_utc_iso(state.clock_utc, "clock_utc")
    seen_in_batch: dict[str, dict[str, Any]] = {}
    leg_plans: list[tuple[TransferLeg, RouteSpec | None, str, dict[str, Any] | None]] = []

    for leg in legs:
        if not isinstance(leg, TransferLeg):
            return _abort("INVALID_LEG_TYPE")
        route = routes.get(leg.route_id)
        if route is None:
            return _abort("UNKNOWN_ROUTE", movement_id=leg.movement_id, details={"route_id": leg.route_id})
        if route.source_id not in state.kernel.state.tanks:
            return _abort("UNKNOWN_SOURCE_TANK", movement_id=leg.movement_id, details={"tank_id": route.source_id})
        if route.destination_id not in state.kernel.state.tanks:
            return _abort("UNKNOWN_DESTINATION_TANK", movement_id=leg.movement_id, details={"tank_id": route.destination_id})
        if route.diversion_sink_id is not None and route.diversion_sink_id not in state.kernel.state.tanks:
            return _abort("UNKNOWN_DIVERSION_SINK", movement_id=leg.movement_id, details={"tank_id": route.diversion_sink_id})

        binding = _movement_binding(leg, route)
        existing_entry = state.committed_movements.get(leg.movement_id)
        existing_binding = existing_entry["binding"] if existing_entry is not None else seen_in_batch.get(leg.movement_id)
        idem = classify_movement_idempotency(existing_binding, binding)
        if idem == "CONFLICT":
            return _abort("IDEMPOTENCY_CONFLICT", movement_id=leg.movement_id, details={"movement_id": leg.movement_id})
        if idem == "REPLAY":
            cached = existing_entry["receipt"] if existing_entry is not None else None
            leg_plans.append((leg, route, "REPLAY", cached))
            continue

        seen_in_batch[leg.movement_id] = binding

        j08_res: dict[str, Any] | None = None
        eff_cert = leg.certification_passed
        if leg.certification_kwargs is not None:
            try:
                j08_res = eq.evaluate_lot_release_eligibility(**leg.certification_kwargs)
            except (TypeError, ValueError) as exc:
                return _abort("CERTIFICATION_FAILED", movement_id=leg.movement_id, details={"error": str(exc)})
            eff_cert = bool(eff_cert and j08_res["passed"])

        pre_reasons = validate_leg_preconditions(
            movement_id=leg.movement_id,
            route_id=leg.route_id,
            source_id=route.source_id,
            destination_id=route.destination_id,
            requested_rate_kg_s=leg.requested_rate_kg_s,
            duration_s=leg.duration_s,
            sulfur_wt_frac=leg.sulfur_wt_frac,
            sg_60_60=leg.sg_60_60,
            transit_delay_s=route.transit_delay_s,
            loss_fraction=route.loss_fraction,
            crossing_rule=leg.crossing_rule,
            operating_state=leg.operating_state,
            certification_passed=eff_cert,
        )
        if pre_reasons:
            return _abort(
                pre_reasons[0],
                movement_id=leg.movement_id,
                details={"reasons": pre_reasons, "j08": j08_res},
            )

        if route.line_params is not None:
            flow_bbl_day = eq.mass_kg_to_volume_bbl(leg.requested_rate_kg_s * 86400.0, leg.sg_60_60)
            try:
                hres = eq.check_transfer_hydraulics(
                    flow_bbl_per_day=flow_bbl_day,
                    sg_60_60=leg.sg_60_60,
                    **route.line_params,
                )
            except (TypeError, ValueError) as exc:
                return _abort("HYDRAULICS_INFEASIBLE", movement_id=leg.movement_id, details={"error": str(exc)})
            if not hres.get("feasible", False):
                return _abort("HYDRAULICS_INFEASIBLE", movement_id=leg.movement_id, details=hres)

        leg_plans.append((leg, route, "NEW", binding))

    # Execute staged legs sequentially
    receipts: list[dict[str, Any]] = []
    touched_routes: set[str] = set()
    staged_clock_dt = current_clock_dt

    for leg, route, status, payload in leg_plans:
        assert route is not None
        if status == "REPLAY":
            if payload is not None:
                receipts.append({**copy.deepcopy(payload), "idempotency": "REPLAY"})
            continue

        binding = payload
        assert binding is not None
        leg_start_dt = staged_clock_dt
        leg_end_dt = leg_start_dt + timedelta(seconds=leg.duration_s)

        src = state.kernel.state.tanks[route.source_id]
        dst = state.kernel.state.tanks[route.destination_id]
        src_sulf = state.element_balances.get(route.source_id, 0.0)
        dst_sulf = state.element_balances.get(route.destination_id, 0.0)

        ledgers = _ensure_route_ledger(state, route)
        touched_routes.add(route.route_id)

        src_step = compute_four_dispositions(
            src.mass_kg,
            src.min_mass_kg,
            src.max_mass_kg,
            0.0,
            leg.requested_rate_kg_s,
            0.0,
            leg.duration_s,
            leg.crossing_rule,
        )
        req_out_kg = leg.requested_rate_kg_s * leg.duration_s
        if src_step["accepted_outflow_kg"] <= 0.0:
            return _abort("SOURCE_EMPTY", movement_id=leg.movement_id, details=src_step)
        if leg.crossing_rule == "block" and src_step["crossing_occurred"]:
            return _abort("SOURCE_BELOW_MIN", movement_id=leg.movement_id, details=src_step)

        actual_out_kg = src_step["accepted_outflow_kg"]
        deferred_from_src_kg = src_step["unaccepted_outflow_kg"] if leg.crossing_rule == "throttle" else 0.0
        loss_kg = actual_out_kg * route.loss_fraction
        deliverable_kg = actual_out_kg - loss_kg

        # Handle immediate vs delayed arrival
        accepted_at_dst_kg = 0.0
        throttled_or_deferred_kg = deferred_from_src_kg
        diverted_kg = 0.0
        blocked_kg = 0.0
        in_transit_kg = 0.0
        crossing_time_s: float | None = src_step["crossing_time_s"]
        crossing_bound: str | None = src_step["crossing_bound"]

        if route.transit_delay_s > 0.0:
            # Debit source and enqueue in transit; destination is credited on arrival
            released_kg = actual_out_kg
            in_transit_kg = deliverable_kg
            sulf_out = released_kg * leg.sulfur_wt_frac
            if src_sulf < sulf_out:
                return _abort(
                    "SULFUR_BALANCE_VIOLATION",
                    movement_id=leg.movement_id,
                    details={"source_sulfur_kg": src_sulf, "required_sulfur_kg": sulf_out},
                )
            loss_sulf = loss_kg * leg.sulfur_wt_frac
            transit_sulf = sulf_out - loss_sulf
            if not check_sulfur_bounds(in_transit_kg, transit_sulf):
                return _abort("SULFUR_BALANCE_VIOLATION", movement_id=leg.movement_id)
            src_mass_new = src.min_mass_kg if (src_step["crossing_occurred"] and leg.crossing_rule != "block") else (src.mass_kg - released_kg)
            src_sulf_new = src_sulf - sulf_out
            if src_mass_new == 0.0 and abs(src_sulf_new) <= 1e-15:
                src_sulf_new = 0.0
            if not (src.min_mass_kg <= src_mass_new <= src.max_mass_kg) or not check_sulfur_bounds(src_mass_new, src_sulf_new):
                return _abort("SOURCE_BALANCE_VIOLATION", movement_id=leg.movement_id)

            src.mass_kg = src_mass_new
            state.element_balances[route.source_id] = src_sulf_new
            arrive_dt = leg_start_dt + timedelta(seconds=route.transit_delay_s)
            state.transit_queue.append(
                TransitEntry(
                    movement_id=leg.movement_id,
                    route_id=route.route_id,
                    mass_kg=in_transit_kg,
                    sulfur_kg=transit_sulf,
                    depart_time_utc=leg_start_dt.isoformat(),
                    arrive_time_utc=arrive_dt.isoformat(),
                )
            )
            ledgers["source"].issues = ledgers["source"].issues.add(released_kg, sulf_out)
            ledgers["source"].deferred_or_throttled = ledgers["source"].deferred_or_throttled.add(
                throttled_or_deferred_kg, throttled_or_deferred_kg * leg.sulfur_wt_frac
            )
            _recompute_tank_ledger_closing(ledgers["source"], mass_kg=src_mass_new, sulfur_kg=src_sulf_new)
            ledgers["transit"].receipts = ledgers["transit"].receipts.add(in_transit_kg, transit_sulf)
            ledgers["transit"].transit_in = ledgers["transit"].transit_in.add(in_transit_kg, transit_sulf)
            ledgers["transit"].closing = ledgers["transit"].closing.add(in_transit_kg, transit_sulf)
            ledgers["loss"].receipts = ledgers["loss"].receipts.add(loss_kg, loss_sulf)
            ledgers["loss"].closing = ledgers["loss"].closing.add(loss_kg, loss_sulf)
        else:
            inflow_rate_dst = deliverable_kg / leg.duration_s
            dst_step = compute_four_dispositions(
                dst.mass_kg,
                dst.min_mass_kg,
                dst.max_mass_kg,
                inflow_rate_dst,
                0.0,
                0.0,
                leg.duration_s,
                leg.crossing_rule,
            )
            if dst_step["crossing_occurred"]:
                crossing_time_s = dst_step["crossing_time_s"]
                crossing_bound = dst_step["crossing_bound"]

            if leg.crossing_rule == "block" and dst_step["crossing_occurred"]:
                return _abort(
                    "DESTINATION_FULL",
                    movement_id=leg.movement_id,
                    details={
                        "crossing_time_s": dst_step["crossing_time_s"],
                        "crossing_bound": dst_step["crossing_bound"],
                        "accepted_kg": dst_step["accepted_kg"],
                        "blocked_kg": dst_step["blocked_kg"],
                    },
                )

            accepted_at_dst_kg = dst_step["accepted_kg"]
            if leg.crossing_rule == "throttle":
                deferred_at_dst = dst_step["throttled_or_deferred_kg"]
                throttled_or_deferred_kg += deferred_at_dst
                released_kg = accepted_at_dst_kg / (1.0 - route.loss_fraction)
                loss_kg = released_kg - accepted_at_dst_kg
            elif leg.crossing_rule == "divert":
                diverted_kg = dst_step["diverted_kg"]
                released_kg = actual_out_kg
            else:
                released_kg = actual_out_kg

            sulf_out = released_kg * leg.sulfur_wt_frac
            if src_sulf < sulf_out:
                return _abort(
                    "SULFUR_BALANCE_VIOLATION",
                    movement_id=leg.movement_id,
                    details={"source_sulfur_kg": src_sulf, "required_sulfur_kg": sulf_out},
                )
            loss_sulf = loss_kg * leg.sulfur_wt_frac
            dst_sulf_in = accepted_at_dst_kg * leg.sulfur_wt_frac
            div_sulf_in = sulf_out - loss_sulf - dst_sulf_in
            if div_sulf_in < 0.0:
                if abs(div_sulf_in) <= 1e-15:
                    div_sulf_in = 0.0
                else:
                    return _abort("SULFUR_BALANCE_VIOLATION", movement_id=leg.movement_id)

            if diverted_kg > 0.0:
                if route.diversion_sink_id is None:
                    return _abort("DIVERSION_SINK_UNAVAILABLE", movement_id=leg.movement_id)
                sink = state.kernel.state.tanks[route.diversion_sink_id]
                if diverted_kg > sink.max_mass_kg - sink.mass_kg:
                    return _abort("DIVERSION_SINK_FULL", movement_id=leg.movement_id)

            src_mass_new = (
                src.min_mass_kg
                if (src_step["crossing_occurred"] and leg.crossing_rule != "block" and released_kg == actual_out_kg)
                else (src.mass_kg - released_kg)
            )
            dst_mass_new = dst.max_mass_kg if dst_step["crossing_occurred"] else (dst.mass_kg + accepted_at_dst_kg)
            src_sulf_new = src_sulf - sulf_out
            if src_mass_new == 0.0 and abs(src_sulf_new) <= 1e-15:
                src_sulf_new = 0.0
            dst_sulf_new = dst_sulf + dst_sulf_in

            if (
                not (src.min_mass_kg <= src_mass_new <= src.max_mass_kg)
                or not (dst.min_mass_kg <= dst_mass_new <= dst.max_mass_kg)
                or not check_sulfur_bounds(src_mass_new, src_sulf_new)
                or not check_sulfur_bounds(dst_mass_new, dst_sulf_new)
            ):
                return _abort("TANK_BOUND_OR_SULFUR_VIOLATION", movement_id=leg.movement_id)

            src.mass_kg = src_mass_new
            dst.mass_kg = dst_mass_new
            state.element_balances[route.source_id] = src_sulf_new
            state.element_balances[route.destination_id] = dst_sulf_new

            ledgers["source"].issues = ledgers["source"].issues.add(released_kg, sulf_out)
            ledgers["source"].deferred_or_throttled = ledgers["source"].deferred_or_throttled.add(
                throttled_or_deferred_kg, throttled_or_deferred_kg * leg.sulfur_wt_frac
            )
            _recompute_tank_ledger_closing(ledgers["source"], mass_kg=src_mass_new, sulfur_kg=src_sulf_new)

            ledgers["destination"].receipts = ledgers["destination"].receipts.add(accepted_at_dst_kg, dst_sulf_in)
            ledgers["destination"].diverted = ledgers["destination"].diverted.add(diverted_kg, div_sulf_in)
            ledgers["destination"].deferred_or_throttled = ledgers["destination"].deferred_or_throttled.add(
                throttled_or_deferred_kg, throttled_or_deferred_kg * leg.sulfur_wt_frac
            )
            _recompute_tank_ledger_closing(ledgers["destination"], mass_kg=dst_mass_new, sulfur_kg=dst_sulf_new)

            if loss_kg > 0.0:
                ledgers["loss"].receipts = ledgers["loss"].receipts.add(loss_kg, loss_sulf)
                ledgers["loss"].closing = ledgers["loss"].closing.add(loss_kg, loss_sulf)

            if diverted_kg > 0.0 and route.diversion_sink_id is not None:
                sink = state.kernel.state.tanks[route.diversion_sink_id]
                sink_mass_new = sink.mass_kg + diverted_kg
                sink_sulf_new = state.element_balances.get(route.diversion_sink_id, 0.0) + div_sulf_in
                if not check_sulfur_bounds(sink_mass_new, sink_sulf_new):
                    return _abort("SULFUR_BALANCE_VIOLATION", movement_id=leg.movement_id)
                sink.mass_kg = sink_mass_new
                state.element_balances[route.diversion_sink_id] = sink_sulf_new
                ledgers["diversion"].receipts = ledgers["diversion"].receipts.add(diverted_kg, div_sulf_in)
                _recompute_tank_ledger_closing(ledgers["diversion"], mass_kg=sink_mass_new, sulfur_kg=sink_sulf_new)

        receipt = {
            "movement_id": leg.movement_id,
            "route_id": route.route_id,
            "source_id": route.source_id,
            "destination_id": route.destination_id,
            "idempotency": "NEW",
            "requested_kg": req_out_kg,
            "released_kg": released_kg,
            "accepted_kg": accepted_at_dst_kg,
            "in_transit_kg": in_transit_kg,
            "loss_kg": loss_kg,
            "throttled_or_deferred_kg": throttled_or_deferred_kg,
            "diverted_kg": diverted_kg,
            "blocked_kg": blocked_kg,
            "sulfur_released_kg": sulf_out,
            "crossing_time_s": crossing_time_s,
            "crossing_bound": crossing_bound,
            "depart_time_utc": leg_start_dt.isoformat(),
            "arrive_time_utc": (leg_start_dt + timedelta(seconds=route.transit_delay_s)).isoformat(),
        }
        state.committed_movements[leg.movement_id] = {
            "binding": binding,
            "receipt": copy.deepcopy(receipt),
        }
        receipts.append(receipt)
        staged_clock_dt = leg_end_dt

    # Advance clock by optional explicit advance_clock_s and settle due arrivals
    if adv_s > 0.0:
        staged_clock_dt = staged_clock_dt + timedelta(seconds=adv_s)

    arrivals, arrived_routes, arr_err, arr_details = _settle_arrivals(state, staged_clock_dt, routes)
    if arr_err is not None:
        return _abort(arr_err, details=arr_details)
    touched_routes.update(arrived_routes)

    # Sync kernel & wrapper clock only after every leg and arrival succeeded
    state.kernel.state.current_time_utc = staged_clock_dt
    state.clock_utc = staged_clock_dt.isoformat()

    # Reconcile every touched route independently before committing
    reconciliations: dict[str, dict[str, Any]] = {}
    for rid in sorted(touched_routes):
        rec = reconcile_route(state, rid)
        reconciliations[rid] = rec
        if not rec["ok"]:
            return _abort("CONSERVATION_VIOLATION", details=rec)

    # Verify kernel state remains strictly valid and serializable
    try:
        state.kernel.checkpoint_bytes()
    except (ValueError, Exception) as exc:
        return _abort("KERNEL_VALIDATION_FAILED", details={"error": str(exc)})

    return {
        "status": "COMMITTED",
        "reason": None,
        "clock_utc": state.clock_utc,
        "receipts": receipts,
        "arrivals": arrivals,
        "reconciliations": reconciliations,
    }
