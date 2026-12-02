#!/usr/bin/env python3
"""Verification helper for ADR-0080 WP-7C opt-in enterprise app Compose profiles.

Validates:
1. Default Slice 1 (`infra/docker-compose.yml`, 7 services, 7,936 MiB <= 8,192 MiB)
   and `PR-7.4` (`infra/docker-compose.wp7c.yml`, `observability` and `bi`) remain
   untouched and isolated from `infra/docker-compose.wp7c-enterprise.yml`.
2. Three strictly opt-in enterprise profiles (`catalog`, `crm`, `erp`) covering
   OpenMetadata 1.6.0, Twenty CRM v1.0, and ERPNext v15.58.0 carry:
   - zero leakage into `all`, `stores`, `apps`, `observability`, or `bi`
   - loopback-only overrideable host port bindings (`127.0.0.1:${PPC_*_PORT:-N}:M`)
   - globally unique default host ports across all three Compose files
   - explicit `mem_limit` caps, zero `platform:` locks, zero absolute bind paths
   - zero hidden-bucket (`pearland-petroleum-hidden`) references or secret leaks.
3. Observable PPC domain alignment counts from canonical golden sources
   (`refinery_a_ot_tags.yaml` 22 OT tags for OpenMetadata;
   `refinery_a_design_basis.yaml` 12 wholesale customers for Twenty CRM;
   `SITE-REF-A` / Unit `5A` boundary for ERPNext).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from evaluations.wp7c_enterprise_apps_live_seed import (
    EVIDENCE_PATH,
    compute_evidence_digest,
    scan_for_hidden_leaks,
)
INFRA_DIR = REPO_ROOT / "infra"
BASE_COMPOSE_PATH = INFRA_DIR / "docker-compose.yml"
WP7C_COMPOSE_PATH = INFRA_DIR / "docker-compose.wp7c.yml"
WP7C_ENTERPRISE_COMPOSE_PATH = INFRA_DIR / "docker-compose.wp7c-enterprise.yml"
DESIGN_BASIS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml"
OT_TAGS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_ot_tags.yaml"

SLICE1_MEMORY_BUDGET_MB = 8192
PROTECTED_PROFILES = {"all", "stores", "apps", "observability", "bi"}
ENTERPRISE_PROFILES = ("catalog", "crm", "erp")
ONE_SHOT_SERVICES = {"openmetadata-migrate", "erpnext-configurator", "erpnext-create-site"}

EXPECTED_PROFILE_SERVICES: dict[str, set[str]] = {
    "catalog": {
        "openmetadata-mysql",
        "openmetadata-opensearch",
        "openmetadata-migrate",
        "openmetadata-server",
    },
    "crm": {
        "twenty-db",
        "twenty-redis",
        "twenty-server",
        "twenty-worker",
    },
    "erp": {
        "erpnext-db",
        "erpnext-redis-cache",
        "erpnext-redis-queue",
        "erpnext-configurator",
        "erpnext-create-site",
        "erpnext-backend",
        "erpnext-websocket",
        "erpnext-queue-short",
        "erpnext-queue-long",
        "erpnext-scheduler",
        "erpnext-frontend",
    },
}

FORBIDDEN_ENTERPRISE_TOKENS = (
    "pearland-petroleum-hidden",
    "r2-hidden",
    "evaluation/hidden",
    "hidden_evaluation_ledger",
    "hidden_truth",
)


def _parse_mem_mb(raw: Any) -> int:
    text = str(raw).strip().lower()
    if text.endswith("m"):
        return int(text[:-1])
    if text.endswith("g"):
        return int(text[:-1]) * 1024
    raise ValueError(f"Unsupported mem_limit format: {raw!r}")


def _extract_default_host_ports(compose_doc: dict[str, Any], source_label: str) -> list[tuple[int, str, str]]:
    found: list[tuple[int, str, str]] = []
    for svc_name, svc in compose_doc.get("services", {}).items():
        for mapping in svc.get("ports", []):
            text = str(mapping)
            m = re.fullmatch(r"127\.0\.0\.1:\$\{(PPC_[A-Z0-9_]+_PORT):-(\d+)\}:(\d+)", text)
            if not m:
                raise ValueError(
                    f"Non-compliant port mapping in {source_label}/{svc_name}: {text!r}"
                )
            found.append((int(m.group(2)), source_label, svc_name))
    return found


def verify_wp7c_enterprise_compose(*, evidence_path: Path = EVIDENCE_PATH) -> dict[str, Any]:
    """Validate ADR-0080 opt-in enterprise Compose overlay and domain alignment."""
    base_doc = yaml.safe_load(BASE_COMPOSE_PATH.read_text(encoding="utf-8"))
    wp7c_doc = yaml.safe_load(WP7C_COMPOSE_PATH.read_text(encoding="utf-8"))
    ent_raw = WP7C_ENTERPRISE_COMPOSE_PATH.read_text(encoding="utf-8")
    ent_doc = yaml.safe_load(ent_raw)

    base_all_services = {
        name: svc
        for name, svc in base_doc["services"].items()
        if "all" in svc.get("profiles", [])
    }
    slice1_mem_mb = sum(_parse_mem_mb(svc["mem_limit"]) for svc in base_all_services.values())

    ent_services: dict[str, dict[str, Any]] = ent_doc["services"]
    leaked_to_protected: list[str] = []
    service_name_collisions = sorted(
        (set(base_doc["services"]) | set(wp7c_doc["services"])) & set(ent_services)
    )
    volume_name_collisions = sorted(
        (set(base_doc.get("volumes", {})) | set(wp7c_doc.get("volumes", {})))
        & set(ent_doc.get("volumes", {}))
    )

    profile_services: dict[str, list[str]] = {p: [] for p in ENTERPRISE_PROFILES}
    profile_mem_steady_mb: dict[str, int] = {p: 0 for p in ENTERPRISE_PROFILES}
    profile_mem_peak_mb: dict[str, int] = {p: 0 for p in ENTERPRISE_PROFILES}
    portability_violations: list[str] = []
    unpinned_images: list[str] = []

    for svc_name, svc in ent_services.items():
        profiles = list(svc.get("profiles", []))
        if not profiles or any(p in PROTECTED_PROFILES for p in profiles):
            leaked_to_protected.append(svc_name)
        if "platform" in svc:
            portability_violations.append(f"platform lock on {svc_name}")
        for vol in svc.get("volumes", []):
            if isinstance(vol, str) and ":" in vol:
                src = vol.split(":", 1)[0]
                if src.startswith("/") or src.startswith("~") or (len(src) >= 2 and src[1] == ":"):
                    portability_violations.append(f"absolute host bind {src!r} on {svc_name}")
        img = str(svc.get("image", ""))
        if not img or ":" not in img or img.endswith(":latest"):
            unpinned_images.append(f"{svc_name}={img}")
        mem_mb = _parse_mem_mb(svc["mem_limit"])
        for p in profiles:
            if p in profile_services:
                profile_services[p].append(svc_name)
                profile_mem_peak_mb[p] += mem_mb
                if svc_name not in ONE_SHOT_SERVICES:
                    profile_mem_steady_mb[p] += mem_mb

    for p in profile_services:
        profile_services[p].sort()

    # Global host port uniqueness across Slice 1, WP-7C obs/bi, and WP-7C enterprise
    all_ports: list[tuple[int, str, str]] = []
    all_ports.extend(_extract_default_host_ports(base_doc, "docker-compose.yml"))
    all_ports.extend(_extract_default_host_ports(wp7c_doc, "docker-compose.wp7c.yml"))
    all_ports.extend(_extract_default_host_ports(ent_doc, "docker-compose.wp7c-enterprise.yml"))
    port_owners: dict[int, list[str]] = {}
    for port_num, src, svc_name in all_ports:
        port_owners.setdefault(port_num, []).append(f"{src}:{svc_name}")
    port_collisions = {str(p): owners for p, owners in port_owners.items() if len(owners) > 1}

    lowered = ent_raw.lower()
    forbidden_hits = [tok for tok in FORBIDDEN_ENTERPRISE_TOKENS if tok in lowered]

    # Canonical PPC observable domain alignment
    design_basis = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))
    ot_tags = yaml.safe_load(OT_TAGS_PATH.read_text(encoding="utf-8"))
    customers = design_basis.get("customers", [])
    units = design_basis.get("units", [])
    unit_5a_present = any(str(u.get("id")) == "5A" for u in units)

    # Verify committed local-run boot & API-seeding evidence digest (fail-closed).
    # Static CI verification does not boot containers itself, so `runtime_container_boot_verified`
    # remains False here while committed local-run evidence is reported separately as
    # `recorded_local_boot_verified` and `recorded_live_api_seeding_verified`. External connector
    # ingestion remains False until scheduled connectors run against live sources.
    evidence_errors: list[str] = []
    recorded_local_boot_verified = False
    recorded_live_api_seeding_verified = False
    live_connector_ingestion_verified = False
    evidence_sha256 = ""
    if evidence_path.is_file():
        ev_doc = json.loads(evidence_path.read_text(encoding="utf-8"))
        claimed_sha = str(ev_doc.get("evidence_sha256", ""))
        actual_sha = compute_evidence_digest(ev_doc)
        if not claimed_sha or claimed_sha != actual_sha:
            evidence_errors.append("evidence_sha256 mismatch")
        if scan_for_hidden_leaks(ev_doc):
            evidence_errors.append("hidden leak in wp7c_enterprise_apps_evidence.json")
        if ev_doc.get("live_connector_ingestion_verified") is not False:
            evidence_errors.append("live_connector_ingestion_verified must stay false for REST API seeding")
        if not evidence_errors:
            evidence_sha256 = actual_sha
            profiles_ev = ev_doc.get("profiles", {})
            all_boot = all(
                bool(profiles_ev.get(p, {}).get("boot_verified"))
                and bool(profiles_ev.get(p, {}).get("all_services_healthy"))
                and bool(profiles_ev.get(p, {}).get("teardown_clean"))
                and bool(profiles_ev.get(p, {}).get("observed_health_response"))
                for p in ENTERPRISE_PROFILES
            )
            all_seeded = all(
                bool(profiles_ev.get(p, {}).get("live_api_seeding_verified"))
                and bool(profiles_ev.get(p, {}).get("read_back_sample_ids"))
                for p in ENTERPRISE_PROFILES
            )
            recorded_local_boot_verified = bool(ev_doc.get("recorded_local_boot_verified")) and all_boot
            recorded_live_api_seeding_verified = (
                bool(ev_doc.get("recorded_live_api_seeding_verified")) and all_seeded
            )
            if not recorded_local_boot_verified:
                evidence_errors.append("incomplete recorded local boot evidence")
            if not recorded_live_api_seeding_verified:
                evidence_errors.append("incomplete recorded live API seeding evidence")
    else:
        evidence_errors.append("missing wp7c_enterprise_apps_evidence.json")

    expected_ok = all(
        set(profile_services[p]) == EXPECTED_PROFILE_SERVICES[p]
        for p in ENTERPRISE_PROFILES
    )
    passed = bool(
        slice1_mem_mb <= SLICE1_MEMORY_BUDGET_MB
        and slice1_mem_mb == 7936
        and not leaked_to_protected
        and not service_name_collisions
        and not volume_name_collisions
        and not portability_violations
        and not unpinned_images
        and not port_collisions
        and not forbidden_hits
        and not evidence_errors
        and recorded_local_boot_verified
        and recorded_live_api_seeding_verified
        and expected_ok
        and len(ot_tags.get("tags", [])) == 22
        and len(customers) == 12
        and unit_5a_present
    )

    return {
        "passed": passed,
        "default_slice1_mem_mb": slice1_mem_mb,
        "slice1_budget_mb": SLICE1_MEMORY_BUDGET_MB,
        "leaked_to_protected_profiles": leaked_to_protected,
        "service_name_collisions": service_name_collisions,
        "volume_name_collisions": volume_name_collisions,
        "portability_violations": portability_violations,
        "unpinned_images": unpinned_images,
        "port_collisions": port_collisions,
        "forbidden_hidden_hits": forbidden_hits,
        "evidence_errors": evidence_errors,
        "evidence_sha256": evidence_sha256,
        "profile_services": profile_services,
        "profile_mem_steady_mb": profile_mem_steady_mb,
        "profile_mem_peak_mb": profile_mem_peak_mb,
        "runtime_container_boot_verified": False,
        "live_connector_ingestion_verified": live_connector_ingestion_verified,
        "recorded_local_boot_verified": recorded_local_boot_verified,
        "recorded_live_api_seeding_verified": recorded_live_api_seeding_verified,
        "canonical_observable_source_counts": {
            "catalog_frozen_ot_tags": len(ot_tags.get("tags", [])),
            "crm_wholesale_customers": len(customers),
            "erp_unit_5a_present": unit_5a_present,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify ADR-0080 WP-7C opt-in enterprise Compose profiles.")
    parser.add_argument("--json", action="store_true", help="Emit JSON summary to stdout.")
    args = parser.parse_args()
    summary = verify_wp7c_enterprise_compose()
    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        status = "PASS" if summary["passed"] else "FAIL"
        print(
            f"wp7c_enterprise_apps: {status} "
            f"(slice1={summary['default_slice1_mem_mb']} MiB, "
            f"catalog={summary['profile_mem_steady_mb']['catalog']} MiB steady, "
            f"crm={summary['profile_mem_steady_mb']['crm']} MiB steady, "
            f"erp={summary['profile_mem_steady_mb']['erp']} MiB steady)"
        )
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
