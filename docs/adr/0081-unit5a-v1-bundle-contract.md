---
status: Decided
date: 2026-12-04
amends: ADR-0079
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-04-owner-unit5a-v1-bundle-contract.md
---

# ADR-0081: Unit 5A `unit5a-v1/` Single-Bundle Contract Across PPC, EDI, ICE, ECE, and TAR

## Context

Five repositories model different layers of fictional Pearland Petroleum Corporation (PPC) Refinery A (`SITE-REF-A`) and its Unit `5A` Diesel Hydrotreater (`510`-series tags, `TAR-5A-2028`). [ADR-0079](0079-unit-5a-turnaround-digital-twin-alignment.md) aligned Unit `5A` physics and economics across PPC and `tar-twin-frozen-worklist-demo` (TAR), while [ADR-0057](0057-two-bucket-r2-hidden-isolation-and-legacy-bucket-retirement.md) enforced strict two-bucket Cloudflare R2 isolation between `pearland-petroleum-corp` (observable) and `pearland-petroleum-hidden` (hidden truth).

Four gaps still split Unit `5A` plant engineering data, instrumentation, and unstructured turnaround documents across repositories:

1. TAR currently authors the detailed Unit `5A` equipment master (`32` major equipment items, `30` PSVs, `120` valves, `140` instruments, `64` piping segments) and the five DEXPI `2.0.1` P&ID XML sheets (`510-PID-001.xml` to `510-PID-005.xml`), inverting dependency direction relative to PPC.
2. TAR's P&ID XML files emit zero instruments and zero PSVs, and its `equipment-master.json` instrument rows omit engineering units. EDI's `scripts/controlled_publication.py` (`SCN-005` and `SCN-008`) fails closed when an instrument lacks a non-empty `unit` or an `INSTRUMENT_PARENT` edge matching `parent_tag`.
3. PPC's frozen Unit `5A` OT tags (`REFA.DHT.FI_5101.PV`, `REFA.DHT.AI_5102.PV`, `REFA.DHT.AIC_5102.SP`, `REFA.DHT.AIC_5102.OP`) do not appear in TAR's `140` instrument rows, and no deterministic bridge maps OT tags to DEXPI drawing tags and ICE `MappingTable` rows.
4. Unstructured Unit `5A` documents live in two separate silos: eight May to June `2026` observable `PPC-018` artifacts (`ART-U5A-01-REL` through `ART-U5A-08-OTJSON`, linked to `DEC-PPC-M11`) in PPC, and ten separate `2025` and early-`2028` turnaround documents in TAR, with no shared manifest, no ECE delivery timestamps, and no crosswalk linking the May `2026` gate to the March `2028` worklist freeze.

Note on [ADR-0069](0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md): This record keeps `ADR-0069`, frozen `fixtures/golden/refinery_a_ot_tags.yaml`, `fixtures/golden/refinery_a_ot_tags_v2.yaml`, the `384`-document `PPC-018` catalog (`a5687a05...`) and its `PPC-018` generators, `structured-dexpi-v1.0.0`, and `ice-contracts-v1.2.0` untouched byte for byte.

## Decision

On `2026-12-04`, owner Hamid Adesokan approved the locked `unit5a-v1/` bundle contract and authorized end-to-end execution across PPC and TAR, preserved verbatim in [2026-12-04-owner-unit5a-v1-bundle-contract.md](answers/2026-12-04-owner-unit5a-v1-bundle-contract.md). Six explicit architecture decisions govern the `unit5a-v1/` bundle (`SYNTHETIC`):

1. **PPC as Unit `5A` single author and TAR as vendored offline consumer (amending `ADR-0079`):**
   - PPC builds and zero-leak-scans one local `unit5a-v1/` bundle containing `bundle_manifest.json` (schema version, PPC source commit, `provenance: "SYNTHETIC"`, `timestamp_basis: "logical"`, `scan_observable_bytes_v2` receipt, and SHA-256 digests for every file) and three slices: `plant/`, `ot/`, and `context/`.
   - Authority flows strictly one way from PPC downstream to EDI, ICE, ECE, and TAR. TAR does not export ECE evidence back upstream in `v1`; any future Stage 4 flow-back requires a joint PPC and ECE ADR.
   - PPC's Unit `5A` bundle generator lives in its own standalone module outside `PPC-018` generators so `PPC-018` parity and formal verification suites remain untouched.
   - TAR remains public and `100%` offline-runnable (including from a downloaded `.zip` archive), consuming a committed read-only snapshot at `data/upstream/unit5a-v1/`. The five interactive ISA `5.1` SVG drawings remain in TAR under `data/scenario/dexpi/` (preserving `D18` `32/32` equipment and `112/112` boundary-valve `<g id="...">` parity) until EDI or pyDEXPI renders them from XML.

