"""PO-10 execution, replay and rollback against independent local policy stores."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier

from policy.engine import PolicyGateService


THRESHOLDS = Path(__file__).resolve().parents[1] / "schemas" / "policy_thresholds.yaml"
CREATED = datetime(2026, 6, 15, 8, 40, tzinfo=timezone.utc)
APPROVED = CREATED + timedelta(minutes=1)
EXPIRES = CREATED + timedelta(minutes=30)
TICK = timedelta(microseconds=1)
PAYLOAD = dict(unit="4B", units="bbl/day", baseline_feed_bbl_per_day=30000.0,
               feed_bbl_per_day=28500.0, rate_change_bbl_per_day=1500.0, rate_change_pct=5.0)


class TestAuthorizedEffects(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(tmp) / "policy.db"
        self.gate = self.enterContext(closing(PolicyGateService(THRESHOLDS, self.db)))
        self.scope = dict(proposal_id="PROPOSAL", branch_id="baseline")
        self.proposal = self.gate.submit_proposal(
            **self.scope, action_type="feed_rate_change_inside_envelope",
            proposer_id="agent", proposer_is_agent=True, payload=PAYLOAD,
            metrics={"margin_effect_usd": 185000.0, "rate_change_bbl_per_day": 1500.0, "rate_change_pct": 5.0},
            now_utc=CREATED, expected_source_revision="rev-42",
        )
        self.assertEqual(self.proposal["authority_class"], "REQUIRE_APPROVAL")
        self.assertEqual(self.authorize(APPROVED, "A")["status"], "AUTHORIZED")
        self.request = dict(**self.scope, idempotency_key="K", auth_id="A", payload=PAYLOAD,
                            now_utc=APPROVED, current_source_revision="rev-42")

    def authorize(self, when, auth_id):
        return self.gate.authorize_proposal(
            **self.scope, auth_id=auth_id, approver_id="supervisor", approver_role="Shift Supervisor",
            approver_is_agent=False, payload_digest=self.proposal["payload_digest"], now_utc=when,
        )

    def execute(self, **changes):
        return self.gate.execute_authorized_action(**{**self.request, **changes})

    def assert_denied(self, result):
        self.assertEqual(result["status"], "DENIED")
        self.assertEqual(set(result), {"status", "reason"})

    def assert_counts(self, expected):
        self.assertEqual(len(self.gate.list_receipts()), expected)
        effects = self.gate.conn.execute("SELECT * FROM action_effects").fetchall()
        self.assertEqual(len(effects), expected)
        if expected:
            self.assertEqual(effects[0]["idempotency_key"], "K")
            self.assertEqual(effects[0]["executor_id"], "supervisor")
            self.assertEqual(json.loads(effects[0]["payload_json"]), PAYLOAD)

    def test_creation_and_approval_lower_bounds_and_exclusive_expiry(self):
        self.assert_denied(self.authorize(CREATED - TICK, "EARLY"))
        self.assert_denied(self.authorize(EXPIRES, "LATE"))
        self.assert_denied(self.execute(now_utc=APPROVED - TICK))
        self.assert_denied(self.execute(now_utc=EXPIRES))
        self.assert_denied(self.execute(now_utc=EXPIRES + TICK))
        self.assert_counts(0)
        self.assertEqual(self.execute()["status"], "EXECUTED")
        self.assertEqual(self.execute(now_utc=EXPIRES - TICK)["status"], "IDEMPOTENT_REPLAY")
        self.assert_counts(1)

    def check_earlier_cutoff(self, update):
        # The normal grant copies the proposal expiry. Shorten just one window.
        cutoff = APPROVED + timedelta(minutes=1)
        self.assertLess(cutoff, EXPIRES)
        with self.gate.conn:
            self.assertEqual(self.gate.conn.execute(update, (cutoff.isoformat(),)).rowcount, 1)
        denied = {"status": "DENIED", "reason": "AUTHORIZATION_EXPIRED"}
        self.assertEqual(self.execute(now_utc=cutoff), denied)
        self.assert_counts(0)
        self.assertEqual(self.execute(now_utc=cutoff - TICK)["status"], "EXECUTED")
        self.assertEqual(self.execute(now_utc=cutoff - TICK)["status"], "IDEMPOTENT_REPLAY")
        self.assertEqual(self.execute(now_utc=cutoff), denied)
        self.assert_counts(1)

    def test_expiring_proposal_blocks_a_longer_grant(self):
        self.check_earlier_cutoff("UPDATE action_proposals SET expires_at_utc = ? WHERE proposal_id = 'PROPOSAL'")

    def test_expiring_grant_blocks_a_longer_proposal(self):
        self.check_earlier_cutoff("UPDATE action_authorizations SET expires_at_utc = ? WHERE auth_id = 'A'")

    def test_stored_payload_must_match_the_request_even_with_the_original_digest(self):
        # The request and both stored digests agree. Only the proposal body changed.
        with self.gate.conn:
            self.gate.conn.execute(
                "UPDATE action_proposals SET payload_json = ? WHERE proposal_id = 'PROPOSAL'",
                (json.dumps({**PAYLOAD, "feed_bbl_per_day": 27000}),),
            )
        row = self.gate.conn.execute("SELECT payload_digest FROM action_proposals").fetchone()
        self.assertEqual(row["payload_digest"], self.proposal["payload_digest"])
        self.assertEqual(self.execute(), {"status": "DENIED", "reason": "MUTATED_PAYLOAD_REJECTED"})
        self.assert_counts(0)

    def test_first_execution_is_allowed_at_the_last_tick(self):
        self.assertEqual(self.execute(now_utc=EXPIRES - TICK)["status"], "EXECUTED")
        self.assert_denied(self.execute(now_utc=APPROVED))
        self.assert_counts(1)

    def test_replay_revalidates_all_fields_including_a_second_valid_approval(self):
        self.assertEqual(self.authorize(APPROVED, "A2")["status"], "AUTHORIZED")
        self.assertEqual(self.execute()["status"], "EXECUTED")
        for changes in (
            {"branch_id": "other"}, {"current_source_revision": "rev-43"}, {"current_source_revision": None},
            {"auth_id": "other"}, {"auth_id": "A2"}, {"auth_id": None}, {"proposal_id": "other"},
            {"payload": dict(PAYLOAD, unit="4A")}, {"payload": dict(PAYLOAD, units="bbl/h")},
            {"payload": dict(PAYLOAD, feed_bbl_per_day=28000)}, {"now_utc": APPROVED - TICK},
            {"now_utc": EXPIRES}, {"now_utc": EXPIRES + TICK}, {"idempotency_key": "other"},
        ):
            with self.subTest(changes=changes):
                self.assert_denied(self.execute(**changes))
        self.assertEqual(self.execute()["status"], "IDEMPOTENT_REPLAY")
        self.assert_counts(1)

    def test_authority_is_rechecked_under_current_limits(self):
        self.assertEqual(self.execute()["status"], "EXECUTED")
        limits = self.gate.thresholds["authority_classes"]["REQUIRE_APPROVAL_TIER_1"]["limits"]
        limits["max_rate_change_pct"] = 1
        self.assert_denied(self.execute())
        self.assert_counts(1)

    def test_automatic_replay_cannot_change_the_acting_principal(self):
        self.gate.submit_proposal(
            proposal_id="AUTO", branch_id="B", action_type="raise_alert", proposer_id="agent",
            proposer_is_agent=True, payload={}, metrics={}, now_utc=CREATED, expected_source_revision="rev-1",
        )
        args = dict(proposal_id="AUTO", idempotency_key="auto", auth_id=None, branch_id="B",
                    current_source_revision="rev-1", payload={}, now_utc=CREATED)
        owner = dict(user_id="agent", roles=[], is_agent=True)
        delegate = dict(user_id="other", roles=["VP Supply and Operations"], is_agent=False)
        self.assertEqual(self.execute(**args, refresh_session=lambda: owner)["status"], "EXECUTED")
        self.assert_denied(self.execute(**args, refresh_session=lambda: delegate))
        self.assert_denied(self.execute(**args, refresh_session=lambda: None))
        self.assertEqual(self.execute(**args, refresh_session=lambda: owner)["status"], "IDEMPOTENT_REPLAY")
        self.assertEqual(len(self.gate.list_receipts()), 1)

    def test_alert_escalated_at_quota_still_requires_and_accepts_its_supervisor(self):
        def alert(n, when):
            return self.gate.submit_proposal(
                proposal_id=f"alert-{n}", branch_id="B", action_type="raise_alert", proposer_id="agent",
                proposer_is_agent=True, payload={"alert": n}, metrics={}, now_utc=when, expected_source_revision="r",
            )

        def deliver(n, when, auth=None):
            return self.gate.execute_authorized_action(
                proposal_id=f"alert-{n}", branch_id="B", idempotency_key=str(n), auth_id=auth,
                payload={"alert": n}, now_utc=when, current_source_revision="r",
            )

        limits = self.gate.thresholds["authority_classes"]["AUTO_EXECUTE"]["limits"]
        maximum = limits["max_executions_per_agent_per_logical_hour"]
        for n in range(maximum):
            self.assertEqual(alert(n, CREATED)["authority_class"], "AUTO_EXECUTE")
            self.assertEqual(deliver(n, CREATED)["status"], "EXECUTED")
        self.assertEqual(deliver(0, CREATED)["status"], "IDEMPOTENT_REPLAY")
        when = CREATED + timedelta(minutes=59)
        proposal = alert(maximum, when)
        self.assertTrue(proposal["rate_limit_escalated"])
        self.assert_denied(deliver(maximum, when))
        result = self.gate.authorize_proposal(
            proposal_id=proposal["proposal_id"], branch_id="B", auth_id="supervised",
            approver_id="supervisor", approver_role="Shift Supervisor", approver_is_agent=False,
            payload_digest=proposal["payload_digest"], now_utc=when,
        )
        self.assertEqual(result["status"], "AUTHORIZED")
        self.assertEqual(deliver(maximum, when, "supervised")["status"], "EXECUTED")
        # The hourly counter rolls over before the approval expires.
        later = when + timedelta(minutes=2)
        self.assert_denied(deliver(maximum, later))
        self.assertEqual(deliver(maximum, later, "supervised")["status"], "IDEMPOTENT_REPLAY")
        self.assertEqual(len(self.gate.list_receipts()), maximum + 1)

    def test_independent_connections_race_then_reopen(self):
        start = Barrier(2)

        def attempt(_):
            with closing(PolicyGateService(THRESHOLDS, self.db)) as gate:
                start.wait(timeout=10)
                return gate.execute_authorized_action(**self.request)["status"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, range(2)))
        self.assertCountEqual(results, ["EXECUTED", "IDEMPOTENT_REPLAY"])
        with closing(PolicyGateService(THRESHOLDS, self.db)) as gate:
            self.assertEqual(gate.execute_authorized_action(**self.request)["status"], "IDEMPOTENT_REPLAY")
        self.assert_counts(1)

    def test_receipt_and_effect_roll_back_together(self):
        for table in ("action_receipts", "action_effects"):
            with self.subTest(table=table):
                self.gate.conn.execute(
                    f"CREATE TRIGGER fail_insert BEFORE INSERT ON {table} BEGIN SELECT RAISE(ABORT, 'fault'); END"
                )
                with self.assertRaisesRegex(sqlite3.IntegrityError, "fault"):
                    self.execute()
                self.assert_counts(0)
                self.gate.conn.execute("DROP TRIGGER fail_insert")
        self.assertEqual(self.execute()["status"], "EXECUTED")
        self.assert_counts(1)

    def test_replay_requires_matching_durable_effect(self):
        self.assertEqual(self.execute()["status"], "EXECUTED")
        self.gate.conn.execute("UPDATE action_effects SET executor_id = 'someone-else'")
        self.assert_denied(self.execute())
        self.gate.conn.execute("DELETE FROM action_effects")
        self.assert_denied(self.execute())
        self.assertEqual(len(self.gate.list_receipts()), 1)

    def test_require_utc_returns_the_exact_utc_instant_or_rejects(self):
        from datetime import datetime, timedelta, timezone
        from zoneinfo import ZoneInfo
        from lakehouse.delta.reader_as_of import require_utc

        chi = ZoneInfo("America/Chicago")
        utc = datetime(2026, 6, 15, 13, 40, 0, 123456, tzinfo=timezone.utc)
        for same_instant in (
            utc,
            datetime(2026, 6, 15, 8, 40, 0, 123456, tzinfo=chi),  # CDT, UTC-5
            datetime(2026, 6, 15, 15, 40, 0, 123456, tzinfo=timezone(timedelta(hours=2))),
        ):
            with self.subTest(value=same_instant.isoformat()):
                result = require_utc(same_instant)
                self.assertEqual(result, utc)
                self.assertEqual(result.utcoffset(), timedelta(0))
                self.assertEqual(result.replace(tzinfo=None), utc.replace(tzinfo=None))
        # CST, UTC-6: 30 minutes after the fall-back overlap ends at 02:00.
        self.assertEqual(
            require_utc(datetime(2025, 11, 2, 2, 30, tzinfo=chi)).replace(tzinfo=None),
            datetime(2025, 11, 2, 8, 30),
        )
        for msg, bad in (
            ("datetime must be timezone-aware", datetime(2026, 6, 15, 8, 40)),
            ("nonexistent DST datetime \\(spring-forward gap\\) is rejected", datetime(2026, 3, 8, 2, 30, tzinfo=chi)),
            ("ambiguous DST datetime \\(fold != 0\\) is rejected", datetime(2025, 11, 2, 1, 30, fold=1, tzinfo=chi)),
            ("ambiguous DST datetime \\(fall-back overlap\\) is rejected", datetime(2025, 11, 2, 1, 30, fold=0, tzinfo=chi)),
        ):
            with self.subTest(case=msg):
                with self.assertRaisesRegex(ValueError, f"^{msg}$"):
                    require_utc(bad)

    def test_dst_and_naive_datetime_guards_across_policy_entrypoints(self):
        from datetime import datetime, timedelta, timezone
        from zoneinfo import ZoneInfo
        from policy.engine import _event_time

        chi = ZoneInfo("America/Chicago")
        self.assertEqual(
            _event_time(datetime(2026, 6, 15, 8, 40, tzinfo=timezone.utc)),
            "2026-06-15T08:40:00Z",
        )
        # Fixed numeric offset is unambiguous even during fall-back hours
        self.assertEqual(
            _event_time(datetime(2025, 11, 2, 1, 30, tzinfo=timezone(timedelta(hours=-6)))),
            "2025-11-02T07:30:00Z",
        )
        bad_dts = (
            ("timezone-aware", datetime(2026, 6, 15, 8, 40)),
            ("spring-forward", datetime(2026, 3, 8, 2, 30, tzinfo=chi)),
            ("fold != 0", datetime(2025, 11, 2, 1, 30, fold=1, tzinfo=chi)),
            ("fall-back overlap", datetime(2025, 11, 2, 1, 30, fold=0, tzinfo=chi)),
        )
        for msg, bad in bad_dts:
            with self.subTest(case=msg):
                with self.assertRaisesRegex(ValueError, msg):
                    _event_time(bad)
                with self.assertRaisesRegex(ValueError, msg):
                    self.gate.classify_proposal(
                        "spot_purchase_or_sale",
                        {"margin_effect_usd": 100.0},
                        {},
                        now_utc=bad,
                    )
                with self.assertRaisesRegex(ValueError, msg):
                    self.gate.submit_proposal(
                        proposal_id="P-BAD-DT",
                        decision_id="D-BAD-DT",
                        branch_id="b-1",
                        action_type="in_refinery_tank_transfer",
                        proposer_id="agent-1",
                        proposer_is_agent=True,
                        payload={"volume_bbl_60f": 100.0},
                        metrics={"margin_effect_usd": 100.0, "volume_bbl_60f": 100.0},
                        expected_source_revision="rev-1",
                        now_utc=bad,
                    )
        # Valid Tier 2 (240 min = 4 h) local ZoneInfo proposals crossing DST use UTC elapsed timedelta
        fall_before = datetime(2025, 11, 2, 0, 45, tzinfo=chi)  # 05:45Z -> 09:45Z (not wall-clock 10:45Z)
        sub_fall = self.gate.submit_proposal(
            proposal_id="P-DST-FALL",
            decision_id="D-DST-FALL",
            branch_id="b-1",
            action_type="inter_terminal_transfer",
            proposer_id="agent-1",
            proposer_is_agent=True,
            payload={"volume_bbl_60f": 100.0},
            metrics={"margin_effect_usd": 100.0, "volume_bbl_60f": 100.0},
            expected_source_revision="rev-1",
            now_utc=fall_before,
        )
        self.assertEqual(sub_fall["tier"], 2)
        self.assertEqual(sub_fall["expires_at_utc"], "2025-11-02T09:45:00Z")
        spring_before = datetime(2026, 3, 8, 1, 45, tzinfo=chi)  # 07:45Z -> 11:45Z (not wall-clock 10:45Z)
        sub_spring = self.gate.submit_proposal(
            proposal_id="P-DST-SPRING",
            decision_id="D-DST-SPRING",
            branch_id="b-1",
            action_type="inter_terminal_transfer",
            proposer_id="agent-1",
            proposer_is_agent=True,
            payload={"volume_bbl_60f": 100.0},
            metrics={"margin_effect_usd": 100.0, "volume_bbl_60f": 100.0},
            expected_source_revision="rev-1",
            now_utc=spring_before,
        )
        self.assertEqual(sub_spring["tier"], 2)
        self.assertEqual(sub_spring["expires_at_utc"], "2026-03-08T11:45:00Z")
        # In-window bad DST/naive datetimes fail closed before AUTHORIZED or IDEMPOTENT_REPLAY
        for pid, sub, approved_at, bad_cases in (
            (
                "P-DST-FALL",
                sub_fall,
                datetime(2025, 11, 2, 5, 46, tzinfo=timezone.utc),
                (
                    ("fold != 0", datetime(2025, 11, 2, 1, 30, fold=1, tzinfo=chi)),
                    ("fall-back overlap", datetime(2025, 11, 2, 1, 30, fold=0, tzinfo=chi)),
                ),
            ),
            (
                "P-DST-SPRING",
                sub_spring,
                datetime(2026, 3, 8, 7, 46, tzinfo=timezone.utc),
                (("spring-forward", datetime(2026, 3, 8, 2, 30, tzinfo=chi)),),
            ),
        ):
            self.gate.authorize_proposal(
                proposal_id=pid,
                branch_id="b-1",
                auth_id=f"A-{pid}",
                approver_id="commercial",
                approver_role="Commercial Manager",
                approver_is_agent=False,
                payload_digest=sub["payload_digest"],
                now_utc=approved_at,
            )
            self.gate.execute_authorized_action(
                proposal_id=pid,
                branch_id="b-1",
                auth_id=f"A-{pid}",
                idempotency_key=f"K-{pid}",
                payload={"volume_bbl_60f": 100.0},
                current_source_revision="rev-1",
                now_utc=approved_at,
            )
            for msg, bad in bad_cases:
                with self.subTest(in_window=pid, case=msg):
                    with self.assertRaisesRegex(ValueError, msg):
                        self.gate.authorize_proposal(
                            proposal_id=pid,
                            branch_id="b-1",
                            auth_id=f"A-{pid}-BAD",
                            approver_id="commercial",
                            approver_role="Commercial Manager",
                            approver_is_agent=False,
                            payload_digest=sub["payload_digest"],
                            now_utc=bad,
                        )
                    with self.assertRaisesRegex(ValueError, msg):
                        self.gate.execute_authorized_action(
                            proposal_id=pid,
                            branch_id="b-1",
                            auth_id=f"A-{pid}",
                            idempotency_key=f"K-{pid}",
                            payload={"volume_bbl_60f": 100.0},
                            current_source_revision="rev-1",
                            now_utc=bad,
                        )
        # In-window naive datetime on self.proposal fails closed before AUTHORIZED / IDEMPOTENT_REPLAY
        self.assertEqual(self.execute()["status"], "EXECUTED")
        in_window_naive = datetime(2026, 6, 15, 8, 45)
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            self.authorize(in_window_naive, "A-NAIVE")
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            self.execute(now_utc=in_window_naive)
        # _auto_execute_count_last_hour uses UTC elapsed 1 h window across spring-forward and fall-back
        for rid, agent, executed_at in (
            ("AE-SPRING", "ae-spring", "2026-03-08T07:30:00.000000Z"),  # 01:30 CST
            ("AE-FALL", "ae-fall", "2025-11-02T06:30:00.000000Z"),  # 01:30 CDT
        ):
            self.gate.conn.execute(
                """
                INSERT INTO action_receipts (
                    idempotency_key, proposal_id, auth_id, branch_id, proposer_id,
                    authority_class, payload_digest, source_revision, execution_status, executed_at_utc
                ) VALUES (?, ?, NULL, 'b-1', ?, 'AUTO_EXECUTE', 'd', 'r', 'AUTO_EXECUTED', ?)
                """,
                (rid, rid, agent, executed_at),
            )
        # 03:15 CDT = 08:15Z is 45 min after 07:30Z (must count = 1; broken wall-clock would look back to 02:15 gap)
        self.assertEqual(self.gate._auto_execute_count_last_hour("ae-spring", datetime(2026, 3, 8, 3, 15, tzinfo=chi)), 1)
        # 02:15 CST = 08:15Z is 105 min after 06:30Z (must count = 0; broken wall-clock would fail on 01:15 overlap)
        self.assertEqual(self.gate._auto_execute_count_last_hour("ae-fall", datetime(2025, 11, 2, 2, 15, tzinfo=chi)), 0)
        for msg, bad in bad_dts:
            with self.subTest(rate_window=msg):
                with self.assertRaisesRegex(ValueError, msg):
                    self.gate._auto_execute_count_last_hour("ae-fall", bad)
