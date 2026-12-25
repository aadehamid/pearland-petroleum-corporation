// An independent statement of the admission rule, for the leak tests.
//
// This file imports nothing from mockServer.ts. It works from the fixture and from the rule
// text in the design brief and ADR-0093, so a wrong server cannot agree with it by sharing code:
//
//   A record is admitted for a reader when all of these hold.
//   1. It is not in the r25_holdout split.
//   2. It is on the bound branch, or on an ancestor branch and ingested at or before the fork.
//   3. clocks.ingested_at_utc is at or before the bound cutoff. The bound cutoff is the requested
//      cutoff, lowered to the branch head when the request is later.
//   4. The reader's role holds an active ALLOW Access Grant for the record's scope and no active
//      DENY. A grant is active at the cutoff when it was recorded at or before the cutoff, its
//      valid_from is at or before the cutoff, the cutoff is before its valid_until (half-open),
//      and the cutoff is before its revocation.
//
// Canonical UTC Z strings have a fixed width, so plain string order is time order here.

import { formatNumber, formatUsd, formatUtcZ, isUtcZ } from "../clock";
import type { Envelope } from "../contracts";
import type { WorldFixture } from "../fixtures/buildWorldFixture";

export interface Ctx {
  actor: string;
  branch: string;
  cutoff: string;
}

export function oracleCutoff(world: WorldFixture, ctx: Ctx): string {
  const head = world.branches.find((b) => b.branch_id === ctx.branch)!.head_utc;
  return ctx.cutoff > head ? head : ctx.cutoff;
}

function grantAllows(world: WorldFixture, role: string, scope: string, cutoff: string): boolean {
  let allow = false;
  for (const g of world.grants) {
    if (g.role !== role || g.scope !== scope) continue;
    const active =
      g.recorded_at_utc <= cutoff &&
      g.valid_from_utc <= cutoff &&
      (g.valid_until_utc === null || cutoff < g.valid_until_utc) &&
      (g.revoked_at_utc === null || cutoff < g.revoked_at_utc);
    if (!active) continue;
    if (g.effect === "DENY") return false;
    allow = true;
  }
  return allow;
}

/** Branch id to the latest ingestion instant the bound branch inherits from it. Null means no limit. */
function inheritance(world: WorldFixture, branchId: string): Map<string, string | null> {
  const out = new Map<string, string | null>([[branchId, null]]);
  let current = world.branches.find((b) => b.branch_id === branchId)!;
  let limit = null as string | null;
  while (current.parent_branch_id !== null && current.fork_at_utc !== null && !out.has(current.parent_branch_id)) {
    limit = limit === null || current.fork_at_utc < limit ? current.fork_at_utc : limit;
    out.set(current.parent_branch_id, limit);
    current = world.branches.find((b) => b.branch_id === current.parent_branch_id)!;
  }
  return out;
}

/** The records of `pool` the reader is admitted to. `pool` defaults to the fixture's records. */
export function oracleAdmitted(world: WorldFixture, ctx: Ctx, pool: Envelope[] = world.records): Envelope[] {
  const role = world.personas.find((p) => p.actor_id === ctx.actor)!.role;
  const cutoff = oracleCutoff(world, ctx);
  const inherits = inheritance(world, ctx.branch);
  return pool.filter((r) => {
    if (r.split === "r25_holdout") return false;
    if (!inherits.has(r.branch_id)) return false;
    const limit = inherits.get(r.branch_id)!;
    if (limit !== null && r.clocks.ingested_at_utc > limit) return false;
    if (r.clocks.ingested_at_utc > cutoff) return false;
    return grantAllows(world, role, r.grant_scope, cutoff);
  });
}

export function oracleIds(world: WorldFixture, ctx: Ctx, pool: Envelope[] = world.records): string[] {
  return oracleAdmitted(world, ctx, pool).map((r) => r.record_id).sort();
}

// ---------------------------------------------------------------------------------------------
// Tokens. A token is a value that identifies a record's content: a string of 4 or more
// characters, an identifier, or a number with 3 or more significant digits in each form the
// screens print.
// ---------------------------------------------------------------------------------------------

export type TokenKind = "text" | "id" | "number";
export interface Token {
  kind: TokenKind;
  value: string;
}

function isQuoted(value: unknown): value is { basis: string[] } {
  return value !== null && typeof value === "object" && !Array.isArray(value) && Array.isArray((value as { basis?: unknown }).basis);
}

/** Every string and number under `value`. With `ownOnly`, quoted facts (objects with `basis`) are skipped. */
export function leaves(value: unknown, ownOnly: boolean, out: Array<string | number> = []): Array<string | number> {
  if (typeof value === "string" || typeof value === "number") out.push(value);
  else if (Array.isArray(value)) value.forEach((v) => leaves(v, ownOnly, out));
  else if (value !== null && typeof value === "object") {
    if (ownOnly && isQuoted(value)) return out;
    Object.values(value).forEach((v) => leaves(v, ownOnly, out));
  }
  return out;
}

