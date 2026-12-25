import fs from "node:fs";
import path from "node:path";
import { beforeAll, describe, expect, it } from "vitest";
import { initSync, RelateDb } from "@relate/relate-wasm";
import { executeReadOnlyQuery, type RelateWireResult } from "../../lib/relateEngine";
import { buildDeepLink, erpnextSlug, linksForRecord, siblingTargets } from "../deepLinks";
import { buildGraphProjection, EXPLORER_PRESETS, neighborhood, shortestPath } from "../graph";
import { bind, HEAD, renderView, snap } from "./helpers";

beforeAll(() => {
  initSync({ module: fs.readFileSync(path.resolve(process.cwd(), "node_modules/@relate/relate-wasm/relate_bg.wasm")) });
});

describe("deep links to sibling applications", () => {
  it("carries site, branch and the bound cutoff to every application that takes context", () => {
    const ctx = bind("PER-014", "2028-04-02T14:00:00.000000Z");
    for (const target of siblingTargets().filter((t) => t.carries_context)) {
      const link = buildDeepLink(target.key, ctx, "OPT-0412-1");
      expect(link.carried.map((c) => c.name)).toEqual(["site_id", "branch_id", "cutoff_utc"]);
      const query = new URLSearchParams(link.path.split("?")[1]);
      expect(query.get("branch_id")).toBe("live-tar5a-early-8h");
      expect(query.get("cutoff_utc")).toBe("2028-04-02T14:00:00.000000Z");
      expect(query.get("site_id")).toBe("REFA");
    }
  });

  it("uses the bound cutoff, not the requested one, when the server lowered it", () => {
    const ctx = bind("PER-014", "2028-06-30T00:00:00.000000Z");
    expect(new URLSearchParams(buildDeepLink("backcasting", ctx, "OPT-0412-1").path.split("?")[1]).get("cutoff_utc")).toBe(HEAD);
  });

  it("never puts the role, the actor or a grant in a link", () => {
    const ctx = bind("PER-014");
    for (const target of siblingTargets()) {
      const link = buildDeepLink(target.key, ctx, "X");
      expect(link.path).not.toMatch(/role|actor|PER-014|Commercial|grant/i);
    }
  });

  it("gives a real address only where a repository records one", () => {
    const ctx = bind("PER-014");
    const known = siblingTargets().filter((t) => t.status === "LIVE_ADDRESS_KNOWN").map((t) => t.key);
    expect(known).toEqual(["tar_twin"]);
    expect(buildDeepLink("tar_twin", ctx, "EVT-TAR5A-0001").href).toMatch(/^https:\/\/tar-frozen-work-list\.exe\.xyz\/twin\/\?site_id=REFA&branch_id=/);
    for (const target of siblingTargets().filter((t) => t.status === "NOT_ESTABLISHED")) {
      expect(buildDeepLink(target.key, ctx, "X").href).toBeNull();
    }
  });

  it("links an ERPNext record by doctype and native name, with no PPC context", () => {
    const snapshot = snap("PER-014");
    const order = snapshot.records.find((r) => r.record_id === "SO-LIVE-0007")!;
    const erp = linksForRecord(order, snapshot.context).find((l) => l.target.key === "erpnext")!;
    expect(erpnextSlug("Sales Order")).toBe("sales-order");
    expect(erp.path).toBe("/app/sales-order/SAL-ORD-2028-00412");
    expect(erp.carried).toEqual([]);
  });

  it("offers each chain record the applications that own its detail", () => {
    const snapshot = snap("PER-003");
    const keys = (id: string) => linksForRecord(snapshot.records.find((r) => r.record_id === id)!, snapshot.context).map((l) => l.target.key);
    expect(keys("EVT-TAR5A-0001")).toEqual(expect.arrayContaining(["tar_twin", "ece", "openmetadata"]));
    expect(keys("EQ-5A-DHT")).toEqual(["edi"]);
    expect(keys("OPT-0412-1")).toEqual(expect.arrayContaining(["backcasting", "ece", "openmetadata"]));
  });
});

