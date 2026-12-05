#!/usr/bin/env python3
"""ADR-0081 Step 4: Additive observable R2 upload and read-back verification for Unit 5A TAR documents.

Publishes ONLY the 10 additive Stage 1 (2025 lookback `DOC-PDF-04`) and Stage 3 (TAR-5A-2028
`DOC-PDF-01..03, 05`, `DOC-EML-01..04`, `DOC-CSV-01`) observable synthetic documents to
`raw/documents/unit5a_tar/v1.0.0/<filename>` inside `pearland-petroleum-corp` using ONLY
`~/.config/ppc/r2-standard.env` (never reading `r2-hidden.env`, never touching frozen `PPC-018`
prefixes, and proving HTTP 403 denial for reads, lists, and writes against
`pearland-petroleum-hidden`).

Before uploading any byte:
  1. Verifies every file's byte size and SHA-256 against the committed Step 3 bundle evidence
     (`fixtures/golden/unit5a_bundle_ice_ece_proof_evidence.json`).
  2. Scans every file via `_scan_unit5a_file_for_leaks` (`scan_observable_bytes_v2`, including
     decompressed non-font PDF streams) and fails closed if any leak is found.

After uploading:
  3. Reconciles `raw/documents/unit5a_tar/v1.0.0/` so ONLY the exact 10 expected keys exist,
     checking any `delete_objects` response `Errors` explicitly.
  4. Reads back every object live from `pearland-petroleum-corp` and verifies byte-for-byte
     SHA-256 parity against both the local source file and Step 3 `bundle_files`.
  5. Proves strict two-bucket isolation (ADR-0057) by verifying `r2-standard.env` receives
     HTTP 403 (`AccessDenied`) on `head_bucket`, `list_objects_v2`, and a denied `put_object`
     probe against `pearland-petroleum-hidden`.

Writes the digest-verified receipt to `fixtures/golden/unit5a_r2_upload_receipt.json`.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any

from botocore.exceptions import ClientError

from evaluations.unit5a_bundle_proof import (
    DEFAULT_EVIDENCE_PATH as STEP3_EVIDENCE_PATH,
    discover_tar_repo,
    verify_committed_evidence as verify_step3_evidence,
)
from evaluations.v2_boundary_audit import v2_forbidden_observable_markers
from evaluations.wp7a_sibling_runtime_interop import canonical_json_sha256
from generators.public_ingest import load_env_file, make_r2_client
from generators.unit5a_ot_context_bundle import (
    OBSERVABLE_BUCKET,
    STANDARD_R2_ENV_PATH,
    TAR_STAGE1_STAGE3_SPECS,
    UNIT5A_TAR_R2_PREFIX,
    _scan_unit5a_file_for_leaks,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
HIDDEN_BUCKET = "pearland-petroleum-hidden"
HIDDEN_PROBE_KEY = "evaluation/hidden/_probe/adr0081_step4_denied_write_check.txt"
DEFAULT_RECEIPT_PATH = REPO_ROOT / "fixtures" / "golden" / "unit5a_r2_upload_receipt.json"
EXPECTED_SCHEMA_VERSION = "1.0.0"
EXPECTED_ADDITIVE_DOC_COUNT = 10
EXPECTED_GOVERNING_ADRS = ["ADR-0057", "ADR-0079", "ADR-0081"]
EXPECTED_CREDENTIAL_SOURCE = "~/.config/ppc/r2-standard.env"
EXPECTED_RAW_V2_FILES = 5
EXPECTED_CONTAINER_V2_FILES = 5
EXPECTED_TIMESTAMP_BASIS_NOTE = (
    "uploaded_at_utc is the wall-clock UTC time of R2 publication; logical document "
    "dates and cutoffs live in unit5a-v1/context/timeline-crosswalk.json."
)
EXPECTED_TOP_LEVEL_KEYS = {
    "schema_version",
    "provenance_class",
    "governing_adrs",
    "r2_bucket",
    "r2_prefix",
    "hidden_bucket",
    "uploaded_at_utc",
    "timestamp_basis_note",
    "step3_evidence_sha256",
    "uploaded_count",
    "total_bytes",
    "prefix_reconciled_exact_10_keys",
    "leak_scan",
    "hidden_bucket_isolation_proof",
    "uploaded_objects",
    "passed",
    "evidence_sha256",
}
EXPECTED_OBJECT_KEYS = {
    "artifact_id",
    "stage",
    "filename",
    "bundle_relpath",
    "media_type",
    "byte_size",
    "sha256",
    "readback_sha256",
    "readback_verified",
    "etag",
}

# Explicit 1:1 binding between each additive TAR artifact ID and its filename so CI verification
# binds key, artifact_id, filename, bundle_relpath, stage, and media_type without needing TAR.
EXPECTED_FILENAME_BY_ARTIFACT_ID: dict[str, str] = {
    "DOC-PDF-04": "lookback-2025-unit5a-phase7.pdf",
    "DOC-PDF-01": "memo-wm3-catalyst-eor-r5101-r5102.pdf",
    "DOC-PDF-02": "report-e5101-exchanger-fouling-ep.pdf",
    "DOC-PDF-03": "brief-api510-inspection-d5102-a5101-c5102.pdf",
    "DOC-PDF-05": "minutes-drb-scope-challenge-tar5a.pdf",
    "DOC-EML-01": "email-01-c5101-nozzle-n3-late-add.eml",
    "DOC-EML-02": "email-02-k5101-dry-gas-seal-late-add.eml",
    "DOC-EML-03": "email-03-online-executable-downtime-reject.eml",
    "DOC-EML-04": "email-04-d5102-late-capital-missing-ifc.eml",
    "DOC-CSV-01": "unit-5a-master-blinds-list.csv",
}
EXPECTED_ARTIFACT_ID_BY_FILENAME: dict[str, str] = {
    fname: aid for aid, fname in EXPECTED_FILENAME_BY_ARTIFACT_ID.items()
}


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _guard_standard_env_only(r2_env_path: Path) -> dict[str, str]:
    resolved = r2_env_path.expanduser().resolve()
    if "hidden" in resolved.name.lower():
        raise ValueError(f"Refusing to load hidden R2 credentials: {resolved}")
    if not resolved.is_file():
        raise FileNotFoundError(f"Missing observable R2 env file: {resolved}")
    env = load_env_file(resolved)
    bucket = str(env.get("R2_BUCKET", OBSERVABLE_BUCKET))
    if bucket != OBSERVABLE_BUCKET:
        raise ValueError(f"Expected observable bucket {OBSERVABLE_BUCKET!r}, got {bucket!r}")
    return env


def _prove_hidden_bucket_denied(std_client: Any, *, include_write_probe: bool = False) -> dict[str, Any]:
    """Prove r2-standard.env receives HTTP 403 AccessDenied on pearland-petroleum-hidden."""
    ops: list[tuple[str, str, set[str], Any]] = [
        ("head_bucket_http_status", "head_bucket_error_code", {"403", "AccessDenied", "Forbidden"}, lambda: std_client.head_bucket(Bucket=HIDDEN_BUCKET)),
        ("list_objects_http_status", "list_objects_error_code", {"AccessDenied", "403", "Forbidden"}, lambda: std_client.list_objects_v2(Bucket=HIDDEN_BUCKET, MaxKeys=1)),
    ]
    if include_write_probe:
        ops.append(
            (
                "put_object_http_status",
                "put_object_error_code",
                {"AccessDenied", "403", "Forbidden"},
                lambda: std_client.put_object(
                    Bucket=HIDDEN_BUCKET,
                    Key=HIDDEN_PROBE_KEY,
                    Body=b"denied-write-probe",
                    ContentType="text/plain",
                ),
            )
        )
    out: dict[str, Any] = {
        "credential_source": EXPECTED_CREDENTIAL_SOURCE,
        "hidden_bucket": HIDDEN_BUCKET,
    }
    for status_key, code_key, allowed_codes, fn in ops:
        try:
            fn()
        except ClientError as exc:
            status = int(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0))
            err_code = str(exc.response.get("Error", {}).get("Code", ""))
            if status != 403 or err_code not in allowed_codes:
                raise RuntimeError(
                    f"Expected HTTP 403 ({sorted(allowed_codes)}) on {HIDDEN_BUCKET} {status_key}, "
                    f"got status={status} code={err_code!r}: {exc}"
                ) from exc
            out[status_key] = status
            out[code_key] = err_code
        else:
            raise RuntimeError(f"SECURITY FAILURE: r2-standard.env unexpectedly succeeded on {HIDDEN_BUCKET} {status_key}")
    if include_write_probe:
        out["denied_write_probe_key"] = HIDDEN_PROBE_KEY
        out["hidden_bucket_write_denied_http_403"] = True
    return out


def _collect_expected_additive_docs(
    step3_evidence: dict[str, Any],
    tar_repo_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Return the exact 10 expected Stage 1 + Stage 3 documents bound to Step 3 evidence and TAR_STAGE1_STAGE3_SPECS."""
    if set(EXPECTED_FILENAME_BY_ARTIFACT_ID.keys()) != set(TAR_STAGE1_STAGE3_SPECS.keys()):
        raise ValueError("EXPECTED_FILENAME_BY_ARTIFACT_ID disagrees with TAR_STAGE1_STAGE3_SPECS")

    bundle_files = dict(step3_evidence.get("bundle_files", {}))
    tar_docs_by_id: dict[str, dict[str, Any]] = {}
    if tar_repo_dir is not None:
        idx_path = tar_repo_dir / "data" / "scenario" / "documents" / "index.json"
        if not idx_path.is_file():
            raise FileNotFoundError(f"Missing TAR documents index: {idx_path}")
        idx_doc = json.loads(idx_path.read_text(encoding="utf-8"))
        tar_docs_by_id = {str(d["id"]): dict(d) for d in idx_doc.get("documents", [])}
        for aid, expected_fname in EXPECTED_FILENAME_BY_ARTIFACT_ID.items():
            if aid not in tar_docs_by_id or str(tar_docs_by_id[aid]["filename"]) != expected_fname:
                raise ValueError(f"TAR index mismatch for {aid}: expected filename {expected_fname!r}")

    additive_entries = sorted(
        (rel, meta)
        for rel, meta in bundle_files.items()
        if rel.startswith("context/documents/") and not rel.startswith("context/documents/art-u5a-")
    )
    if len(additive_entries) != EXPECTED_ADDITIVE_DOC_COUNT:
        raise ValueError(
            f"Expected {EXPECTED_ADDITIVE_DOC_COUNT} additive TAR documents in Step 3 evidence, found {len(additive_entries)}"
        )

    out: list[dict[str, Any]] = []
    for rel, meta in additive_entries:
        filename = Path(rel).name
        doc_id = EXPECTED_ARTIFACT_ID_BY_FILENAME.get(filename)
        if doc_id is None:
            raise ValueError(f"Unexpected additive TAR filename {filename!r} in Step 3 bundle_files")
        spec = TAR_STAGE1_STAGE3_SPECS[doc_id]
        out.append(
            {
                "artifact_id": doc_id,
                "filename": filename,
                "bundle_relpath": rel,
                "r2_key": f"{UNIT5A_TAR_R2_PREFIX}/{filename}",
                "media_type": str(spec["media_type"]),
                "stage": int(spec["stage"]),
                "expected_bytes": int(meta["bytes"]),
                "expected_sha256": str(meta["sha256"]),
            }
        )
    return out


