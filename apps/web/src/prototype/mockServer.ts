// The mock server boundary for the prototype.
//
// This module stands in for the PPC API. It is the only code that reads raw
// fixture envelopes. It applies the rules that the real server must apply
// before any byte reaches the browser:
//
//   1. The context is bound here. An unknown actor, branch or site is refused; there is no
//      fallback. A request can lower the cutoff and never raise it past the branch head.
//      Every exported function binds again from the actor id, the branch id and the requested
//      cutoff, so a binding object that a caller changed has no effect.
//   2. A record is visible when clocks.ingested_at_utc <= cutoff_utc (#257 section 2).
//   3. Access Grants default to deny, and an active DENY beats an active ALLOW (ADR-0093).
//   4. r25_holdout records are excluded. This mock has no flag that includes them.
//   5. A branch sees its own records and each ancestor's records up to the fork instant.
//   6. A record that fails any rule is absent. A link to it is dropped. A fixed
//      slot that has nothing to show returns { status: "UNRESOLVED" } and no other key.
//   7. A quoted fact (an object with `basis: [record ids]`) is returned only when every basis
//      record is admitted. In a list it is omitted with no count. In a fixed slot it becomes
//      the UNRESOLVED object. One exemption: IDENTITY_STEWARD sees the canonical identifier in
//      a Crosswalk Assertion, and no other field of the record it names (ADR-0101, decision 7).
//   8. No response carries a counter that grows with records the reader may not see.

import { compareUtcZ, isAtOrBefore, parseUtcZ } from "./clock";
import {
  ContextUnresolvedError,
  UNRESOLVED,
  isQuotedFact,
  isUnresolved,
  sameActor,
  type AdmittedRecord,
  type BranchComparison,
  type BranchComparisonRow,
  type BranchInfo,
  type ChainStage,
  type ContextBinding,
  type ContextRequest,
  type DecisionDenialCode,
  type DecisionOutcome,
  type Envelope,
  type GrantScope,
  type Lookup,
  type QuestionState,
  type QuestionStatus,
  type Snapshot,
  type UtcZ,
} from "./contracts";
import type { GrantRecord, WorldFixture } from "./fixtures/buildWorldFixture";

// The record types under each stage cover the chain in the design brief.
const STAGE_OF_TYPE: Record<string, ChainStage["stage"]> = {
  event: 1, cmms_confirmation: 1, ot_observation: 1, operational_permit: 1,
  asset_availability: 2,
  lp_run: 3, schedule_revision: 3, movement: 3, lot: 3, assay: 3, release_authorization: 3,
  atp_refresh: 4, margin_at_risk: 4, sales_order: 4, delivery_note: 4, sales_invoice: 4,
  option: 5, instruction: 5,
};

// Titles follow ADR-0098. `brief_name` is the task brief's wording, shown as a subtitle (ADR-0101, decision 5).
const STAGES: Array<Omit<ChainStage, "records">> = [
  { stage: 1, title: "Event", brief_name: "Equipment and OT event", engine: "TAR/P6 and CMMS, over the outbox and NATS" },
  { stage: 2, title: "Asset availability and exposure", brief_name: null, engine: "Asset Availability update, POTENTIAL_EXPOSURE projection" },
  { stage: 3, title: "Re-schedule, movements and lots", brief_name: "Schedule, movement and tank lot", engine: "Pyomo and HiGHS LP, OR-Tools CP-SAT" },
  { stage: 4, title: "Commercial records and margin", brief_name: "ERPNext commercial records and margin impact", engine: "Available-to-Promise and Margin-at-Risk; ERPNext records" },
  { stage: 5, title: "Options, then Instructions", brief_name: "Option vs Instruction", engine: "Ranked Commercial Options, separate from Instructions" },
];

// A subset of schemas/policy_thresholds.yaml, policy_version 1.0.0 (ADR-0056 G3-b): only the
// actions, limits and required estimates this mock uses. The mock does not run policy/engine.py.
const ACTION_POLICY: Record<string, { tier: 1 | 2; scope: GrantScope }> = {
  in_refinery_tank_transfer: { tier: 1, scope: "approve_tier_1_physical" },
  cdu_vdu_cut_point_shift: { tier: 1, scope: "approve_tier_1_physical" },
  delivery_reschedule: { tier: 2, scope: "approve_tier_2_commercial" },
  spot_purchase_or_sale: { tier: 2, scope: "approve_tier_2_commercial" },
};
const TIER_1_LIMITS = { max_margin_effect_usd: 250_000, max_transfer_volume_bbl_60f: 25_000, max_cut_point_shift_c: 5 };
const TIER_2_LIMITS = { max_margin_effect_usd: 1_000_000, max_volume_bbl_60f: 50_000, max_notional_usd: 5_000_000, max_delivery_reschedule_hours: 72 };
const PROHIBITED_ACTIONS = new Set([
  "release_lot_from_quality_hold", "override_lims_assay", "override_physical_bound_or_envelope", "write_ot_setpoint_interlock_or_alarm_limit",
]);
/** Source systems at OT levels 0 to 2. Nothing writes to them. */
const OT_SYSTEMS = new Set(["ot_historian"]);

