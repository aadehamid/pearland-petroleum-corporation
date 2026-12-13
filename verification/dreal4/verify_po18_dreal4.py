#!/usr/bin/env python3
"""PO-18 (FV4) Formal Nonlinear Delta-Complete Verification via dReal4 Container (ADR-0070, ADR-0071, ADR-0074, ADR-0076).

Builds deterministic SMT-LIB2 (`QF_NRA`) queries pinned to `FccModelParameters` and exact rational
`FCC_STOICH` in `generators/fcc_dynamic_dae.py` (with numeric parity against `alg_eval_fn` verified
in `tests/test_po18_dreal4.py`) and executes them in `dreal/dreal4:latest` (Apache-2.0) at `delta = 1e-3`:

1. `arrhenius_positivity_and_monotonicity`: Over `T_rxr in [480, 560] C` and `T_reg in [650, 760] C`,
   proves `arr_crack > 0`, `arr_coke > 0`, `arr_burn > 0` and strict temperature derivatives `dk/dT > 0`.
2. `production_reaction_extent_and_lump_simplex`: Over the 4D operating box `T_rxr in [480, 560]`,
   `C_rc in [0.0002, 0.0050]`, `CTO in [3.0, 12.0]`, `w_ccr in [0.010, 0.050]`, proves the production
   nonlinear `tanh` / Langmuir-Hinshelwood reaction extents (`xi_1`, `xi_2`) keep `xi_1 >= 0`,
   `xi_2 >= 0`, `y_unr >= 0`, and all five algebraic lump yields (`y_vgo`, `y_nap`, `y_lpg`, `y_dg`,
   `y_ck`) inside `[0, 1]`. Exact linear sum `sum(y_lumps) == 1` is proved symbolically in exact
   rational arithmetic by `A7` (`verify_a7_rational_stoichiometry`).
3. `simplex_face_invariance_4lump_ode`: Proves non-negativity `dy_i/dtau >= 0` on every boundary face
   `y_i = 0` of the Slice 1 4-lump cracking ODE (`generators/equations.py:fcc_4lump_integrate`, rate
   box enclosing `FCC_WP1_CALIBRATED_KINETICS`; not part of the reduced-order `WM-2` algebraic riser).
4. `rachford_rice_flash_uniqueness`: Proves positive denominators and strict monotonicity `df/dV < 0`
   on `V in [0, 1]` for binary-split `K1 in [1.2, 20.0]`, `K2 in [0.05, 0.85]`, establishing that
   at most one vapor-fraction root exists in `[0, 1]` (uniqueness whenever the feed is two-phase).
   Because the reduced-order `WM-2` FCC DAE omits a trayed main-fractionator flash, `ADR-0076` `D-07`
   accepts `PO-18` with conditions for this standalone flash scope (re-verify if a trayed FCC flash
   is added later).
5. `mutant_sign_flipped_activation_energy`: Negates `E_crack_R` (`-6800.0 K`) and requires `delta-sat`.
"""
from __future__ import annotations

from fractions import Fraction
import hashlib
import json
import math
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from generators.fcc_dynamic_dae import FCC_STOICH, FccModelParameters

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "po18_dreal4_verification_evidence.json"
DREAL_IMAGE = "dreal/dreal4:latest"
# The release label and recorded digest stay unchanged. Execute only the
# approved local image, even if a tag moves between inspection and launch.
DREAL_DIGEST = "dreal/dreal4@sha256:6ec1d55b0eb5262dc9efb9f20e910ef997cee308ecad9d32a9a98ee0098b57d4"
DREAL_VERSION = "dReal v4.21.06.1 (Release Build)"
DREAL_DELTA = 1e-3

