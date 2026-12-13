"""Tests verifying PPC-REVIEW-008 and PPC-LOG-001 HTML docs stay synced with generators."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import build_program_build_log, build_world_model_compendium

PPC_ROOT = Path(__file__).resolve().parent.parent


class TestLivingDocsSync(unittest.TestCase):
    def test_world_model_compendium_in_sync_and_drift_fails_closed(self) -> None:
        self.assertTrue(build_world_model_compendium.check_compendium())
        proc = subprocess.run(
            [sys.executable, "scripts/build_world_model_compendium.py", "--check"],
            cwd=PPC_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)

        # Positive control: a mutated copy must fail check_compendium().
        with tempfile.TemporaryDirectory() as tmp:
            tampered = Path(tmp) / "compendium.html"
            tampered.write_text(
                build_world_model_compendium.OUT_REPO.read_text(encoding="utf-8") + "<!-- drift -->",
                encoding="utf-8",
            )
            self.assertFalse(build_world_model_compendium.check_compendium(tampered))

    def test_program_build_log_in_sync_and_drift_fails_closed(self) -> None:
        self.assertTrue(build_program_build_log.check_program_log())
        proc = subprocess.run(
            [sys.executable, "scripts/build_program_build_log.py", "--check"],
            cwd=PPC_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            tampered = Path(tmp) / "build_log.html"
            tampered.write_text(
                build_program_build_log.LOG_HTML.read_text(encoding="utf-8") + "<!-- drift -->",
                encoding="utf-8",
            )
            self.assertFalse(build_program_build_log.check_program_log(tampered))

        rendered = build_program_build_log.LOG_HTML.read_text(encoding="utf-8")
        self.assertIn("6 / 6 PPC-VERIFY-001 families passed in the archived run", rendered)
        self.assertIn("12 / 12 accepted at audit", rendered)
        self.assertIn("Historical PO-01 to PO-12b audit", rendered)
        self.assertIn("Changed inputs await review", rendered)
        self.assertNotIn("12 / 12 Accepted", rendered)
        self.assertNotIn("All 6 families pass today", rendered)
        self.assertIn("The recorded run passed all six families", rendered)
        self.assertIsNone(build_program_build_log._safe_href("javascript:alert(1)"))
        self.assertEqual(
            build_program_build_log._safe_href("../independent-review/PPC-REVIEW-008.html"),
            "../independent-review/PPC-REVIEW-008.html",
        )

    def test_generators_and_living_log_contain_no_local_user_paths(self) -> None:
        for rel in (
            "scripts/build_world_model_compendium.py",
            "scripts/build_program_build_log.py",
            "docs/enterprise-architecture/08-implementation/PPC-GUIDE-001_System_Walkthrough_and_Build_Story.md",
            "docs/enterprise-architecture/08-implementation/PPC-LOG-001_Program_Build_and_Decision_Log.md",
            "docs/enterprise-architecture/08-implementation/PPC-LOG-001_Program_Build_and_Decision_Log.html",
            "docs/enterprise-architecture/independent-review/PPC-REVIEW-008_Refinery_A_World_Model_Compendium.html",
        ):
            text = (PPC_ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("/Users/", text, msg=f"Hardcoded local user path found in {rel}")


if __name__ == "__main__":
    unittest.main()
