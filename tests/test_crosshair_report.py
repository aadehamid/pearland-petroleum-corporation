"""Regression tests for the inventory-driven CrossHair report gate."""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from verification.crosshair import report


def _sample_source(extra_blank_lines: int = 0, alpha_body: str = "return x >= 0", directive: str = "") -> str:
    pad = "\n" * extra_blank_lines
    dir_line = f"{directive}\n" if directive else ""
    return (
        f"{pad}{dir_line}"
        'def prop_alpha(x: int) -> bool:\n'
        '    """\n'
        '    pre: x >= 0\n'
        '    post: __return__\n'
        '    """\n'
        f"    {alpha_body}\n\n"
        'def prop_beta_boundary(x: int) -> bool:\n'
        '    """\n'
        '    post: __return__\n'
        '    """\n'
        '    return True\n'
    )


def _sample_manifest(
    source_for_hashes: str | None = None,
    *,
    allow: list[str] | None = None,
    timeout: int | None = 10,
    extra_key: str = "",
    include_beta: bool = True,
    alpha_sig: str = "(x: int) -> bool",
    alpha_clauses: list[str] | None = None,
    discharge: dict[str, list[str]] | None = None,
) -> str:
    tree = ast.parse(source_for_hashes or _sample_source())
    hashes = {
        n.name: report.body_digest(n)
        for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name.startswith("prop_")
    }
    allow_toml = "[" + ", ".join(f'"{name}"' for name in (allow or [])) + "]"
    clauses = alpha_clauses if alpha_clauses is not None else ["pre: x >= 0", "post: __return__"]
    clauses_toml = ", ".join(f'"{c}"' for c in clauses)
    beta_line = 'prop_beta_boundary = ["(x: int) -> bool", "post: __return__"]\n' if include_beta else ""
    beta_hash = f'prop_beta_boundary = "{hashes["prop_beta_boundary"]}"\n' if include_beta else ""
    helpers_sha = report.helpers_digest(tree)
    timeout_line = f"timeout = {timeout}\n" if timeout is not None else ""
    extra_line = f"{extra_key}\n" if extra_key else ""
    return (
        f"[check_sample]\n"
        f"{timeout_line}"
        f"{extra_line}"
        f'helpers_sha256 = "{helpers_sha}"\n'
        f"allow_inconclusive = {allow_toml}\n\n"
        f"[check_sample.functions]\n"
        f'prop_alpha = ["{alpha_sig}", {clauses_toml}]\n'
        f"{beta_line}\n"
        f"[check_sample.body_hashes]\n"
        f'prop_alpha = "{hashes["prop_alpha"]}"\n'
        f"{beta_hash}"
        + ("\n[check_sample.inconclusive_discharge]\n" + "".join(
            f"{name} = {json.dumps(row)}\n" for name, row in discharge.items()) if discharge is not None else "")
    )