/** A steward decision, stamped like every other decision with the branch and its logical clock. */
interface CrosswalkDecision {
  status: "ACCEPTED" | "REJECTED";
  steward_actor_id: string;
  decided_at_utc: UtcZ;
}

export interface MockState {
  /** Records created by decisions made in this session. */
  overlay: Envelope[];
  /** Steward decisions on Crosswalk Assertions made in this session: branch id, then assertion id. */
  crosswalkDecisions: Record<string, Record<string, CrosswalkDecision>>;
}

export function createMockState(): MockState {
  return { overlay: [], crosswalkDecisions: {} };
}

function findBranch(world: WorldFixture, branchId: string): BranchInfo | undefined {
  return world.branches.find((b) => b.branch_id === branchId);
}

function deepFreeze<T>(value: T): T {
  if (value !== null && typeof value === "object" && !Object.isFrozen(value)) {
    Object.values(value).forEach(deepFreeze);
    Object.freeze(value);
  }
  return value;
}

/**
 * Binds the session context. An actor, branch or site the server does not know is refused with
 * ContextUnresolvedError. The effective cutoff never passes the branch head.
 */
export function bindContext(world: WorldFixture, request: ContextRequest): ContextBinding {
  const branch = findBranch(world, request.branch_id);
  const persona = world.personas.find((p) => sameActor(p.actor_id, request.actor_id));
  if (!branch || !persona || request.site_id !== world.site.site_id) throw new ContextUnresolvedError();
  parseUtcZ(request.requested_cutoff_utc);
  const clamped = compareUtcZ(request.requested_cutoff_utc, branch.head_utc) > 0;
  const cutoff = clamped ? branch.head_utc : request.requested_cutoff_utc;
  // The binding holds copies, so freezing it leaves the world fixture as it was.
  return deepFreeze<ContextBinding>({
    site_id: world.site.site_id,
    site_label: world.site.label,
    branch: { ...branch },
    persona: { ...persona },
    requested_cutoff_utc: request.requested_cutoff_utc,
    cutoff_utc: cutoff,
    cutoff_clamped: clamped,
    logical_now_utc: branch.head_utc,
    at_branch_head: cutoff === branch.head_utc,
    include_r25_holdout: false,
    bundle_version: world.bundle.bundle_version,
    semantic_release: world.bundle.semantic_release,
    fixture_provenance: "SYNTHETIC",
    available_branches: world.branches.map((b) => ({ ...b })),
    cutoff_choices: (world.cutoff_choices[branch.branch_id] ?? []).map((c) => ({ ...c })),
    personas: world.personas.map((p) => ({ ...p })),
  });
}

/**
 * The server keeps no trust in a binding it handed out. It reads three request values from it
 * and binds again, so `at_branch_head`, the role and the bound cutoff are always its own.
 */
function rebind(world: WorldFixture, context: ContextBinding): ContextBinding {
  return bindContext(world, {
    site_id: String(context?.site_id),
    branch_id: String(context?.branch?.branch_id),
    actor_id: String(context?.persona?.actor_id),
    requested_cutoff_utc: String(context?.requested_cutoff_utc),
  });
}

function grantActive(grant: GrantRecord, cutoff: UtcZ): boolean {
  if (!isAtOrBefore(grant.recorded_at_utc, cutoff)) return false;
  if (!isAtOrBefore(grant.valid_from_utc, cutoff)) return false;
  // Half-open interval: the grant no longer applies at valid_until_utc itself.
  if (grant.valid_until_utc !== null && compareUtcZ(cutoff, grant.valid_until_utc) >= 0) return false;
  // A revocation applies from its own instant forward and is not retroactive.
  if (grant.revoked_at_utc !== null && compareUtcZ(cutoff, grant.revoked_at_utc) >= 0) return false;
  return true;
}

/** Default deny. An active DENY beats any active ALLOW. */
export function scopeAllowed(world: WorldFixture, role: string, scope: GrantScope, cutoff: UtcZ): boolean {
  const active = world.grants.filter((g) => g.role === role && g.scope === scope && grantActive(g, cutoff));
  if (active.some((g) => g.effect === "DENY")) return false;
  return active.some((g) => g.effect === "ALLOW");
}

interface LineageEntry {
  branch_id: string;
  /** Records of this branch are inherited up to this instant. Null for the branch itself. */
  until: UtcZ | null;
}

/** The branch and its ancestors. An ancestor's history is inherited up to the earliest fork on the way to it. */
function lineage(world: WorldFixture, branch: BranchInfo): LineageEntry[] {
  const out: LineageEntry[] = [{ branch_id: branch.branch_id, until: null }];
  let current = branch;
  let limit: UtcZ | null = null;
  while (current.parent_branch_id !== null && current.fork_at_utc !== null) {
    limit = limit === null || compareUtcZ(current.fork_at_utc, limit) < 0 ? current.fork_at_utc : limit;
    const parent = findBranch(world, current.parent_branch_id);
    if (!parent || out.some((e) => e.branch_id === parent.branch_id)) break;
    out.push({ branch_id: parent.branch_id, until: limit });
    current = parent;
  }
  return out;
}

