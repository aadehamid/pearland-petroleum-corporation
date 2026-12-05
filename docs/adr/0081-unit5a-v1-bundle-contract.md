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

Four gaps currently split Unit `5A` plant engineering data, instrumentation, and unstructured turnaround documents across repositories:

1. TAR currently authors the detailed Unit `5A` equipment master (`32` major equipment items, `30` PSVs, `120` valves including the `112` isolation boundary valves, `140` instruments, `64` piping segments) and the five DEXPI `2.0.1` P&ID XML sheets (`510-PID-001.xml` to `510-PID-005.xml`), inverting dependency direction relative to PPC.
2. TAR's P&ID XML files emit zero instruments and zero PSVs, and its `equipment-master.json` instrument rows omit engineering units. EDI's `scripts/controlled_publication.py` (`SCN-005` and `SCN-008`) fails closed when an instrument lacks a non-empty `unit` or an `INSTRUMENT_PARENT` edge matching `parent_tag`.
3. PPC's frozen Unit `5A` OT tags (`REFA.DHT.FI_5101.PV`, `REFA.DHT.AI_5102.PV`, `REFA.DHT.AIC_5102.SP`, `REFA.DHT.AIC_5102.OP`) do not appear in TAR's `140` instrument rows, and no deterministic bridge maps OT tags to DEXPI drawing tags and ICE `MappingTable` rows.
4. Unstructured Unit `5A` documents live in two separate silos: eight May to June `2026` observable `PPC-018` artifacts (`ART-U5A-01-REL` through `ART-U5A-08-OTJSON`, linked to `DEC-PPC-M11`) in PPC, and ten separate turnaround documents in TAR (a `2025` lookback and nine `TAR-5A-2028` cycle preparation documents dated September `2027` through March `2028`), with no shared manifest, no ECE delivery timestamps, and no crosswalk linking the May `2026` gate to the March `2028` worklist freeze.

Note on [ADR-0069](0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md): This record keeps `ADR-0069`, frozen `fixtures/golden/refinery_a_ot_tags.yaml`, `fixtures/golden/refinery_a_ot_tags_v2.yaml`, `fixtures/golden/refinery_a_design_basis.yaml`, the `384`-document `PPC-018` catalog (`a5687a05...`) and its `PPC-018` generators, `structured-dexpi-v1.0.0`, and `ice-contracts-v1.2.0` unchanged byte for byte.

## Decision

On `2026-12-04`, owner Hamid Adesokan approved the locked `unit5a-v1/` bundle contract and authorized end-to-end execution across PPC and TAR (with the parallel `D21` record in `tar-twin-frozen-worklist-demo`), preserved verbatim in [2026-12-04-owner-unit5a-v1-bundle-contract.md](answers/2026-12-04-owner-unit5a-v1-bundle-contract.md). Six explicit architecture decisions govern the `unit5a-v1/` bundle (`SYNTHETIC`), to be implemented across the follow-on Step 2 to Step 5 PRs listed under Consequences:

1. **PPC as Unit `5A` single author and TAR as vendored offline consumer (amending `ADR-0079`):**
   - PPC will build and zero-leak-scan one local `unit5a-v1/` bundle containing `bundle_manifest.json` (schema version, PPC source commit, `provenance: "SYNTHETIC"`, `timestamp_basis: "logical"`, `scan_observable_bytes_v2` receipt, and SHA-256 digests for every file) and three slices: `plant/`, `ot/`, and `context/`.
   - Authority flows strictly one way from PPC downstream to EDI, ICE, ECE, and TAR. TAR does not export ECE evidence back upstream in `v1`; any future Stage 4 flow-back requires a joint PPC and ECE ADR.
   - PPC's Unit `5A` bundle generator will live in its own standalone module outside `PPC-018` generators so `PPC-018` parity and formal verification suites remain untouched.
   - TAR remains public and `100%` offline-runnable (including from a downloaded `.zip` archive), consuming a committed read-only snapshot at `data/upstream/unit5a-v1/` once Step 5a lands. The five interactive ISA `5.1` SVG drawings remain in TAR under `data/scenario/dexpi/` (preserving `D18` `32/32` equipment and `112/112` boundary-valve `<g id="...">` parity) until a future XML release models all `112` boundary valves and EDI or pyDEXPI renders interactive SVGs from XML.

