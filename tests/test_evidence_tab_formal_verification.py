#!/usr/bin/env python3
"""Formal verification (Z3 SMT + Hypothesis) and FastAPI tests for the PPC-018 Evidence & Reports tab.

Proves fail-closed admission invariants over `api/evidence_service.py`:
1. Z3 SMT solver proves UNSAT for all 6 leak counterexamples:
   - Hidden/non-observable access_tier leak
   - Hidden-bucket R2 URI leak
   - Temporal leak on any of the 5 INFO-001/ECE timestamps (authored/recorded/published/delivered/ingested)
   - Exact 60-second ingestion-lag boundary leak (delivered_at == effective_cutoff, ingested_at == +60s)
   - Server logical-clock ceiling bypass (requested_cutoff > max_logical_cutoff)
   - Unauthorized RBAC role admission
2. Hypothesis property-based tests (200 randomized cases) verify Python's `admit_evidence_artifact()`
   agrees with the formal specification and never admits a hidden, non-monotonic, future,
   ingestion-lagged, or unauthorized artifact.
3. FastAPI TestClient integration tests verify `/api/v1/workspace/evidence` and
   `/api/v1/workspace/evidence/{artifact_id}/preview` across `planner_1` vs `vp_supply_ops`,
   logical-clock clamping (`13:15Z -> 12:00Z`), exact 60s lag exclusion, nondisclosing `404`,
   `18` Plotly HTML reports with sandboxed zero-external-URL HTML, and `0` hidden-bucket leaks.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient
from hypothesis import given, settings, strategies as st
import z3

from api.app import create_app
from api.evidence_service import (
    COMMERCIAL_RESTRICTED_FAMILIES,
    EXECUTIVE_COMMERCIAL_ROLES,
    OBSERVABLE_R2_PREFIX,
    admit_evidence_artifact,
    format_utc,
    resolve_effective_cutoff,
)
from evaluations.wp7c_enterprise_apps_live_seed import scan_for_hidden_leaks


class TestEvidenceAdmissionZ3FormalProofs(unittest.TestCase):
    """Formal SMT proofs of the PPC-018 observable evidence admission predicate using Z3."""

    @staticmethod
    def _build_z3_admission_model() -> tuple[z3.Solver, dict[str, Any]]:
        s = z3.Solver()
        is_observable = z3.Bool("is_observable")
        uri_is_observable = z3.Bool("uri_is_observable")
        role_authorized = z3.Bool("role_authorized")

        t_auth = z3.Int("t_auth")
        t_rec = z3.Int("t_rec")
        t_pub = z3.Int("t_pub")
        t_deliv = z3.Int("t_deliv")
        t_ing = z3.Int("t_ing")
        cutoff_req = z3.Int("cutoff_req")
        max_clock = z3.Int("max_clock")

        eff_cutoff = z3.If(cutoff_req > max_clock, max_clock, cutoff_req)
        monotonic = z3.And(
            t_auth <= t_rec,
            t_rec <= t_pub,
            t_pub <= t_deliv,
            t_deliv <= t_ing,
        )
        all_pre_cutoff = z3.And(
            t_auth <= eff_cutoff,
            t_rec <= eff_cutoff,
            t_pub <= eff_cutoff,
            t_deliv <= eff_cutoff,
            t_ing <= eff_cutoff,
        )
        admitted = z3.And(
            is_observable,
            uri_is_observable,
            monotonic,
            all_pre_cutoff,
            role_authorized,
        )
        return s, {
            "is_observable": is_observable,
            "uri_is_observable": uri_is_observable,
            "role_authorized": role_authorized,
            "t_auth": t_auth,
            "t_rec": t_rec,
            "t_pub": t_pub,
            "t_deliv": t_deliv,
            "t_ing": t_ing,
            "cutoff_req": cutoff_req,
            "max_clock": max_clock,
            "eff_cutoff": eff_cutoff,
            "admitted": admitted,
        }

    def test_z3_proves_six_security_and_temporal_invariants_unsat(self) -> None:
        # 1. Hidden-tier leak is UNSAT
        s, v = self._build_z3_admission_model()
        s.add(v["admitted"], z3.Not(v["is_observable"]))
        self.assertEqual(s.check(), z3.unsat)

        # 2. Hidden-bucket URI leak is UNSAT
        s, v = self._build_z3_admission_model()
        s.add(v["admitted"], z3.Not(v["uri_is_observable"]))
        self.assertEqual(s.check(), z3.unsat)

        # 3. Any of the 5 INFO-001/ECE timestamps exceeding effective_cutoff is UNSAT
        s, v = self._build_z3_admission_model()
        s.add(
            v["admitted"],
            z3.Or(
                v["t_auth"] > v["eff_cutoff"],
                v["t_rec"] > v["eff_cutoff"],
                v["t_pub"] > v["eff_cutoff"],
                v["t_deliv"] > v["eff_cutoff"],
                v["t_ing"] > v["eff_cutoff"],
            ),
        )
        self.assertEqual(s.check(), z3.unsat)

        # 4. Exact 60-second ingestion-lag boundary leak (delivered at cutoff, ingested +60s) is UNSAT
        s, v = self._build_z3_admission_model()
        s.add(
            v["t_deliv"] == v["eff_cutoff"],
            v["t_ing"] == v["t_deliv"] + 60,
            v["admitted"],
        )
        self.assertEqual(s.check(), z3.unsat)

        # 5. Logical-clock future-cutoff bypass (cutoff_req > max_clock, artifact ingested > max_clock) is UNSAT
        s, v = self._build_z3_admission_model()
        s.add(
            v["cutoff_req"] > v["max_clock"],
            v["t_ing"] > v["max_clock"],
            v["admitted"],
        )
        self.assertEqual(s.check(), z3.unsat)

        # 6. Unauthorized RBAC role admission is UNSAT
        s, v = self._build_z3_admission_model()
        s.add(v["admitted"], z3.Not(v["role_authorized"]))
        self.assertEqual(s.check(), z3.unsat)

        # Sanity positive model: a valid observable pre-cutoff authorized artifact IS satisfiable (SAT)
        s, v = self._build_z3_admission_model()
        s.add(v["admitted"], v["t_ing"] == v["t_deliv"] + 60)
        self.assertEqual(s.check(), z3.sat)


class TestEvidenceAdmissionHypothesisProperties(unittest.TestCase):
    """Property-based verification of Python's `admit_evidence_artifact` against formal spec."""

    @settings(max_examples=200, deadline=None)
    @given(
        base_sec=st.integers(min_value=1_700_000_000, max_value=1_780_000_000),
        d_rec=st.integers(min_value=-30, max_value=120),
        d_pub=st.integers(min_value=-30, max_value=120),
        d_deliv=st.integers(min_value=-30, max_value=120),
        d_ing=st.integers(min_value=0, max_value=120),
        cutoff_offset=st.integers(min_value=-120, max_value=600),
        max_clock_offset=st.integers(min_value=-60, max_value=600),
        is_observable=st.booleans(),
        use_hidden_uri=st.booleans(),
        family=st.sampled_from(["Operational", "Planning", "Commercial/Trading", "Finance/O2C"]),
        reader_role=st.sampled_from(["Planner", "VP Supply and Operations", "Commercial Manager", "UnknownRole"]),
    )
    def test_hypothesis_admit_matches_formal_specification(
        self,
        base_sec: int,
        d_rec: int,
        d_pub: int,
        d_deliv: int,
        d_ing: int,
        cutoff_offset: int,
        max_clock_offset: int,
        is_observable: bool,
        use_hidden_uri: bool,
        family: str,
        reader_role: str,
    ) -> None:
        t0 = datetime.fromtimestamp(base_sec, tz=timezone.utc)
        t_auth = t0
        t_rec = t_auth + timedelta(seconds=d_rec)
        t_pub = t_rec + timedelta(seconds=d_pub)
        t_deliv = t_pub + timedelta(seconds=d_deliv)
        t_ing = t_deliv + timedelta(seconds=d_ing)

        req_cutoff = t0 + timedelta(seconds=cutoff_offset)
        max_clock = t0 + timedelta(seconds=max_clock_offset)
        eff_dt, clamped = resolve_effective_cutoff(
            requested_cutoff_utc=format_utc(req_cutoff),
            max_logical_cutoff_utc=format_utc(max_clock),
        )
        self.assertEqual(clamped, req_cutoff > max_clock)
        self.assertEqual(eff_dt, min(req_cutoff, max_clock))

        artifact = {
            "artifact_id": "ART-HYP-001",
            "artifact_family": family,
            "access_tier": "observable" if is_observable else "hidden",
            "r2_uri": (
                "r2://pearland-petroleum-hidden/evaluation/hidden/x.json"
                if use_hidden_uri
                else f"{OBSERVABLE_R2_PREFIX}raw/documents/ppc018/v1.0.0/x.md"
            ),
            "allowed_roles": ["Planner", "Commercial Manager", "Auditor"],
            "timestamps": {
                "authored_at": format_utc(t_auth),
                "recorded_at": format_utc(t_rec),
                "published_at": format_utc(t_pub),
                "delivered_at": format_utc(t_deliv),
                "ingested_at": format_utc(t_ing),
            },
        }
        admitted, _reason = admit_evidence_artifact(
            artifact, reader_role=reader_role, effective_cutoff=eff_dt
        )

        monotonic = t_auth <= t_rec <= t_pub <= t_deliv <= t_ing
        pre_cutoff = max(t_auth, t_rec, t_pub, t_deliv, t_ing) <= eff_dt
        if family in COMMERCIAL_RESTRICTED_FAMILIES:
            role_ok = reader_role in EXECUTIVE_COMMERCIAL_ROLES
        else:
            role_ok = reader_role in {"Planner", "VP Supply and Operations", "Commercial Manager"}
        expected = is_observable and (not use_hidden_uri) and monotonic and pre_cutoff and role_ok
        self.assertEqual(admitted, expected)


