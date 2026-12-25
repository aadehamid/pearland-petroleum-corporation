// Builds the SYNTHETIC contract mock for the PPC core app prototype.
//
// Code produces the fixture so that every derived figure has a visible
// calculation. world.synthetic.json is the committed output, and
// __tests__/fixture.test.ts fails when the two differ. To write the file again, run
// that test with PPC_WRITE_FIXTURE=1; that run writes and does not compare.
//
// Own facts and quoted facts. A payload field states the record's own terms. A value that
// another record owns goes into an object with `basis: [record ids]` (contracts.QuotedFact).
// The mock server returns such an object only with its basis records. Titles and names hold
// own terms only. __tests__/leak.test.tsx fails when a distinctive value is an own fact of
// records under two different grant scopes.
//
// Context names tell no story. Branch ids, branch labels and cutoff labels are visible to
// every reader, so they never describe what a record holds.
//
// Nothing here comes from World Model v2 generation (#264 through #273).
// Figures taken from #257 are marked with the section they come from. Every other figure is a
// prototype figure. The spot-sale figures and the cut point figure carry SCENARIO_ASSUMPTION. The
// two margin effects that a released model run holds (78,000 USD and 42,000 USD) are prototype
// figures of those runs and carry DERIVED. No World Model v2 run produced them.

import { addSeconds, formatNumber } from "../clock";
import type {
  BranchInfo,
  CutoffChoice,
  DataSplit,
  Envelope,
  GrantScope,
  Persona,
  ProvenanceClass,
  RecordLink,
  SourceSystem,
  UtcZ,
} from "../contracts";

export interface GrantRecord {
  grant_id: string;
  role: string;
  scope: GrantScope;
  effect: "ALLOW" | "DENY";
  valid_from_utc: UtcZ;
  valid_until_utc: UtcZ | null;
  recorded_at_utc: UtcZ;
  revoked_at_utc: UtcZ | null;
}

export interface WorldFixture {
  fixture_notice: string;
  provenance_class: "SYNTHETIC";
  schema_version: string;
  site: { site_id: string; label: string; time_zone: "America/Chicago" };
  bundle: { bundle_version: string; semantic_release: string };
  branches: BranchInfo[];
  cutoff_choices: Record<string, CutoffChoice[]>;
  personas: Persona[];
  grants: GrantRecord[];
  records: Envelope[];
}

// A Branch id and its label reach every reader with the bound context, so neither describes an
// event. Ticket #273 names the live branch after one. The design brief records that difference
// and leaves the choice to the owner.
const LIVE = "live-forward-01";
const BASE = "wm2-baseline";
const SCENARIO_C = "scenario-c-01";
const WHATIF = "whatif-draft-01";

function t(date: string, time: string): UtcZ {
  return `${date}T${time}.000000Z`;
}

const T0 = t("2028-04-01", "05:00:00");
const D = "2028-04-02";

// #257 section 6: PPC owns the exact Unit 5A lost profit opportunity from the planning LP.
const LPO_USD_PER_DAY = 1_979_059.4;
const HOURS_EARLY = 8;
// 1,979,059.40 * 8 / 24 = 659,686.4667, rounded to cents. This is a planning rate prorated over
// the interval. No realized outcome backs it, so no field calls it recovered or realized.
const proratedExposureUsd = (hoursEarly: number): number => Math.round(((LPO_USD_PER_DAY * hoursEarly) / 24) * 100) / 100;
// #257 section 2: CUST-07 at TERM-03 carries a $6.50/bbl shortfall penalty.
const PENALTY_USD_PER_BBL = 6.5;
const DELIVERY_BBL = 12_000;
const PENALTY_AVOIDED_USD = DELIVERY_BBL * PENALTY_USD_PER_BBL;
const ORDER_DUE_AT = t("2028-04-02", "22:00:00");
// The size of the reschedule is a commercial term of the Option and a field of its proposal. It is
// one constant. It comes from no other record and does not follow the event. No record holds a
// delivery slot.
const RESCHEDULE_HOURS = 6;
// schemas/policy_thresholds.yaml, measurement_basis.
const VOLUME_UNIT = "bbl_60F";
const RELEASED_RUN_SOURCE = "RELEASED_MODEL_RUN_ABSOLUTE_USD";
// Prototype assumptions for the spot-sale option. Not from #257.
const SPOT_BBL = 20_000;
const SPOT_PRICE_ASSUMED = 95;
const SPOT_MARGIN_ASSUMED = 4;
// Prototype figures for the Tier 1 proposals. Not from #257. The transfer's margin effect is a
// field of the released planning LP run, and the transfer proposal names that run. The cut point
// figure is an assumption with no model run behind it, and its proposal says so.
const TRANSFER_BBL = 15_000;
const TRANSFER_MARGIN_USD = 42_000;
const CUT_POINT_MARGIN_ASSUMED_USD = 15_000;
// A second transfer with no margin estimate. Under schemas/policy_thresholds.yaml a missing
// required estimate counts as over the limit, so this proposal escalates.
const TRANSFER_NO_ESTIMATE_BBL = 16_000;
const ASSUMED_ESTIMATE_BASIS = "Prototype assumption for this mock. Not from #257 and not from a model run.";
// No approved rule ranks a customer commitment against a spot sale, so the order is an assumption.
// A status record's title says what the record is. The record's own branch_id says which branch it
// describes, so the title and the payload repeat no branch name.
const STATUS_TITLE = "Checkpoint status";
const RANKING_NOTE = "The order of these Options is a prototype assumption. No approved rule ranks a customer commitment against a spot sale, and the order does not follow from the estimates.";

interface RecordInput {
  id: string;
  type: string;
  scope: GrantScope;
  branch?: string;
  split?: DataSplit;
  prov?: ProvenanceClass;
  source?: SourceSystem;
  at: UtcZ;
  /** Seconds between the event and its ingestion. Defaults to 60. */
  lagSeconds?: number;
  clocks?: Partial<Envelope["clocks"]>;
  payload: Record<string, unknown>;
  links?: RecordLink[];
}

function rec(input: RecordInput): Envelope {
  const lag = input.lagSeconds ?? 60;
  return {
    record_id: input.id,
    record_type: input.type,
    grant_scope: input.scope,
    branch_id: input.branch ?? LIVE,
    split: input.split ?? (input.branch && input.branch !== LIVE && input.branch !== WHATIF ? "validation" : "live_branch"),
    provenance_class: input.prov ?? "SYNTHETIC",
    source_system: input.source ?? "ppc_core",
    clocks: {
      effective_at_utc: input.at,
      recorded_at_utc: addSeconds(input.at, Math.min(lag, 20)),
      ingested_at_utc: addSeconds(input.at, lag),
      ...input.clocks,
    },
    payload: input.payload,
    links: input.links ?? [],
  };
}

function baseline(input: Omit<RecordInput, "branch" | "at"> & { at?: UtcZ }): Envelope {
  return rec({ ...input, branch: BASE, split: input.split ?? "validation", at: input.at ?? t("2028-03-31", "12:00:00") });
}

function entities(): Envelope[] {
  return [
    baseline({
      id: "EQ-5A-DHT", type: "equipment", scope: "engineering_config", source: "edi_engineering",
      payload: { name: "Unit 5A Diesel Hydrotreater", floc: "REFA-5A", drawing_series: "510", dexpi_class: "ProcessUnit" },
    }),
    baseline({
      id: "TAG-REFA.DHT.FI_5101.PV", type: "ot_tag", scope: "ot_telemetry", source: "ot_historian",
      payload: { canonical_tag: "REFA.DHT.FI_5101.PV", property: "feed flow", native_unit: "bbl/day", purdue_level: "L1" },
      links: [{ rel: "MEASURES", to: "EQ-5A-DHT" }],
    }),
    ...["REFA.DHT.TI_5107.PV", "REFA.CDU.TI_1101.PV", "REFA.DHT.TI_5101.PV", "REFA.DHT.PI_5120.PV"].map((tag) =>
      baseline({
        id: `TAG-${tag}`, type: "ot_tag", scope: "ot_telemetry", source: "ot_historian",
        payload: { canonical_tag: tag, purdue_level: "L1" },
      })),
    baseline({
      id: "TK-301", type: "tank", scope: "supply_chain_logistics", source: "logistics_mysql",
      payload: { name: "ULSD finished tank TK-301", control_volume: "CV-TK-301" },
      links: [{ rel: "RECEIVES_FROM", to: "EQ-5A-DHT" }],
    }),
    baseline({
      id: "LINE-ULSD-DISP-T3", type: "pipeline_line", scope: "supply_chain_logistics", source: "edi_engineering",
      payload: { name: "Direct ULSD spur to Terminal 3", added_in: "World Model v2 topology (#257 section 2)" },
      links: [{ rel: "DRAWS_FROM", to: "TK-301" }, { rel: "DELIVERS_TO", to: "TERM-03" }],
    }),
    baseline({
      id: "TERM-03", type: "terminal", scope: "supply_chain_logistics", source: "logistics_mysql",
      payload: { name: "Terminal 3", rack_bays: 2 },
    }),
    baseline({
      id: "CUST-07", type: "customer", scope: "commercial_crm", source: "twenty_crm",
      payload: { name: "Customer 07 (split diesel delivery)", shortfall_penalty_usd_per_bbl: PENALTY_USD_PER_BBL },
      links: [{ rel: "LIFTS_AT", to: "TERM-03" }],
    }),
  ];
}

