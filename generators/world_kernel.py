#!/usr/bin/env python3
"""Deterministic Refinery A v1 Canonical World Kernel (WORLD-001, WORLD-002, ADR-0043).

Implements:
- Hybrid 1-minute canonical process clock with exact intra-step bound crossings (EQ-02)
- Semantic-keyed PCG64 paired RNG streams (identical exogenous shocks across sibling branches)
- Deterministic event ordering, idempotent delivery keys, and conflict rejection
- Atomic immutable checkpoints with SHA-256 state digest
- Isolated child branch fork and replay (zero parent mutation, PO-09)
- America/Chicago 23-hour / 25-hour DST business-day parity (PO-11)
"""
from __future__ import annotations

from bisect import insort_right
import copy
import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping
from zoneinfo import ZoneInfo

import numpy as np

from generators import equations as eq
from generators import world_checkpoint as cut
from generators.world_checkpoint import EVENT_ORDER_PRIORITY, TankState, WorldEvent, WorldState

CHICAGO_TZ = ZoneInfo("America/Chicago")


def paired_rng(root_seed: int, stream_key: str) -> np.random.Generator:
    """Semantic-keyed PCG64 RNG stream independent of branch_id (paired exogenous shocks, WORLD-002 §5)."""
    h = hashlib.sha256(f"{root_seed}:{stream_key}".encode("utf-8")).digest()
    seed_int = int.from_bytes(h[:16], "big")
    return np.random.Generator(np.random.PCG64(seed_int))


def local_business_day_elapsed_hours(date_iso: str, start_hour_local: int = 6) -> float:
    """Return exact elapsed UTC hours in an America/Chicago business day (23h spring / 25h fall DST)."""
    year, month, day = (int(x) for x in date_iso.split("-"))
    start_local = datetime(year, month, day, start_hour_local, 0, 0, tzinfo=CHICAGO_TZ)
    next_day = datetime(year, month, day, tzinfo=CHICAGO_TZ) + timedelta(days=1)
    end_local = datetime(next_day.year, next_day.month, next_day.day, start_hour_local, 0, 0, tzinfo=CHICAGO_TZ)
    return (end_local.astimezone(timezone.utc) - start_local.astimezone(timezone.utc)).total_seconds() / 3600.0


