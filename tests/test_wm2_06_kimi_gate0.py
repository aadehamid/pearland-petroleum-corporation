"""Tests of the pass gates of the Kimi pilot (WM2-06). They use made-up results and make no call."""
from __future__ import annotations

import copy
import dataclasses
import json
import unittest

from generators.ppc018_corpus_catalog import FORMAT_DEFAULT_LOCATOR
from generators.v2 import kimi_author as ka
from generators.v2 import kimi_gate0 as gate0
from generators.v2 import kimi_guards as g
from tests.test_wm2_06_kimi_author import VERSION, brief, narrative

FORMATS = sorted(FORMAT_DEFAULT_LOCATOR)


def pilot_docs() -> list[dict]:
    docs = [brief(f"ART-{number:02d}", file_format=name) for number, name in enumerate(FORMATS)]
    docs[FORMATS.index("plotly_html")]["locator_kind"] = "uri"
    docs[0]["knowledge_state"]["stale_or_disputed_note"] = "The first level reading is disputed."
    return docs


TURNS = [{"speaker_role": "Lab Analyst", "speaker_name": "A", "offset_min": 0, "text": "The lot stays on hold."},
         {"speaker_role": "Shift Supervisor", "speaker_name": "B", "offset_min": 0, "text": "Agreed."}]


def pilot(docs: list[dict], *, resolved: str | None = "k3.1-pro", seconds: float = 60.0) -> dict:
    """Return the arguments of ``evaluate`` for a pilot that passes: 42,000 tokens and $0.324."""
    chunks = [ka.ChunkReport(f"B1 #{n}", g.Usage(3_000, 0, 7_000), calls=1, content_attempts=1, seconds=seconds) for n in range(4)]
    header = ka.provenance_header(VERSION, ka.PROMPT_TEMPLATE_VERSION, "0" * 64, resolved)
    spent = g.Usage(12_000, 0, 30_000)
    run = ka.RunReport(ka.COMPLETE, {doc["artifact_id"]: narrative(dialogue_or_thread=TURNS) for doc in docs},
                       {doc["artifact_id"]: dict(header) for doc in docs}, {}, chunks, {}, 0, spent, 100.0)
    ledger = ka.ChunkReport("PILOT-1", g.Usage(0, 0, 2_000), calls=1, content_attempts=1, seconds=30.0)
    return {"docs": docs, "run": run, "ledger": ledger, "efforts": ["high"] * 5, "spent": spent, "seconds": 130.0}