class CrossHairSummarizeTests(unittest.TestCase):
    def test_complete_report_passes(self):
        out = (
            "/repo/check_sample.py:4: info: Confirmed over all paths.\n"
            "/repo/check_sample.py:10: info: Confirmed over all paths.\n"
        )
        self.assertEqual(report.summarize(out, {4: "prop_alpha", 10: "prop_beta_boundary"}, "check_sample.py"), (2, []))

    def test_expected_source_rejects_other_checkout(self):
        src = Path("/repo/verification/crosshair/check_sample.py").resolve()
        good = f"{src}:4: info: Confirmed over all paths.\n"
        wrong = "/other/verification/crosshair/check_sample.py:4: info: Confirmed over all paths.\n"
        self.assertEqual(report.summarize(good, {4: "prop_alpha"}, "check_sample.py", expected_source=src), (1, []))
        with self.assertRaises(ValueError):
            report.summarize(wrong, {4: "prop_alpha"}, "check_sample.py", expected_source=src)

    def test_order_independent(self):
        out = (
            "/repo/check_sample.py:10: info: Confirmed over all paths.\n"
            "/repo/check_sample.py:4: info: Confirmed over all paths.\n"
        )
        self.assertEqual(report.summarize(out, {4: "prop_alpha", 10: "prop_beta_boundary"}, "check_sample.py"), (2, []))

    def test_allowed_inconclusive_passes_and_reports(self):
        out = (
            "check_sample.py:4: info: Not confirmed.\n"
            "check_sample.py:10: info: Confirmed over all paths.\n"
        )
        self.assertEqual(
            report.summarize(
                out,
                {4: "prop_alpha", 10: "prop_beta_boundary"},
                "check_sample.py",
                allow_inconclusive=frozenset({"prop_alpha"}),
            ),
            (1, ["prop_alpha"]),
        )

    def test_unallowed_inconclusive_fails(self):
        out = (
            "check_sample.py:4: info: Not confirmed.\n"
            "check_sample.py:10: info: Confirmed over all paths.\n"
        )
        with self.assertRaisesRegex(ValueError, "Unallowed inconclusive"):
            report.summarize(out, {4: "prop_alpha", 10: "prop_beta_boundary"}, "check_sample.py")

    def test_boundary_inconclusive_always_fails(self):
        out = (
            "check_sample.py:4: info: Confirmed over all paths.\n"
            "check_sample.py:10: info: Not confirmed.\n"
        )
        with self.assertRaisesRegex(ValueError, "Finite boundary check"):
            report.summarize(
                out,
                {4: "prop_alpha", 10: "prop_beta_boundary"},
                "check_sample.py",
                allow_inconclusive=frozenset({"prop_beta_boundary"}),
            )

    def test_missing_duplicate_substitution_wrong_target_truncated_empty_fail(self):
        expected = {4: "prop_alpha", 10: "prop_beta_boundary"}
        line4 = "check_sample.py:4: info: Confirmed over all paths.\n"
        line10 = "check_sample.py:10: info: Confirmed over all paths.\n"
        bad_cases = {
            "empty": "",
            "missing_one": line4,
            "duplicate_same_count": line4 + line4,
            "wrong_line_same_count": line4 + "check_sample.py:99: info: Confirmed over all paths.\n",
            "wrong_target": line4.replace("check_sample.py", "check_other.py") + line10,
            "truncated_no_newline": line4 + line10.rstrip("\n"),
            "truncated_mid_line": line4 + "check_sample.py:10: info: Confirmed over ",
            "warning_line": line4 + line10 + "check_sample.py:4: warning: timeout\n",
            "counterexample": line4 + "check_sample.py:10: error: false when calling prop_beta_boundary(0)\n",
        }
        for label, payload in bad_cases.items():
            with self.subTest(label=label), self.assertRaises(ValueError):
                report.summarize(payload, expected, "check_sample.py")

    def test_nonzero_exit_and_stderr_fail_even_with_good_stdout(self):
        out = (
            "check_sample.py:4: info: Confirmed over all paths.\n"
            "check_sample.py:10: info: Confirmed over all paths.\n"
        )
        expected = {4: "prop_alpha", 10: "prop_beta_boundary"}
        with self.assertRaisesRegex(ValueError, "exited 1"):
            report.summarize(out, expected, "check_sample.py", exit_code=1)
        with self.assertRaisesRegex(ValueError, "stderr"):
            report.summarize(out, expected, "check_sample.py", stderr="WARNING: something went wrong\n")


