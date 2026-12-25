// Contract types for the PPC core app prototype.
//
// Shapes follow specification #257 and ADR-0092 through ADR-0098. They are
// mocks, written before WM2-01 (#264) landed the canonical schemas in
// schemas/v2/, and no test validates them against those schemas yet. Field
// names that differ are listed in section 7 of the design brief
// (apps/web/docs/ppc-core-app-design-brief.md). Views import these types and never the
// fixture files. PrototypeApp.tsx reads data only through the ports in
// adapters.ts and hands the results to the views as props.

export type ProvenanceClass =
  | "OBSERVED"
  | "DERIVED"
  | "ESTIMATED"
  | "SYNTHETIC"
  | "SCENARIO_ASSUMPTION";

/** Strict `YYYY-MM-DDTHH:MM:SS.ffffffZ`. Validate with clock.parseUtcZ. */
export type UtcZ = string;

/** Access Grant scopes used by the mock policy. The vocabulary is a prototype assumption until WM2-02. */
export type GrantScope =
  | "plant_physics"
  | "ot_telemetry"
  | "engineering_config"
  | "commercial_crm"
  | "supply_chain_logistics"
  | "maintenance_tar"
  | "workforce_authority"
  | "finance_gl"
  | "access_grants"
  | "lab_quality"
  | "platform_operations"
  | "identity_crosswalk"
  | "branch_control"
  // Action scopes. A role may approve an action only while it holds an active ALLOW grant for the scope.
  | "approve_tier_1_physical"
  | "approve_tier_2_physical"
  | "approve_tier_2_commercial";

export type SourceSystem =
  | "ot_historian"
  | "refinery_lims"
  | "commercial_ctrm"
  | "logistics_mysql"
  | "edi_engineering"
  | "erpnext"
  | "twenty_crm"
  | "tar_p6"
  | "cmms"
  | "finance_gl"
  | "access_grants"
  | "ppc_core";

export type DataSplit = "development" | "validation" | "r25_holdout" | "live_branch";

/**
 * Six of the seven event and query clocks from #257. The seventh, `cutoff_utc`, belongs to the
 * query and sits on ContextBinding. Only three are required on every mock record.
 */
export interface EventClocks {
  effective_at_utc: UtcZ;
  observed_at_utc?: UtcZ;
  recorded_at_utc: UtcZ;
  published_at_utc?: UtcZ;
  delivered_at_utc?: UtcZ;
  ingested_at_utc: UtcZ;
}

export interface RecordLink {
  rel: string;
  to: string;
}

/** A record as the fixture stores it. Only mockServer.ts may read this shape. */
export interface Envelope {
  record_id: string;
  record_type: string;
  grant_scope: GrantScope;
  branch_id: string;
  split: DataSplit;
  provenance_class: ProvenanceClass;
  source_system: SourceSystem;
  clocks: EventClocks;
  payload: Record<string, unknown>;
  links: RecordLink[];
}

/** A record after the server admitted it for one bound context. */
export interface AdmittedRecord {
  record_id: string;
  record_type: string;
  grant_scope: GrantScope;
  branch_id: string;
  provenance_class: ProvenanceClass;
  source_system: SourceSystem;
  clocks: EventClocks;
  payload: Record<string, unknown>;
  /** Links whose target the reader may also see. The server drops every other link. */
  links: RecordLink[];
  /** Values the server derives at the bound cutoff, such as a proposal status. */
  computed: Record<string, string | number | boolean | null>;
}

/** The nondisclosing result. It carries no other key, by contract. */
export interface Unresolved {
  status: "UNRESOLVED";
}

export interface Resolved<T> {
  status: "RESOLVED";
  value: T;
}

export type Lookup<T> = Resolved<T> | Unresolved;

export const UNRESOLVED: Unresolved = Object.freeze({ status: "UNRESOLVED" });

/**
 * A fact that one record restates from other records. The server returns it only when every
 * basis record is admitted for the reader. In a list it is then omitted, with no count. In a
 * fixed slot it becomes the UNRESOLVED object.
 */
export interface QuotedFact {
  basis: string[];
  statement?: string;
  value?: string | number;
  [key: string]: unknown;
}

export function isQuotedFact(value: unknown): value is QuotedFact {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return false;
  const basis = (value as { basis?: unknown }).basis;
  return Array.isArray(basis) && basis.every((b) => typeof b === "string");
}

export function isUnresolved(value: unknown): value is Unresolved {
  return value !== null && typeof value === "object" && (value as { status?: unknown }).status === "UNRESOLVED" && Object.keys(value as object).length === 1;
}

/**
 * True when two actor identifiers name one actor. Letter case and outer spaces do not count.
 * Same rule as same_actor in integration/v2/contracts.py (schemas/v2/common.schema.json, actor_id).
 */
export function sameActor(first: unknown, second: unknown): boolean {
  if (typeof first !== "string" || typeof second !== "string") return first === second;
  return first.trim().toLowerCase() === second.trim().toLowerCase();
}

