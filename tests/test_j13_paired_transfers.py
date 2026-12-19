#!/usr/bin/env python3
"""Tests for J13 (#134): atomic paired-side inventory transfers."""
from __future__ import annotations

from datetime import datetime, timezone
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


def _valid_j08_kwargs() -> dict:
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
        "branch_id": "baseline",
        "disposition_branch_id": "baseline",
        "route": "TK-101->TERM-01",
        "disposition_route": "TK-101->TERM-01",
        "treatment": "DHT_HYDROTREATED",
        "disposition_treatment": "DHT_HYDROTREATED",
        "grade": "ULSD",
        "required_methods": ["ASTM_D5453"],
        "observed_methods": ["ASTM_D5453"],
        "quantity_bbl": 100.0,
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


def _adopt_test_cfg0(
    reg: EDIAdoptionRegistry,
    tmp_dir: Path,
    *,
    world_id: str = "WORLD-PPC-V1",
    branch_id: str = "baseline",
    edges: list[tuple[str, str]] = (("TK-SRC", "TK-DST"),),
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
        s1 = _make_state({"TK-SRC": (0.0, 200.0, 10000.0), "TK-DST": (0.0, 200.0, 1000.0)}, sulfur_fracs={"TK-SRC": 0.02, "TK-DST": 0.01})
        r1 = RouteSpec("R-1", "TK-SRC", "TK-DST", loss_fraction=0.03)
        res1 = apply_transfer_batch(s1, [TransferLeg("M-1", "R-1", 10.0, 60.0, 0.017, SG_ULSD)], routes={"R-1": r1})
        self.assertEqual(res1["status"], "COMMITTED", res1)
        self.assertTrue(reconcile_route(s1, "R-1")["ok"])

        # 1b. Multi-entry 0.1 + 0.2 + 0.3 transit settling (previous dead-code crash)
        s2 = _make_state({"TK-SRC": (0.0, 200.0, 10000.0), "TK-DST": (0.0, 200.0, 1000.0)}, sulfur_fracs={"TK-SRC": 0.1, "TK-DST": 0.0})
        r2 = RouteSpec("R-2", "TK-SRC", "TK-DST", transit_delay_s=300.0)
        legs2 = [
            TransferLeg("M-A", "R-2", 1.0, 1.0, 0.1, SG_ULSD),
            TransferLeg("M-B", "R-2", 1.0, 1.0, 0.2, SG_ULSD),
            TransferLeg("M-C", "R-2", 1.0, 1.0, 0.3, SG_ULSD),
        ]
        # Manually ensure source has enough sulfur for 0.3 wt frac leg
        s2 = _make_state({"TK-SRC": (0.0, 200.0, 10000.0), "TK-DST": (0.0, 200.0, 1000.0)}, sulfur_fracs={"TK-SRC": 0.5, "TK-DST": 0.0})
        res2 = apply_transfer_batch(s2, legs2, routes={"R-2": r2})
        self.assertEqual(res2["status"], "COMMITTED", res2)
        res2b = apply_transfer_batch(s2, [], routes={"R-2": r2}, advance_clock_s=400.0)
        self.assertEqual(res2b["status"], "COMMITTED", res2b)
        self.assertEqual(len(s2.transit_queue), 0)
        self.assertTrue(reconcile_route(s2, "R-2")["ok"])

        # 1c. duration_s = 1e15 -> clean rejection & byte-identical state (no uncaught OverflowError)
        s3 = _make_state({"TK-SRC": (0.0, 200.0, 10000.0), "TK-DST": (0.0, 200.0, 1000.0)})
        pre3 = s3.to_checkpoint_bytes()
        r3 = RouteSpec("R-3", "TK-SRC", "TK-DST")
        res3 = apply_transfer_batch(
            s3,
            [
                TransferLeg("M-OK", "R-3", 1.0, 10.0, 0.01, SG_ULSD),
                TransferLeg("M-BIG", "R-3", 1.0, 1e15, 0.01, SG_ULSD),
            ],
            routes={"R-3": r3},
        )
        self.assertEqual(res3["status"], "REJECTED")
        self.assertEqual(res3["reason"], "INVALID_DURATION")
        self.assertEqual(s3.to_checkpoint_bytes(), pre3)

        # 1d. sulfur_wt_frac == 1.0 round-trip
        s4 = _make_state({"TK-SRC": (0.0, 200.0, 1000.0), "TK-DST": (0.0, 200.0, 0.0)}, sulfur_fracs={"TK-SRC": 1.0, "TK-DST": 0.0})
        res4 = apply_transfer_batch(
            s4,
            [TransferLeg("M-S1", "R-3", 1.0, 60.0, 1.0, SG_ULSD)],
            routes={"R-3": r3},
        )
        self.assertEqual(res4["status"], "COMMITTED", res4)
        self.assertTrue(reconcile_route(s4, "R-3")["ok"])

        # 1e. Forced mid-execution exception rolls back byte-identically before re-raising
        s5 = _make_state({"TK-SRC": (0.0, 200.0, 5000.0), "TK-DST": (0.0, 200.0, 1000.0)})
        pre5 = s5.to_checkpoint_bytes()
        with patch("generators.paired_transfer.reconcile_route", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                apply_transfer_batch(
                    s5,
                    [TransferLeg("M-BOOM", "R-3", 5.0, 60.0, 0.01, SG_ULSD)],
                    routes={"R-3": r3},
                )
        self.assertEqual(s5.to_checkpoint_bytes(), pre5)

    def test_finding2_shared_tank_chain_and_shared_diversion_sink(self) -> None:
        max_dst = eq.volume_bbl_to_mass_kg(100.0, SG_ULSD)
        state = _make_state({
            "TK-A": (0.0, 200.0, 10000.0),
            "TK-B": (0.0, 100.0, max_dst - 100.0),
            "TK-C": (0.0, 100.0, max_dst - 100.0),
            "TK-DIV": (0.0, 200.0, 0.0),
        })
        routes = {
            "R-AB": RouteSpec("R-AB", "TK-A", "TK-B", diversion_sink_id="TK-DIV"),
            "R-BC": RouteSpec("R-BC", "TK-B", "TK-C", diversion_sink_id="TK-DIV"),
        }
        # Same batch two-hop chain with overflow into shared diversion sink
        res1 = apply_transfer_batch(
            state,
            [
                TransferLeg("M-AB", "R-AB", 10.0, 60.0, 0.01, SG_ULSD, crossing_rule="divert"),
                TransferLeg("M-BC", "R-BC", 10.0, 60.0, 0.01, SG_ULSD, crossing_rule="divert"),
            ],
            routes=routes,
        )
        self.assertEqual(res1["status"], "COMMITTED", res1)
        self.assertTrue(reconcile_route(state, "R-AB")["ok"])
        self.assertTrue(reconcile_route(state, "R-BC")["ok"])
        for tid in ("TK-A", "TK-B", "TK-C", "TK-DIV"):
            self.assertTrue(reconcile_tank(state, tid)["ok"])

        # Subsequent batch on R-AB still reconciles cleanly!
        res2 = apply_transfer_batch(
            state,
            [TransferLeg("M-AB2", "R-AB", 5.0, 60.0, 0.01, SG_ULSD, crossing_rule="divert")],
            routes=routes,
        )
        self.assertEqual(res2["status"], "COMMITTED", res2)
        self.assertTrue(reconcile_route(state, "R-AB")["ok"])
        self.assertTrue(reconcile_route(state, "R-BC")["ok"])

    def test_finding3_j08_certification_cross_binding(self) -> None:
        state = _make_state({"TK-SRC": (0.0, 200.0, 10000.0), "TK-DST": (0.0, 200.0, 1000.0)})
        r_ulsd = RouteSpec("R-1", "TK-SRC", "TK-DST", allowed_grade="ULSD")
        leg = TransferLeg("M-OK", "R-1", 5.0, 60.0, 0.01, SG_ULSD, certification_kwargs=_valid_j08_kwargs())
        self.assertEqual(apply_transfer_batch(state, [leg], routes={"R-1": r_ulsd})["status"], "COMMITTED")

        # Mismatched grade
        r_reg = RouteSpec("R-1", "TK-SRC", "TK-DST", allowed_grade="BOB")
        self.assertEqual(
            apply_transfer_batch(
                state,
                [TransferLeg("M-GRD", "R-1", 5.0, 60.0, 0.01, SG_ULSD, certification_kwargs=_valid_j08_kwargs())],
                routes={"R-1": r_reg},
            )["reason"],
            "CERTIFICATION_GRADE_MISMATCH",
        )

        # Mismatched branch
        bad_br = _valid_j08_kwargs()
        bad_br["branch_id"] = "other-branch"
        bad_br["disposition_branch_id"] = "other-branch"
        self.assertEqual(
            apply_transfer_batch(
                state,
                [TransferLeg("M-BR", "R-1", 5.0, 60.0, 0.01, SG_ULSD, certification_kwargs=bad_br)],
                routes={"R-1": r_ulsd},
            )["reason"],
            "CERTIFICATION_BRANCH_MISMATCH",
        )

        # Future as_of_utc in certification_kwargs
        bad_fut = _valid_j08_kwargs()
        bad_fut["as_of_utc"] = "2026-06-15T23:59:00Z"
        self.assertEqual(
            apply_transfer_batch(
                state,
                [TransferLeg("M-FUT", "R-1", 5.0, 60.0, 0.01, SG_ULSD, certification_kwargs=bad_fut)],
                routes={"R-1": r_ulsd},
            )["reason"],
            "CERTIFICATION_FUTURE_AS_OF",
        )

        # Oversized volume exceeding certified usable_bbl (100 bbl)
        small_cert = _valid_j08_kwargs()
        small_cert["quantity_bbl"] = 1.0
        self.assertEqual(
            apply_transfer_batch(
                state,
                [TransferLeg("M-VOL", "R-1", 10.0, 60.0, 0.01, SG_ULSD, certification_kwargs=small_cert)],
                routes={"R-1": r_ulsd},
            )["reason"],
            "CERTIFICATION_VOLUME_INSUFFICIENT",
        )

    def test_finding4_delayed_arrival_honors_crossing_rule(self) -> None:
        max_dst = eq.volume_bbl_to_mass_kg(100.0, SG_ULSD)
        route = RouteSpec("R-D", "TK-SRC", "TK-DST", transit_delay_s=120.0, diversion_sink_id="TK-DIV")

        # crossing_rule="block" rejects even when diversion_sink_id is configured
        s_blk = _make_state({
            "TK-SRC": (0.0, 200.0, 5000.0),
            "TK-DST": (0.0, 100.0, max_dst - 100.0),
            "TK-DIV": (0.0, 100.0, 0.0),
        })
        self.assertEqual(
            apply_transfer_batch(
                s_blk,
                [TransferLeg("M-BLK", "R-D", 10.0, 60.0, 0.01, SG_ULSD, crossing_rule="block")],
                routes={"R-D": route},
            )["status"],
            "COMMITTED",
        )
        pre_blk = s_blk.to_checkpoint_bytes()
        res_blk = apply_transfer_batch(s_blk, [], routes={"R-D": route}, advance_clock_s=60.0)
        self.assertEqual(res_blk["status"], "REJECTED")
        self.assertEqual(res_blk["reason"], "DESTINATION_FULL_ON_ARRIVAL")
        self.assertEqual(s_blk.to_checkpoint_bytes(), pre_blk)

        # crossing_rule="divert" diverts overflow on arrival
        s_div = _make_state({
            "TK-SRC": (0.0, 200.0, 5000.0),
            "TK-DST": (0.0, 100.0, max_dst - 100.0),
            "TK-DIV": (0.0, 100.0, 0.0),
        })
        apply_transfer_batch(
            s_div,
            [TransferLeg("M-DIV", "R-D", 10.0, 60.0, 0.01, SG_ULSD, crossing_rule="divert")],
            routes={"R-D": route},
        )
        res_div = apply_transfer_batch(s_div, [], routes={"R-D": route}, advance_clock_s=60.0)
        self.assertEqual(res_div["status"], "COMMITTED", res_div)
        self.assertAlmostEqual(s_div.kernel.state.tanks["TK-DIV"].mass_kg, 500.0, places=9)
        self.assertTrue(reconcile_route(s_div, "R-D")["ok"])

    def test_finding5_throttle_with_loss_divert_min_and_ulp_overshoot(self) -> None:
        max_dst = eq.volume_bbl_to_mass_kg(100.0, SG_ULSD)
        # 5a. throttle with loss_fraction=0.2 on destination MAX crossing: 100 + 25 + 475 == 600
        s_thr = _make_state({"TK-SRC": (0.0, 200.0, 5000.0), "TK-DST": (0.0, 100.0, max_dst - 100.0)})
        r_thr = RouteSpec("R-1", "TK-SRC", "TK-DST", loss_fraction=0.2)
        out_thr = apply_transfer_batch(
            s_thr,
            [TransferLeg("M-THR", "R-1", 10.0, 60.0, 0.01, SG_ULSD, crossing_rule="throttle")],
            routes={"R-1": r_thr},
        )
        self.assertEqual(out_thr["status"], "COMMITTED", out_thr)
        rec = out_thr["receipts"][0]
        self.assertAlmostEqual(rec["accepted_kg"], 100.0, places=9)
        self.assertAlmostEqual(rec["loss_kg"], 25.0, places=9)
        self.assertAlmostEqual(rec["throttled_or_deferred_kg"], 475.0, places=9)
        self.assertAlmostEqual(rec["accepted_kg"] + rec["loss_kg"] + rec["throttled_or_deferred_kg"], 600.0, places=9)

        # 5b. divert on source MIN crossing records unaccepted_outflow_kg
        s_min = _make_state({"TK-SRC": (0.0, 200.0, 100.0), "TK-DST": (0.0, 200.0, 0.0)})
        r_min = RouteSpec("R-1", "TK-SRC", "TK-DST")
        out_min = apply_transfer_batch(
            s_min,
            [TransferLeg("M-MIN", "R-1", 10.0, 60.0, 0.01, SG_ULSD, crossing_rule="divert")],
            routes={"R-1": r_min},
        )
        self.assertEqual(out_min["status"], "COMMITTED", out_min)
        self.assertAlmostEqual(out_min["receipts"][0]["accepted_kg"], 100.0, places=9)
        self.assertAlmostEqual(out_min["receipts"][0]["diverted_kg"], 500.0, places=9)

        # 5c. 1-ULP overshoot on actual_out_kg=50.0, duration_s=3.0 under throttle
        s_ulp = _make_state({"TK-SRC": (0.0, 200.0, 50.0), "TK-DST": (0.0, 200.0, 0.0)})
        out_ulp = apply_transfer_batch(
            s_ulp,
            [TransferLeg("M-ULP", "R-1", 100.0 / 3.0, 3.0, 0.01, SG_ULSD, crossing_rule="throttle")],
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
                    "TK-DST": (0.0, 200.0, 1000.0),
                    "TK-DIV": (0.0, 200.0, 0.0),
                })
                r1 = RouteSpec("R-1", "TK-SRC", "TK-DST")
                r2 = RouteSpec("R-2", "TK-SRC", "TK-DIV", transit_delay_s=30.0)
                r_div = RouteSpec("R-DIV", "TK-SRC", "TK-DST", diversion_sink_id="TK-DIV")

                # Adopt topology containing only R-1 edge (missing R-2 and TK-DIV)
                _adopt_test_cfg0(reg, tmp_path, branch_id="baseline", edges=[("TK-SRC", "TK-DST")])

                # Missing diversion sink edge in active EDI topology
                res_sink = apply_transfer_batch(
                    s,
                    [TransferLeg("M-SINK", "R-DIV", 5.0, 60.0, 0.01, SG_ULSD)],
                    routes={"R-DIV": r_div},
                    edi_registry=reg,
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                )
                self.assertEqual(res_sink["reason"], "DIVERSION_SINK_NOT_IN_ACTIVE_EDI_TOPOLOGY")

                # Queue a delayed arrival on R-2, then try running R-1 when R-2 is absent from EDI topology
                s.transit_queue.append(
                    TransitEntry("M-Q", "R-2", 50.0, 0.5, "2026-06-15T12:00:00Z", "2026-06-15T12:00:30Z")
                )
                res_arr = apply_transfer_batch(
                    s,
                    [TransferLeg("M-1", "R-1", 5.0, 60.0, 0.01, SG_ULSD)],
                    routes={"R-1": r1, "R-2": r2},
                    edi_registry=reg,
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                )
                self.assertEqual(res_arr["status"], "REJECTED")
                self.assertEqual(res_arr["reason"], "ROUTE_NOT_IN_ACTIVE_EDI_TOPOLOGY")
            finally:
                reg.close()

    def test_finding7_in_batch_replay_and_line_params_conflict(self) -> None:
        state = _make_state({"TK-SRC": (0.0, 200.0, 5000.0), "TK-DST": (0.0, 200.0, 1000.0)})
        lp1 = {
            "diameter_m": 0.25, "length_m": 100.0, "roughness_m": 4.5e-5,
            "k_fittings": 2.0, "delta_z_m": 1.0, "delta_p_pa": 10000.0,
            "viscosity_pa_s": 0.002, "pump_h0_m": 50.0, "pump_cp_s2_m5": 100.0,
        }
        r1 = RouteSpec("R-1", "TK-SRC", "TK-DST", line_params=lp1)
        leg = TransferLeg("M-DUP", "R-1", 5.0, 60.0, 0.01, SG_ULSD)

        res = apply_transfer_batch(state, [leg, leg], routes={"R-1": r1})
        self.assertEqual(res["status"], "COMMITTED", res)
        self.assertEqual(len(res["receipts"]), 2)
        self.assertEqual(res["receipts"][0]["idempotency"], "NEW")
        self.assertEqual(res["receipts"][1]["idempotency"], "REPLAY")
        self.assertAlmostEqual(state.kernel.state.tanks["TK-SRC"].mass_kg, 4700.0, places=9)

        # Mutated line_params -> IDEMPOTENCY_CONFLICT
        lp2 = {**lp1, "pump_h0_m": 55.0}
        r2 = RouteSpec("R-1", "TK-SRC", "TK-DST", line_params=lp2)
        res_conf = apply_transfer_batch(state, [leg], routes={"R-1": r2})
        self.assertEqual(res_conf["status"], "REJECTED")
        self.assertEqual(res_conf["reason"], "IDEMPOTENCY_CONFLICT")

    def test_finding8_same_batch_arrival_settles_before_next_leg(self) -> None:
        state = _make_state({
            "TK-SRC": (0.0, 200.0, 5000.0),
            "TK-MID": (0.0, 200.0, 0.0),
            "TK-DST": (0.0, 200.0, 0.0),
        })
        routes = {
            "R-1": RouteSpec("R-1", "TK-SRC", "TK-MID", transit_delay_s=60.0),
            "R-2": RouteSpec("R-2", "TK-MID", "TK-DST"),
        }
        res = apply_transfer_batch(
            state,
            [
                TransferLeg("M-1", "R-1", 5.0, 60.0, 0.01, SG_ULSD),
                TransferLeg("M-2", "R-2", 5.0, 60.0, 0.01, SG_ULSD),
            ],
            routes=routes,
        )
        self.assertEqual(res["status"], "COMMITTED", res)
        self.assertEqual(len(res["arrivals"]), 1)
        self.assertAlmostEqual(state.kernel.state.tanks["TK-MID"].mass_kg, 0.0, places=9)
        self.assertAlmostEqual(state.kernel.state.tanks["TK-DST"].mass_kg, 300.0, places=9)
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
        state = _make_state({"TK-SRC": (0.0, 200.0, 5000.0), "TK-DST": (0.0, 200.0, 1000.0)})
        route = RouteSpec("R-1", "TK-SRC", "TK-DST", transit_delay_s=300.0)
        apply_transfer_batch(
            state,
            [TransferLeg("M-1", "R-1", 5.0, 60.0, 0.01, SG_ULSD)],
            routes={"R-1": route},
        )
        raw = state.to_checkpoint_bytes()
        restored = PairedTransferState.from_checkpoint_bytes(raw)
        self.assertEqual(restored.to_checkpoint_bytes(), raw)

        tampered = raw.replace(b'"clock_utc"', b'"clock_utx"')
        with self.assertRaises(ValueError):
            PairedTransferState.from_checkpoint_bytes(tampered)

        fork = PairedTransferState.from_checkpoint_bytes(raw, branch_id="child-fork")
        apply_transfer_batch(
            fork,
            [TransferLeg("M-2", "R-1", 5.0, 60.0, 0.01, SG_ULSD)],
            routes={"R-1": route},
        )
        self.assertEqual(state.to_checkpoint_bytes(), raw)
        self.assertNotEqual(fork.to_checkpoint_bytes(), raw)

    def test_round2_finding1_reused_route_id_and_checkpoint_endpoints(self) -> None:
        state = _make_state({
            "TK-A": (0.0, 200.0, 5000.0),
            "TK-B": (0.0, 200.0, 1000.0),
            "TK-DIV": (0.0, 200.0, 0.0),
        })
        r_no_div = RouteSpec("R-1", "TK-A", "TK-B", diversion_sink_id=None)
        self.assertEqual(
            apply_transfer_batch(
                state,
                [TransferLeg("M-1", "R-1", 5.0, 60.0, 0.01, SG_ULSD)],
                routes={"R-1": r_no_div},
            )["status"],
            "COMMITTED",
        )
        pre = state.to_checkpoint_bytes()
        r_with_div = RouteSpec("R-1", "TK-A", "TK-B", diversion_sink_id="TK-DIV")
        res = apply_transfer_batch(
            state,
            [TransferLeg("M-2", "R-1", 5.0, 60.0, 0.01, SG_ULSD, crossing_rule="divert")],
            routes={"R-1": r_with_div},
        )
        self.assertEqual(res["status"], "REJECTED")
        self.assertEqual(res["reason"], "ROUTE_ENDPOINT_MISMATCH")
        self.assertEqual(state.to_checkpoint_bytes(), pre)

        # Missing route_endpoints for existing route_ledgers rejected on restore
        import hashlib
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
                "TK-DST": (0.0, 100.0, max_dst - 600.0),
                "TK-DIV": (0.0, 200.0, 0.0),
            })
            rts = {
                "R-SLOW": RouteSpec("R-SLOW", "TK-S1", "TK-DST", transit_delay_s=600.0),
                "R-FAST": RouteSpec("R-FAST", "TK-S2", "TK-DST", transit_delay_s=120.0, diversion_sink_id="TK-DIV"),
            }
            # M-SLOW departs 12:00Z -> arrives 12:10Z (block, 500 kg)
            # M-FAST departs 12:01Z -> arrives 12:03Z (divert, 500 kg)
            # Both remain queued at batch end (12:02Z).
            res0 = apply_transfer_batch(
                st,
                [
                    TransferLeg("M-SLOW", "R-SLOW", 500.0 / 60.0, 60.0, 0.01, SG_ULSD, crossing_rule="block"),
                    TransferLeg("M-FAST", "R-FAST", 500.0 / 60.0, 60.0, 0.01, SG_ULSD, crossing_rule="divert"),
                ],
                routes=rts,
            )
            self.assertEqual(res0["status"], "COMMITTED", res0)
            return st, rts

        # Single-step advance to 12:15Z (advance_clock_s=780 from 12:02Z) -> REJECTED
        s_one, r_one = _setup()
        res_one = apply_transfer_batch(s_one, [], routes=r_one, advance_clock_s=780.0)
        self.assertEqual(res_one["status"], "REJECTED")
        self.assertEqual(res_one["reason"], "DESTINATION_FULL_ON_ARRIVAL")

        # Two-step advance (12:05Z then 12:15Z) -> step 1 commits, step 2 REJECTED
        s_two, r_two = _setup()
        res_a = apply_transfer_batch(s_two, [], routes=r_two, advance_clock_s=180.0)
        self.assertEqual(res_a["status"], "COMMITTED", res_a)
        res_b = apply_transfer_batch(s_two, [], routes=r_two, advance_clock_s=600.0)
        self.assertEqual(res_b["status"], "REJECTED")
        self.assertEqual(res_b["reason"], "DESTINATION_FULL_ON_ARRIVAL")

    def test_round2_finding3_branch_and_future_as_of_binding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            reg = EDIAdoptionRegistry(db_path=tmp_path / "edi.sqlite")
            try:
                _adopt_test_cfg0(reg, tmp_path, branch_id="baseline", edges=[("TK-SRC", "TK-DST")])
                base = _make_state({"TK-SRC": (0.0, 200.0, 5000.0), "TK-DST": (0.0, 200.0, 1000.0)}, branch_id="baseline")
                fork = PairedTransferState.from_checkpoint_bytes(base.to_checkpoint_bytes(), branch_id="fork-unadopted")
                route = RouteSpec("R-1", "TK-SRC", "TK-DST")
                leg = TransferLeg("M-1", "R-1", 5.0, 60.0, 0.01, SG_ULSD, certification_kwargs=_valid_j08_kwargs())

                # Cannot borrow baseline's EDI/J08 credentials on fork-unadopted
                res_br = apply_transfer_batch(
                    fork, [leg], routes={"R-1": route}, edi_registry=reg,
                    world_id="WORLD-PPC-V1", branch_id="baseline",
                )
                self.assertEqual(res_br["status"], "REJECTED")
                self.assertEqual(res_br["reason"], "BRANCH_MISMATCH")

                # Future as_of_utc rejected
                res_fut = apply_transfer_batch(
                    base, [leg], routes={"R-1": route}, edi_registry=reg,
                    world_id="WORLD-PPC-V1", branch_id="baseline",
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
                "TK-DST": (0.0, 100.0, max_dst - 1.0),
                "TK-DIV": (0.0, 100.0, 0.0),
            },
            sulfur_fracs={"TK-SRC": 1.0, "TK-DST": 0.0, "TK-DIV": 0.0},
        )
        route = RouteSpec("R-D", "TK-SRC", "TK-DST", transit_delay_s=120.0, diversion_sink_id="TK-DIV")
        res1 = apply_transfer_batch(
            state,
            [TransferLeg("M-S", "R-D", 49.0, 1.0, 1.0, SG_ULSD, crossing_rule="divert")],
            routes={"R-D": route},
        )
        self.assertEqual(res1["status"], "COMMITTED", res1)
        res2 = apply_transfer_batch(state, [], routes={"R-D": route}, advance_clock_s=180.0)
        self.assertEqual(res2["status"], "COMMITTED", res2)
        self.assertAlmostEqual(state.kernel.state.tanks["TK-DST"].mass_kg, max_dst, places=9)
        self.assertAlmostEqual(state.kernel.state.tanks["TK-DIV"].mass_kg, 48.0, places=9)
        self.assertTrue(reconcile_route(state, "R-D")["ok"])

    def test_round2_finding5_timedelta_sum_and_hydraulics_zero_div(self) -> None:
        state = _make_state({"TK-SRC": (0.0, 200.0, 5000.0), "TK-DST": (0.0, 200.0, 1000.0)})
        pre = state.to_checkpoint_bytes()
        r = RouteSpec("R-1", "TK-SRC", "TK-DST")
        res_td = apply_transfer_batch(
            state,
            [
                TransferLeg("M-1", "R-1", 1e-10, 1e11, 0.01, SG_ULSD),
                TransferLeg("M-2", "R-1", 1e-10, 1e11, 0.01, SG_ULSD),
                TransferLeg("M-3", "R-1", 1e-10, 1e11, 0.01, SG_ULSD),
            ],
            routes={"R-1": r},
        )
        self.assertEqual(res_td["status"], "REJECTED")
        self.assertEqual(res_td["reason"], "INVALID_DURATION")
        self.assertEqual(state.to_checkpoint_bytes(), pre)

        r_zero_d = RouteSpec(
            "R-Z",
            "TK-SRC",
            "TK-DST",
            line_params={
                "diameter_m": 0.0, "length_m": 100.0, "roughness_m": 4.5e-5,
                "k_fittings": 2.0, "delta_z_m": 1.0, "delta_p_pa": 10000.0,
                "viscosity_pa_s": 0.002, "pump_h0_m": 50.0, "pump_cp_s2_m5": 100.0,
            },
        )
        res_hyd = apply_transfer_batch(
            state,
            [TransferLeg("M-Z", "R-Z", 5.0, 60.0, 0.01, SG_ULSD)],
            routes={"R-Z": r_zero_d},
        )
        self.assertEqual(res_hyd["status"], "REJECTED")
        self.assertEqual(res_hyd["reason"], "HYDRAULICS_FAILED")
        self.assertEqual(state.to_checkpoint_bytes(), pre)


if __name__ == "__main__":
    unittest.main()
