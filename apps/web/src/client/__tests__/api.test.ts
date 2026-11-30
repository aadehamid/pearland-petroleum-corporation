import { afterEach, describe, expect, it, vi } from "vitest";
import {
  fetchGraphPackage,
  fetchScenarioC,
  fetchSdtTrend,
  fetchSisStatus,
  fetchTelemetryAlarms,
  fetchValidationSummary,
  loginAccessToken,
  shelveTelemetryAlarm,
  unshelveTelemetryAlarm,
} from "../api";

afterEach(() => {
  vi.restoreAllMocks();
});

describe("FastAPI full-stack client contract (ADR-0063)", () => {
  it("posts OAuth2 form credentials to /api/v1/login/access-token", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ access_token: "tok.sig", token_type: "bearer" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    const token = await loginAccessToken("planner_1", "ppc-fixture-dev-only");
    expect(token).toBe("tok.sig");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/v1/login/access-token");
    expect(init?.method).toBe("POST");
    expect(String(init?.body)).toContain("username=planner_1");
  });

  it("sends Bearer token without any spoofable X-Role header on /api/v1/graph/package", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ nodes: [], edges: [], model_quantified_cards: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    await fetchGraphPackage("signed.token", "scn-a-baseline", "2026-06-15T10:30:00Z");
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe(
      "/api/v1/graph/package?branch_id=scn-a-baseline&cutoff_utc=2026-06-15T10%3A30%3A00Z",
    );
    const headers = new Headers(init?.headers);
    expect(headers.get("Authorization")).toBe("Bearer signed.token");
    expect(headers.has("X-Role")).toBe(false);
  });

  it("surfaces plain-text HTTP errors cleanly without throwing JSON SyntaxError", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response("Bad Gateway", { status: 502, headers: { "Content-Type": "text/plain" } }),
    );
    await expect(
      fetchGraphPackage("signed.token", "scn-a-baseline", "2026-06-15T10:30:00Z"),
    ).rejects.toThrow("Bad Gateway");
  });

  it("calls observable telemetry endpoints with Bearer auth and parses exact wire keys", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            provenance_class: "SYNTHETIC",
            tag_id: "REFA.FCC.TI_4002.PV",
            description: "riser_outlet_temperature",
            unit: "degC",
            eu_range: [480, 560],
            exception_dev_pct: 0.5,
            comp_dev_pct: 1.0,
            comp_dev_eu: 0.8,
            comp_max_seconds: 28800,
            horizon_minutes: 120,
            available_tags: ["REFA.FCC.TI_4002.PV"],
            compression_stats: { raw_count: 121, archived_count: 18, compression_ratio: 6.72 },
            c4_verification: {
              passed: true,
              max_abs_error_eu: 0.41,
              comp_dev_eu: 0.8,
              max_archive_gap_seconds: 600,
              comp_max_seconds: 28800,
              raw_count: 121,
              archived_count: 18,
              compression_ratio: 6.72,
            },
            raw_points: [],
            archived_points: [],
            reconstructed_points: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            provenance_class: "SYNTHETIC",
            active_count: 1,
            active_alarms: [],
            shelved_count: 0,
            shelved_alarms: [],
            recent_events: [],
            e4_priority_mix: {
              total_alarms: 60,
              counts: { LOW: 48, MEDIUM: 9, HIGH: 3 },
              percentages: { LOW: 80, MEDIUM: 15, HIGH: 5 },
              passed: true,
            },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ alarm_id: "ALM-1", shelved: true, state: "SHELVED" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ alarm_id: "ALM-1", unshelved: true, state: "UNACK_ACTIVE" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            provenance_class: "SCENARIO_ASSUMPTION",
            isolation_policy: "READ_ONLY_BPCS_ISOLATED_IEC_61511",
            degraded_voting_policy: "DEGRADE_TO_1OO2_ON_SINGLE_BAD_TRIP_ON_TWO_BAD",
            sif_count: 4,
            functions: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            provenance_class: "DERIVED",
            wm1_level_e: { available: true, all_gates_passed: true },
            wm2_dynamic_fcc: { available: true, wm2_gate_status: "HELD (ADR-0073)" },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );

    const sdt = await fetchSdtTrend("tok", "REFA.FCC.TI_4002.PV", 120);
    expect(sdt.c4_verification.max_abs_error_eu).toBe(0.41);
    const alm = await fetchTelemetryAlarms("tok");
    expect(alm.e4_priority_mix.percentages.LOW).toBe(80);
    await shelveTelemetryAlarm("tok", "ALM-1", 1800, "check");
    await unshelveTelemetryAlarm("tok", "ALM-1");
    const sis = await fetchSisStatus("tok");
    expect(sis.sif_count).toBe(4);
    const val = await fetchValidationSummary("tok");
    expect(val.wm1_level_e.all_gates_passed).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(6);
  });

  it("calls /api/v1/workspace/scenario-c with cutoff, mode_swing, realization and Bearer auth", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(
        JSON.stringify({
          case_id: "SCN-C-HARVEY-2017",
          reader_role: "Planner",
          cutoff_utc: "2017-08-26T12:00:00Z",
          cutoff_phase: "LANDFALL_48H",
          selected_mode: "max_distillate",
          selected_realization: "HARVEY_MEDIAN_FLOOD",
          advisories_visible: [],
          eia_padd3_trough_visible: false,
          eia_padd3_summary: null,
          pymc_posterior_summary: null,
          realization_kpis: {
            effective_crude_charge_bbl_per_day: 113400,
            expected_ulsd_otif_pct: 88.8372,
            expected_all_product_otif_pct: 87.9271,
            expected_ulsd_customer_penalty_usd: 164250,
            expected_all_product_customer_penalty_usd: 389250,
            total_margin_at_risk_usd: 1588050,
            provenance_class: "DERIVED",
          },
          uc4_mode_swing: null,
          policy_classification: {
            authority_class: "ESCALATE",
            policy_result: "ESCALATED",
            tier: 3,
            required_approver_role: "VP Supply and Operations",
          },
          provenance_class: "DERIVED",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );

    const res = await fetchScenarioC(
      "signed.token",
      "2017-08-26T12:00:00Z",
      "max_distillate",
      "HARVEY_MEDIAN_FLOOD",
    );
    expect(res.cutoff_phase).toBe("LANDFALL_48H");
    expect(res.policy_classification?.tier).toBe(3);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe(
      "/api/v1/workspace/scenario-c?cutoff_utc=2017-08-26T12%3A00%3A00Z&mode_swing=max_distillate&realization=HARVEY_MEDIAN_FLOOD",
    );
    const headers = new Headers(init?.headers);
    expect(headers.get("Authorization")).toBe("Bearer signed.token");
    expect(headers.has("X-Role")).toBe(false);
  });
});
