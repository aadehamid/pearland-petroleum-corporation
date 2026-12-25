import { formatNumber } from "../clock";
import { isQuotedFact, type Snapshot } from "../contracts";
import { byType, Panel, StatePill, UnresolvedBox, Utc, type ViewProps } from "../ui";
import { CanonicalRef } from "./Crosswalk";

interface TreeRow { path: string; level: string }
interface EdgeNode { edge_node: string; state: string; last_nbirth_utc: string; sequence_gaps_last_hour: number }
interface QualityCount { quality: string; encoding: string; tags: number }

export interface IdentityRow {
  native_id: string;
  ice_class: number;
  /** TARGET_NOT_VISIBLE: one assertion is accepted, and this reader's response does not resolve its target. */
  state: "MAPPED" | "UNRESOLVED" | "TARGET_NOT_VISIBLE";
  detail: string;
  canonical_ref: unknown;
}

/**
 * Identity state per native tag identifier, read only from the Crosswalk Assertions the server
 * admitted for this reader, with the branch's steward decisions already applied. No ICE record
 * restates a mapping, so a reader without identity access gets an empty list.
 */
export function identityRows(snapshot: Snapshot): IdentityRow[] {
  const byNative = new Map<string, ReturnType<typeof byType>>();
  for (const a of byType(snapshot, "crosswalk_assertion")) {
    if (typeof a.payload.ice_class !== "number") continue;
    // The server's key for the group: source system, namespace and native identifier.
    const key = String(a.computed.conflict_key);
    byNative.set(key, [...(byNative.get(key) ?? []), a]);
  }
  return [...byNative.values()].sort((a, b) => (String(a[0].payload.native_id) < String(b[0].payload.native_id) ? -1 : 1)).map((group) => {
    const native = String(group[0].payload.native_id);
    const count = (status: string) => group.filter((a) => a.payload.status === status).length;
    const accepted = group.filter((a) => a.payload.status === "ACCEPTED");
    const open = count("PROPOSED") + count("CONFLICT");
    const decided = accepted.length === 1 && open === 0;
    // A tag counts as mapped only when the response this reader got resolves the reference. An
    // accepted assertion whose target the reader may not see is a state of its own, with no detail.
    const mapped = decided && isQuotedFact(accepted[0].payload.canonical_ref);
    const parts = [
      accepted.length > 0 ? `${accepted.length} accepted` : "",
      count("CONFLICT") > 0 ? `${count("CONFLICT")} in conflict` : "",
      count("PROPOSED") > 0 ? `${count("PROPOSED")} proposed, awaiting the steward` : "",
      count("REJECTED") > 0 ? `${count("REJECTED")} rejected` : "",
      count("SUPERSEDED") > 0 ? `${count("SUPERSEDED")} superseded (retired identifier)` : "",
    ].filter(Boolean);
    return {
      native_id: native,
      ice_class: Number(group[0].payload.ice_class),
      state: mapped ? "MAPPED" : decided ? "TARGET_NOT_VISIBLE" : "UNRESOLVED",
      detail: decided && !mapped ? "" : `Assertions: ${parts.join(", ")}.`,
      canonical_ref: mapped ? accepted[0].payload.canonical_ref : null,
    };
  });
}