function inLineage(line: LineageEntry[], branchId: string, at: UtcZ): boolean {
  const entry = line.find((e) => e.branch_id === branchId);
  return entry !== undefined && (entry.until === null || isAtOrBefore(at, entry.until));
}

/** Rules 2, 4 and 5 from the header: not r25_holdout, on this branch or inherited, ingested at or before the cutoff. */
function onBranchAtCutoff(record: Envelope, line: LineageEntry[], ctx: ContextBinding): boolean {
  if (record.split === "r25_holdout") return false;
  if (!inLineage(line, record.branch_id, record.clocks.ingested_at_utc)) return false;
  return isAtOrBefore(record.clocks.ingested_at_utc, ctx.cutoff_utc);
}

function admits(world: WorldFixture, record: Envelope, ctx: ContextBinding): boolean {
  return scopeAllowed(world, ctx.persona.role, record.grant_scope, ctx.cutoff_utc);
}

/** Every record the server holds on this branch at the cutoff, before the Access Grant check. Server use only. */
function serverView(world: WorldFixture, state: MockState, ctx: ContextBinding): Envelope[] {
  const line = lineage(world, ctx.branch);
  return [...world.records, ...state.overlay].filter((r) => onBranchAtCutoff(r, line, ctx));
}

/** Rule 7 from the header. `admitted` holds the ids the reader may see. */
function filterQuoted(value: unknown, admitted: Set<string>): unknown {
  const hidden = (item: unknown) => isQuotedFact(item) && !item.basis.every((id) => admitted.has(id));
  if (Array.isArray(value)) return value.filter((item) => !hidden(item)).map((item) => filterQuoted(item, admitted));
  if (value !== null && typeof value === "object") {
    return Object.fromEntries(Object.entries(value).map(([key, child]) => [key, hidden(child) ? UNRESOLVED : filterQuoted(child, admitted)]));
  }
  return value;
}

function linkTo(record: Envelope, rel: string): string | undefined {
  return record.links.find((l) => l.rel === rel)?.to;
}

/** PROHIBITED by class, by action type, by an OT target, or by an OT write-back system. Such a proposal has no approval path. */
function isProhibited(world: WorldFixture, proposal: Envelope): boolean {
  const p = proposal.payload;
  if (p.authority_class === "PROHIBITED" || PROHIBITED_ACTIONS.has(String(p.action_type))) return true;
  if (((p.writeback_targets as string[] | undefined) ?? []).some((target) => OT_SYSTEMS.has(target))) return true;
  return proposal.links.some((l) => l.rel === "TARGETS" && world.records.some((r) => r.record_id === l.to && (OT_SYSTEMS.has(r.source_system) || r.grant_scope === "ot_telemetry")));
}

function proposalStatus(world: WorldFixture, proposal: Envelope, visible: Envelope[], cutoff: UtcZ): string {
  const { authorization } = decisionRecords(visible, proposal.record_id);
  if (authorization) return String(authorization.payload.decision);
  if (isProhibited(world, proposal)) return "DENIED";
  if (compareUtcZ(String(proposal.payload.expires_at_utc), cutoff) <= 0) return "EXPIRED";
  return "RECOMMENDED";
}

/**
 * ADR-0056 G3-b: a missing required estimate counts as over the limit, and anything over a tier
 * limit escalates. A proposal that escalates cannot be approved at the tier it names.
 */
function policyCheck(proposal: Envelope): "WITHIN_TIER" | "ESCALATION_REQUIRED" {
  const p = proposal.payload;
  const action = ACTION_POLICY[String(p.action_type)];
  const within = (value: unknown, limit: number) => typeof value === "number" && Math.abs(value) <= limit;
  if (!action || action.tier !== p.approval_tier) return "ESCALATION_REQUIRED";
  const quantity = p.quantity;
  let ok: boolean;
  if (action.tier === 1) {
    ok = within(p.estimated_margin_effect_usd, TIER_1_LIMITS.max_margin_effect_usd)
      && (p.action_type === "in_refinery_tank_transfer" ? p.unit === "bbl" && within(quantity, TIER_1_LIMITS.max_transfer_volume_bbl_60f) : true)
      && (p.action_type === "cdu_vdu_cut_point_shift" ? p.unit === "degC" && within(quantity, TIER_1_LIMITS.max_cut_point_shift_c) : true);
  } else {
    ok = within(p.estimated_margin_effect_usd, TIER_2_LIMITS.max_margin_effect_usd)
      && (p.unit === "bbl" ? within(quantity, TIER_2_LIMITS.max_volume_bbl_60f) : true)
      && (p.action_type === "spot_purchase_or_sale" ? p.unit === "bbl" && within(p.estimated_notional_usd, TIER_2_LIMITS.max_notional_usd) : true)
      && (p.action_type === "delivery_reschedule" ? within(p.delivery_reschedule_hours, TIER_2_LIMITS.max_delivery_reschedule_hours) : true);
  }
  return ok ? "WITHIN_TIER" : "ESCALATION_REQUIRED";
}

