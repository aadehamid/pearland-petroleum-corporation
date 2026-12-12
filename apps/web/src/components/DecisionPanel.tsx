import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, probeFeed } from "../client/api";
import type { FeedProbeResult, WorkspaceOverview } from "../types/api";

interface Props {
  token: string;
  overview: WorkspaceOverview;
  onUnauthorized: () => void;
  openEvidence: () => void;
}

export function DecisionPanel({ token, overview, onUnauthorized, openEvidence }: Props) {
  const fact = overview.reader_as_of;
  const release = overview.decision_release;
  const restriction = release && fact.status === "RESOLVED" ? fact.payload : null;
  const [rate, setRate] = useState("");
  const [result, setResult] = useState<FeedProbeResult | null>(null);
  const [error, setError] = useState(false);
  const generation = useRef(0);

  useEffect(() => () => { generation.current++; }, []);

  async function checkLimit(event: FormEvent) {
    event.preventDefault();
    const current = ++generation.current;
    setResult(null);
    setError(false);
    try {
      const check = await probeFeed(token, overview.branch_id, Number(rate), "SCN-A-T125", overview.cutoff_utc);
      if (current !== generation.current) return;
      if (check.cutoff_utc !== overview.cutoff_utc || check.branch_id !== overview.branch_id
          || check.decision_release?.release_id !== release?.release_id
          || check.max_feed_bbl_per_day !== (restriction?.max_feed_bbl_per_day ?? null)) {
        setError(true);
        return;
      }
      setResult(check);
    } catch (err) {
      if (current !== generation.current) return;
      if (err instanceof ApiError && err.status === 401) onUnauthorized();
      else setError(true);
    }
  }

  return (
    <div className="overview-stack decision-panel">
      <header>
        <div className="brand-kicker">SCENARIO A · SYNTHETIC EXERCISE</div>
        <h1>Planner decision</h1>
        <p className="muted">Review the evidence available to your role before choosing a rate.</p>
      </header>
      <section className="kpi-strip">
        <div className="metric-card">
          <div className="metric-top">
            <span className="metric-title">Reader-as-of (INFO-001)</span>
            <span className={restriction ? "badge badge-status-ok" : "badge badge-status-warn"}>
              {fact.status}
            </span>
          </div>
          <div className="metric-value">{fact.publication_id ?? "No release"}</div>
          <div className="muted small-meta">Cutoff {overview.cutoff_utc}</div>
          {release && (
            <div className="muted small-meta">Assumed availability · {release.publication_id}</div>
          )}
        </div>
        {restriction && (
          <div className="metric-card">
            <div className="metric-title">Unit {restriction.unit} · Published feed limit</div>
            <div className="metric-value">
              {restriction.max_feed_bbl_per_day.toLocaleString("en-US")} <span className="metric-unit">bbl/day</span>
            </div>
            <div className="muted small-meta">Compressor circulation limit</div>
          </div>
        )}
      </section>
      <div className="chart-grid">
        <section className="panel">
          <h2>Check a proposed rate</h2>
          <p className="muted">This checks the published limit only. Overall feasibility is still unknown.</p>
          <form onSubmit={checkLimit} className="probe-form">
            <label className="control-group">
              Proposed feed (bbl/day)
              <input type="number" min="0" step="any" required value={rate} onChange={(e) => {
                generation.current++;
                setResult(null);
                setError(false);
                setRate(e.target.value);
              }} />
            </label>
            <button className="btn-primary" type="submit">Check published limit</button>
          </form>
          {error && <p role="alert" className="alert-error">The limit check is unavailable.</p>}
          {result && (
            <p role="status" className={result.bound_feasible ? "alert-ok" : "alert-error"}>
              {result.bound_feasible === null ? "UNRESOLVED · No limit is available."
                : result.bound_feasible ? "Within the published limit." : "Above the published limit."}
            </p>
          )}
        </section>
        <section className="panel">
          <h2>Evidence at this cutoff</h2>
          {restriction ? (
            <p className="muted">
              Release <strong>{fact.release_id}</strong> took effect at {fact.effective_at_utc?.slice(11, 19)} UTC.
              The source published it at {fact.published_at_utc?.slice(11, 19)} UTC.
            </p>
          ) : <p className="muted">No eligible release is available to this reader.</p>}
          <button type="button" className="btn-secondary" onClick={openEvidence}>Browse evidence</button>
        </section>
      </div>
    </div>
  );
}
