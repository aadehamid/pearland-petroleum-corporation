"""Run the World Model v2 Branch runtime negative controls on a disposable copy (issue 267).

Each control changes one piece of the shipped code in a temporary copy of the files it needs,
runs the test that should notice, and requires that test to fail by assertion. The change is
then undone and the same test must pass. The working tree is never changed.

The engine is the one issue 264 added in ``scripts/wm2_mutation_controls.py``: a control that
cannot be applied exactly once, a test that errors instead of failing, a test that still passes
on the changed copy, or a test that fails without printing the text the control expects is
reported as a failed control. Controls marked with a CrossHair module are detected by a
CrossHair counterexample for the named property.

Usage: python3 -m scripts.wm2_04_mutation_controls [--evidence DIR]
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
LEDGER = "tests.test_wm2_04_subledger"
RUNTIME = "tests.test_wm2_04_runtime"
COPIED = (
    "integration/__init__.py", "integration/outbox_inbox_service.py", "integration/v2", "evaluations", "generators", "lakehouse",
    "schemas",
    "fixtures/golden", "scripts/check.sh", "verification/crosshair", "verification/z3/test_wm2_close_gate.py",
    "tests/test_wm2_04_subledger.py", "tests/test_wm2_04_runtime.py",
)

SUBLEDGER = "integration/v2/subledger.py"
AUTHORITY = "integration/v2/state_authority.py"
QUEUE = "integration/v2/resource_queue.py"
OUTBOX = "integration/v2/finance_outbox.py"
TIERS = "integration/v2/fidelity_tiers.py"
BRANCH = "integration/v2/branch_runtime.py"
RECORDS = "integration/v2/runtime_records.py"
CROSSHAIR = "check_wm2_runtime"

BUS = f"{RUNTIME}.StateAuthorityTests"
WAIT = f"{RUNTIME}.ResourceQueueTests"
ROWS = f"{RUNTIME}.FinanceOutboxTests"
TIER = f"{RUNTIME}.FidelityTierTests"
RUN = f"{RUNTIME}.BranchRuntimeTests"
QUALITY = f"{RUN}.test_a_lot_leaves_quality_hold_only_by_a_release_authorization_in_force"

CONTROLS = (
    # -- the five changes issue 267 names ---------------------------------------------------------
    Control("one-cent-imbalance-closes", "A journal one cent out of balance does not close",
            SUBLEDGER, "    if type(imbalance) is not int or imbalance != 0:", "    if type(imbalance) is not int or abs(imbalance) > 1:",
            f"{LEDGER}.CloseTests.test_a_journal_one_cent_out_of_balance_does_not_close", 'a journal one cent out of balance took its final close'),
    Control("unknown-cost-counts-as-zero", "A receipt without a cost is not valued, and an unknown cost is never 0",
            SUBLEDGER, '            if movement["kind"] == "RECEIPT" and movement["unit_cost_cents"] is None:\n                break\n            amounts',
            '            if movement["kind"] == "RECEIPT" and movement["unit_cost_cents"] is None:\n                movement = {**movement, "unit_cost_cents": Fraction(0)}\n            amounts',
            f"{LEDGER}.HandLedgerTests.test_an_unknown_cost_posts_nothing_holds_what_follows_and_blocks_the_close", 'a receipt without a cost was valued, as if an unknown cost were 0'),
    Control("tier-jump-over-tolerance-accepted", "A total that moves by more than its tolerance at a change of tier is a violation",
            TIERS, "    held = jump <= tolerance\n", "    held = jump <= tolerance * 10\n",
            f"{TIER}.test_a_handoff_holds_at_the_tolerance_and_stops_the_run_just_past_it", "('PASS', []) != ('VIOLATION', ['mass_kg'])"),
    Control("dropped-restore-tail-accepted", "A restored database without the recorded outbox tail raises RECOVERY_GAP",
            OUTBOX, '        if row is None:\n            have = self._last_row()["sequence"]',
            '        if row is None:\n            return\n            have = self._last_row()["sequence"]',
            f"{ROWS}.test_a_restored_database_without_the_recorded_tail_raises_recovery_gap", 'a restored database without the recorded tail was accepted'),
    Control("non-writer-mutation-kept", "A command that changes state of another domain is rolled back",
            AUTHORITY, "        strangers = [name for name in self._changed(before) if self._owners[name] != target]",
            "        strangers = []",
            f"{BUS}.test_a_command_that_changes_state_of_another_domain_is_rolled_back", 'a command changed state of another domain and was applied'),
    # -- money ------------------------------------------------------------------------------------
    Control("close-gate-forgets-the-unknown-costs", "An open UNKNOWN_COST hold blocks the close",
            SUBLEDGER, '        if hold["period"] <= period:', "        if False:",
            f"{LEDGER}.HandLedgerTests.test_an_unknown_cost_posts_nothing_holds_what_follows_and_blocks_the_close", 'a period with an unknown cost took its final close'),
    Control("movement-takes-the-name-of-an-entry", "A movement whose entry identifier is taken is refused before it is recorded",
            SUBLEDGER, "        if MOVEMENT_ENTRY + movement_id in self._by_id:", "        if False:",
            f"{LEDGER}.AmountTests.test_no_direct_entry_takes_the_name_of_a_movement_and_a_refused_call_leaves_no_trace",
            "a movement was recorded whose entry can never post"),
    Control("direct-entry-takes-the-name-of-a-movement", "A direct entry does not take the identifier or the key of a movement's entry",
            SUBLEDGER, "            if (type(key) is str and key.startswith(MOVEMENT_KEY)) or (", "            if False and (",
            f"{LEDGER}.AmountTests.test_no_direct_entry_takes_the_name_of_a_movement_and_a_refused_call_leaves_no_trace",
            "a direct entry took the name of a movement"),
    Control("planned-entry-not-checked", "Every entry a cost gives is checked before the first one posts",
            SUBLEDGER, '            if entry["lines"] and self._check(entry) is not None:', "            if False:",
            f"{LEDGER}.AmountTests.test_no_direct_entry_takes_the_name_of_a_movement_and_a_refused_call_leaves_no_trace",
            "an entry was posted over the identifier of another one"),
    Control("half-rounds-up", "A half goes to the even cent",
            SUBLEDGER, "    if twice > amount.denominator or (twice == amount.denominator and whole % 2 == 1):",
            "    if twice >= amount.denominator:",
            f"{LEDGER}.AmountTests.test_the_ties_go_to_the_even_cent_and_an_inexact_amount_is_refused", '1 != 0 : 1/2'),
    Control("hold-of-an-earlier-period-forgotten", "An unknown cost of an earlier period blocks every later close",
            SUBLEDGER, '        if hold["period"] <= period:', '        if hold["period"] == period:',
            f"{LEDGER}.HandLedgerTests.test_a_hold_of_an_earlier_period_blocks_every_later_close", 'the hold of an earlier period no longer blocks the close'),
    Control("period-closes-out-of-order", "A period closes only after the period before it",
            SUBLEDGER, "                                     or _next_period(closed_periods[-1]) != period):",
            "                                     or False):",
            f"{LEDGER}.CloseTests.test_a_period_closes_once_in_order_and_then_takes_nothing", 'a period closed before the period before it'),
    Control("receivable-left-out-of-the-exposure", "The exposure of a credit check is the receivable plus the order",
            SUBLEDGER, "    exposure = receivable_cents + order_cents", "    exposure = order_cents",
            f"{LEDGER}.CreditTests.test_an_order_over_the_limit_is_denied_and_held", 'an order one cent over the credit limit was allowed'),
    Control("customer-without-a-limit-is-allowed", "A customer with no credit limit on record is denied",
            SUBLEDGER, '        return {**answer, "limit_cents": None, "decision": DENY, "reason": "NO_CREDIT_LIMIT_ON_RECORD"}',
            '        return {**answer, "limit_cents": None, "decision": ALLOW, "reason": "NO_CREDIT_LIMIT_ON_RECORD"}',
            f"{LEDGER}.CreditTests.test_an_order_over_the_limit_is_denied_and_held", 'a customer with no credit limit on record was allowed'),
    Control("override-ceiling-ignored", "An override lifts the limit only up to its ceiling",
            SUBLEDGER, '        if start <= at < end and exposure <= override["ceiling_cents"]:', "        if start <= at < end:",
            f"{LEDGER}.CreditTests.test_only_an_override_of_the_credit_manager_in_force_lifts_the_limit", 'an override lifted the limit past its ceiling'),
    Control("override-counts-at-its-end", "An override gives nothing from its valid_until on",
            SUBLEDGER, '        if start <= at < end and exposure <= override["ceiling_cents"]:',
            '        if start <= at <= end and exposure <= override["ceiling_cents"]:',
            f"{LEDGER}.CreditTests.test_only_an_override_of_the_credit_manager_in_force_lifts_the_limit", 'an override that ended lifts the limit'),
    # -- the single-writer matrix and the command bus ----------------------------------------------
    Control("any-domain-sends-any-command", "A command comes only from the domains its type names",
            AUTHORITY, '    if is_domain(envelope["source_domain"]) and envelope["source_domain"] not in sources:', "    if False:",
            f"{BUS}.test_a_refused_command_leaves_a_rejection_record_and_changes_nothing", 'a domain that does not send the command had it applied'),
    Control("envelope-takes-extra-fields", "A command has exactly its envelope fields",
            AUTHORITY, "    if set(envelope) != _ENVELOPE_KEYS:", "    if not _ENVELOPE_KEYS <= set(envelope):",
            f"{BUS}.test_a_command_has_exactly_the_five_envelope_fields_its_type_and_its_payload", 'a command with an extra field was accepted'),
    Control("gate-takes-another-kind-of-record", "A gated command takes only a reference of its own kind",
            AUTHORITY, '    elif reference["kind"] != gate or not _named(reference["id"]):', '    elif not _named(reference["id"]):',
            f"{BUS}.test_a_gated_command_needs_a_reference_of_its_own_kind_and_an_ungated_one_carries_none", "[] is not true : {'kind': 'ACCESS_GRANT', 'id': 'REL-1'}"),
    Control("same-command-applies-twice", "The same command applies once",
            AUTHORITY, "        if known is not None:\n            if known[\"command_sha256\"] == content:",
            "        if known is not None and known[\"command_sha256\"] != content:\n            if known[\"command_sha256\"] == content:",
            f"{BUS}.test_the_same_command_applies_once_and_a_key_with_other_content_is_quarantined", 'the same command was applied a second time'),
    Control("other-content-replaces-the-first", "A key used for another command is quarantined",
            AUTHORITY, '            return self._record(QUARANTINED, envelope, ["idempotency_key: the key was used for another command"])',
            "            pass",
            f"{BUS}.test_the_same_command_applies_once_and_a_key_with_other_content_is_quarantined", 'a key used for another command was not quarantined'),
    Control("failed-handler-keeps-its-changes", "A handler that fails is rolled back",
            AUTHORITY, '            self._restore(before)\n            return self._record(ROLLED_BACK, envelope, [f"handler: {type(exc).__name__}: {exc}"])',
            '            return self._record(ROLLED_BACK, envelope, [f"handler: {type(exc).__name__}: {exc}"])',
            f"{BUS}.test_a_handler_that_fails_is_rolled_back_to_the_bytes_before_the_command", 'a handler that failed left its change behind'),
    Control("half-restored-branch-goes-on", "A companion that cannot be restored stops the Branch",
            AUTHORITY, "        if changed:\n            raise RollbackFailure(", "        if False:\n            raise RollbackFailure(",
            f"{BUS}.test_a_companion_that_cannot_be_restored_stops_the_branch", 'a companion that was not restored let the Branch go on'),
    Control("truthy-answer-opens-a-gate", "Only the answer True of the authorizer opens a gate",
            AUTHORITY, "            if allowed is not True:", "            if not allowed:",
            f"{BUS}.test_a_gated_command_applies_only_when_its_authorizer_says_true", 'the authorizer answered 1'),
    Control("gate-without-an-authorizer-is-open", "A gate that no authorizer checks stays shut",
            AUTHORITY, "allowed = authorizer(copy.deepcopy(envelope), self._companions) if authorizer is not None else False",
            "allowed = authorizer(copy.deepcopy(envelope), self._companions) if authorizer is not None else True",
            f"{BUS}.test_a_gated_command_applies_only_when_its_authorizer_says_true", 'no authorizer at all'),
    Control("authorizer-that-fails-opens-the-gate", "An authorizer that cannot check the record refuses the command",
            AUTHORITY, "            except Exception as exc:\n                allowed = False", "            except Exception as exc:\n                allowed = True",
            f"{BUS}.test_a_gated_command_applies_only_when_its_authorizer_says_true", 'an authorizer that failed opened the gate'),
    Control("authorizer-changes-state", "An authorizer that changes state is undone and its command is refused",
            AUTHORITY, "            if changed:  # an authorizer answers a question. It writes nothing.",
            '            if changed and allowed is True:',
            f"{BUS}.test_an_authorizer_that_writes_is_undone_and_its_command_is_refused", 'an authorizer that answered False left its change behind'),
    Control("authorizer-edits-the-command", "An authorizer gets its own copy of the command",
            AUTHORITY, "allowed = authorizer(copy.deepcopy(envelope), self._companions)", "allowed = authorizer(envelope, self._companions)",
            f"{BUS}.test_an_authorizer_that_writes_is_undone_and_its_command_is_refused", 'an authorizer changed the command the handler got'),
    Control("command-log-of-another-branch-restored", "A command log is restored only on its own Branch",
            AUTHORITY, '            if record["branch_id"] != (self.branch_id if branch_id is None else branch_id):', "            if False:",
            f"{BUS}.test_the_command_log_is_restored_only_from_its_own_canonical_bytes", 'the command log of another Branch was restored'),
    # -- the resource queue ------------------------------------------------------------------------
    Control("standard-work-in-the-rush-lane", "The rush lane serves rush work and more urgent work only",
            QUEUE, "    return PRIORITY[priority_class] <= PRIORITY[slot_class]", "    return True",
            f"{WAIT}.test_the_rush_lane_serves_rush_work_only_and_a_rush_sample_may_use_a_standard_lane", 'the rush lane took work that is not rush work'),
    Control("rush-work-interrupts", "Only SAFETY, TRIP, BREAKDOWN and QUALITY_HOLD interrupt work",
            QUEUE, "    return arriving_class in INTERRUPT_CLASSES and working_class in PRIORITY and working_class not in INTERRUPT_CLASSES",
            "    return arriving_class in PRIORITY and working_class in PRIORITY and PRIORITY[arriving_class] < PRIORITY[working_class]",
            f"{WAIT}.test_only_safety_trip_breakdown_and_quality_hold_interrupt_work", 'rush work interrupted standard work'),
    Control("interrupted-work-starts-over", "Interrupted work goes on with the time it had left",
            QUEUE, '                victim["remaining_micros"] = victim["ends_at_micros"] - at\n', "",
            f"{WAIT}.test_only_safety_trip_breakdown_and_quality_hold_interrupt_work", 'interrupted work lost the time it had been served'),
    Control("timeout-leaves-no-event", "A request that runs out of patience leaves with an event",
            QUEUE, "                self._event(TIMED_OUT, item, at, waited_micros=waited)\n", "",
            f"{WAIT}.test_a_request_that_balks_or_runs_out_of_patience_leaves_with_an_event", 'a request ran out of patience without an event'),
    Control("patience-ends-one-instant-late", "Patience ends at its last instant",
            QUEUE, "    return patience is not None and now - enqueued_at >= patience", "    return patience is not None and now - enqueued_at > patience",
            f"{WAIT}.test_a_request_that_balks_or_runs_out_of_patience_leaves_with_an_event", 'patience ends at its last instant'),
    Control("missed-window-reported-late", "A window that closes is reported at the instant it closes",
            QUEUE, "            if self._open_window(item) is not None and at >= self._open_window(item):",
            "            if self._open_window(item) is not None and at > self._open_window(item):",
            f"{WAIT}.test_a_missed_window_is_an_event_and_a_requeued_request_keeps_its_place_and_its_wait", 'a window that closed was not reported at the instant it closed'),
    Control("whole-wait-is-chargeable", "Only the wait past the free time is chargeable",
            QUEUE, "    return max(0, waited_micros - free_wait_micros)", "    return waited_micros",
            f"{WAIT}.test_a_wait_past_the_free_time_is_chargeable", 'laytime runs from the notice plus six hours'),
    Control("interrupted-work-runs-out-of-patience", "Patience ends with the first start",
            QUEUE, '            if not item["preemptions"] and left_waiting(', "            if left_waiting(",
            f"{WAIT}.test_interrupted_work_goes_on_past_its_patience_and_its_window", 'work that had started left by its patience'),
    Control("interrupted-work-misses-its-window", "The window ends with the first start",
            QUEUE, '        return None if item["preemptions"] else item["window_until_micros"]', '        return item["window_until_micros"]',
            f"{WAIT}.test_interrupted_work_goes_on_past_its_patience_and_its_window", 'work that had started left by its window'),
    Control("served-time-counts-as-a-wait", "The time a request was served is no wait",
            QUEUE, '        return item["waited_micros"] + (0 if since is None else at - since)', '        return at - item["enqueued_at_micros"]',
            f"{WAIT}.test_the_time_a_request_is_served_is_no_wait_and_no_wait_is_charged_twice", 'eight hours at the berth were charged as a wait'),
    Control("wait-charged-twice", "Each start charges only the wait no earlier start charged",
            QUEUE, "chargeable_wait_micros(waited, free_wait) - chargeable_wait_micros(earlier, free_wait),", "chargeable_wait_micros(waited, free_wait),",
            f"{WAIT}.test_the_time_a_request_is_served_is_no_wait_and_no_wait_is_charged_twice", 'a wait that an earlier start charged was charged again'),
    Control("wait-not-compared-with-the-events", "The wait of a request is the time its events say it spent in the queue",
            QUEUE, '            if (since, waited) != (item["waiting_since_micros"], item["waited_micros"]):', "            if False:",
            f"{WAIT}.test_the_time_a_request_is_served_is_no_wait_and_no_wait_is_charged_twice", 'a wait that its events do not give was not reported'),
    Control("started-work-that-left-not-reported", "The record says when work that had started left as if it never had",
            QUEUE, "            if STARTED in names and any(name in (TIMED_OUT, MISSED_WINDOW)", "            if False and any(name in (TIMED_OUT, MISSED_WINDOW)",
            f"{WAIT}.test_the_record_says_when_work_that_had_started_left_as_if_it_never_had", 'work that had started timed out and the record did not say so'),
    Control("escalation-repeats", "A waiting request escalates once",
            QUEUE, '            if after is not None and not item["escalated"] and waited >= after:', "            if after is not None and waited >= after:",
            f"{WAIT}.test_a_waiting_request_escalates_once_and_stays_in_the_queue", 'a request escalates once'),
    Control("permit-lead-ignored", "Maintenance waits for its permit lead",
            QUEUE, '        lead = self.resources[item["resource_id"]]["lead_micros"]', "        lead = 0",
            f"{WAIT}.test_maintenance_waits_for_its_permit_lead_and_for_the_daily_cap_of_its_craft", 'nothing starts before the permit lead'),
    Control("daily-cap-ignored", "Maintenance waits for the daily cap of its craft",
            QUEUE, " or self._capped_until(item, at) is not None:", ":",
            f"{WAIT}.test_maintenance_waits_for_its_permit_lead_and_for_the_daily_cap_of_its_craft", 'more work started than the daily cap of the craft allows'),
    Control("queue-order-by-arrival-only", "A queue serves by priority before arrival time",
            QUEUE, "    return (priority, enqueued_at_micros, slot)", "    return (0, enqueued_at_micros, slot)",
            f"{WAIT}.test_requests_are_served_by_priority_then_arrival_time_then_arrival_number", 'requests are ordered by priority first'),
    # -- the finance outbox ------------------------------------------------------------------------
    Control("tail-of-another-content-accepted", "A restored outbox row that differs from the recorded one raises RECOVERY_GAP",
            OUTBOX, '        if row[0] != head["row_sha256"]:', "        if False:",
            f"{ROWS}.test_a_restored_database_without_the_recorded_tail_raises_recovery_gap", 'a tail row of other content was accepted'),
    Control("row-overtakes-a-waiting-row", "Nothing overtakes a row that could not be sent",
            OUTBOX, "            if status == PENDING:\n                break", "            if status == PENDING:\n                pass",
            f"{ROWS}.test_a_transient_error_keeps_the_order_and_any_other_error_dead_letters_the_row", 'a row overtook the row that could not be sent'),
    Control("fatal-error-retried-forever", "An error that is not transient dead-letters the row",
            OUTBOX, '                status, error = DEAD_LETTERED, f"NON_TRANSIENT: {type(exc).__name__}"',
            '                status, error = PENDING, f"NON_TRANSIENT: {type(exc).__name__}"',
            f"{ROWS}.test_a_transient_error_keeps_the_order_and_any_other_error_dead_letters_the_row", 'an error that is not transient was tried again'),
    Control("answer-without-a-posting-id-is-posted", "A row is posted only with the posting identifier of the finance system",
            OUTBOX, "                if _named(posting):", "                if True:",
            f"{ROWS}.test_a_transient_error_keeps_the_order_and_any_other_error_dead_letters_the_row", 'an answer without a posting identifier was taken as posted'),
    Control("key-reused-for-another-payload", "An idempotency key carries one payload",
            OUTBOX, '                if row is not None and row["payload_sha256"] != digest:', "                if False:",
            f"{ROWS}.test_the_same_key_and_payload_is_one_row_and_another_payload_is_refused", 'an idempotency key took a second payload'),
    Control("edited-payload-keeps-the-chain", "A row whose payload was edited breaks the chain",
            OUTBOX, '        if not canonical or _sha256(row["payload_json"].encode("utf-8")) != row["payload_sha256"]:', "        if not canonical:",
            f"{ROWS}.test_an_edited_or_missing_row_breaks_the_chain", 'an edited payload kept the chain'),
    Control("missing-row-keeps-the-chain", "A missing row breaks the chain",
            OUTBOX, '        if row["previous_row_sha256"] != previous or row["row_sha256"] != row_sha256(\n'
            '                branch_id, index, row["idempotency_key"], row["payload_sha256"], previous):', "        if False:",
            f"{ROWS}.test_an_edited_or_missing_row_breaks_the_chain", 'a row was deleted, the next one took its number and nobody noticed'),
    Control("refused-group-keeps-its-first-rows", "Several rows are added together or not at all",
            OUTBOX, '            self.conn.execute("ROLLBACK")\n            raise\n        self.confirmed = confirmed\n        return rows', '            self.conn.execute("COMMIT")\n            raise\n        self.confirmed = confirmed\n        return rows',
            f"{ROWS}.test_several_rows_are_added_together_or_not_at_all", 'a row was kept from a group that was refused'),
    # -- the fidelity tiers ------------------------------------------------------------------------
    Control("tank-moves-while-the-total-holds", "Each tank is held to the mass tolerance at a change of tier",
            TIERS, "        held = jump <= RELATIVE_TOLERANCE[MASS]", "        held = True",
            f"{RUN}.test_a_jump_at_a_change_of_tier_stops_the_run", 'a tank jumped at the change of tier and the run went on'),
    Control("handoff-record-not-enforced", "A handoff that did not hold stops the run",
            BRANCH, "                mass_parts_before=tanks, mass_parts_after=self._tank_masses())\n            tiers.require_pass(record)\n",
            "                mass_parts_before=tanks, mass_parts_after=self._tank_masses())\n",
            f"{RUN}.test_a_jump_at_a_change_of_tier_stops_the_run", 'a tank jumped at the change of tier and the run went on'),
    Control("failed-handoff-keeps-the-new-tier", "A handoff that did not hold leaves the Branch in the tier it had",
            BRANCH, "            self.tier_log.tier, self.kernel.step_seconds = leaving, step_seconds\n", "",
            f"{RUN}.test_a_jump_at_a_change_of_tier_stops_the_run", 'the Branch changed its tier at a handoff that did not hold'),
    Control("stopped-branch-goes-on", "A Branch that stopped at a check takes no further step",
            BRANCH, "        if self.halted is not None:\n            raise BranchHalted(", "        if False:\n            raise BranchHalted(",
            f"{RUN}.test_a_tier_d_window_is_logged_with_its_residuals_and_a_residual_past_tolerance_stops_the_run",
            'the Branch went on after a Tier D window that did not hold'),
    Control("input-due-now-hides-the-next-one", "The clock stops at the first input after now, also when others are due now",
            BRANCH, "                                                      for event in self.kernel._scheduled) if moment > now), None)",
            "                                                      for event in self.kernel._scheduled[:1]) if moment > now), None)",
            f"{RUN}.test_an_input_due_now_does_not_hide_a_later_one", 'a sound run was stopped, because an input due now hid the next one'),
    Control("missing-side-is-not-evaluated", "A total with one side missing is a violation",
            TIERS, "    if before is None and after is None:", "    if before is None or after is None:",
            f"{TIER}.test_a_number_that_is_not_finite_or_a_side_that_is_missing_is_a_violation", 'the total after is None'),
    Control("unmodeled-quantity-passes", "A quantity no tier models is NOT_EVALUATED and never a pass",
            TIERS, '                "status": NOT_EVALUATED, "reason": "neither tier models this quantity"}',
            '                "status": PASS, "reason": "neither tier models this quantity"}',
            f"{TIER}.test_a_quantity_no_tier_models_is_reported_as_not_evaluated_and_never_as_a_pass", "[] != ['carbon_kg', 'energy_j', 'hydrogen_kg', 'sulfur_kg']"),
    Control("ledger-moves-by-a-cent-at-a-handoff", "The ledger moves by zero cents at a change of tier",
            TIERS, "GL_TOLERANCE_CENTS = 0", "GL_TOLERANCE_CENTS = 1",
            f"{TIER}.test_the_ledger_may_move_by_zero_cents_and_the_pending_state_by_nothing", "{'gl_imbalance_before_cents': 1, 'gl_imbalance_after_cents': 0}"),
    Control("pending-state-changes-at-a-handoff", "The pending state is the same before and after a change of tier",
            TIERS, "    pending_held = digests and pending_before_sha256 == pending_after_sha256", "    pending_held = digests",
            f"{TIER}.test_the_ledger_may_move_by_zero_cents_and_the_pending_state_by_nothing", "{'pending_after_sha256': 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'}"),
    Control("energy-tolerance-loosened", "Energy is held to 1e-4 at a change of tier",
            TIERS, "SULFUR: 1e-6, ENERGY: 1e-4}", "SULFUR: 1e-6, ENERGY: 1e-3}",
            f"{TIER}.test_a_handoff_holds_at_the_tolerance_and_stops_the_run_just_past_it", 'the handoff tolerances are not the ones the ticket fixes'),
    Control("scenario-window-closed-interval", "Tier C runs inside a half-open scenario window",
            TIERS, "any(start <= at < end for start, end in windows)", "any(start <= at <= end for start, end in windows)",
            f"{TIER}.test_tier_c_runs_inside_a_scenario_window_and_tier_r_outside", "['R', 'C', 'C', 'R', 'C', 'C', 'C'] != ['R', 'C', 'R', 'R', 'C', 'C', 'R']"),
    Control("clock-stops-at-a-boundary-in-the-past", "The master clock stops only at a boundary after now",
            TIERS, "        if now < candidate < best:", "        if candidate < best:",
            f"{TIER}.test_the_master_clock_stops_at_the_earliest_boundary_after_now", 'a boundary that is not after now is left out'),
    Control("grid-relative-to-now", "The grid of a tier is absolute",
            TIERS, "    return (at // step + 1) * step", "    return at + step",
            f"{TIER}.test_tier_r_steps_one_hour_and_tier_c_one_minute_on_an_absolute_grid", "'2026-05-06T17:20:30.000000Z' != '2026-05-06T17:00:00.000000Z'"),
    Control("negative-residual-passes", "A closure residual below zero is a violation",
            TIERS, "        held = _number(value) and 0 <= value <= tolerance", "        held = _number(value) and value <= tolerance",
            f"{TIER}.test_a_tier_d_window_holds_only_when_every_closure_residual_is_inside_its_tolerance", "('PASS', []) != ('VIOLATION', ['energy_rel_residual'])"),
    Control("record-without-a-status-passes", "A tier record without a status stops the run",
            TIERS, '    if record.get("status") != PASS:', '    if record.get("status") == VIOLATION:',
            f"{TIER}.test_a_tier_d_window_holds_only_when_every_closure_residual_is_inside_its_tolerance", 'a record without a status passed'),
    Control("tank-step-not-checked", "Every tank closes each step at the mass its flows give",
            BRANCH, "            if not tiers.tank_step_holds(expected, kernel.state.tanks[name].mass_kg):", "            if False:",
            f"{RUN}.test_every_tank_closes_each_step_at_the_mass_its_flows_give", 'a tank that lost mass inside a step went unnoticed'),
    # -- the Branch --------------------------------------------------------------------------------
    Control("any-domain-takes-any-part", "A domain is handed only the parts it writes",
            BRANCH, "        if name not in OWNERS or not sa.is_domain(domain) or OWNERS[name] != domain or name not in self.parts():",
            "        if name not in OWNERS or not sa.is_domain(domain) or name not in self.parts():",
            f"{RUN}.test_a_domain_writes_only_its_own_parts_and_commercial_reads_credit_as_a_copy", 'COMMERCIAL_CRM was handed subledger'),
    Control("release-outside-its-schema-clears-a-lot", "Only a Release Authorization that passes its schema clears a lot",
            BRANCH, '        if workforce.record_problems("release_authorization", release) or release["release_authorization_id"] != reference["id"]:',
            '        if release.get("release_authorization_id") != reference["id"]:',
            QUALITY, 'it lacks a field of its schema'),
    Control("release-under-another-identifier-clears-a-lot", "A release is the record its reference names",
            BRANCH, '        if workforce.record_problems("release_authorization", release) or release["release_authorization_id"] != reference["id"]:',
            '        if workforce.record_problems("release_authorization", release):',
            QUALITY, 'it is stored under another identifier'),
    Control("issuer-without-the-role-clears-a-lot", "The issuer of a release held the role the release names",
            BRANCH, '        if release["issuer_role"] not in workforce.deciding_roles(\n'
            '                self.workforce_slice, "ISSUE_RELEASE_AUTHORIZATION", None, release["recorded_at_utc"],\n'
            '                proposer_person_id=release["requested_by_person_id"], person_id=release["issuer_person_id"]):',
            "        if False:",
            QUALITY, 'its issuer does not hold the role it names'),
    Control("absent-holder-issues-a-release", "While the holder is out of office the delegate issues the release",
            BRANCH, '        if release["issuer_role"] not in workforce.deciding_roles(\n'
            '                self.workforce_slice, "ISSUE_RELEASE_AUTHORIZATION", None, release["recorded_at_utc"],\n'
            '                proposer_person_id=release["requested_by_person_id"], person_id=release["issuer_person_id"]):',
            '        if release["issuer_role"] not in workforce.roles_at(self.workforce_slice, release["issuer_person_id"], release["recorded_at_utc"]):',
            f"{RUN}.test_a_delegate_issues_a_release_while_the_holder_is_out_of_office",
            'the holder decides when present, and the delegate decides when the holder is out of office'),
    Control("stand-in-loses-their-own-role", "Somebody who decides at two seats may name either role",
            BRANCH, '        if release["issuer_role"] not in workforce.deciding_roles(\n'
            '                self.workforce_slice, "ISSUE_RELEASE_AUTHORIZATION", None, release["recorded_at_utc"],\n'
            '                proposer_person_id=release["requested_by_person_id"], person_id=release["issuer_person_id"]):',
            '        if release["issuer_role"] not in {workforce.seat_roles(self.workforce_slice)[step["position_id"]] for step in workforce.approval_route(\n'
            '                self.workforce_slice, "ISSUE_RELEASE_AUTHORIZATION", None, release["recorded_at_utc"], release["requested_by_person_id"])\n'
            '                if step["person_id"] == release["issuer_person_id"]}:',
            f"{RUN}.test_somebody_who_stands_in_for_another_seat_keeps_the_role_of_their_own", 'somebody who decides at two seats may name either role'),
    Control("hold-cleared-without-a-second-check", "The quality hold checks the release again when it clears",
            BRANCH, "        if type(release) is not dict or not authority.lot_release_in_force(",
            "        if type(release) is not dict or False and authority.lot_release_in_force(",
            QUALITY, 'an assay result cleared a lot'),
    Control("unknown-lot-is-released", "A lot that is not on record is not released",
            BRANCH, '        return RELEASED if lot is not None and _named(disposition) and disposition in lot["released_for"] else QUALITY_HOLD',
            '        return RELEASED if lot is None or disposition in lot["released_for"] else QUALITY_HOLD',
            QUALITY, 'an unknown lot is not released'),
    Control("swapped-part-passes-the-manifest", "A checkpoint part that is not the sealed bytes is refused",
            BRANCH, '            if listed[name] != {"sha256": _sha256(data), "bytes": len(data)}:', "            if False:",
            f"{RUN}.test_a_checkpoint_whose_parts_do_not_belong_together_is_refused", 'a part replaced by the same part of another run'),
    Control("edited-manifest-accepted", "A manifest whose SHA-256 does not match its content is refused",
            BRANCH, '        if manifest["manifest_sha256"] != _sha256(_canonical(body)):', "        if False:",
            f"{RUN}.test_a_checkpoint_whose_parts_do_not_belong_together_is_refused", 'the instant of the manifest changed'),
    Control("restore-with-another-workforce-slice", "A Branch is restored with the workforce slice it was sealed with",
            BRANCH, '        if manifest["inputs"] != {"workforce_slice_sha256": _sha256(_canonical(workforce_slice))}:', "        if False:",
            f"{RUN}.test_a_checkpoint_whose_parts_do_not_belong_together_is_refused", 'a Branch was restored with another workforce slice'),
    Control("runtime-restores-onto-a-shorter-outbox", "A Branch is not restored onto a database that lost outbox rows",
            OUTBOX, '        if row is None:\n            have = self._last_row()["sequence"]',
            '        if row is None:\n            return\n            have = self._last_row()["sequence"]',
            f"{RUN}.test_a_restore_onto_a_database_that_lost_outbox_rows_raises_recovery_gap", 'a Branch was restored onto a database that lost outbox rows'),
    Control("tier-d-window-outside-a-scenario", "A Tier D window lies inside one active scenario",
            BRANCH, "        if tiers.tier_at(now, self._windows) != tiers.TIER_C or tiers.next_tier_change(now, self._windows) < until or until <= now:",
            "        if until <= now:",
            f"{RUN}.test_a_tier_d_window_is_logged_with_its_residuals_and_a_residual_past_tolerance_stops_the_run", 'a Tier D window started outside a scenario'),
    Control("host-randomness-imported", "No runtime module imports another source of chance",
            QUEUE, "import heapq\n", "import heapq\nimport random\n",
            f"{RUN}.test_no_runtime_module_reads_the_host_clock_or_another_source_of_chance", "('resource_queue', ['random'])"),
    Control("start-allowed-at-the-end-of-its-window", "A request may start only inside its half-open window",
            QUEUE, "    return earliest <= now and (window_until is None or now < window_until)",
            "    return earliest <= now and (window_until is None or now <= window_until)",
            f"{WAIT}.test_a_missed_window_is_an_event_and_a_requeued_request_keeps_its_place_and_its_wait",
            "a request may start only inside its half-open window"),
    Control("entry-without-its-outbox-row", "A movement posts its entry and its outbox row together",
            BRANCH, '    rows = [parts["finance_outbox"].enqueue(entry["idempotency_key"], entry) for entry in result["entries"]]', "    rows = []",
            f"{RUN}.test_a_movement_posts_its_entry_and_its_outbox_row_together_or_not_at_all",
            'a movement posted its entry without its outbox row'),
    Control("finance-entry-without-its-outbox-row", "An entry Finance posts itself gets its outbox row",
            BRANCH, "                self.outbox.enqueue_all([(entry[\"idempotency_key\"], entry) for entry in self.subledger.entries[before:]])",
            "                self.outbox.enqueue_all([])",
            f"{RUN}.test_finance_posts_its_own_entries_with_their_outbox_rows", 'an entry has no outbox row'),
    Control("row-that-cannot-be-written-is-forgotten", "A Branch whose outbox row cannot be written stops",
            BRANCH, '                self._halt(f"journal entries have no outbox row: {type(exc).__name__}: {exc}")\n', "",
            f"{RUN}.test_a_posting_whose_row_cannot_be_written_stops_the_branch", 'the Branch went on with an entry that has no outbox row'),
    Control("failed-rollback-goes-on", "A Branch whose rollback failed stops",
            BRANCH, "        except BaseException as exc:  # the bus reports a refusal as a record, so this Branch is in an unknown state\n"
            '            self._halt(f"{type(exc).__name__}: {exc}")\n',
            "        except BaseException as exc:\n",
            f"{RUN}.test_a_rollback_that_fails_stops_the_branch", 'the Branch went on with half of its state restored'),
    Control("entry-without-a-row-is-sealed", "A checkpoint needs one outbox row for each entry",
            BRANCH, "        problems = self._outbox_problems(self.subledger.entries, self.outbox.rows())", "        problems = []",
            f"{RUN}.test_finance_posts_its_own_entries_with_their_outbox_rows", 'an entry without an outbox row was sealed'),
    Control("row-of-another-entry-accepted", "An outbox row holds the entry of its key",
            BRANCH, '                if {**json.loads(row["payload_json"]), "branch_id": None} != {**entry, "branch_id": None}]', "                if False]",
            f"{RUN}.test_finance_posts_its_own_entries_with_their_outbox_rows", 'a row that holds another entry was not reported'),
    Control("sealed-outbox-not-compared-with-the-journal", "A Branch is restored only when its journal and its sealed outbox agree",
            BRANCH, '        problems = cls._outbox_problems(ledger.entries, sealed_box["rows"])', "        problems = []",
            f"{RUN}.test_a_checkpoint_whose_parts_do_not_belong_together_is_refused", 'a Branch was restored without the entries of its outbox rows'),
    Control("sealed-outbox-of-another-branch", "The sealed outbox ends at the head its manifest records",
            BRANCH, '        if sealed_box["branch_id"] != manifest["branch_id"] \\\n'
            '                or manifest["outbox_head"] != {"sequence": last["sequence"], "row_sha256": last["row_sha256"]}:', "        if False:",
            f"{RUN}.test_a_checkpoint_whose_parts_do_not_belong_together_is_refused", 'a Branch was restored from the outbox of its fork'),
    Control("interval-state-of-another-instant-taken", "The interval-control state stands at the instant of the kernel",
            BRANCH, "        if interval is not None and interval_micros(interval) != kernel_micros(kernel):", "        if False:",
            f"{RUN}.test_the_interval_control_state_stands_at_the_instant_of_the_kernel", 'an interval-control state of another instant was taken'),
    Control("parts-of-two-instants-sealed", "A checkpoint holds the parts of one instant",
            BRANCH, "        if self.interval is not None and interval_micros(self.interval) != kernel_micros(self.kernel):", "        if False:",
            f"{RUN}.test_the_interval_control_state_stands_at_the_instant_of_the_kernel", 'parts of two instants were sealed together'),
    Control("fork-shares-the-workforce-slice", "A fork has its own copy of the workforce slice",
            BRANCH, "        self.workforce_slice = copy.deepcopy(dict(workforce_slice))  # a fork and its parent never share it",
            "        self.workforce_slice = workforce_slice",
            f"{RUN}.test_a_fork_clones_every_part_at_once_and_leaves_its_parent_alone", 'a fork shares its workforce slice with its parent'),
    Control("correction-changes-the-order", "A correction keeps the place of its original among the inputs of that instant",
            BRANCH, "                        and (other < correction) != (place_of.get(other, other) < place_of[correction]):", "                        and False:",
            f"{RUN}.test_a_correction_keeps_the_place_of_its_original_and_retires_its_identifier", 'a correction moved past an input of the same instant'),
    Control("retired-correction-keeps-a-place", "Only the last correction of a chain has a place in the queue",
            BRANCH, "            if correction in superseded:\n", "            if False:\n",
            f"{RUN}.test_a_chain_of_corrections_is_judged_by_the_place_of_its_first_original", 'a sound chain of corrections was refused'),
    Control("superseded-input-comes-back", "A superseded input is never applied again",
            BRANCH, "            problems = self._restatement_problems()\n            if problems:\n                raise", "            problems = []\n            if problems:\n                raise",
            f"{RUN}.test_a_correction_keeps_the_place_of_its_original_and_retires_its_identifier", 'a superseded input came back and was applied'),
    Control("fork-writes-its-outbox-before-its-parts", "A fork that cannot clone one part clones none",
            BRANCH, '            runtime = cls._build(checkpoint, new_branch_id, outbox, workforce_slice, **extra)\n'
            '            runtime.bus.branch_id = new_branch_id\n'
            '            outbox.adopt_fork(checkpoint.components["finance_outbox"])  # the one durable write, and the last step\n',
            '            outbox.adopt_fork(checkpoint.components["finance_outbox"])\n'
            '            runtime = cls._build(checkpoint, new_branch_id, outbox, workforce_slice, **extra)\n'
            '            runtime.bus.branch_id = new_branch_id\n',
            f"{RUN}.test_a_fork_that_cannot_clone_one_part_clones_none",
            "the one durable write of a fork is its last step"),
    Control("fork-mixes-the-parts-of-two-branches", "The kernel, the queue and the subledger of a fork come from the Branch its manifest names",
            BRANCH, "        if strangers:\n", "        if False:\n",
            f"{RUN}.test_a_fork_takes_no_part_of_another_branch", 'of another Branch'),
    Control("companion-of-another-branch-forked", "Every companion of a fork comes from the Branch its manifest names",
            BRANCH, '            part.restore_in_place(parts[name], manifest["branch_id"])', '            part.restore_in_place(parts[name], json.loads(parts[name])["branch_id"])',
            f"{RUN}.test_a_fork_takes_no_part_of_another_branch", 'a fork took the commercial of another Branch'),
    Control("queue-takes-the-snapshot-of-another-branch", "A resource queue goes back only to a snapshot of its own Branch",
            QUEUE, "        if other.branch_id != self.branch_id:\n", "        if False:\n",
            f"{RUN}.test_a_fork_takes_no_part_of_another_branch", 'a queue took the snapshot of another Branch'),
    Control("command-moves-the-queue-off-the-clock", "A command takes effect at the instant the Branch stands at",
            AUTHORITY, '        if self._now_micros is not None and clocks.utc_z_to_micros(envelope["effective_at_utc"]) != self._now_micros():', "        if False:",
            f"{RUN}.test_a_command_takes_effect_at_the_instant_the_branch_stands_at", 'a command moved the queue off the clock of the Branch'),
    Control("backdated-command-uses-an-ended-release", "A command does not take effect in the past",
            AUTHORITY, 'clocks.utc_z_to_micros(envelope["effective_at_utc"]) != self._now_micros():', 'clocks.utc_z_to_micros(envelope["effective_at_utc"]) > self._now_micros():',
            f"{RUN}.test_a_backdated_command_does_not_use_a_release_that_has_ended", 'a backdated command used a release that has ended'),
    Control("queue-ahead-of-the-kernel-sealed", "A checkpoint holds the queue and the kernel at one instant",
            BRANCH, "        if self.queue.now != kernel_micros(self.kernel):\n", "        if False:\n",
            f"{RUN}.test_a_command_takes_effect_at_the_instant_the_branch_stands_at", 'a queue ahead of the kernel was sealed'),
    Control("row-delivered-without-its-entry", "A row from after the checkpoint is not delivered before its entry is posted again",
            OUTBOX, '        outbox._kept, outbox.confirmed = outbox.confirmed, head["sequence"]\n', "        outbox._kept = outbox.confirmed\n",
            f"{RUN}.test_rows_written_after_the_checkpoint_wait_until_their_entries_are_posted_again", 'a row was delivered whose entry the journal does not hold'),
    Control("other-entry-posted-before-the-replay", "The entries of the rows after the checkpoint are posted again first, in order",
            OUTBOX, '                if confirmed < head["sequence"] and (row is None or row["sequence"] > confirmed):\n', "                if False:\n",
            f"{RUN}.test_rows_written_after_the_checkpoint_wait_until_their_entries_are_posted_again", 'another entry was posted before the ones the database already holds'),
    Control("rollback-deletes-rows-to-post-again", "A rollback keeps the rows from after the checkpoint",
            OUTBOX, '        self._replace(record["rows"], self._kept)\n', '        self._replace(record["rows"])\n',
            f"{RUN}.test_rows_written_after_the_checkpoint_wait_until_their_entries_are_posted_again", 'a rollback deleted rows from after the checkpoint'),
    Control("entry-stays-without-its-row", "The subledger goes back when the outbox rows cannot be written",
            BRANCH, "                self.subledger.undo(point)\n", "",
            f"{RUN}.test_a_posting_whose_row_cannot_be_written_stops_the_branch", 'an entry whose outbox row could not be written stayed in the subledger'),
    Control("undo-point-shares-the-waiting-movements", "The state a subledger goes back to is a copy",
            SUBLEDGER, "        point[\"movements\"] = {product: [*moves[:self._cursor[product]], *(dict(m) for m in moves[self._cursor[product]:])]\n",
            "        point[\"movements\"] = {product: [*moves]\n",
            f"{RUN}.test_a_posting_whose_row_cannot_be_written_stops_the_branch", 'an entry whose outbox row could not be written stayed in the subledger'),
    Control("forged-entry-of-an-unknown-cost", "A movement of unknown cost has no entry in a restored journal",
            SUBLEDGER, '            if entry["entry_id"] in explained:\n', '            if entry["entry_id"][len(MOVEMENT_ENTRY):] in seen:\n',
            f"{LEDGER}.SnapshotTests.test_bytes_that_were_edited_are_refused_even_with_a_fresh_digest", 'an entry for a movement of unknown cost was restored'),
    Control("forged-reversal-restored", "A restored reversal mirrors an earlier provisional entry, once",
            SUBLEDGER, "        self._verify_reversals()\n", "",
            f"{LEDGER}.SnapshotTests.test_bytes_that_were_edited_are_refused_even_with_a_fresh_digest", 'a reversal of an entry that is not there was restored'),
    Control("forged-credit-decision-restored", "A restored credit decision follows from its exposure, limit and override",
            SUBLEDGER, "                    or not _named(order_id) or not self._decision_holds(order):", "                    or not _named(order_id):",
            f"{LEDGER}.SnapshotTests.test_bytes_that_were_edited_are_refused_even_with_a_fresh_digest", 'a decision at no instant was restored'),
    Control("boolean-taken-as-one-cent", "An order amount is whole cents, also for an order that is on record",
            SUBLEDGER, "        if not _named(order_id) or not is_cents(order_cents):\n", "        if not _named(order_id):\n",
            f"{LEDGER}.CreditTests.test_an_order_over_the_limit_is_denied_and_held", 'True was taken as an amount of one cent'),
    Control("checkpoint-restored-at-another-instant", "The parts of a checkpoint stand at the instant of its manifest",
            BRANCH, '        if runtime.now_utc() != manifest["at_utc"] or runtime.tier_log.tier != manifest["tier"]:', "        if False:",
            f"{RUN}.test_a_checkpoint_whose_parts_do_not_belong_together_is_refused",
            "a checkpoint sealed again at another instant was restored"),
    Control("restatement-keeps-the-original-input", "A restatement replaces the original input",
            BRANCH, "            pending.remove(original)\n", "",
            f"{RUN}.test_a_restatement_replaces_one_queued_physical_input_on_a_new_branch",
            "a sound restatement was refused: feed-1 was superseded and is queued again"),
    Control("closed-period-takes-a-movement", "A closed period takes no movement",
            SUBLEDGER, "        if period in self.closed_periods or period < self.first_period:", "        if period < self.first_period:",
            f"{LEDGER}.CloseTests.test_a_period_closes_once_in_order_and_then_takes_nothing",
            "a closed period took a receipt of unknown cost"),
    Control("snapshot-closed-over-an-unknown-cost", "A snapshot that closed a period over an unknown cost is refused",
            SUBLEDGER, '                    if movement["period"] in self.closed_periods:', "                    if False:",
            f"{LEDGER}.SnapshotTests.test_bytes_that_were_edited_are_refused_even_with_a_fresh_digest",
            "a period closed over an unknown cost was restored"),
    Control("snapshot-without-a-hold", "A snapshot that dropped a hold is refused",
            SUBLEDGER, "        if held != self.holds:", "        if False:",
            f"{LEDGER}.SnapshotTests.test_bytes_that_were_edited_are_refused_even_with_a_fresh_digest",
            "a hold that was dropped was restored"),
    Control("request-missing-from-the-requests-a-step-reads", "A request that has not left is among the requests a step reads",
            QUEUE, '        self._open[item["request_id"]] = item\n        ahead = ', "        ahead = ",
            f"{WAIT}.test_requests_are_served_by_priority_then_arrival_time_then_arrival_number",
            'a request that waits is not among the requests a step reads'),
    Control("request-no-step-reads-is-not-reported", "The record says when a request that has not left is missing from the requests a step reads",
            QUEUE, '        if any(item["status"] not in TERMINAL and self._open.get(name) is not item for name, item in self.requests.items()):', "        if False:",
            f"{WAIT}.test_a_step_reads_every_request_that_has_not_left_and_the_record_says_when_one_is_missing",
            "a request no step reads any more was not reported"),
    Control("request-that-left-is-read-at-every-step", "A step reads only the requests that have not left",
            QUEUE, '        self._open = {name: item for name, item in self._open.items() if item["status"] not in TERMINAL}\n', "",
            f"{WAIT}.test_a_step_reads_every_request_that_has_not_left_and_the_record_says_when_one_is_missing",
            "a request that left is still read at every step"),
    Control("posted-row-sent-again", "A posted or dead-lettered row is not sent again",
            OUTBOX, "        for row in self.rows(PENDING):", "        for row in self.rows():",
            f"{ROWS}.test_a_transient_error_keeps_the_order_and_any_other_error_dead_letters_the_row",
            'a posted or dead-lettered row is not sent again'),
    Control("sealed-record-is-not-canonical", "A sealed record is the canonical record with the digest of its content",
            RECORDS, "    if payload and all(type(key) is str and key < _SEAL for key in payload):", "    if payload:",
            f"{RUNTIME}.RuntimeRecordsTests.test_a_sealed_record_is_the_canonical_record_with_the_digest_of_its_content",
            "{'schema': 's/1', 'tier': 'R', 'steps': {'R': 2}}"),
    # -- changes CrossHair detects -----------------------------------------------------------------
    Control("smt-one-cent-imbalance-closes", "The shipped close gate is the gate of the solver model",
            SUBLEDGER, "    if type(imbalance) is not int or imbalance != 0:", "    if type(imbalance) is not int or abs(imbalance) > 1:",
            "verification.z3.test_wm2_close_gate.ModelMatchesTheCode.test_close_decision_is_the_gate_of_the_model",
            "(0, True, False, -1)"),
    Control("crosshair-half-rounds-up", "A half goes to the even cent",
            SUBLEDGER, "    if twice > amount.denominator or (twice == amount.denominator and whole % 2 == 1):",
            "    if twice >= amount.denominator:",
            "prop_a_half_goes_to_the_even_cent", "prop_a_half_goes_to_the_even_cent", CROSSHAIR),
    Control("crosshair-close-gate-forgets-the-unknown-costs", "An unknown cost blocks the close",
            SUBLEDGER, '        if hold["period"] <= period:', "        if False:",
            "prop_unknown_cost_blocks_the_close_boundary", "prop_unknown_cost_blocks_the_close_boundary", CROSSHAIR),
    Control("crosshair-one-cent-imbalance-closes", "A journal one cent out of balance does not close",
            SUBLEDGER, "    if type(imbalance) is not int or imbalance != 0:", "    if type(imbalance) is not int or abs(imbalance) > 1:",
            "prop_unknown_cost_blocks_the_close_boundary", "prop_unknown_cost_blocks_the_close_boundary", CROSSHAIR),
    Control("crosshair-non-writer-may-write", "Each kind of state has one writer",
            AUTHORITY, "    return STATE_OWNER.get(state_kind) == domain", "    return state_kind in STATE_OWNER",
            "prop_each_kind_of_state_has_one_writer_boundary", "prop_each_kind_of_state_has_one_writer_boundary", CROSSHAIR),
    Control("crosshair-any-domain-sends-any-command", "A command comes only from the domains its type names",
            AUTHORITY, '    if is_domain(envelope["source_domain"]) and envelope["source_domain"] not in sources:', "    if False:",
            "prop_a_command_comes_only_from_its_source_domains_boundary", "prop_a_command_comes_only_from_its_source_domains_boundary", CROSSHAIR),
    Control("crosshair-tier-jump-over-tolerance-accepted", "A total that moves by more than its tolerance is a violation",
            TIERS, "    held = jump <= tolerance\n", "    held = jump <= tolerance * 10\n",
            "prop_mass_tolerance_boundary", "prop_mass_tolerance_boundary", CROSSHAIR),
    Control("crosshair-ledger-moves-by-a-cent-at-a-handoff", "The ledger moves by zero cents at a change of tier",
            TIERS, "GL_TOLERANCE_CENTS = 0", "GL_TOLERANCE_CENTS = 1",
            "prop_the_ledger_moves_by_zero_cents_boundary", "prop_the_ledger_moves_by_zero_cents_boundary", CROSSHAIR),
    Control("crosshair-clock-stops-at-a-boundary-in-the-past", "The master clock stops only at a boundary after now",
            TIERS, "        if now < candidate < best:", "        if candidate < best:",
            "prop_the_clock_stops_at_the_earliest_boundary_after_now", "prop_the_clock_stops_at_the_earliest_boundary_after_now", CROSSHAIR),
    Control("crosshair-rush-work-interrupts", "Only the four urgent classes interrupt work",
            QUEUE, "    return arriving_class in INTERRUPT_CLASSES and working_class in PRIORITY and working_class not in INTERRUPT_CLASSES",
            "    return arriving_class in PRIORITY and working_class in PRIORITY and PRIORITY[arriving_class] < PRIORITY[working_class]",
            "prop_only_the_four_urgent_classes_interrupt_boundary", "prop_only_the_four_urgent_classes_interrupt_boundary", CROSSHAIR),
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
    with tempfile.TemporaryDirectory(prefix="ppc-wm2-04-controls-") as tmp:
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
