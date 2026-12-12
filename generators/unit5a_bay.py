"""Publish a synthetic exchanger bay illustration. CAD is an offline, optional tool."""

from __future__ import annotations

import argparse
from copy import copy
import json
from math import cos, sin, tau
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from generators.unit5a_plant_spec import build_unit5a_equipment_master
from generators.unit5a_review import BASELINE, DATA_DATE, EVENT, REVISION
from generators.unit5a_v2_domain_bundle import _canonical_json, _sha256_bytes, record_delivery, verify_unit5a_v2_bundle

SOURCE_SHA256 = "d70af85c778bf8abba2f51b7c24142bec1425535a77472338b44dcda52d8ae51"
MASTER_SHA256 = "a5ad42adcd1a8ff4dcdc6390227fe453dc2b0c90cba0ea9b99d9d79e57e347b2"
# Adopt the three workshop plot positions as a local illustrative frame in metres.
STATIONS = {"E-5101A": 32, "E-5101B": 44, "E-5101C": 56}
FOOTPRINT_M = (6, 3)
MM_PER_M = 1000
OFFSET_Y_M = 54
CENTER_M = 1.5
SVG = "http://www.w3.org/2000/svg"


def layout(records: list[dict]) -> list[dict]:
    result = []
    for tag, x in STATIONS.items():
        asset, = (a for a in records if a["tag"] == tag)
        if (asset["area"], asset["sheet"], asset["equipment_class"], asset["status"]) != (
            "510-C", "510-PID-002", "exchanger", "active"
        ):
            raise ValueError(f"Unrecognized bay equipment {tag}")
        result.append({"tag": tag, "area": asset["area"], "center_m": [x, OFFSET_Y_M, CENTER_M], "footprint_m": list(FOOTPRINT_M)})
    return result


def study(source: Path) -> dict:
    docs = verify_unit5a_v2_bundle(
        source, expected_manifest_sha256=SOURCE_SHA256, scan_hidden_canaries=False,
    )["verified_docs"]
    schedule = docs["schedule/unit5a-p6-baseline.json"]
    master = build_unit5a_equipment_master()
    # ADR-0081 preserves the plant writer's field order in equipment-master.json.
    if _sha256_bytes((json.dumps(master, indent=2) + "\n").encode()) != MASTER_SHA256:
        raise ValueError("Bay requires the issued equipment master")
    review, = schedule["shift_reviews"]
    roles = sorted(set(schedule["allowed_roles"]) & set(review["allowed_roles"]))
    if (schedule["evidence_revision"], review["event_id"], review["baseline_id"],
            review["published_at_utc"], schedule["published_at_utc"], schedule["baseline_id"]) != (
                REVISION, EVENT, BASELINE, DATA_DATE, DATA_DATE, BASELINE):
        raise ValueError("Bay requires the issued Unit 5A schedule")
    batches = {}
    record_delivery(batches, "bay", DATA_DATE, roles)
    origin = (STATIONS["E-5101B"], OFFSET_Y_M)
    return {
        "deliveries": {"bay": batches},
        "id": "U5A-BAY-01", "provenance": "SYNTHETIC", "purpose": "planning_illustration",
        "source_manifest_sha256": SOURCE_SHA256, "event_id": EVENT, "evidence_revision": REVISION,
        "baseline_id": BASELINE, "shift_review_id": review["record_id"], "published_at_utc": DATA_DATE,
        "sheet": "510-PID-002", "master_sha256": MASTER_SHA256, "allowed_roles": roles,
        "route_geometry": review["route"]["geometry"], "clearance": None,
        "frame": {"unit": "m", "origin_m": [*origin, 0],
                  "axes": "Local plot X, Y and elevation. glTF world coordinates are X, elevation and -Y.",
                  "svg": {"units_per_m": MM_PER_M, "x": "plot_x", "y": "-elevation",
                          "origin_m": [*origin, CENTER_M]}},
        "assets": layout(master["major_equipment"]),
    }


