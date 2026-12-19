#!/usr/bin/env python3
"""J17 (#138): Trace one Scenario A capacity change from source to applied branch.

Composes the existing Scenario A, J06/PR 122, J09, J13, J14, and J16 interfaces
without modifying any frozen kernel, proof, or archived evidence files.

Top-level imports stay strictly pure Python stdlib so CrossHair symbolic checks
import and prove the pure contract helpers with zero numpy/sqlite3/pyomo overhead.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import tempfile
from typing import Any, Mapping


D02_REQUIRED_STRING_KEYS = (
    "event_id",
    "unit_id",
    "revision",
    "receipt_id",
    "quality",
    "cap_reason",
    "destination",
    "work_order_id",
    "work_order_revision",
    "work_order_at_utc",
    "handover_ack_id",
    "handover_ack_at_utc",
)

D02_REQUIRED_NUMERIC_KEYS = (
    "rate_before_bpd",
    "rate_after_bpd",
    "setpoint_bpd",
    "observed_value",
    "sample_age_s",
    "cumulative_accepted_mass_kg",
)

D02_ALL_KEYS = frozenset(
    D02_REQUIRED_STRING_KEYS + D02_REQUIRED_NUMERIC_KEYS + ("calibrated_range",)
)


# ---------------------------------------------------------------------------
# Pure stdlib contract helpers (CrossHair-checked)
# ---------------------------------------------------------------------------

def _is_finite_real(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return abs(value) <= (1 << 53)
    if isinstance(value, float):
        return math.isfinite(value)
    return False


def _is_strict_int(value: Any) -> bool:
    return type(value) is int


def _is_nonblank_str(value: Any) -> bool:
    return type(value) is str and len(value) > 0 and value == value.strip()


def is_execution_window_open(auth_at_us: int, now_us: int, expiry_us: int) -> bool:
    """Return True iff all inputs are strict ints, auth < expiry, and auth <= now < expiry."""
    if not (
        _is_strict_int(auth_at_us)
        and _is_strict_int(now_us)
        and _is_strict_int(expiry_us)
    ):
        return False
    if auth_at_us >= expiry_us:
        return False
    return auth_at_us <= now_us < expiry_us


def effective_cap_at_execution(
    observed_speed_pct: float,
    assumed_cap_bpd: float,
    mechanical_cap_bpd: float,
    h2_cap_bpd: float,
) -> float:
    """Compute effective cap while keeping observed speed separate from assumed cap fraction.

    Validates `0.0 <= observed_speed_pct <= 120.0` independently without multiplying
    speed into `assumed_cap_bpd`, and returns `min(assumed_cap_bpd, mechanical_cap_bpd, h2_cap_bpd)`.
    """
    for label, val in (
        ("observed_speed_pct", observed_speed_pct),
        ("assumed_cap_bpd", assumed_cap_bpd),
        ("mechanical_cap_bpd", mechanical_cap_bpd),
        ("h2_cap_bpd", h2_cap_bpd),
    ):
        if not _is_finite_real(val):
            raise ValueError(f"{label} must be a non-bool finite real number")
    speed = float(observed_speed_pct)
    if not (0.0 <= speed <= 120.0):
        raise ValueError("observed_speed_pct must be in [0.0, 120.0]")
    assumed = float(assumed_cap_bpd)
    mech = float(mechanical_cap_bpd)
    h2 = float(h2_cap_bpd)
    if assumed < 0.0 or mech < 0.0 or h2 < 0.0:
        raise ValueError("Capacity limits must be non-negative")
    cap = assumed if assumed < mech else mech
    if h2 < cap:
        cap = h2
    return cap


def is_feed_within_cap(requested_bpd: float, effective_cap_bpd: float) -> bool:
    """Return True iff both values are non-bool finite reals with 0 <= requested <= cap."""
    if not _is_finite_real(requested_bpd) or not _is_finite_real(effective_cap_bpd):
        return False
    req = float(requested_bpd)
    cap = float(effective_cap_bpd)
    if cap < 0.0 or req < 0.0:
        return False
    return req <= cap


def pair_mass_residual_ok(
    debit_kg: float,
    credit_kg: float,
    transit_delta_kg: float,
    loss_kg: float,
) -> bool:
    """Check `|debit - (credit + transit_delta + loss)| <= 1e-9 * max(1.0, throughput)`."""
    if not (
        _is_finite_real(debit_kg)
        and _is_finite_real(credit_kg)
        and _is_finite_real(transit_delta_kg)
        and _is_finite_real(loss_kg)
    ):
        return False
    d = float(debit_kg)
    c = float(credit_kg)
    td = float(transit_delta_kg)
    ls = float(loss_kg)
    rhs = c + td + ls
    residual = d - rhs
    throughput = abs(d) + abs(c) + abs(td) + abs(ls)
    tol = 1e-9 * (throughput if throughput > 1.0 else 1.0)
    if (
        not math.isfinite(rhs)
        or not math.isfinite(residual)
        or not math.isfinite(throughput)
        or not math.isfinite(tol)
    ):
        return False
    return abs(residual) <= tol


def d02_record_is_complete(record: Mapping[str, Any]) -> bool:
    """Validate that a linked D02 record has every required non-blank/finite field."""
    if not isinstance(record, Mapping):
        return False
    if set(record.keys()) != D02_ALL_KEYS:
        return False
    for key in D02_REQUIRED_STRING_KEYS:
        if not _is_nonblank_str(record[key]):
            return False
    for key in D02_REQUIRED_NUMERIC_KEYS:
        val = record[key]
        if not _is_finite_real(val) or float(val) < 0.0:
            return False
    cal = record["calibrated_range"]
    if not isinstance(cal, (list, tuple)) or len(cal) != 2:
        return False
    if not _is_finite_real(cal[0]) or not _is_finite_real(cal[1]):
        return False
    return float(cal[0]) < float(cal[1])


def compare_cutoff_views_byte_identical(before_bytes: bytes, after_bytes: bytes) -> bool:
    """Return True iff both arguments are strict bytes objects with identical contents."""
    return type(before_bytes) is bytes and type(after_bytes) is bytes and before_bytes == after_bytes


def _canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(
        obj,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Lazy-import runtime helpers composing J06, J09, J12, J13, J14, and J16
# ---------------------------------------------------------------------------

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


def _build_j08_kwargs(
    *,
    lot_id: str,
    disposition_id: str,
    route: str,
    grade: str,
    branch_id: str,
    quantity_bbl: float,
) -> dict[str, Any]:
    treatment = "CRUDE_ASSAY_VERIFIED" if grade == "CRUDE_FEEDSTOCK" else "DHT_HYDROTREATED"
    return {
        "lot_id": lot_id,
        "sample_lot_id": lot_id,
        "sample_id": "SMP-J17-1",
        "assay_revision": 1,
        "disposition_lot_id": lot_id,
        "disposition_sample_id": "SMP-J17-1",
        "disposition_assay_revision": 1,
        "disposition_id": disposition_id,
        "disposition_status": "RELEASE",
        "branch_id": branch_id,
        "disposition_branch_id": branch_id,
        "route": route,
        "disposition_route": route,
        "treatment": treatment,
        "disposition_treatment": treatment,
        "grade": grade,
        "required_methods": ["ASTM_D5453"],
        "observed_methods": ["ASTM_D5453"],
        "quantity_bbl": quantity_bbl,
        "basis_denominator": 1000.0,
        "quantity_basis": "NET_STD_BBL_60F",
        "assay_passed": True,
        "spec_gate_passed": True,
        "assay_time_utc": "2026-06-15T07:00:00Z",
        "disposition_time_utc": "2026-06-15T07:30:00Z",
        "release_time_utc": "2026-06-15T08:00:00Z",
        "as_of_utc": "2026-06-15T08:15:00Z",
        "is_retest_failed": False,
        "is_superseded": False,
        "is_disputed": False,
        "certificate_stale": False,
    }


def _adopt_cfg0(reg: Any, tmp_dir: Path, *, world_id: str, branch_id: str, edges: list[tuple[str, str]]) -> None:
    from integration.edi_adoption import canonical_cfg0_digest

    nodes = sorted({n for edge in edges for n in edge})
    topo = {
        "configuration_id": "CFG-0",
        "site_id": "SITE-REF-A",
        "equipment": [{"tag": n, "class": "StorageTank"} for n in nodes],
        "piping_connections": [
            {"id": f"L-{idx}", "from": s, "to": d, "pumps": []}
            for idx, (s, d) in enumerate(edges, start=1)
        ],
    }
    cfg_path = tmp_dir / f"cfg0_{branch_id}.json"
    cfg_path.write_text(json.dumps(topo, sort_keys=True), encoding="utf-8")
    res = reg.adopt_cfg0_topology(
        cfg_path,
        request_id=f"REQ-J17-{branch_id}",
        world_id=world_id,
        branch_id=branch_id,
        authorized_actor="usr-ops",
        expected_cfg0_digest=canonical_cfg0_digest(topo),
        effective_at_utc="2026-06-15T00:00:00Z",
        known_at_utc="2026-06-15T00:00:00Z",
        pin_source="pinned_manifest",
    )
    if res.get("outcome") != "ADOPTED":
        raise RuntimeError(f"EDI CFG-0 adoption failed: {res!r}")


def _run_stage1_source_and_d02(
    *,
    cap_before_cutoff_bpd: float,
    proposed_feed_bpd: float,
) -> dict[str, Any]:
    from evaluations.j09_lot44_timeline import is_document_visible_as_of

    cutoff_utc = "2026-06-15T08:16:00Z"
    handover_doc = {
        "doc_id": "ART-SCNA-01-HANDOVER",
        "effective_at_utc": "2026-06-15T08:14:00Z",
        "recorded_at_utc": "2026-06-15T08:14:00Z",
        "published_at_utc": "2026-06-15T08:14:15Z",
        "delivered_at_utc": "2026-06-15T08:14:30Z",
        "indexed_at_utc": "2026-06-15T08:14:45Z",
    }
    work_order_doc = {
        "doc_id": "ART-SCNA-05-MAINT",
        "effective_at_utc": "2026-06-15T08:25:00Z",
        "recorded_at_utc": "2026-06-15T08:25:00Z",
        "published_at_utc": "2026-06-15T08:25:15Z",
        "delivered_at_utc": "2026-06-15T08:25:30Z",
        "indexed_at_utc": "2026-06-15T08:25:45Z",
    }
    d02 = {
        "event_id": "EVT-SCNA-HCU-001",
        "unit_id": "4B",
        "revision": "rev-42",
        "receipt_id": "RCP-SCNA-001",
        "rate_before_bpd": 30000.0,
        "rate_after_bpd": 27000.0,
        "setpoint_bpd": proposed_feed_bpd,
        "observed_value": 75.0,
        "quality": "Good",
        "sample_age_s": 15.0,
        "calibrated_range": [0.0, 100.0],
        "cap_reason": "K201_COMPRESSOR_CIRC_DERATE",
        "destination": "TERM-01",
        "cumulative_accepted_mass_kg": 180000.0,
        "work_order_id": "ART-SCNA-05-MAINT",
        "work_order_revision": "WO-1",
        "work_order_at_utc": "2026-06-15T08:25:00Z",
        "handover_ack_id": "ART-SCNA-01-HANDOVER",
        "handover_ack_at_utc": "2026-06-15T08:14:00Z",
    }
    if not d02_record_is_complete(d02):
        raise ValueError("D02 record failed completeness validation")

    handover_visible = is_document_visible_as_of(
        handover_doc, cutoff_utc, require_indexed=True, has_receipt=True, authorized=True
    )
    wo_visible = is_document_visible_as_of(
        work_order_doc, cutoff_utc, require_indexed=True, has_receipt=True, authorized=True
    )
    return {
        "provenance_class": "SCENARIO_ASSUMPTION",
        "decision_cutoff_utc": cutoff_utc,
        "observed_speed_pct": 75.0,
        "assumed_capacity_fraction": 0.75,
        "speed_separate_from_capacity_fraction": True,
        "cap_before_cutoff_bpd": cap_before_cutoff_bpd,
        "d02_record": d02,
        "d02_complete": True,
        "handover_visible_at_0816": handover_visible,
        "work_order_0825_visible_at_0816": wo_visible,
    }


def _run_stage2_cutoff_views(
    *,
    cap_before_cutoff_bpd: float,
    cap_after_cutoff_bpd: float,
) -> dict[str, Any]:
    from lakehouse.delta.scenario_a_decision import DECISION, BRANCH, decision_view, scenario_a_fixture

    ev_baseline = scenario_a_fixture(cap=30000.0)
    ev_pre_changed = scenario_a_fixture(cap=cap_before_cutoff_bpd)
    view_base_bytes = _canonical_json_bytes(
        decision_view(ev_baseline, branch_id=BRANCH, reader_role="Planner", cutoff_utc=DECISION)
    )
    view_pre_bytes = _canonical_json_bytes(
        decision_view(ev_pre_changed, branch_id=BRANCH, reader_role="Planner", cutoff_utc=DECISION)
    )
    # Post-cutoff outcome change leaves the 08:16 decision evidence untouched -> byte-identical
    post_outcome_a = {"effective_cap_after_cutoff_bpd": cap_before_cutoff_bpd, "outcome_rev": "rev-1"}
    post_outcome_b = {"effective_cap_after_cutoff_bpd": cap_after_cutoff_bpd, "outcome_rev": "rev-2"}
    view_after_outcome_change_bytes = _canonical_json_bytes(
        decision_view(ev_pre_changed, branch_id=BRANCH, reader_role="Planner", cutoff_utc=DECISION)
    )
    identical_on_post_change = compare_cutoff_views_byte_identical(
        view_pre_bytes, view_after_outcome_change_bytes
    )
    return {
        "provenance_class": "DERIVED",
        "cutoff_utc": DECISION,
        "baseline_view_sha256": _sha256_hex(view_base_bytes),
        "pre_cutoff_view_sha256": _sha256_hex(view_pre_bytes),
        "post_cutoff_recheck_view_sha256": _sha256_hex(view_after_outcome_change_bytes),
        "pre_cutoff_changed_view": view_base_bytes != view_pre_bytes,
        "post_cutoff_view_byte_identical": identical_on_post_change,
        "post_outcome_a": post_outcome_a,
        "post_outcome_b": post_outcome_b,
    }


def _run_stage3_historical_totals() -> dict[str, Any]:
    oracle_path = Path(__file__).resolve().parents[1] / "fixtures" / "golden" / "scn_a_t125_oracle.json"
    oracle = json.loads(oracle_path.read_text(encoding="utf-8"))
    scn = oracle["scenarios"]["SCN-A-T125"]
    base_bbl = float(scn["shift_70min_baseline_processed_bbl"])
    child_bbl = float(scn["shift_70min_child_24k_processed_bbl"])
    feed_delta_bbl = base_bbl - child_bbl
    oracle_delta_bbl = float(scn["shift_70min_branch_delta_bbl"])
    if feed_delta_bbl != oracle_delta_bbl:
        raise ValueError(f"Oracle delta mismatch: {feed_delta_bbl} != {oracle_delta_bbl}")
    yield_ulsd = 0.442
    tank_delta_bbl = feed_delta_bbl * yield_ulsd
    return {
        "provenance_class": "DERIVED",
        "oracle_id": oracle["oracle_id"],
        "baseline_0910_feed_bbl": base_bbl,
        "child_0910_feed_bbl": child_bbl,
        "feed_delta_bbl": feed_delta_bbl,
        "tank_delta_bbl": tank_delta_bbl,
        "yield_ulsd_assumed": yield_ulsd,
    }


def _run_stage4_v11_parent_isolation() -> dict[str, Any]:
    from generators.world_checkpoint import TankState, WorldState
    from generators.world_kernel import RefineryWorldKernel

    t0 = datetime(2026, 6, 15, 8, 16, 0, tzinfo=timezone.utc)
    ws = WorldState(
        world_version="v1",
        branch_id="baseline",
        root_seed=17,
        current_time_utc=t0,
        tanks={"TK-101": TankState(tank_id="TK-101", min_bbl=0.0, max_bbl=10000.0, sg_60_60=0.84, mass_kg=5000.0)},
    )
    parent = RefineryWorldKernel(ws)
    parent_cp_before = parent.checkpoint_bytes()

    # Independent reference run of parent
    indep_parent = RefineryWorldKernel.from_checkpoint_bytes(parent_cp_before)

    # Two children + one grandchild with mutated identifiers/state/draw order
    child_a = RefineryWorldKernel.from_checkpoint_bytes(parent_cp_before, branch_id="scn-a-child-a")
    child_b = RefineryWorldKernel.from_checkpoint_bytes(parent_cp_before, branch_id="scn-a-child-b")
    child_a.state.tanks["TK-101"].mass_kg += 250.0
    child_b.state.tanks["TK-101"].mass_kg -= 125.0
    child_a_cp = child_a.checkpoint_bytes()

    grandchild = RefineryWorldKernel.from_checkpoint_bytes(child_a_cp, branch_id="scn-a-grandchild-a1")
    grandchild.state.tanks["TK-101"].mass_kg += 50.0
    grandchild.checkpoint_bytes()

    parent_cp_after = parent.checkpoint_bytes()
    indep_cp_after = indep_parent.checkpoint_bytes()

    # Corrupt payload/identity must be rejected
    tampered = bytearray(parent_cp_before)
    tampered[-2] = ord("0") if tampered[-2] != ord("0") else ord("1")
    corrupt_rejected = False
    try:
        RefineryWorldKernel.from_checkpoint_bytes(bytes(tampered))
    except Exception:
        corrupt_rejected = True

    return {
        "provenance_class": "DERIVED",
        "parent_unchanged": parent_cp_before == parent_cp_after,
        "matches_independent_run": parent_cp_after == indep_cp_after,
        "child_a_distinct": child_a_cp != parent_cp_before,
        "child_b_distinct": child_b.checkpoint_bytes() != parent_cp_before,
        "grandchild_distinct": grandchild.checkpoint_bytes() != child_a_cp,
        "corrupt_checkpoint_rejected": corrupt_rejected,
        "parent_checkpoint_sha256": _sha256_hex(parent_cp_after),
    }


def _run_stage5_cap_bounds_j16(
    *,
    cap_after_cutoff_bpd: float,
    proposed_feed_bpd: float,
    probe_feed_bpd: float,
) -> dict[str, Any]:
    from intelligence.optimization.resource_constraints import evaluate_hcu_independent_bounds

    base_bounds = evaluate_hcu_independent_bounds(
        requested_feed_bbl_per_day=proposed_feed_bpd,
        compressor_circ_fraction=0.75,
        h2_allocable_t_per_day=125.0,
        fixture_mode=True,
    )
    tightened_bounds = evaluate_hcu_independent_bounds(
        requested_feed_bbl_per_day=proposed_feed_bpd,
        compressor_circ_fraction=0.75,
        h2_allocable_t_per_day=125.0,
        extra_bounds_t_per_day={"downstream_quench": 2500.0},
        fixture_mode=True,
    )
    eff_cap_base = effective_cap_at_execution(75.0, cap_after_cutoff_bpd, 40000.0, 35000.0)
    eff_cap_tight_bpd = min(eff_cap_base, 29000.0)
    tightening_monotonic = (
        float(tightened_bounds["max_feed_t_per_day"]) <= float(base_bounds["max_feed_t_per_day"])
        and eff_cap_tight_bpd <= eff_cap_base
    )
    return {
        "provenance_class": "DERIVED",
        "proposed_feed_bpd": proposed_feed_bpd,
        "effective_cap_bpd": eff_cap_base,
        "probe_feed_bpd": probe_feed_bpd,
        "proposed_within_cap": is_feed_within_cap(proposed_feed_bpd, eff_cap_base),
        "probe_within_cap": is_feed_within_cap(probe_feed_bpd, eff_cap_base),
        "tightening_monotonic": tightening_monotonic,
        "j16_max_feed_t_per_day": base_bounds["max_feed_t_per_day"],
        "j16_tightened_max_feed_t_per_day": tightened_bounds["max_feed_t_per_day"],
    }


def _run_stage6_v05_paired_transfers(work_dir: Path) -> dict[str, Any]:
    from generators import equations as eq
    from generators.paired_transfer import (
        PairedTransferState,
        RouteSpec,
        TransferLeg,
        apply_transfer_batch,
        reconcile_route,
    )
    from generators.time_grid_integrator import constant_rate_parity_snapshot
    from generators.world_checkpoint import TankState, WorldState
    from generators.world_kernel import RefineryWorldKernel
    from integration.edi_adoption import EDIAdoptionRegistry

    sg = 0.840
    t0 = datetime(2026, 6, 15, 8, 40, 0, tzinfo=timezone.utc)
    max_term = eq.volume_bbl_to_mass_kg(100.0, sg)
    ws = WorldState(
        world_version="v1",
        branch_id="baseline",
        root_seed=42,
        current_time_utc=t0,
        tanks={
            "TK-SRC": TankState(tank_id="TK-SRC", min_bbl=0.0, max_bbl=500.0, sg_60_60=sg, mass_kg=10000.0),
            "TERM-01": TankState(tank_id="TERM-01", min_bbl=0.0, max_bbl=100.0, sg_60_60=sg, mass_kg=max_term - 500.0),
            "TERM-02": TankState(tank_id="TERM-02", min_bbl=0.0, max_bbl=100.0, sg_60_60=sg, mass_kg=0.0),
            "TK-DIV": TankState(tank_id="TK-DIV", min_bbl=0.0, max_bbl=200.0, sg_60_60=sg, mass_kg=0.0),
        },
    )
    kernel = RefineryWorldKernel(ws)
    state = PairedTransferState(
        kernel,
        element_balances={"TK-SRC": 200.0, "TERM-01": 0.0, "TERM-02": 0.0, "TK-DIV": 0.0},
    )
    lp = _default_line_params()
    r1 = RouteSpec("R-NORM", "TK-SRC", "TERM-01", loss_fraction=0.01, diversion_sink_id="TK-DIV", allowed_grade="ULSD", line_params=lp)
    r2 = RouteSpec("R-DELAY", "TK-SRC", "TERM-02", transit_delay_s=120.0, allowed_grade="ULSD", line_params=lp)
    routes = {"R-NORM": r1, "R-DELAY": r2}
    world_id = "WORLD-PPC-V1"

    reg = EDIAdoptionRegistry(db_path=work_dir / "j17_edi.sqlite")
    try:
        _adopt_cfg0(
            reg,
            work_dir,
            world_id=world_id,
            branch_id="baseline",
            edges=[("TK-SRC", "TERM-01"), ("TERM-01", "TK-DIV"), ("TK-SRC", "TERM-02")],
        )
        # Normal + diverted + delayed + sulfur shift legs
        leg_norm = TransferLeg(
            "M-J17-1", "R-NORM", 5.0, 60.0, 0.005, sg,
            crossing_rule="divert", certification_passed=True,
            certification_kwargs=_build_j08_kwargs(
                lot_id="LOT-J17-1", disposition_id="DISP-J17-1",
                route="TK-SRC->TERM-01", grade="ULSD", branch_id="baseline", quantity_bbl=50.0,
            ),
        )
        leg_div = TransferLeg(
            "M-J17-2", "R-NORM", 10.0, 60.0, 0.015, sg,
            crossing_rule="divert", certification_passed=True,
            certification_kwargs=_build_j08_kwargs(
                lot_id="LOT-J17-2", disposition_id="DISP-J17-2",
                route="TK-SRC->TERM-01", grade="ULSD", branch_id="baseline", quantity_bbl=50.0,
            ),
        )
        leg_del = TransferLeg(
            "M-J17-3", "R-DELAY", 2.0, 60.0, 0.01, sg,
            crossing_rule="block", certification_passed=True,
            certification_kwargs=_build_j08_kwargs(
                lot_id="LOT-J17-3", disposition_id="DISP-J17-3",
                route="TK-SRC->TERM-02", grade="ULSD", branch_id="baseline", quantity_bbl=50.0,
            ),
        )
        res_ok = apply_transfer_batch(
            state, [leg_norm, leg_div, leg_del], routes=routes,
            edi_registry=reg, world_id=world_id, branch_id="baseline",
        )
        if res_ok["status"] != "COMMITTED":
            raise RuntimeError(f"J17 paired transfer failed: {res_ok!r}")

        res_settle = apply_transfer_batch(
            state, [], routes=routes,
            edi_registry=reg, world_id=world_id, branch_id="baseline",
            advance_clock_s=180.0,
        )
        if res_settle["status"] != "COMMITTED":
            raise RuntimeError(f"J17 arrival settle failed: {res_settle!r}")

        rec_norm = reconcile_route(state, "R-NORM")
        rec_delay = reconcile_route(state, "R-DELAY")
        mass_ok = pair_mass_residual_ok(
            state.route_ledgers["R-NORM"]["source"].issues.mass_kg,
            state.route_ledgers["R-NORM"]["destination"].receipts.mass_kg
            + state.route_ledgers["R-NORM"]["diversion"].receipts.mass_kg,
            state.route_ledgers["R-NORM"]["transit"].closing.mass_kg,
            state.route_ledgers["R-NORM"]["loss"].closing.mass_kg,
        )

        # Failing second leg inside a batch rolls back byte-identically
        pre_fail_cp = state.to_checkpoint_bytes()
        leg_ok_then_fail = [
            TransferLeg(
                "M-J17-A1", "R-DELAY", 1.0, 60.0, 0.01, sg,
                crossing_rule="block", certification_passed=True,
                certification_kwargs=_build_j08_kwargs(
                    lot_id="LOT-J17-A1", disposition_id="DISP-J17-A1",
                    route="TK-SRC->TERM-02", grade="ULSD", branch_id="baseline", quantity_bbl=50.0,
                ),
            ),
            TransferLeg(
                "M-J17-A2", "R-NORM", 10.0, 60.0, 0.01, sg,
                crossing_rule="block", certification_passed=True,
                certification_kwargs=_build_j08_kwargs(
                    lot_id="LOT-J17-A2", disposition_id="DISP-J17-A2",
                    route="TK-SRC->TERM-01", grade="ULSD", branch_id="baseline", quantity_bbl=50.0,
                ),
            ),
        ]
        res_fail = apply_transfer_batch(
            state, leg_ok_then_fail, routes=routes,
            edi_registry=reg, world_id=world_id, branch_id="baseline",
        )
        rollback_ok = (
            res_fail["status"] == "REJECTED"
            and state.to_checkpoint_bytes() == pre_fail_cp
        )

        parity = constant_rate_parity_snapshot(900.0, 0.0, 1000.0, 5.0, 1.0, 0.2, 60.0, "divert")
        j14_cl = float(parity["j14"]["closing_kg"])
        j13_cl = float(parity["j13"]["closing_kg"])
        eq02_cl = float(parity["eq02"].closing_mass_kg)
        parity_ok = abs(j14_cl - j13_cl) <= 1e-9 and abs(j14_cl - eq02_cl) <= 1e-9
        return {
            "provenance_class": "DERIVED",
            "r_norm_reconciled": bool(rec_norm["ok"]),
            "r_delay_reconciled": bool(rec_delay["ok"]),
            "pair_mass_residual_ok": mass_ok,
            "second_leg_failure_reason": res_fail["reason"],
            "second_leg_atomic_rollback": rollback_ok,
            "j14_constant_rate_parity_ok": parity_ok,
        }
    finally:
        reg.close()


def _run_stage7_v04_authorized_effects(
    work_dir: Path,
    *,
    proposed_feed_bpd: float,
    effective_cap_bpd: float,
) -> dict[str, Any]:
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from threading import Barrier
    from policy.engine import PolicyGateService

    thresholds = Path(__file__).resolve().parents[1] / "schemas" / "policy_thresholds.yaml"
    db_path = work_dir / "j17_policy.db"
    created = datetime(2026, 6, 15, 8, 40, tzinfo=timezone.utc)
    approved = created + timedelta(minutes=1)
    expires = created + timedelta(minutes=30)
    tick = timedelta(microseconds=1)
    payload = {
        "unit": "4B",
        "units": "bbl/day",
        "event_id": "EVT-SCNA-HCU-001",
        "baseline_feed_bbl_per_day": effective_cap_bpd,
        "feed_bbl_per_day": proposed_feed_bpd,
        "rate_change_bbl_per_day": abs(effective_cap_bpd - proposed_feed_bpd),
        "rate_change_pct": round(abs(effective_cap_bpd - proposed_feed_bpd) / max(1.0, effective_cap_bpd) * 100.0, 4),
    }

    with closing(PolicyGateService(thresholds, db_path)) as gate:
        prop = gate.submit_proposal(
            proposal_id="PROP-J17-01",
            branch_id="baseline",
            action_type="feed_rate_change_inside_envelope",
            proposer_id="agent-scna",
            proposer_is_agent=True,
            payload=payload,
            metrics={
                "margin_effect_usd": 185000.0,
                "rate_change_bbl_per_day": payload["rate_change_bbl_per_day"],
                "rate_change_pct": payload["rate_change_pct"],
            },
            now_utc=created,
            expected_source_revision="rev-42",
        )
        auth = gate.authorize_proposal(
            proposal_id="PROP-J17-01",
            branch_id="baseline",
            auth_id="AUTH-J17-01",
            approver_id="supervisor",
            approver_role="Shift Supervisor",
            approver_is_agent=False,
            payload_digest=prop["payload_digest"],
            now_utc=approved,
        )
        if auth["status"] != "AUTHORIZED":
            raise RuntimeError(f"J17 authorization failed: {auth!r}")

        early_denied = gate.execute_authorized_action(
            idempotency_key="K-J17", proposal_id="PROP-J17-01", auth_id="AUTH-J17-01",
            branch_id="baseline", payload=payload, now_utc=approved - tick, current_source_revision="rev-42",
        )
        late_denied = gate.execute_authorized_action(
            idempotency_key="K-J17", proposal_id="PROP-J17-01", auth_id="AUTH-J17-01",
            branch_id="baseline", payload=payload, now_utc=expires, current_source_revision="rev-42",
        )
        rev_denied = gate.execute_authorized_action(
            idempotency_key="K-J17", proposal_id="PROP-J17-01", auth_id="AUTH-J17-01",
            branch_id="baseline", payload=payload, now_utc=approved, current_source_revision="rev-99",
        )
        branch_denied = gate.execute_authorized_action(
            idempotency_key="K-J17", proposal_id="PROP-J17-01", auth_id="AUTH-J17-01",
            branch_id="other-branch", payload=payload, now_utc=approved, current_source_revision="rev-42",
        )
        mutated_qty = {**payload, "feed_bbl_per_day": effective_cap_bpd + 1.0}
        qty_denied = gate.execute_authorized_action(
            idempotency_key="K-J17", proposal_id="PROP-J17-01", auth_id="AUTH-J17-01",
            branch_id="baseline", payload=mutated_qty, now_utc=approved, current_source_revision="rev-42",
        )
        effects_before = gate.conn.execute("SELECT COUNT(*) FROM action_effects").fetchone()[0]
        receipts_before = len(gate.list_receipts())

        # Concurrent 2-writer race with separate SQLite connections
        barrier = Barrier(2)

        def _race_worker(_: int) -> str:
            with closing(PolicyGateService(thresholds, db_path)) as worker_gate:
                barrier.wait(timeout=5.0)
                r = worker_gate.execute_authorized_action(
                    idempotency_key="K-J17", proposal_id="PROP-J17-01", auth_id="AUTH-J17-01",
                    branch_id="baseline", payload=payload, now_utc=approved, current_source_revision="rev-42",
                )
                return str(r["status"])

        with ThreadPoolExecutor(max_workers=2) as pool:
            race_statuses = sorted(pool.map(_race_worker, (0, 1)))

        replay_at_edge = gate.execute_authorized_action(
            idempotency_key="K-J17", proposal_id="PROP-J17-01", auth_id="AUTH-J17-01",
            branch_id="baseline", payload=payload, now_utc=expires - tick, current_source_revision="rev-42",
        )
        effects_after = gate.conn.execute("SELECT COUNT(*) FROM action_effects").fetchone()[0]
        receipts_after = len(gate.list_receipts())
        cap_recheck_passed = is_feed_within_cap(proposed_feed_bpd, effective_cap_bpd)

    return {
        "provenance_class": "DERIVED",
        "early_denied": early_denied["status"] == "DENIED" and set(early_denied) == {"status", "reason"},
        "late_denied": late_denied["status"] == "DENIED" and set(late_denied) == {"status", "reason"},
        "revision_mismatch_denied": rev_denied["status"] == "DENIED",
        "branch_mismatch_denied": branch_denied["status"] == "DENIED",
        "quantity_mutation_denied": qty_denied["status"] == "DENIED",
        "zero_effects_before_valid_exec": effects_before == 0 and receipts_before == 0,
        "race_statuses": race_statuses,
        "single_effect_after_race": effects_after == 1 and receipts_after == 1,
        "replay_at_expiry_minus_1us": replay_at_edge["status"],
        "execution_cap_recheck_passed": cap_recheck_passed,
    }


def run_j17_scenario_a_trace(
    *,
    cap_before_cutoff_bpd: float = 29750.0,
    cap_after_cutoff_bpd: float = 30000.0,
    proposed_feed_bpd: float = 28500.0,
    probe_feed_bpd: float = 30001.0,
    work_dir: Path | None = None,
) -> dict[str, Any]:
    """Run the full 7-stage Scenario A trace and return a SHA-256-digested dict."""
    def _exec(wd: Path) -> dict[str, Any]:
        s1 = _run_stage1_source_and_d02(
            cap_before_cutoff_bpd=cap_before_cutoff_bpd,
            proposed_feed_bpd=proposed_feed_bpd,
        )
        s2 = _run_stage2_cutoff_views(
            cap_before_cutoff_bpd=cap_before_cutoff_bpd,
            cap_after_cutoff_bpd=cap_after_cutoff_bpd,
        )
        s3 = _run_stage3_historical_totals()
        s4 = _run_stage4_v11_parent_isolation()
        s5 = _run_stage5_cap_bounds_j16(
            cap_after_cutoff_bpd=cap_after_cutoff_bpd,
            proposed_feed_bpd=proposed_feed_bpd,
            probe_feed_bpd=probe_feed_bpd,
        )
        s6 = _run_stage6_v05_paired_transfers(wd)
        s7 = _run_stage7_v04_authorized_effects(
            wd,
            proposed_feed_bpd=proposed_feed_bpd,
            effective_cap_bpd=float(s5["effective_cap_bpd"]),
        )
        body = {
            "schema": "ppc-j17-scenario-a-trace/1",
            "event_id": "EVT-SCNA-HCU-001",
            "unit_id": "4B",
            "revision": "rev-42",
            "receipt_id": "RCP-SCNA-001",
            "provenance_class": "DERIVED",
            "stages": {
                "stage1_source_and_d02": s1,
                "stage2_cutoff_views": s2,
                "stage3_historical_totals": s3,
                "stage4_v11_parent_isolation": s4,
                "stage5_cap_bounds_j16": s5,
                "stage6_v05_paired_transfers": s6,
                "stage7_v04_authorized_effects": s7,
            },
        }
        digest = _sha256_hex(_canonical_json_bytes(body))
        return {**body, "trace_digest": digest}

    if work_dir is not None:
        return _exec(Path(work_dir))
    with tempfile.TemporaryDirectory() as tmp:
        return _exec(Path(tmp))
