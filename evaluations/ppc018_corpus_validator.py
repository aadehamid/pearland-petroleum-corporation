#!/usr/bin/env python3
"""PPC-018 12-Month Native Unstructured Evidence Corpus Builder, Validator, and R2 Publisher.

Orchestrates:
1. Live PPC world-model + structured-data alignment snapshot (`ppc018_world_alignment`)
2. 384-document strictly per-document cutoff-isolated catalog (`ppc018_corpus_catalog`, zero hidden truth in Git)
3. Pre-render 256-bit CSPRNG hidden canary + runtime-only hidden evaluation ledger (`author_hidden_evaluation_ledger`)
4. Kimi 3.1 Pro cutoff-isolated narrative authoring keyed by `(artifact_id, model, prompt_template_version, facts_sha256)`
5. Byte-reproducible native rendering (PDF, PPTX, DOCX, XLSX with engineering variance formulas,
   EML, VTT, chat JSON, offline self-contained Plotly HTML, MD, CSV, TXT, JSON) & fail-closed parsing
   with located excerpt SHA-256 hashing
6. Strict `ece-contracts-v1.0.0` Draft 2020-12 JSON Schema validation & strict pre-cutoff dossier filtering
7. Corpus-backed `INFO-001 §3` reader-as-of replay, deep anti-leak scan (hidden rationale + canary +
   nested JSON fail-closed at depth > 16), and 6 fail-closed positive-control probes
8. Dual-bucket Cloudflare R2 publication (strictly observable scanned manifests to `pearland-petroleum-corp`;
   hidden evaluation ledger + world snapshot strictly to `pearland-petroleum-hidden` with HTTP 403 credential-boundary proof)
9. Compact, observable-only, digest-verified evidence file at
   `fixtures/golden/ppc018_unstructured_corpus_evidence.json`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import secrets
import shutil
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

from generators.ppc018_corpus_catalog import (
    ECE_LOCATOR_KINDS,
    PPC018_ARTIFACT_FAMILIES,
    build_corpus_catalog,
)
from generators.ppc018_kimi_author import (
    DEFAULT_CACHE_DIR,
    HIDDEN_TRUTH_FORBIDDEN_MARKERS,
    KIMI_MODEL,
    author_all_narratives,
    author_hidden_evaluation_ledger,
)
from generators.ppc018_native_renderers import (
    parse_and_extract_native_artifact,
    render_native_artifact,
)
from generators.ppc018_world_alignment import (
    CORPUS_SEED,
    CORPUS_VERSION,
    REPO_ROOT,
    build_world_alignment_snapshot,
    canonical_json_sha256,
)
from lakehouse.delta.reader_as_of import (
    AccessGrant,
    DeliveryReceipt,
    PublicationRecord,
    ReleaseEvent,
    parse_utc_timestamp,
    select_reader_as_of,
)

ECE_CONTRACTS_DIR = REPO_ROOT / "semantic" / "adapters" / "contracts" / "ece"
EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "ppc018_unstructured_corpus_evidence.json"
GENERATOR_VERSION = "ppc018-unstructured-corpus-v1.1.0"
CONTRACT_PACKAGE_VERSION = "1.0.0"

OBSERVABLE_BUCKET = "pearland-petroleum-corp"
HIDDEN_BUCKET = "pearland-petroleum-hidden"
OBSERVABLE_MANIFEST_PREFIX = "manifests/generation/ppc018/v1.0.0"
HIDDEN_LEDGER_KEY = "evaluation/hidden/scoring_keys/ppc018/v1.0.0/hidden_evaluation_ledger.json"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_ece_validators() -> dict[str, Draft202012Validator]:
    resources: list[tuple[str, Resource]] = []
    schemas: dict[str, dict[str, Any]] = {}
    for name in (
        "artifact-manifest.schema.json",
        "evidence-item.schema.json",
        "decision-dossier.schema.json",
        "dataset-manifest.schema.json",
    ):
        schema = json.loads((ECE_CONTRACTS_DIR / name).read_text(encoding="utf-8"))
        schemas[name] = schema
        res = Resource.from_contents(schema)
        if "$id" in schema:
            resources.append((schema["$id"], res))
        resources.append((name, res))
    registry = Registry().with_resources(resources)
    return {
        name: Draft202012Validator(schema, registry=registry, format_checker=FormatChecker())
        for name, schema in schemas.items()
    }


def _iter_nested_strings(obj: Any, depth: int = 0, max_depth: int = 16, path: str = ""):
    """Walks nested JSON objects/strings fail-closed (emits DECODE_DEPTH_EXCEEDED_UNSCANNED if depth > max_depth)."""
    if depth > max_depth:
        yield path, False, "DECODE_DEPTH_EXCEEDED_UNSCANNED"
        return
    if isinstance(obj, str):
        yield path, False, obj
        s = obj.strip()
        if len(s) >= 2 and s[0] in "{[" and s[-1] in "}]":
            try:
                parsed = json.loads(s)
            except Exception:  # noqa: BLE001
                return
            yield from _iter_nested_strings(parsed, depth + 1, max_depth, path)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            k_str = str(k)
            child_path = f"{path}.{k_str}" if path else k_str
            yield child_path, True, k_str
            yield from _iter_nested_strings(v, depth + 1, max_depth, child_path)
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            yield from _iter_nested_strings(item, depth + 1, max_depth, f"{path}[{idx}]")


def _format_number_variants(val: float, *, strict_forbidden: bool = False) -> set[str]:
    variants: set[str] = set()
    f = float(val)
    if f.is_integer():
        iv = int(f)
        variants.add(str(iv))
        variants.add(f"{iv:,}")
        variants.add(f"{f:.1f}")
        variants.add(f"{f:,.1f}")
        variants.add(f"{f:.2f}")
        variants.add(f"{f:,.2f}")
    else:
        dps = (4, 6) if (strict_forbidden and abs(f) < 1.0) else (1, 2, 3, 4, 6)
        for dp in dps:
            s = f"{f:.{dp}f}"
            if f != 0.0 and float(s) == 0.0:
                continue
            variants.add(s)
            trimmed = s.rstrip("0").rstrip(".")
            if trimmed and (f == 0.0 or float(trimmed) != 0.0):
                variants.add(trimmed)
            if abs(f) >= 1000:
                sc = f"{f:,.{dp}f}"
                variants.add(sc)
                sc_trim = sc.rstrip("0").rstrip(".")
                if sc_trim:
                    variants.add(sc_trim)
        variants.add(f"{f:g}")
    return {v for v in variants if v}


def _extract_required_world_anchors(doc: dict[str, Any]) -> list[tuple[str, set[str]]]:
    anchors: list[tuple[str, set[str]]] = [
        ("artifact_id", {doc["artifact_id"]}),
        ("as_of_date", {doc["timestamps"]["authored_at"][:10]}),
    ]
    trows = doc["knowledge_state"]["table_rows"]
    added_nums = 0
    for row in trows[:4]:
        for k, v in row.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool) and abs(float(v)) >= 1.0:
                anchors.append((f"table.{k}", _format_number_variants(float(v))))
                added_nums += 1
                if added_nums >= 3:
                    break
        if added_nums >= 3:
            break
    return anchors


def _extract_allowed_fact_values(doc: dict[str, Any]) -> dict[float, set[str]]:
    """Groups formatted multi-char numeric tokens by canonical float value from structured_facts and table_rows."""
    by_value: dict[float, set[str]] = {}

    def _walk(obj: Any) -> None:
        if isinstance(obj, bool):
            return
        if isinstance(obj, (int, float)):
            val = float(obj)
            variants = {v for v in _format_number_variants(val) if len(v) >= 3}
            if variants:
                by_value.setdefault(val, set()).update(variants)
        elif isinstance(obj, dict):
            for v in obj.values():
                _walk(v)
        elif isinstance(obj, list):
            for item in obj:
                _walk(item)

    _walk(doc["knowledge_state"]["structured_facts"])
    _walk(doc["knowledge_state"]["table_rows"])
    return by_value


def check_artifact_world_alignment(
    doc: dict[str, Any],
    parsed: dict[str, Any],
    narrative: dict[str, Any] | None = None,
) -> list[str]:
    """Checks world-model numeric anchors, narrative grounding, and post-cutoff non-leakage on parsed binary text."""
    errors: list[str] = []
    if not parsed.get("ok"):
        return [f"roundtrip_parse_failed: {parsed.get('error')}"]

    text = parsed["extracted_text"]
    low = text.lower()

    # 1. Required world-model & structured-data anchors on rendered binary
    for label, variants in _extract_required_world_anchors(doc):
        if not any(v in text for v in variants):
            errors.append(f"missing_world_anchor:{label} (expected one of {sorted(variants)[:4]})")

    # 2. Narrative content grounding check: prose must cite at least 2 distinct numeric values
    # as written in the prose (preventing both "36000" + "36,000" and rounded-token overlap like
    # "5.3" matching 5.3 and 5.35, and rejecting partial-number / sign-flipped substrings).
    if narrative is not None:
        narr_blob = " ".join(
            [str(narrative.get("summary", ""))]
            + [str(p) for p in (narrative.get("body_paragraphs") or [])]
            + [str(b) for b in (narrative.get("bullet_points") or [])]
        )
        allowed_values = _extract_allowed_fact_values(doc)
        matched_prose_values: set[float] = set()
        matched_fact_values: set[float] = set()
        for val, variants in allowed_values.items():
            for tok in variants:
                pat = rf"(?<![0-9.])(?<!\d,)(?<!(?<![0-9])-){re.escape(tok)}(?![0-9]|[.,][0-9])"
                if re.search(pat, narr_blob):
                    matched_fact_values.add(val)
                    matched_prose_values.add(float(tok.replace(",", "")))
        distinct_grounded = min(len(matched_prose_values), len(matched_fact_values))
        min_required = 1 if len(allowed_values) < 2 else 2
        if distinct_grounded < min_required:
            errors.append(
                f"narrative_ungrounded: prose cites only {distinct_grounded} distinct fact value(s) (required >={min_required})"
            )

    # 3. Strict per-document cutoff non-leakage on extracted binary text
    guards = doc.get("validation_guards") or {}
    for tok in guards.get("forbidden_future_tokens") or []:
        if tok and tok.lower() in low:
            errors.append(f"post_cutoff_token_leak:{tok}")

    for num in guards.get("forbidden_future_numbers") or []:
        for cand in _format_number_variants(float(num), strict_forbidden=True):
            if re.search(rf"(?<![0-9.]){re.escape(cand)}(?![0-9])", text):
                errors.append(f"post_cutoff_number_leak:{cand}")
                break

    return errors


def verify_observable_dossiers_cutoff_compliance(
    observable_dossiers: list[dict[str, Any]],
    docs_by_id: dict[str, dict[str, Any]],
) -> list[str]:
    """Fail-closed check guaranteeing ZERO observable_as_of dossier citations post-date cutoff_at."""
    errors: list[str] = []
    for dos in observable_dossiers:
        if dos.get("dossier_visibility") != "observable_as_of":
            errors.append(f"{dos.get('dossier_id')}: unexpected visibility {dos.get('dossier_visibility')}")
            continue
        cutoff_dt = parse_utc_timestamp(dos["cutoff_at"])
        for clm in dos.get("claims") or []:
            ev_ids = clm.get("supporting_evidence_ids") or []
            if not ev_ids:
                errors.append(f"{dos['dossier_id']}: empty supporting_evidence_ids")
            for ev_id in ev_ids:
                aid = ev_id[3:] if ev_id.startswith("EV-") else ev_id
                doc = docs_by_id.get(aid)
                if doc is None:
                    errors.append(f"{dos['dossier_id']}: unknown evidence artifact {ev_id}")
                    continue
                pub_dt = parse_utc_timestamp(doc["timestamps"]["published_at"])
                deliv_dt = parse_utc_timestamp(doc["timestamps"]["delivered_at"])
                if pub_dt > cutoff_dt or deliv_dt > cutoff_dt:
                    errors.append(
                        f"{dos['dossier_id']}: post-cutoff citation {ev_id} "
                        f"(pub={doc['timestamps']['published_at']}, deliv={doc['timestamps']['delivered_at']} > cutoff={dos['cutoff_at']})"
                    )
    return errors


def verify_hidden_ledger_artifact_references(
    hidden_ledger: dict[str, Any],
    valid_artifact_ids: set[str],
) -> list[str]:
    """Fail-closed check guaranteeing every hidden contradiction and Q&A references real catalog artifact IDs."""
    errors: list[str] = []
    contradictions = hidden_ledger.get("contradictions_hidden")
    if not isinstance(contradictions, list) or not contradictions:
        errors.append("missing_or_empty_contradictions_hidden")
    else:
        for item in contradictions:
            cid = item.get("contradiction_id", "<unknown>") if isinstance(item, dict) else "<malformed>"
            aids = item.get("artifact_ids") if isinstance(item, dict) else None
            if not isinstance(aids, list) or not aids:
                errors.append(f"contradiction:{cid}:empty_artifact_ids")
                continue
            for aid in aids:
                if not isinstance(aid, str) or aid not in valid_artifact_ids:
                    errors.append(f"contradiction:{cid}:unknown_artifact_id:{aid}")

    questions = hidden_ledger.get("golden_evaluation_questions")
    if not isinstance(questions, list) or not questions:
        errors.append("missing_or_empty_golden_evaluation_questions")
    else:
        for item in questions:
            qid = item.get("question_id", "<unknown>") if isinstance(item, dict) else "<malformed>"
            aids = item.get("expected_evidence_artifacts") if isinstance(item, dict) else None
            if not isinstance(aids, list) or not aids:
                errors.append(f"question:{qid}:empty_expected_evidence_artifacts")
                continue
            for aid in aids:
                if not isinstance(aid, str) or aid not in valid_artifact_ids:
                    errors.append(f"question:{qid}:unknown_artifact_id:{aid}")

    return errors


def _extract_hidden_ledger_fingerprints(hidden_ledger: dict[str, Any]) -> list[str]:
    """Extracts verbatim hidden-truth rationale/answer phrases (>= 32 chars) to detect content leaks."""
    phrases: list[str] = []
    for d in hidden_ledger.get("decisions_hidden") or []:
        for k in ("canonical_rationale", "actual_outcome_summary"):
            s = str(d.get(k, "")).strip()
            if len(s) >= 32:
                phrases.append(s.lower())
    for c in hidden_ledger.get("contradictions_hidden") or []:
        for k in ("summary", "true_resolution"):
            s = str(c.get(k, "")).strip()
            if len(s) >= 32:
                phrases.append(s.lower())
    for q in hidden_ledger.get("golden_evaluation_questions") or []:
        s = str(q.get("expected_answer_summary", "")).strip()
        if len(s) >= 32:
            phrases.append(s.lower())
    return phrases


def scan_observable_for_leaks(
    *,
    rendered_records: list[dict[str, Any]],
    observable_manifests: dict[str, Any],
    salted_canary: str,
    hidden_fingerprints: list[str] | None = None,
) -> list[str]:
    """Scans all observable rendered binaries, extracted text, and manifests for canary, markers, and hidden content."""
    findings: list[str] = []
    forbidden_substrings = [salted_canary.lower()] + [m.lower() for m in HIDDEN_TRUTH_FORBIDDEN_MARKERS]
    fp_list = list(hidden_fingerprints or [])
    path_re = re.compile(r"/Users/[A-Za-z0-9._-]+/")
    secret_re = re.compile(r"(?:SECRET_ACCESS_KEY|dapi[0-9a-f]{16,})")

    def _scan_text(scope: str, text: str) -> None:
        if text == "DECODE_DEPTH_EXCEEDED_UNSCANNED":
            findings.append(f"{scope}:decode_depth_exceeded_unscanned")
            return
        low = text.lower()
        low_ws = " ".join(low.split())
        for sub in forbidden_substrings:
            if sub in low or sub in low_ws:
                findings.append(f"{scope}:forbidden_marker:{sub[:28]}")
        for fp in fp_list:
            fp_ws = " ".join(fp.split())
            if fp_ws in low_ws:
                findings.append(f"{scope}:hidden_content_verbatim_leak:{fp_ws[:28]}")
        if path_re.search(text):
            findings.append(f"{scope}:local_home_path_leak")
        if secret_re.search(text):
            findings.append(f"{scope}:credential_pattern_leak")

    for rec in rendered_records:
        aid = rec["artifact_id"]
        _scan_text(f"artifact:{aid}:extracted", rec["parsed"]["extracted_text"])
        raw_bytes = rec["raw_bytes"]
        if salted_canary.encode("utf-8") in raw_bytes:
            findings.append(f"artifact:{aid}:raw_bytes_canary_leak")
        if rec["file_format"] in ("json", "chat_json"):
            try:
                parsed_json = json.loads(raw_bytes.decode("utf-8"))
                for _, _, s in _iter_nested_strings(parsed_json):
                    _scan_text(f"artifact:{aid}:json_nested", s)
            except Exception as exc:  # noqa: BLE001
                findings.append(f"artifact:{aid}:malformed_json:{exc}")

    schema_allowed_manifest_keys = {"hidden_truth_isolation", "hidden_truth_excluded"}
    for name, payload in observable_manifests.items():
        for field_path, is_key, s in _iter_nested_strings(payload):
            if is_key and s in schema_allowed_manifest_keys:
                continue
            if not is_key and name == "dataset_manifest" and field_path == "hidden_truth_isolation.hidden_location":
                if salted_canary.lower() in s.lower():
                    findings.append(f"manifest:{name}:hidden_location_canary_leak")
                if path_re.search(s):
                    findings.append(f"manifest:{name}:hidden_location_home_path_leak")
                if secret_re.search(s):
                    findings.append(f"manifest:{name}:hidden_location_secret_leak")
                continue
            _scan_text(f"manifest:{name}:{field_path}", s)

    return findings


def build_publication_availability_index(docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Builds the observable publication & delivery-receipt index directly from the corpus artifacts."""
    entries: list[dict[str, Any]] = []
    for d in docs:
        entries.append(
            {
                "artifact_id": d["artifact_id"],
                "scenario_id": d["scenario_id"],
                "channel": d["channel"],
                "allowed_roles": list(d["allowed_roles"]),
                "value_provenance_classes": list(d.get("value_provenance_classes") or ["SYNTHETIC", "DERIVED"]),
                "timestamps": dict(d["timestamps"]),
                "publication_binding": d.get("publication_binding"),
            }
        )
    return entries


