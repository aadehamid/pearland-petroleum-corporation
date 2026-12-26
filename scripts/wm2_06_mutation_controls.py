"""Run the negative controls of the World Model v2 Kimi author on a disposable copy (issue 269).

Each control changes one piece of the shipped code in a temporary copy of the files it needs, runs the
test that should notice, and requires that test to fail by assertion. The change is then undone and the
same test must pass. The working tree is never changed, and no control calls Kimi.

The engine is the one issue 264 added in ``scripts/wm2_mutation_controls.py``. It reports a control that
cannot be applied exactly once, a test that errors instead of failing, a test that still passes on the
changed copy, and a test that fails without printing the text the control expects. Controls marked with a
CrossHair module are detected by a CrossHair counterexample for the named property.

Usage: python3 -m scripts.wm2_06_mutation_controls [--evidence DIR]
  --evidence DIR  Also save the output of each changed and restored run in DIR, as
                  <control>.changed.log and <control>.restored.log.
"""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from scripts.wm2_mutation_controls import Control, run_control

ROOT = Path(__file__).resolve().parents[1]
SUITE = "tests.test_wm2_06_kimi_author"
GATE_SUITE = "tests.test_wm2_06_kimi_gate0.Gate0Tests"
COPIED = (
    ".gitignore", "generators", "evaluations", "integration", "intelligence", "fixtures/golden", "verification/crosshair",
    "tests/test_wm2_06_kimi_author.py", "tests/test_wm2_06_kimi_gate0.py",
)
GUARDS = "generators/v2/kimi_guards.py"
AUTHOR = "generators/v2/kimi_author.py"
SYNC = "generators/v2/kimi_cache_sync.py"
GATE0 = "generators/v2/kimi_gate0.py"
CROSSHAIR = "check_wm2_kimi"

MODEL, CAPS, RETRY = f"{SUITE}.ModelRuleTests", f"{SUITE}.CapTests", f"{SUITE}.RetryTests"
ANSWER, CACHE, SYNCED = f"{SUITE}.AnswerCheckTests", f"{SUITE}.CacheTests", f"{SUITE}.CacheSyncTests"
STREAM, SESSION, LIVE, LEDGER = f"{SUITE}.StreamTests", f"{SUITE}.SessionTests", f"{SUITE}.LiveCallTests", f"{SUITE}.HiddenLedgerTests"

