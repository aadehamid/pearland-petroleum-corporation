"""The PPC World Model v2 design basis: the frozen v1 file plus the v2 additions.

Decision: ADR-0092. The v1 design basis is a frozen regression fixture. Version 2 adds the
direct ULSD spur ``LINE-ULSD-DISP-T3`` from ``TK-301`` to ``TERM-03`` in a second file. This
module joins the two in memory and refuses any addition that would change a v1 entry.
"""
from __future__ import annotations

import copy
import hashlib
import math
from pathlib import Path
from typing import Any, Mapping

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
V1_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml"
V2_ADDITIONS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis_v2_additions.yaml"
SPUR_LINE_ID = "LINE-ULSD-DISP-T3"

# Sections whose entries the additions file may add to, and sections it may introduce.
_ADDED_TO = ("pumps", "transfer_lines")
_NEW_SECTIONS = ("control_volumes", "spur_customers")
_HEADER = ("schema_version", "design_basis_version", "provenance_class", "facility_id", "extends")


def _entry_key(section: str, entry: Mapping[str, Any]) -> str:
    return str(entry["customer_id"] if section == "spur_customers" else entry["id"])


def merge_design_basis(v1: Mapping[str, Any], additions: Mapping[str, Any]) -> dict[str, Any]:
    """Return v1 with the v2 additions appended. Raise ``ValueError`` on any change to v1."""
    unknown = sorted(set(additions) - set(_HEADER) - set(_ADDED_TO) - set(_NEW_SECTIONS))
    if unknown:
        raise ValueError(f"The additions file has sections it may not add: {unknown}")
    if additions.get("facility_id") != v1.get("facility_id"):
        raise ValueError("The additions file names another facility")
    merged = copy.deepcopy(dict(v1))
    for section in _ADDED_TO:
        existing = {str(entry["id"]) for entry in merged.get(section, [])}
        for entry in additions.get(section, []):
            if entry["id"] in existing:
                raise ValueError(f"{section}: {entry['id']} already exists in the v1 design basis")
            existing.add(entry["id"])
            merged.setdefault(section, []).append(copy.deepcopy(entry))
    for section in _NEW_SECTIONS:
        if section in v1:
            raise ValueError(f"{section}: already a section of the v1 design basis")
        entries = [copy.deepcopy(entry) for entry in additions.get(section, [])]
        keys = [_entry_key(section, entry) for entry in entries]
        if len(keys) != len(set(keys)):
            raise ValueError(f"{section}: an entry is listed twice")
        merged[section] = entries
    merged["design_basis_version"] = additions["design_basis_version"]
    merged["schema_version"] = additions["schema_version"]
    return merged


