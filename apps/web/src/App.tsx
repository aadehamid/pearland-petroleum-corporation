import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError,
  fetchFixtureRoster,
  fetchGraphPackage,
  fetchCurrentInvestigations,
  fetchMe,
  fetchCurrentPolicyState,
  fetchWorkspaceOverview,
  loginAccessToken,
} from "./client/api";
import { DecisionPanel } from "./components/DecisionPanel";
import { EvidencePanel } from "./components/EvidencePanel";
import { InvestigationsPanel } from "./components/InvestigationsPanel";
import { RelateExplorer } from "./components/RelateExplorer";
import { ScenarioCPanel } from "./components/ScenarioCPanel";
import { TelemetryPanel } from "./components/TelemetryPanel";
import type {
  FixtureAccount,
  GraphPackage,
  PolicyState,
  SavedInvestigation,
  UserSession,
  WorkspaceOverview,
} from "./types/api";

// Keep module failures inside the same request boundary as the data.
class WorkspaceScriptError extends Error {}

function loadScript<T>(script: Promise<T>): Promise<T> {
  return script.catch(() => { throw new WorkspaceScriptError(); });
}

async function loadComparisonPanels() {
  const [view, queue] = await Promise.all([
    loadScript(import("./components/ComparisonOverview")),
    loadScript(import("./components/PolicyQueue")),
  ]);
  return { Overview: view.default, PolicyQueue: queue.PolicyQueue };
}

type TabId = "overview" | "scenario-c" | "telemetry" | "evidence" | "explorer" | "policy" | "investigations";

const BASELINE = "scn-a-baseline";
const DECISION = "2026-06-15T08:16:00Z";
const COMPARISON = "comparison";
const LATER = "later";
type ComparisonCutoffs = typeof import("./comparisonCutoffs").cutoffs;

function isComparison(choice: string): choice is keyof ComparisonCutoffs {
  return choice === COMPARISON || choice === LATER;
}

