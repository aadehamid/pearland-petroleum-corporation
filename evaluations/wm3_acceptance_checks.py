#!/usr/bin/env python3
"""WM-3 Formal-Verification Prep & Acceptance Check Contracts (PO-19, PO-20, E7, Hold-Out C/H/S/N/O).

Governing authorities: ADR-0070, ADR-0071, ADR-0073 (NO WM-3 model code in generators/ while WM-2 gate is HELD).
Thresholds are locked as module constants per ADR-0071 Condition 2.9 (cannot be loosened via kwargs):
1. E7 blind engineer panel protocol validation and exact Clopper-Pearson 95% CI calculation.
2. WM-3 hold-out crude-slate mass and C/H/S/N/O elemental balance verification (<= 1e-9 relative).
3. PO-20 optional fast-surrogate non-triggered / triggered exit-report validator.
"""
from __future__ import annotations

import math
import re
from typing import Any, Mapping, Sequence

from scipy.stats import beta as scipy_beta

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ELEMENTS_CHSNO: tuple[str, ...] = ("mass", "C", "H", "S", "N", "O")

# Locked register thresholds (PPC-REVIEW-004 v1.4.0, ADR-0070 Decision 4, Condition 2.9)
E7_MAX_DETECTION_ACCURACY: float = 0.60
E7_MIN_REVIEWERS: int = 3
E7_MIN_EPISODES: int = 20
E7_MIN_REAL_EPISODES: int = 10
E7_MIN_SYNTHETIC_EPISODES: int = 10
WM3_ELEMENT_REL_TOL: float = 1e-9


def clopper_pearson_ci(k: int, n: int, alpha: float = 0.05) -> tuple[float, float]:
    """Exact two-sided Clopper-Pearson binomial confidence interval."""
    if not isinstance(k, int) or isinstance(k, bool) or not isinstance(n, int) or isinstance(n, bool):
        raise TypeError("k and n must be integers")
    if n <= 0:
        raise ValueError(f"Sample size n must be positive, got {n}")
    if k < 0 or k > n:
        raise ValueError(f"Success count k={k} out of range [0, {n}]")
    if not (0.0 < alpha < 1.0):
        raise ValueError(f"alpha must be in (0, 1), got {alpha}")
    low = 0.0 if k == 0 else float(scipy_beta.ppf(alpha / 2.0, k, n - k + 1))
    high = 1.0 if k == n else float(scipy_beta.ppf(1.0 - alpha / 2.0, k + 1, n - k))
    return low, high


