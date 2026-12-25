import { useEffect, useMemo, useRef, useState } from "react";
import type { RelateWireResult } from "../../lib/relateEngine";
import type { ExplorerRequest, ExplorerResponse } from "../explorer.worker";
import { EXPLORER_PRESETS, LANES, neighborhood, shortestPath, type GraphProjection } from "../graph";
import { queryConsole } from "../appState";
import type { Snapshot } from "../contracts";
import { Panel, ProvBadge, RecordCard, UnresolvedBox, Utc, type ViewProps } from "../ui";

export interface ExplorerProps extends ViewProps {
  projection: GraphProjection;
  focus: string | null;
  /** Opens the view with the related-records request already made. Tests use it. */
  relatedRequested?: boolean;
}

const LANE_W = 208;
const NODE_W = 184;
const NODE_H = 40;
const ROW_H = 54;

function useRelate(projection: GraphProjection) {
  const workerRef = useRef<Worker | null>(null);
  const pending = useRef(new Map<number, (r: ExplorerResponse) => void>());
  const nextId = useRef(1);
  const [status, setStatus] = useState("Loading the graph engine");

  function send(msg: { type: "HYDRATE"; statements: string[] } | { type: "QUERY"; cypher: string }): Promise<ExplorerResponse> {
    const worker = workerRef.current;
    if (!worker) return Promise.resolve({ id: 0, ok: false, error: "The graph engine is not running." });
    const id = nextId.current++;
    return new Promise((resolve) => {
      pending.current.set(id, resolve);
      const request: ExplorerRequest = { ...msg, id };
      worker.postMessage(request);
    });
  }

  useEffect(() => {
    const worker = new Worker(new URL("../explorer.worker.ts", import.meta.url), { type: "module" });
    workerRef.current = worker;
    worker.onmessage = (event: MessageEvent<ExplorerResponse>) => {
      pending.current.get(event.data.id)?.(event.data);
      pending.current.delete(event.data.id);
    };
    worker.onerror = (event) => {
      // Without this a failed worker load leaves every pending request waiting for ever.
      const error = `The graph engine failed to load: ${event.message || "unknown error"}`;
      setStatus(error);
      pending.current.forEach((resolve, id) => resolve({ id, ok: false, error }));
      pending.current.clear();
    };
    return () => {
      worker.terminate();
      workerRef.current = null;
    };
  }, []);

  useEffect(() => {
    let live = true;
    setStatus("Loading the filtered graph into Relate WASM");
    void send({ type: "HYDRATE", statements: projection.cypher_seed_statements }).then((reply) => {
      if (!live) return;
      setStatus(reply.ok && reply.kind === "HYDRATED" ? `Relate WASM holds ${projection.nodes.length} nodes and ${projection.edges.length} relationships` : `Graph engine error: ${reply.ok ? "" : reply.error}`);
    });
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projection]);

  async function query(cypher: string): Promise<{ result?: RelateWireResult; error?: string }> {
    const reply = await send({ type: "QUERY", cypher });
    if (!reply.ok) return { error: reply.error };
    return reply.kind === "RESULT" ? { result: reply.result } : { error: "Unexpected reply" };
  }
  return { status, query };
}

/**
 * The records on a shortest chain of links from each visible Event to the Margin-at-Risk record.
 * Links run through shared assets, so two unrelated events that concern one asset both appear.
 * The result shows which records are related. It establishes no cause and explains no figure.
 */
export function relatedRecords(projection: GraphProjection): Set<string> | null {
  const margin = projection.nodes.find((n) => n.label === "MarginAtRisk")?.id;
  if (!margin) return null;
  const related = new Set<string>();
  for (const event of projection.nodes.filter((n) => n.label === "Event")) {
    for (const id of shortestPath(projection, event.id, margin) ?? []) related.add(id);
  }
  return related.size > 0 ? related : null;
}

/**
 * What the Explorer selects for a focus. `selected` is the record whose card shows. `center` is
 * the node the drawing starts from. The graph projection draws some record types only, so a focus
 * the reader is admitted to stays selected even when the graph has no node for it. A focus the
 * reader is not admitted to selects nothing of its own.
 */
export function explorerSelection(snapshot: Snapshot, projection: GraphProjection, focus: string | null): { selected: string | null; center: string | null } {
  const firstEvent = projection.nodes.find((n) => n.label === "Event")?.id ?? projection.nodes[0]?.id ?? null;
  const admitted = focus !== null && snapshot.records.some((r) => r.record_id === focus);
  const drawn = focus !== null && projection.nodes.some((n) => n.id === focus);
  return { selected: admitted ? focus : firstEvent, center: drawn ? focus : firstEvent };
}