function chain(hoursEarly: number): Envelope[] {
  const eventAt = t(D, "13:00:00");
  const exposure = proratedExposureUsd(hoursEarly);
  return [
    // Stage 1. The 60 second gap between delivery and ingestion is the boundary case from #257.
    rec({
      id: "EVT-TAR5A-0001", type: "event", scope: "maintenance_tar", source: "tar_p6", at: eventAt,
      clocks: {
        observed_at_utc: t(D, "13:01:10"), recorded_at_utc: t(D, "13:02:00"),
        published_at_utc: t(D, "13:03:00"), delivered_at_utc: t(D, "13:03:20"), ingested_at_utc: t(D, "13:04:20"),
      },
      payload: {
        event_type: "turnaround.activity.completed_early",
        title: `Unit 5A turnaround activity completed ${hoursEarly} hours early`,
        hours_early: hoursEarly,
        nats_subject: `ppc.v2.${LIVE}.tar_p6.turnaround.activity.completed_early.v1`,
        tar_activity_id: "P6-5A-2028-ACT-0412",
      },
      links: [{ rel: "CONCERNS", to: "EQ-5A-DHT" }],
    }),
    rec({
      id: "CMMS-CONF-0001", type: "cmms_confirmation", scope: "maintenance_tar", source: "cmms", at: t(D, "13:18:00"),
      payload: {
        title: "CMMS work order close-out", work_order: "WO-5A-77120", status: "TECO",
        confirms: [{ statement: "The close-out confirms that the turnaround activity completed early.", basis: ["EVT-TAR5A-0001"] }],
      },
      links: [{ rel: "CONFIRMS", to: "EVT-TAR5A-0001" }, { rel: "CLOSED_UNDER", to: "OP-LOTO-5A-0031" }],
    }),
    rec({
      id: "OTOBS-FI5101-0001", type: "ot_observation", scope: "ot_telemetry", source: "ot_historian", at: t(D, "13:25:00"),
      payload: { title: "Feed flow restored on FI_5101", value: 38_400, unit: "bbl/day", quality: "GOOD (0x00000000)" },
      links: [{ rel: "READ_FROM", to: "TAG-REFA.DHT.FI_5101.PV" }, { rel: "CORROBORATES", to: "EVT-TAR5A-0001" }],
    }),
    rec({
      id: "OP-LOTO-5A-0031", type: "operational_permit", scope: "maintenance_tar", source: "cmms", at: t(D, "12:40:00"),
      payload: { title: "LOTO permit for Unit 5A reactor section, closed out", permit_kind: "LOTO", state: "CLOSED_OUT", issued_by_role: "TAR Manager" },
      links: [{ rel: "COVERS", to: "EQ-5A-DHT" }],
    }),

    // Stage 2.
    rec({
      id: "AA-5A-0001", type: "asset_availability", scope: "plant_physics", at: t(D, "13:09:00"),
      payload: {
        // The title states no interval. The two times below are this record's own fields in the mock.
        // Which domain writes them under ADR-0094's single-writer matrix is open question F in the brief.
        title: "Unit 5A availability update",
        available_from_utc: eventAt, previous_available_from_utc: addSeconds(eventAt, hoursEarly * 3600),
        exposure_label: "POTENTIAL_EXPOSURE",
        note: "Topology links below are connectivity only. No model has quantified them at this stage.",
      },
      links: [
        { rel: "TRIGGERED_BY", to: "EVT-TAR5A-0001" }, { rel: "UPDATES", to: "EQ-5A-DHT" },
        { rel: "POTENTIAL_EXPOSURE", to: "TK-301" }, { rel: "POTENTIAL_EXPOSURE", to: "LINE-ULSD-DISP-T3" },
        { rel: "POTENTIAL_EXPOSURE", to: "TERM-03" }, { rel: "POTENTIAL_EXPOSURE", to: "CUST-07" },
      ],
    }),

    // Stage 3.
    rec({
      id: "LPRUN-0412-R2", type: "lp_run", scope: "supply_chain_logistics", prov: "DERIVED", at: t(D, "13:38:00"),
      payload: {
        title: "Planning LP re-run", engine: "Pyomo + HiGHS", solver_status: "OPTIMAL", lpo_usd_per_day: LPO_USD_PER_DAY, lpo_basis: "#257 section 6, PPC planning LP",
        // A released model run. Its margin effect for one action is its own field, and a proposal
        // for that action can name this run as the source of its estimate (ADR-0056 G3-b).
        release_state: "RELEASED", margin_effect_action_type: "in_refinery_tank_transfer", margin_effect_usd: TRANSFER_MARGIN_USD,
        margin_effect_note: "Absolute margin effect of the in-refinery transfer in this run. A prototype figure, not from #257.",
      },
      links: [{ rel: "USES", to: "AA-5A-0001" }],
    }),
    rec({
      id: "SCHED-REV-0007", type: "schedule_revision", scope: "supply_chain_logistics", prov: "DERIVED", at: t(D, "13:46:00"),
      payload: {
        // The revision holds no delivery slot and no margin effect. Both would restate commercial
        // terms to readers who hold no commercial grant.
        title: "Schedule revision 7", engine: "OR-Tools CP-SAT", solver_status: "FEASIBLE", optimality: "NOT_ESTABLISHED", respects: "tank heels, QUALITY_HOLD, specifications, nominations",
        release_state: "RELEASED",
      },
      links: [{ rel: "DERIVED_FROM", to: "LPRUN-0412-R2" }, { rel: "SCHEDULES", to: "MOV-0412-01" }, { rel: "RESCHEDULES", to: "SO-LIVE-0007" }],
    }),
    rec({
      id: "MOV-0412-01", type: "movement", scope: "supply_chain_logistics", source: "logistics_mysql", at: t(D, "13:50:00"),
      payload: { title: "Planned ULSD movement to Terminal 3", volume_bbl: DELIVERY_BBL, state: "PLANNED" },
      links: [{ rel: "FROM", to: "TK-301" }, { rel: "VIA", to: "LINE-ULSD-DISP-T3" }, { rel: "TO", to: "TERM-03" }, { rel: "MOVES", to: "LOT-5A-0412" }],
    }),
    rec({
      id: "LOT-5A-0412", type: "lot", scope: "lab_quality", source: "refinery_lims", at: t(D, "13:52:00"),
      payload: { title: "ULSD lot awaiting release", product: "ULSD", volume_bbl: 18_000, disposition: "QUALITY_HOLD", note: "Stays on hold until a Release Authorization exists. A passing assay does not release it." },
      links: [{ rel: "STORED_IN", to: "TK-301" }],
    }),
    rec({
      id: "ASSAY-5A-0412-A", type: "assay", scope: "lab_quality", source: "refinery_lims", at: t(D, "14:05:00"),
      payload: { title: "Sulfur assay, passing", sulfur_ppmw: 8, sulfur_p1: 0.0008, limit_ppmw: 10, result: "PASS", conversion: "8 ppmw * 0.0001 = 0.0008 P1" },
      links: [{ rel: "TESTS", to: "LOT-5A-0412" }],
    }),

    // Stage 4.
    rec({
      id: "ATP-TERM03-0412", type: "atp_refresh", scope: "supply_chain_logistics", prov: "DERIVED", at: t(D, "14:12:00"),
      payload: {
        title: "Available-to-Promise at Terminal 3", product: "ULSD", atp_bbl: DELIVERY_BBL, previous_atp_bbl: 0, data_product: "Available-to-Promise",
        // The stock behind the figure, and the condition on it, are facts of the lot.
        stock: [{ statement: "The stock is lot LOT-5A-0412 in tank TK-301. The lot is on QUALITY_HOLD, so this quantity is available only after a Release Authorization for the lot.", basis: ["LOT-5A-0412", "TK-301"] }],
      },
      links: [{ rel: "DERIVED_FROM", to: "SCHED-REV-0007" }, { rel: "AT", to: "TERM-03" }, { rel: "DRAWS_ON", to: "LOT-5A-0412" }],
    }),
    rec({
      id: "MAR-5A-0412", type: "margin_at_risk", scope: "finance_gl", prov: "DERIVED", at: t(D, "14:15:00"),
      payload: {
        title: "Margin-at-Risk refresh", prorated_planning_exposure_usd: exposure, data_product: "Margin-at-Risk",
        note: "A planning rate prorated over an interval. It is a gross exposure. It is not a realized or booked result.",
        // The figure is this record's own. Each input belongs to another record, so each is a quoted fact.
        derivation: [
          { statement: "Daily rate: 1,979,059.40 USD/day, the lost profit opportunity from the planning LP.", basis: ["LPRUN-0412-R2"] },
          { statement: `Interval: ${hoursEarly} h, the time by which the turnaround activity completed early.`, basis: ["EVT-TAR5A-0001"] },
          { statement: `1,979,059.40 USD/day * ${hoursEarly} h / 24 h = ${formatNumber(exposure, 2)} USD`, basis: ["LPRUN-0412-R2", "EVT-TAR5A-0001"] },
        ],
      },
      links: [{ rel: "DERIVED_FROM", to: "LPRUN-0412-R2" }, { rel: "DERIVED_FROM", to: "ATP-TERM03-0412" }],
    }),
    rec({
      id: "SO-LIVE-0007", type: "sales_order", scope: "commercial_crm", source: "erpnext", at: t(D, "09:30:00"),
      payload: { title: "Sales order for Customer 07", erp_doctype: "Sales Order", native_id: "SAL-ORD-2028-00412", volume_bbl: DELIVERY_BBL, due_at_utc: ORDER_DUE_AT, system_of_record: "ERPNext" },
      links: [{ rel: "ORDERED_BY", to: "CUST-07" }, { rel: "FULFILLED_BY", to: "MOV-0412-01" }, { rel: "EXPOSED_IN", to: "MAR-5A-0412" }],
    }),
    // Post-cutoff records. No selectable cutoff reaches them. They exist to test for leaks.
    rec({
      id: "DN-LIVE-0007", type: "delivery_note", scope: "commercial_crm", source: "erpnext", at: t(D, "18:10:00"),
      payload: { title: "Delivery note for Customer 07", erp_doctype: "Delivery Note", native_id: "MAT-DN-2028-00977", delivered_bbl: 11_940, canary: "POSTCUTOFF-CANARY-DN-7f3a" },
      links: [{ rel: "DELIVERS", to: "SO-LIVE-0007" }],
    }),
    rec({
      id: "SINV-LIVE-0007", type: "sales_invoice", scope: "finance_gl", source: "erpnext", at: t(D, "18:30:00"),
      payload: { title: "Sales invoice for Customer 07", erp_doctype: "Sales Invoice", native_id: "ACC-SINV-2028-01533", canary: "POSTCUTOFF-CANARY-SINV-91bd" },
      links: [{ rel: "BILLS", to: "DN-LIVE-0007" }],
    }),

    // The released model run behind the estimate of the reschedule. It sits under the commercial
    // grant, as the Option and its proposal do. The figure is the run's own field. Its inputs are
    // the customer's penalty rate and the order's volume, so the calculation is a quoted fact.
    rec({
      id: "MERUN-0412-01", type: "margin_effect_run", scope: "commercial_crm", prov: "DERIVED", at: t(D, "14:28:00"),
      payload: {
        title: "Margin effect run for the delivery reschedule", engine: "Prototype margin model for this mock",
        release_state: "RELEASED", margin_effect_action_type: "delivery_reschedule", margin_effect_usd: PENALTY_AVOIDED_USD,
        margin_effect_note: "Absolute margin effect of the delivery reschedule in this run. A prototype figure for this mock.",
        derivation: [{ statement: "12,000 bbl * 6.50 USD/bbl penalty avoided = 78,000 USD", basis: ["SO-LIVE-0007", "CUST-07"] }],
      },
      links: [{ rel: "USES", to: "SO-LIVE-0007" }, { rel: "USES", to: "CUST-07" }],
    }),

    // Stage 5. Options are ranked proposals. They are never Instructions or Decisions.
    rec({
      id: "OPT-0412-1", type: "option", scope: "commercial_crm", prov: "DERIVED", at: t(D, "14:30:00"),
      payload: {
        title: "Deliver the Customer 07 order earlier", rank: 1, volume_bbl: DELIVERY_BBL,
        estimated_margin_effect_usd: PENALTY_AVOIDED_USD,
        derivation: [{ statement: "12,000 bbl * 6.50 USD/bbl penalty avoided = 78,000 USD", basis: ["SO-LIVE-0007", "CUST-07"] }],
        ranking_basis: "SCENARIO_ASSUMPTION", ranking_note: RANKING_NOTE,
        // The Option's own terms are its quantity and the size of its reschedule. The time window
        // names the sales order for the due time, so the order is its basis. Every other term
        // restates another record.
        terms: {
          quantity_bbl: DELIVERY_BBL,
          location: { value: "Terminal 3", basis: ["TERM-03"] },
          time_window: { value: `Deliver ${RESCHEDULE_HOURS} hours before the due time of sales order SO-LIVE-0007.`, basis: ["SO-LIVE-0007"] },
          release_basis: { value: "Lot LOT-5A-0412 has disposition QUALITY_HOLD. Dispatch needs a Release Authorization for it.", basis: ["LOT-5A-0412"] },
          supply_basis: { value: "Available-to-Promise at Terminal 3 is 12,000 bbl of ULSD, the quantity of this Option.", basis: ["ATP-TERM03-0412"] },
        },
        authority_class: "REQUIRE_APPROVAL", approval_tier: 2, approver_role: "Commercial Manager",
        evidence_for: [
          { statement: "Schedule revision 7 has solver status FEASIBLE.", basis: ["SCHED-REV-0007"] },
          { statement: "Available-to-Promise at Terminal 3 is 12,000 bbl of ULSD.", basis: ["ATP-TERM03-0412"] },
        ],
        evidence_against: [{ statement: "The lot behind this delivery has disposition QUALITY_HOLD. Dispatch needs a Release Authorization for it. The proposal's Release Authorization check shows whether one is present.", basis: ["LOT-5A-0412"] }],
      },
      links: [{ rel: "RESPONDS_TO", to: "MAR-5A-0412" }, { rel: "CONCERNS", to: "SO-LIVE-0007" }, { rel: "DEPENDS_ON", to: "LOT-5A-0412" }],
    }),
    rec({
      id: "OPT-0412-2", type: "option", scope: "commercial_crm", prov: "SCENARIO_ASSUMPTION", at: t(D, "14:30:00"),
      payload: {
        title: "Sell 20,000 bbl of ULSD on the spot market", rank: 2, volume_bbl: SPOT_BBL,
        estimated_notional_usd: SPOT_BBL * SPOT_PRICE_ASSUMED, estimated_margin_effect_usd: SPOT_BBL * SPOT_MARGIN_ASSUMED,
        assumed_price_usd_per_bbl: SPOT_PRICE_ASSUMED, assumed_margin_usd_per_bbl: SPOT_MARGIN_ASSUMED,
        derivation: [{ statement: "20,000 bbl * 4.00 USD/bbl assumed margin = 80,000 USD. Price 95.00 USD/bbl is a prototype assumption.", basis: ["OPT-0412-2"] }],
        ranking_basis: "SCENARIO_ASSUMPTION", ranking_note: RANKING_NOTE,
        // This Option names no location, no time window and no release. It says so and invents none
        // of them. What it says about supply restates the Available-to-Promise record, so each such
        // term carries that record as its basis.
        terms: {
          quantity_bbl: SPOT_BBL,
          location: "NOT_ESTABLISHED",
          time_window: "NOT_ESTABLISHED",
          release_basis: "NOT_ESTABLISHED",
          supply_basis: { value: "Available-to-Promise at Terminal 3 is 12,000 bbl of ULSD. This Option needs 20,000 bbl.", basis: ["ATP-TERM03-0412"] },
          supply_beyond_atp: { value: "NOT_ESTABLISHED. The Available-to-Promise record at Terminal 3 states 12,000 bbl and names no supply for the other 8,000 bbl.", basis: ["ATP-TERM03-0412"] },
          commitment_split: { value: "NOT_ESTABLISHED. The Available-to-Promise record does not state how its 12,000 bbl divide between the Customer 07 order and a spot sale.", basis: ["ATP-TERM03-0412", "SO-LIVE-0007"] },
        },
        estimate_assumes: "The estimate assumes that the full 20,000 bbl can be sold. Its supply, its release and its split with the customer commitment are NOT_ESTABLISHED.",
        authority_class: "REQUIRE_APPROVAL", approval_tier: 2, approver_role: "Commercial Manager",
        evidence_for: [{ statement: "The Available-to-Promise record at Terminal 3 states 12,000 bbl of ULSD.", basis: ["ATP-TERM03-0412"] }],
        evidence_against: [
          { statement: "The price and margin are scenario assumptions of this Option. It cites no market observation.", basis: ["OPT-0412-2"] },
          { statement: "The Available-to-Promise record states 12,000 bbl. This Option needs 20,000 bbl, and that record names no supply for the other 8,000 bbl.", basis: ["ATP-TERM03-0412"] },
          { statement: "The stock behind the Available-to-Promise figure is a lot with disposition QUALITY_HOLD. This Option names no release basis.", basis: ["ATP-TERM03-0412", "LOT-5A-0412"] },
        ],
      },
      links: [{ rel: "RESPONDS_TO", to: "MAR-5A-0412" }],
    }),
    rec({
      id: "OPT-0412-3", type: "option", scope: "commercial_crm", prov: "DERIVED", at: t(D, "14:30:00"),
      payload: {
        title: "Hold the volume in the tank and keep the current delivery time", rank: 3, volume_bbl: 0,
        estimated_margin_effect_usd: 0,
        derivation: [{ statement: "No action. No margin effect.", basis: ["OPT-0412-3"] }],
        ranking_basis: "SCENARIO_ASSUMPTION", ranking_note: RANKING_NOTE,
        terms: {
          quantity_bbl: 0,
          location: { value: "Tank TK-301, where lot LOT-5A-0412 is stored.", basis: ["LOT-5A-0412", "TK-301"] },
          time_window: "The current delivery time stays as it is.",
          release_basis: "None needed. Nothing is dispatched.",
          supply_basis: "None needed. Nothing is sold or moved.",
        },
        authority_class: "AUTO_EXECUTE", approval_tier: null, approver_role: null,
        evidence_for: [{ statement: "This Option needs no approval and no release.", basis: ["OPT-0412-3"] }],
        evidence_against: [{ statement: "This Option changes nothing, so the gross exposure in the Margin-at-Risk refresh stays as that record states it. That record is a planning figure and states no booked outcome.", basis: ["MAR-5A-0412"] }],
      },
      links: [{ rel: "RESPONDS_TO", to: "MAR-5A-0412" }],
    }),
  ];
}

