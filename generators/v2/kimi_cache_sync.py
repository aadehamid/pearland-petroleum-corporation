"""Copy checked Kimi cache entries to their R2 prefix and back (ADR-0095, ADR-0096).

The observable cache goes to ``pearland-petroleum-corp`` and the hidden one to ``pearland-petroleum-hidden``.
Each bucket has its own credentials, so the caller passes the client that belongs to the cache. Every upload
is read back and compared. No message repeats what an entry says.
"""
from __future__ import annotations

import json
from typing import Any

from generators.v2.kimi_author import HIDDEN, OBSERVABLE, AuthoringError, CacheStore, entry_body, entry_problems

BUCKETS = {OBSERVABLE: "pearland-petroleum-corp", HIDDEN: "pearland-petroleum-hidden"}


def file_problems(store: CacheStore, name: str, body: bytes) -> list[str]:
    """Return why a file may not be copied. The file must be an entry of this cache, under its own name and in its own form.

    One entry has one text. So a marker behind a JSON escape, a field given twice and a field nobody reads are all refused.
    """
    try:
        entry = json.loads(body)
        problems = entry_problems(entry, store.kind)
        if problems:
            return problems
        if entry_body(entry).encode("utf-8") != body:
            return ["the file is not written as the cache writes it"]
        return [] if store.name_of(entry["artifact_id"], entry["provenance"]["facts_sha256"]) == name else ["the entry belongs under another name"]
    except (ValueError, RecursionError):
        return ["the file is no cache entry"]


def publish(store: CacheStore, client: Any, bucket: str) -> list[str]:
    """Upload every entry, read each one back and return the keys. Nothing is sent when one entry is unsound."""
    if bucket != BUCKETS[store.kind]:
        raise AuthoringError(f"The {store.kind} cache does not go to {bucket}")
    paths = sorted(store.folder().glob("*.json"))
    if any(path.is_symlink() for path in paths):
        raise AuthoringError("Nothing was uploaded. An entry of a cache is no link")
    entries = {path.relative_to(store.root).as_posix(): path.read_bytes() for path in paths}
    unsound = [f"{name}: {'; '.join(problems)}" for name, body in entries.items() if (problems := file_problems(store, name, body))]
    if unsound:
        raise AuthoringError("Nothing was uploaded. " + " | ".join(unsound))
    keys = []
    for name, body in entries.items():
        key = store.remote_key(name)
        client.put_object(Bucket=bucket, Key=key, Body=body, ContentType="application/json")
        if client.get_object(Bucket=bucket, Key=key)["Body"].read() != body:
            raise AuthoringError(f"The copy of {key} in {bucket} differs from the local entry")
        keys.append(key)
    return keys


def fetch(store: CacheStore, client: Any, bucket: str, artifact_id: str, facts_sha: str) -> bool:
    """Bring one entry to the local cache when the bucket holds it. A run checks the entry again before it counts."""
    if bucket != BUCKETS[store.kind]:
        raise AuthoringError(f"The {store.kind} cache does not come from {bucket}")
    name = store.name_of(artifact_id, facts_sha)
    key = store.remote_key(name)
    listed = client.list_objects_v2(Bucket=bucket, Prefix=key).get("Contents") or []
    if key not in {item["Key"] for item in listed}:
        return False
    body = client.get_object(Bucket=bucket, Key=key)["Body"].read()
    if file_problems(store, name, body):
        return False
    entry = json.loads(body)
    store.write(artifact_id, entry["provenance"], entry["narrative"], entry["authored_at_run_utc"])
    return True