export interface Persona {
  actor_id: string;
  role: string;
  assignment_id: string;
  is_human: boolean;
  note: string;
}

export interface BranchInfo {
  branch_id: string;
  parent_branch_id: string | null;
  fork_at_utc: UtcZ | null;
  head_utc: UtcZ;
  kind: "BASELINE" | "LIVE_FORWARD" | "SCENARIO" | "WHAT_IF_DRAFT";
  fidelity_tier: "R" | "C" | "D";
  label: string;
}

export interface CutoffChoice {
  cutoff_utc: UtcZ;
  /** "World checkpoint", "Branch head" or null. A label never describes what a record holds. */
  label: string | null;
}

export interface ContextRequest {
  site_id: string;
  branch_id: string;
  actor_id: string;
  requested_cutoff_utc: UtcZ;
}

/**
 * The context the server bound for this session. It is frozen. The server never reads it back:
 * every later call binds again from the actor id, the branch id and the cutoff.
 */
export interface ContextBinding {
  site_id: string;
  site_label: string;
  branch: BranchInfo;
  persona: Persona;
  requested_cutoff_utc: UtcZ;
  cutoff_utc: UtcZ;
  cutoff_clamped: boolean;
  logical_now_utc: UtcZ;
  at_branch_head: boolean;
  include_r25_holdout: false;
  bundle_version: string;
  semantic_release: string;
  fixture_provenance: "SYNTHETIC";
  available_branches: BranchInfo[];
  cutoff_choices: CutoffChoice[];
  personas: Persona[];
}

export type QuestionKey = "event" | "what_changed" | "at_risk" | "why" | "what_to_do" | "learn";

/**
 * ANSWERED: a record the reader may see answers the question. UNRESOLVED: nothing the reader may
 * see bears on it. UNKNOWN: the reader may see the evidence and it cannot answer yet.
 * RELATED_RECORDS: links connect the records, which shows relation and establishes no cause.
 * OPTIONS_ONLY: ranked Options exist and no Instruction does. EXECUTION_BLOCKED: a person approved
 * a proposal for an Option, the write-back is blocked, and no Instruction exists.
 */
export type QuestionState = "ANSWERED" | "UNRESOLVED" | "UNKNOWN" | "RELATED_RECORDS" | "OPTIONS_ONLY" | "EXECUTION_BLOCKED";

export interface QuestionStatus {
  key: QuestionKey;
  label: string;
  state: QuestionState;
  answered_in: string;
}

export interface ChainStage {
  stage: 1 | 2 | 3 | 4 | 5;
  title: string;
  /** The wording of the task brief for this stage. `null` where that brief names no such stage. */
  brief_name: string | null;
  engine: string;
  records: Lookup<AdmittedRecord[]>;
}

export interface BranchComparisonRow {
  kpi: string;
  unit: string;
  left: Lookup<{ value: number; provenance_class: ProvenanceClass }>;
  right: Lookup<{ value: number; provenance_class: ProvenanceClass }>;
}

export interface BranchComparison {
  left_branch_id: string;
  right_branch_id: string;
  /** Each side is read at its own bound cutoff. A side whose branch head is earlier is read at that head. */
  left_cutoff_utc: UtcZ;
  right_cutoff_utc: UtcZ;
  /** Only rows with at least one side the reader may see. A row with both sides hidden is absent. */
  rows: BranchComparisonRow[];
}

export interface Snapshot {
  context: ContextBinding;
  questions: QuestionStatus[];
  chain: ChainStage[];
  records: AdmittedRecord[];
}

export type DecisionOutcome =
  | { ok: true; created_record_ids: string[] }
  | { ok: false; code: DecisionDenialCode; message: string };

export type DecisionDenialCode =
  | "NOT_AT_BRANCH_HEAD"
  | "UNRESOLVED"
  | "PROHIBITED"
  | "SELF_APPROVAL"
  | "WRONG_ROLE"
  | "NOT_HUMAN"
  | "EXPIRED"
  | "ALREADY_DECIDED"
  | "NOT_STEWARD"
  | "ESCALATION_REQUIRED"
  | "ACTION_GRANT_MISSING"
  | "CONFLICTING_ACCEPTED_ASSERTION";

export interface SiblingTarget {
  key: string;
  label: string;
  owns: string;
  base_url: string | null;
  path_template: string;
  carries_context: boolean;
  status: "LIVE_ADDRESS_KNOWN" | "NOT_ESTABLISHED";
}

export interface DeepLink {
  target: SiblingTarget;
  /** Null when the target address is not established. */
  href: string | null;
  path: string;
  carried: Array<{ name: string; value: string }>;
}

/** Thrown by the context binding when the actor or the branch is not one the server knows. */
export class ContextUnresolvedError extends Error {
  constructor() {
    super("UNRESOLVED");
    this.name = "ContextUnresolvedError";
  }
}