/**
 * The action grant a proposal names is in force when it is an ALLOW grant for the approver role and
 * the action's scope, active at the cutoff, and no DENY for that role and scope is active.
 */
function actionGrantInForce(world: WorldFixture, proposal: Envelope, grantId: string, cutoff: UtcZ): boolean {
  const action = ACTION_POLICY[String(proposal.payload.action_type)];
  const role = String(proposal.payload.approver_role);
  const grant = world.grants.find((g) => g.grant_id === grantId);
  if (!action || !grant) return false;
  return grant.effect === "ALLOW" && grant.role === role && grant.scope === action.scope && grantActive(grant, cutoff) && scopeAllowed(world, role, action.scope, cutoff);
}

/** A lot is released only by a Release Authorization that names it with a RELEASES link, and only when the lot itself is in `records`. */
function isReleased(records: Envelope[], lotId: string): boolean {
  if (!records.some((r) => r.record_id === lotId)) return false;
  return records.some((r) => r.record_type === "release_authorization" && r.links.some((l) => l.rel === "RELEASES" && l.to === lotId));
}

type AuthorityCheck = "NOT_REQUIRED" | "PRESENT" | "NOT_ISSUED" | "UNRESOLVED";

/** The three checks as this reader may know them. Each one uses only records the reader may see. */
function authorityChecks(world: WorldFixture, proposal: Envelope, admitted: Envelope[], ctx: ContextBinding) {
  // The scope test comes before the lookup, so a role that may not read the owning domain
  // cannot tell a present authorization from an absent one.
  const check = (requiredId: string | undefined, scope: GrantScope, present: (id: string) => boolean): AuthorityCheck => {
    if (!requiredId) return "NOT_REQUIRED";
    if (!scopeAllowed(world, ctx.persona.role, scope, ctx.cutoff_utc)) return "UNRESOLVED";
    return present(requiredId) ? "PRESENT" : "NOT_ISSUED";
  };
  const seen = (id: string) => admitted.some((r) => r.record_id === id);
  const lotId = linkTo(proposal, "NEEDS_RELEASE_AUTHORIZATION_FOR");
  return {
    access_grant_check: check(linkTo(proposal, "CHECKS_ACCESS_GRANT"), "access_grants", (id) => seen(id) && actionGrantInForce(world, proposal, id, ctx.cutoff_utc)),
    // A reader who may not see the lot learns nothing about its release.
    release_authorization_check: lotId && !seen(lotId) ? "UNRESOLVED" as const : check(lotId, "lab_quality", (id) => isReleased(admitted, id)),
    operational_permit_check: check(linkTo(proposal, "CHECKS_OPERATIONAL_PERMIT"), "maintenance_tar", seen),
  };
}

interface Lineaged {
  line: LineageEntry[];
  ctx: ContextBinding;
}

/** The steward decision that applies to an assertion in this view: the branch's own, or one inherited from an ancestor before the fork. */
function crosswalkDecisionFor(state: MockState, view: Lineaged, assertionId: string): CrosswalkDecision | undefined {
  for (const entry of view.line) {
    const decided = state.crosswalkDecisions[entry.branch_id]?.[assertionId];
    if (!decided || !isAtOrBefore(decided.decided_at_utc, view.ctx.cutoff_utc)) continue;
    if (entry.until === null || isAtOrBefore(decided.decided_at_utc, entry.until)) return decided;
  }
  return undefined;
}

function assertionStatus(state: MockState, view: Lineaged, assertion: Envelope): string {
  return crosswalkDecisionFor(state, view, assertion.record_id)?.status ?? String(assertion.payload.status);
}

/** Assertions compete when they map one native identifier of one source namespace. */
function sourceKey(assertion: Envelope): string {
  const p = assertion.payload;
  return [p.source_system, p.source_namespace, p.native_id].map(String).join("|");
}

/** OPEN until exactly one competing assertion is ACCEPTED and every other one is REJECTED or SUPERSEDED. Null when nothing competes. */
function conflictState(state: MockState, view: Lineaged, assertion: Envelope, assertions: Envelope[]): "OPEN" | "RESOLVED" | null {
  const group = assertions.filter((a) => sourceKey(a) === sourceKey(assertion));
  if (group.length < 2) return null;
  const statuses = group.map((a) => assertionStatus(state, view, a));
  const accepted = statuses.filter((s) => s === "ACCEPTED").length;
  return accepted === 1 && statuses.every((s) => s === "ACCEPTED" || s === "REJECTED" || s === "SUPERSEDED") ? "RESOLVED" : "OPEN";
}

