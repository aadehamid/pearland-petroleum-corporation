import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, fetchScenarioC } from "../client/api";
import type {
  ScenarioCMode,
  ScenarioCRealization,
  ScenarioCResponse,
} from "../types/api";
import { PlotlyChart } from "./PlotlyChart";

interface Props {
  token: string;
  onUnauthorized: () => void;
}

const SCNC_CUTOFFS = [
  { label: "2017-08-24T12:00:00Z (Pre-Advisory Baseline)", value: "2017-08-24T12:00:00Z" },
  { label: "2017-08-26T12:00:00Z (Landfall +48h Active Flood)", value: "2017-08-26T12:00:00Z" },
  { label: "2017-08-31T12:00:00Z (Post-Landfall Advisories)", value: "2017-08-31T12:00:00Z" },
  { label: "2017-09-15T12:00:00Z (Post-Trough Retrospective Backcast)", value: "2017-09-15T12:00:00Z" },
];

const REALIZATIONS: Array<{ label: string; value: ScenarioCRealization }> = [
  { label: "Mild Outer Band (15% curtailment, 153k bbl/d)", value: "MILD_OUTER_BAND" },
  { label: "Harvey Median Flood (37% curtailment, 113.4k bbl/d)", value: "HARVEY_MEDIAN_FLOOD" },
  { label: "Severe Flood Min Turndown (41.7% floor, 105k bbl/d)", value: "SEVERE_FLOOD_MIN_TURNDOWN" },
];

const MODES: Array<{ label: string; value: ScenarioCMode }> = [
  { label: "Balanced Baseline", value: "balanced" },
  { label: "Max Distillate (ULSD Priority)", value: "max_distillate" },
  { label: "Max Gasoline", value: "max_gasoline" },
];

