#!/usr/bin/env python3
"""Deterministic native enterprise file renderers and round-trip parsers for PPC-018.

Renders genuine, byte-reproducible day-to-day enterprise files (PDF, PPTX, DOCX,
XLSX with meaningful engineering formulas, RFC 5322 EML, WebVTT .vtt transcripts,
chat JSON, genuinely self-contained offline Plotly HTML snapshots embedding
plotly.js with immutable provenance banners, Markdown, CSV, TXT, and JSON) and
round-trip parses every rendered artifact fail-closed with located excerpt hashes.
"""
from __future__ import annotations

import csv
import email
import email.policy
import hashlib
import html
import io
import json
import re
import zipfile
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime
from html.parser import HTMLParser
from typing import Any

import docx
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
import plotly.graph_objects as go
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches, Pt
from pypdf import PdfReader
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def _parse_iso(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(timezone.utc)


def _fmt_val(v: Any) -> str:
    if isinstance(v, float):
        if abs(v) >= 1000:
            return f"{v:,.2f}"
        if abs(v) >= 1:
            return f"{v:.4f}".rstrip("0").rstrip(".")
        return f"{v:.6f}".rstrip("0").rstrip(".")
    if isinstance(v, (dict, list)):
        return json.dumps(v, sort_keys=True)
    return str(v)


def _prov_label(doc: dict[str, Any]) -> str:
    classes = doc.get("value_provenance_classes") or ["SYNTHETIC", "DERIVED"]
    return "/".join(classes)


def _canonicalize_ooxml_zip(raw_bytes: bytes, fixed_iso: str) -> bytes:
    """Normalizes OOXML ZIP timestamps and core.xml dates for byte-identical SHA-256 re-renders."""
    dt = _parse_iso(fixed_iso)
    zip_dt = (max(1980, dt.year), dt.month, dt.day, dt.hour, dt.minute, dt.second)
    iso_z = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    out_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zin, zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for name in sorted(zin.namelist()):
            data = zin.read(name)
            if name == "docProps/core.xml":
                xml_s = data.decode("utf-8")
                xml_s = re.sub(
                    r"(<dcterms:(?:created|modified)[^>]*>)[^<]*(</dcterms:(?:created|modified)>)",
                    rf"\g<1>{iso_z}\g<2>",
                    xml_s,
                )
                data = xml_s.encode("utf-8")
            zi = zipfile.ZipInfo(filename=name, date_time=zip_dt)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.create_system = 3
            zi.external_attr = 0o644 << 16
            zout.writestr(zi, data)
    return out_buf.getvalue()


def _ensure_dialogue(doc: dict[str, Any], narrative: dict[str, Any]) -> list[dict[str, Any]]:
    raw = narrative.get("dialogue_or_thread") or []
    turns: list[dict[str, Any]] = []
    if isinstance(raw, list):
        for idx, item in enumerate(raw):
            if isinstance(item, dict) and str(item.get("text", "")).strip():
                turns.append(
                    {
                        "speaker_role": str(item.get("speaker_role") or doc["author_role"]),
                        "speaker_name": str(item.get("speaker_name") or doc["author_name"]),
                        "offset_min": int(item.get("offset_min", idx * 3)),
                        "text": str(item["text"]).strip(),
                    }
                )
    if len(turns) < 2:
        paras = [narrative.get("summary", "")] + list(narrative.get("body_paragraphs") or [])
        for idx, p in enumerate([x for x in paras if str(x).strip()][:4]):
            turns.append(
                {
                    "speaker_role": doc["author_role"] if idx % 2 == 0 else "Supply Planner",
                    "speaker_name": doc["author_name"] if idx % 2 == 0 else "Marcus Vance",
                    "offset_min": idx * 4,
                    "text": str(p).strip(),
                }
            )
    return turns


def _escape_rl(text: str) -> str:
    return html.escape(str(text), quote=False)


# ---------------------------------------------------------------------------
# 1. PDF Renderer (reportlab with invariant=1 for byte reproducibility)
# ---------------------------------------------------------------------------
def _render_pdf(doc: dict[str, Any], narrative: dict[str, Any], alignment_digest: str) -> bytes:
    buf = io.BytesIO()
    prov = _prov_label(doc)

    def _draw_footer(canvas, document):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#555555"))
        canvas.drawString(
            0.7 * inch,
            0.45 * inch,
            f"Pearland Petroleum Corp ({prov}) | {doc['artifact_id']} | As-Of {doc['timestamps']['authored_at']}",
        )
        canvas.drawRightString(letter[0] - 0.7 * inch, 0.45 * inch, f"Page {document.page}")
        canvas.restoreState()

    pdf = SimpleDocTemplate(
        buf,
        pagesize=letter,
        leftMargin=0.7 * inch,
        rightMargin=0.7 * inch,
        topMargin=0.7 * inch,
        bottomMargin=0.75 * inch,
        title=doc["title"],
        author=doc["author_name"],
        invariant=1,
    )
    styles = getSampleStyleSheet()
    h1 = ParagraphStyle("PpcH1", parent=styles["Heading1"], fontSize=15, textColor=colors.HexColor("#102A43"), spaceAfter=6)
    h2 = ParagraphStyle("PpcH2", parent=styles["Heading2"], fontSize=11.5, textColor=colors.HexColor("#1E3A5F"), spaceBefore=10, spaceAfter=4)
    body = ParagraphStyle("PpcBody", parent=styles["BodyText"], fontSize=9.5, leading=13.5, spaceAfter=6)
    small = ParagraphStyle("PpcSmall", parent=styles["BodyText"], fontSize=8, leading=10.5, textColor=colors.HexColor("#486581"))

    story: list[Any] = [
        Paragraph(f"PEARLAND PETROLEUM CORPORATION | VALUE PROVENANCE: {prov}", small),
        Paragraph(_escape_rl(doc["title"]), h1),
    ]
    meta_rows = [
        ["Artifact ID", doc["artifact_id"], "Scenario", doc["scenario_id"]],
        ["Family / Type", f"{doc['artifact_family']} / {doc['artifact_type']}", "As-Of Cutoff (UTC)", doc["timestamps"]["authored_at"]],
        ["Author", f"{doc['author_name']} ({doc['author_role']})", "Department", doc["author_dept"]],
        ["Decisions", ", ".join(doc["decision_ids"]), "World Digest", alignment_digest[:16]],
    ]
    meta_tbl = Table(meta_rows, colWidths=[1.15 * inch, 2.35 * inch, 1.25 * inch, 2.35 * inch])
    meta_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#F0F4F8")),
                ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#F0F4F8")),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#BCCCDC")),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
                ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.extend([meta_tbl, Spacer(1, 10)])

    story.append(Paragraph("1. Executive Summary", h2))
    story.append(Paragraph(_escape_rl(narrative.get("summary", "")), body))

    story.append(Paragraph("2. Operational and Commercial Context", h2))
    for para in narrative.get("body_paragraphs") or []:
        story.append(Paragraph(_escape_rl(para), body))

    trows = doc["knowledge_state"]["table_rows"]
    if trows:
        story.append(Paragraph("3. Structured Operating and World-Model Snapshot", h2))
        headers = list(trows[0].keys())
        data = [[str(h) for h in headers]]
        for r in trows[:16]:
            data.append([_fmt_val(r.get(h, "")) for h in headers])
        col_w = (7.1 * inch) / max(len(headers), 1)
        tbl = Table(data, colWidths=[col_w] * len(headers), repeatRows=1)
        tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#102A43")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                    ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#CBD5E1")),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
                    ("TOPPADDING", (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ]
            )
        )
        story.extend([tbl, Spacer(1, 8)])

    bullets = narrative.get("bullet_points") or []
    if bullets:
        story.append(Paragraph("4. Key Findings and Actions", h2))
        for b in bullets:
            story.append(Paragraph(f"- {_escape_rl(b)}", body))

    uncertainties = narrative.get("open_questions_or_uncertainties") or []
    if uncertainties:
        story.append(Paragraph("5. Open Uncertainties (As-Of Cutoff)", h2))
        for u in uncertainties:
            story.append(Paragraph(f"- {_escape_rl(u)}", body))

    story.append(Spacer(1, 8))
    story.append(
        Paragraph(
            f"Entities Referenced: {_escape_rl(', '.join(doc['entity_refs']))} | Value Provenance: {prov} (PPC-018 v1.0.0)",
            small,
        )
    )
    pdf.build(story, onFirstPage=_draw_footer, onLaterPages=_draw_footer)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 2. PPTX Renderer (python-pptx + canonical OOXML ZIP)
