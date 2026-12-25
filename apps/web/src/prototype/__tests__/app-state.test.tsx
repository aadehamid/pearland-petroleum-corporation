// The frame's state rules: the address, the load step, the newest-request rule and what the
// reader is told after a decision request.
import { describe, expect, it } from "vitest";
import { createMockAdapters } from "../adapters";
import { assertionDecided, decideAndReload, DEFAULT_REQUEST, latestOnly, loadView, noticeFor, parseHash, proposalDecided, reportText, toHash } from "../appState";
import { ContextUnresolvedError, type BranchComparison, type DecisionOutcome, type Lookup } from "../contracts";
import { createMockState } from "../mockServer";
import { bind, HEAD, LIVE, WHATIF, WORLD } from "./helpers";

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

describe("the address", () => {
  it("carries the view, site, branch and cutoff, and never the actor", () => {
    const hash = toHash({ view: "approvals", focus: "PROP-0412-01", site_id: "REFA", branch_id: WHATIF, requested_cutoff_utc: "2028-04-02T15:00:00.000000Z" });
    expect(hash).toBe("#/approvals?site_id=REFA&branch_id=whatif-draft-01&cutoff_utc=2028-04-02T15%3A00%3A00.000000Z&focus=PROP-0412-01");
    expect(hash).not.toMatch(/actor|PER-|role/i);
    expect(parseHash(hash)).toEqual({ view: "approvals", focus: "PROP-0412-01", site_id: "REFA", branch_id: WHATIF, requested_cutoff_utc: "2028-04-02T15:00:00.000000Z" });
  });

  it("ignores an actor that someone writes into a link", () => {
    const route = parseHash("#/chain?site_id=REFA&branch_id=live-tar5a-early-8h&cutoff_utc=2028-04-02T15%3A30%3A00.000000Z&actor_id=PER-003");
    expect("actor_id" in route).toBe(false);
    expect(JSON.stringify(route)).not.toContain("PER-003");
    expect(toHash(route)).not.toContain("PER-003");
  });

  it("opens the default context for an empty address", () => {
    expect(parseHash("")).toEqual({ view: "chain", focus: null, site_id: "REFA", branch_id: LIVE, requested_cutoff_utc: HEAD });
    expect(DEFAULT_REQUEST).toEqual({ site_id: "REFA", branch_id: "live-tar5a-early-8h", actor_id: "PER-014", requested_cutoff_utc: HEAD });
  });
});

describe("a context the server refuses", () => {
  const adapters = createMockAdapters(WORLD, createMockState());

  it("rejects at the port with ContextUnresolvedError", async () => {
    await expect(adapters.world.bindContext({ ...DEFAULT_REQUEST, actor_id: "PER-999" })).rejects.toBeInstanceOf(ContextUnresolvedError);
    await expect(adapters.world.bindContext({ ...DEFAULT_REQUEST, branch_id: "live-forward-01" })).rejects.toBeInstanceOf(ContextUnresolvedError);
  });

  it("loads as UNRESOLVED with no other key, for an unknown actor, branch or site and a malformed cutoff", async () => {
    for (const change of [{ actor_id: "PER-999" }, { branch_id: "no-such-branch" }, { site_id: "REFB" }, { requested_cutoff_utc: "2028-04-02T15:30:00Z" }]) {
      expect(await loadView(adapters, { ...DEFAULT_REQUEST, ...change }), JSON.stringify(change)).toEqual({ status: "UNRESOLVED" });
    }
    const ready = await loadView(adapters, DEFAULT_REQUEST);
    expect(ready.status).toBe("READY");
    if (ready.status === "READY") expect(ready.snapshot.context.persona.actor_id).toBe("PER-014");
  });
});

