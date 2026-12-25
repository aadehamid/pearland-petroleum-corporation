"""Both WP-8B decision exports must stay independent of the completed scenario."""
from contextlib import ExitStack, redirect_stderr
from io import StringIO
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from evaluations import scenario_a_slice as walkthrough
from evaluations import wp8b_and_r5_qualification, wp8b_phase2_certification
from evaluations.scenario_a_dossier import (
    DECISION_NAME, PHASE2_DRAFT, SLICE_DRAFT, build_decision_dossier, select_scenario_a_decision, write_local_draft,
)
from evaluations.wp8b_and_r5_qualification import (
    DEFAULT_BUNDLE_ID, assemble_slice1_world_export_bundle, build_r5_slice1_run_evidence,
)
from evaluations.wp8b_phase2_certification import (
    PHASE2_BUNDLE_ID, assemble_phase2_world_export_bundle, upload_and_verify_wp8b_two_bucket_r2,
)
from lakehouse.delta.scenario_a_decision import scenario_a_fixture
from tests.scenario_a_archive import replay_archived_slice1


class TestDraftExports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive, files, cls.scenario_a, cls.scenario_b = replay_archived_slice1()
        cls.archive_files = files
        cls.completed = files[cls.archive["observable"]["ece_evidence_dossiers"][0]["path"]]
        cls.builders = {
            SLICE_DRAFT: assemble_slice1_world_export_bundle,
            PHASE2_DRAFT: assemble_phase2_world_export_bundle,
        }
        cls.drafts = {key: builder(scenario_a_evidence=cls.scenario_a, scenario_b_evidence=cls.scenario_b)
                      for key, builder in cls.builders.items()}

    def test_byte_identity_and_an_earlier_positive_control(self):
        for draft, builder in self.builders.items():
            manifest, files, *_ = self.drafts[draft]
            ref = manifest["observable"]["ece_evidence_dossiers"][0]
            self.assertEqual(ref["name"], DECISION_NAME)
            self.assertEqual(manifest["qualification_verdict"], "DRAFT")
            self.assertEqual(manifest["leak_audit"]["status"], "PASSED")
            before = files[ref["path"]]
            self.assertNotIn(self.completed, files.values())
            doc = select_scenario_a_decision(manifest, files, expected_bundle=draft)
            self.assertEqual(doc["reader_cutoff_utc"], "2026-06-15T08:16:00Z")
            self.assertEqual(doc["reader_as_of"]["publication_id"], "SCN-A-P1")
            self.assertEqual(doc["reader_as_of"]["payload"]["max_feed_bbl_per_day"], 30000.0)
            self.assertFalse({"planning_lp_summary", "policy_gate_summary", "relate_wasm_explorer"} & doc.keys())
            for group, key, value in (("agent_and_policy", "execution_status", "DENIED"),
                                      ("planning_lp_and_backcast", "po12b_proven", False)):
                with self.subTest(draft=draft, changed=key):
                    altered = deepcopy(self.scenario_a)
                    self.assertNotEqual(altered[group][key], value)
                    altered[group][key] = value
                    m, data, *_ = builder(scenario_a_evidence=altered, scenario_b_evidence=self.scenario_b)
                    self.assertEqual(m["observable"]["ece_evidence_dossiers"][0], ref)
                    self.assertEqual(data[ref["path"]], before)
            earlier = scenario_a_fixture(cap=29750.0)
            m, data, *_ = builder(scenario_a_evidence=self.scenario_a, scenario_b_evidence=self.scenario_b,
                                  decision_evidence=earlier)
            self.assertNotEqual(data[ref["path"]], before)
            doc = select_scenario_a_decision(m, data, expected_bundle=draft, evidence=earlier)
            self.assertEqual(doc["reader_as_of"]["payload"]["max_feed_bbl_per_day"], 29750.0)
            with self.assertRaises(ValueError):
                select_scenario_a_decision(m, data, expected_bundle=draft)

    def test_whole_drafts_survive_real_execution_and_calibration_changes(self):
        execute = walkthrough.PolicyGateService.execute_authorized_action
        calibrate = walkthrough.run_uc3_three_way_backcast

        def stale(gate, **kw):
            self.assertEqual(kw["now_utc"].isoformat(), "2026-06-15T08:40:00+00:00")
            self.assertEqual(kw["current_source_revision"], "rev-1")
            kw["current_source_revision"] = "rev-2"
            return execute(gate, **kw)

        def different_yield(**kw):
            self.assertEqual(kw["recalibrated_hcu_ulsd_yield"], 0.442)
            kw["recalibrated_hcu_ulsd_yield"] = 0.430
            return calibrate(**kw)

        with patch.object(walkthrough.PolicyGateService, "execute_authorized_action", stale):
            denied = walkthrough.run_scenario_a_walkthrough()
        with patch.object(walkthrough, "run_uc3_three_way_backcast", different_yield):
            revised = walkthrough.run_scenario_a_walkthrough()
        self.assertEqual(denied["agent_and_policy"]["execution_status"], "DENIED")
        self.assertFalse(revised["planning_lp_and_backcast"]["po12b_proven"])
        self.assertEqual(len({x["evidence_sha256"] for x in (self.scenario_a, denied, revised)}), 3)
        for name, builder in self.builders.items():
            for case, source in (("same", self.scenario_a), ("08:40", denied), ("calibration", revised)):
                with self.subTest(draft=name, change=case):
                    result = builder(scenario_a_evidence=source, scenario_b_evidence=self.scenario_b)
                    self.assertEqual(result[0], self.drafts[name][0])
                    self.assertEqual(result[1], self.drafts[name][1])
                    if name == PHASE2_DRAFT:
                        self.assertEqual(result[2], self.drafts[name][2])

    def test_offline_delta_draft_still_opens_with_the_expected_values(self):
        from deltalake import DeltaTable
        from evaluations.live_slice1_runner import build_wp5_persistent_kpi_rows

        manifest, files, *_ = self.drafts[PHASE2_DRAFT]
        kernel = self.scenario_a["world_kernel"]
        expected = build_wp5_persistent_kpi_rows(
            t125_max_feed_bbl_per_day=kernel["t125_max_feed_bbl_per_day"],
            h2cont_max_feed_bbl_per_day=kernel["h2cont_max_feed_bbl_per_day"],
            tk101h_bbl=self.scenario_b["tank_tk101h_bbl"],
        )
        with TemporaryDirectory() as tmp:
            for ref in manifest["observable"]["delta_tables"]:
                out = Path(tmp) / ref["path"].split("/slice1_gold_kpi_facts/")[1]
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(files[ref["path"]])
            table = DeltaTable(tmp)
            self.assertEqual(table.version(), 0)
            rows = table.to_pyarrow_table()
            columns = {
                "release_id", "branch_id", "kpi_name", "measure_class", "effective_at_utc", "unit",
                "calc_mode", "numerator_val", "denominator_val", "threshold_direction", "green_limit",
                "amber_limit", "provenance_class",
            }
            self.assertEqual(set(rows.column_names), columns)
            self.assertCountEqual(rows.to_pylist(), [{k: row[k] for k in columns} for row in expected])

    def test_restricted_draft_has_no_static_execution_result(self):
        manifest, files, hidden, *_ = self.drafts[PHASE2_DRAFT]
        decision = files[manifest["observable"]["ece_evidence_dossiers"][0]["path"]]
        scoring = json.loads(hidden[manifest["hidden_truth"]["evaluation_scoring_keys"][0]["path"]])
        self.assertFalse(any(k in scoring["scenario_a_expected_gates"] for k in (
            "execution_status", "replay_denied_reason", "supervisor_auth_status", "agent_forged_auth_status",
        )))
        self.assertEqual(scoring["scenario_a_decision_sha256"], sha256(decision).hexdigest())

    def test_smoke_boundary_with_isolated_ece_document_stand_ins(self):
        paths = ["docs/architecture/" + name + ".md" for name in (
            "epm-ece-ppc-operating-model", "solution-architecture", "ontology-reuse-baseline",
        )]
        adapter = {
            "upstream_short_name": "ECE", "upstream_repo_slug": "test/ece", "pinned_commit": "a" * 40,
            "maturity_status": "TEST", "consumed_artifacts": [
                {"name": path, "status": "CONSUMED_PROVISIONAL", "upstream_path": path} for path in paths
            ],
        }
        for draft, module, check in (
            (SLICE_DRAFT, wp8b_and_r5_qualification, wp8b_and_r5_qualification.run_sister_repo_readonly_smoke_checks),
            (PHASE2_DRAFT, wp8b_phase2_certification, wp8b_phase2_certification.run_pinned_sister_repo_smoke_checks),
        ):
            with self.subTest(draft=draft), ExitStack() as stack:
                root = Path(stack.enter_context(TemporaryDirectory()))
                for path in paths:
                    doc = root / "ece" / path
                    doc.parent.mkdir(parents=True, exist_ok=True)
                    doc.write_text("PPC test document", encoding="utf-8")
                stack.enter_context(patch.object(module, "load_upstream_adapter_manifests", return_value=[adapter]))
                if draft == SLICE_DRAFT:
                    stack.enter_context(patch.object(module, "_git_head_sha_readonly", return_value="a" * 40))
                else:
                    stack.enter_context(patch.object(module, "_git_show_at_commit", return_value=b"PPC test document"))

                def read(m, files, **mode):
                    return check(projects_root=root, bundle_manifest=m, observable_payloads=files,
                                 ppc_git_state=("a" * 40, False), **mode)

                manifest, files, *_ = self.drafts[draft]
                fresh_report = read(manifest, files)
                self.assertNotEqual(fresh_report.get("mode"), "OFFLINE_REPLAY")
                self.assertIsNot(fresh_report.get("archived_replay"), True)
                self.assertIn("all_sister_repo_smoke_checks_passed", fresh_report)
                fresh = fresh_report["sister_repos"]["ECE"]["smoke_check"]
                self.assertEqual(fresh["scenario_a_dossier_id"], "DOSSIER-SCN-A-T125-PLANNER-DECISION-0816")
                if draft == SLICE_DRAFT:
                    archive = json.loads((module.REPO_ROOT / "fixtures/golden/wp8b_world_export_bundle_v1_manifest.json").read_bytes())
                    payloads = self.archive_files
                    # A local reconstruction uses current adapter pins under the same ID.
                    repinned = {**archive, "upstream_adapter_pins": []}
                    with self.assertRaises(ValueError):
                        read(repinned, payloads, archived_replay=True)
                else:
                    archive = json.loads(module.PHASE2_BUNDLE_MANIFEST_PATH.read_bytes())
                    payloads = {p.replace(draft, PHASE2_BUNDLE_ID): data for p, data in files.items()
                                if DECISION_NAME not in p and "/delta/" not in p}
                    payloads[archive["observable"]["ece_evidence_dossiers"][0]["path"]] = self.completed
                with self.assertRaises(ValueError):
                    read(archive, payloads)
                with self.assertRaises(ValueError):
                    read(manifest, files, archived_replay=True)
                with self.assertRaises(ValueError):
                    read(archive, {**payloads, "unlisted": b"extra"}, archived_replay=True)
                if draft == SLICE_DRAFT:
                    # Historical verification must not mix current working copies into a prior result.
                    with patch.object(module, "load_upstream_adapter_manifests", side_effect=AssertionError):
                        replay = read(archive, payloads, archived_replay=True)
                    original = json.loads((module.REPO_ROOT / "fixtures/golden/wp8b_sister_repo_smoke_evidence.json").read_bytes())
                    self.assertEqual(replay["mode"], "OFFLINE_REPLAY")
                    self.assertEqual(replay["execution_mode"], "OFFLINE_ARCHIVED_REPLAY")
                    self.assertIs(replay["archived_replay"], True)
                    self.assertIs(replay["live_sister_repo_check"], False)
                    self.assertEqual(replay["recorded_smoke_sha256"], original["evidence_sha256"])
                    self.assertEqual(replay["scenario_a_dossier_id"], "DOSSIER-SCN-A-T125-PLANNER")
                    self.assertNotIn("bundle_qualification_verdict", replay)
                    self.assertNotIn("all_sister_repo_smoke_checks_passed", replay)
                    self.assertNotIn("sister_repos", replay)
                    # Non-bool archived_replay must fail closed.
                    with self.assertRaises(TypeError):
                        read(archive, payloads, archived_replay="false")
                    # Live CLI path must reject full and partial offline receipts before writing --smoke-out.
                    smoke_out = root / "should_not_exist.json"
                    for bad_receipt in (
                        replay,
                        {"execution_mode": "OFFLINE_ARCHIVED_REPLAY", "all_sister_repo_smoke_checks_passed": True},
                        {"live_sister_repo_check": False, "all_sister_repo_smoke_checks_passed": True},
                        {"execution_mode": "LOCAL_READONLY_SISTER_REPO_CONTRACT_SMOKE"},
                    ):
                        with self.subTest(bad_receipt=bad_receipt), \
                                patch.object(module, "assemble_slice1_world_export_bundle", return_value=(manifest, files, None, None)), \
                                patch.object(module, "select_scenario_a_decision"), \
                                patch.object(module, "run_sister_repo_readonly_smoke_checks", return_value=bad_receipt), \
                                patch("sys.argv", [module.__name__, "--projects-root", str(root), "--smoke-out", str(smoke_out)]):
                            with self.assertRaisesRegex(RuntimeError, "Offline archived replay receipt"):
                                module.main()
                        self.assertFalse(smoke_out.exists())
                    bad = dict(payloads)
                    key = archive["observable"]["ece_evidence_dossiers"][0]["path"]
                    bad[key] = b" " + self.completed[1:]
                    with self.assertRaises(ValueError):
                        read(archive, bad, archived_replay=True)
                else:
                    # Remote historical Delta files are unavailable here. Partial bundles must fail.
                    with self.assertRaises(ValueError):
                        read(archive, payloads, archived_replay=True)
                    with self.assertRaises(TypeError):
                        read(archive, payloads, archived_replay="false")
                    smoke_out = root / "should_not_exist_p2.json"
                    for bad_receipt in (
                        {"mode": "OFFLINE_REPLAY", "archived_replay": True, "live_sister_repo_check": False},
                        {"execution_mode": "OFFLINE_ARCHIVED_REPLAY", "all_sister_repo_smoke_checks_passed": True},
                        {"live_sister_repo_check": False, "all_sister_repo_smoke_checks_passed": True},
                        {"execution_mode": "LOCAL_READONLY_PINNED_COMMIT_SISTER_REPO_CONTRACT_SMOKE"},
                    ):
                        with self.subTest(bad_receipt=bad_receipt), \
                                patch.object(module, "assemble_phase2_world_export_bundle", return_value=(manifest, files, None, None, None)), \
                                patch.object(module, "select_scenario_a_decision"), \
                                patch.object(module, "run_pinned_sister_repo_smoke_checks", return_value=bad_receipt), \
                                patch("sys.argv", [module.__name__, "--projects-root", str(root), "--smoke-out", str(smoke_out)]):
                            with self.assertRaisesRegex(RuntimeError, "Offline archived replay receipt"):
                                module.main()
                        self.assertFalse(smoke_out.exists())

    def test_reused_evidence_records_an_offline_replay_command(self):
        for mod in (wp8b_and_r5_qualification, wp8b_phase2_certification):
            with self.subTest(module=mod.__name__), TemporaryDirectory() as tmp:
                output = Path(tmp) / "offline.json"
                with patch.object(mod, "run_scenario_a_walkthrough", side_effect=AssertionError), \
                        patch.object(mod, "run_scenario_b_walkthrough", side_effect=AssertionError), \
                        patch.object(mod, "load_upstream_adapter_manifests", side_effect=AssertionError):
                    self.assertEqual(mod.main(["--reuse-wp8b-artifacts", "--r5-out", str(output)]), 0)
                result = json.loads(output.read_bytes())
                self.assertIn("python3 -m " + mod.__name__ + " --reuse-wp8b-artifacts", result["command"])
                self.assertNotIn("--r2-", result["command"])
                manifest = (mod.REPO_ROOT / "fixtures/golden/wp8b_world_export_bundle_v1_manifest.json"
                            if mod is wp8b_and_r5_qualification else mod.PHASE2_BUNDLE_MANIFEST_PATH)
                original = (mod.REPO_ROOT / "fixtures/golden/r5_slice1_run_evidence.json"
                            if mod is wp8b_and_r5_qualification else mod.PHASE2_R5_EVIDENCE_PATH)
                self.assertEqual(result["recorded"]["r5_evidence_sha256"], json.loads(original.read_bytes())["evidence_sha256"])
                self.assertEqual(result["recorded"]["upstream_release_pins"], json.loads(manifest.read_bytes())["upstream_adapter_pins"])
                self.assertEqual(result["mode"], "OFFLINE_REPLAY")
                self.assertEqual(result["r5_status"], "NOT_EVALUATED")
                self.assertFalse(result["r5_gate_closed"])
                self.assertTrue(result.keys().isdisjoint({"decision", "reviewer", "decision_timestamp_utc",
                                                         "run_id", "actual_output", "status", "upstream_release_pins"}))
                digest = result.pop("evidence_sha256")
                self.assertEqual(digest, mod._canonical_sha256(result))

    def test_unchanged_archive_required_even_when_an_evidence_digest_is_recomputed(self):
        mod = wp8b_phase2_certification
        for attr in ("PHASE2_BUNDLE_MANIFEST_PATH", "PHASE2_SMOKE_EVIDENCE_PATH",
                     "PHASE2_R2_UPLOAD_EVIDENCE_PATH", "PHASE2_R5_EVIDENCE_PATH"):
            with self.subTest(source=attr), TemporaryDirectory() as tmp:
                changed = json.loads(getattr(mod, attr).read_bytes())
                if attr == "PHASE2_BUNDLE_MANIFEST_PATH":
                    changed["upstream_adapter_pins"][0]["pinned_commit"] = "a" * 40
                else:
                    changed.pop("evidence_sha256")
                    changed["substitution"] = True
                    changed["evidence_sha256"] = mod._canonical_sha256(changed)
                fake = Path(tmp) / "substitute.json"
                fake.write_text(json.dumps(changed), encoding="utf-8")
                out = Path(tmp) / "receipt.json"
                with patch.object(mod, attr, fake), self.assertRaisesRegex(ValueError, "Mismatched archived"):
                    mod.main(["--reuse-wp8b-artifacts", "--r5-out", str(out)])
                self.assertFalse(out.exists())

    def test_offline_check_cannot_supply_an_approval_a_timestamp_or_a_rescan(self):
        fields = {"--reviewer-decision": "APPROVED_PROVISIONAL_WITH_CONDITIONS",
                  "--decision-timestamp-utc": "2026-11-29T02:02:00Z", "--ruling-adr": "ADR-0068",
                  "--reviewer-record-path": "test", "--fixed-scanner-rescan-json": "{}"}
        with TemporaryDirectory() as tmp, redirect_stderr(StringIO()):
            for option, value in fields.items():
                with self.subTest(option=option):
                    path = Path(tmp) / (option + ".json")
                    with self.assertRaises(SystemExit) as error:
                        wp8b_phase2_certification.main(["--reuse-wp8b-artifacts", option, value, "--r5-out", str(path)])
                    self.assertEqual(error.exception.code, 2)
                    self.assertFalse(path.exists())

    def test_decision_only_export_never_runs_the_completed_walkthrough(self):
        for draft, module in ((SLICE_DRAFT, wp8b_and_r5_qualification),
                              (PHASE2_DRAFT, wp8b_phase2_certification)):
            manifest, files, *_ = self.drafts[draft]
            ref = manifest["observable"]["ece_evidence_dossiers"][0]
            with self.subTest(draft=draft), TemporaryDirectory() as tmp:
                out = Path(tmp) / (DECISION_NAME + ".json")
                with patch.object(module, "run_scenario_a_walkthrough", side_effect=AssertionError):
                    self.assertEqual(module.main(["--decision-out", str(out)]), 0)
                    with self.assertRaises(FileExistsError):
                        module.main(["--decision-out", str(out)])
                self.assertEqual(list(Path(tmp).iterdir()), [out])
                self.assertEqual(out.read_bytes(), files[ref["path"]])

    def test_rehashed_substitutions_paths_and_inventories(self):
        for draft, build in self.drafts.items():
            for case in ("archive", "rehash", "missing", "duplicate", "alias", "unlisted", "role", "size", "byte"):
                with self.subTest(draft=draft, case=case):
                    m = deepcopy(build[0])
                    files = dict(build[1])
                    refs = m["observable"]["ece_evidence_dossiers"]
                    ref = refs[0]
                    path = ref["path"]
                    if case == "missing":
                        refs.pop(0)
                        del files[path]
                    elif case == "duplicate":
                        refs.append(ref)
                    elif case == "alias":
                        ref["path"] = path.replace("/ece_", "/./ece_")
                        files[ref["path"]] = files.pop(path)
                    elif case == "unlisted":
                        files[path + ".extra"] = self.completed
                    elif case == "size":
                        ref["size_bytes"] += 1
                    elif case == "byte":
                        files[path] = b"!" + files[path][1:]
                    else:
                        doc = json.loads(files[path])
                        doc.update({"reader_role": "Auditor"} if case == "role" else {"outcome": "EXECUTED"})
                        files[path] = (self.completed if case == "archive" else
                                       (json.dumps(doc, sort_keys=True, indent=2) + "\n").encode())
                        ref.update(sha256=sha256(files[path]).hexdigest(), size_bytes=len(files[path]))
                    with self.assertRaises(ValueError):
                        select_scenario_a_decision(m, files, expected_bundle=draft)

    def test_missing_evidence_and_inconsistent_walkthrough_fail_closed(self):
        with self.assertRaises(ValueError):
            build_decision_dossier(self.scenario_a, None)
        for name in ("reader_0815_status", "reader_0816_status", "reader_0816_publication_id", "release_manifest_sha256"):
            changed = deepcopy(self.scenario_a)
            del changed["lakehouse_and_reader"][name]
            with self.assertRaises(ValueError):
                build_decision_dossier(changed)
        for field in ("scenario_id", "branch_id"):
            with self.assertRaises(ValueError):
                build_decision_dossier({**self.scenario_a, field: "other"})

    def test_resigned_local_evidence_cannot_qualify_any_r6_family(self):
        from evaluations import r6_qualification as r6
        from evaluations.r4_r5_owner_closure import CLOSURE_OUT_PATH, R5_PHASE2_PATH, _canonical_sha256

        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for path in (R5_PHASE2_PATH, CLOSURE_OUT_PATH):
                data = json.loads(path.read_bytes())
                del data["evidence_sha256"]
                data["mode"] = "LOCAL_REGRESSION"
                data["evidence_sha256"] = _canonical_sha256(data)
                (folder / path.name).write_text(json.dumps(data))
            for result, key in (
                (r6._evaluate_world_and_engineering(folder), "r5_scenario_a_gate"),
                (r6._evaluate_source_integration(folder), "r5_live_stack_scenarios_passed"),
                (r6._evaluate_semantic_and_graph(folder, {}), "live_neo4j_vs_relate_wasm_match"),
                (r6._evaluate_platform(folder), "adr_0069_owner_r4_r5_closure_present"),
            ):
                with self.subTest(key=key):
                    self.assertFalse(result["checks"][key])

    def test_local_regressions_cannot_issue_reviews_or_rescans(self):
        mod = wp8b_phase2_certification
        params = {"scenario_a_evidence": self.scenario_a, "scenario_b_evidence": self.scenario_b}
        archive = mod.PHASE2_BUNDLE_MANIFEST_PATH.with_name("wp8b_world_export_bundle_v1_manifest.json")
        phase2 = {
            "bundle_manifest": json.loads(mod.PHASE2_BUNDLE_MANIFEST_PATH.read_bytes()),
            "sister_repo_smoke": json.loads(mod.PHASE2_SMOKE_EVIDENCE_PATH.read_bytes()),
            "r2_upload_evidence": json.loads(mod.PHASE2_R2_UPLOAD_EVIDENCE_PATH.read_bytes()),
        }
        for builder, options in (
            (build_r5_slice1_run_evidence, {"bundle_manifest": json.loads(archive.read_bytes()), "sister_repo_smoke": None}),
            (mod.build_phase2_live_r5_run_evidence, phase2),
        ):
            with self.subTest(builder=builder.__name__), self.assertRaisesRegex(TypeError, "reviewer_decision"):
                builder(**params, **options, reviewer_decision="APPROVED_PROVISIONAL_WITH_CONDITIONS")
        for column, value in (("ruling_adr", "ADR-0068"), ("fixed_scanner_r2_rescan", {"status": "PASSED"})):
            with self.subTest(column=column), self.assertRaisesRegex(TypeError, column):
                mod.build_phase2_live_r5_run_evidence(**params, **phase2, **{column: value})

    def test_archive_prefix_rejects_substituted_bytes_before_loading_credentials(self):
        manifest = json.loads(wp8b_phase2_certification.PHASE2_BUNDLE_MANIFEST_PATH.read_bytes())
        key = manifest["observable"]["ece_evidence_dossiers"][0]["path"]
        with patch("lakehouse.delta.wp0_probes.load_env_file", side_effect=AssertionError("unexpected access")) as env:
            with self.assertRaisesRegex(ValueError, "cannot be published"):
                upload_and_verify_wp8b_two_bucket_r2(
                    r2_standard_env_path="absent", r2_hidden_env_path="absent", bundle_manifest=manifest,
                    observable_payloads={key: b"changed"}, hidden_payloads={},
                )
            env.assert_not_called()

    def test_drafts_cannot_reuse_publish_or_overwrite_historical_evidence(self):
        for builder in self.builders.values():
            for archived_id in (DEFAULT_BUNDLE_ID, PHASE2_BUNDLE_ID):
                with self.assertRaises(ValueError):
                    builder(bundle_id=archived_id)
        m, obs, hidden, *_ = self.drafts[PHASE2_DRAFT]
        with self.assertRaisesRegex(ValueError, "cannot be published"):
            upload_and_verify_wp8b_two_bucket_r2(
                r2_standard_env_path="absent", r2_hidden_env_path="absent", bundle_manifest=m,
                observable_payloads=obs, hidden_payloads=hidden,
            )
        with self.assertRaises(ValueError):
            build_r5_slice1_run_evidence(bundle_manifest=self.drafts[SLICE_DRAFT][0], sister_repo_smoke=None,
                                         scenario_a_evidence=self.scenario_a, scenario_b_evidence=self.scenario_b)
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "draft.json"
            write_local_draft(out, b"first")
            with self.assertRaises(FileExistsError):
                write_local_draft(out, b"second")
            self.assertEqual(out.read_bytes(), b"first")
            historical = Path(tmp) / "fixtures" / "golden"
            historical.mkdir(parents=True)
            alias = Path(tmp) / "alias"
            alias.symlink_to(historical, target_is_directory=True)
            with patch("evaluations.scenario_a_dossier.__file__", str(Path(tmp) / "evaluations/demo.py")):
                with self.assertRaises(ValueError):
                    write_local_draft(alias / "manifest.json", b"refuse")
            self.assertEqual(list(historical.iterdir()), [])
