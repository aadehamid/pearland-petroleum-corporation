import { formatNumber, formatUsd } from "../clock";
import type { BranchComparison, Lookup } from "../contracts";
import { byType, Panel, ProvBadge, StatePill, UnresolvedBox, Utc, type ViewProps } from "../ui";

export interface BranchesProps extends ViewProps {
  comparison: Lookup<BranchComparison> | null;
  compareWith: string;
  onCompare: (branchId: string) => void;
  onSwitch: (branchId: string) => void;
}

function Cell({ cell, unit }: { cell: BranchComparison["rows"][number]["left"]; unit: string }) {
  if (cell.status === "UNRESOLVED") return <StatePill state="UNRESOLVED" />;
  const v = cell.value.value;
  return (
    <>
      {unit === "USD" ? formatUsd(v) : `${formatNumber(v)} ${unit}`} <ProvBadge cls={cell.value.provenance_class} />
    </>
  );
}

export function Branches({ snapshot, comparison, compareWith, onCompare, onSwitch }: BranchesProps) {
  const ctx = snapshot.context;
  const statuses = byType(snapshot, "branch_status");
  const others = ctx.available_branches.filter((b) => b.branch_id !== ctx.branch.branch_id);
  return (
    <>
      <Panel title="Branches" sub="A Branch is an isolated scenario history forked from a committed checkpoint. Closed history from July 2025 through March 2028 is immutable.">
        <table className="data-table">
          <thead>
            <tr><th>Branch</th><th>Kind</th><th>Parent and fork</th><th>Tier</th><th>Head</th><th></th></tr>
          </thead>
          <tbody>
            {ctx.available_branches.map((b) => (
              <tr key={b.branch_id} className={b.branch_id === ctx.branch.branch_id ? "row-active" : undefined}>
                <td><code>{b.branch_id}</code><div className="muted small-meta">{b.label}</div></td>
                <td>{b.kind}</td>
                <td>{b.parent_branch_id ? <><code>{b.parent_branch_id}</code> at {b.fork_at_utc && <Utc at={b.fork_at_utc} />}</> : <span className="muted">none</span>}</td>
                <td>{b.fidelity_tier}</td>
                <td><Utc at={b.head_utc} /></td>
                <td>
                  {b.branch_id === ctx.branch.branch_id ? <StatePill state="ACTIVE in this view" /> : (
                    <button type="button" className="btn-secondary" onClick={() => onSwitch(b.branch_id)}>Switch to this branch</button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>

      <Panel title="Checkpoint and write-back state" sub="One atomic composite SHA-256 checkpoint manifest seals the kernel and its companions for each Branch.">
        {statuses.length === 0 ? <UnresolvedBox /> : statuses.map((s) => {
          const p = s.payload;
          const sealed = p.sealed_components as Record<string, string>;
          return (
            <article key={s.record_id} className="rcard">
              <header>
                <div>
                  <div className="rcard-title">{String(p.title)}</div>
                  <div className="rcard-meta"><code>{String(p.about_branch_id)}</code> · checkpoint at <Utc at={String(p.checkpoint_at_utc)} /></div>
                </div>
                <StatePill state={String(p.state)} />
              </header>
              <dl className="facts">
                <div><dt>checkpoint manifest</dt><dd><code>{String(p.checkpoint_manifest_sha256).slice(0, 16)}…</code></dd></div>
                <div><dt>sealed components</dt><dd>{Object.entries(sealed).map(([k, v]) => <span key={k} className="seal">{k.replace(/_/g, " ")} <StatePill state={v} /></span>)}</dd></div>
                <div><dt>headless write-back</dt><dd>{String(p.writeback)}{p.staged_drafts !== undefined ? ` · ${String(p.staged_drafts)} staged draft(s)` : ""}</dd></div>
                <div><dt>promotion</dt><dd>{String(p.promotion)}</dd></div>
              </dl>
              {p.state !== "CLOSED_HISTORY_IMMUTABLE" && (
                <button type="button" className="btn-secondary" disabled title="Promotion is a separate human-governed step outside this screen.">Promote to baseline (not available here)</button>
              )}
            </article>
          );
        })}
      </Panel>

      <Panel title="Read-only comparison" sub="Each branch is read at its own bound cutoff, shown in its column. A branch whose head is earlier than the requested cutoff is read at its head. Nothing on this panel writes.">
        <label className="control-group">
          <span>Compare <code>{ctx.branch.branch_id}</code> with</span>
          <select value={compareWith} onChange={(e) => onCompare(e.target.value)}>
            <option value="">Choose a branch</option>
            {others.map((b) => <option key={b.branch_id} value={b.branch_id}>{b.branch_id}</option>)}
          </select>
        </label>
        {comparison === null ? null : comparison.status === "UNRESOLVED" ? <UnresolvedBox /> : (
          <table className="data-table">
            <thead>
              <tr>
                <th>KPI</th>
                <th data-side="left"><code>{comparison.value.left_branch_id}</code><div className="small-meta">read at <Utc at={comparison.value.left_cutoff_utc} /></div></th>
                <th data-side="right"><code>{comparison.value.right_branch_id}</code><div className="small-meta">read at <Utc at={comparison.value.right_cutoff_utc} /></div></th>
              </tr>
            </thead>
            <tbody>
              {comparison.value.rows.length === 0 && <tr><td colSpan={3}><UnresolvedBox /></td></tr>}
              {comparison.value.rows.map((row) => (
                <tr key={row.kpi}><td>{row.kpi}</td><td><Cell cell={row.left} unit={row.unit} /></td><td><Cell cell={row.right} unit={row.unit} /></td></tr>
              ))}
            </tbody>
          </table>
        )}
      </Panel>
    </>
  );
}
