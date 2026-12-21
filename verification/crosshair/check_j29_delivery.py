"""CrossHair symbolic contract checks for J29 customer delivery contracts (ADR-0090).

Pure Python stdlib + evaluations.j29_customer_delivery only. Zero runtime deps.
Every property asserts explicit outcomes and domain rejections rather than
swallowing ValueError vacuously. Six checks run as symbolic searches and eight
finite checks end in ``_boundary``; zero-counterexample CrossHair runs are not
formal proofs.

Run via:
    uv run --no-project --python 3.12 \
        --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
        python -m crosshair check --report_all --per_condition_timeout=30 \
        verification.crosshair.check_j29_delivery
"""
from __future__ import annotations

from evaluations.j29_customer_delivery import (
    CLASSIFICATION,
    REQUIRED_BASIS,
    REQUIRED_CURRENCY,
    build_j29_delivery_source,
    check_cumulative_release_draw,
    check_duplicate_charge_guard,
    check_unit_scope,
    compare_before_after_replacement,
    parse_j29_source,
    reconcile_partial_service_order,
    reconcile_split_delivery_cents,
    validate_r01_r05_bundle,
    verify_j29_quality_and_identity,
    verify_j29_tickets_exact,
)
from evaluations.j29_harness import (
    _check_expected_delivery_keys,
    _verify_grant_chain_ok,
    evaluate_t60_decision_view,
)

_VALID_DIGEST = "a" * 64
_REVIEW_BASE = build_j29_delivery_source()
_REVIEW_PARSED = parse_j29_source(_REVIEW_BASE)
_REVIEW_CTRL = {
    "order_id": "CONTROL",
    "qty_a_bbl": 100,
    "qty_b_bbl": 50,
    "agreed_cents_bbl": 10400,
    "invoiced_cents_bbl": 10400,
    "cost_cents_bbl": 8900,
    "freight_a_cents": 20000,
    "waiting_a_cents": 0,
    "freight_b_cents": 10000,
    "waiting_b_cents": 0,
}


def prop_unit_scope_exact_match(basis: str, currency: str) -> bool:
    """
    post: __return__
    """
    ok, reasons = check_unit_scope({"basis": basis, "currency": currency})
    basis_ok = basis == REQUIRED_BASIS
    curr_ok = currency == REQUIRED_CURRENCY
    if basis_ok and curr_ok:
        return ok and reasons == ()
    return (
        (not ok)
        and (("INVALID_BASIS" in reasons) == (not basis_ok))
        and (("INVALID_CURRENCY" in reasons) == (not curr_ok))
    )


def prop_unit_scope_rejects_known_bad_strings_boundary(which: int) -> bool:
    """
    pre: 0 <= which <= 6
    post: __return__
    """
    bad_scopes = [
        {"basis": "kg", "currency": REQUIRED_CURRENCY},
        {"basis": "bbl", "currency": REQUIRED_CURRENCY},
        {"basis": "NET_STD_BBL_60F", "currency": REQUIRED_CURRENCY},
        {"basis": REQUIRED_BASIS + " ", "currency": REQUIRED_CURRENCY},
        {"basis": REQUIRED_BASIS, "currency": "USD"},
        {"basis": REQUIRED_BASIS, "currency": REQUIRED_CURRENCY + " "},
        "not-a-dict",
    ]
    ok, reasons = check_unit_scope(bad_scopes[which])
    return (not ok) and len(reasons) >= 1


def prop_cumulative_release_draw_invariants(
    opening: int,
    heel: int,
    used: int,
    old_cap: int,
    new_cap: int,
    request: int,
) -> bool:
    """
    pre: 0 <= heel <= opening <= 10000
    pre: 0 <= used <= old_cap <= new_cap <= opening
    pre: used <= opening - heel
    pre: 1 <= request <= 10000
    post: __return__
    """
    stock = opening - used
    allowed, after_stock, new_used, headroom_left = check_cumulative_release_draw(
        opening, heel, stock, used, old_cap, new_cap, request
    )
    fits_stock = stock - request >= heel
    fits_cap = used + request <= new_cap
    if allowed != (fits_stock and fits_cap):
        return False
    if allowed:
        moved_ok = (after_stock == stock - request) and (new_used == used + request)
    else:
        moved_ok = (after_stock == stock) and (new_used == used)
    return (
        moved_ok
        and after_stock >= heel
        and new_used <= new_cap
        and after_stock + new_used == opening
        and headroom_left >= 0
        and headroom_left + new_used == new_cap
        and headroom_left == (new_cap - old_cap) + (old_cap - used) - (new_used - used)
    )


