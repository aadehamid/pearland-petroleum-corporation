#!/usr/bin/env python3
"""PO-18 (FV4) Formal Nonlinear Delta-Complete Verification via dReal4 Container (ADR-0070, ADR-0071, ADR-0074).

Builds exact SMT-LIB2 (`QF_NRA`) queries directly from the production `FccModelParameters` and exact
rational `FCC_STOICH` in `generators/fcc_dynamic_dae.py` and executes them in `dreal/dreal4:latest`
(Apache-2.0) at `delta = 1e-3`:

1. `arrhenius_positivity_and_monotonicity`: Over `T_rxr in [480, 560] C` and `T_reg in [650, 760] C`,
   proves `arr_crack > 0`, `arr_coke > 0`, `arr_burn > 0` and strict temperature derivatives `dk/dT > 0`.
2. `production_reaction_extent_and_lump_simplex`: Over the 4D operating box `T_rxr in [480, 560]`,
   `C_rc in [0.0002, 0.0050]`, `CTO in [3.0, 12.0]`, `w_ccr in [0.010, 0.050]`, proves the production
   nonlinear `tanh` / Langmuir-Hinshelwood reaction extents (`xi_1`, `xi_2`) keep all five algebraic
   lump yields (`y_vgo`, `y_nap`, `y_lpg`, `y_dg`, `y_ck`) inside `[0, 1]` with `|sum(y) - 1| <= 1e-10`.
3. `simplex_face_invariance_4lump_ode`: Proves non-negativity of `dy_i/dtau >= 0` on every boundary
   face `y_i = 0` of the 4-lump cracking ODE (`EQ-06` / Lee et al. 1989 structure).
4. `rachford_rice_flash_uniqueness`: Proves strict monotonicity `df/dV < 0` and positive denominators
   on `V in [0, 1]` for binary-split two-phase `K1 in [1.2, 20.0]`, `K2 in [0.05, 0.85]`, guaranteeing
   a unique vapor-fraction root in `[0, 1]` (standalone flash kernel; reduced-order FCC DAE omits a
   trayed main-fractionator flash).
5. `mutant_sign_flipped_activation_energy`: Negates `E_crack_R` (`-6800.0 K`) and requires `delta-sat`.
"""
from __future__ import annotations

from fractions import Fraction
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from generators.fcc_dynamic_dae import FCC_STOICH, FccModelParameters

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "po18_dreal4_verification_evidence.json"
DREAL_IMAGE = "dreal/dreal4:latest"
DREAL_DELTA = 1e-3


def _smt_rat(val: Fraction) -> str:
    return f"(/ {val.numerator}.0 {val.denominator}.0)"


