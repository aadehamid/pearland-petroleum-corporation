#!/usr/bin/env python3
"""Generate and verify the 12-slide PPC-DECK-001 newcomer presentation deck (HTML + PPTX).

Reads recorded metrics from committed evidence files and PPC-GUIDE-001 so slide
numbers stay synchronized with the repository. Produces two byte-reproducible deliverables:
  - docs/enterprise-architecture/08-implementation/PPC-DECK-001_System_Walkthrough_Deck.html
  - docs/enterprise-architecture/08-implementation/PPC-DECK-001_System_Walkthrough_Deck.pptx

Usage:
  python3 scripts/build_newcomer_deck.py --write
  python3 scripts/build_newcomer_deck.py --check
"""
from __future__ import annotations

import argparse
import hashlib
import html
import io
import json
import re
import sys
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PPC_ROOT = Path(__file__).resolve().parent.parent
if __package__ in (None, ""):
    sys.path.insert(0, str(PPC_ROOT))
from scripts.build_program_build_log import r6_record
from scripts.quint_checks import MODELS, MUTANTS

GUIDE_MD = (
    PPC_ROOT
    / "docs"
    / "enterprise-architecture"
    / "08-implementation"
    / "PPC-GUIDE-001_System_Walkthrough_and_Build_Story.md"
)
REVIEW_004_MD = (
    PPC_ROOT
    / "docs"
    / "enterprise-architecture"
    / "independent-review"
    / "PPC-REVIEW-004_Proof_Obligation_and_Validation_Register.md"
)
DECK_HTML = (
    PPC_ROOT
    / "docs"
    / "enterprise-architecture"
    / "08-implementation"
    / "PPC-DECK-001_System_Walkthrough_Deck.html"
)
DECK_PPTX = (
    PPC_ROOT
    / "docs"
    / "enterprise-architecture"
    / "08-implementation"
    / "PPC-DECK-001_System_Walkthrough_Deck.pptx"
)

CANONICAL_ZIP_DT = (2026, 1, 1, 0, 0, 0)
CANONICAL_PPTX_DT = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)


@dataclass(frozen=True)
class SlideSpec:
    number: int
    kicker: str
    title: str
    subtitle: str
    bullets: tuple[str, ...]
    cards: tuple[tuple[str, str], ...]
    svg_key: str
    speaker_notes: str


def _load_json(rel_path: str) -> dict[str, Any]:
    return json.loads((PPC_ROOT / rel_path).read_text(encoding="utf-8"))


def _outside_fences(text: str) -> list[str]:
    """Blank GFM fenced code blocks while preserving line indices."""
    out: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for line in text.splitlines():
        if fence_char is None:
            m = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
            if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
                fence_char = m.group(1)[0]
                fence_len = len(m.group(1))
                out.append("")
            else:
                out.append(line)
        else:
            if re.match(rf"^ {{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$", line):
                fence_char = None
                fence_len = 0
            out.append("")
    return out


def _count_po_register_statuses(po_text: str) -> tuple[int, int]:
    """Count (accepted_count, total_count) strictly from the Evidence status column of PPC-REVIEW-004."""
    total = 0
    accepted = 0
    lines = _outside_fences(po_text)
    start_idx = next(
        (idx + 1 for idx, line in enumerate(lines) if line.startswith("## 2. Proof-obligation register")),
        None,
    )
    if start_idx is None:
        raise ValueError("Missing section heading: ## 2. Proof-obligation register")
    in_table = False
    table_ended = False
    for line in lines[start_idx:]:
        if line.startswith("## "):
            break
        if re.match(r"^ {0,3}\|", line):
            if table_ended:
                raise ValueError(f"Disconnected table row after blank line in PO register: {line[:80]!r}")
            in_table = True
        elif in_table:
            table_ended = True
            continue
        if not re.match(r"^ {0,3}\|\s*`PO-[0-9]+[a-z]?`\s*\|", line):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 8:
            continue
        total += 1
        status_cell = cells[-1]
        if re.match(r"^\*{0,2}accepted(?:\s+with\s+conditions)?\*{0,2}\b", status_cell, flags=re.I):
            accepted += 1
    if total == 0:
        raise ValueError("No PO rows found in PPC-REVIEW-004 register")
    return accepted, total


def load_verified_metrics() -> dict[str, Any]:
    """Read recorded counts and digests from the archived evidence files."""
    r6 = _load_json("fixtures/golden/r6_provisional_qualification_evidence.json")
    ppc018 = _load_json("fixtures/golden/ppc018_unstructured_corpus_evidence.json")
    ece_replay = _load_json("fixtures/golden/ppc018_ece_live_replay_evidence.json")
    interop = _load_json("fixtures/golden/wp7a_sibling_runtime_interop_evidence.json")
    po_audit = _load_json("fixtures/golden/po01_po12b_verification_audit.json")
    guide_sha = hashlib.sha256(GUIDE_MD.read_bytes()).hexdigest()[:12]

    families = r6.get("verify_001_families") or {}
    if isinstance(families, dict):
        passed_families = sum(
            1 for v in families.values() if isinstance(v, dict) and v.get("passed") is True
        )
        total_families = len(families)
    else:
        passed_families = sum(
            1 for v in families if isinstance(v, dict) and v.get("passed") is True
        )
        total_families = len(families)

    upstream = r6["upstream_release_gate"]
    adapters = upstream["adapters"]
    if not isinstance(adapters, dict) or not adapters:
        raise ValueError("r6_provisional_qualification_evidence.json missing upstream_release_gate.adapters")
    approved_adapters = sum(
        1 for entry in adapters.values() if isinstance(entry, dict) and entry.get("approved_for_full_qualified") is True
    )
    total_adapters = len(adapters)

    po_text = REVIEW_004_MD.read_text(encoding="utf-8")
    po_accepted_total, po_register_total = _count_po_register_statuses(po_text)
    check_sh_text = (PPC_ROOT / "scripts" / "check.sh").read_text(encoding="utf-8")
    check_sh_sections = len(re.findall(r'^echo "== .+ =="', check_sh_text, flags=re.M))

    controls = MUTANTS

    return {
        "guide_sha12": guide_sha,
        "check_sh_sections": check_sh_sections,
        "quint_specs": len(MODELS),
        "quint_controls": len(controls),
        "r6_verdict": str(r6["qualification_verdict"]),
        "r6_families_passed": passed_families,
        "r6_families_total": total_families,
        "approved_adapters": approved_adapters,
        "total_adapters": total_adapters,
        "blocking_adapters": list(upstream["blocking_adapters"]),
        "po_accepted_total": po_accepted_total,
        "po_register_total": po_register_total,
        "corpus_docs": int(ppc018["corpus_summary"]["document_count"]),
        "corpus_formats": len(ppc018["corpus_summary"]["by_format"]),
        "corpus_families": len(ppc018["corpus_summary"]["by_family"]),
        "corpus_batches": int(ppc018["corpus_summary"]["batch_count"]),
        "corpus_decisions": int(ppc018["corpus_summary"]["decision_count"]),
        "corpus_xlsx_variance": int(ppc018["corpus_summary"]["xlsx_variance_formula_count"]),
        "corpus_r2_reconciled": int(
            ppc018["r2_publication"]["observable_prefix_reconciled_object_count"]
        ),
        "corpus_evidence_sha12": str(ppc018["evidence_sha256"])[:12],
        "ece_replay_date": datetime.fromisoformat(ece_replay["generated_at_utc"]).date().isoformat(),
        "ece_replay_controls": len(ece_replay["negative_control_probes"]),
        "ece_replay_cutoffs": int(ece_replay["ece_cutoff_replay_summary"]["total_cutoffs_evaluated"]),
        "ece_replay_ingested": int(
            ece_replay["ece_cutoff_replay_summary"]["unique_corpus_evidence_items_ingested_by_ece"]
        ),
        "ece_replay_negatives": sum(
            1 for v in ece_replay["negative_control_probes"].values() if v is True
        ),
        "interop_mutants_rejected": int(interop["total_negative_mutations_rejected"]),
        "interop_leaks": int(interop["total_observable_leaks"]),
        "po_owner_approved": int(po_audit["obligation_count"]),
        "po_owner_adr": str(po_audit["owner_signoff_adr"]),
    }