# ---------------------------------------------------------------------------
def _render_pptx(doc: dict[str, Any], narrative: dict[str, Any], alignment_digest: str) -> bytes:
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]
    prov = _prov_label(doc)

    navy = RGBColor(0x10, 0x2A, 0x43)
    slate = RGBColor(0x33, 0x4E, 0x68)
    muted = RGBColor(0x62, 0x7D, 0x98)
    white = RGBColor(0xFF, 0xFF, 0xFF)

    def _add_banner(slide, title_text: str, slide_num: int):
        bar = slide.shapes.add_textbox(Inches(0.6), Inches(0.35), Inches(12.1), Inches(0.7))
        tf = bar.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        p.text = title_text
        p.font.size = Pt(24)
        p.font.bold = True
        p.font.color.rgb = navy

        ftr = slide.shapes.add_textbox(Inches(0.6), Inches(7.0), Inches(12.1), Inches(0.35))
        ftf = ftr.text_frame
        fp = ftf.paragraphs[0]
        fp.text = f"Pearland Petroleum Corp ({prov}) | {doc['artifact_id']} | As-Of {doc['timestamps']['authored_at']} | Slide {slide_num}"
        fp.font.size = Pt(9)
        fp.font.color.rgb = muted

    s1 = prs.slides.add_slide(blank)
    tbox = s1.shapes.add_textbox(Inches(0.8), Inches(1.6), Inches(11.7), Inches(2.2))
    tf1 = tbox.text_frame
    tf1.word_wrap = True
    p1 = tf1.paragraphs[0]
    p1.text = doc["title"]
    p1.font.size = Pt(32)
    p1.font.bold = True
    p1.font.color.rgb = navy
    p2 = tf1.add_paragraph()
    p2.text = f"{doc['artifact_family']} | {doc['scenario_id']} | As-Of {doc['timestamps']['authored_at']}"
    p2.font.size = Pt(16)
    p2.font.color.rgb = slate
    p3 = tf1.add_paragraph()
    p3.text = f"Prepared by {doc['author_name']} ({doc['author_role']}, {doc['author_dept']}) | Decisions: {', '.join(doc['decision_ids'])}"
    p3.font.size = Pt(13)
    p3.font.color.rgb = muted
    p4 = tf1.add_paragraph()
    p4.text = f"Value Provenance: {prov} (PPC-018 v1.0.0) | Alignment Digest: {alignment_digest[:16]}"
    p4.font.size = Pt(11)
    p4.font.color.rgb = muted
    s1.notes_slide.notes_text_frame.text = f"Cover slide for {doc['artifact_id']} authored as of {doc['timestamps']['authored_at']}."

    s2 = prs.slides.add_slide(blank)
    _add_banner(s2, "Executive Summary and Key Takeaways", 2)
    b2 = s2.shapes.add_textbox(Inches(0.7), Inches(1.25), Inches(11.9), Inches(5.4))
    tf2 = b2.text_frame
    tf2.word_wrap = True
    p = tf2.paragraphs[0]
    p.text = narrative.get("summary", "")
    p.font.size = Pt(15)
    p.font.color.rgb = slate
    for bullet in (narrative.get("bullet_points") or [])[:6]:
        bp = tf2.add_paragraph()
        bp.text = f"- {bullet}"
        bp.font.size = Pt(13)
        bp.space_before = Pt(6)
    s2.notes_slide.notes_text_frame.text = narrative.get("summary", "")

    s3 = prs.slides.add_slide(blank)
    _add_banner(s3, "Operating Metrics and World-Model Snapshot", 3)
    trows = doc["knowledge_state"]["table_rows"]
    if trows:
        headers = list(trows[0].keys())[:7]
        show_rows = trows[:8]
        tbl_shape = s3.shapes.add_table(len(show_rows) + 1, len(headers), Inches(0.6), Inches(1.3), Inches(12.1), Inches(4.8))
        tbl = tbl_shape.table
        for c_idx, h in enumerate(headers):
            cell = tbl.cell(0, c_idx)
            cell.text = str(h)
            cell.fill.solid()
            cell.fill.fore_color.rgb = navy
            for para in cell.text_frame.paragraphs:
                para.font.bold = True
                para.font.size = Pt(11)
                para.font.color.rgb = white
        for r_idx, row in enumerate(show_rows, start=1):
            for c_idx, h in enumerate(headers):
                cell = tbl.cell(r_idx, c_idx)
                cell.text = _fmt_val(row.get(h, ""))
                for para in cell.text_frame.paragraphs:
                    para.font.size = Pt(10.5)
    s3.notes_slide.notes_text_frame.text = f"Structured figures anchored to PPC world alignment digest {alignment_digest[:16]}."

    s4 = prs.slides.add_slide(blank)
    _add_banner(s4, "Detailed Analysis and Operational Context", 4)
    b4 = s4.shapes.add_textbox(Inches(0.7), Inches(1.25), Inches(11.9), Inches(5.4))
    tf4 = b4.text_frame
    tf4.word_wrap = True
    paras = narrative.get("body_paragraphs") or []
    for idx, para_text in enumerate(paras[:4]):
        p4i = tf4.paragraphs[0] if idx == 0 else tf4.add_paragraph()
        p4i.text = para_text
        p4i.font.size = Pt(13)
        p4i.space_before = Pt(8)
    s4.notes_slide.notes_text_frame.text = " ".join(paras[:2])

    s5 = prs.slides.add_slide(blank)
    _add_banner(s5, "Open Uncertainties and Decision Governance", 5)
    b5 = s5.shapes.add_textbox(Inches(0.7), Inches(1.25), Inches(11.9), Inches(5.4))
    tf5 = b5.text_frame
    tf5.word_wrap = True
    p5 = tf5.paragraphs[0]
    p5.text = f"Decisions in Scope: {', '.join(doc['decision_ids'])} | Entities: {', '.join(doc['entity_refs'])}"
    p5.font.size = Pt(13)
    p5.font.bold = True
    p5.font.color.rgb = navy
    for u in narrative.get("open_questions_or_uncertainties") or ["Monitor ongoing constraints as of cutoff."]:
        up = tf5.add_paragraph()
        up.text = f"- {u}"
        up.font.size = Pt(13)
        up.space_before = Pt(8)
    s5.notes_slide.notes_text_frame.text = "As-of cutoff unknowns preserved without post-cutoff hindsight."

    buf = io.BytesIO()
    prs.save(buf)
    return _canonicalize_ooxml_zip(buf.getvalue(), doc["timestamps"]["authored_at"])


