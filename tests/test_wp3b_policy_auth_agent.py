#!/usr/bin/env python3
"""ENG-V08b and PO-10 Security, RBAC, Policy Gate, and Offline Recorded-Response Agent Tests (WP-3B)."""
from __future__ import annotations

import http.client
import json
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from api.auth_and_context import AuthRBACStore, SEED_USERS
from automation.offline_agent import RecordedResponseAgentAdapter, redact_otel_attributes
from automation.openrouter_agent import (
    DEFAULT_CHAT_ENDPOINT,
    DEFAULT_DECIDER_MODEL,
    DEFAULT_DECISIONS_ENDPOINT,
    DEFAULT_PRIMARY_MODEL,
    MalformedModelResponseError,
    MissingCredentialError,
    ModelTransportError,
    OpenRouterAgentAdapter,
    PolicyBoundaryError,
    load_openrouter_api_key,
)
from policy.engine import PolicyGateService, canonical_digest

REPO_ROOT = Path(__file__).resolve().parents[1]
THRESHOLDS = REPO_ROOT / "schemas" / "policy_thresholds.yaml"
RECORDED_FIXTURE = REPO_ROOT / "fixtures" / "golden" / "agent_recorded_responses" / "scn_a_t125_recorded.json"


class TestWP3BPolicyAuthAndOfflineAgent(unittest.TestCase):
    def test_po10_policy_gate_negative_security_battery(self):
        t0 = datetime(2026, 6, 15, 8, 40, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory(prefix="ppc-wp3b-pol-") as tmp:
            gate = PolicyGateService(THRESHOLDS, Path(tmp) / "policy.db")
            auth = AuthRBACStore(Path(tmp) / "auth.db", signing_secret="test-signing-secret-32-bytes-long")
            try:
                self.assertEqual(auth.seed_fixture_accounts("strong-test-pass"), len(SEED_USERS))
                # Second seed inserts 0 new rows (accurate rowcount)
                self.assertEqual(auth.seed_fixture_accounts("strong-test-pass"), 0)

                sup_tok = auth.issue_token("shift_supervisor", "strong-test-pass")
                agent_tok = auth.issue_token("ppc_agent_1", "strong-test-pass")
                self.assertIsNotNone(sup_tok)
                self.assertIsNotNone(agent_tok)

                # 1. PROHIBITED action MUST return DENIED and cannot be authorized or executed
                p_prohib = gate.submit_proposal(
                    proposal_id="PROP-PROHIB",
                    branch_id="baseline",
                    action_type="release_lot_from_quality_hold",
                    proposer_id="usr-agent-1",
                    proposer_is_agent=True,
                    payload={"lot_id": "LOT-1"},
                    metrics={"margin_effect_usd": 1000.0},
                    now_utc=t0,
                )
                self.assertEqual(p_prohib["authority_class"], "PROHIBITED")
                self.assertEqual(p_prohib["policy_result"], "DENIED")
                auth_prohib = gate.authorize_proposal_with_session(
                    auth_store=auth,
                    token=sup_tok,
                    auth_id="AUTH-PROHIB",
                    proposal_id="PROP-PROHIB",
                    branch_id="baseline",
                    payload_digest=p_prohib["payload_digest"],
                    now_utc=t0,
                )
                self.assertEqual(auth_prohib["status"], "DENIED")
                self.assertEqual(auth_prohib["reason"], "PROHIBITED_ACTION_CANNOT_BE_APPROVED")

                # 2. Payload-to-metrics smuggling MUST escalate (100,000 bbl/day payload cannot hide under 1,500 metrics)
                p_smuggle = gate.submit_proposal(
                    proposal_id="PROP-SMUGGLE",
                    branch_id="baseline",
                    action_type="feed_rate_change_inside_envelope",
                    proposer_id="usr-agent-1",
                    proposer_is_agent=True,
                    payload={"unit": "4B", "feed_bbl_per_day": 100000.0},
                    metrics={"margin_effect_usd": 1000.0, "rate_change_bbl_per_day": 1500.0, "rate_change_pct": 5.0},
                    now_utc=t0,
                )
                self.assertEqual(p_smuggle["authority_class"], "ESCALATE")

                # 3. Missing required rate_change_bbl_per_day MUST escalate (ADR-0056 missing_estimate_counts_as_exceeded)
                p_missing = gate.submit_proposal(
                    proposal_id="PROP-MISSING-RATE",
                    branch_id="baseline",
                    action_type="feed_rate_change_inside_envelope",
                    proposer_id="usr-agent-1",
                    proposer_is_agent=True,
                    payload={"unit": "4B", "feed_bbl_per_day": 28500.0},
                    metrics={"margin_effect_usd": 1000.0},
                    now_utc=t0,
                )
                self.assertEqual(p_missing["authority_class"], "ESCALATE")

                # 4. Tier 1 proposal with complete, consistent metrics
                payload = {
                    "unit": "4B",
                    "baseline_feed_bbl_per_day": 30000.0,
                    "feed_bbl_per_day": 28500.0,
                    "rate_change_bbl_per_day": 1500.0,
                    "rate_change_pct": 5.0,
                }
                p1 = gate.submit_proposal(
                    proposal_id="PROP-T1",
                    branch_id="baseline",
                    action_type="feed_rate_change_inside_envelope",
                    proposer_id="usr-agent-1",
                    proposer_is_agent=True,
                    payload=payload,
                    metrics={"margin_effect_usd": 185000.0, "rate_change_bbl_per_day": 1500.0, "rate_change_pct": 5.0},
                    now_utc=t0,
                    expected_source_revision="rev-42",
                )
                self.assertEqual(p1["authority_class"], "REQUIRE_APPROVAL")
                self.assertEqual(p1["tier"], 1)
                self.assertEqual(p1["required_approver_role"], "Shift Supervisor")

                # 5. Session-bound authorization blocks agent even with forged X-Role header!
                agent_try = gate.authorize_proposal_with_session(
                    auth_store=auth,
                    token=agent_tok,
                    headers={"X-Role": "Shift Supervisor"},
                    auth_id="AUTH-AGENT",
                    proposal_id="PROP-T1",
                    branch_id="baseline",
                    payload_digest=p1["payload_digest"],
                    now_utc=t0,
                )
                self.assertEqual(agent_try["status"], "DENIED")
                self.assertEqual(agent_try["reason"], "AGENT_CANNOT_APPROVE")

                # 6. Legitimate human Shift Supervisor session authorizes
                ok_auth = gate.authorize_proposal_with_session(
                    auth_store=auth,
                    token=sup_tok,
                    auth_id="AUTH-OK-1",
                    proposal_id="PROP-T1",
                    branch_id="baseline",
                    payload_digest=p1["payload_digest"],
                    now_utc=t0 + timedelta(minutes=2),
                )
                self.assertEqual(ok_auth["status"], "AUTHORIZED")

                # 7. Missing current_source_revision, stale source_revision, mutated payload, cross-branch, and expiry MUST be rejected
                missing_rev = gate.execute_authorized_action(
                    idempotency_key="IDEM-NOREV",
                    proposal_id="PROP-T1",
                    auth_id="AUTH-OK-1",
                    branch_id="baseline",
                    payload=payload,
                    now_utc=t0 + timedelta(minutes=3),
                    current_source_revision=None,
                )
                self.assertEqual(missing_rev["reason"], "MISSING_CURRENT_SOURCE_REVISION")

                stale = gate.execute_authorized_action(
                    idempotency_key="IDEM-STALE",
                    proposal_id="PROP-T1",
                    auth_id="AUTH-OK-1",
                    branch_id="baseline",
                    payload=payload,
                    now_utc=t0 + timedelta(minutes=3),
                    current_source_revision="rev-43",
                )
                self.assertEqual(stale["reason"], "SOURCE_REVISION_STALE")

                mut = gate.execute_authorized_action(
                    idempotency_key="IDEM-MUT",
                    proposal_id="PROP-T1",
                    auth_id="AUTH-OK-1",
                    branch_id="baseline",
                    payload={**payload, "feed_bbl_per_day": 39999.0},
                    now_utc=t0 + timedelta(minutes=3),
                    current_source_revision="rev-42",
                )
                self.assertEqual(mut["reason"], "MUTATED_PAYLOAD_REJECTED")

                xbr = gate.execute_authorized_action(
                    idempotency_key="IDEM-XBR",
                    proposal_id="PROP-T1",
                    auth_id="AUTH-OK-1",
                    branch_id="child-branch-1",
                    payload=payload,
                    now_utc=t0 + timedelta(minutes=3),
                    current_source_revision="rev-42",
                )
                self.assertEqual(xbr["reason"], "CROSS_BRANCH_EXECUTION_FORBIDDEN")

                exp = gate.execute_authorized_action(
                    idempotency_key="IDEM-EXP",
                    proposal_id="PROP-T1",
                    auth_id="AUTH-OK-1",
                    branch_id="baseline",
                    payload=payload,
                    now_utc=t0 + timedelta(minutes=45),
                    current_source_revision="rev-42",
                )
                self.assertEqual(exp["reason"], "AUTHORIZATION_EXPIRED")

                # 8. Valid execution -> EXECUTED; identical key -> IDEMPOTENT_REPLAY; new key -> clean DENIED (no crash!)
                ex1 = gate.execute_authorized_action(
                    idempotency_key="IDEM-OK-1",
                    proposal_id="PROP-T1",
                    auth_id="AUTH-OK-1",
                    branch_id="baseline",
                    payload=payload,
                    now_utc=t0 + timedelta(minutes=5),
                    current_source_revision="rev-42",
                )
                self.assertEqual(ex1["status"], "EXECUTED")
                ex2 = gate.execute_authorized_action(
                    idempotency_key="IDEM-OK-1",
                    proposal_id="PROP-T1",
                    auth_id="AUTH-OK-1",
                    branch_id="baseline",
                    payload=payload,
                    now_utc=t0 + timedelta(minutes=6),
                    current_source_revision="rev-42",
                )
                self.assertEqual(ex2["status"], "IDEMPOTENT_REPLAY")

                # Double execution under a FRESH idempotency key returns clean DENIED and leaves gate usable!
                ex_double = gate.execute_authorized_action(
                    idempotency_key="IDEM-FRESH-DOUBLE",
                    proposal_id="PROP-T1",
                    auth_id="AUTH-OK-1",
                    branch_id="baseline",
                    payload=payload,
                    now_utc=t0 + timedelta(minutes=7),
                    current_source_revision="rev-42",
                )
                self.assertEqual(ex_double["status"], "DENIED")
                self.assertEqual(ex_double["reason"], "PROPOSAL_ALREADY_EXECUTED")

                # 9. AUTO_EXECUTE zero-effect limit enforcement across ALL 7 effect magnitudes + NaN/Inf rejection!
                for idx, bad_eff in enumerate(
                    (
                        {"volume_bbl_60f": 60000.0, "margin_effect_usd": 999999.0},
                        {"notional_usd": 5000.0},
                        {"rate_change_bbl_per_day": 500.0},
                        {"cut_point_shift_c": 42.0},
                        {"delivery_reschedule_hours": 500.0},
                        {"rate_change_pct": 90.0},
                    )
                ):
                    p_auto_nonzero = gate.submit_proposal(
                        proposal_id=f"AUTO-NONZERO-{idx}",
                        branch_id="baseline",
                        action_type="raise_alert",
                        proposer_id="usr-agent-1",
                        proposer_is_agent=True,
                        payload=bad_eff,
                        metrics=bad_eff,
                        now_utc=t0 + timedelta(minutes=9),
                    )
                    self.assertNotEqual(p_auto_nonzero["authority_class"], "AUTO_EXECUTE")
                for bad_field, bad_val in (
                    ("margin_effect_usd", float("nan")),
                    ("margin_effect_usd", float("inf")),
                    ("margin_effect_usd", float("-inf")),
                    ("feed_bbl_per_day", float("nan")),
                    ("feed_bbl_per_day", float("inf")),
                    ("baseline_feed_bbl_per_day", float("nan")),
                    ("pinned_price_usd_per_bbl", float("inf")),
                ):
                    with self.assertRaises(ValueError):
                        gate.submit_proposal(
                            proposal_id=f"AUTO-NONFINITE-{bad_field}-{bad_val}",
                            branch_id="baseline",
                            action_type="raise_alert",
                            proposer_id="usr-agent-1",
                            proposer_is_agent=True,
                            payload={bad_field: bad_val},
                            metrics={bad_field: bad_val} if bad_field == "margin_effect_usd" else {},
                            now_utc=t0 + timedelta(minutes=9),
                        )

                # 10. AUTO_EXECUTE hourly rate cap (20/agent/hour) enforced BOTH at classification AND on bulk-submit execution!
                for i in range(25):
                    pa = gate.submit_proposal(
                        proposal_id=f"AUTO-{i}",
                        branch_id="baseline",
                        action_type="raise_alert",
                        proposer_id="usr-agent-1",
                        proposer_is_agent=True,
                        payload={"alert": i},
                        metrics={},
                        now_utc=t0 + timedelta(minutes=10),
                        expected_source_revision="rev-42",
                    )
                    self.assertEqual(pa["authority_class"], "AUTO_EXECUTE")
                for i in range(20):
                    er = gate.execute_authorized_action(
                        idempotency_key=f"IDEM-AUTO-{i}",
                        proposal_id=f"AUTO-{i}",
                        auth_id=None,
                        branch_id="baseline",
                        payload={"alert": i},
                        now_utc=t0 + timedelta(minutes=10),
                        current_source_revision="rev-42",
                    )
                    self.assertEqual(er["status"], "EXECUTED")
                # 21st pre-submitted AUTO_EXECUTE MUST be denied at execution time (blocks bulk-submit bypass!)
                er21 = gate.execute_authorized_action(
                    idempotency_key="IDEM-AUTO-20",
                    proposal_id="AUTO-20",
                    auth_id=None,
                    branch_id="baseline",
                    payload={"alert": 20},
                    now_utc=t0 + timedelta(minutes=10),
                    current_source_revision="rev-42",
                )
                self.assertEqual(er21["status"], "DENIED")
                self.assertEqual(er21["reason"], "AUTO_EXECUTE_RATE_LIMIT_EXCEEDED")
                # Subsequent submission also escalates to Tier 1
                p26 = gate.submit_proposal(
                    proposal_id="AUTO-25",
                    branch_id="baseline",
                    action_type="raise_alert",
                    proposer_id="usr-agent-1",
                    proposer_is_agent=True,
                    payload={"alert": 25},
                    metrics={},
                    now_utc=t0 + timedelta(minutes=11),
                )
                self.assertEqual(p26["authority_class"], "REQUIRE_APPROVAL")
                self.assertTrue(p26.get("rate_limit_escalated"))

                # 11. Server-side Tier 2 approver role ignores caller metrics["domain"] (ADR-0056 / AGENT-001)
                p_term = gate.submit_proposal(
                    proposal_id="PROP-TERM-5K",
                    branch_id="baseline",
                    action_type="inter_terminal_transfer",
                    proposer_id="usr-agent-1",
                    proposer_is_agent=True,
                    payload={"volume_bbl_60f": 5000.0},
                    metrics={"margin_effect_usd": 50000.0, "volume_bbl_60f": 5000.0, "domain": "physical"},
                    now_utc=t0 + timedelta(minutes=12),
                )
                self.assertEqual(p_term["tier"], 2)
                self.assertEqual(p_term["required_approver_role"], "Commercial Manager")

                p_phys = gate.submit_proposal(
                    proposal_id="PROP-PHYS-BIG",
                    branch_id="baseline",
                    action_type="larger_feed_rate_change",
                    proposer_id="usr-agent-1",
                    proposer_is_agent=True,
                    payload={"volume_bbl_60f": 10000.0},
                    metrics={"margin_effect_usd": 300000.0, "volume_bbl_60f": 10000.0, "domain": "commercial"},
                    now_utc=t0 + timedelta(minutes=12),
                )
                self.assertEqual(p_phys["tier"], 2)
                self.assertEqual(p_phys["required_approver_role"], "Refinery Operations Manager")

                # 12. Derived rate_change_pct (10,000 -> 11,500 = 15% > 10% Tier 1 cap) MUST promote to Tier 2;
                # omitting baseline_feed_bbl_per_day when feed_bbl_per_day is supplied leaves increases AND cuts
                # unverifiable, triggering ADR-0056's recorded missing_estimate_counts_as_exceeded -> ESCALATE!
                p_pct = gate.submit_proposal(
                    proposal_id="PROP-DERIVED-PCT",
                    branch_id="baseline",
                    action_type="feed_rate_change_inside_envelope",
                    proposer_id="usr-agent-1",
                    proposer_is_agent=True,
                    payload={"baseline_feed_bbl_per_day": 10000.0, "feed_bbl_per_day": 11500.0},
                    metrics={"margin_effect_usd": 100000.0, "rate_change_bbl_per_day": 1500.0, "rate_change_pct": 5.0},
                    now_utc=t0 + timedelta(minutes=12),
                )
                self.assertEqual(p_pct["tier"], 2)
                self.assertEqual(p_pct["required_approver_role"], "Refinery Operations Manager")

                p_nobase_inc = gate.submit_proposal(
                    proposal_id="PROP-NO-BASELINE-45K",
                    branch_id="baseline",
                    action_type="feed_rate_change_inside_envelope",
                    proposer_id="usr-agent-1",
                    proposer_is_agent=True,
                    payload={"feed_bbl_per_day": 45000.0},
                    metrics={"margin_effect_usd": 5.0, "rate_change_bbl_per_day": 100.0, "rate_change_pct": 0.5},
                    now_utc=t0 + timedelta(minutes=12),
                )
                self.assertEqual(p_nobase_inc["authority_class"], "ESCALATE")

                # Small baseline-free feed_bbl_per_day=3000 is direction-blind (unverifiable magnitude), and
                # non-feed or AUTO_EXECUTE actions carrying baseline-free feed_bbl_per_day also escalate!
                p_nobase_small = gate.submit_proposal(
                    proposal_id="PROP-NO-BASELINE-SMALL-3K",
                    branch_id="baseline",
                    action_type="feed_rate_change_inside_envelope",
                    proposer_id="usr-agent-1",
                    proposer_is_agent=True,
                    payload={"feed_bbl_per_day": 3000.0},
                    metrics={"margin_effect_usd": 5.0, "rate_change_bbl_per_day": 100.0, "rate_change_pct": 0.5},
                    now_utc=t0 + timedelta(minutes=12),
                )
                self.assertEqual(p_nobase_small["authority_class"], "ESCALATE")

                p_auto_nobase = gate.submit_proposal(
                    proposal_id="PROP-AUTO-NO-BASELINE-3K",
                    branch_id="baseline",
                    action_type="raise_alert",
                    proposer_id="usr-agent-1",
                    proposer_is_agent=True,
                    payload={"feed_bbl_per_day": 3000.0},
                    metrics={},
                    now_utc=t0 + timedelta(minutes=12),
                )
                self.assertEqual(p_auto_nobase["authority_class"], "ESCALATE")

                p_mode_nobase = gate.submit_proposal(
                    proposal_id="PROP-MODE-NO-BASELINE-3K",
                    branch_id="baseline",
                    action_type="unit_mode_change_inside_envelope",
                    proposer_id="usr-agent-1",
                    proposer_is_agent=True,
                    payload={"feed_bbl_per_day": 3000.0},
                    metrics={"margin_effect_usd": 1000.0, "rate_change_pct": 30.0},
                    now_utc=t0 + timedelta(minutes=12),
                )
                self.assertEqual(p_mode_nobase["authority_class"], "ESCALATE")

                # 13. Derived notional_usd = volume_bbl_60f * pinned_price_usd_per_bbl (40,000 * $200 = $8M > $5M cap)
                # MUST escalate AND ESCALATED proposals MUST be terminal (never approvable or executable)!
                p_notional = gate.submit_proposal(
                    proposal_id="PROP-DERIVED-NOTIONAL",
                    branch_id="baseline",
                    action_type="spot_purchase_or_sale",
                    proposer_id="usr-agent-1",
                    proposer_is_agent=True,
                    payload={"volume_bbl_60f": 40000.0, "pinned_price_usd_per_bbl": 200.0},
                    metrics={"margin_effect_usd": 200000.0, "volume_bbl_60f": 40000.0, "notional_usd": 1000.0},
                    now_utc=t0 + timedelta(minutes=12),
                    decision_id="DEC-OLD",
                    expected_source_revision="rev-42",
                )
                self.assertEqual(p_notional["authority_class"], "ESCALATE")
                self.assertEqual(p_notional["policy_result"], "ESCALATED")
                self.assertTrue(p_notional["requires_new_decision_id"])

                vp_tok = auth.issue_token("vp_supply_ops", "strong-test-pass")
                self.assertIsNotNone(vp_tok)
                auth_esc = gate.authorize_proposal_with_session(
                    auth_store=auth,
                    token=vp_tok,
                    auth_id="AUTH-ESC-DENY",
                    proposal_id="PROP-DERIVED-NOTIONAL",
                    branch_id="baseline",
                    payload_digest=p_notional["payload_digest"],
                    now_utc=t0 + timedelta(minutes=13),
                )
                self.assertEqual(auth_esc["status"], "DENIED")
                self.assertEqual(auth_esc["reason"], "ESCALATED_PROPOSAL_IS_TERMINAL_REQUIRES_NEW_DECISION_ID")

                exec_esc = gate.execute_authorized_action(
                    idempotency_key="IDEM-ESC-DENY",
                    proposal_id="PROP-DERIVED-NOTIONAL",
                    auth_id="AUTH-ESC-DENY",
                    branch_id="baseline",
                    payload={"volume_bbl_60f": 40000.0, "pinned_price_usd_per_bbl": 200.0},
                    now_utc=t0 + timedelta(minutes=13),
                    current_source_revision="rev-42",
                )
                self.assertEqual(exec_esc["status"], "DENIED")
                self.assertEqual(exec_esc["reason"], "ESCALATED_PROPOSAL_IS_TERMINAL_REQUIRES_NEW_DECISION_ID")
            finally:
                gate.close()
                auth.close()

    def test_auth_rbac_ignores_forged_role_header_and_offline_agent_redacts_otel(self):
        with tempfile.TemporaryDirectory(prefix="ppc-wp3b-auth-") as tmp:
            store = AuthRBACStore(Path(tmp) / "auth.db", signing_secret="test-signing-secret-32-bytes-long")
            try:
                self.assertEqual(store.seed_fixture_accounts("strong-test-pass"), len(SEED_USERS))
                tok = store.issue_token("planner_1", "strong-test-pass")
                self.assertIsNotNone(tok)
                self.assertIsNone(store.issue_token("planner_1", "wrong-pass"))
                # Forged X-Role header MUST be ignored in favor of DB role_assignments
                ctx = store.authenticate_request(tok, headers={"X-Role": "VP Supply and Operations"})
                self.assertIsNotNone(ctx)
                self.assertEqual(ctx["roles"], ["Planner"])
                self.assertFalse(ctx["is_agent"])
            finally:
                store.close()

        # Recursive OTel redaction catches auth_token, Authorization: Bearer, mid-string secrets, and dicts inside lists
        redacted = redact_otel_attributes(
            {
                "auth_token": "sk-live-abc123",
                "Authorization": "Bearer eyJsecret",
                "detail": "request failed for Authorization: Bearer abc123",
                "header": "token=xyz999",
                "events": [{"secret": "leaked", "password": "p", "safe": "ok"}],
                "nested": {"access_token": "tok-xyz", "note": "Bearer raw-val"},
            }
        )
        self.assertEqual(redacted["auth_token"], "[REDACTED]")
        self.assertEqual(redacted["Authorization"], "[REDACTED]")
        self.assertEqual(redacted["detail"], "[REDACTED]")
        self.assertEqual(redacted["header"], "[REDACTED]")
        self.assertEqual(redacted["events"][0]["secret"], "[REDACTED]")
        self.assertEqual(redacted["events"][0]["password"], "[REDACTED]")
        self.assertEqual(redacted["events"][0]["safe"], "ok")
        self.assertEqual(redacted["nested"]["access_token"], "[REDACTED]")
        self.assertEqual(redacted["nested"]["note"], "[REDACTED]")

        # Offline recorded-response agent runs deterministically with zero live LLM calls (ADR-0062 CI default)
        agent = RecordedResponseAgentAdapter(RECORDED_FIXTURE)
        self.assertEqual(agent.mode, "OFFLINE_RECORDED_FIXTURE_ONLY")
        self.assertEqual(agent.live_llm_status, "CONFIGURED_OPENROUTER_INKLING_SMALL_ADR_0062")
        out = agent.run_investigation("SCN-A-T125", "2026-06-15T08:40:00Z", "Planner")
        self.assertEqual(out["model_quantified_cards"][0]["binding_constraint"], "compressor_circulation_cap")
        self.assertEqual(out["otel_span"]["restricted_payload"], "[REDACTED]")
        self.assertEqual(len(canonical_digest(out)), 64)

        # OpenRouter sk-or- keys are stripped even inside plain error text
        self.assertEqual(
            redact_otel_attributes({"err": "upstream failed with sk-or-v1-fake999"})["err"],
            "[REDACTED]",
        )

    def test_openrouter_adapter_and_perplexity_decider_triage_fallback_and_boundaries(self):
        # 1. Credential resolution precedence, UTF-8 BOM, quoted/unquoted inline comments, tab comments, and bad UTF-8
        with tempfile.TemporaryDirectory(prefix="ppc-wp3b-env-") as tmp:
            env_path = Path(tmp) / "openrouter.env"
            env_path.write_text('\ufeff# comment\nDECIDER_API_KEY="sk-or-v1-quoted" # inline note\n', encoding="utf-8")
            self.assertEqual(load_openrouter_api_key(env={}, env_file=env_path), "sk-or-v1-quoted")
            env_tab = Path(tmp) / "tab.env"
            env_tab.write_text("OPENROUTER_API_KEY=sk-or-v1-tab\t# tab comment\n", encoding="utf-8")
            self.assertEqual(load_openrouter_api_key(env={}, env_file=env_tab), "sk-or-v1-tab")
            self.assertEqual(
                load_openrouter_api_key(env={"OPENROUTER_API_KEY": "sk-or-v1-from-env"}, env_file=env_path),
                "sk-or-v1-from-env",
            )
            bad_utf8 = Path(tmp) / "bad.env"
            bad_utf8.write_bytes(b"\xff\xfeinvalid")
            with self.assertRaises(MissingCredentialError):
                load_openrouter_api_key(env={}, env_file=bad_utf8)
            with self.assertRaises(MissingCredentialError):
                load_openrouter_api_key(env={}, env_file=Path(tmp) / "missing.env")

        # 2. Endpoint scheme, host, userinfo, and port pinning + no-redirect opener + IncompleteRead coverage
        for bad_url in (
            "http://openrouter.ai/api/v1/chat/completions",
            "https://169.254.169.254/latest/meta-data/",
            "https://evil.example.com/api/v1/chat/completions",
            "https://evil.com@openrouter.ai/api/v1/chat/completions",
            "https://openrouter.ai:8443/api/v1/chat/completions",
        ):
            with self.assertRaises(ValueError):
                OpenRouterAgentAdapter(api_key="sk-or-v1-test-key", chat_endpoint=bad_url)
            with self.assertRaises(ValueError):
                OpenRouterAgentAdapter(api_key="sk-or-v1-test-key", decisions_endpoint=bad_url)

        from automation.openrouter_agent import _NO_REDIRECT_OPENER, _NoRedirectHandler, _default_http_post

        self.assertTrue(any(isinstance(h, _NoRedirectHandler) for h in _NO_REDIRECT_OPENER.handlers))
        with self.assertRaises(ModelTransportError):
            _NoRedirectHandler().redirect_request(None, None, 302, "Found", {}, "http://169.254.169.254/")

        # Offline _default_http_post test: IncompleteRead on 200 body -> ModelTransportError; on HTTPError body -> clean status
        class _TruncatedResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def getcode(self):
                return 200

            def read(self):
                raise http.client.IncompleteRead(b'{"partial":')

        with mock.patch.object(_NO_REDIRECT_OPENER, "open", return_value=_TruncatedResp()):
            with self.assertRaises(ModelTransportError):
                _default_http_post(DEFAULT_DECISIONS_ENDPOINT, {}, {"a": 1}, 5.0)

        class _TruncatedErrFP:
            def read(self):
                raise http.client.IncompleteRead(b"bad gateway")

            def close(self):
                pass

        err_502 = urllib.error.HTTPError(DEFAULT_DECISIONS_ENDPOINT, 502, "Bad Gateway", {}, _TruncatedErrFP())
        with mock.patch.object(_NO_REDIRECT_OPENER, "open", side_effect=err_502):
            st_502, body_502 = _default_http_post(DEFAULT_DECISIONS_ENDPOINT, {}, {"a": 1}, 5.0)
        self.assertEqual(st_502, 502)
        self.assertEqual(body_502, {"error": ""})

        # 3. Primary investigation calls thinkingmachines/inkling-small and emits secret-free OTel span
        calls: list[tuple[str, dict]] = []

        def fake_post(url, headers, payload, timeout_s):
            calls.append((url, dict(payload)))
            if url == DEFAULT_CHAT_ENDPOINT:
                body = {
                    "potential_exposure_paths": [
                        {"badge": "POTENTIAL_EXPOSURE", "source_unit": "4B", "target_tank": "TK-301"}
                    ],
                    "model_quantified_cards": [
                        {"badge": "MODEL_QUANTIFIED", "binding_constraint": "compressor_circulation_cap"}
                    ],
                    "recommended_action": {"action_type": "feed_rate_change_inside_envelope"},
                }
                return 200, {"choices": [{"message": {"content": f"```json\n{json.dumps(body)}\n```"}}]}
            if url == DEFAULT_DECISIONS_ENDPOINT:
                return 200, {
                    "model": "perplexity/pplx-decider-v1.3-20261112",
                    "answers": {
                        "route": {
                            "type": "choice",
                            "choice": "hcu_derate",
                            "probabilities": {"hcu_derate": 0.998, "crude_quality": 0.002},
                            "confidence": 0.996,
                        },
                        "urgent": {"type": "noul", "noul": 0.91},
                    },
                }
            raise AssertionError(f"Unexpected URL: {url}")

        adapter = OpenRouterAgentAdapter(api_key="sk-or-v1-test-key", http_post=fake_post)
        inv = adapter.run_investigation("SCN-A-T125", "2026-06-15T08:40:00Z", "Planner")
        self.assertEqual(calls[0][0], DEFAULT_CHAT_ENDPOINT)
        self.assertEqual(calls[0][1]["model"], DEFAULT_PRIMARY_MODEL)
        self.assertEqual(inv["model"], "thinkingmachines/inkling-small")
        self.assertTrue(inv["advisory_only"])
        self.assertTrue(inv["requires_policy_gate"])
        self.assertEqual(inv["provenance_class"], "SYNTHETIC")
        self.assertTrue(inv["otel_span"]["auth_configured"])
        self.assertNotIn("authorization", inv["otel_span"])
        self.assertNotIn("sk-or-v1-test-key", json.dumps(inv))

        # 4. Optional Perplexity Decider triage calls POST /api/alpha/decisions with noul/choice/score
        triage_questions = {
            "route": {
                "type": "choice",
                "instructions": "Route alert to refinery workflow",
                "criteria": {"hcu_derate": "Hydrocracker compressor derate", "crude_quality": "Assay failure"},
            },
            "urgent": {"type": "noul", "instructions": "Does this affect current shift operations?"},
        }
        t_ok = adapter.triage_event(state="Unit 4B compressor tripped to 75% circulation", questions=triage_questions)
        self.assertEqual(calls[1][0], DEFAULT_DECISIONS_ENDPOINT)
        self.assertEqual(calls[1][1]["model"], DEFAULT_DECIDER_MODEL)
        self.assertEqual(t_ok["triage_backend"], "perplexity_decider")
        self.assertEqual(t_ok["decisions"]["route"]["choice"], "hcu_derate")
        self.assertAlmostEqual(t_ok["decisions"]["urgent"]["noul"], 0.91, places=2)
        self.assertTrue(t_ok["advisory_only"])
        self.assertFalse(t_ok["may_bypass_policy_gate"])
        self.assertFalse(t_ok["may_resolve_identity_conflict"])
        self.assertNotIn("sk-or-v1-test-key", json.dumps(t_ok))

        # 5. Automatic fallback on HTTP 429 AND on refused/mismatched/out-of-criteria Decisions answers
        def rate_limited_post(url, headers, payload, timeout_s):
            if url == DEFAULT_DECISIONS_ENDPOINT:
                return 429, {"error": "free tier rate limit exceeded"}
            return 200, {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "answers": {
                                        "route": {"type": "choice", "choice": "hcu_derate"},
                                        "urgent": {"type": "noul", "noul": 0.9},
                                    }
                                }
                            )
                        }
                    }
                ]
            }

        fb_adapter = OpenRouterAgentAdapter(api_key="sk-or-v1-test-key", http_post=rate_limited_post)
        t_fb = fb_adapter.triage_event(state="Unit 4B compressor derate", questions=triage_questions)
        self.assertEqual(t_fb["triage_backend"], "fallback_primary_model")
        self.assertEqual(t_fb["model"], DEFAULT_PRIMARY_MODEL)
        self.assertEqual(t_fb["fallback_reason"], "DECISIONS_HTTP_429")
        self.assertEqual(t_fb["decisions"]["route"]["type"], "choice")
        self.assertFalse(t_fb["may_bypass_policy_gate"])
        self.assertFalse(t_fb["may_resolve_identity_conflict"])

        # Refusal, mismatched type, choice outside criteria, and bare string MUST NOT pass as valid decider answers
        for bad_decider_answers in (
            {"route": {"type": "refusal"}, "urgent": {"type": "noul", "noul": 0.9}},
            {"route": {"type": "noul", "noul": 0.9}, "urgent": {"type": "noul", "noul": 0.9}},
            {"route": {"type": "choice", "choice": "invented_label"}, "urgent": {"type": "noul", "noul": 0.9}},
            {"route": "hcu_derate", "urgent": True},
        ):
            def _make_bad_decider(ans=bad_decider_answers):
                def _post(url, headers, payload, timeout_s):
                    if url == DEFAULT_DECISIONS_ENDPOINT:
                        return 200, {"answers": ans}
                    return 200, {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {
                                            "answers": {
                                                "route": {"type": "choice", "choice": "hcu_derate"},
                                                "urgent": {"type": "noul", "noul": 0.85},
                                            }
                                        }
                                    )
                                }
                            }
                        ]
                    }
                return _post

            refused_adapter = OpenRouterAgentAdapter(api_key="sk-or-v1-test-key", http_post=_make_bad_decider())
            t_ref = refused_adapter.triage_event(state="alert", questions=triage_questions)
            self.assertEqual(t_ref["triage_backend"], "fallback_primary_model")
            self.assertEqual(t_ref["fallback_reason"], "DECISIONS_ERROR:MalformedModelResponseError")

        # Fallback path itself fails closed if primary model returns mismatched/bare triage answers
        bad_fb_adapter = OpenRouterAgentAdapter(
            api_key="sk-or-v1-test-key",
            enable_decider_triage=False,
            http_post=lambda u, h, p, t: (
                200,
                {"choices": [{"message": {"content": json.dumps({"answers": {"route": "hcu_derate", "urgent": True}})}}]},
            ),
        )
        with self.assertRaises(MalformedModelResponseError):
            bad_fb_adapter.triage_event(state="alert", questions=triage_questions)

        # 6. Hard ADR-0056 allowlist: non-allowlisted tasks (including punctuation/unknown/empty) rejected before HTTP
        forbidden_calls = []

        def fail_if_called(*args, **kwargs):
            forbidden_calls.append(args)
            raise AssertionError("HTTP transport MUST NOT be called for disallowed tasks or invalid schemas")

        strict_adapter = OpenRouterAgentAdapter(api_key="sk-or-v1-test-key", http_post=fail_if_called)
        for bad_task in (
            "policy_authorization",
            "policy-authorization",
            "policy authorization",
            "release_quality_hold",
            "quality_hold_release",
            "identity_conflict_resolution",
            "hidden_truth_access",
            "",
            "unknown_task",
        ):
            with self.assertRaises(PolicyBoundaryError):
                strict_adapter.triage_event(state="x", questions=triage_questions, task_kind=bad_task)
            with self.assertRaises(PolicyBoundaryError):
                strict_adapter.run_investigation("SCN-A-T125", "2026-06-15T08:40:00Z", "Planner", task_kind=bad_task)

        # Unsupported question type (e.g. "locate") and choice question without valid criteria rejected before HTTP
        with self.assertRaises(ValueError):
            strict_adapter.triage_event(
                state="x",
                questions={"span": {"type": "locate", "instructions": "find unit"}},
            )
        for bad_choice_q in (
            {"route": {"type": "choice", "instructions": "pick one"}},
            {"route": {"type": "choice", "instructions": "pick one", "criteria": "bare-string"}},
            {"route": {"type": "choice", "instructions": "pick one", "criteria": []}},
        ):
            with self.assertRaises(ValueError):
                strict_adapter.triage_event(state="x", questions=bad_choice_q)
        self.assertEqual(forbidden_calls, [])

        # Large integer (10**400) does not crash with OverflowError; cleanly fails closed
        overflow_adapter = OpenRouterAgentAdapter(
            api_key="sk-or-v1-test-key",
            enable_decider_triage=False,
            http_post=lambda u, h, p, t: (
                200,
                {"choices": [{"message": {"content": json.dumps({"answers": {"s": {"type": "score", "score": 10**400}}})}}]},
            ),
        )
        with self.assertRaises(MalformedModelResponseError):
            overflow_adapter.triage_event(state="x", questions={"s": {"type": "score", "instructions": "rate"}})

        # 7. Fail closed on missing/wrong badges (exposure paths AND quantified cards) and HTTP 500
        for bad_body in (
            {"potential_exposure_paths": [{"badge": "MODEL_QUANTIFIED"}], "model_quantified_cards": [], "recommended_action": {}},
            {"potential_exposure_paths": [{"source_unit": "4B"}], "model_quantified_cards": [], "recommended_action": {}},
            {"potential_exposure_paths": [{"badge": "CONFIRMED_EXPOSURE"}], "model_quantified_cards": [], "recommended_action": {}},
            {"potential_exposure_paths": [], "model_quantified_cards": [{"badge": "POTENTIAL_EXPOSURE"}], "recommended_action": {}},
        ):
            bad_badge_adapter = OpenRouterAgentAdapter(
                api_key="sk-or-v1-test-key",
                http_post=lambda u, h, p, t, b=bad_body: (
                    200,
                    {"choices": [{"message": {"content": json.dumps(b)}}]},
                ),
            )
            with self.assertRaises(MalformedModelResponseError):
                bad_badge_adapter.run_investigation("SCN-A-T125", "2026-06-15T08:40:00Z", "Planner")

        err_adapter = OpenRouterAgentAdapter(
            api_key="sk-or-v1-test-key",
            http_post=lambda u, h, p, t: (500, {"error": "server error"}),
        )
        with self.assertRaises(ModelTransportError):
            err_adapter.run_investigation("SCN-A-T125", "2026-06-15T08:40:00Z", "Planner")

    def test_event_time_rejects_naive_nonexistent_and_ambiguous_datetimes(self) -> None:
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
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            _event_time(datetime(2026, 6, 15, 8, 40))
        with self.assertRaisesRegex(ValueError, "spring-forward"):
            _event_time(datetime(2026, 3, 8, 2, 30, tzinfo=chi))
        with self.assertRaisesRegex(ValueError, "fold != 0"):
            _event_time(datetime(2025, 11, 2, 1, 30, fold=1, tzinfo=chi))
        with self.assertRaisesRegex(ValueError, "fall-back overlap"):
            _event_time(datetime(2025, 11, 2, 1, 30, fold=0, tzinfo=chi))


if __name__ == "__main__":
    unittest.main()
