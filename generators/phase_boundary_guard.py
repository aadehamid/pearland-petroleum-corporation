#!/usr/bin/env python3
"""Phase-boundary detection and guarded thermodynamic evaluation (PPC issue #142, J22).

Pure-Python stdlib-only top-level module (ADR-0090). Optional runtime helpers lazy-import
`generators.wm3_plantwide_aging`, `evaluations.wm3_acceptance_checks`, and
`verification.dreal4.verify_po18_dreal4` only when called.

Covers:
1. PO-18 proof-box domain validation, binary Rachford-Rice endpoint classification,
   strictly bracketed root solving (V20), and committed `po18_dreal4_verification_evidence.json`
   pin verification with dynamic Docker/dReal4 live-status detection.
2. Peng-Robinson (PR) cell phase-straddle detection, fail-closed guarded lookup/fallback
   evaluation (never silently extrapolating), live corner/edge/center audit vs `flash_exact` (V21),
   and exact `1/SG` 60 F specific-volume mixing with minute-180 SGC C/H/S/N/O replay.
"""
from __future__ import annotations

import bisect
import hashlib
import json
import math
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
PO18_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "po18_dreal4_verification_evidence.json"
WM3_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "wm3_plantwide_validation_evidence.json"

MAX_SAFE_INT: int = 1 << 53
M3_PER_BBL: float = 0.158987294928
WATER_DENSITY_60F_KG_M3: float = 999.016
ELEMENTS_CHSNO: tuple[str, ...] = ("mass", "C", "H", "S", "N", "O")

PO18_PROOF_BOX: dict[str, tuple[float, float]] = {
    "t_rxr_c": (480.0, 560.0),
    "t_reg_c": (650.0, 760.0),
    "c_rc": (0.0002, 0.0050),
    "cto": (3.0, 12.0),
    "w_ccr": (0.010, 0.050),
}

RR_DOMAIN: dict[str, tuple[float, float]] = {
    "z1": (0.05, 0.95),
    "k1": (1.2, 20.0),
    "k2": (0.05, 0.85),
}

C8_LIMITS: dict[str, float] = {
    "max_vf_abs_error": 0.05,
    "max_enthalpy_span_error": 0.01,
    "median_density_rel_error": 0.01,
    "p95_density_rel_error": 0.06,
    "max_density_rel_error_at_bubble_knee": 0.35,
}

DEFAULT_T_MIN_K: float = 360.0
DEFAULT_T_MAX_K: float = 640.0
DEFAULT_P_MIN_PA: float = 1.0e5
DEFAULT_P_MAX_PA: float = 25.0e5
NEAR_BOUNDARY_VF_MARGIN: float = 0.05


def require_finite_real(value: Any, name: str = "value") -> float:
    """Validate a strict finite real number.

    Rejects `bool`, non-numeric values, integers with `abs(value) > (1 << 53)`,
    `NaN`, and `Inf`.
    """
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a real number, not bool")
    if not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be int or float, got {type(value).__name__}")
    if isinstance(value, int) and abs(value) > MAX_SAFE_INT:
        raise ValueError(f"{name} integer magnitude exceeds IEEE-754 exact range (2**53)")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{name} must be finite")
    return out


def _nan_propagating_max(values: Sequence[float]) -> float:
    """Return the maximum of `values`, propagating any NaN immediately."""
    if not values:
        raise ValueError("Cannot compute max of empty sequence")
    best = values[0]
    if math.isnan(best):
        return float("nan")
    for item in values[1:]:
        if math.isnan(item):
            return float("nan")
        if item > best:
            best = item
    return best


def _nan_propagating_min(values: Sequence[float]) -> float:
    """Return the minimum of `values`, propagating any NaN immediately."""
    if not values:
        raise ValueError("Cannot compute min of empty sequence")
    best = values[0]
    if math.isnan(best):
        return float("nan")
    for item in values[1:]:
        if math.isnan(item):
            return float("nan")
        if item < best:
            best = item
    return best


def _rejected_sample(
    input_data: Mapping[str, Any],
    residual: float | None,
    reason: str,
) -> dict[str, Any]:
    return {
        "input": dict(input_data),
        "residual": residual,
        "reason": reason,
    }


def _safe_raw_input(value: Any) -> Any:
    """Keep rejected-sample inputs JSON-friendly even for huge integers or non-finite floats."""
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, float):
        if math.isnan(value):
            return "nan"
        if math.isinf(value):
            return "inf" if value > 0.0 else "-inf"
        return value
    if isinstance(value, int):
        return value if abs(value) <= MAX_SAFE_INT else str(value)
    return repr(value)


def _rr_eval(v: float, z1: float, k1: float, k2: float) -> tuple[float, float, float, float]:
    """Return `(f(v), df/dv(v), d1, d2)` for binary Rachford-Rice."""
    z2 = 1.0 - z1
    dk1 = k1 - 1.0
    dk2 = k2 - 1.0
    d1 = 1.0 + v * dk1
    d2 = 1.0 + v * dk2
    f_val = (z1 * dk1) / d1 + (z2 * dk2) / d2
    df_dv = -(z1 * dk1 * dk1) / (d1 * d1) - (z2 * dk2 * dk2) / (d2 * d2)
    return f_val, df_dv, d1, d2


# ---------------------------------------------------------------------------
# 1. PO-18 Proof-Box Domain, Binary Rachford-Rice (V20), and Committed Pins
# ---------------------------------------------------------------------------


def check_po18_proof_box(
    t_rxr_c: float,
    t_reg_c: float,
    c_rc: float,
    cto: float,
    w_ccr: float,
) -> dict[str, Any]:
    """Check whether an FCC state point lies inside the PO-18 dReal4 proof box."""
    raw_inputs = {
        "t_rxr_c": t_rxr_c,
        "t_reg_c": t_reg_c,
        "c_rc": c_rc,
        "cto": cto,
        "w_ccr": w_ccr,
    }
    domain_mask: dict[str, bool] = {}
    rejected: list[dict[str, Any]] = []
    residuals: list[float] = []

    for name, (lo, hi) in PO18_PROOF_BOX.items():
        raw = raw_inputs[name]
        try:
            val = require_finite_real(raw, name)
        except ValueError as exc:
            domain_mask[name] = False
            residuals.append(float("nan"))
            rejected.append(
                _rejected_sample(
                    {"parameter": name, "value": _safe_raw_input(raw), "bounds": [lo, hi]},
                    None,
                    str(exc),
                )
            )
            continue

        if val < lo:
            res = lo - val
            domain_mask[name] = False
            residuals.append(res)
            rejected.append(
                _rejected_sample(
                    {"parameter": name, "value": val, "bounds": [lo, hi]},
                    res,
                    f"{name} below PO-18 proof-box lower bound",
                )
            )
        elif val > hi:
            res = val - hi
            domain_mask[name] = False
            residuals.append(res)
            rejected.append(
                _rejected_sample(
                    {"parameter": name, "value": val, "bounds": [lo, hi]},
                    res,
                    f"{name} above PO-18 proof-box upper bound",
                )
            )
        else:
            domain_mask[name] = True
            residuals.append(0.0)

    max_residual = _nan_propagating_max(residuals)
    return {
        "in_domain": all(domain_mask.values()),
        "domain_mask": domain_mask,
        "rejected_samples": rejected,
        "max_boundary_residual": max_residual,
        "proof_box": {k: [lo, hi] for k, (lo, hi) in PO18_PROOF_BOX.items()},
        "provenance_class": "DERIVED",
    }


def classify_rachford_rice_state(
    z1: float,
    k1: float,
    k2: float,
    *,
    tol: float = 1e-12,
) -> dict[str, Any]:
    """Classify a binary Rachford-Rice feed into mutually exclusive phase states."""
    tol_f = require_finite_real(tol, "tol")
    if not (0.0 <= tol_f <= 1e-3):
        raise ValueError(f"tol must be in [0.0, 1e-3], got {tol_f}")

    raw_in = {"z1": _safe_raw_input(z1), "k1": _safe_raw_input(k1), "k2": _safe_raw_input(k2), "tol": tol_f}
    rejected: list[dict[str, Any]] = []
    parsed: dict[str, float] = {}

    for name, raw in (("z1", z1), ("k1", k1), ("k2", k2)):
        try:
            parsed[name] = require_finite_real(raw, name)
        except ValueError as exc:
            rejected.append(_rejected_sample({"parameter": name, "value": _safe_raw_input(raw)}, None, str(exc)))

    if rejected:
        return {
            "state": "out_of_domain",
            "f0": None,
            "f1": None,
            "df0": None,
            "df1": None,
            "bracket": None,
            "input_domain": {"values": raw_in, "in_po18_box": False, "bounds": {k: list(v) for k, v in RR_DOMAIN.items()}},
            "rejected_samples": rejected,
            "basis": "binary_rachford_rice_po18_box",
            "provenance_class": "DERIVED",
        }

    z1_f, k1_f, k2_f = parsed["z1"], parsed["k1"], parsed["k2"]

    if k1_f <= 0.0 or k2_f <= 0.0 or not (k1_f > 1.0 > k2_f):
        violations: list[float] = []
        if k1_f <= 1.0:
            violations.append(1.0 - k1_f)
        if k2_f <= 0.0:
            violations.append(-k2_f)
        if k2_f >= 1.0:
            violations.append(k2_f - 1.0)
        residual = _nan_propagating_max(violations)
        return {
            "state": "unbracketed_invalid",
            "f0": None,
            "f1": None,
            "df0": None,
            "df1": None,
            "bracket": None,
            "input_domain": {"values": raw_in, "in_po18_box": False, "bounds": {k: list(v) for k, v in RR_DOMAIN.items()}},
            "rejected_samples": [
                _rejected_sample(raw_in, residual, "Binary K-values must satisfy K1 > 1 > K2 > 0")
            ],
            "basis": "binary_rachford_rice_po18_box",
            "provenance_class": "DERIVED",
        }

    for name, val in (("z1", z1_f), ("k1", k1_f), ("k2", k2_f)):
        lo, hi = RR_DOMAIN[name]
        if val < lo:
            rejected.append(
                _rejected_sample({"parameter": name, "value": val, "bounds": [lo, hi]}, lo - val, f"{name} below PO-18 box")
            )
        elif val > hi:
            rejected.append(
                _rejected_sample({"parameter": name, "value": val, "bounds": [lo, hi]}, val - hi, f"{name} above PO-18 box")
            )

    if rejected:
        return {
            "state": "out_of_domain",
            "f0": None,
            "f1": None,
            "df0": None,
            "df1": None,
            "bracket": None,
            "input_domain": {"values": raw_in, "in_po18_box": False, "bounds": {k: list(v) for k, v in RR_DOMAIN.items()}},
            "rejected_samples": rejected,
            "basis": "binary_rachford_rice_po18_box",
            "provenance_class": "DERIVED",
        }

    f0, df0, d1_0, d2_0 = _rr_eval(0.0, z1_f, k1_f, k2_f)
    f1, df1, d1_1, d2_1 = _rr_eval(1.0, z1_f, k1_f, k2_f)
    if not all(math.isfinite(x) for x in (f0, f1, df0, df1)) or d1_0 <= 0.0 or d2_0 <= 0.0 or d1_1 <= 0.0 or d2_1 <= 0.0 or df0 >= 0.0 or df1 >= 0.0:
        return {
            "state": "unbracketed_invalid",
            "f0": f0,
            "f1": f1,
            "df0": df0,
            "df1": df1,
            "bracket": None,
            "input_domain": {"values": raw_in, "in_po18_box": True, "bounds": {k: list(v) for k, v in RR_DOMAIN.items()}},
            "rejected_samples": [
                _rejected_sample(raw_in, None, "Non-positive denominator or non-negative derivative on [0, 1]")
            ],
            "basis": "binary_rachford_rice_po18_box",
            "provenance_class": "DERIVED",
        }

    if f0 < -tol_f:
        state = "subcooled_liquid"
        bracket: list[float] | None = None
    elif abs(f0) <= tol_f:
        state = "bubble_endpoint"
        bracket = [0.0, 0.0]
    elif f1 > tol_f:
        state = "superheated_vapor"
        bracket = None
    elif abs(f1) <= tol_f:
        state = "dew_endpoint"
        bracket = [1.0, 1.0]
    elif f0 > tol_f and f1 < -tol_f:
        state = "bracketed_two_phase"
        bracket = [0.0, 1.0]
    else:
        state = "unbracketed_invalid"
        bracket = None
        rejected.append(
            _rejected_sample(raw_in, _nan_propagating_max([abs(f0), abs(f1)]), f"Unbracketed endpoints: f(0)={f0}, f(1)={f1}")
        )

    return {
        "state": state,
        "f0": f0,
        "f1": f1,
        "df0": df0,
        "df1": df1,
        "bracket": bracket,
        "input_domain": {"values": raw_in, "in_po18_box": True, "bounds": {k: list(v) for k, v in RR_DOMAIN.items()}},
        "rejected_samples": rejected,
        "basis": "binary_rachford_rice_po18_box",
        "provenance_class": "DERIVED",
    }


