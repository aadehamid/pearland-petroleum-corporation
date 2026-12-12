import { useState } from "react";
import { ApiError, authorizeProposal, executeProposal, submitProposal } from "../client/api";
import type { ActionProposal, ComparisonDetails, PolicyState, UserSession } from "../types/api";

interface PolicyQueueProps {
  token: string;
  session: UserSession;
  branchId: string;
  policyState: PolicyState | null;
  examples: ComparisonDetails["examples"];
  exampleLabel: string;
  sourceRevision?: string;
  setSourceRevision: (revision: string) => void;
  onRefresh: (receipt: string) => Promise<void>;
  onUnauthorized: () => void;
}

export function PolicyQueue({
  token,
  session,
  branchId,
  examples,
  exampleLabel,
  sourceRevision = "rev-1",
  setSourceRevision,
  policyState,
  onRefresh,
  onUnauthorized,
}: PolicyQueueProps) {
  const [feedback, setFeedback] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  const approvals = policyState?.authorizations ?? [];
  const authByProposal = new Map(approvals.map((a) => [a.proposal_id, a]));
  const myApprovals = new Map(
    approvals.filter((a) => a.approver_id === session.user_id).map((a) => [a.proposal_id, a]),
  );
  const receiptByProposal = new Map(
    (policyState?.receipts ?? []).map((r) => [r.proposal_id, r]),
  );

  const handleApiError = (err: unknown, prefix = "") => {
    if (err instanceof ApiError && err.status === 401) {
      onUnauthorized();
      return;
    }
    const text = err instanceof ApiError ? err.message : String(err);
    setFeedback({ kind: "err", text: prefix ? `${prefix}${text}` : text });
  };

  const handleSubmitSample = async (kind: "tier1" | "prohibited") => {
    setBusy(true);
    setFeedback(null);
    const suffix = Date.now().toString(36).toUpperCase();
    try {
      const proposalId = (kind === "tier1" ? "PROP-UI-" : "PROP-PROHIB-") + suffix;
      const res = await submitProposal(token, {
        ...examples[kind],
        proposal_id: proposalId,
        branch_id: branchId,
        expected_source_revision: sourceRevision.trim() || "rev-1",
      });
      const receipt = `Submitted ${proposalId}: authority ${String(res.authority_class)}, result ${String(res.policy_result)}.`;
      setFeedback({ kind: "ok", text: receipt });
      await onRefresh(receipt);
    } catch (err) {
      handleApiError(err);
    } finally {
      setBusy(false);
    }
  };

  const handleAuthorize = async (prop: ActionProposal) => {
    setBusy(true);
    setFeedback(null);
    const authId = `AUTH-${prop.proposal_id}-${Date.now().toString(36).toUpperCase()}`;
    try {
      await authorizeProposal(token, prop.proposal_id, {
        auth_id: authId,
        branch_id: prop.branch_id,
        payload_digest: prop.payload_digest,
      });
      const receipt = `Authorized ${prop.proposal_id} as ${session.roles.join(", ")}.`;
      setFeedback({ kind: "ok", text: receipt });
      await onRefresh(receipt);
    } catch (err) {
      handleApiError(err, "Denied: ");
    } finally {
      setBusy(false);
    }
  };

  const handleExecute = async (prop: ActionProposal, authId: string | null) => {
    setBusy(true);
    setFeedback(null);
    const idem = `EXEC-${prop.proposal_id}-${Date.now().toString(36).toUpperCase()}`;
    try {
      const res = await executeProposal(token, prop.proposal_id, {
        idempotency_key: idem,
        auth_id: authId,
        branch_id: prop.branch_id,
        payload: prop.payload,
        current_source_revision: sourceRevision.trim(),
      });
      const receipt = `Execution result for ${prop.proposal_id}: ${String(res.status)}.`;
      setFeedback({ kind: "ok", text: receipt });
      await onRefresh(receipt);
    } catch (err) {
      handleApiError(err, "Denied: ");
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="panel">
      <div className="panel-header">
        <div>
          <h2>Consequential Action Policy Gate (ADR-0056 / PO-10)</h2>
          <p className="muted">
            Policy version <code>{policyState?.policy_version ?? "1.0.0"}</code>. Server-side ACID
            enforcement: proposer cannot approve, agents cannot approve, and PROHIBITED actions
            stay DENIED.
          </p>
        </div>
        <div className="action-row">
          <label className="control-group">
            <span>Current Source Revision</span>
            <input
              type="text"
              value={sourceRevision}
              onChange={(e) => setSourceRevision(e.target.value)}
            />
          </label>
          <button
            type="button"
            className="btn-primary"
            disabled={busy}
            onClick={() => void handleSubmitSample("tier1")}
          >
            {exampleLabel}
          </button>
          <button
            type="button"
            className="btn-secondary"
            disabled={busy}
            onClick={() => void handleSubmitSample("prohibited")}
          >
            Test PROHIBITED Action
          </button>
        </div>
      </div>

      {feedback && (
        <div className={feedback.kind === "ok" ? "alert-ok" : "alert-error"}>{feedback.text}</div>
      )}

      <div className="table-wrap">
        <table className="data-table">
          <thead>
            <tr>
              <th>Proposal</th>
              <th>Action</th>
              <th>Authority</th>
              <th>Required Approver</th>
              <th>Proposer</th>
              <th>State</th>
              <th>Controls</th>
            </tr>
          </thead>
          <tbody>
            {(policyState?.proposals ?? []).map((p) => {
              const auth = authByProposal.get(p.proposal_id);
              const receipt = receiptByProposal.get(p.proposal_id);
              const mine = p.authority_class === "REQUIRE_APPROVAL" ? myApprovals.get(p.proposal_id) : undefined;
              const canExecute = p.authority_class === "AUTO_EXECUTE"
                ? session.user_id === p.proposer_id || session.roles.includes("VP Supply and Operations")
                : mine && !session.is_agent && session.user_id !== p.proposer_id &&
                  mine.approver_role === p.required_approver_role && session.roles.includes(mine.approver_role);
              const badgeCls =
                p.authority_class === "PROHIBITED"
                  ? "badge-danger"
                  : p.authority_class === "ESCALATE"
                    ? "badge-status-warn"
                    : "badge-auth-tier";
              return (
                <tr key={p.proposal_id}>
                  <td>
                    <code>{p.proposal_id}</code>
                    <div className="muted small-meta">
                      {p.branch_id} · exp rev {p.expected_source_revision}
                    </div>
                  </td>
                  <td>{p.action_type}</td>
                  <td>
                    <span className={`badge ${badgeCls}`}>{p.authority_class}</span>
                    {p.required_tier !== null && (
                      <div className="muted small-meta">Tier {p.required_tier}</div>
                    )}
                  </td>
                  <td>{p.required_approver_role ?? "None"}</td>
                  <td>
                    <code>{p.proposer_id}</code>
                    {p.proposer_is_agent ? " (Agent)" : " (Human)"}
                  </td>
                  <td>
                    {receipt
                      ? `EXECUTED (${receipt.idempotency_key})`
                      : auth
                        ? `AUTHORIZED (${auth.approver_role})`
                        : p.policy_result}
                  </td>
                  <td>
                    <div className="action-row">
                      {!auth && !receipt && (
                        <button
                          type="button"
                          className="btn-secondary"
                          disabled={busy}
                          onClick={() => void handleAuthorize(p)}
                        >
                          Authorize
                        </button>
                      )}
                      {!receipt && canExecute && (
                        <button
                          type="button"
                          className="btn-primary"
                          disabled={busy}
                          onClick={() => void handleExecute(p, mine?.auth_id ?? null)}
                        >
                          Execute
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              );
            })}
            {(policyState?.proposals ?? []).length === 0 && (
              <tr>
                <td colSpan={7} className="muted">
                  No proposals recorded on this branch yet.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}
