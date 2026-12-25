// The application frame: SYNTHETIC ribbon, shared context bar, navigation and the active view.
// It is a pure function of its props.

import { chicagoProjection, formatUtcZ } from "./clock";
import type { BranchComparison, ContextBinding, ContextRequest, DeepLink, Lookup, Snapshot } from "./contracts";
import type { GraphProjection } from "./graph";
import { ContextUnresolved, HandOffPanel, PROVENANCE_CLASSES, VIEWS, type ViewId, type ViewProps } from "./ui";
import { Approvals } from "./views/Approvals";
import { Branches } from "./views/Branches";
import { Crosswalk } from "./views/Crosswalk";
import { Explorer } from "./views/Explorer";
import { IceDiagnostics } from "./views/IceDiagnostics";
import { MissionCommand } from "./views/MissionCommand";
import { Resilience } from "./views/Resilience";
import { Siblings } from "./views/Siblings";

export interface ShellProps {
  snapshot: Snapshot;
  projection: GraphProjection;
  view: ViewId;
  focus: string | null;
  handOffLink: DeepLink | null;
  notice: string | null;
  /** False when the notice reports a refusal or a failed request. */
  noticeOk?: boolean;
  /** The proposal whose decision was just requested. Its row stays expanded. */
  decided?: string | null;
  /** A decision request is in flight. Decision controls are disabled until it settles. */
  busy?: boolean;
  /** A read after a decision request failed. The frame says so and offers the read again. */
  locked?: boolean;
  onReread?: () => void;
  comparison: Lookup<BranchComparison> | null;
  compareWith: string;
  onNavigate: (view: ViewId, focus?: string) => void;
  onContext: (request: Partial<ContextRequest>) => void;
  onHandOff: (link: DeepLink | null) => void;
  onDecideProposal: (proposalId: string, decision: "APPROVED" | "DENIED") => void;
  onDecideCrosswalk: (assertionId: string, decision: "ACCEPTED" | "REJECTED") => void;
  onCompare: (branchId: string) => void;
}

/** A branch switch asks for that branch's head, because the old cutoff may not exist on the new branch. */
function switchBranch(ctx: ContextBinding, branchId: string, onContext: ShellProps["onContext"]) {
  const branch = ctx.available_branches.find((b) => b.branch_id === branchId)!;
  onContext({ branch_id: branch.branch_id, requested_cutoff_utc: branch.head_utc });
}

const SYNTHETIC_NOTICE = "SYNTHETIC contract mock. PPC is a fictional company. No value on this page describes a real company.";

function Brand() {
  return (
    <div className="ctx-brand">
      <span className="brand-tag">PPC</span>
      <div>
        <div className="topbar-title">Refinery A core app</div>
        <div className="topbar-sub">Prototype · contract mock</div>
      </div>
    </div>
  );
}

/**
 * The frame while no context is bound: before the first answer, during a change of branch, role
 * or cutoff, and after a refusal. It keeps the SYNTHETIC ribbon and a neutral context bar, and it
 * takes no snapshot, so it cannot show a record or an earlier role.
 */
export function BindingShell({ state, onRetry, onDefault }: { state: "BINDING" | "UNRESOLVED"; onRetry: () => void; onDefault: () => void }) {
  return (
    <div className="proto-shell" data-shell-state={state}>
      <div className="synthetic-ribbon" data-synthetic>{SYNTHETIC_NOTICE}</div>
      <header className="ctxbar" data-context="NOT_BOUND">
        <Brand />
        <div className="ctx-bound">
          <span className="ctx-bound-label">Binding context</span>
          <strong>{state === "BINDING" ? "Waiting for the server" : "UNRESOLVED"}</strong>
          <span className="ctx-bound-sub">No site, branch, role or cutoff is bound.</span>
        </div>
      </header>
      <main className="proto-main" data-context-state={state}>
        {state === "BINDING"
          ? <p role="status" aria-live="polite">Binding context. No data is shown until the server binds it.</p>
          : <ContextUnresolved onRetry={onRetry} onDefault={onDefault} />}
      </main>
    </div>
  );
}

