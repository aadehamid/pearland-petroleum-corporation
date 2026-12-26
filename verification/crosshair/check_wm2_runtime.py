"""CrossHair checks for the pure rules of the World Model v2 Branch runtime.

Property ``WM2-RUN-01`` (issue 267, ADR-0094). Each postcondition states the rule in its own
words: rounding to the cent by half-even, the close gate, the credit limit, the single-writer
matrix, the command envelope and its gates, the order of the resource queue, and the
boundaries of the master clock and of a tier handoff. The tables below are written out by
hand from the ticket and the decision record. They are not read from the code under test.

Zero counterexamples is a bounded check, not a proof (ADR-0090).
"""
from __future__ import annotations

from fractions import Fraction

from integration.v2.fidelity_tiers import handoff_record, next_boundary, next_grid, quantity_row, tier_at
from integration.v2.resource_queue import (
    chargeable_wait_micros,
    interrupts,
    left_waiting,
    may_start,
    order_key,
    slot_serves,
)
from integration.v2.state_authority import command_problems, may_write
from integration.v2.subledger import close_decision, credit_decision, to_cents

_T0 = "2026-05-06T16:00:00.000000Z"
_T0_MICROS = 1_778_083_200_000_000
_HOUR = 3_600_000_000
_MINUTE = 60_000_000

# Numerator, denominator and the whole cents that ROUND_HALF_EVEN gives.
_HALF_EVEN = (
    (1, 2, 0), (3, 2, 2), (5, 2, 2), (7, 2, 4), (-1, 2, 0), (-3, 2, -2), (-5, 2, -2),
    (1, 3, 0), (2, 3, 1), (7, 3, 2), (8, 3, 3), (-7, 3, -2), (-8, 3, -3),
    (10000, 3, 3333), (20000, 3, 6667), (2499, 1000, 2), (2501, 1000, 3), (0, 7, 0),
)

