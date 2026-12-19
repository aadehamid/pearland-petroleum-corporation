"""CrossHair symbolic contract checks for pure-Python PPC gates and parsers (ADR-0090).

Keep broad searches alongside finite boundary cases. Formatting arbitrary symbolic
floats and parsing arbitrary strings can exhaust the time limit without a verdict.

Run via:
    PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 \
        --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
        python -m crosshair check --report_all --per_condition_timeout=10 verification.crosshair.check_contracts

Zero counterexamples is not a formal proof; Z3, dReal4, Quint/Apalache, and Hypothesis remain
the primary verification tools under ADR-0050.
"""
from __future__ import annotations

import math

from generators import equations as eq
from lakehouse.delta.reader_as_of import parse_utc_timestamp


def prop_parse_utc_returns_aware_utc(ts: str) -> bool:
    """
    pre: isinstance(ts, str)
    post: __return__
    """
    try:
        dt = parse_utc_timestamp(ts)
    except ValueError:
        return True
    offset = dt.utcoffset()
    return dt.tzinfo is not None and offset is not None and offset.total_seconds() == 0.0


def prop_parse_utc_rejects_submicrosecond_fraction(base_year: int, extra_digit: int) -> bool:
    """
    pre: 2000 <= base_year <= 2099 and 0 <= extra_digit <= 9
    post: __return__
    """
    ts = f"{base_year:04d}-06-15T08:00:00.123456{extra_digit}Z"
    try:
        parse_utc_timestamp(ts)
    except ValueError:
        return True
    return False


def prop_ulsd_sulfur_gate(sulfur_ppmw: float) -> bool:
    """
    post: __return__
    """
    res = eq.evaluate_ulsd_release(sulfur_ppmw, 60.0, 45.0, 45.0, 25.0, -5.0, 0.0)
    if res["disposition"] == "RELEASE":
        return math.isfinite(sulfur_ppmw) and 0.0 <= sulfur_ppmw <= 15.0
    return True


def prop_ulsd_flash_gate(flash_c: float) -> bool:
    """
    post: __return__
    """
    res = eq.evaluate_ulsd_release(10.0, flash_c, 45.0, 45.0, 25.0, -5.0, 0.0)
    if res["disposition"] == "RELEASE":
        return math.isfinite(flash_c) and flash_c >= 52.0
    return True


def prop_ulsd_cetane_number_gate(cetane_number: float) -> bool:
    """
    post: __return__
    """
    res = eq.evaluate_ulsd_release(10.0, 60.0, cetane_number, 45.0, 25.0, -5.0, 0.0)
    if res["disposition"] == "RELEASE":
        return math.isfinite(cetane_number) and cetane_number >= 40.0
    return True


def prop_ulsd_cetane_index_or_aromatics_gate(cetane_index: float, aromatics_vol_pct: float) -> bool:
    """
    post: __return__
    """
    res = eq.evaluate_ulsd_release(10.0, 60.0, 45.0, cetane_index, aromatics_vol_pct, -5.0, 0.0)
    if res["disposition"] == "RELEASE":
        return (
            math.isfinite(cetane_index)
            and cetane_index >= 0.0
            and math.isfinite(aromatics_vol_pct)
            and 0.0 <= aromatics_vol_pct <= 100.0
            and (cetane_index >= 40.0 or aromatics_vol_pct <= 35.0)
        )
    return True


def prop_ulsd_cloud_gate(cloud_c: float, seasonal_cloud_max_c: float) -> bool:
    """
    post: __return__
    """
    res = eq.evaluate_ulsd_release(10.0, 60.0, 45.0, 45.0, 25.0, cloud_c, seasonal_cloud_max_c)
    if res["disposition"] == "RELEASE":
        return math.isfinite(cloud_c) and math.isfinite(seasonal_cloud_max_c) and cloud_c <= seasonal_cloud_max_c
    return True


def prop_bob_sulfur_gate(grade: str, sulfur_ppmw: float) -> bool:
    """
    post: __return__
    """
    res = eq.evaluate_bob_and_e10_release(grade, 88.6, 6.0, 6.4, sulfur_ppmw)
    if res["disposition"] == "RELEASE":
        return grade in ("REGULAR", "PREMIUM") and math.isfinite(sulfur_ppmw) and 0.0 <= sulfur_ppmw <= 80.0
    return True


def prop_blend_sulfur_ppmw_nonnegative_finite(m1: float, m2: float, s1: float, s2: float) -> bool:
    """
    post: __return__
    """
    try:
        out = eq.blend_sulfur_ppmw([m1, m2], [s1, s2])
    except eq.InsufficientInputError:
        return True
    return (
        math.isfinite(m1)
        and math.isfinite(m2)
        and math.isfinite(s1)
        and math.isfinite(s2)
        and m1 >= 0.0
        and m2 >= 0.0
        and max(m1, m2) > 0.0
        and s1 >= 0.0
        and s2 >= 0.0
        and math.isfinite(out)
        and out >= 0.0
    )


def prop_blend_density_ideal_positive_finite(m1: float, m2: float, r1: float, r2: float) -> bool:
    """
    post: __return__
    """
    try:
        out = eq.blend_density_ideal_kg_m3([m1, m2], [r1, r2])
    except eq.InsufficientInputError:
        return True
    return (
        math.isfinite(m1)
        and math.isfinite(m2)
        and math.isfinite(r1)
        and math.isfinite(r2)
        and m1 >= 0.0
        and m2 >= 0.0
        and max(m1, m2) > 0.0
        and r1 > 0.0
        and r2 > 0.0
        and math.isfinite(out)
        and out > 0.0
    )


