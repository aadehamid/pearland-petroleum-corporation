import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { ContextUnresolvedError, type ContextBinding } from "../contracts";
import type { WorldFixture } from "../fixtures/buildWorldFixture";
import { bindContext, buildSnapshot, compareBranches, createMockState, decideCrosswalk, decideProposal, scopeAllowed } from "../mockServer";
import { BASE, bind, HEAD, LIVE, snap, T0, variant, WHATIF, WORLD } from "./helpers";

const T = (hms: string) => `2028-04-02T${hms}.000000Z`;
const request = (change: Partial<Record<"site_id" | "branch_id" | "actor_id" | "requested_cutoff_utc", string>> = {}) => ({ site_id: "REFA", branch_id: LIVE, actor_id: "PER-014", requested_cutoff_utc: HEAD, ...change });
const proposal = (world: WorldFixture, id: string) => world.records.find((r) => r.record_id === id)!;

describe("context binding", () => {
  it("lowers a requested cutoff to the branch head and never raises it", () => {
    const late = bindContext(WORLD, request({ requested_cutoff_utc: "2028-06-30T00:00:00.000000Z" }));
    expect(late.cutoff_utc).toBe(HEAD);
    expect(late.cutoff_clamped).toBe(true);
    const early = bind("PER-014", T("14:00:00"));
    expect(early.cutoff_utc).toBe(T("14:00:00"));
    expect(early.cutoff_clamped).toBe(false);
    expect(early.at_branch_head).toBe(false);
  });

  it("rejects a cutoff that is not canonical UTC Z", () => {
    expect(() => bindContext(WORLD, request({ requested_cutoff_utc: "2028-04-02T15:30:00Z" }))).toThrow();
    expect(() => bindContext(WORLD, request({ requested_cutoff_utc: "2028-04-02T10:30:00-05:00" }))).toThrow();
  });

  it("refuses an unknown actor, branch or site and binds no fallback persona or branch", () => {
    for (const change of [{ actor_id: "PER-999" }, { actor_id: "" }, { branch_id: "no-such-branch" }, { branch_id: "" }, { site_id: "REFB" }]) {
      expect(() => bindContext(WORLD, request(change)), JSON.stringify(change)).toThrow(ContextUnresolvedError);
    }
    // The three refusals carry the same message and no detail.
    const message = (change: Record<string, string>) => { try { bindContext(WORLD, request(change)); return "bound"; } catch (e) { return (e as Error).message; } };
    expect(message({ actor_id: "PER-999" })).toBe("UNRESOLVED");
    expect(message({ branch_id: "no-such-branch" })).toBe("UNRESOLVED");
  });

  it("returns a frozen binding that holds copies, so a caller cannot change the world through it", () => {
    const ctx = bind("PER-014");
    expect(Object.isFrozen(ctx)).toBe(true);
    for (const part of [ctx.branch, ctx.persona, ctx.personas, ctx.personas[0], ctx.available_branches, ctx.available_branches[0], ctx.cutoff_choices]) expect(Object.isFrozen(part)).toBe(true);
    expect(() => { (ctx as { at_branch_head: boolean }).at_branch_head = false; }).toThrow(TypeError);
    expect(Object.isFrozen(WORLD.personas[0])).toBe(false);
    expect(ctx.persona).not.toBe(WORLD.personas.find((p) => p.actor_id === "PER-014"));
  });

  it("binds again on every call, so a tampered binding gains nothing", () => {
    const past = bind("PER-009", T("15:00:00"));
    // A caller copies the binding and claims the branch head, a later cutoff and another role.
    const claimsHead = { ...past, at_branch_head: true, cutoff_utc: HEAD, logical_now_utc: HEAD } as ContextBinding;
    expect(decideProposal(WORLD, createMockState(), claimsHead, "PROP-0412-02", "APPROVED")).toMatchObject({ ok: false, code: "UNRESOLVED" });
    const honest = bind("PER-014");
    const claimsRole = { ...honest, persona: { ...honest.persona, role: "Shift Supervisor", is_human: true } } as ContextBinding;
    expect(decideProposal(WORLD, createMockState(), claimsRole, "PROP-0412-02", "APPROVED")).toMatchObject({ ok: false, code: "WRONG_ROLE" });
    expect(JSON.stringify(buildSnapshot(WORLD, createMockState(), claimsRole))).toBe(JSON.stringify(buildSnapshot(WORLD, createMockState(), honest)));
    // PROP-0412-01 is visible at 15:00. A forged head flag does not make a past view decidable.
    const pastManager = bind("PER-014", T("15:00:00"));
    const forged = { ...pastManager, at_branch_head: true } as ContextBinding;
    expect(decideProposal(WORLD, createMockState(), forged, "PROP-0412-01", "DENIED")).toMatchObject({ ok: false, code: "NOT_AT_BRANCH_HEAD" });
    expect(decideCrosswalk(WORLD, createMockState(), { ...bind("PER-001", T("15:00:00")), at_branch_head: true } as ContextBinding, "CWA-0003", "ACCEPTED")).toMatchObject({ ok: false, code: "NOT_AT_BRANCH_HEAD" });
    expect(compareBranches(WORLD, createMockState(), { ...bind("PER-018"), persona: bind("PER-014").persona, site_id: "REFA" } as ContextBinding, WHATIF).status).toBe("RESOLVED");
    expect(() => buildSnapshot(WORLD, createMockState(), { ...honest, persona: { ...honest.persona, actor_id: "PER-999" } } as ContextBinding)).toThrow(ContextUnresolvedError);
  });

  it("holds the 60 second boundary: delivered at or before the cutoff, ingested after it, stays invisible", () => {
    const event = WORLD.records.find((r) => r.record_id === "EVT-TAR5A-0001")!;
    expect(event.clocks.delivered_at_utc! <= T("13:04:00")).toBe(true);
    expect(T("13:04:00") < event.clocks.ingested_at_utc).toBe(true);
    expect(snap("PER-031", T("13:04:00")).records.some((r) => r.record_id === "EVT-TAR5A-0001")).toBe(false);
    expect(snap("PER-031", T("13:04:20")).records.some((r) => r.record_id === "EVT-TAR5A-0001")).toBe(true);
  });

  it("names branches and cutoffs without describing any record", () => {
    expect(WORLD.branches.map((b) => [b.branch_id, b.label])).toEqual([
      ["live-tar5a-early-8h", "Live forward 1"],
      ["wm2-baseline", "World Model v2 baseline (placeholder id)"],
      ["whatif-draft-01", "What-if draft 1"],
      ["scn-c-harvey-2017", "Scenario C: Hurricane Harvey 2017"],
    ]);
    for (const branch of WORLD.branches) {
      const choices = WORLD.cutoff_choices[branch.branch_id];
      for (const c of choices) expect([null, "World checkpoint", "Branch head"]).toContain(c.label);
      expect(choices.filter((c) => c.label === "Branch head").map((c) => c.cutoff_utc)).toEqual(branch.kind === "BASELINE" ? [] : [branch.head_utc]);
      expect(choices.filter((c) => c.label === "World checkpoint").map((c) => c.cutoff_utc)).toEqual(branch.kind === "SCENARIO" ? [] : [T0]);
    }
  });

  it("says an event occurred only to a reader who is admitted to an event", () => {
    const first = (actor: string, cutoff: string) => snap(actor, cutoff).questions[0];
    // The TAR Manager reads turnaround records. The event is ingested at 13:04:20.
    expect(first("PER-031", T("13:04:00"))).toMatchObject({ label: "No event is visible to this role at this cutoff", state: "UNRESOLVED" });
    expect(first("PER-031", T("13:04:20"))).toMatchObject({ label: "An event occurred", state: "ANSWERED" });
    // The Credit Manager never reads turnaround records, at any cutoff.
    for (const choice of WORLD.cutoff_choices[LIVE]) expect(first("PER-018", choice.cutoff_utc).label).toBe("No event is visible to this role at this cutoff");
  });
});

