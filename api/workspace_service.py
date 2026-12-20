#!/usr/bin/env python3
"""Authoritative PPC Workspace Service for the FastAPI Full-Stack Backend (WP-3B, WP-5B, ADR-0052, ADR-0056, ADR-0062, ADR-0063).

Wires the real observable PPC domain modules strictly on the observable side of the
authority boundary (per ADR-0053, ADR-0057, ADR-0060):
- Signed session RBAC: api/auth_and_context.py (AuthRBACStore; strictly ignores X-Role)
- Service-side ACID Policy Gate: policy/engine.py (PolicyGateService; ADR-0056 / PO-10)
- Server-filtered Relate WASM packages: apps/relate-wasm/graph_package.py (ADR-0052)
- Constrained Planning LP (`intelligence/optimization/resource_constraints.py`) & EQ-09 three-way attribution (`intelligence/optimization/planning_lp.py`, `intelligence/optimization/backcasting.py`)
- Reader-as-of selection: lakehouse/delta/reader_as_of.py (INFO-001 section 3)
- Advisory agent & optional triage: automation/offline_agent.py & automation/openrouter_agent.py
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import sqlite3
import sys
import threading
from dataclasses import replace
from functools import cached_property
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from api.auth_and_context import AuthRBACStore, PostgresAuthRBACStore, SEED_USERS
from automation.offline_agent import RecordedResponseAgentAdapter, redact_otel_attributes
from automation.openrouter_agent import (
    ALLOWED_TRIAGE_TASKS,
    OpenRouterAgentAdapter,
    PolicyBoundaryError,
    validate_decider_questions,
)
from intelligence.optimization.backcasting import replay_scenario_a_quotes, run_uc3_three_way_backcast
from intelligence.optimization.planning_lp import PlanningLPInputs
from intelligence.optimization.resource_constraints import (
    load_refinery_a_utility_basis,
    solve_constrained_planning_lp,
)
from intelligence.optimization.scenario_c_model import (
    SCENARIO_C_MODES,
    SCENARIO_C_REALIZATION_PARAMS,
    compute_scenario_c_commercial_impact,
    evaluate_uc4_mode_swing,
)
from lakehouse.delta.reader_as_of import parse_utc_timestamp as _parse_utc, select_reader_as_of
from lakehouse.delta.scenario_a_decision import (
    BRANCH, CAP, COMPARISON, DECISION, DEFAULT_EVIDENCE, PUBLISHED, VIEW_RELEASE,
    decision_release, decision_view, scenario_a_fixture,
)
from policy.engine import PolicyGateService, recorded_at_utc

REPO_ROOT = Path(__file__).resolve().parents[1]
THRESHOLDS_PATH = REPO_ROOT / "schemas" / "policy_thresholds.yaml"
AGENT_FIXTURE_PATH = REPO_ROOT / "fixtures" / "golden" / "agent_recorded_responses" / "scn_a_t125_recorded.json"
GRAPH_PKG_PATH = REPO_ROOT / "apps" / "relate-wasm" / "graph_package.py"

ALLOWED_BRANCHES = frozenset({"scn-a-baseline", "scn-a-child-24k", "scn-a-h2cont"})

# Exact PPC-UX-001 section 1 investigation lifecycle state machine
INVESTIGATION_TRANSITIONS: dict[str, frozenset[str]] = {
    "OPEN": frozenset({"SAVED", "DISCARDED"}),
    "SAVED": frozenset({"SUBMITTED_FOR_REVIEW", "CLOSED", "DISCARDED"}),
    "SUBMITTED_FOR_REVIEW": frozenset({"CLOSED"}),
    "CLOSED": frozenset(),
    "DISCARDED": frozenset(),
}

# Published observable Scenario A operating basis (ADR-0054 / ADR-0056 / WORLD-002 section 6)
# Kept independent of fixtures/golden/scn_a_t125_oracle.json so tests against the oracle are non-circular.
COMPARISON_ROLES = frozenset({
    "Planner", "Shift Supervisor", "Refinery Operations Manager", "Commercial Manager",
    "VP Supply and Operations", "IDENTITY_STEWARD", "Agent",
})
DEFAULT_MAX_LOGICAL_CUTOFF_UTC = "2026-06-15T12:00:00Z"
SCN_A_T125_COMP_FRAC = 0.75
SCN_A_T125_MAX_FEED_TPD = 4336.08
SCN_A_H2CONT_HEADROOM_TPD = 75.0
SCN_A_H2CONT_MAX_FEED_TPD = 3750.0
SCN_A_H2CONT_MAX_FEED_BPD = 25945.1

# Process-wide lock around Pyomo/HiGHS solves to prevent pyomo.common.tee multi-thread deadlocks
# even if multiple WorkspaceService instances are constructed concurrently in the same process.
_GLOBAL_LP_LOCK = threading.Lock()


def _load_graph_pkg_module() -> Any:
    mod_name = "ppc_workspace_relate_wasm_pkg"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, GRAPH_PKG_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load graph package module from {GRAPH_PKG_PATH}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


_COMPARISON_DT = _parse_utc(COMPARISON)


def _allow_comparison(cutoff: datetime, role: str, channel: str, purpose: str, branch_id: str) -> bool:
    # The early reader treats every other name as an unresolved request.
    # Looking it up first would reveal whether the later branch exists.
    if (cutoff < _COMPARISON_DT or role not in COMPARISON_ROLES
            or channel != "workspace" or purpose != "operations"):
        return False
    if branch_id not in ALLOWED_BRANCHES:
        raise ValueError("Branch unavailable")
    return True


def _format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _recorded_by(timestamp: str, cutoff: datetime) -> bool:
    """Check the time of a stored write. Reader cutoffs and releases keep their original meaning."""
    recorded = _parse_utc(timestamp)
    if "." in timestamp or "," in timestamp:
        return recorded <= cutoff
    # Earlier versions discarded fractions. The event could have occurred
    # anywhere in that second. Do not infer an exact time or rewrite the row.
    return cutoff - recorded >= timedelta(seconds=1)


def build_cypher_seed_statements(filtered_pkg: Mapping[str, Any]) -> list[str]:
    """Delegate deterministic openCypher CREATE seed generation to apps/relate-wasm/graph_package.py."""
    return list(_load_graph_pkg_module().build_cypher_seed_statements(filtered_pkg))


def _compute_scenario_a_snapshot() -> dict[str, Any]:
    """Build observable Scenario A historian series + Pyomo Planning LP + EQ-09 backcasting attribution."""
    t0 = datetime(2026, 6, 15, 8, 0, tzinfo=timezone.utc)
    max_t125_bpd = CAP
    max_t125_tpd = SCN_A_T125_MAX_FEED_TPD
    h2cont_headroom = SCN_A_H2CONT_HEADROOM_TPD
    max_h2cont_tpd = SCN_A_H2CONT_MAX_FEED_TPD
    max_h2cont_bpd = SCN_A_H2CONT_MAX_FEED_BPD
    comp_frac = SCN_A_T125_COMP_FRAC

    baseline_series: list[dict[str, Any]] = []
    child_series: list[dict[str, Any]] = []
    h2cont_series: list[dict[str, Any]] = []
    cum_base = 0.0
    cum_child = 0.0
    cum_h2 = 0.0
    tank_base = 48000.0
    tank_child = 48000.0
    tank_h2 = 48000.0

    for minute in range(0, 71):
        ts = (t0 + timedelta(minutes=minute)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rate_base = 36000.0 if minute < 10 else max_t125_bpd
        rate_child = rate_base if minute < 40 else 24000.0
        rate_h2 = 36000.0 if minute < 10 else max_h2cont_bpd
        circ = 1.0 if minute < 10 else comp_frac

        if minute > 0:
            prev_base = 36000.0 if (minute - 1) < 10 else max_t125_bpd
            prev_child = prev_base if (minute - 1) < 40 else 24000.0
            prev_h2 = 36000.0 if (minute - 1) < 10 else max_h2cont_bpd
            cum_base += prev_base / 1440.0
            cum_child += prev_child / 1440.0
            cum_h2 += prev_h2 / 1440.0
            tank_base += (prev_base * 0.442 - 13500.0) / 1440.0
            tank_child += (prev_child * 0.442 - 13500.0) / 1440.0
            tank_h2 += (prev_h2 * 0.442 - 13500.0) / 1440.0

        baseline_series.append(
            {
                "timestamp_utc": ts,
                "hcu_feed_bbl_per_day": round(rate_base, 2),
                "hcu_cumulative_processed_bbl": round(cum_base, 4),
                "ulsd_tank_bbl": round(tank_base, 4),
                "compressor_circ_fraction": round(circ, 4),
                "provenance_class": "SYNTHETIC",
            }
        )
        child_series.append(
            {
                "timestamp_utc": ts,
                "hcu_feed_bbl_per_day": round(rate_child, 2),
                "hcu_cumulative_processed_bbl": round(cum_child, 4),
                "ulsd_tank_bbl": round(tank_child, 4),
                "compressor_circ_fraction": round(circ, 4),
                "provenance_class": "SCENARIO_ASSUMPTION" if minute >= 40 else "SYNTHETIC",
            }
        )
        h2cont_series.append(
            {
                "timestamp_utc": ts,
                "hcu_feed_bbl_per_day": round(rate_h2, 2),
                "hcu_cumulative_processed_bbl": round(cum_h2, 4),
                "ulsd_tank_bbl": round(tank_h2, 4),
                "compressor_circ_fraction": round(circ, 4),
                "provenance_class": "SCENARIO_ASSUMPTION" if minute >= 10 else "SYNTHETIC",
            }
        )

    utility_basis = load_refinery_a_utility_basis()
    lp_t125_in = PlanningLPInputs(case_id="SCN-A-T125", branch_id="scn-a-baseline", hcu_max_bpd=max_t125_bpd)
    lp_t125 = solve_constrained_planning_lp(lp_t125_in, **utility_basis)
    lp_child_24k = solve_constrained_planning_lp(
        PlanningLPInputs(
            case_id="SCN-A-CHILD-24K",
            branch_id="scn-a-child-24k",
            hcu_max_bpd=max_t125_bpd,
            fixed_hcu_bpd=24000.0,
        ),
        **utility_basis,
    )
    lp_30001 = solve_constrained_planning_lp(
        PlanningLPInputs(
            case_id="SCN-A-30001",
            branch_id="scn-a-baseline",
            hcu_max_bpd=max_t125_bpd,
            fixed_hcu_bpd=30001.0,
        ),
        **utility_basis,
    )
    lp_h2cont = solve_constrained_planning_lp(
        PlanningLPInputs(
            case_id="SCN-A-H2CONT",
            branch_id="scn-a-h2cont",
            hcu_max_bpd=max_t125_bpd,
            h2_hcu_headroom_t_per_day=h2cont_headroom,
        ),
        smr_h2_t_per_day=57.0,
        **utility_basis,
    )
    # The fixture supplies a difference from plan for the baseline only.
    backcast = run_uc3_three_way_backcast(
        orig_inputs=lp_t125_in,
        recalibrated_hcu_ulsd_yield=0.442,
        recalibrated_butane_max_vol_frac=0.034,
        decision_alt_inputs=replace(
            lp_t125_in, case_id="SCN-A-UC3-ALT", branch_id="scn-a-alt",
            delta_hcu_ulsd_yield_vol=0.012, butane_max_vol_frac=0.034, price_ulsd=106.0,
        ),
        assumed_delta_usd_per_day=-125000.0,
        compressor_circ_fraction=comp_frac,
        use_constrained_lp=True,
        utility_basis=utility_basis,
    )
    # Keep the historical quote separate from the recalibrated nominal supply.
    issued_ref, issued_alt = replay_scenario_a_quotes()
    backcast["issued_price_comparison"] = {
        "provenance_class": "DERIVED",
        "reference_input_digest": issued_ref["input_digest"],
        "quote_input_digest": issued_alt["input_digest"],
        "ulsd_bpd": issued_alt["setpoints"]["ulsd_bpd"],
        "quote_effect_usd_per_day": round(issued_alt["margin_usd_per_day"] - issued_ref["margin_usd_per_day"], 2),
    }
    # Keep the live scn-a-baseline branch on solve_constrained_planning_lp (not backcast["cases"]["orig_plan"]).
    backcast["delta_pi_total_usd_per_day"] = backcast["total_delta_usd_per_day"]

    capacity_loss_bpd = round(36000.0 - max_t125_bpd, 4)
    h2cont_capacity_loss_bpd = round(36000.0 - max_h2cont_bpd, 4)
    margin_capture_pct = round(100.0 * backcast["assumed_outcome_usd_per_day"] / backcast["pi_orig_plan_usd_per_day"], 2)

    return {
        "published_utc": PUBLISHED,
        "trajectories": {
            "scn-a-baseline": baseline_series,
            "scn-a-child-24k": child_series,
            "scn-a-h2cont": h2cont_series,
        },
        "branch_deltas": {
            "baseline_processed_bbl": round(cum_base, 4),
            "child_24k_processed_bbl": round(cum_child, 4),
            "delta_bbl": round(cum_base - cum_child, 4),
        },
        "physics_bounds": {
            "scn_a_t125": {
                "max_feed_bbl_per_day": round(max_t125_bpd, 2),
                "max_feed_t_per_day": round(max_t125_tpd, 2),
                "binding_constraint": "compressor_circulation_cap",
                "h2_headroom_t_per_day": 125.0,
            },
            "scn_a_h2cont": {
                "max_feed_bbl_per_day": round(max_h2cont_bpd, 2),
                "max_feed_t_per_day": round(max_h2cont_tpd, 2),
                "binding_constraint": "shared_h2_cap",
                "h2_headroom_t_per_day": round(h2cont_headroom, 2),
            },
        },
        "lp_runs": {
            "scn-a-baseline": lp_t125,
            "scn-a-child-24k": lp_child_24k,
            "scn-a-h2cont": lp_h2cont,
            "infeasible_30001_probe": lp_30001,
        },
        "backcast": backcast,
        "kpi_decomposition": [
            {
                # An assumed ratio has no release and must not inherit the lakehouse KPI identity.
                "kpi_name": "Assumed margin relative to plan",
                "outcome_basis": backcast["realized_margin_basis"],
                "measure_class": "OPERATIONAL_METRIC",
                "badge": "SCENARIO_ASSUMPTION",
                "value": margin_capture_pct,
                "unit": "%",
                "model_run_id": None,
                "release_id": None,
                "provenance_class": "SCENARIO_ASSUMPTION",
                "components": [
                    {
                        "name": "Unplanned Capacity Loss (SCN-A-T125)",
                        "measure_class": "OPERATIONAL_METRIC",
                        "value": capacity_loss_bpd,
                        "unit": "bbl/day",
                        "provenance_class": "DERIVED",
                    },
                    {
                        "name": "Unplanned Capacity Loss (SCN-A-H2CONT)",
                        "measure_class": "OPERATIONAL_METRIC",
                        "value": h2cont_capacity_loss_bpd,
                        "unit": "bbl/day",
                        "provenance_class": "DERIVED",
                    },
                    {
                        "name": "ULSD Crack / Product Reference Price",
                        "measure_class": "MARKET_INDICATOR",
                        "value": lp_t125_in.price_ulsd,
                        "unit": "USD/bbl",
                        "provenance_class": "SCENARIO_ASSUMPTION",
                    },
                    {
                        "name": "Recalibration difference in the reduced LP",
                        "measure_class": "OPERATIONAL_METRIC",
                        "value": round(float(backcast["lp_calibration_effect_usd_per_day"]), 2),
                        "unit": "USD/day",
                        "provenance_class": "ESTIMATED",
                    },
                ],
            }
        ],
        "capacity_loss_bpd": capacity_loss_bpd,
        "h2cont_capacity_loss_bpd": h2cont_capacity_loss_bpd,
    }


def _build_scenario_graph_fixtures(snapshot: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Authoritative pre-filter graph entities for WP-5B (filtered strictly server-side per request)."""
    pub_ts = str(snapshot["published_utc"])
    all_ops_roles = (
        "Planner",
        "Shift Supervisor",
        "Refinery Operations Manager",
        "Commercial Manager",
        "VP Supply and Operations",
        "IDENTITY_STEWARD",
        "Agent",
    )
    exec_only = ("VP Supply and Operations",)
    lp_t125_id = f"LP-{snapshot['lp_runs']['scn-a-baseline']['input_digest'][:12]}"
    lp_child_id = f"LP-{snapshot['lp_runs']['scn-a-child-24k']['input_digest'][:12]}"
    lp_h2_id = f"LP-{snapshot['lp_runs']['scn-a-h2cont']['input_digest'][:12]}"

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    cards: list[dict[str, Any]] = []

    branch_meta = {
        "scn-a-baseline": (30000.0, "compressor_circulation_cap", lp_t125_id, snapshot["capacity_loss_bpd"]),
        "scn-a-child-24k": (24000.0, "operator_feed_setpoint", lp_child_id, 12000.0),
        "scn-a-h2cont": (
            snapshot["physics_bounds"]["scn_a_h2cont"]["max_feed_bbl_per_day"],
            "shared_h2_cap",
            lp_h2_id,
            snapshot["h2cont_capacity_loss_bpd"],
        ),
    }

    for branch_id, (feed_bpd, constraint_name, model_run_id, cap_loss_bpd) in branch_meta.items():
        nodes.extend(
            [
                {
                    "id": "SMR-1",
                    "label": "ProcessUnit",
                    "name": "Steam Methane Reformer 1",
                    "branch_id": branch_id,
                    "published_at_utc": pub_ts,
                    "allowed_roles": all_ops_roles,
                    "properties": {
                        "smr_h2_t_per_day": 57.0 if branch_id == "scn-a-h2cont" else 107.0,
                        "unit_code": "SMR-1",
                    },
                },
                {
                    "id": "H2-HDR",
                    "label": "UtilityHeader",
                    "name": "Refinery A H2 Header",
                    "branch_id": branch_id,
                    "published_at_utc": pub_ts,
                    "allowed_roles": all_ops_roles,
                    "properties": {
                        "hcu_headroom_t_per_day": 75.0 if branch_id == "scn-a-h2cont" else 125.0,
                    },
                },
                {
                    "id": "4B",
                    "label": "ProcessUnit",
                    "name": "Hydrocracker Unit 4B",
                    "branch_id": branch_id,
                    "published_at_utc": pub_ts,
                    "allowed_roles": all_ops_roles,
                    "properties": {
                        "compressor": "K-201",
                        "derate_pct": 75.0,
                        "active_feed_bpd": float(feed_bpd),
                        "binding_constraint": constraint_name,
                        "executive_margin_note": "EXEC_ONLY_MARGIN_BUFFER_999",
                        "_internal_debug": "SHOULD_NEVER_SERIALIZE",
                    },
                    "property_allowed_roles": {"executive_margin_note": exec_only},
                },
                {
                    "id": "TK-301",
                    "label": "Tank",
                    "name": "ULSD Product Tank TK-301",
                    "branch_id": branch_id,
                    "published_at_utc": pub_ts,
                    "allowed_roles": all_ops_roles,
                    "properties": {"product": "ULSD", "capacity_bbl": 120000.0},
                },
                {
                    "id": "TERM-01",
                    "label": "Terminal",
                    "name": "Houston Rack Terminal TERM-01",
                    "branch_id": branch_id,
                    "published_at_utc": pub_ts,
                    "allowed_roles": all_ops_roles,
                    "properties": {"region": "PADD 3"},
                },
                {
                    "id": "CONTRACT-K",
                    "label": "Contract",
                    "name": "Contract K - Gulf Coast ULSD Supply",
                    "branch_id": branch_id,
                    "published_at_utc": pub_ts,
                    "allowed_roles": all_ops_roles,
                    "properties": {"product": "ULSD", "nomination_bbl": 18000.0},
                },
                {
                    "id": "CONTRACT-EXEC-CONFIDENTIAL",
                    "label": "Contract",
                    "name": "SECRET_VP_COUNTERPARTY_DELTA_999",
                    "branch_id": branch_id,
                    "published_at_utc": pub_ts,
                    "allowed_roles": exec_only,
                    "properties": {"margin_secret": "TOP_SECRET_VP_NETBACK_888"},
                },
                {
                    "id": "ASSAY-S2-P2",
                    "label": "Assay",
                    "name": "FUTURE_LAB_CORRECTION_1300Z",
                    "branch_id": branch_id,
                    "published_at_utc": "2026-06-15T13:00:00Z",
                    "allowed_roles": all_ops_roles,
                    "properties": {"status": "RELEASE"},
                },
            ]
        )
        edges.extend(
            [
                {
                    "source": "SMR-1",
                    "target": "H2-HDR",
                    "type": "SUPPLIES_H2",
                    "branch_id": branch_id,
                    "published_at_utc": pub_ts,
                    "allowed_roles": all_ops_roles,
                },
                {
                    "source": "H2-HDR",
                    "target": "4B",
                    "type": "FEEDS_H2",
                    "branch_id": branch_id,
                    "published_at_utc": pub_ts,
                    "allowed_roles": all_ops_roles,
                },
                {
                    "source": "4B",
                    "target": "TK-301",
                    "type": "FEEDS",
                    "branch_id": branch_id,
                    "published_at_utc": pub_ts,
                    "allowed_roles": all_ops_roles,
                },
                {
                    "source": "TK-301",
                    "target": "TERM-01",
                    "type": "SUPPLIES",
                    "branch_id": branch_id,
                    "published_at_utc": pub_ts,
                    "allowed_roles": all_ops_roles,
                },
                {
                    "source": "TERM-01",
                    "target": "CONTRACT-K",
                    "type": "FULFILLS",
                    "branch_id": branch_id,
                    "published_at_utc": pub_ts,
                    "allowed_roles": all_ops_roles,
                },
                {
                    "source": "TERM-01",
                    "target": "CONTRACT-EXEC-CONFIDENTIAL",
                    "type": "FULFILLS",
                    "branch_id": branch_id,
                    "published_at_utc": pub_ts,
                    "allowed_roles": exec_only,
                },
            ]
        )
        cards.append(
            {
                "card_id": f"CARD-{branch_id.upper()}-CAP-LOSS",
                "model_run_id": model_run_id,
                "kpi_name": "Unplanned Capacity Loss",
                "value": float(cap_loss_bpd),
                "unit": "bbl/day",
                "branch_id": branch_id,
                "published_at_utc": pub_ts,
                "allowed_roles": all_ops_roles,
                "provenance_class": "DERIVED",
            }
        )
        cards.append(
            {
                "card_id": f"CARD-{branch_id.upper()}-MARGIN",
                "model_run_id": model_run_id,
                "kpi_name": "LP Objective Margin",
                "value": round(float(snapshot["lp_runs"][branch_id]["margin_usd_per_day"]), 2),
                "unit": "USD/day",
                "branch_id": branch_id,
                "published_at_utc": pub_ts,
                "allowed_roles": all_ops_roles,
                "provenance_class": "ESTIMATED",
            }
        )

    return {"nodes": nodes, "edges": edges, "cards": cards}


