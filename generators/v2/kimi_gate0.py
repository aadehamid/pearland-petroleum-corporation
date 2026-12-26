"""The six pass gates of the Kimi pilot of World Model v2 (Gate 0 of ADR-0095, with the author of ADR-0102 and the caps of ADR-0104).

The pilot writes 12 documents and one small hidden ledger. No bulk run may start before all six gates pass.
This module reads the results of the pilot. It makes no call and reads no hidden text.

A gate is PASS, FAIL or NOT_ESTABLISHED. NOT_ESTABLISHED means that the pilot did not measure the fact.
Only six PASS results open the bulk run. A document from the cache, a document that was not written and a
hidden ledger that did not pass leave every gate but the first without a PASS.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from generators.ppc018_corpus_catalog import ECE_LOCATOR_KINDS, FORMAT_DEFAULT_LOCATOR
from generators.v2 import kimi_guards as guards
from generators.v2.kimi_author import COMPLETE, ChunkReport, RunReport, narrative_problems

PASS, FAIL, NOT_ESTABLISHED = "PASS", "FAIL", "NOT_ESTABLISHED"
GATES = ("coverage", "live_model", "effort", "reasoning", "validation", "extrapolation")
PILOT_ARTIFACTS = guards.PILOT_RUN.artifacts
BULK_ARTIFACTS = guards.FULL_RUN.artifacts
MAX_RETRIED_CHUNKS_PERCENT = 25
MAX_PILOT_ATTEMPTS = 2


@dataclass(frozen=True)
class Gate:
    name: str
    result: str
    reasons: tuple[str, ...]


def bulk_seconds(slowest_chunk: int, ledger: int, artifacts: int, workers: int) -> int:
    """Return the time of a run in which every chunk takes as long as the slowest one of the pilot.

    The hidden ledger runs by itself, once for each 12 documents.
    """
    if any(type(value) is not int for value in (slowest_chunk, ledger, artifacts, workers)) or min(slowest_chunk, ledger, artifacts) < 0 or workers < 1:
        raise ValueError("Times and counts are whole numbers and a run has at least one worker")
    chunks = -(-artifacts // guards.CHUNK_SIZE)
    return -(-chunks // workers) * slowest_chunk + guards.scaled_up(ledger, PILOT_ARTIFACTS, artifacts)


def evaluate(docs: Sequence[Mapping[str, Any]], run: RunReport, ledger: ChunkReport, spent: guards.Usage, seconds: float,
             *, workers: int = guards.MAX_WORKERS) -> dict[str, Any]:
    """Return the receipt of the pilot. ``spent`` and ``seconds`` are the totals of the run ledger."""
    gaps = _gaps(docs, run, ledger)
    projected = None if gaps else _projection(run, ledger, spent, workers)
    gates = [coverage(docs), _live_model(run, ledger, gaps), _effort(run, ledger, gaps), _reasoning(run, ledger, gaps),
             _validation(docs, run, ledger, gaps), _extrapolation(spent, seconds, projected, gaps)]
    return {
        "schema_version": "ppc.wm2-kimi-gate0/1",
        "gates": {gate.name: {"result": gate.result, "reasons": list(gate.reasons)} for gate in gates},
        "bulk_run_allowed": [gate.name for gate in gates] == list(GATES) and all(gate.result == PASS for gate in gates),
        "pilot": {"artifacts": len(docs), "calls": sum(chunk.calls for chunk in run.chunks) + ledger.calls, "tokens": spent.tokens,
                  "input_tokens": spent.input_tokens, "cached_tokens": spent.cached_tokens, "output_tokens": spent.output_tokens,
                  "nanos": spent.nanos, "seconds": round(seconds, 1) if math.isfinite(seconds) else None, "tokens_measured": spent.measured},
        "projection": projected,
        "resolved_model_ids": sorted({str(item.get("resolved_model_id")) for item in run.provenance.values()}),
        "subscription_window": NOT_ESTABLISHED,
    }


def _gate(name: str, failed: list[str], unknown: Sequence[str] = ()) -> Gate:
    return Gate(name, FAIL if failed else NOT_ESTABLISHED if unknown else PASS, tuple([*failed, *unknown]))


def _gaps(docs: Sequence[Mapping[str, Any]], run: RunReport, ledger: ChunkReport) -> list[str]:
    """Name what the pilot did not measure. Each of the 12 documents and the hidden ledger must come from a call of this run."""
    gaps = []
    if run.cache_hits:
        gaps.append(f"{len(run.cache_hits)} documents came from the cache, so no call was measured for them")
    if not docs or set(run.narratives) != {doc.get("artifact_id") for doc in docs} or set(run.provenance) != set(run.narratives):
        gaps.append("not every document was written")
    if not run.chunks or not all(chunk.calls and chunk.answers for chunk in run.chunks):
        gaps.append("a chunk of the run has no answer")
    if not ledger.answers or not ledger.content_attempts or ledger.problems or ledger.stopped:
        gaps.append("the hidden ledger was not written")
    return gaps


def _whole_seconds(seconds: Any) -> int | None:
    """Round a time up, or return None when it is no time."""
    if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
        return None
    return math.ceil(seconds)


def coverage(docs: Sequence[Mapping[str, Any]]) -> Gate:
    formats = [str(doc.get("file_format")) for doc in docs]
    failed = []
    if len(docs) != PILOT_ARTIFACTS:
        failed.append(f"the pilot has {len(docs)} documents and needs {PILOT_ARTIFACTS}")
    if sorted(formats) != sorted(FORMAT_DEFAULT_LOCATOR):
        failed.append("the pilot does not hold each native format once")
    if {doc.get("locator_kind") or FORMAT_DEFAULT_LOCATOR.get(name) for doc, name in zip(docs, formats)} != set(ECE_LOCATOR_KINDS):
        failed.append("the pilot does not cover each locator kind")
    if not any((doc.get("knowledge_state") or {}).get("stale_or_disputed_note") for doc in docs):
        failed.append("no document has a stale or disputed note")
    rules = [doc.get("validation_guards") or {} for doc in docs]
    if not any(rule.get("forbidden_future_tokens") for rule in rules) or not any(rule.get("forbidden_future_numbers") for rule in rules):
        failed.append("no document tests a future token and a future number")
    return _gate("coverage", failed)


def _live_model(run: RunReport, ledger: ChunkReport, gaps: Sequence[str]) -> Gate:
    failed, unknown = [], list(gaps)
    answered = [model for chunk in [*run.chunks, ledger] for _, model in chunk.answers]
    answered += [item.get("resolved_model_id") for item in run.provenance.values()]
    if any(item.get("requested_model_alias") != guards.AUTHOR_ALIAS for item in run.provenance.values()):
        failed.append("a document has another author")
    if any(item.get("fallback_used") is not False or item.get("fallback_reason") is not None for item in run.provenance.values()):
        failed.append("a fallback model was used")
    if any(name and not guards.is_author_model(name) for name in answered):
        failed.append("another model answered")
    if not answered or not all(answered):
        unknown.append("the CLI did not say which model answered")
    return _gate("live_model", failed, unknown)


def _effort(run: RunReport, ledger: ChunkReport, gaps: Sequence[str]) -> Gate:
    efforts = [effort for chunk in [*run.chunks, ledger] for effort, _ in chunk.answers]
    efforts += [item.get("effective_effort") for item in run.provenance.values()]
    wrong = sorted({str(effort) for effort in efforts if effort not in (None, guards.AUTHOR_EFFORT)})
    failed = [f"a call ran at the effort {', '.join(wrong)}"] if wrong else []
    unknown = ["the CLI did not report the effort of each call"] if not efforts or None in efforts else []
    return _gate("effort", failed, [*gaps, *unknown])


def _reasoning(run: RunReport, ledger: ChunkReport, gaps: Sequence[str]) -> Gate:
    leaks = run.reasoning_leaks + ledger.reasoning_leaks
    outside = run.answers_out_of_form + ledger.answers_out_of_form
    unknown = [f"{outside} answers held more than the form they were asked for, which may be thinking"] if outside else []
    return _gate("reasoning", [f"{leaks} answers held thinking text"] if leaks else [], [*gaps, *unknown])


def _validation(docs: Sequence[Mapping[str, Any]], run: RunReport, ledger: ChunkReport, gaps: Sequence[str]) -> Gate:
    failed = []
    passed = sum(1 for doc in docs if doc.get("artifact_id") in run.narratives
                 and not narrative_problems(doc, run.narratives[doc["artifact_id"]]))
    if not docs or passed != len(docs) or run.status != COMPLETE:
        failed.append(f"{passed} of {len(docs)} documents passed every check")
    retried = sum(1 for chunk in run.chunks if chunk.content_attempts > 1)
    if retried * 100 > MAX_RETRIED_CHUNKS_PERCENT * len(run.chunks):
        failed.append(f"{retried} of {len(run.chunks)} chunks needed another attempt")
    if any(chunk.content_attempts > MAX_PILOT_ATTEMPTS for chunk in run.chunks):
        failed.append("a chunk needed more than one further attempt")
    if ledger.problems or ledger.stopped or not ledger.content_attempts:
        failed.append("the hidden ledger did not pass its checks")
    return _gate("validation", failed, gaps)


def _projection(run: RunReport, ledger: ChunkReport, spent: guards.Usage, workers: int) -> dict[str, Any] | None:
    """Scale the pilot to the bulk run. An unmeasured time, an empty bill or too many workers give no projection."""
    times = [_whole_seconds(chunk.seconds) for chunk in [*run.chunks, ledger]]
    if None in times or spent.tokens <= 0 or not guards.workers_allowed(workers, False) or len(run.narratives) != PILOT_ARTIFACTS:
        return None
    return {"artifacts": BULK_ARTIFACTS, "tokens": guards.scaled_up(spent.tokens, PILOT_ARTIFACTS, BULK_ARTIFACTS),
            "nanos": guards.scaled_up(spent.nanos, PILOT_ARTIFACTS, BULK_ARTIFACTS),
            "seconds": bulk_seconds(max(times[:-1]), times[-1], BULK_ARTIFACTS, workers), "workers": workers}


def _extrapolation(spent: guards.Usage, seconds: float, projected: Mapping[str, Any] | None, gaps: Sequence[str]) -> Gate:
    failed, unknown, taken = [], list(gaps), _whole_seconds(seconds)
    if taken is None:
        unknown.append("the time of the pilot is not known")
    if not guards.bulk_fits(spent.tokens, spent.nanos, taken or 0, guards.PILOT_RUN):
        failed.append("the pilot went over its own cap")
    if projected is None:
        unknown.append("the pilot gives no figures for the bulk run")
    elif not guards.bulk_fits(projected["tokens"], projected["nanos"], projected["seconds"], guards.FULL_RUN):
        failed.append("the bulk run would go over its cap")
    if not spent.measured:
        unknown.append("the tokens of a call were estimated and not measured")
    return _gate("extrapolation", failed, unknown)
