import { memo } from "react";
import type { Backcast } from "../types/api";
import { PlotlyChart } from "./PlotlyChart";

const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const qty = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const compact = new Intl.NumberFormat("en-US", {
  style: "currency", currency: "USD", notation: "compact", maximumFractionDigits: 0,
});

export const BackcastPanel = memo(function BackcastPanel({ backcast: b }: { backcast: Backcast | null }) {
  if (!b || b.comparison_status !== "MODEL_COMPARISON" || b.operating_difference_usd_per_day == null
    || b.execution_and_exogenous_residual_usd_per_day == null || b.quote_effect_usd_per_day == null) {
    return (
      <section className="panel">
        <h2>Margin comparison unavailable</h2>
        <p>{b ? b.comparison_issues.join(" · ") : "Only the baseline has an assumed outcome. This branch has no close."}</p>
      </section>
    );
  }
  const calibration = b.lp_calibration_effect_usd_per_day;
  const operating = b.operating_difference_usd_per_day;
  const values = [calibration, operating, b.execution_and_exogenous_residual_usd_per_day, b.delta_pi_total_usd_per_day];
  const labels = ["Calibration", "Choice", "Unexplained", "Total"];
  const amounts = values.map(usd.format);
  const breakdown = labels.map((label, i) => label + " " + amounts[i]);
  const supply = b.vgo_balance.candidate;
  const runs = [
    ["Original", b.cases.orig_plan, b.orig_closed_loop],
    ["Recalibrated", b.cases.recal_plan, b.recal_closed_loop],
    ["Candidate", b.cases.candidate, b.candidate_closed_loop],
  ] as const;
  const flows = b.cases.recal_plan.setpoints;
  const changed = Object.keys(flows).filter((k) => flows[k] !== b.cases.candidate.setpoints[k]);
  const diesel = b.rate_changes.find((change) => change.rate === "price_ulsd");
  return (
    <section className="panel backcast-panel" aria-label="Baseline backcast">
      <div className="panel-header">
        <h2>Margin change at common prices</h2>
        <span className="badge badge-exposure">Assumed outcome</span>
      </div>
      <div className="small-meta">
        Plan {usd.format(b.pi_orig_plan_usd_per_day)} · Assumed {usd.format(b.pi_actual_usd_per_day)} per day
      </div>
      <PlotlyChart
        ariaLabel={"Change per day. " + breakdown.join(". ")}
        height={204}
        data={[{
          type: "bar", x: labels, y: values, base: [0, calibration, calibration + operating, 0],
          text: values.map(compact.format), textposition: "outside", cliponaxis: false,
          customdata: amounts,
          hovertemplate: "%{x} · %{customdata} per day<extra></extra>",
          marker: { color: ["#0369a1", "#0f766e", "#b45309", "#334155"] },
        }]}
        layout={{
          margin: { l: 50, r: 16, t: 30, b: 36 }, showlegend: false,
          yaxis: { tickformat: "~s", zerolinecolor: "#94a3b8", fixedrange: true },
          xaxis: { fixedrange: true }, bargap: 0.38,
        }}
      />
      <p>
        At the same prices, the operating difference is <strong>{usd.format(operating)} per day</strong>.
        {" "}{changed.length ? changed.length + " setpoints differ." : "The candidate repeats every recalibrated setpoint."}
        {" "}A recoverable opportunity remains unverified.
      </p>
      <div className="backcast-quote">
        <strong>Separate price and cost effect · {usd.format(b.quote_effect_usd_per_day)} per day</strong>
        {diesel && <div>Diesel · {qty.format(diesel.quantity)} bbl/day × ({usd.format(diesel.candidate)} − {usd.format(diesel.reference)}) per barrel</div>}
      </div>
      {!supply.covered && (
        <p>
          <strong>Candidate needs {qty.format(supply.shortfall_bpd)} more bbl/day of vacuum gas oil.</strong>
          {" "}The crude assays yield {qty.format(supply.available_bpd)} bbl/day. The units request
          {" "}{qty.format(supply.required_bpd)}. No stock draw or import covers the gap in this model.
        </p>
      )}
      <details>
        <summary>Trace the LP cases and physical checks</summary>
        <p>{breakdown.join(" · ")} per day.</p>
        <p className="small-meta">The unit and blend screen checks throughput, hydrogen and vapor pressure at the example’s 9 psi limit. It cannot establish a complete schedule or delivery to a particular terminal.</p>
        {runs.map(([label, run, screen]) => (
          <div key={run.case_id} className="backcast-run">
            <strong>{label} · {run.case_id}</strong>
            <div>At its own prices · {usd.format(run.margin_usd_per_day)} per day</div>
            <div>Hydrocracker {qty.format(run.setpoints.hcu_feed_bpd)} bbl/day · Vapor pressure {qty.format(screen.chevron_rvp_psi)} psi</div>
            <div>{screen.closed_loop_feasible ? "Passed the unit and blend screen" : screen.violations.join(" · ")}</div>
            <div className="small-meta">{run.branch_id} · Input SHA-256</div>
            <code>{run.input_digest}</code>
          </div>
        ))}
        <div className="small-meta">Crude assay design basis · SHA-256</div>
        <code>{b.design_basis_sha256}</code>
        <p className="small-meta">The June 22 recalibration is retrospective. The example assumes an outcome below plan. No settlement supports it.</p>
      </details>
    </section>
  );
});