2. **`pydexpi==2.1.0` pin in PPC matching TAR (lands in Step 2):**
   - Step 2 will pin `pydexpi==2.1.0` in PPC (`--with pydexpi==2.1.0` in `scripts/check.sh`) to match TAR's three pinned locations (`apps/twin/Dockerfile`, `apps/twin/backend/pyproject.toml`, and `scripts/check.sh`), ensuring deterministic DEXPI `2.0.1` XML serialization across repositories. (This governance PR does not modify `scripts/check.sh`.)

3. **DEXPI class choice mapped onto unchanged EDI `canonical-world.schema.json`:**
   - PPC's Unit `5A` DEXPI `2.0.1` XML sheets (`plant/dexpi/510-PID-001.xml` through `510-PID-005.xml`) will emit all `32` major equipment items, `84` nozzles, `78` piping segments, `43` primary process valves on the sheet line chains, `27` off-page connectors, `143` instruments as `ProcessInstrumentationFunction` with `ProcessInstrumentationFunctionLabel`, and `30` PSVs as `SpringLoadedAngleGlobeSafetyValve` with `SafetyValveOrFittingLabel`.
   - `plant/equipment-master.json` will preserve all `120` Unit `5A` valves (including the `112` isolation boundary valves referenced by TAR's `ENV-510-01`..`ENV-510-06` and D18 SVGs; in `unit5a-v1`, XML carries the `43` primary process line-chain valves plus `30` PSVs, while the full `120`-valve inventory stays in `plant/equipment-master.json` and TAR's `isolation-envelopes.json` / SVGs), will preserve all `140` existing TAR instrument tags plus `FI-5101`, `AI-5102`, and `AIC-5102` (`143` instruments total), will add an engineering unit on every instrument (`PT` to `bar`, `TT` to `degC`, `FT` to `bbl/h`, `FI-5101` to `t/day`, `LT` to `pct`, `AT` and `AI-5102` to `ppmw`, `AIC-5102` to `pct`), and will record an explicit `measures_tag` to EDI `parent_tag` mapping with sheet ownership pinned to `equipment-master.json`'s sheet.
   - PPC's `plant/`-to-EDI projector will map `ProcessInstrumentationFunction` to EDI's existing `class: "instrument"` with `INSTRUMENT_PARENT` edges and map `SpringLoadedAngleGlobeSafetyValve` to `class: "valve"` with `role: "relief_valve"`, keeping EDI's `structured-dexpi-v1.0.0` `canonical-world.schema.json` unchanged.
   - `plant/battery-limit-stream-map.json` will map the five external process connectors (`OPC-11`, `OPC-12`, `OPC-43`, `OPC-52`, `OPC-53`) without editing `fixtures/golden/refinery_a_design_basis.yaml`: four connectors map directly to Unit `5A`'s four `STR-*` streams (`OPC-11` -> `STR-CDU-DIST-DHT`, `OPC-12` -> `STR-FCC-LCO-DHT`, `OPC-52` -> `STR-HT-SOURGAS-SRU`, `OPC-53` -> `STR-DHT-DIST-BL`), while `OPC-43` (`UNIT-6-SMR`, makeup hydrogen from Unit `6`) maps by OT tag (`REFA.DHT.FI_5101.PV`) with `design_basis_stream_id: null` because `refinery_a_design_basis.yaml` has no `STR-*` row for Unit `5A` hydrogen supply (`EQ-07` is a hydrogen uptake equation in PPC's world kernel rather than a stream row in that YAML). It will also list the five utility headers (`CW-SUPPLY`, `CW-RETURN`, `STEAM-HDR`, `UTILITIES`, `WW-HEADER`), leaving internal cross-sheet connectors internal.