# Shared reference & reaction-extent constants verified against `build_fcc_casadi_dae()["alg_eval_fn"]`
# in `tests/test_po18_dreal4.py` so any change to `generators/fcc_dynamic_dae.py` fails CI immediately.
PO18_EXTENT_CONSTANTS: dict[str, float] = {
    "T_rxr_ref_K": 525.0 + 273.15,
    "T_reg_ref_K": 705.0 + 273.15,
    "C_rc_ref": 0.0012,
    "CTO_ref": 6.5,
    "w_ccr_ref": 0.025,
    "coke_base": 0.65,
    "coke_ccr_weight": 0.35,
    "coke_cto_exp": 0.28,
    "xi2_nom": 0.1405,
    "xi2_floor": 0.72,
    "xi2_gain": 0.28,
    "xi2_tanh_scale": 0.25,
    "crack_preexp": 10.47,
    "crack_cto_exp": 0.65,
}


def eval_po18_simplex_python_mirror(
    t_rxr_c: float,
    c_rc: float,
    cto: float,
    w_ccr: float,
    params: FccModelParameters | None = None,
) -> dict[str, float]:
    """Evaluate the exact mathematical formula encoded in `production_reaction_extent_and_lump_simplex`."""
    p = params or FccModelParameters()
    c = PO18_EXTENT_CONSTANTS
    r1 = {k: float(v) for k, v in FCC_STOICH["r1"].items()}
    r2 = {k: float(v) for k, v in FCC_STOICH["r2"].items()}

    t_rxr_k = t_rxr_c + 273.15
    phi_ratio = math.exp(-p.alpha_deact * c_rc) / math.exp(-p.alpha_deact * c["C_rc_ref"])
    arr_crack = math.exp(p.E_crack_R * (1.0 / c["T_rxr_ref_K"] - 1.0 / t_rxr_k))
    arr_coke = math.exp(p.E_coke_R * (1.0 / c["T_rxr_ref_K"] - 1.0 / t_rxr_k))
    k_coke_raw = (
        (c["coke_base"] + c["coke_ccr_weight"] * (w_ccr / c["w_ccr_ref"]))
        * ((cto / c["CTO_ref"]) ** c["coke_cto_exp"])
        * arr_coke
        * phi_ratio
    )
    xi2_raw = c["xi2_nom"] * (c["xi2_floor"] + c["xi2_gain"] * k_coke_raw)
    s = c["xi2_tanh_scale"]
    xi2 = (s * math.tanh(xi2_raw / s)) * (c["xi2_nom"] / (s * math.tanh(c["xi2_nom"] / s)))
    sev_crack = c["crack_preexp"] * ((cto / c["CTO_ref"]) ** c["crack_cto_exp"]) * arr_crack * phi_ratio
    xi1 = (1.0 - xi2) * (sev_crack / (1.0 + sev_crack))
    y_unr = 1.0 - xi1 - xi2
    y_lco_sl = xi1 * r1["LCO_sl"] + xi2 * r2["LCO_sl"]
    return {
        "y_VGO": y_unr + y_lco_sl,
        "y_naphtha": xi1 * r1["naphtha"],
        "y_lpg": xi1 * r1["lpg"] + xi2 * r2["lpg"],
        "y_drygas": xi1 * r1["drygas"] + xi2 * r2["drygas"],
        "y_coke": xi2 * r2["coke"],
        "y_unr": y_unr,
        "y_lco_sl": y_lco_sl,
    }


def _smt_rat(val: Fraction) -> str:
    return f"(/ {val.numerator}.0 {val.denominator}.0)"


