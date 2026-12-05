#!/usr/bin/env python3
"""Standalone PPC Unit 5A `ot/`, `context/`, and root `bundle_manifest.json` builder (ADR-0081 Step 3).

Builds the remaining slices of the single upstream `unit5a-v1/` bundle without modifying any
frozen PPC-018 generator/catalog file, frozen ADR-0069 file, frozen OT fixture, or upstream
sibling contract:

  1. `ot/unit5a-ice-mapping.yaml`
     - Conforms strictly to frozen `ice-contracts-v1.2.0` (`mapping-contracts-v1.2.0`, 13-code
       `units.yaml`, zero contract version bump).
     - Maps all 143 Unit 5A P&ID instruments from `plant/equipment-master.json` (and
       `plant/dexpi/510-PID-001.xml..510-PID-005.xml`) to 144 deterministic OPC-UA tag bindings
       (`REFA.DHT.<TAG_UNDERSCORE>.<SUFFIX>` -> `<TAG-HYPHEN>`), including the many-to-one bridge
       for `REFA.DHT.AIC_5102.SP` (`ppmw`, projected via `P1 * 1e-4`) and `REFA.DHT.AIC_5102.OP`
       (`pct`, projected directly to `P1`) onto drawing tag `AIC-5102`.
     - Every metric sets `drawing_provenance: "drawing"`, `plc_vendor: "opc-ua"`,
       `raw_representation: "eu_float"`, `scale: None`, and P&ID lineage so the exact P&ID used
       in TAR runs natively in ICE.

  2. `context/`
     - `context/documents/<filename>`: all 18 observable synthetic Unit 5A workplace documents
       across Stage 1 (2025 lookback `DOC-PDF-04`), Stage 2 (PPC's untouched 8 May-Jun 2026
       `ART-U5A-01-REL..ART-U5A-08-OTJSON` artifacts fetched from observable R2
       `pearland-petroleum-corp` and SHA-256 verified), and Stage 3 (9 TAR-5A-2028 cycle
       documents: 8 dated Sep 2027-Mar 2028 + `DOC-CSV-01` Master Blinds List).
     - `context/artifact-manifest.json`: 18 strict `ece-contracts-v1.0.0` `ArtifactManifest`
       records (11 allowed properties only, `additionalProperties: false`).
     - `context/evidence-items.json`: 18 strict `ece-contracts-v1.0.0` `EvidenceItem` records
       carrying the 6 schema timestamp fields (`effective_to: null`) and P&ID / OT / decision
       `entity_refs`.
     - `context/timeline-crosswalk.json`: PPC sidecar carrying `timestamp_basis: "logical"`,
       all 6 monotonic operational timestamps per document (including `delivered_at` with
       `ingested_at >= delivered_at + 60s`), `artifact_family`, `allowed_roles`, per-document
       P&ID/OT bindings, and `decision_to_pid_crosswalk` (`TAR-5A-2025-LOOKBACK`,
       `DEC-PPC-M11`, `TAR-5A-2028-FREEZE` at `2028-03-15T23:59:59Z` covering 17 pre-freeze
       documents, and `TAR-5A-2028-POST-FREEZE-CR` at `2028-03-31T23:59:59Z` covering
       post-freeze `DOC-EML-01`).

  3. `bundle_manifest.json`
     - Root manifest recording schema version, PPC source commit, `provenance: "SYNTHETIC"`,
       `timestamp_basis: "logical"`, `scan_observable_bytes_v2` zero-leak receipt over EVERY
       file in `plant/`, `ot/`, and `context/`, and SHA-256 digests + byte sizes for every file.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
from typing import Any, Mapping
import xml.etree.ElementTree as ET
import zipfile

from pypdf import PdfReader
from pypdf.generic import IndirectObject, StreamObject
import yaml

from evaluations.v2_boundary_audit import scan_observable_bytes_v2, v2_forbidden_observable_markers
from generators.public_ingest import load_env_file, make_r2_client
from generators.unit5a_dexpi_builder import build_unit5a_plant_slice
from generators.unit5a_plant_spec import OT_TAGS_V2_PATH, REPO_ROOT

OBSERVABLE_BUCKET = "pearland-petroleum-corp"
PPC018_MANIFEST_PREFIX = "manifests/generation/ppc018/v1.0.0"
UNIT5A_TAR_R2_PREFIX = "raw/documents/unit5a_tar/v1.0.0"
STANDARD_R2_ENV_PATH = Path.home() / ".config" / "ppc" / "r2-standard.env"
PPC018_CATALOG_INDEX_PATH = REPO_ROOT / "fixtures" / "golden" / "ppc018_observable_catalog_index.json.gz"
PPC018_CORPUS_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "ppc018_unstructured_corpus_evidence.json"

JUNE_2026_CUTOFF_UTC = "2026-06-10T00:00:00Z"
MARCH_2028_FREEZE_AT_UTC = "2028-03-15T23:59:59Z"
MARCH_2028_CUTOFF_UTC = "2028-03-31T23:59:59Z"

# Frozen ice-contracts-v1.2.0 13-code UNECE Rec 20 unit projection table.
# Native `ppmw` converts to `P1` (%) by * 1e-4 inside PPC's OT projection only.
UNIT5A_TO_ICE_UNIT: dict[str, tuple[str, str, float]] = {
    "bar": ("BAR", "KPA", 1.0),
    "degC": ("CEL", "CEL", 1.0),
    "bbl/h": ("J62", "MQH", 1.0),
    "t/day": ("L71", "KGS", 1.0),
    "pct": ("P1", "P1", 1.0),
    "ppmw": ("P1", "P1", 1e-4),
}

# Frozen PPC Unit 5A OT tags in fixtures/golden/refinery_a_ot_tags_v2.yaml.
# Each entry maps to a P&ID instrument tag drawn on 510-PID-001.xml..510-PID-005.xml.
PPC_FROZEN_UNIT5A_OT_BRIDGE: dict[str, dict[str, str]] = {
    "REFA.DHT.FI_5101.PV": {
        "drawing_tag": "FI-5101",
        "suffix": "PV",
        "friendly_name": "u5a_fi_5101_pv",
    },
    "REFA.DHT.AI_5102.PV": {
        "drawing_tag": "AI-5102",
        "suffix": "PV",
        "friendly_name": "u5a_ai_5102_pv",
    },
    "REFA.DHT.AIC_5102.SP": {
        "drawing_tag": "AIC-5102",
        "suffix": "SP",
        "friendly_name": "u5a_aic_5102_sp",
    },
    "REFA.DHT.AIC_5102.OP": {
        "drawing_tag": "AIC-5102",
        "suffix": "OP",
        "friendly_name": "u5a_aic_5102_op",
    },
}

# Canonical equipment-to-isolation-envelope partition for Unit 5A (matching TAR isolation-envelopes.json;
# P-5101A/B are split-boundary pumps spanning ENV-510-01 suction and ENV-510-02 discharge).
EQUIPMENT_TO_ISOLATION_ENVELOPES: dict[str, tuple[str, ...]] = {
    "FL-5101A": ("ENV-510-01",),
    "FL-5101B": ("ENV-510-01",),
    "D-5101": ("ENV-510-01",),
    "P-5101A": ("ENV-510-01", "ENV-510-02"),
    "P-5101B": ("ENV-510-01", "ENV-510-02"),
    "E-5101A": ("ENV-510-02",),
    "E-5101B": ("ENV-510-02",),
    "E-5101C": ("ENV-510-02",),
    "H-5101": ("ENV-510-02",),
    "R-5101": ("ENV-510-02",),
    "R-5102": ("ENV-510-02",),
    "A-5101": ("ENV-510-02",),
    "E-5102": ("ENV-510-02",),
    "D-5102": ("ENV-510-02",),
    "D-5104": ("ENV-510-03",),
    "C-5102": ("ENV-510-03",),
    "K-5101": ("ENV-510-03",),
    "D-5106": ("ENV-510-04",),
    "K-5102A": ("ENV-510-04",),
    "K-5102B": ("ENV-510-04",),
    "D-5103": ("ENV-510-05",),
    "P-5104A": ("ENV-510-05",),
    "P-5104B": ("ENV-510-05",),
    "C-5101": ("ENV-510-06",),
    "E-5103": ("ENV-510-06",),
    "D-5105": ("ENV-510-06",),
    "P-5102A": ("ENV-510-06",),
    "P-5102B": ("ENV-510-06",),
    "P-5103A": ("ENV-510-06",),
    "P-5103B": ("ENV-510-06",),
    "E-5104": ("ENV-510-06",),
}

# Pinned SHA-256 digests of the 10 Stage 1 and Stage 3 Unit 5A TAR documents and index.json
# from public aadehamid/tar-twin-frozen-worklist-demo@600a75cf51c33be71ad3b5b91c8e4bee5a33fa8b.
# Pinning prevents unpinned sibling checkout drift and keeps PPC reproducible both before and
# after TAR Step 5a moves the 10 binaries into data/upstream/unit5a-v1/context/documents/
# (while keeping data/scenario/documents/index.json in place; once vendored, the 10 binaries
# are PPC's exported copies verified byte-for-byte against these pinned 600a75cf digests).
PINNED_TAR_DOCUMENTS_INDEX_SHA256 = "6bcfce247525f310f17c01fdd35a338cea3c2c2bc84ea843db4b137da8c77783"
PINNED_TAR_STAGE1_STAGE3_SHA256: dict[str, str] = {
    "DOC-EML-01": "3c1a5c4d3a3793c09cd23d367ba30876bfa993f1eb7f5be2f647834dd17a119e",
    "DOC-EML-02": "ffc21370c58eaf9330669781184dae91bc6a84ed0c4d0e3a6fceb4c3a3618a77",
    "DOC-EML-03": "5c5d78a15aa3648832d070835fc2959375abfe097b705ab5f7c31418cd017855",
    "DOC-EML-04": "0c348d8753588783ea0516a13686241c9d14a0ed61b3dbfb5804a3a260cf9243",
    "DOC-PDF-01": "7f424e57a609e9ada05919d63c9ed9ac36f3eea3e0fb1ae4dd6111b534e38ab3",
    "DOC-PDF-02": "f1614e55a7bdde2eb5bda89dc1cb942953cbd25ce714ea6db24a463ed6770a9b",
    "DOC-PDF-03": "522284ba08e85ab7272689a4aa99eb0899c402446b45874efcad6a4bf2e93a52",
    "DOC-PDF-04": "d62ca179191ba2e3b5033154ebc96c968c40f5acce6d83bf41f216ff96302a9b",
    "DOC-PDF-05": "177d339f98c35a5c245a245deb1639f148c6222b86f5a57d5a345955b096963d",
    "DOC-CSV-01": "36d7ebd652259e6ff30b6698de8310cc3f92ca9a21ff63b8d377fb354230c875",
}


def resolve_tar_document_file(tar_documents_dir: Path, filename: str) -> Path:
    """Resolve a TAR Stage 1/3 document from either pre-Step-5a data/scenario/documents/ or post-Step-5a data/upstream/unit5a-v1/context/documents/."""
    direct = tar_documents_dir / filename
    if direct.is_file():
        return direct
    vendored = tar_documents_dir.resolve().parent.parent / "upstream" / "unit5a-v1" / "context" / "documents" / filename
    if vendored.is_file():
        return vendored
    raise FileNotFoundError(
        f"TAR document {filename!r} not found at {direct} or {vendored}"
    )


# Stage 2 PPC-018 artifacts (untouched bytes in observable R2) mapped onto Unit 5A P&ID entities.
STAGE2_PID_ENRICHMENT: dict[str, dict[str, Any]] = {
    "ART-U5A-01-REL": {
        "pid_sheets": ["510-PID-002", "510-PID-004"],
        "equipment_tags": ["R-5101", "R-5102", "D-5106"],
        "instrument_tags": ["FI-5101", "TT-5221", "TT-5202"],
        "isolation_envelopes": ["ENV-510-02", "ENV-510-04"],
        "ot_tags": ["REFA.DHT.FI_5101.PV", "REFA.DHT.TT_5221.PV", "REFA.DHT.TT_5202.PV"],
        "crosswalk_note": "M11 WABT aging trajectory (371.15 C toward 385.0 C EOR) governing R-5101 and R-5102 catalyst reload.",
    },
    "ART-U5A-02-PLOTLY": {
        "pid_sheets": ["510-PID-002", "510-PID-004"],
        "equipment_tags": ["R-5101", "R-5102", "D-5106"],
        "instrument_tags": ["FI-5101", "TT-5221", "TT-5202"],
        "isolation_envelopes": ["ENV-510-02", "ENV-510-04"],
        "ot_tags": ["REFA.DHT.FI_5101.PV", "REFA.DHT.TT_5221.PV", "REFA.DHT.TT_5202.PV"],
        "crosswalk_note": "Frozen self-contained Plotly WABT progression chart feeding R-5101/R-5102 TAR-5A-2028 catalyst scope.",
    },
    "ART-U5A-03-XLSX": {
        "pid_sheets": ["510-PID-002", "510-PID-005"],
        "equipment_tags": ["R-5101", "R-5102", "C-5101", "E-5104"],
        "instrument_tags": ["FI-5101", "AI-5102", "AIC-5102"],
        "isolation_envelopes": ["ENV-510-02", "ENV-510-06"],
        "ot_tags": ["REFA.DHT.FI_5101.PV", "REFA.DHT.AI_5102.PV", "REFA.DHT.AIC_5102.SP", "REFA.DHT.AIC_5102.OP"],
        "crosswalk_note": "Unit 5A outage-day ULSD-cap LP margin delta ($1,979,059.40/day) linked to Unit 5A reaction and ULSD stripping train.",
    },
    "ART-U5A-04-DECK": {
        "pid_sheets": ["510-PID-002", "510-PID-004", "510-PID-005"],
        "equipment_tags": ["R-5101", "R-5102", "E-5101A", "E-5101B", "E-5101C", "C-5101"],
        "instrument_tags": ["FI-5101", "AI-5102", "AIC-5102"],
        "isolation_envelopes": ["ENV-510-02", "ENV-510-06"],
        "ot_tags": ["REFA.DHT.FI_5101.PV", "REFA.DHT.AI_5102.PV"],
        "crosswalk_note": "May 2026 DEC-PPC-M11 scope-freeze deck initiating long-lead TAR-5A-2028 planning for Unit 5A.",
    },
    "ART-U5A-05-VTT": {
        "pid_sheets": ["510-PID-002", "510-PID-004"],
        "equipment_tags": ["R-5101", "R-5102", "K-5101", "D-5106"],
        "instrument_tags": ["FI-5101"],
        "isolation_envelopes": ["ENV-510-02", "ENV-510-03", "ENV-510-04"],
        "ot_tags": ["REFA.DHT.FI_5101.PV"],
        "crosswalk_note": "Leadership turnaround review transcript validating DEC-PPC-M11 gate criteria for Unit 5A reactors and H2 loop.",
    },
    "ART-U5A-06-EML": {
        "pid_sheets": ["510-PID-002", "510-PID-004", "510-PID-005"],
        "equipment_tags": ["R-5101", "R-5102", "E-5104"],
        "instrument_tags": ["FI-5101", "AI-5102", "AIC-5102"],
        "isolation_envelopes": ["ENV-510-02", "ENV-510-06"],
        "ot_tags": ["REFA.DHT.FI_5101.PV", "REFA.DHT.AI_5102.PV"],
        "crosswalk_note": "Operations and Maintenance sign-off on May 2026 DEC-PPC-M11 gate, feeding the 2027-2028 TAR-5A-2028 freeze workflow.",
    },
    "ART-U5A-07-PDF": {
        "pid_sheets": ["510-PID-001", "510-PID-002", "510-PID-004", "510-PID-005"],
        "equipment_tags": ["R-5101", "R-5102", "E-5101A", "E-5101B", "E-5101C", "D-5106", "E-5104"],
        "instrument_tags": ["FI-5101", "AI-5102", "AIC-5102"],
        "isolation_envelopes": ["ENV-510-02", "ENV-510-04", "ENV-510-06"],
        "ot_tags": ["REFA.DHT.FI_5101.PV", "REFA.DHT.AI_5102.PV", "REFA.DHT.AIC_5102.SP", "REFA.DHT.AIC_5102.OP"],
        "crosswalk_note": "June 2026 ADR-0079-aligned turnaround readiness executive brief bridging M11/M12 WABT to TAR-5A-2028.",
    },
    "ART-U5A-08-OTJSON": {
        "pid_sheets": ["510-PID-004", "510-PID-002", "510-PID-005"],
        "equipment_tags": ["D-5106", "R-5101", "R-5102", "E-5104"],
        "instrument_tags": ["FI-5101", "AI-5102", "AIC-5102"],
        "isolation_envelopes": ["ENV-510-02", "ENV-510-04", "ENV-510-06"],
        "ot_tags": ["REFA.DHT.FI_5101.PV", "REFA.DHT.AI_5102.PV", "REFA.DHT.AIC_5102.SP", "REFA.DHT.AIC_5102.OP"],
        "crosswalk_note": "Historian baseline binding REFA.DHT.FI_5101.PV (FI-5101 on 510-PID-004) and Unit 5A WABT/margin metrics.",
    },
}

# Logical timeline metadata for the 10 additive Stage 1 (2025 lookback) and Stage 3 (Sep 2027-Mar 2028)
# documents. `timestamp_basis` is explicitly `"logical"` across the bundle.
TAR_STAGE1_STAGE3_SPECS: dict[str, dict[str, Any]] = {
    "DOC-PDF-04": {
        "stage": 1,
        "decision_ids": ["TAR-5A-2025-LOOKBACK", "DEC-PPC-M11", "TAR-5A-2028-FREEZE"],
        "artifact_type": "turnaround_lookback_report",
        "artifact_family": "Maintenance/Reliability",
        "media_type": "application/pdf",
        "source_system": "tar_turnaround_management",
        "locator_kind": "page",
        "locator_reference": "page:1",
        "authored_at": "2025-05-15T14:00:00Z",
        "delivered_at": "2025-05-15T15:00:00Z",
        "allowed_roles": ["Planner", "Operator", "Shift Supervisor", "Risk Analyst", "Auditor"],
        "unit_wide_envelopes": True,
        "isolation_envelopes": ["ENV-510-01", "ENV-510-02", "ENV-510-03", "ENV-510-04", "ENV-510-05", "ENV-510-06"],
        "extra_ot_tags": ["REFA.DHT.FI_5101.PV"],
        "crosswalk_note": "2025 Phase 7 close-out report carrying 8 open temporary repairs (TR-510-01..TR-510-08) into TAR-5A-2028.",
    },
    "DOC-PDF-01": {
        "stage": 3,
        "decision_ids": ["TAR-5A-2028-FREEZE"],
        "artifact_type": "catalyst_eor_engineering_memo",
        "artifact_family": "Process/Engineering",
        "media_type": "application/pdf",
        "source_system": "tar_process_engineering",
        "locator_kind": "page",
        "locator_reference": "page:1",
        "authored_at": "2027-09-17T14:00:00Z",
        "delivered_at": "2027-09-17T15:00:00Z",
        "allowed_roles": ["Planner", "Operator", "Shift Supervisor", "Commercial Manager", "Risk Analyst", "Auditor"],
        "isolation_envelopes": ["ENV-510-02"],
        "extra_ot_tags": ["REFA.DHT.FI_5101.PV"],
        "crosswalk_note": "Sep 2027 catalyst EOR reload memo advancing May 2026 WABT (371.15 C) to 382.1 C approaching 385.0 C EOR.",
    },
    "DOC-PDF-02": {
        "stage": 3,
        "decision_ids": ["TAR-5A-2028-FREEZE"],
        "artifact_type": "exchanger_fouling_assessment",
        "artifact_family": "Maintenance/Reliability",
        "media_type": "application/pdf",
        "source_system": "tar_fixed_equipment",
        "locator_kind": "page",
        "locator_reference": "page:1",
        "authored_at": "2027-09-17T15:30:00Z",
        "delivered_at": "2027-09-17T16:30:00Z",
        "allowed_roles": ["Planner", "Operator", "Shift Supervisor", "Risk Analyst", "Auditor"],
        "isolation_envelopes": ["ENV-510-02"],
        "extra_ot_tags": [],
        "crosswalk_note": "Sep 2027 E-5101A/B/C Ebert-Panchal fouling report (13.3639 MW/shell, 40.0917 MW total) on 510-PID-002.",
    },
    "DOC-PDF-03": {
        "stage": 3,
        "decision_ids": ["TAR-5A-2028-FREEZE"],
        "artifact_type": "rbi_inspection_brief",
        "artifact_family": "Inspection/Integrity",
        "media_type": "application/pdf",
        "source_system": "tar_inspection_rbi",
        "locator_kind": "page",
        "locator_reference": "page:1",
        "authored_at": "2027-09-17T16:00:00Z",
        "delivered_at": "2027-09-17T17:00:00Z",
        "allowed_roles": ["Planner", "Operator", "Shift Supervisor", "Risk Analyst", "Auditor"],
        "isolation_envelopes": ["ENV-510-02", "ENV-510-03", "ENV-510-06"],
        "extra_ot_tags": [],
        "crosswalk_note": "Sep 2027 API 510/580-581 RBI brief linking HTHA/NH4HS/Amine SCC scope to D-5102, A-5101, C-5102, D-5105, PSV-5104/5105, and LT-5302.",
    },
    "DOC-EML-04": {
        "stage": 3,
        "decision_ids": ["TAR-5A-2028-FREEZE"],
        "artifact_type": "capital_gate_hold_email",
        "artifact_family": "Projects/Capital",
        "media_type": "message/rfc822",
        "source_system": "tar_capital_projects",
        "locator_kind": "message",
        "locator_reference": "message:<T18-T10-D5102-20271011091800@pearland-refinery.demo>",
        "authored_at": "2027-10-11T14:18:00Z",
        "delivered_at": "2027-10-11T14:20:00Z",
        "allowed_roles": ["Planner", "Commercial Manager", "Risk Analyst", "Auditor"],
        "isolation_envelopes": ["ENV-510-02", "ENV-510-06"],
        "extra_ot_tags": [],
        "crosswalk_note": "Oct 2027 T-18 capital gate hold for Tie-In T-10 at D-5102 (WR-5A-0198) missing IFC drawings.",
    },
    "DOC-PDF-05": {
        "stage": 3,
        "decision_ids": ["TAR-5A-2028-FREEZE"],
        "artifact_type": "drb_scope_challenge_minutes",
        "artifact_family": "Decision",
        "media_type": "application/pdf",
        "source_system": "tar_decision_review_board",
        "locator_kind": "page",
        "locator_reference": "page:1",
        "authored_at": "2027-11-05T18:00:00Z",
        "delivered_at": "2027-11-05T19:00:00Z",
        "allowed_roles": ["Planner", "Operator", "Shift Supervisor", "Commercial Manager", "Risk Analyst", "Auditor"],
        "isolation_envelopes": ["ENV-510-01", "ENV-510-02", "ENV-510-03", "ENV-510-04", "ENV-510-05", "ENV-510-06"],
        "extra_ot_tags": ["REFA.DHT.FI_5101.PV", "REFA.DHT.AI_5102.PV"],
        "crosswalk_note": "Nov 2027 DRB Phase 3 scope challenge minutes ($27.98M candidate vs $22.00M budget target).",
    },
    "DOC-EML-03": {
        "stage": 3,
        "decision_ids": ["TAR-5A-2028-FREEZE"],
        "artifact_type": "drb_downtime_rejection_email",
        "artifact_family": "Decision",
        "media_type": "message/rfc822",
        "source_system": "tar_decision_review_board",
        "locator_kind": "message",
        "locator_reference": "message:<DRB-DOWNTIME-20271108102600@pearland-refinery.demo>",
        "authored_at": "2027-11-08T16:26:00Z",
        "delivered_at": "2027-11-08T16:28:00Z",
        "allowed_roles": ["Planner", "Operator", "Shift Supervisor", "Risk Analyst", "Auditor"],
        "isolation_envelopes": ["ENV-510-01", "ENV-510-02", "ENV-510-03", "ENV-510-04", "ENV-510-05"],
        "extra_ot_tags": [],
        "crosswalk_note": "Nov 2027 DRB Downtime Test rejection screening out 4 online-executable work requests.",
    },
    "DOC-CSV-01": {
        "stage": 3,
        "decision_ids": ["TAR-5A-2028-FREEZE"],
        "artifact_type": "master_blinds_isolation_register",
        "artifact_family": "Operations/Isolation",
        "media_type": "text/csv",
        "source_system": "tar_isolation_planning",
        "locator_kind": "row",
        "locator_reference": "row:unit-5a-master-blinds-list.csv#1-112",
        # DOC-CSV-01 has no authored date in TAR index.json; assigned logical post-DRB pre-freeze date.
        "authored_at": "2027-11-15T15:00:00Z",
        "delivered_at": "2027-11-15T15:30:00Z",
        "allowed_roles": ["Planner", "Operator", "Shift Supervisor", "Risk Analyst", "Auditor"],
        "isolation_envelopes": ["ENV-510-01", "ENV-510-02", "ENV-510-03", "ENV-510-04", "ENV-510-05", "ENV-510-06"],
        "extra_ot_tags": [],
        "crosswalk_note": "Master blinds register mapping all 112 isolation boundary valves across ENV-510-01..ENV-510-06 (undated in pre-vendoring TAR index; logical pre-freeze timestamp assigned in unit5a-v1).",
    },
    "DOC-EML-02": {
        "stage": 3,
        "decision_ids": ["TAR-5A-2028-FREEZE"],
        "artifact_type": "late_discovery_scope_email",
        "artifact_family": "Maintenance/Reliability",
        "media_type": "message/rfc822",
        "source_system": "tar_rotating_equipment",
        "locator_kind": "message",
        "locator_reference": "message:<CR-5A-007-20280215084200@pearland-refinery.demo>",
        "authored_at": "2028-02-15T14:42:00Z",
        "delivered_at": "2028-02-15T14:44:00Z",
        "allowed_roles": ["Planner", "Operator", "Shift Supervisor", "Risk Analyst", "Auditor"],
        "isolation_envelopes": ["ENV-510-03"],
        "extra_ot_tags": [],
        "crosswalk_note": "Feb 2028 mandatory T-6 late discovery for K-5101 dry-gas seal cartridge (CR-5A-007) inside ENV-510-03 on 510-PID-004.",
    },
    "DOC-EML-01": {
        "stage": 3,
        "decision_ids": ["TAR-5A-2028-POST-FREEZE-CR"],
        "artifact_type": "post_freeze_change_request_email",
        "artifact_family": "Operations/ChangeControl",
        "media_type": "message/rfc822",
        "source_system": "tar_operations",
        "locator_kind": "message",
        "locator_reference": "message:<CR-5A-LIVE-N3-20280327140500@pearland-refinery.demo>",
        "authored_at": "2028-03-27T19:05:00Z",
        "delivered_at": "2028-03-27T19:07:00Z",
        "allowed_roles": ["Planner", "Operator", "Shift Supervisor", "Risk Analyst", "Auditor"],
        "isolation_envelopes": ["ENV-510-06"],
        "extra_ot_tags": ["REFA.DHT.AI_5102.PV", "REFA.DHT.AIC_5102.SP", "REFA.DHT.AIC_5102.OP"],
        "crosswalk_note": "Mar 2028 post-freeze scope request for Product Stripper C-5101 Nozzle N3 inside ENV-510-06 on 510-PID-005.",
    },
}


def validate_isolation_envelopes_for_equipment(
    *,
    doc_id: str,
    equipment_tags: Sequence[str],
    declared_envelopes: Sequence[str],
    unit_wide_envelopes: bool = False,
) -> None:
    """Enforce exact two-way equipment-to-isolation-envelope parity (or full 6-envelope coverage for unit-wide docs)."""
    declared = set(declared_envelopes)
    all_envelopes = {f"ENV-510-{i:02d}" for i in range(1, 7)}
    invalid = sorted(declared - all_envelopes)
    if invalid:
        raise ValueError(f"{doc_id}: unknown isolation_envelopes {invalid}")
    required: set[str] = set()
    for tag in equipment_tags:
        required.update(EQUIPMENT_TO_ISOLATION_ENVELOPES.get(tag, ()))
    missing = sorted(required - declared)
    if missing:
        raise ValueError(
            f"{doc_id}: isolation_envelopes {sorted(declared)} missing envelopes {missing} "
            f"required by equipment_tags {list(equipment_tags)}"
        )
    if unit_wide_envelopes:
        if declared != all_envelopes:
            raise ValueError(f"{doc_id}: unit-wide doc must declare all 6 envelopes, got {sorted(declared)}")
    else:
        extra = sorted(declared - required)
        if extra:
            raise ValueError(
                f"{doc_id}: isolation_envelopes {sorted(declared)} includes extra envelopes {extra} "
                f"not backed by equipment_tags {list(equipment_tags)}"
            )


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _parse_iso_utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def _format_iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _slugify_equipment_class(raw_cls: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "_", raw_cls.strip().lower()).strip("_")
    return cleaned or "equipment"


def _opc_tag_for_drawing_tag(drawing_tag: str, suffix: str = "PV") -> str:
    return f"REFA.DHT.{drawing_tag.replace('-', '_')}.{suffix}"


def _drawing_tag_from_opc_tag(opc_tag: str) -> tuple[str, str]:
    parts = opc_tag.split(".")
    if len(parts) != 4 or parts[0] != "REFA" or parts[1] != "DHT":
        raise ValueError(f"Unit 5A OPC tag {opc_tag!r} violates REFA.DHT.<TAG_UNDERSCORE>.<SUFFIX>")
    suffix = parts[3]
    if suffix not in {"PV", "SP", "OP"}:
        raise ValueError(f"Unsupported Unit 5A OPC tag suffix {suffix!r} on {opc_tag!r}")
    return parts[2].replace("_", "-"), suffix


def project_native_observation_for_ice(
    opc_tag: str,
    native_value: float,
    native_unit: str,
) -> tuple[float, str]:
    """Convert one Unit 5A native OT reading into the ICE `ice-contracts-v1.2.0` input unit.

    Frozen `ice-contracts-v1.2.0` (`units.yaml` 13 codes, `raw_representation="eu_float"`,
    `scale=None`) performs no `ppmw` scaling itself; PPC's pre-ICE publisher projection
    applies the exact `* 1e-4` factor for all 29 `ppmw` tags (`0..30 ppmw -> 0.0..0.003% P1`)
    while passing `bar`, `degC`, `bbl/h`, `t/day`, and `pct` readings through unchanged so
    ICE applies its native UNECE Rec 20 conversions (`BAR->KPA`, `J62->MQH`, `L71->KGS`).
    """
    if native_unit not in UNIT5A_TO_ICE_UNIT:
        raise ValueError(f"Unsupported Unit 5A native unit {native_unit!r} for {opc_tag!r}")
    source_unit, _canonical_unit, factor = UNIT5A_TO_ICE_UNIT[native_unit]
    return float(native_value) * factor, source_unit


def _git_head_commit(repo_dir: Path = REPO_ROOT) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def build_unit5a_ice_mapping_dict(
    plant_dir: Path,
    *,
    ot_tags_v2_path: Path = OT_TAGS_V2_PATH,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Project all 143 Unit 5A P&ID instruments into an ICE `mapping-contracts-v1.2.0` mapping table.

    Returns `(mapping_table_dict, projection_summary)`.
    """
    master = json.loads((plant_dir / "equipment-master.json").read_text(encoding="utf-8"))
    ot_doc = yaml.safe_load(ot_tags_v2_path.read_text(encoding="utf-8"))

    q_enc = ot_doc["quality_encoding"]
    status_map = {
        str(q_enc["good"]): "Good",
        str(q_enc["uncertain"]): "Uncertain",
        str(q_enc["bad"]): "Bad",
    }
    ot_by_tag_id = {str(t["tag_id"]): t for t in ot_doc["tags"] if str(t.get("equipment_id")) == "5A"}
    if set(ot_by_tag_id.keys()) != set(PPC_FROZEN_UNIT5A_OT_BRIDGE.keys()):
        raise ValueError(
            f"Frozen Unit 5A OT tags mismatch: found={sorted(ot_by_tag_id.keys())} "
            f"expected={sorted(PPC_FROZEN_UNIT5A_OT_BRIDGE.keys())}"
        )

    eq_by_tag = {str(e["tag"]): e for e in master["major_equipment"]}
    inst_by_tag = {str(i["tag"]): i for i in master["instruments"]}
    if len(inst_by_tag) != 143:
        raise ValueError(f"Expected 143 instruments in plant/equipment-master.json, got {len(inst_by_tag)}")

    metrics: list[dict[str, Any]] = []
    ppmw_projected_tags: list[str] = []
    opc_to_drawing: dict[str, str] = {}

    def _make_metric(
        *,
        friendly_name: str,
        opc_tag: str,
        drawing_tag: str,
        suffix: str,
        parent_tag: str,
        sheet: str,
        native_unit: str,
        sample_seconds: int,
        lineage: str,
        description: str,
    ) -> dict[str, Any]:
        if native_unit not in UNIT5A_TO_ICE_UNIT:
            raise ValueError(f"Unsupported Unit 5A native unit {native_unit!r} on {opc_tag}")
        if parent_tag not in eq_by_tag:
            raise ValueError(f"Instrument {drawing_tag!r} parent_tag {parent_tag!r} not in major_equipment")
        derived_drawing, derived_suffix = _drawing_tag_from_opc_tag(opc_tag)
        if derived_drawing != drawing_tag or derived_suffix != suffix:
            raise ValueError(
                f"Tag bridge mismatch for {opc_tag!r}: derived ({derived_drawing}, {derived_suffix}) "
                f"!= expected ({drawing_tag}, {suffix})"
            )

        source_unit, canonical_unit, _factor = UNIT5A_TO_ICE_UNIT[native_unit]
        if native_unit == "ppmw":
            ppmw_projected_tags.append(opc_tag)
            unit_note = (
                "Native unit is ppmw; PPC pre-ICE publisher projection (project_native_observation_for_ice) "
                "applies factor 1e-4 before ICE ingestion (0-30 ppmw -> 0.0-0.003% P1) because frozen "
                "ice-contracts-v1.2.0 carries source_unit='P1' with scale=None and performs no ppmw scaling. "
                "Native ppmw stays unchanged in refinery_a_ot_tags_v2.yaml, equipment-master.json, and process-basis.json."
            )
        else:
            unit_note = f"Native unit {native_unit} ({source_unit}) conformed by ICE to UNECE {canonical_unit}."

        eq_meta = eq_by_tag[parent_tag]
        eq_cls = _slugify_equipment_class(str(eq_meta["equipment_class"]))
        opc_to_drawing[opc_tag] = drawing_tag

        return {
            "friendly_name": friendly_name,
            "source_dataset": "ppc_unit5a_pid_ot",
            "drawing_tag": drawing_tag,
            "parent_equipment": parent_tag,
            "drawing_provenance": "drawing",
            "enterprise": "pearland-petroleum",
            "area": "area-hydrotreating",
            "production_unit": "dht-5a",
            "equipment_class": eq_cls,
            "equipment_id": parent_tag,
            "sparkplug_metric_path": f"{parent_tag}/{drawing_tag}_{suffix}",
            "unit": canonical_unit,
            "source_cadence": f"{int(sample_seconds)}s",
            "interpolation_type": "step" if suffix == "SP" else "linear",
            "governance": {
                "owner": "refinery-a-ot",
                "definition": f"Unit 5A P&ID instrument {drawing_tag} ({description}, OPC {opc_tag}, sheet {sheet}). {unit_note}",
                "lineage": lineage,
            },
            "sites": [
                {
                    "site_id": "refinery_a",
                    "plc_vendor": "opc-ua",
                    "plc_tag": opc_tag,
                    "raw_representation": "eu_float",
                    "source_unit": source_unit,
                    "scale": None,
                    "quality_map": {
                        "protocol": "opcua",
                        "default_clean": "Good",
                        "status_map": dict(status_map),
                    },
                }
            ],
        }

    # 1. Emit the 4 frozen PPC Unit 5A OT tags first (many-to-one bridge onto FI-5101, AI-5102, AIC-5102)
    frozen_drawing_tags: set[str] = set()
    for opc_tag in sorted(PPC_FROZEN_UNIT5A_OT_BRIDGE.keys()):
        bridge = PPC_FROZEN_UNIT5A_OT_BRIDGE[opc_tag]
        drawing_tag = bridge["drawing_tag"]
        suffix = bridge["suffix"]
        frozen_drawing_tags.add(drawing_tag)
        inst = inst_by_tag[drawing_tag]
        ot_meta = ot_by_tag_id[opc_tag]
        metrics.append(
            _make_metric(
                friendly_name=bridge["friendly_name"],
                opc_tag=opc_tag,
                drawing_tag=drawing_tag,
                suffix=suffix,
                parent_tag=str(inst["parent_tag"]),
                sheet=str(inst["sheet"]),
                native_unit=str(ot_meta["native_unit"]),
                sample_seconds=int(ot_meta["sample_seconds"]),
                lineage=(
                    f"fixtures/golden/refinery_a_ot_tags_v2.yaml#{opc_tag};"
                    f"plant/dexpi/{inst['sheet']}.xml#{drawing_tag}"
                ),
                description=str(ot_meta.get("property") or inst["description"]),
            )
        )

    # 2. Emit all remaining 140 P&ID instruments deterministically so every TAR P&ID instrument works in ICE
    for inst in sorted(master["instruments"], key=lambda r: str(r["tag"])):
        drawing_tag = str(inst["tag"])
        if drawing_tag in frozen_drawing_tags:
            continue
        opc_tag = _opc_tag_for_drawing_tag(drawing_tag, "PV")
        friendly_name = f"u5a_{drawing_tag.lower().replace('-', '_')}_pv"
        metrics.append(
            _make_metric(
                friendly_name=friendly_name,
                opc_tag=opc_tag,
                drawing_tag=drawing_tag,
                suffix="PV",
                parent_tag=str(inst["parent_tag"]),
                sheet=str(inst["sheet"]),
                native_unit=str(inst["unit"]),
                sample_seconds=60,
                lineage=f"plant/dexpi/{inst['sheet']}.xml#{drawing_tag};plant/equipment-master.json#{drawing_tag}",
                description=str(inst["description"]),
            )
        )

    mapping_table = {
        "schema_version": "1.0.0",
        "contract_release": "mapping-contracts-v1.2.0",
        "metrics": metrics,
    }
    summary = {
        "total_ice_metrics": len(metrics),
        "unique_drawing_tags": len({m["drawing_tag"] for m in metrics}),
        "frozen_ppc_ot_tags": sorted(PPC_FROZEN_UNIT5A_OT_BRIDGE.keys()),
        "ppmw_projected_tags": sorted(ppmw_projected_tags),
        "ppmw_to_p1_factor": 1e-4,
        "many_to_one_bridges": {
            "AIC-5102": ["REFA.DHT.AIC_5102.OP", "REFA.DHT.AIC_5102.SP"],
        },
        "opc_to_drawing": opc_to_drawing,
    }
    return mapping_table, summary


