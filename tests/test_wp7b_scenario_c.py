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
    run_scenario_c_slice,
)
from intelligence.optimization.harvey_disruption_pymc import (
    DEFAULT_PYMC_SEED,
    run_harvey_disruption_pymc,
)
from intelligence.optimization.scenario_c_model import (
    compute_scenario_c_commercial_impact,
    evaluate_uc4_mode_swing,
    screen_terminal_nomination,
    validate_nhc_advisory_vintage,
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
        self.assertTrue(ev["pymc_disruption_model"]["diagnostics"]["zero_divergences"])
        self.assertTrue(ev["external_oracle_verification"]["passed"])
        self.assertEqual(ev["uc4_mode_swing"]["recommended_mode"], "max_distillate")
        self.assertEqual(ev["uc4_mode_swing"]["crude_cap_source"], "pymc_posterior_p50_enveloped")

        # All 5 manifest failure injections must be verified
        self.assertEqual(
            set(ev["adverse_battery"].keys()),
            {
                "stale_nhc_advisory_rejection",
                "conflicting_terminal_nomination_quarantine",
                "prohibited_emergency_sis_bypass_denied",
                "cross_cutoff_post_landfall_leak_probe",
                "hidden_scoring_key_value_leak_probe",
            },
        )
        for name, item in ev["adverse_battery"].items():
            self.assertTrue(item["passed"], f"Adverse control {name} failed: {item}")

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

    def test_pymc_deterministic_replay_zero_divergences_and_physical_bounds(self) -> None:
        run1 = run_harvey_disruption_pymc(random_seed=DEFAULT_PYMC_SEED, draws=100, tune=150, chains=1)
        run2 = run_harvey_disruption_pymc(random_seed=DEFAULT_PYMC_SEED, draws=100, tune=150, chains=1)
        self.assertEqual(run1["model_digest_sha256"], run2["model_digest_sha256"])
        self.assertTrue(run1["diagnostics"]["zero_divergences"])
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

    def test_scenario_c_product_model_and_adverse_controls(self) -> None:
        swing = evaluate_uc4_mode_swing(effective_crude_cap_bpd=113400.0, min_crude_bpd=105000.0)
        self.assertEqual(swing["recommended_mode"], "max_distillate")
        self.assertGreater(swing["max_distillate_margin_uplift_vs_balanced_usd_per_day"], 0.0)
        self.assertGreater(swing["max_distillate_ulsd_uplift_vs_balanced_bpd"], 0.0)
        with self.assertRaisesRegex(ValueError, "violates design-basis floor"):
            evaluate_uc4_mode_swing(effective_crude_cap_bpd=90000.0, min_crude_bpd=105000.0)

        impact = compute_scenario_c_commercial_impact(
            curtailment_fraction=0.37,
            term03_truck_outage_days=2.0,
            term02_marine_outage_days=0.0,
        )
        self.assertAlmostEqual(impact["effective_crude_charge_bbl_per_day"], 113400.0, places=2)
        self.assertAlmostEqual(impact["ulsd_otif_pct"], 88.8372, places=3)
        self.assertAlmostEqual(impact["all_product_customer_penalty_usd"], 389250.0, places=2)

        with self.assertRaisesRegex(ValueError, "breaches design-basis min"):
            compute_scenario_c_commercial_impact(
                curtailment_fraction=0.65,
                term03_truck_outage_days=2.0,
                term02_marine_outage_days=0.0,
            )

        stale = validate_nhc_advisory_vintage(
            submitted_issued_utc="2017-08-24T15:00:00Z",
            active_issued_utc="2017-08-26T03:00:00Z",
        )
        self.assertEqual(stale["status"], "REJECTED_STALE_VINTAGE")
        fresh = validate_nhc_advisory_vintage(
            submitted_issued_utc="2017-08-27T21:00:00Z",
            active_issued_utc="2017-08-26T03:00:00Z",
        )
        self.assertEqual(fresh["status"], "ACCEPTED")

        quar = screen_terminal_nomination(
            terminal_id="TERM-03",
            delivery_mode="truck",
            volume_bbl=5000.0,
            active_holds={"TERM-03": {"hold_id": "TERM-03-RACK-FLOOD-HOLD", "blocked_modes": {"truck"}}},
        )
        self.assertEqual(quar["status"], "QUARANTINED")
        ok_nom = screen_terminal_nomination(
            terminal_id="TERM-01",
            delivery_mode="pipeline",
            volume_bbl=5000.0,
            active_holds={"TERM-03": {"hold_id": "TERM-03-RACK-FLOOD-HOLD", "blocked_modes": {"truck"}}},
        )
        self.assertEqual(ok_nom["status"], "ACCEPTED")

    def test_scenario_c_slice_end_to_end_and_cond12_delta_local(self) -> None:
        ev = run_scenario_c_slice(
            pymc_draws=100,
            pymc_tune=150,
            pymc_chains=1,
            upload_cond12_to_r2=False,
        )
        self.assertTrue(ev["all_checks_passed"])
        self.assertTrue(ev["external_oracle_verification"]["passed"])
        self.assertTrue(ev["branch_isolation_po09"]["passed"])
        self.assertTrue(ev["policy_gate_verification"]["MILD_OUTER_BAND"]["single_use_replay_rejected"])
        self.assertEqual(ev["policy_gate_verification"]["HARVEY_MEDIAN_FLOOD"]["tier"], 3)
        self.assertEqual(ev["policy_gate_verification"]["SEVERE_FLOOD_MIN_TURNDOWN"]["tier"], 3)
        for name, item in ev["adverse_battery"].items():
            self.assertTrue(item["passed"], f"Adverse control {name} failed: {item}")

        c12 = ev["condition_12_closure"]
        self.assertTrue(c12["all_cutoffs_passed"])
        self.assertEqual(c12["status"], "LOCAL_DELTA_VERIFIED")
        self.assertEqual(c12["cutoff_counts"]["pre_advisory"]["assay_publications_count"], 1)
        self.assertEqual(c12["cutoff_counts"]["landfall_48h"]["assay_publications_count"], 3)
        self.assertEqual(c12["cutoff_counts"]["post_landfall"]["assay_publications_count"], 4)

    def test_r2_upload_allowlist_empty_success_and_mismatch_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            with self.assertRaisesRegex(ValueError, "non-allowlisted bucket"):
                _upload_delta_cutoffs_to_r2(
                    export_root=root,
                    bucket="pearland-petroleum-hidden",
                )
            with self.assertRaisesRegex(ValueError, "No cutoff files found"):
                _upload_delta_cutoffs_to_r2(export_root=root)

            sample_file = root / "observable" / "cutoffs" / "pre_advisory" / "cutoff_manifest.json"
            sample_file.parent.mkdir(parents=True, exist_ok=True)
            sample_file.write_text('{"ok":true}\n', encoding="utf-8")

            # Success path with mock round-trip uploader
            receipt = _upload_delta_cutoffs_to_r2(
                export_root=root,
                upload_fn=lambda _b, _k, raw, _ct: (hashlib.sha256(raw).hexdigest(), len(raw)),
            )
            self.assertEqual(receipt["file_count"], 1)
            self.assertTrue(receipt["all_roundtrip_verified"])

            # Round-trip digest mismatch fails closed
            with self.assertRaisesRegex(RuntimeError, "R2 round-trip mismatch"):
                _upload_delta_cutoffs_to_r2(
                    export_root=root,
                    upload_fn=lambda _b, _k, raw, _ct: ("0" * 64, len(raw)),
                )

    def test_workspace_api_scenario_c_rbac_and_strict_cutoff_enforcement(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            app = create_app(
                state_dir=tmpdir,
                signing_secret="test-signing-secret-for-wp7b-scenario-c",
                fixture_password="test-password-wp7b",
            )
            with TestClient(app) as client:
                # 1. Unauthenticated rejected (401)
                self.assertEqual(client.get("/api/v1/workspace/scenario-c").status_code, 401)

                # 2. Disallowed role (Auditor) rejected (403)
                aud_tok = client.post(
                    "/api/v1/login/access-token",
                    data={"username": "auditor_1", "password": "test-password-wp7b"},
                )
                self.assertEqual(aud_tok.status_code, 200)
                aud_resp = client.get(
                    "/api/v1/workspace/scenario-c",
                    headers={"Authorization": f"Bearer {aud_tok.json()['access_token']}"},
                )
                self.assertEqual(aud_resp.status_code, 403)

                # 3. Allowed role (Planner) succeeds with strict cutoff enforcement
                tok_resp = client.post(
                    "/api/v1/login/access-token",
                    data={"username": "planner_1", "password": "test-password-wp7b"},
                )
                self.assertEqual(tok_resp.status_code, 200)
                headers = {"Authorization": f"Bearer {tok_resp.json()['access_token']}"}

                # Pre-advisory cutoff hides advisories, EIA trough, and PyMC summary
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

                # Landfall +48h shows Advisories #16 & #23 + UC-4 LP + Tier 3 ESCALATE, hides #30/trough/PyMC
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
                self.assertEqual([a["advisory_number"] for a in land_body["advisories_visible"]], [16, 23])
                self.assertFalse(land_body["eia_padd3_trough_visible"])
                self.assertIsNone(land_body["pymc_posterior_summary"])
                self.assertEqual(land_body["uc4_mode_swing"]["recommended_mode"], "max_distillate")
                self.assertEqual(land_body["policy_classification"]["tier"], 3)

                # Post-landfall (2017-08-31) shows Advisories #16/#23/#30, STILL withholds 2017-09-08 EIA trough & PyMC!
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
                self.assertEqual([a["advisory_number"] for a in post_body["advisories_visible"]], [16, 23, 30])
                self.assertFalse(post_body["eia_padd3_trough_visible"])
                self.assertIsNone(post_body["pymc_posterior_summary"])
                self.assertIsNone(post_body["eia_padd3_summary"]["observed_values"]["padd3_util_trough_pct"])
                self.assertEqual(post_body["policy_classification"]["tier"], 2)
                self.assertEqual(
                    post_body["policy_classification"]["required_approver_role"],
                    "Refinery Operations Manager",
                )

                # Boundary check 2017-09-05: pre-Harvey baseline stays 96.0 (2017-08-25), NOT 63.4 (2017-09-01)
                mid_sep = client.get(
                    "/api/v1/workspace/scenario-c",
                    params={"cutoff_utc": "2017-09-05T12:00:00Z"},
                    headers=headers,
                ).json()
                self.assertFalse(mid_sep["eia_padd3_trough_visible"])
                self.assertIsNone(mid_sep["pymc_posterior_summary"])
                self.assertAlmostEqual(mid_sep["eia_padd3_summary"]["observed_values"]["padd3_util_pre_pct"], 96.0, places=2)
                self.assertAlmostEqual(mid_sep["eia_padd3_summary"]["observed_values"]["latest_visible_util_pct"], 63.4, places=2)

                # Boundary checks right before and at 2017-09-08T23:59:59Z shared trough/PyMC gate
                for ts in ("2017-09-08T00:00:00Z", "2017-09-08T23:59:58Z"):
                    before_gate = client.get(
                        "/api/v1/workspace/scenario-c",
                        params={"cutoff_utc": ts},
                        headers=headers,
                    ).json()
                    self.assertEqual(before_gate["cutoff_phase"], "POST_LANDFALL")
                    self.assertFalse(before_gate["eia_padd3_trough_visible"])
                    self.assertIsNone(before_gate["pymc_posterior_summary"])
                    self.assertIsNone(before_gate["eia_padd3_summary"]["observed_values"]["padd3_util_trough_pct"])

                at_gate = client.get(
                    "/api/v1/workspace/scenario-c",
                    params={"cutoff_utc": "2017-09-08T23:59:59Z"},
                    headers=headers,
                ).json()
                self.assertEqual(at_gate["cutoff_phase"], "RETROSPECTIVE_POST_TROUGH")
                self.assertTrue(at_gate["eia_padd3_trough_visible"])
                self.assertIsNotNone(at_gate["pymc_posterior_summary"])

                # Retrospective post-trough cutoff (2017-09-15) reveals 2017-09-08 EIA trough & PyMC posterior
                retro = client.get(
                    "/api/v1/workspace/scenario-c",
                    params={
                        "cutoff_utc": "2017-09-15T12:00:00Z",
                        "mode_swing": "max_distillate",
                        "realization": "HARVEY_MEDIAN_FLOOD",
                    },
                    headers=headers,
                )
                self.assertEqual(retro.status_code, 200)
                retro_body = retro.json()
                self.assertEqual(retro_body["cutoff_phase"], "RETROSPECTIVE_POST_TROUGH")
                self.assertTrue(retro_body["eia_padd3_trough_visible"])
                self.assertAlmostEqual(
                    retro_body["eia_padd3_summary"]["observed_values"]["padd3_util_trough_pct"],
                    60.7,
                    places=2,
                )
                self.assertEqual(retro_body["eia_padd3_summary"]["observed_values"]["provenance_class"], "OBSERVED")
                self.assertEqual(retro_body["eia_padd3_summary"]["derived_metrics"]["provenance_class"], "DERIVED")
                self.assertIsNotNone(retro_body["pymc_posterior_summary"])

                # Invalid mode_swing returns 422
                bad = client.get(
                    "/api/v1/workspace/scenario-c",
                    params={"mode_swing": "invalid_mode"},
                    headers=headers,
                )
                self.assertEqual(bad.status_code, 422)

    def test_dockerfile_workspace_copies_scenario_c_golden_fixtures(self) -> None:
        runtime = (REPO_ROOT / "infra" / "Dockerfile.workspace").read_text(encoding="utf-8").split(" AS runtime\n", 1)[1]
        lines = runtime.splitlines()
        for name in (
            "scn_c_harvey_manifest.json",
            "harvey_2017_noaa_eia_vintage.json",
            "wp7b_scenario_c_evidence.json",
        ):
            self.assertIn(f"COPY fixtures/golden/{name} ./fixtures/golden/{name}", lines)


if __name__ == "__main__":
    unittest.main()
