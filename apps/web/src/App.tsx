import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import {
  ApiError,
  fetchFixtureRoster,
  fetchGraphPackage,
  fetchInvestigations,
  fetchMe,
  fetchPolicyState,
  fetchWorkspaceOverview,
  loginAccessToken,
  probeFeed,
} from "./client/api";
import { InvestigationsPanel } from "./components/InvestigationsPanel";
import { PlotlyChart } from "./components/PlotlyChart";
import { PolicyQueue } from "./components/PolicyQueue";
import { RelateExplorer } from "./components/RelateExplorer";
import type {
  FeedProbeResult,
  FixtureAccount,
  GraphPackage,
  PolicyState,
  SavedInvestigation,
  UserSession,
  WorkspaceOverview,
} from "./types/api";

type TabId = "overview" | "explorer" | "policy" | "investigations";

const CUTOFF_PRESETS = [
  { label: "08:15:00Z (Pre-publication UNRESOLVED)", value: "2026-06-15T08:15:00Z" },
  { label: "08:16:00Z (Post OT-DELAY-01)", value: "2026-06-15T08:16:00Z" },
  { label: "10:30:00Z (Scenario A Decision Point)", value: "2026-06-15T10:30:00Z" },
  { label: "13:15:00Z (Post S2-P2 Correction)", value: "2026-06-15T13:15:00Z" },
];

