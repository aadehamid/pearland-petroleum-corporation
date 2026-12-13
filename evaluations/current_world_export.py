"""Apply today's qualification policy after the frozen v1 audit (ADR-0077, ADR-0087)."""
from __future__ import annotations

from typing import Any

from evaluations.qualification_policy import CURRENT_CEILING, repository_key, valid_adapter_version, valid_commit
from evaluations.world_export_bundle_v1 import assemble_world_export_bundle_v1 as _assemble_frozen_v1


def assemble_world_export_bundle_v1(**inputs: Any) -> dict[str, Any]:
    """Build a v1 manifest. Historical approval labels cannot authorize a current release."""
    bundle = _assemble_frozen_v1(**inputs)
    # Check the pins in the actual result. The v1 schema permits abbreviated Git IDs.
    pins = bundle["upstream_adapter_pins"]
    repos = [repository_key(pin["upstream_repo"], require_slug=False) for pin in pins]
    pins_valid = None not in repos and len(set(repos)) == len(repos) and all(
        valid_commit(pin["pinned_commit"], abbreviated=True) and valid_adapter_version(pin["adapter_version"])
        for pin in pins
    )
    if not pins_valid:
        bundle["qualification_verdict"] = "DRAFT"
    elif bundle["qualification_verdict"] == "QUALIFIED":
        bundle["qualification_verdict"] = CURRENT_CEILING
    return bundle
