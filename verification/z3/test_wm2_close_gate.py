#!/usr/bin/env python3
"""Z3 checks of the close gate and of the cent rounding of the v2 subledger (WM2-RUN-01, issue 267, ADR-0094).

The model below is written from the ticket, not from the code:

1. A period closes only when no cost of that period or an earlier one is unknown, the period
   before it is closed, it is not closed already, and the journal balances to zero cents.
2. An amount is rounded to whole cents by half-even.
3. A receipt and an issue post an entry that balances to the cent, and the rounding variance
   of one posting is one cent at most.
4. An issue at the moving average leaves the average cost of the pool unchanged.

Each claim is an ``unsat`` query. Each registered wrong rule gives a counterexample, and the
shipped function refuses that counterexample. The last class ties the model to the code:
it compares the model with ``close_decision``, ``to_cents``, ``receipt_posting`` and
``issue_posting`` on every case of a finite grid and on the models the solver returns.

An ``unsat`` answer covers the model. It says nothing about code the correspondence tests do
not reach (ADR-0090).
"""
from __future__ import annotations

from fractions import Fraction
import itertools
import unittest

import z3

from integration.v2 import subledger as sl

PERIODS = ("2026-04", "2026-05", "2026-06")  # the first period of the model, and the two after it


def gate(holds: z3.ArithRef, previous_closed: z3.BoolRef, already_closed: z3.BoolRef, imbalance: z3.ArithRef) -> z3.BoolRef:
    """The close gate of the ticket. ``holds`` counts the unknown costs of the period and of earlier ones."""
    return z3.And(holds == 0, previous_closed, z3.Not(already_closed), imbalance == 0)


def half_even(amount: z3.ArithRef, cents: z3.ArithRef) -> z3.BoolRef:
    """``cents`` is ``amount`` rounded to a whole number by half-even."""
    return z3.And(2 * cents - 1 <= 2 * amount, 2 * amount <= 2 * cents + 1,
                  z3.Implies(z3.Or(2 * amount == 2 * cents - 1, 2 * amount == 2 * cents + 1), cents % 2 == 0))


def proved(*claims: z3.BoolRef, given: tuple = ()) -> bool:
    """True when no assignment satisfies the givens and breaks the claim."""
    solver = z3.Solver()
    solver.set("timeout", 60_000)
    solver.add(*given, z3.Not(z3.And(*claims)))
    return solver.check() == z3.unsat


def counterexample(*constraints: z3.BoolRef):
    solver = z3.Solver()
    solver.set("timeout", 60_000)
    solver.add(*constraints)
    return solver.model() if solver.check() == z3.sat else None


def fraction(model: z3.ModelRef, term: z3.ArithRef) -> Fraction:
    value = model.eval(term, model_completion=True)
    return Fraction(value.numerator_as_long(), value.denominator_as_long())


class CloseGateProofs(unittest.TestCase):
    def setUp(self) -> None:
        self.holds, self.imbalance = z3.Ints("holds imbalance")
        self.previous, self.already = z3.Bools("previous_closed already_closed")
        self.closed = gate(self.holds, self.previous, self.already, self.imbalance)
        self.domain = (self.holds >= 0,)

    def test_an_unknown_cost_blocks_the_close(self):
        self.assertTrue(proved(z3.Implies(self.holds > 0, z3.Not(self.closed)), given=self.domain))

    def test_one_cent_of_imbalance_blocks_the_close(self):
        self.assertTrue(proved(z3.Implies(self.imbalance != 0, z3.Not(self.closed)), given=self.domain))
        for cents in (1, -1):
            self.assertTrue(proved(z3.Not(self.closed), given=(*self.domain, self.imbalance == cents)))

    def test_periods_close_in_order_and_once(self):
        self.assertTrue(proved(z3.Implies(z3.Not(self.previous), z3.Not(self.closed)), given=self.domain))
        self.assertTrue(proved(z3.Implies(self.already, z3.Not(self.closed)), given=self.domain))

    def test_the_gate_opens_when_nothing_blocks_it(self):
        self.assertTrue(proved(self.closed, given=(self.holds == 0, self.previous, z3.Not(self.already), self.imbalance == 0)))
        self.assertIsNotNone(counterexample(*self.domain, self.closed), "the gate is not closed for every input")

    def test_each_wrong_gate_has_a_counterexample_that_the_shipped_gate_refuses(self):
        wrong = {
            "an unknown cost counts as a cost of zero": (z3.And(self.previous, z3.Not(self.already), self.imbalance == 0), self.holds > 0),
            "one cent of imbalance is let through": (z3.And(self.holds == 0, self.previous, z3.Not(self.already),
                                                           self.imbalance >= -1, self.imbalance <= 1), self.imbalance != 0),
            "the period before may be open": (z3.And(self.holds == 0, z3.Not(self.already), self.imbalance == 0), z3.Not(self.previous)),
            "a period closes twice": (z3.And(self.holds == 0, self.previous, self.imbalance == 0), self.already),
        }
        for label, (wrong_gate, breaks) in wrong.items():
            model = counterexample(*self.domain, wrong_gate, breaks, self.holds <= 3, z3.Implies(self.already, self.previous))
            self.assertIsNotNone(model, label)
            self.assertTrue(z3.is_false(model.eval(self.closed, model_completion=True)), label)
            answer = shipped_gate(model.eval(self.holds, model_completion=True).as_long(),
                                  z3.is_true(model.eval(self.previous, model_completion=True)),
                                  z3.is_true(model.eval(self.already, model_completion=True)),
                                  model.eval(self.imbalance, model_completion=True).as_long())
            self.assertEqual(answer, sl.BLOCKED, label)


