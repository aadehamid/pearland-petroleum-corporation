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
PILOT_SUITE = "tests.test_wm2_06_kimi_gate0.PilotTests"
COPIED = (
    ".gitignore", "generators", "evaluations", "integration", "intelligence", "fixtures/golden", "verification/crosshair",
    "tests/test_wm2_06_kimi_author.py", "tests/test_wm2_06_kimi_gate0.py",
)
GUARDS = "generators/v2/kimi_guards.py"
ANSWERS = "generators/v2/kimi_answers.py"
AUTHOR = "generators/v2/kimi_author.py"
SYNC = "generators/v2/kimi_cache_sync.py"
GATE0 = "generators/v2/kimi_gate0.py"
PILOT = "generators/v2/kimi_pilot.py"
CROSSHAIR = "check_wm2_kimi"

MODEL, CAPS, RETRY = f"{SUITE}.ModelRuleTests", f"{SUITE}.CapTests", f"{SUITE}.RetryTests"
ANSWER, CACHE, SYNCED = f"{SUITE}.AnswerCheckTests", f"{SUITE}.CacheTests", f"{SUITE}.CacheSyncTests"
STREAM, SESSION, LIVE, LEDGER = f"{SUITE}.StreamTests", f"{SUITE}.SessionTests", f"{SUITE}.LiveCallTests", f"{SUITE}.HiddenLedgerTests"

