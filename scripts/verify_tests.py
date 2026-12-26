"""Record the specific verification suites run by check.sh, including optional omissions."""
from __future__ import annotations

from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
import os
from pathlib import Path
import platform
import sys
import time
import unittest

from scripts import verification_report as evidence


@dataclass(frozen=True)
class Suite:
    """One invocation in check.sh and the corresponding row in the compendium."""
    claims: str
    tests: tuple[str, ...]
    packages: tuple[str, ...]
    inputs: tuple[str, ...]


SUITES = {
    "delivery": Suite("PO-03 and PO-08 · Delta recovery and reader cutoffs",
                      ("tests/test_wp3_lakehouse_semantic_evidence.py", "tests/test_delivery_recovery.py"),
                      ("deltalake", "duckdb", "pyarrow"),
                      ("lakehouse/delta/publisher.py", "lakehouse/delta/transactions.py", "lakehouse/delta/reader_as_of.py")),
    "kernel": Suite("PO-01, 02, 04–07, 09, 11 and 12a · equations, bounds, replay and benchmarks",
                    ("tests/test_world_kernel.py", "tests/test_j08_lot_release_eligibility.py",
                     "tests/test_checkpoint_recovery.py", "verification/z3/test_proof_obligations.py"),
                    ("z3-solver", "hypothesis", "numpy"),
                    ("generators/world_kernel.py", "generators/world_checkpoint.py", "generators/equations.py",
                     "generators/crude_inlet_reconciliation.py", "verification/quint/po09_trace.py")),
    "policy": Suite("PO-10 · approval and retry",
                    ("tests/test_wp3b_policy_auth_agent.py", "tests/test_authorized_effects.py"),
                    ("pyyaml",),
                    ("policy/engine.py", "lakehouse/delta/reader_as_of.py", "schemas/policy_thresholds.yaml")),
    "workspace": Suite("PO-08 and PO-10 · browser authorization",
                       ("tests/test_fastapi_workspace.py", "tests/test_scenario_a_decision.py",
                        "tests/test_b14_postgres_argon2_auth.py", "tests/test_wm_telemetry_api.py"),
                       ("fastapi", "httpx", "argon2-cffi", "psycopg"),
                       ("api/app.py", "api/workspace_service.py", "api/auth_and_context.py",
                        "policy/engine.py", "lakehouse/delta/reader_as_of.py", "schemas/policy_thresholds.yaml")),
    "inbox": Suite("PO-03 · atomic staging and J12 EDI CFG-0 adoption guard",
                   ("tests/test_wp2_integration.py", "tests/test_j12_edi_adoption.py"),
                   ("deltalake", "duckdb", "pyarrow"),
                   ("integration/outbox_inbox_service.py", "integration/edi_adoption.py")),
    "planning": Suite("PO-04 and PO-12b · reduced LP, calibration and replay limits",
                      ("tests/test_wp3a_planning_lp.py", "tests/test_backcast_comparison.py", "verification/z3/test_uc3_backcast.py"),
                      ("z3-solver", "pyomo", "highspy"), ("intelligence/optimization/planning_lp.py",)),
    "sensors": Suite("PO-13 · sensor invariants", ("tests/test_wm1b_realism_skin_and_bpcs.py",),
                     ("hypothesis",), ("generators/realism_skin.py",)),
    "alarms": Suite("PO-15 · alarm and message quality",
                    ("tests/test_wm1c_sdt_alarms_lims_ot.py", "tests/test_j19_historian_alarm_measurement_baseline.py"),
                    ("hypothesis", "asyncua"),
                    ("generators/lims_and_ops.py", "ot/alarm_manager.py", "ot/opcua_sparkplug_v2.py",
                     "ot/sdt_historian.py", "ot/j19_diff.py", "evaluations/j19_baseline_verification.py")),
    "wm1": Suite("PO-13 to PO-15 · voting logic and WM-1 validation",
                 ("verification/z3/test_sis_safety_z3.py", "tests/test_wm1d_sis_and_wm1_validation.py"),
                 ("z3-solver",), ("ot/sis_safety.py", "evaluations/wm1_validation.py")),
    "wm2": Suite("PO-16 to PO-18 · convergence, Jacobian and dReal evidence",
                 ("tests/test_wm2_fcc_dynamic_dae.py", "tests/test_po18_dreal4.py", "tests/test_e7_blind_panel_pack.py"),
                 ("casadi", "scipy", "scikit-learn"),
                 ("generators/fcc_dynamic_dae.py", "evaluations/wm2_fcc_validation.py", "verification/dreal4/verify_po18_dreal4.py")),
    "wm3": Suite("PO-19 and PO-20 · crude switching and surrogate trigger",
                 ("tests/test_wm3_formal_prep.py", "tests/test_equinor_assay_ingest.py",
                  "tests/test_wm3_plantwide_aging.py", "tests/test_j15_crude_inlet_reconciliation.py"),
                 ("thermo", "chemicals"),
                 ("generators/wm3_plantwide_aging.py", "evaluations/wm3_validation.py",
                  "generators/crude_inlet_reconciliation.py", "generators/equations.py",
                  "generators/world_kernel.py")),
    "compose": Suite("WP-7C · observability and BI profiles", ("tests/test_wp7c_compose_profiles.py",),
                     ("duckdb", "pyyaml"), ("evaluations/wp7c_observability_bi_verify.py",)),
    "enterprise": Suite("WP-7C · enterprise profiles", ("tests/test_wp7c_enterprise_profiles.py",), ("pyyaml",),
                        ("evaluations/wp7c_enterprise_apps_live_seed.py", "evaluations/wp7c_enterprise_apps_verify.py")),
    "siblings": Suite("WP-7A · sibling runtime checks", ("tests/test_wp7a_sibling_runtime_interop.py",),
                      ("paho-mqtt", "neo4j"), ("evaluations/wp7a_sibling_runtime_interop.py",)),
    "unit5a-plant": Suite("Unit 5A · plant and EDI", ("tests/test_unit5a_plant_bundle.py",), ("pydexpi",),
                          ("generators/unit5a_dexpi_builder.py", "evaluations/unit5a_edi_proof.py")),
    "unit5a-context": Suite("Unit 5A · ICE and ECE", ("tests/test_unit5a_ot_context_bundle.py",), ("pydexpi", "boto3"),
                            ("generators/unit5a_ot_context_bundle.py", "evaluations/unit5a_bundle_proof.py")),
    "unit5a-r2": Suite("Unit 5A · publication receipt and read-back", ("tests/test_unit5a_r2_publish.py",),
                       ("boto3",), ("evaluations/unit5a_r2_publish.py",)),
    "unit5a-schedule": Suite("Unit 5A · CP-SAT staffing comparison, PPC replay and Z3 bounds",
                             ("tests/test_unit5a_schedule.py",), ("ortools", "z3-solver"),
                             ("intelligence/optimization/unit5a_schedule.py", "generators/unit5a_cpm.py",
                              "generators/unit5a_access.py", "generators/unit5a_network_access.py",
                              "generators/unit5a_network.py", "generators/unit5a_v2_domain_bundle.py",
                              "generators/unit5a_review.py")),
    "audit": Suite("R6, signed audit and blind review records",
                   ("tests/test_pr75_hardening_r6_po_wm3_turing.py", "tests/test_provisional_qualification.py"), (),
                   ("evaluations/po01_po12b_audit.py", "verification/changed_proof_inputs.json", "evaluations/r6_qualification.py",
                    "evaluations/qualification_policy.py")),
    "ece": Suite("ECE archive and opt-in replay", ("tests/test_ppc018_ece_live_replay.py",), (),
                 ("evaluations/ppc018_ece_live_replay.py",)),
    "evidence": Suite("PO-08 · evidence visibility", ("tests/test_evidence_tab_formal_verification.py",),
                      ("z3-solver", "hypothesis"), ("api/evidence_service.py",)),
    "j29": Suite("J29 (#148) · split diesel delivery, settlement, recovery and R01–R05 controls",
                 ("tests/test_j29_customer_delivery.py",),
                 ("deltalake", "duckdb", "hypothesis", "pyarrow", "z3-solver"),
                 ("evaluations/j29_customer_delivery.py", "evaluations/j29_harness.py",
                  "evaluations/j26_june_ledger.py", "integration/outbox_inbox_service.py",
                  "lakehouse/delta/publisher.py", "lakehouse/delta/transactions.py",
                  "verification/crosshair/check_j29_delivery.py")),
    "v2-contracts": Suite("WM2-CAL-01, WM2-SCH-01 and WM2-VER-01 · v2 clocks, closed-key schemas, hidden "
                          "prefixes, unfinished-check results and their negative controls",
                          ("tests/test_wm2_01_contracts.py", "tests/test_wm2_01_verification_states.py",
                           "tests/test_wm2_01_mutation_controls.py"),
                          ("jsonschema", "referencing", "hypothesis", "pyyaml", "tzdata", "numpy", "crosshair-tool", "z3-solver"),
                          ("integration/v2/clocks.py", "integration/v2/contracts.py",
                           "evaluations/v2_r2_prefix_map.py", "infra/r2/r2_prefix_map.yaml",
                           "schemas/v2/common.schema.json", "schemas/v2/canonical_superset.schema.json",
                           "schemas/v2/outbox_entry.schema.json", "schemas/v2/action_proposal.schema.json",
                           "schemas/v2/action_authorization.schema.json", "schemas/v2/action_receipt.schema.json",
                           "schemas/v2/writeback_step_receipt.schema.json",
                           "schemas/v2/workforce_v2_role.schema.json",
                           "fixtures/golden/wm2_chicago_dst_transitions.json",
                           "fixtures/golden/wm2_schema_vectors.json", "scripts/wm2_mutation_controls.py",
                           "scripts/verification_report.py", "scripts/quint_checks.py",
                           "verification/quint/po09_trace.py", "tests/test_checkpoint_recovery.py",
                           "verification/crosshair/report.py", "tests/test_crosshair_report.py")),
    "v2-authority": Suite("WM2-CAL-02 and WM2-AUTH-01 · v2 business days and shifts, the ULSD spur, the authority "
                          "rules, the workforce slice and their negative controls",
                          ("tests/test_wm2_02_calendar_workforce.py", "tests/test_wm2_02_mutation_controls.py"),
                          ("jsonschema", "referencing", "hypothesis", "pyyaml", "tzdata", "numpy", "scipy",
                           "crosshair-tool", "z3-solver"),
                          ("integration/v2/world_calendar.py", "integration/v2/design_basis.py",
                           "integration/v2/authority.py", "integration/v2/workforce.py",
                           "integration/v2/workforce_projections.py", "integration/v2/clocks.py",
                           "generators/workforce_v2.py", "generators/equations.py",
                           "fixtures/golden/workforce_v2.json",
                           "fixtures/golden/refinery_a_design_basis.yaml",
                           "fixtures/golden/refinery_a_design_basis_v2_additions.yaml",
                           "fixtures/golden/wm2_chicago_shift_matrix.json",
                           "fixtures/golden/wm2_authorization_truth_table.json",
                           "schemas/v2/common.schema.json", "schemas/v2/workforce_v2_role.schema.json",
                           "schemas/v2/workforce_v2.schema.json", "schemas/v2/access_grant.schema.json",
                           "schemas/v2/release_authorization.schema.json",
                           "schemas/v2/operational_permit.schema.json",
                           "schemas/v2/r22_decision_record.schema.json",
                           "scripts/wm2_02_mutation_controls.py", "scripts/wm2_mutation_controls.py",
                           "verification/crosshair/check_wm2_authority.py",
                           "verification/crosshair/check_wm2_calendar.py",
                           "verification/crosshair/contracts.toml")),
    "v2-runtime": Suite("WM2-RUN-01 · v2 single writers and the command bus, the resource queue, the subledger and its "
                        "close gate, the finance outbox, the fidelity tiers, the Branch checkpoint and their negative controls",
                        ("tests/test_wm2_04_subledger.py", "tests/test_wm2_04_runtime.py", "tests/test_wm2_04_tier_d.py",
                         "verification/z3/test_wm2_close_gate.py", "tests/test_wm2_04_mutation_controls.py"),
                        ("jsonschema", "referencing", "hypothesis", "pyyaml", "tzdata", "numpy", "scipy", "casadi",
                         "deltalake", "duckdb", "pyarrow", "crosshair-tool", "z3-solver"),
                        ("integration/v2/runtime_records.py", "integration/v2/state_authority.py", "integration/v2/resource_queue.py",
                         "integration/v2/subledger.py", "integration/v2/finance_outbox.py",
                         "integration/v2/fidelity_tiers.py", "generators/v2/__init__.py", "generators/v2/branch_runtime.py",
                         "integration/v2/authority.py", "integration/v2/workforce.py",
                         "integration/v2/world_calendar.py", "integration/v2/clocks.py",
                         "integration/outbox_inbox_service.py", "integration/edi_adoption.py", "generators/world_kernel.py",
                         "tests/test_j13_paired_transfers.py", "generators/world_checkpoint.py", "generators/paired_transfer.py",
                         "generators/time_grid_integrator.py", "generators/fcc_dynamic_dae.py",
                         "generators/realism_skin.py", "fixtures/golden/workforce_v2.json",
                         "fixtures/golden/wm2_subledger_hand_ledger.json",
                         "schemas/v2/release_authorization.schema.json",
                         "scripts/wm2_04_mutation_controls.py", "scripts/wm2_mutation_controls.py",
                         "verification/crosshair/check_wm2_runtime.py",
                         "verification/crosshair/contracts.toml")),
    "v2-semantic": Suite("WM2-ONT-01 · v2 semantic release: the EPM adapter pins, Crosswalk Assertions, the eight "
                         "release gates in pyshacl, Oxigraph SPARQL and the recorded Relate Cypher runs, the "
                         "RDF-to-LPG loss report, the sweep of one-statement changes and their negative controls",
                         ("tests/test_wm2_03_semantic_release.py", "tests/test_wm2_03_mutation_controls.py"),
                         ("rdflib", "pyshacl", "pyoxigraph", "jsonschema", "referencing", "pyyaml", "deltalake", "pyarrow"),
                         # Every repository module the two test modules load, and every file those modules read.
                         ("integration/__init__.py", "integration/v2/__init__.py",
                          "integration/v2/semantic_release.py", "integration/v2/crosswalks.py",
                          "integration/v2/authority.py", "integration/v2/workforce.py", "integration/v2/clocks.py",
                          "integration/v2/world_calendar.py",
                          "scripts/build_semantic_release.py", "scripts/wm2_03_mutation_controls.py",
                          "scripts/wm2_mutation_controls.py", "tests/test_wm2_03_relate_live.py",
                          "semantic/ontology/v2/ppc_bridge.ttl", "semantic/shapes/v2/ppc_bridge.shacl.ttl",
                          "semantic/gates/v2/scenario.ttl", "semantic/gates/v2/expected_rows.json",
                          "semantic/gates/v2/relate_broken_gates.json", "semantic/gates/v2/sweep_record.json",
                          *(f"semantic/gates/v2/{folder}/{name}.{ending}"
                            for folder, ending in (("sparql", "rq"), ("cypher", "cypher"))
                            for name in ("access_decisions", "close_entries", "data_product_placements",
                                         "exposure_and_impact", "lot_states", "record_classes", "resolutions",
                                         "revision_states", "same_as_links", "unit_conversions", "used_revisions",
                                         "valid_instructions")),
                          "semantic/crosswalks/v2/crosswalk_assertions.yaml",
                          "semantic/adapters/v2/epm.adapter.json", "semantic/adapters/epm.adapter.json",
                          "semantic/adapters/contracts/epm/downstream-ontology-1.0.1/package-index.json",
                          "semantic/release/v2/semantic_release.json", "semantic/release/v2/loss_report.json",
                          "semantic/release/v2/relate_evidence.json",
                          "schemas/v2/common.schema.json", "schemas/v2/crosswalk_assertion.schema.json",
                          "schemas/v2/semantic_adapter_v2.schema.json", "schemas/v2/semantic_release.schema.json",
                          # integration/v2/workforce.py loads these into one registry to check the workforce slice.
                          "schemas/v2/workforce_v2.schema.json", "schemas/v2/workforce_v2_role.schema.json",
                          "schemas/v2/access_grant.schema.json", "schemas/v2/release_authorization.schema.json",
                          "schemas/v2/operational_permit.schema.json", "schemas/v2/r22_decision_record.schema.json",
                          "fixtures/golden/workforce_v2.json")),
    "v2-kimi": Suite("WM2-KIMI-01 · the Kimi author's model rule, caps, backoff, cache, hidden ledger, pilot gates and "
                     "their negative controls (offline, no model call)",
                     ("tests/test_wm2_06_kimi_author.py", "tests/test_wm2_06_kimi_gate0.py",
                      "tests/test_wm2_06_mutation_controls.py"),
                     ("numpy", "scipy", "pyyaml", "pyomo", "highspy", "crosshair-tool", "z3-solver"),
                     ("generators/v2/kimi_guards.py", "generators/v2/kimi_answers.py", "generators/v2/kimi_author.py",
                      "generators/v2/kimi_cache_sync.py", "generators/v2/kimi_gate0.py", "generators/v2/kimi_pilot.py", "generators/ppc018_kimi_author.py",
                      "generators/ppc018_world_alignment.py",
                      "generators/ppc018_corpus_catalog.py", "evaluations/v2_r2_prefix_map.py",
                      "scripts/wm2_06_mutation_controls.py", "scripts/wm2_mutation_controls.py",
                      "verification/crosshair/check_wm2_kimi.py", "verification/crosshair/contracts.toml")),
}
# "crosshair" is recorded by verification/crosshair/report.py when check.sh runs every module.
EXPECTED = [*SUITES, "crosshair", *(k for k, _ in evidence.ARCHIVES.values()), *evidence.OPTIONAL.values()]

