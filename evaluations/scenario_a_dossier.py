"""Build and select the local Scenario A decision record. The completed archive has a separate reader."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from typing import Any, Mapping

from lakehouse.delta.scenario_a_decision import (
    BRANCH, DECISION, DEFAULT_EVIDENCE, SOURCE_ID, VIEW_ID, VIEW_RELEASE, DecisionEvidence, decision_view,
)

SLICE_DRAFT = "PPC-BUNDLE-V1-SLICE1-DECISION-0816-DRAFT"
PHASE2_DRAFT = "PPC-BUNDLE-V1-SLICE1-PHASE2-DECISION-0816-DRAFT"
DECISION_NAME = "ece_scenario_a_decision_0816"
DRAFT_CREATED = "2026-12-12T10:25:48Z"
_OTHER_DOSSIERS = {
    SLICE_DRAFT: ["ece_scenario_b_dossier"],
    PHASE2_DRAFT: ["ece_scenario_b_dossier_1000_s2_d1", "ece_scenario_b_dossier_1315_restated"],
}
_SECTIONS = ("delta_tables", "ice_ot_l0", "edi_topology", "epm_kpi_fixtures", "ece_evidence_dossiers")


def canonical_json_bytes(obj: Any) -> bytes:
    return (json.dumps(obj, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _decision_bytes(evidence: DecisionEvidence | None) -> bytes:
    fact = decision_view(evidence, branch_id=BRANCH, reader_role="Planner", cutoff_utc=DECISION)
    if fact["status"] != "RESOLVED":
        raise ValueError("Scenario A decision unavailable")
    doc = {
        "schema_version": "1.0.0",
        "dossier_id": "DOSSIER-SCN-A-T125-PLANNER-DECISION-0816",
        "scenario_id": "SCN-A-T125",
        "branch_id": BRANCH,
        "reader_role": "Planner",
        "channel": "workspace",
        "purpose": "operations",
        "reader_cutoff_utc": DECISION,
        "provenance_class": "DERIVED",
        "decision_release": {
            "publication_id": VIEW_ID, "release_id": VIEW_RELEASE,
            "published_at_utc": DECISION, "provenance_class": "SCENARIO_ASSUMPTION",
        },
        "reader_as_of": fact,
    }
    return canonical_json_bytes(doc)


def build_decision_dossier(
    scenario: Mapping[str, Any], evidence: DecisionEvidence | None = DEFAULT_EVIDENCE,
) -> bytes:
    """Require the walkthrough to agree with the issued source. Never serialize its summary."""
    reader = scenario.get("lakehouse_and_reader")
    if (scenario.get("scenario_id") != "SCN-A-T125" or scenario.get("branch_id") != BRANCH
            or not isinstance(reader, Mapping) or reader.get("reader_0815_status") != "UNRESOLVED"
            or reader.get("reader_0816_status") != "RESOLVED"
            or reader.get("reader_0816_publication_id") != SOURCE_ID
            or reader.get("release_manifest_sha256") != "247f3281a910fffdfe54bb3c37928e2d073d3b4d6e61ddb542d1fe6ad02c7995"):
        raise ValueError("Scenario A decision unavailable")
    return _decision_bytes(evidence)


def select_scenario_a_decision(
    manifest: Mapping[str, Any], files: Mapping[str, bytes], *,
    expected_bundle: str, evidence: DecisionEvidence | None = DEFAULT_EVIDENCE,
) -> dict[str, Any]:
    """Check the observable inventory, then compare the exact record with the trusted issue.

    The caller is PPC's local ECE contract check. It receives one decision, never the whole
    multi-cutoff manifest. Digest checks alone would accept a rehashed retrospective dossier.
    """
    try:
        obs = manifest["observable"]
        prefix = f"exports/world_bundle/observable/{expected_bundle}/"
        names = [DECISION_NAME, *_OTHER_DOSSIERS[expected_bundle]]
        if (manifest["bundle_id"] != expected_bundle or manifest["branch_id"] != BRANCH
                or manifest["qualification_verdict"] != "DRAFT" or manifest["leak_audit"]["status"] != "PASSED"
                or set(obs) != {"r2_bucket", "r2_prefix", *_SECTIONS} or obs["r2_prefix"] != prefix
                or obs["r2_bucket"] != "pearland-petroleum-corp"
                or [(r["name"], r["path"]) for r in obs["ece_evidence_dossiers"]]
                != [(name, f"{prefix}{name}.json") for name in names]):
            raise ValueError("Unexpected decision inventory")
        seen = set()
        for section in _SECTIONS:
            for ref in obs[section]:
                path = ref["path"]
                data = files[path]
                if (not path.startswith(prefix) or path in seen or "\\" in path
                        or any(part in ("", ".", "..") for part in path.split("/"))
                        or set(ref) != {"name", "path", "size_bytes", "sha256"}
                        or type(ref["size_bytes"]) is not int or len(data) != ref["size_bytes"]
                        or sha256(data).hexdigest() != ref["sha256"]):
                    raise ValueError("Invalid observable reference")
                seen.add(path)
        raw = files[f"{prefix}{DECISION_NAME}.json"]
        if seen != set(files) or raw != _decision_bytes(evidence):
            raise ValueError("Invalid decision content")
        return json.loads(raw)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ValueError("Scenario A decision unavailable") from exc


def write_local_draft(path: Path, data: bytes) -> None:
    """CLI output is local and create-only, including when a caller supplies an alias."""
    if (Path(__file__).resolve().parents[1] / "fixtures" / "golden") in path.resolve().parents:
        raise ValueError("Choose a new output path outside the historical fixtures")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as handle:
        handle.write(data)
