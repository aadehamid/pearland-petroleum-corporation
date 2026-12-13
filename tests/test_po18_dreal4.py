#!/usr/bin/env python3
"""PO-18 (FV4) Formal Nonlinear Delta-Complete Verification Tests (dReal4 Container, ADR-0074 D-03, ADR-0076 D-07)."""
from __future__ import annotations

from contextlib import redirect_stdout
import hashlib
import io
import os
import tempfile
import json
import subprocess
import unittest
from unittest.mock import patch
from pathlib import Path

import numpy as np

from generators.equations import FCC_WP1_CALIBRATED_KINETICS
from generators.fcc_dynamic_dae import (
    U_NAMES,
    U_NOM,
    X_NAMES,
    X_NOM,
    Z_NAMES,
    Z_NOM,
    build_fcc_casadi_dae,
    verify_a7_rational_stoichiometry,
)
from verification.dreal4.verify_po18_dreal4 import (
    DEFAULT_EVIDENCE_PATH,
    DREAL_DIGEST,
    DREAL_VERSION,
    DRealUnavailable,
    _dreal_docker_available,
    build_po18_smt2_queries,
    eval_po18_simplex_python_mirror,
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
        # Accepted with conditions per ADR-0076 D-07 (standalone Rachford-Rice flash scope)
        self.assertEqual(ev["po18_register_status"], "accepted with conditions")
        self.assertLessEqual(float(ev["precision_delta"]), 1e-3)
        self.assertGreater(float(ev["precision_delta"]), 0.0)

        # Regenerate all 5 SMT-LIB2 queries from verify_po18_dreal4 and assert byte-exact SHA-256 pins
        live_queries = build_po18_smt2_queries()
        self.assertEqual(set(ev["checks"].keys()), set(live_queries.keys()))
        for name, spec in live_queries.items():
            row = ev["checks"][name]
            live_sha = hashlib.sha256(str(spec["smt2"]).encode("utf-8")).hexdigest()
            self.assertEqual(
                row["smt2_sha256"],
                live_sha,
                f"PO-18 SMT-LIB2 query {name!r} drifted from verify_po18_dreal4 builder; re-run dReal4",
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

    def test_po18_smt_equations_match_production_casadi_alg_eval_and_wp1_kinetics(self) -> None:
        # Mechanically pin PO-18 reaction-extent constants against production CasADi `alg_eval_fn`
        # across 16 corners of the 4D operating box (catches any edit to literals in generators/fcc_dynamic_dae.py!)
        b = build_fcc_casadi_dae()
        for t_rxr in (480.0, 560.0):
            for c_rc in (0.0002, 0.0050):
                for cto in (3.0, 12.0):
                    for w_ccr in (0.010, 0.050):
                        xs = np.ones(len(X_NAMES), dtype=float)
                        xs[0] = t_rxr / X_NOM[0]
                        xs[2] = c_rc / X_NOM[2]
                        zs = np.ones(len(Z_NAMES), dtype=float)
                        zs[1] = cto / Z_NOM[1]
                        us = np.ones(len(U_NAMES), dtype=float)
                        us[4] = w_ccr / U_NOM[4]
                        z_alg_s, y_unr, y_lco = b["alg_eval_fn"](xs, zs, us)
                        z_alg = np.asarray(z_alg_s, dtype=float).ravel() * Z_NOM

                        mirror = eval_po18_simplex_python_mirror(t_rxr, c_rc, cto, w_ccr)
                        self.assertAlmostEqual(float(z_alg[2]), mirror["y_VGO"], delta=1e-12)
                        self.assertAlmostEqual(float(z_alg[3]), mirror["y_naphtha"], delta=1e-12)
                        self.assertAlmostEqual(float(z_alg[4]), mirror["y_lpg"], delta=1e-12)
                        self.assertAlmostEqual(float(z_alg[5]), mirror["y_drygas"], delta=1e-12)
                        self.assertAlmostEqual(float(z_alg[6]), mirror["y_coke"], delta=1e-12)
                        self.assertAlmostEqual(float(y_unr), mirror["y_unr"], delta=1e-12)
                        self.assertAlmostEqual(float(y_lco), mirror["y_lco_sl"], delta=1e-12)

        # Verify Slice 1 4-lump kinetics box encloses FCC_WP1_CALIBRATED_KINETICS
        kin = FCC_WP1_CALIBRATED_KINETICS
        k_gas = kin["k2"] * kin["beta_bc"]
        k_coke = kin["k2"] * (1.0 - kin["beta_bc"])
        self.assertTrue(0.01 <= kin["k1"] <= 50.0)
        self.assertTrue(0.01 <= kin["k3"] <= 50.0)
        self.assertTrue(0.001 <= kin["k4"] <= 20.0)
        self.assertTrue(0.001 <= k_gas <= 20.0)
        self.assertTrue(0.001 <= k_coke <= 10.0)

    def test_unavailable_or_substituted_solver_is_never_a_pass(self):
        probes = []
        with patch.object(subprocess, "run", side_effect=FileNotFoundError):
            self.assertFalse(_dreal_docker_available(probes=probes)[0])
            self.assertEqual(probes[0]["error"], "FileNotFoundError")
            self.assertNotIn("exit_code", probes[0])
            with self.assertRaises(RuntimeError):
                run_po18_dreal4_suite()
        wrong = subprocess.CompletedProcess([], 0, "dreal/dreal4@sha256:" + "0" * 64)
        with patch.object(subprocess, "run", return_value=wrong) as call, self.assertRaises(ValueError):
            _dreal_docker_available()
        call.assert_called_once()
        inspected = subprocess.CompletedProcess([], 0, DREAL_DIGEST)
        with patch.object(subprocess, "run", side_effect=[inspected, wrong]), self.assertRaises(ValueError):
            _dreal_docker_available(probes=probes)
        self.assertTrue(probes[-2]["matched"])
        self.assertEqual(probes[-1]["version"], wrong.stdout)

    def test_solver_digest_may_be_one_of_several_local_names(self):
        alias = "example.invalid/mirror@sha256:" + DREAL_DIGEST.split("sha256:")[1]
        inspected = subprocess.CompletedProcess([], 0, f"{alias}\n{DREAL_DIGEST}\n")
        version = subprocess.CompletedProcess([], 0, DREAL_VERSION)
        with patch.object(subprocess, "run", side_effect=[inspected, version]) as call:
            self.assertEqual(_dreal_docker_available(), (True, DREAL_DIGEST, DREAL_VERSION))
        cmd = call.call_args.args[0]
        self.assertIn("--pull=never", cmd)
        self.assertIn(DREAL_DIGEST, cmd)
        self.assertNotIn(alias, cmd)

    def test_offline_docker_transcript_exercises_the_live_test_and_recorder(self):
        from scripts import verification_report as report, verify_tests

        # Keep this test double and its temporary record out of the enclosing gate.
        pin = json.loads(DEFAULT_EVIDENCE_PATH.read_bytes())

        def docker(command, **kwargs):
            if command[:3] == ["docker", "image", "inspect"]:
                output = DREAL_DIGEST
            elif command[-1] == "--version":
                output = DREAL_VERSION
            else:
                name = Path(command[-1]).stem
                query = Path(command[command.index("-v") + 1].split(":/work:ro")[0]) / f"{name}.smt2"
                expected = pin["checks"][name]
                self.assertEqual(hashlib.sha256(query.read_bytes()).hexdigest(), expected["smt2_sha256"])
                output = expected["raw_output"]
            return subprocess.CompletedProcess(command, 0, output + "\n", "")

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"GITHUB_ACTIONS": "false"}),
            patch.object(report, "git", return_value=tmp),
            patch.object(report, "tree_digest", return_value="fixed"),
        ):
            path = report.start("checks", ["dreal"])
            os.environ["PPC_CHECK_REPORT"] = str(path)
            live_case, = [name for name, key in report.OPTIONAL.items() if key == "dreal"]
            test = unittest.defaultTestLoader.loadTestsFromName(live_case)
            runner = unittest.TextTestRunner(stream=io.StringIO(), resultclass=verify_tests.Results)
            with patch.object(subprocess, "run", side_effect=docker) as call:
                outcome = runner.run(test)
            self.assertTrue(outcome.wasSuccessful(), (outcome.failures, outcome.errors))
            self.assertFalse(outcome.skipped)
            self.assertEqual(call.call_count, 7)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(report.finish(path, 0), 0)
            row = json.loads(path.read_bytes())["results"]["dreal"]
            self.assertEqual(row["status"], "passed")
            self.assertEqual(row["queries"], pin["checks"])
            captured = [p["command"] for p in row["version_checks"] + row["invocations"]]
            self.assertEqual(captured, [item.args[0] for item in call.call_args_list])

    def test_live_dreal4_container_execution_when_available(self) -> None:
        self.live_commands, self.live_probes = [], []
        try:
            live = run_po18_dreal4_suite(delta=1e-3, commands=self.live_commands, probes=self.live_probes)
        except DRealUnavailable as exc:
            self.skipTest(str(exc))
        self.live_evidence = live
        self.assertEqual([row["exit_code"] for row in self.live_probes], [0, 0])
        self.assertEqual(self.live_probes[1]["version"], live["solver_version"])
        self.assertEqual(self.live_probes[1]["command"][-3:], [DREAL_DIGEST, "dreal", "--version"])
        self.assertIn("--pull=never", self.live_probes[1]["command"])
        self.assertEqual({row["query"] for row in self.live_commands}, set(build_po18_smt2_queries()))
        self.assertTrue(live["all_checks_passed"], live)
        self.assertEqual(live["po18_register_status"], "accepted with conditions")
        committed = json.loads(DEFAULT_EVIDENCE_PATH.read_text(encoding="utf-8"))
        self.assertEqual(live["evidence_digest_sha256"], committed["evidence_digest_sha256"])


if __name__ == "__main__":
    unittest.main()