function governance(): Envelope[] {
  const tier1Expiry = "Tier 1 expires 30 logical minutes after the proposal (ADR-0056)";
  return [
    rec({
      id: "PROP-0412-01", type: "action_proposal", scope: "commercial_crm", at: t(D, "14:40:00"),
      payload: {
        title: "Reschedule the Customer 07 delivery to an earlier time", decision_id: "DEC-0412-01", action_type: "delivery_reschedule", delivery_reschedule_hours: RESCHEDULE_HOURS,
        proposer_actor_id: "AGENT-COMMERCIAL-01", proposer_is_agent: true, authority_class: "REQUIRE_APPROVAL", approval_tier: 2,
        approver_role: "Commercial Manager", quantity: DELIVERY_BBL, unit: VOLUME_UNIT, estimated_margin_effect_usd: PENALTY_AVOIDED_USD,
        // The estimate is the proposal's own field. Its source is a released model run, which the
        // ESTIMATE_FROM_MODEL_RUN link names. A reader who may not see the run gets no link and no basis.
        estimate_provenance: "DERIVED", estimate_source: RELEASED_RUN_SOURCE,
        estimate_basis: { value: "The margin effect that the margin effect run, a released model run, holds for this reschedule.", basis: ["MERUN-0412-01"] },
        knowledge_cutoff_utc: t(D, "14:40:00"), expires_at_utc: t(D, "18:40:00"), expiry_rule: "Tier 2 expires 4 logical hours after the proposal (ADR-0056)",
        policy_version: "policy-v2-mock", payload_digest: "3f1c0a9d5b7e2e44a1c8d0f6b2e9a7c35d4f8e1b6a0c9d2e7f3b5a8c1d4e6f90",
        expected_source_revisions: { erpnext: "rev-00412-3", logistics_mysql: "rev-7781" }, writeback_targets: ["erpnext", "logistics_mysql", "twenty_crm"],
      },
      links: [
        { rel: "PROPOSES", to: "OPT-0412-1" }, { rel: "CHECKS_ACCESS_GRANT", to: "AG-0031" },
        { rel: "NEEDS_RELEASE_AUTHORIZATION_FOR", to: "LOT-5A-0412" }, { rel: "CHECKS_OPERATIONAL_PERMIT", to: "OP-LOTO-5A-0031" },
        { rel: "ESTIMATE_FROM_MODEL_RUN", to: "MERUN-0412-01" },
      ],
    }),
    rec({
      id: "PROP-0412-02", type: "action_proposal", scope: "supply_chain_logistics", at: t(D, "15:10:00"),
      payload: {
        title: "Transfer 15,000 bbl of diesel blendstock inside the refinery", decision_id: "DEC-0412-02", action_type: "in_refinery_tank_transfer",
        proposer_actor_id: "PER-021", proposer_is_agent: false, authority_class: "REQUIRE_APPROVAL", approval_tier: 1,
        approver_role: "Shift Supervisor", quantity: TRANSFER_BBL, unit: VOLUME_UNIT, estimated_margin_effect_usd: TRANSFER_MARGIN_USD,
        estimate_provenance: "DERIVED", estimate_source: RELEASED_RUN_SOURCE,
        estimate_basis: { value: "The margin effect that the planning LP re-run, a released model run, holds for this transfer.", basis: ["LPRUN-0412-R2"] },
        knowledge_cutoff_utc: t(D, "15:10:00"), expires_at_utc: t(D, "15:40:00"), expiry_rule: tier1Expiry,
        policy_version: "policy-v2-mock", payload_digest: "a7d2e4c6b8f0a1c3e5d7f9b1a3c5e7d9f1b3a5c7e9d1f3b5a7c9e1d3f5b7a9c1",
        expected_source_revisions: { logistics_mysql: "rev-7781" }, writeback_targets: ["logistics_mysql"],
      },
      links: [{ rel: "CHECKS_ACCESS_GRANT", to: "AG-0032" }, { rel: "ESTIMATE_FROM_MODEL_RUN", to: "LPRUN-0412-R2" }],
    }),
    // The same action with no margin estimate. It is never approvable at Tier 1: it escalates.
    rec({
      id: "PROP-0412-06", type: "action_proposal", scope: "supply_chain_logistics", at: t(D, "15:12:00"),
      payload: {
        title: "Transfer 16,000 bbl of diesel blendstock between refinery tanks", decision_id: "DEC-0412-06", action_type: "in_refinery_tank_transfer",
        proposer_actor_id: "PER-021", proposer_is_agent: false, authority_class: "REQUIRE_APPROVAL", approval_tier: 1,
        approver_role: "Shift Supervisor", quantity: TRANSFER_NO_ESTIMATE_BBL, unit: VOLUME_UNIT, estimated_margin_effect_usd: null,
        estimate_provenance: null, estimate_source: null, estimate_basis: "No estimate. This proposal names no released model run.",
        knowledge_cutoff_utc: t(D, "15:12:00"), expires_at_utc: t(D, "15:42:00"), expiry_rule: tier1Expiry,
        policy_version: "policy-v2-mock", payload_digest: "e2b4d6f8a0c2e4b6d8f0a2c4e6b8d0f2a4c6e8b0d2f4a6c8e0b2d4f6a8c0e2b4",
        expected_source_revisions: { logistics_mysql: "rev-7781" }, writeback_targets: ["logistics_mysql"],
      },
      links: [{ rel: "CHECKS_ACCESS_GRANT", to: "AG-0032" }],
    }),
    rec({
      id: "PROP-0412-05", type: "action_proposal", scope: "plant_physics", at: t(D, "14:25:00"),
      payload: {
        title: "Shift the diesel cut point by 3 degrees Celsius", decision_id: "DEC-0412-05", action_type: "cdu_vdu_cut_point_shift",
        proposer_actor_id: "AGENT-OPS-02", proposer_is_agent: true, authority_class: "REQUIRE_APPROVAL", approval_tier: 1,
        approver_role: "Shift Supervisor", quantity: 3, unit: "degC", estimated_margin_effect_usd: CUT_POINT_MARGIN_ASSUMED_USD,
        estimate_provenance: "SCENARIO_ASSUMPTION", estimate_source: null, estimate_basis: ASSUMED_ESTIMATE_BASIS,
        knowledge_cutoff_utc: t(D, "14:25:00"), expires_at_utc: t(D, "14:55:00"), expiry_rule: tier1Expiry,
        policy_version: "policy-v2-mock", payload_digest: "c9e1d3f5b7a9c1e3d5f7b9a1c3e5d7f9b1a3c5e7d9f1b3a5c7e9d1f3b5a7c9e1",
        expected_source_revisions: {}, writeback_targets: [],
      },
      links: [{ rel: "CHECKS_ACCESS_GRANT", to: "AG-0032" }],
    }),
    rec({
      id: "PROP-0412-03", type: "action_proposal", scope: "ot_telemetry", at: t(D, "14:20:00"),
      payload: {
        title: "Raise the Unit 5A feed controller setpoint", decision_id: "DEC-0412-03", action_type: "write_ot_setpoint_interlock_or_alarm_limit",
        proposer_actor_id: "AGENT-OPS-02", proposer_is_agent: true, authority_class: "PROHIBITED", approval_tier: null,
        approver_role: null, quantity: 39_500, unit: "bbl/day", estimated_margin_effect_usd: null,
        estimate_provenance: null, estimate_source: null, estimate_basis: "No estimate. A PROHIBITED action is never classified by an estimate.",
        knowledge_cutoff_utc: t(D, "14:20:00"), expires_at_utc: t(D, "14:20:00"), expiry_rule: "PROHIBITED maps to DENIED. No approval path exists (ADR-0056).",
        policy_version: "policy-v2-mock", payload_digest: "0b9c8d7e6f5a4b3c2d1e0f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c4d3e2f1a0b9c",
        expected_source_revisions: {}, writeback_targets: [],
      },
      links: [{ rel: "TARGETS", to: "TAG-REFA.DHT.FI_5101.PV" }],
    }),
    rec({
      id: "PROP-0412-04", type: "action_proposal", scope: "commercial_crm", at: t(D, "15:05:00"),
      payload: {
        title: "Sell 20,000 bbl of ULSD on the spot market", decision_id: "DEC-0412-04", action_type: "spot_purchase_or_sale",
        proposer_actor_id: "PER-014", proposer_is_agent: false, authority_class: "REQUIRE_APPROVAL", approval_tier: 2,
        approver_role: "Commercial Manager", quantity: SPOT_BBL, unit: VOLUME_UNIT, estimated_margin_effect_usd: SPOT_BBL * SPOT_MARGIN_ASSUMED,
        estimated_notional_usd: SPOT_BBL * SPOT_PRICE_ASSUMED,
        estimate_provenance: "SCENARIO_ASSUMPTION", estimate_source: null, estimate_basis: "Assumed price and margin of the Option this proposal carries. Not from #257 and not from a model run.",
        knowledge_cutoff_utc: t(D, "15:05:00"), expires_at_utc: t(D, "19:05:00"), expiry_rule: "Tier 2 expires 4 logical hours after the proposal (ADR-0056)",
        policy_version: "policy-v2-mock", payload_digest: "5e4d3c2b1a0f9e8d7c6b5a4f3e2d1c0b9a8f7e6d5c4b3a2f1e0d9c8b7a6f5e4d",
        expected_source_revisions: { erpnext: "rev-00412-3" }, writeback_targets: ["erpnext", "twenty_crm"],
      },
      links: [{ rel: "PROPOSES", to: "OPT-0412-2" }, { rel: "CHECKS_ACCESS_GRANT", to: "AG-0031" }],
    }),
    rec({
      id: "AG-0031", type: "access_grant", scope: "access_grants", source: "access_grants", at: t("2028-03-15", "14:00:00"), branch: BASE,
      payload: { title: "Access Grant: approve Tier 2 commercial actions", grants: "action permission", action_scope: "approve_tier_2_commercial", holder_role: "Commercial Manager", valid_from_utc: t("2028-03-15", "14:00:00"), valid_until_utc: null, issued_by: "Access and Grants domain" },
    }),
    rec({
      id: "AG-0032", type: "access_grant", scope: "access_grants", source: "access_grants", at: t("2028-03-15", "14:00:00"), branch: BASE,
      payload: { title: "Access Grant: approve Tier 1 physical actions", grants: "action permission", action_scope: "approve_tier_1_physical", holder_role: "Shift Supervisor", valid_from_utc: t("2028-03-15", "14:00:00"), valid_until_utc: null, issued_by: "Access and Grants domain" },
    }),
    // Post-cutoff. The Release Authorization arrives after the branch head.
    rec({
      id: "RA-5A-0412", type: "release_authorization", scope: "lab_quality", source: "refinery_lims", at: t(D, "17:20:00"),
      payload: { title: "Release Authorization for the ULSD lot", issued_by_role: "Laboratory Supervisor", canary: "POSTCUTOFF-CANARY-RA-c2e8" },
      links: [{ rel: "RELEASES", to: "LOT-5A-0412" }],
    }),
  ];
}

