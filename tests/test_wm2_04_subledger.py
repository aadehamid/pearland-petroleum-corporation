"""World Model v2 double-entry subledger (issue 267, ADR-0094).

Property ``WM2-RUN-01``. The references are a ledger worked by hand in
``fixtures/golden/wm2_subledger_hand_ledger.json``, the ``decimal`` module for rounding half to
even, and a plain recalculation of the moving weighted average that shares no code with the
subledger.
"""
from __future__ import annotations

import copy
from decimal import ROUND_HALF_EVEN, Decimal, getcontext
from fractions import Fraction
import json
from pathlib import Path
import unittest

from hypothesis import given, settings, strategies as st

from integration.v2 import clocks, subledger as sl, workforce as wf

ROOT = Path(__file__).resolve().parents[1]
HAND = json.loads((ROOT / "fixtures/golden/wm2_subledger_hand_ledger.json").read_text(encoding="utf-8"))
SLICE = wf.load_slice()
AT = "2026-05-06T16:00:00.000000Z"
KW = {"source_ref": "SRC-1", "provenance_class": "SYNTHETIC"}


def frac(text: str | None) -> Fraction | None:
    return None if text is None else Fraction(text)


def lines_of(entry: dict) -> list[list]:
    return [[line["account"], line["debit_cents"], line["credit_cents"]] for line in entry["lines"]]


def move(ledger: sl.Subledger, row: dict) -> dict:
    common = {"movement_id": row["movement_id"], "product": row["product"], "quantity": frac(row["quantity"]),
              "effective_at_utc": row["effective_at_utc"], **KW}
    if row["kind"] == "RECEIPT":
        return ledger.receive(unit_cost_cents=frac(row["unit_cost_cents"]), **common)
    return ledger.issue(**common)


def entry(entry_id: str, lines: list[tuple], *, kind: str = "FINAL", at: str = AT, reverses: str | None = None,
          branch: str = "main", **changes) -> dict:
    record = {
        "entry_id": entry_id, "idempotency_key": f"key:{entry_id}", "branch_id": branch, "period": at[:7],
        "effective_at_utc": at, "kind": kind, "currency": "USD",
        "lines": [{"account": account, "debit_cents": debit, "credit_cents": credit} for account, debit, credit in lines],
        "reverses": reverses, "source_ref": "SRC-1", "provenance_class": "SYNTHETIC",
    }
    record.update(changes)
    return record


def person_with(role: str, at_utc: str = AT) -> str:
    roles = {row["position_id"]: row["role_name"] for row in SLICE["positions"]}
    found = sorted(row["person_id"] for row in wf.assignments_at(SLICE, at_utc) if roles[row["position_id"]] == role)
    assert found, role
    return found[0]


CREDIT_MANAGER = person_with("Credit Manager")
OTHER_PERSON = next(row["person_id"] for row in wf.assignments_at(SLICE, AT)
                    if "Credit Manager" not in wf.roles_at(SLICE, row["person_id"], AT))


def override(override_id: str = "OVR-1", **changes) -> dict:
    record = {
        "override_id": override_id, "customer_id": "CUST-07", "ceiling_cents": 1_600_000,
        "approved_by_person_id": CREDIT_MANAGER, "requested_by_person_id": OTHER_PERSON,
        "recorded_at_utc": AT, "valid_from_utc": AT, "valid_until_utc": "2026-05-20T00:00:00.000000Z",
    }
    record.update(changes)
    return record


def recomputed(data: bytes, change) -> bytes:
    """Edit a snapshot and give it a fresh digest, as someone who knows the format would."""
    record = json.loads(data)
    del record["state_digest"]
    change(record)
    return sl._canonical({**record, "state_digest": sl._digest(record)})