4. **Projection-only `ppmw -> P1 * 1e-4` and `LT -> pct` keeping frozen OT files and ICE contracts unchanged:**
   - `ot/unit5a-ice-mapping.yaml` will conform to frozen `ice-contracts-v1.2.0` (`mapping-contracts-v1.2.0`, `units.yaml`, and `ice-contract-manifest.json`) with zero ICE contract version bump in `v1`.
   - The projection follows PPC's `_project_refinery_a_mapping_table` pattern (`plc_vendor: "opc-ua"`, `plc_tag: tag_id`, `raw_representation: "eu_float"`, `scale: None`), setting `drawing_provenance: "drawing"` instead of `"reconstructed"` (the value PPC used for earlier CFG-0 tags) because Unit `5A` tags are backed by explicit DEXPI `2.0.1` P&ID sheets.
   - Every Unit `5A` engineering unit maps onto ICE's `13`-code `units.yaml`: `bar` (`BAR -> KPA`), `degC` (`CEL`), `bbl/h` (`J62 -> MQH`), `t/day` (`L71 -> KGS`), `pct` (`P1`, including `LT -> pct` and `AIC-5102`), and `ppmw` converted inside PPC's OT projection only to `P1` (`* 1e-4`, mapping `0` to `30 ppmw` to `0.0` to `0.003` percent). Native `ppmw` remains unchanged in `fixtures/golden/refinery_a_ot_tags_v2.yaml`, `plant/equipment-master.json`, and `plant/process-basis.json`.

5. **Many-to-one tag rule as the single OT-to-DEXPI namespace bridge:**
   - `REFA.DHT.<TAG_UNDERSCORE>.<SUFFIX>` (where `<SUFFIX>` is `PV`, `SP`, or `OP`) maps deterministically to one DEXPI drawing tag `<TAG-HYPHEN>`: `REFA.DHT.FI_5101.PV` maps to `FI-5101`, `REFA.DHT.AI_5102.PV` maps to `AI-5102`, and both `REFA.DHT.AIC_5102.SP` and `REFA.DHT.AIC_5102.OP` map to `AIC-5102` with distinct ICE `friendly_name` rows.

