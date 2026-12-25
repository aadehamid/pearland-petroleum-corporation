"""Run the registered PPC models and require real Apalache counterexamples."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from scripts import verification_report as evidence

QUINT_VERSION = "0.35.0"
APALACHE_VERSION = "0.62.4"
SOURCES = Path("verification/quint")
# Minimum depth per ADR-0071 condition 1.5. A higher local bound may strengthen it.
MODELS = {
    "po01_tank_bounds": ("safety_all", 8),
    "po03_idempotency": ("safety_all", 10),
    "po08_noninterference": ("non_interference", 8),
    "po09_branch_isolation": ("safety_all", 10),
    "po10_policy_authorization": ("safety_all", 8),
    "po14_sis_safety": ("safety_all", 10),
    "po15_sparkplug_lifecycle": ("safety_all", 10),
    "po19_tank_cert_and_crude_switch": ("safety_all", 12),
    "j29_delivery_isolation": ("safety_all", 10),
    "wm2_authority": ("safety_all", 10),
    "wm2_runtime": ("safety_all", 8),
}

# Model, violated invariant, search limit, and exact source substitutions.
MUTANTS = {
    "po03_mutant_order": ("po03_idempotency", "ordered_delivery", 6, (
        ("\n    ledger_txn1_done,\n", "\n    true,\n"),)),
    "po03_mutant_bytes": ("po03_idempotency", "exact_receipts", 6, (
        ("\n    sink1 == expected1,\n", "\n    sink1.keys() == pinned_txn1,\n"),)),
    "po09_mutant_parent": ("po09_branch_isolation", "inv_parent_unmutated", 4, (
        ("\n    parent' = parent,\n", "\n    parent' = advance(grandchild, 20),\n"),)),
    "po09_mutant_checkpoint": ("po09_branch_isolation", "inv_checkpoint_monotonic", 4, (
        ("\n    saved' = saved,\n", "\n    saved' = advance(grandchild, 20),\n"),)),
    "po09_mutant_stream": ("po09_branch_isolation", "inv_paired", 4, (
        ('grandchild.with("extra", grandchild.extra + 1)', 'grandchild.with("weather", grandchild.weather + 1)'),)),
    "po09_mutant_origin": ("po09_branch_isolation", "inv_grandchild_origin", 4, (
        ("grandchild' = left,", "grandchild' = right,"),)),
    "po10_mutant_expiry": ("po10_policy_authorization", "in_window", 4, (
        ("req.tick < 3", "req.tick <= 3"),)),
    "po10_mutant_replay": ("po10_policy_authorization", "scoped_grant", 4, (
        ("    if (allowed) all {", "    if (allowed or replay) all {"),)),
    "po10_mutant_duplicate": ("po10_policy_authorization", "one_effect", 4, (
        ("if (replay) effects else effects + 1", "effects + 1"),)),
    "po14_mutant_1oo3": ("po14_sis_safety", "voter_single_channel_nuisance_immunity", 4, (
        ("bad_cnt == 0 and healthy_viol >= 2", "bad_cnt == 0 and healthy_viol >= 1"),)),
    "po14_mutant_nolatch": ("po14_sis_safety", "latch_persists_without_authorized_reset", 4, (
        ('sis_state\' = if (trip) "TRIPPED_LATCHED" else sis_state',
         'sis_state\' = if (trip) "TRIPPED_LATCHED" else "NORMAL"'),)),
    "po15_mutant_nowrap": ("po15_sparkplug_lifecycle", "seq_in_byte_range", 4, (
        ("pure def inc_u8(x: int): int = if (x >= 255) 0 else x + 1",
         "pure def inc_u8(x: int): int = x + 1"),)),
    "po19_mutant_close_before_open": ("po19_tank_cert_and_crude_switch", "cdu_always_has_open_feed_tank", 6, (
        ("t1_valve_open' = if (switch_to == 1) true else t1_valve_open,", "t1_valve_open' = false,"),
        ("t2_valve_open' = if (switch_to == 2) true else t2_valve_open,", "t2_valve_open' = false,"))),
    "po19_mutant_uncertified_feed": ("po19_tank_cert_and_crude_switch", "no_uncertified_tank_feeds_or_dispatches", 6, (
        ('t2_certified and t2_state == "CERTIFIED" and not(t2_receiving) and not(t2_dispatch_open)',
         't2_state == "QUALITY_HOLD" and not(t2_receiving) and not(t2_dispatch_open)'),)),
    "po19_mutant_double_switch": ("po19_tank_cert_and_crude_switch", "at_most_one_switch_active", 6, (
        ('not(is_switch_active(switch_state)) and active_switches == 0,\n    t1_state == "FEEDING",',
         'true,\n    t1_state == "FEEDING",'),
        ('not(is_switch_active(switch_state)) and active_switches == 0,\n    t2_state == "FEEDING",',
         'true,\n    t2_state == "FEEDING",'))),
    "j29_mutant_global_key": ("j29_delivery_isolation", "branch_keys_disjoint", 6, (
        ('if (branch == "full") (if (load_id == "L1") "full:L1" else "full:L2")\n    else (if (load_id == "L1") "short:L1" else "short:L2")',
         'if (load_id == "L1") "L1" else "L2"'),)),
    "j29_mutant_early_load2": ("j29_delivery_isolation", "no_early_load2", 4, (
        ("action load2_full = all {\n    full_grant2,",
         "action load2_full = all {\n    full_grant1,"),)),
    "j29_mutant_late_leak": ("j29_delivery_isolation", "decision_immutable_after_cutoff", 4, (
        ("action late_credit_or_objection = all {\n    cutoff_locked,\n    snapshot_version' = snapshot_version,",
         "action late_credit_or_objection = all {\n    cutoff_locked,\n    snapshot_version' = snapshot_version + 1,"),)),
    "wm2_mutant_allow_over_deny": ("wm2_authority", "deny_wins", 6, (
        ("\n      and not(denied)\n", "\n      and true\n"),)),
    "wm2_mutant_expired_grant": ("wm2_authority", "grant_window", 8, (
        ("      and cutoff < grantUntil\n", "      and cutoff <= grantUntil\n"),)),
    "wm2_mutant_backdated_grant": ("wm2_authority", "grant_window", 4, (
        ("      and grantRecorded <= cutoff\n", ""),)),
    "wm2_mutant_revoked_grant": ("wm2_authority", "revoked_grant_gives_nothing_later", 8, (
        ("\n      and not(revoked)\n", "\n      and true\n"),)),
    "wm2_mutant_retroactive_revocation": ("wm2_authority", "revocation_not_retroactive", 8, (
        ("cutoff >= later(revocationRecorded, revocationEffective)", "cutoff >= revocationEffective"),)),
    "wm2_mutant_session_cutoff": ("wm2_authority", "cutoff_bound", 4, (
        ("val cutoff = earlier(requested, sessionCutoff)", "val cutoff = requested"),)),
    "wm2_mutant_permit_as_release": ("wm2_authority", "dispatch_needs_release", 6, (
        ("if (access.allowed and release.exists)", "if (access.allowed and (release.exists or permitIssued))"),)),
    "wm2_mutant_access_as_permit": ("wm2_authority", "work_needs_permit", 6, (
        ("if (access.allowed and permitIssued)", "if (access.allowed)"),)),
    "wm2_mutant_release_by_requester": ("wm2_authority", "release_from_lab_only", 4, (
        ('if (lab and issuer != "op1")', "if (lab)"),)),
    "wm2_mutant_self_approval": ("wm2_authority", "separation_of_duties", 4, (
        ('if (human and approver != "agent1")', "if (human)"),)),
    "wm2_mutant_level_two_write": ("wm2_authority", "no_write_below_level_three", 4, (
        ("if (level >= 3 and level <= 4 and approved and not(autonomous))",
         "if (level >= 2 and level <= 4 and approved and not(autonomous))"),)),
    "wm2rt_mutant_close_forgets_unknown_costs": ("wm2_runtime", "close_gate", 4, (
        ("close' = if (unknownCosts == 0 and imbalance == 0)", "close' = if (imbalance == 0)"),)),
    "wm2rt_mutant_one_cent_imbalance": ("wm2_runtime", "close_gate", 4, (
        ("close' = if (unknownCosts == 0 and imbalance == 0)",
         "close' = if (unknownCosts == 0 and imbalance >= -1 and imbalance <= 1)"),)),
    "wm2rt_mutant_tier_jump": ("wm2_runtime", "handoff_tolerance", 3, (
        ("val held = massJump <= 1 and glCents == 0", "val held = massJump <= 2 and glCents == 0"),)),
    "wm2rt_mutant_ledger_moves_at_handoff": ("wm2_runtime", "handoff_tolerance", 3, (
        ("val held = massJump <= 1 and glCents == 0", "val held = massJump <= 1"),)),
    "wm2rt_mutant_dropped_restore_tail": ("wm2_runtime", "restore_needs_the_tail", 6, (
        ('status: if (found >= checkpoint.rows) "RESTORED" else "RECOVERY_GAP",', 'status: "RESTORED",'),)),
    "wm2rt_mutant_non_writer": ("wm2_runtime", "single_writer", 3, (
        ('val allowed = if (kind == "POST") source == "plant" else source == "lab"', "val allowed = true"),)),
    "wm2rt_mutant_stray_write_kept": ("wm2_runtime", "single_writer", 3, (
        ('else if (fails or strays) "ROLLED_BACK"', 'else if (fails) "ROLLED_BACK"'),)),
    "wm2rt_mutant_duplicate_applies_again": ("wm2_runtime", "applied_once", 4, (
        ('else if (known) (if (sameContent) "DUPLICATE" else "QUARANTINED")',
         'else if (known and not(sameContent)) "QUARANTINED"'),)),
    "wm2rt_mutant_other_content_replaces_the_first": ("wm2_runtime", "first_content_is_kept", 4, (
        ('else if (known) (if (sameContent) "DUPLICATE" else "QUARANTINED")', 'else if (sameContent) "DUPLICATE"'),)),
    "wm2rt_mutant_cost_entry_without_its_row": ("wm2_runtime", "entry_with_its_outbox_row", 4, (
        ("    rows' = rows + 1,\n    status' = status.put(rows + 1, \"PENDING\"),\n", "    rows' = rows,\n    status' = status,\n"),)),
    "wm2rt_mutant_entry_without_its_row": ("wm2_runtime", "entry_with_its_outbox_row", 3, (
        ("rows' = if (applied and kind == \"POST\") rows + 1 else rows,",
         "rows' = if (applied and kind == \"POST\" and not(fails)) rows + 1 else rows,"),
        ('else if (fails or strays) "ROLLED_BACK"', 'else if (strays) "ROLLED_BACK"'),
        ("status' = if (applied and kind == \"POST\") status.put(rows + 1, \"PENDING\") else status,",
         "status' = if (applied and kind == \"POST\" and not(fails)) status.put(rows + 1, \"PENDING\") else status,"))),
    "wm2rt_mutant_outbox_out_of_order": ("wm2_runtime", "outbox_in_order", 6, (
        ("      pending.forall(other => other >= row),\n", ""),)),
    "wm2rt_mutant_dead_letter_overtakes": ("wm2_runtime", "outbox_in_order", 6, (
        ("      pending.forall(other => other >= row),\n", "      answer == \"FATAL\" or pending.forall(other => other >= row),\n"),)),
    "wm2rt_mutant_dead_letter_dropped": ("wm2_runtime", "no_row_is_dropped", 4, (
        ('else if (answer == "FATAL") status.set(row, "DEAD")', 'else if (answer == "FATAL") status.set(row, "DROPPED")'),)),
    "wm2rt_mutant_partial_fork": ("wm2_runtime", "fork_clones_every_part", 5, (
        ("journal: checkpoint.journal, rows: checkpoint.rows }", "journal: 0, rows: checkpoint.rows }"),)),
    "wm2rt_mutant_gap_reported_as_restored_later": ("wm2_runtime", "recovery_gap_is_reported", 6, (
        ('status: if (found >= checkpoint.rows) "RESTORED" else "RECOVERY_GAP",',
         'status: if (found + 1 >= checkpoint.rows) "RESTORED" else "RECOVERY_GAP",'),)),
}


def mutate(text: str, edits) -> str:
    for before, after in edits:
        if text.count(before) != 1 or before == after:
            raise ValueError(f"Mutation requires one distinct source match for {before!r}")
        text = text.replace(before, after)
    return text


def solver_states(output: str) -> tuple[list[str], list[int], list[int]]:
    """Capture what ran even if the observed bound or version falls short."""
    versions = re.findall(r"^# APALACHE version: (\S+)", output, re.M)
    depths = [int(n) for n in re.findall(r"^State (\d+): state invariant \d+ holds\.", output, re.M)]
    violations = [int(n) for n in re.findall(r"^State (\d+): state invariant \d+ violated\.", output, re.M)]
    return versions, depths, violations


def verdict(output: str, code: int, limit: int, mutant: bool) -> tuple[str, int, str]:
    """Require the solver's own bound and outcome as well as the Quint summary."""
    versions, depths, violations = solver_states(output)
    outcomes = re.findall(r"^The outcome is: (\S+)", output, re.M)
    stamps = re.findall(r"^\[(ok|violation)\]", output, re.M)
    errors = re.findall(r"^error: (.*)$", output, re.M)
    if errors and (not mutant or errors != ["found a counterexample"]):
        raise ValueError(f"Quint reported {', '.join(errors)}")
    if versions != [APALACHE_VERSION]:
        raise ValueError(f"Missing or unexpected Apalache version {versions}")
    if mutant:
        if (code != 1 or stamps != ["violation"] or outcomes != ["Error"] or not violations
                or max(violations) > limit or not errors):
            raise ValueError("Expected an executed invariant violation and counterexample")
        return "counterexample", max(violations), versions[0]
    if code or stamps != ["ok"] or outcomes != ["NoError"] or violations or max(depths, default=-1) != limit:
        raise ValueError(f"Verification did not establish the required {limit} steps")
    return "passed", limit, versions[0]


