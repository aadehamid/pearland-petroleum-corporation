"""CrossHair checks for the ppc-verification/1 gate result (issue 264, ADR-0098).

Property ``WM2-VER-01``: a check that ends as INCONCLUSIVE, TIMEOUT or UNSUPPORTED is never
accepted, and a gate that holds one never reports a pass.

Zero counterexamples is a bounded check, not a proof (ADR-0090).
"""
from __future__ import annotations

from scripts.verification_report import BLOCKING, accepted, gate_outcome

_BLOCKING = ("INCONCLUSIVE", "TIMEOUT", "UNSUPPORTED")
_KEYS = ("kernel", "dreal", "po03_mutant_order", "po-audit-archive")


def prop_blocked_gate_never_passes(rejected: int, blocked: int, missing: int, exit_code: int,
                                   is_stale: bool, omitted: bool) -> str:
    """
    pre: rejected >= 0 and blocked >= 1 and missing >= 0
    post: _ in ("stale", "failed", "INCONCLUSIVE")
    """
    return gate_outcome(rejected, blocked, missing, exit_code, is_stale, omitted)


def prop_gate_passes_only_when_clean(rejected: int, blocked: int, missing: int, exit_code: int,
                                     is_stale: bool, omitted: bool) -> str:
    """
    pre: rejected >= 0 and blocked >= 0 and missing >= 0
    post: (_ in ("passed", "passed with omissions")) == (rejected == 0 and blocked == 0 and missing == 0 and exit_code == 0 and not is_stale)
    """
    return gate_outcome(rejected, blocked, missing, exit_code, is_stale, omitted)


def prop_unfinished_check_without_failure_is_inconclusive(blocked: int, missing: int, exit_code: int,
                                                          omitted: bool) -> str:
    """
    pre: blocked >= 1 and missing >= 0
    post: _ == "INCONCLUSIVE"
    """
    return gate_outcome(0, blocked, missing, exit_code, False, omitted)


def prop_blocking_result_never_accepted_boundary(result: int, key: int, quint: bool) -> bool:
    """
    pre: 0 <= result <= 2 and 0 <= key <= 3
    post: __return__
    """
    row = {"status": _BLOCKING[result], "reason": "The search did not finish", "input_sha256": {}}
    return _BLOCKING[result] in BLOCKING and not accepted("quint" if quint else "checks", _KEYS[key], row)
