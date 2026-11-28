import init, { RelateDb } from "@relate/relate-wasm";
import wasmUrl from "@relate/relate-wasm/relate_bg.wasm?url";
import {
  createRelateWorkerHandler,
  type RelateWorkerRequest,
} from "../lib/relateEngine";

let initPromise: Promise<void> | null = null;
let dbInstance: RelateDb | null = null;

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

const handleMessage = createRelateWorkerHandler(ensureDb);

self.onmessage = async (event: MessageEvent<RelateWorkerRequest>) => {
  const reply = await handleMessage(event.data);
  self.postMessage(reply);
};
