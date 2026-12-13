"""Authority shared by the PPC qualification and export paths (ADR-0087)."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import re
from typing import Any, Mapping

# Raising this limit requires a separate owner decision and verified release
# evidence. A caller's labels, version and pin cannot confer that authority.
CURRENT_CEILING = "QUALIFIED_PROVISIONAL"
EPM_OWNER_RELEASE_REQUIRED = "epm_owner_release_required"
ADAPTER_NAMES: tuple[str, ...] = ("epm", "ice", "edi", "ece")


def valid_commit(value: object, *, abbreviated: bool = False) -> bool:
    """Check the pin format only. Bundle v1 accepts abbreviated Git object IDs."""
    pattern = r"[0-9a-f]{7,40}" if abbreviated else r"[0-9a-f]{40}"
    return isinstance(value, str) and bool(value.strip("0")) and re.fullmatch(pattern, value) is not None


def valid_adapter_version(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value) is not None


def repository_key(value: object, *, require_slug: bool) -> str | None:
    """GitHub names ignore case. Only the local manifest requires owner/repository syntax."""
    if not isinstance(value, str) or not value or value != value.strip():
        return None
    if require_slug and not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", value):
        return None
    return value.casefold()


def inspect_upstream_release_gate(
    adapters: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Inspect local declarations without reading any upstream release or preview."""
    adapter_rows: dict[str, dict[str, Any]] = {}
    blocking_adapters: list[str] = []
    missing_adapters: list[str] = []
    all_pins_valid = True

    manifests = {name: adapters.get(name) for name in ADAPTER_NAMES}
    repos = {
        name: repository_key(m.get("upstream_repo_slug"), require_slug=True)
        for name, m in manifests.items() if isinstance(m, Mapping)
    }
    counts = Counter(repos.values())
    for name, manifest in manifests.items():
        if not isinstance(manifest, Mapping):
            missing_adapters.append(name)
            all_pins_valid = False
            blocking_adapters.append(name)
            adapter_rows[name] = {
                "present": False,
                "approved_for_full_qualified": False,
                "blocking_reasons": ["missing_adapter_manifest"],
            }
            continue
        maturity = manifest.get("maturity_status")
        cap = manifest.get("qualification_cap")
        approved_rel = manifest.get("approved_upstream_release")
        pending_deps = manifest.get("pending_upstream_dependencies")
        pinned_commit = manifest.get("pinned_commit")
        pin_valid = valid_commit(pinned_commit)

        reasons: list[str] = []
        if not pin_valid:
            reasons.append("invalid_pinned_commit")
        if not valid_adapter_version(manifest.get("adapter_version")):
            reasons.append("invalid_adapter_version")
        if manifest.get("upstream_short_name") != name.upper():
            reasons.append("invalid_upstream_short_name")
        if repos[name] is None:
            reasons.append("invalid_upstream_repo_slug")
        elif counts[repos[name]] > 1:
            reasons.append("duplicate_upstream_repo_slug")
        if reasons:
            all_pins_valid = False
        if maturity != "APPROVED_UPSTREAM_RELEASE":
            reasons.append(f"maturity_status={maturity or 'MISSING'}")
        if cap != "QUALIFIED":
            reasons.append(f"qualification_cap={cap or 'MISSING'}")
        if not isinstance(approved_rel, str) or not approved_rel.strip():
            reasons.append("approved_upstream_release=null")
        if not isinstance(pending_deps, list):
            reasons.append("invalid_pending_upstream_dependencies")
        elif pending_deps:
            reasons.append(f"pending_upstream_dependencies={len(pending_deps)}")

        # Retain the archived diagnostics when EPM already has a blocker.
        if name == "epm" and not reasons:
            reasons.append(EPM_OWNER_RELEASE_REQUIRED)
        approved_full = not reasons
        if not approved_full:
            blocking_adapters.append(name)

        adapter_rows[name] = {
            "present": True,
            "upstream_short_name": manifest.get("upstream_short_name"),
            "upstream_repo_slug": manifest.get("upstream_repo_slug"),
            "pinned_commit": pinned_commit,
            "pinned_commit_valid": pin_valid,
            "maturity_status": maturity,
            "qualification_cap": cap,
            "approved_upstream_release": approved_rel,
            "pending_upstream_dependencies": pending_deps,
            "approved_for_full_qualified": approved_full,
            "blocking_reasons": reasons,
        }

    return {
        "required_adapters": list(ADAPTER_NAMES),
        "missing_adapters": missing_adapters,
        "all_provisional_pins_valid": all_pins_valid,
        "full_qualified_allowed": False,
        "mechanical_verdict_cap": CURRENT_CEILING,
        "blocking_adapters": blocking_adapters,
        "adapters": deepcopy(adapter_rows),
    }
