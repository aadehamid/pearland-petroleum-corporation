// What each screen shows, read from the rendered page and from the element tree.
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { UNRESOLVED, type DeepLink, type Envelope } from "../contracts";
import { buildDeepLink, linksForRecord } from "../deepLinks";
import type { WorldFixture } from "../fixtures/buildWorldFixture";
import { buildGraphProjection } from "../graph";
import { buildSnapshot, createMockState, decideCrosswalk, decideProposal, type MockState } from "../mockServer";
import { BindingShell } from "../Shell";
import { HandOffPanel, openAsModal, VIEWS } from "../ui";
import { decisionTrail, outcomeText } from "../views/Approvals";
import { Explorer, relatedRecords } from "../views/Explorer";
import { IceDiagnostics, identityRows } from "../views/IceDiagnostics";
import { MissionCommand } from "../views/MissionCommand";
import { allContexts, between, bind, elementsOf, HEAD, LIVE, renderAllViews, renderView, snap, textOf, variant, WHATIF, WORLD } from "./helpers";

const T = (hms: string) => `2028-04-02T${hms}.000000Z`;
const main = (html: string, view: string) => between(html, `data-view="${view}"`, "</main>");
const stage = (html: string, n: number) => between(html, `data-stage="${n}"`, n < 5 ? `data-stage="${n + 1}"` : "</section>");
const pills = (html: string) => [...html.matchAll(/class="pill pill-\w+">([A-Z_]+)</g)].map((m) => m[1]);
const after = (world: WorldFixture, state: MockState, actor: string) => buildSnapshot(world, state, bind(actor, HEAD, LIVE, world));
/** One proposal row: from its marker to the next row or the end of the queue. */
function row(html: string, id: string): string {
  const from = html.indexOf(`data-proposal="${id}"`);
  if (from < 0) throw new Error(`no row for ${id}`);
  const start = html.lastIndexOf("<details", from);
  const next = html.indexOf('<details class="proposal"', from);
  return html.slice(start, next < 0 ? html.indexOf("The queue lists only", from) : next);
}
const button = (html: string, label: string) => /<button[^>]*>/.exec(html.slice(html.lastIndexOf("<button", html.indexOf(`>${label}</button>`))))?.[0] ?? null;
const question = (snapshot: ReturnType<typeof snap>, key: string) => snapshot.questions.find((q) => q.key === key)!;

/** A world where the lot is released before the head and no recovery gap is open, so a Tier 2 approval executes. */
const unblocked = () => variant((w) => {
  const ra = w.records.find((r) => r.record_id === "RA-5A-0412")!;
  ra.clocks = { ...ra.clocks, effective_at_utc: T("15:00:00"), recorded_at_utc: T("15:00:00"), ingested_at_utc: T("15:00:00") };
  w.records.find((r) => r.record_id === "BKP-mariadb")!.payload.state = "CURRENT";
});

describe("Mission Command", () => {
  it("renders stages 2 and 3 from the admitted records, each with its values and provenance", () => {
    const html = renderView(snap("PER-003"), "chain");
    const two = stage(html, 2);
    expect(two).toContain("<code>AA-5A-0001</code>");
    expect(two).toContain("Unit 5A available 8 hours earlier than planned");
    expect(two).toContain('<time dateTime="2028-04-02T13:00:00.000000Z">2028-04-02 13:00:00Z</time>');
    expect(two).toContain('<time dateTime="2028-04-02T21:00:00.000000Z">2028-04-02 21:00:00Z</time>');
    expect(two).toContain("POTENTIAL_EXPOSURE");
    expect(two).not.toMatch(/<code>LPRUN-0412-R2<\/code> ·|<code>SCHED-REV-0007<\/code> ·/);
    const three = stage(html, 3);
    for (const id of ["LPRUN-0412-R2", "SCHED-REV-0007", "MOV-0412-01", "LOT-5A-0412", "ASSAY-5A-0412-A"]) expect(three, id).toContain(`<code>${id}</code> ·`);
    expect(three).toContain("$1,979,059.40");
    expect(three).toContain("QUALITY_HOLD");
    expect(three).toContain("NOT_ESTABLISHED");
    expect(between(three, "<code>LPRUN-0412-R2</code> ·", "</article>")).toContain("prov prov-DERIVED");
    expect(between(three, "<code>LOT-5A-0412</code> ·", "</article>")).toContain("prov prov-SYNTHETIC");
  });

  it("follows the records: a past cutoff, a narrower role and an added record each change the stage", () => {
    // 13:30: the asset availability record is in. The LP run (13:39) and later records are not.
    const early = renderView(snap("PER-003", T("13:30:00")), "chain");
    expect(stage(early, 2)).toContain("<code>AA-5A-0001</code>");
    expect(stage(early, 3)).toContain('data-state="UNRESOLVED"');
    expect(stage(early, 3)).not.toMatch(/LPRUN|SCHED-REV|MOV-0412|LOT-5A/);
    // The Laboratory Supervisor reads lab and supply chain records and no plant physics at the head.
    const lab = renderView(snap("PER-027"), "chain");
    expect(stage(lab, 2)).toContain('data-state="UNRESOLVED"');
    expect(stage(lab, 2)).not.toMatch(/AA-5A-0001|earlier than planned/);
    expect(stage(lab, 3)).toContain("<code>LOT-5A-0412</code>");
    // A record added to the world appears in its stage.
    const world = variant((w) => {
      const aa = w.records.find((r) => r.record_id === "AA-5A-0001")!;
      w.records.push({ ...aa, record_id: "AA-VARIANT-0002", payload: { ...aa.payload, title: "VARIANT second availability record" }, links: [] });
    });
    expect(stage(renderView(snap("PER-003", HEAD, LIVE, createMockState(), world), "chain"), 2)).toContain("VARIANT second availability record");
  });

  it("gives an UNRESOLVED stage no count, no name and no record id", () => {
    const html = renderView(snap("PER-018"), "chain");
    for (const n of [1, 2, 3]) {
      const body = stage(html, n);
      expect(body, `stage ${n}`).toContain('data-state="UNRESOLVED"');
      expect(body, `stage ${n}`).toContain("Nothing is visible to this role on this branch at this cutoff.");
      expect(body.match(/<article/g), `stage ${n}`).toBeNull();
      expect(body, `stage ${n}`).not.toMatch(/\d+ (record|hidden|more|ranked)|<code>/);
    }
  });

  it("prints the exposure figure with its provenance and the formula the fixture test checks", () => {
    const card = between(renderView(snap("PER-014"), "chain"), 'data-record-type="margin_at_risk"', "</article>");
    expect(card).toContain("<dt>prorated planning exposure usd</dt><dd>$659,686.47</dd>");
    expect(card).toContain("prov prov-DERIVED");
    expect(card).toContain("1,979,059.40 USD/day * 8 h / 24 h = 659,686.47 USD");
    expect(card).toContain("It is not a realized or booked result.");
    expect(1979059.4 * 8 / 24).toBeCloseTo(659686.47, 2);
  });

  it("shows each Option's evidence as the server returned it, and UNRESOLVED where the server returned none", () => {
    const option = (actor: string, id: string) => between(renderView(snap(actor), "chain"), `<code>${id}</code> · advisory only`, "</tr>");
    const manager = option("PER-014", "OPT-0412-1");
    expect(manager).toContain("Schedule revision 7 has solver status FEASIBLE.");
    expect(manager).toContain("The lot behind this delivery has disposition QUALITY_HOLD.");
    expect(manager).toContain("12,000 bbl * 6.50 USD/bbl penalty avoided = 78,000 USD");
    expect(pills(manager)).toEqual([]);
    const credit = option("PER-018", "OPT-0412-1");
    expect(credit).toContain("12,000 bbl * 6.50 USD/bbl penalty avoided = 78,000 USD");
    expect(credit).not.toMatch(/Schedule revision|QUALITY_HOLD|Terminal 3|LOT-5A|TERM-03|ATP-TERM03/);
    // Three terms and both evidence lists rest on records this reader may not see.
    expect(pills(credit)).toEqual(["UNRESOLVED", "UNRESOLVED", "UNRESOLVED", "UNRESOLVED", "UNRESOLVED"]);
  });

  it("words absence as not visible to this role at this cutoff, never as non-existence", () => {
    const html = WORLD.personas.map((p) => renderAllViews(snap(p.actor_id)) + renderAllViews(snap(p.actor_id, T("13:04:00")))).join("");
    expect(html).not.toMatch(/No Instruction exists|does not exist|>No proposal<|No approval path exists\./);
    const credit = renderView(snap("PER-018"), "chain");
    expect(credit).toContain("No Instruction is visible to this role at this cutoff.");
    expect(credit).toContain("No event is visible to this role at this cutoff");
    expect(credit).not.toContain("An event occurred");
    expect(renderView(snap("PER-003"), "chain")).toContain("An event occurred");
    // Option 3 has no proposal the reader may see.
    expect(between(renderView(snap("PER-014"), "chain"), "<code>OPT-0412-3</code> · advisory only", "</tr>")).toContain("No proposal is visible to this role at this cutoff.");
  });
});