describe("only the newest request fills a slot (F09)", () => {
  type Result = Lookup<BranchComparison>;
  const result = (right: string): Result => ({ status: "RESOLVED", value: { left_branch_id: LIVE, right_branch_id: right, left_cutoff_utc: HEAD, right_cutoff_utc: HEAD, rows: [] } });
  const B = result("whatif-draft-01");
  const C = result("wm2-baseline");

  it("clears the old table when a new comparison starts", async () => {
    const seen: Array<Result | null> = [];
    const slot = latestOnly<Result>((value) => seen.push(value));
    const first = deferred<Result>();
    slot.start(() => first.promise);
    first.resolve(B);
    await settle();
    expect(seen).toEqual([null, B]);
    const second = deferred<Result>();
    slot.start(() => second.promise);
    // The old table is gone before the new answer arrives.
    expect(seen[seen.length - 1]).toBeNull();
    second.resolve(C);
    await settle();
    expect(seen[seen.length - 1]).toEqual(C);
  });

  it("select B, then C: C answers first and a late B never replaces it", async () => {
    let shown: Result | null = null;
    const slot = latestOnly<Result>((value) => { shown = value; });
    const b = deferred<Result>();
    const c = deferred<Result>();
    slot.start(() => b.promise);
    slot.start(() => c.promise);
    c.resolve(C);
    await settle();
    expect(shown).toEqual(C);
    b.resolve(B);
    await settle();
    expect(shown).toEqual(C);
  });

  it("select B, then C, then clear: neither late answer fills the cleared panel", async () => {
    let shown: Result | null = B;
    const slot = latestOnly<Result>((value) => { shown = value; });
    const b = deferred<Result>();
    const c = deferred<Result>();
    slot.start(() => b.promise);
    slot.start(() => c.promise);
    slot.start(null);
    expect(shown).toBeNull();
    b.resolve(B);
    c.resolve(C);
    await settle();
    expect(shown).toBeNull();
  });

  it("a request that fails after the clear reports nothing, and a current failure is reported once", async () => {
    let shown: Result | null = null;
    const errors: unknown[] = [];
    const slot = latestOnly<Result>((value) => { shown = value; }, (error) => errors.push(error));
    const late = deferred<Result>();
    slot.start(() => late.promise);
    slot.start(null);
    late.reject(new Error("late"));
    await settle();
    expect(errors).toEqual([]);
    expect(shown).toBeNull();
    const current = deferred<Result>();
    slot.start(() => current.promise);
    current.reject(new Error("now"));
    await settle();
    expect(errors).toHaveLength(1);
  });

  it("gives each slot its own request number", async () => {
    const shown: Record<string, string | null> = { view: null, compare: null };
    const view = latestOnly<string>((value) => { shown.view = value; });
    const compare = latestOnly<string>((value) => { shown.compare = value; });
    const comparison = deferred<string>();
    compare.start(() => comparison.promise);
    // A new view request does not cancel the comparison, and clearing the comparison does not cancel the view.
    const loading = deferred<string>();
    view.start(() => loading.promise);
    comparison.resolve("comparison");
    await settle();
    expect(shown).toEqual({ view: null, compare: "comparison" });
    compare.start(null);
    loading.resolve("view");
    await settle();
    expect(shown).toEqual({ view: "view", compare: null });
  });

  it("reloads after a decision without clearing the slot, under the same newest-request rule", async () => {
    const seen: Array<string | null> = [];
    const slot = latestOnly<string>((value) => seen.push(value));
    slot.start(async () => "before");
    await settle();
    const reload = deferred<string>();
    slot.refresh(() => reload.promise);
    expect(seen).toEqual([null, "before"]);
    // The reader changes context while the reload is in flight: the reload's answer is dropped.
    slot.start(async () => "other context");
    reload.resolve("after the decision");
    await settle();
    expect(seen).toEqual([null, "before", null, "other context"]);
  });
});

