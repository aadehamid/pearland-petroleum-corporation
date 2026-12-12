import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ApiError,
  fetchFixtureRoster,
  fetchGraphPackage,
  fetchCurrentInvestigations,
  fetchMe,
  fetchCurrentPolicyState,
  fetchWorkspaceOverview,
  loginAccessToken,
  probeFeed,
} from "./client/api";
import { DecisionPanel } from "./components/DecisionPanel";
import { EvidencePanel } from "./components/EvidencePanel";
import { InvestigationsPanel } from "./components/InvestigationsPanel";
import { PlotlyChart } from "./components/PlotlyChart";
import { PolicyQueue } from "./components/PolicyQueue";
import { RelateExplorer } from "./components/RelateExplorer";
import { ScenarioCPanel } from "./components/ScenarioCPanel";
import { TelemetryPanel } from "./components/TelemetryPanel";
import type {
  FeedProbeResult,
  FixtureAccount,
  GraphPackage,
  PolicyState,
  SavedInvestigation,
  UserSession,
  WorkspaceOverview,
} from "./types/api";

type TabId = "overview" | "scenario-c" | "telemetry" | "evidence" | "explorer" | "policy" | "investigations";

const BASELINE = "scn-a-baseline";
const DECISION = "2026-06-15T08:16:00Z";
const COMPARISON = "2026-06-15T10:30:00Z";
const CUTOFF_PRESETS = [
  { label: "08:15 UTC · Earlier view", value: "2026-06-15T08:15:00Z" },
  { label: "08:16 UTC · Planner decision", value: DECISION },
  { label: "10:30 UTC · Fixed comparison", value: COMPARISON },
  { label: "13:15 UTC · Later comparison", value: "2026-06-15T13:15:00Z" },
];

