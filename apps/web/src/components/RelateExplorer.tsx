import { useEffect, useMemo, useRef, useState } from "react";
import { PRESET_CYPHER_QUERIES, type RelateWireResult } from "../lib/relateEngine";
import type { GraphPackage } from "../types/api";

interface RelateExplorerProps {
  graphPackage: GraphPackage | null;
}

interface WorkerReply {
  id: number;
  ok: boolean;
  kind?: "HYDRATED" | "QUERY_RESULT";
  nodeCount?: number;
  edgeCount?: number;
  sha256?: string;
  result?: RelateWireResult;
  error?: string;
  needsRehydrate?: boolean;
}

interface PendingEntry {
  resolve: (msg: WorkerReply) => void;
  reject: (err: Error) => void;
  timer: ReturnType<typeof setTimeout>;
}

const WORKER_TIMEOUT_MS = 15_000;

export function RelateExplorer({ graphPackage }: RelateExplorerProps) {
  const workerRef = useRef<Worker | null>(null);
  const reqIdRef = useRef(0);
  const queryGenRef = useRef(0);
  const initialQueryDoneShaRef = useRef<string | null>(null);
  const pendingRef = useRef<Map<number, PendingEntry>>(new Map());

  const [workerStatus, setWorkerStatus] = useState<string>("Idle");
  const [hydratedSha, setHydratedSha] = useState<string | null>(null);
  const [hydrationError, setHydrationError] = useState<string | null>(null);
  const [rehydrateNonce, setRehydrateNonce] = useState<number>(0);
  const [cypher, setCypher] = useState<string>(PRESET_CYPHER_QUERIES[0].cypher);
  const [queryResult, setQueryResult] = useState<RelateWireResult | null>(null);
  const [queryError, setQueryError] = useState<string | null>(null);
  const [running, setRunning] = useState<boolean>(false);

  const rejectAllPending = (reason: string) => {
    for (const [id, entry] of pendingRef.current.entries()) {
      clearTimeout(entry.timer);
      entry.reject(new Error(reason));
      pendingRef.current.delete(id);
    }
  };

  const spawnWorker = () => {
    if (workerRef.current) {
      workerRef.current.terminate();
      workerRef.current = null;
    }
    const worker = new Worker(new URL("../workers/relate.worker.ts", import.meta.url), {
      type: "module",
    });
    worker.onmessage = (event: MessageEvent<WorkerReply>) => {
      const reply = event.data;
      const entry = pendingRef.current.get(reply.id);
      if (entry) {
        clearTimeout(entry.timer);
        pendingRef.current.delete(reply.id);
        entry.resolve(reply);
      }
    };
    worker.onerror = (event: ErrorEvent) => {
      const msg = event.message || "Relate WASM worker crashed";
      setWorkerStatus(`Worker error: ${msg}`);
      setHydratedSha(null);
      setQueryError(msg);
      setRunning(false);
      rejectAllPending(msg);
    };
    workerRef.current = worker;
    return worker;
  };

  useEffect(() => {
    spawnWorker();
    return () => {
      rejectAllPending("Explorer unmounted");
      workerRef.current?.terminate();
      workerRef.current = null;
    };
  }, []);

  const sendWorker = (
    payload: Record<string, unknown>,
    options: { autoRehydrateOnTimeout?: boolean } = {},
  ): Promise<WorkerReply> => {
    const { autoRehydrateOnTimeout = false } = options;
    return new Promise((resolve, reject) => {
      const worker = workerRef.current ?? spawnWorker();
      const id = ++reqIdRef.current;
      const timer = setTimeout(() => {
        if (pendingRef.current.has(id)) {
          pendingRef.current.delete(id);
          const timeoutMsg = autoRehydrateOnTimeout
            ? `Relate WASM query timed out after ${WORKER_TIMEOUT_MS / 1000}s; rehydrating worker`
            : `Relate WASM hydration timed out after ${WORKER_TIMEOUT_MS / 1000}s`;
          // Restart the worker after a timeout so runaway executions never wedge subsequent calls
          rejectAllPending(timeoutMsg);
          spawnWorker();
          setHydratedSha(null);
          setRunning(false);
          setQueryError(timeoutMsg);
          setQueryResult(null);
          if (autoRehydrateOnTimeout) {
            setWorkerStatus("Worker restarted after query timeout; rehydrating...");
            setRehydrateNonce((n) => n + 1);
          } else {
            setWorkerStatus(timeoutMsg);
            setHydrationError(timeoutMsg);
          }
          reject(new Error(timeoutMsg));
        }
      }, WORKER_TIMEOUT_MS);
      pendingRef.current.set(id, { resolve, reject, timer });
      worker.postMessage({ ...payload, id });
    });
  };

  useEffect(() => {
    if (!graphPackage) return;
    let cancelled = false;
    const needsInitialQuery = initialQueryDoneShaRef.current !== graphPackage.package_sha256;
    queryGenRef.current += 1;
    setRunning(false);
    setWorkerStatus("Hydrating server-filtered package in @relate/relate-wasm...");
    setHydratedSha(null);
    setHydrationError(null);
    if (needsInitialQuery) {
      setQueryError(null);
      setQueryResult(null);
    }
    void sendWorker({ type: "HYDRATE", pkg: graphPackage }, { autoRehydrateOnTimeout: false })
      .then(async (reply) => {
        if (cancelled) return;
        if (!reply.ok) {
          const msg = `Hydration rejected: ${reply.error ?? "unknown"}`;
          setWorkerStatus(msg);
          setHydrationError(msg);
          return;
        }
        setHydratedSha(graphPackage.package_sha256);
        setWorkerStatus(
          `Hydrated ${reply.nodeCount ?? 0} nodes and ${reply.edgeCount ?? 0} edges in browser WASM`,
        );
        if (needsInitialQuery) {
          const qReply = await sendWorker(
            { type: "QUERY", cypher: PRESET_CYPHER_QUERIES[0].cypher },
            { autoRehydrateOnTimeout: true },
          );
          if (cancelled) return;
          if (qReply.ok && qReply.result) {
            // Record completion only after the initial query applies so StrictMode remounts still populate results
            initialQueryDoneShaRef.current = graphPackage.package_sha256;
            setQueryResult(qReply.result);
          } else if (!qReply.ok) {
            setQueryError(qReply.error ?? "Initial query failed");
          }
        }
      })
      .catch((err) => {
        if (!cancelled) {
          const msg = err instanceof Error ? err.message : String(err);
          setWorkerStatus(msg);
          setHydrationError(msg);
          setQueryError(msg);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [graphPackage, rehydrateNonce]);

  const handleRunQuery = async (queryText: string) => {
    const gen = ++queryGenRef.current;
    setRunning(true);
    setQueryError(null);
    try {
      const reply = await sendWorker(
        { type: "QUERY", cypher: queryText },
        { autoRehydrateOnTimeout: true },
      );
      if (gen !== queryGenRef.current) return;
      if (!reply.ok) {
        setQueryError(reply.error ?? "Cypher query failed");
        setQueryResult(null);
        if (reply.needsRehydrate) {
          setHydratedSha(null);
          setWorkerStatus("Rehydrating clean server-filtered graph in browser WASM...");
          setRehydrateNonce((n) => n + 1);
        }
      } else if (reply.result?.error) {
        setQueryError(reply.result.error);
        setQueryResult(null);
      } else if (reply.result) {
        setQueryResult(reply.result);
      }
    } catch (err) {
      if (gen !== queryGenRef.current) return;
      setQueryError(err instanceof Error ? err.message : String(err));
      setQueryResult(null);
    } finally {
      if (gen === queryGenRef.current) {
        setRunning(false);
      }
    }
  };

  const nodeCoordMap = useMemo(() => {
    const map = new Map<string, { x: number; y: number }>();
    if (!graphPackage) return map;
    // Build columns from the authorized edges. No asset identifiers belong in the client.
    const pending = new Set(graphPackage.nodes.map((node) => node.id));
    let column = 0;
    while (pending.size) {
      const ready = [...pending].filter((id) =>
        !graphPackage.edges.some((edge) => edge.target === id && pending.has(edge.source)),
      );
      const group = ready.length ? ready : [...pending];
      group.forEach((id, index) => {
        map.set(id, { x: 80 + 150 * column, y: (210 * (index + 1)) / (group.length + 1) });
        pending.delete(id);
      });
      column++;
    }
    return map;
  }, [graphPackage]);

  if (!graphPackage) {
    return <p className="muted">Loading server-filtered Relate WASM graph package...</p>;
  }

  const handleRetryHydration = () => {
    spawnWorker();
    setHydrationError(null);
    setQueryError(null);
    setRehydrateNonce((n) => n + 1);
  };

  if (hydrationError) {
    return (
      <section className="panel">
        <h2>Interactive Enterprise Context Explorer (@relate/relate-wasm)</h2>
        <div className="alert-error">{hydrationError}</div>
        <button type="button" className="btn-secondary" onClick={handleRetryHydration}>
          Retry worker hydration
        </button>
      </section>
    );
  }

  const verifiedPackage = hydratedSha === graphPackage.package_sha256 ? graphPackage : null;

  return (
    <div className="explorer-grid">
      <section className="panel">
        <div className="panel-header">
          <div>
            <h2>Interactive Enterprise Context Explorer (@relate/relate-wasm)</h2>
            <p className="muted">
              Server-filtered before browser serialization. Role {graphPackage.reader_role} on branch{" "}
              <code>{graphPackage.branch_id}</code> at <code>{graphPackage.reader_cutoff_utc}</code>.
            </p>
          </div>
          <span className="badge badge-exposure">POTENTIAL_EXPOSURE</span>
        </div>

        <div className="svg-stage" role="region" aria-label="Authorized topology graph">
          <svg viewBox="0 0 940 210" className="topology-svg">
            <defs>
              <marker
                id="ppc-arrow"
                viewBox="0 0 10 10"
                refX="9"
                refY="5"
                markerWidth="6"
                markerHeight="6"
                orient="auto-start-reverse"
              >
                <path d="M 0 0 L 10 5 L 0 10 z" fill="#b45309" />
              </marker>
            </defs>
            {(verifiedPackage?.edges ?? []).map((e) => {
              const src = nodeCoordMap.get(e.source);
              const dst = nodeCoordMap.get(e.target);
              if (!src || !dst) return null;
              const mx = (src.x + dst.x) / 2;
              const my = (src.y + dst.y) / 2 - 8;
              return (
                <g key={`${e.source}-${e.type}-${e.target}`}>
                  <line
                    x1={src.x + 56}
                    y1={src.y}
                    x2={dst.x - 56}
                    y2={dst.y}
                    stroke="#b45309"
                    strokeWidth="2"
                    markerEnd="url(#ppc-arrow)"
                  />
                  <text x={mx} y={my} textAnchor="middle" className="svg-edge-label">
                    {e.type}
                  </text>
                </g>
              );
            })}
            {(verifiedPackage?.nodes ?? []).map((n) => {
              const pos = nodeCoordMap.get(n.id);
              if (!pos) return null;
              return (
                <g key={n.id} transform={`translate(${pos.x - 56}, ${pos.y - 26})`}>
                  <rect
                    width="112"
                    height="52"
                    rx="6"
                    fill="#fffbeb"
                    stroke="#d97706"
                    strokeWidth="1.5"
                  />
                  <text x="56" y="18" textAnchor="middle" className="svg-node-id">
                    {n.id}
                  </text>
                  <text x="56" y="33" textAnchor="middle" className="svg-node-label">
                    {n.label}
                  </text>
                  <text x="56" y="46" textAnchor="middle" className="svg-node-badge">
                    {n.badge}
                  </text>
                </g>
              );
            })}
          </svg>
        </div>

        <div className="cypher-box">
          <div className="preset-row">
            {PRESET_CYPHER_QUERIES.map((preset) => (
              <button
                key={preset.label}
                type="button"
                className="btn-secondary"
                disabled={running || !verifiedPackage}
                onClick={() => {
                  setCypher(preset.cypher);
                  void handleRunQuery(preset.cypher);
                }}
              >
                {preset.label}
              </button>
            ))}
          </div>
          <label htmlFor="cypher-input" className="field-label">
            Read-only openCypher query (runs inside browser Web Worker)
          </label>
          <textarea
            id="cypher-input"
            rows={3}
            value={cypher}
            onChange={(e) => setCypher(e.target.value)}
            className="code-textarea"
          />
          <div className="action-row">
            <button
              type="button"
              className="btn-primary"
              disabled={running || !verifiedPackage}
              onClick={() => void handleRunQuery(cypher)}
            >
              {running ? "Running..." : "Run Cypher in Relate WASM"}
            </button>
            {!verifiedPackage && workerStatus.startsWith("Worker error:") && (
              <button type="button" className="btn-secondary" onClick={handleRetryHydration}>
                Restart worker
              </button>
            )}
            <span className="muted status-inline">{workerStatus}</span>
          </div>

          {queryError && <div className="alert-error">{queryError}</div>}

          {queryResult && (
            <div className="table-wrap">
              <div className="muted small-meta">
                {queryResult.rows.length} row(s) returned in {queryResult.elapsed_ms.toFixed(2)} ms
              </div>
              <table className="data-table">
                <thead>
                  <tr>
                    {queryResult.columns.map((col) => (
                      <th key={col}>{col}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {queryResult.rows.map((row, idx) => (
                    <tr key={idx}>
                      {queryResult.columns.map((col) => (
                        <td key={col}>{String(row[col] ?? "")}</td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        <p className="muted small-meta">
          Package SHA-256 <code>{graphPackage.package_sha256.slice(0, 16)}</code>. Reachable from
          4B: <code>{graphPackage.reachable_from_4b.join(", ") || "none"}</code>.
        </p>
      </section>

      <aside className="panel">
        <div className="panel-header">
          <div>
            <h2>Quantified Model Results</h2>
            <p className="muted">
              Separated from graph exposure paths per ADR-0052 and PPC-UX-001.
            </p>
          </div>
          <span className="badge badge-model">MODEL_QUANTIFIED</span>
        </div>

        <div className="card-stack">
          {(verifiedPackage?.model_quantified_cards ?? []).map((card) => (
            <div key={card.card_id} className="metric-card">
              <div className="metric-top">
                <span className="metric-title">{card.kpi_name}</span>
                <span className="badge badge-model">{card.badge}</span>
              </div>
              <div className="metric-value">
                {card.value.toLocaleString(undefined, { maximumFractionDigits: 2 })}{" "}
                <span className="metric-unit">{card.unit}</span>
              </div>
              <div className="muted small-meta">
                Run <code>{card.model_run_id}</code> · {card.provenance_class}
              </div>
            </div>
          ))}
        </div>
      </aside>
    </div>
  );
}