def cli(attempts: list[dict] | None = None) -> tuple[list[str], str]:
    pin = os.environ.get("PPC_QUINT_VERSION", QUINT_VERSION)
    if pin != QUINT_VERSION:
        raise ValueError("Quint version differs from the approved pin")
    local = shutil.which("quint")
    npx = shutil.which("npx")
    for command in ([local] if local else [], [npx, "--yes", f"@informalsystems/quint@{pin}"] if npx else []):
        if command:
            probe = {"command": [*command, "--version"]}
            if attempts is not None:
                attempts.append(probe)
            version = subprocess.run(probe["command"], text=True, capture_output=True, timeout=90)
            probe["exit_code"] = version.returncode
            if version.returncode == 0 and re.fullmatch(r"\d+\.\d+\.\d+", version.stdout.strip()):
                probe["version"] = version.stdout.strip()
            if version.returncode == 0 and version.stdout.strip() == pin:
                return command, version.stdout.strip()
    raise FileNotFoundError(f"Quint {pin} is unavailable")


def run_case(report: Path, work: Path, command: list[str], version: str, label: str, steps: int) -> None:
    start = time.monotonic_ns()
    mutant = label in MUTANTS
    if mutant:
        model, invariant, bound, edits = MUTANTS[label]
    else:
        model = label
        invariant, minimum = MODELS[label]
        bound = max(steps, minimum, 8)
    source = SOURCES / f"{model}.qnt"
    inputs = evidence.input_hashes([source, Path("scripts/quint_checks.py")])
    spec = evidence.ROOT / source
    args = [*command, "verify", f"--main={model}", f"--invariant={invariant}", f"--max-steps={bound}"]
    metadata = dict(tool="Quint", version=version, inputs=inputs, started_ns=start,
                    invariant=invariant, requested_depth=bound, model=model)
    attempted = []
    try:
        if mutant:
            text = mutate(spec.read_text(encoding="utf-8"), edits)
            spec = work / f"{label}.qnt"
            spec.write_text(text, encoding="utf-8")
        else:
            attempted = [*command, "typecheck", str(spec)]
            metadata["typecheck"] = attempted
            subprocess.run(attempted, cwd=work, check=True, timeout=90)
        args.append(str(spec))
        metadata["verified_sha256"] = evidence.sha256(spec.read_bytes())
        if not mutant and metadata["verified_sha256"] != inputs[str(source)]:
            raise ValueError("Model changed during typecheck")
        attempted = args
        proc = subprocess.run(args, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=600)
        metadata.update(exit_code=proc.returncode, output_sha256=evidence.sha256(proc.stdout.encode()))
        try:
            status, depth, apalache = verdict(proc.stdout, proc.returncode, bound, mutant)
        except ValueError:
            versions, depths, violations = solver_states(proc.stdout)
            if len(versions) == 1:
                metadata["apalache"] = versions[0]
            if depths or violations:
                metadata["depth"] = max(depths + violations)
            print(proc.stdout[-3500:], file=sys.stderr)
            raise
        if evidence.sha256(spec.read_bytes()) != metadata["verified_sha256"]:
            raise ValueError("Model changed during verification")
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        if isinstance(exc, subprocess.CalledProcessError):
            metadata["exit_code"] = exc.returncode
        # A solver that ran out of time found neither a proof nor a counterexample.
        outcome = evidence.TIMEOUT if isinstance(exc, subprocess.TimeoutExpired) else "failed"
        evidence.record(report, label, status=outcome, command=attempted, reason=str(exc), **metadata)
        raise
    evidence.record(report, label, status=status, depth=depth, command=args, apalache=apalache, **metadata)
    print(f"  {status}  {label} ({invariant}, depth {depth}, Apalache {apalache})", flush=True)