function ContextBar({ snapshot, onContext }: Pick<ShellProps, "snapshot" | "onContext">) {
  const ctx = snapshot.context;
  const site = chicagoProjection(ctx.cutoff_utc);
  const offBaseline = ctx.branch.kind !== "BASELINE";
  return (
    <header className="ctxbar" data-branch-kind={ctx.branch.kind}>
      <Brand />
      <label className="control-group">
        <span>Site</span>
        <select value={ctx.site_id} disabled aria-label="Site">
          <option value={ctx.site_id}>{ctx.site_label} ({ctx.site_id})</option>
        </select>
      </label>
      <label className="control-group">
        <span>Branch</span>
        <select value={ctx.branch.branch_id} aria-label="Branch" onChange={(e) => switchBranch(ctx, e.target.value, onContext)}>
          {ctx.available_branches.map((b) => <option key={b.branch_id} value={b.branch_id}>{b.branch_id}</option>)}
        </select>
      </label>
      <label className="control-group">
        <span>Role (prototype sign-in)</span>
        <select value={ctx.persona.actor_id} aria-label="Role" onChange={(e) => onContext({ actor_id: e.target.value })}>
          {ctx.personas.map((p) => <option key={p.actor_id} value={p.actor_id}>{p.role} · {p.actor_id}</option>)}
        </select>
      </label>
      <label className="control-group">
        <span>Requested cutoff (UTC)</span>
        <select value={ctx.requested_cutoff_utc} aria-label="Requested cutoff" onChange={(e) => onContext({ requested_cutoff_utc: e.target.value })}>
          {!ctx.cutoff_choices.some((c) => c.cutoff_utc === ctx.requested_cutoff_utc) && <option value={ctx.requested_cutoff_utc}>{formatUtcZ(ctx.requested_cutoff_utc)} · from link</option>}
          {ctx.cutoff_choices.map((c) => <option key={c.cutoff_utc} value={c.cutoff_utc}>{formatUtcZ(c.cutoff_utc)}{c.label ? ` · ${c.label}` : ""}</option>)}
        </select>
      </label>
      <div className="ctx-bound" data-bound-cutoff={ctx.cutoff_utc}>
        <span className="ctx-bound-label">Server-bound cutoff</span>
        <strong><time dateTime={ctx.cutoff_utc}>{formatUtcZ(ctx.cutoff_utc)}</time></strong>
        <span className="ctx-bound-sub">
          {site ? `site ${site.text}` : "site time not modeled"}
          {ctx.cutoff_clamped ? " · lowered to the branch head" : ""}
          {ctx.at_branch_head ? " · branch head" : " · past view, read-only"}
        </span>
      </div>
      {offBaseline && <div className="ctx-branch-flag">Not the baseline: {ctx.branch.kind.replace(/_/g, " ").toLowerCase()}</div>}
    </header>
  );
}

export function Shell(props: ShellProps) {
  const { snapshot, projection, view, focus } = props;
  const ctx = snapshot.context;
  const viewProps: ViewProps = { snapshot, go: props.onNavigate, handOff: props.onHandOff };
  return (
    <div className="proto-shell">
      <div className="synthetic-ribbon" data-synthetic>
        {SYNTHETIC_NOTICE} Bundle <code>{ctx.bundle_version}</code> · semantic release <code>{ctx.semantic_release}</code> · r25_holdout excluded.
      </div>
      <ContextBar snapshot={snapshot} onContext={props.onContext} />
      <div className="proto-body">
        <nav className="proto-nav" aria-label="Screens">
          {VIEWS.map((v) => (
            <button key={v.id} type="button" className={v.id === view ? "nav-btn nav-active" : "nav-btn"} aria-current={v.id === view ? "page" : undefined} onClick={() => props.onNavigate(v.id)}>
              <span>{v.label}</span>
              <small>{v.hint}</small>
            </button>
          ))}
          <div className="legend">
            <div className="legend-title">Provenance classes</div>
            {PROVENANCE_CLASSES.map((cls) => <span key={cls} className={`prov prov-${cls}`}>{cls}</span>)}
            <p data-provenance-note>All data in this mock is synthetic. A badge shows the provenance class the mock gives that record or figure. The mock gives no record the OBSERVED class or the ESTIMATED class.</p>
          </div>
        </nav>
        <main className="proto-main" data-view={view}>
          {props.locked && (
            <div className="alert-error" role="alert" data-reread>
              A read of this view failed, so it may be out of date. No decision is offered until a read succeeds.{" "}
              <button type="button" className="btn-secondary" onClick={props.onReread}>Read the view again</button>
            </div>
          )}
          {view === "chain" && <MissionCommand {...viewProps} />}
          {view === "explorer" && <Explorer {...viewProps} projection={projection} focus={focus} />}
          {view === "branches" && <Branches {...viewProps} comparison={props.comparison} compareWith={props.compareWith} onCompare={props.onCompare} onSwitch={(branchId) => switchBranch(ctx, branchId, props.onContext)} />}
          {view === "approvals" && <Approvals {...viewProps} focus={focus} notice={props.notice} decided={props.decided ?? null} busy={props.busy ?? false} onDecide={props.onDecideProposal} />}
          {view === "crosswalk" && <Crosswalk {...viewProps} notice={props.notice} noticeOk={props.noticeOk ?? true} busy={props.busy ?? false} onDecide={props.onDecideCrosswalk} />}
          {view === "resilience" && <Resilience {...viewProps} />}
          {view === "ice" && <IceDiagnostics {...viewProps} />}
          {view === "siblings" && <Siblings {...viewProps} />}
        </main>
      </div>
      {props.handOffLink && <HandOffPanel link={props.handOffLink} onClose={() => props.onHandOff(null)} />}
    </div>
  );
}
