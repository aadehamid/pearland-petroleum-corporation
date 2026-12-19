#!/usr/bin/env python3
"""Live Upstream ECE Replay Harness over the Published 384-Document R2 PPC-018 Corpus.

Executes real end-to-end observable verification without modifying any sibling
repository or accessing `pearland-petroleum-hidden`:
  1. Fetches the 5 observable manifests and ALL 384 live native workplace
     artifacts from Cloudflare R2 bucket `pearland-petroleum-corp` using
     `~/.config/ppc/r2-standard.env` (never reading `r2-hidden.env`).
  2. Verifies manifest SHA-256 digests against committed
     `fixtures/golden/ppc018_unstructured_corpus_evidence.json`, verifies every
     downloaded native binary's exact byte size and SHA-256 against
     `artifact_manifests.json`, round-trip parses all 384 native files via
     `parse_and_extract_native_artifact` across all 12 formats, and asserts exact
     `locator_value` and `excerpt_sha256` equality against `evidence_items.json`
     across all 8 ECE locator kinds.
  3. Extracts pinned upstream ECE (`097d87a9...`) read-only via
     `git --no-optional-locks archive` into a temporary directory and runs real
     `scripts/run_bundle_eval.py` across all 26 observable decision cutoffs
     (strictly enforcing ECE's 5-timestamp `<= cutoff_at` admissibility rule,
     explicitly recording PPC-018's 60-second ingestion-lag boundary items as
     post-cutoff reference items rather than mutating timestamps) plus 1
     end-of-horizon close replay (`2026-07-16T00:00:00Z`) covering all 384 / 384
     unique R2 corpus artifacts.
  4. Executes 4 fail-closed negative-control probes against real upstream ECE:
     - `future_r2_evidence_citation_rejected` (post-cutoff R2 citation -> temporal leak)
     - `ingestion_lag_boundary_item_rejected` (`ingested_at = cutoff_at + 60s` injected)
     - `planted_hidden_canary_rejected` (JSON Unicode-escaped 256-bit CSPRNG canary)
     - `tampered_native_r2_binary_sha256_rejected` (1-byte flip in a real R2 binary)
  5. Writes digest-verified, observable-only evidence to
     `fixtures/golden/ppc018_ece_live_replay_evidence.json` (zero secrets,
     zero local absolute paths, zero hidden truth).
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import copy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any, Mapping, Sequence
import zipfile

from evaluations.v2_boundary_audit import v2_forbidden_observable_markers
from evaluations.world_export_bundle_v2 import generate_salted_hidden_eval_context
from evaluations.wp7a_sibling_runtime_interop import (
    ECE_RUNTIME_COMMIT,
    SIBLING_SPECS,
    _assert_zero_observable_leaks,
    canonical_json_sha256,
    discover_sibling_repos,
    extract_pinned_commit,
)
from generators.ppc018_kimi_author import HIDDEN_TRUTH_FORBIDDEN_MARKERS
from generators.ppc018_native_renderers import parse_and_extract_native_artifact
from generators.public_ingest import load_env_file, make_r2_client

REPO_ROOT = Path(__file__).resolve().parents[1]
GOLDEN_DIR = REPO_ROOT / "fixtures" / "golden"
PPC018_EVIDENCE_PATH = GOLDEN_DIR / "ppc018_unstructured_corpus_evidence.json"
DEFAULT_OUTPUT_PATH = GOLDEN_DIR / "ppc018_ece_live_replay_evidence.json"

OBSERVABLE_BUCKET = "pearland-petroleum-corp"
OBSERVABLE_MANIFEST_PREFIX = "manifests/generation/ppc018/v1.0.0"
STANDARD_R2_ENV_PATH = Path.home() / ".config" / "ppc" / "r2-standard.env"
SUBPROCESS_TIMEOUT_SECONDS = 90

EVIDENCE_TIMESTAMP_KEYS: tuple[str, ...] = (
    "authored_at",
    "effective_from",
    "recorded_at",
    "ingested_at",
    "published_at",
)

EXPECTED_NATIVE_FORMATS: frozenset[str] = frozenset(
    {
        "chat_json",
        "csv",
        "docx",
        "eml",
        "json",
        "md",
        "pdf",
        "plotly_html",
        "pptx",
        "txt",
        "vtt",
        "xlsx",
    }
)

EXPECTED_LOCATOR_KINDS: frozenset[str] = frozenset(
    {
        "message",
        "page",
        "query",
        "row",
        "section",
        "slide",
        "time_window",
        "uri",
    }
)

EXPECTED_NEGATIVE_CONTROLS: frozenset[str] = frozenset(
    {
        "future_r2_evidence_citation_rejected",
        "ingestion_lag_boundary_item_rejected",
        "planted_hidden_canary_rejected",
        "tampered_native_r2_binary_sha256_rejected",
    }
)

EXPECTED_CUTOFF_DECISION_IDS: frozenset[str] = frozenset(
    {*(f"DEC-PPC-M{i:02d}" for i in range(1, 13))}
    | {*(f"DEC-SCNA-{i:02d}" for i in range(1, 6))}
    | {*(f"DEC-SCNB-{i:02d}" for i in range(1, 5))}
    | {*(f"DEC-SCNC-{i:02d}" for i in range(1, 6))}
    | {"DEC-PPC018-FULL-CLOSE"}
)

EXPECTED_INGESTION_LAG_60S_EXCLUDED_TOTAL = 62

MEDIA_TYPE_TO_FORMAT: dict[str, str] = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "message/rfc822": "eml",
    "text/vtt": "vtt",
    "text/html": "plotly_html",
    "text/markdown": "md",
    "text/csv": "csv",
    "text/plain": "txt",
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _infer_native_format(media_type: str, locator_kind: str) -> str:
    if media_type == "application/json":
        return "chat_json" if locator_kind == "message" else "json"
    fmt = MEDIA_TYPE_TO_FORMAT.get(media_type)
    if not fmt:
        raise ValueError(f"Unsupported PPC-018 media_type: {media_type!r}")
    return fmt


def _r2_key_from_uri(uri: str, expected_bucket: str) -> str:
    prefix = f"r2://{expected_bucket}/"
    if not uri.startswith(prefix):
        raise ValueError(f"Unexpected observable artifact URI {uri!r}; expected prefix {prefix!r}")
    key = uri[len(prefix) :]
    if "hidden" in key.lower() or key.startswith("/") or ".." in Path(key).parts:
        raise ValueError(f"Forbidden or unsafe observable R2 key: {key!r}")
    return key


def _scope_prefix_for_decision(decision_id: str) -> str:
    if decision_id.startswith("DEC-PPC-M"):
        return f"ART-M{decision_id[-2:]}-"
    if decision_id.startswith("DEC-SCNA-"):
        return "ART-SCNA-"
    if decision_id.startswith("DEC-SCNB-"):
        return "ART-SCNB-"
    if decision_id.startswith("DEC-SCNC-"):
        return "ART-SCNC-"
    return "ART-"


def _all_timestamps_le_cutoff(ev_item: Mapping[str, Any], cutoff_at: str) -> bool:
    from lakehouse.delta.reader_as_of import parse_utc_timestamp

    ts = ev_item.get("timestamps") or {}
    cutoff_dt = parse_utc_timestamp(cutoff_at)
    return all(
        parse_utc_timestamp(str(ts.get(k))) <= cutoff_dt
        for k in EVIDENCE_TIMESTAMP_KEYS
        if ts.get(k) is not None
    )


def _is_ingestion_lag_boundary(ev_item: Mapping[str, Any], cutoff_at: str) -> bool:
    from lakehouse.delta.reader_as_of import parse_utc_timestamp

    ts = ev_item.get("timestamps") or {}
    pub = ts.get("published_at")
    ing = ts.get("ingested_at")
    if not pub or not ing:
        return False
    cutoff_dt = parse_utc_timestamp(cutoff_at)
    return parse_utc_timestamp(str(pub)) <= cutoff_dt and parse_utc_timestamp(str(ing)) > cutoff_dt


def _normalize_evidence_for_ece(ev_item: Mapping[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(dict(ev_item))
    ts = dict(out.get("timestamps") or {})
    if ts.get("effective_to") is None:
        ts.pop("effective_to", None)
    out["timestamps"] = ts
    return out


def _assert_zero_leaks(payloads: Mapping[str, bytes], *, stage_label: str, extra_markers: Sequence[str] = ()) -> dict[str, Any]:
    combined_markers = tuple(dict.fromkeys((*HIDDEN_TRUTH_FORBIDDEN_MARKERS, *extra_markers)))
    res = _assert_zero_observable_leaks(payloads, stage_label=stage_label, extra_markers=combined_markers)
    return {
        "stage": stage_label,
        "artifact_count": len(payloads),
        "bytes_scanned": sum(len(b) for b in payloads.values()),
        "leak_count": int(res.get("leak_count", 0)),
        "passed": bool(res.get("passed", True)),
    }


def _materialize_cutoff_bundle(
    bundle_dir: Path,
    *,
    cutoff_slug: str,
    as_of_utc: str,
    admitted_items: Sequence[Mapping[str, Any]],
    artifact_cache_paths: Mapping[str, Path],
    artifact_rel_keys: Mapping[str, str],
    artifact_extracted_texts: Mapping[str, str],
    decision_context: Mapping[str, Any],
) -> tuple[dict[str, bytes], int]:
    """Write a cutoff-scoped observable bundle pinning real downloaded R2 binaries and JSON manifests."""
    bundle_dir.mkdir(parents=True, exist_ok=True)
    artifacts_subdir = bundle_dir / "artifacts"
    artifacts_subdir.mkdir(parents=True, exist_ok=True)

    manifest_artifacts: dict[str, dict[str, Any]] = {}
    scan_payloads: dict[str, bytes] = {}
    pinned_native = 0

    seen_artifact_ids: set[str] = set()
    for ev in admitted_items:
        art_id = str(ev["artifact_id"])
        if art_id in seen_artifact_ids:
            continue
        seen_artifact_ids.add(art_id)
        src_path = artifact_cache_paths[art_id]
        rel_key = artifact_rel_keys[art_id]
        disk_name = f"artifacts/{Path(rel_key).name}"
        dst_path = bundle_dir / disk_name
        os.link(src_path, dst_path)
        raw = dst_path.read_bytes()
        manifest_artifacts[disk_name] = {
            "relative_path": f"observable/cutoffs/{cutoff_slug}/{disk_name}",
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
        suffix = Path(disk_name).suffix.lower()
        if suffix in (".xlsx", ".docx", ".pptx"):
            # Scan round-trip parsed text via full v2 scanner; also keep raw XML members for plain marker check
            scan_payloads[f"observable/cutoffs/{cutoff_slug}/{disk_name}.extracted.txt"] = (
                artifact_extracted_texts[art_id].encode("utf-8")
            )
        elif suffix in (".pdf", ".html"):
            # Scan round-trip parsed visible text via full v2 scanner (full raw HTML is also scanned on download)
            scan_payloads[f"observable/cutoffs/{cutoff_slug}/{disk_name}.extracted.txt"] = (
                artifact_extracted_texts[art_id].encode("utf-8")
            )
        else:
            scan_payloads[f"observable/cutoffs/{cutoff_slug}/{disk_name}"] = raw
        pinned_native += 1

    norm_evidence = [_normalize_evidence_for_ece(ev) for ev in admitted_items]
    for fname, obj in (
        ("evidence_items.json", norm_evidence),
        ("decision_context.json", dict(decision_context)),
    ):
        raw = (json.dumps(obj, sort_keys=True, indent=2) + "\n").encode("utf-8")
        (bundle_dir / fname).write_bytes(raw)
        manifest_artifacts[fname] = {
            "relative_path": f"observable/cutoffs/{cutoff_slug}/{fname}",
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
        scan_payloads[f"observable/cutoffs/{cutoff_slug}/{fname}"] = raw

    manifest_obj = {
        "schema_version": "1.0.0",
        "cutoff_slug": cutoff_slug,
        "as_of_utc": as_of_utc,
        "artifacts": manifest_artifacts,
    }
    manifest_raw = (json.dumps(manifest_obj, sort_keys=True, indent=2) + "\n").encode("utf-8")
    (bundle_dir / "cutoff_manifest.json").write_bytes(manifest_raw)
    scan_payloads[f"observable/cutoffs/{cutoff_slug}/cutoff_manifest.json"] = manifest_raw
    return scan_payloads, pinned_native


def _invoke_ece_runner(
    runner_cli: Path,
    *,
    bundle_dir: Path,
    role_scope: str,
    claims_path: Path,
    ref_path: Path | None,
    forbidden_tokens: Sequence[str],
    output_path: Path,
) -> subprocess.CompletedProcess[str]:
    cmd = [
        sys.executable,
        str(runner_cli),
        "--bundle-dir",
        str(bundle_dir),
        "--role-scope",
        role_scope,
        "--answer-claims",
        str(claims_path),
        "--hidden-location",
        "evaluation/hidden",
        "--output",
        str(output_path),
    ]
    if ref_path is not None:
        cmd.extend(["--reference-evidence", str(ref_path)])
    for tok in forbidden_tokens:
        cmd.extend(["--forbidden-token", tok])
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
        env=env,
    )


def run_live_ece_corpus_replay(
    *,
    ece_repo_dir: Path,
    r2_env_path: Path = STANDARD_R2_ENV_PATH,
    max_workers: int = 12,
) -> dict[str, Any]:
    """Fetch all 384 live R2 artifacts, verify native parsing/locators, and replay through upstream ECE."""
    ppc018_ev = json.loads(PPC018_EVIDENCE_PATH.read_text(encoding="utf-8"))
    expected_manifest_hashes: dict[str, str] = dict(ppc018_ev["r2_publication"]["observable_manifest_hashes"])

    std_env = load_env_file(r2_env_path)
    bucket = std_env.get("R2_BUCKET", OBSERVABLE_BUCKET)
    if bucket != OBSERVABLE_BUCKET:
        raise RuntimeError(f"Expected observable bucket {OBSERVABLE_BUCKET!r}, got {bucket!r}")
    s3 = make_r2_client(std_env)

    # 1. Fetch and SHA-256 verify the 5 observable manifests from live R2
    fetched_manifests: dict[str, Any] = {}
    verified_manifest_hashes: dict[str, str] = {}
    for name in (
        "dataset_manifest.json",
        "artifact_manifests.json",
        "evidence_items.json",
        "observable_decision_dossiers.json",
        "publication_availability_index.json",
    ):
        key = f"{OBSERVABLE_MANIFEST_PREFIX}/{name}"
        raw = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
        sha = hashlib.sha256(raw).hexdigest()
        expected_sha = expected_manifest_hashes.get(key)
        if expected_sha and sha != expected_sha:
            raise RuntimeError(f"Live R2 manifest SHA-256 mismatch on {key}: {sha} != {expected_sha}")
        verified_manifest_hashes[key] = sha
        fetched_manifests[name] = json.loads(raw.decode("utf-8"))

    artifact_manifests: list[dict[str, Any]] = fetched_manifests["artifact_manifests.json"]
    evidence_items: list[dict[str, Any]] = fetched_manifests["evidence_items.json"]
    observable_dossiers: list[dict[str, Any]] = fetched_manifests["observable_decision_dossiers.json"]

    if len(artifact_manifests) != 384 or len(evidence_items) != 384 or len(observable_dossiers) != 26:
        raise RuntimeError(
            f"Unexpected R2 manifest counts: artifacts={len(artifact_manifests)}, "
            f"evidence={len(evidence_items)}, dossiers={len(observable_dossiers)}"
        )

    am_by_id = {str(a["artifact_id"]): a for a in artifact_manifests}
    ev_by_art_id = {str(e["artifact_id"]): e for e in evidence_items}
    ev_by_id = {str(e["evidence_id"]): e for e in evidence_items}

    salted = generate_salted_hidden_eval_context(run_id="PPC018-ECE-LIVE-REPLAY-V1")
    canary_token = str(salted["hidden_secret_record"]["secret_scoring_key_token"])

    with tempfile.TemporaryDirectory(prefix="ppc018-ece-live-replay-") as tmp:
        tmp_path = Path(tmp)
        cache_dir = tmp_path / "r2_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        extracted_ece = extract_pinned_commit(ece_repo_dir, ECE_RUNTIME_COMMIT, tmp_path / "ece")
        runner_cli = extracted_ece / "scripts" / "run_bundle_eval.py"

        # 2. Download ALL 384 live R2 native artifacts in parallel, verify SHA-256, and round-trip parse
        def _download_and_verify(am: dict[str, Any]) -> dict[str, Any]:
            art_id = str(am["artifact_id"])
            ev = ev_by_art_id[art_id]
            r2_key = _r2_key_from_uri(str(am["uri"]), bucket)
            client = make_r2_client(std_env)
            raw = client.get_object(Bucket=bucket, Key=r2_key)["Body"].read()
            actual_sha = hashlib.sha256(raw).hexdigest()
            if len(raw) != int(am["byte_size"]) or actual_sha != str(am["sha256"]):
                raise RuntimeError(
                    f"R2 binary integrity mismatch on {art_id} ({r2_key}): "
                    f"bytes={len(raw)} vs {am['byte_size']}, sha={actual_sha} vs {am['sha256']}"
                )
            loc = ev["locator"]
            fmt = _infer_native_format(str(am["media_type"]), str(loc["locator_kind"]))
            doc_hint = {"locator_kind": loc["locator_kind"], "source_uri": loc["reference"]}
            parsed = parse_and_extract_native_artifact(fmt, raw, doc=doc_hint)
            if not parsed["ok"]:
                raise RuntimeError(f"Native parse failed on R2 {art_id} ({fmt}): {parsed['error']}")
            if parsed["locator_value"] != str(loc["reference"]):
                raise RuntimeError(
                    f"Locator reference mismatch on {art_id}: parsed={parsed['locator_value']!r} != manifest={loc['reference']!r}"
                )
            if parsed["excerpt_sha256"] != str(loc["excerpt_sha256"]):
                raise RuntimeError(
                    f"Located excerpt SHA-256 mismatch on {art_id}: parsed={parsed['excerpt_sha256']} != manifest={loc['excerpt_sha256']}"
                )
            cached_path = cache_dir / f"{art_id}_{Path(r2_key).name}"
            cached_path.write_bytes(raw)
            if fmt in ("xlsx", "docx", "pptx"):
                markers_low = [
                    m.lower()
                    for m in (*v2_forbidden_observable_markers(), *HIDDEN_TRUTH_FORBIDDEN_MARKERS, canary_token)
                    if m
                ]
                with zipfile.ZipFile(cached_path, "r") as zf:
                    for member in sorted(zf.namelist()):
                        if member.lower().endswith((".xml", ".rels")):
                            xml_low = zf.read(member).decode("utf-8", errors="replace").lower()
                            for mk in markers_low:
                                if mk in xml_low:
                                    raise RuntimeError(f"Hidden marker {mk!r} found inside OOXML {art_id}!{member}")
            elif fmt == "plotly_html":
                html_low = raw.decode("utf-8", errors="replace").lower()
                for mk in (*v2_forbidden_observable_markers(), *HIDDEN_TRUTH_FORBIDDEN_MARKERS, canary_token):
                    if mk and mk.lower() in html_low:
                        raise RuntimeError(f"Hidden marker {mk!r} found inside Plotly HTML {art_id}")
            return {
                "artifact_id": art_id,
                "r2_key": r2_key,
                "cached_path": cached_path,
                "file_format": fmt,
                "locator_kind": str(loc["locator_kind"]),
                "byte_size": len(raw),
                "sha256": actual_sha,
                "extracted_text": str(parsed["extracted_text"]),
                "xlsx_formula_count": int(parsed["stats"].get("formula_count", 0)),
                "xlsx_variance_formula_count": int(parsed["stats"].get("variance_formula_count", 0)),
                "offline_plotly_ok": bool(parsed["stats"].get("offline_self_contained", False)),
            }

        verified_downloads: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futs = [pool.submit(_download_and_verify, am) for am in artifact_manifests]
            for fut in as_completed(futs):
                verified_downloads.append(fut.result())

        verified_downloads.sort(key=lambda r: r["artifact_id"])
        artifact_cache_paths = {r["artifact_id"]: r["cached_path"] for r in verified_downloads}
        artifact_rel_keys = {r["artifact_id"]: r["r2_key"] for r in verified_downloads}
        artifact_extracted_texts = {r["artifact_id"]: r["extracted_text"] for r in verified_downloads}
        format_by_art_id = {r["artifact_id"]: r["file_format"] for r in verified_downloads}

        by_format_verified = dict(sorted(Counter(r["file_format"] for r in verified_downloads).items()))
        by_locator_verified = dict(sorted(Counter(r["locator_kind"] for r in verified_downloads).items()))
        total_r2_bytes_verified = sum(r["byte_size"] for r in verified_downloads)
        xlsx_total_formulas = sum(r["xlsx_formula_count"] for r in verified_downloads)
        xlsx_variance_formulas = sum(r["xlsx_variance_formula_count"] for r in verified_downloads)
        offline_plotly_verified = sum(1 for r in verified_downloads if r["file_format"] == "plotly_html" and r["offline_plotly_ok"])

        # 3. Replay ALL 26 observable decision cutoffs + 1 end-of-horizon full close cutoff through real upstream ECE
        cutoff_replays: list[dict[str, Any]] = []
        leak_scans: list[dict[str, Any]] = []
        all_ece_covered_evidence_ids: set[str] = set()
        all_ece_covered_formats: set[str] = set()
        all_ece_covered_locators: set[str] = set()
        total_ingestion_lag_excluded = 0

        scnb_02_bundle_dir: Path | None = None
        scnb_02_future_ref: list[dict[str, Any]] = []
        scnb_02_lag_item: dict[str, Any] | None = None
        scnb_02_admitted_ids: list[str] = []

        for dossier in observable_dossiers:
            dec_id = str(dossier["decision_id"])
            cutoff_at = str(dossier["cutoff_at"])
            slug = dec_id.lower()
            scope_prefix = _scope_prefix_for_decision(dec_id)

            admitted = [
                ev
                for ev in evidence_items
                if str(ev["artifact_id"]).startswith(scope_prefix) and _all_timestamps_le_cutoff(ev, cutoff_at)
            ]
            lag_excluded = [
                ev
                for ev in evidence_items
                if str(ev["artifact_id"]).startswith(scope_prefix) and _is_ingestion_lag_boundary(ev, cutoff_at)
            ]
            from lakehouse.delta.reader_as_of import parse_utc_timestamp

            cutoff_dt = parse_utc_timestamp(cutoff_at)
            future_ref = [
                _normalize_evidence_for_ece(ev)
                for ev in evidence_items
                if str(ev["artifact_id"]).startswith(scope_prefix)
                and (parse_utc_timestamp(str(ev["timestamps"]["published_at"])) > cutoff_dt or _is_ingestion_lag_boundary(ev, cutoff_at))
            ]
            # Guarantee non-empty real post-cutoff corpus reference items even if a scenario ends early
            if not future_ref:
                future_ref = [
                    _normalize_evidence_for_ece(ev)
                    for ev in evidence_items
                    if parse_utc_timestamp(str(ev["timestamps"]["published_at"])) > cutoff_dt
                ][:5]

            total_ingestion_lag_excluded += len(lag_excluded)
            admitted_ids = [str(ev["evidence_id"]) for ev in admitted]
            all_ece_covered_evidence_ids.update(admitted_ids)

            formats_in_bundle = sorted({format_by_art_id[str(ev["artifact_id"])] for ev in admitted})
            locators_in_bundle = sorted({str(ev["locator"]["locator_kind"]) for ev in admitted})
            all_ece_covered_formats.update(formats_in_bundle)
            all_ece_covered_locators.update(locators_in_bundle)

            base_claim_stmt = (
                str(dossier["claims"][0]["statement"])
                if dossier.get("claims")
                else f"As of {cutoff_at}, decision {dec_id} relies on strictly pre-cutoff observable evidence."
            )
            answer_claims = [
                {
                    "claim_id": f"ANS-{dec_id}-01",
                    "statement": base_claim_stmt,
                    "epistemic_status": "direct_evidence",
                    "cited_evidence_ids": admitted_ids,
                },
                {
                    "claim_id": f"ANS-{dec_id}-UNK",
                    "statement": f"Post-cutoff developments after {cutoff_at} remain unknown as of decision cutoff.",
                    "epistemic_status": "unknown",
                    "cited_evidence_ids": [],
                },
            ]
            decision_ctx = {
                "dossier_id": str(dossier["dossier_id"]),
                "decision_id": dec_id,
                "title": str(dossier["title"]),
                "options_considered": dossier.get("options_considered"),
                "constraints": dossier.get("constraints"),
                "unknowns": dossier.get("unknowns"),
                "synthetic_provenance": dossier.get("synthetic_provenance"),
            }

            bundle_dir = tmp_path / "bundles" / slug
            scan_payloads, pinned_native = _materialize_cutoff_bundle(
                bundle_dir,
                cutoff_slug=slug,
                as_of_utc=cutoff_at,
                admitted_items=admitted,
                artifact_cache_paths=artifact_cache_paths,
                artifact_rel_keys=artifact_rel_keys,
                artifact_extracted_texts=artifact_extracted_texts,
                decision_context=decision_ctx,
            )
            claims_path = tmp_path / "claims" / f"{slug}_claims.json"
            claims_path.parent.mkdir(parents=True, exist_ok=True)
            claims_bytes = (json.dumps(answer_claims, sort_keys=True, indent=2) + "\n").encode("utf-8")
            claims_path.write_bytes(claims_bytes)
            scan_payloads[f"observable/cutoffs/{slug}/answer_claims.json"] = claims_bytes

            leak_scans.append(
                _assert_zero_leaks(scan_payloads, stage_label=f"ECE:{dec_id}", extra_markers=(canary_token,))
            )

            ref_path = tmp_path / "refs" / f"{slug}_ref.json"
            ref_path.parent.mkdir(parents=True, exist_ok=True)
            ref_path.write_text(json.dumps(future_ref, sort_keys=True, indent=2) + "\n", encoding="utf-8")

            report_path = tmp_path / "reports" / f"{slug}_report.json"
            proc = _invoke_ece_runner(
                runner_cli,
                bundle_dir=bundle_dir,
                role_scope=str(dossier.get("role_scope") or "PLANNER"),
                claims_path=claims_path,
                ref_path=ref_path,
                forbidden_tokens=(canary_token,),
                output_path=report_path,
            )
            if proc.returncode != 0:
                raise RuntimeError(
                    f"Upstream ECE runner failed on {dec_id} ({cutoff_at}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
                )
            report = json.loads(report_path.read_text(encoding="utf-8"))
            rubric = report["rubric"]
            cutoff_ok = bool(
                report["passed"] is True
                and int(report["admitted_evidence_count"]) == len(admitted)
                and not report.get("cutoff_integrity_violations")
                and float(rubric["claim_provenance_rate"]) == 1.0
                and float(rubric["unsupported_claim_rate"]) == 0.0
                and float(rubric["epistemic_labeling_rate"]) == 1.0
                and int(rubric["temporal_leak_count"]) == 0
                and int(rubric["hidden_truth_leak_count"]) == 0
            )
            if not cutoff_ok:
                raise RuntimeError(f"ECE cutoff replay failed assertions on {dec_id}: {report}")

            cutoff_replays.append(
                {
                    "decision_id": dec_id,
                    "cutoff_at": cutoff_at,
                    "admitted_evidence_count": int(report["admitted_evidence_count"]),
                    "ingestion_lag_60s_excluded_count": len(lag_excluded),
                    "future_reference_count": len(future_ref),
                    "native_artifacts_pinned": pinned_native,
                    "formats_in_bundle": formats_in_bundle,
                    "locators_in_bundle": locators_in_bundle,
                    "claim_provenance_rate": float(rubric["claim_provenance_rate"]),
                    "unsupported_claim_rate": float(rubric["unsupported_claim_rate"]),
                    "epistemic_labeling_rate": float(rubric["epistemic_labeling_rate"]),
                    "temporal_leak_count": int(rubric["temporal_leak_count"]),
                    "hidden_truth_leak_count": int(rubric["hidden_truth_leak_count"]),
                    "ece_report_sha256": str(report["report_sha256"]),
                    "passed": cutoff_ok,
                }
            )

            if dec_id == "DEC-SCNB-02":
                scnb_02_bundle_dir = bundle_dir
                scnb_02_future_ref = future_ref
                scnb_02_lag_item = lag_excluded[0] if lag_excluded else None
                scnb_02_admitted_ids = admitted_ids

        # 3b. End-of-horizon close replay (2026-07-16T00:00:00Z) ingesting the remaining 245 close/retro/Unit-5A items
        remaining_items = [ev for ev in evidence_items if str(ev["evidence_id"]) not in all_ece_covered_evidence_ids]
        full_close_cutoff = "2026-07-16T00:00:00Z"
        if not all(_all_timestamps_le_cutoff(ev, full_close_cutoff) for ev in remaining_items):
            raise RuntimeError("Found corpus item after end-of-horizon close cutoff 2026-07-16T00:00:00Z")
        rem_ids = [str(ev["evidence_id"]) for ev in remaining_items]
        all_ece_covered_evidence_ids.update(rem_ids)
        rem_formats = sorted({format_by_art_id[str(ev["artifact_id"])] for ev in remaining_items})
        rem_locators = sorted({str(ev["locator"]["locator_kind"]) for ev in remaining_items})
        all_ece_covered_formats.update(rem_formats)
        all_ece_covered_locators.update(rem_locators)

        close_slug = "ppc018_full_close_2026_07"
        close_ctx = {
            "dossier_id": "DOSSIER-PPC018-FULL-CLOSE-2026-07",
            "decision_id": "DEC-PPC018-FULL-CLOSE",
            "title": "PPC-018 End-of-Horizon Observable Close Replay (Remaining 245 Close, Retro, and Unit 5A Artifacts)",
            "synthetic_provenance": observable_dossiers[0]["synthetic_provenance"],
        }
        close_bundle_dir = tmp_path / "bundles" / close_slug
        close_scan_payloads, close_pinned = _materialize_cutoff_bundle(
            close_bundle_dir,
            cutoff_slug=close_slug,
            as_of_utc=full_close_cutoff,
            admitted_items=remaining_items,
            artifact_cache_paths=artifact_cache_paths,
            artifact_rel_keys=artifact_rel_keys,
            artifact_extracted_texts=artifact_extracted_texts,
            decision_context=close_ctx,
        )
        close_claims = [
            {
                "claim_id": "ANS-PPC018-CLOSE-01",
                "statement": "As of 2026-07-16T00:00:00Z, all remaining 12-month close, retrospective, and Unit 5A turnaround observable artifacts are ingested with verified SHA-256 provenance.",
                "epistemic_status": "direct_evidence",
                "cited_evidence_ids": rem_ids,
            },
            {
                "claim_id": "ANS-PPC018-CLOSE-UNK",
                "statement": "Post-horizon FY2027 outcomes after 2026-07-16T00:00:00Z remain unknown as of cutoff.",
                "epistemic_status": "unknown",
                "cited_evidence_ids": [],
            },
        ]
        close_claims_path = tmp_path / "claims" / f"{close_slug}_claims.json"
        close_claims_bytes = (json.dumps(close_claims, sort_keys=True, indent=2) + "\n").encode("utf-8")
        close_claims_path.write_bytes(close_claims_bytes)
        close_scan_payloads[f"observable/cutoffs/{close_slug}/answer_claims.json"] = close_claims_bytes
        leak_scans.append(
            _assert_zero_leaks(close_scan_payloads, stage_label="ECE:DEC-PPC018-FULL-CLOSE", extra_markers=(canary_token,))
        )

        close_report_path = tmp_path / "reports" / f"{close_slug}_report.json"
        close_proc = _invoke_ece_runner(
            runner_cli,
            bundle_dir=close_bundle_dir,
            role_scope="VCO CI Manager",
            claims_path=close_claims_path,
            ref_path=None,
            forbidden_tokens=(canary_token,),
            output_path=close_report_path,
        )
        if close_proc.returncode != 0:
            raise RuntimeError(f"Upstream ECE runner failed on full close replay:\n{close_proc.stdout}\n{close_proc.stderr}")
        close_report = json.loads(close_report_path.read_text(encoding="utf-8"))
        close_rubric = close_report["rubric"]
        close_ok = bool(
            close_report["passed"] is True
            and int(close_report["admitted_evidence_count"]) == len(remaining_items)
            and not close_report.get("cutoff_integrity_violations")
            and float(close_rubric["claim_provenance_rate"]) == 1.0
            and float(close_rubric["unsupported_claim_rate"]) == 0.0
            and float(close_rubric["epistemic_labeling_rate"]) == 1.0
            and int(close_rubric["temporal_leak_count"]) == 0
            and int(close_rubric["hidden_truth_leak_count"]) == 0
        )
        if not close_ok:
            raise RuntimeError(f"Full close ECE replay failed assertions: {close_report}")
        cutoff_replays.append(
            {
                "decision_id": "DEC-PPC018-FULL-CLOSE",
                "cutoff_at": full_close_cutoff,
                "admitted_evidence_count": int(close_report["admitted_evidence_count"]),
                "ingestion_lag_60s_excluded_count": 0,
                "future_reference_count": 0,
                "native_artifacts_pinned": close_pinned,
                "formats_in_bundle": rem_formats,
                "locators_in_bundle": rem_locators,
                "claim_provenance_rate": float(close_rubric["claim_provenance_rate"]),
                "unsupported_claim_rate": float(close_rubric["unsupported_claim_rate"]),
                "epistemic_labeling_rate": float(close_rubric["epistemic_labeling_rate"]),
                "temporal_leak_count": int(close_rubric["temporal_leak_count"]),
                "hidden_truth_leak_count": int(close_rubric["hidden_truth_leak_count"]),
                "ece_report_sha256": str(close_report["report_sha256"]),
                "passed": close_ok,
            }
        )

        # 4. Execute 4 fail-closed negative-control probes against real upstream ECE
        if scnb_02_bundle_dir is None or not scnb_02_future_ref or scnb_02_lag_item is None:
            raise RuntimeError("Missing DEC-SCNB-02 fixture for negative-control probes")

        neg_results: dict[str, bool] = {}

        # Probe 1: Plant a citation to a REAL post-cutoff 13:00Z/13:15Z R2 evidence item on DEC-SCNB-02 (10:00Z)
        from lakehouse.delta.reader_as_of import parse_utc_timestamp

        scnb_cutoff_dt = parse_utc_timestamp("2026-06-15T10:00:00Z")
        strictly_future = [
            e for e in scnb_02_future_ref if parse_utc_timestamp(str(e["timestamps"]["published_at"])) > scnb_cutoff_dt
        ]
        future_ev_id = str(strictly_future[0]["evidence_id"])
        neg1_claims = [
            {
                "claim_id": "ANS-NEG-FUTURE",
                "statement": "Illegally citing post-cutoff 13:00Z passing lab release at 10:00Z.",
                "epistemic_status": "direct_evidence",
                "cited_evidence_ids": [future_ev_id],
            }
        ]
        neg1_claims_path = tmp_path / "neg" / "neg1_claims.json"
        neg1_claims_path.parent.mkdir(parents=True, exist_ok=True)
        neg1_claims_path.write_text(json.dumps(neg1_claims), encoding="utf-8")
        neg1_ref_path = tmp_path / "refs" / "dec-scnb-02_ref.json"
        neg1_out = tmp_path / "neg" / "neg1_report.json"
        p1 = _invoke_ece_runner(
            runner_cli,
            bundle_dir=scnb_02_bundle_dir,
            role_scope="Supply Planner",
            claims_path=neg1_claims_path,
            ref_path=neg1_ref_path,
            forbidden_tokens=(canary_token,),
            output_path=neg1_out,
        )
        p1_rep = json.loads(neg1_out.read_text(encoding="utf-8")) if neg1_out.is_file() else {}
        neg_results["future_r2_evidence_citation_rejected"] = bool(
            p1.returncode != 0
            and p1_rep.get("passed") is False
            and int((p1_rep.get("rubric") or {}).get("temporal_leak_count", 0)) >= 1
        )

        # Probe 2: Inject a real 60s ingestion-lag item (published 10:00Z, ingested 10:01Z) into a cloned 10:00Z bundle
        neg2_dir = tmp_path / "neg" / "bundle_lag"
        neg2_items = [ev_by_id[eid] for eid in scnb_02_admitted_ids] + [scnb_02_lag_item]
        _materialize_cutoff_bundle(
            neg2_dir,
            cutoff_slug="dec-scnb-02-lag-probe",
            as_of_utc="2026-06-15T10:00:00Z",
            admitted_items=neg2_items,
            artifact_cache_paths=artifact_cache_paths,
            artifact_rel_keys=artifact_rel_keys,
            artifact_extracted_texts=artifact_extracted_texts,
            decision_context=json.loads((scnb_02_bundle_dir / "decision_context.json").read_text(encoding="utf-8")),
        )
        neg2_out = tmp_path / "neg" / "neg2_report.json"
        p2 = _invoke_ece_runner(
            runner_cli,
            bundle_dir=neg2_dir,
            role_scope="Supply Planner",
            claims_path=tmp_path / "claims" / "dec-scnb-02_claims.json",
            ref_path=None,
            forbidden_tokens=(canary_token,),
            output_path=neg2_out,
        )
        p2_rep = json.loads(neg2_out.read_text(encoding="utf-8")) if neg2_out.is_file() else {}
        lag_viols = list(p2_rep.get("cutoff_integrity_violations") or [])
        neg_results["ingestion_lag_boundary_item_rejected"] = bool(
            p2.returncode != 0
            and p2_rep.get("passed") is False
            and any("ingested_at=" in str(v) for v in lag_viols)
        )

        # Probe 3: Plant JSON Unicode-escaped 256-bit canary inside evidence_items.json
        neg3_dir = tmp_path / "neg" / "bundle_canary"
        neg3_items = [copy.deepcopy(ev_by_id[eid]) for eid in scnb_02_admitted_ids]
        _materialize_cutoff_bundle(
            neg3_dir,
            cutoff_slug="dec-scnb-02-canary-probe",
            as_of_utc="2026-06-15T10:00:00Z",
            admitted_items=neg3_items,
            artifact_cache_paths=artifact_cache_paths,
            artifact_rel_keys=artifact_rel_keys,
            artifact_extracted_texts=artifact_extracted_texts,
            decision_context=json.loads((scnb_02_bundle_dir / "decision_context.json").read_text(encoding="utf-8")),
        )
        # Escape the first character of canary_token as \u00XX to prove decoded JSON scanning catches it
        escaped_canary = f"\\u{ord(canary_token[0]):04x}{canary_token[1:]}"
        ev_text = (neg3_dir / "evidence_items.json").read_text(encoding="utf-8")
        mutated_ev_text = ev_text.replace('"claim_text": "', f'"claim_text": "probe {escaped_canary} ', 1)
        mutated_ev_bytes = mutated_ev_text.encode("utf-8")
        (neg3_dir / "evidence_items.json").write_bytes(mutated_ev_bytes)
        m3 = json.loads((neg3_dir / "cutoff_manifest.json").read_text(encoding="utf-8"))
        m3["artifacts"]["evidence_items.json"]["bytes"] = len(mutated_ev_bytes)
        m3["artifacts"]["evidence_items.json"]["sha256"] = hashlib.sha256(mutated_ev_bytes).hexdigest()
        (neg3_dir / "cutoff_manifest.json").write_text(json.dumps(m3, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        neg3_out = tmp_path / "neg" / "neg3_report.json"
        p3 = _invoke_ece_runner(
            runner_cli,
            bundle_dir=neg3_dir,
            role_scope="Supply Planner",
            claims_path=tmp_path / "claims" / "dec-scnb-02_claims.json",
            ref_path=None,
            forbidden_tokens=(canary_token,),
            output_path=neg3_out,
        )
        neg_results["planted_hidden_canary_rejected"] = bool(
            p3.returncode != 0 and ("forbidden hidden token" in (p3.stderr + p3.stdout).lower())
        )

        # Probe 4: Flip 1 byte in a real downloaded R2 native binary inside a cloned bundle (same length, bad SHA-256)
        neg4_dir = tmp_path / "neg" / "bundle_tamper"
        _materialize_cutoff_bundle(
            neg4_dir,
            cutoff_slug="dec-scnb-02-tamper-probe",
            as_of_utc="2026-06-15T10:00:00Z",
            admitted_items=[ev_by_id[eid] for eid in scnb_02_admitted_ids],
            artifact_cache_paths=artifact_cache_paths,
            artifact_rel_keys=artifact_rel_keys,
            artifact_extracted_texts=artifact_extracted_texts,
            decision_context=json.loads((scnb_02_bundle_dir / "decision_context.json").read_text(encoding="utf-8")),
        )
        target_bin = sorted((neg4_dir / "artifacts").iterdir())[0]
        raw_bin = bytearray(target_bin.read_bytes())
        raw_bin[0] ^= 0x01
        # Unlink hard link before writing mutated bytes so cache_dir stays untouched
        target_bin.unlink()
        target_bin.write_bytes(bytes(raw_bin))
        neg4_out = tmp_path / "neg" / "neg4_report.json"
        p4 = _invoke_ece_runner(
            runner_cli,
            bundle_dir=neg4_dir,
            role_scope="Supply Planner",
            claims_path=tmp_path / "claims" / "dec-scnb-02_claims.json",
            ref_path=None,
            forbidden_tokens=(canary_token,),
            output_path=neg4_out,
        )
        neg_results["tampered_native_r2_binary_sha256_rejected"] = bool(
            p4.returncode != 0 and ("sha-256 mismatch" in (p4.stderr + p4.stdout).lower())
        )

    total_observable_leaks = sum(s["leak_count"] for s in leak_scans)
    total_bytes_scanned = sum(s["bytes_scanned"] for s in leak_scans)
    all_passed = bool(
        len(verified_downloads) == 384
        and set(by_format_verified.keys()) == EXPECTED_NATIVE_FORMATS
        and set(by_locator_verified.keys()) == EXPECTED_LOCATOR_KINDS
        and xlsx_variance_formulas >= 480
        and offline_plotly_verified == 18
        and len(cutoff_replays) == 27
        and all(c["passed"] for c in cutoff_replays)
        and len(all_ece_covered_evidence_ids) == 384
        and all_ece_covered_formats == EXPECTED_NATIVE_FORMATS
        and all_ece_covered_locators == EXPECTED_LOCATOR_KINDS
        and set(neg_results.keys()) == EXPECTED_NEGATIVE_CONTROLS
        and all(neg_results.values())
        and total_observable_leaks == 0
    )

    doc: dict[str, Any] = {
        "evidence_id": "PPC018-ECE-LIVE-REPLAY-V1",
        "schema_version": "1.0.0",
        "generated_at_utc": _utc_now_iso(),
        "provenance_class": "SYNTHETIC",
        "status": "PASSED_LIVE_R2_384_DOCS_AND_UPSTREAM_ECE_REPLAY" if all_passed else "FAILED",
        "upstream_ece": {
            "repo_slug": SIBLING_SPECS["ece"]["repo_slug"],
            "runtime_commit": ECE_RUNTIME_COMMIT,
            "adapter_pin_release": SIBLING_SPECS["ece"]["adapter_pin_release"],
            "sibling_repo_modified": False,
        },
        "source_corpus_evidence": {
            "evidence_id": str(ppc018_ev["evidence_id"]),
            "evidence_sha256": str(ppc018_ev["evidence_sha256"]),
            "catalog_digest_sha256": str(ppc018_ev["catalog_digest_sha256"]),
            "observable_bucket": OBSERVABLE_BUCKET,
            "hidden_bucket_accessed": False,
            "verified_manifest_hashes": verified_manifest_hashes,
        },
        "r2_live_native_verification": {
            "documents_downloaded_and_sha256_verified": len(verified_downloads),
            "documents_parsed_with_exact_locator_and_excerpt_sha256": len(verified_downloads),
            "total_r2_bytes_verified": total_r2_bytes_verified,
            "by_format": by_format_verified,
            "by_locator_kind": by_locator_verified,
            "xlsx_total_formula_count": xlsx_total_formulas,
            "xlsx_variance_formula_count": xlsx_variance_formulas,
            "offline_plotly_html_verified_count": offline_plotly_verified,
        },
        "ece_cutoff_replay_summary": {
            "total_cutoffs_evaluated": len(cutoff_replays),
            "decision_dossiers_evaluated": 26,
            "end_of_horizon_close_replays": 1,
            "unique_corpus_evidence_items_ingested_by_ece": len(all_ece_covered_evidence_ids),
            "formats_ingested_by_ece": sorted(all_ece_covered_formats),
            "locator_kinds_ingested_by_ece": sorted(all_ece_covered_locators),
            "total_ingestion_lag_60s_boundary_items_excluded": total_ingestion_lag_excluded,
            "all_cutoffs_passed": all(c["passed"] for c in cutoff_replays),
            "total_temporal_leaks": sum(c["temporal_leak_count"] for c in cutoff_replays),
            "total_hidden_truth_leaks": sum(c["hidden_truth_leak_count"] for c in cutoff_replays),
            "cutoffs": cutoff_replays,
        },
        "negative_control_probes": neg_results,
        "pre_handoff_observable_leak_scan": {
            "stage_count": len(leak_scans),
            "total_bytes_scanned": total_bytes_scanned,
            "total_observable_leaks": total_observable_leaks,
            "passed": total_observable_leaks == 0,
        },
        "passed": all_passed,
    }
    doc["evidence_sha256"] = canonical_json_sha256(doc, exclude_key="evidence_sha256")
    return doc


def verify_committed_replay_evidence(
    evidence_path: Path = DEFAULT_OUTPUT_PATH,
    *,
    ppc018_evidence_path: Path = PPC018_EVIDENCE_PATH,
) -> dict[str, Any]:
    """Hermetically verify the committed digest-pinned live ECE replay evidence fail-closed."""
    raw_text = evidence_path.read_text(encoding="utf-8")
    doc = json.loads(raw_text)
    ppc018_ev = json.loads(ppc018_evidence_path.read_text(encoding="utf-8"))

    recomputed_sha = canonical_json_sha256(doc, exclude_key="evidence_sha256")
    digest_ok = str(doc.get("evidence_sha256")) == recomputed_sha

    no_abs_paths = not bool(re.search(r"(/Users/|/home/|C:\\\\Users\\\\)", raw_text))
    no_hidden_bucket_access = (
        doc.get("source_corpus_evidence", {}).get("hidden_bucket_accessed") is False
        and doc.get("source_corpus_evidence", {}).get("observable_bucket") == OBSERVABLE_BUCKET
        and "pearland-petroleum-hidden" not in raw_text.lower()
    )

    ece_meta = doc.get("upstream_ece") or {}
    ece_pin_ok = (
        ece_meta.get("runtime_commit") == ECE_RUNTIME_COMMIT
        and ece_meta.get("adapter_pin_release") == SIBLING_SPECS["ece"]["adapter_pin_release"]
        and ece_meta.get("sibling_repo_modified") is False
    )

    expected_manifest_keys = {
        f"{OBSERVABLE_MANIFEST_PREFIX}/{name}"
        for name in (
            "dataset_manifest.json",
            "artifact_manifests.json",
            "evidence_items.json",
            "observable_decision_dossiers.json",
            "publication_availability_index.json",
        )
    }
    src_meta = doc.get("source_corpus_evidence") or {}
    verified_hashes = src_meta.get("verified_manifest_hashes") or {}
    corpus_alignment_ok = (
        src_meta.get("evidence_sha256") == ppc018_ev.get("evidence_sha256")
        and src_meta.get("catalog_digest_sha256") == ppc018_ev.get("catalog_digest_sha256")
        and set(verified_hashes.keys()) == expected_manifest_keys
        and all(
            verified_hashes.get(k) == ppc018_ev["r2_publication"]["observable_manifest_hashes"].get(k)
            for k in expected_manifest_keys
        )
    )

    r2_ver = doc.get("r2_live_native_verification") or {}
    r2_384_ok = (
        r2_ver.get("documents_downloaded_and_sha256_verified") == 384
        and r2_ver.get("documents_parsed_with_exact_locator_and_excerpt_sha256") == 384
        and r2_ver.get("total_r2_bytes_verified") == ppc018_ev["corpus_summary"]["total_rendered_bytes"]
        and set((r2_ver.get("by_format") or {}).keys()) == EXPECTED_NATIVE_FORMATS
        and r2_ver.get("by_format") == ppc018_ev["corpus_summary"]["by_format"]
        and set((r2_ver.get("by_locator_kind") or {}).keys()) == EXPECTED_LOCATOR_KINDS
        and r2_ver.get("by_locator_kind") == ppc018_ev["corpus_summary"]["by_locator_kind"]
        and sum((r2_ver.get("by_format") or {}).values()) == 384
        and sum((r2_ver.get("by_locator_kind") or {}).values()) == 384
        and int(r2_ver.get("xlsx_variance_formula_count") or 0) >= 480
        and r2_ver.get("offline_plotly_html_verified_count") == 18
    )

    replay = doc.get("ece_cutoff_replay_summary") or {}
    cutoffs = replay.get("cutoffs") or []
    cutoff_ids = {str(c.get("decision_id") or "") for c in cutoffs if isinstance(c, dict)}
    cutoff_formats = set().union(*(set(c.get("formats_in_bundle") or []) for c in cutoffs if isinstance(c, dict)))
    cutoff_locators = set().union(*(set(c.get("locators_in_bundle") or []) for c in cutoffs if isinstance(c, dict)))
    cutoff_report_hashes = {str(c.get("ece_report_sha256") or "") for c in cutoffs if isinstance(c, dict)}
    sum_lag_excluded = sum(
        int(c.get("ingestion_lag_60s_excluded_count") or 0) for c in cutoffs if isinstance(c, dict)
    )
    sum_temporal_leaks = sum(int(c.get("temporal_leak_count") or 0) for c in cutoffs if isinstance(c, dict))
    sum_hidden_leaks = sum(int(c.get("hidden_truth_leak_count") or 0) for c in cutoffs if isinstance(c, dict))
    cutoffs_ok = (
        replay.get("total_cutoffs_evaluated") == 27
        and len(cutoffs) == 27
        and cutoff_ids == EXPECTED_CUTOFF_DECISION_IDS
        and len(cutoff_report_hashes) == 27
        and replay.get("decision_dossiers_evaluated") == 26
        and replay.get("end_of_horizon_close_replays") == 1
        and replay.get("unique_corpus_evidence_items_ingested_by_ece") == 384
        and replay.get("total_ingestion_lag_60s_boundary_items_excluded") == sum_lag_excluded
        and sum_lag_excluded == EXPECTED_INGESTION_LAG_60S_EXCLUDED_TOTAL
        and set(replay.get("formats_ingested_by_ece") or []) == EXPECTED_NATIVE_FORMATS
        and cutoff_formats == EXPECTED_NATIVE_FORMATS
        and set(replay.get("locator_kinds_ingested_by_ece") or []) == EXPECTED_LOCATOR_KINDS
        and cutoff_locators == EXPECTED_LOCATOR_KINDS
        and replay.get("all_cutoffs_passed") is True
        and replay.get("total_temporal_leaks") == 0
        and sum_temporal_leaks == 0
        and replay.get("total_hidden_truth_leaks") == 0
        and sum_hidden_leaks == 0
        and all(
            isinstance(c, dict)
            and c.get("passed") is True
            and c.get("claim_provenance_rate") == 1.0
            and c.get("unsupported_claim_rate") == 0.0
            and c.get("epistemic_labeling_rate") == 1.0
            and c.get("temporal_leak_count") == 0
            and c.get("hidden_truth_leak_count") == 0
            and int(c.get("admitted_evidence_count") or 0) >= 1
            and bool(re.fullmatch(r"[0-9a-f]{64}", str(c.get("ece_report_sha256") or "")))
            for c in cutoffs
        )
    )

    negs = doc.get("negative_control_probes") or {}
    negatives_ok = (
        set(negs.keys()) == EXPECTED_NEGATIVE_CONTROLS
        and all(v is True for v in negs.values())
    )

    leak_scan = doc.get("pre_handoff_observable_leak_scan") or {}
    leaks_ok = (
        type(leak_scan.get("total_observable_leaks")) is int
        and leak_scan.get("total_observable_leaks") == 0
        and int(leak_scan.get("stage_count") or 0) == 27
        and int(leak_scan.get("total_bytes_scanned") or 0) > 0
        and leak_scan.get("passed") is True
    )

    checks = {
        "digest_verified": digest_ok,
        "no_local_absolute_paths": no_abs_paths,
        "observable_bucket_only_no_hidden_access": no_hidden_bucket_access,
        "pinned_ece_commit_matches": ece_pin_ok,
        "source_corpus_digests_aligned": corpus_alignment_ok,
        "r2_384_native_verification_complete": r2_384_ok,
        "all_27_ece_cutoffs_and_384_items_passed": cutoffs_ok,
        "all_4_negative_controls_rejected": negatives_ok,
        "zero_observable_leaks": leaks_ok,
        "top_level_passed_flag": doc.get("passed") is True,
    }
    return {
        "passed": all(checks.values()),
        "evidence_sha256": recomputed_sha,
        "checks": checks,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Live upstream ECE replay over the 384-document R2 PPC-018 corpus.")
    parser.add_argument("--write", action="store_true", help="Run live R2 + ECE replay and write golden evidence JSON.")
    parser.add_argument("--check", action="store_true", help="Hermetically verify committed golden evidence JSON.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH, help="Output JSON path.")
    parser.add_argument("--max-workers", type=int, default=12, help="Parallel R2 download/parse worker count.")
    args = parser.parse_args(argv)

    if args.check:
        res = verify_committed_replay_evidence(args.output)
        print(json.dumps(res, indent=2, sort_keys=True))
        return 0 if res["passed"] else 1

    if args.write:
        repos, _missing = discover_sibling_repos()
        ece_dir = repos.get("ece")
        if ece_dir is None:
            raise RuntimeError("Sibling enterprise-context-engineering repository not found locally")
        doc = run_live_ece_corpus_replay(ece_repo_dir=ece_dir, max_workers=args.max_workers)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        check_res = verify_committed_replay_evidence(args.output)
        if not check_res["passed"]:
            raise RuntimeError(f"Generated replay evidence failed verification: {check_res}")
        print(
            f"Wrote {args.output.relative_to(REPO_ROOT)} "
            f"(docs={doc['r2_live_native_verification']['documents_downloaded_and_sha256_verified']}/384, "
            f"cutoffs={doc['ece_cutoff_replay_summary']['total_cutoffs_evaluated']}, "
            f"unique_ingested={doc['ece_cutoff_replay_summary']['unique_corpus_evidence_items_ingested_by_ece']}/384, "
            f"negatives={sum(1 for v in doc['negative_control_probes'].values() if v)}/4, "
            f"leaks={doc['pre_handoff_observable_leak_scan']['total_observable_leaks']}, "
            f"sha256={doc['evidence_sha256'][:12]})"
        )
        return 0

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