def write_unit5a_ot_slice(
    plant_dir: Path,
    ot_dir: Path,
    *,
    ot_tags_v2_path: Path = OT_TAGS_V2_PATH,
) -> dict[str, Any]:
    """Generate and write `ot/unit5a-ice-mapping.yaml` deterministically."""
    ot_dir.mkdir(parents=True, exist_ok=True)
    mapping_table, summary = build_unit5a_ice_mapping_dict(plant_dir, ot_tags_v2_path=ot_tags_v2_path)
    yaml_text = yaml.safe_dump(mapping_table, sort_keys=False, allow_unicode=False, width=120)
    out_path = ot_dir / "unit5a-ice-mapping.yaml"
    raw = yaml_text.encode("utf-8")
    out_path.write_bytes(raw)
    return {
        "files": {
            "ot/unit5a-ice-mapping.yaml": {
                "sha256": _sha256_bytes(raw),
                "bytes": len(raw),
            }
        },
        "summary": summary,
    }


def _load_stage2_catalog_rows() -> dict[str, dict[str, Any]]:
    data = json.loads(gzip.decompress(PPC018_CATALOG_INDEX_PATH.read_bytes()).decode("utf-8"))
    rows = {
        str(r["artifact_id"]): r
        for r in data["documents"]
        if str(r.get("artifact_id", "")).startswith("ART-U5A-")
    }
    if len(rows) != 8:
        raise ValueError(f"Expected 8 ART-U5A-* Stage 2 rows in {PPC018_CATALOG_INDEX_PATH}, got {len(rows)}")
    return rows