class HandLedgerTests(unittest.TestCase):
    def test_the_journal_equals_the_ledger_worked_by_hand(self):
        ledger = sl.Subledger("main", HAND["first_period"])
        for row in HAND["movements"]:
            result = move(ledger, row)
            self.assertEqual(result["cost_status"], "VALUED", row["movement_id"])
            self.assertEqual([lines_of(e) for e in result["entries"]], [row["lines"]],
                             f"{row['movement_id']}: the entry is not the one worked by hand")
            pool = ledger.pools[row["product"]]
            self.assertEqual({"quantity": pool["quantity"], "exact_cents": pool["exact_cents"], "gl_cents": pool["gl_cents"]},
                             {"quantity": Fraction(row["pool_after"]["quantity"]),
                              "exact_cents": Fraction(row["pool_after"]["exact_cents"]),
                              "gl_cents": row["pool_after"]["gl_cents"]}, row["movement_id"])
            self.assertEqual(ledger.balances().get("1300-INVENTORY:ULSD", 0), sl.to_cents(pool["exact_cents"]),
                             "the inventory account left the exact value of its pool")
            self.assertEqual(sl.imbalance_cents(ledger.entries), 0, "the journal is out of balance by a cent or more")
        self.assertEqual(ledger.balances(), dict(sorted(HAND["balances_after_ulsd"].items())))
        debits = sum(line["debit_cents"] for e in ledger.entries for line in e["lines"])
        credits = sum(line["credit_cents"] for e in ledger.entries for line in e["lines"])
        self.assertEqual({"debit_cents": debits, "credit_cents": credits}, HAND["totals_after_ulsd"])

    def test_an_unknown_cost_posts_nothing_holds_what_follows_and_blocks_the_close(self):
        case = HAND["unknown_cost_case"]
        ledger = sl.Subledger("main", HAND["first_period"])
        g1, g2, g3 = (move(ledger, row) for row in case["movements"])
        self.assertEqual([lines_of(e) for e in g1["entries"]], [case["movements"][0]["lines"]])
        self.assertEqual((g2["cost_status"], g2["entries"], g2["hold_id"]), ("UNKNOWN_COST", [], "HOLD-G2"),
                         "a receipt without a cost was valued, as if an unknown cost were 0")
        self.assertEqual((g3["cost_status"], g3["entries"], g3["hold_id"]), ("UNKNOWN_COST", [], "HOLD-G3"),
                         "an issue after an unknown cost was valued")
        self.assertIsNone(ledger.movements["GASOLINE"][1]["unit_cost_cents"], "an unknown cost is None and never 0")
        self.assertEqual(ledger.balances().get("5000-COST-OF-GOODS-SOLD", 0), 0)
        decision = ledger.close_period("2026-05")
        self.assertEqual(decision["status"], "BLOCKED", "a period with an unknown cost took its final close")
        self.assertEqual([(item["reason"], item["hold_id"]) for item in decision["blocked"]],
                         [("UNKNOWN_COST", "HOLD-G2"), ("UNKNOWN_COST", "HOLD-G3")])
        self.assertEqual(ledger.closed_periods, [])
        # Nothing but the cost of the receipt lifts the hold.
        for wrong in ("HOLD-G3", "HOLD-G9", None, 7):
            with self.assertRaises(sl.SubledgerError):
                ledger.resolve_cost(wrong, 7)
        for no_cost in (None, 7.0, True, "7", Fraction(-1)):
            with self.assertRaises(sl.SubledgerError):
                ledger.resolve_cost("HOLD-G2", no_cost)
        self.assertEqual(len(ledger.unknown_cost_holds()), 2)

        posted = ledger.resolve_cost("HOLD-G2", frac(case["resolved_unit_cost_cents"]))
        self.assertEqual({e["entry_id"][3:]: lines_of(e) for e in posted}, case["lines_after_the_cost_arrives"])
        self.assertNotEqual(posted[1]["lines"][0]["debit_cents"], case["cogs_if_the_unknown_cost_were_zero"])
        self.assertEqual(ledger.unknown_cost_holds(), [])
        self.assertEqual(ledger.close_period("2026-05"), {"period": "2026-05", "status": "CLOSED", "blocked": []})

    def test_a_hold_of_an_earlier_period_blocks_every_later_close(self):
        ledger = sl.Subledger("main", "2026-05")
        ledger.receive(movement_id="G2", product="GASOLINE", quantity=10, unit_cost_cents=None,
                       effective_at_utc="2026-05-11T12:00:00.000000Z", **KW)
        ledger.receive(movement_id="G4", product="GASOLINE", quantity=1, unit_cost_cents=3,
                       effective_at_utc="2026-06-11T12:00:00.000000Z", **KW)
        self.assertEqual([hold["hold_id"] for hold in ledger.unknown_cost_holds()], ["HOLD-G2", "HOLD-G4"])
        with self.assertRaises(sl.SubledgerError):
            ledger.resolve_cost("HOLD-G4", 3)  # it has its cost and waits for G2
        blocked = ledger.close_period("2026-06")["blocked"]
        self.assertEqual({item["reason"] for item in blocked}, {"UNKNOWN_COST", "PREVIOUS_PERIOD_OPEN"})
        self.assertEqual(len([item for item in blocked if item["reason"] == "UNKNOWN_COST"]), 2,
                         "the hold of an earlier period no longer blocks the close")


