#!/usr/bin/env python3
"""Time-grid-stable tank integrator and interval control state (J14 / #135).

Keeps tank movements, crossing times, four-way flow dispositions, and logical
control decisions stable across arbitrary numerical step sizes (e.g. 60 s, 10 s,
1 s) and mid-interval checkpoint/restart without modifying the `_MODEL`-hashed
kernel files (`generators/world_kernel.py`, `generators/world_checkpoint.py`,
`generators/equations.py`).

Top-level imports stay strictly pure Python stdlib (no numpy, hashlib, sqlite3,
or companion modules) so CrossHair symbolic checks import cleanly. Lazy imports
bind `hashlib`, `generators.equations`, `generators.paired_transfer`, and
`lakehouse.delta.reader_as_of` only inside the runtime helpers that need them.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import json
import math
from typing import Any, Callable, Mapping, Sequence
from zoneinfo import ZoneInfo


CROSSING_RULES = ("throttle", "divert", "block")
CONTROL_BOUNDS = ("MIN", "MAX")
CHICAGO_TZ = ZoneInfo("America/Chicago")

_CHECKPOINT_SCHEMA = "ppc-time-grid-control/1"
_DISPOSITION_KEYS = (
    "accepted_kg",
    "throttled_or_deferred_kg",
    "diverted_kg",
    "blocked_kg",
    "accepted_outflow_kg",
    "unaccepted_outflow_kg",
    "blocked_outflow_kg",
    "loss_kg",
)
_RATE_TOL = 1e-12
_MASS_TOL = 1e-12
_TIME_TOL = 1e-15
_MAX_TIMEDELTA_SECONDS = 1e11


# ----------------------------------------------------------------------------
# Pure validation and canonical JSON helpers (CrossHair-friendly)
# ----------------------------------------------------------------------------

def _is_finite_real(value: Any) -> bool:
    """Return True only for non-bool finite floats or float64-exact ints."""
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
    """Parse an unambiguous UTC ISO-8601 timestamp with at most 6 fractional digits."""
    from lakehouse.delta.reader_as_of import parse_utc_timestamp

    _require_nonblank_str(value, label)
    try:
        dt = parse_utc_timestamp(value)
    except ValueError as exc:
        raise ValueError(f"{label} must be a valid UTC ISO-8601 timestamp (<=6 fractional digits)") from exc
    if dt.tzinfo is None or dt.utcoffset() != timedelta(0) or dt.fold:
        raise ValueError(f"{label} must be an unambiguous UTC timestamp")
    return dt.astimezone(timezone.utc)


def _safe_timedelta(seconds: float, label: str) -> timedelta:
    sec = _as_finite_float(seconds, label)
    if sec < 0.0 or sec > _MAX_TIMEDELTA_SECONDS:
        raise ValueError(f"{label} out of safe timedelta range: {sec!r}")
    try:
        return timedelta(seconds=sec)
    except OverflowError as exc:
        raise ValueError(f"{label} overflows timedelta: {sec!r}") from exc


def _canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _strict_equal(left: Any, right: Any) -> bool:
    """Strict recursive equality distinguishing bool from int and dict key presence."""
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        if not (_is_finite_real(left) and _is_finite_real(right)):
            return False
        return float(left) == float(right)
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        if len(left) != len(right):
            return False
        for key, lval in left.items():
            if key not in right:
                return False
            if not _strict_equal(lval, right[key]):
                return False
        return True
    if isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
        if len(left) != len(right):
            return False
        return all(_strict_equal(a, b) for a, b in zip(left, right))
    return type(left) is type(right) and left == right


def _integrate_linear(r0: float, slope: float, u: float) -> float:
    """Exact integral of `max(0, r0 + slope * t)` over `[0, u]` for validated non-negative linear rates."""
    if u <= 0.0:
        return 0.0
    val = (r0 + 0.5 * slope * u) * u
    if not math.isfinite(val):
        raise ValueError("Overflow while integrating linear rate segment")
    if val < 0.0:
        scale = max(1.0, abs(r0 * u), abs(0.5 * slope * u * u))
        if abs(val) <= _RATE_TOL * scale:
            return 0.0
        raise ValueError(f"Negative integral produced from linear rate: {val!r}")
    return val


def _rate_at(r0: float, slope: float, tau: float, ref_scale: float) -> float:
    """Evaluate a validated linear rate at local offset `tau`, clamping tiny float dust."""
    val = r0 + slope * tau
    if not math.isfinite(val):
        raise ValueError("Overflow while evaluating linear rate")
    if val < 0.0:
        if abs(val) <= _RATE_TOL * max(1.0, ref_scale):
            return 0.0
        raise ValueError(f"Linear rate became negative at tau={tau!r}: {val!r}")
    return val


def _clamp_mass(mass: float, lo: float, hi: float) -> float:
    scale = max(1.0, abs(hi), abs(lo))
    if mass < lo:
        if lo - mass <= _MASS_TOL * scale:
            return lo
        raise ValueError(f"Inventory dropped below min bound: {mass!r} < {lo!r}")
    if mass > hi:
        if mass - hi <= _MASS_TOL * scale:
            return hi
        raise ValueError(f"Inventory rose above max bound: {mass!r} > {hi!r}")
    return mass


# ----------------------------------------------------------------------------
# Exact quadratic crossing solver (CrossHair-friendly)
# ----------------------------------------------------------------------------

def solve_earliest_quadratic_crossing(
    m0: float,
    bound: float,
    a: float,
    b: float,
    dt_s: float,
) -> float | None:
    """Solve `0.5 * a * t^2 + b * t + (m0 - bound) = 0` for earliest root `t* in (0, dt_s]`.

    Uses exact linear fallback when `a == 0` (or `0.5 * a` underflows), scales
    coefficients to prevent discriminant overflow, and applies the Citardauq
    formula to avoid catastrophic cancellation. Returns `None` if no finite root
    lies in `(0, dt_s]`, never returns `NaN`.
    """
    m0_f = _as_finite_float(m0, "m0")
    bound_f = _as_finite_float(bound, "bound")
    a_f = _as_finite_float(a, "a")
    b_f = _as_finite_float(b, "b")
    dt_f = _as_finite_float(dt_s, "dt_s")
    if dt_f <= 0.0:
        raise ValueError("dt_s must be positive")

    c_f = m0_f - bound_f
    if not math.isfinite(c_f):
        return None

    quad_a = 0.5 * a_f
    if not math.isfinite(quad_a) or quad_a == 0.0:
        if b_f == 0.0:
            return None
        t_lin = -c_f / b_f
        if not math.isfinite(t_lin) or t_lin <= 0.0:
            return None
        if t_lin <= dt_f:
            return t_lin
        return None

    # Starting exactly on the bound: t=0 is excluded; only the second root can lie in (0, dt_s].
    if c_f == 0.0:
        t_other = -b_f / quad_a
        if math.isfinite(t_other) and 0.0 < t_other <= dt_f:
            return t_other
        return None

    # Scale coefficients into [-1, 1] so B^2 - 4AC cannot overflow.
    scale = max(abs(quad_a), abs(b_f), abs(c_f))
    if scale == 0.0 or not math.isfinite(scale):
        return None
    a_s = quad_a / scale
    b_s = b_f / scale
    c_s = c_f / scale

    disc = b_s * b_s - 4.0 * a_s * c_s
    if not math.isfinite(disc) or disc < 0.0:
        return None

    best: float | None = None
    if disc == 0.0:
        if a_s != 0.0:
            r = -b_s / (2.0 * a_s)
            if math.isfinite(r) and 0.0 < r <= dt_f:
                best = r
    else:
        sqrt_d = math.sqrt(disc)
        if b_s >= 0.0:
            q = -0.5 * (b_s + sqrt_d)
        else:
            q = -0.5 * (b_s - sqrt_d)

        if q != 0.0:
            if a_s != 0.0:
                r1 = q / a_s
                if math.isfinite(r1) and 0.0 < r1 <= dt_f:
                    best = r1
            r2 = c_s / q
            if math.isfinite(r2) and 0.0 < r2 <= dt_f:
                if best is None or r2 < best:
                    best = r2

    if best is None:
        return None
    if not math.isfinite(best) or best <= 0.0:
        return None
    if best > dt_f:
        return dt_f
    return best


# ----------------------------------------------------------------------------
# Block latch & Chicago DST window helpers
# ----------------------------------------------------------------------------

@dataclass(frozen=True)
class BlockLatch:
    """Persistent block latch preventing substep subdivision from releasing a block early."""

    bound: str
    rule: str
    latched_at_s: float
    expires_at_s: float
    tank_id: str = ""

    def __post_init__(self) -> None:
        if self.bound not in CONTROL_BOUNDS:
            raise ValueError(f"BlockLatch.bound must be one of {CONTROL_BOUNDS}, got {self.bound!r}")
        if self.rule != "block":
            raise ValueError(f"BlockLatch.rule must be 'block', got {self.rule!r}")
        latched = _as_finite_float(self.latched_at_s, "BlockLatch.latched_at_s")
        expires = _as_finite_float(self.expires_at_s, "BlockLatch.expires_at_s")
        if latched < 0.0:
            raise ValueError("BlockLatch.latched_at_s must be non-negative")
        if expires < latched:
            raise ValueError("BlockLatch.expires_at_s cannot precede latched_at_s")
        if not isinstance(self.tank_id, str) or self.tank_id != self.tank_id.strip():
            raise ValueError("BlockLatch.tank_id must be a trimmed string")
        object.__setattr__(self, "latched_at_s", latched)
        object.__setattr__(self, "expires_at_s", expires)

    def is_active_at(self, t_s: float) -> bool:
        t = _as_finite_float(t_s, "t_s")
        return self.latched_at_s <= t < self.expires_at_s

    def to_dict(self) -> dict[str, Any]:
        return {
            "tank_id": self.tank_id,
            "bound": self.bound,
            "rule": self.rule,
            "latched_at_s": self.latched_at_s,
            "expires_at_s": self.expires_at_s,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "BlockLatch":
        expected = {"tank_id", "bound", "rule", "latched_at_s", "expires_at_s"}
        if not isinstance(data, Mapping) or set(data.keys()) != expected:
            raise ValueError("BlockLatch requires exact keys {'tank_id', 'bound', 'rule', 'latched_at_s', 'expires_at_s'}")
        return cls(
            tank_id=data["tank_id"],
            bound=data["bound"],
            rule=data["rule"],
            latched_at_s=data["latched_at_s"],
            expires_at_s=data["expires_at_s"],
        )


def build_chicago_dst_utc_window(
    local_date_str: str,
    start_hour_local: int = 6,
) -> tuple[datetime, datetime, float]:
    """Return `(start_utc, end_utc, elapsed_hours)` for an `America/Chicago` business day.

    Spring-forward `2026-03-07` -> `2026-03-08` yields `23.0` h.
    Fall-back `2026-10-31` -> `2026-11-01` yields `25.0` h.
    Standard days yield `24.0` h.
    """
    raw = _require_nonblank_str(local_date_str, "local_date_str")
    if isinstance(start_hour_local, bool) or not isinstance(start_hour_local, int):
        raise ValueError("start_hour_local must be a strict int")
    if not (0 <= start_hour_local <= 23):
        raise ValueError("start_hour_local must be in [0, 23]")
    try:
        start_date = date.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"local_date_str must be YYYY-MM-DD, got {raw!r}") from exc
    if start_date.isoformat() != raw:
        raise ValueError(f"local_date_str must use canonical YYYY-MM-DD format, got {raw!r}")

    next_date = start_date + timedelta(days=1)
    start_local = datetime(start_date.year, start_date.month, start_date.day, start_hour_local, 0, 0, tzinfo=CHICAGO_TZ)
    end_local = datetime(next_date.year, next_date.month, next_date.day, start_hour_local, 0, 0, tzinfo=CHICAGO_TZ)
    start_utc = start_local.astimezone(timezone.utc)
    end_utc = end_local.astimezone(timezone.utc)
    elapsed_hours = (end_utc - start_utc).total_seconds() / 3600.0
    return (start_utc, end_utc, elapsed_hours)


# ----------------------------------------------------------------------------
# Exact piecewise-linear ramp segment integrator
# ----------------------------------------------------------------------------

def integrate_linear_ramp_segment(
    opening_kg: float,
    min_kg: float,
    max_kg: float,
    in0: float,
    in_slope: float,
    out0: float,
    out_slope: float,
    loss0: float,
    loss_slope: float,
    dt_s: float,
    rule: str,
    active_block: BlockLatch | None = None,
    *,
    t_offset_s: float = 0.0,
    block_expires_at_s: float | None = None,
    tank_id: str = "",
    initial_clamped_bound: str | None = None,
    max_events: int = 32,
) -> dict[str, Any]:
    """Integrate linear inflow, outflow, and loss ramps over `[t_offset_s, t_offset_s + dt_s]`.

    Tracks exact quadratic inventory trajectories, splits at every interior
    `MIN`/`MAX` crossing (supporting two or more crossings and simultaneous
    events), separates all four inflow dispositions (`accepted_kg`,
    `throttled_or_deferred_kg`, `diverted_kg`, `blocked_kg`), and honors an
    active `BlockLatch` so interval subdivision never releases a block early.
    """
    op = _as_finite_float(opening_kg, "opening_kg")
    lo = _as_finite_float(min_kg, "min_kg")
    hi = _as_finite_float(max_kg, "max_kg")
    q_in0 = _as_finite_float(in0, "in0")
    s_in = _as_finite_float(in_slope, "in_slope")
    q_out0 = _as_finite_float(out0, "out0")
    s_out = _as_finite_float(out_slope, "out_slope")
    q_loss0 = _as_finite_float(loss0, "loss0")
    s_loss = _as_finite_float(loss_slope, "loss_slope")
    dt = _as_finite_float(dt_s, "dt_s")
    t0_abs = _as_finite_float(t_offset_s, "t_offset_s")

    if dt <= 0.0:
        raise ValueError("dt_s must be positive")
    if t0_abs < 0.0:
        raise ValueError("t_offset_s must be non-negative")
    if lo < 0.0 or hi < lo:
        raise ValueError("Invalid tank bounds")
    if op < lo or op > hi:
        raise ValueError("opening_kg outside [min_kg, max_kg]")
    if rule not in CROSSING_RULES:
        raise ValueError(f"Unsupported crossing rule: {rule!r}")
    if initial_clamped_bound is not None and initial_clamped_bound not in CONTROL_BOUNDS:
        raise ValueError(f"initial_clamped_bound must be one of {CONTROL_BOUNDS} or None")
    if isinstance(max_events, bool) or not isinstance(max_events, int) or max_events < 1:
        raise ValueError("max_events must be a positive int")

    t_end_abs = t0_abs + dt
    if not math.isfinite(t_end_abs):
        raise ValueError("Overflow computing segment end time")

    if block_expires_at_s is None:
        latch_horizon_abs = t_end_abs
    else:
        latch_horizon_abs = _as_finite_float(block_expires_at_s, "block_expires_at_s")
        if latch_horizon_abs < t0_abs:
            latch_horizon_abs = t0_abs

    # Validate linear endpoint non-negativity (guarantees >= 0 everywhere on [0, dt]).
    in_end = q_in0 + s_in * dt
    out_end = q_out0 + s_out * dt
    loss_end = q_loss0 + s_loss * dt
    if not (math.isfinite(in_end) and math.isfinite(out_end) and math.isfinite(loss_end)):
        raise ValueError("Overflow evaluating endpoint flow rates")
    if q_in0 < 0.0 or q_out0 < 0.0 or q_loss0 < 0.0:
        raise ValueError("Initial flow and loss rates must be non-negative")
    if in_end < -_RATE_TOL * max(1.0, q_in0):
        raise ValueError("Inflow rate becomes negative within segment")
    if out_end < -_RATE_TOL * max(1.0, q_out0):
        raise ValueError("Outflow rate becomes negative within segment")
    if loss_end < -_RATE_TOL * max(1.0, q_loss0):
        raise ValueError("Loss rate becomes negative within segment")

    in_scale = max(1.0, q_in0, max(0.0, in_end))
    out_scale = max(1.0, q_out0, max(0.0, out_end))
    loss_scale = max(1.0, q_loss0, max(0.0, loss_end))

    req_in_total = _integrate_linear(q_in0, s_in, dt)
    req_out_total = _integrate_linear(q_out0, s_out, dt)

    # Validate incoming BlockLatch.
    latch: BlockLatch | None = None
    if active_block is not None:
        if type(active_block) is not BlockLatch:
            raise ValueError("active_block must be a BlockLatch or None")
        if active_block.latched_at_s > t0_abs + _TIME_TOL * max(1.0, dt):
            raise ValueError("active_block cannot be latched in the future of this segment")
        if active_block.expires_at_s > t0_abs + _TIME_TOL * max(1.0, dt):
            latch = active_block

    m = op
    tau = 0.0
    acc_in = 0.0
    throttled = 0.0
    diverted = 0.0
    blocked = 0.0
    acc_out = 0.0
    unaccepted_out = 0.0
    blocked_out = 0.0
    loss = 0.0
    crossing_times_s: list[float] = []
    crossing_bounds: list[str] = []
    events = 0
    mode = "FREE"
    time_eps = _TIME_TOL * max(1.0, dt)
    mass_eps = _MASS_TOL * max(1.0, hi)

    if latch is not None:
        mode = "MAX_BLOCK" if latch.bound == "MAX" else "MIN_BLOCK"

    def _record_crossing(t_local: float, bound_name: str) -> None:
        t_abs = t0_abs + t_local
        if t_abs > t_end_abs:
            t_abs = t_end_abs
        if t_abs < t0_abs:
            t_abs = t0_abs
        # Deduplicate simultaneous crossings at identical timestamp and bound.
        if (
            crossing_times_s
            and crossing_bounds[-1] == bound_name
            and abs(crossing_times_s[-1] - t_abs) <= time_eps
        ):
            return
        crossing_times_s.append(t_abs)
        crossing_bounds.append(bound_name)

    def _maybe_latch(t_local: float, bound_name: str) -> None:
        nonlocal latch
        if rule == "block" and latch is None:
            t_abs = min(t_end_abs, max(t0_abs, t0_abs + t_local))
            exp_abs = latch_horizon_abs if latch_horizon_abs >= t_abs else t_abs
            latch = BlockLatch(
                tank_id=tank_id,
                bound=bound_name,
                rule="block",
                latched_at_s=t_abs,
                expires_at_s=exp_abs,
            )

    while tau < dt - time_eps:
        events += 1
        if events > max_events:
            raise RuntimeError("Exceeded max_events while integrating linear ramp segment")

        h = dt - tau
        qi = _rate_at(q_in0, s_in, tau, in_scale)
        qo = _rate_at(q_out0, s_out, tau, out_scale)
        ql = _rate_at(q_loss0, s_loss, tau, loss_scale)

        # Expire latch strictly when elapsed time reaches expires_at_s.
        if latch is not None and (t0_abs + tau) >= latch.expires_at_s - time_eps:
            latch = None
            mode = "FREE"

        if mode == "MAX_BLOCK":
            assert latch is not None
            h_block = min(h, max(0.0, latch.expires_at_s - (t0_abs + tau)))
            if h_block <= time_eps:
                latch = None
                mode = "FREE"
                continue
            if m <= lo + mass_eps:
                # At MIN with inflow blocked: neither outflow nor loss can proceed.
                blocked += _integrate_linear(qi, s_in, h_block)
                i_out = _integrate_linear(qo, s_out, h_block)
                blocked_out += i_out
                unaccepted_out += i_out
                m = lo
                tau += h_block
                continue
            t_min = solve_earliest_quadratic_crossing(m, lo, -(s_out + s_loss), -(qo + ql), h_block)
            u_seg = t_min if t_min is not None else h_block
            i_in = _integrate_linear(qi, s_in, u_seg)
            i_out = _integrate_linear(qo, s_out, u_seg)
            i_loss = _integrate_linear(ql, s_loss, u_seg)
            blocked += i_in
            acc_out += i_out
            loss += i_loss
            if t_min is not None:
                m = lo
                _record_crossing(tau + u_seg, "MIN")
            else:
                m = _clamp_mass(m - i_out - i_loss, lo, hi)
            tau += u_seg
            continue

        if mode == "MIN_BLOCK":
            assert latch is not None
            h_block = min(h, max(0.0, latch.expires_at_s - (t0_abs + tau)))
            if h_block <= time_eps:
                latch = None
                mode = "FREE"
                continue
            # Split at any interior crossover where r_in(u) == r_loss(u).
            u_lim = h_block
            d_loss_0 = qi - ql
            d_loss_s = s_in - s_loss
            if d_loss_s != 0.0:
                u_cross = -d_loss_0 / d_loss_s
                if math.isfinite(u_cross) and time_eps < u_cross < u_lim - time_eps:
                    u_lim = u_cross
            # Use midpoint sign over (0, u_lim) so 0 < u_cross <= time_eps rounding never flips the regime.
            loss_exceeds_in = (d_loss_0 + 0.5 * d_loss_s * u_lim) < 0.0

            if m <= lo + mass_eps and loss_exceeds_in:
                i_in = _integrate_linear(qi, s_in, u_lim)
                i_out = _integrate_linear(qo, s_out, u_lim)
                acc_in += i_in
                loss += i_in
                blocked_out += i_out
                unaccepted_out += i_out
                m = lo
                tau += u_lim
                continue
            if m >= hi - mass_eps and not loss_exceeds_in:
                i_in = _integrate_linear(qi, s_in, u_lim)
                i_out = _integrate_linear(qo, s_out, u_lim)
                i_loss = _integrate_linear(ql, s_loss, u_lim)
                eff_loss = i_in if i_loss > i_in else i_loss
                acc_in += eff_loss
                blocked += i_in - eff_loss
                loss += eff_loss
                blocked_out += i_out
                unaccepted_out += i_out
                m = hi
                tau += u_lim
                continue

            leaving_lo_blk = m <= lo + mass_eps and not loss_exceeds_in
            leaving_hi_blk = m >= hi - mass_eps and loss_exceeds_in
            t_max = None if leaving_hi_blk else solve_earliest_quadratic_crossing(m, hi, d_loss_s, d_loss_0, u_lim)
            t_min = None if leaving_lo_blk else solve_earliest_quadratic_crossing(m, lo, d_loss_s, d_loss_0, u_lim)
            u_seg = u_lim
            hit: str | None = None
            if t_max is not None:
                u_seg = t_max
                hit = "MAX"
            if t_min is not None and t_min < u_seg:
                u_seg = t_min
                hit = "MIN"
            i_in = _integrate_linear(qi, s_in, u_seg)
            i_out = _integrate_linear(qo, s_out, u_seg)
            i_loss = _integrate_linear(ql, s_loss, u_seg)
            acc_in += i_in
            loss += i_loss
            blocked_out += i_out
            unaccepted_out += i_out
            if hit == "MAX":
                m = hi
                _record_crossing(tau + u_seg, "MAX")
            elif hit == "MIN":
                m = lo
                _record_crossing(tau + u_seg, "MIN")
            else:
                m = _clamp_mass(m + i_in - i_loss, lo, hi)
            tau += u_seg
            continue

        if mode == "MAX_CLAMP":
            b_net = qi - qo - ql
            a_net = s_in - s_out - s_loss
            u_flip_hi = (-b_net / a_net) if (a_net > 0.0 and b_net < 0.0) else None
            stay_clamped_flip = u_flip_hi is not None and math.isfinite(u_flip_hi) and u_flip_hi <= time_eps
            if (b_net < 0.0 and not stay_clamped_flip) or (b_net == 0.0 and a_net < 0.0):
                mode = "FREE"
                continue
            u_seg = h
            leave = False
            if a_net < 0.0:
                u_leave = -b_net / a_net
                if math.isfinite(u_leave) and u_leave <= time_eps:
                    mode = "FREE"
                    continue
                if math.isfinite(u_leave) and u_leave < h - time_eps:
                    u_seg = u_leave
                    leave = True
            i_in = _integrate_linear(qi, s_in, u_seg)
            i_out = _integrate_linear(qo, s_out, u_seg)
            i_loss = _integrate_linear(ql, s_loss, u_seg)
            cap_in = i_out + i_loss
            if cap_in > i_in:
                cap_in = i_in
            excess = i_in - cap_in
            acc_in += cap_in
            acc_out += i_out
            loss += i_loss
            if rule == "throttle":
                throttled += excess
            else:
                diverted += excess
            m = hi
            tau += u_seg
            if leave:
                mode = "FREE"
            continue

        if mode == "MIN_CLAMP":
            # Split at interior crossover where r_in(u) == r_loss(u) so effective loss is linear per sub-piece.
            u_lim = h
            d_loss_0 = qi - ql
            d_loss_s = s_in - s_loss
            if d_loss_s != 0.0:
                u_cross = -d_loss_0 / d_loss_s
                if math.isfinite(u_cross) and time_eps < u_cross < u_lim - time_eps:
                    u_lim = u_cross
            # Use midpoint sign over (0, u_lim) so 0 < u_cross <= time_eps rounding never flips the regime.
            loss_exceeds_in = (d_loss_0 + 0.5 * d_loss_s * u_lim) < 0.0

            b_net = qi - qo - ql
            a_net = s_in - s_out - s_loss
            u_flip_lo = (-b_net / a_net) if (a_net < 0.0 and b_net > 0.0) else None
            stay_clamped_flip = u_flip_lo is not None and math.isfinite(u_flip_lo) and u_flip_lo <= time_eps
            if not loss_exceeds_in and (
                (b_net > 0.0 and not stay_clamped_flip) or (b_net == 0.0 and a_net > 0.0)
            ):
                mode = "FREE"
                continue
            leave = False
            u_seg = u_lim
            if not loss_exceeds_in and a_net > 0.0:
                u_leave = -b_net / a_net
                if math.isfinite(u_leave) and u_leave <= time_eps:
                    mode = "FREE"
                    continue
                if math.isfinite(u_leave) and u_leave < u_lim - time_eps:
                    u_seg = u_leave
                    leave = True

            i_in = _integrate_linear(qi, s_in, u_seg)
            i_out = _integrate_linear(qo, s_out, u_seg)
            if loss_exceeds_in:
                acc_in += i_in
                loss += i_in
                unaccepted_out += i_out
            else:
                i_loss = _integrate_linear(ql, s_loss, u_seg)
                eff_loss = i_in if i_loss > i_in else i_loss
                cap_out = max(0.0, i_in - eff_loss)
                if cap_out > i_out:
                    cap_out = i_out
                acc_in += i_in
                loss += eff_loss
                acc_out += cap_out
                unaccepted_out += i_out - cap_out
            m = lo
            tau += u_seg
            if leave:
                mode = "FREE"
            continue

        # FREE mode: exact sign comparisons on (b_net, a_net); u_leave <= time_eps avoids FREE<->CLAMP oscillation.
        b_net = qi - qo - ql
        a_net = s_in - s_out - s_loss
        u_leave_hi = (-b_net / a_net) if (a_net < 0.0 and b_net > 0.0) else None
        u_leave_lo = (-b_net / a_net) if (a_net > 0.0 and b_net < 0.0) else None
        flip_hi_now = u_leave_hi is not None and math.isfinite(u_leave_hi) and u_leave_hi <= time_eps
        flip_lo_now = u_leave_lo is not None and math.isfinite(u_leave_lo) and u_leave_lo <= time_eps

        if hi == lo:
            # Degenerate zero-headroom tank with identical u_leave <= time_eps oscillation guard.
            if (b_net > 0.0 and not flip_hi_now) or (b_net == 0.0 and a_net > 0.0) or flip_lo_now:
                if not (tau <= time_eps and initial_clamped_bound == "MAX"):
                    _record_crossing(tau, "MAX")
                if rule == "block":
                    _maybe_latch(tau, "MAX")
                    mode = "MAX_BLOCK"
                else:
                    mode = "MAX_CLAMP"
            elif (b_net < 0.0 and not flip_lo_now) or (b_net == 0.0 and a_net < 0.0) or flip_hi_now:
                if not (tau <= time_eps and initial_clamped_bound == "MIN"):
                    _record_crossing(tau, "MIN")
                if rule == "block":
                    _maybe_latch(tau, "MIN")
                    mode = "MIN_BLOCK"
                else:
                    mode = "MIN_CLAMP"
            else:
                i_in = _integrate_linear(qi, s_in, h)
                i_out = _integrate_linear(qo, s_out, h)
                i_loss = _integrate_linear(ql, s_loss, h)
                acc_in += i_in
                acc_out += i_out
                loss += i_loss
                m = hi
                tau += h
            continue

        at_hi_push = m >= hi - mass_eps and ((b_net > 0.0 and not flip_hi_now) or (b_net == 0.0 and a_net > 0.0))
        at_lo_push = m <= lo + mass_eps and ((b_net < 0.0 and not flip_lo_now) or (b_net == 0.0 and a_net < 0.0))

        if at_hi_push:
            m = hi
            if not (tau <= time_eps and initial_clamped_bound == "MAX"):
                _record_crossing(tau, "MAX")
            if rule == "block":
                _maybe_latch(tau, "MAX")
                mode = "MAX_BLOCK"
            else:
                mode = "MAX_CLAMP"
            continue

        if at_lo_push:
            m = lo
            if not (tau <= time_eps and initial_clamped_bound == "MIN"):
                _record_crossing(tau, "MIN")
            if rule == "block":
                _maybe_latch(tau, "MIN")
                mode = "MIN_BLOCK"
            else:
                mode = "MIN_CLAMP"
            continue

        leaving_hi = m >= hi - mass_eps and ((b_net == 0.0 and a_net < 0.0) or flip_hi_now)
        leaving_lo = m <= lo + mass_eps and ((b_net == 0.0 and a_net > 0.0) or flip_lo_now)
        t_max = None if leaving_hi else solve_earliest_quadratic_crossing(m, hi, a_net, b_net, h)
        t_min = None if leaving_lo else solve_earliest_quadratic_crossing(m, lo, a_net, b_net, h)
        u_seg = h
        hit = None
        if t_max is not None:
            u_seg = t_max
            hit = "MAX"
        if t_min is not None and t_min < u_seg:
            u_seg = t_min
            hit = "MIN"

        i_in = _integrate_linear(qi, s_in, u_seg)
        i_out = _integrate_linear(qo, s_out, u_seg)
        i_loss = _integrate_linear(ql, s_loss, u_seg)
        acc_in += i_in
        acc_out += i_out
        loss += i_loss

        if hit == "MAX":
            m = hi
            tau += u_seg
            _record_crossing(tau, "MAX")
            if rule == "block":
                _maybe_latch(tau, "MAX")
                mode = "MAX_BLOCK"
            else:
                mode = "MAX_CLAMP"
        elif hit == "MIN":
            m = lo
            tau += u_seg
            _record_crossing(tau, "MIN")
            if rule == "block":
                _maybe_latch(tau, "MIN")
                mode = "MIN_BLOCK"
            else:
                mode = "MIN_CLAMP"
        else:
            m = _clamp_mass(m + i_in - i_out - i_loss, lo, hi)
            tau += u_seg

    # Only keep the latch if it remains active past the end of this segment.
    out_latch: BlockLatch | None = None
    if latch is not None and latch.expires_at_s > t_end_abs + time_eps:
        out_latch = latch
    ending_clamped: str | None = None
    if mode == "MAX_CLAMP":
        ending_clamped = "MAX"
    elif mode == "MIN_CLAMP":
        ending_clamped = "MIN"

    # Ensure closing mass stays strictly inside [min_kg, max_kg].
    closing = _clamp_mass(m, lo, hi)
    mass_residual = closing - (op + acc_in - acc_out - loss)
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
        "requested_inflow_kg": req_in_total,
        "requested_outflow_kg": req_out_total,
        "mass_residual_kg": mass_residual,
        "crossing_occurred": bool(crossing_times_s),
        "crossing_times_s": crossing_times_s,
        "crossing_bounds": crossing_bounds,
        "crossing_time_s": crossing_times_s[0] if crossing_times_s else None,
        "crossing_bound": crossing_bounds[0] if crossing_bounds else None,
        "rule_applied": rule if crossing_times_s or active_block is not None else "none",
        "active_block": out_latch,
        "ending_clamped_bound": ending_clamped,
    }


def integrate_piecewise_linear_schedule(
    opening_kg: float,
    segments: Sequence[Mapping[str, Any]],
    rule: str,
    active_block: BlockLatch | None = None,
    *,
    tank_id: str = "",
    block_expires_at_s: float | None = None,
) -> dict[str, Any]:
    """Integrate contiguous piecewise-linear segments with optional limit steps at knots.

    Each segment mapping provides `t_start_s`, `t_end_s`, `min_kg`, `max_kg`,
    `in0`, `in_slope`, `out0`, `out_slope`, `loss0`, `loss_slope`. Simultaneous
    rate knots, bound changes, and contact events share the exact boundary time.
    """
    if not segments:
        raise ValueError("segments must be non-empty")
    m = _as_finite_float(opening_kg, "opening_kg")
    totals = {k: 0.0 for k in _DISPOSITION_KEYS}
    req_in = 0.0
    req_out = 0.0
    crossing_times_s: list[float] = []
    crossing_bounds: list[str] = []
    latch = active_block
    clamped: str | None = None
    prev_end: float | None = None

    # Default latch expiry to the end of the entire schedule so segment knots never release blocks early.
    effective_block_expires_at_s = (
        block_expires_at_s
        if block_expires_at_s is not None
        else _as_finite_float(segments[-1]["t_end_s"], f"segments[{len(segments) - 1}].t_end_s")
    )

    for idx, seg in enumerate(segments):
        t_start = _as_finite_float(seg["t_start_s"], f"segments[{idx}].t_start_s")
        t_end = _as_finite_float(seg["t_end_s"], f"segments[{idx}].t_end_s")
        if t_end <= t_start:
            raise ValueError(f"segments[{idx}] must have t_end_s > t_start_s")
        if prev_end is not None and abs(t_start - prev_end) > _TIME_TOL * max(1.0, prev_end):
            raise ValueError(f"segments[{idx}] is not contiguous with previous segment end")
        min_kg = _as_finite_float(seg["min_kg"], f"segments[{idx}].min_kg")
        max_kg = _as_finite_float(seg["max_kg"], f"segments[{idx}].max_kg")
        m = _clamp_mass(m, min_kg, max_kg)

        res = integrate_linear_ramp_segment(
            opening_kg=m,
            min_kg=min_kg,
            max_kg=max_kg,
            in0=seg["in0"],
            in_slope=seg.get("in_slope", 0.0),
            out0=seg["out0"],
            out_slope=seg.get("out_slope", 0.0),
            loss0=seg.get("loss0", 0.0),
            loss_slope=seg.get("loss_slope", 0.0),
            dt_s=t_end - t_start,
            rule=rule,
            active_block=latch,
            t_offset_s=t_start,
            block_expires_at_s=effective_block_expires_at_s,
            tank_id=tank_id,
            initial_clamped_bound=clamped,
        )
        m = res["closing_kg"]
        latch = res["active_block"]
        clamped = res["ending_clamped_bound"]
        for key in _DISPOSITION_KEYS:
            totals[key] += res[key]
        req_in += res["requested_inflow_kg"]
        req_out += res["requested_outflow_kg"]
        for ts, bd in zip(res["crossing_times_s"], res["crossing_bounds"]):
            if (
                crossing_times_s
                and crossing_bounds[-1] == bd
                and abs(crossing_times_s[-1] - ts) <= _TIME_TOL * max(1.0, ts)
            ):
                continue
            crossing_times_s.append(ts)
            crossing_bounds.append(bd)
        prev_end = t_end

    op = _as_finite_float(opening_kg, "opening_kg")
    residual = m - (op + totals["accepted_kg"] - totals["accepted_outflow_kg"] - totals["loss_kg"])
    return {
        "opening_kg": op,
        "closing_kg": m,
        **totals,
        "requested_inflow_kg": req_in,
        "requested_outflow_kg": req_out,
        "mass_residual_kg": residual,
        "crossing_occurred": bool(crossing_times_s),
        "crossing_times_s": crossing_times_s,
        "crossing_bounds": crossing_bounds,
        "active_block": latch,
    }


# ----------------------------------------------------------------------------
# Grid parity checker (CrossHair-friendly)
# ----------------------------------------------------------------------------

def check_grid_parity(
    grid_results: Mapping[str, Mapping[str, Any]],
    *,
    tank_rel_tol: float = 1e-9,
    nonlinear_rel_tol: float = 1e-4,
    crossing_abs_tol_s: float = 1e-6,
) -> dict[str, Any]:
    """Compare simulation outputs across time grids and fail closed on any drift or decision flip.

    Each entry in `grid_results` maps a grid label to a dict with:
    - `start_utc`, `end_utc`: exact UTC ISO-8601 window bounds (must match exactly)
    - `tank_totals`: mapping of metric name -> finite float (`<= tank_rel_tol * max(1, |ref|)`)
    - `nonlinear_outputs` (optional): mapping of output name -> finite float (`<= nonlinear_rel_tol * max(1, |ref|)`)
    - `crossing_times_s` (optional): sequence of finite floats (`<= crossing_abs_tol_s` abs drift)
    - `decisions` (optional): sequence of control decisions (zero flips permitted)
    """
    t_tol = _as_finite_float(tank_rel_tol, "tank_rel_tol")
    nl_tol = _as_finite_float(nonlinear_rel_tol, "nonlinear_rel_tol")
    c_tol = _as_finite_float(crossing_abs_tol_s, "crossing_abs_tol_s")
    if t_tol < 0.0 or nl_tol < 0.0 or c_tol < 0.0:
        raise ValueError("Parity tolerances must be non-negative")
    if not isinstance(grid_results, Mapping) or len(grid_results) < 2:
        raise ValueError("grid_results must contain at least two grids to compare")

    items = list(grid_results.items())
    ref_label = items[0][0]
    reasons: list[str] = []
    max_tank_rel = 0.0
    max_nl_rel = 0.0
    max_cross_abs = 0.0
    decision_flips = 0

    parsed_windows: list[tuple[datetime, datetime] | None] = []
    for label, res in items:
        s_raw = res.get("start_utc")
        e_raw = res.get("end_utc")
        if not isinstance(s_raw, str) or not isinstance(e_raw, str) or not s_raw or not e_raw:
            reasons.append(f"{label}: missing UTC window bounds")
            parsed_windows.append(None)
            continue
        try:
            s_dt = _parse_utc_iso(s_raw, f"{label}.start_utc")
            e_dt = _parse_utc_iso(e_raw, f"{label}.end_utc")
        except ValueError:
            reasons.append(f"{label}: invalid UTC window bounds")
            parsed_windows.append(None)
            continue
        if e_dt < s_dt:
            reasons.append(f"{label}: UTC window end precedes start")
            parsed_windows.append(None)
            continue
        parsed_windows.append((s_dt, e_dt))

    for i in range(len(items)):
        l_label, left = items[i]
        l_win = parsed_windows[i]
        l_tanks = left.get("tank_totals")
        l_nl = left.get("nonlinear_outputs", {})
        l_cross = left.get("crossing_times_s", ())
        l_dec = left.get("decisions", ())
        if not isinstance(l_tanks, Mapping):
            reasons.append(f"{l_label}: tank_totals must be a mapping")
            l_tanks = None
        if not isinstance(l_nl, Mapping):
            reasons.append(f"{l_label}: nonlinear_outputs must be a mapping")
            l_nl = None
        if not isinstance(l_cross, (list, tuple)):
            reasons.append(f"{l_label}: crossing_times_s must be a sequence")
            l_cross = None
        if not isinstance(l_dec, (list, tuple)):
            reasons.append(f"{l_label}: decisions must be a sequence")
            l_dec = None

        for j in range(i + 1, len(items)):
            r_label, right = items[j]
            pair_tag = f"{l_label} vs {r_label}"
            r_win = parsed_windows[j]
            if l_win is not None and r_win is not None and l_win != r_win:
                reasons.append(f"{pair_tag}: UTC window mismatch")

            r_tanks = right.get("tank_totals")
            if l_tanks is not None and isinstance(r_tanks, Mapping):
                if set(r_tanks.keys()) != set(l_tanks.keys()):
                    reasons.append(f"{pair_tag}: tank_totals keys mismatch")
                else:
                    for key, rv in l_tanks.items():
                        cv = r_tanks[key]
                        if not (_is_finite_real(rv) and _is_finite_real(cv)):
                            reasons.append(f"{pair_tag}: non-finite tank total {key}")
                            continue
                        rv_f = float(rv)
                        cv_f = float(cv)
                        denom = max(1.0, abs(rv_f))
                        diff = abs(cv_f - rv_f)
                        rel = diff if denom == 1.0 else diff / denom
                        if not math.isfinite(rel):
                            reasons.append(f"{pair_tag}: overflow computing tank drift for {key}")
                            continue
                        if rel > max_tank_rel:
                            max_tank_rel = rel
                        if rel > t_tol:
                            reasons.append(f"{pair_tag}: tank total {key} exceeds tank_rel_tol")

            r_nl = right.get("nonlinear_outputs", {})
            if l_nl is not None and isinstance(r_nl, Mapping):
                if set(r_nl.keys()) != set(l_nl.keys()):
                    reasons.append(f"{pair_tag}: nonlinear_outputs keys mismatch")
                else:
                    for key, rv in l_nl.items():
                        cv = r_nl[key]
                        if not (_is_finite_real(rv) and _is_finite_real(cv)):
                            reasons.append(f"{pair_tag}: non-finite nonlinear output {key}")
                            continue
                        rv_f = float(rv)
                        cv_f = float(cv)
                        denom = max(1.0, abs(rv_f))
                        diff = abs(cv_f - rv_f)
                        rel = diff if denom == 1.0 else diff / denom
                        if not math.isfinite(rel):
                            reasons.append(f"{pair_tag}: overflow computing nonlinear drift for {key}")
                            continue
                        if rel > max_nl_rel:
                            max_nl_rel = rel
                        if rel > nl_tol:
                            reasons.append(f"{pair_tag}: nonlinear output {key} exceeds nonlinear_rel_tol")

            r_cross = right.get("crossing_times_s", ())
            if l_cross is not None and isinstance(r_cross, (list, tuple)):
                if len(r_cross) != len(l_cross):
                    reasons.append(f"{pair_tag}: crossing count mismatch ({len(r_cross)} vs {len(l_cross)})")
                else:
                    for idx, (rt, ct) in enumerate(zip(l_cross, r_cross)):
                        if not (_is_finite_real(rt) and _is_finite_real(ct)):
                            reasons.append(f"{pair_tag}: non-finite crossing time at index {idx}")
                            continue
                        diff = abs(float(ct) - float(rt))
                        if not math.isfinite(diff):
                            reasons.append(f"{pair_tag}: overflow computing crossing drift at index {idx}")
                            continue
                        if diff > max_cross_abs:
                            max_cross_abs = diff
                        if diff > c_tol:
                            reasons.append(f"{pair_tag}: crossing[{idx}] exceeds crossing_abs_tol_s")

            r_dec = right.get("decisions", ())
            if l_dec is not None and isinstance(r_dec, (list, tuple)):
                if len(r_dec) != len(l_dec):
                    flips = max(len(r_dec), len(l_dec)) - min(len(r_dec), len(l_dec))
                    decision_flips += flips
                    reasons.append(f"{pair_tag}: decision count mismatch ({len(r_dec)} vs {len(l_dec)})")
                else:
                    for idx, (rd, cd) in enumerate(zip(l_dec, r_dec)):
                        if not _strict_equal(rd, cd):
                            decision_flips += 1
                            reasons.append(f"{pair_tag}: decision flip at index {idx}")

    return {
        "ok": not reasons,
        "reasons": reasons,
        "reference_grid": ref_label,
        "max_tank_rel_drift": max_tank_rel,
        "max_nonlinear_rel_drift": max_nl_rel,
        "max_crossing_abs_drift_s": max_cross_abs,
        "decision_flips": decision_flips,
    }


# ----------------------------------------------------------------------------
# IntervalControlState + canonical SHA-256 checkpoint
# ----------------------------------------------------------------------------

@dataclass
class IntervalControlState:
    """State spanning logical control intervals across arbitrary numerical substeps."""

    clock_utc: str
    tank_masses_kg: dict[str, float]
    tank_bounds_kg: dict[str, tuple[float, float]]
    control_interval_s: float = 60.0
    epoch_utc: str | None = None
    interval_end_utc: str | None = None
    interval_decided: bool = False
    active_blocks: dict[str, BlockLatch] = field(default_factory=dict)
    clamped_bounds: dict[str, str] = field(default_factory=dict)
    controller_call_count: int = 0
    decisions: list[dict[str, Any]] = field(default_factory=list)
    cumulative_dispositions: dict[str, float] = field(
        default_factory=lambda: {k: 0.0 for k in _DISPOSITION_KEYS}
    )
    crossing_events: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        clk = _parse_utc_iso(self.clock_utc, "clock_utc")
        ci = _as_finite_float(self.control_interval_s, "control_interval_s")
        if ci <= 0.0:
            raise ValueError("control_interval_s must be positive")
        self.control_interval_s = ci
        self.clock_utc = clk.isoformat()

        if self.epoch_utc is None:
            self.epoch_utc = clk.isoformat()
        else:
            ep = _parse_utc_iso(self.epoch_utc, "epoch_utc")
            if ep > clk:
                raise ValueError("epoch_utc cannot follow clock_utc")
            self.epoch_utc = ep.isoformat()

        if self.interval_end_utc is None:
            self.interval_end_utc = (clk + _safe_timedelta(ci, "control_interval_s")).isoformat()
        else:
            ie = _parse_utc_iso(self.interval_end_utc, "interval_end_utc")
            if ie < clk:
                raise ValueError("interval_end_utc cannot precede clock_utc")
            self.interval_end_utc = ie.isoformat()

        if type(self.interval_decided) is not bool:
            raise ValueError("interval_decided must be a strict bool")
        if isinstance(self.controller_call_count, bool) or not isinstance(self.controller_call_count, int):
            raise ValueError("controller_call_count must be a strict int")
        if self.controller_call_count < 0:
            raise ValueError("controller_call_count must be non-negative")

        if not isinstance(self.tank_masses_kg, Mapping) or not isinstance(self.tank_bounds_kg, Mapping):
            raise ValueError("tank_masses_kg and tank_bounds_kg must be mappings")
        if set(self.tank_masses_kg.keys()) != set(self.tank_bounds_kg.keys()):
            raise ValueError("tank_masses_kg and tank_bounds_kg must have identical tank IDs")
        masses: dict[str, float] = {}
        bounds: dict[str, tuple[float, float]] = {}
        for tid in sorted(self.tank_masses_kg):
            key = _require_nonblank_str(tid, "tank_id")
            pair = self.tank_bounds_kg[key]
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ValueError(f"tank_bounds_kg[{key!r}] must be a (min_kg, max_kg) pair")
            lo = _as_finite_float(pair[0], f"tank_bounds_kg[{key!r}][0]")
            hi = _as_finite_float(pair[1], f"tank_bounds_kg[{key!r}][1]")
            if lo < 0.0 or hi < lo:
                raise ValueError(f"Invalid bounds for tank {key!r}")
            m = _as_finite_float(self.tank_masses_kg[key], f"tank_masses_kg[{key!r}]")
            if m < lo or m > hi:
                raise ValueError(f"Tank {key!r} mass {m!r} outside [{lo!r}, {hi!r}]")
            masses[key] = m
            bounds[key] = (lo, hi)
        self.tank_masses_kg = masses
        self.tank_bounds_kg = bounds

        blocks: dict[str, BlockLatch] = {}
        for tid, bl in self.active_blocks.items():
            key = _require_nonblank_str(tid, "active_blocks tank_id")
            if key not in self.tank_masses_kg:
                raise ValueError(f"active_blocks references unknown tank {key!r}")
            if type(bl) is not BlockLatch:
                raise ValueError(f"active_blocks[{key!r}] must be a BlockLatch")
            blocks[key] = bl
        self.active_blocks = blocks

        cbounds: dict[str, str] = {}
        for tid, bd in self.clamped_bounds.items():
            key = _require_nonblank_str(tid, "clamped_bounds tank_id")
            if key not in self.tank_masses_kg:
                raise ValueError(f"clamped_bounds references unknown tank {key!r}")
            if bd not in CONTROL_BOUNDS:
                raise ValueError(f"clamped_bounds[{key!r}] must be one of {CONTROL_BOUNDS}")
            cbounds[key] = bd
        self.clamped_bounds = cbounds

        if not isinstance(self.cumulative_dispositions, Mapping):
            raise ValueError("cumulative_dispositions must be a mapping")
        if set(self.cumulative_dispositions.keys()) != set(_DISPOSITION_KEYS):
            raise ValueError("cumulative_dispositions has missing or unexpected keys")
        self.cumulative_dispositions = {
            k: _as_finite_float(self.cumulative_dispositions[k], f"cumulative_dispositions.{k}")
            for k in _DISPOSITION_KEYS
        }

        if not isinstance(self.decisions, list):
            raise ValueError("decisions must be a list")
        self.decisions = copy.deepcopy(self.decisions)
        if not isinstance(self.crossing_events, list):
            raise ValueError("crossing_events must be a list")
        self.crossing_events = copy.deepcopy(self.crossing_events)

    def _elapsed_s(self, utc_dt: datetime) -> float:
        ep = _parse_utc_iso(self.epoch_utc, "epoch_utc")  # type: ignore[arg-type]
        return (utc_dt - ep).total_seconds()

    def _payload(self) -> dict[str, Any]:
        return {
            "schema": _CHECKPOINT_SCHEMA,
            "epoch_utc": self.epoch_utc,
            "clock_utc": self.clock_utc,
            "control_interval_s": self.control_interval_s,
            "interval_end_utc": self.interval_end_utc,
            "interval_decided": self.interval_decided,
            "active_blocks": {
                tid: bl.to_dict() for tid, bl in sorted(self.active_blocks.items())
            },
            "clamped_bounds": {
                tid: bd for tid, bd in sorted(self.clamped_bounds.items())
            },
            "controller_call_count": self.controller_call_count,
            "decisions": copy.deepcopy(self.decisions),
            "tank_masses_kg": {
                tid: float(val) for tid, val in sorted(self.tank_masses_kg.items())
            },
            "tank_bounds_kg": {
                tid: [float(lo), float(hi)] for tid, (lo, hi) in sorted(self.tank_bounds_kg.items())
            },
            "cumulative_dispositions": {
                k: float(self.cumulative_dispositions[k]) for k in _DISPOSITION_KEYS
            },
            "crossing_events": copy.deepcopy(self.crossing_events),
        }

    def to_checkpoint_bytes(self) -> bytes:
        import hashlib

        payload = self._payload()
        digest = hashlib.sha256(_canonical_json_bytes(payload)).hexdigest()
        envelope = {**payload, "envelope_digest": digest}
        return _canonical_json_bytes(envelope)

    @classmethod
    def from_checkpoint_bytes(cls, data: bytes) -> "IntervalControlState":
        import hashlib

        if not isinstance(data, (bytes, bytearray)):
            raise ValueError("Checkpoint data must be bytes")
        raw = json.loads(data)
        if not isinstance(raw, dict) or raw.get("schema") != _CHECKPOINT_SCHEMA:
            raise ValueError("Invalid time-grid control checkpoint schema")
        expected_digest = raw.pop("envelope_digest", None)
        if not isinstance(expected_digest, str):
            raise ValueError("Missing envelope_digest")
        actual_digest = hashlib.sha256(_canonical_json_bytes(raw)).hexdigest()
        if actual_digest != expected_digest:
            raise ValueError("Time-grid control checkpoint integrity violation")
        if _canonical_json_bytes({**raw, "envelope_digest": expected_digest}) != bytes(data):
            raise ValueError("Noncanonical time-grid control checkpoint bytes")

        expected_keys = {
            "schema",
            "epoch_utc",
            "clock_utc",
            "control_interval_s",
            "interval_end_utc",
            "interval_decided",
            "active_blocks",
            "clamped_bounds",
            "controller_call_count",
            "decisions",
            "tank_masses_kg",
            "tank_bounds_kg",
            "cumulative_dispositions",
            "crossing_events",
        }
        if set(raw.keys()) != expected_keys:
            raise ValueError("Time-grid control checkpoint has unexpected or missing keys")
        if not isinstance(raw["active_blocks"], dict):
            raise ValueError("active_blocks must be a dict")
        if not isinstance(raw["clamped_bounds"], dict):
            raise ValueError("clamped_bounds must be a dict")
        if not isinstance(raw["tank_bounds_kg"], dict):
            raise ValueError("tank_bounds_kg must be a dict")
        blocks = {
            tid: BlockLatch.from_dict(bdata) for tid, bdata in raw["active_blocks"].items()
        }
        bounds = {
            tid: (pair[0], pair[1]) for tid, pair in raw["tank_bounds_kg"].items()
        }
        return cls(
            epoch_utc=raw["epoch_utc"],
            clock_utc=raw["clock_utc"],
            control_interval_s=raw["control_interval_s"],
            interval_end_utc=raw["interval_end_utc"],
            interval_decided=raw["interval_decided"],
            active_blocks=blocks,
            clamped_bounds=raw["clamped_bounds"],
            controller_call_count=raw["controller_call_count"],
            decisions=raw["decisions"],
            tank_masses_kg=raw["tank_masses_kg"],
            tank_bounds_kg=bounds,
            cumulative_dispositions=raw["cumulative_dispositions"],
            crossing_events=raw["crossing_events"],
        )

    def advance_to(
        self,
        target_utc: str | datetime,
        *,
        step_seconds: float,
        tank_profiles: Callable[[str, float, float], Mapping[str, float]] | Mapping[str, Mapping[str, float]],
        controller_fn: Callable[[Mapping[str, Any]], Mapping[str, Any]],
        rule: str = "block",
        knot_times_s: Sequence[float] = (),
    ) -> dict[str, Any]:
        """Advance state to `target_utc` using `step_seconds` substeps without extra controller calls.

        Calls `controller_fn` exactly once per logical `control_interval_s` window
        and keeps every latched `BlockLatch` active until `interval_end_utc`, even
        across substeps and mid-interval checkpoint/restart.
        """
        dt_step = _as_finite_float(step_seconds, "step_seconds")
        if dt_step < 1e-6:
            raise ValueError("step_seconds must be at least 1e-6 s (microsecond UTC resolution)")
        if rule not in CROSSING_RULES:
            raise ValueError(f"Unsupported crossing rule: {rule!r}")
        target_dt = (
            target_utc.astimezone(timezone.utc)
            if isinstance(target_utc, datetime)
            else _parse_utc_iso(target_utc, "target_utc")
        )
        if isinstance(target_utc, datetime) and (target_utc.tzinfo is None or target_utc.utcoffset() != timedelta(0)):
            raise ValueError("target_utc must be timezone-aware UTC")

        clock_dt = _parse_utc_iso(self.clock_utc, "clock_utc")
        if target_dt < clock_dt:
            raise ValueError("Cannot advance backwards in time")
        epoch_dt = _parse_utc_iso(self.epoch_utc, "epoch_utc")  # type: ignore[arg-type]
        ie_dt = _parse_utc_iso(self.interval_end_utc, "interval_end_utc")  # type: ignore[arg-type]

        sorted_knots = sorted(
            _as_finite_float(k, "knot_time_s") for k in knot_times_s
        )
        interval_td = _safe_timedelta(self.control_interval_s, "control_interval_s")

        while clock_dt < target_dt:
            # Roll interval forward when starting exactly on interval_end_utc.
            if clock_dt >= ie_dt:
                elapsed_now = (clock_dt - epoch_dt).total_seconds()
                expired = [
                    tid for tid, bl in self.active_blocks.items()
                    if bl.expires_at_s <= elapsed_now + _TIME_TOL * max(1.0, elapsed_now)
                ]
                for tid in expired:
                    del self.active_blocks[tid]
                ie_dt = ie_dt + interval_td
                while ie_dt <= clock_dt:
                    ie_dt = ie_dt + interval_td
                self.interval_end_utc = ie_dt.isoformat()
                self.interval_decided = False

            # Invoke controller exactly once per logical interval.
            if not self.interval_decided:
                snap = {
                    "clock_utc": clock_dt.isoformat(),
                    "interval_end_utc": ie_dt.isoformat(),
                    "tank_masses_kg": copy.deepcopy(self.tank_masses_kg),
                    "active_blocks": {
                        tid: bl.to_dict() for tid, bl in sorted(self.active_blocks.items())
                    },
                }
                dec_payload = dict(controller_fn(snap))
                self.controller_call_count += 1
                self.decisions.append({
                    "interval_start_utc": clock_dt.isoformat(),
                    "interval_end_utc": ie_dt.isoformat(),
                    **copy.deepcopy(dec_payload),
                })
                self.interval_decided = True

            elapsed_start = (clock_dt - epoch_dt).total_seconds()
            ie_elapsed = (ie_dt - epoch_dt).total_seconds()
            remaining_to_target = (target_dt - clock_dt).total_seconds()
            remaining_to_ie = (ie_dt - clock_dt).total_seconds()
            sub_dt = min(dt_step, remaining_to_target, remaining_to_ie)
            for kt in sorted_knots:
                if kt > elapsed_start + _TIME_TOL * max(1.0, elapsed_start):
                    sub_dt = min(sub_dt, kt - elapsed_start)
                    break

            next_dt = clock_dt + _safe_timedelta(sub_dt, "sub_dt")
            if next_dt > target_dt:
                next_dt = target_dt
            if next_dt > ie_dt:
                next_dt = ie_dt
            actual_dt = (next_dt - clock_dt).total_seconds()
            if actual_dt <= 0.0:
                raise ValueError(
                    "Sub-microsecond step or knot cannot advance UTC clock at microsecond resolution"
                )

            for tid in sorted(self.tank_masses_kg):
                lo, hi = self.tank_bounds_kg[tid]
                if callable(tank_profiles):
                    prof = tank_profiles(tid, elapsed_start, elapsed_start + actual_dt)
                else:
                    prof = tank_profiles[tid]
                res = integrate_linear_ramp_segment(
                    opening_kg=self.tank_masses_kg[tid],
                    min_kg=lo,
                    max_kg=hi,
                    in0=prof["in0"],
                    in_slope=prof.get("in_slope", 0.0),
                    out0=prof["out0"],
                    out_slope=prof.get("out_slope", 0.0),
                    loss0=prof.get("loss0", 0.0),
                    loss_slope=prof.get("loss_slope", 0.0),
                    dt_s=actual_dt,
                    rule=rule,
                    active_block=self.active_blocks.get(tid),
                    t_offset_s=elapsed_start,
                    block_expires_at_s=ie_elapsed,
                    tank_id=tid,
                    initial_clamped_bound=self.clamped_bounds.get(tid),
                )
                self.tank_masses_kg[tid] = res["closing_kg"]
                if res["ending_clamped_bound"] is not None:
                    self.clamped_bounds[tid] = res["ending_clamped_bound"]
                else:
                    self.clamped_bounds.pop(tid, None)
                if res["active_block"] is not None:
                    self.active_blocks[tid] = res["active_block"]
                elif tid in self.active_blocks and self.active_blocks[tid].expires_at_s <= elapsed_start + actual_dt + _TIME_TOL * max(1.0, elapsed_start + actual_dt):
                    del self.active_blocks[tid]
                for key in _DISPOSITION_KEYS:
                    self.cumulative_dispositions[key] += res[key]
                for ts, bd in zip(res["crossing_times_s"], res["crossing_bounds"]):
                    ev_utc = (epoch_dt + _safe_timedelta(ts, "crossing_elapsed_s")).isoformat()
                    self.crossing_events.append({
                        "tank_id": tid,
                        "time_utc": ev_utc,
                        "elapsed_s": ts,
                        "bound": bd,
                        "rule": rule,
                    })

            clock_dt = next_dt
            self.clock_utc = clock_dt.isoformat()

            # Expire latches whose interval just ended.
            elapsed_end = (clock_dt - epoch_dt).total_seconds()
            if clock_dt >= ie_dt:
                expired = [
                    tid for tid, bl in self.active_blocks.items()
                    if bl.expires_at_s <= elapsed_end + _TIME_TOL * max(1.0, elapsed_end)
                ]
                for tid in expired:
                    del self.active_blocks[tid]

        return {
            "clock_utc": self.clock_utc,
            "controller_call_count": self.controller_call_count,
            "tank_masses_kg": copy.deepcopy(self.tank_masses_kg),
            "cumulative_dispositions": copy.deepcopy(self.cumulative_dispositions),
            "crossing_events": copy.deepcopy(self.crossing_events),
            "decisions": copy.deepcopy(self.decisions),
            "active_blocks": {
                tid: bl.to_dict() for tid, bl in sorted(self.active_blocks.items())
            },
        }


# ----------------------------------------------------------------------------
# Lazy companion wrappers to equations / paired_transfer (no top-level import)
# ----------------------------------------------------------------------------

def evaluate_nonlinear_blend_rvp(vol_fracs: Sequence[float], rvps_psi: Sequence[float]) -> float:
    """Evaluate Chevron VPBI RVP blending lazily via `generators.equations`."""
    from generators import equations as eq

    return eq.chevron_rvp_psi(vol_fracs, rvps_psi)


def evaluate_nonlinear_fcc(feed_t_per_day: float, **kwargs: Any) -> dict[str, Any]:
    """Evaluate 4-lump FCC kinetics lazily via `generators.equations`."""
    from generators import equations as eq

    return eq.fcc_evaluate(feed_t_per_day=feed_t_per_day, **kwargs)


def constant_rate_parity_snapshot(
    opening_kg: float,
    min_kg: float,
    max_kg: float,
    inflow_kg_s: float,
    outflow_kg_s: float,
    loss_kg_s: float,
    dt_s: float,
    rule: str,
) -> dict[str, Any]:
    """Compare constant-rate `integrate_linear_ramp_segment` against EQ-02 and J13."""
    from generators import equations as eq
    from generators.paired_transfer import compute_four_dispositions

    j14 = integrate_linear_ramp_segment(
        opening_kg=opening_kg,
        min_kg=min_kg,
        max_kg=max_kg,
        in0=inflow_kg_s,
        in_slope=0.0,
        out0=outflow_kg_s,
        out_slope=0.0,
        loss0=loss_kg_s,
        loss_slope=0.0,
        dt_s=dt_s,
        rule=rule,
    )
    j13 = compute_four_dispositions(
        opening_kg=opening_kg,
        min_kg=min_kg,
        max_kg=max_kg,
        inflow_kg_s=inflow_kg_s,
        outflow_kg_s=outflow_kg_s,
        loss_kg_s=loss_kg_s,
        dt_s=dt_s,
        rule=rule,
    )
    eq02 = eq.step_tank_with_exact_crossing(
        opening_mass_kg=opening_kg,
        min_mass_kg=min_kg,
        max_mass_kg=max_kg,
        inflow_rate_kg_s=inflow_kg_s,
        outflow_rate_kg_s=outflow_kg_s,
        dt_s=dt_s,
        loss_rate_kg_s=loss_kg_s,
        rule=rule,
    )
    return {"j14": j14, "j13": j13, "eq02": eq02}