def fetch_stage2_artifacts_from_observable_r2(
    *,
    r2_env_path: Path = STANDARD_R2_ENV_PATH,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, bytes]]:
    """Fetch untouched Stage 2 `ART-U5A-*` manifests, evidence items, and bytes from observable R2.

    Uses ONLY `~/.config/ppc/r2-standard.env` against `pearland-petroleum-corp` (never hidden).
    Verifies every manifest against committed `ppc018_unstructured_corpus_evidence.json` and every
    downloaded binary against its `ArtifactManifest` byte size and SHA-256.
    """
    if not r2_env_path.is_file():
        raise FileNotFoundError(f"Observable R2 credential file not found: {r2_env_path}")

    corpus_ev = json.loads(PPC018_CORPUS_EVIDENCE_PATH.read_text(encoding="utf-8"))
    expected_manifests = corpus_ev["r2_publication"]["observable_manifest_hashes"]

    env = load_env_file(r2_env_path)
    client = make_r2_client(env)

    def _get_verified_manifest(name: str) -> list[dict[str, Any]]:
        key = f"{PPC018_MANIFEST_PREFIX}/{name}"
        raw = client.get_object(Bucket=OBSERVABLE_BUCKET, Key=key)["Body"].read()
        actual_sha = _sha256_bytes(raw)
        exp_sha = str(expected_manifests[key])
        if actual_sha != exp_sha:
            raise ValueError(f"R2 manifest {key} SHA-256 {actual_sha} != committed {exp_sha}")
        return json.loads(raw.decode("utf-8"))

    all_manifests = _get_verified_manifest("artifact_manifests.json")
    all_evidence = _get_verified_manifest("evidence_items.json")

    stage2_manifests = {
        str(m["artifact_id"]): m
        for m in all_manifests
        if str(m.get("artifact_id", "")).startswith("ART-U5A-")
    }
    stage2_evidence = {
        str(e["artifact_id"]): e
        for e in all_evidence
        if str(e.get("artifact_id", "")).startswith("ART-U5A-")
    }
    if len(stage2_manifests) != 8 or len(stage2_evidence) != 8:
        raise ValueError(
            f"Expected 8 Stage 2 manifests & evidence items in R2, got "
            f"{len(stage2_manifests)} and {len(stage2_evidence)}"
        )

    stage2_bytes: dict[str, bytes] = {}
    prefix = f"r2://{OBSERVABLE_BUCKET}/"
    for art_id in sorted(stage2_manifests.keys()):
        man = stage2_manifests[art_id]
        uri = str(man["uri"])
        if not uri.startswith(prefix) or "hidden" in uri.lower():
            raise ValueError(f"Unsafe or non-observable Stage 2 URI: {uri!r}")
        key = uri[len(prefix) :]
        raw = client.get_object(Bucket=OBSERVABLE_BUCKET, Key=key)["Body"].read()
        if len(raw) != int(man["byte_size"]) or _sha256_bytes(raw) != str(man["sha256"]):
            raise ValueError(
                f"Stage 2 artifact {art_id} R2 bytes disagree with manifest "
                f"(size={len(raw)} vs {man['byte_size']}, sha={_sha256_bytes(raw)} vs {man['sha256']})"
            )
        stage2_bytes[art_id] = raw

    return stage2_manifests, stage2_evidence, stage2_bytes


