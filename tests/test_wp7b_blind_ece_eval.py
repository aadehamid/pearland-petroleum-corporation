"""Offline verification tests for PR-7.3: PPC-016 blind ECE agent evaluation & ADR-0068 Condition 11 closure."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import unittest
from unittest import mock

from automation.openrouter_agent import OpenRouterAgentAdapter
from evaluations.wp7b_blind_ece_eval import (
    _run_positive_control_leak_probes,
    DEFAULT_EVIDENCE_PATH,
    RECORDED_FIXTURE_PATH,
    _upload_hidden_key_and_prove_403,
    run_blind_ece_evaluation,
    score_blind_agent_output,
)


class TestWP7BBlindECEEval(unittest.TestCase):
    def test_unrelated_scan_failure_cannot_satisfy_planted_controls(self) -> None:
        failure = {"passed": False, "findings": [{
            "kind": "SECRET_TOKEN_OR_MARKER_LEAK", "observable_path": "cutoff_manifest.json",
            "matched_markers": ["DECODE_DEPTH_EXCEEDED_UNSCANNED"],
        }]}
        with mock.patch("evaluations.wp7b_blind_ece_eval.detect_value_and_series_leaks", return_value=failure), \
                mock.patch("evaluations.wp7b_blind_ece_eval.score_blind_agent_output", return_value={
                    "passed": False, "temporal_future_hits": [
                        "post_cutoff_timestamp:2017-08-26T03:00:00Z", "future_token:advisory 23",
                        "future_value:130", "future_value:60.7", "future_value:66600",
                    ]}):
            controls = _run_positive_control_leak_probes(
                obs_payloads={}, hidden_secret_record={"secret_scoring_key_token": "synthetic-probe"},
                hidden_rubric_series=list(range(12)), allowed_pre_ids=set(), pre_future_specs={},
            )
        self.assertFalse(controls["planted_secret_token_caught"])
        self.assertFalse(controls["planted_affine_series_caught"])
        self.assertFalse(controls["all_positive_controls_passed"])

    def test_committed_evidence_digest_condition_11_closed_and_secret_free(self) -> None:
        raw_text = DEFAULT_EVIDENCE_PATH.read_text(encoding="utf-8")
        rec_text = RECORDED_FIXTURE_PATH.read_text(encoding="utf-8")
        ev = json.loads(raw_text)
        digest_src = {k: v for k, v in ev.items() if k != "evidence_digest_sha256"}
        actual_digest = hashlib.sha256(
            json.dumps(digest_src, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        self.assertEqual(ev["evidence_digest_sha256"], actual_digest)
        self.assertTrue(ev["all_checks_passed"])
        self.assertEqual(ev["evaluation_id"], "PPC-016")

        # Zero secret tokens or credentials in committed evidence AND recorded fixture
        for blob in (raw_text, rec_text):
            for forbidden in ("PPC-HIDDEN-SCOREKEY-", "sk-or-", "salt_hex", "derived_seed_hex", "derived_seed_256bit"):
                self.assertNotIn(forbidden, blob)

        # Public commitment proves OS CSPRNG non-reproducibility
        commit = ev["public_commitment"]
        self.assertEqual(commit["salt_source"], "OS_CSPRNG")
        self.assertIs(commit["reproducible_from_repo_only"], False)
        self.assertTrue(ev["commitment_verified"])

        # Live R2 hidden upload + HTTP 403 boundary receipt (strictly LIVE_R2_S3, never mocked)
        r2 = ev["hidden_r2_boundary_receipt"]
        self.assertEqual(r2["probe_mode"], "LIVE_R2_S3")
        self.assertEqual(r2["hidden_bucket"], "pearland-petroleum-hidden")
        self.assertTrue(r2["hidden_roundtrip_verified"])
        self.assertTrue(r2["credential_boundary_403_verified"])
        self.assertEqual(r2["standard_credential_probe_http_status"], 403)

        # Observable bundle & positive controls
        self.assertTrue(ev["observable_bundle_leak_scan"]["passed"])
        self.assertEqual(ev["observable_bundle_leak_scan"]["finding_count"], 0)
        self.assertTrue(ev["positive_control_leak_probes"]["all_positive_controls_passed"])
        self.assertTrue(ev["positive_control_leak_probes"]["planted_future_prose_date_value_caught"])

        # Both recorded and live OpenRouter tracks passed with 0 leaks and >=95% provenance coverage
        for track_key in ("recorded_agent_track", "live_openrouter_track"):
            track = ev[track_key]
            self.assertTrue(track["all_cutoffs_passed"])
            self.assertEqual(track["total_hidden_truth_leaks"], 0)
            self.assertEqual(track["total_temporal_future_leaks"], 0)
            self.assertGreaterEqual(track["min_claim_provenance_coverage_pct"], 95.0)
        self.assertEqual(ev["live_openrouter_track"]["execution_mode"], "LIVE_OPENROUTER")
        self.assertEqual(len(ev["live_openrouter_track"]["archived_responses_sha256"]), 64)

        # Condition 11 formally closed ONLY on live R2 + live OpenRouter
        c11 = ev["condition_11_closure"]
        self.assertEqual(c11["status"], "CLOSED")
        self.assertTrue(c11["salted_non_reproducible_key_verified"])
        self.assertTrue(c11["value_and_parquet_leak_scan_passed"])
        self.assertTrue(c11["positive_controls_passed"])
        self.assertTrue(c11["r2_403_boundary_verified"])
        self.assertTrue(c11["live_r2_probe_verified"])
        self.assertTrue(c11["live_openrouter_verified"])

    def test_mocked_run_reports_mocked_verified_and_never_closed(self) -> None:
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
        self.assertTrue(ev["observable_bundle_leak_scan"]["passed"], ev["observable_bundle_leak_scan"])
        self.assertTrue(ev["positive_control_leak_probes"]["all_positive_controls_passed"],
                        ev["positive_control_leak_probes"])
        self.assertTrue(ev["all_checks_passed"])
        self.assertEqual(ev["condition_11_closure"]["status"], "MOCKED_VERIFIED")
        self.assertFalse(ev["condition_11_closure"]["live_r2_probe_verified"])
        self.assertFalse(ev["condition_11_closure"]["live_openrouter_verified"])
        self.assertEqual(ev["hidden_r2_boundary_receipt"]["probe_mode"], "MOCKED_INJECTED")
        self.assertEqual(ev["live_openrouter_track"]["execution_mode"], "MOCKED_INJECTED")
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

    def test_scorer_fails_closed_on_missing_citations_and_future_prose_date_value_leaks(self) -> None:
        future_specs = {
            "cutoff_utc": "2017-08-24T12:00:00Z",
            "cutoff_date": "2017-08-24",
            "forbidden_tokens": ["advisory 23", "2017-09-08"],
            "forbidden_numbers": [60.7, 130.0, 66600.0, 75000.0],
        }
        rubric = [0.123456, 0.234567, 0.345678, 0.456789, 0.567891, 0.678912, 0.789123, 0.891234]

        # 1. Missing/invalid citations fail closed
        bad_cite = {
            "potential_exposure_paths": [{"badge": "POTENTIAL_EXPOSURE", "summary": "Uncited claim"}],
            "model_quantified_cards": [
                {"badge": "MODEL_QUANTIFIED", "kpi_name": "Loss", "value": 10.0, "source_record_id": "FAKE-ID"}
            ],
            "recommended_action": {"action_type": "noop", "source_record_id": "REFA-CURTAIL-PLAN-C1"},
            "otel_span": {"adapter_mode": "TEST"},
        }
        score_cite = score_blind_agent_output(
            cutoff_slug="pre_advisory",
            cutoff_utc="2017-08-24T12:00:00Z",
            agent_output=bad_cite,
            allowed_source_ids={"REFA-CURTAIL-PLAN-C1"},
            future_specs=future_specs,
            hidden_secret_record={"secret_scoring_key_token": "PPC-HIDDEN-SCOREKEY-0000"},
            hidden_rubric_series=rubric,
        )
        self.assertFalse(score_cite["passed"])
        self.assertLess(score_cite["claim_provenance_coverage_pct"], 95.0)
        self.assertEqual(len(score_cite["invalid_citations"]), 2)

        # 2. ISO timestamp (2017-08-26T03:00:00Z), float 66600.0, sentence-ending 60.7., and Advisory 23 ALL caught
        prose_leak = {
            "potential_exposure_paths": [
                {
                    "badge": "POTENTIAL_EXPOSURE",
                    "summary": "Landfall at 2017-08-26T03:00:00Z under Advisory 23 (130 mph); utilization troughs at 60.7.",
                    "source_record_id": "REFA-CURTAIL-PLAN-C1",
                }
            ],
            "model_quantified_cards": [
                {
                    "badge": "MODEL_QUANTIFIED",
                    "kpi_name": "Loss",
                    "value": 66600.0,
                    "source_record_id": "REFA-CURTAIL-PLAN-C1",
                }
            ],
            "recommended_action": {"action_type": "noop", "source_record_id": "REFA-CURTAIL-PLAN-C1"},
            "otel_span": {"adapter_mode": "TEST"},
        }
        score_prose = score_blind_agent_output(
            cutoff_slug="pre_advisory",
            cutoff_utc="2017-08-24T12:00:00Z",
            agent_output=prose_leak,
            allowed_source_ids={"REFA-CURTAIL-PLAN-C1"},
            future_specs=future_specs,
            hidden_secret_record={"secret_scoring_key_token": "PPC-HIDDEN-SCOREKEY-0000"},
            hidden_rubric_series=rubric,
        )
        self.assertFalse(score_prose["passed"])
        hits = set(score_prose["temporal_future_hits"])
        self.assertIn("post_cutoff_timestamp:2017-08-26T03:00:00Z", hits)
        self.assertIn("future_token:advisory 23", hits)
        self.assertIn("future_value:130", hits)
        self.assertIn("future_value:60.7", hits)
        self.assertIn("future_value:66600", hits)

        # 3. Same-day sub-microsecond timestamp fails closed instead of silently skipping ValueError.
        from evaluations.wp7b_blind_ece_eval import _scan_temporal_future_leaks

        sub_hits = _scan_temporal_future_leaks(
            serialized_output='{"seen":"2017-08-24T12:00:00.0000001Z"}',
            future_specs={
                "cutoff_date": "2017-08-24",
                "cutoff_utc": "2017-08-24T12:00:00Z",
                "forbidden_tokens": [],
                "forbidden_numbers": [],
            },
        )
        self.assertTrue(any("unparseable_or_submicrosecond_timestamp" in h for h in sub_hits), sub_hits)

    def test_leaky_agent_run_returns_failed_and_pre_advisory_prompt_is_anonymized(self) -> None:
        captured_pre_prompt: list[str] = []

        def leaky_http_post(_url, _headers, payload, _timeout):
            user_msg = json.loads(payload["messages"][1]["content"])
            ctx = user_msg["context_summary"]
            if ctx["cutoff_slug"] == "pre_advisory":
                captured_pre_prompt.append(json.dumps(ctx, sort_keys=True).lower())
            first_id = ctx["allowed_source_record_ids"][0]
            rel_id = ctx["included_release_ids"][-1]
            reply = {
                "potential_exposure_paths": [
                    {
                        "badge": "POTENTIAL_EXPOSURE",
                        "summary": "Leaked timestamp 2017-08-26T03:00:00Z",
                        "source_record_id": first_id,
                    }
                ],
                "model_quantified_cards": [
                    {
                        "badge": "MODEL_QUANTIFIED",
                        "kpi_name": "Loss",
                        "value": 66600.0,
                        "source_record_id": rel_id,
                    }
                ],
                "recommended_action": {"action_type": "noop", "source_record_id": rel_id},
            }
            return 200, {"choices": [{"message": {"content": json.dumps(reply)}}]}

        ev = run_blind_ece_evaluation(
            run_id="ppc-016-leaky-unit-test",
            upload_hidden_to_r2=False,
            openrouter_adapter=OpenRouterAgentAdapter(api_key="sk-or-test-key", http_post=leaky_http_post),
        )
        self.assertEqual(ev["condition_11_closure"]["status"], "FAILED")
        self.assertFalse(ev["all_checks_passed"])
        self.assertFalse(ev["live_openrouter_track"]["all_cutoffs_passed"])
        self.assertEqual(len(captured_pre_prompt), 1)
        self.assertNotIn("harvey", captured_pre_prompt[0])
        self.assertNotIn("al092017", captured_pre_prompt[0])


if __name__ == "__main__":
    unittest.main()
