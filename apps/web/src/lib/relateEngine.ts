import type { GraphPackage } from "../types/api";

export interface RelateWireResult {
  columns: string[];
  rows: Array<Record<string, unknown>>;
  elapsed_ms: number;
  error: string | null;
}

const MUTATING_CYPHER_RE =
  /\b(CREATE|MERGE|DELETE|DETACH|SET|REMOVE|DROP|LOAD\s+CSV|ALTER|TRUNCATE)\b/i;

/**
 * Strip single- and double-quoted string literals and comments before checking for
 * mutating Cypher keywords so a read-only explorer query cannot alter its hydrated graph.
 */
export function assertReadOnlyCypher(cypher: string): void {
  const trimmed = cypher.trim();
  if (!trimmed) {
    throw new Error("Cypher query must not be empty");
  }
  const stripped = trimmed
    .replace(/\/\/[^\n]*/g, " ")
    .replace(/\/\*[\s\S]*?\*\//g, " ")
    .replace(/'(?:\\.|[^'\\])*'/g, "''")
    .replace(/"(?:\\.|[^"\\])*"/g, '""');

  if (MUTATING_CYPHER_RE.test(stripped)) {
    throw new Error("Explorer console permits read-only openCypher queries only");
  }
}

/**
 * Verify ADR-0052 / PPC-UX-001 badge separation invariants before hydrating a graph package:
 * every graph node and edge must carry POTENTIAL_EXPOSURE, while every model card carries MODEL_QUANTIFIED.
 */
export function assertPackageBadgeInvariants(pkg: GraphPackage): void {
  for (const node of pkg.nodes) {
    if (node.badge !== "POTENTIAL_EXPOSURE") {
      throw new Error(`Graph node ${node.id} violated badge contract: ${String(node.badge)}`);
    }
  }
  for (const edge of pkg.edges) {
    if (edge.badge !== "POTENTIAL_EXPOSURE") {
      throw new Error(
        `Graph edge ${edge.source}->${edge.target} violated badge contract: ${String(edge.badge)}`,
      );
    }
  }
  for (const card of pkg.model_quantified_cards) {
    if (card.badge !== "MODEL_QUANTIFIED") {
      throw new Error(`Card ${card.card_id} violated badge contract: ${String(card.badge)}`);
    }
  }
}

export interface RelateDbLike {
  execute(query: string, params_json?: string | null): string;
  executeScript(script: string, params_json?: string | null): string[];
  reset(): void;
  free(): void;
}

export function hydrateRelateDb(db: RelateDbLike, pkg: GraphPackage): void {
  assertPackageBadgeInvariants(pkg);
  db.reset();
  if (pkg.cypher_seed_statements.length === 0) {
    return;
  }
  const script = pkg.cypher_seed_statements.map((s) => `${s};`).join("\n");
  const envelopes = db.executeScript(script, null);
  for (const raw of envelopes) {
    const parsed = JSON.parse(raw) as RelateWireResult;
    if (parsed.error) {
      throw new Error(`Relate WASM hydration error: ${parsed.error}`);
    }
  }
}

export function executeReadOnlyQuery(
  db: RelateDbLike,
  cypher: string,
  params?: Record<string, unknown> | null,
): RelateWireResult {
  assertReadOnlyCypher(cypher);
  const paramsJson = params ? JSON.stringify(params) : null;
  const raw = db.execute(cypher, paramsJson);
  return JSON.parse(raw) as RelateWireResult;
}

export const PRESET_CYPHER_QUERIES: ReadonlyArray<{ label: string; cypher: string }> = [
  {
    label: "Downstream exposure from HCU 4B",
    cypher:
      'MATCH (u:ProcessUnit {id: "4B"})-[*1..4]->(d) RETURN DISTINCT d.id AS id, d.name AS name, d.badge AS badge ORDER BY id',
  },
  {
    label: "H2 supply path into HCU 4B",
    cypher:
      'MATCH (s)-[*1..3]->(u:ProcessUnit {id: "4B"}) RETURN DISTINCT s.id AS id, s.name AS name, s.badge AS badge ORDER BY id',
  },
  {
    label: "All authorized entities",
    cypher:
      "MATCH (n) RETURN n.id AS id, n.name AS name, n.badge AS badge, n.provenance_class AS provenance ORDER BY id",
  },
];