class WorkspaceService:
    """Thread-safe service coordinating PPC Auth, Policy Gate, LP, Reader-as-of, and Relate WASM."""

    def __init__(
        self,
        state_dir: str | Path,
        *,
        signing_secret: str,
        fixture_password: str = "ppc-fixture-dev-only",
        update_existing_passwords: bool = False,
        enable_live_llm: bool = False,
        seed_demo_proposal: bool = False,
        clock: Callable[[], datetime] | None = None,
        max_logical_cutoff_utc: str = DEFAULT_MAX_LOGICAL_CUTOFF_UTC,
        postgres_dsn: str | None = None,
        seed_postgres_accounts: bool = False,
        postgres_conn: Any | None = None,
    ):
        self._lock = threading.RLock()
        self._clock: Callable[[], datetime] = clock or (lambda: datetime.now(timezone.utc))
        self.max_logical_cutoff_dt = _parse_utc(max_logical_cutoff_utc)
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.enable_live_llm = enable_live_llm
        use_postgres = bool(postgres_dsn) or postgres_conn is not None
        self.auth_backend = "postgres" if use_postgres else "sqlite"

        if use_postgres:
            # Shared PostgreSQL credentials are owned by api/seed_users.py; startup never overwrites them unless opted in
            self.auth: AuthRBACStore | PostgresAuthRBACStore = PostgresAuthRBACStore(
                postgres_dsn,
                signing_secret=signing_secret,
                conn=postgres_conn,
                init_schema=seed_postgres_accounts,
            )
            if seed_postgres_accounts:
                self.auth.seed_fixture_accounts(
                    fixture_password,
                    update_existing_passwords=update_existing_passwords,
                    require_argon2=True,
                )
        else:
            self.auth = AuthRBACStore(
                self.state_dir / "auth.db",
                signing_secret=signing_secret,
                check_same_thread=False,
            )
            self.auth.seed_fixture_accounts(
                fixture_password, update_existing_passwords=update_existing_passwords
            )

        self.gate = PolicyGateService(
            THRESHOLDS_PATH,
            self.state_dir / "policy.db",
            check_same_thread=False,
        )

        self.inv_conn = sqlite3.connect(
            str(self.state_dir / "investigations.db"),
            check_same_thread=False,
        )
        self.inv_conn.row_factory = sqlite3.Row
        self._init_investigations_schema()

        self.graph_pkg_mod = _load_graph_pkg_module()
        self.live_agent = OpenRouterAgentAdapter() if enable_live_llm else None
        self.decision_evidence = scenario_a_fixture()
        self._seed_demo_proposal = seed_demo_proposal

    @cached_property
    def offline_agent(self) -> RecordedResponseAgentAdapter:
        return RecordedResponseAgentAdapter(AGENT_FIXTURE_PATH)

    @cached_property
    def snapshot(self) -> dict[str, Any]:
        # Concurrent first reads can both enter cached_property on Python 3.12+.
        with _GLOBAL_LP_LOCK:
            if "snapshot" not in vars(self):
                self.snapshot = _compute_scenario_a_snapshot()
            return self.snapshot

    @cached_property
    def graph_fixtures(self) -> dict[str, list[dict[str, Any]]]:
        return _build_scenario_graph_fixtures(self.snapshot)

    def _init_investigations_schema(self) -> None:
        # Composite PK (reader_role, investigation_id) prevents cross-role ID existence disclosure via 409.
        # If an older state DB had a single-column PK on investigation_id, migrate it cleanly.
        self.inv_conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS saved_investigations (
                reader_role TEXT NOT NULL,
                investigation_id TEXT NOT NULL,
                request_id TEXT NOT NULL,
                lifecycle_status TEXT NOT NULL,
                branch_id TEXT NOT NULL,
                reader_user_id TEXT NOT NULL,
                channel TEXT NOT NULL,
                purpose TEXT NOT NULL,
                subject_scope TEXT NOT NULL,
                cutoff_utc TEXT NOT NULL,
                pinned_release_ids_json TEXT NOT NULL,
                snapshot_json TEXT NOT NULL,
                snapshot_sha256 TEXT NOT NULL,
                created_at_utc TEXT NOT NULL,
                updated_at_utc TEXT NOT NULL,
                PRIMARY KEY (reader_role, investigation_id)
            );
            """
        )
        cols = self.inv_conn.execute("PRAGMA table_info(saved_investigations)").fetchall()
        pk_cols = {str(c["name"]) for c in cols if int(c["pk"]) > 0}
        if pk_cols != {"reader_role", "investigation_id"}:
            self.inv_conn.executescript(
                """
                ALTER TABLE saved_investigations RENAME TO saved_investigations_legacy;
                CREATE TABLE saved_investigations (
                    reader_role TEXT NOT NULL,
                    investigation_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    lifecycle_status TEXT NOT NULL,
                    branch_id TEXT NOT NULL,
                    reader_user_id TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    purpose TEXT NOT NULL,
                    subject_scope TEXT NOT NULL,
                    cutoff_utc TEXT NOT NULL,
                    pinned_release_ids_json TEXT NOT NULL,
                    snapshot_json TEXT NOT NULL,
                    snapshot_sha256 TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL,
                    PRIMARY KEY (reader_role, investigation_id)
                );
                INSERT INTO saved_investigations (
                    reader_role, investigation_id, request_id, lifecycle_status, branch_id,
                    reader_user_id, channel, purpose, subject_scope, cutoff_utc,
                    pinned_release_ids_json, snapshot_json, snapshot_sha256,
                    created_at_utc, updated_at_utc
                )
                SELECT
                    reader_role, investigation_id, request_id, lifecycle_status, branch_id,
                    reader_user_id, channel, purpose, subject_scope, cutoff_utc,
                    pinned_release_ids_json, snapshot_json, snapshot_sha256,
                    created_at_utc, updated_at_utc
                FROM saved_investigations_legacy;
                DROP TABLE saved_investigations_legacy;
                """
            )
        # Keep only previous status versions. The saved snapshot never changes.
        self.inv_conn.execute("""
            CREATE TABLE IF NOT EXISTS investigation_status_history (
                sequence INTEGER PRIMARY KEY,
                reader_role TEXT NOT NULL, investigation_id TEXT NOT NULL,
                created_at_utc TEXT NOT NULL, snapshot_sha256 TEXT NOT NULL,
                lifecycle_status TEXT NOT NULL, updated_at_utc TEXT NOT NULL
            )
        """)
        self.inv_conn.execute("""
            CREATE INDEX IF NOT EXISTS investigation_status_by_id
            ON investigation_status_history (reader_role, investigation_id, sequence)
        """)
        self.inv_conn.commit()

    def _ensure_demo_proposal(self) -> None:
        """Called under the policy lock, even when the first operation is a write."""
        if not self._seed_demo_proposal or not self.comparison_available():
            return
        if not self.gate.list_proposals():
            self._seed_initial_proposal()
        self._seed_demo_proposal = False

    @staticmethod
    def _example_proposal(rec_act: Mapping[str, Any]) -> dict[str, Any]:
        payload = {
            "unit": str(rec_act["target_unit"]),
            "baseline_feed_bbl_per_day": 30000.0,
            "feed_bbl_per_day": float(rec_act["requested_feed_bbl_per_day"]),
            "rate_change_bbl_per_day": float(rec_act["rate_change_bbl_per_day"]),
            "rate_change_pct": float(rec_act["rate_change_pct"]),
        }
        return {
            "action_type": str(rec_act["action_type"]),
            "payload": payload,
            "metrics": {
                "margin_effect_usd": float(rec_act["margin_effect_usd"]),
                "rate_change_bbl_per_day": float(rec_act["rate_change_bbl_per_day"]),
                "rate_change_pct": float(rec_act["rate_change_pct"]),
            },
        }

    def _seed_initial_proposal(self) -> None:
        rec_act = self.offline_agent.run_investigation(
            "SCN-A-T125", self.snapshot["published_utc"], "Planner"
        )["recommended_action"]
        self.gate.submit_proposal(
            proposal_id="PROP-SCN-A-01",
            branch_id=BRANCH,
            proposer_id="usr-agent-1",
            proposer_is_agent=True,
            **self._example_proposal(rec_act),
            seed_if_empty=True,
            now_utc=self._clock,
            expected_source_revision="rev-1",
        )

    def _clamp_cutoff(self, cutoff_utc: str) -> tuple[datetime, str]:
        req_dt = _parse_utc(cutoff_utc)
        eff_dt = min(req_dt, self.max_logical_cutoff_dt)
        return eff_dt, _format_utc(eff_dt)

    def resolve_reader_role(self, ctx: Mapping[str, Any], requested_role: str | None = None) -> str:
        roles = [str(r) for r in ctx.get("roles", [])]
        if not roles:
            raise PermissionError("Authenticated user has no assigned roles")
        if requested_role is not None:
            if requested_role not in roles:
                raise PermissionError(f"Requested role {requested_role!r} is not assigned to this session")
            return requested_role
        return roles[0]

    def issue_token(self, username: str, password: str) -> str | None:
        return self.auth.issue_token(username, password)

    def authenticate(self, token: str, headers: Mapping[str, str] | None = None) -> dict[str, Any] | None:
        return self.auth.authenticate_request(token, headers=headers)

    def list_fixture_roster(self) -> list[dict[str, Any]]:
        """Non-secret list of seeded local fixture accounts (usernames and roles only, never passwords)."""
        return [
            {"user_id": uid, "username": uname, "role": role, "is_agent": is_agent}
            for uid, uname, role, is_agent in SEED_USERS
        ]

    def comparison_available(self, cutoff_utc: str | None = None) -> bool:
        effective = self.max_logical_cutoff_dt if cutoff_utc is None else self._clamp_cutoff(cutoff_utc)[0]
        return effective >= _COMPARISON_DT

    def _reader_as_of_derate(
        self, *, branch_id: str, reader_role: str, cutoff_utc: str,
        channel: str = "workspace", purpose: str = "operations",
    ) -> dict[str, Any]:
        return decision_view(
            self.decision_evidence, branch_id=branch_id, reader_role=reader_role,
            cutoff_utc=cutoff_utc, channel=channel, purpose=purpose,
        )

    def _comparison_restriction(self, branch_id: str, role: str, cutoff: str) -> dict[str, Any]:
        """Keep the legacy teaching fixture scoped to the comparison, never the decision."""
        variant = "scn_a_h2cont" if branch_id == "scn-a-h2cont" else "scn_a_t125"
        limit = self.snapshot["physics_bounds"][variant]
        source = DEFAULT_EVIDENCE.publications[0]
        demo = replace(
            source, branch_id=branch_id, allowed_roles=tuple(sorted(COMPARISON_ROLES)),
            payload={"unit": "4B", "max_feed_bbl_per_day": limit["max_feed_bbl_per_day"],
                     "binding_constraint": limit["binding_constraint"]},
        )
        result = select_reader_as_of(
            subject_key=demo.subject_key, branch_id=branch_id, reader_role=role,
            reader_cutoff_utc=cutoff, event_time_utc=cutoff, publications=(demo,),
            release_events=DEFAULT_EVIDENCE.release_events,
            receipts=(replace(DEFAULT_EVIDENCE.receipts[0], recipient_role=role),),
            grants=(replace(DEFAULT_EVIDENCE.grants[0], role=role),),
            channel="workspace", purpose="operations",
        )
        return {**result, "view": "FIXED_COMPARISON"}

    def get_workspace_overview(
        self,
        *,
        ctx: Mapping[str, Any],
        branch_id: str,
        cutoff_utc: str,
        requested_role: str | None = None,
        channel: str = "workspace",
        purpose: str = "operations",
    ) -> dict[str, Any]:
        cutoff, cutoff_norm = self._clamp_cutoff(cutoff_utc)
        reader_role = self.resolve_reader_role(ctx, requested_role)
        if not _allow_comparison(cutoff, reader_role, channel, purpose, branch_id):
            reader_view = self._reader_as_of_derate(
                branch_id=branch_id, reader_role=reader_role, cutoff_utc=cutoff_norm,
                channel=channel, purpose=purpose,
            )
            # No trajectory has a decision release, including the model's opening point.
            return {
                "view": "DECISION", "branch_id": branch_id, "available_branches": [BRANCH],
                "reader_role": reader_role, "cutoff_utc": cutoff_norm, "reader_as_of": reader_view,
                "decision_release": decision_release() if reader_view["status"] == "RESOLVED" else None,
                "trajectories": {"baseline": [], "selected": []},
                "branch_deltas": None, "physics_bounds": None, "selected_lp_run": None,
                "backcast": None, "kpi_decomposition": [],
                "agent_investigation": None,
            }

        # PPC-UX-001's fixed comparison is a teaching example with retrospective results.
        series = self.snapshot["trajectories"]
        agent_out = self.offline_agent.run_investigation("SCN-A-T125", cutoff_norm, reader_role)
        lp_branch = self.snapshot["lp_runs"][branch_id]
        reference_probe = {
            "requested_feed_bpd": 30001.0,
            "feasibility_status": self.snapshot["lp_runs"]["infeasible_30001_probe"]["feasibility_status"],
            "frozen_cap_bpd": self.snapshot["physics_bounds"]["scn_a_t125"]["max_feed_bbl_per_day"],
            "binding_constraint": "compressor_circulation_cap",
            "provenance_class": "ESTIMATED",
        }
        labels = {"baseline": "scn-a-baseline (30k cap)", "child_24k": "scn-a-child-24k (08:40 fork)"}
        if branch_id == "scn-a-h2cont":
            labels["selected"] = "scn-a-h2cont (shared H2 cap)"
        return {
            "branch_id": branch_id,
            "view": "FIXED_COMPARISON",
            "available_branches": sorted(ALLOWED_BRANCHES),
            "comparison_details": {
                "trace_labels": labels,
                "duration_minutes": len(series[BRANCH]) - 1,
                "alternative_processed_bbl": self.snapshot["branch_deltas"]["child_24k_processed_bbl"],
                "reference_probe": reference_probe,
                "probe_modes": [
                    {"id": key.upper().replace("_", "-"), **bounds}
                    for key, bounds in self.snapshot["physics_bounds"].items()
                ],
                "tier1_label": "Submit Tier 1 HCU Setpoint",
                "examples": {
                    "tier1": self._example_proposal(agent_out["recommended_action"]),
                    "prohibited": {
                        "action_type": "release_lot_from_quality_hold",
                        "payload": {"lot_id": "LOT-44"},
                        "metrics": {"margin_effect_usd": 1000},
                    },
                },
            },
            "reader_role": reader_role,
            "cutoff_utc": cutoff_norm,
            "reader_as_of": self._comparison_restriction(branch_id, reader_role, cutoff_norm),
            "decision_release": None,
            "trajectories": {
                "baseline": series[BRANCH],
                "selected": series[branch_id],
                "child_24k": series["scn-a-child-24k"],
            },
            "branch_deltas": self.snapshot["branch_deltas"],
            "physics_bounds": self.snapshot["physics_bounds"],
            "selected_lp_run": {
                "case_id": lp_branch["case_id"],
                "branch_id": lp_branch["branch_id"],
                "method_class": lp_branch["method_class"],
                "feasibility_status": lp_branch["feasibility_status"],
                "margin_usd_per_day": round(float(lp_branch["margin_usd_per_day"]), 2),
                "hcu_feed_bpd": round(float(lp_branch["setpoints"]["hcu_feed_bpd"]), 2),
                "h2_used_hcu_t_per_day": round(float(lp_branch["setpoints"]["h2_used_hcu_t_per_day"]), 2),
                "input_digest": lp_branch["input_digest"],
                "badge": "MODEL_QUANTIFIED",
                "provenance_class": "ESTIMATED",
            },
            # Retain the established comparison field for existing API clients.
            "infeasible_probe_30001": reference_probe,
            "backcast": self.snapshot["backcast"] if branch_id == BRANCH else None,
            "kpi_decomposition": self.snapshot["kpi_decomposition"] if branch_id == BRANCH else [],
            "agent_investigation": {
                "adapter_mode": self.offline_agent.mode,
                "live_llm_enabled": self.enable_live_llm,
                "potential_exposure_paths": agent_out["potential_exposure_paths"],
                "model_quantified_cards": agent_out["model_quantified_cards"],
                "recommended_action": agent_out["recommended_action"],
                "otel_span": agent_out["otel_span"],
            },
        }

    def probe_feed_feasibility(
        self,
        *,
        ctx: Mapping[str, Any],
        branch_id: str,
        requested_feed_bbl_per_day: float,
        scenario_mode: str = "SCN-A-T125",
        cutoff_utc: str = DECISION,
        requested_role: str | None = None,
        channel: str = "workspace",
        purpose: str = "operations",
    ) -> dict[str, Any]:
        if not math.isfinite(requested_feed_bbl_per_day) or requested_feed_bbl_per_day < 0.0:
            raise ValueError("requested_feed_bbl_per_day must be a finite non-negative number")

        cutoff, cutoff_norm = self._clamp_cutoff(cutoff_utc)
        reader_role = self.resolve_reader_role(ctx, requested_role)
        if not _allow_comparison(cutoff, reader_role, channel, purpose, branch_id):
            # This comparison uses the released restriction alone. It cannot establish LP feasibility.
            restriction = self._reader_as_of_derate(
                branch_id=branch_id, reader_role=reader_role, cutoff_utc=cutoff_norm,
                channel=channel, purpose=purpose,
            )
            fields = restriction.get("payload") if scenario_mode == "SCN-A-T125" else None
            cap = fields["max_feed_bbl_per_day"] if fields else None
            return {
                "status": "UNRESOLVED",
                "view": "DECISION",
                "branch_id": branch_id,
                "cutoff_utc": cutoff_norm,
                "reader_role": reader_role,
                "scenario_mode": scenario_mode,
                "requested_feed_bbl_per_day": requested_feed_bbl_per_day,
                "feasible": None,
                "bound_feasible": requested_feed_bbl_per_day <= cap if cap is not None else None,
                "lp_feasibility_status": None,
                "max_feed_bbl_per_day": cap,
                "binding_constraint": fields["binding_constraint"] if fields else None,
                "h2_headroom_t_per_day": None,
                "badge": None,
                "provenance_class": "DERIVED" if fields else None,
                "decision_release": decision_release() if fields else None,
            }

        if scenario_mode not in ("SCN-A-T125", "SCN-A-H2CONT"):
            raise ValueError("scenario_mode must be 'SCN-A-T125' or 'SCN-A-H2CONT'")
        bounds = self.snapshot["physics_bounds"][
            "scn_a_h2cont" if scenario_mode == "SCN-A-H2CONT" else "scn_a_t125"
        ]
        headroom = float(bounds["h2_headroom_t_per_day"])
        cap_bpd = float(bounds["max_feed_bbl_per_day"])

        # Serialize Pyomo/HiGHS solve process-wide to avoid pyomo.common.tee multi-thread deadlock
        utility_basis = load_refinery_a_utility_basis()
        with _GLOBAL_LP_LOCK:
            lp_res = solve_constrained_planning_lp(
                PlanningLPInputs(
                    case_id=f"PROBE-{scenario_mode}",
                    branch_id=branch_id,
                    hcu_max_bpd=30000.0,
                    h2_hcu_headroom_t_per_day=headroom,
                    fixed_hcu_bpd=requested_feed_bbl_per_day,
                ),
                smr_h2_t_per_day=57.0 if scenario_mode == "SCN-A-H2CONT" else 107.0,
                **utility_basis,
            )
        lp_ok = lp_res["feasibility_status"] == "FEASIBLE"
        bound_ok = requested_feed_bbl_per_day <= cap_bpd + 1e-6
        return {
            "status": "RESOLVED",
            "view": "FIXED_COMPARISON",
            "branch_id": branch_id,
            "cutoff_utc": cutoff_norm,
            "reader_role": reader_role,
            "scenario_mode": scenario_mode,
            "requested_feed_bbl_per_day": requested_feed_bbl_per_day,
            "feasible": bool(lp_ok and bound_ok),
            "bound_feasible": bound_ok,
            "lp_feasibility_status": lp_res["feasibility_status"],
            "max_feed_bbl_per_day": round(cap_bpd, 2),
            "binding_constraint": str(bounds["binding_constraint"]),
            "h2_headroom_t_per_day": round(headroom, 2),
            "badge": "MODEL_QUANTIFIED",
            "provenance_class": "ESTIMATED",
        }

    def get_filtered_graph_package(
        self,
        *,
        ctx: Mapping[str, Any],
        branch_id: str,
        cutoff_utc: str,
        requested_role: str | None = None,
        channel: str = "workspace",
        purpose: str = "operations",
    ) -> dict[str, Any]:
        cutoff, cutoff_norm = self._clamp_cutoff(cutoff_utc)
        reader_role = self.resolve_reader_role(ctx, requested_role)
        allow_demo = _allow_comparison(cutoff, reader_role, channel, purpose, branch_id)
        fixtures = self.graph_fixtures if allow_demo else {
            "nodes": [], "edges": [], "cards": [],
        }
        pkg = self.graph_pkg_mod.build_filtered_graph_package(
            branch_id=branch_id,
            reader_role=reader_role,
            reader_cutoff_utc=cutoff_norm,
            nodes=fixtures["nodes"],
            edges=fixtures["edges"],
            kpi_cards=fixtures["cards"],
        )
        # Strictly build Cypher seed statements ONLY from the already-filtered package
        pkg["cypher_seed_statements"] = build_cypher_seed_statements(pkg)
        pkg["reachable_from_4b"] = self.graph_pkg_mod.reachable_exposure_ids(pkg, "4B")
        return pkg

    def _proposal_visible_to_session(self, prop: Mapping[str, Any], ctx: Mapping[str, Any]) -> bool:
        uid = str(ctx["user_id"])
        roles = set(str(r) for r in ctx.get("roles", []))
        is_exec_oversight = "VP Supply and Operations" in roles or "IDENTITY_STEWARD" in roles
        return bool(
            is_exec_oversight
            or prop["proposer_id"] == uid
            or (prop["required_approver_role"] in roles)
        )

    def list_policy_state(
        self, *, ctx: Mapping[str, Any], branch_id: str | None = None, cutoff_utc: str | None = None,
    ) -> dict[str, Any]:
        """Return only proposals, authorizations, and receipts visible to the authenticated session."""
        if not self.comparison_available(cutoff_utc):
            return {"policy_version": None, "proposals": [], "authorizations": [], "receipts": []}
        cutoff = self._clamp_cutoff(cutoff_utc)[0] if cutoff_utc is not None else None

        def recorded_by_cutoff(timestamp: str) -> bool:
            if cutoff is None:
                return True
            try:
                return _recorded_by(timestamp, cutoff)
            except ValueError:
                return False

        with self._lock:
            self._ensure_demo_proposal()
            visible_props = [
                p for p in self.gate.list_proposals(branch_id=branch_id)
                if self._proposal_visible_to_session(p, ctx) and recorded_by_cutoff(p["created_at_utc"])
            ]
            visible_prop_ids = {p["proposal_id"] for p in visible_props}
            visible_auths = [
                a for a in self.gate.list_authorizations()
                if a["proposal_id"] in visible_prop_ids and recorded_by_cutoff(a["authorized_at_utc"])
            ]
            approvals = {(a["proposal_id"], a["auth_id"]) for a in visible_auths}
            visible_receipts = [
                r for r in self.gate.list_receipts(branch_id=branch_id)
                if r["proposal_id"] in visible_prop_ids and recorded_by_cutoff(r["executed_at_utc"])
                and (r["authority_class"] == "AUTO_EXECUTE" or (r["proposal_id"], r["auth_id"]) in approvals)
            ]
            return {
                "policy_version": self.gate.policy_version,
                "proposals": visible_props,
                "authorizations": visible_auths,
                "receipts": visible_receipts,
            }

    def submit_proposal(
        self,
        *,
        ctx: Mapping[str, Any],
        proposal_id: str,
        branch_id: str,
        action_type: str,
        payload: Mapping[str, Any],
        metrics: Mapping[str, Any],
        expected_source_revision: str,
    ) -> dict[str, Any]:
        # A decision-only server cannot safely reveal a conflict with a later ID.
        if not self.comparison_available():
            raise ValueError("Decision workspace is read-only")
        # Policy clock comes strictly from the server; clients can never backdate or shift it
        with self._lock:
            self._ensure_demo_proposal()
            return self.gate.submit_proposal(
                proposal_id=proposal_id,
                branch_id=branch_id,
                action_type=action_type,
                proposer_id=str(ctx["user_id"]),
                proposer_is_agent=bool(ctx["is_agent"]),
                payload=payload,
                metrics=metrics,
                now_utc=self._clock,
                expected_source_revision=expected_source_revision,
            )

    def authorize_proposal(
        self,
        *,
        ctx: Mapping[str, Any],
        token: str,
        headers: Mapping[str, str],
        auth_id: str,
        proposal_id: str,
        branch_id: str,
        payload_digest: str,
    ) -> dict[str, Any]:
        if not self.comparison_available():
            return {"status": "DENIED", "reason": "UNKNOWN_PROPOSAL"}
        with self._lock:
            self._ensure_demo_proposal()
            prop_rows = [p for p in self.gate.list_proposals() if p["proposal_id"] == proposal_id]
            if not prop_rows or not self._proposal_visible_to_session(prop_rows[0], ctx):
                return {"status": "DENIED", "reason": "UNKNOWN_PROPOSAL"}
            return self.gate.authorize_proposal_with_session(
                auth_store=self.auth,
                token=token,
                headers=headers,
                auth_id=auth_id,
                proposal_id=proposal_id,
                branch_id=branch_id,
                payload_digest=payload_digest,
                now_utc=self._clock,
            )

    def execute_proposal(
        self,
        *,
        ctx: Mapping[str, Any],
        token: str,
        headers: Mapping[str, str],
        idempotency_key: str,
        proposal_id: str,
        auth_id: str | None,
        branch_id: str,
        payload: Mapping[str, Any],
        current_source_revision: str | None,
    ) -> dict[str, Any]:
        if not self.comparison_available():
            return {"status": "DENIED", "reason": "UNKNOWN_PROPOSAL"}
        caller_roles = set(str(r) for r in ctx.get("roles", []))
        caller_is_agent = bool(ctx.get("is_agent"))
        with self._lock:
            self._ensure_demo_proposal()
            prop_rows = [p for p in self.gate.list_proposals() if p["proposal_id"] == proposal_id]
            if not prop_rows or not self._proposal_visible_to_session(prop_rows[0], ctx):
                return {"status": "DENIED", "reason": "UNKNOWN_PROPOSAL"}
            prop = prop_rows[0]
            if prop["authority_class"] == "AUTO_EXECUTE":
                if prop["proposer_id"] != str(ctx["user_id"]) and "VP Supply and Operations" not in caller_roles:
                    return {"status": "DENIED", "reason": "CALLER_NOT_AUTHORIZED_TO_EXECUTE"}
            else:
                if caller_is_agent:
                    return {"status": "DENIED", "reason": "AGENT_CANNOT_EXECUTE_HUMAN_AUTHORIZED_PROPOSAL"}
                req_role = prop["required_approver_role"]
                if req_role and req_role not in caller_roles:
                    return {"status": "DENIED", "reason": "UNKNOWN_PROPOSAL"}

            return self.gate.execute_authorized_action(
                idempotency_key=idempotency_key,
                proposal_id=proposal_id,
                auth_id=auth_id,
                branch_id=branch_id,
                payload=payload,
                now_utc=self._clock,
                refresh_session=lambda: self.authenticate(token, headers=headers),
                current_source_revision=current_source_revision,
            )

    def _investigation_snapshot(
        self, ctx: Mapping[str, Any], branch_id: str, reader_role: str,
        cutoff_norm: str, channel: str, purpose: str,
    ) -> tuple[list[str], str, str]:
        comparison = _allow_comparison(_parse_utc(cutoff_norm), reader_role, channel, purpose, branch_id)
        if comparison:
            reader_view = self._comparison_restriction(branch_id, reader_role, cutoff_norm)
        else:
            reader_view = self._reader_as_of_derate(
                branch_id=branch_id, reader_role=reader_role, cutoff_utc=cutoff_norm,
                channel=channel, purpose=purpose,
            )
        if reader_view.get("status") == "RESOLVED":
            graph_pkg = self.get_filtered_graph_package(
                ctx=ctx, branch_id=branch_id, cutoff_utc=cutoff_norm, requested_role=reader_role
            )
            pinned_releases = [reader_view["release_id"]]
            if comparison:
                pinned_releases.append(f"LP-{self.snapshot['lp_runs'][branch_id]['input_digest'][:12]}")
            else:
                pinned_releases.append(VIEW_RELEASE)
            snapshot_doc = {
                "branch_id": branch_id,
                "reader_role": reader_role,
                "channel": channel,
                "purpose": purpose,
                "cutoff_utc": cutoff_norm,
                "pinned_release_ids": pinned_releases,
                "reader_as_of": reader_view,
                "decision_release": None if comparison else decision_release(),
                "graph_package_sha256": graph_pkg["package_sha256"],
                "potential_exposure_node_ids": [n["id"] for n in graph_pkg["nodes"]],
                "model_quantified_cards": graph_pkg["model_quantified_cards"],
            }
        else:
            # Nondisclosing UNRESOLVED snapshot: emit ZERO release IDs, graph nodes, or KPI cards
            pinned_releases = []
            snapshot_doc = {
                "branch_id": branch_id,
                "reader_role": reader_role,
                "channel": channel,
                "purpose": purpose,
                "cutoff_utc": cutoff_norm,
                "pinned_release_ids": [],
                "reader_as_of": reader_view,
                "graph_package_sha256": None,
                "potential_exposure_node_ids": [],
                "model_quantified_cards": [],
            }
        snapshot_json = json.dumps(snapshot_doc, sort_keys=True, separators=(",", ":"))
        snapshot_sha256 = hashlib.sha256(snapshot_json.encode("utf-8")).hexdigest()
        return pinned_releases, snapshot_json, snapshot_sha256

    def create_investigation(
        self,
        *,
        ctx: Mapping[str, Any],
        investigation_id: str,
        request_id: str,
        branch_id: str,
        cutoff_utc: str,
        subject_scope: str = "SITE-REF-A/HCU-4B",
        channel: str = "workspace",
        purpose: str = "operations",
        requested_role: str | None = None,
    ) -> dict[str, Any]:
        reader_role = self.resolve_reader_role(ctx, requested_role)
        cutoff, cutoff_norm = self._clamp_cutoff(cutoff_utc)
        if branch_id != BRANCH and not _allow_comparison(cutoff, reader_role, channel, purpose, branch_id):
            raise ValueError("Branch unavailable")
        if not self.comparison_available():
            raise ValueError("Decision workspace is read-only")
        pinned_releases, snapshot_json, snapshot_sha256 = self._investigation_snapshot(
            ctx, branch_id, reader_role, cutoff_norm, channel, purpose
        )
        with self._lock, self.inv_conn:
            self.inv_conn.execute("BEGIN IMMEDIATE")
            now_str = recorded_at_utc(self._clock())
            self.inv_conn.execute(
                """
                INSERT INTO saved_investigations (
                    reader_role, investigation_id, request_id, lifecycle_status, branch_id,
                    reader_user_id, channel, purpose, subject_scope,
                    cutoff_utc, pinned_release_ids_json, snapshot_json, snapshot_sha256,
                    created_at_utc, updated_at_utc
                ) VALUES (?, ?, ?, 'OPEN', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    reader_role,
                    investigation_id,
                    request_id,
                    branch_id,
                    str(ctx["user_id"]),
                    channel,
                    purpose,
                    subject_scope,
                    cutoff_norm,
                    json.dumps(pinned_releases),
                    snapshot_json,
                    snapshot_sha256,
                    now_str,
                    now_str,
                ),
            )
            row = self.inv_conn.execute(
                "SELECT * FROM saved_investigations WHERE reader_role = ? AND investigation_id = ?",
                (reader_role, investigation_id),
            ).fetchone()
        return self._row_to_investigation(row)

    def _row_to_investigation(self, row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        return {
            "investigation_id": row["investigation_id"],
            "request_id": row["request_id"],
            "lifecycle_status": row["lifecycle_status"],
            "branch_id": row["branch_id"],
            "reader_user_id": row["reader_user_id"],
            "reader_role": row["reader_role"],
            "channel": row["channel"],
            "purpose": row["purpose"],
            "subject_scope": row["subject_scope"],
            "cutoff_utc": row["cutoff_utc"],
            "pinned_release_ids": json.loads(row["pinned_release_ids_json"]),
            "snapshot": json.loads(row["snapshot_json"]),
            "snapshot_sha256": row["snapshot_sha256"],
            "created_at_utc": row["created_at_utc"],
            "updated_at_utc": row["updated_at_utc"],
        }

    def _visible_investigation(
        self, row: sqlite3.Row | dict[str, Any], ctx: Mapping[str, Any], cutoff: datetime,
    ) -> bool:
        if row["reader_role"] not in ctx.get("roles", []):
            return False
        if cutoff >= _COMPARISON_DT:
            return True
        # Earlier snapshots may contain a pre-fix LP digest or model cards. Only
        # show a row if its entire immutable snapshot matches a fresh authorized read.
        if (row["reader_user_id"] != ctx["user_id"] or row["reader_role"] != "Planner"
                or row["branch_id"] != BRANCH or row["channel"] != "workspace"
                or row["purpose"] != "operations" or row["subject_scope"] != "SITE-REF-A/HCU-4B"):
            return False
        try:
            saved = _parse_utc(row["cutoff_utc"])
            created = _parse_utc(row["created_at_utc"])
            updated = _parse_utc(row["updated_at_utc"])
            if not saved <= created <= updated <= cutoff:
                return False
            pins, snapshot, digest = self._investigation_snapshot(
                ctx, BRANCH, "Planner", _format_utc(saved), "workspace", "operations"
            )
            # An exact unresolved snapshot records what was unknown then. A
            # resolved one also needs authority for its releases at read time.
            if pins:
                now = self._reader_as_of_derate(
                    branch_id=BRANCH, reader_role="Planner", cutoff_utc=_format_utc(cutoff)
                )
                if now["status"] != "RESOLVED" or pins != [now["release_id"], VIEW_RELEASE]:
                    return False
            return (row["pinned_release_ids_json"] == json.dumps(pins)
                    and row["snapshot_json"] == snapshot and row["snapshot_sha256"] == digest)
        except ValueError:
            return False

    def _status_as_of(self, row: sqlite3.Row, cutoff: datetime) -> sqlite3.Row | dict[str, Any] | None:
        """Choose the last recorded status visible then, without backdating a later save."""
        try:
            if _parse_utc(row["cutoff_utc"]) > cutoff or not _recorded_by(row["created_at_utc"], cutoff):
                return None
            if _recorded_by(row["updated_at_utc"], cutoff):
                return row
            prior = self.inv_conn.execute(
                """SELECT lifecycle_status, updated_at_utc FROM investigation_status_history
                   WHERE reader_role = ? AND investigation_id = ? AND created_at_utc = ? AND snapshot_sha256 = ?
                   ORDER BY sequence DESC""",
                (row["reader_role"], row["investigation_id"], row["created_at_utc"], row["snapshot_sha256"]),
            )
            for status in prior:
                if _recorded_by(status["updated_at_utc"], cutoff):
                    return {**row, **status}
        except ValueError:
            return None
        return None

    def _find_investigations(
        self, ctx: Mapping[str, Any], cutoff_utc: str | None, investigation_id: str | None = None,
    ) -> list[dict[str, Any]]:
        cutoff = self.max_logical_cutoff_dt if cutoff_utc is None else self._clamp_cutoff(cutoff_utc)[0]
        roles = sorted(set(ctx.get("roles", [])))
        if not roles:
            return []
        placeholders = ",".join("?" for _ in roles)
        query = f"SELECT * FROM saved_investigations WHERE reader_role IN ({placeholders})"
        args = list(roles)
        if investigation_id is not None:
            query += " AND investigation_id = ?"
            args.append(investigation_id)
        with self._lock:
            rows = self.inv_conn.execute(
                query + " ORDER BY rtrim(created_at_utc, 'Z'), investigation_id", args
            ).fetchall()
            # A workflow with no requested time shows current work. A restricted
            # server still enforces the early view, including when time is omitted.
            current = cutoff_utc is None and cutoff >= _COMPARISON_DT
            versions = rows if current else [self._status_as_of(row, cutoff) for row in rows]
        return [self._row_to_investigation(r) for r in versions
                if r is not None and self._visible_investigation(r, ctx, cutoff)]

    def list_investigations(
        self, *, ctx: Mapping[str, Any], cutoff_utc: str | None = None,
    ) -> list[dict[str, Any]]:
        return self._find_investigations(ctx, cutoff_utc)

    def get_investigation(
        self, *, ctx: Mapping[str, Any], investigation_id: str, cutoff_utc: str | None = None,
    ) -> dict[str, Any] | None:
        rows = self._find_investigations(ctx, cutoff_utc, investigation_id)
        return rows[0] if rows else None

    def transition_investigation(
        self, *, ctx: Mapping[str, Any], investigation_id: str, target_status: str
    ) -> tuple[str, dict[str, Any] | None]:
        roles = sorted(set(str(r) for r in ctx.get("roles", [])))
        if not roles or not self.comparison_available():
            return ("NOT_FOUND", None)
        placeholders = ",".join("?" for _ in roles)
        with self._lock, self.inv_conn:
            # Other processes share the SQLite file but not the Python lock.
            self.inv_conn.execute("BEGIN IMMEDIATE")
            row = self.inv_conn.execute(
                f"SELECT * FROM saved_investigations WHERE investigation_id = ? AND reader_role IN ({placeholders})",
                (investigation_id, *roles),
            ).fetchone()
            if row is None or not self._visible_investigation(row, ctx, self.max_logical_cutoff_dt):
                return ("NOT_FOUND", None)
            current = str(row["lifecycle_status"])
            allowed = INVESTIGATION_TRANSITIONS.get(current, frozenset())
            if target_status not in allowed:
                return (
                    "INVALID_TRANSITION",
                    {
                        "investigation_id": investigation_id,
                        "current_status": current,
                        "target_status": target_status,
                        "allowed_next": sorted(allowed),
                    },
                )
            now_str = recorded_at_utc(self._clock())
            # Append the outgoing status and update the current row atomically.
            self.inv_conn.execute(
                """INSERT INTO investigation_status_history
                   (reader_role, investigation_id, created_at_utc, snapshot_sha256, lifecycle_status, updated_at_utc)
                   SELECT reader_role, investigation_id, created_at_utc, snapshot_sha256, lifecycle_status, updated_at_utc
                   FROM saved_investigations WHERE reader_role = ? AND investigation_id = ?""",
                (row["reader_role"], investigation_id),
            )
            self.inv_conn.execute(
                """UPDATE saved_investigations SET lifecycle_status = ?, updated_at_utc = ?
                   WHERE reader_role = ? AND investigation_id = ?""",
                (target_status, now_str, row["reader_role"], investigation_id),
            )
            updated = self.inv_conn.execute(
                "SELECT * FROM saved_investigations WHERE reader_role = ? AND investigation_id = ?",
                (row["reader_role"], investigation_id),
            ).fetchone()
        return ("OK", self._row_to_investigation(updated))

    def run_advisory_triage(
        self,
        *,
        ctx: Mapping[str, Any],
        task_kind: str,
        state: str,
        questions: list[dict[str, Any]],
    ) -> dict[str, Any]:
        norm = task_kind.strip().lower()
        if norm not in ALLOWED_TRIAGE_TASKS:
            raise PolicyBoundaryError(
                f"Task kind {task_kind!r} is outside advisory triage allowlist {sorted(ALLOWED_TRIAGE_TASKS)}"
            )
        prompts: dict[str, dict[str, Any]] = {}
        for question in questions:
            if not isinstance(question, Mapping) or not isinstance(question.get("id"), str):
                raise ValueError("Each triage question requires a string ID")
            qid = question["id"].strip()
            if not qid or qid in prompts:
                raise ValueError("Triage question IDs must be non-empty and unique")
            text = question.get("question")
            if text is not None and not isinstance(text, str):
                raise ValueError("Triage question text must be a string")
            prompt = {"type": question.get("type"), "instructions": (text or "").strip() or qid}
            criteria = question.get("criteria")
            if criteria is not None:
                if not isinstance(criteria, Mapping):
                    raise ValueError("Triage criteria must be a mapping")
                prompt["criteria"] = criteria
            prompts[qid] = prompt
        if self.live_agent is not None:
            result = self.live_agent.triage_event(task_kind=norm, state=state, questions=prompts)
            return {
                **result,
                "answers": result["decisions"],
                "adapter_mode": self.live_agent.mode,
                "fallback_used": result["triage_backend"] == "fallback_primary_model",
                "advisory_only": True,
                "authorizes_action": False,
            }

        answers: dict[str, Any] = {}
        state_low = state.lower()
        for qid, q in validate_decider_questions(prompts).items():
            qtype = q["type"]
            if qtype == "choice":
                keys = sorted(q["criteria"])
                picked = keys[0]
                for k in keys:
                    if k.lower().replace("_", " ") in state_low or ("derate" in state_low and "derate" in k.lower()):
                        picked = k
                        break
                answers[qid] = {"type": "choice", "choice": picked}
            elif qtype == "noul":
                urgent = 0.92 if ("derate" in state_low or "compressor" in state_low or "hold" in state_low) else 0.15
                answers[qid] = {"type": "noul", "noul": urgent}
            elif qtype == "score":
                answers[qid] = {"type": "score", "score": 0.85 if "derate" in state_low else 0.25}
            else:
                raise ValueError(f"Unsupported triage question type {qtype!r}")

        return {
            "model": "offline-deterministic-triage",
            "adapter_mode": "OFFLINE_RECORDED_FIXTURE_ONLY",
            "fallback_used": False,
            "advisory_only": True,
            "authorizes_action": False,
            "answers": answers,
            "otel_span": redact_otel_attributes(
                {
                    "task_kind": norm,
                    "reader_user_id": ctx["user_id"],
                    "advisory_only": True,
                }
            ),
            "provenance_class": "ESTIMATED",
        }

    def get_scenario_c_mode_swing(
        self,
        *,
        ctx: Mapping[str, Any],
        cutoff_utc: str = "2017-08-26T12:00:00Z",
        mode_swing: str = "max_distillate",
        realization: str = "HARVEY_MEDIAN_FLOOD",
    ) -> dict[str, Any]:
        """Return RBAC- and cutoff-enforced Scenario C (Harvey / UC-4) view computed strictly from product models."""
        manifest_path = REPO_ROOT / "fixtures" / "golden" / "scn_c_harvey_manifest.json"
        vintage_path = REPO_ROOT / "fixtures" / "golden" / "harvey_2017_noaa_eia_vintage.json"
        evidence_path = REPO_ROOT / "fixtures" / "golden" / "wp7b_scenario_c_evidence.json"

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        allowed_roles = set(manifest["allowed_roles"])
        reader_role = self.resolve_reader_role(ctx)
        if reader_role not in allowed_roles:
            raise PermissionError(
                f"Role {reader_role!r} is not authorized for Scenario C (allowed: {sorted(allowed_roles)})"
            )

        cutoff_dt = _parse_utc(cutoff_utc)
        norm_mode = mode_swing.strip().lower()
        if norm_mode not in SCENARIO_C_MODES:
            raise ValueError(f"Unsupported mode_swing {mode_swing!r}; expected one of {list(SCENARIO_C_MODES)}")
        if realization not in SCENARIO_C_REALIZATION_PARAMS:
            raise ValueError(
                f"Unsupported realization {realization!r}; expected one of {sorted(SCENARIO_C_REALIZATION_PARAMS.keys())}"
            )

        vintage = json.loads(vintage_path.read_text(encoding="utf-8"))

        # Strict cutoff visibility for NHC Public Advisories
        advisories_visible: list[dict[str, Any]] = []
        for adv_key in ("nhc_advisory_016", "nhc_advisory_023", "nhc_advisory_030"):
            adv = vintage["sources"][adv_key]["parsed"]
            if _parse_utc(adv["issued_utc"]) <= cutoff_dt:
                advisories_visible.append(
                    {
                        "dataset_id": vintage["sources"][adv_key]["dataset_id"],
                        "advisory_number": adv["advisory_number"],
                        "issued_utc": adv["issued_utc"],
                        "max_sustained_winds_mph": adv["max_sustained_winds_mph"],
                        "min_central_pressure_mb": adv["min_central_pressure_mb"],
                        "mentions_storm_surge": adv["mentions_storm_surge"],
                        "mentions_flooding_rainfall": adv["mentions_flooding_rainfall"],
                        "provenance_class": "OBSERVED",
                    }
                )

        # Strict cutoff visibility for EIA PADD 3 weekly observations:
        # Each weekly row is visible only once its week-ending day closes (YYYY-MM-DDT23:59:59Z <= cutoff_dt).
        # The trough date (2017-09-08T23:59:59Z) is the single shared gate for BOTH EIA trough and PyMC posterior.
        util_parsed = vintage["sources"]["eia_padd3_utilization"]["parsed"]
        crude_parsed = vintage["sources"]["eia_padd3_crude_input"]["parsed"]
        visible_util_obs = [
            row
            for row in util_parsed["weekly_observations"]
            if _parse_utc(f"{row['week_ending_date']}T23:59:59Z") <= cutoff_dt
        ]
        visible_crude_obs = [
            row
            for row in crude_parsed["weekly_observations"]
            if _parse_utc(f"{row['week_ending_date']}T23:59:59Z") <= cutoff_dt
        ]
        baseline_date = str(util_parsed["observed_extremes"]["pre_harvey_baseline_date"])
        baseline_util_val = next(
            (row["value"] for row in visible_util_obs if row["week_ending_date"] == baseline_date),
            None,
        )
        trough_date = str(util_parsed["observed_extremes"]["trough_date"])
        retrospective_trough_cutoff = _parse_utc(f"{trough_date}T23:59:59Z")
        eia_trough_visible = cutoff_dt >= retrospective_trough_cutoff

        eia_summary: dict[str, Any] | None = None
        if visible_util_obs and visible_crude_obs:
            latest_util = visible_util_obs[-1]
            if eia_trough_visible:
                eia_summary = {
                    "observed_values": {
                        "provenance_class": "OBSERVED",
                        "padd3_util_pre_pct": util_parsed["observed_extremes"]["pre_harvey_baseline_value"],
                        "padd3_util_trough_pct": util_parsed["observed_extremes"]["trough_value"],
                        "trough_week_ending_date": trough_date,
                        "latest_visible_util_pct": latest_util["value"],
                        "latest_visible_week_ending_date": latest_util["week_ending_date"],
                    },
                    "derived_metrics": {
                        "provenance_class": "DERIVED",
                        "padd3_util_drop_rel_pct": util_parsed["derived_summary"]["drop_from_baseline_rel_pct"],
                        "padd3_crude_drop_rel_pct": crude_parsed["derived_summary"]["drop_from_baseline_rel_pct"],
                    },
                }
            else:
                eia_summary = {
                    "observed_values": {
                        "provenance_class": "OBSERVED",
                        "padd3_util_pre_pct": baseline_util_val,
                        "padd3_util_trough_pct": None,
                        "trough_week_ending_date": None,
                        "latest_visible_util_pct": latest_util["value"],
                        "latest_visible_week_ending_date": latest_util["week_ending_date"],
                    },
                    "derived_metrics": None,
                }

        pre_advisory_cutoff = _parse_utc("2017-08-24T15:00:00Z")
        post_landfall_cutoff = _parse_utc("2017-08-27T21:00:00Z")
        retrospective_pymc_cutoff = retrospective_trough_cutoff

        if cutoff_dt < pre_advisory_cutoff:
            baseline_impact = compute_scenario_c_commercial_impact(
                curtailment_fraction=0.0,
                term03_truck_outage_days=0.0,
                term02_marine_outage_days=0.0,
            )
            return {
                "case_id": "SCN-C-HARVEY-2017",
                "reader_role": reader_role,
                "cutoff_utc": cutoff_utc,
                "cutoff_phase": "PRE_ADVISORY_BASELINE",
                "selected_mode": norm_mode,
                "selected_realization": realization,
                "advisories_visible": advisories_visible,
                "eia_padd3_trough_visible": False,
                "eia_padd3_summary": eia_summary,
                "pymc_posterior_summary": None,
                "realization_kpis": {
                    "effective_crude_charge_bbl_per_day": baseline_impact["effective_crude_charge_bbl_per_day"],
                    "expected_ulsd_otif_pct": baseline_impact["ulsd_otif_pct"],
                    "expected_all_product_otif_pct": baseline_impact["all_product_otif_pct"],
                    "expected_ulsd_customer_penalty_usd": baseline_impact["ulsd_customer_penalty_usd"],
                    "expected_all_product_customer_penalty_usd": baseline_impact["all_product_customer_penalty_usd"],
                    "total_margin_at_risk_usd": baseline_impact["total_margin_at_risk_usd"],
                    "provenance_class": baseline_impact["provenance_class"],
                },
                "uc4_mode_swing": None,
                "policy_classification": None,
                "provenance_class": "DERIVED",
            }

        if cutoff_dt >= retrospective_pymc_cutoff:
            cutoff_phase = "RETROSPECTIVE_POST_TROUGH"
        elif cutoff_dt >= post_landfall_cutoff:
            cutoff_phase = "POST_LANDFALL"
        else:
            cutoff_phase = "LANDFALL_48H"

        params = SCENARIO_C_REALIZATION_PARAMS[realization]
        impact = compute_scenario_c_commercial_impact(
            curtailment_fraction=float(params["curtailment_fraction"]),
            term03_truck_outage_days=float(params["term03_truck_outage_days"]),
            term02_marine_outage_days=float(params["term02_marine_outage_days"]),
            horizon_days=int(params["horizon_days"]),
            gross_refining_margin_usd_per_bbl=float(params["gross_refining_margin_usd_per_bbl"]),
        )
        eff_crude = float(impact["effective_crude_charge_bbl_per_day"])
        min_crude = float(impact["min_continuous_crude_charge_bbl_per_day"])
        nominal_crude = float(impact["nominal_crude_charge_bbl_per_day"])

        with _GLOBAL_LP_LOCK:
            uc4_res = evaluate_uc4_mode_swing(
                effective_crude_cap_bpd=eff_crude,
                min_crude_bpd=min_crude,
            )

        policy_cls = self.gate.classify_proposal(
            action_type=str(params["action_type"]),
            metrics={
                "margin_effect_usd": float(impact["margin_effect_usd"]),
                "volume_bbl_60f": float(impact["volume_bbl_60f_1day_basis"]),
                "rate_change_bbl_per_day": float(impact["rate_change_bbl_per_day"]),
                "rate_change_pct": float(impact["rate_change_pct"]),
            },
            payload={
                "baseline_feed_bbl_per_day": nominal_crude,
                "feed_bbl_per_day": eff_crude,
            },
        )

        pymc_summary: dict[str, Any] | None = None
        if cutoff_dt >= retrospective_pymc_cutoff and evidence_path.is_file():
            ev_data = json.loads(evidence_path.read_text(encoding="utf-8"))
            pymc_summary = ev_data.get("pymc_disruption_model", {}).get("posterior_summary")

        mode_runs = uc4_res["modes"]
        return {
            "case_id": "SCN-C-HARVEY-2017",
            "reader_role": reader_role,
            "cutoff_utc": cutoff_utc,
            "cutoff_phase": cutoff_phase,
            "selected_mode": norm_mode,
            "selected_realization": realization,
            "advisories_visible": advisories_visible,
            "eia_padd3_trough_visible": eia_trough_visible,
            "eia_padd3_summary": eia_summary,
            "pymc_posterior_summary": pymc_summary,
            "realization_kpis": {
                "effective_crude_charge_bbl_per_day": eff_crude,
                "expected_ulsd_otif_pct": impact["ulsd_otif_pct"],
                "expected_all_product_otif_pct": impact["all_product_otif_pct"],
                "expected_ulsd_customer_penalty_usd": impact["ulsd_customer_penalty_usd"],
                "expected_all_product_customer_penalty_usd": impact["all_product_customer_penalty_usd"],
                "total_margin_at_risk_usd": impact["total_margin_at_risk_usd"],
                "provenance_class": impact["provenance_class"],
            },
            "uc4_mode_swing": {
                "recommended_mode": uc4_res["recommended_mode"],
                "selected_mode_run": mode_runs[norm_mode],
                "margin_uplift_vs_balanced_usd_per_day": round(
                    mode_runs[norm_mode]["margin_usd_per_day"] - mode_runs["balanced"]["margin_usd_per_day"], 2
                ),
                "modes": mode_runs,
            },
            "policy_classification": {
                "authority_class": policy_cls["authority_class"],
                "policy_result": policy_cls["policy_result"],
                "tier": policy_cls["tier"],
                "required_approver_role": policy_cls["required_approver_role"],
            },
            "provenance_class": "DERIVED",
        }

    def close(self) -> None:
        with self._lock:
            self.auth.close()
            self.gate.close()
            self.inv_conn.close()
