// Graph projection for the Interactive Enterprise Context Explorer.
//
// The projection is built only from records the server already admitted, so
// nothing the reader may not see can enter browser Cypher. Statement shapes
// match apps/relate-wasm/graph_package.py.

import type { AdmittedRecord, ProvenanceClass, Snapshot } from "./contracts";

export interface GraphNode {
  id: string;
  label: string;
  name: string;
  lane: number;
  provenance_class: ProvenanceClass;
}

export interface GraphEdge {
  source: string;
  target: string;
  type: string;
}

export interface GraphProjection {
  branch_id: string;
  cutoff_utc: string;
  reader_role: string;
  nodes: GraphNode[];
  edges: GraphEdge[];
  cypher_seed_statements: string[];
}

export const LANES = ["Event and OT", "Asset", "Schedule, movement, lot", "Commercial record", "Margin, Option, decision"];

const NODE_TYPES: Record<string, { label: string; lane: number }> = {
  event: { label: "Event", lane: 0 },
  cmms_confirmation: { label: "CmmsConfirmation", lane: 0 },
  ot_observation: { label: "OtObservation", lane: 0 },
  ot_tag: { label: "OtTag", lane: 0 },
  operational_permit: { label: "OperationalPermit", lane: 0 },
  equipment: { label: "Equipment", lane: 1 },
  asset_availability: { label: "AssetAvailability", lane: 1 },
  lp_run: { label: "LpRun", lane: 2 },
  schedule_revision: { label: "ScheduleRevision", lane: 2 },
  movement: { label: "Movement", lane: 2 },
  lot: { label: "Lot", lane: 2 },
  assay: { label: "AssayResult", lane: 2 },
  release_authorization: { label: "ReleaseAuthorization", lane: 2 },
  tank: { label: "Tank", lane: 2 },
  pipeline_line: { label: "Line", lane: 2 },
  terminal: { label: "Terminal", lane: 3 },
  customer: { label: "Customer", lane: 3 },
  sales_order: { label: "SalesOrder", lane: 3 },
  atp_refresh: { label: "AvailableToPromise", lane: 3 },
  margin_at_risk: { label: "MarginAtRisk", lane: 4 },
  margin_effect_run: { label: "MarginEffectRun", lane: 4 },
  option: { label: "Option", lane: 4 },
  action_proposal: { label: "ActionProposal", lane: 4 },
  action_authorization: { label: "ActionAuthorization", lane: 4 },
  instruction: { label: "Instruction", lane: 4 },
};

function nameOf(record: AdmittedRecord): string {
  const p = record.payload;
  return String(p.title ?? p.name ?? p.canonical_tag ?? record.record_id);
}

function literal(value: string): string {
  return JSON.stringify(value);
}

export function buildGraphProjection(snapshot: Snapshot): GraphProjection {
  const nodes: GraphNode[] = [];
  for (const record of snapshot.records) {
    const type = NODE_TYPES[record.record_type];
    if (type) nodes.push({ id: record.record_id, label: type.label, name: nameOf(record), lane: type.lane, provenance_class: record.provenance_class });
  }
  const ids = new Set(nodes.map((n) => n.id));
  const edges: GraphEdge[] = [];
  for (const record of snapshot.records) {
    if (!ids.has(record.record_id)) continue;
    for (const link of record.links) if (ids.has(link.to)) edges.push({ source: record.record_id, target: link.to, type: link.rel });
  }
  const branch = snapshot.context.branch.branch_id;
  const statements = [
    ...nodes.map((n) => `CREATE (:${n.label} {branch_id: ${literal(branch)}, id: ${literal(n.id)}, lane: ${n.lane}, name: ${literal(n.name)}, provenance_class: ${literal(n.provenance_class)}})`),
    ...edges.map((e) => `MATCH (a {id: ${literal(e.source)}}), (b {id: ${literal(e.target)}}) CREATE (a)-[:${e.type} {branch_id: ${literal(branch)}}]->(b)`),
  ];
  return {
    branch_id: branch,
    cutoff_utc: snapshot.context.cutoff_utc,
    reader_role: snapshot.context.persona.role,
    nodes,
    edges,
    cypher_seed_statements: statements,
  };
}

/** Node ids within `depth` hops of `focus`, in either direction. Caps the result so one hub cannot flood the view. */
export function neighborhood(projection: GraphProjection, focus: string, depth: number, cap = 24): Set<string> {
  const seen = new Set<string>([focus]);
  let frontier = [focus];
  for (let hop = 0; hop < depth; hop += 1) {
    const next: string[] = [];
    for (const edge of projection.edges) {
      for (const [from, to] of [[edge.source, edge.target], [edge.target, edge.source]]) {
        if (frontier.includes(from) && !seen.has(to) && seen.size < cap) {
          seen.add(to);
          next.push(to);
        }
      }
    }
    frontier = next;
  }
  return seen;
}

/** The shortest undirected path between two nodes, as node ids, or null when the visible graph has none. */
export function shortestPath(projection: GraphProjection, from: string, to: string): string[] | null {
  const previous = new Map<string, string | null>([[from, null]]);
  const queue = [from];
  while (queue.length > 0) {
    const current = queue.shift()!;
    if (current === to) {
      const path: string[] = [];
      for (let at: string | null = to; at !== null; at = previous.get(at) ?? null) path.unshift(at);
      return path;
    }
    for (const edge of projection.edges) {
      const next = edge.source === current ? edge.target : edge.target === current ? edge.source : null;
      if (next !== null && !previous.has(next)) {
        previous.set(next, current);
        queue.push(next);
      }
    }
  }
  return null;
}

export const EXPLORER_PRESETS: ReadonlyArray<{ label: string; cypher: string }> = [
  { label: "Everything the event reaches", cypher: 'MATCH (e:Event)<-[*1..4]-(n) RETURN DISTINCT n.id AS id, n.name AS name ORDER BY id' },
  { label: "Options and what they respond to", cypher: "MATCH (o:Option)-[r]->(n) RETURN o.id AS option, type(r) AS rel, n.id AS target ORDER BY option" },
  { label: "All visible nodes by lane", cypher: "MATCH (n) RETURN n.lane AS lane, n.id AS id, n.provenance_class AS provenance ORDER BY lane, id" },
];