describe("explorer graph projection on Relate WASM", () => {
  function load(statements: string[]): RelateDb {
    const db = new RelateDb();
    for (const raw of db.executeScript(statements.map((s) => `${s};`).join("\n"), null)) {
      const parsed = JSON.parse(raw) as RelateWireResult;
      if (parsed.error) throw new Error(parsed.error);
    }
    return db;
  }

  it("loads exactly the admitted nodes and relationships", () => {
    const projection = buildGraphProjection(snap("PER-003"));
    const db = load(projection.cypher_seed_statements);
    const nodes = executeReadOnlyQuery(db, "MATCH (n) RETURN count(n) AS c", null);
    const edges = executeReadOnlyQuery(db, "MATCH ()-[r]->() RETURN count(r) AS c", null);
    expect(Number(nodes.rows[0].c)).toBe(projection.nodes.length);
    expect(Number(edges.rows[0].c)).toBe(projection.edges.length);
    expect(projection.nodes.length).toBeGreaterThan(15);
    db.free();
  });

  it("gives a reader with fewer grants a smaller graph that holds none of the hidden ids", () => {
    const full = buildGraphProjection(snap("PER-003"));
    const credit = buildGraphProjection(snap("PER-018"));
    expect(credit.nodes.length).toBeLessThan(full.nodes.length);
    const text = credit.cypher_seed_statements.join("\n");
    for (const hidden of ["EVT-TAR5A-0001", "EQ-5A-DHT", "TK-301", "LOT-5A-0412", "MOV-0412-01"]) expect(text).not.toContain(hidden);
    const db = load(credit.cypher_seed_statements);
    const rows = executeReadOnlyQuery(db, "MATCH (n) RETURN n.id AS id", null).rows.map((r) => String(r.id)).sort();
    expect(rows).toEqual(credit.nodes.map((n) => n.id).sort());
    db.free();
  });

  it("runs every preset query and rejects a write", () => {
    const projection = buildGraphProjection(snap("PER-003"));
    const db = load(projection.cypher_seed_statements);
    for (const preset of EXPLORER_PRESETS) {
      const result = executeReadOnlyQuery(db, preset.cypher, null);
      expect(result.error ?? null, preset.label).toBeNull();
      expect(result.rows.length, preset.label).toBeGreaterThan(0);
    }
    expect(() => executeReadOnlyQuery(db, 'CREATE (:Event {id: "X"})', null)).toThrow(/read-only/);
    expect(() => executeReadOnlyQuery(db, "MATCH (n) DETACH DELETE n", null)).toThrow(/read-only/);
    expect(Number(executeReadOnlyQuery(db, "MATCH (n) RETURN count(n) AS c", null).rows[0].c)).toBe(projection.nodes.length);
    db.free();
  });

  it("finds the path from the event to the margin for a reader who may see all of it, and none otherwise", () => {
    const full = buildGraphProjection(snap("PER-003"));
    const path = shortestPath(full, "EVT-TAR5A-0001", "MAR-5A-0412");
    expect(path).not.toBeNull();
    expect(path![0]).toBe("EVT-TAR5A-0001");
    expect(path![path!.length - 1]).toBe("MAR-5A-0412");
    const supervisor = buildGraphProjection(snap("PER-009"));
    expect(supervisor.nodes.some((n) => n.id === "MAR-5A-0412")).toBe(false);
    expect(snap("PER-009").questions.find((q) => q.key === "why")!.state).toBe("UNRESOLVED");
    expect(snap("PER-003").questions.find((q) => q.key === "why")!.state).toBe("ANSWERED");
  });

  it("caps a neighborhood so one hub cannot flood the view", () => {
    const full = buildGraphProjection(snap("PER-003"));
    expect(neighborhood(full, "EVT-TAR5A-0001", 3, 6).size).toBeLessThanOrEqual(6);
  });
});