describe("three figures that answer different questions (F05)", () => {
  const figure = (html: string, name: string) => between(between(html, "data-figures", "</section>"), `data-figure="${name}"`, name === "booked_outcome" ? "</div></div>" : "data-figure=");

  it("names the margin figure for what it is and holds no field or label that calls it recovered", () => {
    const mar = WORLD.records.find((r) => r.record_id === "MAR-5A-0412")!;
    expect(Object.keys(mar.payload).sort()).toEqual(["data_product", "derivation", "note", "prorated_planning_exposure_usd", "title"]);
    expect(mar.payload.prorated_planning_exposure_usd).toBe(659686.47);
    expect(JSON.stringify(WORLD)).not.toMatch(/recovered|Recovered/);
    const pages = WORLD.personas.map((p) => renderAllViews(snap(p.actor_id))).join("");
    expect(pages).not.toMatch(/recovered|Recovered margin/);
    expect(WORLD.records.some((r) => r.record_type === "outcome_review")).toBe(false);
  });

  it("keeps the gross exposure, each Option's estimate and the booked outcome in three places", () => {
    const html = renderView(snap("PER-014"), "chain");
    const gross = figure(html, "gross_exposure");
    expect(gross).toContain("Gross planning exposure");
    expect(gross).toContain("$659,686.47");
    expect(gross).toContain("prov prov-DERIVED");
    expect(gross).toContain("<code>MAR-5A-0412</code>");
    expect(gross).not.toMatch(/78,000|80,000/);
    const estimates = figure(html, "option_estimates");
    expect([...estimates.matchAll(/<code>(OPT-[^<]+)<\/code> (\$[\d,]+) <span class="prov prov-(\w+)"/g)].map((m) => m.slice(1))).toEqual([
      ["OPT-0412-1", "$78,000", "DERIVED"], ["OPT-0412-2", "$80,000", "SCENARIO_ASSUMPTION"], ["OPT-0412-3", "$0", "DERIVED"],
    ]);
    expect(estimates).not.toContain("659,686");
    const booked = figure(html, "booked_outcome");
    expect(booked).toContain('data-state="UNKNOWN"');
    expect(booked).not.toMatch(/\$|USD/);
  });

  it("never prints a sum of the three figures on any screen for any role", () => {
    const sums = ["737,686.47", "739,686.47", "817,686.47", "158,000", "737686", "739686", "817686"];
    for (const persona of WORLD.personas) {
      const pages = renderAllViews(snap(persona.actor_id));
      for (const sum of sums) expect(pages.includes(sum), `${persona.actor_id} ${sum}`).toBe(false);
    }
    expect(renderView(snap("PER-014"), "chain")).toContain("This screen never adds them together.");
  });

  it("gives each figure its own UNRESOLVED or UNKNOWN state, per reader", () => {
    // Product Scheduler: finance is denied. Options are visible.
    const scheduler = renderView(snap("PER-021"), "chain");
    expect(figure(scheduler, "gross_exposure")).toContain('data-state="UNRESOLVED"');
    expect(figure(scheduler, "gross_exposure")).not.toMatch(/659|MAR-5A/);
    expect(figure(scheduler, "option_estimates")).toContain("$78,000");
    expect(figure(scheduler, "booked_outcome")).toContain('data-state="UNRESOLVED"');
    // Shift Supervisor: no commercial and no finance records.
    const supervisor = renderView(snap("PER-009"), "chain");
    for (const name of ["gross_exposure", "option_estimates", "booked_outcome"]) expect(figure(supervisor, name), name).toContain('data-state="UNRESOLVED"');
    expect(figure(supervisor, "option_estimates")).not.toMatch(/OPT-|\$/);
  });

  it("states each Option's quantity, location, time window, release basis and supply basis", () => {
    const terms = (actor: string, id: string) => {
      const block = between(between(renderView(snap(actor), "chain"), `<code>${id}</code> · advisory only`, "</tr>"), "data-terms", "</dl>");
      return Object.fromEntries([...block.matchAll(/data-term="(\w+)"><dt>[^<]+<\/dt><dd>(.*?)<\/dd>/g)].map((m) => [m[1], m[2].replace(/<[^>]+>/g, "")]));
    };
    expect(terms("PER-014", "OPT-0412-1")).toEqual({
      quantity_bbl: "12,000 bbl",
      location: "Terminal 3 TERM-03",
      time_window: "Deliver 8 hours before the due time of sales order SO-LIVE-0007. SO-LIVE-0007",
      release_basis: "Lot LOT-5A-0412 has disposition QUALITY_HOLD. Dispatch needs a Release Authorization for it. LOT-5A-0412",
      supply_basis: "Available-to-Promise at Terminal 3 is 12,000 bbl of ULSD, the quantity of this Option. ATP-TERM03-0412",
    });
    // The spot sale: the fixture cannot support the supply past Available-to-Promise, and the Option says so.
    expect(terms("PER-014", "OPT-0412-2")).toEqual({
      quantity_bbl: "20,000 bbl",
      location: "NOT_ESTABLISHED",
      time_window: "NOT_ESTABLISHED",
      release_basis: "NOT_ESTABLISHED",
      supply_basis: "Available-to-Promise at Terminal 3 is 12,000 bbl of ULSD. This Option needs 20,000 bbl. ATP-TERM03-0412",
      supply_beyond_atp: "NOT_ESTABLISHED",
    });
    expect(Object.keys(terms("PER-014", "OPT-0412-3"))).toEqual(["quantity_bbl", "location", "time_window", "release_basis", "supply_basis"]);
    // The Credit Manager reads the order and not the terminal, the lot or the supply figure.
    expect(terms("PER-018", "OPT-0412-1")).toEqual({
      quantity_bbl: "12,000 bbl", location: "UNRESOLVED",
      time_window: "Deliver 8 hours before the due time of sales order SO-LIVE-0007. SO-LIVE-0007",
      release_basis: "UNRESOLVED", supply_basis: "UNRESOLVED",
    });
    expect(terms("PER-018", "OPT-0412-2")).toMatchObject({ supply_basis: "UNRESOLVED", supply_beyond_atp: "NOT_ESTABLISHED" });
    const served = snap("PER-018").records.find((r) => r.record_id === "OPT-0412-1")!.payload.terms as Record<string, unknown>;
    expect(served.location).toBe(UNRESOLVED);
    expect(served.supply_basis).toBe(UNRESOLVED);
  });

  it("says the ranking basis is a SCENARIO_ASSUMPTION and gives no reason of its own for rank 1 over rank 2", () => {
    const table = between(renderView(snap("PER-014"), "chain"), 'data-ranking-basis="SCENARIO_ASSUMPTION"', "</p>");
    expect(table).toContain('<span class="prov prov-SCENARIO_ASSUMPTION"');
    expect(table).toContain("The order of these Options is a prototype assumption.");
    expect(table).toContain("the order does not follow from the estimates");
    // Rank 1 carries the lower estimate, so the estimates cannot be the reason.
    const option = (id: string) => WORLD.records.find((r) => r.record_id === id)!.payload;
    expect(Number(option("OPT-0412-1").estimated_margin_effect_usd)).toBeLessThan(Number(option("OPT-0412-2").estimated_margin_effect_usd));
    for (const id of ["OPT-0412-1", "OPT-0412-2", "OPT-0412-3"]) expect(option(id).ranking_basis, id).toBe("SCENARIO_ASSUMPTION");
    // The note is the Options' own text: a reader without the Options does not get it.
    expect(renderView(snap("PER-009"), "chain")).not.toMatch(/data-ranking-basis|prototype assumption/);
  });
});