function toAdmitted(world: WorldFixture, state: MockState, record: Envelope, admitted: Envelope[], admittedIds: Set<string>, visible: Envelope[], view: Lineaged): AdmittedRecord {
  const { ctx } = view;
  const computed: AdmittedRecord["computed"] = {};
  let payload = filterQuoted(record.payload, admittedIds) as Record<string, unknown>;
  if (record.record_type === "action_proposal") {
    computed.status = proposalStatus(world, record, visible, ctx.cutoff_utc);
    computed.policy_check = isProhibited(world, record) ? "PROHIBITED" : policyCheck(record);
    Object.assign(computed, authorityChecks(world, record, admitted, ctx), executionStates(admitted, record.record_id));
  }
  if (record.record_type === "crosswalk_assertion") {
    // A decision shows on the branch where the steward made it and on branches forked after it,
    // and only at a cutoff at or after it. A past view still shows what was known then.
    const decided = crosswalkDecisionFor(state, view, record.record_id);
    if (decided) payload = { ...payload, status: decided.status, steward_ref: decided.steward_actor_id, decision_ref: "Decided in this prototype session" };
    // The group is counted over assertions this reader may see, so the state tells them nothing new.
    computed.conflict_state = conflictState(state, view, record, admitted.filter((r) => r.record_type === "crosswalk_assertion"));
    // ADR-0101, decision 7: the steward sees the canonical identifier, and that field only.
    const raw = record.payload.canonical_ref;
    if (ctx.persona.role === "IDENTITY_STEWARD" && isUnresolved(payload.canonical_ref) && isQuotedFact(raw)) {
      payload = { ...payload, canonical_ref: { value: raw.value, basis: [] } };
    }
  }
  return {
    record_id: record.record_id,
    record_type: record.record_type,
    grant_scope: record.grant_scope,
    branch_id: record.branch_id,
    provenance_class: record.provenance_class,
    source_system: record.source_system,
    clocks: record.clocks,
    payload,
    links: record.links.filter((l) => admittedIds.has(l.to)),
    computed,
  };
}

/** The records that follow one proposal, joined by their links and never by how an id is spelled. */
function decisionRecords(records: Envelope[], proposalId: string) {
  const linked = (type: string, rel: string, to: string) => records.filter((r) => r.record_type === type && r.links.some((l) => l.rel === rel && l.to === to));
  const receipts = linked("action_receipt", "RECEIPT_FOR", proposalId);
  return {
    authorization: linked("action_authorization", "AUTHORIZES", proposalId)[0],
    receipt: receipts[0],
    steps: receipts.flatMap((receipt) => linked("writeback_step_receipt", "STEP_OF", receipt.record_id)),
    instruction: linked("instruction", "ISSUED_FROM", proposalId)[0],
  };
}

/**
 * Three states the screens keep apart: the human decision (computed.status), the execution
 * state and whether an Instruction exists. Each uses only records the reader may see.
 */
function executionStates(admitted: Envelope[], proposalId: string) {
  const { receipt, steps, instruction } = decisionRecords(admitted, proposalId);
  const codes = [...new Set(steps.map((s) => s.payload.blocked_reason_code).filter((c): c is string => typeof c === "string"))].sort();
  return {
    execution_state: receipt ? String(receipt.payload.execution_status) : "NOT_STARTED",
    instruction_state: instruction ? "ISSUED" : "NOT_ISSUED",
    blocked_reason_codes: codes.join(", "),
  };
}

/** True when links connect a record of one type to a record of the other. Connection shows relation. It does not establish a cause. */
function hasPath(records: AdmittedRecord[], fromType: string, toType: string): boolean {
  const neighbors = new Map<string, Set<string>>();
  const add = (a: string, b: string) => {
    if (!neighbors.has(a)) neighbors.set(a, new Set());
    neighbors.get(a)!.add(b);
  };
  for (const r of records) for (const l of r.links) { add(r.record_id, l.to); add(l.to, r.record_id); }
  const targets = new Set(records.filter((r) => r.record_type === toType).map((r) => r.record_id));
  const queue = records.filter((r) => r.record_type === fromType).map((r) => r.record_id);
  const seen = new Set(queue);
  while (queue.length > 0) {
    const current = queue.shift()!;
    if (targets.has(current)) return true;
    for (const next of neighbors.get(current) ?? []) if (!seen.has(next)) { seen.add(next); queue.push(next); }
  }
  return false;
}

/**
 * "What should PPC do" is ANSWERED only by an Instruction, and an Instruction exists only after an
 * executed receipt. Ranked Options alone, or an approval whose execution is blocked, are not an answer.
 */