describe("a decision request (F09)", () => {
  const setup = () => {
    const state = createMockState();
    const adapters = createMockAdapters(WORLD, state);
    return { state, adapters, ctx: bind("PER-014") };
  };
  const lost = (): never => { throw new Error("connection lost"); };
  const statusOf = (view: Awaited<ReturnType<typeof loadView>>, id: string) => (view.status === "READY" ? view.snapshot.records.find((r) => r.record_id === id)!.computed.status : null);

  it("reports a recorded decision and a refusal as the server answered", async () => {
    const { adapters, ctx } = setup();
    const refused = await decideAndReload(adapters, DEFAULT_REQUEST, "PROP-0412-04", () => adapters.live.decideProposal(ctx, "PROP-0412-04", "APPROVED"), (s) => proposalDecided(s, "PROP-0412-04"));
    expect(refused.report).toEqual({ kind: "REFUSED", record_id: "PROP-0412-04", message: "The proposer cannot approve the same proposal." });
    const recorded = await decideAndReload(adapters, DEFAULT_REQUEST, "PROP-0412-01", () => adapters.live.decideProposal(ctx, "PROP-0412-01", "APPROVED"), (s) => proposalDecided(s, "PROP-0412-01"));
    expect(recorded.report).toEqual({ kind: "RECORDED", record_id: "PROP-0412-01" });
    expect(statusOf(recorded.view, "PROP-0412-01")).toBe("APPROVED");
  });

  it("a request that fails after the server recorded the decision: reads the record and offers no retry", async () => {
    const { state, adapters, ctx } = setup();
    const send = async (): Promise<DecisionOutcome> => { await adapters.live.decideProposal(ctx, "PROP-0412-01", "APPROVED"); return lost(); };
    const { view, report } = await decideAndReload(adapters, DEFAULT_REQUEST, "PROP-0412-01", send, (s) => proposalDecided(s, "PROP-0412-01"));
    expect(report).toEqual({ kind: "FAILED_RECORDED", record_id: "PROP-0412-01" });
    expect(statusOf(view, "PROP-0412-01")).toBe("APPROVED");
    expect(state.overlay.filter((r) => r.record_type === "action_authorization")).toHaveLength(1);
    expect(reportText(report)).toBe("The request failed after the server recorded the decision for PROP-0412-01. The record below shows it. Do not decide again.");
    // The row stays open and states the outcome. The failure is reported beside it.
    expect(noticeFor("proposal", report)).toEqual({ decided: "PROP-0412-01", notice: reportText(report), ok: false });
  });

  it("a request that fails before the server recorded anything: says so and leaves the decision open", async () => {
    const { state, adapters } = setup();
    const { view, report } = await decideAndReload(adapters, DEFAULT_REQUEST, "PROP-0412-01", async () => lost(), (s) => proposalDecided(s, "PROP-0412-01"));
    expect(report).toEqual({ kind: "FAILED_NOT_RECORDED", record_id: "PROP-0412-01" });
    expect(statusOf(view, "PROP-0412-01")).toBe("RECOMMENDED");
    expect(state.overlay).toEqual([]);
    expect(reportText(report)).toBe("The request failed and the server holds no decision for PROP-0412-01. Nothing changed. You can decide again.");
  });

  it("does the same for a steward decision", async () => {
    const state = createMockState();
    const adapters = createMockAdapters(WORLD, state);
    const steward = { ...DEFAULT_REQUEST, actor_id: "PER-001" };
    const ctx = bind("PER-001");
    const recorded = async (): Promise<DecisionOutcome> => { await adapters.live.decideCrosswalk(ctx, "CWA-0003", "ACCEPTED"); return lost(); };
    expect((await decideAndReload(adapters, steward, "CWA-0003", recorded, (s) => assertionDecided(s, "CWA-0003"))).report.kind).toBe("FAILED_RECORDED");
    expect((await decideAndReload(adapters, steward, "CWA-0004", async () => lost(), (s) => assertionDecided(s, "CWA-0004"))).report.kind).toBe("FAILED_NOT_RECORDED");
    const ok = await decideAndReload(adapters, steward, "CWA-0004", () => adapters.live.decideCrosswalk(ctx, "CWA-0004", "ACCEPTED"), (s) => assertionDecided(s, "CWA-0004"));
    expect(noticeFor("assertion", ok.report)).toEqual({ decided: null, notice: "Recorded the decision for CWA-0004.", ok: true });
  });

  it("keeps the decided proposal's row open and leaves the outcome to the row itself", () => {
    expect(noticeFor("proposal", { kind: "RECORDED", record_id: "PROP-0412-01" })).toEqual({ decided: "PROP-0412-01", notice: null, ok: true });
    expect(noticeFor("proposal", { kind: "REFUSED", record_id: "PROP-0412-04", message: "The proposer cannot approve the same proposal." })).toEqual({ decided: "PROP-0412-04", notice: "The proposer cannot approve the same proposal.", ok: false });
  });
});
