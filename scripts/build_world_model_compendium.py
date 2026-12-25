#!/usr/bin/env python3
"""Generate the self-contained HTML Refinery A World Model Compendium (PPC-REVIEW-008)."""
from __future__ import annotations

import argparse
import html
import json
import sys
from pathlib import Path
from typing import Any

PPC_ROOT = Path(__file__).resolve().parent.parent
if __package__ in (None, ""):
    sys.path.insert(0, str(PPC_ROOT))

from scripts.build_program_build_log import r6_record
from scripts.quint_checks import MODELS, MUTANTS
from scripts.verification_report import ARCHIVES, OPTIONAL
from scripts.verify_tests import SUITES

OUT_REPO = (
    PPC_ROOT
    / "docs"
    / "enterprise-architecture"
    / "independent-review"
    / "PPC-REVIEW-008_Refinery_A_World_Model_Compendium.html"
)


def _esc(val: Any) -> str:
    return html.escape(str(val), quote=True)


# Historical reference bytes at the audit snapshot (6d10d23). These four
# files are outside its signed twelve-row inventory. Verify their pins in CI.
REFERENCE_SHA256 = {
    "docs/enterprise-architecture/independent-review/PPC-REVIEW-005_PO-12a_Refinery_A_Empirical_Plausibility_Benchmark_Report.md":
        "d729d0c4f008e9113407fe7d0849f103c9dcc913aea31cb8aca727ed5cbd3283",
    "verification/quint/po14_sis_safety.qnt":
        "4be771ffbcdec57249b58bb97341be350e5e58c0c07e8b4eb27325e1771b2a44",
    "verification/quint/po15_sparkplug_lifecycle.qnt":
        "ad77f6fd840e5c88b04225162365bc28618dce922ab33d103612dfd551e01c26",
    "verification/quint/po19_tank_cert_and_crude_switch.qnt":
        "16feb1d621595169c6b931decaa2eb2e42ecfec6fc72ce154a89f08184be5ee3",
}


def _scope_rows() -> str:
    """Map each possible report key to its test, model or generated control."""
    rows = []

    def add(key, claim, tools, files):
        source = "<br>".join(f"<code>{_esc(item)}</code>" for item in files)
        rows.append(f"<tr><td><code>{_esc(key)}</code></td><td>{_esc(claim)}</td>"
                    f"<td>{_esc(tools)}</td><td>{source}</td></tr>")

    def case_path(case):
        module, test = case.rsplit(".", 1)
        return module.rsplit(".", 1)[0].replace(".", "/") + ".py", test

    for key, suite in SUITES.items():
        add(key, suite.claims, ", ".join(["Python", *suite.packages]), suite.tests)
    add("crosshair", "Pure-Python contracts · bounded symbolic checks (ADR-0090)", "CrossHair and Z3",
        ["verification/crosshair/contracts.toml", "verification/crosshair/report.py"])
    for case, (key, filename) in ARCHIVES.items():
        add(key, "Archived evidence", "Python", (*case_path(case), f"fixtures/golden/{filename}"))
    for case, key in OPTIONAL.items():
        tools = "Python, Docker and dReal" if key == "dreal" else "Python"
        add(key, "Optional execution", tools, case_path(case))
    add("quint-cli", "CLI version", "Quint", ["scripts/quint_checks.py"])
    for key, (invariant, steps) in MODELS.items():
        add(key, f"{invariant}, at least {steps} steps", "Quint and Apalache", [f"verification/quint/{key}.qnt"])
    for key, (model, invariant, limit, _) in MUTANTS.items():
        add(key, f"Control for {invariant}, up to {limit} steps", "Quint and Apalache",
            [f"verification/quint/{model}.qnt", "scripts/quint_checks.py"])
    add("po09-traces", "Sampled simulator comparison", "Quint, Python and NumPy",
        ["verification/quint/po09_trace.py", "verification/quint/po09_branch_isolation.qnt"])
    return "".join(rows)