CONTROLS = (
    # The six changes that issue 269 names.
    Control("future-token-accepted", "A brief that holds a fact from after the cutoff is never sent",
            ANSWERS, "              if _flat(tidy(token)) in flat]", "              if False]",
            f"{ANSWER}.test_a_brief_that_leaks_is_never_sent", "'COMPLETE'"),
    Control("future-number-accepted", "A number from after the cutoff is refused, also when the brief leaks it",
            ANSWERS, "if Decimal(str(number)).copy_abs() in shown]", "if Decimal(str(number)).copy_abs() in ()]",
            f"{ANSWER}.test_a_brief_that_leaks_is_never_sent", "'COMPLETE'"),
    Control("changed-digit-accepted", "A number that is not in the brief is refused",
            ANSWERS, "for number in sorted(shown - known)]", "for number in ()]",
            f"{ANSWER}.test_a_changed_or_invented_number_is_refused", "the number 8.5 is not in the brief"),
    Control("thinking-text-accepted", "An answer that holds the model's thinking is refused",
            ANSWERS, "    return any(line in flat for line in", "    return any(False for line in",
            f"{ANSWER}.test_thinking_text_in_an_answer_is_refused", "('COMPLETE', {'ART-01'"),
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
            GUARDS, "    if effort != AUTHOR_EFFORT and not (failed and effort is None):", "    if effort is None and not failed:",
            f"{SESSION}.test_a_call_at_another_effort_is_refused_and_still_counted", "!= ('REFUSED'"),
    Control("other-model-not-refused", "An answer of another model stops the run",
            GUARDS, "    if not is_author_model(model) and not (failed and model is None):", "    if model is None and not failed:",
            "prop_an_answer_needs_the_author_on_record_boundary", "prop_an_answer_needs_the_author_on_record_boundary", CROSSHAIR),
    Control("unrecorded-effort-accepted", "An answer whose effort was not recorded does not count",
            GUARDS, "not (failed and effort is None)", "effort is not None",
            "prop_an_answer_needs_the_author_on_record_boundary", "prop_an_answer_needs_the_author_on_record_boundary", CROSSHAIR),
    Control("usage-record-model-not-read", "The model of a usage record counts",
            AUTHOR, "                    asked.append(_name(event.get(\"model\")))\n", "",
            f"{SESSION}.test_the_model_is_read_from_the_usage_record_too", "None != 'kimi-code/k3.1-pro'"),
    Control("output-not-capped", "Each call has an output cap",
            AUTHOR, "\"KIMI_MODEL_MAX_COMPLETION_TOKENS\": str(output_tokens)", "\"KIMI_MODEL_MAX_COMPLETION_TOKENS\": \"0\"",
            f"{LIVE}.test_the_command_has_no_tools_no_skills_and_a_fixed_effort", "'KIMI_MODEL_MAX_COMPLETION_TOKENS': '0'"),
    Control("output-cap-over-the-allowance", "The output cap keeps a call inside its chunk allowance",
            GUARDS, "(CHUNK_NANOS - given * PRICE_INPUT) // PRICE_OUTPUT", "CHUNK_NANOS // PRICE_OUTPUT",
            "prop_the_output_cap_keeps_the_allowance", "prop_the_output_cap_keeps_the_allowance", CROSSHAIR),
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
            AUTHOR, "            name, self.spent, self.calls, cut_off, self._earlier = _kept_run(", "            name, _, self.calls, cut_off, self._earlier = _kept_run(",
            f"{CAPS}.test_a_run_stops_before_its_cap_and_keeps_what_it_checked", "a resumed run goes on counting"),
    Control("cut-off-call-is-free", "A call that was cut off is charged its whole allowance",
            AUTHOR, "for _ in range(cut_off):", "for _ in range(0 * cut_off):",
            f"{CAPS}.test_a_call_that_was_cut_off_is_charged_its_whole_allowance", "Usage(input_tokens=10, cached_tokens=0"),
    Control("timeout-is-free", "A call that timed out is charged its whole allowance, whatever it had reported by then",
            AUTHOR, "            usage = guards.cut_off_usage(usage)\n", "            pass\n",
            f"{SESSION}.test_a_late_call_keeps_its_whole_charge", "Usage(input_tokens=500, cached_tokens=200, output_tokens=35"),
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
            ANSWERS, '        "decision_ids": doc["decision_ids"],\n',
            '        "decision_ids": doc["decision_ids"],\n        "rules": doc.get("validation_guards"),\n',
            f"{ANSWER}.test_the_guards_are_not_in_the_prompt", "unexpectedly found in"),
    Control("two-cutoffs-in-one-prompt", "No prompt mixes two cutoffs",
            AUTHOR, "batches.setdefault(f\"{doc['batch_key']} at {doc['timestamps']['authored_at']}\", [])", "batches.setdefault(\"all\", [])",
            f"{ANSWER}.test_no_prompt_mixes_two_cutoffs", "'ART-01', 'ART-02'"),
    Control("uncited-fact-accepted", "A fact to cite must be cited as given",
            ANSWERS, "        if not cited:\n", "        if False:\n",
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
            AUTHOR, 'if narrative_problems(doc, entry["narrative"]) == [] else', "if True else",
            f"{CACHE}.test_an_entry_edited_by_hand_is_checked_again", "'HIT' != 'MISS'"),
    Control("cache-in-a-tracked-folder", "No cache lands in a working tree of Git",
            AUTHOR, "if not own_hidden and (REPO_ROOT in folder.parents or _git_folder(folder) is not None):", "if False:",
            f"{CACHE}.test_no_cache_lands_in_a_tracked_folder", "AuthoringError not raised"),
    Control("hidden-marker-in-the-open-cache", "The observable cache takes no hidden marker",
            AUTHOR, "    if any(marker in body.lower() for marker in v1.HIDDEN_TRUTH_FORBIDDEN_MARKERS):\n", "    if False:\n",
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
    # What the first review of issue 269 found.
    Control("retry-note-repeats-a-secret", "No retry note repeats what a document of the chunk may not know",
            ANSWERS, "if not problem.startswith(\"it holds \") and any(_repeats(problem, doc) for doc in docs)", "if False",
            f"{ANSWER}.test_no_retry_note_or_report_repeats_what_the_author_may_not_know", "unexpectedly found in"),
    Control("message-names-the-token", "No message names a token from after the cutoff",
            ANSWERS, "[f\"it holds future token {place}\" for place", "[f\"it holds future token {token}\" for place",
            f"{ANSWER}.test_what_came_after_the_cutoff_is_refused", "it holds future token 1"),
    Control("batch-key-not-checked", "The name of the batch is checked like the rest of the brief",
            ANSWERS, "joined([doc[\"batch_key\"], spec])", "joined(spec)",
            f"{ANSWER}.test_a_brief_that_leaks_is_never_sent", "'COMPLETE'"),
    Control("sign-ignored", "A number that changed its sign is refused",
            ANSWERS, '            numbers[0] = numbers[0].copy_negate()\n', '            pass\n',
            f"{ANSWER}.test_another_form_of_a_number_does_not_pass", "Sulfur is -8.4 ppm."),
    Control("exponent-ignored", "A number is read with its power of ten",
            ANSWERS, '[Decimal(token["power"])], "", []', '[Decimal(re.split("[eE]", token["power"])[0])], "", []',
            f"{ANSWER}.test_a_number_is_read_with_its_sign_and_its_whole_form", "8.4e1"),
    Control("other-digits-accepted", "A digit outside 0 to 9 is refused",
            ANSWERS, "if tidy(narrative) != narrative or _odd_characters(prose, brief):", "if tidy(narrative) != narrative:",
            f"{ANSWER}.test_another_form_of_a_number_does_not_pass", "is not true"),
    Control("unknown-identifier-accepted", "An identifier that is not in the brief is refused",
            ANSWERS, "for name in sorted(identifiers_in(prose) - _parts_of(identifiers_in(brief)))]", "for name in ()]",
            f"{ANSWER}.test_an_identifier_that_is_not_in_the_brief_is_refused", "the identifier k-201 is not in the brief"),
    Control("text-fact-not-looked-for", "A text to cite must stand in the answer, not only its digits",
            ANSWERS, "_states(prose, value) if type(value) is str", "_states(prose, value) if False",
            f"{ANSWER}.test_text_facts_are_cited_as_given", "the fact status is not cited as given"),
    Control("shape-not-checked", "An answer of another shape is refused",
            ANSWERS, "if type(rows) is not list or len(rows) < fewest or not all(map(_is_text, rows)):", "if len(rows) < fewest:",
            f"{ANSWER}.test_an_answer_of_another_shape_is_refused", "{'body_paragraphs': 'ab'}"),
    Control("thinking-behind-an-escape", "Thinking text is found in the decoded answer",
            ANSWERS, "    flat = \" \".join(tidy(\"\\n\".join([text, *inside])).split())", "    flat = \" \".join(tidy(text).split())",
            f"{ANSWER}.test_thinking_text_is_found_behind_escapes_in_short_lines_and_by_the_words_of_the_prompt", "hold the lot"),
    Control("short-planning-line-accepted", "A short line that plans the answer counts as thinking",
            ANSWERS, "if len(line) >= 60 or len(line) >= 20 and _PLANNING.search(line))", "if len(line) >= 60)",
            f"{ANSWER}.test_thinking_text_is_found_behind_escapes_in_short_lines_and_by_the_words_of_the_prompt", "I should not name the retest."),
    Control("prompt-words-accepted", "A narrative that names a field of the prompt is refused",
            ANSWERS, "    if thinking_marks([prose]):\n", "    if False:\n",
            f"{ANSWER}.test_thinking_text_is_found_behind_escapes_in_short_lines_and_by_the_words_of_the_prompt", "the answer holds thinking text"),
    Control("unrecorded-model-in-the-header", "An entry whose model was not recorded does not count",
            GUARDS, "    if not is_author_model(record[\"resolved_model_id\"]):\n", "    if record[\"resolved_model_id\"] and not is_author_model(record[\"resolved_model_id\"]):\n",
            "prop_only_a_recorded_author_model_counts_boundary", "prop_only_a_recorded_author_model_counts_boundary", CROSSHAIR),
    Control("later-line-hides-another-model", "Another model in one line of the stream is not hidden by a later line",
            AUTHOR, "    odd = next((name for name in names if name is not None and not expected(name)), None)\n", "    odd = None\n",
            f"{STREAM}.test_a_later_line_does_not_hide_another_model", "'k3.1-pro' != 'k3'"),
    Control("missing-model-overlooked", "One usage record without a model makes the model unknown",
            AUTHOR, "    return odd or (names[-1] if names and None not in names else None)", "    return odd or next((name for name in reversed(names) if name), None)",
            f"{SESSION}.test_a_record_without_a_model_or_an_effort_makes_it_unknown", "is not None"),
    Control("cut-off-charge-over-the-reservation", "The charge of a cut-off call is what was reserved for it",
            GUARDS, "CUT_OFF_CALL = Usage(25_000, 0, 10_000, False)", "CUT_OFF_CALL = Usage(0, 20_000, 15_000, False)",
            "prop_a_cut_off_call_stays_inside_the_cap", "prop_a_cut_off_call_stays_inside_the_cap", CROSSHAIR),
    Control("part-of-the-tokens-taken-as-all", "A part of the tokens does not lower the charge of a cut-off call",
            GUARDS, "    return Usage(max(seen.input_tokens, CUT_OFF_CALL.input_tokens), seen.cached_tokens,", "    return Usage(seen.input_tokens, seen.cached_tokens,",
            "prop_a_cut_off_call_costs_its_whole_allowance", "prop_a_cut_off_call_costs_its_whole_allowance", CROSSHAIR),
    Control("failed-call-that-ran-is-free", "A failed call with a sign that the model worked is charged",
            AUTHOR, "        if result.failure and result.ran:", "        if False:",
            f"{SESSION}.test_a_failed_call_with_a_sign_of_work_is_charged", "Usage(input_tokens=0, cached_tokens=0, output_tokens=0"),
    Control("two-processes-in-one-run", "One process holds a run",
            AUTHOR, "            self._hold.execute(\"BEGIN EXCLUSIVE\")\n", "",
            f"{CAPS}.test_one_process_holds_a_run", "'Another process holds this run' not found in 'opened"),
    Control("incomplete-ledger-accepted", "A run ledger with a missing or negative field stops the run",
            AUTHOR, "    if not guards.usage_is_sound(spent) or any(", "    if any(",
            f"{CAPS}.test_a_run_ledger_that_cannot_be_read_stops_the_run", "AuthoringError not raised"),
    Control("failed-reservation-stays-open", "A call that could not be written down is not in flight",
            AUTHOR, "                self.in_flight -= 1  # the call does not start\n", "",
            f"{CAPS}.test_a_call_that_could_not_be_written_down_does_not_start", "1 != 0"),
    Control("stop-between-check-and-reservation", "No stop comes between the check and the reservation of a call",
            AUTHOR, "        with self._lock:\n            if not self.stopped and not self.ledger.open_call():", "        if True:\n            if not self.stopped and not self.ledger.open_call():",
            f"{CAPS}.test_no_call_starts_after_a_stop", "the run stopped while a call was being reserved"),
    Control("lasting-failure-stops-one-chunk", "Four waits that did not help stop the run",
            AUTHOR, "            if wait is None:  # four waits did not help, so the next chunk would not fare better\n                self.halt(RESUME_LATER)\n                continue\n",
            "            if wait is None:\n                report.stopped = \"the retries are used up\"\n                return None\n",
            f"{RETRY}.test_a_rate_limit_that_stays_stops_the_run_for_later", "'INCOMPLETE'"),
    Control("failures-counted-per-chunk", "Five failures in a row stop the run, also over several chunks",
            AUTHOR, "return self._failed_in_a_row > len(guards.BACKOFF_SECONDS)", "return False",
            f"{RETRY}.test_five_failures_in_a_row_stop_the_run_also_when_each_chunk_runs_out_first", "('INCOMPLETE', 8"),
    Control("marker-behind-an-escape", "A file the cache did not write in this form is not uploaded",
            SYNC, "        if entry_body(entry).encode(\"utf-8\") != body:\n", "        if False:\n",
            f"{SYNCED}.test_one_unsound_file_stops_the_upload", "AuthoringError not raised"),
    Control("entry-without-a-field-accepted", "An entry holds exactly its four fields",
            AUTHOR, "    if not isinstance(entry, Mapping) or set(entry) != {\"artifact_id\", \"provenance\", \"authored_at_run_utc\", \"narrative\"}:", "    if not isinstance(entry, Mapping):",
            f"{CACHE}.test_an_entry_edited_by_hand_is_checked_again", "'HIT' != 'MISS'"),
    Control("cache-follows-a-link", "The folder of a cache is no link",
            AUTHOR, "        if folder.resolve() != folder:\n", "        if False:\n",
            f"{CACHE}.test_a_link_does_not_lead_the_cache_elsewhere", "AuthoringError not raised"),
    Control("ledger-in-the-open-cache-by-hand", "An entry of the hidden ledger does not count in the observable cache",
            AUTHOR, "    if of_ledger != (kind == HIDDEN):\n", "    if False:\n",
            f"{CACHE}.test_the_observable_cache_takes_no_hidden_text", "AuthoringError not raised"),
    Control("gaps-of-the-pilot-ignored", "A pilot with a cached or missing document passes no gate but the first",
            GATE0, "    return gaps\n", "    return []\n",
            f"{GATE_SUITE}.test_a_cached_document_measures_nothing", "'live_model': 'NOT_ESTABLISHED'"),
    Control("ledger-call-not-judged", "The model of the hidden ledger counts for the pilot",
            GATE0, "    answered = [model for chunk in [*run.chunks, ledger] for _, model in chunk.answers]", "    answered = [model for chunk in run.chunks for _, model in chunk.answers]",
            f"{GATE_SUITE}.test_the_live_model_gate", "(4, 'k3')"),
    Control("unmeasured-time-accepted", "A time that is no number gives no projection",
            GATE0, "if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:", "if type(seconds) not in (int, float) or not math.isfinite(seconds):",
            f"{GATE_SUITE}.test_figures_that_were_not_measured_give_no_projection", ": -1.0"),
    Control("stopped-ledger-reported-as-complete", "A pilot whose hidden ledger stopped is not complete",
            PILOT, "            if report.problems:\n", "            if False:\n",
            f"{PILOT_SUITE}.test_a_ledger_that_stops_gives_the_receipt_its_status", "'COMPLETE'"),
    Control("hidden-context-checked-too-late", "A hidden context that is not usable costs nothing",
            PILOT, "    if problems:\n        raise author", "    if False:\n        raise author",
            f"{PILOT_SUITE}.test_a_hidden_context_that_is_not_usable_costs_nothing", "AssertionError: called"),
    # What the second independent review found.
    Control("text-around-the-object-accepted", "An answer is one JSON object and nothing around it",
            ANSWERS, "json.loads(fenced[1] if fenced else text, object", "json.loads(text[text.find(\"{\"):text.rfind(\"}\") + 1], object",
            f"{ANSWER}.test_text_around_the_object_is_refused", "ValueError not raised : I should keep"),
    Control("key-given-twice-accepted", "An answer that gives a key twice is refused",
            ANSWERS, "if len(dict(pairs)) != len(pairs):", "if False:",
            f"{ANSWER}.test_text_around_the_object_is_refused", "ValueError not raised : {\"a\": 1, \"a\": 2}"),
    Control("cost-of-a-cut-off-call-not-kept", "A cut-off call costs its reserved dollars also when it read many cached tokens",
            GUARDS, "max(seen.output_tokens, CUT_OFF_CALL.output_tokens), False)", "seen.output_tokens, False)",
            f"{CAPS}.test_a_part_of_the_tokens_does_not_lower_the_charge_of_a_cut_off_call", "output_tokens=9000, measured=False) != "),
    Control("failed-call-recorded-as-an-answer", "A call that failed before the model answered says nothing about the author",
            AUTHOR, "        return result, not result.failure\n", "        return result, True\n",
            f"{RETRY}.test_a_failure_before_the_answer_says_nothing_about_the_author", "('high', None)"),
    Control("retried-call-closes-the-gate", "A pilot with one retried call can still pass",
            AUTHOR, "        return result, not result.failure\n", "        return result, True\n",
            f"{PILOT_SUITE}.test_a_call_that_was_tried_again_does_not_close_the_gates", "'live_model': 'NOT_ESTABLISHED'"),
    Control("refused-answer-not-recorded", "An answer that names neither model nor effort is on record as refused",
            AUTHOR, "message=refused, ran=True), True\n", "message=refused, ran=True), bool(result.effort or result.resolved_model_id)\n",
            f"{SESSION}.test_every_transport_is_held_to_the_model_and_the_effort", "[] != [(None, None)]"),
    Control("tag-with-digits-first-not-seen", "A tag that starts with digits is an identifier",
            ANSWERS, '    if unit is None:\n        return [], stem, words\n', '    if unit is None:\n        return [], stem if stem[0].isalpha() else "", words\n',
            f"{ANSWER}.test_a_tag_that_starts_with_digits_or_has_dots_is_an_identifier", "510-P-0412 runs"),
    Control("dots-of-a-tag-ignored", "The site, unit and attribute of a tag belong to it",
            ANSWERS, '_REST = r"[0-9A-Za-z]*(?:[-_.][0-9A-Za-z]+)*"', '_REST = r"[0-9A-Za-z]*(?:[-_][0-9A-Za-z]+)*"',
            f"{ANSWER}.test_a_tag_that_starts_with_digits_or_has_dots_is_an_identifier", "REFA.DHT.FI_5101.PV reads"),
    Control("sign-of-a-text-fact-ignored", "A text to cite keeps the sign of its number",
            ANSWERS, '    held, wanted = tokens(text), tokens(value)\n', '    held, wanted = ([(kind, abs(item) if kind == "number" else item) for kind, item in tokens(given)] for given in (text, value))\n',
            f"{ANSWER}.test_a_text_fact_keeps_its_sign", "('-5.0 C', 'It is 5.0 C.')"),
    # Found by the third review.
    Control("small-number-read-as-a-tag", "A number with a negative power of ten is a number",
            ANSWERS, "(?P<power>{_POWER})", "(?P<power>(?!)x)",
            f"{ANSWER}.test_another_form_of_a_number_does_not_pass", "It is 0.0000084."),
    Control("digit-that-nobody-reads", "Each digit of a text belongs to a number or to an identifier",
            ANSWERS, "    stem = _WORDS_AFTER.sub(\"\", run)\n", "    stem = _WORDS_AFTER.sub(\"\", run)\n    if run.startswith(\".\"):\n        return [], \"\", []\n",
            f"{ANSWER}.test_every_digit_is_read_as_a_number_or_as_part_of_an_identifier", "is not true : "),
    Control("part-of-a-number-cited", "A text to cite is not found inside a longer number",
            ANSWERS, "    held, wanted = tokens(text), tokens(value)\n", "    if tidy(value) in text:\n        return True\n    held, wanted = tokens(text), tokens(value)\n",
            f"{ANSWER}.test_a_text_fact_keeps_its_sign", "('5.0 C', 'It is -5.0 C.')"),
    Control("sign-word-with-two-spaces-ignored", "The word minus counts with any space after it",
            ANSWERS, "(?:\\s|{_BEFORE_A_NUMBER})+)?", " \\$?)?",
            f"{ANSWER}.test_a_number_is_read_with_its_sign_and_its_whole_form", "minus  8"),
    Control("end-of-a-tag-dropped", "A word joined to a tag with an underscore belongs to the tag",
            ANSWERS, "_WORDS_AFTER = re.compile(r\"(?:-[A-Za-z]", "_WORDS_AFTER = re.compile(r\"(?:[-_][A-Za-z]",
            f"{ANSWER}.test_a_tag_that_starts_with_digits_or_has_dots_is_an_identifier", "FI_5101_val"),
    Control("unit-with-a-letter-not-a-tag", "A whole number with a capital letter is checked as a tag too",
            ANSWERS, "stem if tag else \"\"", "\"\"",
            f"{ANSWER}.test_a_tag_that_starts_with_digits_or_has_dots_is_an_identifier", "Unit 5A"),
    Control("field-nobody-asked-for-accepted", "An answer with a further key is refused",
            AUTHOR, "            if set(answer) - asked:\n", "            if False:\n",
            f"{ANSWER}.test_a_field_that_nobody_asked_for_is_refused", "('COMPLETE', 1, 1) != ('COMPLETE', 1, 2)"),
    # Found by the fourth review.
    Control("minus-before-a-word-dropped", "The word minus or negative stays when no number follows it",
            ANSWERS, "        elif token[\"word\"]:", "        elif False:",
            f"{ANSWER}.test_minus_before_a_word_stays_a_word", "('The unit shows positive margin.', 'negative margin')"),
    Control("sign-after-an-underscore-dropped", "A minus sign counts also behind an underscore",
            ANSWERS, "(?<![0-9A-Za-z)%])-", "(?<![0-9A-Za-z_)%])-",
            f"{ANSWER}.test_a_number_is_read_with_its_sign_and_its_whole_form", "_-8.5_"),
    Control("part-of-a-second-dropped", "The digits after the second of a time are read",
            ANSWERS, "re.findall(r\"[0-9.]+\", token[\"date\"])", "re.findall(r\"[0-9]+\", token[\"date\"].split(\".\")[0])",
            f"{ANSWER}.test_a_changed_digit_changes_what_is_read", "2028-04-01T05:30:07"),
    Control("other-dash-hides-a-token", "A future token written with another dash is found in the brief",
            ANSWERS, "    text = tidy(text)\n    low, flat", "    low, flat",
            f"{ANSWER}.test_a_brief_that_leaks_is_never_sent", "'COMPLETE'"),
    Control("invisible-character-accepted", "A brief with an invisible character is not sent",
            ANSWERS, "if any(unicodedata.category(mark) == \"Cf\" for mark in text):", "if False:",
            f"{ANSWER}.test_a_brief_that_leaks_is_never_sent", "'COMPLETE'"),
    # Found by the fifth review.
    Control("sign-word-after-an-underscore-dropped", "The word minus counts also behind an underscore",
            ANSWERS, "|(?<![0-9A-Za-z])(?P<word>", "|\\b(?P<word>",
            f"{ANSWER}.test_a_number_is_read_with_its_sign_and_its_whole_form", "_minus 8.4_"),
    Control("mark-between-sign-and-number-hides-the-sign", "A sign counts also when a mark such as * stands before the number",
            ANSWERS, "_BEFORE_A_NUMBER = r\"[$*_~`'\\\"(\\[]\"", "_BEFORE_A_NUMBER = r\"[$]\"",
            f"{ANSWER}.test_a_number_is_read_with_its_sign_and_its_whole_form", "minus **8.4**"),
    Control("field-reads-on-into-the-next", "A word at the end of one field does not change the next one",
            ANSWERS, "    return \"\\n|\\n\".join(strings(value))", "    return \"\\n\".join(strings(value))",
            f"{ANSWER}.test_no_field_reads_on_into_the_next", "['The pressure is negative', '5.0 C at the outlet']"),
    Control("answer-out-of-form-not-counted", "An answer with more than the form it was asked for is counted",
            AUTHOR, "bool(unread) or not in_form(answer, dict.fromkeys(asked, NARRATIVE_FORM))", "bool(unread)",
            f"{ANSWER}.test_a_field_that_nobody_asked_for_is_refused", "('COMPLETE', 0, 2) != ('COMPLETE', 1, 2)"),
    Control("text-around-the-object-not-counted", "An answer with text around its object is counted",
            AUTHOR, "bool(unread) or not in_form(", "not in_form(",
            f"{ANSWER}.test_text_around_the_object_is_refused", "('COMPLETE', 0, 2) != ('COMPLETE', 1, 2)"),
    Control("ledger-out-of-form-not-counted", "A hidden ledger with more than its three lists is counted",
            AUTHOR, "        report.answers_out_of_form += not in_form(answer, {name:", "        report.answers_out_of_form += 0 * in_form(answer, {name:",
            f"{LEDGER}.test_thinking_text_in_the_ledger_is_counted", "(0, {}, 2) != (1, {}, 2)"),
    Control("key-inside-an-entry-not-seen", "The form holds for every entry of a list",
            ANSWERS, "return isinstance(answer, list) and all(in_form(item, asked[0]) for item in answer)", "return isinstance(answer, list)",
            f"{ANSWER}.test_an_answer_holds_nothing_outside_the_form_it_was_asked_for", "'note': 'Two.'"),
    Control("object-in-place-of-a-text-not-seen", "An object where a text was asked for is outside the form",
            ANSWERS, "    return not any(isinstance(item, (Mapping, list)) for item in (answer if isinstance(answer, list) else [answer]))\n", "    return True\n",
            f"{ANSWER}.test_an_answer_holds_nothing_outside_the_form_it_was_asked_for", "'text': {'summary': 'Two.'}"),
    Control("answers-out-of-form-pass-the-gate", "An answer out of form leaves the reasoning gate open",
            GATE0, "if leaks else [], [*gaps, *unknown])", "if leaks else [], gaps)",
            f"{PILOT_SUITE}.test_text_before_the_object_leaves_the_reasoning_gate_open", "('COMPLETE', 'PASS', True) != ('COMPLETE', 'NOT_ESTABLISHED', False)"),
    Control("refusal-hidden-by-the-fifth-failure", "A wrong model on the fifth failure is a refusal and not a wait",
            AUTHOR, "            if result.failure == guards.FATAL:  # first", "            if result.failure == guards.FATAL and not too_many:  # first",
            f"{RETRY}.test_a_wrong_model_after_five_failures_is_a_refusal", "'RESUME_LATER'"),
    Control("reason-on-the-other-output-ignored", "The reason of a failure may be on either output",
            AUTHOR, "(done.stderr, _said_by_the_cli(done.stdout))", "(done.stderr or done.stdout,)",
            f"{LIVE}.test_the_reason_of_a_failure_is_read_from_both_outputs", "'TRANSIENT' != 'RATE_LIMITED'"),
    Control("answer-read-as-a-reason", "The words of the model are no reason of a failure",
            AUTHOR, "        return isinstance(event, dict) and (event.get(\"role\") == \"assistant\" or \"usage\" in event)\n", "        return False\n",
            f"{LIVE}.test_the_reason_of_a_failure_is_read_from_both_outputs", "'WINDOW_EXHAUSTED' != 'TRANSIENT'"),
    Control("paid-refusals-not-counted", "Five paid refusals in a row stop the run",
            AUTHOR, "if failure == guards.TRANSIENT or failure and usage.tokens:", "if failure == guards.TRANSIENT:",
            f"{RETRY}.test_five_paid_refusals_in_a_row_stop_the_run_too", "'INCOMPLETE', 8"),
    Control("refusal-hidden-by-an-earlier-stop", "A refusal is reported also when the run was stopping already",
            AUTHOR, "self.stopped = status if status == REFUSED else self.stopped or status", "self.stopped = self.stopped or status",
            f"{RETRY}.test_a_refusal_is_not_hidden_by_an_earlier_stop", "'RESUME_LATER' != 'REFUSED'"),
    Control("report-repeats-a-secret-of-a-sibling", "The report names nothing that another document of the chunk may not know",
            AUTHOR, "report.problems[name] = fit_to_tell(problems, chunk)", "report.problems[name] = problems",
            f"{ANSWER}.test_no_retry_note_or_report_repeats_what_the_author_may_not_know", "unexpectedly found in"),
    Control("unreadable-entry-stops-the-run", "An entry with a value that is no number is a miss",
            AUTHOR, "            return None if entry_problems(entry, self.kind) else entry\n        except (OSError, ValueError, RecursionError):\n            return None\n",
            "        except (OSError, ValueError, RecursionError):\n            return None\n        try:\n            return None if entry_problems(entry, self.kind) else entry\n"
            "        except ValueError as exc:\n            raise AssertionError(\"the entry stopped the run\") from exc\n",
            f"{CACHE}.test_an_entry_edited_by_hand_is_checked_again", "the entry stopped the run"),
    Control("linked-entry-read", "An entry that is a link is a miss",
            AUTHOR, "entry = None if path.is_symlink() else json.loads", "entry = json.loads",
            f"{CACHE}.test_an_entry_that_is_a_link_is_neither_read_nor_sent", "'HIT' != 'MISS'"),
    Control("linked-entry-sent", "An entry that is a link is not uploaded",
            SYNC, "if any(path.is_symlink() for path in paths):", "if False:",
            f"{CACHE}.test_an_entry_that_is_a_link_is_neither_read_nor_sent", "AuthoringError not raised"),
    Control("version-not-checked-before-paying", "A run without a CLI version makes no call",
            AUTHOR, '    if not guards.is_text(version):', '    if False:',
            f"{LEDGER}.test_a_run_whose_entries_could_not_be_kept_pays_nothing", "AuthoringError not raised"),
    Control("receipt-written-after-the-run-is-let-go", "The receipt is written while the run is held",
            PILOT, "        partial = run_dir / \"receipt.partial\"\n", "        ledger.close()\n        partial = run_dir / \"receipt.partial\"\n",
            f"{PILOT_SUITE}.test_the_receipt_is_written_whole_while_the_run_is_held", "AuthoringError not raised"),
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
