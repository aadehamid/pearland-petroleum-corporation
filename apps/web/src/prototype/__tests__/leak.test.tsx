// Leak tests. The expected result comes from oracle.ts, which shares no code with the mock server.
import fs from "node:fs";
import path from "node:path";
import { describe, expect, it, vi } from "vitest";
import { addSeconds, formatNumber, formatUtcZ, parseUtcZ } from "../clock";
import { isQuotedFact, isUnresolved, UNRESOLVED, type Envelope, type QuotedFact } from "../contracts";
import { linksForRecord } from "../deepLinks";
import { buildWorldFixture, type WorldFixture } from "../fixtures/buildWorldFixture";
import { buildGraphProjection } from "../graph";
import { bindContext, buildSnapshot, compareBranches, createMockState, decideCrosswalk, decideProposal, resolveRecord, type MockState } from "../mockServer";
import { allContexts, between, bind, HEAD, LIVE, renderAllViews, renderView, snap, SCENARIO_C, variant, WHATIF, WORLD } from "./helpers";
import { forbiddenTokens, leaksIn, leaves, numberForms, occurs, oracleAdmitted, oracleCutoff, oracleIds, ownText, significantDigits, tokensOf, type Ctx, type Token } from "./oracle";
import { SHARED_VALUES } from "./sharedValues";

// Some tests in this file compare the server with the oracle for every role, branch and cutoff.
// The slowest takes about 2.3 s on a fast machine, close to Vitest's default limit of 5 s on a
// slower one. This file states its own limit so a slow machine does not fail it.
vi.setConfig({ testTimeout: 30_000 });

const CONTEXTS = allContexts();
// The names are test data kept outside apps/: two repository checks reject some of them there,
// tests included (tests/test_wm_telemetry_api.py and scripts/physical_graph.py). `npm test` runs
// from apps/web.
const NAMES_FILE = path.resolve(process.cwd(), "../../tests/resources/web_prototype_forbidden_names.json");
const NAMES_NEVER_ALLOWED: string[] = (JSON.parse(fs.readFileSync(NAMES_FILE, "utf8")) as { names: string[] }).names;

/**
 * The raw records behind a view after decisions: the fixture's records with the steward's
 * decisions on this branch written into the assertions, plus the records the decisions created.
 * These are inputs for the oracle. The oracle, not the server, decides who is admitted to them.
 */
function pool(world: WorldFixture, state: MockState, branch: string): Envelope[] {
  const decided = state.crosswalkDecisions[branch] ?? {};
  const records = world.records.map((r) => {
    const d = decided[r.record_id];
    return d ? { ...r, payload: { ...r.payload, status: d.status, steward_ref: d.steward_actor_id, decision_ref: "Decided in this prototype session" } } : r;
  });
  return [...records, ...state.overlay];
}

/** ADR-0101, decision 7: IDENTITY_STEWARD sees the canonical identifier in an assertion, and that field only. */
function stewardIdentifiers(world: WorldFixture, ctx: Ctx, admitted: Envelope[]): Envelope[] {
  const role = world.personas.find((p) => p.actor_id === ctx.actor)!.role;
  if (role !== "IDENTITY_STEWARD") return [];
  return admitted.filter((r) => r.record_type === "crosswalk_assertion").map((r) => ({ ...r, record_id: `${r.record_id}#canonical_ref`, payload: { identifier: (r.payload.canonical_ref as { value: string }).value } }));
}

function expectation(world: WorldFixture, state: MockState, ctx: Ctx, also: Ctx[] = []) {
  const all = pool(world, state, ctx.branch);
  const admitted = [ctx, ...also].flatMap((c) => oracleAdmitted(world, c, pool(world, state, c.branch)));
  const ids = new Set(admitted.map((r) => r.record_id));
  const everything = [...all, ...also.flatMap((c) => pool(world, state, c.branch))];
  const hidden = everything.filter((r) => !ids.has(r.record_id));
  const allowed = [...admitted, ...stewardIdentifiers(world, ctx, admitted)];
  return { ids: oracleIds(world, ctx, all), forbidden: forbiddenTokens(hidden, allowed, SHARED_VALUES) };
}

/** Everything the reader receives for one context: port responses, the Explorer's graph, and every screen with a hand-off open. */
function received(world: WorldFixture, state: MockState, ctx: Ctx): { ids: string[]; text: string } {
  const binding = bindContext(world, { site_id: "REFA", branch_id: ctx.branch, actor_id: ctx.actor, requested_cutoff_utc: ctx.cutoff });
  const snapshot = buildSnapshot(world, state, binding);
  const projection = buildGraphProjection(snapshot);
  const handOff = snapshot.records.flatMap((r) => linksForRecord(r, snapshot.context))[0] ?? null;
  const text = [JSON.stringify(snapshot), JSON.stringify(projection), renderAllViews(snapshot, { handOffLink: handOff })].join("\n");
  return { ids: snapshot.records.map((r) => r.record_id).sort(), text };
}

function scan(world: WorldFixture, state: MockState, contexts: Ctx[]): string[] {
  const problems: string[] = [];
  for (const ctx of contexts) {
    const want = expectation(world, state, ctx);
    const got = received(world, state, ctx);
    const where = `${ctx.actor} on ${ctx.branch} at ${ctx.cutoff}`;
    if (JSON.stringify(got.ids) !== JSON.stringify(want.ids)) {
      const extra = got.ids.filter((id) => !want.ids.includes(id));
      const missing = want.ids.filter((id) => !got.ids.includes(id));
      problems.push(`${where}: server admitted ${extra.join(",") || "nothing"} beyond the oracle and left out ${missing.join(",") || "nothing"}`);
    }
    for (const token of leaksIn(got.text, want.forbidden)) problems.push(`${where}: leaked "${token}"`);
  }
  return problems;
}

