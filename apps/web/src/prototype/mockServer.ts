// The mock server boundary for the prototype.
//
// This module stands in for the PPC API. It is the only code that reads raw
// fixture envelopes. It applies the rules that the real server must apply
// before any byte reaches the browser:
//
//   1. The cutoff is bound here. A request can lower it and never raise it past the branch head.
//   2. A record is visible when clocks.ingested_at_utc <= cutoff_utc (#257 section 2).
//   3. Access Grants default to deny, and an active DENY beats an active ALLOW (ADR-0093).
//   4. r25_holdout records are excluded. This mock has no flag that includes them.
//   5. A branch sees its own records and its parent's records up to the fork instant.
//   6. A record that fails any rule is absent. A link to it is dropped. A fixed
//      slot that has nothing to show returns { status: "UNRESOLVED" } and no other key.

import { compareUtcZ, isAtOrBefore, parseUtcZ } from "./clock";
import {
  UNRESOLVED,
  type AdmittedRecord,
  type BranchComparison,
  type BranchInfo,
  type ChainStage,
  type ContextBinding,
  type ContextRequest,
  type DecisionDenialCode,
  type DecisionOutcome,
  type Envelope,
  type EvidenceItem,
  type GrantScope,
  type Lookup,
  type ProvenanceClass,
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

/** A steward decision, stamped like every other decision with the branch and its logical clock. */
interface CrosswalkDecision {
  status: "ACCEPTED" | "REJECTED";
  steward_actor_id: string;
  branch_id: string;
  decided_at_utc: UtcZ;
}

export interface MockState {
  /** Records created by decisions made in this session. */
  overlay: Envelope[];
  /** Steward decisions on Crosswalk Assertions made in this session, by assertion id. */
  crosswalkDecisions: Record<string, CrosswalkDecision>;
  sequence: number;
}

export function createMockState(): MockState {
  return { overlay: [], crosswalkDecisions: {}, sequence: 0 };
}

function findBranch(world: WorldFixture, branchId: string): BranchInfo | undefined {
  return world.branches.find((b) => b.branch_id === branchId);
}

/** Binds the session context. The effective cutoff never passes the branch head. */
export function bindContext(world: WorldFixture, request: ContextRequest): ContextBinding {
  const branch = findBranch(world, request.branch_id) ?? world.branches[0];
  const persona = world.personas.find((p) => p.actor_id === request.actor_id) ?? world.personas[0];
  parseUtcZ(request.requested_cutoff_utc);
  const clamped = compareUtcZ(request.requested_cutoff_utc, branch.head_utc) > 0;
  const cutoff = clamped ? branch.head_utc : request.requested_cutoff_utc;
  return {
    site_id: world.site.site_id,
    site_label: world.site.label,
    branch,
    persona,
    requested_cutoff_utc: request.requested_cutoff_utc,
    cutoff_utc: cutoff,
    cutoff_clamped: clamped,
    logical_now_utc: branch.head_utc,
    at_branch_head: cutoff === branch.head_utc,
    include_r25_holdout: false,
    bundle_version: world.bundle.bundle_version,
    semantic_release: world.bundle.semantic_release,
    fixture_provenance: "SYNTHETIC",
    available_branches: world.branches,
    cutoff_choices: world.cutoff_choices[branch.branch_id] ?? [],
    personas: world.personas,
  };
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

function branchVisible(record: Envelope, branch: BranchInfo): boolean {
  if (record.branch_id === branch.branch_id) return true;
  if (branch.parent_branch_id === record.branch_id && branch.fork_at_utc !== null) {
    return isAtOrBefore(record.clocks.ingested_at_utc, branch.fork_at_utc);
  }
  return false;
}

/** Rules 2, 4 and 5 from the header: not r25_holdout, on this branch, ingested at or before the cutoff. */
function onBranchAtCutoff(record: Envelope, ctx: ContextBinding): boolean {
  if (record.split === "r25_holdout") return false;
  if (!branchVisible(record, ctx.branch)) return false;
  return isAtOrBefore(record.clocks.ingested_at_utc, ctx.cutoff_utc);
}

function admits(world: WorldFixture, record: Envelope, ctx: ContextBinding): boolean {
  return onBranchAtCutoff(record, ctx) && scopeAllowed(world, ctx.persona.role, record.grant_scope, ctx.cutoff_utc);
}

/** Every record the server holds on this branch at the cutoff, before the Access Grant check. Server use only. */
function serverView(world: WorldFixture, state: MockState, ctx: ContextBinding): Envelope[] {
  return [...world.records, ...state.overlay].filter((r) => onBranchAtCutoff(r, ctx));
}

function proposalStatus(proposal: Envelope, visible: Envelope[], cutoff: UtcZ): string {
  const authorization = visible.find(
    (r) => r.record_type === "action_authorization" && r.links.some((l) => l.rel === "AUTHORIZES" && l.to === proposal.record_id),
  );
  if (authorization) return String(authorization.payload.decision);
  if (proposal.payload.authority_class === "PROHIBITED") return "DENIED";
  if (compareUtcZ(String(proposal.payload.expires_at_utc), cutoff) <= 0) return "EXPIRED";
  return "RECOMMENDED";
}

/** A lot is released only by a Release Authorization that names it with a RELEASES link. */
function isReleased(visible: Envelope[], lotId: string): boolean {
  return visible.some((r) => r.record_type === "release_authorization" && r.links.some((l) => l.rel === "RELEASES" && l.to === lotId));
}

type AuthorityCheck = "NOT_REQUIRED" | "PRESENT" | "NOT_ISSUED" | "UNRESOLVED";

function authorityChecks(world: WorldFixture, proposal: Envelope, visible: Envelope[], ctx: ContextBinding) {
  const linkTo = (rel: string) => proposal.links.find((l) => l.rel === rel)?.to;
  // The scope test comes before the lookup, so a role that may not read the owning domain
  // cannot tell a present authorization from an absent one.
  const check = (requiredId: string | undefined, scope: GrantScope, present: (id: string) => boolean): AuthorityCheck => {
    if (!requiredId) return "NOT_REQUIRED";
    if (!scopeAllowed(world, ctx.persona.role, scope, ctx.cutoff_utc)) return "UNRESOLVED";
    return present(requiredId) ? "PRESENT" : "NOT_ISSUED";
  };
  const exists = (id: string) => visible.some((r) => r.record_id === id);
  const released = (lotId: string) => isReleased(visible, lotId);
  return {
    access_grant_check: check(linkTo("CHECKS_ACCESS_GRANT"), "access_grants", exists),
    release_authorization_check: check(linkTo("NEEDS_RELEASE_AUTHORIZATION_FOR"), "lab_quality", released),
    operational_permit_check: check(linkTo("CHECKS_OPERATIONAL_PERMIT"), "maintenance_tar", exists),
  };
}

function toAdmitted(world: WorldFixture, state: MockState, record: Envelope, admittedIds: Set<string>, visible: Envelope[], ctx: ContextBinding): AdmittedRecord {
  const computed: AdmittedRecord["computed"] = {};
  let payload = record.payload;
  if (record.record_type === "action_proposal") {
    computed.status = proposalStatus(record, visible, ctx.cutoff_utc);
    Object.assign(computed, authorityChecks(world, record, visible, ctx));
  }
  if (record.record_type === "option") {
    // An Option restates facts from other domains. Each statement is admitted with its basis record,
    // so an Option never tells a reader something the basis record would not.
    const keep = (items: unknown) => (Array.isArray(items) ? (items as EvidenceItem[]).filter((item) => admittedIds.has(item.basis)) : []);
    payload = { ...payload, evidence_for: keep(payload.evidence_for), evidence_against: keep(payload.evidence_against) };
  }
  if (record.record_type === "crosswalk_assertion") {
    // A decision shows only on the branch where the steward made it, and only at a cutoff at or
    // after it. A past view of the same assertion still shows what was known then.
    const decided = state.crosswalkDecisions[record.record_id];
    if (decided && decided.branch_id === ctx.branch.branch_id && isAtOrBefore(decided.decided_at_utc, ctx.cutoff_utc)) {
      payload = { ...payload, status: decided.status, steward_ref: decided.steward_actor_id, decision_ref: "Decided in this prototype session" };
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

function questions(world: WorldFixture, records: AdmittedRecord[], ctx: ContextBinding): QuestionStatus[] {
  const has = (...types: string[]) => records.some((r) => types.includes(r.record_type));
  const answered = (flag: boolean): QuestionState => (flag ? "ANSWERED" : "UNRESOLVED");
  // UNKNOWN means the reader may see outcome records and none exists at this cutoff.
  // UNRESOLVED means the reader may not see them. The two never share a rendering.
  const mayReadOutcome = scopeAllowed(world, ctx.persona.role, "finance_gl", ctx.cutoff_utc);
  const learn: QuestionState = has("outcome_review") ? "ANSWERED" : mayReadOutcome ? "UNKNOWN" : "UNRESOLVED";
  return [
    { key: "event", label: "An event occurred", state: answered(has("event")), answered_in: "Mission Command, stage 1" },
    { key: "what_changed", label: "What changed", state: answered(has("asset_availability", "schedule_revision", "movement")), answered_in: "Mission Command, stages 2 and 3" },
    { key: "at_risk", label: "What performance is at risk", state: answered(has("margin_at_risk", "atp_refresh")), answered_in: "Mission Command, stage 4" },
    { key: "why", label: "Why", state: answered(hasPath(records, "event", "margin_at_risk")), answered_in: "Context Explorer, path from the event to the margin" },
    { key: "what_to_do", label: "What should PPC do", state: answered(has("option")), answered_in: "Mission Command, stage 5, and the Approvals queue" },
    { key: "learn", label: "What can PPC learn", state: learn, answered_in: "Backcasting app, opened with this branch and cutoff" },
  ];
}

export function buildSnapshot(world: WorldFixture, state: MockState, ctx: ContextBinding): Snapshot {
  const visible = serverView(world, state, ctx);
  const admitted = visible.filter((r) => admits(world, r, ctx));
  const ids = new Set(admitted.map((r) => r.record_id));
  const records = admitted.map((r) => toAdmitted(world, state, r, ids, visible, ctx));
  const chain: ChainStage[] = STAGES.map((stage) => {
    const inStage = records.filter((r) => STAGE_OF_TYPE[r.record_type] === stage.stage);
    const lookup: Lookup<AdmittedRecord[]> = inStage.length > 0 ? { status: "RESOLVED", value: inStage } : UNRESOLVED;
    return { ...stage, records: lookup };
  });
  return { context: ctx, questions: questions(world, records, ctx), chain, records };
}

/** One record by id. A denied id and an id that does not exist give the same answer. */
export function resolveRecord(snapshot: Snapshot, recordId: string): Lookup<AdmittedRecord> {
  const found = snapshot.records.find((r) => r.record_id === recordId);
  return found ? { status: "RESOLVED", value: found } : UNRESOLVED;
}

export function compareBranches(world: WorldFixture, state: MockState, ctx: ContextBinding, otherBranchId: string): Lookup<BranchComparison> {
  const other = findBranch(world, otherBranchId);
  if (!other || !scopeAllowed(world, ctx.persona.role, "branch_control", ctx.cutoff_utc)) return UNRESOLVED;
  const otherCtx = bindContext(world, { site_id: ctx.site_id, branch_id: other.branch_id, actor_id: ctx.persona.actor_id, requested_cutoff_utc: ctx.cutoff_utc });
  const kpis = (snapshot: Snapshot, branchId: string) => snapshot.records.filter((r) => r.record_type === "branch_kpi" && r.branch_id === branchId);
  const left = kpis(buildSnapshot(world, state, ctx), ctx.branch.branch_id);
  const right = kpis(buildSnapshot(world, state, otherCtx), other.branch_id);
  // The row names come from the fixed KPI list, so a row never reveals whether a hidden value exists.
  const names = [
    { kpi: "ULSD Available-to-Promise at Terminal 3", unit: "bbl" },
    { kpi: "Recovered margin", unit: "USD" },
    { kpi: "Shortfall penalty avoided if Option 1 executes", unit: "USD" },
  ];
  const cell = (rows: AdmittedRecord[], kpi: string): Lookup<{ value: number; provenance_class: ProvenanceClass }> => {
    const row = rows.find((r) => r.payload.kpi === kpi);
    return row ? { status: "RESOLVED", value: { value: Number(row.payload.value), provenance_class: row.provenance_class } } : UNRESOLVED;
  };
  return {
    status: "RESOLVED",
    value: {
      left_branch_id: ctx.branch.branch_id,
      right_branch_id: other.branch_id,
      cutoff_utc: ctx.cutoff_utc,
      rows: names.map((n) => ({ ...n, left: cell(left, n.kpi), right: cell(right, n.kpi) })),
    },
  };
}

function overlayRecord(state: MockState, ctx: ContextBinding, base: Envelope, id: string, type: string, payload: Record<string, unknown>, links: Envelope["links"]): Envelope {
  // Decision records carry the branch's logical clock. The host clock is never read.
  const at = ctx.logical_now_utc;
  state.sequence += 1;
  return {
    record_id: id, record_type: type, grant_scope: base.grant_scope, branch_id: ctx.branch.branch_id, split: "live_branch",
    provenance_class: "SYNTHETIC", source_system: "ppc_core",
    clocks: { effective_at_utc: at, recorded_at_utc: at, ingested_at_utc: at },
    payload: { ...payload, logical_sequence: state.sequence }, links,
  };
}

/** Approve or deny a proposal. Every rule is checked here, on the server side of the boundary. */
export function decideProposal(world: WorldFixture, state: MockState, ctx: ContextBinding, proposalId: string, decision: "APPROVED" | "DENIED"): DecisionOutcome {
  const deny = (code: DecisionDenialCode, message: string): DecisionOutcome => ({ ok: false, code, message });
  const visible = serverView(world, state, ctx);
  const proposal = visible.find((r) => r.record_id === proposalId && r.record_type === "action_proposal");
  if (!proposal || !admits(world, proposal, ctx)) return deny("UNRESOLVED", "UNRESOLVED");
  if (!ctx.at_branch_head || ctx.branch.kind === "BASELINE") {
    return deny("NOT_AT_BRANCH_HEAD", "This view shows a past cutoff. Decisions are possible only at the branch head.");
  }
  const p = proposal.payload;
  if (p.authority_class === "PROHIBITED") return deny("PROHIBITED", "PROHIBITED actions have no approval path. Writes to OT levels 0 to 2 are never allowed.");
  const status = proposalStatus(proposal, visible, ctx.cutoff_utc);
  if (status === "APPROVED" || status === "DENIED") return deny("ALREADY_DECIDED", `This proposal is already ${status}. That state is final.`);
  if (status === "EXPIRED") return deny("EXPIRED", "This proposal expired on the branch's logical clock. Expiry is final. A new proposal is needed.");
  if (!ctx.persona.is_human) return deny("NOT_HUMAN", "Only a person can approve.");
  if (p.proposer_actor_id === ctx.persona.actor_id) return deny("SELF_APPROVAL", "The proposer cannot approve the same proposal.");
  if (p.approver_role !== ctx.persona.role) return deny("WRONG_ROLE", `This proposal needs the role ${String(p.approver_role)}.`);

  const authId = `AUTH-${proposalId}`;
  const created: Envelope[] = [
    overlayRecord(state, ctx, proposal, authId, "action_authorization", {
      title: `Authorization: ${decision}`, decision, approver_actor_id: ctx.persona.actor_id, approver_role: ctx.persona.role,
      approver_is_human: true, acting_for_assignment_id: ctx.persona.assignment_id, proposer_actor_id: p.proposer_actor_id,
      proposal_payload_digest: p.payload_digest, authorization_expiry_utc: p.expires_at_utc, policy_version: p.policy_version,
    }, [{ rel: "AUTHORIZES", to: proposalId }]),
  ];

  if (decision === "APPROVED") {
    const targets = (p.writeback_targets as string[]) ?? [];
    const lotId = proposal.links.find((l) => l.rel === "NEEDS_RELEASE_AUTHORIZATION_FOR")?.to;
    const released = !lotId || isReleased(visible, lotId);
    const gap = visible.find((r) => r.record_type === "backup_tail" && r.payload.state === "RECOVERY_GAP");
    // A receipt names a reason code. The cause is a link, and a link is dropped for a reader who may
    // not see its target. A receipt therefore never restates a fact from another domain.
    const causes: Record<string, { code: string; cause: string }> = {};
    for (const target of targets) {
      if (target === "erpnext" && gap) causes[target] = { code: "WRITEBACK_PAUSED", cause: gap.record_id };
      if (target === "logistics_mysql" && !released && lotId) causes[target] = { code: "PRECONDITION_NOT_MET", cause: lotId };
    }
    const blocked = Object.keys(causes).length > 0;
    const receiptId = `RCPT-${proposalId}`;
    created.push(overlayRecord(state, ctx, proposal, receiptId, "action_receipt", {
      title: blocked ? "Receipt: BLOCKED, no side effects" : "Receipt: EXECUTED",
      execution_status: blocked ? "BLOCKED" : "EXECUTED", authorization_basis_kind: "HUMAN_AUTHORIZATION", authorization_basis_id: authId,
      blocked_reason_codes: blocked ? [...new Set(Object.values(causes).map((c) => c.code))] : [],
    }, [{ rel: "RECEIPT_FOR", to: proposalId }]));
    targets.forEach((target, index) => {
      const cause = causes[target];
      created.push(overlayRecord(state, ctx, proposal, `STEP-${proposalId}-${index}`, "writeback_step_receipt", {
        title: `Write-back step ${index}: ${target}`, step_index: index, target_system: target,
        step_status: blocked ? "BLOCKED" : "EXECUTED", attempt_count: blocked ? 0 : 1,
        blocked_reason_code: blocked ? cause?.code ?? "SAGA_HALTED" : null,
      }, [{ rel: "STEP_OF", to: receiptId }, ...(cause ? [{ rel: "BLOCKED_BY", to: cause.cause }] : [])]));
    });
    if (!blocked) {
      created.push(overlayRecord(state, ctx, proposal, `INS-${proposalId}`, "instruction", {
        title: `Instruction issued: ${String(p.title)}`, note: "An Instruction exists only after a human authorization and an executed receipt.",
      }, [{ rel: "ISSUED_FROM", to: proposalId }, { rel: "AUTHORIZED_BY", to: authId }]));
    }
  }
  state.overlay.push(...created);
  return { ok: true, created_record_ids: created.map((r) => r.record_id) };
}

/** Accept or reject a Crosswalk Assertion. Only IDENTITY_STEWARD may do this (ADR-0056). */
export function decideCrosswalk(world: WorldFixture, state: MockState, ctx: ContextBinding, assertionId: string, decision: "ACCEPTED" | "REJECTED"): DecisionOutcome {
  const snapshot = buildSnapshot(world, state, ctx);
  const assertion = snapshot.records.find((r) => r.record_id === assertionId && r.record_type === "crosswalk_assertion");
  if (!assertion) return { ok: false, code: "UNRESOLVED", message: "UNRESOLVED" };
  if (ctx.persona.role !== "IDENTITY_STEWARD") {
    return { ok: false, code: "NOT_STEWARD", message: "Only IDENTITY_STEWARD accepts, rejects or supersedes a Crosswalk Assertion. Agents and other roles may propose." };
  }
  if (!ctx.at_branch_head) {
    return { ok: false, code: "NOT_AT_BRANCH_HEAD", message: "This view shows a past cutoff. Decisions are possible only at the branch head." };
  }
  const status = String(assertion.payload.status);
  if (status !== "PROPOSED" && status !== "CONFLICT") return { ok: false, code: "ALREADY_DECIDED", message: `This assertion is ${status}.` };
  state.crosswalkDecisions[assertionId] = {
    status: decision, steward_actor_id: ctx.persona.actor_id, branch_id: ctx.branch.branch_id, decided_at_utc: ctx.logical_now_utc,
  };
  return { ok: true, created_record_ids: [] };
}
