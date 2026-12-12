import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { beforeAll, describe, expect, it } from "vitest";
import { initSync, RelateDb } from "@relate/relate-wasm";
import {
  assertPackageBadgeInvariants,
  assertReadOnlyCypher,
  createRelateWorkerHandler,
  executeReadOnlyQuery,
  hydrateRelateDb,
  MutatingExecutionBlockedError,
  PRESET_CYPHER_QUERIES,
  type RelateDbLike,
} from "../relateEngine";
import type { GraphPackage } from "../../types/api";

beforeAll(() => {
  const wasmPath = path.resolve(process.cwd(), "node_modules/@relate/relate-wasm/relate_bg.wasm");
  const bytes = fs.readFileSync(wasmPath);
  initSync({ module: bytes });
});

function samplePlannerPackage(): GraphPackage {
  return {
    schema_version: "1.0.0",
    explorer_runtime: "relate-wasm",
    branch_id: "scn-a-baseline",
    reader_role: "Planner",
    reader_cutoff_utc: "2026-06-15T10:30:00Z",
    nodes: [
      {
        id: "4B",
        label: "ProcessUnit",
        name: "Hydrocracker Unit 4B",
        badge: "POTENTIAL_EXPOSURE",
        provenance_class: "SYNTHETIC",
        properties: { compressor: "K-201", derate_pct: 75 },
      },
      {
        id: "TK-301",
        label: "Tank",
        name: "ULSD Product Tank TK-301",
        badge: "POTENTIAL_EXPOSURE",
        provenance_class: "SYNTHETIC",
        properties: { product: "ULSD" },
      },
      {
        id: "TERM-01",
        label: "Terminal",
        name: "Houston Rack Terminal TERM-01",
        badge: "POTENTIAL_EXPOSURE",
        provenance_class: "SYNTHETIC",
        properties: { region: "PADD 3" },
      },
      {
        id: "CONTRACT-K",
        label: "Contract",
        name: "Contract K - Gulf Coast ULSD Supply",
        badge: "POTENTIAL_EXPOSURE",
        provenance_class: "SYNTHETIC",
        properties: { product: "ULSD" },
      },
    ],
    edges: [
      {
        source: "4B",
        target: "TK-301",
        type: "FEEDS",
        badge: "POTENTIAL_EXPOSURE",
        provenance_class: "SYNTHETIC",
      },
      {
        source: "TK-301",
        target: "TERM-01",
        type: "SUPPLIES",
        badge: "POTENTIAL_EXPOSURE",
        provenance_class: "SYNTHETIC",
      },
      {
        source: "TERM-01",
        target: "CONTRACT-K",
        type: "FULFILLS",
        badge: "POTENTIAL_EXPOSURE",
        provenance_class: "SYNTHETIC",
      },
    ],
    model_quantified_cards: [
      {
        card_id: "CARD-SCN-A-BASELINE-CAP-LOSS",
        badge: "MODEL_QUANTIFIED",
        model_run_id: "LP-123456789abc",
        kpi_name: "Unplanned Capacity Loss",
        value: 6000,
        unit: "bbl/day",
        provenance_class: "DERIVED",
      },
    ],
    provenance_class: "DERIVED",
    package_sha256: "a".repeat(64),
    cypher_seed_statements: [
      'CREATE (:ProcessUnit {badge: "POTENTIAL_EXPOSURE", branch_id: "scn-a-baseline", compressor: "K-201", id: "4B", name: "Hydrocracker Unit 4B", provenance_class: "SYNTHETIC"})',
      'CREATE (:Tank {badge: "POTENTIAL_EXPOSURE", branch_id: "scn-a-baseline", id: "TK-301", name: "ULSD Product Tank TK-301", product: "ULSD", provenance_class: "SYNTHETIC"})',
      'CREATE (:Terminal {badge: "POTENTIAL_EXPOSURE", branch_id: "scn-a-baseline", id: "TERM-01", name: "Houston Rack Terminal TERM-01", provenance_class: "SYNTHETIC"})',
      'CREATE (:Contract {badge: "POTENTIAL_EXPOSURE", branch_id: "scn-a-baseline", id: "CONTRACT-K", name: "Contract K - Gulf Coast ULSD Supply", provenance_class: "SYNTHETIC"})',
      'MATCH (a {id: "4B"}), (b {id: "TK-301"}) CREATE (a)-[:FEEDS {badge: "POTENTIAL_EXPOSURE", branch_id: "scn-a-baseline", provenance_class: "SYNTHETIC"}]->(b)',
      'MATCH (a {id: "TK-301"}), (b {id: "TERM-01"}) CREATE (a)-[:SUPPLIES {badge: "POTENTIAL_EXPOSURE", branch_id: "scn-a-baseline", provenance_class: "SYNTHETIC"}]->(b)',
      'MATCH (a {id: "TERM-01"}), (b {id: "CONTRACT-K"}) CREATE (a)-[:FULFILLS {badge: "POTENTIAL_EXPOSURE", branch_id: "scn-a-baseline", provenance_class: "SYNTHETIC"}]->(b)',
    ],
    reachable_from_4b: ["CONTRACT-K", "TERM-01", "TK-301"],
  };
}