def _classify_plant_tags(
    tags: list[str],
    *,
    eq_by_tag: Mapping[str, Mapping[str, Any]],
    inst_by_tag: Mapping[str, Mapping[str, Any]],
    psv_by_tag: Mapping[str, Mapping[str, Any]],
    valve_by_tag: Mapping[str, Mapping[str, Any]],
    pipe_by_num: Mapping[str, Mapping[str, Any]],
) -> dict[str, list[str]]:
    """Resolve raw tag strings from TAR document metadata against Unit 5A `equipment-master.json`."""
    sheets: set[str] = set()
    equipment: set[str] = set()
    instruments: set[str] = set()
    psvs: set[str] = set()
    valves: set[str] = set()
    pipes: set[str] = set()
    unresolved: list[str] = []

    for tag in tags:
        if tag in eq_by_tag:
            equipment.add(tag)
            sheets.add(str(eq_by_tag[tag]["sheet"]))
        elif tag in inst_by_tag:
            instruments.add(tag)
            sheets.add(str(inst_by_tag[tag]["sheet"]))
            parent = str(inst_by_tag[tag]["parent_tag"])
            if parent in eq_by_tag:
                equipment.add(parent)
                sheets.add(str(eq_by_tag[parent]["sheet"]))
        elif tag in psv_by_tag:
            psvs.add(tag)
            sheets.add(str(psv_by_tag[tag]["sheet"]))
            prot = str(psv_by_tag[tag]["protects_tag"])
            if prot in eq_by_tag:
                equipment.add(prot)
                sheets.add(str(eq_by_tag[prot]["sheet"]))
        elif tag in valve_by_tag:
            valves.add(tag)
            sheets.add(str(valve_by_tag[tag]["sheet"]))
        elif tag in pipe_by_num:
            pipes.add(tag)
            sheets.add(str(pipe_by_num[tag]["sheet"]))
        else:
            unresolved.append(tag)

    if unresolved:
        raise ValueError(f"Document references tags absent from plant/equipment-master.json: {unresolved}")

    return {
        "pid_sheets": sorted(sheets),
        "equipment_tags": sorted(equipment),
        "instrument_tags": sorted(instruments),
        "psv_tags": sorted(psvs),
        "valve_tags": sorted(valves),
        "piping_line_numbers": sorted(pipes),
    }


