"""CrossHair symbolic contract checks for J36 empirical-readiness gates (Issue #154).

Each property isolates one or two symbolic arguments so CrossHair confirms every
postcondition within `--per_condition_timeout=10` without vacuous exception handlers.

Run via:
    PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 \
        --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
        python -m crosshair check --report_all --per_condition_timeout=10 \
        verification.crosshair.check_j36_readiness

Zero counterexamples is not a formal proof; Z3, dReal4, Quint/Apalache, and Hypothesis remain
the primary verification tools under ADR-0050.
"""
from __future__ import annotations

import math

from evaluations.j36_empirical_readiness import (
    PO12A_GAS_EXCEPTION_HIGH_WT_PCT,
    PO12A_GAS_EXCEPTION_LOW_WT_PCT,
    PO12A_GAS_NOMINAL_HIGH_WT_PCT,
    PO12A_GAS_NOMINAL_LOW_WT_PCT,
    PO12A_HIGH_SEVERITY_FCC_CAT_TO_OIL,
    PO12A_HIGH_SEVERITY_FCC_T_RXR_C,
    PO12A_HIGH_SEVERITY_MODE,
    PO12A_TOTAL_CRUDE_BBL_PER_DAY,
    check_formal_e7_eligibility,
    check_po12a_denominator,
    check_po12a_gas_yield_envelope,
    validate_d03_cut_record,
    validate_d09_claim,
)

_NOMINAL_MODE = "train_nominal_design_blend"


def prop_v25_denominator_exact(denom: float) -> bool:
    """
    post: __return__
    """
    try:
        ok = check_po12a_denominator(denom)
    except ValueError:
        return (not math.isfinite(denom)) or denom <= 0.0
    return math.isfinite(denom) and denom > 0.0 and ok == (denom == PO12A_TOTAL_CRUDE_BBL_PER_DAY)


def prop_v25_gas_exception_scope(is_hi_sev_mode: bool, gas_wt_pct: float) -> bool:
    """
    post: __return__
    """
    mode = PO12A_HIGH_SEVERITY_MODE if is_hi_sev_mode else _NOMINAL_MODE
    temp_c = PO12A_HIGH_SEVERITY_FCC_T_RXR_C if is_hi_sev_mode else 525.0
    cto = PO12A_HIGH_SEVERITY_FCC_CAT_TO_OIL if is_hi_sev_mode else 6.5
    try:
        ok = check_po12a_gas_yield_envelope(mode, temp_c, cto, gas_wt_pct)
    except ValueError:
        return (not math.isfinite(gas_wt_pct)) or gas_wt_pct < 0.0 or gas_wt_pct > 100.0
    if not math.isfinite(gas_wt_pct) or gas_wt_pct < 0.0 or gas_wt_pct > 100.0:
        return False
    if is_hi_sev_mode:
        return ok == (PO12A_GAS_EXCEPTION_LOW_WT_PCT <= gas_wt_pct <= PO12A_GAS_EXCEPTION_HIGH_WT_PCT)
    return ok == (PO12A_GAS_NOMINAL_LOW_WT_PCT <= gas_wt_pct <= PO12A_GAS_NOMINAL_HIGH_WT_PCT)


def prop_v25_formal_e7_gate(is_public_archive: bool, reviewer_count: int) -> bool:
    """
    post: __return__
    """
    try:
        res = check_formal_e7_eligibility(
            source_archive_public=is_public_archive,
            labelled_normal_operation=True,
            reviewer_count=reviewer_count,
            author_overlap=False,
            bucket_name="pearland-petroleum-hidden",
            key_prefix="evaluation/hidden/formal_e7/",
            has_secret_or_seed_marker=False,
        )
    except ValueError:
        return reviewer_count < 0 or abs(reviewer_count) > (1 << 53)
    if reviewer_count < 0 or abs(reviewer_count) > (1 << 53):
        return False
    expected = (not is_public_archive) and (reviewer_count >= 3)
    return res["formal_e7_eligible"] == expected


def prop_d09_claim_label_closed(label: str) -> bool:
    """
    post: __return__
    """
    claim = {
        "label": label,
        "reviewer_id": "ENG-EXT-01",
        "reviewer_kind": "independent_process_engineer",
        "reviewed_at_utc": "2026-12-19T00:00:00Z",
        "author_overlap": False,
        "grants_formal_e7": False,
    }
    expected = (
        label == "supported"
        or label == "contradicted"
        or label == "stale"
        or label == "unknown"
    )
    return validate_d09_claim(claim) == expected