describe("the server admits exactly what the rule admits", () => {
  it("covers every persona, branch and cutoff choice, including denied, future and off-branch records", () => {
    expect(CONTEXTS.length).toBe(WORLD.personas.length * 16);
    const sizes = CONTEXTS.map((c) => oracleIds(WORLD, c).length);
    expect(Math.min(...sizes)).toBeLessThan(10);
    expect(Math.max(...sizes)).toBeGreaterThan(60);
    // The oracle is not vacuous: it hides something from every reader.
    for (const c of CONTEXTS) expect(oracleIds(WORLD, c).length).toBeLessThan(WORLD.records.length);
  });

  it("forbids, for a reader with finance and commercial access only, the values that belong to hidden records", () => {
    const { forbidden } = expectation(WORLD, createMockState(), { actor: "PER-018", branch: LIVE, cutoff: HEAD });
    const values = new Set(forbidden.map((t) => t.value));
    for (const value of ["1979059.4", "1,979,059.40", "$1,979,059.40", "QUALITY_HOLD", "LOT-5A-0412", "TK-301", "REFA.DHT.FI_5101.PV", "5A_FI5101", "EVT-TAR5A-0001", "Unit 5A turnaround activity completed 8 hours early", "38,400", "RECOVERY_GAP", "POSTCUTOFF-CANARY-DN-7f3a", "R25-HOLDOUT-CANARY-ab47", "HARVEY-BRANCH-CANARY-5d1c"]) {
      expect(values.has(value), value).toBe(true);
    }
    // Their own records are not forbidden to them.
    for (const value of ["659686.47", "$659,686.47", "MAR-5A-0412", "CUST-07", "SAL-ORD-2028-00412"]) expect(values.has(value), value).toBe(false);
    expect(forbidden.length).toBeGreaterThan(400);
  });

  it("returns the oracle's admitted ids and no forbidden token, in port responses, the graph projection and every screen", () => {
    expect(scan(WORLD, createMockState(), CONTEXTS)).toEqual([]);
  }, 120_000);

  it("holds after an approval with a blocked write-back, an executed approval, a denial and steward decisions", () => {
    const atHead = WORLD.personas.flatMap((p) => [LIVE, WHATIF].map((branch) => ({ actor: p.actor_id, branch, cutoff: HEAD })));
    const scenarios: Array<[string, (state: MockState) => unknown[]]> = [
      ["approve with a blocked write-back", (s) => [decideProposal(WORLD, s, bind("PER-014"), "PROP-0412-01", "APPROVED")]],
      ["approve and execute", (s) => [decideProposal(WORLD, s, bind("PER-009"), "PROP-0412-02", "APPROVED")]],
      ["deny", (s) => [decideProposal(WORLD, s, bind("PER-014"), "PROP-0412-01", "DENIED")]],
      ["crosswalk accept and reject", (s) => [decideCrosswalk(WORLD, s, bind("PER-001"), "CWA-0003", "ACCEPTED"), decideCrosswalk(WORLD, s, bind("PER-001"), "CWA-0004", "REJECTED")]],
    ];
    for (const [name, run] of scenarios) {
      const state = createMockState();
      for (const outcome of run(state)) expect(outcome, name).toMatchObject({ ok: true });
      expect(scan(WORLD, state, atHead), name).toEqual([]);
    }
  }, 120_000);

  it("holds for the branch comparison result and the screen that shows it", () => {
    const problems: string[] = [];
    const state = createMockState();
    for (const persona of WORLD.personas) {
      for (const branch of WORLD.branches) {
        for (const other of WORLD.branches.filter((b) => b.branch_id !== branch.branch_id)) {
          const ctx: Ctx = { actor: persona.actor_id, branch: branch.branch_id, cutoff: branch.head_utc };
          const otherCtx: Ctx = { actor: persona.actor_id, branch: other.branch_id, cutoff: oracleCutoff(WORLD, { ...ctx, branch: other.branch_id }) };
          const binding = bind(ctx.actor, ctx.cutoff, ctx.branch);
          const comparison = compareBranches(WORLD, state, binding, other.branch_id);
          const html = renderView(buildSnapshot(WORLD, state, binding), "branches", null, { comparison, compareWith: other.branch_id });
          const { forbidden } = expectation(WORLD, state, ctx, [otherCtx]);
          for (const token of leaksIn(JSON.stringify(comparison) + html, forbidden)) problems.push(`${ctx.actor} ${ctx.branch} vs ${other.branch_id}: leaked "${token}"`);
        }
      }
    }
    expect(problems).toEqual([]);
  }, 120_000);

  it("holds for every refusal a decision port returns", () => {
    const problems: string[] = [];
    const proposals = WORLD.records.filter((r) => r.record_type === "action_proposal").map((r) => r.record_id);
    const assertions = WORLD.records.filter((r) => r.record_type === "crosswalk_assertion").map((r) => r.record_id);
    for (const persona of WORLD.personas) {
      for (const cutoff of [HEAD, "2028-04-02T15:00:00.000000Z"]) {
        const ctx: Ctx = { actor: persona.actor_id, branch: LIVE, cutoff };
        const { forbidden } = expectation(WORLD, createMockState(), ctx);
        const outcomes = [
          ...proposals.flatMap((id) => (["APPROVED", "DENIED"] as const).map((d) => decideProposal(WORLD, createMockState(), bind(ctx.actor, cutoff), id, d))),
          ...assertions.flatMap((id) => (["ACCEPTED", "REJECTED"] as const).map((d) => decideCrosswalk(WORLD, createMockState(), bind(ctx.actor, cutoff), id, d))),
        ];
        for (const token of leaksIn(JSON.stringify(outcomes), forbidden)) problems.push(`${ctx.actor} at ${cutoff}: a decision answer leaked "${token}"`);
      }
    }
    expect(problems).toEqual([]);
  });
});