def shipped_gate(holds: int, previous_closed: bool, already_closed: bool, imbalance: int) -> str:
    """Ask ``close_decision`` about the second period of the model in the state the four values describe."""
    closed = [PERIODS[0]] if previous_closed else []
    if already_closed:
        closed = [*closed, PERIODS[1]]
    records = [{"hold_id": f"H{index}", "period": PERIODS[index % 2], "product": "ULSD", "movement_id": f"M{index}"}
               for index in range(holds)]
    return sl.close_decision(PERIODS[1], holds=records, closed_periods=closed, imbalance=imbalance, first_period=PERIODS[0])["status"]


class RoundingProofs(unittest.TestCase):
    def test_half_even_gives_one_answer_and_moves_an_amount_by_half_a_cent_at_most(self):
        amount = z3.Real("amount")
        first, second = z3.Ints("first second")
        self.assertTrue(proved(first == second, given=(half_even(amount, first), half_even(amount, second))))
        self.assertTrue(proved(z3.And(2 * (first - amount) <= 1, 2 * (amount - first) <= 1), given=(half_even(amount, first),)))
        whole = z3.Int("whole")
        self.assertTrue(proved(first == whole, given=(half_even(z3.ToReal(whole), first),)))
        self.assertTrue(proved(first % 2 == 0, given=(half_even(z3.ToReal(whole) + z3.RealVal("1/2"), first),)))

    def test_a_receipt_balances_and_its_rounding_variance_is_one_cent_at_most(self):
        exact, value = z3.Reals("exact value")
        gl, payable, new_gl = z3.Ints("gl payable new_gl")
        given = (exact >= 0, value >= 0, half_even(exact, gl), half_even(value, payable), half_even(exact + value, new_gl))
        debit = new_gl - gl
        variance = payable - debit
        self.assertTrue(proved(debit + variance == payable, given=given), "debits equal credits to the cent")
        self.assertTrue(proved(z3.And(variance >= -1, variance <= 1), given=given))
        self.assertIsNotNone(counterexample(*given, variance == 1))
        self.assertIsNotNone(counterexample(*given, variance == -1))
        self.assertIsNone(counterexample(*given, variance == 2))

    def test_an_issue_balances_and_its_rounding_variance_is_one_cent_at_most(self):
        exact, cost = z3.Reals("exact cost")
        gl, cogs, new_gl = z3.Ints("gl cogs new_gl")
        given = (cost >= 0, cost <= exact, half_even(exact, gl), half_even(cost, cogs), half_even(exact - cost, new_gl))
        credit = gl - new_gl
        variance = credit - cogs
        self.assertTrue(proved(cogs + variance == credit, given=given), "debits equal credits to the cent")
        self.assertTrue(proved(z3.And(variance >= -1, variance <= 1), given=given))
        self.assertTrue(proved(new_gl == 0, given=(*given, cost == exact)), "an emptied pool has no value left in the ledger")

    def test_an_issue_at_the_moving_average_leaves_the_average_unchanged(self):
        exact, quantity, issued = z3.Reals("exact quantity issued")
        cost = exact * issued / quantity
        given = (exact >= 0, quantity > 0, issued > 0, issued < quantity)
        self.assertTrue(proved((exact - cost) * quantity == exact * (quantity - issued), given=given))
        self.assertTrue(proved(z3.And(cost >= 0, cost <= exact), given=given), "the cost of an issue is never more than the pool holds")

    def test_the_wrong_rounding_rules_have_counterexamples(self):
        amount = z3.Real("amount")
        cents = z3.Int("cents")
        half_up = z3.And(2 * cents - 1 <= 2 * amount, 2 * amount < 2 * cents + 1)
        model = counterexample(half_up, z3.Not(half_even(amount, cents)), amount >= 0, amount <= 10)
        self.assertIsNotNone(model, "rounding a half up differs from half-even")
        value = fraction(model, amount)
        self.assertEqual(value.denominator, 2)
        self.assertNotEqual(sl.to_cents(value), model.eval(cents).as_long(), "the shipped rounding refuses the half-up answer")
        truncated = z3.And(cents <= amount, amount < cents + 1)
        model = counterexample(truncated, z3.Not(half_even(amount, cents)), amount >= 0, amount <= 10)
        self.assertIsNotNone(model, "cutting off the part of a cent differs from half-even")
        self.assertNotEqual(sl.to_cents(fraction(model, amount)), model.eval(cents).as_long())