def prop_v25_gas_exception_boundary(hi_sev: bool, above_band: bool) -> bool:
    """
    post: __return__
    """
    if hi_sev:
        edge = PO12A_GAS_EXCEPTION_HIGH_WT_PCT
        gas = math.nextafter(edge, math.inf) if above_band else edge
        ok = check_po12a_gas_yield_envelope(
            PO12A_HIGH_SEVERITY_MODE,
            PO12A_HIGH_SEVERITY_FCC_T_RXR_C,
            PO12A_HIGH_SEVERITY_FCC_CAT_TO_OIL,
            gas,
        )
        return ok == (not above_band)
    edge = PO12A_GAS_NOMINAL_HIGH_WT_PCT
    gas = math.nextafter(edge, math.inf) if above_band else edge
    ok = check_po12a_gas_yield_envelope(_NOMINAL_MODE, 525.0, 6.5, gas)
    return ok == (not above_band)


def prop_v25_gas_exception_requires_exact_severity(temp_match: bool, cto_match: bool) -> bool:
    """
    post: __return__
    """
    temp_c = PO12A_HIGH_SEVERITY_FCC_T_RXR_C if temp_match else 525.0
    cto = PO12A_HIGH_SEVERITY_FCC_CAT_TO_OIL if cto_match else 6.5
    ok = check_po12a_gas_yield_envelope(PO12A_HIGH_SEVERITY_MODE, temp_c, cto, 22.09)
    return ok == (temp_match and cto_match)


def prop_d09_grants_formal_e7_requires_supported(label: str) -> bool:
    """
    post: __return__
    """
    claim = {
        "label": label,
        "reviewer_id": "ENG-EXT-01",
        "reviewer_kind": "independent_process_engineer",
        "reviewed_at_utc": "2026-12-19T00:00:00Z",
        "author_overlap": False,
        "grants_formal_e7": True,
        "private_rights_cleared_normal_op_ref": True,
        "source_archive_public": False,
        "reviewer_count": 3,
    }
    return validate_d09_claim(claim) == (label == "supported")


def prop_d09_grants_formal_e7_requires_human_reviewer(reviewer_kind: str) -> bool:
    """
    post: __return__
    """
    claim = {
        "label": "supported",
        "reviewer_id": "ENG-EXT-01",
        "reviewer_kind": reviewer_kind,
        "reviewed_at_utc": "2026-12-19T00:00:00Z",
        "author_overlap": False,
        "grants_formal_e7": True,
        "private_rights_cleared_normal_op_ref": True,
        "source_archive_public": False,
        "reviewer_count": 3,
    }
    expected = (
        reviewer_kind == "human_process_engineer"
        or reviewer_kind == "independent_human_process_engineer"
        or reviewer_kind == "independent_process_engineer"
        or reviewer_kind == "human_panel_reviewer"
    )
    return validate_d09_claim(claim) == expected


def prop_d03_cut_label_550_fbp_case_insensitive(is_lower: bool, cov_h_estimated: bool) -> bool:
    """
    post: __return__
    """
    rec = {
        "cut_label": " 550-fbp " if is_lower else "550-FBP",
        "native_boiling_interval": {"start_c": "550", "end_c": "FBP"},
        "mass_yield": 30.46,
        "s_n_h_coverage": {
            "S": "OBSERVED",
            "N": "OBSERVED",
            "H": "ESTIMATED" if cov_h_estimated else "OBSERVED",
        },
        "method_and_basis": "ASTM D2892 / wt%",
        "reporting_limit": "0.001 wt%",
        "uncertainty": "0.05 wt%",
        "receipt_times": {"received_at_utc": "2026-12-02T00:00:00Z"},
        "custody": "Lab-Chain-001",
        "retest_reason": "NONE",
        "explicit_missingness": {"null_codes": {}},
        "oxygen_provenance": "ESTIMATED",
        "vr_hydrogen_provenance": "ESTIMATED",
    }
    res = validate_d03_cut_record(rec)
    return res["complete"] == cov_h_estimated