class AmountTests(unittest.TestCase):
    @given(st.integers(min_value=0, max_value=10**12), st.integers(min_value=1, max_value=10**6))
    @settings(max_examples=400, deadline=None)
    def test_to_cents_rounds_half_to_even_as_the_decimal_module_does(self, numerator, denominator):
        getcontext().prec = 60
        expected = int((Decimal(numerator) / Decimal(denominator)).quantize(Decimal(1), rounding=ROUND_HALF_EVEN))
        self.assertEqual(sl.to_cents(Fraction(numerator, denominator)), expected)

    def test_the_ties_go_to_the_even_cent_and_an_inexact_amount_is_refused(self):
        for text, cents in (("1/2", 0), ("3/2", 2), ("5/2", 2), ("7/2", 4), ("201/2", 100), ("403/2", 202),
                            ("-1/2", 0), ("-3/2", -2), ("149/100", 1), ("151/100", 2)):
            self.assertEqual(sl.to_cents(Fraction(text)), cents, text)
        for inexact in (100.5, 100, True, "100", None, Decimal("100.5")):
            with self.assertRaises(sl.SubledgerError):
                sl.to_cents(inexact)

    def test_only_a_balanced_entry_in_whole_usd_cents_posts(self):
        good = entry("JE-1", [("1100-CASH", 500, 0), ("3000-EQUITY", 0, 500)])
        self.assertEqual(sl.entry_problems(good), [])
        refused = {
            "one cent out of balance": entry("JE-1", [("1100-CASH", 500, 0), ("3000-EQUITY", 0, 499)]),
            "a fraction of a cent": entry("JE-1", [("1100-CASH", 500.0, 0), ("3000-EQUITY", 0, 500)]),
            "a boolean amount": entry("JE-1", [("1100-CASH", True, 0), ("3000-EQUITY", 0, 1)]),
            "a text amount": entry("JE-1", [("1100-CASH", "500", 0), ("3000-EQUITY", 0, 500)]),
            "an amount below zero": entry("JE-1", [("1100-CASH", -500, 0), ("3000-EQUITY", 0, -500)]),
            "a line with both sides": entry("JE-1", [("1100-CASH", 500, 500), ("3000-EQUITY", 0, 0)]),
            "an empty line": entry("JE-1", [("1100-CASH", 500, 0), ("3000-EQUITY", 0, 500), ("1100-CASH", 0, 0)]),
            "one line": entry("JE-1", [("1100-CASH", 0, 0)]),
            "another currency": entry("JE-1", [("1100-CASH", 500, 0), ("3000-EQUITY", 0, 500)], currency="EUR"),
            "no currency": entry("JE-1", [("1100-CASH", 500, 0), ("3000-EQUITY", 0, 500)], currency=None),
            "an account outside the chart": entry("JE-1", [("9999-OTHER", 500, 0), ("3000-EQUITY", 0, 500)]),
            "a second spelling of a customer": entry("JE-1", [("1200-ACCOUNTS-RECEIVABLE:cust-07", 500, 0), ("4000-REVENUE", 0, 500)]),
            "a padded customer": entry("JE-1", [("1200-ACCOUNTS-RECEIVABLE: CUST-07", 500, 0), ("4000-REVENUE", 0, 500)]),
            "a receivable of nobody": entry("JE-1", [("1200-ACCOUNTS-RECEIVABLE", 500, 0), ("4000-REVENUE", 0, 500)]),
            "the wrong period": entry("JE-1", [("1100-CASH", 500, 0), ("3000-EQUITY", 0, 500)], period="2026-06"),
            "an instant without a Z": entry("JE-1", [("1100-CASH", 500, 0), ("3000-EQUITY", 0, 500)], effective_at_utc="2026-05-06T16:00:00"),
            "an unknown kind": entry("JE-1", [("1100-CASH", 500, 0), ("3000-EQUITY", 0, 500)], kind="DRAFT"),
            "a final entry that reverses": entry("JE-1", [("1100-CASH", 500, 0), ("3000-EQUITY", 0, 500)], reverses="JE-0"),
            "no provenance class": entry("JE-1", [("1100-CASH", 500, 0), ("3000-EQUITY", 0, 500)], provenance_class="GUESSED"),
            "an extra field": {**good, "memo": "x"},
            "a missing field": {key: value for key, value in good.items() if key != "source_ref"},
            "lines that are a mapping": {**good, "lines": {"0": good["lines"][0], "1": good["lines"][1]}},
            "no record": "JE-1",
        }
        for why, record in refused.items():
            ledger = sl.Subledger("main", "2026-05")
            self.assertTrue(sl.entry_problems(record), f"{why} passes as a journal entry")
            with self.assertRaises(sl.SubledgerError, msg=why):
                ledger.post(record)
            self.assertEqual(ledger.entries, [], why)
        ledger = sl.Subledger("main", "2026-05")
        self.assertEqual(ledger.post(good), good)
        self.assertEqual(ledger.post(copy.deepcopy(good)), good, "the same entry under the same key posted twice")
        self.assertEqual(len(ledger.entries), 1)
        with self.assertRaises(sl.SubledgerError):
            ledger.post({**good, "lines": entry("JE-1", [("1100-CASH", 501, 0), ("3000-EQUITY", 0, 501)])["lines"]})
        with self.assertRaises(sl.SubledgerError):
            ledger.post({**good, "idempotency_key": "key:other"})  # the identifier is taken
        with self.assertRaises(sl.SubledgerError):
            ledger.post(entry("JE-2", [("1100-CASH", 500, 0), ("3000-EQUITY", 0, 500)], branch="what-if"))
        with self.assertRaises(sl.SubledgerError):
            ledger.post(entry("JE-2", [("1100-CASH", 500, 0), ("3000-EQUITY", 0, 500)], at="2026-04-06T16:00:00.000000Z"))
        with self.assertRaises(sl.SubledgerError, msg="a journal entry wrote an inventory account"):
            ledger.post(entry("JE-2", [("1300-INVENTORY:ULSD", 500, 0), ("3000-EQUITY", 0, 500)]))
        self.assertEqual(len(ledger.entries), 1)

    def test_a_movement_needs_exact_amounts_and_its_place_in_time(self):
        def fresh() -> sl.Subledger:
            ledger = sl.Subledger("main", "2026-05")
            ledger.receive(movement_id="M1", product="ULSD", quantity=10, unit_cost_cents=5,
                           effective_at_utc="2026-05-02T12:00:00.000000Z", **KW)
            return ledger
        good = {"movement_id": "M2", "product": "ULSD", "quantity": 1, "unit_cost_cents": 5,
                "effective_at_utc": "2026-05-03T12:00:00.000000Z", **KW}
        refused = {
            "a float quantity": {"quantity": 1.5}, "a boolean quantity": {"quantity": True}, "no quantity": {"quantity": 0},
            "a quantity below zero": {"quantity": Fraction(-1)}, "a float cost": {"unit_cost_cents": 5.0},
            "a cost below zero": {"unit_cost_cents": -1}, "a text cost": {"unit_cost_cents": "5"},
            "a second spelling of the product": {"product": "ulsd"}, "a padded product": {"product": " ULSD"},
            "an identifier that is taken": {"movement_id": "M1"}, "no source": {"source_ref": ""},
            "no provenance class": {"provenance_class": None}, "an instant before the last movement": {"effective_at_utc": "2026-05-01T12:00:00.000000Z"},
            "an instant before the subledger starts": {"product": "JET", "effective_at_utc": "2026-04-01T12:00:00.000000Z"},
            "a malformed instant": {"effective_at_utc": "2026-05-03"}, "an account outside the chart": {"contra_account": "9999-OTHER"},
            "inventory as the other side": {"contra_account": "1300-INVENTORY:JET"},
        }
        for why, change in refused.items():
            ledger = fresh()
            before = ledger.snapshot_bytes()
            with self.assertRaises(sl.SubledgerError, msg=why):
                ledger.receive(**{**good, **change})
            self.assertEqual(ledger.snapshot_bytes(), before, f"{why}: a refused movement left a trace")
        self.assertEqual(len(refused), 17)
        ledger = fresh()
        with self.assertRaises(sl.SubledgerError, msg="an issue took more than the product has on hand"):
            ledger.issue(movement_id="M2", product="ULSD", quantity=11, effective_at_utc="2026-05-03T12:00:00.000000Z", **KW)
        with self.assertRaises(TypeError, msg="an issue named its own cost"):
            ledger.issue(movement_id="M2", product="ULSD", quantity=1, unit_cost_cents=0,
                         effective_at_utc="2026-05-03T12:00:00.000000Z", **KW)

    def test_no_direct_entry_takes_the_name_of_a_movement_and_a_refused_call_leaves_no_trace(self):
        def direct(name, key=None):
            made = entry(name, [("1100-CASH", 500, 0), ("3000-EQUITY", 0, 500)])
            return made if key is None else {**made, "idempotency_key": key}

        def receive(ledger, name, cost):
            return ledger.receive(movement_id=name, product="ULSD", quantity=10, unit_cost_cents=cost,
                                  effective_at_utc="2026-05-07T12:00:00.000000Z", **KW)

        ledger = sl.Subledger("main", "2026-05")
        ledger.post(direct("JE-M1"))
        before = ledger.snapshot_bytes()
        for cost in (None, 5):
            with self.assertRaisesRegex(sl.SubledgerError, "identifier of the movement's entry is taken",
                                        msg="a movement was recorded whose entry can never post"):
                receive(ledger, "M1", cost)
            self.assertEqual(ledger.snapshot_bytes(), before, "a movement that was refused left a trace")
        receive(ledger, "M2", None)
        receive(ledger, "M3", 7)
        before = ledger.snapshot_bytes()
        for taken in (direct("JE-M2"), direct("JE-M3"), direct("JE-X", "movement:M2"), direct("JE-X", "movement:ANY")):
            with self.assertRaisesRegex(sl.SubledgerError, "belongs to the entry of a movement", msg="a direct entry took the name of a movement"):
                ledger.post(taken)
        # A name that got in all the same stops the cost of the hold before anything is posted.
        ledger._append(direct("JE-M3"))
        held = ledger._payload()
        with self.assertRaises(sl.SubledgerError, msg="an entry was posted over the identifier of another one"):
            ledger.resolve_cost("HOLD-M2", 5)
        self.assertEqual(ledger._payload(), held, "a cost that was refused posted a part of what it gives")

    @given(st.lists(st.tuples(st.booleans(), st.integers(1, 500), st.integers(1, 97), st.integers(0, 9_000), st.integers(1, 97)),
                    min_size=1, max_size=24))
    @settings(max_examples=250, deadline=None)
    def test_any_run_of_movements_keeps_the_journal_balanced_and_the_account_on_its_pool(self, steps):
        ledger = sl.Subledger("main", "2026-05")
        quantity, value = Fraction(0), Fraction(0)  # the plain recalculation
        for index, (is_receipt, q_num, q_den, c_num, c_den) in enumerate(steps):
            amount = Fraction(q_num, q_den)
            at = clocks.micros_to_utc_z(clocks.utc_z_to_micros("2026-05-02T00:00:00.000000Z") + index * 60_000_000)
            if is_receipt or amount > quantity:
                cost = Fraction(c_num, c_den)
                result = ledger.receive(movement_id=f"M{index}", product="ULSD", quantity=amount, unit_cost_cents=cost,
                                        effective_at_utc=at, **KW)
                quantity, value = quantity + amount, value + amount * cost
            else:
                result = ledger.issue(movement_id=f"M{index}", product="ULSD", quantity=amount, effective_at_utc=at, **KW)
                quantity, value = quantity - amount, value - value / quantity * amount
            pool = ledger.pools["ULSD"]
            self.assertEqual((pool["quantity"], pool["exact_cents"]), (quantity, value))
            self.assertEqual(ledger.balances().get("1300-INVENTORY:ULSD", 0), sl.to_cents(value))
            self.assertEqual(sl.imbalance_cents(ledger.entries), 0)
            for posted in result["entries"]:
                self.assertEqual(sl.entry_problems(posted), [])
                variance = sum(line["debit_cents"] - line["credit_cents"] for line in posted["lines"]
                               if line["account"] == sl.ROUNDING_VARIANCE)
                self.assertLessEqual(abs(variance), 1, "rounding left more than one cent on an entry")
        restored = sl.Subledger.from_snapshot_bytes(ledger.snapshot_bytes())
        self.assertEqual(restored.snapshot_bytes(), ledger.snapshot_bytes())


