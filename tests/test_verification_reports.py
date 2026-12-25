"""Check the conditions under which a solver result can count as fresh."""
import ast
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from scripts import quint_checks as quint
from scripts import verification_report as report
from scripts import verify_tests

POSITIVE = """# APALACHE version: 0.62.4 | build: 7954daf
State 10: state invariant 2 holds.
The outcome is: NoError
[ok] No violation found (3012ms).
"""
NEGATIVE = """# APALACHE version: 0.62.4 | build: 7954daf
State 3: state invariant 0 violated.
The outcome is: Error
[violation] Found an issue (3112ms).
error: found a counterexample
"""


class TestSolverEvidence(unittest.TestCase):
    def test_version_and_depth_come_from_the_solver(self):
        self.assertEqual(quint.verdict(POSITIVE, 0, 10, False), ("passed", 10, "0.62.4"))
        for altered in (POSITIVE.replace("10:", "2:"), POSITIVE.replace("0.62.4", "0.62.3"),
                        POSITIVE.replace("[ok]", "[error]"), POSITIVE.replace("NoError", "Error"), ""):
            with self.subTest(output=altered), self.assertRaises(ValueError):
                quint.verdict(altered, 0, 10, False)
        with self.assertRaises(ValueError):
            quint.verdict(POSITIVE, 1, 10, False)

    def test_exit_or_parser_text_cannot_substitute_for_a_counterexample(self):
        self.assertEqual(quint.verdict(NEGATIVE, 1, 4, True), ("counterexample", 3, "0.62.4"))
        for broken, code in (
            ("error: parse error near '[violation]'", 1),
            (NEGATIVE.replace("violated.", "holds."), 1),
            (NEGATIVE.replace("3:", "10:"), 1),
            (NEGATIVE.replace("error: found a counterexample", "error: parse error"), 1),
            (NEGATIVE, 0), (NEGATIVE, 2), (POSITIVE, 0), ("", 1),
        ):
            with self.subTest(output=broken, code=code), self.assertRaises(ValueError):
                quint.verdict(broken, code, 4, True)

    def test_parser_diagnostic_wins_even_with_an_apparent_solver_result(self):
        for transcript, code, mutant in [("", 1, True), (NEGATIVE, 1, True), (POSITIVE, 0, False)]:
            with self.subTest(code=code, mutant=mutant), self.assertRaisesRegex(ValueError, "parsing failed"):
                quint.verdict("error: parsing failed\n" + transcript, code, 10, mutant)

    def test_all_models_and_actual_mutations_are_registered(self):
        actual = {p.stem for p in (report.ROOT / quint.SOURCES).rglob("*.qnt")}
        self.assertEqual(actual, set(quint.MODELS))
        self.assertEqual({k.split("_")[0] if k[:2] == "po" else k: v[1] for k, v in quint.MODELS.items()},
                         dict(po01=8, po03=10, po08=8, po09=10, po10=8, po14=10, po15=10, po19=12,
                              j29_delivery_isolation=10, wm2_authority=10, wm2_runtime=10))
        self.assertEqual(len(quint.MUTANTS), 43)
        for name, (model, invariant, limit, edits) in quint.MUTANTS.items():
            source = (report.ROOT / quint.SOURCES / f"{model}.qnt").read_text(encoding="utf-8")
            self.assertIn(invariant, source)
            self.assertLessEqual(limit, quint.MODELS[model][1])
            self.assertNotEqual(source, quint.mutate(source, edits), name)
            with self.assertRaises(ValueError):
                quint.mutate(source + source, edits)

    def test_registry_covers_every_archived_executable_once(self):
        audit = json.loads((report.ROOT / "fixtures/golden/po01_po12b_verification_audit.json").read_text())
        expected = {ref["path"] for po in audit["obligations"] for ref in po["verified_artifacts"]
                    if ref["path"].endswith((".py", ".qnt"))}
        actual = [test for suite in verify_tests.SUITES.values() for test in suite.tests]
        actual.extend(str(quint.SOURCES / f"{model}.qnt") for model in quint.MODELS)
        self.assertEqual(len(actual), len(set(actual)))
        self.assertFalse(expected - set(actual))
        for suite in verify_tests.SUITES.values():
            self.assertTrue(suite.tests)
            report.input_hashes((*suite.tests, *suite.inputs))

    def test_existing_optional_checks_cannot_disappear_from_the_report(self):
        # The repository check also runs modules outside the proof suites.
        # A conditional live check needs its own result even if its suite passes.
        tests = {name for suite in verify_tests.SUITES.values() for name in suite.tests}
        skipped = set()
        for source in (report.ROOT / "tests").glob("test_*.py"):
            text = source.read_text(encoding="utf-8")
            if "skip" not in text.lower():
                continue
            names = {"skipTest", "skip", "skipIf", "skipUnless", "SkipTest"}
            tree = ast.parse(text)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module == "unittest":
                    names.update(a.asname or a.name for a in node.names if a.name in names)
            for cls in (c for c in tree.body if isinstance(c, ast.ClassDef)):
                for test in (m for m in cls.body if isinstance(m, ast.FunctionDef) and m.name.startswith("test_")):
                    nodes = [*ast.walk(test), *(n for d in cls.decorator_list for n in ast.walk(d))]
                    if any(isinstance(n, ast.Attribute) and n.attr in names or
                           isinstance(n, ast.Name) and n.id in names for n in nodes):
                        skipped.add(f"tests.{source.stem}.{cls.name}.{test.name}")
        self.assertEqual(skipped, set(report.OPTIONAL))
        self.assertIn("unit5a-edi-live", report.OPTIONAL.values())
        for name in (*report.OPTIONAL, *report.ARCHIVES):
            self.assertIn(name.rsplit(".", 2)[0].replace(".", "/") + ".py", tests)
        report.input_hashes(f"fixtures/golden/{archive}" for _, archive in report.ARCHIVES.values())

    def test_compendium_separates_historical_inputs_from_current_suites(self):
        from evaluations.po01_po12b_audit import ARCHIVED_REVISION
        from scripts import build_world_model_compendium as compendium
        html = compendium.build_compendium()
        for file, expected in compendium.REFERENCE_SHA256.items():
            data = subprocess.check_output(["git", "--no-replace-objects", "show", f"{ARCHIVED_REVISION}:{file}"],
                                           cwd=report.ROOT)
            self.assertEqual(report.sha256(data), expected)
            self.assertIn(expected[:12], html)
        scope = compendium._scope_rows()
        keys = [*verify_tests.EXPECTED, "quint-cli", *quint.MODELS, *quint.MUTANTS, "po09-traces"]
        self.assertEqual(scope.count("<tr>"), len(keys))
        for key in keys:
            self.assertEqual(scope.count(f"<tr><td><code>{key}</code>"), 1, key)
        self.assertIn(scope, html)
        for fn in ("volume_bbl_to_mass_kg", "step_tank_with_exact_crossing", "darcy_friction_factor", "cdu_vdu_cut_split"):
            self.assertIn(f"<code>{fn}</code>", html)
        self.assertNotIn("Zero-loss mass aggregation", html)

    def test_optional_live_checks_record_external_input_digests(self):
        self.assertEqual(set(verify_tests.OPTIONAL_INPUTS), set(report.OPTIONAL.values()))
        for key, paths in verify_tests.OPTIONAL_INPUTS.items():
            with self.subTest(key=key):
                self.assertTrue(paths)
                digests = report.input_hashes(paths)
                self.assertEqual(set(digests), set(paths))

        # Verify Results.stopTest records target file digests for a non-dreal optional live check.
        case_id = next(cid for cid, key in report.OPTIONAL.items() if key == "compose-overlay")

        class FakeCase(unittest.TestCase):
            def id(self):
                return case_id

            def runTest(self):
                pass

        case = FakeCase()
        path = report.start("checks", ["compose-overlay"])
        with patch.dict(os.environ, {"PPC_CHECK_REPORT": str(path)}), \
                patch.object(verify_tests, "module_path", return_value="tests/test_wp7c_compose_profiles.py"):
            res = verify_tests.Results(io.StringIO(), descriptions=False, verbosity=0)
            res.startTest(case)
            res.addSuccess(case)
            res.stopTest(case)
        try:
            row = json.loads(path.read_text())["results"]["compose-overlay"]
            self.assertEqual(row["status"], "passed")
            for rel in verify_tests.OPTIONAL_INPUTS["compose-overlay"]:
                self.assertIn(rel, row["input_sha256"])
        finally:
            path.unlink(missing_ok=True)
            path.parent.rmdir()

    def test_eq06_uses_the_slice_one_rate_law_and_default_integrator(self):
        from scripts import build_world_model_compendium as compendium
        text = compendium.build_compendium().split(">EQ-06</span>", 1)[1].split('class="eq-box"', 1)[0]
        self.assertIn("&minus;&phi;(k<sub>1</sub>+k<sub>3</sub>+k<sub>4</sub>)", text)
        self.assertIn("&phi; = exp(&minus;&alpha;<sub>d</sub>&tau;)", text)
        self.assertIn("400 fixed RK4 steps", text)
        self.assertNotIn("rtol", text)

    def test_missing_or_wrong_cli_is_unavailable(self):
        with patch.dict(os.environ, {"PPC_QUINT_VERSION": "0.01"}), self.assertRaises(ValueError):
            quint.cli()
        with patch.object(quint.shutil, "which", return_value=None), self.assertRaises(FileNotFoundError):
            quint.cli()
        with patch.object(quint.shutil, "which", return_value="/quint"), patch.object(
            quint.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "0.33.0")
        ), self.assertRaises(FileNotFoundError):
            quint.cli()