def write_unit5a_context_slice(
    plant_dir: Path,
    ot_summary: Mapping[str, Any],
    context_dir: Path,
    *,
    tar_documents_dir: Path,
    r2_env_path: Path = STANDARD_R2_ENV_PATH,
    stage2_payloads: tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, bytes]] | None = None,
) -> dict[str, Any]:
    """Build `context/` (`documents/`, `artifact-manifest.json`, `evidence-items.json`, `timeline-crosswalk.json`)."""
    docs_out_dir = context_dir / "documents"
    docs_out_dir.mkdir(parents=True, exist_ok=True)

    master = json.loads((plant_dir / "equipment-master.json").read_text(encoding="utf-8"))
    eq_by_tag = {str(e["tag"]): e for e in master["major_equipment"]}
    inst_by_tag = {str(i["tag"]): i for i in master["instruments"]}
    psv_by_tag = {str(p["tag"]): p for p in master["psvs"]}
    valve_by_tag = {str(v["tag"]): v for v in master["valves"]}
    pipe_by_num = {str(p["line_number"]): p for p in master["piping_segments"]}
    valid_sheets = {f"510-PID-{i:03d}" for i in range(1, 6)}
    valid_ot_tags = set(ot_summary["opc_to_drawing"].keys())

    if stage2_payloads is None:
        stage2_manifests, stage2_evidence, stage2_bytes = fetch_stage2_artifacts_from_observable_r2(
            r2_env_path=r2_env_path
        )
    else:
        stage2_manifests, stage2_evidence, stage2_bytes = stage2_payloads

    stage2_catalog = _load_stage2_catalog_rows()

    tar_index_bytes = (tar_documents_dir / "index.json").read_bytes()
    tar_index_sha = _sha256_bytes(tar_index_bytes)
    if tar_index_sha != PINNED_TAR_DOCUMENTS_INDEX_SHA256:
        raise ValueError(
            f"TAR documents/index.json SHA-256 ({tar_index_sha}) != pinned "
            f"{PINNED_TAR_DOCUMENTS_INDEX_SHA256}"
        )
    tar_index = json.loads(tar_index_bytes.decode("utf-8"))
    tar_docs_by_id = {str(d["id"]): d for d in tar_index["documents"]}
    if set(tar_docs_by_id.keys()) != set(TAR_STAGE1_STAGE3_SPECS.keys()):
        raise ValueError(
            f"TAR documents index IDs {sorted(tar_docs_by_id.keys())} != expected "
            f"{sorted(TAR_STAGE1_STAGE3_SPECS.keys())}"
        )

    artifact_manifests: list[dict[str, Any]] = []
    evidence_items: list[dict[str, Any]] = []
    crosswalk_docs: list[dict[str, Any]] = []
    written_files: dict[str, dict[str, Any]] = {}

    def _validate_pid_bindings(
        bindings: Mapping[str, list[str]],
        doc_id: str,
        *,
        unit_wide_envelopes: bool = False,
    ) -> None:
        for sheet in bindings["pid_sheets"]:
            if sheet not in valid_sheets:
                raise ValueError(f"{doc_id}: invalid P&ID sheet {sheet!r}")
        for tag in bindings["equipment_tags"]:
            if tag not in eq_by_tag:
                raise ValueError(f"{doc_id}: invalid equipment tag {tag!r}")
        for tag in bindings["instrument_tags"]:
            if tag not in inst_by_tag:
                raise ValueError(f"{doc_id}: invalid instrument tag {tag!r}")
        for tag in bindings["psv_tags"]:
            if tag not in psv_by_tag:
                raise ValueError(f"{doc_id}: invalid PSV tag {tag!r}")
        for tag in bindings["valve_tags"]:
            if tag not in valve_by_tag:
                raise ValueError(f"{doc_id}: invalid valve tag {tag!r}")
        for line in bindings["piping_line_numbers"]:
            if line not in pipe_by_num:
                raise ValueError(f"{doc_id}: invalid piping line {line!r}")
        for ot_tag in bindings["ot_tags"]:
            if ot_tag not in valid_ot_tags:
                raise ValueError(f"{doc_id}: invalid OT tag {ot_tag!r}")
        validate_isolation_envelopes_for_equipment(
            doc_id=doc_id,
            equipment_tags=bindings["equipment_tags"],
            declared_envelopes=bindings.get("isolation_envelopes") or [],
            unit_wide_envelopes=unit_wide_envelopes,
        )

    def _validate_monotonic_timestamps(ts: Mapping[str, str], doc_id: str) -> None:
        authored = _parse_iso_utc(ts["authored_at"])
        effective = _parse_iso_utc(ts["effective_from"])
        recorded = _parse_iso_utc(ts["recorded_at"])
        published = _parse_iso_utc(ts["published_at"])
        delivered = _parse_iso_utc(ts["delivered_at"])
        ingested = _parse_iso_utc(ts["ingested_at"])
        if not (authored <= effective <= recorded <= published <= delivered):
            raise ValueError(f"{doc_id}: non-monotonic pre-ingestion timestamps {ts}")
        if ingested < delivered + timedelta(seconds=60):
            raise ValueError(f"{doc_id}: ingested_at must be >= delivered_at + 60s ({ts})")

    # Build Stage 1 (1 doc), Stage 2 (8 docs), and Stage 3 (9 docs) in canonical chronological order
    # 1) Stage 1 + Stage 3 from TAR observable documents
    for doc_id in sorted(
        TAR_STAGE1_STAGE3_SPECS.keys(),
        key=lambda d: (TAR_STAGE1_STAGE3_SPECS[d]["stage"], TAR_STAGE1_STAGE3_SPECS[d]["authored_at"], d),
    ):
        spec = TAR_STAGE1_STAGE3_SPECS[doc_id]
        tar_row = tar_docs_by_id[doc_id]
        filename = str(tar_row["filename"])
        src_path = resolve_tar_document_file(tar_documents_dir, filename)
        raw = src_path.read_bytes()
        sha = _sha256_bytes(raw)
        pinned_sha = PINNED_TAR_STAGE1_STAGE3_SHA256[doc_id]
        if sha != pinned_sha:
            raise ValueError(f"TAR document {doc_id} ({filename}) SHA-256 {sha} != pinned {pinned_sha}")
        if sha != str(tar_row["sha256"]):
            raise ValueError(f"TAR document {doc_id} ({filename}) SHA-256 {sha} != index {tar_row['sha256']}")

        out_doc = docs_out_dir / filename
        out_doc.write_bytes(raw)
        rel_doc = f"context/documents/{filename}"
        written_files[rel_doc] = {"sha256": sha, "bytes": len(raw)}

        authored_dt = _parse_iso_utc(spec["authored_at"])
        delivered_dt = _parse_iso_utc(spec["delivered_at"])
        ingested_dt = delivered_dt + timedelta(seconds=60)
        ts_six = {
            "authored_at": _format_iso_utc(authored_dt),
            "effective_from": _format_iso_utc(authored_dt),
            "recorded_at": _format_iso_utc(delivered_dt),
            "published_at": _format_iso_utc(delivered_dt),
            "delivered_at": _format_iso_utc(delivered_dt),
            "ingested_at": _format_iso_utc(ingested_dt),
        }
        _validate_monotonic_timestamps(ts_six, doc_id)

        classified = _classify_plant_tags(
            list(tar_row.get("equipment_tags") or []),
            eq_by_tag=eq_by_tag,
            inst_by_tag=inst_by_tag,
            psv_by_tag=psv_by_tag,
            valve_by_tag=valve_by_tag,
            pipe_by_num=pipe_by_num,
        )
        # Derive OT tags for every referenced instrument plus explicit extra_ot_tags
        derived_ot: set[str] = set(spec["extra_ot_tags"])
        for itag in classified["instrument_tags"]:
            inst_ot = inst_by_tag[itag].get("ot_tags") or []
            if inst_ot:
                derived_ot.update(str(t) for t in inst_ot)
            else:
                derived_ot.add(_opc_tag_for_drawing_tag(itag, "PV"))
        for ot_tag in list(derived_ot):
            dtag, _ = _drawing_tag_from_opc_tag(ot_tag)
            if dtag not in classified["instrument_tags"]:
                classified["instrument_tags"] = sorted(set(classified["instrument_tags"]) | {dtag})
                classified["pid_sheets"] = sorted(set(classified["pid_sheets"]) | {str(inst_by_tag[dtag]["sheet"])})

        pid_bindings = {
            **classified,
            "isolation_envelopes": list(spec["isolation_envelopes"]),
            "ot_tags": sorted(derived_ot),
        }
        _validate_pid_bindings(
            pid_bindings,
            doc_id,
            unit_wide_envelopes=bool(spec.get("unit_wide_envelopes", False)),
        )

        r2_uri = f"r2://{OBSERVABLE_BUCKET}/{UNIT5A_TAR_R2_PREFIX}/{filename}"
        prov = {
            "scenario_id": "TAR-5A-2028",
            "seed": 20261204,
            "generator_version": "ppc-unit5a-v1.0.0",
            "release_version": "1.0.0",
        }
        artifact_manifests.append(
            {
                "schema_version": "1.0.0",
                "artifact_id": doc_id,
                "artifact_type": spec["artifact_type"],
                "media_type": spec["media_type"],
                "uri": r2_uri,
                "sha256": sha,
                "byte_size": len(raw),
                "source_classification": "synthetic",
                "access_tier": "observable",
                "created_at": ts_six["authored_at"],
                "synthetic_provenance": prov,
            }
        )

        # Compact entity_refs: unit/site + decisions + P&ID sheets + equipment/PSV/instrument + OT tags
        entity_refs = sorted(
            set(
                ["SITE-REF-A", "5A", "TAR-5A-2028"]
                + list(spec["decision_ids"])
                + pid_bindings["pid_sheets"]
                + pid_bindings["equipment_tags"]
                + pid_bindings["instrument_tags"]
                + pid_bindings["psv_tags"]
                + pid_bindings["ot_tags"]
            )
        )
        excerpt_text = str(tar_row.get("preview_text") or tar_row["summary"])
        evidence_items.append(
            {
                "schema_version": "1.0.0",
                "evidence_id": f"EV-{doc_id}",
                "artifact_id": doc_id,
                "source_classification": "synthetic",
                "epistemic_status": "direct_evidence",
                "source_system": spec["source_system"],
                "locator": {
                    "locator_kind": spec["locator_kind"],
                    "reference": spec["locator_reference"],
                    "excerpt_sha256": _sha256_bytes(excerpt_text.encode("utf-8")),
                },
                "claim_text": f"{tar_row['title']}: {tar_row['summary']}",
                "entity_refs": entity_refs,
                "timestamps": {
                    "authored_at": ts_six["authored_at"],
                    "effective_from": ts_six["effective_from"],
                    "effective_to": None,
                    "recorded_at": ts_six["recorded_at"],
                    "ingested_at": ts_six["ingested_at"],
                    "published_at": ts_six["published_at"],
                },
                "synthetic_provenance": prov,
            }
        )

        crosswalk_docs.append(
            {
                "artifact_id": doc_id,
                "evidence_id": f"EV-{doc_id}",
                "stage": spec["stage"],
                "stage_label": "Stage 1 (2025 Lookback)" if spec["stage"] == 1 else "Stage 3 (2027-2028 TAR-5A-2028 Prep & Freeze)",
                "title": str(tar_row["title"]),
                "category": str(tar_row["category"]),
                "doc_type": str(tar_row["doc_type"]),
                "summary": str(tar_row["summary"]),
                "filename": filename,
                "local_path": f"documents/{filename}",
                "r2_uri": r2_uri,
                "sha256": sha,
                "byte_size": len(raw),
                "media_type": spec["media_type"],
                "source_classification": "synthetic",
                "access_tier": "observable",
                "timestamp_basis": "logical",
                "artifact_family": spec["artifact_family"],
                "allowed_roles": list(spec["allowed_roles"]),
                "decision_ids": list(spec["decision_ids"]),
                "work_request_ids": list(tar_row.get("work_request_ids") or []),
                "change_request_ids": list(tar_row.get("change_request_ids") or []),
                "timestamps": ts_six,
                "pid_bindings": pid_bindings,
                "crosswalk_note": spec["crosswalk_note"],
                "original_source": "tar_unit5a_turnaround_docs",
            }
        )

    # 2) Stage 2 (8 untouched PPC-018 artifacts linked to DEC-PPC-M11)
    for art_id in sorted(STAGE2_PID_ENRICHMENT.keys()):
        man = stage2_manifests[art_id]
        ev = stage2_evidence[art_id]
        cat = stage2_catalog[art_id]
        enrich = STAGE2_PID_ENRICHMENT[art_id]
        raw = stage2_bytes[art_id]
        filename = Path(str(cat["relative_path"])).name
        out_doc = docs_out_dir / filename
        out_doc.write_bytes(raw)
        rel_doc = f"context/documents/{filename}"
        written_files[rel_doc] = {"sha256": str(man["sha256"]), "bytes": int(man["byte_size"])}

        ts_six = dict(cat["timestamps"])
        _validate_monotonic_timestamps(ts_six, art_id)

        pid_bindings = {
            "pid_sheets": sorted(enrich["pid_sheets"]),
            "equipment_tags": sorted(enrich["equipment_tags"]),
            "instrument_tags": sorted(enrich["instrument_tags"]),
            "psv_tags": [],
            "valve_tags": [],
            "piping_line_numbers": [],
            "isolation_envelopes": sorted(enrich["isolation_envelopes"]),
            "ot_tags": sorted(enrich["ot_tags"]),
        }
        _validate_pid_bindings(pid_bindings, art_id)

        # Strictly preserve the 11 ECE ArtifactManifest fields
        artifact_manifests.append(
            {
                "schema_version": str(man["schema_version"]),
                "artifact_id": str(man["artifact_id"]),
                "artifact_type": str(man["artifact_type"]),
                "media_type": str(man["media_type"]),
                "uri": str(man["uri"]),
                "sha256": str(man["sha256"]),
                "byte_size": int(man["byte_size"]),
                "source_classification": str(man["source_classification"]),
                "access_tier": str(man["access_tier"]),
                "created_at": str(man["created_at"]),
                "synthetic_provenance": dict(man["synthetic_provenance"]),
            }
        )

        # Preserve untouched Stage 2 EvidenceItem fields and enrich entity_refs with P&ID/OT links
        merged_entity_refs = sorted(
            set(list(ev.get("entity_refs") or []))
            | set(cat.get("decision_ids") or [])
            | set(pid_bindings["pid_sheets"])
            | set(pid_bindings["equipment_tags"])
            | set(pid_bindings["instrument_tags"])
            | set(pid_bindings["ot_tags"])
        )
        evidence_items.append(
            {
                "schema_version": str(ev["schema_version"]),
                "evidence_id": str(ev["evidence_id"]),
                "artifact_id": str(ev["artifact_id"]),
                "source_classification": str(ev["source_classification"]),
                "epistemic_status": str(ev["epistemic_status"]),
                "source_system": str(ev["source_system"]),
                "locator": dict(ev["locator"]),
                "claim_text": str(ev["claim_text"]),
                "entity_refs": merged_entity_refs,
                "timestamps": dict(ev["timestamps"]),
                "synthetic_provenance": dict(ev["synthetic_provenance"]),
            }
        )

        crosswalk_docs.append(
            {
                "artifact_id": art_id,
                "evidence_id": str(ev["evidence_id"]),
                "stage": 2,
                "stage_label": "Stage 2 (May-Jun 2026 PPC Operational Gate, DEC-PPC-M11)",
                "title": str(cat["title"]),
                "category": str(cat["artifact_family"]),
                "doc_type": str(cat["file_format"]),
                "summary": str(ev["claim_text"]),
                "filename": filename,
                "local_path": f"documents/{filename}",
                "r2_uri": str(man["uri"]),
                "sha256": str(man["sha256"]),
                "byte_size": int(man["byte_size"]),
                "media_type": str(man["media_type"]),
                "source_classification": "synthetic",
                "access_tier": "observable",
                "timestamp_basis": "logical",
                "artifact_family": str(cat["artifact_family"]),
                "allowed_roles": list(cat["allowed_roles"]),
                "decision_ids": sorted(set(list(cat["decision_ids"]) + ["TAR-5A-2028-FREEZE"])),
                "work_request_ids": [],
                "change_request_ids": [],
                "timestamps": ts_six,
                "pid_bindings": pid_bindings,
                "crosswalk_note": enrich["crosswalk_note"],
                "original_source": "ppc018_observable_r2_untouched",
            }
        )

    # Sort all three lists consistently by (stage, ingested_at, artifact_id)
    order_key = {
        d["artifact_id"]: (d["stage"], d["timestamps"]["ingested_at"], d["artifact_id"])
        for d in crosswalk_docs
    }
    crosswalk_docs.sort(key=lambda d: order_key[d["artifact_id"]])
    artifact_manifests.sort(key=lambda m: order_key[m["artifact_id"]])
    evidence_items.sort(key=lambda e: order_key[e["artifact_id"]])

    # Build decision -> P&ID & OT crosswalk so ECE decisions map directly to P&IDs and OT tags
    decision_ids_ordered = [
        "TAR-5A-2025-LOOKBACK",
        "DEC-PPC-M11",
        "TAR-5A-2028-FREEZE",
        "TAR-5A-2028-POST-FREEZE-CR",
    ]
    decision_to_pid_crosswalk: dict[str, dict[str, Any]] = {}
    for dec_id in decision_ids_ordered:
        linked = [d for d in crosswalk_docs if dec_id in d["decision_ids"]]
        decision_to_pid_crosswalk[dec_id] = {
            "artifact_ids": [d["artifact_id"] for d in linked],
            "evidence_ids": [d["evidence_id"] for d in linked],
            "pid_sheets": sorted({s for d in linked for s in d["pid_bindings"]["pid_sheets"]}),
            "equipment_tags": sorted({t for d in linked for t in d["pid_bindings"]["equipment_tags"]}),
            "instrument_tags": sorted({t for d in linked for t in d["pid_bindings"]["instrument_tags"]}),
            "psv_tags": sorted({t for d in linked for t in d["pid_bindings"]["psv_tags"]}),
            "isolation_envelopes": sorted({e for d in linked for e in d["pid_bindings"]["isolation_envelopes"]}),
            "ot_tags": sorted({t for d in linked for t in d["pid_bindings"]["ot_tags"]}),
        }

    timeline_crosswalk = {
        "schema_version": "1.0.0",
        "bundle_id": "unit5a-v1",
        "unit_id": "5A",
        "facility_id": "SITE-REF-A",
        "provenance": "SYNTHETIC",
        "timestamp_basis": "logical",
        "document_count": len(crosswalk_docs),
        "stage_counts": {
            "stage_1_2025_lookback": sum(1 for d in crosswalk_docs if d["stage"] == 1),
            "stage_2_2026_ppc_gate": sum(1 for d in crosswalk_docs if d["stage"] == 2),
            "stage_3_2027_2028_tar_prep": sum(1 for d in crosswalk_docs if d["stage"] == 3),
        },
        "cutoffs": {
            "june_2026_dec_ppc_m11": {
                "as_of_utc": JUNE_2026_CUTOFF_UTC,
                "expected_admitted_count": 9,
                "expected_blocked_count": 9,
                "admitted_artifact_ids": [
                    d["artifact_id"]
                    for d in crosswalk_docs
                    if d["timestamps"]["ingested_at"] <= JUNE_2026_CUTOFF_UTC
                ],
                "blocked_artifact_ids": [
                    d["artifact_id"]
                    for d in crosswalk_docs
                    if d["timestamps"]["ingested_at"] > JUNE_2026_CUTOFF_UTC
                ],
            },
            "march_2028_tar_5a_freeze": {
                "as_of_utc": MARCH_2028_FREEZE_AT_UTC,
                "expected_admitted_count": 17,
                "expected_blocked_count": 1,
                "admitted_artifact_ids": [
                    d["artifact_id"]
                    for d in crosswalk_docs
                    if d["timestamps"]["ingested_at"] <= MARCH_2028_FREEZE_AT_UTC
                ],
                "blocked_artifact_ids": [
                    d["artifact_id"]
                    for d in crosswalk_docs
                    if d["timestamps"]["ingested_at"] > MARCH_2028_FREEZE_AT_UTC
                ],
            },
            "march_2028_tar_5a_cycle_close": {
                "as_of_utc": MARCH_2028_CUTOFF_UTC,
                "expected_admitted_count": 18,
                "expected_blocked_count": 0,
                "admitted_artifact_ids": [
                    d["artifact_id"]
                    for d in crosswalk_docs
                    if d["timestamps"]["ingested_at"] <= MARCH_2028_CUTOFF_UTC
                ],
                "blocked_artifact_ids": [
                    d["artifact_id"]
                    for d in crosswalk_docs
                    if d["timestamps"]["ingested_at"] > MARCH_2028_CUTOFF_UTC
                ],
            },
        },
        "may_2026_to_march_2028_bridge": (
            "Stage 2 (May-Jun 2026 DEC-PPC-M11) locks Unit 5A WABT aging (371.15 C M11 / 372.44 C M12 "
            "toward 385.0 C EOR at 1.80 C/1000h) and the $1,979,059.40/day ULSD-cap outage LP delta on "
            "untouched PPC-018 artifacts; Stage 3 (Sep 2027-Mar 2028 TAR-5A-2028) advances WABT to "
            "382.1 C and freezes the 200-WR turnaround scope across 510-PID-001..510-PID-005."
        ),
        "decision_to_pid_crosswalk": decision_to_pid_crosswalk,
        "documents": crosswalk_docs,
    }

    for fname, payload in (
        ("artifact-manifest.json", artifact_manifests),
        ("evidence-items.json", evidence_items),
        ("timeline-crosswalk.json", timeline_crosswalk),
    ):
        raw = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
        (context_dir / fname).write_bytes(raw)
        written_files[f"context/{fname}"] = {"sha256": _sha256_bytes(raw), "bytes": len(raw)}

    return {
        "files": written_files,
        "artifact_manifests": artifact_manifests,
        "evidence_items": evidence_items,
        "timeline_crosswalk": timeline_crosswalk,
    }