class ProvisionalTests(unittest.TestCase):
    def setUp(self):
        self.ledger = sl.Subledger("main", "2026-05")
        self.provisional = entry("JE-P", [("1200-ACCOUNTS-RECEIVABLE:CUST-07", 1_000_000, 0), ("4000-REVENUE", 0, 1_000_000)],
                                 kind="PROVISIONAL")
        self.ledger.post(self.provisional)
        later = "2026-05-09T16:00:00.000000Z"
        self.reversal = entry("JE-R", [("1200-ACCOUNTS-RECEIVABLE:CUST-07", 0, 1_000_000), ("4000-REVENUE", 1_000_000, 0)],
                              kind="REVERSAL", reverses="JE-P", at=later)
        self.final = entry("JE-F", [("1200-ACCOUNTS-RECEIVABLE:CUST-07", 1_025_000, 0), ("4000-REVENUE", 0, 1_025_000)], at=later)

    def test_a_provisional_entry_becomes_final_by_a_reversal_and_a_final_entry_together(self):
        self.assertEqual(self.ledger.open_provisionals(), ["JE-P"])
        posted = self.ledger.finalize("JE-P", self.reversal, self.final)
        self.assertEqual([e["entry_id"] for e in posted], ["JE-R", "JE-F"])
        self.assertEqual(self.ledger.balances(), {"1200-ACCOUNTS-RECEIVABLE:CUST-07": 1_025_000, "4000-REVENUE": -1_025_000})
        self.assertEqual(self.ledger.open_provisionals(), [])
        self.assertEqual(self.ledger.finalize("JE-P", self.reversal, self.final), posted, "the same pair posted twice")
        self.assertEqual(len(self.ledger.entries), 3)
        with self.assertRaises(sl.SubledgerError):
            self.ledger.finalize("JE-P", {**self.reversal, "entry_id": "JE-R2", "idempotency_key": "key:JE-R2"},
                                 {**self.final, "entry_id": "JE-F2", "idempotency_key": "key:JE-F2"})

    def test_a_pair_with_one_bad_half_posts_neither(self):
        bad_final = entry("JE-F", [("1200-ACCOUNTS-RECEIVABLE:CUST-07", 1_025_000, 0), ("4000-REVENUE", 0, 1_024_999)],
                          at=self.final["effective_at_utc"])
        not_mirrored = {**self.reversal, "lines": entry("x", [("1200-ACCOUNTS-RECEIVABLE:CUST-07", 0, 999_999),
                                                               ("4000-REVENUE", 999_999, 0)])["lines"]}
        cases = {
            "a final entry out of balance": (self.reversal, bad_final),
            "a reversal that does not mirror": (not_mirrored, self.final),
            "a reversal of another entry": ({**self.reversal, "reverses": "JE-X"}, self.final),
            "a reversal that is no reversal": ({**self.reversal, "kind": "FINAL", "reverses": None}, self.final),
            "a final entry that is provisional": (self.reversal, {**self.final, "kind": "PROVISIONAL"}),
            "one identifier for both": (self.reversal, {**self.final, "entry_id": "JE-R"}),
            "one key for both": (self.reversal, {**self.final, "idempotency_key": "key:JE-R"}),
            "a reversal before its entry": ({**self.reversal, "effective_at_utc": "2026-05-01T00:00:00.000000Z"}, self.final),
            "a final entry on inventory": (self.reversal, entry("JE-F", [("1300-INVENTORY:ULSD", 5, 0), ("4000-REVENUE", 0, 5)])),
        }
        for why, (reversal, final) in cases.items():
            with self.assertRaises(sl.SubledgerError, msg=why):
                self.ledger.finalize("JE-P", reversal, final)
            self.assertEqual([e["entry_id"] for e in self.ledger.entries], ["JE-P"], f"{why}: half of a pair posted")
        with self.assertRaises(sl.SubledgerError, msg="a reversal posted alone"):
            self.ledger.post(self.reversal)
        with self.assertRaises(sl.SubledgerError):
            self.ledger.finalize("JE-X", self.reversal, self.final)
        self.ledger.post(entry("JE-1", [("1100-CASH", 500, 0), ("3000-EQUITY", 0, 500)]))
        with self.assertRaises(sl.SubledgerError, msg="a final entry was finalized"):
            self.ledger.finalize("JE-1", self.reversal, self.final)


