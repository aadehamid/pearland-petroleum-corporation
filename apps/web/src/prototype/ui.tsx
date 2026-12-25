// Shared presentation pieces for the prototype views. Every component here is
// a pure function of its props, so tests can render it without a browser.

import type { ReactNode } from "react";
import { chicagoProjection, formatNumber, formatUsd, formatUtcZ, isUtcZ } from "./clock";
import { isQuotedFact, isUnresolved, type AdmittedRecord, type ContextBinding, type DeepLink, type ProvenanceClass, type QuotedFact, type Snapshot } from "./contracts";
import { linksForRecord } from "./deepLinks";

export type ViewId = "chain" | "explorer" | "branches" | "approvals" | "crosswalk" | "resilience" | "ice" | "siblings";

export const VIEWS: Array<{ id: ViewId; label: string; hint: string }> = [
  { id: "chain", label: "Mission Command", hint: "Event to margin, in five stages" },
  { id: "explorer", label: "Context Explorer", hint: "Graph neighborhood and related records" },
  { id: "branches", label: "Branches", hint: "Checkpoints, write-back, comparison" },
  { id: "approvals", label: "Approvals", hint: "Proposals and authorizations" },
  { id: "crosswalk", label: "Crosswalk review", hint: "Identity mappings and conflicts" },
  { id: "resilience", label: "Resilience", hint: "Recovery, drift, release gates" },
  { id: "ice", label: "ICE diagnostics", hint: "Read-only OT and tag health" },
  { id: "siblings", label: "Sibling apps", hint: "Who owns what, and how to open it" },
];

export interface ViewProps {
  snapshot: Snapshot;
  go: (view: ViewId, focus?: string) => void;
  handOff: (link: DeepLink) => void;
}

const PROVENANCE_HELP: Record<ProvenanceClass, string> = {
  OBSERVED: "Direct public observation",
  DERIVED: "Deterministic calculation from governed inputs",
  ESTIMATED: "Statistical or analytical model estimate",
  SYNTHETIC: "Fictional PPC enterprise fact",
  SCENARIO_ASSUMPTION: "Explicit scenario or stress-test input",
};

export const PROVENANCE_CLASSES = Object.keys(PROVENANCE_HELP) as ProvenanceClass[];

export function ProvBadge({ cls }: { cls: ProvenanceClass }) {
  return (
    <span className={`prov prov-${cls}`} title={PROVENANCE_HELP[cls]}>
      {cls}
    </span>
  );
}

/** The one rendering of the nondisclosing result. It takes no props, so it cannot carry a payload. */
export function UnresolvedBox() {
  return (
    <div className="unresolved" role="status" data-state="UNRESOLVED">
      <strong>UNRESOLVED</strong>
      <span>Nothing is visible to this role on this branch at this cutoff.</span>
    </div>
  );
}

/**
 * The one screen for a context the server refused to bind. It takes no data and gives no reason,
 * so an unknown actor, an unknown branch and a malformed cutoff look the same.
 */
export function ContextUnresolved({ onRetry, onDefault }: { onRetry: () => void; onDefault: () => void }) {
  return (
    <>
      <div className="unresolved" role="alert" data-state="UNRESOLVED">
        <strong>UNRESOLVED</strong>
        <span>The server did not bind this context. No data is shown.</span>
      </div>
      <div className="chips">
        <button type="button" className="btn-primary" data-retry onClick={onRetry}>Try again</button>
        <button type="button" className="btn-secondary" data-default-context onClick={onDefault}>Open the default context</button>
      </div>
    </>
  );
}

/** UNKNOWN is an evidence statement, not an access result. It names what was checked. */
export function UnknownBox({ checked, wouldAnswer }: { checked: string; wouldAnswer: string }) {
  return (
    <div className="unknown" role="status" data-state="UNKNOWN">
      <strong>UNKNOWN</strong>
      <span>The evidence you may read cannot answer this yet. Checked: {checked}. It would be answered by: {wouldAnswer}.</span>
    </div>
  );
}

export function Utc({ at, site = false }: { at: string; site?: boolean }) {
  const local = site ? chicagoProjection(at) : null;
  return (
    <span className="utc">
      <time dateTime={at}>{formatUtcZ(at)}</time>
      {local && (
        <span className="utc-site">
          {" "}
          site {local.text}
          {local.fold === 1 ? " (fold 1)" : ""}
        </span>
      )}
    </span>
  );
}