CONTAINER_SCAN_SUFFIXES: frozenset[str] = frozenset({".docx", ".xlsx", ".pptx", ".pdf", ".html"})


def compute_ci_context_metadata_summary() -> dict[str, Any]:
    """Compute CI-safe deterministic context timeline & Stage 2 metadata without external bytes."""
    stage2_catalog = _load_stage2_catalog_rows()
    stage1_count = sum(1 for s in TAR_STAGE1_STAGE3_SPECS.values() if s["stage"] == 1)
    stage2_count = len(stage2_catalog)
    stage3_count = sum(1 for s in TAR_STAGE1_STAGE3_SPECS.values() if s["stage"] == 3)

    ingested_by_id: dict[str, str] = {}
    decision_ids_by_id: dict[str, list[str]] = {}
    for doc_id, spec in TAR_STAGE1_STAGE3_SPECS.items():
        ingested_dt = _parse_iso_utc(spec["delivered_at"]) + timedelta(seconds=60)
        ingested_by_id[doc_id] = _format_iso_utc(ingested_dt)
        decision_ids_by_id[doc_id] = list(spec["decision_ids"])
    for art_id, cat in stage2_catalog.items():
        ingested_by_id[art_id] = str(cat["timestamps"]["ingested_at"])
        decision_ids_by_id[art_id] = sorted(set(list(cat["decision_ids"]) + ["TAR-5A-2028-FREEZE"]))

    def _admitted_at(cutoff: str) -> list[str]:
        return sorted(doc_id for doc_id, ts in ingested_by_id.items() if ts <= cutoff)

    return {
        "document_count": stage1_count + stage2_count + stage3_count,
        "stage_counts": {
            "stage_1_2025_lookback": stage1_count,
            "stage_2_2026_ppc_gate": stage2_count,
            "stage_3_2027_2028_tar_prep": stage3_count,
        },
        "cutoff_counts": {
            "june_2026_dec_ppc_m11": len(_admitted_at(JUNE_2026_CUTOFF_UTC)),
            "march_2028_tar_5a_freeze": len(_admitted_at(MARCH_2028_FREEZE_AT_UTC)),
            "march_2028_tar_5a_cycle_close": len(_admitted_at(MARCH_2028_CUTOFF_UTC)),
        },
        "decision_artifact_sets": {
            dec_id: sorted(d for d, decs in decision_ids_by_id.items() if dec_id in decs)
            for dec_id in (
                "TAR-5A-2025-LOOKBACK",
                "DEC-PPC-M11",
                "TAR-5A-2028-FREEZE",
                "TAR-5A-2028-POST-FREEZE-CR",
            )
        },
    }


