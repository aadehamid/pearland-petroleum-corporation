import { useState } from "react";
import { ApiError, authorizeProposal, executeProposal, submitProposal } from "../client/api";
import type { ActionProposal, PolicyState, UserSession } from "../types/api";

interface PolicyQueueProps {
  token: string;
  session: UserSession;
  branchId: string;
  policyState: PolicyState | null;
  onRefresh: () => Promise<void>;
  onUnauthorized: () => void;
}

export function PolicyQueue({
  token,
  session,
  branchId,
  policyState,
  onRefresh,
  onUnauthorized,
}: PolicyQueueProps) {
  const [feedback, setFeedback] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [sourceRevision, setSourceRevision] = useState("rev-1");

  const authByProposal = new Map(
    (policyState?.authorizations ?? []).map((a) => [a.proposal_id, a]),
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
      if (kind === "tier1") {
        const res = await submitProposal(token, {
          proposal_id: `PROP-UI-${suffix}`,
          branch_id: branchId,
          action_type: "feed_rate_change_inside_envelope",
          payload: {
            unit: "4B",
            baseline_feed_bbl_per_day: 30000,
            feed_bbl_per_day: 28500,
            rate_change_bbl_per_day: 1500,
            rate_change_pct: 5.0,
          },
          metrics: {
            margin_effect_usd: 185000,
            rate_change_bbl_per_day: 1500,
            rate_change_pct: 5.0,
          },
          expected_source_revision: sourceRevision.trim() || "rev-1",
        });
        setFeedback({
          kind: "ok",
          text: `Submitted PROP-UI-${suffix}: authority ${String(res.authority_class)}, result ${String(res.policy_result)}.`,
        });
      } else {
        const res = await submitProposal(token, {
          proposal_id: `PROP-PROHIB-${suffix}`,
          branch_id: branchId,
          action_type: "release_lot_from_quality_hold",
          payload: { lot_id: "LOT-44" },
          metrics: { margin_effect_usd: 1000 },
          expected_source_revision: sourceRevision.trim() || "rev-1",
        });
        setFeedback({
          kind: "ok",
          text: `Submitted PROP-PROHIB-${suffix}: authority ${String(res.authority_class)}, result ${String(res.policy_result)}.`,
        });
      }
      await onRefresh();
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
      setFeedback({ kind: "ok", text: `Authorized ${prop.proposal_id} as ${session.roles.join(", ")}.` });
      await onRefresh();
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
      setFeedback({ kind: "ok", text: `Execution result for ${prop.proposal_id}: ${String(res.status)}.` });
      await onRefresh();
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
            Submit Tier 1 HCU Setpoint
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
                      {!receipt && (
                        <button
                          type="button"
                          className="btn-primary"
                          disabled={busy}
                          onClick={() => void handleExecute(p, auth?.auth_id ?? null)}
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
