// The frame's state rules: the address, the load step, the newest-request rule and what the
// reader is told after a decision request.
import { describe, expect, it } from "vitest";
import { createMockAdapters } from "../adapters";
import { assertionDecided, decideAndReload, DEFAULT_REQUEST, latestOnly, loadView, noticeFor, parseHash, proposalDecided, queryConsole, readView, reportText, settleDecision, toHash, type LoadedView } from "../appState";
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
    const route = parseHash("#/chain?site_id=REFA&branch_id=live-forward-01&cutoff_utc=2028-04-02T15%3A30%3A00.000000Z&actor_id=PER-003");
    expect("actor_id" in route).toBe(false);
    expect(JSON.stringify(route)).not.toContain("PER-003");
    expect(toHash(route)).not.toContain("PER-003");
  });

  it("opens the default context for an empty address", () => {
    expect(parseHash("")).toEqual({ view: "chain", focus: null, site_id: "REFA", branch_id: LIVE, requested_cutoff_utc: HEAD });
    expect(DEFAULT_REQUEST).toEqual({ site_id: "REFA", branch_id: "live-forward-01", actor_id: "PER-014", requested_cutoff_utc: HEAD });
  });
});

describe("a context the server refuses", () => {
  const adapters = createMockAdapters(WORLD, createMockState());

  it("rejects at the port with ContextUnresolvedError", async () => {
    await expect(adapters.world.bindContext({ ...DEFAULT_REQUEST, actor_id: "PER-999" })).rejects.toBeInstanceOf(ContextUnresolvedError);
    await expect(adapters.world.bindContext({ ...DEFAULT_REQUEST, branch_id: "live-forward-99" })).rejects.toBeInstanceOf(ContextUnresolvedError);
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
  const statusOf = (view: LoadedView | null, id: string) => (view?.status === "READY" ? view.snapshot.records.find((r) => r.record_id === id)!.computed.status : null);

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
    expect(noticeFor("proposal", report)).toEqual({ decided: "PROP-0412-01", notice: reportText(report), ok: false, locked: false });
  });

  it("a request that fails before the server recorded anything: says so and leaves the decision open", async () => {
    const { state, adapters } = setup();
    const { view, report } = await decideAndReload(adapters, DEFAULT_REQUEST, "PROP-0412-01", async () => lost(), (s) => proposalDecided(s, "PROP-0412-01"));
    expect(report).toEqual({ kind: "FAILED_NOT_RECORDED", record_id: "PROP-0412-01" });
    expect(statusOf(view, "PROP-0412-01")).toBe("RECOMMENDED");
    expect(state.overlay).toEqual([]);
    expect(reportText(report)).toBe("The request failed. The view read afterwards shows no decision for PROP-0412-01. You can decide again.");
    expect(noticeFor("proposal", report).locked).toBe(false);
  });

  it("a request that fails and a read that fails too: the state is UNKNOWN, nothing is claimed and no decision is offered", async () => {
    // The server recorded the decision, the answer was lost, and the read made afterwards fails.
    for (const failing of ["bind", "snapshot", "graph"] as const) {
      const { state, adapters, ctx } = setup();
      const broken = {
        ...adapters,
        world: { bindContext: failing === "bind" ? async () => lost() : adapters.world.bindContext },
        bundle: { ...adapters.bundle, snapshot: failing === "snapshot" ? async () => lost() : adapters.bundle.snapshot },
        graph: { graphProjection: failing === "graph" ? async () => lost() : adapters.graph.graphProjection },
      };
      const send = async (): Promise<DecisionOutcome> => { await adapters.live.decideProposal(ctx, "PROP-0412-01", "APPROVED"); return lost(); };
      const settled = await settleDecision(broken, DEFAULT_REQUEST, () => DEFAULT_REQUEST, "proposal", "PROP-0412-01", send, (s) => proposalDecided(s, "PROP-0412-01"));
      expect(state.overlay.filter((r) => r.record_type === "action_authorization"), failing).toHaveLength(1);
      // No view comes back, so the frame keeps what it shows. Decisions stay locked until a read succeeds.
      expect(settled.view, failing).toBeNull();
      expect(settled.shown, failing).toEqual({
        decided: "PROP-0412-01", ok: false, locked: true,
        notice: "The request failed, and the read made afterwards failed too. Whether the server recorded a decision for PROP-0412-01 is UNKNOWN. Read the view again before you decide.",
      });
      expect(settled.shown!.notice, failing).not.toMatch(/Nothing changed|holds no decision|decide again/);
      // A read that succeeds settles it.
      const again = await readView(adapters, DEFAULT_REQUEST);
      expect(statusOf(again, "PROP-0412-01"), failing).toBe("APPROVED");
    }
    // A recorded decision whose read fails is reported as recorded, and the screen is still locked.
    const { adapters, ctx } = setup();
    const noRead = { ...adapters, bundle: { ...adapters.bundle, snapshot: async () => lost() } };
    const recorded = await settleDecision(noRead, DEFAULT_REQUEST, () => DEFAULT_REQUEST, "assertion", "PROP-0412-01", () => adapters.live.decideProposal(ctx, "PROP-0412-01", "APPROVED"), () => true);
    expect(recorded.view).toBeNull();
    expect(recorded.shown).toMatchObject({ ok: false, locked: true });
    expect(recorded.shown!.notice).toBe("Recorded the decision for PROP-0412-01. The view could not be read again, so it still shows the state from before this request. Read the view again.");
  });

  it("a request that fails and a read that does not hold the record: the state is UNKNOWN and nothing is claimed", async () => {
    const { adapters } = setup();
    // The read succeeds, and the record is not in it: the reader's grant ended, or the context is refused.
    const credit = { ...DEFAULT_REQUEST, actor_id: "PER-027" };
    for (const request of [credit, { ...DEFAULT_REQUEST, branch_id: "no-such-branch" }]) {
      const { view, report } = await decideAndReload(adapters, request, "PROP-0412-01", async () => lost(), (s) => proposalDecided(s, "PROP-0412-01"));
      expect(view).not.toBeNull();
      expect(report).toEqual({ kind: "FAILED_UNKNOWN", record_id: "PROP-0412-01", why: "RECORD_NOT_IN_VIEW" });
      expect(reportText(report)).toBe("The request failed, and PROP-0412-01 is not in the view read afterwards. Whether the server recorded a decision for it is UNKNOWN.");
      expect(noticeFor("proposal", report)).toMatchObject({ ok: false, locked: false });
    }
  });

  it("a write that completes after the reader changed role: reads the current context again, after the write", async () => {
    const { state, adapters, ctx } = setup();
    const calls: string[] = [];
    const traced = {
      ...adapters,
      bundle: { ...adapters.bundle, snapshot: async (context: Parameters<typeof adapters.bundle.snapshot>[0]) => { calls.push(`read ${context.persona.actor_id}`); return adapters.bundle.snapshot(context); } },
    };
    const write = deferred<void>();
    let current = DEFAULT_REQUEST;
    const send = async (): Promise<DecisionOutcome> => { await write.promise; calls.push("write"); return adapters.live.decideProposal(ctx, "PROP-0412-01", "APPROVED"); };
    const pending = settleDecision(traced, DEFAULT_REQUEST, () => current, "proposal", "PROP-0412-01", send, (s) => proposalDecided(s, "PROP-0412-01"));
    // The reader switches to the Refinery Operations Manager while the write is in flight, and that view loads before the write.
    current = { ...DEFAULT_REQUEST, actor_id: "PER-003" };
    const early = await loadView(traced, current);
    expect(statusOf(early, "PROP-0412-01")).toBe("RECOMMENDED");
    write.resolve();
    const settled = await pending;
    expect(state.overlay.some((r) => r.record_type === "action_authorization")).toBe(true);
    // Nothing about the decision is shown, and the view is the current context read after the write.
    expect(settled.shown).toBeNull();
    expect(settled.request).toBe(current);
    expect(settled.view?.status === "READY" && settled.view.snapshot.context.persona.actor_id).toBe("PER-003");
    expect(statusOf(settled.view, "PROP-0412-01")).toBe("APPROVED");
    expect(calls).toEqual(["read PER-003", "write", "read PER-014", "read PER-003"]);
    // The reader leaves the role and comes back while a second write is in flight. The request is the
    // same again, as a new object, so the view read after the write is used and the outcome is shown.
    const second = deferred<void>();
    const steward = { ...DEFAULT_REQUEST, actor_id: "PER-009" };
    let now = steward;
    const again = settleDecision(adapters, steward, () => now, "proposal", "PROP-0412-02", async () => { await second.promise; return adapters.live.decideProposal(bind("PER-009"), "PROP-0412-02", "APPROVED"); }, (s) => proposalDecided(s, "PROP-0412-02"));
    now = { ...steward, actor_id: "PER-003" };
    expect(statusOf(await loadView(adapters, now), "PROP-0412-02")).toBe("RECOMMENDED");
    now = { ...steward };
    second.resolve();
    const back = await again;
    expect(back.shown).toEqual({ decided: "PROP-0412-02", notice: null, ok: true, locked: false });
    expect(statusOf(back.view, "PROP-0412-02")).toBe("APPROVED");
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
    expect(noticeFor("assertion", ok.report)).toEqual({ decided: null, notice: "Recorded the decision for CWA-0004.", ok: true, locked: false });
  });

  it("keeps the decided proposal's row open and leaves the outcome to the row itself", () => {
    expect(noticeFor("proposal", { kind: "RECORDED", record_id: "PROP-0412-01" })).toEqual({ decided: "PROP-0412-01", notice: null, ok: true, locked: false });
    expect(noticeFor("proposal", { kind: "REFUSED", record_id: "PROP-0412-04", message: "The proposer cannot approve the same proposal." })).toEqual({ decided: "PROP-0412-04", notice: "The proposer cannot approve the same proposal.", ok: false, locked: false });
  });
});

describe("the Explorer's Cypher console", () => {
  it("clears the answer when the query is edited, and drops a reply for a query that is no longer current", async () => {
    const shown: Array<string | null> = [];
    const answers = queryConsole<string>((answer) => shown.push(answer));
    // Run, get the answer, then edit: the answer goes at once.
    answers.run(async () => "rows for query A");
    await settle();
    answers.edit();
    expect(shown).toEqual([null, "rows for query A", null]);
    // Run, edit while the reply is in flight: the late reply does not come back under the edited query.
    const reply = deferred<string>();
    answers.run(() => reply.promise);
    answers.edit();
    reply.resolve("rows for query B");
    await settle();
    expect(shown).toEqual([null, "rows for query A", null, null, null]);
    // Two runs: only the newer reply shows, whatever order they arrive in.
    const first = deferred<string>();
    const second = deferred<string>();
    answers.run(() => first.promise);
    answers.run(() => second.promise);
    second.resolve("rows for query D");
    first.resolve("rows for query C");
    await settle();
    expect(shown.at(-1)).toBe("rows for query D");
    expect(shown).not.toContain("rows for query B");
    expect(shown).not.toContain("rows for query C");
  });
});