def solve_rachford_rice_bracketed(
    z1: float,
    k1: float,
    k2: float,
    *,
    tol: float = 1e-12,
    max_iter: int = 100,
) -> dict[str, Any]:
    """Solve binary Rachford-Rice only when strictly bracketed on `[0, 1]`."""
    if isinstance(max_iter, bool) or not isinstance(max_iter, int) or max_iter < 1:
        raise ValueError(f"max_iter must be a positive int, got {max_iter!r}")
    cls = classify_rachford_rice_state(z1, k1, k2, tol=tol)
    state = cls["state"]
    if state in ("out_of_domain", "unbracketed_invalid"):
        reason = cls["rejected_samples"][0]["reason"] if cls["rejected_samples"] else state
        raise ValueError(f"Cannot solve Rachford-Rice ({state}): {reason}")

    z1_f = float(z1)
    k1_f = float(k1)
    k2_f = float(k2)
    if state in ("subcooled_liquid", "bubble_endpoint"):
        f_res, df_dv, _, _ = _rr_eval(0.0, z1_f, k1_f, k2_f)
        return {
            "vapor_fraction": 0.0,
            "f_residual": f_res,
            "df_dv": df_dv,
            "phase": state,
            "bracket": cls["bracket"],
            "input_domain": cls["input_domain"],
            "basis": "binary_rachford_rice_endpoint_clamped",
            "iterations": 0,
            "provenance_class": "DERIVED",
        }
    if state in ("superheated_vapor", "dew_endpoint"):
        f_res, df_dv, _, _ = _rr_eval(1.0, z1_f, k1_f, k2_f)
        return {
            "vapor_fraction": 1.0,
            "f_residual": f_res,
            "df_dv": df_dv,
            "phase": state,
            "bracket": cls["bracket"],
            "input_domain": cls["input_domain"],
            "basis": "binary_rachford_rice_endpoint_clamped",
            "iterations": 0,
            "provenance_class": "DERIVED",
        }

    # Strict interior bracket required before claiming an interior root.
    f0 = float(cls["f0"])
    f1 = float(cls["f1"])
    if not (f0 > 0.0 > f1):
        raise ValueError(f"Interior root requires strict bracket f(0) > 0 > f(1); got f(0)={f0}, f(1)={f1}")

    lo, hi = 0.0, 1.0
    v = 0.5
    f_val, df_dv, d1, d2 = _rr_eval(v, z1_f, k1_f, k2_f)
    iters = 0
    converged = False
    for iters in range(1, max_iter + 1):
        if d1 <= 0.0 or d2 <= 0.0 or df_dv >= 0.0 or not math.isfinite(f_val):
            raise ValueError(f"Rachford-Rice monotonicity/positivity lost at V={v}")
        if abs(f_val) <= tol:
            converged = True
            break
        if (hi - lo) <= 1e-15:
            raise ValueError(
                f"Rachford-Rice bracket collapsed before meeting tol={tol}: "
                f"f_residual={f_val}, bracket=[{lo}, {hi}]"
            )
        if f_val > 0.0:
            lo = v
        else:
            hi = v
        newton = v - f_val / df_dv
        v = newton if (lo < newton < hi) else 0.5 * (lo + hi)
        f_val, df_dv, d1, d2 = _rr_eval(v, z1_f, k1_f, k2_f)

    if not converged:
        raise ValueError(
            f"Rachford-Rice failed to converge within max_iter={max_iter}: "
            f"f_residual={f_val}, bracket=[{lo}, {hi}]"
        )

    return {
        "vapor_fraction": v,
        "f_residual": f_val,
        "df_dv": df_dv,
        "phase": "bracketed_two_phase",
        "bracket": [lo, hi],
        "input_domain": cls["input_domain"],
        "basis": "binary_rachford_rice_safeguarded_newton_bisection",
        "iterations": iters,
        "provenance_class": "DERIVED",
    }


PO18_PINNED_QUERY_VERDICTS: dict[str, str] = {
    "arrhenius_positivity_and_monotonicity": "unsat",
    "mutant_sign_flipped_activation_energy": "delta-sat",
    "production_reaction_extent_and_lump_simplex": "unsat",
    "rachford_rice_flash_uniqueness": "unsat",
    "simplex_face_invariance_4lump_ode": "unsat",
}

PO18_PINNED_QUERY_SHA256: dict[str, str] = {
    "arrhenius_positivity_and_monotonicity": "c0fd93fa7e0ee1f69eb8b1eb0e2cd7ddcee547795aebe5772d1cc64cc390830f",
    "mutant_sign_flipped_activation_energy": "6ba451079bb892fafb1c23deb6852ec9e4ce5db75153e13833f5b2f2fe0c794a",
    "production_reaction_extent_and_lump_simplex": "39f90f018c4cf973b245210f416c2c210f45eff009b89bdc3ab53195a6046073",
    "rachford_rice_flash_uniqueness": "983079a472a25075f5567897565ae5e3cab7afc68ddd060fcfb8e6d1555a4d0e",
    "simplex_face_invariance_4lump_ode": "5bf2d585071590d26a58a24c24573920f5c982dae4271816af975bbf2e36ca6c",
}


PO18_PINNED_SOLVER_IMAGE_DIGEST: str = (
    "dreal/dreal4@sha256:6ec1d55b0eb5262dc9efb9f20e910ef997cee308ecad9d32a9a98ee0098b57d4"
)
PO18_PINNED_SOLVER_VERSION: str = "dReal v4.21.06.1 (Release Build)"