describe("Approvals", () => {
  const queue = (actor: string, focus: string | null = null, cutoff = HEAD, state = createMockState(), world = WORLD) =>
    renderView(buildSnapshot(world, state, bind(actor, cutoff, LIVE, world)), "approvals", focus);

  it("offers no decision control on the expired proposal and says why (F10)", () => {
    const expired = row(queue("PER-009", "PROP-0412-05"), "PROP-0412-05");
    expect(expired).toContain('data-status="EXPIRED"');
    expect(pills(expired)[0]).toBe("EXPIRED");
    expect(expired).toContain("EXPIRED is final. A new proposal is needed.");
    expect(expired).not.toMatch(/>Approve<|>Deny</);
    expect(expired).toContain("not pending");
    // Before its expiry the same proposal is pending, and a past view offers no decision either.
    const pending = row(queue("PER-009", "PROP-0412-05", T("14:30:00")), "PROP-0412-05");
    expect(pending).toContain('data-status="RECOMMENDED"');
    expect(pending).toContain("You are viewing a past cutoff.");
    expect(pending).not.toMatch(/>Approve</);
    // The positive control: an eligible row for the same reader has both buttons, enabled.
    const eligible = row(queue("PER-009", "PROP-0412-02"), "PROP-0412-02");
    expect(button(eligible, "Approve")).toBe('<button type="button" class="btn-primary">');
    expect(button(eligible, "Deny")).toBe('<button type="button" class="btn-secondary">');
  });

  it("tells an enabled Approve button from a disabled one", () => {
    // Tier 2 needs the reader's own check first: the button is there and disabled.
    const tier2 = row(queue("PER-014", "PROP-0412-01"), "PROP-0412-01");
    expect(button(tier2, "Approve")).toBe('<button type="button" class="btn-primary" disabled="">');
    expect(button(tier2, "Deny")).toBe('<button type="button" class="btn-secondary">');
    // The transfer with no estimate escalates: Approve is disabled, Deny is not, and the reason is shown.
    const escalates = row(queue("PER-009", "PROP-0412-06"), "PROP-0412-06");
    expect(button(escalates, "Approve")).toBe('<button type="button" class="btn-primary" disabled="">');
    expect(button(escalates, "Deny")).toBe('<button type="button" class="btn-secondary">');
    expect(escalates).toContain("data-escalation");
    expect(escalates).toContain("no estimate in this proposal");
    expect(escalates).toContain("No estimate. No released model run gives a margin effect for this transfer.");
    expect(pills(escalates)).toContain("ESCALATION_REQUIRED");
    // While a decision request is in flight every decision control is disabled.
    const busy = row(renderView(snap("PER-009"), "approvals", "PROP-0412-02", { busy: true }), "PROP-0412-02");
    expect(button(busy, "Approve")).toBe('<button type="button" class="btn-primary" disabled="">');
    expect(button(busy, "Deny")).toBe('<button type="button" class="btn-secondary" disabled="">');
  });

  it("marks an assumed estimate as an assumption beside the figure (F02)", () => {
    const estimate = between(row(queue("PER-009", "PROP-0412-02"), "PROP-0412-02"), "data-estimate", "</div></dd>");
    expect(estimate).toContain("$42,000");
    expect(estimate).toContain('<span class="prov prov-SCENARIO_ASSUMPTION"');
    expect(estimate).toContain("Prototype assumption for this mock. Not from #257 and not from a model run.");
    const none = between(row(queue("PER-009", "PROP-0412-06"), "PROP-0412-06"), "data-estimate", "</div></dd>");
    expect(none).not.toMatch(/\$|prov-/);
  });

  it("offers no approve control for a PROHIBITED, self-proposed or case-variant self-proposed proposal", () => {
    const prohibited = row(queue("PER-003", "PROP-0412-03"), "PROP-0412-03");
    expect(prohibited).toContain("PROHIBITED. This action has no approval path.");
    expect(prohibited).not.toMatch(/>Approve<|>Deny<|data-outcome|data-summary-states/);
    expect(row(queue("PER-014", "PROP-0412-04"), "PROP-0412-04")).toContain("The proposer cannot approve");
    const world = variant((w) => { w.records.find((r) => r.record_id === "PROP-0412-04")!.payload.proposer_actor_id = "per-014"; });
    const lower = row(queue("PER-014", "PROP-0412-04", HEAD, createMockState(), world), "PROP-0412-04");
    expect(lower).toContain("The proposer cannot approve");
    expect(lower).not.toMatch(/>Approve</);
  });

  it("offers no decision control when no action grant is in force", () => {
    const world = variant((w) => { w.grants = w.grants.filter((g) => g.grant_id !== "AG-0032"); });
    const html = row(queue("PER-009", "PROP-0412-02", HEAD, createMockState(), world), "PROP-0412-02");
    expect(html).toContain("No Access Grant in force lets this role decide this action.");
    expect(html).not.toMatch(/>Approve<|>Deny</);
    expect(between(html, 'data-authority="Access Grant"', "</div></div>")).toContain("NOT_ISSUED");
  });

  it("shows all five provenance classes in the legend and the three authorization kinds apart", () => {
    const html = queue("PER-014", "PROP-0412-01");
    for (const cls of ["OBSERVED", "DERIVED", "ESTIMATED", "SYNTHETIC", "SCENARIO_ASSUMPTION"]) expect(html).toContain(`prov prov-${cls}`);
    for (const kind of ["Access Grant", "Release Authorization", "Operational Permit"]) expect(html).toContain(`data-authority="${kind}"`);
    expect(between(html, 'data-authority="Release Authorization"', "</div></div>")).toContain("None is visible to this role at this cutoff.");
  });
});