describe("each admission predicate, isolated in a variant world", () => {
  const record = (id: string, change: Partial<Envelope>, at: string): Envelope => ({
    record_id: id, record_type: "equipment", grant_scope: "commercial_crm", branch_id: LIVE, split: "live_branch", provenance_class: "SYNTHETIC", source_system: "ppc_core",
    clocks: { effective_at_utc: at, recorded_at_utc: at, ingested_at_utc: at }, payload: { name: `VARIANT-CANARY-${id}` }, links: [], ...change,
  });
  // PER-018 is the Credit Manager: finance_gl and commercial_crm in the fixture, nothing else.
  const check = (world: WorldFixture, ctx: Ctx, id: string, admitted: boolean) => {
    const got = received(world, createMockState(), ctx);
    expect(got.ids, `${id} at ${ctx.cutoff} on ${ctx.branch}`).toEqual(oracleIds(world, ctx));
    expect(got.ids.includes(id), `${id} at ${ctx.cutoff} on ${ctx.branch}`).toBe(admitted);
    expect(got.text.includes(`VARIANT-CANARY-${id}`), `${id} text at ${ctx.cutoff}`).toBe(admitted);
  };
  const credit = (cutoff: string, branch: string = LIVE): Ctx => ({ actor: "PER-018", branch, cutoff });
  const BEFORE = "2028-04-02T13:59:59.999999Z";
  const AT = "2028-04-02T14:00:00.000000Z";
  const grant = (change: Partial<WorldFixture["grants"][number]>): WorldFixture["grants"][number] => ({
    grant_id: "AG-VARIANT", role: "Credit Manager", scope: "engineering_config", effect: "ALLOW",
    valid_from_utc: "2025-07-01T05:00:00.000000Z", valid_until_utc: null, recorded_at_utc: "2025-07-01T05:00:00.000000Z", revoked_at_utc: null, ...change,
  });

  it("a parent record at the fork instant is inherited and one a microsecond later is not", () => {
    const world = variant((w) => {
      w.records.push(record("V-AT-FORK", { branch_id: "wm2-baseline", split: "development" }, "2028-04-01T05:00:00.000000Z"));
      w.records.push(record("V-AFTER-FORK", { branch_id: "wm2-baseline", split: "development" }, "2028-04-01T05:00:00.000001Z"));
    });
    check(world, credit(HEAD), "V-AT-FORK", true);
    check(world, credit(HEAD), "V-AFTER-FORK", false);
  });

  it("a record ingested exactly at the cutoff is admitted and one a microsecond later is not", () => {
    const world = variant((w) => { w.records.push(record("V-INGEST", {}, AT)); });
    check(world, credit(AT), "V-INGEST", true);
    check(world, credit(BEFORE), "V-INGEST", false);
  });

  it("a grant no longer applies at valid_until itself", () => {
    const world = variant((w) => {
      w.grants.push(grant({ valid_until_utc: AT }));
      w.records.push(record("V-GRANT-END", { grant_scope: "engineering_config" }, "2028-04-02T12:00:00.000000Z"));
    });
    check(world, credit(BEFORE), "V-GRANT-END", true);
    check(world, credit(AT), "V-GRANT-END", false);
  });

  it("a grant recorded after the cutoff does not apply, however early its valid_from", () => {
    const world = variant((w) => {
      w.grants.push(grant({ recorded_at_utc: AT }));
      w.records.push(record("V-BACKDATED", { grant_scope: "engineering_config" }, "2028-04-02T12:00:00.000000Z"));
    });
    check(world, credit(BEFORE), "V-BACKDATED", false);
    check(world, credit(AT), "V-BACKDATED", true);
  });

  it("an active DENY beats an active ALLOW from the instant it starts", () => {
    const world = variant((w) => {
      w.grants.push(grant({ scope: "commercial_crm", effect: "DENY", valid_from_utc: AT, recorded_at_utc: AT }));
      w.records.push(record("V-DENY", {}, "2028-04-02T12:00:00.000000Z"));
    });
    check(world, credit(BEFORE), "V-DENY", true);
    check(world, credit(AT), "V-DENY", false);
  });

  it("a revocation applies from its own instant", () => {
    const world = variant((w) => {
      for (const g of w.grants) if (g.role === "Credit Manager" && g.scope === "commercial_crm") g.revoked_at_utc = AT;
      w.records.push(record("V-REVOKED", {}, "2028-04-02T12:00:00.000000Z"));
    });
    check(world, credit(BEFORE), "V-REVOKED", true);
    check(world, credit(AT), "V-REVOKED", false);
  });

  it("an r25_holdout record is never admitted, and its twin in another split is", () => {
    const world = variant((w) => {
      w.records.push(record("V-HOLDOUT", { split: "r25_holdout" }, "2028-04-02T12:00:00.000000Z"));
      w.records.push(record("V-TWIN", {}, "2028-04-02T12:00:00.000000Z"));
    });
    check(world, credit(HEAD), "V-HOLDOUT", false);
    check(world, credit(HEAD), "V-TWIN", true);
  });

  it("a record on another branch is admitted there and nowhere else", () => {
    const world = variant((w) => { w.records.push(record("V-OTHER-BRANCH", { branch_id: WHATIF }, "2028-04-02T12:00:00.000000Z")); });
    check(world, credit(HEAD, WHATIF), "V-OTHER-BRANCH", true);
    check(world, credit(HEAD, LIVE), "V-OTHER-BRANCH", false);
    check(world, { actor: "PER-018", branch: SCENARIO_C, cutoff: "2017-08-31T05:00:00.000000Z" }, "V-OTHER-BRANCH", false);
  });

  it("a role with no grant sees nothing, and a role with every grant still loses future and off-branch records", () => {
    const world = variant((w) => { w.personas.push({ actor_id: "PER-900", role: "No Grants", assignment_id: "ASG-900", is_human: true, note: "variant" }); });
    expect(received(world, createMockState(), { actor: "PER-900", branch: LIVE, cutoff: HEAD }).ids).toEqual([]);
    // A role that holds an ALLOW grant for every scope a record uses, from the start of the timeline.
    const scopes = [...new Set(WORLD.records.map((r) => r.grant_scope))];
    const everything = variant((w) => {
      w.personas.push({ actor_id: "PER-901", role: "All Grants", assignment_id: "ASG-901", is_human: true, note: "variant" });
      scopes.forEach((scope, i) => w.grants.push({ grant_id: `AG-V-ALL-${i}`, role: "All Grants", scope, effect: "ALLOW", valid_from_utc: "2025-07-01T05:00:00.000000Z", valid_until_utc: null, recorded_at_utc: "2025-07-01T05:00:00.000000Z", revoked_at_utc: null }));
    });
    const ctx: Ctx = { actor: "PER-901", branch: LIVE, cutoff: HEAD };
    const all = received(everything, createMockState(), ctx).ids;
    expect(all).toEqual(oracleIds(everything, ctx));
    // The grants hide nothing from this role: it gets every scope, and every record of the live branch that is ingested by the cutoff and is not held out.
    const got = everything.records.filter((r) => all.includes(r.record_id));
    expect(new Set(got.map((r) => r.grant_scope))).toEqual(new Set(scopes));
    const liveByCutoff = everything.records.filter((r) => r.branch_id === LIVE && r.split !== "r25_holdout" && r.clocks.ingested_at_utc <= HEAD);
    expect(liveByCutoff.length).toBeGreaterThan(50);
    for (const r of liveByCutoff) expect(all, r.record_id).toContain(r.record_id);
    // What it still loses: a record ingested after the cutoff, a record on a branch outside the lineage, and the held-out record.
    const lost = everything.records.filter((r) => !all.includes(r.record_id));
    expect(lost.filter((r) => r.branch_id === LIVE && r.split !== "r25_holdout").every((r) => r.clocks.ingested_at_utc > HEAD)).toBe(true);
    for (const hidden of ["DN-LIVE-0007", "SINV-LIVE-0007", "CLOSE-2028-05", "EVT-HARVEY-0001", "KPI-WHATIF-ATP"]) expect(lost.map((r) => r.record_id), hidden).toContain(hidden);
    expect(lost.some((r) => r.split === "r25_holdout")).toBe(true);
    expect(all.some((id) => everything.records.find((r) => r.record_id === id)!.branch_id === WHATIF)).toBe(false);
  });
});

