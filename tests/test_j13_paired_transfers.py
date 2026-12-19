#!/usr/bin/env python3
"""Tests for J13 (#134): atomic paired-side inventory transfers."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from generators import equations as eq
from generators.paired_transfer import (
    BalancePair,
    PairedTransferState,
    RouteSpec,
    TransferLeg,
    TransitEntry,
    apply_transfer_batch,
    check_certification_route_binding,
    check_route_conservation,
    check_sulfur_bounds,
    classify_movement_idempotency,
    compute_four_dispositions,
    reconcile_route,
    reconcile_tank,
)
from generators.world_checkpoint import TankState, WorldState
from generators.world_kernel import RefineryWorldKernel
from integration.edi_adoption import EDIAdoptionRegistry, canonical_cfg0_digest


T0 = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
SG_ULSD = 0.840
WORLD_ID = "WORLD-PPC-V1"


def _default_line_params() -> dict[str, float]:
    return {
        "diameter_m": 0.25,
        "length_m": 100.0,
        "roughness_m": 4.5e-5,
        "k_fittings": 2.0,
        "delta_z_m": 1.0,
        "delta_p_pa": 10000.0,
        "viscosity_pa_s": 0.002,
        "pump_h0_m": 50.0,
        "pump_cp_s2_m5": 100.0,
    }


def _make_kernel(
    tanks: dict[str, tuple[float, float, float]],
    *,
    branch_id: str = "baseline",
    start_time: datetime = T0,
) -> RefineryWorldKernel:
    """Build a RefineryWorldKernel with tanks specified as `(min_bbl, max_bbl, mass_kg)`."""
    tank_states = {
        tid: TankState(
            tank_id=tid,
            min_bbl=lo,
            max_bbl=hi,
            sg_60_60=SG_ULSD,
            mass_kg=mass,
        )
        for tid, (lo, hi, mass) in tanks.items()
    }
    ws = WorldState(
        world_version="v1",
        branch_id=branch_id,
        root_seed=42,
        current_time_utc=start_time,
        tanks=tank_states,
    )
    return RefineryWorldKernel(ws)


def _make_state(
    tanks: dict[str, tuple[float, float, float]],
    *,
    sulfur_fracs: dict[str, float] | None = None,
    branch_id: str = "baseline",
) -> PairedTransferState:
    kernel = _make_kernel(tanks, branch_id=branch_id)
    fracs = sulfur_fracs or {}
    element_balances = {
        tid: mass * fracs.get(tid, 0.01) for tid, (_, _, mass) in tanks.items()
    }
    return PairedTransferState(kernel, element_balances=element_balances)


def _treatment_for_grade(grade: str) -> str:
    if grade == "CRUDE_FEEDSTOCK":
        return "CRUDE_ASSAY_VERIFIED"
    if grade == "ULSD":
        return "DHT_HYDROTREATED"
    return "NHT_TREATED"


def _valid_j08_kwargs(
    *,
    route: str = "TK-SRC->TERM-01",
    grade: str = "ULSD",
    treatment: str | None = None,
    branch_id: str = "baseline",
    quantity_bbl: float = 100.0,
) -> dict:
    tx = treatment if treatment is not None else _treatment_for_grade(grade)
    return {
        "lot_id": "LOT-J13",
        "sample_lot_id": "LOT-J13",
        "sample_id": "SMP-1",
        "assay_revision": 1,
        "disposition_lot_id": "LOT-J13",
        "disposition_sample_id": "SMP-1",
        "disposition_assay_revision": 1,
        "disposition_id": "DISP-1",
        "disposition_status": "RELEASE",
        "branch_id": branch_id,
        "disposition_branch_id": branch_id,
        "route": route,
        "disposition_route": route,
        "treatment": tx,
        "disposition_treatment": tx,
        "grade": grade,
        "required_methods": ["ASTM_D5453"],
        "observed_methods": ["ASTM_D5453"],
        "quantity_bbl": quantity_bbl,
        "basis_denominator": 1000.0,
        "quantity_basis": "NET_STD_BBL_60F",
        "assay_passed": True,
        "spec_gate_passed": True,
        "assay_time_utc": "2026-06-15T10:00:00Z",
        "disposition_time_utc": "2026-06-15T10:30:00Z",
        "release_time_utc": "2026-06-15T11:00:00Z",
        "as_of_utc": "2026-06-15T11:30:00Z",
        "is_retest_failed": False,
        "is_superseded": False,
        "is_disputed": False,
        "certificate_stale": False,
    }


def _route_spec(
    route_id: str,
    source_id: str,
    destination_id: str,
    *,
    transit_delay_s: float = 0.0,
    loss_fraction: float = 0.0,
    diversion_sink_id: str | None = None,
    allowed_grade: str = "ULSD",
    line_params: dict[str, float] | None = None,
) -> RouteSpec:
    return RouteSpec(
        route_id=route_id,
        source_id=source_id,
        destination_id=destination_id,
        transit_delay_s=transit_delay_s,
        loss_fraction=loss_fraction,
        diversion_sink_id=diversion_sink_id,
        allowed_grade=allowed_grade,
        line_params=_default_line_params() if line_params is None else line_params,
    )


def _cert_leg(
    movement_id: str,
    route: RouteSpec,
    requested_rate_kg_s: float,
    duration_s: float,
    sulfur_wt_frac: float,
    sg_60_60: float = SG_ULSD,
    *,
    crossing_rule: str = "block",
    operating_state: str = "RUNNING",
    certification_passed: bool = True,
    certification_kwargs: dict | None = None,
    branch_id: str = "baseline",
    quantity_bbl: float = 100.0,
) -> TransferLeg:
    ckw = (
        certification_kwargs
        if certification_kwargs is not None
        else _valid_j08_kwargs(
            route=f"{route.source_id}->{route.destination_id}",
            grade=route.allowed_grade,
            branch_id=branch_id,
            quantity_bbl=quantity_bbl,
        )
    )
    return TransferLeg(
        movement_id=movement_id,
        route_id=route.route_id,
        requested_rate_kg_s=requested_rate_kg_s,
        duration_s=duration_s,
        sulfur_wt_frac=sulfur_wt_frac,
        sg_60_60=sg_60_60,
        crossing_rule=crossing_rule,
        operating_state=operating_state,
        certification_passed=certification_passed,
        certification_kwargs=ckw,
    )


def _edges_for_routes(routes: dict[str, RouteSpec]) -> list[tuple[str, str]]:
    edges: set[tuple[str, str]] = set()
    for r in routes.values():
        edges.add((r.source_id, r.destination_id))
        if r.diversion_sink_id is not None:
            edges.add((r.destination_id, r.diversion_sink_id))
    return sorted(edges)


def _adopt_test_cfg0(
    reg: EDIAdoptionRegistry,
    tmp_dir: Path,
    *,
    world_id: str = WORLD_ID,
    branch_id: str = "baseline",
    edges: list[tuple[str, str]] = (("TK-SRC", "TERM-01"),),
    effective_at_utc: str = "2026-06-15T00:00:00Z",
    known_at_utc: str = "2026-06-15T00:00:00Z",
    request_id: str | None = None,
) -> None:
    nodes = sorted({t for edge in edges for t in edge})
    topo = {
        "configuration_id": "CFG-0",
        "site_id": "SITE-REF-A",
        "equipment": [{"tag": n, "class": "StorageTank"} for n in nodes],
        "piping_connections": [
            {"id": f"L-{idx}", "from": s, "to": d, "pumps": []}
            for idx, (s, d) in enumerate(edges, start=1)
        ],
    }
    cfg_path = tmp_dir / "cfg0.json"
    cfg_path.write_text(json.dumps(topo, sort_keys=True), encoding="utf-8")
    digest = canonical_cfg0_digest(topo)
    res = reg.adopt_cfg0_topology(
        cfg_path,
        request_id=request_id or f"REQ-{branch_id}",
        world_id=world_id,
        branch_id=branch_id,
        authorized_actor="usr-ops",
        expected_cfg0_digest=digest,
        effective_at_utc=effective_at_utc,
        known_at_utc=known_at_utc,
        pin_source="pinned_manifest",
    )
    assert res["outcome"] == "ADOPTED", res


def _apply_with_edi(
    state: PairedTransferState,
    legs: list[TransferLeg],
    *,
    routes: dict[str, RouteSpec],
    edges: list[tuple[str, str]] | None = None,
    world_id: str = WORLD_ID,
    branch_id: str | None = None,
    as_of_utc: str | None = None,
    advance_clock_s: float = 0.0,
) -> dict:
    eff_branch = branch_id if branch_id is not None else state.kernel.state.branch_id
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        reg = EDIAdoptionRegistry(db_path=tmp_path / "edi.sqlite")
        try:
            _adopt_test_cfg0(
                reg,
                tmp_path,
                world_id=world_id,
                branch_id=eff_branch,
                edges=edges if edges is not None else _edges_for_routes(routes),
            )
            return apply_transfer_batch(
                state,
                legs,
                routes=routes,
                edi_registry=reg,
                world_id=world_id,
                branch_id=eff_branch,
                as_of_utc=as_of_utc,
                advance_clock_s=advance_clock_s,
            )
        finally:
            reg.close()


class TestJ13PairedTransfers(unittest.TestCase):
    def test_dataclass_strict_validation(self) -> None:
        with self.assertRaises(ValueError):
            RouteSpec("R-1", "TK-1", "TK-1")  # self-loop
        with self.assertRaises(ValueError):
            RouteSpec("R-1", "TK-1", "TK-2", transit_delay_s=-1.0)
        with self.assertRaises(ValueError):
            RouteSpec("R-1", "TK-1", "TK-2", loss_fraction=1.0)
        with self.assertRaises(ValueError):
            RouteSpec("R-1", "TK-1", "TK-2", loss_fraction=True)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            RouteSpec("R-1", " ", "TK-2")
        with self.assertRaises(ValueError):
            RouteSpec("R-1", "TK-1", "TK-2", line_params={"diameter_m": float("nan")})
        with self.assertRaises(ValueError):
            BalancePair(0.0, 1e-12)
        with self.assertRaises(ValueError):
            BalancePair(1.0, 1.01)
        # Default TransferLeg.certification_passed must be False (fail-closed)
        default_leg = TransferLeg("M-DEF", "R-1", 1.0, 60.0, 0.01, SG_ULSD)
        self.assertIs(default_leg.certification_passed, False)
        with self.assertRaises(ValueError):
            TransferLeg("M-1", "R-1", 1.0, 60.0, 0.01, SG_ULSD, certification_passed=1)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            TransferLeg("M-1", "R-1", float("inf"), 60.0, 0.01, SG_ULSD)
        with self.assertRaises(ValueError):
            TransitEntry("M-1", "R-1", 10.0, 0.1, "2026-06-15T12:05:00Z", "2026-06-15T12:00:00Z")
        with self.assertRaises(ValueError):
            TransitEntry("M-1", "R-1", 10.0, 0.1, "2026-06-15T12:00:00.1234567Z", "2026-06-15T12:05:00Z")
        with self.assertRaises(ValueError):
            TransitEntry("M-1", "R-1", 10.0, 0.1, "2026-06-15T12:00:00Z", "2026-06-15T12:05:00Z", crossing_rule="invalid")

    def test_required_gates_fail_closed_by_default(self) -> None:
        state = _make_state({"TK-SRC": (0.0, 200.0, 5000.0), "TERM-01": (0.0, 200.0, 1000.0)})
        pre = state.to_checkpoint_bytes()
        r_no_lp = RouteSpec("R-1", "TK-SRC", "TERM-01", allowed_grade="ULSD", line_params=None)
        r_with_lp = _route_spec("R-1", "TK-SRC", "TERM-01", allowed_grade="ULSD")

        # Missing edi_registry fails closed
        res_no_edi = apply_transfer_batch(
            state,
            [_cert_leg("M-1", r_with_lp, 5.0, 60.0, 0.01)],
            routes={"R-1": r_with_lp},
        )
        self.assertEqual(res_no_edi["status"], "REJECTED")
        self.assertEqual(res_no_edi["reason"], "EDI_REGISTRY_REQUIRED")
        self.assertEqual(state.to_checkpoint_bytes(), pre)

        # Missing certification_kwargs fails closed even if certification_passed=True
        res_no_cert = _apply_with_edi(
            state,
            [TransferLeg("M-2", "R-1", 5.0, 60.0, 0.01, SG_ULSD, certification_passed=True)],
            routes={"R-1": r_with_lp},
        )
        self.assertEqual(res_no_cert["status"], "REJECTED")
        self.assertEqual(res_no_cert["reason"], "CERTIFICATION_REQUIRED")
        self.assertEqual(state.to_checkpoint_bytes(), pre)

        # Valid certification_kwargs with default certification_passed=False fails closed
        res_default_false = _apply_with_edi(
            state,
            [
                TransferLeg(
                    "M-3",
                    "R-1",
                    5.0,
                    60.0,
                    0.01,
                    SG_ULSD,
                    certification_kwargs=_valid_j08_kwargs(route="TK-SRC->TERM-01", grade="ULSD"),
                )
            ],
            routes={"R-1": r_with_lp},
        )
        self.assertEqual(res_default_false["status"], "REJECTED")
        self.assertEqual(res_default_false["reason"], "CERTIFICATION_FAILED")
        self.assertEqual(state.to_checkpoint_bytes(), pre)

        # Missing RouteSpec.line_params fails closed
        res_no_hyd = _apply_with_edi(
            state,
            [_cert_leg("M-4", r_no_lp, 5.0, 60.0, 0.01)],
            routes={"R-1": r_no_lp},
        )
        self.assertEqual(res_no_hyd["status"], "REJECTED")
        self.assertEqual(res_no_hyd["reason"], "HYDRAULICS_REQUIRED")
        self.assertEqual(state.to_checkpoint_bytes(), pre)

        # Pure route-binding helper rejects mismatches and padded strings
        self.assertTrue(check_certification_route_binding("TK-SRC->TERM-01", "TK-SRC->TERM-01", "TK-SRC", "TERM-01"))
        self.assertFalse(check_certification_route_binding("TK-101->TERM-01", "TK-101->TERM-01", "TK-SRC", "TERM-01"))
        self.assertFalse(check_certification_route_binding("TK-SRC->TERM-01", "TK-SRC->TERM-02", "TK-SRC", "TERM-01"))
        self.assertFalse(check_certification_route_binding(" TK-SRC->TERM-01", " TK-SRC->TERM-01", "TK-SRC", "TERM-01"))

    def test_exact_crossing_matches_equations_and_interior_sweep(self) -> None:
        for rule in ("throttle", "divert", "block"):
            with self.subTest(rule=rule, bound="MAX"):
                ref = eq.step_tank_with_exact_crossing(
                    opening_mass_kg=900.0,
                    min_mass_kg=0.0,
                    max_mass_kg=1000.0,
                    inflow_rate_kg_s=5.0,
                    outflow_rate_kg_s=1.0,
                    loss_rate_kg_s=0.2,
                    dt_s=60.0,
                    rule=rule,
                )
                got = compute_four_dispositions(
                    opening_kg=900.0,
                    min_kg=0.0,
                    max_kg=1000.0,
                    inflow_kg_s=5.0,
                    outflow_kg_s=1.0,
                    loss_kg_s=0.2,
                    dt_s=60.0,
                    rule=rule,
                )
                self.assertTrue(got["crossing_occurred"])
                self.assertEqual(got["crossing_bound"], "MAX")
                self.assertLessEqual(abs(got["crossing_time_s"] - ref.crossing_time_s), 1e-6)
                self.assertAlmostEqual(got["closing_kg"], ref.closing_mass_kg, places=9)
                self.assertAlmostEqual(got["accepted_kg"], ref.accepted_inflow_kg, places=9)
                self.assertAlmostEqual(got["loss_kg"], ref.loss_kg, places=9)
                self.assertAlmostEqual(
                    got["accepted_kg"] + got["throttled_or_deferred_kg"] + got["diverted_kg"] + got["blocked_kg"],
                    5.0 * 60.0,
                    places=9,
                )

        for i in range(0, 1001, 25):
            opening = float(i)
            for rule in ("throttle", "divert", "block"):
                got_max = compute_four_dispositions(opening, 0.0, 1000.0, 10.0, 0.0, 0.0, 60.0, rule)
                ref_max = eq.step_tank_with_exact_crossing(opening, 0.0, 1000.0, 10.0, 0.0, 60.0, 0.0, rule)
                self.assertAlmostEqual(got_max["closing_kg"], ref_max.closing_mass_kg, places=9)
                got_min = compute_four_dispositions(opening, 0.0, 1000.0, 0.0, 10.0, 0.0, 60.0, rule)
                ref_min = eq.step_tank_with_exact_crossing(opening, 0.0, 1000.0, 0.0, 10.0, 60.0, 0.0, rule)
                self.assertAlmostEqual(got_min["closing_kg"], ref_min.closing_mass_kg, places=9)

        with self.assertRaises(ValueError):
            compute_four_dispositions(0.0, 0.0, 1000.0, 1e308, 0.0, 0.0, 10.0, "throttle")

    def test_finding1_float_rounding_overflow_and_exception_rollback(self) -> None:
        # 1a. Zero-diversion rounding residual: 600*0.017 - 18*0.017 - 582*0.017 == +1.776e-15
        s1 = _make_state({"TK-SRC": (0.0, 200.0, 10000.0), "TERM-01": (0.0, 200.0, 1000.0)}, sulfur_fracs={"TK-SRC": 0.02, "TERM-01": 0.01})
        r1 = _route_spec("R-1", "TK-SRC", "TERM-01", loss_fraction=0.03)
        res1 = _apply_with_edi(s1, [_cert_leg("M-1", r1, 10.0, 60.0, 0.017)], routes={"R-1": r1})
        self.assertEqual(res1["status"], "COMMITTED", res1)
        self.assertTrue(reconcile_route(s1, "R-1")["ok"])

        # 1b. Multi-entry 0.1 + 0.2 + 0.3 transit settling
        s2 = _make_state({"TK-SRC": (0.0, 200.0, 10000.0), "TERM-01": (0.0, 200.0, 1000.0)}, sulfur_fracs={"TK-SRC": 0.5, "TERM-01": 0.0})
        r2 = _route_spec("R-2", "TK-SRC", "TERM-01", transit_delay_s=300.0)
        legs2 = [
            _cert_leg("M-A", r2, 1.0, 1.0, 0.1),
            _cert_leg("M-B", r2, 1.0, 1.0, 0.2),
            _cert_leg("M-C", r2, 1.0, 1.0, 0.3),
        ]
        res2 = _apply_with_edi(s2, legs2, routes={"R-2": r2})
        self.assertEqual(res2["status"], "COMMITTED", res2)
        res2b = _apply_with_edi(s2, [], routes={"R-2": r2}, advance_clock_s=400.0)
        self.assertEqual(res2b["status"], "COMMITTED", res2b)
        self.assertEqual(len(s2.transit_queue), 0)
        self.assertTrue(reconcile_route(s2, "R-2")["ok"])

        # 1c. duration_s = 1e15 -> clean rejection & byte-identical state (no uncaught OverflowError)
        s3 = _make_state({"TK-SRC": (0.0, 200.0, 10000.0), "TERM-01": (0.0, 200.0, 1000.0)})
        pre3 = s3.to_checkpoint_bytes()
        r3 = _route_spec("R-3", "TK-SRC", "TERM-01")
        res3 = _apply_with_edi(
            s3,
            [
                _cert_leg("M-OK", r3, 1.0, 10.0, 0.01),
                _cert_leg("M-BIG", r3, 1.0, 1e15, 0.01, quantity_bbl=1e15),
            ],
            routes={"R-3": r3},
        )
        self.assertEqual(res3["status"], "REJECTED")
        self.assertEqual(res3["reason"], "INVALID_DURATION")
        self.assertEqual(s3.to_checkpoint_bytes(), pre3)

        # 1d. sulfur_wt_frac == 1.0 round-trip
        s4 = _make_state({"TK-SRC": (0.0, 200.0, 1000.0), "TERM-01": (0.0, 200.0, 0.0)}, sulfur_fracs={"TK-SRC": 1.0, "TERM-01": 0.0})
        res4 = _apply_with_edi(
            s4,
            [_cert_leg("M-S1", r3, 1.0, 60.0, 1.0)],
            routes={"R-3": r3},
        )
        self.assertEqual(res4["status"], "COMMITTED", res4)
        self.assertTrue(reconcile_route(s4, "R-3")["ok"])

        # 1e. Forced mid-execution exception rolls back byte-identically before re-raising
        s5 = _make_state({"TK-SRC": (0.0, 200.0, 5000.0), "TERM-01": (0.0, 200.0, 1000.0)})
        pre5 = s5.to_checkpoint_bytes()
        with patch("generators.paired_transfer.reconcile_route", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                _apply_with_edi(
                    s5,
                    [_cert_leg("M-BOOM", r3, 5.0, 60.0, 0.01)],
                    routes={"R-3": r3},
                )
        self.assertEqual(s5.to_checkpoint_bytes(), pre5)

    def test_finding2_shared_tank_chain_and_shared_diversion_sink(self) -> None:
        max_dst = eq.volume_bbl_to_mass_kg(100.0, SG_ULSD)
        state = _make_state({
            "TK-A": (0.0, 200.0, 10000.0),
            "CDU": (0.0, 100.0, max_dst - 100.0),
            "TERM-01": (0.0, 100.0, max_dst - 100.0),
            "TK-DIV": (0.0, 200.0, 0.0),
        })
        r_ab = _route_spec("R-AB", "TK-A", "CDU", diversion_sink_id="TK-DIV", allowed_grade="CRUDE_FEEDSTOCK")
        r_bc = _route_spec("R-BC", "CDU", "TERM-01", diversion_sink_id="TK-DIV", allowed_grade="ULSD")
        routes = {"R-AB": r_ab, "R-BC": r_bc}

        # Same batch two-hop chain with overflow into shared diversion sink
        res1 = _apply_with_edi(
            state,
            [
                _cert_leg("M-AB", r_ab, 10.0, 60.0, 0.01, crossing_rule="divert"),
                _cert_leg("M-BC", r_bc, 10.0, 60.0, 0.01, crossing_rule="divert"),
            ],
            routes=routes,
        )
        self.assertEqual(res1["status"], "COMMITTED", res1)
        self.assertTrue(reconcile_route(state, "R-AB")["ok"])
        self.assertTrue(reconcile_route(state, "R-BC")["ok"])
        for tid in ("TK-A", "CDU", "TERM-01", "TK-DIV"):
            self.assertTrue(reconcile_tank(state, tid)["ok"])

        # Subsequent batch on R-AB still reconciles cleanly
        res2 = _apply_with_edi(
            state,
            [_cert_leg("M-AB2", r_ab, 5.0, 60.0, 0.01, crossing_rule="divert")],
            routes=routes,
        )
        self.assertEqual(res2["status"], "COMMITTED", res2)
        self.assertTrue(reconcile_route(state, "R-AB")["ok"])
        self.assertTrue(reconcile_route(state, "R-BC")["ok"])

    def test_finding3_j08_certification_cross_binding(self) -> None:
        state = _make_state({
            "TK-SRC": (0.0, 200.0, 10000.0),
            "TERM-01": (0.0, 200.0, 1000.0),
            "TERM-02": (0.0, 200.0, 1000.0),
        })
        r_ulsd = _route_spec("R-1", "TK-SRC", "TERM-01", allowed_grade="ULSD")
        leg = _cert_leg("M-OK", r_ulsd, 5.0, 60.0, 0.01)
        self.assertEqual(_apply_with_edi(state, [leg], routes={"R-1": r_ulsd})["status"], "COMMITTED")

        # Certificate for a different route (TK-101->TERM-01) rejected on TK-SRC->TERM-01
        wrong_route = _valid_j08_kwargs(route="TK-101->TERM-01", grade="ULSD")
        self.assertEqual(
            _apply_with_edi(
                state,
                [_cert_leg("M-RT", r_ulsd, 5.0, 60.0, 0.01, certification_kwargs=wrong_route)],
                routes={"R-1": r_ulsd},
            )["reason"],
            "CERTIFICATION_ROUTE_MISMATCH",
        )

        # Certificate for TERM-01 rejected on TERM-02
        r_t2 = _route_spec("R-2", "TK-SRC", "TERM-02", allowed_grade="ULSD")
        wrong_dst = _valid_j08_kwargs(route="TK-SRC->TERM-01", grade="ULSD")
        self.assertEqual(
            _apply_with_edi(
                state,
                [_cert_leg("M-DST", r_t2, 5.0, 60.0, 0.01, certification_kwargs=wrong_dst)],
                routes={"R-2": r_t2},
            )["reason"],
            "CERTIFICATION_ROUTE_MISMATCH",
        )

        # Mismatched grade
        r_reg = _route_spec("R-1", "TK-SRC", "TERM-01", allowed_grade="BOB")
        self.assertEqual(
            _apply_with_edi(
                state,
                [_cert_leg("M-GRD", r_ulsd, 5.0, 60.0, 0.01)],
                routes={"R-1": r_reg},
            )["reason"],
            "CERTIFICATION_GRADE_MISMATCH",
        )

        # Mismatched branch
        bad_br = _valid_j08_kwargs(route="TK-SRC->TERM-01", branch_id="other-branch")
        self.assertEqual(
            _apply_with_edi(
                state,
                [_cert_leg("M-BR", r_ulsd, 5.0, 60.0, 0.01, certification_kwargs=bad_br)],
                routes={"R-1": r_ulsd},
            )["reason"],
            "CERTIFICATION_BRANCH_MISMATCH",
        )

        # Future as_of_utc in certification_kwargs
        bad_fut = _valid_j08_kwargs(route="TK-SRC->TERM-01")
        bad_fut["as_of_utc"] = "2026-06-15T23:59:00Z"
        self.assertEqual(
            _apply_with_edi(
                state,
                [_cert_leg("M-FUT", r_ulsd, 5.0, 60.0, 0.01, certification_kwargs=bad_fut)],
                routes={"R-1": r_ulsd},
            )["reason"],
            "CERTIFICATION_FUTURE_AS_OF",
        )

        # Oversized volume exceeding certified usable_bbl (1 bbl)
        small_cert = _valid_j08_kwargs(route="TK-SRC->TERM-01", quantity_bbl=1.0)
        self.assertEqual(
            _apply_with_edi(
                state,
                [_cert_leg("M-VOL", r_ulsd, 10.0, 60.0, 0.01, certification_kwargs=small_cert)],
                routes={"R-1": r_ulsd},
            )["reason"],
            "CERTIFICATION_VOLUME_INSUFFICIENT",
        )

    def test_finding4_delayed_arrival_honors_crossing_rule(self) -> None:
        max_dst = eq.volume_bbl_to_mass_kg(100.0, SG_ULSD)
        route = _route_spec("R-D", "TK-SRC", "TERM-01", transit_delay_s=120.0, diversion_sink_id="TK-DIV")

        # crossing_rule="block" rejects even when diversion_sink_id is configured
        s_blk = _make_state({
            "TK-SRC": (0.0, 200.0, 5000.0),
            "TERM-01": (0.0, 100.0, max_dst - 100.0),
            "TK-DIV": (0.0, 100.0, 0.0),
        })
        self.assertEqual(
            _apply_with_edi(
                s_blk,
                [_cert_leg("M-BLK", route, 10.0, 60.0, 0.01, crossing_rule="block")],
                routes={"R-D": route},
            )["status"],
            "COMMITTED",
        )
        pre_blk = s_blk.to_checkpoint_bytes()
        res_blk = _apply_with_edi(s_blk, [], routes={"R-D": route}, advance_clock_s=60.0)
        self.assertEqual(res_blk["status"], "REJECTED")
        self.assertEqual(res_blk["reason"], "DESTINATION_FULL_ON_ARRIVAL")
        self.assertEqual(s_blk.to_checkpoint_bytes(), pre_blk)

        # crossing_rule="divert" diverts overflow on arrival
        s_div = _make_state({
            "TK-SRC": (0.0, 200.0, 5000.0),
            "TERM-01": (0.0, 100.0, max_dst - 100.0),
            "TK-DIV": (0.0, 100.0, 0.0),
        })
        _apply_with_edi(
            s_div,
            [_cert_leg("M-DIV", route, 10.0, 60.0, 0.01, crossing_rule="divert")],
            routes={"R-D": route},
        )
        res_div = _apply_with_edi(s_div, [], routes={"R-D": route}, advance_clock_s=60.0)
        self.assertEqual(res_div["status"], "COMMITTED", res_div)
        self.assertAlmostEqual(s_div.kernel.state.tanks["TK-DIV"].mass_kg, 500.0, places=9)
        self.assertTrue(reconcile_route(s_div, "R-D")["ok"])

    def test_finding5_throttle_with_loss_divert_min_and_ulp_overshoot(self) -> None:
        max_dst = eq.volume_bbl_to_mass_kg(100.0, SG_ULSD)
        # 5a. throttle with loss_fraction=0.2 on destination MAX crossing: 100 + 25 + 475 == 600
        s_thr = _make_state({"TK-SRC": (0.0, 200.0, 5000.0), "TERM-01": (0.0, 100.0, max_dst - 100.0)})
        r_thr = _route_spec("R-1", "TK-SRC", "TERM-01", loss_fraction=0.2)
        out_thr = _apply_with_edi(
            s_thr,
            [_cert_leg("M-THR", r_thr, 10.0, 60.0, 0.01, crossing_rule="throttle")],
            routes={"R-1": r_thr},
        )
        self.assertEqual(out_thr["status"], "COMMITTED", out_thr)
        rec = out_thr["receipts"][0]
        self.assertAlmostEqual(rec["accepted_kg"], 100.0, places=9)
        self.assertAlmostEqual(rec["loss_kg"], 25.0, places=9)
        self.assertAlmostEqual(rec["throttled_or_deferred_kg"], 475.0, places=9)
        self.assertAlmostEqual(rec["accepted_kg"] + rec["loss_kg"] + rec["throttled_or_deferred_kg"], 600.0, places=9)

        # 5b. divert on source MIN crossing records unaccepted_outflow_kg
        s_min = _make_state({"TK-SRC": (0.0, 200.0, 100.0), "TERM-01": (0.0, 200.0, 0.0)})
        r_min = _route_spec("R-1", "TK-SRC", "TERM-01")
        out_min = _apply_with_edi(
            s_min,
            [_cert_leg("M-MIN", r_min, 10.0, 60.0, 0.01, crossing_rule="divert")],
            routes={"R-1": r_min},
        )
        self.assertEqual(out_min["status"], "COMMITTED", out_min)
        self.assertAlmostEqual(out_min["receipts"][0]["accepted_kg"], 100.0, places=9)
        self.assertAlmostEqual(out_min["receipts"][0]["diverted_kg"], 500.0, places=9)

        # 5c. 1-ULP overshoot on actual_out_kg=50.0, duration_s=3.0 under throttle
        s_ulp = _make_state({"TK-SRC": (0.0, 200.0, 50.0), "TERM-01": (0.0, 200.0, 0.0)})
        out_ulp = _apply_with_edi(
            s_ulp,
            [_cert_leg("M-ULP", r_min, 100.0 / 3.0, 3.0, 0.01, crossing_rule="throttle")],
            routes={"R-1": r_min},
        )
        self.assertEqual(out_ulp["status"], "COMMITTED", out_ulp)
        self.assertAlmostEqual(s_ulp.kernel.state.tanks["TK-SRC"].mass_kg, 0.0, places=12)

    def test_finding6_edi_checks_arrivals_and_diversion_sink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            reg = EDIAdoptionRegistry(db_path=tmp_path / "edi.sqlite")
            try:
                s = _make_state({
                    "TK-SRC": (0.0, 200.0, 5000.0),
                    "TERM-01": (0.0, 200.0, 1000.0),
                    "TERM-02": (0.0, 200.0, 0.0),
                    "TK-DIV": (0.0, 200.0, 0.0),
                })
                r1 = _route_spec("R-1", "TK-SRC", "TERM-01")
                r2 = _route_spec("R-2", "TK-SRC", "TERM-02", transit_delay_s=30.0)
                r_div = _route_spec("R-DIV", "TK-SRC", "TERM-01", diversion_sink_id="TK-DIV")

                # Adopt topology containing only R-1 edge (missing R-2 and TK-DIV)
                _adopt_test_cfg0(reg, tmp_path, branch_id="baseline", edges=[("TK-SRC", "TERM-01")])

                # Missing diversion sink edge in active EDI topology
                res_sink = apply_transfer_batch(
                    s,
                    [_cert_leg("M-SINK", r_div, 5.0, 60.0, 0.01)],
                    routes={"R-DIV": r_div},
                    edi_registry=reg,
                    world_id=WORLD_ID,
                    branch_id="baseline",
                )
                self.assertEqual(res_sink["reason"], "DIVERSION_SINK_NOT_IN_ACTIVE_EDI_TOPOLOGY")

                # Queue a delayed arrival on R-2, then try running R-1 when R-2 is absent from EDI topology
                s.transit_queue.append(
                    TransitEntry("M-Q", "R-2", 50.0, 0.5, "2026-06-15T12:00:00Z", "2026-06-15T12:00:30Z")
                )
                res_arr = apply_transfer_batch(
                    s,
                    [_cert_leg("M-1", r1, 5.0, 60.0, 0.01)],
                    routes={"R-1": r1, "R-2": r2},
                    edi_registry=reg,
                    world_id=WORLD_ID,
                    branch_id="baseline",
                )
                self.assertEqual(res_arr["status"], "REJECTED")
                self.assertEqual(res_arr["reason"], "ROUTE_NOT_IN_ACTIVE_EDI_TOPOLOGY")
            finally:
                reg.close()

    def test_finding7_in_batch_replay_and_line_params_conflict(self) -> None:
        state = _make_state({"TK-SRC": (0.0, 200.0, 5000.0), "TERM-01": (0.0, 200.0, 1000.0)})
        lp1 = _default_line_params()
        r1 = _route_spec("R-1", "TK-SRC", "TERM-01", line_params=lp1)
        leg = _cert_leg("M-DUP", r1, 5.0, 60.0, 0.01)

        res = _apply_with_edi(state, [leg, leg], routes={"R-1": r1})
        self.assertEqual(res["status"], "COMMITTED", res)
        self.assertEqual(len(res["receipts"]), 2)
        self.assertEqual(res["receipts"][0]["idempotency"], "NEW")
        self.assertEqual(res["receipts"][1]["idempotency"], "REPLAY")
        self.assertAlmostEqual(state.kernel.state.tanks["TK-SRC"].mass_kg, 4700.0, places=9)

        # Mutated line_params -> IDEMPOTENCY_CONFLICT
        lp2 = {**lp1, "pump_h0_m": 55.0}
        r2 = _route_spec("R-1", "TK-SRC", "TERM-01", line_params=lp2)
        res_conf = _apply_with_edi(state, [leg], routes={"R-1": r2})
        self.assertEqual(res_conf["status"], "REJECTED")
        self.assertEqual(res_conf["reason"], "IDEMPOTENCY_CONFLICT")

    def test_finding8_same_batch_arrival_settles_before_next_leg(self) -> None:
        state = _make_state({
            "TK-SRC": (0.0, 200.0, 5000.0),
            "CDU": (0.0, 200.0, 0.0),
            "TERM-01": (0.0, 200.0, 0.0),
        })
        r1 = _route_spec("R-1", "TK-SRC", "CDU", transit_delay_s=60.0, allowed_grade="CRUDE_FEEDSTOCK")
        r2 = _route_spec("R-2", "CDU", "TERM-01", allowed_grade="ULSD")
        res = _apply_with_edi(
            state,
            [
                _cert_leg("M-1", r1, 5.0, 60.0, 0.01),
                _cert_leg("M-2", r2, 5.0, 60.0, 0.01),
            ],
            routes={"R-1": r1, "R-2": r2},
        )
        self.assertEqual(res["status"], "COMMITTED", res)
        self.assertEqual(len(res["arrivals"]), 1)
        self.assertAlmostEqual(state.kernel.state.tanks["CDU"].mass_kg, 0.0, places=9)
        self.assertAlmostEqual(state.kernel.state.tanks["TERM-01"].mass_kg, 300.0, places=9)
        self.assertTrue(reconcile_route(state, "R-1")["ok"])
        self.assertTrue(reconcile_route(state, "R-2")["ok"])

    def test_finding9_conservation_overflow_and_sulfur_zero_mass(self) -> None:
        self.assertTrue(check_route_conservation(0.0, 0.0, 0.0, 0.0, 0.0)["ok"])
        self.assertFalse(check_route_conservation(0.0, 0.0, 0.0, 0.0, 1e-6)["ok"])
        self.assertFalse(check_route_conservation(0.0, 1e308, 1e308, 0.0, 0.0)["ok"])
        self.assertTrue(check_sulfur_bounds(0.0, 0.0))
        self.assertFalse(check_sulfur_bounds(0.0, 1e-12))
        self.assertFalse(check_sulfur_bounds(0.1, 0.11))
        self.assertEqual(classify_movement_idempotency({"a": True}, {"a": 1}), "CONFLICT")

    def test_checkpoint_roundtrip_and_fork_isolation(self) -> None:
        state = _make_state({"TK-SRC": (0.0, 200.0, 5000.0), "TERM-01": (0.0, 200.0, 1000.0)})
        route = _route_spec("R-1", "TK-SRC", "TERM-01", transit_delay_s=300.0)
        _apply_with_edi(
            state,
            [_cert_leg("M-1", route, 5.0, 60.0, 0.01)],
            routes={"R-1": route},
        )
        raw = state.to_checkpoint_bytes()
        restored = PairedTransferState.from_checkpoint_bytes(raw)
        self.assertEqual(restored.to_checkpoint_bytes(), raw)

        tampered = raw.replace(b'"clock_utc"', b'"clock_utx"')
        with self.assertRaises(ValueError):
            PairedTransferState.from_checkpoint_bytes(tampered)

        fork = PairedTransferState.from_checkpoint_bytes(raw, branch_id="child-fork")
        _apply_with_edi(
            fork,
            [_cert_leg("M-2", route, 5.0, 60.0, 0.01, branch_id="child-fork")],
            routes={"R-1": route},
            branch_id="child-fork",
        )
        self.assertEqual(state.to_checkpoint_bytes(), raw)
        self.assertNotEqual(fork.to_checkpoint_bytes(), raw)

    def test_round2_finding1_reused_route_id_and_checkpoint_endpoints(self) -> None:
        state = _make_state({
            "TK-A": (0.0, 200.0, 5000.0),
            "TERM-01": (0.0, 200.0, 1000.0),
            "TK-DIV": (0.0, 200.0, 0.0),
        })
        r_no_div = _route_spec("R-1", "TK-A", "TERM-01", diversion_sink_id=None)
        self.assertEqual(
            _apply_with_edi(
                state,
                [_cert_leg("M-1", r_no_div, 5.0, 60.0, 0.01)],
                routes={"R-1": r_no_div},
            )["status"],
            "COMMITTED",
        )
        pre = state.to_checkpoint_bytes()
        r_with_div = _route_spec("R-1", "TK-A", "TERM-01", diversion_sink_id="TK-DIV")
        res = _apply_with_edi(
            state,
            [_cert_leg("M-2", r_with_div, 5.0, 60.0, 0.01, crossing_rule="divert")],
            routes={"R-1": r_with_div},
        )
        self.assertEqual(res["status"], "REJECTED")
        self.assertEqual(res["reason"], "ROUTE_ENDPOINT_MISMATCH")
        self.assertEqual(state.to_checkpoint_bytes(), pre)

        # Missing route_endpoints for existing route_ledgers rejected on restore
        raw = json.loads(pre)
        raw["route_endpoints"] = {}
        raw.pop("envelope_digest", None)
        body = json.dumps(raw, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        raw["envelope_digest"] = hashlib.sha256(body).hexdigest()
        bad_bytes = json.dumps(raw, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        with self.assertRaises(ValueError):
            PairedTransferState.from_checkpoint_bytes(bad_bytes)

    def test_round2_finding2_chronological_arrival_order_step_invariance(self) -> None:
        def _setup() -> tuple[PairedTransferState, dict[str, RouteSpec]]:
            max_dst = eq.volume_bbl_to_mass_kg(100.0, SG_ULSD)
            st = _make_state({
                "TK-S1": (0.0, 200.0, 5000.0),
                "TK-S2": (0.0, 200.0, 5000.0),
                "TERM-01": (0.0, 100.0, max_dst - 600.0),
                "TK-DIV": (0.0, 200.0, 0.0),
            })
            r_slow = _route_spec("R-SLOW", "TK-S1", "TERM-01", transit_delay_s=600.0)
            r_fast = _route_spec("R-FAST", "TK-S2", "TERM-01", transit_delay_s=120.0, diversion_sink_id="TK-DIV")
            rts = {"R-SLOW": r_slow, "R-FAST": r_fast}
            res0 = _apply_with_edi(
                st,
                [
                    _cert_leg("M-SLOW", r_slow, 500.0 / 60.0, 60.0, 0.01, crossing_rule="block"),
                    _cert_leg("M-FAST", r_fast, 500.0 / 60.0, 60.0, 0.01, crossing_rule="divert"),
                ],
                routes=rts,
            )
            self.assertEqual(res0["status"], "COMMITTED", res0)
            return st, rts

        # Single-step advance to 12:15Z (advance_clock_s=780 from 12:02Z) -> REJECTED
        s_one, r_one = _setup()
        res_one = _apply_with_edi(s_one, [], routes=r_one, advance_clock_s=780.0)
        self.assertEqual(res_one["status"], "REJECTED")
        self.assertEqual(res_one["reason"], "DESTINATION_FULL_ON_ARRIVAL")

        # Two-step advance (12:05Z then 12:15Z) -> step 1 commits, step 2 REJECTED
        s_two, r_two = _setup()
        res_a = _apply_with_edi(s_two, [], routes=r_two, advance_clock_s=180.0)
        self.assertEqual(res_a["status"], "COMMITTED", res_a)
        res_b = _apply_with_edi(s_two, [], routes=r_two, advance_clock_s=600.0)
        self.assertEqual(res_b["status"], "REJECTED")
        self.assertEqual(res_b["reason"], "DESTINATION_FULL_ON_ARRIVAL")

    def test_round2_finding3_branch_and_future_as_of_binding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            reg = EDIAdoptionRegistry(db_path=tmp_path / "edi.sqlite")
            try:
                _adopt_test_cfg0(reg, tmp_path, branch_id="baseline", edges=[("TK-SRC", "TERM-01")])
                base = _make_state({"TK-SRC": (0.0, 200.0, 5000.0), "TERM-01": (0.0, 200.0, 1000.0)}, branch_id="baseline")
                fork = PairedTransferState.from_checkpoint_bytes(base.to_checkpoint_bytes(), branch_id="fork-unadopted")
                route = _route_spec("R-1", "TK-SRC", "TERM-01")
                leg = _cert_leg("M-1", route, 5.0, 60.0, 0.01)

                # Cannot borrow baseline's EDI/J08 credentials on fork-unadopted
                res_br = apply_transfer_batch(
                    fork, [leg], routes={"R-1": route}, edi_registry=reg,
                    world_id=WORLD_ID, branch_id="baseline",
                )
                self.assertEqual(res_br["status"], "REJECTED")
                self.assertEqual(res_br["reason"], "BRANCH_MISMATCH")

                # Future as_of_utc rejected
                res_fut = apply_transfer_batch(
                    base, [leg], routes={"R-1": route}, edi_registry=reg,
                    world_id=WORLD_ID, branch_id="baseline",
                    as_of_utc="2026-06-15T18:00:00Z",
                )
                self.assertEqual(res_fut["status"], "REJECTED")
                self.assertEqual(res_fut["reason"], "FUTURE_AS_OF_UTC")
            finally:
                reg.close()

    def test_round2_finding4_pure_sulfur_delayed_diversion_clamp(self) -> None:
        max_dst = eq.volume_bbl_to_mass_kg(100.0, SG_ULSD)
        state = _make_state(
            {
                "TK-SRC": (0.0, 200.0, 5000.0),
                "TERM-01": (0.0, 100.0, max_dst - 1.0),
                "TK-DIV": (0.0, 100.0, 0.0),
            },
            sulfur_fracs={"TK-SRC": 1.0, "TERM-01": 0.0, "TK-DIV": 0.0},
        )
        route = _route_spec("R-D", "TK-SRC", "TERM-01", transit_delay_s=120.0, diversion_sink_id="TK-DIV")
        res1 = _apply_with_edi(
            state,
            [_cert_leg("M-S", route, 49.0, 1.0, 1.0, crossing_rule="divert")],
            routes={"R-D": route},
        )
        self.assertEqual(res1["status"], "COMMITTED", res1)
        res2 = _apply_with_edi(state, [], routes={"R-D": route}, advance_clock_s=180.0)
        self.assertEqual(res2["status"], "COMMITTED", res2)
        self.assertAlmostEqual(state.kernel.state.tanks["TERM-01"].mass_kg, max_dst, places=9)
        self.assertAlmostEqual(state.kernel.state.tanks["TK-DIV"].mass_kg, 48.0, places=9)
        self.assertTrue(reconcile_route(state, "R-D")["ok"])

    def test_round2_finding5_timedelta_sum_and_hydraulics_zero_div(self) -> None:
        state = _make_state({"TK-SRC": (0.0, 200.0, 5000.0), "TERM-01": (0.0, 200.0, 1000.0)})
        pre = state.to_checkpoint_bytes()
        r = _route_spec("R-1", "TK-SRC", "TERM-01")
        res_td = _apply_with_edi(
            state,
            [
                _cert_leg("M-1", r, 1e-10, 1e11, 0.01),
                _cert_leg("M-2", r, 1e-10, 1e11, 0.01),
                _cert_leg("M-3", r, 1e-10, 1e11, 0.01),
            ],
            routes={"R-1": r},
        )
        self.assertEqual(res_td["status"], "REJECTED")
        self.assertEqual(res_td["reason"], "INVALID_DURATION")
        self.assertEqual(state.to_checkpoint_bytes(), pre)

        r_zero_d = RouteSpec(
            "R-Z",
            "TK-SRC",
            "TERM-01",
            line_params={**_default_line_params(), "diameter_m": 0.0},
        )
        res_hyd = _apply_with_edi(
            state,
            [_cert_leg("M-Z", r_zero_d, 5.0, 60.0, 0.01)],
            routes={"R-Z": r_zero_d},
        )
        self.assertEqual(res_hyd["status"], "REJECTED")
        self.assertEqual(res_hyd["reason"], "HYDRAULICS_FAILED")
        self.assertEqual(state.to_checkpoint_bytes(), pre)

    def test_round3_hydraulics_domain_as_of_and_cert_volume_accumulation(self) -> None:
        state = _make_state({"TK-SRC": (0.0, 200.0, 5000.0), "TERM-01": (0.0, 200.0, 1000.0)})
        pre = state.to_checkpoint_bytes()

        # 1. Negative physical parameters and inf>=inf overflow fail closed
        for label, bad_override in (
            ("neg_d", {"diameter_m": -0.25, "length_m": 100000.0}),
            ("neg_visc", {"viscosity_pa_s": -0.002, "length_m": 100000.0}),
            ("neg_len", {"length_m": -1000.0}),
            ("neg_k", {"k_fittings": -50.0}),
            ("neg_cp", {"pump_cp_s2_m5": -100.0}),
            ("neg_speed", {"speed_ratio": -1.0}),
            ("bad_ch", {"viscous_derate_c_h": 1.5}),
            ("high_rough", {"roughness_m": 1e8, "length_m": 5000.0}),
            ("half_d_rough", {"roughness_m": 0.125}),
            ("inf_heads", {"pump_h0_m": 1e308, "speed_ratio": 2.0, "length_m": 1e308}),
        ):
            with self.subTest(case=label):
                r_bad = RouteSpec("R-BAD", "TK-SRC", "TERM-01", line_params={**_default_line_params(), **bad_override})
                res_bad = _apply_with_edi(
                    state,
                    [_cert_leg(f"M-{label}", r_bad, 20.0, 60.0, 0.01)],
                    routes={"R-BAD": r_bad},
                )
                self.assertEqual(res_bad["status"], "REJECTED", res_bad)
                self.assertEqual(res_bad["reason"], "HYDRAULICS_FAILED", res_bad)
                self.assertEqual(state.to_checkpoint_bytes(), pre)

        # 1b. Extreme sg_60_60 overflowing density to inf fails closed with INVALID_SG
        r_sg = _route_spec("R-SG", "TK-SRC", "TERM-01")
        res_sg = _apply_with_edi(
            state,
            [_cert_leg("M-SG", r_sg, 50.0, 60.0, 0.01, sg_60_60=1e306)],
            routes={"R-SG": r_sg},
        )
        self.assertEqual(res_sg["status"], "REJECTED", res_sg)
        self.assertEqual(res_sg["reason"], "INVALID_SG", res_sg)
        self.assertEqual(state.to_checkpoint_bytes(), pre)

        # 1c. Reynolds underflow to 0.0 at extreme viscosity fails closed with HYDRAULICS_FAILED
        r_uf = RouteSpec("R-UF", "TK-SRC", "TERM-01", line_params={**_default_line_params(), "viscosity_pa_s": 1e308})
        res_uf = _apply_with_edi(
            state,
            [_cert_leg("M-UF", r_uf, 1e-18, 60.0, 0.01)],
            routes={"R-UF": r_uf},
        )
        self.assertEqual(res_uf["status"], "REJECTED", res_uf)
        self.assertEqual(res_uf["reason"], "HYDRAULICS_FAILED", res_uf)
        self.assertEqual(res_uf["details"]["hydraulics"]["reynolds"], 0.0)
        self.assertEqual(res_uf["details"]["hydraulics"]["friction_factor"], 0.0)
        self.assertIs(res_uf["details"]["hydraulics"]["feasible"], True)
        self.assertEqual(state.to_checkpoint_bytes(), pre)

        # 1d. Non-positive rate/duration report INVALID_RATE / INVALID_DURATION (not shadowed by INVALID_SG)
        res_rate0 = _apply_with_edi(
            state,
            [_cert_leg("M-R0", r_sg, 0.0, 60.0, 0.01)],
            routes={"R-SG": r_sg},
        )
        self.assertEqual(res_rate0["status"], "REJECTED")
        self.assertEqual(res_rate0["reason"], "INVALID_RATE")
        res_dur0 = _apply_with_edi(
            state,
            [_cert_leg("M-D0", r_sg, 5.0, 0.0, 0.01)],
            routes={"R-SG": r_sg},
        )
        self.assertEqual(res_dur0["status"], "REJECTED")
        self.assertEqual(res_dur0["reason"], "INVALID_DURATION")
        self.assertEqual(state.to_checkpoint_bytes(), pre)

        # 2. Explicit as_of_utc < clock_utc rejects certificate issued between as_of_utc and clock_utc
        r_ok = _route_spec("R-1", "TK-SRC", "TERM-01")
        mid_cert = _valid_j08_kwargs(route="TK-SRC->TERM-01", quantity_bbl=100.0)
        mid_cert["as_of_utc"] = "2026-06-15T11:30:00Z"
        mid_cert["release_time_utc"] = "2026-06-15T11:15:00Z"
        res_cutoff = _apply_with_edi(
            state,
            [_cert_leg("M-CUT", r_ok, 5.0, 60.0, 0.01, certification_kwargs=mid_cert)],
            routes={"R-1": r_ok},
            as_of_utc="2026-06-15T11:00:00Z",
        )
        self.assertEqual(res_cutoff["status"], "REJECTED")
        self.assertEqual(res_cutoff["reason"], "CERTIFICATION_FUTURE_AS_OF")
        self.assertEqual(state.to_checkpoint_bytes(), pre)

        # 3. Cumulative volume limit across multiple legs in one batch and across batches
        split_cert = _valid_j08_kwargs(route="TK-SRC->TERM-01", quantity_bbl=1.0)
        split_cert["lot_id"] = "LOT-SPLIT"
        split_cert["sample_lot_id"] = "LOT-SPLIT"
        split_cert["disposition_lot_id"] = "LOT-SPLIT"
        split_cert["disposition_id"] = "DISP-SPLIT"
        leg_mass_09_bbl = eq.volume_bbl_to_mass_kg(0.9, SG_ULSD)
        rate_09 = leg_mass_09_bbl / 60.0

        split_legs = [
            _cert_leg(f"M-SP-{i}", r_ok, rate_09, 60.0, 0.01, certification_kwargs=split_cert)
            for i in range(5)
        ]
        res_split = _apply_with_edi(state, split_legs, routes={"R-1": r_ok})
        self.assertEqual(res_split["status"], "REJECTED")
        self.assertEqual(res_split["reason"], "CERTIFICATION_VOLUME_INSUFFICIENT")
        self.assertEqual(state.to_checkpoint_bytes(), pre)

        # First 0.9 bbl commits; exact replay does NOT double-count; second new 0.9 bbl fails closed
        first_leg = split_legs[0]
        res_first = _apply_with_edi(state, [first_leg], routes={"R-1": r_ok})
        self.assertEqual(res_first["status"], "COMMITTED", res_first)
        res_replay = _apply_with_edi(state, [first_leg], routes={"R-1": r_ok})
        self.assertEqual(res_replay["status"], "COMMITTED", res_replay)
        self.assertEqual(res_replay["receipts"][0]["idempotency"], "REPLAY")
        pre_after_first = state.to_checkpoint_bytes()
        res_second = _apply_with_edi(state, [split_legs[1]], routes={"R-1": r_ok})
        self.assertEqual(res_second["status"], "REJECTED")
        self.assertEqual(res_second["reason"], "CERTIFICATION_VOLUME_INSUFFICIENT")
        self.assertEqual(state.to_checkpoint_bytes(), pre_after_first)


if __name__ == "__main__":
    unittest.main()
