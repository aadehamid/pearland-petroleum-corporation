import { useState } from "react";
import { ApiError, createInvestigation, transitionInvestigation } from "../client/api";
import type { SavedInvestigation } from "../types/api";

interface InvestigationsPanelProps {
  token: string;
  branchId: string;
  cutoffUtc: string;
  investigations: SavedInvestigation[];
  onRefresh: (receipt: string) => Promise<void>;
  onUnauthorized: () => void;
}

const NEXT_STATUSES: Record<SavedInvestigation["lifecycle_status"], string[]> = {
  OPEN: ["SAVED", "DISCARDED"],
  SAVED: ["SUBMITTED_FOR_REVIEW", "CLOSED", "DISCARDED"],
  SUBMITTED_FOR_REVIEW: ["CLOSED"],
  CLOSED: [],
  DISCARDED: [],
};

export function InvestigationsPanel({
  token,
  branchId,
  cutoffUtc,
  investigations,
  onRefresh,
  onUnauthorized,
}: InvestigationsPanelProps) {
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  const handleErr = (err: unknown) => {
    if (err instanceof ApiError && err.status === 401) {
      onUnauthorized();
      return;
    }
    setMsg({ kind: "err", text: err instanceof ApiError ? err.message : String(err) });
  };

  const handlePinCurrent = async () => {
    setBusy(true);
    setMsg(null);
    const suffix = Date.now().toString(36).toUpperCase();
    try {
      const inv = await createInvestigation(token, {
        investigation_id: `INV-${suffix}`,
        request_id: `REQ-${suffix}`,
        branch_id: branchId,
        cutoff_utc: cutoffUtc,
      });
      const receipt = `Pinned ${inv.investigation_id} (SHA-256 ${inv.snapshot_sha256.slice(0, 12)}).`;
      setMsg({ kind: "ok", text: receipt });
      await onRefresh(receipt);
    } catch (err) {
      handleErr(err);
    } finally {
      setBusy(false);
    }
  };

  const handleTransition = async (id: string, target: string) => {
    setBusy(true);
    setMsg(null);
    try {
      await transitionInvestigation(token, id, target);
      const receipt = `Transitioned ${id} to ${target}.`;
      setMsg({ kind: "ok", text: receipt });
      await onRefresh(receipt);
    } catch (err) {
      handleErr(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="panel">
      <div className="panel-header">
        <div>
          <h2>Saved As-Of Investigations (PPC-UX-001 / INFO-001)</h2>
          <p className="muted">
            Each saved investigation pins branch, reader role, cutoff, and release IDs so later
            refreshes never alter its snapshot digest.
          </p>
        </div>
        <button type="button" className="btn-primary" disabled={busy} onClick={() => void handlePinCurrent()}>
          Pin Current View as Investigation
        </button>
      </div>

      {msg && <div className={msg.kind === "ok" ? "alert-ok" : "alert-error"}>{msg.text}</div>}

      <div className="table-wrap">
        <table className="data-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>Status</th>
              <th>Branch & Cutoff</th>
              <th>Pinned Releases</th>
              <th>Snapshot SHA-256</th>
              <th>Lifecycle Actions</th>
            </tr>
          </thead>
          <tbody>
            {investigations.map((inv) => (
              <tr key={inv.investigation_id}>
                <td>
                  <code>{inv.investigation_id}</code>
                </td>
                <td>
                  <span className="badge badge-neutral">{inv.lifecycle_status}</span>
                </td>
                <td>
                  <code>{inv.branch_id}</code>
                  <div className="muted small-meta">{inv.cutoff_utc}</div>
                </td>
                <td>
                  <code>{inv.pinned_release_ids.join(", ")}</code>
                </td>
                <td>
                  <code>{inv.snapshot_sha256.slice(0, 16)}</code>
                </td>
                <td>
                  <div className="action-row">
                    {NEXT_STATUSES[inv.lifecycle_status].map((nxt) => (
                      <button
                        key={nxt}
                        type="button"
                        className="btn-secondary"
                        disabled={busy}
                        onClick={() => void handleTransition(inv.investigation_id, nxt)}
                      >
                        {nxt}
                      </button>
                    ))}
                    {NEXT_STATUSES[inv.lifecycle_status].length === 0 && (
                      <span className="muted small-meta">Terminal</span>
                    )}
                  </div>
                </td>
              </tr>
            ))}
            {investigations.length === 0 && (
              <tr>
                <td colSpan={6} className="muted">
                  No investigations saved for your role yet.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}