function whatToDo(records: AdmittedRecord[]): QuestionStatus {
  const base = { key: "what_to_do" as const, label: "What should PPC do" };
  const options = new Set(records.filter((r) => r.record_type === "option").map((r) => r.record_id));
  if (options.size === 0) return { ...base, state: "UNRESOLVED", answered_in: "Mission Command, stage 5, and the Approvals queue" };
  const proposals = records.filter((r) => r.record_type === "action_proposal" && r.links.some((l) => l.rel === "PROPOSES" && options.has(l.to)));
  if (proposals.some((p) => p.computed.instruction_state === "ISSUED")) {
    return { ...base, state: "ANSWERED", answered_in: "An Instruction is issued. See Mission Command, Instructions issued." };
  }
  if (proposals.some((p) => p.computed.status === "APPROVED" && p.computed.execution_state === "BLOCKED")) {
    return { ...base, state: "EXECUTION_BLOCKED", answered_in: "A proposal is approved and its execution is blocked. No Instruction is issued. See the Approvals queue." };
  }
  return { ...base, state: "OPTIONS_ONLY", answered_in: "Ranked Options are advisory. No Instruction is issued. See Mission Command, stage 5, and the Approvals queue." };
}

function questions(world: WorldFixture, records: AdmittedRecord[], ctx: ContextBinding): QuestionStatus[] {
  const has = (...types: string[]) => records.some((r) => types.includes(r.record_type));
  const answered = (flag: boolean): QuestionState => (flag ? "ANSWERED" : "UNRESOLVED");
  // UNKNOWN means the reader may see outcome records and none exists at this cutoff.
  // UNRESOLVED means the reader may not see them. The two never share a rendering.
  const mayReadOutcome = scopeAllowed(world, ctx.persona.role, "finance_gl", ctx.cutoff_utc);
  const learn: QuestionState = has("outcome_review") ? "ANSWERED" : mayReadOutcome ? "UNKNOWN" : "UNRESOLVED";
  // The first line says an event occurred only to a reader who may see one.
  const eventLabel = has("event") ? "An event occurred" : "No event is visible to this role at this cutoff";
  return [
    { key: "event", label: eventLabel, state: answered(has("event")), answered_in: "Mission Command, stage 1" },
    { key: "what_changed", label: "What changed", state: answered(has("asset_availability", "schedule_revision", "movement")), answered_in: "Mission Command, stages 2 and 3" },
    { key: "at_risk", label: "What performance is at risk", state: answered(has("margin_at_risk", "atp_refresh")), answered_in: "Mission Command, stage 4" },
    // Links can show that records are related. They cannot show why the margin changed, so this
    // line is never ANSWERED from connectivity.
    {
      key: "why", label: "Why", state: hasPath(records, "event", "margin_at_risk") ? "RELATED_RECORDS" : "UNRESOLVED",
      answered_in: "Context Explorer shows the records related to an event and the margin. A relation is not a cause.",
    },
    whatToDo(records),
    { key: "learn", label: "What can PPC learn", state: learn, answered_in: "Backcasting app, opened with this branch and cutoff" },
  ];
}

function snapshotFor(world: WorldFixture, state: MockState, ctx: ContextBinding): Snapshot {
  const view: Lineaged = { line: lineage(world, ctx.branch), ctx };
  const visible = serverView(world, state, ctx);
  const admitted = visible.filter((r) => admits(world, r, ctx));
  const ids = new Set(admitted.map((r) => r.record_id));
  const records = admitted.map((r) => toAdmitted(world, state, r, admitted, ids, visible, view));
  const chain: ChainStage[] = STAGES.map((stage) => {
    const inStage = records.filter((r) => STAGE_OF_TYPE[r.record_type] === stage.stage);
    const lookup: Lookup<AdmittedRecord[]> = inStage.length > 0 ? { status: "RESOLVED", value: inStage } : UNRESOLVED;
    return { ...stage, records: lookup };
  });
  return { context: ctx, questions: questions(world, records, ctx), chain, records };
}

export function buildSnapshot(world: WorldFixture, state: MockState, context: ContextBinding): Snapshot {
  return snapshotFor(world, state, rebind(world, context));
}

/** One record by id. A denied id and an id that does not exist give the same answer. */
export function resolveRecord(snapshot: Snapshot, recordId: string): Lookup<AdmittedRecord> {
  const found = snapshot.records.find((r) => r.record_id === recordId);
  return found ? { status: "RESOLVED", value: found } : UNRESOLVED;
}

export function compareBranches(world: WorldFixture, state: MockState, context: ContextBinding, otherBranchId: string): Lookup<BranchComparison> {
  const ctx = rebind(world, context);
  const other = findBranch(world, otherBranchId);
  if (!other || !scopeAllowed(world, ctx.persona.role, "branch_control", ctx.cutoff_utc)) return UNRESOLVED;
  // The other side is bound like any context, so its cutoff never passes its own branch head.
  const otherCtx = bindContext(world, { site_id: ctx.site_id, branch_id: other.branch_id, actor_id: ctx.persona.actor_id, requested_cutoff_utc: ctx.cutoff_utc });
  const kpis = (snapshot: Snapshot, branchId: string) => snapshot.records.filter((r) => r.record_type === "branch_kpi" && r.branch_id === branchId);
  const left = kpis(snapshotFor(world, state, ctx), ctx.branch.branch_id);
  const right = kpis(snapshotFor(world, state, otherCtx), other.branch_id);
  // A row comes from a KPI record the reader may see on at least one side. A KPI that is hidden on
  // both sides gives no row, so the table never names something the reader may not see.
  const names = [...new Set([...left, ...right].map((r) => String(r.payload.kpi)))].sort();
  const cell = (rows: AdmittedRecord[], kpi: string): BranchComparisonRow["left"] => {
    const row = rows.find((r) => r.payload.kpi === kpi);
    return row ? { status: "RESOLVED", value: { value: Number(row.payload.value), provenance_class: row.provenance_class } } : UNRESOLVED;
  };
  const unit = (kpi: string) => String([...left, ...right].find((r) => r.payload.kpi === kpi)!.payload.unit);
  return {
    status: "RESOLVED",
    value: {
      left_branch_id: ctx.branch.branch_id,
      right_branch_id: other.branch_id,
      left_cutoff_utc: ctx.cutoff_utc,
      right_cutoff_utc: otherCtx.cutoff_utc,
      rows: names.map((kpi) => ({ kpi, unit: unit(kpi), left: cell(left, kpi), right: cell(right, kpi) })),
    },
  };
}

