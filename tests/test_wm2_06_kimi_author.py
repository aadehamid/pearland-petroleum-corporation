"""Offline tests of the World Model v2 Kimi author (WM2-06). No test starts the Kimi CLI."""
from __future__ import annotations

import dataclasses
import io
import itertools
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest import mock

from generators.v2 import kimi_answers as an
from generators.v2 import kimi_author as ka
from generators.v2 import kimi_cache_sync as sync
from generators.v2 import kimi_guards as g

VERSION = "2.11.0"
FACTS = {"lot_id": "LOT-44", "sulfur_ppm": 8.4, "volume_bbl": 64200, "status": "QUALITY_HOLD"}
NOT_PLAIN = "a digit or a punctuation mark in it is not plain, or it has markup"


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


def answered(content, usage: g.Usage | None = g.Usage(2_000, 0, 3_000), **fields) -> ka.CallResult:
    """Return an answer of the author at its effort. ``content`` is the text or a value to write as JSON."""
    return ka.CallResult(content if isinstance(content, str) else json.dumps(content), usage=usage,
                         **{"effort": "high", "resolved_model_id": "k3.1-pro", **fields})


def good(prompt: str) -> ka.CallResult:
    return answered({name: narrative() for name in ids_in(prompt)})


def failure(kind: str, message: str = "") -> ka.CallResult:
    return ka.CallResult(failure=kind, message=message)


SETTINGS = """[models."kimi-code/k3.1-pro"]
provider = "managed"
[providers.managed]
api_key = ""
base_url = "https://api.kimi.com/coding/v1"
[providers.managed.oauth]
storage = "file"
"""


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.clock, self.waits, self.ledger = 0.0, [], None
        self.addCleanup(lambda: self.ledger and self.ledger.close())

    def login(self, **changes: str) -> dict[str, str]:
        """Write the settings of a CLI that uses the subscription login, and return the environment that finds them."""
        home = self.root / "home"
        home.mkdir(parents=True, exist_ok=True)
        text = SETTINGS
        for old, new in changes.values():
            self.assertIn(old, text)
            text = text.replace(old, new)
        (home / "config.toml").write_text(text, encoding="utf-8")
        return {"KIMI_CODE_HOME": str(home)}

    def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.clock += seconds

    def open_ledger(self, caps: g.Caps) -> ka.RunLedger:
        """Open the ledger of the run, after the process before it let go."""
        if self.ledger:
            self.ledger.close()
        self.ledger = None
        self.ledger = ka.RunLedger(self.root / "run.json", caps, clock=lambda: self.clock)
        return self.ledger

    def author(self, transport, *, caps: g.Caps = g.FULL_RUN, version: str = VERSION, **options) -> ka.KimiAuthor:
        caller = ka.Caller(self.open_ledger(caps), transport, sleep=self.sleep, jitter=lambda: 0.0)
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
        header = self.author(good).header(brief(), "k3.1-pro")
        self.assertEqual(tuple(header), g.PROVENANCE_FIELDS)
        self.assertEqual(g.provenance_problems(header), [])
        for name in g.PROVENANCE_FIELDS:
            short = {key: value for key, value in header.items() if key != name}
            self.assertEqual(g.provenance_problems(short), [f"{name} is missing"])
            with self.assertRaises(ka.AuthoringError):
                ka.CacheStore(self.root / "c").write("ART-01", short, narrative(), "2026-12-25T00:00:00Z")
        for change in ({"requested_model_alias": "kimi-code/k3"}, {"fallback_used": True}, {"fallback_used": 0},
                       {"fallback_reason": "throttled"}, {"effective_effort": "max"}, {"facts_sha256": "0" * 63},
                       {"cli_version": ""}, {"prompt_template_version": None}, {"resolved_model_id": ""}, {"resolved_model_id": None},
                       {"resolved_model_id": "kimi-code/kimi-for-coding"}):
            self.assertEqual(len(g.provenance_problems({**header, **change})), 1, change)
        self.assertEqual(g.provenance_problems({**header, "note": "x"}), ["note is no provenance field"])


