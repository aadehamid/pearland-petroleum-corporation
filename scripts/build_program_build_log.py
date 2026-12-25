#!/usr/bin/env python3
"""Generate and verify the HTML view of PPC-LOG-001 from Markdown and golden evidence."""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
from pathlib import Path
from typing import Any

PPC_ROOT = Path(__file__).resolve().parent.parent
if __package__ in (None, ""):
    sys.path.insert(0, str(PPC_ROOT))

from evaluations.qualification_policy import ADAPTER_NAMES, CURRENT_CEILING, inspect_upstream_release_gate

LOG_MD = (
    PPC_ROOT
    / "docs"
    / "enterprise-architecture"
    / "08-implementation"
    / "PPC-LOG-001_Program_Build_and_Decision_Log.md"
)
LOG_HTML = (
    PPC_ROOT
    / "docs"
    / "enterprise-architecture"
    / "08-implementation"
    / "PPC-LOG-001_Program_Build_and_Decision_Log.html"
)


def _esc(val: Any) -> str:
    return html.escape(str(val), quote=True)


def _status_text(value: str) -> str:
    """Allow a line break between words without changing the status code."""
    return _esc(value).replace("_", "_<wbr>")


def _safe_href(raw_href: str) -> str | None:
    candidate = raw_href.strip()
    if not candidate:
        return None
    lower = candidate.lower()
    if lower.startswith(("http://", "https://")):
        return candidate
    if ":" in candidate.split("/", 1)[0]:
        return None
    return candidate


def _inline_md(text: str) -> str:
    """Render minimal inline Markdown (`code`, **bold**, [label](href)) safely."""
    escaped = _esc(text)

    def _link_repl(match: re.Match[str]) -> str:
        label, raw_href = match.group(1), match.group(2)
        safe = _safe_href(html.unescape(raw_href))
        if safe is None:
            return label
        return f'<a href="{_esc(safe)}">{label}</a>'

    escaped = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", _link_repl, escaped)
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    return escaped


def _split_md_table_row(line: str) -> list[str]:
    """Split a Markdown table row on pipes outside inline backticks."""
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|"):
        body = body[:-1]
    cells: list[str] = []
    cur: list[str] = []
    in_code = False
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body) and body[i + 1] == "|":
            cur.append("|")
            i += 2
            continue
        if ch == "`":
            in_code = not in_code
            cur.append(ch)
        elif ch == "|" and not in_code:
            cells.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        i += 1
    cells.append("".join(cur).strip())
    return cells


def _outside_fences(md_text: str) -> list[str]:
    """Blank GFM fenced code blocks while preserving line indices."""
    out: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for line in md_text.splitlines():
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


def _parse_markdown_table(md_text: str, heading_prefix: str) -> list[list[str]]:
    lines = _outside_fences(md_text)
    start_idx = None
    for idx, line in enumerate(lines):
        if line.startswith(heading_prefix):
            start_idx = idx
            break
    if start_idx is None:
        raise ValueError(f"Missing section heading: {heading_prefix}")
    rows: list[list[str]] = []
    in_table = False
    table_ended = False
    for line in lines[start_idx + 1 :]:
        if line.startswith("## "):
            break
        if re.match(r"^ {0,3}\|", line):
            if table_ended:
                raise ValueError(
                    f"Disconnected table row after blank line under {heading_prefix}: {line[:80]!r}"
                )
            in_table = True
            rows.append(_split_md_table_row(line))
        elif in_table:
            table_ended = True
    if len(rows) < 3:
        raise ValueError(f"Incomplete table under {heading_prefix}")
    expected_cols = len(rows[0])
    data_rows = rows[2:]
    for row in data_rows:
        if len(row) != expected_cols:
            raise ValueError(
                f"Malformed table row under {heading_prefix}: expected {expected_cols} columns, got {len(row)}"
            )
    return data_rows