def _illustration(b):
    """Construct one legible silhouette in mm. Only the plot footprint comes from the layout."""
    steel, bright, graphite, concrete = "#8b9da5", "#b8c6cb", "#425864", "#b0afa9"
    pieces = []

    def part(shape, name, color):
        shape.label = name
        shape.color = b.Color(color)
        pieces.append(shape)

    def tube(name, x, radius, length, color=steel, y=0, z=1500):
        axis = b.Plane(origin=(x, y, z), z_dir=(1, 0, 0))
        part(b.Solid.make_cylinder(radius, length, axis), name, color)

    def box(name, center, size, color):
        origin = [c - s / 2 for c, s in zip(center, size)]
        part(b.Solid.make_box(*size, b.Plane(origin=origin)), name, color)

    tube("Shell", -1750, 765, 3500)
    for side in (-1, 1):
        at = side * 2060
        tube("Channel", min(side * 1750, at), 765, 310)
        axis = b.Plane(origin=(at, 0, 1500), z_dir=(side, 0, 0))
        part(b.Solid.make_sphere(765, axis, angle1=0), "Head", steel)
        for offset in (-66, 66):
            tube("Joint", side * 1750 + offset - 58, 895, 116, bright)
        tube("Seam", side * 1750 - 8, 870, 16, graphite)
        for i in range(16):
            angle = tau * i / 16
            tube("Stud", side * 1750 - 167, 38, 334, graphite,
                 832 * cos(angle), 1500 + 832 * sin(angle))
        x = side * 1170
        box("Plinth", (x, 0, 125), (660, 1830, 250), concrete)
        box("Foot", (x, 0, 293), (500, 1680, 86), graphite)
        box("Saddle", (x, 0, 565), (310, 1100, 470), graphite)
        tube("Band", x - 100, 797, 200, graphite)
        for y in (-485, 485):
            box("Gusset", (x, y, 659), (176, 115, 650), graphite)
        for name, z, radius, height, color in (
            ("Nozzle", 2230, 150, 460, steel), ("Rim", 2690, 245, 97, bright), ("Opening", 2787, 135, 2, graphite)
        ):
            plane = b.Plane(origin=(side * 640, 0, z))
            part(b.Solid.make_cylinder(radius, height, plane), name, color)
    shell = b.Compound(children=pieces, label="Feed effluent exchanger")
    bounds = shell.bounding_box()
    half_width, half_depth = (d * 1000 / 2 for d in FOOTPRINT_M)
    if (bounds.min.Z < -0.001 or bounds.max.Z > 3000 or
            max(abs(bounds.min.X), abs(bounds.max.X)) > half_width or
            max(abs(bounds.min.Y), abs(bounds.max.Y)) > half_depth):
        raise ValueError("Illustration exceeds the workshop plot footprint")
    return shell


def _write_svg(b, shell, path: Path, stations_mm: dict[str, int]) -> None:
    # Front elevation preserves the plot X axis, including each station offset.
    view = shell.drawing_view((0, -15000, 1500), look_at=(0, 0, 1500))
    svg = b.ExportSVG(line_weight=18, precision=2)
    svg.add_shape(view.visible)
    svg.write(path)
    profile = ET.parse(path).getroot()
    ET.register_namespace("", SVG)
    x, y, width, height = map(float, profile.attrib["viewBox"].split())
    left = x + min(stations_mm.values()) - 420
    span = width + max(stations_mm.values()) - min(stations_mm.values()) + 840
    view_box = f"{left:g} {y - 420:g} {span:g} {height + 840:g}"
    root = ET.Element(f"{{{SVG}}}svg", {"viewBox": view_box, "fill": "none"})
    ET.SubElement(root, f"{{{SVG}}}title").text = "Unit 5A exchanger bay. Synthetic planning illustration."
    definitions = ET.SubElement(root, f"{{{SVG}}}defs")
    symbol = ET.SubElement(definitions, f"{{{SVG}}}g", {"id": "shell"})
    for layer in profile:
        for item in layer.iter():
            if "stroke" in item.attrib:
                item.set("stroke", "currentColor")
        symbol.append(layer)
    for tag, x in stations_mm.items():
        group = ET.SubElement(root, f"{{{SVG}}}g", {"id": tag, "transform": f"translate({x} 0)"})
        ET.SubElement(group, f"{{{SVG}}}use", {"href": "#shell"})
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def publish(source: Path, output: Path) -> None:
    source = source.resolve()
    if output.resolve().is_relative_to(source) or output.exists():
        raise ValueError("Use a new directory outside the issued source bundle")
    doc = study(source)
    import build123d as b

    profile = _illustration(b)
    shells = []
    origin = doc["frame"]["origin_m"][0]
    stations_mm = {asset["tag"]: (asset["center_m"][0] - origin) * MM_PER_M for asset in doc["assets"]}
    for tag, station in stations_mm.items():
        instance = copy(profile)
        instance.label = tag
        instance.location = b.Location((station, 0, 0))
        shells.append(instance)
    group = b.Compound(children=shells, label=doc["id"])
    with TemporaryDirectory(dir=output.parent) as staging:
        path = Path(staging) / "bay"
        path.mkdir()
        _write_svg(b, profile, path / "bay.svg", stations_mm)
        if not b.export_gltf(group, path / "bay.glb", binary=True, linear_deflection=1, angular_deflection=0.23):
            raise ValueError("CAD export failed")
        doc["sha256"] = {name: _sha256_bytes((path / name).read_bytes())
                         for name in ("bay.svg", "bay.glb")}
        (path / "manifest.json").write_bytes(_canonical_json(doc).encode())
        path.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    publish(args.source, args.output_dir)