def evaluate_e7_blind_panel_results(
    protocol: Mapping[str, Any],
    judgments: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Validate an E7 blind engineer review protocol and evaluate pooled detection accuracy <= 60%.

    Thresholds are locked to PPC-REVIEW-004 v1.4.0 & ADR-0070 Decision 4 (Condition 2.9):
    - >= 3 distinct independent reviewers disjoint from non-empty `model_author_ids`.
    - >= 20 anonymized 6-day episodes with consistent per-episode ground truth and balanced
      REAL/SYNTHETIC split (>= 10 REAL, >= 10 SYNTHETIC, equal counts).
    - Strict boolean `base_rate_withheld is True`; `pearland-petroleum-hidden` R2 bucket under
      `evaluation/hidden/`; >= 14-day burn-in; pre-registered SHA-256 seed-salt digests.
    """
    errors: list[str] = []

    reviewers = list(protocol.get("reviewer_ids", ()))
    authors = set(protocol.get("model_author_ids", ()))
    episodes = list(protocol.get("episode_ids", ()))
    seed_salt_hashes = list(protocol.get("preregistered_seed_salt_sha256", ()))
    answer_key_bucket = str(protocol.get("answer_key_r2_bucket", ""))
    answer_key_prefix = str(protocol.get("answer_key_prefix", ""))
    base_rate_raw = protocol.get("base_rate_withheld")
    burn_in_days = protocol.get("synthetic_burn_in_days")
    episode_days = protocol.get("episode_duration_days")

    if len(set(reviewers)) < E7_MIN_REVIEWERS:
        errors.append(f"Need at least {E7_MIN_REVIEWERS} distinct reviewers; got {len(set(reviewers))}")
    if not authors:
        errors.append("model_author_ids must be non-empty so author-reviewer independence is verifiable")
    overlap = set(reviewers) & authors
    if overlap:
        errors.append(f"Model authors cannot serve on blind panel: {sorted(overlap)}")
    if len(set(episodes)) < E7_MIN_EPISODES:
        errors.append(f"Need at least {E7_MIN_EPISODES} distinct episodes; got {len(set(episodes))}")
    if base_rate_raw is not True:
        errors.append(f"base_rate_withheld must be boolean True; got {base_rate_raw!r}")
    if answer_key_bucket != "pearland-petroleum-hidden":
        errors.append(f"Answer key bucket must be 'pearland-petroleum-hidden'; got {answer_key_bucket!r}")
    if not answer_key_prefix.startswith("evaluation/hidden/"):
        errors.append(f"Answer key prefix must start with 'evaluation/hidden/'; got {answer_key_prefix!r}")
    if not isinstance(burn_in_days, int) or isinstance(burn_in_days, bool) or burn_in_days < 14:
        errors.append(f"Synthetic episodes require integer >= 14-day burn-in; got {burn_in_days!r}")
    if not isinstance(episode_days, int) or isinstance(episode_days, bool) or episode_days < 6:
        errors.append(f"Episodes must be integer >= 6 days; got {episode_days!r}")
    if not seed_salt_hashes or not all(SHA256_RE.match(str(h)) for h in seed_salt_hashes):
        errors.append("preregistered_seed_salt_sha256 must contain valid lowercase 64-hex SHA-256 digests")

    expected_pairs = {(r, ep) for r in set(reviewers) for ep in set(episodes)}
    seen_pairs: set[tuple[str, str]] = set()
    episode_truth: dict[str, str] = {}
    per_reviewer_hits: dict[str, list[int]] = {r: [] for r in set(reviewers)}
    total_correct = 0

    for row in judgments:
        r_id = str(row.get("reviewer_id", ""))
        ep_id = str(row.get("episode_id", ""))
        pred = str(row.get("predicted_label", ""))
        truth = str(row.get("ground_truth_label", ""))
        if pred not in ("REAL", "SYNTHETIC") or truth not in ("REAL", "SYNTHETIC"):
            errors.append(f"Invalid label in judgment ({r_id}, {ep_id}): pred={pred!r}, truth={truth!r}")
            continue
        if ep_id in episode_truth and episode_truth[ep_id] != truth:
            errors.append(f"Inconsistent ground_truth_label for episode {ep_id}: {episode_truth[ep_id]} vs {truth}")
        else:
            episode_truth[ep_id] = truth
        pair = (r_id, ep_id)
        if pair in seen_pairs:
            errors.append(f"Duplicate judgment for pair {pair}")
            continue
        seen_pairs.add(pair)
        hit = 1 if pred == truth else 0
        total_correct += hit
        if r_id in per_reviewer_hits:
            per_reviewer_hits[r_id].append(hit)

    real_eps = sum(1 for ep in set(episodes) if episode_truth.get(ep) == "REAL")
    synth_eps = sum(1 for ep in set(episodes) if episode_truth.get(ep) == "SYNTHETIC")
    if real_eps < E7_MIN_REAL_EPISODES or synth_eps < E7_MIN_SYNTHETIC_EPISODES or real_eps != synth_eps:
        errors.append(
            f"Episode ground truth must be balanced with >= 10 REAL and >= 10 SYNTHETIC; got REAL={real_eps}, SYNTHETIC={synth_eps}"
        )

    missing_pairs = expected_pairs - seen_pairs
    extra_pairs = seen_pairs - expected_pairs
    if missing_pairs:
        errors.append(f"Missing {len(missing_pairs)} reviewer x episode judgments")
    if extra_pairs:
        errors.append(f"Unexpected {len(extra_pairs)} judgments outside registered reviewers/episodes")

    n_total = len(seen_pairs)
    min_total_judgments = E7_MIN_REVIEWERS * E7_MIN_EPISODES
    if n_total < min_total_judgments:
        errors.append(f"Total judgments {n_total} below minimum {min_total_judgments}")

    if n_total > 0:
        pooled_acc = total_correct / n_total
        ci_low, ci_high = clopper_pearson_ci(total_correct, n_total, alpha=0.05)
    else:
        pooled_acc = float("nan")
        ci_low, ci_high = float("nan"), float("nan")

    per_reviewer_accuracy = {
        r: (round(sum(hits) / len(hits), 4) if hits else None)
        for r, hits in sorted(per_reviewer_hits.items())
    }

    accuracy_passed = (not errors) and math.isfinite(pooled_acc) and (pooled_acc <= E7_MAX_DETECTION_ACCURACY)
    return {
        "protocol_valid": len(errors) == 0,
        "errors": errors,
        "n_reviewers": len(set(reviewers)),
        "n_episodes": len(set(episodes)),
        "real_episodes": real_eps,
        "synthetic_episodes": synth_eps,
        "total_judgments": n_total,
        "total_correct": total_correct,
        "pooled_detection_accuracy": round(pooled_acc, 6) if math.isfinite(pooled_acc) else None,
        "clopper_pearson_95_ci": (
            [round(ci_low, 6), round(ci_high, 6)] if math.isfinite(ci_low) and math.isfinite(ci_high) else None
        ),
        "per_reviewer_accuracy": per_reviewer_accuracy,
        "threshold_max_accuracy": E7_MAX_DETECTION_ACCURACY,
        "passed": accuracy_passed,
    }


def verify_wm3_holdout_crude_element_balance(
    window_records: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Verify WM-3 hold-out crude switch mass and C/H/S/N/O conservation (<= 1e-9 relative).

    Derives the throughput denominator directly from `balances["mass"]["in_kg"]` and verifies any
    declared `mass_thru_kg` matches it within 1e-9 relative so the denominator cannot be inflated.
    """
    if not window_records:
        return {
            "passed": False,
            "errors": ["No hold-out crude window records supplied"],
            "windows_checked": 0,
            "max_rel_residual_by_species": {},
        }

    errors: list[str] = []
    max_rel: dict[str, float] = {sp: 0.0 for sp in ELEMENTS_CHSNO}

    for idx, rec in enumerate(window_records):
        cv_id = str(rec.get("control_volume_id", f"window_{idx}"))
        balances = rec.get("balances", {})
        if not isinstance(balances, Mapping):
            errors.append(f"{cv_id}: missing balances mapping")
            continue
        mass_entry = balances.get("mass")
        if not isinstance(mass_entry, Mapping):
            errors.append(f"{cv_id}: missing 'mass' balance entry")
            continue
        mass_in = float(mass_entry.get("in_kg", float("nan")))
        if not math.isfinite(mass_in) or mass_in <= 0.0:
            errors.append(f"{cv_id}: balances['mass']['in_kg'] must be finite and > 0, got {mass_in}")
            continue
        denom = max(1.0, mass_in)

        if "mass_thru_kg" in rec:
            declared_thru = float(rec["mass_thru_kg"])
            if not math.isfinite(declared_thru) or abs(declared_thru - mass_in) / denom > WM3_ELEMENT_REL_TOL:
                errors.append(
                    f"{cv_id}: declared mass_thru_kg={declared_thru} disagrees with balances['mass']['in_kg']={mass_in}"
                )

        for sp in ELEMENTS_CHSNO:
            entry = balances.get(sp)
            if not isinstance(entry, Mapping):
                errors.append(f"{cv_id}: missing {sp} balance entry")
                continue
            vals = [float(entry.get(k, float("nan"))) for k in ("in_kg", "out_kg", "accum_kg", "loss_kg")]
            if not all(math.isfinite(v) for v in vals):
                errors.append(f"{cv_id}.{sp}: non-finite balance component")
                continue
            m_in, m_out, m_accum, m_loss = vals
            if m_loss < -1e-12:
                errors.append(f"{cv_id}.{sp}: negative declared loss {m_loss}")
                continue
            res = abs(m_in - m_out - m_accum - m_loss)
            rel = res / denom
            if rel > max_rel[sp]:
                max_rel[sp] = rel
            if rel > WM3_ELEMENT_REL_TOL:
                errors.append(f"{cv_id}.{sp}: relative residual {rel:.3e} exceeds {WM3_ELEMENT_REL_TOL:.1e}")

    return {
        "passed": len(errors) == 0,
        "errors": errors,
        "windows_checked": len(window_records),
        "rel_tol": WM3_ELEMENT_REL_TOL,
        "max_rel_residual_by_species": max_rel,
    }


def build_po20_non_triggered_exit_report(
    *,
    release_tag: str = "WM-3",
    rationale: str = "No fast surrogate shipped; all plantwide runs execute mechanistic models directly.",
) -> dict[str, Any]:
    """Construct the canonical PO-20 non-triggered exit report per PPC-REVIEW-004 v1.4.0."""
    return {
        "po_id": "PO-20",
        "release_tag": release_tag,
        "surrogate_shipped": False,
        "po20_triggered": False,
        "po20_register_status": "planned",
        "surrogate_artifacts": [],
        "canonical_truth_write_prohibited": True,
        "rationale": rationale,
    }


def validate_po20_exit_report(report: Mapping[str, Any]) -> dict[str, Any]:
    """Fail-closed validator for PO-20 exit reports (both non-triggered and surrogate-shipped branches)."""
    errors: list[str] = []
    if report.get("po_id") != "PO-20":
        errors.append(f"Expected po_id='PO-20', got {report.get('po_id')!r}")
    if report.get("canonical_truth_write_prohibited") is not True:
        errors.append("ADR-0070 Decision 2 requires canonical_truth_write_prohibited == True")

    shipped = report.get("surrogate_shipped")
    triggered = report.get("po20_triggered")
    if not isinstance(shipped, bool):
        errors.append(f"surrogate_shipped must be an explicit bool; got {shipped!r}")
    if not isinstance(triggered, bool):
        errors.append(f"po20_triggered must be an explicit bool; got {triggered!r}")
    if errors:
        return {"valid": False, "errors": errors, "surrogate_shipped": bool(shipped)}

    status = str(report.get("po20_register_status", ""))
    artifacts = list(report.get("surrogate_artifacts", ()))

    if not shipped:
        if triggered:
            errors.append("po20_triggered must be False when surrogate_shipped is False")
        if status != "planned":
            errors.append(f"PO-20 register status must stay 'planned' when no surrogate ships; got {status!r}")
        if artifacts:
            errors.append(f"surrogate_artifacts must be empty when surrogate_shipped is False; got {artifacts}")
    else:
        if not triggered:
            errors.append("po20_triggered must be True when surrogate_shipped is True")
        if not artifacts:
            errors.append("surrogate_artifacts must list shipped surrogate artifacts")
        if report.get("output_provenance_class") != "ESTIMATED":
            errors.append("Surrogate outputs must be classed ESTIMATED")
        if report.get("out_of_box_refused") is not True:
            errors.append("Inputs outside the declared input box must be refused")
        if report.get("yields_in_unit_interval") is not True:
            errors.append("Surrogate yields must all lie in [0, 1] (yields_in_unit_interval == True)")
        if report.get("temperatures_within_eu_range") is not True:
            errors.append("Surrogate temperatures must remain within tag eu_range")

        for key, upper in (
            ("max_yield_sum_error", 1e-6),
            ("mean_error_pct_span", 1.0),
            ("max_error_pct_span", 2.0),
        ):
            raw = report.get(key)
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                errors.append(f"{key} must be a non-negative number; got {raw!r}")
                continue
            val = float(raw)
            if not math.isfinite(val) or val < 0.0 or val > upper:
                errors.append(f"{key}={val} out of allowed range [0, {upper}]")

    return {"valid": len(errors) == 0, "errors": errors, "surrogate_shipped": shipped}
