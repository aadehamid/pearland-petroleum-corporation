export interface UserSession {
  user_id: string;
  username: string;
  is_agent: boolean;
  roles: string[];
}

export interface FixtureAccount {
  user_id: string;
  username: string;
  role: string;
  is_agent: boolean;
}

export interface TrajectoryPoint {
  timestamp_utc: string;
  hcu_feed_bbl_per_day: number;
  hcu_cumulative_processed_bbl: number;
  ulsd_tank_bbl: number;
  compressor_circ_fraction: number;
  provenance_class: string;
}

export interface KpiComponent {
  name: string;
  measure_class: "OPERATIONAL_METRIC" | "MARKET_INDICATOR" | "KPI";
  value: number;
  unit: string;
  provenance_class: string;
}

export interface KpiDecomposition {
  kpi_name: string;
  measure_class: string;
  badge: "MODEL_QUANTIFIED";
  value: number;
  unit: string;
  model_run_id: string;
  release_id: string;
  provenance_class: string;
  components: KpiComponent[];
}

export interface WorkspaceOverview {
  branch_id: string;
  available_branches: string[];
  reader_role: string;
  cutoff_utc: string;
  oracle_id: string;
  oracle_sha256: string;
  reader_as_of: {
    status: "RESOLVED" | "UNRESOLVED";
    publication_id?: string;
    release_id?: string;
    payload?: Record<string, unknown>;
  };
  trajectories: {
    baseline: TrajectoryPoint[];
    selected: TrajectoryPoint[];
    child_24k: TrajectoryPoint[];
  };
  branch_deltas: {
    baseline_processed_bbl: number;
    child_24k_processed_bbl: number;
    delta_bbl: number;
  };
  physics_bounds: {
    scn_a_t125: {
      max_feed_bbl_per_day: number;
      max_feed_t_per_day: number;
      binding_constraint: string;
      h2_headroom_t_per_day: number;
    };
    scn_a_h2cont: {
      max_feed_bbl_per_day: number;
      max_feed_t_per_day: number;
      binding_constraint: string;
      h2_headroom_t_per_day: number;
    };
  } | null;
  selected_lp_run: {
    case_id: string;
    branch_id: string;
    feasibility_status: string;
    margin_usd_per_day: number;
    hcu_feed_bpd: number;
    h2_used_hcu_t_per_day: number;
    input_digest: string;
    badge: "MODEL_QUANTIFIED";
    provenance_class: string;
  } | null;
  infeasible_probe_30001: {
    requested_feed_bpd: number;
    feasibility_status: string;
    frozen_cap_bpd: number;
    binding_constraint: string;
    provenance_class: string;
  } | null;
  backcast: {
    provenance_class: string;
    pi_orig_plan_usd_per_day: number;
    pi_recal_plan_usd_per_day: number;
    pi_feasible_alt_usd_per_day: number;
    pi_actual_usd_per_day: number;
    delta_pi_total_usd_per_day: number;
    lp_calibration_effect_usd_per_day: number;
    decision_time_opportunity_usd_per_day: number;
    execution_and_exogenous_residual_usd_per_day: number;
    identity_residual_usd_per_day: number;
    po12b_nonzero_calibration_proven: boolean;
  } | null;
  kpi_decomposition: KpiDecomposition[];
  agent_investigation: {
    adapter_mode: string;
    live_llm_enabled: boolean;
    potential_exposure_paths: Array<Record<string, unknown>>;
    model_quantified_cards: Array<Record<string, unknown>>;
    recommended_action: Record<string, unknown>;
    otel_span: Record<string, unknown>;
  } | null;
}

export interface FeedProbeResult {
  status: "RESOLVED" | "UNRESOLVED";
  branch_id: string;
  cutoff_utc: string;
  scenario_mode: string;
  requested_feed_bbl_per_day: number;
  feasible: boolean | null;
  bound_feasible: boolean | null;
  lp_feasibility_status: string | null;
  max_feed_bbl_per_day: number | null;
  binding_constraint: string | null;
  h2_headroom_t_per_day: number | null;
  badge: "MODEL_QUANTIFIED";
  provenance_class: string;
}

export interface GraphNode {
  id: string;
  label: string;
  name: string;
  badge: "POTENTIAL_EXPOSURE";
  provenance_class: string;
  properties: Record<string, unknown>;
}

export interface GraphEdge {
  source: string;
  target: string;
  type: string;
  badge: "POTENTIAL_EXPOSURE";
  provenance_class: string;
}

export interface ModelQuantifiedCard {
  card_id: string;
  badge: "MODEL_QUANTIFIED";
  model_run_id: string;
  kpi_name: string;
  value: number;
  unit: string;
  provenance_class: string;
}

