"""WM2-04 (issue 267, ADR-0094): a Tier D window of the Branch runtime with the real FCC solver.

Tier D is the CasADi model of the FCC integrated by SUNDIALS IDAS. This file runs it through
``BranchRuntime.run_d_window`` and holds the closure residuals of the solver to the handoff
tolerances. The solver needs CasADi, so the test has its own file and its own run.
"""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from generators.fcc_dynamic_dae import U_NOM, simulate_fcc_trajectory
from generators.v2 import branch_runtime as br
from integration.v2 import fidelity_tiers as ft, finance_outbox as fo, subledger as sl
from tests.test_wm2_04_runtime import SLICE, at, kernel, queue


class TierDWindowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.mkdtemp(prefix="wm2-04-d-")
        self.addCleanup(shutil.rmtree, self.folder, True)
        outbox = fo.FinanceOutbox(str(Path(self.folder) / "branch.sqlite"), "main")
        self.addCleanup(outbox.close)
        self.runtime = br.BranchRuntime(kernel=kernel(), queue=queue(), subledger=sl.Subledger("main", "2026-05"), outbox=outbox,
                                        workforce_slice=SLICE, scenario_windows=[[at(2), at(3)]])
        self.runtime.advance_to(at(2))

    def test_the_real_solver_closes_a_thirty_minute_window_inside_the_handoff_tolerances(self):
        schedule = [list(U_NOM) for _ in range(30)]
        record = self.runtime.run_d_window(at(2, 30), schedule, dt_seconds=60.0)
        self.assertEqual((record["status"], record["tier"], record["violations"]), (ft.PASS, ft.TIER_D, []))
        residuals = {row["residual"]: row["value"] for row in record["residuals"]}
        self.assertEqual(sorted(residuals), sorted(ft.D_WINDOW_RESIDUALS))
        for row in record["residuals"]:
            self.assertEqual(row["tolerance"], ft.RELATIVE_TOLERANCE[ft.D_WINDOW_RESIDUALS[row["residual"]]])
            self.assertTrue(0.0 <= row["value"] <= row["tolerance"], row)
        direct = simulate_fcc_trajectory(schedule, dt_seconds=60.0)
        self.assertEqual(residuals, {name: direct[name] for name in ft.D_WINDOW_RESIDUALS},
                         "the record holds the residuals of the solver and nothing else")
        self.assertEqual(self.runtime.tier_log.records[-1], record)
        tanks = {name: tank.mass_kg for name, tank in self.runtime.kernel.state.tanks.items()}
        self.runtime.advance_to(at(2, 30))
        self.assertEqual(self.runtime.tier_log.steps["C"], 30, "the kernel walks the same window at Tier C")
        self.assertNotEqual(tanks, {name: tank.mass_kg for name, tank in self.runtime.kernel.state.tanks.items()})

    def test_a_solver_result_with_one_residual_made_larger_stops_the_run(self):
        schedule = [list(U_NOM) for _ in range(30)]
        sound = simulate_fcc_trajectory(schedule, dt_seconds=60.0)
        for name, quantity in ft.D_WINDOW_RESIDUALS.items():
            broken = {**sound, name: ft.RELATIVE_TOLERANCE[quantity] * 1.0001}
            self.setUp()  # a Branch that stopped takes no further window
            with self.assertRaisesRegex(ft.TierHandoffViolation, name):
                self.runtime.run_d_window(at(2, 30), schedule, simulate=lambda u, dt_seconds, broken=broken: broken)
            self.assertEqual([r for r in self.runtime.tier_log.records if r.get("tier") == ft.TIER_D], [])
            self.assertEqual(self.runtime.halted["record"]["violations"], [name])


if __name__ == "__main__":
    unittest.main()
