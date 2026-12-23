"""Regression tests for the inventory-driven CrossHair report gate."""
from __future__ import annotations

import ast
from pathlib import Path
import tempfile
import unittest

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
        self.assertEqual(len(specs), 19)
        self.assertEqual(sum(len(s.functions) for s in specs), 224)
        self.assertEqual(sum(len(s.expected_posts) for s in specs), 224)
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
