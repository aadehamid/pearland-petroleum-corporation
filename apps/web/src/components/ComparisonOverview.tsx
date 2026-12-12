import { FormEvent, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, probeFeed } from "../client/api";
import type { ComparisonDetails, FeedProbeResult, WorkspaceOverview } from "../types/api";
import { PlotlyChart } from "./PlotlyChart";

interface Props {
  active: boolean;
  token: string;
  overview: WorkspaceOverview;
  details: ComparisonDetails;
  onUnauthorized: () => void;
}

export default function ComparisonOverview({ active, token, overview, details, onUnauthorized }: Props) {
  const reference = details.reference_probe;
  const [probeFeedVal, setProbeFeedVal] = useState(String(reference.requested_feed_bpd));
  const [probeMode, setProbeMode] = useState(details.probe_modes[0].id);
  const [probeResult, setProbeResult] = useState<FeedProbeResult | null>(null);
  const [probeError, setProbeError] = useState(false);
  const generation = useRef(0);
  useEffect(() => () => { generation.current++; }, []);

  function resetProbe() {
    generation.current++;
    setProbeResult(null);
    setProbeError(false);
  }

  const handleProbe = async (e: FormEvent) => {
    e.preventDefault();
    if (!probeFeedVal.trim()) return;
    const val = Number(probeFeedVal);
    if (!Number.isFinite(val) || val < 0) return;
    resetProbe();
    const gen = generation.current;
    try {
      const res = await probeFeed(token, overview.branch_id, val, probeMode, overview.cutoff_utc);
      if (gen !== generation.current) return;
      setProbeResult(res);
    } catch (err) {
      if (gen !== generation.current) return;
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setProbeError(true);
    }
  };

  const feedChartData = useMemo(() => {
    const lines = [
      { color: "#0f766e", width: 2.5 },
      { color: "#d97706", width: 2, dash: "dash" },
      { color: "#dc2626", width: 2.5 },
    ];
    return Object.entries(details.trace_labels).map(([key, name], index) => {
      const points = overview.trajectories[key];
      return {
        x: points.map((p) => p.timestamp_utc.slice(11, 16)),
        y: points.map((p) => p.hcu_feed_bbl_per_day),
        name, type: "scatter", mode: "lines", line: lines[index],
      };
    });
  }, [details, overview]);

  const feedChartLayout = useMemo(
    () => ({
      yaxis: { title: "HCU Feed (bbl/day)", autorange: true },
      xaxis: { title: "Time (UTC)" },
      legend: { orientation: "h", y: -0.22 },
    }),
    [],
  );

  const backcastChartData = useMemo(() => {
    if (!overview.backcast) return [];
    const b = overview.backcast;
    return [
      {
        type: "bar",
        x: ["LP Calibration (EQ-09)", "Decision Opportunity", "Execution / Exogenous", "Total Variance"],
        y: [
          b.lp_calibration_effect_usd_per_day,
          b.decision_time_opportunity_usd_per_day,
          b.execution_and_exogenous_residual_usd_per_day,
          b.delta_pi_total_usd_per_day,
        ],
        marker: {
          color: ["#0284c7", "#0f766e", "#d97706", "#334155"],
        },
      },
    ];
  }, [overview]);

  const backcastChartLayout = useMemo(
    () => ({
      yaxis: { title: "Margin Variance (USD/day)" },
      showlegend: false,
    }),
    [],
  );

  // Keep the inputs for this scope across tab changes and workflow refreshes.
  if (!active || !overview.branch_deltas) return null;
  return (
    <div className="overview-stack">
      <div className="panel">
        <h2>Fixed comparison</h2>
        This illustration uses later calibration and execution data. Return to 08:16 for the planner decision.
      </div>
      <section className="kpi-strip">
        <div className="metric-card">
          <div className="metric-top">
            <span className="metric-title">Comparison fixture</span>
            <span
              className={
                overview.reader_as_of.status === "RESOLVED"
                  ? "badge badge-status-ok"
                  : "badge badge-status-warn"
              }
            >
              {overview.reader_as_of.status}
            </span>
          </div>
          <div className="metric-value">
            {overview.reader_as_of.status === "RESOLVED"
              ? String(overview.reader_as_of.publication_id)
              : "UNRESOLVED"}
          </div>
          <div className="muted small-meta">Example time {overview.cutoff_utc}</div>
        </div>

        <div className="metric-card">
          <div className="metric-top">
            <span className="metric-title">Selected LP Margin</span>
            <span className="badge badge-model">MODEL_QUANTIFIED</span>
          </div>
          {overview.selected_lp_run ? (
            <>
              <div className="metric-value">
                ${overview.selected_lp_run.margin_usd_per_day.toLocaleString()}{" "}
                <span className="metric-unit">/ day</span>
              </div>
              <div className="muted small-meta">
                HCU {overview.selected_lp_run.hcu_feed_bpd.toLocaleString()} bbl/day ·{" "}
                {overview.selected_lp_run.provenance_class}
              </div>
            </>
          ) : (
            <>
              <div className="metric-value">UNRESOLVED</div>
              <div className="muted small-meta">No published LP run at this cutoff</div>
            </>
          )}
        </div>

        <div className="metric-card">
          <div className="metric-top">
            <span className="metric-title">{details.duration_minutes}-Min Branch Delta</span>
            <span className="badge badge-neutral">PO-09 ISOLATED</span>
          </div>
          <div className="metric-value">
            {overview.branch_deltas.delta_bbl.toLocaleString()}{" "}
            <span className="metric-unit">bbl</span>
          </div>
          <div className="muted small-meta">
            Base {overview.branch_deltas.baseline_processed_bbl} vs alternative{" "}
            {details.alternative_processed_bbl} bbl
          </div>
        </div>

        <div className="metric-card">
          <div className="metric-top">
            <span className="metric-title">{reference?.requested_feed_bpd.toLocaleString()} bbl/day Probe</span>
            <span
              className={
                reference
                  ? "badge badge-danger"
                  : "badge badge-status-warn"
              }
            >
              {reference?.feasibility_status ?? "UNRESOLVED"}
            </span>
          </div>
          {reference ? (
            <>
              <div className="metric-value">
                Cap {reference.frozen_cap_bpd.toLocaleString()}{" "}
                <span className="metric-unit">bbl/day</span>
              </div>
              <div className="muted small-meta">
                {reference.binding_constraint} ·{" "}
                {reference.provenance_class}
              </div>
            </>
          ) : (
            <>
              <div className="metric-value">UNRESOLVED</div>
              <div className="muted small-meta">No published constraint at this cutoff</div>
            </>
          )}
        </div>
      </section>

      <section className="chart-grid">
        <div className="panel">
          <h2>HCU Feed Trajectory</h2>
          <PlotlyChart
            ariaLabel="Hydrocracker feed rate trajectory across branches"
            data={feedChartData}
            layout={feedChartLayout}
          />
        </div>

        <div className="panel">
          <h2>UC-3 Three-Way Backcasting Attribution (EQ-09, PO-12b)</h2>
          {overview.backcast ? (
            <PlotlyChart
              ariaLabel="EQ-09 three-way backcasting variance attribution"
              data={backcastChartData}
              layout={backcastChartLayout}
            />
          ) : (
            <p className="muted">Backcasting attribution is UNRESOLVED at this cutoff.</p>
          )}
        </div>
      </section>

      <section className="chart-grid">
        <div className="panel">
          <h2>T100 KPI Decomposition</h2>
          {overview.kpi_decomposition.length === 0 && (
            <p className="muted">No published KPI decomposition at this cutoff.</p>
          )}
          {overview.kpi_decomposition.map((kpi) => (
            <div key={kpi.kpi_name}>
              <div className="metric-top">
                <strong>
                  {kpi.kpi_name}: {kpi.value}
                  {kpi.unit}
                </strong>
                <span className="badge badge-model">{kpi.badge}</span>
              </div>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Component</th>
                    <th>Measure Class</th>
                    <th>Value</th>
                    <th>Provenance</th>
                  </tr>
                </thead>
                <tbody>
                  {kpi.components.map((c) => (
                    <tr key={c.name}>
                      <td>{c.name}</td>
                      <td>
                        <code>{c.measure_class}</code>
                      </td>
                      <td>
                        {c.value.toLocaleString()} {c.unit}
                      </td>
                      <td>{c.provenance_class}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ))}
        </div>

        <div className="panel">
          <h2>Live Pyomo + HiGHS Feed Feasibility Probe</h2>
          <p className="muted">
            Each model has its own limit. Select a mode to test a proposed rate.
          </p>
          <form onSubmit={(e) => void handleProbe(e)} className="probe-form">
            <label className="control-group">
              <span>Scenario Mode</span>
              <select value={probeMode} onChange={(e) => { resetProbe(); setProbeMode(e.target.value); }}>
                {details.probe_modes.map((mode) => (
                  <option key={mode.id} value={mode.id}>
                    {mode.id} ({mode.h2_headroom_t_per_day} t/d H2, up to{" "}
                    {mode.max_feed_bbl_per_day.toLocaleString()} bbl/day)
                  </option>
                ))}
              </select>
            </label>
            <label className="control-group">
              <span>Requested Feed (bbl/day)</span>
              <input
                type="number"
                step="1"
                min="0"
                value={probeFeedVal}
                onChange={(e) => { resetProbe(); setProbeFeedVal(e.target.value); }}
              />
            </label>
            <button type="submit" className="btn-primary">
              Run LP Feasibility Probe
            </button>
          </form>

          {probeError && <div className="alert-error">The probe is unavailable. Try again.</div>}
          {probeResult &&
            (probeResult.status === "UNRESOLVED" ? (
              <div className="alert-error">
                <strong>UNRESOLVED</strong> — No published derate bounds available at cutoff{" "}
                <code>{probeResult.cutoff_utc}</code>.
              </div>
            ) : (
              <div className={probeResult.feasible ? "alert-ok" : "alert-error"}>
                <strong>{probeResult.feasible ? "FEASIBLE" : "INFEASIBLE"}</strong> —
                Requested {probeResult.requested_feed_bbl_per_day.toLocaleString()} bbl/day vs
                max {probeResult.max_feed_bbl_per_day?.toLocaleString()} bbl/day (
                <code>{probeResult.binding_constraint}</code>, LP status{" "}
                <code>{probeResult.lp_feasibility_status}</code>,{" "}
                {probeResult.provenance_class}).
              </div>
            ))}
        </div>
      </section>
    </div>
  );
}
