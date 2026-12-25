import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { isUtcZ } from "../clock";
import { buildWorldFixture } from "../fixtures/buildWorldFixture";

const FIXTURE_PATH = path.resolve(process.cwd(), "src/prototype/fixtures/world.synthetic.json");

/** True when `text` is exactly what the builder produces. */
function fixtureMatches(text: string): boolean {
  return text === JSON.stringify(buildWorldFixture(), null, 2) + "\n";
}

describe("SYNTHETIC world fixture", () => {
  // Two modes that never mix. With PPC_WRITE_FIXTURE=1 this test writes the file and asserts
  // nothing about its old content, so a write run cannot pass for a comparison. Without the
  // variable it only compares, and never writes.
  const writeMode = process.env.PPC_WRITE_FIXTURE === "1";

  it.skipIf(writeMode)("is the exact output of buildWorldFixture", () => {
    expect(fixtureMatches(fs.readFileSync(FIXTURE_PATH, "utf8"))).toBe(true);
  });

  it("the comparison fails for a file that differs from the builder output by one character", () => {
    const built = JSON.stringify(buildWorldFixture(), null, 2) + "\n";
    expect(fixtureMatches(built)).toBe(true);
    expect(fixtureMatches(built.replace("SYNTHETIC", "SYNTHETIc"))).toBe(false);
  });

  it.runIf(writeMode)("WRITE MODE: wrote world.synthetic.json from the builder. Nothing was compared. Run again without PPC_WRITE_FIXTURE.", () => {
    fs.writeFileSync(FIXTURE_PATH, JSON.stringify(buildWorldFixture(), null, 2) + "\n");
    console.warn("PPC_WRITE_FIXTURE=1: wrote world.synthetic.json. The equality check did not run in this run.");
  });

  it("labels the file and every record with a provenance class", () => {
    const world = buildWorldFixture();
    expect(world.provenance_class).toBe("SYNTHETIC");
    expect(world.fixture_notice).toContain("SYNTHETIC");
    const classes = new Set(["OBSERVED", "DERIVED", "ESTIMATED", "SYNTHETIC", "SCENARIO_ASSUMPTION"]);
    for (const record of world.records) expect(classes.has(record.provenance_class)).toBe(true);
    // The mock holds no OBSERVED value. A public observation cannot be invented.
    expect(world.records.some((r) => r.provenance_class === "OBSERVED")).toBe(false);
  });

  it("uses the canonical UTC Z grammar for every clock and has unique record ids", () => {
    const world = buildWorldFixture();
    const ids = new Set<string>();
    for (const record of world.records) {
      expect(ids.has(record.record_id)).toBe(false);
      ids.add(record.record_id);
      for (const value of Object.values(record.clocks)) expect(isUtcZ(value)).toBe(true);
    }
    for (const record of world.records) for (const link of record.links) expect(ids.has(link.to)).toBe(true);
  });

  it("derives the prorated planning exposure from the LP figure in #257", () => {
    const world = buildWorldFixture();
    const mar = world.records.find((r) => r.record_id === "MAR-5A-0412")!;
    expect(mar.payload.prorated_planning_exposure_usd).toBe(659686.47);
    const option = world.records.find((r) => r.record_id === "OPT-0412-1")!;
    expect(option.payload.estimated_margin_effect_usd).toBe(78000);
  });
});