def publish_unit5a_additive_docs_to_r2(
    *,
    tar_repo_dir: Path | None = None,
    r2_env_path: Path = STANDARD_R2_ENV_PATH,
    step3_evidence_path: Path = STEP3_EVIDENCE_PATH,
    receipt_path: Path | None = DEFAULT_RECEIPT_PATH,
) -> dict[str, Any]:
    """Scan, upload, reconcile, and read-back-verify all 10 additive Unit 5A TAR docs in observable R2."""
    step3_ev = verify_step3_evidence(step3_evidence_path)
    tar_dir = tar_repo_dir or discover_tar_repo()
    if tar_dir is None:
        raise FileNotFoundError("Could not locate tar-twin-frozen-worklist-demo repository")
    docs_dir = tar_dir / "data" / "scenario" / "documents"

    env = _guard_standard_env_only(r2_env_path)
    std_client = make_r2_client(env)
    std_bucket = str(env.get("R2_BUCKET", OBSERVABLE_BUCKET))

    expected_docs = _collect_expected_additive_docs(step3_ev, tar_repo_dir=tar_dir)
    markers = tuple(v2_forbidden_observable_markers())

    raw_v2_files = 0
    container_v2_files = 0
    local_payloads: dict[str, bytes] = {}
    for entry in expected_docs:
        fpath = docs_dir / entry["filename"]
        if not fpath.is_file():
            raise FileNotFoundError(f"Missing additive TAR document: {fpath}")
        raw = fpath.read_bytes()
        sha = _sha256_bytes(raw)
        if len(raw) != entry["expected_bytes"] or sha != entry["expected_sha256"]:
            raise ValueError(
                f"Local file {entry['filename']} ({len(raw)} bytes, {sha}) disagrees with Step 3 evidence "
                f"({entry['expected_bytes']} bytes, {entry['expected_sha256']})"
            )
        hits, mode = _scan_unit5a_file_for_leaks(fpath, markers=markers)
        if hits:
            raise ValueError(f"Observable leak detected in {entry['filename']} before upload: {hits}")
        if mode == "raw_bytes_v2":
            raw_v2_files += 1
        elif mode == "decompressed_container_v2":
            container_v2_files += 1
        else:
            raise ValueError(f"Unexpected leak scan mode {mode!r} for {entry['filename']}")
        local_payloads[entry["r2_key"]] = raw

    if raw_v2_files != EXPECTED_RAW_V2_FILES or container_v2_files != EXPECTED_CONTAINER_V2_FILES:
        raise ValueError(
            f"Unexpected leak-scan mode split: raw={raw_v2_files}, container={container_v2_files} "
            f"(expected {EXPECTED_RAW_V2_FILES}/{EXPECTED_CONTAINER_V2_FILES})"
        )

    # Upload all 10 additive objects under raw/documents/unit5a_tar/v1.0.0/ ONLY
    for entry in expected_docs:
        key = entry["r2_key"]
        raw = local_payloads[key]
        std_client.put_object(
            Bucket=std_bucket,
            Key=key,
            Body=raw,
            ContentType=entry["media_type"],
            Metadata={
                "artifact-id": str(entry["artifact_id"]),
                "sha256": entry["expected_sha256"],
                "bundle-version": "unit5a-v1",
                "provenance": "SYNTHETIC",
            },
        )

    # Reconcile prefix raw/documents/unit5a_tar/v1.0.0/ so zero stale objects remain under this prefix
    prefix_slash = f"{UNIT5A_TAR_R2_PREFIX}/"
    expected_keys = {entry["r2_key"] for entry in expected_docs}
    paginator = std_client.get_paginator("list_objects_v2")
    existing_keys: set[str] = set()
    for page in paginator.paginate(Bucket=std_bucket, Prefix=prefix_slash):
        for obj in page.get("Contents") or []:
            existing_keys.add(str(obj["Key"]))
    stale_keys = sorted(existing_keys - expected_keys)
    if stale_keys:
        del_resp = std_client.delete_objects(
            Bucket=std_bucket,
            Delete={"Objects": [{"Key": k} for k in stale_keys], "Quiet": True},
        )
        del_errors = list(del_resp.get("Errors") or [])
        if del_errors:
            raise RuntimeError(f"Failed to delete stale keys under {prefix_slash}: {del_errors}")
    final_keys: set[str] = set()
    for page in paginator.paginate(Bucket=std_bucket, Prefix=prefix_slash):
        for obj in page.get("Contents") or []:
            final_keys.add(str(obj["Key"]))
    if final_keys != expected_keys:
        raise RuntimeError(
            f"Prefix {prefix_slash} key mismatch after reconcile: {sorted(final_keys)} vs {sorted(expected_keys)}"
        )

    # Live read-back verification of all 10 uploaded objects
    uploaded_objects: dict[str, dict[str, Any]] = {}
    total_bytes = 0
    for entry in expected_docs:
        key = entry["r2_key"]
        resp = std_client.get_object(Bucket=std_bucket, Key=key)
        rb_bytes = resp["Body"].read()
        rb_sha = _sha256_bytes(rb_bytes)
        if len(rb_bytes) != entry["expected_bytes"] or rb_sha != entry["expected_sha256"]:
            raise RuntimeError(
                f"R2 read-back mismatch on {key}: got {len(rb_bytes)} bytes / {rb_sha}, "
                f"expected {entry['expected_bytes']} bytes / {entry['expected_sha256']}"
            )
        etag = str(resp.get("ETag", "")).strip('"')
        if not etag:
            raise RuntimeError(f"Empty ETag returned on read-back for {key}")
        total_bytes += len(rb_bytes)
        uploaded_objects[key] = {
            "artifact_id": str(entry["artifact_id"]),
            "stage": int(entry["stage"]),
            "filename": entry["filename"],
            "bundle_relpath": entry["bundle_relpath"],
            "media_type": str(entry["media_type"]),
            "byte_size": len(rb_bytes),
            "sha256": entry["expected_sha256"],
            "readback_sha256": rb_sha,
            "readback_verified": True,
            "etag": etag,
        }

    hidden_proof = _prove_hidden_bucket_denied(std_client, include_write_probe=True)

    receipt: dict[str, Any] = {
        "schema_version": EXPECTED_SCHEMA_VERSION,
        "provenance_class": "DERIVED",
        "governing_adrs": list(EXPECTED_GOVERNING_ADRS),
        "r2_bucket": std_bucket,
        "r2_prefix": prefix_slash,
        "hidden_bucket": HIDDEN_BUCKET,
        "uploaded_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "timestamp_basis_note": EXPECTED_TIMESTAMP_BASIS_NOTE,
        "step3_evidence_sha256": str(step3_ev["evidence_sha256"]),
        "uploaded_count": len(uploaded_objects),
        "total_bytes": total_bytes,
        "prefix_reconciled_exact_10_keys": True,
        "leak_scan": {
            "scanner": "scan_observable_bytes_v2",
            "scanned_files": len(expected_docs),
            "raw_byte_v2_files": raw_v2_files,
            "decompressed_container_v2_files": container_v2_files,
            "leaks": 0,
        },
        "hidden_bucket_isolation_proof": hidden_proof,
        "uploaded_objects": uploaded_objects,
        "passed": True,
    }
    receipt["evidence_sha256"] = canonical_json_sha256(receipt)

    if receipt_path is not None:
        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        receipt_path.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return receipt