def prop_replacement_grant_cannot_replenish_used(
    used: int,
    old_cap: int,
    new_cap: int,
    request: int,
) -> bool:
    """
    pre: 0 < used <= old_cap <= new_cap <= 1000
    pre: 1 <= request <= 1000
    post: __return__
    """
    opening = 1000
    heel = 0
    stock = opening - used
    allowed, _after, new_used, _left = check_cumulative_release_draw(
        opening, heel, stock, used, old_cap, new_cap, request
    )
    if used + request > new_cap:
        return (not allowed) and new_used == used
    return allowed and new_used == used + request


def prop_reconcile_split_delivery_conservation(
    qty_a: int,
    qty_b: int,
    agreed_cents: int,
    extra_invoice_cents: int,
    cost_cents: int,
    freight_a: int,
    waiting_a: int,
    freight_b: int,
    waiting_b: int,
    rep_qty: int,
    rep_extra: int,
) -> bool:
    """
    pre: 0 <= qty_a <= 5000 and 0 <= qty_b <= 5000
    pre: 0 <= agreed_cents <= 50000 and 0 <= extra_invoice_cents <= 10000
    pre: 0 <= cost_cents <= 50000
    pre: 0 <= freight_a <= 500000 and 0 <= waiting_a <= 500000
    pre: 0 <= freight_b <= 500000 and 0 <= waiting_b <= 500000
    pre: 0 <= rep_qty <= qty_a + qty_b and 0 <= rep_extra <= 50000
    post: __return__
    """
    invoiced_cents = agreed_cents + extra_invoice_cents
    rec = reconcile_split_delivery_cents(
        qty_a,
        qty_b,
        agreed_cents,
        invoiced_cents,
        cost_cents,
        freight_a,
        waiting_a,
        freight_b,
        waiting_b,
        rep_qty,
        rep_extra,
    )
    total_qty = qty_a + qty_b
    gross = total_qty * invoiced_cents
    net = total_qty * agreed_cents
    cost = total_qty * cost_cents
    transport = freight_a + waiting_a + freight_b + waiting_b
    replacement = rep_qty * rep_extra
    return (
        rec["total_qty_bbl"] == total_qty
        and rec["gross_revenue_cents"] == gross
        and rec["net_revenue_cents"] == net
        and rec["credit_cents"] == gross - net
        and rec["cost_cents"] == cost
        and rec["freight_base_cents"] == freight_a + freight_b
        and rec["waiting_cents"] == waiting_a + waiting_b
        and rec["transport_total_cents"] == transport
        and rec["replacement_extra_cents"] == replacement
        and rec["issued_contribution_cents"] == gross - cost - transport
        and rec["corrected_contribution_cents"] == net - cost - transport - replacement
    )


def prop_duplicate_posting_key_rejected_boundary(dup_posting: bool, dup_charge: bool) -> bool:
    """
    post: __return__
    """
    entries = [
        {"source": "INV-1", "debit": "receivable", "credit": "sales", "cents": 100},
        {
            "source": "INV-1" if dup_posting else "CM-1",
            "debit": "receivable" if dup_posting else "sales",
            "credit": "sales" if dup_posting else "receivable",
            "cents": 50,
        },
        {"receipt_id": "POD-1", "charge_type": "waiting", "cents": 10},
        {
            "receipt_id": "POD-1" if dup_charge else "POD-2",
            "charge_type": "waiting",
            "cents": 20,
        },
    ]
    try:
        ok = check_duplicate_charge_guard(entries)
    except ValueError:
        return dup_posting or dup_charge
    return ok and (not dup_posting) and (not dup_charge)