describe("Access Grants", () => {
  it("denies by default", () => {
    expect(scopeAllowed(WORLD, "Credit Manager", "ot_telemetry", HEAD)).toBe(false);
    expect(scopeAllowed(WORLD, "No Such Role", "finance_gl", HEAD)).toBe(false);
  });
  it("lets an active DENY beat an active ALLOW", () => {
    expect(WORLD.grants.filter((g) => g.role === "Product Scheduler" && g.scope === "finance_gl").map((g) => g.effect).sort()).toEqual(["ALLOW", "DENY"]);
    expect(scopeAllowed(WORLD, "Product Scheduler", "finance_gl", HEAD)).toBe(false);
  });
  it("treats validity as half-open and starts a grant at valid_from exactly", () => {
    expect(scopeAllowed(WORLD, "Product Scheduler", "commercial_crm", "2028-04-02T13:59:59.999999Z")).toBe(false);
    expect(scopeAllowed(WORLD, "Product Scheduler", "commercial_crm", T("14:00:00"))).toBe(true);
  });
  it("applies a revocation from its own instant and not before", () => {
    expect(scopeAllowed(WORLD, "Laboratory Supervisor", "plant_physics", "2028-04-02T14:59:59.999999Z")).toBe(true);
    expect(scopeAllowed(WORLD, "Laboratory Supervisor", "plant_physics", T("15:00:00"))).toBe(false);
  });
});

