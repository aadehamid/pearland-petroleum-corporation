"""CrossHair checks for the budget, backoff, model and cache rules of the Kimi author.

Property ``WM2-KIMI-01`` (issue 269, ADR-0095, ADR-0102 and ADR-0104). Each postcondition states the rule in
its own words and with its own numbers, so CrossHair compares the code with the rule on every input
in the stated domain. The rules are one allowed model and effort, no call that could pass a cap, a chunk
allowance, four waits between transient failures, eight provenance fields, no reuse of a cache entry
whose header differs, and a pilot whose totals fit the bulk caps.

Zero counterexamples is a bounded check, not a proof (ADR-0090).
"""
from __future__ import annotations

from generators.v2.kimi_guards import (
    BLOCKED_ALIASES,
    CUT_OFF_CALL,
    FULL_RUN,
    INCREMENTAL_RUN,
    PILOT_RUN,
    PROVENANCE_FIELDS,
    ModelRefused,
    Usage,
    answer_refusal,
    backoff_seconds,
    bulk_fits,
    cache_verdict,
    chunk_state,
    cut_off_usage,
    may_start_call,
    output_limit,
    provenance_problems,
    require_author,
    scaled_up,
    tokens_of,
    workers_allowed,
)

_RUNS = (FULL_RUN, INCREMENTAL_RUN, PILOT_RUN)
_HEADER = {
    "requested_model_alias": "kimi-code/k3.1-pro", "resolved_model_id": "k3.1-pro", "fallback_used": False, "fallback_reason": None,
    "cli_version": "2.11.0", "effective_effort": "high", "prompt_template_version": "v1", "facts_sha256": "a" * 64,
}
_OTHER = {
    "requested_model_alias": "kimi-code/kimi-for-coding", "resolved_model_id": "kimi-code/kimi-for-coding", "fallback_used": True, "fallback_reason": "x",
    "cli_version": "2.12.0", "effective_effort": "max", "prompt_template_version": "v2", "facts_sha256": "b" * 64,
}
_WANTED = {**_HEADER, "resolved_model_id": None}  # before a call, a run knows no model that answered
_NAMES = ("kimi-code/k3.1-pro", *sorted(BLOCKED_ALIASES), "kimi-code/kimi-for-coding", "KIMI-CODE/K3.1-PRO", "")


def prop_the_output_cap_keeps_the_allowance(characters: int) -> int:
    """
    pre: characters >= 0
    post: _ >= 0
    post: _ == 0 or (characters * 10 + 31) // 32 + 2000 + _ <= 35000
    post: _ == 0 or ((characters * 10 + 31) // 32 + 2000) * 2000 + _ * 10000 <= 150000000
    """
    return output_limit(characters)


def prop_a_call_starts_only_inside_the_token_cap(given: int, cached: int, output: int, flying: int) -> bool:
    """
    pre: given >= 0 and cached >= 0 and output >= 0 and 0 <= flying <= 12
    post: not _ or given + cached + output + (flying + 1) * 35000 <= 300000
    """
    return may_start_call(Usage(given, cached, output), flying, 0.0, PILOT_RUN)


def prop_a_call_starts_only_inside_the_cost_cap(given: int, cached: int, output: int, flying: int) -> bool:
    """
    pre: given >= 0 and cached >= 0 and output >= 0 and 0 <= flying <= 12
    post: not _ or given * 2000 + cached * 200 + output * 10000 + (flying + 1) * 150000000 <= 1000000000
    """
    return may_start_call(Usage(given, cached, output), flying, 0.0, PILOT_RUN)


def prop_a_call_that_fits_may_start(output: int, seconds: int) -> bool:
    """
    pre: 0 <= output and 0 <= seconds <= 1000000
    post: _ == (output + 35000 <= 8500000 and output * 10000 + 150000000 <= 46000000000 and seconds < 14400)
    """
    return may_start_call(Usage(0, 0, output), 0, float(seconds), FULL_RUN)


def prop_no_call_starts_after_the_time_cap_boundary(run: int, late: int) -> bool:
    """
    pre: 0 <= run <= 2 and -2 <= late <= 2
    post: _ == (late < 0)
    """
    for number, seconds in enumerate((14400, 1800, 900)):
        for offset in (-2, -1, 0, 1, 2):
            if number == run and offset == late:
                return may_start_call(Usage(), 0, float(seconds + offset), _RUNS[number])
    return late < 0


def prop_chunk_allowance(given: int, output: int) -> str:
    """
    pre: given >= 0 and output >= 0
    post: (_ == "STOP") == (given + output >= 35000 or given * 2000 + output * 10000 >= 150000000)
    post: (_ == "OK") == (given + output < 20000 and given * 2000 + output * 10000 < 80000000)
    """
    return chunk_state(Usage(given, 0, output))