def build_po18_smt2_queries(params: FccModelParameters | None = None) -> dict[str, dict[str, Any]]:
    """Generate deterministic SMT-LIB2 queries from production FCC parameters and stoichiometry."""
    p = params or FccModelParameters()
    c = PO18_EXTENT_CONSTANTS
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
(define-fun arr_crack () Real (exp (* {e_cr_s} (- (/ 1.0 {c['T_rxr_ref_K']:.2f}) (/ 1.0 T_rxr_K)))))
(define-fun arr_coke () Real (exp (* {e_ck_s} (- (/ 1.0 {c['T_rxr_ref_K']:.2f}) (/ 1.0 T_rxr_K)))))
(define-fun arr_burn () Real (exp (* {e_bn_s} (- (/ 1.0 {c['T_reg_ref_K']:.2f}) (/ 1.0 T_reg_K)))))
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
(define-fun phi_ref () Real (exp (* (- {p.alpha_deact:.6f}) {c['C_rc_ref']:.4f})))
(define-fun phi_ratio () Real (/ phi_act phi_ref))
(define-fun arr_crack () Real (exp (* {p.E_crack_R:.6f} (- (/ 1.0 {c['T_rxr_ref_K']:.2f}) (/ 1.0 T_rxr_K)))))
(define-fun arr_coke () Real (exp (* {p.E_coke_R:.6f} (- (/ 1.0 {c['T_rxr_ref_K']:.2f}) (/ 1.0 T_rxr_K)))))
(define-fun cto_pow_28 () Real (exp (* {c['coke_cto_exp']} (log (/ CTO {c['CTO_ref']})))))
(define-fun cto_pow_65 () Real (exp (* {c['crack_cto_exp']} (log (/ CTO {c['CTO_ref']})))))
(define-fun k_coke_raw () Real (* (+ {c['coke_base']} (* {c['coke_ccr_weight']} (/ w_ccr {c['w_ccr_ref']}))) (* cto_pow_28 (* arr_coke phi_ratio))))
(define-fun xi_2_raw () Real (* {c['xi2_nom']} (+ {c['xi2_floor']} (* {c['xi2_gain']} k_coke_raw))))
(define-fun xi_2 () Real (* (* {c['xi2_tanh_scale']} (tanh (/ xi_2_raw {c['xi2_tanh_scale']}))) (/ {c['xi2_nom']} (* {c['xi2_tanh_scale']} (tanh (/ {c['xi2_nom']} {c['xi2_tanh_scale']}))))))
(define-fun sev_crack () Real (* {c['crack_preexp']} (* cto_pow_65 (* arr_crack phi_ratio))))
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
; Negation of boundary-face invariance (dy_i/dtau >= 0 whenever y_i = 0) on Slice 1 4-lump ODE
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
; Proves d1 > 0, d2 > 0, and df/dV < 0 everywhere on V in [0,1] (at most one root in [0,1])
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


def _dreal_docker_available(
    image: str = DREAL_IMAGE, *, probes: list[dict[str, Any]] | None = None,
) -> tuple[bool, str, str]:
    """Inspect the local image and execute the version command by approved digest."""
    def probe(args: list[str]) -> subprocess.CompletedProcess:
        row: dict[str, Any] = {"command": args}
        if probes is not None:
            probes.append(row)
        start = time.monotonic_ns()
        try:
            result = subprocess.run(args, capture_output=True, text=True, check=False, timeout=30)
            row["exit_code"] = result.returncode
            return result
        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
            row["error"] = type(exc).__name__
            raise
        finally:
            row["duration_ms"] = (time.monotonic_ns() - start) // 1_000_000

    try:
        inspect = probe(["docker", "image", "inspect", image, "--format", "{{range .RepoDigests}}{{println .}}{{end}}"])
        if inspect.returncode != 0:
            return False, "", ""
        # A locally mirrored image can have several names. Only the approved
        # repository and digest together are sufficient.
        match = DREAL_DIGEST in inspect.stdout.splitlines()
        if probes is not None:
            probes[-1].update(required_image=DREAL_DIGEST, matched=match)
        if not match:
            raise ValueError("Local dReal image differs from the signed PO-18 digest")
        ver = probe(["docker", "run", "--pull=never", "--rm", "--platform", "linux/amd64",
                     DREAL_DIGEST, "dreal", "--version"])
        if ver.returncode != 0:
            return False, DREAL_DIGEST, ""
        version = ver.stdout.strip()
        if probes is not None:
            probes[-1]["version"] = version
        if version != DREAL_VERSION:
            raise ValueError("Local dReal version differs from the signed PO-18 version")
        return True, DREAL_DIGEST, version
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False, "", ""


class DRealUnavailable(RuntimeError):
    """The optional local solver cannot start. A mismatched pin stays an error."""


