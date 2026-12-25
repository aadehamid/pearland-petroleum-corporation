import { useEffect, useMemo, useRef, useState } from "react";
import { createMockAdapters, type Adapters } from "./adapters";
import { assertionDecided, decideAndReload, DEFAULT_REQUEST, latestOnly, loadView, noticeFor, parseHash, proposalDecided, toHash, type LoadedView, type Route } from "./appState";
import type { BranchComparison, ContextRequest, DecisionOutcome, DeepLink, Lookup, Snapshot } from "./contracts";
import { BindingShell, Shell } from "./Shell";
import type { ViewId } from "./ui";

export function PrototypeApp({ adapters: injected }: { adapters?: Adapters }) {
  const adapters = useMemo(() => injected ?? createMockAdapters(), [injected]);
  const [route, setRoute] = useState<Route>(() => parseHash(window.location.hash));
  // The prototype sign-in. It stays in memory and never enters the address.
  const [actorId, setActorId] = useState(DEFAULT_REQUEST.actor_id);
  const [loaded, setLoaded] = useState<LoadedView | null>(null);
  const [handOff, setHandOff] = useState<DeepLink | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [noticeOk, setNoticeOk] = useState(true);
  const [decided, setDecided] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [compareWith, setCompareWith] = useState("");
  const [comparison, setComparison] = useState<Lookup<BranchComparison> | null>(null);
  // Each slot has its own request number. A late response for an earlier branch, role, cutoff or
  // comparison never replaces the current one, and clearing a slot cancels what was in flight.
  const view = useRef(latestOnly<LoadedView>(setLoaded, () => setLoaded({ status: "UNRESOLVED" }))).current;
  const compare = useRef(latestOnly<Lookup<BranchComparison>>(setComparison, () => setComparison({ status: "UNRESOLVED" }))).current;

  useEffect(() => {
    const onHash = () => setRoute(parseHash(window.location.hash));
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const request: ContextRequest = useMemo(
    () => ({ site_id: route.site_id, branch_id: route.branch_id, actor_id: actorId, requested_cutoff_utc: route.requested_cutoff_utc }),
    [route.site_id, route.branch_id, route.requested_cutoff_utc, actorId],
  );

  const current = useRef(request);
  current.current = request;

  useEffect(() => {
    // Starting the request removes the previous results in the same step, so the screen never
    // shows one role's data under another role's context.
    compare.start(null);
    setCompareWith("");
    setNotice(null);
    setDecided(null);
    setBusy(false);
    setHandOff(null);
    view.start(() => loadView(adapters, request));
  }, [request, adapters, view, compare]);

  function navigate(next: { view?: ViewId; focus?: string | null; request?: Partial<ContextRequest> }) {
    const { actor_id: nextActor, ...context } = next.request ?? {};
    const merged: Route = { ...route, ...context, view: next.view ?? route.view, focus: next.focus ?? null };
    if (nextActor !== undefined) setActorId(nextActor);
    window.location.hash = toHash(merged);
    setRoute(merged);
  }

  function decide(target: "proposal" | "assertion", recordId: string, send: () => Promise<DecisionOutcome>, isRecorded: (snapshot: Snapshot) => boolean) {
    const asked = request;
    setBusy(true);
    setNotice(null);
    view.refresh(async () => {
      // A failed request is settled by reading the record again, before any retry is offered.
      const { view: next, report } = await decideAndReload(adapters, asked, recordId, send, isRecorded);
      // The reader changed branch, role or cutoff while the decision was in flight. The new view
      // loads its own data, so this answer must not touch it.
      if (asked === current.current) {
        const shown = noticeFor(target, report);
        setDecided(shown.decided);
        setNotice(shown.notice);
        setNoticeOk(shown.ok);
        setBusy(false);
        compare.start(null);
        setCompareWith("");
      }
      return next;
    });
  }

  const openDefault = () => { setActorId(DEFAULT_REQUEST.actor_id); navigate({ view: "chain", request: DEFAULT_REQUEST }); };
  if (loaded === null) return <BindingShell state="BINDING" onRetry={() => undefined} onDefault={openDefault} />;
  if (loaded.status === "UNRESOLVED") {
    return <BindingShell state="UNRESOLVED" onRetry={() => view.start(() => loadView(adapters, request))} onDefault={openDefault} />;
  }
  const { snapshot, projection } = loaded;
  const ctx = snapshot.context;

  return (
    <Shell
      snapshot={snapshot}
      projection={projection}
      view={route.view}
      focus={route.focus}
      handOffLink={handOff}
      notice={notice}
      noticeOk={noticeOk}
      decided={decided}
      busy={busy}
      comparison={comparison}
      compareWith={compareWith}
      onNavigate={(nextView, focus) => navigate({ view: nextView, focus: focus ?? null })}
      onContext={(partial) => navigate({ request: partial })}
      onHandOff={setHandOff}
      onDecideProposal={(id, decision) => decide("proposal", id, () => adapters.live.decideProposal(ctx, id, decision), (s) => proposalDecided(s, id))}
      onDecideCrosswalk={(id, decision) => decide("assertion", id, () => adapters.live.decideCrosswalk(ctx, id, decision), (s) => assertionDecided(s, id))}
      onCompare={(branchId) => {
        setCompareWith(branchId);
        // The old table goes at once. Only the newest comparison may fill the panel, and choosing
        // no branch cancels a comparison that is still in flight.
        compare.start(branchId ? () => adapters.live.compareBranches(ctx, branchId) : null);
      }}
    />
  );
}