class CloseTests(unittest.TestCase):
    def test_a_period_closes_once_in_order_and_then_takes_nothing(self):
        ledger = sl.Subledger("main", "2026-05")
        ledger.post(entry("JE-1", [("1100-CASH", 500, 0), ("3000-EQUITY", 0, 500)]))
        self.assertEqual(ledger.close_period("2026-06")["blocked"], [{"reason": "PREVIOUS_PERIOD_OPEN", "period": "2026-06"}])
        self.assertEqual(ledger.close_period("2026-05")["status"], "CLOSED")
        self.assertEqual(ledger.close_period("2026-05")["blocked"], [{"reason": "ALREADY_CLOSED", "period": "2026-05"}])
        self.assertEqual(ledger.close_period("2026-07")["blocked"], [{"reason": "PREVIOUS_PERIOD_OPEN", "period": "2026-07"}],
                         "a period closed before the period before it")
        with self.assertRaises(sl.SubledgerError, msg="a closed period took an entry"):
            ledger.post(entry("JE-2", [("1100-CASH", 500, 0), ("3000-EQUITY", 0, 500)]))
        # A receipt of unknown cost posts no entry, so the rule for entries does not stop it.
        for name, cost in (("known", 5), ("unknown", None)):
            with self.assertRaises(sl.SubledgerError, msg=f"a closed period took a receipt of {name} cost"):
                ledger.receive(movement_id="M1", product="ULSD", quantity=1, unit_cost_cents=cost,
                               effective_at_utc="2026-05-20T12:00:00.000000Z", **KW)
            self.assertEqual((ledger.movements, ledger.holds), ({}, {}), "a receipt that a closed period refused was recorded")
        self.assertEqual(ledger.close_period("2026-06")["status"], "CLOSED")
        self.assertEqual(ledger.closed_periods, ["2026-05", "2026-06"])
        with self.assertRaises(ValueError):
            ledger.close_period("2026-13")

    def test_a_journal_one_cent_out_of_balance_does_not_close(self):
        decision = sl.close_decision("2026-05", holds=[], closed_periods=[], imbalance=1, first_period="2026-05")
        self.assertEqual(decision["status"], "BLOCKED", "a journal one cent out of balance took its final close")
        self.assertEqual(decision["blocked"], [{"reason": "JOURNAL_OUT_OF_BALANCE", "imbalance_cents": 1}])
        for imbalance in (-1, 0.0, None, True, "0"):
            self.assertEqual(sl.close_decision("2026-05", holds=[], closed_periods=[], imbalance=imbalance,
                                               first_period="2026-05")["status"], "BLOCKED", repr(imbalance))
        self.assertEqual(sl.close_decision("2026-05", holds=[], closed_periods=[], imbalance=0,
                                           first_period="2026-05")["status"], "CLOSED")
        # A journal that was made unbalanced behind the methods of the subledger does not close either.
        ledger = sl.Subledger("main", "2026-05")
        ledger.post(entry("JE-1", [("1100-CASH", 500, 0), ("3000-EQUITY", 0, 500)]))
        ledger.entries[0]["lines"][0]["debit_cents"] = 501
        self.assertEqual(ledger.close_period("2026-05")["blocked"], [{"reason": "JOURNAL_OUT_OF_BALANCE", "imbalance_cents": 1}])
        self.assertEqual(ledger.closed_periods, [])