def build_slides(m: dict[str, Any]) -> list[SlideSpec]:
    """Build all 12 slides aligned to Section 8 of PPC-GUIDE-001 in plain active prose."""
    qualification = r6_record()
    replay = (
        f"The archived ECE replay on {m['ece_replay_date']} covered {m['ece_replay_ingested']} R2 files "
        f"across {m['ece_replay_cutoffs']} cutoffs. scripts/check.sh skips this network replay by default."
    )
    return [
        SlideSpec(
            number=1,
            kicker="Slide 1 of 12 | Purpose",
            title="Why Pearland Petroleum Corporation exists",
            subtitle=(
                "A fictional 180,000 bbl/day Gulf Coast refinery built as an executable "
                "enterprise laboratory."
            ),
            bullets=(
                "A refinery event crosses physical equipment, plant sensors, drawings, databases, planning models, contracts, KPIs, and human approvals.",
                "Static analytics demos hide delayed measurements, out-of-order lab corrections, duplicate messages, and incomplete data at decision time.",
                "PPC models fictional SITE-REF-A (13 tanks, 3 terminals, 12 customers) so every tool is tested against one consistent synthetic company.",
                "All internal PPC numbers are SYNTHETIC, DERIVED, ESTIMATED, or SCENARIO_ASSUMPTION. Only pinned NOAA, EIA, EPA, PHMSA, and Equinor datasets are OBSERVED.",
            ),
            cards=(
                ("180,000 bbl/day", "Nominal CDU charge at fictional Refinery A"),
                ("13 tanks | 3 terminals", "Houston Ship Channel, Beaumont, and Pasadena"),
                ("12 customers", "Commercial commitments tied to physical deliveries"),
                ("1 central question", "What changed, what is at risk, why, what to do, and what to learn"),
            ),
            svg_key="hero_overview",
            speaker_notes=(
                "Welcome everyone. Pearland Petroleum Corporation, or PPC, is a fictional North "
                "American downstream oil and gas company. Every internal capacity, tank, customer, "
                "and financial figure is synthetic. Only pinned public datasets from agencies such "
                "as NOAA, EIA, and Equinor are observed facts. We built PPC because single-table "
                "demos hide the hard parts of enterprise work: late lab results, duplicate messages, "
                "and missing data at decision time. PPC lets us test the full chain from a refinery "
                "compressor slowdown to an approved operating decision."
            ),
        ),
        SlideSpec(
            number=2,
            kicker="Slide 2 of 12 | Ecosystem design",
            title="PPC is the root world model for all sibling repositories",
            subtitle=(
                "Domain-neutral upstream tools feed PPC, and downstream apps consume observable projections without duplicating operational data."
            ),
            bullets=(
                "EPM (enterprise-performance-model) defines downstream business processes, KPI formulas, and semantic meaning.",
                "ICE (industrial-context-engineering) maps all 22 Refinery A OT tags into MQTT Sparkplug B and an ISA-95 Unified Namespace.",
                "EDI (engineering-drawing-intelligence) turns structured DEXPI engineering drawings into a versioned equipment topology graph.",
                "ECE (enterprise-context-engineering) packages time-bounded evidence into decision dossiers and scores AI answers without leaks.",
                "PPC is the root Refinery A world model (ADR-0082), supplying Unit 5A observable bundles (ADR-0081) and scoped ERPNext/OT modes to tar-twin-frozen-worklist-demo while keeping active blind keys in restricted R2.",
            ),
            cards=(
                ("EPM", "Process ontology and KPIs: World Model v2 pins release 1.0.1, v1 still waits for ds-business-process/1.0"),
                ("ICE v1.2.0", "22 of 22 OT tags mapped across 13 UNECE units"),
                ("EDI v1.0.0", "Structured DEXPI CFG-0 graph and M2 ledger"),
                ("ECE v1.0.0", "Cutoff decision dossiers and blind provenance rubric"),
            ),
            svg_key="five_repos",
            speaker_notes=(
                "PPC is the single root world model across the downstream capability repositories. "
                "EPM owns process and KPI definitions. ICE owns operational technology tag mapping and "
                "Sparkplug B telemetry. EDI owns engineering drawing topology. ECE owns evidence "
                "dossiers and blind evaluation. PPC runs those four disciplines against one synthetic "
                "refinery so sibling capabilities reinforce the same physics with no competing data copies. "
                "Downstream, tar-twin-frozen-worklist-demo consumes PPC's Unit 5A observable bundle "
                "and scoped local or projected ERPNext and OT data while active blind keys stay in "
                "restricted R2 storage."
            ),
        ),
        SlideSpec(
            number=3,
            kicker="Slide 3 of 12 | Architecture",
            title="Seven layers connect plant physics to the browser workspace",
            subtitle="Data moves upward through explicit contracts at every layer boundary.",
            bullets=(
                "Layer 1 runs a one-minute Refinery A mass-balance kernel with dynamic FCC physics and multi-month catalyst aging.",
                "Layers 2 and 3 materialize noisy SQLite LIMS, Postgres CTRM, MySQL logistics, and OT streams through transactional outboxes and NATS JetStream.",
                "Layer 4 publishes Silver and Gold Delta Lake tables on Cloudflare R2, read by DuckDB, Databricks Free Edition, and Neo4j.",
                "Layers 5 and 6 run the Pyomo+HiGHS Planning LP, PyMC hurricane risk model, ECE cutoffs, and PostgreSQL ACID action approvals.",
                "Layer 7 serves operators and planners in a FastAPI and React workspace with Plotly charts and a browser Relate WASM graph engine.",
            ),
            cards=(
                ("Layers 1 to 3", "Physics kernel, noisy IT/OT sources, outbox/inbox, ICE, EDI"),
                ("Layer 4", "Delta Lake on R2, DuckDB, Databricks parity, RDF/SHACL, Neo4j"),
                ("Layers 5 to 6", "Pyomo+HiGHS LP, PyMC risk, ECE cutoffs, ACID policy gate"),
                ("Layer 7", "React, Plotly, browser Relate WASM, Grafana, Superset, Langfuse"),
            ),
            svg_key="seven_layers",
            speaker_notes=(
                "Walk from bottom to top. Layer 1 computes exact plant physics in one-minute steps. "
                "Layer 2 turns that truth into realistic, delayed operational databases and sensor "
                "streams. Layer 3 moves messages reliably with transactional outboxes and atomic "
                "staging so retries never double-count a barrel. Layer 4 stores governed Delta Lake "
                "tables on Cloudflare R2 and loads validated RDF into Neo4j. Layers 5 and 6 run "
                "optimization, risk models, and approval rules. Layer 7 puts everything in a browser "
                "workspace with an in-browser Relate WASM graph engine."
            ),
        ),
        SlideSpec(
            number=4,
            kicker="Slide 4 of 12 | Isolation boundary",
            title="The hidden-truth wall isolates canonical truth from all pipelines",
            subtitle=(
                "Operational pipelines, models, and AI agents never read the restricted hidden bucket."
            ),
            bullets=(
                "Canonical simulation truth, hidden scoring keys, and blind Q&A rubrics live strictly in Cloudflare R2 bucket pearland-petroleum-hidden.",
                "Standard operational credentials receive HTTP 403 on get_object, head_object, and list calls against the hidden bucket.",
                "Reader-as-of cutoffs (INFO-001) admit a record only when role grants, publication, and delivery receipt all precede the decision timestamp.",
                "When no record is eligible yet, the resolver returns opaque UNRESOLVED so callers cannot probe whether a hidden record exists.",
                "In apps/web, the server filters graph packages before serialization so unauthorized contracts never reach the browser.",
            ),
            cards=(
                ("HTTP 403 proof", "Standard R2 credentials denied on pearland-petroleum-hidden"),
                ("0 leaks", f"{m['interop_leaks']} observable leaks across sibling handoffs and corpus scans"),
                ("INFO-001 cutoff", "Opaque UNRESOLVED before delivery receipt timestamp"),
                ("Server RBAC", "Role assignments verified in PostgreSQL or SQLite per request"),
            ),
            svg_key="hidden_wall",
            speaker_notes=(
                "This wall is the core design rule of PPC. We keep canonical truth in a separate "
                "Cloudflare R2 bucket named pearland-petroleum-hidden. Standard credentials get "
                "HTTP 403 if they try to list or read it. Every operational pipeline and AI agent "
                "reads only the observable bucket and obeys INFO-001 reader-as-of cutoffs. If a lab "
                "result is not delivered yet, the query returns UNRESOLVED with no hidden payload."
            ),
        ),
        SlideSpec(
            number=5,
            kicker="Slide 5 of 12 | Build story",
            title="How we built PPC up, Waves 1 to 4",
            subtitle="Each wave locked its automated checks before the next layer started.",
            bullets=(
                "Wave 1 locked 13 JSON Schemas, the numeric policy threshold table, dual R2 buckets, check_package.py, adr_graph.py, and physical_graph.py.",
                "Wave 2 built the Refinery A kernel (EQ-01 to EQ-08) across CDU/VDU, FCC Unit 4A, HCU Unit 4B, DHT Unit 5A, Unit 6 H2, and Unit 9 SRU.",
                "Wave 3 wired SQLite, Postgres, MySQL, NATS JetStream, Delta on R2, Litestream backup (1.364 s RPO) within a 72.096 s multi-system restore drill (Neo4j 37.959 s), and Databricks parity.",
                "Wave 4 added the reduced Pyomo+HiGHS Planning LP, FastAPI with Argon2id RBAC, PostgreSQL ACID approvals, and the React plus Relate WASM workspace.",
            ),
            cards=(
                ("Wave 1", "Contracts, ADR graph, physical graph, Relate memory"),
                ("Wave 2", "EQ-01 to EQ-08 kernel and PO-12a refining benchmark"),
                ("Wave 3", "Outbox/inbox, R2 Delta, 72.1 s restore drill, Databricks parity"),
                ("Wave 4", "Planning LP, ACID policy gate, FastAPI and React workspace"),
            ),
            svg_key="waves_1_4",
            speaker_notes=(
                "We built PPC in seven additive waves. Wave 1 established contracts, schemas, and "
                "automated consistency graphs so docs and code cannot drift apart. Wave 2 built the "
                "physical refinery kernel and benchmarked yields against published refining data. "
                "Wave 3 added operational databases, reliable messaging, Delta Lake on R2, backup "
                "drills, and Databricks parity. Wave 4 added the linear Planning LP, policy-gated "
                "actions, and the web workspace."
            ),
        ),
        SlideSpec(
            number=6,
            kicker="Slide 6 of 12 | Build story",
            title="How we built PPC up, Waves 5 to 7",
            subtitle=(
                "Hardened plant realism, Hurricane Harvey disruption, live sibling runtimes, and native evidence."
            ),
            bullets=(
                "Wave 5 added WM-1 (sensor noise, stiction, SDT historian, ISA-18.2 alarms, 2oo3 SIS), WM-2 (dynamic CasADi+IDAS FCC DAE), and WM-3 (aging, Peng-Robinson VLE, Equinor assays).",
                "Wave 6 ingested 7 OBSERVED August 2017 Hurricane Harvey NOAA and EIA sources, built the PyMC curtailment model, added blind ECE scoring, and staged opt-in Grafana, Superset, and Langfuse v3.",
                "Wave 7 adopted EDI v1.0.0, ECE v1.0.0, and ICE v1.2.0, ran live Mosquitto, ECE CLI, and EDI M2 interop, and aligned Unit 5A to the public turnaround twin (ADR-0079).",
                f"Wave 7 also published {m['corpus_docs']} Kimi 3.1 Pro native workplace files across {m['corpus_formats']} formats to R2 and added a Playwright CI job in Chromium.",
            ),
            cards=(
                ("Wave 5 (WM-1 to WM-3)", "Realism skin, 2oo3 SIS, dynamic FCC DAE, aging, Equinor assays"),
                ("Wave 6 (WP-7B/C)", "Harvey PyMC risk, blind ECE eval, opt-in Grafana/Superset/Langfuse"),
                ("Wave 7 (Interop)", f"Live ICE/ECE/EDI runtimes ({m['interop_mutants_rejected']}/10 mutants caught), Unit 5A twin"),
                ("Wave 7 (Corpus/E2E)", f"{m['corpus_docs']} native R2 files + Playwright tests in Chromium"),
            ),
            svg_key="waves_5_7",
            speaker_notes=(
                "Waves 5 through 7 hardened the simulator and connected external tools. Wave 5 "
                "layered sensor noise, valve stiction, an isolated 2oo3 safety system, a dynamic "
                "FCC differential-algebraic model, and multi-month catalyst aging without changing "
                "frozen Slice 1 files. Wave 6 added the August 2017 Hurricane Harvey scenario and "
                "opt-in local observability profiles. Wave 7 adopted three upstream sibling releases, "
                "verified their real runtimes, published 384 native workplace files to R2, and added "
                "real-browser Playwright E2E tests."
            ),
        ),
        SlideSpec(
            number=7,
            kicker="Slide 7 of 12 | Governing equations",
            title="Refinery physics and world-model hardening equations",
            subtitle=(
                "Every balance runs strictly on SI mass (kg or t/day). Barrels of different densities are never summed."
            ),
            bullets=(
                "EQ-01 to EQ-04: API MPMS gravity conversions, exact intra-step tank bound splitting (|r_M| <= 1e-9), Darcy-Weisbach hydraulics, and 7-cut CDU/VDU TBP mass separation.",
                "EQ-05 to EQ-07: GPSA Section 13 HCU polytropic compressor head, conservative 4-lump FCC kinetics (sum dy/dtau = 0), and single shared plant H2 header (170 t/day normal, 120 t/day turndown).",
                "EQ-08: Nonlinear Chevron RVP (power 1.25/0.8), Ethyl RT-70 RON/MON, Wickey-Chittenden flash, Hu-Burns cloud point, and terminal E10 splash blending.",
                "WM-1 to WM-3: Velocity PID with (S, J) valve stiction, SDT compression within CompDev, 10-state/8-algebraic IDAS FCC DAE (exact Fraction C/H/S balance), Ebert-Panchal fouling, and WABT aging (1.80 C/1,000 h on Unit 5A).",
            ),
            cards=(
                ("EQ-02 tank split", "t* = t0 + (M_bound - M0) / M_dot_net with zero end-of-step clipping"),
                ("EQ-08 Chevron RVP", "RVP_blend = (sum x_v,i * RVP_i^1.25)^0.8 catches linear bias"),
                ("WM-2 FCC DAE", "dx/dt = f(x,z,u), 0 = g(x,z,u), rank(dg/dz) = 8 across 243 grid pts"),
                ("WM-3 fouling/aging", "dRf/dt Ebert-Panchal (~9.67 C/yr drop) + Unit 5A 335 to 385 C WABT"),
            ),
            svg_key="equations_physics",
            speaker_notes=(
                "Every physical and economic calculation in PPC traces to an explicit equation, "
                "physical balance, or versioned scenario input in generators/equations.py and the "
                "hardening modules, alongside pinned OBSERVED public datasets. Mass balances run "
                "strictly in kilograms and metric tonnes. When a tank approaches a limit inside a "
                "one-minute step, EQ-02 splits the step analytically instead of clipping at the "
                "end. EQ-08 computes nonlinear Chevron RVP and RT-70 octane so illegal blends stay "
                "quarantined. WM-2 solves an index-1 FCC DAE with exact rational C, H, and S "
                "stoichiometry, and WM-3 tracks preheat fouling and catalyst bed temperature aging "
                "over 12-month campaigns."
            ),
        ),
        SlideSpec(
            number=8,
            kicker="Slide 8 of 12 | Optimization, risk, and visibility",
            title="Planning LP, backcasting, PyMC risk, and visibility predicates",
            subtitle=(
                "Models stay deliberately simpler than plant physics so calibration error is measurable."
            ),
            bullets=(
                "Planning LP (Pyomo + HiGHS, 1e-7 tolerance) maximizes daily gross margin using linear yield vectors and lagged assays.",
                "UC-3 corrects five nominal cut balances and compares operating choices at common prices. A diesel quote adds no operating gain.",
                "PyMC Harvey model (seed 20170825) places equal Beta(2.5, 2.5) priors on rainfall, wind, and surge, fitting DERIVED EIA PADD 3 drops (36.77% util, 38.44% crude) from OBSERVED vintages.",
                "INFO-001 visibility requires role membership, active ALLOW without DENY, recorded/published/delivered <= cutoff, and active release.",
                "Blind ECE evaluation requires zero hidden leaks, zero future leaks, valid badges, >= 95% claim provenance, and clean OTel redaction.",
            ),
            cards=(
                ("EQ-09 backcasting", "Delta = (recal - plan) + (feasible - recal) + (actual - feasible)"),
                ("PyMC curtailment", "Q_eff = max(105,000, 180,000 * (1 - f_curt)), median 37.14%"),
                ("INFO-001 predicate", "Unique max supersession_ordinal, opaque UNRESOLVED if none"),
                ("ECE 5-gate rubric", "0 hidden leaks, 0 future leaks, >= 95% provenance, clean OTel"),
            ),
            svg_key="equations_opt_risk",
            speaker_notes=(
                "Scenario A compares identical flows. The earlier plan requested more vacuum gas oil "
                "than the crude assays supplied at nominal cut points. Both recalibrated cases account for "
                "the column loss across all five modeled cuts. A quote changes the valuation. The model cannot establish lost profit. "
                "For Hurricane Harvey, the PyMC model uses symmetric priors so the rainfall flood "
                "dominance comes from observed August 2017 covariates rather than prior bias. "
                "Finally, INFO-001 and the five-gate ECE rubric enforce exact as-of visibility."
            ),
        ),
        SlideSpec(
            number=9,
            kicker="Slide 9 of 12 | Worked scenarios",
            title="Scenarios A and B test physics bounds, approvals, and restatement",
            subtitle="Two concrete operational timelines show the full enterprise loop in action.",
            bullets=(
                "Scenario A on June 15, 2026. At 08:10 UTC, Unit 4B capacity drops from the planned 36,000 to 30,000 bbl/day. PPC publishes SCN-A-P1 at 08:15:30.",
                "At 08:16 the Planner can check the cap. The separate 10:30 example shows a model run, approvals and a backcast that uses later information.",
                "Scenario B on June 15, 2026. TK-101H holds 500 standard barrels of LOT-44. S2-P1 fails at 09:30 UTC. At 10:00 the Planner records zero usable barrels in S2-D1.",
                "The Planner receives the corrected assay S2-P2 at 13:00. Cover stays at zero until release S2-L2 arrives at 13:15. The four minutes of cover first count then.",
            ),
            cards=(
                ("Scenario A decision", "30,001 bbl/day exceeds the cap. Feasibility remains unknown."),
                ("Scenario A comparison", "The person who proposes an action cannot approve it."),
                ("Scenario B idempotency", "Duplicate S2-M1 receipt never double-counts 500 bbl"),
                ("Scenario B cutoff", "At 10:00 the Planner still sees the S2-L1 hold."),
            ),
            svg_key="scenarios_ab",
            speaker_notes=(
                "Ask the Planner whether 30,001 barrels per day fits the new cap. At 08:16 "
                "the Planner can see that it exceeds the cap by one barrel per day. PPC withholds "
                "the model result. Select the fixed comparison to see the later execution and "
                "backcast. In Scenario B, a failed lab sample holds 500 barrels in tank TK-101H "
                "until the Planner receives the release at 13:15. The corrected assay alone at "
                "13:00 leaves the hold in place. At 180,000 barrels per day, 500 barrels give "
                "four minutes of cover. The 10:00 replay still shows zero."
            ),
        ),
        SlideSpec(
            number=10,
            kicker="Slide 10 of 12 | Scenario C and PPC-018 corpus",
            title="Scenario C Harvey risk and the 384-file native evidence corpus",
            subtitle=(
                "Real August 2017 public data paired with 12 months of day-to-day workplace files for ECE."
            ),
            bullets=(
                "Scenario C steps across 2017-08-24, 08-26, 08-31, and post-trough cutoffs using OBSERVED NOAA/NHC advisories and the EIA PADD 3 trough (60.7% utilization).",
                "PyMC estimates 37.14% median curtailment (about 66,853 bbl/day loss vs 66,600 median and 75,000 severe reference cases) and drives UC-4 max-distillate mode swings.",
                f"PPC-018 built {m['corpus_docs']} Kimi 3.1 Pro workplace files across {m['corpus_decisions']} decisions, {m['corpus_families']} families, {m['corpus_formats']} native formats, and {m['corpus_batches']} cutoff-isolated batches.",
                f"Artifacts include PDF, PPTX, DOCX, XLSX ({m['corpus_xlsx_variance']} variance formulas), EML, VTT, chat JSON, and 18 offline Plotly HTML report snapshots stored in R2 ({m['corpus_r2_reconciled']} objects reconciled).",
            ),
            cards=(
                ("60.7% EIA trough", "OBSERVED PADD 3 utilization level in week ending 2017-09-08"),
                (f"{m['corpus_docs']} native files", f"{m['corpus_formats']} workplace formats written by Kimi 3.1 Pro"),
                (f"{m['corpus_batches']} cutoff batches", "PRE vs following-month CLOSE, 6 Scn B, 8 Scn C milestones"),
                ("0 leaks | HTTP 403", f"Archived evidence digest {m['corpus_evidence_sha12']}"),
            ),
            svg_key="scenario_c_corpus",
            speaker_notes=(
                "Scenario C tests multi-day regional disruption using real August 2017 NOAA "
                "advisories and EIA Gulf Coast refinery utilization data. On top of the structured "
                "tables, our PPC-018 pipeline generated 384 realistic day-to-day workplace files "
                "using Kimi 3.1 Pro across 12 native formats, including Excel workbooks with real "
                "formulas and 18 offline Plotly HTML reports. The archived R2 publication "
                f"record lists {m['corpus_r2_reconciled']} reconciled objects."
            ),
        ),
        SlideSpec(
            number=11,
            kicker="Slide 11 of 12 | Assurance",
            title="Four formal verification layers and automated consistency gates",
            subtitle=(
                "Each report shows which checks ran and which used archived evidence."
            ),
            bullets=(
                f"Quint and Apalache check {m['quint_specs']} specifications with minimum depths of 8, 10 or 12. Each of {m['quint_controls']} deliberate defects must produce a counterexample.",
                "Z3 checks tank, H2, HCU and voting rules. Hypothesis tests conservation. The live dReal check needs the pinned Docker image.",
                "Layer 3 (Numerical and Thermo): 60s/10s/1s step and DST parity, IDAS MMS, 243-point Jacobian SVD, 880-cell Peng-Robinson check, and hold-out Equinor switch (<= 8.33e-15 closure).",
                f"Layer 4 and CI: MIT FCC spectra, 30.0% owner blind Turing test (ADR-0078), {m['check_sh_sections']}-section scripts/check.sh (ADR graph, physical graph, HTML sync, tree-state guard), and Playwright tests in Chromium.",
            ),
            cards=(
                ("Quint + Apalache", f"{m['quint_specs']} specs + {m['quint_controls']} failing mutants in parallel CI job"),
                ("Z3 + dReal4", "SMT checks and optional local nonlinear solver"),
                ("880 VLE + 243 SVD", "Exhaustive Peng-Robinson and FCC Jacobian conditioning"),
                ("3 CI jobs", f"{m['check_sh_sections']}-section scripts/check.sh, quint, and web-e2e Chromium"),
            ),
            svg_key="verification_pyramid",
            speaker_notes=(
                "We verify PPC with four independent assurance layers plus repository consistency "
                "graphs. Quint and Apalache model-check "
                f"{m['quint_specs']} discrete protocols and verify that "
                f"all {m['quint_controls']} registered faults produce counterexamples. Z3 checks algebraic "
                "invariants and Hypothesis tests conservation. The optional dReal test runs "
                "inside scripts/check.sh and checks PO-18 nonlinear bounds when the pinned "
                "local image is available. Numerical suites check step convergence, Jacobian "
                "conditioning, and 880 Peng-Robinson cells. On every pull request, GitHub Actions "
                "runs scripts/check.sh, Quint model checking, and headless Chromium Playwright E2E tests."
            ),
        ),
        SlideSpec(
            number=12,
            kicker="Slide 12 of 12 | Status and next steps",
            title="Current qualification status and road to full R6",
            subtitle=(
                f"The recorded R6 result is {m['r6_verdict']}. The review covered the files in that release."
            ),
            bullets=(
                f"The historical register records acceptance for {m['po_accepted_total']} of {m['po_register_total']} proof obligations, some with conditions. {m['po_owner_adr']} covers {m['po_owner_approved']} audited obligations. Changed inputs await review.",
                f"{m['approved_adapters']} of {m['total_adapters']} upstream releases have recorded approvals and runtime checks (EDI v1.0.0, ECE v1.0.0, ICE v1.2.0).",
                qualification,
                f"{replay} The E7 panel remains a condition for full WM-3 closure (ADR-0078).",
            ),
            cards=(
                (m["r6_verdict"], f"{m['r6_families_passed']} / {m['r6_families_total']} PPC-VERIFY-001 families in the recorded run"),
                (f"{m['approved_adapters']} / {m['total_adapters']} upstream", "World Model v1: EDI, ECE and ICE approved, EPM pending. v2 pins EPM 1.0.1"),
                (f"{m['po_accepted_total']} / {m['po_register_total']} in register", f"Historical approvals. {m['po_owner_adr']} covers the archived audit."),
                ("Next decisions", "EPM adoption for v1 and independent R6 review (PPC-REVIEW-009)"),
            ),
            svg_key="roadmap_r6",
            speaker_notes=(
                f"{qualification} "
                f"The historical register records {m['po_accepted_total']} of {m['po_register_total']} obligations as accepted. "
                "Changed inputs await review. "
                f"Of the upstream contracts, {m['approved_adapters']} of {m['total_adapters']} sibling "
                "releases have recorded runtime checks. World Model v1 and the archived R6 run use no EPM release. "
                "World Model v2 pins the issued EPM release downstream-ontology-1.0.1 in its own adapter record (ADR-0097), "
                "and that does not change the R6 verdict. "
                "Opt-in Compose overlays cover all six staged WP-7C apps (ADR-0077, ADR-0080). "
                f"{replay} The archived run rejected {m['ece_replay_negatives']} of "
                f"{m['ece_replay_controls']} negative controls."
            ),
        ),
    ]