def run_replay(report: Path, command: list[str], version: str) -> None:
    """Keep sampled simulator agreement separate from the Apalache proof."""
    start = time.monotonic_ns()
    inputs = evidence.input_hashes([
        "scripts/quint_checks.py", "verification/quint/po09_branch_isolation.qnt",
        "verification/quint/po09_trace.py", "generators/world_kernel.py",
        "generators/world_checkpoint.py", "generators/equations.py",
    ])
    args = ["uv", "run", "--no-project", "--with", "numpy", "python3", "-B", "-m",
            "verification.quint.po09_trace", *command]
    metadata = dict(tool="Quint simulation", version=version, command=args, inputs=inputs, started_ns=start)
    try:
        proc = subprocess.run(args, check=True, stdout=subprocess.PIPE, text=True, timeout=240)
        sample = json.loads(proc.stdout)
        actions = sample["actions"]
        if (sample["traces"] != 32 or sample["depth"] != 10 or sample["steps"] != 320 or sample["seed"] != 42
                or set(actions) != {"fork", "forkAgain", "tickLeft", "tickRight", "tickParent",
                                    "tickGrandchild", "drawExtra"}
                or not all(type(n) is int and n > 0 for n in actions.values()) or sum(actions.values()) != 320
                or not sample["packages"]["numpy"] or sample["simulation_command"][:len(command)+1] != [*command, "run"]):
            raise ValueError("Incomplete PO-09 simulation or branch coverage")
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        # A simulation that ran out of time compared nothing, so it is not a failed comparison. The time
        # limit is either the one set here or the shorter one inside the script, which reports it by exit status.
        timed_out = isinstance(exc, subprocess.TimeoutExpired) or (
            isinstance(exc, subprocess.CalledProcessError) and exc.returncode == evidence.TIMEOUT_EXIT)
        outcome = evidence.TIMEOUT if timed_out else "failed"
        evidence.record(report, "po09-traces", status=outcome, reason=str(exc), **metadata)
        raise ValueError("PO-09 trace comparison did not finish" if outcome == evidence.TIMEOUT
                         else "PO-09 trace comparison failed") from exc
    evidence.record(report, "po09-traces", status="passed", reason="32 traces, 320 transitions, seven actions",
                    **metadata, **sample)


