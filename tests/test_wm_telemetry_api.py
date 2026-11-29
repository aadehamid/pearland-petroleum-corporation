#!/usr/bin/env python3
"""Tests for Observable FastAPI Telemetry Endpoints, RBAC, Hidden-Boundary Isolation, Dockerfile, and Compose Budget."""
from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import re
import tempfile
import unittest
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from api.app import create_app

REPO_ROOT = Path(__file__).resolve().parent.parent


def _parse_mem_mb(raw: str) -> int:
    s = str(raw).strip().lower()
    m = re.match(r"^(\d+)\s*([mg])$", s)
    if not m:
        raise ValueError(f"Unexpected mem_limit format: {raw!r}")
    val = int(m.group(1))
    return val * 1024 if m.group(2) == "g" else val


class TestObservableTelemetryAPIAndComposeBudget(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="ppc-telemetry-api-")
        self._now = [datetime(2026, 6, 15, 10, 30, 0, tzinfo=timezone.utc)]
        self.app = create_app(
            state_dir=self._tmp.name,
            signing_secret="test-signing-secret-at-least-32-chars",
            fixture_password="test-password-1234",
            update_existing_passwords=True,
            clock=lambda: self._now[0],
        )
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self._tmp.cleanup()

    def _login(self, username: str) -> dict[str, str]:
        resp = self.client.post(
            "/api/v1/login/access-token",
            data={"username": username, "password": "test-password-1234"},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        return {"Authorization": f"Bearer {resp.json()['access_token']}"}

    def test_unauthenticated_rejected_on_all_routes_and_zero_sis_write_routes(self) -> None:
        for path in (
            "/api/v1/telemetry/sdt-trend",
            "/api/v1/telemetry/alarms",
            "/api/v1/telemetry/sis-status",
            "/api/v1/telemetry/validation-summary",
        ):
            self.assertEqual(self.client.get(path).status_code, 401, path)

        for path, body in (
            ("/api/v1/telemetry/alarms/ALM-1/ack", None),
            ("/api/v1/telemetry/alarms/ALM-1/shelve", {"duration_seconds": 600, "reason": "unauth"}),
            ("/api/v1/telemetry/alarms/ALM-1/unshelve", None),
        ):
            r = self.client.post(path, json=body) if body is not None else self.client.post(path)
            self.assertEqual(r.status_code, 401, path)

        # PO-14 BPCS/workspace isolation: ZERO write methods under /telemetry/sis
        for route in self.app.routes:
            path = getattr(route, "path", "")
            methods = set(getattr(route, "methods", ()))
            if "/telemetry/sis" in path:
                self.assertEqual(methods - {"GET", "HEAD", "OPTIONS"}, set(), f"Unexpected SIS write route: {path} {methods}")

    def test_operator_telemetry_flow_wire_fields_and_rbac_denials(self) -> None:
        ops_hdr = self._login("shift_supervisor")
        auditor_hdr = self._login("auditor_1")
        agent_hdr = self._login("ppc_agent_1")

        # 1. SDT Historian Trend (C4) — verify exact wire keys consumed by TelemetryPanel.tsx
        sdt = self.client.get("/api/v1/telemetry/sdt-trend", headers=ops_hdr)
        self.assertEqual(sdt.status_code, 200, sdt.text)
        sdt_body = sdt.json()
        self.assertEqual(sdt_body["provenance_class"], "SYNTHETIC")
        self.assertNotEqual(sdt_body["unit"], "")
        self.assertNotEqual(sdt_body["description"], "")
        self.assertTrue(sdt_body["c4_verification"]["passed"])
        self.assertIsInstance(sdt_body["c4_verification"]["max_abs_error_eu"], (int, float))
        self.assertIsInstance(sdt_body["c4_verification"]["max_archive_gap_seconds"], (int, float))
        self.assertGreater(len(sdt_body["raw_points"]), 100)
        self.assertGreater(len(sdt_body["archived_points"]), 2)
        self.assertEqual(len(sdt_body["reconstructed_points"]), len(sdt_body["raw_points"]))

        self.assertEqual(self.client.get("/api/v1/telemetry/sdt-trend?tag_id=REFA.NOPE.PV", headers=ops_hdr).status_code, 404)

        # 2. ISA-18.2 Alarm Console + Ack/Shelve/Unshelve + RBAC Denials
        alm_resp = self.client.get("/api/v1/telemetry/alarms", headers=ops_hdr)
        self.assertEqual(alm_resp.status_code, 200, alm_resp.text)
        alm_body = alm_resp.json()
        self.assertEqual(alm_body["provenance_class"], "SYNTHETIC")
        self.assertGreaterEqual(alm_body["active_count"], 1)
        self.assertEqual(alm_body["shelved_count"], 0)
        self.assertTrue(alm_body["e4_priority_mix"]["passed"])
        self.assertGreater(alm_body["e4_priority_mix"]["total_alarms"], 0)
        for p_key in ("LOW", "MEDIUM", "HIGH"):
            self.assertIn(p_key, alm_body["e4_priority_mix"]["percentages"])
        alarm_id = alm_body["active_alarms"][0]["alarm_id"]

        # Auditor and AI Agent MUST be denied (403) on ack, shelve, and unshelve
        for denied_hdr in (auditor_hdr, agent_hdr):
            self.assertEqual(self.client.post(f"/api/v1/telemetry/alarms/{alarm_id}/ack", headers=denied_hdr).status_code, 403)
            self.assertEqual(
                self.client.post(
                    f"/api/v1/telemetry/alarms/{alarm_id}/shelve",
                    headers=denied_hdr,
                    json={"duration_seconds": 600, "reason": "denied_attempt"},
                ).status_code,
                403,
            )
            self.assertEqual(self.client.post(f"/api/v1/telemetry/alarms/{alarm_id}/unshelve", headers=denied_hdr).status_code, 403)

        # Shift Supervisor succeeds: ack -> shelve (appears in shelved_alarms) -> unshelve (returns!)
        self.assertTrue(self.client.post(f"/api/v1/telemetry/alarms/{alarm_id}/ack", headers=ops_hdr).json()["acknowledged"])
        sh_resp = self.client.post(
            f"/api/v1/telemetry/alarms/{alarm_id}/shelve",
            headers=ops_hdr,
            json={"duration_seconds": 1800, "reason": "maintenance_check"},
        )
        self.assertEqual(sh_resp.status_code, 200, sh_resp.text)
        self.assertEqual(sh_resp.json()["state"], "SHELVED")

        after_sh = self.client.get("/api/v1/telemetry/alarms", headers=ops_hdr).json()
        self.assertEqual(after_sh["shelved_count"], 1)
        self.assertEqual(after_sh["shelved_alarms"][0]["alarm_id"], alarm_id)

        unsh_resp = self.client.post(f"/api/v1/telemetry/alarms/{alarm_id}/unshelve", headers=ops_hdr)
        self.assertEqual(unsh_resp.status_code, 200, unsh_resp.text)
        self.assertTrue(unsh_resp.json()["unshelved"])
        after_unsh = self.client.get("/api/v1/telemetry/alarms", headers=ops_hdr).json()
        self.assertEqual(after_unsh["shelved_count"], 0)

        # Time-bounded shelve expiry: shelve for 600 s, advance clock by 601 s -> alarm automatically expires back!
        sh2 = self.client.post(
            f"/api/v1/telemetry/alarms/{alarm_id}/shelve",
            headers=ops_hdr,
            json={"duration_seconds": 600, "reason": "expiry_check"},
        )
        self.assertEqual(sh2.status_code, 200, sh2.text)
        self.assertEqual(self.client.get("/api/v1/telemetry/alarms", headers=ops_hdr).json()["shelved_count"], 1)
        self._now[0] = self._now[0] + timedelta(seconds=601)
        after_exp = self.client.get("/api/v1/telemetry/alarms", headers=ops_hdr).json()
        self.assertEqual(after_exp["shelved_count"], 0)
        self.assertTrue(any(a["alarm_id"] == alarm_id for a in after_exp["active_alarms"]))

        self.assertEqual(self.client.post("/api/v1/telemetry/alarms/UNKNOWN-ALM/ack", headers=ops_hdr).status_code, 404)
        self.assertEqual(
            self.client.post(
                f"/api/v1/telemetry/alarms/{alarm_id}/shelve",
                headers=ops_hdr,
                json={"duration_seconds": 5, "reason": "too_short"},
            ).status_code,
            422,
        )

        # 3. Isolated IEC 61511 SIS Read-Only Status
        sis_resp = self.client.get("/api/v1/telemetry/sis-status", headers=ops_hdr)
        self.assertEqual(sis_resp.status_code, 200, sis_resp.text)
        sis_body = sis_resp.json()
        self.assertEqual(sis_body["provenance_class"], "SCENARIO_ASSUMPTION")
        self.assertEqual(sis_body["isolation_policy"], "READ_ONLY_BPCS_ISOLATED_IEC_61511")
        self.assertEqual(sis_body["sif_count"], 4)
        self.assertTrue(all(fn["state"] == "NORMAL" and "final_element_command" in fn for fn in sis_body["functions"]))

        # 4. Observable Validation Summary — verify EVERY field is populated non-null for both WM-1 and WM-2!
        val_resp = self.client.get("/api/v1/telemetry/validation-summary", headers=ops_hdr)
        self.assertEqual(val_resp.status_code, 200, val_resp.text)
        val_body = val_resp.json()
        wm1 = val_body["wm1_level_e"]
        self.assertTrue(wm1["available"])
        self.assertTrue(wm1["all_gates_passed"])
        self.assertIsNotNone(wm1["e1_median_daily_imbalance_pct"])
        self.assertIs(wm1["e3_e4_passed"], True)
        self.assertIs(wm1["e5_loop_health_passed"], True)
        self.assertIs(wm1["e6_lims_scatter_passed"], True)
        self.assertIs(wm1["po14_sis_passed"], True)

        wm2 = val_body["wm2_dynamic_fcc"]
        self.assertTrue(wm2["available"])
        self.assertIs(wm2["ci_levels_ac_passed"], True)
        self.assertIs(wm2["all_wm2_gates_strict_passed"], True)
        self.assertEqual(wm2["wm2_gate_status"], "PROMOTED (ADR-0075)")
        self.assertIsNotNone(wm2["c5_two_time_scale"]["tau_f_min"])
        self.assertIsNotNone(wm2["c5_two_time_scale"]["tau_s_min"])
        self.assertIsNotNone(wm2["c5_two_time_scale"]["amplification_A"])
        self.assertIsNotNone(wm2["c5_two_time_scale"]["r_squared"])
        self.assertEqual(wm2["po17_structural_rank_sprank"], 8)

    def test_api_and_web_zero_hidden_prior_imports_or_references(self) -> None:
        forbidden_tokens = ("realism_priors", "evaluation/hidden", "pearland-petroleum-hidden", "hidden_canary")
        for py_file in sorted((REPO_ROOT / "api").rglob("*.py")):
            src = py_file.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(alias.name.startswith("evaluations"), f"{py_file} imports {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    self.assertFalse(mod.startswith("evaluations"), f"{py_file} imports from {mod}")
            src_low = src.lower()
            for tok in forbidden_tokens:
                self.assertNotIn(tok, src_low, f"{py_file} references hidden token {tok!r}")

        for web_file in sorted((REPO_ROOT / "apps" / "web" / "src").rglob("*.ts*")):
            src_low = web_file.read_text(encoding="utf-8").lower()
            for tok in forbidden_tokens:
                self.assertNotIn(tok, src_low, f"{web_file} references hidden token {tok!r}")

    def test_dockerfile_and_compose_zero_new_containers_and_8gb_ram_budget(self) -> None:
        dockerfile_text = (REPO_ROOT / "infra" / "Dockerfile.workspace").read_text(encoding="utf-8")
        for required_line in (
            "jsonschema",
            "COPY ot ./ot",
            "refinery_a_ot_tags.yaml",
            "refinery_a_ot_tags_v2.yaml",
            "wm1_level_e_validation_evidence.json",
            "wm2_fcc_validation_evidence.json",
        ):
            self.assertIn(required_line, dockerfile_text, f"infra/Dockerfile.workspace missing {required_line!r}")

        compose = yaml.safe_load((REPO_ROOT / "infra" / "docker-compose.yml").read_text(encoding="utf-8"))
        services = compose["services"]
        expected_services = {"postgres", "mysql", "neo4j", "nats", "mosquitto", "otel-collector", "workspace"}
        self.assertEqual(set(services.keys()), expected_services)
        total_mb = sum(_parse_mem_mb(svc["mem_limit"]) for svc in services.values())
        self.assertLessEqual(total_mb, 8192, f"Compose total mem_limit {total_mb} MB exceeds 8,192 MB budget")


if __name__ == "__main__":
    unittest.main()
