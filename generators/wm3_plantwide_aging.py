#!/usr/bin/env python3
"""WM-3 Tier 3 Plantwide Slow Transients, Aging, Tabulated PR Thermo, and PO-19 Switch Model.

Governing authorities:
- ADR-0070 (World-Model Hardening: WM-3 plantwide aging, thermo, and hold-out crude switch)
- ADR-0071 (PO-19/PO-20 boundaries and Level A-E tolerances)
- ADR-0073, ADR-0074, ADR-0075 (WM-2 promoted -> WM-3 model code unlocked)
- ADR-0076 (D-08 PO-19 acceptance at max-steps=12, D-10 primary OBSERVED Equinor assays & C7/C8)

Implements:
1. Ebert-Panchal (1995) / Panchal et al. (1999) crude preheat train fouling ODE
   (dR_f/dt = alpha * Re^-0.66 * Pr^-0.33 * exp(-E_f / (R * T_film)) - gamma * tau_w),
   calibrated to 8-11 C/yr nominal furnace inlet drop with scheduled cleaning resets.
2. Hydroprocessing (HCU 4B / DHT 5A) WABT catalyst aging (1-5 C/1,000 h, EOR ceiling, regeneration).
3. FCC (4A) equilibrium catalyst (ECAT) makeup and Ni/V metals deactivation dynamics.
4. Tabulated Peng-Robinson vapor-liquid equilibrium properties via MIT-licensed `thermo` + `chemicals`,
   coupled directly to the CDU flash zone in plantwide campaign runs.
5. Exact Python mirror of the `PO-19` Quint tank certification and make-before-break crude-switch machine.
6. Multi-month (180-day) and fine-resolution (12-hour, 1-minute) hold-out crude-switch simulations
   grounded in pinned primary OBSERVED Equinor Mars, Bakken, and Southern Green Canyon crude assays
   (`fixtures/golden/equinor_crude_assays_vintage.json`) with independent multi-product stream
   elemental balances (CDU 7-cut split, FCC 6-lump stoichiometry, HCU 6-stream hydrotreating/
   hydrocracking stoichiometry) verified to <= 1e-9 relative across mass, C, H, S, N, O.

Zero paid, GPL, AGPL, MATLAB, or HSL dependencies. Fictional Refinery A unit parameters are
SYNTHETIC; hold-out crude assays are loaded from the pinned OBSERVED Equinor vintage manifest
with per-field provenance (OBSERVED whole-crude & TBP cuts, DERIVED 7-cut/H/C closure, ESTIMATED
550-FBP VR H and elemental O).
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
from scipy.interpolate import RegularGridInterpolator

from generators.equinor_assay_ingest import (
    CDU_CUT_MAP,
    DEFAULT_VINTAGE_PATH as EQUINOR_VINTAGE_PATH,
    canonical_json_sha256,
)

R_GAS_J_MOL_K: float = 8.314462618
SECONDS_PER_HOUR: float = 3600.0
SECONDS_PER_DAY: float = 86400.0
M3_PER_BBL: float = 0.158987294928
WATER_DENSITY_60F_KG_M3: float = 999.016  # ASTM D1250 / API MPMS 60 F reference water density
ELEMENTS_CHSNO: tuple[str, ...] = ("mass", "C", "H", "S", "N", "O")
ATOMIC_SPECIES: tuple[str, ...] = ("C", "H", "S", "N", "O")

# Exact IUPAC molar masses (g/mol) for hydroprocessing heteroatom stoichiometry
MW_H: float = 1.00794
MW_S: float = 32.065
MW_N: float = 14.0067
MW_O: float = 15.9994


def api_to_sg_60_60(api_gravity: float) -> float:
    """Convert API gravity to specific gravity 60/60 F."""
    return 141.5 / (api_gravity + 131.5)


def bbl_to_mass_kg(bbl: float, sg_60_60: float) -> float:
    """Convert standard 60 F barrels to mass in kg."""
    return bbl * M3_PER_BBL * sg_60_60 * WATER_DENSITY_60F_KG_M3


# ---------------------------------------------------------------------------
# 1. Ebert-Panchal (1995) / Panchal et al. (1999) Crude Preheat Train Fouling
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EbertPanchalConfig:
    """Calibrated Refinery A crude preheat train parameters (SYNTHETIC, Panchal et al. 1999 form)."""

    u0_w_m2_k: float = 450.0
    area_m2: float = 5600.0
    c_cold_w_k: float = 688_320.0  # ~180k bbl/day crude (~286.8 kg/s * 2400 J/kg-K)
    c_hot_w_k: float = 860_400.0  # C_r = C_min / C_max = 0.80
    t_crude_in_c: float = 125.0  # Desalter outlet
    t_hot_in_c: float = 325.0  # Hot pumparound / atmospheric resid supply
    alpha_m2_k_per_w_s: float = 0.295  # Pre-exponential factor calibrated to ~9.67 C/yr nominal
    e_f_j_mol: float = 68_000.0  # Ebert & Panchal (1995) activation energy (68 kJ/mol; Panchal et al. 1999 uses 48 kJ/mol)
    gamma_m2_k_per_w_s_pa: float = 1.5e-13  # Wall-shear suppression coefficient
    re_nominal: float = 45_000.0
    pr_nominal: float = 12.0
    tau_w_nominal_pa: float = 18.0
    provenance_class: str = "SYNTHETIC"


@dataclass
class EbertPanchalState:
    rf_m2_k_w: float = 0.0
    elapsed_days: float = 0.0
    cumulative_fuel_penalty_mwh: float = 0.0
    cleaning_count: int = 0


class EbertPanchalPreheatTrain:
    """Counter-current crude preheat train with Panchal et al. (1999) threshold fouling ODE."""

    def __init__(self, config: EbertPanchalConfig | None = None) -> None:
        self.cfg = config or EbertPanchalConfig()
        self.state = EbertPanchalState()

    def overall_u(self, rf_m2_k_w: float | None = None) -> float:
        rf = self.state.rf_m2_k_w if rf_m2_k_w is None else rf_m2_k_w
        if rf < 0.0:
            raise ValueError(f"Fouling resistance must be non-negative, got {rf}")
        return 1.0 / ((1.0 / self.cfg.u0_w_m2_k) + rf)

    def effectiveness(self, u_w_m2_k: float) -> float:
        c_min = min(self.cfg.c_cold_w_k, self.cfg.c_hot_w_k)
        c_max = max(self.cfg.c_cold_w_k, self.cfg.c_hot_w_k)
        c_r = c_min / c_max
        ntu = (u_w_m2_k * self.cfg.area_m2) / c_min
        if abs(1.0 - c_r) < 1e-12:
            return ntu / (1.0 + ntu)
        e_term = math.exp(-ntu * (1.0 - c_r))
        return (1.0 - e_term) / (1.0 - c_r * e_term)

    def furnace_inlet_temp_c(
        self,
        rf_m2_k_w: float | None = None,
        *,
        t_crude_in_c: float | None = None,
        t_hot_in_c: float | None = None,
    ) -> float:
        t_c = self.cfg.t_crude_in_c if t_crude_in_c is None else t_crude_in_c
        t_h = self.cfg.t_hot_in_c if t_hot_in_c is None else t_hot_in_c
        eps = self.effectiveness(self.overall_u(rf_m2_k_w))
        c_min = min(self.cfg.c_cold_w_k, self.cfg.c_hot_w_k)
        q_w = eps * c_min * (t_h - t_c)
        return t_c + (q_w / self.cfg.c_cold_w_k)

    def film_temp_k(
        self,
        rf_m2_k_w: float | None = None,
        *,
        t_crude_in_c: float | None = None,
        t_hot_in_c: float | None = None,
    ) -> float:
        t_c = self.cfg.t_crude_in_c if t_crude_in_c is None else t_crude_in_c
        t_h = self.cfg.t_hot_in_c if t_hot_in_c is None else t_hot_in_c
        t_out = self.furnace_inlet_temp_c(rf_m2_k_w, t_crude_in_c=t_c, t_hot_in_c=t_h)
        t_bulk_avg_c = 0.5 * (t_c + t_out)
        t_film_c = 0.5 * (t_bulk_avg_c + 0.5 * (t_h + t_out))
        return t_film_c + 273.15

    def drf_dt(
        self,
        rf_m2_k_w: float,
        *,
        re: float | None = None,
        pr: float | None = None,
        tau_w_pa: float | None = None,
        crude_fouling_multiplier: float = 1.0,
        t_crude_in_c: float | None = None,
        t_hot_in_c: float | None = None,
    ) -> float:
        """Panchal et al. (1999) fouling rate dR_f/dt in m^2*K/(W*s)."""
        re_v = self.cfg.re_nominal if re is None else re
        pr_v = self.cfg.pr_nominal if pr is None else pr
        tau_v = self.cfg.tau_w_nominal_pa if tau_w_pa is None else tau_w_pa
        if re_v <= 0.0 or pr_v <= 0.0 or tau_v < 0.0 or crude_fouling_multiplier <= 0.0:
            raise ValueError("Invalid Ebert-Panchal/Panchal hydrodynamic or fouling parameters")
        t_f_k = self.film_temp_k(rf_m2_k_w, t_crude_in_c=t_crude_in_c, t_hot_in_c=t_hot_in_c)
        deposition = (
            self.cfg.alpha_m2_k_per_w_s
            * crude_fouling_multiplier
            * (re_v ** -0.66)
            * (pr_v ** -0.33)
            * math.exp(-self.cfg.e_f_j_mol / (R_GAS_J_MOL_K * t_f_k))
        )
        removal = self.cfg.gamma_m2_k_per_w_s_pa * tau_v
        return max(0.0, deposition - removal)

    def step_days(
        self,
        dt_days: float,
        *,
        re: float | None = None,
        pr: float | None = None,
        tau_w_pa: float | None = None,
        crude_fouling_multiplier: float = 1.0,
        t_crude_in_c: float | None = None,
        t_hot_in_c: float | None = None,
    ) -> dict[str, float]:
        """Advance fouling ODE by dt_days using classical 4th-order Runge-Kutta."""
        if dt_days <= 0.0:
            raise ValueError(f"dt_days must be positive, got {dt_days}")
        dt_s = dt_days * SECONDS_PER_DAY
        rf0 = self.state.rf_m2_k_w

        def _f(rf_val: float) -> float:
            return self.drf_dt(
                max(0.0, rf_val),
                re=re,
                pr=pr,
                tau_w_pa=tau_w_pa,
                crude_fouling_multiplier=crude_fouling_multiplier,
                t_crude_in_c=t_crude_in_c,
                t_hot_in_c=t_hot_in_c,
            )

        k1 = _f(rf0)
        k2 = _f(rf0 + 0.5 * dt_s * k1)
        k3 = _f(rf0 + 0.5 * dt_s * k2)
        k4 = _f(rf0 + dt_s * k3)
        rf1 = max(0.0, rf0 + (dt_s / 6.0) * (k1 + 2.0 * k2 + 2.0 * k3 + k4))

        t_clean = self.furnace_inlet_temp_c(0.0, t_crude_in_c=t_crude_in_c, t_hot_in_c=t_hot_in_c)
        t_now = self.furnace_inlet_temp_c(rf1, t_crude_in_c=t_crude_in_c, t_hot_in_c=t_hot_in_c)
        duty_penalty_mw = max(0.0, (t_clean - t_now) * self.cfg.c_cold_w_k / 1e6)

        self.state.rf_m2_k_w = rf1
        self.state.elapsed_days += dt_days
        self.state.cumulative_fuel_penalty_mwh += duty_penalty_mw * (dt_days * 24.0)
        return {
            "elapsed_days": self.state.elapsed_days,
            "rf_m2_k_w": rf1,
            "u_w_m2_k": self.overall_u(rf1),
            "t_furnace_in_c": t_now,
            "t_furnace_drop_c": t_clean - t_now,
            "duty_penalty_mw": duty_penalty_mw,
        }

    def clean_exchanger(self, recovery_fraction: float = 1.0) -> dict[str, float]:
        """Scheduled preheat-train exchanger cleaning restoring clean U_0."""
        if not (0.0 < recovery_fraction <= 1.0):
            raise ValueError(f"recovery_fraction must be in (0, 1], got {recovery_fraction}")
        self.state.rf_m2_k_w *= 1.0 - recovery_fraction
        if self.state.rf_m2_k_w < 1e-15:
            self.state.rf_m2_k_w = 0.0
        self.state.cleaning_count += 1
        t_now = self.furnace_inlet_temp_c()
        return {
            "cleaning_count": float(self.state.cleaning_count),
            "rf_m2_k_w": self.state.rf_m2_k_w,
            "u_w_m2_k": self.overall_u(),
            "t_furnace_in_c": t_now,
        }


# ---------------------------------------------------------------------------
# 2. Hydroprocessing (HCU 4B / DHT 5A) WABT Catalyst Aging Model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class HydroprocessingWABTConfig:
    """Hydrotreater / HCU WABT aging configuration (1-5 C / 1,000 h per ADR-0070)."""

    unit_id: str
    sor_wabt_c: float
    eor_wabt_c: float
    base_aging_c_per_1000h: float
    min_effective_rate_c_per_1000h: float = 1.0
    max_effective_rate_c_per_1000h: float = 5.0
    ref_sulfur_wt_pct: float = 1.50
    sulfur_sensitivity: float = 0.22
    provenance_class: str = "SYNTHETIC"


@dataclass
class HydroprocessingWABTState:
    wabt_c: float
    run_hours: float = 0.0
    regeneration_count: int = 0
    eor_reached: bool = False


class HydroprocessingWABTAgingModel:
    """Monotonic WABT deactivation tracker bounded strictly within [1.0, 5.0] C/1,000 h."""

    def __init__(self, config: HydroprocessingWABTConfig) -> None:
        if config.eor_wabt_c <= config.sor_wabt_c:
            raise ValueError("EOR WABT must exceed SOR WABT")
        if not (1.0 <= config.min_effective_rate_c_per_1000h <= config.base_aging_c_per_1000h <= config.max_effective_rate_c_per_1000h <= 5.0):
            raise ValueError("WABT aging bounds and base rate must satisfy 1.0 <= min <= base <= max <= 5.0")
        self.cfg = config
        self.state = HydroprocessingWABTState(wabt_c=config.sor_wabt_c)

    def effective_rate_c_per_1000h(
        self,
        *,
        feed_sulfur_wt_pct: float,
        lhsv_ratio: float = 1.0,
    ) -> float:
        if feed_sulfur_wt_pct < 0.0 or not (0.25 <= lhsv_ratio <= 2.5):
            raise ValueError("feed_sulfur_wt_pct must be >= 0 and lhsv_ratio in [0.25, 2.5]")
        s_factor = 1.0 + self.cfg.sulfur_sensitivity * (
            (feed_sulfur_wt_pct - self.cfg.ref_sulfur_wt_pct) / max(0.1, self.cfg.ref_sulfur_wt_pct)
        )
        s_factor = max(0.60, min(1.80, s_factor))
        raw_rate = self.cfg.base_aging_c_per_1000h * s_factor * (lhsv_ratio ** 0.5)
        return max(self.cfg.min_effective_rate_c_per_1000h, min(self.cfg.max_effective_rate_c_per_1000h, raw_rate))

    def step_hours(
        self,
        dt_hours: float,
        *,
        feed_sulfur_wt_pct: float,
        lhsv_ratio: float = 1.0,
    ) -> dict[str, Any]:
        if dt_hours <= 0.0:
            raise ValueError(f"dt_hours must be positive, got {dt_hours}")
        rate = self.effective_rate_c_per_1000h(
            feed_sulfur_wt_pct=feed_sulfur_wt_pct,
            lhsv_ratio=lhsv_ratio,
        )
        self.state.run_hours += dt_hours
        self.state.wabt_c = min(self.cfg.eor_wabt_c, self.state.wabt_c + rate * (dt_hours / 1000.0))
        self.state.eor_reached = self.state.wabt_c >= (self.cfg.eor_wabt_c - 1e-9)
        return {
            "unit_id": self.cfg.unit_id,
            "run_hours": self.state.run_hours,
            "wabt_c": self.state.wabt_c,
            "rate_c_per_1000h": rate,
            "eor_margin_c": self.cfg.eor_wabt_c - self.state.wabt_c,
            "eor_reached": self.state.eor_reached,
        }

    def regenerate_catalyst(self) -> dict[str, Any]:
        """Turnaround catalyst regeneration / reload restoring SOR WABT."""
        self.state.wabt_c = self.cfg.sor_wabt_c
        self.state.run_hours = 0.0
        self.state.eor_reached = False
        self.state.regeneration_count += 1
        return {
            "unit_id": self.cfg.unit_id,
            "wabt_c": self.state.wabt_c,
            "regeneration_count": self.state.regeneration_count,
        }


# ---------------------------------------------------------------------------
# 3. FCC (4A) Equilibrium Catalyst (ECAT) Makeup & Ni/V Metals Deactivation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FCCEcatConfig:
    """Refinery A FCC Unit 4A ECAT inventory and metals deactivation parameters (SYNTHETIC)."""

    inventory_tonnes: float = 180.0
    fresh_activity: float = 1.00
    k_hydrothermal_per_day: float = 0.0045
    k_vanadium_per_day_per_1000ppm: float = 0.0022
    provenance_class: str = "SYNTHETIC"


@dataclass
class FCCEcatState:
    ni_ppmw: float = 450.0
    v_ppmw: float = 950.0
    activity: float = 0.72
    elapsed_days: float = 0.0


class FCCEcatDeactivationModel:
    """Dynamic FCC equilibrium catalyst Ni/V metals balance and MAT activity decay."""

    def __init__(self, config: FCCEcatConfig | None = None, initial_state: FCCEcatState | None = None) -> None:
        self.cfg = config or FCCEcatConfig()
        self.state = initial_state or FCCEcatState()

    def _derivs(
        self,
        ni: float,
        v: float,
        act: float,
        *,
        feed_t_per_day: float,
        feed_ni_ppmw: float,
        feed_v_ppmw: float,
        makeup_t_per_day: float,
    ) -> tuple[float, float, float]:
        inv = self.cfg.inventory_tonnes
        d_ni = (feed_t_per_day * feed_ni_ppmw - makeup_t_per_day * ni) / inv
        d_v = (feed_t_per_day * feed_v_ppmw - makeup_t_per_day * v) / inv
        d_act = (
            (makeup_t_per_day / inv) * (self.cfg.fresh_activity - act)
            - self.cfg.k_hydrothermal_per_day * act
            - self.cfg.k_vanadium_per_day_per_1000ppm * (v / 1000.0) * act
        )
        return d_ni, d_v, d_act

    def step_days(
        self,
        dt_days: float,
        *,
        feed_t_per_day: float,
        feed_ni_ppmw: float,
        feed_v_ppmw: float,
        makeup_t_per_day: float,
    ) -> dict[str, float]:
        if dt_days <= 0.0 or feed_t_per_day < 0.0 or makeup_t_per_day <= 0.0:
            raise ValueError("Invalid FCC ECAT step inputs")
        if feed_ni_ppmw < 0.0 or feed_v_ppmw < 0.0:
            raise ValueError("Feed Ni/V metals must be non-negative")

        ni0, v0, a0 = self.state.ni_ppmw, self.state.v_ppmw, self.state.activity
        kw = dict(
            feed_t_per_day=feed_t_per_day,
            feed_ni_ppmw=feed_ni_ppmw,
            feed_v_ppmw=feed_v_ppmw,
            makeup_t_per_day=makeup_t_per_day,
        )
        k1 = self._derivs(ni0, v0, a0, **kw)
        k2 = self._derivs(ni0 + 0.5 * dt_days * k1[0], v0 + 0.5 * dt_days * k1[1], a0 + 0.5 * dt_days * k1[2], **kw)
        k3 = self._derivs(ni0 + 0.5 * dt_days * k2[0], v0 + 0.5 * dt_days * k2[1], a0 + 0.5 * dt_days * k2[2], **kw)
        k4 = self._derivs(ni0 + dt_days * k3[0], v0 + dt_days * k3[1], a0 + dt_days * k3[2], **kw)

        ni1 = max(0.0, ni0 + (dt_days / 6.0) * (k1[0] + 2.0 * k2[0] + 2.0 * k3[0] + k4[0]))
        v1 = max(0.0, v0 + (dt_days / 6.0) * (k1[1] + 2.0 * k2[1] + 2.0 * k3[1] + k4[1]))
        a1 = max(0.05, min(1.0, a0 + (dt_days / 6.0) * (k1[2] + 2.0 * k2[2] + 2.0 * k3[2] + k4[2])))

        self.state.ni_ppmw = ni1
        self.state.v_ppmw = v1
        self.state.activity = a1
        self.state.elapsed_days += dt_days
        eff_metals = ni1 + 0.25 * v1
        h2_coke_factor = 1.0 + 0.00025 * eff_metals
        return {
            "elapsed_days": self.state.elapsed_days,
            "ni_ppmw": ni1,
            "v_ppmw": v1,
            "activity": a1,
            "effective_metals_ppmw": eff_metals,
            "h2_coke_selectivity_factor": h2_coke_factor,
        }


# ---------------------------------------------------------------------------
# 4. Tabulated Peng-Robinson Thermo (MIT-licensed `thermo` + `chemicals`)
# ---------------------------------------------------------------------------


DEFAULT_PR_COMPONENTS: tuple[str, ...] = (
    "n-butane",
    "n-hexane",
    "n-octane",
    "n-decane",
    "n-dodecane",
    "n-hexadecane",
)
DEFAULT_PR_MOLE_FRACTIONS: tuple[float, ...] = (0.10, 0.18, 0.22, 0.20, 0.18, 0.12)


class TabulatedPengRobinsonThermo:
    """Tabulated 2D (T, ln P) Peng-Robinson VLE property table built from MIT `thermo` + `chemicals`."""

    def __init__(
        self,
        *,
        components: Sequence[str] = DEFAULT_PR_COMPONENTS,
        zs: Sequence[float] = DEFAULT_PR_MOLE_FRACTIONS,
        t_min_k: float = 360.0,
        t_max_k: float = 640.0,
        n_t: int = 45,
        p_min_pa: float = 1.0e5,
        p_max_pa: float = 25.0e5,
        n_p: int = 21,
    ) -> None:
        import chemicals as chemicals_pkg
        import thermo as thermo_pkg
        from thermo import CEOSGas, CEOSLiquid, ChemicalConstantsPackage, FlashVL, PRMIX

        z_arr = [float(z) for z in zs]
        if len(components) != len(z_arr) or not components:
            raise ValueError("components and zs must have equal non-zero length")
        if abs(sum(z_arr) - 1.0) > 1e-12 or any(z < 0.0 for z in z_arr):
            raise ValueError("zs must be non-negative and sum to 1.0")
        if n_t < 5 or n_p < 5 or t_max_k <= t_min_k or p_max_pa <= p_min_pa or p_min_pa <= 0.0:
            raise ValueError("Invalid Peng-Robinson table grid specification")

        self.thermo_version = str(getattr(thermo_pkg, "__version__", "unknown"))
        self.chemicals_version = str(getattr(chemicals_pkg, "__version__", "unknown"))
        self.components = tuple(components)
        self.zs = tuple(z_arr)
        self.t_grid_k = np.linspace(t_min_k, t_max_k, n_t, dtype=float)
        self.p_grid_pa = np.geomspace(p_min_pa, p_max_pa, n_p, dtype=float)
        self.ln_p_grid = np.log(self.p_grid_pa)

        constants, properties = ChemicalConstantsPackage.from_IDs(list(self.components))
        eos_kwargs = {"Pcs": constants.Pcs, "Tcs": constants.Tcs, "omegas": constants.omegas}
        gas = CEOSGas(PRMIX, eos_kwargs, HeatCapacityGases=properties.HeatCapacityGases)
        liquid = CEOSLiquid(PRMIX, eos_kwargs, HeatCapacityGases=properties.HeatCapacityGases)
        self._flasher = FlashVL(constants, properties, liquid=liquid, gas=gas)

        vf_grid = np.zeros((n_t, n_p), dtype=float)
        h_grid = np.zeros((n_t, n_p), dtype=float)
        rho_grid = np.zeros((n_t, n_p), dtype=float)

        for i, t_k in enumerate(self.t_grid_k):
            for j, p_pa in enumerate(self.p_grid_pa):
                res = self._flasher.flash(T=float(t_k), P=float(p_pa), zs=list(self.zs))
                vf_grid[i, j] = float(res.VF)
                h_grid[i, j] = float(res.H())
                rho_grid[i, j] = float(res.rho_mass())

        self.vf_grid = vf_grid
        self.h_grid_j_mol = h_grid
        self.rho_grid_kg_m3 = rho_grid
        self.h_span_j_mol = float(np.max(h_grid) - np.min(h_grid))

        self._vf_interp = RegularGridInterpolator((self.t_grid_k, self.ln_p_grid), vf_grid, bounds_error=True)
        self._h_interp = RegularGridInterpolator((self.t_grid_k, self.ln_p_grid), h_grid, bounds_error=True)
        self._ln_rho_interp = RegularGridInterpolator(
            (self.t_grid_k, self.ln_p_grid), np.log(np.maximum(rho_grid, 1e-12)), bounds_error=True
        )

    @property
    def bounds(self) -> dict[str, float]:
        return {
            "t_min_k": float(self.t_grid_k[0]),
            "t_max_k": float(self.t_grid_k[-1]),
            "p_min_pa": float(self.p_grid_pa[0]),
            "p_max_pa": float(self.p_grid_pa[-1]),
        }

    def lookup(self, t_k: float, p_pa: float) -> dict[str, float]:
        """Fail-closed bilinear table lookup in (T, ln P) inside the registered box."""
        if not (math.isfinite(t_k) and math.isfinite(p_pa)):
            raise ValueError(f"Non-finite (T, P) lookup input: T={t_k}, P={p_pa}")
        if not (self.t_grid_k[0] <= t_k <= self.t_grid_k[-1]):
            raise ValueError(f"Temperature {t_k} K outside Peng-Robinson table [{self.t_grid_k[0]}, {self.t_grid_k[-1]}]")
        if not (self.p_grid_pa[0] <= p_pa <= self.p_grid_pa[-1]):
            raise ValueError(f"Pressure {p_pa} Pa outside Peng-Robinson table [{self.p_grid_pa[0]}, {self.p_grid_pa[-1]}]")
        pt = np.array([[float(t_k), math.log(float(p_pa))]], dtype=float)
        return {
            "t_k": float(t_k),
            "p_pa": float(p_pa),
            "vapor_fraction": float(self._vf_interp(pt)[0]),
            "enthalpy_j_mol": float(self._h_interp(pt)[0]),
            "density_kg_m3": float(math.exp(float(self._ln_rho_interp(pt)[0]))),
        }

    def flash_exact(self, t_k: float, p_pa: float) -> dict[str, float]:
        """Direct live Peng-Robinson FlashVL evaluation for off-grid accuracy cross-checks."""
        res = self._flasher.flash(T=float(t_k), P=float(p_pa), zs=list(self.zs))
        return {
            "t_k": float(t_k),
            "p_pa": float(p_pa),
            "vapor_fraction": float(res.VF),
            "enthalpy_j_mol": float(res.H()),
            "density_kg_m3": float(res.rho_mass()),
        }


# ---------------------------------------------------------------------------
# 5. PO-19 Tank Certification & Make-Before-Break Crude-Switch State Machine
# ---------------------------------------------------------------------------


class PO19SafetyViolation(RuntimeError):
    """Raised fail-closed on any transition violating PO-19 Quint preconditions or invariants."""


@dataclass
class PO19State:
    """Exact mirror of `verification/quint/po19_tank_cert_and_crude_switch.qnt` state variables."""

    t1_state: str
    t1_certified: bool
    t1_receiving: bool
    t1_valve_open: bool
    t1_dispatch_open: bool
    t2_state: str
    t2_certified: bool
    t2_receiving: bool
    t2_valve_open: bool
    t2_dispatch_open: bool
    cdu_running: bool
    switch_state: str
    switch_from: int
    switch_to: int
    active_switches: int
    switch_age: int


class PO19TankCertAndCrudeSwitchSM:
    """Python implementation mirroring all 20 actions & 5 invariants of PO-19 Quint spec."""

    MAX_SWITCH_STEPS: int = 4

    def __init__(self, initial_feeder: int = 1) -> None:
        if initial_feeder not in (1, 2):
            raise ValueError(f"initial_feeder must be 1 or 2, got {initial_feeder}")
        self.state = PO19State(
            t1_state="FEEDING" if initial_feeder == 1 else "RECEIVING",
            t1_certified=(initial_feeder == 1),
            t1_receiving=(initial_feeder != 1),
            t1_valve_open=(initial_feeder == 1),
            t1_dispatch_open=False,
            t2_state="FEEDING" if initial_feeder == 2 else "RECEIVING",
            t2_certified=(initial_feeder == 2),
            t2_receiving=(initial_feeder != 2),
            t2_valve_open=(initial_feeder == 2),
            t2_dispatch_open=False,
            cdu_running=True,
            switch_state="IDLE",
            switch_from=0,
            switch_to=0,
            active_switches=0,
            switch_age=0,
        )
        self.history: list[str] = [f"init(feeder={initial_feeder})"]
        self.assert_invariants()

    @staticmethod
    def is_switch_active(st: str) -> bool:
        return st in ("LINED_UP", "OVERLAP_OPEN")

    def check_invariants(self) -> dict[str, bool]:
        s = self.state
        no_uncert = (
            (not (s.t1_valve_open or s.t1_dispatch_open or s.t1_state == "FEEDING") or s.t1_certified)
            and (not (s.t2_valve_open or s.t2_dispatch_open or s.t2_state == "FEEDING") or s.t2_certified)
        )
        cdu_open = (not s.cdu_running) or (s.t1_valve_open or s.t2_valve_open)
        active = self.is_switch_active(s.switch_state)
        one_switch = (
            0 <= s.active_switches <= 1
            and ((not active) or (s.active_switches == 1 and s.switch_from != s.switch_to and s.switch_from != 0 and s.switch_to != 0))
            and (active or (s.active_switches == 0 and s.switch_from == 0 and s.switch_to == 0))
        )
        no_recv_feed = (
            not (s.t1_receiving and (s.t1_valve_open or s.t1_dispatch_open))
            and not (s.t2_receiving and (s.t2_valve_open or s.t2_dispatch_open))
        )
        bounded = (
            0 <= s.switch_age <= self.MAX_SWITCH_STEPS
            and (s.switch_state != "LINED_UP" or s.switch_age <= self.MAX_SWITCH_STEPS - 2)
            and (s.switch_state != "OVERLAP_OPEN" or s.switch_age <= self.MAX_SWITCH_STEPS - 1)
            and (s.switch_age != self.MAX_SWITCH_STEPS or s.switch_state in ("COMPLETE", "ABORTED"))
        )
        return {
            "no_uncertified_tank_feeds_or_dispatches": no_uncert,
            "cdu_always_has_open_feed_tank": cdu_open,
            "at_most_one_switch_active": one_switch,
            "no_simultaneous_receive_and_feed": no_recv_feed,
            "switch_bounded_completion_or_abort": bounded,
        }

    def assert_invariants(self) -> None:
        invs = self.check_invariants()
        failed = [k for k, ok in invs.items() if not ok]
        if failed:
            raise PO19SafetyViolation(f"PO-19 invariant violation: {failed} in state={self.state}")

    def _require(self, cond: bool, msg: str) -> None:
        if not cond:
            raise PO19SafetyViolation(msg)

    def start_receive(self, tank: int) -> None:
        s = self.state
        self._require(not self.is_switch_active(s.switch_state), "Cannot start receive during active switch")
        if tank == 1:
            self._require(
                not s.t1_valve_open and not s.t1_dispatch_open and s.t1_state not in ("FEEDING", "RECEIVING"),
                "Tank 1 cannot start receive while feeding, open, or already receiving",
            )
            s.t1_state, s.t1_certified, s.t1_receiving = "RECEIVING", False, True
            s.t1_valve_open, s.t1_dispatch_open = False, False
        elif tank == 2:
            self._require(
                not s.t2_valve_open and not s.t2_dispatch_open and s.t2_state not in ("FEEDING", "RECEIVING"),
                "Tank 2 cannot start receive while feeding, open, or already receiving",
            )
            s.t2_state, s.t2_certified, s.t2_receiving = "RECEIVING", False, True
            s.t2_valve_open, s.t2_dispatch_open = False, False
        else:
            raise ValueError(f"Unknown tank {tank}")
        self.history.append(f"t{tank}_start_receive")
        self.assert_invariants()

    def finish_receive(self, tank: int) -> None:
        s = self.state
        self._require(not self.is_switch_active(s.switch_state), "Cannot finish receive during active switch")
        if tank == 1:
            self._require(s.t1_state == "RECEIVING", "Tank 1 must be RECEIVING")
            s.t1_state, s.t1_certified, s.t1_receiving = "SETTLING", False, False
        elif tank == 2:
            self._require(s.t2_state == "RECEIVING", "Tank 2 must be RECEIVING")
            s.t2_state, s.t2_certified, s.t2_receiving = "SETTLING", False, False
        else:
            raise ValueError(f"Unknown tank {tank}")
        self.history.append(f"t{tank}_finish_receive")
        self.assert_invariants()

    def take_sample(self, tank: int) -> None:
        s = self.state
        self._require(not self.is_switch_active(s.switch_state), "Cannot sample during active switch")
        if tank == 1:
            self._require(s.t1_state == "SETTLING", "Tank 1 must be SETTLING")
            s.t1_state = "SAMPLED"
        elif tank == 2:
            self._require(s.t2_state == "SETTLING", "Tank 2 must be SETTLING")
            s.t2_state = "SAMPLED"
        else:
            raise ValueError(f"Unknown tank {tank}")
        self.history.append(f"t{tank}_take_sample")
        self.assert_invariants()

    def assay_result(self, tank: int, *, pass_spec: bool) -> None:
        s = self.state
        self._require(not self.is_switch_active(s.switch_state), "Cannot record assay during active switch")
        if tank == 1:
            self._require(s.t1_state in ("SAMPLED", "QUALITY_HOLD"), "Tank 1 must be SAMPLED or QUALITY_HOLD")
            s.t1_state = "CERTIFIED" if pass_spec else "QUALITY_HOLD"
            s.t1_certified = bool(pass_spec)
        elif tank == 2:
            self._require(s.t2_state in ("SAMPLED", "QUALITY_HOLD"), "Tank 2 must be SAMPLED or QUALITY_HOLD")
            s.t2_state = "CERTIFIED" if pass_spec else "QUALITY_HOLD"
            s.t2_certified = bool(pass_spec)
        else:
            raise ValueError(f"Unknown tank {tank}")
        self.history.append(f"t{tank}_assay_result({pass_spec})")
        self.assert_invariants()

    def toggle_dispatch(self, tank: int, *, open_req: bool) -> None:
        s = self.state
        self._require(not self.is_switch_active(s.switch_state), "Cannot toggle dispatch during active switch")
        if tank == 1:
            self._require(not s.t1_receiving, "Tank 1 cannot toggle dispatch while receiving")
            if open_req:
                self._require(s.t1_certified and s.t1_state == "CERTIFIED", "Tank 1 must be CERTIFIED to dispatch")
            s.t1_dispatch_open = bool(open_req)
        elif tank == 2:
            self._require(not s.t2_receiving, "Tank 2 cannot toggle dispatch while receiving")
            if open_req:
                self._require(s.t2_certified and s.t2_state == "CERTIFIED", "Tank 2 must be CERTIFIED to dispatch")
            s.t2_dispatch_open = bool(open_req)
        else:
            raise ValueError(f"Unknown tank {tank}")
        self.history.append(f"toggle_t{tank}_dispatch({open_req})")
        self.assert_invariants()

    def line_up_switch(self, *, from_tank: int, to_tank: int) -> None:
        s = self.state
        self._require(
            not self.is_switch_active(s.switch_state) and s.active_switches == 0,
            "Another crude switch is already active (PO-19 at_most_one_switch_active)",
        )
        if (from_tank, to_tank) == (1, 2):
            self._require(s.t1_state == "FEEDING" and s.t1_valve_open, "Outgoing Tank 1 must be actively feeding")
            self._require(
                s.t2_certified and s.t2_state == "CERTIFIED" and not s.t2_receiving and not s.t2_dispatch_open,
                "Incoming Tank 2 must be CERTIFIED, not receiving, and dispatch closed",
            )
        elif (from_tank, to_tank) == (2, 1):
            self._require(s.t2_state == "FEEDING" and s.t2_valve_open, "Outgoing Tank 2 must be actively feeding")
            self._require(
                s.t1_certified and s.t1_state == "CERTIFIED" and not s.t1_receiving and not s.t1_dispatch_open,
                "Incoming Tank 1 must be CERTIFIED, not receiving, and dispatch closed",
            )
        else:
            raise PO19SafetyViolation(f"Invalid switch pair {from_tank}->{to_tank}")
        s.switch_state = "LINED_UP"
        s.switch_from = from_tank
        s.switch_to = to_tank
        s.active_switches += 1
        s.switch_age = 1
        self.history.append(f"line_up_switch_{from_tank}_to_{to_tank}")
        self.assert_invariants()

    def switch_equalize_hold(self) -> None:
        s = self.state
        ok = (
            (s.switch_state == "LINED_UP" and s.switch_age < self.MAX_SWITCH_STEPS - 2)
            or (s.switch_state == "OVERLAP_OPEN" and s.switch_age < self.MAX_SWITCH_STEPS - 1)
        )
        self._require(ok, "Switch equalize hold would violate MAX_SWITCH_STEPS bounded liveness")
        s.switch_age += 1
        self.history.append("switch_equalize_hold")
        self.assert_invariants()

    def open_incoming_overlap(self) -> None:
        s = self.state
        self._require(
            s.switch_state == "LINED_UP" and s.switch_age < self.MAX_SWITCH_STEPS - 1,
            "open_incoming_overlap requires LINED_UP within bounded step budget",
        )
        if s.switch_to == 1:
            s.t1_valve_open = True
            s.t1_state = "FEEDING"
        else:
            s.t2_valve_open = True
            s.t2_state = "FEEDING"
        s.switch_state = "OVERLAP_OPEN"
        s.switch_age += 1
        self.history.append("open_incoming_overlap")
        self.assert_invariants()

    def complete_switch(self) -> None:
        s = self.state
        self._require(
            s.switch_state == "OVERLAP_OPEN"
            and s.switch_age < self.MAX_SWITCH_STEPS
            and s.t1_valve_open
            and s.t2_valve_open,
            "complete_switch requires OVERLAP_OPEN with both valves open (make-before-break)",
        )
        if s.switch_from == 1:
            s.t1_valve_open = False
            s.t1_state = "CERTIFIED"
            s.t2_valve_open = True
            s.t2_state = "FEEDING"
        else:
            s.t2_valve_open = False
            s.t2_state = "CERTIFIED"
            s.t1_valve_open = True
            s.t1_state = "FEEDING"
        s.switch_state = "COMPLETE"
        s.switch_from = 0
        s.switch_to = 0
        s.active_switches -= 1
        s.switch_age += 1
        self.history.append("complete_switch")
        self.assert_invariants()

    def abort_switch(self) -> None:
        s = self.state
        self._require(
            self.is_switch_active(s.switch_state) and s.switch_age < self.MAX_SWITCH_STEPS,
            "abort_switch requires an active switch within step budget",
        )
        s.t1_valve_open = s.switch_from == 1
        s.t2_valve_open = s.switch_from == 2
        s.t1_state = "FEEDING" if s.switch_from == 1 else "CERTIFIED"
        s.t2_state = "FEEDING" if s.switch_from == 2 else "CERTIFIED"
        s.switch_state = "ABORTED"
        s.switch_from = 0
        s.switch_to = 0
        s.active_switches -= 1
        s.switch_age += 1
        self.history.append("abort_switch")
        self.assert_invariants()


# ---------------------------------------------------------------------------
# 6. Primary OBSERVED Equinor Hold-Out Assays & Independent Multi-Stream Stoichiometry
# ---------------------------------------------------------------------------

CDU_CUT_NAMES: tuple[str, ...] = tuple(name for name, _ in CDU_CUT_MAP)
# Physical fractionation propensity weights for heteroatoms & hydrogen across boiling cuts
_CUT_S_PROPENSITY: tuple[float, ...] = (0.005, 0.02, 0.08, 0.25, 0.70, 1.45, 2.35)
_CUT_N_PROPENSITY: tuple[float, ...] = (0.001, 0.005, 0.03, 0.15, 0.55, 1.55, 2.80)
_CUT_O_PROPENSITY: tuple[float, ...] = (0.01, 0.04, 0.10, 0.30, 0.75, 1.40, 2.30)
_CUT_H_PROPENSITY: tuple[float, ...] = (1.35, 1.24, 1.12, 1.04, 0.98, 0.90, 0.80)


@dataclass(frozen=True)
class CrudeElementalAssay:
    """Whole-crude physical & exact C/H/S/N/O elemental composition."""

    assay_id: str
    name: str
    api_gravity: float
    c_wt_frac: float
    h_wt_frac: float
    s_wt_frac: float
    n_wt_frac: float
    o_wt_frac: float
    ccr_wt_pct: float
    ni_ppmw: float
    v_ppmw: float
    cut_yields_wt_frac: tuple[float, ...]  # 7 cuts matching CDU_CUT_NAMES, summing to 1.0
    fouling_multiplier: float
    provenance_class: str = "SYNTHETIC"
    source_reference: str = ""
    raw_xlsx_sha256: str = ""

    def __post_init__(self) -> None:
        total = self.c_wt_frac + self.h_wt_frac + self.s_wt_frac + self.n_wt_frac + self.o_wt_frac
        if abs(total - 1.0) > 1e-12:
            raise ValueError(f"Assay {self.assay_id} C/H/S/N/O sum={total} != 1.0")
        if len(self.cut_yields_wt_frac) != len(CDU_CUT_NAMES):
            raise ValueError(f"Assay {self.assay_id} must define {len(CDU_CUT_NAMES)} CDU cuts")
        if abs(sum(self.cut_yields_wt_frac) - 1.0) > 1e-12 or any(y < 0.0 for y in self.cut_yields_wt_frac):
            raise ValueError(f"Assay {self.assay_id} cut yields must be non-negative and sum to 1.0")

    @property
    def sg_60_60(self) -> float:
        return api_to_sg_60_60(self.api_gravity)

    @property
    def vgo_wt_frac(self) -> float:
        return self.cut_yields_wt_frac[5]

    @property
    def resid_wt_frac(self) -> float:
        return self.cut_yields_wt_frac[6]

    @property
    def element_vector(self) -> dict[str, float]:
        return {
            "mass": 1.0,
            "C": self.c_wt_frac,
            "H": self.h_wt_frac,
            "S": self.s_wt_frac,
            "N": self.n_wt_frac,
            "O": self.o_wt_frac,
        }


def _load_equinor_vintage_bundle(
    vintage_path: Path = EQUINOR_VINTAGE_PATH,
) -> tuple[dict[str, CrudeElementalAssay], dict[str, Any]]:
    raw = json.loads(vintage_path.read_text(encoding="utf-8"))
    if raw.get("manifest_sha256") != canonical_json_sha256(raw, exclude_key="manifest_sha256"):
        raise ValueError(f"Equinor vintage manifest digest mismatch at {vintage_path}")
    if raw.get("provenance_class") != "OBSERVED":
        raise ValueError(f"Expected OBSERVED Equinor vintage manifest, got {raw.get('provenance_class')!r}")

    out: dict[str, CrudeElementalAssay] = {}
    for key in ("bakken", "mars", "southern_green_canyon"):
        entry = raw["assays"][key]
        wm = entry["derived_wm3_assay"]
        out[key] = CrudeElementalAssay(
            assay_id=str(wm["assay_id"]),
            name=str(wm["name"]),
            api_gravity=float(wm["api_gravity"]),
            c_wt_frac=float(wm["c_wt_frac"]),
            h_wt_frac=float(wm["h_wt_frac"]),
            s_wt_frac=float(wm["s_wt_frac"]),
            n_wt_frac=float(wm["n_wt_frac"]),
            o_wt_frac=float(wm["o_wt_frac"]),
            ccr_wt_pct=float(wm["ccr_wt_pct"]),
            ni_ppmw=float(wm["ni_ppmw"]),
            v_ppmw=float(wm["v_ppmw"]),
            cut_yields_wt_frac=tuple(float(x) for x in wm["cut_yields_wt_frac"]),
            fouling_multiplier=float(wm["fouling_multiplier"]),
            provenance_class="OBSERVED",
            source_reference=str(entry["metadata"]["reference"]),
            raw_xlsx_sha256=str(entry["raw_xlsx_sha256"]),
        )
    meta = {
        "path": "fixtures/golden/equinor_crude_assays_vintage.json",
        "manifest_sha256": str(raw["manifest_sha256"]),
        "r2_bucket": raw.get("r2_bucket"),
        "upload_status": str(raw["upload_status"]),
    }
    return out, meta


def load_equinor_observed_assays(
    vintage_path: Path = EQUINOR_VINTAGE_PATH,
) -> dict[str, CrudeElementalAssay]:
    """Load and digest-verify pinned primary OBSERVED Equinor Mars, Bakken, and SGC assays."""
    assays, _meta = _load_equinor_vintage_bundle(vintage_path)
    return assays


_EQUINOR_OBSERVED_ASSAYS, EQUINOR_VINTAGE_METADATA = _load_equinor_vintage_bundle()
EQUINOR_BAKKEN_OBSERVED: CrudeElementalAssay = _EQUINOR_OBSERVED_ASSAYS["bakken"]
EQUINOR_MARS_OBSERVED: CrudeElementalAssay = _EQUINOR_OBSERVED_ASSAYS["mars"]
EQUINOR_SGC_OBSERVED: CrudeElementalAssay = _EQUINOR_OBSERVED_ASSAYS["southern_green_canyon"]
EQUINOR_HOLDOUT_REFERENCES: tuple[str, ...] = (
    EQUINOR_MARS_OBSERVED.source_reference,
    EQUINOR_BAKKEN_OBSERVED.source_reference,
    EQUINOR_SGC_OBSERVED.source_reference,
)


def blend_assays_by_mass(assays: Sequence[tuple[CrudeElementalAssay, float]]) -> CrudeElementalAssay:
    """Exact mass-weighted blend of crude assays preserving C/H/S/N/O and 7-cut yield sums."""
    total_w = sum(w for _, w in assays)
    if total_w <= 0.0 or any(w < 0.0 for _, w in assays):
        raise ValueError("Blend weights must be non-negative with positive sum")
    ws = [w / total_w for _, w in assays]
    inv_sg = sum(w / a.sg_60_60 for (a, _), w in zip(assays, ws))
    sg_blend = 1.0 / inv_sg
    api_blend = (141.5 / sg_blend) - 131.5

    c = sum(w * a.c_wt_frac for (a, _), w in zip(assays, ws))
    h = sum(w * a.h_wt_frac for (a, _), w in zip(assays, ws))
    s = sum(w * a.s_wt_frac for (a, _), w in zip(assays, ws))
    n = sum(w * a.n_wt_frac for (a, _), w in zip(assays, ws))
    o = 1.0 - (c + h + s + n)
    raw_cuts = [sum(w * a.cut_yields_wt_frac[i] for (a, _), w in zip(assays, ws)) for i in range(len(CDU_CUT_NAMES))]
    raw_cuts[-1] = 1.0 - sum(raw_cuts[:-1])
    refs = "+".join(a.source_reference or a.assay_id for a, _ in assays)
    return CrudeElementalAssay(
        assay_id="HOLDOUT-DERIVED-BLEND-EQUINOR-MARS-BAKKEN",
        name="50/50 Mass Blend of Primary OBSERVED Equinor Mars + Bakken Assays",
        api_gravity=api_blend,
        c_wt_frac=c,
        h_wt_frac=h,
        s_wt_frac=s,
        n_wt_frac=n,
        o_wt_frac=o,
        ccr_wt_pct=sum(w * a.ccr_wt_pct for (a, _), w in zip(assays, ws)),
        ni_ppmw=sum(w * a.ni_ppmw for (a, _), w in zip(assays, ws)),
        v_ppmw=sum(w * a.v_ppmw for (a, _), w in zip(assays, ws)),
        cut_yields_wt_frac=tuple(raw_cuts),
        fouling_multiplier=sum(w * a.fouling_multiplier for (a, _), w in zip(assays, ws)),
        provenance_class="DERIVED",
        source_reference=refs,
    )


def _distribute_element_by_propensity(
    cut_masses: Sequence[float],
    propensities: Sequence[float],
    total_element_mass_kg: float,
) -> list[float]:
    """Distribute an element across independent product streams proportional to mass * propensity."""
    weights = [m * p for m, p in zip(cut_masses, propensities)]
    denom = sum(weights)
    if denom <= 0.0:
        return [0.0 for _ in cut_masses]
    return [total_element_mass_kg * (w / denom) for w in weights]


def compute_cdu_independent_product_streams(
    distilled_feed_by_sp: Mapping[str, float],
    cut_yields_wt_frac: Sequence[float],
) -> dict[str, dict[str, float]]:
    """Compute 7 independent CDU distillation cut streams with physical elemental fractionation."""
    m_tot = float(distilled_feed_by_sp["mass"])
    cut_masses = [m_tot * y for y in cut_yields_wt_frac]
    h_masses = _distribute_element_by_propensity(cut_masses, _CUT_H_PROPENSITY, float(distilled_feed_by_sp["H"]))
    s_masses = _distribute_element_by_propensity(cut_masses, _CUT_S_PROPENSITY, float(distilled_feed_by_sp["S"]))
    n_masses = _distribute_element_by_propensity(cut_masses, _CUT_N_PROPENSITY, float(distilled_feed_by_sp["N"]))
    o_masses = _distribute_element_by_propensity(cut_masses, _CUT_O_PROPENSITY, float(distilled_feed_by_sp["O"]))

    streams: dict[str, dict[str, float]] = {}
    for idx, name in enumerate(CDU_CUT_NAMES):
        c_m = cut_masses[idx] - (h_masses[idx] + s_masses[idx] + n_masses[idx] + o_masses[idx])
        if c_m <= 0.0:
            raise ValueError(f"Non-physical negative carbon in CDU cut {name}: {c_m}")
        streams[name] = {
            "mass": cut_masses[idx],
            "C": c_m,
            "H": h_masses[idx],
            "S": s_masses[idx],
            "N": n_masses[idx],
            "O": o_masses[idx],
        }
    return streams


def compute_fcc_independent_product_streams(
    vgo_feed_by_sp: Mapping[str, float],
    *,
    ecat_activity: float,
    h2_coke_selectivity_factor: float,
) -> dict[str, dict[str, float]]:
    """Compute 6 independent FCC product lumps driven by ECAT activity and metals selectivity."""
    m_tot = float(vgo_feed_by_sp["mass"])
    # Higher activity boosts gasoline & LPG conversion; metals boost dry gas & coke yield
    act_shift = ecat_activity - 0.70
    coke_y = min(0.070, max(0.038, 0.048 * h2_coke_selectivity_factor))
    dry_gas_y = min(0.065, max(0.025, 0.036 * h2_coke_selectivity_factor))
    gasoline_y = min(0.54, max(0.38, 0.485 + 0.18 * act_shift - 0.5 * (coke_y - 0.048)))
    lpg_y = min(0.19, max(0.11, 0.155 + 0.06 * act_shift))
    lco_y = min(0.24, max(0.12, 0.185 - 0.14 * act_shift))
    slurry_y = 1.0 - (dry_gas_y + lpg_y + gasoline_y + lco_y + coke_y)
    if slurry_y <= 0.02:
        raise ValueError(f"FCC slurry yield collapsed to {slurry_y}")

    lump_names = ("DRY_GAS", "LPG", "FCC_NAPHTHA", "LCO", "SLURRY", "COKE_FLUE_GAS")
    yields = (dry_gas_y, lpg_y, gasoline_y, lco_y, slurry_y, coke_y)
    masses = [m_tot * y for y in yields]

    # Hydrogen enriches light cracked products; coke is hydrogen-lean (~7 wt% H) and carbon-rich
    h_prop = (1.55, 1.38, 1.08, 0.85, 0.70, 0.55)
    s_prop = (1.80, 0.05, 0.25, 1.60, 2.20, 1.90)  # H2S in dry gas + SOx in coke + aromatic S in LCO/slurry
    n_prop = (0.30, 0.01, 0.10, 0.90, 2.10, 4.50)  # Basic nitrogen concentrates in coke & slurry
    o_prop = (1.10, 0.05, 0.20, 0.90, 1.50, 2.80)

    h_m = _distribute_element_by_propensity(masses, h_prop, float(vgo_feed_by_sp["H"]))
    s_m = _distribute_element_by_propensity(masses, s_prop, float(vgo_feed_by_sp["S"]))
    n_m = _distribute_element_by_propensity(masses, n_prop, float(vgo_feed_by_sp["N"]))
    o_m = _distribute_element_by_propensity(masses, o_prop, float(vgo_feed_by_sp["O"]))

    streams: dict[str, dict[str, float]] = {}
    for idx, name in enumerate(lump_names):
        c_m = masses[idx] - (h_m[idx] + s_m[idx] + n_m[idx] + o_m[idx])
        if c_m <= 0.0:
            raise ValueError(f"Non-physical negative carbon in FCC lump {name}: {c_m}")
        streams[name] = {
            "mass": masses[idx],
            "C": c_m,
            "H": h_m[idx],
            "S": s_m[idx],
            "N": n_m[idx],
            "O": o_m[idx],
        }
    return streams


def compute_hcu_independent_product_streams(
    vgo_feed_by_sp: Mapping[str, float],
    *,
    h2_chemical_uptake_kg: float,
) -> dict[str, dict[str, float]]:
    """Compute 6 independent HCU product streams using exact H2S/NH3/H2O heteroatom stoichiometry."""
    s_in = float(vgo_feed_by_sp["S"])
    n_in = float(vgo_feed_by_sp["N"])
    o_in = float(vgo_feed_by_sp["O"])
    c_in = float(vgo_feed_by_sp["C"])
    h_in = float(vgo_feed_by_sp["H"]) + h2_chemical_uptake_kg

    # 99.2% HDS, 98.5% HDN, 99.0% HDO conversion into acid-gas/sour-water stream
    s_h2s = 0.992 * s_in
    n_nh3 = 0.985 * n_in
    o_h2o = 0.990 * o_in
    h_consumed_hetero = (
        s_h2s * (2.0 * MW_H / MW_S)
        + n_nh3 * (3.0 * MW_H / MW_N)
        + o_h2o * (2.0 * MW_H / MW_O)
    )
    acid_gas_stream = {
        "mass": s_h2s + n_nh3 + o_h2o + h_consumed_hetero,
        "C": 0.0,
        "H": h_consumed_hetero,
        "S": s_h2s,
        "N": n_nh3,
        "O": o_h2o,
    }

    rem_c = c_in
    rem_h = h_in - h_consumed_hetero
    rem_s = s_in - s_h2s
    rem_n = n_in - n_nh3
    rem_o = o_in - o_h2o
    rem_mass = rem_c + rem_h + rem_s + rem_n + rem_o
    if rem_h <= 0.0 or rem_mass <= 0.0:
        raise ValueError("Insufficient hydrogen for HCU heteroatom stoichiometry")

    hc_names = ("DRY_GAS", "LPG", "LIGHT_NAPHTHA", "HEAVY_NAPHTHA", "JET_ULSD_UCO")
    hc_yields = (0.015, 0.045, 0.110, 0.190, 0.640)
    hc_masses = [rem_mass * y for y in hc_yields]
    h_m = _distribute_element_by_propensity(hc_masses, (1.40, 1.25, 1.10, 1.02, 0.94), rem_h)
    s_m = _distribute_element_by_propensity(hc_masses, (0.05, 0.05, 0.10, 0.25, 1.45), rem_s)
    n_m = _distribute_element_by_propensity(hc_masses, (0.01, 0.01, 0.05, 0.20, 1.50), rem_n)
    o_m = _distribute_element_by_propensity(hc_masses, (0.05, 0.05, 0.10, 0.25, 1.45), rem_o)

    streams: dict[str, dict[str, float]] = {"H2S_NH3_H2O_ACID_GAS": acid_gas_stream}
    for idx, name in enumerate(hc_names):
        c_m = hc_masses[idx] - (h_m[idx] + s_m[idx] + n_m[idx] + o_m[idx])
        if c_m <= 0.0:
            raise ValueError(f"Non-physical negative carbon in HCU stream {name}: {c_m}")
        streams[name] = {
            "mass": hc_masses[idx],
            "C": c_m,
            "H": h_m[idx],
            "S": s_m[idx],
            "N": n_m[idx],
            "O": o_m[idx],
        }
    return streams


def _sum_streams(streams: Mapping[str, Mapping[str, float]]) -> dict[str, float]:
    return {sp: sum(float(st[sp]) for st in streams.values()) for sp in ELEMENTS_CHSNO}


def _species_balance_record(
    control_volume_id: str,
    *,
    in_by_sp: Mapping[str, float],
    out_by_sp: Mapping[str, float],
    accum_by_sp: Mapping[str, float],
    loss_by_sp: Mapping[str, float],
) -> dict[str, Any]:
    return {
        "control_volume_id": control_volume_id,
        "mass_thru_kg": float(in_by_sp["mass"]),
        "balances": {
            sp: {
                "in_kg": float(in_by_sp[sp]),
                "out_kg": float(out_by_sp[sp]),
                "accum_kg": float(accum_by_sp[sp]),
                "loss_kg": float(loss_by_sp[sp]),
            }
            for sp in ELEMENTS_CHSNO
        },
    }


def simulate_wm3_plantwide_campaign(
    *,
    horizon_days: int = 180,
    switch_day: int = 90,
    cleaning_day: int = 120,
    nominal_charge_bbl_per_day: float = 180_000.0,
    fcc_makeup_t_per_day: float = 2.4,
    pr_thermo: TabulatedPengRobinsonThermo | None = None,
    cdu_flash_pressure_pa: float = 12.0e5,
) -> dict[str, Any]:
    """Run a 180-day multi-month plantwide aging campaign with PO-19 switch & PR CDU flash.

    Days 0..switch_day-1: Tank 1 feeds 50/50 mass blend of primary OBSERVED Equinor Mars + Bakken assays.
    Day switch_day: Tank 2 finishes receiving 100% primary OBSERVED Equinor SGC assay, settles, samples,
    certifies, and completes PO-19 make-before-break switch (IDLE -> LINED_UP -> OVERLAP_OPEN -> COMPLETE).
    Day cleaning_day: Scheduled crude preheat exchanger cleaning restores clean U_0 and CDU flash VF.
    Computes independent multi-product stream elemental balances for CDU-100 (7 cuts),
    FCC-4A (6 lumps), HCU-4B (6 hydroprocessed streams), and PLANTWIDE-REFA.
    """
    if not (10 <= switch_day < cleaning_day < horizon_days):
        raise ValueError("Require 10 <= switch_day < cleaning_day < horizon_days")

    mars_bakken = blend_assays_by_mass([(EQUINOR_MARS_OBSERVED, 0.5), (EQUINOR_BAKKEN_OBSERVED, 0.5)])
    sgc = EQUINOR_SGC_OBSERVED
    thermo_tbl = pr_thermo or TabulatedPengRobinsonThermo()

    preheat = EbertPanchalPreheatTrain()
    hcu = HydroprocessingWABTAgingModel(
        HydroprocessingWABTConfig(
            unit_id="4B",
            sor_wabt_c=372.0,
            eor_wabt_c=415.0,
            base_aging_c_per_1000h=2.40,
            ref_sulfur_wt_pct=1.50,
            sulfur_sensitivity=0.25,
        )
    )
    dht = HydroprocessingWABTAgingModel(
        HydroprocessingWABTConfig(
            unit_id="5A",
            sor_wabt_c=335.0,
            eor_wabt_c=385.0,
            base_aging_c_per_1000h=1.80,
            ref_sulfur_wt_pct=1.50,
            sulfur_sensitivity=0.20,
        )
    )
    fcc = FCCEcatDeactivationModel()
    po19 = PO19TankCertAndCrudeSwitchSM(initial_feeder=1)

    cv_ids = ("CDU-100", "FCC-4A", "HCU-4B", "PLANTWIDE-REFA")
    in_acc = {cv: {sp: 0.0 for sp in ELEMENTS_CHSNO} for cv in cv_ids}
    out_acc = {cv: {sp: 0.0 for sp in ELEMENTS_CHSNO} for cv in cv_ids}
    loss_acc = {cv: {sp: 0.0 for sp in ELEMENTS_CHSNO} for cv in cv_ids}

    header_holdup_kg = 2_000_000.0
    holdup_init = {sp: header_holdup_kg * mars_bakken.element_vector[sp] for sp in ELEMENTS_CHSNO}
    holdup_curr = dict(holdup_init)

    cdu_loss_frac = 0.0020
    h2_uptake_hcu_frac = 0.020

    daily_records: list[dict[str, Any]] = []
    pre_switch_snapshot: dict[str, Any] = {}
    post_switch_snapshot: dict[str, Any] = {}
    pre_clean_t_furnace_c: float | None = None
    post_clean_t_furnace_c: float | None = None
    pre_clean_flash_vf: float | None = None
    post_clean_flash_vf: float | None = None

    for day in range(horizon_days):
        if day == switch_day:
            po19.finish_receive(2)
            po19.take_sample(2)
            po19.assay_result(2, pass_spec=True)
            po19.line_up_switch(from_tank=1, to_tank=2)
            po19.open_incoming_overlap()
            po19.complete_switch()

        if day == cleaning_day:
            pre_clean_t_furnace_c = preheat.furnace_inlet_temp_c()
            pre_clean_flash_vf = thermo_tbl.lookup(pre_clean_t_furnace_c + 273.15, cdu_flash_pressure_pa)["vapor_fraction"]
            preheat.clean_exchanger(recovery_fraction=1.0)
            post_clean_t_furnace_c = preheat.furnace_inlet_temp_c()
            post_clean_flash_vf = thermo_tbl.lookup(post_clean_t_furnace_c + 273.15, cdu_flash_pressure_pa)["vapor_fraction"]

        assay = mars_bakken if day < switch_day else sgc
        crude_mass_kg = bbl_to_mass_kg(nominal_charge_bbl_per_day, assay.sg_60_60)
        s_wt_pct = assay.s_wt_frac * 100.0

        ph_res = preheat.step_days(1.0, crude_fouling_multiplier=assay.fouling_multiplier)
        # Couple tabulated Peng-Robinson thermo directly to the CDU flash zone at furnace inlet T
        flash_props = thermo_tbl.lookup(ph_res["t_furnace_in_c"] + 273.15, cdu_flash_pressure_pa)
        hcu_res = hcu.step_hours(24.0, feed_sulfur_wt_pct=s_wt_pct)
        dht_res = dht.step_hours(24.0, feed_sulfur_wt_pct=s_wt_pct)

        # Header holdup shift on crude switch
        crude_in_sp = {sp: crude_mass_kg * assay.element_vector[sp] for sp in ELEMENTS_CHSNO}
        cdu_loss_sp = {sp: cdu_loss_frac * crude_in_sp[sp] for sp in ELEMENTS_CHSNO}
        holdup_target = {sp: header_holdup_kg * assay.element_vector[sp] for sp in ELEMENTS_CHSNO}
        delta_holdup = {sp: holdup_target[sp] - holdup_curr[sp] for sp in ELEMENTS_CHSNO}
        holdup_curr = holdup_target

        # Distilled feed entering CDU fractionation tower after header holdup change & column loss
        cdu_net_distilled = {sp: crude_in_sp[sp] - cdu_loss_sp[sp] - delta_holdup[sp] for sp in ELEMENTS_CHSNO}

        # 1) CDU-100 independent 7-cut distillation streams
        cdu_streams = compute_cdu_independent_product_streams(cdu_net_distilled, assay.cut_yields_wt_frac)
        cdu_out_sp = _sum_streams(cdu_streams)

        # Route VGO stream independently to FCC-4A (37.5%) and HCU-4B (62.5%)
        vgo_stream = cdu_streams["VGO"]
        fcc_feed_sp = {sp: 0.375 * vgo_stream[sp] for sp in ELEMENTS_CHSNO}
        hcu_feed_sp = {sp: 0.625 * vgo_stream[sp] for sp in ELEMENTS_CHSNO}

        # Distilled VGO carries ~2.5% of whole-crude Ni/V metals into FCC feed (>97% remains in VR)
        fcc_res = fcc.step_days(
            1.0,
            feed_t_per_day=fcc_feed_sp["mass"] / 1000.0,
            feed_ni_ppmw=0.025 * assay.ni_ppmw,
            feed_v_ppmw=0.025 * assay.v_ppmw,
            makeup_t_per_day=fcc_makeup_t_per_day,
        )

        # 2) FCC-4A independent 6-lump product streams
        fcc_streams = compute_fcc_independent_product_streams(
            fcc_feed_sp,
            ecat_activity=fcc_res["activity"],
            h2_coke_selectivity_factor=fcc_res["h2_coke_selectivity_factor"],
        )
        fcc_out_sp = _sum_streams(fcc_streams)

        # 3) HCU-4B independent 6-stream hydroprocessing stoichiometry
        h2_add_kg = h2_uptake_hcu_frac * hcu_feed_sp["mass"]
        hcu_in_sp = {
            sp: hcu_feed_sp[sp] + (h2_add_kg if sp in ("mass", "H") else 0.0)
            for sp in ELEMENTS_CHSNO
        }
        hcu_streams = compute_hcu_independent_product_streams(hcu_feed_sp, h2_chemical_uptake_kg=h2_add_kg)
        hcu_out_sp = _sum_streams(hcu_streams)

        # 4) PLANTWIDE-REFA boundary outputs: non-VGO CDU cuts + FCC 6 lumps + HCU 6 streams (all independent!)
        non_vgo_cdu_streams = {k: v for k, v in cdu_streams.items() if k != "VGO"}
        non_vgo_out_sp = _sum_streams(non_vgo_cdu_streams)
        pw_in_sp = {
            sp: crude_in_sp[sp] + (h2_add_kg if sp in ("mass", "H") else 0.0)
            for sp in ELEMENTS_CHSNO
        }
        pw_out_sp = {
            sp: non_vgo_out_sp[sp] + fcc_out_sp[sp] + hcu_out_sp[sp]
            for sp in ELEMENTS_CHSNO
        }

        for sp in ELEMENTS_CHSNO:
            in_acc["CDU-100"][sp] += crude_in_sp[sp]
            out_acc["CDU-100"][sp] += cdu_out_sp[sp]
            loss_acc["CDU-100"][sp] += cdu_loss_sp[sp]

            in_acc["FCC-4A"][sp] += fcc_feed_sp[sp]
            out_acc["FCC-4A"][sp] += fcc_out_sp[sp]

            in_acc["HCU-4B"][sp] += hcu_in_sp[sp]
            out_acc["HCU-4B"][sp] += hcu_out_sp[sp]

            in_acc["PLANTWIDE-REFA"][sp] += pw_in_sp[sp]
            out_acc["PLANTWIDE-REFA"][sp] += pw_out_sp[sp]
            loss_acc["PLANTWIDE-REFA"][sp] += cdu_loss_sp[sp]

        rec = {
            "day": day,
            "assay_id": assay.assay_id,
            "t_furnace_in_c": ph_res["t_furnace_in_c"],
            "cdu_flash_vf": flash_props["vapor_fraction"],
            "cdu_flash_density_kg_m3": flash_props["density_kg_m3"],
            "hcu_wabt_c": hcu_res["wabt_c"],
            "dht_wabt_c": dht_res["wabt_c"],
            "fcc_ni_ppmw": fcc_res["ni_ppmw"],
            "fcc_v_ppmw": fcc_res["v_ppmw"],
            "fcc_activity": fcc_res["activity"],
        }
        daily_records.append(rec)
        if day == switch_day - 1:
            pre_switch_snapshot = rec
        if day == horizon_days - 1:
            post_switch_snapshot = rec

    accum_holdup = {sp: holdup_curr[sp] - holdup_init[sp] for sp in ELEMENTS_CHSNO}
    zero_accum = {sp: 0.0 for sp in ELEMENTS_CHSNO}

    window_records = [
        _species_balance_record(
            "CDU-100",
            in_by_sp=in_acc["CDU-100"],
            out_by_sp=out_acc["CDU-100"],
            accum_by_sp=accum_holdup,
            loss_by_sp=loss_acc["CDU-100"],
        ),
        _species_balance_record(
            "FCC-4A",
            in_by_sp=in_acc["FCC-4A"],
            out_by_sp=out_acc["FCC-4A"],
            accum_by_sp=zero_accum,
            loss_by_sp=loss_acc["FCC-4A"],
        ),
        _species_balance_record(
            "HCU-4B",
            in_by_sp=in_acc["HCU-4B"],
            out_by_sp=out_acc["HCU-4B"],
            accum_by_sp=zero_accum,
            loss_by_sp=loss_acc["HCU-4B"],
        ),
        _species_balance_record(
            "PLANTWIDE-REFA",
            in_by_sp=in_acc["PLANTWIDE-REFA"],
            out_by_sp=out_acc["PLANTWIDE-REFA"],
            accum_by_sp=accum_holdup,
            loss_by_sp=loss_acc["PLANTWIDE-REFA"],
        ),
    ]

    return {
        "assay_provenance_class": "OBSERVED",
        "assay_references": list(EQUINOR_HOLDOUT_REFERENCES),
        "horizon_days": horizon_days,
        "switch_day": switch_day,
        "cleaning_day": cleaning_day,
        "po19_final_state": po19.state.__dict__,
        "po19_history": list(po19.history),
        "po19_invariants": po19.check_invariants(),
        "pre_switch_snapshot": pre_switch_snapshot,
        "post_switch_snapshot": post_switch_snapshot,
        "pre_clean_t_furnace_c": pre_clean_t_furnace_c,
        "post_clean_t_furnace_c": post_clean_t_furnace_c,
        "pre_clean_flash_vf": pre_clean_flash_vf,
        "post_clean_flash_vf": post_clean_flash_vf,
        "window_records": window_records,
        "daily_sample_count": len(daily_records),
    }


def simulate_holdout_sgc_crude_switch_transient(
    *,
    duration_minutes: int = 720,
    ramp_start_min: int = 120,
    ramp_duration_min: int = 60,
    header_tau_min: float = 45.0,
    nominal_charge_bbl_per_day: float = 180_000.0,
) -> dict[str, Any]:
    """1-minute transient for primary OBSERVED Equinor Mars/Bakken -> 100% SGC switch with independent CSTR outflow.

    Models a PO-19 make-before-break valve overlap ramp from Tank 1 (50/50 primary OBSERVED Equinor
    Mars/Bakken blend) to Tank 2 (100% primary OBSERVED Equinor SGC) feeding a well-mixed crude charge
    header (tau = 45 min). Uses exact specific-volume mixing (1/SG) and independent analytical CSTR
    outflow integration followed by 7-cut CDU fractionation so elemental closure is independently
    verified rather than an identity.
    """
    if not (0 < ramp_start_min < ramp_start_min + ramp_duration_min < duration_minutes):
        raise ValueError("Invalid transient ramp schedule")
    if header_tau_min <= 0.0:
        raise ValueError("header_tau_min must be positive")

    from_assay = blend_assays_by_mass([(EQUINOR_MARS_OBSERVED, 0.5), (EQUINOR_BAKKEN_OBSERVED, 0.5)])
    to_assay = EQUINOR_SGC_OBSERVED

    po19 = PO19TankCertAndCrudeSwitchSM(initial_feeder=1)
    po19.finish_receive(2)
    po19.take_sample(2)
    po19.assay_result(2, pass_spec=True)

    m_dot_kg_per_min = bbl_to_mass_kg(nominal_charge_bbl_per_day, from_assay.sg_60_60) / 1440.0
    holdup_mass_kg = m_dot_kg_per_min * header_tau_min

    m_holdup = {sp: holdup_mass_kg * from_assay.element_vector[sp] for sp in ELEMENTS_CHSNO}
    m_holdup_init = dict(m_holdup)

    in_tot = {sp: 0.0 for sp in ELEMENTS_CHSNO}
    out_tot = {sp: 0.0 for sp in ELEMENTS_CHSNO}
    loss_tot = {sp: 0.0 for sp in ELEMENTS_CHSNO}

    s_series_wt_pct: list[float] = []
    sg_series: list[float] = []
    api_series: list[float] = []
    # Mix specific volume v = 1/SG linearly by mass fraction inside the constant-mass header
    v_spec_curr = 1.0 / from_assay.sg_60_60

    inv_tau = 1.0 / header_tau_min
    decay = math.exp(-inv_tau)
    one_minus_decay = 1.0 - decay

    for minute in range(duration_minutes):
        if minute == ramp_start_min - 1:
            po19.line_up_switch(from_tank=1, to_tank=2)
        if minute == ramp_start_min:
            po19.open_incoming_overlap()
        if minute == ramp_start_min + ramp_duration_min:
            po19.complete_switch()

        if minute < ramp_start_min:
            alpha = 0.0
        elif minute < ramp_start_min + ramp_duration_min:
            u = (minute - ramp_start_min + 0.5) / ramp_duration_min
            alpha = 0.5 * (1.0 - math.cos(math.pi * u))
        else:
            alpha = 1.0

        v_spec_in = ((1.0 - alpha) / from_assay.sg_60_60) + (alpha / to_assay.sg_60_60)
        v_spec_curr = v_spec_curr * decay + v_spec_in * one_minus_decay
        sg_curr = 1.0 / v_spec_curr

        # Compute independent analytical CSTR outflow integral over dt = 1 min:
        #   M_out = int_0^1 (M(t)/tau) dt = m_dot*w_in + (M_prev - M_eq)*(1 - exp(-1/tau))
        header_out_sp: dict[str, float] = {}
        for sp in ELEMENTS_CHSNO:
            w_in = (1.0 - alpha) * from_assay.element_vector[sp] + alpha * to_assay.element_vector[sp]
            m_in_step = m_dot_kg_per_min * w_in
            m_eq = holdup_mass_kg * w_in
            m_prev = m_holdup[sp]
            header_out_sp[sp] = m_in_step + (m_prev - m_eq) * one_minus_decay
            m_holdup[sp] = m_prev * decay + m_eq * one_minus_decay
            in_tot[sp] += m_in_step

        # Fractionate header outflow through independent 7-cut CDU streams and sum product outputs
        blend_cuts = tuple(
            (1.0 - alpha) * y0 + alpha * y1
            for y0, y1 in zip(from_assay.cut_yields_wt_frac, to_assay.cut_yields_wt_frac)
        )
        cdu_streams = compute_cdu_independent_product_streams(header_out_sp, blend_cuts)
        step_out_sp = _sum_streams(cdu_streams)
        for sp in ELEMENTS_CHSNO:
            out_tot[sp] += step_out_sp[sp]

        s_series_wt_pct.append(100.0 * m_holdup["S"] / m_holdup["mass"])
        sg_series.append(sg_curr)
        api_series.append((141.5 / sg_curr) - 131.5)

    accum_tot = {sp: m_holdup[sp] - m_holdup_init[sp] for sp in ELEMENTS_CHSNO}
    s_diffs = np.diff(np.array(s_series_wt_pct, dtype=float))
    api_diffs = np.diff(np.array(api_series, dtype=float))

    window_rec = _species_balance_record(
        "CDU-100-HOLDOUT-EQUINOR-SGC-TRANSIENT",
        in_by_sp=in_tot,
        out_by_sp=out_tot,
        accum_by_sp=accum_tot,
        loss_by_sp=loss_tot,
    )

    return {
        "assay_provenance_class": "OBSERVED",
        "assay_references": list(EQUINOR_HOLDOUT_REFERENCES),
        "duration_minutes": duration_minutes,
        "po19_final_state": po19.state.__dict__,
        "po19_invariants": po19.check_invariants(),
        "initial_sulfur_wt_pct": s_series_wt_pct[0],
        "final_sulfur_wt_pct": s_series_wt_pct[-1],
        "target_sgc_sulfur_wt_pct": to_assay.s_wt_frac * 100.0,
        "initial_api_gravity": api_series[0],
        "final_api_gravity": api_series[-1],
        "target_sgc_api_gravity": to_assay.api_gravity,
        "sulfur_monotone_non_decreasing": bool(np.all(s_diffs >= -1e-12)),
        "api_monotone_non_increasing": bool(np.all(api_diffs <= 1e-12)),
        "max_sulfur_step_wt_pct_per_min": float(np.max(np.abs(s_diffs))),
        "max_api_step_per_min": float(np.max(np.abs(api_diffs))),
        "window_record": window_rec,
    }