def r6_record(rows: list[list[str]] | None = None) -> str:
    """Reuse the WP-7D decision in every report, independently of adapter labels."""
    if rows is None:
        rows = _parse_markdown_table(LOG_MD.read_text(encoding="utf-8"), "## 2. Current program snapshot")
    matches = [row for row in rows if row and row[0].startswith("`WP-7D`")]
    if len(matches) != 1 or len(matches[0]) != 5 or not matches[0][4].strip():
        raise ValueError("Expected one WP-7D snapshot row with a qualification condition")
    return matches[0][4].strip()


def _track_tag(track: str) -> str:
    lower = track.lower()
    if "world model" in lower or "wm-" in lower:
        return "world-model"
    if "wp-7b" in lower or "wp-7c" in lower:
        return "wp7bc"
    if "wp-7a" in lower or "r6" in lower or "wp-7d" in lower:
        return "wp7ar6"
    if "governance" in lower:
        return "governance"
    return "slice1"


def _status_badge_class(status: str) -> str:
    upper = status.upper()
    if "BLOCKED" in upper or "IN PROGRESS" in upper:
        return "warn"
    if "COMPLETE" in upper or "CLOSED" in upper or "PROMOTED" in upper:
        return "ok"
    return "muted-badge"


def _file_sha12(rel_path: str) -> str:
    p = PPC_ROOT / rel_path
    return hashlib.sha256(p.read_bytes()).hexdigest()[:12] if p.is_file() else "missing"


