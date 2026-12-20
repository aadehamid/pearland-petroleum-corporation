"""CrossHair symbolic contract checks for J26 June 2026 ledger contracts (ADR-0090).

Pure Python only; zero added runtime dependencies. Every property uses 1-2
symbolic arguments and verifies domain rejections explicitly instead of
swallowing ValueError vacuously.

Run via:
    PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 \
        --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
        python -m crosshair check --report_all --per_condition_timeout=10 \
        verification.crosshair.check_j26_ledger
"""
from __future__ import annotations

import math

from evaluations.j26_june_ledger import (
    MAX_SAFE_INT,
    OWNER_STATUS_CONFIRMED,
    OWNER_STATUS_PENDING,
    ProvisionalDifference,
    add_cents_exact,
    can_settle_provisional,
    check_paired_transfer_tolerance,
    compute_line_total_cents,
    require_strict_finite_real,
    rebuild_ledger_from_transactions,
    D01MovementRecord,
)


def prop_unknown_cost_never_zero(known: bool, unit_cost_cents: int) -> bool:
    """
    post: __return__
    """
    if not known:
        total, status = compute_line_total_cents(500, 1, None)
        return total is None and status == "UNKNOWN_COST"
    expect_error = (
        unit_cost_cents < 0
        or unit_cost_cents > MAX_SAFE_INT
        or 500 * unit_cost_cents > MAX_SAFE_INT
    )
    try:
        total, status = compute_line_total_cents(500, 1, unit_cost_cents)
    except ValueError:
        return expect_error
    return (not expect_error) and status == "KNOWN_COST" and total == 500 * unit_cost_cents


def prop_duplicate_id_never_double_counted(same_id: bool, same_payload: bool) -> bool:
    """
    post: __return__
    """
    r1 = D01MovementRecord(
        lot_id="LOT-44",
        movement_id="S2-M1",
        sample_id="S2-P1",
        disposition_id="DISP-1",
        revision=1,
        recipient_role="Supply Planner",
        recipient_id="planner_1",
        receipt_id="RCPT-1",
        effective_at_utc="2026-06-15T08:00:00Z",
        recorded_at_utc="2026-06-15T08:05:00Z",
        published_at_utc="2026-06-15T09:20:00Z",
        delivered_at_utc="2026-06-15T09:30:00Z",
        indexed_at_utc="2026-06-15T09:31:00Z",
        source_system="logistics_sqlite",
        branch_id="scn-b-s2",
        time_zone="UTC",
        unit="NET_STD_BBL_60F",
        provenance_class="SYNTHETIC",
        quantity_num=10,
        quantity_den=1,
        unit_cost_cents=100,
    )
    r2 = D01MovementRecord(
        lot_id="LOT-44",
        movement_id="S2-M1" if same_id else "S2-M2",
        sample_id="S2-P1",
        disposition_id="DISP-1",
        revision=1,
        recipient_role="Supply Planner",
        recipient_id="planner_1",
        receipt_id="RCPT-1" if same_id else "RCPT-2",
        effective_at_utc="2026-06-15T08:00:00Z",
        recorded_at_utc="2026-06-15T08:05:00Z",
        published_at_utc="2026-06-15T09:20:00Z",
        delivered_at_utc="2026-06-15T09:30:00Z",
        indexed_at_utc="2026-06-15T09:31:00Z",
        source_system="logistics_sqlite",
        branch_id="scn-b-s2",
        time_zone="UTC",
        unit="NET_STD_BBL_60F",
        provenance_class="SYNTHETIC",
        quantity_num=10,
        quantity_den=1,
        unit_cost_cents=100 if same_payload else 200,
    )
    res = rebuild_ledger_from_transactions([r1, r2], cutoff_utc="2026-06-30T23:59:59Z")
    if same_id:
        if same_payload:
            return (
                len(res["active_realized_transactions"]) == 1
                and res["settled_total_cents"] == 1000
                and not res["reconciled"]
            )
        return (
            len(res["active_realized_transactions"]) == 0
            and res["known_realized_subtotal_cents"] == 0
            and not res["reconciled"]
        )
    expected = 2000 if same_payload else 3000
    return (
        len(res["active_realized_transactions"]) == 2
        and res["settled_total_cents"] == expected
        and res["reconciled"]
    )


def prop_paired_transfer_tolerance(residual_kg: float, throughput_kg: float) -> bool:
    """
    post: __return__
    """
    invalid = (
        not math.isfinite(residual_kg)
        or not math.isfinite(throughput_kg)
        or throughput_kg < 0.0
    )
    try:
        actual = check_paired_transfer_tolerance(residual_kg, throughput_kg)
    except ValueError:
        return invalid
    if invalid:
        return False
    expected = abs(residual_kg) <= 1e-9 * max(1.0, throughput_kg)
    return actual == expected


def prop_cents_identity_exact(a_cents: int, b_cents: int) -> bool:
    """
    post: __return__
    """
    out_of_range = (
        a_cents < -MAX_SAFE_INT
        or a_cents > MAX_SAFE_INT
        or b_cents < -MAX_SAFE_INT
        or b_cents > MAX_SAFE_INT
        or (a_cents + b_cents) < -MAX_SAFE_INT
        or (a_cents + b_cents) > MAX_SAFE_INT
    )
    try:
        s1 = add_cents_exact(a_cents, b_cents)
        s2 = add_cents_exact(b_cents, a_cents)
    except ValueError:
        return out_of_range
    return (not out_of_range) and s1 == s2 and s1 == a_cents + b_cents


def prop_provisional_never_self_confirms(has_owner_ref: bool) -> bool:
    """
    post: __return__
    """
    ref = "PLAN-FIN-REF" if has_owner_ref else None
    pending_ok = can_settle_provisional(has_owner_ref, OWNER_STATUS_PENDING) is False
    confirmed_ok = can_settle_provisional(has_owner_ref, OWNER_STATUS_CONFIRMED) == has_owner_ref
    try:
        ProvisionalDifference(
            item_id="P-1",
            record_type="D01_MOVEMENT",
            source_id="S2-M1",
            revision=1,
            reason_code="UNKNOWN_COST",
            detail="Check self-confirm guard",
            expected_cents=None,
            observed_cents=None,
            owner_confirmation_status=OWNER_STATUS_PENDING,
            owner_confirmation_ref=ref,
            settled=True,
        )
        blocked_pending = False
    except ValueError:
        blocked_pending = True
    return pending_ok and confirmed_ok and blocked_pending


def prop_negative_or_nonfinite_qty_rejected(qty_bbl: float) -> bool:
    """
    post: __return__
    """
    invalid = (not math.isfinite(qty_bbl)) or qty_bbl < 0.0
    try:
        out = require_strict_finite_real("qty_bbl", qty_bbl, min_value=0.0)
    except ValueError:
        return invalid
    return (not invalid) and math.isfinite(out) and out >= 0.0 and out == qty_bbl
