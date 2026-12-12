"""The bay is a planning illustration tied to a particular issue of the schedule."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import shutil
import struct
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

from generators.unit5a_plant_spec import build_unit5a_equipment_master
from generators.unit5a_v2_domain_bundle import build_unit5a_v2_bundle
from generators import unit5a_bay as bay


class ExchangerBay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(prefix="u5a-bay-")
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        cls.source = cls.root / "unit5a-v2"
        build_unit5a_v2_bundle(cls.source)
        cls.assets = build_unit5a_equipment_master()["major_equipment"]
        cls.rendered = cls.root / "first"
        bay.publish(cls.source, cls.rendered)

    def test_registered_layout_and_limits(self):
        doc = bay.study(self.source)
        self.assertEqual(doc["event_id"], "TAR-5A-2028")
        self.assertEqual(doc["evidence_revision"], "U5A-REVIEW-01")
        self.assertEqual(doc["published_at_utc"], "2028-03-15T00:00:00Z")
        self.assertEqual(doc["baseline_id"], "BL-TAR-5A-2028-REV1")
        self.assertEqual(doc["shift_review_id"], "SIMOPS-5A-01")
        self.assertEqual(doc["sheet"], "510-PID-002")
        self.assertNotIn("drawing", doc)
        self.assertIn("Contractor Reviewer", doc["allowed_roles"])
        self.assertEqual(doc["master_sha256"], "a5ad42adcd1a8ff4dcdc6390227fe453dc2b0c90cba0ea9b99d9d79e57e347b2")
        self.assertEqual(doc["provenance"], "SYNTHETIC")
        self.assertEqual(doc["purpose"], "planning_illustration")
        self.assertIsNone(doc["clearance"])
        geometry = doc["route_geometry"]
        self.assertEqual(geometry["status"], "unverified")
        for key in ("coordinate_system", "bundle_length_m", "pull_direction",
                    "surveyed_obstacles", "clearance_envelope"):
            self.assertIsNone(geometry[key])
        self.assertEqual([a["tag"] for a in doc["assets"]], ["E-5101A", "E-5101B", "E-5101C"])
        self.assertEqual([a["center_m"] for a in doc["assets"]],
                         [[32, 54, 1.5], [44, 54, 1.5], [56, 54, 1.5]])
        for row in doc["assets"]:
            self.assertEqual(row["footprint_m"], [6, 3])
            self.assertEqual(row["area"], "510-C")

    def test_only_delivered_bay_and_schedule_at_the_cutoff(self):
        from generators.unit5a_bay_access import require_bay_access

        source = json.loads((self.source / "bundle_manifest.json").read_bytes())
        policy = source["access_history"]
        doc = bay.study(self.source)
        stamp = doc["published_at_utc"]
        when = datetime(2028, 3, 15, tzinfo=timezone.utc)
        role = "Contractor Reviewer"
        principal = "principal-contractor-mech"

        def check(at=when, identity=principal, history=policy, study=doc):
            require_bay_access(study, history, identity, role, at)

        check()
        for allowed in doc["allowed_roles"]:
            require_bay_access(doc, policy, policy["offline_principals"][allowed], allowed, when)
        with self.assertRaises(PermissionError):
            check(at=when - timedelta(seconds=1))
        with self.assertRaises(PermissionError):
            check(identity="principal-tar-planner")
        revoked = deepcopy(policy)
        revoked["grants"][principal].append(dict(revoked["grants"][principal][0], effect="deny"))
        with self.assertRaises(PermissionError):
            check(history=revoked)
        wrong = deepcopy(doc)
        wrong["allowed_roles"].remove(role)
        with self.assertRaises(PermissionError):
            check(study=wrong)
        for dataset in ("schedule", "bay"):
            history, study = deepcopy(policy), deepcopy(doc)
            register = history["deliveries"] if dataset == "schedule" else study["deliveries"]
            receipts = register[dataset][stamp]["receipts"]
            self.assertEqual(receipts[role]["receipt_id"], f"U5A-REVIEW-01/{dataset}/{stamp}/{role}")
            receipts[role]["available_at_utc"] = "2028-03-16T00:00:00Z"
            with self.assertRaises(PermissionError):
                check(history=history, study=study)
            check(when + timedelta(days=1), history=history, study=study)
            receipts[role] = receipts["Planner"]
            with self.assertRaises(PermissionError):
                check(history=history, study=study)
            del receipts[role]
            with self.assertRaises(PermissionError):
                check(history=history, study=study)
        wrong = deepcopy(doc)
        wrong["deliveries"]["bay"] = policy["deliveries"]["schedule"]
        with self.assertRaises(PermissionError):
            check(study=wrong)

    def test_verified_bytes_only(self):
        from generators.unit5a_bay_access import read_bay

        out = self.root / "reader"
        shutil.copytree(self.rendered, out)
        master = self.root / "equipment-master.json"
        master.write_bytes((json.dumps(build_unit5a_equipment_master(), indent=2) + "\n").encode())
        pin = hashlib.sha256((out / "manifest.json").read_bytes()).hexdigest()

        def read(asset="bay.glb", digest=pin, principal="principal-contractor-mech"):
            return read_bay(out, asset, expected_sha256=digest, source=self.source, master=master,
                            principal=principal, role="Contractor Reviewer",
                            cutoff=datetime(2028, 4, 1, tzinfo=timezone.utc))

        for name in ("bay.glb", "bay.svg"):
            doc, blob = read(name)
            self.assertEqual(doc["id"], "U5A-BAY-01")
            self.assertNotIn("deliveries", doc)
            self.assertNotIn("allowed_roles", doc)
            self.assertEqual(blob, (out / name).read_bytes())
        with self.assertRaises(PermissionError):
            read(principal="principal-tar-manager")
        with self.assertRaises(ValueError):
            read(digest="")
        with self.assertRaises(ValueError):
            read("../manifest.json")
        for path in (master, out / "manifest.json", self.source / "bundle_manifest.json",
                     self.source / "schedule/unit5a-p6-baseline.json", out / "bay.glb"):
            original = path.read_bytes()
            try:
                path.write_bytes(original + b" ")
                with self.subTest(file=path), self.assertRaises(ValueError):
                    read()
            finally:
                path.write_bytes(original)

    def test_wrong_or_duplicate_master_record(self):
        for bad in ({"sheet": "510-PID-001"}, {"area": "510-D"}, {"equipment_class": "pump"},
                    {"tag": "E-5101A"}, {"status": "retired"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                records = deepcopy(self.assets)
                next(a for a in records if a["tag"] == "E-5101B").update(bad)
                bay.layout(records)

    def test_unissued_input_and_repackaged_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)
            shutil.copytree(self.source, source, dirs_exist_ok=True)
            manifest = source / "bundle_manifest.json"
            saved = manifest.read_bytes()
            manifest.write_bytes(saved + b"\n")
            with self.assertRaisesRegex(ValueError, "Manifest SHA-256"):
                bay.study(source)
            manifest.write_bytes(saved)
            schedule = source / "schedule/unit5a-p6-baseline.json"
            schedule.write_text(schedule.read_text().replace("SIMOPS-5A-01", "SIMOPS-5A-00"))
            with self.assertRaises(ValueError):
                bay.study(source)

    def test_issue_and_master_checked_even_when_bundle_verification_passes(self):
        with patch.object(bay, "DATA_DATE", "2028-01-01T00:00:00Z"), self.assertRaisesRegex(ValueError, "issued"):
            bay.study(self.source)
        master = build_unit5a_equipment_master()
        master["major_equipment"][0]["description"] += " future revision"
        with patch.object(bay, "build_unit5a_equipment_master", return_value=master), self.assertRaisesRegex(ValueError, "master"):
            bay.study(self.source)

    def test_rendered_assets_are_repeatable_and_self_contained(self):
        a = self.rendered
        b = self.root / "second"
        bay.publish(self.source, b)
        self.assertEqual({p.name for p in a.iterdir()}, {"bay.svg", "bay.glb", "manifest.json"})
        files = {p.name: p.read_bytes() for p in a.iterdir()}
        for name, content in files.items():
            self.assertEqual(content, (b / name).read_bytes())
        manifest = json.loads(files["manifest.json"])
        for name in ("bay.glb", "bay.svg"):
            self.assertEqual(manifest["sha256"][name], hashlib.sha256(files[name]).hexdigest())
        raw = files["bay.glb"]
        self.assertEqual(struct.unpack_from("<4sII", raw), (b"glTF", 2, len(raw)))
        size, kind = struct.unpack_from("<I4s", raw, 12)
        self.assertEqual(kind, b"JSON")
        doc = json.loads(raw[20:20 + size])
        self.assertEqual(len(doc["buffers"]), 1)
        self.assertNotIn("uri", doc["buffers"][0])
        self.assertFalse(doc.get("images"))
        self.assertLess(len(raw), 2_000_000)
        nodes = doc["nodes"]
        root = nodes[doc["scenes"][0]["nodes"][0]]
        for got, want in zip(root["rotation"], [-2**-.5, 0, 0, 2**-.5], strict=True):
            self.assertAlmostEqual(got, want, places=5)
        shells = [nodes[i] for i in root["children"]]
        self.assertEqual([row["name"] for row in shells], [row["tag"] for row in manifest["assets"]])
        self.assertEqual([row.get("translation", [0, 0, 0]) for row in shells],
                         [[-12, 0, 0], [0, 0, 0], [12, 0, 0]])
        for shell in shells:
            self.assertGreater(len(shell["children"]), 6)
        self.assertLess(len(files["bay.svg"]), 100_000)
        svg = ElementTree.fromstring(files["bay.svg"])
        left, top, width, height = map(float, svg.attrib["viewBox"].split())
        self.assertLess(left, -15000)
        self.assertGreater(left + width, 15000)
        self.assertLess(top, -1500)
        self.assertGreater(top + height, 1500)
        frame = manifest["frame"]
        projection = frame["svg"]
        scale = projection["units_per_m"]
        self.assertEqual((scale, projection["x"], projection["y"]), (1000, "plot_x", "-elevation"))
        ox, oy, oz = projection["origin_m"]
        self.assertEqual((ox, oy, oz), (44, 54, 1.5))
        for shell, asset in zip(shells, manifest["assets"], strict=True):
            x, y, z = asset["center_m"]
            station = (x - ox) * scale
            self.assertEqual((y, z), (oy, oz))
            self.assertLess(left / scale + ox, x - asset["footprint_m"][0] / 2)
            self.assertGreater((left + width) / scale + ox, x + asset["footprint_m"][0] / 2)
            self.assertEqual(shell.get("translation", [0, 0, 0])[0], station / scale)
            self.assertLess(oz - (top + height) / scale, 0)
            self.assertGreater(oz - top / scale, 3)
            group = next(el for el in svg if el.get("id") == shell["name"])
            self.assertEqual(group.get("transform"), f"translate({station} 0)")
        ids = {el.get("id") for el in svg.iter()}
        for shell in shells:
            self.assertIn(shell["name"], ids)
        for el in svg.iter():
            self.assertNotIn(el.tag.rsplit("}", 1)[-1], {"script", "foreignObject", "image"})
            for key, val in el.attrib.items():
                if key.endswith("href"):
                    self.assertTrue(val.startswith("#"))
        self.assertNotIn("http:", "".join(svg.itertext()))
        with self.assertRaises(ValueError):
            bay.publish(self.source, self.source)