function overlayRecord(ctx: ContextBinding, base: Envelope, id: string, type: string, payload: Record<string, unknown>, links: Envelope["links"]): Envelope {
  // Decision records carry the branch's logical clock. The host clock is never read. A record id
  // comes from the proposal id, and no record carries a session counter (rule 8).
  const at = ctx.logical_now_utc;
  return {
    record_id: id, record_type: type, grant_scope: base.grant_scope, branch_id: ctx.branch.branch_id, split: "live_branch",
    provenance_class: "SYNTHETIC", source_system: "ppc_core",
    clocks: { effective_at_utc: at, recorded_at_utc: at, ingested_at_utc: at },
    payload, links,
  };
}

/** Approve or deny a proposal. Every rule is checked here, on the server side of the boundary. */
export function decideProposal(world: WorldFixture, state: MockState, context: ContextBinding, proposalId: string, decision: "APPROVED" | "DENIED"): DecisionOutcome {
  const ctx = rebind(world, context);
  const deny = (code: DecisionDenialCode, message: string): DecisionOutcome => ({ ok: false, code, message });
  const visible = serverView(world, state, ctx);
  const proposal = visible.find((r) => r.record_id === proposalId && r.record_type === "action_proposal");
  if (!proposal || !admits(world, proposal, ctx)) return deny("UNRESOLVED", "UNRESOLVED");
  if (!ctx.at_branch_head || ctx.branch.kind === "BASELINE") {
    return deny("NOT_AT_BRANCH_HEAD", "This view shows a past cutoff. Decisions are possible only at the branch head.");
  }
  const p = proposal.payload;
  if (isProhibited(world, proposal)) return deny("PROHIBITED", "PROHIBITED actions have no approval path. Writes to OT levels 0 to 2 are never allowed.");
  const status = proposalStatus(world, proposal, visible, ctx.cutoff_utc);
  if (status === "APPROVED" || status === "DENIED") return deny("ALREADY_DECIDED", `This proposal is already ${status}. That state is final.`);
  if (status === "EXPIRED") return deny("EXPIRED", "This proposal expired on the branch's logical clock. Expiry is final. A new proposal is needed.");
  if (ctx.persona.is_human !== true) return deny("NOT_HUMAN", "Only a person can approve.");
  if (sameActor(p.proposer_actor_id, ctx.persona.actor_id)) return deny("SELF_APPROVAL", "The proposer cannot approve the same proposal.");
  if (p.approver_role !== ctx.persona.role) return deny("WRONG_ROLE", `This proposal needs the role ${String(p.approver_role)}.`);
  // An action outside the tier, a missing estimate or a value over a limit escalates. That is
  // settled before the grant check, because an unlisted action has no action scope to check.
  if (decision === "APPROVED" && policyCheck(proposal) !== "WITHIN_TIER") {
    return deny("ESCALATION_REQUIRED", "A required estimate is missing or over the limit for this tier. The proposal escalates under a new decision id and cannot be approved here.");
  }
  const grantId = linkTo(proposal, "CHECKS_ACCESS_GRANT");
  if (!grantId || !visible.some((r) => r.record_id === grantId) || !actionGrantInForce(world, proposal, grantId, ctx.cutoff_utc)) {
    return deny("ACTION_GRANT_MISSING", "No Access Grant in force lets this role decide this action.");
  }

  const authId = `AUTH-${proposalId}`;
  const created: Envelope[] = [
    overlayRecord(ctx, proposal, authId, "action_authorization", {
      title: `Authorization: ${decision}`, decision, approver_actor_id: ctx.persona.actor_id, approver_role: ctx.persona.role,
      approver_is_human: ctx.persona.is_human, acting_for_assignment_id: ctx.persona.assignment_id, proposer_actor_id: p.proposer_actor_id,
      proposal_payload_digest: p.payload_digest, authorization_expiry_utc: p.expires_at_utc, policy_version: p.policy_version,
    }, [{ rel: "AUTHORIZES", to: proposalId }]),
  ];

  if (decision === "APPROVED") {
    const targets = (p.writeback_targets as string[]) ?? [];
    const lotId = linkTo(proposal, "NEEDS_RELEASE_AUTHORIZATION_FOR");
    const released = !lotId || isReleased(visible, lotId);
    const gap = visible.find((r) => r.record_type === "backup_tail" && r.payload.state === "RECOVERY_GAP");
    // A step names a reason code. Its cause is a quoted fact, so the server returns the cause only
    // to a reader who may see the cause record.
    const causes: Record<string, { code: string; cause: string }> = {};
    for (const target of targets) {
      if (target === "erpnext" && gap) causes[target] = { code: "WRITEBACK_PAUSED", cause: gap.record_id };
      if (target === "logistics_mysql" && !released && lotId) causes[target] = { code: "PRECONDITION_NOT_MET", cause: lotId };
    }
    const blocked = Object.keys(causes).length > 0;
    const receiptId = `RCPT-${proposalId}`;
    created.push(overlayRecord(ctx, proposal, receiptId, "action_receipt", {
      title: blocked ? "Receipt: BLOCKED, no side effects" : "Receipt: EXECUTED",
      execution_status: blocked ? "BLOCKED" : "EXECUTED", blocked_reason_codes: [...new Set(Object.values(causes).map((c) => c.code))],
      authorization_basis_kind: "HUMAN_AUTHORIZATION", authorization_basis_id: authId,
    }, [{ rel: "RECEIPT_FOR", to: proposalId }]));
    targets.forEach((target, index) => {
      const cause = causes[target];
      created.push(overlayRecord(ctx, proposal, `STEP-${proposalId}-${index}`, "writeback_step_receipt", {
        title: `Write-back step ${index}: ${target}`, step_index: index, target_system: target,
        step_status: blocked ? "BLOCKED" : "EXECUTED", attempt_count: blocked ? 0 : 1,
        blocked_reason_code: blocked ? cause?.code ?? "SAGA_HALTED" : null,
        blocked_by: cause ? [{ record_id: cause.cause, basis: [cause.cause] }] : [],
      }, [{ rel: "STEP_OF", to: receiptId }]));
    });
    if (!blocked) {
      created.push(overlayRecord(ctx, proposal, `INS-${proposalId}`, "instruction", {
        title: `Instruction issued: ${String(p.title)}`, note: "An Instruction exists only after a human authorization and an executed receipt.",
      }, [{ rel: "ISSUED_FROM", to: proposalId }, { rel: "AUTHORIZED_BY", to: authId }]));
    }
  }
  state.overlay.push(...created);
  return { ok: true, created_record_ids: created.map((r) => r.record_id) };
}

