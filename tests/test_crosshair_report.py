"""The pinned CrossHair CLI can exit zero with inconclusive results."""
import unittest

from verification.crosshair.report import postconditions, summarize


class CrossHairReportTests(unittest.TestCase):
    def test_one_line_contract(self):
        source = 'def prop_lot_basis(basis: str):\n    """post: __return__"""\n    return True\n'
        self.assertEqual(postconditions(source), {2: "prop_lot_basis"})

    def test_finite_boundary_must_confirm(self):
        with self.assertRaisesRegex(ValueError, "prop_timestamp_boundary"):
            summarize("check_contracts.py:10: info: Not confirmed.", {10: "prop_timestamp_boundary"})

    def test_contract_locations_follow_source_not_a_fixed_count(self):
        source = '''def prop_check(value):
    """
    post: __return__
    post: value >= 0
    """
    return True
'''
        self.assertEqual(postconditions(source), {3: "prop_check", 4: "prop_check"})
        for broken in ("def prop_check(): pass", source.replace("post:", "pre:")):
            with self.assertRaises(ValueError):
                postconditions(broken)

    def test_inconclusive_is_not_a_confirmation(self):
        report = (
            "/repo/check_contracts.py:10: info: Not confirmed.\n"
            "/repo/check_contracts.py:20: info: Confirmed over all paths.\n"
        )
        self.assertEqual(summarize(report, {10: "large", 20: "small"}), (1, ["large"]))

    def test_missing_duplicate_or_unrecognized_output_fails(self):
        line = "check_contracts.py:10: info: Confirmed over all paths.\n"
        for output in ("", "WARNING: targets contain no checkable functions", line + line,
                       line.replace(":10:", ":20:"), line.replace("Confirmed over all paths.", "Skipped.")):
            with self.subTest(output=output), self.assertRaises(ValueError):
                summarize(output, {10: "expected"})
        with self.assertRaises(ValueError):
            summarize("", {})

    def test_one_missing_result_fails(self):
        with self.assertRaises(ValueError):
            summarize("check_contracts.py:10: info: Not confirmed.", {10: "one", 20: "two"})
