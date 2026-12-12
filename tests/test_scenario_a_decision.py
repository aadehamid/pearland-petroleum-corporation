"""Exercise the 08:16 planner boundary on the authenticated workspace."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from api.app import create_app
from api.evidence_service import DEFAULT_OBSERVABLE_INDEX_PATH
from lakehouse.delta.reader_as_of import AccessGrant, ReleaseEvent, grant_allows
from lakehouse.delta.scenario_a_decision import decision_view, scenario_a_fixture

CUTOFF = "2026-06-15T08:16:00Z"
BRANCH = "scn-a-baseline"


class TestWorkspaceCatalog(unittest.TestCase):
    def test_runtime_has_the_same_observable_index_as_the_planner(self):
        root = Path(__file__).resolve().parents[1]
        runtime = (root / "infra/Dockerfile.workspace").read_text().split(" AS runtime\n", 1)[1]
        catalog = DEFAULT_OBSERVABLE_INDEX_PATH.relative_to(root).as_posix()
        self.assertIn(f"COPY {catalog} ./{catalog}", runtime.splitlines())


class TestDecisionHTTP(unittest.TestCase):
    def setUp(self):
        state = TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.root = Path(state.name)
        self.app = create_app(
            state_dir=self.root,
            signing_secret="only-for-this-local-fixture-test",
            fixture_password="local-test-fixture",
            clock=lambda: datetime(2026, 6, 15, 8, 16, tzinfo=timezone.utc),
            seed_demo_proposal=True,
        )
        self.service = self.app.state.workspace_service
        self.client = self.enterContext(TestClient(self.app))
        self.login("planner_1")

    def login(self, user):
        auth = self.client.post(
            "/api/v1/login/access-token", data={"username": user, "password": "local-test-fixture"}
        )
        self.assertEqual(auth.status_code, 200)
        self.client.headers["Authorization"] = "Bearer " + auth.json()["access_token"]

    def read(self, path="workspace/overview", cutoff=CUTOFF, **query):
        response = self.client.get("/api/v1/" + path, params={"cutoff_utc": cutoff, **query})
        self.assertEqual(response.status_code, 200, path)
        return response

    def test_decision_excludes_other_outputs_and_later_branches(self):
        agent_service = self.service.offline_agent
        with patch.object(agent_service, "run_investigation", wraps=agent_service.run_investigation) as agent:
            with patch("api.workspace_service.solve_planning_lp") as solver:
                data = self.read().json()
                self.assertEqual(data["available_branches"], [BRANCH])
                self.assertEqual(data["reader_as_of"]["publication_id"], "SCN-A-P1")
                self.assertEqual(data["reader_as_of"]["payload"]["max_feed_bbl_per_day"], 30000.0)
                for name in ("selected_lp_run", "physics_bounds", "backcast", "agent_investigation",
                             "infeasible_probe_30001", "branch_deltas"):
                    self.assertIsNone(data[name], name)
                self.assertEqual(data["kpi_decomposition"], [])
                self.assertFalse(any(data["trajectories"].values()))
                graph = self.read("graph/package").json()
                for name in ("nodes", "edges", "model_quantified_cards", "cypher_seed_statements"):
                    self.assertEqual(graph[name], [])
                probe = self.client.post("/api/v1/workspace/probe-feed", json={
                    "cutoff_utc": CUTOFF, "branch_id": BRANCH, "requested_feed_bbl_per_day": 30001.0,
                })
                self.assertEqual(probe.status_code, 200)
                self.assertIsNone(probe.json()["feasible"])
                self.assertIs(probe.json()["bound_feasible"], False)
                self.assertIsNone(probe.json()["badge"])
                solver.assert_not_called()
                agent.assert_not_called()

    def test_scope_mismatch_withholds_source_and_comparison(self):
        for scope in ({"channel": "external"}, {"purpose": "audit"}):
            for cutoff in (CUTOFF, "2026-06-15T10:30:00Z"):
                with self.subTest(scope=scope, cutoff=cutoff):
                    view = self.read(cutoff=cutoff, **scope).json()
                    self.assertIsNone(view["reader_as_of"]["payload"])
                    self.assertIsNone(view["backcast"])
                    graph = self.read("graph/package", cutoff=cutoff, **scope).json()
                    self.assertEqual(graph["nodes"], [])

    def test_concurrent_first_comparison_shares_one_snapshot(self):
        ready = Barrier(4)

        def read_snapshot():
            ready.wait(timeout=10)
            return self.service.snapshot

        with patch("api.workspace_service._compute_scenario_a_snapshot", return_value={}) as compute:
            with ThreadPoolExecutor(max_workers=4) as pool:
                requests = [pool.submit(read_snapshot) for _ in range(4)]
                for request in requests:
                    self.assertIs(request.result(), compute.return_value)
            compute.assert_called_once_with()

    def test_no_borrowed_publication(self):
        for branch in ("scn-a-child-24k", "scn-a-h2cont"):
            with self.subTest(branch=branch):
                self.assertIsNone(self.read(branch_id=branch).json()["reader_as_of"]["payload"])
        self.login("auditor_1")
        self.assertIsNone(self.read().json()["reader_as_of"]["payload"])

    def test_early_requests_cannot_discover_comparison_branches(self):
        # Move the cutoff ahead but keep the server ceiling at the decision.
        self.service.max_logical_cutoff_dt = datetime(2026, 6, 15, 8, 16, tzinfo=timezone.utc)
        for branch in ("scn-a-child-24k", "scn-a-h2cont", "scn-a-child-25k"):
            params = {"branch_id": branch, "cutoff_utc": "2026-06-15T10:30:00Z"}
            with self.subTest(branch=branch, route="overview"):
                view = self.client.get("/api/v1/workspace/overview", params=params)
                self.assertEqual(view.status_code, 200)
                self.assertEqual(view.json()["reader_as_of"]["status"], "UNRESOLVED")
                self.assertEqual(view.json()["available_branches"], [BRANCH])
            with self.subTest(branch=branch, route="graph"):
                graph = self.client.get("/api/v1/graph/package", params=params)
                self.assertEqual(graph.status_code, 200)
                self.assertEqual(graph.json()["nodes"], [])
            with self.subTest(branch=branch, route="probe"):
                probe = self.client.post("/api/v1/workspace/probe-feed", json={
                    **params, "requested_feed_bbl_per_day": 30000,
                })
                self.assertEqual(probe.status_code, 200)
                self.assertIsNone(probe.json()["bound_feasible"])
            with self.subTest(branch=branch, route="save"):
                saved = self.client.post("/api/v1/investigations", json={
                    **params, "investigation_id": branch, "request_id": "REQ",
                })
                self.assertEqual(saved.status_code, 422)
                self.assertEqual(saved.json(), {"detail": "Branch unavailable"})
        self.assertEqual(self.service.inv_conn.execute("SELECT count(*) FROM saved_investigations").fetchone()[0], 0)

    def test_later_transitions_preserve_each_earlier_read_after_reopening(self):
        path = "/api/v1/investigations"
        self.assertEqual(self.client.post(path, json={"investigation_id": "EARLY", "request_id": "R"}).status_code, 201)

        def both(cutoff):
            return [self.read(name, cutoff=cutoff).content for name in ("investigations", "investigations/EARLY")]

        before = both(CUTOFF)
        for minute, status in ((40, "SAVED"), (45, "CLOSED")):
            self.service._clock = lambda: datetime(2026, 6, 15, 8, minute, tzinfo=timezone.utc)
            updated = self.client.post(path + "/EARLY/transition", json={"target_status": status})
            self.assertEqual(updated.status_code, 200)
            self.assertEqual(updated.json()["lifecycle_status"], status)
            if minute == 40:
                middle = both("2026-06-15T08:40:00Z")
                self.assertEqual(json.loads(middle[1])["lifecycle_status"], "SAVED")
        self.assertEqual(self.client.get(path + "/EARLY").json()["lifecycle_status"], "CLOSED")
        self.app = create_app(
            state_dir=self.root, signing_secret="only-for-this-local-fixture-test", fixture_password="local-test-fixture",
        )
        self.client = self.enterContext(TestClient(self.app))
        self.login("planner_1")
        self.assertEqual(both(CUTOFF), before)
        self.assertEqual(both("2026-06-15T08:40:00Z"), middle)
        self.assertEqual(json.loads(both("2026-06-15T08:45:00Z")[1])["lifecycle_status"], "CLOSED")

    def test_a_save_after_decision_time_is_current_work_only(self):
        for ident, when in (("SPLIT", "2026-06-15T08:16:00.000001+00:00"), ("TODAY", "2026-12-12T08:16:00+00:00")):
            self.service._clock = lambda: datetime.fromisoformat(when)
            created = self.client.post("/api/v1/investigations", json={"investigation_id": ident, "request_id": "R"})
            self.assertEqual(created.status_code, 201)
            self.assertEqual(self.client.get("/api/v1/investigations/" + ident).json(), created.json())
            self.assertEqual(self.read("investigations").json(), {"investigations": []})

    def test_shift_handover_is_independent_of_the_later_model(self):
        path = "workspace/evidence/ART-SCNA-01-HANDOVER/preview"
        self.assertEqual(self.client.get("/api/v1/" + path, params={
            "cutoff_utc": "2026-06-15T08:14:59Z",
        }).status_code, 404)
        preview = self.read(path, cutoff="2026-06-15T08:15:00Z").json()
        self.assertEqual(preview["structured_facts"]["observed_derate_cap_bpd"], 30000)
        self.assertEqual(preview["table_rows"][1]["status"], "FEASIBLE_BOUND")
        self.assertIsNone(self.read(cutoff="2026-06-15T08:15:00Z").json()["decision_release"])
        self.assertIsNone(self.read().json()["selected_lp_run"])
        self.assertEqual(self.read(path).json()["table_rows"], preview["table_rows"])

    def test_later_evidence_cannot_change_list_or_search_bytes(self):
        with gzip.open(DEFAULT_OBSERVABLE_INDEX_PATH, "rt") as handle:
            source = json.load(handle)
        def read_with(index):
            service = self.app.state.evidence_service
            service._catalog = None
            service._index_path = self.root / "test.gz"
            with gzip.open(service._index_path, "wt") as handle:
                json.dump(index, handle)
            return [self.read("workspace/evidence", **query).content for query in (
                {}, {"query": "Changed result"}, {"file_format": "plotly_html"},
                {"scenario_id": "SCN-A-T125"},
            )]
        before = read_with(source)
        for key in ("ART-SCNA-09-MEMO", "ART-SCNA-27-BC-PLOTLY"):
            with self.subTest(key=key):
                changed = deepcopy(source)
                doc = next(d for d in changed["documents"] if d["artifact_id"] == key)
                changed["documents"].remove(doc)
                changed["catalog_digest_sha256"] = "1" * 64
                self.assertEqual(before, read_with(changed))
        plan = next(d for d in source["documents"] if d["artifact_id"] == "ART-SCNA-07-PLAN")
        plan["title"] = "Changed result"
        after = read_with(source)
        self.assertEqual(json.loads(after[1])["filtered_count"], 1)
        self.assertNotEqual(json.loads(before[0])["catalog_digest_sha256"],
                            json.loads(after[0])["catalog_digest_sha256"])

    def test_default_uses_issued_input_and_never_runs_or_loads_the_comparison(self):
        first = self.client.get("/api/v1/workspace/overview")
        self.assertEqual(first.content, self.read().content)
        self.assertEqual(first.json()["view"], "DECISION")
        self.assertEqual(first.content, self.read(cutoff="2026-06-15T03:16:00-05:00").content)
        self.service.decision_evidence = scenario_a_fixture(cap=29750.0)
        revised = self.read().json()
        self.assertEqual(revised["reader_as_of"]["payload"]["max_feed_bbl_per_day"], 29750)
        for requested, expected in ((29750, True), (29751, False)):
            probe = self.client.post("/api/v1/workspace/probe-feed", json={"requested_feed_bbl_per_day": requested})
            self.assertIs(probe.json()["bound_feasible"], expected)
            self.assertIsNone(probe.json()["feasible"])
        self.assertEqual(self.read("proposals").json()["proposals"], [])
        self.assertEqual(self.service.gate.list_proposals(), [])
        for attribute in ("snapshot", "graph_fixtures", "offline_agent"):
            self.assertNotIn(attribute, vars(self.service))

    def test_saved_reader_rejects_old_or_later_snapshots_and_honors_ceiling(self):
        def save(name, cutoff):
            answer = self.client.post("/api/v1/investigations", json={
                "investigation_id": name, "request_id": "REQ", "cutoff_utc": cutoff,
            })
            self.assertEqual(answer.status_code, 201)
            return answer.json()

        safe = save("EARLY", CUTOFF)
        self.assertEqual(safe["pinned_release_ids"], ["SCN-A-REL-1", "SCN-A-VIEW-REL-0816"])
        self.assertEqual(safe["snapshot"]["model_quantified_cards"], [])
        self.assertEqual(self.read("investigations/EARLY").json(), safe)
        expected = [self.read(name).content for name in ("investigations", "proposals")]
        later = "2026-06-15T10:30:00Z"
        save("LATER", later)
        self.login("shift_supervisor")
        self.assertTrue(self.read("proposals", cutoff=later).json()["proposals"])
        self.assertEqual(self.read("proposals").json()["proposals"], [])
        self.login("planner_1")
        self.assertEqual(self.read("investigations/LATER", cutoff=later).json()["investigation_id"], "LATER")
        self.service.max_logical_cutoff_dt = datetime(2026, 6, 15, 8, 16, tzinfo=timezone.utc)
        for params in ({}, {"cutoff_utc": later}, {"cutoff_utc": CUTOFF}):
            self.assertEqual([self.client.get("/api/v1/" + name, params=params).content
                              for name in ("investigations", "proposals")], expected)
            self.assertEqual(self.client.get("/api/v1/investigations/LATER", params=params).status_code, 404)
        self.assertEqual(self.client.post("/api/v1/investigations/LATER/transition",
                                          json={"target_status": "SAVED"}).status_code, 404)
        db = self.service.inv_conn
        for column, value in (
            ("snapshot_json", '{"legacy_lp":"after"}'), ("snapshot_sha256", "1"*64),
            ("pinned_release_ids_json", '["SCN-A-REL-1","late"]'), ("reader_user_id", "someone-else"),
            ("purpose", "audit"), ("channel", "export"), ("branch_id", "scn-a-child-24k"),
            ("created_at_utc", later), ("updated_at_utc", later), ("cutoff_utc", "invalid"),
        ):
            with self.subTest(column=column):
                db.execute(f"UPDATE saved_investigations SET {column} = ? WHERE investigation_id = 'EARLY'", (value,))
                self.assertEqual(self.read("investigations").json(), {"investigations": []})
                self.assertEqual(self.client.get("/api/v1/investigations/EARLY").status_code, 404)
                db.rollback()
        self.assertEqual(self.read("investigations/EARLY").json(), safe)
        self.service.decision_evidence = None
        self.assertEqual(self.read("investigations").json(), {"investigations": []})
        for path in ("investigations", "investigations/EARLY", "proposals"):
            self.assertEqual(self.client.get("/api/v1/" + path, params={"cutoff_utc": "invalid"}).status_code, 422)

    def test_both_releases_are_visible_only_for_a_resolved_decision(self):
        early = "2026-06-15T08:15:59Z"
        self.assertIsNone(self.read(cutoff=early).json()["decision_release"])
        availability = self.read().json()["decision_release"]
        self.assertEqual(availability, {
            "publication_id": "SCN-A-VIEW-0816", "release_id": "SCN-A-VIEW-REL-0816",
            "published_at_utc": CUTOFF, "provenance_class": "SCENARIO_ASSUMPTION",
        })
        feed = self.client.post("/api/v1/workspace/probe-feed", json={"requested_feed_bbl_per_day": 30001})
        self.assertEqual(feed.json()["decision_release"], availability)
        self.assertEqual(feed.json()["provenance_class"], "DERIVED")
        saved = self.client.post("/api/v1/investigations", json={"investigation_id": "DEFAULT", "request_id": "D"})
        self.assertEqual(saved.json()["cutoff_utc"], CUTOFF)
        self.assertEqual(saved.json()["snapshot"]["decision_release"], availability)
        self.assertEqual(saved.json()["pinned_release_ids"], ["SCN-A-REL-1", "SCN-A-VIEW-REL-0816"])
        self.login("auditor_1")
        self.assertIsNone(self.read().json()["decision_release"])

    def test_explicit_comparison_keeps_role_and_branch_specific_snapshots(self):
        later = "2026-06-15T10:30:00Z"
        for user, branch in (("shift_supervisor", BRANCH), ("planner_1", "scn-a-h2cont"),
                             ("planner_1", "scn-a-child-24k")):
            with self.subTest(user=user, branch=branch):
                self.login(user)
                self.assertIsNone(self.read(branch_id=branch).json()["reader_as_of"]["payload"])
                view = self.read(cutoff=later, branch_id=branch).json()
                self.assertEqual(view["view"], "FIXED_COMPARISON")
                self.assertEqual(view["reader_as_of"]["status"], "RESOLVED")
                self.assertIsNone(view["decision_release"])
                item = self.client.post("/api/v1/investigations", json={
                    "investigation_id": branch, "request_id": "CMP", "branch_id": branch, "cutoff_utc": later,
                }).json()
                self.assertEqual(item["pinned_release_ids"],
                                 ["SCN-A-REL-1", "LP-" + view["selected_lp_run"]["input_digest"][:12]])
                self.assertEqual(item["snapshot"]["reader_as_of"], view["reader_as_of"])
                self.assertTrue(item["snapshot"]["graph_package_sha256"])

    def test_first_policy_operation_sees_the_demo_without_a_prior_list(self):
        self.login("shift_supervisor")
        self.assertFalse(self.service.gate.list_proposals())
        result = self.client.post("/api/v1/proposals/PROP-SCN-A-01/authorize", json={
            "auth_id": "TEST", "branch_id": BRANCH, "payload_digest": "0" * 64,
        })
        self.assertEqual(result.status_code, 403)
        self.assertEqual(result.json()["detail"]["status"], "DENIED")
        self.assertEqual(result.json()["detail"]["reason"], "PAYLOAD_DIGEST_MISMATCH")
        self.assertEqual([row["proposal_id"] for row in self.service.gate.list_proposals()], ["PROP-SCN-A-01"])
        self.assertFalse(self.read("proposals").json()["proposals"])

    def test_explicit_workflow_cutoff_and_ceiling_exclude_later_writes(self):
        # The server ceiling is noon. Setting it does not backdate a current save.
        self.service._clock = lambda: datetime(2026, 6, 15, 12, 1, tzinfo=timezone.utc)
        self.login("shift_supervisor")
        saved = self.client.post("/api/v1/investigations", json={
            "investigation_id": "TODAY", "request_id": "R", "cutoff_utc": "2026-06-15T10:30:00Z",
        })
        self.assertEqual(saved.status_code, 201)
        for when in ("2026-06-15T10:30:00Z", "2026-06-15T14:00:00Z"):
            with self.subTest(when=when, route="proposals"):
                self.assertEqual(self.read("proposals", cutoff=when).json()["proposals"], [])
            with self.subTest(when=when, route="list"):
                self.assertEqual(self.read("investigations", cutoff=when).json()["investigations"], [])
            with self.subTest(when=when, route="record"):
                result = self.client.get("/api/v1/investigations/TODAY", params={"cutoff_utc": when})
                self.assertEqual(result.status_code, 404)
        self.assertTrue(self.client.get("/api/v1/proposals").json()["proposals"])
        self.assertEqual(self.client.get("/api/v1/investigations/TODAY").json(), saved.json())

    def test_comparison_history_orders_proposal_authorization_receipt_and_saved_versions(self):
        def at(minute):
            self.service._clock = lambda: datetime(2026, 6, 15, 10, minute, tzinfo=timezone.utc)

        at(30)
        self.login("shift_supervisor")
        proposal = self.client.get("/api/v1/proposals").json()["proposals"][0]
        self.assertEqual(proposal["proposal_id"], "PROP-SCN-A-01")
        created = self.client.post("/api/v1/investigations", json={
            "investigation_id": "COMPARISON", "request_id": "REQ", "cutoff_utc": "2026-06-15T10:30:00Z",
        })
        self.assertEqual(created.status_code, 201)
        at(31)
        approved = self.client.post("/api/v1/proposals/PROP-SCN-A-01/authorize", json={
            "auth_id": "AT-31", "branch_id": BRANCH, "payload_digest": proposal["payload_digest"],
        })
        self.assertEqual(approved.status_code, 200)
        at(32)
        receipt = self.client.post("/api/v1/proposals/PROP-SCN-A-01/execute", json={
            "auth_id": "AT-31", "idempotency_key": "AT-32", "branch_id": BRANCH,
            "payload": proposal["payload"], "current_source_revision": "rev-1",
        })
        self.assertEqual(receipt.status_code, 200)
        at(33)
        transition = self.client.post("/api/v1/investigations/COMPARISON/transition", json={"target_status": "SAVED"})
        self.assertEqual(transition.status_code, 200)
        for minute in range(30, 34):
            cutoff = f"2026-06-15T10:{minute}:00Z"
            with self.subTest(minute=minute, route="policy"):
                data = self.read("proposals", cutoff=cutoff).json()
                self.assertEqual([len(data[k]) for k in ("proposals", "authorizations", "receipts")],
                                 [1, int(minute >= 31), int(minute >= 32)])
            with self.subTest(minute=minute, route="investigation"):
                before = created if minute < 33 else transition
                self.assertEqual(self.read("investigations/COMPARISON", cutoff=cutoff).content, before.content)

    def test_policy_events_keep_the_server_fraction_of_a_second(self):
        self.login("shift_supervisor")
        start = datetime(2026, 6, 15, 10, 30, tzinfo=timezone.utc)
        clock = start + timedelta(microseconds=1)
        self.service._clock = lambda: clock
        demo = self.client.get("/api/v1/proposals").json()["proposals"][0]
        clock += timedelta(microseconds=1)
        self.assertEqual(self.client.post("/api/v1/proposals/PROP-SCN-A-01/authorize", json={
            "auth_id": "AUTH", "branch_id": BRANCH, "payload_digest": demo["payload_digest"],
        }).status_code, 200)
        clock += timedelta(microseconds=1)
        self.assertEqual(self.client.post("/api/v1/proposals/PROP-SCN-A-01/execute", json={
            "auth_id": "AUTH", "idempotency_key": "RECEIPT", "branch_id": BRANCH,
            "payload": demo["payload"], "current_source_revision": "rev-1",
        }).status_code, 200)
        for offset in range(4):
            with self.subTest(microseconds=offset):
                at = (start + timedelta(microseconds=offset)).isoformat()
                data = self.read("proposals", cutoff=at).json()
                self.assertEqual([len(data[k]) for k in ("proposals", "authorizations", "receipts")],
                                 [int(offset >= position) for position in (1, 2, 3)])

    def test_old_and_new_policy_times_sort_together_and_preserve_the_hour_limit(self):
        gate = self.service.gate
        start = datetime(2026, 6, 15, 10, 30, tzinfo=timezone.utc)
        for name, when in (("Z", start), ("A", start + timedelta(microseconds=5))):
            proposal = gate.submit_proposal(
                proposal_id=name, branch_id=BRANCH, action_type="raise_alert", proposer_id="fixture",
                proposer_is_agent=True, payload={"alert": name}, metrics={}, now_utc=when,
                expected_source_revision="rev-1",
            )
            self.assertEqual(proposal["authority_class"], "AUTO_EXECUTE")
            receipt = gate.execute_authorized_action(
                idempotency_key=name, proposal_id=name, auth_id=None, branch_id=BRANCH, payload={"alert": name},
                now_utc=when, current_source_revision="rev-1",
            )
            self.assertEqual(receipt["status"], "EXECUTED")
        for branch in (None, BRANCH):
            self.assertEqual([p["proposal_id"] for p in gate.list_proposals(branch)], ["Z", "A"])
            self.assertEqual([r["idempotency_key"] for r in gate.list_receipts(branch)], ["Z", "A"])
        self.assertEqual(gate._auto_execute_count_last_hour("fixture", start + timedelta(hours=1)), 2)
        self.assertEqual(gate._auto_execute_count_last_hour("fixture", start + timedelta(hours=1, seconds=1)), 0)

    def test_later_state_changes_cannot_affect_decision_bytes(self):
        paths = ("workspace/overview", "graph/package", "proposals", "investigations")
        before = [self.read(path).content for path in paths]
        demo = self.service.snapshot
        demo["backcast"]["lp_calibration_effect_usd_per_day"] = 1234567.0
        demo["lp_runs"][BRANCH]["input_digest"] = "1" * 64
        demo["trajectories"]["scn-a-child-24k"][0]["hcu_feed_bbl_per_day"] = 999
        demo["physics_bounds"]["scn_a_t125"]["max_feed_bbl_per_day"] = 29750
        self.assertEqual(before, [self.read(path).content for path in paths])


class TestIssuedDecision(unittest.TestCase):
    def setUp(self):
        self.issue = scenario_a_fixture()
        self.params = dict(branch_id=BRANCH, reader_role="Planner", cutoff_utc=CUTOFF)

    def read(self, evidence, **overrides):
        return decision_view(evidence, **{**self.params, **overrides})

    def test_shared_reader_honors_undated_denials_only_in_their_own_scope(self):
        at = datetime(2026, 6, 15, 10, 0, tzinfo=timezone.utc)
        allow = AccessGrant("PLANNER", "portal", "operations", CUTOFF, recorded_at_utc=CUTOFF)
        denial = replace(allow, effect="DENY", recorded_at_utc=None)
        for rule, expected in (
            (denial, False), (replace(denial, role="OPERATOR"), True),
            (replace(denial, channel="external"), True), (replace(denial, purpose="audit"), True),
        ):
            self.assertEqual(grant_allows([allow, rule], "PLANNER", "portal", "operations", at), expected)

    def test_boundary_scope_and_retraction(self):
        issue = self.issue
        for time in ("08:15:00", "08:15:29", "08:15:30", "08:15:45", "08:15:59.999999", "08:16:00"):
            cutoff = "2026-06-15T" + time + "Z"
            for scope in ({}, {"branch_id": "scn-a-child-24k"}, {"reader_role": "Auditor"},
                          {"purpose": "audit"}, {"channel": "portal"}):
                with self.subTest(cutoff=cutoff, scope=scope):
                    answer = self.read(issue, cutoff_utc=cutoff, **scope)
                    if not scope and cutoff == CUTOFF:
                        self.assertEqual(answer["publication_id"], "SCN-A-P1")
                    else:
                        self.assertEqual(answer, self.read(None, cutoff_utc=cutoff, **scope))
        later = "2026-06-15T08:40:00Z"
        for event in issue.release_events:
            retract = ReleaseEvent(event.release_id, "RETRACTED", later, later, later)
            revoked = replace(issue, release_events=(*issue.release_events, retract))
            self.assertEqual(self.read(revoked), self.read(issue))
            self.assertEqual(self.read(revoked, cutoff_utc=later), self.read(None, cutoff_utc=later))

    def test_reusing_a_publication_id_cannot_revive_a_retracted_release(self):
        issue = self.issue
        for record, event in zip(issue.publications, issue.release_events):
            with self.subTest(publication=record.publication_id):
                alias = replace(record, release_id="DIFFERENT")
                revoked = replace(event, status="RETRACTED")
                alternate = replace(event, release_id=alias.release_id)
                changed = replace(
                    issue, publications=(*issue.publications, alias),
                    release_events=(*issue.release_events, revoked, alternate),
                )
                self.assertEqual(self.read(changed), self.read(None))

    def test_each_issue_needs_its_own_complete_support(self):
        issue = self.issue
        absent = self.read(None)
        grant, = issue.grants
        late = "2026-06-15T08:16:01Z"
        for grants in ((), (replace(grant, recorded_at_utc=None),), (replace(grant, recorded_at_utc=late),),
                       (replace(grant, valid_until_utc=CUTOFF),), (grant, replace(grant, effect="DENY")),
                       (grant, replace(grant, effect="DENY", recorded_at_utc=None))):
            self.assertEqual(self.read(replace(issue, grants=grants)), absent)
        for field, changes in (
            ("publications", [{"effective_at_utc": late}, {"effective_end_utc": CUTOFF},
                              {"recorded_at_utc": late}, {"published_at_utc": late}, {"payload": {}},
                              {"release_id": "unknown"}, {"allowed_roles": ("Auditor",)}]),
            ("release_events", [{"authorized_at_utc": late}, {"delivered_at_utc": late},
                                {"published_at_utc": late}, {"status": "RETRACTED"}]),
            ("receipts", [{"delivered_at_utc": late}, {"channel": "other"}, {"recipient_role": "Agent"}]),
        ):
            for i in (0, 1):
                items = getattr(issue, field)
                self.assertEqual(self.read(replace(issue, **{field: (items[1-i],)})), absent)
                for patch_fields in changes:
                    with self.subTest(field=field, record=i, change=patch_fields):
                        broken = list(items)
                        broken[i] = replace(broken[i], **patch_fields)
                        self.assertEqual(self.read(replace(issue, **{field: tuple(broken)})), absent)
        for bad in (None, True, -1, float("inf"), float("nan"), "30000"):
            self.assertEqual(self.read(scenario_a_fixture(cap=bad)), absent)
        duplicate = replace(issue, publications=issue.publications + issue.publications)
        self.assertEqual(self.read(duplicate), absent)
