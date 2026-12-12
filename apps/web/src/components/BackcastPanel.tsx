import { memo } from "react";
import type { Backcast } from "../types/api";
import { PlotlyChart } from "./PlotlyChart";

const cuts = [
  ["VGO", "Vacuum gas oil"], ["NAPHTHA", "Naphtha"], ["KEROSENE", "Kerosene"],
  ["AGO", "Atmospheric gas oil"], ["VACUUM_RESIDUE", "Vacuum residue"],
] as const;
const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const qty = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const quoteQty = new Intl.NumberFormat("en-US", { maximumFractionDigits: 5 });
const compact = new Intl.NumberFormat("en-US", {
  style: "currency", currency: "USD", notation: "compact", maximumFractionDigits: 0,
});

export const BackcastPanel = memo(function BackcastPanel({ backcast: b }: { backcast: Backcast | null }) {
  if (!b) {
    return (
      <section className="panel">
        <h2>Margin comparison unavailable</h2>
        <p>Only the baseline has an assumed outcome. This branch has no close.</p>
      </section>
    );
  }
  const calibration = b.lp_calibration_effect_usd_per_day;
  const operating = b.operating_difference_usd_per_day;
  const comparable = b.comparison_status === "MODEL_COMPARISON" && operating != null;
  const remainder = comparable ? b.execution_and_exogenous_residual_usd_per_day : b.unattributed_after_calibration_usd_per_day;
  if (remainder == null) return <section className="panel"><h2>Margin comparison unavailable</h2></section>;
  const values = [calibration, ...(comparable ? [operating] : []), remainder, b.delta_pi_total_usd_per_day];
  const base = comparable ? [0, calibration, calibration + operating, 0] : [0, calibration, 0];
  const labels = ["Calibration", ...(comparable ? ["Operating"] : []), "Unexplained", "Total"];
  const amounts = values.map(usd.format);
  const breakdown = labels.map((label, i) => label + " " + amounts[i]);
  const supply = b.cut_balance.candidate.VGO;
  const original = b.cut_balance.orig_plan.VGO;
  const runs = [
    ["Original", b.cases.orig_plan, b.orig_closed_loop],
    ["Recalibrated", b.cases.recal_plan, b.recal_closed_loop],
    ["Candidate", b.cases.candidate, b.candidate_closed_loop],
  ] as const;
  const flows = b.cases.recal_plan.setpoints;
  const changed = Object.keys(flows).filter((k) => flows[k] !== b.cases.candidate.setpoints[k]);
  const issued = b.issued_price_comparison;
  return (
    <section className="panel backcast-panel" aria-label="Baseline backcast">
      <div className="panel-header">
        <h2>Margin change from plan</h2>
        <span className="badge badge-exposure">Assumed outcome</span>
      </div>
      <div className="small-meta">
        June 22 retrospective · Plan {usd.format(b.pi_orig_plan_usd_per_day)} · Assumed {usd.format(b.assumed_outcome_usd_per_day)} per day
      </div>
      <PlotlyChart
        ariaLabel={"Change per day. " + breakdown.join(". ")}
        height={204}
        data={[{
          type: "bar", x: labels, y: values, base,
          text: values.map(compact.format), textposition: "outside", cliponaxis: false,
          customdata: amounts,
          hovertemplate: "%{x} · %{customdata} per day<extra></extra>",
          marker: { color: ["#0369a1", ...(comparable ? ["#0f766e"] : []), "#b45309", "#334155"] },
        }]}
        layout={{
          margin: { l: 50, r: 16, t: 30, b: 36 }, showlegend: false,
          yaxis: { tickformat: "~s", zerolinecolor: "#94a3b8", fixedrange: true },
          xaxis: { fixedrange: true }, bargap: 0.38,
        }}
      />
      <p>
        {comparable
          ? <>At the same prices, the operating difference is <strong>{usd.format(operating)} per day</strong>.</>
          : <strong>Operating comparison blocked.</strong>}
        {" "}{changed.length ? changed.length + " setpoints differ." : "The candidate repeats every recalibrated setpoint."}
        {" "}PPC cannot verify a recoverable gain.
      </p>
      <div className="backcast-quote">
        <strong>Separate price and cost effect · {usd.format(b.quote_effect_usd_per_day)} per day</strong>
        {b.rate_changes.map((rate) => (
          <div key={rate.rate}>
            {rate.rate === "price_ulsd" ? "Diesel" : rate.rate} · {rate.sign === -1 ? "−" : ""}
            {quoteQty.format(rate.quantity)} {rate.unit === "USD/t" ? "t" : "bbl"}/day ×
            {" "}({usd.format(rate.candidate)} − {usd.format(rate.reference)}) {rate.unit}
          </div>
        ))}
      </div>
      <p>
        At nominal cut points, the original plan needs <strong>{qty.format(original.shortfall_bpd)} more
        bbl/day of vacuum gas oil</strong> than its crude supplies. The candidate requires
        {" "}{qty.format(supply.required_bpd)} of {qty.format(supply.available_bpd)} bbl/day available.
      </p>
      <details>
        <summary>Trace the LP cases and physical checks</summary>
        {b.comparison_issues.length > 0 && <p>{b.comparison_issues.join(" · ")}</p>}
        <p>{breakdown.join(" · ")} per day.</p>
        <p className="small-meta">The unit and blend screen checks throughput, hydrogen and vapor pressure at the example’s 9 psi limit. It cannot establish a complete schedule or delivery to a particular terminal.</p>
        <div className="backcast-run">
          <strong>Nominal distillation shortfalls in bbl/day</strong>
          <table className="backcast-cuts">
            <thead><tr><th>Cut</th><th>Plan</th><th>Recal.</th><th>Candidate</th></tr></thead>
            <tbody>
              {cuts.map(([cut, name]) => (
                <tr key={cut}>
                  <th scope="row">{name}</th>
                  {(["orig_plan", "recal_plan", "candidate"] as const).map((id) => {
                    const balance = b.cut_balance[id][cut];
                    const amount = qty.format(balance.shortfall_bpd);
                    return <td key={id}>{!balance.covered && amount === "0" ? "<0.01" : amount}</td>;
                  })}
                </tr>
              ))}
            </tbody>
          </table>
          <p className="small-meta">These estimates use the original cut points and simplified downstream yields. They exclude stock movements and terminal checks.</p>
        </div>
        {runs.map(([label, run, screen]) => (
          <div key={run.case_id} className="backcast-run">
            <strong>{label} · {run.case_id}</strong>
            <div>At reference prices · {usd.format(run.margin_usd_per_day)} per day</div>
            <div>Hydrocracker {qty.format(run.setpoints.hcu_feed_bpd)} bbl/day · Vapor pressure {qty.format(screen.chevron_rvp_psi)} psi</div>
            <div>{screen.closed_loop_feasible ? "Passed the unit and blend screen" : screen.violations.join(" · ")}</div>
            <div className="small-meta">{run.branch_id} · Input SHA-256</div>
            <code>{run.input_digest}</code>
          </div>
        ))}
        <div className="backcast-run">
          <strong>Revalued candidate · {b.quote_basis.case_id}</strong>
          <div className="small-meta">Fixed flows and quoted prices · SHA-256</div>
          <code>{b.quote_basis.sha256}</code>
          <p className="small-meta">PPC uses full precision for each quantity and rounds each margin to cents before subtraction.</p>
        </div>
        <div className="backcast-run">
          <strong>Why the issued report differs</strong>
          <p>The PPC-018 report used {qty.format(issued.ulsd_bpd)} bbl/day of diesel. The same price change
            added {usd.format(issued.quote_effect_usd_per_day)} per day to those flows. That run used the
            original cut coefficients. This replay includes column loss in all five balances.</p>
          <div className="small-meta">Issued reference and quote · Input SHA-256</div>
          <code>{issued.reference_input_digest}</code>
          <code>{issued.quote_input_digest}</code>
        </div>
        <div className="small-meta">Crude assay design basis · SHA-256</div>
        <code>{b.design_basis_sha256}</code>
        <p className="small-meta">The June 22 recalibration is retrospective. The example assumes an outcome below plan. No settlement supports it.</p>
      </details>
    </section>
  );
});