def verify_live_r2_readback(
    *,
    receipt_path: Path = DEFAULT_RECEIPT_PATH,
    r2_env_path: Path = STANDARD_R2_ENV_PATH,
) -> dict[str, Any]:
    """Read-only live R2 verification: confirms all 10 keys, exact SHA-256 read-back, and HTTP 403 on hidden bucket."""
    receipt = verify_committed_receipt(receipt_path)
    env = _guard_standard_env_only(r2_env_path)
    std_client = make_r2_client(env)
    std_bucket = str(env.get("R2_BUCKET", OBSERVABLE_BUCKET))

    prefix_slash = f"{UNIT5A_TAR_R2_PREFIX}/"
    paginator = std_client.get_paginator("list_objects_v2")
    live_keys: set[str] = set()
    for page in paginator.paginate(Bucket=std_bucket, Prefix=prefix_slash):
        for obj in page.get("Contents") or []:
            live_keys.add(str(obj["Key"]))
    expected_keys = set(receipt["uploaded_objects"].keys())
    if live_keys != expected_keys:
        raise ValueError(f"Live R2 prefix {prefix_slash} keys {sorted(live_keys)} != expected {sorted(expected_keys)}")

    for key, meta in sorted(receipt["uploaded_objects"].items()):
        raw = std_client.get_object(Bucket=std_bucket, Key=key)["Body"].read()
        sha = _sha256_bytes(raw)
        if len(raw) != int(meta["byte_size"]) or sha != str(meta["sha256"]):
            raise ValueError(f"Live R2 read-back drift on {key}: {len(raw)} bytes / {sha}")

    hidden_proof = _prove_hidden_bucket_denied(std_client, include_write_probe=False)
    return {
        "verified_keys": len(expected_keys),
        "total_bytes": int(receipt["total_bytes"]),
        "hidden_bucket_isolation_proof": hidden_proof,
        "passed": True,
    }