def build_po18_smt2_queries(params: FccModelParameters | None = None) -> dict[str, dict[str, Any]]:
    """Generate deterministic SMT-LIB2 queries directly from production FCC parameters and stoichiometry."""
    p = params or FccModelParameters()
    r1 = FCC_STOICH["r1"]
    r2 = FCC_STOICH["r2"]

    def _arr_smt(e_crack: float, e_coke: float, e_burn: float) -> str:
        e_cr_s = f"(- {abs(e_crack):.6f})" if e_crack < 0 else f"{e_crack:.6f}"
        e_ck_s = f"(- {abs(e_coke):.6f})" if e_coke < 0 else f"{e_coke:.6f}"
        e_bn_s = f"(- {abs(e_burn):.6f})" if e_burn < 0 else f"{e_burn:.6f}"
        return f"""(set-logic QF_NRA)
(declare-fun T_rxr () Real)
(declare-fun T_reg () Real)
(assert (and (>= T_rxr 480.0) (<= T_rxr 560.0)))
(assert (and (>= T_reg 650.0) (<= T_reg 760.0)))
(define-fun T_rxr_K () Real (+ T_rxr 273.15))
(define-fun T_reg_K () Real (+ T_reg 273.15))
(define-fun arr_crack () Real (exp (* {e_cr_s} (- (/ 1.0 798.15) (/ 1.0 T_rxr_K)))))
(define-fun arr_coke () Real (exp (* {e_ck_s} (- (/ 1.0 798.15) (/ 1.0 T_rxr_K)))))
(define-fun arr_burn () Real (exp (* {e_bn_s} (- (/ 1.0 978.15) (/ 1.0 T_reg_K)))))
(define-fun d_arr_crack () Real (* arr_crack (/ {e_cr_s} (* T_rxr_K T_rxr_K))))
(define-fun d_arr_coke () Real (* arr_coke (/ {e_ck_s} (* T_rxr_K T_rxr_K))))
(define-fun d_arr_burn () Real (* arr_burn (/ {e_bn_s} (* T_reg_K T_reg_K))))
(assert (or (<= arr_crack 0.0) (<= arr_coke 0.0) (<= arr_burn 0.0)
            (<= d_arr_crack 0.0) (<= d_arr_coke 0.0) (<= d_arr_burn 0.0)))
(check-sat)
(exit)
"""

    arrhenius_smt = _arr_smt(p.E_crack_R, p.E_coke_R, p.E_burn_R)
    mutant_smt = _arr_smt(-p.E_crack_R, p.E_coke_R, p.E_burn_R)

    simplex_smt = f"""(set-logic QF_NRA)
(declare-fun T_rxr () Real)
(declare-fun C_rc () Real)
(declare-fun CTO () Real)
(declare-fun w_ccr () Real)
(assert (and (>= T_rxr 480.0) (<= T_rxr 560.0)))
(assert (and (>= C_rc 0.0002) (<= C_rc 0.0050)))
(assert (and (>= CTO 3.0) (<= CTO 12.0)))
(assert (and (>= w_ccr 0.010) (<= w_ccr 0.050)))
(define-fun T_rxr_K () Real (+ T_rxr 273.15))
(define-fun phi_act () Real (exp (* (- {p.alpha_deact:.6f}) C_rc)))
(define-fun phi_ref () Real (exp (* (- {p.alpha_deact:.6f}) 0.0012)))
(define-fun phi_ratio () Real (/ phi_act phi_ref))
(define-fun arr_crack () Real (exp (* {p.E_crack_R:.6f} (- (/ 1.0 798.15) (/ 1.0 T_rxr_K)))))
(define-fun arr_coke () Real (exp (* {p.E_coke_R:.6f} (- (/ 1.0 798.15) (/ 1.0 T_rxr_K)))))
(define-fun cto_pow_28 () Real (exp (* 0.28 (log (/ CTO 6.5)))))
(define-fun cto_pow_65 () Real (exp (* 0.65 (log (/ CTO 6.5)))))
(define-fun k_coke_raw () Real (* (+ 0.65 (* 0.35 (/ w_ccr 0.025))) (* cto_pow_28 (* arr_coke phi_ratio))))
(define-fun xi_2_raw () Real (* 0.1405 (+ 0.72 (* 0.28 k_coke_raw))))
(define-fun xi_2 () Real (* (* 0.25 (tanh (/ xi_2_raw 0.25))) (/ 0.1405 (* 0.25 (tanh (/ 0.1405 0.25))))))
(define-fun sev_crack () Real (* 10.47 (* cto_pow_65 (* arr_crack phi_ratio))))
(define-fun xi_1 () Real (* (- 1.0 xi_2) (/ sev_crack (+ 1.0 sev_crack))))
(define-fun y_unr () Real (- (- 1.0 xi_1) xi_2))
(define-fun y_lco_sl () Real (+ (* xi_1 {_smt_rat(r1['LCO_sl'])}) (* xi_2 {_smt_rat(r2['LCO_sl'])})))
(define-fun y_vgo () Real (+ y_unr y_lco_sl))
(define-fun y_nap () Real (* xi_1 {_smt_rat(r1['naphtha'])}))
(define-fun y_lpg () Real (+ (* xi_1 {_smt_rat(r1['lpg'])}) (* xi_2 {_smt_rat(r2['lpg'])})))
(define-fun y_dg () Real (+ (* xi_1 {_smt_rat(r1['drygas'])}) (* xi_2 {_smt_rat(r2['drygas'])})))
(define-fun y_ck () Real (* xi_2 {_smt_rat(r2['coke'])}))
; Nonlinear simplex proof: xi_1 >= 0, xi_2 >= 0, y_unr >= 0, and every lump yield in [0, 1].
; Exact linear mass sum (sum(y_lumps) == 1) is proved symbolically in exact Fraction arithmetic by A7.
(assert (or (< xi_1 0.0) (< xi_2 0.0) (< y_unr 0.0)
            (< y_vgo 0.0) (> y_vgo 1.0)
            (< y_nap 0.0) (> y_nap 1.0)
            (< y_lpg 0.0) (> y_lpg 1.0)
            (< y_dg 0.0) (> y_dg 1.0)
            (< y_ck 0.0) (> y_ck 1.0)))
(check-sat)
(exit)
"""

    faces_smt = """(set-logic QF_NRA)
(declare-fun y_A () Real)
(declare-fun y_B () Real)
(declare-fun y_C () Real)
(declare-fun y_D () Real)
(declare-fun k1 () Real)
(declare-fun k2 () Real)
(declare-fun k3 () Real)
(declare-fun k4 () Real)
(declare-fun k5 () Real)
(assert (and (>= y_A 0.0) (<= y_A 1.0)))
(assert (and (>= y_B 0.0) (<= y_B 1.0)))
(assert (and (>= y_C 0.0) (<= y_C 1.0)))
(assert (and (>= y_D 0.0) (<= y_D 1.0)))
(assert (= (+ y_A (+ y_B (+ y_C y_D))) 1.0))
(assert (and (>= k1 0.01) (<= k1 50.0)))
(assert (and (>= k2 0.01) (<= k2 50.0)))
(assert (and (>= k3 0.001) (<= k3 20.0)))
(assert (and (>= k4 0.001) (<= k4 20.0)))
(assert (and (>= k5 0.001) (<= k5 10.0)))
; Negation of boundary-face invariance (dy_i/dtau >= 0 whenever y_i = 0)
(define-fun dy_A () Real (* (- (+ k1 (+ k2 k3))) (* y_A y_A)))
(define-fun dy_B () Real (- (* k1 (* y_A y_A)) (* (+ k4 k5) y_B)))
(define-fun dy_C () Real (+ (* k2 (* y_A y_A)) (* k4 y_B)))
(define-fun dy_D () Real (+ (* k3 (* y_A y_A)) (* k5 y_B)))
(assert (or (and (= y_A 0.0) (< dy_A 0.0))
            (and (= y_B 0.0) (< dy_B 0.0))
            (and (= y_C 0.0) (< dy_C 0.0))
            (and (= y_D 0.0) (< dy_D 0.0))))
(check-sat)
(exit)
"""

    flash_smt = """(set-logic QF_NRA)
(declare-fun V () Real)
(declare-fun z1 () Real)
(declare-fun K1 () Real)
(declare-fun K2 () Real)
(assert (and (>= V 0.0) (<= V 1.0)))
(assert (and (>= z1 0.05) (<= z1 0.95)))
(assert (and (>= K1 1.2) (<= K1 20.0)))
(assert (and (>= K2 0.05) (<= K2 0.85)))
(define-fun z2 () Real (- 1.0 z1))
(define-fun d1 () Real (+ 1.0 (* V (- K1 1.0))))
(define-fun d2 () Real (+ 1.0 (* V (- K2 1.0))))
(define-fun df_dV () Real (- (- (/ (* z1 (* (- K1 1.0) (- K1 1.0))) (* d1 d1)))
                             (/ (* z2 (* (- K2 1.0) (- K2 1.0))) (* d2 d2))))
(assert (or (<= d1 0.0) (<= d2 0.0) (>= df_dV 0.0)))
(check-sat)
(exit)
"""

    return {
        "arrhenius_positivity_and_monotonicity": {
            "expected": "unsat",
            "smt2": arrhenius_smt,
        },
        "production_reaction_extent_and_lump_simplex": {
            "expected": "unsat",
            "smt2": simplex_smt,
        },
        "simplex_face_invariance_4lump_ode": {
            "expected": "unsat",
            "smt2": faces_smt,
        },
        "rachford_rice_flash_uniqueness": {
            "expected": "unsat",
            "smt2": flash_smt,
        },
        "mutant_sign_flipped_activation_energy": {
            "expected": "delta-sat",
            "smt2": mutant_smt,
        },
    }


