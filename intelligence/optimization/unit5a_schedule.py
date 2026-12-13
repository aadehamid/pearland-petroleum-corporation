"""Read-only Unit 5A staffing comparison for the sealed offline Planner issue (ADR-0088)."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import ortools
from ortools.sat.python import cp_model

from generators.unit5a_access import instant
from generators.unit5a_cpm import Trial, Window, capacity_gaps, simulate
from generators.unit5a_network_access import (
    ISSUED_SHA256,
    SOURCE_SHA256,
    read_offline_trial,
)

SEED = 17
TIME_LIMIT_SECONDS = 30
Options = dict[str, dict[int, Window]]


def _digest(value: object) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(raw.encode()).hexdigest()


def _placements(network: dict, schedule: dict, issued: Trial) -> Options:
    """Keep deferrals that PPC can replay alone without moving other work or changing a hold."""
    fixed = {h["activity_id"] for h in issued.holds}
    fixed.update((network["start_activity"], network["handback_activity"]))
    choices = {}
    for key, slot in sorted(issued.windows.items()):
        choices[key] = {slot.first: slot}
        if key in fixed:
            continue
        for offset in range(1, 1 + slot.float_shifts):
            trial = simulate(network, schedule, delay=(key, offset))
            if trial.holds != issued.holds:
                continue
            if any(w.load != issued.windows[k].load for k, w in trial.windows.items() if k != key):
                continue
            window = trial.windows[key]
            if window.last <= schedule["total_shifts"]:
                choices[key][window.first] = window
    return choices


def _select(
    choices: Options,
    trades: dict[str, str],
    limits: dict[str, int],
    prior: list[dict],
    max_moves: int,
    resources: dict[str, list[str]],
    *,
    hard_caps: bool,
) -> tuple[dict[str, int], int] | None:
    """First check full coverage. Then minimize uncovered effort, moves and elapsed delay in that order."""
    model = cp_model.CpModel()
    demand = defaultdict(list)
    occupied = defaultdict(list)
    additions = defaultdict(list)
    selected = {}
    moves, delays = [], []
    for key, options in choices.items():
        first = min(options)
        chosen = {start: model.new_bool_var(f"{key}_{start}") for start in options}
        selected[key] = chosen
        model.add_exactly_one(chosen.values())
        moves.append(1 - chosen[first])
        for start, slot in options.items():
            delays.append((start - first) * chosen[start])
            for shift, people in slot.load.items():
                demand[(shift + 1) // 2, trades[key]].append(people * chosen[start])
                for obj in resources[key]:
                    occupied[obj, shift].append(chosen[start])
                    if shift not in options[first].load:
                        additions[obj, shift].append(chosen[start])
    # Keep any existing sharing under review. If a new user enters a
    # resource window, it must be the only activity using that object then.
    for window, entrants in additions.items():
        for entrant in entrants:
            model.add(sum(occupied[window]) <= 1).only_enforce_if(entrant)
    model.add(sum(moves) <= max_moves)
    original = {(r["day"], r["trade"]): r["unfilled"] for r in prior}
    gaps = []
    for (day, trade), load in demand.items():
        allowed = 0 if hard_caps else original.get((day, trade), 0)
        gap = model.new_int_var(0, allowed, f"gap_{trade}_{day}")
        model.add_max_equality(gap, [0, sum(load) - limits[trade]])
        gaps.append(gap)
    # No tie-break can outweigh one uncovered person-shift.
    max_delay = sum(max(opts) - min(opts) for opts in choices.values())
    model.minimize((sum(gaps) * (max_moves + 1) + sum(moves)) * (max_delay + 1) + sum(delays))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = SEED
    solver.parameters.max_time_in_seconds = TIME_LIMIT_SECONDS
    status = solver.solve(model)
    if status == cp_model.INFEASIBLE:
        return None
    if status != cp_model.OPTIMAL:
        raise RuntimeError(f"CP-SAT returned {solver.status_name(status)}. No optimum established.")
    starts = {k: next(i for i, yes in opts.items() if solver.value(yes)) for k, opts in selected.items()}
    return starts, solver.value(sum(gaps))


def _shortfall(trial: Trial) -> int:
    return sum(row["unfilled"] for row in trial.coverage_gaps)


def _shared_resources(network: dict, trial: Trial) -> set[tuple[str, int, str]]:
    """Identify work that shares a logistics object in the same shift."""
    uses = defaultdict(set)
    for task in network["tasks"]:
        key = task["activity_id"]
        for resource in task["resources"]:
            for shift in trial.windows[key].load:
                uses[resource, shift].add(key)
    return {(obj, shift, k) for (obj, shift), jobs in uses.items() if len(jobs) > 1 for k in jobs}


def _replay(
    network: dict,
    schedule: dict,
    issued: Trial,
    choices: Options,
    starts: dict[str, int],
    score: int,
    max_moves: int,
) -> Trial:
    """Recompute the combined schedule with PPC's clocks, handoffs, holds and staffing calculation."""
    trial = simulate(network, schedule, starts=starts)
    if set(starts) != set(choices) or any(
        start not in choices[k] or trial.windows[k].load != choices[k][start].load
        for k, start in starts.items()
    ):
        raise ValueError("Candidate uses an unavailable shift or crew pattern")
    if sum(start != issued.windows[k].first for k, start in starts.items()) > max_moves:
        raise ValueError("Candidate exceeds the permitted number of changes")
    if _shared_resources(network, trial) - _shared_resources(network, issued):
        raise ValueError("Candidate introduces a new shared resource overlap")
    handback = network["handback_activity"]
    if trial.holds != issued.holds or trial.windows[handback].load != issued.windows[handback].load:
        raise ValueError("Candidate changed the handback or a required review")
    if any(row["change"] > 0 for row in trial.coverage_gaps) or _shortfall(trial) != score:
        raise ValueError("Candidate understates or worsens a staffing shortfall")
    return trial


