import { describe, expect, it } from "vitest";
import { bindContext, buildSnapshot, compareBranches, createMockState, decideCrosswalk, decideProposal, scopeAllowed } from "../mockServer";
import { bind, HEAD, LIVE, snap, WORLD } from "./helpers";

const T = (hms: string) => `2028-04-02T${hms}.000000Z`;

describe("context binding", () => {
  it("lowers a requested cutoff to the branch head and never raises it", () => {
    const late = bindContext(WORLD, { site_id: "REFA", branch_id: LIVE, actor_id: "PER-014", requested_cutoff_utc: "2028-06-30T00:00:00.000000Z" });
    expect(late.cutoff_utc).toBe(HEAD);
    expect(late.cutoff_clamped).toBe(true);
    const early = bind("PER-014", T("14:00:00"));
    expect(early.cutoff_utc).toBe(T("14:00:00"));
    expect(early.cutoff_clamped).toBe(false);
    expect(early.at_branch_head).toBe(false);
  });

  it("rejects a cutoff that is not canonical UTC Z", () => {
    expect(() => bindContext(WORLD, { site_id: "REFA", branch_id: LIVE, actor_id: "PER-014", requested_cutoff_utc: "2028-04-02T15:30:00Z" })).toThrow();
    expect(() => bindContext(WORLD, { site_id: "REFA", branch_id: LIVE, actor_id: "PER-014", requested_cutoff_utc: "2028-04-02T10:30:00-05:00" })).toThrow();
  });

  it("holds the 60 second boundary: delivered at or before the cutoff, ingested after it, stays invisible", () => {
    const event = WORLD.records.find((r) => r.record_id === "EVT-TAR5A-0001")!;
    expect(event.clocks.delivered_at_utc! <= T("13:04:00")).toBe(true);
    expect(T("13:04:00") < event.clocks.ingested_at_utc).toBe(true);
    expect(snap("PER-031", T("13:04:00")).records.some((r) => r.record_id === "EVT-TAR5A-0001")).toBe(false);
    expect(snap("PER-031", T("13:04:20")).records.some((r) => r.record_id === "EVT-TAR5A-0001")).toBe(true);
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
  const status = (actor: string, id: string, cutoff = HEAD, state = createMockState()) =>
    buildSnapshot(WORLD, state, bind(actor, cutoff)).records.find((r) => r.record_id === id)?.computed.status;

  it("computes status at the bound cutoff", () => {
    expect(status("PER-014", "PROP-0412-01")).toBe("RECOMMENDED");
    expect(status("PER-003", "PROP-0412-03")).toBe("DENIED");
    expect(status("PER-003", "PROP-0412-05")).toBe("EXPIRED");
    expect(status("PER-003", "PROP-0412-05", T("14:30:00"))).toBe("RECOMMENDED");
  });

  it("blocks the proposer from approving the same proposal", () => {
    const out = decideProposal(WORLD, createMockState(), bind("PER-014"), "PROP-0412-04", "APPROVED");
    expect(out).toMatchObject({ ok: false, code: "SELF_APPROVAL" });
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

  it("blocks the write-back after a valid approval when ERPNext is in RECOVERY_GAP and no Release Authorization exists", () => {
    const state = createMockState();
    const out = decideProposal(WORLD, state, bind("PER-014"), "PROP-0412-01", "APPROVED");
    expect(out.ok).toBe(true);
    const after = buildSnapshot(WORLD, state, bind("PER-014"));
    expect(after.records.find((r) => r.record_id === "PROP-0412-01")!.computed.status).toBe("APPROVED");
    const receipt = after.records.find((r) => r.record_id === "RCPT-PROP-0412-01")!;
    expect(receipt.payload.execution_status).toBe("BLOCKED");
    expect(receipt.payload.blocked_reason_codes).toEqual(["WRITEBACK_PAUSED", "PRECONDITION_NOT_MET"]);
    const steps = after.records.filter((r) => r.record_type === "writeback_step_receipt");
    expect(steps.map((r) => r.payload.blocked_reason_code)).toEqual(["WRITEBACK_PAUSED", "PRECONDITION_NOT_MET", "SAGA_HALTED"]);
    // The Commercial Manager may read lab records, so the lot is named as a cause. They may not read
    // platform operations records, so the backup record is not named.
    expect(steps.flatMap((r) => r.links.filter((l) => l.rel === "BLOCKED_BY").map((l) => l.to))).toEqual(["LOT-5A-0412"]);
    // The Credit Manager may read the proposal and its receipt, and neither cause.
    const credit = buildSnapshot(WORLD, state, bind("PER-018"));
    expect(credit.records.filter((r) => r.record_type === "writeback_step_receipt").flatMap((r) => r.links.map((l) => l.rel))).toEqual(["STEP_OF", "STEP_OF", "STEP_OF"]);
    expect(JSON.stringify(credit)).not.toMatch(/QUALITY_HOLD|RECOVERY_GAP|LOT-5A-0412|BKP-/);
    expect(after.records.some((r) => r.record_type === "instruction")).toBe(false);
    expect(after.records.filter((r) => r.record_type === "writeback_step_receipt").every((r) => r.payload.step_status === "BLOCKED" && r.payload.attempt_count === 0)).toBe(true);
    expect(decideProposal(WORLD, state, bind("PER-014"), "PROP-0412-01", "DENIED")).toMatchObject({ ok: false, code: "ALREADY_DECIDED" });
  });

  it("counts a lot as released only through a RELEASES link from a Release Authorization", () => {
    // The fixture's Release Authorization arrives after the branch head. Two variants bring it
    // inside the cutoff: one names the lot with RELEASES, the other only mentions it.
    const withRelease = (rel: string): typeof WORLD => ({
      ...WORLD,
      records: WORLD.records.map((r) =>
        r.record_id === "RA-5A-0412"
          ? { ...r, clocks: { ...r.clocks, effective_at_utc: T("15:00:00"), recorded_at_utc: T("15:00:00"), ingested_at_utc: T("15:00:00") }, links: [{ rel, to: "LOT-5A-0412" }] }
          : r),
    });
    const outcome = (rel: string) => {
      const world = withRelease(rel);
      const state = createMockState();
      const ctx = bindContext(world, { site_id: "REFA", branch_id: LIVE, actor_id: "PER-014", requested_cutoff_utc: HEAD });
      const before = buildSnapshot(world, state, ctx).records.find((r) => r.record_id === "PROP-0412-01")!;
      expect(decideProposal(world, state, ctx, "PROP-0412-01", "APPROVED")).toMatchObject({ ok: true });
      const receipt = buildSnapshot(world, state, ctx).records.find((r) => r.record_id === "RCPT-PROP-0412-01")!;
      return { check: before.computed.release_authorization_check, codes: receipt.payload.blocked_reason_codes };
    };
    expect(outcome("RELEASES")).toEqual({ check: "PRESENT", codes: ["WRITEBACK_PAUSED"] });
    expect(outcome("MENTIONS")).toEqual({ check: "NOT_ISSUED", codes: ["WRITEBACK_PAUSED", "PRECONDITION_NOT_MET"] });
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

  it("has no proposal that an agent approved and no write target at OT levels 0 to 2", () => {
    for (const r of WORLD.records.filter((x) => x.record_type === "action_proposal")) {
      const targets = r.payload.writeback_targets as string[];
      expect(targets.includes("ot_historian")).toBe(false);
      if (r.payload.authority_class === "PROHIBITED") expect(targets).toEqual([]);
    }
    expect(WORLD.records.some((r) => r.record_type === "action_authorization")).toBe(false);
  });

  it("keeps the three authorization checks separate", () => {
    const p = snap("PER-014").records.find((r) => r.record_id === "PROP-0412-01")!;
    expect(p.computed).toMatchObject({ access_grant_check: "PRESENT", release_authorization_check: "NOT_ISSUED", operational_permit_check: "PRESENT" });
    const credit = snap("PER-018").records.find((r) => r.record_id === "PROP-0412-01")!;
    expect(credit.computed).toMatchObject({ access_grant_check: "UNRESOLVED", release_authorization_check: "UNRESOLVED", operational_permit_check: "UNRESOLVED" });
  });
});

describe("Crosswalk review", () => {
  it("lets only IDENTITY_STEWARD accept or reject", () => {
    const state = createMockState();
    expect(decideCrosswalk(WORLD, state, bind("PER-014"), "CWA-0003", "ACCEPTED")).toMatchObject({ ok: false, code: "NOT_STEWARD" });
    expect(decideCrosswalk(WORLD, state, bind("PER-009"), "CWA-0003", "ACCEPTED")).toMatchObject({ ok: false, code: "UNRESOLVED" });
    expect(decideCrosswalk(WORLD, state, bind("PER-001"), "CWA-0003", "ACCEPTED")).toMatchObject({ ok: true });
    const after = buildSnapshot(WORLD, state, bind("PER-001")).records.find((r) => r.record_id === "CWA-0003")!;
    expect(after.payload.status).toBe("ACCEPTED");
    expect(decideCrosswalk(WORLD, state, bind("PER-001"), "CWA-0003", "REJECTED")).toMatchObject({ ok: false, code: "ALREADY_DECIDED" });
  });

  it("records the steward who decided, whoever reads the assertion later", () => {
    const state = createMockState();
    expect(decideCrosswalk(WORLD, state, bind("PER-001"), "CWA-0003", "ACCEPTED")).toMatchObject({ ok: true });
    const seenByCommercial = buildSnapshot(WORLD, state, bind("PER-014")).records.find((r) => r.record_id === "CWA-0003")!;
    expect(seenByCommercial.payload).toMatchObject({ status: "ACCEPTED", steward_ref: "PER-001" });
  });

  it("keeps a decision out of past views and out of other branches, and refuses one in a past view", () => {
    const state = createMockState();
    expect(decideCrosswalk(WORLD, state, bind("PER-001", T("14:00:00")), "CWA-0003", "ACCEPTED")).toMatchObject({ ok: false, code: "NOT_AT_BRANCH_HEAD" });
    const statusOf = (cutoff: string, branch: string) =>
      buildSnapshot(WORLD, state, bind("PER-001", cutoff, branch)).records.find((r) => r.record_id === "CWA-0003")!.payload.status;
    expect(statusOf(HEAD, LIVE)).toBe("PROPOSED");
    expect(decideCrosswalk(WORLD, state, bind("PER-001"), "CWA-0003", "REJECTED")).toMatchObject({ ok: true });
    expect(statusOf(HEAD, LIVE)).toBe("REJECTED");
    expect(statusOf(T("15:29:59"), LIVE)).toBe("PROPOSED");
    expect(statusOf(HEAD, "whatif-hold-tk301")).toBe("PROPOSED");
    expect(decideCrosswalk(WORLD, state, bind("PER-001", HEAD, "whatif-hold-tk301"), "CWA-0003", "ACCEPTED")).toMatchObject({ ok: true });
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

describe("branch comparison", () => {
  it("reads both branches at the same bound cutoff and marks a hidden cell UNRESOLVED", () => {
    const state = createMockState();
    const manager = compareBranches(WORLD, state, bind("PER-014"), "whatif-hold-tk301");
    expect(manager.status).toBe("RESOLVED");
    if (manager.status !== "RESOLVED") return;
    expect(manager.value.rows.map((r) => r.left.status)).toEqual(["RESOLVED", "RESOLVED", "RESOLVED"]);
    const scheduler = compareBranches(WORLD, state, bind("PER-021"), "whatif-hold-tk301");
    if (scheduler.status !== "RESOLVED") throw new Error("expected a comparison");
    expect(JSON.stringify(scheduler.value.rows[1].left)).toBe('{"status":"UNRESOLVED"}');
    expect(compareBranches(WORLD, state, bind("PER-018"), "whatif-hold-tk301")).toEqual({ status: "UNRESOLVED" });
  });
});