class RefineryWorldKernel:
    """Deterministic Refinery A v1 canonical world simulator (1-minute canonical steps + exact splits)."""

    def __init__(self, state: WorldState, step_seconds: int = 60, fixture_mode: bool = True):
        cut.validate_config(step_seconds, fixture_mode)
        state.validate()
        self.state = state
        self.step_seconds = step_seconds
        self.fixture_mode = fixture_mode
        self._scheduled: list[WorldEvent] = []

    def draw_uniform(self, stream_key: str) -> float:
        """Consume exactly one PCG64 output. Other streams keep their own position."""
        key = cut.identity(stream_key)
        index = self.state.stream_positions.get(key, 0)
        if index >= 2**128 - 1:
            raise ValueError("Random stream exhausted")
        rng = paired_rng(self.state.root_seed, key)
        rng.bit_generator.advance(index)
        value = rng.random()
        self.state.stream_positions[key] = index + 1
        return value

    def schedule_event(self, event: WorldEvent) -> dict[str, Any] | None:
        """Return the committed outcome on redelivery. Pending duplicates stay queued once."""
        event = copy.deepcopy(event)
        event.validate(self.state.tanks)
        key = event.event_id
        branch = self.state.branch_id
        if key in self.state.applied_events or key in self.state.rejected_events:
            receipt = next(r for r in self.state.history if r["event_id"] == key)
            if cut.digest(receipt["request"]) != cut.digest(event.request(branch)):
                raise ValueError("Conflicting reuse of a committed event ID")
            return copy.deepcopy(receipt)
        for pending in self._scheduled:
            if pending.event_id == key:
                if cut.digest(pending.request(branch)) != cut.digest(event.request(branch)):
                    raise ValueError("Conflicting reuse of a pending event ID")
                return None
        if event.effective_at_utc < self.state.current_time_utc:
            raise ValueError("Late driving input requires a versioned restatement")
        if self.state.history:
            last = cut.event_from_wire(self.state.history[-1]["request"])
            if self.state.order_key(event) <= self.state.order_key(last):
                raise ValueError("Event would reorder committed history. Use a versioned restatement")
        insort_right(self._scheduled, event, key=self.state.order_key)
        return None

    def _cut(self) -> dict[str, Any]:
        metadata = cut.checkpoint_metadata(self.state, self._scheduled, self.step_seconds, self.fixture_mode)
        return {"state": self.state, "scheduled": self._scheduled, **metadata}

    def checkpoint(self) -> dict[str, Any]:
        """Freeze state, queue, ordering and execution policy at this committed frontier."""
        return copy.deepcopy(self._cut())

    def checkpoint_bytes(self) -> bytes:
        return cut.encode(self._cut())

    @classmethod
    def from_checkpoint_bytes(cls, data: bytes, branch_id: str | None = None) -> "RefineryWorldKernel":
        return cls._restore(cut.decode(data), branch_id)

    @classmethod
    def from_checkpoint(cls, ckpt: Mapping[str, Any], branch_id: str | None = None) -> "RefineryWorldKernel":
        return cls._restore(copy.deepcopy(dict(ckpt)), branch_id)

    @classmethod
    def _restore(cls, record: dict[str, Any], branch_id: str | None) -> "RefineryWorldKernel":
        """Verify the saved identity before allowing a fork. Older unbound cuts cannot resume."""
        try:
            state, pending = record.pop("state"), record.pop("scheduled")
            if type(state) is not WorldState or type(pending) is not list:
                raise ValueError("Invalid state or queue")
            expected = cut.checkpoint_metadata(state, pending, record["step_seconds"], record["fixture_mode"])
            if cut.canonical(record) != cut.canonical(expected):
                raise ValueError("Checkpoint integrity violation (W2-07)")
        except (TypeError, KeyError, AttributeError, OverflowError) as exc:
            raise ValueError("Malformed checkpoint") from exc
        if branch_id is not None:
            if branch_id == state.branch_id or any(link["branch"] == branch_id for link in state.lineage):
                raise ValueError("A fork needs a distinct branch")
            state.lineage.append({
                "branch": state.branch_id, "checkpoint": record["checkpoint_digest"],
                "history_length": len(state.history), "history_digest": cut.digest(state.history),
            })
            state.branch_id = cut.identity(branch_id)
        kernel = cls(state, record["step_seconds"], record["fixture_mode"])
        kernel._scheduled = pending
        return kernel

    def restate(
        self, earlier: Mapping[str, Any], *, superseded_release: str, new_release: str,
        original_id: str, correction: WorldEvent, reason: str,
    ) -> "RefineryWorldKernel":
        """Replay one corrected physical input through this horizon on a separate branch.

        The earlier cut must contain the original queued input and reproduce this
        run exactly. Unavailable intervening inputs require a different replay cut.
        """
        cut.identity(superseded_release)
        cut.identity(new_release)
        cut.identity(original_id)
        cut.identity(reason)
        source = self.from_checkpoint(earlier)
        event = next((e for e in source._scheduled if e.event_id == original_id), None)
        start = correction.effective_at_utc
        end = self.state.current_time_utc
        cut.utc(start)
        if (not event or event.effective_at_utc != start or event.event_type != correction.event_type
                or correction.event_id == original_id or new_release == superseded_release
                or not source.state.current_time_utc < start < end):
            raise ValueError("Restatement requires a new ID and a cut before the corrected input")
        source.advance_to(end)
        superseded = self._cut()
        if source.checkpoint_bytes() != cut.encode(superseded):
            raise ValueError("Earlier cut cannot reproduce the superseded release")
        branch = self.from_checkpoint(earlier, branch_id=new_release)
        if (correction.event_id in self.state.applied_events or correction.event_id in self.state.rejected_events
                or any(e.event_id == correction.event_id for e in self._scheduled)):
            raise ValueError("Correction requires a fresh event ID")
        branch._scheduled.remove(event)
        branch.state.lineage[-1]["restatement"] = {
            "superseded_release": superseded_release, "release": new_release,
            "original_id": original_id, "correction_id": correction.event_id,
            "effective_from": start.isoformat(), "through": end.isoformat(), "reason": reason,
            "superseded_checkpoint": superseded["checkpoint_digest"],
        }
        branch.schedule_event(correction)
        branch.advance_to(end)
        branch.state.validate()
        return branch

    def _apply_event(self, ev: WorldEvent) -> dict[str, Any]:
        request = ev.request(self.state.branch_id)
        receipt = {
            "event_id": ev.event_id, "event_type": ev.event_type,
            "effective_at_utc": ev.effective_at_utc.isoformat(), "request": request,
        }
        if ev.event_type == "HCU_COMPRESSOR_DERATE":
            circ = float(ev.payload["compressor_circ_fraction"])
            if not (0.0 < circ <= 1.0):
                raise eq.OutOfEnvelopeError("compressor_circ_fraction must be in (0, 1]")
            self.state.hcu_compressor_circ_fraction = circ
            self.state.hcu_condition = "DERATED" if circ < 1.0 else "NORMAL"
            self.state.hcu_running = True
        elif ev.event_type == "HCU_FEED_SETPOINT":
            req_bbl = float(ev.payload["requested_feed_bbl_per_day"])
            h2 = eq.h2_header_balance(
                self.state.smr_h2_t_per_day,
                self.state.reformer_h2_t_per_day,
                self.state.nht_h2_draw_t_per_day,
                self.state.fcc_hds_h2_draw_t_per_day,
                self.state.h2_header_loss_t_per_day,
                self.state.dht_committed_h2_t_per_day,
            )
            chk = eq.hcu_evaluate(
                requested_feed_bbl_per_day=req_bbl,
                mech_cap_bbl_per_day=self.state.hcu_mech_cap_bbl_per_day,
                compressor_circ_fraction=self.state.hcu_compressor_circ_fraction,
                h2_allocable_t_per_day=h2["hcu_headroom_t_per_day"],
                fixture_mode=self.fixture_mode,
            )
            if not chk["feasible"]:
                rej = {
                    "status": "INFEASIBLE",
                    **receipt,
                    "requested_bbl_per_day": req_bbl,
                    "max_permitted_bbl_per_day": chk["max_feed_bbl_per_day"],
                    "binding_constraint": chk["binding_constraint"],
                }
                self.state.rejected_events[ev.event_id] = copy.deepcopy(rej)
                self.state.history.append(rej)
                return copy.deepcopy(rej)
            self.state.hcu_planned_feed_bbl_per_day = req_bbl
        elif ev.event_type == "SMR_TURNDOWN":
            smr_h2 = float(ev.payload["smr_h2_t_per_day"])
            if not (54.0 <= smr_h2 <= 120.0):
                raise eq.OutOfEnvelopeError(f"SMR H2 {smr_h2} outside [54.0, 120.0] t/day")
            self.state.smr_target_h2_t_per_day = smr_h2
            # Respect 2%/min SMR ramp during stepping unless explicit steady-state boundary fixture requests instant jump
            if bool(ev.payload.get("instant_boundary_fixture", False)):
                self.state.smr_h2_t_per_day = smr_h2
        elif ev.event_type == "TANK_FLOW_SCHEDULE":
            tid = str(ev.payload["tank_id"])
            if tid not in self.state.tanks:
                raise ValueError(f"Unknown tank_id in TANK_FLOW_SCHEDULE: {tid!r}")
            tk = self.state.tanks[tid]
            tk.inflow_kg_s = float(ev.payload.get("inflow_kg_s", tk.inflow_kg_s))
            tk.outflow_kg_s = float(ev.payload.get("outflow_kg_s", tk.outflow_kg_s))
            tk.loss_kg_s = float(ev.payload.get("loss_kg_s", tk.loss_kg_s))
        else:
            raise ValueError(f"Unknown event_type: {ev.event_type!r}")

        self.state.applied_events[ev.event_id] = cut.digest(request)
        self.state.state_revision += 1
        receipt.update(status="APPLIED", state_revision=self.state.state_revision)
        self.state.history.append(receipt)
        return copy.deepcopy(receipt)

    def _step_interval(self, dt_s: float) -> dict[str, Any]:
        # Enforce SMR 2%/min ramp toward smr_target_h2_t_per_day inside every step (EQ-07)
        target_smr = (
            float(self.state.smr_target_h2_t_per_day)
            if self.state.smr_target_h2_t_per_day is not None
            else self.state.smr_h2_t_per_day
        )
        h2 = eq.h2_header_balance(
            target_smr,
            self.state.reformer_h2_t_per_day,
            self.state.nht_h2_draw_t_per_day,
            self.state.fcc_hds_h2_draw_t_per_day,
            self.state.h2_header_loss_t_per_day,
            self.state.dht_committed_h2_t_per_day,
            prev_smr_h2_t_per_day=self.state.smr_h2_t_per_day,
            dt_minutes=dt_s / 60.0,
        )
        hcu_res = eq.hcu_evaluate(
            requested_feed_bbl_per_day=self.state.hcu_planned_feed_bbl_per_day,
            mech_cap_bbl_per_day=self.state.hcu_mech_cap_bbl_per_day,
            compressor_circ_fraction=self.state.hcu_compressor_circ_fraction,
            h2_allocable_t_per_day=h2["hcu_headroom_t_per_day"],
            fixture_mode=self.fixture_mode,
        )
        day_frac = dt_s / 86400.0
        total_bbl = self.state.hcu_cumulative_processed_bbl + hcu_res["actual_feed_bbl_per_day"] * day_frac
        total_t = self.state.hcu_cumulative_processed_t + hcu_res["actual_feed_t_per_day"] * day_frac
        eq.require_quantity(total_bbl)
        eq.require_quantity(total_t)
        masses = {}
        # Step every active tank in WorldState via EQ-02 exact intra-step t* bound crossing split
        for tid in sorted(self.state.tanks):
            tk = self.state.tanks[tid]
            if tk.inflow_kg_s != 0.0 or tk.outflow_kg_s != 0.0 or tk.loss_kg_s != 0.0:
                tres = eq.step_tank_with_exact_crossing(
                    opening_mass_kg=tk.mass_kg,
                    min_mass_kg=tk.min_mass_kg,
                    max_mass_kg=tk.max_mass_kg,
                    inflow_rate_kg_s=tk.inflow_kg_s,
                    outflow_rate_kg_s=tk.outflow_kg_s,
                    dt_s=dt_s,
                    loss_rate_kg_s=tk.loss_kg_s,
                )
                for value in (tres.accepted_inflow_kg, tres.accepted_outflow_kg, tres.loss_kg,
                              tres.diverted_or_blocked_kg, tres.closing_mass_kg):
                    eq.require_quantity(value)
                if not tk.min_mass_kg <= tres.closing_mass_kg <= tk.max_mass_kg:
                    raise eq.OutOfEnvelopeError("Step left the tank working bounds")
                masses[tid] = tres.closing_mass_kg

        # Commit only once every candidate can be checkpointed.
        self.state.smr_h2_t_per_day = float(h2["smr_effective_t_per_day"])
        self.state.hcu_cumulative_processed_bbl = total_bbl
        self.state.hcu_cumulative_processed_t = total_t
        for tid, mass in masses.items():
            self.state.tanks[tid].mass_kg = mass
        return hcu_res

    def advance_to(self, target_time_utc: datetime) -> list[dict[str, Any]]:
        """Advance simulation deterministically to target_time_utc, splitting exactly at event times."""
        cut.utc(target_time_utc)
        if target_time_utc < self.state.current_time_utc:
            raise ValueError("Cannot advance backwards in simulation time")
        event_outcomes: list[dict[str, Any]] = []
        while True:
            now = self.state.current_time_utc
            while self._scheduled and self._scheduled[0].effective_at_utc <= now:
                event_outcomes.append(self._apply_event(self._scheduled[0]))
                self._scheduled.pop(0)
            if now == target_time_utc:
                return event_outcomes

            next_step = target_time_utc
            if self._scheduled:
                next_step = min(next_step, self._scheduled[0].effective_at_utc)
            if self.step_seconds < (next_step - now).total_seconds():
                next_step = now + timedelta(seconds=self.step_seconds)
            self._step_interval((next_step - now).total_seconds())
            self.state.current_time_utc = next_step