# Repo-local target files exercised by each optional live check (in addition to its test module).
OPTIONAL_INPUTS: dict[str, tuple[str, ...]] = {
    "dreal": (
        "verification/dreal4/verify_po18_dreal4.py",
        "generators/fcc_dynamic_dae.py",
        f"fixtures/golden/{evidence.DREAL_ARCHIVE}",
    ),
    "ece-live": (
        "evaluations/ppc018_ece_live_replay.py",
        "evaluations/v2_boundary_audit.py",
        "evaluations/world_export_bundle_v1.py",
        "evaluations/world_export_bundle_v2.py",
        "evaluations/wp7a_sibling_runtime_interop.py",
        "generators/ppc018_kimi_author.py",
        "generators/ppc018_native_renderers.py",
        "generators/public_ingest.py",
        "lakehouse/delta/reader_as_of.py",
        "evaluation/hidden/refinery_a_realism_priors_v2.yaml",
        "schemas/v2/realism_priors_v2.schema.json",
        "fixtures/golden/ppc018_unstructured_corpus_evidence.json",
    ),
    "sibling-live": (
        "evaluations/wp7a_sibling_runtime_interop.py",
        "evaluations/wp7a_upstream_v1_contracts.py",
        "evaluations/wp8b_and_r5_qualification.py",
        "evaluations/world_export_bundle_v1.py",
        "evaluations/world_export_bundle_v2.py",
        "evaluations/v2_boundary_audit.py",
        "evaluations/scenario_b_slice.py",
        "evaluations/scenario_b_movement.py",
        "generators/equations.py",
        "lakehouse/delta/reader_as_of.py",
        "semantic/adapters/epm.adapter.json",
        "evaluation/hidden/refinery_a_realism_priors_v2.yaml",
        "schemas/v2/realism_priors_v2.schema.json",
        "fixtures/golden/wp7a_sibling_runtime_interop_evidence.json",
        "fixtures/golden/r6_provisional_qualification_evidence.json",
        "fixtures/golden/refinery_a_design_basis.yaml",
        "fixtures/golden/refinery_a_ot_tags.yaml",
        "fixtures/golden/cfg0_dexpi_topology.json",
        "fixtures/golden/wp7b_scenario_c_evidence.json",
        "fixtures/golden/harvey_2017_noaa_eia_vintage.json",
    ),
    "unit5a-edi-live": (
        "evaluations/unit5a_edi_proof.py",
        "evaluations/wp7a_sibling_runtime_interop.py",
        "evaluations/v2_boundary_audit.py",
        "evaluations/world_export_bundle_v1.py",
        "generators/unit5a_dexpi_builder.py",
        "generators/unit5a_plant_spec.py",
        "generators/wm3_plantwide_aging.py",
        "generators/equations.py",
        "semantic/adapters/contracts/edi/canonical-world.schema.json",
        "evaluation/hidden/refinery_a_realism_priors_v2.yaml",
        "schemas/v2/realism_priors_v2.schema.json",
        "fixtures/golden/refinery_a_design_basis.yaml",
        "fixtures/golden/refinery_a_ot_tags_v2.yaml",
        "fixtures/golden/cfg0_dexpi_topology.json",
        "fixtures/golden/unit5a_plant_edi_proof_evidence.json",
    ),
    "unit5a-context-live": (
        "evaluations/unit5a_bundle_proof.py",
        "evaluations/wp7a_sibling_runtime_interop.py",
        "evaluations/v2_boundary_audit.py",
        "evaluations/world_export_bundle_v1.py",
        "generators/unit5a_dexpi_builder.py",
        "generators/unit5a_plant_spec.py",
        "generators/unit5a_ot_context_bundle.py",
        "generators/wm3_plantwide_aging.py",
        "generators/public_ingest.py",
        "generators/equations.py",
        "semantic/adapters/contracts/ece/artifact-manifest.schema.json",
        "semantic/adapters/contracts/ece/evidence-item.schema.json",
        "evaluation/hidden/refinery_a_realism_priors_v2.yaml",
        "schemas/v2/realism_priors_v2.schema.json",
        "fixtures/golden/refinery_a_design_basis.yaml",
        "fixtures/golden/refinery_a_ot_tags_v2.yaml",
        "fixtures/golden/ppc018_observable_catalog_index.json.gz",
        "fixtures/golden/ppc018_unstructured_corpus_evidence.json",
        "fixtures/golden/unit5a_bundle_ice_ece_proof_evidence.json",
    ),
    "unit5a-r2-live": (
        "evaluations/unit5a_r2_publish.py",
        "evaluations/unit5a_bundle_proof.py",
        "evaluations/wp7a_sibling_runtime_interop.py",
        "evaluations/v2_boundary_audit.py",
        "evaluations/world_export_bundle_v1.py",
        "generators/unit5a_dexpi_builder.py",
        "generators/unit5a_plant_spec.py",
        "generators/unit5a_ot_context_bundle.py",
        "generators/wm3_plantwide_aging.py",
        "generators/public_ingest.py",
        "generators/equations.py",
        "fixtures/golden/refinery_a_design_basis.yaml",
        "fixtures/golden/refinery_a_ot_tags_v2.yaml",
        "fixtures/golden/ppc018_observable_catalog_index.json.gz",
        "fixtures/golden/ppc018_unstructured_corpus_evidence.json",
        "fixtures/golden/unit5a_bundle_ice_ece_proof_evidence.json",
        "fixtures/golden/unit5a_r2_upload_receipt.json",
    ),
    "compose-overlay": (
        "evaluations/wp7c_observability_bi_verify.py",
        "infra/docker-compose.yml",
        "infra/docker-compose.wp7c.yml",
    ),
    "compose-enterprise": (
        "evaluations/wp7c_enterprise_apps_verify.py",
        "infra/docker-compose.yml",
        "infra/docker-compose.wp7c.yml",
        "infra/docker-compose.wp7c-enterprise.yml",
    ),
    "j29-oracle-live": ("evaluations/j29_customer_delivery.py",),
}


