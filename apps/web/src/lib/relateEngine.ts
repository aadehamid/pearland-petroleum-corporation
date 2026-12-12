import type { GraphPackage } from "../types/api";

export interface RelateWireStats {
  nodes_created?: number;
  nodes_deleted?: number;
  relationships_created?: number;
  relationships_deleted?: number;
  properties_set?: number;
  labels_added?: number;
  labels_removed?: number;
  indexes_added?: number;
  indexes_removed?: number;
  constraints_added?: number;
  constraints_removed?: number;
}

export interface RelateWireResult {
  columns: string[];
  rows: Array<Record<string, unknown>>;
  elapsed_ms: number;
  error: string | null;
  stats?: RelateWireStats;
}

const MUTATING_CYPHER_RE =
  /\b(CREATE|INSERT|MERGE|DELETE|DETACH|SET|REMOVE|DROP|LOAD\s+CSV|ALTER|TRUNCATE|FOREACH|CALL)\b/i;

export class MutatingExecutionBlockedError extends Error {
  public readonly dbReset = true;

  constructor(message = "Explorer console blocked a mutating openCypher execution") {
    super(message);
    this.name = "MutatingExecutionBlockedError";
  }
}

// Single-pass lexical stripper for Cypher strings, backtick identifiers, and comments.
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

  // Reject Cypher Unicode escapes (\uXXXX) outside quoted literals so \u0053ET cannot bypass keyword checks
  if (/\\u[0-9a-fA-F]{4}|\\u\{[0-9a-fA-F]+\}/.test(stripped)) {
    throw new Error("Explorer console permits read-only openCypher queries without Unicode escapes");
  }

  if (MUTATING_CYPHER_RE.test(stripped)) {
    throw new Error("Explorer console permits read-only openCypher queries only");
  }
}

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
    db.reset();
    throw err;
  }
}

function hasWriteStats(stats?: RelateWireStats): boolean {
  if (!stats) return false;
  return Boolean(
    stats.nodes_created ||
      stats.nodes_deleted ||
      stats.relationships_created ||
      stats.relationships_deleted ||
      stats.properties_set ||
      stats.labels_added ||
      stats.labels_removed ||
      stats.indexes_added ||
      stats.indexes_removed ||
      stats.constraints_added ||
      stats.constraints_removed,
  );
}

export function executeReadOnlyQuery(
  db: RelateDbLike,
  cypher: string,
  params?: Record<string, unknown> | null,
): RelateWireResult {
  assertReadOnlyCypher(cypher);
  const paramsJson = params ? JSON.stringify(params) : null;
  const raw = db.execute(cypher, paramsJson);
  const parsed = JSON.parse(raw) as RelateWireResult;
  if (hasWriteStats(parsed.stats)) {
    // Defense in depth: if any write ever slips past the syntax guard, wipe the local graph and reject
    db.reset();
    throw new MutatingExecutionBlockedError();
  }
  return parsed;
}

export type RelateWorkerRequest =
  | { id: number; type: "HYDRATE"; pkg: GraphPackage }
  | { id: number; type: "QUERY"; cypher: string; params?: Record<string, unknown> | null };

export type RelateWorkerResponse =
  | { id: number; ok: true; kind: "HYDRATED"; nodeCount: number; edgeCount: number; sha256: string }
  | { id: number; ok: true; kind: "QUERY_RESULT"; result: RelateWireResult }
  | { id: number; ok: false; error: string; needsRehydrate?: boolean };

export function createRelateWorkerHandler(
  ensureDb: () => Promise<RelateDbLike>,
): (msg: RelateWorkerRequest) => Promise<RelateWorkerResponse> {
  let hydratedSha256: string | null = null;

  return async (msg: RelateWorkerRequest): Promise<RelateWorkerResponse> => {
    try {
      const db = await ensureDb();
      if (msg.type === "HYDRATE") {
        hydratedSha256 = null;
        hydrateRelateDb(db, msg.pkg);
        hydratedSha256 = msg.pkg.package_sha256;
        return {
          id: msg.id,
          ok: true,
          kind: "HYDRATED",
          nodeCount: msg.pkg.nodes.length,
          edgeCount: msg.pkg.edges.length,
          sha256: msg.pkg.package_sha256,
        };
      }
      if (hydratedSha256 === null) {
        return {
          id: msg.id,
          ok: false,
          needsRehydrate: true,
          error: "Relate WASM graph is not hydrated; rehydrating server-filtered package",
        };
      }
      const result = executeReadOnlyQuery(db, msg.cypher, msg.params);
      return {
        id: msg.id,
        ok: true,
        kind: "QUERY_RESULT",
        result,
      };
    } catch (err) {
      const needsRehydrate = err instanceof MutatingExecutionBlockedError;
      if (needsRehydrate) {
        hydratedSha256 = null;
      }
      return {
        id: msg.id,
        ok: false,
        needsRehydrate,
        error: err instanceof Error ? err.message : String(err),
      };
    }
  };
}

export const PRESET_CYPHER_QUERIES: ReadonlyArray<{ label: string; cypher: string }> = [
  {
    label: "Downstream exposure from HCU 4B",
    cypher:
      'MATCH (u:ProcessUnit {id: "4B"})-[*1..]->(d) RETURN DISTINCT d.id AS id, d.name AS name, d.badge AS badge ORDER BY id',
  },
  {
    label: "Upstream exposure to HCU 4B",
    cypher:
      'MATCH (s)-[*1..]->(u:ProcessUnit {id: "4B"}) RETURN DISTINCT s.id AS id, s.name AS name, s.badge AS badge ORDER BY id',
  },
  {
    label: "All authorized entities",
    cypher:
      "MATCH (n) RETURN n.id AS id, n.name AS name, n.badge AS badge, n.provenance_class AS provenance ORDER BY id",
  },
];