function branchRecords(hoursEarly: number): Envelope[] {
  const sealed = (state: string) => ({ kernel: state, resource_queue: state, subledger: state, outbox_inbox: state });
  return [
    baseline({
      // Ingested at the checkpoint instant itself, which is also the baseline's head.
      id: "BRST-wm2-baseline", type: "branch_status", scope: "branch_control", at: T0, lagSeconds: 0,
      payload: {
        title: STATUS_TITLE, state: "CLOSED_HISTORY_IMMUTABLE",
        checkpoint_manifest_sha256: "9a1f4c7e2b5d8a0c3f6e9b2d5a8c1f4e7b0d3a6c9f2e5b8d1a4c7f0e3b6d9a2c", checkpoint_at_utc: T0,
        sealed_components: sealed("SEALED"), writeback: "NONE", promotion: "This is the baseline.",
      },
    }),
    // A status record describes a checkpoint that is already sealed, so it is never ingested
    // before checkpoint_at_utc. The live branch has two: one from its start and one at 15:00.
    rec({
      id: `BRST-${LIVE}-1`, type: "branch_status", scope: "branch_control", at: t(D, "13:05:00"),
      payload: {
        title: STATUS_TITLE, state: "ACTIVE_HEADLESS",
        checkpoint_manifest_sha256: "7e1b4d7a0c3f6e9b2d5a8c1f4e7b0d3a6c9f2e5b8d1a4c7f0e3b6d9a2c5f8e1b", checkpoint_at_utc: T0,
        sealed_components: sealed("SEALED"), writeback: "STAGING_LEDGER_ONLY", staged_drafts: 0,
        promotion: "Promotion to a new baseline is a separate human-governed step. It is not available here.",
      },
    }),
    rec({
      id: `BRST-${LIVE}-2`, type: "branch_status", scope: "branch_control", at: t(D, "15:00:00"),
      payload: {
        title: STATUS_TITLE, state: "ACTIVE_HEADLESS",
        checkpoint_manifest_sha256: "4d7a0c3f6e9b2d5a8c1f4e7b0d3a6c9f2e5b8d1a4c7f0e3b6d9a2c5f8e1b4d7a", checkpoint_at_utc: t(D, "15:00:00"),
        sealed_components: sealed("SEALED"), writeback: "STAGING_LEDGER_ONLY", staged_drafts: 2,
        promotion: "Promotion to a new baseline is a separate human-governed step. It is not available here.",
      },
    }),
    rec({
      id: `BRST-${WHATIF}`, type: "branch_status", scope: "branch_control", branch: WHATIF, at: t(D, "14:35:00"),
      payload: {
        title: STATUS_TITLE, state: "DRAFT_UNAPPROVED",
        checkpoint_manifest_sha256: "c2e5b8d1a4c7f0e3b6d9a2c5f8e1b4d7a0c3f6e9b2d5a8c1f4e7b0d3a6c9f2e5", checkpoint_at_utc: t(D, "14:35:00"),
        sealed_components: { ...sealed("SEALED"), subledger: "NOT_SEALED" }, writeback: "STAGING_LEDGER_ONLY", staged_drafts: 1,
        promotion: "Drafts stay in the branch-scoped staging ledger until a person reviews them.",
      },
    }),
    rec({
      id: `BRST-${SCENARIO_C}`, type: "branch_status", scope: "branch_control", branch: SCENARIO_C, split: "validation", at: t("2017-08-26", "12:00:00"),
      payload: {
        title: STATUS_TITLE, state: "SCENARIO_SEPARATE_HISTORY",
        checkpoint_manifest_sha256: "f0e3b6d9a2c5f8e1b4d7a0c3f6e9b2d5a8c1f4e7b0d3a6c9f2e5b8d1a4c7f0e3", checkpoint_at_utc: t("2017-08-26", "12:00:00"),
        sealed_components: sealed("SEALED"), writeback: "NONE", promotion: "Never joins the continuous close chain.",
      },
    }),
    rec({
      id: "EVT-HARVEY-0001", type: "event", scope: "plant_physics", branch: SCENARIO_C, split: "validation", at: t("2017-08-25", "18:00:00"),
      payload: { event_type: "weather.hurricane.landfall_warning", title: "Landfall warning for the refinery site", canary: "HARVEY-BRANCH-CANARY-5d1c" },
    }),
    // Branch KPIs for the read-only comparison.
    rec({ id: "KPI-LIVE-ATP", type: "branch_kpi", scope: "supply_chain_logistics", prov: "DERIVED", at: t(D, "14:12:00"), payload: { kpi: "ULSD Available-to-Promise at Terminal 3", unit: "bbl", value: DELIVERY_BBL } }),
    rec({ id: "KPI-LIVE-MAR", type: "branch_kpi", scope: "finance_gl", prov: "DERIVED", at: t(D, "14:15:00"), payload: { kpi: "Prorated planning exposure", unit: "USD", value: proratedExposureUsd(hoursEarly) } }),
    rec({ id: "KPI-LIVE-PEN", type: "branch_kpi", scope: "commercial_crm", prov: "DERIVED", at: t(D, "14:30:00"), payload: { kpi: "Estimated shortfall penalty avoided", unit: "USD", value: PENALTY_AVOIDED_USD } }),
    rec({ id: "KPI-WHATIF-ATP", type: "branch_kpi", scope: "supply_chain_logistics", branch: WHATIF, prov: "DERIVED", at: t(D, "14:36:00"), payload: { kpi: "ULSD Available-to-Promise at Terminal 3", unit: "bbl", value: 0 } }),
    rec({ id: "KPI-WHATIF-MAR", type: "branch_kpi", scope: "finance_gl", branch: WHATIF, prov: "DERIVED", at: t(D, "14:36:00"), payload: { kpi: "Prorated planning exposure", unit: "USD", value: 0 } }),
    rec({ id: "KPI-WHATIF-PEN", type: "branch_kpi", scope: "commercial_crm", branch: WHATIF, prov: "DERIVED", at: t(D, "14:36:00"), payload: { kpi: "Estimated shortfall penalty avoided", unit: "USD", value: 0 } }),
    // Holdout record on the baseline. Excluded by default at every cutoff.
    baseline({
      id: "CLOSE-2028-05", type: "monthly_close", scope: "finance_gl", split: "r25_holdout", at: t("2028-04-01", "04:00:00"),
      payload: { title: "May 2028 close", canary: "R25-HOLDOUT-CANARY-ab47" },
    }),
  ];
}

