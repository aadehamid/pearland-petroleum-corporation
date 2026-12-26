"""The thin double-entry subledger of PPC World Model v2.

Decision: ADR-0094. Property ID: ``WM2-RUN-01``. Finance and GL is the one domain that
writes here. Commercial and CRM reads :func:`Subledger.credit_status` and changes nothing.

The rules, each of which fails closed:

* Every amount in a journal is a whole number of US cents. A boolean, a fraction or a text
  is refused, and so is any currency other than ``USD``.
* A journal entry balances to the cent: its debits equal its credits.
* Inventory is valued by the moving weighted average, in exact ``Fraction`` arithmetic. An
  amount becomes cents by ``ROUND_HALF_EVEN``. After every movement the inventory account
  equals the exact value of the pool rounded to cents, and what rounding leaves over is a
  line on the rounding-variance account of the same entry.
* A cost that nobody knows is ``None`` and never ``0``. A receipt without a cost posts
  nothing and puts an ``UNKNOWN_COST`` hold on its period. Every later movement of that
  product is held too, because the value of the pool after it depends on the missing cost.
  A period with a hold cannot take its final close.
* A provisional entry is made final by a pair: a reversal that mirrors it and a final entry.
  Both post, or neither does.
* An order that takes a customer over the credit limit is denied unless a Credit Manager
  recorded an override that is in force and covers the new exposure. Credit is checked when
  the order is taken. An invoice for goods already delivered posts whatever the balance is,
  because the customer owes it, and the next order meets the higher receivable.
* A product, a customer and the key of an account have one spelling: capital letters, digits,
  and ``.``, ``_`` or ``-`` inside. So a second spelling never opens a second account.
* Only a movement writes an inventory account. A journal entry posted directly does not, and
  it does not take the identifier or the key that the entry of a movement has.
* A refused call changes nothing. Every entry a movement or a cost gives is worked out and
  checked before the first one posts.

The state is plain data. :meth:`Subledger.snapshot_bytes` gives it as canonical JSON under
the schema ``ppc-subledger/1``, and a Branch is forked from those bytes.
"""
from __future__ import annotations

import copy
import json
import re
from fractions import Fraction
from typing import Any, Iterable, Mapping, Optional, Sequence

from integration.v2 import clocks, world_calendar
from integration.v2.runtime_records import PROVENANCE_CLASSES, canonical as _canonical, digest as _digest, named as _named, sealed as _sealed

SCHEMA = "ppc-subledger/1"
CURRENCY = "USD"
UNKNOWN_COST = "UNKNOWN_COST"
MOVEMENT_ENTRY = "JE-"  # and the identifier of the movement
MOVEMENT_KEY = "movement:"
CREDIT_MANAGER_ROLE = "Credit Manager"

FINAL = "FINAL"
PROVISIONAL = "PROVISIONAL"
REVERSAL = "REVERSAL"
ENTRY_KINDS = (FINAL, PROVISIONAL, REVERSAL)

CASH = "1100-CASH"
ACCOUNTS_RECEIVABLE = "1200-ACCOUNTS-RECEIVABLE"
INVENTORY = "1300-INVENTORY"
ACCOUNTS_PAYABLE = "2100-ACCOUNTS-PAYABLE"
ACCRUED_PURCHASES = "2150-ACCRUED-PURCHASES"
EQUITY = "3000-EQUITY"
REVENUE = "4000-REVENUE"
COST_OF_GOODS_SOLD = "5000-COST-OF-GOODS-SOLD"
ROUNDING_VARIANCE = "6990-ROUNDING-VARIANCE"

# The chart of accounts. An account may carry one sub-ledger key after a colon, such as
# ``1300-INVENTORY:ULSD`` or ``1200-ACCOUNTS-RECEIVABLE:CUST-07``.
CHART = {
    CASH: "ASSET",
    ACCOUNTS_RECEIVABLE: "ASSET",
    INVENTORY: "ASSET",
    ACCOUNTS_PAYABLE: "LIABILITY",
    ACCRUED_PURCHASES: "LIABILITY",
    EQUITY: "EQUITY",
    REVENUE: "REVENUE",
    COST_OF_GOODS_SOLD: "EXPENSE",
    ROUNDING_VARIANCE: "EXPENSE",
}

ALLOW = "ALLOW"
ALLOW_BY_OVERRIDE = "ALLOW_BY_OVERRIDE"
DENY = "DENY"

CLOSED = "CLOSED"
BLOCKED = "BLOCKED"

_ENTRY_KEYS = {
    "entry_id", "idempotency_key", "branch_id", "period", "effective_at_utc", "kind", "currency",
    "lines", "reverses", "source_ref", "provenance_class",
}
_LINE_KEYS = {"account", "debit_cents", "credit_cents"}
_OVERRIDE_KEYS = {
    "override_id", "customer_id", "ceiling_cents", "approved_by_person_id",
    "requested_by_person_id", "recorded_at_utc", "valid_from_utc", "valid_until_utc",
}
CREDIT_OVERRIDE_ACTION_CLASS = "CREDIT_LIMIT_OVERRIDE"
_SNAPSHOT_KEYS = {
    "schema", "branch_id", "first_period", "entries", "closed_periods", "pools", "movements", "holds",
    "credit_limits", "credit_overrides", "credit_orders",
}
_MOVEMENT_KEYS = {
    "movement_id", "kind", "product", "quantity", "unit_cost_cents", "effective_at_utc", "period",
    "contra_account", "source_ref", "provenance_class", "valued", "hold_id",
}
_ORDER_KEYS = {
    "order_id", "customer_id", "order_cents", "decided_at_utc", "decision", "reason", "override_id",
    "exposure_cents", "limit_cents", "status",
}
_KEY = re.compile(r"[A-Z0-9](?:[A-Z0-9._-]*[A-Z0-9])?")
# Accounts that always carry a sub-ledger key: the product of an inventory pool and the
# customer of a receivable.
_KEYED_ACCOUNTS = (ACCOUNTS_RECEIVABLE, INVENTORY)


class SubledgerError(ValueError):
    """The subledger refused a posting. Nothing was posted."""


# ---------------------------------------------------------------------------------------
# Amounts
# ---------------------------------------------------------------------------------------

def is_key(value: Any) -> bool:
    """True for the one spelling of a product, a customer or an account key."""
    return type(value) is str and _KEY.fullmatch(value) is not None


def is_cents(value: Any) -> bool:
    """True for a whole number of cents. A boolean is no amount."""
    return type(value) is int


def to_cents(amount: Fraction) -> int:
    """Round an exact amount of cents to a whole number of cents by ``ROUND_HALF_EVEN``.

    The amount must be a ``Fraction``. A float is refused, because it is already rounded.
    """
    if type(amount) is not Fraction:
        raise SubledgerError("Expected an exact Fraction of cents")
    whole, rest = divmod(amount.numerator, amount.denominator)
    twice = 2 * rest
    if twice > amount.denominator or (twice == amount.denominator and whole % 2 == 1):
        whole += 1
    return whole