class Gate0Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.given = pilot(pilot_docs())

    def results(self) -> dict[str, str]:
        receipt = gate0.evaluate(**self.given)
        self.assertEqual(receipt["bulk_run_allowed"], all(item["result"] == "PASS" for item in receipt["gates"].values()))
        return {name: item["result"] for name, item in receipt["gates"].items() if item["result"] != "PASS"}

    def change(self, **changes) -> None:
        self.given["run"] = dataclasses.replace(self.given["run"], **changes)

    def test_a_sound_pilot_opens_the_bulk_run(self) -> None:
        receipt = gate0.evaluate(**self.given)
        self.assertEqual(self.results(), {})
        self.assertEqual((tuple(receipt["gates"]), receipt["bulk_run_allowed"]), (gate0.GATES, True))
        # 42,000 tokens and $0.324 for 12 documents, 63 rounds of 60 s, and 62.5 ledgers of 30 s.
        self.assertEqual(receipt["projection"], {"artifacts": 750, "tokens": 2_625_000, "nanos": 20_250_000_000,
                                                 "seconds": 63 * 60 + 1_875, "workers": 4})
        self.assertEqual((receipt["pilot"]["calls"], receipt["resolved_model_ids"], receipt["subscription_window"]),
                         (5, ["k3.1-pro"], "NOT_ESTABLISHED"))
        json.dumps(receipt)

    def test_coverage_needs_every_format_locator_note_and_future_test(self) -> None:
        sound = self.given["docs"]
        def without(change) -> list[dict]:
            docs = copy.deepcopy(sound)
            change(docs)
            return docs
        for docs in (sound[:11], [], without(lambda d: d[0].update(file_format="pdf")), without(lambda d: d[0].update(file_format="odt")),
                     without(lambda d: [doc.pop("locator_kind", None) for doc in d]),
                     without(lambda d: d[0]["knowledge_state"].update(stale_or_disputed_note=None)),
                     without(lambda d: [doc["validation_guards"].update(forbidden_future_tokens=[]) for doc in d]),
                     without(lambda d: [doc["validation_guards"].update(forbidden_future_numbers=[]) for doc in d])):
            self.given["docs"] = docs
            self.assertEqual(self.results()["coverage"], "FAIL")

    def test_the_live_model_gate(self) -> None:
        header = self.given["run"].provenance["ART-00"]
        for changes in ({"requested_model_alias": "kimi-code/kimi-for-coding"}, {"fallback_used": True}, {"fallback_used": None}):
            self.change(provenance={**self.given["run"].provenance, "ART-00": {**header, **changes}})
            self.assertEqual(self.results(), {"live_model": "FAIL"})
        self.given = pilot(pilot_docs(), resolved=None)
        self.assertEqual(self.results(), {"live_model": "NOT_ESTABLISHED"})

    def test_a_cached_document_measures_nothing(self) -> None:
        self.change(cache_hits={"ART-00": g.HIT})
        self.assertEqual(self.results(), {"live_model": "NOT_ESTABLISHED", "extrapolation": "NOT_ESTABLISHED"})

    def test_the_effort_gate(self) -> None:
        for efforts, result in ((["high"] * 4 + ["max"], "FAIL"), (["high"] * 4 + [None], "NOT_ESTABLISHED"),
                                (["high"] * 4, "NOT_ESTABLISHED"), ([], "NOT_ESTABLISHED"), (["max", None], "FAIL")):
            self.given["efforts"] = efforts
            self.assertEqual(self.results(), {"effort": result}, efforts)

    def test_the_reasoning_gate(self) -> None:
        self.change(reasoning_leaks=1)
        self.assertEqual(self.results(), {"reasoning": "FAIL"})

    def test_the_validation_gate(self) -> None:
        run = self.given["run"]
        wrong = {**run.narratives, "ART-03": narrative(dialogue_or_thread=TURNS, bullet_points=["The sulfur is 8.5 ppm.", "Hold."])}
        self.change(narratives=wrong)
        self.assertEqual(self.results(), {"validation": "FAIL"})
        self.change(narratives={name: text for name, text in run.narratives.items() if name != "ART-03"})
        self.assertEqual(self.results(), {"reasoning": "NOT_ESTABLISHED", "validation": "FAIL", "extrapolation": "NOT_ESTABLISHED"})
        self.given["run"] = dataclasses.replace(run, status=ka.CAP_REACHED)
        self.assertEqual(self.results(), {"validation": "FAIL"})

    def test_one_chunk_of_four_may_need_one_further_attempt(self) -> None:
        self.given["efforts"] = ["high"] * 8
        for attempts, passes in (((2, 1, 1, 1), True), ((2, 2, 1, 1), False), ((3, 1, 1, 1), False)):
            chunks = [dataclasses.replace(chunk, content_attempts=n) for chunk, n in zip(self.given["run"].chunks, attempts)]
            self.change(chunks=chunks)
            self.assertEqual(self.results(), {} if passes else {"validation": "FAIL"}, attempts)

    def test_the_hidden_ledger_must_pass(self) -> None:
        sound = self.given["ledger"]
        for changes in ({"problems": {"PILOT-1": ["x"]}}, {"stopped": "cap"}, {"content_attempts": 0}):
            self.given["ledger"] = dataclasses.replace(sound, **changes)
            self.assertEqual(self.results(), {"validation": "FAIL"}, changes)
        self.given["ledger"] = ka.ChunkReport("PILOT-1")
        self.assertEqual(self.results(), {"validation": "FAIL", "extrapolation": "NOT_ESTABLISHED"})

    def test_the_bulk_run_must_fit_all_three_caps(self) -> None:
        # 750 documents cost 62.5 times the pilot, so $0.352 is the most the pilot may cost.
        for spent, passes in ((g.Usage(0, 0, 35_200), True), (g.Usage(0, 0, 35_201), False),
                              (g.Usage(0, 136_000, 0), True), (g.Usage(0, 136_001, 0), False)):
            self.given["spent"] = spent
            self.assertEqual(self.results(), {} if passes else {"extrapolation": "FAIL"}, spent)
        self.given = pilot(pilot_docs(), seconds=198.0)
        self.assertEqual(self.results(), {}, "63 rounds of 198 s and the ledgers take 14,349 s")
        self.given = pilot(pilot_docs(), seconds=198.1)
        self.assertEqual(self.results(), {"extrapolation": "FAIL"})

    def test_estimated_tokens_do_not_open_the_bulk_run(self) -> None:
        self.given["spent"] = g.Usage(12_000, 0, 30_000, False)
        self.assertEqual(self.results(), {"extrapolation": "NOT_ESTABLISHED"})

    def test_the_pilot_keeps_its_own_cap(self) -> None:
        self.given["seconds"] = 900.0
        self.assertEqual(self.results(), {})
        self.given["seconds"] = 900.1
        self.assertEqual(self.results(), {"extrapolation": "FAIL"})

    def test_totals_are_rounded_up_and_checked(self) -> None:
        self.assertEqual([gate0.scaled_up(n, 12, 750) for n in (0, 1, 2, 12)], [0, 63, 125, 750])
        for wrong in ((-1, 12, 750), (1, 0, 750), (1.0, 12, 750), (True, 12, 750)):
            with self.assertRaises(ValueError):
                gate0.scaled_up(*wrong)
        for wrong in ((-1, 0, 750, 4), (1, 0, 750, 0), (1.5, 0, 750, 4)):
            with self.assertRaises(ValueError):
                gate0.bulk_seconds(*wrong)


if __name__ == "__main__":
    unittest.main()
