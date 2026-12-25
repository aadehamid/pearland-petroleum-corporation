import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { addSeconds, chicagoProjection, compareUtcZ, formatNumber, formatUsd, formatUtcZ, isAtOrBefore, isUtcZ, logicalRemaining, parseUtcZ, UtcGrammarError } from "../clock";
import { VIEWS } from "../ui";
import { between, HEAD, renderView, snap } from "./helpers";

/** Every time element of a page: its opening tag, its attributes and its text with inner markup removed. */
function timeElements(html: string): Array<{ tag: string; attributes: string; text: string | null }> {
  return [...html.matchAll(/<time\b([^>]*)>/g)].map((m) => {
    const from = m.index + m[0].length;
    const to = html.indexOf("</time>", from);
    return { tag: m[0], attributes: m[1], text: to < 0 ? null : html.slice(from, to).replace(/<[^>]*>/g, "") };
  });
}

/** What is wrong with the time elements of a page. Empty when each has a canonical UTC Z datetime and shows that instant. */
function timeElementFaults(html: string): string[] {
  const faults: string[] = [];
  for (const { tag, attributes, text } of timeElements(html)) {
    const stamp = /\bdatetime="([^"]+)"/i.exec(attributes)?.[1];
    if (stamp === undefined) faults.push(`${tag}: no datetime attribute`);
    else if (!isUtcZ(stamp)) faults.push(`${tag}: datetime is not canonical UTC Z`);
    else if (text === null) faults.push(`${tag}: not closed`);
    else if (text !== formatUtcZ(stamp)) faults.push(`${tag}: text is ${text}`);
  }
  return faults;
}

describe("canonical UTC Z grammar", () => {
  it("accepts only YYYY-MM-DDTHH:MM:SS.ffffffZ", () => {
    expect(isUtcZ("2028-04-02T13:04:20.000000Z")).toBe(true);
    for (const bad of ["2028-04-02T13:04:20Z", "2028-04-02T13:04:20.000Z", "2028-04-02T08:04:20.000000-05:00", "2028-04-02 13:04:20.000000Z", "2028-02-30T00:00:00.000000Z", "2028-04-02T24:00:00.000000Z", "", 42, null]) {
      expect(isUtcZ(bad), String(bad)).toBe(false);
    }
    expect(() => parseUtcZ("2028-04-02T13:04:20Z")).toThrow(UtcGrammarError);
  });

  it("compares at microsecond precision without floating point", () => {
    expect(compareUtcZ("2028-04-02T13:04:20.000001Z", "2028-04-02T13:04:20.000000Z")).toBe(1);
    expect(isAtOrBefore("2028-04-02T13:04:20.000000Z", "2028-04-02T13:04:20.000000Z")).toBe(true);
    expect(isAtOrBefore("2028-04-02T13:04:20.000001Z", "2028-04-02T13:04:20.000000Z")).toBe(false);
    expect(parseUtcZ("2028-04-02T13:04:20.000001Z") - parseUtcZ("2028-04-02T13:04:20.000000Z")).toBe(1n);
    expect(addSeconds("2028-04-02T23:59:30.000000Z", 60)).toBe("2028-04-03T00:00:30.000000Z");
  });

  it("formats UTC with a Z and never with a local zone", () => {
    expect(formatUtcZ("2028-04-02T13:04:20.000000Z")).toBe("2028-04-02 13:04:20Z");
    expect(formatUtcZ("2028-04-02T13:04:20.250000Z")).toMatch(/^2028-04-02 13:04:20(\.25\d*)?Z$/);
  });

  it("counts remaining time on the logical clock", () => {
    const left = logicalRemaining("2028-04-02T18:40:00.000000Z", "2028-04-02T15:30:00.000000Z");
    expect(left.expired).toBe(false);
    expect(left.text).toContain("3 h 10 min");
    expect(logicalRemaining("2028-04-02T14:55:00.000000Z", "2028-04-02T15:30:00.000000Z").expired).toBe(true);
    expect(logicalRemaining("2028-04-02T15:30:00.000000Z", "2028-04-02T15:30:00.000000Z").expired).toBe(true);
  });

  it("formats numbers with a fixed grouping that does not depend on the browser locale", () => {
    expect(formatNumber(1979059.4, 2)).toBe("1,979,059.40");
    expect(formatNumber(12000)).toBe("12,000");
    expect(formatUsd(659686.47)).toBe("$659,686.47");
    expect(formatUsd(78000, 0)).toBe("$78,000");
  });
});