def _exact(value: Any, what: str, *, positive: bool) -> Fraction:
    """Return a quantity or a unit cost as a ``Fraction``. A float or a boolean is refused."""
    if type(value) is int:
        value = Fraction(value)
    if type(value) is not Fraction or value < 0 or (positive and value == 0):
        raise SubledgerError(f"{what}: expected an exact whole number or Fraction, {'above' if positive else 'not below'} zero")
    return value


def _fraction_text(value: Fraction) -> str:
    return f"{value.numerator}/{value.denominator}"


def _fraction_from_text(text: Any) -> Fraction:
    if type(text) is not str or text.count("/") != 1:
        raise SubledgerError("Malformed exact amount in a snapshot")
    numerator, denominator = text.split("/")
    value = Fraction(int(numerator), int(denominator))
    if _fraction_text(value) != text:
        raise SubledgerError("An exact amount in a snapshot is not in lowest terms")
    return value


# ---------------------------------------------------------------------------------------
# Journal entries
# ---------------------------------------------------------------------------------------

def account_problems(account: Any) -> list[str]:
    """Return why a text names no account of the chart."""
    if not _named(account):
        return ["account: expected a name"]
    base, colon, key = account.partition(":")
    if base not in CHART:
        return [f"account: {base!r} is not in the chart of accounts"]
    if colon and not is_key(key):
        return ["account: the key after the colon is capital letters, digits and . _ - inside"]
    if base in _KEYED_ACCOUNTS and not colon:
        return [f"account: {base} names its product or its customer after a colon"]
    return []


def entry_problems(entry: Any) -> list[str]:
    """Return every reason a record is not a journal entry this subledger posts."""
    if not isinstance(entry, Mapping):
        return ["entry: expected a record"]
    found = []
    if set(entry) != _ENTRY_KEYS:
        found.append(f"entry: expected exactly the keys {sorted(_ENTRY_KEYS)}")
        return found
    for name in ("entry_id", "idempotency_key", "branch_id", "source_ref"):
        if not _named(entry[name]):
            found.append(f"{name}: expected a name without outer spaces")
    if entry["currency"] != CURRENCY:
        found.append(f"currency: the subledger posts {CURRENCY} only")
    if entry["kind"] not in ENTRY_KINDS:
        found.append(f"kind: expected one of {list(ENTRY_KINDS)}")
    if (entry["kind"] == REVERSAL) != _named(entry["reverses"]) or (entry["kind"] != REVERSAL and entry["reverses"] is not None):
        found.append("reverses: a REVERSAL names the entry it reverses, and no other kind names one")
    if entry["provenance_class"] not in PROVENANCE_CLASSES:
        found.append(f"provenance_class: expected one of {list(PROVENANCE_CLASSES)}")
    try:
        period = world_calendar.period_of(entry["effective_at_utc"])
        if period != entry["period"]:
            found.append(f"period: the entry takes effect in {period}")
    except (ValueError, TypeError):
        found.append("effective_at_utc: expected a UTC instant with a Z and six decimals")
    lines = entry["lines"]
    if type(lines) is not list or len(lines) < 2:
        found.append("lines: expected at least two lines")
        return found
    debits = credits = 0
    for index, line in enumerate(lines):
        if not isinstance(line, Mapping) or set(line) != _LINE_KEYS:
            found.append(f"lines/{index}: expected exactly the keys {sorted(_LINE_KEYS)}")
            continue
        found.extend(f"lines/{index}/{problem}" for problem in account_problems(line["account"]))
        debit, credit = line["debit_cents"], line["credit_cents"]
        if not is_cents(debit) or not is_cents(credit) or debit < 0 or credit < 0:
            found.append(f"lines/{index}: an amount is a whole number of cents, not below zero")
            continue
        if (debit == 0) == (credit == 0):
            found.append(f"lines/{index}: exactly one of debit and credit is above zero")
        debits += debit
        credits += credit
    if debits != credits:
        found.append(f"lines: debits of {debits} cents do not equal credits of {credits} cents")
    return found


def imbalance_cents(entries: Iterable[Mapping[str, Any]]) -> int:
    """Return debits less credits over the entries. A sound journal gives 0."""
    total = 0
    for entry in entries:
        for line in entry["lines"]:
            total += line["debit_cents"] - line["credit_cents"]
    return total


