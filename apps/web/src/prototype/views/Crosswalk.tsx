import { isQuotedFact, type AdmittedRecord } from "../contracts";
import { byType, Panel, StatePill, UnresolvedBox, Utc, type ViewProps } from "../ui";

export interface CrosswalkProps extends ViewProps {
  notice: string | null;
  /** False when the notice reports a refusal or a failed request. */
  noticeOk?: boolean;
  /** A decision request is in flight. */
  busy?: boolean;
  onDecide: (assertionId: string, decision: "ACCEPTED" | "REJECTED") => void;
}

/** The canonical identifier the server returned, or the UNRESOLVED pill. The server withholds it from a reader who may not see the target record. */
export function CanonicalRef({ value }: { value: unknown }) {
  return isQuotedFact(value) ? <code>{String(value.value)}</code> : <StatePill state="UNRESOLVED" />;
}

function AssertionRow({ a, isSteward, atHead, busy, onDecide }: { a: AdmittedRecord; isSteward: boolean; atHead: boolean; busy: boolean; onDecide: CrosswalkProps["onDecide"] }) {
  const p = a.payload;
  const open = p.status === "PROPOSED" || p.status === "CONFLICT";
  return (
    <tr data-assertion={a.record_id} data-status={String(p.status)}>
      <td><code>{a.record_id}</code></td>
      <td>{String(p.source_system)}<div className="muted small-meta">{String(p.source_namespace)}</div></td>
      <td><code>{String(p.native_id)}</code></td>
      <td><code>{String(p.mapping_relation)}</code></td>
      <td><CanonicalRef value={p.canonical_ref} /></td>
      <td><Utc at={String(p.valid_from_utc)} /> to {p.valid_to_utc ? <Utc at={String(p.valid_to_utc)} /> : "open"}</td>
      <td><StatePill state={String(p.status)} /></td>
      <td>{p.steward_ref ? String(p.steward_ref) : <span className="muted">none</span>}<div className="muted small-meta">{String(p.evidence_ref)}</div></td>
      <td>
        {open && isSteward && atHead && (
          <>
            <button type="button" className="btn-primary" disabled={busy} onClick={() => onDecide(a.record_id, "ACCEPTED")}>Accept</button>{" "}
            <button type="button" className="btn-secondary" disabled={busy} onClick={() => onDecide(a.record_id, "REJECTED")}>Reject</button>
          </>
        )}
        {open && isSteward && !atHead && <span className="muted small-meta">Past view. Decisions are possible only at the branch head.</span>}
        {open && !isSteward && <span className="muted small-meta">Only IDENTITY_STEWARD decides.</span>}
      </td>
    </tr>
  );
}

export function Crosswalk({ snapshot, notice, noticeOk = true, busy = false, onDecide }: CrosswalkProps) {
  const assertions = byType(snapshot, "crosswalk_assertion");
  const conversions = byType(snapshot, "unit_conversion_edge");
  const isSteward = snapshot.context.persona.role === "IDENTITY_STEWARD";
  if (assertions.length === 0 && conversions.length === 0) {
    return <Panel title="Crosswalk and UNRESOLVED review"><UnresolvedBox /></Panel>;
  }
  // The server marks each assertion whose native identifier has competing targets. A group stays
  // here until one member is ACCEPTED and every other one is REJECTED, whatever the order of decisions.
  const groups = new Map<string, AdmittedRecord[]>();
  for (const a of assertions) {
    if (a.computed.conflict_state === "OPEN") {
      const key = String(a.payload.native_id);
      groups.set(key, [...(groups.get(key) ?? []), a]);
    }
  }
  return (
    <>
      <Panel
        title="UNRESOLVED identity conflicts"
        sub="A native identifier with zero accepted targets, or more than one candidate, fails closed to UNRESOLVED. No confidence score settles a conflict. Agents may propose and never accept."
      >
        {notice && <div className={noticeOk ? "alert-ok" : "alert-error"} role={noticeOk ? "status" : "alert"} data-notice>{notice}</div>}
        {groups.size === 0 ? <p className="muted">No open conflict is visible to this role at this cutoff.</p> : [...groups.entries()].map(([native, rows]) => (
          <div key={native} className="conflict" data-conflict={native}>
            <div><StatePill state="UNRESOLVED" /> Native identifier <code>{native}</code> has {rows.length} candidate targets. Consumers receive UNRESOLVED for this identifier until the steward decides.</div>
            <ul>{rows.map((r) => <li key={r.record_id}><code>{r.record_id}</code> <StatePill state={String(r.payload.status)} /> maps it to <CanonicalRef value={r.payload.canonical_ref} /> ({String(r.payload.tag_class)})</li>)}</ul>
          </div>
        ))}
      </Panel>
      <Panel
        title="Crosswalk Assertions"
        sub="Each row is a reified, effective-dated record that links a native identifier to a canonical PPC reference with a typed relation. owl:sameAs is never used."
        aside={<span className="pill pill-warn">{isSteward ? "You hold IDENTITY_STEWARD (SYNTHETIC)" : "Read-only for your role"}</span>}
      >
        <table className="data-table">
          <thead><tr><th>Assertion</th><th>Source</th><th>Native id</th><th>Relation</th><th>Canonical reference</th><th>Valid</th><th>Status</th><th>Steward and evidence</th><th></th></tr></thead>
          <tbody>{assertions.map((a) => <AssertionRow key={a.record_id} a={a} isSteward={isSteward} atHead={snapshot.context.at_branch_head} busy={busy} onDecide={onDecide} />)}</tbody>
        </table>
      </Panel>
      <Panel title="Unit conversion edges" sub="A conversion is an explicit edge with a factor. It is never an identity link.">
        <table className="data-table">
          <thead><tr><th>Edge</th><th>From</th><th>To</th><th>Factor</th><th>Worked example</th><th>Basis</th></tr></thead>
          <tbody>
            {conversions.map((c) => (
              <tr key={c.record_id} data-conversion={c.record_id}>
                <td><code>{c.record_id}</code></td><td><code>{String(c.payload.from_unit)}</code></td><td><code>{String(c.payload.to_unit)}</code></td>
                <td><code>{String(c.payload.factor)}</code></td><td>{String(c.payload.example)}</td><td>{String(c.payload.basis_note)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>
    </>
  );
}