class TestRunEvidence(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(report, "ROOT", self.root))
        self.enterContext(patch.dict(os.environ, {"GITHUB_ACTIONS": "false"}))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.object(report, "git", side_effect=self.git))
        self.enterContext(patch.object(report, "tree_digest", return_value="d" * 64))
        self.inputs = self.root / "model"
        self.inputs.write_bytes(b"first")
        self.revision = "a" * 40

    def git(self, *args):
        if "--git-path" in args:
            return str(self.root / "runs")
        if "HEAD" in args:
            return self.revision
        return ""

    def store(self, status="passed", *, key="case", gate="checks", tool="Python", version="3.12", **extra):
        path = report.start(gate, [key])
        report.record(path, key, status=status, tool=tool, version=version,
                      command=["python3", "-m", "unittest"], inputs=report.input_hashes(["model"]),
                      started_ns=time.monotonic_ns(), **extra)
        return path

    def test_reading_a_report_cannot_claim_live_success(self):
        path = self.store()
        self.assertEqual(report.finish(path, 0), 0)
        self.assertEqual(json.loads(path.read_text())["status"], "passed")
        saved = report.read_saved(path)
        self.assertEqual(saved["status"], "cached")
        self.assertEqual(saved["results"]["case"]["status"], "cached")
        self.assertEqual(saved["results"]["case"]["recorded_status"], "passed")
        self.inputs.write_bytes(b"changed")
        self.assertEqual(report.read_saved(path)["status"], "stale")
        self.inputs.write_bytes(b"first")
        self.revision = "b" * 40
        self.assertEqual(report.read_saved(path)["status"], "stale")

    def test_zero_exit_without_coverage_or_fresh_inputs_fails(self):
        path = report.start("checks", ["case"])
        self.assertNotEqual(report.finish(path, 0), 0)
        self.assertIn("not run", report.summary(json.loads(path.read_text())))
        path = self.store()
        self.inputs.write_bytes(b"changed")
        self.assertNotEqual(report.finish(path, 0), 0)
        stale = json.loads(path.read_text())
        self.assertEqual(stale["status"], "stale")
        self.assertEqual(stale["results"]["case"]["status"], "stale")
        self.assertNotIn("ran no checks", report.summary(stale))
        self.assertIn("Inputs changed", report.summary(stale))
        self.assertEqual(report.read_saved(path)["recorded_status"], "stale")
        self.assertEqual(report.finish(self.store("failed"), 79), 79)
        self.assertNotEqual(report.finish(self.store("unavailable"), 0), 0)

    def test_skipped_optional_run_has_no_live_verdict(self):
        path = self.store("unavailable", key="dreal", reason="No Docker image")
        self.assertEqual(report.finish(path, 0), 0)
        result = json.loads(path.read_text())
        self.assertEqual(result["status"], "passed with omissions")
        self.assertIn("No Docker image", report.summary(result))
        self.assertNotIn("| passed |", report.summary(result))

    def test_stale_row_survives_an_interruption_and_restored_input(self):
        path = self.store("stale", reason="A suite input changed during execution")
        # Even if the checkout matches again, the earlier measurement is stale.
        for pending in (True, False):
            with self.subTest(pending=pending):
                if not pending:
                    self.assertNotEqual(report.finish(path, 0), 0)
                saved = report.read_saved(path)
                self.assertEqual(saved["recorded_status"], "incomplete" if pending else "stale")
                self.assertEqual(saved["status"], "stale")
                self.assertEqual(saved["results"]["case"]["status"], "stale")

    def test_version_probes_cannot_stand_in_for_solver_runs(self):
        relative = Path("fixtures/golden/po18_dreal4_verification_evidence.json")
        archived = (Path(__file__).resolve().parents[1] / relative).read_bytes()
        (self.root / relative).parent.mkdir(parents=True)
        (self.root / relative).write_bytes(archived)
        pin = json.loads(archived)
        image, version = pin["solver_image_digest"], pin["solver_version"]
        inspect = ["docker", "image", "inspect", pin["solver_image"], "--format",
                   "{{range .RepoDigests}}{{println .}}{{end}}"]
        docker = ["docker", "run", "--pull=never", "--rm", "--platform", "linux/amd64"]
        probe = [*docker, image, "dreal", "--version"]
        checks = [{"command": inspect, "required_image": image, "matched": True, "exit_code": 0},
                  {"command": probe, "version": version, "exit_code": 0}]
        queries = pin["checks"]
        calls = [{"query": name, "smt2_sha256": result["smt2_sha256"], "command": [
            *docker, "-v", "/tmp/test:/work:ro", image, "dreal", "--precision", "0.001", f"/work/{name}.smt2",
        ]} for name, result in queries.items()]
        details = dict(tool="dReal", version=version, image=image, version_checks=checks, queries=queries,
                       delta=pin["precision_delta"], invocations=calls)
        self.assertEqual(report.finish(self.store(key="dreal", **details), 0), 0)
        name = calls[0]["query"]
        for change in (
            {"queries": {}}, {"version_checks": []}, {"invocations": []},
            {"invocations": calls[1:]}, {"invocations": [calls[0]] * 5},
            {"queries": {**queries, name: {**queries[name], "passed": False}}},
            {"tool": "Python"}, {"version": "other"}, {"image": "wrong"},
            {"invocations": [{**item, "command": probe} for item in calls]},
            {"queries": {**queries, name: queries[calls[1]["query"]]}},
            {"version_checks": [{**checks[0], "command": []}, checks[1]]},
            {"version_checks": [checks[0], {**checks[1], "command": []}]},
            {"version_checks": [checks[0], {**checks[1], "command": probe[:2] + probe[3:]}]},
            {"version_checks": [checks[0], {**checks[1], "command": [*docker, pin["solver_image"], "dreal", "--version"]}]},
            {"version_checks": [checks[0], {**checks[1], "command": probe[:-1]}]},
            {"invocations": [{**item, "command": item["command"][:2] + item["command"][3:]} for item in calls]},
            {"invocations": [{**item, "command": item["command"][:-2] + ["1", item["command"][-1]]} for item in calls]},
            {"delta": 1.0},
        ):
            with self.subTest(field=next(iter(change))):
                path = self.store(key="dreal", **{**details, **change})
                self.assertNotEqual(report.finish(path, 0), 0)
                row = json.loads(path.read_bytes())["results"]["dreal"]
                self.assertEqual(row["status"], "failed")
                self.assertIn("incomplete", row["reason"])

    def test_saved_incomplete_dreal_row_is_flagged_stale(self):
        relative = Path("fixtures/golden/po18_dreal4_verification_evidence.json")
        archived = (Path(__file__).resolve().parents[1] / relative).read_bytes()
        (self.root / relative).parent.mkdir(parents=True, exist_ok=True)
        (self.root / relative).write_bytes(archived)
        pin = json.loads(archived)
        image, version = pin["solver_image_digest"], pin["solver_version"]
        inspect = ["docker", "image", "inspect", pin["solver_image"], "--format",
                   "{{range .RepoDigests}}{{println .}}{{end}}"]
        docker = ["docker", "run", "--pull=never", "--rm", "--platform", "linux/amd64"]
        probe = [*docker, image, "dreal", "--version"]
        checks = [{"command": inspect, "required_image": image, "matched": True, "exit_code": 0},
                  {"command": probe, "version": version, "exit_code": 0}]
        queries = pin["checks"]
        calls = [{"query": name, "smt2_sha256": result["smt2_sha256"], "command": [
            *docker, "-v", "/tmp/test:/work:ro", image, "dreal", "--precision", "0.001", f"/work/{name}.smt2",
        ]} for name, result in queries.items()]
        details = dict(tool="dReal", version=version, image=image, version_checks=checks, queries=queries,
                       delta=pin["precision_delta"], invocations=calls)
        path = self.store(key="dreal", **details)
        self.assertEqual(report.finish(path, 0), 0)
        self.assertEqual(report.read_saved(path)["status"], "cached")
        saved = json.loads(path.read_text(encoding="utf-8"))
        for change in (
            {"tool": "Python"},
            {"version": "other"},
            {"queries": {}},
            {"invocations": calls[1:]},
            {"version_checks": []},
            {"version_checks": None},
            {"invocations": [None, *calls[1:]]},
            {"invocations": [{**calls[0], "query": []}, *calls[1:]]},
            {"invocations": [{**calls[0], "query": {}}, *calls[1:]]},
            {"recorded_status": None, "queries": {}},
            {"delta": 1.0},
        ):
            with self.subTest(field=next(iter(change))):
                tampered = json.loads(json.dumps(saved))
                tampered["results"]["dreal"].update(change)
                self.assertTrue(report.stale(tampered))
                tampered_path = path.with_name("tampered.json")
                tampered_path.write_text(json.dumps(tampered), encoding="utf-8")
                self.assertEqual(report.read_saved(tampered_path)["status"], "stale")

        unavail_path = self.store("unavailable", key="dreal", reason="Docker unavailable")
        self.assertEqual(report.finish(unavail_path, 0), 0)
        first = report.read_saved(unavail_path)
        self.assertEqual(first["status"], "cached")
        json_view = unavail_path.with_name("view.json")
        json_view.write_text(json.dumps(first), encoding="utf-8")
        second = report.read_saved(json_view)
        self.assertEqual(second["status"], "cached")
        self.assertFalse(report.stale(second))

    def test_only_registered_checks_can_use_a_non_live_result(self):
        for path in (self.store("cached"), self.store("counterexample"),
                     self.store("unavailable", optional=True, reason="No solver"),
                     self.store("skipped", key="dreal"), self.store("passed", key="po18-archive"),
                     self.store("cached", key="po18-archive"),
                     self.store("passed", key="po03_mutant_bytes", gate="quint")):
            with self.subTest(path=path):
                self.assertNotEqual(report.finish(path, 0), 0)
        path = self.store("skipped", key="ece-live", reason="Opt-in only")
        self.assertEqual(report.finish(path, 0), 0)
        saved = report.summary(report.read_saved(path))
        self.assertIn("passed with omissions", saved)
        self.assertIn("Recorded skipped", saved)

    def test_setup_omissions_are_visible_but_cannot_substitute_for_proofs(self):
        path = self.store()
        report.omit(path, "compose-config", "Docker Compose unavailable")
        report.omit(path, "relate", "No Relate queries in either graph or memory")
        with self.assertRaises(ValueError):
            report.omit(path, "kernel", "Z3 unavailable")
        self.assertEqual(report.finish(path, 0), 0)
        data = json.loads(path.read_text())
        self.assertEqual(data["status"], "passed with omissions")
        self.assertIn("Docker Compose unavailable", report.summary(data))
        self.assertIn("No Relate queries in either graph or memory", report.summary(data))
        with self.assertRaises(ValueError):
            report.omit(path, "web-build", "npm unavailable")

    def test_ci_keeps_the_exact_report_including_failures(self):
        path = report.start("checks", ["required"])
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "GITHUB_STEP_SUMMARY": str(self.root / "job.md"),
                                    "RUNNER_TEMP": str(self.root)}):
            self.assertEqual(report.finish(path, 79), 79)
        self.assertEqual(path.read_bytes(), (self.root / "ppc-checks.json").read_bytes())
        self.assertEqual(json.loads(path.read_text())["not_run"], ["required"])
        self.assertIn("not run", (self.root / "job.md").read_text())

    def test_shallow_proof_keeps_the_actual_depth_and_solver_version(self):
        label = "po01_tank_bounds"
        path = report.start("quint", [label])
        for name in ["scripts/quint_checks.py", f"verification/quint/{label}.qnt"]:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"available")
        result = subprocess.CompletedProcess([], 0, POSITIVE.replace("10:", "2:"))
        with patch.object(subprocess, "run", return_value=result), self.assertRaisesRegex(ValueError, "8 steps"):
            quint.run_case(path, self.root, ["quint"], quint.QUINT_VERSION, label, 8)
        self.assertNotEqual(report.finish(path, 0), 0)
        row = json.loads(path.read_text())["results"][label]
        self.assertEqual(row["status"], "failed")
        self.assertEqual((row["requested_depth"], row["depth"], row["apalache"]), (8, 2, "0.62.4"))

    def test_missing_cli_and_wrong_launcher_record_only_the_attempted_command(self):
        driver = self.root / "scripts/quint_checks.py"
        driver.parent.mkdir()
        driver.write_bytes(b"driver")
        npx = "/fixture/bin/npx"
        version_cmd = [npx, "--yes", f"@informalsystems/quint@{quint.QUINT_VERSION}", "--version"]
        for binary, command, version in [(None, [], None), (npx, version_cmd, "0.33.0")]:
            previous = set(self.root.rglob("run.json"))
            with self.subTest(binary=binary), patch.object(
                quint.shutil, "which", side_effect=[None, binary]
            ), patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(command, 0, "0.33.0\n")) as run:
                self.assertNotEqual(quint.main(), 0)
                path, = set(self.root.rglob("run.json")) - previous
                data = json.loads(path.read_text())
                self.assertEqual(data["status"], "failed")
                self.assertEqual(run.call_count, int(binary is not None))
                row = data["results"]["quint-cli"]
                self.assertEqual(row["status"], "unavailable")
                self.assertEqual(row["command"], command)
                self.assertEqual(row["version"], version)
                self.assertEqual(row["input_sha256"]["scripts/quint_checks.py"], report.sha256(b"driver"))

    def test_failed_typecheck_does_not_report_a_verification_command(self):
        label = "po01_tank_bounds"
        path = report.start("quint", [label])
        for name in ["scripts/quint_checks.py", f"verification/quint/{label}.qnt"]:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"available")
        command = ["quint", "typecheck", str(target)]
        with patch.object(subprocess, "run", side_effect=subprocess.CalledProcessError(1, command)) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                quint.run_case(path, self.root, ["quint"], quint.QUINT_VERSION, label, 8)
        self.assertEqual(run.call_count, 1)
        self.assertNotEqual(report.finish(path, 0), 0)
        row = json.loads(path.read_text())["results"][label]
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["command"], command)
        self.assertNotIn("depth", row)

    def test_trace_comparison_requires_real_coverage_and_separate_evidence(self):
        key = "po09-traces"
        actions = {"drawExtra": 35, "fork": 32, "forkAgain": 30, "tickGrandchild": 27,
                   "tickLeft": 61, "tickParent": 77, "tickRight": 58}
        sample = dict(traces=32, depth=10, steps=320, seed=42, actions=actions,
                      packages={"numpy": "2.5.5"}, simulation_command=["quint", "run", "po09_branch_isolation.qnt"])
        for missing in (True, False):
            path = report.start("quint", [key])
            payload = {**sample, "actions": {**actions, "tickRight": 0, "tickLeft": 119}} if missing else sample
            with self.subTest(missing=missing), patch.object(
                report, "input_hashes", return_value={"model": report.sha256(b"first")}
            ), patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, json.dumps(payload))):
                if missing:
                    with self.assertRaises(ValueError):
                        quint.run_replay(path, ["quint"], quint.QUINT_VERSION)
                else:
                    quint.run_replay(path, ["quint"], quint.QUINT_VERSION)
                self.assertEqual(report.finish(path, 0), int(missing))
                row = json.loads(path.read_text())["results"][key]
                self.assertEqual(row["status"], "failed" if missing else "passed")
                self.assertNotIn("apalache", row)
                if not missing:
                    self.assertEqual((row["steps"], row["depth"], row["traces"]), (320, 10, 32))

    def test_missing_solver_package_is_recorded_without_running_tests(self):
        suite = verify_tests.SUITES["kernel"]
        for name in [*suite.inputs, *suite.tests, "scripts/check.sh", "scripts/verify_tests.py"]:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"available")
        path = report.start("checks", ["kernel"])
        with patch.dict(os.environ, {"PPC_CHECK_REPORT": str(path)}), patch.object(
            verify_tests, "version", side_effect=verify_tests.PackageNotFoundError("z3-solver")
        ), patch.object(unittest, "main") as run:
            self.assertNotEqual(verify_tests.run("kernel"), 0)
            run.assert_not_called()
        row = json.loads(path.read_text())["results"]["kernel"]
        self.assertEqual(row["status"], "unavailable")
        self.assertIn("z3-solver", row["reason"])
        self.assertEqual(row["input_sha256"]["generators/equations.py"], report.sha256(b"available"))
        self.assertNotEqual(report.finish(path, 0), 0)

    def test_a_second_test_in_the_same_file_cannot_hide_an_expected_failure(self):
        from types import SimpleNamespace

        class Cases(unittest.TestCase):
            def test_ok(self):
                pass

            @unittest.expectedFailure
            def test_broken(self):
                self.fail("This required check did not pass")

        path = report.start("checks", ["example"])
        for name in ("scripts/check.sh", "scripts/verify_tests.py"):
            (self.root / name).parent.mkdir(exist_ok=True)
            (self.root / name).write_text("placeholder")
        runner = unittest.TextTestRunner(stream=io.StringIO(), resultclass=verify_tests.Results)
        result = runner.run(unittest.defaultTestLoader.loadTestsFromTestCase(Cases))
        self.assertTrue(result.wasSuccessful())
        suite = verify_tests.Suite("required", ("model",), (), ())
        with patch.dict(os.environ, {"PPC_CHECK_REPORT": str(path)}), patch.dict(
            verify_tests.SUITES, {"example": suite}
        ), patch.object(verify_tests, "module_path", return_value="model"), patch.object(
            unittest, "main", return_value=SimpleNamespace(result=result)
        ):
            self.assertNotEqual(verify_tests.run("example"), 0)
        self.assertNotEqual(report.finish(path, 0), 0)
        entry = json.loads(path.read_text())["results"]["example"]
        self.assertEqual(entry["status"], "failed")
        self.assertTrue(entry["failures"][0].endswith("test_broken"))
        self.assertTrue(entry["completed"][0].endswith("test_ok"))

    def test_j29_oracle_live_evidence_required_and_stale_on_oracle_change(self):
        oracle_file = self.root / "external_oracle.py"
        oracle_file.write_text("# v1\n", encoding="utf-8")
        ppc_mod = self.root / "evaluations/j29_customer_delivery.py"
        ppc_mod.parent.mkdir(parents=True, exist_ok=True)
        ppc_mod.write_text("# ppc\n", encoding="utf-8")
        (self.root / "other.py").write_text("# ppc\n", encoding="utf-8")

        # Incomplete passing row is downgraded to failed.
        bad_path = report.start("checks", ["j29-oracle-live"])
        report.record(
            bad_path, "j29-oracle-live", status="passed", tool="Python", version="3.12",
            command=["python"], inputs={"evaluations/j29_customer_delivery.py": report.sha256(b"# ppc\n")},
            started_ns=0,
        )
        self.assertEqual(json.loads(bad_path.read_text())["results"]["j29-oracle-live"]["status"], "failed")

        # Complete passing row turns stale when the external oracle changes, disappears, or oracle_path is invalid.
        ppc_sha = report.sha256(b"# ppc\n")
        path = report.start("checks", ["j29-oracle-live"])
        orig_sha = report.sha256(b"# v1\n")
        report.record(
            path, "j29-oracle-live", status="passed", tool="Python", version="3.12",
            command=["python"],
            inputs={"evaluations/j29_customer_delivery.py": ppc_sha},
            started_ns=0,
            oracle_path=str(oracle_file),
            oracle_sha256=orig_sha,
            oracle_git_revision=None,
            input_digests={"full_source_sha256": "a" * 64, "j29_module_sha256": ppc_sha},
        )
        report.finish(path, 0)
        saved = json.loads(path.read_text())
        self.assertFalse(report.stale(saved))
        oracle_file.write_text("# v2\n", encoding="utf-8")
        self.assertTrue(report.stale(saved))
        oracle_file.unlink()
        self.assertTrue(report.stale(saved))
        bad_path_saved = json.loads(path.read_text())
        bad_path_saved["results"]["j29-oracle-live"]["oracle_path"] = None
        self.assertTrue(report.stale(bad_path_saved))

        # Non-hex digests, unpaired git state, non-bool oracle_git_dirty, or mismatched/missing j29_module_sha256 fail record() AND stay failed (not stale) on finish().
        for label, mod_inputs, extra in [
            ("non_hex_sha", {"evaluations/j29_customer_delivery.py": ppc_sha}, {"oracle_sha256": "z" * 64, "oracle_path": str(oracle_file), "input_digests": {"full_source_sha256": "a" * 64, "j29_module_sha256": ppc_sha}}),
            ("missing_mod_input", {"other.py": ppc_sha}, {"oracle_sha256": orig_sha, "oracle_path": str(oracle_file), "input_digests": {"full_source_sha256": "a" * 64, "j29_module_sha256": ppc_sha}}),
            ("mismatched_mod_sha", {"evaluations/j29_customer_delivery.py": ppc_sha}, {"oracle_sha256": orig_sha, "oracle_path": str(oracle_file), "input_digests": {"full_source_sha256": "a" * 64, "j29_module_sha256": "b" * 64}}),
            ("bad_git_dirty", {"evaluations/j29_customer_delivery.py": ppc_sha}, {"oracle_sha256": orig_sha, "oracle_path": str(oracle_file), "oracle_git_dirty": "false", "input_digests": {"full_source_sha256": "a" * 64, "j29_module_sha256": ppc_sha}}),
            ("rev_without_dirty", {"evaluations/j29_customer_delivery.py": ppc_sha}, {"oracle_sha256": orig_sha, "oracle_path": str(oracle_file), "oracle_git_revision": "c" * 40, "oracle_git_dirty": None, "input_digests": {"full_source_sha256": "a" * 64, "j29_module_sha256": ppc_sha}}),
            ("dirty_without_rev", {"evaluations/j29_customer_delivery.py": ppc_sha}, {"oracle_sha256": orig_sha, "oracle_path": str(oracle_file), "oracle_git_revision": None, "oracle_git_dirty": False, "input_digests": {"full_source_sha256": "a" * 64, "j29_module_sha256": ppc_sha}}),
        ]:
            p = report.start("checks", ["j29-oracle-live"])
            report.record(p, "j29-oracle-live", status="passed", tool="Python", version="3.12", command=["python"], inputs=mod_inputs, started_ns=0, **extra)
            report.finish(p, 0)
            row = json.loads(p.read_text())["results"]["j29-oracle-live"]
            with self.subTest(label=label):
                self.assertEqual(row["status"], "failed")
                self.assertIn("incomplete", row["reason"].lower())

        # Stale() returns True when oracle_git_revision / oracle_git_dirty drifts, is unpaired, or oracle fields are stripped.
        oracle_file.write_text("# v1\n", encoding="utf-8")
        git_saved = json.loads(path.read_text())
        git_saved["results"]["j29-oracle-live"]["oracle_git_revision"] = "c" * 40
        git_saved["results"]["j29-oracle-live"]["oracle_git_dirty"] = False
        with patch.object(report, "_oracle_git_state", return_value=("d" * 40, False)):
            self.assertTrue(report.stale(git_saved))
        with patch.object(report, "_oracle_git_state", return_value=("c" * 40, True)):
            self.assertTrue(report.stale(git_saved))
        with patch.object(report, "_oracle_git_state", return_value=("c" * 40, False)):
            self.assertFalse(report.stale(git_saved))
        unpaired_rev = json.loads(path.read_text())
        unpaired_rev["results"]["j29-oracle-live"]["oracle_git_revision"] = "c" * 40
        unpaired_rev["results"]["j29-oracle-live"]["oracle_git_dirty"] = None
        self.assertTrue(report.stale(unpaired_rev))
        unpaired_dirty = json.loads(path.read_text())
        unpaired_dirty["results"]["j29-oracle-live"]["oracle_git_revision"] = None
        unpaired_dirty["results"]["j29-oracle-live"]["oracle_git_dirty"] = False
        self.assertTrue(report.stale(unpaired_dirty))
        stripped = json.loads(path.read_text())
        stripped["results"]["j29-oracle-live"].pop("oracle_path", None)
        stripped["results"]["j29-oracle-live"].pop("oracle_sha256", None)
        self.assertTrue(report.stale(stripped))
