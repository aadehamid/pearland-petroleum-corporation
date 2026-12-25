import { formatNumber, formatUsd } from "../clock";
import { isQuotedFact, isUnresolved, type AdmittedRecord, type ProvenanceClass, type Snapshot } from "../contracts";
import { byType, EvidenceList, Panel, PROVENANCE_CLASSES, ProvBadge, QuotedList, RecordCard, StatePill, UnknownBox, UnresolvedBox, type ViewProps } from "../ui";

const STAGE_KEYS: Record<string, string[]> = {
  event: ["event_type", "hours_early", "nats_subject"],
  cmms_confirmation: ["work_order", "status", "confirms"],
  ot_observation: ["value", "unit", "quality"],
  operational_permit: ["permit_kind", "state", "issued_by_role"],
  asset_availability: ["available_from_utc", "previous_available_from_utc", "exposure_label"],
  lp_run: ["engine", "solver_status", "release_state", "lpo_usd_per_day", "lpo_basis", "margin_effect_action_type", "margin_effect_usd"],
  schedule_revision: ["engine", "solver_status", "optimality", "release_state", "respects"],
  movement: ["volume_bbl", "state"],
  lot: ["product", "volume_bbl", "disposition"],
  assay: ["sulfur_ppmw", "sulfur_p1", "limit_ppmw", "result", "conversion"],
  atp_refresh: ["product", "atp_bbl", "previous_atp_bbl", "data_product", "stock"],
  // The derivation lines are quoted facts. The card shows each one only when the server returned it.
  margin_at_risk: ["prorated_planning_exposure_usd", "data_product", "derivation"],
  sales_order: ["native_id", "volume_bbl", "due_at_utc", "system_of_record"],
  // The derivation is a quoted fact. The card shows it only when the server returned it.
  margin_effect_run: ["engine", "release_state", "margin_effect_action_type", "margin_effect_usd", "derivation"],
  instruction: [],
};

const TERM_LABELS: Array<[string, string]> = [
  ["quantity_bbl", "quantity"],
  ["location", "location"],
  ["time_window", "time window"],
  ["release_basis", "release basis"],
  ["supply_basis", "supply basis"],
  ["supply_beyond_atp", "supply beyond Available-to-Promise"],
  ["commitment_split", "split with the customer commitment"],
];

/**
 * What an Option commits to. A term is the Option's own, or it restates another record and the
 * server returned it only with that record. A term the server withheld shows as UNRESOLVED, and a
 * term the fixture cannot support shows as NOT_ESTABLISHED.
 */
function OptionTerms({ terms }: { terms: unknown }) {
  if (terms === null || typeof terms !== "object") return null;
  const values = terms as Record<string, unknown>;
  return (
    <dl className="terms" data-terms>
      {TERM_LABELS.filter(([key]) => key in values).map(([key, label]) => {
        const value = values[key];
        return (
          <div key={key} data-term={key}>
            <dt>{label}</dt>
            <dd>
              {isUnresolved(value) ? <StatePill state="UNRESOLVED" />
                : isQuotedFact(value) ? <>{String(value.value)} {value.basis.map((id) => <code key={id}>{id}</code>)}</>
                : typeof value === "number" ? `${formatNumber(value)} bbl`
                : value === "NOT_ESTABLISHED" ? <StatePill state="NOT_ESTABLISHED" />
                : String(value)}
            </dd>
          </div>
        );
      })}
    </dl>
  );
}

const byRank = (options: AdmittedRecord[]) => [...options].sort((a, b) => Number(a.payload.rank) - Number(b.payload.rank));

/**
 * Three figures that answer three different questions. The screen keeps them in three places
 * and never adds them: a gross planning exposure, the estimated value of each Option taken alone,
 * and the booked outcome, which no record in this fixture holds.
 */