describe("America/Chicago site projection", () => {
  it("carries an explicit offset on every value", () => {
    expect(chicagoProjection("2028-04-02T13:04:20.000000Z")).toEqual({ text: "2028-04-02 08:04:20 -05:00", offset: "-05:00", fold: 0 });
    expect(chicagoProjection("2028-01-15T18:00:00.000000Z")).toMatchObject({ text: "2028-01-15 12:00:00 -06:00", offset: "-06:00" });
  });

  it("handles each fall-back day in #257 with fold 1 in the repeated hour", () => {
    for (const day of ["2025-11-02", "2026-11-01", "2027-11-07"]) {
      const first = chicagoProjection(`${day}T06:30:00.000000Z`)!;
      const second = chicagoProjection(`${day}T07:30:00.000000Z`)!;
      expect(first).toMatchObject({ text: `${day} 01:30:00 -05:00`, fold: 0 });
      expect(second).toMatchObject({ text: `${day} 01:30:00 -06:00`, fold: 1 });
      expect(chicagoProjection(`${day}T08:30:00.000000Z`)).toMatchObject({ text: `${day} 02:30:00 -06:00`, fold: 0 });
    }
  });

  it("handles each spring-forward day in #257 by skipping 02:00 to 03:00", () => {
    for (const day of ["2026-03-08", "2027-03-14", "2028-03-12"]) {
      expect(chicagoProjection(`${day}T07:59:59.000000Z`)).toMatchObject({ text: `${day} 01:59:59 -06:00` });
      expect(chicagoProjection(`${day}T08:00:00.000000Z`)).toMatchObject({ text: `${day} 03:00:00 -05:00` });
    }
  });

  it("returns nothing outside the modeled timeline instead of guessing", () => {
    expect(chicagoProjection("2030-01-01T00:00:00.000000Z")).toBeNull();
    expect(chicagoProjection("2017-08-26T12:00:00.000000Z")).toMatchObject({ offset: "-05:00" });
  });
});