def prop_r01_r05_no_partial_drop_boundary(
    r01_ok: bool,
    r02_ok: bool,
    r03_ok: bool,
    r04_ok: bool,
    r05_ok: bool,
) -> bool:
    """
    post: __return__
    """
    manifest = {
        "basis": REQUIRED_BASIS if r02_ok else "kg",
        "currency": REQUIRED_CURRENCY,
        "world": "PPC-WORLD-V1",
        "branch": "j29-split-diesel-2026-06",
        "period": "2026-06",
        "order": "ORD-2026-06-ULSD-2901",
        "lot": "LOT-2026-06-ULSD-2901",
        "classification": CLASSIFICATION,
        "scope_collision": False,
        "grant_backdated": False,
        "grant_revoked": False,
    }
    expected_files = {"j29.json": _VALID_DIGEST}
    actual_files = (
        {"j29.json": _VALID_DIGEST}
        if r01_ok
        else {"j29.json": _VALID_DIGEST, "extra.json": _VALID_DIGEST}
    )
    expected_scope = {
        "world": "PPC-WORLD-V1",
        "branch": "j29-split-diesel-2026-06",
        "period": "2026-06",
        "order": "ORD-2026-06-ULSD-2901",
        "classification": CLASSIFICATION,
    }
    res = validate_r01_r05_bundle(
        manifest,
        actual_files,
        expected_files,
        grant_ok=r03_ok,
        cell_checks=[True, r04_ok],
        model_run_ok=r05_ok,
        expected_scope=expected_scope,
        expected_lot="LOT-2026-06-ULSD-2901",
    )
    expected_all = r01_ok and r02_ok and r03_ok and r04_ok and r05_ok
    return (
        res["passed"] == expected_all
        and res["checks"]["R01"] == r01_ok
        and res["checks"]["R02"] == r02_ok
        and res["checks"]["R03"] == r03_ok
        and res["checks"]["R04"] == r04_ok
        and res["checks"]["R05"] == r05_ok
        and (len(res["rejections"]) == 0) == expected_all
    )


def prop_reconcile_rejects_negative_and_underbill(
    agreed: int,
    invoiced: int,
    waiting_a: int,
    rep_qty: int,
) -> bool:
    """
    pre: -10 <= agreed <= 200
    pre: -10 <= invoiced <= 200
    pre: -10 <= waiting_a <= 50
    pre: 0 <= rep_qty <= 210
    post: __return__
    """
    invalid = agreed < 0 or invoiced < agreed or waiting_a < 0 or rep_qty > 200
    try:
        reconcile_split_delivery_cents(
            100, 100, agreed, invoiced, 50, 10, waiting_a, 10, 0, rep_qty, 5
        )
    except ValueError:
        return invalid
    return not invalid


def prop_partial_service_restoration_conservation(
    contract_bbl: int,
    own_bbl: int,
    rep_bbl: int,
    agreed_cents: int,
    cost_cents: int,
    freight_cents: int,
    waiting_cents: int,
    penalty_cents: int,
    rep_extra_cents: int,
) -> bool:
    """
    pre: 1 <= contract_bbl <= 1000
    pre: 0 <= own_bbl <= contract_bbl
    pre: 0 <= rep_bbl <= contract_bbl - own_bbl
    pre: 0 <= agreed_cents <= 50000 and 0 <= cost_cents <= 50000
    pre: 0 <= freight_cents <= 500000 and 0 <= waiting_cents <= 500000
    pre: 0 <= penalty_cents <= 10000 and 0 <= rep_extra_cents <= 10000
    post: __return__
    """
    rec = reconcile_partial_service_order(
        contract_bbl=contract_bbl,
        own_delivered_bbl=own_bbl,
        replacement_qty_bbl=rep_bbl,
        agreed_cents_bbl=agreed_cents,
        cost_cents_bbl=cost_cents,
        freight_cents=freight_cents,
        waiting_cents=waiting_cents,
        shortfall_penalty_cents_bbl=penalty_cents,
        replacement_extra_cents_bbl=rep_extra_cents,
    )
    fulfilled = own_bbl + rep_bbl
    initial_shortfall = contract_bbl - own_bbl
    remaining = contract_bbl - fulfilled
    revenue = fulfilled * agreed_cents
    rep_extra = rep_bbl * rep_extra_cents
    cost = own_bbl * cost_cents + rep_bbl * cost_cents + rep_extra
    transport = freight_cents + waiting_cents
    penalty = remaining * penalty_cents
    return (
        rec["own_delivered_bbl"] + rec["initial_shortfall_bbl"] == contract_bbl
        and rec["initial_shortfall_bbl"] == initial_shortfall
        and rec["own_delivered_bbl"] + rec["replacement_qty_bbl"] == rec["fulfilled_qty_bbl"]
        and rec["fulfilled_qty_bbl"] + rec["remaining_shortfall_bbl"] == contract_bbl
        and rec["service_restored"] == (remaining == 0)
        and rec["revenue_cents"] == revenue
        and rec["replacement_extra_cents"] == rep_extra
        and rec["cost_cents"] == cost
        and rec["freight_cents"] == freight_cents
        and rec["waiting_cents"] == waiting_cents
        and rec["transport_total_cents"] == transport
        and rec["shortfall_penalty_cents"] == penalty
        and rec["contribution_cents"] == revenue - cost - transport - penalty
    )