function crosswalk(): Envelope[] {
  // `canonical_ref` restates the identifier of the canonical record, so it is a quoted fact whose
  // basis is that record. The server returns it to a reader who may see that record. One role is
  // exempt: IDENTITY_STEWARD sees the identifier alone (ADR-0101, decision 7).
  const cw = (id: string, target: string, payload: Record<string, unknown>, at = t("2028-03-20", "10:00:00")) =>
    baseline({
      id, type: "crosswalk_assertion", scope: "identity_crosswalk", at,
      payload: { provenance_note: "Reified, effective-dated. Never owl:sameAs.", ...payload, canonical_ref: { value: String(payload.canonical_ref), basis: [target] } },
      links: [{ rel: "MAPS_TO", to: target }],
    });
  const tag = (name: string) => `TAG-${name}`;
  return [
    cw("CWA-0001", tag("REFA.DHT.FI_5101.PV"), { source_system: "ot_historian", source_namespace: "dcs-legacy", native_id: "5A_FI5101", canonical_ref: "REFA.DHT.FI_5101.PV", mapping_relation: "skos:exactMatch", valid_from_utc: t("2025-07-01", "05:00:00"), valid_to_utc: null, status: "ACCEPTED", steward_ref: "PER-001", decision_ref: "IDS-DEC-0101", evidence_ref: "EDI drawing 510-PID-003 rev C", tag_class: "Class 2: legacy DCS convention", ice_class: 2 }),
    cw("CWA-0002", "CUST-07", { source_system: "erpnext", source_namespace: "erpnext.customer", native_id: "CUST-00007", canonical_ref: "CUST-07", mapping_relation: "ppc:bridgesTo", valid_from_utc: t("2025-07-01", "05:00:00"), valid_to_utc: null, status: "ACCEPTED", steward_ref: "PER-001", decision_ref: "IDS-DEC-0102", evidence_ref: "Customer master load receipt", tag_class: "Not a tag", ice_class: null }),
    cw("CWA-0003", tag("REFA.DHT.TI_5107.PV"), { source_system: "ot_historian", source_namespace: "vendor-skid-K", native_id: "PKG7.TT.004", canonical_ref: "REFA.DHT.TI_5107.PV", mapping_relation: "skos:closeMatch", valid_from_utc: t("2027-02-01", "06:00:00"), valid_to_utc: null, status: "PROPOSED", steward_ref: null, decision_ref: null, evidence_ref: "Candidate from the harmonizer agent", tag_class: "Class 3: vendor package skid tag", ice_class: 3, proposed_by: "AGENT-HARMONIZER-01" }),
    cw("CWA-0004", tag("REFA.CDU.TI_1101.PV"), { source_system: "ot_historian", source_namespace: "dcs-legacy", native_id: "TI-101", canonical_ref: "REFA.CDU.TI_1101.PV", mapping_relation: "skos:exactMatch", valid_from_utc: t("2025-07-01", "05:00:00"), valid_to_utc: null, status: "CONFLICT", steward_ref: null, decision_ref: null, evidence_ref: "Two units use the short name TI-101", tag_class: "Class 5: ambiguous colliding short name", ice_class: 5, conflict_group: "TI-101" }),
    cw("CWA-0005", tag("REFA.DHT.TI_5101.PV"), { source_system: "ot_historian", source_namespace: "dcs-legacy", native_id: "TI-101", canonical_ref: "REFA.DHT.TI_5101.PV", mapping_relation: "skos:exactMatch", valid_from_utc: t("2025-07-01", "05:00:00"), valid_to_utc: null, status: "CONFLICT", steward_ref: null, decision_ref: null, evidence_ref: "Two units use the short name TI-101", tag_class: "Class 5: ambiguous colliding short name", ice_class: 5, conflict_group: "TI-101" }),
    cw("CWA-0006", tag("REFA.DHT.PI_5120.PV"), { source_system: "ot_historian", source_namespace: "dcs-legacy", native_id: "5A_PI5120_OLD", canonical_ref: "REFA.DHT.PI_5120.PV", mapping_relation: "skos:exactMatch", valid_from_utc: t("2025-07-01", "05:00:00"), valid_to_utc: t("2027-06-01", "05:00:00"), status: "SUPERSEDED", steward_ref: "PER-001", decision_ref: "IDS-DEC-0077", evidence_ref: "Tag renamed in the 2027 DCS migration", tag_class: "Class 6: temporal rename, retired tag", ice_class: 6 }),
    baseline({ id: "UCE-0001", type: "unit_conversion_edge", scope: "identity_crosswalk", payload: { from_unit: "ppmw", to_unit: "P1", factor: 0.0001, basis_note: "#257 section 7. P1 is the unit code for percent.", example: "8 ppmw * 0.0001 = 0.0008 P1", direction: "projection only" } }),
    baseline({ id: "UCE-0002", type: "unit_conversion_edge", scope: "identity_crosswalk", payload: { from_unit: "P1", to_unit: "ppmw", factor: 10_000, basis_note: "Inverse of UCE-0001.", example: "0.0008 P1 * 10,000 = 8 ppmw", direction: "projection only" } }),
  ];
}