describe("screens", () => {
  it("labels every screen SYNTHETIC and shows the bound context", () => {
    const snapshot = snap("PER-014");
    for (const view of ["chain", "explorer", "branches", "approvals", "crosswalk", "resilience", "ice", "siblings"] as const) {
      const html = renderView(snapshot, view);
      expect(html, view).toContain("data-synthetic");
      expect(html, view).toContain("SYNTHETIC contract mock");
      expect(html, view).toContain('data-branch-kind="LIVE_FORWARD"');
      expect(html, view).toContain("r25_holdout excluded");
    }
  });

  it("names the five stages as ADR-0098 does and shows the task brief's wording as a subtitle", () => {
    const snapshot = snap("PER-003");
    expect(snapshot.chain.map((s) => s.title)).toEqual([
      "Event",
      "Asset availability and exposure",
      "Re-schedule, movements and lots",
      "Commercial records and margin",
      "Options, then Instructions",
    ]);
    expect(snapshot.chain.map((s) => s.brief_name)).toEqual([
      "Equipment and OT event",
      null,
      "Schedule, movement and tank lot",
      "ERPNext commercial records and margin impact",
      "Option vs Instruction",
    ]);
    const html = renderView(snapshot, "chain");
    expect(html.match(/class="stage-title"/g)).toHaveLength(5);
    expect(html.match(/class="stage-brief-name small-meta"/g)).toHaveLength(4);
    expect(html).toContain("ERPNext commercial records and margin impact");
  });

  it("shows all five provenance classes in the legend and the three authorization kinds apart", () => {
    const html = renderView(snap("PER-014"), "approvals", "PROP-0412-01");
    for (const cls of ["OBSERVED", "DERIVED", "ESTIMATED", "SYNTHETIC", "SCENARIO_ASSUMPTION"]) expect(html).toContain(`prov prov-${cls}`);
    for (const kind of ["Access Grant", "Release Authorization", "Operational Permit"]) expect(html).toContain(`data-authority="${kind}"`);
    expect(html).toContain("auth-access");
    expect(html).toContain("auth-release");
    expect(html).toContain("auth-permit");
  });

  it("offers no approve control for a PROHIBITED, expired or self-proposed proposal", () => {
    const html = renderView(snap("PER-003"), "approvals");
    const prohibited = html.slice(html.indexOf('data-proposal="PROP-0412-03"'), html.indexOf('data-proposal="PROP-0412-04"'));
    expect(prohibited).toContain("PROHIBITED");
    expect(prohibited).not.toContain(">Approve<");
    const own = renderView(snap("PER-014"), "approvals");
    const self = own.slice(own.indexOf('data-proposal="PROP-0412-04"'));
    expect(self).toContain("The proposer cannot approve");
    expect(self).not.toContain(">Approve<");
    const first = own.slice(own.indexOf('data-proposal="PROP-0412-01"'), own.indexOf('data-proposal="PROP-0412-04"'));
    expect(first).toContain(">Approve<");
  });

  it("has no input, select or button that writes on the ICE diagnostics screen", () => {
    const html = renderView(snap("PER-009"), "ice");
    const main = html.slice(html.indexOf('data-view="ice"'), html.indexOf("</main>"));
    expect(main).toContain("data-readonly");
    expect(main).not.toMatch(/<button|<input|<select|<textarea/);
    for (const n of [1, 2, 3, 4, 5, 6]) expect(main).toContain(`data-class="${n}"`);
  });

  it("shows all eight semantic release gates and both open resilience conditions", () => {
    const html = renderView(snap("PER-009"), "resilience");
    for (const n of [1, 2, 3, 4, 5, 6, 7, 8]) expect(html).toContain(`data-gate="${n}"`);
    expect(html).toContain('data-alert="RECOVERY_GAP"');
    expect(html).toContain('data-alert="VERIFICATION_DRIFT"');
    expect(html).toContain("exe.dev");
    expect(html).toContain("omarchy-taekwondo.exe.xyz");
  });
});