def run_po18_dreal4_suite(
    *,
    delta: float = DREAL_DELTA,
    image: str = DREAL_IMAGE,
    commands: list[dict[str, Any]] | None = None,
    probes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run all five PO-18 SMT-LIB2 queries inside `dreal/dreal4:latest` and return structured evidence."""
    if not (0.0 < delta <= 1e-3):
        raise ValueError(f"PO-18 requires 0 < delta <= 1e-3; got {delta}")
    ok, image_digest, version_str = _dreal_docker_available(image, probes=probes)
    if not ok:
        raise DRealUnavailable("Docker or the approved local dReal image is unavailable")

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

            command = [
                "docker", "run", "--pull=never", "--rm", "--platform", "linux/amd64",
                "-v", f"{tdir}:/work:ro", image_digest, "dreal", "--precision", f"{delta:g}", f"/work/{name}.smt2",
            ]
            started = time.monotonic_ns()
            try:
                proc = subprocess.run(
                    command,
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
                exit_code = proc.returncode
            except subprocess.TimeoutExpired:
                stdout_line = "timeout"
                verdict = "timeout"
                exit_code = -1

            if commands is not None:
                commands.append({"query": name, "command": command, "smt2_sha256": smt_sha,
                                 "duration_ms": (time.monotonic_ns() - started) // 1_000_000})
            expected = str(spec["expected"])
            passed = (exit_code == 0) and (verdict == expected)
            if not passed:
                all_passed = False
            results[name] = {
                "expected_verdict": expected,
                "actual_verdict": verdict,
                "raw_output": stdout_line,
                "exit_code": exit_code,
                "smt2_sha256": smt_sha,
                "passed": passed,
            }

    payload: dict[str, Any] = {
        "schema_version": "2.0.0",
        "po_id": "PO-18",
        "provenance_class": "DERIVED",
        "governing_adrs": ["ADR-0070", "ADR-0071", "ADR-0073", "ADR-0074", "ADR-0076"],
        "solver_image": image,
        "solver_image_digest": image_digest,
        "solver_version": version_str,
        "precision_delta": delta,
        "scope_notes": {
            "simplex_sum_proof": "dReal4 proves xi_1 >= 0, xi_2 >= 0, y_unr >= 0, and every lump yield in [0, 1]; exact sum(y_lumps) == 1 is proved symbolically in exact Fraction arithmetic by A7.",
            "face_invariance_scope": "simplex_face_invariance_4lump_ode verifies the Slice 1 4-lump ODE structure (generators/equations.py:fcc_4lump_integrate, rate box enclosing FCC_WP1_CALIBRATED_KINETICS), not the WM-2 lumped algebraic riser.",
            "flash_scope_and_owner_gate": "rachford_rice_flash_uniqueness proves positive denominators and df/dV < 0 (at most one root in [0, 1]; unique root whenever feed is two-phase). Accepted with conditions by Owner Hamid Adesokan in ADR-0076 D-07 for the current reduced-order WM-2 FCC DAE; re-verify if a trayed FCC flash is added later.",
        },
        "all_checks_passed": all_passed,
        "po18_register_status": "accepted with conditions" if all_passed else "failed_verification",
        "checks": results,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    payload["evidence_digest_sha256"] = hashlib.sha256(canonical).hexdigest()
    return payload


def main() -> int:
    ev = run_po18_dreal4_suite()
    if not ev["all_checks_passed"]:
        print(
            f"PO-18 dReal4 verification FAILED (refusing to overwrite {DEFAULT_EVIDENCE_PATH}): "
            f"solver={ev['solver_version']} status={ev['po18_register_status']}"
        )
        return 1
    DEFAULT_EVIDENCE_PATH.write_text(json.dumps(ev, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"PO-18 dReal4 evidence written: passed={ev['all_checks_passed']} "
        f"solver={ev['solver_version']} status={ev['po18_register_status']} "
        f"digest={ev['evidence_digest_sha256']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