def account_balances(entries: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """Return debits less credits for each account, in cents."""
    balances: dict[str, int] = {}
    for entry in entries:
        for line in entry["lines"]:
            balances[line["account"]] = balances.get(line["account"], 0) + line["debit_cents"] - line["credit_cents"]
    return dict(sorted(balances.items()))


def _line(account: str, debit: int = 0, credit: int = 0) -> dict[str, Any]:
    return {"account": account, "debit_cents": debit, "credit_cents": credit}


def mirrored_lines(lines: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return the lines of a reversal: each debit a credit and each credit a debit."""
    return [_line(line["account"], line["credit_cents"], line["debit_cents"]) for line in lines]


# ---------------------------------------------------------------------------------------
# Moving weighted-average valuation
# ---------------------------------------------------------------------------------------

def receipt_posting(
    quantity: Fraction, exact_cents: Fraction, gl_cents: int, received: Fraction, unit_cost_cents: Fraction
) -> dict[str, Any]:
    """Value one receipt into a pool and return the amounts of its journal entry.

    ``quantity``, ``exact_cents`` and ``gl_cents`` describe the pool before the receipt.
    The supplier is owed the receipt's exact value rounded to cents. The inventory account
    moves to the pool's new exact value rounded to cents. ``variance_cents`` is the debit
    (above zero) or credit (below zero) on the rounding-variance account that balances the two.
    """
    value = received * unit_cost_cents
    payable = to_cents(value)
    new_exact = exact_cents + value
    inventory_debit = to_cents(new_exact) - gl_cents
    return {
        "quantity": quantity + received,
        "exact_cents": new_exact,
        "gl_cents": gl_cents + inventory_debit,
        "payable_cents": payable,
        "inventory_debit_cents": inventory_debit,
        "variance_cents": payable - inventory_debit,
    }


def issue_posting(quantity: Fraction, exact_cents: Fraction, gl_cents: int, issued: Fraction) -> dict[str, Any]:
    """Value one issue out of a pool at its moving average and return the amounts of its entry.

    The cost of goods sold is the exact cost rounded to cents. The inventory account moves to
    the pool's new exact value rounded to cents, which is 0 when the pool is empty.
    ``variance_cents`` is the debit (above zero) or credit (below zero) on the
    rounding-variance account that balances the two.
    """
    if issued > quantity:
        raise SubledgerError("An issue cannot take more than the pool holds")
    cost = exact_cents * issued / quantity
    new_exact = exact_cents - cost
    cogs = to_cents(cost)
    inventory_credit = gl_cents - to_cents(new_exact)
    return {
        "quantity": quantity - issued,
        "exact_cents": new_exact,
        "gl_cents": gl_cents - inventory_credit,
        "cogs_cents": cogs,
        "inventory_credit_cents": inventory_credit,
        "variance_cents": inventory_credit - cogs,
    }


# ---------------------------------------------------------------------------------------
# Period close and credit
# ---------------------------------------------------------------------------------------

def close_decision(
    period: str,
    *,
    holds: Iterable[Mapping[str, Any]],
    closed_periods: Sequence[str],
    imbalance: int,
    first_period: str,
) -> dict[str, Any]:
    """Decide the final close of one period.

    The close is ``BLOCKED`` while a cost of that period or an earlier one is unknown, while
    the period before it is open, or when the journal does not balance to the cent. The
    answer lists every blocking item, so a blocked close is reported and never silent.
    """
    world_calendar.month_close_at_utc(period)
    blocked = []
    for hold in holds:
        if hold["period"] <= period:
            blocked.append({"reason": UNKNOWN_COST, "hold_id": hold["hold_id"], "period": hold["period"],
                            "product": hold["product"], "movement_id": hold["movement_id"]})
    if period in closed_periods or (period == first_period and closed_periods):
        blocked.append({"reason": "ALREADY_CLOSED", "period": period})
    elif period != first_period and (not closed_periods or closed_periods[-1] >= period
                                     or _next_period(closed_periods[-1]) != period):
        blocked.append({"reason": "PREVIOUS_PERIOD_OPEN", "period": period})
    if type(imbalance) is not int or imbalance != 0:
        blocked.append({"reason": "JOURNAL_OUT_OF_BALANCE", "imbalance_cents": imbalance})
    return {"period": period, "status": BLOCKED if blocked else CLOSED, "blocked": blocked}


def _next_period(period: str) -> str:
    year, month = int(period[:4]), int(period[5:7])
    return f"{year + 1:04d}-01" if month == 12 else f"{year:04d}-{month + 1:02d}"


def override_problems(override: Any) -> list[str]:
    """Return every reason a record has not the shape of a credit override.

    The shape says nothing about who approved it. :meth:`Subledger.record_credit_override`
    asks the workforce slice whether the approver held the Credit Manager's authority.
    """
    if not isinstance(override, Mapping) or set(override) != _OVERRIDE_KEYS:
        return [f"override: expected exactly the keys {sorted(_OVERRIDE_KEYS)}"]
    found = []
    for name in ("override_id", "customer_id", "approved_by_person_id", "requested_by_person_id"):
        if not _named(override[name]):
            found.append(f"{name}: expected a name without outer spaces")
    if not is_key(override["customer_id"]):
        found.append("customer_id: expected the one spelling of a customer")
    if not is_cents(override["ceiling_cents"]) or override["ceiling_cents"] <= 0:
        found.append("ceiling_cents: expected a whole number of cents above zero")
    if not found and override["approved_by_person_id"].casefold() == override["requested_by_person_id"].casefold():
        found.append("approved_by_person_id: the person who asks for an override does not approve it")
    try:
        recorded = clocks.utc_z_to_micros(override["recorded_at_utc"])
        start = clocks.utc_z_to_micros(override["valid_from_utc"])
        end = clocks.utc_z_to_micros(override["valid_until_utc"])
        if not start < end:
            found.append("valid_until_utc: the override ends after it starts")
        if recorded > start:
            found.append("valid_from_utc: an override does not start before it was recorded")
    except (ValueError, TypeError):
        found.append("clocks: expected three UTC instants with a Z and six decimals")
    return found


def credit_decision(
    *,
    customer_id: str,
    order_cents: int,
    receivable_cents: int,
    limit_cents: Optional[int],
    overrides: Iterable[Mapping[str, Any]],
    at: int,
) -> dict[str, Any]:
    """Decide whether an order of ``order_cents`` fits the customer's credit.

    The exposure after the order is the receivable plus the order. A customer with no limit
    on record is denied. An exposure above the limit is denied unless an override for that
    customer is in force at ``at`` and its ceiling covers the exposure. A malformed override
    gives nothing.
    """
    if not is_key(customer_id) or not is_cents(order_cents) or order_cents <= 0:
        raise SubledgerError("A credit check needs a customer and an order amount in cents above zero")
    if not is_cents(receivable_cents) or type(at) is not int:
        raise SubledgerError("A credit check needs the receivable in cents and an instant in microseconds")
    exposure = receivable_cents + order_cents
    answer = {"customer_id": customer_id, "exposure_cents": exposure, "limit_cents": limit_cents, "override_id": None}
    if not is_cents(limit_cents) or limit_cents < 0:
        return {**answer, "limit_cents": None, "decision": DENY, "reason": "NO_CREDIT_LIMIT_ON_RECORD"}
    if exposure <= limit_cents:
        return {**answer, "decision": ALLOW, "reason": "WITHIN_LIMIT"}
    for override in overrides:
        if override_problems(override) or override["customer_id"] != customer_id:
            continue
        start = clocks.utc_z_to_micros(override["valid_from_utc"])
        end = clocks.utc_z_to_micros(override["valid_until_utc"])
        if start <= at < end and exposure <= override["ceiling_cents"]:
            return {**answer, "decision": ALLOW_BY_OVERRIDE, "reason": "CREDIT_MANAGER_OVERRIDE",
                    "override_id": override["override_id"]}
    return {**answer, "decision": DENY, "reason": "OVER_CREDIT_LIMIT"}


# ---------------------------------------------------------------------------------------
# The subledger of one Branch
# ---------------------------------------------------------------------------------------

class Subledger:
    """The journal, the inventory pools and the credit records of one Branch."""

    def __init__(self, branch_id: str, first_period: str):
        if not _named(branch_id):
            raise SubledgerError("A subledger belongs to a named Branch")
        world_calendar.month_close_at_utc(first_period)
        self.branch_id = branch_id
        self.first_period = first_period
        self.entries: list[dict[str, Any]] = []
        self.posted_keys: dict[str, str] = {}
        self.pools: dict[str, dict[str, Any]] = {}
        self.movements: dict[str, list[dict[str, Any]]] = {}
        self.holds: dict[str, dict[str, Any]] = {}
        self.closed_periods: list[str] = []
        self.credit_limits: dict[str, int] = {}
        self.credit_overrides: list[dict[str, Any]] = []
        self.credit_orders: dict[str, dict[str, Any]] = {}
        self._reindex()

    def _reindex(self) -> None:
        """Build the lookups the methods use from the records. They hold nothing the records do not."""
        self._by_id = {entry["entry_id"]: entry for entry in self.entries}
        self._by_key = {entry["idempotency_key"]: entry for entry in self.entries}
        self._running = account_balances(self.entries)
        self._reversed = {entry["reverses"] for entry in self.entries if entry["kind"] == REVERSAL}
        self._movement_ids = {m["movement_id"] for moves in self.movements.values() for m in moves}
        self._on_hand = {product: sum(((m["quantity"] if m["kind"] == "RECEIPT" else -m["quantity"]) for m in moves), Fraction(0))
                         for product, moves in self.movements.items()}
        self._cursor = {product: next((index for index, m in enumerate(moves) if not m["valued"]), len(moves))
                        for product, moves in self.movements.items()}

    # -- journal ------------------------------------------------------------------------

    def _check(self, entry: Mapping[str, Any]) -> Optional[dict[str, Any]]:
        """Return the entry already posted under this key, or None when the entry may post."""
        problems = entry_problems(entry)
        if problems:
            raise SubledgerError("; ".join(problems))
        if entry["branch_id"] != self.branch_id:
            raise SubledgerError("The entry belongs to another Branch")
        if entry["idempotency_key"] in self.posted_keys:
            if self.posted_keys[entry["idempotency_key"]] != _digest(entry):
                raise SubledgerError("The idempotency key was used for another entry")
            return self._by_key[entry["idempotency_key"]]
        if entry["entry_id"] in self._by_id:
            raise SubledgerError("The entry identifier is taken")
        if entry["period"] in self.closed_periods:
            raise SubledgerError(f"The period {entry['period']} is closed")
        if entry["period"] < self.first_period:
            raise SubledgerError(f"The period {entry['period']} is before this subledger starts")
        return None

    @staticmethod
    def _no_inventory_line(entry: Mapping[str, Any]) -> None:
        if isinstance(entry, Mapping) and type(entry.get("lines")) is list:
            for line in entry["lines"]:
                if isinstance(line, Mapping) and type(line.get("account")) is str \
                        and line["account"].partition(":")[0] == INVENTORY:
                    raise SubledgerError("Only a movement writes an inventory account")

    def _no_movement_name(self, entry: Mapping[str, Any]) -> None:
        """Refuse a direct entry under the identifier or the key of a movement's own entry."""
        if isinstance(entry, Mapping):
            entry_id, key = entry.get("entry_id"), entry.get("idempotency_key")
            if (type(key) is str and key.startswith(MOVEMENT_KEY)) or (
                    type(entry_id) is str and entry_id.startswith(MOVEMENT_ENTRY)
                    and entry_id[len(MOVEMENT_ENTRY):] in self._movement_ids):
                raise SubledgerError("The identifier or the key belongs to the entry of a movement")

    def _append(self, entry: Mapping[str, Any]) -> dict[str, Any]:
        stored = copy.deepcopy(dict(entry))
        self.entries.append(stored)
        self.posted_keys[stored["idempotency_key"]] = _digest(stored)
        self._by_id[stored["entry_id"]] = self._by_key[stored["idempotency_key"]] = stored
        for line in stored["lines"]:
            self._running[line["account"]] = self._running.get(line["account"], 0) + line["debit_cents"] - line["credit_cents"]
        if stored["kind"] == REVERSAL:
            self._reversed.add(stored["reverses"])
        return copy.deepcopy(stored)

    def post(self, entry: Mapping[str, Any]) -> dict[str, Any]:
        """Post one balanced entry and return it. The same entry under the same key posts once."""
        if isinstance(entry, Mapping) and entry.get("kind") == REVERSAL:
            raise SubledgerError("A reversal posts only through finalize, together with its final entry")
        self._no_inventory_line(entry)
        self._no_movement_name(entry)
        already = self._check(entry)
        return copy.deepcopy(already) if already is not None else self._append(entry)

    def finalize(self, provisional_entry_id: str, reversal: Mapping[str, Any], final: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Make a provisional entry final by posting its reversal and the final entry together.

        The reversal must mirror the provisional entry line for line. A provisional entry is
        finalized once. When either entry is refused, neither posts.
        """
        original = self._by_id.get(provisional_entry_id) if type(provisional_entry_id) is str else None
        if original is None or original["kind"] != PROVISIONAL:
            raise SubledgerError("Only a posted provisional entry is finalized")
        self._no_inventory_line(final)
        for entry in (reversal, final):
            self._no_movement_name(entry)
        first, second = self._check(reversal), self._check(final)
        if reversal["kind"] != REVERSAL or reversal["reverses"] != provisional_entry_id or final["kind"] != FINAL:
            raise SubledgerError("Expected a REVERSAL of the provisional entry and a FINAL entry")
        if reversal["lines"] != mirrored_lines(original["lines"]):
            raise SubledgerError("The reversal does not mirror the provisional entry line for line")
        if first is not None and second is not None:
            return [copy.deepcopy(first), copy.deepcopy(second)]
        if first is not None or second is not None:
            raise SubledgerError("A reversal and its final entry post together")
        if provisional_entry_id in self._reversed:
            raise SubledgerError("The provisional entry was finalized before")
        if reversal["entry_id"] == final["entry_id"] or reversal["idempotency_key"] == final["idempotency_key"]:
            raise SubledgerError("The reversal and the final entry need their own identifiers and keys")
        if clocks.utc_z_to_micros(reversal["effective_at_utc"]) < clocks.utc_z_to_micros(original["effective_at_utc"]):
            raise SubledgerError("A reversal does not take effect before the entry it reverses")
        return [self._append(reversal), self._append(final)]

    def open_provisionals(self) -> list[str]:
        """Return the provisional entries that no reversal has made final yet."""
        reversed_ids = {e["reverses"] for e in self.entries if e["kind"] == REVERSAL}
        return [e["entry_id"] for e in self.entries if e["kind"] == PROVISIONAL and e["entry_id"] not in reversed_ids]

    def balances(self) -> dict[str, int]:
        return account_balances(self.entries)

    # -- inventory ----------------------------------------------------------------------

    def _movement_entry(self, movement: Mapping[str, Any], lines: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "entry_id": MOVEMENT_ENTRY + movement["movement_id"], "idempotency_key": MOVEMENT_KEY + movement["movement_id"],
            "branch_id": self.branch_id, "period": movement["period"], "effective_at_utc": movement["effective_at_utc"],
            "kind": FINAL, "currency": CURRENCY, "lines": [line for line in lines if line["debit_cents"] or line["credit_cents"]],
            "reverses": None, "source_ref": movement["source_ref"], "provenance_class": movement["provenance_class"],
        }

    @staticmethod
    def _valuation(movement: Mapping[str, Any], pool: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Return the amounts of one movement against a pool and the lines of its entry."""
        inventory = f"{INVENTORY}:{movement['product']}"
        if movement["kind"] == "RECEIPT":
            amounts = receipt_posting(pool["quantity"], pool["exact_cents"], pool["gl_cents"],
                                      movement["quantity"], movement["unit_cost_cents"])
            variance = amounts["variance_cents"]
            return amounts, [_line(inventory, debit=amounts["inventory_debit_cents"]),
                             _line(ROUNDING_VARIANCE, debit=max(variance, 0), credit=max(-variance, 0)),
                             _line(movement["contra_account"], credit=amounts["payable_cents"])]
        amounts = issue_posting(pool["quantity"], pool["exact_cents"], pool["gl_cents"], movement["quantity"])
        variance = amounts["variance_cents"]
        return amounts, [_line(movement["contra_account"], debit=amounts["cogs_cents"]),
                         _line(ROUNDING_VARIANCE, debit=max(variance, 0), credit=max(-variance, 0)),
                         _line(inventory, credit=amounts["inventory_credit_cents"])]

    def _plan(self, product: str, waiting: Iterable[Mapping[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """Value the waiting movements in order, up to the first unknown cost, and check each entry. Nothing changes.

        The answer has, for each movement that can be valued now, its entry and the pool after it.
        """
        pool = self.pools.get(product, {"quantity": Fraction(0), "exact_cents": Fraction(0), "gl_cents": 0})
        planned = []
        for movement in waiting:
            if movement["kind"] == "RECEIPT" and movement["unit_cost_cents"] is None:
                break
            amounts, lines = self._valuation(movement, pool)
            entry = self._movement_entry(movement, lines)
            if entry["lines"] and self._check(entry) is not None:
                raise SubledgerError("A movement was valued twice")
            pool = {"quantity": amounts["quantity"], "exact_cents": amounts["exact_cents"], "gl_cents": amounts["gl_cents"]}
            planned.append((entry, pool))
        return planned

    def _carry_out(self, product: str, planned: Iterable[tuple[dict[str, Any], dict[str, Any]]]) -> list[dict[str, Any]]:
        """Post the planned entries, move the pool and lift the holds of the movements that now have a value."""
        posted = []
        for entry, pool in planned:
            movement = self.movements[product][self._cursor[product]]
            if entry["lines"]:
                posted.append(self._append(entry))
            self.pools[product] = pool
            movement["valued"] = True
            self._cursor[product] += 1
            if movement["hold_id"] is not None:
                del self.holds[movement["hold_id"]]
                movement["hold_id"] = None
        return posted

    @staticmethod
    def _require_origin(movement_id: Any, contra_account: Any, source_ref: Any, provenance_class: Any) -> None:
        """Refuse a movement that does not say what it is, where it comes from or which account is on its other side."""
        if not _named(movement_id) or not _named(source_ref) or provenance_class not in PROVENANCE_CLASSES:
            raise SubledgerError("A movement needs an identifier, a source and a provenance class")
        if account_problems(contra_account) or contra_account.partition(":")[0] == INVENTORY:
            raise SubledgerError("A movement needs an account of the chart, other than inventory, for its other side")

    def _move(self, kind: str, *, movement_id: str, product: str, quantity: Any, unit_cost_cents: Any,
              effective_at_utc: str, contra_account: str, source_ref: str, provenance_class: str) -> dict[str, Any]:
        if not is_key(product):
            raise SubledgerError("A movement names its product in the one spelling of a product")
        self._require_origin(movement_id, contra_account, source_ref, provenance_class)
        quantity = _exact(quantity, "quantity", positive=True)
        cost = None if unit_cost_cents is None else _exact(unit_cost_cents, "unit_cost_cents", positive=False)
        try:
            period = world_calendar.period_of(effective_at_utc)
            at = clocks.utc_z_to_micros(effective_at_utc)
        except (ValueError, TypeError) as exc:
            raise SubledgerError("A movement takes effect at a UTC instant with a Z and six decimals") from exc
        if period in self.closed_periods or period < self.first_period:
            raise SubledgerError(f"The period {period} takes no movement")
        if movement_id in self._movement_ids:
            raise SubledgerError("The movement identifier is taken")
        if MOVEMENT_ENTRY + movement_id in self._by_id:
            raise SubledgerError("The identifier of the movement's entry is taken")
        log = self.movements.get(product, [])
        if log and at < clocks.utc_z_to_micros(log[-1]["effective_at_utc"]):
            raise SubledgerError("A movement does not come before the last movement of its product")
        if kind == "ISSUE" and quantity > self._on_hand.get(product, Fraction(0)):
            raise SubledgerError("An issue cannot take more than the product has on hand")
        movement = {
            "movement_id": movement_id, "kind": kind, "product": product, "quantity": quantity,
            "unit_cost_cents": cost, "effective_at_utc": effective_at_utc, "period": period,
            "contra_account": contra_account, "source_ref": source_ref, "provenance_class": provenance_class,
            "valued": False, "hold_id": None,
        }
        planned = self._plan(product, [*log[self._cursor.get(product, 0):], movement])
        # Nothing below this line refuses.
        self.pools.setdefault(product, {"quantity": Fraction(0), "exact_cents": Fraction(0), "gl_cents": 0})
        self.movements.setdefault(product, []).append(movement)
        self._movement_ids.add(movement_id)
        self._on_hand[product] = self._on_hand.get(product, Fraction(0)) + (quantity if kind == "RECEIPT" else -quantity)
        self._cursor.setdefault(product, 0)
        posted = self._carry_out(product, planned)
        if not movement["valued"]:
            movement["hold_id"] = f"HOLD-{movement_id}"
            self.holds[movement["hold_id"]] = {
                "hold_id": movement["hold_id"], "reason": UNKNOWN_COST, "product": product, "period": period,
                "movement_id": movement_id, "kind": kind,
            }
        return {"movement_id": movement_id, "cost_status": "VALUED" if movement["valued"] else UNKNOWN_COST,
                "hold_id": movement["hold_id"], "entries": posted}

    def receive(self, *, movement_id: str, product: str, quantity: Any, unit_cost_cents: Any, effective_at_utc: str,
                source_ref: str, provenance_class: str, contra_account: str = ACCRUED_PURCHASES) -> dict[str, Any]:
        """Record a receipt. ``unit_cost_cents`` of ``None`` means the cost is unknown.

        A receipt with a cost posts its entry. A receipt without one posts nothing and puts an
        ``UNKNOWN_COST`` hold on its period.
        """
        return self._move("RECEIPT", movement_id=movement_id, product=product, quantity=quantity,
                          unit_cost_cents=unit_cost_cents, effective_at_utc=effective_at_utc,
                          contra_account=contra_account, source_ref=source_ref, provenance_class=provenance_class)

    def issue(self, *, movement_id: str, product: str, quantity: Any, effective_at_utc: str, source_ref: str,
              provenance_class: str, contra_account: str = COST_OF_GOODS_SOLD) -> dict[str, Any]:
        """Record an issue at the moving average. It is held while an earlier cost is unknown."""
        return self._move("ISSUE", movement_id=movement_id, product=product, quantity=quantity,
                          unit_cost_cents=None, effective_at_utc=effective_at_utc,
                          contra_account=contra_account, source_ref=source_ref, provenance_class=provenance_class)

    def resolve_cost(self, hold_id: str, unit_cost_cents: Any) -> list[dict[str, Any]]:
        """Give the cost of a held receipt and post every movement that can now be valued."""
        hold = self.holds.get(hold_id) if type(hold_id) is str else None
        if hold is None or hold["kind"] != "RECEIPT":
            raise SubledgerError("Only the hold of a receipt takes a cost")
        cost = _exact(unit_cost_cents, "unit_cost_cents", positive=False)
        product = hold["product"]
        waiting = self.movements[product][self._cursor[product]:]
        movement = next(m for m in waiting if m["movement_id"] == hold["movement_id"])
        if movement["unit_cost_cents"] is not None:
            raise SubledgerError("The receipt has its cost and waits for the cost of an earlier one")
        planned = self._plan(product, [{**m, "unit_cost_cents": cost} if m is movement else m for m in waiting])
        movement["unit_cost_cents"] = cost
        return self._carry_out(product, planned)

    def unknown_cost_holds(self) -> list[dict[str, Any]]:
        return [copy.deepcopy(self.holds[key]) for key in sorted(self.holds)]

    # -- close and credit ---------------------------------------------------------------

    def close_period(self, period: str) -> dict[str, Any]:
        """Take the final close of a period, or report every item that blocks it."""
        decision = close_decision(period, holds=self.holds.values(), closed_periods=self.closed_periods,
                                  imbalance=imbalance_cents(self.entries), first_period=self.first_period)
        if decision["status"] == CLOSED and self._running != account_balances(self.entries):
            raise SubledgerError("The running balances are not the balances of the journal")
        if decision["status"] == CLOSED:
            self.closed_periods.append(period)
        return decision

    def set_credit_limit(self, customer_id: str, limit_cents: int) -> None:
        if not is_key(customer_id) or not is_cents(limit_cents) or limit_cents < 0:
            raise SubledgerError("A credit limit is a whole number of cents, not below zero, for a customer in its one spelling")
        self.credit_limits[customer_id] = limit_cents

    def record_credit_override(self, override: Mapping[str, Any], *, workforce_slice: Mapping[str, Any]) -> None:
        """Record an override that a Credit Manager approved for another person's request.

        The workforce slice decides: the approver must hold the authority to approve a
        ``CREDIT_LIMIT_OVERRIDE`` when the override was recorded, and is not the requester.
        """
        from integration.v2 import workforce  # the slice rules load a schema; a pure caller of this module does not

        problems = override_problems(override)
        if problems:
            raise SubledgerError("; ".join(problems))
        if any(o["override_id"] == override["override_id"] for o in self.credit_overrides):
            raise SubledgerError("The override identifier is taken")
        decision = workforce.approval_decision(
            workforce_slice, authority_name="APPROVE_ACTION", action_class=CREDIT_OVERRIDE_ACTION_CLASS,
            proposer_person_id=override["requested_by_person_id"], approver_person_id=override["approved_by_person_id"],
            approver_is_human=True, at_utc=override["recorded_at_utc"])
        if decision != ALLOW:
            raise SubledgerError(f"Only the {CREDIT_MANAGER_ROLE} approves a credit override, for another person's request")
        self.credit_overrides.append(copy.deepcopy(dict(override)))

    def receivable_cents(self, customer_id: str) -> int:
        return self._running.get(f"{ACCOUNTS_RECEIVABLE}:{customer_id}", 0)

    def committed_cents(self, customer_id: str) -> int:
        """Return the orders the customer's credit already carries that are not invoiced yet."""
        return sum(order["order_cents"] for order in self.credit_orders.values()
                   if order["customer_id"] == customer_id and order["status"] == "COMMITTED")

    def credit_check(self, customer_id: str, order_cents: int, at: int) -> dict[str, Any]:
        """Decide an order against the receivable plus the committed orders. Nothing is recorded."""
        if not is_key(customer_id):
            raise SubledgerError("A credit check names its customer in the one spelling of a customer")
        return credit_decision(customer_id=customer_id, order_cents=order_cents,
                               receivable_cents=self.receivable_cents(customer_id) + self.committed_cents(customer_id),
                               limit_cents=self.credit_limits.get(customer_id), overrides=self.credit_overrides, at=at)

    def reserve_credit(self, *, order_id: str, customer_id: str, order_cents: int, at_utc: str) -> dict[str, Any]:
        """Decide an order and record the answer: ``COMMITTED`` credit, or a ``HELD`` order.

        A committed order counts against the limit until it is settled. A held order counts
        for nothing and may be decided again, for example after an override. The same order
        asked twice gets the recorded answer.
        """
        if not _named(order_id) or not is_cents(order_cents):
            raise SubledgerError("An order has an identifier and an amount in whole cents")
        try:
            at = clocks.utc_z_to_micros(at_utc)
        except (ValueError, TypeError) as exc:
            raise SubledgerError("A credit decision is made at a UTC instant with a Z and six decimals") from exc
        known = self.credit_orders.get(order_id)
        if known is not None and (known["customer_id"] != customer_id or known["order_cents"] != order_cents):
            raise SubledgerError("The order identifier was used for another order")
        if known is not None and known["status"] != "HELD":
            return copy.deepcopy(known)
        decision = self.credit_check(customer_id, order_cents, at)
        record = {
            "order_id": order_id, "customer_id": customer_id, "order_cents": order_cents, "decided_at_utc": at_utc,
            "decision": decision["decision"], "reason": decision["reason"], "override_id": decision["override_id"],
            "exposure_cents": decision["exposure_cents"], "limit_cents": decision["limit_cents"],
            "status": "HELD" if decision["decision"] == DENY else "COMMITTED",
        }
        self.credit_orders[order_id] = record
        return copy.deepcopy(record)

    def settle_credit(self, order_id: str, outcome: str) -> dict[str, Any]:
        """Take an order off the customer's committed credit: it was ``INVOICED`` or ``CANCELLED``."""
        order = self.credit_orders.get(order_id) if type(order_id) is str else None
        if order is None or outcome not in ("INVOICED", "CANCELLED"):
            raise SubledgerError("Expected a recorded order and the outcome INVOICED or CANCELLED")
        if order["status"] == outcome:
            return copy.deepcopy(order)
        if order["status"] not in ("COMMITTED", "HELD") or (order["status"] == "HELD" and outcome == "INVOICED"):
            raise SubledgerError(f"An order that is {order['status']} does not become {outcome}")
        order["status"] = outcome
        return copy.deepcopy(order)

    def credit_status(self, customer_id: str) -> dict[str, Any]:
        """The read-only view Commercial and CRM gets, as a copy: nothing in it reaches the ledger."""
        limit = self.credit_limits.get(customer_id) if type(customer_id) is str else None
        receivable = self.receivable_cents(customer_id) if is_key(customer_id) else 0
        committed = self.committed_cents(customer_id) if is_key(customer_id) else 0
        return {
            "customer_id": customer_id, "limit_cents": limit, "receivable_cents": receivable,
            "committed_cents": committed,
            "available_cents": None if limit is None else limit - receivable - committed,
            "held_orders": sorted(order["order_id"] for order in self.credit_orders.values()
                                  if order["customer_id"] == customer_id and order["status"] == "HELD"),
        }

    # -- undo ---------------------------------------------------------------------------

    def undo_point(self) -> dict[str, Any]:
        """Return a copy of the state for ``undo``. A posted entry and a valued movement never change, so they are not copied."""
        point = {name: copy.copy(value) for name, value in vars(self).items()}
        for name in ("pools", "holds", "credit_orders"):
            point[name] = {key: dict(value) for key, value in point[name].items()}
        point["movements"] = {product: [*moves[:self._cursor[product]], *(dict(m) for m in moves[self._cursor[product]:])]
                              for product, moves in self.movements.items()}
        return point

    def undo(self, point: Mapping[str, Any]) -> None:
        """Put the subledger back to an ``undo_point`` of its own. A point is used once."""
        self.__dict__.update(point)

    # -- snapshot -----------------------------------------------------------------------

    def _payload(self) -> dict[str, Any]:
        def movement_wire(movement: Mapping[str, Any]) -> dict[str, Any]:
            cost = movement["unit_cost_cents"]
            return {**movement, "quantity": _fraction_text(movement["quantity"]),
                    "unit_cost_cents": None if cost is None else _fraction_text(cost)}

        return {
            "schema": SCHEMA, "branch_id": self.branch_id, "first_period": self.first_period,
            "entries": self.entries, "closed_periods": self.closed_periods,
            "pools": {product: {"quantity": _fraction_text(pool["quantity"]),
                                "exact_cents": _fraction_text(pool["exact_cents"]), "gl_cents": pool["gl_cents"]}
                      for product, pool in self.pools.items()},
            "movements": {product: [movement_wire(m) for m in moves] for product, moves in self.movements.items()},
            "holds": self.holds, "credit_limits": self.credit_limits, "credit_overrides": self.credit_overrides,
            "credit_orders": self.credit_orders,
        }

    def snapshot_bytes(self) -> bytes:
        """Return the whole state as canonical JSON with its SHA-256."""
        return _sealed(self._payload())

    def state_digest(self) -> str:
        """SHA-256 of the state without the Branch name, so a fork can be compared with its parent."""
        payload = self._payload()
        del payload["branch_id"]
        payload["entries"] = [{**entry, "branch_id": None} for entry in payload["entries"]]
        return _digest(payload)

    def restore_in_place(self, data: bytes) -> None:
        """Put this subledger back to a snapshot of its own Branch, keeping the object."""
        restored = type(self).from_snapshot_bytes(data)
        if restored.branch_id != self.branch_id:
            raise SubledgerError("The snapshot belongs to another Branch")
        self.__dict__.update(restored.__dict__)

    @classmethod
    def from_snapshot_bytes(cls, data: bytes, branch_id: Optional[str] = None) -> "Subledger":
        """Restore a subledger. With ``branch_id`` the copy belongs to that new Branch.

        The bytes must be the canonical form and carry their own digest. Every entry is
        checked again, the journal must balance, and every pool is valued again from its
        movements and must equal the stored pool and its inventory account. So bytes that
        were edited are refused, even when their digest was computed again.
        """
        try:
            record = json.loads(data)
            if type(record) is not dict:
                raise SubledgerError("Malformed subledger snapshot")
            claimed = record.pop("state_digest")
            if _canonical({**record, "state_digest": claimed}) != data or claimed != _digest(record) or record["schema"] != SCHEMA:
                raise SubledgerError("The snapshot is not canonical or its digest does not match")
            if set(record) != _SNAPSHOT_KEYS:
                raise SubledgerError("The snapshot has not exactly the fields of a subledger")
            ledger = cls(record["branch_id"], record["first_period"])
            ledger.entries = record["entries"]
            ledger.closed_periods = record["closed_periods"]
            ledger.holds = record["holds"]
            ledger.credit_limits = record["credit_limits"]
            ledger.credit_overrides = record["credit_overrides"]
            ledger.credit_orders = record["credit_orders"]
            ledger.pools = {product: {"quantity": _fraction_from_text(pool["quantity"]),
                                      "exact_cents": _fraction_from_text(pool["exact_cents"]), "gl_cents": pool["gl_cents"]}
                            for product, pool in record["pools"].items()}
            ledger.movements = {
                product: [{**m, "quantity": _fraction_from_text(m["quantity"]),
                           "unit_cost_cents": None if m["unit_cost_cents"] is None else _fraction_from_text(m["unit_cost_cents"])}
                          for m in moves]
                for product, moves in record["movements"].items()}
            ledger._verify()
        except (KeyError, TypeError, AttributeError, ValueError, StopIteration) as exc:
            if isinstance(exc, SubledgerError):
                raise
            raise SubledgerError("Malformed subledger snapshot") from exc
        if branch_id is not None:
            if not _named(branch_id) or branch_id == ledger.branch_id:
                raise SubledgerError("A fork needs a distinct Branch name")
            ledger.branch_id = branch_id
            for entry in ledger.entries:
                entry["branch_id"] = branch_id
        ledger.posted_keys = {entry["idempotency_key"]: _digest(entry) for entry in ledger.entries}
        ledger._reindex()
        return ledger

    def _verify(self) -> None:
        """Refuse a restored state that the methods of this class could not have produced."""
        if type(self.entries) is not list or type(self.closed_periods) is not list:
            raise SubledgerError("Malformed subledger snapshot")
        for entry in self.entries:
            if entry_problems(entry) or entry["branch_id"] != self.branch_id or entry["period"] < self.first_period:
                raise SubledgerError("The snapshot holds an entry that could not have been posted")
        if len({e["entry_id"] for e in self.entries}) != len(self.entries) or \
                len({e["idempotency_key"] for e in self.entries}) != len(self.entries):
            raise SubledgerError("The snapshot holds two entries under one identifier or key")
        expected, period = [], self.first_period
        for _ in self.closed_periods:
            expected.append(period)
            period = _next_period(period)
        if self.closed_periods != expected:
            raise SubledgerError("The closed periods of the snapshot do not follow one another from the first period")
        if set(self.pools) != set(self.movements) or not all(is_key(product) for product in self.pools):
            raise SubledgerError("The pools of the snapshot do not match its movements")
        balances, journal = self.balances(), {entry["entry_id"]: entry for entry in self.entries}
        held, seen, explained = {}, set(), set()
        for product, moves in self.movements.items():
            pool = {"quantity": Fraction(0), "exact_cents": Fraction(0), "gl_cents": 0}
            open_from, on_hand = None, Fraction(0)
            for index, movement in enumerate(moves):
                cost = movement.get("unit_cost_cents")
                if set(movement) != _MOVEMENT_KEYS or movement["product"] != product or movement["movement_id"] in seen \
                        or movement["kind"] not in ("RECEIPT", "ISSUE") \
                        or type(movement["valued"]) is not bool or movement["quantity"] <= 0 \
                        or (cost is not None and (cost < 0 or movement["kind"] == "ISSUE")) \
                        or movement["period"] != world_calendar.period_of(movement["effective_at_utc"]) \
                        or movement["period"] < self.first_period \
                        or (index and clocks.utc_z_to_micros(movement["effective_at_utc"])
                            < clocks.utc_z_to_micros(moves[index - 1]["effective_at_utc"])):
                    raise SubledgerError("The snapshot holds a malformed movement")
                self._require_origin(*(movement[name] for name in ("movement_id", "contra_account", "source_ref", "provenance_class")))
                on_hand += movement["quantity"] if movement["kind"] == "RECEIPT" else -movement["quantity"]
                if on_hand < 0:
                    raise SubledgerError("The snapshot issues more of a product than it had on hand")
                seen.add(movement["movement_id"])
                if movement["valued"]:
                    if open_from is not None or movement["hold_id"] is not None:
                        raise SubledgerError("The snapshot values a movement after one that is held")
                    amounts, lines = self._valuation(movement, pool)
                    entry = self._movement_entry(movement, lines)
                    if (journal.get(entry["entry_id"]) != entry) if entry["lines"] else (entry["entry_id"] in journal):
                        raise SubledgerError("A movement of the snapshot does not have the entry its valuation gives")
                    explained.add(entry["entry_id"])
                    pool = {"quantity": amounts["quantity"], "exact_cents": amounts["exact_cents"], "gl_cents": amounts["gl_cents"]}
                else:
                    open_from = index if open_from is None else open_from
                    hold_id = f"HOLD-{movement['movement_id']}"
                    if movement["hold_id"] != hold_id:
                        raise SubledgerError("The snapshot holds a movement without its hold")
                    held[hold_id] = {
                        "hold_id": hold_id, "reason": UNKNOWN_COST, "product": product,
                        "period": movement["period"], "movement_id": movement["movement_id"], "kind": movement["kind"],
                    }
                    if movement["period"] in self.closed_periods:
                        raise SubledgerError("The snapshot closed a period that holds an unknown cost")
            if open_from is not None and not (moves[open_from]["kind"] == "RECEIPT" and moves[open_from]["unit_cost_cents"] is None):
                raise SubledgerError("The snapshot holds a movement that no unknown cost explains")
            if pool != self.pools[product] or balances.get(f"{INVENTORY}:{product}", 0) != pool["gl_cents"]:
                raise SubledgerError("An inventory account of the snapshot does not equal its pool")
        if held != self.holds:
            raise SubledgerError("The holds of the snapshot do not match its movements")
        for entry in self.entries:
            if entry["entry_id"] in explained:
                continue  # compared with the valuation of its movement above
            if entry["idempotency_key"].startswith(MOVEMENT_KEY) or any(
                    line["account"].partition(":")[0] == INVENTORY for line in entry["lines"]) or (
                    entry["entry_id"].startswith(MOVEMENT_ENTRY) and entry["entry_id"][len(MOVEMENT_ENTRY):] in seen):
                raise SubledgerError("The snapshot holds an inventory entry that no movement explains")
        self._verify_reversals()
        if imbalance_cents(self.entries) != 0:
            raise SubledgerError("The journal of the snapshot does not balance")
        if type(self.credit_limits) is not dict or any(
                not is_key(customer) or not is_cents(limit) or limit < 0 for customer, limit in self.credit_limits.items()):
            raise SubledgerError("The snapshot holds a malformed credit limit")
        if type(self.credit_overrides) is not list or any(override_problems(override) for override in self.credit_overrides) \
                or len({override["override_id"] for override in self.credit_overrides}) != len(self.credit_overrides):
            raise SubledgerError("The snapshot holds a malformed credit override")
        if type(self.credit_orders) is not dict:
            raise SubledgerError("The snapshot holds a malformed credit order")
        for order_id, order in self.credit_orders.items():
            if type(order) is not dict or set(order) != _ORDER_KEYS or order["order_id"] != order_id or not is_key(order["customer_id"]) \
                    or not is_cents(order["order_cents"]) or order["order_cents"] <= 0 \
                    or order["decision"] not in (ALLOW, ALLOW_BY_OVERRIDE, DENY) \
                    or order["status"] not in ("COMMITTED", "HELD", "INVOICED", "CANCELLED") \
                    or (order["status"] == "HELD" and order["decision"] != DENY) \
                    or (order["status"] in ("COMMITTED", "INVOICED") and order["decision"] == DENY) \
                    or not _named(order_id) or not self._decision_holds(order):
                raise SubledgerError("The snapshot holds a malformed credit order")

    def _verify_reversals(self) -> None:
        """Refuse a reversal that ``finalize`` could not have posted: it mirrors an earlier provisional entry, once, beside its final entry."""
        provisional: dict[str, dict[str, Any]] = {}
        for index, entry in enumerate(self.entries):
            if entry["kind"] == PROVISIONAL:
                provisional[entry["entry_id"]] = entry
            elif entry["kind"] == REVERSAL:
                original = provisional.pop(entry["reverses"], None)
                following = self.entries[index + 1] if index + 1 < len(self.entries) else None
                if original is None or entry["lines"] != mirrored_lines(original["lines"]) \
                        or clocks.utc_z_to_micros(entry["effective_at_utc"]) < clocks.utc_z_to_micros(original["effective_at_utc"]) \
                        or following is None or following["kind"] != FINAL or following["idempotency_key"].startswith(MOVEMENT_KEY):
                    raise SubledgerError("The snapshot holds a reversal that no finalized entry explains")

    def _decision_holds(self, order: Mapping[str, Any]) -> bool:
        """Tell whether the recorded decision follows from the exposure, the limit and the override the order names.

        A denied order is judged without overrides, because one may have been recorded after the decision.
        """
        if not is_cents(order["exposure_cents"]):
            return False
        named = [] if order["decision"] == DENY else [o for o in self.credit_overrides if o["override_id"] == order["override_id"]]
        answer = credit_decision(
            customer_id=order["customer_id"], order_cents=order["order_cents"], receivable_cents=order["exposure_cents"] - order["order_cents"],
            limit_cents=order["limit_cents"], overrides=named, at=clocks.utc_z_to_micros(order["decided_at_utc"]))
        return all(order[name] == answer[name] and type(order[name]) is type(answer[name]) for name in answer)
