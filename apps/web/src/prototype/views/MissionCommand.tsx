import { formatNumber, formatUsd } from "../clock";
import type { AdmittedRecord } from "../contracts";
import { byType, EvidenceList, Panel, ProvBadge, RecordCard, StatePill, UnknownBox, UnresolvedBox, type ViewProps } from "../ui";

const STAGE_KEYS: Record<string, string[]> = {
  event: ["event_type", "hours_early", "nats_subject"],
  cmms_confirmation: ["work_order", "status"],
  ot_observation: ["value", "unit", "quality"],
  operational_permit: ["permit_kind", "state", "issued_by_role"],
  asset_availability: ["available_from_utc", "previous_available_from_utc", "exposure_label"],
  lp_run: ["engine", "solver_status", "lpo_usd_per_day", "lpo_basis"],
  schedule_revision: ["engine", "solver_status", "optimality", "respects"],
  movement: ["volume_bbl", "state"],
  lot: ["product", "volume_bbl", "disposition"],
  assay: ["sulfur_ppmw", "sulfur_p1", "limit_ppmw", "result", "conversion"],
  atp_refresh: ["product", "atp_bbl", "previous_atp_bbl", "data_product"],
  margin_at_risk: ["recovered_usd", "calculation", "data_product"],
  sales_order: ["native_id", "volume_bbl", "due_at_utc", "system_of_record"],
  instruction: [],
};

function OptionsTable({ options, proposals, go }: { options: AdmittedRecord[]; proposals: AdmittedRecord[]; go: ViewProps["go"] }) {
  const ranked = [...options].sort((a, b) => Number(a.payload.rank) - Number(b.payload.rank));
  return (
    <table className="data-table">
      <thead>
        <tr>
          <th>Rank</th><th>Option</th><th>Volume</th><th>Estimated margin effect</th><th>Authority</th><th>Evidence for</th><th>Evidence against</th><th></th>
        </tr>
      </thead>
      <tbody>
        {ranked.map((option) => {
          const p = option.payload;
          const proposal = proposals.find((pr) => pr.links.some((l) => l.rel === "PROPOSES" && l.to === option.record_id));
          return (
            <tr key={option.record_id}>
              <td>{String(p.rank)}</td>
              <td>
                {String(p.title)}
                <div className="muted small-meta"><code>{option.record_id}</code> · advisory only</div>
              </td>
              <td>{formatNumber(Number(p.volume_bbl))} bbl</td>
              <td>
                {formatUsd(Number(p.estimated_margin_effect_usd), 0)} <ProvBadge cls={option.provenance_class} />
                <div className="muted small-meta">{String(p.calculation)}</div>
              </td>
              <td>
                {String(p.authority_class)}
                {p.approval_tier ? ` · Tier ${String(p.approval_tier)} · ${String(p.approver_role)}` : ""}
              </td>
              <td><EvidenceList items={p.evidence_for} /></td>
              <td><EvidenceList items={p.evidence_against} /></td>
              <td>
                {proposal ? (
                  <button type="button" className="btn-secondary" onClick={() => go("approvals", proposal.record_id)}>
                    Review proposal
                  </button>
                ) : (
                  <span className="muted">No proposal</span>
                )}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

export function MissionCommand({ snapshot, go, handOff }: ViewProps) {
  const ctx = snapshot.context;
  const options = byType(snapshot, "option");
  const proposals = byType(snapshot, "action_proposal");
  const instructions = byType(snapshot, "instruction");
  return (
    <>
      <Panel
        title="The central question at this cutoff"
        sub="An event occurred. What changed, what performance is at risk, why, what should PPC do, and what can PPC learn from the outcome?"
      >
        <ol className="questions">
          {snapshot.questions.map((q, i) => (
            <li key={q.key} data-question={q.key} data-state={q.state}>
              <span className="q-num">{i + 1}</span>
              <span className="q-label">{q.label}</span>
              <StatePill state={q.state} />
              <span className="muted small-meta">{q.answered_in}</span>
            </li>
          ))}
        </ol>
        {snapshot.questions.find((q) => q.key === "learn")?.state === "UNKNOWN" && (
          <UnknownBox checked="outcome records on this branch at this cutoff" wouldAnswer="an outcome review after the action executes, reconstructed in the Backcasting app" />
        )}
      </Panel>

      <Panel title="Operational-to-commercial chain" sub="Five stages from ADR-0098. Each stage shows only the records your role may read at the bound cutoff.">
        <div className="stages">
          {snapshot.chain.map((stage) => (
            <div key={stage.stage} className="stage" data-stage={stage.stage}>
              <div className="stage-head">
                <span className="stage-num">{stage.stage}</span>
                <div>
                  <div className="stage-title">{stage.title}</div>
                  {stage.brief_name && <div className="stage-brief-name small-meta">{stage.brief_name}</div>}
                  <div className="muted small-meta">{stage.engine}</div>
                </div>
              </div>
              {stage.records.status === "UNRESOLVED" ? (
                <UnresolvedBox />
              ) : (
                stage.records.value
                  .filter((r) => r.record_type !== "option")
                  .map((r) => <RecordCard key={r.record_id} record={r} ctx={ctx} handOff={handOff} go={go} keys={STAGE_KEYS[r.record_type]} />)
              )}
              {stage.stage === 5 && stage.records.status === "RESOLVED" && (
                <p className="muted small-meta">{options.length} ranked Option(s) below. {instructions.length === 0 ? "No Instruction exists at this cutoff." : ""}</p>
              )}
            </div>
          ))}
        </div>
      </Panel>

      <Panel
        title="Ranked Options"
        sub="An Option is a ranked proposal. It is never an Instruction or a Decision. An Instruction exists only after a person authorizes a proposal and the write-back executes. Evidence lists show only the statements whose source record your role may read."
      >
        {options.length === 0 ? <UnresolvedBox /> : <OptionsTable options={options} proposals={proposals} go={go} />}
      </Panel>

      <Panel title="Instructions issued" sub="Shown apart from Options so the two are never confused.">
        {instructions.length === 0 ? (
          <p className="muted">No Instruction is visible to your role on this branch at this cutoff.</p>
        ) : (
          instructions.map((r) => <RecordCard key={r.record_id} record={r} ctx={ctx} handOff={handOff} go={go} />)
        )}
      </Panel>
    </>
  );
}