def compare(source: Path, network_path: Path, *, cutoff: datetime, max_moves: int | None = None) -> dict:
    """Return a planning diagnostic. The offline replay has no authority to release a schedule."""
    if cutoff.utcoffset() is None:
        raise ValueError("A cutoff needs a time zone")
    cutoff = cutoff.astimezone(UTC)
    network, schedule = read_offline_trial(network_path, source=source, cutoff=cutoff)
    issued = simulate(network, schedule)
    if max_moves is not None and (type(max_moves) is not int or not 0 <= max_moves <= len(issued.windows)):
        raise ValueError("The number of changes must be a whole number within the activity count")
    choices = _placements(network, schedule, issued)
    movable = sum(len(opts) > 1 for opts in choices.values())
    limit = movable if max_moves is None else min(max_moves, movable)
    trades = {r["activity_id"]: r["primary_craft"] for r in schedule["activities"]}
    resources = {t["activity_id"]: t["resources"] for t in network["tasks"]}
    args = (choices, trades, network["daily_limits"], issued.coverage_gaps, limit, resources)
    solution = _select(*args, hard_caps=True)
    full_coverage = solution is not None
    if not full_coverage:
        solution = _select(*args, hard_caps=False)
    if solution is None:
        raise RuntimeError("CP-SAT could not reproduce the issued staffing limits")
    starts, score = solution
    candidate = _replay(network, schedule, issued, choices, starts, score, limit)
    if (score == 0) != full_coverage:
        raise RuntimeError("Full coverage and the staffing score disagree")
    moves = []
    for key, slot in sorted(candidate.windows.items()):
        earlier = issued.windows[key]
        if slot.first != earlier.first:
            moves.append(
                {
                    "activity_id": key,
                    "trade": trades[key],
                    "issued_shifts": list(earlier.load),
                    "candidate_shifts": list(slot.load),
                }
            )
    # Count fixed work alone to explain why moving the remaining jobs cannot cover every shift.
    fixed_jobs = [row for row in schedule["activities"] if not limit or len(choices[row["activity_id"]]) == 1]
    fixed_gaps = capacity_gaps(issued.windows, fixed_jobs, network["daily_limits"], schedule["total_shifts"])
    inputs = {
        "issue": network["id"],
        "role": "Planner",
        "cutoff": cutoff.isoformat(),
        "published_at": network["published_at_utc"],
        "network_sha256": ISSUED_SHA256,
        "source_manifest_sha256": SOURCE_SHA256,
        "trial_input_sha256": network["trial_input_sha256"],
        "activities": len(choices),
        "dependencies": len(network["links"]),
        "movable": movable,
        "allowed_starts": {k: sorted(opts) for k, opts in choices.items() if len(opts) > 1},
        "max_moves": max_moves,
        "shift_hours": schedule["shift_hours"],
        "daily_limits": network["daily_limits"],
        "provenance": "SYNTHETIC",
    }
    result = {
        "tool": "unit5a_schedule",
        "mode": "OFFLINE_PLANNER_REPLAY",
        "release_authority": None,
        "classification": "SCENARIO_ASSUMPTION",
        "calculation": "DERIVED",
        "inputs": inputs,
        "input_sha256": _digest(inputs),
        "solver": {
            "name": "OR-Tools CP-SAT",
            "version": ortools.__version__,
            "seed": SEED,
            "workers": 1,
            "time_limit_seconds_per_solve": TIME_LIMIT_SECONDS,
        },
        "scope": "Independent deferrals within issued float. No new resource sharing or larger daily trade gap.",
        "full_coverage_in_scope": "FEASIBLE" if full_coverage else "INFEASIBLE",
        "objective_order": [
            "uncovered_person_shifts",
            "moved_activities",
            "total_start_delay_shifts",
        ],
        "objective_status": "OPTIMAL",
        "decision": "REVIEW_REQUIRED",
        "issued_uncovered_person_shifts": _shortfall(issued),
        "candidate_uncovered_person_shifts": score,
        "total_start_delay_shifts": sum(starts[k] - w.first for k, w in issued.windows.items()),
        "planned_person_shifts": sum(sum(w.load.values()) for w in candidate.windows.values()),
        "handback_shift": candidate.windows[network["handback_activity"]].last,
        "changes": moves,
        "coverage_gaps": candidate.coverage_gaps,
        "gaps_from_fixed_work_alone": fixed_gaps,
        "open_reviews": candidate.holds,
    }
    return {**result, "output_sha256": _digest(result)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cutoff",
        type=instant,
        required=True,
        help="Planner knowledge time with time zone",
    )
    parser.add_argument(
        "--max-moves",
        type=int,
        help="Limit changed activities. Zero checks the issued schedule.",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Build the pinned example in a temporary directory",
    )
    parser.add_argument("--source", type=Path, help="Local sealed v2 issue directory")
    parser.add_argument("--network", type=Path, help="Issued planning supplement")
    args = parser.parse_args()
    if args.demo and (args.source or args.network) or not args.demo and not (args.source and args.network):
        parser.error("Choose --demo or supply both --source and --network")
    try:
        if args.demo:
            from generators.unit5a_network import publish
            from generators.unit5a_v2_domain_bundle import build_unit5a_v2_bundle

            with TemporaryDirectory() as tmp:
                args.source, args.network = Path(tmp) / "v2", Path(tmp) / "network.json"
                build_unit5a_v2_bundle(args.source)
                publish(args.source, args.network)
                result = compare(
                    args.source,
                    args.network,
                    cutoff=args.cutoff,
                    max_moves=args.max_moves,
                )
        else:
            result = compare(args.source, args.network, cutoff=args.cutoff, max_moves=args.max_moves)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
