"""Run the World Model v2 negative controls on a disposable copy (issue 264).

Each control changes one piece of the shipped code or data in a temporary copy of the files it
needs, runs the test that should notice, and requires that test to fail by assertion. The
change is then undone and the same test must pass. The working tree is never changed.

A control that cannot be applied exactly once, a test that errors instead of failing, a test
that still passes on the changed copy, or a test that fails without printing the text the
control expects is reported as a failed control. The expected text ties the failure to the
claim, so a test that fails for another reason does not count.

Three controls are detected by CrossHair instead of a test: CrossHair must report a
counterexample for the named property on the changed copy, and the repository's CrossHair
reporter must accept the module on the restored copy. The reporter requires one confirmed
result for each condition listed in contracts.toml.

Usage: python3 -m scripts.wm2_mutation_controls [--evidence DIR]
  --evidence DIR  Also save the output of each changed and restored run in DIR, as
                  <control>.changed.log and <control>.restored.log.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = "tests.test_wm2_01_contracts"
STATES = "tests.test_wm2_01_verification_states"
CROSSHAIR = "tests.test_crosshair_report"
# Exit codes of the driver that runs one test in the copy.
PASSED, FAILED_BY_ASSERTION, DID_NOT_RUN = 0, 3, 4
DRIVER = (
    "import sys, unittest\n"
    "suite = unittest.defaultTestLoader.loadTestsFromNames(sys.argv[1:])\n"
    "result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(suite)\n"
    f"if result.errors or result.skipped or not result.testsRun: sys.exit({DID_NOT_RUN})\n"
    f"sys.exit({FAILED_BY_ASSERTION} if result.failures else {PASSED})\n"
)
COPIED = (
    "integration/__init__.py", "integration/v2", "evaluations/__init__.py", "evaluations/v2_r2_prefix_map.py",
    "evaluations/j29_customer_delivery.py", "schemas", "infra/r2/r2_prefix_map.yaml", ".gitignore",
    "docs/adr/0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md",
    "fixtures/golden/wm2_chicago_dst_transitions.json", "fixtures/golden/wm2_schema_vectors.json",
    "scripts/verification_report.py", "scripts/quint_checks.py", "verification/quint",
    "verification/crosshair", "tests/test_wm2_01_contracts.py", "tests/test_wm2_01_verification_states.py",
    "tests/test_crosshair_report.py",
    # The trace replay script and the code it imports. No control changes the generators or the lakehouse.
    "generators", "lakehouse", "tests/test_checkpoint_recovery.py",
)


@dataclass(frozen=True)
class Control:
    name: str
    claim: str
    file: str
    old: str
    new: str
    test: str
    expect: str  # Text the failing run must print. For CrossHair the property name serves.
    crosshair: str = ""  # A CrossHair module stem. The test field then names the property.


GOLDEN_INVALID = f"{CONTRACTS}.ClosedKeySchemas.test_every_golden_invalid_record_is_rejected_for_the_stated_reason"
CONTROLS = (
    Control("cutoff-strict-comparison", "A record ingested exactly at the cutoff is visible",
            "integration/v2/clocks.py", "return ingested_micros <= cutoff_micros", "return ingested_micros < cutoff_micros",
            f"{CONTRACTS}.CutoffRule.test_the_sixty_seconds_between_delivery_and_ingest_are_excluded",
            "'DELIVERED_NOT_INGESTED' != 'VISIBLE'"),
    Control("cutoff-window-opens-late", "The excluded window starts at delivery",
            "integration/v2/clocks.py", "if delivered_micros <= cutoff_micros:", "if delivered_micros < cutoff_micros:",
            f"{CONTRACTS}.CutoffRule.test_the_sixty_seconds_between_delivery_and_ingest_are_excluded",
            "'NOT_DELIVERED' != 'DELIVERED_NOT_INGESTED'"),
    Control("fold-dropped", "The repeated hour carries fold 1",
            "integration/v2/clocks.py", "fold = 1 if end <= instant < end + _HOUR else 0", "fold = 0",
            f"{CONTRACTS}.ChicagoCalendar.test_repeated_hour_carries_fold_one_and_the_standard_offset",
            "AssertionError: 0 != 1"),
    Control("offset-check-dropped", "A Chicago value must carry the offset in force",
            "integration/v2/clocks.py", "if projected.utc_offset != offset_text:", "if False:",
            f"{CONTRACTS}.ChicagoCalendar.test_local_values_with_an_offset_not_in_force_are_rejected",
            "(local='2026-03-08T02:30:00.000000-06:00')"),
    Control("parser-accepts-naive-timestamp", "The parser rejects a timestamp without the Z suffix",
            "integration/v2/clocks.py", '_UTC_Z_RE = re.compile(_FIELDS + "Z", re.ASCII)',
            '_UTC_Z_RE = re.compile(_FIELDS + "Z?", re.ASCII)',
            f"{CONTRACTS}.ChicagoCalendar.test_only_utc_z_with_microseconds_is_a_timestamp",
            "(text='2026-06-15T12:00:00.000000')"),
    Control("hidden-prefix-moved", "Every v2 hidden prefix is under evaluation/hidden/v2/",
            "infra/r2/r2_prefix_map.yaml", 'v2_priors: "evaluation/hidden/v2/priors/"',
            'v2_priors: "evaluation/hidden/priors/"',
            f"{CONTRACTS}.R2Prefixes.test_the_committed_map_matches_adr_0096_and_keeps_v1",
            "hidden_truth.v2_priors: differs from ADR"),
    Control("hidden-prefix-rule-widened", "The prefix rule rejects a path outside evaluation/hidden/v2/",
            "evaluations/v2_r2_prefix_map.py", "not prefix.startswith(HIDDEN_V2_ROOT)",
            "not prefix.startswith(HIDDEN_ROOT)",
            f"{CONTRACTS}.R2Prefixes.test_a_hidden_v2_prefix_outside_its_root_is_reported",
            "(prefix='evaluation/hidden/priors/')"),
    Control("unknown-key-injected", "A record with an unlisted key is not a valid record",
            "fixtures/golden/wm2_schema_vectors.json", '"canonical_event_id": "evt:example:0001",',
            '"canonical_event_id": "evt:example:0001",\n      "unreviewed_key": "x",',
            f"{CONTRACTS}.ClosedKeySchemas.test_every_golden_valid_record_is_accepted",
            "Additional properties are not"),
    Control("additional-properties-leak", "The scope accepts no unlisted key",
            "schemas/v2/canonical_superset.schema.json",
            '"scope": {\n      "type": "object",\n      "additionalProperties": false,',
            '"scope": {\n      "type": "object",\n      "additionalProperties": true,',
            GOLDEN_INVALID, "(case='unknown-scope-key')"),
    Control("source-revision-keys-open", "A map of source revisions accepts only registered source systems",
            "schemas/v2/action_proposal.schema.json", '#/$defs/source_system"', '#/$defs/text"',
            f"{CONTRACTS}.ClosedKeySchemas.test_a_map_accepts_only_registered_keys",
            "unregistered map key 'sap' accepted"),
    Control("naive-timestamp-accepted", "The schema alone rejects a timestamp without the Z suffix",
            "schemas/v2/common.schema.json", "[0-9]{6}Z$(?!", "[0-9]{6}Z?$(?!",
            f"{CONTRACTS}.ClosedKeySchemas.test_the_schema_alone_rejects_what_is_not_a_utc_z_timestamp",
            "the schema alone accepted '2026-06-15T12:00:00.000000'"),
    Control("pattern-accepts-trailing-newline", "No text field accepts a trailing newline",
            "schemas/v2/common.schema.json", '"^[0-9a-f]{64}$(?![\\\\s\\\\S])"', '"^[0-9a-f]{64}$"',
            f"{CONTRACTS}.ClosedKeySchemas.test_no_text_field_accepts_a_newline_or_an_outer_space",
            "padded text accepted at"),
    Control("uncovered-instant-accepted", "An instant the Chicago rule does not cover is rejected",
            "integration/v2/contracts.py", "                    clocks.project_chicago(value[key])",
            "                    clocks.parse_utc_z(value[key])",
            f"{CONTRACTS}.ClosedKeySchemas.test_an_instant_the_chicago_rule_does_not_cover_is_rejected",
            "uncovered instant 2006-06-15T12:00:00.000000Z accepted"),
    Control("self-approval-allowed", "The approver is never the proposer",
            "integration/v2/contracts.py",
            'if same_actor(record.get("proposer_actor_id"), record.get("approver_actor_id")):', "if False:",
            GOLDEN_INVALID, "(case='authorization-self-approval')"),
    Control("self-approval-by-letter-case", "Letter case does not make the approver a different actor",
            "integration/v2/contracts.py", "return first.strip().casefold() == second.strip().casefold()",
            "return first == second",
            f"{CONTRACTS}.ClosedKeySchemas.test_an_approver_cannot_pass_as_someone_else_by_spelling",
            "self-approval as 'actor-example-proposer'"),
    Control("denied-authorization-binds", "A denial approves nothing",
            "integration/v2/contracts.py",
            '    if authorization["decision"] != "APPROVED":\n'
            '        found.append("authorization.decision: a denial approves nothing")\n', "",
            f"{CONTRACTS}.ClosedKeySchemas.test_only_an_approval_of_an_approvable_proposal_binds",
            "a denial approves nothing"),
    Control("denial-reason-optional", "A denial cannot leave out its reason",
            "schemas/v2/action_authorization.schema.json", '    "decision",\n    "denial_reason",\n',
            '    "decision",\n',
            f"{CONTRACTS}.ClosedKeySchemas.test_a_denial_states_its_reason_and_an_approval_has_none",
            "accepted DENIED without the denial_reason key"),
    Control("prohibited-proposal-approvable", "A PROHIBITED proposal cannot be approved",
            "integration/v2/contracts.py", '    if proposal["authority_class"] in UNAPPROVABLE_AUTHORITY_CLASSES:',
            "    if False:",
            f"{CONTRACTS}.ClosedKeySchemas.test_only_an_approval_of_an_approvable_proposal_binds",
            "(changes={'authority_class': 'PROHIBITED'"),
    Control("unfinished-check-passes-gate", "A gate with an unfinished check never passes",
            "scripts/verification_report.py", "    if blocked:\n        return INCONCLUSIVE\n", "",
            f"{STATES}.ReportStates.test_each_result_stays_distinct_and_fails_the_gate", "(status='TIMEOUT')"),
    Control("timeout-accepted-as-pass", "A TIMEOUT row is never accepted",
            "scripts/verification_report.py", "    if status in BLOCKING:\n        return False\n",
            "    if status in BLOCKING:\n        return status == TIMEOUT\n",
            f"{STATES}.GateOutcome.test_a_blocking_row_is_never_accepted", "TIMEOUT accepted"),
    Control("saved-unfinished-row-reported-stale", "A saved unfinished row is not reported as stale",
            "scripts/verification_report.py", '"counterexample", *BLOCKING}:', '"counterexample"}:',
            f"{STATES}.ReportStates.test_a_saved_unfinished_row_is_not_reported_as_stale",
            "row for dreal reported stale"),
    Control("quint-timeout-recorded-as-failure", "A solver time limit is recorded as TIMEOUT",
            "scripts/quint_checks.py",
            'evidence.TIMEOUT if isinstance(exc, subprocess.TimeoutExpired) else "failed"\n'
            "        evidence.record(report, label,",
            '"failed"\n        evidence.record(report, label,',
            f"{STATES}.QuintTimeout.test_a_solver_time_limit_is_recorded_as_timeout", "'failed' != 'TIMEOUT'"),
    Control("replay-timeout-recorded-as-failure", "A replay time limit is recorded as TIMEOUT",
            "scripts/quint_checks.py",
            "timed_out = isinstance(exc, subprocess.TimeoutExpired) or (", "timed_out = False or (",
            f"{STATES}.QuintTimeout.test_a_replay_time_limit_is_recorded_as_timeout",
            "replay outcome after the outer time limit"),
    Control("replay-script-time-limit-recorded-as-failure",
            "The time limit inside the replay script is recorded as TIMEOUT",
            "scripts/quint_checks.py", "exc.returncode == evidence.TIMEOUT_EXIT)", "False)",
            f"{STATES}.QuintTimeout.test_a_replay_time_limit_is_recorded_as_timeout",
            "replay outcome after the script's timeout exit status"),
    Control("replay-script-hides-its-time-limit", "The replay script reports its time limit by exit status",
            "verification/quint/po09_trace.py", "        return TIMEOUT_EXIT\n", "        return 1\n",
            "tests.test_checkpoint_recovery.TestCheckpointRecovery."
            "test_a_simulation_that_reaches_its_time_limit_exits_with_the_timeout_status",
            "time limit not reported"),
    Control("crosshair-timeout-recorded-as-pass", "A CrossHair time limit is recorded as TIMEOUT",
            "verification/crosshair/report.py",
            '    if isinstance(exc, subprocess.TimeoutExpired):\n        return "TIMEOUT"\n',
            '    if isinstance(exc, subprocess.TimeoutExpired):\n        return "passed"\n',
            f"{CROSSHAIR}.UnfinishedOutcomeTests.test_each_unfinished_check_has_its_own_result",
            "'passed' != 'TIMEOUT'"),
    Control("undischarged-exception-allowed", "A new CrossHair exception needs a discharge row",
            "verification/crosshair/report.py",
            "if undischarged and legacy.get(stem) != names_digest(undischarged):", "if False:",
            f"{CROSSHAIR}.InconclusiveDischargeTests.test_a_new_exception_needs_a_boundary_a_second_test_and_a_reason",
            "ValueError not raised"),
    Control("skipped-second-test-accepted", "A skipped test discharges no exception",
            "verification/crosshair/report.py", "            if (decorators | _called_names(item)) & _SKIPS:",
            "            if False:",
            f"{CROSSHAIR}.InconclusiveDischargeTests.test_a_second_test_that_is_plainly_not_run_is_refused",
            "(case='is skipped or expected to fail')"),
    Control("crosshair-cutoff-strict-comparison", "CrossHair finds the input where ingest equals the cutoff",
            "integration/v2/clocks.py", "return ingested_micros <= cutoff_micros", "return ingested_micros < cutoff_micros",
            "prop_visible_exactly_when_ingested_by_cutoff", "prop_visible_exactly_when_ingested_by_cutoff(",
            "check_wm2_contracts"),
    Control("crosshair-hidden-prefix-rule-widened", "CrossHair finds the prefix outside evaluation/hidden/v2/",
            "evaluations/v2_r2_prefix_map.py", "not prefix.startswith(HIDDEN_V2_ROOT)",
            "not prefix.startswith(HIDDEN_ROOT)", "prop_hidden_v2_prefix_boundary", "prop_hidden_v2_prefix_boundary(",
            "check_wm2_contracts"),
    Control("crosshair-unfinished-check-passes-gate", "CrossHair finds the gate that passes with an unfinished check",
            "scripts/verification_report.py", "    if blocked:\n        return INCONCLUSIVE\n", "",
            "prop_blocked_gate_never_passes", "prop_blocked_gate_never_passes(", "check_wm2_verification_outcomes"),
)


def crosshair_timeout(copy: Path, module: str) -> int:
    """The seconds contracts.toml gives each condition of the module. A control has no limit of its own.

    A shorter limit here would leave a condition unfinished on a slow machine that the gate confirms.
    The gate refuses a limit that is no positive whole number, and so does this function.
    """
    contracts = tomllib.loads((copy / "verification/crosshair/contracts.toml").read_text(encoding="utf-8"))
    entry = contracts.get(module)
    timeout = entry.get("timeout") if isinstance(entry, dict) else None
    if type(timeout) is not int or timeout <= 0:
        raise ValueError(f"invalid timeout for {module}: {timeout!r}")
    return timeout


def make_copy(target: Path, root: Path = ROOT) -> None:
    for name in COPIED:
        source, destination = root / name, target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, destination, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(source, destination)
    # The tracked-file test asks Git, so the copy is its own empty repository.
    subprocess.run(["git", "init", "--quiet", str(target)], check=True, capture_output=True)


def copy_env() -> dict[str, str]:
    """The environment for a run in the copy. Nothing may point Python back at the working tree."""
    dropped = {"PYTHONPATH", "PYTHONSAFEPATH", "PYTHONHOME", "PPC_CHECK_REPORT"}
    env = {key: value for key, value in os.environ.items() if key not in dropped}
    return dict(env, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")


def run_test(copy: Path, test: str) -> tuple[int, str]:
    """Run one test in the copy. The exit code alone carries the outcome."""
    proc = subprocess.run([sys.executable, "-B", "-c", DRIVER, test], cwd=copy, env=copy_env(), timeout=300,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return proc.returncode, proc.stdout.decode("utf-8", "replace")


def run_crosshair(copy: Path, module: str, prop: str) -> tuple[int, str]:
    """Run CrossHair on one module of the copy and map its report to the driver's exit codes.

    A counterexample for ``prop`` is a detected change. Anything else is judged by the
    repository's reporter, which accepts the module only when CrossHair returns one confirmed
    result for each condition in contracts.toml.
    """
    args = [sys.executable, "-B", "-m", "crosshair", "check", "--report_all",
            f"--per_condition_timeout={crosshair_timeout(copy, module)}", f"verification.crosshair.{module}"]
    proc = subprocess.run(args, cwd=copy, env=copy_env(), timeout=600, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE)
    text = proc.stdout.decode("utf-8", "replace").replace("\r\n", "\n")
    log = text + proc.stderr.decode("utf-8", "replace")
    if proc.stderr.strip() or not text.strip():
        return DID_NOT_RUN, log
    if proc.returncode == 1 and re.search(rf"{module}\.py:\d+: error: false when calling {prop}\(", text):
        return FAILED_BY_ASSERTION, log
    if proc.returncode != 0:
        return DID_NOT_RUN, log
    judged = subprocess.run([sys.executable, "-B", "-m", "verification.crosshair.report", "--stdin", module],
                            cwd=copy, env=copy_env(), input=proc.stdout, timeout=120,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    log += "\n--- verification.crosshair.report --stdin ---\n" + judged.stdout.decode("utf-8", "replace")
    return (PASSED if judged.returncode == 0 else DID_NOT_RUN), log


def run_control(control: Control, copy: Path, evidence: Path | None = None) -> str:
    """Return an empty string when the control behaves, or the reason it does not."""
    path = copy / control.file
    clean = path.read_text(encoding="utf-8")
    if clean.count(control.old) != 1:
        return f"expected exactly one match in {control.file}, found {clean.count(control.old)}"

    seen: dict[str, str] = {}

    def detect(stage: str) -> int:
        if control.crosshair:
            code, log = run_crosshair(copy, control.crosshair, control.test)
        else:
            code, log = run_test(copy, control.test)
        seen[stage] = log
        if evidence is not None:
            header = (f"control: {control.name}\nclaim: {control.claim}\nfile: {control.file}\nstage: {stage}\n"
                      f"detector: {'CrossHair ' + control.crosshair + ' ' if control.crosshair else ''}{control.test}\n"
                      f"outcome code: {code} (0 passed, 3 failed by assertion or counterexample, 4 did not run)\n\n")
            # The copy lives in a temporary folder. Its path says nothing about the result, and neither
            # do the paths of the interpreter and the home folder, which a test may print.
            for folder in sorted({str(copy.resolve()), str(copy)}, key=len, reverse=True):
                log = log.replace(folder, "<copy>")
            log = log.replace(sys.executable, "<python>").replace(str(Path.home()), "<home>")
            (evidence / f"{control.name}.{stage}.log").write_text(header + log, encoding="utf-8")
        return code

    try:
        path.write_text(clean.replace(control.old, control.new), encoding="utf-8", newline="")
        changed = detect("changed")
    finally:
        path.write_text(clean, encoding="utf-8", newline="")
    if changed != FAILED_BY_ASSERTION:
        return f"the test did not fail by assertion on the changed copy (exit {changed})"
    if control.expect not in seen["changed"]:
        return f"the failure on the changed copy does not print {control.expect!r}"
    restored = detect("restored")
    if restored != PASSED:
        return f"the test did not pass on the restored copy (exit {restored})"
    return ""


def run_all(controls=CONTROLS, root: Path = ROOT, evidence: Path | None = None) -> dict[str, str]:
    results = {}
    with tempfile.TemporaryDirectory(prefix="ppc-wm2-controls-") as tmp:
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