# ---------------------------------------------------------------------------
# 3. DOCX Renderer (python-docx + canonical OOXML ZIP)
# ---------------------------------------------------------------------------
def _render_docx(doc: dict[str, Any], narrative: dict[str, Any], alignment_digest: str) -> bytes:
    document = docx.Document()
    prov = _prov_label(doc)
    document.add_heading(doc["title"], level=0)

    meta = document.add_table(rows=4, cols=2)
    meta.style = "Table Grid"
    meta_pairs = [
        ("Artifact ID / Provenance", f"{doc['artifact_id']} | {prov} (PPC-018 v1.0.0)"),
        ("Scenario / Family", f"{doc['scenario_id']} | {doc['artifact_family']} ({doc['artifact_type']})"),
        ("Author / Cutoff UTC", f"{doc['author_name']} ({doc['author_role']}) | {doc['timestamps']['authored_at']}"),
        ("Decisions / World Digest", f"{', '.join(doc['decision_ids'])} | {alignment_digest[:16]}"),
    ]
    for idx, (k, v) in enumerate(meta_pairs):
        meta.cell(idx, 0).text = k
        meta.cell(idx, 1).text = v

    document.add_heading("Executive Summary", level=1)
    document.add_paragraph(narrative.get("summary", ""))

    document.add_heading("Analysis and Context", level=1)
    for para in narrative.get("body_paragraphs") or []:
        document.add_paragraph(para)

    trows = doc["knowledge_state"]["table_rows"]
    if trows:
        document.add_heading("Structured Data Snapshot", level=1)
        headers = list(trows[0].keys())
        tbl = document.add_table(rows=1, cols=len(headers))
        tbl.style = "Table Grid"
        for idx, h in enumerate(headers):
            tbl.rows[0].cells[idx].text = str(h)
        for row in trows[:20]:
            cells = tbl.add_row().cells
            for idx, h in enumerate(headers):
                cells[idx].text = _fmt_val(row.get(h, ""))

    bullets = narrative.get("bullet_points") or []
    if bullets:
        document.add_heading("Key Takeaways and Action Items", level=1)
        for b in bullets:
            document.add_paragraph(b, style="List Bullet")

    uncertainties = narrative.get("open_questions_or_uncertainties") or []
    if uncertainties:
        document.add_heading("Open Uncertainties (As-Of Cutoff)", level=1)
        for u in uncertainties:
            document.add_paragraph(u, style="List Bullet")

    document.add_paragraph(f"Referenced Entities: {', '.join(doc['entity_refs'])}")
    buf = io.BytesIO()
    document.save(buf)
    return _canonicalize_ooxml_zip(buf.getvalue(), doc["timestamps"]["authored_at"])


# ---------------------------------------------------------------------------
# 4. XLSX Renderer (openpyxl with meaningful engineering formulas + canonical ZIP)
# ---------------------------------------------------------------------------
_ADDITIVE_COL_TOKENS = ("bpd", "bbl", "usd", "t_per_day", "kg", "volume", "demand", "loss", "delta")
_INTENSIVE_COL_TOKENS = ("pct", "psi", "wabt", "curtailment", "val", "limit", "aki", "sulfur", "flash", "cloud")


def _build_variance_pairs(facts: dict[str, Any]) -> list[tuple[str, float, float, str]]:
    """Builds genuine distinct engineering comparison pairs (never value vs itself)."""
    pairs: list[tuple[str, float, float, str]] = []

    def _num(key: str) -> float | None:
        v = facts.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(v)
        return None

    if _num("pi_recal_plan_usd_per_day") is not None and _num("pi_orig_plan_usd_per_day") is not None:
        pairs.append(("Recalibrated LP vs Orig LP", float(facts["pi_recal_plan_usd_per_day"]), float(facts["pi_orig_plan_usd_per_day"]), "USD/day"))
    if _num("pi_feasible_alt_usd_per_day") is not None and _num("pi_recal_plan_usd_per_day") is not None:
        pairs.append(("Feasible Alt vs Recalibrated LP", float(facts["pi_feasible_alt_usd_per_day"]), float(facts["pi_recal_plan_usd_per_day"]), "USD/day"))
    if _num("pi_actual_usd_per_day") is not None and _num("pi_feasible_alt_usd_per_day") is not None:
        pairs.append(("Actual Realized vs Feasible Alt", float(facts["pi_actual_usd_per_day"]), float(facts["pi_feasible_alt_usd_per_day"]), "USD/day"))
    if _num("bob_rvp_chevron_psi") is not None and _num("bob_rvp_linear_psi") is not None:
        pairs.append(("Chevron RVP vs Linear LP RVP", float(facts["bob_rvp_chevron_psi"]), float(facts["bob_rvp_linear_psi"]), "psi"))
    if _num("bob_rvp_chevron_psi") is not None and _num("bob_rvp_cap_psi") is not None:
        pairs.append(("Chevron RVP vs Seasonal Cap", float(facts["bob_rvp_chevron_psi"]), float(facts["bob_rvp_cap_psi"]), "psi"))
    if _num("unit_5a_wabt_c") is not None:
        pairs.append(("Unit 5A WABT vs EOR Limit", float(facts["unit_5a_wabt_c"]), 385.0, "deg C"))
    if _num("crude_charge_bpd") is not None:
        pairs.append(("CDU Charge vs Max Capacity", float(facts["crude_charge_bpd"]), 190000.0, "bbl/day"))
    if _num("observed_derate_cap_bpd") is not None and _num("planned_hcu_bpd") is not None:
        pairs.append(("K-201 Derate Cap vs Planned HCU", float(facts["observed_derate_cap_bpd"]), float(facts["planned_hcu_bpd"]), "bbl/day"))
    if _num("h2cont_max_feed_bpd") is not None and _num("observed_derate_cap_bpd") is not None:
        pairs.append(("H2CONT Max Feed vs K-201 Cap", float(facts["h2cont_max_feed_bpd"]), float(facts["observed_derate_cap_bpd"]), "bbl/day"))
    if _num("median_effective_charge_bpd") is not None:
        pairs.append(("Harvey Median Charge vs Nominal", float(facts["median_effective_charge_bpd"]), 180000.0, "bbl/day"))
    if _num("severe_effective_charge_bpd") is not None:
        pairs.append(("Harvey Severe Charge vs Nominal", float(facts["severe_effective_charge_bpd"]), 180000.0, "bbl/day"))
    if _num("ulsd_cap_outage_proxy_usd_per_day") is not None and _num("baseline_lp_margin_usd_per_day") is not None:
        pairs.append(("Unit 5A Outage Proxy vs Baseline LP", float(facts["ulsd_cap_outage_proxy_usd_per_day"]), float(facts["baseline_lp_margin_usd_per_day"]), "USD/day"))
    if _num("volume_bbl") is not None:
        pairs.append(("TK-101H LOT-44 Volume vs Daily CDU", float(facts["volume_bbl"]), 180000.0, "bbl"))
    if not pairs:
        pairs.append(("Operating Baseline vs Nominal Capacity", 180000.0, 190000.0, "bbl/day"))
    return pairs