_DOMAINS = (
    "PLANT_PHYSICS", "ENGINEERING_CONFIG", "COMMERCIAL_CRM", "SUPPLY_CHAIN_LOGISTICS", "MAINTENANCE_TAR",
    "WORKFORCE_AUTHORITY", "FINANCE_GL", "ACCESS_GRANTS", "LAB_QUALITY",
)
# Each kind of state and the number of the one domain that writes it.
_WRITER = (
    ("TANK_INVENTORY", 0), ("UNIT_STATE", 0), ("UTILITY_HEADER", 0), ("TRANSIT_BUCKET", 0), ("QUALITY_HOLD_FLAG", 0),
    ("DESIGN_BASIS", 1), ("TAG_DEFINITION", 1),
    ("CUSTOMER_ORDER", 2), ("CONTRACT", 2), ("PRICING_FORMULA", 2), ("DELIVERY_COMMITMENT", 2),
    ("NOMINATION", 3), ("SLOT_RESERVATION", 3), ("TRANSIT_SCHEDULE", 3), ("RESOURCE_QUEUE", 3),
    ("WORK_ORDER", 4), ("CRITICAL_PATH_TASK", 4), ("OPERATIONAL_PERMIT", 4),
    ("ASSIGNMENT", 5), ("DELEGATION", 5), ("SHIFT_ROSTER", 5), ("AUTHORITY_POLICY", 5),
    ("JOURNAL_ENTRY", 6), ("VALUATION_LAYER", 6), ("UNKNOWN_COST_HOLD", 6), ("CREDIT_LIMIT", 6), ("RECEIVABLE", 6),
    ("CREDIT_HOLD", 6), ("FINANCE_OUTBOX", 6),
    ("ACCESS_GRANT", 7), ("REVOCATION", 7), ("DELIVERY_RECEIPT", 7), ("READER_CUTOFF", 7),
    ("SAMPLE", 8), ("ASSAY_RESULT", 8), ("RELEASE_AUTHORIZATION", 8),
)
_GATES = (None, "ACCESS_GRANT", "RELEASE_AUTHORIZATION", "OPERATIONAL_PERMIT")
# Command type, the numbers of the domains that may send it, the number of the domain it goes
# to, and the number of its gate in _GATES (0 for a command that needs no authority record).
_ROUTES = (
    ("SET_QUALITY_HOLD", (8,), 0, 0),
    ("CLEAR_QUALITY_HOLD", (8,), 0, 2),
    ("TRANSFER_PRODUCT", (3,), 0, 0),
    ("START_PERMITTED_WORK", (4,), 0, 3),
    ("POST_JOURNAL_ENTRY", (0, 2, 3, 4), 6, 0),
    ("RECORD_INVENTORY_MOVEMENT", (0, 3), 6, 0),
    ("RESERVE_CREDIT", (2,), 6, 0),
    ("REQUEST_RESOURCE", (0, 2, 4, 8), 3, 0),
    ("RECORD_DELIVERY_RECEIPT", (2, 3, 4, 6, 8), 7, 1),
)
_ENVELOPE_FIELDS = (
    "schema", "command_type", "idempotency_key", "effective_at_utc", "source_domain", "target_domain",
    "authorization_ref", "payload",
)
# The six priority classes, most urgent first. The first four may interrupt work.
_CLASSES = ("SAFETY", "TRIP", "BREAKDOWN", "QUALITY_HOLD", "RUSH", "STANDARD")
# A total before and after a change of tier, and the status of the row. None is a missing side.
_MASS_ROWS = (
    (1_000_000.0, 1_000_001.0, "PASS"), (1_000_000.0, 1_000_001.5, "VIOLATION"),
    (1_000_000.0, 999_999.0, "PASS"), (1_000_000.0, 999_998.5, "VIOLATION"),
    (0.0, 0.0000005, "PASS"), (0.0, 0.000002, "VIOLATION"),
    (1_000_000.0, None, "VIOLATION"), (None, 1_000_000.0, "VIOLATION"), (None, None, "NOT_EVALUATED"),
    (1_000_000.0, float("nan"), "VIOLATION"), (1_000_000.0, float("inf"), "VIOLATION"), (1_000_000.0, True, "VIOLATION"),
)
_ENERGY_ROWS = (
    (1_000_000.0, 1_000_100.0, "PASS"), (1_000_000.0, 1_000_101.0, "VIOLATION"),
    (1_000_000.0, 999_900.0, "PASS"), (1_000_000.0, 999_899.0, "VIOLATION"), (None, None, "NOT_EVALUATED"),
)
# The closed periods on record, the period asked for, and the answer. The first period is 2026-04.
_CLOSE_ROWS = (
    ((), "2026-04", "CLOSED"), ((), "2026-05", "BLOCKED"), (("2026-04",), "2026-05", "CLOSED"),
    (("2026-04",), "2026-04", "BLOCKED"), (("2026-04",), "2026-06", "BLOCKED"),
    (("2026-04", "2026-05"), "2026-05", "BLOCKED"), (("2026-04", "2026-05"), "2026-06", "CLOSED"),
)
_HOLD_PERIODS = (None, "2026-04", "2026-05", "2026-06")


def _envelope(route: int, source: int, gate: int) -> dict:
    name, _, target, _ = _ROUTES[route]
    return {
        "schema": "ppc-command/1", "command_type": name, "idempotency_key": "k1", "effective_at_utc": _T0,
        "source_domain": _DOMAINS[source], "target_domain": _DOMAINS[target],
        "authorization_ref": None if gate == 0 else {"kind": _GATES[gate], "id": "REC-1"}, "payload": {},
    }


def _hold(period):
    return [] if period is None else [{"hold_id": "H1", "period": period, "product": "ULSD", "movement_id": "M1"}]


def _handoff(before_cents, after_cents) -> dict:
    totals = {"mass_kg": 1000.0, "carbon_kg": None, "hydrogen_kg": None, "sulfur_kg": None, "energy_j": None}
    return handoff_record(at_utc=_T0, from_tier="R", to_tier="C", before=totals, after=totals,
                          gl_imbalance_before_cents=before_cents, gl_imbalance_after_cents=after_cents,
                          pending_before_sha256="a" * 64, pending_after_sha256="a" * 64)


# -- money --------------------------------------------------------------------------------------


def prop_half_even_boundary(row: int) -> bool:
    """
    pre: 0 <= row <= 17
    post: __return__
    """
    numerator, denominator, expected = _HALF_EVEN[row]
    return to_cents(Fraction(numerator, denominator)) == expected


def prop_a_half_goes_to_the_even_cent(whole: int) -> int:
    """
    pre: -400 <= whole <= 400
    post: _ % 2 == 0
    post: _ == whole or _ == whole + 1
    """
    return to_cents(Fraction(2 * whole + 1, 2))