describe("after a decision (F03)", () => {
  const BLOCKED = "Approved. Execution blocked. No Instruction issued.";
  const opened = (html: string, id: string) => new RegExp(`<details class="proposal" open="" data-proposal="${id}"`).test(html);

  function approveBlocked() {
    const state = createMockState();
    expect(decideProposal(WORLD, state, bind("PER-014"), "PROP-0412-01", "APPROVED")).toMatchObject({ ok: true });
    return state;
  }

  it("direct entry to the queue: the decided row stays expanded and states all three results", () => {
    const state = approveBlocked();
    const snapshot = after(WORLD, state, "PER-014");
    // The reader came to the queue with no proposal in the address.
    const html = renderView(snapshot, "approvals", null, { decided: "PROP-0412-01" });
    expect(opened(html, "PROP-0412-01")).toBe(true);
    expect(opened(html, "PROP-0412-04")).toBe(false);
    const card = row(html, "PROP-0412-01");
    const outcome = between(card, 'data-outcome="PROP-0412-01"', "</div>");
    expect(outcome).toContain(`<strong>${BLOCKED}</strong>`);
    expect(outcome).toContain("Nothing was written to any system.");
    expect(outcome).toContain("<code>PRECONDITION_NOT_MET, SAGA_HALTED, WRITEBACK_PAUSED</code>");
    expect(outcome).toContain('<time dateTime="2028-04-02T18:40:00.000000Z">');
    expect(card).toContain('class="alert-error" role="status"');
    expect(card).not.toMatch(/>Approve<|>Deny</);
    // The old success line is gone: nothing says only that the decision was recorded.
    expect(html).not.toMatch(/Recorded APPROVED|data-notice/);
  });

  it("entry from an Option: the Review control opens that proposal, and its row states the same three results", () => {
    const go = vi.fn();
    const before = snap("PER-014");
    const options = elementsOf(MissionCommand({ snapshot: before, go, handOff: () => undefined }));
    const optionRow = options.find((e) => e.type === "tr" && e.key === "OPT-0412-1")!;
    const review = elementsOf(optionRow).find((e) => e.type === "button" && textOf(e).trim() === "Review proposal")!;
    (review.props as { onClick: () => void }).onClick();
    expect(go.mock.calls).toEqual([["approvals", "PROP-0412-01"]]);
    const state = approveBlocked();
    // The address still names the proposal. No "decided" marker is needed for the row to stay open.
    const html = renderView(after(WORLD, state, "PER-014"), "approvals", "PROP-0412-01");
    expect(opened(html, "PROP-0412-01")).toBe(true);
    expect(row(html, "PROP-0412-01")).toContain(`<strong>${BLOCKED}</strong>`);
  });

  it("shows the execution state in the collapsed summary, so APPROVED never stands alone", () => {
    const state = approveBlocked();
    const html = renderView(after(WORLD, state, "PER-014"), "approvals", null);
    expect(opened(html, "PROP-0412-01")).toBe(false);
    const summary = between(row(html, "PROP-0412-01"), "<summary>", "</summary>");
    expect(pills(summary)).toEqual(["APPROVED", "BLOCKED", "NOT_ISSUED"]);
    expect(summary).toMatch(/data-summary-states[^>]*>execution <span class="pill pill-bad">BLOCKED<\/span> Instruction <span class="pill pill-warn">NOT_ISSUED<\/span>/);
    expect(row(html, "PROP-0412-01")).toContain('data-execution="BLOCKED"');
    // An undecided row has the decision state alone.
    expect(pills(between(row(html, "PROP-0412-04"), "<summary>", "</summary>"))).toEqual(["RECOMMENDED"]);
  });

  it("states executed and denied outcomes with the same three parts", () => {
    const executed = createMockState();
    decideProposal(WORLD, executed, bind("PER-009"), "PROP-0412-02", "APPROVED");
    const done = row(renderView(after(WORLD, executed, "PER-009"), "approvals", null, { decided: "PROP-0412-02" }), "PROP-0412-02");
    expect(done).toContain("<strong>Approved. Executed. Instruction issued.</strong>");
    expect(done).toContain('class="alert-ok" role="status"');
    expect(pills(between(done, "<summary>", "</summary>"))).toEqual(["APPROVED", "EXECUTED", "ISSUED"]);
    const denied = createMockState();
    decideProposal(WORLD, denied, bind("PER-014"), "PROP-0412-01", "DENIED");
    const no = row(renderView(after(WORLD, denied, "PER-014"), "approvals", null, { decided: "PROP-0412-01" }), "PROP-0412-01");
    expect(no).toContain("<strong>Denied. Nothing executes. No Instruction issued.</strong>");
    expect(pills(between(no, "<summary>", "</summary>"))).toEqual(["DENIED", "NOT_STARTED", "NOT_ISSUED"]);
    // Every outcome sentence has the three parts.
    for (const snapshot of [after(WORLD, executed, "PER-009"), after(WORLD, denied, "PER-014"), after(WORLD, approveBlocked(), "PER-014")]) {
      for (const text of snapshot.records.filter((r) => r.record_type === "action_proposal").map(outcomeText).filter((t): t is string => t !== null)) {
        expect(text.split(". ").length, text).toBe(3);
        expect(text).toMatch(/Instruction issued\.$/);
      }
    }
    expect(snap("PER-014").records.filter((r) => r.record_type === "action_proposal").map(outcomeText)).toEqual([null, null, null, null, null]);
  });

  it("does not answer what PPC should do with an approval whose execution is blocked", () => {
    expect(question(snap("PER-014"), "what_to_do")).toMatchObject({ state: "OPTIONS_ONLY" });
    const state = approveBlocked();
    const blocked = after(WORLD, state, "PER-014");
    expect(question(blocked, "what_to_do")).toEqual({
      key: "what_to_do", label: "What should PPC do", state: "EXECUTION_BLOCKED",
      answered_in: "A proposal is approved and its execution is blocked. No Instruction is issued. See the Approvals queue.",
    });
    const strip = between(renderView(blocked, "chain"), 'data-question="what_to_do"', "</li>");
    expect(strip).toContain('data-state="EXECUTION_BLOCKED"');
    expect(pills(strip)).toEqual(["EXECUTION_BLOCKED"]);
    expect(strip).not.toContain("ANSWERED");
    expect(renderView(blocked, "chain")).toContain("No Instruction is visible to this role at this cutoff.");
    // An Instruction for an action that answers no Option does not answer the question either.
    const other = createMockState();
    decideProposal(WORLD, other, bind("PER-009"), "PROP-0412-02", "APPROVED");
    expect(after(WORLD, other, "PER-003").records.some((r) => r.record_type === "instruction")).toBe(true);
    expect(question(after(WORLD, other, "PER-003"), "what_to_do").state).toBe("OPTIONS_ONLY");
    // Only an Instruction from an executed receipt answers it.
    const world = unblocked();
    const executed = createMockState();
    expect(decideProposal(world, executed, bind("PER-014", HEAD, LIVE, world), "PROP-0412-01", "APPROVED")).toMatchObject({ ok: true });
    const answered = after(world, executed, "PER-014");
    expect(answered.records.find((r) => r.record_id === "PROP-0412-01")!.computed).toMatchObject({ status: "APPROVED", execution_state: "EXECUTED", instruction_state: "ISSUED" });
    expect(question(answered, "what_to_do").state).toBe("ANSWERED");
    // A reader with no Option in view gets UNRESOLVED whatever happened.
    expect(question(after(WORLD, state, "PER-009"), "what_to_do").state).toBe("UNRESOLVED");
  });

  it("shows a reason code only to a reader who may see the step, and a cause only with its record", () => {
    const state = approveBlocked();
    // Credit Manager reads the commercial steps and neither cause record.
    const credit = row(renderView(after(WORLD, state, "PER-018"), "approvals", "PROP-0412-01"), "PROP-0412-01");
    expect(credit).toContain("<code>PRECONDITION_NOT_MET, SAGA_HALTED, WRITEBACK_PAUSED</code>");
    expect(credit).not.toMatch(/data-blocked-by|LOT-5A-0412|BKP-mariadb|RECOVERY_GAP|QUALITY_HOLD/);
    // The Shift Supervisor reads no commercial record: no row, no code, no outcome.
    const supervisor = renderView(after(WORLD, state, "PER-009"), "approvals", "PROP-0412-01", { decided: "PROP-0412-01" });
    expect(supervisor).not.toMatch(/PROP-0412-01"|WRITEBACK_PAUSED|PRECONDITION_NOT_MET|SAGA_HALTED|data-outcome/);
    // A step the reader may not see gives no code. Here one step sits under platform operations,
    // which the Commercial Manager cannot read and the Refinery Operations Manager can.
    const hiddenStep = createMockState();
    decideProposal(WORLD, hiddenStep, bind("PER-014"), "PROP-0412-01", "APPROVED");
    const step = hiddenStep.overlay.find((r) => r.record_id === "STEP-PROP-0412-01-2")!;
    step.grant_scope = "platform_operations";
    step.payload = { ...step.payload, blocked_reason_code: "VARIANT_HIDDEN_CODE" };
    const codes = (actor: string) => after(WORLD, hiddenStep, actor).records.find((r) => r.record_id === "PROP-0412-01")!.computed.blocked_reason_codes;
    expect(codes("PER-003")).toBe("PRECONDITION_NOT_MET, VARIANT_HIDDEN_CODE, WRITEBACK_PAUSED");
    expect(codes("PER-014")).toBe("PRECONDITION_NOT_MET, WRITEBACK_PAUSED");
    expect(renderAllViews(after(WORLD, hiddenStep, "PER-014"), { decided: "PROP-0412-01" })).not.toContain("VARIANT_HIDDEN_CODE");
    // The codes come from the steps the server returned.
    const steps = after(WORLD, state, "PER-018").records.filter((r) => r.record_type === "writeback_step_receipt").map((r) => r.payload.blocked_reason_code);
    expect([...steps].sort()).toEqual(["PRECONDITION_NOT_MET", "SAGA_HALTED", "WRITEBACK_PAUSED"]);
  });
});

describe("the decision trail joins by reference, never by how an id is spelled (F06)", () => {
  const trailIds = (html: string, id: string) => [...row(html, id).matchAll(/<article class="rcard" data-record-type="(?:action_authorization|action_receipt|writeback_step_receipt|instruction)">.*?<code>([^<]+)<\/code>/g)].map((m) => m[1]);

  it("finds a receipt whose id does not contain the proposal id", () => {
    const real = createMockState();
    decideProposal(WORLD, real, bind("PER-014"), "PROP-0412-01", "APPROVED");
    const names: Record<string, string> = { "AUTH-PROP-0412-01": "AUTH-87", "RCPT-PROP-0412-01": "RCPT-87", "STEP-PROP-0412-01-0": "STEP-5", "STEP-PROP-0412-01-1": "STEP-6", "STEP-PROP-0412-01-2": "STEP-7" };
    const renamed: Envelope[] = real.overlay.map((r) => ({
      ...r, record_id: names[r.record_id],
      payload: { ...r.payload, ...(r.payload.authorization_basis_id ? { authorization_basis_id: "AUTH-87" } : {}) },
      links: r.links.map((l) => ({ ...l, to: names[l.to] ?? l.to })),
    }));
    expect(renamed.map((r) => r.record_id)).toEqual(["AUTH-87", "RCPT-87", "STEP-5", "STEP-6", "STEP-7"]);
    const state: MockState = { overlay: renamed, crosswalkDecisions: {} };
    const snapshot = after(WORLD, state, "PER-014");
    expect(snapshot.records.find((r) => r.record_id === "PROP-0412-01")!.computed).toMatchObject({ status: "APPROVED", execution_state: "BLOCKED", instruction_state: "NOT_ISSUED" });
    expect(decisionTrail(snapshot, "PROP-0412-01").map((r) => r.record_id)).toEqual(["AUTH-87", "RCPT-87", "STEP-5", "STEP-6", "STEP-7"]);
    const html = renderView(snapshot, "approvals", "PROP-0412-01");
    expect(trailIds(html, "PROP-0412-01")).toEqual(["AUTH-87", "RCPT-87", "STEP-5", "STEP-6", "STEP-7"]);
    expect(row(html, "PROP-0412-01")).toContain("Approved. Execution blocked. No Instruction issued.");
  });

  it("keeps apart two proposals where one id is a prefix of the other", () => {
    const world = variant((w) => {
      const first = w.records.find((r) => r.record_id === "PROP-0412-01")!;
      w.records.push({ ...first, record_id: "PROP-0412-010", payload: { ...first.payload, title: "VARIANT second reschedule", decision_id: "DEC-0412-010" } });
    });
    const state = createMockState();
    expect(decideProposal(world, state, bind("PER-014", HEAD, LIVE, world), "PROP-0412-010", "APPROVED")).toMatchObject({ ok: true });
    expect(state.overlay.map((r) => r.record_id)).toEqual(["AUTH-PROP-0412-010", "RCPT-PROP-0412-010", "STEP-PROP-0412-010-0", "STEP-PROP-0412-010-1", "STEP-PROP-0412-010-2"]);
    const snapshot = after(world, state, "PER-014");
    // PROP-0412-01 is undecided. Every created id contains "PROP-0412-01" as text, and none belongs to it.
    expect(decisionTrail(snapshot, "PROP-0412-01")).toEqual([]);
    expect(decisionTrail(snapshot, "PROP-0412-010").map((r) => r.record_id)).toEqual(state.overlay.map((r) => r.record_id));
    const first = snapshot.records.find((r) => r.record_id === "PROP-0412-01")!;
    expect(first.computed).toMatchObject({ status: "RECOMMENDED", execution_state: "NOT_STARTED", instruction_state: "NOT_ISSUED", blocked_reason_codes: "" });
    const html = renderView(snapshot, "approvals", "PROP-0412-01");
    expect(trailIds(html, "PROP-0412-01")).toEqual([]);
    expect(row(html, "PROP-0412-01")).not.toMatch(/Decision trail|data-outcome|data-summary-states|RCPT-/);
    expect(button(row(html, "PROP-0412-01"), "Deny")).toBe('<button type="button" class="btn-secondary">');
    expect(trailIds(html, "PROP-0412-010")).toEqual(state.overlay.map((r) => r.record_id));
  });
});

describe("Crosswalk review", () => {
  it("prints the basis of each unit conversion edge", () => {
    const html = main(renderView(snap("PER-001"), "crosswalk"), "crosswalk");
    expect(html).toContain("P1 is the unit code for percent.");
    expect(html).toContain("Inverse of UCE-0001.");
  });

  it("keeps a conflict on the screen until one member is accepted and the other rejected", () => {
    const state = createMockState();
    const view = (branch = LIVE) => main(renderView(buildSnapshot(WORLD, state, bind("PER-001", HEAD, branch)), "crosswalk"), "crosswalk");
    const conflicts = () => view().match(/data-conflict="[^"]+"/g);
    expect(conflicts()).toEqual(['data-conflict="TI-101"']);
    expect(decideCrosswalk(WORLD, state, bind("PER-001"), "CWA-0004", "ACCEPTED")).toMatchObject({ ok: true });
    expect(conflicts()).toEqual(['data-conflict="TI-101"']);
    expect(decideCrosswalk(WORLD, state, bind("PER-001"), "CWA-0005", "REJECTED")).toMatchObject({ ok: true });
    expect(conflicts()).toBeNull();
    expect(view()).toContain("No open conflict is visible to this role at this cutoff.");
    // The other branch still shows the conflict.
    expect(view(WHATIF)).toContain('data-conflict="TI-101"');
  });

  it("shows the canonical identifier only where the server returned it", () => {
    const assertion = (actor: string, id: string) => between(main(renderView(snap(actor), "crosswalk"), "crosswalk"), `data-assertion="${id}"`, "</tr>");
    expect(assertion("PER-001", "CWA-0002")).toContain("<code>CUST-07</code>");
    expect(assertion("PER-014", "CWA-0002")).toContain("<code>CUST-07</code>");
    expect(assertion("PER-014", "CWA-0001")).not.toContain("REFA.");
    expect(pills(assertion("PER-014", "CWA-0001"))).toContain("UNRESOLVED");
    expect(assertion("PER-003", "CWA-0001")).toContain("<code>REFA.DHT.FI_5101.PV</code>");
  });

  it("tells a recorded decision from a refusal or a failed request", () => {
    const ok = main(renderView(snap("PER-001"), "crosswalk", null, { notice: "Recorded the decision for CWA-0003." }), "crosswalk");
    expect(ok).toContain('<div class="alert-ok" role="status" data-notice="true">Recorded the decision for CWA-0003.</div>');
    const refused = main(renderView(snap("PER-001"), "crosswalk", null, { notice: "Another assertion is ACCEPTED.", noticeOk: false }), "crosswalk");
    expect(refused).toContain('<div class="alert-error" role="alert" data-notice="true">');
  });
});

describe("ICE diagnostics", () => {
  it("has no write control in its body: one button that opens the Crosswalk review, and no field", () => {
    for (const actor of ["PER-009", "PER-003", "PER-001"]) {
      const body = main(renderView(snap(actor), "ice"), "ice");
      expect(body).toContain("data-readonly");
      expect(body.match(/<button[^>]*>[^<]*<\/button>/g), actor).toEqual(['<button type="button" class="btn-secondary" data-open-crosswalk="true">Open Crosswalk review</button>']);
      expect(body, actor).not.toMatch(/<input|<select|<textarea|<form|contenteditable|type="submit"/);
      for (const n of [1, 2, 3, 4, 5, 6]) expect(body).toContain(`data-class="${n}"`);
    }
  });

  it("opens the Crosswalk review from its one button", () => {
    const go = vi.fn();
    const buttons = elementsOf(IceDiagnostics({ snapshot: snap("PER-003"), go, handOff: () => undefined })).filter((e) => e.type === "button");
    expect(buttons).toHaveLength(1);
    (buttons[0].props as { onClick: () => void }).onClick();
    expect(go.mock.calls).toEqual([["crosswalk"]]);
  });

  it("reads identity state from the admitted assertions, so a steward decision changes the counts", () => {
    const state = createMockState();
    const rows = (actor: string, branch = LIVE) => Object.fromEntries(identityRows(buildSnapshot(WORLD, state, bind(actor, HEAD, branch))).map((r) => [r.native_id, r.state]));
    // The Refinery Operations Manager reads identity and OT records.
    expect(rows("PER-003")).toEqual({ "5A_FI5101": "MAPPED", "5A_PI5120_OLD": "UNRESOLVED", "PKG7.TT.004": "UNRESOLVED", "TI-101": "UNRESOLVED" });
    const counts = (actor: string, n: number) => {
      const line = between(main(renderView(buildSnapshot(WORLD, state, bind(actor)), "ice"), "ice"), `data-class="${n}"`, "</tr>");
      return [/data-mapped="true">(\d+)</.exec(line)?.[1], /data-unresolved="true">(\d+)</.exec(line)?.[1]];
    };
    const classOf = Object.fromEntries(identityRows(snap("PER-003")).map((r) => [r.native_id, r.ice_class]));
    const pkg = classOf["PKG7.TT.004"];
    const before = counts("PER-003", pkg);
    expect(decideCrosswalk(WORLD, state, bind("PER-001"), "CWA-0003", "ACCEPTED")).toMatchObject({ ok: true });
    expect(rows("PER-003")["PKG7.TT.004"]).toBe("MAPPED");
    expect(counts("PER-003", pkg)).toEqual([String(Number(before[0]) + 1), String(Number(before[1]) - 1)]);
    expect(between(main(renderView(buildSnapshot(WORLD, state, bind("PER-003")), "ice"), "ice"), 'data-identity="PKG7.TT.004"', "</tr>")).toContain("REFA.DHT.TI_5107.PV");
    // The decision belongs to the live branch. The what-if branch is unchanged.
    expect(rows("PER-003", WHATIF)["PKG7.TT.004"]).toBe("UNRESOLVED");
    // A conflict counts as mapped only when one member is accepted and the other rejected.
    decideCrosswalk(WORLD, state, bind("PER-001"), "CWA-0004", "ACCEPTED");
    expect(rows("PER-003")["TI-101"]).toBe("UNRESOLVED");
    decideCrosswalk(WORLD, state, bind("PER-001"), "CWA-0005", "REJECTED");
    expect(rows("PER-003")["TI-101"]).toBe("MAPPED");
  });

  it("shows a reader without identity access no mapping, no native identifier and no count", () => {
    for (const actor of ["PER-009", "PER-031"]) {
      const snapshot = snap(actor);
      expect(identityRows(snapshot)).toEqual([]);
      const body = main(renderView(snapshot, "ice"), "ice");
      expect(body, actor).not.toMatch(/5A_FI5101|PKG7\.TT\.004|TI-101|5A_PI5120_OLD|data-mapped|data-unresolved|data-identity|agent proposal|Retired tag|harmonizer/i);
      expect(pills(between(body, 'data-class="3"', "</tr>")), actor).toEqual(["UNRESOLVED", "UNRESOLVED"]);
    }
    // An identity reader without OT access sees the native identifiers and no canonical tag.
    const commercial = snap("PER-014");
    expect(identityRows(commercial).map((r) => r.native_id)).toEqual(["5A_FI5101", "5A_PI5120_OLD", "PKG7.TT.004", "TI-101"]);
    expect(JSON.stringify(identityRows(commercial))).not.toContain("REFA.");
    // No ICE record restates a mapping.
    for (const r of WORLD.records.filter((x) => x.record_id.startsWith("ICE-"))) {
      expect(JSON.stringify(r.payload), r.record_id).not.toMatch(/5A_FI5101|PKG7\.TT\.004|TI-101|5A_PI5120_OLD|mapped|candidate|steward/i);
    }
  });
});

describe("Context Explorer: related records, not a causal path (F04)", () => {
  const explorer = (snapshot: ReturnType<typeof snap>, relatedRequested: boolean) =>
    renderToStaticMarkup(<Explorer snapshot={snapshot} projection={buildGraphProjection(snapshot)} focus={null} go={() => undefined} handOff={() => undefined} relatedRequested={relatedRequested} />);
  const nodes = (html: string) => [...html.matchAll(/data-node="([^"]+)"/g)].map((m) => m[1]);

  it("calls the result related records, for a reader who may see all of it", () => {
    const html = explorer(snap("PER-003"), true);
    expect(html).not.toContain("data-related-state");
    expect(nodes(html)).toEqual(expect.arrayContaining(["EVT-TAR5A-0001", "MAR-5A-0412"]));
    expect(between(html, "data-related-note", "</p>")).toContain("Related records.");
    expect(between(html, "data-related-note", "</p>")).toContain("This is not a causal path and it does not explain the margin figure");
    expect(html).toContain("Back to the neighborhood");
    expect(explorer(snap("PER-003"), false)).toContain(">Show records related to an event and the margin</button>");
  });

  it("never offers a path from the event to the margin, and never marks Why as ANSWERED", () => {
    for (const persona of WORLD.personas) {
      const snapshot = snap(persona.actor_id);
      const pages = renderAllViews(snapshot) + explorer(snapshot, true) + explorer(snapshot, false);
      expect(pages, persona.actor_id).not.toMatch(/path from the event|causes? the margin|explains why|Graph neighborhood and paths/i);
      const why = question(snapshot, "why");
      expect(["RELATED_RECORDS", "UNRESOLVED"], persona.actor_id).toContain(why.state);
      expect(why.answered_in).toBe("Context Explorer shows the records related to an event and the margin. A relation is not a cause.");
    }
    expect(question(snap("PER-003"), "why").state).toBe("RELATED_RECORDS");
    expect(pills(between(renderView(snap("PER-003"), "chain"), 'data-question="why"', "</li>"))).toEqual(["RELATED_RECORDS"]);
    expect(VIEWS.find((v) => v.id === "explorer")!.hint).toBe("Graph neighborhood and related records");
  });

  it("shows both of two events that share an asset, though only one changed the schedule", () => {
    const world = variant((w) => {
      const first = w.records.find((r) => r.record_id === "EVT-TAR5A-0001")!;
      // A second event on the same unit. No record is triggered by it or derived from it.
      w.records.push({
        ...first, record_id: "EVT-VARIANT-0002",
        payload: { event_type: "inspection.note.logged", title: "VARIANT inspection note logged for Unit 5A" },
        links: [{ rel: "CONCERNS", to: "EQ-5A-DHT" }],
      });
    });
    const snapshot = snap("PER-003", HEAD, LIVE, createMockState(), world);
    const projection = buildGraphProjection(snapshot);
    expect(snapshot.records.filter((r) => r.links.some((l) => l.to === "EVT-VARIANT-0002"))).toEqual([]);
    expect(snapshot.records.filter((r) => r.links.some((l) => l.rel === "TRIGGERED_BY" && l.to === "EVT-TAR5A-0001")).map((r) => r.record_id)).toEqual(["AA-5A-0001"]);
    // Links through the shared unit connect the second event to the margin all the same.
    const related = relatedRecords(projection)!;
    expect(related.has("EVT-TAR5A-0001")).toBe(true);
    expect(related.has("EVT-VARIANT-0002")).toBe(true);
    expect(related.has("EQ-5A-DHT")).toBe(true);
    const html = explorer(snapshot, true);
    expect(nodes(html)).toEqual(expect.arrayContaining(["EVT-TAR5A-0001", "EVT-VARIANT-0002", "MAR-5A-0412"]));
    expect(html).toContain("every event that shares an asset with these records appears here");
    // So the result is a relation and the question stays unanswered, in this world and the fixture's.
    expect(question(snapshot, "why").state).toBe("RELATED_RECORDS");
    expect(JSON.stringify(snapshot.questions)).not.toMatch(/"key":"why"[^}]*ANSWERED/);
  });

  it("answers UNRESOLVED when both endpoints are visible and no visible record connects them", () => {
    // A role that reads turnaround and finance records, and nothing in between.
    const world = variant((w) => {
      w.personas.push({ actor_id: "PER-902", role: "Auditor", assignment_id: "ASG-902", is_human: true, note: "variant" });
      for (const scope of ["maintenance_tar", "finance_gl"] as const) {
        w.grants.push({ grant_id: `AG-V-${scope}`, role: "Auditor", scope, effect: "ALLOW", valid_from_utc: "2025-07-01T05:00:00.000000Z", valid_until_utc: null, recorded_at_utc: "2025-07-01T05:00:00.000000Z", revoked_at_utc: null });
      }
    });
    const snapshot = snap("PER-902", HEAD, LIVE, createMockState(), world);
    expect(snapshot.records.map((r) => r.record_id)).toEqual(expect.arrayContaining(["EVT-TAR5A-0001", "MAR-5A-0412"]));
    expect(question(snapshot, "why").state).toBe("UNRESOLVED");
    expect(relatedRecords(buildGraphProjection(snapshot))).toBeNull();
    const html = explorer(snapshot, true);
    expect(html).toContain('data-related-state="UNRESOLVED"');
    expect(html).not.toContain("data-related-note");
    expect(explorer(snapshot, false)).not.toContain("data-related-state");
  });

  it("gives the same answer when an endpoint is not admitted, and keeps the control enabled", () => {
    // The Shift Supervisor sees the event and not the margin. The Credit Manager sees the margin and not the event.
    const answers = ["PER-009", "PER-018"].map((actor) => {
      const html = explorer(snap(actor), true);
      expect(html, actor).toContain('data-related-state="UNRESOLVED"><div class="unresolved" role="status" data-state="UNRESOLVED">');
      expect(explorer(snap(actor), false), actor).toContain('<button type="button" class="btn-secondary">Show records related to an event and the margin</button>');
      return between(html, "data-related-state", "</div></div>");
    });
    expect(answers[0]).toBe(answers[1]);
  });
});