def build_compendium() -> str:
    wm1 = json.loads((PPC_ROOT / "fixtures/golden/wm1_level_e_validation_evidence.json").read_text(encoding="utf-8"))
    wm2 = json.loads((PPC_ROOT / "fixtures/golden/wm2_fcc_validation_evidence.json").read_text(encoding="utf-8"))
    po18 = json.loads((PPC_ROOT / "fixtures/golden/po18_dreal4_verification_evidence.json").read_text(encoding="utf-8"))
    wm3 = json.loads((PPC_ROOT / "fixtures/golden/wm3_plantwide_validation_evidence.json").read_text(encoding="utf-8"))
    r6 = json.loads((PPC_ROOT / "fixtures/golden/r6_provisional_qualification_evidence.json").read_text(encoding="utf-8"))
    po_audit = json.loads((PPC_ROOT / "fixtures/golden/po01_po12b_verification_audit.json").read_text(encoding="utf-8"))
    eq_v = json.loads((PPC_ROOT / "fixtures/golden/equinor_crude_assays_vintage.json").read_text(encoding="utf-8"))
    turing_att = json.loads((PPC_ROOT / "fixtures/golden/wm3_blind_turing_attestation.json").read_text(encoding="utf-8"))

    # The owner decision applies to the historical audit. Later proof inputs have
    # their own inventory. Never show a working-tree digest beside that approval.
    archived = {
        artifact["path"]: artifact["sha256"][:12]
        for row in po_audit["obligations"]
        for artifact in row["verified_artifacts"]
    }
    changes = json.loads((PPC_ROOT / "verification/changed_proof_inputs.json").read_text(encoding="utf-8"))
    change_rows = "".join(
        f"<li><code>{_esc(path)}</code> &mdash; archived <code>{archived[path]}</code>, current <code>{_esc(digest[:12])}</code></li>"
        for path, digest in sorted(changes.items())
    )

    # Complete PO-01..PO-20 matrix
    po_rows = [
        ("PO-01", "Continuous tank working bounds (no intermediate overflow/underflow)", "quint z3", "Quint (po01_tank_bounds.qnt) + Z3 QF_LRA + Hypothesis", "accepted", "ADR-0078", f"po01_tank_bounds.qnt ({archived['verification/quint/po01_tank_bounds.qnt']})"),
        ("PO-02", "Plant-wide mass, element, and transfer conservation (<= 1e-9 relative)", "numerical empirical", "Hypothesis (300 examples) + analytical balance oracle", "accepted", "ADR-0078", f"test_proof_obligations.py ({archived['verification/z3/test_proof_obligations.py']})"),
        ("PO-03", "No duplicate physical or analytical effect on retry or two-stage crash", "quint", "Quint (po03_idempotency.qnt) + atomic outbox/inbox & Delta txn", "accepted", "ADR-0078", f"po03_idempotency.qnt ({archived['verification/quint/po03_idempotency.qnt']})"),
        ("PO-04", "No double allocation of shared hydrogen or utilities (SCN-A-H2CONT)", "z3", "Z3 SMT linear invariant + LP infeasibility gate", "accepted", "ADR-0078", f"test_proof_obligations.py ({archived['verification/z3/test_proof_obligations.py']})"),
        ("PO-05", "HCU compressor, quench, P_H2, and mass-basis monotonicity", "z3 empirical", "Z3 monotonicity proof + GPSA Ch. 13 polytropic head & EQ-05 tests", "accepted", "ADR-0078", f"test_world_kernel.py ({archived['tests/test_world_kernel.py']})"),
        ("PO-06", "FCC 4-lump mass/coke/heat closure and air-blower ceiling", "z3 numerical", "Hypothesis positive-CCR closure + RK4 analytical oracle", "accepted", "ADR-0078", f"test_world_kernel.py ({archived['tests/test_world_kernel.py']})"),
        ("PO-07", "Blend property validity and quality-hold release gate", "z3 numerical", "Hypothesis Chevron RVP convexity + RT-70/ASTM D975 oracle", "accepted", "ADR-0078", f"test_world_kernel.py ({archived['tests/test_world_kernel.py']})"),
        ("PO-08", "Reader-as-of temporal cutoff and zero disclosure", "quint", "Quint non-interference (po08_noninterference.qnt) + INFO-001 suite", "accepted", "ADR-0078", f"po08_noninterference.qnt ({archived['verification/quint/po08_noninterference.qnt']})"),
        ("PO-09", "Scenario branch isolation and paired RNG invariance", "quint numerical", "Quint (po09_branch_isolation.qnt) + deterministic replay diff", "accepted", "ADR-0078", f"po09_branch_isolation.qnt ({archived['verification/quint/po09_branch_isolation.qnt']})"),
        ("PO-10", "Consequential action exact-payload authorization and idempotency", "quint", "Quint (po10_policy_authorization.qnt) + PolicyGateService battery", "accepted", "ADR-0078", f"po10_policy_authorization.qnt ({archived['verification/quint/po10_policy_authorization.qnt']})"),
        ("PO-11", "Numerical convergence (60s/10s/1s) and America/Chicago DST parity", "numerical", "Step-refinement convergence + 23h/25h DST parity check", "accepted", "ADR-0078", f"test_world_kernel.py ({archived['tests/test_world_kernel.py']})"),
        ("PO-12a", "Refinery A empirical plausibility (plant C3+ +2.5%..+4.5%, HCU C5+ +4%..+10%)", "empirical", "EIA PADD 3, Gary-Handwerk, Maples, GPSA benchmark report", "accepted with conditions", "ADR-0062", f"PPC-REVIEW-005 ({REFERENCE_SHA256['docs/enterprise-architecture/independent-review/PPC-REVIEW-005_PO-12a_Refinery_A_Empirical_Plausibility_Benchmark_Report.md'][:12]})"),
        ("PO-12b", "Measurable UC-3 Planning LP calibration error and closed-loop feasibility", "numerical empirical", "Closed-loop reduced Pyomo+HiGHS LP vs WP-1 WorldKernel", "accepted", "ADR-0078", f"test_wp3a_planning_lp.py ({archived['tests/test_wp3a_planning_lp.py']})"),
        ("PO-13", "Realism skin leaves canonical truth bit-identical; measured values obey invariants", "z3 numerical", "Derandomized Hypothesis (>=200 examples) + replay digest diff", "accepted with conditions", "ADR-0072 / ADR-0074", f"wm1_level_e_validation ({wm1['evidence_digest_sha256'][:12]})"),
        ("PO-14", "Isolated IEC 61511 SIS 2oo3 voting, Cause & Effect matrix, and latched trips", "quint z3", "Z3 voting truth table + Quint (po14_sis_safety.qnt, 2 mutants)", "accepted with conditions", "ADR-0072 / ADR-0074", f"po14_sis_safety.qnt ({REFERENCE_SHA256['verification/quint/po14_sis_safety.qnt'][:12]})"),
        ("PO-15", "Sparkplug B and OPC UA session order, mod-256 seq, and quality parity", "quint z3", "Quint (po15_sparkplug_lifecycle.qnt, 1 mutant) + asyncua loopback", "accepted with conditions", "ADR-0072 / ADR-0074", f"po15_sparkplug_lifecycle.qnt ({REFERENCE_SHA256['verification/quint/po15_sparkplug_lifecycle.qnt'][:12]})"),
        ("PO-16", "Method of Manufactured Solutions (IDAS tolerance refinement) for lumped FCC DAE", "numerical", "Production-DAE MMS across rtol in {1e-4, 1e-6, 1e-8} + wrong-source mutant", "accepted with conditions", "ADR-0074 / ADR-0075", f"wm2_fcc_validation ({wm2['evidence_digest_sha256'][:12]})"),
        ("PO-17", "FCC DAE index 1 across 243-point operating grid and all 481 C5 trajectory samples", "numerical", "CasADi symbolic Jacobian sprank + scaled 2-norm SVD (<= 1e8)", "accepted with conditions", "ADR-0073 / ADR-0074", f"wm2_fcc_validation ({wm2['evidence_digest_sha256'][:12]})"),
        ("PO-18", "Nonlinear Arrhenius monotonicity, 4-lump simplex faces, and Rachford-Rice root uniqueness", "dreal4", "dReal v4.21.06.1 delta-complete SMT at delta=1e-3 + delta-sat mutant", "accepted with conditions", "ADR-0076", f"po18_dreal4_evidence ({po18['evidence_digest_sha256'][:12]})"),
        ("PO-19", "Tank certification and make-before-break crude-switch safety and liveness", "quint", "Quint Apalache max-steps=12 (80 states, 3 mutants) + 308-edge BFS parity", "accepted with conditions", "ADR-0076", f"po19_tank_cert...qnt ({REFERENCE_SHA256['verification/quint/po19_tank_cert_and_crude_switch.qnt'][:12]})"),
        ("PO-20", "Output bounds on optional fast surrogate (non-triggered; PR table used instead)", "numerical", "Validated non-triggered exit report (surrogate_shipped=false)", "planned (not triggered)", "ADR-0071", f"wm3_plantwide_validation ({wm3['evidence_digest_sha256'][:12]})"),
    ]

    po_table_rows = []
    for po_id, prop, tags, method, status, adr, ref in po_rows:
        badge_cls = "ok" if status.startswith("accepted") else "warn"
        po_table_rows.append(
            f"""<tr data-layers="{_esc(tags)}">
              <td><span class="po-id">{_esc(po_id)}</span></td>
              <td><strong>{_esc(prop)}</strong><div class="sub">{_esc(method)}</div></td>
              <td><span class="badge {badge_cls}">{_esc(status)}</span><div class="sub mono">{_esc(adr)}</div></td>
              <td class="mono">{_esc(ref)}</td>
            </tr>"""
        )

    turing_episodes = [
        ("WM3-EP-01", "SYNTHETIC", "4/5", "REAL", "Miss"),
        ("WM3-EP-02", "REAL", "4/5", "REAL", "Correct"),
        ("WM3-EP-03", "SYNTHETIC", "4/5", "SYNTHETIC", "Correct"),
        ("WM3-EP-04", "REAL", "4/5", "SYNTHETIC", "Miss"),
        ("WM3-EP-05", "SYNTHETIC", "4/5", "REAL", "Miss"),
        ("WM3-EP-06", "REAL", "3/5", "SYNTHETIC", "Miss"),
        ("WM3-EP-07", "SYNTHETIC", "4/5", "REAL", "Miss"),
        ("WM3-EP-08", "SYNTHETIC", "3/5", "REAL", "Miss"),
        ("WM3-EP-09", "REAL", "3/5", "SYNTHETIC", "Miss"),
        ("WM3-EP-10", "SYNTHETIC", "3/5", "SYNTHETIC", "Correct"),
    ]
    turing_rows_html = "\n".join(
        f"""<tr>
          <td class="mono"><strong>{_esc(ep)}</strong></td>
          <td>{_esc(guess)}</td>
          <td>{_esc(conf)}</td>
          <td><strong>{_esc(truth)}</strong></td>
          <td><span class="badge {'ok' if out == 'Correct' else 'muted-badge'}">{_esc(out)}</span></td>
        </tr>"""
        for ep, guess, conf, truth, out in turing_episodes
    )

    wm3_ep = wm3["ebert_panchal_preheat_fouling"]
    wm3_wabt = wm3["hydroprocessing_wabt_aging"]
    wm3_pr = wm3["tabulated_peng_robinson_thermo"]
    wm3_c7 = wm3["holdout_sgc_crude_switch_transient"]
    wm2_c5 = wm2["level_c_dynamic_step_and_speed"]
    wm2_d = wm2["level_d_cep_fcc_benchmark"]

    html_doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PPC-REVIEW-008: Refinery A World Model Compendium</title>