def _scan_unit5a_file_for_leaks(path: Path, markers: tuple[str, ...]) -> tuple[list[str], str]:
    """Scan any unit5a-v1/ file fail-closed using `scan_observable_bytes_v2`.

    Returns `(marker_hits, scan_mode)` where `scan_mode` is either `"raw_bytes_v2"` or
    `"decompressed_container_v2"`.
    For PDFs, decompresses EVERY indirect PDF `StreamObject` (including non-page FlateDecode
    streams) and scans each decompressed stream plus extracted text and metadata through
    `scan_observable_bytes_v2`. For OOXML containers, scans every decompressed member's XML
    text/attributes through `scan_observable_bytes_v2` plus a full-byte marker sweep across
    all members. For HTML, scans visible HTML via `scan_observable_bytes_v2` plus a full
    UTF-8 marker sweep including `<script>` bodies.
    """
    raw = path.read_bytes()
    suffix = path.suffix.lower()
    hits: list[str] = []

    if suffix in {".docx", ".xlsx", ".pptx"}:
        extracted_parts: list[str] = []
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            for member in sorted(zf.namelist()):
                member_bytes = zf.read(member)
                lowered = member_bytes.decode("latin-1").lower()
                hits.extend(m for m in markers if m.lower() in lowered)
                if member.lower().endswith((".xml", ".rels")):
                    root = ET.fromstring(member_bytes)
                    for elem in root.iter():
                        if elem.text and elem.text.strip():
                            extracted_parts.append(elem.text.strip())
                        if elem.tail and elem.tail.strip():
                            extracted_parts.append(elem.tail.strip())
                        for attr_val in elem.attrib.values():
                            s = attr_val.strip()
                            if len(s) >= 2:
                                hits.extend(
                                    scan_observable_bytes_v2(s.encode("utf-8"), markers=markers)
                                )
                elif member.lower().endswith((".txt", ".csv")):
                    extracted_parts.append(member_bytes.decode("utf-8", errors="replace"))
        hits.extend(scan_observable_bytes_v2("\n".join(extracted_parts).encode("utf-8"), markers=markers))
        return sorted(set(hits)), "decompressed_container_v2"

    if suffix == ".pdf":
        reader = PdfReader(io.BytesIO(raw))
        extracted = "\n".join((page.extract_text() or "") for page in reader.pages)
        meta_text = json.dumps({k: str(v) for k, v in (reader.metadata or {}).items()}, sort_keys=True)
        hits.extend(scan_observable_bytes_v2((extracted + "\n" + meta_text).encode("utf-8"), markers=markers))
        # Decompress and scan EVERY PDF indirect StreamObject (catches hidden non-page FlateDecode streams).
        # Embedded TrueType/OpenType font binaries (/Length1 + TTF/OTF magic) get a direct marker sweep
        # instead of generic recursive decompression, while all content/data streams run full v2 scanning.
        seen_objs: set[tuple[int, int]] = set()
        for gen_num, entries in reader.xref.items():
            for obj_num in sorted(entries.keys()):
                key = (int(obj_num), int(gen_num))
                if key in seen_objs:
                    continue
                seen_objs.add(key)
                obj = reader.get_object(IndirectObject(int(obj_num), int(gen_num), reader))
                if isinstance(obj, StreamObject):
                    stream_bytes = obj.get_data()
                    is_embedded_font = obj.get("/Length1") is not None and stream_bytes.startswith(
                        (b"\x00\x01\x00\x00", b"OTTO", b"true")
                    )
                    if is_embedded_font:
                        lowered_font = stream_bytes.decode("latin-1").lower()
                        hits.extend(m for m in markers if m.lower() in lowered_font)
                    else:
                        hits.extend(scan_observable_bytes_v2(stream_bytes, markers=markers))
        lowered_raw = raw.decode("latin-1").lower()
        hits.extend(m for m in markers if m.lower() in lowered_raw)
        return sorted(set(hits)), "decompressed_container_v2"

    if suffix == ".html":
        text = raw.decode("utf-8")
        stripped = re.sub(r"<script\b[^>]*>.*?</script>", " ", text, flags=re.IGNORECASE | re.DOTALL)
        hits.extend(scan_observable_bytes_v2(stripped.encode("utf-8"), markers=markers))
        lowered_full = text.lower()
        hits.extend(m for m in markers if m.lower() in lowered_full)
        return sorted(set(hits)), "decompressed_container_v2"

    hits.extend(scan_observable_bytes_v2(raw, markers=markers))
    return sorted(set(hits)), "raw_bytes_v2"