def evaluate_refinery_plant_snapshot(
    design_basis: Mapping[str, Any],
    crude_feeds_bbl_per_day: Mapping[str, float] | None = None,
    hcu_compressor_circ_fraction: float = 1.0,
    smr_h2_t_per_day: float = 107.0,
    fcc_t_rxr_c: float = 525.0,
    fcc_cat_to_oil: float = 6.5,
    hcu_fixture_mode: bool = False,
) -> dict[str, Any]:
    """Evaluate a full coupled Refinery A v1 plant snapshot across EQ-01 through EQ-08.

    Steps CDU/VDU (EQ-04), Reformer (EQ-07), DHT (EQ-07), FCC (EQ-06), shared H2 header
    (EQ-07), HCU (EQ-05), hydraulic transfer checks (EQ-03), and ULSD/BOB blending (EQ-08).
    Reports BOTH HCU C5+ liquid gain and refinery-wide C5+/C3+ liquid volume balances so
    PO-12a reviewers have transparent unit-vs-plant evidence.
    """
    assays_by_id = {a["id"]: a for a in design_basis["crude_assays"]}
    if crude_feeds_bbl_per_day is None:
        # Nominal 180,000 bbl/day design blend (30% Light Sweet / 50% Medium Sour / 20% Heavy Sour)
        crude_feeds_bbl_per_day = {
            "ASSAY-LIGHT-SWEET": 54000.0,
            "ASSAY-MEDIUM-SOUR": 90000.0,
            "ASSAY-HEAVY-SOUR": 36000.0,
        }

    crude_feeds_t: dict[str, float] = {}
    total_crude_bbl = 0.0
    for aid, bbl in crude_feeds_bbl_per_day.items():
        sg = eq.api_to_sg_60_60(float(assays_by_id[aid]["target_api_gravity"]))
        crude_feeds_t[aid] = eq.volume_bbl_to_mass_kg(bbl, sg) / 1000.0
        total_crude_bbl += bbl

    cdu = eq.cdu_vdu_cut_split(crude_feeds_t, assays_by_id)
    cuts = cdu["cuts"]

    # Bounded interfaces (EQ-07): NHT, Reformer (RON 98), DHT (SR AGO + <=20% FCC LCO), FCC HDS
    heavy_naphtha_t = cuts["HEAVY_NAPHTHA"]["mass_t_per_day"]
    nht_h2_t = heavy_naphtha_t * 0.0015  # ~5.0 t/day
    reformer = eq.reformer_interface_step(heavy_naphtha_t, ron_target=98.0)

    # Split VGO between FCC (30 kbbl/d cap) and HCU (40 kbbl/d cap)
    vgo_bbl = cuts["VGO"]["volume_bbl_per_day"]
    vgo_sg = cuts["VGO"]["sg_60_60"]
    vgo_s_frac = cuts["VGO"]["sulfur_wt_pct"] / 100.0
    fcc_feed_bbl = min(23000.0, vgo_bbl * 0.40)
    fcc_feed_t = eq.volume_bbl_to_mass_kg(fcc_feed_bbl, vgo_sg) / 1000.0
    fcc = eq.fcc_evaluate(
        feed_t_per_day=fcc_feed_t,
        feed_sulfur_wt_frac=vgo_s_frac,
        w_ccr_feed=0.012,
        t_rxr_c=fcc_t_rxr_c,
        cat_to_oil=fcc_cat_to_oil,
        feed_sg_60_60=vgo_sg,
    )
    fcc_hds_h2_t = fcc["streams_t_per_day"]["fcc_naphtha"] * 0.0038

    # DHT processes SR AGO + <= 20 wt% FCC LCO
    ago_t = cuts["AGO"]["mass_t_per_day"]
    lco_to_dht_t = min(fcc["streams_t_per_day"]["lco"], 0.20 * ago_t / 0.80)
    dht = eq.dht_interface_step(ago_t, lco_to_dht_t)

    # Shared H2 header (EQ-07): first compute HCU headroom, then re-evaluate with actual HCU H2 draw
    # so h2["hcu_allocated_t_per_day"] and h2["no_double_allocation"] cover the HCU draw (PPC-REVIEW-005 §6).
    h2_common = {
        "smr_h2_t_per_day": smr_h2_t_per_day,
        "reformer_h2_t_per_day": reformer["h2_byproduct_t_per_day"],
        "nht_draw_t_per_day": nht_h2_t,
        "fcc_hds_draw_t_per_day": fcc_hds_h2_t,
        "header_loss_t_per_day": 5.0,
        "dht_committed_t_per_day": dht["h2_uptake_t_per_day"],
    }
    h2_probe = eq.h2_header_balance(**h2_common)

    hcu_req_bbl = max(0.0, vgo_bbl - fcc_feed_bbl)
    hcu = eq.hcu_evaluate(
        requested_feed_bbl_per_day=hcu_req_bbl,
        feed_sg_60_60=vgo_sg,
        feed_sulfur_wt_frac=vgo_s_frac,
        compressor_circ_fraction=hcu_compressor_circ_fraction,
        h2_allocable_t_per_day=h2_probe["hcu_headroom_t_per_day"],
        fixture_mode=hcu_fixture_mode,
    )
    h2 = eq.h2_header_balance(**h2_common, hcu_requested_t_per_day=float(hcu["h2_net_t_per_day"]))

    # Hydraulic checks on every EQ-03 transfer line in design basis (applying ANSI/HI 9.6.7 viscous derate C_H)
    primary_pumps = {
        p["line_id"]: p for p in design_basis.get("pumps", []) if p.get("role") == "primary"
    }
    hydraulics_ok = True
    for line in design_basis.get("transfer_lines", []):
        pump = primary_pumps[line["id"]]
        c_h = 0.88 if pump.get("viscous_service") else 1.0
        hres = eq.check_transfer_hydraulics(
            flow_bbl_per_day=float(line["nominal_flow_bbl_per_day"]),
            diameter_m=float(line["diameter_m"]),
            length_m=float(line["length_m"]),
            roughness_m=float(line["roughness_m"]),
            k_fittings=float(line["k_fittings"]),
            delta_z_m=float(line["delta_z_m"]),
            delta_p_pa=float(line["delta_p_pa"]),
            sg_60_60=float(line["fluid_sg"]),
            viscosity_pa_s=float(line["fluid_viscosity_pa_s"]),
            pump_h0_m=float(pump["h0_m"]),
            pump_cp_s2_m5=float(pump["cp_s2_per_m5"]),
            viscous_derate_c_h=c_h,
        )
        hydraulics_ok = hydraulics_ok and bool(hres["feasible"])

    # Representative ULSD and Regular BOB release gates (EQ-08)
    ulsd_gate = eq.evaluate_ulsd_release(
        sulfur_ppmw=10.0,
        flash_c=60.0,
        cetane_number=46.0,
        cetane_index=46.0,
        aromatics_vol_pct=26.0,
        cloud_c=-10.0,
        seasonal_cloud_max_c=-5.0,
    )
    rt70 = eq.ethyl_rt70_octane(
        vol_fracs=[0.40, 0.40, 0.15, 0.05],
        rons=[98.0, 90.0, 68.0, 94.0],
        mons=[87.0, 79.0, 66.0, 90.0],
        olefins_vol_pct=[1.0, 28.0, 1.0, 0.0],
        aromatics_vol_pct=[62.0, 25.0, 3.0, 0.0],
    )
    # Summer RFG Regular BOB trim (1% n-butane @ 52 psi in 5.6 psi base -> ~6.25 psi <= 6.4 psi max)
    bob_rvp = eq.chevron_rvp_psi([0.99, 0.01], [5.6, 52.0])
    bob_gate = eq.evaluate_bob_and_e10_release(
        grade="REGULAR",
        bob_aki=rt70["aki"],
        bob_rvp_psi=bob_rvp,
        bob_rvp_max_psi=6.4,
        sulfur_ppmw=8.5,
        premium_pool_vol_frac=0.096,
        annual_avg_sulfur_ppmw=8.5,
    )

    # Plant-wide liquid volume accounting (includes any unprocessed VGO routed to TK-201 during HCU derate)
    unprocessed_vgo_to_tk201_bbl = max(0.0, hcu_req_bbl - float(hcu["actual_feed_bbl_per_day"]))
    ref_bbl = eq.mass_kg_to_volume_bbl(reformer["reformate_t_per_day"] * 1000.0, 0.785)
    fcc_naph_bbl = eq.mass_kg_to_volume_bbl(fcc["streams_t_per_day"]["fcc_naphtha"] * 1000.0, 0.745)
    fcc_slurry_bbl = eq.mass_kg_to_volume_bbl(fcc["streams_t_per_day"]["slurry"] * 1000.0, 1.020)
    fcc_lco_rem_bbl = eq.mass_kg_to_volume_bbl(
        max(0.0, fcc["streams_t_per_day"]["lco"] - lco_to_dht_t) * 1000.0, 0.925
    )
    dht_ulsd_bbl = eq.mass_kg_to_volume_bbl((ago_t + lco_to_dht_t) * 1000.0, 0.840)
    plant_c5_plus_bbl = (
        cuts["LSR"]["volume_bbl_per_day"]
        + ref_bbl
        + cuts["KEROSENE"]["volume_bbl_per_day"]
        + dht_ulsd_bbl
        + fcc_naph_bbl
        + fcc_lco_rem_bbl
        + fcc_slurry_bbl
        + hcu["c5_plus_bbl_per_day"]
        + unprocessed_vgo_to_tk201_bbl
        + cuts["VACUUM_RESIDUE"]["volume_bbl_per_day"]
    )
    plant_lpg_bbl = (
        cuts["LPG"]["volume_bbl_per_day"]
        + eq.mass_kg_to_volume_bbl((reformer["lpg_t_per_day"] + fcc["streams_t_per_day"]["lpg"]) * 1000.0, 0.540)
        + float(hcu["outputs"]["lpg"]["volume_bbl_per_day"])
    )
    plant_c5_gain_pct = 100.0 * (plant_c5_plus_bbl / total_crude_bbl - 1.0)
    plant_c3_gain_pct = 100.0 * ((plant_c5_plus_bbl + plant_lpg_bbl) / total_crude_bbl - 1.0)
    h2_scf_per_kg = eq.V_M_STD_SCF_LBMOL / eq.M_H2_LB_LBMOL / eq.LB_TO_KG
    hcu_h2_scf_per_bbl = (
        (float(hcu["h2_net_t_per_day"]) * 1000.0 * h2_scf_per_kg) / float(hcu["actual_feed_bbl_per_day"])
        if float(hcu["actual_feed_bbl_per_day"]) > 0.0
        else 0.0
    )

    # Plant-wide mass and sulfur closure across the coupled Refinery A boundary (PPC-REVIEW-005 §6, PO-02).
    # Internal transfers (heavy naphtha, reformer H2, AGO, VGO, LCO-to-DHT, HCU chemical H2) cancel identically.
    unprocessed_vgo_to_tk201_t = max(
        0.0, cuts["VGO"]["mass_t_per_day"] - fcc_feed_t - float(hcu["actual_feed_t_per_day"])
    )
    hcu_purge_h2_t = float(hcu["h2_net_t_per_day"]) - float(hcu["h2_chem_t_per_day"])
    h2_header_loss_effective_t = min(5.0, max(0.0, float(h2["net_plant_h2_supply_t_per_day"])))
    h2_header_surplus_to_fuel_gas_t = max(
        0.0, float(h2["hcu_headroom_t_per_day"]) - float(h2["hcu_allocated_t_per_day"])
    )
    plant_mass_in_t = float(cdu["feed_t_per_day"]) + float(h2["smr_effective_t_per_day"])
    plant_mass_out_t = (
        cuts["LPG"]["mass_t_per_day"]
        + cuts["LSR"]["mass_t_per_day"]
        + cuts["KEROSENE"]["mass_t_per_day"]
        + cuts["VACUUM_RESIDUE"]["mass_t_per_day"]
        + float(cdu["loss_t_per_day"])
        + float(reformer["reformate_t_per_day"])
        + float(reformer["lpg_t_per_day"])
        + float(reformer["dry_gas_t_per_day"])
        + ago_t
        + lco_to_dht_t
        + float(h2["dht_allocated_t_per_day"])
        + nht_h2_t
        + fcc_hds_h2_t
        + float(fcc["streams_t_per_day"]["fcc_naphtha"])
        + max(0.0, float(fcc["streams_t_per_day"]["lco"]) - lco_to_dht_t)
        + float(fcc["streams_t_per_day"]["slurry"])
        + float(fcc["streams_t_per_day"]["dry_gas"])
        + float(fcc["streams_t_per_day"]["lpg"])
        + float(fcc["streams_t_per_day"]["coke_burned"])
        + float(hcu["total_output_mass_t_per_day"])
        + hcu_purge_h2_t
        + unprocessed_vgo_to_tk201_t
        + h2_header_loss_effective_t
        + h2_header_surplus_to_fuel_gas_t
    )
    plant_mass_residual_t = plant_mass_out_t - plant_mass_in_t

    plant_sulfur_in_t = float(cdu["feed_sulfur_t_per_day"])
    non_vgo_cdu_sulfur_t = (
        sum(
            cuts[c]["mass_t_per_day"] * cuts[c]["sulfur_wt_pct"] / 100.0
            for c in ("LPG", "LSR", "HEAVY_NAPHTHA", "KEROSENE", "AGO", "VACUUM_RESIDUE")
        )
        + float(cdu["loss_sulfur_t_per_day"])
    )
    fcc_sulfur_out_t = sum(float(v) for v in fcc["sulfur_t_per_day"].values())
    hcu_sulfur_out_t = (
        float(hcu["sulfur_balance"]["s_carried_in_acid_gas_t_per_day"])
        + float(hcu["sulfur_balance"]["liquid_product_sulfur_t_per_day"])
    )
    plant_sulfur_out_t = non_vgo_cdu_sulfur_t + fcc_sulfur_out_t + hcu_sulfur_out_t + (unprocessed_vgo_to_tk201_t * vgo_s_frac)
    plant_sulfur_residual_t = plant_sulfur_out_t - plant_sulfur_in_t

    return {
        "provenance_class": "SYNTHETIC",
        "total_crude_bbl_per_day": total_crude_bbl,
        "cdu": cdu,
        "reformer": reformer,
        "dht": dht,
        "fcc": fcc,
        "h2_header": h2,
        "hcu": hcu,
        "unprocessed_vgo_to_tk201_bbl_per_day": unprocessed_vgo_to_tk201_bbl,
        "unprocessed_vgo_to_tk201_t_per_day": unprocessed_vgo_to_tk201_t,
        "hydraulics_all_feasible": hydraulics_ok,
        "ulsd_gate": ulsd_gate,
        "bob_gate": bob_gate,
        "plant_balance": {
            "mass_in_t_per_day": plant_mass_in_t,
            "mass_out_t_per_day": plant_mass_out_t,
            "mass_residual_t_per_day": plant_mass_residual_t,
            "mass_relative_residual": abs(plant_mass_residual_t) / max(1e-3, plant_mass_in_t),
            "sulfur_in_t_per_day": plant_sulfur_in_t,
            "sulfur_out_t_per_day": plant_sulfur_out_t,
            "sulfur_residual_t_per_day": plant_sulfur_residual_t,
            "sulfur_relative_residual": abs(plant_sulfur_residual_t) / max(1e-3, plant_sulfur_in_t),
            "cdu_measured_bulk_sulfur_t_per_day": cdu.get("measured_bulk_sulfur_t_per_day"),
            "cdu_measured_bulk_sulfur_residual_t_per_day": cdu.get("measured_bulk_sulfur_residual_t_per_day"),
            "cdu_independent_bulk_sulfur_reconciled": cdu.get("independent_bulk_sulfur_reconciled"),
        },
        "volume_gain_summary": {
            "hcu_c5_plus_gain_pct": hcu["liquid_vol_gain_c5_pct"],
            "hcu_h2_uptake_scf_per_bbl": hcu_h2_scf_per_bbl,
            "plant_c5_plus_gain_pct": plant_c5_gain_pct,
            "plant_c3_plus_gain_pct": plant_c3_gain_pct,
        },
    }


