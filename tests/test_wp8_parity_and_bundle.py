#!/usr/bin/env python3
"""Tests for WP-8A DuckDB-vs-Databricks KPI parity and WP-8B Certified WorldExportBundle v1."""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import re
import unittest
import zlib
from pathlib import Path
from unittest import mock

import jsonschema

from evaluations.current_world_export import assemble_world_export_bundle_v1
from evaluations.world_export_bundle_v1 import audit_observable_for_hidden_leaks
from integration.dagster.wp8a_databricks_assets import (
    WP8A_ASSET_TAGS,
    WP8A_JOB_NAME,
    WP8A_RUN_TAGS,
    _observe_dagster_execution,
    build_wp8a_dagster_definitions,
    materialize_wp8a_databricks_parity,
)
from lakehouse.delta.databricks_parity import diff_duckdb_vs_databricks_kpis
from lakehouse.delta.databricks_sync import (
    FALLBACK_MAX_ROWS,
    INPUT_SOURCE_SCOPE,
    PERSISTENT_WP5_DELTA_SUBPATH,
    PERSISTENT_WP5_INPUT_SOURCE_SCOPE,
    PERSISTENT_WP5_TABLE_TAG,
    _build_launcher_metadata,
    _evaluate_wp8a_exit_criterion,
    _is_uc_volume_quota_error,
    _safe_ident,
    _sanitize_sync_error,
    _validate_fallback_rows,
    build_slice1_kpi_input_rows,
    compute_kpis_local_duckdb,
    run_wp8a_live_databricks_parity,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
BUNDLE_SCHEMA = REPO_ROOT / "schemas" / "world_export_bundle.schema.json"


def _ref(name: str, path: str, payload: bytes) -> dict:
    return {
        "name": name,
        "path": path,
        "sha256": hashlib.sha256(payload).hexdigest(),
        "size_bytes": len(payload),
    }


class TestWP8ParityAndWorldBundle(unittest.TestCase):
    def test_wp8a_duckdb_vs_databricks_kpi_parity_and_drift_detection(self):
        duck = [
            {"release_id": "REL-1", "branch_id": "baseline", "kpi_name": "ULSD Netback CPG", "measure_class": "KPI", "value": 214.50, "threshold_status": "GREEN"},
            {"release_id": "REL-1", "branch_id": "baseline", "kpi_name": "Margin Capture %", "measure_class": "KPI", "value": None, "threshold_status": "UNRESOLVED"},
        ]
        dbx_ok = [
            {"release_id": "REL-1", "branch_id": "baseline", "kpi_name": "ULSD Netback CPG", "measure_class": "KPI", "value": 214.50001, "threshold_status": "GREEN"},
            {"release_id": "REL-1", "branch_id": "baseline", "kpi_name": "Margin Capture %", "measure_class": "KPI", "value": None, "threshold_status": "UNRESOLVED"},
        ]
        ok = diff_duckdb_vs_databricks_kpis(duck, dbx_ok)
        self.assertEqual(ok["status"], "PARITY_PASSED")
        self.assertEqual(ok["drift_count"], 0)

        dbx_drift = [
            {"release_id": "REL-1", "branch_id": "baseline", "kpi_name": "ULSD Netback CPG", "measure_class": "KPI", "value": 220.0, "threshold_status": "GREEN"},
            {"release_id": "REL-1", "branch_id": "baseline", "kpi_name": "Margin Capture %", "measure_class": "KPI", "value": 0.0, "threshold_status": "UNRESOLVED"},
        ]
        bad = diff_duckdb_vs_databricks_kpis(duck, dbx_drift)
        self.assertEqual(bad["status"], "PARITY_FAILED")
        self.assertEqual(bad["drift_count"], 2)

        # NaN/Inf values and duplicate keys MUST fail parity rather than silently passing
        nan_row = [{"release_id": "REL-1", "branch_id": "baseline", "kpi_name": "K1", "measure_class": "KPI", "value": float("nan"), "threshold_status": "GREEN"}]
        nan_res = diff_duckdb_vs_databricks_kpis(nan_row, nan_row)
        self.assertEqual(nan_res["status"], "PARITY_FAILED")
        self.assertEqual(nan_res["drifts"][0]["kind"], "NON_FINITE_VALUE")

        dup_res = diff_duckdb_vs_databricks_kpis([duck[0], duck[0]], [duck[0]])
        self.assertEqual(dup_res["status"], "PARITY_FAILED")
        self.assertEqual(dup_res["drifts"][0]["kind"], "DUPLICATE_KEY_IN_DUCKDB")

        # Absent `value` field MUST fail parity rather than counting as matching SQL NULL
        no_val_row = [{"release_id": "REL-1", "branch_id": "baseline", "kpi_name": "K1", "measure_class": "KPI", "threshold_status": "GREEN"}]
        no_val_res = diff_duckdb_vs_databricks_kpis(no_val_row, no_val_row)
        self.assertEqual(no_val_res["status"], "PARITY_FAILED")
        self.assertEqual(no_val_res["drift_count"], 2)

        # Time-series rows differing only in effective_at_utc MUST pass parity (not fail as duplicate keys)
        ts_rows = [
            {"release_id": "REL-1", "branch_id": "baseline", "kpi_name": "Inventory Days of Cover", "measure_class": "KPI", "effective_at_utc": "2026-06-15T09:40:00Z", "unit": "days", "value": 0.0, "threshold_status": "GREEN"},
            {"release_id": "REL-1", "branch_id": "baseline", "kpi_name": "Inventory Days of Cover", "measure_class": "KPI", "effective_at_utc": "2026-06-15T13:05:00Z", "unit": "days", "value": 1.5, "threshold_status": "GREEN"},
        ]
        ts_ok = diff_duckdb_vs_databricks_kpis(ts_rows, ts_rows)
        self.assertEqual(ts_ok["status"], "PARITY_PASSED")
        self.assertEqual(ts_ok["drift_count"], 0)

        # Unit change (`days` vs `bbl`) with identical value MUST fail parity with UNIT_MISMATCH
        unit_bad_dbx = [ts_rows[0], {**ts_rows[1], "unit": "bbl"}]
        unit_bad = diff_duckdb_vs_databricks_kpis(ts_rows, unit_bad_dbx)
        self.assertEqual(unit_bad["status"], "PARITY_FAILED")
        self.assertEqual(unit_bad["drifts"][0]["kind"], "UNIT_MISMATCH")

    def test_wp8a_shared_sql_recompute_sanitizer_and_live_databricks_evidence(self):
        # Input rows must be classed SYNTHETIC (ADR-0065 Item 2 Condition 4) and use matching calc_mode
        input_rows = build_slice1_kpi_input_rows()
        self.assertEqual(len(input_rows), 8)
        self.assertTrue(all(r["provenance_class"] == "SYNTHETIC" for r in input_rows))
        doc_row = next(r for r in input_rows if r["kpi_name"] == "Inventory Days of Cover")
        self.assertEqual(doc_row["calc_mode"], "DIRECT")
        self.assertIsNone(doc_row["numerator_val"])

        # Shared ANSI SQL recomputation runs deterministically in local DuckDB across all 3 measure classes + NULL
        local_rows = compute_kpis_local_duckdb()
        self.assertEqual(len(local_rows), 8)
        self.assertEqual(
            {r["measure_class"] for r in local_rows},
            {"KPI", "MARKET_INDICATOR", "OPERATIONAL_METRIC"},
        )
        self.assertEqual(
            {r["threshold_status"] for r in local_rows},
            {"AMBER", "GREEN", "RED", "UNRESOLVED"},
        )
        self.assertEqual(diff_duckdb_vs_databricks_kpis(local_rows, local_rows)["status"], "PARITY_PASSED")

        # Identifier, fallback error-code gate, 1,000-row cap, and error-sanitizer guards (ADR-0065)
        self.assertEqual(_safe_ident("ppc_wp8a_parity"), "ppc_wp8a_parity")
        with self.assertRaises(ValueError):
            _safe_ident("bad; DROP SCHEMA workspace")

        self.assertTrue(_is_uc_volume_quota_error(RuntimeError("QUOTA_EXCEEDED: max volumes")))
        self.assertTrue(_is_uc_volume_quota_error(RuntimeError("UC_RESOURCE_QUOTA_EXCEEDED")))
        self.assertFalse(_is_uc_volume_quota_error(RuntimeError("PERMISSION_DENIED")))

        self.assertEqual(FALLBACK_MAX_ROWS, 1000)
        _validate_fallback_rows([{"x": 1}] * FALLBACK_MAX_ROWS)
        with self.assertRaises(RuntimeError):
            _validate_fallback_rows([])
        with self.assertRaises(RuntimeError):
            _validate_fallback_rows([{"x": 1}] * (FALLBACK_MAX_ROWS + 1))

        raw_err = (
            "Failed https://0123456789abcdef0123456789abcdef.r2.cloudflarestorage.com/b/k "
            "and https://dbc-0123abcd-ef45.cloud.databricks.com/api/2.0/fs/files/Volumes/x "
            "bare_acct=fedcba9876543210fedcba9876543210 "
            "bare_secret=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef "
            "for user@example.com with dapi1234567890abcdef and Authorization: Bearer eyJabc1234567890.eyJdef1234567890.sig1234567890"
        )
        redacted = _sanitize_sync_error(raw_err)
        self.assertNotIn("0123456789abcdef", redacted)
        self.assertNotIn("fedcba9876543210", redacted)
        self.assertNotIn("r2.cloudflarestorage.com", redacted)
        self.assertNotIn("cloud.databricks.com", redacted)
        self.assertNotIn("user@example.com", redacted)
        self.assertNotIn("dapi1234567890abcdef", redacted)
        self.assertNotIn("eyJabc1234567890", redacted)

        # Dagster asset/job tags match infra/dagster/dagster.yaml run-tag concurrency limit
        self.assertEqual(WP8A_JOB_NAME, "wp8a_databricks_kpi_parity_job")
        self.assertEqual(WP8A_RUN_TAGS, {"ppc/delta_table": PERSISTENT_WP5_TABLE_TAG})
        self.assertEqual(WP8A_ASSET_TAGS["ppc/work_package"], "WP-8A")
        self.assertEqual(WP8A_ASSET_TAGS["ppc/delta_table"], PERSISTENT_WP5_TABLE_TAG)

        # Observed launcher provenance: plain Python call defaults to cli and NEVER claims Dagster enforcement;
        # coordinator enforcement requires BOTH verified run tags AND observed coordinator queueing.
        captured_calls: list[dict] = []

        def _fake_exec(**kwargs):
            captured_calls.append(kwargs)
            return {
                "launcher": _build_launcher_metadata(
                    launched_by=kwargs["launched_by"],
                    dagster_run_id=kwargs["dagster_run_id"],
                    dagster_observed_run_tags=kwargs["dagster_observed_run_tags"],
                    dagster_execution_mode=kwargs["dagster_execution_mode"],
                    dagster_coordinator_enforced=kwargs["dagster_coordinator_enforced"],
                )
            }

        with mock.patch("lakehouse.delta.databricks_sync._execute_wp8a_live_parity", side_effect=_fake_exec):
            plain_out = materialize_wp8a_databricks_parity(r2_standard_env_path="/tmp/fake.env")
            untagged_dagster_out = materialize_wp8a_databricks_parity(
                r2_standard_env_path="/tmp/fake.env",
                launched_by="dagster",
                dagster_run_id="run-untagged-1",
                dagster_observed_run_tags={},
                dagster_execution_mode="in_process_ephemeral_instance",
                dagster_coordinator_enforced=False,
            )
            wrong_tag_dagster_out = materialize_wp8a_databricks_parity(
                r2_standard_env_path="/tmp/fake.env",
                launched_by="dagster",
                dagster_run_id="run-wrongtag-2",
                dagster_observed_run_tags={"ppc/delta_table": "other_table"},
                dagster_execution_mode="queued_run_coordinator_enqueued",
                dagster_coordinator_enforced=True,
            )
            in_proc_dagster_out = materialize_wp8a_databricks_parity(
                r2_standard_env_path="/tmp/fake.env",
                launched_by="dagster",
                dagster_run_id="run-inproc-3",
                dagster_observed_run_tags=WP8A_RUN_TAGS,
                dagster_execution_mode="in_process_ephemeral_instance",
                dagster_coordinator_enforced=False,
            )
            queued_dagster_out = materialize_wp8a_databricks_parity(
                r2_standard_env_path="/tmp/fake.env",
                launched_by="dagster",
                dagster_run_id="run-queued-4",
                dagster_observed_run_tags=WP8A_RUN_TAGS,
                dagster_execution_mode="queued_run_coordinator_enqueued",
                dagster_coordinator_enforced=True,
            )
        self.assertEqual(plain_out["launcher"]["launched_by"], "cli")
        self.assertIsNone(plain_out["launcher"]["dagster_run_id"])
        self.assertIsNone(plain_out["launcher"]["dagster_execution_mode"])
        self.assertEqual(plain_out["launcher"]["dagster_observed_run_tags"], {})
        self.assertFalse(plain_out["launcher"]["dagster_run_tags_verified"])
        self.assertFalse(plain_out["launcher"]["dagster_coordinator_enforced"])
        self.assertFalse(plain_out["launcher"]["dagster_concurrency_enforced_in_this_run"])

        self.assertEqual(untagged_dagster_out["launcher"]["launched_by"], "dagster")
        self.assertEqual(untagged_dagster_out["launcher"]["dagster_run_id"], "run-untagged-1")
        self.assertFalse(untagged_dagster_out["launcher"]["dagster_run_tags_verified"])
        self.assertFalse(untagged_dagster_out["launcher"]["dagster_coordinator_enforced"])

        self.assertFalse(wrong_tag_dagster_out["launcher"]["dagster_run_tags_verified"])
        self.assertFalse(wrong_tag_dagster_out["launcher"]["dagster_coordinator_enforced"])

        self.assertEqual(in_proc_dagster_out["launcher"]["launched_by"], "dagster")
        self.assertEqual(in_proc_dagster_out["launcher"]["dagster_run_id"], "run-inproc-3")
        self.assertEqual(in_proc_dagster_out["launcher"]["dagster_observed_run_tags"], WP8A_RUN_TAGS)
        self.assertEqual(in_proc_dagster_out["launcher"]["dagster_execution_mode"], "in_process_ephemeral_instance")
        self.assertTrue(in_proc_dagster_out["launcher"]["dagster_run_tags_verified"])
        self.assertFalse(in_proc_dagster_out["launcher"]["dagster_coordinator_enforced"])
        self.assertFalse(in_proc_dagster_out["launcher"]["dagster_concurrency_enforced_in_this_run"])

        self.assertTrue(queued_dagster_out["launcher"]["dagster_run_tags_verified"])
        self.assertTrue(queued_dagster_out["launcher"]["dagster_coordinator_enforced"])
        self.assertTrue(queued_dagster_out["launcher"]["dagster_concurrency_enforced_in_this_run"])

        # WP-8A exit gate helper MUST fail closed on every single unmet condition
        valid_launcher = in_proc_dagster_out["launcher"]
        self.assertTrue(
            _evaluate_wp8a_exit_criterion(
                status_ok=True,
                is_persistent_wp5=True,
                pinned_delta_version=3,
                launcher_meta=valid_launcher,
                primary_uc_volume_used=True,
            )
        )
        for neg_name, kwargs in (
            ("cli_launch", dict(status_ok=True, is_persistent_wp5=True, pinned_delta_version=3, launcher_meta=plain_out["launcher"], primary_uc_volume_used=True)),
            ("fallback_ingest", dict(status_ok=True, is_persistent_wp5=True, pinned_delta_version=3, launcher_meta=valid_launcher, primary_uc_volume_used=False)),
            ("wrong_tag", dict(status_ok=True, is_persistent_wp5=True, pinned_delta_version=3, launcher_meta=wrong_tag_dagster_out["launcher"], primary_uc_volume_used=True)),
            ("fixture_scope", dict(status_ok=True, is_persistent_wp5=False, pinned_delta_version=0, launcher_meta=valid_launcher, primary_uc_volume_used=True)),
            ("parity_or_cleanup_failed", dict(status_ok=False, is_persistent_wp5=True, pinned_delta_version=3, launcher_meta=valid_launcher, primary_uc_volume_used=True)),
            ("missing_version", dict(status_ok=True, is_persistent_wp5=True, pinned_delta_version=None, launcher_meta=valid_launcher, primary_uc_volume_used=True)),
        ):
            self.assertFalse(_evaluate_wp8a_exit_criterion(**kwargs), neg_name)

        # Dagster entrypoint MUST sanitize escaping runtime errors and detach raw __context__
        with mock.patch(
            "lakehouse.delta.databricks_sync._execute_wp8a_live_parity",
            side_effect=RuntimeError(raw_err),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                materialize_wp8a_databricks_parity(r2_standard_env_path="/tmp/fake.env")
        self.assertIsNone(ctx.exception.__context__)
        dagster_err = str(ctx.exception)
        self.assertNotIn("0123456789abcdef", dagster_err)
        self.assertNotIn("fedcba9876543210", dagster_err)
        self.assertNotIn("r2.cloudflarestorage.com", dagster_err)
        self.assertNotIn("cloud.databricks.com", dagster_err)
        self.assertNotIn("user@example.com", dagster_err)
        self.assertNotIn("dapi1234567890abcdef", dagster_err)
        self.assertNotIn("eyJabc1234567890", dagster_err)

        # Persistent mode validation rejects unsafe subpaths, non-delta prefixes, missing or negative versions
        for bad_sub in ("../escape/table", "exports/not_delta/tbl"):
            with self.assertRaises(ValueError) as bad_subpath:
                run_wp8a_live_databricks_parity(
                    r2_standard_env_path="/tmp/fake.env",
                    persistent_r2_delta_subpath=bad_sub,
                    pinned_delta_version=3,
                )
            self.assertIn("Unsafe persistent R2 Delta subpath", str(bad_subpath.exception))
        for bad_ver in (None, -1):
            with self.assertRaises(ValueError) as missing_ver:
                run_wp8a_live_databricks_parity(
                    r2_standard_env_path="/tmp/fake.env",
                    persistent_r2_delta_subpath=PERSISTENT_WP5_DELTA_SUBPATH,
                    pinned_delta_version=bad_ver,
                )
            self.assertIn("non-negative pinned_delta_version", str(missing_ver.exception))

        # Verify historical synthetic fixture evidence remains preserved unchanged (pinned by PPC-REVIEW-006)
        hist_path = REPO_ROOT / "fixtures" / "golden" / "wp8a_live_databricks_parity_evidence.json"
        hist_raw = hist_path.read_text(encoding="utf-8")
        for forbidden in ("SECRET_ACCESS_KEY", "dapi", "r2.cloudflarestorage.com", "cloud.databricks.com", "Authorization", "Bearer"):
            self.assertNotIn(forbidden, hist_raw)
        self.assertIsNone(re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", hist_raw))
        hist_ev = json.loads(hist_raw)
        hist_sha = hist_ev.pop("evidence_sha256")
        self.assertEqual(
            hist_sha,
            hashlib.sha256(json.dumps(hist_ev, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest(),
        )
        self.assertEqual(hist_ev["status"], "PARITY_PASSED")
        self.assertEqual(hist_ev["input_source_scope"], INPUT_SOURCE_SCOPE)
        self.assertFalse(hist_ev["wp8a_exit_criterion_met"])
        self.assertEqual(
            diff_duckdb_vs_databricks_kpis(local_rows, hist_ev["recomputed_rows"])["status"],
            "PARITY_PASSED",
        )

        # Verify closing live Databricks Free Edition WP-8A evidence integrity and zero secrets
        ev_path = REPO_ROOT / "fixtures" / "golden" / "wp8a_persistent_wp5_dagster_parity_evidence.json"
        raw_text = ev_path.read_text(encoding="utf-8")
        for forbidden in ("SECRET_ACCESS_KEY", "dapi", "r2.cloudflarestorage.com", "cloud.databricks.com", "Authorization", "Bearer"):
            self.assertNotIn(forbidden, raw_text)
        self.assertIsNone(re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", raw_text))
        ev = json.loads(raw_text)
        recorded_sha = ev.pop("evidence_sha256")
        computed_sha = hashlib.sha256(
            json.dumps(ev, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        self.assertEqual(recorded_sha, computed_sha)
        self.assertEqual(ev["status"], "PARITY_PASSED")
        self.assertEqual(ev["input_source_scope"], PERSISTENT_WP5_INPUT_SOURCE_SCOPE)
        self.assertEqual(ev["input_provenance_class"], "MIXED_DERIVED_AND_SYNTHETIC")
        self.assertEqual(ev["input_provenance_classes"], ["DERIVED", "SYNTHETIC"])
        self.assertEqual(ev["provenance_class"], "DERIVED")
        self.assertTrue(ev["wp8a_exit_criterion_met"])
        self.assertEqual(ev["launcher"]["launched_by"], "dagster")
        self.assertEqual(ev["launcher"]["dagster_job_name"], WP8A_JOB_NAME)
        self.assertEqual(ev["launcher"]["dagster_declared_run_tags"], WP8A_RUN_TAGS)
        self.assertTrue(bool(ev["launcher"]["dagster_run_id"]))
        self.assertEqual(ev["launcher"]["dagster_observed_run_tags"], WP8A_RUN_TAGS)
        self.assertEqual(ev["launcher"]["dagster_execution_mode"], "in_process_ephemeral_instance")
        self.assertTrue(ev["launcher"]["dagster_run_tags_verified"])
        self.assertFalse(ev["launcher"]["dagster_coordinator_enforced"])
        self.assertIn("dagster_version", ev["runtime_versions"])
        self.assertRegex(ev["git_commit"], r"^[0-9a-f]{40}$")
        self.assertFalse(ev["git_tracked_dirty"])
        self.assertEqual(ev["parity"]["status"], "PARITY_PASSED")
        self.assertEqual(ev["parity"]["drift_count"], 0)
        self.assertTrue(ev["null_row_verified"])
        self.assertEqual(ev["sync_pipeline"]["databricks_schema"], "ppc_wp8a_parity")
        self.assertTrue(ev["sync_pipeline"]["primary_uc_volume_used"])
        self.assertEqual(ev["sync_pipeline"]["r2_persistent_subpath"], PERSISTENT_WP5_DELTA_SUBPATH)
        self.assertEqual(ev["sync_pipeline"]["r2_pinned_delta_version"], 3)
        self.assertIsNone(ev["sync_pipeline"]["r2_probe_prefix"])
        self.assertEqual(ev["sync_pipeline"]["r2_cleanup_deleted_objects"], 0)
        self.assertEqual(ev["sync_pipeline"]["exported_parquet_row_count"], 10)
        self.assertEqual(ev["sync_pipeline"]["databricks_loaded_row_count"], 10)
        self.assertEqual(ev["sync_pipeline"]["databricks_table_format"].lower(), "delta")
        self.assertEqual(ev["sync_pipeline"]["fallback_row_cap"], FALLBACK_MAX_ROWS)
        self.assertTrue(ev["sync_pipeline"]["databricks_cleanup_completed"])
        self.assertEqual(ev["sync_pipeline"]["databricks_cleanup_error_count"], 0)

        # Databricks recomputed rows MUST match the committed persistent WP-5 R2 Delta KPI digest bit-for-bit
        live_r5 = json.loads(
            (REPO_ROOT / "fixtures" / "golden" / "live_slice1_r5_execution_evidence.json").read_text(encoding="utf-8")
        )
        expected_kpi_sha = live_r5["persistent_wp5_r2_delta"]["recomputed_kpis_sha256"]
        recomputed_sha = hashlib.sha256(
            json.dumps(ev["recomputed_rows"], sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        self.assertEqual(ev["recomputed_kpis_sha256"], recomputed_sha)
        self.assertEqual(ev["recomputed_kpis_sha256"], expected_kpi_sha)

    def test_wp8a_dagster_definitions_execute_in_process_and_observe_instance_mode(self):
        captured: list[dict] = []

        def _fake_exec(**kwargs):
            captured.append(kwargs)
            return {
                "launcher": _build_launcher_metadata(
                    launched_by=kwargs["launched_by"],
                    dagster_run_id=kwargs["dagster_run_id"],
                    dagster_observed_run_tags=kwargs["dagster_observed_run_tags"],
                    dagster_execution_mode=kwargs["dagster_execution_mode"],
                    dagster_coordinator_enforced=kwargs["dagster_coordinator_enforced"],
                ),
                "persistent_r2_delta_subpath": kwargs["persistent_r2_delta_subpath"],
                "pinned_delta_version": kwargs["pinned_delta_version"],
                "require_primary_uc_volume": kwargs["require_primary_uc_volume"],
            }

        # Even if a bogus env var is present, observed ephemeral instance MUST report coordinator_enforced=False
        env_patch = {
            "PPC_R2_STANDARD_ENV": "/tmp/fake-standard.env",
            "PPC_WP8A_PERSISTENT_DELTA_SUBPATH": PERSISTENT_WP5_DELTA_SUBPATH,
            "PPC_WP8A_PINNED_DELTA_VERSION": "3",
            "PPC_WP8A_REQUIRE_PRIMARY_UC_VOLUME": "1",
            "PPC_WP8A_DAGSTER_EXECUTION_MODE": "queued_run_coordinator",
        }
        with mock.patch.dict(os.environ, env_patch, clear=False):
            with mock.patch("lakehouse.delta.databricks_sync._execute_wp8a_live_parity", side_effect=_fake_exec):
                defs = build_wp8a_dagster_definitions()
                job = defs.resolve_job_def(WP8A_JOB_NAME)
                res = job.execute_in_process()
        self.assertTrue(res.success)
        out = res.output_for_node("wp8a_databricks_kpi_parity_sync")
        self.assertEqual(len(captured), 1)
        self.assertEqual(out["launcher"]["launched_by"], "dagster")
        self.assertTrue(bool(out["launcher"]["dagster_run_id"]))
        self.assertEqual(out["launcher"]["dagster_observed_run_tags"], WP8A_RUN_TAGS)
        self.assertEqual(out["launcher"]["dagster_execution_mode"], "in_process_ephemeral_instance")
        self.assertTrue(out["launcher"]["dagster_run_tags_verified"])
        self.assertFalse(out["launcher"]["dagster_coordinator_enforced"])
        self.assertEqual(out["persistent_r2_delta_subpath"], PERSISTENT_WP5_DELTA_SUBPATH)
        self.assertEqual(out["pinned_delta_version"], 3)
        self.assertTrue(out["require_primary_uc_volume"])

        # Direct unit tests for _observe_dagster_execution across ephemeral vs QueuedRunCoordinator instances
        class QueuedRunCoordinator:
            pass

        class _FakeConn:
            def __init__(self, records):
                self.records = records

        ephem_ctx = mock.Mock(instance=mock.Mock(is_ephemeral=True), run=mock.Mock(run_id="r1"))
        self.assertEqual(_observe_dagster_execution(ephem_ctx), ("in_process_ephemeral_instance", False))

        direct_inst = mock.Mock(is_ephemeral=False, run_coordinator=QueuedRunCoordinator())
        direct_inst.get_records_for_run.return_value = _FakeConn([])
        self.assertEqual(
            _observe_dagster_execution(mock.Mock(instance=direct_inst, run=mock.Mock(run_id="r2"))),
            ("persistent_instance_direct_execute", False),
        )

        queued_inst = mock.Mock(is_ephemeral=False, run_coordinator=QueuedRunCoordinator())
        queued_inst.get_records_for_run.return_value = _FakeConn(["enqueued-record"])
        self.assertEqual(
            _observe_dagster_execution(mock.Mock(instance=queued_inst, run=mock.Mock(run_id="r3"))),
            ("queued_run_coordinator_enqueued", True),
        )

    def test_archived_v1_assembler_matches_the_frozen_revision(self):
        # ADR-0077 and ADR-0079 preserve the historical assembler byte for byte.
        source = REPO_ROOT / "evaluations" / "world_export_bundle_v1.py"
        self.assertEqual(
            hashlib.sha256(source.read_bytes()).hexdigest(),
            "c77c0a72ee27229e42c33067fc91e8c8b0f8d618d0971d60095492e46aca53f0",
        )

    def test_wp8b_certified_world_export_bundle_schema_and_leak_audit(self):
        pins = [
            {"upstream_repo": "aadehamid/enterprise-performance-model", "pinned_commit": "511a9e8", "adapter_version": "0.1.0", "maturity_status": "PROVISIONAL_COMMIT_PIN"},
            {"upstream_repo": "aadehamid/industrial-context-engineering", "pinned_commit": "1467e92", "adapter_version": "0.1.0", "maturity_status": "PROVISIONAL_COMMIT_PIN"},
            {"upstream_repo": "aadehamid/engineering-drawing-intelligence", "pinned_commit": "12a4a6a", "adapter_version": "0.1.0", "maturity_status": "PROVISIONAL_COMMIT_PIN"},
            {"upstream_repo": "aadehamid/enterprise-context-engine", "pinned_commit": "750b398", "adapter_version": "0.1.0", "maturity_status": "PROVISIONAL_COMMIT_PIN"},
        ]
        clean_bytes = b'{"provenance_class":"SYNTHETIC","status":"OK"}'
        obs_artifacts = {
            "delta_tables": [_ref("kpi_store", "exports/world_bundle/observable/B1/kpi.parquet", clean_bytes)],
            "ice_ot_l0": [_ref("ot_tags", "exports/world_bundle/observable/B1/ot_tags.yaml", clean_bytes)],
            "edi_topology": [_ref("cfg0", "exports/world_bundle/observable/B1/cfg0.json", clean_bytes)],
            "epm_kpi_fixtures": [_ref("epm_kpis", "exports/world_bundle/observable/B1/kpis.json", clean_bytes)],
            "ece_evidence_dossiers": [_ref("dossiers", "exports/world_bundle/observable/B1/dossiers.json", clean_bytes)],
        }
        hid_artifacts = {
            "canonical_world_snapshots": [_ref("world_snap", "evaluation/hidden/world_bundle/B1/snap.json", clean_bytes)],
            "evaluation_scoring_keys": [_ref("score_key", "evaluation/hidden/world_bundle/B1/keys.json", clean_bytes)],
        }

        full_clean_payloads = {
            "kpi_store": clean_bytes,
            "ot_tags": clean_bytes,
            "cfg0": clean_bytes,
            "epm_kpis": clean_bytes,
            "dossiers": clean_bytes,
        }

        clean_bundle = dict(
            bundle_id="PPC-BUNDLE-V1-20261128",
            world_version="world-v1.0.0",
            branch_id="baseline",
            root_seed=42,
            observable_artifacts=obs_artifacts,
            hidden_artifacts=hid_artifacts,
            observable_payloads_for_audit=full_clean_payloads,
            schema_path=BUNDLE_SCHEMA,
            created_at_utc="2026-11-28T01:00:00Z",
        )
        bundle = assemble_world_export_bundle_v1(adapter_pins=pins, **clean_bundle)
        self.assertEqual(bundle["qualification_verdict"], "QUALIFIED_PROVISIONAL")
        self.assertEqual(bundle["leak_audit"]["status"], "PASSED")
        self.assertEqual(bundle["leak_audit"]["hidden_fields_found_in_observable"], 0)
        self.assertEqual(bundle["seed_policy"]["prng_version"], "numpy==2.2.6")

        # A bundle can pass its leak audit without gaining authority to promote a release.
        labels = [{**p, "maturity_status": "APPROVED_UPSTREAM_RELEASE"} for p in pins]
        relabelled = assemble_world_export_bundle_v1(adapter_pins=labels, **clean_bundle)
        self.assertEqual(relabelled["qualification_verdict"], "QUALIFIED_PROVISIONAL")
        self.assertEqual(relabelled["observable"], bundle["observable"])
        self.assertEqual(relabelled["leak_audit"], bundle["leak_audit"])
        for change in ({"preview": {"approved": True}}, {"pinned_commit": ""}, {"adapter_version": "preview"}):
            invalid = [{**labels[0], **change}, *labels[1:]]
            with self.assertRaises(jsonschema.ValidationError):
                assemble_world_export_bundle_v1(adapter_pins=invalid, **clean_bundle)
        for zero in ("0" * 7, "0" * 40):
            empty_pin = [{**labels[0], "pinned_commit": zero}, *labels[1:]]
            draft = assemble_world_export_bundle_v1(adapter_pins=empty_pin, **clean_bundle)
            self.assertEqual(draft["leak_audit"]["status"], "PASSED")
            self.assertEqual(draft["qualification_verdict"], "DRAFT")
        for repo in (" ", labels[1]["upstream_repo"], labels[1]["upstream_repo"].upper()):
            renamed = [{**labels[0], "upstream_repo": repo}, *labels[1:]]
            draft = assemble_world_export_bundle_v1(adapter_pins=renamed, **clean_bundle)
            self.assertEqual(draft["leak_audit"]["status"], "PASSED")
            self.assertEqual(draft["qualification_verdict"], "DRAFT")

        # Missing observable artifact bodies MUST fail audit and drop verdict to DRAFT
        missing_bodies = assemble_world_export_bundle_v1(
            bundle_id="PPC-BUNDLE-V1-MISSING-BODIES",
            world_version="world-v1.0.0",
            branch_id="baseline",
            root_seed=42,
            adapter_pins=pins,
            observable_artifacts=obs_artifacts,
            hidden_artifacts=hid_artifacts,
            observable_payloads_for_audit={"dossiers": clean_bytes},
            schema_path=BUNDLE_SCHEMA,
        )
        self.assertEqual(missing_bodies["leak_audit"]["status"], "FAILED")
        self.assertEqual(missing_bodies["qualification_verdict"], "DRAFT")
        self.assertEqual(missing_bodies["leak_audit"]["hidden_fields_found_in_observable"], 4)

        # Mismatched sha256/size_bytes on a supplied observable artifact MUST fail audit and drop verdict to DRAFT
        tampered_body = assemble_world_export_bundle_v1(
            bundle_id="PPC-BUNDLE-V1-TAMPERED-BODY",
            world_version="world-v1.0.0",
            branch_id="baseline",
            root_seed=42,
            adapter_pins=pins,
            observable_artifacts=obs_artifacts,
            hidden_artifacts=hid_artifacts,
            observable_payloads_for_audit={**full_clean_payloads, "dossiers": b'{"provenance_class":"SYNTHETIC"}'},
            schema_path=BUNDLE_SCHEMA,
        )
        self.assertEqual(tampered_body["leak_audit"]["status"], "FAILED")
        self.assertEqual(tampered_body["qualification_verdict"], "DRAFT")

        # Leaking hidden truth marker into observable/ MUST fail audit and drop verdict to DRAFT
        leaked_bytes = b'{"ref":"evaluation/hidden/scoring_keys"}'
        leaked_obs = {
            **obs_artifacts,
            "ece_evidence_dossiers": [_ref("dossiers", "exports/world_bundle/observable/B1/dossiers.json", leaked_bytes)],
        }
        leaked = assemble_world_export_bundle_v1(
            bundle_id="PPC-BUNDLE-V1-LEAK",
            world_version="world-v1.0.0",
            branch_id="baseline",
            root_seed=42,
            adapter_pins=pins,
            observable_artifacts=leaked_obs,
            hidden_artifacts=hid_artifacts,
            observable_payloads_for_audit={**full_clean_payloads, "dossiers": leaked_bytes},
            schema_path=BUNDLE_SCHEMA,
        )
        self.assertEqual(leaked["leak_audit"]["status"], "FAILED")
        self.assertEqual(leaked["leak_audit"]["hidden_fields_found_in_observable"], 1)
        self.assertEqual(leaked["qualification_verdict"], "DRAFT")

        # Leaked hidden path inside observable manifest metadata itself MUST ALSO fail audit,
        # even if caller tries to shadow `__observable_manifest__`!
        bad_obs = {
            **obs_artifacts,
            "delta_tables": [_ref("bad_ref", "evaluation/hidden/leak.parquet", clean_bytes)],
        }
        leaked_meta = assemble_world_export_bundle_v1(
            bundle_id="PPC-BUNDLE-V1-META-LEAK",
            world_version="world-v1.0.0",
            branch_id="baseline",
            root_seed=42,
            adapter_pins=pins,
            observable_artifacts=bad_obs,
            hidden_artifacts=hid_artifacts,
            observable_payloads_for_audit={"__observable_manifest__": b"clean", "dossiers.json": clean_bytes},
            schema_path=BUNDLE_SCHEMA,
        )
        self.assertEqual(leaked_meta["leak_audit"]["status"], "FAILED")
        self.assertEqual(leaked_meta["qualification_verdict"], "DRAFT")

        # Real schema hidden-truth field names, UTF-16/UTF-32 (incl. odd-offset), gzip, base64, hex,
        # and invalid-byte-split markers MUST ALL fail audit!
        for case_name, bad_payload in (
            ("schema_field", b'{"canonical_world_snapshots":[{"name":"s0"}],"evaluation_scoring_keys":[]}'),
            ("utf16_leak", "evaluation/hidden/keys.json".encode("utf-16-le")),
            ("utf16_odd_offset", b"\x9c" + "evaluation/hidden/keys.json".encode("utf-16-le")),
            ("utf32_leak", "evaluation/hidden/keys.json".encode("utf-32-le")),
            ("gzip_leak", gzip.compress(b"ref: evaluation/hidden/scoring_keys.json")),
            ("gzip_trailing_pad", gzip.compress(b"evaluation/hidden/keys.json") + b"\x00pad"),
            ("gzip_multimember_pad", gzip.compress(b"no marker here") + gzip.compress(b"evaluation/hidden/keys.json") + b"\x00pad"),
            (
                "gzip_17_members_pad",
                b"".join(gzip.compress(f"pad{i}".encode()) for i in range(16))
                + gzip.compress(b"evaluation/hidden/keys.json")
                + b"\x00pad",
            ),
            (
                "leak_behind_40_sha256_hashes",
                (
                    '{"records":['
                    + ",".join(
                        f'{{"record_sha256":"{hashlib.sha256(str(i).encode()).hexdigest()}"}}'
                        for i in range(40)
                    )
                    + '],"ref":"'
                    + base64.b64encode(base64.b64encode(gzip.compress(b"evaluation/hidden/keys.json"))).decode("ascii")
                    + '"}'
                ).encode("utf-8"),
            ),
            (
                "zlib_corrupt_gap_then_hidden_member",
                zlib.compress(b"clean") + b"GARBAGEHDR" + zlib.compress(b"evaluation/hidden/keys.json"),
            ),
            (
                "gzip_corrupt_crc_trailer",
                gzip.compress(b"evaluation/hidden/keys.json")[:-1]
                + bytes([gzip.compress(b"evaluation/hidden/keys.json")[-1] ^ 0xFF]),
            ),
            (
                "zlib_corrupt_adler_trailer",
                zlib.compress(b"evaluation/hidden/keys.json")[:-1]
                + bytes([zlib.compress(b"evaluation/hidden/keys.json")[-1] ^ 0xFF]),
            ),
            (
                "zlib_corrupt_flg_header",
                b"\x78\x9d" + zlib.compress(b"evaluation/hidden/keys.json")[2:],
            ),
            (
                "zlib_corrupt_cmf_header",
                b"\x79\x9d" + zlib.compress(b"evaluation/hidden/keys.json")[2:],
            ),
            (
                "gzip_truncated_then_garbage_then_clean",
                gzip.compress(b"evaluation/hidden/keys.json" + b"A" * 100)[:40]
                + b"MIDGARBAGE"
                + gzip.compress(b"all clean here"),
            ),
            (
                "gzip_truncated_then_bogus_gzip_header",
                gzip.compress(b"evaluation/hidden/keys.json" + b"A" * 100)[:40]
                + b"\x1f\x8b\x08\x00"
                + b"\x00" * 5
                + b"junknotstream",
            ),
            (
                "zlib_bomb_exceeding_budget_fails_closed",
                zlib.compress(b"\x00" * (65 * 1024 * 1024)) + zlib.compress(b"evaluation/hidden/keys.json") + b"\x00pad",
            ),
            ("base64_leak", base64.b64encode(b"evaluation/hidden/score.key")),
            ("base64_urlsafe", base64.urlsafe_b64encode(b"\x01\x9c" + b"hidden_truth" + b"\xff")),
            ("base64_unpadded", base64.b64encode(b"hidden_truth!").rstrip(b"=")),
            ("base64_offset1", b"x" + base64.b64encode(b"evaluation/hidden/keys.json")),
            ("layered_b64_gzip", base64.b64encode(gzip.compress(b"evaluation/hidden/keys.json"))),
            (
                "four_nested_base64",
                base64.b64encode(
                    base64.b64encode(base64.b64encode(base64.b64encode(b"evaluation/hidden/keys.json")))
                ),
            ),
            (
                "four_layer_gzip_b64_alternating",
                gzip.compress(base64.b64encode(gzip.compress(base64.b64encode(b"evaluation/hidden/keys.json")))),
            ),
            ("layered_hex_gzip", gzip.compress(b"evaluation/hidden/keys.json").hex().encode("ascii")),
            ("layered_gzip_b64", gzip.compress(base64.b64encode(b"evaluation/hidden/keys.json"))),
            ("hex_leak", b"evaluation/hidden/score.key".hex().encode("ascii")),
            ("hex_odd_nibble", b"A" + b"evaluation/hidden/score.key".hex().encode("ascii")),
            ("split_invalid_byte", b"evaluation/\x94hidden/keys.json"),
        ):
            # Verify the leak scanner itself catches the evasion payload (independent of missing-ref checks)
            direct_evasion = audit_observable_for_hidden_leaks({case_name: bad_payload})
            self.assertEqual(direct_evasion["leak_audit"]["status"], "FAILED", case_name)
            evasion = assemble_world_export_bundle_v1(
                bundle_id=f"PPC-BUNDLE-{case_name}",
                world_version="world-v1.0.0",
                branch_id="baseline",
                root_seed=42,
                adapter_pins=pins,
                observable_artifacts=obs_artifacts,
                hidden_artifacts=hid_artifacts,
                observable_payloads_for_audit={**full_clean_payloads, case_name: bad_payload},
                schema_path=BUNDLE_SCHEMA,
            )
            self.assertEqual(evasion["leak_audit"]["status"], "FAILED", case_name)
            self.assertEqual(evasion["qualification_verdict"], "DRAFT", case_name)

        # Finding provenance distinguishes manifest findings from caller payload keys named `__observable_manifest__`
        attr = audit_observable_for_hidden_leaks(
            {"__observable_manifest__": b"evaluation/hidden/x"},
            manifest_json='{"r2_bucket":"pearland-petroleum-corp"}',
        )
        self.assertEqual(attr["findings"][0]["artifact"], "payload:__observable_manifest__")

        # Explicitly pin DECOMPRESSION_BUDGET_EXCEEDED_UNSCANNED marker on budget-exceeding bomb
        bomb_audit = audit_observable_for_hidden_leaks(
            {"bomb.zlib": zlib.compress(b"\x00" * (65 * 1024 * 1024)) + b"\x00pad"}
        )
        self.assertEqual(bomb_audit["leak_audit"]["status"], "FAILED")
        self.assertTrue(
            any(f["marker"] == "DECOMPRESSION_BUDGET_EXCEEDED_UNSCANNED" for f in bomb_audit["findings"])
        )

        # Depth-cap exhaustion (e.g. 10 nested base64 wraps) MUST fail closed with DECODING_DEPTH_EXCEEDED_UNSCANNED
        deep_clean = b"all clean content"
        for _ in range(10):
            deep_clean = base64.b64encode(deep_clean)
        deep_audit = audit_observable_for_hidden_leaks({"deep10.b64": deep_clean})
        self.assertEqual(deep_audit["leak_audit"]["status"], "FAILED")
        self.assertTrue(
            any(f["marker"] == "DECODING_DEPTH_EXCEEDED_UNSCANNED" for f in deep_audit["findings"]),
            deep_audit["findings"],
        )

        # Explicitly pin DECOMPRESSION_ERROR_UNSCANNED as the sole failure signal on a corrupt clean stream
        clean_gz = gzip.compress(b"all clean here")
        corrupt_clean_gz = clean_gz[:-1] + bytes([clean_gz[-1] ^ 0xFF])
        corrupt_clean_audit = audit_observable_for_hidden_leaks({"corrupt_clean.gz": corrupt_clean_gz})
        self.assertEqual(corrupt_clean_audit["leak_audit"]["status"], "FAILED")
        self.assertEqual(
            [f["marker"] for f in corrupt_clean_audit["findings"]],
            ["DECOMPRESSION_ERROR_UNSCANNED"],
        )

        # Verify corrupt zlib CMF/FLG headers both recover the hidden marker and emit DECOMPRESSION_ERROR_UNSCANNED
        for hdr_name, bad_hdr in (
            ("flg", b"\x78\x9d" + zlib.compress(b"evaluation/hidden/keys.json")[2:]),
            ("cmf", b"\x79\x9d" + zlib.compress(b"evaluation/hidden/keys.json")[2:]),
        ):
            corrupt_hdr_audit = audit_observable_for_hidden_leaks({f"bad_{hdr_name}.zlib": bad_hdr})
            self.assertEqual(corrupt_hdr_audit["leak_audit"]["status"], "FAILED", hdr_name)
            hdr_markers = {f["marker"] for f in corrupt_hdr_audit["findings"]}
            self.assertIn("DECOMPRESSION_ERROR_UNSCANNED", hdr_markers, hdr_name)
            self.assertIn("evaluation/hidden", hdr_markers, hdr_name)

        # Direct (and archive-nested) double-corrupt zlib MUST fail closed with DECOMPRESSION_ERROR_UNSCANNED
        double_corrupt = bytearray(zlib.compress(b"evaluation/hidden/keys.json"))
        double_corrupt[0] = 0x79
        double_corrupt[2] ^= 0xFF
        double_bytes = bytes(double_corrupt)
        for wrap_name, wrapped in (
            ("unwrapped", double_bytes),
            ("gzip_nested", gzip.compress(double_bytes)),
            ("short_random_binary_16b", bytes.fromhex("67745c10595a149a95ac435eafe7d5ee")),
            ("raw_deflate_fluke_12b", bytes.fromhex("8b163cb470eda47542917a80")),
            ("raw_deflate_tiny_3b", bytes.fromhex("ab03d4")),
            ("utf32be_random_4b", bytes.fromhex("0002be3f")),
            ("utf32le_random_4b", bytes.fromhex("2f350000")),
        ):
            double_audit = audit_observable_for_hidden_leaks({f"double_{wrap_name}.zlib": wrapped})
            self.assertEqual(double_audit["leak_audit"]["status"], "FAILED", wrap_name)
            self.assertTrue(
                any(f["marker"] == "DECOMPRESSION_ERROR_UNSCANNED" for f in double_audit["findings"]),
                (wrap_name, double_audit["findings"]),
            )

        # Clean base64-wrapped zlib/gzip, small-window RFC 1950 zlib, raw-deflate, UTF-16 (BOM-less Latin-1 &
        # BOM-tagged full multi-script Unicode), UTF-32, and mixed-case/snake_case ASCII MUST ALL audit PASSED
        cobj = zlib.compressobj(9, zlib.DEFLATED, 8)
        small_win_zlib = cobj.compress(b"clean refinery operational summary") + cobj.flush()
        raw_deflate_clean = zlib.compress(b"small text")[2:-4]
        for clean_name, clean_payload in (
            ("b64_zlib_clean", base64.b64encode(zlib.compress(b"small text"))),
            ("b64_gzip_clean", base64.b64encode(gzip.compress(b"small text"))),
            ("small_win_zlib_clean", small_win_zlib),
            ("raw_deflate_clean", raw_deflate_clean),
            ("utf16le_clean", "clean refinery operational summary".encode("utf-16-le")),
            ("utf16be_clean", "clean refinery operational summary".encode("utf-16-be")),
            ("utf16le_bom", "\ufeffclean refinery operational summary".encode("utf-16-le")),
            ("utf16le_bom_emoji", "\ufeffclean refinery operational summary 🙂 ok".encode("utf-16-le")),
            ("utf16be_bom_cjk", "\ufeff清洁精炼厂运行摘要".encode("utf-16-be")),
            ("utf16le_bom_multiscript", "\ufeffRésumé Привет 中文 العربية".encode("utf-16-le")),
            ("utf32le_clean", "clean refinery operational summary".encode("utf-32-le")),
            ("utf32le_bom_cjk", "\ufeff清洁精炼厂运行摘要".encode("utf-32-le")),
            ("utf32be_bom_multiscript", "\ufeffRésumé Привет 中文 العربية".encode("utf-32-be")),
            ("alnum_word_clean", b"operationalreport12345678"),
            ("alnum_24_clean", b"operationalreport1234567"),
            ("camelcase_24_clean", b"CleanRefineryReport20240"),
            ("snakecase_24_clean", b"kpimetrics_2024_refinery"),
        ):
            clean_res = audit_observable_for_hidden_leaks({clean_name: clean_payload})
            self.assertEqual(clean_res["leak_audit"]["status"], "PASSED", (clean_name, clean_res["findings"]))

        # Empty adapter_pins MUST be rejected
        with self.assertRaises(ValueError):
            assemble_world_export_bundle_v1(
                bundle_id="PPC-BUNDLE-EMPTY-PINS",
                world_version="world-v1.0.0",
                branch_id="baseline",
                root_seed=42,
                adapter_pins=[],
                observable_artifacts=obs_artifacts,
                hidden_artifacts=hid_artifacts,
                observable_payloads_for_audit={"dossiers.json": clean_bytes},
                schema_path=BUNDLE_SCHEMA,
            )

    def test_wp8b_parquet_leak_scanner_accepts_clean_snappy_and_rejects_poisoned_or_corrupt(self):
        import io
        import pyarrow as pa
        import pyarrow.parquet as pq

        clean_buf = io.BytesIO()
        pq.write_table(pa.table({"kpi_name": ["ULSD Netback CPG"], "value": [214.5]}), clean_buf, compression="snappy")
        clean_res = audit_observable_for_hidden_leaks({"clean.parquet": clean_buf.getvalue()})
        self.assertEqual(clean_res["leak_audit"]["status"], "PASSED", clean_res["findings"])

        # Base64-encoded hidden marker inside a Snappy-compressed Parquet string column MUST fail
        bad_cell_buf = io.BytesIO()
        pq.write_table(
            pa.table({"note": [base64.b64encode(b"evaluation/hidden/keys.json").decode("ascii")]}),
            bad_cell_buf,
            compression="snappy",
        )
        bad_cell = audit_observable_for_hidden_leaks({"bad_cell.parquet": bad_cell_buf.getvalue()})
        self.assertEqual(bad_cell["leak_audit"]["status"], "FAILED")

        # Hidden marker inside Parquet schema key-value metadata MUST fail
        bad_meta_buf = io.BytesIO()
        bad_schema = pa.schema([("k", pa.string())], metadata={"source": "hidden_truth_snapshot"})
        pq.write_table(pa.table({"k": ["ok"]}, schema=bad_schema), bad_meta_buf, compression="snappy")
        bad_meta = audit_observable_for_hidden_leaks({"bad_meta.parquet": bad_meta_buf.getvalue()})
        self.assertEqual(bad_meta["leak_audit"]["status"], "FAILED")

        # Corrupt PAR1...PAR1 binary payload MUST fail closed
        corrupt = audit_observable_for_hidden_leaks({"corrupt.parquet": b"PAR1\x00\x01\x02corruptPAR1"})
        self.assertEqual(corrupt["leak_audit"]["status"], "FAILED")
        self.assertTrue(any(f["marker"] == "DECOMPRESSION_ERROR_UNSCANNED" for f in corrupt["findings"]))

        # All 6 F5 encoded-marker Parquet cases MUST parse cleanly and catch the exact `evaluation/hidden` marker
        gz_marker = gzip.compress(b"evaluation/hidden/keys.json")
        zl_marker = zlib.compress(b"evaluation/hidden/keys.json")
        u16_marker = "evaluation/hidden/keys.json".encode("utf-16-le")
        cb_buf = io.BytesIO()
        pq.write_table(pa.table({"k": ["ok"]}), cb_buf, compression="snappy")
        orig_cb = pq.ParquetFile(pa.BufferReader(cb_buf.getvalue())).metadata.created_by
        b64_cb = base64.b64encode(b"evaluation/hidden/k").decode("ascii")
        padded_cb = (b64_cb + " " * (len(orig_cb) - len(b64_cb))).encode("ascii")
        valid_cb_pq = cb_buf.getvalue().replace(orig_cb.encode("ascii"), padded_cb)
        # Verify modified Parquet footer remains 100% valid Parquet metadata
        self.assertEqual(
            pq.ParquetFile(pa.BufferReader(valid_cb_pq)).metadata.created_by.strip(),
            b64_cb,
        )

        f5_payloads: list[tuple[str, bytes]] = []
        for case_name, tbl, comp in (
            ("binary_gzip", pa.table({"b": pa.array([gz_marker], type=pa.binary())}), "snappy"),
            ("binary_zlib", pa.table({"b": pa.array([zl_marker], type=pa.binary())}), "snappy"),
            ("large_binary_gzip", pa.table({"b": pa.array([gz_marker], type=pa.large_binary())}), "snappy"),
            (
                "fixed_size_binary_gzip",
                pa.table({"b": pa.array([gz_marker], type=pa.binary(len(gz_marker)))}),
                "snappy",
            ),
            ("binary_utf16_zstd", pa.table({"b": pa.array([u16_marker], type=pa.binary())}), "zstd"),
        ):
            buf = io.BytesIO()
            pq.write_table(tbl, buf, compression=comp)
            f5_payloads.append((case_name, buf.getvalue()))
        f5_payloads.append(("footer_created_by_base64", valid_cb_pq))

        for case_name, payload in f5_payloads:
            res = audit_observable_for_hidden_leaks({f"{case_name}.parquet": payload})
            self.assertEqual(res["leak_audit"]["status"], "FAILED", (case_name, res["findings"]))
            self.assertTrue(
                any(f["marker"] == "evaluation/hidden" for f in res["findings"]),
                (case_name, res["findings"]),
            )


if __name__ == "__main__":
    unittest.main()
