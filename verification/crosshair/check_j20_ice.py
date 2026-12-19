"""CrossHair symbolic contract checks for J20 ICE tag exchange crosswalk and verifiers.

Pure-stdlib module (no yaml/pydantic/paho/hashlib imports). Keep preconditions tight so
`crosshair check --per_condition_timeout=10` finishes well under 30 seconds.

Run via:
    PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 \
        --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
        python -m crosshair check --per_condition_timeout=10 verification.crosshair.check_j20_ice
"""
from __future__ import annotations

import math

from ot.j20_ice_crosswalk import (
    NATIVE_UNIT_FAMILIES,
    apply_live_sample_update,
    can_emit_ddata,
    compare_raw_and_severity,
    convert_tag_value,
    next_bd_seq,
    next_sparkplug_seq,
    retain_policy_valid,
)


def prop_seq_wrap_mod256_bounded(seq: int) -> bool:
    """
    pre: 0 <= seq <= 255
    post: __return__
    """
    nxt = next_sparkplug_seq(seq)
    if not (0 <= nxt <= 255):
        return False
    if seq == 254:
        return nxt == 255
    if seq == 255:
        return nxt == 0
    if seq == 0:
        return nxt == 1
    return nxt == seq + 1


def prop_bd_seq_wrap_mod256_bounded(bd_seq: int) -> bool:
    """
    pre: 0 <= bd_seq <= 255
    post: __return__
    """
    nxt = next_bd_seq(bd_seq)
    if not (0 <= nxt <= 255):
        return False
    if bd_seq == 255:
        return nxt == 0
    return nxt == bd_seq + 1


def prop_ddata_requires_prior_dbirth_and_online(online: bool, birthed: bool) -> bool:
    """
    post: __return__
    """
    allowed = can_emit_ddata(online, birthed)
    return allowed == (online and birthed)


def prop_retain_policy_separates_sparkplug_and_uns(is_sparkplug: bool, retain: bool) -> bool:
    """
    post: __return__
    """
    ok = retain_policy_valid(is_sparkplug, retain)
    if is_sparkplug:
        return ok == (not retain)
    return ok == retain


def prop_raw_code_loss_distinguished_from_severity(code_selector: int) -> bool:
    """
    pre: 0 <= code_selector <= 3
    post: __return__
    """
    subcodes = ("0x80010000", "0x80020000", "0x80050000", "0x800a0000")
    alt_bad = subcodes[code_selector]
    ref = [(0.0, 100.0, "0x00000000"), (60.0, 100.0, "0x80000000"), (120.0, 100.0, "0x00000000")]
    obs = [(0.0, 100.0, "0x00000000"), (60.0, 100.0, alt_bad), (120.0, 100.0, "0x00000000")]
    cmp_res = compare_raw_and_severity(ref, obs)
    return (
        cmp_res["raw_quality_mismatch_count"] == 1
        and cmp_res["severity_quality_mismatch_count"] == 0
        and cmp_res["raw_subcode_loss_detected"]
    )


def prop_historical_never_overwrites_latest_live(live_val: float, hist_val: float) -> bool:
    """
    pre: math.isfinite(live_val) and math.isfinite(hist_val) and -1e6 <= live_val <= 1e6 and -1e6 <= hist_val <= 1e6
    post: __return__
    """
    kept = apply_live_sample_update(live_val, hist_val, is_historical=True)
    replaced = apply_live_sample_update(live_val, hist_val, is_historical=False)
    return kept == live_val and replaced == hist_val


def prop_unit_conversion_monotonic_non_decreasing(a: float, b: float, unit_idx: int) -> bool:
    """
    pre: 0 <= unit_idx <= 6 and math.isfinite(a) and math.isfinite(b) and -1e6 <= a <= 1e6 and -1e6 <= b <= 1e6 and a < b
    post: __return__
    """
    factor = NATIVE_UNIT_FAMILIES[unit_idx][3]
    ca = convert_tag_value(a, factor)
    cb = convert_tag_value(b, factor)
    return math.isfinite(ca) and math.isfinite(cb) and ca <= cb
