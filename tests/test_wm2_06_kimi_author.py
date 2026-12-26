"""Offline tests of the World Model v2 Kimi author (WM2-06). No test starts the Kimi CLI."""
from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from generators.v2 import kimi_author as ka
from generators.v2 import kimi_cache_sync as sync
from generators.v2 import kimi_guards as g

VERSION = "2.11.0"
FACTS = {"lot_id": "LOT-44", "sulfur_ppm": 8.4, "volume_bbl": 64200, "status": "QUALITY_HOLD"}


def brief(name: str = "ART-01", batch: str = "B1", file_format: str = "docx", cutoff: str = "2028-04-01T05:00:00.000000Z") -> dict:
    return {
        "artifact_id": name, "title": "Lot review", "artifact_family": "quality", "artifact_type": "lab memo",
        "file_format": file_format, "scenario_id": "MONTHLY", "author_role": "Lab Analyst", "author_name": "Test Person",
        "author_dept": "Laboratory", "batch_key": batch, "timestamps": {"authored_at": cutoff},
        "decision_ids": ["DEC-0001"], "entity_refs": ["TK-301"], "value_provenance_classes": ["SYNTHETIC"],
        "knowledge_state": {"structured_facts": dict(FACTS), "table_rows": [{"tank": "TK-301", "level_pct": 71.5}],
                            "stale_or_disputed_note": None},
        "validation_guards": {"required_fact_keys": ["sulfur_ppm"], "forbidden_future_tokens": ["RELEASE-77"],
                              "forbidden_future_numbers": [9.75]},
    }


def narrative(**changes) -> dict:
    return {
        "summary": "Lot LOT-44 holds 64,200 bbl in TK-301 and shows 8.4 ppm sulfur.",
        "body_paragraphs": ["The lot stays on hold until the laboratory finishes its review.", "Tank TK-301 stands at 71.5 percent."],
        "bullet_points": ["Keep the lot on hold.", "Send the retest."], "dialogue_or_thread": [],
        "open_questions_or_uncertainties": ["The retest result is not known yet."], **changes,
    }


def stream(answer, **extra) -> str:
    text = answer if isinstance(answer, str) else json.dumps(answer)
    return json.dumps({"role": "assistant", "content": text, **extra})


def ids_in(prompt: str) -> list[str]:
    return [doc["artifact_id"] for doc in json.loads(prompt.split("DOCUMENTS:\n\n", 1)[1])]


class Script:
    """A stand-in for the CLI. Each step gives the result of one call, and the last step repeats."""

    def __init__(self, *steps) -> None:
        self.steps, self.prompts, self.timeouts, self.lock = list(steps), [], [], threading.Lock()

    def __call__(self, prompt: str, timeout: int) -> ka.CallResult:
        with self.lock:
            step = self.steps[min(len(self.prompts), len(self.steps) - 1)]
            self.prompts.append(prompt)
            self.timeouts.append(timeout)
        return step(prompt) if callable(step) else step


def good(prompt: str) -> ka.CallResult:
    return ka.CallResult(json.dumps({name: narrative() for name in ids_in(prompt)}), usage=g.Usage(2_000, 0, 3_000))


def failure(kind: str, message: str = "") -> ka.CallResult:
    return ka.CallResult(failure=kind, message=message)


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.clock, self.waits = 0.0, []

    def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.clock += seconds

    def author(self, transport, *, caps: g.Caps = g.FULL_RUN, version: str = VERSION, **options) -> ka.KimiAuthor:
        ledger = ka.RunLedger(self.root / "run.json", caps, clock=lambda: self.clock)
        caller = ka.Caller(ledger, transport, sleep=self.sleep, jitter=lambda: 0.0)
        return ka.KimiAuthor(ka.CacheStore(self.root / "cache"), caller, version=version,
                             now=lambda: datetime(2026, 12, 25, tzinfo=timezone.utc), **options)


class ModelRuleTests(Case):
    def test_only_the_author_may_write(self) -> None:
        self.assertEqual(g.require_author("kimi-code/k3.1-pro"), "kimi-code/k3.1-pro")
        for alias in (*g.BLOCKED_ALIASES, "kimi-code/kimi-for-coding", "KIMI-CODE/K3.1-PRO", " kimi-code/k3.1-pro", "", None, 3):
            with self.subTest(alias=alias), self.assertRaises(g.ModelRefused):
                g.require_author(alias)
            with self.subTest(author=alias), self.assertRaises(g.ModelRefused):
                self.author(good, model=alias)

    def test_the_provenance_needs_its_eight_fields(self) -> None:
        header = self.author(good).header(brief())
        self.assertEqual(tuple(header), g.PROVENANCE_FIELDS)
        self.assertEqual(g.provenance_problems(header), [])
        for name in g.PROVENANCE_FIELDS:
            short = {key: value for key, value in header.items() if key != name}
            self.assertEqual(g.provenance_problems(short), [f"{name} is missing"])
            with self.assertRaises(ka.AuthoringError):
                ka.CacheStore(self.root / "c").write("ART-01", short, narrative(), "2026-12-25T00:00:00Z")
        for change in ({"requested_model_alias": "kimi-code/k3"}, {"fallback_used": True}, {"fallback_used": 0},
                       {"fallback_reason": "throttled"}, {"effective_effort": "max"}, {"facts_sha256": "0" * 63},
                       {"cli_version": ""}, {"prompt_template_version": None}, {"resolved_model_id": ""}):
            self.assertEqual(len(g.provenance_problems({**header, **change})), 1, change)
        self.assertEqual(g.provenance_problems({**header, "note": "x"}), ["note is no provenance field"])