function Figures({ snapshot }: { snapshot: Snapshot }) {
  const exposure = byType(snapshot, "margin_at_risk")[0];
  const options = byRank(byType(snapshot, "option"));
  const outcomes = byType(snapshot, "outcome_review");
  const learn = snapshot.questions.find((q) => q.key === "learn")?.state;
  return (
    <div className="figures" data-figures>
      <div data-figure="gross_exposure">
        <h3>Gross planning exposure</h3>
        {exposure ? (
          <>
            <div className="figure-value">{formatUsd(Number(exposure.payload.prorated_planning_exposure_usd), 2)} <ProvBadge cls={exposure.provenance_class} /></div>
            <p className="muted small-meta"><code>{exposure.record_id}</code>. {String(exposure.payload.note ?? "")}</p>
          </>
        ) : <UnresolvedBox />}
      </div>
      <div data-figure="option_estimates">
        <h3>Estimated value of each Option, taken alone</h3>
        {options.length === 0 ? <UnresolvedBox /> : (
          <ul className="evidence">
            {options.map((o) => <li key={o.record_id}><code>{o.record_id}</code> {formatUsd(Number(o.payload.estimated_margin_effect_usd), 0)} <ProvBadge cls={o.provenance_class} /></li>)}
          </ul>
        )}
        <p className="muted small-meta">Options are alternatives. Their estimates are not added to each other or to the exposure.</p>
      </div>
      <div data-figure="booked_outcome">
        <h3>Booked outcome</h3>
        {outcomes.length > 0 ? outcomes.map((o) => <div key={o.record_id}><code>{o.record_id}</code></div>)
          : learn === "UNKNOWN" ? <UnknownBox checked="booked outcome records on this branch at this cutoff" wouldAnswer="delivery, invoice and financial close records, reconciled in the Backcasting app" />
          : <UnresolvedBox />}
      </div>
    </div>
  );
}

function OptionsTable({ options, proposals, go }: { options: AdmittedRecord[]; proposals: AdmittedRecord[]; go: ViewProps["go"] }) {
  const ranked = byRank(options);
  // The ranking basis is the Options' own field. The screen states it and adds no reason of its own.
  const basis = PROVENANCE_CLASSES.find((cls) => cls === ranked[0]?.payload.ranking_basis) as ProvenanceClass | undefined;
  return (
    <>
    <p className="standing-note" data-ranking-basis={basis ?? "NOT_ESTABLISHED"}>
      Ranking basis: {basis ? <ProvBadge cls={basis} /> : <StatePill state="NOT_ESTABLISHED" />} {typeof ranked[0]?.payload.ranking_note === "string" ? ranked[0].payload.ranking_note : ""}
    </p>
    <table className="data-table">
      <thead>
        <tr>
          <th>Rank</th><th>Option and its terms</th><th>Estimated value of this Option</th><th>Authority</th><th>Evidence for</th><th>Evidence against</th><th></th>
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
                <OptionTerms terms={p.terms} />
              </td>
              <td>
                {formatUsd(Number(p.estimated_margin_effect_usd), 0)} <ProvBadge cls={option.provenance_class} />
                <div className="muted small-meta"><QuotedList items={p.derivation} /></div>
                {typeof p.estimate_assumes === "string" && <div className="small-meta" data-estimate-assumes>{p.estimate_assumes}</div>}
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
                  <span className="muted">No proposal is visible to this role at this cutoff.</span>
                )}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
    </>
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
        sub="Is an event visible, what changed, what performance is at risk, why, what should PPC do, and what can PPC learn from the outcome? Each line shows what this role may see at this cutoff."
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
                <p className="muted small-meta">{options.length} ranked Option(s) below. {instructions.length === 0 ? "No Instruction is visible to this role at this cutoff." : ""}</p>
              )}
            </div>
          ))}
        </div>
      </Panel>

      <Panel title="Three figures that answer different questions" sub="A gross exposure, an estimate for one Option and a booked result are different things. This screen never adds them together.">
        <Figures snapshot={snapshot} />
      </Panel>

      <Panel
        title="Ranked Options"
        sub="An Option is a ranked proposal. It is never an Instruction or a Decision. An Instruction exists only after a person authorizes a proposal and the write-back executes. Evidence lists show only the statements whose source record your role may read."
      >
        {options.length === 0 ? <UnresolvedBox /> : <OptionsTable options={options} proposals={proposals} go={go} />}
      </Panel>

      <Panel title="Instructions issued" sub="Shown apart from Options so the two are never confused.">
        {instructions.length === 0 ? (
          <p className="muted">No Instruction is visible to this role at this cutoff.</p>
        ) : (
          instructions.map((r) => <RecordCard key={r.record_id} record={r} ctx={ctx} handOff={handOff} go={go} />)
        )}
      </Panel>
    </>
  );
}
