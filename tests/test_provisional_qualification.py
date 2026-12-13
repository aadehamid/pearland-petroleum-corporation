"""Alternate metadata cannot confer authority on the unfinished EPM ontology."""
from contextlib import ExitStack
from itertools import product
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from evaluations import r6_qualification as r6


def synthetic_adapters():
    return {
        name: {
            "upstream_short_name": name.upper(),
            "upstream_repo_slug": f"synthetic/{name}",
            "adapter_version": "0.1.0",
            "pinned_commit": digit * 40,
            "maturity_status": "APPROVED_UPSTREAM_RELEASE",
            "qualification_cap": "QUALIFIED",
            "approved_upstream_release": f"synthetic-{name}-1",
            "pending_upstream_dependencies": [],
        }
        for name, digit in zip(("epm", "ice", "edi", "ece"), "abcd", strict=True)
    }


class TestProvisionalLimit(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(r6, "load_upstream_adapters", side_effect=AssertionError("Use synthetic metadata only")))
        self.adapters = synthetic_adapters()

    def test_four_approval_labels_do_not_qualify_the_release(self):
        report = r6.evaluate_r6_qualification(adapters_override=self.adapters)
        self.assertTrue(report["all_six_verify_families_passed"])
        self.assertEqual(report["qualification_verdict"], "QUALIFIED_PROVISIONAL")
        gate = report["upstream_release_gate"]
        self.assertEqual(gate["blocking_adapters"], ["epm"])
        self.assertFalse(gate["full_qualified_allowed"])
        self.assertIn("epm_owner_release_required", gate["adapters"]["epm"]["blocking_reasons"])

    def test_input_changes_after_inspection_cannot_rewrite_the_report(self):
        report = r6.evaluate_r6_qualification(adapters_override=self.adapters)
        self.adapters["ece"]["pending_upstream_dependencies"].append("new synthetic dependency")
        self.assertEqual(report["upstream_release_gate"]["adapters"]["ece"]["pending_upstream_dependencies"], [])
        self.assertEqual(r6.canonical_json_sha256(report, exclude_key="evidence_digest_sha256"),
                         report["evidence_digest_sha256"])

    def test_preview_metadata_is_inert_even_if_it_cannot_be_serialized(self):
        base = r6.evaluate_r6_qualification(adapters_override=self.adapters)
        self.adapters["epm"].update(approved=True, preview={"version": "1.0.0", "digest": "e" * 64,
                                                          "maturity_status": "APPROVED_UPSTREAM_RELEASE"})
        self.adapters["preview"] = {"content": object()}
        self.assertEqual(r6.evaluate_r6_qualification(adapters_override=self.adapters), base)
        self.adapters["epm"].update(pinned_commit="f" * 40, adapter_version="20.0.1",
                                    approved_upstream_release=None, maturity_status="PROVISIONAL_COMMIT_PIN",
                                    qualification_cap="QUALIFIED_PROVISIONAL")
        changed = r6.evaluate_r6_qualification(adapters_override=self.adapters)
        self.assertEqual(changed["verify_001_families"], base["verify_001_families"])
        self.assertEqual(changed["qualification_verdict"], "QUALIFIED_PROVISIONAL")
        self.assertEqual(changed["upstream_release_gate"]["blocking_adapters"], ["epm"])

    def test_all_combinations_of_claims_and_pin_shapes_keep_the_ceiling(self):
        fields = {
            "maturity_status": ["APPROVED_UPSTREAM_RELEASE", "PROVISIONAL_COMMIT_PIN", "preview"],
            "qualification_cap": ["QUALIFIED", "QUALIFIED_PROVISIONAL"],
            "approved_upstream_release": ["preview", None, True, " "],
            "approved": [False, True],
            "pending_upstream_dependencies": [[], ["preview"], None],
            "adapter_version": ["1.0.1", "preview", None],
            "pinned_commit": ["a" * 40, "0" * 40, "", None],
        }
        for values in product(*fields.values()):
            candidate = dict(zip(fields, values, strict=True))
            self.adapters["epm"].update(candidate)
            gate = r6.inspect_upstream_release_gate(self.adapters)
            self.assertFalse(gate["full_qualified_allowed"], candidate)
            self.assertEqual(gate["mechanical_verdict_cap"], "QUALIFIED_PROVISIONAL", candidate)
            self.assertFalse(gate["adapters"]["epm"]["approved_for_full_qualified"], candidate)
            self.assertEqual(gate["blocking_adapters"], ["epm"], candidate)
            valid = candidate["pinned_commit"] == "a" * 40 and candidate["adapter_version"] == "1.0.1"
            self.assertEqual(gate["all_provisional_pins_valid"], valid, candidate)

    def test_missing_or_malformed_identity_blocks_each_adapter(self):
        invalid = {
            "pinned_commit": [None, "", "0" * 40, "F" * 40, "a" * 39, "a" * 41, "b" * 40 + "\n", 1, True, ["a" * 40]],
            "adapter_version": ["", "1.0", "1.0.0\n", True, None, 1.0],
            "upstream_short_name": ["wrong", "", None],
            "upstream_repo_slug": ["", " ", "repository", "a/b/c", "a/b\n", True, [], None],
        }
        for name in self.adapters:
            for field, bad_values in invalid.items():
                for value in bad_values:
                    current = {**self.adapters, name: {**self.adapters[name], field: value}}
                    gate = r6.inspect_upstream_release_gate(current)
                    self.assertFalse(gate["all_provisional_pins_valid"], (name, field, value))
                    self.assertFalse(gate["adapters"][name]["approved_for_full_qualified"])
            missing = {k: v for k, v in self.adapters.items() if k != name}
            for mapping in (missing, {**missing, name: None}, {**missing, name: []}):
                gate = r6.inspect_upstream_release_gate(mapping)
                self.assertFalse(gate["all_provisional_pins_valid"])
                self.assertIn(name, gate["blocking_adapters"])

    def test_duplicate_repositories_cannot_substitute_for_distinct_pins(self):
        for slug in ("synthetic/edi", "SYNTHETIC/EDI"):
            self.adapters["ice"]["upstream_repo_slug"] = slug
            result = r6.evaluate_r6_qualification(adapters_override=self.adapters)
            self.assertEqual(result["qualification_verdict"], "FAILED")
            self.assertEqual(result["failing_families"], ["semantic_and_graph"])
            gate = result["upstream_release_gate"]
            self.assertFalse(gate["all_provisional_pins_valid"])
            for name in ("ice", "edi"):
                self.assertIn("duplicate_upstream_repo_slug", gate["adapters"][name]["blocking_reasons"])
                self.assertFalse(gate["adapters"][name]["approved_for_full_qualified"])

    def test_approval_fields_are_independent_for_other_adapters(self):
        for key, value in (("maturity_status", True), ("qualification_cap", "preview"),
                           ("approved_upstream_release", False), ("approved_upstream_release", "   "),
                           ("pending_upstream_dependencies", 0), ("pending_upstream_dependencies", None),
                           ("pending_upstream_dependencies", ""), ("pending_upstream_dependencies", {})):
            ece = {**self.adapters["ece"], key: value}
            gate = r6.inspect_upstream_release_gate({**self.adapters, "ece": ece})
            self.assertEqual(gate["blocking_adapters"], ["epm", "ece"], (key, value))

    def test_bad_pin_fails_the_semantic_family_and_cannot_be_overridden(self):
        self.adapters["epm"]["pinned_commit"] = "0" * 40
        for override in (None, {"semantic_and_graph": {"family": "semantic_and_graph", "passed": True, "checks": {}}}):
            report = r6.evaluate_r6_qualification(adapters_override=self.adapters, families_override=override)
            self.assertEqual(report["qualification_verdict"], "FAILED")
            self.assertEqual(report["failing_families"], ["semantic_and_graph"])
            self.assertFalse(report["verify_001_families"]["semantic_and_graph"]["passed"])

    def test_failure_in_any_subset_of_the_six_families_blocks_provisional_qualification(self):
        families = r6.REQUIRED_VERIFY_FAMILIES
        self.assertEqual(len(families), 6)
        with ExitStack() as stack, TemporaryDirectory() as empty:
            # Each evaluator has already classified its evidence. Exercise the real
            # aggregation for all 64 outcome vectors, with all approvals asserted.
            readers = {name: stack.enter_context(patch.object(r6, "_evaluate_" + name)) for name in families}
            for outcomes in product([True, False], repeat=len(families)):
                for name, passed in zip(families, outcomes, strict=True):
                    readers[name].return_value = {"family": name, "passed": passed, "checks": {}}
                report = r6.evaluate_r6_qualification(golden_dir=Path(empty), adapters_override=self.adapters)
                self.assertEqual(report["qualification_verdict"], "QUALIFIED_PROVISIONAL" if all(outcomes) else "FAILED")
                self.assertEqual(report["failing_families"], [n for n, ok in zip(families, outcomes, strict=True) if not ok])

    def test_log_rejects_an_approval_claim_when_all_labels_are_approved(self):
        from scripts import build_program_build_log as build

        read = Path.read_text

        def synthetic_read(path, *args, **kwargs):
            if path.name.endswith(".adapter.json"):
                return json.dumps(self.adapters[path.name.split(".")[0]])
            return read(path, *args, **kwargs)

        with patch.object(Path, "read_text", synthetic_read):
            html = build.build_program_log_html()
        self.assertIn("3 / 4 Approved", html)
        self.assertIn("epm_owner_release_required", html)
        self.assertNotIn("4 / 4 Approved", html)
        self.assertNotIn("automatically lifts", html)
