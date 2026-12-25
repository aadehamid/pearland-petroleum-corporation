import { describe, expect, it } from "vitest";
import { UNRESOLVED } from "../contracts";
import { bindContext, buildSnapshot, createMockState, resolveRecord } from "../mockServer";
import { allContexts, containsId, escapeHtml, HEAD, notAdmitted, renderAllViews, snap, stringLeaves, WORLD } from "./helpers";

const CONTEXTS = allContexts();
const FORBIDDEN_TOKENS = ["hidden_truth", "pearland-petroleum-hidden", "r25_holdout\":true", "include_r25_holdout\":true"];

/**
 * One documented exemption. A Crosswalk Assertion exists to show a native identifier and the
 * canonical reference it maps to. A reader who holds the identity_crosswalk grant therefore sees
 * those identifiers, and nothing else about the record they name.
 */
function crosswalkIdentifiers(snapshot: ReturnType<typeof snap>): Set<string> {
  const ids = new Set<string>();
  for (const r of snapshot.records) {
    if (r.record_type === "crosswalk_assertion") ids.add(String(r.payload.canonical_ref));
  }
  return ids;
}

/**
 * Application text that is on the page when the server holds no record at all: headings, stage
 * names, legends, the sibling registry. Text found here is part of the app, not part of a record.
 */
function chromeText(actor: string, branch: string, cutoff: string): string {
  const empty = { ...WORLD, records: [] };
  const snapshot = buildSnapshot(empty, createMockState(), bindContext(empty, { site_id: "REFA", branch_id: branch, actor_id: actor, requested_cutoff_utc: cutoff }));
  return JSON.stringify(snapshot) + renderAllViews(snapshot);
}

describe("no leak across every persona, branch and cutoff", () => {
  it("covers every persona on every branch at every cutoff choice", () => {
    expect(CONTEXTS.length).toBe(WORLD.personas.length * Object.values(WORLD.cutoff_choices).reduce((n, c) => n + c.length, 0));
    expect(CONTEXTS.length).toBeGreaterThan(60);
  });

  it("keeps every record that is not admitted out of the server response and out of the rendered pages", () => {
    const leaks: string[] = [];
    for (const c of CONTEXTS) {
      const snapshot = snap(c.actor, c.cutoff, c.branch);
      const json = JSON.stringify(snapshot);
      const html = renderAllViews(snapshot);
      const exempt = crosswalkIdentifiers(snapshot);
      const admittedText = JSON.stringify(WORLD.records.filter((r) => snapshot.records.some((a) => a.record_id === r.record_id))) + chromeText(c.actor, c.branch, c.cutoff);
      for (const record of notAdmitted(snapshot)) {
        if (!exempt.has(record.record_id)) {
          if (containsId(json, record.record_id)) leaks.push(`${c.actor} ${c.branch} ${c.cutoff}: id ${record.record_id} in response`);
          if (containsId(html, record.record_id)) leaks.push(`${c.actor} ${c.branch} ${c.cutoff}: id ${record.record_id} in page`);
        }
        for (const text of new Set(stringLeaves(record.payload))) {
          if (text.length < 10 || admittedText.includes(text)) continue;
          if (json.includes(text)) leaks.push(`${c.actor} ${c.branch} ${c.cutoff}: text of ${record.record_id} in response: ${text}`);
          if (html.includes(text) || html.includes(escapeHtml(text))) leaks.push(`${c.actor} ${c.branch} ${c.cutoff}: text of ${record.record_id} in page: ${text}`);
        }
      }
    }
    expect(leaks.slice(0, 20)).toEqual([]);
  });

  it("admits each evidence statement on an Option only with its basis record", () => {
    let dropped = 0;
    for (const c of CONTEXTS) {
      const snapshot = snap(c.actor, c.cutoff, c.branch);
      const ids = new Set(snapshot.records.map((r) => r.record_id));
      for (const option of snapshot.records.filter((r) => r.record_type === "option")) {
        const raw = WORLD.records.find((r) => r.record_id === option.record_id)!;
        for (const key of ["evidence_for", "evidence_against"] as const) {
          const shown = option.payload[key] as Array<{ basis: string }>;
          for (const item of shown) expect(ids.has(item.basis)).toBe(true);
          dropped += (raw.payload[key] as unknown[]).length - shown.length;
        }
      }
    }
    expect(dropped).toBeGreaterThan(0);
    const credit = snap("PER-018");
    expect(JSON.stringify(credit) + renderAllViews(credit)).not.toContain("QUALITY_HOLD");
  });

  it("never returns a post-cutoff, r25_holdout or other-branch canary", () => {
    const canaries = new Set<string>();
    for (const record of WORLD.records) for (const text of stringLeaves(record.payload)) if (/CANARY/.test(text)) canaries.add(text);
    expect(canaries.size).toBeGreaterThanOrEqual(5);
    for (const c of CONTEXTS) {
      const snapshot = snap(c.actor, c.cutoff, c.branch);
      const out = JSON.stringify(snapshot) + renderAllViews(snapshot);
      for (const canary of canaries) {
        const owner = WORLD.records.find((r) => stringLeaves(r.payload).includes(canary))!;
        const visible = snapshot.records.some((r) => r.record_id === owner.record_id);
        if (!visible) expect(out.includes(canary), `${canary} for ${c.actor} at ${c.cutoff} on ${c.branch}`).toBe(false);
      }
      // No fixture cutoff reaches the post-cutoff, holdout or Harvey records from the live branch.
      if (c.branch === "live-tar5a-early-8h") expect(/CANARY/.test(out)).toBe(false);
    }
  });

  it("admits no record ingested after the bound cutoff and no r25_holdout record", () => {
    const holdout = new Set(WORLD.records.filter((r) => r.split === "r25_holdout").map((r) => r.record_id));
    expect(holdout.size).toBeGreaterThan(0);
    for (const c of CONTEXTS) {
      const snapshot = snap(c.actor, c.cutoff, c.branch);
      expect(snapshot.context.include_r25_holdout).toBe(false);
      for (const r of snapshot.records) {
        expect(r.clocks.ingested_at_utc <= snapshot.context.cutoff_utc, `${r.record_id} at ${c.cutoff}`).toBe(true);
        expect(holdout.has(r.record_id)).toBe(false);
        expect("split" in r).toBe(false);
      }
    }
  });

  it("carries no hidden field name or hidden credential name anywhere", () => {
    const fixture = JSON.stringify(WORLD);
    for (const token of FORBIDDEN_TOKENS) expect(fixture.includes(token)).toBe(false);
    for (const c of CONTEXTS) {
      const snapshot = snap(c.actor, c.cutoff, c.branch);
      const out = JSON.stringify(snapshot) + renderAllViews(snapshot);
      for (const token of FORBIDDEN_TOKENS) expect(out.includes(token)).toBe(false);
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

  it("renders a stage with nothing to show as the UNRESOLVED box with no count or name", () => {
    const credit = snap("PER-018");
    const stage1 = credit.chain.find((s) => s.stage === 1)!;
    expect(JSON.stringify(stage1.records)).toBe('{"status":"UNRESOLVED"}');
    const html = renderAllViews(credit);
    expect(html).toContain('data-state="UNRESOLVED"');
    expect(html).not.toContain("EVT-TAR5A-0001");
  });

  it("separates UNKNOWN from UNRESOLVED for the last question", () => {
    const learn = (actor: string) => snap(actor, HEAD).questions.find((q) => q.key === "learn")!.state;
    expect(learn("PER-014")).toBe("UNKNOWN");
    expect(learn("PER-009")).toBe("UNRESOLVED");
  });
});
