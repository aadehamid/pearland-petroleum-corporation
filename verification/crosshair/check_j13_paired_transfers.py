"""CrossHair symbolic contract checks for J13 paired inventory transfers (ADR-0090).

Every property isolates 1-2 symbolic arguments in pure Python (no numpy, hashlib,
or sqlite3) using native symbolic floats where appropriate so every check reports
`Confirmed over all paths.` quickly within `--per_condition_timeout=10`.

Run via:
    PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 \
        --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
        python -m crosshair check --per_condition_timeout=10 --report_all \
        verification.crosshair.check_j13_paired_transfers
"""
from __future__ import annotations

import math

from generators.paired_transfer import (
    check_certification_route_binding,
    check_route_conservation,
    check_sulfur_bounds,
    classify_movement_idempotency,
    compute_four_dispositions,
    validate_leg_preconditions,
    validate_line_params_domain,
)


def _base_leg_kwargs() -> dict:
    return {
        "movement_id": "MOV-1",
        "route_id": "R-1",
        "source_id": "TK-1",
        "destination_id": "TK-2",
        "requested_rate_kg_s": 5.0,
        "duration_s": 60.0,
        "sulfur_wt_frac": 0.01,
        "sg_60_60": 0.85,
        "transit_delay_s": 0.0,
        "loss_fraction": 0.01,
        "crossing_rule": "block",
        "operating_state": "RUNNING",
        "certification_passed": True,
    }


def _base_movement_binding() -> dict:
    return {
        "movement_id": "MOV-1",
        "route_id": "R-1",
        "source_id": "TK-1",
        "destination_id": "TK-2",
        "requested_rate_kg_s": 5.0,
        "duration_s": 60.0,
        "sulfur_wt_frac": 0.01,
        "sg_60_60": 0.85,
        "crossing_rule": "block",
        "operating_state": "RUNNING",
        "certification_passed": True,
        "certification_kwargs": None,
        "transit_delay_s": 0.0,
        "loss_fraction": 0.01,
        "diversion_sink_id": None,
        "allowed_grade": "ULSD",
    }


def prop_conservation_catches_mass_residual(closing_kg: float) -> bool:
    """
    pre: math.isfinite(closing_kg) and 0.0 <= closing_kg <= 2000.0
    post: __return__
    """
    # Expected closing is 1000 + 100 - 80 - 20 = 1000.0; throughput = 200.0 -> tol = 2e-7.
    res = check_route_conservation(1000.0, 100.0, 80.0, 20.0, closing_kg, throughput_kg=200.0)
    return res["ok"] == (abs(closing_kg - 1000.0) <= 2e-7)


def prop_conservation_sub_kg_zero_mass_sulfur(sulfur_kg: float) -> bool:
    """
    pre: math.isfinite(sulfur_kg) and 0.0 <= sulfur_kg <= 1.0
    post: __return__
    """
    # At mass_kg == 0.0, only exact sulfur_kg == 0.0 is allowed.
    return check_sulfur_bounds(0.0, sulfur_kg) == (sulfur_kg == 0.0)


def prop_sulfur_bounds_rejects_super_unit(sulfur_kg: float) -> bool:
    """
    pre: math.isfinite(sulfur_kg) and -1.0 <= sulfur_kg <= 2.0
    post: __return__
    """
    return check_sulfur_bounds(0.5, sulfur_kg) == (0.0 <= sulfur_kg <= 0.5)


def _check_max_crossing_rule(opening_kg: float, rule: str) -> bool:
    res = compute_four_dispositions(
        opening_kg=opening_kg,
        min_kg=0.0,
        max_kg=1000.0,
        inflow_kg_s=10.0,
        outflow_kg_s=0.0,
        loss_kg_s=0.0,
        dt_s=60.0,
        rule=rule,
    )
    in_bounds = 0.0 <= res["closing_kg"] <= 1000.0
    nonneg = (
        res["accepted_kg"] >= 0.0
        and res["throttled_or_deferred_kg"] >= 0.0
        and res["diverted_kg"] >= 0.0
        and res["blocked_kg"] >= 0.0
    )
    disp_sum = (
        res["accepted_kg"]
        + res["throttled_or_deferred_kg"]
        + res["diverted_kg"]
        + res["blocked_kg"]
    )
    sum_ok = abs(disp_sum - 600.0) <= 1e-9
    if rule == "throttle":
        mode_ok = res["diverted_kg"] == 0.0 and res["blocked_kg"] == 0.0
    elif rule == "divert":
        mode_ok = res["throttled_or_deferred_kg"] == 0.0 and res["blocked_kg"] == 0.0
    else:
        mode_ok = res["throttled_or_deferred_kg"] == 0.0 and res["diverted_kg"] == 0.0
    return in_bounds and nonneg and sum_ok and mode_ok