def _dreal_docker_available(image: str = DREAL_IMAGE) -> tuple[bool, str, str]:
    """Check whether Docker and the local `dreal/dreal4:latest` image are runnable."""
    try:
        inspect = subprocess.run(
            ["docker", "image", "inspect", image, "--format", "{{index .RepoDigests 0}}"],
            capture_output=True,
            text=True,
            check=False,
        )
        if inspect.returncode != 0:
            return False, "", ""
        digest = inspect.stdout.strip()
        ver = subprocess.run(
            ["docker", "run", "--rm", "--platform", "linux/amd64", image, "dreal", "--version"],
            capture_output=True,
            text=True,
            check=False,
        )
        if ver.returncode != 0:
            return False, digest, ""
        return True, digest, ver.stdout.strip()
    except FileNotFoundError:
        return False, "", ""


def run_po18_dreal4_suite(
    *,
    delta: float = DREAL_DELTA,
    image: str = DREAL_IMAGE,
) -> dict[str, Any]:
    """Run all five PO-18 SMT-LIB2 queries inside `dreal/dreal4:latest` and return structured evidence."""
    if not (0.0 < delta <= 1e-3):
        raise ValueError(f"PO-18 requires 0 < delta <= 1e-3; got {delta}")
    ok, image_digest, version_str = _dreal_docker_available(image)
    if not ok:
        raise RuntimeError(f"Docker image {image!r} is not available locally")

    queries = build_po18_smt2_queries()
    results: dict[str, dict[str, Any]] = {}
    all_passed = True

    with tempfile.TemporaryDirectory(prefix="ppc-po18-dreal4-") as td:
        tdir = Path(td)
        for name, spec in queries.items():
            smt_text = str(spec["smt2"])
            smt_sha = hashlib.sha256(smt_text.encode("utf-8")).hexdigest()
            smt_path = tdir / f"{name}.smt2"
            smt_path.write_text(smt_text, encoding="utf-8")

            proc = subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--platform",
                    "linux/amd64",
                    "-v",
                    f"{tdir}:/work:ro",
                    image,
                    "dreal",
                    "--precision",
                    f"{delta:g}",
                    f"/work/{name}.smt2",
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=60,
            )
            stdout_line = proc.stdout.strip().splitlines()[0].strip() if proc.stdout.strip() else ""
            if stdout_line == "unsat":
                verdict = "unsat"
            elif stdout_line.startswith("delta-sat"):
                verdict = "delta-sat"
            else:
                verdict = f"unexpected:{stdout_line or proc.stderr.strip()}"

            expected = str(spec["expected"])
            passed = (proc.returncode == 0) and (verdict == expected)
            if not passed:
                all_passed = False
            results[name] = {
                "expected_verdict": expected,
                "actual_verdict": verdict,
                "raw_output": stdout_line,
                "exit_code": proc.returncode,
                "smt2_sha256": smt_sha,
                "passed": passed,
            }

    payload: dict[str, Any] = {
        "schema_version": "2.0.0",
        "po_id": "PO-18",
        "provenance_class": "DERIVED",
        "governing_adrs": ["ADR-0070", "ADR-0071", "ADR-0074"],
        "solver_image": image,
        "solver_image_digest": image_digest,
        "solver_version": version_str,
        "precision_delta": delta,
        "main_fractionator_flash_scope_note": (
            "Reduced-order FCC DAE omits a trayed main-fractionator flash; "
            "rachford_rice_flash_uniqueness verifies the standalone two-phase Rachford-Rice root uniqueness."
        ),
        "all_checks_passed": all_passed,
        "po18_register_status": "accepted with conditions" if all_passed else "planned",
        "checks": results,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    payload["evidence_digest_sha256"] = hashlib.sha256(canonical).hexdigest()
    return payload


def main() -> int:
    ev = run_po18_dreal4_suite()
    DEFAULT_EVIDENCE_PATH.write_text(json.dumps(ev, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"PO-18 dReal4 evidence written: passed={ev['all_checks_passed']} "
        f"solver={ev['solver_version']} status={ev['po18_register_status']} "
        f"digest={ev['evidence_digest_sha256']}"
    )
    return 0 if ev["all_checks_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