describe("hand-offs", () => {
  const panel = (html: string) => between(html, '<dialog class="handoff"', "</dialog>");

  it("shows the target path and the carried context when the address is not established, with no open action", () => {
    const snapshot = snap("PER-014");
    const order = snapshot.records.find((r) => r.record_id === "SO-LIVE-0007")!;
    const erp = linksForRecord(order, snapshot.context).find((l) => l.target.key === "erpnext")!;
    expect(erp.href).toBeNull();
    const erpPanel = panel(renderView(snapshot, "chain", null, { handOffLink: erp }));
    expect(erpPanel).toContain("NOT_ESTABLISHED");
    expect(erpPanel).toContain("<code>/app/sales-order/SAL-ORD-2028-00412</code>");
    expect(erpPanel).not.toMatch(/<a /);
    expect(erpPanel).toContain("Stay here");
    const back = buildDeepLink("backcasting", snapshot.context, "OPT-0412-1");
    const backPanel = panel(renderView(snapshot, "chain", null, { handOffLink: back }));
    expect(backPanel).toContain("NOT_ESTABLISHED");
    expect(backPanel).toContain(`<code>${back.path.replace(/&/g, "&amp;")}</code>`);
    expect(backPanel).toContain("<code>live-tar5a-early-8h</code>");
    expect(backPanel).toContain(`<code>${HEAD}</code>`);
    expect(backPanel).not.toMatch(/<a |PER-014|Commercial Manager/);
  });

  it("offers the open action only for an address a repository records", () => {
    const snapshot = snap("PER-003");
    const twin = buildDeepLink("tar_twin", snapshot.context, "EVT-TAR5A-0001");
    const twinPanel = panel(renderView(snapshot, "chain", null, { handOffLink: twin }));
    expect(twinPanel).toMatch(/<a class="btn-primary" href="https:\/\/tar-frozen-work-list\.exe\.xyz\/twin\/\?site_id=REFA&amp;branch_id=live-tar5a-early-8h&amp;cutoff_utc=[^"]+" target="_blank" rel="noreferrer noopener">/);
    expect(twinPanel).not.toContain("NOT_ESTABLISHED");
  });

  it("is a modal dialog: it opens with showModal, and Escape and Stay here both close it through the dialog (F11)", () => {
    const link: DeepLink = buildDeepLink("openmetadata", snap("PER-003").context, "TAG-REFA.DHT.FI_5101.PV");
    const onClose = vi.fn();
    const tree = elementsOf(HandOffPanel({ link, onClose }));
    const dialog = tree.find((e) => e.type === "dialog")!;
    const props = dialog.props as { ref: (node: unknown) => void; onClose: () => void; role?: string; "aria-labelledby": string };
    // A real dialog element, named by its heading. No div with role="dialog", which moves no focus.
    expect(tree.filter((e) => (e.props as { role?: string }).role === "dialog")).toEqual([]);
    expect(tree.find((e) => e.type === "h2")!.props).toMatchObject({ id: props["aria-labelledby"] });
    // Mounting opens it as a modal dialog. That call is what moves focus inside and returns it on close.
    expect(props.ref).toBe(openAsModal);
    const node = { open: false, showModal: vi.fn(function (this: { open: boolean }) { this.open = true; }), show: vi.fn() };
    props.ref(node);
    props.ref(node);
    expect(node.showModal).toHaveBeenCalledTimes(1);
    expect(node.show).not.toHaveBeenCalled();
    expect(() => openAsModal(null)).not.toThrow();
    // Escape and a dialog form both end in the dialog's close event, and that event is the one way out.
    props.onClose();
    expect(onClose).toHaveBeenCalledTimes(1);
    const form = tree.find((e) => e.type === "form")!;
    expect((form.props as { method: string }).method).toBe("dialog");
    const stay = elementsOf(form).find((e) => e.type === "button")!;
    expect(stay.props).toMatchObject({ type: "submit", autoFocus: true });
    expect((stay.props as { onClick?: unknown }).onClick).toBeUndefined();
    expect(textOf(stay).trim()).toBe("Stay here");
  });
});