def _render_svg(svg_key: str, m: dict[str, Any]) -> str:
    """Return a clean, self-contained inline SVG diagram for each slide."""
    if svg_key == "hero_overview":
        return """<svg viewBox="0 0 640 240" class="diagram-svg" role="img" aria-label="Pearland Petroleum Corporation Refinery A flow">
  <rect x="12" y="20" width="132" height="86" rx="10" fill="#e6f4f1" stroke="#0f766e" stroke-width="2"/>
  <text x="78" y="54" text-anchor="middle" font-size="14" font-weight="700" fill="#134e4a">CDU / VDU</text>
  <text x="78" y="74" text-anchor="middle" font-size="12" fill="#334155">180,000 bbl/day</text>
  <text x="78" y="92" text-anchor="middle" font-size="11" fill="#64748b">7 mass cuts</text>
  <rect x="176" y="20" width="136" height="86" rx="10" fill="#fef3c7" stroke="#b45309" stroke-width="2"/>
  <text x="244" y="50" text-anchor="middle" font-size="14" font-weight="700" fill="#78350f">Units 4A / 4B / 5A</text>
  <text x="244" y="70" text-anchor="middle" font-size="12" fill="#334155">FCC, HCU, DHT</text>
  <text x="244" y="90" text-anchor="middle" font-size="11" fill="#64748b">Shared Unit 6 H2</text>
  <rect x="344" y="20" width="132" height="86" rx="10" fill="#e0f2fe" stroke="#0369a1" stroke-width="2"/>
  <text x="410" y="54" text-anchor="middle" font-size="14" font-weight="700" fill="#0c4a6e">Blending &amp; Tanks</text>
  <text x="410" y="74" text-anchor="middle" font-size="12" fill="#334155">13 storage tanks</text>
  <text x="410" y="92" text-anchor="middle" font-size="11" fill="#64748b">Nonlinear EQ-08</text>
  <rect x="506" y="20" width="122" height="86" rx="10" fill="#ede9fe" stroke="#6d28d9" stroke-width="2"/>
  <text x="567" y="54" text-anchor="middle" font-size="14" font-weight="700" fill="#4c1d95">Terminals</text>
  <text x="567" y="74" text-anchor="middle" font-size="12" fill="#334155">3 racks | 12 buyers</text>
  <text x="567" y="92" text-anchor="middle" font-size="11" fill="#64748b">OTIF &amp; margin</text>
  <line x1="144" y1="63" x2="176" y2="63" stroke="#475569" stroke-width="2"/>
  <line x1="312" y1="63" x2="344" y2="63" stroke="#475569" stroke-width="2"/>
  <line x1="476" y1="63" x2="506" y2="63" stroke="#475569" stroke-width="2"/>
  <rect x="12" y="136" width="616" height="82" rx="10" fill="#f8fafc" stroke="#94a3b8" stroke-width="1.5"/>
  <text x="320" y="164" text-anchor="middle" font-size="13" font-weight="700" fill="#0f172a">Enterprise Intelligence Loop (SYNTHETIC Laboratory)</text>
  <text x="320" y="186" text-anchor="middle" font-size="12" fill="#334155">OT Telemetry + IT Databases + Engineering Graph + Delta Lakehouse + Pyomo LP + Policy Gate + ECE Dossiers</text>
  <text x="320" y="205" text-anchor="middle" font-size="11" fill="#64748b">Observed public anchors only: NOAA/NHC, NCEI, EIA, EPA, PHMSA, Equinor</text>
</svg>"""

    if svg_key == "five_repos":
        return """<svg viewBox="0 0 640 250" class="diagram-svg" role="img" aria-label="Five repository ecosystem">
  <rect x="16" y="18" width="180" height="44" rx="8" fill="#fef3c7" stroke="#b45309" stroke-width="2"/>
  <text x="106" y="38" text-anchor="middle" font-size="13" font-weight="700" fill="#78350f">EPM (v1 pending, v2 1.0.1)</text>
  <text x="106" y="54" text-anchor="middle" font-size="11" fill="#475569">Processes, KPIs, ontology</text>
  <rect x="16" y="76" width="180" height="44" rx="8" fill="#e6f4f1" stroke="#0f766e" stroke-width="2"/>
  <text x="106" y="96" text-anchor="middle" font-size="13" font-weight="700" fill="#134e4a">ICE (v1.2.0 Approved)</text>
  <text x="106" y="112" text-anchor="middle" font-size="11" fill="#475569">22 OT tags, Sparkplug B, UNS</text>
  <rect x="16" y="134" width="180" height="44" rx="8" fill="#e0f2fe" stroke="#0369a1" stroke-width="2"/>
  <text x="106" y="154" text-anchor="middle" font-size="13" font-weight="700" fill="#0c4a6e">EDI (v1.0.0 Approved)</text>
  <text x="106" y="170" text-anchor="middle" font-size="11" fill="#475569">DEXPI CFG-0 graph, M2 ledger</text>
  <rect x="16" y="192" width="180" height="44" rx="8" fill="#ede9fe" stroke="#6d28d9" stroke-width="2"/>
  <text x="106" y="212" text-anchor="middle" font-size="13" font-weight="700" fill="#4c1d95">ECE (v1.0.0 Approved)</text>
  <text x="106" y="228" text-anchor="middle" font-size="11" fill="#475569">Dossiers, cutoffs, blind rubric</text>
  <rect x="256" y="64" width="176" height="122" rx="12" fill="#0f172a" stroke="#0f766e" stroke-width="2.5"/>
  <text x="344" y="108" text-anchor="middle" font-size="16" font-weight="700" fill="#ffffff">PPC Root World</text>
  <text x="344" y="130" text-anchor="middle" font-size="12" fill="#cbd5e1">Refinery A physics and</text>
  <text x="344" y="148" text-anchor="middle" font-size="12" fill="#cbd5e1">shared operational apps</text>
  <text x="344" y="170" text-anchor="middle" font-size="11" fill="#5eead4">ADR-0082 root authority</text>
  <rect x="476" y="88" width="150" height="74" rx="10" fill="#f1f5f9" stroke="#475569" stroke-width="1.8" stroke-dasharray="5 4"/>
  <text x="551" y="116" text-anchor="middle" font-size="12" font-weight="700" fill="#1e293b">tar-twin demo</text>
  <text x="551" y="134" text-anchor="middle" font-size="11" fill="#475569">Unit 5A turnaround twin</text>
  <text x="551" y="150" text-anchor="middle" font-size="10" fill="#64748b">ADR-0081 &amp; ADR-0082</text>
  <line x1="196" y1="40" x2="256" y2="95" stroke="#b45309" stroke-width="2"/>
  <line x1="196" y1="98" x2="256" y2="115" stroke="#0f766e" stroke-width="2"/>
  <line x1="196" y1="156" x2="256" y2="138" stroke="#0369a1" stroke-width="2"/>
  <line x1="196" y1="214" x2="256" y2="160" stroke="#6d28d9" stroke-width="2"/>
  <line x1="432" y1="125" x2="476" y2="125" stroke="#475569" stroke-width="1.8" stroke-dasharray="5 4"/>
</svg>"""

    if svg_key == "seven_layers":
        layers = [
            ("7. Workspace UI and Observability", "React + Plotly + Relate WASM + opt-in Grafana, Superset, Langfuse", "#ede9fe", "#6d28d9"),
            ("6. Decision Context and Policy Gate", "ECE dossiers, INFO-001 cutoffs, PostgreSQL ACID approvals, agents", "#e0f2fe", "#0369a1"),
            ("5. Optimization and Risk Models", "Pyomo + HiGHS Planning LP, EQ-09 backcasting, PyMC Harvey model", "#e6f4f1", "#0f766e"),
            ("4. Governed Lakehouse and Graph", "Delta Lake on R2, DuckDB, Databricks parity, RDF/SHACL, Neo4j", "#dcfce7", "#15803d"),
            ("3. Topology and Reliable Integration", "EDI CFG-0 graph, transactional outbox, NATS JetStream, atomic inbox", "#fef3c7", "#b45309"),
            ("2. Operational Sources and OT Plane", "SQLite LIMS, Postgres CTRM, MySQL Logistics, OPC UA, Sparkplug B, ICE", "#ffedd5", "#c2410c"),
            ("1. Canonical Refinery A Kernel", "1-min SI mass balance, dynamic FCC DAE, aging (restricted R2)", "#fee2e2", "#b91c1c"),
        ]
        parts = ['<svg viewBox="0 0 640 262" class="diagram-svg" role="img" aria-label="Seven-layer architecture">']
        for i, (name, desc, fill, stroke) in enumerate(layers):
            y = 6 + i * 36
            parts.append(
                f'<rect x="12" y="{y}" width="616" height="30" rx="6" fill="{fill}" stroke="{stroke}" stroke-width="1.6"/>'
                f'<text x="24" y="{y + 19}" font-size="12" font-weight="700" fill="#0f172a">{html.escape(name)}</text>'
                f'<text x="262" y="{y + 19}" font-size="11" fill="#334155">{html.escape(desc)}</text>'
            )
        parts.append("</svg>")
        return "\n".join(parts)

    if svg_key == "hidden_wall":
        return """<svg viewBox="0 0 640 240" class="diagram-svg" role="img" aria-label="Hidden truth isolation wall">
  <rect x="16" y="24" width="248" height="192" rx="12" fill="#fef2f2" stroke="#b91c1c" stroke-width="2.2"/>
  <text x="140" y="54" text-anchor="middle" font-size="14" font-weight="700" fill="#991b1b">pearland-petroleum-hidden</text>
  <text x="140" y="78" text-anchor="middle" font-size="12" fill="#450a0a">Canonical physics truth</text>
  <text x="140" y="98" text-anchor="middle" font-size="12" fill="#450a0a">Hidden sensor priors (WM-1)</text>
  <text x="140" y="118" text-anchor="middle" font-size="12" fill="#450a0a">Salted scoring keys &amp; blind Q&amp;A</text>
  <text x="140" y="138" text-anchor="middle" font-size="12" fill="#450a0a">Hidden canonical dossiers</text>
  <rect x="44" y="162" width="192" height="34" rx="6" fill="#b91c1c"/>
  <text x="140" y="183" text-anchor="middle" font-size="12" font-weight="700" fill="#ffffff">Standard creds: HTTP 403</text>
  <rect x="294" y="16" width="52" height="208" rx="8" fill="#0f172a"/>
  <text x="320" y="110" text-anchor="middle" font-size="11" font-weight="700" fill="#f8fafc">WALL</text>
  <text x="320" y="130" text-anchor="middle" font-size="10" fill="#5eead4">0 leaks</text>
  <text x="320" y="148" text-anchor="middle" font-size="10" fill="#fbbf24">403</text>
  <rect x="376" y="24" width="248" height="192" rx="12" fill="#ecfdf5" stroke="#0f766e" stroke-width="2.2"/>
  <text x="500" y="54" text-anchor="middle" font-size="14" font-weight="700" fill="#134e4a">pearland-petroleum-corp</text>
  <text x="500" y="78" text-anchor="middle" font-size="12" fill="#1e293b">Observable Delta tables</text>
  <text x="500" y="98" text-anchor="middle" font-size="12" fill="#1e293b">384 native PPC-018 files</text>
  <text x="500" y="118" text-anchor="middle" font-size="12" fill="#1e293b">Pinned public OBSERVED vintages</text>
  <text x="500" y="138" text-anchor="middle" font-size="12" fill="#1e293b">Server-filtered WASM graph</text>
  <rect x="404" y="162" width="192" height="34" rx="6" fill="#0f766e"/>
  <text x="500" y="183" text-anchor="middle" font-size="12" font-weight="700" fill="#ffffff">INFO-001 cutoff enforced</text>
</svg>"""

    if svg_key == "waves_1_4":
        return """<svg viewBox="0 0 640 220" class="diagram-svg" role="img" aria-label="Build waves 1 to 4">
  <line x1="40" y1="110" x2="600" y2="110" stroke="#0f766e" stroke-width="3"/>
  <circle cx="90" cy="110" r="18" fill="#0f766e"/><text x="90" y="115" text-anchor="middle" font-size="13" font-weight="700" fill="#fff">W1</text>
  <text x="90" y="62" text-anchor="middle" font-size="12" font-weight="700" fill="#0f172a">Governance</text>
  <text x="90" y="78" text-anchor="middle" font-size="11" fill="#475569">13 schemas, graphs</text>
  <text x="90" y="152" text-anchor="middle" font-size="11" fill="#334155">ADR-0040 to 0061</text>
  <circle cx="245" cy="110" r="18" fill="#0369a1"/><text x="245" y="115" text-anchor="middle" font-size="13" font-weight="700" fill="#fff">W2</text>
  <text x="245" y="62" text-anchor="middle" font-size="12" font-weight="700" fill="#0f172a">Physics Kernel</text>
  <text x="245" y="78" text-anchor="middle" font-size="11" fill="#475569">EQ-01 to EQ-08</text>
  <text x="245" y="152" text-anchor="middle" font-size="11" fill="#334155">PO-12a benchmark</text>
  <circle cx="400" cy="110" r="18" fill="#b45309"/><text x="400" y="115" text-anchor="middle" font-size="13" font-weight="700" fill="#fff">W3</text>
  <text x="400" y="62" text-anchor="middle" font-size="12" font-weight="700" fill="#0f172a">Data &amp; Lakehouse</text>
  <text x="400" y="78" text-anchor="middle" font-size="11" fill="#475569">NATS, R2 Delta, Neo4j</text>
  <text x="400" y="152" text-anchor="middle" font-size="11" fill="#334155">1.36 s RPO | 0 drift</text>
  <circle cx="555" cy="110" r="18" fill="#6d28d9"/><text x="555" y="115" text-anchor="middle" font-size="13" font-weight="700" fill="#fff">W4</text>
  <text x="555" y="62" text-anchor="middle" font-size="12" font-weight="700" fill="#0f172a">LP &amp; Workspace</text>
  <text x="555" y="78" text-anchor="middle" font-size="11" fill="#475569">HiGHS, ACID, WASM</text>
  <text x="555" y="152" text-anchor="middle" font-size="11" fill="#334155">R4 &amp; R5 closed</text>
</svg>"""

    if svg_key == "waves_5_7":
        return f"""<svg viewBox="0 0 640 220" class="diagram-svg" role="img" aria-label="Build waves 5 to 7">
  <rect x="16" y="24" width="190" height="172" rx="10" fill="#e6f4f1" stroke="#0f766e" stroke-width="2"/>
  <text x="111" y="52" text-anchor="middle" font-size="14" font-weight="700" fill="#134e4a">Wave 5: Hardening</text>
  <text x="111" y="80" text-anchor="middle" font-size="11.5" fill="#1e293b">WM-1: Skin, PID, SDT, SIS</text>
  <text x="111" y="104" text-anchor="middle" font-size="11.5" fill="#1e293b">WM-2: CasADi + IDAS FCC</text>
  <text x="111" y="128" text-anchor="middle" font-size="11.5" fill="#1e293b">WM-3: Aging, PR VLE, Equinor</text>
  <text x="111" y="160" text-anchor="middle" font-size="11" font-weight="700" fill="#0f766e">30.0% blind Turing test</text>
  <rect x="225" y="24" width="190" height="172" rx="10" fill="#fef3c7" stroke="#b45309" stroke-width="2"/>
  <text x="320" y="52" text-anchor="middle" font-size="14" font-weight="700" fill="#78350f">Wave 6: WP-7B / 7C</text>
  <text x="320" y="80" text-anchor="middle" font-size="11.5" fill="#1e293b">7 Harvey NOAA/EIA vintages</text>
  <text x="320" y="104" text-anchor="middle" font-size="11.5" fill="#1e293b">PyMC loss &amp; UC-4 mode UI</text>
  <text x="320" y="128" text-anchor="middle" font-size="11.5" fill="#1e293b">Blind ECE harness (Cond. 11)</text>
  <text x="320" y="160" text-anchor="middle" font-size="11" font-weight="700" fill="#b45309">Grafana, Superset, Langfuse</text>
  <rect x="434" y="24" width="190" height="172" rx="10" fill="#ede9fe" stroke="#6d28d9" stroke-width="2"/>
  <text x="529" y="52" text-anchor="middle" font-size="14" font-weight="700" fill="#4c1d95">Wave 7: Interop &amp; Corpus</text>
  <text x="529" y="80" text-anchor="middle" font-size="11.5" fill="#1e293b">Live ICE, ECE, EDI runtimes</text>
  <text x="529" y="104" text-anchor="middle" font-size="11.5" fill="#1e293b">Unit 5A turnaround contract</text>
  <text x="529" y="128" text-anchor="middle" font-size="11.5" fill="#1e293b">{m['corpus_docs']} Kimi 3.1 Pro R2 files</text>
  <text x="529" y="160" text-anchor="middle" font-size="11" font-weight="700" fill="#6d28d9">Playwright in Chromium</text>
</svg>"""

    if svg_key == "equations_physics":
        return """<svg viewBox="0 0 640 240" class="diagram-svg" role="img" aria-label="Physics equation blocks">
  <rect x="12" y="14" width="300" height="98" rx="8" fill="#f8fafc" stroke="#0f766e" stroke-width="1.8"/>
  <text x="26" y="38" font-size="12" font-weight="700" fill="#134e4a">EQ-01 &amp; EQ-02 Mass Conservation</text>
  <text x="26" y="60" font-size="12" font-family="monospace" fill="#0f172a">SG = 141.5 / (API + 131.5)</text>
  <text x="26" y="80" font-size="12" font-family="monospace" fill="#0f172a">t* = t0 + (M_bound - M0) / M_net</text>
  <text x="26" y="100" font-size="11" fill="#475569">Residual |r_M| &lt;= 1e-9 * max(1 kg, M_thru)</text>
  <rect x="328" y="14" width="300" height="98" rx="8" fill="#f8fafc" stroke="#0369a1" stroke-width="1.8"/>
  <text x="342" y="38" font-size="12" font-weight="700" fill="#0c4a6e">EQ-05 HCU &amp; EQ-08 Chevron RVP</text>
  <text x="342" y="60" font-size="12" font-family="monospace" fill="#0f172a">Hp = (Z R T1 / MW) (n/(n-1)) [(P2/P1)^e - 1]</text>
  <text x="342" y="80" font-size="12" font-family="monospace" fill="#0f172a">RVP = (sum x_v,i * RVP_i^1.25)^0.8</text>
  <text x="342" y="100" font-size="11" fill="#475569">Summer 6.8 + 4% butane: 9.25 psi &gt; 9.0 cap</text>
  <rect x="12" y="128" width="300" height="98" rx="8" fill="#f8fafc" stroke="#b45309" stroke-width="1.8"/>
  <text x="26" y="152" font-size="12" font-weight="700" fill="#78350f">WM-2 Dynamic FCC Index-1 DAE</text>
  <text x="26" y="174" font-size="12" font-family="monospace" fill="#0f172a">dx/dt = f(x, z, u),  0 = g(x, z, u)</text>
  <text x="26" y="194" font-size="12" font-family="monospace" fill="#0f172a">E * nu = 0  (exact Fraction C, H, S)</text>
  <text x="26" y="214" font-size="11" fill="#475569">10 diff + 8 alg states; CasADi + SUNDIALS IDAS</text>
  <rect x="328" y="128" width="300" height="98" rx="8" fill="#f8fafc" stroke="#6d28d9" stroke-width="1.8"/>
  <text x="342" y="152" font-size="12" font-weight="700" fill="#4c1d95">WM-3 Plantwide Fouling &amp; Aging</text>
  <text x="342" y="174" font-size="12" font-family="monospace" fill="#0f172a">dRf/dt = max(0, dep(Re,Pr,T) - gamma*tau_w)</text>
  <text x="342" y="194" font-size="12" font-family="monospace" fill="#0f172a">dWABT/dt = clip(r_base * f_S * LHSV^0.5)</text>
  <text x="342" y="214" font-size="11" fill="#475569">Unit 5A: 1.80 C/1,000 h (335 to 385 C EOR)</text>
</svg>"""

    if svg_key == "equations_opt_risk":
        return """<svg viewBox="0 0 640 240" class="diagram-svg" role="img" aria-label="Optimization, PyMC, and visibility equations">
  <rect x="12" y="16" width="616" height="62" rx="8" fill="#e6f4f1" stroke="#0f766e" stroke-width="1.8"/>
  <text x="26" y="39" font-size="12.5" font-weight="700" fill="#134e4a">EQ-09 needs a feasible alternative and an actual outcome</text>
  <text x="26" y="62" font-size="12" font-family="monospace" fill="#0f172a">Delta = (recal - plan) + (feasible - recal) + (actual - feasible)</text>
  <rect x="12" y="92" width="616" height="62" rx="8" fill="#fef3c7" stroke="#b45309" stroke-width="1.8"/>
  <text x="26" y="115" font-size="12.5" font-weight="700" fill="#78350f">Scenario C PyMC Hurricane Harvey Curtailment (Seed 20170825)</text>
  <text x="26" y="138" font-size="12" font-family="monospace" fill="#0f172a">mu_curt = 0.05 + 0.35*w_rain*I_rain + 0.20*w_wind*I_wind + 0.14*w_surge*I_surge</text>
  <rect x="12" y="168" width="616" height="62" rx="8" fill="#ede9fe" stroke="#6d28d9" stroke-width="1.8"/>
  <text x="26" y="191" font-size="12.5" font-weight="700" fill="#4c1d95">INFO-001 Reader-as-of Cutoff Eligibility</text>
  <text x="26" y="214" font-size="11.5" font-family="monospace" fill="#0f172a">role in allowed AND allow_grant AND NOT deny AND rec, pub &lt;= deliv &lt;= t_cutoff</text>
</svg>"""

    if svg_key == "scenarios_ab":
        return """<svg viewBox="0 0 640 240" class="diagram-svg" role="img" aria-label="Scenario A and Scenario B timelines">
  <rect x="12" y="14" width="616" height="100" rx="10" fill="#f8fafc" stroke="#0f766e" stroke-width="1.8"/>
  <text x="26" y="38" font-size="13" font-weight="700" fill="#134e4a">Scenario A: Unit 4B K-201 Derate (UC-1 and UC-3)</text>
  <rect x="26" y="52" width="136" height="46" rx="6" fill="#e6f4f1" stroke="#0f766e"/>
  <text x="94" y="72" text-anchor="middle" font-size="11" font-weight="700" fill="#0f172a">08:10Z Derate</text>
  <text x="94" y="88" text-anchor="middle" font-size="10.5" fill="#334155">36k to 30k bbl/d</text>
  <rect x="180" y="52" width="136" height="46" rx="6" fill="#e0f2fe" stroke="#0369a1"/>
  <text x="248" y="72" text-anchor="middle" font-size="11" font-weight="700" fill="#0f172a">08:15:30Z Release</text>
  <text x="248" y="88" text-anchor="middle" font-size="10.5" fill="#334155">SCN-A-P1</text>
  <rect x="334" y="52" width="136" height="46" rx="6" fill="#fee2e2" stroke="#b91c1c"/>
  <text x="402" y="72" text-anchor="middle" font-size="11" font-weight="700" fill="#0f172a">08:16Z Decision</text>
  <text x="402" y="88" text-anchor="middle" font-size="10.5" fill="#334155">Check cap only</text>
  <rect x="488" y="52" width="126" height="46" rx="6" fill="#fef3c7" stroke="#b45309"/>
  <text x="551" y="72" text-anchor="middle" font-size="11" font-weight="700" fill="#0f172a">10:30Z Example</text>
  <text x="551" y="88" text-anchor="middle" font-size="10.5" fill="#334155">Later backcast</text>
  <rect x="12" y="128" width="616" height="100" rx="10" fill="#f8fafc" stroke="#6d28d9" stroke-width="1.8"/>
  <text x="26" y="152" font-size="13" font-weight="700" fill="#4c1d95">Scenario B: TK-101H LOT-44 Quality Hold and Restatement (UC-2)</text>
  <rect x="26" y="166" width="136" height="46" rx="6" fill="#ede9fe" stroke="#6d28d9"/>
  <text x="94" y="186" text-anchor="middle" font-size="11" font-weight="700" fill="#0f172a">08:05Z S2-M1</text>
  <text x="94" y="202" text-anchor="middle" font-size="10.5" fill="#334155">500 bbl (idempotent)</text>
  <rect x="180" y="166" width="136" height="46" rx="6" fill="#fee2e2" stroke="#b91c1c"/>
  <text x="248" y="186" text-anchor="middle" font-size="11" font-weight="700" fill="#0f172a">09:30Z S2-P1</text>
  <text x="248" y="202" text-anchor="middle" font-size="10.5" fill="#334155">HOLD | 0.0 d cover</text>
  <rect x="334" y="166" width="136" height="46" rx="6" fill="#fef3c7" stroke="#b45309"/>
  <text x="402" y="186" text-anchor="middle" font-size="11" font-weight="700" fill="#0f172a">10:00Z S2-D1</text>
  <text x="402" y="202" text-anchor="middle" font-size="10.5" fill="#334155">Dossier pinned</text>
  <rect x="488" y="166" width="126" height="46" rx="6" fill="#dcfce7" stroke="#15803d"/>
  <text x="551" y="186" text-anchor="middle" font-size="11" font-weight="700" fill="#0f172a">13:15Z S2-L2</text>
  <text x="551" y="202" text-anchor="middle" font-size="10.5" fill="#334155">4 min of cover</text>
</svg>"""

    if svg_key == "scenario_c_corpus":
        return f"""<svg viewBox="0 0 640 240" class="diagram-svg" role="img" aria-label="Scenario C curtailment and PPC-018 corpus">
  <rect x="12" y="16" width="296" height="208" rx="10" fill="#f8fafc" stroke="#b45309" stroke-width="1.8"/>
  <text x="28" y="42" font-size="13" font-weight="700" fill="#78350f">Scenario C: Harvey Crude Charge (bbl/d)</text>
  <text x="28" y="76" font-size="11" fill="#334155">Nominal</text>
  <rect x="108" y="64" width="180" height="18" rx="4" fill="#0f766e"/>
  <text x="284" y="77" text-anchor="end" font-size="10.5" font-weight="700" fill="#ffffff">180,000</text>
  <text x="28" y="112" font-size="11" fill="#334155">Median flood</text>
  <rect x="108" y="100" width="113" height="18" rx="4" fill="#d97706"/>
  <text x="228" y="113" font-size="10.5" font-weight="700" fill="#78350f">113,400</text>
  <text x="28" y="148" font-size="11" fill="#334155">Severe floor</text>
  <rect x="108" y="136" width="105" height="18" rx="4" fill="#b91c1c"/>
  <text x="220" y="149" font-size="10.5" font-weight="700" fill="#991b1b">105,000</text>
  <text x="28" y="186" font-size="11" fill="#475569">EIA PADD 3 trough: 60.7% (OBSERVED)</text>
  <text x="28" y="206" font-size="11" fill="#475569">UC-4 optimal mode: max_distillate</text>
  <rect x="330" y="16" width="298" height="208" rx="10" fill="#f8fafc" stroke="#0369a1" stroke-width="1.8"/>
  <text x="346" y="42" font-size="13" font-weight="700" fill="#0c4a6e">PPC-018 Native Corpus in R2</text>
  <text x="346" y="72" font-size="12" fill="#0f172a">Documents: {m['corpus_docs']} across {m['corpus_batches']} cutoff batches</text>
  <text x="346" y="96" font-size="12" fill="#0f172a">Formats: {m['corpus_formats']} (PDF, PPTX, DOCX, XLSX,</text>
  <text x="346" y="114" font-size="12" fill="#0f172a">EML, VTT, chat, 18 Plotly HTML, MD, CSV, TXT, JSON)</text>
  <text x="346" y="140" font-size="12" fill="#0f172a">Author: Kimi 3.1 Pro (live, cutoff-isolated)</text>
  <text x="346" y="164" font-size="12" fill="#0f172a">XLSX formulas: {m['corpus_xlsx_variance']} variance checks</text>
  <text x="346" y="194" font-size="11.5" font-weight="700" fill="#0f766e">Validated against ece-contracts-v1.0.0</text>
</svg>"""

    if svg_key == "verification_pyramid":
        return f"""<svg viewBox="0 0 640 240" class="diagram-svg" role="img" aria-label="Four-layer verification pyramid">
  <rect x="130" y="14" width="380" height="44" rx="8" fill="#ede9fe" stroke="#6d28d9" stroke-width="1.8"/>
  <text x="320" y="34" text-anchor="middle" font-size="12" font-weight="700" fill="#4c1d95">4. Empirical Realism &amp; Anti-Leak</text>
  <text x="320" y="50" text-anchor="middle" font-size="10.5" fill="#334155">MIT FCC spectra, 30.0% Turing test, value leak scan, HTTP 403</text>
  <rect x="92" y="68" width="456" height="44" rx="8" fill="#e0f2fe" stroke="#0369a1" stroke-width="1.8"/>
  <text x="320" y="88" text-anchor="middle" font-size="12" font-weight="700" fill="#0c4a6e">3. Numerical Convergence &amp; Parity</text>
  <text x="320" y="104" text-anchor="middle" font-size="10.5" fill="#334155">60s/10s/1s steps, IDAS MMS, 243-pt SVD, 880 PR VLE cells, Databricks parity</text>
  <rect x="54" y="122" width="532" height="44" rx="8" fill="#e6f4f1" stroke="#0f766e" stroke-width="1.8"/>
  <text x="320" y="142" text-anchor="middle" font-size="12" font-weight="700" fill="#134e4a">2. Symbolic SMT, Property &amp; Nonlinear Proofs</text>
  <text x="320" y="158" text-anchor="middle" font-size="10.5" fill="#334155">Z3, Hypothesis and optional local dReal4 (PO-18, delta=1e-3)</text>
  <rect x="16" y="176" width="608" height="48" rx="8" fill="#fef3c7" stroke="#b45309" stroke-width="1.8"/>
  <text x="320" y="197" text-anchor="middle" font-size="12" font-weight="700" fill="#78350f">1. Discrete Protocol Model Checking &amp; Repo Consistency CI</text>
  <text x="320" y="214" text-anchor="middle" font-size="10.5" fill="#334155">Quint + Apalache ({m['quint_specs']} specs + {m['quint_controls']} failing mutants), {m['check_sh_sections']}-section scripts/check.sh, Playwright E2E tests</text>
</svg>"""

    # roadmap_r6
    return f"""<svg viewBox="0 0 640 240" class="diagram-svg" role="img" aria-label="Qualification scorecard and path to R6">
  <rect x="14" y="20" width="290" height="200" rx="10" fill="#ecfdf5" stroke="#0f766e" stroke-width="2"/>
  <text x="30" y="48" font-size="12" font-weight="700" fill="#134e4a">Recorded R6 ({m['r6_verdict']})</text>
  <text x="30" y="78" font-size="12" fill="#0f172a">PPC-VERIFY-001: {m['r6_families_passed']} / {m['r6_families_total']} families passed</text>
  <text x="30" y="104" font-size="12" fill="#0f172a">Upstream contracts: {m['approved_adapters']} / {m['total_adapters']} approved</text>
  <text x="30" y="130" font-size="12" fill="#0f172a">Past approvals: {m['po_accepted_total']} / {m['po_register_total']} accepted</text>
  <text x="30" y="156" font-size="12" fill="#0f172a">Archived PPC-018 record: {m['corpus_r2_reconciled']} R2 objects</text>
  <text x="30" y="182" font-size="12" fill="#0f172a">CI jobs: checks, quint, web-e2e</text>
  <rect x="336" y="20" width="290" height="200" rx="10" fill="#fef3c7" stroke="#b45309" stroke-width="2"/>
  <text x="352" y="48" font-size="13.5" font-weight="700" fill="#78350f">Conditions for full R6</text>
  <text x="352" y="80" font-size="12" font-weight="700" fill="#0f172a">1. Owner authorizes adoption</text>
  <text x="352" y="100" font-size="11.5" fill="#334155">ds-business-process/1.0 ontology release</text>
  <text x="352" y="130" font-size="12" font-weight="700" fill="#0f172a">2. Review EPM under PPC-017</text>
  <text x="352" y="150" font-size="11.5" fill="#334155">Check release evidence and conformance</text>
  <text x="352" y="180" font-size="12" font-weight="700" fill="#0f172a">3. Execute WP-7D (PR-7.7)</text>
  <text x="352" y="200" font-size="11.5" fill="#334155">Independent review (PPC-REVIEW-009)</text>
</svg>"""