describe("own facts and quoted facts", () => {
  const record = (actor: string, id: string, cutoff = HEAD) => snap(actor, cutoff).records.find((r) => r.record_id === id)!;
  const statements = (value: unknown) => (value as Array<{ statement: string }>).map((v) => v.statement);

  it("keeps the Margin-at-Risk figure for every finance reader and returns each input only with its owner", () => {
    const rate = "Daily rate: 1,979,059.40 USD/day, the lost profit opportunity from the planning LP.";
    const interval = "Interval: 8 h, the time by which the turnaround activity completed early.";
    const formula = "1,979,059.40 USD/day * 8 h / 24 h = 659,686.47 USD";
    // Commercial Manager reads the LP run and the event. Credit Manager reads neither.
    expect(statements(record("PER-014", "MAR-5A-0412").payload.derivation)).toEqual([rate, interval, formula]);
    const credit = record("PER-018", "MAR-5A-0412");
    expect(credit.payload.prorated_planning_exposure_usd).toBe(659686.47);
    expect(credit.provenance_class).toBe("DERIVED");
    expect(credit.payload.derivation).toEqual([]);
    expect(Object.keys(credit.payload).sort()).toEqual(["data_product", "derivation", "note", "prorated_planning_exposure_usd", "title"]);
    const all = snap("PER-018");
    const text = JSON.stringify(all) + renderAllViews(all);
    for (const hidden of ["1,979,059", "1979059", "Interval: 8 h", "8 h /", "completed early", "planning LP", "hours_early", "lpo_usd_per_day"]) expect(text, hidden).not.toContain(hidden);
    expect(text).toContain("$659,686.47");
  });

  it("returns one input without the other to a reader who may see only one owner", () => {
    // A finance reader with supply chain access and no turnaround access.
    const world = variant((w) => {
      w.personas.push({ actor_id: "PER-901", role: "Planner", assignment_id: "ASG-901", is_human: true, note: "variant" });
      for (const scope of ["finance_gl", "supply_chain_logistics"] as const) {
        w.grants.push({ grant_id: `AG-V-${scope}`, role: "Planner", scope, effect: "ALLOW", valid_from_utc: "2025-07-01T05:00:00.000000Z", valid_until_utc: null, recorded_at_utc: "2025-07-01T05:00:00.000000Z", revoked_at_utc: null });
      }
    });
    const mar = snap("PER-901", HEAD, LIVE, createMockState(), world).records.find((r) => r.record_id === "MAR-5A-0412")!;
    expect(statements(mar.payload.derivation)).toEqual(["Daily rate: 1,979,059.40 USD/day, the lost profit opportunity from the planning LP."]);
  });

  it("gives the Credit Manager no value that follows the event's interval, apart from the Margin-at-Risk figure itself", () => {
    // The builder makes the same world for another interval. The event, the asset availability record and the
    // Margin-at-Risk figure follow the interval. The Credit Manager may see only the last of the three.
    const figures = (world: WorldFixture) => {
      const usd = Number(world.records.find((r) => r.record_id === "MAR-5A-0412")!.payload.prorated_planning_exposure_usd);
      return [String(usd), formatNumber(usd, 2)];
    };
    // Every response and every screen for one reader, in every context, before and after a blocked approval. The figure is masked.
    const everything = (world: WorldFixture, actor: string) => {
      const state = createMockState();
      const texts: string[] = [];
      for (const decided of [false, true]) {
        if (decided) expect(decideProposal(world, state, bind("PER-014", HEAD, LIVE, world), "PROP-0412-01", "APPROVED")).toMatchObject({ ok: true });
        for (const ctx of allContexts(world).filter((c) => c.actor === actor)) texts.push(received(world, state, ctx).text);
      }
      let text = texts.join("\n");
      for (const figure of figures(world)) text = text.split(figure).join("<exposure>");
      return text;
    };
    const base = everything(WORLD, "PER-018");
    expect(base).toContain("<exposure>");
    expect(figures(WORLD)).toEqual(["659686.47", "659,686.47"]);
    for (const hoursEarly of [3, 5, 13]) {
      const other = buildWorldFixture({ hoursEarly });
      expect(other.records.find((r) => r.record_id === "EVT-TAR5A-0001")!.payload.hours_early).toBe(hoursEarly);
      expect(figures(other)[0], String(hoursEarly)).not.toBe("659686.47");
      // Nothing else the Credit Manager receives changes with the interval.
      expect(everything(other, "PER-018") === base, `interval ${hoursEarly}`).toBe(true);
      // The comparison can tell: a reader who may see the event receives something else.
      expect(everything(other, "PER-014") === everything(WORLD, "PER-014"), `interval ${hoursEarly}, Commercial Manager`).toBe(false);
    }
    // The reschedule term is the Option's own and the proposal's own, whatever the interval. The schedule revision holds no slot.
    for (const hoursEarly of [3, 8, 13]) {
      const world = buildWorldFixture({ hoursEarly });
      const payload = (id: string) => world.records.find((r) => r.record_id === id)!.payload;
      expect(Object.keys(payload("SCHED-REV-0007")).sort()).toEqual(["engine", "optimality", "release_state", "respects", "solver_status", "title"]);
      expect(payload("SO-LIVE-0007").due_at_utc).toBe("2028-04-02T22:00:00.000000Z");
      expect(payload("PROP-0412-01").delivery_reschedule_hours).toBe(6);
      expect((payload("OPT-0412-1").terms as Record<string, unknown>).time_window).toEqual({
        value: "Deliver 6 hours before the due time of sales order SO-LIVE-0007.",
        basis: ["SO-LIVE-0007"],
      });
      expect(JSON.stringify(payload("OPT-0412-1"))).not.toContain("delivery_reschedule_hours");
    }
  });

  it("shows the calculation on the screen only when the server returned it, and says nothing otherwise", () => {
    const stage = (actor: string) => renderView(snap(actor), "chain");
    expect(stage("PER-014")).toContain("1,979,059.40 USD/day * 8 h / 24 h = 659,686.47 USD");
    const card = (html: string) => between(html, 'data-record-type="margin_at_risk"', "</article>");
    expect(card(stage("PER-014"))).toContain("data-quoted");
    const credit = card(stage("PER-018"));
    expect(credit).toContain("Margin-at-Risk refresh");
    expect(credit).toContain("$659,686.47");
    expect(credit).not.toMatch(/data-quoted|<dt>derivation|USD\/day|UNRESOLVED/);
  });

  it("puts an UNRESOLVED object in a fixed slot and omits a list element, with no count", () => {
    const world = variant((w) => {
      const mar = w.records.find((r) => r.record_id === "MAR-5A-0412")!;
      mar.payload.slot = { statement: "VARIANT-CANARY-SLOT", basis: ["LPRUN-0412-R2"] };
      mar.payload.nested = { inner: [{ statement: "VARIANT-CANARY-NESTED", basis: ["EVT-TAR5A-0001"] }] };
    });
    const seen = (actor: string) => snap(actor, HEAD, LIVE, createMockState(), world).records.find((r) => r.record_id === "MAR-5A-0412")!.payload;
    expect(seen("PER-018").slot).toBe(UNRESOLVED);
    expect(seen("PER-018").nested).toEqual({ inner: [] });
    expect(JSON.stringify(seen("PER-018"))).not.toContain("VARIANT-CANARY");
    expect(seen("PER-014").slot).toEqual({ statement: "VARIANT-CANARY-SLOT", basis: ["LPRUN-0412-R2"] });
    expect(JSON.stringify(seen("PER-014").nested)).toContain("VARIANT-CANARY-NESTED");
  });

  it("returns the cause of a blocked write-back step only to a reader who may see the cause", () => {
    const state = createMockState();
    expect(decideProposal(WORLD, state, bind("PER-014"), "PROP-0412-01", "APPROVED")).toMatchObject({ ok: true });
    const causes = (actor: string) => buildSnapshot(WORLD, state, bind(actor)).records.filter((r) => r.record_type === "writeback_step_receipt").map((r) => r.payload.blocked_by);
    // Commercial Manager reads lab records and not platform operations records.
    expect(causes("PER-014")).toEqual([[], [{ record_id: "LOT-5A-0412", basis: ["LOT-5A-0412"] }], []]);
    expect(causes("PER-018")).toEqual([[], [], []]);
    // Refinery Operations Manager reads both.
    expect(causes("PER-003")).toEqual([[{ record_id: "BKP-mariadb", basis: ["BKP-mariadb"] }], [{ record_id: "LOT-5A-0412", basis: ["LOT-5A-0412"] }], []]);
    expect(renderView(buildSnapshot(WORLD, state, bind("PER-003")), "approvals", "PROP-0412-01")).toContain('data-blocked-by="BKP-mariadb"');
    expect(renderView(buildSnapshot(WORLD, state, bind("PER-018")), "approvals", "PROP-0412-01")).not.toContain("data-blocked-by");
  });
  it("gives the Credit Manager the reschedule as own terms of admitted records, and holds the delivery slot and the shift in no refused record", () => {
    const admitted = oracleAdmitted(WORLD, { actor: "PER-018", branch: LIVE, cutoff: HEAD });
    const admittedIds = new Set(admitted.map((r) => r.record_id));
    const own = ownText(admitted);
    const fixture = (id: string) => WORLD.records.find((r) => r.record_id === id)!;
    // A payload without its quoted facts, and its quoted facts alone. A withheld fact is in neither.
    const ownFields = (value: unknown): unknown => {
      if (Array.isArray(value)) return value.filter((v) => !isQuotedFact(v)).map(ownFields);
      if (value !== null && typeof value === "object") return Object.fromEntries(Object.entries(value).filter(([, v]) => !isQuotedFact(v) && !isUnresolved(v)).map(([k, v]) => [k, ownFields(v)]));
      return value;
    };
    const quotedFacts = (value: unknown, out: QuotedFact[] = []): QuotedFact[] => {
      if (isQuotedFact(value)) out.push(value);
      else if (Array.isArray(value)) value.forEach((v) => quotedFacts(v, out));
      else if (value !== null && typeof value === "object") Object.values(value).forEach((v) => quotedFacts(v, out));
      return out;
    };
    for (const id of ["PROP-0412-01", "OPT-0412-1", "SO-LIVE-0007"]) {
      const got = record("PER-018", id);
      // Every own value served is a field of this record in the fixture.
      expect(ownFields(got.payload), id).toEqual(ownFields(fixture(id).payload));
      for (const fact of quotedFacts(got.payload)) {
        // Every quoted fact served is the fixture's and names only records this reader is admitted to.
        expect(quotedFacts(fixture(id).payload), id).toContainEqual(fact);
        expect(fact.basis.filter((b) => !admittedIds.has(b)), id).toEqual([]);
        // Every identifier and figure in it is an own field of an admitted record.
        const tokens = tokensOf(leaves({ ...fact, basis: [] }, false)).filter((t) => t.kind !== "text");
        expect(tokens.filter((t) => !occurs(own, t)).map((t) => t.value), id).toEqual([]);
      }
    }
    // The reader gets the shift as the proposal's own field, and the time window as the Option's own term.
    const hours = Number(record("PER-018", "PROP-0412-01").payload.delivery_reschedule_hours);
    expect(hours).toBeGreaterThan(0);
    expect((record("PER-018", "OPT-0412-1").payload.terms as Record<string, unknown>).time_window).toEqual({ value: `Deliver ${hours} hours before the due time of sales order SO-LIVE-0007.`, basis: ["SO-LIVE-0007"] });
    // The slot those two imply is the order's due time less the shift. No record this reader is refused holds the slot or the shift.
    const slot = addSeconds(String(record("PER-018", "SO-LIVE-0007").payload.due_at_utc), -hours * 3600);
    const states = (r: Envelope): string[] => {
      const text = JSON.stringify(r.payload);
      const found: string[] = [];
      if (text.includes(slot) || text.includes(formatUtcZ(slot)) || text.includes(slot.slice(11, 16))) found.push("the slot");
      if (new RegExp(`(?<![\\d.,:])${hours} ?(?:h|hours?|hrs?)\\b`).test(text)) found.push("the shift in words");
      if (/resched\w*_hours|delivery_slot/.test(text)) found.push("a slot or shift field");
      return found.map((what) => `${r.record_id}: ${what}`);
    };
    const refused = WORLD.records.filter((r) => !admittedIds.has(r.record_id));
    expect(refused.map((r) => r.record_id)).toEqual(expect.arrayContaining(["SCHED-REV-0007", "MOV-0412-01", "EVT-TAR5A-0001"]));
    expect(refused.flatMap(states)).toEqual([]);
    // The check can tell: the proposal and the Option state the shift, and a schedule revision that held the slot would be found.
    expect(states(fixture("PROP-0412-01"))).toEqual(["PROP-0412-01: a slot or shift field"]);
    expect(states(fixture("OPT-0412-1"))).toEqual(["OPT-0412-1: the shift in words"]);
    expect(states({ ...fixture("SCHED-REV-0007"), payload: { revised_delivery_slot_utc: slot } })).toEqual(["SCHED-REV-0007: the slot", "SCHED-REV-0007: a slot or shift field"]);
  });

  it("gives a reader who may not see the customer's penalty rate no figure computed from it", () => {
    const RATE_KEY = "shortfall_penalty_usd_per_bbl";
    const holders = WORLD.records.filter((r) => typeof r.payload[RATE_KEY] === "number");
    expect(holders.map((r) => [r.record_id, r.grant_scope])).toEqual([["CUST-07", "commercial_crm"]]);
    // Every volume in the fixture: a number under a key that names barrels, a volume or a quantity. A key that
    // names a rate per barrel holds no volume.
    const volumes = new Set<number>();
    const collect = (value: unknown, key: string): void => {
      if (typeof value === "number") { if (/bbl|volume|quantity/.test(key) && !/per_bbl/.test(key)) volumes.add(value); }
      else if (Array.isArray(value)) value.forEach((v) => collect(v, key));
      else if (value !== null && typeof value === "object") Object.entries(value).forEach(([k, v]) => collect(v, k));
    };
    for (const r of WORLD.records) collect(r.payload, "");
    // The candidates: the rate times each volume above zero, in every form the screens print a number. No candidate
    // is dropped for having few significant digits, as the general token scan drops 78,000.
    const products = holders.flatMap((h) => [...volumes].map((v) => Number(h.payload[RATE_KEY]) * v)).filter((n) => n > 0);
    const candidates: Token[] = products.flatMap((n) => numberForms(n).map((value) => ({ kind: "number" as const, value })));
    expect(products.length).toBeGreaterThanOrEqual(5);
    const state = createMockState();
    const without: string[] = [];
    const problems: string[] = [];
    let seenByOwner = 0;
    for (const ctx of CONTEXTS) {
      const admitted = oracleAdmitted(WORLD, ctx);
      // What the rule admits for this reader, and everything the server and the screens give this reader.
      const text = [JSON.stringify(admitted.map((r) => r.payload)), received(WORLD, state, ctx).text].join("\n");
      const found = candidates.filter((t) => occurs(text, t)).map((t) => t.value);
      const where = `${ctx.actor} on ${ctx.branch} at ${ctx.cutoff}`;
      if (admitted.some((r) => holders.includes(r))) { seenByOwner += found.length; continue; }
      without.push(where);
      for (const value of found) problems.push(`${where}: ${value}`);
    }
    expect(problems).toEqual([]);
    // The readers checked include the two roles that read the schedule revision with no commercial grant, at 14:00:00Z.
    for (const actor of ["PER-009", "PER-027"]) expect(without).toContain(`${actor} on ${LIVE} at 2028-04-02T14:00:00.000000Z`);
    // The check can tell: a reader who may see the rate does receive such a figure.
    expect(seenByOwner).toBeGreaterThan(0);
  });

  it("gives a reader with the plant grant and no maintenance grant the two availability times and no statement of the interval between them", () => {
    for (const hoursEarly of [3, 8, 13]) {
      const world = buildWorldFixture({ hoursEarly });
      const ctx: Ctx = { actor: "PER-027", branch: LIVE, cutoff: "2028-04-02T14:00:00.000000Z" };
      const scopes = new Set(oracleAdmitted(world, ctx).map((r) => r.grant_scope));
      expect(scopes.has("plant_physics") && !scopes.has("maintenance_tar"), String(hoursEarly)).toBe(true);
      const ids = oracleIds(world, ctx);
      expect(ids).toContain("AA-5A-0001");
      expect(ids).not.toContain("EVT-TAR5A-0001");
      const text = received(world, createMockState(), ctx).text;
      // The reader receives the two times, which are the availability record's own fields. The interval is computed from them here.
      const availability = world.records.find((r) => r.record_id === "AA-5A-0001")!.payload;
      const from = String(availability.available_from_utc);
      const before = String(availability.previous_available_from_utc);
      for (const instant of [from, before]) expect(text, instant).toContain(instant);
      const hours = Number((parseUtcZ(before) - parseUtcZ(from)) / 3_600_000_000n);
      expect(hours).toBe(hoursEarly);
      // No title and no text states that interval, in hours, minutes or seconds.
      const interval = new RegExp(`(?<![\\d.,:])(?:${hours} ?(?:h|hours?|hrs?)\\b|PT${hours}H|${hours * 60} ?min|${hours * 3600} ?s(?:ec|\\b))`);
      expect(interval.exec(text)?.[0], String(hoursEarly)).toBeUndefined();
      expect(text).not.toMatch(/earlier than planned|completed early|hours_early/);
      expect(String(availability.title)).toBe("Unit 5A availability update");
      // The event's own fields are absent: its id and every own value.
      const event = world.records.find((r) => r.record_id === "EVT-TAR5A-0001")!;
      const eventTokens: Token[] = [{ kind: "id", value: event.record_id }, ...tokensOf(leaves(event.payload, true))];
      expect(eventTokens.length).toBeGreaterThanOrEqual(5);
      expect(leaksIn(text, eventTokens), String(hoursEarly)).toEqual([]);
      // The check can tell: a reader who may see the event receives the interval and the event's fields.
      const manager = received(world, createMockState(), { ...ctx, actor: "PER-003" }).text;
      expect(interval.test(manager), String(hoursEarly)).toBe(true);
      expect(leaksIn(manager, eventTokens).length).toBe(eventTokens.length);
    }
  });
});