def prop_dispositions_max_crossing_all_rules(rule_idx: int) -> bool:
    """
    pre: 0 <= rule_idx < 3
    post: __return__
    """
    rule = ("throttle", "divert", "block")[rule_idx]
    return (
        _check_max_crossing_rule(900.0, rule)
        and _check_max_crossing_rule(400.0, rule)
        and _check_max_crossing_rule(1000.0, rule)
    )


def prop_dispositions_no_crossing_all_rules(rule_idx: int) -> bool:
    """
    pre: 0 <= rule_idx < 3
    post: __return__
    """
    rule = ("throttle", "divert", "block")[rule_idx]
    return _check_max_crossing_rule(200.0, rule)


def prop_dispositions_min_crossing_all_rules(rule_idx: int) -> bool:
    """
    pre: 0 <= rule_idx < 3
    post: __return__
    """
    rule = ("throttle", "divert", "block")[rule_idx]
    res = compute_four_dispositions(
        opening_kg=100.0,
        min_kg=0.0,
        max_kg=1000.0,
        inflow_kg_s=0.0,
        outflow_kg_s=10.0,
        loss_kg_s=0.0,
        dt_s=60.0,
        rule=rule,
    )
    in_bounds = 0.0 <= res["closing_kg"] <= 1000.0
    out_sum = res["accepted_outflow_kg"] + res["unaccepted_outflow_kg"]
    return (
        res["crossing_occurred"]
        and res["crossing_bound"] == "MIN"
        and in_bounds
        and abs(out_sum - 600.0) <= 1e-9
        and res["accepted_outflow_kg"] >= 0.0
        and res["unaccepted_outflow_kg"] >= 0.0
    )


def prop_preconditions_reject_stopped_unit(state_idx: int) -> bool:
    """
    pre: 0 <= state_idx < 3
    post: __return__
    """
    op_state = ("RUNNING", "STOPPED", "TRIPPED")[state_idx]
    kw = _base_leg_kwargs()
    kw["operating_state"] = op_state
    reasons = validate_leg_preconditions(**kw)
    if op_state == "RUNNING":
        return reasons == []
    return "UNIT_NOT_RUNNING" in reasons


def prop_preconditions_reject_self_loop(dst_idx: int) -> bool:
    """
    pre: 0 <= dst_idx < 3
    post: __return__
    """
    dst = ("TK-1", "TK-2", "TK-3")[dst_idx]
    kw = _base_leg_kwargs()
    kw["source_id"] = "TK-1"
    kw["destination_id"] = dst
    reasons = validate_leg_preconditions(**kw)
    if dst == "TK-1":
        return "SELF_LOOP_ROUTE" in reasons
    return reasons == []


def prop_preconditions_reject_bad_sulfur(sulfur_wt_frac: float) -> bool:
    """
    pre: math.isfinite(sulfur_wt_frac) and -1.0 <= sulfur_wt_frac <= 2.0
    post: __return__
    """
    kw = _base_leg_kwargs()
    kw["sulfur_wt_frac"] = sulfur_wt_frac
    reasons = validate_leg_preconditions(**kw)
    valid = 0.0 <= sulfur_wt_frac <= 1.0
    return (reasons == []) == valid


def prop_preconditions_reject_uncertified(cert_idx: int) -> bool:
    """
    pre: 0 <= cert_idx < 4
    post: __return__
    """
    cert = (True, False, 1, None)[cert_idx]
    kw = _base_leg_kwargs()
    kw["certification_passed"] = cert  # type: ignore[arg-type]
    reasons = validate_leg_preconditions(**kw)
    return (reasons == []) == (cert is True)


def prop_preconditions_reject_nonpositive_rate(rate_kg_s: float) -> bool:
    """
    pre: math.isfinite(rate_kg_s) and -5.0 <= rate_kg_s <= 10.0
    post: __return__
    """
    kw = _base_leg_kwargs()
    kw["requested_rate_kg_s"] = rate_kg_s
    reasons = validate_leg_preconditions(**kw)
    return (reasons == []) == (rate_kg_s > 0.0)