def module_path(name: str) -> str:
    return str(Path(sys.modules[name].__file__).resolve().relative_to(evidence.ROOT))


class Results(unittest.TextTestResult):
    """Take outcomes from unittest itself, never from a line of test output."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.completed = []
        self.modules = set()

    def startTest(self, test):
        self.started = time.monotonic_ns()
        self.succeeded = False
        super().startTest(test)

    def addSuccess(self, test):
        self.completed.append(test.id())
        self.modules.add(type(test).__module__)
        self.succeeded = True
        super().addSuccess(test)

    def stopTest(self, test):
        super().stopTest(test)
        name = test.id()
        if name not in evidence.OPTIONAL and name not in evidence.ARCHIVES:
            return
        reason = next((message for case, message in self.skipped if case is test), "")
        status = "passed" if self.succeeded else "failed"
        details = {"case": name, "executable": sys.executable}
        tool, release = "Python", platform.python_version()
        paths = [module_path(type(test).__module__)]
        if name in evidence.ARCHIVES:
            key, filename = evidence.ARCHIVES[name]
            paths.append(f"fixtures/golden/{filename}")
            if status == "passed":
                status, reason = "cached", "Verified the archived evidence"
        else:
            key = evidence.OPTIONAL[name]
            if reason:
                status = "unavailable" if key == "dreal" else "skipped"
            paths.extend(OPTIONAL_INPUTS.get(key, ()))
            if key == "dreal":
                tool, release = "dReal", None
                checks = getattr(test, "live_probes", [])
                details.update(version_checks=checks, invocations=getattr(test, "live_commands", []))
                if checks:
                    release = checks[-1].get("version")
                if hasattr(test, "live_evidence"):
                    run = test.live_evidence
                    release = run["solver_version"]
                    details.update(image=run["solver_image_digest"], delta=run["precision_delta"],
                                   queries=run["checks"])
            elif key == "j29-oracle-live":
                if hasattr(test, "live_evidence"):
                    run = test.live_evidence
                    details.update(
                        oracle_path=run["oracle_path"],
                        oracle_sha256=run["oracle_sha256"],
                        oracle_git_revision=run.get("oracle_git_revision"),
                        oracle_git_dirty=run.get("oracle_git_dirty"),
                        input_digests=run["input_digests"],
                    )
        if status == "failed" and not reason:
            reason = "Test failed. See the recorded test ID and gate output."
        evidence.record(Path(os.environ["PPC_CHECK_REPORT"]), key, status=status, tool=tool, version=release,
                        command=sys.orig_argv, inputs=evidence.input_hashes(paths), started_ns=self.started,
                        reason=reason, **details)


def run(group: str) -> int:
    path = Path(os.environ["PPC_CHECK_REPORT"])
    started = time.monotonic_ns()
    suite = SUITES[group]
    tests = suite.tests
    dependencies = {}
    extra = {"claims": suite.claims, "tests": tests}
    status, reason = "failed", ""
    digests = {}
    try:
        digests = evidence.input_hashes([*suite.inputs, *tests, "scripts/check.sh", "scripts/verify_tests.py"])
        for package in suite.packages:
            dependencies[package] = version(package)
        runner = unittest.TextTestRunner(resultclass=Results)
        result = unittest.main(module=None, argv=["unittest", *tests], testRunner=runner, exit=False).result
        unexpected = [(case.id(), msg) for case, msg in result.skipped if case.id() not in evidence.OPTIONAL]
        omitted = set(tests) - {module_path(module) for module in result.modules}
        failures = [case.id() for case, _ in (*result.failures, *result.errors, *result.expectedFailures)]
        failures.extend(case.id() for case in result.unexpectedSuccesses)
        extra.update(tests_run=result.testsRun, completed=result.completed, failures=failures,
                     skips={case.id(): msg for case, msg in result.skipped})
        if not result.wasSuccessful() or not result.testsRun or failures or unexpected or omitted:
            reason = f"Failed {failures}, missing files {sorted(omitted)}, unexpected skips {unexpected}"
        elif evidence.input_hashes(digests) != digests:
            status, reason = "stale", "A suite input changed during execution"
        else:
            status = "passed"
    except (PackageNotFoundError, FileNotFoundError) as exc:
        status, reason = "unavailable", str(exc)
    evidence.record(path, group, status=status, tool="Python", version=platform.python_version(),
                    command=sys.orig_argv, executable=sys.executable, packages=dependencies,
                    inputs=digests, started_ns=started, reason=reason, **extra)
    return int(status != "passed")


if __name__ == "__main__":
    if sys.argv[1] == "start":
        print(evidence.start("checks", EXPECTED, tree=sys.argv[2]))
    elif len(sys.argv) == 2:
        sys.exit(run(sys.argv[1]))
    else:
        sys.exit("Pass one registered suite name")