def reference_problems(basis: Mapping[str, Any]) -> list[str]:
    """Return every broken reference among lines, pumps, tanks, terminals and Control Volumes."""
    problems: list[str] = []
    tanks = {entry["id"] for entry in basis.get("tanks", [])}
    terminals = {entry["id"] for entry in basis.get("terminals", [])}
    units = {entry["id"] for entry in basis.get("units", [])}
    customers = {entry["id"]: entry for entry in basis.get("customers", [])}
    lines = {entry["id"]: entry for entry in basis.get("transfer_lines", [])}
    for line in lines.values():
        if line["source"] not in tanks:
            problems.append(f"{line['id']}: source {line['source']} is not a tank")
        if line["destination"] not in terminals | units | {"FT"}:
            problems.append(f"{line['id']}: destination {line['destination']} is not known")
    primaries: dict[str, int] = {}
    for pump in basis.get("pumps", []):
        if pump["line_id"] not in lines:
            problems.append(f"{pump['id']}: line {pump['line_id']} does not exist")
        if pump.get("role") == "primary":
            primaries[pump["line_id"]] = primaries.get(pump["line_id"], 0) + 1
    for line_id in lines:
        if primaries.get(line_id, 0) != 1:
            problems.append(f"{line_id}: expected exactly one primary pump")
    claimed: dict[str, str] = {}
    for volume in basis.get("control_volumes", []):
        if volume["tank_id"] not in tanks:
            problems.append(f"{volume['id']}: tank {volume['tank_id']} does not exist")
        for line_id in volume["outflow_line_ids"]:
            if line_id not in lines:
                problems.append(f"{volume['id']}: line {line_id} does not exist")
            elif lines[line_id]["source"] != volume["tank_id"]:
                problems.append(f"{volume['id']}: line {line_id} does not leave {volume['tank_id']}")
            if line_id in claimed:
                problems.append(f"{line_id}: listed in {claimed[line_id]} and {volume['id']}")
            claimed[line_id] = volume["id"]
        leaving = sorted(line_id for line_id, line in lines.items() if line["source"] == volume["tank_id"])
        if sorted(volume["outflow_line_ids"]) != leaving:
            problems.append(f"{volume['id']}: its lines are not exactly the lines that leave {volume['tank_id']}")
    for spur in basis.get("spur_customers", []):
        customer = customers.get(spur["customer_id"])
        line = lines.get(spur["line_id"])
        if customer is None or line is None:
            problems.append(f"{spur['customer_id']}: customer or line {spur['line_id']} does not exist")
            continue
        if customer["primary_terminal"] != spur["terminal_id"] or line["destination"] != spur["terminal_id"]:
            problems.append(f"{spur['customer_id']}: {spur['line_id']} does not reach the customer's terminal")
    return problems


def control_volume_outflow_bbl(basis: Mapping[str, Any], tank_id: str, line_bbl: Mapping[str, float]) -> float:
    """Return the barrels that leave one tank when each line moves ``line_bbl[line]`` barrels.

    Every line of the tank's Control Volume counts. A line that is not listed in ``line_bbl``
    moves nothing. A line that does not leave this tank is refused. A volume is a finite
    number that is not negative. A boolean, ``nan`` and an infinite volume are refused.
    """
    volumes = [volume for volume in basis.get("control_volumes", []) if volume["tank_id"] == tank_id]
    if len(volumes) != 1:
        raise ValueError(f"{tank_id}: expected exactly one Control Volume")
    allowed = set(volumes[0]["outflow_line_ids"])
    foreign = sorted(set(line_bbl) - allowed)
    if foreign:
        raise ValueError(f"{tank_id}: these lines do not leave the tank: {foreign}")
    # True counts as 1.0 in Python and nan passes every comparison with 0.
    if any(type(amount) not in (int, float) or not math.isfinite(amount) for amount in line_bbl.values()):
        raise ValueError("A volume is a finite number")
    if any(amount < 0 for amount in line_bbl.values()):
        raise ValueError("A line cannot move a negative volume")
    return float(sum(line_bbl.get(line_id, 0.0) for line_id in sorted(allowed)))


def load_v2_design_basis() -> dict[str, Any]:
    """Read both files, check the v1 digest and return the joined v2 design basis."""
    additions = yaml.safe_load(V2_ADDITIONS_PATH.read_text(encoding="utf-8"))
    v1_bytes = V1_PATH.read_bytes()
    extends = additions["extends"]
    if extends["path"] != V1_PATH.relative_to(REPO_ROOT).as_posix():
        raise ValueError("The additions file extends another design basis")
    if hashlib.sha256(v1_bytes).hexdigest() != extends["sha256"]:
        raise ValueError("The v1 design basis no longer has the digest the additions file names")
    v1 = yaml.safe_load(v1_bytes.decode("utf-8"))
    if v1["design_basis_version"] != extends["design_basis_version"]:
        raise ValueError("The v1 design basis has another version than the additions file names")
    merged = merge_design_basis(v1, additions)
    problems = reference_problems(merged)
    if problems:
        raise ValueError("; ".join(problems))
    return merged