def prop_idempotency_detects_rate_mutation(incoming_rate: float) -> bool:
    """
    pre: math.isfinite(incoming_rate) and 0.0 <= incoming_rate <= 10.0
    post: __return__
    """
    existing = _base_movement_binding()
    incoming = _base_movement_binding()
    incoming["requested_rate_kg_s"] = incoming_rate
    status = classify_movement_idempotency(existing, incoming)
    if incoming_rate == 5.0:
        return status == "REPLAY"
    return status == "CONFLICT"


def prop_idempotency_new_when_absent(incoming_rate: float) -> bool:
    """
    pre: math.isfinite(incoming_rate) and 0.0 <= incoming_rate <= 10.0
    post: __return__
    """
    incoming = _base_movement_binding()
    incoming["requested_rate_kg_s"] = incoming_rate
    return classify_movement_idempotency(None, incoming) == "NEW"


def prop_certification_route_binding_exact(cert_idx: int, disp_idx: int) -> bool:
    """
    pre: 0 <= cert_idx < 4 and 0 <= disp_idx < 4
    post: __return__
    """
    routes = ("TK-SRC->TERM-01", "TK-101->TERM-01", "TK-SRC->TERM-02", " TK-SRC->TERM-01")
    cert_route = routes[cert_idx]
    disp_route = routes[disp_idx]
    expected = cert_route == "TK-SRC->TERM-01" and disp_route == "TK-SRC->TERM-01"
    return (
        check_certification_route_binding(cert_route, disp_route, "TK-SRC", "TERM-01")
        == expected
    )


def prop_line_params_domain_rejects_bad_diameter(diameter_m: float) -> bool:
    """
    pre: math.isfinite(diameter_m) and -2.0 <= diameter_m <= 2.0
    post: __return__
    """
    lp = {
        "diameter_m": diameter_m,
        "length_m": 100.0,
        "roughness_m": 0.0,
        "k_fittings": 2.0,
        "delta_z_m": 1.0,
        "delta_p_pa": 10000.0,
        "viscosity_pa_s": 0.002,
        "pump_h0_m": 50.0,
        "pump_cp_s2_m5": 100.0,
    }
    return (validate_line_params_domain(lp) == []) == (diameter_m > 0.0)


def prop_line_params_domain_rejects_excessive_roughness(roughness_m: float) -> bool:
    """
    pre: math.isfinite(roughness_m) and -0.1 <= roughness_m <= 1.0
    post: __return__
    """
    lp = {
        "diameter_m": 0.25,
        "length_m": 100.0,
        "roughness_m": roughness_m,
        "k_fittings": 2.0,
        "delta_z_m": 1.0,
        "delta_p_pa": 10000.0,
        "viscosity_pa_s": 0.002,
        "pump_h0_m": 50.0,
        "pump_cp_s2_m5": 100.0,
    }
    reasons = validate_line_params_domain(lp)
    if roughness_m < 0.0:
        return "NEGATIVE_ROUGHNESS_M" in reasons
    if roughness_m >= 0.125:
        return "ROUGHNESS_EXCEEDS_HALF_DIAMETER" in reasons
    return reasons == []


def prop_preconditions_reject_extreme_sg(sg_60_60: float) -> bool:
    """
    pre: math.isfinite(sg_60_60) and -1.0 <= sg_60_60 <= 20.0
    post: __return__
    """
    kw = _base_leg_kwargs()
    kw["sg_60_60"] = sg_60_60
    reasons = validate_leg_preconditions(**kw)
    return (reasons == []) == (0.0 < sg_60_60 <= 10.0)


def prop_line_params_domain_rejects_bad_viscosity(viscosity_pa_s: float) -> bool:
    """
    pre: math.isfinite(viscosity_pa_s) and -1.0 <= viscosity_pa_s <= 1.0
    post: __return__
    """
    lp = {
        "diameter_m": 0.25,
        "length_m": 100.0,
        "roughness_m": 4.5e-5,
        "k_fittings": 2.0,
        "delta_z_m": 1.0,
        "delta_p_pa": 10000.0,
        "viscosity_pa_s": viscosity_pa_s,
        "pump_h0_m": 50.0,
        "pump_cp_s2_m5": 100.0,
    }
    return (validate_line_params_domain(lp) == []) == (viscosity_pa_s > 0.0)