class CapTests(Case):
    def test_the_caps_are_the_locked_ones(self) -> None:
        dollars = [(caps.name, caps.artifacts, caps.tokens, caps.nanos / 1e9, caps.seconds // 60)
                   for caps in (g.FULL_RUN, g.INCREMENTAL_RUN, g.PILOT_RUN)]
        self.assertEqual(dollars, [("full", 750, 8_500_000, 46.0, 240), ("incremental", 100, 1_000_000, 3.0, 30),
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
        dear = lambda prompt: answered(good(prompt).text, g.Usage(0, 0, 30_000))  # noqa: E731 - $0.30 a call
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

    @staticmethod
    def broken_ledgers() -> list[str]:
        spent = {"input_tokens": 1, "cached_tokens": 0, "output_tokens": 1, "measured": True}
        sound = {"caps": "full", "spent": spent, "calls": 1, "in_flight": 0, "seconds": 1.0}
        changes = [{"spent": {}}, {"calls": -1}, {"in_flight": -1}, {"in_flight": 13}, {"in_flight": True}, {"seconds": -1}, {"seconds": "1"},
                   {"seconds": float("nan")}, {"seconds": True}, {"note": 1}]
        changes += [{"spent": {**spent, **change}} for change in ({"input_tokens": -5}, {"output_tokens": 1.5}, {"cached_tokens": True},
                                                                  {"measured": 1}, {"extra": 0})]
        return [json.dumps({**sound, **change}) for change in changes]

    def test_a_run_ledger_that_cannot_be_read_stops_the_run(self) -> None:
        for body in ("{", "{}", json.dumps({"caps": "full", "spent": {"input_tokens": 1}, "calls": 1}),
                     json.dumps({"caps": "full", "spent": {}, "calls": 1, "seconds": 1}), *self.broken_ledgers()):
            (self.root / "run.json").write_text(body)
            with self.assertRaises(ka.AuthoringError):
                self.author(good)
        (self.root / "run.json").unlink()
        self.author(good).ledger.save()
        with self.assertRaisesRegex(ka.AuthoringError, "belongs to a full run"):
            self.author(good, caps=g.PILOT_RUN)

    def test_a_call_that_was_cut_off_is_charged_its_whole_allowance(self) -> None:
        self.assertEqual((g.CUT_OFF_CALL.tokens, g.CUT_OFF_CALL.nanos, g.CUT_OFF_CALL.measured), (g.CHUNK_TOKENS, g.CHUNK_NANOS, False),
                         "the charge is exactly what was reserved")
        ledger = self.open_ledger(g.PILOT_RUN)
        self.assertTrue(ledger.open_call() and ledger.open_call())
        ledger.close_call(g.Usage(10, 0, 20))
        resumed = self.open_ledger(g.PILOT_RUN)
        self.assertEqual((resumed.spent, resumed.in_flight), (g.Usage(10, 0, 20).plus(g.CUT_OFF_CALL), 0))
        self.assertEqual(self.open_ledger(g.PILOT_RUN).spent, resumed.spent, "the charge was made twice")

    def test_a_part_of_the_tokens_does_not_lower_the_charge_of_a_cut_off_call(self) -> None:
        for seen, charge in ((None, g.CUT_OFF_CALL), (g.Usage(100, 40, 7), g.CUT_OFF_CALL), (g.Usage(25_000, 0, 10_000), g.CUT_OFF_CALL),
                             (g.Usage(30_000, 0, 9_000), g.Usage(30_000, 0, 10_000, False)), (g.Usage(0, 0, 15_001), g.Usage(25_000, 0, 15_001, False)),
                             (g.Usage(0, 36_000, 0), g.Usage(25_000, 36_000, 10_000, False))):
            self.assertEqual(g.cut_off_usage(seen), charge)
            self.assertTrue(charge.tokens >= 35_000 and charge.nanos >= 150_000_000, seen)

    def test_counts_that_are_unsound_open_no_call(self) -> None:
        for spent in (g.Usage(-1), g.Usage(0, -1), g.Usage(0, 0, -1), g.Usage(True), g.Usage(1.0), g.Usage(measured=1)):
            self.assertFalse(g.may_start_call(spent, 0, 0, g.PILOT_RUN), spent)
        self.assertFalse(g.may_start_call(g.Usage(), 0, True, g.PILOT_RUN))

    def test_one_process_holds_a_run(self) -> None:
        self.open_ledger(g.PILOT_RUN).save()
        path = self.root / "run.json"
        script = ("import sys\nfrom generators.v2 import kimi_author as ka, kimi_guards as g\n"
                  "try:\n    ka.RunLedger(sys.argv[1], g.PILOT_RUN)\nexcept ka.AuthoringError as exc:\n    print(exc)\nelse:\n    print('opened')\n")
        def other() -> str:
            return subprocess.run([sys.executable, "-c", script, str(path)], capture_output=True, text=True, cwd=ka.REPO_ROOT, check=True).stdout
        self.assertIn("Another process holds this run", other())
        with self.assertRaisesRegex(ka.AuthoringError, "Another process"):
            ka.RunLedger(path, g.PILOT_RUN)
        self.ledger.close()
        self.assertEqual(other().strip(), "opened")
        with self.assertRaisesRegex(ka.AuthoringError, "closed"):
            self.ledger.open_call()

    def test_a_call_that_could_not_be_written_down_does_not_start(self) -> None:
        ledger = self.open_ledger(g.PILOT_RUN)
        with mock.patch.object(os, "replace", side_effect=OSError("the disk is full")), self.assertRaises(OSError):
            ledger.open_call()
        self.assertEqual(ledger.in_flight, 0)
        self.assertTrue(ledger.open_call())

    def test_no_call_starts_after_a_stop(self) -> None:
        """A stop that comes between the check and the reservation of another worker still counts."""
        author = self.author(Script(good))
        opened, stop = author.ledger.open_call, threading.Event()
        def slow() -> bool:
            halting = threading.Thread(target=lambda: (author.caller.halt(ka.REFUSED), stop.set()))
            halting.start()
            self.addCleanup(halting.join)
            self.assertFalse(stop.wait(0.2), "the run stopped while a call was being reserved")
            return opened()
        with mock.patch.object(author.ledger, "open_call", slow):
            self.assertTrue(author.caller._reserve())
        self.assertTrue(stop.wait(5))
        self.assertFalse(author.caller._reserve())
        self.assertEqual(author.ledger.in_flight, 1)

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

    def test_a_transient_failure_that_stays_stops_the_run(self) -> None:
        docs = [brief(f"ART-{n:02d}") for n in range(9)]
        script = Script(failure(g.TRANSIENT, "socket closed"))
        with mock.patch.object(g, "ASSUMED_THINKING_TOKENS", 100):  # so that five failed calls stay inside the allowance of a chunk
            report = self.author(script, workers=1).run(docs)
        self.assertEqual((report.status, len(script.prompts), self.waits, len(report.missing)), (ka.RESUME_LATER, 5, [15.0, 30.0, 60.0, 120.0], 9))

    def test_five_failures_in_a_row_stop_the_run_also_when_each_chunk_runs_out_first(self) -> None:
        docs = [brief(f"ART-{n:02d}") for n in range(12)]
        script = Script(failure(g.TRANSIENT, "socket closed"))
        report = self.author(script, workers=1).run(docs)
        self.assertEqual((report.status, len(script.prompts), self.waits), (ka.RESUME_LATER, 5, [15.0, 15.0]))
        down = failure(g.TRANSIENT, "socket closed")
        self.root = self.root / "answered"
        script = Script(down, down, down, down, good, down, good)
        report = self.author(script, workers=1).run(docs)
        self.assertEqual((report.status, len(script.prompts)), (ka.INCOMPLETE, 7), "an answer starts the count again")

    def test_five_paid_refusals_in_a_row_stop_the_run_too(self) -> None:
        docs = [brief(f"ART-{n:02d}") for n in range(24)]
        script = Script(ka.CallResult(failure=g.RATE_LIMITED, message="429", ran=True))
        report = self.author(script, workers=1).run(docs)
        self.assertEqual((report.status, len(script.prompts), report.spent.nanos), (ka.RESUME_LATER, 5, 5 * g.CUT_OFF_CALL.nanos))

    def test_a_refusal_is_not_hidden_by_an_earlier_stop(self) -> None:
        for first, second, kept in ((ka.RESUME_LATER, ka.REFUSED, ka.REFUSED), (ka.REFUSED, ka.RESUME_LATER, ka.REFUSED),
                                    (ka.CAP_REACHED, ka.RESUME_LATER, ka.CAP_REACHED)):
            caller = self.author(Script(good)).caller
            caller.halt(first)
            caller.halt(second)
            self.assertEqual(caller.stopped, kept, (first, second))

    def test_a_wrong_model_after_five_failures_is_a_refusal(self) -> None:
        docs = [brief(f"ART-{n:02d}") for n in range(24)]
        down, paid = failure(g.TRANSIENT, "socket closed"), ka.CallResult(failure=g.RATE_LIMITED, message="429", ran=True)
        for number, (before, last) in enumerate(((down, answered("{}", resolved_model_id="k3")), (paid, answered("{}", effort="max")),
                                                 (down, failure(g.FATAL, "401")))):
            self.root = self.root / str(number)
            script = Script(before, before, before, before, last)
            report = self.author(script, workers=1).run(docs)
            self.assertEqual((report.status, report.exit_code, len(script.prompts)), (ka.REFUSED, 5, 5), number)
        caller = self.author(Script(failure(g.FATAL, "401"))).caller
        caller._failed_in_a_row = 5  # another worker saw the fifth failure while this call was open
        caller.call("x", ka.ChunkReport("late"))
        self.assertEqual(caller.stopped, ka.REFUSED)

    def test_a_failure_before_the_answer_says_nothing_about_the_author(self) -> None:
        for number, kind in enumerate((g.RATE_LIMITED, g.TRANSIENT)):
            self.root = self.root / str(number)
            script = Script(ka.CallResult(failure=kind, message="429", effort="high"), good)
            report = self.author(script).run([brief()])
            self.assertEqual((report.status, report.chunks[0].answers), (ka.COMPLETE, [("high", "k3.1-pro")]), kind)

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
                                    ("HTTP 402: quota", False, g.FATAL), ("Payment Required", False, g.FATAL), ("insufficient balance", False, g.FATAL),
                                    ("not enough credits", False, g.FATAL), ("an API key is required", False, g.FATAL),
                                    ("401 Unauthorized", False, g.FATAL), ("model kimi-code/x not found", False, g.FATAL),
                                    ("connection reset", False, g.TRANSIENT), ("", False, g.TRANSIENT), ("quota", True, g.TRANSIENT)):
            self.assertEqual(g.failure_class(message, late), kind, message)
        self.assertEqual([g.retry_after_seconds(text) for text in ("Retry-After: 12", '"retry_after": 3', "retry after 2.5", "429")],
                         [12.0, None, 2.5, None])

    def test_a_wrong_answer_gets_three_attempts_and_the_last_one_alone(self) -> None:
        bad = narrative(summary="Lot LOT-44 holds 64,300 bbl in TK-301 and shows 8.4 ppm sulfur.")
        cheap = g.Usage(500, 0, 500)
        def answer(prompt: str) -> ka.CallResult:
            return answered({name: bad if name != "ART-01" else narrative() for name in ids_in(prompt)}, cheap)
        script = Script(answer)
        report = self.author(script).run([brief("ART-01"), brief("ART-02"), brief("ART-03")])
        self.assertEqual([ids_in(prompt) for prompt in script.prompts],
                         [["ART-01", "ART-02", "ART-03"], ["ART-02", "ART-03"], ["ART-02"], ["ART-03"]])
        self.assertEqual((report.status, report.exit_code, sorted(report.missing)), (ka.INCOMPLETE, 4, ["ART-02", "ART-03"]))
        self.assertIn("the number 64300 is not in the brief", report.missing["ART-02"])
        self.assertIn("64300", script.prompts[1])
        self.assertEqual(self.waits, [], "a content failure needs no wait")

    def test_a_chunk_past_its_allowance_makes_no_further_call(self) -> None:
        script = Script(answered("no json here", g.Usage(0, 0, 15_000)))
        report = self.author(script).run([brief()])
        self.assertEqual((len(script.prompts), report.chunks[0].stopped, report.chunks[0].warned),
                         (1, "the chunk used its allowance", True))

    def test_a_wave_holds_forty_chunks_and_a_stop_ends_the_run(self) -> None:
        docs = [brief(f"ART-{n:03d}") for n in range(123)]
        cheap = lambda prompt: answered(good(prompt).text, g.Usage(1, 0, 1))  # noqa: E731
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

    def test_a_number_is_read_with_its_sign_and_its_whole_form(self) -> None:
        for text, numbers in (("-8.0 C", ["-8"]), ("(+8.0)", ["8"]), ("minus 8", ["-8"]), ("-$5", ["-5"]), (".5", ["0.5"]), ("8.4e1", ["84"]),
                              ("1,2", ["1", "2"]), ("64,200 bbl", ["64200"]), ("12,3456", ["12", "3456"]), ("5-10", ["5", "10"]),
                              ("TK-301 and LOT_44", []), ("Unit 5A", ["5"]), ("2028-04-01T05:30:00.000000Z", ["2028", "4", "1", "5", "30", "0"]),
                              ("1e-05", ["0.00001"]), ("-8.4e-06 of it", ["-0.0000084"]), ("8.5-PPM", ["8.5"]), ("8.4ppm", ["8.4"]), ("180,000-bbl", ["180000"]),
                              ("5-64,200", ["5", "64200"]), ("minus  8", ["-8"]), ("minus\n8", ["-8"]), ("negative $5", ["-5"]), ("\u22128", ["-8"]),
                              ("a 5-7-day hold", ["5", "7"]), ("_8.5_", ["8.5"]), ("08:30", ["8", "30"]), ("510.P-0412", []), ("version 1.2.3", []),
                              ("_-8.5_", ["-8.5"]), ("_-$5_", ["-5"]), ("_minus 8.4_", ["-8.4"]), ("__Negative $5__", ["-5"]), ("minus **8.4**", ["-8.4"]),
                              ("-_8.4_", ["-8.4"]), ("negative (8.4)", ["-8.4"]), ("- 8.4 ppm", ["8.4"]), ("It is negative. 8.4 ppm", ["8.4"]), ("a_minus 8", ["8"]), ("negative margin of 5", ["5"]), ("2028-04-01T05:30:07.987654Z", ["2028", "4", "1", "5", "30", "7.987654"])):
            self.assertEqual(an.numbers_in(text), {Decimal(number) for number in numbers}, text)

    def test_every_digit_is_read_as_a_number_or_as_part_of_an_identifier(self) -> None:
        draw = random.Random(269)
        pieces = ["0", "5", "42", "301", ".", ",", "-", "_", " ", "e", "E", "A", "ppm", "TK", "$", "%", ")", "+", "minus ", "\n", "2028-04-01", "T05:30Z", "T05:30:07.25Z"]
        for _ in range(20_000):
            text = "".join(draw.choice(pieces) for _ in range(draw.randint(1, 9)))
            read = list(an._TOKEN.finditer(text))
            self.assertEqual(sum(len(re.findall("[0-9]", token[0])) for token in read), len(re.findall("[0-9]", text)), repr(text))
            for token in read:
                if re.search("[0-9]", token[0]):
                    self.assertTrue(an.numbers_in(token[0]) or an.identifiers_in(token[0]), repr((text, token[0])))
        for _ in range(5_000):
            value = draw.choice((-1, 1)) * round(draw.random() * 10 ** draw.randint(-9, 9), draw.randint(0, 12))
            for text in (str(value), f"It is {value} ppm.", f"({value})"):
                self.assertEqual({number + 0 for number in an.numbers_in(text)}, {Decimal(str(value)) + 0}, text)

    def test_a_sign_is_read_through_any_mark_around_it(self) -> None:
        marks = ("", "_", "*", "**", "__", "`", "(", "[", '"', "'", "~", "$")
        for before, sign, between, number in itertools.product(marks, ("-", "minus ", "Minus ", "NEGATIVE\n", "negative  "), marks, ("8.4", "64,200", ".5", "8.4e-06", "5A")):
            text = f"It is {before}{sign}{between}{number} there."
            self.assertTrue(all(value < 0 for value in an.numbers_in(text)) and an.numbers_in(text), text)
            self.assertTrue(all(value > 0 for value in an.numbers_in(text.replace(sign, "", 1))), text)

    def test_a_changed_digit_changes_what_is_read(self) -> None:
        for text in ("2028-04-01T05:30:07.987654Z", "It is -64,200.25 bbl.", "8.4e-06", "Unit 5A", "TK-301", "510-P-0412", "_-8.5_", "1.2.3", "5-10-7 days", "8.5-PPM"):
            for place, mark in enumerate(text):
                if mark.isdigit():
                    changed = text[:place] + str((int(mark) + 1) % 10) + text[place + 1:]
                    self.assertNotEqual(an.tokens(changed), an.tokens(text), changed)

    def test_minus_before_a_word_stays_a_word(self) -> None:
        for text, value, sound in (("The unit shows positive margin.", "negative margin", False), ("The unit shows negative margin.", "negative margin", True),
                                   ("The pressure is negative today.", "negative", True), ("It is under negative pressure.", "NEGATIVE_PRESSURE", True),
                                   ("It is under pressure.", "NEGATIVE_PRESSURE", False), ("Line TK-301 is open.", "minus TK-301", False),
                                   ("It is _-5.0_ C.", "5.0 C", False), ("It is _-5.0_ C.", "-5.0 C", True),
                                   ("Logged 2028-04-01T05:00:00.987654Z.", "2028-04-01T05:00:00.250000Z", False),
                                   ("Logged 2028-04-01T05:00:00.250000Z.", "2028-04-01T05:00:00.250000Z", True)):
            self.assertEqual(an._states(text, value), sound, (text, value))
        found = ka.narrative_problems(brief(), narrative(bullet_points=["Logged at 2028-04-01T05:00:00.987654Z.", "Hold."]))
        self.assertEqual(found, ["the number 0.987654 is not in the brief"])
        self.assertEqual(ka.narrative_problems(brief(), narrative(bullet_points=["Sulfur is (-8.4) ppm.", "Hold."])), ["the number -8.4 is not in the brief"])

    def test_no_field_reads_on_into_the_next(self) -> None:
        doc = brief()
        doc["knowledge_state"]["structured_facts"].update(cloud_point="-5.0 C", trend="negative", zone=5)
        for key, points, sound in (("cloud_point", ["The pressure is negative", "5.0 C at the outlet"], False), ("cloud_point", ["It is negative 5.0 C.", "Hold."], True),
                                   ("status", ["Review product quality", "Hold the shipment"], False), ("trend", ["The margin is negative", "8.4 ppm sulfur"], True)):
            doc["validation_guards"]["required_fact_keys"] = [key]
            self.assertEqual(f"the fact {key} is not cited as given" not in ka.narrative_problems(doc, narrative(bullet_points=points)), sound, points)
        self.assertEqual(ka.narrative_problems(doc, narrative(bullet_points=["The margin is negative", "8.4 ppm sulfur"])), [])
        doc["knowledge_state"]["structured_facts"].update(route="TK-301 | TERM-01", cell="| 8.4 |")
        for key, points, sound in (("route", ["Check TK-301", "TERM-01 is open"], False), ("route", ["Take TK-301 | TERM-01.", "Hold."], True),
                                   ("cell", ["8.4", "Hold."], False), ("cell", ["Read | 8.4 | there.", "Hold."], True)):
            doc["validation_guards"]["required_fact_keys"] = [key]
            self.assertEqual(f"the fact {key} is not cited as given" not in ka.narrative_problems(doc, narrative(bullet_points=points)), sound, points)

    def test_a_document_is_plain_text(self) -> None:
        for text in ("The **lot** is on hold.", "The _lot_ is on hold.", "The `lot` is on hold.", "The <b>lot</b> is on hold.", "| Lot | Hold |", "The ~~lot~~ is on hold.",
                     "The lot\\_id is on hold.", "The [lot] is on hold.", "The lot {x} is on hold.", "The lot__id is on hold.", "The lot -> hold."):
            self.assertEqual(ka.narrative_problems(brief(), narrative(bullet_points=[text, "Hold."])), [NOT_PLAIN], text)
        doc = brief()
        doc["knowledge_state"]["structured_facts"].update(limit="< 15 ppm", route="TK-101H -> TK-102", tag="FI_5101")
        for text, sound in (("Keep it < 15 ppm.", True), ("Move it TK-101H -> TK-102.", True), ("Read FI_5101 now.", True), ("Read _FI_5101_ now.", False), ("Keep it * 15 ppm.", False)):
            self.assertEqual(ka.narrative_problems(doc, narrative(bullet_points=[text, "Hold."])), [] if sound else [NOT_PLAIN], text)
        self.assertIn("without Markdown, HTML", ka.build_prompt([brief()]))

    def test_no_mark_hides_a_future_token(self) -> None:
        for token, text in (("Actual Realized Margin", "The **Actual** Realized Margin improved."), ("restated release", "The *restated* release arrived."),
                            ("max_distillate", "Switch to **max**-distillate mode."), ("QUALITY_HOLD", "The lot is in *quality* hold."), ("QUALITY_HOLD", "It is in QUALITY\\_HOLD."),
                            ("99.2% OTIF", "We reached 99.2 % `OTIF`."), ("max_distillate", "Use max<b>_dis</b>tillate."), ("Actual Realized Margin", "Actual (Realized) \"Margin\""),
                            ("Actual Realized Margin", "| Actual | Realized Margin |"), ("64,200 bbl released", "The 64200 bbl released today."), ("5721", "It is 5,721 now.")):
            doc = brief()
            doc["validation_guards"]["forbidden_future_tokens"] = ["LATER", token]
            self.assertIn("it holds future token 2", an.leaks([text], doc), text)
            self.assertIn("it holds future token 2", ka.narrative_problems(doc, narrative(bullet_points=[text, "Hold."])), text)
            doc["knowledge_state"]["stale_or_disputed_note"] = text
            self.assertIn("it holds future token 2", an.brief_problems(doc), text)
            self.assertEqual(an.leaks(["The actual margin is on hold | realized margin, max 99.3 distillate."], doc), [], token)
        doc = brief()
        doc["validation_guards"]["forbidden_future_tokens"] = ["Actual Realized Margin", "TK-301 | TERM-01"]
        for fields in (["Sulfur is Actual < 8.4", "Tank TK-301 -> Realized Margin"], ["Actual < 8.4 and 9 > Realized Margin"], ["Check TK-301", "TERM-01 is open"], ["Actual", "Realized Margin"]):
            self.assertEqual(an.leaks(fields, doc), [], fields)
        self.assertEqual(an.leaks(["Take TK-301 | TERM-01."], doc), ["it holds future token 2"])
        author = self.author(good)
        header = author.header(brief(), "k3.1-pro")
        for text in ("See _hidden__truth.", "See <b>hidden</b>_truth.", "In pearland\u2014petroleum\u2014hidden.", "See _pearland_-petroleum-hidden.", "See evaluation/<b>hidden</b>/.",
                     "The hidden\\_truth is out."):
            self.assertIn(an.HIDDEN_MARKER, ka.narrative_problems(brief(), narrative(bullet_points=[text, "Hold."])), text)
            with self.assertRaisesRegex(ka.AuthoringError, "hidden marker", msg=text):
                author.store.write("ART-01", header, narrative(bullet_points=[text, "Hold."]), "2026-12-25T00:00:00Z")
        for text in ("The hidden\\_truth is out.", "See **hidden**_truth.", "In pearland\u2011petroleum\u2013hidden."):
            self.assertIn(an.HIDDEN_MARKER, an.leaks([text], brief()), text)

    def test_another_form_of_a_number_does_not_pass(self) -> None:
        for text in ("Sulfur is -8.4 ppm.", "Sulfur is minus 8.4 ppm.", "Sulfur is .5 ppm.", "Sulfur is 8.4e1 ppm.", "Read 8.4,71.6 there.",
                     "Sulfur is \uff18.\uff14 ppm.", "Sulfur is \u00bd ppm.", "It is \u2011\u200b8.4 ppm."):
            self.assertTrue(ka.narrative_problems(brief(), narrative(bullet_points=[text, "Hold."])), text)
        small = brief()
        small["knowledge_state"]["structured_facts"]["fraction"] = 8.4e-06
        small["validation_guards"]["required_fact_keys"] = ["fraction"]
        for text, sound in (("It is 8.4e-06.", True), ("It is 0.0000084.", True), ("It is 8.0.", False), ("It is low.", False)):
            self.assertEqual(ka.narrative_problems(small, narrative(bullet_points=[text, "Hold."])) == [], sound, text)
        cold = brief()
        cold["knowledge_state"]["structured_facts"]["cloud_point_c"] = -8.0
        cold["validation_guards"]["required_fact_keys"] = ["cloud_point_c"]
        for text, sound in (("The cloud point is -8.0 C.", True), ("The cloud point is 8.0 C.", False), ("The cloud point is +8.0 C.", False)):
            self.assertEqual(ka.narrative_problems(cold, narrative(bullet_points=[text, "Hold."])) == [], sound, text)

    def test_an_identifier_that_is_not_in_the_brief_is_refused(self) -> None:
        found = ka.narrative_problems(brief(), narrative(bullet_points=["Pump K-201 stands still.", "The TK-301-level is fine."]))
        self.assertEqual(found, ["the identifier k-201 is not in the brief"])
        found = ka.narrative_problems(brief(), narrative(bullet_points=["Wait 44 hours.", "Hold."]))
        self.assertEqual(found, ["the number 44 is not in the brief"], "the digits of LOT-44 are no number of the brief")

    def test_a_tag_that_starts_with_digits_or_has_dots_is_an_identifier(self) -> None:
        for text, names in (("510-P-0412 runs", {"510-p-0412"}), ("pump 1-K-05", {"1-k-05"}), ("REFA.DHT.FI_5101.PV reads", {"refa.dht.fi_5101.pv"}),
                            ("See TK-301. Hold.", {"tk-301"}), ("a 24-hour hold", set()), ("the TK-301-related work", {"tk-301"}),
                            ("LOT-2028-04-01", {"lot-2028-04-01"}), ("5-10 days", set()), ("5A.FI_5101.PV", {"5a.fi_5101.pv"}), ("Unit 5A", {"5a"}),
                            ("510.FI_5101.PV", {"510.fi_5101.pv"}), ("FI_5101_val", {"fi_5101_val"}), ("TK-301_bypass", {"tk-301_bypass"}),
                            ("2028-04-01-A", {"2028-04-01-a"}), ("8.5-PPM", set()), ("8.4ppm", set())):
            self.assertEqual(an.identifiers_in(text), names, text)
        self.assertEqual((an.numbers_in("a 24-hour hold"), an.numbers_in("510-P-0412")), ({Decimal(24)}, set()))
        doc = brief()
        doc["entity_refs"] += ["510-P-0412", "REFA.DHT.FI_5101.PV", "Unit 5A"]
        for text, sound in (("Pump 510-P-0412 runs.", True), ("Pump 510-K-0412 runs.", False), ("Pump 1-K-05 runs.", False), ("Wait 412 hours.", False),
                            ("Tag REFA.DHT.FI_5101.PV is steady.", True), ("Tag FI_5101.PV is steady.", True), ("Tag FI_5101 is steady.", True),
                            ("Tag 4B.FI_5101.PV is steady.", False), ("Tag FI_5101_val is steady.", False), ("The TK-301_bypass is open.", False),
                            ("Unit 5A runs.", True), ("Unit 4B runs.", False), ("Tag REFA.HCU.FI_5101.PV is steady.", False), ("Tag REFA.DHT.FI_5101.SP is steady.", False)):
            self.assertEqual(ka.narrative_problems(doc, narrative(bullet_points=[text, "Hold."])) == [], sound, text)

    def test_a_text_fact_keeps_its_sign(self) -> None:
        for value, text, sound in (("-5.0 C", "It is -5.0 C.", True), ("-5.0 C", "It is minus 5.0 C.", True), ("-5.0 C", "It is 5.0 C.", False),
                                   ("-5.0 C", "It is +5.0 C.", False), ("5.0 C", "It is -5.0 C.", False), ("5.0 C", "It is 5.0 C.", True),
                                   ("5.0 C", "It is negative  5.0 C.", False), ("5 C", "It fell 2.5 C.", False), ("200 bbl", "It holds 64,200 bbl.", False),
                                   ("8", "It is 8.4.", False), ("5 C", "See TK-5 C.", False), ("5 C", "It is 5-C cold.", True), ("200 bbl", "It holds 200 bbl.", True)):
            doc = brief()
            doc["knowledge_state"]["structured_facts"].update(cloud_point=value)
            doc["validation_guards"]["required_fact_keys"] = ["cloud_point"]
            found = ka.narrative_problems(doc, narrative(bullet_points=[text, "Hold."]))
            self.assertEqual("the fact cloud_point is not cited as given" not in found, sound, (value, text))

    def test_text_facts_are_cited_as_given(self) -> None:
        for key, text, sound in (("status", "It is on QUALITY_HOLD.", True), ("status", "It is on quality hold.", True), ("status", "It is on RELEASE.", False),
                                 ("lot_id", "See above.", True)):
            doc = brief()
            doc["validation_guards"]["required_fact_keys"] = [key]
            self.assertEqual(ka.narrative_problems(doc, narrative(bullet_points=[text, "Hold."])),
                             [] if sound else [f"the fact {key} is not cited as given"], text)
        doc = brief()
        doc["validation_guards"]["required_fact_keys"] = ["lot_id"]
        doc["knowledge_state"]["structured_facts"]["count"] = 44
        lost = narrative(summary="The lot in TK-301 shows 8.4 ppm sulfur after 44 samples.")
        self.assertEqual(ka.narrative_problems(doc, lost), ["the fact lot_id is not cited as given"])

    def test_an_answer_of_another_shape_is_refused(self) -> None:
        turn = {"speaker_role": "A", "speaker_name": "B", "offset_min": 0, "text": "Hold."}
        for change in ({"body_paragraphs": "ab"}, {"bullet_points": "two"}, {"bullet_points": ["one"]}, {"bullet_points": ["Hold.", 3]},
                       {"bullet_points": ["Hold.", " "]}, {"summary": "short"}, {"summary": None}, {"open_questions_or_uncertainties": []},
                       {"dialogue_or_thread": {}}, {"dialogue_or_thread": ["Hold."]}, {"dialogue_or_thread": [{**turn, "offset_min": "0"}]},
                       {"dialogue_or_thread": [{**turn, "offset_min": -1}]}, {"dialogue_or_thread": [{**turn, "note": "x"}]}, {"extra": "It is 99."}):
            self.assertEqual(len(ka.narrative_problems(brief(), narrative(**change))), 1, change)
        for given in (None, [], "text", {}):
            self.assertEqual(ka.read_narrative(brief(), given)[1], ["it does not have exactly the five fields"])
        self.assertEqual(ka.narrative_problems(brief(file_format="eml"), narrative(dialogue_or_thread=[turn])),
                         ["dialogue_or_thread needs 2 or more turns"])
        split = answered({"ART-01": narrative(body_paragraphs="ab")}, g.Usage(1, 0, 1))
        self.assertEqual(self.author(Script(split)).run([brief()]).narratives, {}, "a text is not read as a list of letters")

    def test_the_answer_gets_plain_punctuation(self) -> None:
        given = narrative(bullet_points=["The lot\u2019s sulfur is 8.4\u00a0ppm \u2014 hold it.", "Hold\u2026"])
        text, problems = ka.read_narrative(brief(), given)
        self.assertEqual((text["bullet_points"], problems), (["The lot's sulfur is 8.4 ppm  -  hold it.", "Hold..."], []))
        self.assertEqual(ka.narrative_problems(brief(), given), [NOT_PLAIN])

    def test_a_fact_to_cite_must_be_cited(self) -> None:
        found = ka.narrative_problems(brief(), narrative(summary="Lot LOT-44 stays on hold in tank TK-301 for now."))
        self.assertEqual(found, ["the fact sulfur_ppm is not cited as given"])

    def test_what_came_after_the_cutoff_is_refused(self) -> None:
        for text, problem in (("See release-77.", "it holds future token 1"), ("See RELEASE 77.", "it holds future token 1"),
                              ("It later read 9.75 ppm.", "it holds future number 1"), ("It later read -9.750 ppm.", "it holds future number 1")):
            found = ka.narrative_problems(brief(), narrative(bullet_points=[text, "Hold."]))
            self.assertIn(problem, found)
            self.assertFalse(any("77" in item or "9.75" in item for item in found), "the message repeats what it refuses")
        self.assertEqual(ka.narrative_problems(brief(), narrative(bullet_points=["Wait 77 hours.", "Hold."])), ["it states something that is not in the brief"])
        spoken = narrative(dialogue_or_thread=[{"speaker_role": "A", "speaker_name": "B", "offset_min": 0, "text": "RELEASE-77 is out"}])
        self.assertIn("it holds future token 1", ka.narrative_problems(brief(), spoken))

    def test_no_retry_note_or_report_repeats_what_the_author_may_not_know(self) -> None:
        """Also not what another document of the same chunk may not know."""
        sibling = brief("ART-02")
        sibling["validation_guards"].update(forbidden_future_numbers=[3.25], forbidden_future_tokens=["PERMIT-9"])
        wrong = narrative(bullet_points=["RELEASE-77 came and 9.75 ppm was read.", "The scoring_key says 3.25 and PERMIT-9."])
        script = Script(lambda prompt: answered({name: wrong for name in ids_in(prompt)}, g.Usage(1, 0, 1)))
        report = self.author(script).run([brief(), sibling])
        self.assertEqual((report.status, len(script.prompts)), (ka.INCOMPLETE, 4))
        notes = report.chunks[0].corrective_notes
        told = "\n".join([*script.prompts, *notes])
        for secret in ("RELEASE-77", "release-77", "9.75", "scoring_key", "3.25", "PERMIT-9", "permit-9"):
            self.assertNotIn(secret, told)
        self.assertIn("CORRECT THIS", script.prompts[1])
        self.assertIn("it states something that is not in the brief", notes[0])
        for secret in ("RELEASE-77", "release-77", "9.75", "scoring_key", "3.25", "PERMIT-9", "permit-9"):
            self.assertNotIn(secret, repr((report.missing, report.chunks)))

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
        for rules in ({"required_fact_keys": ["on_hold"]}, {"required_fact_keys": ["tags"]}, {"forbidden_future_tokens": [""]}, {"forbidden_future_tokens": ["*|*"]}, {"forbidden_future_tokens": [77]},
                      {"forbidden_future_numbers": ["soon"]}, {"forbidden_future_numbers": [float("nan")]}):
            doc = brief()
            doc["knowledge_state"]["structured_facts"].update(on_hold=True, tags=["a"])
            doc["validation_guards"].update(rules)
            leaks.append(doc)
        for note in ("RELEASE\u201377 comes tomorrow", "RELEASE\u201177 comes tomorrow", "RELE\u200bASE-77 comes tomorrow", "Hold the\u200b lot"):
            leaks.append(brief())
            leaks[-1]["knowledge_state"]["stale_or_disputed_note"] = note
        odd = brief()
        odd["knowledge_state"]["table_rows"].append({"level": "\u00bd"})
        for value in (float("nan"), float("inf")):
            leaks.append(brief())
            leaks[-1]["knowledge_state"]["table_rows"].append({"level": value})
        leaks += [odd, {**brief(), "artifact_id": "../x"}, {**brief(), "batch_key": "after RELEASE-77"}, {**brief(), "batch_key": 9.75}]
        leaks += [{key: value for key, value in brief().items() if key != name} for name in ("title", "batch_key")]
        for doc in leaks:
            script = Script(good)
            report = self.author(script).run([doc])
            self.assertEqual((report.status, report.exit_code, script.prompts), (ka.REFUSED, 5, []), doc["artifact_id"])
        script = Script(good)
        self.assertEqual((self.author(script).run([brief(), brief()]).status, script.prompts), (ka.REFUSED, []))

    def test_the_guards_are_not_in_the_prompt(self) -> None:
        prompt = ka.build_prompt([brief(batch="the batch")])
        for secret in ("RELEASE-77", "9.75", "forbidden_future", "validation_guards", "the batch"):
            self.assertNotIn(secret, prompt)

    def test_no_prompt_mixes_two_cutoffs(self) -> None:
        script = Script(good)
        later = "2028-04-02T05:00:00.000000Z"
        self.author(script).run([brief("ART-01"), brief("ART-02", cutoff=later), brief("ART-03", batch="B2")])
        self.assertEqual(sorted(ids_in(prompt) for prompt in script.prompts), [["ART-01"], ["ART-02"], ["ART-03"]])

    def test_thinking_text_in_an_answer_is_refused(self) -> None:
        thought = "The analyst would not know the retest result yet, so I leave that value out of the memo."
        leaky = {"ART-01": narrative(bullet_points=[thought, "Hold."])}
        report = self.author(Script(answered(leaky, g.Usage(1, 0, 1), reasoning=thought))).run([brief()])
        self.assertEqual((report.status, report.narratives), (ka.INCOMPLETE, {}))
        self.assertEqual(report.reasoning_leaks, 3)
        self.assertFalse(ka.reasoning_leaks("The lot stays on hold.", thought))
        for text in (f"Summary. {thought}", "<think>x</think>", '{"reasoning_content": "x"}'):
            self.assertTrue(ka.reasoning_leaks(text, thought), text)

    def test_thinking_text_is_found_behind_escapes_in_short_lines_and_by_the_words_of_the_prompt(self) -> None:
        quoted = 'The analyst says "hold the lot" and does not know the retest result at this time.'
        short = "I should not name the retest."
        for thought in (quoted, short):
            self.assertTrue(ka.reasoning_leaks(json.dumps({"ART-01": narrative(bullet_points=[thought, "Hold."])}), f"First. {thought}\nNext."), thought)
        self.assertFalse(ka.reasoning_leaks(json.dumps({"ART-01": narrative()}), "Keep the lot on hold.\nI should be brief."),
                         "a short draft of the document itself is no thinking")
        for text in ("The as_of_cutoff_utc is near.", "See facts_to_cite.", "<think>hold</think>", "See _facts_to_cite_.", "See __structured_facts__ here.",
                     "The *_as_of_cutoff_utc_* is near.", "See facts\\_to\\_cite.", "See `artifact_id`.",
                     "See **facts**_to_cite.", "See **reasoning**_content.", "See facts<b>_to_cite</b>.", "\\<think\\>hold\\</think\\>"):
            self.assertIn(ka.THINKING, ka.narrative_problems(brief(), narrative(bullet_points=[text, "Hold."])), text)
        for thought, text in (("_I should hold the lot._", "Next, _I should hold the lot._"), ("I **should** hold the lot.", "I should hold the lot."),
                              ("Return _json_ for the lot.", "Return json for the lot."), (short, "I should *not* name the retest."),
                              (short, "I should not <b>name</b> the retest."), ("I should report 64200 bbl in the memo.", "I should report 64,200 bbl in the memo."),
                              ("I should hold the lot, so no sale.", "I should hold the lot | so no sale.")):
            self.assertTrue(ka.reasoning_leaks(json.dumps({"ART-01": narrative(bullet_points=[text, "Hold."])}), thought), text)
        self.assertFalse(ka.reasoning_leaks(json.dumps({"ART-01": narrative()}), "-" * 70 + "\n" + "| " * 40), "a line without words is no thinking")
        self.assertFalse(ka.reasoning_leaks(json.dumps({"ART-01": narrative(bullet_points=["Hold the lot.", "Wait."])}), "Hold the lot " + "-" * 70), "a few words between marks are no thinking")

    def test_the_kind_of_thinking_is_told_without_its_text(self) -> None:
        thought = "I should keep the second result out of this memo."
        leaky = {"ART-01": narrative(bullet_points=[thought, "<think>Hold.</think>"])}
        report = self.author(Script(answered({"ART-01": narrative(bullet_points=[thought, "Hold."])}, g.Usage(1, 0, 1), reasoning=thought), good)).run([brief()])
        kinds = [kind for chunk in report.chunks for kind in chunk.leak_kinds]
        self.assertEqual(kinds, ["a copied line of 49 characters, with a word of planning, without a quotation mark"])
        self.assertEqual(ka.reasoning_leaks(json.dumps(leaky), thought), ["a mark of thinking or a field of the prompt"])

    def leaks_of(self, thinking: str, *copied: str) -> list[str]:
        """Return what is found when an answer holds the copied texts and the model thought the given line."""
        return ka.reasoning_leaks(json.dumps({"ART-01": narrative(bullet_points=[*copied, "Hold."])}), thinking)

    def test_a_quoted_draft_of_the_document_is_no_thinking(self) -> None:
        plain = "I will keep the lot on hold until the laboratory reports the second result to the shift."
        nested = 'The laboratory marked the first result as "not final" and kept the lot on hold for the whole shift.'
        for draft in (plain, nested, f"{plain} {nested}"):
            for line in (f'"{draft}"', f'- "{draft}"', f'Bullet 1: "{draft}"', f'Marcus: "Understood. {draft} Thanks."', f"\u201c{draft}\u201d",
                         f'1. "{draft}"', f'"{draft}" "Hold."', f'"text": "{draft}",'):
                self.assertEqual(self.leaks_of(line, draft), [], line)
        self.assertTrue(self.leaks_of(plain, plain), "a line without quotation marks is no draft")

    def test_a_draft_after_the_name_of_its_field_is_no_thinking(self) -> None:
        draft = "The laboratory marked the first result as final and kept the lot on hold for the whole shift."
        answer = json.dumps({"ART-01": narrative(summary=draft)})
        for line in (f'summary: "{draft}"', f'- **summary**: "{draft}"'):
            self.assertEqual(ka.reasoning_leaks(answer, line), [], line)
        said = f'So the summary: "{draft}"'
        self.assertTrue(self.leaks_of(said, said), "more words than the name of the field")

    def test_words_outside_a_closed_quotation_are_thinking(self) -> None:
        aloud = "The analyst would not know the retest result yet, so I leave that value out of the memo."
        inline = 'The analyst cannot know the retest result yet because the current status is: "QUALITY_HOLD".'
        for line, copied in ((inline, inline), (f'{aloud} Status: "QUALITY_HOLD".', aloud), (f'Bullet 1: "Keep the lot on hold." Good. {aloud}', aloud),
                             (f'"Hold." {aloud}', aloud), (f'"Hold." {aloud}', f"Hold. {aloud}"), (f'"Hold." {aloud} "Wait."', aloud), (f'"{aloud}', aloud),
                             (f'Say "hold". {aloud}', aloud), (f'The 6" line. {aloud} The 8" line.', aloud)):
            self.assertTrue(self.leaks_of(line, copied), line)

    def test_a_quoted_line_that_speaks_of_the_task_is_thinking(self) -> None:
        for line, copied in (('"The brief gives no second result."', "The brief gives no second result."),
                             ('"The **brief** gives no second result."', "The brief gives no second result."), ('"Return _json_ for the lot."', "Return json for the lot.")):
            self.assertTrue(self.leaks_of(line, copied), line)

    def test_thinking_text_is_found_in_an_answer_that_is_no_whole_object(self) -> None:
        thought = 'The analyst says "hold the lot" and does not know the retest result at this time.'
        whole = json.dumps({"ART-01": narrative(bullet_points=[thought, "Hold."])})
        for text in (f"Sure,\n{whole}", whole[:-30], f"{whole}\nDone.", whole[:whole.index("Hold.")]):
            self.assertTrue(ka.reasoning_leaks(text, thought), text[-60:])
            self.assertFalse(ka.reasoning_leaks(text, ""), text[-60:])
        for text in ('Sure,\n{"ART-01": {"summary": "\\u003cthink\\u003e"}}', '{"ART-01": {"summary": "See \\u0066acts_to_cite'):
            self.assertTrue(ka.reasoning_leaks(text, ""), text)


    def test_a_field_that_nobody_asked_for_is_refused(self) -> None:
        aloud, plain = "I should keep that value out of this memo.", "Two entries follow."
        sound = {"ART-01": narrative()}
        for number, answer in enumerate(({"reasoning": plain, **sound}, {"notes": {"summary": aloud}, **sound}, {"ART-99": narrative(), **sound},
                                         {"ART-01": narrative(thought=plain)}, {"ART-01": narrative(summary={"thought": plain})})):
            self.root = self.root / str(number)
            script = Script(answered(answer, g.Usage(1, 0, 1)), good)
            report = self.author(script).run([brief()])
            self.assertEqual((report.status, report.answers_out_of_form, len(script.prompts)), (ka.COMPLETE, 1, 2), list(answer))
        self.root = self.root / "short"
        short = answered({"ART-01": narrative(bullet_points=["Hold."])}, g.Usage(1, 0, 1))
        report = self.author(Script(short, good)).run([brief()])
        self.assertEqual((report.status, report.answers_out_of_form, report.reasoning_leaks), (ka.COMPLETE, 0, 0), "a list that is too short hides nothing")

    def test_an_answer_holds_nothing_outside_the_form_it_was_asked_for(self) -> None:
        turn, form = {"speaker_role": "A", "speaker_name": "B", "offset_min": 0, "text": "Hold."}, {"ART-01": an.NARRATIVE_FORM}
        for change, inside in (({}, True), ({"dialogue_or_thread": [turn, turn]}, True), ({"bullet_points": ["Hold."]}, True), ({"summary": None}, True),
                               ({"dialogue_or_thread": [{**turn, "note": "Two."}]}, False), ({"dialogue_or_thread": turn}, False), ({"dialogue_or_thread": ["Two."]}, False),
                               ({"dialogue_or_thread": "Two."}, False), ({"dialogue_or_thread": [{**turn, "text": {"summary": "Two."}}]}, False),
                               ({"summary": {"summary": "Two."}}, False), ({"bullet_points": [{"text": "Two."}]}, False), ({"bullet_points": [["Two."]]}, False),
                               ({"summary": ["Two.", "Hold."]}, False), ({"dialogue_or_thread": [{**turn, "text": ["Two.", "Hold."]}]}, False),
                               ({"dialogue_or_thread": [{**turn, "offset_min": [0]}]}, False), ({"bullet_points": "Two."}, False), ({"bullet_points": []}, True),
                               ({"reasoning": {"summary": "Two."}}, False), ({"note": None}, False)):
            self.assertEqual(an.in_form({"ART-01": narrative(**change)}, form), inside, change)
        for answer, inside in (({}, True), ({"ART-01": {}}, True), ({"ART-99": narrative()}, False), ({"ART-01": "Two."}, False), ({"ART-01": [narrative()]}, False),
                               ({"plan": {"bullet_points": ["Two."]}, "ART-01": narrative()}, False), ("Two.", False), (None, False), ([], False)):
            self.assertEqual(an.in_form(answer, form), inside, answer)

    def test_text_around_the_object_is_refused(self) -> None:
        sound = json.dumps({"ART-01": narrative()})
        for text in (sound, f"\n{sound}\n", f"```json\n{sound}\n```", f"```\n{sound}\n```"):
            self.assertEqual((an.answer_object(text), ka.reasoning_leaks(text, "")), ({"ART-01": narrative()}, []))
        aloud = "I should keep RELEASE-77 out of this memo."
        for text in (f"{aloud}\n{sound}", f"{sound}\n{aloud}", f"{aloud}\n```json\n{sound}\n```", aloud, f"Sure,\n{sound}", sound[:-1], sound + sound,
                     "[" * 100_000, "[" * 9, "[1]", '{"a": NaN}', '{"a": 1, "a": 2}'):
            with self.assertRaises(ValueError, msg=text[:60]):
                an.answer_object(text)
        for number, text in enumerate((f"{aloud}\n{sound}", f"{sound}\n{aloud}", f"Sure,\n{sound}", sound[:-30], "[1]")):
            self.root = self.root / str(number)
            report = self.author(Script(answered(text, g.Usage(1, 0, 1)), good)).run([brief()])
            self.assertEqual((report.status, report.answers_out_of_form, report.chunks[0].content_attempts), (ka.COMPLETE, 1, 2), text[:60])


class StreamTests(Case):
    def test_the_answer_the_thinking_the_tokens_and_the_model_are_kept_apart(self) -> None:
        lines = [json.dumps({"role": "assistant", "reasoning_content": "secret thought", "model": "k3.1-pro",
                             "content": [{"type": "think", "think": "more"}, {"type": "text", "text": "ANSWER"}],
                             "usage": {"prompt_tokens": 100, "cached_tokens": 40, "completion_tokens": 7}}),
                 "not json", "[1]", json.dumps({"role": "tool", "content": "TOOL"})]
        got = ka.parse_stream("\n".join(lines))
        self.assertTrue(got.ran)
        self.assertEqual((got.text, got.reasoning, got.resolved_model_id, got.failure), ("ANSWER", "secret thought\nmore", "k3.1-pro", ""))
        self.assertEqual(got.usage, g.Usage(60, 40, 7))

    def test_tokens_that_cannot_be_read_are_estimated(self) -> None:
        for usage in (None, {}, {"prompt_tokens": 5}, {"prompt_tokens": 0, "completion_tokens": 0}, {"prompt_tokens": -1, "completion_tokens": 3},
                      {"prompt_tokens": "9", "completion_tokens": 3}, {"prompt_tokens": True, "completion_tokens": 3}):
            self.assertIsNone(ka.parse_stream(stream("x", usage=usage)).usage, usage)
        text = json.dumps({"ART-01": narrative()})
        script = Script(dataclasses.replace(ka.parse_stream(stream(text)), effort="high", resolved_model_id="k3.1-pro"))
        report = self.author(script).run([brief()])
        self.assertEqual(report.spent, g.estimated_usage(len(script.prompts[0]), len(text)))

    def test_a_later_line_does_not_hide_another_model(self) -> None:
        def models(*names) -> str | None:
            return ka.parse_stream("\n".join(json.dumps({"role": role, "content": "x", "model": name}) for role, name in names)).resolved_model_id
        self.assertEqual(models(("assistant", "k3.1-pro"), ("assistant", "k3.1-pro")), "k3.1-pro")
        self.assertEqual(models(("assistant", "k3"), ("assistant", "k3.1-pro")), "k3")
        self.assertEqual(models(("meta", "k3"), ("assistant", "k3.1-pro")), "k3")
        self.assertIsNone(models(("assistant", None), ("assistant", "k3.1-pro")))

    def test_no_answer_is_a_transient_failure(self) -> None:
        self.assertEqual(ka.parse_stream("").failure, g.TRANSIENT)
        self.assertEqual(ka.parse_stream(json.dumps({"role": "assistant", "reasoning_content": "only thought"})).failure, g.TRANSIENT)


class SessionTests(Case):
    NAME = "ppc-kimi-" + "a" * 24

    def session(self, *events, name: str = NAME) -> Path:
        # The CLI cuts the name of the working folder after 40 characters.
        folder = self.root / "home" / "sessions" / f"wd_{name[:ka.SESSION_NAME_LENGTH]}_0123" / "session_1" / "agents" / "main"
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
        self.assertEqual(got, {"usage": g.Usage(205, 80, 14), "records": 2, "effort": "high", "resolved_model_id": "k3.1-pro",
                               "reasoning": "a private thought"})
        self.assertEqual([path.name for path in (self.root / "home/sessions").iterdir()], ["wd_somebody-else_0123"])
        self.assertTrue((other / "wire.jsonl").is_file(), "another session was touched")

    def test_the_model_is_read_from_the_usage_record_too(self) -> None:
        self.session(self.record())
        self.assertEqual(ka.take_session(self.root / "home", self.NAME)["resolved_model_id"], g.AUTHOR_ALIAS)
        self.session({**self.record(), "model": "kimi-code/kimi-for-coding"}, self.record())
        self.assertEqual(ka.take_session(self.root / "home", self.NAME)["resolved_model_id"], "kimi-code/kimi-for-coding",
                         "one record of another model is not hidden by a later one")

    def test_the_cli_keeps_the_whole_name_of_a_session(self) -> None:
        names = {ka.new_work_name() for _ in range(50)}
        self.assertEqual((len(names), {name[:40] for name in names}), (50, names), "the CLI cuts a longer name, and no session is found")

    def test_the_model_that_replied_is_read_from_the_end_of_the_turn(self) -> None:
        for model in ("k3.1-pro", "kimi-for-coding"):
            self.session(self.record(), {"type": "turn.ended", "replyModel": {"provider": "openai", "model": model}})
            self.assertEqual(ka.take_session(self.root / "home", self.NAME)["resolved_model_id"], model)

    def test_a_record_without_a_model_or_an_effort_makes_it_unknown(self) -> None:
        bound = {"type": "profile.bind", "thinkingEffort": "high"}
        for events in ((bound, {"type": "profile.bind"}, self.record()), (bound, {"type": "profile.bind", "thinkingEffort": " "}, self.record())):
            self.session(*events)
            self.assertIsNone(ka.take_session(self.root / "home", self.NAME)["effort"])
        for model in (None, "", 3):
            self.session(bound, {**self.record(), "model": model}, self.record())
            self.assertIsNone(ka.take_session(self.root / "home", self.NAME)["resolved_model_id"])

    def test_one_unreadable_record_makes_the_tokens_unknown(self) -> None:
        self.session(self.record(), self.record(output="7"))
        self.assertIsNone(ka.take_session(self.root / "home", self.NAME)["usage"])
        self.assertIsNone(ka.take_session(self.root / "home", self.NAME)["usage"], "no session gives no tokens")

    def test_only_a_call_of_this_module_may_be_deleted(self) -> None:
        for name in ("", "*", "ppc-kimi-*", "../x", "ppc-kimi-" + "A" * 24, "ppc-kimi-" + "a" * 23):
            with self.assertRaises(ka.AuthoringError):
                ka.take_session(self.root, name)

    def live(self, *events, code: int = 0, err: str = "", late: bool = False, **extra) -> ka.RunReport:
        """Run one brief through the live transport, with a program that leaves the given session events.

        ``self.results`` keeps what the transport returned.
        """
        self.results = []
        def run(command, **options):
            if events:
                self.session(*events, name=Path(options["cwd"]).name)
            if late:
                raise subprocess.TimeoutExpired(command, 1)
            return subprocess.CompletedProcess(command, code, stream({"ART-01": narrative()}, **extra) if code == 0 or extra else "", err)
        def kept(prompt: str, seconds: int) -> ka.CallResult:
            self.results.append(call(prompt, seconds))
            return self.results[-1]
        environ = self.login()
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

    def test_a_failed_call_with_a_sign_of_work_is_charged(self) -> None:
        unread = {**self.record(), "usage": {"tokens": 5}}
        for number, (events, extra, spent) in enumerate((
                ((unread,), {}, g.CUT_OFF_CALL), ((), {"usage": {"tokens": 5}}, g.CUT_OFF_CALL), ((self.record(),), {}, g.Usage(100, 40, 7)),
                ((), {"usage": {"prompt_tokens": 10, "completion_tokens": 5}}, g.Usage(10, 0, 5)), ((), {}, g.Usage()))):
            self.root = self.root / str(number)
            report = self.live(*events, code=1, err="quota exceeded", **extra)
            self.assertEqual((report.status, report.spent), (ka.RESUME_LATER, spent), events)
        self.root = self.root / "model"
        report = self.live(code=1, err="socket closed", model="k3")
        self.assertEqual((report.status, report.spent), (ka.REFUSED, g.CUT_OFF_CALL), "a failed call of another model stops the run")

    def test_a_late_call_keeps_its_whole_charge(self) -> None:
        report = self.live({"type": "profile.bind", "thinkingEffort": "high"}, self.record(), late=True)
        self.assertEqual((report.spent, report.chunks[0].stopped), (g.CUT_OFF_CALL, "the chunk used its allowance"))

    def test_an_unreadable_session_is_not_made_good_by_the_stream(self) -> None:
        bound = {"type": "profile.bind", "thinkingEffort": "high"}
        report = self.live(bound, {**self.record(), "usage": {"tokens": 5}}, usage={"prompt_tokens": 10, "completion_tokens": 5}, model="k3.1-pro")
        self.assertEqual((report.status, report.spent.measured), (ka.COMPLETE, False))
        self.root = self.root / "2"
        report = self.live(bound, {**self.record(), "model": None}, model="k3.1-pro")
        self.assertEqual(report.status, ka.REFUSED)

    def test_every_transport_is_held_to_the_model_and_the_effort(self) -> None:
        for number, fields in enumerate(({"effort": "max"}, {"effort": None}, {"resolved_model_id": None}, {"resolved_model_id": "k3"},
                                         {"effort": None, "resolved_model_id": None})):
            self.root = self.root / str(number)
            script = Script(lambda prompt: answered(good(prompt).text, None, **fields))
            report = self.author(script).run([brief()])
            self.assertEqual((report.status, report.narratives, report.spent, len(script.prompts)), (ka.REFUSED, {}, g.CUT_OFF_CALL, 1), fields)
            self.assertEqual(report.chunks[0].answers, [({"effort": "high", **fields}["effort"], {"resolved_model_id": "k3.1-pro", **fields}["resolved_model_id"])])


class HiddenLedgerTests(Case):
    CONTEXT = {"outcome": "the private outcome"}

    def answer(self, **changes) -> dict:
        return {"decisions_hidden": [{"decision_id": "DEC-0001", "canonical_rationale": "r", "actual_outcome_summary": "o"}],
                "contradictions_hidden": [{"contradiction_id": "C1", "classification": "c", "summary": "s", "artifact_ids": ["ART-01"],
                                           "true_resolution": "t"}],
                "golden_evaluation_questions": [{"question_id": "Q1", "as_of_utc": "2028-04-01T05:00:00Z", "question": "q",
                                                 "expected_answer_summary": "a", "expected_evidence_artifacts": ["ART-01"]}], **changes}

    def ask(self, *answers, kind: str = ka.HIDDEN) -> tuple[ka.ChunkReport, Script, Path]:
        script = Script(*(item if isinstance(item, ka.CallResult) else answered(item, g.Usage(1, 0, 1)) for item in answers))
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
        for name, key in (("decisions_hidden", "canonical_rationale"), ("golden_evaluation_questions", "question")):
            self.assertTrue(self.ask(self.answer(**{name: [{**self.answer()[name][0], key: " "}]}))[0].problems)
        report, script, _ = self.ask({}, self.answer())
        self.assertEqual((report.problems, len(script.prompts)), ({}, 2))


    def test_thinking_text_in_the_ledger_is_counted(self) -> None:
        thought = "The outcome of this decision is known to me and to no author of a document."
        leaky = self.answer(decisions_hidden=[{**self.answer()["decisions_hidden"][0], "canonical_rationale": thought}])
        report, _, root = self.ask(answered(leaky, g.Usage(1, 0, 1), reasoning=thought), self.answer())
        self.assertEqual((report.reasoning_leaks, report.problems, len(list(root.rglob("*.json")))), (1, {}, 1))
        row = self.answer()["decisions_hidden"][0]
        beside = [json.dumps(change) for change in ({"thought": "Two.", **self.answer()}, self.answer(decisions_hidden=[{**row, "reasoning": {"summary": "Two."}}]),
                                                    self.answer(decisions_hidden=row), self.answer(decisions_hidden=[{**row, "canonical_rationale": ["Two.", "r"]}]),
                                                    self.answer(contradictions_hidden=[{**self.answer()["contradictions_hidden"][0], "artifact_ids": "Two."}]))]
        for number, text in enumerate(("I should give the outcome.\n" + json.dumps(self.answer()), "[1]", *beside)):
            self.root = self.root / f"beside{number}"
            report, script, _ = self.ask(answered(text, g.Usage(1, 0, 1)), self.answer())
            self.assertEqual((report.answers_out_of_form, report.problems, len(script.prompts)), (1, {}, 2), text[:80])
        self.root = self.root / "sound"
        self.assertEqual(self.ask(self.answer())[0].answers_out_of_form, 0)

    def test_a_run_whose_entries_could_not_be_kept_pays_nothing(self) -> None:
        script = Script(good)
        for version in ("", " ", None, " 2.11.0", "2.11.0\n"):
            with self.assertRaisesRegex(ka.AuthoringError, "version"):
                self.author(script, version=version)
        for change in ({"version": ""}, {"run_id": "../x"}, {"run_id": None}):
            with self.assertRaisesRegex(ka.AuthoringError, "version|run_id"):
                ka.author_hidden_ledger(self.author(script).caller, ka.CacheStore(self.root / "ledger", ka.HIDDEN), context=self.CONTEXT,
                                        decision_ids=["DEC-0001"], artifact_ids=["ART-01"], **{"version": VERSION, "run_id": "P", **change})
        self.assertEqual(script.prompts, [])

    def test_a_context_that_is_not_usable_costs_nothing(self) -> None:
        for change in ({"context": {}}, {"context": "text"}, {"context": {"x": object()}}, {"context": {"x": float("nan")}}, {"context": {"x": "word " * 25_000}},
                       {"decision_ids": []}, {"decision_ids": ["A", "A"]}, {"decision_ids": "DEC-0001"}, {"decision_ids": [3]}):
            script = Script(good)
            with self.assertRaisesRegex(ka.AuthoringError, "not usable"):
                ka.author_hidden_ledger(self.author(script).caller, ka.CacheStore(self.root / "ledger", ka.HIDDEN), version=VERSION, run_id="P",
                                        **{"context": self.CONTEXT, "decision_ids": ["DEC-0001"], "artifact_ids": ["ART-01"], **change})
            self.assertEqual(script.prompts, [], change)


class CacheTests(Case):
    def test_the_header_decides_whether_an_entry_counts(self) -> None:
        wanted = self.author(good).header(brief())
        entry = {"artifact_id": "ART-01", "provenance": {**wanted, "resolved_model_id": "k3.1-pro"}, "narrative": narrative()}
        self.assertEqual(g.cache_verdict(entry, "ART-01", wanted), g.HIT)
        self.assertEqual(g.cache_verdict(entry, "ART-02", wanted), g.MISS)
        for change in ({"facts_sha256": "0" * 64}, {"prompt_template_version": "older"}, {"effective_effort": "max"},
                       {"requested_model_alias": "kimi-code/kimi-for-coding"}, {"fallback_used": True}, {"resolved_model_id": None},
                       {"resolved_model_id": "k3"}):
            self.assertEqual(g.cache_verdict({**entry, "provenance": {**entry["provenance"], **change}}, "ART-01", wanted), g.MISS, change)
        older = {**entry, "provenance": {**entry["provenance"], "cli_version": "2.10.1"}}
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
        thinking = {"bullet_points": ["<think>hold</think>", "Hold."]}
        for changed in ({**entry, "narrative": {**entry["narrative"], **thinking}}, {**entry, "note": "x"}, {**entry, "authored_at_run_utc": "today"},
                        {**entry, "narrative": {**entry["narrative"], "extra": "It is 99."}}, {**entry, "narrative": "text"}):
            path.write_text(json.dumps(changed))
            self.assertEqual(self.author(good).cached(brief())[0], g.MISS, changed)
        nan = json.dumps({**entry, "narrative": {**entry["narrative"], "summary": float("nan")}})
        for body in ("{", nan, "[" * 100_000):
            path.write_text(body)
            self.assertEqual(self.author(good).cached(brief())[0], g.MISS, body[:60])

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
        for name in (".git", "other/.git"):  # a repository is a folder with .git, and a second working tree has a file of that name
            tree = self.root / name
            tree.parent.mkdir(exist_ok=True)
            tree.mkdir() if name == ".git" else tree.write_text("gitdir: elsewhere")
            with self.assertRaisesRegex(ka.AuthoringError, "outside every Git"):
                ka.CacheStore(tree.parent / "a" / "b", ka.HIDDEN)
            tree.rmdir() if name == ".git" else tree.unlink()
        self.assertEqual(ka.default_cache_dir({"PPC_KIMI_CACHE_DIR": "/x/y"}), Path("/x/y"))

    def link(self, path: Path, target: Path, real: bool) -> None:
        """Put a link at a path. Windows lets only some accounts make one, so a stand-in takes its place there and once on every machine."""
        try:
            if not real:
                raise OSError
            return path.symlink_to(target, target_is_directory=target.is_dir())
        except OSError:
            shutil.copytree(target, path) if target.is_dir() else shutil.copy(target, path)
        for name, answer in (("is_symlink", True), ("resolve", target)):
            asked = getattr(Path, name)
            stand_in = mock.patch.object(Path, name, lambda own, *rest, asked=asked, answer=answer, **more: answer if own == path else asked(own, *rest, **more))
            stand_in.start()
            self.addCleanup(stand_in.stop)

    def test_a_link_does_not_lead_the_cache_elsewhere(self) -> None:
        self.no_link_leads_elsewhere(real=True)

    def test_a_stand_in_for_a_link_does_not_lead_the_cache_elsewhere(self) -> None:
        self.no_link_leads_elsewhere(real=False)

    def no_link_leads_elsewhere(self, real: bool) -> None:
        author = self.author(Script(good))
        target = self.root / "elsewhere"
        target.mkdir()
        author.store.root.mkdir()
        self.link(author.store.root / "by_doc", target, real)
        for use in (lambda: author.store.write("ART-01", author.header(brief(), "k3.1-pro"), narrative(), "2026-12-25T00:00:00Z"),
                    lambda: ka.CacheStore(author.store.root), lambda: author.store.read("ART-01", "ab" * 32), lambda: sync.publish(author.store, Bucket(), "pearland-petroleum-corp")):
            with self.assertRaisesRegex(ka.AuthoringError, "is no link"):
                use()
        self.assertEqual(list(target.iterdir()), [])

    def test_an_entry_that_is_a_link_is_neither_read_nor_sent(self) -> None:
        self.linked_entry_is_neither_read_nor_sent(real=True)

    def test_an_entry_that_stands_in_for_a_link_is_neither_read_nor_sent(self) -> None:
        self.linked_entry_is_neither_read_nor_sent(real=False)

    def linked_entry_is_neither_read_nor_sent(self, real: bool) -> None:
        author = self.author(Script(good))
        author.run([brief()])
        path = next((author.store.root / "by_doc").iterdir())
        moved = path.rename(self.root / "moved.json")
        self.link(path, moved, real)
        self.assertEqual(author.cached(brief())[0], g.MISS)
        bucket = Bucket()
        with self.assertRaisesRegex(ka.AuthoringError, "is no link"):
            sync.publish(author.store, bucket, "pearland-petroleum-corp")
        self.assertEqual(bucket.objects, {})

    def test_the_observable_cache_takes_no_hidden_text(self) -> None:
        header = self.author(good).header(brief(), "k3.1-pro")
        with self.assertRaisesRegex(ka.AuthoringError, "hidden marker"):
            ka.CacheStore(self.root).write("ART-01", header, narrative(bullet_points=["the ground_truth", "Hold."]), "2026-12-25T00:00:00Z")
        ledger = {**header, "prompt_template_version": ka.LEDGER_TEMPLATE_VERSION}
        for kind, provenance in ((ka.OBSERVABLE, ledger), (ka.HIDDEN, header)):
            with self.assertRaisesRegex(ka.AuthoringError, "belongs to the other cache"):
                ka.CacheStore(self.root, kind).write("ART-01", provenance, narrative(), "2026-12-25T00:00:00Z")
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
                     json.dumps({**sound, "note": "scoring_key"}), json.dumps({**sound, "narrative": {**sound["narrative"], "bullet_points": ["x"]}}),
                     *(json.dumps({key: value for key, value in sound.items() if key != name}) for name in sound), json.dumps(sound),
                     path.read_text().replace("Keep the lot on hold.", "\\u0067round_truth"), path.read_text().replace('{', '{"note": "scoring_key",', 1),
                     path.read_text().replace('"narrative": {', '"narrative": "<think>", "narrative": {', 1)):
            path.write_text(body)
            bucket = Bucket()
            with self.assertRaisesRegex(ka.AuthoringError, "Nothing was uploaded"):
                sync.publish(author.store, bucket, self.CORP)
            self.assertEqual(bucket.objects, {})

    def test_an_unsound_remote_entry_is_not_taken(self) -> None:
        author, bucket = self.filled(), Bucket()
        sha = author.header(brief())["facts_sha256"]
        key = author.store.remote_key(author.store.name_of("ART-01", sha))
        sound = author.store.read("ART-01", sha)
        bodies = [b"{}", b"[" * 100_000, b"\xff"] + [ka.entry_body({k: v for k, v in sound.items() if k != name}).encode() for name in sound]
        for body in bodies:
            bucket.objects[self.CORP, key] = body
            self.assertFalse(sync.fetch(ka.CacheStore(self.root / "other"), bucket, self.CORP, "ART-01", sha))
        bucket.objects[self.CORP, key] = ka.entry_body(sound).encode()
        self.assertTrue(sync.fetch(ka.CacheStore(self.root / "other"), bucket, self.CORP, "ART-01", sha))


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

    def test_only_the_subscription_login_is_used(self) -> None:
        url = 'base_url = "https://api.kimi.com/coding/v1"'
        with mock.patch.object(ka, "_find_cli", return_value="kimi"), \
                mock.patch.object(subprocess, "run", side_effect=AssertionError("a program was started")):
            ka.live_transport(allow_live=True, environ=self.login())
            for name in ("KIMI_API_KEY", "MOONSHOT_API_KEY", "KIMI_MODEL_API_KEY", "KIMI_BASE_URL", "KIMI_CODE_BASE_URL", "KIMI_CODE_OAUTH_HOST"):
                with self.assertRaisesRegex(ka.AuthoringError, f"{name} is set") as caught:
                    ka.live_transport(allow_live=True, environ={**self.login(), name: "SECRET"})
                self.assertNotIn("SECRET", str(caught.exception))
            for change, reason in ((('api_key = ""', 'api_key = "SECRET"'), "hold api_key"),
                                   (('api_key = ""', 'env = {KIMI_API_KEY = "SECRET"}'), "hold env"),
                                   (('provider = "managed"', 'provider = "managed"\napi_key = "SECRET"'), "hold api_key"),
                                   (('api_key = ""', 'custom_headers = {Authorization = "SECRET"}'), "hold custom_headers"),
                                   (('[providers.managed.oauth]\nstorage = "file"', ""), "no subscription login"),
                                   (('provider = "managed"', 'provider = "other"'), "no subscription login"),
                                   ((url, 'base_url = "https://api.example.com/v1"'), "another service"),
                                   (('provider = "managed"', 'provider = "managed"\nbase_url = "https://api.example.com"'), "another service")):
                with self.assertRaisesRegex(ka.AuthoringError, reason) as caught:
                    ka.live_transport(allow_live=True, environ=self.login(change=change))
                self.assertNotIn("SECRET", str(caught.exception))
            for text in (None, "not = [toml"):
                (self.root / "home/config.toml").unlink() if text is None else (self.root / "home/config.toml").write_text(text)
                with self.assertRaisesRegex(ka.AuthoringError, "not established"):
                    ka.live_transport(allow_live=True, environ={"KIMI_CODE_HOME": str(self.root / "home")})

    def test_the_login_is_checked_before_each_call(self) -> None:
        with mock.patch.object(ka, "_find_cli", return_value="kimi"), \
                mock.patch.object(subprocess, "run", side_effect=AssertionError("a program was started")):
            call = ka.live_transport(allow_live=True, environ=self.login())
            self.login(change=('api_key = ""', 'api_key = "SECRET"'))
            with self.assertRaisesRegex(ka.AuthoringError, "hold api_key"):
                call("the prompt", 77)

    def test_the_cli_reads_the_settings_folder_that_was_checked(self) -> None:
        checked, seen = self.root / "home", []
        def run(command, **options):
            seen.append(options["env"].get("KIMI_CODE_HOME"))
            return subprocess.CompletedProcess(command, 1, "", "socket closed")
        with mock.patch.object(ka, "_find_cli", return_value="kimi"), mock.patch.object(subprocess, "run", run):
            changed = self.login()
            call = ka.live_transport(allow_live=True, environ=changed)
            changed["KIMI_CODE_HOME"] = str(self.root / "another")
            call("the prompt", 77)
            (self.root / "user").mkdir()
            checked.rename(self.root / "user/.kimi-code")
            with mock.patch.object(Path, "home", return_value=self.root / "user"):
                for environ in ({"HOME": str(self.root / "another")}, {"KIMI_CODE_HOME": ""}):
                    ka.live_transport(allow_live=True, environ=environ)("the prompt", 77)
            before = os.getcwd()
            self.addCleanup(os.chdir, before)
            os.chdir(self.root)
            ka.live_transport(allow_live=True, environ={"KIMI_CODE_HOME": "user/.kimi-code"})("the prompt", 77)
            os.chdir(before)
        self.assertEqual([Path(found).resolve() if Path(found or "").is_absolute() else found for found in seen],
                         [checked.resolve(), *[(self.root / "user/.kimi-code").resolve()] * 3])

    def test_the_command_has_no_tools_no_skills_and_a_fixed_effort(self) -> None:
        seen, home = {}, self.root / "home"
        def run(command, **options):
            seen.update(command=command, options=options)
            folder = Path(command[command.index("--file") + 1]).parent
            seen["folder"] = folder
            seen["prompt"] = (folder / "prompt.txt").read_text()
            seen["agent"] = (folder / "author.md").read_text()
            seen["skills"] = os.listdir(command[command.index("--skills-dir") + 1])
            folder = home / "sessions" / f"wd_{Path(options['cwd']).name[:ka.SESSION_NAME_LENGTH]}_01" / "s"
            folder.mkdir(parents=True)
            (folder / "wire.jsonl").write_text(json.dumps({"type": "profile.bind", "thinkingEffort": "high"}) + "\n"
                                               + json.dumps(SessionTests.record()))
            return subprocess.CompletedProcess(command, 0, stream("ANSWER"), "")
        environ = {"PATH": "/bin", **self.login(), "KIMI_MODEL_NAME": "other", "KIMI_MODEL_THINKING_EFFORT": "max", "KIMI_CODE_INFINITE_RETRY": "1"}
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
            call = ka.live_transport(allow_live=True, environ=self.login())
            for run, kind in ((result(1, "HTTP 429"), g.RATE_LIMITED), (result(1, "quota used up"), g.WINDOW_EXHAUSTED), (late, g.TRANSIENT)):
                with mock.patch.object(subprocess, "run", run):
                    got = call("x", 1)
                    self.assertEqual((got.failure, got.usage, got.ran), (kind, g.CUT_OFF_CALL if run is late else None, run is late))

    def test_the_reason_of_a_failure_is_read_from_both_outputs(self) -> None:
        model = stream("The lot waits 429 hours in usage window 401.")
        for out, err, kind in (("HTTP 429\n", "a warning", g.RATE_LIMITED), ('{"type": "error", "message": "5-hour usage limit"}\n', "a warning", g.WINDOW_EXHAUSTED),
                               (model + "\n", "socket closed", g.TRANSIENT), (model + "\n401 Unauthorized\n", "", g.FATAL)):
            done = subprocess.CompletedProcess([], 1, out, err)
            with mock.patch.object(ka, "_find_cli", return_value="kimi"), mock.patch.object(subprocess, "run", return_value=done):
                call = ka.live_transport(allow_live=True, environ=self.login())
                self.assertEqual(call("x", 1).failure, kind, (out, err))

    def test_a_long_prompt_is_not_sent(self) -> None:
        script = Script(good)
        long = brief()
        long["knowledge_state"]["table_rows"] = [{"note": "word " * 25_000}]
        report = self.author(script).run([long])
        self.assertEqual((report.status, script.prompts, report.spent.tokens), (ka.REFUSED, [], 0))
        caller = self.author(script).caller
        self.assertIsNone(caller.call("word " * 25_000, ka.ChunkReport("x")))
        self.assertEqual(script.prompts, [])
        with self.assertRaisesRegex(ka.AuthoringError, "no room"):
            ka.cli_environment({}, 0)


if __name__ == "__main__":
    unittest.main()
