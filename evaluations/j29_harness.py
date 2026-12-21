#!/usr/bin/env python3
"""J29 (#148): Non-stdlib verification harness and evidence packaging.

Separates V05 paired transfers, R01-R05 controls, R11/T30 SQLite + Delta crash
recovery, T58-T60 checks, and evidence packaging from the pure-stdlib replay
module ``evaluations/j29_customer_delivery.py``.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import closing
import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any

from evaluations.j29_customer_delivery import (
    AGREED_CENTS_BBL,
    ALLOWED_T60_KINDS,
    APPROVAL_STATUS,
    BRANCH_ID,
    CLASSIFICATION,
    CUSTOMER_ID,
    J29Source,
    LOAD_MASS_KG_EXACT,
    LOT_ID,
    MAX_TANK_BBL,
    OPENING_BBL,
    ORDER_BBL,
    ORDER_ID,
    OWNER_PENDING,
    SHORT_BRANCH_ID,
    SHORTFALL_PENALTY_CENTS_BBL,
    SPECIFIC_GRAVITY_PPM,
    WAITING_LOAD_1_CENTS,
    WAITING_LOAD_2_CENTS,
    _COMMIT_RE,
    _build_j29_short_delivery_source,
    _check_ulsd_assay_specs,
    _mass_rate_kg_per_bbl,
    _parse_chicago_iso,
    _require_exact_non_empty_str,
    _require_strict_int,
    _sha256_bytes,
    _stamp,
    build_j29_delivery_source,
    check_cumulative_release_draw,
    check_decision_view_immutability,
    compare_before_after_replacement,
    encode_canonical_ascii,
    format_canonical_utc,
    parse_j29_source,
    replay_j29_delivery,
    replay_j29_partial_service,
    require_j29_source,
    validate_r01_r05_bundle,
)

_RECOVERY_CRASH_EXIT_CODES = {
    "inject_crash_after_pin_before_sink": 81,
    "inject_crash_after_sink_before_mark": 82,
}


def _expected_j29_manifest() -> dict[str, Any]:
    source = build_j29_delivery_source()
    return {
        **source["scope"],
        "lot": source["rack"]["lot"],
        "scope_collision": False,
        "grant_backdated": False,
        "grant_revoked": False,
    }


def _verify_grant_chain_ok(source: Any) -> bool:
    """Derive grant validity directly from cumulative draw math, linkage, and delivery times."""
    try:
        if isinstance(source, J29Source):
            source = source.to_dict()
        if not isinstance(source, Mapping):
            return False
        grants = source["grants"]
        loads = source["loads"]
        assays = source["assays"]
        rack = source["rack"]
        contract = source["contract"]
        if (
            not isinstance(grants, (list, tuple))
            or not isinstance(loads, (list, tuple))
            or not isinstance(assays, (list, tuple))
            or not isinstance(rack, Mapping)
            or not isinstance(contract, Mapping)
        ):
            return False
        if not grants or not loads or len(grants) != len(loads):
            return False

        rack_id = _require_exact_non_empty_str("rack.id", rack.get("id"))
        rack_lot = _require_exact_non_empty_str("rack.lot", rack.get("lot"))
        contract_id = _require_exact_non_empty_str("contract.id", contract.get("id"))
        contract_bbl = _require_strict_int("contract.bbl", contract.get("bbl"), min_value=1)
        all_ids: set[str] = {contract_id}
        if rack_id in all_ids:
            return False
        all_ids.add(rack_id)
        if not (_parse_chicago_iso(contract["at"]) <= _parse_chicago_iso(contract["recorded"]) <= _parse_chicago_iso(contract["delivered"])):
            return False
        scope = source.get("scope")
        if not isinstance(scope, Mapping) or _require_exact_non_empty_str("scope.order", scope.get("order")) != contract_id:
            return False

        opening = _require_strict_int("rack.opening_bbl", rack["opening_bbl"], min_value=0)
        heel = _require_strict_int("rack.min_bbl", rack["min_bbl"], min_value=0)
        max_bbl = _require_strict_int("rack.max_bbl", rack["max_bbl"], min_value=opening)
        if not (heel <= opening <= max_bbl):
            return False
        cloud_limit_mc = _require_strict_int("rack.cloud_limit_mc", rack["cloud_limit_mc"])
        rack_del = _parse_chicago_iso(rack["delivered"])
        if not (_parse_chicago_iso(rack["at"]) <= _parse_chicago_iso(rack["recorded"]) <= rack_del):
            return False

        assays_by_id: dict[str, Mapping[str, Any]] = {}
        for assay in assays:
            if not isinstance(assay, Mapping):
                return False
            aid = _require_exact_non_empty_str("assay.id", assay.get("id"))
            if aid in all_ids:
                return False
            all_ids.add(aid)
            assays_by_id[aid] = assay

        used = 0
        prev_cap = 0
        prev_grant: Mapping[str, Any] | None = None
        seen_sample_ids: set[str] = set()
        contract_del = _parse_chicago_iso(contract["delivered"])
        for grant, load in zip(grants, loads, strict=True):
            if not isinstance(grant, Mapping) or not isinstance(load, Mapping):
                return False
            gid = _require_exact_non_empty_str("grant.id", grant.get("id"))
            if gid in all_ids or grant.get("replaces") == gid:
                return False
            all_ids.add(gid)
            lid = _require_exact_non_empty_str("load.id", load.get("id"))
            if lid in all_ids:
                return False
            all_ids.add(lid)
            if load.get("grant") != gid:
                return False
            if _require_exact_non_empty_str("grant.authority", grant.get("authority")) != "laboratory-release":
                return False
            if not (_require_exact_non_empty_str("grant.lot", grant.get("lot")) == _require_exact_non_empty_str("load.lot", load.get("lot")) == rack_lot):
                return False
            if not (_require_exact_non_empty_str("grant.order", grant.get("order")) == _require_exact_non_empty_str("load.order", load.get("order")) == contract_id):
                return False
            sample_id = _require_exact_non_empty_str("grant.sample", grant.get("sample"))
            if sample_id in seen_sample_ids or sample_id not in assays_by_id:
                return False
            seen_sample_ids.add(sample_id)
            assay = assays_by_id[sample_id]
            if _require_exact_non_empty_str("assay.lot", assay.get("lot")) != rack_lot:
                return False
            _check_ulsd_assay_specs(assay, cloud_limit_mc)
            assay_del = _parse_chicago_iso(assay["delivered"])
            if not (rack_del <= _parse_chicago_iso(assay["sampled"]) <= _parse_chicago_iso(assay["at"]) <= _parse_chicago_iso(assay["recorded"]) <= assay_del):
                return False
            g_at, g_rec, g_del = _parse_chicago_iso(grant["at"]), _parse_chicago_iso(grant["recorded"]), _parse_chicago_iso(grant["delivered"])
            g_from, g_until = _parse_chicago_iso(grant["valid_from"]), _parse_chicago_iso(grant["valid_until"])
            l_start, l_at, l_rec, l_del = _parse_chicago_iso(load["start"]), _parse_chicago_iso(load["at"]), _parse_chicago_iso(load["recorded"]), _parse_chicago_iso(load["delivered"])
            if not (rack_del <= l_start and l_at <= l_rec <= l_del):
                return False
            if assay_del > g_at or contract_del > g_at:
                return False
            if prev_grant is not None:
                if grant.get("replaces") != prev_grant["id"] or _parse_chicago_iso(prev_grant["delivered"]) > g_at or _parse_chicago_iso(prev_grant["valid_until"]) != g_from:
                    return False
            elif grant.get("replaces") is not None:
                return False
            if not (g_at <= g_rec <= g_del <= l_start) or not (g_at <= g_from <= l_start < l_at <= g_until):
                return False
            g_cap = _require_strict_int("grant.cumulative_bbl", grant["cumulative_bbl"], min_value=prev_cap, max_value=min(contract_bbl, opening - heel))
            l_bbl = _require_strict_int("load.bbl", load["bbl"], min_value=1)
            l_rem = _require_strict_int("load.remaining_bbl", load["remaining_bbl"], min_value=heel)
            allowed, after_stock, new_used, _left = check_cumulative_release_draw(opening, heel, opening - used, used, prev_cap, g_cap, l_bbl)
            if not allowed or after_stock != l_rem or new_used > contract_bbl:
                return False
            used, prev_cap, prev_grant = new_used, g_cap, grant
        return True
    except (ValueError, TypeError, KeyError, AttributeError):
        return False


def run_j29_r01_r05_controls() -> dict[str, Any]:
    """Return one passing sample and one failing negative control for each of R01-R05."""
    source_a = build_j29_delivery_source()
    source_b = build_j29_delivery_source()
    raw_a = encode_canonical_ascii(source_a)
    raw_b = encode_canonical_ascii(source_b)
    digest_a = _sha256_bytes(raw_a)
    replay_a = replay_j29_delivery(raw_a)
    replay_b = replay_j29_delivery(raw_b)

    base_manifest = _expected_j29_manifest()
    base_files = {"j29_delivery.json": digest_a}
    base_expected = dict(base_files)
    expected_mass = str(ORDER_BBL * _mass_rate_kg_per_bbl(SPECIFIC_GRAVITY_PPM))
    expected_net = ORDER_BBL * AGREED_CENTS_BBL
    expected_waiting = WAITING_LOAD_1_CENTS + WAITING_LOAD_2_CENTS

    base_grant_ok = _verify_grant_chain_ok(source_a)
    base_cells = {
        "mass_kg": replay_a["mass_kg_fraction"] == expected_mass,
        "net_cents": replay_a["net_cents"] == expected_net,
        "waiting_cents": replay_a["books"]["paid"]["waiting_cents"] == expected_waiting,
    }
    base_model_ok = (digest_a == _sha256_bytes(raw_b)) and (replay_a == replay_b)

    passing = validate_r01_r05_bundle(
        base_manifest, base_files, base_expected, grant_ok=base_grant_ok,
        cell_checks=base_cells, model_run_ok=base_model_ok,
        expected_scope=source_a["scope"], expected_lot=source_a["rack"]["lot"],
    )

    shrunk_grant_source = copy.deepcopy(source_a)
    shrunk_grant_source["grants"][1]["cumulative_bbl"] = ORDER_BBL - 1
    bad_grant_ok = _verify_grant_chain_ok(shrunk_grant_source)
    bad_cells = {**base_cells, "waiting_cents": replay_a["books"]["paid"]["waiting_cents"] == expected_waiting + 1}
    bad_model_ok = (digest_a == _sha256_bytes(b"altered-replay")) and (replay_a == replay_b)

    cases: dict[str, dict[str, Any]] = {
        "R01": {
            "description": "Extra unapproved file in drop must fail closed",
            "expected_passed": False, "expected_rule_failed": "R01",
            "result": validate_r01_r05_bundle(
                base_manifest, {**base_files, "unlisted_extra.json": "0" * 64}, base_expected,
                grant_ok=base_grant_ok, cell_checks=base_cells, model_run_ok=base_model_ok,
                expected_scope=source_a["scope"], expected_lot=source_a["rack"]["lot"],
            ),
        },
        "R02": {
            "description": "Wrong unit basis (kg), colliding period, or unrelated manifest must fail closed",
            "expected_passed": False, "expected_rule_failed": "R02",
            "result": validate_r01_r05_bundle(
                {**base_manifest, "basis": "kg", "period": "2026-09"}, base_files, base_expected,
                grant_ok=base_grant_ok, cell_checks=base_cells, model_run_ok=base_model_ok,
                expected_scope=source_a["scope"], expected_lot=source_a["rack"]["lot"],
            ),
        },
        "R03": {
            "description": "Shrunk cumulative grant cap must fail closed without relying on backdated flag",
            "expected_passed": False, "expected_rule_failed": "R03",
            "result": validate_r01_r05_bundle(
                {**base_manifest, "grant_backdated": False}, base_files, base_expected,
                grant_ok=bad_grant_ok, cell_checks=base_cells, model_run_ok=base_model_ok,
                expected_scope=source_a["scope"], expected_lot=source_a["rack"]["lot"],
            ),
        },
        "R04": {
            "description": "Mismatched cell citation/value must fail closed",
            "expected_passed": False, "expected_rule_failed": "R04",
            "result": validate_r01_r05_bundle(
                base_manifest, base_files, base_expected,
                grant_ok=base_grant_ok, cell_checks=bad_cells, model_run_ok=base_model_ok,
                expected_scope=source_a["scope"], expected_lot=source_a["rack"]["lot"],
            ),
        },
        "R05": {
            "description": "Failed model run reproducibility must fail closed",
            "expected_passed": False, "expected_rule_failed": "R05",
            "result": validate_r01_r05_bundle(
                base_manifest, base_files, base_expected,
                grant_ok=base_grant_ok, cell_checks=base_cells, model_run_ok=bad_model_ok,
                expected_scope=source_a["scope"], expected_lot=source_a["rack"]["lot"],
            ),
        },
    }
    unrelated_manifest = {**base_manifest, "world": "WORLD-X", "period": "2026-05", "branch": "BRANCH-X", "order": "ORDER-X"}
    unrelated_result = validate_r01_r05_bundle(
        unrelated_manifest, base_files, base_expected,
        grant_ok=base_grant_ok, cell_checks=base_cells, model_run_ok=base_model_ok,
        expected_scope=source_a["scope"], expected_lot=source_a["rack"]["lot"],
    )
    all_controls_ok = (
        passing["passed"]
        and (not unrelated_result["passed"])
        and (unrelated_result["checks"]["R02"] is False)
        and all((c["result"]["passed"] is c["expected_passed"]) and (c["result"]["checks"][c["expected_rule_failed"]] is False) for c in cases.values())
    )
    return {
        "all_controls_ok": all_controls_ok,
        "rehearsal_note": (
            "Synthetic June rehearsal checks bound to source scope. Full signed "
            "exchange agreement evidence (R01-R05) remains OWNER_PENDING."
        ),
        "passing_sample": passing,
        "unrelated_manifest_rejected": not unrelated_result["passed"],
        "unrelated_manifest_result": unrelated_result,
        "failing_controls": cases,
    }


def run_j29_v05_paired_transfer_check(
    source: J29Source | Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run V05 paired transfer checks derived directly from the validated J29 source."""
    from fractions import Fraction
    from evaluations.j26_june_ledger import (
        TransferLeg,
        apply_paired_transfer_batch,
        check_paired_transfer_tolerance,
    )

    parsed = (
        source
        if isinstance(source, J29Source)
        else parse_j29_source(build_j29_delivery_source() if source is None else source)
    )
    data = parsed.to_dict()
    rack_node = data["scope"]["terminal"]
    customer_id = data["scope"]["customer"]
    mass_rate = _mass_rate_kg_per_bbl(data["rack"]["specific_gravity_ppm"])
    opening_bbl = data["rack"]["opening_bbl"]
    opening_kg = round(float(opening_bbl * mass_rate), 6)
    tank_cap_kg = round(float(data["rack"]["max_bbl"] * mass_rate), 6)
    assays_by_id = {assay["id"]: assay for assay in data["assays"]}
    grants_by_id = {grant["id"]: grant for grant in data["grants"]}

    initial = {rack_node: opening_kg, "TERM-ALT": 0.0, customer_id: 0.0}
    dispatch_legs: list[TransferLeg] = []
    leg_timestamps: list[dict[str, str]] = []
    expected_customer_kg_exact = Fraction(0)
    for load, receipt in zip(data["loads"], data["receipts"], strict=True):
        grant = grants_by_id[load["grant"]]
        assay = assays_by_id[grant["sample"]]
        sulfur_wt_pct = assay["sulfur_micro_ppmw"] / 10_000_000_000.0
        loaded_kg = float(Fraction(load["loaded_mass_kg"]))
        accepted_exact = Fraction(receipt["accepted_mass_kg"])
        accepted_kg = float(accepted_exact)
        expected_customer_kg_exact += accepted_exact
        dispatch_legs.append(
            TransferLeg(
                f"LEG-DISP-{load['id']}",
                load["id"],
                rack_node,
                customer_id,
                loaded_kg,
                accepted_kg,
                0.0,
                0.0,
                sulfur_wt_pct,
                sulfur_wt_pct,
                destination_capacity_kg=tank_cap_kg,
            )
        )
        leg_timestamps.append(
            {
                "movement_id": load["id"],
                "receipt_id": receipt["id"],
                "grant_valid_from_utc": format_canonical_utc(_parse_chicago_iso(grant["valid_from"])),
                "start_utc": format_canonical_utc(_parse_chicago_iso(load["start"])),
                "load_finish_utc": format_canonical_utc(_parse_chicago_iso(load["at"])),
                "grant_valid_until_utc": format_canonical_utc(_parse_chicago_iso(grant["valid_until"])),
                "receipt_at_utc": format_canonical_utc(_parse_chicago_iso(receipt["at"])),
            }
        )

    passing = apply_paired_transfer_batch(initial, dispatch_legs)
    final_balances = passing["final_balances_kg"]
    rack_closing_bbl = data["loads"][-1]["remaining_bbl"]
    expected_rack_kg = round(float(rack_closing_bbl * mass_rate), 6)
    expected_customer_kg = round(float(expected_customer_kg_exact), 6)
    per_node_expected_kg = {
        rack_node: expected_rack_kg,
        "TERM-ALT": 0.0,
        customer_id: expected_customer_kg,
    }
    per_node_ok = (
        check_paired_transfer_tolerance(final_balances[rack_node] - expected_rack_kg, max(opening_kg, 1.0))
        and check_paired_transfer_tolerance(final_balances[customer_id] - expected_customer_kg, max(expected_customer_kg, 1.0))
        and final_balances["TERM-ALT"] == 0.0
    )
    residual_kg = opening_kg - final_balances[rack_node] - final_balances[customer_id] - final_balances["TERM-ALT"]
    customer_legs_closed = per_node_ok and check_paired_transfer_tolerance(
        final_balances[customer_id] - expected_customer_kg,
        max(expected_customer_kg, 1.0),
    )
    timestamps_valid = all(
        datetime.fromisoformat(row["grant_valid_from_utc"])
        <= datetime.fromisoformat(row["start_utc"])
        < datetime.fromisoformat(row["load_finish_utc"])
        <= datetime.fromisoformat(row["grant_valid_until_utc"])
        and datetime.fromisoformat(row["load_finish_utc"]) < datetime.fromisoformat(row["receipt_at_utc"])
        for row in leg_timestamps
    )
    mass_closed = per_node_ok and check_paired_transfer_tolerance(residual_kg, max(expected_customer_kg, 1.0)) and timestamps_valid

    first_leg = dispatch_legs[0]
    leg_kg = first_leg.debit_kg
    sulfur_pct = first_leg.sulfur_in_wt_pct
    over_source = apply_paired_transfer_batch({rack_node: leg_kg - 100.0, customer_id: 0.0}, [first_leg])
    over_dest = apply_paired_transfer_batch(
        {rack_node: opening_kg, customer_id: 0.0},
        [TransferLeg("LEG-OVER-DEST", "MV-OVER-DEST", rack_node, customer_id, leg_kg, leg_kg, 0.0, 0.0, sulfur_pct, sulfur_pct, destination_capacity_kg=leg_kg - 10.0)],
    )
    delayed = apply_paired_transfer_batch(
        {rack_node: opening_kg, customer_id: 0.0},
        [TransferLeg("LEG-DELAYED", "MV-DELAYED", rack_node, customer_id, leg_kg, 0.0, leg_kg, 0.0, sulfur_pct, sulfur_pct, transit_delayed=True)],
    )
    diverted = apply_paired_transfer_batch(
        initial,
        [TransferLeg("LEG-DIVERTED", "MV-DIVERTED", rack_node, customer_id, leg_kg, leg_kg, 0.0, 0.0, sulfur_pct, sulfur_pct, diverted_to="TERM-ALT")],
    )
    sulfur_shift = apply_paired_transfer_batch(
        initial,
        [TransferLeg("LEG-SULFUR-SHIFT", "MV-SULFUR", rack_node, customer_id, leg_kg, leg_kg, 0.0, 0.0, sulfur_pct, 0.00950)],
    )
    rollback = apply_paired_transfer_batch(
        initial,
        [first_leg, TransferLeg(f"LEG-DISP-{data['loads'][1]['id']}-FAIL", data["loads"][1]["id"], rack_node, customer_id, dispatch_legs[1].debit_kg, dispatch_legs[1].credit_kg, 0.0, 0.0, dispatch_legs[1].sulfur_in_wt_pct, dispatch_legs[1].sulfur_out_wt_pct, force_failure="SIMULATED_SECOND_LEG_FAILURE")],
    )
    all_ok = (
        passing["committed"] and per_node_ok and mass_closed
        and not over_source["committed"] and over_source["failure_reason"] == "INSUFFICIENT_SOURCE_STOCK"
        and not over_dest["committed"] and over_dest["failure_reason"] == "DESTINATION_CAPACITY_EXCEEDED"
        and delayed["committed"] and len(delayed["in_transit_movements"]) == 1 and delayed["final_balances_kg"].get("IN_TRANSIT:MV-DELAYED") == leg_kg
        and diverted["committed"] and len(diverted["diverted_movements"]) == 1 and diverted["final_balances_kg"]["TERM-ALT"] == leg_kg
        and not sulfur_shift["committed"] and sulfur_shift["failure_reason"] == "SULFUR_CONSERVATION_VIOLATION"
        and not rollback["committed"] and rollback["final_balances_kg"] == initial
    )
    return {
        "all_ok": all_ok,
        "passing_batch": passing,
        "per_node_ok": per_node_ok,
        "per_node_expected_kg": per_node_expected_kg,
        "rack_closing_bbl": rack_closing_bbl,
        "mass_closed": mass_closed,
        "customer_legs_closed": customer_legs_closed,
        "customer_leg_timestamps_utc": leg_timestamps,
        "residual_kg": residual_kg,
        "negative_controls": {
            "over_source": over_source, "over_dest": over_dest, "delayed_leg": delayed,
            "diverted_leg": diverted, "sulfur_shift": sulfur_shift, "atomic_rollback": rollback,
        },
    }


