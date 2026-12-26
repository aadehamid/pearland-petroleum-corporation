"""The three fidelity tiers of PPC World Model v2 and the check at every change of tier.

Decision: ADR-0094. Property ID: ``WM2-RUN-01``.

* Tier R steps one hour. It runs outside active scenarios.
* Tier C steps one minute. It runs inside an active scenario window.
* Tier D is a dynamic window that the FCC model integrates with SUNDIALS IDAS.

Steps lie on an absolute UTC grid, so a run that stops and goes on steps at the same instants
as a run that does not stop. Every change of tier writes a handoff record with the totals
before and after it. A conserved total may move by at most ``1e-6`` of its size (mass, each
element, sulfur) or ``1e-4`` (energy). The ledger may move by 0 cents, and the pending queue
and outbox state must be the same bytes. A number that is not finite fails. A quantity that
neither tier models is reported as ``NOT_EVALUATED``, never as a pass. A violation stops the
run.

This module is pure: it imports no solver and reads no clock.
"""
from __future__ import annotations

import math
from typing import Any, Iterable, Mapping, Optional, Sequence

TIER_R = "R"
TIER_C = "C"
TIER_D = "D"
SECOND = 1_000_000
STEP_MICROS: dict[str, int] = {TIER_R: 3600 * SECOND, TIER_C: 60 * SECOND}

MASS = "mass_kg"
CARBON = "carbon_kg"
HYDROGEN = "hydrogen_kg"
SULFUR = "sulfur_kg"
ENERGY = "energy_j"
RELATIVE_TOLERANCE: dict[str, float] = {MASS: 1e-6, CARBON: 1e-6, HYDROGEN: 1e-6, SULFUR: 1e-6, ENERGY: 1e-4}
GL_TOLERANCE_CENTS = 0
# The closure residuals the FCC dynamic window reports, and the conserved total each one belongs to.
D_WINDOW_RESIDUALS: dict[str, str] = {
    "max_mass_rel_residual": MASS, "carbon_rel_residual": CARBON, "hydrogen_rel_residual": HYDROGEN,
    "sulfur_rel_residual": SULFUR, "energy_rel_residual": ENERGY,
}

PASS = "PASS"
VIOLATION = "VIOLATION"
NOT_EVALUATED = "NOT_EVALUATED"


class TierHandoffViolation(RuntimeError):
    """A change of tier moved a conserved total, the ledger or the pending state. The run stops."""


def _whole(value: Any) -> bool:
    return type(value) is int


def _number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def window_problems(windows: Any) -> list[str]:
    """Return every reason a list is not a list of scenario windows ``(from, until)`` in microseconds."""
    if type(windows) not in (list, tuple):
        return ["windows: expected a list"]
    found = []
    for index, window in enumerate(windows):
        if type(window) not in (list, tuple) or len(window) != 2 or not all(_whole(edge) for edge in window):
            found.append(f"window {index}: expected two whole numbers of microseconds")
        elif not window[0] < window[1]:
            found.append(f"window {index}: it ends at or before its start")
        elif any(edge % STEP_MICROS[TIER_C] for edge in window):
            found.append(f"window {index}: its edges are not on the one minute grid")
    return found


def tier_at(at: int, windows: Sequence[Sequence[int]]) -> str:
    """Return the tier that steps from ``at``: C inside a scenario window ``[from, until)``, else R."""
    if not _whole(at) or window_problems(windows):
        raise ValueError("Expected an instant and a sound list of scenario windows")
    return TIER_C if any(start <= at < end for start, end in windows) else TIER_R


def next_tier_change(at: int, windows: Sequence[Sequence[int]]) -> Optional[int]:
    """Return the next instant after ``at`` at which the tier changes, or nothing."""
    now = tier_at(at, windows)
    for edge in sorted({edge for window in windows for edge in window if edge > at}):
        if tier_at(edge, windows) != now:
            return edge
    return None