def build_program_log_html() -> str:
    md_text = LOG_MD.read_text(encoding="utf-8")
    snapshot_rows = _parse_markdown_table(md_text, "## 2. Current program snapshot")
    ledger_rows = _parse_markdown_table(md_text, "## 3. Chronological build and decision ledger")

    r6 = json.loads(
        (PPC_ROOT / "fixtures/golden/r6_provisional_qualification_evidence.json").read_text(encoding="utf-8")
    )
    wm3 = json.loads(
        (PPC_ROOT / "fixtures/golden/wm3_plantwide_validation_evidence.json").read_text(encoding="utf-8")
    )
    po_audit = json.loads(
        (PPC_ROOT / "fixtures/golden/po01_po12b_verification_audit.json").read_text(encoding="utf-8")
    )
    scn_c = json.loads(
        (PPC_ROOT / "fixtures/golden/wp7b_scenario_c_evidence.json").read_text(encoding="utf-8")
    )
    blind_ece = json.loads(
        (PPC_ROOT / "fixtures/golden/wp7b_blind_ece_eval_evidence.json").read_text(encoding="utf-8")
    )

    manifests = {
        name: json.loads((PPC_ROOT / "semantic" / "adapters" / f"{name}.adapter.json").read_text(encoding="utf-8"))
        for name in ADAPTER_NAMES
    }
    adapters = inspect_upstream_release_gate(manifests)["adapters"]
    approved_count = sum(a["approved_for_full_qualified"] for a in adapters.values())
    source_md_sha = hashlib.sha256(md_text.encode("utf-8")).hexdigest()[:12]
    verify_families = r6.get("verify_001_families", {})
    passed_families = sum(1 for v in verify_families.values() if isinstance(v, dict) and v.get("passed"))
    total_families = len(verify_families)
    cond11 = r6.get("adr_0068_condition_11_status", "UNKNOWN")
    cond12 = r6.get("adr_0068_condition_12_status", "UNKNOWN")
    po_entries = po_audit.get("obligations", [])
    po_accepted_batch = sum(
        1
        for e in po_entries
        if e.get("owner_signed_off_in_register") is True and e.get("currently_planned_in_register") is False
    )
    po_total_batch = len(po_entries)
    wm3_gate_label = wm3.get("wm3_gate_status", "UNKNOWN")
    wm3_promoted_flag = bool(wm3.get("wm3_promoted", False))

    snapshot_html = "\n".join(
        f"""<tr>
          <td><strong>{_inline_md(row[0])}</strong></td>
          <td>{_inline_md(row[1])}</td>
          <td><span class="badge {_status_badge_class(row[2])}">{_inline_md(row[2])}</span></td>
          <td class="mono">{_inline_md(row[3])}</td>
          <td>{_inline_md(row[4])}</td>
        </tr>"""
        for row in snapshot_rows
    )

    ledger_html = "\n".join(
        f"""<tr data-track="{_esc(_track_tag(row[1]))}">
          <td class="mono">{_inline_md(row[0])}</td>
          <td><span class="badge muted-badge">{_inline_md(row[1])}</span></td>
          <td class="mono">{_inline_md(row[2])}</td>
          <td>{_inline_md(row[3])}</td>
          <td>{_inline_md(row[4])}</td>
        </tr>"""
        for row in ledger_rows
    )

    adapter_cards_html = "\n".join(
        f"""<div class="adapter-card">
          <div class="adapter-head">
            <span class="po-id">{_esc(short.upper())}</span>
            <span class="badge {'ok' if a['approved_for_full_qualified'] else 'warn'}">{'Approved' if a['approved_for_full_qualified'] else 'Blocked'}</span>
          </div>
          <div class="mono sub">{_esc(a.get('upstream_repo_slug', short))} &middot; pin {_esc(str(a.get('pinned_commit') or '')[:10])}</div>
          <div class="sub"><strong>Declared release</strong> <code>{_esc(a.get('approved_upstream_release') or 'none')}</code></div>
          <div class="sub"><strong>Blocking conditions</strong> {_esc(', '.join(a['blocking_reasons']) or 'None')}</div>
        </div>"""
        for short, a in adapters.items()
    )

    html_doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PPC-LOG-001: Program Build and Decision Log</title>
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
.container {{
  max-width: 1280px;
  margin: 0 auto;
  padding: 24px;
  display: flex;
  flex-direction: column;
  gap: 20px;
}}
.kpi, .top-pill, .adapter-card, .card p {{
  min-width: 0;
  overflow-wrap: anywhere;
}}
.kpi-grid {{
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 14px;
}}
.kpi {{
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px 16px;
}}
.kpi-label {{
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: var(--muted);
  font-weight: 600;
}}
.kpi-val {{ font-size: 20px; font-weight: 700; margin-top: 4px; color: var(--ink); }}
.kpi-sub {{ font-size: 12px; color: var(--muted); margin-top: 3px; }}
.card {{
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 20px 22px;
}}
.card h2 {{
  margin: 0 0 8px;
  font-size: 17px;
  color: var(--ink);
  border-bottom: 1px solid var(--border);
  padding-bottom: 8px;
}}
.lead {{ color: var(--muted); font-size: 14px; margin: 0 0 14px; }}
.table-wrap {{ overflow-x: auto; }}
table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
th, td {{ text-align: left; padding: 9px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }}
th {{
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--muted);
  background: #f8fafc;
}}
.badge {{
  display: inline-block;
  font-size: 11px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
  white-space: nowrap;
}}
.badge.ok {{ background: var(--model-bg); color: var(--model-ink); border: 1px solid var(--model-border); }}
.badge.warn {{ background: var(--exposure-bg); color: var(--exposure-ink); border: 1px solid var(--exposure-border); }}
.badge.muted-badge {{ background: var(--code-bg); color: var(--muted); border: 1px solid var(--border); }}
.po-id {{
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-weight: 700;
  font-size: 12px;
  color: var(--accent-dark);
}}
.sub {{ font-size: 12px; color: var(--muted); margin-top: 4px; }}
.adapter-grid {{
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 260px), 1fr));
  gap: 12px;
}}
.adapter-card {{
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 12px 14px;
  background: #f8fafc;
}}
.adapter-head {{
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
}}
.filter-bar {{
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}}
.filter-btn {{
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 5px 10px;
  font-size: 12px;
  font-weight: 600;
  color: var(--muted);
  cursor: pointer;
}}
.filter-btn.active {{
  background: var(--accent);
  border-color: var(--accent);
  color: #ffffff;
}}
code {{
  background: var(--code-bg);
  padding: 1px 5px;
  border-radius: 4px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 12px;
}}
a {{ color: var(--accent-dark); text-decoration: none; }}
a:hover {{ text-decoration: underline; }}
</style>
</head>
<body>
<header class="topbar">
  <div class="brand-row">
    <div class="brand-tag">PPC-LOG-001</div>
    <div>
      <h1>Program Build and Decision Log</h1>
      <div class="topbar-sub">Pearland Petroleum Corporation (fictional synthetic enterprise) &middot; Synced from PPC-LOG-001 Markdown ({_esc(source_md_sha)})</div>
    </div>
  </div>
  <div class="pill-row">
    <span class="top-pill">Recorded R6: {_esc(r6['qualification_verdict'])}</span>
    <span class="top-pill">WM-3: {_esc(wm3['wm3_gate_status'])}</span>
    <span class="top-pill">WP-7A Adapters: {approved_count} / {len(adapters)} Approved</span>
  </div>