def prop_whole_cents_are_not_changed(cents: int) -> int:
    """
    post: _ == cents
    """
    return to_cents(Fraction(cents))


def prop_rounding_moves_an_amount_by_half_a_cent_at_most(numerator: int, denominator: int) -> int:
    """
    pre: 1 <= denominator <= 9 and -60 <= numerator <= 60
    post: -denominator <= 2 * (_ * denominator - numerator) <= denominator
    """
    return to_cents(Fraction(numerator, denominator))


def prop_unknown_cost_blocks_the_close_boundary(hold: int, imbalance: int) -> str:
    """
    pre: 0 <= hold <= 3 and -2 <= imbalance <= 2
    post: _ == ("CLOSED" if hold in (0, 3) and imbalance == 0 else "BLOCKED")
    """
    return close_decision("2026-05", holds=_hold(_HOLD_PERIODS[hold]), closed_periods=["2026-04"],
                          imbalance=imbalance, first_period="2026-04")["status"]


def prop_periods_close_in_order_boundary(row: int) -> bool:
    """
    pre: 0 <= row <= 6
    post: __return__
    """
    closed, period, expected = _CLOSE_ROWS[row]
    return close_decision(period, holds=[], closed_periods=list(closed), imbalance=0, first_period="2026-04")["status"] == expected


def prop_credit_limit_boundary(offset: int, has_limit: bool) -> str:
    """
    pre: -3 <= offset <= 3
    post: _ == ("ALLOW" if has_limit and offset <= 0 else "DENY")
    """
    return credit_decision(customer_id="CUST-07", order_cents=40_000 + offset, receivable_cents=60_000,
                           limit_cents=100_000 if has_limit else None, overrides=[], at=_T0_MICROS)["decision"]


def prop_credit_override_boundary(ceiling_offset: int, minutes_from_start: int, same_customer: bool) -> str:
    """
    pre: -2 <= ceiling_offset <= 2 and -2 <= minutes_from_start <= 62
    post: _ == ("ALLOW_BY_OVERRIDE" if same_customer and ceiling_offset >= 0 and 0 <= minutes_from_start < 60 else "DENY")
    """
    override = {
        "override_id": "OVR-1", "customer_id": "CUST-07" if same_customer else "CUST-08", "ceiling_cents": 120_000 + ceiling_offset,
        "approved_by_person_id": "PER-101", "requested_by_person_id": "PER-102",
        "recorded_at_utc": _T0, "valid_from_utc": _T0, "valid_until_utc": "2026-05-06T17:00:00.000000Z",
    }
    return credit_decision(customer_id="CUST-07", order_cents=60_000, receivable_cents=60_000, limit_cents=100_000,
                           overrides=[override], at=_T0_MICROS + minutes_from_start * _MINUTE)["decision"]


# -- the single-writer matrix and the command envelope -------------------------------------------


def prop_each_kind_of_state_has_one_writer_boundary(kind: int, domain: int) -> bool:
    """
    pre: 0 <= kind <= 35 and 0 <= domain <= 8
    post: _ == (domain == _WRITER[kind][1])
    """
    return may_write(_DOMAINS[domain], _WRITER[kind][0])


def prop_a_command_comes_only_from_its_source_domains_boundary(route: int, source: int) -> bool:
    """
    pre: 0 <= route <= 8 and 0 <= source <= 8
    post: _ == (source in _ROUTES[route][1])
    """
    return command_problems(_envelope(route, source, _ROUTES[route][3])) == []


def prop_a_gate_takes_only_its_own_kind_of_record_boundary(route: int, gate: int) -> bool:
    """
    pre: 0 <= route <= 8 and 0 <= gate <= 3
    post: _ == (gate == _ROUTES[route][3])
    """
    return command_problems(_envelope(route, _ROUTES[route][1][0], gate)) == []


def prop_a_command_goes_only_to_its_target_domain_boundary(route: int, target: int) -> bool:
    """
    pre: 0 <= route <= 8 and 0 <= target <= 8
    post: _ == (target == _ROUTES[route][2])
    """
    envelope = _envelope(route, _ROUTES[route][1][0], _ROUTES[route][3])
    envelope["target_domain"] = _DOMAINS[target]
    return command_problems(envelope) == []


