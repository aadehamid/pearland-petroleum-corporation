import type {
  AlarmsResponse,
  EvidenceListResponse,
  EvidencePreviewResponse,
  FeedProbeResult,
  FixtureAccount,
  GraphPackage,
  PolicyState,
  SavedInvestigation,
  ScenarioCMode,
  ScenarioCRealization,
  ScenarioCResponse,
  SdtTrendResponse,
  SisStatusResponse,
  UserSession,
  ValidationSummaryResponse,
  WorkspaceOverview,
} from "../types/api";

const API_BASE = "";

export class ApiError extends Error {
  status: number;
  detail: unknown;

  constructor(status: number, detail: unknown) {
    const msg =
      typeof detail === "string"
        ? detail
        : typeof detail === "object" && detail !== null && "reason" in detail
          ? String((detail as { reason: unknown }).reason)
          : `Request failed (${status})`;
    super(msg);
    this.status = status;
    this.detail = detail;
  }
}

async function requestJson<T>(
  path: string,
  options: RequestInit = {},
  token?: string | null,
): Promise<T> {
  const headers = new Headers(options.headers);
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  const resp = await fetch(`${API_BASE}${path}`, { ...options, headers });
  const text = await resp.text();
  let parsed: unknown = null;
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = text;
    }
  }
  if (!resp.ok) {
    const detail =
      typeof parsed === "object" && parsed !== null && "detail" in parsed
        ? (parsed as { detail: unknown }).detail
        : parsed || resp.statusText;
    throw new ApiError(resp.status, detail);
  }
  if (text && typeof parsed === "string") {
    throw new ApiError(resp.status, "Expected JSON response from API");
  }
  return parsed as T;
}

export async function loginAccessToken(username: string, password: string): Promise<string> {
  const form = new URLSearchParams();
  form.set("username", username);
  form.set("password", password);
  const res = await requestJson<{ access_token: string; token_type: string }>(
    "/api/v1/login/access-token",
    {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: form.toString(),
    },
  );
  return res.access_token;
}

export function fetchMe(token: string): Promise<UserSession> {
  return requestJson<UserSession>("/api/v1/users/me", {}, token);
}

export async function fetchFixtureRoster(): Promise<FixtureAccount[]> {
  try {
    const data = await requestJson<{ accounts: FixtureAccount[] }>("/api/v1/users/fixture-roster");
    return data.accounts;
  } catch {
    return [];
  }
}

export function fetchWorkspaceOverview(
  token: string,
  branchId: string,
  cutoffUtc: string,
): Promise<WorkspaceOverview> {
  const qs = new URLSearchParams({ branch_id: branchId, cutoff_utc: cutoffUtc });
  return requestJson<WorkspaceOverview>(`/api/v1/workspace/overview?${qs.toString()}`, {}, token);
}

export function probeFeed(
  token: string,
  branchId: string,
  requestedFeedBpd: number,
  scenarioMode: "SCN-A-T125" | "SCN-A-H2CONT",
  cutoffUtc: string,
): Promise<FeedProbeResult> {
  return requestJson<FeedProbeResult>(
    "/api/v1/workspace/probe-feed",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        branch_id: branchId,
        requested_feed_bbl_per_day: requestedFeedBpd,
        scenario_mode: scenarioMode,
        cutoff_utc: cutoffUtc,
      }),
    },
    token,
  );
}

export function fetchGraphPackage(
  token: string,
  branchId: string,
  cutoffUtc: string,
): Promise<GraphPackage> {
  const qs = new URLSearchParams({ branch_id: branchId, cutoff_utc: cutoffUtc });
  return requestJson<GraphPackage>(`/api/v1/graph/package?${qs.toString()}`, {}, token);
}

export function fetchPolicyState(token: string, branchId: string, cutoffUtc: string): Promise<PolicyState> {
  const qs = new URLSearchParams({ branch_id: branchId, cutoff_utc: cutoffUtc });
  return requestJson<PolicyState>("/api/v1/proposals?" + qs, {}, token);
}

export function submitProposal(
  token: string,
  body: {
    proposal_id: string;
    branch_id: string;
    action_type: string;
    payload: Record<string, unknown>;
    metrics: Record<string, unknown>;
    expected_source_revision: string;
    now_utc?: string;
  },
): Promise<Record<string, unknown>> {
  return requestJson<Record<string, unknown>>(
    "/api/v1/proposals",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    },
    token,
  );
}

export function authorizeProposal(
  token: string,
  proposalId: string,
  body: { auth_id: string; branch_id: string; payload_digest: string; now_utc?: string },
): Promise<Record<string, unknown>> {
  return requestJson<Record<string, unknown>>(
    `/api/v1/proposals/${encodeURIComponent(proposalId)}/authorize`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    },
    token,
  );
}

