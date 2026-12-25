"""Run the Cypher release gates on Relate itself and keep the record of the broken gates (issue 266).

Property ID: ``WM2-ONT-01``. Relate is a program outside the Python packages, and CI does not
install it. ``scripts/check.sh`` runs this file where Relate is installed. The tests in
``tests/test_wm2_03_semantic_release.py`` read the two records this file compares with, so the
Cypher gates are checked on every run, with or without Relate.

Where Relate is not installed, every test here is skipped. An installed Relate of another
version than the pinned one fails the first test and is never used to write a record.

Usage: python3 -m tests.test_wm2_03_relate_live --record
  --record  Run every broken gate on Relate and write ``semantic/gates/v2/relate_broken_gates.json``.
            The record of the sound graph is written by ``scripts/build_semantic_release.py --record-relate``.
"""
from __future__ import annotations

import sys
import unittest
from typing import Any

from integration.v2 import semantic_release as sr
from tests import test_wm2_03_semantic_release as suite

RELATE = sr.relate_binary()


def setUpModule() -> None:
    if RELATE is None:
        raise unittest.SkipTest("Relate is not installed. The recorded runs are checked in tests/test_wm2_03_semantic_release.py.")


def record_broken_gates(binary: str) -> dict[str, Any]:
    """Run each broken gate on Relate and return the rows that differ from the sound graph's."""
    sound = sr.record_relate_evidence(binary, sr.project_lpg(suite.release()))
    fixtures = {}
    for broken in suite.PROJECTED:
        run = sr.record_relate_evidence(binary, sr.project_lpg(suite.broken_graph(broken.name)))
        fixtures[broken.name] = {
            "cypher_seed_sha256": run["cypher_seed_sha256"],
            "changed_rows": {name: rows for name, rows in run["rows"].items() if rows != sound["rows"][name]},
        }
    return {
        "schema_version": sr.SEMANTIC_RELEASE_VERSION,
        "engine": "Relate",
        "relate_version": sound["relate_version"],
        "provenance_class": "OBSERVED",
        "sound_cypher_seed_sha256": sound["cypher_seed_sha256"],
        "query_sha256": sound["query_sha256"],
        "fixtures": {name: fixtures[name] for name in sorted(fixtures)},
    }


class LiveRelateTests(unittest.TestCase):
    maxDiff = None

    def test_1_the_installed_relate_is_the_pinned_version(self):
        self.assertEqual(sr.relate_version(RELATE), sr.RELATE_VERSION, "another Relate version than the pinned one is installed")

    def test_2_relate_returns_the_recorded_rows_of_the_sound_graph(self):
        live = sr.record_relate_evidence(RELATE, sr.project_lpg(suite.release()))
        recorded = suite.json_file(sr.RELATE_EVIDENCE_PATH)
        other = sorted(name for name, rows in live["rows"].items() if rows != recorded["rows"].get(name))
        self.assertFalse(other, f"Relate returns other rows than the recorded ones for: {', '.join(other)}")
        self.assertEqual(live, recorded, "Relate does not return the recorded rows")

    def test_3_relate_returns_the_recorded_rows_of_every_broken_gate(self):
        live = record_broken_gates(RELATE)
        recorded = suite.json_file(suite.BROKEN_RELATE_PATH)
        self.assertEqual(sorted(live["fixtures"]), sorted(recorded["fixtures"]))
        for name in live["fixtures"]:
            with self.subTest(broken_gate=name):
                self.assertEqual(live["fixtures"][name], recorded["fixtures"][name])
        self.assertEqual(live, recorded, "Relate does not return the recorded rows of the broken gates")

    def test_4_a_changed_cypher_rule_fails_on_relate_and_passes_again_when_restored(self):
        # Imported here, so that a disposable copy without the scripts folder can still load this file.
        from scripts import wm2_03_mutation_controls as controls

        results = controls.run_all(controls=controls.LIVE_CONTROLS)
        self.assertEqual(sorted(results), sorted(control.name for control in controls.LIVE_CONTROLS))
        self.assertEqual({name: problem for name, problem in results.items() if problem}, {})


def main(argv: list[str]) -> int:
    if argv != ["--record"]:
        print(__doc__, file=sys.stderr)
        return 2
    if RELATE is None:
        print("Relate is not installed, so nothing was recorded.", file=sys.stderr)
        return 1
    record = record_broken_gates(RELATE)
    suite.BROKEN_RELATE_PATH.write_text(sr.json_text(record), encoding="utf-8")
    changed = sum(len(entry["changed_rows"]) for entry in record["fixtures"].values())
    print(f"ok    wrote {suite.BROKEN_RELATE_PATH.relative_to(suite.ROOT)}: {len(record['fixtures'])} broken gates, "
          f"{changed} changed query answers, Relate {record['relate_version']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