class CapTests(Case):
    def test_the_caps_are_the_locked_ones(self) -> None:
        dollars = [(caps.name, caps.artifacts, caps.tokens, caps.nanos / 1e9, caps.seconds // 60)
                   for caps in (g.FULL_RUN, g.INCREMENTAL_RUN, g.PILOT_RUN)]
        self.assertEqual(dollars, [("full", 750, 8_500_000, 22.0, 240), ("incremental", 100, 1_000_000, 3.0, 30),
                                   ("pilot", 12, 300_000, 1.0, 15)])
        self.assertEqual((g.CHUNK_SIZE, g.CHUNK_TOKENS, g.CHUNK_NANOS, g.CHUNK_WARN_TOKENS, g.CHUNK_WARN_NANOS),
                         (3, 35_000, 150_000_000, 20_000, 80_000_000))
        self.assertEqual((g.MAX_WORKERS, g.WAVE_CHUNKS, g.MAX_CONTENT_ATTEMPTS, g.CALL_TIMEOUT_SECONDS), (4, 40, 3, 420))

    def test_the_output_of_a_call_is_capped_inside_its_allowance(self) -> None:
        self.assertEqual([g.output_limit(n) for n in (0, 12_800, 1_000_000)], [14_600, 13_800, 0])
        for characters in range(0, 110_000, 97):
            used = g.Usage(g.tokens_of(characters) + 2_000, 0, g.output_limit(characters))
            self.assertTrue(used.output_tokens == 0 or (used.tokens <= 35_000 and used.nanos <= 150_000_000), characters)

    def test_the_price_and_the_estimate(self) -> None:
        self.assertEqual(g.Usage(1_000_000, 1_000_000, 1_000_000).nanos, 12_200_000_000)
        self.assertEqual([g.tokens_of(n) for n in (0, 1, 32, 33, 3200)], [0, 1, 10, 11, 1000])
        self.assertEqual(g.estimated_usage(3200, 320), g.Usage(1000, 0, 9100, False))
        for wrong in (-1, 1.0, True, "3"):
            with self.assertRaises(ValueError):
                g.tokens_of(wrong)

    def test_a_call_starts_only_when_its_whole_allowance_fits(self) -> None:
        caps = g.PILOT_RUN
        room = caps.tokens - g.CHUNK_TOKENS
        self.assertTrue(g.may_start_call(g.Usage(0, room, 0), 0, 0, caps))
        self.assertFalse(g.may_start_call(g.Usage(0, room + 1, 0), 0, 0, caps))
        self.assertFalse(g.may_start_call(g.Usage(0, room, 0), 1, 0, caps))
        dear = (caps.nanos - g.CHUNK_NANOS) // g.PRICE_OUTPUT
        self.assertTrue(g.may_start_call(g.Usage(0, 0, dear), 0, 0, caps))
        self.assertFalse(g.may_start_call(g.Usage(0, 0, dear + 1), 0, 0, caps))
        self.assertTrue(g.may_start_call(g.Usage(), 0, caps.seconds - 1, caps))
        for seconds in (caps.seconds, -1, float("nan"), float("inf")):
            self.assertFalse(g.may_start_call(g.Usage(), 0, seconds, caps))

    def test_a_chunk_warns_and_then_stops(self) -> None:
        for usage, state in ((g.Usage(0, 19_999, 0), "OK"), (g.Usage(0, 20_000, 0), "WARN"), (g.Usage(0, 0, 8_000), "WARN"),
                             (g.Usage(0, 34_999, 0), "WARN"), (g.Usage(0, 35_000, 0), "STOP"), (g.Usage(0, 0, 15_000), "STOP")):
            self.assertEqual(g.chunk_state(usage), state, usage)

    def test_a_run_stops_before_its_cap_and_keeps_what_it_checked(self) -> None:
        docs = [brief(f"ART-{n:02d}") for n in range(12)]
        dear = lambda prompt: ka.CallResult(good(prompt).text, usage=g.Usage(0, 0, 30_000))  # noqa: E731 - $0.30 a call
        script = Script(dear)
        report = self.author(script, caps=g.PILOT_RUN, workers=1).run(docs)
        self.assertEqual((report.status, report.exit_code, len(script.prompts)), (ka.CAP_REACHED, 3, 3))
        self.assertLessEqual(report.spent.nanos, g.PILOT_RUN.nanos)
        self.assertEqual((len(report.narratives), len(report.missing)), (9, 3))
        again = self.author(Script(good), caps=g.PILOT_RUN, workers=1)
        self.assertEqual(again.ledger.spent, report.spent, "a resumed run goes on counting")
        resumed = again.run(docs)
        self.assertEqual((resumed.status, len(resumed.cache_hits)), (ka.CAP_REACHED, 9))

    def test_a_list_past_the_artifact_cap_starts_nothing(self) -> None:
        script = Script(good)
        report = self.author(script, caps=g.PILOT_RUN).run([brief(f"ART-{n:02d}") for n in range(13)])
        self.assertEqual((report.status, script.prompts, len(report.missing)), (ka.CAP_REACHED, [], 13))

    def test_a_run_ledger_that_cannot_be_read_stops_the_run(self) -> None:
        for body in ("{", "{}", json.dumps({"caps": "full", "spent": {"input_tokens": 1}, "calls": 1}),
                     json.dumps({"caps": "full", "spent": {}, "calls": 1, "seconds": 1})):
            (self.root / "run.json").write_text(body)
            with self.assertRaises(ka.AuthoringError):
                self.author(good)
        (self.root / "run.json").unlink()
        self.author(good).ledger.save()
        with self.assertRaisesRegex(ka.AuthoringError, "belongs to a full run"):
            self.author(good, caps=g.PILOT_RUN)

    def test_a_call_that_was_cut_off_is_charged_its_whole_allowance(self) -> None:
        self.assertGreaterEqual(g.CUT_OFF_CALL.tokens, g.CHUNK_TOKENS)
        self.assertGreaterEqual(g.CUT_OFF_CALL.nanos, g.CHUNK_NANOS)
        ledger = ka.RunLedger(self.root / "run.json", g.PILOT_RUN, clock=lambda: self.clock)
        self.assertTrue(ledger.open_call() and ledger.open_call())
        ledger.close_call(g.Usage(10, 0, 20))
        resumed = ka.RunLedger(self.root / "run.json", g.PILOT_RUN, clock=lambda: self.clock)
        self.assertEqual((resumed.spent, resumed.in_flight), (g.Usage(10, 0, 20).plus(g.CUT_OFF_CALL), 0))

    def test_the_time_cap_shortens_the_last_call(self) -> None:
        self.clock = 0.0
        script = Script(good)
        author = self.author(script, caps=g.PILOT_RUN)
        self.clock = g.PILOT_RUN.seconds - 100
        self.assertEqual(author.run([brief()]).status, ka.COMPLETE)
        self.assertEqual(script.timeouts, [100])
        self.clock = float(g.PILOT_RUN.seconds)
        self.assertEqual(author.run([brief("ART-02")]).status, ka.CAP_REACHED)

    def test_workers_stay_at_four_without_the_flag(self) -> None:
        for workers, flag, allowed in ((4, False, True), (5, False, False), (12, True, True), (13, True, False), (0, True, False),
                                       (True, False, False), (12, "yes", False)):
            self.assertEqual(g.workers_allowed(workers, flag), allowed, (workers, flag))
        with self.assertRaises(ka.AuthoringError):
            self.author(good, workers=5)


class RetryTests(Case):
    def test_the_backoff_steps(self) -> None:
        self.assertEqual([g.backoff_seconds(n, None, 0.0) for n in range(1, 6)], [15.0, 30.0, 60.0, 120.0, None])
        self.assertEqual(g.backoff_seconds(1, 40.0, 0.5), 40.75)
        self.assertEqual(g.backoff_seconds(2, 5.0, 0.0), 30.0)
        self.assertEqual(g.backoff_seconds(1, float("nan"), 0.0), 15.0)
        for failures, jitter in ((0, 0.0), (True, 0.0), (1, 1.0), (1, -0.1)):
            with self.assertRaises(ValueError):
                g.backoff_seconds(failures, None, jitter)

    def test_a_rate_limit_waits_and_leaves_the_prompt_alone(self) -> None:
        script = Script(failure(g.RATE_LIMITED, "HTTP 429 Retry-After: 45"), failure(g.TRANSIENT, "socket closed"), good)
        report = self.author(script).run([brief()])
        self.assertEqual(report.status, ka.COMPLETE)
        self.assertEqual(self.waits, [45.0, 30.0])
        self.assertEqual(len(set(script.prompts)), 1, "a transient failure changed the prompt")
        self.assertEqual((report.chunks[0].corrective_notes, report.chunks[0].content_attempts, report.chunks[0].transient_failures),
                         ([], 1, 2))

    def test_a_rate_limit_that_stays_stops_the_run_for_later(self) -> None:
        script = Script(failure(g.RATE_LIMITED, "429"))
        report = self.author(script).run([brief()])
        self.assertEqual((report.status, report.exit_code, len(script.prompts), self.waits), (ka.RESUME_LATER, 75, 5, [15.0, 30.0, 60.0, 120.0]))
        self.assertEqual(report.spent.tokens, 0)

    def test_an_exhausted_window_stops_at_once_and_writes_no_part(self) -> None:
        docs = [brief(f"ART-{n:02d}") for n in range(9)]
        script = Script(good, failure(g.WINDOW_EXHAUSTED, "5-hour usage limit reached"))
        report = self.author(script, workers=1).run(docs)
        self.assertEqual((report.status, len(script.prompts), self.waits, len(report.narratives)), (ka.RESUME_LATER, 2, [], 3))
        kept = sorted(path.name for path in (self.root / "cache").rglob("*") if path.is_file())
        self.assertEqual((len(kept), [name for name in kept if not name.endswith(".json")]), (3, []))
        self.assertEqual(self.author(Script(good)).run(docs).status, ka.COMPLETE)

    def test_a_wrong_login_or_model_stops_the_run(self) -> None:
        script = Script(failure(g.FATAL, "401 unauthorized"))
        report = self.author(script).run([brief()])
        self.assertEqual((report.status, len(script.prompts), self.waits), (ka.REFUSED, 1, []))

    def test_a_transport_that_raises_is_charged_a_whole_allowance(self) -> None:
        def broken(prompt: str) -> ka.CallResult:
            raise OSError("the disk is full")
        author = self.author(Script(broken))
        with self.assertRaises(OSError):
            author.run([brief()])
        self.assertEqual(author.ledger.spent, g.CUT_OFF_CALL)

    def test_a_timeout_is_paid_for(self) -> None:
        script = Script(failure(g.TRANSIENT, "the call took too long"), good)
        report = self.author(script).run([brief()])
        self.assertGreater(report.spent.output_tokens, 9_000)
        self.assertFalse(report.spent.measured)

    def test_failures_are_sorted(self) -> None:
        for message, late, kind in (("HTTP 429 Too Many Requests", False, g.RATE_LIMITED), ("rate-limit", False, g.RATE_LIMITED),
                                    ("429: 5-hour window used up", False, g.WINDOW_EXHAUSTED), ("quota exceeded", False, g.WINDOW_EXHAUSTED),
                                    ("401 Unauthorized", False, g.FATAL), ("model kimi-code/x not found", False, g.FATAL),
                                    ("connection reset", False, g.TRANSIENT), ("", False, g.TRANSIENT), ("quota", True, g.TRANSIENT)):
            self.assertEqual(g.failure_class(message, late), kind, message)
        self.assertEqual([g.retry_after_seconds(text) for text in ("Retry-After: 12", '"retry_after": 3', "retry after 2.5", "429")],
                         [12.0, None, 2.5, None])

    def test_a_wrong_answer_gets_three_attempts_and_the_last_one_alone(self) -> None:
        bad = narrative(summary="Lot LOT-44 holds 64,300 bbl in TK-301 and shows 8.4 ppm sulfur.")
        cheap = g.Usage(500, 0, 500)
        def answer(prompt: str) -> ka.CallResult:
            return ka.CallResult(json.dumps({name: bad if name != "ART-01" else narrative() for name in ids_in(prompt)}), usage=cheap)
        script = Script(answer)
        report = self.author(script).run([brief("ART-01"), brief("ART-02"), brief("ART-03")])
        self.assertEqual([ids_in(prompt) for prompt in script.prompts],
                         [["ART-01", "ART-02", "ART-03"], ["ART-02", "ART-03"], ["ART-02"], ["ART-03"]])
        self.assertEqual((report.status, report.exit_code, sorted(report.missing)), (ka.INCOMPLETE, 4, ["ART-02", "ART-03"]))
        self.assertIn("the number 64300 is not in the brief", report.missing["ART-02"])
        self.assertIn("64300", script.prompts[1])
        self.assertEqual(self.waits, [], "a content failure needs no wait")

    def test_a_chunk_past_its_allowance_makes_no_further_call(self) -> None:
        script = Script(ka.CallResult("no json here", usage=g.Usage(0, 0, 15_000)))
        report = self.author(script).run([brief()])
        self.assertEqual((len(script.prompts), report.chunks[0].stopped, report.chunks[0].warned),
                         (1, "the chunk used its allowance", True))

    def test_a_wave_holds_forty_chunks_and_a_stop_ends_the_run(self) -> None:
        docs = [brief(f"ART-{n:03d}") for n in range(123)]
        cheap = lambda prompt: ka.CallResult(good(prompt).text, usage=g.Usage(1, 0, 1))  # noqa: E731
        sizes = []
        real = ka.ThreadPoolExecutor
        class Pool(real):
            def map(self, call, parts):
                sizes.append(len(parts))
                return super().map(call, parts)
        with mock.patch.object(ka, "ThreadPoolExecutor", Pool):
            self.assertEqual(self.author(Script(cheap)).run(docs).status, ka.COMPLETE)
        self.assertEqual(sizes, [40, 1])


class AnswerCheckTests(Case):
    def test_a_sound_answer_passes(self) -> None:
        self.assertEqual(ka.brief_problems(brief()), [])
        self.assertEqual(ka.narrative_problems(brief(), narrative()), [])

    def test_a_changed_or_invented_number_is_refused(self) -> None:
        for text, number in (("Sulfur is 8.5 ppm, was 8.4.", "8.5"), ("The lot holds 64.2k bbl.", "64.2"), ("Wait 3 days.", "3")):
            found = ka.narrative_problems(brief(), narrative(bullet_points=[text, "Hold."]))
            self.assertEqual(found, [f"the number {number} is not in the brief"])

    def test_a_fact_to_cite_must_be_cited(self) -> None:
        found = ka.narrative_problems(brief(), narrative(summary="Lot LOT-44 stays on hold in tank TK-301 for now."))
        self.assertEqual(found, ["the fact sulfur_ppm is not cited as given"])

    def test_what_came_after_the_cutoff_is_refused(self) -> None:
        for text, problem in (("See release-77.", "RELEASE-77"), ("It later read 9.75 ppm.", "9.75")):
            found = ka.narrative_problems(brief(), narrative(bullet_points=[text, "Hold."]))
            self.assertTrue(any("future" in item and problem in item for item in found), found)
        spoken = narrative(dialogue_or_thread=[{"speaker_role": "A", "speaker_name": "B", "offset_min": 0, "text": "RELEASE-77 is out"}])
        self.assertTrue(any("RELEASE-77" in item for item in ka.narrative_problems(brief(), spoken)))

    def test_a_hidden_marker_is_refused(self) -> None:
        for marker in ("Hidden_Truth", "scoring_key", "evaluation/hidden/"):
            self.assertTrue(any("hidden" in item for item in ka.narrative_problems(brief(), narrative(bullet_points=[marker, "Hold."]))))

    def test_a_brief_that_leaks_is_never_sent(self) -> None:
        leaks = []
        for change in ({"stale_or_disputed_note": "RELEASE-77 comes tomorrow"}, {"structured_facts": {**FACTS, "later": 9.75}},
                       {"table_rows": [{"x": "ground_truth"}]}, {"structured_facts": {"lot_id": "LOT-44"}}):
            doc = brief()
            doc["knowledge_state"].update(change)
            leaks.append(doc)
        leaks += [{**brief(), "artifact_id": "../x"}, {key: value for key, value in brief().items() if key != "title"}]
        for doc in leaks:
            script = Script(good)
            report = self.author(script).run([doc])
            self.assertEqual((report.status, report.exit_code, script.prompts), (ka.REFUSED, 5, []), doc["artifact_id"])
        script = Script(good)
        self.assertEqual((self.author(script).run([brief(), brief()]).status, script.prompts), (ka.REFUSED, []))

    def test_the_guards_are_not_in_the_prompt(self) -> None:
        prompt = ka.build_prompt("B1", [brief()])
        for secret in ("RELEASE-77", "9.75", "forbidden_future", "validation_guards"):
            self.assertNotIn(secret, prompt)

    def test_no_prompt_mixes_two_cutoffs(self) -> None:
        script = Script(good)
        later = "2028-04-02T05:00:00.000000Z"
        self.author(script).run([brief("ART-01"), brief("ART-02", cutoff=later), brief("ART-03", batch="B2")])
        self.assertEqual(sorted(ids_in(prompt) for prompt in script.prompts), [["ART-01"], ["ART-02"], ["ART-03"]])

    def test_thinking_text_in_an_answer_is_refused(self) -> None:
        thought = "The analyst would not know the retest result yet, so I leave that value out of the memo."
        self.assertFalse(ka.reasoning_leaks("The lot stays on hold.", thought))
        for text in (f"Summary. {thought}", "<think>x</think>", '{"reasoning_content": "x"}'):
            self.assertTrue(ka.reasoning_leaks(text, thought), text)
        leaky = json.dumps({"ART-01": narrative(bullet_points=[thought, "Hold."])})
        report = self.author(Script(ka.CallResult(leaky, reasoning=thought, usage=g.Usage(1, 0, 1)))).run([brief()])
        self.assertEqual((report.status, report.narratives), (ka.INCOMPLETE, {}))
        self.assertGreater(report.reasoning_leaks, 0)


class StreamTests(Case):
    def test_the_answer_the_thinking_the_tokens_and_the_model_are_kept_apart(self) -> None:
        lines = [json.dumps({"role": "assistant", "reasoning_content": "secret thought", "model": "k3.1-pro",
                             "content": [{"type": "think", "think": "more"}, {"type": "text", "text": "ANSWER"}],
                             "usage": {"prompt_tokens": 100, "cached_tokens": 40, "completion_tokens": 7}}),
                 "not json", "[1]", json.dumps({"role": "tool", "content": "TOOL"})]
        got = ka.parse_stream("\n".join(lines))
        self.assertEqual((got.text, got.reasoning, got.resolved_model_id, got.failure), ("ANSWER", "secret thought\nmore", "k3.1-pro", ""))
        self.assertEqual(got.usage, g.Usage(60, 40, 7))

    def test_tokens_that_cannot_be_read_are_estimated(self) -> None:
        for usage in (None, {}, {"prompt_tokens": 5}, {"prompt_tokens": 0, "completion_tokens": 0}, {"prompt_tokens": -1, "completion_tokens": 3},
                      {"prompt_tokens": "9", "completion_tokens": 3}, {"prompt_tokens": True, "completion_tokens": 3}):
            self.assertIsNone(ka.parse_stream(stream("x", usage=usage)).usage, usage)
        text = json.dumps({"ART-01": narrative()})
        script = Script(ka.parse_stream(stream(text)))
        report = self.author(script).run([brief()])
        self.assertEqual(report.spent, g.estimated_usage(len(script.prompts[0]), len(text)))

    def test_no_answer_is_a_transient_failure(self) -> None:
        self.assertEqual(ka.parse_stream("").failure, g.TRANSIENT)
        self.assertEqual(ka.parse_stream(json.dumps({"role": "assistant", "reasoning_content": "only thought"})).failure, g.TRANSIENT)


class SessionTests(Case):
    NAME = "ppc-kimi-" + "a" * 32

    def session(self, *events, name: str = NAME) -> Path:
        folder = self.root / "home" / "sessions" / f"wd_{name}_0123" / "session_1" / "agents" / "main"
        folder.mkdir(parents=True)
        (folder / "wire.jsonl").write_text("not json\n" + "\n".join(json.dumps(event) for event in events))
        return folder

    @staticmethod
    def record(**usage) -> dict:
        return {"type": "usage.record", "model": g.AUTHOR_ALIAS, "usage": {"inputOther": 100, "output": 7, "inputCacheRead": 40, "inputCacheCreation": 0, **usage}}

    def test_the_tokens_the_effort_and_the_model_are_read_once_and_the_session_is_deleted(self) -> None:
        loop = {"type": "context.append_loop_event", "event": {"model": "k3.1-pro", "usage": {"inputOther": 100, "output": 7},
                                                               "parts": [{"think": "a private thought"}]}}
        self.session({"type": "profile.bind", "thinkingEffort": "high"}, self.record(), loop, self.record(inputCacheCreation=5))
        other = self.session(self.record(), name="somebody-else")
        got = ka.take_session(self.root / "home", self.NAME)
        self.assertEqual(got, {"usage": g.Usage(205, 80, 14), "effort": "high", "resolved_model_id": "k3.1-pro",
                               "reasoning": "a private thought"})
        self.assertEqual([path.name for path in (self.root / "home/sessions").iterdir()], ["wd_somebody-else_0123"])
        self.assertTrue((other / "wire.jsonl").is_file(), "another session was touched")

    def test_the_model_is_read_from_the_usage_record_too(self) -> None:
        self.session(self.record())
        self.assertEqual(ka.take_session(self.root / "home", self.NAME)["resolved_model_id"], g.AUTHOR_ALIAS)
        self.session({**self.record(), "model": "kimi-code/kimi-for-coding"}, self.record())
        self.assertEqual(ka.take_session(self.root / "home", self.NAME)["resolved_model_id"], "kimi-code/kimi-for-coding",
                         "one record of another model is not hidden by a later one")

    def test_one_unreadable_record_makes_the_tokens_unknown(self) -> None:
        self.session(self.record(), self.record(output="7"))
        self.assertIsNone(ka.take_session(self.root / "home", self.NAME)["usage"])
        self.assertIsNone(ka.take_session(self.root / "home", self.NAME)["usage"], "no session gives no tokens")

    def test_only_a_call_of_this_module_may_be_deleted(self) -> None:
        for name in ("", "*", "ppc-kimi-*", "../x", "ppc-kimi-" + "A" * 32):
            with self.assertRaises(ka.AuthoringError):
                ka.take_session(self.root, name)

    def live(self, *events, code: int = 0, err: str = "", **extra) -> ka.RunReport:
        """Run one brief through the live transport, with a program that leaves the given session events.

        ``self.results`` keeps what the transport returned.
        """
        self.results = []
        def run(command, **options):
            if events:
                self.session(*events, name=Path(options["cwd"]).name)
            return subprocess.CompletedProcess(command, code, stream({"ART-01": narrative()}, **extra), err)
        def kept(prompt: str, seconds: int) -> ka.CallResult:
            self.results.append(call(prompt, seconds))
            got = self.results[-1]
            self.assertTrue(got.failure or got.resolved_model_id in g.AUTHOR_NAMES, "an answer of another model was let through")
            return got
        environ = {"KIMI_CODE_HOME": str(self.root / "home")}
        with mock.patch.object(ka, "_find_cli", return_value="kimi"), mock.patch.object(subprocess, "run", run):
            call = ka.live_transport(allow_live=True, environ=environ)
            report = self.author(kept).run([brief()])
        self.assertEqual(list((self.root / "home").glob("sessions/*")), [], "a session was left behind")
        return report

    def test_a_call_at_another_effort_is_refused_and_still_counted(self) -> None:
        report = self.live({"type": "profile.bind", "thinkingEffort": "max"}, self.record())
        self.assertEqual((report.status, report.spent, report.narratives), (ka.REFUSED, g.Usage(100, 40, 7), {}))

    def test_an_answer_of_another_model_is_refused_and_still_counted(self) -> None:
        bound = {"type": "profile.bind", "thinkingEffort": "high"}
        report = self.live(bound, self.record())
        self.assertEqual((report.status, report.provenance["ART-01"]["resolved_model_id"]), (ka.COMPLETE, g.AUTHOR_ALIAS))
        for number, name in enumerate(("kimi-code/kimi-for-coding", "k3.1-pro-highspeed", "K3.1-PRO")):
            self.root = self.root / str(number)
            report = self.live(bound, {**self.record(), "model": name})
            self.assertEqual((report.status, report.spent, report.narratives), (ka.REFUSED, g.Usage(100, 40, 7), {}), name)
        self.root = self.root / "stream"
        report = self.live(bound, self.record(), model="kimi-for-coding")
        self.assertEqual((report.status, report.narratives), (ka.REFUSED, {}), "the answer itself names another model")

    def test_an_answer_without_a_recorded_model_or_effort_is_refused_at_full_charge(self) -> None:
        for number, events in enumerate(((), (self.record(),), ({"type": "profile.bind", "thinkingEffort": "high"},))):
            self.root = self.root / str(number)
            report = self.live(*events)
            self.assertEqual((report.status, report.narratives), (ka.REFUSED, {}), events)
            self.assertEqual(report.spent, g.Usage(100, 40, 7) if number == 1 else g.CUT_OFF_CALL, events)

    def test_a_failed_call_that_was_thinking_is_charged(self) -> None:
        thought = {"type": "context.append_loop_event", "event": {"parts": [{"think": "the quota of the unit"}]}}
        report = self.live(thought, code=1, err="quota exceeded")
        self.assertEqual((report.status, report.spent), (ka.RESUME_LATER, g.CUT_OFF_CALL))


class HiddenLedgerTests(Case):
    CONTEXT = {"outcome": "the private outcome"}

    def answer(self, **changes) -> dict:
        return {"decisions_hidden": [{"decision_id": "DEC-0001", "canonical_rationale": "r", "actual_outcome_summary": "o"}],
                "contradictions_hidden": [{"contradiction_id": "C1", "classification": "c", "summary": "s", "artifact_ids": ["ART-01"],
                                           "true_resolution": "t"}],
                "golden_evaluation_questions": [{"question_id": "Q1", "as_of_utc": "2028-04-01T05:00:00Z", "question": "q",
                                                 "expected_answer_summary": "a", "expected_evidence_artifacts": ["ART-01"]}], **changes}

    def ask(self, *answers, kind: str = ka.HIDDEN) -> tuple[ka.ChunkReport, Script, Path]:
        script = Script(*(ka.CallResult(json.dumps(item), usage=g.Usage(1, 0, 1)) for item in answers))
        root = self.root / "ledger"
        report = ka.author_hidden_ledger(self.author(script).caller, ka.CacheStore(root, kind), version=VERSION, context=self.CONTEXT,
                                         decision_ids=["DEC-0001"], artifact_ids=["ART-01"], run_id="PILOT-1")
        return report, script, root

    def test_the_ledger_goes_to_the_hidden_cache_and_the_report_stays_silent(self) -> None:
        report, script, root = self.ask(self.answer())
        self.assertEqual((report.problems, len(script.prompts), len(list(root.rglob("*.json")))), ({}, 1, 1))
        self.assertNotIn("private outcome", repr(report))
        with self.assertRaisesRegex(ka.AuthoringError, "hidden cache only"):
            self.ask(self.answer(), kind=ka.OBSERVABLE)

    def test_a_wrong_ledger_is_never_written(self) -> None:
        wrong = [self.answer(decisions_hidden=[]), self.answer(extra=[]), {},
                 self.answer(decisions_hidden=self.answer()["decisions_hidden"] * 2)]
        for name, key in (("contradictions_hidden", "artifact_ids"), ("golden_evaluation_questions", "expected_evidence_artifacts")):
            for value in (["ART-99"], [], "ART-01", [["ART-01"]]):
                wrong.append(self.answer(**{name: [{**self.answer()[name][0], key: value}]}))
        for item in wrong:
            report, script, root = self.ask(item)
            self.assertEqual((len(script.prompts), list(root.rglob("*.json"))), (3, []), item)
            self.assertTrue(report.problems)
        report, script, _ = self.ask({}, self.answer())
        self.assertEqual((report.problems, len(script.prompts)), ({}, 2))


class CacheTests(Case):
    def test_the_header_decides_whether_an_entry_counts(self) -> None:
        wanted = self.author(good).header(brief())
        entry = {"artifact_id": "ART-01", "provenance": dict(wanted), "narrative": narrative()}
        self.assertEqual(g.cache_verdict(entry, "ART-01", wanted), g.HIT)
        self.assertEqual(g.cache_verdict(entry, "ART-02", wanted), g.MISS)
        for change in ({"facts_sha256": "0" * 64}, {"prompt_template_version": "older"}, {"effective_effort": "max"},
                       {"requested_model_alias": "kimi-code/kimi-for-coding"}, {"fallback_used": True}):
            self.assertEqual(g.cache_verdict({**entry, "provenance": {**wanted, **change}}, "ART-01", wanted), g.MISS, change)
        older = {**entry, "provenance": {**wanted, "cli_version": "2.10.1"}}
        self.assertEqual(g.cache_verdict(older, "ART-01", wanted), g.CLI_DRIFT)
        self.assertEqual(g.cache_verdict(older, "ART-01", wanted, invalidate_cli_drift=True), g.MISS)
        for broken in (None, [], {"artifact_id": "ART-01"}, {**entry, "provenance": None}):
            self.assertEqual(g.cache_verdict(broken, "ART-01", wanted), g.MISS)

    def test_a_second_run_pays_nothing_and_keeps_the_first_provenance(self) -> None:
        first = self.author(Script(good), version="2.10.1").run([brief()])
        script = Script(good)
        second = self.author(script).run([brief()])
        self.assertEqual((second.status, script.prompts, second.cache_hits), (ka.COMPLETE, [], {"ART-01": g.CLI_DRIFT}))
        self.assertEqual(second.provenance["ART-01"]["cli_version"], "2.10.1")
        self.assertEqual(second.narratives, first.narratives)
        self.author(script, invalidate_cli_drift=True).run([brief()])
        self.assertEqual(len(script.prompts), 1)

    def test_a_changed_fact_or_a_new_rule_is_a_miss(self) -> None:
        self.author(Script(good)).run([brief()])
        changed = brief()
        changed["knowledge_state"]["table_rows"].append({"tank": "TK-302", "level_pct": 12})
        stricter = brief()
        stricter["validation_guards"]["forbidden_future_tokens"].append("71.5 percent")
        for doc in (changed, stricter):
            self.assertEqual(self.author(good).cached(doc)[0], g.MISS)
        self.assertEqual(self.author(good).cached(brief())[0], g.HIT)

    def test_an_entry_edited_by_hand_is_checked_again(self) -> None:
        self.author(Script(good)).run([brief()])
        path = next((self.root / "cache").rglob("*.json"))
        entry = json.loads(path.read_text())
        for edit in ({"summary": entry["narrative"]["summary"].replace("8.4", "8.9")}, {"body_paragraphs": None}):
            path.write_text(json.dumps({**entry, "narrative": {**entry["narrative"], **edit}}))
            self.assertEqual(self.author(good).cached(brief())[0], g.MISS)
        path.write_text("{")
        self.assertEqual(self.author(good).cached(brief())[0], g.MISS)

    def test_each_cache_has_its_own_bucket_prefix(self) -> None:
        name = ka.CacheStore(self.root).name_of("ART-01", "ab" * 32)
        self.assertEqual(name, "by_doc/ART-01__kimi-code_k3.1-pro__abababababab.json")
        self.assertEqual(ka.CacheStore(self.root).remote_key(name), "cache/kimi_v2/" + name)
        self.assertEqual(ka.CacheStore(self.root, ka.HIDDEN).remote_key(name), "evaluation/hidden/v2/cache/kimi_v2/" + name)
        with self.assertRaises(ka.AuthoringError):
            ka.CacheStore(self.root).name_of("../ART", "ab" * 32)
        with self.assertRaises(ka.AuthoringError):
            ka.CacheStore(self.root, "other")

    def test_no_cache_lands_in_a_tracked_folder(self) -> None:
        hidden = ka.REPO_ROOT / "evaluation/hidden/v2/cache/kimi_v2"
        self.assertEqual(ka.CacheStore(hidden, ka.HIDDEN).root, hidden)
        ignored = subprocess.run(["git", "check-ignore", "-q", str(hidden / "x.json")], cwd=ka.REPO_ROOT)
        self.assertEqual(ignored.returncode, 0, "the hidden cache folder is not ignored by Git")
        for root, kind in ((hidden, ka.OBSERVABLE), (ka.REPO_ROOT / "fixtures", ka.OBSERVABLE), (ka.REPO_ROOT, ka.HIDDEN),
                           (hidden / ".." / "x", ka.HIDDEN)):
            with self.assertRaises(ka.AuthoringError):
                ka.CacheStore(root, kind)
        self.assertEqual(ka.default_cache_dir({"PPC_KIMI_CACHE_DIR": "/x/y"}), Path("/x/y"))

    def test_the_observable_cache_takes_no_hidden_text(self) -> None:
        header = self.author(good).header(brief())
        with self.assertRaisesRegex(ka.AuthoringError, "hidden marker"):
            ka.CacheStore(self.root).write("ART-01", header, narrative(summary="the ground_truth"), "2026-12-25T00:00:00Z")
        with self.assertRaises(ka.AuthoringError):
            ka.KimiAuthor(ka.CacheStore(self.root, ka.HIDDEN), self.author(good).caller, version=VERSION)


class Bucket:
    """A stand-in for the R2 client."""

    def __init__(self, spoil: bool = False) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.spoil = spoil

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str) -> None:
        self.objects[Bucket, Key] = Body[:-1] if self.spoil else Body

    def get_object(self, *, Bucket: str, Key: str) -> dict:
        return {"Body": io.BytesIO(self.objects[Bucket, Key])}

    def list_objects_v2(self, *, Bucket: str, Prefix: str) -> dict:
        return {"Contents": [{"Key": key} for bucket, key in self.objects if bucket == Bucket and key.startswith(Prefix)]}


