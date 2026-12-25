import { useState } from "react";
import { formatNumber, formatUsd, logicalRemaining } from "../clock";
import { isQuotedFact, isUnresolved, sameActor, type AdmittedRecord, type ContextBinding, type ProvenanceClass, type Snapshot } from "../contracts";
import { byType, EvidenceList, Panel, PROVENANCE_CLASSES, ProvBadge, RecordCard, recordTitle, StatePill, UnresolvedBox, Utc, type ViewProps } from "../ui";

export interface ApprovalsProps extends ViewProps {
  focus: string | null;
  notice: string | null;
  /** The proposal whose decision was just requested. Its row stays expanded. */
  decided: string | null;
  /** A decision request is in flight. */
  busy: boolean;
  onDecide: (proposalId: string, decision: "APPROVED" | "DENIED") => void;
}

/**
 * The records that follow one proposal. Each is found by the link that names its parent: the
 * authorization, the receipt and the Instruction name the proposal, and a step names its receipt.
 * How an id is spelled plays no part.
 */
export function decisionTrail(snapshot: Snapshot, proposalId: string): AdmittedRecord[] {
  const linked = (type: string, rel: string, to: string) => snapshot.records.filter((r) => r.record_type === type && r.links.some((l) => l.rel === rel && l.to === to));
  const receipts = linked("action_receipt", "RECEIPT_FOR", proposalId);
  return [
    ...linked("action_authorization", "AUTHORIZES", proposalId),
    ...receipts,
    ...receipts.flatMap((receipt) => linked("writeback_step_receipt", "STEP_OF", receipt.record_id)),
    ...linked("instruction", "ISSUED_FROM", proposalId),
  ];
}

/**
 * One sentence group for a decided proposal. It always states three things, in this order: the
 * human decision, the execution state, and whether an Instruction exists. Null before a decision.
 */
export function outcomeText(proposal: AdmittedRecord): string | null {
  const c = proposal.computed;
  if (c.status === "DENIED" && c.policy_check !== "PROHIBITED" && c.execution_state === "NOT_STARTED") return "Denied. Nothing executes. No Instruction issued.";
  if (c.status !== "APPROVED") return null;
  const instruction = c.instruction_state === "ISSUED" ? "Instruction issued." : "No Instruction issued.";
  if (c.execution_state === "EXECUTED") return `Approved. Executed. ${instruction}`;
  if (c.execution_state === "BLOCKED") return `Approved. Execution blocked. ${instruction}`;
  return `Approved. Execution not started. ${instruction}`;
}

/** Why the current reader cannot decide. The server checks the same rules again on every decision. */
function approvalBlocker(proposal: AdmittedRecord, ctx: ContextBinding): string | null {
  const p = proposal.payload;
  const status = String(proposal.computed.status);
  if (proposal.computed.policy_check === "PROHIBITED") return "PROHIBITED. This proposal has no approval path.";
  if (status === "APPROVED" || status === "DENIED") return `${status} is final.`;
  if (status === "EXPIRED") return "EXPIRED is final. A new proposal is needed.";
  if (!ctx.at_branch_head) return "You are viewing a past cutoff. Decisions are possible only at the branch head.";
  if (ctx.branch.kind === "BASELINE") return "The baseline branch takes no decisions. Fork a branch to decide.";
  if (!ctx.persona.is_human) return "Only a person can approve.";
  // Two identifiers that differ only by letter case name one actor (schemas/v2/common.schema.json).
  if (sameActor(p.proposer_actor_id, ctx.persona.actor_id)) return "You proposed this. The proposer cannot approve.";
  // The role comes from the server's policy table. The proposal's own approver_role is never used.
  const required = proposal.computed.required_approver_role;
  if (required === null) return "This action is outside the policy table of this mock. The proposal escalates, and no role can decide it here.";
  if (required !== ctx.persona.role) return `Needs the role ${String(required)}. Your role is ${ctx.persona.role}.`;
  // The server checks the action grant itself, whether or not this role may read the grant record.
  // own_action_grant is the result of that check, so the screen refuses only where the server would.
  if (proposal.computed.own_action_grant !== "IN_FORCE") return "No Access Grant in force lets this role decide this action. The server refuses a decision.";
  return null;
}

const CHECK_TEXT: Record<string, string> = {
  NOT_REQUIRED: "Not required for this action.",
  PRESENT: "Present at this cutoff.",
  NOT_ISSUED: "None is visible to this role at this cutoff.",
};

