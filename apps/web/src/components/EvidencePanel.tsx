import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, fetchEvidenceList, fetchEvidencePreview } from "../client/api";
import type { EvidenceListResponse, EvidencePreviewResponse } from "../types/api";
import { PlotlyChart } from "./PlotlyChart";

interface EvidencePanelProps {
  token: string;
  cutoffUtc: string;
  readerRole: string;
  clamped: boolean;
  onUnauthorized: () => void;
}

const PAGE_SIZE = 50;

export function EvidencePanel({ token, cutoffUtc, readerRole, clamped, onUnauthorized }: EvidencePanelProps) {
  const [scenarioId, setScenarioId] = useState<string>("ALL");
  const [fileFormat, setFileFormat] = useState<string>("ALL");
  const [searchQuery, setSearchQuery] = useState<string>("");
  const [pageIndex, setPageIndex] = useState<number>(0);

  const [listData, setListData] = useState<EvidenceListResponse | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [preview, setPreview] = useState<EvidencePreviewResponse | null>(null);
  const [loadingList, setLoadingList] = useState<boolean>(false);
  const [loadingPreview, setLoadingPreview] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const listGenRef = useRef(0);
  const previewGenRef = useRef(0);

  const loadList = useCallback(async () => {
    const gen = ++listGenRef.current;
    setLoadingList(true);
    setError(null);
    try {
      const res = await fetchEvidenceList(token, {
        cutoffUtc,
        scenarioId,
        fileFormat,
        query: searchQuery,
      });
      if (gen !== listGenRef.current) return;
      if (res.effective_cutoff_utc !== cutoffUtc || res.reader_role !== readerRole) {
        throw new Error("Evidence scope mismatch");
      }
      setListData(res);
      setPageIndex(0);
      setSelectedId((prev) => {
        if (prev && res.items.some((item) => item.artifact_id === prev)) {
          return prev;
        }
        return res.items[0]?.artifact_id ?? null;
      });
    } catch (err) {
      if (gen !== listGenRef.current) return;
      if (err instanceof ApiError && err.status === 401) {
        onUnauthorized();
        return;
      }
      setListData(null);
      setSelectedId(null);
      setPreview(null);
      setError("Evidence is unavailable at this cutoff.");
    } finally {
      if (gen === listGenRef.current) {
        setLoadingList(false);
      }
    }
  }, [token, cutoffUtc, readerRole, scenarioId, fileFormat, searchQuery, onUnauthorized]);

  useEffect(() => {
    void loadList();
    return () => { listGenRef.current++; };
  }, [loadList]);

  useEffect(() => {
    setPreview(null);
    if (!selectedId) {
      setLoadingPreview(false);
      return;
    }
    const gen = ++previewGenRef.current;
    setLoadingPreview(true);
    void fetchEvidencePreview(token, selectedId, cutoffUtc)
      .then((res) => {
        if (gen !== previewGenRef.current) return;
        if (res.effective_cutoff_utc !== cutoffUtc || res.reader_role !== readerRole || res.artifact_id !== selectedId) {
          throw new Error("Preview scope mismatch");
        }
        setPreview(res);
      })
      .catch((err) => {
        if (gen !== previewGenRef.current) return;
        if (err instanceof ApiError && err.status === 401) {
          onUnauthorized();
          return;
        }
        setPreview(null);
        setError("Preview is unavailable at this cutoff.");
      })
      .finally(() => {
        if (gen === previewGenRef.current) {
          setLoadingPreview(false);
        }
      });
    return () => { previewGenRef.current++; };
  }, [token, selectedId, cutoffUtc, readerRole, onUnauthorized]);

  const plotlyData = useMemo(() => {
    if (!preview?.chart_spec) return [];
    return [
      {
        type: "bar",
        name: preview.chart_spec.series_name ?? preview.artifact_id,
        x: preview.chart_spec.x,
        y: preview.chart_spec.y,
        marker: { color: "#0f766e" },
      },
    ];
  }, [preview]);

  const plotlyLayout = useMemo(
    () => ({
      yaxis: { title: preview?.chart_spec?.y_title ?? "Value" },
      showlegend: false,
      margin: { t: 28, r: 16, b: 48, l: 64 },
    }),
    [preview],
  );

  const allItems = listData?.items ?? [];
  const totalPages = Math.max(1, Math.ceil(allItems.length / PAGE_SIZE));
  const safePageIndex = Math.min(pageIndex, totalPages - 1);
  const pageStart = safePageIndex * PAGE_SIZE;
  const pageItems = allItems.slice(pageStart, pageStart + PAGE_SIZE);
  const rangeLabel =
    allItems.length === 0
      ? "0 of 0"
      : `${pageStart + 1}-${Math.min(pageStart + PAGE_SIZE, allItems.length)} of ${allItems.length}`;

  return (
    <div className="stack-lg">
      <section className="panel">
        <div className="panel-header">
          <div>
            <h2>Observable Evidence &amp; Reports (PPC-018)</h2>
            <p className="muted">
              Only reports available to your role by the selected cutoff appear here.
              The server checks all five timestamps before listing a report.
              Historical reports keep the figures and labels used at issue. A reported opportunity needs an independent check.
            </p>
          </div>
          {listData?.hidden_leaks === 0 && <div className="badge badge-ok">0 HIDDEN LEAKS</div>}
        </div>

        <div className="metrics-grid">
          <div className="metric-card">
            <div className="metric-label">Effective Cutoff (UTC)</div>
            <div className="metric-value" style={{ fontSize: "1rem" }}>
              {listData?.effective_cutoff_utc ?? cutoffUtc}
            </div>
            <div className="metric-sub">
              {clamped || listData?.clamped_by_logical_clock ? (
                <span className="badge badge-warn">CLAMPED BY LOGICAL CLOCK</span>
              ) : (
                <span className="badge badge-ok">EXACT CUTOFF</span>
              )}
            </div>
          </div>

          <div className="metric-card">
            <div className="metric-label">Admitted Observable Artifacts</div>
            <div className="metric-value" data-testid="evidence-admitted-count">
              {listData?.admitted_count ?? "—"}
            </div>
            <div className="metric-sub">
              Showing {listData?.filtered_count ?? 0} matching filters
            </div>
          </div>

          <div className="metric-card">
            <div className="metric-label">Interactive Plotly Reports</div>
            <div className="metric-value">{listData?.plotly_report_count ?? 0}</div>
            <div className="metric-sub">Offline self-contained snapshots</div>
          </div>

          <div className="metric-card">
            <div className="metric-label">Server-Verified RBAC Role</div>
            <div className="metric-value" style={{ fontSize: "1rem" }}>
              {listData?.reader_role ?? "—"}
            </div>
            <div className="metric-sub">
              Hidden-tier rows: {listData?.hidden_tier_count ?? 0}
            </div>
          </div>
        </div>

        <div className="topbar-controls" style={{ marginTop: "1rem", flexWrap: "wrap" }}>
          <label className="control-group">
            <span>Scenario</span>
            <select
              aria-label="Evidence Scenario Filter"
              value={scenarioId}
              onChange={(e) => setScenarioId(e.target.value)}
            >
              <option value="ALL">All scenarios</option>
              {(listData?.available_scenarios ?? []).map((scn) => (
                <option key={scn} value={scn}>
                  {scn} ({listData?.scenario_counts[scn] ?? 0})
                </option>
              ))}
            </select>
          </label>

          <label className="control-group">
            <span>Format</span>
            <select
              aria-label="Evidence Format Filter"
              value={fileFormat}
              onChange={(e) => setFileFormat(e.target.value)}
            >
              <option value="ALL">All 12 native formats</option>
              {(listData?.available_formats ?? []).map((fmt) => (
                <option key={fmt} value={fmt}>
                  {fmt} ({listData?.format_counts[fmt] ?? 0})
                </option>
              ))}
            </select>
          </label>

          <label className="control-group">
            <span>Search</span>
            <input
              type="text"
              aria-label="Search evidence artifacts"
              placeholder="ID, title, family..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
            />
          </label>

          <button
            type="button"
            className="btn-ghost"
            onClick={() => setFileFormat(fileFormat === "plotly_html" ? "ALL" : "plotly_html")}
          >
            {fileFormat === "plotly_html" ? "Show All Formats" : "Plotly Reports Only"}
          </button>
        </div>

        {error && <div className="alert-error" style={{ marginTop: "0.75rem" }}>{error}</div>}
      </section>

      <section className="explorer-grid">
        <div className="panel" style={{ maxHeight: "680px", overflowY: "auto" }}>
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              flexWrap: "wrap",
              gap: "0.5rem",
              marginBottom: "0.5rem",
            }}
          >
            <h3 style={{ margin: 0 }}>
              Admitted Artifacts (<span data-testid="evidence-page-range">Showing {rangeLabel}</span>)
              {loadingList ? " · Loading..." : ""}
            </h3>
            {allItems.length > PAGE_SIZE && (
              <div style={{ display: "flex", gap: "0.4rem", alignItems: "center" }}>
                <button
                  type="button"
                  className="btn-ghost"
                  disabled={safePageIndex === 0}
                  onClick={() => setPageIndex((p) => Math.max(0, p - 1))}
                >
                  Previous Page
                </button>
                <span className="muted" style={{ fontSize: "0.85rem" }}>
                  Page {safePageIndex + 1} / {totalPages}
                </span>
                <button
                  type="button"
                  className="btn-ghost"
                  disabled={safePageIndex >= totalPages - 1}
                  onClick={() => setPageIndex((p) => Math.min(totalPages - 1, p + 1))}
                >
                  Next Page
                </button>
              </div>
            )}
          </div>
          {listData && allItems.length === 0 ? (
            <p className="muted">No observable artifacts admitted for this cutoff and filter.</p>
          ) : (
            <table className="data-table">
              <thead>
                <tr>
                  <th>ID &amp; Title</th>
                  <th>Format</th>
                  <th>Family</th>
                  <th>Ingested (UTC)</th>
                </tr>
              </thead>
              <tbody>
                {pageItems.map((item) => (
                  <tr
                    key={item.artifact_id}
                    onClick={() => setSelectedId(item.artifact_id)}
                    style={{
                      cursor: "pointer",
                      background:
                        selectedId === item.artifact_id ? "rgba(15, 118, 110, 0.12)" : undefined,
                    }}
                  >
                    <td>
                      <strong>{item.artifact_id}</strong>
                      <div className="muted" style={{ fontSize: "0.82rem" }}>
                        {item.title}
                      </div>
                    </td>
                    <td>
                      <code>{item.file_format}</code>
                    </td>
                    <td>
                      {item.artifact_family}
                      {item.sensitivity === "EXECUTIVE_COMMERCIAL" && (
                        <div className="badge badge-warn" style={{ marginTop: "2px" }}>
                          EXEC/COMMERCIAL
                        </div>
                      )}
                    </td>
                    <td>
                      <code>{item.timestamps.ingested_at}</code>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>

        <div className="panel" data-testid="evidence-preview-panel">
          <h3>Artifact Preview{loadingPreview ? " · Loading..." : ""}</h3>
          {!preview ? (
            <p className="muted">Select an admitted artifact to inspect its provenance and preview.</p>
          ) : (
            <div className="stack-lg">
              <div>
                <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap", alignItems: "center" }}>
                  <strong>{preview.artifact_id}</strong>
                  <span className="badge badge-ok">{preview.file_format}</span>
                  <span className="badge">{preview.artifact_family}</span>
                  <span className="badge">{preview.value_provenance_classes.join(" / ")}</span>
                  <span className="badge">{preview.sensitivity}</span>
                </div>
                <h4 style={{ margin: "0.5rem 0 0.25rem" }}>{preview.title}</h4>
                <div className="muted" style={{ fontSize: "0.85rem" }}>
                  Author: {preview.author_name} ({preview.author_role}, {preview.author_dept}) ·
                  Locator: <code>{preview.locator_kind}</code>
                </div>
                <div className="muted" style={{ fontSize: "0.8rem", wordBreak: "break-all" }}>
                  URI: <code>{preview.r2_uri}</code>
                </div>
                <div className="muted" style={{ fontSize: "0.8rem" }}>
                  Authored <code>{preview.timestamps.authored_at}</code> · Delivered{" "}
                  <code>{preview.timestamps.delivered_at}</code> · Ingested{" "}
                  <code>{preview.timestamps.ingested_at}</code>
                </div>
              </div>

              {preview.chart_spec && (
                <div>
                  <h4>{preview.chart_spec.chart_title}</h4>
                  <PlotlyChart
                    ariaLabel={preview.chart_spec.chart_title}
                    data={plotlyData}
                    layout={plotlyLayout}
                    height={280}
                  />
                </div>
              )}

              <div>
                <h4>Sandboxed Offline HTML Preview</h4>
                <iframe
                  title={`Sandboxed preview of ${preview.artifact_id}`}
                  sandbox=""
                  srcDoc={preview.sandbox_html}
                  style={{
                    width: "100%",
                    height: "280px",
                    border: "1px solid #cbd5e1",
                    borderRadius: "6px",
                    background: "#ffffff",
                  }}
                />
              </div>

              {preview.table_rows.length > 0 && (
                <div>
                  <h4>Structured Excerpt Rows ({preview.table_rows.length})</h4>
                  <div style={{ overflowX: "auto" }}>
                    <table className="data-table">
                      <thead>
                        <tr>
                          {Object.keys(preview.table_rows[0]).map((col) => (
                            <th key={col}>{col}</th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {preview.table_rows.slice(0, 10).map((row, idx) => (
                          <tr key={idx}>
                            {Object.keys(preview.table_rows[0]).map((col) => (
                              <td key={col}>{String(row[col] ?? "")}</td>
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