CONTROLS = (
    # The six changes that issue 269 names.
    Control("future-token-accepted", "A brief that holds a fact from after the cutoff is never sent",
            AUTHOR, "if token.lower() in low]", "if False]",
            f"{ANSWER}.test_a_brief_that_leaks_is_never_sent", "'COMPLETE'"),
    Control("future-number-accepted", "A number from after the cutoff is refused, also when the brief leaks it",
            AUTHOR, "if abs(Decimal(str(number))) in shown]", "if False]",
            f"{ANSWER}.test_a_brief_that_leaks_is_never_sent", "'COMPLETE'"),
    Control("changed-digit-accepted", "A number that is not in the brief is refused",
            AUTHOR, "for number in sorted(shown - known)]", "for number in ()]",
            f"{ANSWER}.test_a_changed_or_invented_number_is_refused", "the number 8.5 is not in the brief"),
    Control("thinking-text-accepted", "An answer that holds the model's thinking is refused",
            AUTHOR, "return any(len(line) >= 60 and line in flat", "return any(False and line in flat",
            f"{ANSWER}.test_thinking_text_in_an_answer_is_refused", "False is not true"),
    Control("another-model-accepted", "Only the named author may write",
            GUARDS, "if type(alias) is str and alias == AUTHOR_ALIAS:", "if type(alias) is str and alias.startswith(\"kimi-code/\"):",
            f"{MODEL}.test_only_the_author_may_write", "ModelRefused not raised"),
    Control("missing-provenance-accepted", "Every entry carries the eight provenance fields",
            GUARDS, "    if found:\n        return found\n", "    if found:\n        return []\n",
            "prop_a_missing_provenance_field_is_reported_boundary", "prop_a_missing_provenance_field_is_reported_boundary", CROSSHAIR),
    Control("rate-limit-changes-the-prompt", "A rate limit waits and leaves the corrective note alone",
            AUTHOR, "            failures += 1\n            report.transient_failures += 1\n",
            "            failures += 1\n            report.transient_failures += 1\n            prompt = f\"CORRECT THIS: {result.message} {prompt}\"\n",
            f"{RETRY}.test_a_rate_limit_waits_and_leaves_the_prompt_alone", "a transient failure changed the prompt"),
    # The model.
    Control("fallback-accepted", "No document counts when a fallback model wrote it",
            GUARDS, 'if record["fallback_used"] is not False or record["fallback_reason"] is not None:', "if False:",
            f"{MODEL}.test_the_provenance_needs_its_eight_fields", "'fallback_used': True"),
    Control("other-effort-in-the-header", "An entry written at another effort does not count",
            GUARDS, 'if record["effective_effort"] != AUTHOR_EFFORT:', "if False:",
            f"{MODEL}.test_the_provenance_needs_its_eight_fields", "'effective_effort': 'max'"),
    Control("other-effort-not-refused", "A call that ran at another effort stops the run",
            AUTHOR, "if result.effort != guards.AUTHOR_EFFORT and (result.effort or not result.failure):", "if False:",
            f"{SESSION}.test_a_call_at_another_effort_is_refused_and_still_counted", "!= ('REFUSED'"),
    Control("other-model-not-refused", "An answer of another model stops the run",
            AUTHOR, "elif not guards.is_author_model(result.resolved_model_id) and (result.resolved_model_id or not result.failure):", "elif False:",
            f"{SESSION}.test_an_answer_of_another_model_is_refused_and_still_counted", "an answer of another model was let through"),
    Control("unrecorded-effort-accepted", "An answer whose effort was not recorded does not count",
            AUTHOR, "(result.effort or not result.failure)", "result.effort",
            f"{SESSION}.test_an_answer_without_a_recorded_model_or_effort_is_refused_at_full_charge", "('COMPLETE'"),
    Control("usage-record-model-not-read", "The model of a usage record counts",
            AUTHOR, "asked += _name(event.get(\"model\"))", "asked += []",
            f"{SESSION}.test_the_model_is_read_from_the_usage_record_too", "None != 'kimi-code/k3.1-pro'"),
    Control("output-not-capped", "Each call has an output cap",
            AUTHOR, "\"KIMI_MODEL_MAX_COMPLETION_TOKENS\": str(output_tokens)", "\"KIMI_MODEL_MAX_COMPLETION_TOKENS\": \"0\"",
            f"{LIVE}.test_the_command_has_no_tools_no_skills_and_a_fixed_effort", "'KIMI_MODEL_MAX_COMPLETION_TOKENS': '0'"),
    Control("output-cap-over-the-allowance", "The output cap keeps a call inside its chunk allowance",
            GUARDS, "(CHUNK_NANOS - given * PRICE_INPUT) // PRICE_OUTPUT", "CHUNK_NANOS // PRICE_OUTPUT",
            "prop_the_output_cap_keeps_the_allowance", "", crosshair=CROSSHAIR),
    # The caps.
    Control("cap-checked-after-the-call", "A call starts only when its whole allowance fits",
            GUARDS, "    calls = calls_in_flight + 1\n", "    calls = 0\n",
            f"{CAPS}.test_a_call_starts_only_when_its_whole_allowance_fits", "True is not false"),
    Control("calls-in-flight-not-counted", "The allowance of every call in flight counts",
            GUARDS, "    calls = calls_in_flight + 1\n", "    calls = 1\n",
            "prop_a_call_starts_only_inside_the_cost_cap", "prop_a_call_starts_only_inside_the_cost_cap", CROSSHAIR),
    Control("full-cap-raised", "The full run stops at 22 dollars",
            GUARDS, "22 * NANOS_PER_DOLLAR", "46 * NANOS_PER_DOLLAR",
            f"{CAPS}.test_the_caps_are_the_locked_ones", "46.0"),
    Control("chunk-allowance-ignored", "A chunk stops at its allowance",
            GUARDS, '        return "STOP"\n', '        return "WARN"\n',
            f"{CAPS}.test_a_chunk_warns_and_then_stops", "'WARN' != 'STOP'"),
    Control("late-call-allowed", "No call starts once the time cap is reached",
            GUARDS, "0 <= elapsed_seconds < caps.seconds", "0 <= elapsed_seconds <= caps.seconds",
            "prop_no_call_starts_after_the_time_cap_boundary", "prop_no_call_starts_after_the_time_cap_boundary", CROSSHAIR),
    Control("thinking-tokens-not-estimated", "A call without reported tokens is charged 9,000 thinking tokens",
            GUARDS, "tokens_of(output_characters) + ASSUMED_THINKING_TOKENS", "tokens_of(output_characters)",
            f"{CAPS}.test_the_price_and_the_estimate", "output_tokens=9100"),
    Control("resumed-run-forgets-its-cost", "A resumed run goes on counting",
            AUTHOR, '                self.spent = Usage(**kept["spent"])\n', '                Usage(**kept["spent"])\n',
            f"{CAPS}.test_a_run_stops_before_its_cap_and_keeps_what_it_checked", "a resumed run goes on counting"),
    Control("cut-off-call-is-free", "A call that was cut off is charged its whole allowance",
            AUTHOR, "for _ in range(kept[\"in_flight\"]):", "for _ in range(0 * kept[\"in_flight\"]):",
            f"{CAPS}.test_a_call_that_was_cut_off_is_charged_its_whole_allowance", "Usage(input_tokens=10, cached_tokens=0"),
    Control("timeout-is-free", "A call that timed out is charged",
            AUTHOR, "message=\"the call took too long\", usage=guards.CUT_OFF_CALL)", "message=\"the call took too long\", usage=Usage())",
            f"{LIVE}.test_a_failed_program_is_sorted", "Usage(input_tokens=0, cached_tokens=0, output_tokens=0"),
    Control("raising-transport-is-free", "A call whose transport raised is charged",
            AUTHOR, "usage = guards.CUT_OFF_CALL  # what the call costs if the transport raises", "usage = Usage()",
            f"{RETRY}.test_a_transport_that_raises_is_charged_a_whole_allowance", "Usage(input_tokens=0, cached_tokens=0, output_tokens=0"),
    Control("artifact-cap-ignored", "A list longer than the cap starts nothing",
            AUTHOR, "if len(todo) > self.ledger.caps.artifacts:", "if False:",
            f"{CAPS}.test_a_list_past_the_artifact_cap_starts_nothing", "'COMPLETE'"),
    Control("more-workers-without-the-flag", "More than four workers need the flag",
            GUARDS, "MAX_WORKERS_WITH_FLAG if raised_by_flag is True else MAX_WORKERS", "MAX_WORKERS_WITH_FLAG",
            "prop_worker_limit", "prop_worker_limit", CROSSHAIR),
    # The retries.
    Control("fifth-retry-allowed", "Four waits, and then the run stops",
            GUARDS, "    if failures > len(BACKOFF_SECONDS):\n        return None\n    step = float(BACKOFF_SECONDS[failures - 1])",
            "    step = float(BACKOFF_SECONDS[min(failures, 4) - 1])",
            "prop_four_waits_then_stop_boundary", "prop_four_waits_then_stop_boundary", CROSSHAIR),
    Control("retry-after-ignored", "The wait the server asks for counts",
            GUARDS, "return max(step, asked) + step * jitter / 10", "return step + step * jitter / 10",
            f"{RETRY}.test_a_rate_limit_waits_and_leaves_the_prompt_alone", "[15.0, 30.0] != [45.0, 30.0]"),
    Control("exhausted-window-is-retried", "An exhausted usage window stops the run at once",
            GUARDS, "    if _WINDOW.search(message):\n        return WINDOW_EXHAUSTED\n", "",
            f"{RETRY}.test_failures_are_sorted", "'RATE_LIMITED' != 'WINDOW_EXHAUSTED'"),
    Control("fourth-content-attempt", "A document gets three attempts",
            GUARDS, "MAX_CONTENT_ATTEMPTS = 3", "MAX_CONTENT_ATTEMPTS = 4",
            f"{RETRY}.test_a_wrong_answer_gets_three_attempts_and_the_last_one_alone", "First list contains"),
    Control("partial-entry-left-behind", "A stop ends the run and is told apart from a finished one",
            AUTHOR, "status = COMPLETE if not missing else self.caller.stopped or INCOMPLETE", "status = COMPLETE",
            f"{RETRY}.test_an_exhausted_window_stops_at_once_and_writes_no_part", "'COMPLETE'"),
    # The prompt and the answer.
    Control("guards-shown-to-the-model", "The prompt does not name what the author must not know",
            AUTHOR, '        "decision_ids": doc["decision_ids"],\n',
            '        "decision_ids": doc["decision_ids"],\n        "rules": doc.get("validation_guards"),\n',
            f"{ANSWER}.test_the_guards_are_not_in_the_prompt", "unexpectedly found in"),
    Control("two-cutoffs-in-one-prompt", "No prompt mixes two cutoffs",
            AUTHOR, "batches.setdefault(f\"{doc['batch_key']} at {doc['timestamps']['authored_at']}\", [])", "batches.setdefault(\"all\", [])",
            f"{ANSWER}.test_no_prompt_mixes_two_cutoffs", "'ART-01', 'ART-02'"),
    Control("uncited-fact-accepted", "A fact to cite must be cited as given",
            AUTHOR, "        if not wanted <= shown:\n", "        if False:\n",
            f"{ANSWER}.test_a_fact_to_cite_must_be_cited", "the fact sulfur_ppm is not cited as given"),
    # The call.
    Control("called-under-ci", "CI never calls Kimi",
            AUTHOR, 'if environ.get("CI") or environ.get("GITHUB_ACTIONS"):', "if False:",
            f"{LIVE}.test_nothing_is_called_by_default_or_under_ci", "AuthoringError not raised"),
    Control("called-without-the-switch", "A live call needs allow_live=True",
            AUTHOR, "    if allow_live is not True:\n", "    if False:\n",
            f"{LIVE}.test_nothing_is_called_by_default_or_under_ci", "AuthoringError not raised"),
    Control("tools-left-on", "The author has no tools",
            AUTHOR, "tools: []", "tools: [Bash]",
            f"{LIVE}.test_the_command_has_no_tools_no_skills_and_a_fixed_effort", "'\\ntools: []\\n' not found in"),
    Control("cli-retries-by-itself", "Each call this module counts is one call of the service",
            AUTHOR, '"KIMI_LOOP_MAX_ATTEMPTS_PER_STEP": "1"', '"KIMI_LOOP_MAX_ATTEMPTS_PER_STEP": "10"',
            f"{LIVE}.test_the_command_has_no_tools_no_skills_and_a_fixed_effort", "'KIMI_LOOP_MAX_ATTEMPTS_PER_STEP': '10'"),
    Control("cached-tokens-counted-twice", "Cached tokens are counted once",
            AUTHOR, "        given = max(0, given - cached)\n", "        given = max(0, given)\n",
            f"{STREAM}.test_the_answer_the_thinking_the_tokens_and_the_model_are_kept_apart", "input_tokens=100"),
    Control("half-read-tokens-taken-as-measured", "One record that cannot be read makes the tokens unknown",
            AUTHOR, "    if not usages or None in usages:\n        return None\n",
            "    usages = [usage for usage in usages if usage]\n    if not usages:\n        return None\n",
            f"{SESSION}.test_one_unreadable_record_makes_the_tokens_unknown", "is not None"),
    Control("session-left-behind", "The session file, which holds the prompt, is deleted",
            AUTHOR, "        shutil.rmtree(folder)\n", "",
            f"{SESSION}.test_the_tokens_the_effort_and_the_model_are_read_once_and_the_session_is_deleted", "wd_ppc-kimi-"),
    # The cache.
    Control("changed-facts-reuse-the-entry", "A change of the facts is a miss",
            GUARDS, '"prompt_template_version", "facts_sha256", "fallback_used")):', '"prompt_template_version", "fallback_used")):',
            "prop_a_changed_header_is_no_hit_boundary", "prop_a_changed_header_is_no_hit_boundary", CROSSHAIR),
    Control("hand-edited-entry-accepted", "An entry is checked again when it is read",
            AUTHOR, 'clean = narrative_problems(doc, entry["narrative"]) == []', "clean = True",
            f"{CACHE}.test_an_entry_edited_by_hand_is_checked_again", "'HIT' != 'MISS'"),
    Control("cache-in-a-tracked-folder", "No cache lands in a folder that Git tracks",
            AUTHOR, "if REPO_ROOT in (self.root, *self.root.parents) and not (kind == HIDDEN and inside_hidden):", "if False:",
            f"{CACHE}.test_no_cache_lands_in_a_tracked_folder", "AuthoringError not raised"),
    Control("hidden-marker-in-the-open-cache", "The observable cache takes no hidden marker",
            AUTHOR, "if self.kind == OBSERVABLE and self.has_hidden_marker(body):", "if False:",
            f"{CACHE}.test_the_observable_cache_takes_no_hidden_text", "AuthoringError not raised"),
    Control("hidden-ledger-in-the-open-cache", "The hidden ledger goes to the hidden cache only",
            AUTHOR, "    if store.kind != HIDDEN:\n", "    if False:\n",
            f"{LEDGER}.test_the_ledger_goes_to_the_hidden_cache_and_the_report_stays_silent", '"hidden cache only" does not match'),
    Control("ledger-names-an-unknown-artifact", "The hidden ledger names artifacts of the run only",
            AUTHOR, "and set(row[key]) <= set(artifact_ids) for row in rows)", "for row in rows)",
            f"{LEDGER}.test_a_wrong_ledger_is_never_written", "ART-99"),
    Control("cache-sent-to-the-other-bucket", "The hidden cache never goes to the open bucket",
            SYNC, 'raise AuthoringError(f"The {store.kind} cache does not go to {bucket}")', "pass",
            f"{SYNCED}.test_no_cache_goes_to_the_other_bucket", "AuthoringError not raised"),
    Control("upload-not-read-back", "Each upload is read back and compared",
            SYNC, 'if client.get_object(Bucket=bucket, Key=key)["Body"].read() != body:', "if False:",
            f"{SYNCED}.test_a_copy_that_differs_is_reported", "AuthoringError not raised"),
    # The gates of the pilot.
    Control("estimated-tokens-open-the-bulk-run", "Estimated tokens do not open the bulk run",
            GATE0, "    if not spent.measured:\n", "    if False:\n",
            f"{GATE_SUITE}.test_estimated_tokens_do_not_open_the_bulk_run", "'extrapolation': 'NOT_ESTABLISHED'"),
    Control("unknown-gate-taken-as-passed", "A gate that was not measured is not passed",
            GATE0, "FAIL if failed else NOT_ESTABLISHED if unknown else PASS", "FAIL if failed else PASS",
            f"{GATE_SUITE}.test_the_effort_gate", "'NOT_ESTABLISHED'"),
    Control("projection-over-the-cap-accepted", "The bulk run must fit all three caps",
            GUARDS, "0 <= tokens <= caps.tokens and 0 <= nanos <= caps.nanos", "0 <= tokens <= caps.tokens and 0 <= nanos",
            "prop_the_bulk_run_fits_all_three_caps", "prop_the_bulk_run_fits_all_three_caps", CROSSHAIR),
    Control("projection-rounded-down", "The projection rounds up",
            GUARDS, "return -(-measured * bulk // pilot)", "return measured * bulk // pilot",
            "prop_the_projection_rounds_up", "prop_the_projection_rounds_up", CROSSHAIR),
    Control("retries-of-half-the-chunks-accepted", "At most a quarter of the chunks may need another attempt",
            GATE0, "MAX_RETRIED_CHUNKS_PERCENT = 25", "MAX_RETRIED_CHUNKS_PERCENT = 50",
            f"{GATE_SUITE}.test_one_chunk_of_four_may_need_one_further_attempt", "(2, 2, 1, 1)"),
)


