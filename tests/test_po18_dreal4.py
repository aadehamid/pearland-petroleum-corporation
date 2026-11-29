#!/usr/bin/env python3
"""PO-18 (FV4) Formal Nonlinear Delta-Complete Verification Tests (dReal4 Container, ADR-0074 D-03)."""
from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

from generators.fcc_dynamic_dae import verify_a7_rational_stoichiometry
from verification.dreal4.verify_po18_dreal4 import (
    DEFAULT_EVIDENCE_PATH,
    _dreal_docker_available,
    build_po18_smt2_queries,
    run_po18_dreal4_suite,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestPO18DReal4Verification(unittest.TestCase):
    def test_committed_po18_dreal4_evidence_digest_and_formula_pins(self) -> None:
        self.assertTrue(DEFAULT_EVIDENCE_PATH.exists(), f"Missing {DEFAULT_EVIDENCE_PATH}")
        ev = json.loads(DEFAULT_EVIDENCE_PATH.read_text(encoding="utf-8"))

        # Verify canonical evidence digest integrity
        digest_obj = json.loads(json.dumps(ev))
        digest_obj.pop("evidence_digest_sha256", None)
        recomputed = hashlib.sha256(
            json.dumps(digest_obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        self.assertEqual(ev["evidence_digest_sha256"], recomputed)

        self.assertEqual(ev["po_id"], "PO-18")
        self.assertTrue(ev["all_checks_passed"])
        self.assertEqual(ev["po18_register_status"], "accepted with conditions")
        self.assertLessEqual(float(ev["precision_delta"]), 1e-3)
        self.assertGreater(float(ev["precision_delta"]), 0.0)

        # Regenerate all 5 SMT-LIB2 queries from live production FCC parameters and assert byte-exact SHA-256 pins
        live_queries = build_po18_smt2_queries()
        self.assertEqual(set(ev["checks"].keys()), set(live_queries.keys()))
        for name, spec in live_queries.items():
            row = ev["checks"][name]
            live_sha = hashlib.sha256(str(spec["smt2"]).encode("utf-8")).hexdigest()
            self.assertEqual(
                row["smt2_sha256"],
                live_sha,
                f"PO-18 SMT-LIB2 query {name!r} drifted from production FccModelParameters/FCC_STOICH; re-run dReal4",
            )
            self.assertTrue(row["passed"], row)
            self.assertEqual(row["actual_verdict"], spec["expected"])

        self.assertEqual(ev["checks"]["arrhenius_positivity_and_monotonicity"]["actual_verdict"], "unsat")
        self.assertEqual(ev["checks"]["production_reaction_extent_and_lump_simplex"]["actual_verdict"], "unsat")
        self.assertEqual(ev["checks"]["simplex_face_invariance_4lump_ode"]["actual_verdict"], "unsat")
        self.assertEqual(ev["checks"]["rachford_rice_flash_uniqueness"]["actual_verdict"], "unsat")
        self.assertEqual(ev["checks"]["mutant_sign_flipped_activation_energy"]["actual_verdict"], "delta-sat")

        # Pair with exact A7 rational mass-sum closure (proving sum(y_lumps) == 1 identically)
        a7 = verify_a7_rational_stoichiometry()
        self.assertTrue(a7["passed"])
        self.assertEqual(a7["reaction_mass_sums"], ["0", "0"])

    def test_live_dreal4_container_execution_when_available(self) -> None:
        ok, _digest, _ver = _dreal_docker_available()
        if not ok:
            self.skipTest("dreal/dreal4:latest Docker image not installed in this environment")
        live = run_po18_dreal4_suite(delta=1e-3)
        self.assertTrue(live["all_checks_passed"], live)
        self.assertEqual(live["po18_register_status"], "accepted with conditions")
        committed = json.loads(DEFAULT_EVIDENCE_PATH.read_text(encoding="utf-8"))
        self.assertEqual(live["evidence_digest_sha256"], committed["evidence_digest_sha256"])


if __name__ == "__main__":
    unittest.main()