2. **`pydexpi==2.1.0` pin in PPC matching TAR:**
   - PPC pins `pydexpi==2.1.0` (`--with pydexpi==2.1.0` in `scripts/check.sh`) to match TAR's three pinned locations (`apps/twin/Dockerfile`, `apps/twin/backend/pyproject.toml`, and `scripts/check.sh`), ensuring deterministic DEXPI `2.0.1` XML serialization across repositories.

3. **DEXPI class choice mapped onto unchanged EDI `canonical-world.schema.json`:**
   - PPC's Unit `5A` DEXPI `2.0.1` XML sheets (`plant/dexpi/510-PID-001.xml` through `510-PID-005.xml`) emit all `32` major equipment items, `84` nozzles, `78` piping segments, `43` valves, `27` off-page connectors, `143` instruments as `ProcessInstrumentationFunction` with `ProcessInstrumentationFunctionLabel`, and `30` PSVs as `SpringLoadedAngleGlobeSafetyValve` with `SafetyValveOrFittingLabel`.
   - `plant/equipment-master.json` preserves all `140` existing TAR instrument tags plus `FI-5101`, `AI-5102`, and `AIC-5102` (`143` instruments total), adds an engineering unit on every instrument (`PT` to `bar`, `TT` to `degC`, `FT` to `bbl/h`, `FI-5101` to `t/day`, `LT` to `pct`, `AT` and `AI-5102` to `ppmw`, `AIC-5102` to `pct`), and records an explicit `measures_tag` to EDI `parent_tag` mapping with sheet ownership pinned to `equipment-master.json`'s sheet.
   - PPC's `plant/`-to-EDI projector maps `ProcessInstrumentationFunction` to EDI's existing `class: "instrument"` with `INSTRUMENT_PARENT` edges and maps `SpringLoadedAngleGlobeSafetyValve` to `class: "valve"` with `role: "relief_valve"`, keeping EDI's `structured-dexpi-v1.0.0` `canonical-world.schema.json` unchanged.
   - `plant/battery-limit-stream-map.json` maps the five external process connectors (`OPC-11`, `OPC-12`, `OPC-43`, `OPC-52`, `OPC-53`) to `STR-*` streams in `fixtures/golden/refinery_a_design_basis.yaml` and lists the five utility headers (`CW-SUPPLY`, `CW-RETURN`, `STEAM-HDR`, `UTILITIES`, `WW-HEADER`), leaving internal cross-sheet connectors internal.

4. **Projection-only `ppmw -> P1 * 1e-4` and `LT -> pct` keeping frozen OT files and ICE contracts unchanged:**
   - `ot/unit5a-ice-mapping.yaml` conforms to frozen `ice-contracts-v1.2.0` (`mapping-contracts-v1.2.0`, `units.yaml`, and `ice-contract-manifest.json`) with zero ICE contract version bump in `v1`.
   - The projection uses PPC's `_project_refinery_a_mapping_table` pattern (`plc_vendor: "opc-ua"`, `plc_tag: tag_id`, `raw_representation: "eu_float"`, `scale: None`, `drawing_provenance: "drawing"`).
   - Every Unit `5A` engineering unit maps onto ICE's `13`-code `units.yaml`: `bar` (`BAR -> KPA`), `degC` (`CEL`), `bbl/h` (`J62 -> MQH`), `t/day` (`L71 -> KGS`), `pct` (`P1`, including `LT -> pct` and `AIC-5102`), and `ppmw` converted inside PPC's OT projection only to `P1` (`* 1e-4`, mapping `0` to `30 ppmw` to `0.0` to `0.003` percent). Native `ppmw` remains unchanged in `fixtures/golden/refinery_a_ot_tags_v2.yaml`, `plant/equipment-master.json`, and `plant/process-basis.json`.