def _fcc_yields_gate_check(fcc: Mapping[str, Any], high_severity_accepted: bool) -> dict[str, bool]:
    """Evaluate FCC yields against ADR-0056 G3-c bounds (with ADR-0062 Decision 2 Option 1 for 532 C / 7.0 CTO)."""
    conv = float(fcc["conversion_wt_pct"])
    y = fcc["yields_wt_pct"]
    naphtha = float(y["naphtha"])
    gas_total = float(y["gas_total"])
    coke = float(y["coke"])
    lco = float(y["lco"])
    slurry = float(y["slurry"])

    non_gas_ok = (
        70.0 <= conv <= 78.0
        and 44.0 <= naphtha <= 52.0
        and 4.5 <= coke <= 6.5
        and 14.0 <= lco <= 20.0
        and 5.0 <= slurry <= 9.0
    )
    nominal_gas_ok = 16.0 <= gas_total <= 22.0
    nominal_ok = non_gas_ok and nominal_gas_ok
    if high_severity_accepted:
        # ADR-0062 Decision 2 Option 1: 22.09 wt% gas yield accepted at 532 C / 7.0 CTO above nominal severity;
        # keep a tight +/-0.15 wt% regression envelope around the accepted point so future kinetic drift fails.
        gate_ok = non_gas_ok and (21.94 <= gas_total <= 22.24)
    else:
        gate_ok = nominal_ok
    return {
        "fcc_yields_in_adr0056_nominal_band": nominal_ok,
        "po12a_fcc_yields_gate_pass": gate_ok,
    }