def prop_worker_limit(workers: int, raised: bool) -> bool:
    """
    post: _ == (1 <= workers <= (12 if raised else 4))
    """
    return workers_allowed(workers, raised)


def prop_four_waits_then_stop_boundary(failures: int, row: int) -> bool:
    """
    pre: 1 <= failures <= 9 and 0 <= row <= 6
    post: __return__
    """
    for count, step in ((1, 15), (2, 30), (3, 60), (4, 120), (5, None), (6, None), (7, None), (8, None), (9, None)):
        for number, asked in enumerate((None, 0.0, 14.0, 16.0, 45.0, 120.0, 121.0)):
            if count == failures and number == row:
                wanted = None if step is None else max(step, asked or 0)
                return backoff_seconds(count, asked, 0.0) == wanted
    return False


def prop_tokens_are_never_underestimated(characters: int) -> int:
    """
    pre: characters >= 0
    post: _ * 32 >= characters * 10 and (_ - 1) * 32 < characters * 10
    """
    return tokens_of(characters)


def prop_only_the_author_may_write_boundary(row: int) -> bool:
    """
    pre: 0 <= row <= 8
    post: _ == (row == 0)
    """
    try:
        return require_author(_NAMES[row]) == "kimi-code/k3.1-pro"
    except ModelRefused:
        return False


def prop_a_missing_provenance_field_is_reported_boundary(field: int, drop: bool) -> bool:
    """
    pre: 0 <= field <= 7
    post: _ == drop
    """
    header = dict(_HEADER)
    if drop:
        del header[PROVENANCE_FIELDS[field]]
    return bool(provenance_problems(header))


def prop_a_changed_header_is_no_hit_boundary(field: int, change: bool, strict: bool) -> str:
    """
    pre: 0 <= field <= 7
    post: _ == ("HIT" if not change else "HIT_WITH_OLDER_CLI" if field == 4 and not strict else "MISS")
    """
    name = PROVENANCE_FIELDS[field]
    header = {**_HEADER, name: _OTHER[name]} if change else dict(_HEADER)
    return cache_verdict({"artifact_id": "A", "provenance": header}, "A", _WANTED, invalidate_cli_drift=strict)


def prop_the_projection_rounds_up(measured: int) -> int:
    """
    pre: measured >= 0
    post: _ * 12 >= measured * 750 and (_ - 1) * 12 < measured * 750
    """
    return scaled_up(measured, 12, 750)


def prop_the_bulk_run_fits_all_three_caps(tokens: int, nanos: int, seconds: int) -> bool:
    """
    pre: tokens >= 0 and nanos >= 0 and seconds >= 0
    post: _ == (tokens <= 8500000 and nanos <= 46000000000 and seconds <= 14400)
    """
    return bulk_fits(tokens, nanos, seconds, FULL_RUN)


def prop_a_cut_off_call_stays_inside_the_cap(given: int, cached: int, output: int) -> bool:
    """
    pre: given >= 0 and cached >= 0 and output >= 0
    post: _
    """
    spent = Usage(given, cached, output)
    if not may_start_call(spent, 0, 0.0, PILOT_RUN):
        return True
    after = spent.plus(CUT_OFF_CALL)
    return after.tokens <= 300_000 and after.nanos <= 1_000_000_000


def prop_a_cut_off_call_costs_its_whole_allowance(given: int, cached: int, output: int) -> Usage:
    """
    pre: given >= 0 and cached >= 0 and output >= 0
    post: _.tokens >= 35000 and _.nanos >= 150000000
    post: _.tokens >= given + cached + output and _.nanos >= given * 2000 + cached * 200 + output * 10000
    post: not _.measured
    """
    return cut_off_usage(Usage(given, cached, output))


def prop_only_a_recorded_author_model_counts_boundary(row: int) -> bool:
    """
    pre: 0 <= row <= 5
    post: _ == (row <= 1)
    """
    for number, name in enumerate(("k3.1-pro", "kimi-code/k3.1-pro", None, "", "K3.1-PRO", "kimi-code/k3")):
        if number == row:
            entry = {"artifact_id": "A", "provenance": {**_HEADER, "resolved_model_id": name}}
            return cache_verdict(entry, "A", _WANTED) == "HIT"
    return False


def prop_an_answer_needs_the_author_on_record_boundary(effort: int, model: int, failed: bool) -> bool:
    """
    pre: 0 <= effort <= 2 and 0 <= model <= 2
    post: _ == ((effort == 0 or effort == 1 and failed) and (model == 0 or model == 1 and failed))
    """
    for number, name in enumerate(("high", None, "max")):
        for place, answered in enumerate(("k3.1-pro", None, "kimi-code/k3")):
            if number == effort and place == model:
                return answer_refusal(name, answered, failed) == ""
    return False