def next_grid(at: int, step: int) -> int:
    """Return the first point of the absolute grid of ``step`` microseconds that is after ``at``."""
    if not (_whole(at) and _whole(step)) or step <= 0:
        raise ValueError("Expected an instant and a step above zero, in whole microseconds")
    return (at // step + 1) * step


def next_boundary(now: int, target: int, candidates: Iterable[Optional[int]]) -> int:
    """Return where the master clock stops next: the earliest of the target and the candidates after ``now``.

    The candidates are the next world event, the next grid point, the next queue event, the
    next control interval and the next change of tier. A candidate of nothing is left out,
    and so is one that is not after ``now``.
    """
    if not (_whole(now) and _whole(target)) or target <= now:
        raise ValueError("The master clock moves forward to a later instant")
    best = target
    for candidate in candidates:
        if candidate is None:
            continue
        if not _whole(candidate):
            raise ValueError("A boundary is a whole number of microseconds")
        if now < candidate < best:
            best = candidate
    return best


def relative_jump(before: float, after: float) -> float:
    """Return how far a total moved, as a part of its size. A size below one counts as one."""
    if not (_number(before) and _number(after)):
        return math.inf
    return abs(after - before) / max(1.0, abs(before))


def quantity_row(name: str, before: Any, after: Any) -> dict[str, Any]:
    """Compare one conserved total across a change of tier."""
    if type(name) is not str or name not in RELATIVE_TOLERANCE:
        raise ValueError(f"{name!r}: not a conserved total of the handoff")
    tolerance = RELATIVE_TOLERANCE[name]
    if before is None and after is None:
        return {"quantity": name, "before": None, "after": None, "relative_jump": None, "tolerance": tolerance,
                "status": NOT_EVALUATED, "reason": "neither tier models this quantity"}
    jump = relative_jump(before, after)
    held = jump <= tolerance
    return {"quantity": name, "before": before if _number(before) else None, "after": after if _number(after) else None,
            "relative_jump": jump if math.isfinite(jump) else None, "tolerance": tolerance,
            "status": PASS if held else VIOLATION,
            "reason": None if held else "the total moved by more than its tolerance, or one side is missing or not finite"}


def handoff_record(*, at_utc: str, from_tier: str, to_tier: str, before: Mapping[str, Any], after: Mapping[str, Any],
                   gl_imbalance_before_cents: Any, gl_imbalance_after_cents: Any, pending_before_sha256: Any,
                   pending_after_sha256: Any, mass_parts_before: Optional[Mapping[str, Any]] = None,
                   mass_parts_after: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """Build the record of one change of tier. ``status`` is ``PASS`` only when nothing moved too far.

    ``mass_parts_before`` and ``mass_parts_after`` give the mass of each tank. Each tank is
    held to the mass tolerance on its own, so mass that moves from one tank to another at a
    change of tier is found although the total stays the same.
    """
    tiers = (TIER_R, TIER_C, TIER_D)
    if from_tier not in tiers or to_tier not in tiers or from_tier == to_tier:
        raise ValueError("A handoff goes from one tier to another")
    if set(before) != set(RELATIVE_TOLERANCE) or set(after) != set(RELATIVE_TOLERANCE):
        raise ValueError(f"A handoff reports exactly {sorted(RELATIVE_TOLERANCE)}, with nothing for a quantity a tier does not model")
    rows = [quantity_row(name, before[name], after[name]) for name in sorted(RELATIVE_TOLERANCE)]
    cents = _whole(gl_imbalance_before_cents) and _whole(gl_imbalance_after_cents)
    gl_held = cents and abs(gl_imbalance_after_cents - gl_imbalance_before_cents) <= GL_TOLERANCE_CENTS \
        and gl_imbalance_after_cents == 0
    digests = type(pending_before_sha256) is str and type(pending_after_sha256) is str and len(pending_before_sha256) == 64
    pending_held = digests and pending_before_sha256 == pending_after_sha256
    violations = [row["quantity"] for row in rows if row["status"] == VIOLATION]
    parts_before, parts_after = dict(mass_parts_before or {}), dict(mass_parts_after or {})
    parts = []
    for name in sorted(set(parts_before) | set(parts_after)):
        jump = relative_jump(parts_before.get(name), parts_after.get(name))
        held = jump <= RELATIVE_TOLERANCE[MASS]
        parts.append({"part": name, "before": parts_before.get(name), "after": parts_after.get(name),
                      "relative_jump": jump if math.isfinite(jump) else None, "status": PASS if held else VIOLATION})
        if not held:
            violations.append(f"{MASS}:{name}")
    if not gl_held:
        violations.append("gl_cents")
    if not pending_held:
        violations.append("pending_state")
    return {
        "at_utc": at_utc, "from_tier": from_tier, "to_tier": to_tier, "quantities": rows, "mass_parts": parts,
        "gl": {"imbalance_before_cents": gl_imbalance_before_cents if cents else None,
               "imbalance_after_cents": gl_imbalance_after_cents if cents else None,
               "tolerance_cents": GL_TOLERANCE_CENTS, "status": PASS if gl_held else VIOLATION},
        "pending_state": {"before_sha256": pending_before_sha256, "after_sha256": pending_after_sha256,
                          "status": PASS if pending_held else VIOLATION},
        "not_evaluated": [row["quantity"] for row in rows if row["status"] == NOT_EVALUATED],
        "violations": violations, "status": VIOLATION if violations else PASS,
    }


def d_window_record(*, from_utc: str, until_utc: str, residuals: Mapping[str, Any]) -> dict[str, Any]:
    """Build the record of one Tier D window from the closure residuals of its integration."""
    if set(residuals) != set(D_WINDOW_RESIDUALS):
        raise ValueError(f"A Tier D window reports exactly {sorted(D_WINDOW_RESIDUALS)}")
    rows = []
    for name in sorted(D_WINDOW_RESIDUALS):
        value, tolerance = residuals[name], RELATIVE_TOLERANCE[D_WINDOW_RESIDUALS[name]]
        held = _number(value) and 0 <= value <= tolerance
        rows.append({"residual": name, "quantity": D_WINDOW_RESIDUALS[name], "value": value if _number(value) else None,
                     "tolerance": tolerance, "status": PASS if held else VIOLATION})
    violations = [row["residual"] for row in rows if row["status"] == VIOLATION]
    return {"from_utc": from_utc, "until_utc": until_utc, "tier": TIER_D, "residuals": rows, "violations": violations,
            "status": VIOLATION if violations else PASS}


def require_pass(record: Mapping[str, Any]) -> None:
    """Stop the run when a handoff or a Tier D window did not hold."""
    if record.get("status") != PASS:
        raise TierHandoffViolation(f"The tier check at {record.get('at_utc') or record.get('from_utc')} did not hold: "
                                   f"{', '.join(record.get('violations') or ['no status'])}")


def expected_tank_mass(opening_kg: float, inflow_kg_s: float, outflow_kg_s: float, loss_kg_s: float, dt_s: float,
                       min_kg: float, max_kg: float) -> float:
    """Return the mass a tank must hold after a step, from the flows alone.

    This is the balance written a second way, without the step function of the kernel: the
    opening mass plus what came in, less what left, kept inside the working bounds.
    """
    values = (opening_kg, inflow_kg_s, outflow_kg_s, loss_kg_s, dt_s, min_kg, max_kg)
    if not all(_number(value) for value in values) or dt_s < 0 or min_kg > max_kg:
        raise ValueError("A tank step needs finite numbers, a step that is not negative and ordered bounds")
    return min(max_kg, max(min_kg, opening_kg + (inflow_kg_s - outflow_kg_s - loss_kg_s) * dt_s))


def tank_step_holds(expected_kg: float, actual_kg: float) -> bool:
    """True when a tank closed a step at the mass its flows give, within the mass tolerance."""
    return relative_jump(expected_kg, actual_kg) <= RELATIVE_TOLERANCE[MASS]