def verify_info001_reader_as_of_replay(
    availability_index: list[dict[str, Any]],
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    """Replays INFO-001 §3 select_reader_as_of directly over the generated corpus artifacts."""
    grants = [
        AccessGrant(role="Planner", channel="portal", purpose="operations", valid_from_utc="2017-01-01T00:00:00Z", recorded_at_utc="2017-01-01T00:00:00Z"),
        AccessGrant(role="Risk Analyst", channel="portal", purpose="operations", valid_from_utc="2017-01-01T00:00:00Z", recorded_at_utc="2017-01-01T00:00:00Z"),
    ]
    pubs: list[PublicationRecord] = []
    release_events: list[ReleaseEvent] = []
    receipts: list[DeliveryReceipt] = []

    for entry in availability_index:
        bind = entry.get("publication_binding")
        if not bind:
            continue
        ts = entry["timestamps"]
        pub_rec = PublicationRecord(
            publication_id=bind["publication_id"],
            subject_key=bind["subject_key"],
            branch_id=bind["branch_id"],
            release_id=bind["release_id"],
            supersession_ordinal=int(bind["supersession_ordinal"]),
            effective_at_utc=ts["effective_from"],
            recorded_at_utc=ts["recorded_at"],
            published_at_utc=ts["published_at"],
            allowed_roles=tuple(entry["allowed_roles"]),
            supersedes_publication_id=bind.get("supersedes_publication_id"),
            payload=bind["payload"],
        )
        pubs.append(pub_rec)
        release_events.append(
            ReleaseEvent(
                release_id=bind["release_id"],
                status="PUBLISHED",
                published_at_utc=ts["published_at"],
                delivered_at_utc=ts["delivered_at"],
                authorized_at_utc=ts["published_at"],
            )
        )
        for role in entry["allowed_roles"]:
            receipts.append(
                DeliveryReceipt(
                    publication_id=bind["publication_id"],
                    recipient_role=role,
                    channel=entry["channel"],
                    delivered_at_utc=ts["delivered_at"],
                )
            )

    r_0925 = select_reader_as_of(subject_key="SITE-REF-A/TK-101H/LOT-44/quality_status", branch_id="scn-b-s2", reader_role="Planner", reader_cutoff_utc="2026-06-15T09:25:00Z", publications=pubs, release_events=release_events, receipts=receipts, grants=grants)
    r_1000_p = select_reader_as_of(subject_key="SITE-REF-A/TK-101H/LOT-44/quality_status", branch_id="scn-b-s2", reader_role="Planner", reader_cutoff_utc="2026-06-15T10:00:00Z", publications=pubs, release_events=release_events, receipts=receipts, grants=grants)
    r_1000_k = select_reader_as_of(subject_key="SITE-REF-A/TK-101H/LOT-44/inventory_days_of_cover", branch_id="scn-b-s2", reader_role="Planner", reader_cutoff_utc="2026-06-15T10:00:00Z", publications=pubs, release_events=release_events, receipts=receipts, grants=grants)
    r_1315_p = select_reader_as_of(subject_key="SITE-REF-A/TK-101H/LOT-44/quality_status", branch_id="scn-b-s2", reader_role="Planner", reader_cutoff_utc="2026-06-15T13:15:00Z", publications=pubs, release_events=release_events, receipts=receipts, grants=grants)
    r_1315_k = select_reader_as_of(subject_key="SITE-REF-A/TK-101H/LOT-44/inventory_days_of_cover", branch_id="scn-b-s2", reader_role="Planner", reader_cutoff_utc="2026-06-15T13:15:00Z", publications=pubs, release_events=release_events, receipts=receipts, grants=grants)
    r_unauth = select_reader_as_of(subject_key="SITE-REF-A/TK-101H/LOT-44/quality_status", branch_id="scn-b-s2", reader_role="ExternalGuest", reader_cutoff_utc="2026-06-15T13:15:00Z", publications=pubs, release_events=release_events, receipts=receipts, grants=grants)
    r_c24 = select_reader_as_of(subject_key="SITE-REF-A/harvey/unplanned_capacity_loss", branch_id="scn-c-harvey", reader_role="Risk Analyst", reader_cutoff_utc="2017-08-24T12:00:00Z", publications=pubs, release_events=release_events, receipts=receipts, grants=grants)
    r_c26 = select_reader_as_of(subject_key="SITE-REF-A/harvey/unplanned_capacity_loss", branch_id="scn-c-harvey", reader_role="Risk Analyst", reader_cutoff_utc="2017-08-26T12:00:00Z", publications=pubs, release_events=release_events, receipts=receipts, grants=grants)
    r_c31 = select_reader_as_of(subject_key="SITE-REF-A/harvey/unplanned_capacity_loss", branch_id="scn-c-harvey", reader_role="Risk Analyst", reader_cutoff_utc="2017-08-31T12:00:00Z", publications=pubs, release_events=release_events, receipts=receipts, grants=grants)

    checks: dict[str, bool] = {}
    has_scnb = any(p.branch_id == "scn-b-s2" for p in pubs)
    has_scnc = any(p.branch_id == "scn-c-harvey" for p in pubs)
    if has_scnb:
        checks.update(
            {
                "scnb_0925_unresolved_before_0930_delivery": r_0925["status"] == "UNRESOLVED" and r_0925["payload"] is None,
                "scnb_1000_assay_s2_p1": r_1000_p["status"] == "RESOLVED" and r_1000_p["publication_id"] == "S2-P1",
                "scnb_1000_kpi_s2_l1_zero_cover": r_1000_k["status"] == "RESOLVED" and r_1000_k["publication_id"] == "S2-L1" and r_1000_k["payload"]["inventory_days_of_cover"] == 0.0,
                "scnb_1315_assay_s2_p2": r_1315_p["status"] == "RESOLVED" and r_1315_p["publication_id"] == "S2-P2",
                "scnb_1315_kpi_s2_l2_restated": r_1315_k["status"] == "RESOLVED" and r_1315_k["publication_id"] == "S2-L2" and r_1315_k["payload"]["inventory_days_of_cover"] == snapshot["scenario_b"]["post_1315_idc_days"],
                "scnb_unauthorized_role_unresolved": r_unauth["status"] == "UNRESOLVED" and r_unauth["payload"] is None,
            }
        )
    if has_scnc:
        checks.update(
            {
                "scnc_20170824_zero_loss": r_c24["status"] == "RESOLVED" and r_c24["payload"]["unplanned_capacity_loss_bpd"] == 0.0,
                "scnc_20170826_median_66600": r_c26["status"] == "RESOLVED" and r_c26["payload"]["unplanned_capacity_loss_bpd"] == 66600.0,
                "scnc_20170831_severe_75000": r_c31["status"] == "RESOLVED" and r_c31["payload"]["unplanned_capacity_loss_bpd"] == 75000.0,
            }
        )
    if not checks:
        raise RuntimeError("INFO-001 §3 replay found zero corpus publication bindings")
    if not all(checks.values()):
        raise RuntimeError(f"INFO-001 §3 corpus replay check failed: {checks}")
    return {"passed": True, "corpus_publications_replayed": len(pubs), "checks": checks}


def run_positive_control_probes(
    *,
    sample_docs: list[dict[str, Any]],
    observable_dossiers: list[dict[str, Any]],
    docs_by_id: dict[str, dict[str, Any]],
    alignment_digest: str,
    salted_canary: str,
    hidden_fingerprints: list[str],
) -> dict[str, Any]:
    """Proves fail-closed detection on 6 planted-defect probes (strictly in memory)."""
    # Probe 1: Planted pre-render salted canary inside rendered DOCX
    docx_doc = next((d for d in sample_docs if d["file_format"] == "docx"), sample_docs[0])
    bad_narr = {
        "summary": f"Planted leak probe {salted_canary} inside DOCX summary.",
        "body_paragraphs": ["Body one.", "Body two."],
        "bullet_points": ["Bullet one.", "Bullet two."],
        "dialogue_or_thread": [],
        "open_questions_or_uncertainties": ["Pending check."],
    }
    bad_docx_bytes = render_native_artifact(docx_doc, bad_narr, alignment_digest)
    bad_docx_parsed = parse_and_extract_native_artifact(docx_doc["file_format"], bad_docx_bytes, doc=docx_doc)
    probe1 = scan_observable_for_leaks(
        rendered_records=[{"artifact_id": docx_doc["artifact_id"], "file_format": docx_doc["file_format"], "raw_bytes": bad_docx_bytes, "parsed": bad_docx_parsed}],
        observable_manifests={},
        salted_canary=salted_canary,
        hidden_fingerprints=hidden_fingerprints,
    )

    # Probe 2: Planted verbatim hidden rationale inside rendered PDF
    pdf_doc = next((d for d in sample_docs if d["file_format"] == "pdf"), sample_docs[0])
    sample_fp = hidden_fingerprints[0] if hidden_fingerprints else "ephemeral ci rationale for dec-ppc-m01: planted verbatim leak"
    bad_pdf_narr = {
        "summary": f"Verbatim leak check: {sample_fp}",
        "body_paragraphs": ["Body one.", "Body two."],
        "bullet_points": ["Bullet one.", "Bullet two."],
        "dialogue_or_thread": [],
        "open_questions_or_uncertainties": ["Pending check."],
    }
    bad_pdf_bytes = render_native_artifact(pdf_doc, bad_pdf_narr, alignment_digest)
    bad_pdf_parsed = parse_and_extract_native_artifact(pdf_doc["file_format"], bad_pdf_bytes, doc=pdf_doc)
    probe2 = scan_observable_for_leaks(
        rendered_records=[{"artifact_id": pdf_doc["artifact_id"], "file_format": pdf_doc["file_format"], "raw_bytes": bad_pdf_bytes, "parsed": bad_pdf_parsed}],
        observable_manifests={},
        salted_canary=salted_canary,
        hidden_fingerprints=[sample_fp],
    )

    # Probe 3: Deeply nested JSON marker at depth 6 inside observable manifest
    deep_manifest = {"l1": {"l2": {"l3": {"l4": {"l5": {"l6": {"supporting_evidence_ids": [f"EV-{salted_canary}"]}}}}}}}
    probe3 = scan_observable_for_leaks(
        rendered_records=[],
        observable_manifests={"deep_probe": deep_manifest},
        salted_canary=salted_canary,
        hidden_fingerprints=[],
    )

    # Probe 4: Planted post-cutoff token on a cutoff-bounded doc
    bounded_doc = next((d for d in sample_docs if (d.get("validation_guards") or {}).get("forbidden_future_tokens")), None)
    if bounded_doc is None:
        raise RuntimeError("Positive-control probe requires at least one cutoff-bounded document")
    tok = bounded_doc["validation_guards"]["forbidden_future_tokens"][0]
    leak_narr = {
        "summary": f"Planted post-cutoff token {tok} inside pre-cutoff artifact {bounded_doc['artifact_id']}.",
        "body_paragraphs": ["Body one.", "Body two."],
        "bullet_points": ["Bullet one.", "Bullet two."],
        "dialogue_or_thread": [
            {"speaker_role": bounded_doc["author_role"], "speaker_name": bounded_doc["author_name"], "offset_min": 0, "text": f"Leaking {tok}."},
            {"speaker_role": "Supply Planner", "speaker_name": "Marcus Vance", "offset_min": 2, "text": "Ack."},
        ],
        "open_questions_or_uncertainties": ["None."],
    }
    leak_bytes = render_native_artifact(bounded_doc, leak_narr, alignment_digest)
    leak_parsed = parse_and_extract_native_artifact(bounded_doc["file_format"], leak_bytes, doc=bounded_doc)
    probe4 = check_artifact_world_alignment(bounded_doc, leak_parsed)

    # Probe 5: Planted post-cutoff evidence reference in an observable_as_of dossier
    later_doc = max(sample_docs, key=lambda x: x["timestamps"]["published_at"])
    early_dos = min(observable_dossiers, key=lambda x: x["cutoff_at"])
    tampered_dos = json.loads(json.dumps(early_dos))
    tampered_dos["cutoff_at"] = "2010-01-01T00:00:00Z"
    tampered_dos["claims"][0]["supporting_evidence_ids"] = [f"EV-{later_doc['artifact_id']}"]
    probe5 = verify_observable_dossiers_cutoff_compliance([tampered_dos], docs_by_id)

    # Probe 6: Corrupted XLSX binary fails closed
    probe6 = parse_and_extract_native_artifact("xlsx", b"PK\x03\x04corrupted_xlsx_bytes")

    results = {
        "planted_canary_in_docx_caught": len(probe1) >= 1,
        "planted_hidden_rationale_in_pdf_caught": any("hidden_content_verbatim_leak" in f for f in probe2),
        "planted_depth6_nested_manifest_leak_caught": len(probe3) >= 1,
        "planted_post_cutoff_token_caught": any("post_cutoff_token_leak" in e for e in probe4),
        "planted_post_cutoff_dossier_citation_caught": len(probe5) >= 1,
        "corrupted_xlsx_fail_closed": not probe6["ok"],
    }
    if not all(results.values()):
        raise RuntimeError(f"Positive-control probe failed: {results}")
    return {"passed": True, "probes": results}


def build_and_validate_ppc018_corpus(
    *,
    author_mode: str = "kimi_3_1_pro",
    model: str = KIMI_MODEL,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    output_dir: Path | None = None,
    subset_docs: list[dict[str, Any]] | None = None,
    max_workers: int = 12,
    chunk_size: int = 3,
    progress_cb: Any = None,
) -> dict[str, Any]:
    """Builds, renders, round-trip parses, and validates the entire PPC-018 corpus fail-closed."""
    # 1. Generate salted hidden canary BEFORE any authoring or rendering!
    salted_canary = f"PPC018-CANARY-{secrets.token_hex(32)}"

    snapshot = build_world_alignment_snapshot()
    built_catalog = build_corpus_catalog(snapshot)
    obs_catalog = built_catalog["observable_catalog"]
    alignment_digest = snapshot["alignment_digest_sha256"]

    docs = subset_docs if subset_docs is not None else obs_catalog["documents"]
    docs_by_id = {d["artifact_id"]: d for d in docs}

    # 2. Author strictly observable narratives (cutoff-isolated, never shown forbidden tokens)
    authored = author_all_narratives(
        docs,
        author_mode=author_mode,
        model=model,
        cache_dir=cache_dir,
        max_workers=max_workers,
        chunk_size=chunk_size,
        progress_cb=progress_cb,
    )
    narratives = authored["narratives"]

    # 3. Author hidden evaluation ledger strictly at runtime (never in Git!)
    all_catalog_ids = {d["artifact_id"] for d in obs_catalog["documents"]}
    hidden_core = author_hidden_evaluation_ledger(
        snapshot=snapshot,
        decisions_observable=obs_catalog["decisions_observable"],
        author_mode=author_mode,
        model=model,
        valid_artifact_ids=all_catalog_ids,
    )
    hidden_ref_errors = verify_hidden_ledger_artifact_references(hidden_core, all_catalog_ids)
    if hidden_ref_errors:
        raise RuntimeError(f"Hidden ledger artifact reference check failed: {hidden_ref_errors[:10]}")

    validators = _load_ece_validators()
    artifact_manifests: list[dict[str, Any]] = []
    evidence_items: list[dict[str, Any]] = []
    rendered_records: list[dict[str, Any]] = []
    alignment_failures: list[str] = []
    parse_failures: list[str] = []
    xlsx_total_formulas = 0
    xlsx_variance_formulas = 0
    total_bytes = 0

    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)

    for doc in docs:
        aid = doc["artifact_id"]
        narr = narratives[aid]
        raw_bytes = render_native_artifact(doc, narr, alignment_digest)
        sha256_hex = hashlib.sha256(raw_bytes).hexdigest()
        total_bytes += len(raw_bytes)

        if output_dir is not None:
            out_path = output_dir / doc["relative_path"]
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(raw_bytes)

        parsed = parse_and_extract_native_artifact(doc["file_format"], raw_bytes, doc=doc)
        if not parsed["ok"]:
            parse_failures.append(f"{aid}: {parsed['error']}")
        if doc["file_format"] == "xlsx":
            xlsx_total_formulas += int(parsed.get("stats", {}).get("formula_count", 0))
            xlsx_variance_formulas += int(parsed.get("stats", {}).get("variance_formula_count", 0))

        align_errs = check_artifact_world_alignment(doc, parsed, narrative=narr)
        if align_errs:
            alignment_failures.extend(f"{aid}: {e}" for e in align_errs)

        prov = {
            "scenario_id": doc["scenario_id"],
            "seed": CORPUS_SEED,
            "generator_version": GENERATOR_VERSION,
            "release_version": CORPUS_VERSION,
        }
        am = {
            "schema_version": "1.0.0",
            "artifact_id": aid,
            "artifact_type": doc["artifact_type"],
            "media_type": doc["media_type"],
            "uri": doc["r2_uri"],
            "sha256": sha256_hex,
            "byte_size": len(raw_bytes),
            "source_classification": "synthetic",
            "access_tier": "observable",
            "created_at": doc["timestamps"]["authored_at"],
            "synthetic_provenance": prov,
        }
        validators["artifact-manifest.schema.json"].validate(am)
        artifact_manifests.append(am)

        # Do not pre-label observable evidence items as 'contradiction' — ECE discovers contradictions independently
        epistemic = "unknown" if ("unknown" in doc["title"].lower() or "triage" in doc["title"].lower()) else "direct_evidence"
        ei = {
            "schema_version": "1.0.0",
            "evidence_id": f"EV-{aid}",
            "artifact_id": aid,
            "source_classification": "synthetic",
            "epistemic_status": epistemic,
            "source_system": f"ppc_{doc['artifact_family'].lower().replace('/', '_').replace(' ', '_')}",
            "locator": {
                "locator_kind": doc["locator_kind"],
                "reference": parsed["locator_value"] or "section:1",
                "excerpt_sha256": parsed["excerpt_sha256"] or hashlib.sha256(b"empty").hexdigest(),
            },
            "claim_text": narr["summary"][:500],
            "entity_refs": doc["entity_refs"],
            "timestamps": {
                "authored_at": doc["timestamps"]["authored_at"],
                "effective_from": doc["timestamps"]["effective_from"],
                "effective_to": None,
                "recorded_at": doc["timestamps"]["recorded_at"],
                "ingested_at": doc["timestamps"]["ingested_at"],
                "published_at": doc["timestamps"]["published_at"],
            },
            "synthetic_provenance": prov,
        }
        validators["evidence-item.schema.json"].validate(ei)
        evidence_items.append(ei)

        rendered_records.append(
            {
                "artifact_id": aid,
                "file_format": doc["file_format"],
                "media_type": doc["media_type"],
                "relative_path": doc["relative_path"],
                "sha256": sha256_hex,
                "byte_size": len(raw_bytes),
                "raw_bytes": raw_bytes,
                "parsed": parsed,
            }
        )

    if parse_failures:
        raise RuntimeError(f"Round-trip parse failures: {parse_failures[:10]}")
    if alignment_failures:
        raise RuntimeError(f"World-model/cutoff alignment failures: {alignment_failures[:10]}")

    # 4. Build DecisionDossiers: observable_as_of STRICTLY filtered to published_at & delivered_at <= cutoff_at!
    docs_by_decision: dict[str, list[dict[str, Any]]] = {}
    for d in docs:
        for did in d["decision_ids"]:
            docs_by_decision.setdefault(did, []).append(d)

    hidden_by_dec = {h["decision_id"]: h for h in hidden_core["decisions_hidden"]}
    observable_dossiers: list[dict[str, Any]] = []
    hidden_canonical_dossiers: list[dict[str, Any]] = []

    for dec in obs_catalog["decisions_observable"]:
        did = dec["decision_id"]
        linked_docs = docs_by_decision.get(did) or []
        if not linked_docs:
            continue
        cutoff_dt = parse_utc_timestamp(dec["decision_time_utc"])
        pre_cutoff_ev = [
            f"EV-{d['artifact_id']}"
            for d in sorted(linked_docs, key=lambda x: x["timestamps"]["delivered_at"])
            if parse_utc_timestamp(d["timestamps"]["published_at"]) <= cutoff_dt
            and parse_utc_timestamp(d["timestamps"]["delivered_at"]) <= cutoff_dt
        ]
        if not pre_cutoff_ev:
            if subset_docs is not None:
                continue
            raise RuntimeError(f"Decision {did} ({dec['decision_time_utc']}) has zero pre-cutoff supporting evidence")
        all_ev = [f"EV-{d['artifact_id']}" for d in sorted(linked_docs, key=lambda x: x["timestamps"]["delivered_at"])]

        opts = [
            {
                "option_id": f"{did}-OPT-{idx}",
                "summary": opt_text,
                "selected": opt_text == dec["selected_option"],
                "rejection_reason": None if opt_text == dec["selected_option"] else "Not selected under as-of operating constraints",
            }
            for idx, opt_text in enumerate(dec["options"], start=1)
        ]
        prov = {
            "scenario_id": dec["scenario_id"],
            "seed": CORPUS_SEED,
            "generator_version": GENERATOR_VERSION,
            "release_version": CORPUS_VERSION,
        }
        obs_dos = {
            "schema_version": "1.0.0",
            "dossier_id": f"DOS-OBS-{did}",
            "decision_id": did,
            "dossier_visibility": "observable_as_of",
            "title": dec["title"],
            "role_scope": ", ".join(dec["decision_owner_roles"]),
            "cutoff_at": dec["decision_time_utc"],
            "source_classification": "synthetic",
            "hidden_truth_excluded": True,
            "claims": [
                {
                    "claim_id": f"CLM-{did}-01",
                    "statement": f"As of {dec['decision_time_utc']}, selected option: {dec['selected_option']}.",
                    "epistemic_status": "direct_evidence",
                    "supporting_evidence_ids": pre_cutoff_ev,
                    "contradicting_evidence_ids": [],
                }
            ],
            "options_considered": opts,
            "constraints": [dec["authority_basis"], f"Affected entities: {', '.join(dec['affected_entities'])}"],
            "unknowns": [f"Post-cutoff outcome after {dec['decision_time_utc']} is unknown as of decision time."],
            "outcome_summary": None,
            "synthetic_provenance": prov,
        }
        validators["decision-dossier.schema.json"].validate(obs_dos)
        observable_dossiers.append(obs_dos)

        hdec = hidden_by_dec[did]
        hid_dos = {
            **obs_dos,
            "dossier_id": f"DOS-HID-{did}",
            "dossier_visibility": "hidden_canonical",
            "source_classification": "hidden",
            "hidden_truth_excluded": False,
            "claims": [
                {
                    "claim_id": f"CLM-HID-{did}-01",
                    "statement": hdec["canonical_rationale"],
                    "epistemic_status": "direct_evidence",
                    "supporting_evidence_ids": all_ev,
                    "contradicting_evidence_ids": [],
                }
            ],
            "outcome_summary": hdec["actual_outcome_summary"],
        }
        validators["decision-dossier.schema.json"].validate(hid_dos)
        hidden_canonical_dossiers.append(hid_dos)

    dossier_cutoff_errors = verify_observable_dossiers_cutoff_compliance(observable_dossiers, docs_by_id)
    if dossier_cutoff_errors:
        raise RuntimeError(f"Observable dossier cutoff compliance failed: {dossier_cutoff_errors[:10]}")

    full_hidden_ledger = {
        "schema_version": "1.0.0",
        "corpus_version": CORPUS_VERSION,
        "seed": CORPUS_SEED,
        "access_tier": "restricted_hidden",
        "source_classification": "hidden",
        "decisions_hidden": hidden_core["decisions_hidden"],
        "contradictions_hidden": hidden_core["contradictions_hidden"],
        "golden_evaluation_questions": hidden_core["golden_evaluation_questions"],
        "hidden_canonical_dossiers": hidden_canonical_dossiers,
        "world_alignment_snapshot": snapshot,
        "salted_isolation_canary": salted_canary,
        "generated_at": _utc_now_iso(),
    }
    hidden_fingerprints = _extract_hidden_ledger_fingerprints(full_hidden_ledger)
    availability_index = build_publication_availability_index(docs)
    narratives_provenance_doc = {
        "schema_version": "1.0.0",
        "author_mode": authored["author_mode"],
        "author_model": authored["author_model"],
        "narratives_digest_sha256": authored["narratives_digest_sha256"],
        "entries": authored["narrative_provenance"],
    }

    # 5. Scan ALL observable binaries + manifests BEFORE certifying hidden_truth_isolation in DatasetManifest!
    pre_manifest_bundle = {
        "artifact_manifests": artifact_manifests,
        "evidence_items": evidence_items,
        "observable_decision_dossiers": observable_dossiers,
        "publication_availability_index": availability_index,
        "narratives_provenance": narratives_provenance_doc,
    }
    leak_findings = scan_observable_for_leaks(
        rendered_records=rendered_records,
        observable_manifests=pre_manifest_bundle,
        salted_canary=salted_canary,
        hidden_fingerprints=hidden_fingerprints,
    )
    leak_scan_passed = len(leak_findings) == 0
    if not leak_scan_passed:
        raise RuntimeError(f"Observable leak scan failed ({len(leak_findings)} findings): {leak_findings[:10]}")

    dataset_manifest = {
        "schema_version": "1.0.0",
        "dataset_id": "ppc018-refinery-a-12m-unstructured-corpus",
        "release_version": CORPUS_VERSION,
        "contract_package_version": CONTRACT_PACKAGE_VERSION,
        "scenario_id": "PPC-018-12M-FULL",
        "generated_at": _utc_now_iso(),
        "reproducibility": {
            "seed": CORPUS_SEED,
            "generator_version": GENERATOR_VERSION,
            "config_sha256": alignment_digest,
        },
        "hidden_truth_isolation": {
            "isolated": True,
            "hidden_location": f"r2://{HIDDEN_BUCKET}/{HIDDEN_LEDGER_KEY}",
            "observable_leak_scan_passed": leak_scan_passed,
            "scan_findings_count": len(leak_findings),
        },
        "artifacts": artifact_manifests,
    }
    validators["dataset-manifest.schema.json"].validate(dataset_manifest)
    dm_findings = scan_observable_for_leaks(
        rendered_records=[],
        observable_manifests={"dataset_manifest": dataset_manifest},
        salted_canary=salted_canary,
        hidden_fingerprints=hidden_fingerprints,
    )
    if dm_findings:
        raise RuntimeError(f"DatasetManifest leak scan failed: {dm_findings[:10]}")

    observable_manifests = {
        "dataset_manifest": dataset_manifest,
        **pre_manifest_bundle,
    }

    replay_res = verify_info001_reader_as_of_replay(availability_index, snapshot)
    pos_controls = run_positive_control_probes(
        sample_docs=docs,
        observable_dossiers=observable_dossiers,
        docs_by_id=docs_by_id,
        alignment_digest=alignment_digest,
        salted_canary=salted_canary,
        hidden_fingerprints=hidden_fingerprints,
    )

    return {
        "snapshot": snapshot,
        "catalog": obs_catalog,
        "catalog_digest_sha256": built_catalog["catalog_digest_sha256"],
        "authored": authored,
        "rendered_records": rendered_records,
        "observable_manifests": observable_manifests,
        "hidden_ledger": full_hidden_ledger,
        "validation": {
            "documents_rendered_and_parsed": len(rendered_records),
            "parse_failures_count": len(parse_failures),
            "world_model_alignment_failures_count": len(alignment_failures),
            "observable_dossier_cutoff_violations_count": len(dossier_cutoff_errors),
            "xlsx_total_formula_count": xlsx_total_formulas,
            "xlsx_variance_formula_count": xlsx_variance_formulas,
            "total_rendered_bytes": total_bytes,
            "by_format": dict(sorted(Counter(d["file_format"] for d in docs).items())),
            "by_family": dict(sorted(Counter(d["artifact_family"] for d in docs).items())),
            "by_locator_kind": dict(sorted(Counter(d["locator_kind"] for d in docs).items())),
            "by_batch": dict(sorted(Counter(d["batch_key"] for d in docs).items())),
            "ece_contracts_validated": {
                "contract_package_version": CONTRACT_PACKAGE_VERSION,
                "artifact_manifests": len(artifact_manifests),
                "evidence_items": len(evidence_items),
                "observable_decision_dossiers": len(observable_dossiers),
                "hidden_canonical_dossiers": len(hidden_canonical_dossiers),
                "dataset_manifests": 1,
            },
            "observable_leak_scan_passed": leak_scan_passed,
            "observable_leak_findings_count": len(leak_findings),
            "hidden_fingerprints_scanned_count": len(hidden_fingerprints),
            "info001_reader_as_of_replay": replay_res,
            "positive_control_probes": pos_controls,
            "artifact_manifest_digest_sha256": canonical_json_sha256(artifact_manifests),
            "evidence_items_digest_sha256": canonical_json_sha256(evidence_items),
            "observable_dossiers_digest_sha256": canonical_json_sha256(observable_dossiers),
        },
    }