describe("approvals", () => {
  const computed = (actor: string, id: string, cutoff = HEAD, state = createMockState(), world = WORLD) =>
    buildSnapshot(world, state, bind(actor, cutoff, LIVE, world)).records.find((r) => r.record_id === id)?.computed;
  const status = (actor: string, id: string, cutoff = HEAD, state = createMockState()) => computed(actor, id, cutoff, state)?.status;
  const decide = (world: WorldFixture, actor: string, id: string, decision: "APPROVED" | "DENIED" = "APPROVED", state = createMockState()) =>
    decideProposal(world, state, bind(actor, HEAD, LIVE, world), id, decision);

  it("computes status at the bound cutoff", () => {
    expect(status("PER-014", "PROP-0412-01")).toBe("RECOMMENDED");
    expect(status("PER-003", "PROP-0412-03")).toBe("DENIED");
    expect(status("PER-003", "PROP-0412-05")).toBe("EXPIRED");
    expect(status("PER-003", "PROP-0412-05", T("14:30:00"))).toBe("RECOMMENDED");
  });

  it("expires a proposal at the instant of its expiry, in the status and in the decision", () => {
    const expiry = String(proposal(WORLD, "PROP-0412-05").payload.expires_at_utc);
    expect(expiry).toBe(T("14:55:00"));
    expect(status("PER-003", "PROP-0412-05", "2028-04-02T14:54:59.999999Z")).toBe("RECOMMENDED");
    expect(status("PER-003", "PROP-0412-05", expiry)).toBe("EXPIRED");
    // A proposal that expires exactly at the branch head cannot be decided at the head.
    const atHead = variant((w) => { proposal(w, "PROP-0412-02").payload.expires_at_utc = HEAD; });
    expect(decide(atHead, "PER-009", "PROP-0412-02")).toMatchObject({ ok: false, code: "EXPIRED" });
    expect(decide(atHead, "PER-009", "PROP-0412-02", "DENIED")).toMatchObject({ ok: false, code: "EXPIRED" });
    const justAfter = variant((w) => { proposal(w, "PROP-0412-02").payload.expires_at_utc = "2028-04-02T15:30:00.000001Z"; });
    expect(decide(justAfter, "PER-009", "PROP-0412-02")).toMatchObject({ ok: true });
  });

  it("keeps a denial final: an approval after it is refused and the status stays DENIED", () => {
    const state = createMockState();
    expect(decide(WORLD, "PER-014", "PROP-0412-01", "DENIED", state)).toMatchObject({ ok: true });
    expect(decide(WORLD, "PER-014", "PROP-0412-01", "APPROVED", state)).toMatchObject({ ok: false, code: "ALREADY_DECIDED" });
    expect(status("PER-014", "PROP-0412-01", HEAD, state)).toBe("DENIED");
    expect(state.overlay.map((r) => r.record_id)).toEqual(["AUTH-PROP-0412-01"]);
    // The same holds in the other order.
    const other = createMockState();
    expect(decide(WORLD, "PER-009", "PROP-0412-02", "APPROVED", other)).toMatchObject({ ok: true });
    expect(decide(WORLD, "PER-009", "PROP-0412-02", "DENIED", other)).toMatchObject({ ok: false, code: "ALREADY_DECIDED" });
    expect(status("PER-009", "PROP-0412-02", HEAD, other)).toBe("APPROVED");
  });

  it("blocks the proposer from approving the same proposal, whatever the letter case of the actor id", () => {
    expect(decide(WORLD, "PER-014", "PROP-0412-04")).toMatchObject({ ok: false, code: "SELF_APPROVAL" });
    for (const spelling of ["per-014", "Per-014", " PER-014 "]) {
      const world = variant((w) => { proposal(w, "PROP-0412-04").payload.proposer_actor_id = spelling; });
      expect(decide(world, "PER-014", "PROP-0412-04"), spelling).toMatchObject({ ok: false, code: "SELF_APPROVAL" });
    }
    // The request may also spell the actor in another case. It binds the same persona.
    const lower = bindContext(WORLD, request({ actor_id: "per-014" }));
    expect(lower.persona.actor_id).toBe("PER-014");
    expect(decideProposal(WORLD, createMockState(), lower, "PROP-0412-04", "APPROVED")).toMatchObject({ ok: false, code: "SELF_APPROVAL" });
  });

  it("refuses an actor that is not a person, even with the right role and a different proposer", () => {
    const world = variant((w) => { w.personas.push({ actor_id: "AGENT-SUP-01", role: "Shift Supervisor", assignment_id: "ASG-AGENT-01", is_human: false, note: "variant: an agent holding the approver role" }); });
    const ctx = bind("AGENT-SUP-01", HEAD, LIVE, world);
    expect(ctx.at_branch_head).toBe(true);
    expect(proposal(world, "PROP-0412-02").payload.proposer_actor_id).toBe("PER-021");
    const state = createMockState();
    expect(buildSnapshot(world, state, ctx).records.find((r) => r.record_id === "PROP-0412-02")!.computed.status).toBe("RECOMMENDED");
    expect(decideProposal(world, state, ctx, "PROP-0412-02", "APPROVED")).toMatchObject({ ok: false, code: "NOT_HUMAN" });
    expect(decideProposal(world, state, ctx, "PROP-0412-02", "DENIED")).toMatchObject({ ok: false, code: "NOT_HUMAN" });
    expect(state.overlay).toEqual([]);
    // The person with the same role decides the same proposal.
    expect(decide(world, "PER-009", "PROP-0412-02")).toMatchObject({ ok: true });
  });

  it("refuses the wrong role, a past cutoff, a PROHIBITED action and an expired proposal", () => {
    const state = createMockState();
    expect(decideProposal(WORLD, state, bind("PER-003"), "PROP-0412-01", "APPROVED")).toMatchObject({ ok: false, code: "WRONG_ROLE" });
    expect(decideProposal(WORLD, state, bind("PER-014", T("15:00:00")), "PROP-0412-01", "APPROVED")).toMatchObject({ ok: false, code: "NOT_AT_BRANCH_HEAD" });
    expect(decideProposal(WORLD, state, bind("PER-003"), "PROP-0412-03", "APPROVED")).toMatchObject({ ok: false, code: "PROHIBITED" });
    expect(decideProposal(WORLD, state, bind("PER-009"), "PROP-0412-05", "APPROVED")).toMatchObject({ ok: false, code: "EXPIRED" });
    expect(state.overlay).toEqual([]);
  });

  it("answers a proposal the reader may not see with UNRESOLVED and nothing else", () => {
    const out = decideProposal(WORLD, createMockState(), bind("PER-027"), "PROP-0412-01", "APPROVED");
    expect(out).toEqual({ ok: false, code: "UNRESOLVED", message: "UNRESOLVED" });
    expect(decideProposal(WORLD, createMockState(), bind("PER-027"), "NO-SUCH", "APPROVED")).toEqual(out);
  });

  it("names its actions and limits as schemas/policy_thresholds.yaml does", () => {
    const actions = WORLD.records.filter((r) => r.record_type === "action_proposal").map((r) => [r.record_id, r.payload.action_type, r.payload.approval_tier]);
    expect(actions).toEqual([
      ["PROP-0412-01", "delivery_reschedule", 2],
      ["PROP-0412-02", "in_refinery_tank_transfer", 1],
      ["PROP-0412-06", "in_refinery_tank_transfer", 1],
      ["PROP-0412-05", "cdu_vdu_cut_point_shift", 1],
      ["PROP-0412-03", "write_ot_setpoint_interlock_or_alarm_limit", null],
      ["PROP-0412-04", "spot_purchase_or_sale", 2],
    ]);
    for (const id of ["PROP-0412-01", "PROP-0412-02", "PROP-0412-04", "PROP-0412-05"]) expect(typeof proposal(WORLD, id).payload.estimated_margin_effect_usd, id).toBe("number");
    expect(computed("PER-003", "PROP-0412-02")?.policy_check).toBe("WITHIN_TIER");
    expect(computed("PER-003", "PROP-0412-03")?.policy_check).toBe("PROHIBITED");
    // Every action name is one the policy file lists. The mock uses no other spelling.
    const policyFile = fs.readFileSync(path.resolve(process.cwd(), "../../schemas/policy_thresholds.yaml"), "utf8");
    for (const [id, action] of actions) expect(policyFile.includes(`"${String(action)}"`), `${String(id)} ${String(action)}`).toBe(true);
    expect(JSON.stringify(WORLD)).not.toMatch(/"spot_sale"|"tank_transfer"|"cut_point_change"|"ot_setpoint_write"/);
  });

  it("holds one valid transfer and one transfer with no estimate, and treats them differently", () => {
    // The valid one: an estimate inside the Tier 1 limit, marked as an assumption and not as a model result.
    const valid = proposal(WORLD, "PROP-0412-02").payload;
    expect(valid).toMatchObject({ action_type: "in_refinery_tank_transfer", quantity: 15000, unit: "bbl", estimated_margin_effect_usd: 42000, estimate_provenance: "SCENARIO_ASSUMPTION" });
    expect(String(valid.estimate_basis)).toMatch(/assumption.*Not from #257 and not from a model run/);
    expect(computed("PER-009", "PROP-0412-02")).toMatchObject({ status: "RECOMMENDED", policy_check: "WITHIN_TIER" });
    // The other one: the same action, no estimate. The fixture invents none.
    const missing = proposal(WORLD, "PROP-0412-06").payload;
    expect(missing).toMatchObject({ action_type: "in_refinery_tank_transfer", quantity: 16000, unit: "bbl", estimated_margin_effect_usd: null, estimate_provenance: null });
    expect(computed("PER-009", "PROP-0412-06")).toMatchObject({ status: "RECOMMENDED", policy_check: "ESCALATION_REQUIRED", access_grant_check: "PRESENT" });
    const state = createMockState();
    expect(decide(WORLD, "PER-009", "PROP-0412-06", "APPROVED", state)).toMatchObject({ ok: false, code: "ESCALATION_REQUIRED" });
    expect(state.overlay).toEqual([]);
    expect(decide(WORLD, "PER-009", "PROP-0412-02", "APPROVED", state)).toMatchObject({ ok: true });
    expect(state.overlay.map((r) => r.record_type)).toEqual(["action_authorization", "action_receipt", "writeback_step_receipt", "instruction"]);
    // The one input that differs decides it: give the second transfer an estimate and it is within the tier.
    const withEstimate = variant((w) => { w.records.find((r) => r.record_id === "PROP-0412-06")!.payload.estimated_margin_effect_usd = 1000; });
    expect(snap("PER-009", HEAD, LIVE, createMockState(), withEstimate).records.find((r) => r.record_id === "PROP-0412-06")!.computed.policy_check).toBe("WITHIN_TIER");
    // Every estimate in the fixture says what kind of value it is. None claims a model run.
    for (const r of WORLD.records.filter((x) => x.record_type === "action_proposal")) {
      const p = r.payload;
      expect(typeof p.estimate_basis, r.record_id).toBe("string");
      if (typeof p.estimated_margin_effect_usd === "number") expect(["DERIVED", "ESTIMATED", "SCENARIO_ASSUMPTION"], r.record_id).toContain(p.estimate_provenance);
      else expect(p.estimate_provenance, r.record_id).toBeNull();
    }
    // The spot proposal carries a structured notional from code, so it classifies without escalating.
    expect(proposal(WORLD, "PROP-0412-04").payload).toMatchObject({ estimated_notional_usd: 1900000, quantity: 20000, estimated_margin_effect_usd: 80000 });
    expect(computed("PER-003", "PROP-0412-04")?.policy_check).toBe("WITHIN_TIER");
  });

  it("refuses to approve at the named tier when a required estimate is missing or over the limit", () => {
    const withPayload = (id: string, change: Record<string, unknown>) => variant((w) => { Object.assign(proposal(w, id).payload, change); });
    const cases: Array<[string, string, string, Record<string, unknown>, boolean]> = [
      ["margin estimate missing", "PER-009", "PROP-0412-02", { estimated_margin_effect_usd: null }, false],
      ["margin estimate absent", "PER-009", "PROP-0412-02", { estimated_margin_effect_usd: undefined }, false],
      ["margin at the Tier 1 limit", "PER-009", "PROP-0412-02", { estimated_margin_effect_usd: 250_000 }, true],
      ["margin over the Tier 1 limit", "PER-009", "PROP-0412-02", { estimated_margin_effect_usd: 250_001 }, false],
      ["negative margin over the Tier 1 limit", "PER-009", "PROP-0412-02", { estimated_margin_effect_usd: -250_001 }, false],
      ["transfer volume at the Tier 1 limit", "PER-009", "PROP-0412-02", { quantity: 25_000 }, true],
      ["transfer volume over the Tier 1 limit", "PER-009", "PROP-0412-02", { quantity: 25_001 }, false],
      ["transfer volume missing", "PER-009", "PROP-0412-02", { quantity: null }, false],
      ["an action the tier does not list", "PER-009", "PROP-0412-02", { action_type: "inter_terminal_transfer" }, false],
      ["an unknown action", "PER-009", "PROP-0412-02", { action_type: "something_new" }, false],
      ["margin over the Tier 2 limit", "PER-014", "PROP-0412-01", { estimated_margin_effect_usd: 1_000_001 }, false],
      ["reschedule hours missing", "PER-014", "PROP-0412-01", { delivery_reschedule_hours: undefined }, false],
      ["reschedule over 72 hours", "PER-014", "PROP-0412-01", { delivery_reschedule_hours: 73 }, false],
      ["reschedule at 72 hours", "PER-014", "PROP-0412-01", { delivery_reschedule_hours: 72 }, true],
    ];
    for (const [name, actor, id, change, allowed] of cases) {
      const world = withPayload(id, change);
      expect(decide(world, actor, id), name).toMatchObject(allowed ? { ok: true } : { ok: false, code: "ESCALATION_REQUIRED" });
      expect(computed(actor, id, HEAD, createMockState(), world)?.policy_check, name).toBe(allowed ? "WITHIN_TIER" : "ESCALATION_REQUIRED");
    }
    // A proposal that escalates can still be denied at this tier, and nothing is created by the refusal.
    const missing = withPayload("PROP-0412-02", { estimated_margin_effect_usd: null });
    const state = createMockState();
    expect(decide(missing, "PER-009", "PROP-0412-02", "APPROVED", state)).toMatchObject({ ok: false, code: "ESCALATION_REQUIRED" });
    expect(state.overlay).toEqual([]);
    expect(decide(missing, "PER-009", "PROP-0412-02", "DENIED", state)).toMatchObject({ ok: true });
  });

  it("refuses a decision when no Access Grant in force lets the approver's role decide the action", () => {
    const before = "2028-04-02T15:00:00.000000Z";
    const cases: Array<[string, (w: WorldFixture) => void]> = [
      ["the action grant is gone", (w) => { w.grants = w.grants.filter((g) => g.grant_id !== "AG-0032"); }],
      ["the action grant was revoked before the head", (w) => { w.grants.find((g) => g.grant_id === "AG-0032")!.revoked_at_utc = before; }],
      ["the action grant ends at the head", (w) => { w.grants.find((g) => g.grant_id === "AG-0032")!.valid_until_utc = HEAD; }],
      ["the action grant was recorded after the head", (w) => { w.grants.find((g) => g.grant_id === "AG-0032")!.recorded_at_utc = "2028-04-02T15:30:00.000001Z"; }],
      ["a DENY for the action scope is active", (w) => { w.grants.push({ ...w.grants.find((g) => g.grant_id === "AG-0032")!, grant_id: "AG-V-DENY", effect: "DENY" }); }],
      ["the grant belongs to another role", (w) => { w.grants.find((g) => g.grant_id === "AG-0032")!.role = "Commercial Manager"; }],
      ["the grant covers another action scope", (w) => { w.grants.find((g) => g.grant_id === "AG-0032")!.scope = "approve_tier_2_commercial"; }],
      ["the proposal names no grant", (w) => { const p = proposal(w, "PROP-0412-02"); p.links = p.links.filter((l) => l.rel !== "CHECKS_ACCESS_GRANT"); }],
      ["the proposal names a grant record that does not exist on the branch", (w) => { w.records = w.records.filter((r) => r.record_id !== "AG-0032"); proposal(w, "PROP-0412-02").links = [{ rel: "CHECKS_ACCESS_GRANT", to: "AG-0032" }]; proposal(w, "PROP-0412-05").links = []; }],
    ];
    for (const [name, change] of cases) {
      const world = variant(change);
      const state = createMockState();
      expect(decide(world, "PER-009", "PROP-0412-02", "APPROVED", state), name).toMatchObject({ ok: false, code: "ACTION_GRANT_MISSING" });
      expect(decide(world, "PER-009", "PROP-0412-02", "DENIED", state), name).toMatchObject({ ok: false, code: "ACTION_GRANT_MISSING" });
      expect(state.overlay, name).toEqual([]);
    }
    expect(computed("PER-009", "PROP-0412-02")?.access_grant_check).toBe("PRESENT");
    const revoked = variant(cases[1][1]);
    expect(computed("PER-009", "PROP-0412-02", HEAD, createMockState(), revoked)?.access_grant_check).toBe("NOT_ISSUED");
  });

  it("blocks the write-back after a valid approval when ERPNext is in RECOVERY_GAP and the lot has no Release Authorization", () => {
    const state = createMockState();
    const out = decideProposal(WORLD, state, bind("PER-014"), "PROP-0412-01", "APPROVED");
    expect(out).toEqual({ ok: true, created_record_ids: ["AUTH-PROP-0412-01", "RCPT-PROP-0412-01", "STEP-PROP-0412-01-0", "STEP-PROP-0412-01-1", "STEP-PROP-0412-01-2"] });
    const after = buildSnapshot(WORLD, state, bind("PER-014"));
    expect(after.records.find((r) => r.record_id === "PROP-0412-01")!.computed.status).toBe("APPROVED");
    const receipt = after.records.find((r) => r.record_id === "RCPT-PROP-0412-01")!;
    expect(receipt.payload.execution_status).toBe("BLOCKED");
    expect(receipt.payload.blocked_reason_codes).toEqual(["WRITEBACK_PAUSED", "PRECONDITION_NOT_MET"]);
    const steps = after.records.filter((r) => r.record_type === "writeback_step_receipt");
    expect(steps.map((r) => r.payload.blocked_reason_code)).toEqual(["WRITEBACK_PAUSED", "PRECONDITION_NOT_MET", "SAGA_HALTED"]);
    expect(after.records.some((r) => r.record_type === "instruction")).toBe(false);
    expect(steps.every((r) => r.payload.step_status === "BLOCKED" && r.payload.attempt_count === 0)).toBe(true);
    const credit = buildSnapshot(WORLD, state, bind("PER-018"));
    expect(JSON.stringify(credit)).not.toMatch(/QUALITY_HOLD|RECOVERY_GAP|LOT-5A-0412|BKP-/);
  });

  it("counts a lot as released only through a RELEASES link from a Release Authorization, and only when the lot itself is admitted", () => {
    // The fixture's Release Authorization arrives after the branch head. The variants bring it
    // inside the cutoff. One names the lot with RELEASES, one only mentions it, and in one the
    // lot is not on the branch at the cutoff.
    const withRelease = (rel: string, lotAt: string | null = null) => variant((w) => {
      const ra = proposal(w, "RA-5A-0412");
      ra.clocks = { ...ra.clocks, effective_at_utc: T("15:00:00"), recorded_at_utc: T("15:00:00"), ingested_at_utc: T("15:00:00") };
      ra.links = [{ rel, to: "LOT-5A-0412" }];
      if (lotAt) proposal(w, "LOT-5A-0412").clocks.ingested_at_utc = lotAt;
    });
    const outcome = (world: WorldFixture) => {
      const state = createMockState();
      const ctx = bind("PER-014", HEAD, LIVE, world);
      const before = buildSnapshot(world, state, ctx).records.find((r) => r.record_id === "PROP-0412-01")!;
      expect(decideProposal(world, state, ctx, "PROP-0412-01", "APPROVED")).toMatchObject({ ok: true });
      const receipt = buildSnapshot(world, state, ctx).records.find((r) => r.record_id === "RCPT-PROP-0412-01")!;
      return { check: before.computed.release_authorization_check, codes: receipt.payload.blocked_reason_codes };
    };
    expect(outcome(withRelease("RELEASES"))).toEqual({ check: "PRESENT", codes: ["WRITEBACK_PAUSED"] });
    expect(outcome(withRelease("MENTIONS"))).toEqual({ check: "NOT_ISSUED", codes: ["WRITEBACK_PAUSED", "PRECONDITION_NOT_MET"] });
    expect(outcome(withRelease("RELEASES", "2028-04-02T15:30:00.000001Z"))).toEqual({ check: "UNRESOLVED", codes: ["WRITEBACK_PAUSED", "PRECONDITION_NOT_MET"] });
  });

  it("issues an Instruction only after a person with the right role approves and the write-back executes", () => {
    const state = createMockState();
    expect(buildSnapshot(WORLD, state, bind("PER-009")).records.some((r) => r.record_type === "instruction")).toBe(false);
    const out = decideProposal(WORLD, state, bind("PER-009"), "PROP-0412-02", "APPROVED");
    expect(out.ok).toBe(true);
    const after = buildSnapshot(WORLD, state, bind("PER-009"));
    const auth = after.records.find((r) => r.record_id === "AUTH-PROP-0412-02")!;
    expect(auth.payload).toMatchObject({ decision: "APPROVED", approver_actor_id: "PER-009", approver_is_human: true, proposer_actor_id: "PER-021" });
    expect(after.records.find((r) => r.record_id === "RCPT-PROP-0412-02")!.payload.execution_status).toBe("EXECUTED");
    expect(after.records.filter((r) => r.record_type === "instruction").map((r) => r.record_id)).toEqual(["INS-PROP-0412-02"]);
  });

  it("stamps decision records with the branch's logical clock", () => {
    const state = createMockState();
    decideProposal(WORLD, state, bind("PER-009"), "PROP-0412-02", "DENIED");
    expect(state.overlay.length).toBe(1);
    for (const r of state.overlay) expect(Object.values(r.clocks).every((v) => v === HEAD)).toBe(true);
  });

  it("carries no counter across a grant boundary: a hidden decision changes no byte of what another reader gets", () => {
    const commercialOnly = createMockState();
    expect(decide(WORLD, "PER-014", "PROP-0412-01", "APPROVED", commercialOnly)).toMatchObject({ ok: true });
    // The same commercial decision, after a logistics decision the Credit Manager may not see.
    const afterHidden = createMockState();
    expect(decide(WORLD, "PER-009", "PROP-0412-02", "APPROVED", afterHidden)).toMatchObject({ ok: true });
    expect(decide(WORLD, "PER-014", "PROP-0412-01", "APPROVED", afterHidden)).toMatchObject({ ok: true });
    const credit = (state: ReturnType<typeof createMockState>) => JSON.stringify(buildSnapshot(WORLD, state, bind("PER-018")));
    expect(credit(afterHidden)).toBe(credit(commercialOnly));
    expect(credit(afterHidden)).toContain("RCPT-PROP-0412-01");
    expect(credit(afterHidden)).not.toContain("PROP-0412-02");
    // The logistics decision alone leaves the Credit Manager's response as it was with no decision.
    const hiddenOnly = createMockState();
    expect(decide(WORLD, "PER-009", "PROP-0412-02", "APPROVED", hiddenOnly)).toMatchObject({ ok: true });
    expect(credit(hiddenOnly)).toBe(credit(createMockState()));
    expect(JSON.stringify([afterHidden.overlay, buildSnapshot(WORLD, afterHidden, bind("PER-003"))])).not.toMatch(/logical_sequence|"sequence"/);
    for (const r of afterHidden.overlay) expect(Object.keys(r.payload).filter((k) => /sequence|counter|ordinal/.test(k)), r.record_id).toEqual([]);
    expect(Object.keys(afterHidden).sort()).toEqual(["crosswalkDecisions", "overlay"]);
  });

  it("treats every proposal that names an OT action or an OT target as PROHIBITED, and writes to no OT system", () => {
    const fixtureOt = WORLD.records.filter((r) => r.record_type === "action_proposal" && (r.payload.action_type === "write_ot_setpoint_interlock_or_alarm_limit" || r.links.some((l) => l.rel === "TARGETS")));
    expect(fixtureOt.map((r) => r.record_id)).toEqual(["PROP-0412-03"]);
    for (const p of WORLD.records.filter((r) => r.record_type === "action_proposal")) {
      expect((p.payload.writeback_targets as string[]).filter((t) => t === "ot_historian"), p.record_id).toEqual([]);
    }
    for (const persona of WORLD.personas) {
      const seen = computed(persona.actor_id, "PROP-0412-03");
      if (seen) expect(seen, persona.actor_id).toMatchObject({ status: "DENIED", policy_check: "PROHIBITED" });
      for (const decision of ["APPROVED", "DENIED"] as const) {
        expect(decide(WORLD, persona.actor_id, "PROP-0412-03", decision), persona.actor_id).toMatchObject({ ok: false, code: seen ? "PROHIBITED" : "UNRESOLVED" });
      }
    }
    // A proposal that looks approvable is still PROHIBITED when it targets an OT record, names
    // the OT action, or lists an OT system as a write-back target.
    const disguises: Array<[string, (w: WorldFixture) => void]> = [
      ["a TARGETS link to a tag", (w) => { proposal(w, "PROP-0412-02").links.push({ rel: "TARGETS", to: "TAG-REFA.DHT.FI_5101.PV" }); }],
      ["the OT action type", (w) => { proposal(w, "PROP-0412-02").payload.action_type = "write_ot_setpoint_interlock_or_alarm_limit"; }],
      ["an OT write-back target", (w) => { proposal(w, "PROP-0412-02").payload.writeback_targets = ["logistics_mysql", "ot_historian"]; }],
      ["another prohibited action", (w) => { proposal(w, "PROP-0412-02").payload.action_type = "release_lot_from_quality_hold"; }],
    ];
    for (const [name, change] of disguises) {
      const world = variant(change);
      const state = createMockState();
      expect(decide(world, "PER-009", "PROP-0412-02", "APPROVED", state), name).toMatchObject({ ok: false, code: "PROHIBITED" });
      expect(computed("PER-009", "PROP-0412-02", HEAD, state, world), name).toMatchObject({ status: "DENIED", policy_check: "PROHIBITED" });
      expect(state.overlay, name).toEqual([]);
    }
    // No step receipt of any executed approval targets an OT system.
    const state = createMockState();
    decide(WORLD, "PER-009", "PROP-0412-02", "APPROVED", state);
    decide(WORLD, "PER-014", "PROP-0412-01", "APPROVED", state);
    expect(state.overlay.filter((r) => r.record_type === "writeback_step_receipt").map((r) => r.payload.target_system).sort()).toEqual(["erpnext", "logistics_mysql", "logistics_mysql", "twenty_crm"]);
    expect(WORLD.records.some((r) => r.record_type === "action_authorization")).toBe(false);
  });

  it("keeps the three authorization checks separate", () => {
    const p = snap("PER-014").records.find((r) => r.record_id === "PROP-0412-01")!;
    expect(p.computed).toMatchObject({ access_grant_check: "PRESENT", release_authorization_check: "NOT_ISSUED", operational_permit_check: "PRESENT" });
    const credit = snap("PER-018").records.find((r) => r.record_id === "PROP-0412-01")!;
    expect(credit.computed).toMatchObject({ access_grant_check: "UNRESOLVED", release_authorization_check: "UNRESOLVED", operational_permit_check: "UNRESOLVED" });
  });
});

describe("Option evidence", () => {
  const evidence = (actor: string, id: string) => {
    const option = snap(actor).records.find((r) => r.record_id === id)!;
    const list = (key: string) => (option.payload[key] as Array<{ statement: string; basis: string[] }>).map((e) => `${e.statement} [${e.basis.join(", ")}]`);
    return { for: list("evidence_for"), against: list("evidence_against"), derivation: list("derivation") };
  };
  const E = {
    schedule: "Schedule revision 7 has solver status FEASIBLE. [SCHED-REV-0007]",
    atp: "Available-to-Promise at Terminal 3 is 12,000 bbl of ULSD. [ATP-TERM03-0412]",
    hold: "The lot behind this delivery has disposition QUALITY_HOLD. Dispatch needs a Release Authorization for it. The proposal's Release Authorization check shows whether one is present. [LOT-5A-0412]",
    penalty: "12,000 bbl * 6.50 USD/bbl penalty avoided = 78,000 USD [SO-LIVE-0007, CUST-07]",
    covers: "Available-to-Promise at Terminal 3 is 12,000 bbl of ULSD. That covers 12,000 bbl of the 20,000 bbl in this Option. [ATP-TERM03-0412]",
    gap: "Supply for the 8,000 bbl beyond Available-to-Promise at Terminal 3 is NOT_ESTABLISHED. No record in this fixture shows it. [ATP-TERM03-0412]",
    assumed: "The price and margin are scenario assumptions. No market observation backs them in this mock. [OPT-0412-2]",
    spot: "20,000 bbl * 4.00 USD/bbl assumed margin = 80,000 USD. Price 95.00 USD/bbl is a prototype assumption. [OPT-0412-2]",
  };

  it("returns to each role exactly the statements whose basis records that role may see", () => {
    // Commercial Manager: every basis record.
    expect(evidence("PER-014", "OPT-0412-1")).toEqual({ for: [E.schedule, E.atp], against: [E.hold], derivation: [E.penalty] });
    expect(evidence("PER-014", "OPT-0412-2")).toEqual({ for: [E.covers], against: [E.assumed, E.gap], derivation: [E.spot] });
    // Credit Manager: commercial and finance records only.
    expect(evidence("PER-018", "OPT-0412-1")).toEqual({ for: [], against: [], derivation: [E.penalty] });
    expect(evidence("PER-018", "OPT-0412-2")).toEqual({ for: [], against: [E.assumed], derivation: [E.spot] });
    expect(evidence("PER-018", "OPT-0412-3")).toEqual({
      for: ["This Option needs no approval and no release. [OPT-0412-3]"],
      against: ["The exposure in the Margin-at-Risk refresh stays open. No booked outcome exists for it. [MAR-5A-0412]"],
      derivation: ["No action. No margin effect. [OPT-0412-3]"],
    });
    // Product Scheduler: commercial, supply chain and lab records. Finance is denied.
    expect(evidence("PER-021", "OPT-0412-1")).toEqual({ for: [E.schedule, E.atp], against: [E.hold], derivation: [E.penalty] });
    expect(evidence("PER-021", "OPT-0412-3").against).toEqual([]);
  });

  it("states only what the basis record holds, and agrees with the authority panel", () => {
    const record = (id: string) => WORLD.records.find((r) => r.record_id === id)!.payload;
    expect(record("SCHED-REV-0007").solver_status).toBe("FEASIBLE");
    expect(record("ATP-TERM03-0412")).toMatchObject({ atp_bbl: 12000, product: "ULSD" });
    expect(record("LOT-5A-0412").disposition).toBe("QUALITY_HOLD");
    // The LP run holds no incremental quantity, and no statement cites it for one.
    expect(Object.keys(record("LPRUN-0412-R2")).sort()).toEqual(["engine", "lpo_basis", "lpo_usd_per_day", "solver_status", "title"]);
    expect(JSON.stringify(WORLD.records.filter((r) => r.record_type === "option"))).not.toMatch(/LPRUN|incremental/);
    expect(Number(record("OPT-0412-2").volume_bbl) - Number(record("ATP-TERM03-0412").atp_bbl)).toBe(8000);
    expect(record("SO-LIVE-0007").volume_bbl).toBe(12000);
    expect(record("CUST-07").shortfall_penalty_usd_per_bbl).toBe(6.5);
    expect(record("OPT-0412-2")).toMatchObject({ assumed_price_usd_per_bbl: 95, assumed_margin_usd_per_bbl: 4, volume_bbl: 20000 });
    // The statement about the hold does not say whether a Release Authorization exists. That is
    // the authority panel's job, and the panel answers per reader.
    expect(E.hold).not.toMatch(/does not exist|not exist yet|none/i);
    const world = variant((w) => {
      const ra = w.records.find((r) => r.record_id === "RA-5A-0412")!;
      ra.clocks = { ...ra.clocks, effective_at_utc: T("15:00:00"), recorded_at_utc: T("15:00:00"), ingested_at_utc: T("15:00:00") };
    });
    const released = snap("PER-014", HEAD, LIVE, createMockState(), world);
    expect(released.records.find((r) => r.record_id === "PROP-0412-01")!.computed.release_authorization_check).toBe("PRESENT");
    const against = (released.records.find((r) => r.record_id === "OPT-0412-1")!.payload.evidence_against as Array<{ statement: string }>).map((e) => e.statement);
    expect(against).toEqual([E.hold.replace(" [LOT-5A-0412]", "")]);
  });

  it("names the stock behind the Available-to-Promise figure and its condition, only for a reader who may see the lot", () => {
    const stock = (actor: string) => snap(actor).records.find((r) => r.record_id === "ATP-TERM03-0412")!.payload.stock;
    expect(stock("PER-021")).toEqual([{ statement: "The stock is lot LOT-5A-0412 in tank TK-301. The lot is on QUALITY_HOLD, so this quantity is available only after a Release Authorization for the lot.", basis: ["LOT-5A-0412", "TK-301"] }]);
    // A reader with supply chain access and no lab access gets the figure without the lot.
    const world = variant((w) => { w.grants = w.grants.filter((g) => !(g.role === "Product Scheduler" && g.scope === "lab_quality")); });
    const atp = snap("PER-021", HEAD, LIVE, createMockState(), world).records.find((r) => r.record_id === "ATP-TERM03-0412")!;
    expect(atp.payload).toMatchObject({ atp_bbl: 12000, stock: [] });
    expect(atp.links.map((l) => l.to)).toEqual(["SCHED-REV-0007", "TERM-03"]);
  });
});

describe("Crosswalk review", () => {
  const assertion = (actor: string, id: string, state = createMockState(), branch = LIVE, cutoff = HEAD, world = WORLD) =>
    buildSnapshot(world, state, bind(actor, cutoff, branch, world)).records.find((r) => r.record_id === id)!;
  const statusOf = (state: ReturnType<typeof createMockState>, id: string, branch = LIVE, cutoff = HEAD, world = WORLD) => assertion("PER-001", id, state, branch, cutoff, world).payload.status;

  it("lets only IDENTITY_STEWARD accept or reject", () => {
    const state = createMockState();
    expect(decideCrosswalk(WORLD, state, bind("PER-014"), "CWA-0003", "ACCEPTED")).toMatchObject({ ok: false, code: "NOT_STEWARD" });
    expect(decideCrosswalk(WORLD, state, bind("PER-009"), "CWA-0003", "ACCEPTED")).toMatchObject({ ok: false, code: "UNRESOLVED" });
    expect(decideCrosswalk(WORLD, state, bind("PER-001"), "CWA-0003", "ACCEPTED")).toMatchObject({ ok: true });
    expect(statusOf(state, "CWA-0003")).toBe("ACCEPTED");
    expect(decideCrosswalk(WORLD, state, bind("PER-001"), "CWA-0003", "REJECTED")).toMatchObject({ ok: false, code: "ALREADY_DECIDED" });
  });

  it("records the steward who decided, whoever reads the assertion later", () => {
    const state = createMockState();
    expect(decideCrosswalk(WORLD, state, bind("PER-001"), "CWA-0003", "ACCEPTED")).toMatchObject({ ok: true });
    expect(assertion("PER-014", "CWA-0003", state).payload).toMatchObject({ status: "ACCEPTED", steward_ref: "PER-001" });
  });

  it("keeps each branch's decision: reject on live, accept on the what-if, and live still reads REJECTED", () => {
    const state = createMockState();
    expect(decideCrosswalk(WORLD, state, bind("PER-001", T("14:00:00")), "CWA-0003", "ACCEPTED")).toMatchObject({ ok: false, code: "NOT_AT_BRANCH_HEAD" });
    expect(statusOf(state, "CWA-0003")).toBe("PROPOSED");
    expect(decideCrosswalk(WORLD, state, bind("PER-001"), "CWA-0003", "REJECTED")).toMatchObject({ ok: true });
    expect(statusOf(state, "CWA-0003")).toBe("REJECTED");
    expect(statusOf(state, "CWA-0003", LIVE, T("15:29:59"))).toBe("PROPOSED");
    expect(statusOf(state, "CWA-0003", WHATIF)).toBe("PROPOSED");
    expect(decideCrosswalk(WORLD, state, bind("PER-001", HEAD, WHATIF), "CWA-0003", "ACCEPTED")).toMatchObject({ ok: true });
    expect(statusOf(state, "CWA-0003", WHATIF)).toBe("ACCEPTED");
    // The reviewer's sequence: read live again after the what-if decision.
    expect(statusOf(state, "CWA-0003", LIVE)).toBe("REJECTED");
    expect(decideCrosswalk(WORLD, state, bind("PER-001"), "CWA-0003", "ACCEPTED")).toMatchObject({ ok: false, code: "ALREADY_DECIDED" });
    expect(decideCrosswalk(WORLD, state, bind("PER-001", T0, BASE), "CWA-0003", "ACCEPTED")).toMatchObject({ ok: false, code: "NOT_AT_BRANCH_HEAD" });
  });

  it("lets a child branch inherit a parent's decision made at or before the fork, and no later one", () => {
    const world = variant((w) => {
      const child = (id: string, fork: string) => ({ branch_id: id, parent_branch_id: LIVE, fork_at_utc: fork, head_utc: "2028-04-02T16:00:00.000000Z", kind: "WHAT_IF_DRAFT" as const, fidelity_tier: "C" as const, label: id });
      w.branches.push(child("child-at-head", HEAD), child("child-before", T("15:29:59")));
    });
    const state = createMockState();
    expect(decideCrosswalk(world, state, bind("PER-001", HEAD, LIVE, world), "CWA-0003", "REJECTED")).toMatchObject({ ok: true });
    const at = (branch: string) => statusOf(state, "CWA-0003", branch, "2028-04-02T16:00:00.000000Z", world);
    expect(at("child-at-head")).toBe("REJECTED");
    expect(at("child-before")).toBe("PROPOSED");
    // The child decides for itself afterwards, and the parent keeps its own decision.
    expect(decideCrosswalk(world, state, bind("PER-001", "2028-04-02T16:00:00.000000Z", "child-before", world), "CWA-0003", "ACCEPTED")).toMatchObject({ ok: true });
    expect(at("child-before")).toBe("ACCEPTED");
    expect(statusOf(state, "CWA-0003", LIVE, HEAD, world)).toBe("REJECTED");
  });

  it("never accepts two competing assertions for one native identifier on a branch", () => {
    const state = createMockState();
    expect(assertion("PER-001", "CWA-0004", state).computed.conflict_state).toBe("OPEN");
    expect(assertion("PER-001", "CWA-0001", state).computed.conflict_state).toBeNull();
    expect(decideCrosswalk(WORLD, state, bind("PER-001"), "CWA-0004", "ACCEPTED")).toMatchObject({ ok: true });
    expect(decideCrosswalk(WORLD, state, bind("PER-001"), "CWA-0005", "ACCEPTED")).toMatchObject({ ok: false, code: "CONFLICTING_ACCEPTED_ASSERTION" });
    expect([statusOf(state, "CWA-0004"), statusOf(state, "CWA-0005")]).toEqual(["ACCEPTED", "CONFLICT"]);
    // One accepted and one undecided: the conflict is still open and stays in review.
    expect(assertion("PER-001", "CWA-0004", state).computed.conflict_state).toBe("OPEN");
    expect(assertion("PER-001", "CWA-0005", state).computed.conflict_state).toBe("OPEN");
    expect(decideCrosswalk(WORLD, state, bind("PER-001"), "CWA-0005", "REJECTED")).toMatchObject({ ok: true });
    expect(assertion("PER-001", "CWA-0004", state).computed.conflict_state).toBe("RESOLVED");
    // The other branch is untouched and can accept the other member.
    expect(decideCrosswalk(WORLD, state, bind("PER-001", HEAD, WHATIF), "CWA-0005", "ACCEPTED")).toMatchObject({ ok: true });
    expect(decideCrosswalk(WORLD, state, bind("PER-001", HEAD, WHATIF), "CWA-0004", "ACCEPTED")).toMatchObject({ ok: false, code: "CONFLICTING_ACCEPTED_ASSERTION" });
  });

  it("keeps a conflict in review when its first member is rejected, until one member is accepted", () => {
    const state = createMockState();
    expect(decideCrosswalk(WORLD, state, bind("PER-001"), "CWA-0004", "REJECTED")).toMatchObject({ ok: true });
    expect(assertion("PER-001", "CWA-0005", state).computed.conflict_state).toBe("OPEN");
    expect(decideCrosswalk(WORLD, state, bind("PER-001"), "CWA-0005", "ACCEPTED")).toMatchObject({ ok: true });
    expect(assertion("PER-001", "CWA-0005", state).computed.conflict_state).toBe("RESOLVED");
    const both = createMockState();
    decideCrosswalk(WORLD, both, bind("PER-001"), "CWA-0004", "REJECTED");
    decideCrosswalk(WORLD, both, bind("PER-001"), "CWA-0005", "REJECTED");
    expect(assertion("PER-001", "CWA-0005", both).computed.conflict_state).toBe("OPEN");
  });

  it("states no status in an assertion's own text", () => {
    for (const a of WORLD.records.filter((r) => r.record_type === "crosswalk_assertion")) {
      for (const [key, value] of Object.entries(a.payload)) {
        if (key === "status" || typeof value !== "string") continue;
        expect(value, `${a.record_id}.${key}`).not.toMatch(/pending|await|proposed|accepted|rejected|superseded|in conflict|unresolved/i);
      }
    }
  });

  it("returns the canonical identifier only with its target record, except to IDENTITY_STEWARD", () => {
    const ref = (actor: string, id: string, world = WORLD) => assertion(actor, id, createMockState(), LIVE, HEAD, world).payload.canonical_ref;
    // The steward may not read commercial records and still sees the customer's identifier, and that field only.
    expect(ref("PER-001", "CWA-0002")).toEqual({ value: "CUST-07", basis: [] });
    const steward = JSON.stringify(snap("PER-001"));
    expect(steward).not.toMatch(/Customer 07|shortfall_penalty|LIFTS_AT/);
    expect(assertion("PER-001", "CWA-0002").links).toEqual([]);
    // The Commercial Manager reads identity and commercial records and no OT records.
    expect(ref("PER-014", "CWA-0002")).toEqual({ value: "CUST-07", basis: ["CUST-07"] });
    for (const id of ["CWA-0001", "CWA-0003", "CWA-0004", "CWA-0005", "CWA-0006"]) {
      expect(JSON.stringify(ref("PER-014", id)), id).toBe('{"status":"UNRESOLVED"}');
      expect(assertion("PER-014", id).links, id).toEqual([]);
    }
    expect(JSON.stringify(snap("PER-014"))).not.toMatch(/REFA\.(DHT|CDU)\.[A-Z]+_\d+\.PV/);
    // Another role with identity and OT access and no commercial access: the reverse split.
    const world = variant((w) => { w.grants.push({ grant_id: "AG-V-ID", role: "TAR Manager", scope: "identity_crosswalk", effect: "ALLOW", valid_from_utc: "2025-07-01T05:00:00.000000Z", valid_until_utc: null, recorded_at_utc: "2025-07-01T05:00:00.000000Z", revoked_at_utc: null }); });
    expect(ref("PER-031", "CWA-0001", world)).toEqual({ value: "REFA.DHT.FI_5101.PV", basis: ["TAG-REFA.DHT.FI_5101.PV"] });
    expect(JSON.stringify(ref("PER-031", "CWA-0002", world))).toBe('{"status":"UNRESOLVED"}');
  });

  it("gives an OT reader without identity access the tags and nothing from any assertion", () => {
    const supervisor = snap("PER-009");
    expect(supervisor.records.filter((r) => r.record_type === "ot_tag").length).toBe(5);
    expect(supervisor.records.some((r) => r.record_type === "crosswalk_assertion")).toBe(false);
    expect(JSON.stringify(supervisor)).not.toMatch(/5A_FI5101|PKG7\.TT\.004|TI-101|5A_PI5120_OLD|CWA-|IDS-DEC|harmonizer/);
  });

  it("never uses owl:sameAs as a relation and keeps ppmw to P1 at factor 0.0001", () => {
    const assertions = WORLD.records.filter((r) => r.record_type === "crosswalk_assertion");
    expect(assertions.length).toBeGreaterThanOrEqual(5);
    for (const a of assertions) {
      expect(String(a.payload.mapping_relation)).not.toMatch(/sameAs/i);
      expect(typeof a.payload.valid_from_utc).toBe("string");
    }
    const edge = WORLD.records.find((r) => r.record_id === "UCE-0001")!;
    expect(edge.payload).toMatchObject({ from_unit: "ppmw", to_unit: "P1", factor: 0.0001 });
    const assay = WORLD.records.find((r) => r.record_id === "ASSAY-5A-0412-A")!;
    expect(Number(assay.payload.sulfur_ppmw) * 0.0001).toBeCloseTo(Number(assay.payload.sulfur_p1), 12);
  });
});

describe("branches", () => {
  const rows = (actor: string, other: string, cutoff = HEAD, branch = LIVE) => {
    const result = compareBranches(WORLD, createMockState(), bind(actor, cutoff, branch), other);
    if (result.status !== "RESOLVED") throw new Error("expected a comparison");
    return result.value;
  };

  it("reports the cutoff each side was read at, and reads the baseline at its own head", () => {
    expect(rows("PER-014", WHATIF)).toMatchObject({ left_branch_id: LIVE, right_branch_id: WHATIF, left_cutoff_utc: HEAD, right_cutoff_utc: HEAD });
    expect(rows("PER-014", BASE)).toMatchObject({ left_cutoff_utc: HEAD, right_cutoff_utc: T0 });
    expect(rows("PER-014", LIVE, T0, BASE)).toMatchObject({ left_cutoff_utc: T0, right_cutoff_utc: T0 });
    expect(rows("PER-014", WHATIF, T("15:00:00"))).toMatchObject({ left_cutoff_utc: T("15:00:00"), right_cutoff_utc: T("15:00:00") });
    expect("cutoff_utc" in rows("PER-014", WHATIF)).toBe(false);
  });

  it("returns a row only when the reader may see at least one side, and names no hidden KPI", () => {
    expect(rows("PER-014", WHATIF).rows.map((r) => [r.kpi, r.left.status, r.right.status])).toEqual([
      ["Estimated shortfall penalty avoided", "RESOLVED", "RESOLVED"],
      ["Prorated planning exposure", "RESOLVED", "RESOLVED"],
      ["ULSD Available-to-Promise at Terminal 3", "RESOLVED", "RESOLVED"],
    ]);
    // Finance is denied to the Product Scheduler on both branches: the margin row is absent, not UNRESOLVED.
    const scheduler = rows("PER-021", WHATIF);
    expect(scheduler.rows.map((r) => r.kpi)).toEqual(["Estimated shortfall penalty avoided", "ULSD Available-to-Promise at Terminal 3"]);
    expect(JSON.stringify(scheduler)).not.toMatch(/planning exposure|659686/);
    // One side visible: the live KPI is ingested at 14:31 and the what-if KPI at 14:37.
    const oneSide = rows("PER-014", WHATIF, T("14:35:00")).rows.find((r) => r.kpi === "Estimated shortfall penalty avoided")!;
    expect(oneSide.left.status).toBe("RESOLVED");
    expect(JSON.stringify(oneSide.right)).toBe('{"status":"UNRESOLVED"}');
    // No side visible on the baseline: no rows at all.
    expect(rows("PER-014", LIVE, T0, BASE).rows).toEqual([]);
    expect(compareBranches(WORLD, createMockState(), bind("PER-018"), WHATIF)).toEqual({ status: "UNRESOLVED" });
    expect(compareBranches(WORLD, createMockState(), bind("PER-014"), "no-such-branch")).toEqual({ status: "UNRESOLVED" });
  });

  it("makes no checkpoint status record readable before the time it describes", () => {
    const statuses = WORLD.records.filter((r) => r.record_type === "branch_status");
    expect(statuses.length).toBe(5);
    for (const s of statuses) expect(String(s.payload.checkpoint_at_utc) <= s.clocks.ingested_at_utc, s.record_id).toBe(true);
    // The live branch at 14:00 shows the checkpoint it started from, and not the 15:00 one.
    const at = (cutoff: string) => snap("PER-014", cutoff).records.filter((r) => r.record_type === "branch_status" && r.payload.about_branch_id === LIVE).map((r) => r.payload.checkpoint_at_utc);
    expect(at(T("14:00:00"))).toEqual([T0]);
    expect(at(T("14:59:59"))).toEqual([T0]);
    expect(at(HEAD)).toEqual([T0, T("15:00:00")]);
  });
});
