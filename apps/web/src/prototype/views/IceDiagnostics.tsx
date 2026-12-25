import { formatNumber } from "../clock";
import { byType, Panel, StatePill, UnresolvedBox, Utc, type ViewProps } from "../ui";

interface TreeRow { path: string; level: string }
interface EdgeNode { edge_node: string; state: string; last_nbirth_utc: string; sequence_gaps_last_hour: number }
interface QualityCount { quality: string; encoding: string; tags: number }

export function IceDiagnostics({ snapshot }: ViewProps) {
  const uns = byType(snapshot, "ice_uns_hierarchy")[0];
  const spb = byType(snapshot, "ice_sparkplug_health")[0];
  const opc = byType(snapshot, "ice_opcua_health")[0];
  const classes = byType(snapshot, "ice_harmonization_class").sort((a, b) => Number(a.payload.class_number) - Number(b.payload.class_number));
  const issues = byType(snapshot, "ice_tag_issue");
  const conversions = byType(snapshot, "unit_conversion_edge");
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

      <Panel title="Tag-naming harmonization, six classes" sub="Shares are the #257 targets for non-canonical aliases. A tag with zero or several candidates fails closed to UNRESOLVED. There is no fuzzy merge.">
        <table className="data-table">
          <thead><tr><th>Class</th><th>Variation</th><th>Target share</th><th>Example native tag</th><th>Canonical tag</th><th>Mapped</th><th>UNRESOLVED</th></tr></thead>
          <tbody>
            {classes.map((c) => (
              <tr key={c.record_id} data-class={String(c.payload.class_number)}>
                <td>{String(c.payload.class_number)}</td><td>{String(c.payload.name)}</td><td>{String(c.payload.target_share_pct)}%</td>
                <td><code>{String(c.payload.example_native)}</code></td>
                <td>{c.payload.example_canonical ? <code>{String(c.payload.example_canonical)}</code> : <StatePill state="UNRESOLVED" />}</td>
                <td>{formatNumber(Number(c.payload.mapped))}</td><td>{formatNumber(Number(c.payload.unresolved))}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>

      <div className="two-col">
        <Panel title="Unmapped and failing tags">
          <table className="data-table">
            <thead><tr><th>Tag or node</th><th>Condition</th><th>Class</th><th>Detail</th></tr></thead>
            <tbody>
              {issues.map((i) => (
                <tr key={i.record_id}><td><code>{String(i.payload.native_id)}</code></td><td><StatePill state={String(i.payload.issue)} /></td><td>{String(i.payload.reason_class)}</td><td>{String(i.payload.detail)}</td></tr>
              ))}
            </tbody>
          </table>
        </Panel>
        <Panel title="Unit conversions" sub="Shown from the Crosswalk records. Review them on the Crosswalk screen.">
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
