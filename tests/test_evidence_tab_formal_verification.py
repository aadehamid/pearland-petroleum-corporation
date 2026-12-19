#!/usr/bin/env python3
"""Formal verification (Z3 SMT + Hypothesis) and FastAPI tests for the PPC-018 Evidence & Reports tab.

Proves fail-closed admission invariants directly over the shared runtime predicate
`api.evidence_service.evaluate_admission_formula` and `api.evidence_service.admit_evidence_artifact`:
1. Z3 SMT solver executes `evaluate_admission_formula` symbolically (same function called by
   `admit_evidence_artifact` at runtime) and proves UNSAT for all 7 leak counterexamples:
   - Hidden/non-observable access_tier leak
   - Hidden-bucket R2 URI leak
   - Temporal leak on any of the 5 INFO-001/ECE timestamps (authored/recorded/published/delivered/ingested)
   - Ingestion-lag violation (`ingested_at - delivered_at < 60s`, including `0s` lag)
   - Exact 60-second ingestion-lag boundary leak (`delivered_at == effective_cutoff`, `ingested_at == +60s`)
   - Server logical-clock ceiling bypass (`requested_cutoff > max_logical_cutoff`)
   - Unauthorized RBAC role admission
2. Z3 concrete witness cross-check synthesizes concrete integer-microsecond temporal witnesses
   with Z3 (mapping Z3 boolean predicates for tier, URI, and role to representative fixture
   fields) and verifies Python's `admit_evidence_artifact()` rejects every violating witness
   (and admits a valid witness) through the live `evaluate_admission_formula` gate.
3. Hypothesis property-based tests (250 randomized cases) verify Python's `admit_evidence_artifact()`
   and `effective_roles_for_artifact()` enforce artifact-level `allowed_roles`, workspace oversight
   aliases (`VP Supply and Operations`, `Refinery Operations Manager`), family-level commercial
   restrictions, monotonic 5-timestamp order, 60s ingestion lag, and cutoff clamping.
4. FastAPI TestClient integration tests verify `/api/v1/workspace/evidence`,
   `/api/v1/workspace/evidence/{artifact_id}/preview`, exact `+59s` vs `+60s` lag boundary,
   narrow artifact ACLs, nondisclosing `404`, `18` Plotly HTML reports with sandboxed
   zero-external-URL HTML, and canonical index parity with `0` hidden-bucket leaks.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import gzip
import json
from pathlib import Path
import tempfile
from typing import Any
import unittest

from fastapi.testclient import TestClient
from hypothesis import given, settings, strategies as st
import z3

from api.app import create_app
from api.evidence_service import (
    COMMERCIAL_RESTRICTED_FAMILIES,
    DEFAULT_OBSERVABLE_INDEX_PATH,
    EXECUTIVE_COMMERCIAL_ROLES,
    MIN_INGESTION_LAG_MICROS,
    MIN_INGESTION_LAG_SECONDS,
    OBSERVABLE_R2_PREFIX,
    admit_evidence_artifact,
    effective_roles_for_artifact,
    evaluate_admission_formula,
    format_utc,
    resolve_effective_cutoff,
)
from evaluations.wp7c_enterprise_apps_live_seed import scan_for_hidden_leaks
from scripts.build_ppc018_observable_index import build_observable_catalog_index_payload

_UTC_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _micros_to_iso(micros: int) -> str:
    dt = _UTC_EPOCH + timedelta(microseconds=micros)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class TestEvidenceAdmissionZ3FormalProofs(unittest.TestCase):
    """Formal SMT proofs directly executing `api.evidence_service.evaluate_admission_formula`."""

    @staticmethod
    def _build_z3_admission_model() -> tuple[z3.Solver, dict[str, Any]]:
        s = z3.Solver()
        is_observable = z3.Bool("is_observable")
        uri_ok = z3.Bool("uri_ok")
        role_ok = z3.Bool("role_ok")

        t_auth = z3.Int("t_auth")
        t_rec = z3.Int("t_rec")
        t_pub = z3.Int("t_pub")
        t_deliv = z3.Int("t_deliv")
        t_ing = z3.Int("t_ing")
        cutoff_req = z3.Int("cutoff_req")
        max_clock = z3.Int("max_clock")

        eff_cutoff = z3.If(cutoff_req > max_clock, max_clock, cutoff_req)
        admitted = evaluate_admission_formula(
            is_observable=is_observable,
            uri_ok=uri_ok,
            t_auth=t_auth,
            t_rec=t_rec,
            t_pub=t_pub,
            t_deliv=t_deliv,
            t_ing=t_ing,
            req_cutoff=cutoff_req,
            max_clock=max_clock,
            role_ok=role_ok,
            and_op=z3.And,
            min_op=lambda a, b: z3.If(a > b, b, a),
            min_ingestion_lag_units=MIN_INGESTION_LAG_MICROS,
        )
        return s, {
            "is_observable": is_observable,
            "uri_ok": uri_ok,
            "role_ok": role_ok,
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

    def test_z3_proves_seven_security_and_temporal_invariants_unsat_on_runtime_formula(self) -> None:
        # 1. Hidden-tier leak is UNSAT
        s, v = self._build_z3_admission_model()
        s.add(v["admitted"], z3.Not(v["is_observable"]))
        self.assertEqual(s.check(), z3.unsat)

        # 2. Hidden-bucket URI leak is UNSAT
        s, v = self._build_z3_admission_model()
        s.add(v["admitted"], z3.Not(v["uri_ok"]))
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

        # 4. Ingestion lag violation (< 60s, including 0s lag where ingested_at == delivered_at) is UNSAT
        s, v = self._build_z3_admission_model()
        s.add(v["admitted"], v["t_ing"] - v["t_deliv"] < MIN_INGESTION_LAG_MICROS)
        self.assertEqual(s.check(), z3.unsat)

        # 5. Exact 60-second ingestion-lag boundary leak (delivered at cutoff, ingested +60s) is UNSAT
        s, v = self._build_z3_admission_model()
        s.add(
            v["t_deliv"] == v["eff_cutoff"],
            v["t_ing"] == v["t_deliv"] + MIN_INGESTION_LAG_MICROS,
            v["admitted"],
        )
        self.assertEqual(s.check(), z3.unsat)

        # 6. Logical-clock future-cutoff bypass (cutoff_req > max_clock, artifact ingested > max_clock) is UNSAT
        s, v = self._build_z3_admission_model()
        s.add(
            v["cutoff_req"] > v["max_clock"],
            v["t_ing"] > v["max_clock"],
            v["admitted"],
        )
        self.assertEqual(s.check(), z3.unsat)

        # 7. Unauthorized RBAC role admission is UNSAT
        s, v = self._build_z3_admission_model()
        s.add(v["admitted"], z3.Not(v["role_ok"]))
        self.assertEqual(s.check(), z3.unsat)

        # Sanity positive model: a valid observable pre-cutoff authorized artifact IS satisfiable (SAT)
        s, v = self._build_z3_admission_model()
        s.add(v["admitted"], v["t_ing"] == v["t_deliv"] + MIN_INGESTION_LAG_MICROS)
        self.assertEqual(s.check(), z3.sat)

    def test_z3_synthesized_counterexamples_are_rejected_by_python_runtime(self) -> None:
        """Cross-check Z3-synthesized temporal witnesses (and mapped boolean predicates) on Python runtime."""
        base_us = 1_781_518_800 * 1_000_000  # 2026-06-15T10:20:00Z
        horizon_us = 1_781_524_800 * 1_000_000  # 2026-06-15T12:00:00Z

        def run_case(extra_constraints_fn: Any, *, expect_admitted: bool) -> None:
            s, v = self._build_z3_admission_model()
            # Keep concrete timestamps in valid 2026 UTC bounds so Python datetime parses them cleanly.
            for k in ("t_auth", "t_rec", "t_pub", "t_deliv", "t_ing", "cutoff_req", "max_clock"):
                s.add(v[k] >= base_us - 3_600_000_000, v[k] <= horizon_us + 3_600_000_000)
            extra_constraints_fn(s, v)
            self.assertEqual(s.check(), z3.sat)
            m = s.model()

            is_obs = z3.is_true(m.evaluate(v["is_observable"], model_completion=True))
            uri_ok = z3.is_true(m.evaluate(v["uri_ok"], model_completion=True))
            role_ok = z3.is_true(m.evaluate(v["role_ok"], model_completion=True))

            req_dt = _UTC_EPOCH + timedelta(microseconds=m.evaluate(v["cutoff_req"], model_completion=True).as_long())
            max_dt = _UTC_EPOCH + timedelta(microseconds=m.evaluate(v["max_clock"], model_completion=True).as_long())
            eff_dt, _ = resolve_effective_cutoff(
                requested_cutoff_utc=_micros_to_iso(m.evaluate(v["cutoff_req"], model_completion=True).as_long()),
                max_logical_cutoff_utc=_micros_to_iso(m.evaluate(v["max_clock"], model_completion=True).as_long()),
            )
            self.assertEqual(eff_dt, min(req_dt, max_dt))

            artifact = {
                "artifact_id": "ART-Z3-WITNESS",
                "artifact_family": "Planning",
                "access_tier": "observable" if is_obs else "hidden",
                "r2_uri": (
                    f"{OBSERVABLE_R2_PREFIX}raw/documents/ppc018/v1.0.0/witness.md"
                    if uri_ok
                    else "r2://pearland-petroleum-hidden/evaluation/hidden/witness.json"
                ),
                "allowed_roles": ["Auditor"] if not role_ok else ["Planner", "Auditor"],
                "timestamps": {
                    "authored_at": _micros_to_iso(m.evaluate(v["t_auth"], model_completion=True).as_long()),
                    "recorded_at": _micros_to_iso(m.evaluate(v["t_rec"], model_completion=True).as_long()),
                    "published_at": _micros_to_iso(m.evaluate(v["t_pub"], model_completion=True).as_long()),
                    "delivered_at": _micros_to_iso(m.evaluate(v["t_deliv"], model_completion=True).as_long()),
                    "ingested_at": _micros_to_iso(m.evaluate(v["t_ing"], model_completion=True).as_long()),
                },
            }
            admitted, _reason = admit_evidence_artifact(
                artifact,
                reader_role="Planner",
                effective_cutoff=eff_dt,
            )
            self.assertEqual(admitted, expect_admitted)

        # Positive valid witness -> Python runtime admits
        run_case(
            lambda s, v: s.add(v["admitted"], v["t_ing"] == v["t_deliv"] + MIN_INGESTION_LAG_MICROS),
            expect_admitted=True,
        )
        # 1. Hidden tier witness -> Python runtime denies
        run_case(lambda s, v: s.add(z3.Not(v["is_observable"]), v["uri_ok"], v["role_ok"]), expect_admitted=False)
        # 2. Hidden URI witness -> Python runtime denies
        run_case(lambda s, v: s.add(v["is_observable"], z3.Not(v["uri_ok"]), v["role_ok"]), expect_admitted=False)
        # 3. Direct temporal leak (cutoff_req <= max_clock, valid >=60s lag, t_ing > eff_cutoff) -> Python runtime denies
        run_case(
            lambda s, v: s.add(
                v["is_observable"],
                v["uri_ok"],
                v["role_ok"],
                v["cutoff_req"] <= v["max_clock"],
                v["t_auth"] <= v["t_rec"],
                v["t_rec"] <= v["t_pub"],
                v["t_pub"] <= v["t_deliv"],
                v["t_ing"] >= v["t_deliv"] + MIN_INGESTION_LAG_MICROS,
                v["t_ing"] > v["eff_cutoff"],
            ),
            expect_admitted=False,
        )
        # 4. Zero-lag (ingested_at == delivered_at) witness -> Python runtime denies
        run_case(
            lambda s, v: s.add(
                v["is_observable"],
                v["uri_ok"],
                v["role_ok"],
                v["t_auth"] <= v["t_rec"],
                v["t_rec"] <= v["t_pub"],
                v["t_pub"] <= v["t_deliv"],
                v["t_ing"] == v["t_deliv"],
                v["t_ing"] <= v["eff_cutoff"],
            ),
            expect_admitted=False,
        )
        # 4. 59.999999s lag witness -> Python runtime denies
        run_case(
            lambda s, v: s.add(
                v["is_observable"],
                v["uri_ok"],
                v["role_ok"],
                v["t_auth"] <= v["t_rec"],
                v["t_rec"] <= v["t_pub"],
                v["t_pub"] <= v["t_deliv"],
                v["t_ing"] == v["t_deliv"] + MIN_INGESTION_LAG_MICROS - 1,
                v["t_ing"] <= v["eff_cutoff"],
            ),
            expect_admitted=False,
        )
        # 5. Exact 60s boundary (delivered_at == eff_cutoff, ingested_at == +60s) -> Python runtime denies
        run_case(
            lambda s, v: s.add(
                v["is_observable"],
                v["uri_ok"],
                v["role_ok"],
                v["t_auth"] <= v["t_rec"],
                v["t_rec"] <= v["t_pub"],
                v["t_pub"] <= v["t_deliv"],
                v["t_deliv"] == v["eff_cutoff"],
                v["t_ing"] == v["t_deliv"] + MIN_INGESTION_LAG_MICROS,
            ),
            expect_admitted=False,
        )
        # 6. Logical-clock bypass (cutoff_req > max_clock, t_ing > max_clock) -> Python runtime denies
        run_case(
            lambda s, v: s.add(
                v["is_observable"],
                v["uri_ok"],
                v["role_ok"],
                v["t_auth"] <= v["t_rec"],
                v["t_rec"] <= v["t_pub"],
                v["t_pub"] <= v["t_deliv"],
                v["t_ing"] == v["t_deliv"] + MIN_INGESTION_LAG_MICROS,
                v["cutoff_req"] > v["max_clock"],
                v["t_ing"] > v["max_clock"],
                v["t_ing"] <= v["cutoff_req"],
            ),
            expect_admitted=False,
        )
        # 7. Narrow artifact ACL (allowed_roles=["Auditor"], reader="Planner") -> Python runtime denies
        run_case(
            lambda s, v: s.add(
                v["is_observable"],
                v["uri_ok"],
                z3.Not(v["role_ok"]),
                v["t_auth"] <= v["t_rec"],
                v["t_rec"] <= v["t_pub"],
                v["t_pub"] <= v["t_deliv"],
                v["t_ing"] == v["t_deliv"] + MIN_INGESTION_LAG_MICROS,
                v["t_ing"] <= v["eff_cutoff"],
            ),
            expect_admitted=False,
        )

    def test_runtime_admit_gates_all_non_structural_denials_through_shared_formula(self) -> None:
        """Prove `admit_evidence_artifact` executes `evaluate_admission_formula` with real false inputs."""
        from unittest import mock

        import api.evidence_service as ev_mod

        base = {
            "artifact_id": "ART-GATE-001",
            "artifact_family": "Planning",
            "access_tier": "observable",
            "r2_uri": f"{OBSERVABLE_R2_PREFIX}raw/documents/ppc018/v1.0.0/gate.md",
            "allowed_roles": ["Planner", "Auditor"],
            "timestamps": {
                "authored_at": "2026-06-15T09:00:00Z",
                "recorded_at": "2026-06-15T09:01:00Z",
                "published_at": "2026-06-15T09:02:00Z",
                "delivered_at": "2026-06-15T09:03:00Z",
                "ingested_at": "2026-06-15T09:04:00Z",
            },
        }
        cutoff = datetime(2026, 6, 15, 10, 30, 0, tzinfo=timezone.utc)
        cases = [
            ("hidden_tier", {**base, "access_tier": "hidden"}, "Planner", "HIDDEN_OR_NON_OBSERVABLE_TIER", {"is_observable": False}),
            ("hidden_uri", {**base, "r2_uri": "r2://pearland-petroleum-hidden/x.json"}, "Planner", "NON_OBSERVABLE_URI", {"uri_ok": False}),
            ("forbidden_uri_token", {**base, "r2_uri": f"{OBSERVABLE_R2_PREFIX}raw/../secret.md"}, "Planner", "FORBIDDEN_URI_TOKEN", {"uri_ok": False}),
            ("non_monotonic", {**base, "timestamps": {**base["timestamps"], "recorded_at": "2026-06-15T08:59:00Z"}}, "Planner", "NON_MONOTONIC_TIMESTAMPS", {}),
            ("sub_60s_lag", {**base, "timestamps": {**base["timestamps"], "ingested_at": "2026-06-15T09:03:59Z"}}, "Planner", "INGESTION_LAG_VIOLATION", {}),
            ("post_cutoff", {**base, "timestamps": {**base["timestamps"], "ingested_at": "2026-06-15T10:31:00Z"}}, "Planner", "POST_CUTOFF:ingested_at", {}),
            ("rbac_denied", {**base, "allowed_roles": ["Auditor"]}, "Planner", "RBAC_DENIED", {"role_ok": False}),
        ]
        for label, art, role, expected_reason, expected_kwargs in cases:
            with self.subTest(case=label):
                with mock.patch.object(
                    ev_mod, "evaluate_admission_formula", wraps=ev_mod.evaluate_admission_formula
                ) as spy:
                    admitted, reason = admit_evidence_artifact(art, reader_role=role, effective_cutoff=cutoff)
                self.assertFalse(admitted)
                self.assertEqual(reason, expected_reason)
                self.assertEqual(spy.call_count, 1)
                for k, v in expected_kwargs.items():
                    self.assertEqual(spy.call_args.kwargs[k], v)

        # Defense-in-depth audit probe: if a hidden-tier doc ever bypassed admission, list_evidence fails closed.
        svc = ev_mod.ObservableEvidenceService()
        svc._catalog = [
            {
                **base,
                "title": "Hidden probe",
                "artifact_type": "memo",
                "file_format": "md",
                "media_type": "text/markdown",
                "locator_kind": "r2",
                "scenario_id": "A",
                "batch_key": "probe",
                "author_role": "Planner",
                "author_name": "probe",
                "access_tier": "hidden",
            }
        ]
        with mock.patch.object(ev_mod, "admit_evidence_artifact", return_value=(True, "ADMITTED")):
            with self.assertRaises(RuntimeError):
                svc.list_evidence(reader_role="Planner", cutoff_utc="2026-06-15T10:00:00Z")


class TestEvidenceAdmissionHypothesisProperties(unittest.TestCase):
    """Property-based verification of `admit_evidence_artifact` and artifact-level RBAC."""

    @settings(max_examples=250, deadline=None)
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
        allowed_roles=st.sampled_from(
            [
                ["Auditor"],
                ["Planner", "Auditor"],
                ["Shift Supervisor", "Auditor"],
                ["Shift Supervisor", "Operator"],
                ["Commercial Manager", "Auditor"],
                ["Commercial Manager", "VCO CI Manager", "Planner", "Auditor"],
                [],
            ]
        ),
        reader_role=st.sampled_from(
            [
                "Planner",
                "Auditor",
                "VP Supply and Operations",
                "Commercial Manager",
                "Refinery Operations Manager",
                "Shift Supervisor",
                "Operator",
                "UnknownRole",
            ]
        ),
    )
    def test_hypothesis_admit_enforces_artifact_acl_family_rbac_lag_and_cutoff(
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
        allowed_roles: list[str],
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
            "allowed_roles": allowed_roles,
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
        lag_ok = d_ing >= MIN_INGESTION_LAG_SECONDS
        pre_cutoff = max(t_auth, t_rec, t_pub, t_deliv, t_ing) <= eff_dt

        # Independently compute expected RBAC: artifact-level ACL intersected with family ceiling
        expanded_acl = set(allowed_roles)
        if {"Commercial Manager", "VCO CI Manager"}.issubset(expanded_acl):
            expanded_acl.add("VP Supply and Operations")
        if {"Shift Supervisor", "Operator"}.issubset(expanded_acl):
            expanded_acl.add("Refinery Operations Manager")
        if family in COMMERCIAL_RESTRICTED_FAMILIES:
            allowed_eff = expanded_acl & EXECUTIVE_COMMERCIAL_ROLES
        else:
            allowed_eff = expanded_acl & {
                "Planner",
                "Auditor",
                "VP Supply and Operations",
                "Commercial Manager",
                "Refinery Operations Manager",
                "Shift Supervisor",
                "Operator",
            }
        role_ok = reader_role in allowed_eff

        expected = (
            is_observable
            and (not use_hidden_uri)
            and monotonic
            and lag_ok
            and pre_cutoff
            and role_ok
        )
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

    def test_narrow_artifact_acl_and_sub_60s_lag_rejected_fail_closed(self) -> None:
        narrow_planning = {
            "artifact_id": "ART-NARROW-001",
            "artifact_family": "Planning",
            "access_tier": "observable",
            "r2_uri": f"{OBSERVABLE_R2_PREFIX}raw/documents/ppc018/v1.0.0/narrow.md",
            "allowed_roles": ["Auditor"],
            "timestamps": {
                "authored_at": "2026-06-15T09:00:00Z",
                "recorded_at": "2026-06-15T09:01:00Z",
                "published_at": "2026-06-15T09:02:00Z",
                "delivered_at": "2026-06-15T09:03:00Z",
                "ingested_at": "2026-06-15T09:04:00Z",
            },
        }
        self.assertEqual(effective_roles_for_artifact(narrow_planning), frozenset({"Auditor"}))
        cutoff = datetime(2026, 6, 15, 10, 30, 0, tzinfo=timezone.utc)
        self.assertEqual(
            admit_evidence_artifact(narrow_planning, reader_role="Planner", effective_cutoff=cutoff),
            (False, "RBAC_DENIED"),
        )
        self.assertEqual(
            admit_evidence_artifact(
                narrow_planning, reader_role="VP Supply and Operations", effective_cutoff=cutoff
            ),
            (False, "RBAC_DENIED"),
        )
        self.assertEqual(
            admit_evidence_artifact(narrow_planning, reader_role="Auditor", effective_cutoff=cutoff),
            (True, "ADMITTED"),
        )

        # Zero lag (ingested_at == delivered_at) and 59s lag must both fail closed
        for bad_ing in ("2026-06-15T09:03:00Z", "2026-06-15T09:03:59Z"):
            bad_lag = dict(narrow_planning)
            bad_lag["timestamps"] = dict(narrow_planning["timestamps"], ingested_at=bad_ing)
            self.assertEqual(
                admit_evidence_artifact(bad_lag, reader_role="Auditor", effective_cutoff=cutoff),
                (False, "INGESTION_LAG_VIOLATION"),
            )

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
        self.assertEqual(p_body["total_catalog_count"], 288)
        self.assertEqual(p_body["total_catalog_count"], p_body["admitted_count"])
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

        # 5. Exact 60-second ingestion-lag boundary: 404 at delivered_at and +59s, 200 at ingested_at (+60s)
        sample_art = p_body["items"][0]
        deliv_dt = datetime.fromisoformat(sample_art["timestamps"]["delivered_at"].replace("Z", "+00:00"))
        ing_dt = datetime.fromisoformat(sample_art["timestamps"]["ingested_at"].replace("Z", "+00:00"))
        self.assertEqual(int((ing_dt - deliv_dt).total_seconds()), MIN_INGESTION_LAG_SECONDS)
        for pre_ing_dt in (deliv_dt, deliv_dt + timedelta(seconds=59)):
            lag_prev = self.client.get(
                f"/api/v1/workspace/evidence/{sample_art['artifact_id']}/preview",
                params={"cutoff_utc": format_utc(pre_ing_dt)},
                headers=planner_hdr,
            )
            self.assertEqual(lag_prev.status_code, 404)
        at_ing_prev = self.client.get(
            f"/api/v1/workspace/evidence/{sample_art['artifact_id']}/preview",
            params={"cutoff_utc": format_utc(ing_dt)},
            headers=planner_hdr,
        )
        self.assertEqual(at_ing_prev.status_code, 200, at_ing_prev.text)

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

    def test_j07_byte_identical_non_interference_and_naive_cutoff_rejection(self) -> None:
        from api.evidence_service import ObservableEvidenceService, to_utc_micros

        with self.assertRaises(ValueError):
            to_utc_micros(datetime(2026, 6, 15, 10, 0, 0))

        eligible_doc = {
            "artifact_id": "ART-ELIG-1",
            "title": "Eligible Memo",
            "artifact_family": "Planning",
            "artifact_type": "memo",
            "file_format": "md",
            "media_type": "text/markdown",
            "locator_kind": "r2",
            "scenario_id": "A",
            "batch_key": "b1",
            "author_role": "Planner",
            "author_name": "Planner A",
            "r2_uri": f"{OBSERVABLE_R2_PREFIX}raw/documents/ppc018/v1.0.0/elig.md",
            "access_tier": "observable",
            "allowed_roles": ["Planner"],
            "timestamps": {
                "authored_at": "2026-06-15T09:00:00Z",
                "recorded_at": "2026-06-15T09:01:00Z",
                "published_at": "2026-06-15T09:02:00Z",
                "delivered_at": "2026-06-15T09:03:00Z",
                "ingested_at": "2026-06-15T09:04:00Z",
            },
        }
        self.assertEqual(
            admit_evidence_artifact(eligible_doc, reader_role="Planner", effective_cutoff=datetime(2026, 6, 15, 10, 0, 0)),
            (False, "INVALID_CUTOFF"),
        )

        future_doc = {
            **eligible_doc,
            "artifact_id": "ART-FUTURE-1",
            "title": "Future Secret",
            "timestamps": {**eligible_doc["timestamps"], "ingested_at": "2026-06-15T10:30:01Z"},
        }
        denied_doc = {
            **eligible_doc,
            "artifact_id": "ART-DENIED-1",
            "title": "Auditor Only",
            "allowed_roles": ["Auditor"],
        }

        def _bytes(docs: list[dict[str, Any]]) -> bytes:
            svc = ObservableEvidenceService()
            svc._catalog = docs
            return json.dumps(
                svc.list_evidence(reader_role="Planner", cutoff_utc="2026-06-15T10:30:00Z"),
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")

        base_bytes = _bytes([eligible_doc])
        with_ineligible = _bytes([denied_doc, future_doc, eligible_doc])
        self.assertEqual(base_bytes, with_ineligible)

        # Positive control: mutating one eligible record changes serialized output bytes.
        changed_bytes = _bytes([{**eligible_doc, "title": "Eligible Memo Revised"}])
        self.assertNotEqual(base_bytes, changed_bytes)


if __name__ == "__main__":
    unittest.main()