function resilience(): Envelope[] {
  const at = t(D, "14:50:00");
  const ops = (id: string, type: string, payload: Record<string, unknown>) =>
    rec({ id, type, scope: "platform_operations", at, lagSeconds: 30, payload: { fixture_status: "Mock status. Not a reading from a live host.", ...payload } });
  const health = (id: string, host: string, service: string, state: string, role: string) =>
    ops(id, "service_health", { host, service, state, role, observed_at_utc: at });
  const gate = (n: number, title: string, pyshacl: string, sparql: string, cypher: string) =>
    ops(`GATE-${n}`, "semantic_gate", { gate_number: n, title, pyshacl, oxigraph_sparql: sparql, relate_cypher: cypher });
  return [
    health("SVC-01", "exe.dev PPC VM", "workspace API (FastAPI)", "UP", "core service"),
    health("SVC-02", "exe.dev PPC VM", "PostgreSQL 17 + TimescaleDB", "UP", "workflow state, approvals, live historian window"),
    health("SVC-03", "exe.dev PPC VM", "NATS JetStream", "UP", "IT event bus"),
    health("SVC-04", "exe.dev PPC VM", "Mosquitto (Sparkplug B)", "DEGRADED", "OT live branch stream"),
    health("SVC-05", "exe.dev PPC VM", "OTel collector", "UP", "observability"),
    health("SVC-06", "exe.dev PPC VM", "Relate v1.4.0 Bolt replica (--read-only)", "UP", "serving graph"),
    health("SVC-07", "omarchy-taekwondo.exe.xyz", "ERPNext", "UP", "system of record: commercial transactions"),
    health("SVC-08", "omarchy-taekwondo.exe.xyz", "OpenMetadata", "UP", "system of record: catalog and lineage"),
    health("SVC-09", "omarchy-taekwondo.exe.xyz", "Twenty CRM", "UP", "system of record: accounts"),
    health("SVC-10", "omarchy-taekwondo.exe.xyz", "Relate v1.4.0 single writer", "UP", "graph ingestion"),
    ops("BKP-sqlite", "backup_tail", { store: "SQLite WAL (simulation, checkpoints, subledger, outbox/inbox)", source_high_water: 48_211, shipped_high_water: 48_211, state: "CURRENT" }),
    ops("BKP-postgres", "backup_tail", { store: "PostgreSQL WAL archive", source_high_water: 9_904, shipped_high_water: 9_904, state: "CURRENT" }),
    ops("BKP-mariadb", "backup_tail", { store: "MariaDB row binlog (ERPNext)", source_high_water: 20_417, shipped_high_water: 20_390, state: "RECOVERY_GAP", missing_tail: 27, consequence: "Outbound consequential write-backs to ERPNext are paused until the tail is reconciled. Read-only replay stays allowed." }),
    ops("BKP-mysql", "backup_tail", { store: "MySQL row binlog (logistics)", source_high_water: 7_781, shipped_high_water: 7_781, state: "CURRENT" }),
    ops("BKP-relate", "backup_tail", { store: "Relate .rl snapshot", source_high_water: 311, shipped_high_water: 311, state: "CURRENT" }),
    ops("DRIFT-01", "verification_drift", { model: "v2_writeback_saga.qnt", state: "VERIFICATION_DRIFT", last_verified_commit: "5131f44", touched: "integration/v2/contracts.py", consequence: "Claims that rest on this model stay withheld until the model and checks are rerun." }),
    ops("DRIFT-02", "verification_drift", { model: "v2_cutoff_and_authority.qnt", state: "IN_SYNC", last_verified_commit: "5131f44", touched: null, consequence: null }),
    gate(1, "Point-in-time decision reconstruction, including the 60 second window", "PASS", "PASS", "PASS"),
    gate(2, "An Access Grant does not entail reliance", "PASS", "PASS", "PASS"),
    gate(3, "A passing assay does not entail a Release Authorization", "PASS", "PASS", "PASS"),
    gate(4, "An Option never counts as an Instruction or Decision", "PASS", "PASS", "PASS"),
    gate(5, "Ambiguous, unmapped and retired tags fail closed to UNRESOLVED", "PASS", "PASS", "INCONCLUSIVE"),
    gate(6, "DENY beats ALLOW; revoked, expired and backdated grants deny; r25_holdout excluded", "PASS", "PASS", "PASS"),
    gate(7, "Consumes is distinct from produces; POTENTIAL_EXPOSURE is distinct from quantified impact", "PASS", "PASS", "PASS"),
    gate(8, "Cross-branch isolation", "PASS", "PASS", "PASS"),
    ops("LOSS-01", "rdf_lpg_loss_report", { state: "PRESENT", dropped_constructs: 3, note: "Three RDF constructs have no LPG form in this mock report." }),
    ops("MANIFEST-01", "bundle_manifest", { bundle_version: "0.0.0-mock.1", leak_audit: "PASS", parity_vectors: "PRESENT", expected_manifest_sha256: "b6d9a2c5f8e1b4d7a0c3f6e9b2d5a8c1f4e7b0d3a6c9f2e5b8d1a4c7f0e3b6d9", r25_holdout: "EXCLUDED_BY_DEFAULT" }),
  ];
}