def main() -> int:
    report = evidence.start("quint", ["quint-cli", *MODELS, *MUTANTS, "po09-traces"])
    start = time.monotonic_ns()
    attempts = []
    inputs = evidence.input_hashes(["scripts/quint_checks.py"])
    try:
        command, version = cli(attempts)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        last = attempts[-1] if attempts else {}
        evidence.record(report, "quint-cli", tool="Quint", version=last.get("version"), status="unavailable",
                        command=last.get("command", []), inputs=inputs, reason=str(exc), started_ns=start,
                        version_checks=attempts)
        return evidence.finish(report, 1)
    evidence.record(report, "quint-cli", tool="Quint", version=version, status="passed",
                    command=[*command, "--version"], inputs=inputs, started_ns=start, version_checks=attempts)
    try:
        actual = {p.relative_to(evidence.ROOT) for p in (evidence.ROOT / SOURCES).rglob("*.qnt")}
        if actual != {SOURCES / f"{model}.qnt" for model in MODELS}:
            raise ValueError("Quint manifest and source files disagree")
        steps = int(os.environ.get("PPC_QUINT_MAX_STEPS", "8"))
        with tempfile.TemporaryDirectory(prefix="ppc-quint-") as tmp:
            for label in (*MODELS, *MUTANTS):
                print(f"  verify     {label}", flush=True)
                run_case(report, Path(tmp), command, version, label, steps)
        run_replay(report, command, version)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"Quint check failed. {exc}", file=sys.stderr)
        return evidence.finish(report, 1)
    result = evidence.finish(report, 0)
    if result == 0:
        print(f"All {len(MODELS)} Quint specifications and {len(MUTANTS)} counterexamples passed.")
    return result


if __name__ == "__main__":
    sys.exit(main())
