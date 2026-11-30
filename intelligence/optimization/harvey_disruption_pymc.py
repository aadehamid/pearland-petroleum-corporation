#!/usr/bin/env python3
"""Pinned-seed PyMC Bayesian rainfall/wind/surge curtailment model for Scenario C (WP-7B, ADR-0077 D-14).

Models Pearland Refinery A curtailment fraction under Hurricane Harvey (Aug 2017) by combining
derived summary covariates and observed warnings from the pinned Harvey vintage:
- Derived 5-day cumulative NCEI Houston Hobby rainfall (`940.0 mm`, flooding driver),
- Derived NCEI Houston Hobby local peak 2-minute wind (`31.3 kt`) vs observed NHC `115 kt` coastal peak,
- Observed NHC Public Advisory storm-surge warnings attenuated by derived distance to Pearland (`142.5 km`),
- Derived EIA PADD 3 relative refinery utilization (`36.7708%`) and crude input (`38.4375%`) drops as likelihood data.

All posterior estimates carry `provenance_class: "ESTIMATED"` (ADR-0050) and preserve deterministic
replay under a pinned random seed.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import yaml

from generators.harvey_vintage_ingest import DEFAULT_VINTAGE_PATH, load_pinned_harvey_vintage

REPO_ROOT = Path(__file__).resolve().parents[2]
DESIGN_BASIS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml"
DEFAULT_PYMC_SEED = 20170825
MODEL_VERSION = "wp7b-harvey-pymc-1.1.0"


def extract_harvey_covariates(vintage: dict[str, Any]) -> dict[str, Any]:
    """Extract normalized physical covariates and PADD 3 curtailment observations from pinned Harvey vintage."""
    nhc = vintage["sources"]["nhc_best_track"]["parsed"]
    ncei = vintage["sources"]["ncei_hobby_daily"]["parsed"]
    util = vintage["sources"]["eia_padd3_utilization"]["parsed"]
    crude = vintage["sources"]["eia_padd3_crude_input"]["parsed"]

    adv_keys = ("nhc_advisory_016", "nhc_advisory_023", "nhc_advisory_030")
    surge_warnings = [bool(vintage["sources"][k]["parsed"]["mentions_storm_surge"]) for k in adv_keys]
    rain_warnings = [bool(vintage["sources"][k]["parsed"]["mentions_flooding_rainfall"]) for k in adv_keys]

    prcp_5d_mm = float(ncei["derived_summary"]["cumulative_5day_prcp_mm"])
    local_wsf2_kt = float(ncei["derived_summary"]["peak_wsf2_kt"])
    nhc_peak_vmax_kt = float(nhc["observed_peaks"]["peak_vmax_kt"])
    closest_km = float(nhc["derived_summary"]["closest_approach_km_to_pearland"])
    within_250km_h = float(nhc["derived_summary"]["within_250km_pearland_hours"])

    obs_util_drop_frac = abs(float(util["derived_summary"]["drop_from_baseline_rel_pct"])) / 100.0
    obs_crude_drop_frac = abs(float(crude["derived_summary"]["drop_from_baseline_rel_pct"])) / 100.0

    rain_idx = min(prcp_5d_mm / 1000.0, 1.25)
    local_wind_idx = local_wsf2_kt / max(nhc_peak_vmax_kt, 1.0)
    surge_exposure_idx = (1.0 if any(surge_warnings) else 0.0) * math.exp(-closest_km / 250.0)

    return {
        "vintage_id": str(vintage["vintage_id"]),
        "vintage_manifest_sha256": str(vintage["manifest_sha256"]),
        "prcp_5day_mm": round(prcp_5d_mm, 2),
        "local_wsf2_kt": round(local_wsf2_kt, 2),
        "nhc_peak_vmax_kt": round(nhc_peak_vmax_kt, 2),
        "closest_approach_km_to_pearland": round(closest_km, 2),
        "within_250km_pearland_hours": round(within_250km_h, 2),
        "storm_surge_advisory_active": any(surge_warnings),
        "flooding_rainfall_advisory_active": any(rain_warnings),
        "rain_idx": round(rain_idx, 6),
        "local_wind_idx": round(local_wind_idx, 6),
        "surge_exposure_idx": round(surge_exposure_idx, 6),
        "derived_padd3_curtailment_fractions": [
            round(obs_util_drop_frac, 6),
            round(obs_crude_drop_frac, 6),
        ],
    }


def run_harvey_disruption_pymc(
    *,
    vintage_path: Path = DEFAULT_VINTAGE_PATH,
    design_basis_path: Path = DESIGN_BASIS_PATH,
    random_seed: int = DEFAULT_PYMC_SEED,
    draws: int = 250,
    tune: int = 300,
    chains: int = 2,
) -> dict[str, Any]:
    """Fit the pinned-seed PyMC Bayesian Harvey curtailment model and return posterior summary."""
    import pymc as pm

    if draws < 50 or tune < 50 or chains < 1:
        raise ValueError(f"Invalid MCMC configuration: draws={draws}, tune={tune}, chains={chains}")

    vintage = load_pinned_harvey_vintage(vintage_path)
    cov = extract_harvey_covariates(vintage)
    db = yaml.safe_load(design_basis_path.read_text(encoding="utf-8"))
    nominal_crude_bpd = float(db["crude_slate"]["nominal_charge_bbl_per_day"])
    min_crude_bpd = float(db["crude_slate"]["min_charge_bbl_per_day"])
    max_continuous_curtailment = (nominal_crude_bpd - min_crude_bpd) / nominal_crude_bpd

    rain_idx = float(cov["rain_idx"])
    local_wind_idx = float(cov["local_wind_idx"])
    surge_idx = float(cov["surge_exposure_idx"])
    y_obs = np.asarray(cov["derived_padd3_curtailment_fractions"], dtype=float)

    with pm.Model():
        # Equal weakly-informative Beta(2.5, 2.5) priors on rainfall, local wind, and surge sensitivities
        # so rainfall dominance emerges from the Harvey covariates (rain_idx=0.94 >> local_wind_idx=0.27)
        # rather than being hard-baked into asymmetric priors; smooth algebraic sum avoids clip kinks.
        w_rain = pm.Beta("w_rain", alpha=2.5, beta=2.5)
        w_wind = pm.Beta("w_wind", alpha=2.5, beta=2.5)
        w_surge = pm.Beta("w_surge", alpha=2.5, beta=2.5)
        sigma = pm.HalfNormal("sigma", sigma=0.06)

        rain_contrib = pm.Deterministic("rain_contrib", 0.35 * w_rain * rain_idx)
        wind_contrib = pm.Deterministic("wind_contrib", 0.20 * w_wind * local_wind_idx)
        surge_contrib = pm.Deterministic("surge_contrib", 0.14 * w_surge * surge_idx)
        curtailment = pm.Deterministic(
            "curtailment_fraction",
            0.05 + rain_contrib + wind_contrib + surge_contrib,
        )

        pm.Normal("padd3_curtailment_obs", mu=curtailment, sigma=sigma, observed=y_obs)

        idata = pm.sample(
            draws=draws,
            tune=tune,
            chains=chains,
            cores=1,
            target_accept=0.95,
            random_seed=random_seed,
            progressbar=False,
            compute_convergence_checks=False,
            compile_kwargs={"mode": "FAST_COMPILE"},
        )

    curt_samples = np.asarray(idata.posterior["curtailment_fraction"].values, dtype=float).ravel()
    rain_samples = np.asarray(idata.posterior["rain_contrib"].values, dtype=float).ravel()
    wind_samples = np.asarray(idata.posterior["wind_contrib"].values, dtype=float).ravel()
    surge_samples = np.asarray(idata.posterior["surge_contrib"].values, dtype=float).ravel()
    divergences = int(np.asarray(idata.sample_stats["diverging"].values, dtype=int).sum())

    mean_curt = float(np.mean(curt_samples))
    std_curt = float(np.std(curt_samples))
    p05_curt, p50_curt, p95_curt = [float(x) for x in np.percentile(curt_samples, [5, 50, 95])]
    rain_mean = float(np.mean(rain_samples))
    wind_mean = float(np.mean(wind_samples))
    surge_mean = float(np.mean(surge_samples))

    effective_crude_p50_uncapped = nominal_crude_bpd * (1.0 - p50_curt)
    effective_crude_p50_enveloped = max(min_crude_bpd, effective_crude_p50_uncapped)
    prob_exceeds_continuous_turndown = float(np.mean(curt_samples > max_continuous_curtailment))

    result: dict[str, Any] = {
        "schema_version": "1.0.0",
        "model_version": MODEL_VERSION,
        "pymc_version": str(pm.__version__),
        "provenance_class": "ESTIMATED",
        "random_seed": int(random_seed),
        "mcmc_config": {
            "draws": draws,
            "tune": tune,
            "chains": chains,
            "target_accept": 0.95,
            "sampler": "NUTS",
        },
        "diagnostics": {
            "divergences": divergences,
            "zero_divergences": divergences == 0,
        },
        "covariates": cov,
        "posterior_summary": {
            "provenance_class": "ESTIMATED",
            "sample_count": int(curt_samples.size),
            "curtailment_mean": round(mean_curt, 6),
            "curtailment_std": round(std_curt, 6),
            "curtailment_p05": round(p05_curt, 6),
            "curtailment_p50": round(p50_curt, 6),
            "curtailment_p95": round(p95_curt, 6),
            "rainfall_flood_contribution_mean": round(rain_mean, 6),
            "local_wind_contribution_mean": round(wind_mean, 6),
            "surge_contribution_mean": round(surge_mean, 6),
            "rainfall_dominates_local_wind": bool(rain_mean > wind_mean),
            "prob_exceeds_continuous_turndown_floor": round(prob_exceeds_continuous_turndown, 6),
        },
        "refinery_a_mapping": {
            "provenance_class": "ESTIMATED",
            "nominal_crude_charge_bbl_per_day": nominal_crude_bpd,
            "min_continuous_crude_charge_bbl_per_day": min_crude_bpd,
            "max_continuous_curtailment_fraction": round(max_continuous_curtailment, 6),
            "effective_crude_charge_p50_uncapped_bbl_per_day": round(effective_crude_p50_uncapped, 2),
            "effective_crude_charge_p50_enveloped_bbl_per_day": round(effective_crude_p50_enveloped, 2),
        },
    }
    digest_payload = {k: v for k, v in result.items() if k != "model_digest_sha256"}
    result["model_digest_sha256"] = hashlib.sha256(
        json.dumps(digest_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return result


if __name__ == "__main__":
    print(json.dumps(run_harvey_disruption_pymc(), indent=2, sort_keys=True))