def publish_corpus_to_r2(result: dict[str, Any], *, max_workers: int = 12) -> dict[str, Any]:
    """Uploads strictly observable artifacts/manifests to standard R2 and hidden ledger to hidden R2 with HTTP 403 proof."""
    from botocore.exceptions import ClientError
    from generators.public_ingest import load_env_file, make_r2_client

    std_env = load_env_file(Path.home() / ".config" / "ppc" / "r2-standard.env")
    hid_env = load_env_file(Path.home() / ".config" / "ppc" / "r2-hidden.env")
    std_client = make_r2_client(std_env)
    hid_client = make_r2_client(hid_env)
    std_bucket = std_env.get("R2_BUCKET", OBSERVABLE_BUCKET)
    hid_bucket = hid_env.get("R2_BUCKET", HIDDEN_BUCKET)
    if std_bucket != OBSERVABLE_BUCKET or hid_bucket != HIDDEN_BUCKET:
        raise RuntimeError(f"Unexpected bucket configuration: std={std_bucket}, hid={hid_bucket}")

    # 1. Parallel upload of all 384 native observable artifacts
    records = result["rendered_records"]

    def _put_rec(rec: dict[str, Any]) -> tuple[str, int]:
        std_client.put_object(
            Bucket=std_bucket,
            Key=rec["relative_path"],
            Body=rec["raw_bytes"],
            ContentType=rec["media_type"],
            Metadata={
                "artifact-id": rec["artifact_id"],
                "sha256": rec["sha256"],
                "corpus-version": CORPUS_VERSION,
            },
        )
        return rec["relative_path"], rec["byte_size"]

    uploaded_count = 0
    uploaded_bytes = 0
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [pool.submit(_put_rec, rec) for rec in records]
        for fut in as_completed(futs):
            _, nbytes = fut.result()
            uploaded_count += 1
            uploaded_bytes += nbytes

    # 1b. Reconcile observable corpus prefixes so ZERO stale keys remain from prior runs
    expected_keys = {rec["relative_path"] for rec in records}
    existing_keys: set[str] = set()
    paginator = std_client.get_paginator("list_objects_v2")
    for pfx in ("raw/documents/ppc018/v1.0.0/", "raw/messages/ppc018/v1.0.0/"):
        for page in paginator.paginate(Bucket=std_bucket, Prefix=pfx):
            for obj in page.get("Contents") or []:
                existing_keys.add(obj["Key"])

    stale_keys = sorted(existing_keys - expected_keys)
    for idx in range(0, len(stale_keys), 500):
        batch = [{"Key": k} for k in stale_keys[idx : idx + 500]]
        std_client.delete_objects(Bucket=std_bucket, Delete={"Objects": batch, "Quiet": True})

    final_keys: set[str] = set()
    for pfx in ("raw/documents/ppc018/v1.0.0/", "raw/messages/ppc018/v1.0.0/"):
        for page in paginator.paginate(Bucket=std_bucket, Prefix=pfx):
            for obj in page.get("Contents") or []:
                final_keys.add(obj["Key"])
    if final_keys != expected_keys:
        raise RuntimeError(
            f"R2 observable prefix reconciliation mismatch: bucket={len(final_keys)} vs expected={len(expected_keys)}"
        )

    # 2. Upload ONLY strictly observable, leak-scanned manifests (NEVER world_alignment_snapshot!)
    obs_m = result["observable_manifests"]
    manifest_payloads = {
        f"{OBSERVABLE_MANIFEST_PREFIX}/dataset_manifest.json": obs_m["dataset_manifest"],
        f"{OBSERVABLE_MANIFEST_PREFIX}/artifact_manifests.json": obs_m["artifact_manifests"],
        f"{OBSERVABLE_MANIFEST_PREFIX}/evidence_items.json": obs_m["evidence_items"],
        f"{OBSERVABLE_MANIFEST_PREFIX}/observable_decision_dossiers.json": obs_m["observable_decision_dossiers"],
        f"{OBSERVABLE_MANIFEST_PREFIX}/publication_availability_index.json": obs_m["publication_availability_index"],
        f"{OBSERVABLE_MANIFEST_PREFIX}/narratives_provenance.json": obs_m["narratives_provenance"],
    }
    manifest_hashes: dict[str, str] = {}
    for key, payload in manifest_payloads.items():
        body = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
        std_client.put_object(Bucket=std_bucket, Key=key, Body=body, ContentType="application/json")
        manifest_hashes[key] = hashlib.sha256(body).hexdigest()

    # Delete legacy unscanned world_alignment_snapshot.json from observable bucket if present from an earlier run
    try:
        std_client.delete_object(Bucket=std_bucket, Key=f"{OBSERVABLE_MANIFEST_PREFIX}/world_alignment_snapshot.json")
    except Exception:  # noqa: BLE001
        pass

    # 3. Verify observable R2 read-back SHA-256 across all 12 native formats + dataset_manifest
    seen_fmts: dict[str, dict[str, Any]] = {}
    for rec in records:
        if rec["file_format"] not in seen_fmts:
            seen_fmts[rec["file_format"]] = rec
    readback_verified: list[dict[str, Any]] = []
    for fmt, rec in sorted(seen_fmts.items()):
        resp = std_client.get_object(Bucket=std_bucket, Key=rec["relative_path"])
        fetched = resp["Body"].read()
        fetched_sha = hashlib.sha256(fetched).hexdigest()
        if fetched_sha != rec["sha256"]:
            raise RuntimeError(f"R2 readback SHA mismatch on {rec['relative_path']}")
        readback_verified.append({"file_format": fmt, "key": rec["relative_path"], "sha256": fetched_sha, "byte_size": len(fetched)})

    dm_key = f"{OBSERVABLE_MANIFEST_PREFIX}/dataset_manifest.json"
    dm_fetched = std_client.get_object(Bucket=std_bucket, Key=dm_key)["Body"].read()
    if hashlib.sha256(dm_fetched).hexdigest() != manifest_hashes[dm_key]:
        raise RuntimeError("R2 readback SHA mismatch on dataset_manifest.json")

    # 4. Upload hidden canonical ledger strictly to hidden bucket
    hidden_bytes = (json.dumps(result["hidden_ledger"], indent=2, sort_keys=True) + "\n").encode("utf-8")
    hidden_sha = hashlib.sha256(hidden_bytes).hexdigest()
    hid_client.put_object(
        Bucket=hid_bucket,
        Key=HIDDEN_LEDGER_KEY,
        Body=hidden_bytes,
        ContentType="application/json",
        Metadata={"access-tier": "restricted_hidden", "sha256": hidden_sha},
    )
    hid_readback = hid_client.get_object(Bucket=hid_bucket, Key=HIDDEN_LEDGER_KEY)["Body"].read()
    if hashlib.sha256(hid_readback).hexdigest() != hidden_sha:
        raise RuntimeError("R2 hidden ledger readback SHA mismatch")

    # 5. Live HTTP 403 credential-boundary proof using r2-standard credentials against hidden bucket
    isolation_checks: list[dict[str, Any]] = []
    for op_name, fn in (
        ("get_object", lambda: std_client.get_object(Bucket=hid_bucket, Key=HIDDEN_LEDGER_KEY)),
        ("head_object", lambda: std_client.head_object(Bucket=hid_bucket, Key=HIDDEN_LEDGER_KEY)),
    ):
        try:
            fn()
            raise RuntimeError(f"SECURITY VIOLATION: standard R2 credential succeeded on {op_name}({hid_bucket}/{HIDDEN_LEDGER_KEY})")
        except ClientError as exc:
            http_status = int(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0))
            err_code = str(exc.response.get("Error", {}).get("Code", ""))
            if http_status != 403:
                raise RuntimeError(f"Expected HTTP 403 on {op_name}, got {http_status} ({err_code})") from exc
            isolation_checks.append(
                {
                    "operation": op_name,
                    "target_bucket": hid_bucket,
                    "target_key": HIDDEN_LEDGER_KEY,
                    "http_status": http_status,
                    "error_code": err_code,
                    "result": "PASS_DENIED",
                }
            )

    return {
        "published_at_utc": _utc_now_iso(),
        "observable_bucket": std_bucket,
        "observable_native_artifacts_uploaded": uploaded_count,
        "observable_stale_keys_pruned": len(stale_keys),
        "observable_prefix_reconciled_object_count": len(final_keys),
        "observable_native_bytes_uploaded": uploaded_bytes,
        "observable_manifests_uploaded": len(manifest_payloads),
        "observable_manifest_prefix": OBSERVABLE_MANIFEST_PREFIX,
        "observable_manifest_hashes": manifest_hashes,
        "observable_12_format_readback_verified": readback_verified,
        "hidden_bucket": hid_bucket,
        "hidden_ledger_key": HIDDEN_LEDGER_KEY,
        "hidden_ledger_sha256": hidden_sha,
        "hidden_ledger_byte_size": len(hidden_bytes),
        "hidden_bucket_credential_boundary_proof": {
            "status": "PASSED",
            "checks": isolation_checks,
        },
    }