export function Explorer({ snapshot, projection, focus, go, handOff, relatedRequested = false }: ExplorerProps) {
  const ctx = snapshot.context;
  const initial = explorerSelection(snapshot, projection, focus);
  const [center, setCenterNode] = useState<string | null>(initial.center);
  const [selectedId, setSelectedId] = useState<string | null>(initial.selected);
  const setCenter = (id: string) => { setCenterNode(id); setSelectedId(id); };
  const [depth, setDepth] = useState(2);
  const [search, setSearch] = useState("");
  const [showPath, setShowPath] = useState(relatedRequested);
  const [cypher, setCypher] = useState(EXPLORER_PRESETS[0].cypher);
  const [answer, setAnswer] = useState<{ result?: RelateWireResult; error?: string } | null>(null);
  const relate = useRelate(projection);
  // The answer belongs to the query that produced it. An edit clears it, and a reply for a query
  // that is no longer current is dropped.
  const answers = useRef(queryConsole(setAnswer)).current;
  const editQuery = (text: string) => { setCypher(text); answers.edit(); };

  useEffect(() => {
    const next = explorerSelection(snapshot, projection, focus);
    setCenterNode(next.center);
    setSelectedId(next.selected);
    answers.edit();
  }, [focus, snapshot, projection, answers]);

  const path = useMemo(() => (showPath ? relatedRecords(projection) : null), [showPath, projection]);
  const visible = useMemo(() => {
    if (path) return path;
    return center ? neighborhood(projection, center, depth) : new Set<string>();
  }, [center, depth, path, projection]);

  // An empty projection leaves the graph panel UNRESOLVED. The selected record and the console stay.
  const empty = projection.nodes.length === 0;

  const shown = projection.nodes.filter((n) => visible.has(n.id));
  const position = new Map<string, { x: number; y: number }>();
  let rows = 1;
  LANES.forEach((_, lane) => {
    const inLane = shown.filter((n) => n.lane === lane).sort((a, b) => (a.id < b.id ? -1 : 1));
    rows = Math.max(rows, inLane.length);
    inLane.forEach((n, i) => position.set(n.id, { x: lane * LANE_W + 12, y: 44 + i * ROW_H }));
  });
  const height = 60 + rows * ROW_H;
  const edges = projection.edges.filter((e) => visible.has(e.source) && visible.has(e.target));
  const matches = projection.nodes.filter((n) => (n.id + " " + n.name + " " + n.label).toLowerCase().includes(search.toLowerCase()));
  const selected = snapshot.records.find((r) => r.record_id === selectedId);
  const notDrawn = selected !== undefined && !projection.nodes.some((n) => n.id === selected.record_id);

  return (
    <>
      <Panel
        title="Interactive Enterprise Context Explorer"
        sub={<>Relate graph projection for <code>{projection.branch_id}</code>, role {projection.reader_role}, cutoff <Utc at={projection.cutoff_utc} />. The server filtered it before it reached the browser.</>}
        aside={<span className="pill pill-warn" data-relate-status>{relate.status}</span>}
      >
        <p className="standing-note">
          This graph holds only what your role may read on this branch at this cutoff. A chain of links can end where your access ends, and the view does not say where. Links show that records are related. They do not show that one caused another.
        </p>
        {empty && <div data-graph-state="UNRESOLVED"><UnresolvedBox /></div>}
        {!empty && <>
        <div className="explorer-controls">
          <label className="control-group">
            <span>Find a start point</span>
            <input type="search" value={search} placeholder="Id, name or type" onChange={(e) => setSearch(e.target.value)} />
          </label>
          <label className="control-group">
            <span>Start point</span>
            <select value={center ?? ""} onChange={(e) => { setCenter(e.target.value); setShowPath(false); }}>
              {matches.map((n) => <option key={n.id} value={n.id}>{n.label} · {n.id}</option>)}
            </select>
          </label>
          <label className="control-group">
            <span>Hops</span>
            <select value={depth} onChange={(e) => { setDepth(Number(e.target.value)); setShowPath(false); }}>
              {[1, 2, 3].map((d) => <option key={d} value={d}>{d}</option>)}
            </select>
          </label>
          <button type="button" className="btn-secondary" onClick={() => setShowPath((v) => !v)}>
            {showPath ? "Back to the neighborhood" : "Show records related to an event and the margin"}
          </button>
        </div>
        {/* One answer for a hidden endpoint and for no chain among visible records, so the two cannot be told apart. */}
        {showPath && !path && <div data-related-state="UNRESOLVED"><UnresolvedBox /></div>}
        {showPath && path && (
          <p className="standing-note" data-related-note>
            Related records. Each record below is linked, directly or through other records, to an event and to the Margin-at-Risk record. This is not a causal path and it does not explain the margin figure: every event that shares an asset with these records appears here.
          </p>
        )}
        <div className="graph-stage">
          <svg viewBox={`0 0 ${LANES.length * LANE_W} ${height}`} role="img" aria-label={`Graph of ${shown.length} records in five lanes`}>
            <defs>
              <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 0L10 5L0 10z" fill="#64748b" /></marker>
            </defs>
            {LANES.map((lane, i) => (
              <g key={lane}>
                <rect x={i * LANE_W} y={0} width={LANE_W} height={height} fill={i % 2 === 0 ? "#f8fafc" : "#f1f5f9"} />
                <text x={i * LANE_W + 12} y={22} className="lane-label">{lane}</text>
              </g>
            ))}
            {edges.map((e) => {
              const a = position.get(e.source)!;
              const b = position.get(e.target)!;
              const x1 = a.x + (b.x >= a.x ? NODE_W : 0);
              const x2 = b.x + (b.x >= a.x ? 0 : NODE_W);
              const sameLane = a.x === b.x;
              const y1 = a.y + NODE_H / 2;
              const y2 = b.y + NODE_H / 2;
              const d = sameLane
                ? `M${a.x + NODE_W} ${y1} C${a.x + NODE_W + 22} ${y1}, ${a.x + NODE_W + 22} ${y2}, ${a.x + NODE_W} ${y2}`
                : `M${x1} ${y1} C${(x1 + x2) / 2} ${y1}, ${(x1 + x2) / 2} ${y2}, ${x2} ${y2}`;
              return <path key={e.source + e.type + e.target} d={d} fill="none" stroke="#64748b" strokeWidth="1.2" markerEnd="url(#arrow)"><title>{`${e.source} ${e.type} ${e.target}`}</title></path>;
            })}
            {shown.map((n) => {
              const p = position.get(n.id)!;
              return (
                <g key={n.id} transform={`translate(${p.x}, ${p.y})`} className={n.id === center ? "gnode gnode-center" : "gnode"} data-node={n.id}
                  role="button" tabIndex={0} aria-label={`Center the graph on ${n.label} ${n.id}`}
                  onClick={() => { setCenter(n.id); setShowPath(false); }}
                  onKeyDown={(event) => {
                    if (event.key !== "Enter" && event.key !== " ") return;
                    event.preventDefault();
                    setCenter(n.id);
                    setShowPath(false);
                  }}>
                  <rect width={NODE_W} height={NODE_H} rx="6" />
                  <text x="8" y="16" className="gnode-label">{n.label}</text>
                  <text x="8" y="31" className="gnode-id">{n.id.length > 26 ? `${n.id.slice(0, 25)}…` : n.id}</text>
                </g>
              );
            })}
          </svg>
        </div>
        <p className="muted small-meta">Showing {shown.length} of {projection.nodes.length} visible records. Select a node to re-center. The table below lists the same records.</p>
        <table className="data-table">
          <thead><tr><th>Record</th><th>Type</th><th>Name</th><th>Provenance</th></tr></thead>
          <tbody>
            {shown.map((n) => (
              <tr key={n.id} className={n.id === center ? "row-active" : undefined}><td><code>{n.id}</code></td><td>{n.label}</td><td>{n.name}</td><td><ProvBadge cls={n.provenance_class} /></td></tr>
            ))}
          </tbody>
        </table>
        </>}
      </Panel>

      <div className="two-col">
        <Panel title="Selected record">
          {notDrawn && <p className="standing-note" data-not-drawn>The graph does not draw this record type. The card below is the record itself.</p>}
          {selected ? <RecordCard record={selected} ctx={ctx} handOff={handOff} go={go} /> : <UnresolvedBox />}
        </Panel>
        <Panel title="Read-only Cypher console" sub="Queries run in the browser against the filtered graph. Any write is rejected.">
          <div className="chips">
            {EXPLORER_PRESETS.map((preset) => <button key={preset.label} type="button" className="chip" onClick={() => editQuery(preset.cypher)}>{preset.label}</button>)}
          </div>
          <textarea className="code-textarea" rows={3} value={cypher} onChange={(e) => editQuery(e.target.value)} aria-label="Cypher query" />
          <button type="button" className="btn-primary" onClick={() => answers.run(() => relate.query(cypher))}>Run query</button>
          {answer?.error && <div className="alert-error" data-cypher-error>{answer.error}</div>}
          {answer?.result && (
            <table className="data-table" data-cypher-result>
              <thead><tr>{answer.result.columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
              <tbody>
                {answer.result.rows.slice(0, 40).map((row, i) => (
                  <tr key={i}>{answer.result!.columns.map((c) => <td key={c}>{String(row[c])}</td>)}</tr>
                ))}
              </tbody>
            </table>
          )}
        </Panel>
      </div>
    </>
  );
}
