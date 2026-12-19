#!/usr/bin/env python3
"""Tests for J13 (#134): atomic paired-side inventory transfers."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest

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
        request_id=f"REQ-{branch_id}",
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
            TransitEntry(
                "M-1", "R-1", 10.0, 0.1, "2026-06-15T12:05:00Z", "2026-06-15T12:00:00Z"
            )

    def test_exact_crossing_matches_equations_within_1e6s(self) -> None:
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
                disp_sum = (
                    got["accepted_kg"]
                    + got["throttled_or_deferred_kg"]
                    + got["diverted_kg"]
                    + got["blocked_kg"]
                )
                self.assertAlmostEqual(disp_sum, 5.0 * 60.0, places=9)

        # Deterministic interior sweep across MAX and MIN crossings for all rules
        for i in range(0, 1001, 25):
            opening = float(i)
            for rule in ("throttle", "divert", "block"):
                got_max = compute_four_dispositions(opening, 0.0, 1000.0, 10.0, 0.0, 0.0, 60.0, rule)
                ref_max = eq.step_tank_with_exact_crossing(opening, 0.0, 1000.0, 10.0, 0.0, 60.0, 0.0, rule)
                self.assertGreaterEqual(got_max["closing_kg"], 0.0)
                self.assertLessEqual(got_max["closing_kg"], 1000.0)
                self.assertAlmostEqual(got_max["closing_kg"], ref_max.closing_mass_kg, places=9)
                self.assertAlmostEqual(
                    got_max["accepted_kg"] + got_max["throttled_or_deferred_kg"] + got_max["diverted_kg"] + got_max["blocked_kg"],
                    600.0,
                    places=9,
                )
                got_min = compute_four_dispositions(opening, 0.0, 1000.0, 0.0, 10.0, 0.0, 60.0, rule)
                ref_min = eq.step_tank_with_exact_crossing(opening, 0.0, 1000.0, 0.0, 10.0, 60.0, 0.0, rule)
                self.assertGreaterEqual(got_min["closing_kg"], 0.0)
                self.assertLessEqual(got_min["closing_kg"], 1000.0)
                self.assertAlmostEqual(got_min["closing_kg"], ref_min.closing_mass_kg, places=9)
                self.assertAlmostEqual(
                    got_min["accepted_outflow_kg"] + got_min["unaccepted_outflow_kg"],
                    600.0,
                    places=9,
                )

    def test_replay_route_with_transit_delay_and_loss_conservation(self) -> None:
        state = _make_state(
            {
                "TK-SRC": (0.0, 200.0, 10000.0),
                "TK-DST": (0.0, 200.0, 2000.0),
            }
        )
        route = RouteSpec(
            "R-DELAY",
            "TK-SRC",
            "TK-DST",
            transit_delay_s=300.0,
            loss_fraction=0.02,
        )
        leg = TransferLeg("MOV-1", "R-DELAY", 10.0, 60.0, 0.01, SG_ULSD)

        res1 = apply_transfer_batch(state, [leg], routes={"R-DELAY": route})
        self.assertEqual(res1["status"], "COMMITTED", res1)
        self.assertEqual(len(state.transit_queue), 1)
        # Source debited 600 kg; loss = 12 kg; in transit = 588 kg; dest untouched
        self.assertAlmostEqual(state.kernel.state.tanks["TK-SRC"].mass_kg, 9400.0, places=9)
        self.assertAlmostEqual(state.kernel.state.tanks["TK-DST"].mass_kg, 2000.0, places=9)
        rec1 = reconcile_route(state, "R-DELAY")
        self.assertTrue(rec1["ok"], rec1)

        # Advance 180s -> still in transit (total elapsed 240s < 300s)
        res2 = apply_transfer_batch(state, [], routes={"R-DELAY": route}, advance_clock_s=180.0)
        self.assertEqual(res2["status"], "COMMITTED")
        self.assertEqual(len(state.transit_queue), 1)
        self.assertAlmostEqual(state.kernel.state.tanks["TK-DST"].mass_kg, 2000.0, places=9)

        # Advance 60s more -> total elapsed 300s, entry arrives at TK-DST!
        res3 = apply_transfer_batch(state, [], routes={"R-DELAY": route}, advance_clock_s=60.0)
        self.assertEqual(res3["status"], "COMMITTED")
        self.assertEqual(len(state.transit_queue), 0)
        self.assertEqual(len(res3["arrivals"]), 1)
        self.assertAlmostEqual(state.kernel.state.tanks["TK-DST"].mass_kg, 2588.0, places=9)
        self.assertAlmostEqual(state.element_balances["TK-DST"], 20.0 + 5.88, places=9)

        rec3 = reconcile_route(state, "R-DELAY")
        self.assertTrue(rec3["ok"], rec3)
        self.assertLessEqual(
            abs(rec3["route_mass"]["residual_kg"]),
            1e-9 * max(1.0, rec3["route_mass"]["throughput_kg"]),
        )
        self.assertLessEqual(
            abs(rec3["route_sulfur"]["residual_kg"]),
            1e-9 * max(1.0, rec3["route_sulfur"]["throughput_kg"]),
        )

    def test_four_dispositions_accepted_throttled_diverted_blocked(self) -> None:
        max_kg = eq.volume_bbl_to_mass_kg(100.0, SG_ULSD)
        # 1. Accepted (room available)
        s_acc = _make_state({"TK-SRC": (0.0, 200.0, 5000.0), "TK-DST": (0.0, 100.0, 1000.0)})
        r_acc = RouteSpec("R-1", "TK-SRC", "TK-DST")
        out_acc = apply_transfer_batch(
            s_acc,
            [TransferLeg("M-ACC", "R-1", 5.0, 60.0, 0.01, SG_ULSD, crossing_rule="block")],
            routes={"R-1": r_acc},
        )
        self.assertEqual(out_acc["status"], "COMMITTED")
        self.assertAlmostEqual(out_acc["receipts"][0]["accepted_kg"], 300.0, places=9)

        # 2. Throttled (destination 100 kg below max, requesting 600 kg)
        s_thr = _make_state({"TK-SRC": (0.0, 200.0, 5000.0), "TK-DST": (0.0, 100.0, max_kg - 100.0)})
        r_thr = RouteSpec("R-1", "TK-SRC", "TK-DST")
        out_thr = apply_transfer_batch(
            s_thr,
            [TransferLeg("M-THR", "R-1", 10.0, 60.0, 0.01, SG_ULSD, crossing_rule="throttle")],
            routes={"R-1": r_thr},
        )
        self.assertEqual(out_thr["status"], "COMMITTED", out_thr)
        self.assertAlmostEqual(out_thr["receipts"][0]["accepted_kg"], 100.0, places=9)
        self.assertAlmostEqual(out_thr["receipts"][0]["throttled_or_deferred_kg"], 500.0, places=9)
        self.assertAlmostEqual(s_thr.kernel.state.tanks["TK-DST"].mass_kg, max_kg, places=9)
        self.assertAlmostEqual(s_thr.kernel.state.tanks["TK-SRC"].mass_kg, 4900.0, places=9)
        self.assertTrue(reconcile_route(s_thr, "R-1")["ok"])

        # 3. Diverted (excess goes to diversion sink)
        s_div = _make_state({
            "TK-SRC": (0.0, 200.0, 5000.0),
            "TK-DST": (0.0, 100.0, max_kg - 100.0),
            "TK-DIV": (0.0, 100.0, 0.0),
        })
        r_div = RouteSpec("R-1", "TK-SRC", "TK-DST", diversion_sink_id="TK-DIV")
        out_div = apply_transfer_batch(
            s_div,
            [TransferLeg("M-DIV", "R-1", 10.0, 60.0, 0.01, SG_ULSD, crossing_rule="divert")],
            routes={"R-1": r_div},
        )
        self.assertEqual(out_div["status"], "COMMITTED", out_div)
        self.assertAlmostEqual(out_div["receipts"][0]["accepted_kg"], 100.0, places=9)
        self.assertAlmostEqual(out_div["receipts"][0]["diverted_kg"], 500.0, places=9)
        self.assertAlmostEqual(s_div.kernel.state.tanks["TK-DST"].mass_kg, max_kg, places=9)
        self.assertAlmostEqual(s_div.kernel.state.tanks["TK-DIV"].mass_kg, 500.0, places=9)
        self.assertTrue(reconcile_route(s_div, "R-1")["ok"])

        # 4. Blocked (rejected atomically, byte-identical state, blocked_kg reported)
        s_blk = _make_state({"TK-SRC": (0.0, 200.0, 5000.0), "TK-DST": (0.0, 100.0, max_kg - 100.0)})
        pre = s_blk.to_checkpoint_bytes()
        out_blk = apply_transfer_batch(
            s_blk,
            [TransferLeg("M-BLK", "R-1", 10.0, 60.0, 0.01, SG_ULSD, crossing_rule="block")],
            routes={"R-1": r_thr},
        )
        self.assertEqual(out_blk["status"], "REJECTED")
        self.assertEqual(out_blk["reason"], "DESTINATION_FULL")
        self.assertAlmostEqual(out_blk["details"]["blocked_kg"], 500.0, places=9)
        self.assertEqual(s_blk.to_checkpoint_bytes(), pre)

    def test_rejected_second_leg_leaves_full_state_byte_identical(self) -> None:
        state = _make_state({"TK-SRC": (0.0, 200.0, 5000.0), "TK-DST": (0.0, 200.0, 1000.0)})
        route = RouteSpec("R-1", "TK-SRC", "TK-DST", transit_delay_s=120.0)
        pre_wrapper = state.to_checkpoint_bytes()
        pre_kernel = state.kernel.checkpoint_bytes()
        pre_clock = state.clock_utc
        pre_queue = list(state.transit_queue)
        pre_ledgers = dict(state.route_ledgers)
        pre_elem = dict(state.element_balances)

        leg1 = TransferLeg("M-1", "R-1", 5.0, 60.0, 0.01, SG_ULSD)
        leg2_bad_rate = TransferLeg("M-2", "R-1", 0.0, 60.0, 0.01, SG_ULSD)
        res = apply_transfer_batch(state, [leg1, leg2_bad_rate], routes={"R-1": route})

        self.assertEqual(res["status"], "REJECTED")
        self.assertEqual(res["reason"], "INVALID_RATE")
        self.assertEqual(res["movement_id"], "M-2")
        self.assertTrue(res["checkpoint_bytes_unchanged"])
        self.assertEqual(state.to_checkpoint_bytes(), pre_wrapper)
        self.assertEqual(state.kernel.checkpoint_bytes(), pre_kernel)
        self.assertEqual(state.clock_utc, pre_clock)
        self.assertEqual(state.transit_queue, pre_queue)
        self.assertEqual(state.route_ledgers, pre_ledgers)
        self.assertEqual(state.element_balances, pre_elem)
        self.assertEqual(state.committed_movements, {})

    def test_rejection_modes_empty_stopped_hydraulics_j08_and_j12(self) -> None:
        # Empty source
        s_empty = _make_state({"TK-SRC": (0.0, 200.0, 0.0), "TK-DST": (0.0, 200.0, 100.0)})
        r = RouteSpec("R-1", "TK-SRC", "TK-DST")
        self.assertEqual(
            apply_transfer_batch(s_empty, [TransferLeg("M-1", "R-1", 5.0, 60.0, 0.01, SG_ULSD)], routes={"R-1": r})["reason"],
            "SOURCE_EMPTY",
        )

        # Stopped unit
        s = _make_state({"TK-SRC": (0.0, 200.0, 5000.0), "TK-DST": (0.0, 200.0, 100.0)})
        self.assertEqual(
            apply_transfer_batch(
                s,
                [TransferLeg("M-1", "R-1", 5.0, 60.0, 0.01, SG_ULSD, operating_state="STOPPED")],
                routes={"R-1": r},
            )["reason"],
            "UNIT_NOT_RUNNING",
        )

        # Failed EQ-03 hydraulics (tiny pipe diameter / weak pump head)
        r_hyd = RouteSpec(
            "R-HYD",
            "TK-SRC",
            "TK-DST",
            line_params={
                "diameter_m": 0.05,
                "length_m": 500.0,
                "roughness_m": 4.5e-5,
                "k_fittings": 10.0,
                "delta_z_m": 20.0,
                "delta_p_pa": 500000.0,
                "viscosity_pa_s": 0.005,
                "pump_h0_m": 10.0,
                "pump_cp_s2_m5": 1000.0,
            },
        )
        self.assertEqual(
            apply_transfer_batch(
                s,
                [TransferLeg("M-1", "R-HYD", 10.0, 60.0, 0.01, SG_ULSD)],
                routes={"R-HYD": r_hyd},
            )["reason"],
            "HYDRAULICS_INFEASIBLE",
        )

        # Failed J08 certification
        bad_j08 = _valid_j08_kwargs()
        bad_j08["assay_passed"] = False
        self.assertEqual(
            apply_transfer_batch(
                s,
                [TransferLeg("M-1", "R-1", 5.0, 60.0, 0.01, SG_ULSD, certification_kwargs=bad_j08)],
                routes={"R-1": r},
            )["reason"],
            "CERTIFICATION_FAILED",
        )

        # Passing J08 certification commits cleanly
        ok_j08 = _valid_j08_kwargs()
        ok_res = apply_transfer_batch(
            s,
            [TransferLeg("M-J08", "R-1", 5.0, 60.0, 0.01, SG_ULSD, certification_kwargs=ok_j08)],
            routes={"R-1": r},
        )
        self.assertEqual(ok_res["status"], "COMMITTED")

        # J12 missing adoption, early effective time, and missing topology edge
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            reg = EDIAdoptionRegistry(db_path=tmp_path / "edi.sqlite")
            try:
                s2 = _make_state({"TK-SRC": (0.0, 200.0, 5000.0), "TK-DST": (0.0, 200.0, 100.0)})
                pre = s2.to_checkpoint_bytes()
                res_missing = apply_transfer_batch(
                    s2,
                    [TransferLeg("M-1", "R-1", 5.0, 60.0, 0.01, SG_ULSD)],
                    routes={"R-1": r},
                    edi_registry=reg,
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                )
                self.assertEqual(res_missing["status"], "REJECTED")
                self.assertEqual(res_missing["reason"], "DENIED_MISSING_EDI_ADOPTION")
                self.assertEqual(s2.to_checkpoint_bytes(), pre)

                # Adopt with future effective_at_utc -> denied
                _adopt_test_cfg0(
                    reg,
                    tmp_path,
                    branch_id="future",
                    effective_at_utc="2026-06-16T00:00:00Z",
                    known_at_utc="2026-06-15T00:00:00Z",
                )
                res_early = apply_transfer_batch(
                    s2,
                    [TransferLeg("M-1", "R-1", 5.0, 60.0, 0.01, SG_ULSD)],
                    routes={"R-1": r},
                    edi_registry=reg,
                    world_id="WORLD-PPC-V1",
                    branch_id="future",
                )
                self.assertEqual(res_early["reason"], "DENIED_NOT_YET_EFFECTIVE")

                # Adopt with reversed edge -> ROUTE_NOT_IN_ACTIVE_EDI_TOPOLOGY
                _adopt_test_cfg0(reg, tmp_path, branch_id="reversed", edges=[("TK-DST", "TK-SRC")])
                res_edge = apply_transfer_batch(
                    s2,
                    [TransferLeg("M-1", "R-1", 5.0, 60.0, 0.01, SG_ULSD)],
                    routes={"R-1": r},
                    edi_registry=reg,
                    world_id="WORLD-PPC-V1",
                    branch_id="reversed",
                )
                self.assertEqual(res_edge["reason"], "ROUTE_NOT_IN_ACTIVE_EDI_TOPOLOGY")

                # Adopt matching edge -> COMMITTED
                _adopt_test_cfg0(reg, tmp_path, branch_id="baseline", edges=[("TK-SRC", "TK-DST")])
                res_ok = apply_transfer_batch(
                    s2,
                    [TransferLeg("M-1", "R-1", 5.0, 60.0, 0.01, SG_ULSD)],
                    routes={"R-1": r},
                    edi_registry=reg,
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                )
                self.assertEqual(res_ok["status"], "COMMITTED", res_ok)
            finally:
                reg.close()

    def test_idempotent_replay_and_conflict_rejection(self) -> None:
        state = _make_state({"TK-SRC": (0.0, 200.0, 5000.0), "TK-DST": (0.0, 200.0, 1000.0)})
        route = RouteSpec("R-1", "TK-SRC", "TK-DST")
        leg = TransferLeg("MOV-IDEM", "R-1", 5.0, 60.0, 0.01, SG_ULSD)

        res1 = apply_transfer_batch(state, [leg], routes={"R-1": route})
        self.assertEqual(res1["status"], "COMMITTED")
        post1_bytes = state.to_checkpoint_bytes()

        # Retry with exact same movement_id and payload -> REPLAY, endpoints changed once
        res2 = apply_transfer_batch(state, [leg], routes={"R-1": route})
        self.assertEqual(res2["status"], "COMMITTED")
        self.assertEqual(res2["receipts"][0]["idempotency"], "REPLAY")
        self.assertAlmostEqual(state.kernel.state.tanks["TK-SRC"].mass_kg, 4700.0, places=9)
        self.assertAlmostEqual(state.kernel.state.tanks["TK-DST"].mass_kg, 1300.0, places=9)
        self.assertEqual(state.to_checkpoint_bytes(), post1_bytes)

        # Retry with mutated payload -> CONFLICT, state byte-identical
        mutated = TransferLeg("MOV-IDEM", "R-1", 6.0, 60.0, 0.01, SG_ULSD)
        res3 = apply_transfer_batch(state, [mutated], routes={"R-1": route})
        self.assertEqual(res3["status"], "REJECTED")
        self.assertEqual(res3["reason"], "IDEMPOTENCY_CONFLICT")
        self.assertEqual(state.to_checkpoint_bytes(), post1_bytes)

        # Direct pure helper check
        self.assertEqual(classify_movement_idempotency({"a": True}, {"a": 1}), "CONFLICT")

    def test_multi_route_independent_reconciliation(self) -> None:
        state = _make_state({
            "A-SRC": (0.0, 200.0, 8000.0),
            "A-DST": (0.0, 200.0, 1000.0),
            "B-SRC": (0.0, 200.0, 6000.0),
            "B-DST": (0.0, 200.0, 500.0),
        })
        routes = {
            "R-A": RouteSpec("R-A", "A-SRC", "A-DST", loss_fraction=0.01),
            "R-B": RouteSpec("R-B", "B-SRC", "B-DST", loss_fraction=0.02),
        }
        legs = [
            TransferLeg("M-A", "R-A", 10.0, 60.0, 0.01, SG_ULSD),
            TransferLeg("M-B", "R-B", 5.0, 60.0, 0.02, SG_ULSD),
        ]
        res = apply_transfer_batch(state, legs, routes=routes)
        self.assertEqual(res["status"], "COMMITTED", res)
        rec_a = reconcile_route(state, "R-A")
        rec_b = reconcile_route(state, "R-B")
        self.assertTrue(rec_a["ok"], rec_a)
        self.assertTrue(rec_b["ok"], rec_b)

        # Total mass across both routes equals opening minus losses (no cross-route creation)
        total_final = sum(t.mass_kg for t in state.kernel.state.tanks.values())
        expected_final = (8000.0 + 1000.0 + 6000.0 + 500.0) - (6.0 + 6.0)
        self.assertAlmostEqual(total_final, expected_final, places=9)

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

        # Tampered checkpoint fails integrity check
        tampered = raw.replace(b'"clock_utc"', b'"clock_utx"')
        with self.assertRaises(ValueError):
            PairedTransferState.from_checkpoint_bytes(tampered)

        # Forked child mutates independently without touching parent
        fork = PairedTransferState.from_checkpoint_bytes(raw, branch_id="child-fork")
        apply_transfer_batch(
            fork,
            [TransferLeg("M-2", "R-1", 5.0, 60.0, 0.01, SG_ULSD)],
            routes={"R-1": route},
        )
        self.assertEqual(state.to_checkpoint_bytes(), raw)
        self.assertNotEqual(fork.to_checkpoint_bytes(), raw)
        self.assertIn("M-2", fork.committed_movements)
        self.assertNotIn("M-2", state.committed_movements)

    def test_conservation_and_sulfur_zero_mass_edge_cases(self) -> None:
        self.assertTrue(check_route_conservation(0.0, 0.0, 0.0, 0.0, 0.0)["ok"])
        self.assertFalse(check_route_conservation(0.0, 0.0, 0.0, 0.0, 1e-6)["ok"])
        self.assertTrue(check_sulfur_bounds(0.0, 0.0))
        self.assertFalse(check_sulfur_bounds(0.0, 1e-12))
        self.assertFalse(check_sulfur_bounds(0.1, 0.11))


if __name__ == "__main__":
    unittest.main()
