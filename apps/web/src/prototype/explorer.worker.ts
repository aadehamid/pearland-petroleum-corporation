// Web Worker that runs @relate/relate-wasm for the prototype explorer.
// It reuses the read-only guards from the production explorer engine.

import init, { RelateDb } from "@relate/relate-wasm";
import wasmUrl from "@relate/relate-wasm/relate_bg.wasm?url";
import { executeReadOnlyQuery, type RelateWireResult } from "../lib/relateEngine";

export type ExplorerRequest =
  | { id: number; type: "HYDRATE"; statements: string[] }
  | { id: number; type: "QUERY"; cypher: string };

export type ExplorerResponse =
  | { id: number; ok: true; kind: "HYDRATED"; statements: number }
  | { id: number; ok: true; kind: "RESULT"; result: RelateWireResult }
  | { id: number; ok: false; error: string };

let ready: Promise<RelateDb> | null = null;
let hydrated = false;

function db(): Promise<RelateDb> {
  if (!ready) {
    ready = init({ module_or_path: wasmUrl }).then(() => new RelateDb());
    ready.catch(() => {
      ready = null;
    });
  }
  return ready;
}

async function handle(msg: ExplorerRequest): Promise<ExplorerResponse> {
  try {
    const relate = await db();
    if (msg.type === "HYDRATE") {
      hydrated = false;
      relate.reset();
      if (msg.statements.length > 0) {
        for (const raw of relate.executeScript(msg.statements.map((s) => `${s};`).join("\n"), null)) {
          const parsed = JSON.parse(raw) as RelateWireResult;
          if (parsed.error) throw new Error(parsed.error);
        }
      }
      hydrated = true;
      return { id: msg.id, ok: true, kind: "HYDRATED", statements: msg.statements.length };
    }
    if (!hydrated) return { id: msg.id, ok: false, error: "The graph is not loaded yet." };
    return { id: msg.id, ok: true, kind: "RESULT", result: executeReadOnlyQuery(relate, msg.cypher, null) };
  } catch (err) {
    return { id: msg.id, ok: false, error: err instanceof Error ? err.message : String(err) };
  }
}

self.onmessage = async (event: MessageEvent<ExplorerRequest>) => {
  self.postMessage(await handle(event.data));
};