6. **Additive observable R2 prefix `raw/documents/unit5a_tar/v1.0.0/` outside `PPC-018` with `timestamp_basis: "logical"` (extending `ADR-0057`):**
   - `context/` follows the `PPC-018` validator split (`evaluations/ppc018_corpus_validator.py`) so every ECE-validated artifact conforms strictly to pinned `ece-contracts-v1.0.0` (`additionalProperties: false`):
     - `context/artifact-manifest.json` holds `18` strict `ece-contracts-v1.0.0` `ArtifactManifest` records carrying only the `11` properties defined by `semantic/adapters/contracts/ece/artifact-manifest.schema.json` (`schema_version`, `artifact_id`, `artifact_type`, `media_type`, `uri`, `sha256`, `byte_size`, `source_classification: "synthetic"`, `access_tier: "observable"`, `created_at`, `synthetic_provenance`).
     - `context/evidence-items.json` holds `18` strict `ece-contracts-v1.0.0` `EvidenceItem` records conforming to `semantic/adapters/contracts/ece/evidence-item.schema.json`, carrying its `6` schema timestamp properties (`authored_at`, `effective_from`, `effective_to: null`, `recorded_at`, `ingested_at`, `published_at`) and `source_classification: "synthetic"`.
     - `context/timeline-crosswalk.json` (a PPC sidecar outside ECE schema validation, paired with `timestamp_basis: "logical"` in `bundle_manifest.json`) carries the six operational monotonic timestamps per document (including `delivered_at`, enforcing `ingested_at >= delivered_at + 60s`), `timestamp_basis: "logical"`, `artifact_family`, `allowed_roles`, Stage 2-to-Unit `5A` sub-equipment links, and the May `2026` gate versus March `2028` freeze crosswalk without modifying Stage 2 bytes.
   - `context/` carries `artifact-manifest.json`, `evidence-items.json`, `timeline-crosswalk.json`, and `18` Unit `5A` observable documents spanning three stages: Stage 1 (`2025` lookback `DOC-PDF-04`), Stage 2 (PPC's untouched eight May to June `2026` `ART-U5A-01-REL` through `ART-U5A-08-OTJSON` artifacts linked to `DEC-PPC-M11`), and Stage 3 (nine `TAR-5A-2028` turnaround documents: eight dated September `2027` through March `2028` plus undated `DOC-CSV-01` Master Blinds List, all strictly after the June `2026` gate).
   - The `10` additive Stage 1 and Stage 3 documents will upload to `raw/documents/unit5a_tar/v1.0.0/` inside PPC's observable R2 bucket (`pearland-petroleum-corp`, [ADR-0057](0057-two-bucket-r2-hidden-isolation-and-legacy-bucket-retirement.md)) as a separate production write step (Step 4) outside the frozen `PPC-018` prefix, with zero writes to `pearland-petroleum-hidden` and a committed SHA-256 read-back receipt matching `bundle_manifest.json`.

## Considered options

- **Keeping Unit `5A` plant authoring in TAR and mirroring back to PPC:** Rejected because it leaves the dependency graph inverted and forces duplicate authoring across EDI, ICE, ECE, and TAR.
- **Bumping `structured-dexpi-v1.0.0`, `ice-contracts-v1.2.0`, or `ece-contracts-v1.0.0` (or editing `refinery_a_design_basis.yaml`):** Rejected because projection-only `ppmw -> P1 * 1e-4`, mapping DEXPI classes onto existing EDI classes, keeping `delivered_at`, `artifact_family`, `allowed_roles`, and `timestamp_basis: "logical"` in PPC sidecar `timeline-crosswalk.json` (and `bundle_manifest.json`) beside strict `ece-contracts-v1.0.0` `artifact-manifest.json` and `evidence-items.json`, and mapping `OPC-43` by OT tag (`REFA.DHT.FI_5101.PV`) with `design_basis_stream_id: null` preserve every pinned upstream contract and design-basis fixture unchanged.
- **Folding the `10` turnaround documents into the `384`-document `PPC-018` catalog:** Rejected because `PPC-018` (`a5687a05...`) is frozen and pinned by live ECE replay and formal verification gates; placing the `10` additive documents under `raw/documents/unit5a_tar/v1.0.0/` keeps `PPC-018` untouched.

## Consequences

- [ADR-0079](0079-unit-5a-turnaround-digital-twin-alignment.md) is amended so PPC authors Unit `5A` structured plant, OT, and context artifacts in `unit5a-v1/` while TAR consumes a vendored read-only copy under `data/upstream/unit5a-v1/` and keeps its five interactive SVGs in `data/scenario/dexpi/`.
- [ADR-0057](0057-two-bucket-r2-hidden-isolation-and-legacy-bucket-retirement.md) is extended with additive observable R2 prefix `raw/documents/unit5a_tar/v1.0.0/` inside `pearland-petroleum-corp` (zero writes to `pearland-petroleum-hidden`).
- Follow-on implementation PRs execute this contract without modifying this governance commit:
  - Step 2: pin `pydexpi==2.1.0` in PPC (`scripts/check.sh`), build `plant/` in a standalone Unit `5A` module, and prove EDI `controlled_publication.py` ingestion (`0` `SCN-005`/`SCN-008` findings).
  - Step 3: build `ot/` and `context/` with `bundle_manifest.json`, `scan_observable_bytes_v2` (`0` leaks), and live ICE `v1.2.0` and ECE `v1.0.0` (`run_bundle_eval.py`) proofs.
  - Step 4: upload the `10` additive Stage 1 and Stage 3 documents to `raw/documents/unit5a_tar/v1.0.0/` and commit the SHA-256 read-back receipt.
  - Step 5a and Step 5b (in `tar-twin-frozen-worklist-demo`, alongside parallel `D21` PR): vendor `unit5a-v1/` under `data/upstream/unit5a-v1/`, wire loaders and offline checks, and extend `SupportingDocsDrawer.tsx` for Stage 2 formats.