def render_html_deck(slides: list[SlideSpec], metrics: dict[str, Any]) -> str:
    """Render a self-contained offline 12-slide interactive HTML presentation deck."""
    slide_sections: list[str] = []
    for s in slides:
        bullets_html = "\n".join(f"<li>{html.escape(b)}</li>" for b in s.bullets)
        cards_html = "\n".join(
            f'<div class="stat-card"><div class="stat-val">{html.escape(val)}</div>'
            f'<div class="stat-desc">{html.escape(desc)}</div></div>'
            for val, desc in s.cards
        )
        svg_html = _render_svg(s.svg_key, metrics)
        active_cls = " active" if s.number == 1 else ""
        slide_sections.append(
            f"""<section class="slide{active_cls}" data-slide="{s.number}" aria-label="Slide {s.number}: {html.escape(s.title)}">
  <div class="slide-header">
    <div class="kicker">{html.escape(s.kicker)}</div>
    <h1>{html.escape(s.title)}</h1>
    <p class="subtitle">{html.escape(s.subtitle)}</p>
  </div>
  <div class="slide-body">
    <div class="col-left">
      <ul class="bullet-list">
        {bullets_html}
      </ul>
      <div class="card-grid">
        {cards_html}
      </div>
    </div>
    <div class="col-right">
      <div class="visual-frame">
        {svg_html}
      </div>
    </div>
  </div>
  <aside class="speaker-notes" aria-label="Speaker notes for slide {s.number}">
    <div class="notes-label">Speaker notes</div>
    <p>{html.escape(s.speaker_notes)}</p>
  </aside>
</section>"""
        )

    slides_joined = "\n".join(slide_sections)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PPC-DECK-001: Pearland Petroleum Corporation System Walkthrough</title>