class CreditTests(unittest.TestCase):
    def setUp(self):
        self.ledger = sl.Subledger("main", "2026-05")
        self.ledger.post(entry("JE-AR", [("1200-ACCOUNTS-RECEIVABLE:CUST-07", 1_025_000, 0), ("4000-REVENUE", 0, 1_025_000)]))
        self.ledger.set_credit_limit("CUST-07", 1_500_000)
        self.at = clocks.utc_z_to_micros("2026-05-07T00:00:00.000000Z")

    def reserve(self, order_id: str, cents: int, at_utc: str = "2026-05-07T00:00:00.000000Z", customer: str = "CUST-07") -> dict:
        return self.ledger.reserve_credit(order_id=order_id, customer_id=customer, order_cents=cents, at_utc=at_utc)

    def test_an_order_over_the_limit_is_denied_and_held(self):
        self.assertEqual(self.ledger.credit_check("CUST-07", 475_000, self.at)["decision"], "ALLOW")
        over = self.ledger.credit_check("CUST-07", 475_001, self.at)
        self.assertEqual((over["decision"], over["reason"], over["exposure_cents"]), ("DENY", "OVER_CREDIT_LIMIT", 1_500_001),
                         "an order one cent over the credit limit was allowed")
        unknown = self.ledger.credit_check("CUST-99", 1, self.at)
        self.assertEqual((unknown["decision"], unknown["reason"]), ("DENY", "NO_CREDIT_LIMIT_ON_RECORD"),
                         "a customer with no credit limit on record was allowed")
        first = self.reserve("ORD-1", 400_000)
        self.assertEqual((first["decision"], first["status"]), ("ALLOW", "COMMITTED"))
        second = self.reserve("ORD-2", 100_000)
        self.assertEqual((second["decision"], second["status"], second["exposure_cents"]), ("DENY", "HELD", 1_525_000),
                         "two orders used the same room under the credit limit")
        self.assertEqual(self.reserve("ORD-1", 400_000), first, "the same order was decided twice")
        with self.assertRaises(sl.SubledgerError):
            self.reserve("ORD-1", 400_001)
        status = self.ledger.credit_status("CUST-07")
        self.assertEqual(status, {"customer_id": "CUST-07", "limit_cents": 1_500_000, "receivable_cents": 1_025_000,
                                  "committed_cents": 400_000, "available_cents": 75_000, "held_orders": ["ORD-2"]})
        # The view is a copy: changing it changes nothing in the ledger.
        before = self.ledger.snapshot_bytes()
        status["limit_cents"] = 10**12
        status["held_orders"].clear()
        self.assertEqual(self.ledger.snapshot_bytes(), before, "the read-only credit view reached the ledger")
        self.assertEqual(self.ledger.settle_credit("ORD-1", "INVOICED")["status"], "INVOICED")
        self.assertEqual(self.ledger.committed_cents("CUST-07"), 0)
        self.assertEqual(self.reserve("ORD-2", 100_000)["status"], "COMMITTED")
        self.assertEqual(self.reserve("ORD-3", 1, customer="CUST-99")["status"], "HELD")
        self.ledger.set_credit_limit("CUST-98", 5)
        self.assertEqual(self.reserve("ORD-4", 1, customer="CUST-98")["status"], "COMMITTED")
        for cents in (True, 1.0):
            with self.assertRaises(sl.SubledgerError, msg=f"{cents!r} was taken as an amount of one cent"):
                self.reserve("ORD-4", cents, customer="CUST-98")
        for order_id, outcome in (("ORD-1", "CANCELLED"), ("ORD-9", "INVOICED"), ("ORD-2", "PAID"), (None, "INVOICED")):
            with self.assertRaises(sl.SubledgerError):
                self.ledger.settle_credit(order_id, outcome)
        for customer, cents in (("cust-07", 1), (" CUST-07", 1), ("CUST-07", 0), ("CUST-07", 1.0), ("CUST-07", True), (None, 1)):
            with self.assertRaises(sl.SubledgerError, msg=repr((customer, cents))):
                self.ledger.credit_check(customer, cents, self.at)
        for customer, limit in (("cust-07", 1), ("CUST-07", -1), ("CUST-07", 1.5), ("CUST-07", True), ("", 1)):
            with self.assertRaises(sl.SubledgerError, msg=repr((customer, limit))):
                self.ledger.set_credit_limit(customer, limit)

    def test_only_an_override_of_the_credit_manager_in_force_lifts_the_limit(self):
        self.assertEqual(self.reserve("ORD-1", 500_000)["status"], "HELD")
        self.ledger.record_credit_override(override(), workforce_slice=SLICE)
        allowed = self.reserve("ORD-1", 500_000)
        self.assertEqual((allowed["decision"], allowed["reason"], allowed["override_id"], allowed["status"]),
                         ("ALLOW_BY_OVERRIDE", "CREDIT_MANAGER_OVERRIDE", "OVR-1", "COMMITTED"))
        # The override covers an exposure up to its ceiling, for its customer, while it is in force.
        self.assertEqual(self.ledger.credit_check("CUST-07", 75_000, self.at)["decision"], "ALLOW_BY_OVERRIDE")
        self.assertEqual(self.ledger.credit_check("CUST-07", 75_001, self.at)["decision"], "DENY",
                         "an override lifted the limit past its ceiling")
        before = clocks.utc_z_to_micros(AT) - 1
        at_end = clocks.utc_z_to_micros("2026-05-20T00:00:00.000000Z")
        self.assertEqual(self.ledger.credit_check("CUST-07", 1, before)["decision"], "DENY")
        self.assertEqual(self.ledger.credit_check("CUST-07", 1, at_end - 1)["decision"], "ALLOW_BY_OVERRIDE")
        self.assertEqual(self.ledger.credit_check("CUST-07", 1, at_end)["decision"], "DENY", "an override that ended lifts the limit")
        self.ledger.set_credit_limit("CUST-08", 100)
        self.assertEqual(self.ledger.credit_check("CUST-08", 101, self.at)["decision"], "DENY",
                         "the override of one customer lifts the limit of another")

    def test_an_override_that_no_credit_manager_approved_for_another_person_is_not_recorded(self):
        refused = {
            "an approver who is no Credit Manager": {"approved_by_person_id": OTHER_PERSON, "requested_by_person_id": CREDIT_MANAGER},
            "the requester as approver": {"requested_by_person_id": CREDIT_MANAGER},
            "the requester as approver in another spelling": {"requested_by_person_id": CREDIT_MANAGER.lower()},
            "an approver who is nobody": {"approved_by_person_id": "UNRESOLVED"},
            "a time before the approver held the role": {"recorded_at_utc": "2025-07-01T05:00:00.000000Z",
                                                          "valid_from_utc": "2025-07-01T05:00:00.000000Z"} if not
            wf.roles_at(SLICE, CREDIT_MANAGER, "2025-07-01T05:00:00.000000Z") else {"approved_by_person_id": "PER-999"},
            "a ceiling of nothing": {"ceiling_cents": 0}, "a fractional ceiling": {"ceiling_cents": 1.5},
            "a second spelling of the customer": {"customer_id": "cust-07"},
            "an end before the start": {"valid_until_utc": AT}, "a start before it was recorded": {"valid_from_utc": "2026-05-01T00:00:00.000000Z"},
            "a missing clock": {"valid_until_utc": None},
        }
        for why, change in refused.items():
            with self.assertRaises((sl.SubledgerError, ValueError), msg=why):
                self.ledger.record_credit_override(override(**change), workforce_slice=SLICE)
            self.assertEqual(self.ledger.credit_overrides, [], f"{why}: the override was recorded")
        record = override()
        with self.assertRaises(sl.SubledgerError):
            self.ledger.record_credit_override({**record, "approver_role": "Credit Manager"}, workforce_slice=SLICE)
        with self.assertRaises(sl.SubledgerError):
            self.ledger.record_credit_override({k: v for k, v in record.items() if k != "ceiling_cents"}, workforce_slice=SLICE)
        self.ledger.record_credit_override(record, workforce_slice=SLICE)
        with self.assertRaises(sl.SubledgerError, msg="an override identifier was used twice"):
            self.ledger.record_credit_override(record, workforce_slice=SLICE)
        # A malformed override that reached the list some other way gives nothing.
        for broken in ({**record, "ceiling_cents": True}, {**record, "valid_until_utc": "soon"}, "OVR-1", None):
            answer = sl.credit_decision(customer_id="CUST-07", order_cents=500_000, receivable_cents=1_025_000,
                                        limit_cents=1_500_000, overrides=[broken], at=self.at)
            self.assertEqual(answer["decision"], "DENY", repr(broken))


