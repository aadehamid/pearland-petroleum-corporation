import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { isUtcZ } from "../clock";
import { buildWorldFixture } from "../fixtures/buildWorldFixture";

const FIXTURE_PATH = path.resolve(process.cwd(), "src/prototype/fixtures/world.synthetic.json");

describe("SYNTHETIC world fixture", () => {
  it("is the exact output of buildWorldFixture", () => {
    const built = JSON.stringify(buildWorldFixture(), null, 2) + "\n";
    // PPC_WRITE_FIXTURE=1 regenerates the committed file from the builder.
    if (process.env.PPC_WRITE_FIXTURE === "1") fs.writeFileSync(FIXTURE_PATH, built);
    expect(fs.readFileSync(FIXTURE_PATH, "utf8")).toBe(built);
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

  it("derives the recovered margin from the LP figure in #257", () => {
    const world = buildWorldFixture();
    const mar = world.records.find((r) => r.record_id === "MAR-5A-0412")!;
    expect(mar.payload.recovered_usd).toBe(659686.47);
    const option = world.records.find((r) => r.record_id === "OPT-0412-1")!;
    expect(option.payload.estimated_margin_effect_usd).toBe(78000);
  });
});
