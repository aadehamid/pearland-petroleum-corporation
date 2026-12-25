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
    def test_r6_record_requires_one_explicit_decision_in_the_program_snapshot(self) -> None:
        log = build_program_build_log
        rows = log._parse_markdown_table(log.LOG_MD.read_text(), "## 2. Current program snapshot")
        row, = [item for item in rows if item[0].startswith("`WP-7D`")]
        for bad in ([], [row, row], [row[:-1]], [row[:-1] + [" "]]):
            with self.subTest(rows=bad), self.assertRaises(ValueError):
                log.r6_record(bad)
        note = log.r6_record(rows)
        self.assertIn("The recorded run passed all six families.", note)
        self.assertIn("The owner must authorize EPM adoption separately.", note)
        self.assertIn("verify conformance and obtain an independent qualification review", note)
        # Test the displayed statements, including the adapter summary above the table.
        summary = log.build_program_log_html().split('<div class="adapter-grid">', 1)[0]
        for view in (summary, build_world_model_compendium.build_compendium()):
            with self.subTest(view=view[0:45]):
                self.assertIn(note, view)
                self.assertNotIn("automatically lifts", view)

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

    def test_parse_markdown_table_rejects_disconnected_and_parses_indented_rows(self) -> None:
        disconnected = "## 3. Log\n| A | B |\n|---|---|\n| 1 | 2 |\n\n| 3 | 4 |\n"
        with self.assertRaisesRegex(ValueError, "Disconnected table row"):
            build_program_build_log._parse_markdown_table(disconnected, "## 3. Log")

        disconnected_indented = "## 3. Log\n| A | B |\n|---|---|\n| 1 | 2 |\n\n | 3 | 4 |\n"
        with self.assertRaisesRegex(ValueError, "Disconnected table row"):
            build_program_build_log._parse_markdown_table(disconnected_indented, "## 3. Log")

        contiguous_indented = "## 3. Log\n| A | B |\n|---|---|\n| 1 | 2 |\n   | 2 | 3 |\n"
        rows = build_program_build_log._parse_markdown_table(contiguous_indented, "## 3. Log")
        self.assertEqual(rows, [["1", "2"], ["2", "3"]])

        for indented_code in ("    | 2 | 3 |", "\t| 2 | 3 |"):
            with self.subTest(indented_code=indented_code):
                md = f"## 3. Log\n| A | B |\n|---|---|\n| 1 | 2 |\n{indented_code}\n"
                rows = build_program_build_log._parse_markdown_table(md, "## 3. Log")
                self.assertEqual(rows, [["1", "2"]])

    def test_other_markdown_table_parsers_reject_disconnected_and_deep_indent(self) -> None:
        import importlib.util
        from evaluations import po01_po12b_audit

        spec = importlib.util.spec_from_file_location(
            "check_package", PPC_ROOT / "docs/enterprise-architecture/check_package.py"
        )
        assert spec and spec.loader
        check_package = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(check_package)

        bad_po = (
            "## 2. Proof-obligation register\n"
            "| PO | Status |\n|---|---|\n"
            "| `PO-01` | accepted |\n\n"
            "| `PO-02` | accepted |\n"
        )
        with self.assertRaisesRegex(ValueError, "Disconnected table row"):
            po01_po12b_audit._register_statuses(bad_po)
        indented_po = (
            "## 2. Proof-obligation register\n"
            "| PO | Status |\n|---|---|\n"
            "   | `PO-01` | accepted |\n"
            "    | `PO-02` | accepted |\n"
            "\t| `PO-03` | accepted |\n"
        )
        self.assertEqual(po01_po12b_audit._register_statuses(indented_po), {"PO-01": "accepted"})
        with self.assertRaisesRegex(ValueError, "Missing section heading"):
            po01_po12b_audit._register_statuses("| `PO-01` | accepted |\n")

        route_errors: list[str] = []
        bad_routes = (
            "### Section\n| Ex | St | Desc | Dest |\n|---|---|---|---|\n"
            "| T1 | ok | d | `INFO-001` |\n\n"
            "| T2 | ok | d | `INFO-001` |\n"
        )
        check_package.routes(route_errors, source=bad_routes)
        self.assertTrue(any("disconnected table row" in e for e in route_errors), route_errors)

        multi_route_errors: list[str] = []
        multi_routes = (
            "### Section\n| Ex | St | Desc | Dest |\n|---|---|---|---|\n"
            "| T1 | ok | d | `INFO-001` |\n\n"
            "| Ex | St | Desc | Dest |\n|---|---|---|---|\n"
            "| T2 | ok | d | `INFO-001` |\n\n"
            "```\n| T3 | ok | d | `INFO-001` |\n```\n"
        )
        multi_parsed = check_package.routes(multi_route_errors, source=multi_routes)
        self.assertFalse(any("disconnected table row" in e for e in multi_route_errors), multi_route_errors)
        self.assertEqual(multi_parsed["INFO-001"], {1, 2})

        with self.assertRaisesRegex(ValueError, "disconnected table row"):
            check_package.fixture_rows(
                "| H | V |\n|---|---|\n| 1 | 2 |\n\n| 3 | 4 |\n", "| H"
            )
        rows = check_package.fixture_rows(
            "   | H | V |\n   |---|---|\n   | 1 | 2 |\n    | 3 | 4 |\n\t| 5 | 6 |\n", "| H"
        )
        self.assertEqual(rows, [["1", "2"]])

        # GFM fence rules in check_package.anchors and build_program_build_log._parse_markdown_table.
        self.assertEqual(
            check_package.anchors("# Real\n````\n```\n# Fake\n````\n```inline``` text\n## Also real\n"),
            {"real", "also-real"},
        )
        fenced_log = (
            "````\n"
            "## 3. Log\n| X | Y |\n|---|---|\n| bad | row |\n"
            "```\n"
            "````\n"
            "## 3. Log\n| A | B |\n|---|---|\n| 1 | 2 |\n"
        )
        self.assertEqual(build_program_build_log._parse_markdown_table(fenced_log, "## 3. Log"), [["1", "2"]])

        from scripts import build_newcomer_deck
        tricky = "````\r\n```\r\n| fake |\r\n~~~\r\n````\r\n```inline``` text\n| real |\r\n"
        for fn in (build_newcomer_deck._outside_fences, po01_po12b_audit._outside_fences, check_package._outside_fences):
            with self.subTest(fn=fn.__module__):
                self.assertEqual([line for line in fn(tricky) if line], ["```inline``` text", "| real |"])


if __name__ == "__main__":
    unittest.main()