def build_unit5a_v1_bundle(
    bundle_dir: Path,
    *,
    tar_documents_dir: Path,
    r2_env_path: Path = STANDARD_R2_ENV_PATH,
    ppc_source_commit: str | None = None,
    stage2_payloads: tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, bytes]] | None = None,
) -> dict[str, Any]:
    """Build complete `unit5a-v1/` bundle (`plant/`, `ot/`, `context/`, `bundle_manifest.json`) and leak-scan."""
    bundle_dir.mkdir(parents=True, exist_ok=True)
    plant_dir = bundle_dir / "plant"
    ot_dir = bundle_dir / "ot"
    context_dir = bundle_dir / "context"

    plant_build = build_unit5a_plant_slice(plant_dir)
    ot_build = write_unit5a_ot_slice(plant_dir, ot_dir)
    context_build = write_unit5a_context_slice(
        plant_dir,
        ot_build["summary"],
        context_dir,
        tar_documents_dir=tar_documents_dir,
        r2_env_path=r2_env_path,
        stage2_payloads=stage2_payloads,
    )

    all_files: dict[str, dict[str, Any]] = {}
    for rel, info in plant_build["files"].items():
        all_files[f"plant/{rel}"] = info
    all_files.update(ot_build["files"])
    all_files.update(context_build["files"])

    # Run zero-leak scan across EVERY file in plant/, ot/, and context/
    markers = v2_forbidden_observable_markers()
    leak_hits: list[dict[str, Any]] = []
    disk_files: list[str] = []
    raw_byte_v2_files = 0
    container_v2_files = 0
    for path in sorted(bundle_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(bundle_dir).as_posix()
        if rel == "bundle_manifest.json":
            continue
        disk_files.append(rel)
        found, mode = _scan_unit5a_file_for_leaks(path, markers=markers)
        if mode == "raw_bytes_v2":
            raw_byte_v2_files += 1
        else:
            container_v2_files += 1
        if found:
            leak_hits.append({"file": rel, "markers": found, "scan_mode": mode})
    if leak_hits:
        raise RuntimeError(f"scan_observable_bytes_v2 failed on unit5a-v1/ bundle: {leak_hits}")
    if sorted(all_files.keys()) != sorted(disk_files):
        raise RuntimeError(
            f"Bundle manifest file list disagrees with disk: "
            f"manifest_only={sorted(set(all_files) - set(disk_files))} "
            f"disk_only={sorted(set(disk_files) - set(all_files))}"
        )

    commit = ppc_source_commit or _git_head_commit(REPO_ROOT)
    bundle_manifest = {
        "schema_version": "1.0.0",
        "bundle_id": "unit5a-v1",
        "governing_adrs": ["ADR-0057", "ADR-0079", "ADR-0081"],
        "ppc_source_commit": commit,
        "provenance": "SYNTHETIC",
        "timestamp_basis": "logical",
        "contracts": {
            "edi": "structured-dexpi-v1.0.0",
            "ice": "ice-contracts-v1.2.0",
            "ece": "ece-contracts-v1.0.0",
            "pydexpi": "pydexpi==2.1.0",
        },
        "ot_unit_projection": {
            "enforcement": "ppc_pre_ice_projection_helper",
            "helper": "generators.unit5a_ot_context_bundle.project_native_observation_for_ice",
            "ice_scaling_behavior": "none (source_unit='P1', scale=None under frozen ice-contracts-v1.2.0)",
            "ppmw_to_p1_factor": ot_build["summary"]["ppmw_to_p1_factor"],
            "ppmw_projected_tags": ot_build["summary"]["ppmw_projected_tags"],
            "many_to_one_bridges": ot_build["summary"]["many_to_one_bridges"],
        },
        "zero_leak_scan": {
            "scanner": "scan_observable_bytes_v2",
            "raw_byte_v2_files": raw_byte_v2_files,
            "decompressed_container_v2_files": container_v2_files,
            "container_scan_scope": (
                "PDFs: all non-font indirect StreamObjects decompressed + page text + metadata via scan_observable_bytes_v2 "
                "(embedded /Length1 TTF/OTF font binaries receive direct case-insensitive marker sweep); "
                "OOXML (.docx/.xlsx/.pptx): all ZIP member XML text and attributes via scan_observable_bytes_v2 + full member byte sweep; "
                "HTML: visible DOM via scan_observable_bytes_v2 + full raw UTF-8 sweep including inline scripts."
            ),
            "scanned_files": len(disk_files),
            "leaks": 0,
        },
        "slice_counts": {
            "plant_files": len(plant_build["files"]),
            "ot_files": len(ot_build["files"]),
            "context_files": len(context_build["files"]),
            "total_files": len(all_files),
        },
        "files": {k: all_files[k] for k in sorted(all_files.keys())},
    }
    manifest_bytes = (json.dumps(bundle_manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")
    (bundle_dir / "bundle_manifest.json").write_bytes(manifest_bytes)
    return {
        "bundle_manifest": bundle_manifest,
        "bundle_manifest_sha256": _sha256_bytes(manifest_bytes),
        "plant_build": plant_build,
        "ot_build": ot_build,
        "context_build": context_build,
    }