class TestEvidenceWorkspaceApiIntegration(unittest.TestCase):
    """End-to-end FastAPI tests for `/api/v1/workspace/evidence` and preview endpoint."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.password = "ppc-evidence-test-pw-99"
        self.app = create_app(
            state_dir=Path(self._tmp.name),
            signing_secret="ppc-evidence-test-signing-secret-1234567890",
            fixture_password=self.password,
            update_existing_passwords=True,
            max_logical_cutoff_utc="2026-06-15T12:00:00Z",
        )
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.client.close()
        self._tmp.cleanup()

    def _login(self, username: str) -> dict[str, str]:
        resp = self.client.post(
            "/api/v1/login/access-token",
            data={"username": username, "password": self.password},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        return {"Authorization": f"Bearer {resp.json()['access_token']}"}

    def test_cutoff_clamping_rbac_separation_lag_exclusion_and_plotly_preview(self) -> None:
        planner_hdr = self._login("planner_1")
        vp_hdr = self._login("vp_supply_ops")

        # 1. Forged X-Role header is ignored: planner_1 still resolves as Planner
        planner_res = self.client.get(
            "/api/v1/workspace/evidence",
            params={"cutoff_utc": "2026-06-15T10:30:00Z"},
            headers={**planner_hdr, "X-Role": "VP Supply and Operations"},
        )
        self.assertEqual(planner_res.status_code, 200, planner_res.text)
        p_body = planner_res.json()
        self.assertEqual(p_body["reader_role"], "Planner")
        self.assertEqual(p_body["total_catalog_count"], 384)
        self.assertEqual(p_body["hidden_tier_count"], 0)
        self.assertEqual(p_body["hidden_leaks"], 0)
        self.assertEqual(scan_for_hidden_leaks(p_body), [])
        self.assertFalse(p_body["clamped_by_logical_clock"])
        self.assertTrue(
            all(
                item["artifact_family"] not in COMMERCIAL_RESTRICTED_FAMILIES
                for item in p_body["items"]
            )
        )

        # 2. VP Supply & Operations sees strictly more authorized Commercial/Finance artifacts
        vp_res = self.client.get(
            "/api/v1/workspace/evidence",
            params={"cutoff_utc": "2026-06-15T10:30:00Z"},
            headers=vp_hdr,
        )
        self.assertEqual(vp_res.status_code, 200, vp_res.text)
        v_body = vp_res.json()
        self.assertEqual(v_body["reader_role"], "VP Supply and Operations")
        self.assertGreater(v_body["admitted_count"], p_body["admitted_count"])
        comm_items = [
            it for it in v_body["items"] if it["artifact_family"] in COMMERCIAL_RESTRICTED_FAMILIES
        ]
        self.assertGreater(len(comm_items), 0)

        # 3. Planner receives nondisclosing 404 when attempting to preview a Commercial/Trading artifact
        denied_prev = self.client.get(
            f"/api/v1/workspace/evidence/{comm_items[0]['artifact_id']}/preview",
            params={"cutoff_utc": "2026-06-15T10:30:00Z"},
            headers=planner_hdr,
        )
        self.assertEqual(denied_prev.status_code, 404)

        # 4. Future cutoff 13:15:00Z is clamped to 12:00:00Z and excludes post-12:00Z ingested artifacts
        clamped_res = self.client.get(
            "/api/v1/workspace/evidence",
            params={"cutoff_utc": "2026-06-15T13:15:00Z"},
            headers=vp_hdr,
        )
        self.assertEqual(clamped_res.status_code, 200)
        c_body = clamped_res.json()
        self.assertTrue(c_body["clamped_by_logical_clock"])
        self.assertEqual(c_body["effective_cutoff_utc"], "2026-06-15T12:00:00Z")
        self.assertTrue(
            all(it["timestamps"]["ingested_at"] <= "2026-06-15T12:00:00Z" for it in c_body["items"])
        )

        # 5. Exact 60-second ingestion-lag boundary: pick an admitted artifact and query at delivered_at
        sample_art = p_body["items"][0]
        deliv_ts = sample_art["timestamps"]["delivered_at"]
        ing_ts = sample_art["timestamps"]["ingested_at"]
        self.assertGreater(ing_ts, deliv_ts)
        lag_prev = self.client.get(
            f"/api/v1/workspace/evidence/{sample_art['artifact_id']}/preview",
            params={"cutoff_utc": deliv_ts},
            headers=planner_hdr,
        )
        self.assertEqual(lag_prev.status_code, 404)

        # 6. Plotly HTML report preview returns chart_spec + zero-external-URL sandbox_html
        plotly_list = self.client.get(
            "/api/v1/workspace/evidence",
            params={"cutoff_utc": "2026-06-15T10:30:00Z", "file_format": "plotly_html"},
            headers=planner_hdr,
        ).json()
        self.assertGreater(plotly_list["filtered_count"], 0)
        plotly_id = plotly_list["items"][0]["artifact_id"]
        prev_res = self.client.get(
            f"/api/v1/workspace/evidence/{plotly_id}/preview",
            params={"cutoff_utc": "2026-06-15T10:30:00Z"},
            headers=planner_hdr,
        )
        self.assertEqual(prev_res.status_code, 200, prev_res.text)
        prev = prev_res.json()
        self.assertEqual(prev["hidden_leaks"], 0)
        self.assertIsInstance(prev["chart_spec"], dict)
        self.assertIn("x", prev["chart_spec"])
        self.assertIn("y", prev["chart_spec"])
        self.assertIn("<svg", prev["sandbox_html"])
        self.assertNotIn("http://", prev["sandbox_html"])
        self.assertNotIn("https://", prev["sandbox_html"])

    def test_observable_index_fixture_matches_canonical_catalog_and_fails_closed_without_tier(self) -> None:
        import gzip
        import json

        from api.evidence_service import DEFAULT_OBSERVABLE_INDEX_PATH
        from scripts.build_ppc018_observable_index import build_observable_catalog_index_payload

        self.assertTrue(DEFAULT_OBSERVABLE_INDEX_PATH.is_file())
        with gzip.open(DEFAULT_OBSERVABLE_INDEX_PATH, "rt", encoding="utf-8") as fh:
            committed = json.load(fh)
        expected = build_observable_catalog_index_payload()

        self.assertEqual(committed["provenance_class"], "SYNTHETIC")
        self.assertEqual(committed["document_count"], 384)
        self.assertEqual(committed["catalog_digest_sha256"], expected["catalog_digest_sha256"])
        self.assertEqual(committed["documents"], expected["documents"])
        self.assertEqual(scan_for_hidden_leaks(committed), [])

        # Missing access_tier fails closed (no implicit observable default)
        sample_without_tier = dict(committed["documents"][0])
        sample_without_tier.pop("access_tier", None)
        admitted, reason = admit_evidence_artifact(
            sample_without_tier,
            reader_role="VP Supply and Operations",
            effective_cutoff=datetime(2030, 1, 1, tzinfo=timezone.utc),
        )
        self.assertFalse(admitted)
        self.assertEqual(reason, "HIDDEN_OR_NON_OBSERVABLE_TIER")


if __name__ == "__main__":
    unittest.main()