describe("no browser clock or browser time zone in the prototype", () => {
  const root = path.resolve(process.cwd(), "src/prototype");
  const files: string[] = [];
  const walk = (dir: string) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        if (entry.name !== "__tests__") walk(full);
      } else if (/\.(ts|tsx)$/.test(entry.name)) files.push(full);
    }
  };
  walk(root);
  const banned: Array<[string, RegExp]> = [
    ["Date.now()", /Date\.now\s*\(/],
    ["new Date() with no argument", /new Date\s*\(\s*\)/],
    ["performance.now()", /performance\.now\s*\(/],
    ["toLocale*", /\.toLocale[A-Za-z]*\s*\(/],
    ["Intl", /\bIntl\./],
    ["getTimezoneOffset", /getTimezoneOffset/],
    ["local date getters", /\.get(?:Hours|Minutes|Seconds|Date|Day|Month|FullYear)\s*\(/],
    ["local date setters", /\.set(?:Hours|Minutes|Seconds|Date|Month|FullYear)\s*\(/],
    ["Math.random", /Math\.random\s*\(/],
  ];

  it("scans every prototype source file", () => {
    expect(files.length).toBeGreaterThanOrEqual(18);
  });

  it.each(banned)("does not use %s", (_name, pattern) => {
    const hits = files.filter((f) => pattern.test(fs.readFileSync(f, "utf8"))).map((f) => path.relative(root, f));
    expect(hits).toEqual([]);
  });
});

describe("clocks on the page", () => {
  it("shows the bound cutoff in UTC with Z and the site time with an explicit offset", () => {
    const html = renderView(snap("PER-014"), "chain");
    expect(html).toContain('data-bound-cutoff="2028-04-02T15:30:00.000000Z"');
    expect(html).toContain("2028-04-02 15:30:00Z");
    expect(html).toContain("site 2028-04-02 10:30:00 -05:00");
  });

  it("gives every time element on every screen a canonical UTC Z datetime attribute", () => {
    for (const actor of ["PER-003", "PER-001", "PER-018"]) {
      for (const view of VIEWS) {
        const html = renderView(snap(actor), view.id, null, { handOffLink: null });
        const found = timeElements(html);
        expect(found.length, `${actor} ${view.id}`).toBeGreaterThan(0);
        // The scan counts every opening time tag, so no element is skipped for its content.
        expect(found.length, `${actor} ${view.id}`).toBe(html.split("<time").length - 1);
        expect(timeElementFaults(html), `${actor} ${view.id}`).toEqual([]);
      }
    }
  });

  it("the datetime scan reports a time element with no datetime attribute, a wrong one, or other text, whatever its nesting", () => {
    const good = '<time dateTime="2028-04-02T15:30:00.000000Z">2028-04-02 15:30:00Z</time>';
    expect(timeElementFaults(`<p>${good}</p>`)).toEqual([]);
    // The same instant with markup inside the element is read too.
    expect(timeElementFaults('<time dateTime="2028-04-02T15:30:00.000000Z"><span>2028-04-02</span> <b>15:30:00Z</b></time>')).toEqual([]);
    const page = (element: string) => `<main><section><p>${good}</p><div><span>${element}</span></div></section></main>`;
    expect(timeElementFaults(page("<time>2028-04-02 15:30:00Z</time>"))).toEqual(["<time>: no datetime attribute"]);
    expect(timeElementFaults(page("<time><span>2028-04-02 15:30:00Z</span></time>"))).toEqual(["<time>: no datetime attribute"]);
    expect(timeElementFaults(page('<time class="utc"><em>10:30</em></time>'))).toEqual(['<time class="utc">: no datetime attribute']);
    expect(timeElementFaults(page('<time dateTime="2028-04-02T10:30:00-05:00">2028-04-02 15:30:00Z</time>'))).toEqual(['<time dateTime="2028-04-02T10:30:00-05:00">: datetime is not canonical UTC Z']);
    expect(timeElementFaults(page('<time dateTime="2028-04-02T15:30:00.000000Z"><span>2028-04-02 10:30:00</span></time>'))).toEqual(['<time dateTime="2028-04-02T15:30:00.000000Z">: text is 2028-04-02 10:30:00']);
    expect(timeElementFaults(page('<time dateTime="2028-04-02T15:30:00.000000Z">2028-04-02 15:30:00Z'))).toEqual(['<time dateTime="2028-04-02T15:30:00.000000Z">: not closed']);
    // The control on a real page: take the attribute off one element of a rendered screen.
    const html = renderView(snap("PER-003"), "approvals", null, { handOffLink: null });
    expect(timeElementFaults(html)).toEqual([]);
    const stripped = html.replace(/<time dateTime="[^"]+">/, "<time>");
    expect(stripped).not.toBe(html);
    expect(timeElementFaults(stripped)).toEqual(["<time>: no datetime attribute"]);
  });

  it("shows the server-bound cutoff in the context bar of every screen, for a past and a lowered request", () => {
    const cases: Array<[string, string, string, string]> = [
      [HEAD, HEAD, "2028-04-02 15:30:00Z", "branch head"],
      ["2028-04-02T14:00:00.000000Z", "2028-04-02T14:00:00.000000Z", "2028-04-02 14:00:00Z", "past view, read-only"],
      ["2028-06-30T00:00:00.000000Z", HEAD, "2028-04-02 15:30:00Z", "lowered to the branch head"],
    ];
    for (const [requested, bound, text, note] of cases) {
      for (const view of VIEWS) {
        const bar = between(renderView(snap("PER-014", requested), view.id), '<header class="ctxbar"', "</header>");
        expect(bar, `${view.id} ${requested}`).toContain(`data-bound-cutoff="${bound}"`);
        expect(bar, `${view.id} ${requested}`).toContain(`<time dateTime="${bound}">${text}</time>`);
        expect(bar, `${view.id} ${requested}`).toContain(note);
      }
    }
  });

  it("labels a cutoff choice World checkpoint, Branch head or with the time alone", () => {
    const bar = between(renderView(snap("PER-014"), "chain"), 'aria-label="Requested cutoff"', "</select>");
    const options = [...bar.matchAll(/<option[^>]*>([^<]+)<\/option>/g)].map((m) => m[1]);
    expect(options).toEqual([
      "2028-04-01 05:00:00Z · World checkpoint",
      "2028-04-02 13:04:00Z",
      "2028-04-02 13:04:20Z",
      "2028-04-02 14:00:00Z",
      "2028-04-02 15:00:00Z",
      "2028-04-02 15:30:00Z · Branch head",
    ]);
  });
});
