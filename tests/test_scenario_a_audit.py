"""Exercise a local retrospective read, including the original evidence chain and uniform denials."""
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from api.app import create_app
from api.scenario_a_audit import ARCHIVE_DIGEST, ARCHIVE_ID, AuditArchive
from evaluations import r4_r5_owner_closure as closure
from evaluations.scenario_a_audit import verified_archive_reference
from lakehouse.delta.reader_as_of import AccessGrant, DeliveryReceipt
from lakehouse.delta.scenario_a_decision import DECISION
from tests.scenario_a_archive import replay_archived_slice1


TRACE = "/api/v1/audit/scenario-a/dossier"
GRANTED = "2026-12-12T10:29:00Z"
DELIVERED = "2026-12-12T10:29:10Z"
NOW = "2026-12-12T10:29:30Z"


class TestAuditDossier(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        manifest, files, *_ = replay_archived_slice1()
        ref = manifest["observable"]["ece_evidence_dossiers"][0]
        cls.original = files[ref["path"]]

    def setUp(self):
        state = TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.root = Path(state.name)
        self.password = secrets.token_hex(18)
        self.path = self.root / "audit.json"
        self.path.write_bytes(self.original)
        self.grant = AccessGrant("Auditor", "audit", "retrospective", GRANTED, recorded_at_utc=GRANTED)
        self.receipt = DeliveryReceipt(ARCHIVE_ID, "Auditor", "audit", DELIVERED)
        self.binding = AuditArchive(
            "usr-auditor", self.path, (self.grant,), self.receipt, NOW, verified_archive_reference,
        )
        self.client = self.connect(self.binding)
        self.ctx = {"user_id": "usr-auditor", "is_agent": False, "roles": ["Auditor"]}

    def connect(self, binding):
        app = create_app(
            state_dir=self.root, signing_secret=secrets.token_hex(24), fixture_password=self.password,
            clock=lambda: datetime.fromisoformat(NOW.replace("Z", "+00:00")),
            audit_archive=binding, max_logical_cutoff_utc=DECISION,
        )
        return self.enterContext(TestClient(app))

    def auth(self, username, client=None):
        response = (client or self.client).post("/api/v1/login/access-token", data={
            "username": username, "password": self.password,
        })
        self.assertEqual(response.status_code, 200)
        return {"Authorization": "Bearer " + response.json()["access_token"]}

    def denied(self, response):
        self.assertEqual((response.status_code, response.content), (404, b""))
        self.assertIn("no-store", response.headers["cache-control"])

    def test_explicit_audit_time_never_changes_decision_clock(self):
        headers = self.auth("auditor_1")
        for stamp in (DELIVERED, NOW, "2026-12-12T04:29:10-06:00"):
            answer = self.client.get(TRACE, params={"audit_as_of_utc": stamp}, headers=headers)
            self.assertEqual(answer.status_code, 200)
            self.assertEqual(answer.content, self.original)
            self.assertEqual(len(answer.content), 1905)
            self.assertEqual(sha256(answer.content).hexdigest(), ARCHIVE_DIGEST)
            self.assertIn("no-store", answer.headers["cache-control"])
        planner = self.auth("planner_1")
        displayed = self.client.get("/api/v1/workspace/overview", params={"cutoff_utc": NOW}, headers=planner)
        self.assertEqual(displayed.json()["cutoff_utc"], DECISION)
        self.assertIsNone(displayed.json()["backcast"])
        self.assertIsNone(self.client.get("/api/v1/workspace/overview", headers=headers).json()["reader_as_of"]["payload"])

    def test_unauthorized_dates_and_identities_are_indistinguishable(self):
        when = {"audit_as_of_utc": NOW}
        for headers in ({}, {"Authorization": "Bearer bogus"}, {**self.auth("planner_1"), "X-Role": "Auditor"}):
            self.denied(self.client.get(TRACE, params=when, headers=headers))
        auditor = self.auth("auditor_1")
        for query in ({}, {**when, "file": str(self.path)}, {**when, "role": "Auditor"},
                      {"audit_as_of_utc": [GRANTED, NOW]}, {"cutoff_utc": NOW}):
            self.denied(self.client.get(TRACE, params=query, headers=auditor))
        for stamp in (DECISION, "2026-11-29T02:37:39Z", "2026-11-29T02:37:40Z",
                      GRANTED, "2026-12-12T10:29:31Z", "", "now", NOW[:-1], "0001-01-01T00:00:00+03:00"):
            self.denied(self.client.get(TRACE, params={"audit_as_of_utc": stamp}, headers=auditor))
        unconfigured = self.connect(None)
        self.denied(unconfigured.get(TRACE, params=when, headers=self.auth("auditor_1", unconfigured)))

    def test_grant_receipt_and_principal_must_still_match(self):
        config = self.binding
        g = self.grant
        for altered in (
            replace(config, user_id="other"), replace(config, grants=()),
            replace(config, verify_reference=lambda: None),
            replace(config, verify_reference=lambda: (GRANTED, ARCHIVE_DIGEST, 1905)),
            replace(config, verify_reference=lambda: ("2026-11-29T02:37:40Z", "0" * 64, 1905)),
            replace(config, verify_reference=lambda: ("2026-11-29T02:37:40Z", ARCHIVE_DIGEST, 1906)),
            replace(config, receipt=None), replace(config, max_audit_utc=GRANTED),
            replace(config, grants=(replace(g, purpose="operations"),)),
            replace(config, grants=(replace(g, recorded_at_utc=None),)),
            replace(config, grants=(replace(g, recorded_at_utc=NOW),)),
            replace(config, grants=(replace(g, recorded_at_utc=DECISION),)),
            replace(config, grants=(replace(g, valid_until_utc=NOW),)),
            replace(config, grants=(g, replace(g, effect="DENY", recorded_at_utc=NOW))),
            replace(config, grants=(g, replace(g, effect="DENY", recorded_at_utc=None))),
            replace(config, receipt=replace(self.receipt, channel="workspace")),
            replace(config, receipt=replace(self.receipt, recipient_role="Planner")),
            replace(config, receipt=replace(self.receipt, publication_id="SCN-A-P1")),
            replace(config, receipt=replace(self.receipt, delivered_at_utc=DECISION)),
            replace(config, receipt=replace(self.receipt, delivered_at_utc=DELIVERED[:-1] + ".0000001Z")),
            replace(config, grants=(replace(g, recorded_at_utc=DELIVERED[:-1] + ".0000001Z"),)),
            replace(config, grants=(replace(g, valid_from_utc=DELIVERED[:-1] + ".0000001Z"),)),
        ):
            with self.subTest(altered=altered):
                self.assertIsNone(altered.read(self.ctx, DELIVERED, datetime.fromisoformat(NOW.replace("Z", "+00:00"))))

    def test_corruption_or_unavailable_evidence_fails_closed(self):
        headers = self.auth("auditor_1")
        def check():
            self.denied(self.client.get(TRACE, params={"audit_as_of_utc": NOW}, headers=headers))
        broken = self.root / "invalid.json"
        broken.write_bytes(b"{}")
        for attr in ("CLOSURE_OUT_PATH", "WP8B_MANIFEST_PATH", "WP8B_R2_PATH"):
            with patch.object(closure, attr, broken):
                check()
        self.path.write_bytes(self.original.replace(b"EXECUTED", b"REJECTED"))
        self.assertEqual(self.path.stat().st_size, 1905)
        check()
        self.path.write_bytes(self.original + b" ")
        check()
        self.path.unlink()
        check()
