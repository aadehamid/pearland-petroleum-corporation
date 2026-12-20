#!/usr/bin/env python3
"""PPC-018 12-Month Observable Unstructured Evidence Corpus Catalog & KnowledgeState Builder.

Constructs 384 strictly per-document cutoff-scoped native document blueprints across:
- 12 monthly Refinery A operating and CI cycles (2025-07..2026-06, split strictly into
  pre-close plan/operating days 05..24 vs following-month close realized actuals days 01..02 -> 288 files)
- Scenario A K-201 hydrocracker derate, H2 contention, and UC-3 backcast (32 files)
- Scenario B TK-101H LOT-44 crude quality hold and delayed LIMS restatement across 6
  strictly timestamp-isolated milestones aligned with INFO-001 §3 (20 files)
- Scenario C Hurricane Harvey Gulf Coast disruption respecting exact NOAA/NHC/NCEI/EIA
  publication dates (including EIA week-ending 2017-09-08 trough only after 2017-09-13)
  with explicit OBSERVED/DERIVED/SYNTHETIC value provenance tagging (36 files)
- Unit 5A Diesel Hydrotreater WABT aging and turnaround readiness (ADR-0079, 8 files)

Zero hidden canonical rationales, contradiction answer keys, or blind Q&A keys live in
this module or anywhere in Git (ADR-0068 Condition 11).
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
import math
from typing import Any

from generators.ppc018_world_alignment import CORPUS_SEED, CORPUS_VERSION, canonical_json_sha256

PPC018_ARTIFACT_FAMILIES: tuple[str, ...] = (
    "Operational",
    "Maintenance/Reliability",
    "Commercial/Trading",
    "Logistics",
    "Planning",
    "Risk",
    "Finance/O2C",
    "Management",
    "Decision",
    "Governance",
    "Data/Technology",
    "Outcome",
    "Learning",
)

ECE_LOCATOR_KINDS: tuple[str, ...] = (
    "page",
    "slide",
    "row",
    "section",
    "message",
    "query",
    "time_window",
    "uri",
)

FORMAT_MEDIA_TYPES: dict[str, str] = {
    "pdf": "application/pdf",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "eml": "message/rfc822",
    "vtt": "text/vtt",
    "chat_json": "application/json",
    "plotly_html": "text/html",
    "md": "text/markdown",
    "csv": "text/csv",
    "txt": "text/plain",
    "json": "application/json",
}

FORMAT_EXTENSIONS: dict[str, str] = {
    "pdf": ".pdf",
    "pptx": ".pptx",
    "docx": ".docx",
    "xlsx": ".xlsx",
    "eml": ".eml",
    "vtt": ".vtt",
    "chat_json": ".json",
    "plotly_html": ".html",
    "md": ".md",
    "csv": ".csv",
    "txt": ".txt",
    "json": ".json",
}

FORMAT_DEFAULT_LOCATOR: dict[str, str] = {
    "pdf": "page",
    "pptx": "slide",
    "docx": "section",
    "xlsx": "row",
    "eml": "message",
    "vtt": "time_window",
    "chat_json": "message",
    "plotly_html": "section",
    "md": "section",
    "csv": "row",
    "txt": "section",
    "json": "query",
}

ROLE_PERSONAS: dict[str, dict[str, str]] = {
    "Refinery Operator": {"name": "Devon Morales", "email": "devon.morales@pearland-petro.example", "dept": "Refinery Operations"},
    "Shift Supervisor": {"name": "Carla Jenkins", "email": "carla.jenkins@pearland-petro.example", "dept": "Refinery Operations"},
    "Maintenance Engineer": {"name": "Tariq Haddad", "email": "tariq.haddad@pearland-petro.example", "dept": "Maintenance & Reliability"},
    "Reliability Engineer": {"name": "Hannah Lindqvist", "email": "hannah.lindqvist@pearland-petro.example", "dept": "Maintenance & Reliability"},
    "Supply Planner": {"name": "Marcus Vance", "email": "marcus.vance@pearland-petro.example", "dept": "Supply & Planning"},
    "Product Scheduler": {"name": "Priya Nair", "email": "priya.nair@pearland-petro.example", "dept": "Logistics & Scheduling"},
    "Physical Trader": {"name": "Elena Rostova", "email": "elena.rostova@pearland-petro.example", "dept": "Commercial Trading"},
    "Commercial Manager": {"name": "Grant Whitaker", "email": "grant.whitaker@pearland-petro.example", "dept": "Commercial Leadership"},
    "Risk Analyst": {"name": "Kenji Sato", "email": "kenji.sato@pearland-petro.example", "dept": "Enterprise Risk"},
    "Credit Analyst": {"name": "Nadia Okafor", "email": "nadia.okafor@pearland-petro.example", "dept": "Finance & Credit"},
    "Data Engineer": {"name": "Owen Gallagher", "email": "owen.gallagher@pearland-petro.example", "dept": "Data & Technology"},
    "VCO CI Manager": {"name": "Rachel Alvarez", "email": "rachel.alvarez@pearland-petro.example", "dept": "Value Chain Optimization CI"},
    "Refinery Operations Manager": {"name": "Victor Solis", "email": "victor.solis@pearland-petro.example", "dept": "Refinery Leadership"},
    "Lab Coordinator": {"name": "Samira Patel", "email": "samira.patel@pearland-petro.example", "dept": "Quality & LIMS"},
}


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(timezone.utc)


def _make_doc(
    *,
    artifact_id: str,
    title: str,
    artifact_family: str,
    artifact_type: str,
    file_format: str,
    scenario_id: str,
    batch_key: str,
    author_role: str,
    authored_at_utc: str,
    decision_ids: list[str],
    entity_refs: list[str],
    structured_facts: dict[str, Any],
    table_rows: list[dict[str, Any]],
    locator_kind: str | None = None,
    allowed_roles: list[str] | None = None,
    effective_from_utc: str | None = None,
    published_at_utc: str | None = None,
    delivered_at_utc: str | None = None,
    published_delay_min: int = 0,
    delivered_delay_min: int = 0,
    forbidden_future_tokens: list[str] | None = None,
    forbidden_future_numbers: list[float] | None = None,
    stale_or_disputed_note: str | None = None,
    chart_spec: dict[str, Any] | None = None,
    source_uri: str | None = None,
    channel: str = "portal",
    value_provenance_classes: list[str] | None = None,
    publication_binding: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if artifact_family not in PPC018_ARTIFACT_FAMILIES:
        raise ValueError(f"Unknown family: {artifact_family}")
    if file_format not in FORMAT_MEDIA_TYPES:
        raise ValueError(f"Unknown format: {file_format}")
    loc = locator_kind or FORMAT_DEFAULT_LOCATOR[file_format]
    if loc not in ECE_LOCATOR_KINDS:
        raise ValueError(f"Unknown locator_kind: {loc}")

    t_auth = _parse_iso(authored_at_utc)
    t_eff = _parse_iso(effective_from_utc) if effective_from_utc else t_auth
    t_pub = _parse_iso(published_at_utc) if published_at_utc else (t_auth + timedelta(minutes=published_delay_min))
    t_deliv = _parse_iso(delivered_at_utc) if delivered_at_utc else max(t_pub, t_auth + timedelta(minutes=delivered_delay_min))
    # Guarantee monotonic INFO-001 timestamp axis: authored_at <= recorded_at <= published_at <= delivered_at <= ingested_at
    t_rec = min(t_pub, t_auth + timedelta(minutes=min(2, max(0, int((t_pub - t_auth).total_seconds() // 60)))))
    t_ing = t_deliv + timedelta(minutes=1)
    if not (t_auth <= t_rec <= t_pub <= t_deliv <= t_ing):
        raise ValueError(f"Non-monotonic timestamps for {artifact_id}: {t_auth}, {t_rec}, {t_pub}, {t_deliv}, {t_ing}")

    is_msg = file_format in ("eml", "chat_json", "vtt")
    root_prefix = "raw/messages/ppc018/v1.0.0" if is_msg else "raw/documents/ppc018/v1.0.0"
    ext = FORMAT_EXTENSIONS[file_format]
    rel_path = f"{root_prefix}/{batch_key.lower()}/{artifact_id.lower()}{ext}"

    persona = ROLE_PERSONAS[author_role]
    roles = allowed_roles or [
        "Planner",
        "Operator",
        "Shift Supervisor",
        "Commercial Manager",
        "Risk Analyst",
        "VCO CI Manager",
        "Lab Coordinator",
        "Auditor",
    ]
    return {
        "artifact_id": artifact_id,
        "title": title,
        "artifact_family": artifact_family,
        "artifact_type": artifact_type,
        "file_format": file_format,
        "media_type": FORMAT_MEDIA_TYPES[file_format],
        "locator_kind": loc,
        "relative_path": rel_path,
        "r2_uri": f"r2://pearland-petroleum-corp/{rel_path}",
        "source_uri": source_uri,
        "scenario_id": scenario_id,
        "batch_key": batch_key,
        "author_role": author_role,
        "author_name": persona["name"],
        "author_email": persona["email"],
        "author_dept": persona["dept"],
        "allowed_roles": roles,
        "channel": channel,
        "value_provenance_classes": value_provenance_classes or ["SYNTHETIC", "DERIVED"],
        "publication_binding": publication_binding,
        "timestamps": {
            "authored_at": _iso(t_auth),
            "effective_from": _iso(t_eff),
            "recorded_at": _iso(t_rec),
            "published_at": _iso(t_pub),
            "delivered_at": _iso(t_deliv),
            "ingested_at": _iso(t_ing),
        },
        "decision_ids": list(decision_ids),
        "entity_refs": list(dict.fromkeys(entity_refs)),
        "knowledge_state": {
            "cutoff_utc": _iso(t_auth),
            "actor_role": author_role,
            "structured_facts": structured_facts,
            "table_rows": table_rows,
            "stale_or_disputed_note": stale_or_disputed_note,
        },
        "chart_spec": chart_spec,
        "validation_guards": {
            "forbidden_future_tokens": list(forbidden_future_tokens or []),
            "forbidden_future_numbers": list(forbidden_future_numbers or []),
        },
    }


def _thaw_mappings(obj: Any) -> Any:
    """Recursively convert nested Mapping objects into plain dicts for JSON serialization and str() parity."""
    if isinstance(obj, Mapping):
        return {k: _thaw_mappings(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_thaw_mappings(v) for v in obj]
    return obj


def build_corpus_catalog(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Build all 384 observable document blueprints and 26 observable decision shells (zero hidden truth)."""
    if not isinstance(snapshot, Mapping):
        raise ValueError(
            "build_corpus_catalog requires the default unconstrained ADR-0081 "
            "world-alignment snapshot (use_constrained_lp=False)"
        )
    scn_a = snapshot.get("scenario_a")
    scn_a_bc = scn_a.get("uc3_backcast") if isinstance(scn_a, Mapping) else None
    mode_invalid = any(
        mapping.get(key) != "PLANNING_LP"
        for mapping in (snapshot, scn_a_bc)
        if isinstance(mapping, Mapping)
        for key in ("lp_solver_mode", "lp_mode")
        if key in mapping
    )
    pi_alt = (
        scn_a_bc.get("pi_feasible_alt_usd_per_day")
        if isinstance(scn_a_bc, Mapping)
        else None
    )
    try:
        pi_alt_ok = (
            isinstance(pi_alt, (int, float))
            and not isinstance(pi_alt, bool)
            and math.isfinite(pi_alt)
        )
    except OverflowError:
        pi_alt_ok = False
    if mode_invalid or not isinstance(scn_a_bc, Mapping) or not pi_alt_ok:
        raise ValueError(
            "build_corpus_catalog requires the default unconstrained ADR-0081 "
            "world-alignment snapshot (use_constrained_lp=False)"
        )
    snapshot = _thaw_mappings(snapshot)
    scn_a = snapshot["scenario_a"]
    scn_a_bc_clean = scn_a["uc3_backcast"]
    scn_a_bc_clean.pop("lp_solver_mode", None)
    scn_a_bc_clean.pop("lp_mode", None)
    docs: list[dict[str, Any]] = []
    decisions_observable: list[dict[str, Any]] = []

    customers = snapshot["customers"]
    scn_b = snapshot["scenario_b"]
    scn_c = snapshot["scenario_c"]
    u5a = snapshot["unit_5a_turnaround"]

    # =========================================================================
    # PART 1: 12 Monthly Operating & CI Cycles (2025-07 .. 2026-06) -> 288 docs
    # Strictly partitioned into PRECLOSE (days 05..24, zero realized actuals)
    # and CLOSE (following-month days 01..02, realized actuals & backcast available).
    # =========================================================================
    for m in snapshot["months"]:
        code = m["code"]
        ym = m["ym"]
        dec_id = f"DEC-PPC-{code}"
        batch_pre = f"MONTH_{code}_PRE"
        batch_close = f"MONTH_{code}_CLOSE"
        econ = m["economics_usd_per_day"]
        blend = m["blending"]
        aging = m["aging"]
        kpis = m["kpis"]

        d05 = f"{ym}-05T14:00:00Z"
        d08 = f"{ym}-08T15:30:00Z"
        d12 = f"{ym}-12T16:00:00Z"
        d15 = f"{ym}-15T14:00:00Z"
        d18 = f"{ym}-18T17:00:00Z"
        d21 = f"{ym}-21T15:00:00Z"
        d24 = f"{ym}-24T16:30:00Z"
        # Month-end close reports publish on day 1 and day 2 of the following month (after the month completes)
        yr_i, mo_i = int(ym[:4]), int(ym[5:7])
        next_ym = f"{yr_i + 1}-01" if mo_i == 12 else f"{yr_i}-{mo_i + 1:02d}"
        d_close1 = f"{next_ym}-01T15:00:00Z"
        d_close2 = f"{next_ym}-02T15:00:00Z"

        # Strictly pre-close facts: plan, recalibrated LP, operating design rates, blending, aging (ZERO realized month outcomes!)
        preclose_kpis = {
            "planned_cdu_utilization_pct": kpis["planned_cdu_utilization_pct"],
            "planned_gross_margin_usd_per_bbl": kpis["planned_gross_margin_usd_per_bbl"],
            "fcc_conversion_wt_pct": kpis["fcc_conversion_wt_pct"],
        }
        preclose_facts = {
            "facility_id": "SITE-REF-A",
            "month": ym,
            "phase": "pre_month_end_close",
            "season": m["season"],
            "theme": m["theme"],
            "crude_charge_bpd": m["crude_charge_bpd"],
            "hcu_feed_bpd": m["hcu_feed_bpd"],
            "fcc_feed_bpd": m["fcc_feed_bpd"],
            "hcu_ulsd_bpd": m["hcu_ulsd_bpd"],
            "h2_net_supply_t_per_day": m["h2_net_supply_t_per_day"],
            "h2_hcu_headroom_t_per_day": m["h2_hcu_headroom_t_per_day"],
            "fcc_conversion_wt_pct": m["fcc_conversion_wt_pct"],
            "fcc_coke_wt_pct": m["fcc_coke_wt_pct"],
            "bob_rvp_chevron_psi": blend["bob_rvp_chevron_psi"],
            "bob_rvp_linear_psi": blend["bob_rvp_linear_psi"],
            "bob_rvp_cap_psi": blend["bob_rvp_cap_psi"],
            "bob_release_status": blend["bob_release_status"],
            "bob_aki_rt70": blend["bob_aki_rt70"],
            "terminal_e10_aki": blend["terminal_e10_aki"],
            "ulsd_sulfur_ppmw": blend["ulsd_sulfur_ppmw"],
            "ulsd_flash_c": blend["ulsd_flash_c"],
            "ulsd_cloud_c": blend["ulsd_cloud_c"],
            "ulsd_release_status": blend["ulsd_release_status"],
            "pi_orig_plan_usd_per_day": econ["pi_orig_plan"],
            "pi_recal_plan_usd_per_day": econ["pi_recal_plan"],
            "pi_feasible_alt_usd_per_day": econ["pi_feasible_alt"],
            "lp_calibration_effect_usd_per_day": econ["lp_calibration_effect"],
            "decision_time_opportunity_usd_per_day": econ["decision_time_opportunity"],
            "preheat_t_furnace_in_c": aging["preheat_t_furnace_in_c"],
            "preheat_t_drop_c": aging["preheat_t_drop_c"],
            "unit_5a_wabt_c": aging["unit_5a_wabt_c"],
            "unit_5a_eor_margin_c": aging["unit_5a_eor_margin_c"],
            "fcc_ecat_ni_ppmw": aging["fcc_ecat_ni_ppmw"],
            "fcc_ecat_v_ppmw": aging["fcc_ecat_v_ppmw"],
            "metrics_as_of_plan": preclose_kpis,
        }
        close_facts = {
            **preclose_facts,
            "phase": "month_end_close_realized",
            "pi_actual_usd_per_day": econ["pi_actual"],
            "execution_residual_usd_per_day": econ["execution_residual"],
            "total_variance_usd_per_day": econ["total_variance"],
            "metrics_month_end_realized": kpis,
        }

        preclose_forbid_tokens = [
            f"{econ['pi_actual']:,.2f}",
            f"{econ['pi_actual']:.2f}",
            "Actual Realized Margin",
            f"{kpis['month_end_otif_pct']}% OTIF",
        ]
        preclose_forbid_nums = [
            float(econ["pi_actual"]),
            float(abs(econ["execution_residual"])),
            float(kpis["month_end_otif_pct"]),
        ]

        unit_table = [
            {"unit": "CDU", "charge_bpd": m["crude_charge_bpd"], "capacity_bpd": 190000.0, "util_pct": kpis["planned_cdu_utilization_pct"], "note": f"Slate {m['crude_slate_vol_frac']}"},
            {"unit": "4B (HCU)", "charge_bpd": m["hcu_feed_bpd"], "capacity_bpd": 40000.0, "util_pct": round(100.0 * m["hcu_feed_bpd"] / 40000.0, 1), "note": f"ULSD {m['hcu_ulsd_bpd']} bbl/day"},
            {"unit": "4A (FCC)", "charge_bpd": m["fcc_feed_bpd"], "capacity_bpd": 30000.0, "util_pct": round(100.0 * m["fcc_feed_bpd"] / 30000.0, 1), "note": f"Conv {m['fcc_conversion_wt_pct']} wt%, Coke {m['fcc_coke_wt_pct']} wt%"},
            {"unit": "5A (DHT)", "charge_bpd": 54000.0, "capacity_bpd": 60000.0, "util_pct": 90.0, "note": f"WABT {aging['unit_5a_wabt_c']} C (EOR 385 C)"},
        ]
        cust_plan_table = [
            {
                "customer_id": c["id"],
                "customer_name": c["name"],
                "terminal": c["primary_terminal"],
                "product": c["product"],
                "contract_bpd": c["contract_bbl_per_day"],
                "penalty_usd_per_bbl": c["penalty_usd_per_bbl"],
            }
            for c in customers
        ]
        cust_close_table = [
            {
                "customer_id": c["id"],
                "customer_name": c["name"],
                "terminal": c["primary_terminal"],
                "product": c["product"],
                "contract_bpd": c["contract_bbl_per_day"],
                "delivered_bpd": round(c["contract_bbl_per_day"] * (kpis["month_end_otif_pct"] / 100.0), 1),
                "penalty_usd_per_bbl": c["penalty_usd_per_bbl"],
            }
            for c in customers
        ]
        plan_econ_table = [
            {"stage": "Original Planning LP", "margin_usd_per_day": econ["pi_orig_plan"], "delta_usd_per_day": 0.0},
            {"stage": "Recalibrated LP (EQ-08/WP-1)", "margin_usd_per_day": econ["pi_recal_plan"], "delta_usd_per_day": econ["lp_calibration_effect"]},
            {"stage": "Feasible Decision Alternative", "margin_usd_per_day": econ["pi_feasible_alt"], "delta_usd_per_day": econ["decision_time_opportunity"]},
        ]
        backcast_table = plan_econ_table + [
            {"stage": "Actual Realized Margin", "margin_usd_per_day": econ["pi_actual"], "delta_usd_per_day": econ["execution_residual"]},
        ]
        blend_table = [
            {"property": "BOB RVP (Chevron EQ-08)", "actual_val": blend["bob_rvp_chevron_psi"], "linear_lp_val": blend["bob_rvp_linear_psi"], "spec_limit": blend["bob_rvp_cap_psi"], "unit": "psi"},
            {"property": "BOB AKI (Ethyl RT-70)", "actual_val": blend["bob_aki_rt70"], "linear_lp_val": blend["bob_aki_linear"], "spec_limit": 84.2, "unit": "(R+M)/2"},
            {"property": "Terminal E10 AKI", "actual_val": blend["terminal_e10_aki"], "linear_lp_val": round(0.9 * blend["bob_aki_linear"] + 11.3, 4), "spec_limit": 87.0, "unit": "(R+M)/2"},
            {"property": "ULSD Sulfur", "actual_val": blend["ulsd_sulfur_ppmw"], "linear_lp_val": blend["ulsd_sulfur_ppmw"], "spec_limit": 15.0, "unit": "ppmw"},
            {"property": "ULSD Flash Point", "actual_val": blend["ulsd_flash_c"], "linear_lp_val": blend["ulsd_flash_c"], "spec_limit": 52.0, "unit": "C"},
            {"property": "ULSD Cloud Point", "actual_val": blend["ulsd_cloud_c"], "linear_lp_val": blend["ulsd_cloud_c"], "spec_limit": blend["ulsd_cloud_max_c"], "unit": "C"},
        ]
        aging_table = [
            {"asset": "CDU Preheat Train", "metric": "Furnace Inlet Temp", "current_val": aging["preheat_t_furnace_in_c"], "limit_val": 285.0, "unit": "C", "note": f"Drop {aging['preheat_t_drop_c']} C ({aging['preheat_duty_penalty_mw']} MW penalty)"},
            {"asset": "Unit 5A (DHT)", "metric": "Catalyst WABT", "current_val": aging["unit_5a_wabt_c"], "limit_val": 385.0, "unit": "C", "note": f"EOR margin {aging['unit_5a_eor_margin_c']} C to 385 C"},
            {"asset": "Unit 4A (FCC)", "metric": "ECAT Vanadium", "current_val": aging["fcc_ecat_v_ppmw"], "limit_val": 1500.0, "unit": "ppmw V", "note": f"Ni {aging['fcc_ecat_ni_ppmw']} ppmw, MAT activity {aging['fcc_ecat_activity']}"},
        ]

        decisions_observable.append(
            {
                "decision_id": dec_id,
                "scenario_id": f"MONTHLY-{code}",
                "decision_time_utc": d15,
                "title": f"{ym} Refinery A Monthly Operating Plan and Margin Optimization ({m['season']})",
                "decision_owner_roles": ["Supply Planner", "VCO CI Manager", "Commercial Manager"],
                "authority_basis": "ADR-0056 Tier 1 Monthly Operating Envelope",
                "affected_entities": ["SITE-REF-A", "CDU", "4A", "4B", "5A", "TERM-01", "TERM-02", "TERM-03"],
                "options": [
                    f"Hold baseline 30/50/20 crude slate at {m['crude_charge_bpd']:.0f} bbl/day",
                    f"Adopt seasonal {m['season']} butane ({blend['butane_vol_frac']*100:.1f} vol%) and LP-recommended unit targets",
                    "Defer unit adjustment until next turnaround window",
                ],
                "selected_option": f"Adopt seasonal {m['season']} butane ({blend['butane_vol_frac']*100:.1f} vol%) and LP-recommended unit targets",
            }
        )

        # Observable workplace note on months 1, 4, 7, 10 (distinct phrasing; no hidden answer keys in Git)
        obs_rvp_note = None
        if m["idx"] in (1, 4, 7, 10):
            obs_rvp_note = (
                f"Blending desk observed linear LP RVP of {blend['bob_rvp_linear_psi']:.2f} psi versus "
                f"lab Chevron RVP of {blend['bob_rvp_chevron_psi']:.2f} psi under the {blend['bob_rvp_cap_psi']:.2f} psi cap."
            )

        # 24 native files per month: 15 PRECLOSE (d05..d24) + 9 CLOSE (next-month day 01..02)
        month_specs = [
            # CLOSE docs (following month day 01..02 — after the month completes)
            (f"ART-{code}-01-LPBC", f"{ym} Monthly LP Production Plan Backcast Report", "Planning", "lp_backcast_report", "pdf", "VCO CI Manager", d_close1, batch_close, close_facts, backcast_table, [], [], None, None),
            (f"ART-{code}-02-DISTBC", f"{ym} Monthly Distribution Backcast Report (TERM-01..03)", "Logistics", "distribution_backcast_report", "pdf", "Product Scheduler", d_close2, batch_close, close_facts, cust_close_table, [], [], None, None),
            (f"ART-{code}-04-EXECDK", f"{ym} Executive KPI Scorecard and Margin Bridge Deck", "Management", "executive_kpi_deck", "pptx", "Commercial Manager", d_close2, batch_close, close_facts, backcast_table, [], [], None, None),
            (f"ART-{code}-07-VOTRK", f"{ym} LPO and Value Opportunity Tracker", "Management", "value_opportunity_tracker", "xlsx", "VCO CI Manager", d_close1, batch_close, close_facts, backcast_table, [], [], None, None),
            (
                f"ART-{code}-11-PLOTLY",
                f"{ym} Frozen Plotly Margin Bridge and Unit Utilization Snapshot",
                "Management",
                "frozen_plotly_report_snapshot",
                "plotly_html",
                "VCO CI Manager",
                d_close1,
                batch_close,
                close_facts,
                backcast_table,
                [],
                [],
                {
                    "chart_title": f"{ym} Refinery A Margin Bridge ($/day)",
                    "x": ["Orig LP", "Recal LP", "Feas Alt", "Actual"],
                    "y": [econ["pi_orig_plan"], econ["pi_recal_plan"], econ["pi_feasible_alt"], econ["pi_actual"]],
                    "y_title": "USD per day",
                    "series_name": f"{ym} EQ-09 Margin",
                },
                None,
            ),
            (f"ART-{code}-15-EML4", f"Week 4 Month-End Margin Capture and VCO Debrief ({ym})", "Commercial/Trading", "email_thread", "eml", "Commercial Manager", d_close1, batch_close, close_facts, backcast_table, [], [], None, None),
            (f"ART-{code}-17-VTT2", f"{ym} Month-End Backcast Review Call Transcript", "Operational", "meeting_transcript", "vtt", "Shift Supervisor", d_close2, batch_close, close_facts, backcast_table, [], [], None, None),
            (f"ART-{code}-23-DATATECH", f"{ym} Lakehouse Delta and OT Historian Data-Quality Readout", "Data/Technology", "data_product_health_report", "json", "Data Engineer", d_close1, batch_close, close_facts, unit_table, [], [], None, None),
            (f"ART-{code}-24-LEARN", f"{ym} Monthly Execution Variance Outcome and Learning Note", "Outcome" if m["idx"] % 2 == 1 else "Learning", "outcome_learning_note", "md", "VCO CI Manager", d_close2, batch_close, close_facts, backcast_table, [], [], None, None),
            # PRECLOSE docs (days 05..24 — strictly ZERO realized month-end outcomes!)
            (f"ART-{code}-03-BLENDDK", f"{ym} Specialty Blending Lookback and Spec Compliance Deck", "Planning", "blending_lookback_deck", "pptx", "Supply Planner", d24, batch_pre, preclose_facts, blend_table, preclose_forbid_tokens, preclose_forbid_nums, None, obs_rvp_note),
            (f"ART-{code}-05-ECON", f"{ym} Regional Economics and LP Sensitivity Pack", "Commercial/Trading", "regional_economics_pack", "xlsx", "Physical Trader", d12, batch_pre, preclose_facts, plan_econ_table, preclose_forbid_tokens, preclose_forbid_nums, None, obs_rvp_note),
            (f"ART-{code}-06-BLEND", f"{ym} Refinery A Blend Sheet and Nonlinear Property Workbook", "Planning", "specialty_blend_sheet", "xlsx", "Supply Planner", d15, batch_pre, preclose_facts, blend_table, preclose_forbid_tokens, preclose_forbid_nums, None, obs_rvp_note),
            (f"ART-{code}-08-DECMEMO", f"{ym} Monthly Operating Plan Decision Memorandum", "Decision", "decision_memorandum", "docx", "Supply Planner", d15, batch_pre, preclose_facts, unit_table, preclose_forbid_tokens, preclose_forbid_nums, None, None),
            (f"ART-{code}-09-MAINT", f"{ym} Maintenance and Reliability Aging Summary", "Maintenance/Reliability", "maintenance_work_summary", "docx", "Reliability Engineer", d18, batch_pre, preclose_facts, aging_table, preclose_forbid_tokens, preclose_forbid_nums, None, None),
            (f"ART-{code}-10-GOVPOL", f"{ym} Operating Envelope and Policy Authority Compliance Note", "Governance", "policy_compliance_note", "docx", "Refinery Operations Manager", d05, batch_pre, preclose_facts, unit_table, preclose_forbid_tokens, preclose_forbid_nums, None, None),
            (f"ART-{code}-12-EML1", f"Week 1 VCO Commercial and Crude Slate Outlook ({ym})", "Commercial/Trading", "email_thread", "eml", "Physical Trader", d05, batch_pre, preclose_facts, unit_table, preclose_forbid_tokens, preclose_forbid_nums, None, None),
            (f"ART-{code}-13-EML2", f"Week 2 Terminal Rack Nominations and Logistics Notice ({ym})", "Logistics", "email_thread", "eml", "Product Scheduler", d12, batch_pre, preclose_facts, cust_plan_table[:6], preclose_forbid_tokens, preclose_forbid_nums, None, None),
            (f"ART-{code}-14-EML3", f"Week 3 Customer Credit, AR Exposure, and Demurrage Review ({ym})", "Finance/O2C", "email_thread", "eml", "Credit Analyst", d18, batch_pre, preclose_facts, cust_plan_table[6:], preclose_forbid_tokens, preclose_forbid_nums, None, None),
            (f"ART-{code}-16-VTT1", f"{ym} Mid-Month VCO Collaboration Call Transcript", "Planning", "meeting_transcript", "vtt", "VCO CI Manager", d15, batch_pre, preclose_facts, unit_table, preclose_forbid_tokens, preclose_forbid_nums, None, None),
            (f"ART-{code}-18-CHAT1", f"{ym} Control Room and Scheduler Dispatch Chat Thread", "Operational", "chat_thread", "chat_json", "Refinery Operator", d08, batch_pre, preclose_facts, unit_table, preclose_forbid_tokens, preclose_forbid_nums, None, None),
            (f"ART-{code}-19-CHAT2", f"{ym} Terminal Rack and Blending Coordination Chat Thread", "Logistics", "chat_thread", "chat_json", "Product Scheduler", d21, batch_pre, preclose_facts, blend_table, preclose_forbid_tokens, preclose_forbid_nums, None, None),
            (f"ART-{code}-20-HANDOVER", f"{ym} Refinery A Control-Room Shift Handover Summary", "Operational", "shift_handover", "md", "Shift Supervisor", d15, batch_pre, preclose_facts, unit_table, preclose_forbid_tokens, preclose_forbid_nums, None, None),
            (f"ART-{code}-21-LIMS", f"{ym} LIMS Product Quality Certification Log", "Operational", "lims_quality_log", "csv", "Lab Coordinator", d21, batch_pre, preclose_facts, blend_table, preclose_forbid_tokens, preclose_forbid_nums, None, None),
            (f"ART-{code}-22-RISK", f"{ym} Monthly Operating Risk and Position Exposure Brief", "Risk", "risk_exposure_brief", "txt", "Risk Analyst", d24, batch_pre, preclose_facts, plan_econ_table, preclose_forbid_tokens, preclose_forbid_nums, None, None),
        ]

        for aid, title, fam, atype, fmt, role, ts, bkey, sfacts, tbl, ftoks, fnums, cspec, snote in month_specs:
            docs.append(
                _make_doc(
                    artifact_id=aid,
                    title=title,
                    artifact_family=fam,
                    artifact_type=atype,
                    file_format=fmt,
                    scenario_id=f"MONTHLY-{code}",
                    batch_key=bkey,
                    author_role=role,
                    authored_at_utc=ts,
                    decision_ids=[dec_id],
                    entity_refs=["SITE-REF-A", "CDU", "4A", "4B", "5A", "TERM-01", "TERM-02", "TERM-03"],
                    structured_facts=sfacts,
                    table_rows=tbl,
                    forbidden_future_tokens=ftoks,
                    forbidden_future_numbers=fnums,
                    chart_spec=cspec,
                    stale_or_disputed_note=snote,
                )
            )

    # =========================================================================
    # PART 2: Scenario A Deep Cluster (K-201 Derate, H2CONT, UC-3) -> 32 docs
    # =========================================================================
    scna_dec_ids = [f"DEC-SCNA-0{i}" for i in range(1, 6)]
    for did, dtime, dtitle, owners, auth_basis, opts, sel in [
        ("DEC-SCNA-01", "2026-06-15T08:25:00Z", "Initial K-201 Recycle Compressor Derate Triage", ["Shift Supervisor", "Refinery Operator"], "ADR-0056 Operational Safety Envelope", ["Hold 36,000 bbl/day", "Clamp HCU feed at 30,000 bbl/day"], "Clamp HCU feed at 30,000 bbl/day"),
        ("DEC-SCNA-02", "2026-06-15T08:40:00Z", "Reject Infeasible 30,001 bbl/day Override and Approve 30,000 bbl/day Plan", ["Shift Supervisor", "Supply Planner"], "ADR-0056 Tier 1 Policy Gate", ["Attempt 30,001 bbl/day", "Approve feasible 30,000 bbl/day LP schedule"], "Approve feasible 30,000 bbl/day LP schedule"),
        ("DEC-SCNA-03", "2026-06-15T09:15:00Z", "Evaluate 24,000 bbl/day Protective Cutback Branch vs 30,000 bbl/day Baseline", ["Supply Planner", "Commercial Manager"], "ADR-0056 Tier 2 Branch Comparison", ["Hold 30,000 bbl/day (1,500 bbl/70 min)", "Cut to 24,000 bbl/day (1,375 bbl/70 min, -125 bbl)"], "Hold 30,000 bbl/day (1,500 bbl/70 min)"),
        ("DEC-SCNA-04", "2026-06-15T14:30:00Z", "Prepare SCN-A-H2CONT SMR Turndown Contingency (57 t/day SMR)", ["Supply Planner", "Refinery Operations Manager"], "ADR-0054 Option A H2 Header Rule", ["Ignore shared H2 limit", "Cap HCU at 25,945 bbl/day (3,750 t/day) if SMR drops to 57 t/day"], "Cap HCU at 25,945 bbl/day (3,750 t/day) if SMR drops to 57 t/day"),
        ("DEC-SCNA-05", "2026-06-22T16:00:00Z", "UC-3 Three-Way Backcast and Planning LP Calibration Update", ["VCO CI Manager", "Supply Planner"], "EQ-09 Fair Backcasting Standard", ["Leave lagged LP yields unchanged", "Recalibrate HCU ULSD yield from 0.430 to 0.442 and butane cap to 0.034"], "Recalibrate HCU ULSD yield from 0.430 to 0.442 and butane cap to 0.034"),
    ]:
        decisions_observable.append({"decision_id": did, "scenario_id": "SCN-A-T125", "decision_time_utc": dtime, "title": dtitle, "decision_owner_roles": owners, "authority_basis": auth_basis, "affected_entities": ["SITE-REF-A", "4B", "K-201", "6", "TK-301", "TERM-01"], "options": opts, "selected_option": sel})

    scna_early_facts = {
        "scenario_id": "SCN-A-T125",
        "event_date": "2026-06-15",
        "unit": "4B (Hydrocracker)",
        "equipment": "K-201",
        "ot_tag": "REFA.HCU.K201.SI_4110.PV",
        "planned_hcu_bpd": 36000.0,
        "observed_derate_cap_bpd": 30000.0,
        "shortfall_bpd": 6000.0,
        "mechanical_root_cause": "UNKNOWN as of cutoff",
    }
    scna_mid_facts = {
        **scna_early_facts,
        "derated_hcu_cap_t_per_day": scn_a["derated_hcu_cap_t_per_day"],
        "infeasible_probe_bpd": 30001.0,
        "hcu_ulsd_output_bpd": scn_a["hcu_ulsd_output_bpd"],
        "hcu_c5_gain_pct": scn_a["hcu_c5_gain_pct"],
        "shift_70min_baseline_bbl": 1500.0,
        "shift_70min_child_24k_bbl": 1375.0,
        "shift_70min_delta_bbl": 125.0,
        "h2_net_supply_normal_t_per_day": 170.0,
        "h2_hcu_headroom_normal_t_per_day": 125.0,
    }
    scna_h2_facts = {
        **scna_mid_facts,
        "h2cont_smr_t_per_day": 57.0,
        "h2cont_net_h2_t_per_day": 120.0,
        "h2cont_headroom_t_per_day": 75.0,
        "h2cont_max_feed_t_per_day": scn_a["h2cont_max_feed_t_per_day"],
        "h2cont_max_feed_bpd": scn_a["h2cont_max_feed_bpd"],
    }
    scna_retro_facts = {**scna_h2_facts, "uc3_backcast": scn_a["uc3_backcast"]}

    scna_table_mid = [
        {"case": "Planned Baseline", "hcu_feed_bpd": 36000.0, "hcu_feed_t_per_day": 5203.3, "h2_headroom_t_per_day": 125.0, "status": "SUPERSEDED"},
        {"case": "SCN-A-T125 Derate", "hcu_feed_bpd": 30000.0, "hcu_feed_t_per_day": 4336.08, "h2_headroom_t_per_day": 125.0, "status": "FEASIBLE_BOUND"},
        {"case": "Infeasible Probe", "hcu_feed_bpd": 30001.0, "hcu_feed_t_per_day": 4336.22, "h2_headroom_t_per_day": 125.0, "status": "INFEASIBLE"},
        {"case": "Child 24k Cutback", "hcu_feed_bpd": 24000.0, "hcu_feed_t_per_day": 3468.86, "h2_headroom_t_per_day": 125.0, "status": "FEASIBLE_ALT"},
    ]
    scna_table_h2 = scna_table_mid + [
        {"case": "SCN-A-H2CONT SMR Turndown", "hcu_feed_bpd": scn_a["h2cont_max_feed_bpd"], "hcu_feed_t_per_day": 3750.0, "h2_headroom_t_per_day": 75.0, "status": "SHARED_H2_CAP"},
    ]
    bc = scn_a["uc3_backcast"]
    scna_bc_table = [
        {"stage": "Original Planning LP", "margin_usd_per_day": bc["pi_orig_plan_usd_per_day"], "delta_usd_per_day": 0.0},
        {"stage": "Recalibrated LP (PO-12b)", "margin_usd_per_day": bc["pi_recal_plan_usd_per_day"], "delta_usd_per_day": bc["lp_calibration_effect_usd_per_day"]},
        {"stage": "Feasible Decision Alt", "margin_usd_per_day": bc["pi_feasible_alt_usd_per_day"], "delta_usd_per_day": bc["decision_time_opportunity_usd_per_day"]},
        {"stage": "Actual Realized", "margin_usd_per_day": bc["pi_actual_usd_per_day"], "delta_usd_per_day": bc["execution_and_exogenous_residual_usd_per_day"]},
    ]

    scna_defs = [
        ("ART-SCNA-01-HANDOVER", "Unit 4B Control-Room Shift Update on K-201 Speed Restriction", "Operational", "shift_handover", "md", "Refinery Operator", "2026-06-15T08:14:00Z", "SCNA_T01", ["DEC-SCNA-01"], scna_early_facts, scna_table_mid[:2], ["SCN-A-H2CONT", "25945", "backcast", "recal"], [25945.1, 3750.0], None),
        ("ART-SCNA-02-CHAT", "Control-Room and Planner Alert Chat (08:12-08:20 UTC)", "Operational", "chat_thread", "chat_json", "Shift Supervisor", "2026-06-15T08:20:00Z", "SCNA_T01", ["DEC-SCNA-01"], scna_early_facts, scna_table_mid[:2], ["SCN-A-H2CONT", "25945", "backcast"], [25945.1, 3750.0], None),
        ("ART-SCNA-03-OTJSON", "K-201 Sparkplug B Telemetry Window (REFA.HCU.K201.SI_4110.PV)", "Data/Technology", "historian_alarm_summary", "json", "Data Engineer", "2026-06-15T08:16:00Z", "SCNA_T01", ["DEC-SCNA-01"], scna_early_facts, scna_table_mid[:2], ["SCN-A-H2CONT", "25945", "backcast"], [25945.1, 3750.0], None),
        ("ART-SCNA-04-EML", "Operations Flash Notice: Unit 4B K-201 Derate to 30,000 bbl/day", "Operational", "email_thread", "eml", "Shift Supervisor", "2026-06-15T08:22:00Z", "SCNA_T01", ["DEC-SCNA-01"], scna_early_facts, scna_table_mid[:2], ["SCN-A-H2CONT", "25945", "backcast"], [25945.1, 3750.0], None),
        ("ART-SCNA-05-MAINT", "Preliminary K-201 Mechanical Triage Note (Root Cause Unknown)", "Maintenance/Reliability", "maintenance_work_summary", "docx", "Maintenance Engineer", "2026-06-15T08:25:00Z", "SCNA_T01", ["DEC-SCNA-01"], scna_early_facts, scna_table_mid[:2], ["SCN-A-H2CONT", "25945", "backcast"], [25945.1, 3750.0], None),
        ("ART-SCNA-06-EML", "Trader Query on ULSD Supply Exposure from Unit 4B Derate", "Commercial/Trading", "email_thread", "eml", "Physical Trader", "2026-06-15T08:28:00Z", "SCNA_T01", ["DEC-SCNA-01"], scna_early_facts, scna_table_mid[:2], ["SCN-A-H2CONT", "25945", "backcast"], [25945.1, 3750.0], None),
        ("ART-SCNA-07-PLAN", "Morning Lagged Planning Base-Case Snapshot (36,000 bbl/day Stale)", "Planning", "supply_plan_note", "txt", "Supply Planner", "2026-06-15T08:15:00Z", "SCNA_T01", ["DEC-SCNA-01"], {"planned_hcu_bpd": 36000.0, "as_of": "2026-06-15T08:15:00Z", "note": "Pre-OT-DELAY-01 lagged plan"}, scna_table_mid[:1], ["30000", "30,000", "SCN-A-H2CONT", "backcast"], [30000.0, 25945.1], None),
        ("ART-SCNA-08-VTT", "08:25 UTC Emergency Operations-Maintenance Huddle Transcript", "Operational", "meeting_transcript", "vtt", "Shift Supervisor", "2026-06-15T08:30:00Z", "SCNA_T01", ["DEC-SCNA-01"], scna_early_facts, scna_table_mid[:2], ["SCN-A-H2CONT", "25945", "backcast"], [25945.1, 3750.0], None),
        ("ART-SCNA-09-MEMO", "Decision Memo: Reject 30,001 bbl/day Probe and Lock 30,000 bbl/day", "Decision", "decision_memorandum", "docx", "Supply Planner", "2026-06-15T08:40:00Z", "SCNA_T02", ["DEC-SCNA-02"], scna_mid_facts, scna_table_mid, ["SCN-A-H2CONT", "25945", "backcast"], [25945.1, 3750.0], None),
        ("ART-SCNA-10-APPROV", "Policy Gate Approval Record (Tier 1 Shift Supervisor Sign-Off)", "Governance", "policy_approval_record", "json", "Shift Supervisor", "2026-06-15T08:42:00Z", "SCNA_T02", ["DEC-SCNA-02"], scna_mid_facts, scna_table_mid, ["SCN-A-H2CONT", "25945", "backcast"], [25945.1, 3750.0], None),
        ("ART-SCNA-11-DECK", "Unit 4B Derate Options Deck: 30k Baseline vs 24k Protective Fork", "Planning", "scenario_planning_deck", "pptx", "Supply Planner", "2026-06-15T09:05:00Z", "SCNA_T02", ["DEC-SCNA-03"], scna_mid_facts, scna_table_mid, ["SCN-A-H2CONT", "25945", "backcast"], [25945.1, 3750.0], None),
        ("ART-SCNA-12-VTT", "09:10 UTC Supply Optimization Branch Review Transcript", "Planning", "meeting_transcript", "vtt", "VCO CI Manager", "2026-06-15T09:15:00Z", "SCNA_T02", ["DEC-SCNA-03"], scna_mid_facts, scna_table_mid, ["SCN-A-H2CONT", "25945", "backcast"], [25945.1, 3750.0], None),
        ("ART-SCNA-13-EML", "Commercial Manager Sign-Off Retaining 30,000 bbl/day Baseline", "Commercial/Trading", "email_thread", "eml", "Commercial Manager", "2026-06-15T09:20:00Z", "SCNA_T02", ["DEC-SCNA-03"], scna_mid_facts, scna_table_mid, ["SCN-A-H2CONT", "25945", "backcast"], [25945.1, 3750.0], None),
        ("ART-SCNA-14-RISK", "ULSD Customer Exposure and Operational Risk Alert (TERM-01..03)", "Risk", "risk_exposure_brief", "txt", "Risk Analyst", "2026-06-15T09:25:00Z", "SCNA_T02", ["DEC-SCNA-03"], scna_mid_facts, scna_table_mid, ["SCN-A-H2CONT", "25945", "backcast"], [25945.1, 3750.0], None),
        ("ART-SCNA-15-LPXLSX", "Scenario A Planning LP Setpoints and ULSD Balance Workbook", "Planning", "lp_model_workbook", "xlsx", "Supply Planner", "2026-06-15T09:30:00Z", "SCNA_T02", ["DEC-SCNA-02", "DEC-SCNA-03"], scna_mid_facts, scna_table_mid, ["SCN-A-H2CONT", "25945", "backcast"], [25945.1, 3750.0], None),
        ("ART-SCNA-16-PLOTLY", "Frozen Plotly HCU Branch Comparison Snapshot (09:15 UTC)", "Management", "frozen_plotly_report_snapshot", "plotly_html", "Supply Planner", "2026-06-15T09:35:00Z", "SCNA_T02", ["DEC-SCNA-03"], scna_mid_facts, scna_table_mid, ["SCN-A-H2CONT", "25945", "backcast"], [25945.1, 3750.0], {"chart_title": "SCN-A-T125 70-Minute Processed Volume (bbl)", "x": ["Baseline 30k", "Child 24k", "Delta"], "y": [1500.0, 1375.0, 125.0], "y_title": "Barrels", "series_name": "70-Min Volume"}),
        ("ART-SCNA-17-LOGCSV", "Pipeline and Rack Dispatch Adjustment Schedule (TERM-01/02/03)", "Logistics", "dispatch_schedule", "csv", "Product Scheduler", "2026-06-15T09:45:00Z", "SCNA_T02", ["DEC-SCNA-03"], scna_mid_facts, scna_table_mid, ["SCN-A-H2CONT", "25945", "backcast"], [25945.1, 3750.0], None),
        ("ART-SCNA-18-CHAT", "Commercial-Logistics Allocation Chat Thread (09:40-10:10 UTC)", "Logistics", "chat_thread", "chat_json", "Product Scheduler", "2026-06-15T10:10:00Z", "SCNA_T02", ["DEC-SCNA-03"], scna_mid_facts, scna_table_mid, ["SCN-A-H2CONT", "25945", "backcast"], [25945.1, 3750.0], None),
        ("ART-SCNA-19-H2MEMO", "SCN-A-H2CONT Shared Hydrogen Header Contingency Memorandum", "Decision", "decision_memorandum", "docx", "Refinery Operations Manager", "2026-06-15T14:30:00Z", "SCNA_T03", ["DEC-SCNA-04"], scna_h2_facts, scna_table_h2, ["backcast", "recal"], [], None),
        ("ART-SCNA-20-H2XLSX", "Plant Hydrogen Header Balance Workbook (170 vs 120 t/day SMR Turndown)", "Planning", "h2_header_workbook", "xlsx", "Supply Planner", "2026-06-15T14:35:00Z", "SCNA_T03", ["DEC-SCNA-04"], scna_h2_facts, scna_table_h2, ["backcast"], [], None),
        ("ART-SCNA-21-EML", "Reliability and Utilities Notice: SMR 57 t/day Contingency Protocol", "Maintenance/Reliability", "email_thread", "eml", "Reliability Engineer", "2026-06-15T14:45:00Z", "SCNA_T03", ["DEC-SCNA-04"], scna_h2_facts, scna_table_h2, ["backcast"], [], None),
        ("ART-SCNA-22-PDF", "Daily Commercial and Operations Review Report (2026-06-15)", "Management", "daily_commercial_review", "pdf", "Commercial Manager", "2026-06-15T16:30:00Z", "SCNA_T03", ["DEC-SCNA-02", "DEC-SCNA-03", "DEC-SCNA-04"], scna_h2_facts, scna_table_h2, ["backcast"], [], None),
        ("ART-SCNA-23-FINEML", "Finance/O2C Penalty and Demurrage Reserve Check for K-201 Event", "Finance/O2C", "email_thread", "eml", "Credit Analyst", "2026-06-15T16:45:00Z", "SCNA_T03", ["DEC-SCNA-03"], scna_h2_facts, scna_table_h2, ["backcast"], [], None),
        ("ART-SCNA-24-OUTMD", "D+1 Execution Confirmation and Shift Outcome Report (2026-06-16)", "Outcome", "execution_confirmation", "md", "Shift Supervisor", "2026-06-16T09:00:00Z", "SCNA_T03", ["DEC-SCNA-02", "DEC-SCNA-03"], scna_h2_facts, scna_table_h2, [], [], None),
        ("ART-SCNA-25-BC-PDF", "UC-3 Three-Way Fair Backcasting Report for K-201 Derate (D+7)", "Outcome", "uc3_backcast_report", "pdf", "VCO CI Manager", "2026-06-22T15:00:00Z", "SCNA_T04", ["DEC-SCNA-05"], scna_retro_facts, scna_bc_table, [], [], None),
        ("ART-SCNA-26-BC-XLSX", "UC-3 Three-Way Margin Variance Attribution Workbook (EQ-09)", "Planning", "uc3_backcast_workbook", "xlsx", "VCO CI Manager", "2026-06-22T15:10:00Z", "SCNA_T04", ["DEC-SCNA-05"], scna_retro_facts, scna_bc_table, [], [], None),
        ("ART-SCNA-27-BC-PLOTLY", "Frozen Plotly UC-3 Three-Way Backcasting Waterfall Snapshot", "Outcome", "frozen_plotly_report_snapshot", "plotly_html", "VCO CI Manager", "2026-06-22T15:20:00Z", "SCNA_T04", ["DEC-SCNA-05"], scna_retro_facts, scna_bc_table, [], [], {"chart_title": "Scenario A UC-3 Three-Way Margin Bridge ($/day)", "x": ["Orig LP", "Recal LP", "Feas Alt", "Actual"], "y": [bc["pi_orig_plan_usd_per_day"], bc["pi_recal_plan_usd_per_day"], bc["pi_feasible_alt_usd_per_day"], bc["pi_actual_usd_per_day"]], "y_title": "USD per day", "series_name": "UC-3 Backcast"}),
        ("ART-SCNA-28-BC-PPTX", "Leadership Backcast and LP Recalibration Review Deck", "Management", "backcast_review_deck", "pptx", "VCO CI Manager", "2026-06-22T16:00:00Z", "SCNA_T04", ["DEC-SCNA-05"], scna_retro_facts, scna_bc_table, [], [], None),
        ("ART-SCNA-29-RCA-DOCX", "K-201 Compressor Derate Root-Cause Analysis (D+7)", "Learning", "root_cause_analysis", "docx", "Reliability Engineer", "2026-06-22T17:00:00Z", "SCNA_T04", ["DEC-SCNA-01", "DEC-SCNA-05"], scna_retro_facts, scna_bc_table, [], [], None),
        ("ART-SCNA-30-VTT", "D+7 Cross-Functional Backcast and Retrospective Call Transcript", "Learning", "meeting_transcript", "vtt", "VCO CI Manager", "2026-06-22T17:30:00Z", "SCNA_T04", ["DEC-SCNA-05"], scna_retro_facts, scna_bc_table, [], [], None),
        ("ART-SCNA-31-EML", "LP Model Recalibration Approval and Governance Notice", "Governance", "email_thread", "eml", "Refinery Operations Manager", "2026-06-24T14:00:00Z", "SCNA_T04", ["DEC-SCNA-05"], scna_retro_facts, scna_bc_table, [], [], None),
        ("ART-SCNA-32-LEARN", "D+30 Scenario A Enterprise Learning Case and Training Record", "Learning", "learning_case", "docx", "VCO CI Manager", "2026-07-15T15:00:00Z", "SCNA_T04", scna_dec_ids, scna_retro_facts, scna_bc_table, [], [], None),
    ]
    for aid, title, fam, atype, fmt, role, ts, bkey, dids, sfacts, tbl, ftoks, fnums, cspec in scna_defs:
        docs.append(
            _make_doc(
                artifact_id=aid,
                title=title,
                artifact_family=fam,
                artifact_type=atype,
                file_format=fmt,
                scenario_id="SCN-A-T125",
                batch_key=bkey,
                author_role=role,
                authored_at_utc=ts,
                decision_ids=dids,
                entity_refs=["SITE-REF-A", "4B", "K-201", "6", "TK-301", "REFA.HCU.K201.SI_4110.PV"],
                structured_facts=sfacts,
                table_rows=tbl,
                forbidden_future_tokens=ftoks,
                forbidden_future_numbers=fnums,
                chart_spec=cspec,
            )
        )

    # =========================================================================
    # PART 3: Scenario B Deep Cluster (TK-101H LOT-44 Hold & Restatement) -> 20 docs
    # Strictly split across 6 exact timestamp milestones matching snapshot timeline_utc:
    # S2-M1 (08:05Z) -> S2-P1 (pub 09:20Z, deliv 09:30Z) -> S2-L1 (pub 09:45Z, deliv 09:50Z)
    # -> S2-P2 (pub 12:30Z, deliv 13:00Z) -> S2-L2 (pub 13:10Z, deliv 13:15Z) -> AUDIT
    # =========================================================================
    for did, dtime, dtitle, owners, opts, sel in [
        ("DEC-SCNB-01", "2026-06-15T09:35:00Z", "Quarantine TK-101H LOT-44 Under Failed Assay S2-P1", ["Lab Coordinator", "Shift Supervisor"], ["Release to CDU charge", "Hold LOT-44 in TK-101H under QUALITY_HOLD"], "Hold LOT-44 in TK-101H under QUALITY_HOLD"),
        ("DEC-SCNB-02", "2026-06-15T10:00:00Z", "Record Planner Decision S2-D1 Under Release S2-L1 (0.0 Days Cover)", ["Supply Planner"], ["Assume LOT-44 will pass", "Plan crude buffer with 0.0 days cover from LOT-44 per S2-L1"], "Plan crude buffer with 0.0 days cover from LOT-44 per S2-L1"),
        ("DEC-SCNB-03", "2026-06-15T13:15:00Z", "Release LOT-44 After Corrected Assay S2-P2 and Restated S2-L2", ["Supply Planner", "Lab Coordinator"], ["Keep LOT-44 held", "Release LOT-44 (500 bbl, +0.002778 days cover) under S2-P2 and S2-L2"], "Release LOT-44 (500 bbl, +0.002778 days cover) under S2-P2 and S2-L2"),
        ("DEC-SCNB-04", "2026-06-22T14:00:00Z", "Close Duplicate S2-M1 Ticket Quarantine and LIMS Restatement Audit", ["Data Engineer", "VCO CI Manager"], ["Ignore duplicate ticket", "Confirm idempotent 500 bbl balance and adopt LIMS retest SLA"], "Confirm idempotent 500 bbl balance and adopt LIMS retest SLA"),
    ]:
        decisions_observable.append({"decision_id": did, "scenario_id": "SCN-B-QUALITY-HOLD", "decision_time_utc": dtime, "title": dtitle, "decision_owner_roles": owners, "authority_basis": "INFO-001 §3 & PO-07 Quality Hold Gate", "affected_entities": ["SITE-REF-A", "TK-101H", "LOT-44", "CDU"], "options": opts, "selected_option": sel})

    scnb_t0810_facts = {
        "scenario_id": "SCN-B-QUALITY-HOLD",
        "event_date": "2026-06-15",
        "movement_id": "S2-M1",
        "lot_id": "LOT-44",
        "tank_id": "TK-101H",
        "volume_bbl": 500.0,
        "ref_sg_60_60": 0.871,
        "mass_kg": scn_b["mass_kg"],
        "receipt_status": "RECEIVED_SEGREGATED",
        "lab_assay_status": "PENDING_SAMPLE_ANALYSIS",
    }
    scnb_t0930_facts = {
        **scnb_t0810_facts,
        "lab_assay_status": "ASSAY_S2_P1_QUALITY_HOLD",
        "assay_id": "S2-P1",
        "lot_status": "QUALITY_HOLD",
        "assay_published_utc": "2026-06-15T09:20:00Z",
        "assay_delivered_utc": "2026-06-15T09:30:00Z",
    }
    scnb_t0950_facts = {
        **scnb_t0930_facts,
        "release_id": "S2-L1",
        "release_published_utc": "2026-06-15T09:45:00Z",
        "release_delivered_utc": "2026-06-15T09:50:00Z",
        "inventory_days_of_cover": 0.0,
    }
    scnb_t1300_facts = {
        **scnb_t0950_facts,
        "lab_assay_status": "ASSAY_S2_P2_RELEASED",
        "superseding_assay_id": "S2-P2",
        "updated_lot_status": "RELEASE",
        "superseding_assay_published_utc": "2026-06-15T12:30:00Z",
        "superseding_assay_delivered_utc": "2026-06-15T13:00:00Z",
    }
    scnb_t1315_facts = {
        **scnb_t1300_facts,
        "superseding_release_id": "S2-L2",
        "superseding_release_published_utc": "2026-06-15T13:10:00Z",
        "superseding_release_delivered_utc": "2026-06-15T13:15:00Z",
        "updated_inventory_days_of_cover": scn_b["post_1315_idc_days"],
    }

    r_m1 = {"record_id": "S2-M1", "time_utc": "2026-06-15T08:05:00Z", "tank": "TK-101H", "lot": "LOT-44", "volume_bbl": 500.0, "status": "RECEIVED_SEGREGATED"}
    r_p1 = {"record_id": "S2-P1", "time_utc": "2026-06-15T09:30:00Z", "tank": "TK-101H", "lot": "LOT-44", "volume_bbl": 500.0, "status": "QUALITY_HOLD"}
    r_l1 = {"record_id": "S2-L1", "time_utc": "2026-06-15T09:50:00Z", "tank": "TK-101H", "lot": "LOT-44", "volume_bbl": 0.0, "status": "IDC_0.0_DAYS"}
    r_p2 = {"record_id": "S2-P2", "time_utc": "2026-06-15T13:00:00Z", "tank": "TK-101H", "lot": "LOT-44", "volume_bbl": 500.0, "status": "RELEASE"}
    r_l2 = {"record_id": "S2-L2", "time_utc": "2026-06-15T13:15:00Z", "tank": "TK-101H", "lot": "LOT-44", "volume_bbl": 500.0, "status": f"IDC_{scn_b['post_1315_idc_days']}_DAYS"}

    forbid_t0810 = ["S2-P1", "QUALITY_HOLD", "S2-L1", "S2-P2", "S2-L2", "09:30:00Z", "09:45:00Z", "09:50:00Z", "12:30:00Z", "13:00:00Z", "13:15:00Z", "0.002778"]
    forbid_t0930 = ["S2-L1", "S2-P2", "S2-L2", "09:45:00Z", "09:50:00Z", "12:30:00Z", "13:00:00Z", "13:15:00Z", "0.002778"]
    forbid_t0950 = ["S2-P2", "S2-L2", "12:30:00Z", "13:00:00Z", "13:15:00Z", "0.002778", "restated release"]
    forbid_t1300 = ["S2-L2", "13:10:00Z", "13:15:00Z", "0.002778"]

    # (aid, title, fam, atype, fmt, role, auth_ts, pub_ts, deliv_ts, bkey, dids, sfacts, tbl, ftoks, fnums, pub_bind)
    scnb_defs = [
        ("ART-SCNB-01-RCPT", "TK-101H Crude Receipt Ticket S2-M1 (LOT-44, 500 bbl)", "Logistics", "receipt_ticket", "json", "Product Scheduler", "2026-06-15T08:05:00Z", "2026-06-15T08:05:00Z", "2026-06-15T08:05:00Z", "SCNB_T0810", ["DEC-SCNB-01"], scnb_t0810_facts, [r_m1], forbid_t0810, [0.002778], None),
        ("ART-SCNB-02-HANDOVER", "Tank Farm Handover: Segregated Receipt LOT-44 in TK-101H", "Operational", "shift_handover", "md", "Refinery Operator", "2026-06-15T08:30:00Z", "2026-06-15T08:30:00Z", "2026-06-15T08:30:00Z", "SCNB_T0810", ["DEC-SCNB-01"], scnb_t0810_facts, [r_m1], forbid_t0810, [0.002778], None),
        ("ART-SCNB-03-EML", "LIMS Alert: Assay S2-P1 Places LOT-44 in QUALITY_HOLD", "Operational", "email_thread", "eml", "Lab Coordinator", "2026-06-15T09:20:00Z", "2026-06-15T09:20:00Z", "2026-06-15T09:30:00Z", "SCNB_T0930", ["DEC-SCNB-01"], scnb_t0930_facts, [r_m1, r_p1], forbid_t0930, [0.002778], None),
        ("ART-SCNB-04-LIMSCSV", "LIMS Certificate S2-P1 for TK-101H LOT-44 (QUALITY_HOLD)", "Operational", "lims_quality_log", "csv", "Lab Coordinator", "2026-06-15T09:20:00Z", "2026-06-15T09:20:00Z", "2026-06-15T09:30:00Z", "SCNB_T0930", ["DEC-SCNB-01"], scnb_t0930_facts, [r_m1, r_p1], forbid_t0930, [0.002778], {"publication_id": "S2-P1", "release_id": "REL-S2-P1", "subject_key": "SITE-REF-A/TK-101H/LOT-44/quality_status", "branch_id": "scn-b-s2", "supersession_ordinal": 1, "supersedes_publication_id": None, "payload": {"status": "QUALITY_HOLD", "assay_id": "S2-P1"}}),
        ("ART-SCNB-05-CHAT", "Lab-Operations Chat on TK-101H Hold (09:30-09:34 UTC)", "Operational", "chat_thread", "chat_json", "Shift Supervisor", "2026-06-15T09:34:00Z", "2026-06-15T09:34:00Z", "2026-06-15T09:34:00Z", "SCNB_T0930", ["DEC-SCNB-01"], scnb_t0930_facts, [r_m1, r_p1], forbid_t0930, [0.002778], None),
        ("ART-SCNB-06-KPIRPT", "Analytical Release S2-L1: Inventory Days of Cover Report (09:50 UTC)", "Planning", "kpi_release_report", "pdf", "Supply Planner", "2026-06-15T09:45:00Z", "2026-06-15T09:45:00Z", "2026-06-15T09:50:00Z", "SCNB_T0950", ["DEC-SCNB-02"], scnb_t0950_facts, [r_m1, r_p1, r_l1], forbid_t0950, [0.002778], {"publication_id": "S2-L1", "release_id": "REL-S2-L1", "subject_key": "SITE-REF-A/TK-101H/LOT-44/inventory_days_of_cover", "branch_id": "scn-b-s2", "supersession_ordinal": 1, "supersedes_publication_id": None, "payload": {"inventory_days_of_cover": 0.0, "release_id": "S2-L1"}}),
        ("ART-SCNB-07-INVXLSX", "Crude Tank Farm Inventory Cover Workbook as of 09:55 UTC (S2-L1)", "Planning", "inventory_cover_workbook", "xlsx", "Supply Planner", "2026-06-15T09:55:00Z", "2026-06-15T09:55:00Z", "2026-06-15T09:55:00Z", "SCNB_T0950", ["DEC-SCNB-02"], scnb_t0950_facts, [r_m1, r_p1, r_l1], forbid_t0950, [0.002778], None),
        ("ART-SCNB-08-D1MEMO", "Planner Decision Memorandum S2-D1 (10:00 UTC Cutoff)", "Decision", "decision_memorandum", "docx", "Supply Planner", "2026-06-15T10:00:00Z", "2026-06-15T10:00:00Z", "2026-06-15T10:00:00Z", "SCNB_T0950", ["DEC-SCNB-02"], scnb_t0950_facts, [r_m1, r_p1, r_l1], forbid_t0950, [0.002778], None),
        ("ART-SCNB-09-D1EML", "Crude Disposition Hold Confirmation Email (S2-D1, 10:00 UTC)", "Logistics", "email_thread", "eml", "Supply Planner", "2026-06-15T10:00:00Z", "2026-06-15T10:00:00Z", "2026-06-15T10:00:00Z", "SCNB_T0950", ["DEC-SCNB-02"], scnb_t0950_facts, [r_m1, r_p1, r_l1], forbid_t0950, [0.002778], None),
        ("ART-SCNB-10-VTT", "09:55 UTC Crude Quality Hold Review Call Transcript", "Planning", "meeting_transcript", "vtt", "Supply Planner", "2026-06-15T10:00:00Z", "2026-06-15T10:00:00Z", "2026-06-15T10:00:00Z", "SCNB_T0950", ["DEC-SCNB-02"], scnb_t0950_facts, [r_m1, r_p1, r_l1], forbid_t0950, [0.002778], None),
        ("ART-SCNB-11-EML", "LIMS Restatement Notice: Assay S2-P2 Releases LOT-44 (12:30Z pub / 13:00Z deliv)", "Operational", "email_thread", "eml", "Lab Coordinator", "2026-06-15T12:30:00Z", "2026-06-15T12:30:00Z", "2026-06-15T13:00:00Z", "SCNB_T1300", ["DEC-SCNB-03"], scnb_t1300_facts, [r_m1, r_p1, r_l1, r_p2], forbid_t1300, [0.002778], None),
        ("ART-SCNB-12-LIMS2CSV", "Corrected LIMS Certificate S2-P2 for TK-101H LOT-44 (RELEASE)", "Operational", "lims_quality_log", "csv", "Lab Coordinator", "2026-06-15T12:30:00Z", "2026-06-15T12:30:00Z", "2026-06-15T13:00:00Z", "SCNB_T1300", ["DEC-SCNB-03"], scnb_t1300_facts, [r_m1, r_p1, r_l1, r_p2], forbid_t1300, [0.002778], {"publication_id": "S2-P2", "release_id": "REL-S2-P2", "subject_key": "SITE-REF-A/TK-101H/LOT-44/quality_status", "branch_id": "scn-b-s2", "supersession_ordinal": 2, "supersedes_publication_id": "S2-P1", "payload": {"status": "RELEASE", "assay_id": "S2-P2"}}),
        ("ART-SCNB-13-L2PDF", "Restated Analytical Release S2-L2: Updated Inventory Days of Cover", "Planning", "kpi_release_report", "pdf", "Supply Planner", "2026-06-15T13:10:00Z", "2026-06-15T13:10:00Z", "2026-06-15T13:15:00Z", "SCNB_T1315", ["DEC-SCNB-03"], scnb_t1315_facts, [r_m1, r_p1, r_l1, r_p2, r_l2], [], [], {"publication_id": "S2-L2", "release_id": "REL-S2-L2", "subject_key": "SITE-REF-A/TK-101H/LOT-44/inventory_days_of_cover", "branch_id": "scn-b-s2", "supersession_ordinal": 2, "supersedes_publication_id": "S2-L1", "payload": {"inventory_days_of_cover": scn_b["post_1315_idc_days"], "release_id": "S2-L2"}}),
        ("ART-SCNB-14-RELXLSX", "Updated Crude Inventory Cover Workbook Post-S2-L2 (13:20 UTC)", "Planning", "inventory_cover_workbook", "xlsx", "Supply Planner", "2026-06-15T13:20:00Z", "2026-06-15T13:20:00Z", "2026-06-15T13:20:00Z", "SCNB_T1315", ["DEC-SCNB-03"], scnb_t1315_facts, [r_m1, r_p1, r_l1, r_p2, r_l2], [], [], None),
        ("ART-SCNB-15-DQJSON", "Integration Inbox Idempotency and Conflict Quarantine Notice (S2-M1)", "Data/Technology", "dq_incident_notice", "json", "Data Engineer", "2026-06-15T13:30:00Z", "2026-06-15T13:30:00Z", "2026-06-15T13:30:00Z", "SCNB_T1315", ["DEC-SCNB-04"], scnb_t1315_facts, [r_m1, r_p1, r_l1, r_p2, r_l2], [], [], None),
        ("ART-SCNB-16-RELMEMO", "LOT-44 Release Authorization and Tank Lineup Memo (TK-101H -> TK-102)", "Decision", "decision_memorandum", "docx", "Shift Supervisor", "2026-06-15T13:45:00Z", "2026-06-15T13:45:00Z", "2026-06-15T13:45:00Z", "SCNB_T1315", ["DEC-SCNB-03"], scnb_t1315_facts, [r_m1, r_p1, r_l1, r_p2, r_l2], [], [], None),
        ("ART-SCNB-17-PLOTLY", "Frozen Plotly Scenario B Temporal Restatement Audit Snapshot", "Governance", "frozen_plotly_report_snapshot", "plotly_html", "Data Engineer", "2026-06-16T10:00:00Z", "2026-06-16T10:00:00Z", "2026-06-16T10:00:00Z", "SCNB_AUDIT", ["DEC-SCNB-04"], scnb_t1315_facts, [r_m1, r_p1, r_l1, r_p2, r_l2], [], [], None),
        ("ART-SCNB-18-AUDITDK", "Scenario B Temporal Replay and Idempotency Verification Deck", "Governance", "audit_review_deck", "pptx", "Data Engineer", "2026-06-18T15:00:00Z", "2026-06-18T15:00:00Z", "2026-06-18T15:00:00Z", "SCNB_AUDIT", ["DEC-SCNB-04"], scnb_t1315_facts, [r_m1, r_p1, r_l1, r_p2, r_l2], [], [], None),
        ("ART-SCNB-19-OUTMD", "Scenario B Outcome Summary: Zero Replay Leakage on S2-D1", "Outcome", "outcome_report", "md", "VCO CI Manager", "2026-06-22T14:00:00Z", "2026-06-22T14:00:00Z", "2026-06-22T14:00:00Z", "SCNB_AUDIT", ["DEC-SCNB-04"], scnb_t1315_facts, [r_m1, r_p1, r_l1, r_p2, r_l2], [], [], None),
        ("ART-SCNB-20-LEARN", "D+7 LIMS Retest Protocol and Bitemporal Audit Learning Note", "Learning", "learning_case", "docx", "Lab Coordinator", "2026-06-22T16:00:00Z", "2026-06-22T16:00:00Z", "2026-06-22T16:00:00Z", "SCNB_AUDIT", ["DEC-SCNB-04"], scnb_t1315_facts, [r_m1, r_p1, r_l1, r_p2, r_l2], [], [], None),
    ]
    for aid, title, fam, atype, fmt, role, auth_ts, pub_ts, deliv_ts, bkey, dids, sfacts, tbl, ftoks, fnums, pub_bind in scnb_defs:
        cspec = None
        if fmt == "plotly_html":
            cspec = {"chart_title": "Scenario B TK-101H Inventory Days of Cover by Release", "x": ["S2-L1 (09:50Z)", "S2-L2 (13:15Z)"], "y": [0.0, scn_b["post_1315_idc_days"]], "y_title": "Days of Cover", "series_name": "LOT-44 Cover"}
        docs.append(
            _make_doc(
                artifact_id=aid,
                title=title,
                artifact_family=fam,
                artifact_type=atype,
                file_format=fmt,
                scenario_id="SCN-B-QUALITY-HOLD",
                batch_key=bkey,
                author_role=role,
                authored_at_utc=auth_ts,
                published_at_utc=pub_ts,
                delivered_at_utc=deliv_ts,
                decision_ids=dids,
                entity_refs=["SITE-REF-A", "TK-101H", "LOT-44", "CDU"],
                structured_facts=sfacts,
                table_rows=tbl,
                forbidden_future_tokens=ftoks,
                forbidden_future_numbers=fnums,
                chart_spec=cspec,
                publication_binding=pub_bind,
            )
        )

    # =========================================================================
    # PART 4: Scenario C Hurricane Harvey Cluster (2017-08-24 .. 2017-09-25) -> 36 docs
    # Respects exact observed NOAA/NHC/NCEI/EIA publication dates!
    # EIA week-ending 2017-09-08 trough (60.7% / 5,721 kbpd) appears ONLY on >= 2017-09-14!
    # =========================================================================
    for did, dtime, dtitle, owners, opts, sel in [
        ("DEC-SCNC-01", "2017-08-24T12:00:00Z", "Pre-Advisory Harvey Readiness and Tank Topping Posture", ["Refinery Operations Manager", "Supply Planner"], ["Take no action", "Top ULSD tanks and stage storm staffing at 180,000 bbl/day nominal"], "Top ULSD tanks and stage storm staffing at 180,000 bbl/day nominal"),
        ("DEC-SCNC-02", "2017-08-26T12:00:00Z", "Landfall 48h Curtailment (-66,600 bbl/day) and TERM-03 Rack Hold", ["Commercial Manager", "Refinery Operations Manager"], ["Hold 180,000 bbl/day", "Curtail to 113,400 bbl/day (-37%) and execute TERM-03 2-day truck hold"], "Curtail to 113,400 bbl/day (-37%) and execute TERM-03 2-day truck hold"),
        ("DEC-SCNC-03", "2017-08-31T12:00:00Z", "Escalate Severe Flood Minimum Continuous Turndown (105,000 bbl/day)", ["Refinery Operations Manager", "Commercial Manager"], ["Full emergency cold shutdown", "Hold minimum continuous 105,000 bbl/day (-75,000 bbl/day loss)"], "Hold minimum continuous 105,000 bbl/day (-75,000 bbl/day loss)"),
        ("DEC-SCNC-04", "2017-08-31T16:00:00Z", "Execute UC-4 Economic Mode Swing (Max-Distillate Under Storm Pricing)", ["Supply Planner", "Commercial Manager"], ["Balanced mode", "Max-distillate mode", "Max-gasoline mode"], "Max-distillate mode"),
        ("DEC-SCNC-05", "2017-09-25T15:00:00Z", "Adopt Harvey Rainfall-Dominance Risk Model and Flood Playbook", ["Risk Analyst", "VCO CI Manager"], ["Keep wind-only hurricane rubric", "Adopt PyMC rainfall/wind/surge curtailment model and TERM-03 contingency"], "Adopt PyMC rainfall/wind/surge curtailment model and TERM-03 contingency"),
    ]:
        decisions_observable.append({"decision_id": did, "scenario_id": "SCN-C-HARVEY-2017", "decision_time_utc": dtime, "title": dtitle, "decision_owner_roles": owners, "authority_basis": "ADR-0056 Escalation & ADR-0077 D-14", "affected_entities": ["SITE-REF-A", "TERM-01", "TERM-02", "TERM-03", "TK-301", "TK-302"], "options": opts, "selected_option": sel})

    scnc_pre_facts = {
        "scenario_id": "SCN-C-HARVEY-2017",
        "cutoff_slug": "pre_advisory",
        "as_of_utc": "2017-08-24T12:00:00Z",
        "crude_charge_bpd": 180000.0,
        "unplanned_capacity_loss_bpd": 0.0,
        "ulsd_buffer_bbl": 190000.0,
        "ulsd_committed_demand_bpd": 43000.0,
        "expected_ulsd_otif_pct": 100.0,
        "status": "Pre-advisory readiness; storm track uncertain",
    }
    scnc_lf26_early_facts = {
        "scenario_id": "SCN-C-HARVEY-2017",
        "cutoff_slug": "landfall_early_advisory",
        "as_of_utc": "2017-08-26T08:15:00Z",
        "observed_nhc_advisory_016_winds_mph": 65,
        "observed_nhc_advisory_023_winds_mph": 130,
        "observed_nhc_peak_vmax_kt": 115,
        "crude_charge_nominal_bpd": 180000.0,
        "term03_status": "FLOOD_ACCESS_RISK_ACTIVE",
    }
    scnc_lf26_pymc_facts = {
        **scnc_lf26_early_facts,
        "cutoff_slug": "landfall_48h",
        "as_of_utc": "2017-08-26T12:00:00Z",
        "pymc_median_curtailment_frac": scn_c["pymc_median_curtailment_frac"],
        "pymc_median_loss_bpd": scn_c["pymc_median_loss_bpd"],
        "median_flood_loss_bpd": scn_c["median_realization"]["loss_bpd"],
        "median_effective_charge_bpd": scn_c["median_realization"]["effective_charge_bpd"],
        "median_ulsd_otif_pct": scn_c["median_realization"]["ulsd_otif_pct"],
        "median_ulsd_penalty_usd": scn_c["median_realization"]["ulsd_penalty_usd"],
        "term03_truck_outage_days": scn_c["median_realization"]["term03_truck_outage_days"],
    }
    # 2017-08-31 morning (08:00..11:00Z): derived Hobby 5-day rain (940.0 mm), derived peak wind (31.3 kt),
    # derived closest approach (142.5 km on 2017-08-28T18:00Z), and observed EIA pre-Harvey WE 2017-08-25 baseline (96.0% / 9,293 kbpd).
    # ZERO 12:00Z severe turndown decision (105,000 / 75,000), ZERO 14:30Z UC-4 mode swing, ZERO 2017-09-13 EIA trough!
    scnc_post31_am_facts = {
        **scnc_lf26_pymc_facts,
        "cutoff_slug": "post_landfall_morning_obs",
        "as_of_utc": "2017-08-31T11:00:00Z",
        "derived_closest_approach_km": 142.5,
        "derived_hobby_5day_prcp_mm": 940.0,
        "derived_hobby_peak_wsf2_kt": 31.3,
        "observed_eia_padd3_util_we20170825_pct": 96.0,
        "observed_eia_padd3_crude_we20170825_kbpd": 9293.0,
    }
    scnc_post31_sev_facts = {
        **scnc_post31_am_facts,
        "cutoff_slug": "post_landfall_severe_turndown",
        "as_of_utc": "2017-08-31T12:00:00Z",
        "severe_loss_bpd": scn_c["severe_realization"]["loss_bpd"],
        "severe_effective_charge_bpd": scn_c["severe_realization"]["effective_charge_bpd"],
        "severe_ulsd_otif_pct": scn_c["severe_realization"]["ulsd_otif_pct"],
        "severe_ulsd_penalty_usd": scn_c["severe_realization"]["ulsd_penalty_usd"],
    }
    scnc_post31_uc4_facts = {
        **scnc_post31_sev_facts,
        "cutoff_slug": "post_landfall_uc4_swing",
        "as_of_utc": "2017-08-31T16:00:00Z",
        "uc4_modes": scn_c["uc4_modes"],
    }
    scnc_posteia_facts = {
        **scnc_post31_uc4_facts,
        "cutoff_slug": "post_eia_trough_retro",
        "observed_eia_padd3_util_trough_we20170908_pct": 60.7,
        "observed_eia_padd3_crude_trough_we20170908_kbpd": 5721.0,
        "derived_eia_padd3_util_drop_rel_pct": -36.7708,
        "derived_eia_padd3_crude_drop_rel_pct": -38.4375,
    }

    scnc_pre_tbl = [
        {"terminal": "TERM-01", "ulsd_demand_bpd": 17500.0, "status": "OPEN", "otif_pct": 100.0},
        {"terminal": "TERM-02", "ulsd_demand_bpd": 13500.0, "status": "OPEN", "otif_pct": 100.0},
        {"terminal": "TERM-03", "ulsd_demand_bpd": 12000.0, "status": "OPEN", "otif_pct": 100.0},
    ]
    scnc_lf26_early_tbl = [
        {"advisory": "NHC-016", "issued_utc": "2017-08-24T15:00:00Z", "max_winds_mph": 65.0, "peak_vmax_kt": 55.0},
        {"advisory": "NHC-023", "issued_utc": "2017-08-26T03:00:00Z", "max_winds_mph": 130.0, "peak_vmax_kt": 115.0},
    ]
    scnc_lf26_tbl = [
        {"realization": "MILD_OUTER_BAND", "curtailment": 0.15, "loss_bpd": 27000.0, "eff_charge_bpd": 153000.0, "ulsd_otif_pct": 100.0, "margin_effect_usd": 486000.0},
        {"realization": "HARVEY_MEDIAN_FLOOD", "curtailment": 0.37, "loss_bpd": 66600.0, "eff_charge_bpd": 113400.0, "ulsd_otif_pct": 88.8372, "margin_effect_usd": 1198800.0},
    ]
    scnc_post31_tbl = scnc_lf26_tbl + [
        {"realization": "SEVERE_FLOOD_MIN_TURNDOWN", "curtailment": 0.416667, "loss_bpd": 75000.0, "eff_charge_bpd": 105000.0, "ulsd_otif_pct": scn_c["severe_realization"]["ulsd_otif_pct"], "margin_effect_usd": scn_c["severe_realization"]["margin_effect_usd"]},
    ]
    scnc_uc4_tbl = [
        {"mode": k, "margin_usd_per_day": v["margin_usd_per_day"], "ulsd_bpd": v["ulsd_bpd"], "bob_bpd": v["bob_bpd"]}
        for k, v in scn_c["uc4_modes"].items()
    ]

    forbid_pre24 = ["142.5", "66600", "66,600", "75000", "75,000", "940.0", "60.7", "5721", "5,721", "2017-08-26", "2017-08-31", "advisory 023", "0.371404"]
    forbid_pre24_nums = [142.5, 66600.0, 75000.0, 940.0, 60.7, 5721.0, 0.371404]
    forbid_lf26_early = ["142.5", "0.371404", "66852", "66,852", "66600", "66,600", "75000", "75,000", "940.0", "60.7", "5721", "2017-08-31"]
    forbid_lf26_early_nums = [142.5, 0.371404, 66852.7, 66600.0, 75000.0, 940.0, 60.7, 5721.0]
    forbid_lf26_pymc = ["142.5", "75000", "75,000", "940.0", "60.7", "5721", "5,721", "2017-08-31", "36.7708", "38.4375"]
    forbid_lf26_pymc_nums = [142.5, 75000.0, 940.0, 60.7, 5721.0]
    forbid_post31_am = ["75000", "75,000", "105000", "105,000", "max_distillate", "60.7", "5721", "5,721", "36.7708", "38.4375", "2017-09-08"]
    forbid_post31_am_nums = [75000.0, 105000.0, 60.7, 5721.0]
    forbid_preeia = ["60.7", "5721", "5,721", "36.7708", "38.4375", "2017-09-08"]
    forbid_preeia_nums = [60.7, 5721.0]

    scnc_defs = [
        # SCNC_PRE24 (2017-08-24, 8 files — pre-advisory, SYNTHETIC/DERIVED only!)
        ("ART-SCNC-01-NOAA", "Pre-Advisory Gulf Weather Watch Pointer (2017-08-24)", "Risk", "external_advisory_summary", "json", "Risk Analyst", "2017-08-24T07:45:00Z", "SCNC_PRE24", ["DEC-SCNC-01"], scnc_pre_facts, scnc_pre_tbl, forbid_pre24, forbid_pre24_nums, "uri", "https://www.nhc.noaa.gov/archive/2017/HARVEY.shtml", None, {"publication_id": "SCNC-PRE24", "release_id": "REL-SCNC-PRE24", "subject_key": "SITE-REF-A/harvey/unplanned_capacity_loss", "branch_id": "scn-c-harvey", "supersession_ordinal": 1, "supersedes_publication_id": None, "payload": {"unplanned_capacity_loss_bpd": 0.0}}, ["SYNTHETIC", "DERIVED"]),
        ("ART-SCNC-02-OPS", "Refinery A Pre-Storm Readiness Shift Handover (2017-08-24)", "Operational", "shift_handover", "md", "Shift Supervisor", "2017-08-24T08:00:00Z", "SCNC_PRE24", ["DEC-SCNC-01"], scnc_pre_facts, scnc_pre_tbl, forbid_pre24, forbid_pre24_nums, None, None, None, None, ["SYNTHETIC", "DERIVED"]),
        ("ART-SCNC-03-EML", "Commercial Pre-Storm Inventory Topping Email Thread (2017-08-24)", "Commercial/Trading", "email_thread", "eml", "Physical Trader", "2017-08-24T09:15:00Z", "SCNC_PRE24", ["DEC-SCNC-01"], scnc_pre_facts, scnc_pre_tbl, forbid_pre24, forbid_pre24_nums, None, None, None, None, ["SYNTHETIC", "DERIVED"]),
        ("ART-SCNC-04-CHAT", "Scheduler Pre-Storm Terminal Readiness Chat (TERM-01..03)", "Logistics", "chat_thread", "chat_json", "Product Scheduler", "2017-08-24T09:45:00Z", "SCNC_PRE24", ["DEC-SCNC-01"], scnc_pre_facts, scnc_pre_tbl, forbid_pre24, forbid_pre24_nums, None, None, None, None, ["SYNTHETIC", "DERIVED"]),
        ("ART-SCNC-05-INVXLSX", "Pre-Advisory Tankage and Terminal Buffer Workbook (190k bbl ULSD)", "Planning", "inventory_buffer_workbook", "xlsx", "Supply Planner", "2017-08-24T10:30:00Z", "SCNC_PRE24", ["DEC-SCNC-01"], scnc_pre_facts, scnc_pre_tbl, forbid_pre24, forbid_pre24_nums, None, None, None, None, ["SYNTHETIC", "DERIVED"]),
        ("ART-SCNC-06-MEMO", "Hurricane Readiness Posture Decision Memo (2017-08-24T12:00Z)", "Decision", "decision_memorandum", "docx", "Refinery Operations Manager", "2017-08-24T12:00:00Z", "SCNC_PRE24", ["DEC-SCNC-01"], scnc_pre_facts, scnc_pre_tbl, forbid_pre24, forbid_pre24_nums, None, None, None, None, ["SYNTHETIC", "DERIVED"]),
        ("ART-SCNC-07-VTT", "Pre-Storm Readiness Coordination Call Transcript (2017-08-24)", "Operational", "meeting_transcript", "vtt", "Refinery Operations Manager", "2017-08-24T11:30:00Z", "SCNC_PRE24", ["DEC-SCNC-01"], scnc_pre_facts, scnc_pre_tbl, forbid_pre24, forbid_pre24_nums, None, None, None, None, ["SYNTHETIC", "DERIVED"]),
        ("ART-SCNC-08-PDF", "Pre-Advisory Gulf Coast Exposure Summary Report (2017-08-24)", "Risk", "exposure_report", "pdf", "Risk Analyst", "2017-08-24T11:50:00Z", "SCNC_PRE24", ["DEC-SCNC-01"], scnc_pre_facts, scnc_pre_tbl, forbid_pre24, forbid_pre24_nums, None, None, None, None, ["SYNTHETIC", "DERIVED"]),
        # SCNC_LF26_EARLY (2017-08-26 04:00..08:15Z, 3 files — NHC 016/023 ONLY, ZERO PyMC 0.371404 & ZERO 142.5!)
        ("ART-SCNC-09-NOAA23", "NHC Advisory 016 and 023 Landfall Summary (130 mph / 115 kt Peak)", "Risk", "external_advisory_summary", "json", "Risk Analyst", "2017-08-26T04:00:00Z", "SCNC_LF26_EARLY", ["DEC-SCNC-02"], scnc_lf26_early_facts, scnc_lf26_early_tbl, forbid_lf26_early, forbid_lf26_early_nums, "uri", "https://www.nhc.noaa.gov/archive/2017/al09/al092017.public.023.shtml", None, None, ["OBSERVED", "SYNTHETIC"]),
        ("ART-SCNC-10-TRADEML", "Trader Alert: Gulf Coast Crack Spike and Replacement Barrels (2017-08-26)", "Commercial/Trading", "email_thread", "eml", "Physical Trader", "2017-08-26T08:05:00Z", "SCNC_LF26_EARLY", ["DEC-SCNC-02"], scnc_lf26_early_facts, scnc_lf26_early_tbl, forbid_lf26_early, forbid_lf26_early_nums, None, None, None, None, ["OBSERVED", "SYNTHETIC"]),
        ("ART-SCNC-11-CHAT", "Scheduler Emergency Chat: TERM-03 Pasadena Flood Truck Hold", "Logistics", "chat_thread", "chat_json", "Product Scheduler", "2017-08-26T08:15:00Z", "SCNC_LF26_EARLY", ["DEC-SCNC-02"], scnc_lf26_early_facts, scnc_lf26_early_tbl, forbid_lf26_early, forbid_lf26_early_nums, None, None, None, None, ["OBSERVED", "SYNTHETIC"]),
        # SCNC_LF26_PYMC (2017-08-26 08:30..12:00Z, 7 files — PyMC p50 & median case, STILL ZERO 142.5!)
        ("ART-SCNC-12-PYMC", "PyMC Probabilistic Harvey Curtailment Output (p50 = 0.371404)", "Risk", "pymc_model_output", "json", "Risk Analyst", "2017-08-26T08:30:00Z", "SCNC_LF26_PYMC", ["DEC-SCNC-02"], scnc_lf26_pymc_facts, scnc_lf26_tbl, forbid_lf26_pymc, forbid_lf26_pymc_nums, "query", None, None, {"publication_id": "SCNC-LF26", "release_id": "REL-SCNC-LF26", "subject_key": "SITE-REF-A/harvey/unplanned_capacity_loss", "branch_id": "scn-c-harvey", "supersession_ordinal": 2, "supersedes_publication_id": "SCNC-PRE24", "payload": {"unplanned_capacity_loss_bpd": 66600.0}}, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        ("ART-SCNC-13-PLOTLY", "Frozen Plotly Harvey Landfall 48h Curtailment and OTIF Snapshot", "Risk", "frozen_plotly_report_snapshot", "plotly_html", "Risk Analyst", "2017-08-26T08:40:00Z", "SCNC_LF26_PYMC", ["DEC-SCNC-02"], scnc_lf26_pymc_facts, scnc_lf26_tbl, forbid_lf26_pymc, forbid_lf26_pymc_nums, None, None, {"chart_title": "Harvey Landfall 48h Capacity Loss Cases (bbl/day)", "x": ["Mild Outer Band", "Median Flood Ref", "PyMC p50"], "y": [27000.0, 66600.0, scn_c["pymc_median_loss_bpd"]], "y_title": "Unplanned Capacity Loss (bbl/day)", "series_name": "Harvey Loss"}, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        ("ART-SCNC-14-DECK", "Emergency Supply Optimization and Curtailment Deck (2017-08-26)", "Planning", "scenario_planning_deck", "pptx", "Supply Planner", "2017-08-26T09:15:00Z", "SCNC_LF26_PYMC", ["DEC-SCNC-02"], scnc_lf26_pymc_facts, scnc_lf26_tbl, forbid_lf26_pymc, forbid_lf26_pymc_nums, None, None, None, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        ("ART-SCNC-15-EXPXLSX", "Commercial Exposure and ULSD Customer Penalty Workbook (2017-08-26)", "Commercial/Trading", "commercial_exposure_workbook", "xlsx", "Commercial Manager", "2017-08-26T09:45:00Z", "SCNC_LF26_PYMC", ["DEC-SCNC-02"], scnc_lf26_pymc_facts, scnc_lf26_tbl, forbid_lf26_pymc, forbid_lf26_pymc_nums, None, None, None, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        ("ART-SCNC-16-VTT", "10:00 UTC Emergency Supply Optimization Call Transcript (2017-08-26)", "Planning", "meeting_transcript", "vtt", "Commercial Manager", "2017-08-26T10:30:00Z", "SCNC_LF26_PYMC", ["DEC-SCNC-02"], scnc_lf26_pymc_facts, scnc_lf26_tbl, forbid_lf26_pymc, forbid_lf26_pymc_nums, None, None, None, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        ("ART-SCNC-17-MEMO", "Recommendation Memo: 66,600 bbl/day Median Curtailment and Rack Hold", "Decision", "decision_memorandum", "docx", "Supply Planner", "2017-08-26T11:30:00Z", "SCNC_LF26_PYMC", ["DEC-SCNC-02"], scnc_lf26_pymc_facts, scnc_lf26_tbl, forbid_lf26_pymc, forbid_lf26_pymc_nums, None, None, None, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        ("ART-SCNC-18-APPEML", "Commercial Manager Escalation Approval for Landfall Curtailment (12:00Z)", "Governance", "email_thread", "eml", "Commercial Manager", "2017-08-26T12:00:00Z", "SCNC_LF26_PYMC", ["DEC-SCNC-02"], scnc_lf26_pymc_facts, scnc_lf26_tbl, forbid_lf26_pymc, forbid_lf26_pymc_nums, None, None, None, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        # SCNC_POST31_AM (2017-08-31 08:00..11:00Z, 4 files — rainfall/approach/EIA WE 08-25 ONLY, ZERO 12:00Z severe turndown or 16:00Z UC-4!)
        ("ART-SCNC-19-EIA", "EIA Pre-Harvey Baseline (96.0% WE 2017-08-25) and Derived 940 mm Hobby Rainfall Digest", "Risk", "external_advisory_summary", "json", "Risk Analyst", "2017-08-31T08:00:00Z", "SCNC_POST31_AM", ["DEC-SCNC-03"], scnc_post31_am_facts, scnc_lf26_tbl, forbid_post31_am, forbid_post31_am_nums, "uri", "https://www.eia.gov/petroleum/supply/weekly/", None, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        ("ART-SCNC-20-HANDOVER", "Flood Operations Control-Room Log Ahead of Severe Turndown Review (2017-08-31)", "Operational", "shift_handover", "md", "Shift Supervisor", "2017-08-31T09:00:00Z", "SCNC_POST31_AM", ["DEC-SCNC-03"], scnc_post31_am_facts, scnc_lf26_tbl, forbid_post31_am, forbid_post31_am_nums, None, None, None, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        ("ART-SCNC-21-EML", "Operations Escalation Email: Evaluating Continuous Turndown Floor (2017-08-31)", "Operational", "email_thread", "eml", "Refinery Operations Manager", "2017-08-31T10:15:00Z", "SCNC_POST31_AM", ["DEC-SCNC-03"], scnc_post31_am_facts, scnc_lf26_tbl, forbid_post31_am, forbid_post31_am_nums, None, None, None, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        ("ART-SCNC-22-LOGCSV", "Revised Customer Allocation and Marine Outage Schedule (TERM-02/03)", "Logistics", "allocation_schedule", "csv", "Product Scheduler", "2017-08-31T11:00:00Z", "SCNC_POST31_AM", ["DEC-SCNC-03"], scnc_post31_am_facts, scnc_lf26_tbl, forbid_post31_am, forbid_post31_am_nums, None, None, None, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        # SCNC_POST31_SEV (2017-08-31 12:00Z, 1 file — severe turndown decision, ZERO UC-4 mode swing yet!)
        ("ART-SCNC-23-SEVMEMO", "Severe Flood Turndown Escalation Decision Memo (2017-08-31T12:00Z)", "Decision", "decision_memorandum", "docx", "Refinery Operations Manager", "2017-08-31T12:00:00Z", "SCNC_POST31_SEV", ["DEC-SCNC-03"], scnc_post31_sev_facts, scnc_post31_tbl, forbid_preeia + ["max_distillate"], forbid_preeia_nums, None, None, None, {"publication_id": "SCNC-POST31", "release_id": "REL-SCNC-POST31", "subject_key": "SITE-REF-A/harvey/unplanned_capacity_loss", "branch_id": "scn-c-harvey", "supersession_ordinal": 3, "supersedes_publication_id": "SCNC-LF26", "payload": {"unplanned_capacity_loss_bpd": 75000.0}}, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        # SCNC_POST31_UC4 (2017-08-31 14:30..17:30Z, 5 files — UC-4 economic mode swing, STILL ZERO 2017-09-13 EIA trough!)
        ("ART-SCNC-24-UC4XLSX", "UC-4 Economic Mode Swing LP Workbook (Balanced vs Max-Distillate vs Max-Gas)", "Planning", "uc4_mode_swing_workbook", "xlsx", "Supply Planner", "2017-08-31T14:30:00Z", "SCNC_POST31_UC4", ["DEC-SCNC-04"], scnc_post31_uc4_facts, scnc_uc4_tbl, forbid_preeia, forbid_preeia_nums, None, None, None, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        ("ART-SCNC-25-UC4DECK", "UC-4 Storm Crack Mode Swing Leadership Deck (2017-08-31)", "Management", "uc4_mode_swing_deck", "pptx", "Commercial Manager", "2017-08-31T15:15:00Z", "SCNC_POST31_UC4", ["DEC-SCNC-04"], scnc_post31_uc4_facts, scnc_uc4_tbl, forbid_preeia, forbid_preeia_nums, None, None, None, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        ("ART-SCNC-26-PLOTLY", "Frozen Plotly Harvey Post-Landfall & UC-4 Mode Comparison Snapshot", "Management", "frozen_plotly_report_snapshot", "plotly_html", "Commercial Manager", "2017-08-31T15:30:00Z", "SCNC_POST31_UC4", ["DEC-SCNC-04"], scnc_post31_uc4_facts, scnc_uc4_tbl, forbid_preeia, forbid_preeia_nums, None, None, {"chart_title": "Scenario C UC-4 Mode Margins Under Storm Pricing ($/day)", "x": ["Balanced", "Max Distillate", "Max Gasoline"], "y": [scn_c["uc4_modes"]["balanced"]["margin_usd_per_day"], scn_c["uc4_modes"]["max_distillate"]["margin_usd_per_day"], scn_c["uc4_modes"]["max_gasoline"]["margin_usd_per_day"]], "y_title": "USD per day", "series_name": "UC-4 Margin"}, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        ("ART-SCNC-27-FINEML", "Finance/O2C Storm Force-Majeure and Customer Penalty Reserve Note", "Finance/O2C", "email_thread", "eml", "Credit Analyst", "2017-08-31T16:30:00Z", "SCNC_POST31_UC4", ["DEC-SCNC-03", "DEC-SCNC-04"], scnc_post31_uc4_facts, scnc_post31_tbl, forbid_preeia, forbid_preeia_nums, None, None, None, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        ("ART-SCNC-28-DAILYPDF", "Daily Commercial and Risk Review Report (2017-08-31)", "Management", "daily_commercial_review", "pdf", "Commercial Manager", "2017-08-31T17:30:00Z", "SCNC_POST31_UC4", ["DEC-SCNC-03", "DEC-SCNC-04"], scnc_post31_uc4_facts, scnc_post31_tbl, forbid_preeia, forbid_preeia_nums, None, None, None, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        # SCNC_RETRO_EARLY (2017-09-01..2017-09-12, 4 files — STILL before 2017-09-13 EIA trough release!)
        ("ART-SCNC-29-OUTMD", "D+1 Harvey Execution Confirmation and Recovery Ramp Report (2017-09-01)", "Outcome", "execution_confirmation", "md", "Refinery Operations Manager", "2017-09-01T14:00:00Z", "SCNC_RETRO_EARLY", ["DEC-SCNC-03", "DEC-SCNC-04"], scnc_post31_uc4_facts, scnc_post31_tbl, forbid_preeia, forbid_preeia_nums, None, None, None, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        ("ART-SCNC-30-RETROPDF", "D+7 Hurricane Harvey Commercial and Operational Retrospective Report", "Outcome", "performance_retrospective", "pdf", "VCO CI Manager", "2017-09-07T15:00:00Z", "SCNC_RETRO_EARLY", ["DEC-SCNC-02", "DEC-SCNC-03", "DEC-SCNC-04"], scnc_post31_uc4_facts, scnc_post31_tbl, forbid_preeia, forbid_preeia_nums, None, None, None, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        ("ART-SCNC-31-VTT", "D+7 Harvey Cross-Functional After-Action Review Call Transcript", "Learning", "meeting_transcript", "vtt", "VCO CI Manager", "2017-09-07T16:00:00Z", "SCNC_RETRO_EARLY", ["DEC-SCNC-05"], scnc_post31_uc4_facts, scnc_post31_tbl, forbid_preeia, forbid_preeia_nums, None, None, None, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        ("ART-SCNC-32-RISKTXT", "Post-Harvey Rainfall-vs-Wind Risk Model Validation Brief (2017-09-12)", "Risk", "risk_model_validation", "txt", "Risk Analyst", "2017-09-12T14:00:00Z", "SCNC_RETRO_EARLY", ["DEC-SCNC-05"], scnc_post31_uc4_facts, scnc_post31_tbl, forbid_preeia, forbid_preeia_nums, None, None, None, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        # SCNC_RETRO_POSTEIA (2017-09-14..2017-09-25, 4 files — AFTER EIA week-ending 2017-09-08 trough published!)
        ("ART-SCNC-33-MAINT", "Post-Storm Equipment Inspection and EIA PADD 3 Trough Benchmark (2017-09-14)", "Maintenance/Reliability", "maintenance_work_summary", "docx", "Maintenance Engineer", "2017-09-14T15:00:00Z", "SCNC_RETRO_POSTEIA", ["DEC-SCNC-05"], scnc_posteia_facts, scnc_post31_tbl, [], [], None, None, None, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        ("ART-SCNC-34-GOVDOCX", "Updated Gulf Coast Severe Weather Playbook and Authority Matrix", "Governance", "policy_procedure", "docx", "Refinery Operations Manager", "2017-09-20T16:00:00Z", "SCNC_RETRO_POSTEIA", ["DEC-SCNC-05"], scnc_posteia_facts, scnc_post31_tbl, [], [], None, None, None, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        ("ART-SCNC-35-EML", "Executive Sign-Off Adopting Updated Flood Curtailment Rubric", "Decision", "email_thread", "eml", "Commercial Manager", "2017-09-25T15:00:00Z", "SCNC_RETRO_POSTEIA", ["DEC-SCNC-05"], scnc_posteia_facts, scnc_post31_tbl, [], [], None, None, None, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
        ("ART-SCNC-36-LEARN", "D+30 Hurricane Harvey Enterprise Learning Case (2017-09-25)", "Learning", "learning_case", "docx", "VCO CI Manager", "2017-09-25T17:00:00Z", "SCNC_RETRO_POSTEIA", ["DEC-SCNC-01", "DEC-SCNC-02", "DEC-SCNC-03", "DEC-SCNC-04", "DEC-SCNC-05"], scnc_posteia_facts, scnc_post31_tbl, [], [], None, None, None, None, ["OBSERVED", "DERIVED", "SYNTHETIC"]),
    ]
    for aid, title, fam, atype, fmt, role, ts, bkey, dids, sfacts, tbl, ftoks, fnums, lkind, suri, cspec, pub_bind, vprov in scnc_defs:
        docs.append(
            _make_doc(
                artifact_id=aid,
                title=title,
                artifact_family=fam,
                artifact_type=atype,
                file_format=fmt,
                locator_kind=lkind,
                source_uri=suri,
                scenario_id="SCN-C-HARVEY-2017",
                batch_key=bkey,
                author_role=role,
                authored_at_utc=ts,
                decision_ids=dids,
                entity_refs=["SITE-REF-A", "TERM-01", "TERM-02", "TERM-03", "TK-301", "TK-302"],
                structured_facts=sfacts,
                table_rows=tbl,
                forbidden_future_tokens=ftoks,
                forbidden_future_numbers=fnums,
                chart_spec=cspec,
                value_provenance_classes=vprov,
                publication_binding=pub_bind,
            )
        )

    # =========================================================================
    # PART 5: Unit 5A Turnaround Readiness Cluster (ADR-0079) -> 8 docs
    # =========================================================================
    u5a_tbl = [
        {"case": "Refinery A Baseline LP", "margin_usd_per_day": u5a["baseline_lp_margin_usd_per_day"], "ulsd_cap_bpd": 85000.0, "wabt_c": u5a["current_wabt_c_m11"]},
        {"case": "Unit 5A Outage ULSD-Cap Proxy", "margin_usd_per_day": u5a["ulsd_cap_outage_proxy_usd_per_day"], "ulsd_cap_bpd": 17200.0, "wabt_c": 385.0},
        {"case": "Daily Outage Margin Delta", "margin_usd_per_day": u5a["daily_outage_margin_delta_usd"], "ulsd_cap_bpd": 67800.0, "wabt_c": round(385.0 - u5a["current_wabt_c_m11"], 2)},
    ]
    u5a_may_facts = {k: v for k, v in u5a.items() if k != "current_wabt_c_m12"}
    u5a_may_forbid = [f"{u5a['current_wabt_c_m12']:.2f}"]
    u5a_may_forbid_nums = [float(u5a["current_wabt_c_m12"])]

    u5a_defs = [
        ("ART-U5A-01-REL", "Unit 5A Diesel Hydrotreater WABT Aging Trajectory Report", "Maintenance/Reliability", "reliability_aging_report", "docx", "Reliability Engineer", "2026-05-15T14:00:00Z", "U5A_TAR_MAY", u5a_may_facts, u5a_may_forbid, u5a_may_forbid_nums, None),
        ("ART-U5A-02-PLOTLY", "Frozen Plotly Unit 5A WABT Aging and Outage Cost Snapshot", "Maintenance/Reliability", "frozen_plotly_report_snapshot", "plotly_html", "Reliability Engineer", "2026-05-18T15:00:00Z", "U5A_TAR_MAY", u5a_may_facts, u5a_may_forbid, u5a_may_forbid_nums, {"chart_title": "Unit 5A WABT Progression Through M11 Toward 385 C EOR (C)", "x": [m["code"] for m in snapshot["months"][:11]], "y": [m["aging"]["unit_5a_wabt_c"] for m in snapshot["months"][:11]], "y_title": "WABT (deg C)", "series_name": "Unit 5A WABT"}),
        ("ART-U5A-03-XLSX", "Unit 5A Turnaround Outage Economics Proxy Workbook ($1.98M/day)", "Commercial/Trading", "turnaround_economics_workbook", "xlsx", "Supply Planner", "2026-05-20T16:00:00Z", "U5A_TAR_MAY", u5a_may_facts, u5a_may_forbid, u5a_may_forbid_nums, None),
        ("ART-U5A-04-DECK", "TAR-5A-2028 Turnaround Scope Freeze and Catalyst Reload Deck", "Planning", "turnaround_scope_deck", "pptx", "VCO CI Manager", "2026-05-25T15:00:00Z", "U5A_TAR_MAY", u5a_may_facts, u5a_may_forbid, u5a_may_forbid_nums, None),
        ("ART-U5A-05-VTT", "Unit 5A Turnaround Steering Committee Call Transcript", "Management", "meeting_transcript", "vtt", "Refinery Operations Manager", "2026-05-27T16:00:00Z", "U5A_TAR_MAY", u5a_may_facts, u5a_may_forbid, u5a_may_forbid_nums, None),
        ("ART-U5A-06-EML", "Operations and Maintenance Sign-Off on Unit 5A Scope Freeze", "Decision", "email_thread", "eml", "Refinery Operations Manager", "2026-05-29T14:30:00Z", "U5A_TAR_MAY", u5a_may_facts, u5a_may_forbid, u5a_may_forbid_nums, None),
        ("ART-U5A-07-PDF", "Unit 5A Turnaround Readiness Executive Brief (ADR-0079 Aligned)", "Management", "executive_brief", "pdf", "Refinery Operations Manager", "2026-06-05T15:00:00Z", "U5A_TAR_JUN", u5a, [], [], None),
        ("ART-U5A-08-OTJSON", "Unit 5A Feed Tag REFA.DHT.FI_5101.PV Baseline Summary", "Data/Technology", "historian_baseline_summary", "json", "Data Engineer", "2026-06-08T12:00:00Z", "U5A_TAR_JUN", u5a, [], [], None),
    ]
    for aid, title, fam, atype, fmt, role, ts, bkey, sfacts, ftoks, fnums, cspec in u5a_defs:
        docs.append(
            _make_doc(
                artifact_id=aid,
                title=title,
                artifact_family=fam,
                artifact_type=atype,
                file_format=fmt,
                scenario_id="TAR-5A-2028-PREP",
                batch_key=bkey,
                author_role=role,
                authored_at_utc=ts,
                decision_ids=["DEC-PPC-M11"],
                entity_refs=["SITE-REF-A", "5A", "REFA.DHT.FI_5101.PV", "TK-301", "TK-302"],
                structured_facts=sfacts,
                table_rows=u5a_tbl,
                forbidden_future_tokens=ftoks,
                forbidden_future_numbers=fnums,
                chart_spec=cspec,
            )
        )

    if len(docs) != 384:
        raise RuntimeError(f"Expected 384 documents, got {len(docs)}")
    if len(decisions_observable) != 26:
        raise RuntimeError(f"Expected 26 observable decisions, got {len(decisions_observable)}")
    if {d["artifact_family"] for d in docs} != set(PPC018_ARTIFACT_FAMILIES):
        raise RuntimeError("Missing one or more PPC-018 artifact families")
    if {d["locator_kind"] for d in docs} != set(ECE_LOCATOR_KINDS):
        raise RuntimeError("Missing one or more ECE locator_kind values")

    batch_keys = sorted({d["batch_key"] for d in docs})
    catalog = {
        "schema_version": "1.0.0",
        "corpus_version": CORPUS_VERSION,
        "seed": CORPUS_SEED,
        "alignment_digest_sha256": snapshot["alignment_digest_sha256"],
        "document_count": len(docs),
        "decision_count": len(decisions_observable),
        "batch_count": len(batch_keys),
        "batch_keys": batch_keys,
        "documents": docs,
        "decisions_observable": decisions_observable,
    }
    return {
        "observable_catalog": catalog,
        "catalog_digest_sha256": canonical_json_sha256(catalog),
    }


if __name__ == "__main__":
    import json as _json
    from collections import Counter
    from generators.ppc018_world_alignment import build_world_alignment_snapshot

    snap = build_world_alignment_snapshot()
    built = build_corpus_catalog(snap)
    docs = built["observable_catalog"]["documents"]
    print(
        _json.dumps(
            {
                "document_count": len(docs),
                "decision_count": built["observable_catalog"]["decision_count"],
                "batch_count": built["observable_catalog"]["batch_count"],
                "by_format": dict(sorted(Counter(d["file_format"] for d in docs).items())),
                "by_family": dict(sorted(Counter(d["artifact_family"] for d in docs).items())),
                "by_locator_kind": dict(sorted(Counter(d["locator_kind"] for d in docs).items())),
                "catalog_digest_sha256": built["catalog_digest_sha256"],
            },
            indent=2,
        )
    )
