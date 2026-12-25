import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createMockAdapters, type Adapters } from "./adapters";
import type { BranchComparison, ContextRequest, DeepLink, Lookup, Snapshot } from "./contracts";
import type { GraphProjection } from "./graph";
import { Shell } from "./Shell";
import { VIEWS, type ViewId } from "./ui";

const DEFAULT_REQUEST: ContextRequest = {
  site_id: "REFA",
  branch_id: "live-tar5a-early-8h",
  actor_id: "PER-014",
  requested_cutoff_utc: "2028-04-02T15:30:00.000000Z",
};

interface Route {
  view: ViewId;
  focus: string | null;
  request: ContextRequest;
}

function parseHash(hash: string): Route {
  const [path, query = ""] = hash.replace(/^#\/?/, "").split("?");
  const params = new URLSearchParams(query);
  return {
    view: VIEWS.find((v) => v.id === path)?.id ?? "chain",
    focus: params.get("focus"),
    request: {
      site_id: params.get("site_id") ?? DEFAULT_REQUEST.site_id,
      branch_id: params.get("branch_id") ?? DEFAULT_REQUEST.branch_id,
      actor_id: params.get("actor_id") ?? DEFAULT_REQUEST.actor_id,
      requested_cutoff_utc: params.get("cutoff_utc") ?? DEFAULT_REQUEST.requested_cutoff_utc,
    },
  };
}

function toHash(route: Route): string {
  const params = new URLSearchParams({
    site_id: route.request.site_id,
    branch_id: route.request.branch_id,
    actor_id: route.request.actor_id,
    cutoff_utc: route.request.requested_cutoff_utc,
  });
  if (route.focus) params.set("focus", route.focus);
  return `#/${route.view}?${params.toString()}`;
}

export function PrototypeApp({ adapters: injected }: { adapters?: Adapters }) {
  const adapters = useMemo(() => injected ?? createMockAdapters(), [injected]);
  const [route, setRoute] = useState<Route>(() => parseHash(window.location.hash));
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [projection, setProjection] = useState<GraphProjection | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [handOff, setHandOff] = useState<DeepLink | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [compareWith, setCompareWith] = useState("");
  const [comparison, setComparison] = useState<Lookup<BranchComparison> | null>(null);
  // A late response for an earlier branch, role or cutoff must never replace the current view.
  const generation = useRef(0);

  const load = useCallback(async (request: ContextRequest) => {
    const gen = ++generation.current;
    try {
      const context = await adapters.world.bindContext(request);
      const [snap, graph] = await Promise.all([adapters.bundle.snapshot(context), adapters.graph.graphProjection(context)]);
      if (gen !== generation.current) return;
      setSnapshot(snap);
      setProjection(graph);
      setError(null);
    } catch (err) {
      if (gen !== generation.current) return;
      setSnapshot(null);
      setProjection(null);
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [adapters]);

  useEffect(() => {
    const onHash = () => setRoute(parseHash(window.location.hash));
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const requestKey = JSON.stringify(route.request);
  useEffect(() => {
    // Remove the previous results in the same step that starts the new request.
    setSnapshot(null);
    setProjection(null);
    setComparison(null);
    setCompareWith("");
    setNotice(null);
    setHandOff(null);
    void load(route.request);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [requestKey, load]);

  function navigate(next: { view?: ViewId; focus?: string | null; request?: Partial<ContextRequest> }) {
    const merged: Route = { view: next.view ?? route.view, focus: next.focus ?? null, request: { ...route.request, ...next.request } };
    window.location.hash = toHash(merged);
    setRoute(merged);
  }

  async function act(run: () => Promise<{ ok: boolean; message?: string }>, done: string) {
    const gen = generation.current;
    const request = route.request;
    const outcome = await run();
    // The reader changed branch, role or cutoff while the decision was in flight. The new view
    // loads its own data, so this answer must not replace it.
    if (gen !== generation.current) return;
    setNotice(outcome.ok ? done : outcome.message ?? "The server refused the decision.");
    await load(request);
  }

  if (error) {
    return (
      <main className="proto-main">
        <div className="alert-error" role="alert">{error}</div>
        <button type="button" className="btn-secondary" onClick={() => navigate({ view: "chain", request: DEFAULT_REQUEST })}>Return to the default context</button>
      </main>
    );
  }
  if (!snapshot || !projection) return <main className="proto-main"><p role="status">Binding the context…</p></main>;
  const ctx = snapshot.context;

  return (
    <Shell
      snapshot={snapshot}
      projection={projection}
      view={route.view}
      focus={route.focus}
      handOffLink={handOff}
      notice={notice}
      comparison={comparison}
      compareWith={compareWith}
      onNavigate={(view, focus) => navigate({ view, focus: focus ?? null })}
      onContext={(request) => navigate({ request })}
      onHandOff={setHandOff}
      onDecideProposal={(id, decision) => void act(() => adapters.live.decideProposal(ctx, id, decision), `Recorded ${decision} for ${id}. The decision trail is below the proposal.`)}
      onDecideCrosswalk={(id, decision) => void act(() => adapters.live.decideCrosswalk(ctx, id, decision), `Recorded ${decision} for ${id}.`)}
      onCompare={(branchId) => {
        setCompareWith(branchId);
        if (!branchId) return setComparison(null);
        const gen = generation.current;
        void adapters.live.compareBranches(ctx, branchId).then(
          (result) => { if (gen === generation.current) setComparison(result); },
          (err: unknown) => { if (gen === generation.current) setError(err instanceof Error ? err.message : String(err)); },
        );
      }}
    />
  );
}