describe("the frame while no context is bound (F12)", () => {
  const frame = (state: "BINDING" | "UNRESOLVED") => renderToStaticMarkup(<BindingShell state={state} onRetry={() => undefined} onDefault={() => undefined} />);

  it("keeps the SYNTHETIC ribbon and a neutral context bar while loading, and shows no data", () => {
    const html = frame("BINDING");
    expect(html).toContain('<div class="synthetic-ribbon" data-synthetic="true">SYNTHETIC contract mock. PPC is a fictional company. No value on this page describes a real company.</div>');
    const bar = between(html, '<header class="ctxbar"', "</header>");
    expect(bar).toContain("Binding context");
    expect(bar).toContain("No site, branch, role or cutoff is bound.");
    expect(bar).not.toMatch(/<select|<option|<time/);
    expect(between(html, "<main", "</main>")).toContain('role="status"');
    expect(html).not.toMatch(/<button/);
  });

  it("offers a retry and a way back after a refusal, and names no cause", () => {
    const html = frame("UNRESOLVED");
    expect(html).toContain("data-synthetic");
    expect(html).toContain("Binding context");
    expect(html).toContain('data-context-state="UNRESOLVED"');
    expect(html).toContain("The server did not bind this context. No data is shown.");
    expect([...html.matchAll(/<button[^>]*>([^<]+)<\/button>/g)].map((m) => m[1])).toEqual(["Try again", "Open the default context"]);
    const onRetry = vi.fn();
    const onDefault = vi.fn();
    const buttons = elementsOf(BindingShell({ state: "UNRESOLVED", onRetry, onDefault })).filter((e) => e.type === "button");
    (buttons[0].props as { onClick: () => void }).onClick();
    expect([onRetry.mock.calls.length, onDefault.mock.calls.length]).toEqual([1, 0]);
    (buttons[1].props as { onClick: () => void }).onClick();
    expect([onRetry.mock.calls.length, onDefault.mock.calls.length]).toEqual([1, 1]);
  });

  it("shows nothing of any role, branch or record in either state", () => {
    for (const state of ["BINDING", "UNRESOLVED"] as const) {
      const html = frame(state);
      for (const record of WORLD.records) expect(html.includes(record.record_id), record.record_id).toBe(false);
      for (const persona of WORLD.personas) {
        expect(html.includes(persona.actor_id), persona.actor_id).toBe(false);
        expect(html.includes(persona.role), persona.role).toBe(false);
      }
      for (const branch of WORLD.branches) expect(html.includes(branch.branch_id), branch.branch_id).toBe(false);
      expect(html).not.toMatch(/\$\d|2028-04|actor|unknown|malformed/i);
    }
  });
});

