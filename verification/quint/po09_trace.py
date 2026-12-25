"""Compare live Quint PO-09 transition traces with the PPC simulator."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import subprocess
import tempfile
import sys

import numpy as np

from generators.world_kernel import RefineryWorldKernel, WorldState, WorldEvent, paired_rng
from scripts.verification_report import TIMEOUT_EXIT

TRACES = 32
STEPS = 10
SEED = 42
START = datetime(2026, 6, 15, 8, tzinfo=timezone.utc)
INTERVAL = timedelta(minutes=72)
TICKS = {"tickParent": ("parent", None), "tickLeft": ("left", 24000),
         "tickRight": ("right", 26000), "tickGrandchild": ("grandchild", 20000)}
ACTIONS = {*TICKS, "fork", "forkAgain", "drawExtra"}


def start() -> RefineryWorldKernel:
    model = RefineryWorldKernel(WorldState("world-v1.0.0", "parent", SEED, START))
    model.schedule_event(WorldEvent("limit", START, "HCU_COMPRESSOR_DERATE", {"compressor_circ_fraction": 0.75}))
    return model


def draw(model: RefineryWorldKernel, key: str) -> None:
    offset = model.state.stream_positions.get(key, 0)
    expected = paired_rng(SEED, key).random(offset + 1)[-1]
    if model.draw_uniform(key) != expected:
        raise ValueError(f"{key} differs at offset {offset}")


def tick(model: RefineryWorldKernel, request: int | None) -> None:
    now = model.state.current_time_utc
    if request is not None:
        model.schedule_event(WorldEvent(now.isoformat(), now, "HCU_FEED_SETPOINT",
                                       {"requested_feed_bbl_per_day": request}))
    outcomes = model.advance_to(now + INTERVAL)
    if any(r["status"] != "APPLIED" for r in outcomes):
        raise ValueError(f"Unexpected event rejection {outcomes}")
    draw(model, "weather")


def compare(model: RefineryWorldKernel, expected: dict, name: str) -> None:
    s = model.state
    cut = model.checkpoint()
    effective = min(s.hcu_planned_feed_bbl_per_day, s.hcu_mech_cap_bbl_per_day * s.hcu_compressor_circ_fraction)
    # The model counts elapsed intervals. The simulator counts accepted events separately.
    fields = {"rev": (s.current_time_utc - START) / INTERVAL, "pending": bool(cut["scheduled"]),
              "cap": effective / 1000, "seed": s.root_seed, "weather": s.stream_positions.get("weather", 0),
              "extra": s.stream_positions.get("extra", 0)}
    if fields != {k: v for k, v in expected.items() if k != "processed"}:
        raise ValueError(f"{name}: expected {expected}, got {fields}")
    if not math.isclose(s.hcu_cumulative_processed_bbl, expected["processed"], rel_tol=0, abs_tol=1e-8):
        raise ValueError(f"{name}: expected {expected['processed']} bbl, got {s.hcu_cumulative_processed_bbl}")


def replay(states: list[dict]) -> Counter:
    if len(states) != STEPS + 1 or states[0]["mbt::actionTaken"] != "init":
        raise ValueError("Expected initialization and ten transitions")
    runs = {"parent": start(), "solo": start()}
    saved = runs["parent"].checkpoint_bytes()
    hits = Counter()
    for step, state in enumerate(states):
        action = state["mbt::actionTaken"]
        if action == "fork" and "left" not in runs:
            saved = runs["parent"].checkpoint_bytes()
            for child in ("left", "right"):
                runs[child] = RefineryWorldKernel.from_checkpoint_bytes(saved, child)
        elif action == "forkAgain" and "grandchild" not in runs:
            runs["grandchild"] = RefineryWorldKernel.from_checkpoint_bytes(runs["left"].checkpoint_bytes(), "grandchild")
        elif action == "drawExtra":
            draw(runs["grandchild"], "extra")
        elif action in TICKS:
            branch, request = TICKS[action]
            tick(runs[branch], request)
            if branch == "parent":
                tick(runs["solo"], request)
        elif step:
            raise ValueError(f"Unexpected action {action}")
        if step:
            hits[action] += 1
        if state["forked"] != ("left" in runs) or state["nested"] != ("grandchild" in runs):
            raise ValueError("Fork status differs")
        if runs["parent"].checkpoint_bytes() != runs["solo"].checkpoint_bytes():
            raise ValueError("An intervention changed the parent")
        for name, model in runs.items():
            compare(model, state[name], f"{step} {name}")
        compare(RefineryWorldKernel.from_checkpoint_bytes(saved), state["saved"], "checkpoint")
    return hits


def bigint(obj: dict) -> int | dict:
    return int(obj["#bigint"]) if set(obj) == {"#bigint"} else obj


def run(command: list[str], timeout: float = 90) -> dict:
    """Generate the traces afresh. A missing transition or a mismatch fails the run."""
    source = Path(__file__).with_name("po09_branch_isolation.qnt").resolve()
    hits = Counter()
    args = [*command, "run", "--backend=typescript", f"--seed={SEED}", f"--max-steps={STEPS}",
            f"--max-samples={TRACES}", f"--n-traces={TRACES}", "--mbt", "--verbosity=0",
            "--invariant=safety_all", "--out-itf=path-{seq}.json", str(source)]
    with tempfile.TemporaryDirectory(prefix="ppc-po09-") as tmp:
        subprocess.run(args, cwd=tmp, check=True, timeout=timeout, stdout=sys.stderr)
        paths = sorted(Path(tmp).glob("path-*.json"))
        if len(paths) != TRACES:
            raise ValueError("Missing PO-09 traces")
        for path in paths:
            hits.update(replay(json.loads(path.read_bytes(), object_hook=bigint)["states"]))
    if set(hits) != ACTIONS or sum(hits.values()) != TRACES * STEPS:
        raise ValueError(f"Trace coverage incomplete {hits}")
    return {"traces": len(paths), "depth": STEPS, "actions": dict(hits), "steps": sum(hits.values()),
            "seed": SEED, "packages": {"numpy": np.__version__}, "simulation_command": args}


def main(argv: list[str], timeout: float = 90) -> int:
    """Print the replay summary. A simulation that reaches its time limit gives the exit status TIMEOUT_EXIT."""
    if not argv:
        raise SystemExit("Supply the Quint command as selected by scripts/check_quint.sh")
    try:
        print(json.dumps(run(argv, timeout), sort_keys=True))
    except subprocess.TimeoutExpired as exc:
        print(f"The Quint simulation reached its time limit: {exc}", file=sys.stderr)
        return TIMEOUT_EXIT
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