export function App() {
  const [token, setToken] = useState<string | null>(() => sessionStorage.getItem("ppc_access_token"));
  const [session, setSession] = useState<UserSession | null>(null);
  const [roster, setRoster] = useState<FixtureAccount[]>([]);

  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [loginError, setLoginError] = useState<string | null>(null);
  const [loggingIn, setLoggingIn] = useState(false);

  const [activeTab, setActiveTab] = useState<TabId>("overview");
  const [branchId, setBranchId] = useState(BASELINE);
  const [cutoffUtc, setCutoffUtc] = useState(DECISION);

  const [overview, setOverview] = useState<WorkspaceOverview | null>(null);
  const [graphPackage, setGraphPackage] = useState<GraphPackage | null>(null);
  const [policyState, setPolicyState] = useState<PolicyState | null>(null);
  const [investigations, setInvestigations] = useState<SavedInvestigation[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [probeFeedVal, setProbeFeedVal] = useState("30001");
  const [probeMode, setProbeMode] = useState<"SCN-A-T125" | "SCN-A-H2CONT">("SCN-A-T125");
  const [probeResult, setProbeResult] = useState<FeedProbeResult | null>(null);

  // Monotonic generation counter + ref to current params ensure stale branch/cutoff,
  // post-mutation refresh closures, or pre-logout responses can NEVER overwrite active state.
  const requestGenRef = useRef(0);
  const latestParamsRef = useRef({ token, branchId, cutoffUtc });
  latestParamsRef.current = { token, branchId, cutoffUtc };

  useEffect(() => {
    if (import.meta.env.DEV) {
      void fetchFixtureRoster().then(setRoster);
    }
  }, []);

  const comparison = overview?.view === "FIXED_COMPARISON";

  const clearWorkspaceResults = useCallback(() => {
    setOverview(null);
    setGraphPackage(null);
    setPolicyState(null);
    setInvestigations([]);
    setProbeResult(null);
    setLoadError(null);
  }, []);

  function changeScope(nextCutoff: string, nextBranch: string) {
    // Invalidate requests and unmount all previous results in the same event.
    requestGenRef.current++;
    clearWorkspaceResults();
    setBranchId(nextBranch);
    setCutoffUtc(nextCutoff);
    if (nextCutoff < COMPARISON && activeTab !== "evidence") setActiveTab("overview");
  }

  const handleLogout = useCallback(() => {
    requestGenRef.current += 1;
    latestParamsRef.current = { token: null, branchId: latestParamsRef.current.branchId, cutoffUtc: latestParamsRef.current.cutoffUtc };
    sessionStorage.removeItem("ppc_access_token");
    setToken(null);
    setActiveTab("overview");
    setBranchId(BASELINE);
    setCutoffUtc(DECISION);
    setSession(null);
    clearWorkspaceResults();
  }, [clearWorkspaceResults]);

  const refreshWorkspace = useCallback(async () => {
    const { token: activeToken, branchId: activeBranch, cutoffUtc: activeCutoff } = latestParamsRef.current;
    if (!activeToken) return;
    const gen = ++requestGenRef.current;
    setLoadError(null);
    try {
      const me = await fetchMe(activeToken);
      if (gen !== requestGenRef.current || latestParamsRef.current.token !== activeToken) return;
      setSession(me);

      const ov = await fetchWorkspaceOverview(activeToken, activeBranch, activeCutoff);
      if (gen !== requestGenRef.current) return;
      const effective = Date.parse(ov.cutoff_utc);
      if (!Number.isFinite(effective) || effective > Date.parse(activeCutoff)
          || ov.branch_id !== activeBranch || !me.roles.includes(ov.reader_role)
          || (ov.view !== "DECISION" && ov.view !== "FIXED_COMPARISON")) {
        throw new Error("Workspace scope mismatch");
      }
      if (ov.view === "FIXED_COMPARISON") {
        if (effective < Date.parse(COMPARISON)) throw new Error("Invalid comparison time");
        const [pkg, pol, inv] = await Promise.all([
          fetchGraphPackage(activeToken, activeBranch, ov.cutoff_utc),
          fetchCurrentPolicyState(activeToken, activeBranch),
          fetchCurrentInvestigations(activeToken),
        ]);
        if (gen !== requestGenRef.current) return;
        setGraphPackage(pkg);
        setPolicyState(pol);
        setInvestigations(inv.investigations);
      } else {
        setActiveTab((tab) => tab === "evidence" ? tab : "overview");
      }
      setOverview(ov);
    } catch (err) {
      if (gen !== requestGenRef.current || latestParamsRef.current.token !== activeToken) return;
      if (err instanceof ApiError && err.status === 401) {
        handleLogout();
        return;
      }
      setLoadError("This view is unavailable. Try again or choose another cutoff.");
    }
  }, [handleLogout]);

  useEffect(() => {
    void refreshWorkspace();
  }, [token, branchId, cutoffUtc, refreshWorkspace]);

  const handleLogin = async (e: FormEvent) => {
    e.preventDefault();
    setLoggingIn(true);
    setLoginError(null);
    setLoadError(null);
    try {
      const tok = await loginAccessToken(username.trim(), password);
      sessionStorage.setItem("ppc_access_token", tok);
      setPassword("");
      setToken(tok);
    } catch (err) {
      setLoginError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setLoggingIn(false);
    }
  };

  const handleProbe = async (e: FormEvent) => {
    e.preventDefault();
    if (!token) return;
    const val = Number(probeFeedVal);
    if (!Number.isFinite(val) || val < 0) return;
    const gen = requestGenRef.current;
    try {
      const res = await probeFeed(token, branchId, val, probeMode, cutoffUtc);
      if (gen !== requestGenRef.current) return;
      setProbeResult(res);
    } catch (err) {
      if (gen !== requestGenRef.current) return;
      if (err instanceof ApiError && err.status === 401) {
        handleLogout();
        return;
      }
      setLoadError("This view is unavailable. Try again or choose another cutoff.");
    }
  };

  const feedChartData = useMemo(() => {
    if (overview?.view !== "FIXED_COMPARISON" || !overview.trajectories.child_24k) return [];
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

  const feedChartLayout = useMemo(
    () => ({
      yaxis: { title: "HCU Feed (bbl/day)", range: [20000, 38000] },
      xaxis: { title: "Time (UTC)" },
      legend: { orientation: "h", y: -0.22 },
    }),
    [],
  );

  const backcastChartData = useMemo(() => {
    if (overview?.view !== "FIXED_COMPARISON" || !overview.backcast) return [];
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

  if (!token || !session) {
    return (
      <main className="login-shell">
        <div className="login-card">
          <div className="brand-kicker">PEARLAND PETROLEUM CORPORATION</div>
          <h1>Enterprise Intelligence Workspace</h1>
          <p className="muted">
            Choose the planner view to decide with the evidence available at 08:16 UTC.
            The comparison includes later outcomes.
          </p>
          <form onSubmit={(e) => void handleLogin(e)} className="form-stack">
            <label className="field-label" htmlFor="ppc-user">
              Username
            </label>
            <input
              id="ppc-user"
              type="text"
              autoComplete="username"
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
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
            <label className="field-label" htmlFor="ppc-start">Start in</label>
            <select id="ppc-start" value={cutoffUtc} onChange={(e) => setCutoffUtc(e.target.value)}>
              {CUTOFF_PRESETS.filter((p) => p.value === DECISION || p.value === COMPARISON).map((p) => (
                <option key={p.value} value={p.value}>{p.label}</option>
              ))}
            </select>
            {(loginError || loadError) && (
              <div className="alert-error">{loginError ?? loadError}</div>
            )}
            <button type="submit" className="btn-primary" disabled={loggingIn}>
              {loggingIn ? "Signing in..." : "Sign In"}
            </button>
          </form>

          {import.meta.env.DEV && roster.length > 0 && (
            <div className="roster-box">
              <div className="field-label">Dev fixture personas (click to fill username)</div>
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
              {comparison ? "Fixed comparison · Includes later outcomes" : "Scenario A · June 15, 2026"}
            </div>
          </div>
        </div>

        <div className="topbar-controls">
          <label className="control-group">
            <span>Branch</span>
            <select value={branchId} disabled={!comparison} onChange={(e) => changeScope(cutoffUtc, e.target.value)}>
              {(overview?.available_branches ?? [BASELINE]).map((branch) => (
                <option key={branch} value={branch}>{branch}</option>
              ))}
            </select>
          </label>
          <label className="control-group">
            <span>Knowledge Cutoff (UTC)</span>
            <select value={cutoffUtc} onChange={(e) => changeScope(
              e.target.value, e.target.value < COMPARISON ? BASELINE : branchId,
            )}>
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
            ["overview", comparison ? "Scenario A & Plotly Charts" : "Scenario A decision"],
            ["scenario-c", "Scenario C: Harvey & UC-4"],
            ["telemetry", "OT Telemetry, Alarms & SIS"],
            ["evidence", "Evidence & Reports (PPC-018)"],
            ["explorer", "Relate WASM Context Explorer"],
            ["policy", "Policy Gate & Approvals"],
            ["investigations", "Saved As-Of Investigations"],
          ] as Array<[TabId, string]>
        ).filter(([id]) => comparison || id === "overview" || id === "evidence").map(([id, label]) => (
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

        {!overview && !loadError && <p role="status">Loading the selected view…</p>}
        {activeTab === "overview" && overview?.view === "DECISION" && (
          <DecisionPanel key={overview.cutoff_utc} token={token} overview={overview}
            onUnauthorized={handleLogout} openEvidence={() => setActiveTab("evidence")} />
        )}
        {activeTab === "overview" && comparison && overview.branch_deltas && (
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
                  <span
                    className={
                      overview.infeasible_probe_30001
                        ? "badge badge-danger"
                        : "badge badge-status-warn"
                    }
                  >
                    {overview.infeasible_probe_30001?.feasibility_status ?? "UNRESOLVED"}
                  </span>
                </div>
                {overview.infeasible_probe_30001 ? (
                  <>
                    <div className="metric-value">
                      Cap {overview.infeasible_probe_30001.frozen_cap_bpd.toLocaleString()}{" "}
                      <span className="metric-unit">bbl/day</span>
                    </div>
                    <div className="muted small-meta">
                      {overview.infeasible_probe_30001.binding_constraint} ·{" "}
                      {overview.infeasible_probe_30001.provenance_class}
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
                <h2>HCU Feed Trajectory: Baseline vs Child Fork (plotly.js)</h2>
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
                {overview.physics_bounds && overview.selected_lp_run ? (
                  <p className="muted">
                    Verify that commands exceeding the active compressor bound (
                    {overview.physics_bounds.scn_a_t125.max_feed_bbl_per_day.toLocaleString()}{" "}
                    bbl/day) or shared H2 bound (
                    {overview.physics_bounds.scn_a_h2cont.max_feed_bbl_per_day.toLocaleString()}{" "}
                    bbl/day) return INFEASIBLE rather than fabricating a schedule (
                    {overview.selected_lp_run.provenance_class}).
                  </p>
                ) : (
                  <p className="muted">
                    Derate bounds are UNRESOLVED at cutoff {overview.cutoff_utc}. Probes at this
                    cutoff return nondisclosing UNRESOLVED.
                  </p>
                )}
                <form onSubmit={(e) => void handleProbe(e)} className="probe-form">
                  <label className="control-group">
                    <span>Scenario Mode</span>
                    <select
                      value={probeMode}
                      onChange={(e) => setProbeMode(e.target.value as "SCN-A-T125" | "SCN-A-H2CONT")}
                    >
                      <option value="SCN-A-T125">
                        SCN-A-T125
                        {overview.physics_bounds
                          ? ` (${overview.physics_bounds.scn_a_t125.h2_headroom_t_per_day} t/d H2)`
                          : ""}
                      </option>
                      <option value="SCN-A-H2CONT">
                        SCN-A-H2CONT
                        {overview.physics_bounds
                          ? ` (${overview.physics_bounds.scn_a_h2cont.h2_headroom_t_per_day} t/d H2)`
                          : ""}
                      </option>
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
        )}

        {comparison && activeTab === "scenario-c" && (
          <ScenarioCPanel token={token} onUnauthorized={handleLogout} />
        )}

        {comparison && activeTab === "telemetry" && (
          <TelemetryPanel token={token} onUnauthorized={handleLogout} />
        )}

        {activeTab === "evidence" && overview && (
          <EvidencePanel key={overview.cutoff_utc} token={token} cutoffUtc={overview.cutoff_utc}
            readerRole={overview.reader_role} clamped={overview.cutoff_utc !== cutoffUtc} onUnauthorized={handleLogout} />
        )}

        {comparison && activeTab === "explorer" && <RelateExplorer graphPackage={graphPackage} />}

        {comparison && (activeTab === "policy" || activeTab === "investigations") && (
          <p className="muted">Current work. The selected time applies to the scenario snapshot only.</p>
        )}

        {comparison && activeTab === "policy" && (
          <PolicyQueue
            token={token}
            session={session}
            branchId={branchId}
            policyState={policyState}
            onRefresh={refreshWorkspace}
            onUnauthorized={handleLogout}
          />
        )}

        {comparison && activeTab === "investigations" && (
          <InvestigationsPanel
            token={token}
            branchId={branchId}
            cutoffUtc={overview.cutoff_utc}
            investigations={investigations}
            onRefresh={refreshWorkspace}
            onUnauthorized={handleLogout}
          />
        )}
      </main>
    </div>
  );
}