</header>

<main class="container">
  <section class="kpi-grid">
    <div class="kpi">
      <div class="kpi-label">R6 Qualification Harness</div>
      <div class="kpi-val">{_status_text(r6['qualification_verdict'])}</div>
      <div class="kpi-sub">{passed_families} / {total_families} PPC-VERIFY-001 families passed in the archived run. Condition 11 {_esc(cond11)}, Condition 12 {_esc(cond12)}</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Historical PO-01 to PO-12b audit</div>
      <div class="kpi-val">{po_accepted_batch} / {po_total_batch} accepted at audit</div>
      <div class="kpi-sub">Changed inputs await review. Archived audit ({_esc(po_audit['audit_digest_sha256'][:12])}); PO-20 non-triggered</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">WM-3 Gate Status</div>
      <div class="kpi-val">{'Promoted (Provisional)' if wm3_promoted_flag else 'Held'}</div>
      <div class="kpi-sub">{_status_text(wm3_gate_label)} (digest {_esc(wm3['evidence_digest_sha256'][:12])})</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Compendium &amp; Log Sync</div>
      <div class="kpi-val">CI-Enforced</div>
      <div class="kpi-sub"><a href="../independent-review/PPC-REVIEW-008_Refinery_A_World_Model_Compendium.html">Open PPC-REVIEW-008 Compendium</a></div>
    </div>
  </section>

  <section class="card">
    <h2>1. Local WP-7A adapter checks</h2>
    <p class="lead">{_esc(r6_record(snapshot_rows))}</p>
    <p>The highest permitted R6 verdict is <code>{_esc(CURRENT_CEILING)}</code>. The adapter checks use local declarations.</p>
    <div class="adapter-grid">{adapter_cards_html}</div>
  </section>

  <section class="card">
    <h2>2. Current program snapshot</h2>
    <div class="table-wrap">
      <table>
        <thead><tr><th>Track</th><th>Scope</th><th>Status</th><th>Governing ADRs</th><th>Remaining gate or condition</th></tr></thead>
        <tbody>{snapshot_html}</tbody>
      </table>
    </div>
  </section>

  <section class="card">
    <h2>3. Chronological build and decision ledger ({len(ledger_rows)} milestones)</h2>
    <div class="filter-bar">
      <button class="filter-btn active" data-filter="all">All ({len(ledger_rows)})</button>
      <button class="filter-btn" data-filter="slice1">Slice 1</button>
      <button class="filter-btn" data-filter="world-model">World Model</button>
      <button class="filter-btn" data-filter="wp7bc">WP-7B / 7C</button>
      <button class="filter-btn" data-filter="wp7ar6">WP-7A / R6</button>
      <button class="filter-btn" data-filter="governance">Governance</button>
    </div>
    <div class="table-wrap">
      <table id="ledger-table">
        <thead><tr><th>Date</th><th>Track</th><th>PR / ADR</th><th>Summary of what landed</th><th>Verified evidence and gate impact</th></tr></thead>
        <tbody>{ledger_html}</tbody>
      </table>
    </div>
  </section>

  <section class="card">
    <h2>4. Document hashes and archived evidence</h2>
    <p class="lead">The first two rows identify the documents used for this build. The five JSON records come from earlier runs. Rebuilding this page does not repeat those checks.</p>
    <div class="table-wrap">
      <table>
        <thead><tr><th>Artifact</th><th>Digest / SHA-256</th></tr></thead>
        <tbody>
          <tr><td class="mono">docs/enterprise-architecture/08-implementation/PPC-LOG-001_Program_Build_and_Decision_Log.md</td><td class="mono">{_esc(source_md_sha)}</td></tr>
          <tr><td class="mono">docs/enterprise-architecture/independent-review/PPC-REVIEW-008_Refinery_A_World_Model_Compendium.html</td><td class="mono">{_esc(_file_sha12('docs/enterprise-architecture/independent-review/PPC-REVIEW-008_Refinery_A_World_Model_Compendium.html'))}</td></tr>
          <tr><td class="mono">fixtures/golden/r6_provisional_qualification_evidence.json</td><td class="mono">{_esc(r6['evidence_digest_sha256'])}</td></tr>
          <tr><td class="mono">fixtures/golden/wm3_plantwide_validation_evidence.json</td><td class="mono">{_esc(wm3['evidence_digest_sha256'])}</td></tr>
          <tr><td class="mono">fixtures/golden/po01_po12b_verification_audit.json</td><td class="mono">{_esc(po_audit['audit_digest_sha256'])}</td></tr>
          <tr><td class="mono">fixtures/golden/wp7b_scenario_c_evidence.json</td><td class="mono">{_esc(scn_c.get('evidence_digest_sha256', _file_sha12('fixtures/golden/wp7b_scenario_c_evidence.json')))}</td></tr>
          <tr><td class="mono">fixtures/golden/wp7b_blind_ece_eval_evidence.json</td><td class="mono">{_esc(blind_ece.get('evidence_digest_sha256', _file_sha12('fixtures/golden/wp7b_blind_ece_eval_evidence.json')))}</td></tr>
        </tbody>
      </table>
    </div>
  </section>