describe("fixture lint: who owns a distinctive value", () => {
  const shared = new Set(SHARED_VALUES.map((s) => s.value));
  const idsOf = (text: string) => WORLD.records.map((r) => r.record_id).filter((id) => new RegExp(`(?<![A-Za-z0-9_.-])${id.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?![A-Za-z0-9_-])`).test(text));
  const tags = WORLD.records.filter((r) => r.record_type === "ot_tag").map((r) => String(r.payload.canonical_tag));

  /** The distinctive values in a list of leaves: record ids, tag names and numbers with 4 or more significant digits. */
  function distinctive(values: Array<string | number>): string[] {
    const out = new Set<string>();
    for (const v of values) {
      if (typeof v === "number") { if (significantDigits(v) >= 4) out.add(String(v)); continue; }
      for (const id of idsOf(v)) out.add(id);
      for (const tag of tags) if (v.includes(tag)) out.add(tag);
      for (const q of v.match(/\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d+/g) ?? []) if (significantDigits(q) >= 4) out.add(String(Number(q.replace(/,/g, ""))));
    }
    return [...out];
  }

  it("a distinctive value is an own fact under one grant scope only, unless SHARED_VALUES lists it", () => {
    const scopes = new Map<string, Set<string>>();
    for (const r of WORLD.records) {
      for (const value of distinctive([r.record_id, ...leaves(r.payload, true)])) {
        scopes.set(value, (scopes.get(value) ?? new Set()).add(r.grant_scope));
      }
    }
    const crossing = [...scopes.entries()].filter(([value, set]) => set.size > 1 && !shared.has(value)).map(([value, set]) => `${value}: ${[...set].sort().join(", ")}`);
    expect(crossing).toEqual([]);
    expect(scopes.size).toBeGreaterThan(WORLD.records.length);
  });

  it("every distinctive value in a quoted fact is an own fact of its basis records or of the record that quotes it", () => {
    const problems: string[] = [];
    let quoted = 0;
    const visit = (holder: Envelope, value: unknown): void => {
      if (Array.isArray(value)) return value.forEach((v) => visit(holder, v));
      if (value === null || typeof value !== "object") return;
      const basis = (value as { basis?: unknown }).basis;
      if (!Array.isArray(basis)) return Object.values(value).forEach((v) => visit(holder, v));
      quoted += 1;
      const owners = [holder, ...basis.map((id) => WORLD.records.find((r) => r.record_id === id)!)];
      for (const id of basis) if (!WORLD.records.some((r) => r.record_id === id)) problems.push(`${holder.record_id}: basis ${String(id)} is not a record`);
      const owned = new Set(owners.filter(Boolean).flatMap((r) => distinctive([r.record_id, ...leaves(r.payload, true)])));
      const { basis: _basis, ...rest } = value as Record<string, unknown>;
      for (const v of distinctive(leaves(rest, false))) if (!owned.has(v)) problems.push(`${holder.record_id}: "${v}" is not a fact of ${basis.join(", ")}`);
    };
    for (const r of WORLD.records) visit(r, r.payload);
    expect(problems).toEqual([]);
    expect(quoted).toBeGreaterThan(20);
  });

  it("uses every SHARED_VALUES entry, gives each a reason and lists none twice", () => {
    // Hidden somewhere: in the fixture for some context, or in a record that a decision creates.
    const state = createMockState();
    expect(decideProposal(WORLD, state, bind("PER-014"), "PROP-0412-01", "APPROVED")).toMatchObject({ ok: true });
    expect(decideProposal(WORLD, state, bind("PER-009"), "PROP-0412-02", "APPROVED")).toMatchObject({ ok: true });
    const hiddenSomewhere = new Set<string>();
    for (const c of CONTEXTS) {
      const all = pool(WORLD, state, c.branch);
      const admitted = new Set(oracleIds(WORLD, c, all));
      for (const r of all) if (!admitted.has(r.record_id)) for (const t of [r.record_id, ...tokensOf(leaves(r.payload, false)).map((x) => x.value)]) hiddenSomewhere.add(t);
    }
    expect(SHARED_VALUES.filter((s) => !hiddenSomewhere.has(s.value)).map((s) => s.value)).toEqual([]);
    expect(SHARED_VALUES.filter((s) => s.reason.trim().length < 20).map((s) => s.value)).toEqual([]);
    expect(new Set(SHARED_VALUES.map((s) => s.value)).size).toBe(SHARED_VALUES.length);
  });
});

