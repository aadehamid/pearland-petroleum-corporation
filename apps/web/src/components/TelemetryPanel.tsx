import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ApiError,
  acknowledgeTelemetryAlarm,
  fetchSdtTrend,
  fetchSisStatus,
  fetchTelemetryAlarms,
  fetchValidationSummary,
  shelveTelemetryAlarm,
  unshelveTelemetryAlarm,
} from "../client/api";
import type {
  AlarmsResponse,
  SdtTrendResponse,
  SisStatusResponse,
  ValidationSummaryResponse,
} from "../types/api";
import { PlotlyChart } from "./PlotlyChart";

interface TelemetryPanelProps {
  token: string;
  onUnauthorized: () => void;
}

export function TelemetryPanel({ token, onUnauthorized }: TelemetryPanelProps) {
  const [selectedTag, setSelectedTag] = useState<string>("REFA.FCC.TI_4002.PV");
  const [sdt, setSdt] = useState<SdtTrendResponse | null>(null);
  const [alarms, setAlarms] = useState<AlarmsResponse | null>(null);
  const [sis, setSis] = useState<SisStatusResponse | null>(null);
  const [validation, setValidation] = useState<ValidationSummaryResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busyAlarm, setBusyAlarm] = useState<string | null>(null);

  // Monotonic generation counter prevents stale tag/token responses or late 401s from overwriting active state
  const requestGenRef = useRef(0);
  const latestRef = useRef({ token, selectedTag });
  latestRef.current = { token, selectedTag };

  const loadAll = useCallback(async () => {
    const { token: activeToken, selectedTag: activeTag } = latestRef.current;
    const gen = ++requestGenRef.current;
    setError(null);
    try {
      const [sdtRes, almRes, sisRes, valRes] = await Promise.all([
        fetchSdtTrend(activeToken, activeTag, 120),
        fetchTelemetryAlarms(activeToken),
        fetchSisStatus(activeToken),
        fetchValidationSummary(activeToken),
      ]);
      if (gen !== requestGenRef.current || latestRef.current.token !== activeToken) return;
      setSdt(sdtRes);
      setAlarms(almRes);
      setSis(sisRes);
      setValidation(valRes);
    } catch (err) {
      if (gen !== requestGenRef.current || latestRef.current.token !== activeToken) return;
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [onUnauthorized]);

  useEffect(() => {
    void loadAll();
    return () => {
      requestGenRef.current += 1;
    };
  }, [token, selectedTag, loadAll]);

  const runAlarmAction = async (alarmId: string, fn: (tok: string) => Promise<unknown>) => {
    const activeToken = latestRef.current.token;
    const gen = requestGenRef.current;
    setBusyAlarm(alarmId);
    setError(null);
    try {
      await fn(activeToken);
      const updated = await fetchTelemetryAlarms(activeToken);
      if (gen !== requestGenRef.current || latestRef.current.token !== activeToken) return;
      setAlarms(updated);
    } catch (err) {
      if (gen !== requestGenRef.current || latestRef.current.token !== activeToken) return;
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAlarm(null);
    }
  };

  const sdtChartData = useMemo(() => {
    if (!sdt) return [];
    return [
      {
        x: sdt.raw_points.map((p) => p.t_min),
        y: sdt.raw_points.map((p) => p.value),
        name: "Raw 1-min Samples",
        type: "scatter",
        mode: "lines",
        line: { color: "#94a3b8", width: 1.5, dash: "dot" },
      },
      {
        x: sdt.reconstructed_points.map((p) => p.t_min),
        y: sdt.reconstructed_points.map((p) => p.value),
        name: "SDT Linear Reconstruction",
        type: "scatter",
        mode: "lines",
        line: { color: "#0f766e", width: 2.2 },
      },
      {
        x: sdt.archived_points.map((p) => p.t_min),
        y: sdt.archived_points.map((p) => p.value),
        name: "Archived SDT Vertices",
        type: "scatter",
        mode: "markers",
        marker: { color: "#d97706", size: 7 },
      },
    ];
  }, [sdt]);

  const sdtChartLayout = useMemo(
    () => ({
      title: sdt ? `${sdt.tag_id} (${sdt.unit || "EU"}) — SDT Historian (C4)` : "SDT Historian",
      xaxis: { title: "Elapsed Time (min)" },
      yaxis: { title: sdt?.unit || "EU" },
      margin: { t: 42, r: 20, b: 44, l: 58 },
      height: 320,
    }),
    [sdt],
  );

  const wm1StatusLabel = useMemo(() => {
    if (!validation || !validation.wm1_level_e.available) return "UNAVAILABLE";
    return validation.wm1_level_e.all_gates_passed === true ? "PASSED" : "FAILED";
  }, [validation]);

  return (
    <div className="overview-stack">
      {error && <div className="alert-error">{error}</div>}

      <section className="panel">
        <div className="panel-header">
          <div>
            <h3>Swinging Door Historian Trend (C4 Observable)</h3>
            <p className="muted small-meta">
              Compressed vertices vs linear reconstruction using observable v2 tag CompDev/CompMax bounds
              {sdt ? ` · Provenance: ${sdt.provenance_class}` : ""}.
            </p>
          </div>
          {sdt && (
            <label className="control-group">
              <span>Tag</span>
              <select value={selectedTag} onChange={(e) => setSelectedTag(e.target.value)}>
                {sdt.available_tags.map((tid) => (
                  <option key={tid} value={tid}>
                    {tid}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>

        {sdt && (
          <>
            <div className="kpi-strip">
              <div className="metric-card">
                <div className="metric-title">Compression Ratio</div>
                <div className="metric-value">
                  {sdt.compression_stats.raw_count} → {sdt.compression_stats.archived_count}
                </div>
                <div className="muted small-meta">
                  CompDev {sdt.comp_dev_pct}% · CompMax {sdt.comp_max_seconds}s · {sdt.description}
                </div>
              </div>
              <div className="metric-card">
                <div className="metric-title">C4 Bound Check</div>
                <div className="metric-value">{sdt.c4_verification.passed ? "PASS" : "FAIL"}</div>
                <div className="muted small-meta">
                  Max Err {sdt.c4_verification.max_abs_error_eu.toFixed(4)} {sdt.unit} · Max Gap{" "}
                  {sdt.c4_verification.max_archive_gap_seconds}s
                </div>
              </div>
            </div>
            <PlotlyChart
              data={sdtChartData}
              layout={sdtChartLayout}
              height={320}
              ariaLabel="Swinging Door Historian trend chart"
            />
          </>
        )}
      </section>

      <section className="panel">
        <h3>ISA-18.2 Alarm Console (RBAC Protected)</h3>
        {alarms && (
          <>
            <p className="muted small-meta">
              Provenance: {alarms.provenance_class} · Active: {alarms.active_count} · Shelved:{" "}
              {alarms.shelved_count} · E4 mix ({alarms.e4_priority_mix.total_alarms} alarms):{" "}
              {alarms.e4_priority_mix.percentages.LOW}% LOW / {alarms.e4_priority_mix.percentages.MEDIUM}% MED /{" "}
              {alarms.e4_priority_mix.percentages.HIGH}% HIGH (
              {alarms.e4_priority_mix.passed ? "E4 PASS" : "E4 CHECK"})
            </p>
            <table className="data-table">
              <thead>
                <tr>
                  <th>Alarm ID</th>
                  <th>Tag</th>
                  <th>Priority</th>
                  <th>State</th>
                  <th>Setpoint</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {alarms.active_alarms.map((alm) => (
                  <tr key={alm.alarm_id}>
                    <td>
                      <code>{alm.alarm_id}</code>
                    </td>
                    <td>{alm.tag_id}</td>
                    <td>{alm.priority}</td>
                    <td>{alm.state}</td>
                    <td>
                      {alm.direction} {alm.setpoint}
                    </td>
                    <td>
                      <button
                        type="button"
                        className="btn-secondary"
                        disabled={busyAlarm === alm.alarm_id}
                        onClick={() => void runAlarmAction(alm.alarm_id, (t) => acknowledgeTelemetryAlarm(t, alm.alarm_id))}
                      >
                        Ack
                      </button>{" "}
                      <button
                        type="button"
                        className="btn-secondary"
                        disabled={busyAlarm === alm.alarm_id}
                        onClick={() =>
                          void runAlarmAction(alm.alarm_id, (t) =>
                            shelveTelemetryAlarm(t, alm.alarm_id, 1800, "OPERATOR_CONSOLE_SHELVE"),
                          )
                        }
                      >
                        Shelve 30m
                      </button>
                    </td>
                  </tr>
                ))}
                {alarms.active_alarms.length === 0 && (
                  <tr>
                    <td colSpan={6} className="muted">
                      No active alarms.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>

            {alarms.shelved_alarms.length > 0 && (
              <>
                <h4>Shelved Alarms</h4>
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Alarm ID</th>
                      <th>Tag</th>
                      <th>Operator</th>
                      <th>Reason</th>
                      <th>Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {alarms.shelved_alarms.map((sh) => (
                      <tr key={sh.alarm_id}>
                        <td>
                          <code>{sh.alarm_id}</code>
                        </td>
                        <td>{sh.tag_id}</td>
                        <td>{sh.operator_id}</td>
                        <td>{sh.reason}</td>
                        <td>
                          <button
                            type="button"
                            className="btn-secondary"
                            disabled={busyAlarm === sh.alarm_id}
                            onClick={() =>
                              void runAlarmAction(sh.alarm_id, (t) => unshelveTelemetryAlarm(t, sh.alarm_id))
                            }
                          >
                            Unshelve
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </>
            )}
          </>
        )}
      </section>

      <section className="panel">
        <h3>Isolated IEC 61511 SIS 2oo3 Status (Read-Only)</h3>
        {sis && (
          <>
            <p className="muted small-meta">
              Provenance: {sis.provenance_class} · Policy: <code>{sis.isolation_policy}</code> · Degraded voting:{" "}
              <code>{sis.degraded_voting_policy}</code>
            </p>
            <table className="data-table">
              <thead>
                <tr>
                  <th>SIF ID</th>
                  <th>Unit</th>
                  <th>Voting</th>
                  <th>Trip Setpoint</th>
                  <th>Final Element</th>
                  <th>Command</th>
                  <th>State</th>
                </tr>
              </thead>
              <tbody>
                {sis.functions.map((fn) => (
                  <tr key={fn.sif_id}>
                    <td>
                      <code>{fn.sif_id}</code>
                    </td>
                    <td>{fn.unit_id}</td>
                    <td>{fn.voting}</td>
                    <td>
                      {fn.direction} {fn.trip_setpoint} {fn.unit}
                    </td>
                    <td>{fn.final_element}</td>
                    <td>{fn.final_element_command}</td>
                    <td>{fn.state}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        )}
      </section>

      <section className="panel">
        <h3>World-Model Validation Summary (Observable Golden Evidence)</h3>
        {validation && (
          <>
            <p className="muted small-meta">Provenance: {validation.provenance_class}</p>
            <div className="kpi-strip">
              <div className="metric-card">
                <div className="metric-title">WM-1 Level E</div>
                <div className="metric-value">{wm1StatusLabel}</div>
                <div className="muted small-meta">
                  E1 Imbalance {String(validation.wm1_level_e.e1_median_daily_imbalance_pct ?? "n/a")}% · PO-14:{" "}
                  {String(validation.wm1_level_e.po14_sis_passed ?? "n/a")}
                </div>
              </div>
              <div className="metric-card">
                <div className="metric-title">WM-2 Dynamic FCC</div>
                <div className="metric-value">
                  {validation.wm2_dynamic_fcc.available
                    ? String(validation.wm2_dynamic_fcc.wm2_gate_status ?? "AVAILABLE")
                    : "UNAVAILABLE"}
                </div>
                <div className="muted small-meta">
                  CI A-C: {String(validation.wm2_dynamic_fcc.ci_levels_ac_passed ?? "n/a")} · D3 GB:{" "}
                  {String(validation.wm2_dynamic_fcc.d3_median_gb_auc ?? "n/a")}
                </div>
              </div>
            </div>
          </>
        )}
      </section>
    </div>
  );
}