class CrossHairInventoryTests(unittest.TestCase):
    def _write(self, root: Path, source: str, manifest: str) -> tuple[Path, Path]:
        src = root / "check_sample.py"
        src.write_text(source, encoding="utf-8")
        man = root / "contracts.toml"
        man.write_text(manifest, encoding="utf-8")
        return man, root

    def test_valid_inventory_and_harmless_relocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            man, folder = self._write(root, _sample_source(extra_blank_lines=0), _sample_manifest())
            specs = report.load_inventory(man, folder)
            self.assertEqual(specs[0].expected_posts, {4: "prop_alpha", 10: "prop_beta_boundary"})

            man, folder = self._write(root, _sample_source(extra_blank_lines=5), _sample_manifest())
            moved = report.load_inventory(man, folder)
            self.assertEqual(moved[0].expected_posts, {9: "prop_alpha", 15: "prop_beta_boundary"})

    def test_weakened_body_and_directive_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            man, folder = self._write(root, _sample_source(alpha_body="return True"), _sample_manifest())
            with self.assertRaisesRegex(ValueError, "property body changed"):
                report.load_inventory(man, folder)

            man, folder = self._write(
                root,
                _sample_source(directive="# crosshair: max_iterations=0"),
                _sample_manifest(),
            )
            with self.assertRaisesRegex(ValueError, "unreviewed CrossHair directive"):
                report.load_inventory(man, folder)

    def test_missing_timeout_unknown_key_and_conflicting_modes_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            man, folder = self._write(root, _sample_source(), _sample_manifest(timeout=None))
            with self.assertRaisesRegex(ValueError, "missing explicit timeout"):
                report.load_inventory(man, folder)

            man, folder = self._write(root, _sample_source(), _sample_manifest(extra_key="time_out = 30"))
            with self.assertRaisesRegex(ValueError, "unknown settings"):
                report.load_inventory(man, folder)

        with self.assertRaises(SystemExit):
            report.main(["--all", "--check-inventory"])
        with self.assertRaisesRegex(ValueError, "Cannot combine"):
            report.main(["--check-inventory", "check_nonexistent"])

    def test_removed_function_or_changed_contract_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pruned = _sample_source().split("def prop_beta_boundary")[0]
            man, folder = self._write(root, pruned, _sample_manifest())
            with self.assertRaisesRegex(ValueError, "prop_\\* mismatch"):
                report.load_inventory(man, folder)

            man, folder = self._write(root, _sample_source(), _sample_manifest(include_beta=False))
            with self.assertRaisesRegex(ValueError, "prop_\\* mismatch"):
                report.load_inventory(man, folder)

            man, folder = self._write(root, _sample_source(), _sample_manifest(alpha_clauses=["post: __return__"]))
            with self.assertRaisesRegex(ValueError, "contract clauses"):
                report.load_inventory(man, folder)

            man, folder = self._write(root, _sample_source(), _sample_manifest(alpha_sig="(x: float) -> bool"))
            with self.assertRaisesRegex(ValueError, "signature changed"):
                report.load_inventory(man, folder)

    def test_unlisted_module_and_boundary_allowlist_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            man, folder = self._write(root, _sample_source(), _sample_manifest())
            (root / "check_extra.py").write_text(_sample_source(), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "inventory mismatch"):
                report.load_inventory(man, folder)
            (root / "check_extra.py").unlink()

            man, folder = self._write(root, _sample_source(), _sample_manifest(allow=["prop_beta_boundary"]))
            with self.assertRaisesRegex(ValueError, "boundary checks cannot be allow_inconclusive"):
                report.load_inventory(man, folder)

            man, folder = self._write(root, _sample_source(), _sample_manifest(allow=["prop_missing"]))
            with self.assertRaisesRegex(ValueError, "unknown allow_inconclusive"):
                report.load_inventory(man, folder)

    def test_repository_inventory_matches_all_modules(self):
        specs = report.load_inventory()
        self.assertEqual(len(specs), 25)
        self.assertEqual(sum(len(s.functions) for s in specs), 301)
        self.assertEqual(sum(len(s.expected_posts) for s in specs), 320)
        for stem in ("check_wm2_contracts", "check_wm2_verification_outcomes", "check_wm2_authority",
                     "check_wm2_calendar", "check_wm2_kimi", "check_wm2_runtime"):
            spec = next(s for s in specs if s.stem == stem)
            self.assertEqual((spec.allow_inconclusive, spec.discharge), (frozenset(), ()))
        j24 = next(s for s in specs if s.stem == "check_j24_equipment_history")
        self.assertEqual(j24.allow_inconclusive, frozenset())
        self.assertEqual(j24.timeout, 60)

    def test_helper_change_and_wrong_checkout_stdin_rejected(self):
        import io
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig = "def _helper(v: int) -> bool:\n    return v >= 0\n\n" + _sample_source()
            weakened = "def _helper(v: int) -> bool:\n    return True\n\n" + _sample_source()
            man, folder = self._write(root, weakened, _sample_manifest(source_for_hashes=orig))
            with self.assertRaisesRegex(ValueError, "helper or constant changed"):
                report.load_inventory(man, folder)

        wrong = "/unrelated/check_j29_delivery.py:58: info: Confirmed over all paths.\n"
        with patch("sys.stdin", io.StringIO(wrong)):
            with self.assertRaisesRegex(ValueError, "Unexpected or partial"):
                report.main(["--stdin", "check_j29_delivery"])


