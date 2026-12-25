// Adapter ports for the prototype.
//
// PrototypeApp.tsx reads data only through these four interfaces. Each port maps
// to one World Model v2 ticket, so the mock can be replaced one port at a time:
//
//   WorldContractPort    WM2-01 (#264)  canonical superset schema, clocks, context binding
//   ServingGraphPort     WM2-08 (#271)  Relate v1.4.0 serving graph projection
//   ObservableBundlePort WM2-09a (#272) WorldExportBundle v2 observable slices
//   LiveBranchPort       WM2-10 (#273)  live Branch chain, write-back and approvals
//
// Do not bind a live endpoint to a port before its ticket lands.
//
// A port takes the ContextBinding the server handed out. The server reads only the actor id, the
// branch id and the requested cutoff from it and binds again on every call, so a binding that a
// caller changed gains nothing. bindContext rejects with ContextUnresolvedError for an actor,
// branch or site the server does not know.

import type {
  AdmittedRecord,
  BranchComparison,
  ContextBinding,
  ContextRequest,
  DecisionOutcome,
  Lookup,
  Snapshot,
} from "./contracts";
import type { WorldFixture } from "./fixtures/buildWorldFixture";
import worldJson from "./fixtures/world.synthetic.json";
import { buildGraphProjection, type GraphProjection } from "./graph";
import {
  bindContext,
  buildSnapshot,
  compareBranches,
  createMockState,
  decideCrosswalk,
  decideProposal,
  resolveRecord,
  type MockState,
} from "./mockServer";

export interface WorldContractPort {
  /** The server binds site, branch, role and cutoff. The request is only a request. */
  bindContext(request: ContextRequest): Promise<ContextBinding>;
}

export interface ServingGraphPort {
  /** A graph projection already filtered for the bound context. */
  graphProjection(context: ContextBinding): Promise<GraphProjection>;
}

export interface ObservableBundlePort {
  /** Every observable record the bound context may read, with the chain and question status. */
  snapshot(context: ContextBinding): Promise<Snapshot>;
  record(context: ContextBinding, recordId: string): Promise<Lookup<AdmittedRecord>>;
}

export interface LiveBranchPort {
  compareBranches(context: ContextBinding, otherBranchId: string): Promise<Lookup<BranchComparison>>;
  decideProposal(context: ContextBinding, proposalId: string, decision: "APPROVED" | "DENIED"): Promise<DecisionOutcome>;
  decideCrosswalk(context: ContextBinding, assertionId: string, decision: "ACCEPTED" | "REJECTED"): Promise<DecisionOutcome>;
}

export interface Adapters {
  world: WorldContractPort;
  graph: ServingGraphPort;
  bundle: ObservableBundlePort;
  live: LiveBranchPort;
}

const SYNTHETIC_WORLD = worldJson as unknown as WorldFixture;

/** Adapters backed by the SYNTHETIC fixture and the mock server rules. */
export function createMockAdapters(world: WorldFixture = SYNTHETIC_WORLD, state: MockState = createMockState()): Adapters {
  return {
    world: {
      bindContext: async (request) => bindContext(world, request),
    },
    graph: {
      graphProjection: async (context) => buildGraphProjection(buildSnapshot(world, state, context)),
    },
    bundle: {
      snapshot: async (context) => buildSnapshot(world, state, context),
      record: async (context, recordId) => resolveRecord(buildSnapshot(world, state, context), recordId),
    },
    live: {
      compareBranches: async (context, otherBranchId) => compareBranches(world, state, context, otherBranchId),
      decideProposal: async (context, proposalId, decision) => decideProposal(world, state, context, proposalId, decision),
      decideCrosswalk: async (context, assertionId, decision) => decideCrosswalk(world, state, context, assertionId, decision),
    },
  };
}