const EARLY_CHOICES = [
  { label: "08:15 UTC · Earlier view", value: "2026-06-15T08:15:00Z" },
  { label: "08:16 UTC · Planner decision", value: DECISION },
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
  const [choice, setChoice] = useState(DECISION);
  const [comparisonTimes, setComparisonTimes] = useState<ComparisonCutoffs | null>(null);

  const [overview, setOverview] = useState<WorkspaceOverview | null>(null);
  const [graphPackage, setGraphPackage] = useState<GraphPackage | null>(null);
  const [policyState, setPolicyState] = useState<PolicyState | null>(null);
  const [investigations, setInvestigations] = useState<SavedInvestigation[]>([]);
  const [panels, setPanels] = useState<Awaited<ReturnType<typeof loadComparisonPanels>> | null>(null);
  const [loadError, setLoadError] = useState<{ kind: "view" | "script"; receipt?: string } | null>(null);
  // A retry must never substitute the example revision for the one the user entered.
  const [sourceRevision, setSourceRevision] = useState<string>();

  // Monotonic generation counter + ref to current params ensure stale branch/cutoff,
  // post-mutation refresh closures, or pre-logout responses can NEVER overwrite active state.
  const requestGenRef = useRef(0);
  const latestParamsRef = useRef({ token, branchId, choice });
  latestParamsRef.current = { token, branchId, choice };

  useEffect(() => {
    if (import.meta.env.DEV) {
      void fetchFixtureRoster().then(setRoster);
    }
  }, []);

  const comparison = overview?.view === "FIXED_COMPARISON";
  const details = comparison ? overview.comparison_details : undefined;

  const requestedTime = comparisonTimes && isComparison(choice) ? comparisonTimes[choice] : choice;
  const choices = [
    ...EARLY_CHOICES,
    { value: COMPARISON, label: comparisonTimes
      ? comparisonTimes.comparison.slice(11, 16) + " UTC · Fixed comparison" : "Fixed comparison" },
  ];
  if (comparisonTimes || choice === LATER) {
    choices.push({ value: LATER, label: comparisonTimes
      ? comparisonTimes.later.slice(11, 16) + " UTC · Later comparison" : "Later comparison" });
  }

  const clearWorkspaceResults = useCallback(() => {
    setOverview(null);
    setPanels(null);
    setComparisonTimes(null);
    setGraphPackage(null);
    setPolicyState(null);
    setInvestigations([]);
    setLoadError(null);
  }, []);

  function changeScope(nextChoice: string, nextBranch: string) {
    // Invalidate requests and unmount all previous results in the same event.
    requestGenRef.current++;
    clearWorkspaceResults();
    setSourceRevision(undefined);
    setBranchId(nextBranch);
    setChoice(nextChoice);
    if (!isComparison(nextChoice) && activeTab !== "evidence") setActiveTab("overview");
  }

  const handleLogout = useCallback(() => {
    requestGenRef.current += 1;
    latestParamsRef.current = { token: null, branchId: latestParamsRef.current.branchId, choice: latestParamsRef.current.choice };
    sessionStorage.removeItem("ppc_access_token");
    setToken(null);
    setActiveTab("overview");
    setBranchId(BASELINE);
    setChoice(DECISION);
    setSession(null);
    setSourceRevision(undefined);
    clearWorkspaceResults();
  }, [clearWorkspaceResults]);

  const refreshWorkspace = useCallback(async (receipt?: string) => {
    const { token: activeToken, branchId: activeBranch, choice: activeChoice } = latestParamsRef.current;
    if (!activeToken) return;
    const gen = ++requestGenRef.current;
    setLoadError(null);
    try {
      const me = await fetchMe(activeToken);
      if (gen !== requestGenRef.current || latestParamsRef.current.token !== activeToken) return;
      setSession(me);

      const times = isComparison(activeChoice)
        ? (await loadScript(import("./comparisonCutoffs"))).cutoffs
        : null;
      if (gen !== requestGenRef.current) return;
      const activeCutoff = times && isComparison(activeChoice) ? times[activeChoice] : activeChoice;
      const ov = await fetchWorkspaceOverview(activeToken, activeBranch, activeCutoff);
      if (gen !== requestGenRef.current) return;
      const effective = Date.parse(ov.cutoff_utc);
      if (!Number.isFinite(effective) || effective > Date.parse(activeCutoff)
          || ov.branch_id !== activeBranch || !me.roles.includes(ov.reader_role)
          || (ov.view !== "DECISION" && ov.view !== "FIXED_COMPARISON")) {
        throw new Error("Workspace scope mismatch");
      }
      if (ov.view === "FIXED_COMPARISON") {
        if (!times || effective < Date.parse(times.comparison) || !ov.comparison_details?.probe_modes.length) {
          throw new Error("Invalid comparison");
        }
        const [components, pkg, pol, inv] = await Promise.all([
          loadComparisonPanels(),
          fetchGraphPackage(activeToken, activeBranch, ov.cutoff_utc),
          fetchCurrentPolicyState(activeToken, activeBranch),
          fetchCurrentInvestigations(activeToken),
        ]);
        if (gen !== requestGenRef.current) return;
        setPanels(components);
        setGraphPackage(pkg);
        setPolicyState(pol);
        setInvestigations(inv.investigations);
      } else {
        setActiveTab((tab) => tab === "evidence" ? tab : "overview");
      }
      setComparisonTimes(times);
      setOverview(ov);
    } catch (err) {
      if (gen !== requestGenRef.current || latestParamsRef.current.token !== activeToken) return;
      if (err instanceof ApiError && err.status === 401) {
        handleLogout();
        return;
      }
      clearWorkspaceResults();
      const interrupted = err instanceof TypeError || (err instanceof ApiError && err.status >= 500);
      setLoadError({
        kind: err instanceof WorkspaceScriptError ? "script" : "view",
        receipt: interrupted ? receipt : undefined,
      });
    }
  }, [clearWorkspaceResults, handleLogout]);

  useEffect(() => {
    void refreshWorkspace();
  }, [token, branchId, choice, refreshWorkspace]);

  async function refreshAfterWrite(receipt: string) {
    // A late write confirmation belongs only to the session and selection that made it.
    const current = latestParamsRef.current;
    if (token === current.token && branchId === current.branchId && choice === current.choice) {
      await refreshWorkspace(receipt);
    }
  }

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

  // A missing build file can stay cached as a failed import. A fresh page loads
  // the current build and opens the Planner without restoring comparison data.
  const unavailable = loadError && (
    <div className="alert-error action-row" role="alert">
      {loadError.receipt && <span>{loadError.receipt}</span>}
      {loadError.kind === "script" ? (
        <>
          <span>The comparison is unavailable. Reload to return to the planner.</span>
          <button type="button" className="btn-secondary" onClick={() => window.location.reload()}>
            Reload workspace
          </button>
        </>
      ) : (
        <>
          <span>This view is unavailable. Try again or choose another cutoff.</span>
          <button type="button" className="btn-secondary" onClick={() => void refreshWorkspace(loadError.receipt)}>
            Retry this view
          </button>
        </>
      )}
    </div>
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
            <select id="ppc-start" value={choice} onChange={(e) => setChoice(e.target.value)}>
              {choices.filter((p) => p.value === DECISION || p.value === COMPARISON).map((p) => (
                <option key={p.value} value={p.value}>{p.label}</option>
              ))}
            </select>
            {loginError ? <div className="alert-error">{loginError}</div> : unavailable}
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
            <select value={branchId} disabled={!comparison} onChange={(e) => changeScope(choice, e.target.value)}>
              {(overview?.available_branches ?? [branchId]).map((branch) => (
                <option key={branch} value={branch}>{branch}</option>
              ))}
            </select>
          </label>
          <label className="control-group">
            <span>Knowledge Cutoff (UTC)</span>
            <select value={choice} onChange={(e) => changeScope(
              e.target.value, isComparison(e.target.value) ? branchId : BASELINE,
            )}>
              {choices.map((p) => (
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
        {unavailable}

        {!overview && !loadError && <p role="status">Loading the selected view…</p>}
        {activeTab === "overview" && overview?.view === "DECISION" && (
          <DecisionPanel key={overview.cutoff_utc} token={token} overview={overview}
            onUnauthorized={handleLogout} openEvidence={() => setActiveTab("evidence")} />
        )}
        {comparison && details && panels && (
          <panels.Overview
            key={overview.branch_id + overview.cutoff_utc}
            active={activeTab === "overview"}
            token={token}
            overview={overview}
            details={details}
            onUnauthorized={handleLogout}
          />
        )}

        {comparison && activeTab === "scenario-c" && (
          <ScenarioCPanel token={token} onUnauthorized={handleLogout} />
        )}

        {comparison && activeTab === "telemetry" && (
          <TelemetryPanel token={token} onUnauthorized={handleLogout} />
        )}

        {activeTab === "evidence" && overview && (
          <EvidencePanel key={overview.cutoff_utc} token={token} cutoffUtc={overview.cutoff_utc}
            readerRole={overview.reader_role} clamped={overview.cutoff_utc !== requestedTime} onUnauthorized={handleLogout} />
        )}

        {comparison && activeTab === "explorer" && <RelateExplorer graphPackage={graphPackage} />}

        {comparison && (activeTab === "policy" || activeTab === "investigations") && (
          <p className="muted">Current work. The selected time applies to the scenario snapshot only.</p>
        )}

        {comparison && details && panels && activeTab === "policy" && (
          <panels.PolicyQueue
            token={token}
            session={session}
            branchId={branchId}
            policyState={policyState}
            examples={details.examples}
            exampleLabel={details.tier1_label}
            sourceRevision={sourceRevision}
            setSourceRevision={setSourceRevision}
            onRefresh={refreshAfterWrite}
            onUnauthorized={handleLogout}
          />
        )}

        {comparison && activeTab === "investigations" && (
          <InvestigationsPanel
            token={token}
            branchId={branchId}
            cutoffUtc={overview.cutoff_utc}
            investigations={investigations}
            onRefresh={refreshAfterWrite}
            onUnauthorized={handleLogout}
          />
        )}
      </main>
    </div>
  );
}
