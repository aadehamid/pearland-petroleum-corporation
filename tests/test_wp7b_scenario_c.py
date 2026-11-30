"""Verification tests for PR-7.2: PyMC Harvey disruption, Scenario C vertical slice, UC-4 API, and Condition 12."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient

from api.app import create_app
from evaluations.scenario_c_slice import (
    DEFAULT_EVIDENCE_PATH,
    _upload_delta_cutoffs_to_r2,
    evaluate_uc4_mode_swing,
    run_scenario_c_slice,
)
from intelligence.optimization.harvey_disruption_pymc import (
    DEFAULT_PYMC_SEED,
    run_harvey_disruption_pymc,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestWP7BScenarioC(unittest.TestCase):
    def test_committed_evidence_digest_and_condition_12_closed(self) -> None:
        ev = json.loads(DEFAULT_EVIDENCE_PATH.read_text(encoding="utf-8"))
        digest_src = {k: v for k, v in ev.items() if k != "evidence_digest_sha256"}
        actual_digest = hashlib.sha256(
            json.dumps(digest_src, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        self.assertEqual(ev["evidence_digest_sha256"], actual_digest)
        self.assertTrue(ev["all_checks_passed"])
        self.assertTrue(ev["pymc_oracle_bounds_passed"])
        self.assertEqual(ev["uc4_mode_swing"]["recommended_mode"], "max_distillate")

        c12 = ev["condition_12_closure"]
        self.assertEqual(c12["status"], "CLOSED")
        self.assertTrue(c12["all_cutoffs_passed"])
        self.assertEqual(c12["cutoffs_verified"], ["pre_advisory", "landfall_48h", "post_landfall"])
        r2 = c12["r2_upload_receipt"]
        self.assertEqual(r2["r2_bucket"], "pearland-petroleum-corp")
        self.assertTrue(r2["all_roundtrip_verified"])
        self.assertGreaterEqual(r2["file_count"], 18)
        for item in r2["files"]:
            self.assertTrue(item["r2_uri"].startswith("s3://pearland-petroleum-corp/"))
            self.assertNotIn("pearland-petroleum-hidden", item["r2_uri"])

    def test_pymc_deterministic_replay_and_physical_bounds(self) -> None:
        run1 = run_harvey_disruption_pymc(random_seed=DEFAULT_PYMC_SEED, draws=100, tune=100, chains=1)
        run2 = run_harvey_disruption_pymc(random_seed=DEFAULT_PYMC_SEED, draws=100, tune=100, chains=1)
        self.assertEqual(run1["model_digest_sha256"], run2["model_digest_sha256"])
        post = run1["posterior_summary"]
        self.assertEqual(post["provenance_class"], "ESTIMATED")
        self.assertGreaterEqual(post["curtailment_mean"], 0.25)
        self.assertLessEqual(post["curtailment_mean"], 0.50)
        self.assertLessEqual(post["curtailment_p95"], 0.85)
        self.assertTrue(post["rainfall_dominates_local_wind"])
        self.assertGreater(
            post["rainfall_flood_contribution_mean"],
            post["local_wind_contribution_mean"],
        )
        self.assertGreaterEqual(
            run1["refinery_a_mapping"]["effective_crude_charge_p50_enveloped_bbl_per_day"],
            105000.0,
        )

    def test_uc4_mode_swing_prefers_max_distillate_under_hurricane_crack(self) -> None:
        swing = evaluate_uc4_mode_swing(effective_crude_cap_bpd=113400.0, min_crude_bpd=105000.0)
        self.assertEqual(swing["recommended_mode"], "max_distillate")
        self.assertGreater(swing["max_distillate_margin_uplift_vs_balanced_usd_per_day"], 0.0)
        self.assertGreater(swing["max_distillate_ulsd_uplift_vs_balanced_bpd"], 0.0)
        with self.assertRaisesRegex(ValueError, "violates design-basis floor"):
            evaluate_uc4_mode_swing(effective_crude_cap_bpd=90000.0, min_crude_bpd=105000.0)

    def test_scenario_c_slice_end_to_end_and_cond12_delta_local(self) -> None:
        ev = run_scenario_c_slice(
            pymc_draws=100,
            pymc_tune=100,
            pymc_chains=1,
            upload_cond12_to_r2=False,
        )
        self.assertTrue(ev["all_checks_passed"])
        self.assertTrue(ev["branch_isolation_po09"]["passed"])
        self.assertTrue(ev["policy_gate_verification"]["MILD_OUTER_BAND"]["single_use_replay_rejected"])
        self.assertEqual(ev["policy_gate_verification"]["HARVEY_MEDIAN_FLOOD"]["tier"], 3)
        self.assertEqual(ev["policy_gate_verification"]["SEVERE_FLOOD_MIN_TURNDOWN"]["tier"], 3)
        for name, item in ev["adverse_battery"].items():
            self.assertTrue(item["passed"], f"Adverse control {name} failed: {item}")

        c12 = ev["condition_12_closure"]
        self.assertTrue(c12["all_cutoffs_passed"])
        self.assertEqual(c12["cutoff_counts"]["pre_advisory"]["assay_publications_count"], 1)
        self.assertEqual(c12["cutoff_counts"]["landfall_48h"]["assay_publications_count"], 3)
        self.assertEqual(c12["cutoff_counts"]["post_landfall"]["assay_publications_count"], 4)

    def test_r2_upload_refuses_hidden_bucket(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaisesRegex(ValueError, "non-allowlisted bucket"):
                _upload_delta_cutoffs_to_r2(
                    export_root=Path(tmpdir),
                    bucket="pearland-petroleum-hidden",
                )

    def test_workspace_api_scenario_c_cutoff_and_auth_enforcement(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            app = create_app(
                state_dir=tmpdir,
                signing_secret="test-signing-secret-for-wp7b-scenario-c",
                fixture_password="test-password-wp7b",
            )
            with TestClient(app) as client:
                # Unauthenticated rejected
                unauth = client.get("/api/v1/workspace/scenario-c")
                self.assertEqual(unauth.status_code, 401)

                # Login as planner_1
                tok_resp = client.post(
                    "/api/v1/login/access-token",
                    data={"username": "planner_1", "password": "test-password-wp7b"},
                )
                self.assertEqual(tok_resp.status_code, 200)
                headers = {"Authorization": f"Bearer {tok_resp.json()['access_token']}"}

                # Pre-advisory cutoff hides advisories, EIA trough, and PyMC post-landfall summary
                pre = client.get(
                    "/api/v1/workspace/scenario-c",
                    params={
                        "cutoff_utc": "2017-08-24T12:00:00Z",
                        "mode_swing": "max_distillate",
                        "realization": "HARVEY_MEDIAN_FLOOD",
                    },
                    headers=headers,
                )
                self.assertEqual(pre.status_code, 200)
                pre_body = pre.json()
                self.assertEqual(pre_body["cutoff_phase"], "PRE_ADVISORY_BASELINE")
                self.assertEqual(pre_body["advisories_visible"], [])
                self.assertFalse(pre_body["eia_padd3_trough_visible"])
                self.assertIsNone(pre_body["pymc_posterior_summary"])

                # Landfall +48h cutoff shows Advisories #16 & #23 + UC-4 LP + Tier 3 ESCALATE, hides #30/EIA trough
                land = client.get(
                    "/api/v1/workspace/scenario-c",
                    params={
                        "cutoff_utc": "2017-08-26T12:00:00Z",
                        "mode_swing": "max_distillate",
                        "realization": "HARVEY_MEDIAN_FLOOD",
                    },
                    headers=headers,
                )
                self.assertEqual(land.status_code, 200)
                land_body = land.json()
                self.assertEqual(land_body["cutoff_phase"], "LANDFALL_48H")
                self.assertEqual(
                    [a["advisory_number"] for a in land_body["advisories_visible"]],
                    [16, 23],
                )
                self.assertFalse(land_body["eia_padd3_trough_visible"])
                self.assertEqual(land_body["uc4_mode_swing"]["recommended_mode"], "max_distillate")
                self.assertEqual(land_body["policy_classification"]["tier"], 3)

                # Post-landfall cutoff shows all 3 advisories, EIA trough, PyMC posterior, and Tier 2 for MILD
                post = client.get(
                    "/api/v1/workspace/scenario-c",
                    params={
                        "cutoff_utc": "2017-08-31T12:00:00Z",
                        "mode_swing": "balanced",
                        "realization": "MILD_OUTER_BAND",
                    },
                    headers=headers,
                )
                self.assertEqual(post.status_code, 200)
                post_body = post.json()
                self.assertEqual(post_body["cutoff_phase"], "POST_LANDFALL")
                self.assertEqual(
                    [a["advisory_number"] for a in post_body["advisories_visible"]],
                    [16, 23, 30],
                )
                self.assertTrue(post_body["eia_padd3_trough_visible"])
                self.assertIsNotNone(post_body["pymc_posterior_summary"])
                self.assertEqual(post_body["policy_classification"]["tier"], 2)
                self.assertEqual(
                    post_body["policy_classification"]["required_approver_role"],
                    "Refinery Operations Manager",
                )

                # Invalid mode_swing returns 422
                bad = client.get(
                    "/api/v1/workspace/scenario-c",
                    params={"mode_swing": "invalid_mode"},
                    headers=headers,
                )
                self.assertEqual(bad.status_code, 422)


if __name__ == "__main__":
    unittest.main()