/** Accept or reject a Crosswalk Assertion. Only IDENTITY_STEWARD may do this (ADR-0056). */
export function decideCrosswalk(world: WorldFixture, state: MockState, context: ContextBinding, assertionId: string, decision: "ACCEPTED" | "REJECTED"): DecisionOutcome {
  const ctx = rebind(world, context);
  const deny = (code: DecisionDenialCode, message: string): DecisionOutcome => ({ ok: false, code, message });
  const view: Lineaged = { line: lineage(world, ctx.branch), ctx };
  const visible = serverView(world, state, ctx);
  const assertion = visible.find((r) => r.record_id === assertionId && r.record_type === "crosswalk_assertion");
  if (!assertion || !admits(world, assertion, ctx)) return deny("UNRESOLVED", "UNRESOLVED");
  if (ctx.persona.role !== "IDENTITY_STEWARD") {
    return deny("NOT_STEWARD", "Only IDENTITY_STEWARD accepts, rejects or supersedes a Crosswalk Assertion. Agents and other roles may propose.");
  }
  if (!ctx.at_branch_head || ctx.branch.kind === "BASELINE") {
    return deny("NOT_AT_BRANCH_HEAD", "This view shows a past cutoff or closed history. Decisions are possible only at the head of a branch that is not the baseline.");
  }
  const status = assertionStatus(state, view, assertion);
  if (status !== "PROPOSED" && status !== "CONFLICT") return deny("ALREADY_DECIDED", `This assertion is ${status}.`);
  if (decision === "ACCEPTED") {
    // ADR-0056 G3-a: an open conflict fails closed. Two targets for one native identifier are never both accepted.
    const rival = visible.find((r) => r.record_type === "crosswalk_assertion" && r.record_id !== assertionId && sourceKey(r) === sourceKey(assertion) && assertionStatus(state, view, r) === "ACCEPTED");
    if (rival) return deny("CONFLICTING_ACCEPTED_ASSERTION", "Another assertion for the same native identifier is ACCEPTED on this branch. Reject this one, or supersede the other first.");
  }
  const onBranch = (state.crosswalkDecisions[ctx.branch.branch_id] ??= {});
  onBranch[assertionId] = { status: decision, steward_actor_id: ctx.persona.actor_id, decided_at_utc: ctx.logical_now_utc };
  return { ok: true, created_record_ids: [] };
}