function AuthorityPanels({ proposal }: { proposal: AdmittedRecord }) {
  const c = proposal.computed;
  const kinds = [
    { cls: "auth-access", name: "Access Grant", owner: "Access and Grants", means: "May this role read the data and request or approve the action?", state: String(c.access_grant_check), unresolved: "Your role may not read the grant record. The server still checks the grant itself when someone decides." },
    { cls: "auth-release", name: "Release Authorization", owner: "Lab and Quality", means: "May the lot be released for shipment? A passing assay alone does not grant this.", state: String(c.release_authorization_check), unresolved: "" },
    { cls: "auth-permit", name: "Operational Permit", owner: "Maintenance and turnaround", means: "May the plant work proceed (LOTO, MOC, SIMOPS)?", state: String(c.operational_permit_check), unresolved: "" },
  ];
  return (
    <div className="auth-grid">
      {kinds.map((k) => (
        <div key={k.name} className={`auth ${k.cls}`} data-authority={k.name} data-state={k.state}>
          <div className="auth-name">{k.name}</div>
          <div className="auth-owner">Owner: {k.owner}</div>
          <p>{k.means}</p>
          <StatePill state={k.state} /> <span className="small-meta">{k.state === "UNRESOLVED" ? k.unresolved : CHECK_TEXT[k.state]}</span>
        </div>
      ))}
    </div>
  );
}