def verify_committed_receipt(
    receipt_path: Path = DEFAULT_RECEIPT_PATH,
    step3_evidence_path: Path = STEP3_EVIDENCE_PATH,
) -> dict[str, Any]:
    """CI-safe verification of the committed Step 4 R2 upload receipt against Step 3 bundle evidence."""
    if not receipt_path.is_file():
        raise FileNotFoundError(f"Missing Step 4 R2 upload receipt: {receipt_path}")
    raw = json.loads(receipt_path.read_text(encoding="utf-8"))
    if set(raw.keys()) != EXPECTED_TOP_LEVEL_KEYS:
        raise ValueError(f"Unexpected top-level keys in receipt: {sorted(set(raw.keys()) ^ EXPECTED_TOP_LEVEL_KEYS)}")
    recorded_sha = str(raw.get("evidence_sha256", ""))
    body = {k: v for k, v in raw.items() if k != "evidence_sha256"}
    actual_sha = canonical_json_sha256(body)
    if recorded_sha != actual_sha:
        raise ValueError(f"Step 4 receipt digest mismatch: recorded={recorded_sha} actual={actual_sha}")

    if raw.get("passed") is not True:
        raise ValueError("Step 4 R2 upload receipt has passed != true")
    if raw.get("schema_version") != EXPECTED_SCHEMA_VERSION:
        raise ValueError(f"Unexpected schema_version in receipt: {raw.get('schema_version')!r}")
    if raw.get("timestamp_basis_note") != EXPECTED_TIMESTAMP_BASIS_NOTE:
        raise ValueError("Unexpected timestamp_basis_note in receipt")
    try:
        datetime.strptime(str(raw.get("uploaded_at_utc", "")), "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise ValueError(f"Invalid uploaded_at_utc in receipt: {raw.get('uploaded_at_utc')!r}") from exc
    if raw.get("provenance_class") != "DERIVED":
        raise ValueError(f"Unexpected provenance_class in receipt: {raw.get('provenance_class')!r}")
    if raw.get("governing_adrs") != EXPECTED_GOVERNING_ADRS:
        raise ValueError(f"Unexpected governing_adrs in receipt: {raw.get('governing_adrs')!r}")
    if raw.get("r2_bucket") != OBSERVABLE_BUCKET:
        raise ValueError(f"Unexpected R2 bucket in receipt: {raw.get('r2_bucket')!r}")
    if raw.get("r2_prefix") != f"{UNIT5A_TAR_R2_PREFIX}/":
        raise ValueError(f"Unexpected R2 prefix in receipt: {raw.get('r2_prefix')!r}")
    if raw.get("hidden_bucket") != HIDDEN_BUCKET:
        raise ValueError(f"Unexpected hidden bucket in receipt: {raw.get('hidden_bucket')!r}")
    if raw.get("prefix_reconciled_exact_10_keys") is not True:
        raise ValueError("Receipt prefix_reconciled_exact_10_keys is not true")

    leak_scan = dict(raw.get("leak_scan", {}))
    if (
        leak_scan.get("scanner") != "scan_observable_bytes_v2"
        or leak_scan.get("leaks") != 0
        or leak_scan.get("scanned_files") != EXPECTED_ADDITIVE_DOC_COUNT
        or leak_scan.get("raw_byte_v2_files") != EXPECTED_RAW_V2_FILES
        or leak_scan.get("decompressed_container_v2_files") != EXPECTED_CONTAINER_V2_FILES
    ):
        raise ValueError(f"Unexpected leak_scan in receipt: {leak_scan}")

    hid = dict(raw.get("hidden_bucket_isolation_proof", {}))
    if (
        hid.get("credential_source") != EXPECTED_CREDENTIAL_SOURCE
        or hid.get("hidden_bucket") != HIDDEN_BUCKET
        or hid.get("head_bucket_http_status") != 403
        or hid.get("list_objects_http_status") != 403
        or hid.get("put_object_http_status") != 403
        or hid.get("head_bucket_error_code") not in {"403", "AccessDenied", "Forbidden"}
        or hid.get("list_objects_error_code") not in {"AccessDenied", "403", "Forbidden"}
        or hid.get("put_object_error_code") not in {"AccessDenied", "403", "Forbidden"}
        or hid.get("denied_write_probe_key") != HIDDEN_PROBE_KEY
        or hid.get("hidden_bucket_write_denied_http_403") is not True
    ):
        raise ValueError(f"Invalid hidden_bucket_isolation_proof in receipt: {hid}")

    step3_ev = verify_step3_evidence(step3_evidence_path)
    if str(raw.get("step3_evidence_sha256")) != str(step3_ev["evidence_sha256"]):
        raise ValueError(
            f"Step 4 receipt step3_evidence_sha256 ({raw.get('step3_evidence_sha256')}) != "
            f"committed Step 3 evidence ({step3_ev['evidence_sha256']})"
        )

    expected_docs = _collect_expected_additive_docs(step3_ev)
    objs = dict(raw.get("uploaded_objects", {}))
    if len(objs) != EXPECTED_ADDITIVE_DOC_COUNT or int(raw.get("uploaded_count", -1)) != EXPECTED_ADDITIVE_DOC_COUNT:
        raise ValueError(f"Receipt uploaded_objects count {len(objs)} != {EXPECTED_ADDITIVE_DOC_COUNT}")

    expected_total_bytes = 0
    for entry in expected_docs:
        key = entry["r2_key"]
        if key not in objs:
            raise ValueError(f"Missing key {key!r} in Step 4 R2 upload receipt")
        rec = dict(objs[key])
        if set(rec.keys()) != EXPECTED_OBJECT_KEYS:
            raise ValueError(f"Unexpected keys on receipt object {key!r}: {sorted(set(rec.keys()) ^ EXPECTED_OBJECT_KEYS)}")
        if (
            str(rec.get("artifact_id", "")) != entry["artifact_id"]
            or str(rec.get("filename", "")) != entry["filename"]
            or str(rec.get("bundle_relpath", "")) != entry["bundle_relpath"]
            or str(rec.get("media_type", "")) != entry["media_type"]
            or int(rec.get("stage", -1)) != entry["stage"]
            or int(rec.get("byte_size", -1)) != entry["expected_bytes"]
            or str(rec.get("sha256", "")) != entry["expected_sha256"]
            or str(rec.get("readback_sha256", "")) != entry["expected_sha256"]
            or rec.get("readback_verified") is not True
            or not str(rec.get("etag", "")).strip()
        ):
            raise ValueError(f"Receipt object {key!r} disagrees with bound metadata or Step 3 bundle_files: {rec}")
        expected_total_bytes += entry["expected_bytes"]

    if int(raw.get("total_bytes", -1)) != expected_total_bytes:
        raise ValueError(f"Receipt total_bytes {raw.get('total_bytes')} != {expected_total_bytes}")

    return raw


def main() -> int:
    parser = argparse.ArgumentParser(description="ADR-0081 Step 4 Unit 5A observable R2 uploader and verifier.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--publish", action="store_true", help="Upload all 10 additive TAR docs and write receipt.")
    group.add_argument("--verify-live", action="store_true", help="Read-only live R2 read-back verification.")
    group.add_argument("--check", action="store_true", help="CI-safe offline receipt verification.")
    parser.add_argument("--receipt", type=Path, default=DEFAULT_RECEIPT_PATH)
    args = parser.parse_args()

    if args.publish:
        rec = publish_unit5a_additive_docs_to_r2(receipt_path=args.receipt)
        print(
            json.dumps(
                {
                    "passed": rec["passed"],
                    "r2_bucket": rec["r2_bucket"],
                    "r2_prefix": rec["r2_prefix"],
                    "uploaded_count": rec["uploaded_count"],
                    "total_bytes": rec["total_bytes"],
                    "hidden_bucket_isolation_proof": rec["hidden_bucket_isolation_proof"],
                    "evidence_sha256": rec["evidence_sha256"],
                },
                indent=2,
                sort_keys=True,
            )
        )
        return 0
    if args.verify_live:
        res = verify_live_r2_readback(receipt_path=args.receipt)
        print(json.dumps(res, indent=2, sort_keys=True))
        return 0
    rec = verify_committed_receipt(receipt_path=args.receipt)
    print(
        json.dumps(
            {
                "passed": rec["passed"],
                "uploaded_count": rec["uploaded_count"],
                "total_bytes": rec["total_bytes"],
                "evidence_sha256": rec["evidence_sha256"],
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