<style>
  :root {{
    --bg: #f4f6f8;
    --surface: #ffffff;
    --ink: #0f172a;
    --muted: #475569;
    --accent: #0f766e;
    --border: #cbd5e1;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    background: var(--bg);
    color: var(--ink);
  }}
  .toolbar {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 10px 24px;
    background: #0f172a;
    color: #f8fafc;
    font-size: 13px;
  }}
  .toolbar-left {{ display: flex; align-items: center; gap: 12px; }}
  .toolbar-right {{ display: flex; align-items: center; gap: 8px; }}
  .pill {{
    background: #0f766e;
    color: #ffffff;
    padding: 2px 8px;
    border-radius: 999px;
    font-weight: 700;
    font-size: 11px;
  }}
  button {{
    background: #1e293b;
    color: #f8fafc;
    border: 1px solid #475569;
    border-radius: 6px;
    padding: 6px 12px;
    cursor: pointer;
    font-size: 13px;
  }}
  button:hover {{ background: #334155; }}
  .deck-stage {{
    max-width: 1280px;
    margin: 20px auto;
    padding: 0 20px 40px;
  }}
  .slide {{
    display: none;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 32px 38px 26px;
    box-shadow: 0 8px 24px rgba(15, 23, 42, 0.08);
    min-height: 640px;
  }}
  .slide.active {{ display: block; }}
  body.overview-mode .slide {{
    display: block;
    margin-bottom: 24px;
    min-height: auto;
  }}
  .kicker {{
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 0.04em;
    color: var(--accent);
    text-transform: uppercase;
    margin-bottom: 6px;
  }}
  h1 {{
    margin: 0 0 8px;
    font-size: 28px;
    line-height: 1.2;
  }}
  .subtitle {{
    margin: 0 0 20px;
    font-size: 15px;
    color: var(--muted);
  }}
  .slide-body {{
    display: grid;
    grid-template-columns: 1.05fr 1.1fr;
    gap: 24px;
    align-items: start;
  }}
  .bullet-list {{
    margin: 0 0 18px;
    padding-left: 20px;
    font-size: 14.5px;
    line-height: 1.5;
  }}
  .bullet-list li {{ margin-bottom: 10px; }}
  .card-grid {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 10px;
  }}
  .stat-card {{
    background: #f8fafc;
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px 12px;
  }}
  .stat-val {{
    font-size: 14px;
    font-weight: 700;
    color: #0f172a;
    margin-bottom: 3px;
  }}
  .stat-desc {{
    font-size: 12px;
    color: var(--muted);
    line-height: 1.35;
  }}
  .visual-frame {{
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 10px;
    padding: 12px;
  }}
  .diagram-svg {{
    width: 100%;
    height: auto;
    display: block;
  }}
  .speaker-notes {{
    margin-top: 22px;
    padding: 14px 16px;
    background: #f8fafc;
    border-left: 4px solid var(--accent);
    border-radius: 6px;
    font-size: 13.5px;
    line-height: 1.5;
    color: #334155;
  }}
  body.hide-notes .speaker-notes {{ display: none; }}
  .notes-label {{
    font-size: 11px;
    font-weight: 700;
    text-transform: uppercase;
    color: var(--accent);
    margin-bottom: 4px;
  }}
  .speaker-notes p {{ margin: 0; }}
  .footer-meta {{
    max-width: 1280px;
    margin: 0 auto 24px;
    padding: 0 20px;
    font-size: 12px;
    color: var(--muted);
    display: flex;
    justify-content: space-between;
  }}
  @media (max-width: 960px) {{
    .slide-body {{ grid-template-columns: minmax(0, 1fr); }}
    .toolbar, .toolbar-left, .toolbar-right {{ flex-wrap: wrap; gap: 8px; }}
  }}
  @media (max-width: 540px) {{
    .slide, .toolbar {{ padding: 14px; overflow-wrap: anywhere; }}
    .card-grid {{ grid-template-columns: minmax(0, 1fr); }}
    .footer-meta {{ flex-direction: column; }}
  }}
  @media print {{
    .toolbar, .footer-meta {{ display: none; }}
    .slide {{ display: block !important; page-break-after: always; box-shadow: none; }}
  }}
</style>
</head>
<body>
<header class="toolbar">
  <div class="toolbar-left">
    <span class="pill">PPC-DECK-001</span>
    <strong>Pearland Petroleum Corporation (Fictional Synthetic Enterprise)</strong>
    <span id="slide-counter">1 / {len(slides)}</span>
  </div>
  <div class="toolbar-right">
    <button type="button" id="btn-prev">Prev</button>
    <button type="button" id="btn-next">Next</button>
    <button type="button" id="btn-notes">Toggle Notes (S)</button>
    <button type="button" id="btn-overview">All Slides (G)</button>
  </div>
</header>
<main class="deck-stage">
{slides_joined}
</main>
<footer class="footer-meta">
  <span>Source: PPC-GUIDE-001 ({metrics['guide_sha12']}) | Status: {html.escape(metrics['r6_verdict'])}</span>
  <span>Keyboard: Left/Right arrows to navigate, S for notes, G for all-slides view</span>
</footer>
<script>
(function() {{
  const slides = Array.from(document.querySelectorAll(".slide"));
  const counter = document.getElementById("slide-counter");
  let idx = 0;
  function show(n) {{
    idx = (n + slides.length) % slides.length;
    slides.forEach((el, i) => el.classList.toggle("active", i === idx));
    counter.textContent = (idx + 1) + " / " + slides.length;
  }}
  document.getElementById("btn-prev").addEventListener("click", () => show(idx - 1));
  document.getElementById("btn-next").addEventListener("click", () => show(idx + 1));
  document.getElementById("btn-notes").addEventListener("click", () => document.body.classList.toggle("hide-notes"));
  document.getElementById("btn-overview").addEventListener("click", () => document.body.classList.toggle("overview-mode"));
  window.addEventListener("keydown", (e) => {{
    if (e.key === "ArrowRight" || e.key === " ") {{ e.preventDefault(); show(idx + 1); }}
    else if (e.key === "ArrowLeft") {{ e.preventDefault(); show(idx - 1); }}
    else if (e.key.toLowerCase() === "s") {{ document.body.classList.toggle("hide-notes"); }}
    else if (e.key.toLowerCase() === "g") {{ document.body.classList.toggle("overview-mode"); }}
  }});
}})();
</script>
</body>
</html>
"""


def _canonicalize_ooxml_zip(raw_bytes: bytes) -> bytes:
    """Normalize ZIP timestamps, permissions, and entry order for byte-identical PPTX builds."""
    in_buf = io.BytesIO(raw_bytes)
    out_buf = io.BytesIO()
    with zipfile.ZipFile(in_buf, "r") as zin, zipfile.ZipFile(
        out_buf, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for name in sorted(zin.namelist()):
            data = zin.read(name)
            zi = zipfile.ZipInfo(filename=name, date_time=CANONICAL_ZIP_DT)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            zout.writestr(zi, data)
    return out_buf.getvalue()


def render_pptx_deck(slides: list[SlideSpec], metrics: dict[str, Any]) -> bytes:
    """Build a deterministic 16:9 PowerPoint deck with cards and speaker notes on all 12 slides."""
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches, Pt

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    prs.core_properties.author = "Pearland Petroleum Corporation"
    prs.core_properties.title = "PPC-DECK-001: System Walkthrough and Build Story"
    prs.core_properties.subject = f"PPC-GUIDE-001 ({metrics['guide_sha12']})"
    prs.core_properties.created = CANONICAL_PPTX_DT
    prs.core_properties.modified = CANONICAL_PPTX_DT
    prs.core_properties.last_modified_by = "scripts/build_newcomer_deck.py"

    blank_layout = prs.slide_layouts[6]
    teal = RGBColor(15, 118, 110)
    slate = RGBColor(15, 23, 42)
    muted = RGBColor(71, 85, 105)
    card_bg = RGBColor(248, 250, 252)
    border = RGBColor(203, 213, 225)
    white = RGBColor(255, 255, 255)

    for s in slides:
        slide = prs.slides.add_slide(blank_layout)

        # Top header band
        band = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(0.42)
        )
        band.fill.solid()
        band.fill.fore_color.rgb = slate
        band.line.fill.background()
        tf_band = band.text_frame
        tf_band.margin_left = Inches(0.45)
        tf_band.margin_top = Inches(0.08)
        p_band = tf_band.paragraphs[0]
        p_band.text = f"PPC-DECK-001 | {s.kicker} | Fictional Synthetic Enterprise"
        p_band.font.size = Pt(11)
        p_band.font.bold = True
        p_band.font.color.rgb = white

        # Title and subtitle
        title_box = slide.shapes.add_textbox(Inches(0.55), Inches(0.62), Inches(12.2), Inches(0.65))
        p_title = title_box.text_frame.paragraphs[0]
        p_title.text = s.title
        p_title.font.size = Pt(26)
        p_title.font.bold = True
        p_title.font.color.rgb = slate

        sub_box = slide.shapes.add_textbox(Inches(0.55), Inches(1.22), Inches(12.2), Inches(0.45))
        sub_box.text_frame.word_wrap = True
        p_sub = sub_box.text_frame.paragraphs[0]
        p_sub.text = s.subtitle
        p_sub.font.size = Pt(14)
        p_sub.font.color.rgb = muted

        # Left column bullets
        bullet_box = slide.shapes.add_textbox(Inches(0.55), Inches(1.82), Inches(7.45), Inches(4.85))
        tf_b = bullet_box.text_frame
        tf_b.word_wrap = True
        for b_idx, bullet in enumerate(s.bullets):
            p = tf_b.paragraphs[0] if b_idx == 0 else tf_b.add_paragraph()
            p.text = f"- {bullet}"
            p.font.size = Pt(14)
            p.font.color.rgb = slate
            p.space_after = Pt(10)

        # Right column 4 metric/mechanism cards
        for c_idx, (c_val, c_desc) in enumerate(s.cards):
            top = Inches(1.82 + c_idx * 1.18)
            card = slide.shapes.add_shape(
                MSO_SHAPE.ROUNDED_RECTANGLE, Inches(8.25), top, Inches(4.55), Inches(1.04)
            )
            card.fill.solid()
            card.fill.fore_color.rgb = card_bg
            card.line.color.rgb = border
            card.line.width = Pt(1.2)
            ctf = card.text_frame
            ctf.word_wrap = True
            ctf.margin_left = Inches(0.16)
            ctf.margin_right = Inches(0.14)
            ctf.margin_top = Inches(0.1)
            cp1 = ctf.paragraphs[0]
            cp1.text = c_val
            cp1.font.size = Pt(14)
            cp1.font.bold = True
            cp1.font.color.rgb = teal
            cp2 = ctf.add_paragraph()
            cp2.text = c_desc
            cp2.font.size = Pt(11.5)
            cp2.font.color.rgb = muted
            cp2.space_before = Pt(3)

        # Footer
        foot_box = slide.shapes.add_textbox(Inches(0.55), Inches(6.95), Inches(12.2), Inches(0.35))
        p_foot = foot_box.text_frame.paragraphs[0]
        p_foot.text = (
            f"Source: PPC-GUIDE-001 ({metrics['guide_sha12']}) | "
            f"Status: {metrics['r6_verdict']} | Slide {s.number} of {len(slides)}"
        )
        p_foot.font.size = Pt(10)
        p_foot.font.color.rgb = muted

        # Speaker notes
        notes_slide = slide.notes_slide
        notes_slide.notes_text_frame.text = s.speaker_notes

    raw_buf = io.BytesIO()
    prs.save(raw_buf)
    return _canonicalize_ooxml_zip(raw_buf.getvalue())


def write_deck(html_path: Path = DECK_HTML, pptx_path: Path = DECK_PPTX) -> tuple[int, int]:
    metrics = load_verified_metrics()
    slides = build_slides(metrics)
    html_text = render_html_deck(slides, metrics)
    pptx_bytes = render_pptx_deck(slides, metrics)
    html_path.parent.mkdir(parents=True, exist_ok=True)
    html_path.write_text(html_text, encoding="utf-8")
    pptx_path.write_bytes(pptx_bytes)
    return len(html_text), len(pptx_bytes)


def check_deck(html_path: Path = DECK_HTML, pptx_path: Path = DECK_PPTX) -> bool:
    if not html_path.exists() or not pptx_path.exists():
        return False
    metrics = load_verified_metrics()
    slides = build_slides(metrics)
    expected_html = render_html_deck(slides, metrics)
    expected_pptx = render_pptx_deck(slides, metrics)
    return (
        html_path.read_text(encoding="utf-8") == expected_html
        and pptx_path.read_bytes() == expected_pptx
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build or check PPC-DECK-001 newcomer slide deck.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--write", action="store_true", help="Regenerate HTML and PPTX decks.")
    group.add_argument("--check", action="store_true", help="Fail if HTML or PPTX drifted.")
    args = parser.parse_args(argv)

    if args.write:
        html_len, pptx_len = write_deck()
        print(f"Wrote {DECK_HTML.relative_to(PPC_ROOT)} ({html_len} chars)")
        print(f"Wrote {DECK_PPTX.relative_to(PPC_ROOT)} ({pptx_len} bytes)")
        return 0

    if check_deck():
        print(
            f"ok  {DECK_HTML.relative_to(PPC_ROOT)} and {DECK_PPTX.relative_to(PPC_ROOT)} "
            f"match generator"
        )
        return 0

    print(
        f"DRIFT: {DECK_HTML.relative_to(PPC_ROOT)} or {DECK_PPTX.relative_to(PPC_ROOT)} "
        f"does not match scripts/build_newcomer_deck.py --write",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
