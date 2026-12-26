"""Run the one Kimi pilot of World Model v2 and write its receipt (Gate 0 of ADR-0095, author of ADR-0102, login of ADR-0104).

The pilot writes 12 documents and one small hidden ledger inside 300,000 tokens, 1 dollar and 15 minutes.
It calls Kimi only with ``--live``. Without it the command checks the briefs, reports the coverage and stops.

Usage:
  python3 -m generators.v2.kimi_pilot --briefs FILE --hidden-context FILE --run-dir DIR [--live]

  --briefs FILE          JSON list of the 12 briefs.
  --hidden-context FILE  JSON object with "decision_ids" and "timeline". It holds Hidden Truth and stays local.
  --run-dir DIR          Folder of the caches, the run ledger and the receipt. It lies outside the repository.

A resumed pilot goes on counting its cost, but its receipt cannot pass, because a cached document measures
nothing. The receipt holds counts, gate results, the kind of any thinking found and the corrective notes, which
may name a number or an identifier that a refused answer invented. It holds no text of a document or of the hidden
ledger.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from generators.v2 import kimi_author as author
from generators.v2 import kimi_gate0 as gate0
from generators.v2 import kimi_guards as guards

RUN_ID = "GATE0-PILOT"


def hidden_problems(hidden: Any, artifact_ids: Sequence[str]) -> list[str]:
    """Check the file of the hidden context before any call is paid."""
    if not isinstance(hidden, Mapping) or set(hidden) != {"decision_ids", "timeline"}:
        return ["the file does not hold exactly decision_ids and timeline"]
    return author.hidden_context_problems(hidden["timeline"], hidden["decision_ids"], artifact_ids)


def run_pilot(docs: Sequence[Mapping[str, Any]], hidden: Mapping[str, Any], run_dir: Path, transport: author.Transport,
              version: str, **caller_options: Any) -> dict[str, Any]:
    """Write the documents and the hidden ledger, and return the receipt. A hidden context that is not usable costs nothing."""
    names = [str(doc.get("artifact_id")) for doc in docs]
    problems = hidden_problems(hidden, names)
    if problems:
        raise author.AuthoringError("The hidden context is not usable: " + "; ".join(problems))
    run_dir = Path(run_dir).resolve()
    store = author.CacheStore(run_dir / "observable")
    hidden_store = author.CacheStore(run_dir / "hidden", author.HIDDEN)
    clock = caller_options.pop("clock", None)
    ledger = author.RunLedger(run_dir / "run.json", guards.PILOT_RUN, **({"clock": clock} if clock else {}))
    try:
        caller = author.Caller(ledger, transport, **caller_options)
        run = author.KimiAuthor(store, caller, version=version).run(docs)
        report, status = author.ChunkReport(RUN_ID), run.status
        if status == author.COMPLETE:
            report = author.author_hidden_ledger(caller, hidden_store, version=version, context=hidden["timeline"],
                                                 decision_ids=hidden["decision_ids"], artifact_ids=names, run_id=RUN_ID)
            if report.problems:
                status = caller.stopped or author.INCOMPLETE
        receipt = gate0.evaluate(docs, run, report, ledger.spent, ledger.seconds())
        receipt.update(status=status, exit_code=author.EXIT_CODES[status], cli_version=version, author=guards.AUTHOR_ALIAS,
                       chunks=[{"key": chunk.key, "calls": chunk.calls, "content_attempts": chunk.content_attempts,
                                "transient_failures": chunk.transient_failures, "warned": chunk.warned, "stopped": chunk.stopped,
                                "tokens": chunk.spent.tokens, "nanos": chunk.spent.nanos, "seconds": round(chunk.seconds, 1),
                                "thinking_found": list(chunk.leak_kinds), "corrective_notes": list(chunk.corrective_notes)}
                               for chunk in [*run.chunks, report]],
                       documents_without_text=sorted(run.missing))
        partial = run_dir / "receipt.partial"
        partial.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(partial, run_dir / "receipt.json")
    finally:
        ledger.close()  # after the receipt, so no other process writes it at the same time
    return receipt


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the Kimi pilot of World Model v2.")
    parser.add_argument("--briefs", type=Path, required=True)
    parser.add_argument("--hidden-context", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--live", action="store_true", help="call Kimi and spend up to 1 dollar")
    args = parser.parse_args(argv)
    docs = json.loads(args.briefs.read_text(encoding="utf-8"))
    hidden = json.loads(args.hidden_context.read_text(encoding="utf-8"))
    problems = author.refused_briefs(docs)
    unusable = hidden_problems(hidden, [str(doc.get("artifact_id")) for doc in docs])
    coverage = gate0.coverage(docs)
    print(json.dumps({"briefs": len(docs), "problems": problems, "hidden_context": unusable, "coverage": coverage.result, "reasons": coverage.reasons}, indent=2))
    if problems or unusable or coverage.result != gate0.PASS:
        return author.EXIT_CODES[author.REFUSED]
    if not args.live:
        print("The briefs are ready. Nothing was called, because --live was not given.")
        return 0
    receipt = run_pilot(docs, hidden, args.run_dir, author.live_transport(allow_live=True), author.cli_version())
    print(json.dumps({"gates": {name: gate["result"] for name, gate in receipt["gates"].items()}, "pilot": receipt["pilot"],
                      "projection": receipt["projection"], "bulk_run_allowed": receipt["bulk_run_allowed"]}, indent=2))
    return receipt["exit_code"] or int(not receipt["bulk_run_allowed"])


if __name__ == "__main__":
    sys.exit(main())