export interface GraphPackage {
  schema_version: string;
  explorer_runtime: "relate-wasm";
  branch_id: string;
  reader_role: string;
  reader_cutoff_utc: string;
  nodes: GraphNode[];
  edges: GraphEdge[];
  model_quantified_cards: ModelQuantifiedCard[];
  provenance_class: string;
  package_sha256: string;
  cypher_seed_statements: string[];
  reachable_from_4b: string[];
}

export interface ActionProposal {
  proposal_id: string;
  decision_id: string;
  branch_id: string;
  action_type: string;
  proposer_id: string;
  proposer_is_agent: boolean;
  authority_class: string;
  required_tier: number | null;
  required_approver_role: string | null;
  policy_result: string;
  policy_version: string;
  expected_source_revision: string;
  payload_digest: string;
  payload: Record<string, unknown>;
  metrics: Record<string, unknown>;
  created_at_utc: string;
  expires_at_utc: string | null;
}

export interface ActionAuthorization {
  auth_id: string;
  proposal_id: string;
  branch_id: string;
  approver_id: string;
  approver_role: string;
  payload_digest: string;
  policy_version: string;
  authorized_at_utc: string;
  expires_at_utc: string;
}

export interface ActionReceipt {
  idempotency_key: string;
  proposal_id: string;
  auth_id: string | null;
  branch_id: string;
  proposer_id: string;
  authority_class: string;
  payload_digest: string;
  source_revision: string;
  execution_status: string;
  executed_at_utc: string;
}

export interface PolicyState {
  policy_version: string;
  proposals: ActionProposal[];
  authorizations: ActionAuthorization[];
  receipts: ActionReceipt[];
}

export interface SavedInvestigation {
  investigation_id: string;
  request_id: string;
  lifecycle_status: "OPEN" | "SAVED" | "SUBMITTED_FOR_REVIEW" | "CLOSED" | "DISCARDED";
  branch_id: string;
  reader_user_id: string;
  reader_role: string;
  channel: string;
  purpose: string;
  subject_scope: string;
  cutoff_utc: string;
  pinned_release_ids: string[];
  snapshot: Record<string, unknown>;
  snapshot_sha256: string;
  created_at_utc: string;
  updated_at_utc: string;
}

export interface SdtTrendResponse {
  provenance_class: string;
  tag_id: string;
  description: string;
  unit: string;
  eu_range: [number, number];
  exception_dev_pct: number;
  comp_dev_pct: number;
  comp_dev_eu: number;
  comp_max_seconds: number;
  horizon_minutes: number;
  available_tags: string[];
  compression_stats: {
    raw_count: number;
    archived_count: number;
    compression_ratio: number;
  };
  c4_verification: {
    passed: boolean;
    max_abs_error_eu: number;
    comp_dev_eu: number;
    max_archive_gap_seconds: number;
    comp_max_seconds: number;
    raw_count: number;
    archived_count: number;
    compression_ratio: number;
  };
  raw_points: Array<{ t_min: number; value: number; quality: string }>;
  archived_points: Array<{ t_min: number; value: number; quality: string }>;
  reconstructed_points: Array<{ t_min: number; value: number }>;
}

export interface ActiveAlarmItem {
  alarm_id: string;
  tag_id: string;
  equipment_id: string;
  console_id: string;
  priority: "LOW" | "MEDIUM" | "HIGH";
  direction: string;
  setpoint: number;
  state: string;
  last_value: number | null;
}

export interface ShelvedAlarmItem {
  alarm_id: string;
  tag_id: string;
  priority: "LOW" | "MEDIUM" | "HIGH";
  direction: string;
  operator_id: string;
  duration_seconds: number;
  reason: string;
  state: string;
}

export interface AlarmsResponse {
  provenance_class: string;
  active_count: number;
  active_alarms: ActiveAlarmItem[];
  shelved_count: number;
  shelved_alarms: ShelvedAlarmItem[];
  recent_events: Array<Record<string, unknown>>;
  e4_priority_mix: {
    total_alarms: number;
    counts: { LOW: number; MEDIUM: number; HIGH: number };
    percentages: { LOW: number; MEDIUM: number; HIGH: number };
    passed: boolean;
  };
}

export interface SisStatusResponse {
  provenance_class: string;
  isolation_policy: string;
  degraded_voting_policy: string;
  sif_count: number;
  functions: Array<{
    sif_id: string;
    unit_id: string;
    voting: string;
    direction: string;
    trip_setpoint: number;
    unit: string;
    final_element: string;
    safe_state: string;
    state: string;
    final_element_command: string;
    provenance_class: string;
  }>;
}

export interface ValidationSummaryResponse {
  provenance_class: string;
  wm1_level_e: Record<string, unknown>;
  wm2_dynamic_fcc: Record<string, unknown>;
}