def prop_total_net_restoration_cost_boundary(k: int) -> bool:
    """Finite bound 1..80 bbl: net_restoration_cost_cents equals total added cost less avoided penalty.

    pre: 1 <= k <= 80
    post: __return__
    """
    r = compare_before_after_replacement(
        qty_a_bbl=200,
        qty_b_bbl=120,
        agreed_cents_bbl=10500,
        invoiced_cents_bbl=10750,
        cost_cents_bbl=8900,
        freight_a_cents=40000,
        waiting_a_cents=0,
        freight_b_cents=24000,
        waiting_b_cents=9500,
        replacement_qty_bbl=k,
        replacement_extra_cents_bbl=500,
        control_line=_REVIEW_CTRL,
        contract_bbl=400,
        shortfall_penalty_cents_bbl=650,
    )
    revenue_delta = r["after"]["revenue_cents"] - r["before"]["revenue_cents"]
    return r["net_restoration_cost_cents"] == revenue_delta - r["delta_contribution_cents"]


def prop_grant_consistency_boundary(last_cap: int) -> bool:
    """Finite bound 399..1200 bbl: ticket replay and _verify_grant_chain_ok agree exactly on == 400.

    pre: 399 <= last_cap <= 1200
    post: __return__
    """
    doc = {
        **_REVIEW_BASE,
        "grants": [
            _REVIEW_BASE["grants"][0],
            {**_REVIEW_BASE["grants"][1], "cumulative_bbl": last_cap},
        ],
    }
    try:
        verify_j29_tickets_exact(parse_j29_source(doc))
        tickets_ok = True
    except ValueError:
        tickets_ok = False
    chain_ok = _verify_grant_chain_ok(doc)
    return tickets_ok == chain_ok == (last_cap == 400)


def prop_authorized_schedule_boundary(issued: bool) -> bool:
    """Finite boolean check: quality/identity gate accepts issued and rejects cancelled schedule.

    Calls parse_j29_source and verify_j29_quality_and_identity directly (skipping the
    JSON round-trip so CrossHair finishes within its timeout); full replay_j29_delivery
    is tested in unittest.

    post: __return__
    """
    data = {
        **_REVIEW_BASE,
        "schedule": [
            _REVIEW_BASE["schedule"][0],
            {**_REVIEW_BASE["schedule"][1], "state": "issued" if issued else "cancelled"},
        ],
    }
    try:
        verify_j29_quality_and_identity(parse_j29_source(data))
    except ValueError:
        return not issued
    return issued


def prop_independent_population_boundary(available: bool) -> bool:
    """Finite boolean check: empty expected keys return UNKNOWN, non-empty matching returns COMPLETE.

    post: __return__
    """
    keys = ["POD-2901-1"] if available else []
    status = _check_expected_delivery_keys(keys, list(keys))["status"]
    return status == ("COMPLETE" if available else "UNKNOWN")


def prop_relied_on_unseen_boundary(seen: bool) -> bool:
    """Finite boolean check: reliance_complete equals seen for a delivered, present rationale.

    post: __return__
    """
    msgs = [
        {
            "msg_id": "M0",
            "kind": "rationale",
            "is_copy": False,
            "present": True,
            "rationale_text": "Change the slot.",
            "seen": seen,
            "delivered": "2026-06-15T13:00:00-05:00",
        }
    ]
    reliance = evaluate_t60_decision_view(msgs, _REVIEW_PARSED, "2026-06-15T17:00:00-05:00")[
        "reliance_complete"
    ]
    return reliance is seen