<style>
:root {{
  --bg: #f8fafc;
  --surface: #ffffff;
  --ink: #0f172a;
  --muted: #475569;
  --border: #e2e8f0;
  --accent: #0f766e;
  --accent-dark: #115e59;
  --exposure-bg: #fffbeb;
  --exposure-ink: #92400e;
  --exposure-border: #fcd34d;
  --model-bg: #ecfdf5;
  --model-ink: #065f46;
  --model-border: #6ee7b7;
  --code-bg: #f1f5f9;
}}
* {{ box-sizing: border-box; }}
html {{ scroll-behavior: smooth; }}
body {{
  margin: 0;
  font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  background: var(--bg);
  color: var(--ink);
  font-variant-numeric: tabular-nums;
  line-height: 1.55;
}}
.mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; font-size: 12px; overflow-wrap: anywhere; }}
.topbar {{
  background: #0f172a;
  color: #f8fafc;
  padding: 18px 28px;
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
}}
.brand-row {{ display: flex; align-items: center; gap: 14px; }}
.brand-tag {{
  background: var(--accent);
  color: #ffffff;
  font-weight: 700;
  font-size: 12px;
  letter-spacing: 0.08em;
  padding: 6px 10px;
  border-radius: 6px;
}}
.topbar h1 {{ margin: 0; font-size: 19px; font-weight: 600; }}
.topbar-sub {{ font-size: 12px; color: #94a3b8; margin-top: 2px; }}
.pill-row {{ display: flex; flex-wrap: wrap; gap: 8px; }}
.top-pill {{
  background: #1e293b;
  border: 1px solid #334155;
  padding: 5px 10px;
  border-radius: 6px;
  font-size: 12px;
  color: #e2e8f0;
}}
.layout {{
  max-width: 1320px;
  margin: 0 auto;
  padding: 24px;
  display: grid;
  grid-template-columns: 240px minmax(0, 1fr);
  gap: 24px;
  align-items: start;
}}
@media (max-width: 960px) {{
  .layout {{ grid-template-columns: minmax(0, 1fr); }}
  .toc {{ position: static !important; }}
}}
.toc {{
  position: sticky;
  top: 20px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 16px;
}}
.toc h3 {{
  margin: 0 0 10px;
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: var(--muted);
}}
.toc a {{
  display: block;
  padding: 6px 8px;
  border-radius: 6px;
  text-decoration: none;
  color: var(--ink);
  font-size: 13px;
  margin-bottom: 2px;
}}
.toc a:hover {{ background: #f1f5f9; color: var(--accent-dark); }}
.main-col {{ display: flex; flex-direction: column; gap: 22px; min-width: 0; }}
.kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 12px; }}
.kpi {{
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px 16px;
  min-width: 0;
}}
.kpi-label {{ font-size: 11px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); }}
.kpi-val {{ font-size: 20px; font-weight: 700; margin-top: 4px; color: var(--ink); }}
.kpi-sub {{ font-size: 12px; color: var(--muted); margin-top: 2px; }}
.card {{
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 22px 24px;
  min-width: 0;
}}
.card h2 {{ margin: 0 0 8px; font-size: 18px; color: var(--ink); }}
.card h3 {{ margin: 18px 0 8px; font-size: 15px; color: var(--accent-dark); }}
.lead {{ margin: 0 0 14px; color: var(--muted); font-size: 14px; }}
.eq-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(310px, 1fr)); gap: 12px; margin-top: 10px; }}
.eq-box {{
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 14px 16px;
  background: #fcfdff;
  min-width: 0;
}}
.eq-head {{ display: flex; justify-content: space-between; align-items: baseline; gap: 8px; margin-bottom: 6px; }}
.eq-id {{
  background: #0f172a;
  color: #fff;
  font-size: 11px;
  font-weight: 700;
  padding: 2px 7px;
  border-radius: 4px;
}}
.formula {{
  background: var(--code-bg);
  border-left: 3px solid var(--accent);
  padding: 9px 12px;
  border-radius: 0 6px 6px 0;
  font-family: "Cambria Math", "STIX Two Math", Georgia, serif;
  font-size: 14.5px;
  margin: 8px 0;
  overflow-x: auto;
}}
.formula sub, .formula sup {{ font-size: 0.72em; }}
.eq-note {{ font-size: 12.5px; color: var(--muted); margin: 0; }}
.table-wrap {{ overflow-x: auto; margin-top: 10px; }}
table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
th, td {{ text-align: left; padding: 10px 12px; border-bottom: 1px solid var(--border); vertical-align: top; }}
th {{ font-size: 11px; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); background: #f8fafc; }}
.sub {{ font-size: 12px; color: var(--muted); margin-top: 2px; }}
.po-id {{
  display: inline-block;
  background: #0f172a;
  color: #ffffff;
  font-weight: 700;
  font-size: 11.5px;
  padding: 2px 7px;
  border-radius: 5px;
}}
.badge {{
  display: inline-block;
  font-size: 11px;
  font-weight: 600;
  padding: 3px 8px;
  border-radius: 999px;
  white-space: nowrap;
}}
.badge.ok {{ background: var(--model-bg); color: var(--model-ink); border: 1px solid var(--model-border); }}
.badge.warn {{ background: var(--exposure-bg); color: var(--exposure-ink); border: 1px solid var(--exposure-border); }}
.badge.muted-badge {{ background: #f1f5f9; color: #475569; border: 1px solid #cbd5e1; }}
.filter-bar {{ display: flex; flex-wrap: wrap; gap: 8px; margin: 10px 0 12px; }}
.filter-btn {{
  padding: 6px 12px;
  border-radius: 6px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink);
  cursor: pointer;
}}
.filter-btn.active {{ background: var(--accent); border-color: var(--accent); color: #ffffff; }}
.notice {{
  background: var(--exposure-bg);
  border: 1px solid var(--exposure-border);
  color: var(--exposure-ink);
  padding: 12px 14px;
  border-radius: 8px;
  font-size: 13px;
  margin-top: 12px;
}}
.ok-callout {{
  background: var(--model-bg);
  border: 1px solid var(--model-border);
  color: var(--model-ink);
  padding: 12px 14px;
  border-radius: 8px;
  font-size: 13px;
  margin-top: 12px;
}}
.svg-wrap {{
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 14px;
  background: #fcfdff;
  overflow-x: auto;
}}
.two-col {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 14px; }}
#scope-filter {{
  width: 21rem;
  max-width: 100%;
  margin: 6px 0;
  padding: 8px 10px;
  font: inherit;
  color: var(--ink);
  border: 1px solid #94a3b8;
  border-radius: 6px;
}}
#scope-filter:focus {{ outline: 2px solid var(--accent); outline-offset: 2px; }}
#scope-count {{ color: var(--muted); font-size: 13px; }}
#scope-table {{ overflow-wrap: anywhere; }}
#scope-table td:first-child {{ color: var(--accent-dark); font-weight: 700; }}
@media (max-width: 760px) {{
  #scope-table thead {{ position: absolute; clip-path: inset(50%); width: 1px; height: 1px; overflow: hidden; }}
  #scope-table tr:not([hidden]), #scope-table td {{ display: block; }}
  #scope-table tr {{ padding: 8px 0; border-top: 1px solid var(--border); }}
  #scope-table td {{ border: 0; padding: 2px; }}
  #scope-table td:nth-child(3) {{ color: var(--muted); }}
}}
@media (max-width: 540px) {{
  body {{ overflow-wrap: anywhere; }}
  .topbar, .layout, .card {{ padding: 14px; }}
  .brand-row {{ flex-wrap: wrap; }}
  .eq-grid, .two-col {{ grid-template-columns: minmax(0, 1fr); }}
}}
@media print {{
  .toc, .filter-bar {{ display: none; }}
  .layout {{ display: block; padding: 0; }}
  .card {{ break-inside: avoid; border: 1px solid #cbd5e1; margin-bottom: 14px; }}
}}
</style>
</head>
<body>
<header class="topbar">
  <div class="brand-row">
    <div class="brand-tag">PPC-REVIEW-008</div>
    <div>
      <h1>Refinery A World Model Compendium: Equations, Formal Verification, and Empirical Record</h1>
      <div class="topbar-sub">Pearland Petroleum Corporation (fictional synthetic enterprise) &middot; Slice 1 + WM-1 + WM-2 + WM-3 &middot; Owner decisions through 2026-11-30 &middot; Current proof changes under ADR-0087</div>
    </div>
  </div>
  <div class="pill-row">
    <span class="top-pill">PO-01..PO-19: Historical approvals</span>
    <span class="top-pill">WM-3: Provisional promoted (ADR-0078)</span>
    <span class="top-pill">Blind Turing: 3/10 (30.0%)</span>
  </div>
</header>

<div class="layout">
  <nav class="toc" aria-label="Compendium sections">
    <h3>Contents</h3>
    <a href="#overview">1. Architecture and truth boundary</a>
    <a href="#slice1-eq">2. Slice 1 equations (EQ-01..EQ-09)</a>
    <a href="#wm1-eq">3. WM-1 realism skin, OT, and SIS</a>
    <a href="#wm2-eq">4. WM-2 dynamic FCC DAE</a>
    <a href="#wm3-eq">5. WM-3 aging, thermo, and assays</a>
    <a href="#formal">6. Four-layer formal verification</a>
    <a href="#verification-scope">6.1 Current checks and source files</a>
    <a href="#empirical">7. Empirical benchmarks (A to E)</a>
    <a href="#turing">8. Blind WM-3 Turing test (30.0%)</a>
    <a href="#digests">9. Frozen evidence ledger</a>
  </nav>

  <main class="main-col">
    <section class="kpi-grid">
      <div class="kpi">
        <div class="kpi-label">Nominal refinery capacity</div>
        <div class="kpi-val">180,000 bbl/day</div>
        <div class="kpi-sub">Refinery A Gulf Coast synthetic basis (30/50/20 blend)</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">Canonical closure tolerance</div>
        <div class="kpi-val">&le; 10<sup>-9</sup> rel</div>
        <div class="kpi-sub">Measured 4.0&times;10<sup>-15</sup> to 8.3&times;10<sup>-15</sup> in WM-3 C/H/S/N/O</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">Historical approvals</div>
        <div class="kpi-val">20 / 21</div>
        <div class="kpi-sub">PO-01..PO-19 accepted (ADR-0062..0078); PO-20 non-triggered</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">Verification methods</div>
        <div class="kpi-val">4 layers</div>
        <div class="kpi-sub">{len(MODELS)} Quint specs ({len(MUTANTS)} mutants), Z3, Hypothesis and optional local dReal4</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">Owner blind Turing score</div>
        <div class="kpi-val">3 / 10 (30.0%)</div>
        <div class="kpi-sub">Well below 60% E7 cap (ADR-0078 provisional promotion)</div>
      </div>
    </section>

    <section class="card" id="overview">
      <h2>1. Architecture and canonical truth boundary</h2>
      <p class="lead">
        Pearland Petroleum Corporation (PPC) is a fictional downstream enterprise simulation designed so downstream agents, data products, and optimization tools can be tested against physically conserved refinery behavior without leaking hidden simulation parameters into observable data.
      </p>
      <p>
        We built the world model in four strictly layered tiers. Every physical quantity carries an explicit provenance class: <code>OBSERVED</code> for pinned public primary data (NOAA/NHC advisories, EIA PADD 3 series, Equinor crude assays, MIT CEP-FCC-Benchmark), <code>SYNTHETIC</code> for fictional Refinery A parameters and simulated telemetry, <code>DERIVED</code> for deterministic transformations and balances, and <code>ESTIMATED</code> for probabilistic or extrapolated values (PyMC disruption posteriors, vacuum-residue hydrogen extrapolation).
      </p>
      <div class="svg-wrap">
        <svg viewBox="0 0 920 275" width="100%" role="img" aria-label="Refinery A four-tier world model architecture and two-bucket R2 boundary">
          <defs>
            <marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
              <path d="M 0 1 L 10 5 L 0 9 z" fill="#475569"/>
            </marker>
          </defs>
          <!-- Tier boxes -->
          <rect x="16" y="20" width="195" height="118" rx="8" fill="#ecfdf5" stroke="#0f766e" stroke-width="1.6"/>
          <text x="28" y="42" font-size="12" font-weight="700" fill="#065f46">Tier 0: Slice 1 Kernel</text>
          <text x="28" y="61" font-size="11" fill="#0f172a">EQ-01..EQ-08 physical models</text>
          <text x="28" y="77" font-size="11" fill="#0f172a">Analytical tank crossing time</text>
          <text x="28" y="93" font-size="11" fill="#0f172a">CDU, HCU, FCC 4-lump, Blend</text>
          <text x="28" y="109" font-size="11" fill="#475569">EQ-09 reduced Pyomo+HiGHS LP</text>
          <text x="28" y="126" font-size="10.5" fill="#065f46">Canonical mass/element truth</text>

          <line x1="211" y1="79" x2="244" y2="79" stroke="#475569" stroke-width="1.6" marker-end="url(#arr)"/>

          <rect x="248" y="20" width="198" height="118" rx="8" fill="#ffffff" stroke="#0f766e" stroke-width="1.6"/>
          <text x="260" y="42" font-size="12" font-weight="700" fill="#0f172a">Tier 1: WM-1 Realism Skin</text>
          <text x="260" y="61" font-size="11" fill="#0f172a">OU bias/drift + valve stiction</text>
          <text x="260" y="77" font-size="11" fill="#0f172a">Velocity PID + SDT historian</text>
          <text x="260" y="93" font-size="11" fill="#0f172a">ISA-18.2 alarms + ASTM LIMS</text>
          <text x="260" y="109" font-size="11" fill="#0f172a">Isolated 2oo3 SIS + OPC UA/SPB</text>
          <text x="260" y="126" font-size="10.5" fill="#0f766e">PO-13: zero kernel mutation</text>

          <line x1="446" y1="79" x2="479" y2="79" stroke="#475569" stroke-width="1.6" marker-end="url(#arr)"/>

          <rect x="483" y="20" width="198" height="118" rx="8" fill="#ffffff" stroke="#0f766e" stroke-width="1.6"/>
          <text x="495" y="42" font-size="12" font-weight="700" fill="#0f172a">Tier 2: WM-2 Dynamic FCC</text>
          <text x="495" y="61" font-size="11" fill="#0f172a">CasADi + SUNDIALS IDAS DAE</text>
          <text x="495" y="77" font-size="11" fill="#0f172a">Ipopt + MUMPS initialization</text>
          <text x="495" y="93" font-size="11" fill="#0f172a">Exact rational E*nu = 0 (A7)</text>
          <text x="495" y="109" font-size="11" fill="#0f172a">2-time-scale RCSV step (C5)</text>
          <text x="495" y="126" font-size="10.5" fill="#0f766e">D2/D3 MIT CEP-FCC validated</text>

          <line x1="681" y1="79" x2="714" y2="79" stroke="#475569" stroke-width="1.6" marker-end="url(#arr)"/>

          <rect x="718" y="20" width="186" height="118" rx="8" fill="#ecfdf5" stroke="#0f766e" stroke-width="1.6"/>
          <text x="730" y="42" font-size="12" font-weight="700" fill="#065f46">Tier 3: WM-3 Plantwide</text>
          <text x="730" y="61" font-size="11" fill="#0f172a">Ebert-Panchal fouling ODE</text>
          <text x="730" y="77" font-size="11" fill="#0f172a">HCU/DHT WABT &amp; FCC ECAT</text>
          <text x="730" y="93" font-size="11" fill="#0f172a">45x21 Peng-Robinson VLE (C8)</text>
          <text x="730" y="109" font-size="11" fill="#0f172a">Equinor OBSERVED assays (C7)</text>
          <text x="730" y="126" font-size="10.5" fill="#065f46">PO-19 switch + 30% Turing pass</text>

          <!-- Boundary split -->
          <line x1="16" y1="162" x2="904" y2="162" stroke="#94a3b8" stroke-dasharray="6,4" stroke-width="1.4"/>
          <text x="310" y="156" font-size="11" font-weight="700" fill="#475569">ADR-0053 / ADR-0057 HARD INFORMATION BOUNDARY</text>

          <rect x="16" y="178" width="430" height="82" rx="8" fill="#f8fafc" stroke="#0f766e" stroke-width="1.4"/>
          <text x="30" y="200" font-size="12" font-weight="700" fill="#0f766e">Observable Operational Bucket (pearland-petroleum-corp)</text>
          <text x="30" y="219" font-size="11" fill="#0f172a">Published Delta KPI tables, role-filtered dossiers, OT tags (REFA.*),</text>
          <text x="30" y="235" font-size="11" fill="#0f172a">pinned public OBSERVED vintages (EIA/NOAA/Equinor), unlabeled blind packs.</text>
          <text x="30" y="251" font-size="10.5" fill="#475569">Scanned by value/affine-series/Parquet leak detector (0 findings).</text>

          <rect x="474" y="178" width="430" height="82" rx="8" fill="#fffbeb" stroke="#d97706" stroke-width="1.4"/>
          <text x="488" y="200" font-size="12" font-weight="700" fill="#92400e">Restricted Hidden Bucket (pearland-petroleum-hidden)</text>
          <text x="488" y="219" font-size="11" fill="#0f172a">Hidden realism priors, 256-bit OS CSPRNG salted scoring keys,</text>
          <text x="488" y="235" font-size="11" fill="#0f172a">blind Turing answer keys, held-out offsets, canonical unskinned truth.</text>
          <text x="488" y="251" font-size="10.5" fill="#92400e">Standard credentials proven HTTP 403 AccessDenied live (LIVE_R2_S3).</text>
        </svg>
      </div>
    </section>

    <section class="card" id="slice1-eq">
      <h2>2. Slice 1 governing equations (EQ-01 through EQ-09)</h2>
      <p class="lead">Implemented in <span class="mono">generators/equations.py</span>, <span class="mono">generators/world_kernel.py</span>, and <span class="mono">intelligence/optimization/planning_lp.py</span>; derived from <span class="mono">PPC-REVIEW-002</span> and <span class="mono">ADR-0054</span>/<span class="mono">ADR-0056</span>.</p>
      <div class="eq-grid">
        <div class="eq-box">
          <div class="eq-head"><strong>Reference volume, density and API gravity</strong><span class="eq-id">EQ-01</span></div>
          <div class="formula">SG<sub>60/60</sub> = 141.5 / (API + 131.5) &nbsp; &rho;<sub>ref</sub> = SG<sub>60/60</sub> &middot; &rho;<sub>water,60&deg;F</sub></div>
          <p class="eq-note"><code>volume_bbl_to_mass_kg</code> converts standard barrels to cubic metres and multiplies by the reference density. The inverse conversion recovers standard barrels.</p>
        </div>
        <div class="eq-box">
          <div class="eq-head"><strong>Transient mass balance and tank limits</strong><span class="eq-id">EQ-02</span></div>
          <div class="formula">r = m&#775;<sub>in</sub> &minus; m&#775;<sub>out</sub> &minus; m&#775;<sub>loss</sub> &nbsp; M(t) = M<sub>0</sub> + rt &nbsp; t* = (M<sub>bound</sub> &minus; M<sub>0</sub>) / r</div>
          <p class="eq-note">For constant nonzero net flow, <code>step_tank_with_exact_crossing</code> splits a step at the first bound. PO-01 checks a tank. Pairing all transfers across a plant needs separate evidence.</p>
        </div>
        <div class="eq-box">
          <div class="eq-head"><strong>Pipe friction and pump head</strong><span class="eq-id">EQ-03</span></div>
          <div class="formula">&Delta;P = f(Re, &epsilon;/D) &middot; (L / D) &middot; (&rho; v<sup>2</sup> / 2)</div>
          <p class="eq-note"><code>darcy_friction_factor</code> uses 64/Re through Re = 2,100, Churchill for 2,100 &lt; Re &lt; 4,000 and Colebrook–White at Re &ge; 4,000. The transfer check compares required head with the pump curve.</p>
        </div>
        <div class="eq-box">
          <div class="eq-head"><strong>CDU/VDU seven-cut distillation split</strong><span class="eq-id">EQ-04</span></div>
          <div class="formula">&Sigma;<sub>j=1..7</sub> m&#775;<sub>cut,j</sub> + m&#775;<sub>loss</sub> = m&#775;<sub>crude</sub></div>
          <p class="eq-note"><code>cdu_vdu_cut_split</code> uses six cut points and seven product cuts. The default column loss is 0.2% by mass. The balance includes loss and transfers between adjacent cuts.</p>
        </div>
        <div class="eq-box">
          <div class="eq-head"><strong>HCU compressor, quench, and P<sub>H2</sub> cap</strong><span class="eq-id">EQ-05</span></div>
          <div class="formula">m&#775;<sub>HCU,max</sub> = min(m&#775;<sub>comp</sub>(N, H<sub>poly</sub>), m&#775;<sub>quench</sub>, m&#775;<sub>H2,avail</sub> / &xi;<sub>H2</sub>)</div>
          <p class="eq-note">All capacity bounds expressed on an identical kg/s mass basis; polytropic head matches GPSA Ch. 13 within &plusmn;0.5%; tightening any bound monotonically lowers or preserves feasible feed (PO-05).</p>
        </div>
        <div class="eq-box">
          <div class="eq-head"><strong>FCC 4-lump conservative kinetics</strong><span class="eq-id">EQ-06</span></div>
          <div class="formula">dy<sub>A</sub>/d&tau; = &minus;&phi;(k<sub>1</sub>+k<sub>3</sub>+k<sub>4</sub>)y<sub>A</sub><sup>2</sup>, &nbsp; &phi; = exp(&minus;&alpha;<sub>d</sub>&tau;), &nbsp; y<sub>D</sub>(0) = f<sub>add</sub> w<sub>CCR</sub></div>
          <p class="eq-note">The Slice 1 model calls <code>fcc_4lump_integrate</code> with 400 fixed RK4 steps by default. The four yields sum to one. The k<sub>2</sub> term consumes gasoline. The coke burn limit is 7% of the maximum feed mass per day (PO-06).</p>
        </div>
        <div class="eq-box">
          <div class="eq-head"><strong>Option A shared plant H<sub>2</sub> header</strong><span class="eq-id">EQ-07</span></div>
          <div class="formula">m&#775;<sub>H2,DHT</sub> + m&#775;<sub>H2,HCU</sub> &le; m&#775;<sub>SMR</sub> + m&#775;<sub>Ref</sub> &minus; m&#775;<sub>NHT</sub> &minus; m&#775;<sub>FDS</sub> &minus; m&#775;<sub>loss</sub></div>
          <p class="eq-note">Normal net supply 170 t/day (165 t/day allocable); SMR turndown boundary SCN-A-H2CONT drops allocable H<sub>2</sub> to 115 t/day (75 t/day headroom after 40 t/day DHT), preventing double allocation (PO-04).</p>
        </div>
        <div class="eq-box">
          <div class="eq-head"><strong>Nonlinear blending and quality-hold gate</strong><span class="eq-id">EQ-08</span></div>
          <div class="formula">RVP<sub>b</sub><sup>1.25</sup> = &Sigma; x<sub>v,i</sub> RVP<sub>i</sub><sup>1.25</sup>; &nbsp; RON/MON via Ethyl RT-70; &nbsp; ASTM D975 cetane</div>
          <p class="eq-note">Mass-weighted sulfur, Chevron RVP index, Ethyl RT-70 octane (Maples/Fahim constants), Wickey-Chittenden flash, Hu-Burns cloud, and unrounded QUALITY_HOLD to AVAILABLE_FOR_DISPATCH release gate (PO-07).</p>
        </div>
        <div class="eq-box">
          <div class="eq-head"><strong>Structurally reduced Planning LP</strong><span class="eq-id">EQ-09</span></div>
          <div class="formula">max &Sigma;<sub>p</sub> c<sub>p</sub> q<sub>p</sub> &minus; &Sigma;<sub>f</sub> c<sub>f</sub> f<sub>f</sub> &nbsp; s.t. linear &Delta;-base yields, linear blend indices, unit caps</div>
          <p class="eq-note">The UC-3 example separates calibration, operating differences at common prices and an unexplained remainder. Z3 checks the arithmetic and LP bounds. EQ-04 finds a nominal vacuum gas oil shortfall of about 117 bbl/day in the original plan. Both recalibrated cases account for column loss in all five straight-run balances. They pass the nominal cut, unit and blend checks. Conversion yields remain linear estimates. The example recommends no schedule.</p>
        </div>
      </div>
    </section>

    <section class="card" id="wm1-eq">
      <h2>3. WM-1 realism skin, OT data plane, and isolated SIS</h2>
      <p class="lead">Implemented in <span class="mono">generators/realism_skin.py</span>, <span class="mono">ot/sdt_historian.py</span>, <span class="mono">ot/alarm_manager.py</span>, <span class="mono">generators/lims_and_ops.py</span>, <span class="mono">ot/sis_safety.py</span>, and <span class="mono">ot/opcua_sparkplug_v2.py</span>.</p>
      <div class="eq-grid">
        <div class="eq-box">
          <div class="eq-head"><strong>Non-contaminating sensor skin</strong><span class="eq-id">WM1-01</span></div>
          <div class="formula">y<sub>t</sub> = x<sub>true,t</sub> + b<sub>t</sub> + &varepsilon;<sub>t</sub>, &nbsp; b<sub>t</sub> = &phi; b<sub>t&minus;1</sub> + &sigma;<sub>b</sub> &eta;<sub>t</sub> &nbsp; (PO-13: x<sub>true</sub> unchanged)</div>
          <p class="eq-note">Separate semantic-keyed PRNG stream ensures skin-on vs skin-off canonical digests are bit-identical, while meter bias and drift drive realistic 1.0–3.0% daily raw plant imbalance (E1).</p>
        </div>
        <div class="eq-box">
          <div class="eq-head"><strong>Choudhury valve stiction and velocity PID</strong><span class="eq-id">WM1-02</span></div>
          <div class="formula">&Delta;u<sub>k</sub> = K<sub>c</sub>[(e<sub>k</sub>&minus;e<sub>k&minus;1</sub>) + (&Delta;t/&tau;<sub>I</sub>)e<sub>k</sub> + (&tau;<sub>D</sub>/&Delta;t)(e<sub>k</sub>&minus;2e<sub>k&minus;1</sub>+e<sub>k&minus;2</sub>)]; &nbsp; stiction (S, J)</div>
          <p class="eq-note">Deadband + stick-slip jump model (C2) and bumpless manual-to-auto velocity PID (C3, &le; 10<sup>&minus;9</sup> span bump) produce Desborough-Harris &eta; and Thornhill oscillation rates matching 20–40% poor loops and 5–15% manual loops (E5).</p>
        </div>
        <div class="eq-box">
          <div class="eq-head"><strong>Swinging Door Trending (SDT) compression</strong><span class="eq-id">WM1-03</span></div>
          <div class="formula">|x<sub>raw</sub>(t) &minus; x&#770;<sub>lin</sub>(t)| &le; CompDev (1–2% span), &nbsp; &Delta;t<sub>archive</sub> &le; CompMax (8 h)</div>
          <p class="eq-note">Exact two-stage exception + swinging-door pivot algorithm (C4). Bad and Uncertain quality transitions always bypass deadbands (PO-15).</p>
        </div>
        <div class="eq-box">
          <div class="eq-head"><strong>ISA-18.2 alarms, ASTM LIMS, and 2oo3 SIS</strong><span class="eq-id">WM1-04</span></div>
          <div class="formula">Trip &hArr; |{{i &isin; {{1,2,3}} : x<sub>i</sub> &ge; SP<sub>trip</sub>}}| &ge; 2; &nbsp; &sigma;<sub>lab</sub> = R<sub>ASTM</sub> / 2.77</div>
          <p class="eq-note">80/15/5 alarm priority mix (E4), &lt;1% alarm flood bins (E3), ASTM repeatability/reproducibility scatter (E6), and isolated IEC 61511 2oo3 latched SIS immune to BPCS writes (PO-14).</p>
        </div>
      </div>
    </section>

    <section class="card" id="wm2-eq">
      <h2>4. WM-2 dynamic CasADi + SUNDIALS IDAS FCC DAE</h2>
      <p class="lead">Implemented in <span class="mono">generators/fcc_dynamic_dae.py</span> and validated in <span class="mono">evaluations/wm2_fcc_validation.py</span> (<span class="mono">ADR-0073</span> through <span class="mono">ADR-0075</span>).</p>
      <div class="eq-grid">
        <div class="eq-box">
          <div class="eq-head"><strong>Scaled index-1 semi-explicit DAE</strong><span class="eq-id">WM2-01</span></div>
          <div class="formula">dx&#771;/dt = f&#771;(x&#771;, z&#771;, u), &nbsp; 0 = g&#771;(x&#771;, z&#771;, u), &nbsp; rank(&part;g&#771;/&part;z&#771;) = n<sub>z</sub></div>
          <p class="eq-note">Integrated by SUNDIALS IDAS at rtol = 10<sup>&minus;8</sup>, atol = 10<sup>&minus;10</sup> after Ipopt + MUMPS consistent steady-state solve (Solve_Succeeded). Condition number verified &le; 10<sup>8</sup> across all 243 operating grid points and 481 C5 samples (PO-17).</p>
        </div>
        <div class="eq-box">
          <div class="eq-head"><strong>Exact rational stoichiometry guard</strong><span class="eq-id">WM2-02</span></div>
          <div class="formula">E &middot; &nu; = 0 &nbsp; (exact <code>fractions.Fraction</code> arithmetic across C, H, S, N, O)</div>
          <p class="eq-note">A7 eliminates stoichiometric drift by construction; integrated 1-hour+ dynamic mass and elemental closure verified &le; 10<sup>&minus;6</sup> relative (A4).</p>
        </div>
        <div class="eq-box">
          <div class="eq-head"><strong>Two-time-scale +2% RCSV step response</strong><span class="eq-id">WM2-03</span></div>
          <div class="formula">&Delta;T<sub>rxr</sub>(t) = a<sub>f</sub>(1 &minus; e<sup>&minus;t/&tau;<sub>f</sub></sup>) + a<sub>s</sub>(1 &minus; e<sup>&minus;t/&tau;<sub>s</sub></sup>), &nbsp; A = (a<sub>f</sub> + a<sub>s</sub>) / a<sub>f</sub></div>
          <p class="eq-note">Matches APMonitor Amoco-style FCC behavior: measured &tau;<sub>f</sub> = {wm2_c5['tau_f_min']} min (target 1–4), &tau;<sub>s</sub> = {wm2_c5['tau_s_min']} min (target 60–120), amplification A = {wm2_c5['amplification_A']} (target 1.7–2.5), fit R<sup>2</sup> = {wm2_c5['r_squared']} (&ge; 0.99).</p>
        </div>
      </div>
    </section>

    <section class="card" id="wm3-eq">
      <h2>5. WM-3 plantwide slow transients, aging, thermo, and Equinor assays</h2>
      <p class="lead">Implemented in <span class="mono">generators/wm3_plantwide_aging.py</span> and <span class="mono">generators/equinor_assay_ingest.py</span> (<span class="mono">ADR-0076</span>, <span class="mono">ADR-0078</span>).</p>
      <div class="eq-grid">
        <div class="eq-box">
          <div class="eq-head"><strong>Ebert-Panchal / Panchal (1999) preheat fouling</strong><span class="eq-id">WM3-01</span></div>
          <div class="formula">dR<sub>f</sub>/dt = max(0, &alpha; &middot; m<sub>crude</sub> &middot; Re<sup>&minus;0.66</sup> Pr<sup>&minus;0.33</sup> exp(&minus;E<sub>f</sub> / R T<sub>film</sub>) &minus; &gamma; &tau;<sub>w</sub>)</div>
          <p class="eq-note">E<sub>f</sub> = 68 kJ/mol, RK4 integration, &epsilon;-NTU counter-current heat-exchanger coupling. Nominal furnace inlet drop {wm3_ep['annual_drop_c_per_yr']} &deg;C/yr (band 8–11 &deg;C/yr); heavy sour Equinor SGC {wm3_ep['equinor_sgc_heavy_sour_drop_c_per_yr']} &deg;C/yr; cleaning restores clean U<sub>0</sub> to {wm3_ep['post_cleaning_restore_err_c']} &deg;C error.</p>
        </div>
        <div class="eq-box">
          <div class="eq-head"><strong>Hydroprocessing WABT and FCC ECAT aging</strong><span class="eq-id">WM3-02</span></div>
          <div class="formula">d(WABT)/dt &isin; [1.0, 5.0] &deg;C / 1,000 h; &nbsp; d[Ni,V]<sub>ECAT</sub>/dt = (m&#775;<sub>feed</sub> c<sub>M</sub> &minus; m&#775;<sub>makeup</sub> [M]) / W<sub>inv</sub></div>
          <p class="eq-note">HCU 4B ({wm3_wabt['hcu_4b_delta_c_per_1000h']} &deg;C/1000h) and DHT 5A ({wm3_wabt['dht_5a_delta_c_per_1000h']} &deg;C/1000h) enforce EOR ceilings and regeneration resets; higher FCC fresh catalyst makeup (4.5 vs 2.4 t/day) recovers ECAT activity on Equinor SGC.</p>
        </div>
        <div class="eq-box">
          <div class="eq-head"><strong>Tabulated Peng-Robinson VLE (C8)</strong><span class="eq-id">WM3-03</span></div>
          <div class="formula">45 &times; 21 (T, ln P) grid from MIT <code>thermo</code>+<code>chemicals</code> FlashVL, bilinear lookup</div>
          <p class="eq-note">Tested exhaustively at all {wm3_pr['all_cell_centers_tested']} interior cell centers: max |&Delta;VF| = {wm3_pr['max_vf_abs_error']} (&le; 0.05), max |&Delta;H|/H<sub>span</sub> = {wm3_pr['max_enthalpy_span_error']} (&le; 0.01), median |&Delta;&rho;|/&rho; = {wm3_pr['median_density_rel_error']} (&le; 0.01); out-of-box and NaN inputs fail closed.</p>
        </div>
        <div class="eq-box">
          <div class="eq-head"><strong>Primary OBSERVED Equinor assays &amp; PO-19 switch (C7)</strong><span class="eq-id">WM3-04</span></div>
          <div class="formula">50/50 Mars + Bakken &rarr; 100% SGC (60 min cosine overlap, 45 min charge &tau;)</div>
          <p class="eq-note">SHA-256-pinned public Equinor Excel assays (manifest <span class="mono">{eq_v['manifest_sha256'][:12]}</span>). Sulfur rises monotonically {wm3_c7['initial_sulfur_wt_pct']} &rarr; {wm3_c7['final_sulfur_wt_pct']} wt%, API falls {wm3_c7['initial_api_gravity']} &rarr; {wm3_c7['final_api_gravity']}&deg;API, C/H/S/N/O closure &le; 8.33&times;10<sup>&minus;15</sup> relative.</p>
        </div>
      </div>
    </section>

    <section class="card" id="formal">
      <h2>6. Four-layer formal verification stack (PO-01 through PO-20)</h2>
      <p class="lead">The table lists the checks PPC requests under ADR-0050. Read the report for a specific run to see which tools and inputs it actually used.</p>
      <details id="verification-scope">
        <summary><strong>Current checks, proof limits and source files</strong></summary>
        <p><code>scripts/check.sh</code> runs the Python suites locally, on a normal push and in CI.
          <code>scripts/check_quint.sh</code> runs the bounded models and their controls separately. The PO-09 trace comparison records sampled agreement with Python in its own row.
          The third CI job runs the Chromium tests. Each job has its own outcome.</p>
        <label for="scope-filter">Find a report key, tool or file</label>
        <input id="scope-filter" type="search" aria-controls="scope-table">
        <span id="scope-count" role="status"></span>
        <div class="table-wrap">
          <table id="scope-table"><thead><tr><th>Report key</th><th>Scope</th><th>Tools</th><th>Executable input</th></tr></thead>
            <tbody>{_scope_rows()}</tbody>
          </table>
        </div>
        <p>Each gate prints the path to <code>run.json</code>. CI also keeps the two reports as artifacts.
          Read the optional checks separately. A suite can pass when the local solver, Compose, sibling or remote checks did not run.
          Only a live solver result reports the executed container digest, precision and five queries.
          Archived results, including the signed audit, describe earlier runs.</p>
      </details>
      <div class="two-col">
        <div class="eq-box">
          <strong>Layer 1: Quint (Apalache bounded model checker)</strong>
          <p class="eq-note" style="margin-top:6px;">{len(MODELS)} specifications with minimum depths of {', '.join(str(n) for n in sorted({steps for _, steps in MODELS.values()}))} steps and {len(MUTANTS)} deliberate defects. Each defect must produce a solver-confirmed counterexample, including a changed delivery payload, a duplicate action and a grandchild copied from the wrong parent.</p>
        </div>
        <div class="eq-box">
          <strong>Layer 2: Z3 QF_LRA, Hypothesis, and dReal4</strong>
          <p class="eq-note" style="margin-top:6px;">Z3 checks tank splits, hydrogen allocation, HCU monotonicity and voting. Hypothesis samples properties. With the pinned local image, <code>dReal v4.21.06.1</code> checks five nonlinear queries at &delta; = 10<sup>&minus;3</sup>, including a <code>delta-sat</code> control.</p>
        </div>
        <div class="eq-box">
          <strong>Layer 3: Numerical convergence and symbolic Jacobian</strong>
          <p class="eq-note" style="margin-top:6px;">PO-16 production-DAE IDAS MMS across rtol &isin; {{10<sup>&minus;4</sup>, 10<sup>&minus;6</sup>, 10<sup>&minus;8</sup>}}, PO-17 CasADi symbolic <code>sprank</code> + 243-point SVD, PO-11 60s/10s/1s + 23h/25h DST parity, and C7/C8 exhaustive checks.</p>
        </div>
        <div class="eq-box">
          <strong>Layer 4: Empirical benchmarks and blind human review</strong>
          <p class="eq-note" style="margin-top:6px;">PO-12a (EIA PADD 3 / GPSA / Maples), D1 to D3 (MIT CEP-FCC-Benchmark Welch octave-band spectra and 5-fold C2ST), E1 to E6 (operational realism), and owner blind Turing test (3/10 = 30.0%).</p>
        </div>
      </div>

      <div class="eq-box" id="changed-inputs">
        <strong>Current proof changes await owner review</strong>
        <p>The table below records historical approvals. The PO-12a, PO-14, PO-15 and PO-19 references identify files at <code>6d10d23</code>, outside the twelve signed audit rows. ADR-0087 authorizes implementation. The changed files have separate SHA-256 hashes and carry no new approval.</p>
        <ul>{change_rows}</ul>
      </div>

      <div class="filter-bar" role="group" aria-label="Filter proof obligations by verification layer">
        <button type="button" class="filter-btn active" data-filter="all">All (21)</button>
        <button type="button" class="filter-btn" data-filter="quint">Quint / Apalache</button>
        <button type="button" class="filter-btn" data-filter="z3">Z3 &amp; Hypothesis</button>
        <button type="button" class="filter-btn" data-filter="dreal4">dReal4</button>
        <button type="button" class="filter-btn" data-filter="numerical">Numerical / MMS / SVD</button>
        <button type="button" class="filter-btn" data-filter="empirical">Empirical</button>
      </div>

      <div class="table-wrap">
        <table id="po-table">
          <thead>
            <tr><th>PO ID</th><th>Obligation and verification method</th><th>Historical status / ADR</th><th>Backing artifact (SHA-256)</th></tr>
          </thead>
          <tbody>{"".join(po_table_rows)}</tbody>
        </table>
      </div>
    </section>

    <section class="card" id="empirical">
      <h2>7. Empirical validation summary (Levels A through E)</h2>
      <p class="lead">Measured results from committed golden validation evidence across all three world-model tiers:</p>
      <div class="table-wrap">
        <table>
          <thead>
            <tr><th>Tier / Gate</th><th>Metric</th><th>Measured value</th><th>Acceptance band</th><th>Status</th></tr>
          </thead>
          <tbody>
            <tr>
              <td><strong>WM-1 (E1–E6)</strong></td>
              <td>30-day &times; 5-seed operational realism (imbalance, alarms, loops, ASTM LIMS, SDT)</td>
              <td>All Level A/B/C/E gates passed across 5 pre-registered seeds (<code>2026112901..05</code>)</td>
              <td>E1 1–3% median, E3 &lt;1% flood, E4 80/15/5, E5 20–40% poor, E6 0.85–1.15</td>
              <td><span class="badge ok">PROMOTED (ADR-0072/74)</span></td>
            </tr>
            <tr>
              <td><strong>WM-2 (D2)</strong></td>
              <td>Welch octave-band z-score spectra vs MIT CEP-FCC-Benchmark (8 tags &times; 5 bands = 40 cells)</td>
              <td>{wm2_d['d2_median_frac_within_0_5_decade']*100:.1f}% within 0.5 decade; max error {wm2_d['d2_median_max_decade_diff']:.4f} decade</td>
              <td>&ge; 80% within 0.5 decade; 100% within 1.0 decade</td>
              <td><span class="badge ok">PASS</span></td>
            </tr>
            <tr>
              <td><strong>WM-2 (D3)</strong></td>
              <td>5-fold contiguous-block C2ST (LogReg &amp; GBDT median across 5 seeds)</td>
              <td>LogReg AUC {wm2_d['d3_median_lr_auc']:.4f} (ctrl {wm2_d['d3_real_vs_real_control']['lr_mean_auc']:.4f}); GBDT AUC {wm2_d['d3_median_gb_auc']:.4f} (ctrl {wm2_d['d3_real_vs_real_control']['gb_mean_auc']:.4f}); skin-off power {wm2_d['d3_skin_off_power_check']['gb_mean_auc']:.4f}</td>
              <td>&le; max(0.60, real-vs-real ctrl); skin-off power &ge; 0.90 (ADR-0074 D-02)</td>
              <td><span class="badge ok">PROMOTED (ADR-0075)</span></td>
            </tr>
            <tr>
              <td><strong>WM-3 (C7/C8)</strong></td>
              <td>Hold-out Equinor SGC crude switch (C7) &amp; 880-cell Peng-Robinson VLE (C8)</td>
              <td>C7 residual &le; 8.33&times;10<sup>&minus;15</sup> rel, monotone S &amp; API; C8 max |&Delta;VF| = {wm3_pr['max_vf_abs_error']}</td>
              <td>C7 &le; 10<sup>&minus;9</sup> rel &amp; monotone; C8 |&Delta;VF| &le; 0.05, |&Delta;H| &le; 1% span</td>
              <td><span class="badge ok">PASS (ADR-0076 D-10)</span></td>
            </tr>
            <tr>
              <td><strong>R6 Harness</strong></td>
              <td>All 6 PPC-VERIFY-001 families across UC-1 through UC-6</td>
              <td>The archive records closure of ADR-0068 Conditions 11 and 12</td>
              <td>{_esc(r6_record())}</td>
              <td><span class="badge warn">{_esc(r6['qualification_verdict'])}</span></td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <section class="card" id="turing">
      <h2>8. Owner blind WM-3 Turing test record (ADR-0078)</h2>
      <p class="lead">
        Panel <span class="mono">{_esc(turing_att['panel_id'])}</span> mixed 5 held-out non-committed real 6-day MIT <code>CEP-FCC-Benchmark</code> segments (strictly disjoint from all committed Git parquets; max |r| = {turing_att['disjoint_verification']['max_abs_corr_to_committed_slices']}) with 5 post-14-day burn-in <code>WM-3</code> synthetic episodes (coupled with Ebert-Panchal preheat and FCC ECAT aging). All 10 episodes were standardized identically (144 hourly points &times; 8 <code>REFA.FCC.*</code> tags) and shuffled with OS CSPRNG.
      </p>
      <div class="ok-callout">
        <strong>Canonical pre-unsealing result (2026-11-30T12:31:02Z / 6:31 AM CST, Hamid Adesokan):</strong>
        Overall accuracy <strong>3 / 10 (30.0%)</strong>, well below the <strong>60%</strong> E7 detection ceiling and below 50% random chance.
        On the six highest-confidence (<code>4/5</code>) classifications, accuracy was <strong>2 / 6 (33.3%)</strong>.
        Amending <code>ADR-0076 D-09</code> and <code>ADR-0077 D-16</code>, <strong>ADR-0078</strong> provisionally promotes <code>WM-3</code> to <code>PROMOTED_PROVISIONAL_SINGLE_REVIEWER_TURING (ADR-0078)</code> (<code>wm3_promoted: true</code>, <code>E7</code> <code>accepted with conditions</code>).
      </div>

      <div class="two-col" style="margin-top:14px;">
        <div class="table-wrap">
          <table>
            <thead><tr><th>Ground truth</th><th>Called Real</th><th>Called Synthetic</th><th>Recall</th></tr></thead>
            <tbody>
              <tr><td><strong>Real plant (5)</strong></td><td>1</td><td>4</td><td>20.0%</td></tr>
              <tr><td><strong>Synthetic WM-3 (5)</strong></td><td>3</td><td>2</td><td>40.0%</td></tr>
            </tbody>
          </table>
          <div class="notice">
            <strong>Preserved non-provisional condition:</strong> Full non-provisional <code>E7</code> closure still requires a &ge; 3-reviewer human blind panel over a private non-public plant historian archive whenever available. A later secondary queued Lavish prompt scored 4/10 (40.0%) and is noted for completeness only; the strictly pre-unsealing 6:31 AM submission (3/10 = 30.0%) is the canonical record per owner ruling.
          </div>
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Episode</th><th>Owner call</th><th>Conf</th><th>Ground truth</th><th>Outcome</th></tr></thead>
            <tbody>{turing_rows_html}</tbody>
          </table>
        </div>
      </div>
    </section>

    <section class="card" id="digests">
      <h2>9. Evidence and cryptographic digest ledger</h2>
      <p class="lead">These digests identify the recorded evidence. The owner review and the remote access test are historical results.</p>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Artifact</th><th>Purpose</th><th>SHA-256 digest</th></tr></thead>
          <tbody>
            <tr><td class="mono">fixtures/golden/wm1_level_e_validation_evidence.json</td><td>WM-1 30d &times; 5-seed Level A–E evidence</td><td class="mono">{_esc(wm1['evidence_digest_sha256'])}</td></tr>
            <tr><td class="mono">fixtures/golden/wm2_fcc_validation_evidence.json</td><td>WM-2 CasADi+IDAS Levels A–D evidence</td><td class="mono">{_esc(wm2['evidence_digest_sha256'])}</td></tr>
            <tr><td class="mono">fixtures/golden/po18_dreal4_verification_evidence.json</td><td>PO-18 dReal v4.21.06.1 &delta;=10<sup>&minus;3</sup> proof</td><td class="mono">{_esc(po18['evidence_digest_sha256'])}</td></tr>
            <tr><td class="mono">fixtures/golden/wm3_plantwide_validation_evidence.json</td><td>WM-3 aging, C7/C8, ADR-0078 provisional promotion</td><td class="mono">{_esc(wm3['evidence_digest_sha256'])}</td></tr>
            <tr><td class="mono">fixtures/golden/wm3_blind_turing_observable_pack.json</td><td>Unlabeled 10-episode blind Turing pack (0 leaks)</td><td class="mono">{_esc(turing_att['observable_pack_sha256'])}</td></tr>
            <tr><td class="mono">pearland-petroleum-hidden/.../wm3_blind_turing_answer_key.json</td><td>R2 answer key (historical HTTP 403 check)</td><td class="mono">{_esc(turing_att['hidden_answer_key_r2_receipt']['sha256'])}</td></tr>
            <tr><td class="mono">fixtures/golden/po01_po12b_verification_audit.json</td><td>Post-ADR-0078 PO-01..PO-12b audit (12/12 accepted)</td><td class="mono">{_esc(po_audit['audit_digest_sha256'])}</td></tr>
            <tr><td class="mono">fixtures/golden/r6_provisional_qualification_evidence.json</td><td>Fail-closed R6 harness (6/6 families, provisional cap)</td><td class="mono">{_esc(r6['evidence_digest_sha256'])}</td></tr>
          </tbody>
        </table>
      </div>
    </section>
  </main>
</div>

<script>
const field = document.getElementById('scope-filter');
const checks = document.querySelectorAll('#scope-table tbody tr');
field.addEventListener('input', () => {{
  const term = field.value.trim().toLowerCase();
  let count = 0;
  for (const row of checks) {{
    row.hidden = !row.textContent.toLowerCase().includes(term);
    if (!row.hidden) count++;
  }}
  document.getElementById('scope-count').textContent = count + ' of ' + checks.length + ' checks';
}});
function showVerificationScope() {{
  if (location.hash === '#verification-scope') document.getElementById('verification-scope').open = true;
}}
showVerificationScope();
window.addEventListener('hashchange', showVerificationScope);
const buttons = document.querySelectorAll('.filter-btn');
const rows = document.querySelectorAll('#po-table tbody tr');
buttons.forEach(btn => {{
  btn.addEventListener('click', () => {{
    buttons.forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    const filter = btn.dataset.filter;
    rows.forEach(tr => {{
      const layers = (tr.dataset.layers || '').split(/\\s+/);
      tr.style.display = (filter === 'all' || layers.includes(filter)) ? '' : 'none';
    }});
  }});
}});
</script>
</body>
</html>
"""
    return html_doc


def check_compendium(target: Path = OUT_REPO) -> bool:
    if not target.is_file():
        return False
    return target.read_text(encoding="utf-8") == build_compendium()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build or check PPC-REVIEW-008 HTML World Model Compendium."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="Regenerate the committed HTML compendium.")
    mode.add_argument("--check", action="store_true", help="Fail if the committed HTML compendium has drifted.")
    parser.add_argument("--copy-to", type=Path, default=None, help="Optional extra output path (e.g., Lavish copy).")
    args = parser.parse_args(argv)

    html_doc = build_compendium()
    if args.check:
        if not OUT_REPO.is_file():
            print(f"FAIL: missing {OUT_REPO}", file=sys.stderr)
            return 1
        if OUT_REPO.read_text(encoding="utf-8") != html_doc:
            print(
                f"FAIL: {OUT_REPO.relative_to(PPC_ROOT)} is out of sync. "
                "Run: python3 scripts/build_world_model_compendium.py --write",
                file=sys.stderr,
            )
            return 1
        print(f"ok  {OUT_REPO.relative_to(PPC_ROOT)} matches generator ({len(html_doc)} chars)")
        return 0

    OUT_REPO.write_text(html_doc, encoding="utf-8")
    print(f"Wrote {OUT_REPO.relative_to(PPC_ROOT)} ({len(html_doc)} chars)")
    if args.copy_to is not None:
        args.copy_to.parent.mkdir(parents=True, exist_ok=True)
        args.copy_to.write_text(html_doc, encoding="utf-8")
        print(f"Copied to {args.copy_to} ({len(html_doc)} chars)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
