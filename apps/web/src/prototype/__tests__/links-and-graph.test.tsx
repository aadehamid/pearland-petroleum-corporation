import fs from "node:fs";
import path from "node:path";
import { beforeAll, describe, expect, it } from "vitest";
import { initSync, RelateDb } from "@relate/relate-wasm";
import { executeReadOnlyQuery, type RelateWireResult } from "../../lib/relateEngine";
import { buildDeepLink, erpnextSlug, linksForRecord, siblingTargets } from "../deepLinks";
import { buildGraphProjection, EXPLORER_PRESETS, neighborhood, shortestPath } from "../graph";
import { createMockState } from "../mockServer";
import { renderToStaticMarkup } from "react-dom/server";
import { Siblings } from "../views/Siblings";
import { between, bind, HEAD, LIVE, renderView, snap, variant } from "./helpers";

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
      expect(query.get("branch_id")).toBe("live-forward-01");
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
      const link = buildDeepLink(target.key, ctx, "X", target.path_template.includes("{doctype}") ? "Sales Order" : undefined);
      expect(link.path).not.toMatch(/role|actor|PER-014|Commercial|grant/i);
    }
  });

  it("returns no link with a placeholder left in its path, and previews a complete example path for every application", () => {
    const ctx = bind("PER-014");
    // ERPNext needs a doctype. Without one there is a template and no link.
    expect(() => buildDeepLink("erpnext", ctx, "example")).toThrow("The link to erpnext needs a value for every placeholder in /app/{doctype}/{subject}");
    expect(buildDeepLink("erpnext", ctx, "example", "Sales Order").path).toBe("/app/sales-order/example");
    const html = renderToStaticMarkup(<Siblings snapshot={snap("PER-014")} go={() => undefined} handOff={() => undefined} />);
    const paths = [...html.matchAll(/data-preview-path="([^"]*)"/g)].map((m) => m[1].replace(/&amp;/g, "&"));
    expect(paths).toHaveLength(siblingTargets().length);
    for (const p of paths) expect(p).not.toMatch(/[{}]|%7B|%7D/i);
    expect(paths).toContain("/app/sales-order/example");
    expect(html).not.toMatch(/\{doctype\}|\{subject\}/);
    expect(html.match(/Preview hand-off with an example record/g)).toHaveLength(siblingTargets().length);
  });

  it("gives a real address only where a repository records one", () => {
    const ctx = bind("PER-014");
    const known = siblingTargets().filter((t) => t.status === "LIVE_ADDRESS_KNOWN").map((t) => t.key);
    expect(known).toEqual(["tar_twin"]);
    expect(buildDeepLink("tar_twin", ctx, "EVT-TAR5A-0001").href).toMatch(/^https:\/\/tar-frozen-work-list\.exe\.xyz\/twin\/\?site_id=REFA&branch_id=/);
    for (const target of siblingTargets().filter((t) => t.status === "NOT_ESTABLISHED")) {
      expect(buildDeepLink(target.key, ctx, "X", "Sales Order").href).toBeNull();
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

  it("finds a chain of links from the event to the margin for a reader who may see all of it, and none otherwise", () => {
    const full = buildGraphProjection(snap("PER-003"));
    const path = shortestPath(full, "EVT-TAR5A-0001", "MAR-5A-0412");
    expect(path).not.toBeNull();
    expect(path![0]).toBe("EVT-TAR5A-0001");
    expect(path![path!.length - 1]).toBe("MAR-5A-0412");
    const supervisor = buildGraphProjection(snap("PER-009"));
    expect(supervisor.nodes.some((n) => n.id === "MAR-5A-0412")).toBe(false);
    expect(snap("PER-009").questions.find((q) => q.key === "why")!.state).toBe("UNRESOLVED");
    // A chain of links shows relation. It never answers "why".
    expect(snap("PER-003").questions.find((q) => q.key === "why")!.state).toBe("RELATED_RECORDS");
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

  it("shows each gate's state per engine and warns that gate 5 is not passed in every engine", () => {
    const html = renderView(snap("PER-009"), "resilience");
    const pills = (n: number) => [...between(html, `data-gate="${n}"`, "</tr>").matchAll(/class="pill pill-(\w+)">([A-Z_]+)</g)].map((m) => `${m[2]}:${m[1]}`);
    for (const n of [1, 2, 3, 4, 6, 7, 8]) expect(pills(n), `gate ${n}`).toEqual(["PASS:ok", "PASS:ok", "PASS:ok"]);
    // Gate 5: pyshacl and Oxigraph pass, Relate Cypher is INCONCLUSIVE, and that is not shown as a pass.
    expect(pills(5)).toEqual(["PASS:ok", "PASS:ok", "INCONCLUSIVE:warn"]);
    const warnings = [...html.matchAll(/data-alert="GATE_NOT_PASSED"><strong>([^<]+)<\/strong>([^<]+)</g)].map((m) => m[1] + m[2]);
    expect(warnings).toEqual(["Semantic release gate 5 is not passed in every engine. INCONCLUSIVE blocks the claim. It does not count as a pass."]);
    // The states come from the records: a variant where gate 2 fails in one engine gains a second warning.
    const world = variant((w) => { w.records.find((r) => r.record_id === "GATE-2")!.payload.oxigraph_sparql = "FAIL"; });
    const changed = renderView(snap("PER-009", HEAD, LIVE, createMockState(), world), "resilience");
    expect([...changed.matchAll(/Semantic release gate (\d) is not passed/g)].map((m) => m[1])).toEqual(["2", "5"]);
    expect(between(changed, 'data-gate="2"', "</tr>")).toContain(">FAIL<");
    // A reader without platform operations access gets the one UNRESOLVED box and no gate.
    const credit = between(renderView(snap("PER-018"), "resilience"), 'data-view="resilience"', "</main>");
    expect(credit).toContain('data-state="UNRESOLVED"');
    expect(credit).not.toMatch(/data-gate|data-alert|INCONCLUSIVE/);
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
