import init, { RelateDb } from "@relate/relate-wasm";
import wasmUrl from "@relate/relate-wasm/relate_bg.wasm?url";
import {
  executeReadOnlyQuery,
  hydrateRelateDb,
  MutatingExecutionBlockedError,
  type RelateWireResult,
} from "../lib/relateEngine";
import type { GraphPackage } from "../types/api";

type WorkerRequest =
  | { id: number; type: "HYDRATE"; pkg: GraphPackage }
  | { id: number; type: "QUERY"; cypher: string; params?: Record<string, unknown> | null };

type WorkerResponse =
  | { id: number; ok: true; kind: "HYDRATED"; nodeCount: number; edgeCount: number; sha256: string }
  | { id: number; ok: true; kind: "QUERY_RESULT"; result: RelateWireResult }
  | { id: number; ok: false; error: string; needsRehydrate?: boolean };

let initPromise: Promise<void> | null = null;
let dbInstance: RelateDb | null = null;
let hydratedSha256: string | null = null;

async function ensureDb(): Promise<RelateDb> {
  if (!initPromise) {
    initPromise = init({ module_or_path: wasmUrl })
      .then(() => undefined)
      .catch((err) => {
        // Clear failed promise so subsequent calls can retry initialization
        initPromise = null;
        throw err;
      });
  }
  await initPromise;
  if (!dbInstance) {
    dbInstance = new RelateDb();
  }
  return dbInstance;
}

self.onmessage = async (event: MessageEvent<WorkerRequest>) => {
  const msg = event.data;
  try {
    const db = await ensureDb();
    if (msg.type === "HYDRATE") {
      hydratedSha256 = null;
      hydrateRelateDb(db, msg.pkg);
      hydratedSha256 = msg.pkg.package_sha256;
      const reply: WorkerResponse = {
        id: msg.id,
        ok: true,
        kind: "HYDRATED",
        nodeCount: msg.pkg.nodes.length,
        edgeCount: msg.pkg.edges.length,
        sha256: msg.pkg.package_sha256,
      };
      self.postMessage(reply);
      return;
    }
    if (msg.type === "QUERY") {
      if (hydratedSha256 === null) {
        const reply: WorkerResponse = {
          id: msg.id,
          ok: false,
          needsRehydrate: true,
          error: "Relate WASM graph is not hydrated; rehydrating server-filtered package",
        };
        self.postMessage(reply);
        return;
      }
      const result = executeReadOnlyQuery(db, msg.cypher, msg.params);
      const reply: WorkerResponse = {
        id: msg.id,
        ok: true,
        kind: "QUERY_RESULT",
        result,
      };
      self.postMessage(reply);
    }
  } catch (err) {
    const needsRehydrate = err instanceof MutatingExecutionBlockedError;
    if (needsRehydrate) {
      hydratedSha256 = null;
    }
    const reply: WorkerResponse = {
      id: msg.id,
      ok: false,
      needsRehydrate,
      error: err instanceof Error ? err.message : String(err),
    };
    self.postMessage(reply);
  }
};