</main>

<script>
const buttons = document.querySelectorAll('.filter-btn');
const rows = document.querySelectorAll('#ledger-table tbody tr');
buttons.forEach(btn => {{
  btn.addEventListener('click', () => {{
    buttons.forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    const filter = btn.dataset.filter;
    rows.forEach(tr => {{
      tr.style.display = (filter === 'all' || tr.dataset.track === filter) ? '' : 'none';
    }});
  }});
}});
</script>
</body>
</html>
"""
    return html_doc


def check_program_log(target: Path = LOG_HTML) -> bool:
    if not target.is_file():
        return False
    return target.read_text(encoding="utf-8") == build_program_log_html()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build or check PPC-LOG-001 HTML Program Build and Decision Log."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="Regenerate the committed HTML build log.")
    mode.add_argument("--check", action="store_true", help="Fail if the committed HTML build log has drifted.")
    parser.add_argument("--copy-to", type=Path, default=None, help="Optional extra output path.")
    args = parser.parse_args(argv)

    html_doc = build_program_log_html()
    if args.check:
        if not LOG_HTML.is_file():
            print(f"FAIL: missing {LOG_HTML}", file=sys.stderr)
            return 1
        if LOG_HTML.read_text(encoding="utf-8") != html_doc:
            print(
                f"FAIL: {LOG_HTML.relative_to(PPC_ROOT)} is out of sync. "
                "Run: python3 scripts/build_program_build_log.py --write",
                file=sys.stderr,
            )
            return 1
        print(f"ok  {LOG_HTML.relative_to(PPC_ROOT)} matches generator ({len(html_doc)} chars)")
        return 0

    LOG_HTML.write_text(html_doc, encoding="utf-8")
    print(f"Wrote {LOG_HTML.relative_to(PPC_ROOT)} ({len(html_doc)} chars)")
    if args.copy_to is not None:
        args.copy_to.parent.mkdir(parents=True, exist_ok=True)
        args.copy_to.write_text(html_doc, encoding="utf-8")
        print(f"Copied to {args.copy_to} ({len(html_doc)} chars)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
