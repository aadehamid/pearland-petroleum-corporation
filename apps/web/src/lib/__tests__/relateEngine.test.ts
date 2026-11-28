import fs from "node:fs";
import path from "node:path";
import { beforeAll, describe, expect, it } from "vitest";
import { initSync, RelateDb } from "@relate/relate-wasm";
import {
  assertPackageBadgeInvariants,
  assertReadOnlyCypher,
  executeReadOnlyQuery,
  hydrateRelateDb,
  PRESET_CYPHER_QUERIES,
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

  it("rejects mutating Cypher including string-literal // and /* comment-bypass attempts", () => {
    for (const bad of [
      'CREATE (:Contract {id: "INJECTED"})',
      'MERGE (n:Contract {id: "INJECTED"}) RETURN n',
      "MATCH (n) DETACH DELETE n",
      'MATCH (n {id: "4B"}) SET n.badge = "MODEL_QUANTIFIED" RETURN n',
      "MATCH (n) REMOVE n.badge RETURN n",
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

  it("enforces POTENTIAL_EXPOSURE vs MODEL_QUANTIFIED badge invariants before and after hydration", () => {
    const badPkg = samplePlannerPackage();
    (badPkg.nodes[0] as { badge: string }).badge = "MODEL_QUANTIFIED";
    expect(() => assertPackageBadgeInvariants(badPkg)).toThrow(/badge contract/i);

    // Tampered cypher_seed_statements smuggling MODEL_QUANTIFIED must fail post-hydration AND reset DB
    const smuggledPkg = samplePlannerPackage();
    smuggledPkg.cypher_seed_statements[0] =
      'CREATE (:ProcessUnit {badge: "MODEL_QUANTIFIED", id: "4B", name: "Tampered"})';
    const db = new RelateDb();
    try {
      expect(() => hydrateRelateDb(db, smuggledPkg)).toThrow(/POTENTIAL_EXPOSURE/i);
      const after = executeReadOnlyQuery(db, "MATCH (n) RETURN count(n) AS cnt");
      expect(Number(after.rows[0]?.cnt ?? -1)).toBe(0);
    } finally {
      db.free();
    }
  });
});