class ModelMatchesTheCode(unittest.TestCase):
    """The model and the shipped functions give the same answer on every case of a finite grid."""

    def test_close_decision_is_the_gate_of_the_model(self):
        holds, imbalance = z3.Ints("holds imbalance")
        previous, already = z3.Bools("previous_closed already_closed")
        cases = 0
        for h, p, a, i in itertools.product(range(0, 4), (False, True), (False, True), (-2, -1, 0, 1, 2)):
            if a and not p:
                continue  # the second period cannot be on record as closed while the first is open
            solver = z3.Solver()
            solver.add(holds == h, previous == p, already == a, imbalance == i, gate(holds, previous, already, imbalance))
            self.assertEqual(shipped_gate(h, p, a, i) == sl.CLOSED, solver.check() == z3.sat, (h, p, a, i))
            cases += 1
        self.assertEqual(cases, 60)

    def test_a_hold_of_a_later_period_does_not_block_and_one_of_an_earlier_period_does(self):
        for period, expected in ((PERIODS[0], sl.BLOCKED), (PERIODS[1], sl.BLOCKED), (PERIODS[2], sl.CLOSED)):
            hold = {"hold_id": "H1", "period": period, "product": "ULSD", "movement_id": "M1"}
            answer = sl.close_decision(PERIODS[1], holds=[hold], closed_periods=[PERIODS[0]], imbalance=0, first_period=PERIODS[0])
            self.assertEqual(answer["status"], expected, period)
            self.assertEqual([item["reason"] for item in answer["blocked"]], [sl.UNKNOWN_COST] if expected == sl.BLOCKED else [])

    def test_to_cents_is_the_half_even_of_the_model(self):
        amount = z3.Real("amount")
        cents = z3.Int("cents")
        for numerator, denominator in itertools.product(range(-45, 46), (1, 2, 3, 4, 6, 8, 200)):
            value = Fraction(numerator, denominator)
            solver = z3.Solver()
            solver.add(amount == z3.RealVal(str(value)), half_even(amount, cents))
            self.assertEqual(solver.check(), z3.sat)
            self.assertEqual(solver.model().eval(cents).as_long(), sl.to_cents(value), value)

    def test_the_postings_of_the_code_are_the_postings_of_the_model(self):
        pool = {"quantity": Fraction(0), "exact_cents": Fraction(0), "gl_cents": 0}
        moves = (("receipt", Fraction(3), Fraction(100, 3)), ("receipt", Fraction(7, 2), Fraction(2001, 7)),
                 ("issue", Fraction(5, 4), None), ("receipt", Fraction(1, 3), Fraction(1, 2)), ("issue", Fraction(2), None),
                 ("issue", Fraction(43, 12), None))
        for kind, amount, unit_cost in moves:
            before = dict(pool)
            if kind == "receipt":
                posting = sl.receipt_posting(pool["quantity"], pool["exact_cents"], pool["gl_cents"], amount, unit_cost)
                self.assertEqual(posting["inventory_debit_cents"] + posting["variance_cents"], posting["payable_cents"])
            else:
                posting = sl.issue_posting(pool["quantity"], pool["exact_cents"], pool["gl_cents"], amount)
                self.assertEqual(posting["cogs_cents"] + posting["variance_cents"], posting["inventory_credit_cents"])
                if posting["quantity"]:
                    self.assertEqual(posting["exact_cents"] / posting["quantity"], before["exact_cents"] / before["quantity"])
            self.assertLessEqual(abs(posting["variance_cents"]), 1, (kind, amount))
            self.assertEqual(posting["gl_cents"], sl.to_cents(posting["exact_cents"]), "the ledger holds the rounded exact value")
            pool = {name: posting[name] for name in pool}
        self.assertEqual(pool, {"quantity": Fraction(0), "exact_cents": Fraction(0), "gl_cents": 0}, "the emptied pool has no cent left")


if __name__ == "__main__":
    unittest.main()