function ProposalCard({ proposal, snapshot, onDecide, handOff, go, open, busy }: { proposal: AdmittedRecord; snapshot: Snapshot; onDecide: ApprovalsProps["onDecide"]; handOff: ViewProps["handOff"]; go: ViewProps["go"]; open: boolean; busy: boolean }) {
  const ctx = snapshot.context;
  const p = proposal.payload;
  const [checked, setChecked] = useState(false);
  const status = String(proposal.computed.status);
  const blocker = approvalBlocker(proposal, ctx);
  const remaining = logicalRemaining(String(p.expires_at_utc), ctx.cutoff_utc);
  const needsOwnCheck = proposal.computed.required_tier === 2;
  const hasEstimate = typeof p.estimated_margin_effect_usd === "number";
  const basis = p.estimate_basis;
  const escalates = proposal.computed.policy_check === "ESCALATION_REQUIRED";
  const option = snapshot.records.find((r) => r.record_type === "option" && proposal.links.some((l) => l.rel === "PROPOSES" && l.to === r.record_id));
  const trail = decisionTrail(snapshot, proposal.record_id);
  const outcome = outcomeText(proposal);
  const execution = String(proposal.computed.execution_state);
  const codes = String(proposal.computed.blocked_reason_codes ?? "");
  const estimateClass = PROVENANCE_CLASSES.find((cls) => cls === p.estimate_provenance) as ProvenanceClass | undefined;
  return (
    <details className="proposal" open={open} data-proposal={proposal.record_id} data-status={status} data-execution={execution}>
      <summary>
        <StatePill state={status} />
        {/* A decided row shows all three states while it is collapsed, so APPROVED never stands alone. */}
        {outcome && (
          <span className="proposal-states" data-summary-states>
            execution <StatePill state={execution} /> Instruction <StatePill state={String(proposal.computed.instruction_state)} />
          </span>
        )}
        <span className="proposal-title">{String(p.title)}</span>
        <span className="muted small-meta">
          {String(p.authority_class)}{p.approval_tier ? ` · Tier ${String(p.approval_tier)}` : ""} · proposer {String(p.proposer_actor_id)} ({p.proposer_is_agent ? "agent" : "person"})
        </span>
      </summary>
      {outcome && (
        <div className={execution === "BLOCKED" ? "alert-error" : "alert-ok"} role="status" data-outcome={proposal.record_id}>
          <strong>{outcome}</strong>
          {execution === "BLOCKED" && <> Nothing was written to any system.{codes && <> Reason codes your role may read: <code>{codes}</code>.</>} The authorization expires at <Utc at={String(p.expires_at_utc)} /> on the branch's logical clock.</>}
        </div>
      )}
      <dl className="facts">
        <div><dt>quantity</dt><dd>{formatNumber(Number(p.quantity))} {String(p.unit)}</dd></div>
        <div><dt>action type</dt><dd><code>{String(p.action_type)}</code></dd></div>
        <div data-estimate>
          <dt>estimated margin effect</dt>
          <dd>
            {typeof p.estimated_margin_effect_usd === "number" ? formatUsd(p.estimated_margin_effect_usd, 0) : <span className="muted">no estimate in this proposal</span>}
            {estimateClass && <> <ProvBadge cls={estimateClass} /></>}
            {/* The basis is the proposal's own text, or a quoted fact of the model run it names. */}
            {typeof basis === "string" && <div className="muted small-meta">{basis}</div>}
            {isQuotedFact(basis) && <div className="muted small-meta" data-estimate-basis>{String(basis.value)} {basis.basis.map((id) => <code key={id}>{id}</code>)}</div>}
            {isUnresolved(basis) && <div className="small-meta" data-estimate-basis>Basis: <StatePill state="UNRESOLVED" /></div>}
            {hasEstimate && (
              <div className="muted small-meta" data-estimate-check={String(proposal.computed.estimate_check)}>
                {proposal.computed.estimate_check === "COUNTS"
                  ? "The policy check counts this estimate. Its source is a released model run on this branch."
                  : "The policy check counts this estimate as missing. It names no released model run on this branch."}
              </div>
            )}
          </dd>
        </div>
        <div><dt>policy check</dt><dd><StatePill state={String(proposal.computed.policy_check)} /></dd></div>
        <div data-approver-role><dt>approver role, from the policy table</dt><dd>{proposal.computed.required_approver_role ? String(proposal.computed.required_approver_role) : <span className="muted">none</span>}</dd></div>
        <div><dt>expires</dt><dd><Utc at={String(p.expires_at_utc)} /> · {status === "RECOMMENDED" ? `${remaining.text} left on the logical clock` : "not pending"}</dd></div>
        <div><dt>expiry rule</dt><dd>{String(p.expiry_rule)}</dd></div>
        <div><dt>payload digest</dt><dd><code>{String(p.payload_digest).slice(0, 16)}…</code></dd></div>
        <div><dt>expected source revisions</dt><dd>{Object.entries(p.expected_source_revisions as Record<string, string>).map(([k, v]) => `${k} ${v}`).join(", ") || <span className="muted">none</span>}</dd></div>
        <div><dt>write-back targets</dt><dd>{(p.writeback_targets as string[]).join(", ") || <span className="muted">none</span>}</dd></div>
      </dl>
      <h3>Three separate authorizations</h3>
      <AuthorityPanels proposal={proposal} />
      {option && (
        <div className="evidence-pair">
          <div><h3>Evidence for</h3><EvidenceList items={option.payload.evidence_for} /></div>
          <div><h3>Evidence against</h3><EvidenceList items={option.payload.evidence_against} /></div>
        </div>
      )}
      <div className="decide">
        {blocker ? (
          <p className="decide-blocked" data-blocker>{blocker}</p>
        ) : (
          <>
            {needsOwnCheck && (
              <label className="own-check">
                <input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} /> I read the evidence against this option and I checked the three authorizations above.
              </label>
            )}
            {escalates && <p className="decide-blocked" data-escalation>A required estimate is missing or over the limit for this tier. The proposal escalates under a new decision id. It can be denied here and cannot be approved here.</p>}
            <button type="button" className="btn-primary" disabled={busy || escalates || (needsOwnCheck && !checked)} onClick={() => onDecide(proposal.record_id, "APPROVED")}>Approve</button>
            <button type="button" className="btn-secondary" disabled={busy} onClick={() => onDecide(proposal.record_id, "DENIED")}>Deny</button>
            <span className="muted small-meta">Deciding as {ctx.persona.actor_id}, {ctx.persona.role}, assignment {ctx.persona.assignment_id}.</span>
          </>
        )}
      </div>
      {trail.length > 0 && (
        <>
          <h3>Decision trail</h3>
          {trail.map((r) => {
            // The server returns the cause of a blocked step only to a reader who may see the cause record.
            const quoted = Array.isArray(r.payload.blocked_by) ? r.payload.blocked_by.filter(isQuotedFact) : [];
            const cause = quoted.length > 0 ? snapshot.records.find((x) => x.record_id === quoted[0].record_id) : undefined;
            return (
              <div key={r.record_id}>
                <RecordCard record={r} ctx={ctx} handOff={handOff} go={go} />
                {cause && <p className="blocked-by" data-blocked-by={cause.record_id}>Blocked by <code>{cause.record_id}</code>: {recordTitle(cause)}</p>}
              </div>
            );
          })}
        </>
      )}
    </details>
  );
}

export function Approvals({ snapshot, go, handOff, focus, notice, decided, busy, onDecide }: ApprovalsProps) {
  const proposals = byType(snapshot, "action_proposal").sort((a, b) => (a.record_id < b.record_id ? -1 : 1));
  return (
    <Panel
      title="Approvals queue"
      sub="Agents and optimizers propose. A person with the required role decides. The proposer never approves, and nothing on this screen can write to OT levels 0 to 2."
    >
      {notice && <div className="alert-error" role="alert" data-notice>{notice}</div>}
      {/* The key is the proposal alone, so a decision does not rebuild the row. The row a reader
          opened from an Option, and the row just decided, both stay expanded. */}
      {proposals.length === 0 ? <UnresolvedBox /> : proposals.map((proposal) => (
        <ProposalCard key={proposal.record_id} proposal={proposal} snapshot={snapshot} onDecide={onDecide} handOff={handOff} go={go} busy={busy}
          open={focus === proposal.record_id || decided === proposal.record_id || proposals.length === 1} />
      ))}
      <p className="muted small-meta">The queue lists only the proposals your role may read. It gives no count of any others.</p>
    </Panel>
  );
}