export function executeProposal(
  token: string,
  proposalId: string,
  body: {
    idempotency_key: string;
    auth_id: string | null;
    branch_id: string;
    payload: Record<string, unknown>;
    current_source_revision: string;
    now_utc?: string;
  },
): Promise<Record<string, unknown>> {
  return requestJson<Record<string, unknown>>(
    `/api/v1/proposals/${encodeURIComponent(proposalId)}/execute`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    },
    token,
  );
}

export function fetchInvestigations(token: string, cutoffUtc: string): Promise<{ investigations: SavedInvestigation[] }> {
  const qs = new URLSearchParams({ cutoff_utc: cutoffUtc });
  return requestJson<{ investigations: SavedInvestigation[] }>("/api/v1/investigations?" + qs, {}, token);
}

export function createInvestigation(
  token: string,
  body: {
    investigation_id: string;
    request_id: string;
    branch_id: string;
    cutoff_utc: string;
  },
): Promise<SavedInvestigation> {
  return requestJson<SavedInvestigation>(
    "/api/v1/investigations",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    },
    token,
  );
}

export function transitionInvestigation(
  token: string,
  investigationId: string,
  targetStatus: string,
): Promise<SavedInvestigation> {
  return requestJson<SavedInvestigation>(
    `/api/v1/investigations/${encodeURIComponent(investigationId)}/transition`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target_status: targetStatus }),
    },
    token,
  );
}

export function fetchSdtTrend(
  token: string,
  tagId?: string,
  horizonMinutes = 120,
): Promise<SdtTrendResponse> {
  const params = new URLSearchParams({ horizon_minutes: String(horizonMinutes) });
  if (tagId) params.set("tag_id", tagId);
  return requestJson<SdtTrendResponse>(`/api/v1/telemetry/sdt-trend?${params.toString()}`, {}, token);
}

export function fetchTelemetryAlarms(token: string): Promise<AlarmsResponse> {
  return requestJson<AlarmsResponse>("/api/v1/telemetry/alarms", {}, token);
}

export function acknowledgeTelemetryAlarm(
  token: string,
  alarmId: string,
): Promise<Record<string, unknown>> {
  return requestJson<Record<string, unknown>>(
    `/api/v1/telemetry/alarms/${encodeURIComponent(alarmId)}/ack`,
    { method: "POST" },
    token,
  );
}

export function shelveTelemetryAlarm(
  token: string,
  alarmId: string,
  durationSeconds = 1800,
  reason = "OPERATOR_SHELVE",
): Promise<Record<string, unknown>> {
  return requestJson<Record<string, unknown>>(
    `/api/v1/telemetry/alarms/${encodeURIComponent(alarmId)}/shelve`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ duration_seconds: durationSeconds, reason }),
    },
    token,
  );
}

export function unshelveTelemetryAlarm(
  token: string,
  alarmId: string,
): Promise<Record<string, unknown>> {
  return requestJson<Record<string, unknown>>(
    `/api/v1/telemetry/alarms/${encodeURIComponent(alarmId)}/unshelve`,
    { method: "POST" },
    token,
  );
}

export function fetchSisStatus(token: string): Promise<SisStatusResponse> {
  return requestJson<SisStatusResponse>("/api/v1/telemetry/sis-status", {}, token);
}

export function fetchValidationSummary(token: string): Promise<ValidationSummaryResponse> {
  return requestJson<ValidationSummaryResponse>("/api/v1/telemetry/validation-summary", {}, token);
}

export function fetchScenarioC(
  token: string,
  cutoffUtc: string,
  modeSwing: ScenarioCMode,
  realization: ScenarioCRealization,
): Promise<ScenarioCResponse> {
  const qs = new URLSearchParams({
    cutoff_utc: cutoffUtc,
    mode_swing: modeSwing,
    realization,
  });
  return requestJson<ScenarioCResponse>(`/api/v1/workspace/scenario-c?${qs.toString()}`, {}, token);
}

export function fetchEvidenceList(
  token: string,
  opts: {
    cutoffUtc: string;
    scenarioId?: string;
    fileFormat?: string;
    family?: string;
    query?: string;
  },
): Promise<EvidenceListResponse> {
  const qs = new URLSearchParams({ cutoff_utc: opts.cutoffUtc });
  if (opts.scenarioId && opts.scenarioId !== "ALL") qs.set("scenario_id", opts.scenarioId);
  if (opts.fileFormat && opts.fileFormat !== "ALL") qs.set("file_format", opts.fileFormat);
  if (opts.family && opts.family !== "ALL") qs.set("family", opts.family);
  if (opts.query && opts.query.trim()) qs.set("query", opts.query.trim());
  return requestJson<EvidenceListResponse>(`/api/v1/workspace/evidence?${qs.toString()}`, {}, token);
}

export function fetchEvidencePreview(
  token: string,
  artifactId: string,
  cutoffUtc: string,
): Promise<EvidencePreviewResponse> {
  const qs = new URLSearchParams({ cutoff_utc: cutoffUtc });
  return requestJson<EvidencePreviewResponse>(
    `/api/v1/workspace/evidence/${encodeURIComponent(artifactId)}/preview?${qs.toString()}`,
    {},
    token,
  );
}