export function StatePill({ state }: { state: string }) {
  const tone =
    /^(UP|PASS|CURRENT|SEALED|IN_SYNC|ACCEPTED|APPROVED|EXECUTED|PRESENT|ONLINE|ANSWERED|ACTIVE|OPTIMAL|GOOD|ISSUED)/.test(state) ? "ok"
    : /^(RECOVERY_GAP|DENIED|EXPIRED|BLOCKED|EXECUTION_BLOCKED|BAD|PROHIBITED|REJECTED|QUALITY_BAD|VERIFICATION_DRIFT|CONFLICT|DEAD_LETTERED)/.test(state) ? "bad"
    : /^(UNRESOLVED)/.test(state) ? "unres"
    : "warn";
  return <span className={`pill pill-${tone}`}>{state}</span>;
}

const HIDDEN_KEYS = new Set(["title", "name", "canary", "note", "evidence_for", "evidence_against", "terms", "ranking_note", "tree", "edge_nodes", "quality_counts"]);

/** The text of one quoted fact the server returned. The basis ids follow in the caller. */
function quotedText(fact: QuotedFact): string {
  return String(fact.statement ?? fact.value ?? fact.record_id ?? "");
}

/**
 * Quoted facts the server returned for one slot. The server omits a fact whose basis the reader
 * may not see, so an empty list renders nothing: the screen says nothing about what it lacks.
 */
export function QuotedList({ items }: { items: unknown }) {
  const list = Array.isArray(items) ? items.filter(isQuotedFact) : [];
  if (list.length === 0) return null;
  return (
    <ul className="evidence" data-quoted>
      {list.map((item) => (
        <li key={item.basis.join("+") + quotedText(item)}>
          {quotedText(item)} {item.basis.map((id) => <code key={id}>{id}</code>)}
        </li>
      ))}
    </ul>
  );
}

function formatValue(key: string, value: unknown): ReactNode {
  if (value === null || value === undefined) return <span className="muted">none</span>;
  if (typeof value === "number") {
    if (/usd/.test(key)) return formatUsd(value, Number.isInteger(value) ? 0 : 2);
    if (/factor|_p1$/.test(key)) return String(value);
    return formatNumber(value, Number.isInteger(value) ? 0 : 2);
  }
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (typeof value === "string") return isUtcZ(value) ? <Utc at={value} /> : value;
  if (isUnresolved(value)) return <StatePill state="UNRESOLVED" />;
  if (isQuotedFact(value)) return quotedText(value);
  if (Array.isArray(value)) return value.some(isQuotedFact) ? <QuotedList items={value} /> : value.map(String).join(", ");
  return Object.entries(value as Record<string, unknown>).map(([k, v]) => `${k}: ${String(v)}`).join("; ");
}