describe("@relate/relate-wasm browser explorer engine (WP-5B, ADR-0052)", () => {
  it("hydrates server-filtered package and runs unbounded openCypher exposure traversal", () => {
    const db = new RelateDb();
    try {
      const pkg = samplePlannerPackage();
      hydrateRelateDb(db, pkg);
      const res = executeReadOnlyQuery(db, PRESET_CYPHER_QUERIES[0].cypher);
      expect(res.error).toBeNull();
      const ids = res.rows.map((r) => String(r.id));
      expect(ids).toEqual(pkg.reachable_from_4b);
      expect(res.rows.every((r) => r.badge === "POTENTIAL_EXPOSURE")).toBe(true);
    } finally {
      db.free();
    }
  });

  it("rejects mutating Cypher including CALL procedures, INSERT, Unicode escapes, and comment bypasses", () => {
    for (const bad of [
      'CREATE (:Contract {id: "INJECTED"})',
      'INSERT (:Q {id: "INJ", badge: "MODEL_QUANTIFIED"})',
      'MERGE (n:Contract {id: "INJECTED"}) RETURN n',
      "MATCH (n) DETACH DELETE n",
      'MATCH (n {id: "4B"}) SET n.badge = "MODEL_QUANTIFIED" RETURN n',
      "MATCH (n) REMOVE n.badge RETURN n",
      'MATCH (n) \\u0053ET n.badge = "MODEL_QUANTIFIED" RETURN n.id',
      '\\u0043REATE (:Contract {id: "INJ"})',
      'MATCH (a {id: "4B"}), (b {id: "TK-301"}) CALL apoc.`merge`.relationship(a, "FEEDS", {}, {badge:"MODEL_QUANTIFIED"}, b, {}) YIELD rel RETURN rel',
      'MATCH (n {id: "4B"}) CALL db.`create`.setNodeVectorProperty(n, "badge", [1.0]) RETURN n',
      'MATCH (n {id: "4B"}) CALL apoc.`create`.addLabels(n, ["Injected"]) YIELD node RETURN node',
      'MATCH (n) WHERE n.name <> "//" SET n.badge = "MODEL_QUANTIFIED" RETURN n',
      'MATCH (n) WHERE n.name <> "/*" DETACH DELETE n RETURN n',
      "MATCH (n) WHERE n.name <> '//' SET n.badge = 'MODEL_QUANTIFIED' RETURN n",
    ]) {
      expect(() => assertReadOnlyCypher(bad)).toThrow(/read-only/i);
    }
    // Quoted literal containing keyword stays allowed
    expect(() =>
      assertReadOnlyCypher('MATCH (n) WHERE n.name <> "CREATE" RETURN n.id'),
    ).not.toThrow();
  });

  it("resets the DB and throws MutatingExecutionBlockedError if write stats ever appear", () => {
    let resetCalls = 0;
    const fakeDb: RelateDbLike = {
      execute: () =>
        JSON.stringify({
          columns: ["id"],
          rows: [{ id: "4B" }],
          elapsed_ms: 0.5,
          error: null,
          stats: { properties_set: 1 },
        }),
      executeScript: () => [],
      reset: () => {
        resetCalls += 1;
      },
      free: () => {},
    };
    expect(() => executeReadOnlyQuery(fakeDb, "MATCH (n) RETURN n.id AS id")).toThrow(
      MutatingExecutionBlockedError,
    );
    expect(resetCalls).toBe(1);
  });

  it("refuses worker queries until hydrated and requires rehydration after a blocked write", async () => {
    let returnWriteStats = false;
    const realDb = new RelateDb();
    const wrappedDb: RelateDbLike = {
      execute: (q, p) => {
        if (returnWriteStats) {
          return JSON.stringify({
            columns: ["id"],
            rows: [{ id: "4B" }],
            elapsed_ms: 0.2,
            error: null,
            stats: { properties_set: 1 },
          });
        }
        return realDb.execute(q, p ?? null);
      },
      executeScript: (s, p) => realDb.executeScript(s, p ?? null),
      reset: () => realDb.reset(),
      free: () => realDb.free(),
    };
    try {
      const handle = createRelateWorkerHandler(async () => wrappedDb);
      const beforeHydrate = await handle({ id: 1, type: "QUERY", cypher: "MATCH (n) RETURN n.id AS id" });
      expect(beforeHydrate.ok).toBe(false);
      if (!beforeHydrate.ok) {
        expect(beforeHydrate.needsRehydrate).toBe(true);
      }

      const pkg = samplePlannerPackage();
      const hydrated = await handle({ id: 2, type: "HYDRATE", pkg });
      expect(hydrated.ok).toBe(true);

      const okQuery = await handle({ id: 3, type: "QUERY", cypher: PRESET_CYPHER_QUERIES[0].cypher });
      expect(okQuery.ok).toBe(true);

      // Simulate a write stat slipping past the syntax check -> resets DB and demands rehydration
      returnWriteStats = true;
      const blocked = await handle({ id: 4, type: "QUERY", cypher: "MATCH (n) RETURN n.id AS id" });
      expect(blocked.ok).toBe(false);
      if (!blocked.ok) {
        expect(blocked.needsRehydrate).toBe(true);
      }

      // Subsequent query MUST be refused (never silently returns 0 rows from empty DB)
      returnWriteStats = false;
      const afterReset = await handle({ id: 5, type: "QUERY", cypher: PRESET_CYPHER_QUERIES[0].cypher });
      expect(afterReset.ok).toBe(false);
      if (!afterReset.ok) {
        expect(afterReset.needsRehydrate).toBe(true);
      }

      // Rehydrating restores normal results
      expect((await handle({ id: 6, type: "HYDRATE", pkg })).ok).toBe(true);
      const restored = await handle({ id: 7, type: "QUERY", cypher: PRESET_CYPHER_QUERIES[0].cypher });
      expect(restored.ok).toBe(true);
      if (restored.ok && restored.kind === "QUERY_RESULT") {
        expect(restored.result.rows.map((r) => String(r.id))).toEqual(pkg.reachable_from_4b);
      }
    } finally {
      realDb.free();
    }
  });

  it("enforces POTENTIAL_EXPOSURE vs MODEL_QUANTIFIED badge invariants on nodes and edges before and after hydration", () => {
    const badPkg = samplePlannerPackage();
    (badPkg.nodes[0] as { badge: string }).badge = "MODEL_QUANTIFIED";
    expect(() => assertPackageBadgeInvariants(badPkg)).toThrow(/badge contract/i);

    const badEdgePkg = samplePlannerPackage();
    (badEdgePkg.edges[0] as { badge: string }).badge = "MODEL_QUANTIFIED";
    expect(() => assertPackageBadgeInvariants(badEdgePkg)).toThrow(/badge contract/i);

    // Tampered node OR edge cypher_seed_statements smuggling MODEL_QUANTIFIED must fail AND reset DB
    const db = new RelateDb();
    try {
      const smuggledNode = samplePlannerPackage();
      smuggledNode.cypher_seed_statements[0] =
        'CREATE (:ProcessUnit {badge: "MODEL_QUANTIFIED", id: "4B", name: "Tampered"})';
      expect(() => hydrateRelateDb(db, smuggledNode)).toThrow(/POTENTIAL_EXPOSURE/i);
      expect(Number(executeReadOnlyQuery(db, "MATCH (n) RETURN count(n) AS cnt").rows[0]?.cnt)).toBe(0);

      const smuggledEdge = samplePlannerPackage();
      smuggledEdge.cypher_seed_statements[4] =
        'MATCH (a {id: "4B"}), (b {id: "TK-301"}) CREATE (a)-[:FEEDS {badge: "MODEL_QUANTIFIED"}]->(b)';
      expect(() => hydrateRelateDb(db, smuggledEdge)).toThrow(/POTENTIAL_EXPOSURE/i);
      expect(Number(executeReadOnlyQuery(db, "MATCH (n) RETURN count(n) AS cnt").rows[0]?.cnt)).toBe(0);
    } finally {
      db.free();
    }
  });

  it("matches live Python build_filtered_graph_package output for Planner and VP roles", () => {
    const repoRoot = path.resolve(process.cwd(), "../..");
    const pyScript = `
import importlib.util, json
from pathlib import Path

root = Path(${JSON.stringify(repoRoot)})
spec = importlib.util.spec_from_file_location("gp", root / "apps/relate-wasm/graph_package.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

pub = "2026-06-15T08:15:30Z"
nodes = [
    {"id": "4B", "label": "ProcessUnit", "name": "HCU 4B", "branch_id": "scn-a-baseline", "published_at_utc": pub, "allowed_roles": ("Planner", "VP Supply and Operations")},
    {"id": "TK-301", "label": "Tank", "name": "ULSD Tank", "branch_id": "scn-a-baseline", "published_at_utc": pub, "allowed_roles": ("Planner", "VP Supply and Operations")},
    {"id": "TERM-01", "label": "Terminal", "name": "Houston Rack", "branch_id": "scn-a-baseline", "published_at_utc": pub, "allowed_roles": ("Planner", "VP Supply and Operations")},
    {"id": "CONTRACT-K", "label": "Contract", "name": "Contract K", "branch_id": "scn-a-baseline", "published_at_utc": pub, "allowed_roles": ("Planner", "VP Supply and Operations")},
    {"id": "CONTRACT-EXEC-CONFIDENTIAL", "label": "Contract", "name": "SECRET_VP_999", "branch_id": "scn-a-baseline", "published_at_utc": pub, "allowed_roles": ("VP Supply and Operations",)},
    {"id": "ASSAY-S2-P2", "label": "Assay", "name": "FUTURE_1300Z", "branch_id": "scn-a-baseline", "published_at_utc": "2026-06-15T13:00:00Z", "allowed_roles": ("Planner", "VP Supply and Operations")},
]
edges = [
    {"source": "4B", "target": "TK-301", "type": "FEEDS", "branch_id": "scn-a-baseline", "published_at_utc": pub, "allowed_roles": ("Planner", "VP Supply and Operations")},
    {"source": "TK-301", "target": "TERM-01", "type": "SUPPLIES", "branch_id": "scn-a-baseline", "published_at_utc": pub, "allowed_roles": ("Planner", "VP Supply and Operations")},
    {"source": "TERM-01", "target": "CONTRACT-K", "type": "FULFILLS", "branch_id": "scn-a-baseline", "published_at_utc": pub, "allowed_roles": ("Planner", "VP Supply and Operations")},
    {"source": "TERM-01", "target": "CONTRACT-EXEC-CONFIDENTIAL", "type": "FULFILLS", "branch_id": "scn-a-baseline", "published_at_utc": pub, "allowed_roles": ("VP Supply and Operations",)},
]
out = {}
for role in ("Planner", "VP Supply and Operations"):
    pkg = mod.build_filtered_graph_package(
        branch_id="scn-a-baseline", reader_role=role, reader_cutoff_utc="2026-06-15T10:30:00Z",
        nodes=nodes, edges=edges,
    )
    pkg["cypher_seed_statements"] = mod.build_cypher_seed_statements(pkg)
    pkg["reachable_from_4b"] = mod.reachable_exposure_ids(pkg, "4B")
    out[role] = pkg
print(json.dumps(out))
`;
    const raw = execFileSync("python3", ["-c", pyScript], { encoding: "utf-8", cwd: repoRoot });
    const pkgs = JSON.parse(raw) as Record<string, GraphPackage>;

    const db = new RelateDb();
    try {
      // Planner: matches Python reachable_exposure_ids and contains zero VP secrets or future nodes across ALL nodes
      hydrateRelateDb(db, pkgs["Planner"]);
      const plannerRes = executeReadOnlyQuery(db, PRESET_CYPHER_QUERIES[0].cypher);
      expect(plannerRes.error).toBeNull();
      expect(plannerRes.rows.map((r) => String(r.id))).toEqual(pkgs["Planner"].reachable_from_4b);
      const plannerAll = executeReadOnlyQuery(db, PRESET_CYPHER_QUERIES[2].cypher);
      expect(JSON.stringify(plannerAll.rows)).not.toContain("CONTRACT-EXEC-CONFIDENTIAL");
      expect(JSON.stringify(plannerAll.rows)).not.toContain("ASSAY-S2-P2");

      // VP: matches Python reachable_exposure_ids including CONTRACT-EXEC-CONFIDENTIAL, still no future node
      hydrateRelateDb(db, pkgs["VP Supply and Operations"]);
      const vpRes = executeReadOnlyQuery(db, PRESET_CYPHER_QUERIES[0].cypher);
      expect(vpRes.error).toBeNull();
      expect(vpRes.rows.map((r) => String(r.id))).toEqual(
        pkgs["VP Supply and Operations"].reachable_from_4b,
      );
      expect(vpRes.rows.map((r) => String(r.id))).toContain("CONTRACT-EXEC-CONFIDENTIAL");
      const vpAll = executeReadOnlyQuery(db, PRESET_CYPHER_QUERIES[2].cypher);
      expect(JSON.stringify(vpAll.rows)).not.toContain("ASSAY-S2-P2");
    } finally {
      db.free();
    }
  });
});