def _render_xlsx(doc: dict[str, Any], narrative: dict[str, Any], alignment_digest: str) -> bytes:
    wb = openpyxl.Workbook()
    header_fill = PatternFill(start_color="102A43", end_color="102A43", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    bold_font = Font(bold=True)
    prov = _prov_label(doc)

    ws_sum = wb.active
    ws_sum.title = "Summary"
    ws_sum.append([f"Pearland Petroleum Corporation ({prov} - PPC-018 v1.0.0)"])
    ws_sum["A1"].font = Font(bold=True, size=13)
    ws_sum.append(["Title", doc["title"]])
    ws_sum.append(["Artifact ID", doc["artifact_id"]])
    ws_sum.append(["Scenario", doc["scenario_id"]])
    ws_sum.append(["Author", f"{doc['author_name']} ({doc['author_role']})"])
    ws_sum.append(["As-Of Cutoff (UTC)", doc["timestamps"]["authored_at"]])
    ws_sum.append(["Decisions", ", ".join(doc["decision_ids"])])
    ws_sum.append(["Entities", ", ".join(doc["entity_refs"])])
    ws_sum.append(["World Alignment Digest", alignment_digest])
    ws_sum.append(["Executive Summary", narrative.get("summary", "")])
    for idx, para in enumerate(narrative.get("body_paragraphs") or [], start=1):
        ws_sum.append([f"Narrative Note {idx}", para])
    for idx, b in enumerate(narrative.get("bullet_points") or [], start=1):
        ws_sum.append([f"Action / Finding {idx}", b])
    for idx, u in enumerate(narrative.get("open_questions_or_uncertainties") or [], start=1):
        ws_sum.append([f"Open Uncertainty {idx}", u])
    ws_sum.column_dimensions["A"].width = 26
    ws_sum.column_dimensions["B"].width = 96

    ws_data = wb.create_sheet("Structured_Data")
    trows = doc["knowledge_state"]["table_rows"] or [{"metric": "status", "value": 0.0}]
    headers = list(trows[0].keys())
    ws_data.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws_data.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center")

    numeric_cols: set[int] = set()
    for row in trows:
        vals = []
        for idx, h in enumerate(headers, start=1):
            v = row.get(h, "")
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                numeric_cols.add(idx)
                vals.append(v)
            else:
                vals.append(_fmt_val(v))
        ws_data.append(vals)

    # Only add a Structured_Data summary row for homogeneous entity tables (unit/customer_id/terminal).
    # Never aggregate heterogeneous-unit rows (property/asset), mutually exclusive cases/stages/modes,
    # or cumulative event timelines (record_id like Scenario B S2-M1..S2-L2 where summing double-counts).
    homogeneous_entity_table = headers[0].lower() in ("unit", "customer_id", "terminal")
    if homogeneous_entity_table and len(trows) >= 2:
        last_data_row = len(trows) + 1
        stat_row = last_data_row + 1
        ws_data.cell(row=stat_row, column=1, value="SUMMARY (Formula)").font = bold_font
        for c_idx in range(2, len(headers) + 1):
            h_low = headers[c_idx - 1].lower()
            col_letter = openpyxl.utils.get_column_letter(c_idx)
            if c_idx in numeric_cols:
                is_additive = any(tok in h_low for tok in _ADDITIVE_COL_TOKENS) and not any(tok in h_low for tok in _INTENSIVE_COL_TOKENS)
                if is_additive:
                    ws_data.cell(row=stat_row, column=c_idx, value=f"=SUM({col_letter}2:{col_letter}{last_data_row})").font = bold_font
                else:
                    ws_data.cell(row=stat_row, column=c_idx, value=f"=AVERAGE({col_letter}2:{col_letter}{last_data_row})").font = bold_font
            else:
                ws_data.cell(row=stat_row, column=c_idx, value=f"=COUNTA({col_letter}2:{col_letter}{last_data_row})")

    # Sheet 3: Variance_Calc — genuine distinct engineering comparison pairs with Delta and Pct formulas
    ws_var = wb.create_sheet("Variance_Calc")
    ws_var.append(["Comparison_Metric", "Observed_Or_Case", "Reference_Or_Limit", "Delta_Formula", "Pct_Diff_Formula", "Unit"])
    for col_idx in range(1, 7):
        c = ws_var.cell(row=1, column=col_idx)
        c.fill = header_fill
        c.font = header_font

    for row_idx, (label, observed_v, ref_v, unit) in enumerate(_build_variance_pairs(doc["knowledge_state"]["structured_facts"]), start=2):
        ws_var.cell(row=row_idx, column=1, value=label)
        ws_var.cell(row=row_idx, column=2, value=observed_v)
        ws_var.cell(row=row_idx, column=3, value=ref_v)
        ws_var.cell(row=row_idx, column=4, value=f"=B{row_idx}-C{row_idx}")
        ws_var.cell(row=row_idx, column=5, value=f"=IF(C{row_idx}<>0,(B{row_idx}-C{row_idx})/C{row_idx},0)")
        ws_var.cell(row=row_idx, column=6, value=unit)
    for col_letter, width in (("A", 36), ("B", 18), ("C", 18), ("D", 18), ("E", 18), ("F", 12)):
        ws_var.column_dimensions[col_letter].width = width

    buf = io.BytesIO()
    wb.save(buf)
    return _canonicalize_ooxml_zip(buf.getvalue(), doc["timestamps"]["authored_at"])


# ---------------------------------------------------------------------------
# 5. EML Renderer (RFC 5322 email.message.EmailMessage)
# ---------------------------------------------------------------------------
def _render_eml(doc: dict[str, Any], narrative: dict[str, Any], alignment_digest: str) -> bytes:
    msg = EmailMessage()
    t_auth = _parse_iso(doc["timestamps"]["authored_at"])
    prov = _prov_label(doc)
    msg["From"] = f"{doc['author_name']} <{doc['author_email']}>"
    msg["To"] = "Refinery A Operations & Planning <refa-ops-planning@pearland-petro.example>"
    msg["Cc"] = "VCO Continuous Improvement <vco-ci@pearland-petro.example>"
    msg["Date"] = format_datetime(t_auth)
    msg["Subject"] = f"[{doc['scenario_id']}] {doc['title']}"
    msg["Message-ID"] = f"<{doc['artifact_id'].lower()}.{int(t_auth.timestamp())}@pearland-petro.example>"
    msg["X-PPC-Artifact-ID"] = doc["artifact_id"]
    msg["X-PPC-Provenance"] = prov
    msg["X-PPC-AsOf-UTC"] = doc["timestamps"]["authored_at"]
    msg["X-PPC-World-Digest"] = alignment_digest[:16]

    turns = _ensure_dialogue(doc, narrative)
    lines = [
        f"Pearland Petroleum Corporation | {prov} Email Thread ({doc['artifact_id']})",
        f"As-Of Cutoff: {doc['timestamps']['authored_at']} | Decisions: {', '.join(doc['decision_ids'])}",
        "",
        "Executive Summary:",
        narrative.get("summary", ""),
        "",
    ]
    for idx, turn in enumerate(turns, start=1):
        ts = (t_auth - timedelta(minutes=max(0, (len(turns) - idx) * 5))).strftime("%Y-%m-%dT%H:%M:%SZ")
        lines.extend(
            [
                f"--- Message {idx} | {turn['speaker_name']} ({turn['speaker_role']}) | {ts} ---",
                turn["text"],
                "",
            ]
        )

    lines.append("Key Operating Figures (As-Of Cutoff):")
    for row in doc["knowledge_state"]["table_rows"][:12]:
        lines.append("  " + " | ".join(f"{k}={_fmt_val(v)}" for k, v in row.items()))

    bullets = narrative.get("bullet_points") or []
    if bullets:
        lines.extend(["", "Action Items:"])
        for b in bullets:
            lines.append(f"  - {b}")

    uncertainties = narrative.get("open_questions_or_uncertainties") or []
    if uncertainties:
        lines.extend(["", "Open Uncertainties:"])
        for u in uncertainties:
            lines.append(f"  - {u}")

    msg.set_content("\n".join(lines), subtype="plain", charset="utf-8")
    return msg.as_bytes()


# ---------------------------------------------------------------------------
# 6. WebVTT Transcript Renderer (.vtt)
# ---------------------------------------------------------------------------
def _fmt_vtt_ts(total_seconds: int) -> str:
    hrs, rem = divmod(total_seconds, 3600)
    mins, secs = divmod(rem, 60)
    return f"{hrs:02d}:{mins:02d}:{secs:02d}.000"


def _render_vtt(doc: dict[str, Any], narrative: dict[str, Any], alignment_digest: str) -> bytes:
    turns = _ensure_dialogue(doc, narrative)
    prov = _prov_label(doc)
    lines = [
        "WEBVTT",
        "",
        f"NOTE Pearland Petroleum Corp ({prov}) Meeting Transcript | {doc['artifact_id']} | {doc['title']}",
        f"NOTE As-Of Cutoff: {doc['timestamps']['authored_at']} | World Digest: {alignment_digest[:16]}",
        "",
    ]
    cursor_sec = 0
    lines.extend(
        [
            "1",
            f"{_fmt_vtt_ts(cursor_sec)} --> {_fmt_vtt_ts(cursor_sec + 35)}",
            f"<v {doc['author_name']} ({doc['author_role']})>{narrative.get('summary', '').strip()}",
            "",
        ]
    )
    cursor_sec += 40
    cue_num = 2
    for turn in turns:
        end_sec = cursor_sec + 45
        lines.extend(
            [
                str(cue_num),
                f"{_fmt_vtt_ts(cursor_sec)} --> {_fmt_vtt_ts(end_sec)}",
                f"<v {turn['speaker_name']} ({turn['speaker_role']})>{turn['text']}",
                "",
            ]
        )
        cursor_sec = end_sec + 5
        cue_num += 1

    if doc["knowledge_state"]["table_rows"]:
        recap_parts = [
            ", ".join(f"{k}: {_fmt_val(v)}" for k, v in row.items())
            for row in doc["knowledge_state"]["table_rows"][:4]
        ]
        lines.extend(
            [
                str(cue_num),
                f"{_fmt_vtt_ts(cursor_sec)} --> {_fmt_vtt_ts(cursor_sec + 40)}",
                f"<v {doc['author_name']} ({doc['author_role']})>For the record as of {doc['timestamps']['authored_at']}, figures confirmed: " + " ; ".join(recap_parts),
                "",
            ]
        )
    return "\n".join(lines).encode("utf-8")


# ---------------------------------------------------------------------------
# 7. Chat JSON Renderer (chat_json)
# ---------------------------------------------------------------------------
def _render_chat_json(doc: dict[str, Any], narrative: dict[str, Any], alignment_digest: str) -> bytes:
    t_auth = _parse_iso(doc["timestamps"]["authored_at"])
    turns = _ensure_dialogue(doc, narrative)
    messages = []
    for idx, turn in enumerate(turns, start=1):
        ts = (t_auth - timedelta(minutes=max(0, (len(turns) - idx) * 3))).strftime("%Y-%m-%dT%H:%M:%SZ")
        messages.append(
            {
                "message_id": f"{doc['artifact_id']}-MSG-{idx:02d}",
                "channel": f"#{doc['scenario_id'].lower()}-ops",
                "timestamp_utc": ts,
                "sender_role": turn["speaker_role"],
                "sender_name": turn["speaker_name"],
                "text": turn["text"],
            }
        )
    payload = {
        "schema": "ppc.chat_export.v1",
        "artifact_id": doc["artifact_id"],
        "title": doc["title"],
        "scenario_id": doc["scenario_id"],
        "value_provenance_classes": doc.get("value_provenance_classes") or ["SYNTHETIC", "DERIVED"],
        "as_of_utc": doc["timestamps"]["authored_at"],
        "world_alignment_digest": alignment_digest,
        "decision_ids": doc["decision_ids"],
        "entity_refs": doc["entity_refs"],
        "summary": narrative.get("summary", ""),
        "messages": messages,
        "pinned_metrics_table": doc["knowledge_state"]["table_rows"],
        "open_questions_or_uncertainties": narrative.get("open_questions_or_uncertainties") or [],
    }
    return (json.dumps(payload, indent=2, sort_keys=False) + "\n").encode("utf-8")


# ---------------------------------------------------------------------------
# 8. Genuinely Self-Contained Frozen Plotly HTML Snapshot (embedded plotly.js)
# ---------------------------------------------------------------------------
def _render_plotly_html(doc: dict[str, Any], narrative: dict[str, Any], alignment_digest: str) -> bytes:
    cspec = doc.get("chart_spec") or {}
    x_vals = cspec.get("x") or ["M01", "M02", "M03"]
    y_vals = cspec.get("y") or [1.0, 2.0, 3.0]
    chart_title = cspec.get("chart_title") or doc["title"]
    y_title = cspec.get("y_title") or "Value"
    series_name = cspec.get("series_name") or "Metric"
    prov = _prov_label(doc)

    fig = go.Figure(
        data=[
            go.Bar(
                x=x_vals,
                y=y_vals,
                name=series_name,
                marker_color="#1E40AF",
                text=[_fmt_val(v) for v in y_vals],
                textposition="auto",
            )
        ]
    )
    fig.update_layout(
        title=chart_title,
        yaxis_title=y_title,
        template="plotly_white",
        margin=dict(l=50, r=30, t=60, b=50),
        height=420,
    )
    # Deterministic div_id + inline embedded plotly.js (zero external CDN dependency!)
    plotly_fragment = fig.to_html(
        full_html=False,
        include_plotlyjs=True,
        div_id=f"plotly-{doc['artifact_id'].lower()}",
    )

    trows = doc["knowledge_state"]["table_rows"]
    table_html = ""
    if trows:
        headers = list(trows[0].keys())
        th = "".join(f"<th>{html.escape(str(h))}</th>" for h in headers)
        tr_list = []
        for r in trows:
            tds = "".join(f"<td>{html.escape(_fmt_val(r.get(h, '')))}</td>" for h in headers)
            tr_list.append(f"<tr>{tds}</tr>")
        table_html = f"<table><thead><tr>{th}</tr></thead><tbody>{''.join(tr_list)}</tbody></table>"

    paras_html = "".join(f"<p>{html.escape(str(p))}</p>" for p in (narrative.get("body_paragraphs") or []))
    bullets_html = "".join(f"<li>{html.escape(str(b))}</li>" for b in (narrative.get("bullet_points") or []))
    uncert_html = "".join(f"<li>{html.escape(str(u))}</li>" for u in (narrative.get("open_questions_or_uncertainties") or []))

    doc_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="ppc-artifact-id" content="{html.escape(doc['artifact_id'])}" />
  <meta name="ppc-as-of-utc" content="{html.escape(doc['timestamps']['authored_at'])}" />
  <meta name="ppc-query-time-utc" content="{html.escape(doc['timestamps']['recorded_at'])}" />
  <meta name="ppc-source-version" content="ppc018-v1.0.0" />
  <meta name="ppc-value-provenance" content="{html.escape(prov)}" />
  <meta name="ppc-world-digest" content="{html.escape(alignment_digest)}" />
  <title>{html.escape(doc['title'])}</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; color: #102a43; max-width: 1080px; margin: 24px auto; padding: 0 20px; line-height: 1.5; }}
    .banner {{ background: #f0f4f8; border-left: 4px solid #1e40af; padding: 12px 16px; margin-bottom: 20px; font-size: 13px; }}
    table {{ border-collapse: collapse; width: 100%; margin: 16px 0; font-size: 13px; }}
    th, td {{ border: 1px solid #cbd5e1; padding: 6px 10px; text-align: left; }}
    th {{ background: #102a43; color: #ffffff; }}
  </style>
</head>
<body>
  <div class="banner" data-ppc-frozen-snapshot="true">
    <strong>FROZEN BRONZE PLOTLY REPORT SNAPSHOT ({html.escape(prov)})</strong><br />
    Artifact ID: {html.escape(doc['artifact_id'])} | Scenario: {html.escape(doc['scenario_id'])} |
    As-Of Cutoff: {html.escape(doc['timestamps']['authored_at'])} | Query Time: {html.escape(doc['timestamps']['recorded_at'])} |
    Source Version: ppc018-v1.0.0 | World Alignment Digest: {html.escape(alignment_digest[:16])}
  </div>
  <h1>{html.escape(doc['title'])}</h1>
  <p><strong>Author:</strong> {html.escape(doc['author_name'])} ({html.escape(doc['author_role'])}, {html.escape(doc['author_dept'])}) |
     <strong>Decisions:</strong> {html.escape(', '.join(doc['decision_ids']))}</p>
  <section id="executive-summary">
    <h2>Executive Summary</h2>
    <p>{html.escape(str(narrative.get('summary', '')))}</p>
  </section>
  <section id="frozen-chart">
    <h2>Interactive Frozen Chart Snapshot</h2>
    {plotly_fragment}
  </section>
  <section id="analysis">
    <h2>Operational Commentary</h2>
    {paras_html}
    <ul>{bullets_html}</ul>
  </section>
  <section id="structured-table">
    <h2>Structured Source Table (As-Of Snapshot)</h2>
    {table_html}
  </section>
  <section id="uncertainties">
    <h2>Open Uncertainties (As-Of Cutoff)</h2>
    <ul>{uncert_html}</ul>
  </section>
</body>
</html>
"""
    return doc_html.encode("utf-8")


# ---------------------------------------------------------------------------
# 9-12. MD, CSV, TXT, JSON Renderers
# ---------------------------------------------------------------------------
def _render_md(doc: dict[str, Any], narrative: dict[str, Any], alignment_digest: str) -> bytes:
    prov = _prov_label(doc)
    lines = [
        f"# {doc['title']}",
        "",
        f"- **Artifact ID:** `{doc['artifact_id']}`",
        f"- **Scenario:** `{doc['scenario_id']}`",
        f"- **Family / Type:** {doc['artifact_family']} / `{doc['artifact_type']}`",
        f"- **Author:** {doc['author_name']} ({doc['author_role']}, {doc['author_dept']})",
        f"- **As-Of Cutoff (UTC):** `{doc['timestamps']['authored_at']}`",
        f"- **Decisions:** {', '.join(doc['decision_ids'])}",
        f"- **Entities:** {', '.join(doc['entity_refs'])}",
        f"- **Value Provenance:** {prov} (PPC-018 v1.0.0, world digest `{alignment_digest[:16]}`)",
        "",
        "## Executive Summary",
        "",
        str(narrative.get("summary", "")),
        "",
        "## Operational Notes and Analysis",
        "",
    ]
    for p in narrative.get("body_paragraphs") or []:
        lines.extend([str(p), ""])

    trows = doc["knowledge_state"]["table_rows"]
    if trows:
        headers = list(trows[0].keys())
        lines.append("## Structured Snapshot")
        lines.append("")
        lines.append("| " + " | ".join(str(h) for h in headers) + " |")
        lines.append("| " + " | ".join("---" for _ in headers) + " |")
        for r in trows:
            lines.append("| " + " | ".join(_fmt_val(r.get(h, "")) for h in headers) + " |")
        lines.append("")

    bullets = narrative.get("bullet_points") or []
    if bullets:
        lines.append("## Key Findings and Actions")
        lines.append("")
        for b in bullets:
            lines.append(f"- {b}")
        lines.append("")

    uncertainties = narrative.get("open_questions_or_uncertainties") or []
    if uncertainties:
        lines.append("## Open Uncertainties (As-Of Cutoff)")
        lines.append("")
        for u in uncertainties:
            lines.append(f"- {u}")
        lines.append("")

    return "\n".join(lines).encode("utf-8")


def _render_csv(doc: dict[str, Any], narrative: dict[str, Any], alignment_digest: str) -> bytes:
    trows = doc["knowledge_state"]["table_rows"] or [{"metric": "status", "value": "ok"}]
    base_cols = list(trows[0].keys())
    extra_cols = ["artifact_id", "scenario_id", "as_of_utc", "author_role", "value_provenance", "narrative_note"]
    fieldnames = base_cols + [c for c in extra_cols if c not in base_cols]
    notes_pool = [narrative.get("summary", "")] + list(narrative.get("bullet_points") or [])
    prov = _prov_label(doc)

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for idx, row in enumerate(trows):
        out = {k: row.get(k, "") for k in base_cols}
        out["artifact_id"] = doc["artifact_id"]
        out["scenario_id"] = doc["scenario_id"]
        out["as_of_utc"] = doc["timestamps"]["authored_at"]
        out["author_role"] = doc["author_role"]
        out["value_provenance"] = prov
        out["narrative_note"] = str(notes_pool[idx % len(notes_pool)]).replace("\n", " ").strip()
        writer.writerow(out)
    return buf.getvalue().encode("utf-8")


def _render_txt(doc: dict[str, Any], narrative: dict[str, Any], alignment_digest: str) -> bytes:
    prov = _prov_label(doc)
    lines = [
        f"PEARLAND PETROLEUM CORPORATION ({prov} - PPC-018 v1.0.0)",
        "=" * 72,
        f"TITLE:         {doc['title']}",
        f"ARTIFACT_ID:   {doc['artifact_id']}",
        f"SCENARIO:      {doc['scenario_id']}",
        f"AUTHOR:        {doc['author_name']} ({doc['author_role']})",
        f"AS_OF_UTC:     {doc['timestamps']['authored_at']}",
        f"DECISIONS:     {', '.join(doc['decision_ids'])}",
        f"WORLD_DIGEST:  {alignment_digest[:16]}",
        "=" * 72,
        "",
        "EXECUTIVE SUMMARY",
        str(narrative.get("summary", "")),
        "",
        "ANALYSIS",
    ]
    for p in narrative.get("body_paragraphs") or []:
        lines.extend([str(p), ""])

    lines.append("STRUCTURED METRICS")
    for row in doc["knowledge_state"]["table_rows"]:
        lines.append("  " + " | ".join(f"{k}={_fmt_val(v)}" for k, v in row.items()))

    bullets = narrative.get("bullet_points") or []
    if bullets:
        lines.extend(["", "KEY FINDINGS"])
        for b in bullets:
            lines.append(f"  * {b}")

    uncertainties = narrative.get("open_questions_or_uncertainties") or []
    if uncertainties:
        lines.extend(["", "OPEN UNCERTAINTIES"])
        for u in uncertainties:
            lines.append(f"  * {u}")
    lines.append("")
    return "\n".join(lines).encode("utf-8")


def _render_json(doc: dict[str, Any], narrative: dict[str, Any], alignment_digest: str) -> bytes:
    payload: dict[str, Any] = {
        "schema": "ppc.unstructured_structured_notice.v1",
        "artifact_id": doc["artifact_id"],
        "title": doc["title"],
        "scenario_id": doc["scenario_id"],
        "artifact_family": doc["artifact_family"],
        "artifact_type": doc["artifact_type"],
        "value_provenance_classes": doc.get("value_provenance_classes") or ["SYNTHETIC", "DERIVED"],
        "as_of_utc": doc["timestamps"]["authored_at"],
        "world_alignment_digest": alignment_digest,
        "author": {
            "name": doc["author_name"],
            "role": doc["author_role"],
            "email": doc["author_email"],
            "department": doc["author_dept"],
        },
        "decision_ids": doc["decision_ids"],
        "entity_refs": doc["entity_refs"],
        "structured_facts": doc["knowledge_state"]["structured_facts"],
        "table_rows": doc["knowledge_state"]["table_rows"],
        "narrative": {
            "summary": narrative.get("summary", ""),
            "body_paragraphs": narrative.get("body_paragraphs") or [],
            "bullet_points": narrative.get("bullet_points") or [],
            "open_questions_or_uncertainties": narrative.get("open_questions_or_uncertainties") or [],
        },
    }
    if doc.get("source_uri"):
        payload["source_uri"] = doc["source_uri"]
    return (json.dumps(payload, indent=2, sort_keys=False) + "\n").encode("utf-8")


RENDERERS = {
    "pdf": _render_pdf,
    "pptx": _render_pptx,
    "docx": _render_docx,
    "xlsx": _render_xlsx,
    "eml": _render_eml,
    "vtt": _render_vtt,
    "chat_json": _render_chat_json,
    "plotly_html": _render_plotly_html,
    "md": _render_md,
    "csv": _render_csv,
    "txt": _render_txt,
    "json": _render_json,
}


def render_native_artifact(doc: dict[str, Any], narrative: dict[str, Any], alignment_digest_sha256: str) -> bytes:
    fmt = doc["file_format"]
    if fmt not in RENDERERS:
        raise ValueError(f"Unsupported native format: {fmt}")
    return RENDERERS[fmt](doc, narrative, alignment_digest_sha256)


# ---------------------------------------------------------------------------
# Fail-Closed Round-Trip Binary / Native Parser (with Located Excerpt Hashing)
# ---------------------------------------------------------------------------
class _VisibleHTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip = False
        self._in_exec_summary = False
        self.parts: list[str] = []
        self.exec_summary_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("script", "style"):
            self._skip = True
        if t == "section" and dict(attrs).get("id") == "executive-summary":
            self._in_exec_summary = True

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style"):
            self._skip = False
        if t == "section" and self._in_exec_summary:
            self._in_exec_summary = False

    def handle_data(self, data: str) -> None:
        if not self._skip:
            txt = data.strip()
            if txt:
                self.parts.append(txt)
                if self._in_exec_summary:
                    self.exec_summary_parts.append(txt)


def parse_and_extract_native_artifact(file_format: str, raw_bytes: bytes, doc: dict[str, Any] | None = None) -> dict[str, Any]:
    """Round-trip parses a rendered native file fail-closed and hashes the exact located excerpt."""
    try:
        if not raw_bytes:
            raise ValueError("Empty artifact bytes")

        stats: dict[str, Any] = {"byte_size": len(raw_bytes)}
        extracted_text = ""
        located_text = ""
        locator_value = "section:1"

        if file_format == "pdf":
            reader = PdfReader(io.BytesIO(raw_bytes))
            pages = [p.extract_text() or "" for p in reader.pages]
            if not pages or not any(p.strip() for p in pages):
                raise ValueError("PDF extracted zero text")
            stats["page_count"] = len(pages)
            extracted_text = "\n".join(pages)
            located_text = pages[0]
            locator_value = "page:1"

        elif file_format == "pptx":
            prs = Presentation(io.BytesIO(raw_bytes))
            slide_texts: list[str] = []
            for s in prs.slides:
                s_parts: list[str] = []
                for shape in s.shapes:
                    if shape.has_text_frame:
                        s_parts.append(shape.text_frame.text)
                    if shape.has_table:
                        for r in shape.table.rows:
                            s_parts.append(" | ".join(c.text for c in r.cells))
                if s.has_notes_slide and s.notes_slide.notes_text_frame:
                    s_parts.append(s.notes_slide.notes_text_frame.text)
                slide_texts.append("\n".join(s_parts))
            if len(slide_texts) < 4:
                raise ValueError(f"PPTX expected >=4 slides, found {len(slide_texts)}")
            stats["slide_count"] = len(slide_texts)
            extracted_text = "\n".join(slide_texts)
            located_text = slide_texts[1]
            locator_value = "slide:2"

        elif file_format == "docx":
            d = docx.Document(io.BytesIO(raw_bytes))
            para_texts = [p.text for p in d.paragraphs if p.text.strip()]
            parts = list(para_texts)
            for t in d.tables:
                for row in t.rows:
                    parts.append(" | ".join(c.text.strip() for c in row.cells))
            if not parts:
                raise ValueError("DOCX extracted zero paragraphs/tables")
            stats["paragraph_count"] = len(d.paragraphs)
            stats["table_count"] = len(d.tables)
            extracted_text = "\n".join(parts)
            # Locate the Executive Summary paragraph specifically
            exec_idx = next((i for i, t in enumerate(para_texts) if t.strip() == "Executive Summary"), -1)
            located_text = para_texts[exec_idx + 1] if exec_idx >= 0 and exec_idx + 1 < len(para_texts) else para_texts[0]
            locator_value = "section:Executive Summary"

        elif file_format == "xlsx":
            wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=False)
            parts: list[str] = []
            formula_count = 0
            variance_formula_count = 0
            row_count = 0
            for ws in wb.worksheets:
                parts.append(f"[Sheet:{ws.title}]")
                for row in ws.iter_rows(values_only=True):
                    row_count += 1
                    row_strs = []
                    for val in row:
                        if val is not None:
                            sval = str(val)
                            if sval.startswith("="):
                                formula_count += 1
                                if ws.title == "Variance_Calc":
                                    variance_formula_count += 1
                            row_strs.append(sval)
                    if row_strs:
                        parts.append(" | ".join(row_strs))
            if formula_count < 1 or variance_formula_count < 1:
                raise ValueError("XLSX workbook has zero engineering variance formulas")
            # Locate row 2 of Structured_Data specifically
            sd = wb["Structured_Data"]
            row2_vals = [str(v) for v in next(sd.iter_rows(min_row=2, max_row=2, values_only=True)) if v is not None]
            located_text = " | ".join(row2_vals)
            stats["sheet_count"] = len(wb.worksheets)
            stats["row_count"] = row_count
            stats["formula_count"] = formula_count
            stats["variance_formula_count"] = variance_formula_count
            extracted_text = "\n".join(parts)
            locator_value = "row:Structured_Data!2"

        elif file_format == "eml":
            parsed = email.message_from_bytes(raw_bytes, policy=email.policy.default)
            for req_hdr in ("From", "To", "Date", "Subject", "Message-ID"):
                if not parsed[req_hdr]:
                    raise ValueError(f"EML missing required RFC 5322 header: {req_hdr}")
            body_text = parsed.get_content() if hasattr(parsed, "get_content") else str(parsed.get_payload())
            if not str(body_text).strip():
                raise ValueError("EML empty body")
            stats["message_id"] = str(parsed["Message-ID"])
            extracted_text = f"Subject: {parsed['Subject']}\nFrom: {parsed['From']}\n{body_text}"
            m1 = re.search(r"--- Message 1[^\n]*---\n(.+?)(?:\n--- Message 2|\nKey Operating Figures|\Z)", str(body_text), flags=re.DOTALL)
            located_text = m1.group(1).strip() if m1 else str(body_text).strip()
            locator_value = f"message:{parsed['Message-ID']}"

        elif file_format == "vtt":
            text = raw_bytes.decode("utf-8")
            if not text.startswith("WEBVTT"):
                raise ValueError("VTT missing WEBVTT header")
            cue_matches = list(
                re.finditer(
                    r"(\d{2}:\d{2}:\d{2}\.\d{3})\s+-->\s+(\d{2}:\d{2}:\d{2}\.\d{3})\n(.+)",
                    text,
                )
            )
            if len(cue_matches) < 2:
                raise ValueError(f"VTT expected >=2 cues, found {len(cue_matches)}")
            stats["cue_count"] = len(cue_matches)
            extracted_text = text
            first_cue = cue_matches[0]
            located_text = first_cue.group(3).strip()
            locator_value = f"time_window:{first_cue.group(1)}-{first_cue.group(2)}"

        elif file_format == "chat_json":
            obj = json.loads(raw_bytes.decode("utf-8"))
            msgs = obj.get("messages")
            if not isinstance(msgs, list) or len(msgs) < 2:
                raise ValueError("chat_json missing >=2 messages")
            stats["message_count"] = len(msgs)
            extracted_text = json.dumps(obj, sort_keys=True)
            located_text = str(msgs[0]["text"])
            locator_value = f"message:{msgs[0]['message_id']}"

        elif file_format == "plotly_html":
            text = raw_bytes.decode("utf-8")
            if 'data-ppc-frozen-snapshot="true"' not in text or "plotly-graph-div" not in text:
                raise ValueError("plotly_html missing Plotly figure or frozen provenance banner")
            if 'src="https://cdn.plot.ly' in text or len(raw_bytes) < 500_000:
                raise ValueError("plotly_html must embed plotly.js offline rather than loading cdn.plot.ly")
            extractor = _VisibleHTMLTextExtractor()
            extractor.feed(text)
            extracted_text = "\n".join(extractor.parts)
            located_text = " ".join(extractor.exec_summary_parts) or extracted_text
            stats["has_plotly_div"] = True
            stats["offline_self_contained"] = True
            locator_value = "section:executive-summary"

        elif file_format == "csv":
            text = raw_bytes.decode("utf-8")
            rows = list(csv.DictReader(io.StringIO(text)))
            if not rows:
                raise ValueError("CSV has zero rows")
            stats["row_count"] = len(rows)
            extracted_text = text
            located_text = json.dumps(rows[0], sort_keys=True)
            locator_value = "row:2"

        elif file_format == "json":
            obj = json.loads(raw_bytes.decode("utf-8"))
            if not isinstance(obj, dict) or not obj:
                raise ValueError("JSON root must be a non-empty object")
            stats["top_level_keys"] = len(obj)
            extracted_text = json.dumps(obj, sort_keys=True)
            located_text = json.dumps(obj.get("structured_facts", obj), sort_keys=True)
            if doc and doc.get("locator_kind") == "uri" and doc.get("source_uri"):
                locator_value = str(doc["source_uri"])
            else:
                locator_value = "$.structured_facts"

        elif file_format == "md":
            text = raw_bytes.decode("utf-8")
            if len(text.strip()) < 40:
                raise ValueError("md content unexpectedly short")
            stats["line_count"] = len(text.splitlines())
            extracted_text = text
            m_sec = re.search(r"## Executive Summary\n\n(.+?)(?:\n\n##|\Z)", text, flags=re.DOTALL)
            located_text = m_sec.group(1).strip() if m_sec else text.strip()
            locator_value = "section:Executive Summary"

        elif file_format == "txt":
            text = raw_bytes.decode("utf-8")
            if len(text.strip()) < 40:
                raise ValueError("txt content unexpectedly short")
            stats["line_count"] = len(text.splitlines())
            extracted_text = text
            m_sec = re.search(r"EXECUTIVE SUMMARY\n(.+?)(?:\n\nANALYSIS|\Z)", text, flags=re.DOTALL)
            located_text = m_sec.group(1).strip() if m_sec else text.strip()
            locator_value = "section:Executive Summary"

        else:
            raise ValueError(f"Unknown format: {file_format}")

        excerpt_clean = " ".join(located_text.split())[:500]
        if not excerpt_clean:
            raise ValueError("Located excerpt is empty")
        return {
            "ok": True,
            "file_format": file_format,
            "extracted_text": extracted_text,
            "located_text": located_text,
            "stats": stats,
            "locator_value": locator_value,
            "excerpt": excerpt_clean,
            "excerpt_sha256": hashlib.sha256(excerpt_clean.encode("utf-8")).hexdigest(),
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "file_format": file_format,
            "extracted_text": "",
            "located_text": "",
            "stats": {"byte_size": len(raw_bytes) if raw_bytes else 0},
            "locator_value": "",
            "excerpt": "",
            "excerpt_sha256": "",
            "error": f"{type(exc).__name__}: {exc}",
        }