class CacheSyncTests(Case):
    CORP, HIDDEN = "pearland-petroleum-corp", "pearland-petroleum-hidden"

    def filled(self) -> ka.KimiAuthor:
        author = self.author(Script(good))
        author.run([brief("ART-01"), brief("ART-02")])
        return author

    def test_entries_go_to_their_prefix_and_come_back(self) -> None:
        author, bucket = self.filled(), Bucket()
        keys = sync.publish(author.store, bucket, self.CORP)
        self.assertEqual((len(keys), all(key.startswith("cache/kimi_v2/by_doc/ART-0") for key in keys)), (2, True))
        other = ka.CacheStore(self.root / "other")
        sha = author.header(brief())["facts_sha256"]
        self.assertTrue(sync.fetch(other, bucket, self.CORP, "ART-01", sha))
        self.assertEqual(other.read("ART-01", sha), author.store.read("ART-01", sha))
        self.assertFalse(sync.fetch(other, bucket, self.CORP, "ART-03", sha))

    def test_no_cache_goes_to_the_other_bucket(self) -> None:
        hidden = ka.CacheStore(self.root / "hidden", ka.HIDDEN)
        for store, bucket in ((self.filled().store, self.HIDDEN), (hidden, self.CORP), (hidden, "elsewhere")):
            with self.assertRaises(ka.AuthoringError):
                sync.publish(store, Bucket(), bucket)
            with self.assertRaises(ka.AuthoringError):
                sync.fetch(store, Bucket(), bucket, "ART-01", "0" * 64)

    def test_a_copy_that_differs_is_reported(self) -> None:
        with self.assertRaisesRegex(ka.AuthoringError, "differs from the local entry"):
            sync.publish(self.filled().store, Bucket(spoil=True), self.CORP)

    def test_one_unsound_file_stops_the_upload(self) -> None:
        author = self.filled()
        path = sorted((author.store.root / "by_doc").iterdir())[0]
        sound = json.loads(path.read_text())
        for body in ("{", "[]", json.dumps({**sound, "artifact_id": "ART-09"}), json.dumps({**sound, "provenance": {}}),
                     json.dumps({**sound, "note": "scoring_key"})):
            path.write_text(body)
            bucket = Bucket()
            with self.assertRaisesRegex(ka.AuthoringError, "Nothing was uploaded"):
                sync.publish(author.store, bucket, self.CORP)
            self.assertEqual(bucket.objects, {})

    def test_an_unsound_remote_entry_is_not_taken(self) -> None:
        author, bucket = self.filled(), Bucket()
        sha = author.header(brief())["facts_sha256"]
        key = author.store.remote_key(author.store.name_of("ART-01", sha))
        bucket.objects[self.CORP, key] = b"{}"
        self.assertFalse(sync.fetch(ka.CacheStore(self.root / "other"), bucket, self.CORP, "ART-01", sha))


