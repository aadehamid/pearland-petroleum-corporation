"""Tests of the pass gates of the Kimi pilot (WM2-06). They use made-up results and make no call."""
from __future__ import annotations

import contextlib
import copy
import dataclasses
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from generators.ppc018_corpus_catalog import FORMAT_DEFAULT_LOCATOR
from generators.v2 import kimi_author as ka
from generators.v2 import kimi_gate0 as gate0
from generators.v2 import kimi_guards as g
from generators.v2 import kimi_pilot as pilot_module
from tests.test_wm2_06_kimi_author import VERSION, brief, ids_in, narrative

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
    chunks = [ka.ChunkReport(f"B1 #{n}", g.Usage(3_000, 0, 7_000), calls=1, content_attempts=1, seconds=seconds, answers=[("high", resolved)])
              for n in range(4)]
    header = ka.provenance_header(VERSION, ka.PROMPT_TEMPLATE_VERSION, "0" * 64, resolved)
    spent = g.Usage(12_000, 0, 30_000)
    run = ka.RunReport(ka.COMPLETE, {doc["artifact_id"]: narrative(dialogue_or_thread=TURNS) for doc in docs},
                       {doc["artifact_id"]: dict(header) for doc in docs}, {}, chunks, {}, spent, 100.0)
    ledger = ka.ChunkReport("PILOT-1", g.Usage(0, 0, 2_000), calls=1, content_attempts=1, seconds=30.0, answers=[("high", resolved)])
    return {"docs": docs, "run": run, "ledger": ledger, "spent": spent, "seconds": 130.0}


