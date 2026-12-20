#!/usr/bin/env python3
"""Offline FastAPI Full-Stack Workspace API, RBAC, Policy Gate, Concurrency, and Relate WASM Tests (WP-3B, WP-5B)."""
from __future__ import annotations

import concurrent.futures
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from api.app import create_app, create_default_app
from api.workspace_service import build_cypher_seed_statements
from automation.openrouter_agent import OpenRouterAgentAdapter

REPO_ROOT = Path(__file__).resolve().parents[1]
ORACLE_PATH = REPO_ROOT / "fixtures" / "golden" / "scn_a_t125_oracle.json"


class TestFastAPIWorkspaceAPI(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="ppc-fastapi-test-")
        self._now = datetime(2026, 6, 15, 8, 40, tzinfo=timezone.utc)
        self.app = create_app(
            state_dir=Path(self._tmp.name),
            signing_secret="test-fastapi-signing-secret-32-chars",
            fixture_password="strong-fixture-pass",
            enable_live_llm=False,
            seed_demo_proposal=False,
            expose_fixture_roster=False,
            clock=lambda: self._now,
            max_logical_cutoff_utc="2026-06-15T12:00:00Z",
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

    def test_health_auth_me_default_app_and_forged_tokens(self) -> None:
        health = self.client.get("/api/v1/utils/health-check")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()["status"], "ok")
        self.assertFalse(health.json()["live_llm_enabled"])
        # Roster stays disabled by default
        self.assertEqual(self.client.get("/api/v1/users/fixture-roster").status_code, 404)

        # Unauthenticated request returns 401
        self.assertEqual(self.client.get("/api/v1/users/me").status_code, 401)
        self.assertEqual(self.client.get("/api/v1/graph/package").status_code, 401)

        # Malformed or forged ASCII tokens fail closed with 401 (never 500)
        for bad_tok in ("not-a-token", "invalid_base64.deadbeef", "!!!.000", "e30=.bad"):
            r = self.client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {bad_tok}"})
            self.assertEqual(r.status_code, 401)
        # Non-ASCII signature passed directly to AuthRBACStore / WorkspaceService returns None (never raises)
        self.assertIsNone(self.app.state.workspace_service.authenticate("abc.caf\u00e9"))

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

        # Requesting an unassigned role fails closed with 403
        forged_role_req = self.client.get(
            "/api/v1/graph/package",
            params={"branch_id": "scn-a-baseline", "cutoff_utc": "2026-06-15T10:30:00Z", "role": "VP Supply and Operations"},
            headers={"Authorization": f"Bearer {tok}"},
        )
        self.assertEqual(forged_role_req.status_code, 403)

        # create_default_app uses ephemeral per-process secret (not a hardcoded in-repo secret)
        # and rotates fixture password when PPC_FIXTURE_PASSWORD changes on an existing state dir
        with tempfile.TemporaryDirectory(prefix="ppc-default-app-") as tmpdir:
            with mock.patch.dict(
                os.environ,
                {"PPC_WORKSPACE_STATE_DIR": tmpdir, "PPC_FIXTURE_PASSWORD": "initial-pass-1234"},
                clear=False,
            ):
                os.environ.pop("PPC_SIGNING_SECRET", None)
                os.environ.pop("PPC_EXPOSE_FIXTURE_ROSTER", None)
                os.environ.pop("PPC_POSTGRES_DSN", None)
                app1 = create_default_app()
                with TestClient(app1) as c1:
                    self.assertEqual(c1.get("/api/v1/users/fixture-roster").status_code, 404)
                    r_ok = c1.post("/api/v1/login/access-token", data={"username": "planner_1", "password": "initial-pass-1234"})
                    self.assertEqual(r_ok.status_code, 200)
                    tok1 = r_ok.json()["access_token"]

            with mock.patch.dict(
                os.environ,
                {"PPC_WORKSPACE_STATE_DIR": tmpdir, "PPC_FIXTURE_PASSWORD": "rotated-pass-5678"},
                clear=False,
            ):
                os.environ.pop("PPC_SIGNING_SECRET", None)
                os.environ.pop("PPC_POSTGRES_DSN", None)
                app2 = create_default_app()
                with TestClient(app2) as c2:
                    # Old password must no longer work, rotated password must work, and old ephemeral token fails
                    self.assertEqual(
                        c2.post("/api/v1/login/access-token", data={"username": "planner_1", "password": "initial-pass-1234"}).status_code,
                        401,
                    )
                    self.assertEqual(
                        c2.post("/api/v1/login/access-token", data={"username": "planner_1", "password": "rotated-pass-5678"}).status_code,
                        200,
                    )
                    self.assertEqual(c2.get("/api/v1/users/me", headers={"Authorization": f"Bearer {tok1}"}).status_code, 401)

            # With PPC_FIXTURE_PASSWORD unset, in-repo 'ppc-fixture-dev-only' MUST be rejected (401)
            with mock.patch.dict(os.environ, {"PPC_WORKSPACE_STATE_DIR": tmpdir}, clear=False):
                os.environ.pop("PPC_FIXTURE_PASSWORD", None)
                os.environ.pop("PPC_SIGNING_SECRET", None)
                os.environ.pop("PPC_POSTGRES_DSN", None)
                app3 = create_default_app()
                with TestClient(app3) as c3:
                    self.assertEqual(
                        c3.post("/api/v1/login/access-token", data={"username": "vp_supply_ops", "password": "ppc-fixture-dev-only"}).status_code,
                        401,
                    )

    def test_workspace_overview_cutoff_redaction_oracle_match_and_concurrent_probes(self) -> None:
        oracle = json.loads(ORACLE_PATH.read_text(encoding="utf-8"))
        t125_oracle = oracle["scenarios"]["SCN-A-T125"]
        tok = self._login("planner_1")
        headers = {"Authorization": f"Bearer {tok}"}

        # Cutoff at 08:00:00Z (before derate & before 08:15:30Z publication) MUST redact future points & derate bounds
        pre = self.client.get(
            "/api/v1/workspace/overview",
            params={"branch_id": "scn-a-baseline", "cutoff_utc": "2026-06-15T08:00:00Z"},
            headers=headers,
        )
        self.assertEqual(pre.status_code, 200, pre.text)
        pre_data = pre.json()
        self.assertEqual(pre_data["reader_as_of"]["status"], "UNRESOLVED")
        # The simulated opening point has no independent publication or delivery receipt.
        self.assertEqual(pre_data["trajectories"], {"baseline": [], "selected": []})
        self.assertIsNone(pre_data["physics_bounds"])
        self.assertIsNone(pre_data["selected_lp_run"])
        self.assertIsNone(pre_data["agent_investigation"])

        # Cutoff at 08:12:00Z (after 08:10 derate but before 08:15:30Z publication) MUST NOT leak derated 30,000 rate
        mid = self.client.get(
            "/api/v1/workspace/overview",
            params={"branch_id": "scn-a-baseline", "cutoff_utc": "2026-06-15T08:12:00Z"},
            headers=headers,
        )
        self.assertEqual(mid.status_code, 200)
        self.assertEqual(mid.json()["reader_as_of"]["status"], "UNRESOLVED")
        self.assertEqual(mid.json()["trajectories"]["baseline"], [])

        # Overflow UTC timestamp returns 422 (never 500)
        overflow_ts = self.client.get(
            "/api/v1/workspace/overview",
            params={"branch_id": "scn-a-baseline", "cutoff_utc": "0001-01-01T00:00:00+05:00"},
            headers=headers,
        )
        self.assertEqual(overflow_ts.status_code, 422)

        # Cutoff at 10:30:00Z returns RESOLVED + full 71-point trajectory matching independent external oracle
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
        self.assertAlmostEqual(
            data["branch_deltas"]["delta_bbl"],
            float(t125_oracle["shift_70min_branch_delta_bbl"]),
            places=3,
        )
        self.assertEqual(
            data["physics_bounds"]["scn_a_t125"]["max_feed_bbl_per_day"],
            float(t125_oracle["expected_max_hcu_feed_bbl_per_day"]),
        )
        self.assertEqual(data["infeasible_probe_30001"]["feasibility_status"], "INFEASIBLE")
        b = data["backcast"]
        self.assertTrue(b["po12b_nonzero_calibration_proven"])
        lp_runs = self.app.state.workspace_service.snapshot["lp_runs"]
        self.assertEqual(data["selected_lp_run"]["method_class"], "CONSTRAINED_PLANNING_LP")
        self.assertEqual(
            data["selected_lp_run"]["input_digest"],
            lp_runs["scn-a-baseline"]["input_digest"],
        )
        self.assertNotEqual(b["cases"]["orig_plan"]["input_digest"], data["selected_lp_run"]["input_digest"])
        self.assertEqual(lp_runs["scn-a-h2cont"]["pre_h2_headroom_t_per_day"], 75.0)
        self.assertEqual(lp_runs["scn-a-h2cont"]["pre_h2_ledger"]["smr_effective_t_per_day"], 57.0)
        self.assertEqual(b["realized_margin_basis"], "SCENARIO_ASSUMPTION")
        self.assertEqual(b["comparison_status"], "MODEL_COMPARISON")
        self.assertEqual(b["operating_difference_usd_per_day"], 0)
        self.assertIsNone(b["pi_feasible_alt_usd_per_day"])
        self.assertEqual(b["provenance_class"], "ESTIMATED")
        self.assertEqual(b["difference_provenance_class"], "DERIVED")
        self.assertIsNone(b["pi_actual_usd_per_day"])
        self.assertEqual(b["assumed_outcome_usd_per_day"], 2081572.)
        for case_key in ("orig_plan", "recal_plan", "candidate"):
            self.assertEqual(b["cases"][case_key]["method_class"], "CONSTRAINED_PLANNING_LP")
            self.assertEqual(b["cases"][case_key]["missing_intensity_factors"], [])
        self.assertEqual(lp_runs["scn-a-baseline"]["missing_intensity_factors"], ())
        self.assertEqual(lp_runs["scn-a-h2cont"]["missing_intensity_factors"], ())
        self.assertEqual(
            b["quote_basis"]["dispatch_input_digest"],
            b["cases"]["candidate"]["base_lp_input_digest"],
        )
        for cut in ("VGO", "NAPHTHA", "KEROSENE", "AGO", "VACUUM_RESIDUE"):
            self.assertFalse(b["cut_balance"]["orig_plan"][cut]["covered"])
            self.assertTrue(b["cut_balance"]["candidate"][cut]["covered"])
            self.assertTrue(b["cut_balance"]["recal_plan"][cut]["covered"])
        self.assertEqual(len(b["design_basis_sha256"]), 64)
        self.assertEqual(b["quote_effect_usd_per_day"], 107294.39)
        self.assertEqual(b["issued_price_comparison"]["quote_effect_usd_per_day"], 107477.50)
        self.assertIsNone(b["decision_time_opportunity_usd_per_day"])
        self.assertEqual(b["delta_pi_total_usd_per_day"], -125000)
        assumption = data["kpi_decomposition"][0]
        self.assertEqual(assumption["kpi_name"], "Assumed margin relative to plan")
        self.assertIsNone(assumption["release_id"])
        self.assertIsNone(assumption["model_run_id"])
        self.assertEqual(assumption["badge"], "SCENARIO_ASSUMPTION")
        self.assertEqual(assumption["outcome_basis"], "SCENARIO_ASSUMPTION")
        self.assertEqual(data["kpi_decomposition"][0]["provenance_class"], "SCENARIO_ASSUMPTION")
        for branch in ("scn-a-child-24k", "scn-a-h2cont"):
            branch_view = self.client.get(
                "/api/v1/workspace/overview",
                params={"branch_id": branch, "cutoff_utc": data["cutoff_utc"]},
                headers=headers,
            ).json()
            self.assertEqual(branch_view["selected_lp_run"]["branch_id"], branch)
            self.assertIsNone(branch_view["backcast"])
            self.assertEqual(branch_view["kpi_decomposition"], [])

        # Pre-publication feed probe (08:00:00Z) MUST return UNRESOLVED with zero leaked derate bounds
        pre_probe = self.client.post(
            "/api/v1/workspace/probe-feed",
            json={
                "branch_id": "scn-a-baseline",
                "requested_feed_bbl_per_day": 30001.0,
                "scenario_mode": "SCN-A-T125",
                "cutoff_utc": "2026-06-15T08:00:00Z",
            },
            headers=headers,
        )
        self.assertEqual(pre_probe.status_code, 200)
        pre_p = pre_probe.json()
        self.assertEqual(pre_p["status"], "UNRESOLVED")
        self.assertIsNone(pre_p["feasible"])
        self.assertIsNone(pre_p["bound_feasible"])
        self.assertIsNone(pre_p["lp_feasibility_status"])
        self.assertIsNone(pre_p["max_feed_bbl_per_day"])
        self.assertIsNone(pre_p["binding_constraint"])
        self.assertIsNone(pre_p["h2_headroom_t_per_day"])

        # Non-finite JSON values (NaN, Infinity, -Infinity, 1e999) MUST return 422 (never 500)
        for bad_raw in ("NaN", "Infinity", "-Infinity", "1e999"):
            bad_nf = self.client.post(
                "/api/v1/workspace/probe-feed",
                content=f'{{"branch_id":"scn-a-baseline","requested_feed_bbl_per_day":{bad_raw}}}',
                headers={**headers, "Content-Type": "application/json"},
            )
            self.assertEqual(bad_nf.status_code, 422, f"Expected 422 for {bad_raw}, got {bad_nf.status_code}")

        # Unassigned role on feed probe fails closed with 403
        bad_role_probe = self.client.post(
            "/api/v1/workspace/probe-feed",
            json={
                "branch_id": "scn-a-baseline",
                "requested_feed_bbl_per_day": 30000.0,
                "scenario_mode": "SCN-A-T125",
                "role": "VP Supply and Operations",
            },
            headers=headers,
        )
        self.assertEqual(bad_role_probe.status_code, 403)

        # Concurrent feed probes across multiple threads must NEVER deadlock inside Pyomo
        def _run_probe(feed_val: float) -> tuple[int, bool]:
            r = self.client.post(
                "/api/v1/workspace/probe-feed",
                json={"branch_id": "scn-a-baseline", "requested_feed_bbl_per_day": feed_val,
                      "scenario_mode": "SCN-A-T125", "cutoff_utc": "2026-06-15T10:30:00Z"},
                headers=headers,
            )
            return r.status_code, bool(r.json().get("feasible"))

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(_run_probe, 30000.0 if i % 2 == 0 else 30001.0) for i in range(12)]
            results = [f.result(timeout=30) for f in futs]
        for idx, (code, feas) in enumerate(results):
            self.assertEqual(code, 200)
            self.assertEqual(feas, idx % 2 == 0)

    def test_server_filtered_relate_wasm_graph_package_cutoff_cap_and_hostile_cypher(self) -> None:
        planner_tok = self._login("planner_1")
        vp_tok = self._login("vp_supply_ops")

        # Planner asking for cutoff 2099-01-01Z MUST be clamped to max_logical_cutoff_utc (12:00Z),
        # so future 13:00Z ASSAY-S2-P2 never leaks!
        future_res = self.client.get(
            "/api/v1/graph/package",
            params={"branch_id": "scn-a-baseline", "cutoff_utc": "2099-01-01T00:00:00Z"},
            headers={"Authorization": f"Bearer {planner_tok}", "X-Role": "VP Supply and Operations"},
        )
        self.assertEqual(future_res.status_code, 200, future_res.text)
        for forbidden in (
            "CONTRACT-EXEC-CONFIDENTIAL",
            "SECRET_VP_COUNTERPARTY_DELTA_999",
            "TOP_SECRET_VP_NETBACK_888",
            "EXEC_ONLY_MARGIN_BUFFER_999",
            "SHOULD_NEVER_SERIALIZE",
            "ASSAY-S2-P2",
            "FUTURE_LAB_CORRECTION_1300Z",
        ):
            self.assertNotIn(forbidden, future_res.text)

        pkg = future_res.json()
        self.assertEqual(pkg["reader_cutoff_utc"], "2026-06-15T12:00:00Z")
        self.assertEqual(pkg["reachable_from_4b"], ["CONTRACT-K", "TERM-01", "TK-301"])
        self.assertTrue(all(n["badge"] == "POTENTIAL_EXPOSURE" for n in pkg["nodes"]))
        self.assertTrue(all(e["badge"] == "POTENTIAL_EXPOSURE" for e in pkg["edges"]))
        self.assertTrue(all(c["badge"] == "MODEL_QUANTIFIED" for c in pkg["model_quantified_cards"]))

        # VP at 10:30Z sees authorized VP contract but still never internal debug or future 13:00Z assay
        vp_res = self.client.get(
            "/api/v1/graph/package",
            params={"branch_id": "scn-a-baseline", "cutoff_utc": "2026-06-15T10:30:00Z"},
            headers={"Authorization": f"Bearer {vp_tok}"},
        )
        self.assertEqual(vp_res.status_code, 200)
        self.assertIn("CONTRACT-EXEC-CONFIDENTIAL", vp_res.json()["reachable_from_4b"])
        self.assertNotIn("ASSAY-S2-P2", vp_res.text)

        # Unsafe Cypher identifiers in build_cypher_seed_statements raise ValueError
        with self.assertRaises(ValueError):
            build_cypher_seed_statements(
                {
                    "branch_id": "scn-a-baseline",
                    "nodes": [{"id": "X", "label": "Bad; DROP", "name": "X", "badge": "POTENTIAL_EXPOSURE", "provenance_class": "SYNTHETIC", "properties": {}}],
                    "edges": [],
                }
            )

    def test_policy_gate_po10_server_clock_caller_auth_and_malformed_metrics(self) -> None:
        agent_tok = self._login("ppc_agent_1")
        sup_tok = self._login("shift_supervisor")
        planner_tok = self._login("planner_1")

        # Client-supplied now_utc is rejected by schema (422 extra_forbidden) so clients can never shift policy clock
        clock_spoof = self.client.post(
            "/api/v1/proposals",
            json={
                "proposal_id": "PROP-SPOOF",
                "branch_id": "scn-a-baseline",
                "action_type": "feed_rate_change_inside_envelope",
                "payload": {"unit": "4B"},
                "metrics": {"margin_effect_usd": 100.0},
                "now_utc": "2020-01-01T00:00:00Z",
            },
            headers={"Authorization": f"Bearer {agent_tok}"},
        )
        self.assertEqual(clock_spoof.status_code, 422)

        # Non-numeric dict metric and 400-digit integer overflow metric both return 422 (never 500)
        for bad_val in ({"nested": 1}, 10**400):
            bad_metric = self.client.post(
                "/api/v1/proposals",
                json={
                    "proposal_id": "PROP-BAD-METRIC",
                    "branch_id": "scn-a-baseline",
                    "action_type": "feed_rate_change_inside_envelope",
                    "payload": {"unit": "4B"},
                    "metrics": {"margin_effect_usd": bad_val},
                },
                headers={"Authorization": f"Bearer {agent_tok}"},
            )
            self.assertEqual(bad_metric.status_code, 422)

        # Tier 1 proposal submitted by agent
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
            },
            headers={"Authorization": f"Bearer {agent_tok}"},
        )
        self.assertEqual(p1.status_code, 201, p1.text)
        digest = p1.json()["payload_digest"]

        # Unrelated Planner cannot see, authorize, or execute Shift Supervisor's proposal (nondisclosing UNKNOWN_PROPOSAL)
        planner_list = self.client.get("/api/v1/proposals", headers={"Authorization": f"Bearer {planner_tok}"})
        self.assertEqual(planner_list.status_code, 200)
        self.assertEqual(planner_list.json()["proposals"], [])
        planner_auth = self.client.post(
            "/api/v1/proposals/PROP-HTTP-T1/authorize",
            json={"auth_id": "AUTH-P-DENY", "branch_id": "wrong-branch", "payload_digest": "0" * 64},
            headers={"Authorization": f"Bearer {planner_tok}"},
        )
        self.assertEqual(planner_auth.status_code, 403)
        self.assertEqual(planner_auth.json()["detail"]["reason"], "UNKNOWN_PROPOSAL")
        planner_exec = self.client.post(
            "/api/v1/proposals/PROP-HTTP-T1/execute",
            json={
                "idempotency_key": "EXEC-P-DENY",
                "auth_id": "AUTH-P-DENY",
                "branch_id": "scn-a-baseline",
                "payload": payload,
                "current_source_revision": "rev-1",
            },
            headers={"Authorization": f"Bearer {planner_tok}"},
        )
        self.assertEqual(planner_exec.status_code, 403)
        self.assertEqual(planner_exec.json()["detail"]["reason"], "UNKNOWN_PROPOSAL")

        # Shift Supervisor authorizes on server clock
        ok_auth = self.client.post(
            "/api/v1/proposals/PROP-HTTP-T1/authorize",
            json={"auth_id": "AUTH-SUP-1", "branch_id": "scn-a-baseline", "payload_digest": digest},
            headers={"Authorization": f"Bearer {sup_tok}"},
        )
        self.assertEqual(ok_auth.status_code, 200, ok_auth.text)

        # Proposing agent MUST NOT execute a human-authorized proposal (403)
        agent_exec = self.client.post(
            "/api/v1/proposals/PROP-HTTP-T1/execute",
            json={
                "idempotency_key": "EXEC-AGENT-DENY",
                "auth_id": "AUTH-SUP-1",
                "branch_id": "scn-a-baseline",
                "payload": payload,
                "current_source_revision": "rev-1",
            },
            headers={"Authorization": f"Bearer {agent_tok}"},
        )
        self.assertEqual(agent_exec.status_code, 403)
        self.assertEqual(agent_exec.json()["detail"]["reason"], "AGENT_CANNOT_EXECUTE_HUMAN_AUTHORIZED_PROPOSAL")

        # Shift Supervisor executes cleanly and replay is rejected with 409
        executed = self.client.post(
            "/api/v1/proposals/PROP-HTTP-T1/execute",
            json={
                "idempotency_key": "EXEC-1",
                "auth_id": "AUTH-SUP-1",
                "branch_id": "scn-a-baseline",
                "payload": payload,
                "current_source_revision": "rev-1",
            },
            headers={"Authorization": f"Bearer {sup_tok}"},
        )
        self.assertEqual(executed.status_code, 200, executed.text)
        self.assertEqual(executed.json()["status"], "EXECUTED")

        replay = self.client.post(
            "/api/v1/proposals/PROP-HTTP-T1/execute",
            json={
                "idempotency_key": "EXEC-2-REPLAY",
                "auth_id": "AUTH-SUP-1",
                "branch_id": "scn-a-baseline",
                "payload": payload,
                "current_source_revision": "rev-1",
            },
            headers={"Authorization": f"Bearer {sup_tok}"},
        )
        self.assertEqual(replay.status_code, 409)

        # Server-clock expiry test: advance server clock past Tier 1 30-min expiry -> authorization DENIED
        p2 = self.client.post(
            "/api/v1/proposals",
            json={
                "proposal_id": "PROP-EXPIRE",
                "branch_id": "scn-a-baseline",
                "action_type": "feed_rate_change_inside_envelope",
                "payload": payload,
                "metrics": {"margin_effect_usd": 185000.0, "rate_change_bbl_per_day": 1500.0, "rate_change_pct": 5.0},
                "expected_source_revision": "rev-1",
            },
            headers={"Authorization": f"Bearer {agent_tok}"},
        )
        self.assertEqual(p2.status_code, 201)
        self._now = self._now + timedelta(minutes=31)
        expired_auth = self.client.post(
            "/api/v1/proposals/PROP-EXPIRE/authorize",
            json={"auth_id": "AUTH-EXPIRED", "branch_id": "scn-a-baseline", "payload_digest": p2.json()["payload_digest"]},
            headers={"Authorization": f"Bearer {sup_tok}"},
        )
        self.assertEqual(expired_auth.status_code, 403)
        self.assertEqual(expired_auth.json()["detail"]["reason"], "PROPOSAL_EXPIRED")

    def test_live_advisory_triage(self) -> None:
        headers = {"Authorization": f"Bearer {self._login('planner_1')}"}
        path = "/api/v1/triage"
        criteria = {"hold": "Hold", "inspect": "Inspect"}
        questions = [
            {"id": " lane ", "type": "choice", "question": " Choose a lane ", "criteria": criteria},
            {"id": "urgent", "type": "noul"},
            {"id": "impact", "type": "score", "question": "Rate impact"},
        ]
        payload = {"state": "HCU derate", "questions": questions}
        answers = {
            "lane": {"type": "choice", "choice": "inspect"},
            "urgent": {"type": "noul", "noul": 0.8},
            "impact": {"type": "score", "score": 3},
        }
        transport = mock.Mock(return_value=(200, {"answers": answers}))
        agent = OpenRouterAgentAdapter(api_key="fixture", env={}, env_file=None, http_post=transport)
        self.app.state.workspace_service.live_agent = agent
        response = self.client.post(path, json=payload, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["answers"], answers)
        self.assertEqual(body["decisions"], answers)
        self.assertTrue(body["advisory_only"])
        self.assertFalse(body["authorizes_action"])
        self.assertFalse(body["fallback_used"])
        transport.assert_called_once()
        sent = transport.call_args.args[2]
        self.assertEqual(sent["state"], payload["state"])
        self.assertEqual(sent["questions"], {
            "lane": {"type": "choice", "instructions": "Choose a lane", "criteria": criteria},
            "urgent": {"type": "noul", "instructions": "urgent"},
            "impact": {"type": "score", "instructions": "Rate impact"},
        })
        transport.reset_mock()
        for bad in ([{"id": " ", "type": "score"}], [*questions, {"id": "lane", "type": "score"}],
                    [{"id": "lane", "type": "choice"}]):
            response = self.client.post(path, json=dict(payload, questions=bad), headers=headers)
            self.assertEqual(response.status_code, 422, response.text)
        blocked = self.client.post(path, json=dict(payload, task_kind="policy_authorization"), headers=headers)
        self.assertEqual(blocked.status_code, 403)
        transport.assert_not_called()
        transport.side_effect = [(503, {}), (200, {"choices": [{"message": {"content": json.dumps({"answers": answers})}}]})]
        fallback = self.client.post(path, json=payload, headers=headers)
        self.assertEqual(fallback.status_code, 200, fallback.text)
        self.assertEqual(fallback.json()["answers"], answers)
        self.assertTrue(fallback.json()["fallback_used"])
        self.assertFalse(fallback.json()["authorizes_action"])
        transport.side_effect = [(200, {"answers": {}}), (503, {})]
        self.assertEqual(self.client.post(path, json=payload, headers=headers).status_code, 503)
        transport.side_effect = [(503, {}), (200, {"choices": [{"message": {"content": "{}"}}]})]
        self.assertEqual(self.client.post(path, json=payload, headers=headers).status_code, 503)

    def test_triage_rejects_invalid_questions_in_both_modes(self) -> None:
        headers = {"Authorization": f"Bearer {self._login('planner_1')}"}
        service = self.app.state.workspace_service
        transport = mock.Mock(side_effect=AssertionError("Invalid input reached the provider"))
        adapter = OpenRouterAgentAdapter(api_key="fixture", env={}, env_file=None, http_post=transport)
        for agent in (None, adapter):
            service.live_agent = agent
            for questions in (
                [{"id": " x", "type": "score"}, {"id": "x ", "type": "noul"}],
                [{"id": "x", "type": "choice", "criteria": {" ": "Hold"}}],
            ):
                with self.subTest(live=agent is not None, questions=questions):
                    response = self.client.post("/api/v1/triage", headers=headers,
                                                json={"state": "HCU derate", "questions": questions})
                    self.assertEqual(response.status_code, 422)
            for bad in ([], [{}], [{"id": 1, "type": "score"}], [{"id": "x", "type": "score", "question": 1}]):
                with self.subTest(live=agent is not None, bad=bad), self.assertRaises(ValueError):
                    service.run_advisory_triage(ctx={"user_id": "planner_1"}, state="HCU derate",
                                                task_kind="triage", questions=bad)
        transport.assert_not_called()

    def test_saved_investigation_nondisclosing_ids_channel_grant_and_triage_validation(self) -> None:
        planner_tok = self._login("planner_1")
        sup_tok = self._login("shift_supervisor")

        created = self.client.post(
            "/api/v1/investigations",
            json={
                "investigation_id": "INV-SHARED-ID",
                "request_id": "REQ-001",
                "branch_id": "scn-a-baseline",
                "cutoff_utc": "2026-06-15T10:30:00Z",
                "channel": "workspace",
                "purpose": "operations",
            },
            headers={"Authorization": f"Bearer {planner_tok}"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(created.json()["snapshot"]["reader_as_of"]["status"], "RESOLVED")

        # Another role creating an investigation with the SAME ID succeeds (201) in its own role scope,
        # disclosing NOTHING about Planner's investigation ID!
        sup_created = self.client.post(
            "/api/v1/investigations",
            json={
                "investigation_id": "INV-SHARED-ID",
                "request_id": "REQ-002",
                "branch_id": "scn-a-baseline",
                "cutoff_utc": "2026-06-15T10:30:00Z",
                "channel": "external_api",
                "purpose": "operations",
            },
            headers={"Authorization": f"Bearer {sup_tok}"},
        )
        self.assertEqual(sup_created.status_code, 201, sup_created.text)
        # Non-granted channel ("external_api") must resolve to UNRESOLVED with zero leaked release IDs, nodes, or KPI cards!
        sup_inv = sup_created.json()
        self.assertEqual(sup_inv["snapshot"]["reader_as_of"]["status"], "UNRESOLVED")
        self.assertEqual(sup_inv["pinned_release_ids"], [])
        self.assertIsNone(sup_inv["snapshot"]["graph_package_sha256"])
        self.assertEqual(sup_inv["snapshot"]["potential_exposure_node_ids"], [])
        self.assertEqual(sup_inv["snapshot"]["model_quantified_cards"], [])

        # Duplicate ID within the SAME role cleanly returns 409 without poisoning the SQLite connection
        dup = self.client.post(
            "/api/v1/investigations",
            json={
                "investigation_id": "INV-SHARED-ID",
                "request_id": "REQ-003",
                "branch_id": "scn-a-baseline",
                "cutoff_utc": "2026-06-15T10:30:00Z",
            },
            headers={"Authorization": f"Bearer {planner_tok}"},
        )
        self.assertEqual(dup.status_code, 409)

        # Lifecycle transitions still work cleanly after rollback
        for nxt in ("SAVED", "SUBMITTED_FOR_REVIEW", "CLOSED"):
            tr = self.client.post(
                "/api/v1/investigations/INV-SHARED-ID/transition",
                json={"target_status": nxt},
                headers={"Authorization": f"Bearer {planner_tok}"},
            )
            self.assertEqual(tr.status_code, 200, tr.text)
            self.assertEqual(tr.json()["lifecycle_status"], nxt)
        self.assertEqual(
            self.client.post(
                "/api/v1/investigations/INV-SHARED-ID/transition",
                json={"target_status": "OPEN"},
                headers={"Authorization": f"Bearer {planner_tok}"},
            ).status_code,
            409,
        )

        # Malformed triage question (missing id/type) returns 422 (never 500)
        bad_triage = self.client.post(
            "/api/v1/triage",
            json={"task_kind": "triage", "state": "HCU derate", "questions": [{"question": "Missing id/type"}]},
            headers={"Authorization": f"Bearer {planner_tok}"},
        )
        self.assertEqual(bad_triage.status_code, 422)

        # Policy authorization task rejected with 403
        blocked_triage = self.client.post(
            "/api/v1/triage",
            json={
                "task_kind": "policy_authorization",
                "state": "Approve action",
                "questions": [{"id": "ok", "type": "noul"}],
            },
            headers={"Authorization": f"Bearer {planner_tok}"},
        )
        self.assertEqual(blocked_triage.status_code, 403)


if __name__ == "__main__":
    unittest.main()
