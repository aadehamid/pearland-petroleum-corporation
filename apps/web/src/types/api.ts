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
  outcome_basis: "SCENARIO_ASSUMPTION";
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

interface DecisionRelease {
  publication_id: string;
  release_id: string;
  published_at_utc: string;
  provenance_class: "SCENARIO_ASSUMPTION";
}

interface ExampleProposal {
  action_type: string;
  payload: Record<string, unknown>;
  metrics: Record<string, unknown>;
}

export interface ComparisonDetails {
  trace_labels: Record<string, string>;
  duration_minutes: number;
  alternative_processed_bbl: number;
  tier1_label: string;
  reference_probe: {
    requested_feed_bpd: number;
    feasibility_status: string;
    frozen_cap_bpd: number;
    binding_constraint: string;
    provenance_class: string;
  };
  probe_modes: Array<{ id: string; max_feed_bbl_per_day: number; h2_headroom_t_per_day: number }>;
  examples: Record<"tier1" | "prohibited", ExampleProposal>;
}

export interface WorkspaceOverview {
  comparison_details?: ComparisonDetails;
  decision_release: DecisionRelease | null;
  view: "DECISION" | "FIXED_COMPARISON";
  branch_id: string;
  available_branches: string[];
  reader_role: string;
  cutoff_utc: string;
  reader_as_of: {
    status: "RESOLVED" | "UNRESOLVED";
    publication_id: string | null;
    release_id?: string;
    effective_at_utc?: string;
    published_at_utc?: string;
    payload: { unit: string; max_feed_bbl_per_day: number; binding_constraint: string } | null;
  };
  trajectories: Record<string, TrajectoryPoint[]>;
  branch_deltas: {
    baseline_processed_bbl: number;
    delta_bbl: number;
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
  backcast: Backcast | null;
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
  decision_release?: DecisionRelease | null;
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
  badge: "MODEL_QUANTIFIED" | null;
  provenance_class: string | null;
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

export type ScenarioCMode = "balanced" | "max_distillate" | "max_gasoline";
export type ScenarioCRealization =
  | "MILD_OUTER_BAND"
  | "HARVEY_MEDIAN_FLOOD"
  | "SEVERE_FLOOD_MIN_TURNDOWN";

export interface ScenarioCModeRun {
  mode: ScenarioCMode;
  feasibility_status: string;
  cdu_feed_bpd: number;
  ulsd_production_bpd: number;
  bob_production_bpd: number;
  margin_usd_per_day: number;
  badge: "MODEL_QUANTIFIED";
  provenance_class: string;
}

export interface ScenarioCResponse {
  case_id: string;
  reader_role: string;
  cutoff_utc: string;
  cutoff_phase:
    | "PRE_ADVISORY_BASELINE"
    | "LANDFALL_48H"
    | "POST_LANDFALL"
    | "RETROSPECTIVE_POST_TROUGH";
  selected_mode: ScenarioCMode;
  selected_realization: ScenarioCRealization;
  advisories_visible: Array<{
    dataset_id: string;
    advisory_number: number;
    issued_utc: string;
    max_sustained_winds_mph: number;
    min_central_pressure_mb: number;
    mentions_storm_surge: boolean;
    mentions_flooding_rainfall: boolean;
    provenance_class: string;
  }>;
  eia_padd3_trough_visible: boolean;
  eia_padd3_summary: {
    observed_values: {
      provenance_class: string;
      padd3_util_pre_pct: number | null;
      padd3_util_trough_pct: number | null;
      trough_week_ending_date: string | null;
      latest_visible_util_pct: number;
      latest_visible_week_ending_date: string;
    };
    derived_metrics: {
      provenance_class: string;
      padd3_util_drop_rel_pct: number;
      padd3_crude_drop_rel_pct: number;
    } | null;
  } | null;
  pymc_posterior_summary: {
    curtailment_mean: number;
    curtailment_p05: number;
    curtailment_p50: number;
    curtailment_p95: number;
    rainfall_flood_contribution_mean: number;
    local_wind_contribution_mean: number;
    surge_contribution_mean: number;
    rainfall_dominates_local_wind: boolean;
    provenance_class: string;
  } | null;
  realization_kpis: {
    effective_crude_charge_bbl_per_day: number;
    expected_ulsd_otif_pct: number;
    expected_all_product_otif_pct: number;
    expected_ulsd_customer_penalty_usd: number;
    expected_all_product_customer_penalty_usd: number;
    total_margin_at_risk_usd: number;
    provenance_class: string;
  };
  uc4_mode_swing: {
    recommended_mode: ScenarioCMode;
    selected_mode_run: ScenarioCModeRun;
    margin_uplift_vs_balanced_usd_per_day: number;
    modes: Record<ScenarioCMode, ScenarioCModeRun>;
  } | null;
  policy_classification: {
    authority_class: string;
    policy_result: string;
    tier: number;
    required_approver_role: string | null;
  } | null;
  provenance_class: string;
}

export interface EvidenceTimestamps {
  authored_at: string;
  effective_from?: string;
  recorded_at: string;
  published_at: string;
  delivered_at: string;
  ingested_at: string;
}

export interface EvidenceItemSummary {
  artifact_id: string;
  title: string;
  artifact_family: string;
  artifact_type: string;
  file_format: string;
  media_type: string;
  locator_kind: string;
  scenario_id: string;
  batch_key: string;
  author_role: string;
  author_name: string;
  r2_uri: string;
  access_tier: "observable";
  sensitivity: "EXECUTIVE_COMMERCIAL" | "OPERATIONAL_OBSERVABLE";
  value_provenance_classes: string[];
  timestamps: EvidenceTimestamps;
  decision_ids: string[];
  has_plotly_chart: boolean;
}

export interface EvidenceListResponse {
  provenance_class: string;
  catalog_digest_sha256: string;
  reader_role: string;
  requested_cutoff_utc: string;
  effective_cutoff_utc: string;
  clamped_by_logical_clock: boolean;
  total_catalog_count: number;
  admitted_count: number;
  filtered_count: number;
  hidden_tier_count: number;
  hidden_leaks: number;
  plotly_report_count: number;
  format_counts: Record<string, number>;
  scenario_counts: Record<string, number>;
  available_scenarios: string[];
  available_formats: string[];
  items: EvidenceItemSummary[];
}

export interface EvidenceChartSpec {
  chart_title: string;
  x: string[];
  y: number[];
  y_title?: string;
  series_name?: string;
}

export interface EvidencePreviewResponse extends EvidenceItemSummary {
  provenance_class: string;
  author_dept: string;
  effective_cutoff_utc: string;
  clamped_by_logical_clock: boolean;
  reader_role: string;
  entity_refs: string[];
  structured_facts: Record<string, unknown>;
  table_rows: Array<Record<string, unknown>>;
  stale_or_disputed_note: string | null;
  chart_spec: EvidenceChartSpec | null;
  sandbox_html: string;
  hidden_leaks: number;
}

interface BackcastCase {
  case_id: string;
  branch_id: string;
  input_digest: string;
  margin_usd_per_day: number;
  setpoints: Record<string, number>;
}

interface PhysicsScreen {
  closed_loop_feasible: boolean;
  violations: string[];
  chevron_rvp_psi: number;
}

export interface Backcast {
  provenance_class: "ESTIMATED";
  difference_provenance_class: "DERIVED";
  realized_margin_basis: "SCENARIO_ASSUMPTION";
  design_basis_sha256: string;
  quote_basis: { case_id: string; dispatch_input_digest: string; sha256: string };
  cut_balance: Record<"orig_plan" | "recal_plan" | "candidate", Record<string, {
    available_bpd: number; required_bpd: number; shortfall_bpd: number; covered: boolean;
  }>>;
  comparison_status: "MODEL_COMPARISON" | "INCOMPARABLE";
  comparison_issues: string[];
  pi_orig_plan_usd_per_day: number;
  pi_recal_plan_usd_per_day: number;
  pi_common_alt_usd_per_day: number | null;
  pi_feasible_alt_usd_per_day: null;
  pi_actual_usd_per_day: null;
  assumed_outcome_usd_per_day: number;
  delta_pi_total_usd_per_day: number;
  lp_calibration_effect_usd_per_day: number;
  decision_time_opportunity_usd_per_day: null;
  operating_difference_usd_per_day: number | null;
  quote_effect_usd_per_day: number;
  unattributed_after_calibration_usd_per_day: number | null;
  execution_and_exogenous_residual_usd_per_day: number | null;
  identity_residual_usd_per_day: number | null;
  po12b_nonzero_calibration_proven: boolean;
  cases: Record<"orig_plan" | "recal_plan" | "candidate", BackcastCase>;
  orig_closed_loop: PhysicsScreen;
  recal_closed_loop: PhysicsScreen;
  candidate_closed_loop: PhysicsScreen;
  rate_changes: Array<{
    rate: string; reference: number; candidate: number; flow: string; quantity: number;
    sign: 1 | -1; unit: "USD/t" | "USD/bbl";
  }>;
  issued_price_comparison: {
    ulsd_bpd: number; quote_effect_usd_per_day: number;
    reference_input_digest: string; quote_input_digest: string;
  };
}
