// UTC clock helpers for the prototype.
//
// Every comparison uses the strict UTC `Z` grammar from #257 and integer
// microseconds. Nothing here reads the browser clock or the browser time zone.
// The America/Chicago projection uses the daylight-saving transitions that
// #257 lists as verified, and returns null outside the modeled calendar.

import type { UtcZ } from "./contracts";

const UTC_Z_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})\.(\d{6})Z$/;

export class UtcGrammarError extends Error {
  constructor(value: string) {
    super(`Not a canonical UTC Z timestamp: ${JSON.stringify(value)}`);
    this.name = "UtcGrammarError";
  }
}

export function isUtcZ(value: unknown): value is UtcZ {
  if (typeof value !== "string") return false;
  try {
    parseUtcZ(value);
    return true;
  } catch {
    return false;
  }
}

/** Microseconds since the Unix epoch. Rejects offsets, naive times and impossible dates. */
export function parseUtcZ(value: string): bigint {
  const m = UTC_Z_RE.exec(value);
  if (!m) throw new UtcGrammarError(value);
  const [year, month, day, hour, minute, second, micros] = m.slice(1).map(Number);
  if (hour > 23 || minute > 59 || second > 59) throw new UtcGrammarError(value);
  const ms = Date.UTC(year, month - 1, day, hour, minute, second);
  const check = new Date(ms);
  if (
    check.getUTCFullYear() !== year ||
    check.getUTCMonth() !== month - 1 ||
    check.getUTCDate() !== day
  ) {
    throw new UtcGrammarError(value);
  }
  return BigInt(ms) * 1000n + BigInt(micros);
}

export function compareUtcZ(a: UtcZ, b: UtcZ): -1 | 0 | 1 {
  const left = parseUtcZ(a);
  const right = parseUtcZ(b);
  if (left < right) return -1;
  if (left > right) return 1;
  return 0;
}

/** The visibility rule from #257: a record is visible when it was ingested at or before the cutoff. */
export function isAtOrBefore(instant: UtcZ, cutoff: UtcZ): boolean {
  return compareUtcZ(instant, cutoff) <= 0;
}

function pad(n: number, width = 2): string {
  return String(n).padStart(width, "0");
}

function fromMicros(micros: bigint): UtcZ {
  const ms = Number(micros / 1000n);
  const rest = Number(micros % 1000n);
  const d = new Date(ms);
  const sub = d.getUTCMilliseconds() * 1000 + rest;
  return (
    `${pad(d.getUTCFullYear(), 4)}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}` +
    `T${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())}.${pad(sub, 6)}Z`
  );
}

export function addSeconds(instant: UtcZ, seconds: number): UtcZ {
  return fromMicros(parseUtcZ(instant) + BigInt(seconds) * 1_000_000n);
}

/** `2028-04-02 13:04:20Z`. Microseconds show only when they are not zero. */
export function formatUtcZ(instant: UtcZ): string {
  parseUtcZ(instant);
  const date = instant.slice(0, 10);
  const time = instant.slice(11, 19);
  const micros = instant.slice(20, 26);
  return micros === "000000" ? `${date} ${time}Z` : `${date} ${time}.${micros}Z`;
}

// Instants where America/Chicago changes offset, from the calendar in #257.
// Each entry gives the offset in minutes that applies from that instant.
const CHICAGO_TRANSITIONS: Array<{ at: bigint; offsetMinutes: number; fallBack: boolean }> = [
  { at: parseUtcZ("2025-03-09T08:00:00.000000Z"), offsetMinutes: -300, fallBack: false },
  { at: parseUtcZ("2025-11-02T07:00:00.000000Z"), offsetMinutes: -360, fallBack: true },
  { at: parseUtcZ("2026-03-08T08:00:00.000000Z"), offsetMinutes: -300, fallBack: false },
  { at: parseUtcZ("2026-11-01T07:00:00.000000Z"), offsetMinutes: -360, fallBack: true },
  { at: parseUtcZ("2027-03-14T08:00:00.000000Z"), offsetMinutes: -300, fallBack: false },
  { at: parseUtcZ("2027-11-07T07:00:00.000000Z"), offsetMinutes: -360, fallBack: true },
  { at: parseUtcZ("2028-03-12T08:00:00.000000Z"), offsetMinutes: -300, fallBack: false },
];

const CALENDAR_START = parseUtcZ("2025-07-01T05:00:00.000000Z");
const CALENDAR_END = parseUtcZ("2028-07-01T05:00:00.000000Z");
const HARVEY_START = parseUtcZ("2017-08-24T05:00:00.000000Z");
const HARVEY_END = parseUtcZ("2017-09-01T05:00:00.000000Z");
const ONE_HOUR = 3_600_000_000n;

export interface SiteProjection {
  /** `2028-04-02 08:04:20 -05:00` */
  text: string;
  offset: "-05:00" | "-06:00";
  /** 1 during the repeated local hour after a fall-back transition. */
  fold: 0 | 1;
}

/** The site-local reading of a UTC instant, or null when the instant is outside the modeled calendar. */
export function chicagoProjection(instant: UtcZ): SiteProjection | null {
  const micros = parseUtcZ(instant);
  let offsetMinutes: number | null = null;
  let fold: 0 | 1 = 0;
  if (micros >= HARVEY_START && micros < HARVEY_END) {
    offsetMinutes = -300;
  } else if (micros >= CALENDAR_START && micros < CALENDAR_END) {
    for (const transition of CHICAGO_TRANSITIONS) {
      if (micros >= transition.at) {
        offsetMinutes = transition.offsetMinutes;
        fold = transition.fallBack && micros < transition.at + ONE_HOUR ? 1 : 0;
      }
    }
  }
  if (offsetMinutes === null) return null;
  const local = fromMicros(micros + BigInt(offsetMinutes) * 60_000_000n);
  const offset = offsetMinutes === -300 ? "-05:00" : "-06:00";
  return { text: `${local.slice(0, 10)} ${local.slice(11, 19)} ${offset}`, offset, fold };
}

export interface LogicalRemaining {
  expired: boolean;
  text: string;
}

/** Time left before an expiry, measured on the branch's logical clock. */
export function logicalRemaining(expiresAt: UtcZ, logicalNow: UtcZ): LogicalRemaining {
  const diff = parseUtcZ(expiresAt) - parseUtcZ(logicalNow);
  if (diff <= 0n) return { expired: true, text: "expired" };
  const totalMinutes = Number(diff / 60_000_000n);
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  if (hours === 0 && minutes === 0) return { expired: false, text: "under 1 min" };
  return { expired: false, text: hours > 0 ? `${hours} h ${minutes} min` : `${minutes} min` };
}

/** Fixed en-US grouping. Avoids locale-dependent output. */
export function formatNumber(value: number, decimals = 0): string {
  const fixed = Math.abs(value).toFixed(decimals);
  const [whole, fraction] = fixed.split(".");
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const sign = value < 0 ? "-" : "";
  return fraction ? `${sign}${grouped}.${fraction}` : `${sign}${grouped}`;
}

export function formatUsd(value: number, decimals = 2): string {
  const sign = value < 0 ? "-" : "";
  return `${sign}$${formatNumber(Math.abs(value), decimals)}`;
}