class SnapshotTests(unittest.TestCase):
    def build(self) -> sl.Subledger:
        ledger = sl.Subledger("main", HAND["first_period"])
        for row in HAND["movements"] + HAND["unknown_cost_case"]["movements"]:
            move(ledger, row)
        ledger.post(entry("JE-AR", [("1200-ACCOUNTS-RECEIVABLE:CUST-07", 1_025_000, 0), ("4000-REVENUE", 0, 1_025_000)]))
        ledger.set_credit_limit("CUST-07", 1_500_000)
        ledger.record_credit_override(override(), workforce_slice=SLICE)
        ledger.reserve_credit(order_id="ORD-1", customer_id="CUST-07", order_cents=400_000, at_utc="2026-05-07T00:00:00.000000Z")
        return ledger

    def test_a_snapshot_restores_the_same_bytes_and_a_fork_the_same_state(self):
        ledger = self.build()
        data = ledger.snapshot_bytes()
        restored = sl.Subledger.from_snapshot_bytes(data)
        self.assertEqual(restored.snapshot_bytes(), data)
        fork = sl.Subledger.from_snapshot_bytes(data, "what-if")
        self.assertEqual((fork.branch_id, fork.state_digest()), ("what-if", ledger.state_digest()))
        self.assertNotEqual(fork.snapshot_bytes(), data)
        self.assertTrue(all(e["branch_id"] == "what-if" for e in fork.entries))
        # The fork and its parent then go their own ways.
        fork.resolve_cost("HOLD-G2", 7)
        self.assertEqual(ledger.snapshot_bytes(), data, "a change on the fork reached its parent")
        self.assertNotEqual(fork.state_digest(), ledger.state_digest())
        self.assertEqual(fork.post(entry("JE-9", [("1100-CASH", 5, 0), ("3000-EQUITY", 0, 5)], branch="what-if"))["branch_id"], "what-if")
        for name in ("main", "", " what-if", None if False else 7):
            with self.assertRaises(sl.SubledgerError, msg=repr(name)):
                sl.Subledger.from_snapshot_bytes(data, name)

    def test_a_held_movement_keeps_to_the_first_period_and_to_the_quantity_on_hand(self):
        ledger = sl.Subledger("main", "2026-05")
        origin = {"product": "ULSD", "effective_at_utc": AT, "source_ref": "SRC-1", "provenance_class": "SYNTHETIC"}
        ledger.receive(movement_id="H1", quantity=3, unit_cost_cents=None, **origin)
        ledger.issue(movement_id="H2", quantity=3, **origin)
        data = ledger.snapshot_bytes()
        self.assertEqual(sl.Subledger.from_snapshot_bytes(data).snapshot_bytes(), data)

        def early(doc):
            for movement in doc["movements"]["ULSD"]:
                movement.update({"effective_at_utc": "2026-04-10T06:00:00.000000Z", "period": "2026-04"})
            for hold in doc["holds"].values():
                hold["period"] = "2026-04"

        def short(doc):
            doc["movements"]["ULSD"][1]["quantity"] = "4/1"

        for why, change in {"a movement before the first period": early, "an issue of more than was on hand": short}.items():
            with self.assertRaises(sl.SubledgerError, msg=f"{why} was restored"):
                sl.Subledger.from_snapshot_bytes(recomputed(data, change))

    def test_restore_in_place_keeps_the_object_and_undoes_every_change(self):
        ledger = self.build()
        data = ledger.snapshot_bytes()
        same = ledger
        ledger.resolve_cost("HOLD-G2", 7)
        ledger.close_period("2026-05")
        ledger.set_credit_limit("CUST-08", 5)
        self.assertNotEqual(ledger.snapshot_bytes(), data)
        ledger.restore_in_place(data)
        self.assertIs(ledger, same)
        self.assertEqual(ledger.snapshot_bytes(), data, "a rollback left a change behind")
        self.assertEqual(ledger.post(entry("JE-9", [("1100-CASH", 5, 0), ("3000-EQUITY", 0, 5)]))["entry_id"], "JE-9")
        with self.assertRaises(sl.SubledgerError):
            ledger.restore_in_place(sl.Subledger.from_snapshot_bytes(data, "what-if").snapshot_bytes())

    def test_bytes_that_were_edited_are_refused_even_with_a_fresh_digest(self):
        data = self.build().snapshot_bytes()
        record = json.loads(data)

        def set_path(*path_and_value):
            *path, value = path_and_value

            def change(doc):
                target = doc
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = value
            return change

        ar = next(i for i, e in enumerate(record["entries"]) if e["entry_id"] == "JE-AR")
        m4 = next(i for i, e in enumerate(record["entries"]) if e["entry_id"] == "JE-M4")
        edits = {
            "an entry one cent out of balance": set_path("entries", ar, "lines", 0, "debit_cents", 1_025_001),
            "a pool worth more than its movements": set_path("pools", "ULSD", "exact_cents", "5/1"),
            "an inventory account off its pool": set_path("pools", "GASOLINE", "gl_cents", 51),
            "a hold that was dropped": lambda doc: doc["holds"].pop("HOLD-G3"),
            "a hold that no movement has": lambda doc: doc["holds"].update({"HOLD-X": {**doc["holds"]["HOLD-G2"], "hold_id": "HOLD-X"}}),
            "an unknown cost written as 0 without its entry": lambda doc: doc["movements"]["GASOLINE"][1].update(
                {"unit_cost_cents": "0/1", "valued": True, "hold_id": None}),
            "a period closed over an unknown cost": set_path("closed_periods", ["2026-05"]),
            "closed periods out of order": set_path("closed_periods", ["2026-06"]),
            "a movement entry with another amount": lambda doc: (
                doc["entries"][m4]["lines"][0].update({"debit_cents": 133}), doc["entries"][m4]["lines"][1].update({"debit_cents": 2})),
            "a movement entry that was removed": lambda doc: doc["entries"].pop(m4),
            "a credit limit below zero": set_path("credit_limits", "CUST-07", -1),
            "a credit limit under a second spelling": lambda doc: doc["credit_limits"].update({"cust-07": 10**12}),
            "a denied order marked as committed": lambda doc: doc["credit_orders"]["ORD-1"].update({"decision": "DENY"}),
            "an override with a boolean ceiling": set_path("credit_overrides", 0, "ceiling_cents", True),
            "another schema": set_path("schema", "ppc-subledger/2"),
            "an extra field": set_path("memo", "x"),
            "an entry of another Branch": set_path("entries", ar, "branch_id", "what-if"),
            "a quantity below zero": set_path("movements", "ULSD", 0, "quantity", "-3/1"),
            "a fraction not in lowest terms": set_path("movements", "ULSD", 0, "quantity", "6/2"),
            "a movement of unknown cost without a source": set_path("movements", "GASOLINE", 1, "source_ref", ""),
            "a movement of unknown cost of no provenance class": set_path("movements", "GASOLINE", 1, "provenance_class", "GUESS"),
            "a movement of unknown cost against no account": set_path("movements", "GASOLINE", 1, "contra_account", "9999-NOTHING"),
            "two overrides under one identifier": lambda doc: doc["credit_overrides"].append(dict(doc["credit_overrides"][0])),
        }
        for why, change in edits.items():
            with self.assertRaises(sl.SubledgerError, msg=f"{why} was restored"):
                sl.Subledger.from_snapshot_bytes(recomputed(data, change))
        ledger = self.build()
        ledger.post(entry("P", [("1100-CASH", 70, 0), ("3000-EQUITY", 0, 70)], kind="PROVISIONAL"))
        ledger.finalize("P", entry("R", [("1100-CASH", 0, 70), ("3000-EQUITY", 70, 0)], kind="REVERSAL", reverses="P"),
                        entry("F", [("1100-CASH", 75, 0), ("3000-EQUITY", 0, 75)]))
        ledger.reserve_credit(order_id="ORD-2", customer_id="CUST-07", order_cents=100_000, at_utc="2026-05-07T00:00:00.000000Z")
        ledger.reserve_credit(order_id="ORD-3", customer_id="CUST-99", order_cents=1, at_utc="2026-05-07T00:00:00.000000Z")
        ledger.reserve_credit(order_id="ORD-4", customer_id="CUST-07", order_cents=100_001, at_utc="2026-05-30T00:00:00.000000Z")
        self.assertEqual([ledger.credit_orders[f"ORD-{n}"]["reason"] for n in (1, 2, 3, 4)],
                         ["WITHIN_LIMIT", "CREDIT_MANAGER_OVERRIDE", "NO_CREDIT_LIMIT_ON_RECORD", "OVER_CREDIT_LIMIT"])
        ledger.settle_credit("ORD-3", "CANCELLED")
        full = ledger.snapshot_bytes()
        self.assertEqual(sl.Subledger.from_snapshot_bytes(full).snapshot_bytes(), full)
        place = {e["entry_id"]: i for i, e in enumerate(ledger.entries)}
        forged = {"entry_id": "JE-G2", "idempotency_key": "movement:G2", "branch_id": "main", "period": "2026-05", "effective_at_utc": AT,
                  "kind": "FINAL", "currency": "USD", "reverses": None, "source_ref": "SRC-1", "provenance_class": "SYNTHETIC",
                  "lines": [{"account": "5000-COST-OF-GOODS-SOLD", "debit_cents": 9, "credit_cents": 0},
                            {"account": "2150-ACCRUED-PURCHASES", "debit_cents": 0, "credit_cents": 9}]}
        second = {**ledger.entries[place["R"]], "entry_id": "R2", "idempotency_key": "key:R2"}
        third = {**ledger.entries[place["F"]], "entry_id": "F2", "idempotency_key": "key:F2"}

        def order(name, **changes):
            return lambda doc: doc["credit_orders"][name].update(changes)

        later = {
            "an entry for a movement of unknown cost": lambda doc: doc["entries"].append(forged),
            "an entry under the name of a movement of unknown cost": lambda doc: doc["entries"].append({**forged, "idempotency_key": "key:x"}),
            "a reversal of an entry that is not there": set_path("entries", place["R"], "reverses", "P-9"),
            "a reversal of an entry that is final": set_path("entries", place["R"], "reverses", "JE-AR"),
            "a second reversal of one entry": lambda doc: doc["entries"].extend([second, third]),
            "a reversal of another amount": lambda doc: [line.update({k: 71 for k in ("debit_cents", "credit_cents") if line[k]})
                                                        for line in doc["entries"][place["R"]]["lines"]],
            "a reversal before the entry it reverses": set_path("entries", place["R"], "effective_at_utc", "2026-05-01T06:00:00.000000Z"),
            "a reversal without its final entry": lambda doc: doc["entries"].pop(place["F"]),
            "a decision at no instant": order("ORD-1", decided_at_utc="yesterday"),
            "an exposure that does not give the decision": order("ORD-1", exposure_cents=1_500_001),
            "an exposure that is no amount": order("ORD-1", exposure_cents=1_425_000.0),
            "a limit that does not give the decision": order("ORD-1", limit_cents=5),
            "a decision for another reason": order("ORD-1", reason="CREDIT_MANAGER_OVERRIDE"),
            "an override on a decision that needed none": order("ORD-1", override_id="OVR-1"),
            "an override that is not on record": order("ORD-2", override_id="OVR-9"),
            "an override that had ended": order("ORD-2", decided_at_utc="2026-05-21T00:00:00.000000Z"),
            "an order denied inside its limit": order("ORD-4", exposure_cents=100_001),
        }
        for why, change in later.items():
            with self.assertRaises(sl.SubledgerError, msg=f"{why} was restored"):
                sl.Subledger.from_snapshot_bytes(recomputed(full, change))
        for raw in (data[:-1], data + b" ", data.replace(b'"main"', b'"mian"'), b"{}", b"[]", b"", b"not json",
                    json.dumps(json.loads(data), indent=1).encode()):
            with self.assertRaises(sl.SubledgerError):
                sl.Subledger.from_snapshot_bytes(raw)
        self.assertEqual(sl.Subledger.from_snapshot_bytes(recomputed(data, lambda doc: None)).snapshot_bytes(), data)


if __name__ == "__main__":
    unittest.main()