describe("every screen", () => {
  it("labels the page SYNTHETIC and shows the bound branch and role", () => {
    const snapshot = snap("PER-014");
    for (const view of VIEWS) {
      const html = renderView(snapshot, view.id);
      expect(html, view.id).toContain("data-synthetic");
      expect(html, view.id).toContain("SYNTHETIC contract mock");
      expect(html, view.id).toContain('data-branch-kind="LIVE_FORWARD"');
      expect(html, view.id).toContain("r25_holdout excluded");
      expect(html, view.id).toContain('<option value="live-tar5a-early-8h" selected="">live-tar5a-early-8h</option>');
      expect(html, view.id).toContain('<option value="PER-014" selected="">Commercial Manager · PER-014</option>');
    }
  });

  it("records an approval decision in the trail of the proposal it belongs to", () => {
    const state = createMockState();
    expect(decideProposal(WORLD, state, bind("PER-009"), "PROP-0412-02", "APPROVED")).toMatchObject({ ok: true });
    const card = row(renderView(buildSnapshot(WORLD, state, bind("PER-009")), "approvals", "PROP-0412-02"), "PROP-0412-02");
    for (const id of ["AUTH-PROP-0412-02", "RCPT-PROP-0412-02", "STEP-PROP-0412-02-0", "INS-PROP-0412-02"]) expect(card).toContain(`<code>${id}</code>`);
    expect(card).not.toMatch(/>Approve</);
    expect(card).toContain("APPROVED is final.");
  });
});

describe("no screen prints a value the code failed to read", () => {
  it("shows no undefined, NaN or [object Object] as text, for every persona, branch and cutoff choice", () => {
    for (const ctx of allContexts()) {
      const html = renderAllViews(snap(ctx.actor, ctx.cutoff, ctx.branch));
      const text = html.replace(/<[^>]*>/g, " ");
      expect(text, JSON.stringify(ctx)).not.toMatch(/\bundefined\b|\bNaN\b|\[object Object\]/);
    }
  });
});