SECONDARY = "tests/test_sample.py::SampleTests.test_alpha"
REASON = "The search over every integer does not finish."


SAMPLE_TEST = (
    "import unittest\n\n\nclass SampleTests(unittest.TestCase):\n"
    "    def test_alpha(self):\n        self.assertTrue(True)\n"
)


class InconclusiveDischargeTests(unittest.TestCase):
    """A search that ends without a conclusion is never a proof (ADR-0098)."""

    def _load(self, root: Path, *, allow, discharge=None, legacy=None, test_source=None,
              runner="python -m unittest tests.test_sample\n"):
        (root / "check_sample.py").write_text(_sample_source(), encoding="utf-8")
        manifest = root / "contracts.toml"
        manifest.write_text(_sample_manifest(allow=allow, discharge=discharge), encoding="utf-8")
        (root / "tests").mkdir(exist_ok=True)
        (root / "tests" / "test_sample.py").write_text(test_source or SAMPLE_TEST, encoding="utf-8")
        (root / "scripts").mkdir(exist_ok=True)
        (root / "scripts" / "check.sh").write_text(runner, encoding="utf-8")
        return report.load_inventory(manifest, root, legacy=legacy or {}, root=root)

    def test_a_new_exception_needs_a_boundary_a_second_test_and_a_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(ValueError, "without a discharge row"):
                self._load(root, allow=["prop_alpha"])
            specs = self._load(root, allow=["prop_alpha"],
                               discharge={"prop_alpha": ["prop_beta_boundary", SECONDARY, REASON]})
            self.assertEqual(specs[0].discharge, (("prop_alpha", "prop_beta_boundary", SECONDARY, REASON),))
            self.assertEqual(specs[0].discharged, frozenset({"prop_alpha"}))

    def test_an_incomplete_or_false_discharge_row_is_rejected(self):
        rows = {
            "is not a \\*_boundary property": ["prop_alpha", SECONDARY, REASON],
            "is not a \\*_boundary property of": ["prop_missing_boundary", SECONDARY, REASON],
            "does not exist": ["prop_beta_boundary", "tests/test_sample.py::SampleTests.test_other", REASON],
            "secondary test .* does not exist": ["prop_beta_boundary", "tests/test_absent.py::A.test_alpha", REASON],
            "is not written as": ["prop_beta_boundary", "see the unit tests", REASON],
            "expected \\[boundary, secondary test, reason\\]": ["prop_beta_boundary", SECONDARY, "  "],
            "expected \\[boundary, secondary test": ["prop_beta_boundary", SECONDARY],
        }
        with tempfile.TemporaryDirectory() as tmp:
            for message, row in rows.items():
                with self.subTest(row=row), self.assertRaisesRegex(ValueError, message):
                    self._load(Path(tmp), allow=["prop_alpha"], discharge={"prop_alpha": row})
            with self.assertRaisesRegex(ValueError, "not in allow_inconclusive"):
                self._load(Path(tmp), allow=[],
                           discharge={"prop_alpha": ["prop_beta_boundary", SECONDARY, REASON]})

    def test_a_second_test_that_is_plainly_not_run_is_refused(self):
        row = {"prop_alpha": ["prop_beta_boundary", SECONDARY, REASON]}
        cases = {
            "not a method of a unittest.TestCase class": dict(
                test_source="class SampleTests:\n    def test_alpha(self):\n        pass\n"),
            "is skipped or expected to fail": dict(
                test_source=SAMPLE_TEST.replace("    def test_alpha", "    @unittest.skip('later')\n    def test_alpha")),
            "is skipped or expected to fail ": dict(
                test_source=SAMPLE_TEST.replace("class SampleTests", "@unittest.expectedFailure\nclass SampleTests")),
            "is skipped or expected to fail  ": dict(
                test_source=SAMPLE_TEST.replace("        self.assertTrue(True)", "        self.skipTest('later')")),
            "do not name": dict(runner="python -m unittest tests.test_other\n"),
            "do not name ": dict(runner="python -m unittest tests.test_sample_extra\n"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            for message, options in cases.items():
                with self.subTest(case=message), self.assertRaisesRegex(ValueError, message.strip()):
                    self._load(Path(tmp), allow=["prop_alpha"], discharge=row, **options)
            for runner in ("python -m unittest tests.test_sample\n", "run tests/test_sample.py here\n"):
                self.assertEqual(len(self._load(Path(tmp), allow=["prop_alpha"], discharge=row, runner=runner)), 1)

    def test_the_gate_row_hashes_the_code_the_properties_call(self):
        files = report.local_import_closure(["verification/crosshair/check_wm2_contracts.py",
                                             "verification/crosshair/check_wm2_verification_outcomes.py"])
        for expected in ("integration/v2/clocks.py", "integration/v2/__init__.py", "integration/__init__.py",
                         "evaluations/v2_r2_prefix_map.py", "scripts/verification_report.py",
                         "verification/crosshair/check_wm2_contracts.py"):
            self.assertIn(expected, files)
        self.assertEqual(files, sorted(set(files)))
        every = report.local_import_closure(
            sorted(p.relative_to(report.ROOT).as_posix() for p in report.CROSSHAIR_DIR.glob("check_*.py")))
        self.assertGreater(len(every), 40)
        self.assertTrue(all((report.ROOT / name).is_file() for name in every))

    def test_a_file_that_does_not_parse_is_still_hashed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "first.py").write_text("import broken\nimport last\n", encoding="utf-8")
            (root / "broken.py").write_text("def broken(:\n", encoding="utf-8")
            (root / "last.py").write_text("VALUE = 1\n", encoding="utf-8")
            self.assertEqual(report.local_import_closure(["first.py"], root), ["broken.py", "first.py", "last.py"])

    def test_exceptions_from_before_the_rule_are_pinned_and_cannot_grow(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pin = {"check_sample": report.names_digest(["prop_alpha"])}
            self.assertEqual(self._load(root, allow=["prop_alpha"], legacy=pin)[0].discharge, ())
            with self.assertRaisesRegex(ValueError, "without a discharge row"):
                self._load(root, allow=["prop_alpha"], legacy={"check_sample": report.names_digest(["prop_other"])})
            with self.assertRaisesRegex(ValueError, "without a discharge row"):
                self._load(root, allow=["prop_alpha"], legacy={"check_other": pin["check_sample"]})

    def test_the_repository_pins_match_the_exceptions_that_predate_the_rule(self):
        specs = {spec.stem: spec for spec in report.load_inventory()}
        legacy = {stem: spec.allow_inconclusive - spec.discharged for stem, spec in specs.items()
                  if spec.allow_inconclusive - spec.discharged}
        self.assertEqual(set(legacy), set(report.LEGACY_UNDISCHARGED_SHA256))
        self.assertEqual(sum(len(names) for names in legacy.values()), 57)
        for stem, names in legacy.items():
            self.assertEqual(report.names_digest(names), report.LEGACY_UNDISCHARGED_SHA256[stem])


class UnfinishedOutcomeTests(unittest.TestCase):
    def test_each_unfinished_check_has_its_own_result(self):
        self.assertEqual(report.classify(subprocess.TimeoutExpired(["crosshair"], 600)), "TIMEOUT")
        self.assertEqual(report.classify(report.Unsupported("numpy")), "UNSUPPORTED")
        self.assertEqual(report.classify(report.Inconclusive("prop_alpha")), "INCONCLUSIVE")
        self.assertEqual(report.classify(ValueError("counterexample")), "failed")
        self.assertEqual(report.classify(OSError("no uv")), "failed")

    def test_an_unconfirmed_search_is_inconclusive_and_a_counterexample_is_a_failure(self):
        source = Path("check_sample.py")
        expected = {4: "prop_alpha", 10: "prop_beta_boundary"}
        confirmed = f"{source.resolve()}:10: info: Confirmed over all paths.\n"
        unknown = f"{source.resolve()}:4: info: Not confirmed.\n"
        with self.assertRaises(report.Inconclusive):
            report.summarize(unknown + confirmed, expected, "check_sample.py", expected_source=source.resolve())
        refuted = f"{source.resolve()}:4: error: false when calling prop_alpha(0)\n"
        try:
            report.summarize(refuted + confirmed, expected, "check_sample.py", expected_source=source.resolve(),
                             exit_code=1)
        except report.Inconclusive:
            self.fail("A counterexample was reported as inconclusive")
        except ValueError:
            pass
        else:
            self.fail("A counterexample was accepted")

    def test_a_module_that_imports_a_c_extension_is_unsupported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for line in ("import numpy as np", "from pyarrow import compute", "import scipy.optimize"):
                source = _sample_source(directive=line)
                (root / "check_sample.py").write_text(source, encoding="utf-8")
                (root / "contracts.toml").write_text(_sample_manifest(source), encoding="utf-8")
                with self.subTest(line=line), self.assertRaises(report.Unsupported):
                    report.load_inventory(root / "contracts.toml", root)

    def test_the_gate_report_receives_the_crosshair_result(self):
        cases = (
            (subprocess.TimeoutExpired(["crosshair"], 600), "TIMEOUT"),
            (report.Inconclusive("Unallowed inconclusive CrossHair check: prop_alpha"), "INCONCLUSIVE"),
            (ValueError("CrossHair reported a counterexample"), "failed"),
        )
        for raised, expected in cases:
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as tmp:
                run = Path(tmp) / "run.json"
                run.write_text(json.dumps({"schema": "ppc-verification/1", "gate": "checks", "status": "incomplete",
                                           "expected": ["crosshair"], "results": {}, "omissions": {}}),
                               encoding="utf-8")
                with patch.dict(os.environ, {"PPC_CHECK_REPORT": str(run)}), \
                        patch.object(report, "run_crosshair", side_effect=raised), \
                        self.assertRaises((ValueError, subprocess.TimeoutExpired)):
                    report.main(["--all"])
                row = json.loads(run.read_text(encoding="utf-8"))["results"]["crosshair"]
                self.assertEqual(row["status"], expected)
                self.assertTrue(row["reason"])
                self.assertEqual(row["tool"], "CrossHair")
                self.assertIn("verification/crosshair/contracts.toml", row["input_sha256"])

    def test_a_single_module_run_or_another_manifest_writes_no_gate_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "run.json"
            run.write_text("{}", encoding="utf-8")
            with patch.dict(os.environ, {"PPC_CHECK_REPORT": str(run)}), \
                    patch.object(report, "run_crosshair", side_effect=subprocess.TimeoutExpired(["x"], 1)), \
                    self.assertRaises(subprocess.TimeoutExpired):
                report.main(["check_wm2_contracts"])
            self.assertEqual(run.read_text(encoding="utf-8"), "{}")


if __name__ == "__main__":
    unittest.main()