def prop_the_envelope_has_exactly_its_fields_boundary(route: int, field: int) -> bool:
    """
    pre: 0 <= route <= 8 and 0 <= field <= 8
    post: __return__
    """
    envelope = _envelope(route, _ROUTES[route][1][0], _ROUTES[route][3])
    if field == 8:
        envelope["note"] = "x"
    else:
        del envelope[_ENVELOPE_FIELDS[field]]
    return command_problems(envelope) != []


# -- the resource queue -------------------------------------------------------------------------


def prop_the_queue_order_is_priority_then_time_then_arrival(p1: int, t1: int, n1: int, p2: int, t2: int, n2: int) -> bool:
    """
    post: _ == (p1 < p2 or (p1 == p2 and (t1 < t2 or (t1 == t2 and n1 < n2))))
    """
    return order_key(p1, t1, n1) < order_key(p2, t2, n2)


def prop_only_the_four_urgent_classes_interrupt_boundary(arriving: int, working: int) -> bool:
    """
    pre: 0 <= arriving <= 5 and 0 <= working <= 5
    post: _ == (arriving <= 3 and working >= 4)
    """
    return interrupts(_CLASSES[arriving], _CLASSES[working])


def prop_a_lane_serves_its_class_and_more_urgent_work_boundary(lane: int, work: int) -> bool:
    """
    pre: 0 <= lane <= 5 and 0 <= work <= 5
    post: _ == (work <= lane)
    """
    return slot_serves(_CLASSES[lane], _CLASSES[work])


def prop_only_the_wait_past_the_free_time_is_chargeable(waited: int, free: int) -> int:
    """
    pre: waited >= 0 and free >= 0
    post: _ >= 0
    post: _ == (waited - free if waited > free else 0)
    """
    return chargeable_wait_micros(waited, free)


def prop_the_start_window_is_half_open(now: int, earliest: int, has_end: bool, end: int) -> bool:
    """
    post: _ == (earliest <= now and (not has_end or now < end))
    """
    return may_start(now, earliest, end if has_end else None)


def prop_patience_ends_at_its_last_instant(now: int, enqueued: int, has_patience: bool, patience: int) -> bool:
    """
    post: _ == (has_patience and now - enqueued >= patience)
    """
    return left_waiting(now, enqueued, patience if has_patience else None)


# -- the master clock and the tier handoff -------------------------------------------------------


def prop_the_clock_stops_at_the_earliest_boundary_after_now(now: int, target: int, has_a: bool, a: int, has_b: bool, b: int) -> int:
    """
    pre: now < target
    post: now < _ <= target
    post: _ == target or (has_a and _ == a) or (has_b and _ == b)
    post: not (has_a and now < a < _)
    post: not (has_b and now < b < _)
    """
    return next_boundary(now, target, (a if has_a else None, b if has_b else None))


def prop_the_next_grid_point_is_the_first_one_after_now(at: int, one_minute: bool) -> int:
    """
    post: at < _
    post: _ - at <= (60000000 if one_minute else 3600000000)
    post: _ % (60000000 if one_minute else 3600000000) == 0
    """
    return next_grid(at, _MINUTE if one_minute else _HOUR)


def prop_a_scenario_window_is_half_open(at: int, start_minute: int, minutes: int) -> str:
    """
    pre: 0 <= start_minute <= 100000 and 1 <= minutes <= 100000
    post: _ == ("C" if start_minute * 60000000 <= at < (start_minute + minutes) * 60000000 else "R")
    """
    return tier_at(at, [(start_minute * _MINUTE, (start_minute + minutes) * _MINUTE)])


def prop_the_ledger_moves_by_zero_cents_boundary(before: int, after: int) -> bool:
    """
    pre: -2 <= before <= 2 and -2 <= after <= 2
    post: _ == (before != 0 or after != 0)
    """
    return "gl_cents" in _handoff(before, after)["violations"]


def prop_mass_tolerance_boundary(row: int) -> bool:
    """
    pre: 0 <= row <= 11
    post: __return__
    """
    before, after, expected = _MASS_ROWS[row]
    return all(quantity_row(name, before, after)["status"] == expected for name in ("mass_kg", "carbon_kg", "hydrogen_kg", "sulfur_kg"))


def prop_energy_tolerance_boundary(row: int) -> bool:
    """
    pre: 0 <= row <= 4
    post: __return__
    """
    before, after, expected = _ENERGY_ROWS[row]
    return quantity_row("energy_j", before, after)["status"] == expected