_EXPECTED_LOT_BASIS = "NET_STD_BBL_60F"


def _lot_release(grade: str, route: str, basis: str = _EXPECTED_LOT_BASIS) -> dict:
    if grade == "CRUDE_FEEDSTOCK":
        treatment = "CRUDE_ASSAY_VERIFIED"
        methods = ("ASTM_D4294", "ASTM_D2892")
    else:
        treatment = "HYDROTREATED"
        methods = ("ASTM_D5453", "ASTM_D613", "ASTM_D93")
    return eq.evaluate_lot_release_eligibility(
        lot_id="LOT-44",
        sample_lot_id="LOT-44",
        sample_id="S2-SMP-2",
        assay_revision=2,
        disposition_lot_id="LOT-44",
        disposition_sample_id="S2-SMP-2",
        disposition_assay_revision=2,
        disposition_id="DISP-S2-2",
        disposition_status="RELEASE",
        branch_id="scn-b-s2",
        disposition_branch_id="scn-b-s2",
        route=route,
        disposition_route=route,
        treatment=treatment,
        disposition_treatment=treatment,
        grade=grade,
        required_methods=methods,
        observed_methods=methods,
        quantity_bbl=500.0,
        basis_denominator=180000.0,
        quantity_basis=basis,
        assay_passed=True,
        spec_gate_passed=True,
        assay_time_utc="2026-06-15T12:00:00Z",
        disposition_time_utc="2026-06-15T12:30:00Z",
        release_time_utc="2026-06-15T13:00:00Z",
        as_of_utc="2026-06-15T13:05:00Z",
    )


def prop_lot_basis_is_exact(basis: str) -> bool:
    """post: __return__"""
    return eq._valid_lot_basis(basis) == (basis == _EXPECTED_LOT_BASIS)


def prop_lot_release_quantity_basis(kilograms: bool) -> bool:
    """post: __return__"""
    basis = "kg" if kilograms else _EXPECTED_LOT_BASIS
    result = _lot_release("ULSD", "TK-301->TERM-01", basis)
    valid = not kilograms
    return (
        result["passed"] == valid
        and result["disposition"] == ("RELEASE" if valid else "QUALITY_HOLD")
        and result["physical_bbl"] == 500.0
        and result["usable_bbl"] == (500.0 if valid else 0.0)
    )


def prop_crude_route_destination(dst: str) -> bool:
    """
    post: __return__
    """
    route = f"TK-101H->{dst}"
    res = _lot_release("CRUDE_FEEDSTOCK", route)
    if res["disposition"] == "RELEASE":
        return not any(ch.isspace() for ch in route) and dst.upper() == "CDU"
    return True


def prop_ulsd_route_destination(dst: str) -> bool:
    """
    post: __return__
    """
    route = f"TK-301->{dst}"
    res = _lot_release("ULSD", route)
    if res["disposition"] == "RELEASE":
        return (
            not any(ch.isspace() for ch in route)
            and dst.upper() in ("TERM-01", "TERM-02", "TERM-03", "FT")
        )
    return True


def prop_lot_release_rejects_bypass_source(bad_source: bool) -> bool:
    """
    post: __return__
    """
    src = "BYPASS" if bad_source else "UNAPPROVED_TK"
    res = _lot_release("ULSD", f"{src}->TERM-01")
    return res["disposition"] == "QUALITY_HOLD"


def prop_timestamp_boundary(extra_digit: bool) -> bool:
    """
    post: __return__
    """
    fraction = "1234567" if extra_digit else "123456"
    try:
        parsed = parse_utc_timestamp("2026-06-15T08:00:00." + fraction + "+02:00")
    except ValueError:
        return extra_digit
    return not extra_digit and parsed.isoformat() == "2026-06-15T06:00:00.123456+00:00"


def prop_ulsd_boundary(high_sulfur: bool, low_flash: bool) -> bool:
    """
    post: __return__
    """
    sulfur = math.nextafter(15.0, math.inf) if high_sulfur else 15.0
    flash = math.nextafter(52.0, 0.0) if low_flash else 52.0
    release = eq.evaluate_ulsd_release(sulfur, flash, 40.0, 40.0, 35.0, 0.0, 0.0)
    return release["disposition"] == ("QUALITY_HOLD" if high_sulfur or low_flash else "RELEASE")


def prop_bob_boundary(premium: bool, high_sulfur: bool) -> bool:
    """
    post: __return__
    """
    sulfur = math.nextafter(80.0, math.inf) if high_sulfur else 80.0
    release = eq.evaluate_bob_and_e10_release("PREMIUM" if premium else "REGULAR", 88.6, 6.0, 6.4, sulfur)
    return release["disposition"] == ("QUALITY_HOLD" if high_sulfur else "RELEASE")


def prop_route_boundary(crude: bool, wrong_service: bool) -> bool:
    """
    post: __return__
    """
    origin = "TK-101H" if crude else "TK-301"
    destination = "CDU" if crude != wrong_service else "TERM-01"
    release = _lot_release("CRUDE_FEEDSTOCK" if crude else "ULSD", origin + "->" + destination)
    return release["disposition"] == ("QUALITY_HOLD" if wrong_service else "RELEASE")


def prop_blend_boundary(density: bool, negative_mass: bool) -> bool:
    """
    post: __return__
    """
    masses = [-1.0 if negative_mass else 0.0, 1.0]
    try:
        if density:
            value = eq.blend_density_ideal_kg_m3(masses, [700.0, 800.0])
            expected = 800.0
        else:
            value = eq.blend_sulfur_ppmw(masses, [10.0, 15.0])
            expected = 15.0
    except eq.InsufficientInputError:
        return negative_mass
    return not negative_mass and value == expected