export function significantDigits(n: number | string): number {
  // "95.00" and 95 are one value with two significant digits.
  const digits = String(Number(String(n).replace(/,/g, ""))).replace("-", "");
  const [whole, fraction = ""] = digits.split(".");
  const joined = fraction ? (whole + fraction).replace(/^0+/, "") : whole.replace(/^0+/, "").replace(/0+$/, "");
  return joined.length;
}

/** Each form the screens print a number in. */
export function numberForms(n: number): string[] {
  const forms = new Set([String(n), formatNumber(n, 0), formatNumber(n, 2), formatUsd(n, 0), formatUsd(n, 2)]);
  if (!Number.isInteger(n)) {
    forms.delete(formatNumber(n, 0));
    forms.delete(formatUsd(n, 0));
  }
  return [...forms];
}

const ID_LIKE = /[A-Z][A-Z0-9]*(?:[-_.][A-Za-z0-9]+)+/g;
// A quantity inside prose: digits with a thousands separator or a decimal point.
const QUANTITY = /\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d+/g;

/** isUtcZ as a plain test, so a string that fails it is still a string to the compiler. */
const isCanonical = (text: string): boolean => isUtcZ(text);

export function tokensOf(values: Array<string | number>): Token[] {
  const out: Token[] = [];
  for (const v of values) {
    if (typeof v === "number") {
      if (significantDigits(v) >= 3) for (const form of numberForms(v)) out.push({ kind: "number", value: form });
      continue;
    }
    if (isCanonical(v)) {
      out.push({ kind: "text", value: v }, { kind: "text", value: formatUtcZ(v) });
      continue;
    }
    if (v.length >= 4) out.push({ kind: "text", value: v });
    for (const id of v.match(ID_LIKE) ?? []) if (id.length >= 4) out.push({ kind: "id", value: id });
    for (const q of v.match(QUANTITY) ?? []) if (significantDigits(q) >= 3) out.push({ kind: "number", value: q });
  }
  return out;
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

export function escapeHtml(text: string): string {
  return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#x27;");
}

/** True when the token occurs in `haystack`, raw, as HTML text or as JSON text. */
export function occurs(haystack: string, token: Token): boolean {
  const variants = new Set([token.value, escapeHtml(token.value), JSON.stringify(token.value).slice(1, -1)]);
  for (const variant of variants) {
    if (!haystack.includes(variant)) continue;
    if (token.kind === "text") return true;
    const pattern = token.kind === "id"
      ? new RegExp(`(?<![A-Za-z0-9_.-])${escapeRegExp(variant)}(?![A-Za-z0-9_-])`)
      : new RegExp(`(?<![\\d.,])${escapeRegExp(variant)}(?!\\d|[.,]\\d)`);
    if (pattern.test(haystack)) return true;
  }
  return false;
}

/** Everything a record states: its id and every payload leaf, quoted facts included. */
export function recordTokens(record: Envelope): Token[] {
  return [{ kind: "id", value: record.record_id }, ...tokensOf(leaves(record.payload, false))];
}

/**
 * What an admitted record states in its own terms, as text to search: its id, its envelope
 * (source system and clocks) and its own payload fields. Quoted facts are left out.
 */
export function ownText(records: Envelope[]): string {
  const parts: string[] = [];
  for (const r of records) {
    parts.push(r.record_id, r.source_system);
    for (const at of Object.values(r.clocks)) if (typeof at === "string") parts.push(at, formatUtcZ(at));
    for (const leaf of leaves(r.payload, true)) {
      if (typeof leaf === "number") parts.push(...numberForms(leaf));
      else parts.push(leaf, ...(isUtcZ(leaf) ? [formatUtcZ(leaf)] : []));
    }
  }
  return parts.join("\n");
}

export interface SharedValue {
  value: string;
  reason: string;
}

/**
 * The tokens that must not reach a reader: tokens of the hidden records, minus tokens found in the
 * own (non-quoted) fields of admitted records, minus the listed shared values. Nothing else is removed.
 */
export function forbiddenTokens(hidden: Envelope[], admitted: Envelope[], shared: SharedValue[]): Token[] {
  const own = ownText(admitted);
  const sharedValues = new Set(shared.map((s) => s.value));
  const seen = new Set<string>();
  const out: Token[] = [];
  for (const token of hidden.flatMap(recordTokens)) {
    const key = `${token.kind}:${token.value}`;
    if (seen.has(key)) continue;
    seen.add(key);
    if (sharedValues.has(token.value) || occurs(own, token)) continue;
    out.push(token);
  }
  return out;
}

export function leaksIn(haystack: string, forbidden: Token[]): string[] {
  return forbidden.filter((t) => occurs(haystack, t)).map((t) => t.value);
}
