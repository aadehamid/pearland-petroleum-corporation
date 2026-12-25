"""The six pass gates of the Kimi pilot of World Model v2 (Gate 0 of ADR-0095, with the author of ADR-0102).

The pilot writes 12 documents and one small hidden ledger. No bulk run may start before all six gates pass.
This module reads the results of the pilot. It makes no call and reads no hidden text.

A gate is PASS, FAIL or NOT_ESTABLISHED. NOT_ESTABLISHED means that the pilot did not measure the fact.
Only six PASS results open the bulk run.
"""
from __future__ import annotations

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


def scaled_up(measured: int, pilot: int, bulk: int) -> int:
    """Scale a measured total to the bulk run and round up."""
    if any(type(value) is not int for value in (measured, pilot, bulk)) or measured < 0 or pilot < 1 or bulk < 0:
        raise ValueError("Totals are whole numbers and the pilot holds at least one document")
    return -(-measured * bulk // pilot)


def bulk_fits(tokens: int, nanos: int, seconds: int, caps: guards.Caps) -> bool:
    """Tell whether the extrapolated totals stay inside all three caps."""
    return 0 <= tokens <= caps.tokens and 0 <= nanos <= caps.nanos and 0 <= seconds <= caps.seconds


def bulk_seconds(slowest_chunk: int, ledger: int, artifacts: int, workers: int) -> int:
    """Return the time of a run in which every chunk takes as long as the slowest one of the pilot.

    The hidden ledger runs by itself, once for each 12 documents.
    """
    if any(type(value) is not int for value in (slowest_chunk, ledger, artifacts, workers)) or min(slowest_chunk, ledger, artifacts) < 0 or workers < 1:
        raise ValueError("Times and counts are whole numbers and a run has at least one worker")
    chunks = -(-artifacts // guards.CHUNK_SIZE)
    return -(-chunks // workers) * slowest_chunk + scaled_up(ledger, PILOT_ARTIFACTS, artifacts)


def evaluate(docs: Sequence[Mapping[str, Any]], run: RunReport, ledger: ChunkReport, efforts: Sequence[str | None],
             spent: guards.Usage, seconds: float, *, workers: int = guards.MAX_WORKERS) -> dict[str, Any]:
    """Return the receipt of the pilot. ``spent`` and ``seconds`` are the totals of the run ledger."""
    gates = [_coverage(docs), _live_model(run), _effort(efforts, run, ledger), _reasoning(docs, run), _validation(docs, run, ledger)]
    projected = _projection(run, ledger, spent, workers)
    gates.append(_extrapolation(run, spent, seconds, projected))
    return {
        "schema_version": "ppc.wm2-kimi-gate0/1",
        "gates": {gate.name: {"result": gate.result, "reasons": list(gate.reasons)} for gate in gates},
        "bulk_run_allowed": [gate.name for gate in gates] == list(GATES) and all(gate.result == PASS for gate in gates),
        "pilot": {"artifacts": len(docs), "calls": sum(chunk.calls for chunk in run.chunks) + ledger.calls, "tokens": spent.tokens,
                  "input_tokens": spent.input_tokens, "cached_tokens": spent.cached_tokens, "output_tokens": spent.output_tokens,
                  "nanos": spent.nanos, "seconds": round(seconds, 1), "tokens_measured": spent.measured},
        "projection": projected,
        "resolved_model_ids": sorted({str(item.get("resolved_model_id")) for item in run.provenance.values()}),
        "subscription_window": NOT_ESTABLISHED,
    }


def _gate(name: str, failed: list[str], unknown: Sequence[str] = ()) -> Gate:
    return Gate(name, FAIL if failed else NOT_ESTABLISHED if unknown else PASS, tuple([*failed, *unknown]))


def _coverage(docs: Sequence[Mapping[str, Any]]) -> Gate:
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


def _live_model(run: RunReport) -> Gate:
    failed, unknown = [], []
    if run.cache_hits:
        unknown.append(f"{len(run.cache_hits)} documents came from the cache, so no call was measured for them")
    if not run.chunks or not any(chunk.calls for chunk in run.chunks):
        failed.append("no call was made")
    aliases = {item.get("requested_model_alias") for item in run.provenance.values()}
    if aliases != {guards.AUTHOR_ALIAS}:
        failed.append("a document has another author, or no document was written")
    if any(item.get("fallback_used") is not False for item in run.provenance.values()):
        failed.append("a fallback model was used")
    if any(not item.get("resolved_model_id") for item in run.provenance.values()):
        unknown.append("the CLI did not say which model answered")
    return _gate("live_model", failed, unknown)


def _effort(efforts: Sequence[str | None], run: RunReport, ledger: ChunkReport) -> Gate:
    wrong = sorted({str(effort) for effort in efforts if effort not in (None, guards.AUTHOR_EFFORT)})
    failed = [f"a call ran at the effort {', '.join(wrong)}"] if wrong else []
    needed = sum(chunk.content_attempts for chunk in [*run.chunks, ledger])
    unknown = ["the CLI did not report the effort of each call"] if None in efforts or len(efforts) < max(1, needed) else []
    return _gate("effort", failed, unknown)


def _reasoning(docs: Sequence[Mapping[str, Any]], run: RunReport) -> Gate:
    failed = [f"{run.reasoning_leaks} answers held thinking text"] if run.reasoning_leaks else []
    unknown = [] if docs and len(run.narratives) == len(docs) else ["not every document was written"]
    return _gate("reasoning", failed, unknown)


def _validation(docs: Sequence[Mapping[str, Any]], run: RunReport, ledger: ChunkReport) -> Gate:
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
    return _gate("validation", failed)


def _projection(run: RunReport, ledger: ChunkReport, spent: guards.Usage, workers: int) -> dict[str, Any] | None:
    if run.cache_hits or not run.chunks or len(run.narratives) != PILOT_ARTIFACTS or not ledger.calls:
        return None
    slowest = max(-int(-chunk.seconds // 1) for chunk in run.chunks)
    return {"artifacts": BULK_ARTIFACTS, "tokens": scaled_up(spent.tokens, PILOT_ARTIFACTS, BULK_ARTIFACTS),
            "nanos": scaled_up(spent.nanos, PILOT_ARTIFACTS, BULK_ARTIFACTS),
            "seconds": bulk_seconds(slowest, -int(-ledger.seconds // 1), BULK_ARTIFACTS, workers), "workers": workers}


def _extrapolation(run: RunReport, spent: guards.Usage, seconds: float, projected: Mapping[str, Any] | None) -> Gate:
    failed, unknown = [], []
    pilot = guards.PILOT_RUN
    if not bulk_fits(spent.tokens, spent.nanos, -int(-seconds // 1), pilot):
        failed.append("the pilot went over its own cap")
    if projected is None:
        unknown.append("the pilot did not measure 12 written documents and the hidden ledger")
    elif not bulk_fits(projected["tokens"], projected["nanos"], projected["seconds"], guards.FULL_RUN):
        failed.append("the bulk run would go over its cap")
    if not spent.measured:
        unknown.append("the tokens of a call were estimated and not measured")
    return _gate("extrapolation", failed, unknown)