export function IceDiagnostics({ snapshot, go }: ViewProps) {
  const uns = byType(snapshot, "ice_uns_hierarchy")[0];
  const spb = byType(snapshot, "ice_sparkplug_health")[0];
  const opc = byType(snapshot, "ice_opcua_health")[0];
  const classes = byType(snapshot, "ice_harmonization_class").sort((a, b) => Number(a.payload.class_number) - Number(b.payload.class_number));
  const issues = byType(snapshot, "ice_tag_issue");
  const conversions = byType(snapshot, "unit_conversion_edge");
  const identity = identityRows(snapshot);
  const mayReadIdentity = byType(snapshot, "crosswalk_assertion").length > 0;
  if (!uns && !spb && !opc && classes.length === 0) {
    return <Panel title="ICE diagnostics (read-only)"><UnresolvedBox /></Panel>;
  }
  return (
    <>
      <div className="readonly-banner" data-readonly>
        Read-only. OT levels 0 to 2 are one-way into PPC. This screen has no control that writes to a tag, setpoint, alarm or interlock.
      </div>
      <div className="two-col">
        <Panel title="UNS hierarchy" sub="Enterprise, site, area, unit, equipment, tag.">
          {uns ? (
            <ul className="tree">
              {(uns.payload.tree as TreeRow[]).map((row) => (
                <li key={row.path} style={{ paddingLeft: `${(row.path.split("/").length - 1) * 16}px` }}>
                  <code>{row.path.split("/").pop()}</code> <span className="muted small-meta">{row.level}</span>
                </li>
              ))}
            </ul>
          ) : <UnresolvedBox />}
        </Panel>
        <div>
          <Panel title="Sparkplug B health" sub={spb ? <>Group <code>{String(spb.payload.group_id)}</code></> : undefined}>
            {spb ? (
              <table className="data-table">
                <thead><tr><th>Edge node</th><th>State</th><th>Last NBIRTH</th><th>Sequence gaps, last hour</th></tr></thead>
                <tbody>
                  {(spb.payload.edge_nodes as EdgeNode[]).map((n) => (
                    <tr key={n.edge_node}><td><code>{n.edge_node}</code></td><td><StatePill state={n.state} /></td><td><Utc at={n.last_nbirth_utc} /></td><td>{n.sequence_gaps_last_hour}</td></tr>
                  ))}
                </tbody>
              </table>
            ) : <UnresolvedBox />}
          </Panel>
          <Panel title="OPC UA health" sub={opc ? <>{String(opc.payload.endpoint)} · session <StatePill state={String(opc.payload.session_state)} /></> : undefined}>
            {opc ? (
              <table className="data-table">
                <thead><tr><th>Quality</th><th>Status code</th><th>Tags</th></tr></thead>
                <tbody>
                  {(opc.payload.quality_counts as QualityCount[]).map((q) => (
                    <tr key={q.quality}><td><StatePill state={q.quality} /></td><td><code>{q.encoding}</code></td><td>{formatNumber(q.tags)}</td></tr>
                  ))}
                </tbody>
              </table>
            ) : <UnresolvedBox />}
          </Panel>
        </div>
      </div>

      <Panel
        title="Tag-naming harmonization, six classes"
        sub="Shares are the #257 targets for non-canonical aliases. The counts come from the Crosswalk Assertions this role may see, with steward decisions on this branch applied. A tag counts as mapped only when this role's view resolves its canonical tag. A tag with zero or several candidates fails closed to UNRESOLVED. There is no fuzzy merge."
      >
        <table className="data-table">
          <thead><tr><th>Class</th><th>Variation</th><th>Target share</th><th>Identifiers mapped</th><th>Accepted, target not visible to this role</th><th>Identifiers UNRESOLVED</th></tr></thead>
          <tbody>
            {classes.map((c) => {
              const rows = identity.filter((r) => r.ice_class === Number(c.payload.class_number));
              return (
                <tr key={c.record_id} data-class={String(c.payload.class_number)}>
                  <td>{String(c.payload.class_number)}</td><td>{String(c.payload.name)}</td><td>{String(c.payload.target_share_pct)}%</td>
                  {mayReadIdentity ? (
                    <><td data-mapped>{rows.filter((r) => r.state === "MAPPED").length}</td><td data-target-not-visible>{rows.filter((r) => r.state === "TARGET_NOT_VISIBLE").length}</td><td data-unresolved>{rows.filter((r) => r.state === "UNRESOLVED").length}</td></>
                  ) : (
                    <><td><StatePill state="UNRESOLVED" /></td><td><StatePill state="UNRESOLVED" /></td><td><StatePill state="UNRESOLVED" /></td></>
                  )}
                </tr>
              );
            })}
          </tbody>
        </table>
      </Panel>

      <Panel
        title="Identity state of native tags"
        sub="Read from Crosswalk Assertions. Only IDENTITY_STEWARD decides them, on the Crosswalk review screen."
        aside={<button type="button" className="btn-secondary" data-open-crosswalk onClick={() => go("crosswalk")}>Open Crosswalk review</button>}
      >
        {identity.length === 0 ? <UnresolvedBox /> : (
          <table className="data-table">
            <thead><tr><th>Native tag</th><th>Class</th><th>State</th><th>Canonical tag</th><th>Detail</th></tr></thead>
            <tbody>
              {identity.map((r) => (
                <tr key={r.native_id} data-identity={r.native_id} data-state={r.state}>
                  <td><code>{r.native_id}</code></td><td>{r.ice_class}</td><td><StatePill state={r.state === "TARGET_NOT_VISIBLE" ? "ACCEPTED, target not visible to this role" : r.state} /></td>
                  <td>{r.state === "MAPPED" ? <CanonicalRef value={r.canonical_ref} /> : <StatePill state="UNRESOLVED" />}</td>
                  <td>{r.detail}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Panel>

      <div className="two-col">
        <Panel title="Failing tags and nodes" sub="Telemetry conditions from the OT records. Identity conditions are in the panel above.">
          {issues.length === 0 ? <UnresolvedBox /> : <table className="data-table">
            <thead><tr><th>Tag or node</th><th>Condition</th><th>Class</th><th>Detail</th></tr></thead>
            <tbody>
              {issues.map((i) => (
                <tr key={i.record_id}><td><code>{String(i.payload.native_id)}</code></td><td><StatePill state={String(i.payload.issue)} /></td><td>{String(i.payload.reason_class)}</td><td>{String(i.payload.detail)}</td></tr>
              ))}
            </tbody>
          </table>}
        </Panel>
        <Panel title="Unit conversions" sub="Shown from the Crosswalk records. Use Open Crosswalk review above to see them with their basis.">
          {conversions.length === 0 ? <UnresolvedBox /> : (
            <table className="data-table">
              <thead><tr><th>From</th><th>To</th><th>Factor</th><th>Example</th></tr></thead>
              <tbody>
                {conversions.map((c) => (
                  <tr key={c.record_id}><td><code>{String(c.payload.from_unit)}</code></td><td><code>{String(c.payload.to_unit)}</code></td><td><code>{String(c.payload.factor)}</code></td><td>{String(c.payload.example)}</td></tr>
                ))}
              </tbody>
            </table>
          )}
        </Panel>
      </div>
    </>
  );
}
