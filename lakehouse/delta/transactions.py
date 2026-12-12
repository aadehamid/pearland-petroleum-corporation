"""Shared local and object-store checks for PPC Delta transaction identity."""
from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import Any


class DeliveryConflict(ValueError):
    """The durable evidence conflicts with the proposed transaction."""


def commit_number(filename: str) -> int | None:
    """Exclude checkpoints, temporary files and compacted log ranges."""
    match = re.fullmatch(r"([0-9]{20})\.json", filename)
    return int(match[1]) if match else None


def find_transaction(logs: Iterable[tuple[int, str]], app: str, version: int) -> int | None:
    """Return the exact Delta commit. Block a suppressed write if only a later marker exists."""
    if not app or type(version) is not int or version < 0:
        raise ValueError("Expected an application and a nonnegative integer transaction version")
    exact = None
    latest = -1
    for number, raw in logs:
        for line in raw.splitlines():
            if not line.strip():
                continue
            txn = json.loads(line).get("txn")
            if txn is None or txn["appId"] != app:
                continue
            current = txn["version"]
            if type(current) is not int or current <= latest:
                raise DeliveryConflict("Duplicate or out-of-order Delta transaction")
            latest = current
            if current == version:
                exact = number
    if exact is None and latest > version:
        raise DeliveryConflict("A later Delta transaction cannot prove a missing version")
    return exact


def require_same_rows(actual: Sequence[Mapping[str, Any]], expected: Sequence[Mapping[str, Any]]) -> None:
    """Compare complete rows as a multiset, including duplicate counts and numeric types."""
    def canonical(rows):
        return Counter(json.dumps(dict(row), sort_keys=True, allow_nan=False) for row in rows)

    if not expected or canonical(actual) != canonical(expected):
        raise DeliveryConflict("Delta rows differ from the intended batch")