5. **Many-to-one tag rule as the single OT-to-DEXPI namespace bridge:**
   - `REFA.DHT.<TAG_UNDERSCORE>.<SUFFIX>` (where `<SUFFIX>` is `PV`, `SP`, or `OP`) maps deterministically to one DEXPI drawing tag `<TAG-HYPHEN>`: `REFA.DHT.FI_5101.PV` maps to `FI-5101`, `REFA.DHT.AI_5102.PV` maps to `AI-5102`, and both `REFA.DHT.AIC_5102.SP` and `REFA.DHT.AIC_5102.OP` map to `AIC-5102` with distinct ICE `friendly_name` rows.

6. **Additive observable R2 prefix `raw/documents/unit5a_tar/v1.0.0/` outside `PPC-018` with `timestamp_basis: "logical"` (extending `ADR-0057`):**
   - `context/` conforms to `ece-contracts-v1.0.0` (`evidence-item.schema.json`) with `timestamp_basis: "logical"`, all six timestamps (`authored_at`, `effective_from`, `recorded_at`, `published_at`, `delivered_at`, `ingested_at` with `ingested_at >= delivered_at + 60s`), `access_tier: "observable"`, `source_classification: "synthetic"`, `artifact_family`, and `allowed_roles`.
   - `context/` carries `artifact-manifest.json`, `evidence-items.json`, `timeline-crosswalk.json`, and `18` Unit `5A` observable documents spanning three stages: Stage 1 (`2025` lookback `DOC-PDF-04`), Stage 2 (PPC's untouched eight May to June `2026` `ART-U5A-01-REL` through `ART-U5A-08-OTJSON` artifacts linked to `DEC-PPC-M11`), and Stage 3 (nine early-`2028` turnaround documents `DOC-PDF-01..03`, `DOC-PDF-05`, `DOC-EML-01..04`, `DOC-CSV-01`). `timeline-crosswalk.json` connects Stage 2 artifacts to Unit `5A` sub-equipment and explains the May `2026` gate versus the March `2028` worklist freeze without modifying Stage 2 bytes.
   - The `10` additive Stage 1 and Stage 3 documents upload to `raw/documents/unit5a_tar/v1.0.0/` inside PPC's observable R2 bucket (`pearland-petroleum-corp`, [ADR-0057](0057-two-bucket-r2-hidden-isolation-and-legacy-bucket-retirement.md)) as a separate production write step outside the frozen `PPC-018` prefix, with zero writes to `pearland-petroleum-hidden` and a committed SHA-256 read-back receipt matching `bundle_manifest.json`.

## Considered options

- **Keeping Unit `5A` plant authoring in TAR and mirroring back to PPC:** Rejected because it leaves the dependency graph inverted and forces duplicate authoring across EDI, ICE, ECE, and TAR.
- **Bumping `structured-dexpi-v1.0.0` or `ice-contracts-v1.2.0` to add `ppmw` or new DEXPI node classes:** Rejected because projection-only `ppmw -> P1 * 1e-4` and mapping `ProcessInstrumentationFunction` / `SpringLoadedAngleGlobeSafetyValve` onto existing EDI classes (`instrument` and `valve` with `role: "relief_valve"`) preserve all frozen sibling contracts byte for byte.
- **Folding the `10` turnaround documents into the `384`-document `PPC-018` catalog:** Rejected because `PPC-018` (`a5687a05...`) is frozen and pinned by live ECE replay and formal verification gates; placing the `10` additive documents under `raw/documents/unit5a_tar/v1.0.0/` keeps `PPC-018` untouched.

## Consequences

- [ADR-0079](0079-unit-5a-turnaround-digital-twin-alignment.md) is amended so PPC authors Unit `5A` structured plant, OT, and context artifacts in `unit5a-v1/` while TAR consumes a vendored read-only copy under `data/upstream/unit5a-v1/` and keeps its five interactive SVGs in `data/scenario/dexpi/`.
- [ADR-0057](0057-two-bucket-r2-hidden-isolation-and-legacy-bucket-retirement.md) is extended with additive observable R2 prefix `raw/documents/unit5a_tar/v1.0.0/` inside `pearland-petroleum-corp` (zero writes to `pearland-petroleum-hidden`).
- Subsequent implementation PRs build `plant/` with EDI `controlled_publication.py` proof (Step 2), `ot/` and `context/` with ICE `v1.2.0`, ECE `v1.0.0`, and `scan_observable_bytes_v2` zero-leak proof (Step 3), the R2 upload receipt (Step 4), and TAR vendoring and offline verification (Step 5a) plus Supporting Documents format support (Step 5b).