def run_eng_v07_mode_benchmark(design_basis: Mapping[str, Any]) -> dict[str, Any]:
    """Run ENG-V07 training-vs-holdout benchmark enforcing PPC-REVIEW-005 §6 and ADR-0062 PO-12a gates."""
    training_modes = {
        "train_nominal_design_blend": evaluate_refinery_plant_snapshot(
            design_basis,
            crude_feeds_bbl_per_day={"ASSAY-LIGHT-SWEET": 54000.0, "ASSAY-MEDIUM-SOUR": 90000.0, "ASSAY-HEAVY-SOUR": 36000.0},
            hcu_compressor_circ_fraction=1.0,
            smr_h2_t_per_day=107.0,
        ),
        "train_uc1_compressor_derate_75pct": evaluate_refinery_plant_snapshot(
            design_basis,
            crude_feeds_bbl_per_day={"ASSAY-LIGHT-SWEET": 54000.0, "ASSAY-MEDIUM-SOUR": 90000.0, "ASSAY-HEAVY-SOUR": 36000.0},
            hcu_compressor_circ_fraction=0.75,
            smr_h2_t_per_day=107.0,
        ),
    }
    holdout_modes = {
        "holdout_uc4_heavy_sour_swing": evaluate_refinery_plant_snapshot(
            design_basis,
            crude_feeds_bbl_per_day={"ASSAY-LIGHT-SWEET": 36000.0, "ASSAY-MEDIUM-SOUR": 72000.0, "ASSAY-HEAVY-SOUR": 72000.0},
            hcu_compressor_circ_fraction=1.0,
            smr_h2_t_per_day=115.0,
        ),
        "holdout_light_sweet_high_severity_fcc": evaluate_refinery_plant_snapshot(
            design_basis,
            crude_feeds_bbl_per_day={"ASSAY-LIGHT-SWEET": 90000.0, "ASSAY-MEDIUM-SOUR": 72000.0, "ASSAY-HEAVY-SOUR": 18000.0},
            hcu_compressor_circ_fraction=1.0,
            smr_h2_t_per_day=107.0,
            fcc_t_rxr_c=532.0,
            fcc_cat_to_oil=7.0,
        ),
        "holdout_uc2_smr_h2_constrained": evaluate_refinery_plant_snapshot(
            design_basis,
            crude_feeds_bbl_per_day={"ASSAY-LIGHT-SWEET": 54000.0, "ASSAY-MEDIUM-SOUR": 90000.0, "ASSAY-HEAVY-SOUR": 36000.0},
            hcu_compressor_circ_fraction=0.75,
            smr_h2_t_per_day=60.0,
        ),
    }

    residual_tol = 1e-9
    high_severity_modes = {"holdout_light_sweet_high_severity_fcc"}

    def _summarize(mode_dict: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for name, snap in mode_dict.items():
            vg = snap["volume_gain_summary"]
            pb = snap["plant_balance"]
            fcc = snap["fcc"]
            hcu = snap["hcu"]
            h2 = snap["h2_header"]
            fcc_gate = _fcc_yields_gate_check(fcc, high_severity_accepted=(name in high_severity_modes))

            cdu_m_res = abs(float(snap["cdu"]["mass_residual_t_per_day"]))
            cdu_s_res = abs(float(snap["cdu"]["sulfur_residual_t_per_day"]))
            fcc_m_res = abs(float(fcc["mass_residual_t_per_day"]))
            fcc_s_res = abs(float(fcc["sulfur_residual_t_per_day"]))
            hcu_m_res = abs(float(hcu["mass_residual_t_per_day"]))
            hcu_s_res = abs(float(hcu["sulfur_balance"]["sulfur_residual_t_per_day"]))
            plant_m_res = abs(float(pb["mass_residual_t_per_day"]))
            plant_s_res = abs(float(pb["sulfur_residual_t_per_day"]))

            rel_checks = (
                cdu_m_res / max(1e-3, float(snap["cdu"]["feed_t_per_day"])),
                cdu_s_res / max(1e-3, float(snap["cdu"]["feed_sulfur_t_per_day"])),
                fcc_m_res / max(1e-3, sum(float(x) for x in fcc["streams_t_per_day"].values())),
                fcc_s_res / max(1e-3, sum(float(x) for x in fcc["sulfur_t_per_day"].values())),
                hcu_m_res / max(1e-3, float(hcu["total_input_mass_t_per_day"])),
                hcu_s_res / max(1e-3, float(hcu["sulfur_balance"]["feed_sulfur_t_per_day"])),
                float(pb["mass_relative_residual"]),
                float(pb["sulfur_relative_residual"]),
            )
            mode_max_rel = max(rel_checks)
            hcu_alloc = float(h2["hcu_allocated_t_per_day"])
            hcu_net_h2 = float(hcu["h2_net_t_per_day"])
            h2_hcu_draw_covered = (
                (hcu_alloc > 0.0 if float(hcu["actual_feed_bbl_per_day"]) > 0.0 else hcu_alloc == 0.0)
                and abs(hcu_alloc - hcu_net_h2) <= 1e-9
            )

            out[name] = {
                "cdu_mass_residual_t": cdu_m_res,
                "cdu_sulfur_residual_t": cdu_s_res,
                "fcc_mass_residual_t": fcc_m_res,
                "fcc_sulfur_residual_t": fcc_s_res,
                "fcc_feasible": bool(fcc["feasible"]),
                "fcc_heat_feasible": bool(fcc["heat_balance_feasible"]),
                "fcc_conversion_wt_pct": float(fcc["conversion_wt_pct"]),
                "fcc_naphtha_wt_pct": float(fcc["yields_wt_pct"]["naphtha"]),
                "fcc_gas_total_wt_pct": float(fcc["yields_wt_pct"]["gas_total"]),
                "fcc_coke_wt_pct": float(fcc["yields_wt_pct"]["coke"]),
                "fcc_lco_wt_pct": float(fcc["yields_wt_pct"]["lco"]),
                "fcc_slurry_wt_pct": float(fcc["yields_wt_pct"]["slurry"]),
                "fcc_yields_in_adr0056_nominal_band": fcc_gate["fcc_yields_in_adr0056_nominal_band"],
                "po12a_fcc_yields_gate_pass": fcc_gate["po12a_fcc_yields_gate_pass"],
                "hcu_mass_residual_t": hcu_m_res,
                "hcu_sulfur_residual_t": hcu_s_res,
                "hcu_acid_gas_covers_h2s": bool(hcu["sulfur_balance"]["acid_gas_covers_stoichiometric_h2s"]),
                "plant_mass_residual_t": plant_m_res,
                "plant_sulfur_residual_t": plant_s_res,
                "max_relative_residual": mode_max_rel,
                "residuals_within_1e9_tol": mode_max_rel <= residual_tol,
                "h2_hcu_allocated_t_per_day": hcu_alloc,
                "h2_hcu_draw_covered": h2_hcu_draw_covered,
                "h2_no_double_alloc": bool(h2["no_double_allocation"]),
                "hydraulics_all_feasible": bool(snap["hydraulics_all_feasible"]),
                "hcu_requested_feed_bbl_per_day": float(hcu["requested_feed_bbl_per_day"]),
                "hcu_actual_feed_bbl_per_day": float(hcu["actual_feed_bbl_per_day"]),
                "hcu_cap_active": bool(hcu["cap_active"]),
                "hcu_active_limiting_constraint": hcu["active_limiting_constraint"],
                "hcu_binding_constraint": hcu["binding_constraint"],
                "hcu_c5_plus_gain_pct": float(vg["hcu_c5_plus_gain_pct"]),
                "hcu_h2_uptake_scf_per_bbl": float(vg["hcu_h2_uptake_scf_per_bbl"]),
                "plant_c5_plus_gain_pct": float(vg["plant_c5_plus_gain_pct"]),
                "plant_c3_plus_gain_pct": float(vg["plant_c3_plus_gain_pct"]),
                "po12a_hcu_gain_in_4_to_10": 4.0 <= float(vg["hcu_c5_plus_gain_pct"]) <= 10.0,
                "po12a_hcu_h2_in_1000_to_2500": 1000.0 <= float(vg["hcu_h2_uptake_scf_per_bbl"]) <= 2500.0,
                "po12a_plant_c3_gain_in_2_5_to_4_5": 2.5 <= float(vg["plant_c3_plus_gain_pct"]) <= 4.5,
                "po12a_plant_c5_gain_in_4_to_10": 4.0 <= float(vg["plant_c5_plus_gain_pct"]) <= 10.0,
            }
        return out

    train_res = _summarize(training_modes)
    holdout_res = _summarize(holdout_modes)
    all_modes = (*train_res.values(), *holdout_res.values())
    max_abs_residual = max(
        max(
            v["cdu_mass_residual_t"],
            v["cdu_sulfur_residual_t"],
            v["fcc_mass_residual_t"],
            v["fcc_sulfur_residual_t"],
            v["hcu_mass_residual_t"],
            v["hcu_sulfur_residual_t"],
            v["plant_mass_residual_t"],
            v["plant_sulfur_residual_t"],
        )
        for v in all_modes
    )
    max_rel_residual = max(v["max_relative_residual"] for v in all_modes)
    residuals_within_1e9_pass = all(v["residuals_within_1e9_tol"] for v in all_modes)
    unit_and_conservation_pass = all(
        v["fcc_feasible"]
        and v["fcc_heat_feasible"]
        and v["hcu_acid_gas_covers_h2s"]
        and v["h2_no_double_alloc"]
        and v["h2_hcu_draw_covered"]
        and v["hydraulics_all_feasible"]
        and v["residuals_within_1e9_tol"]
        and v["po12a_hcu_gain_in_4_to_10"]
        and v["po12a_hcu_h2_in_1000_to_2500"]
        for v in all_modes
    )
    po12a_fcc_yields_pass = all(v["po12a_fcc_yields_gate_pass"] for v in all_modes)
    po12a_plant_c3_band_pass = all(v["po12a_plant_c3_gain_in_2_5_to_4_5"] for v in all_modes)
    po12a_plant_c5_band_pass = all(v["po12a_plant_c5_gain_in_4_to_10"] for v in all_modes)
    return {
        "provenance_class": "SYNTHETIC",
        "training_modes": train_res,
        "holdout_modes": holdout_res,
        "max_absolute_residual_t_per_day": max_abs_residual,
        "max_relative_residual": max_rel_residual,
        "residuals_within_1e9_tol_pass": residuals_within_1e9_pass,
        "unit_and_conservation_gates_pass": unit_and_conservation_pass,
        "po12a_fcc_yields_gate_pass": po12a_fcc_yields_pass,
        "po12a_plant_c3_gain_band_pass": po12a_plant_c3_band_pass,
        "po12a_plant_c5_gain_band_pass": po12a_plant_c5_band_pass,
        # Enforces ADR-0062 restated PO-12a plant C3+ (+2.5%..+4.5%), registered HCU C5+ (+4%..+10%),
        # FCC yield gate, <=1e-9 relative conservation residuals, and H2 header HCU-draw coverage across all modes.
        "all_holdout_gates_pass": unit_and_conservation_pass and po12a_fcc_yields_pass and po12a_plant_c3_band_pass,
    }
