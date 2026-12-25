import { useState } from "react";
import { formatNumber, formatUsd, logicalRemaining } from "../clock";
import type { AdmittedRecord, ContextBinding, Snapshot } from "../contracts";
import { byType, EvidenceList, Panel, RecordCard, recordTitle, StatePill, UnresolvedBox, Utc, type ViewProps } from "../ui";

export interface ApprovalsProps extends ViewProps {
  focus: string | null;
  notice: string | null;
  onDecide: (proposalId: string, decision: "APPROVED" | "DENIED") => void;
}

/** Why the current reader cannot decide. The server checks the same rules again on every decision. */
function approvalBlocker(proposal: AdmittedRecord, ctx: ContextBinding): string | null {
  const p = proposal.payload;
  const status = String(proposal.computed.status);
  if (p.authority_class === "PROHIBITED") return "PROHIBITED. No approval path exists. Writes to OT levels 0 to 2 are never allowed.";
  if (status === "APPROVED" || status === "DENIED") return `${status} is final.`;
  if (status === "EXPIRED") return "EXPIRED is final. A new proposal is needed.";
  if (!ctx.at_branch_head) return "You are viewing a past cutoff. Decisions are possible only at the branch head.";
  if (ctx.branch.kind === "BASELINE") return "The baseline branch takes no decisions. Fork a branch to decide.";
  if (!ctx.persona.is_human) return "Only a person can approve.";
  if (p.proposer_actor_id === ctx.persona.actor_id) return "You proposed this. The proposer cannot approve.";
  if (p.approver_role !== ctx.persona.role) return `Needs the role ${String(p.approver_role)}. Your role is ${ctx.persona.role}.`;
  return null;
}

const CHECK_TEXT: Record<string, string> = {
  NOT_REQUIRED: "Not required for this action.",
  PRESENT: "Present at this cutoff.",
  NOT_ISSUED: "None issued at this cutoff.",
};

function AuthorityPanels({ proposal }: { proposal: AdmittedRecord }) {
  const c = proposal.computed;
  const kinds = [
    { cls: "auth-access", name: "Access Grant", owner: "Access and Grants", means: "May this role read the data and request or approve the action?", state: String(c.access_grant_check) },
    { cls: "auth-release", name: "Release Authorization", owner: "Lab and Quality", means: "May the lot be released for shipment? A passing assay alone does not grant this.", state: String(c.release_authorization_check) },
    { cls: "auth-permit", name: "Operational Permit", owner: "Maintenance and turnaround", means: "May the plant work proceed (LOTO, MOC, SIMOPS)?", state: String(c.operational_permit_check) },
  ];
  return (
    <div className="auth-grid">
      {kinds.map((k) => (
        <div key={k.name} className={`auth ${k.cls}`} data-authority={k.name} data-state={k.state}>
          <div className="auth-name">{k.name}</div>
          <div className="auth-owner">Owner: {k.owner}</div>
          <p>{k.means}</p>
          <StatePill state={k.state} /> <span className="small-meta">{CHECK_TEXT[k.state]}</span>
        </div>
      ))}
    </div>
  );
}

function ProposalCard({ proposal, snapshot, onDecide, handOff, go, open }: { proposal: AdmittedRecord; snapshot: Snapshot; onDecide: ApprovalsProps["onDecide"]; handOff: ViewProps["handOff"]; go: ViewProps["go"]; open: boolean }) {
  const ctx = snapshot.context;
  const p = proposal.payload;
  const [checked, setChecked] = useState(false);
  const status = String(proposal.computed.status);
  const blocker = approvalBlocker(proposal, ctx);
  const remaining = logicalRemaining(String(p.expires_at_utc), ctx.cutoff_utc);
  const needsOwnCheck = p.approval_tier === 2;
  const option = snapshot.records.find((r) => r.record_type === "option" && proposal.links.some((l) => l.rel === "PROPOSES" && l.to === r.record_id));
  const trail = snapshot.records.filter(
    (r) => ["action_authorization", "action_receipt", "writeback_step_receipt", "instruction"].includes(r.record_type) && r.record_id.includes(proposal.record_id),
  );
  return (
    <details className="proposal" open={open} data-proposal={proposal.record_id} data-status={status}>
      <summary>
        <StatePill state={status} />
        <span className="proposal-title">{String(p.title)}</span>
        <span className="muted small-meta">
          {String(p.authority_class)}{p.approval_tier ? ` · Tier ${String(p.approval_tier)}` : ""} · proposer {String(p.proposer_actor_id)} ({p.proposer_is_agent ? "agent" : "person"})
        </span>
      </summary>
      <dl className="facts">
        <div><dt>quantity</dt><dd>{formatNumber(Number(p.quantity))} {String(p.unit)}</dd></div>
        <div><dt>estimated margin effect</dt><dd>{p.estimated_margin_effect_usd === null ? <span className="muted">no estimate</span> : formatUsd(Number(p.estimated_margin_effect_usd), 0)}</dd></div>
        <div><dt>approver role</dt><dd>{p.approver_role ? String(p.approver_role) : <span className="muted">none</span>}</dd></div>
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
            <button type="button" className="btn-primary" disabled={needsOwnCheck && !checked} onClick={() => onDecide(proposal.record_id, "APPROVED")}>Approve</button>
            <button type="button" className="btn-secondary" onClick={() => onDecide(proposal.record_id, "DENIED")}>Deny</button>
            <span className="muted small-meta">Deciding as {ctx.persona.actor_id}, {ctx.persona.role}, assignment {ctx.persona.assignment_id}.</span>
          </>
        )}
      </div>
      {trail.length > 0 && (
        <>
          <h3>Decision trail</h3>
          {trail.map((r) => {
            const causeId = r.links.find((l) => l.rel === "BLOCKED_BY")?.to;
            const cause = causeId ? snapshot.records.find((x) => x.record_id === causeId) : undefined;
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

export function Approvals({ snapshot, go, handOff, focus, notice, onDecide }: ApprovalsProps) {
  const proposals = byType(snapshot, "action_proposal").sort((a, b) => (a.record_id < b.record_id ? -1 : 1));
  return (
    <Panel
      title="Approvals queue"
      sub="Agents and optimizers propose. A person with the required role decides. The proposer never approves, and nothing on this screen can write to OT levels 0 to 2."
    >
      {notice && <div className="alert-ok" role="status" data-notice>{notice}</div>}
      {proposals.length === 0 ? <UnresolvedBox /> : proposals.map((proposal) => (
        <ProposalCard key={proposal.record_id + String(proposal.computed.status)} proposal={proposal} snapshot={snapshot} onDecide={onDecide} handOff={handOff} go={go} open={focus === proposal.record_id || proposals.length === 1} />
      ))}
      <p className="muted small-meta">The queue lists only the proposals your role may read. It gives no count of any others.</p>
    </Panel>
  );
}
