import { formatNumber } from "../clock";
import { byType, Panel, StatePill, UnresolvedBox, Utc, type ViewProps } from "../ui";

export function Resilience({ snapshot }: ViewProps) {
  const health = byType(snapshot, "service_health");
  const tails = byType(snapshot, "backup_tail");
  const drift = byType(snapshot, "verification_drift");
  const gates = byType(snapshot, "semantic_gate").sort((a, b) => Number(a.payload.gate_number) - Number(b.payload.gate_number));
  const loss = byType(snapshot, "rdf_lpg_loss_report")[0];
  const manifest = byType(snapshot, "bundle_manifest")[0];
  if (health.length + tails.length + drift.length + gates.length === 0) {
    return <Panel title="Operational resilience and verification status"><UnresolvedBox /></Panel>;
  }
  const gaps = tails.filter((t) => t.payload.state === "RECOVERY_GAP");
  const drifting = drift.filter((d) => d.payload.state === "VERIFICATION_DRIFT");
  const engines = ["pyshacl", "oxigraph_sparql", "relate_cypher"];
  const unfinished = gates.filter((g) => engines.some((e) => g.payload[e] !== "PASS"));
  const hosts = [...new Set(health.map((h) => String(h.payload.host)))];
  return (
    <>
      <Panel title="Open conditions" sub="Each condition below withholds a claim or pauses an action until someone resolves it. These are mock statuses, not readings from a live host.">
        {gaps.map((g) => (
          <div key={g.record_id} className="alert-error" data-alert="RECOVERY_GAP">
            <strong>RECOVERY_GAP</strong> · {String(g.payload.store)} · {formatNumber(Number(g.payload.missing_tail))} sequence numbers missing from the shipped tail. {String(g.payload.consequence)}
          </div>
        ))}
        {drifting.map((d) => (
          <div key={d.record_id} className="alert-error" data-alert="VERIFICATION_DRIFT">
            <strong>VERIFICATION_DRIFT</strong> · <code>{String(d.payload.model)}</code> · <code>{String(d.payload.touched)}</code> changed after commit <code>{String(d.payload.last_verified_commit)}</code>. {String(d.payload.consequence)}
          </div>
        ))}
        {unfinished.map((g) => (
          <div key={g.record_id} className="alert-error" data-alert="GATE_NOT_PASSED">
            <strong>Semantic release gate {String(g.payload.gate_number)} is not passed in every engine.</strong> INCONCLUSIVE blocks the claim. It does not count as a pass.
          </div>
        ))}
        {gaps.length + drifting.length + unfinished.length === 0 && <p className="muted">No open condition is visible to this role at this cutoff.</p>}
      </Panel>

      <Panel title="Service health" sub="Health times are host observations for monitoring only. They never decide causal order or expiry.">
        <div className="host-grid">
          {hosts.map((host) => (
            <div key={host} className="host">
              <h3>{host}</h3>
              <table className="data-table">
                <tbody>
                  {health.filter((h) => h.payload.host === host).map((h) => (
                    <tr key={h.record_id}><td>{String(h.payload.service)}<div className="muted small-meta">{String(h.payload.role)}</div></td><td><StatePill state={String(h.payload.state)} /></td></tr>
                  ))}
                </tbody>
              </table>
            </div>
          ))}
        </div>
        {health[0] && <p className="muted small-meta">Observed at <Utc at={String(health[0].payload.observed_at_utc)} />.</p>}
      </Panel>

      <Panel title="Backup and restore tails" sub="A restore compares each source's highest committed sequence with what reached Cloudflare R2.">
        <table className="data-table">
          <thead><tr><th>Store</th><th>Source high-water</th><th>Shipped high-water</th><th>State</th></tr></thead>
          <tbody>
            {tails.map((t) => (
              <tr key={t.record_id} data-tail={t.record_id}><td>{String(t.payload.store)}</td><td>{formatNumber(Number(t.payload.source_high_water))}</td><td>{formatNumber(Number(t.payload.shipped_high_water))}</td><td><StatePill state={String(t.payload.state)} /></td></tr>
            ))}
          </tbody>
        </table>
      </Panel>

      <Panel title="Formal model correspondence">
        <table className="data-table">
          <thead><tr><th>Model</th><th>Last verified commit</th><th>Mapped file touched since</th><th>State</th></tr></thead>
          <tbody>
            {drift.map((d) => (
              <tr key={d.record_id}><td><code>{String(d.payload.model)}</code></td><td><code>{String(d.payload.last_verified_commit)}</code></td><td>{d.payload.touched ? <code>{String(d.payload.touched)}</code> : <span className="muted">none</span>}</td><td><StatePill state={String(d.payload.state)} /></td></tr>
            ))}
          </tbody>
        </table>
      </Panel>

      <Panel title="Semantic release gates" sub="Eight cross-ontology checks run in three engines before every semantic release. EPM owns the definitions; this screen shows only the gate status.">
        <table className="data-table">
          <thead><tr><th>#</th><th>Check</th><th>pyshacl</th><th>Oxigraph SPARQL</th><th>Relate Cypher</th></tr></thead>
          <tbody>
            {gates.map((g) => (
              <tr key={g.record_id} data-gate={String(g.payload.gate_number)}>
                <td>{String(g.payload.gate_number)}</td><td>{String(g.payload.title)}</td>
                {engines.map((e) => <td key={e}><StatePill state={String(g.payload[e])} /></td>)}
              </tr>
            ))}
          </tbody>
        </table>
        {loss && <p className="muted small-meta">RDF-to-LPG loss report: <StatePill state={String(loss.payload.state)} /> {String(loss.payload.note)}</p>}
        {manifest && (
          <p className="muted small-meta">
            Observable bundle <code>{String(manifest.payload.bundle_version)}</code> · leak audit <StatePill state={String(manifest.payload.leak_audit)} /> · r25_holdout {String(manifest.payload.r25_holdout)} · manifest <code>{String(manifest.payload.expected_manifest_sha256).slice(0, 16)}…</code>
          </p>
        )}
      </Panel>
    </>
  );
}