def write_observable_evidence_file(
    result: dict[str, Any],
    r2_summary: dict[str, Any],
    evidence_path: Path = EVIDENCE_PATH,
) -> dict[str, Any]:
    """Writes compact, observable-only, digest-verified evidence file to fixtures/golden/."""
    from importlib.metadata import version as _pkg_version

    renderer_versions = {}
    for pkg in ("reportlab", "pypdf", "python-docx", "python-pptx", "openpyxl", "plotly"):
        try:
            renderer_versions[pkg] = _pkg_version(pkg)
        except Exception:  # noqa: BLE001
            renderer_versions[pkg] = "unknown"

    val = result["validation"]
    snap = result["snapshot"]
    auth = result["authored"]
    payload: dict[str, Any] = {
        "schema_version": "1.0.0",
        "evidence_id": "PPC018-UNSTRUCTURED-CORPUS-V1",
        "corpus_version": CORPUS_VERSION,
        "seed": CORPUS_SEED,
        "generator_version": GENERATOR_VERSION,
        "catalog_digest_sha256": result["catalog_digest_sha256"],
        "renderer_library_versions": renderer_versions,
        "generated_at_utc": _utc_now_iso(),
        "provenance_class": "SYNTHETIC",
        "authoring": {
            "author_mode": auth["author_mode"],
            "author_model": auth["author_model"],
            "authored_count": auth["authored_count"],
            "kimi_authored_total": auth["kimi_authored_total"],
            "kimi_live_calls_in_run": auth["kimi_live_calls_in_run"],
            "kimi_verified_cache_hits_in_run": auth["kimi_verified_cache_hits_in_run"],
            "subbatch_count": auth["subbatch_count"],
            "narratives_digest_sha256": auth["narratives_digest_sha256"],
        },
        "world_model_alignment": {
            "alignment_digest_sha256": snap["alignment_digest_sha256"],
            "months_covered": len(snap["months"]),
            "month_range": [snap["months"][0]["ym"], snap["months"][-1]["ym"]],
            "all_12_months_bob_and_ulsd_release_compliant": all(
                m["blending"]["bob_release_status"] == "RELEASE" and m["blending"]["ulsd_release_status"] == "RELEASE"
                for m in snap["months"]
            ),
            "key_anchored_metrics": {
                "cdu_nominal_bpd": snap["nominal_crude_charge_bpd"],
                "m01_pi_orig_usd_per_day": snap["months"][0]["economics_usd_per_day"]["pi_orig_plan"],
                "m12_unit_5a_wabt_c": snap["months"][-1]["aging"]["unit_5a_wabt_c"],
                "scenario_a_derated_hcu_cap_bpd": snap["scenario_a"]["derated_hcu_cap_bpd"],
                "scenario_a_h2cont_max_feed_bpd": snap["scenario_a"]["h2cont_max_feed_bpd"],
                "scenario_b_lot44_mass_kg": snap["scenario_b"]["mass_kg"],
                "scenario_b_post_1315_idc_days": snap["scenario_b"]["post_1315_idc_days"],
                "scenario_c_pymc_median_loss_bpd": snap["scenario_c"]["pymc_median_loss_bpd"],
                "scenario_c_eia_padd3_trough_pct": snap["scenario_c"]["observed_vintage"]["eia_padd3_util_trough_pct"],
                "unit_5a_daily_outage_margin_delta_usd": snap["unit_5a_turnaround"]["daily_outage_margin_delta_usd"],
            },
        },
        "corpus_summary": {
            "document_count": val["documents_rendered_and_parsed"],
            "decision_count": result["catalog"]["decision_count"],
            "batch_count": result["catalog"]["batch_count"],
            "artifact_families_covered": list(PPC018_ARTIFACT_FAMILIES),
            "locator_kinds_covered": list(ECE_LOCATOR_KINDS),
            "by_format": val["by_format"],
            "by_family": val["by_family"],
            "by_locator_kind": val["by_locator_kind"],
            "by_batch": val["by_batch"],
            "xlsx_total_formula_count": val["xlsx_total_formula_count"],
            "xlsx_variance_formula_count": val["xlsx_variance_formula_count"],
            "total_rendered_bytes": val["total_rendered_bytes"],
        },
        "validation_gates": {
            "roundtrip_parse_passed": val["parse_failures_count"] == 0,
            "parse_failures_count": val["parse_failures_count"],
            "world_model_alignment_passed": val["world_model_alignment_failures_count"] == 0,
            "world_model_alignment_failures_count": val["world_model_alignment_failures_count"],
            "observable_dossier_cutoff_violations_count": val["observable_dossier_cutoff_violations_count"],
            "ece_contracts_validated": val["ece_contracts_validated"],
            "observable_leak_scan_passed": val["observable_leak_scan_passed"],
            "observable_leak_findings_count": val["observable_leak_findings_count"],
            "hidden_fingerprints_scanned_count": val["hidden_fingerprints_scanned_count"],
            "info001_reader_as_of_replay": val["info001_reader_as_of_replay"],
            "positive_control_probes": val["positive_control_probes"],
            "artifact_manifest_digest_sha256": val["artifact_manifest_digest_sha256"],
            "evidence_items_digest_sha256": val["evidence_items_digest_sha256"],
            "observable_dossiers_digest_sha256": val["observable_dossiers_digest_sha256"],
        },
        "r2_publication": r2_summary,
    }
    raw_check = json.dumps(payload, sort_keys=True)
    if "/Users/" in raw_check:
        raise RuntimeError("Local home path detected in evidence payload")
    allowed_meta_paths = {
        "r2_publication.hidden_bucket",
        "r2_publication.hidden_ledger_key",
        "validation_gates.ece_contracts_validated.hidden_canonical_dossiers",
    }
    for field_path, is_key, val_s in _iter_nested_strings(payload):
        if field_path in allowed_meta_paths or field_path.endswith(".target_bucket") or field_path.endswith(".target_key"):
            continue
        if is_key and val_s == "hidden_canonical_dossiers":
            continue
        low_s = val_s.lower()
        for marker in HIDDEN_TRUTH_FORBIDDEN_MARKERS:
            if marker in low_s:
                raise RuntimeError(f"Forbidden marker {marker} in evidence payload at {field_path}")

    evidence_sha = canonical_json_sha256(payload)
    payload["evidence_sha256"] = evidence_sha
    evidence_path.parent.mkdir(parents=True, exist_ok=True)
    evidence_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return payload


