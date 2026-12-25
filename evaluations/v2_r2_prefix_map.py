"""Check the additive World Model v2 prefixes in ``infra/r2/r2_prefix_map.yaml``.

Decisions: ADR-0057 (two buckets, Hidden Truth isolated) and ADR-0096 (additive v2 prefixes,
all five hidden prefixes under ``evaluation/hidden/v2/``, no new v2 Hidden Truth in Git).
Property ID: ``WM2-SCH-01``.

The expected prefixes below are copied from ADR-0096. They are the reference that the map is
compared with, so a change to the map alone cannot move a prefix.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping

HIDDEN_ROOT = "evaluation/hidden/"
HIDDEN_V2_ROOT = "evaluation/hidden/v2/"

V1_OPERATIONAL_PREFIXES: Mapping[str, str] = {
    "raw_external": "raw/external/{eia,noaa,epa,phmsa,equinor}/",
    "raw_source_extracts": "raw/source_extracts/{postgres,mysql,sqlite}/",
    "raw_events": "raw/events/{nats,ot}/",
    "raw_documents": "raw/documents/",
    "raw_messages": "raw/messages/",
    "delta_tables": "delta/{silver,gold,kpi_store}/",
    "cache": "cache/{normalized,conformed,features,documents,evidence,decision-dossiers,graph,quality}/",
    "manifests": "manifests/{ingestion,generation,scenarios,releases,backups}/",
    "models": "models/{forecasting,causal,anomaly,optimization,mlflow}/",
    "fixtures": "fixtures/{golden,test}/",
    "telemetry_otel": "telemetry/otel/",
    "world_export_observable": "exports/world_bundle/observable/",
    "backups": "backups/{postgres,mysql,sqlite,neo4j}/",
    "probe": "_probe/",
}
V1_HIDDEN_PREFIXES: Mapping[str, str] = {
    "canonical_world_snapshots": "evaluation/hidden/world_version=.../",
    "world_export_hidden_truth": "evaluation/hidden/world_bundle/",
    "evaluation_scoring_keys": "evaluation/hidden/scoring_keys/",
    "probe": "evaluation/hidden/_probe/",
}
V2_OPERATIONAL_PREFIXES: Mapping[str, str] = {
    "v2_raw_documents": "raw/documents/sha256/<ab>/<sha256>",
    "v2_kimi_cache": "cache/kimi_v2/",
    "v2_delta_tables": "delta/v2/{development,validation,r25_holdout}/",
    "v2_graph": "graph/v2/{rdf,relate,crosswalks}/",
    "v2_world_export_observable": "exports/world_bundle/v2/observable/<bundle_version>/",
    "v2_backups": "backups/v2/{sqlite,postgres,mariadb,mysql,relate}/",
}
V2_HIDDEN_PREFIXES: Mapping[str, str] = {
    "v2_canonical_world_snapshots": "evaluation/hidden/v2/world_version=.../",
    "v2_priors": "evaluation/hidden/v2/priors/",
    "v2_scoring_keys": "evaluation/hidden/v2/scoring_keys/",
    "v2_kimi_cache": "evaluation/hidden/v2/cache/kimi_v2/",
    "v2_world_export_hidden_truth": "evaluation/hidden/v2/world_bundle/<bundle_version>/",
}


def hidden_v2_prefix_ok(prefix: str) -> bool:
    """A v2 hidden prefix sits under ``evaluation/hidden/v2/`` and cannot climb out of it."""
    if not isinstance(prefix, str) or not prefix.startswith(HIDDEN_V2_ROOT):
        return False
    parts = prefix.split("/")
    return ".." not in parts and "." not in parts and "\\" not in prefix


def _bucket_problems(label: str, actual: Any, v1: Mapping[str, str], v2: Mapping[str, str]) -> list[str]:
    if not isinstance(actual, Mapping):
        return [f"{label}: prefixes must be a mapping"]
    found: list[str] = []
    expected = {**v1, **v2}
    for key in sorted(set(expected) | set(actual)):
        if key not in actual:
            found.append(f"{label}.{key}: missing")
        elif key not in expected:
            found.append(f"{label}.{key}: not a reviewed prefix")
        elif actual[key] != expected[key]:
            kind = "v1 prefix changed" if key in v1 else "differs from ADR-0096"
            found.append(f"{label}.{key}: {kind}")
    return found


def prefix_map_problems(prefix_map: Any) -> list[str]:
    """Return every reason the map breaks the v2 layout. An empty list means it is sound."""
    try:
        buckets = prefix_map["buckets"]
        operational = buckets["operational"]["prefixes"]
        hidden = buckets["hidden_truth"]["prefixes"]
    except (KeyError, TypeError):
        return ["prefix map: missing buckets.operational.prefixes or buckets.hidden_truth.prefixes"]
    found = _bucket_problems("operational", operational, V1_OPERATIONAL_PREFIXES, V2_OPERATIONAL_PREFIXES)
    found.extend(_bucket_problems("hidden_truth", hidden, V1_HIDDEN_PREFIXES, V2_HIDDEN_PREFIXES))
    if isinstance(operational, Mapping):
        for key in sorted(operational):
            if isinstance(operational[key], str) and HIDDEN_ROOT.rstrip("/") in operational[key]:
                found.append(f"operational.{key}: an observable prefix points into the hidden area")
    if isinstance(hidden, Mapping):
        v2_values = [value for key, value in sorted(hidden.items()) if str(key).startswith("v2_")]
        for key in sorted(hidden):
            value = hidden[key]
            if not isinstance(value, str) or not value.startswith(HIDDEN_ROOT):
                found.append(f"hidden_truth.{key}: outside {HIDDEN_ROOT}")
            elif str(key).startswith("v2_") and not hidden_v2_prefix_ok(value):
                found.append(f"hidden_truth.{key}: a v2 hidden prefix outside {HIDDEN_V2_ROOT}")
        if len(v2_values) != len(V2_HIDDEN_PREFIXES):
            found.append(f"hidden_truth: expected {len(V2_HIDDEN_PREFIXES)} v2 prefixes, found {len(v2_values)}")
    return found


def tracked_hidden_v2_paths(tracked_paths: Iterable[str]) -> list[str]:
    """Return Git-tracked paths that would commit v2 Hidden Truth."""
    return sorted(
        path for path in tracked_paths
        if path.replace("\\", "/").startswith(HIDDEN_V2_ROOT)
    )
