import type { GraphPackage } from "../types/api";

export interface RelateWireResult {
  columns: string[];
  rows: Array<Record<string, unknown>>;
  elapsed_ms: number;
  error: string | null;
}

const MUTATING_CYPHER_RE =
  /\b(CREATE|MERGE|DELETE|DETACH|SET|REMOVE|DROP|LOAD\s+CSV|ALTER|TRUNCATE)\b/i;

// Single-pass lexical stripper for Cypher strings, backtick identifiers, and comments.
// Processing strings and comments in ONE left-to-right pass prevents `"//"` or `"/*"` inside
// string literals from commenting out trailing mutating clauses.
const CYPHER_LEX_RE =
  /\/\/[^\n]*|\/\*[\s\S]*?\*\/|'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|`(?:``|[^`])*`/g;

export function assertReadOnlyCypher(cypher: string): void {
  const trimmed = cypher.trim();
  if (!trimmed) {
    throw new Error("Cypher query must not be empty");
  }
  const stripped = trimmed.replace(CYPHER_LEX_RE, (token) => {
    if (token.startsWith("'") || token.startsWith('"') || token.startsWith("`")) {
      return " '' ";
    }
    return " ";
  });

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
  try {
    const script = pkg.cypher_seed_statements.map((s) => `${s};`).join("\n");
    const envelopes = db.executeScript(script, null);
    for (const raw of envelopes) {
      const parsed = JSON.parse(raw) as RelateWireResult;
      if (parsed.error) {
        throw new Error(`Relate WASM hydration error: ${parsed.error}`);
      }
    }

    // Post-hydration verification against the actual loaded WASM graph so tampered seed
    // statements can never sneak a non-POTENTIAL_EXPOSURE badge into browser query output.
    const badNodes = JSON.parse(
      db.execute(
        'MATCH (n) WHERE n.badge IS NULL OR n.badge <> "POTENTIAL_EXPOSURE" RETURN count(n) AS bad',
        null,
      ),
    ) as RelateWireResult;
    if (badNodes.error || Number(badNodes.rows[0]?.bad ?? 0) > 0) {
      throw new Error("Hydrated WASM graph violated node POTENTIAL_EXPOSURE badge invariant");
    }

    const badEdges = JSON.parse(
      db.execute(
        'MATCH ()-[r]->() WHERE r.badge IS NULL OR r.badge <> "POTENTIAL_EXPOSURE" RETURN count(r) AS bad',
        null,
      ),
    ) as RelateWireResult;
    if (badEdges.error || Number(badEdges.rows[0]?.bad ?? 0) > 0) {
      throw new Error("Hydrated WASM graph violated edge POTENTIAL_EXPOSURE badge invariant");
    }
  } catch (err) {
    // Never leave a partially hydrated or non-conforming graph queryable after an error
    db.reset();
    throw err;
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
      'MATCH (u:ProcessUnit {id: "4B"})-[*1..]->(d) RETURN DISTINCT d.id AS id, d.name AS name, d.badge AS badge ORDER BY id',
  },
  {
    label: "H2 supply path into HCU 4B",
    cypher:
      'MATCH (s)-[*1..]->(u:ProcessUnit {id: "4B"}) RETURN DISTINCT s.id AS id, s.name AS name, s.badge AS badge ORDER BY id',
  },
  {
    label: "All authorized entities",
    cypher:
      "MATCH (n) RETURN n.id AS id, n.name AS name, n.badge AS badge, n.provenance_class AS provenance ORDER BY id",
  },
];
