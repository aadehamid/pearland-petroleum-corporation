#!/usr/bin/env python3
"""Offline FastAPI Full-Stack Workspace API, RBAC, Policy Gate, and Relate WASM Tests (WP-3B, WP-5B)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from api.app import create_app


class TestFastAPIWorkspaceAPI(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="ppc-fastapi-test-")
        self.app = create_app(
            state_dir=Path(self._tmp.name),
            signing_secret="test-fastapi-signing-secret-32-chars",
            fixture_password="strong-fixture-pass",
            enable_live_llm=False,
            seed_demo_proposal=False,
            expose_fixture_roster=True,
        )
        self.client_ctx = TestClient(self.app)
        self.client = self.client_ctx.__enter__()

    def tearDown(self) -> None:
        self.client_ctx.__exit__(None, None, None)
        self._tmp.cleanup()

    def _login(self, username: str, password: str = "strong-fixture-pass") -> str:
        res = self.client.post(
            "/api/v1/login/access-token",
            data={"username": username, "password": password},
        )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["token_type"], "bearer")
        return body["access_token"]

    def test_health_auth_me_and_forged_token_or_role_headers(self) -> None:
        health = self.client.get("/api/v1/utils/health-check")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()["status"], "ok")
        self.assertFalse(health.json()["live_llm_enabled"])

        # Unauthenticated request returns 401
        self.assertEqual(self.client.get("/api/v1/users/me").status_code, 401)
        self.assertEqual(self.client.get("/api/v1/graph/package").status_code, 401)

        # Malformed or forged tokens fail closed with 401 (never 500)
        for bad_tok in ("not-a-token", "invalid_base64.deadbeef", "!!!.000", "e30=.bad"):
            r = self.client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {bad_tok}"})
            self.assertEqual(r.status_code, 401)

        # Wrong password rejected
        bad_login = self.client.post(
            "/api/v1/login/access-token",
            data={"username": "planner_1", "password": "wrong-password"},
        )
        self.assertEqual(bad_login.status_code, 401)

        # Valid login + forged X-Role header is strictly ignored
        tok = self._login("planner_1")
        me = self.client.get(
            "/api/v1/users/me",
            headers={"Authorization": f"Bearer {tok}", "X-Role": "VP Supply and Operations"},
        )
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()["user_id"], "usr-planner")
        self.assertEqual(me.json()["roles"], ["Planner"])
        self.assertFalse(me.json()["is_agent"])

        # Requesting an unassigned role explicitly fails closed with 403
        forged_role_req = self.client.get(
            "/api/v1/graph/package",
            params={"branch_id": "scn-a-baseline", "cutoff_utc": "2026-06-15T10:30:00Z", "role": "VP Supply and Operations"},
            headers={"Authorization": f"Bearer {tok}"},
        )
        self.assertEqual(forged_role_req.status_code, 403)

    def test_workspace_overview_physics_bounds_backcast_and_feed_probe(self) -> None:
        tok = self._login("planner_1")
        headers = {"Authorization": f"Bearer {tok}"}

        # Cutoff before OT-DELAY-01 publication (08:15:00Z) returns UNRESOLVED
        early = self.client.get(
            "/api/v1/workspace/overview",
            params={"branch_id": "scn-a-baseline", "cutoff_utc": "2026-06-15T08:15:00Z"},
            headers=headers,
        )
        self.assertEqual(early.status_code, 200, early.text)
        self.assertEqual(early.json()["reader_as_of"]["status"], "UNRESOLVED")

        # Cutoff at/after publication (10:30:00Z) returns visible SCN-A-P1 + full trajectories & EQ-09 backcast
        ov = self.client.get(
            "/api/v1/workspace/overview",
            params={"branch_id": "scn-a-baseline", "cutoff_utc": "2026-06-15T10:30:00Z"},
            headers=headers,
        )
        self.assertEqual(ov.status_code, 200, ov.text)
        data = ov.json()
        self.assertEqual(data["reader_as_of"]["status"], "RESOLVED")
        self.assertEqual(data["reader_as_of"]["publication_id"], "SCN-A-P1")
        self.assertEqual(len(data["trajectories"]["baseline"]), 71)
        self.assertEqual(len(data["trajectories"]["child_24k"]), 71)
        self.assertAlmostEqual(data["branch_deltas"]["delta_bbl"], 125.0, places=3)
        self.assertEqual(data["physics_bounds"]["scn_a_t125"]["max_feed_bbl_per_day"], 30000.0)
        self.assertEqual(data["physics_bounds"]["scn_a_h2cont"]["binding_constraint"], "shared_h2_cap")
        self.assertEqual(data["infeasible_probe_30001"]["feasibility_status"], "INFEASIBLE")
        self.assertTrue(data["backcast"]["po12b_nonzero_calibration_proven"])
        self.assertEqual(data["agent_investigation"]["otel_span"]["restricted_payload"], "[REDACTED]")

        # Live feed probe: 30,000 feasible, 30,001 infeasible
        ok_probe = self.client.post(
            "/api/v1/workspace/probe-feed",
            json={"branch_id": "scn-a-baseline", "requested_feed_bbl_per_day": 30000.0, "scenario_mode": "SCN-A-T125"},
            headers=headers,
        )
        self.assertEqual(ok_probe.status_code, 200)
        self.assertTrue(ok_probe.json()["feasible"])

        bad_probe = self.client.post(
            "/api/v1/workspace/probe-feed",
            json={"branch_id": "scn-a-baseline", "requested_feed_bbl_per_day": 30001.0, "scenario_mode": "SCN-A-T125"},
            headers=headers,
        )
        self.assertEqual(bad_probe.status_code, 200)
        self.assertFalse(bad_probe.json()["feasible"])
        self.assertEqual(bad_probe.json()["lp_feasibility_status"], "INFEASIBLE")
        self.assertEqual(bad_probe.json()["max_feed_bbl_per_day"], 30000.0)

    def test_server_filtered_relate_wasm_graph_package_zero_unauthorized_bytes(self) -> None:
        planner_tok = self._login("planner_1")
        vp_tok = self._login("vp_supply_ops")

        # Planner at 10:30Z must NEVER see VP confidential contract, exec margin note, _internal_debug, or 13:00Z assay
        planner_res = self.client.get(
            "/api/v1/graph/package",
            params={"branch_id": "scn-a-baseline", "cutoff_utc": "2026-06-15T10:30:00Z"},
            headers={"Authorization": f"Bearer {planner_tok}", "X-Role": "VP Supply and Operations"},
        )
        self.assertEqual(planner_res.status_code, 200, planner_res.text)
        raw_planner = planner_res.text
        for forbidden in (
            "CONTRACT-EXEC-CONFIDENTIAL",
            "SECRET_VP_COUNTERPARTY_DELTA_999",
            "TOP_SECRET_VP_NETBACK_888",
            "EXEC_ONLY_MARGIN_BUFFER_999",
            "SHOULD_NEVER_SERIALIZE",
            "ASSAY-S2-P2",
            "FUTURE_LAB_CORRECTION_1300Z",
        ):
            self.assertNotIn(forbidden, raw_planner)

        pkg = planner_res.json()
        self.assertEqual(pkg["explorer_runtime"], "relate-wasm")
        self.assertEqual(pkg["reader_role"], "Planner")
        self.assertTrue(all(n["badge"] == "POTENTIAL_EXPOSURE" for n in pkg["nodes"]))
        self.assertTrue(all(e["badge"] == "POTENTIAL_EXPOSURE" for e in pkg["edges"]))
        self.assertTrue(all(c["badge"] == "MODEL_QUANTIFIED" for c in pkg["model_quantified_cards"]))
        self.assertEqual(pkg["reachable_from_4b"], ["CONTRACT-K", "TERM-01", "TK-301"])
        self.assertTrue(len(pkg["cypher_seed_statements"]) >= len(pkg["nodes"]) + len(pkg["edges"]))

        # VP at 10:30Z sees the authorized VP contract and property, still never _internal_debug or 13:00Z future node
        vp_res = self.client.get(
            "/api/v1/graph/package",
            params={"branch_id": "scn-a-baseline", "cutoff_utc": "2026-06-15T10:30:00Z"},
            headers={"Authorization": f"Bearer {vp_tok}"},
        )
        self.assertEqual(vp_res.status_code, 200)
        vp_pkg = vp_res.json()
        self.assertIn("CONTRACT-EXEC-CONFIDENTIAL", [n["id"] for n in vp_pkg["nodes"]])
        self.assertIn("CONTRACT-EXEC-CONFIDENTIAL", vp_pkg["reachable_from_4b"])
        self.assertNotIn("SHOULD_NEVER_SERIALIZE", vp_res.text)
        self.assertNotIn("ASSAY-S2-P2", vp_res.text)

    def test_policy_gate_po10_enforcement_over_http(self) -> None:
        agent_tok = self._login("ppc_agent_1")
        sup_tok = self._login("shift_supervisor")
        now_ts = "2026-06-15T08:40:00Z"

        # 1. PROHIBITED action denied and unapprovable
        prohib = self.client.post(
            "/api/v1/proposals",
            json={
                "proposal_id": "PROP-HTTP-PROHIB",
                "branch_id": "scn-a-baseline",
                "action_type": "release_lot_from_quality_hold",
                "payload": {"lot_id": "LOT-44"},
                "metrics": {"margin_effect_usd": 1000.0},
                "expected_source_revision": "rev-1",
                "now_utc": now_ts,
            },
            headers={"Authorization": f"Bearer {agent_tok}"},
        )
        self.assertEqual(prohib.status_code, 201, prohib.text)
        self.assertEqual(prohib.json()["authority_class"], "PROHIBITED")
        self.assertEqual(prohib.json()["policy_result"], "DENIED")

        auth_prohib = self.client.post(
            "/api/v1/proposals/PROP-HTTP-PROHIB/authorize",
            json={
                "auth_id": "AUTH-HTTP-PROHIB",
                "branch_id": "scn-a-baseline",
                "payload_digest": prohib.json()["payload_digest"],
                "now_utc": now_ts,
            },
            headers={"Authorization": f"Bearer {sup_tok}"},
        )
        self.assertEqual(auth_prohib.status_code, 403)
        self.assertEqual(auth_prohib.json()["detail"]["reason"], "PROHIBITED_ACTION_CANNOT_BE_APPROVED")

        # 2. Tier 1 proposal by agent -> forged X-Role agent approval DENIED -> Shift Supervisor AUTHORIZED -> single-use EXECUTED
        payload = {
            "unit": "4B",
            "baseline_feed_bbl_per_day": 30000.0,
            "feed_bbl_per_day": 28500.0,
            "rate_change_bbl_per_day": 1500.0,
            "rate_change_pct": 5.0,
        }
        p1 = self.client.post(
            "/api/v1/proposals",
            json={
                "proposal_id": "PROP-HTTP-T1",
                "branch_id": "scn-a-baseline",
                "action_type": "feed_rate_change_inside_envelope",
                "payload": payload,
                "metrics": {"margin_effect_usd": 185000.0, "rate_change_bbl_per_day": 1500.0, "rate_change_pct": 5.0},
                "expected_source_revision": "rev-1",
                "now_utc": now_ts,
            },
            headers={"Authorization": f"Bearer {agent_tok}"},
        )
        self.assertEqual(p1.status_code, 201, p1.text)
        digest = p1.json()["payload_digest"]
        self.assertEqual(p1.json()["required_approver_role"], "Shift Supervisor")

        forged_auth = self.client.post(
            "/api/v1/proposals/PROP-HTTP-T1/authorize",
            json={
                "auth_id": "AUTH-FORGED",
                "branch_id": "scn-a-baseline",
                "payload_digest": digest,
                "now_utc": now_ts,
            },
            headers={"Authorization": f"Bearer {agent_tok}", "X-Role": "Shift Supervisor"},
        )
        self.assertEqual(forged_auth.status_code, 403)
        self.assertEqual(forged_auth.json()["detail"]["reason"], "AGENT_CANNOT_APPROVE")

        ok_auth = self.client.post(
            "/api/v1/proposals/PROP-HTTP-T1/authorize",
            json={
                "auth_id": "AUTH-SUP-1",
                "branch_id": "scn-a-baseline",
                "payload_digest": digest,
                "now_utc": now_ts,
            },
            headers={"Authorization": f"Bearer {sup_tok}"},
        )
        self.assertEqual(ok_auth.status_code, 200, ok_auth.text)
        self.assertEqual(ok_auth.json()["status"], "AUTHORIZED")

        # Mutated payload rejected
        mutated = self.client.post(
            "/api/v1/proposals/PROP-HTTP-T1/execute",
            json={
                "idempotency_key": "EXEC-MUTATED",
                "auth_id": "AUTH-SUP-1",
                "branch_id": "scn-a-baseline",
                "payload": {**payload, "feed_bbl_per_day": 29999.0},
                "current_source_revision": "rev-1",
                "now_utc": now_ts,
            },
            headers={"Authorization": f"Bearer {sup_tok}"},
        )
        self.assertEqual(mutated.status_code, 403)
        self.assertEqual(mutated.json()["detail"]["reason"], "MUTATED_PAYLOAD_REJECTED")

        # Fresh revision executes cleanly
        executed = self.client.post(
            "/api/v1/proposals/PROP-HTTP-T1/execute",
            json={
                "idempotency_key": "EXEC-1",
                "auth_id": "AUTH-SUP-1",
                "branch_id": "scn-a-baseline",
                "payload": payload,
                "current_source_revision": "rev-1",
                "now_utc": now_ts,
            },
            headers={"Authorization": f"Bearer {sup_tok}"},
        )
        self.assertEqual(executed.status_code, 200, executed.text)
        self.assertEqual(executed.json()["status"], "EXECUTED")

        # Replay with new idempotency key rejected (single-use)
        replay = self.client.post(
            "/api/v1/proposals/PROP-HTTP-T1/execute",
            json={
                "idempotency_key": "EXEC-2-REPLAY",
                "auth_id": "AUTH-SUP-1",
                "branch_id": "scn-a-baseline",
                "payload": payload,
                "current_source_revision": "rev-1",
                "now_utc": now_ts,
            },
            headers={"Authorization": f"Bearer {sup_tok}"},
        )
        self.assertEqual(replay.status_code, 409)
        self.assertEqual(replay.json()["detail"]["reason"], "PROPOSAL_ALREADY_EXECUTED")

    def test_saved_investigation_lifecycle_nondisclosure_and_advisory_triage(self) -> None:
        planner_tok = self._login("planner_1")
        sup_tok = self._login("shift_supervisor")

        created = self.client.post(
            "/api/v1/investigations",
            json={
                "investigation_id": "INV-001",
                "request_id": "REQ-001",
                "branch_id": "scn-a-baseline",
                "cutoff_utc": "2026-06-15T10:30:00Z",
            },
            headers={"Authorization": f"Bearer {planner_tok}"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        inv = created.json()
        self.assertEqual(inv["lifecycle_status"], "OPEN")
        sha_initial = inv["snapshot_sha256"]

        # Another role cannot see Planner's saved investigation (nondisclosing 404)
        other_get = self.client.get(
            "/api/v1/investigations/INV-001",
            headers={"Authorization": f"Bearer {sup_tok}"},
        )
        self.assertEqual(other_get.status_code, 404)

        # Lifecycle: OPEN -> SAVED -> SUBMITTED_FOR_REVIEW -> CLOSED (terminal)
        for nxt in ("SAVED", "SUBMITTED_FOR_REVIEW", "CLOSED"):
            tr = self.client.post(
                "/api/v1/investigations/INV-001/transition",
                json={"target_status": nxt},
                headers={"Authorization": f"Bearer {planner_tok}"},
            )
            self.assertEqual(tr.status_code, 200, tr.text)
            self.assertEqual(tr.json()["lifecycle_status"], nxt)
            self.assertEqual(tr.json()["snapshot_sha256"], sha_initial)

        # Terminal CLOSED rejects further transitions with 409
        bad_tr = self.client.post(
            "/api/v1/investigations/INV-001/transition",
            json={"target_status": "OPEN"},
            headers={"Authorization": f"Bearer {planner_tok}"},
        )
        self.assertEqual(bad_tr.status_code, 409)

        # Advisory triage works offline and forbids policy authorization tasks
        triage_ok = self.client.post(
            "/api/v1/triage",
            json={
                "task_kind": "alert_routing",
                "state": "HCU compressor K-201 derate to 75% circulation",
                "questions": [
                    {
                        "id": "route",
                        "type": "choice",
                        "question": "Which playbook applies?",
                        "criteria": {"hcu_derate": "Hydrocracker derate", "routine": "Routine"},
                    },
                    {"id": "urgent", "type": "noul", "question": "Is this urgent?"},
                ],
            },
            headers={"Authorization": f"Bearer {planner_tok}"},
        )
        self.assertEqual(triage_ok.status_code, 200, triage_ok.text)
        tbody = triage_ok.json()
        self.assertTrue(tbody["advisory_only"])
        self.assertFalse(tbody["authorizes_action"])
        self.assertEqual(tbody["answers"]["route"]["choice"], "hcu_derate")

        triage_blocked = self.client.post(
            "/api/v1/triage",
            json={
                "task_kind": "policy_authorization",
                "state": "Approve Tier 1 feed change",
                "questions": [{"id": "approve", "type": "noul", "question": "Approve?"}],
            },
            headers={"Authorization": f"Bearer {planner_tok}"},
        )
        self.assertEqual(triage_blocked.status_code, 403)


if __name__ == "__main__":
    unittest.main()