describe("the oracle stands apart from the server", () => {
  it("imports nothing from the mock server, in the oracle or in the shared values list", () => {
    for (const file of ["oracle.ts", "sharedValues.ts"]) {
      const source = fs.readFileSync(path.resolve(process.cwd(), "src/prototype/__tests__", file), "utf8");
      const imports = [...source.matchAll(/^import[^;]*from "([^"]+)";/gm)].map((m) => m[1]);
      expect(imports.length, file).toBeGreaterThan(0);
      for (const from of imports) expect(from, file).not.toMatch(/mockServer|adapters|appState|views|Shell/);
    }
  });
});

describe("names that never appear", () => {
  it("reads the names from a test resource outside apps/web, and no scanned file under apps/web spells one", () => {
    expect(NAMES_NEVER_ALLOWED.length).toBeGreaterThanOrEqual(8);
    for (const name of NAMES_NEVER_ALLOWED) expect(name.length).toBeGreaterThan(5);
    expect(path.relative(process.cwd(), NAMES_FILE).startsWith("..")).toBe(true);
    // The files the two repository checks read under apps/web, lower-cased: source, configuration
    // and data files, without installed packages, build output or the lock file.
    const files: string[] = [];
    const walk = (dir: string) => {
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) {
          if (!["node_modules", "dist", "dist-prototype", ".vite", "test-results", "playwright-report"].includes(entry.name)) walk(full);
        } else if (/\.(tsx?|jsx?|mjs|ya?ml|json|sql)$/.test(entry.name) && entry.name !== "package-lock.json") files.push(full);
      }
    };
    walk(process.cwd());
    expect(files.length).toBeGreaterThan(40);
    const found = files.flatMap((file) => {
      const text = fs.readFileSync(file, "utf8").toLowerCase();
      return NAMES_NEVER_ALLOWED.filter((name) => text.includes(name.toLowerCase())).map((name) => `${path.relative(process.cwd(), file)}: ${name}`);
    });
    expect(found).toEqual([]);
  });

  it("carries no hidden field name or hidden credential name in the fixture or in any response or screen", () => {
    const fixture = JSON.stringify(WORLD);
    for (const name of NAMES_NEVER_ALLOWED) expect(fixture.includes(name)).toBe(false);
    for (const c of CONTEXTS) {
      const out = received(WORLD, createMockState(), c).text;
      for (const name of NAMES_NEVER_ALLOWED) expect(out.includes(name)).toBe(false);
      expect(out).not.toContain("logical_sequence");
    }
  }, 120_000);

  it("returns no record ingested after the bound cutoff, no r25_holdout record and no split field", () => {
    for (const c of CONTEXTS) {
      const snapshot = snap(c.actor, c.cutoff, c.branch);
      expect(snapshot.context.include_r25_holdout).toBe(false);
      for (const r of snapshot.records) {
        expect(r.clocks.ingested_at_utc <= snapshot.context.cutoff_utc, `${r.record_id} at ${c.cutoff}`).toBe(true);
        expect("split" in r).toBe(false);
      }
    }
  });
});

describe("UNRESOLVED is opaque", () => {
  it("has exactly one key and is frozen", () => {
    expect(Object.keys(UNRESOLVED)).toEqual(["status"]);
    expect(JSON.stringify(UNRESOLVED)).toBe('{"status":"UNRESOLVED"}');
    expect(Object.isFrozen(UNRESOLVED)).toBe(true);
  });

  it("answers a denied id, a post-cutoff id and an id that does not exist with the same bytes", () => {
    const credit = snap("PER-018");
    const denied = JSON.stringify(resolveRecord(credit, "EVT-TAR5A-0001"));
    const later = JSON.stringify(resolveRecord(credit, "SINV-LIVE-0007"));
    const missing = JSON.stringify(resolveRecord(credit, "NO-SUCH-RECORD"));
    expect(denied).toBe('{"status":"UNRESOLVED"}');
    expect(later).toBe(denied);
    expect(missing).toBe(denied);
  });

  it("separates UNKNOWN from UNRESOLVED for the last question", () => {
    const learn = (actor: string) => snap(actor, HEAD).questions.find((q) => q.key === "learn")!.state;
    expect(learn("PER-014")).toBe("UNKNOWN");
    expect(learn("PER-009")).toBe("UNRESOLVED");
  });
});