def _detect_dreal4_live_status() -> str:
    """Detect whether Docker is installed and running without pulling images or executing dReal4."""
    if shutil.which("docker") is None:
        return "NOT_RUN_DOCKER_NOT_INSTALLED"
    try:
        proc = subprocess.run(
            ["docker", "info"],
            capture_output=True,
            text=True,
            check=False,
            timeout=3,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return "NOT_RUN_DOCKER_DAEMON_STOPPED"
    if proc.returncode != 0:
        return "NOT_RUN_DOCKER_DAEMON_STOPPED"
    return "NOT_RUN_DOCKER_AVAILABLE_SKIPPED"


def verify_po18_committed_evidence(
    evidence_path: Path = PO18_EVIDENCE_PATH,
    *,
    docker_status: str | None = None,
) -> dict[str, Any]:
    """Verify committed PO-18 dReal4 evidence pins without pulling or running Docker.

    When `casadi` is available, regenerates all 5 SMT-LIB2 queries via
    `verification.dreal4.verify_po18_dreal4.build_po18_smt2_queries()` for byte-exact
    SHA-256 checking. When `casadi` is absent (for example in the WM-3 env), verifies
    all 5 checks against `PO18_PINNED_QUERY_SHA256` and `PO18_PINNED_QUERY_VERDICTS`.
    """
    live_status = docker_status if docker_status is not None else _detect_dreal4_live_status()
    errors: list[str] = []
    if not evidence_path.exists():
        return {
            "passed": False,
            "errors": [f"Missing evidence file: {evidence_path}"],
            "dreal4_live_status": live_status,
            "provenance_class": "DERIVED",
        }

    ev = json.loads(evidence_path.read_text(encoding="utf-8"))
    digest_obj = {k: v for k, v in ev.items() if k != "evidence_digest_sha256"}
    recomputed = hashlib.sha256(
        json.dumps(digest_obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    if ev.get("evidence_digest_sha256") != recomputed:
        errors.append("evidence_digest_sha256 mismatch")

    if ev.get("po_id") != "PO-18":
        errors.append(f"Unexpected po_id: {ev.get('po_id')!r}")
    if ev.get("all_checks_passed") is not True:
        errors.append("all_checks_passed is not True")
    if ev.get("po18_register_status") != "accepted with conditions":
        errors.append(f"Expected 'accepted with conditions', got {ev.get('po18_register_status')!r}")
    if ev.get("solver_image_digest") != PO18_PINNED_SOLVER_IMAGE_DIGEST:
        errors.append(
            f"solver_image_digest mismatch: got {ev.get('solver_image_digest')!r}, "
            f"expected {PO18_PINNED_SOLVER_IMAGE_DIGEST!r}"
        )
    if ev.get("solver_version") != PO18_PINNED_SOLVER_VERSION:
        errors.append(
            f"solver_version mismatch: got {ev.get('solver_version')!r}, "
            f"expected {PO18_PINNED_SOLVER_VERSION!r}"
        )

    delta = ev.get("precision_delta")
    try:
        delta_f = require_finite_real(delta, "precision_delta")
        if not (0.0 < delta_f <= 1e-3):
            errors.append(f"precision_delta={delta_f} outside (0, 1e-3]")
    except ValueError as exc:
        delta_f = float("nan")
        errors.append(str(exc))

    try:
        from verification.dreal4.verify_po18_dreal4 import build_po18_smt2_queries

        live_queries = build_po18_smt2_queries()
        expected_specs = {
            name: (
                str(spec["expected"]),
                hashlib.sha256(str(spec["smt2"]).encode("utf-8")).hexdigest(),
            )
            for name, spec in live_queries.items()
        }
        query_sha256_mode = "live_builder"
    except ModuleNotFoundError as exc:
        if exc.name != "casadi":
            raise
        expected_specs = {
            name: (PO18_PINNED_QUERY_VERDICTS[name], PO18_PINNED_QUERY_SHA256[name])
            for name in PO18_PINNED_QUERY_VERDICTS
        }
        query_sha256_mode = "pinned_sha256_no_casadi"

    checks = ev.get("checks", {})
    if set(checks.keys()) != set(expected_specs.keys()):
        errors.append("PO-18 check keys differ from expected PO-18 query set")

    unsat_count = 0
    delta_sat_count = 0
    query_sha256_verified = True
    for name, (expected_verdict, expected_sha) in expected_specs.items():
        row = checks.get(name, {})
        if row.get("smt2_sha256") != expected_sha:
            query_sha256_verified = False
            errors.append(f"SMT-LIB2 SHA-256 mismatch for {name}")
        exit_code = row.get("exit_code")
        if isinstance(exit_code, bool) or exit_code != 0:
            errors.append(f"Check {name} exit_code mismatch: got {exit_code!r}, expected 0")
        verdict = row.get("actual_verdict")
        if verdict == "unsat":
            unsat_count += 1
        elif verdict == "delta-sat":
            delta_sat_count += 1
        if verdict != expected_verdict or row.get("passed") is not True:
            errors.append(f"Check {name} verdict mismatch: got {verdict!r}, expected {expected_verdict!r}")

    if unsat_count != 4 or delta_sat_count != 1:
        errors.append(f"Expected 4 unsat + 1 delta-sat, got {unsat_count} unsat + {delta_sat_count} delta-sat")

    scope_note = str(ev.get("scope_notes", {}).get("flash_scope_and_owner_gate", ""))
    trayed_note_present = (
        "accepted with conditions" in scope_note.lower()
        and "trayed fcc flash" in scope_note.lower()
        and "re-verify" in scope_note.lower()
    )
    if not trayed_note_present:
        errors.append("Missing trayed-model re-verification 'accepted with conditions' scope note")

    return {
        "passed": len(errors) == 0,
        "errors": errors,
        "unsat_count": unsat_count,
        "delta_sat_count": delta_sat_count,
        "precision_delta": delta_f,
        "po18_register_status": ev.get("po18_register_status"),
        "solver_image_digest": ev.get("solver_image_digest"),
        "solver_version": ev.get("solver_version"),
        "evidence_digest_sha256": ev.get("evidence_digest_sha256"),
        "query_sha256_verified": query_sha256_verified,
        "query_sha256_mode": query_sha256_mode,
        "trayed_model_reverify_note_present": trayed_note_present,
        "dreal4_live_status": live_status,
        "provenance_class": "DERIVED",
    }


# ---------------------------------------------------------------------------
# 2. PR Cell Phase-Straddle Detection, Guarded Evaluator & Audit (V21)
# ---------------------------------------------------------------------------


def classify_cell_phase_boundary(
    corner_vfs: Sequence[float],
    *,
    ep_tol: float = 1e-9,
) -> dict[str, Any]:
    """Classify a table cell from its corner vapor fractions and flag phase crossings."""
    tol_f = require_finite_real(ep_tol, "ep_tol")
    if not (0.0 <= tol_f < 0.5):
        raise ValueError(f"ep_tol must be in [0.0, 0.5), got {tol_f}")
    if not isinstance(corner_vfs, (list, tuple)) or not corner_vfs:
        raise ValueError("corner_vfs must be a non-empty list or tuple")

    vals: list[float] = []
    for idx, raw in enumerate(corner_vfs):
        v = require_finite_real(raw, f"corner_vfs[{idx}]")
        if not (0.0 <= v <= 1.0):
            raise ValueError(f"corner_vfs[{idx}]={v} outside [0.0, 1.0]")
        vals.append(v)

    vf_min = _nan_propagating_min(vals)
    vf_max = _nan_propagating_max(vals)

    has_liq = any(v <= tol_f for v in vals)
    has_vap = any(v >= 1.0 - tol_f for v in vals)
    has_two = any(tol_f < v < 1.0 - tol_f for v in vals)

    if has_liq and not has_two and not has_vap:
        phase_class = "pure_liquid"
        crosses_phase = False
    elif has_vap and not has_two and not has_liq:
        phase_class = "pure_vapor"
        crosses_phase = False
    elif has_two and not has_liq and not has_vap:
        phase_class = "two_phase_interior"
        crosses_phase = False
    elif has_liq and has_vap:
        phase_class = "straddles_phase_change"
        crosses_phase = True
    elif has_liq and has_two:
        phase_class = "crosses_bubble"
        crosses_phase = True
    else:
        phase_class = "crosses_dew"
        crosses_phase = True

    return {
        "phase_class": phase_class,
        "crosses_phase": crosses_phase,
        "vf_min": vf_min,
        "vf_max": vf_max,
        "corner_count": len(vals),
        "ep_tol": tol_f,
        "has_liquid_corner": has_liq,
        "has_two_phase_corner": has_two,
        "has_vapor_corner": has_vap,
        "basis": "pr_cell_corner_vf_classifier",
        "provenance_class": "DERIVED",
    }


def _phase_label_from_vf(vf: float, *, ep_tol: float = 1e-9) -> str:
    if vf <= ep_tol:
        return "pure_liquid"
    if vf >= 1.0 - ep_tol:
        return "pure_vapor"
    return "two_phase_interior"


def evaluate_guarded_thermo(
    t_k: float,
    p_pa: float,
    *,
    lookup_fn: Callable[[float, float], Mapping[str, Any]],
    direct_flash_fn: Callable[[float, float], Mapping[str, Any]] | None = None,
    density_sensitive: bool = False,
    t_min_k: float = DEFAULT_T_MIN_K,
    t_max_k: float = DEFAULT_T_MAX_K,
    p_min_pa: float = DEFAULT_P_MIN_PA,
    p_max_pa: float = DEFAULT_P_MAX_PA,
    crosses_phase: bool = False,
    near_boundary: bool = False,
) -> dict[str, Any]:
    """Evaluate thermodynamic properties with phase-boundary and extrapolation guards.

    Never silently extrapolates outside `[t_min_k, t_max_k] x [p_min_pa, p_max_pa]`.
    When a call is out of box, crosses a phase boundary, or is density-sensitive near a
    phase boundary, `direct_flash_fn` is required; otherwise the evaluator fails closed
    with `decision_available = False` and `status = "DECISION_UNAVAILABLE_NO_FALLBACK"`.
    """
    t_lo = require_finite_real(t_min_k, "t_min_k")
    t_hi = require_finite_real(t_max_k, "t_max_k")
    p_lo = require_finite_real(p_min_pa, "p_min_pa")
    p_hi = require_finite_real(p_max_pa, "p_max_pa")
    if not (0.0 < t_lo < t_hi and 0.0 < p_lo < p_hi):
        raise ValueError("Bounds must satisfy 0 < t_min_k < t_max_k and 0 < p_min_pa < p_max_pa")

    box_meta = {"t_min_k": t_lo, "t_max_k": t_hi, "p_min_pa": p_lo, "p_max_pa": p_hi}
    raw_in = {"t_k": _safe_raw_input(t_k), "p_pa": _safe_raw_input(p_pa)}

    rejected: list[dict[str, Any]] = []
    try:
        t_val = require_finite_real(t_k, "t_k")
        if t_val <= 0.0:
            raise ValueError("Absolute temperature t_k must be positive")
    except ValueError as exc:
        t_val = float("nan")
        rejected.append(_rejected_sample(raw_in, None, str(exc)))

    try:
        p_val = require_finite_real(p_pa, "p_pa")
        if p_val <= 0.0:
            raise ValueError("Absolute pressure p_pa must be positive")
    except ValueError as exc:
        p_val = float("nan")
        rejected.append(_rejected_sample(raw_in, None, str(exc)))

    if rejected:
        return {
            "decision_available": False,
            "status": "REJECTED_INVALID_INPUT",
            "properties": None,
            "phase": "invalid",
            "bracket": None,
            "input_domain": {"values": raw_in, "bounds": box_meta, "in_box": False},
            "basis": "invalid_non_positive_or_non_finite_input",
            "fallback_used": False,
            "extrapolated": False,
            "rejected_samples": rejected,
            "provenance_class": "DERIVED",
        }

    t_dist = (t_lo - t_val) if t_val < t_lo else ((t_val - t_hi) if t_val > t_hi else 0.0)
    p_dist = (p_lo - p_val) if p_val < p_lo else ((p_val - p_hi) if p_val > p_hi else 0.0)
    extrapolated = (t_dist > 0.0) or (p_dist > 0.0)

    def _validate_callback_output(
        res: Mapping[str, Any],
        source: str,
    ) -> tuple[float | None, str | None]:
        try:
            vf_val = require_finite_real(res.get("vapor_fraction"), "vapor_fraction")
        except ValueError as exc:
            return None, f"{source} returned invalid vapor_fraction: {exc}"
        if not (0.0 <= vf_val <= 1.0):
            return None, f"{source} returned vapor_fraction outside [0.0, 1.0]"
        try:
            rho_val = require_finite_real(res.get("density_kg_m3"), "density_kg_m3")
        except ValueError as exc:
            return None, f"{source} returned invalid density_kg_m3: {exc}"
        if rho_val <= 0.0:
            return None, f"{source} returned non-positive density_kg_m3"
        try:
            require_finite_real(res.get("enthalpy_j_mol"), "enthalpy_j_mol")
        except ValueError as exc:
            return None, f"{source} returned invalid enthalpy_j_mol: {exc}"
        return vf_val, None

    def _reject_callback_output(source: str, reason: str, *, fallback_used: bool) -> dict[str, Any]:
        return {
            "decision_available": False,
            "status": "REJECTED_INVALID_CALLBACK_OUTPUT",
            "properties": None,
            "phase": "invalid",
            "bracket": [t_lo, t_hi, p_lo, p_hi],
            "input_domain": {"values": {"t_k": t_val, "p_pa": p_val}, "bounds": box_meta, "in_box": not extrapolated},
            "basis": f"invalid_{source}_output",
            "fallback_used": fallback_used,
            "extrapolated": extrapolated,
            "rejected_samples": [
                _rejected_sample({"t_k": t_val, "p_pa": p_val, "source": source}, None, reason)
            ],
            "provenance_class": "DERIVED",
        }

    def _run_direct(status_ok: str, basis_ok: str, phase_hint: str) -> dict[str, Any]:
        assert direct_flash_fn is not None
        raw_res = direct_flash_fn(t_val, p_val)
        if not isinstance(raw_res, Mapping):
            return _reject_callback_output(
                "direct_flash_fn",
                f"direct_flash_fn must return a mapping, got {type(raw_res).__name__}",
                fallback_used=True,
            )
        res = dict(raw_res)
        vf_val, err = _validate_callback_output(res, "direct_flash_fn")
        if err is not None or vf_val is None:
            return _reject_callback_output("direct_flash_fn", err or "invalid output", fallback_used=True)
        phase_out = phase_hint if phase_hint else _phase_label_from_vf(vf_val)
        return {
            "decision_available": True,
            "status": status_ok,
            "properties": res,
            "phase": phase_out,
            "bracket": [t_lo, t_hi, p_lo, p_hi],
            "input_domain": {"values": {"t_k": t_val, "p_pa": p_val}, "bounds": box_meta, "in_box": not extrapolated},
            "basis": basis_ok,
            "fallback_used": True,
            "extrapolated": extrapolated,
            "rejected_samples": [],
            "provenance_class": "DERIVED",
        }

    if extrapolated:
        dist = _nan_propagating_max([t_dist, p_dist])
        if direct_flash_fn is None:
            return {
                "decision_available": False,
                "status": "DECISION_UNAVAILABLE_NO_FALLBACK",
                "properties": None,
                "phase": "out_of_box",
                "bracket": [t_lo, t_hi, p_lo, p_hi],
                "input_domain": {"values": {"t_k": t_val, "p_pa": p_val}, "bounds": box_meta, "in_box": False},
                "basis": "out_of_box_silent_extrapolation_blocked",
                "fallback_used": False,
                "extrapolated": True,
                "rejected_samples": [
                    _rejected_sample(
                        {"t_k": t_val, "p_pa": p_val, "bounds": box_meta},
                        dist,
                        "Out-of-box (T, P) requires direct_flash_fn; silent extrapolation is prohibited",
                    )
                ],
                "provenance_class": "DERIVED",
            }
        return _run_direct("DIRECT_FLASH_OUT_OF_BOX", "direct_flash_fallback_out_of_box", "out_of_box")

    if crosses_phase:
        if direct_flash_fn is None:
            return {
                "decision_available": False,
                "status": "DECISION_UNAVAILABLE_NO_FALLBACK",
                "properties": None,
                "phase": "straddles_phase_change",
                "bracket": [t_lo, t_hi, p_lo, p_hi],
                "input_domain": {"values": {"t_k": t_val, "p_pa": p_val}, "bounds": box_meta, "in_box": True},
                "basis": "phase_crossing_requires_direct_flash",
                "fallback_used": False,
                "extrapolated": False,
                "rejected_samples": [
                    _rejected_sample(
                        {"t_k": t_val, "p_pa": p_val, "crosses_phase": True},
                        None,
                        "Cell crosses a phase boundary and direct_flash_fn is unavailable",
                    )
                ],
                "provenance_class": "DERIVED",
            }
        return _run_direct("DIRECT_FLASH_PHASE_CROSSING", "direct_flash_fallback_phase_crossing", "straddles_phase_change")

    if density_sensitive and near_boundary:
        if direct_flash_fn is None:
            return {
                "decision_available": False,
                "status": "DECISION_UNAVAILABLE_NO_FALLBACK",
                "properties": None,
                "phase": "near_phase_boundary",
                "bracket": [t_lo, t_hi, p_lo, p_hi],
                "input_domain": {"values": {"t_k": t_val, "p_pa": p_val}, "bounds": box_meta, "in_box": True},
                "basis": "density_sensitive_near_boundary_requires_direct_flash",
                "fallback_used": False,
                "extrapolated": False,
                "rejected_samples": [
                    _rejected_sample(
                        {"t_k": t_val, "p_pa": p_val, "density_sensitive": True, "near_boundary": True},
                        None,
                        "Density-sensitive query near phase boundary requires direct_flash_fn",
                    )
                ],
                "provenance_class": "DERIVED",
            }
        return _run_direct("DIRECT_FLASH_NEAR_BOUNDARY", "direct_flash_fallback_near_boundary", "near_phase_boundary")

    raw_table_res = lookup_fn(t_val, p_val)
    if not isinstance(raw_table_res, Mapping):
        return _reject_callback_output(
            "lookup_fn",
            f"lookup_fn must return a mapping, got {type(raw_table_res).__name__}",
            fallback_used=False,
        )
    table_res = dict(raw_table_res)
    vf_tab, err = _validate_callback_output(table_res, "lookup_fn")
    if err is not None or vf_tab is None:
        return _reject_callback_output("lookup_fn", err or "invalid output", fallback_used=False)
    in_transition_band = (0.0 < vf_tab <= NEAR_BOUNDARY_VF_MARGIN) or (1.0 - NEAR_BOUNDARY_VF_MARGIN <= vf_tab < 1.0)
    if density_sensitive and in_transition_band:
        if direct_flash_fn is None:
            return {
                "decision_available": False,
                "status": "DECISION_UNAVAILABLE_NO_FALLBACK",
                "properties": None,
                "phase": "near_phase_boundary",
                "bracket": [t_lo, t_hi, p_lo, p_hi],
                "input_domain": {"values": {"t_k": t_val, "p_pa": p_val}, "bounds": box_meta, "in_box": True},
                "basis": "density_sensitive_near_boundary_requires_direct_flash",
                "fallback_used": False,
                "extrapolated": False,
                "rejected_samples": [
                    _rejected_sample(
                        {"t_k": t_val, "p_pa": p_val, "vapor_fraction": vf_tab, "density_sensitive": True},
                        min(vf_tab, 1.0 - vf_tab),
                        "Density-sensitive query near phase boundary requires direct_flash_fn",
                    )
                ],
                "provenance_class": "DERIVED",
            }
        return _run_direct("DIRECT_FLASH_NEAR_BOUNDARY", "direct_flash_fallback_near_boundary", "near_phase_boundary")

    return {
        "decision_available": True,
        "status": "TABLE_LOOKUP_OK",
        "properties": table_res,
        "phase": _phase_label_from_vf(vf_tab),
        "bracket": [t_lo, t_hi, p_lo, p_hi],
        "input_domain": {"values": {"t_k": t_val, "p_pa": p_val}, "bounds": box_meta, "in_box": True},
        "basis": "tabulated_pr_bilinear_lookup",
        "fallback_used": False,
        "extrapolated": False,
        "rejected_samples": [],
        "provenance_class": "DERIVED",
    }


def _grid_shape(grid: Any) -> tuple[int, int]:
    shape = getattr(grid, "shape", None)
    if shape is not None:
        tup = tuple(shape)
        if len(tup) != 2:
            raise ValueError(f"Grid must be 2D, got shape {tup}")
        return int(tup[0]), int(tup[1])
    if not isinstance(grid, (list, tuple)):
        raise ValueError("Grid must be a 2D array, list, or tuple")
    n_t = len(grid)
    if n_t == 0:
        raise ValueError("Grid must be non-empty")
    first_row = grid[0]
    if not isinstance(first_row, (list, tuple)):
        raise ValueError("Grid rows must be lists or tuples")
    n_p = len(first_row)
    if any(not isinstance(row, (list, tuple)) or len(row) != n_p for row in grid):
        raise ValueError("Grid rows must have uniform length")
    return n_t, n_p


def _validate_thermo_output(
    res: Any,
    source: str,
) -> tuple[float, float, float]:
    """Validate `(vapor_fraction, density_kg_m3, enthalpy_j_mol)` returned by a thermo callback."""
    if not isinstance(res, Mapping):
        raise ValueError(f"{source} must return a mapping, got {type(res).__name__}")
    vf_val = require_finite_real(res.get("vapor_fraction"), f"{source}.vapor_fraction")
    if not (0.0 <= vf_val <= 1.0):
        raise ValueError(f"{source} returned vapor_fraction outside [0.0, 1.0]")
    rho_val = require_finite_real(res.get("density_kg_m3"), f"{source}.density_kg_m3")
    if rho_val <= 0.0:
        raise ValueError(f"{source} returned non-positive density_kg_m3")
    h_val = require_finite_real(res.get("enthalpy_j_mol"), f"{source}.enthalpy_j_mol")
    return vf_val, rho_val, h_val


def _intersect_pr_bounds_and_grid(
    pr_thermo: Any,
    t_grid: Sequence[float],
    p_grid: Sequence[float],
    ln_p_grid: Sequence[float] | None = None,
) -> tuple[float, float, float, float]:
    bounds = pr_thermo.bounds
    if not isinstance(bounds, Mapping):
        raise ValueError(f"PR bounds must be a mapping, got {type(bounds).__name__}")
    required_keys = ("t_min_k", "t_max_k", "p_min_pa", "p_max_pa")
    missing = [key for key in required_keys if key not in bounds]
    if missing:
        raise ValueError(f"PR bounds missing required keys: {missing}")
    t_lo = require_finite_real(bounds["t_min_k"], "t_min_k")
    t_hi = require_finite_real(bounds["t_max_k"], "t_max_k")
    p_lo = require_finite_real(bounds["p_min_pa"], "p_min_pa")
    p_hi = require_finite_real(bounds["p_max_pa"], "p_max_pa")
    if not (0.0 < t_lo < t_hi and 0.0 < p_lo < p_hi):
        raise ValueError("PR bounds must satisfy 0 < t_min_k < t_max_k and 0 < p_min_pa < p_max_pa")
    eff_t_lo = max(t_lo, t_grid[0])
    eff_t_hi = min(t_hi, t_grid[-1])
    eff_p_lo = max(p_lo, p_grid[0])
    eff_p_hi = min(p_hi, p_grid[-1])
    if not (0.0 < eff_t_lo < eff_t_hi and 0.0 < eff_p_lo < eff_p_hi):
        raise ValueError("PR table bounds and grid span do not overlap")
    if ln_p_grid is not None:
        max_steps = 4096
        steps = 0
        while math.log(eff_p_lo) < ln_p_grid[0]:
            eff_p_lo = math.nextafter(eff_p_lo, math.inf)
            steps += 1
            if steps > max_steps or not math.isfinite(eff_p_lo) or eff_p_lo > eff_p_hi:
                raise ValueError("Cannot tighten p_min_pa into ln_p_grid span")
        steps = 0
        while math.log(eff_p_hi) > ln_p_grid[-1]:
            eff_p_hi = math.nextafter(eff_p_hi, -math.inf)
            steps += 1
            if steps > max_steps or not math.isfinite(eff_p_hi) or eff_p_hi < eff_p_lo:
                raise ValueError("Cannot tighten p_max_pa into ln_p_grid span")
        if not (0.0 < eff_p_lo < eff_p_hi):
            raise ValueError("PR table bounds and ln_p_grid span do not overlap")
        if not (ln_p_grid[0] <= math.log(eff_p_lo) <= math.log(eff_p_hi) <= ln_p_grid[-1]):
            raise ValueError("Effective pressure bounds fall outside ln_p_grid span")
    return eff_t_lo, eff_t_hi, eff_p_lo, eff_p_hi


def select_representative_pr_cells(pr_thermo: Any) -> dict[str, tuple[int, int]]:
    """Select liquid, vapor, endpoint, and bubble-knee straddling cells from `pr_thermo`."""
    vf_grid = pr_thermo.vf_grid
    rho_grid = pr_thermo.rho_grid_kg_m3
    vf_shape = _grid_shape(vf_grid)
    rho_shape = _grid_shape(rho_grid)
    if rho_shape != vf_shape:
        raise ValueError(f"rho_grid_kg_m3 shape {rho_shape} must match vf_grid shape {vf_shape}")
    n_t, n_p = vf_shape
    if n_t < 2 or n_p < 2:
        raise ValueError(f"PR table grid must have at least 2 points along each axis; got {vf_shape}")

    eff_box: tuple[float, float, float, float] | None = None
    t_grid_opt: list[float] | None = None
    p_grid_opt: list[float] | None = None
    ln_p_opt: list[float] | None = None
    has_bounds = hasattr(pr_thermo, "bounds")
    has_t = hasattr(pr_thermo, "t_grid_k")
    has_p = hasattr(pr_thermo, "p_grid_pa")
    has_ln_p = hasattr(pr_thermo, "ln_p_grid")
    if has_bounds or has_t or has_p or has_ln_p:
        if not (has_bounds and has_t and has_p):
            raise ValueError(
                "PR table metadata incomplete: provide bounds, t_grid_k, and p_grid_pa together"
            )
        t_grid_opt, p_grid_opt, ln_p_validated = _validate_pr_grid(
            pr_thermo,
            require_ln_p=has_ln_p,
        )
        ln_p_opt = ln_p_validated if has_ln_p else None
        eff_box = _intersect_pr_bounds_and_grid(
            pr_thermo,
            t_grid_opt,
            p_grid_opt,
            ln_p_opt,
        )

    liquid: tuple[int, int] | None = None
    vapor: tuple[int, int] | None = None
    endpoint_dew: tuple[int, int] | None = None
    endpoint_any: tuple[int, int] | None = None
    bubble_knee: tuple[int, int] | None = None
    best_rho_ratio = -1.0

    for i in range(n_t - 1):
        for j in range(n_p - 1):
            if eff_box is not None and t_grid_opt is not None and p_grid_opt is not None:
                eff_t_lo, eff_t_hi, eff_p_lo, eff_p_hi = eff_box
                p0_c = p_grid_opt[j]
                p1_c = p_grid_opt[j + 1]
                if not (
                    eff_t_lo <= t_grid_opt[i]
                    and t_grid_opt[i + 1] <= eff_t_hi
                    and eff_p_lo <= p0_c
                    and p1_c <= eff_p_hi
                ):
                    continue
                if ln_p_opt is not None:
                    ln0_c = math.log(p0_c)
                    ln1_c = math.log(p1_c)
                    p_mid_c = min(p1_c, max(p0_c, math.exp(ln0_c + 0.5 * (ln1_c - ln0_c))))
                    ln_mid_c = math.log(p_mid_c)
                    if not (
                        ln_p_opt[j] <= ln0_c
                        and ln1_c <= ln_p_opt[j + 1]
                        and ln_p_opt[j] <= ln_mid_c <= ln_p_opt[j + 1]
                    ):
                        continue
            c_vfs = (
                require_finite_real(_vf_grid_value(vf_grid, i, j), "vf_grid[i, j]"),
                require_finite_real(_vf_grid_value(vf_grid, i, j + 1), "vf_grid[i, j+1]"),
                require_finite_real(_vf_grid_value(vf_grid, i + 1, j), "vf_grid[i+1, j]"),
                require_finite_real(_vf_grid_value(vf_grid, i + 1, j + 1), "vf_grid[i+1, j+1]"),
            )
            cls = classify_cell_phase_boundary(c_vfs)
            p_cls = cls["phase_class"]
            if p_cls == "pure_liquid" and liquid is None:
                liquid = (i, j)
            elif p_cls == "pure_vapor" and vapor is None:
                vapor = (i, j)
            elif p_cls in ("crosses_bubble", "crosses_dew", "straddles_phase_change"):
                if endpoint_any is None:
                    endpoint_any = (i, j)
                if p_cls == "crosses_dew" and endpoint_dew is None:
                    endpoint_dew = (i, j)
                if p_cls in ("crosses_bubble", "straddles_phase_change"):
                    c_rhos = [
                        require_finite_real(_vf_grid_value(rho_grid, i, j), "rho_grid[i, j]"),
                        require_finite_real(_vf_grid_value(rho_grid, i, j + 1), "rho_grid[i, j+1]"),
                        require_finite_real(_vf_grid_value(rho_grid, i + 1, j), "rho_grid[i+1, j]"),
                        require_finite_real(_vf_grid_value(rho_grid, i + 1, j + 1), "rho_grid[i+1, j+1]"),
                    ]
                    rho_min = _nan_propagating_min(c_rhos)
                    rho_max = _nan_propagating_max(c_rhos)
                    if not (math.isfinite(rho_min) and math.isfinite(rho_max) and rho_min > 0.0):
                        raise ValueError(
                            f"Non-finite or non-positive corner density in cell ({i}, {j}): {c_rhos}"
                        )
                    ratio = rho_max / rho_min
                    if not math.isfinite(ratio):
                        raise ValueError(
                            f"Density ratio overflow in cell ({i}, {j}): max={rho_max}, min={rho_min}"
                        )
                    if ratio > best_rho_ratio:
                        best_rho_ratio = ratio
                        bubble_knee = (i, j)

    selected: dict[str, tuple[int, int]] = {}
    if liquid is not None:
        selected["liquid"] = liquid
    if vapor is not None:
        selected["vapor"] = vapor
    endpoint = endpoint_dew if endpoint_dew is not None else endpoint_any
    if endpoint is not None:
        selected["endpoint"] = endpoint
    if bubble_knee is not None:
        selected["straddling_bubble_knee"] = bubble_knee
    return selected


def audit_pr_phase_boundaries(
    pr_thermo: Any,
    selected_cells: Sequence[tuple[int, int]],
) -> dict[str, Any]:
    """Audit center, 4 corners, and 4 edge midpoints of each selected PR cell vs `flash_exact`."""
    t_grid, p_grid, ln_p_grid = _validate_pr_grid(pr_thermo)
    vf_grid = pr_thermo.vf_grid
    h_span = require_finite_real(pr_thermo.h_span_j_mol, "h_span_j_mol")
    if h_span <= 0.0:
        raise ValueError(f"h_span_j_mol must be finite and positive, got {h_span}")
    eff_t_lo, eff_t_hi, eff_p_lo, eff_p_hi = _intersect_pr_bounds_and_grid(pr_thermo, t_grid, p_grid, ln_p_grid)
    n_t = len(t_grid)
    n_p = len(p_grid)

    cell_reports: list[dict[str, Any]] = []
    all_vf_errs: list[float] = []
    all_h_errs: list[float] = []
    all_rho_errs: list[float] = []
    flagged: list[dict[str, Any]] = []
    straddling_count = 0

    for i, j in selected_cells:
        if type(i) is not int or type(j) is not int:
            raise ValueError(f"Cell index ({i!r}, {j!r}) must contain plain ints")
        if not (0 <= i < n_t - 1 and 0 <= j < n_p - 1):
            raise ValueError(f"Cell index ({i}, {j}) out of range for grid shape ({n_t}, {n_p})")
        t0, t1 = float(t_grid[i]), float(t_grid[i + 1])
        p0, p1 = float(p_grid[j]), float(p_grid[j + 1])
        if not (eff_t_lo <= t0 and t1 <= eff_t_hi and eff_p_lo <= p0 and p1 <= eff_p_hi):
            raise ValueError(
                f"Cell ({i}, {j}) [{t0}, {t1}] K x [{p0}, {p1}] Pa lies outside effective bounds "
                f"[{eff_t_lo}, {eff_t_hi}] K x [{eff_p_lo}, {eff_p_hi}] Pa"
            )
        t_mid = t0 + 0.5 * (t1 - t0)
        ln0 = math.log(p0)
        ln1 = math.log(p1)
        p_mid = min(p1, max(p0, math.exp(ln0 + 0.5 * (ln1 - ln0))))
        for p_label, p_sample in (("p0", p0), ("p_mid", p_mid), ("p1", p1)):
            ln_p_sample = math.log(p_sample)
            if not (ln_p_grid[j] <= ln_p_sample <= ln_p_grid[j + 1]):
                raise ValueError(
                    f"math.log({p_label})={ln_p_sample} lies outside ln_p_grid cell [{ln_p_grid[j]}, {ln_p_grid[j + 1]}]"
                )

        corner_vfs = (
            require_finite_real(_vf_grid_value(vf_grid, i, j), "vf_grid[i, j]"),
            require_finite_real(_vf_grid_value(vf_grid, i, j + 1), "vf_grid[i, j+1]"),
            require_finite_real(_vf_grid_value(vf_grid, i + 1, j), "vf_grid[i+1, j]"),
            require_finite_real(_vf_grid_value(vf_grid, i + 1, j + 1), "vf_grid[i+1, j+1]"),
        )
        cls = classify_cell_phase_boundary(corner_vfs)
        if cls["crosses_phase"]:
            straddling_count += 1

        sample_points = (
            ("center", t_mid, p_mid),
            ("corner_00", t0, p0),
            ("corner_01", t0, p1),
            ("corner_10", t1, p0),
            ("corner_11", t1, p1),
            ("edge_t0_mid", t0, p_mid),
            ("edge_t1_mid", t1, p_mid),
            ("edge_p0_mid", t_mid, p0),
            ("edge_p1_mid", t_mid, p1),
        )

        cell_vf_errs: list[float] = []
        cell_h_errs: list[float] = []
        cell_rho_errs: list[float] = []
        for label, tk, ppa in sample_points:
            tab = pr_thermo.lookup(tk, ppa)
            ex = pr_thermo.flash_exact(tk, ppa)
            tab_vf, tab_rho, tab_h = _validate_thermo_output(tab, "lookup")
            ex_vf, ex_rho, ex_h = _validate_thermo_output(ex, "flash_exact")
            vf_err = abs(tab_vf - ex_vf)
            h_err = abs(tab_h - ex_h) / h_span
            if not math.isfinite(h_err):
                raise ValueError("Enthalpy span error overflowed to non-finite value")
            rho_err = abs(tab_rho - ex_rho) / max(1.0, abs(ex_rho))
            if not math.isfinite(rho_err):
                raise ValueError("Density relative error overflowed to non-finite value")
            cell_vf_errs.append(vf_err)
            cell_h_errs.append(h_err)
            cell_rho_errs.append(rho_err)
            all_vf_errs.append(vf_err)
            all_h_errs.append(h_err)
            all_rho_errs.append(rho_err)
            if cls["crosses_phase"] and (not math.isfinite(rho_err) or rho_err > C8_LIMITS["p95_density_rel_error"]):
                if not math.isfinite(rho_err):
                    err_residual: float | None = None
                    err_reason = f"Phase-crossing cell {cls['phase_class']} produced non-finite density rel error"
                else:
                    err_residual = rho_err
                    err_reason = (
                        f"Phase-crossing cell {cls['phase_class']} density rel error "
                        f"{rho_err:.6f} exceeds p95 limit {C8_LIMITS['p95_density_rel_error']}"
                    )
                flagged.append(
                    _rejected_sample(
                        {"cell": [i, j], "point": label, "t_k": tk, "p_pa": ppa, "phase_class": cls["phase_class"]},
                        err_residual,
                        err_reason,
                    )
                )

        no_fb = evaluate_guarded_thermo(
            t_mid,
            p_mid,
            lookup_fn=pr_thermo.lookup,
            direct_flash_fn=None,
            density_sensitive=True,
            t_min_k=eff_t_lo,
            t_max_k=eff_t_hi,
            p_min_pa=eff_p_lo,
            p_max_pa=eff_p_hi,
            crosses_phase=cls["crosses_phase"],
        )

        cell_reports.append(
            {
                "cell": [i, j],
                "t_range_k": [t0, t1],
                "p_range_pa": [p0, p1],
                "classification": cls,
                "points_checked": len(sample_points),
                "max_vf_abs_error": _nan_propagating_max(cell_vf_errs),
                "max_enthalpy_span_error": _nan_propagating_max(cell_h_errs),
                "max_density_rel_error": _nan_propagating_max(cell_rho_errs),
                "no_fallback_decision_available": no_fb["decision_available"],
                "no_fallback_status": no_fb["status"],
            }
        )

    if not all_vf_errs:
        raise ValueError("selected_cells must contain at least one cell")

    sorted_rho = sorted(all_rho_errs)
    has_nan_rho = any(math.isnan(x) for x in sorted_rho)
    if has_nan_rho:
        median_rho = float("nan")
        p95_rho = float("nan")
    else:
        n_rho = len(sorted_rho)
        mid = n_rho // 2
        median_rho = (
            sorted_rho[mid]
            if (n_rho % 2 == 1)
            else sorted_rho[mid - 1] + 0.5 * (sorted_rho[mid] - sorted_rho[mid - 1])
        )
        pos = 0.95 * (n_rho - 1)
        lo_idx = int(math.floor(pos))
        hi_idx = int(math.ceil(pos))
        frac = pos - lo_idx
        p95_rho = sorted_rho[lo_idx] + (sorted_rho[hi_idx] - sorted_rho[lo_idx]) * frac

    max_vf = _nan_propagating_max(all_vf_errs)
    max_h = _nan_propagating_max(all_h_errs)
    max_rho = _nan_propagating_max(all_rho_errs)

    pointwise_ceilings_passed = (
        math.isfinite(max_vf)
        and max_vf <= C8_LIMITS["max_vf_abs_error"]
        and math.isfinite(max_h)
        and max_h <= C8_LIMITS["max_enthalpy_span_error"]
        and math.isfinite(max_rho)
        and max_rho <= C8_LIMITS["max_density_rel_error_at_bubble_knee"]
    )
    full_c8_limits_passed = (
        pointwise_ceilings_passed
        and math.isfinite(median_rho)
        and median_rho <= C8_LIMITS["median_density_rel_error"]
        and math.isfinite(p95_rho)
        and p95_rho <= C8_LIMITS["p95_density_rel_error"]
    )
    return {
        "cells": cell_reports,
        "summary": {
            "cells_audited": len(cell_reports),
            "points_audited": len(all_vf_errs),
            "straddling_cells_count": straddling_count,
            "max_vf_abs_error": max_vf,
            "max_enthalpy_span_error": max_h,
            "median_density_rel_error": median_rho,
            "p95_density_rel_error": p95_rho,
            "max_density_rel_error": max_rho,
            "c8_limits": dict(C8_LIMITS),
            "pointwise_ceilings_passed": pointwise_ceilings_passed,
            "full_c8_limits_passed": full_c8_limits_passed,
            "c8_limits_passed": full_c8_limits_passed,
            "c8_scope_note": (
                "Selected-cell boundary-stress audit tests pointwise ceilings (max VF, max enthalpy span, "
                "max bubble-knee density); full-grid median and p95 C8 distribution limits apply to the "
                "exhaustive 880-point grid in wm3_plantwide_validation_evidence.json."
            ),
        },
        "flagged_samples": flagged,
        "provenance_class": "DERIVED",
    }


# ---------------------------------------------------------------------------
# 3. Specific-Volume Mixing (1/SG at 60 F) & Minute-180 SGC Accounting
# ---------------------------------------------------------------------------


def mix_specific_volume_60f(sg_from: float, sg_to: float, alpha: float) -> dict[str, Any]:
    """Mix two crude streams linearly by mass fraction using `1/SG` at 60 F."""
    sg0 = require_finite_real(sg_from, "sg_from")
    sg1 = require_finite_real(sg_to, "sg_to")
    a = require_finite_real(alpha, "alpha")
    if sg0 <= 0.0 or sg1 <= 0.0:
        raise ValueError(f"Specific gravities must be positive; got sg_from={sg0}, sg_to={sg1}")
    if not (0.0 <= a <= 1.0):
        raise ValueError(f"alpha must be in [0.0, 1.0], got {a}")

    v_from = 1.0 / sg0
    v_to = 1.0 / sg1
    if not (math.isfinite(v_from) and math.isfinite(v_to)):
        raise ValueError("Specific volume overflow from underflowing specific gravity")
    v_spec_rel = (1.0 - a) * v_from + a * v_to
    if not math.isfinite(v_spec_rel) or v_spec_rel <= 0.0:
        raise ValueError("Mixed specific volume must be finite and positive")
    sg_mix = 1.0 / v_spec_rel
    if not math.isfinite(sg_mix) or sg_mix <= 0.0:
        raise ValueError("Mixed specific gravity must be finite and positive")
    api_mix = (141.5 / sg_mix) - 131.5
    v_spec_m3_per_kg = v_spec_rel / WATER_DENSITY_60F_KG_M3
    bbl_per_kg = v_spec_m3_per_kg / M3_PER_BBL
    if not all(math.isfinite(x) for x in (api_mix, v_spec_m3_per_kg, bbl_per_kg)):
        raise ValueError("Derived mixing property overflowed to non-finite value")
    return {
        "alpha": a,
        "v_spec_rel": v_spec_rel,
        "sg_60_60": sg_mix,
        "api_gravity": api_mix,
        "v_spec_m3_per_kg": v_spec_m3_per_kg,
        "bbl_per_kg": bbl_per_kg,
        "ref_kg_per_bbl_water_60f": M3_PER_BBL * WATER_DENSITY_60F_KG_M3,
        "provenance_class": "DERIVED",
    }


def verify_minute_180_sgc_accounting(
    *,
    target_minute: int = 180,
    corrupt_cut: str | None = None,
    rel_tol: float = 1e-9,
) -> dict[str, Any]:
    """Replay the SGC crude switch through minute 180 and verify `1/SG` + C/H/S/N/O closure."""
    if isinstance(target_minute, bool) or not isinstance(target_minute, int) or target_minute < 0:
        raise ValueError(f"target_minute must be a non-negative int, not {target_minute!r}")
    rel_tol_f = require_finite_real(rel_tol, "rel_tol")
    if rel_tol_f <= 0.0:
        raise ValueError(f"rel_tol must be positive, got {rel_tol_f}")

    from evaluations.wm3_acceptance_checks import verify_wm3_holdout_crude_element_balance
    from generators.wm3_plantwide_aging import (
        EQUINOR_BAKKEN_OBSERVED,
        EQUINOR_MARS_OBSERVED,
        EQUINOR_SGC_OBSERVED,
        M3_PER_BBL as WM3_M3_PER_BBL,
        WATER_DENSITY_60F_KG_M3 as WM3_WATER_DENSITY_60F,
        bbl_to_mass_kg,
        blend_assays_by_mass,
        compute_cdu_independent_product_streams,
        simulate_holdout_sgc_crude_switch_transient,
    )

    ref_factor_local = M3_PER_BBL * WATER_DENSITY_60F_KG_M3
    ref_factor_wm3 = WM3_M3_PER_BBL * WM3_WATER_DENSITY_60F
    ref_factor_exact = math.isclose(ref_factor_local, ref_factor_wm3, rel_tol=1e-15, abs_tol=0.0)

    ramp_start_min = 120
    ramp_duration_min = 60
    header_tau_min = 45.0
    nominal_charge_bbl_per_day = 180_000.0

    from_assay = blend_assays_by_mass([(EQUINOR_MARS_OBSERVED, 0.5), (EQUINOR_BAKKEN_OBSERVED, 0.5)])
    to_assay = EQUINOR_SGC_OBSERVED

    m_dot_kg_per_min = bbl_to_mass_kg(nominal_charge_bbl_per_day, from_assay.sg_60_60) / 1440.0
    holdup_mass_kg = m_dot_kg_per_min * header_tau_min

    m_holdup = {sp: holdup_mass_kg * from_assay.element_vector[sp] for sp in ELEMENTS_CHSNO}
    m_holdup_init = dict(m_holdup)
    in_tot = {sp: 0.0 for sp in ELEMENTS_CHSNO}
    out_tot = {sp: 0.0 for sp in ELEMENTS_CHSNO}
    loss_tot = {sp: 0.0 for sp in ELEMENTS_CHSNO}

    v_spec_curr = 1.0 / from_assay.sg_60_60
    decay = math.exp(-1.0 / header_tau_min)
    one_minus_decay = 1.0 - decay
    last_streams: dict[str, dict[str, float]] = {}

    for minute in range(target_minute + 1):
        if minute < ramp_start_min:
            alpha = 0.0
        elif minute < ramp_start_min + ramp_duration_min:
            u = (minute - ramp_start_min + 0.5) / ramp_duration_min
            alpha = 0.5 * (1.0 - math.cos(math.pi * u))
        else:
            alpha = 1.0

        mixed = mix_specific_volume_60f(from_assay.sg_60_60, to_assay.sg_60_60, alpha)
        v_spec_curr = v_spec_curr * decay + float(mixed["v_spec_rel"]) * one_minus_decay

        header_out_sp: dict[str, float] = {}
        for sp in ELEMENTS_CHSNO:
            w_in = (1.0 - alpha) * from_assay.element_vector[sp] + alpha * to_assay.element_vector[sp]
            m_in_step = m_dot_kg_per_min * w_in
            m_eq = holdup_mass_kg * w_in
            m_prev = m_holdup[sp]
            header_out_sp[sp] = m_in_step + (m_prev - m_eq) * one_minus_decay
            m_holdup[sp] = m_prev * decay + m_eq * one_minus_decay
            in_tot[sp] += m_in_step

        blend_cuts = tuple(
            (1.0 - alpha) * y0 + alpha * y1
            for y0, y1 in zip(from_assay.cut_yields_wt_frac, to_assay.cut_yields_wt_frac)
        )
        cdu_streams = compute_cdu_independent_product_streams(header_out_sp, blend_cuts)
        if corrupt_cut is not None and minute == target_minute:
            if corrupt_cut not in cdu_streams:
                raise ValueError(f"Unknown CDU cut {corrupt_cut!r}; expected one of {sorted(cdu_streams)}")
            cdu_streams[corrupt_cut]["S"] += 0.25
        for sp in ELEMENTS_CHSNO:
            out_tot[sp] += sum(float(st[sp]) for st in cdu_streams.values())
        last_streams = cdu_streams

    sg_curr = 1.0 / v_spec_curr
    api_curr = (141.5 / sg_curr) - 131.5

    if target_minute >= ramp_start_min + ramp_duration_min:
        ref_sim = simulate_holdout_sgc_crude_switch_transient(
            duration_minutes=target_minute + 1,
            ramp_start_min=ramp_start_min,
            ramp_duration_min=ramp_duration_min,
            header_tau_min=header_tau_min,
            nominal_charge_bbl_per_day=nominal_charge_bbl_per_day,
        )
        ref_api = float(ref_sim["final_api_gravity"])
        ref_sg = 141.5 / (ref_api + 131.5)
        sg_rel_error = abs(sg_curr - ref_sg) / max(1e-12, abs(ref_sg))
        api_abs_error = abs(api_curr - ref_api)
        compared_to_wm3_sim = True
    else:
        sg_rel_error = None
        api_abs_error = None
        compared_to_wm3_sim = False

    accum_tot = {sp: m_holdup[sp] - m_holdup_init[sp] for sp in ELEMENTS_CHSNO}

    rec = {
        "control_volume_id": f"CDU-100-SGC-MINUTE-{target_minute}",
        "mass_thru_kg": float(in_tot["mass"]),
        "balances": {
            sp: {
                "in_kg": float(in_tot[sp]),
                "out_kg": float(out_tot[sp]),
                "accum_kg": float(accum_tot[sp]),
                "loss_kg": float(loss_tot[sp]),
            }
            for sp in ELEMENTS_CHSNO
        },
    }
    bal = verify_wm3_holdout_crude_element_balance([rec])
    max_species_rel = _nan_propagating_max(list(bal["max_rel_residual_by_species"].values()))
    passed = (
        compared_to_wm3_sim
        and bool(bal["passed"])
        and ref_factor_exact
        and sg_rel_error is not None
        and sg_rel_error <= rel_tol_f
        and max_species_rel <= rel_tol_f
    )
    return {
        "passed": passed,
        "minute": target_minute,
        "sg_60_60": sg_curr,
        "api_gravity": api_curr,
        "sg_rel_error": sg_rel_error,
        "api_abs_error": api_abs_error,
        "compared_to_wm3_sim": compared_to_wm3_sim,
        "ref_factor_exact": ref_factor_exact,
        "max_rel_residual_by_species": bal["max_rel_residual_by_species"],
        "max_species_rel_residual": max_species_rel,
        "balance_check": bal,
        "corrupt_cut": corrupt_cut,
        "outlet_cuts": sorted(last_streams.keys()),
        "provenance_class": "DERIVED",
    }


def _as_axis_list(raw: Any, name: str) -> list[float]:
    if raw is None or isinstance(raw, (str, bytes, bytearray, Mapping)):
        raise ValueError(f"{name} must be a 1D iterable of real numbers, got {type(raw).__name__}")
    try:
        items = list(raw)
    except TypeError as exc:
        raise ValueError(f"{name} must be iterable, got {type(raw).__name__}") from exc
    return [require_finite_real(x, f"{name}[{idx}]") for idx, x in enumerate(items)]


def _validate_pr_grid(
    pr_thermo: Any,
    *,
    require_ln_p: bool = True,
) -> tuple[list[float], list[float], list[float]]:
    """Validate PR grid axes are finite, strictly increasing, positive in P, and shape-matched."""
    t_grid = _as_axis_list(pr_thermo.t_grid_k, "t_grid_k")
    p_grid = _as_axis_list(pr_thermo.p_grid_pa, "p_grid_pa")

    n_t = len(t_grid)
    n_p = len(p_grid)
    if n_t < 2 or n_p < 2:
        raise ValueError("PR table grid must have at least 2 points along each axis")
    if t_grid[0] <= 0.0:
        raise ValueError("t_grid_k entries must be strictly positive")
    if p_grid[0] <= 0.0:
        raise ValueError("p_grid_pa entries must be strictly positive")

    for idx in range(1, n_t):
        if not (t_grid[idx] > t_grid[idx - 1]):
            raise ValueError("t_grid_k must be strictly increasing")
    for idx in range(1, n_p):
        if not (p_grid[idx] > p_grid[idx - 1]):
            raise ValueError("p_grid_pa must be strictly increasing")

    if require_ln_p:
        ln_p_grid = _as_axis_list(pr_thermo.ln_p_grid, "ln_p_grid")
        if len(ln_p_grid) != n_p:
            raise ValueError(f"ln_p_grid length ({len(ln_p_grid)}) must match p_grid_pa length ({n_p})")
        for idx in range(1, n_p):
            if not (ln_p_grid[idx] > ln_p_grid[idx - 1]):
                raise ValueError("ln_p_grid must be strictly increasing")
        log_p = [math.log(p_val) for p_val in p_grid]
        for idx in range(n_p):
            expected_ln_p = log_p[idx]
            ulp_tol = 4.0 * max(math.ulp(expected_ln_p), 1e-15)
            adj_steps: list[float] = []
            if idx > 0:
                adj_steps.append(expected_ln_p - log_p[idx - 1])
            if idx + 1 < n_p:
                adj_steps.append(log_p[idx + 1] - expected_ln_p)
            max_drift = min(ulp_tol, 0.25 * min(adj_steps)) if adj_steps else ulp_tol
            if abs(ln_p_grid[idx] - expected_ln_p) > max_drift:
                raise ValueError(
                    f"ln_p_grid[{idx}] drift exceeds IEEE-754 rounding / local cell tolerance relative to math.log(p_grid_pa[{idx}])"
                )
    else:
        ln_p_grid = [math.log(p_val) for p_val in p_grid]

    vf_grid = pr_thermo.vf_grid
    if _grid_shape(vf_grid) != (n_t, n_p):
        raise ValueError(f"vf_grid shape {_grid_shape(vf_grid)} must equal ({n_t}, {n_p})")

    return t_grid, p_grid, ln_p_grid


def _vf_grid_value(vf_grid: Any, i: int, j: int) -> Any:
    if getattr(vf_grid, "shape", None) is not None:
        return vf_grid[i, j]
    return vf_grid[i][j]


def lookup_pr_cell_crossing(
    pr_thermo: Any,
    t_k: float,
    p_pa: float,
    *,
    ep_tol: float = 1e-9,
) -> dict[str, Any]:
    """Locate the enclosing PR table cell for `(t_k, p_pa)` and classify its phase boundary."""
    tol_f = require_finite_real(ep_tol, "ep_tol")
    if not (0.0 <= tol_f < 0.5):
        raise ValueError("ep_tol must be in [0.0, 0.5)")

    t_val = require_finite_real(t_k, "t_k")
    p_val = require_finite_real(p_pa, "p_pa")
    if t_val <= 0.0:
        raise ValueError("Absolute temperature t_k must be positive")
    if p_val <= 0.0:
        raise ValueError("Absolute pressure p_pa must be positive")

    t_grid, p_grid, ln_p_grid = _validate_pr_grid(pr_thermo)
    eff_t_lo, eff_t_hi, eff_p_lo, eff_p_hi = _intersect_pr_bounds_and_grid(pr_thermo, t_grid, p_grid, ln_p_grid)
    n_t = len(t_grid)
    n_p = len(p_grid)

    if not (eff_t_lo <= t_val <= eff_t_hi and eff_p_lo <= p_val <= eff_p_hi):
        return {
            "cell": None,
            "out_of_box": True,
            "phase_class": "out_of_box",
            "crosses_phase": False,
            "corner_vfs": None,
            "provenance_class": "DERIVED",
        }

    i = bisect.bisect_right(t_grid, t_val) - 1
    j_p = bisect.bisect_right(p_grid, p_val) - 1
    i = max(0, min(i, n_t - 2))
    j_p = max(0, min(j_p, n_p - 2))

    ln_p_val = math.log(p_val)
    if not (ln_p_grid[0] <= ln_p_val <= ln_p_grid[-1]):
        raise ValueError(
            f"math.log(p_pa)={ln_p_val} lies outside ln_p_grid span [{ln_p_grid[0]}, {ln_p_grid[-1]}]"
        )
    j_lnp = max(0, min(bisect.bisect_right(ln_p_grid, ln_p_val) - 1, n_p - 2))
    if abs(j_lnp - j_p) > 1:
        raise ValueError(
            f"ln_p_grid cell column ({j_lnp}) disagrees with p_grid_pa cell column ({j_p}) by more than 1"
        )

    vf_grid = pr_thermo.vf_grid

    def _cell_class(col: int) -> tuple[tuple[float, float, float, float], dict[str, Any]]:
        vfs = (
            require_finite_real(_vf_grid_value(vf_grid, i, col), "vf_grid[i, j]"),
            require_finite_real(_vf_grid_value(vf_grid, i, col + 1), "vf_grid[i, j+1]"),
            require_finite_real(_vf_grid_value(vf_grid, i + 1, col), "vf_grid[i+1, j]"),
            require_finite_real(_vf_grid_value(vf_grid, i + 1, col + 1), "vf_grid[i+1, j+1]"),
        )
        return vfs, classify_cell_phase_boundary(vfs, ep_tol=tol_f)

    corner_vfs, cls = _cell_class(j_p)
    j = j_p
    if j_lnp != j_p:
        lnp_vfs, lnp_cls = _cell_class(j_lnp)
        if lnp_cls["crosses_phase"] and not cls["crosses_phase"]:
            j = j_lnp
            corner_vfs = lnp_vfs
            cls = lnp_cls
    return {
        "cell": [i, j],
        "out_of_box": False,
        "phase_class": cls["phase_class"],
        "crosses_phase": cls["crosses_phase"],
        "corner_vfs": list(corner_vfs),
        "classification": cls,
        "provenance_class": "DERIVED",
    }


def evaluate_pr_thermo_guarded(
    pr_thermo: Any,
    t_k: float,
    p_pa: float,
    *,
    density_sensitive: bool = True,
    allow_direct_flash: bool = True,
    ep_tol: float = 1e-9,
) -> dict[str, Any]:
    """Detect phase boundaries before using `pr_thermo.lookup`, falling back to `flash_exact`."""
    tol_f = require_finite_real(ep_tol, "ep_tol")
    if not (0.0 <= tol_f < 0.5):
        raise ValueError("ep_tol must be in [0.0, 0.5)")

    t_grid, p_grid, ln_p_grid = _validate_pr_grid(pr_thermo)
    eff_t_lo, eff_t_hi, eff_p_lo, eff_p_hi = _intersect_pr_bounds_and_grid(pr_thermo, t_grid, p_grid, ln_p_grid)

    tp_valid = True
    try:
        t_chk = require_finite_real(t_k, "t_k")
        p_chk = require_finite_real(p_pa, "p_pa")
        if t_chk <= 0.0 or p_chk <= 0.0:
            tp_valid = False
    except ValueError:
        tp_valid = False

    if not tp_valid:
        result = evaluate_guarded_thermo(
            t_k,
            p_pa,
            lookup_fn=pr_thermo.lookup,
            direct_flash_fn=pr_thermo.flash_exact if allow_direct_flash else None,
            density_sensitive=density_sensitive,
            t_min_k=eff_t_lo,
            t_max_k=eff_t_hi,
            p_min_pa=eff_p_lo,
            p_max_pa=eff_p_hi,
            crosses_phase=False,
        )
        result["cell_info"] = {
            "cell": None,
            "out_of_box": False,
            "phase_class": "invalid",
            "crosses_phase": False,
            "provenance_class": "DERIVED",
        }
        return result

    if not (eff_t_lo <= t_chk <= eff_t_hi and eff_p_lo <= p_chk <= eff_p_hi):
        cell_info: dict[str, Any] = {
            "cell": None,
            "out_of_box": True,
            "phase_class": "out_of_box",
            "crosses_phase": False,
            "corner_vfs": None,
            "provenance_class": "DERIVED",
        }
    else:
        cell_info = lookup_pr_cell_crossing(pr_thermo, t_k, p_pa, ep_tol=tol_f)
    result = evaluate_guarded_thermo(
        t_k,
        p_pa,
        lookup_fn=pr_thermo.lookup,
        direct_flash_fn=pr_thermo.flash_exact if allow_direct_flash else None,
        density_sensitive=density_sensitive,
        t_min_k=eff_t_lo,
        t_max_k=eff_t_hi,
        p_min_pa=eff_p_lo,
        p_max_pa=eff_p_hi,
        crosses_phase=bool(cell_info["crosses_phase"]),
    )
    result["cell_info"] = cell_info
    return result


class _GuardedPRThermoAdapter:
    """Adapter that routes every `lookup(t_k, p_pa)` call through `evaluate_pr_thermo_guarded`."""

    def __init__(
        self,
        pr_thermo: Any,
        *,
        density_sensitive: bool = True,
        allow_direct_flash: bool = True,
        ep_tol: float = 1e-9,
    ) -> None:
        self._pr = pr_thermo
        self._density_sensitive = density_sensitive
        self._allow_direct_flash = allow_direct_flash
        self._ep_tol = ep_tol
        self.calls_count = 0
        self.direct_flash_count = 0
        self.straddling_count = 0
        self.extrapolated_count = 0
        self.statuses: dict[str, int] = {}

    @property
    def bounds(self) -> dict[str, float]:
        t_grid, p_grid, ln_p_grid = _validate_pr_grid(self._pr)
        eff_t_lo, eff_t_hi, eff_p_lo, eff_p_hi = _intersect_pr_bounds_and_grid(
            self._pr, t_grid, p_grid, ln_p_grid
        )
        return {
            "t_min_k": eff_t_lo,
            "t_max_k": eff_t_hi,
            "p_min_pa": eff_p_lo,
            "p_max_pa": eff_p_hi,
        }

    def lookup(self, t_k: float, p_pa: float) -> dict[str, float]:
        res = evaluate_pr_thermo_guarded(
            self._pr,
            t_k,
            p_pa,
            density_sensitive=self._density_sensitive,
            allow_direct_flash=self._allow_direct_flash,
            ep_tol=self._ep_tol,
        )
        self.calls_count += 1
        status = str(res["status"])
        self.statuses[status] = self.statuses.get(status, 0) + 1
        if res["fallback_used"]:
            self.direct_flash_count += 1
        if res["extrapolated"]:
            self.extrapolated_count += 1
        elif res["cell_info"].get("crosses_phase"):
            self.straddling_count += 1
        if not res["decision_available"] or res["properties"] is None:
            reason = res["rejected_samples"][0]["reason"] if res["rejected_samples"] else status
            raise ValueError(f"Guarded PR thermo failed closed ({status}): {reason}")
        return dict(res["properties"])

    def flash_exact(self, t_k: float, p_pa: float) -> dict[str, float]:
        t_val = require_finite_real(t_k, "t_k")
        p_val = require_finite_real(p_pa, "p_pa")
        if t_val <= 0.0:
            raise ValueError("Absolute temperature t_k must be positive")
        if p_val <= 0.0:
            raise ValueError("Absolute pressure p_pa must be positive")
        res = self._pr.flash_exact(t_val, p_val)
        _validate_thermo_output(res, "flash_exact")
        return dict(res)

    def summary(self) -> dict[str, Any]:
        return {
            "calls_count": self.calls_count,
            "direct_flash_count": self.direct_flash_count,
            "straddling_count": self.straddling_count,
            "extrapolated_count": self.extrapolated_count,
            "statuses": dict(self.statuses),
            "density_sensitive": self._density_sensitive,
            "allow_direct_flash": self._allow_direct_flash,
            "provenance_class": "DERIVED",
        }


def run_guarded_wm3_plantwide_campaign(
    *,
    pr_thermo: Any | None = None,
    cdu_flash_pressure_pa: float = 12.0e5,
    density_sensitive: bool = True,
    allow_direct_flash: bool = True,
    ep_tol: float = 1e-9,
    **campaign_kwargs: Any,
) -> dict[str, Any]:
    """Run `simulate_wm3_plantwide_campaign` through the J22 phase-boundary guard adapter.

    Preserves `generators/wm3_plantwide_aging.py` byte-identical to its SHA-256 pin in
    `wm3_plantwide_validation_evidence.json` and ADR-0079 while routing every CDU flash
    call through `evaluate_pr_thermo_guarded` so phase-crossing, near-boundary, and
    out-of-box points use `flash_exact` (or fail closed when fallback is disabled).
    """
    from generators.wm3_plantwide_aging import (
        TabulatedPengRobinsonThermo,
        simulate_wm3_plantwide_campaign,
    )

    base_pr = pr_thermo if pr_thermo is not None else TabulatedPengRobinsonThermo()
    adapter = _GuardedPRThermoAdapter(
        base_pr,
        density_sensitive=density_sensitive,
        allow_direct_flash=allow_direct_flash,
        ep_tol=ep_tol,
    )
    campaign = simulate_wm3_plantwide_campaign(
        pr_thermo=adapter,
        cdu_flash_pressure_pa=cdu_flash_pressure_pa,
        **campaign_kwargs,
    )
    campaign["phase_boundary_guard_summary"] = adapter.summary()
    return campaign