function ice(): Envelope[] {
  const at = t(D, "14:45:00");
  const ot = (id: string, type: string, payload: Record<string, unknown>) =>
    rec({ id, type, scope: "ot_telemetry", source: "ot_historian", at, lagSeconds: 30, payload });
  // Shares of the non-canonical aliases, from #257 section 5. A mapping from a native identifier
  // to a canonical one is a Crosswalk Assertion, so no ICE record restates one or counts them.
  // The ICE screen reads mappings and their counts from the assertions the reader may see.
  const cls = (n: number, name: string, sharePct: number) =>
    ot(`ICE-CLASS-${n}`, "ice_harmonization_class", { class_number: n, name, target_share_pct: sharePct });
  return [
    ot("ICE-UNS", "ice_uns_hierarchy", {
      root: "PPC",
      tree: [
        { path: "PPC", level: "Enterprise" }, { path: "PPC/REFA", level: "Site" }, { path: "PPC/REFA/DHT", level: "Area" },
        { path: "PPC/REFA/DHT/5A", level: "Unit" }, { path: "PPC/REFA/DHT/5A/FI_5101", level: "Equipment" },
        { path: "PPC/REFA/DHT/5A/FI_5101/PV", level: "Tag" }, { path: "PPC/REFA/DHT/5A/TI_5101", level: "Equipment" },
        { path: "PPC/REFA/DHT/5A/TI_5101/PV", level: "Tag" }, { path: "PPC/REFA/DHT/5A/PI_5120", level: "Equipment" },
        { path: "PPC/REFA/DHT/5A/PI_5120/PV", level: "Tag" },
      ],
    }),
    ot("ICE-SPB", "ice_sparkplug_health", {
      group_id: "PPC-REFA",
      edge_nodes: [
        { edge_node: "DHT-EDGE-01", state: "ONLINE", last_nbirth_utc: t(D, "05:02:11"), sequence_gaps_last_hour: 0 },
        { edge_node: "DHT-EDGE-02", state: "STALE", last_nbirth_utc: t(D, "11:47:30"), sequence_gaps_last_hour: 4 },
        { edge_node: "TANKFARM-EDGE-01", state: "ONLINE", last_nbirth_utc: t(D, "05:02:40"), sequence_gaps_last_hour: 0 },
      ],
    }),
    ot("ICE-OPCUA", "ice_opcua_health", {
      endpoint: "opc.tcp://refa-ot-sim:4840 (simulated)", session_state: "ACTIVE", namespace: "urn:ppc:refa:ot",
      quality_counts: [
        { quality: "GOOD", encoding: "0x00000000", tags: 1_184 },
        { quality: "UNCERTAIN", encoding: "0x40000000", tags: 37 },
        { quality: "BAD", encoding: "0x80000000", tags: 12 },
      ],
    }),
    cls(1, "Site and unit prefixes", 30),
    cls(2, "Legacy DCS conventions", 25),
    cls(3, "Vendor package skid tags", 15),
    cls(4, "Suffix and unit drift (ppmw and P1)", 15),
    cls(5, "Ambiguous colliding short names", 10),
    cls(6, "Temporal renames, retired and orphan tags", 5),
    ot("ICE-ISSUE-04", "ice_tag_issue", { native_id: "REFA.DHT.AI_5140.PV", issue: "QUALITY_BAD", reason_class: "OPC UA", detail: "Quality 0x80000000 for the last 14 samples. STALE or BAD telemetry blocks consequential execution." }),
    ot("ICE-ISSUE-05", "ice_tag_issue", { native_id: "DHT-EDGE-02", issue: "SPARKPLUG_STALE", reason_class: "Sparkplug B", detail: "Four sequence gaps in the last hour." }),
  ];
}