class LiveCallTests(Case):
    def test_nothing_is_called_by_default_or_under_ci(self) -> None:
        with mock.patch.object(subprocess, "run", side_effect=AssertionError("a program was started")):
            with self.assertRaisesRegex(ka.AuthoringError, "No transport"):
                ka.KimiAuthor(ka.CacheStore(self.root / "c"), ka.Caller(ka.RunLedger(self.root / "l.json", g.PILOT_RUN)), version=VERSION).run([brief()])
            for options, reason in (({}, "allow_live"), ({"allow_live": 1}, "allow_live"),
                                    ({"allow_live": True, "environ": {"CI": "true"}}, "CI never"),
                                    ({"allow_live": True, "environ": {"GITHUB_ACTIONS": "true"}}, "CI never")):
                with self.assertRaisesRegex(ka.AuthoringError, reason):
                    ka.live_transport(**options)
            with self.assertRaises(g.ModelRefused):
                ka.live_transport(allow_live=True, model="kimi-code/k3", environ={})

    def test_the_command_has_no_tools_no_skills_and_a_fixed_effort(self) -> None:
        seen, home = {}, self.root / "home"
        def run(command, **options):
            seen.update(command=command, options=options)
            folder = Path(command[command.index("--file") + 1]).parent
            seen["folder"] = folder
            seen["prompt"] = (folder / "prompt.txt").read_text()
            seen["agent"] = (folder / "author.md").read_text()
            seen["skills"] = os.listdir(command[command.index("--skills-dir") + 1])
            folder = home / "sessions" / f"wd_{Path(options['cwd']).name}_01" / "s"
            folder.mkdir(parents=True)
            (folder / "wire.jsonl").write_text(json.dumps({"type": "profile.bind", "thinkingEffort": "high"}) + "\n"
                                               + json.dumps(SessionTests.record()))
            return subprocess.CompletedProcess(command, 0, stream("ANSWER"), "")
        environ = {"PATH": "/bin", "KIMI_CODE_HOME": str(home), "KIMI_MODEL_NAME": "other", "KIMI_MODEL_THINKING_EFFORT": "max", "KIMI_CODE_INFINITE_RETRY": "1"}
        with mock.patch.object(ka, "_find_cli", return_value="kimi"), mock.patch.object(subprocess, "run", run):
            got = ka.live_transport(allow_live=True, environ=environ)("the prompt", 77)
        self.assertEqual((got.failure, got.usage), ("", g.Usage(100, 40, 7)))
        self.assertEqual((got.text, seen["prompt"], seen["skills"], seen["options"]["timeout"]), ("ANSWER", "the prompt", [], 77))
        self.assertNotIn("the prompt", seen["command"])
        self.assertEqual(seen["command"][seen["command"].index("-m") + 1], g.AUTHOR_ALIAS)
        self.assertIn("\ntools: []\n", seen["agent"])
        self.assertEqual({name: value for name, value in seen["options"]["env"].items() if name.startswith("KIMI")},
                         {"KIMI_CODE_HOME": str(home), "KIMI_MODEL_MAX_COMPLETION_TOKENS": str(g.output_limit(len("the prompt"))),
                          "KIMI_MODEL_THINKING_EFFORT": "high", "KIMI_LOOP_MAX_ATTEMPTS_PER_STEP": "1",
                          "KIMI_LOOP_MAX_STEPS_PER_TURN": "1", "KIMI_DISABLE_TELEMETRY": "1"})
        self.assertFalse(seen["folder"].exists(), "the folder of the call was left behind")

    def test_a_failed_program_is_sorted(self) -> None:
        def result(code, err):
            return lambda command, **options: subprocess.CompletedProcess(command, code, "", err)
        def late(command, **options):
            raise subprocess.TimeoutExpired(command, 1)
        with mock.patch.object(ka, "_find_cli", return_value="kimi"):
            call = ka.live_transport(allow_live=True, environ={"KIMI_CODE_HOME": str(self.root / "home")})
            for run, kind in ((result(1, "HTTP 429"), g.RATE_LIMITED), (result(1, "quota used up"), g.WINDOW_EXHAUSTED), (late, g.TRANSIENT)):
                with mock.patch.object(subprocess, "run", run):
                    got = call("x", 1)
                    self.assertEqual((got.failure, got.usage), (kind, g.CUT_OFF_CALL if run is late else None))

    def test_a_long_prompt_is_not_sent(self) -> None:
        script = Script(good)
        long = brief()
        long["knowledge_state"]["table_rows"] = [{"note": "word " * 25_000}]
        report = self.author(script).run([long])
        self.assertEqual((report.status, script.prompts, report.spent.tokens), (ka.INCOMPLETE, [], 0))
        with self.assertRaisesRegex(ka.AuthoringError, "no room"):
            ka.cli_environment({}, 0)


if __name__ == "__main__":
    unittest.main()