def _safe_temp_scratch_dir(requested: str) -> Path:
    """Guarantees scratch directory cleanup can never delete outside the OS temp directory."""
    tmp_root = Path(tempfile.gettempdir()).resolve()
    target = Path(requested).resolve()
    if tmp_root not in target.parents:
        raise ValueError(f"--scratch-dir must reside strictly inside {tmp_root}, got {target}")
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description="Build, validate, and publish PPC-018 12-month unstructured corpus.")
    parser.add_argument("--author-mode", choices=["kimi_3_1_pro", "deterministic_ci_fixture"], default="kimi_3_1_pro")
    parser.add_argument("--model", default=KIMI_MODEL)
    parser.add_argument("--max-workers", type=int, default=12)
    parser.add_argument("--chunk-size", type=int, default=3)
    parser.add_argument("--publish-r2", action="store_true")
    parser.add_argument("--write-evidence", action="store_true")
    parser.add_argument("--scratch-dir", default=str(Path(tempfile.gettempdir()) / "ppc018-build"))
    args = parser.parse_args()

    def _progress(done: int, total: int, sub_key: str, n_docs: int, cached: bool) -> None:
        tag = "CACHE" if cached else "KIMI "
        print(f"[{done:03d}/{total:03d}] {tag} {sub_key:22s} ({n_docs} docs)", flush=True)

    scratch = _safe_temp_scratch_dir(args.scratch_dir)
    if scratch.exists():
        shutil.rmtree(scratch)

    try:
        result = build_and_validate_ppc018_corpus(
            author_mode=args.author_mode,
            model=args.model,
            output_dir=scratch,
            max_workers=args.max_workers,
            chunk_size=args.chunk_size,
            progress_cb=_progress,
        )
        print(
            json.dumps(
                {
                    "authored": {k: v for k, v in result["authored"].items() if k not in ("narratives", "narrative_provenance")},
                    "validation": result["validation"],
                },
                indent=2,
            ),
            flush=True,
        )

        r2_summary: dict[str, Any] = {}
        if args.publish_r2:
            print("Publishing 384 observable artifacts + scanned manifests to R2 and verifying HTTP 403 credential boundary...", flush=True)
            r2_summary = publish_corpus_to_r2(result)
            print(json.dumps(r2_summary, indent=2), flush=True)

        if args.write_evidence:
            if not r2_summary:
                raise RuntimeError("--write-evidence requires --publish-r2 so R2 digests and HTTP 403 proof are live")
            ev = write_observable_evidence_file(result, r2_summary)
            print(f"Wrote digest-verified evidence: {EVIDENCE_PATH} (sha256={ev['evidence_sha256']})", flush=True)
    finally:
        if scratch.exists():
            shutil.rmtree(scratch)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
