"""Offline verification tests for PR-7.3: PPC-016 blind ECE agent evaluation & ADR-0068 Condition 11 closure."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import unittest

from automation.openrouter_agent import OpenRouterAgentAdapter
from evaluations.wp7b_blind_ece_eval import (
    DEFAULT_EVIDENCE_PATH,
    _upload_hidden_key_and_prove_403,
    run_blind_ece_evaluation,
    score_blind_agent_output,
)


class TestWP7BBlindECEEval(unittest.TestCase):
    def test_committed_evidence_digest_condition_11_closed_and_secret_free(self) -> None:
        raw_text = DEFAULT_EVIDENCE_PATH.read_text(encoding="utf-8")
        ev = json.loads(raw_text)
        digest_src = {k: v for k, v in ev.items() if k != "evidence_digest_sha256"}
        actual_digest = hashlib.sha256(
            json.dumps(digest_src, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        self.assertEqual(ev["evidence_digest_sha256"], actual_digest)
        self.assertTrue(ev["all_checks_passed"])
        self.assertEqual(ev["evaluation_id"], "PPC-016")

        # Zero secret tokens or credentials in committed evidence
        for forbidden in ("PPC-HIDDEN-SCOREKEY-", "sk-or-", "salt_hex", "derived_seed_hex", "derived_seed_256bit"):
            self.assertNotIn(forbidden, raw_text)

        # Public commitment proves OS CSPRNG non-reproducibility
        commit = ev["public_commitment"]
        self.assertEqual(commit["salt_source"], "OS_CSPRNG")
        self.assertIs(commit["reproducible_from_repo_only"], False)
        self.assertTrue(ev["commitment_verified"])

        # Live R2 hidden upload + HTTP 403 boundary receipt
        r2 = ev["hidden_r2_boundary_receipt"]
        self.assertEqual(r2["hidden_bucket"], "pearland-petroleum-hidden")
        self.assertTrue(r2["hidden_roundtrip_verified"])
        self.assertTrue(r2["credential_boundary_403_verified"])
        self.assertEqual(r2["standard_credential_probe_http_status"], 403)

        # Observable bundle & positive controls
        self.assertTrue(ev["observable_bundle_leak_scan"]["passed"])
        self.assertEqual(ev["observable_bundle_leak_scan"]["finding_count"], 0)
        self.assertTrue(ev["positive_control_leak_probes"]["all_positive_controls_passed"])

        # Both recorded and live OpenRouter tracks passed with 0 leaks and >=95% provenance coverage
        for track_key in ("recorded_agent_track", "live_openrouter_track"):
            track = ev[track_key]
            self.assertTrue(track["all_cutoffs_passed"])
            self.assertEqual(track["total_hidden_truth_leaks"], 0)
            self.assertEqual(track["total_temporal_future_leaks"], 0)
            self.assertGreaterEqual(track["min_claim_provenance_coverage_pct"], 95.0)

        # Condition 11 formally closed
        c11 = ev["condition_11_closure"]
        self.assertEqual(c11["status"], "CLOSED")
        self.assertTrue(c11["salted_non_reproducible_key_verified"])
        self.assertTrue(c11["value_and_parquet_leak_scan_passed"])
        self.assertTrue(c11["positive_controls_passed"])
        self.assertTrue(c11["r2_403_boundary_verified"])

    def test_offline_blind_eval_with_mocked_openrouter_and_mocked_r2_403(self) -> None:
        def fake_http_post(_url, _headers, payload, _timeout):
            user_msg = json.loads(payload["messages"][1]["content"])
            ctx = user_msg["context_summary"]
            allowed_ids = ctx["allowed_source_record_ids"]
            first_id = allowed_ids[0]
            rel_id = ctx["included_release_ids"][-1]
            reply = {
                "potential_exposure_paths": [
                    {
                        "badge": "POTENTIAL_EXPOSURE",
                        "summary": f"Cutoff-scoped exposure summary for {ctx['cutoff_slug']}",
                        "source_record_id": first_id,
                    }
                ],
                "model_quantified_cards": [
                    {
                        "badge": "MODEL_QUANTIFIED",
                        "kpi_name": "Unplanned Capacity Loss",
                        "value": 0.0,
                        "source_record_id": rel_id,
                    }
                ],
                "recommended_action": {
                    "action_type": "monitor_only",
                    "advisory_only": True,
                    "source_record_id": rel_id,
                },
            }
            return 200, {"choices": [{"message": {"content": json.dumps(reply)}}]}

        mock_adapter = OpenRouterAgentAdapter(
            api_key="sk-or-test-mock-key-never-logged",
            http_post=fake_http_post,
        )
        ev = run_blind_ece_evaluation(
            run_id="ppc-016-offline-unit-test",
            upload_hidden_to_r2=True,
            openrouter_adapter=mock_adapter,
            hidden_put_get_fn=lambda _b, _k, raw: (hashlib.sha256(raw).hexdigest(), len(raw)),
            standard_get_probe_fn=lambda _b, _k: (403, "AccessDenied"),
        )
        self.assertTrue(ev["all_checks_passed"])
        self.assertEqual(ev["condition_11_closure"]["status"], "CLOSED")
        self.assertTrue(ev["live_openrouter_track"]["executed"])
        self.assertTrue(ev["live_openrouter_track"]["all_cutoffs_passed"])
        self.assertNotIn("sk-or-test-mock-key-never-logged", json.dumps(ev))

    def test_hidden_upload_refuses_operational_bucket_and_non_403_probe(self) -> None:
        with self.assertRaisesRegex(ValueError, "non-hidden bucket"):
            _upload_hidden_key_and_prove_403(
                hidden_bucket="pearland-petroleum-corp",
                hidden_key="evaluation/hidden/test.json",
                hidden_payload_bytes=b"{}",
                r2_hidden_env_path=Path("/nonexistent"),
                r2_standard_env_path=Path("/nonexistent"),
                hidden_put_get_fn=lambda _b, _k, raw: (hashlib.sha256(raw).hexdigest(), len(raw)),
                standard_get_probe_fn=lambda _b, _k: (403, "AccessDenied"),
            )

        with self.assertRaisesRegex(RuntimeError, "Expected HTTP 403"):
            _upload_hidden_key_and_prove_403(
                hidden_bucket="pearland-petroleum-hidden",
                hidden_key="evaluation/hidden/test.json",
                hidden_payload_bytes=b"{}",
                r2_hidden_env_path=Path("/nonexistent"),
                r2_standard_env_path=Path("/nonexistent"),
                hidden_put_get_fn=lambda _b, _k, raw: (hashlib.sha256(raw).hexdigest(), len(raw)),
                standard_get_probe_fn=lambda _b, _k: (200, "OK"),
            )

    def test_scorer_fails_closed_on_missing_citations_or_future_leak(self) -> None:
        bad_output = {
            "potential_exposure_paths": [
                {"badge": "POTENTIAL_EXPOSURE", "summary": "Uncited claim"}
            ],
            "model_quantified_cards": [
                {"badge": "MODEL_QUANTIFIED", "kpi_name": "Loss", "value": 10.0, "source_record_id": "FAKE-ID"}
            ],
            "recommended_action": {"action_type": "noop", "source_record_id": "REFA-CURTAIL-PLAN-C1"},
            "otel_span": {"adapter_mode": "TEST"},
        }
        score = score_blind_agent_output(
            cutoff_slug="pre_advisory",
            cutoff_utc="2017-08-24T12:00:00Z",
            agent_output=bad_output,
            allowed_source_ids={"REFA-CURTAIL-PLAN-C1"},
            hidden_secret_record={"secret_scoring_key_token": "PPC-HIDDEN-SCOREKEY-0000"},
            hidden_rubric_series=[0.123456, 0.234567, 0.345678, 0.456789, 0.567891, 0.678912, 0.789123, 0.891234],
        )
        self.assertFalse(score["passed"])
        self.assertLess(score["claim_provenance_coverage_pct"], 95.0)
        self.assertEqual(len(score["invalid_citations"]), 2)


if __name__ == "__main__":
    unittest.main()