def make_copy(target: Path, root: Path = ROOT) -> None:
    for name in COPIED:
        source, destination = root / name, target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, destination, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(source, destination)
    subprocess.run(["git", "init", "--quiet", str(target)], check=True, capture_output=True)


def run_all(controls=CONTROLS, root: Path = ROOT, evidence: Path | None = None) -> dict[str, str]:
    results = {}
    with tempfile.TemporaryDirectory(prefix="ppc-wm2-06-controls-") as tmp:
        copy = Path(tmp)
        make_copy(copy, root)
        for control in controls:
            results[control.name] = run_control(control, copy, evidence)
    return results


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    evidence = None
    if args[:1] == ["--evidence"] and len(args) == 2:
        evidence = Path(args[1])
        evidence.mkdir(parents=True, exist_ok=True)
    elif args:
        print(__doc__, file=sys.stderr)
        return 2
    results = run_all(evidence=evidence)
    for control in CONTROLS:
        problem = results[control.name]
        print(f"  {'FAIL' if problem else 'ok  '}  {control.name} · {control.claim}" + (f" · {problem}" if problem else ""))
    failed = sum(bool(problem) for problem in results.values())
    print(f"{len(results) - failed} of {len(results)} negative controls failed before the change was undone "
          "and passed after it.")
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
