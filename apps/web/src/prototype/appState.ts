// State rules for the prototype frame that need no browser: the address, the load step and
// the rule that only the newest request may fill a view.

import type { Adapters } from "./adapters";
import type { ContextRequest, DecisionOutcome, Snapshot } from "./contracts";
import type { GraphProjection } from "./graph";
import { VIEWS, type ViewId } from "./ui";

/** The context the prototype opens with. The actor is the prototype sign-in, held in memory. */
export const DEFAULT_REQUEST: ContextRequest = {
  site_id: "REFA",
  branch_id: "live-tar5a-early-8h",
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

/** What the frame reports after a decision request. `record_id` is the proposal or assertion decided. */
export type DecisionReport =
  | { kind: "RECORDED"; record_id: string }
  | { kind: "REFUSED"; record_id: string; message: string }
  /** The request failed and the record read afterwards shows the decision. There is nothing to retry. */
  | { kind: "FAILED_RECORDED"; record_id: string }
  /** The request failed and the record read afterwards shows no decision. The reader may decide again. */
  | { kind: "FAILED_NOT_RECORDED"; record_id: string };

/**
 * Sends one decision and then reads the view again. When the request fails, the record decides
 * what the reader is told: a retry is offered only when the server holds no decision.
 */
export async function decideAndReload(
  adapters: Adapters,
  request: ContextRequest,
  recordId: string,
  send: () => Promise<DecisionOutcome>,
  isRecorded: (snapshot: Snapshot) => boolean,
): Promise<{ view: LoadedView; report: DecisionReport }> {
  let outcome: DecisionOutcome | null = null;
  try {
    outcome = await send();
  } catch {
    outcome = null;
  }
  const view = await loadView(adapters, request);
  if (outcome?.ok) return { view, report: { kind: "RECORDED", record_id: recordId } };
  if (outcome) return { view, report: { kind: "REFUSED", record_id: recordId, message: outcome.message } };
  const recorded = view.status === "READY" && isRecorded(view.snapshot);
  return { view, report: { kind: recorded ? "FAILED_RECORDED" : "FAILED_NOT_RECORDED", record_id: recordId } };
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
    case "FAILED_NOT_RECORDED": return `The request failed and the server holds no decision for ${report.record_id}. Nothing changed. You can decide again.`;
  }
}

/**
 * What the screen shows for a report. A proposal row stays expanded after any decision request,
 * and a recorded proposal decision is described by the row itself: the human decision, the
 * execution state and whether an Instruction exists. Every other report is one sentence.
 */
export function noticeFor(target: "proposal" | "assertion", report: DecisionReport): { decided: string | null; notice: string | null; ok: boolean } {
  const ok = report.kind === "RECORDED";
  if (target === "assertion") return { decided: null, notice: reportText(report), ok };
  return { decided: report.record_id, notice: ok ? null : reportText(report), ok };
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