def _branch_recovery_config(branch_id: str) -> dict[str, str]:
    clean_branch = _require_exact_non_empty_str("branch_id", branch_id)
    slug = re.sub(r"[^a-z0-9]+", "_", clean_branch.lower()).strip("_")
    if not slug:
        raise ValueError(f"branch_id produced empty recovery slug: {branch_id!r}")
    return {
        "source_system": "j29_rack",
        "branch_id": clean_branch,
        "txn_app_id": f"J29-APP:{clean_branch}",
        "table_name": f"j29_movements_{slug}",
        "inbox_file": f"inbox_{slug}.db",
    }


def _make_recovery_event(
    n: int,
    *,
    bbl: int | None = None,
    source: Mapping[str, Any] | J29Source | None = None,
) -> dict[str, Any]:
    if source is None:
        ref_source: Mapping[str, Any] = build_j29_delivery_source()
    elif isinstance(source, J29Source):
        ref_source = source.to_dict()
    else:
        ref_source = source
    load = ref_source["loads"][n - 1]
    branch_id = ref_source["scope"]["branch"]
    event_bbl = load["bbl"] if bbl is None else bbl
    effective_utc = format_canonical_utc(_parse_chicago_iso(load["at"], f"{load['id']}.at"))
    recorded_utc = format_canonical_utc(_parse_chicago_iso(load["recorded"], f"{load['id']}.recorded"))
    raw = json.dumps(
        {
            "order_id": ref_source["contract"]["id"],
            "branch_id": branch_id,
            "load_id": load["id"],
            "bbl": event_bbl,
            "basis": ref_source["scope"]["basis"],
            "provenance_class": CLASSIFICATION,
            "effective_at_utc": effective_utc,
            "recorded_at_utc": recorded_utc,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return {
        "delivery_key": f"DK:{branch_id}:{load['id']}",
        "event_id": f"EV:{branch_id}:{load['id']}",
        "source_system": "j29_rack",
        "branch_id": branch_id,
        "partition_key": ref_source["scope"]["period"],
        "source_sequence": n,
        "source_revision": n,
        "event_type": "DELIVERY_LEG",
        "effective_at_utc": effective_utc,
        "recorded_at_utc": recorded_utc,
        "provenance_class": CLASSIFICATION,
        "payload_json": raw,
        "payload_digest": _sha256_bytes(raw.encode("ascii")),
    }


def _recovery_movement_row(row: Mapping[str, Any]) -> dict[str, Any]:
    parsed = json.loads(row["payload_json"])
    return {
        "delivery_key": row["delivery_key"],
        "event_id": row["event_id"],
        "bbl": parsed["bbl"],
        "effective_at_utc": row["effective_at_utc"],
        "recorded_at_utc": row["recorded_at_utc"],
        "provenance_class": parsed["provenance_class"],
        "payload_json": row["payload_json"],
        "payload_digest": row["payload_digest"],
    }


def _recovery_publish(
    db: Any,
    root: Path,
    version: int,
    *,
    branch_id: str = BRANCH_ID,
    **options: Any,
) -> dict[str, Any]:
    from lakehouse.delta.publisher import write_delta_table_idempotent

    cfg = _branch_recovery_config(branch_id)

    def sink(*, table_name: str, rows: Sequence[Mapping[str, Any]], txn_app_id: str, txn_version: int) -> dict[str, Any]:
        return write_delta_table_idempotent(root / table_name, [_recovery_movement_row(r) for r in rows], txn_app_id=txn_app_id, txn_version=txn_version)

    return db.publish_staging_to_delta_idempotent(
        txn_app_id=cfg["txn_app_id"],
        txn_version=version,
        table_name=cfg["table_name"],
        source_system=cfg["source_system"],
        branch_id=cfg["branch_id"],
        sink_commit_fn=sink,
        **options,
    )


def _recovery_crash_worker(root: Path, fault: str) -> None:
    from integration.outbox_inbox_service import AtomicStagingInboxService

    cfg = _branch_recovery_config(BRANCH_ID)
    with closing(AtomicStagingInboxService(root / cfg["inbox_file"])) as db:
        if db.consume_event(_make_recovery_event(1)).status != "APPLIED":
            raise AssertionError("First J29 leg did not reach inbox")
        try:
            _recovery_publish(db, root, 1, branch_id=cfg["branch_id"], **{fault: True})
        except RuntimeError as exc:
            if fault == "inject_crash_after_pin_before_sink" and str(exc) == "INJECTED_CRASH_AFTER_PIN_BEFORE_SINK":
                os._exit(_RECOVERY_CRASH_EXIT_CODES[fault])
            if fault == "inject_crash_after_sink_before_mark" and str(exc) == "INJECTED_CRASH_POINT_2_BEFORE_STAGING_MARK":
                os._exit(_RECOVERY_CRASH_EXIT_CODES[fault])
            raise
    raise AssertionError("Requested crash point was not reached")


def _check_expected_delivery_keys(
    expected_keys: Sequence[str],
    observed_keys: Sequence[str],
) -> dict[str, Any]:
    if not expected_keys:
        return {
            "status": "UNKNOWN",
            "missing_keys": [],
            "extra_keys": sorted(set(observed_keys)),
            "duplicate_keys": sorted(k for k in set(observed_keys) if observed_keys.count(k) > 1),
            "duplicate_expected_keys": [],
        }
    if any(not isinstance(k, str) or not k or k != k.strip() for k in expected_keys):
        return {
            "status": "BALANCE_WITHHELD",
            "reason": "INVALID_EXPECTED_KEY",
            "missing_keys": [],
            "extra_keys": [],
            "duplicate_keys": [],
            "duplicate_expected_keys": [],
        }
    dup_expected = sorted(k for k in set(expected_keys) if expected_keys.count(k) > 1)
    if dup_expected:
        return {
            "status": "BALANCE_WITHHELD",
            "reason": "DUPLICATE_EXPECTED_KEYS",
            "missing_keys": [],
            "extra_keys": [],
            "duplicate_keys": [],
            "duplicate_expected_keys": dup_expected,
        }
    exp_set, obs_set = set(expected_keys), set(observed_keys)
    missing = sorted(exp_set - obs_set)
    extra = sorted(obs_set - exp_set)
    duplicates = sorted(k for k in obs_set if observed_keys.count(k) > 1)
    if missing or extra or duplicates:
        return {
            "status": "BALANCE_WITHHELD",
            "missing_keys": missing,
            "extra_keys": extra,
            "duplicate_keys": duplicates,
            "duplicate_expected_keys": [],
        }
    return {
        "status": "COMPLETE",
        "missing_keys": [],
        "extra_keys": [],
        "duplicate_keys": [],
        "duplicate_expected_keys": [],
    }


def _inspect_delta_prefix(
    table_dir: Path,
    *,
    expected_log_count: int,
    expected_rows: Sequence[Mapping[str, Any]],
    expected_txn_app_id: str | None = None,
) -> dict[str, Any]:
    from deltalake import DeltaTable

    app_id = expected_txn_app_id or _branch_recovery_config(BRANCH_ID)["txn_app_id"]
    log_dir = table_dir / "_delta_log"
    logs = sorted(log_dir.glob("*.json")) if log_dir.exists() else []
    if len(logs) != expected_log_count:
        return {"ok": False, "log_count": len(logs), "expected_log_count": expected_log_count, "reason": "LOG_COUNT_MISMATCH"}
    markers: list[list[tuple[str, int]]] = []
    for idx, log_file in enumerate(logs, 1):
        records = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
        txn_markers = [(a["txn"]["appId"], a["txn"]["version"]) for a in records if "txn" in a]
        if txn_markers != [(app_id, idx)]:
            return {"ok": False, "log_count": len(logs), "markers": txn_markers, "expected_marker": [(app_id, idx)], "reason": "TXN_MARKER_MISMATCH"}
        markers.append(txn_markers)
    if expected_log_count == 0:
        return {"ok": True, "log_count": 0, "markers": [], "row_count": 0}
    actual_rows = DeltaTable(str(table_dir), version=expected_log_count - 1).to_pyarrow_table(engine="datafusion").to_pylist()
    actual_keys = [r["delivery_key"] for r in actual_rows]
    if len(actual_keys) != len(set(actual_keys)):
        return {"ok": False, "reason": "DUPLICATE_DELTA_ROWS", "delivery_keys": actual_keys}
    sort_key = lambda r: r["delivery_key"]
    expected_sorted, actual_sorted = sorted(expected_rows, key=sort_key), sorted(actual_rows, key=sort_key)
    rows_match = actual_sorted == expected_sorted
    provenance_ok = all(r.get("provenance_class") == CLASSIFICATION for r in actual_sorted)
    return {"ok": rows_match and provenance_ok, "log_count": len(logs), "markers": markers, "row_count": len(actual_rows), "rows_match": rows_match, "provenance_ok": provenance_ok}


def run_j29_r11_t30_recovery_check(tmp_dir: str | Path | None = None) -> dict[str, Any]:
    """Run real SQLite + Delta recovery checks (R11/T30) with branch-scoped keys and crash windows."""
    from integration.outbox_inbox_service import AtomicStagingInboxService

    repo_root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")

    def execute_in(base: Path) -> dict[str, Any]:
        cases: list[dict[str, Any]] = []
        source = build_j29_delivery_source()
        short_source = _build_j29_short_delivery_source(120)
        full_cfg = _branch_recovery_config(source["scope"]["branch"])
        short_cfg = _branch_recovery_config(short_source["scope"]["branch"])
        expected_keys = [f"DK:{full_cfg['branch_id']}:{load['id']}" for load in source["loads"]]
        expected_order_clocks = [
            (
                format_canonical_utc(_parse_chicago_iso(load["at"])),
                format_canonical_utc(_parse_chicago_iso(load["recorded"])),
            )
            for load in source["loads"]
        ]
        load2_after_grant2 = _parse_chicago_iso(source["grants"][1]["delivered"]) <= _parse_chicago_iso(source["loads"][1]["start"])
        expected_ev1_row = _recovery_movement_row(_make_recovery_event(1, source=source))
        expected_both_rows = [expected_ev1_row, _recovery_movement_row(_make_recovery_event(2, source=source))]

        for fault, expected_code in _RECOVERY_CRASH_EXIT_CODES.items():
            for first in (1, 2):
                case_dir = base / f"{fault}_first_{first}"
                case_dir.mkdir(parents=True, exist_ok=True)
                proc = subprocess.run(
                    [sys.executable, "-m", "evaluations.j29_harness", str(case_dir), fault],
                    cwd=str(repo_root), env=env, timeout=90, check=False,
                )
                crash_code_ok = proc.returncode == expected_code
                table_dir = case_dir / full_cfg["table_name"]
                inbox_path = case_dir / full_cfg["inbox_file"]
                pre_retry_logs = int(expected_code == 82)
                delta_pre = _inspect_delta_prefix(
                    table_dir, expected_log_count=pre_retry_logs,
                    expected_rows=[expected_ev1_row] if pre_retry_logs else [],
                    expected_txn_app_id=full_cfg["txn_app_id"],
                )
                with closing(AtomicStagingInboxService(inbox_path)) as db:
                    ev2_status = db.consume_event(_make_recovery_event(2, source=source)).status
                    r_first = _recovery_publish(db, case_dir, first, branch_id=full_cfg["branch_id"])["status"]
                    seq_after_first = db.watermarks("j29_rack", full_cfg["branch_id"])["published_seq"]
                    first_expected_logs = 2 if first == 2 else max(pre_retry_logs, 1)
                    delta_after_first = _inspect_delta_prefix(
                        table_dir, expected_log_count=first_expected_logs,
                        expected_rows=expected_both_rows if first_expected_logs == 2 else [expected_ev1_row],
                        expected_txn_app_id=full_cfg["txn_app_id"],
                    )
                    r_second = _recovery_publish(db, case_dir, 3 - first, branch_id=full_cfg["branch_id"])["status"]
                    published_seq = db.watermarks("j29_rack", full_cfg["branch_id"])["published_seq"]
                    staged_rows = list(db.conn.execute("SELECT delivery_key, provenance_class, effective_at_utc, recorded_at_utc FROM silver_staging WHERE delta_published = 1 ORDER BY staging_id"))
                    stored_keys = [row[0] for row in staged_rows]
                    staged_prov_ok = all(row[1] == CLASSIFICATION for row in staged_rows)
                    staged_clocks_ok = [(row[2], row[3]) for row in staged_rows] == expected_order_clocks and load2_after_grant2
                delta_post = _inspect_delta_prefix(
                    table_dir, expected_log_count=2, expected_rows=expected_both_rows,
                    expected_txn_app_id=full_cfg["txn_app_id"],
                )
                with closing(AtomicStagingInboxService(inbox_path)) as db:
                    reopen_v1 = _recovery_publish(db, case_dir, 1, branch_id=full_cfg["branch_id"])["status"]
                    reopen_v2 = _recovery_publish(db, case_dir, 2, branch_id=full_cfg["branch_id"])["status"]
                    changed_status = db.consume_event(_make_recovery_event(1, bbl=999, source=source)).status
                delta_reopen = _inspect_delta_prefix(
                    table_dir, expected_log_count=2, expected_rows=expected_both_rows,
                    expected_txn_app_id=full_cfg["txn_app_id"],
                )
                completeness = _check_expected_delivery_keys(expected_keys, stored_keys)
                cases.append({
                    "fault": fault, "retry_order": [first, 3 - first],
                    "crash_exit_code": proc.returncode, "crash_code_ok": crash_code_ok,
                    "ev2_status": ev2_status, "first_publish_status": r_first,
                    "seq_after_first": seq_after_first, "delta_after_first": delta_after_first,
                    "second_publish_status": r_second, "published_seq": published_seq,
                    "staged_provenance_ok": staged_prov_ok, "staged_clocks_ok": staged_clocks_ok,
                    "delta_pre_retry": delta_pre, "delta_post_retry": delta_post,
                    "delta_after_reopen": delta_reopen, "reopen_v1": reopen_v1, "reopen_v2": reopen_v2,
                    "changed_bytes_status": changed_status, "completeness": completeness,
                    "ok": (
                        crash_code_ok and delta_pre["ok"] and ev2_status == "APPLIED"
                        and r_first == "PUBLISHED" and seq_after_first == first and delta_after_first["ok"]
                        and r_second == ("PUBLISHED" if first == 1 else "IDEMPOTENT_ALREADY_PUBLISHED")
                        and published_seq == 2 and staged_prov_ok and staged_clocks_ok
                        and delta_post["ok"] and reopen_v1 == "IDEMPOTENT_ALREADY_PUBLISHED"
                        and reopen_v2 == "IDEMPOTENT_ALREADY_PUBLISHED" and delta_reopen["ok"]
                        and changed_status == "CONFLICT_QUARANTINED" and completeness["status"] == "COMPLETE"
                    ),
                })

        # Dedicated shared-DB collision check: both branches in both orders do not collide or quarantine.
        shared_db_checks: list[dict[str, Any]] = []
        for label, first_doc, second_doc in (("full_then_short", source, short_source), ("short_then_full", short_source, source)):
            pair_dir = base / f"shared_db_{label}"
            pair_dir.mkdir(parents=True, exist_ok=True)
            with closing(AtomicStagingInboxService(pair_dir / "shared_inbox.db")) as db:
                outcomes = [
                    db.consume_event(_make_recovery_event(k, source=doc)).status
                    for doc in (first_doc, second_doc)
                    for k in (1, 2)
                ]
                staged = db.staging_count()
                quarantined = db.quarantine_count()
                pub_full = _recovery_publish(db, pair_dir, 1, branch_id=full_cfg["branch_id"])["status"]
                pub_short = _recovery_publish(db, pair_dir, 1, branch_id=short_cfg["branch_id"])["status"]
            shared_full_ok = _inspect_delta_prefix(
                pair_dir / full_cfg["table_name"], expected_log_count=1,
                expected_rows=[_recovery_movement_row(_make_recovery_event(k, source=source)) for k in (1, 2)],
                expected_txn_app_id=full_cfg["txn_app_id"],
            )["ok"]
            shared_short_ok = _inspect_delta_prefix(
                pair_dir / short_cfg["table_name"], expected_log_count=1,
                expected_rows=[_recovery_movement_row(_make_recovery_event(k, source=short_source)) for k in (1, 2)],
                expected_txn_app_id=short_cfg["txn_app_id"],
            )["ok"]
            shared_db_checks.append({
                "order": label,
                "outcomes": outcomes,
                "staging_count": staged,
                "quarantine_count": quarantined,
                "pub_full": pub_full,
                "pub_short": pub_short,
                "ok": (
                    outcomes == ["APPLIED", "APPLIED", "APPLIED", "APPLIED"]
                    and staged == 4 and quarantined == 0
                    and pub_full == "PUBLISHED" and pub_short == "PUBLISHED"
                    and shared_full_ok and shared_short_ok
                ),
            })

        missing_dir = base / "missing_leg_case"
        missing_dir.mkdir(parents=True, exist_ok=True)
        with closing(AtomicStagingInboxService(missing_dir / full_cfg["inbox_file"])) as db:
            db.consume_event(_make_recovery_event(1, source=source))
            _recovery_publish(db, missing_dir, 1, branch_id=full_cfg["branch_id"])
            stored_only_one = [row[0] for row in db.conn.execute("SELECT delivery_key FROM silver_staging WHERE delta_published = 1 ORDER BY staging_id")]
        missing_leg_check = _check_expected_delivery_keys(expected_keys, stored_only_one)
        missing_ok = missing_leg_check["status"] == "BALANCE_WITHHELD" and missing_leg_check["missing_keys"] == [expected_keys[1]]
        return {
            "all_ok": all(c["ok"] for c in cases) and all(s["ok"] for s in shared_db_checks) and missing_ok,
            "branch_recovery_configs": {"full": full_cfg, "short": short_cfg},
            "cases": cases,
            "shared_db_isolation_checks": shared_db_checks,
            "missing_leg_check": missing_leg_check,
        }

    if tmp_dir is None:
        with tempfile.TemporaryDirectory(prefix="ppc-j29-rec-") as tmp:
            return execute_in(Path(tmp))
    base_path = Path(tmp_dir)
    base_path.mkdir(parents=True, exist_ok=True)
    return execute_in(base_path)


def evaluate_t60_decision_view(
    messages: Sequence[Mapping[str, Any]],
    source: J29Source,
    cutoff_iso: str,
    *,
    expected_recipient: str | None = None,
    expected_decision_id: str | None = None,
) -> dict[str, Any]:
    """Evaluate T60 decision-at-cutoff completeness on a validated J29Source."""
    parsed = require_j29_source(source)
    scope = parsed.scope
    cutoff = _parse_chicago_iso(cutoff_iso, "cutoff_iso")
    seen_originals: dict[str, Mapping[str, Any]] = {}
    ignored_copies = 0
    for msg in messages:
        if not isinstance(msg, Mapping):
            raise ValueError("T60 message must be a mapping")
        mid = _require_exact_non_empty_str("msg.msg_id", msg.get("msg_id"))
        is_copy = msg.get("is_copy")
        if not isinstance(is_copy, bool):
            raise ValueError(f"msg.is_copy must be a strict bool on {mid}")
        if is_copy:
            ignored_copies += 1
            continue
        if mid in seen_originals:
            raise ValueError(f"Duplicate original msg_id rejected: {mid!r}")
        seen_originals[mid] = msg

    visible_originals: list[str] = []
    late_messages: list[str] = []
    late_objections: list[str] = []
    unseen_objections: list[str] = []
    absent_rationales: list[str] = []
    unattributed_rationales: list[str] = []
    proposed_instructions: list[str] = []
    visible_payloads: list[dict[str, Any]] = []
    has_visible_rationale = False

    for mid, msg in sorted(seen_originals.items()):
        kind = _require_exact_non_empty_str(f"{mid}.kind", msg.get("kind"))
        if kind not in ALLOWED_T60_KINDS:
            raise ValueError(f"Invalid T60 message kind on {mid}: {kind!r}")
        delivered_raw = msg.get("delivered")
        delivered_dt = _parse_chicago_iso(delivered_raw, f"{mid}.delivered") if delivered_raw is not None else None
        is_before_cutoff = delivered_dt is not None and delivered_dt < cutoff
        if not is_before_cutoff:
            late_messages.append(mid)
            if kind == "objection":
                late_objections.append(mid)
            continue
        if kind == "objection" and msg.get("seen") is not True:
            unseen_objections.append(mid)
            continue
        if kind == "rationale":
            rationale_text = msg.get("rationale_text")
            if msg.get("present") is not True or msg.get("seen") is not True or not (isinstance(rationale_text, str) and rationale_text.strip()):
                absent_rationales.append(mid)
                continue
            seen_at_raw = msg.get("seen_at")
            try:
                msg_order = _require_exact_non_empty_str(f"{mid}.order", msg.get("order"))
                msg_branch = _require_exact_non_empty_str(f"{mid}.branch", msg.get("branch"))
                msg_recipient = _require_exact_non_empty_str(f"{mid}.recipient", msg.get("recipient"))
                msg_decision_id = _require_exact_non_empty_str(f"{mid}.decision_id", msg.get("decision_id"))
                seen_at_dt = _parse_chicago_iso(seen_at_raw, f"{mid}.seen_at")
            except ValueError:
                unattributed_rationales.append(mid)
                continue
            assert delivered_dt is not None
            recipient_ok = expected_recipient is None or msg_recipient == expected_recipient
            decision_ok = expected_decision_id is None or msg_decision_id == expected_decision_id
            timely_ok = delivered_dt <= seen_at_dt < cutoff
            if (
                msg_order != scope["order"]
                or msg_branch != scope["branch"]
                or not recipient_ok
                or not decision_ok
                or not timely_ok
            ):
                unattributed_rationales.append(mid)
                continue
            has_visible_rationale = True
            visible_payloads.append({
                "msg_id": mid,
                "kind": kind,
                "order": msg_order,
                "branch": msg_branch,
                "recipient": msg_recipient,
                "decision_id": msg_decision_id,
                "delivered": delivered_raw,
                "seen_at": seen_at_raw,
                "rationale_text": rationale_text,
            })
        else:
            visible_payloads.append({
                "msg_id": mid,
                "kind": kind,
                "delivered": delivered_raw,
            })
        if kind == "proposal":
            proposed_instructions.append(mid)
            continue
        visible_originals.append(mid)

    decision_view = check_decision_view_immutability(parsed, cutoff_iso)
    snapshot_sha256 = _sha256_bytes(
        encode_canonical_ascii({
            "scope": scope,
            "cutoff_iso": cutoff_iso,
            "decision_view_sha256": decision_view["view_sha256"],
            "visible_messages": visible_payloads,
        })
    )
    return {
        "cutoff_iso": cutoff_iso,
        "original_count": len(seen_originals),
        "ignored_copies": ignored_copies,
        "visible_originals": tuple(visible_originals),
        "late_messages": tuple(late_messages),
        "late_objections": tuple(late_objections),
        "unseen_objections": tuple(unseen_objections),
        "absent_rationales": tuple(absent_rationales),
        "unattributed_rationales": tuple(unattributed_rationales),
        "proposed_instructions": tuple(proposed_instructions),
        "has_visible_rationale": has_visible_rationale,
        "reliance_complete": (
            has_visible_rationale
            and (not unseen_objections)
            and (not absent_rationales)
            and (not unattributed_rationales)
        ),
        "snapshot_sha256": snapshot_sha256,
        "decision_view": decision_view,
    }


def _population_key_for_receipt(source: Mapping[str, Any], receipt: Mapping[str, Any]) -> str:
    loads_by_id = {load["id"]: load for load in source["loads"]}
    load = loads_by_id[receipt["load"]]
    day = _parse_chicago_iso(receipt["at"]).strftime("%Y-%m-%d")
    return f"{day}:{source['contract']['id']}:{load['grant']}:{receipt['id']}"


def run_j29_t58_t60_checks(
    *,
    expected_population: Sequence[str] | None = None,
    inactive_confirmations: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run T58 (trace/money), T59 (coverage), and T60 (decision-at-cutoff) checks.

    T59 requires caller-supplied ``expected_population`` and ``inactive_confirmations``;
    when omitted, T59 reports ``status="UNKNOWN"`` instead of inventing inactivity records.
    """
    source = build_j29_delivery_source()
    order_id = source["contract"]["id"]
    grant_ids = {g["id"] for g in source["grants"]}
    load_ids = {l["id"] for l in source["loads"]}
    receipt_ids = {r["id"] for r in source["receipts"]}
    invoice_id = source["invoice"]["id"]
    credit_id = source["credit"]["id"]

    forward_ok = (
        all(g["order"] == order_id for g in source["grants"])
        and all(l["order"] == order_id and l["grant"] in grant_ids for l in source["loads"])
        and all(r["order"] == order_id and r["load"] in load_ids for r in source["receipts"])
        and source["invoice"]["order"] == order_id
        and {a["receipt"] for a in source["invoice"]["allocations"]} == receipt_ids
        and source["credit"]["invoice"] == invoice_id
        and source["payment"]["invoice"] == invoice_id
        and source["payment"]["credit"] == credit_id
    )
    backward_ok = (
        source["payment"]["credit"] == credit_id
        and source["credit"]["dispute"] == source["dispute"]["id"]
        and source["dispute"]["invoice"] == invoice_id
        and all(any(r["id"] == a["receipt"] and r["load"] in load_ids for r in source["receipts"]) for a in source["invoice"]["allocations"])
    )

    def must_pass_replay(candidate: dict[str, Any]) -> bool:
        try:
            replay_j29_delivery(encode_canonical_ascii(candidate))
            return True
        except ValueError:
            return False

    def must_fail(mutated: dict[str, Any], expected_error: str) -> bool:
        try:
            replay_j29_delivery(encode_canonical_ascii(mutated))
            return False
        except ValueError as exc:
            return expected_error in str(exc)

    baseline_ok = must_pass_replay(source)
    broken_alloc = copy.deepcopy(source)
    broken_alloc["invoice"]["allocations"].pop()
    dup_posting = copy.deepcopy(source)
    dup_posting["postings"].append(dict(dup_posting["postings"][0]))
    dup_delivery_leg = copy.deepcopy(source)
    dup_leg_copy = dict(dup_delivery_leg["loads"][0])
    dup_leg_copy["truck"] = "TRUCK-299"
    dup_delivery_leg["loads"].append(dup_leg_copy)
    over_release = copy.deepcopy(source)
    over_release["grants"][1]["cumulative_bbl"] = ORDER_BBL + 1
    late_grant_1101 = copy.deepcopy(source)
    late_grant_1101["grants"][1]["delivered"] = _stamp("11:01", 15)
    late_grant_1131 = copy.deepcopy(source)
    late_grant_1131["grants"][1]["delivered"] = _stamp("11:31", 15)
    double_credit = copy.deepcopy(source)
    double_credit["postings"].append({"source": "CM-2901", "debit": "sales", "credit": "receivable", "cents": 100_000})
    freight_offset_into_base = copy.deepcopy(source)
    freight_offset_into_base["receipts"][1]["freight_cents"] = 49_500
    freight_offset_into_base["receipts"][1]["waiting_cents"] = 0
    freight_offset_into_waiting = copy.deepcopy(source)
    freight_offset_into_waiting["receipts"][1]["freight_cents"] = 30_500
    freight_offset_into_waiting["receipts"][1]["waiting_cents"] = 19_000
    load1_ok, after1, used1, _ = check_cumulative_release_draw(1000, 60, 1000, 0, 500, 500, 300)
    load2_ok, after2, used2, _ = check_cumulative_release_draw(1000, 60, after1, used1, 500, 500, 300)
    t58 = {
        "baseline_ok": baseline_ok,
        "forward_trace_ok": forward_ok,
        "backward_trace_ok": backward_ok,
        "broken_allocation_rejected": baseline_ok and must_fail(broken_alloc, "missing allocation"),
        "duplicate_posting_rejected": baseline_ok and must_fail(dup_posting, "('posting', 'POD-2901-1'"),
        "duplicate_leg_rejected": baseline_ok and must_fail(dup_delivery_leg, "loads must be a list of length 2"),
        "release_beyond_loading_rejected": baseline_ok and must_fail(over_release, "cumulative_bbl must be <="),
        "late_grant_after_loading_start_rejected": (
            baseline_ok
            and must_fail(late_grant_1101, "GRANT-2901-2 before LOAD-2901-2")
            and must_fail(late_grant_1131, "GRANT-2901-2 before LOAD-2901-2")
        ),
        "double_credit_rejected": baseline_ok and must_fail(double_credit, "('posting', 'CM-2901'"),
        "waiting_hidden_in_base_freight_rejected": baseline_ok and must_fail(freight_offset_into_base, "must carry waiting_cents > 0"),
        "base_freight_shifted_to_waiting_rejected": baseline_ok and must_fail(freight_offset_into_waiting, "base freight does not match proportional"),
        "two_300_vs_500_cap_blocked": load1_ok and (not load2_ok) and after2 == 700 and used2 == 300,
    }
    t58["ok"] = all(t58.values())

    if expected_population is None or inactive_confirmations is None:
        t59: dict[str, Any] = {
            "status": "UNKNOWN",
            "reason": "MISSING_EXTERNAL_POPULATION_OR_INACTIVITY_CONFIRMATION",
            "complete_population": _check_expected_delivery_keys([], []),
            "missing_expectation": _check_expected_delivery_keys([], []),
            "ok": False,
        }
    else:
        receipt_keys = [_population_key_for_receipt(source, r) for r in source["receipts"]]
        inactivity_keys = [
            f"{c['date']}:{c['status']}"
            for c in inactive_confirmations
            if isinstance(c, Mapping) and c.get("status") == "NO_ACTIVITY" and isinstance(c.get("date"), str)
        ]
        observed_pop = [*receipt_keys, *inactivity_keys]
        removed_day = list(receipt_keys)
        dup_replacement = [observed_pop[0], observed_pop[0], *inactivity_keys] if observed_pop else []
        t59 = {
            "status": "EVALUATED",
            "complete_population": _check_expected_delivery_keys(expected_population, observed_pop),
            "missing_expectation": _check_expected_delivery_keys([], []),
            "duplicate_expected": _check_expected_delivery_keys([expected_population[0], expected_population[0]] if expected_population else [], observed_pop),
            "removed_day": _check_expected_delivery_keys(expected_population, removed_day),
            "duplicate_replacement": _check_expected_delivery_keys(expected_population, dup_replacement),
            "omitted_population": _check_expected_delivery_keys(expected_population, [observed_pop[0]] if observed_pop else []),
        }
        t59["ok"] = (
            t59["complete_population"]["status"] == "COMPLETE"
            and t59["missing_expectation"]["status"] == "UNKNOWN"
            and t59["duplicate_expected"]["status"] == "BALANCE_WITHHELD"
            and t59["removed_day"]["status"] == "BALANCE_WITHHELD"
            and t59["duplicate_replacement"]["status"] == "BALANCE_WITHHELD"
            and t59["omitted_population"]["status"] == "BALANCE_WITHHELD"
        )

    raw_messages = [
        {"msg_id": "M1", "is_copy": False, "kind": "order", "delivered": _stamp("15:30", 14), "seen": True},
        {"msg_id": "M1", "is_copy": True, "kind": "order", "delivered": _stamp("15:31", 14), "seen": True},
        {"msg_id": "M2", "is_copy": False, "kind": "objection", "delivered": _stamp("08:20", 16), "seen": False},
        {"msg_id": "M3", "is_copy": False, "kind": "rationale", "delivered": _stamp("16:00", 15), "present": False, "seen": False, "rationale_text": ""},
        {"msg_id": "M4", "is_copy": False, "kind": "proposal", "delivered": _stamp("09:06", 15), "seen": True},
        {"msg_id": "M5", "is_copy": False, "kind": "payment", "delivered": _stamp("13:10", 21), "seen": True},
    ]
    try:
        parsed_source = parse_j29_source(source)
    except ValueError:
        t60 = {
            "ok": False,
            "error": "INVALID_SOURCE_REJECTED_BY_CLOSED_SCHEMA",
        }
        return {"all_ok": False, "T58": t58, "T59": t59, "T60": t60}
    issued_eval = evaluate_t60_decision_view(raw_messages, parsed_source, _stamp("17:00", 15))
    without_future = evaluate_t60_decision_view([m for m in raw_messages if m["msg_id"] not in ("M2", "M5")], parsed_source, _stamp("17:00", 15))
    t60 = {
        "original_count_ignores_copies": issued_eval["original_count"] == 5 and issued_eval["ignored_copies"] == 1,
        "late_objection_separated": "M2" in issued_eval["late_objections"] and "M2" not in issued_eval["unseen_objections"] and not issued_eval["decision_view"]["credit_visible"],
        "future_does_not_change_earlier_reliance": issued_eval["reliance_complete"] == without_future["reliance_complete"] and issued_eval["decision_view"] == without_future["decision_view"],
        "absent_rationale_withheld": "M3" in issued_eval["absent_rationales"],
        "proposal_not_executed_authority": "M4" in issued_eval["proposed_instructions"] and "M4" not in issued_eval["visible_originals"],
        "late_delivery_withheld": "M5" in issued_eval["late_messages"] and not issued_eval["decision_view"]["payment_visible"],
        "reliance_flagged_incomplete": issued_eval["reliance_complete"] is False,
        "evaluation": issued_eval,
    }
    t60["ok"] = all(v for k, v in t60.items() if k != "evaluation")
    return {"all_ok": t58["ok"] and t59["ok"] and t60["ok"], "T58": t58, "T59": t59, "T60": t60}


def _resolve_checked_revision() -> tuple[str, bool]:
    repo = Path(__file__).resolve().parents[1]
    try:
        sha = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL).strip()
        if not _COMMIT_RE.fullmatch(sha):
            raise RuntimeError(f"Unexpected git rev-parse HEAD output: {sha!r}")
        status_out = subprocess.check_output(["git", "-C", str(repo), "status", "--porcelain"], text=True, stderr=subprocess.DEVNULL)
        return sha, bool(status_out.strip())
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"Failed to resolve checked_revision from git: {exc}") from exc


def build_j29_evidence_package(tmp_dir: str | Path | None = None) -> dict[str, Any]:
    """Assemble the complete J29 evidence envelope outside oracle source bytes."""
    rev_sha, rev_dirty = _resolve_checked_revision()
    source = build_j29_delivery_source()
    raw = encode_canonical_ascii(source)
    replay_result = replay_j29_delivery(raw)
    v05 = run_j29_v05_paired_transfer_check()
    r01_r05 = run_j29_r01_r05_controls()
    r11_t30 = run_j29_r11_t30_recovery_check(tmp_dir=tmp_dir)
    t58_t60 = run_j29_t58_t60_checks(
        expected_population=[
            f"2026-06-15:{ORDER_ID}:GRANT-2901-1:POD-2901-1",
            f"2026-06-15:{ORDER_ID}:GRANT-2901-2:POD-2901-2",
            "2026-06-16:NO_ACTIVITY",
        ],
        inactive_confirmations=[
            {"date": "2026-06-16", "status": "NO_ACTIVITY", "source": "synthetic-rehearsal-log"},
        ],
    )
    parsed_source = parse_j29_source(source)
    short_source = _build_j29_short_delivery_source(120)
    parsed_short = parse_j29_source(short_source)
    short_order_id = parsed_short["contract"]["id"]
    control_line = {"order_id": "ORD-CONTROL-2902", "qty_a_bbl": 100, "qty_b_bbl": 50, "agreed_cents_bbl": 10_400, "invoiced_cents_bbl": 10_400, "cost_cents_bbl": 8_900, "freight_a_cents": 20_000, "waiting_a_cents": 0, "freight_b_cents": 10_000, "waiting_b_cents": 0}
    shared_backcasting_control = {"order_id": "ORD-CTRL-01", "qty_a_bbl": 100, "qty_b_bbl": 100, "agreed_cents_bbl": 10_000, "invoiced_cents_bbl": 10_000, "cost_cents_bbl": 8_500, "freight_a_cents": 10_000, "waiting_a_cents": 0, "freight_b_cents": 10_000, "waiting_b_cents": 0}
    if short_order_id != parsed_source["contract"]["id"]:
        raise ValueError(
            f"short_source order_id {short_order_id!r} does not match parent order {parsed_source['contract']['id']!r}"
        )
    if short_order_id in (control_line["order_id"], shared_backcasting_control["order_id"]):
        raise ValueError(f"short_source order_id collides with control order: {short_order_id!r}")
    short_raw = encode_canonical_ascii(short_source)
    short_delivery_replay = replay_j29_partial_service(short_raw)
    r_a, r_b = short_source["receipts"]
    short_terms = {
        "qty_a_bbl": r_a["bbl"], "qty_b_bbl": r_b["bbl"],
        "agreed_cents_bbl": short_source["contract"]["agreed_cents_bbl"],
        "invoiced_cents_bbl": short_source["invoice"]["price_cents_bbl"],
        "cost_cents_bbl": short_source["contract"]["cost_cents_bbl"],
        "freight_a_cents": r_a["freight_cents"], "waiting_a_cents": r_a["waiting_cents"],
        "freight_b_cents": r_b["freight_cents"], "waiting_b_cents": r_b["waiting_cents"],
        "replacement_extra_cents_bbl": 500,
        "contract_bbl": short_source["contract"]["bbl"],
        "shortfall_penalty_cents_bbl": short_source["contract"]["shortfall_penalty_cents_bbl"],
    }
    full_restoration = compare_before_after_replacement(**short_terms, replacement_qty_bbl=80, control_line=control_line)
    partial_restoration = compare_before_after_replacement(**short_terms, replacement_qty_bbl=50, control_line=control_line)
    shared_control_isolated = compare_before_after_replacement(**short_terms, replacement_qty_bbl=80, control_line=shared_backcasting_control)
    short_source_sha = _sha256_bytes(short_raw)

    def _substitute_record(tag: str, qty: int, result: dict[str, Any]) -> dict[str, Any]:
        penalty_posted = result["after"]["shortfall_penalty_cents"]
        sub_base_cost = qty * short_terms["cost_cents_bbl"]
        sub_extra_cost = qty * short_terms["replacement_extra_cents_bbl"]
        return {
            "record_id": f"CF-SUB-{tag}",
            "record_type": "COUNTERFACTUAL_RESTORATION_CALCULATION",
            "is_source_transaction": False,
            "evidence_status": "UNAPPROVED_COUNTERFACTUAL_NO_SOURCE_RECORDS",
            "counterfactual_note": (
                "Unapproved counterfactual restoration calculation only; no dated "
                "purchase order, supplier lot, assay clearance, receipt, or penalty posting exists."
            ),
            "order_id": short_order_id,
            "source_order_id": short_order_id,
            "prior_close_id": short_source["positions"][-1]["id"],
            "short_source_bytes_sha256": short_source_sha,
            "classification": CLASSIFICATION,
            "approval_status": APPROVAL_STATUS,
            "branch": f"{short_source['scope']['branch']}-cf-sub{tag}",
            "purchase_order_id": None,
            "supplier_lot_id": None,
            "assay_clearance_id": None,
            "receipt_id": None,
            "penalty_posting_id": None,
            "revised_close_id": None,
            "replacement_qty_bbl": qty,
            "shortfall_penalty_cents_bbl": short_terms["shortfall_penalty_cents_bbl"],
            "unit_base_cost_cents": short_terms["cost_cents_bbl"],
            "unit_extra_cents": short_terms["replacement_extra_cents_bbl"],
            "penalty_cents_posted": penalty_posted,
            "total_added_cost_less_penalty_cents": result["net_restoration_cost_cents"],
            "premium_less_penalty_cents": result["premium_less_penalty_cents"],
            "counterfactual_postings": [
                {"kind": "counterfactual_revenue", "debit": "receivable", "credit": "sales", "cents": qty * short_terms["agreed_cents_bbl"]},
                {"kind": "counterfactual_cost", "debit": "cost", "credit": "payable", "cents": sub_base_cost + sub_extra_cost},
                *([{"kind": "counterfactual_penalty", "debit": "penalty", "credit": "payable", "cents": penalty_posted}] if penalty_posted > 0 else []),
            ],
            "revised_close_contribution_cents": result["after"]["contribution_cents"],
        }

    return {
        "issue": "J29 (#148)",
        "classification": CLASSIFICATION,
        "approval_status": APPROVAL_STATUS,
        "governance": {
            "custodians": OWNER_PENDING, "signatories": OWNER_PENDING,
            "release_authority": OWNER_PENDING, "inspection_permission": OWNER_PENDING,
            "access_grants": OWNER_PENDING, "signatures": OWNER_PENDING,
        },
        "distinct_histories_note": (
            f"J29 uses June 2026 order {ORDER_ID} ({LOT_ID}, branch {BRANCH_ID}) and short-delivery branch "
            f"{SHORT_BRANCH_ID}. Both are kept strictly separate from the June monthly close (M12), the LOT-44 "
            "rehearsal, the September 2026 Backcasting trial, and CUST-07."
        ),
        "history_scope_note": (
            "Synthetic June 2026 rehearsal order contains no linked historical storm weather vintage, "
            "nomination/reservation records, or contract revision history. Those records stay separate and OWNER_PENDING."
        ),
        "checked_revision": rev_sha,
        "checked_revision_dirty": rev_dirty,
        "source_bytes_sha256": _sha256_bytes(raw),
        "short_source_bytes_sha256": short_source_sha,
        "checks_not_run": [
            "Real cryptographic signatures (OWNER_PENDING)",
            "Named source custodians and departmental signatories (OWNER_PENDING)",
            "Live access grants and inspection permission (OWNER_PENDING)",
            "Live service qualification against an issued external release (OWNER_PENDING)",
            "Historical storm weather vintage, nomination, and contract revision history (OWNER_PENDING)",
        ],
        "passing_control": {
            "order_id": ORDER_ID, "lot_id": LOT_ID,
            "mass_kg_fraction": replay_result["mass_kg_fraction"],
            "net_cents": replay_result["net_cents"],
            "contribution_cents": replay_result["contribution_cents"],
        },
        "shared_backcasting_control": {"order_id": "ORD-CTRL-01", "control_line_unchanged": shared_control_isolated["control_line_unchanged"], **shared_control_isolated["control_line_after"]},
        "first_failing_example": {"control": "R01", "reason": list(r01_r05["failing_controls"]["R01"]["result"]["rejections"])},
        "replay": replay_result,
        "v05_paired_transfers": v05,
        "r01_r05_controls": r01_r05,
        "r11_t30_recovery": r11_t30,
        "t58_t60_checks": t58_t60,
        "short_delivery_replay": short_delivery_replay,
        "partial_service_comparison": {
            "full_restoration": full_restoration,
            "partial_restoration": partial_restoration,
            "substitute_purchase_records": {
                "full_80_bbl": _substitute_record("80", 80, full_restoration),
                "partial_50_bbl": _substitute_record("50", 50, partial_restoration),
            },
        },
    }


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[2] in _RECOVERY_CRASH_EXIT_CODES:
    _recovery_crash_worker(Path(sys.argv[1]), sys.argv[2])