function Facts({ payload, keys }: { payload: Record<string, unknown>; keys?: string[] }) {
  const listed = keys ? keys.filter((k) => k in payload).map((k) => [k, payload[k]] as const) : Object.entries(payload).filter(([k]) => !HIDDEN_KEYS.has(k));
  // An empty list has nothing to show, and the row is left out so the screen states no absence.
  const entries = listed.filter(([, value]) => !(Array.isArray(value) && value.length === 0));
  if (entries.length === 0) return null;
  return (
    <dl className="facts">
      {entries.map(([key, value]) => (
        <div key={key}>
          <dt>{key.replace(/_/g, " ")}</dt>
          <dd>{formatValue(key, value)}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Evidence statements on an Option. An empty list renders as UNRESOLVED: the reader cannot tell "none" from "hidden". */
export function EvidenceList({ items }: { items: unknown }) {
  const list = Array.isArray(items) ? items.filter(isQuotedFact) : [];
  if (list.length === 0) return <StatePill state="UNRESOLVED" />;
  return <QuotedList items={list} />;
}

export function recordTitle(record: AdmittedRecord): string {
  const p = record.payload;
  return String(p.title ?? p.name ?? p.kpi ?? p.native_id ?? record.record_id);
}

export function RecordCard({ record, ctx, handOff, go, keys }: { record: AdmittedRecord; ctx: ContextBinding; handOff: ViewProps["handOff"]; go: ViewProps["go"]; keys?: string[] }) {
  return (
    <article className="rcard" data-record-type={record.record_type}>
      <header>
        <div>
          <div className="rcard-title">{recordTitle(record)}</div>
          <div className="rcard-meta">
            <code>{record.record_id}</code> · {record.record_type.replace(/_/g, " ")} · source {record.source_system}
          </div>
        </div>
        <ProvBadge cls={record.provenance_class} />
      </header>
      <Facts payload={record.payload} keys={keys} />
      {typeof record.payload.note === "string" && <p className="rcard-note">{record.payload.note}</p>}
      <details>
        <summary>Clocks and links</summary>
        <dl className="facts">
          {Object.entries(record.clocks).map(([clock, at]) => (
            <div key={clock}>
              <dt>{clock}</dt>
              <dd><Utc at={at} site={clock === "effective_at_utc"} /></dd>
            </div>
          ))}
        </dl>
        {record.links.length > 0 && (
          <ul className="rel-list">
            {record.links.map((l) => (
              <li key={l.rel + l.to}>
                {l.rel} <code>{l.to}</code>
              </li>
            ))}
          </ul>
        )}
      </details>
      <div className="chips">
        <button type="button" className="chip" onClick={() => go("explorer", record.record_id)}>
          Show in explorer
        </button>
        {linksForRecord(record, ctx).map((link) => (
          <button key={link.target.key + link.path} type="button" className="chip chip-link" onClick={() => handOff(link)}>
            Open in {link.target.label}
          </button>
        ))}
      </div>
    </article>
  );
}

export function Panel({ title, sub, children, aside }: { title: string; sub?: ReactNode; children: ReactNode; aside?: ReactNode }) {
  return (
    <section className="panel">
      <div className="panel-header">
        <div>
          <h2>{title}</h2>
          {sub && <p className="muted">{sub}</p>}
        </div>
        {aside}
      </div>
      {children}
    </section>
  );
}

export function byType(snapshot: Snapshot, type: string): AdmittedRecord[] {
  return snapshot.records.filter((r) => r.record_type === type);
}

/**
 * Opens a dialog element as a modal dialog. The browser then moves focus inside it, closes it on
 * Escape, keeps Tab inside it and returns focus to the control that opened it when it closes.
 */
export function openAsModal(dialog: Pick<HTMLDialogElement, "open" | "showModal"> | null): void {
  if (dialog && !dialog.open) dialog.showModal();
}

/**
 * The panel a deep link opens first. It shows where the user is going and what context travels.
 * It is a modal dialog: "Stay here" and Escape both close it through the dialog's own close event.
 */
export function HandOffPanel({ link, onClose }: { link: DeepLink; onClose: () => void }) {
  return (
    <dialog className="handoff" aria-labelledby="handoff-title" ref={openAsModal} onClose={onClose}>
      <div className="handoff-card">
        <h2 id="handoff-title">Open in {link.target.label}</h2>
        <p className="muted">{link.target.owns}</p>
        <dl className="facts">
          <div>
            <dt>address</dt>
            <dd>{link.href ? <code>{link.href}</code> : <><StatePill state="NOT_ESTABLISHED" /> <code>{link.path}</code></>}</dd>
          </div>
          {link.carried.map((c) => (
            <div key={c.name}>
              <dt>{c.name}</dt>
              <dd><code>{c.value}</code></dd>
            </div>
          ))}
        </dl>
        <p>
          {link.target.carries_context
            ? "The link asks the target for this branch and cutoff. The target binds its own context on its own server and applies its own Access Grants. Your role does not travel in the link."
            : "This system owns the record. The link carries the record name only. Cutoff and branch do not apply there, so the page can show later changes."}
        </p>
        <form method="dialog" className="chips">
          {link.href && (
            <a className="btn-primary" href={link.href} target="_blank" rel="noreferrer noopener">
              Open {link.target.label}
            </a>
          )}
          <button type="submit" className="btn-secondary" autoFocus>
            Stay here
          </button>
        </form>
      </div>
    </dialog>
  );
}