class Gate0Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.given = pilot(pilot_docs())

    def results(self) -> dict[str, str]:
        receipt = gate0.evaluate(**self.given)
        self.assertEqual(receipt["bulk_run_allowed"], all(item["result"] == "PASS" for item in receipt["gates"].values()))
        return {name: item["result"] for name, item in receipt["gates"].items() if item["result"] != "PASS"}

    def change(self, **changes) -> None:
        self.given["run"] = dataclasses.replace(self.given["run"], **changes)

    def answer(self, chunk: int, *answers) -> None:
        """Give one chunk of the run, or the hidden ledger for chunk 4, other recorded efforts and models."""
        if chunk == 4:
            self.given["ledger"] = dataclasses.replace(self.given["ledger"], answers=list(answers))
        else:
            chunks = list(self.given["run"].chunks)
            chunks[chunk] = dataclasses.replace(chunks[chunk], answers=list(answers))
            self.change(chunks=chunks)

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
        for changes in ({"requested_model_alias": "kimi-code/kimi-for-coding"}, {"fallback_used": True}, {"fallback_used": None},
                        {"fallback_reason": "throttled"}, {"resolved_model_id": "k3"}):
            self.change(provenance={**self.given["run"].provenance, "ART-00": {**header, **changes}})
            self.assertEqual(self.results(), {"live_model": "FAIL"})
        self.given = pilot(pilot_docs(), resolved=None)
        self.assertEqual(self.results(), {"live_model": "NOT_ESTABLISHED"})
        for chunk in (0, 4):
            for model, result in (("k3", "FAIL"), (None, "NOT_ESTABLISHED")):
                self.given = pilot(pilot_docs())
                self.answer(chunk, ("high", model), ("high", "k3.1-pro"))
                self.assertEqual(self.results(), {"live_model": result}, (chunk, model))

    def test_a_cached_document_measures_nothing(self) -> None:
        self.change(cache_hits={"ART-00": g.HIT})
        self.assertEqual(self.results(), dict.fromkeys(gate0.GATES[1:], "NOT_ESTABLISHED"))
        self.change(cache_hits={doc["artifact_id"]: g.HIT for doc in self.given["docs"]}, chunks=[])
        self.assertEqual(self.results(), dict.fromkeys(gate0.GATES[1:], "NOT_ESTABLISHED"))

    def test_a_part_of_the_pilot_passes_no_gate_but_the_first(self) -> None:
        run = self.given["run"]
        part = {name: run.narratives[name] for name in ("ART-00", "ART-01", "ART-02")}
        self.change(status=ka.CAP_REACHED, narratives=part, provenance={name: run.provenance[name] for name in part}, chunks=run.chunks[:1])
        self.given["ledger"] = ka.ChunkReport("PILOT-1")
        self.assertEqual(self.results(), {**dict.fromkeys(gate0.GATES[1:], "NOT_ESTABLISHED"), "validation": "FAIL"})

    def test_the_effort_gate(self) -> None:
        for chunk in (0, 4):
            for efforts, result in ((["max", "high"], "FAIL"), ([None, "high"], "NOT_ESTABLISHED"), (["max", None], "FAIL")):
                self.given = pilot(pilot_docs())
                self.answer(chunk, *((effort, "k3.1-pro") for effort in efforts))
                self.assertEqual(self.results(), {"effort": result}, efforts)

    def test_the_reasoning_gate(self) -> None:
        chunks = [dataclasses.replace(chunk, reasoning_leaks=1) for chunk in self.given["run"].chunks]
        self.change(chunks=chunks)
        self.assertEqual(self.results(), {"reasoning": "FAIL"})
        self.given = pilot(pilot_docs())
        self.given["ledger"] = dataclasses.replace(self.given["ledger"], reasoning_leaks=1)
        self.assertEqual(self.results(), {"reasoning": "FAIL"})
        self.given = pilot(pilot_docs())
        chunks = list(self.given["run"].chunks)
        self.change(chunks=[dataclasses.replace(chunks[0], answers_out_of_form=1), *chunks[1:]])
        self.assertEqual(self.results(), {"reasoning": "NOT_ESTABLISHED"})
        self.given = pilot(pilot_docs())
        self.given["ledger"] = dataclasses.replace(self.given["ledger"], answers_out_of_form=1)
        self.assertEqual(self.results(), {"reasoning": "NOT_ESTABLISHED"})

    def test_the_validation_gate(self) -> None:
        run = self.given["run"]
        wrong = {**run.narratives, "ART-03": narrative(dialogue_or_thread=TURNS, bullet_points=["The sulfur is 8.5 ppm.", "Hold."])}
        self.change(narratives=wrong)
        self.assertEqual(self.results(), {"validation": "FAIL"})
        self.change(narratives={name: text for name, text in run.narratives.items() if name != "ART-03"})
        self.assertEqual(self.results(), {**dict.fromkeys(gate0.GATES[1:], "NOT_ESTABLISHED"), "validation": "FAIL"})
        self.given["run"] = dataclasses.replace(run, status=ka.CAP_REACHED)
        self.assertEqual(self.results(), {"validation": "FAIL"})

    def test_one_chunk_of_four_may_need_one_further_attempt(self) -> None:
        for attempts, passes in (((2, 1, 1, 1), True), ((2, 2, 1, 1), False), ((3, 1, 1, 1), False)):
            chunks = [dataclasses.replace(chunk, content_attempts=n) for chunk, n in zip(self.given["run"].chunks, attempts)]
            self.change(chunks=chunks)
            self.assertEqual(self.results(), {} if passes else {"validation": "FAIL"}, attempts)

    def test_the_hidden_ledger_must_pass(self) -> None:
        sound = self.given["ledger"]
        for changes in ({"problems": {"PILOT-1": ["x"]}}, {"stopped": "cap"}, {"content_attempts": 0}):
            self.given["ledger"] = dataclasses.replace(sound, **changes)
            self.assertEqual(self.results(), {**dict.fromkeys(gate0.GATES[1:], "NOT_ESTABLISHED"), "validation": "FAIL"}, changes)

    def test_the_bulk_run_must_fit_all_three_caps(self) -> None:
        # 750 documents cost 62.5 times the pilot, so $0.736 is the most the pilot may cost.
        for spent, passes in ((g.Usage(0, 0, 73_600), True), (g.Usage(0, 0, 73_601), False),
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

    def test_figures_that_were_not_measured_give_no_projection(self) -> None:
        self.given["spent"] = g.Usage()
        self.assertEqual(self.results(), {"extrapolation": "NOT_ESTABLISHED"}, "a run that cost nothing")
        for seconds in (float("nan"), float("inf"), -1.0):
            self.given = pilot(pilot_docs())
            self.given["seconds"] = seconds
            self.assertEqual(self.results(), {"extrapolation": "NOT_ESTABLISHED"}, seconds)
            self.given = pilot(pilot_docs(), seconds=seconds)
            self.assertEqual(self.results(), {"extrapolation": "NOT_ESTABLISHED"}, seconds)
        self.given = {**pilot(pilot_docs()), "workers": 100}
        self.assertEqual(self.results(), {"extrapolation": "NOT_ESTABLISHED"})

    def test_the_pilot_keeps_its_own_cap(self) -> None:
        self.given["seconds"] = 900.0
        self.assertEqual(self.results(), {})
        self.given["seconds"] = 900.1
        self.assertEqual(self.results(), {"extrapolation": "FAIL"})

    def test_totals_are_rounded_up_and_checked(self) -> None:
        self.assertEqual([g.scaled_up(n, 12, 750) for n in (0, 1, 2, 12)], [0, 63, 125, 750])
        for wrong in ((-1, 12, 750), (1, 0, 750), (1.0, 12, 750), (True, 12, 750)):
            with self.assertRaises(ValueError):
                g.scaled_up(*wrong)
        for wrong in ((-1, 0, 750, 4), (1, 0, 750, 0), (1.5, 0, 750, 4)):
            with self.assertRaises(ValueError):
                gate0.bulk_seconds(*wrong)


class PilotTests(unittest.TestCase):
    """The whole pilot with a stand-in for the CLI."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.hidden = {"decision_ids": ["DEC-0001"], "timeline": {"outcome": "the private outcome"}}

    @staticmethod
    def answer(prompt: str, timeout: int) -> ka.CallResult:
        if "DOCUMENTS:" in prompt:
            text = {name: narrative(dialogue_or_thread=TURNS) for name in ids_in(prompt)}
        else:
            text = {"decisions_hidden": [{"decision_id": "DEC-0001", "canonical_rationale": "the private outcome", "actual_outcome_summary": "o"}],
                    "contradictions_hidden": [{"contradiction_id": "C1", "classification": "c", "summary": "s", "artifact_ids": ["ART-01"],
                                               "true_resolution": "t"}],
                    "golden_evaluation_questions": [{"question_id": "Q1", "as_of_utc": "t", "question": "q", "expected_answer_summary": "a",
                                                     "expected_evidence_artifacts": ["ART-01"]}]}
        return ka.CallResult(json.dumps(text), usage=g.Usage(2_000, 0, 5_000), resolved_model_id="k3.1-pro", effort="high")

    def run_it(self, transport, docs=None) -> dict:
        return pilot_module.run_pilot(docs or pilot_docs(), self.hidden, self.root / "run", transport, VERSION, sleep=lambda seconds: None,
                                      jitter=lambda: 0.0, clock=lambda: 0.0)

    def test_a_sound_pilot_passes_and_its_receipt_holds_no_text(self) -> None:
        receipt = self.run_it(self.answer)
        self.assertEqual((receipt["bulk_run_allowed"], receipt["exit_code"], receipt["pilot"]["calls"]), (True, 0, 5))
        saved = (self.root / "run/receipt.json").read_text()
        self.assertEqual(json.loads(saved), json.loads(json.dumps(receipt)))
        for text in ("private outcome", "stays on hold", "LOT-44"):
            self.assertNotIn(text, saved)
        self.assertIn("private outcome", next((self.root / "run/hidden").rglob("*.json")).read_text())
        self.assertFalse([path for path in (self.root / "run/observable").rglob("*.json") if "private outcome" in path.read_text()])

    def test_a_call_that_was_tried_again_does_not_close_the_gates(self) -> None:
        calls = []
        def busy_once(prompt: str, timeout: int) -> ka.CallResult:
            calls.append(prompt)
            return ka.CallResult(failure=g.RATE_LIMITED, message="429", effort="high") if len(calls) == 1 else self.answer(prompt, timeout)
        receipt = self.run_it(busy_once)
        self.assertEqual({name: gate["result"] for name, gate in receipt["gates"].items() if gate["result"] != "PASS"}, {})
        self.assertEqual((receipt["bulk_run_allowed"], len(calls)), (True, 6))

    def test_the_receipt_tells_the_kind_of_thinking_of_a_document_and_of_the_ledger(self) -> None:
        aloud = "I should not name the retest."
        for kind, mark, old in (("a document", "DOCUMENTS:", '"summary": "'), ("the ledger", "", '"question": "')):
            calls = []
            def leaky_once(prompt: str, timeout: int) -> ka.CallResult:
                answer = self.answer(prompt, timeout)
                if ("DOCUMENTS:" in prompt) != bool(mark) or calls:
                    return answer
                calls.append(prompt)
                return dataclasses.replace(answer, text=answer.text.replace(old, f"{old}{aloud} ", 1), reasoning=aloud)
            self.root = self.root / kind.replace(" ", "-")
            receipt = self.run_it(leaky_once)
            self.assertEqual([found for chunk in receipt["chunks"] for found in chunk["thinking_found"]],
                             ["a copied line of 29 characters, with a word of planning, without a quotation mark"], kind)
            self.assertEqual((receipt["gates"]["reasoning"]["result"], receipt["bulk_run_allowed"]), ("FAIL", False), kind)

    def test_the_receipt_tells_why_an_answer_was_asked_for_again(self) -> None:
        calls = []
        def invented_once(prompt: str, timeout: int) -> ka.CallResult:
            calls.append(prompt)
            answer = self.answer(prompt, timeout)
            return dataclasses.replace(answer, text=answer.text.replace('"summary": "', '"summary": "Reading 987. ', 1)) if len(calls) == 1 else answer
        receipt = self.run_it(invented_once)
        notes = [note for chunk in receipt["chunks"] for note in chunk["corrective_notes"]]
        self.assertEqual((len(notes), "the number 987 is not in the brief" in "".join(notes)), (1, True), "the receipt does not tell the reason")

    def test_text_before_the_object_leaves_the_reasoning_gate_open(self) -> None:
        def aloud(prompt: str, timeout: int) -> ka.CallResult:
            answer = self.answer(prompt, timeout)
            first = "DOCUMENTS:" in prompt and "CORRECT THIS" not in prompt and "ART-00" in prompt
            return dataclasses.replace(answer, text=f"I must check the cutoff first.\n{answer.text}") if first else answer
        receipt = self.run_it(aloud)
        self.assertEqual((receipt["status"], receipt["gates"]["reasoning"]["result"], receipt["bulk_run_allowed"]), ("COMPLETE", "NOT_ESTABLISHED", False))

    def test_the_receipt_is_written_whole_while_the_run_is_held(self) -> None:
        replace, seen = os.replace, []
        def watched(source, target) -> None:
            if Path(target).name == "receipt.json":
                with self.assertRaisesRegex(ka.AuthoringError, "Another process"):
                    ka.RunLedger(self.root / "run/run.json", g.PILOT_RUN)
                seen.append(json.loads(Path(source).read_text())["status"])
            replace(source, target)
        with mock.patch.object(os, "replace", watched):
            self.run_it(self.answer)
        self.assertEqual(seen, ["COMPLETE"])

    def test_a_resumed_pilot_cannot_pass(self) -> None:
        self.run_it(self.answer)
        receipt = self.run_it(self.answer)
        self.assertFalse(receipt["bulk_run_allowed"])
        self.assertEqual({name: gate["result"] for name, gate in receipt["gates"].items()},
                         {"coverage": "PASS", **dict.fromkeys(gate0.GATES[1:], "NOT_ESTABLISHED")})

    def test_a_ledger_that_stops_gives_the_receipt_its_status(self) -> None:
        for number, (last, status, code) in enumerate((
                (ka.CallResult(failure=g.WINDOW_EXHAUSTED, message="quota"), "RESUME_LATER", 75), (ka.CallResult(failure=g.FATAL, message="401"), "REFUSED", 5),
                (ka.CallResult("{}", usage=g.Usage(1, 0, 1), effort="high", resolved_model_id="k3.1-pro"), "INCOMPLETE", 4))):
            self.root = self.root / str(number)
            receipt = self.run_it(lambda prompt, timeout: self.answer(prompt, timeout) if "DOCUMENTS:" in prompt else last)
            self.assertEqual((receipt["status"], receipt["exit_code"], receipt["bulk_run_allowed"]), (status, code, False))
            self.assertEqual(receipt["gates"]["validation"]["result"], "FAIL")

    def test_a_hidden_context_that_is_not_usable_costs_nothing(self) -> None:
        for hidden in ({}, [], {"decision_ids": ["A"]}, {"decision_ids": ["A"], "timeline": {}}, {"decision_ids": [], "timeline": {"x": 1}},
                       {"decision_ids": ["A"], "timeline": {"x": 1}, "note": 1}):
            self.hidden = hidden
            with self.assertRaisesRegex(ka.AuthoringError, "not usable"):
                self.run_it(mock.Mock(side_effect=AssertionError("called")))
        self.assertFalse((self.root / "run").exists())

    def test_a_dear_model_does_not_pass(self) -> None:
        dear = lambda prompt, timeout: dataclasses.replace(self.answer(prompt, timeout), usage=g.Usage(2_000, 0, 14_600))  # noqa: E731
        receipt = self.run_it(dear)
        self.assertEqual((receipt["status"], receipt["gates"]["extrapolation"]["result"], receipt["bulk_run_allowed"]), ("COMPLETE", "FAIL", False))

    def test_a_stopped_pilot_asks_for_no_ledger(self) -> None:
        receipt = self.run_it(lambda prompt, timeout: ka.CallResult(failure=g.WINDOW_EXHAUSTED, message="quota"))
        self.assertEqual((receipt["status"], receipt["exit_code"], receipt["bulk_run_allowed"]), ("RESUME_LATER", 75, False))
        self.assertFalse((self.root / "run/hidden").exists())

    def test_the_command_calls_nothing_without_live(self) -> None:
        briefs, context = self.root / "briefs.json", self.root / "context.json"
        context.write_text(json.dumps(self.hidden))
        arguments = ["--briefs", str(briefs), "--hidden-context", str(context), "--run-dir", str(self.root / "run")]
        with mock.patch.object(ka, "live_transport", side_effect=AssertionError("called")), contextlib.redirect_stdout(io.StringIO()):
            briefs.write_text(json.dumps(pilot_docs()))
            self.assertEqual(pilot_module.main(arguments), 0)
            twice = pilot_docs()
            twice[1]["artifact_id"] = twice[0]["artifact_id"]
            briefs.write_text(json.dumps(twice))
            self.assertEqual(pilot_module.main(arguments), 5, "one id for two documents")
            briefs.write_text(json.dumps(pilot_docs()[:11]))
            self.assertEqual(pilot_module.main([*arguments, "--live"]), 5)
            briefs.write_text(json.dumps(pilot_docs()))
            context.write_text(json.dumps({"timeline": {}}))
            self.assertEqual(pilot_module.main([*arguments, "--live"]), 5)
        self.assertFalse((self.root / "run").exists())

if __name__ == "__main__":
    unittest.main()