export function ScenarioCPanel({ token, onUnauthorized }: Props) {
  const [cutoffUtc, setCutoffUtc] = useState("2017-08-26T12:00:00Z");
  const [modeSwing, setModeSwing] = useState<ScenarioCMode>("max_distillate");
  const [realization, setRealization] = useState<ScenarioCRealization>("HARVEY_MEDIAN_FLOOD");
  const [data, setData] = useState<ScenarioCResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const reqGenRef = useRef(0);

  const load = useCallback(async () => {
    const gen = ++reqGenRef.current;
    setLoading(true);
    setError(null);
    try {
      const res = await fetchScenarioC(token, cutoffUtc, modeSwing, realization);
      if (gen !== reqGenRef.current) return;
      setData(res);
    } catch (err) {
      if (gen !== reqGenRef.current) return;
      setData(null);
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (gen === reqGenRef.current) setLoading(false);
    }
  }, [token, cutoffUtc, modeSwing, realization, onUnauthorized]);

  useEffect(() => {
    void load();
  }, [load]);

  const modeChartData = useMemo(() => {
    if (!data?.uc4_mode_swing) return [];
    const modes = data.uc4_mode_swing.modes;
    const labels = ["Balanced", "Max Distillate", "Max Gasoline"];
    const keys: ScenarioCMode[] = ["balanced", "max_distillate", "max_gasoline"];
    return [
      {
        type: "bar",
        name: "LP Margin (USD/day)",
        x: labels,
        y: keys.map((k) => modes[k].margin_usd_per_day),
        marker: {
          color: keys.map((k) => (k === modeSwing ? "#0f4c5c" : "#9aa7b2")),
        },
      },
    ];
  }, [data, modeSwing]);

  const modeChartLayout = useMemo(
    () => ({
      yaxis: { title: "Daily Margin (USD/day)" },
      showlegend: false,
    }),
    [],
  );

  return (
    <div className="overview-stack">
      <section className="panel">
        <div className="panel-header">
          <div>
            <h2>Scenario C: Hurricane Harvey Disruption &amp; UC-4 Mode Swing</h2>
            <p className="muted small-meta">
              Cutoff-enforced NOAA/NHC advisories, EIA PADD 3 trough, PyMC rainfall/wind/surge posterior, and
              Pyomo+HiGHS UC-4 mode comparison (ADR-0077 D-14).
            </p>
          </div>
          {data && <span className="badge badge-model">{data.cutoff_phase}</span>}
        </div>

        <div className="topbar-controls" style={{ flexWrap: "wrap", gap: "0.75rem", marginBottom: "1rem" }}>
          <label className="control-group">
            <span>Harvey Cutoff (UTC)</span>
            <select value={cutoffUtc} onChange={(e) => setCutoffUtc(e.target.value)}>
              {SCNC_CUTOFFS.map((c) => (
                <option key={c.value} value={c.value}>
                  {c.label}
                </option>
              ))}
            </select>
          </label>
          <label className="control-group">
            <span>Curtailment Realization</span>
            <select
              value={realization}
              onChange={(e) => setRealization(e.target.value as ScenarioCRealization)}
            >
              {REALIZATIONS.map((r) => (
                <option key={r.value} value={r.value}>
                  {r.label}
                </option>
              ))}
            </select>
          </label>
          <label className="control-group">
            <span>UC-4 Mode Swing</span>
            <select
              value={modeSwing}
              onChange={(e) => setModeSwing(e.target.value as ScenarioCMode)}
            >
              {MODES.map((m) => (
                <option key={m.value} value={m.value}>
                  {m.label}
                </option>
              ))}
            </select>
          </label>
        </div>

        {error && <div className="alert-error">{error}</div>}
        {loading && <div className="muted">Loading Scenario C cutoff view...</div>}

        {data && (
          <>
            <section className="kpi-strip">
              <div className="metric-card">
                <div className="metric-top">
                  <span className="metric-title">Effective Crude Charge</span>
                  <span className="badge badge-neutral">{data.realization_kpis.provenance_class}</span>
                </div>
                <div className="metric-value">
                  {data.realization_kpis.effective_crude_charge_bbl_per_day.toLocaleString()}{" "}
                  <span className="metric-unit">bbl/d</span>
                </div>
                <div className="muted small-meta">Design-basis floor 105,000 bbl/d</div>
              </div>

              <div className="metric-card">
                <div className="metric-top">
                  <span className="metric-title">ULSD / All-Product OTIF</span>
                  <span className="badge badge-neutral">{data.realization_kpis.provenance_class}</span>
                </div>
                <div className="metric-value">
                  {data.realization_kpis.expected_ulsd_otif_pct.toFixed(2)}% /{" "}
                  {data.realization_kpis.expected_all_product_otif_pct.toFixed(2)}%
                </div>
                <div className="muted small-meta">
                  Penalty ${data.realization_kpis.expected_all_product_customer_penalty_usd.toLocaleString()} (all
                  products)
                </div>
              </div>

              <div className="metric-card">
                <div className="metric-top">
                  <span className="metric-title">Policy Gate Tier</span>
                  <span className="badge badge-status-warn">
                    {data.policy_classification ? data.policy_classification.authority_class : "PRE-ADVISORY"}
                  </span>
                </div>
                <div className="metric-value">
                  {data.policy_classification
                    ? `Tier ${data.policy_classification.tier}`
                    : "Nominal Ops"}
                </div>
                <div className="muted small-meta">
                  {data.policy_classification?.required_approver_role ?? "No curtailment approval required"}
                </div>
              </div>

              <div className="metric-card">
                <div className="metric-top">
                  <span className="metric-title">Visible NHC Advisories</span>
                  <span className="badge badge-status-ok">OBSERVED</span>
                </div>
                <div className="metric-value">{data.advisories_visible.length}</div>
                <div className="muted small-meta">Cutoff {data.cutoff_utc}</div>
              </div>
            </section>

            {data.uc4_mode_swing && (
              <div className="panel" style={{ marginTop: "1rem" }}>
                <div className="panel-header">
                  <div>
                    <h3>UC-4 Mode-Swing LP Margin Comparison</h3>
                    <p className="muted small-meta">
                      Recommended: <strong>{data.uc4_mode_swing.recommended_mode}</strong> · Selected uplift vs
                      balanced:{" "}
                      <strong>
                        ${data.uc4_mode_swing.margin_uplift_vs_balanced_usd_per_day.toLocaleString()}/day
                      </strong>
                    </p>
                  </div>
                  <span className="badge badge-model">MODEL_QUANTIFIED</span>
                </div>
                <PlotlyChart
                  data={modeChartData}
                  layout={modeChartLayout}
                  height={260}
                  ariaLabel="UC-4 mode-swing daily LP margin comparison"
                />
              </div>
            )}

            {data.pymc_posterior_summary &&
              data.eia_padd3_trough_visible &&
              data.eia_padd3_summary?.derived_metrics && (
                <div className="panel" style={{ marginTop: "1rem" }}>
                  <div className="panel-header">
                    <h3>Retrospective Post-Trough PyMC Attribution &amp; EIA PADD 3 Trough</h3>
                    <span className="badge badge-neutral">ESTIMATED + OBSERVED + DERIVED</span>
                  </div>
                  <p className="muted small-meta">
                    PyMC posterior curtailment mean{" "}
                    <strong>{(data.pymc_posterior_summary.curtailment_mean * 100).toFixed(2)}%</strong> (90% CI{" "}
                    {(data.pymc_posterior_summary.curtailment_p05 * 100).toFixed(1)}%–
                    {(data.pymc_posterior_summary.curtailment_p95 * 100).toFixed(1)}%) · Rainfall flood contribution{" "}
                    <strong>
                      {(data.pymc_posterior_summary.rainfall_flood_contribution_mean * 100).toFixed(1)} pp
                    </strong>{" "}
                    vs local wind{" "}
                    <strong>
                      {(data.pymc_posterior_summary.local_wind_contribution_mean * 100).toFixed(2)} pp
                    </strong>{" "}
                    · EIA PADD 3 utilization dropped from{" "}
                    {data.eia_padd3_summary.observed_values.padd3_util_pre_pct}% to{" "}
                    {data.eia_padd3_summary.observed_values.padd3_util_trough_pct}% (
                    {data.eia_padd3_summary.derived_metrics.padd3_util_drop_rel_pct}%, week ending{" "}
                    {data.eia_padd3_summary.observed_values.trough_week_ending_date}).
                  </p>
                </div>
              )}
          </>
        )}
      </section>
    </div>
  );
}
