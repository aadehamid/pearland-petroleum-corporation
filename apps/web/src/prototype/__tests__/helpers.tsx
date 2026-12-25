import { renderToStaticMarkup } from "react-dom/server";
import type { ContextBinding, ContextRequest, Envelope, Snapshot } from "../contracts";
import { buildWorldFixture, type WorldFixture } from "../fixtures/buildWorldFixture";
import { buildGraphProjection } from "../graph";
import { bindContext, buildSnapshot, createMockState, type MockState } from "../mockServer";
import { Shell } from "../Shell";
import { VIEWS, type ViewId } from "../ui";

export const WORLD: WorldFixture = buildWorldFixture();
export const LIVE = "live-tar5a-early-8h";
export const HEAD = "2028-04-02T15:30:00.000000Z";

export function bind(actor: string, cutoff: string = HEAD, branch: string = LIVE): ContextBinding {
  const request: ContextRequest = { site_id: "REFA", branch_id: branch, actor_id: actor, requested_cutoff_utc: cutoff };
  return bindContext(WORLD, request);
}

export function snap(actor: string, cutoff: string = HEAD, branch: string = LIVE, state: MockState = createMockState()): Snapshot {
  return buildSnapshot(WORLD, state, bind(actor, cutoff, branch));
}

export function renderView(snapshot: Snapshot, view: ViewId, focus: string | null = null): string {
  const noop = () => undefined;
  return renderToStaticMarkup(
    <Shell
      snapshot={snapshot}
      projection={buildGraphProjection(snapshot)}
      view={view}
      focus={focus}
      handOffLink={null}
      notice={null}
      comparison={null}
      compareWith=""
      onNavigate={noop}
      onContext={noop}
      onHandOff={noop}
      onDecideProposal={noop}
      onDecideCrosswalk={noop}
      onCompare={noop}
    />,
  );
}

export function renderAllViews(snapshot: Snapshot): string {
  return VIEWS.map((v) => renderView(snapshot, v.id)).join("\n");
}

/** Every combination of persona, branch and cutoff choice in the fixture. */
export function allContexts(): Array<{ actor: string; branch: string; cutoff: string }> {
  const out: Array<{ actor: string; branch: string; cutoff: string }> = [];
  for (const persona of WORLD.personas) {
    for (const branch of WORLD.branches) {
      for (const choice of WORLD.cutoff_choices[branch.branch_id] ?? []) {
        out.push({ actor: persona.actor_id, branch: branch.branch_id, cutoff: choice.cutoff_utc });
      }
    }
  }
  return out;
}

export function stringLeaves(value: unknown, out: string[] = []): string[] {
  if (typeof value === "string") out.push(value);
  else if (Array.isArray(value)) value.forEach((v) => stringLeaves(v, out));
  else if (value && typeof value === "object") Object.values(value).forEach((v) => stringLeaves(v, out));
  return out;
}

export function escapeHtml(text: string): string {
  return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#x27;");
}

/** True when `needle` occurs in `haystack` as a whole identifier, not as part of a longer one. */
export function containsId(haystack: string, needle: string): boolean {
  const escaped = needle.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return new RegExp(`(?<![A-Za-z0-9_.-])${escaped}(?![A-Za-z0-9_-])`).test(haystack);
}

export function notAdmitted(snapshot: Snapshot): Envelope[] {
  const admitted = new Set(snapshot.records.map((r) => r.record_id));
  return WORLD.records.filter((r) => !admitted.has(r.record_id));
}
