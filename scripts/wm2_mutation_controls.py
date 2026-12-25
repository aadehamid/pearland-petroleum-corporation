"""Run the World Model v2 negative controls on a disposable copy (issue 264).

Each control changes one piece of the shipped code or data in a temporary copy of the files it
needs, runs the test that should notice, and requires that test to fail by assertion. The
change is then undone and the same test must pass. The working tree is never changed.

A control that cannot be applied exactly once, a test that errors instead of failing, or a
test that still passes on the changed copy is reported as a failed control.

Three controls are detected by CrossHair instead of a test: CrossHair must report a
counterexample for the named property on the changed copy and confirm every condition of the
module on the restored copy.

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
)


@dataclass(frozen=True)
class Control:
    name: str
    claim: str
    file: str
    old: str
    new: str
    test: str
    crosshair: str = ""  # A CrossHair module stem. The test field then names the property.


CONTROLS = (
    Control("cutoff-strict-comparison", "A record ingested exactly at the cutoff is visible",
            "integration/v2/clocks.py", "return ingested_micros <= cutoff_micros", "return ingested_micros < cutoff_micros",
            f"{CONTRACTS}.CutoffRule.test_the_sixty_seconds_between_delivery_and_ingest_are_excluded"),
    Control("cutoff-window-opens-late", "The excluded window starts at delivery",
            "integration/v2/clocks.py", "if delivered_micros <= cutoff_micros:", "if delivered_micros < cutoff_micros:",
            f"{CONTRACTS}.CutoffRule.test_the_sixty_seconds_between_delivery_and_ingest_are_excluded"),
    Control("fold-dropped", "The repeated hour carries fold 1",
            "integration/v2/clocks.py", "fold = 1 if end <= instant < end + _HOUR else 0", "fold = 0",
            f"{CONTRACTS}.ChicagoCalendar.test_repeated_hour_carries_fold_one_and_the_standard_offset"),
    Control("offset-check-dropped", "A Chicago value must carry the offset in force",
            "integration/v2/clocks.py", "if projected.utc_offset != offset_text:", "if False:",
            f"{CONTRACTS}.ChicagoCalendar.test_local_values_with_an_offset_not_in_force_are_rejected"),
    Control("hidden-prefix-moved", "Every v2 hidden prefix is under evaluation/hidden/v2/",
            "infra/r2/r2_prefix_map.yaml", 'v2_priors: "evaluation/hidden/v2/priors/"',
            'v2_priors: "evaluation/hidden/priors/"',
            f"{CONTRACTS}.R2Prefixes.test_the_committed_map_matches_adr_0096_and_keeps_v1"),
    Control("hidden-prefix-rule-widened", "The prefix rule rejects a path outside evaluation/hidden/v2/",
            "evaluations/v2_r2_prefix_map.py", "not prefix.startswith(HIDDEN_V2_ROOT)",
            "not prefix.startswith(HIDDEN_ROOT)",
            f"{CONTRACTS}.R2Prefixes.test_a_hidden_v2_prefix_outside_its_root_is_reported"),
    Control("unknown-key-injected", "A record with an unlisted key is not a valid record",
            "fixtures/golden/wm2_schema_vectors.json", '"canonical_event_id": "evt:example:0001",',
            '"canonical_event_id": "evt:example:0001",\n      "unreviewed_key": "x",',
            f"{CONTRACTS}.ClosedKeySchemas.test_every_golden_valid_record_is_accepted"),
    Control("additional-properties-leak", "The scope accepts no unlisted key",
            "schemas/v2/canonical_superset.schema.json",
            '"scope": {\n      "type": "object",\n      "additionalProperties": false,',
            '"scope": {\n      "type": "object",\n      "additionalProperties": true,',
            f"{CONTRACTS}.ClosedKeySchemas.test_every_golden_invalid_record_is_rejected_for_the_stated_reason"),
    Control("naive-timestamp-accepted", "A timestamp without the Z suffix is rejected",
            "schemas/v2/common.schema.json", "[0-5][0-9]\\\\.[0-9]{6}Z$", "[0-5][0-9]\\\\.[0-9]{6}Z?$",
            f"{CONTRACTS}.ClosedKeySchemas.test_every_golden_invalid_record_is_rejected_for_the_stated_reason"),
    Control("self-approval-allowed", "The approver is never the proposer",
            "integration/v2/contracts.py",
            'if record.get("proposer_actor_id") == record.get("approver_actor_id"):', "if False:",
            f"{CONTRACTS}.ClosedKeySchemas.test_every_golden_invalid_record_is_rejected_for_the_stated_reason"),
    Control("unfinished-check-passes-gate", "A gate with an unfinished check never passes",
            "scripts/verification_report.py", "    if blocked:\n        return INCONCLUSIVE\n", "",
            f"{STATES}.ReportStates.test_each_result_stays_distinct_and_fails_the_gate"),
    Control("timeout-accepted-as-pass", "A TIMEOUT row is never accepted",
            "scripts/verification_report.py", "    if status in BLOCKING:\n        return False\n",
            '    if status in BLOCKING:\n        return True\n',
            f"{STATES}.GateOutcome.test_a_blocking_row_is_never_accepted"),
    Control("quint-timeout-recorded-as-failure", "A solver time limit is recorded as TIMEOUT",
            "scripts/quint_checks.py",
            'evidence.TIMEOUT if isinstance(exc, subprocess.TimeoutExpired) else "failed"', '"failed"',
            f"{STATES}.QuintTimeout.test_a_solver_time_limit_is_recorded_as_timeout"),
    Control("crosshair-timeout-recorded-as-pass", "A CrossHair time limit is recorded as TIMEOUT",
            "verification/crosshair/report.py",
            '    if isinstance(exc, subprocess.TimeoutExpired):\n        return "TIMEOUT"\n',
            '    if isinstance(exc, subprocess.TimeoutExpired):\n        return "passed"\n',
            f"{CROSSHAIR}.UnfinishedOutcomeTests.test_each_unfinished_check_has_its_own_result"),
    Control("undischarged-exception-allowed", "A new CrossHair exception needs a discharge row",
            "verification/crosshair/report.py",
            "if undischarged and legacy.get(stem) != names_digest(undischarged):", "if False:",
            f"{CROSSHAIR}.InconclusiveDischargeTests.test_a_new_exception_needs_a_boundary_a_second_test_and_a_reason"),
    Control("crosshair-cutoff-strict-comparison", "CrossHair finds the input where ingest equals the cutoff",
            "integration/v2/clocks.py", "return ingested_micros <= cutoff_micros", "return ingested_micros < cutoff_micros",
            "prop_visible_exactly_when_ingested_by_cutoff", "check_wm2_contracts"),
    Control("crosshair-hidden-prefix-rule-widened", "CrossHair finds the prefix outside evaluation/hidden/v2/",
            "evaluations/v2_r2_prefix_map.py", "not prefix.startswith(HIDDEN_V2_ROOT)",
            "not prefix.startswith(HIDDEN_ROOT)", "prop_hidden_v2_prefix_boundary", "check_wm2_contracts"),
    Control("crosshair-unfinished-check-passes-gate", "CrossHair finds the gate that passes with an unfinished check",
            "scripts/verification_report.py", "    if blocked:\n        return INCONCLUSIVE\n", "",
            "prop_blocked_gate_never_passes", "check_wm2_verification_outcomes"),
)
CROSSHAIR_TIMEOUT = 30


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


def run_test(copy: Path, test: str) -> tuple[int, str]:
    """Run one test in the copy. The exit code alone carries the outcome."""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    proc = subprocess.run([sys.executable, "-B", "-c", DRIVER, test], cwd=copy, env=env, timeout=300,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return proc.returncode, proc.stdout.decode("utf-8", "replace")


def run_crosshair(copy: Path, module: str, prop: str) -> tuple[int, str]:
    """Run CrossHair on one module of the copy and map its report to the driver's exit codes."""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    args = [sys.executable, "-B", "-m", "crosshair", "check", "--report_all",
            f"--per_condition_timeout={CROSSHAIR_TIMEOUT}", f"verification.crosshair.{module}"]
    proc = subprocess.run(args, cwd=copy, env=env, timeout=600, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    text = proc.stdout.decode("utf-8", "replace").replace("\r\n", "\n")
    lines = [line for line in text.splitlines() if line.strip()]
    refuted = [line for line in lines if re.search(rf"{module}\.py:\d+: error: false when calling {prop}\(", line)]
    confirmed = [line for line in lines if line.endswith(": info: Confirmed over all paths.")]
    log = text + proc.stderr.decode("utf-8", "replace")
    if proc.stderr.strip() or not lines:
        return DID_NOT_RUN, log
    if proc.returncode == 0 and len(confirmed) == len(lines):
        return PASSED, log
    if proc.returncode == 1 and refuted:
        return FAILED_BY_ASSERTION, log
    return DID_NOT_RUN, log


def run_control(control: Control, copy: Path, evidence: Path | None = None) -> str:
    """Return an empty string when the control behaves, or the reason it does not."""
    path = copy / control.file
    clean = path.read_text(encoding="utf-8")
    if clean.count(control.old) != 1:
        return f"expected exactly one match in {control.file}, found {clean.count(control.old)}"

    def detect(stage: str) -> int:
        if control.crosshair:
            code, log = run_crosshair(copy, control.crosshair, control.test)
        else:
            code, log = run_test(copy, control.test)
        if evidence is not None:
            header = (f"control: {control.name}\nclaim: {control.claim}\nfile: {control.file}\nstage: {stage}\n"
                      f"detector: {'CrossHair ' + control.crosshair + ' ' if control.crosshair else ''}{control.test}\n"
                      f"outcome code: {code} (0 passed, 3 failed by assertion or counterexample, 4 did not run)\n\n")
            # The copy lives in a temporary folder. Its path says nothing about the result.
            for folder in sorted({str(copy.resolve()), str(copy)}, key=len, reverse=True):
                log = log.replace(folder, "<copy>")
            (evidence / f"{control.name}.{stage}.log").write_text(header + log, encoding="utf-8")
        return code

    try:
        path.write_text(clean.replace(control.old, control.new), encoding="utf-8", newline="")
        changed = detect("changed")
    finally:
        path.write_text(clean, encoding="utf-8", newline="")
    if changed != FAILED_BY_ASSERTION:
        return f"the test did not fail by assertion on the changed copy (exit {changed})"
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
