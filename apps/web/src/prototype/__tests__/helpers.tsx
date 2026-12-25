import { isValidElement, type ReactElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import type { ContextBinding, ContextRequest, Snapshot } from "../contracts";
import { buildWorldFixture, type WorldFixture } from "../fixtures/buildWorldFixture";
import { buildGraphProjection } from "../graph";
import { bindContext, buildSnapshot, createMockState, type MockState } from "../mockServer";
import { Shell, type ShellProps } from "../Shell";
import { VIEWS, type ViewId } from "../ui";
import type { Ctx } from "./oracle";

export const WORLD: WorldFixture = buildWorldFixture();
export const LIVE = "live-tar5a-early-8h";
export const WHATIF = "whatif-draft-01";
export const BASE = "wm2-baseline";
export const HARVEY = "scn-c-harvey-2017";
export const HEAD = "2028-04-02T15:30:00.000000Z";
export const T0 = "2028-04-01T05:00:00.000000Z";

/** A changed copy of the fixture world. The builder's output is never changed. */
export function variant(change: (world: WorldFixture) => void): WorldFixture {
  const world = buildWorldFixture();
  change(world);
  return world;
}

export function bind(actor: string, cutoff: string = HEAD, branch: string = LIVE, world: WorldFixture = WORLD): ContextBinding {
  const request: ContextRequest = { site_id: "REFA", branch_id: branch, actor_id: actor, requested_cutoff_utc: cutoff };
  return bindContext(world, request);
}

export function snap(actor: string, cutoff: string = HEAD, branch: string = LIVE, state: MockState = createMockState(), world: WorldFixture = WORLD): Snapshot {
  return buildSnapshot(world, state, bind(actor, cutoff, branch, world));
}

export function renderView(snapshot: Snapshot, view: ViewId, focus: string | null = null, extra: Partial<ShellProps> = {}): string {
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
      {...extra}
    />,
  );
}

export function renderAllViews(snapshot: Snapshot, extra: Partial<ShellProps> = {}): string {
  return VIEWS.map((v) => renderView(snapshot, v.id, null, extra)).join("\n");
}

/** Every combination of persona, branch and cutoff choice in the fixture. */
export function allContexts(world: WorldFixture = WORLD): Ctx[] {
  const out: Ctx[] = [];
  for (const persona of world.personas) {
    for (const branch of world.branches) {
      for (const choice of world.cutoff_choices[branch.branch_id] ?? []) {
        out.push({ actor: persona.actor_id, branch: branch.branch_id, cutoff: choice.cutoff_utc });
      }
    }
  }
  return out;
}

/**
 * Every React element a node renders to, without a browser. A function component is called with
 * its props. A component that uses hooks cannot be called outside a render and is left unexpanded.
 */
export function elementsOf(node: ReactNode, out: ReactElement[] = []): ReactElement[] {
  if (Array.isArray(node)) {
    node.forEach((child) => elementsOf(child as ReactNode, out));
    return out;
  }
  if (!isValidElement(node)) return out;
  out.push(node);
  const props = node.props as Record<string, unknown>;
  if (typeof node.type === "function") {
    try {
      elementsOf((node.type as (p: unknown) => ReactNode)(props), out);
    } catch {
      // Hooks need a render. The element itself is already in the list.
    }
  } else {
    elementsOf(props.children as ReactNode, out);
  }
  return out;
}

/** The visible text of an element: its string children, joined. */
export function textOf(node: ReactNode): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map((child) => textOf(child as ReactNode)).join("");
  if (isValidElement(node)) return textOf((node.props as { children?: ReactNode }).children);
  return "";
}

/** The part of a page between two markers. Fails loudly when a marker is missing. */
export function between(html: string, start: string, end?: string): string {
  const from = html.indexOf(start);
  if (from < 0) throw new Error(`marker not found: ${start}`);
  const to = end === undefined ? -1 : html.indexOf(end, from + start.length);
  return to < 0 ? html.slice(from) : html.slice(from, to);
}