function personas(): Persona[] {
  const person = (actor_id: string, role: string, n: number, note = ""): Persona => ({ actor_id, role, assignment_id: `ASG-${String(n).padStart(3, "0")}`, is_human: true, note });
  return [
    person("PER-014", "Commercial Manager", 14),
    person("PER-009", "Shift Supervisor", 9),
    person("PER-021", "Product Scheduler", 21),
    person("PER-027", "Laboratory Supervisor", 27),
    person("PER-003", "Refinery Operations Manager", 3),
    person("PER-031", "TAR Manager", 31),
    person("PER-018", "Credit Manager", 18),
    person("PER-001", "IDENTITY_STEWARD", 1, "SYNTHETIC Site Identity Steward. Real ownership under ADR-0056 stays OWNER_PENDING."),
  ];
}

function grants(): GrantRecord[] {
  const open = t("2025-07-01", "05:00:00");
  let n = 100;
  const allow = (role: string, scopes: GrantScope[]): GrantRecord[] =>
    scopes.map((scope) => ({ grant_id: `AG-${n++}`, role, scope, effect: "ALLOW", valid_from_utc: open, valid_until_utc: null, recorded_at_utc: open, revoked_at_utc: null }));
  const list: GrantRecord[] = [
    ...allow("Commercial Manager", ["commercial_crm", "finance_gl", "supply_chain_logistics", "maintenance_tar", "plant_physics", "lab_quality", "engineering_config", "access_grants", "branch_control", "identity_crosswalk"]),
    ...allow("Shift Supervisor", ["plant_physics", "ot_telemetry", "maintenance_tar", "supply_chain_logistics", "lab_quality", "engineering_config", "platform_operations", "branch_control", "access_grants"]),
    ...allow("Product Scheduler", ["plant_physics", "supply_chain_logistics", "lab_quality", "maintenance_tar", "engineering_config", "branch_control", "finance_gl"]),
    ...allow("Laboratory Supervisor", ["lab_quality", "supply_chain_logistics", "engineering_config"]),
    ...allow("Refinery Operations Manager", ["plant_physics", "ot_telemetry", "maintenance_tar", "supply_chain_logistics", "lab_quality", "engineering_config", "finance_gl", "commercial_crm", "platform_operations", "branch_control", "access_grants", "identity_crosswalk"]),
    ...allow("TAR Manager", ["maintenance_tar", "plant_physics", "ot_telemetry", "engineering_config", "branch_control"]),
    ...allow("Credit Manager", ["finance_gl", "commercial_crm"]),
    ...allow("IDENTITY_STEWARD", ["identity_crosswalk", "engineering_config", "ot_telemetry", "platform_operations", "branch_control", "access_grants"]),
  ];
  // DENY beats ALLOW. The scheduler holds a legacy ALLOW on finance and an explicit DENY.
  list.push({ grant_id: "AG-900", role: "Product Scheduler", scope: "finance_gl", effect: "DENY", valid_from_utc: open, valid_until_utc: null, recorded_at_utc: open, revoked_at_utc: null });
  // A grant that starts during the story. Half-open interval: denied before 14:00:00Z.
  list.push({ grant_id: "AG-901", role: "Product Scheduler", scope: "commercial_crm", effect: "ALLOW", valid_from_utc: t(D, "14:00:00"), valid_until_utc: null, recorded_at_utc: t(D, "13:55:00"), revoked_at_utc: null });
  // A revocation that is not retroactive: plant data stays readable before 15:00:00Z.
  list.push({ grant_id: "AG-902", role: "Laboratory Supervisor", scope: "plant_physics", effect: "ALLOW", valid_from_utc: open, valid_until_utc: null, recorded_at_utc: open, revoked_at_utc: t(D, "15:00:00") });
  // Action grants. The record with the same id (governance()) is the readable form of each.
  const issued = t("2028-03-15", "14:00:00");
  list.push({ grant_id: "AG-0031", role: "Commercial Manager", scope: "approve_tier_2_commercial", effect: "ALLOW", valid_from_utc: issued, valid_until_utc: null, recorded_at_utc: issued, revoked_at_utc: null });
  list.push({ grant_id: "AG-0032", role: "Shift Supervisor", scope: "approve_tier_1_physical", effect: "ALLOW", valid_from_utc: issued, valid_until_utc: null, recorded_at_utc: issued, revoked_at_utc: null });
  return list;
}

export interface BuildOptions {
  /** Hours by which the turnaround activity completed early. A test changes it to see what follows from the event. */
  hoursEarly?: number;
}

export function buildWorldFixture(options: BuildOptions = {}): WorldFixture {
  const hoursEarly = options.hoursEarly ?? HOURS_EARLY;
  // A label says where a cutoff sits on the branch and nothing about any record.
  const liveChoices: CutoffChoice[] = [
    { cutoff_utc: T0, label: "World checkpoint" },
    { cutoff_utc: t(D, "13:04:00"), label: null },
    { cutoff_utc: t(D, "13:04:20"), label: null },
    { cutoff_utc: t(D, "14:00:00"), label: null },
    { cutoff_utc: t(D, "15:00:00"), label: null },
    { cutoff_utc: t(D, "15:30:00"), label: "Branch head" },
  ];
  return {
    fixture_notice:
      "SYNTHETIC contract mock for UX prototyping. World Model v2 did not generate it. Shapes follow #257 and ADR-0092 through ADR-0098. No test validates its records against schemas/v2.",
    provenance_class: "SYNTHETIC",
    schema_version: "2.0.0-mock",
    site: { site_id: "REFA", label: "Refinery A", time_zone: "America/Chicago" },
    bundle: { bundle_version: "0.0.0-mock.1", semantic_release: "downstream-ontology-1.0.1" },
    branches: [
      { branch_id: LIVE, parent_branch_id: BASE, fork_at_utc: T0, head_utc: t(D, "15:30:00"), kind: "LIVE_FORWARD", fidelity_tier: "C", label: "Live forward 1" },
      { branch_id: BASE, parent_branch_id: null, fork_at_utc: null, head_utc: T0, kind: "BASELINE", fidelity_tier: "R", label: "World Model v2 baseline (placeholder id)" },
      { branch_id: WHATIF, parent_branch_id: BASE, fork_at_utc: T0, head_utc: t(D, "15:30:00"), kind: "WHAT_IF_DRAFT", fidelity_tier: "C", label: "What-if draft 1" },
      { branch_id: SCENARIO_C, parent_branch_id: null, fork_at_utc: null, head_utc: t("2017-08-31", "05:00:00"), kind: "SCENARIO", fidelity_tier: "C", label: "Scenario C branch 1" },
    ],
    cutoff_choices: {
      [LIVE]: liveChoices,
      [WHATIF]: liveChoices,
      [BASE]: [{ cutoff_utc: T0, label: "World checkpoint" }],
      [SCENARIO_C]: [
        { cutoff_utc: t("2017-08-25", "12:00:00"), label: null },
        { cutoff_utc: t("2017-08-26", "12:00:00"), label: null },
        { cutoff_utc: t("2017-08-31", "05:00:00"), label: "Branch head" },
      ],
    },
    personas: personas(),
    grants: grants(),
    records: [...entities(), ...chain(hoursEarly), ...governance(), ...branchRecords(hoursEarly), ...crosswalk(), ...resilience(), ...ice()],
  };
}
