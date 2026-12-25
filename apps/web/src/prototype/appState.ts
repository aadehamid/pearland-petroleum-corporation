// State rules for the prototype frame that need no browser: the address, the load step and
// the rule that only the newest request may fill a view.

import type { Adapters } from "./adapters";
import { ContextUnresolvedError, type ContextRequest, type DecisionOutcome, type Snapshot } from "./contracts";
import type { GraphProjection } from "./graph";
import { VIEWS, type ViewId } from "./ui";

/** The context the prototype opens with. The actor is the prototype sign-in, held in memory. */
export const DEFAULT_REQUEST: ContextRequest = {
  site_id: "REFA",
  branch_id: "live-forward-01",
  actor_id: "PER-014",
  requested_cutoff_utc: "2028-04-02T15:30:00.000000Z",
};

/** What the address holds. The actor is never part of it, so a link cannot choose a role. */
export interface Route {
  view: ViewId;
  focus: string | null;
  site_id: string;
  branch_id: string;
  requested_cutoff_utc: string;
}

export function parseHash(hash: string): Route {
  const [path, query = ""] = hash.replace(/^#\/?/, "").split("?");
  const params = new URLSearchParams(query);
  return {
    view: VIEWS.find((v) => v.id === path)?.id ?? "chain",
    focus: params.get("focus"),
    site_id: params.get("site_id") ?? DEFAULT_REQUEST.site_id,
    branch_id: params.get("branch_id") ?? DEFAULT_REQUEST.branch_id,
    requested_cutoff_utc: params.get("cutoff_utc") ?? DEFAULT_REQUEST.requested_cutoff_utc,
  };
}

export function toHash(route: Route): string {
  const params = new URLSearchParams({ site_id: route.site_id, branch_id: route.branch_id, cutoff_utc: route.requested_cutoff_utc });
  if (route.focus) params.set("focus", route.focus);
  return `#/${route.view}?${params.toString()}`;
}

export type LoadedView = { status: "READY"; snapshot: Snapshot; projection: GraphProjection } | { status: "UNRESOLVED" };

/**
 * Binds the context and reads the view data. Any refusal gives the one UNRESOLVED answer with no
 * other key, so a refused context shows no data and no reason.
 */
export async function loadView(adapters: Adapters, request: ContextRequest): Promise<LoadedView> {
  try {
    const context = await adapters.world.bindContext(request);
    const [snapshot, projection] = await Promise.all([adapters.bundle.snapshot(context), adapters.graph.graphProjection(context)]);
    return { status: "READY", snapshot, projection };
  } catch {
    return { status: "UNRESOLVED" };
  }
}

/**
 * Reads the view like loadView, and keeps a failed read apart from a refusal. A context the server
 * refuses gives the UNRESOLVED answer. A read that fails for any other reason throws, so the
 * caller knows that it learned nothing.
 */
export async function readView(adapters: Adapters, request: ContextRequest): Promise<LoadedView> {
  let context;
  try {
    context = await adapters.world.bindContext(request);
  } catch (error) {
    if (error instanceof ContextUnresolvedError) return { status: "UNRESOLVED" };
    throw error;
  }
  const [snapshot, projection] = await Promise.all([adapters.bundle.snapshot(context), adapters.graph.graphProjection(context)]);
  return { status: "READY", snapshot, projection };
}

/** What the frame reports after a decision request. `record_id` is the proposal or assertion decided. */
export type DecisionReport =
  | { kind: "RECORDED"; record_id: string }
  | { kind: "REFUSED"; record_id: string; message: string }
  /** The request failed and the record read afterwards shows the decision. There is nothing to retry. */
  | { kind: "FAILED_RECORDED"; record_id: string }
  /** The request failed and the record read afterwards shows no decision. The reader may decide again. */
  | { kind: "FAILED_NOT_RECORDED"; record_id: string }
  /**
   * The request failed and no read settles what the server holds. Either the read made afterwards
   * failed too, or it succeeded and the record is not in it. The state of the decision is UNKNOWN.
   */
  | { kind: "FAILED_UNKNOWN"; record_id: string; why: "REREAD_FAILED" | "RECORD_NOT_IN_VIEW" };

/**
 * Sends one decision and then reads the view again. `view` is null when that read failed, and the
 * caller then keeps what it shows and offers no decision until a read succeeds. When the request
 * fails, only a read that succeeds and holds the record says what the server recorded.
 */
export async function decideAndReload(
  adapters: Adapters,
  request: ContextRequest,
  recordId: string,
  send: () => Promise<DecisionOutcome>,
  isRecorded: (snapshot: Snapshot) => boolean,
): Promise<{ view: LoadedView | null; report: DecisionReport }> {
  let outcome: DecisionOutcome | null = null;
  try {
    outcome = await send();
  } catch {
    outcome = null;
  }
  let view: LoadedView | null;
  try {
    view = await readView(adapters, request);
  } catch {
    view = null;
  }
  if (outcome?.ok) return { view, report: { kind: "RECORDED", record_id: recordId } };
  if (outcome) return { view, report: { kind: "REFUSED", record_id: recordId, message: outcome.message } };
  if (view === null) return { view, report: { kind: "FAILED_UNKNOWN", record_id: recordId, why: "REREAD_FAILED" } };
  if (view.status !== "READY" || !view.snapshot.records.some((r) => r.record_id === recordId)) {
    return { view, report: { kind: "FAILED_UNKNOWN", record_id: recordId, why: "RECORD_NOT_IN_VIEW" } };
  }
  return { view, report: { kind: isRecorded(view.snapshot) ? "FAILED_RECORDED" : "FAILED_NOT_RECORDED", record_id: recordId } };
}

const sameRequest = (a: ContextRequest, b: ContextRequest): boolean =>
  a.site_id === b.site_id && a.branch_id === b.branch_id && a.actor_id === b.actor_id && a.requested_cutoff_utc === b.requested_cutoff_utc;

export interface DecisionSettled {
  /** The context `view` was read for. */
  request: ContextRequest;
  /** Null when the read after the decision failed. The frame then keeps what it shows. */
  view: LoadedView | null;
  /** What to show for the decision. Null when the reader changed context while the write was in flight. */
  shown: ReturnType<typeof noticeFor> | null;
}

/**
 * One decision from request to screen state. `current` returns the context the reader is in now.
 * When the write completes after the reader changed branch, role or cutoff, the result belongs to
 * no screen: the function reads the current context afresh, after the write, and reports nothing
 * about the decision. The view that loaded during the write may predate it.
 */
export async function settleDecision(
  adapters: Adapters,
  asked: ContextRequest,
  current: () => ContextRequest,
  target: "proposal" | "assertion",
  recordId: string,
  send: () => Promise<DecisionOutcome>,
  isRecorded: (snapshot: Snapshot) => boolean,
): Promise<DecisionSettled> {
  const { view, report } = await decideAndReload(adapters, asked, recordId, send, isRecorded);
  const now = current();
  if (!sameRequest(asked, now)) return { request: now, view: await loadView(adapters, now), shown: null };
  return { request: asked, view, shown: noticeFor(target, report, view !== null) };
}

/** True when the snapshot shows a human decision on the proposal. */
export function proposalDecided(snapshot: Snapshot, proposalId: string): boolean {
  const status = snapshot.records.find((r) => r.record_id === proposalId)?.computed.status;
  return status === "APPROVED" || status === "DENIED";
}

/** True when the snapshot shows a steward decision on the assertion. */
export function assertionDecided(snapshot: Snapshot, assertionId: string): boolean {
  const status = snapshot.records.find((r) => r.record_id === assertionId)?.payload.status;
  return status === "ACCEPTED" || status === "REJECTED";
}

/** The sentence for a decision report that is not a recorded proposal decision. */
export function reportText(report: DecisionReport): string {
  switch (report.kind) {
    case "RECORDED": return `Recorded the decision for ${report.record_id}.`;
    case "REFUSED": return report.message;
    case "FAILED_RECORDED": return `The request failed after the server recorded the decision for ${report.record_id}. The record below shows it. Do not decide again.`;
    case "FAILED_NOT_RECORDED": return `The request failed. The view read afterwards shows no decision for ${report.record_id}. You can decide again.`;
    case "FAILED_UNKNOWN": return report.why === "REREAD_FAILED"
      ? `The request failed, and the read made afterwards failed too. Whether the server recorded a decision for ${report.record_id} is UNKNOWN. Read the view again before you decide.`
      : `The request failed, and ${report.record_id} is not in the view read afterwards. Whether the server recorded a decision for it is UNKNOWN.`;
  }
}

const STALE_VIEW = "The view could not be read again, so it still shows the state from before this request. Read the view again.";

/**
 * What the screen shows for a report. A proposal row stays expanded after any decision request,
 * and a recorded proposal decision is described by the row itself: the human decision, the
 * execution state and whether an Instruction exists. Every other report is one sentence.
 */
export function noticeFor(target: "proposal" | "assertion", report: DecisionReport, rereadOk = true): { decided: string | null; notice: string | null; ok: boolean; locked: boolean } {
  const ok = report.kind === "RECORDED" && rereadOk;
  // After a failed read the screen may be out of date. No decision is offered until a read succeeds.
  const locked = !rereadOk;
  const stale = rereadOk || report.kind === "FAILED_UNKNOWN" ? "" : ` ${STALE_VIEW}`;
  if (target === "assertion") return { decided: null, notice: reportText(report) + stale, ok, locked };
  return { decided: report.record_id, notice: ok ? null : reportText(report) + stale, ok, locked };
}

/**
 * Runs requests for one slot of the screen. Starting a request clears the slot at once, and only
 * the newest request may fill it. A late answer to an earlier request is dropped.
 */
export function latestOnly<T>(apply: (value: T | null) => void, onError: (error: unknown) => void = () => undefined) {
  let token = 0;
  const settle = (mine: number, run: () => Promise<T>) => {
    void run().then(
      (value) => { if (mine === token) apply(value); },
      (error: unknown) => { if (mine === token) onError(error); },
    );
  };
  return {
    start(run: (() => Promise<T>) | null): void {
      const mine = ++token;
      apply(null);
      if (!run) return;
      settle(mine, run);
    },
    /**
     * Reads the same slot again without clearing it first. For a reload after a decision in the
     * same context, where the earlier data belongs to the same reader. It follows the same rule:
     * a newer request wins.
     */
    refresh(run: () => Promise<T>): void {
      settle(++token, run);
    },
  };
}

/**
 * The answer slot of the Explorer's Cypher console. An answer belongs to the query that produced
 * it: editing the query clears the answer at once, and a reply that arrives for a query that is
 * no longer current is dropped. A failed query clears the slot.
 */
export function queryConsole<T>(apply: (answer: T | null) => void) {
  const slot = latestOnly<T>(apply, () => apply(null));
  return {
    edit(): void {
      slot.start(null);
    },
    run(query: () => Promise<T>): void {
      slot.start(query);
    },
  };
}