export function App() {
  const [token, setToken] = useState<string | null>(() => sessionStorage.getItem("ppc_access_token"));
  const [session, setSession] = useState<UserSession | null>(null);
  const [roster, setRoster] = useState<FixtureAccount[]>([]);

  const [username, setUsername] = useState("planner_1");
  const [password, setPassword] = useState("ppc-fixture-dev-only");
  const [loginError, setLoginError] = useState<string | null>(null);
  const [loggingIn, setLoggingIn] = useState(false);

  const [activeTab, setActiveTab] = useState<TabId>("overview");
  const [branchId, setBranchId] = useState("scn-a-baseline");
  const [cutoffUtc, setCutoffUtc] = useState("2026-06-15T10:30:00Z");

  const [overview, setOverview] = useState<WorkspaceOverview | null>(null);
  const [graphPackage, setGraphPackage] = useState<GraphPackage | null>(null);
  const [policyState, setPolicyState] = useState<PolicyState | null>(null);
  const [investigations, setInvestigations] = useState<SavedInvestigation[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [probeFeedVal, setProbeFeedVal] = useState("30001");
  const [probeMode, setProbeMode] = useState<"SCN-A-T125" | "SCN-A-H2CONT">("SCN-A-T125");
  const [probeResult, setProbeResult] = useState<FeedProbeResult | null>(null);

  useEffect(() => {
    void fetchFixtureRoster().then(setRoster);
  }, []);

  const refreshWorkspace = useCallback(async () => {
    if (!token) return;
    setLoadError(null);
    try {
      const [me, ov, pkg, pol, inv] = await Promise.all([
        fetchMe(token),
        fetchWorkspaceOverview(token, branchId, cutoffUtc),
        fetchGraphPackage(token, branchId, cutoffUtc),
        fetchPolicyState(token, branchId),
        fetchInvestigations(token),
      ]);
      setSession(me);
      setOverview(ov);
      setGraphPackage(pkg);
      setPolicyState(pol);
      setInvestigations(inv.investigations);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        sessionStorage.removeItem("ppc_access_token");
        setToken(null);
        setSession(null);
        return;
      }
      setLoadError(err instanceof Error ? err.message : String(err));
    }
  }, [token, branchId, cutoffUtc]);

  useEffect(() => {
    void refreshWorkspace();
  }, [refreshWorkspace]);

  const handleLogin = async (e: FormEvent) => {
    e.preventDefault();
    setLoggingIn(true);
    setLoginError(null);
    try {
      const tok = await loginAccessToken(username.trim(), password);
      sessionStorage.setItem("ppc_access_token", tok);
      setToken(tok);
    } catch (err) {
      setLoginError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setLoggingIn(false);
    }
  };

  const handleLogout = () => {
    sessionStorage.removeItem("ppc_access_token");
    setToken(null);
    setSession(null);
    setOverview(null);
    setGraphPackage(null);
    setPolicyState(null);
    setInvestigations([]);
  };

  const handleProbe = async (e: FormEvent) => {
    e.preventDefault();
    if (!token) return;
    const val = Number(probeFeedVal);
    if (!Number.isFinite(val) || val < 0) return;
    try {
      const res = await probeFeed(token, branchId, val, probeMode);
      setProbeResult(res);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : String(err));
    }
  };

  const feedChartData = useMemo(() => {
    if (!overview) return [];
    const base = overview.trajectories.baseline;
    const child = overview.trajectories.child_24k;
    const sel = overview.trajectories.selected;
    const traces: Array<Record<string, unknown>> = [
      {
        x: base.map((p) => p.timestamp_utc.slice(11, 16)),
        y: base.map((p) => p.hcu_feed_bbl_per_day),
        name: "scn-a-baseline (30k cap)",
        type: "scatter",
        mode: "lines",
        line: { color: "#0f766e", width: 2.5 },
      },
      {
        x: child.map((p) => p.timestamp_utc.slice(11, 16)),
        y: child.map((p) => p.hcu_feed_bbl_per_day),
        name: "scn-a-child-24k (08:40 fork)",
        type: "scatter",
        mode: "lines",
        line: { color: "#d97706", width: 2, dash: "dash" },
      },
    ];
    if (overview.branch_id === "scn-a-h2cont") {
      traces.push({
        x: sel.map((p) => p.timestamp_utc.slice(11, 16)),
        y: sel.map((p) => p.hcu_feed_bbl_per_day),
        name: "scn-a-h2cont (shared H2 cap)",
        type: "scatter",
        mode: "lines",
        line: { color: "#dc2626", width: 2.5 },
      });
    }
    return traces;
  }, [overview]);

  const backcastChartData = useMemo(() => {
    if (!overview) return [];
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

  if (!token || !session) {
    return (
      <main className="login-shell">
        <div className="login-card">
          <div className="brand-kicker">PEARLAND PETROLEUM CORPORATION</div>
          <h1>Enterprise Intelligence Workspace</h1>
          <p className="muted">
            Sign in with a server-verified session. Roles come strictly from PostgreSQL / SQLite{" "}
            <code>role_assignments</code> and never from client headers.
          </p>
          <form onSubmit={(e) => void handleLogin(e)} className="form-stack">
            <label className="field-label" htmlFor="ppc-user">
              Username
            </label>
            <input
              id="ppc-user"
              type="text"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              required
            />
            <label className="field-label" htmlFor="ppc-pass">
              Password
            </label>
            <input
              id="ppc-pass"
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
            {loginError && <div className="alert-error">{loginError}</div>}
            <button type="submit" className="btn-primary" disabled={loggingIn}>
              {loggingIn ? "Signing in..." : "Sign In"}
            </button>
          </form>

          {roster.length > 0 && (
            <div className="roster-box">
              <div className="field-label">Seeded local fixture personas (click to fill username)</div>
              <div className="roster-grid">
                {roster.map((acct) => (
                  <button
                    key={acct.user_id}
                    type="button"
                    className="roster-pill"
                    onClick={() => setUsername(acct.username)}
                  >
                    <strong>{acct.username}</strong>
                    <span>{acct.role}</span>
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
      </main>
    );
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="topbar-left">
          <span className="brand-tag">PPC</span>
          <div>
            <div className="topbar-title">Refinery A Enterprise Intelligence Workspace</div>
            <div className="topbar-sub">
              FastAPI Full-Stack · plotly.js · @relate/relate-wasm · ADR-0063
            </div>
          </div>
        </div>

        <div className="topbar-controls">
          <label className="control-group">
            <span>Branch</span>
            <select value={branchId} onChange={(e) => setBranchId(e.target.value)}>
              <option value="scn-a-baseline">scn-a-baseline (SCN-A-T125)</option>
              <option value="scn-a-child-24k">scn-a-child-24k (08:40 fork)</option>
              <option value="scn-a-h2cont">scn-a-h2cont (75 t/d H2 cap)</option>
            </select>
          </label>
          <label className="control-group">
            <span>Knowledge Cutoff (UTC)</span>
            <select value={cutoffUtc} onChange={(e) => setCutoffUtc(e.target.value)}>
              {CUTOFF_PRESETS.map((p) => (
                <option key={p.value} value={p.value}>
                  {p.label}
                </option>
              ))}
            </select>
          </label>
          <div className="session-pill">
            <span>{session.username}</span>
            <strong>{session.roles.join(", ")}</strong>
          </div>
          <button type="button" className="btn-ghost" onClick={handleLogout}>
            Sign Out
          </button>
        </div>
      </header>

      <nav className="tabbar" role="tablist" aria-label="Workspace sections">
        {(
          [
            ["overview", "Scenario A & Plotly Charts"],
            ["explorer", "Relate WASM Context Explorer"],
            ["policy", "Policy Gate & Approvals"],
            ["investigations", "Saved As-Of Investigations"],
          ] as Array<[TabId, string]>
        ).map(([id, label]) => (
          <button
            key={id}
            role="tab"
            aria-selected={activeTab === id}
            type="button"
            className={activeTab === id ? "tab-btn tab-active" : "tab-btn"}
            onClick={() => setActiveTab(id)}
          >
            {label}
          </button>
        ))}
      </nav>

      <main className="main-content">
        {loadError && <div className="alert-error">{loadError}</div>}

        {activeTab === "overview" && overview && (
          <div className="overview-stack">
            <section className="kpi-strip">
              <div className="metric-card">
                <div className="metric-top">
                  <span className="metric-title">Reader-as-of (INFO-001)</span>
                  <span
                    className={
                      overview.reader_as_of.status === "RESOLVED"
                        ? "badge badge-model"
                        : "badge badge-exposure"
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
                <div className="muted small-meta">Cutoff {overview.cutoff_utc}</div>
              </div>

              <div className="metric-card">
                <div className="metric-top">
                  <span className="metric-title">Selected LP Margin</span>
                  <span className="badge badge-model">MODEL_QUANTIFIED</span>
                </div>
                <div className="metric-value">
                  ${overview.selected_lp_run.margin_usd_per_day.toLocaleString()}{" "}
                  <span className="metric-unit">/ day</span>
                </div>
                <div className="muted small-meta">
                  HCU {overview.selected_lp_run.hcu_feed_bpd.toLocaleString()} bbl/day ·{" "}
                  {overview.selected_lp_run.provenance_class}
                </div>
              </div>

              <div className="metric-card">
                <div className="metric-top">
                  <span className="metric-title">70-Min Branch Delta</span>
                  <span className="badge badge-neutral">PO-09 ISOLATED</span>
                </div>
                <div className="metric-value">
                  {overview.branch_deltas.delta_bbl.toLocaleString()}{" "}
                  <span className="metric-unit">bbl</span>
                </div>
                <div className="muted small-meta">
                  Base {overview.branch_deltas.baseline_processed_bbl} vs Child{" "}
                  {overview.branch_deltas.child_24k_processed_bbl} bbl
                </div>
              </div>

              <div className="metric-card">
                <div className="metric-top">
                  <span className="metric-title">30,001 bbl/day Probe</span>
                  <span className="badge badge-danger">
                    {overview.infeasible_probe_30001.feasibility_status}
                  </span>
                </div>
                <div className="metric-value">
                  Cap {overview.infeasible_probe_30001.frozen_cap_bpd.toLocaleString()}{" "}
                  <span className="metric-unit">bbl/day</span>
                </div>
                <div className="muted small-meta">
                  {overview.infeasible_probe_30001.binding_constraint}
                </div>
              </div>
            </section>

            <section className="chart-grid">
              <div className="panel">
                <h2>HCU Feed Trajectory: Baseline vs Child Fork (plotly.js)</h2>
                <PlotlyChart
                  ariaLabel="Hydrocracker feed rate trajectory across branches"
                  data={feedChartData}
                  layout={{
                    yaxis: { title: "HCU Feed (bbl/day)", range: [20000, 38000] },
                    xaxis: { title: "Time (UTC)" },
                    legend: { orientation: "h", y: -0.22 },
                  }}
                />
              </div>

              <div className="panel">
                <h2>UC-3 Three-Way Backcasting Attribution (EQ-09, PO-12b)</h2>
                <PlotlyChart
                  ariaLabel="EQ-09 three-way backcasting variance attribution"
                  data={backcastChartData}
                  layout={{
                    yaxis: { title: "Margin Variance (USD/day)" },
                    showlegend: false,
                  }}
                />
              </div>
            </section>

            <section className="chart-grid">
              <div className="panel">
                <h2>T100 KPI Decomposition</h2>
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
                  Verify that commands exceeding the active compressor (30,000 bbl/day) or shared H2
                  (25,945.1 bbl/day) bound return INFEASIBLE rather than fabricating a schedule.
                </p>
                <form onSubmit={(e) => void handleProbe(e)} className="probe-form">
                  <label className="control-group">
                    <span>Scenario Mode</span>
                    <select
                      value={probeMode}
                      onChange={(e) => setProbeMode(e.target.value as "SCN-A-T125" | "SCN-A-H2CONT")}
                    >
                      <option value="SCN-A-T125">SCN-A-T125 (125 t/d H2)</option>
                      <option value="SCN-A-H2CONT">SCN-A-H2CONT (75 t/d H2)</option>
                    </select>
                  </label>
                  <label className="control-group">
                    <span>Requested Feed (bbl/day)</span>
                    <input
                      type="number"
                      step="1"
                      min="0"
                      value={probeFeedVal}
                      onChange={(e) => setProbeFeedVal(e.target.value)}
                    />
                  </label>
                  <button type="submit" className="btn-primary">
                    Run LP Feasibility Probe
                  </button>
                </form>

                {probeResult && (
                  <div className={probeResult.feasible ? "alert-ok" : "alert-error"}>
                    <strong>{probeResult.feasible ? "FEASIBLE" : "INFEASIBLE"}</strong> — Requested{" "}
                    {probeResult.requested_feed_bbl_per_day.toLocaleString()} bbl/day vs max{" "}
                    {probeResult.max_feed_bbl_per_day.toLocaleString()} bbl/day (
                    <code>{probeResult.binding_constraint}</code>, LP status{" "}
                    <code>{probeResult.lp_feasibility_status}</code>).
                  </div>
                )}
              </div>
            </section>
          </div>
        )}

        {activeTab === "explorer" && <RelateExplorer graphPackage={graphPackage} />}

        {activeTab === "policy" && (
          <PolicyQueue
            token={token}
            session={session}
            branchId={branchId}
            policyState={policyState}
            onRefresh={refreshWorkspace}
          />
        )}

        {activeTab === "investigations" && (
          <InvestigationsPanel
            token={token}
            branchId={branchId}
            cutoffUtc={cutoffUtc}
            investigations={investigations}
            onRefresh={refreshWorkspace}
          />
        )}
      </main>
    </div>
  );
}
