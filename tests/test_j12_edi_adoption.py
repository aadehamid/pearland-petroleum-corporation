#!/usr/bin/env python3
"""J12 regression tests for EDI CFG-0 adoption guards, keyed topology diffs, replay binding, and rollback."""
from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from integration.edi_adoption import (
    ADOPTION_BINDING_FIELDS,
    EDIAdoptionRegistry,
    PINNED_WP1B_CFG0_DIGEST,
    canonical_cfg0_digest,
    check_adoption_temporal_window,
    classify_adoption_replay,
    compute_adoption_request_digest,
    diff_cfg0_topologies,
    gate_operation_on_edi_adoption,
    is_self_pinned,
    validate_cfg0_integrity,
)

CFG0_PATH = REPO_ROOT / "fixtures" / "golden" / "cfg0_dexpi_topology.json"


def _load_cfg0() -> dict:
    return json.loads(CFG0_PATH.read_text(encoding="utf-8"))


def _write_json(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    return path


def _find_eq(topo: dict, tag: str) -> dict:
    for item in topo["equipment"]:
        if item["tag"] == tag:
            return item
    raise KeyError(tag)


def _find_conn(topo: dict, cid: str) -> dict:
    for item in topo["piping_connections"]:
        if item["id"] == cid:
            return item
    raise KeyError(cid)


class TestJ12EDIAdoptionGuard(unittest.TestCase):
    def test_pinned_cfg0_digest_matches_golden_fixture_and_passes_control(self) -> None:
        cfg0 = _load_cfg0()
        self.assertEqual(canonical_cfg0_digest(cfg0), PINNED_WP1B_CFG0_DIGEST)
        validate_cfg0_integrity(cfg0)
        self.assertTrue(diff_cfg0_topologies(cfg0, copy.deepcopy(cfg0))["identical"])

        with tempfile.TemporaryDirectory(prefix="ppc-j12-ctrl-") as tmp:
            reg = EDIAdoptionRegistry(Path(tmp) / "edi.db")
            try:
                receipt = reg.adopt_cfg0_topology(
                    CFG0_PATH,
                    request_id="REQ-J12-CTRL",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_cfg0_digest=PINNED_WP1B_CFG0_DIGEST,
                    expected_prior_configuration=None,
                    edi_publication_id="EDI-PUB-CFG0-V1",
                    source_approval_evidence="ADR-0054",
                    pin_source="WP-1b_ADR-0054_manifest",
                    effective_at_utc="2026-06-15T08:00:00Z",
                    known_at_utc="2026-06-15T07:55:00Z",
                    recorded_at_utc="2026-06-15T07:55:00Z",
                    expected_topology=cfg0,
                )
                self.assertEqual(receipt["outcome"], "ADOPTED")
                self.assertTrue(receipt["b7_digest_parity"])
                self.assertEqual(
                    gate_operation_on_edi_adoption(
                        reg,
                        world_id="WORLD-PPC-V1",
                        branch_id="baseline",
                        as_of_utc="2026-06-15T08:00:00Z",
                    )["status"],
                    "ALLOWED",
                )
            finally:
                reg.close()

    def test_equal_count_mutations_detected_by_diff_and_rejected(self) -> None:
        base = _load_cfg0()

        # 1. Pump swap (consistent bidirectional line_id swap, equal counts)
        pump_swap = copy.deepcopy(base)
        c_crude = _find_conn(pump_swap, "LINE-CRUDE-CHG")
        c_vgo = _find_conn(pump_swap, "LINE-VGO-HCU")
        c_crude["pumps"], c_vgo["pumps"] = c_vgo["pumps"], c_crude["pumps"]
        for tag in ("P-101A", "P-101B"):
            _find_eq(pump_swap, tag)["line_id"] = "LINE-VGO-HCU"
        for tag in ("P-201A", "P-201B"):
            _find_eq(pump_swap, tag)["line_id"] = "LINE-CRUDE-CHG"
        validate_cfg0_integrity(pump_swap)
        diff_swap = diff_cfg0_topologies(base, pump_swap)
        self.assertFalse(diff_swap["identical"])
        self.assertIn("LINE-CRUDE-CHG", diff_swap["piping_connections"]["changed"])
        self.assertIn("LINE-VGO-HCU", diff_swap["piping_connections"]["changed"])
        self.assertIn("P-101A", diff_swap["equipment"]["changed"])
        self.assertIn("P-201A", diff_swap["equipment"]["changed"])
        self.assertNotEqual(canonical_cfg0_digest(pump_swap), PINNED_WP1B_CFG0_DIGEST)

        # 2. Reversed line (from/to swapped, equal counts)
        reversed_line = copy.deepcopy(base)
        c_rev = _find_conn(reversed_line, "LINE-CRUDE-CHG")
        c_rev["from"], c_rev["to"] = c_rev["to"], c_rev["from"]
        validate_cfg0_integrity(reversed_line)
        diff_rev = diff_cfg0_topologies(base, reversed_line)
        self.assertFalse(diff_rev["identical"])
        self.assertEqual(diff_rev["piping_connections"]["reversed"], ["LINE-CRUDE-CHG"])
        self.assertIn("from", diff_rev["piping_connections"]["changed"]["LINE-CRUDE-CHG"])
        self.assertIn("to", diff_rev["piping_connections"]["changed"]["LINE-CRUDE-CHG"])

        # 3. Changed endpoint (equal counts)
        changed_ep = copy.deepcopy(base)
        _find_conn(changed_ep, "LINE-ULSD-DISP")["to"] = "TERM-02"
        validate_cfg0_integrity(changed_ep)
        diff_ep = diff_cfg0_topologies(base, changed_ep)
        self.assertFalse(diff_ep["identical"])
        self.assertEqual(
            diff_ep["piping_connections"]["changed"]["LINE-ULSD-DISP"]["to"],
            {"expected": "TERM-01", "candidate": "TERM-02"},
        )

        # 4. Changed parent_unit (equal counts)
        changed_parent = copy.deepcopy(base)
        _find_eq(changed_parent, "K-201")["parent_unit"] = "4A"
        validate_cfg0_integrity(changed_parent)
        diff_parent = diff_cfg0_topologies(base, changed_parent)
        self.assertFalse(diff_parent["identical"])
        self.assertEqual(
            diff_parent["equipment"]["changed"]["K-201"]["parent_unit"],
            {"expected": "4B", "candidate": "4A"},
        )

        # All four valid-graph mutations MUST be rejected against pinned digest and approved topology
        with tempfile.TemporaryDirectory(prefix="ppc-j12-mut-") as tmp:
            reg = EDIAdoptionRegistry(Path(tmp) / "edi.db")
            try:
                for label, mutated in (
                    ("pump-swap", pump_swap),
                    ("reversed-line", reversed_line),
                    ("changed-ep", changed_ep),
                    ("changed-parent", changed_parent),
                ):
                    p = _write_json(Path(tmp) / f"{label}.json", mutated)
                    with self.assertRaises(ValueError, msg=label):
                        reg.adopt_cfg0_topology(
                            p,
                            request_id=f"REQ-PIN-{label}",
                            world_id="WORLD-PPC-V1",
                            branch_id="baseline",
                            authorized_actor="usr-ref-ops",
                            expected_cfg0_digest=PINNED_WP1B_CFG0_DIGEST,
                        )
                    with self.assertRaises(ValueError, msg=f"expected_topology {label}"):
                        reg.adopt_cfg0_topology(
                            p,
                            request_id=f"REQ-DIFF-{label}",
                            world_id="WORLD-PPC-V1",
                            branch_id="baseline",
                            authorized_actor="usr-ref-ops",
                            expected_cfg0_digest=canonical_cfg0_digest(mutated),
                            expected_topology=base,
                        )
            finally:
                reg.close()

        # 5. Mismatched pump.line_id <-> conn["pumps"] (both directions)
        mismatch_a = copy.deepcopy(base)
        _find_eq(mismatch_a, "P-101A")["line_id"] = "LINE-VGO-HCU"
        with self.assertRaises(ValueError) as ctx_a:
            validate_cfg0_integrity(mismatch_a)
        self.assertIn("line_id", str(ctx_a.exception))

        mismatch_b = copy.deepcopy(base)
        _find_conn(mismatch_b, "LINE-CRUDE-CHG")["pumps"].remove("P-101A")
        with self.assertRaises(ValueError) as ctx_b:
            validate_cfg0_integrity(mismatch_b)
        self.assertIn("omits pump", str(ctx_b.exception))

    def test_crosswalk_omissions_report_removed_node_and_line(self) -> None:
        base = _load_cfg0()
        omitted = copy.deepcopy(base)
        omitted["equipment"] = [e for e in omitted["equipment"] if e["tag"] != "TK-101"]
        omitted["piping_connections"] = [c for c in omitted["piping_connections"] if c["id"] != "LINE-RESID-EXP"]
        # Keep P-402 consistent with removed line? Check diff regardless of integrity check.
        diff = diff_cfg0_topologies(base, omitted)
        self.assertFalse(diff["identical"])
        self.assertEqual(diff["equipment"]["removed"], ["TK-101"])
        self.assertEqual(diff["piping_connections"]["removed"], ["LINE-RESID-EXP"])
        self.assertIn({"kind": "equipment", "tag": "TK-101"}, diff["crosswalk_omissions"])
        self.assertIn({"kind": "piping_connection", "id": "LINE-RESID-EXP"}, diff["crosswalk_omissions"])

    def test_integrity_rejects_empty_duplicates_and_dangling_refs(self) -> None:
        base = _load_cfg0()

        empty_eq = copy.deepcopy(base)
        empty_eq["equipment"] = []
        with self.assertRaises(ValueError):
            validate_cfg0_integrity(empty_eq)

        empty_conn = copy.deepcopy(base)
        empty_conn["piping_connections"] = []
        with self.assertRaises(ValueError):
            validate_cfg0_integrity(empty_conn)

        dup_tag = copy.deepcopy(base)
        dup_tag["equipment"].append(copy.deepcopy(dup_tag["equipment"][0]))
        with self.assertRaises(ValueError) as ctx_tag:
            validate_cfg0_integrity(dup_tag)
        self.assertIn("duplicate equipment tag", str(ctx_tag.exception))

        dup_id = copy.deepcopy(base)
        dup_id["piping_connections"].append(copy.deepcopy(dup_id["piping_connections"][0]))
        with self.assertRaises(ValueError) as ctx_id:
            validate_cfg0_integrity(dup_id)
        self.assertIn("duplicate piping_connection id", str(ctx_id.exception))

        dangling_parent = copy.deepcopy(base)
        _find_eq(dangling_parent, "K-201")["parent_unit"] = "MISSING-UNIT"
        with self.assertRaises(ValueError) as ctx_parent:
            validate_cfg0_integrity(dangling_parent)
        self.assertIn("parent_unit", str(ctx_parent.exception))

        dangling_from = copy.deepcopy(base)
        _find_conn(dangling_from, "LINE-CRUDE-CHG")["from"] = "MISSING-SRC"
        with self.assertRaises(ValueError):
            validate_cfg0_integrity(dangling_from)

        dangling_to = copy.deepcopy(base)
        _find_conn(dangling_to, "LINE-CRUDE-CHG")["to"] = "MISSING-DST"
        with self.assertRaises(ValueError):
            validate_cfg0_integrity(dangling_to)

        dangling_pump = copy.deepcopy(base)
        _find_conn(dangling_pump, "LINE-CRUDE-CHG")["pumps"].append("P-999")
        with self.assertRaises(ValueError):
            validate_cfg0_integrity(dangling_pump)

        dangling_line = copy.deepcopy(base)
        _find_eq(dangling_line, "P-101A")["line_id"] = "LINE-MISSING"
        with self.assertRaises(ValueError):
            validate_cfg0_integrity(dangling_line)

    def test_self_pin_rejection(self) -> None:
        self.assertTrue(is_self_pinned(None))
        self.assertTrue(is_self_pinned(""))
        self.assertTrue(is_self_pinned("   "))
        self.assertTrue(is_self_pinned("self"))
        self.assertTrue(is_self_pinned("SELF_PINNED"))
        self.assertTrue(is_self_pinned("EDI-PUB-CFG0-V1", candidate_source_id="EDI-PUB-CFG0-V1"))
        self.assertTrue(
            is_self_pinned(
                PINNED_WP1B_CFG0_DIGEST,
                candidate_source_id="EDI-PUB-CFG0-V1",
                expected_digest=PINNED_WP1B_CFG0_DIGEST,
                candidate_digest=PINNED_WP1B_CFG0_DIGEST,
            )
        )
        self.assertTrue(is_self_pinned("pinned_manifest", expected_digest=""))
        self.assertTrue(is_self_pinned("pinned_manifest", candidate_digest=""))
        # expected_digest matched even when candidate_digest is None
        self.assertTrue(
            is_self_pinned(
                PINNED_WP1B_CFG0_DIGEST,
                candidate_source_id="EDI-PUB-CFG0-V1",
                expected_digest=PINNED_WP1B_CFG0_DIGEST,
                candidate_digest=None,
            )
        )
        # candidate_digest matched even when expected_digest differs or is None
        other_digest = "d" * 64
        self.assertTrue(
            is_self_pinned(
                other_digest,
                candidate_source_id="EDI-PUB-CFG0-V1",
                expected_digest=PINNED_WP1B_CFG0_DIGEST,
                candidate_digest=other_digest,
            )
        )
        self.assertTrue(
            is_self_pinned(
                other_digest,
                candidate_source_id="EDI-PUB-CFG0-V1",
                expected_digest=None,
                candidate_digest=other_digest,
            )
        )
        self.assertFalse(
            is_self_pinned(
                "pinned_manifest",
                candidate_source_id="EDI-PUB-CFG0-V1",
                expected_digest=PINNED_WP1B_CFG0_DIGEST,
                candidate_digest=other_digest,
            )
        )
        self.assertFalse(
            is_self_pinned(
                "pinned_manifest",
                candidate_source_id="EDI-PUB-CFG0-V1",
                expected_digest=PINNED_WP1B_CFG0_DIGEST,
                candidate_digest=PINNED_WP1B_CFG0_DIGEST,
            )
        )

        with tempfile.TemporaryDirectory(prefix="ppc-j12-selfpin-") as tmp:
            reg = EDIAdoptionRegistry(Path(tmp) / "edi.db")
            try:
                for bad_source in ("", "   ", "self", "EDI-PUB-CFG0-V1", PINNED_WP1B_CFG0_DIGEST):
                    with self.assertRaises(ValueError, msg=f"pin_source={bad_source!r}"):
                        reg.adopt_cfg0_topology(
                            CFG0_PATH,
                            request_id="REQ-SELFPIN",
                            world_id="WORLD-PPC-V1",
                            branch_id="baseline",
                            authorized_actor="usr-ref-ops",
                            expected_cfg0_digest=PINNED_WP1B_CFG0_DIGEST,
                            edi_publication_id="EDI-PUB-CFG0-V1",
                            pin_source=bad_source,
                        )
            finally:
                reg.close()

    def test_temporal_gating_rejects_early_use(self) -> None:
        self.assertEqual(
            check_adoption_temporal_window(
                "2026-06-15T10:00:00Z", "2026-06-15T09:00:00Z", "2026-06-15T08:59:59Z"
            ),
            "DENIED_NOT_YET_KNOWN",
        )
        self.assertEqual(
            check_adoption_temporal_window(
                "2026-06-15T10:00:00Z", "2026-06-15T09:00:00Z", "2026-06-15T09:30:00Z"
            ),
            "DENIED_NOT_YET_EFFECTIVE",
        )
        self.assertEqual(
            check_adoption_temporal_window(
                "2026-06-15T10:00:00+02:00", "2026-06-15T07:30:00Z", "2026-06-15T08:00:00Z"
            ),
            "ALLOWED",
        )
        with self.assertRaises(ValueError):
            check_adoption_temporal_window("2026-06-15T10:00:00", "2026-06-15T09:00:00Z", "2026-06-15T10:00:00Z")

        with tempfile.TemporaryDirectory(prefix="ppc-j12-time-") as tmp:
            reg = EDIAdoptionRegistry(Path(tmp) / "edi.db")
            try:
                reg.adopt_cfg0_topology(
                    CFG0_PATH,
                    request_id="REQ-TIME-1",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_cfg0_digest=PINNED_WP1B_CFG0_DIGEST,
                    effective_at_utc="2026-06-15T10:00:00Z",
                    known_at_utc="2026-06-15T09:00:00Z",
                    recorded_at_utc="2026-06-15T09:00:00Z",
                )
                self.assertEqual(
                    gate_operation_on_edi_adoption(
                        reg, world_id="WORLD-PPC-V1", branch_id="baseline", as_of_utc="2026-06-15T08:59:59Z"
                    )["status"],
                    "DENIED_NOT_YET_KNOWN",
                )
                self.assertEqual(
                    gate_operation_on_edi_adoption(
                        reg, world_id="WORLD-PPC-V1", branch_id="baseline", as_of_utc="2026-06-15T09:30:00Z"
                    )["status"],
                    "DENIED_NOT_YET_EFFECTIVE",
                )
                self.assertEqual(
                    gate_operation_on_edi_adoption(
                        reg, world_id="WORLD-PPC-V1", branch_id="baseline", as_of_utc="2026-06-15T10:00:00Z"
                    )["status"],
                    "ALLOWED",
                )
            finally:
                reg.close()

    def test_changed_retry_on_every_bound_field_returns_conflict(self) -> None:
        base_binding = {
            "action": "ADOPT",
            "world_id": "WORLD-PPC-V1",
            "branch_id": "baseline",
            "request_id": "REQ-BIND-1",
            "edi_publication_id": "EDI-PUB-CFG0-V1",
            "configuration_id": "CFG-0",
            "expected_prior_configuration": None,
            "authorized_actor": "usr-ref-ops",
            "source_approval_evidence": "ADR-0054",
            "effective_at_utc": "2026-06-15T08:00:00Z",
            "known_at_utc": "2026-06-15T07:55:00Z",
            "expected_cfg0_digest": PINNED_WP1B_CFG0_DIGEST,
            "adopted_digest": PINNED_WP1B_CFG0_DIGEST,
            "pin_source": "WP-1b_ADR-0054_manifest",
        }
        self.assertEqual(classify_adoption_replay(base_binding, dict(base_binding)), "REPLAY")

        # Equivalent UTC representation produces identical digest
        alt_tz = dict(base_binding)
        alt_tz["effective_at_utc"] = "2026-06-15T10:00:00+02:00"
        self.assertEqual(
            compute_adoption_request_digest(base_binding),
            compute_adoption_request_digest(alt_tz),
        )

        # Mutating every single bound field MUST yield CONFLICT
        mutations = {
            "action": "ROLLBACK",
            "world_id": "WORLD-OTHER",
            "branch_id": "child-1",
            "request_id": "REQ-BIND-2",
            "edi_publication_id": "EDI-PUB-CFG0-V2",
            "configuration_id": "CFG-1",
            "expected_prior_configuration": "CFG-0",
            "authorized_actor": "usr-other",
            "source_approval_evidence": "ADR-0099",
            "effective_at_utc": "2026-06-15T08:00:01Z",
            "known_at_utc": "2026-06-15T07:55:01Z",
            "expected_cfg0_digest": "a" * 64,
            "adopted_digest": "b" * 64,
            "pin_source": "other_manifest",
        }
        self.assertEqual(set(mutations), set(ADOPTION_BINDING_FIELDS))
        for field, new_val in mutations.items():
            incoming = dict(base_binding)
            incoming[field] = new_val
            self.assertEqual(
                classify_adoption_replay(base_binding, incoming),
                "CONFLICT",
                f"Expected CONFLICT when {field} changes",
            )

        # Registry-level conflict check when non-payload fields change on retry
        with tempfile.TemporaryDirectory(prefix="ppc-j12-replay-") as tmp:
            reg = EDIAdoptionRegistry(Path(tmp) / "edi.db")
            try:
                first = reg.adopt_cfg0_topology(
                    CFG0_PATH,
                    request_id="REQ-R1",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_cfg0_digest=PINNED_WP1B_CFG0_DIGEST,
                    expected_prior_configuration=None,
                    edi_publication_id="EDI-PUB-CFG0-V1",
                    source_approval_evidence="ADR-0054",
                    effective_at_utc="2026-06-15T08:00:00Z",
                    known_at_utc="2026-06-15T07:55:00Z",
                    recorded_at_utc="2026-06-15T07:55:00Z",
                    pin_source="WP-1b_manifest",
                )
                replay = reg.adopt_cfg0_topology(
                    CFG0_PATH,
                    request_id="REQ-R1",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_cfg0_digest=PINNED_WP1B_CFG0_DIGEST,
                    expected_prior_configuration=None,
                    edi_publication_id="EDI-PUB-CFG0-V1",
                    source_approval_evidence="ADR-0054",
                    effective_at_utc="2026-06-15T08:00:00Z",
                    known_at_utc="2026-06-15T07:55:00Z",
                    recorded_at_utc="2026-06-15T07:55:00Z",
                    pin_source="WP-1b_manifest",
                )
                self.assertEqual(replay, first)

                for label, override in (
                    ("actor", {"authorized_actor": "usr-impostor"}),
                    ("publication", {"edi_publication_id": "EDI-PUB-CFG0-V2"}),
                    ("approval", {"source_approval_evidence": "ADR-9999"}),
                    ("effective", {"effective_at_utc": "2026-06-15T09:00:00Z"}),
                    ("known", {"known_at_utc": "2026-06-15T07:59:00Z"}),
                    ("prior", {"expected_prior_configuration": "CFG-0"}),
                    ("pin_source", {"pin_source": "other_manifest"}),
                ):
                    kwargs = {
                        "request_id": "REQ-R1",
                        "world_id": "WORLD-PPC-V1",
                        "branch_id": "baseline",
                        "authorized_actor": "usr-ref-ops",
                        "expected_cfg0_digest": PINNED_WP1B_CFG0_DIGEST,
                        "expected_prior_configuration": None,
                        "edi_publication_id": "EDI-PUB-CFG0-V1",
                        "source_approval_evidence": "ADR-0054",
                        "effective_at_utc": "2026-06-15T08:00:00Z",
                        "known_at_utc": "2026-06-15T07:55:00Z",
                        "recorded_at_utc": "2026-06-15T07:55:00Z",
                        "pin_source": "WP-1b_manifest",
                    }
                    kwargs.update(override)
                    res = reg.adopt_cfg0_topology(CFG0_PATH, **kwargs)
                    self.assertEqual(res["outcome"], "CONFLICT", label)
            finally:
                reg.close()

    def test_rollback_to_previously_adopted_predecessor_and_rejections(self) -> None:
        cfg0 = _load_cfg0()
        cfg1 = copy.deepcopy(cfg0)
        cfg1["configuration_id"] = "CFG-1"
        cfg1["equipment"].append({"tag": "TK-501", "class": "StorageTank", "site_id": "SITE-REF-A"})
        cfg1_digest = canonical_cfg0_digest(cfg1)

        with tempfile.TemporaryDirectory(prefix="ppc-j12-rb-") as tmp:
            cfg1_path = _write_json(Path(tmp) / "cfg1.json", cfg1)
            reg = EDIAdoptionRegistry(Path(tmp) / "edi.db")
            try:
                reg.adopt_cfg0_topology(
                    CFG0_PATH,
                    request_id="REQ-RB-CFG0",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_cfg0_digest=PINNED_WP1B_CFG0_DIGEST,
                    expected_prior_configuration=None,
                    recorded_at_utc="2026-06-15T00:00:00Z",
                )
                reg.adopt_cfg0_topology(
                    cfg1_path,
                    request_id="REQ-RB-CFG1",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_cfg0_digest=cfg1_digest,
                    expected_prior_configuration="CFG-0",
                    recorded_at_utc="2026-06-15T01:00:00Z",
                )
                self.assertEqual(reg.active_configuration("WORLD-PPC-V1", "baseline"), "CFG-1")

                # Unadopted target MUST fail
                with self.assertRaises(ValueError):
                    reg.rollback_to_predecessor(
                        request_id="REQ-RB-BAD-TARGET",
                        world_id="WORLD-PPC-V1",
                        branch_id="baseline",
                        target_configuration_id="CFG-99",
                        expected_prior_configuration="CFG-1",
                        authorized_actor="usr-ref-ops",
                        recorded_at_utc="2026-06-15T02:00:00Z",
                    )

                # Target adopted only on another branch MUST fail
                reg.adopt_cfg0_topology(
                    CFG0_PATH,
                    request_id="REQ-OTHER-CFG0",
                    world_id="WORLD-PPC-V1",
                    branch_id="other-branch",
                    authorized_actor="usr-ref-ops",
                    expected_cfg0_digest=PINNED_WP1B_CFG0_DIGEST,
                    expected_prior_configuration=None,
                    recorded_at_utc="2026-06-15T00:00:00Z",
                )
                with self.assertRaises(ValueError):
                    reg.rollback_to_predecessor(
                        request_id="REQ-RB-CROSS-BRANCH",
                        world_id="WORLD-PPC-V1",
                        branch_id="other-branch",
                        target_configuration_id="CFG-1",
                        expected_prior_configuration="CFG-0",
                        authorized_actor="usr-ref-ops",
                        recorded_at_utc="2026-06-15T02:00:00Z",
                    )

                # Stale expected_prior_configuration MUST fail
                with self.assertRaises(ValueError):
                    reg.rollback_to_predecessor(
                        request_id="REQ-RB-STALE-PRIOR",
                        world_id="WORLD-PPC-V1",
                        branch_id="baseline",
                        target_configuration_id="CFG-0",
                        expected_prior_configuration="CFG-0",
                        authorized_actor="usr-ref-ops",
                        recorded_at_utc="2026-06-15T02:00:00Z",
                    )

                # Valid rollback to CFG-0 records keyed diff and updates active row
                rb = reg.rollback_to_predecessor(
                    request_id="REQ-RB-OK",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    target_configuration_id="CFG-0",
                    expected_prior_configuration="CFG-1",
                    authorized_actor="usr-ref-ops",
                    effective_at_utc="2026-06-15T02:00:00Z",
                    recorded_at_utc="2026-06-15T02:00:00Z",
                )
                self.assertEqual(rb["outcome"], "ROLLED_BACK")
                self.assertEqual(rb["rolled_back_from"], "CFG-1")
                self.assertEqual(rb["configuration_id"], "CFG-0")
                self.assertEqual(rb["topology_diff"]["equipment"]["removed"], ["TK-501"])
                self.assertEqual(reg.active_configuration("WORLD-PPC-V1", "baseline"), "CFG-0")

                # Identical replay of rollback returns identical receipt even though active is now CFG-0
                rb_replay = reg.rollback_to_predecessor(
                    request_id="REQ-RB-OK",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    target_configuration_id="CFG-0",
                    expected_prior_configuration="CFG-1",
                    authorized_actor="usr-ref-ops",
                    effective_at_utc="2026-06-15T02:00:00Z",
                    recorded_at_utc="2026-06-15T02:00:00Z",
                )
                self.assertEqual(rb_replay, rb)

                # Retry rollback with omitted known_at_utc and later recorded_at_utc stays REPLAY
                rb_replay_later_rec = reg.rollback_to_predecessor(
                    request_id="REQ-RB-OK",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    target_configuration_id="CFG-0",
                    expected_prior_configuration="CFG-1",
                    authorized_actor="usr-ref-ops",
                    effective_at_utc="2026-06-15T02:00:00Z",
                    recorded_at_utc="2026-06-15T09:59:59Z",
                )
                self.assertEqual(rb_replay_later_rec, rb)

                # Retrying existing rollback request_id with changed world/branch/unadopted target -> CONFLICT (not ValueError)
                rb_world_conflict = reg.rollback_to_predecessor(
                    request_id="REQ-RB-OK",
                    world_id="WORLD-OTHER",
                    branch_id="baseline",
                    target_configuration_id="CFG-0",
                    expected_prior_configuration="CFG-1",
                    authorized_actor="usr-ref-ops",
                    effective_at_utc="2026-06-15T02:00:00Z",
                )
                self.assertEqual(rb_world_conflict["outcome"], "CONFLICT")
                self.assertEqual(rb_world_conflict["reason"], "DIFFERENT_SCOPE_FOR_EXISTING_REQUEST_ID")

                rb_branch_conflict = reg.rollback_to_predecessor(
                    request_id="REQ-RB-OK",
                    world_id="WORLD-PPC-V1",
                    branch_id="other-branch",
                    target_configuration_id="CFG-0",
                    expected_prior_configuration="CFG-1",
                    authorized_actor="usr-ref-ops",
                    effective_at_utc="2026-06-15T02:00:00Z",
                )
                self.assertEqual(rb_branch_conflict["outcome"], "CONFLICT")
                self.assertEqual(rb_branch_conflict["reason"], "DIFFERENT_SCOPE_FOR_EXISTING_REQUEST_ID")

                rb_target_conflict = reg.rollback_to_predecessor(
                    request_id="REQ-RB-OK",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    target_configuration_id="CFG-99",
                    expected_prior_configuration="CFG-1",
                    authorized_actor="usr-ref-ops",
                    effective_at_utc="2026-06-15T02:00:00Z",
                )
                self.assertEqual(rb_target_conflict["outcome"], "CONFLICT")
                self.assertEqual(rb_target_conflict["reason"], "DIFFERENT_PAYLOAD_FOR_EXISTING_REQUEST_ID")

                # No-op self-rollback MUST be rejected and leave active record untouched
                before_self = reg.active_record("WORLD-PPC-V1", "baseline")
                with self.assertRaises(ValueError):
                    reg.rollback_to_predecessor(
                        request_id="REQ-RB-SELF",
                        world_id="WORLD-PPC-V1",
                        branch_id="baseline",
                        target_configuration_id="CFG-0",
                        expected_prior_configuration="CFG-0",
                        authorized_actor="usr-ref-ops",
                        effective_at_utc="2026-06-15T03:00:00Z",
                        recorded_at_utc="2026-06-15T03:00:00Z",
                    )
                self.assertEqual(reg.active_record("WORLD-PPC-V1", "baseline"), before_self)

                # Cross-action request_id reuse MUST return CONFLICT (never cross-action REPLAY)
                adopt_vs_rb = reg.rollback_to_predecessor(
                    request_id="REQ-RB-CFG0",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    target_configuration_id="CFG-0",
                    expected_prior_configuration=None,
                    authorized_actor="usr-ref-ops",
                    edi_publication_id="EDI-PUB-CFG0-V1",
                    source_approval_evidence="ADR-0054",
                    pin_source="pinned_manifest",
                    effective_at_utc="2026-06-15T00:00:00Z",
                )
                self.assertEqual(adopt_vs_rb["outcome"], "CONFLICT")
                self.assertEqual(adopt_vs_rb["reason"], "DIFFERENT_ACTION_FOR_EXISTING_REQUEST_ID")

                rb_vs_adopt = reg.adopt_cfg0_topology(
                    CFG0_PATH,
                    request_id="REQ-RB-OK",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_cfg0_digest=PINNED_WP1B_CFG0_DIGEST,
                    expected_prior_configuration="CFG-1",
                    edi_publication_id="EDI-ROLLBACK",
                    source_approval_evidence="ADR-0054",
                    pin_source="branch_history",
                    effective_at_utc="2026-06-15T02:00:00Z",
                )
                self.assertEqual(rb_vs_adopt["outcome"], "CONFLICT")
                self.assertEqual(rb_vs_adopt["reason"], "DIFFERENT_ACTION_FOR_EXISTING_REQUEST_ID")

                # Re-adopting CFG-0 with a modified topology MUST NOT break replay of earlier REQ-RB-OK
                cfg0_v2 = copy.deepcopy(cfg0)
                cfg0_v2["equipment"].append({"tag": "TK-502", "class": "StorageTank", "site_id": "SITE-REF-A"})
                cfg0_v2_path = _write_json(Path(tmp) / "cfg0_v2.json", cfg0_v2)
                reg.adopt_cfg0_topology(
                    cfg0_v2_path,
                    request_id="REQ-RB-CFG0-V2",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_cfg0_digest=canonical_cfg0_digest(cfg0_v2),
                    expected_prior_configuration="CFG-0",
                    recorded_at_utc="2026-06-15T04:00:00Z",
                )
                rb_replay_after_readopt = reg.rollback_to_predecessor(
                    request_id="REQ-RB-OK",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    target_configuration_id="CFG-0",
                    expected_prior_configuration="CFG-1",
                    authorized_actor="usr-ref-ops",
                    effective_at_utc="2026-06-15T02:00:00Z",
                    recorded_at_utc="2026-06-15T04:30:00Z",
                )
                self.assertEqual(rb_replay_after_readopt, rb)
            finally:
                reg.close()

    def test_known_at_default_allows_deterministic_replay_and_simulated_time(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ppc-j12-knowndef-") as tmp:
            reg = EDIAdoptionRegistry(Path(tmp) / "edi.db")
            try:
                first = reg.adopt_cfg0_topology(
                    CFG0_PATH,
                    request_id="REQ-KNOWN-DEF-1",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_cfg0_digest=PINNED_WP1B_CFG0_DIGEST,
                    recorded_at_utc="2026-06-15T00:01:00Z",
                )
                self.assertEqual(first["known_at_utc"], "2026-06-15T00:00:00Z")
                # Omitted known_at_utc with later recorded_at_utc replays identically
                replay = reg.adopt_cfg0_topology(
                    CFG0_PATH,
                    request_id="REQ-KNOWN-DEF-1",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_cfg0_digest=PINNED_WP1B_CFG0_DIGEST,
                    recorded_at_utc="2026-06-15T00:05:00Z",
                )
                self.assertEqual(replay, first)
                # Omitted recorded_at_utc and known_at_utc still passes simulated-time gate
                self.assertEqual(
                    gate_operation_on_edi_adoption(
                        reg,
                        world_id="WORLD-PPC-V1",
                        branch_id="baseline",
                        as_of_utc="2026-06-15T00:00:00Z",
                    )["status"],
                    "ALLOWED",
                )

                # Explicit known_at_utc != effective_at_utc conflicts when omitted on retry
                reg.adopt_cfg0_topology(
                    CFG0_PATH,
                    request_id="REQ-KNOWN-EXP-1",
                    world_id="WORLD-PPC-V1",
                    branch_id="branch-exp",
                    authorized_actor="usr-ref-ops",
                    expected_cfg0_digest=PINNED_WP1B_CFG0_DIGEST,
                    effective_at_utc="2026-06-15T08:00:00Z",
                    known_at_utc="2026-06-15T07:55:00Z",
                )
                conflict = reg.adopt_cfg0_topology(
                    CFG0_PATH,
                    request_id="REQ-KNOWN-EXP-1",
                    world_id="WORLD-PPC-V1",
                    branch_id="branch-exp",
                    authorized_actor="usr-ref-ops",
                    expected_cfg0_digest=PINNED_WP1B_CFG0_DIGEST,
                    effective_at_utc="2026-06-15T08:00:00Z",
                )
                self.assertEqual(conflict["outcome"], "CONFLICT")
                self.assertEqual(conflict["reason"], "DIFFERENT_BINDING_FOR_EXISTING_REQUEST_ID")
            finally:
                reg.close()

    def test_validation_and_diff_edge_cases(self) -> None:
        base = _load_cfg0()

        # Missing, None, and blank top-level configuration_id / site_id raise ValueError (not KeyError)
        for key in ("configuration_id", "site_id"):
            missing = copy.deepcopy(base)
            del missing[key]
            with self.assertRaises(ValueError, msg=f"missing {key}"):
                validate_cfg0_integrity(missing)
            for bad_val in (None, "", "   ", 123):
                bad = copy.deepcopy(base)
                bad[key] = bad_val
                with self.assertRaises(ValueError, msg=f"{key}={bad_val!r}"):
                    validate_cfg0_integrity(bad)

        # Self-parenting and self-loop piping rejected
        self_parent = copy.deepcopy(base)
        _find_eq(self_parent, "K-201")["parent_unit"] = "K-201"
        with self.assertRaises(ValueError) as ctx_sp:
            validate_cfg0_integrity(self_parent)
        self.assertIn("parent_unit", str(ctx_sp.exception))

        self_loop = copy.deepcopy(base)
        c0 = _find_conn(self_loop, "LINE-CRUDE-CHG")
        c0["to"] = c0["from"]
        with self.assertRaises(ValueError) as ctx_sl:
            validate_cfg0_integrity(self_loop)
        self.assertIn("self-loop", str(ctx_sl.exception))

        # Duplicate and keyless entries produce structural_issues and identical=False
        dup_cand = copy.deepcopy(base)
        dup_cand["equipment"].append(copy.deepcopy(dup_cand["equipment"][0]))
        dup_diff = diff_cfg0_topologies(base, dup_cand)
        self.assertFalse(dup_diff["identical"])
        self.assertTrue(any(i["issue"] == "duplicate_key" for i in dup_diff["structural_issues"]))

        keyless_cand = copy.deepcopy(base)
        keyless_cand["piping_connections"].append({"from": "CDU", "to": "TERM-01"})
        keyless_diff = diff_cfg0_topologies(base, keyless_cand)
        self.assertFalse(keyless_diff["identical"])
        self.assertTrue(any(i["issue"] == "invalid_key" for i in keyless_diff["structural_issues"]))

        # Missing key vs explicit None MUST differ
        none_cand = copy.deepcopy(base)
        none_cand["equipment"][0]["extra_note"] = None
        none_diff = diff_cfg0_topologies(base, none_cand)
        self.assertFalse(none_diff["identical"])
        tag0 = base["equipment"][0]["tag"]
        entry = none_diff["equipment"]["changed"][tag0]["extra_note"]
        self.assertFalse(entry["expected_present"])
        self.assertTrue(entry["candidate_present"])

        # bool vs int (1 vs True, 0 vs False) MUST differ
        int_base = copy.deepcopy(base)
        bool_cand = copy.deepcopy(base)
        int_base["equipment"][0]["flag"] = 1
        bool_cand["equipment"][0]["flag"] = True
        self.assertFalse(diff_cfg0_topologies(int_base, bool_cand)["identical"])
        int_base["equipment"][0]["flag"] = 0
        bool_cand["equipment"][0]["flag"] = False
        self.assertFalse(diff_cfg0_topologies(int_base, bool_cand)["identical"])

        # Unvalidated expected_topology rejected by adopt_cfg0_topology
        bad_expected = copy.deepcopy(base)
        del bad_expected["site_id"]
        with tempfile.TemporaryDirectory(prefix="ppc-j12-badexp-") as tmp:
            reg = EDIAdoptionRegistry(Path(tmp) / "edi.db")
            try:
                with self.assertRaises(ValueError):
                    reg.adopt_cfg0_topology(
                        CFG0_PATH,
                        request_id="REQ-BAD-EXP",
                        world_id="WORLD-PPC-V1",
                        branch_id="baseline",
                        authorized_actor="usr-ref-ops",
                        expected_cfg0_digest=PINNED_WP1B_CFG0_DIGEST,
                        expected_topology=bad_expected,
                    )
            finally:
                reg.close()

    def test_legacy_main_schema_migrates_cleanly_across_restart(self) -> None:
        import sqlite3

        with tempfile.TemporaryDirectory(prefix="ppc-j12-legacy-") as tmp:
            db_path = Path(tmp) / "legacy_edi.db"
            conn = sqlite3.connect(str(db_path))
            conn.executescript(
                """
                CREATE TABLE edi_adoption_receipts (
                    request_id TEXT PRIMARY KEY,
                    world_id TEXT NOT NULL,
                    branch_id TEXT NOT NULL,
                    adopted_digest TEXT NOT NULL,
                    receipt_json TEXT NOT NULL
                );
                CREATE TABLE edi_branch_configurations (
                    world_id TEXT NOT NULL,
                    branch_id TEXT NOT NULL,
                    active_configuration_id TEXT NOT NULL,
                    adopted_digest TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL,
                    PRIMARY KEY (world_id, branch_id)
                );
                """
            )
            legacy_receipt = {
                "outcome": "ADOPTED",
                "request_id": "REQ-LEGACY-1",
                "world_id": "WORLD-PPC-V1",
                "branch_id": "baseline",
                "edi_publication_id": "EDI-PUB-CFG0-V1",
                "configuration_id": "CFG-0",
                "expected_prior_configuration": None,
                "authorized_actor": "usr-ref-ops",
                "source_approval_evidence": "ADR-0054",
                "effective_at_utc": "2026-06-15T00:00:00Z",
                "recorded_at_utc": "2026-06-15T00:00:00Z",
                "expected_cfg0_digest": PINNED_WP1B_CFG0_DIGEST,
                "adopted_digest": PINNED_WP1B_CFG0_DIGEST,
            }
            conn.execute(
                "INSERT INTO edi_adoption_receipts VALUES (?, ?, ?, ?, ?)",
                (
                    "REQ-LEGACY-1",
                    "WORLD-PPC-V1",
                    "baseline",
                    PINNED_WP1B_CFG0_DIGEST,
                    json.dumps(legacy_receipt, sort_keys=True),
                ),
            )
            conn.execute(
                "INSERT INTO edi_branch_configurations VALUES (?, ?, ?, ?, ?)",
                (
                    "WORLD-PPC-V1",
                    "baseline",
                    "CFG-0",
                    PINNED_WP1B_CFG0_DIGEST,
                    "2026-06-15T00:00:00Z",
                ),
            )
            conn.commit()
            conn.close()

            reg = EDIAdoptionRegistry(db_path)
            try:
                rec = reg.active_record("WORLD-PPC-V1", "baseline")
                self.assertIsNotNone(rec)
                assert rec is not None
                self.assertEqual(rec["effective_at_utc"], "2026-06-15T00:00:00Z")
                self.assertEqual(rec["known_at_utc"], "2026-06-15T00:00:00Z")

                from integration.edi_adoption import _row_to_binding

                migrated_row = reg.conn.execute(
                    "SELECT * FROM edi_adoption_receipts WHERE request_id = ?",
                    ("REQ-LEGACY-1",),
                ).fetchone()
                self.assertIsNotNone(migrated_row)
                assert migrated_row is not None
                expected_digest = compute_adoption_request_digest(_row_to_binding(migrated_row))
                self.assertEqual(migrated_row["request_digest"], expected_digest)
                self.assertEqual(migrated_row["pin_source"], "legacy_migrated")

                allowed_explicit = gate_operation_on_edi_adoption(
                    reg,
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    as_of_utc="2026-06-15T00:00:00Z",
                )
                self.assertEqual(allowed_explicit["status"], "ALLOWED")

                allowed_default = gate_operation_on_edi_adoption(
                    reg,
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                )
                self.assertEqual(allowed_default["status"], "ALLOWED")

                denied_early = gate_operation_on_edi_adoption(
                    reg,
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    as_of_utc="2026-06-14T23:59:59Z",
                )
                self.assertEqual(denied_early["status"], "DENIED_NOT_YET_KNOWN")

                replay = reg.adopt_cfg0_topology(
                    CFG0_PATH,
                    request_id="REQ-LEGACY-1",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_cfg0_digest=PINNED_WP1B_CFG0_DIGEST,
                    pin_source="legacy_migrated",
                )
                self.assertEqual(replay["outcome"], "ADOPTED")
                self.assertEqual(replay, legacy_receipt)

                conflict_default = reg.adopt_cfg0_topology(
                    CFG0_PATH,
                    request_id="REQ-LEGACY-1",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_cfg0_digest=PINNED_WP1B_CFG0_DIGEST,
                )
                self.assertEqual(conflict_default["outcome"], "CONFLICT")
                self.assertEqual(conflict_default["prior_request_digest"], expected_digest)

                # Confirm edi_branch_history was seeded once for CFG-0 and stays idempotent across reopen.
                hist_rows = reg.conn.execute(
                    "SELECT configuration_id, adopted_digest, action, topology_json FROM edi_branch_history "
                    "WHERE world_id = ? AND branch_id = ?",
                    ("WORLD-PPC-V1", "baseline"),
                ).fetchall()
                self.assertEqual(len(hist_rows), 1)
                self.assertEqual(hist_rows[0]["configuration_id"], "CFG-0")
                self.assertEqual(hist_rows[0]["adopted_digest"], PINNED_WP1B_CFG0_DIGEST)
                self.assertEqual(hist_rows[0]["action"], "ADOPT")
                self.assertTrue(json.loads(hist_rows[0]["topology_json"])["topology_unavailable"])

                # Cursor PR #173 repro: adopt CFG-1 after upgrade, then roll back to pre-J12 CFG-0.
                cfg1 = _load_cfg0()
                cfg1["configuration_id"] = "CFG-1"
                cfg1["equipment"].append({"tag": "TK-501", "class": "StorageTank", "site_id": "SITE-REF-A"})
                cfg1_path = _write_json(Path(tmp) / "cfg1.json", cfg1)
                cfg1_digest = canonical_cfg0_digest(cfg1)
                res_cfg1 = reg.adopt_cfg0_topology(
                    cfg1_path,
                    request_id="REQ-POST-UPGRADE-CFG1",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_prior_configuration="CFG-0",
                    expected_cfg0_digest=cfg1_digest,
                    effective_at_utc="2026-06-15T01:00:00Z",
                    recorded_at_utc="2026-06-15T01:00:00Z",
                )
                self.assertEqual(res_cfg1["outcome"], "ADOPTED")

                rb = reg.rollback_to_predecessor(
                    request_id="REQ-RB-TO-LEGACY-CFG0",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    target_configuration_id="CFG-0",
                    expected_prior_configuration="CFG-1",
                    authorized_actor="usr-ref-ops",
                    effective_at_utc="2026-06-15T02:00:00Z",
                    recorded_at_utc="2026-06-15T02:00:00Z",
                )
                self.assertEqual(rb["outcome"], "ROLLED_BACK")
                self.assertEqual(rb["configuration_id"], "CFG-0")
                self.assertEqual(rb["adopted_digest"], PINNED_WP1B_CFG0_DIGEST)
                self.assertIsNone(rb["topology_diff"])
                self.assertEqual(rb["topology_diff_status"], "UNAVAILABLE_LEGACY_MIGRATED")
                self.assertEqual(reg.active_configuration("WORLD-PPC-V1", "baseline"), "CFG-0")

                # Rollback replay returns identical receipt.
                rb_replay = reg.rollback_to_predecessor(
                    request_id="REQ-RB-TO-LEGACY-CFG0",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    target_configuration_id="CFG-0",
                    expected_prior_configuration="CFG-1",
                    authorized_actor="usr-ref-ops",
                    effective_at_utc="2026-06-15T02:00:00Z",
                    recorded_at_utc="2026-06-15T02:00:00Z",
                )
                self.assertEqual(rb_replay, rb)

                # Rolling forward from legacy CFG-0 back to CFG-1 restores full topology metadata.
                rb_fwd = reg.rollback_to_predecessor(
                    request_id="REQ-RB-FWD-TO-CFG1",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    target_configuration_id="CFG-1",
                    expected_prior_configuration="CFG-0",
                    authorized_actor="usr-ref-ops",
                    effective_at_utc="2026-06-15T03:00:00Z",
                    recorded_at_utc="2026-06-15T03:00:00Z",
                )
                self.assertEqual(rb_fwd["outcome"], "ROLLED_BACK")
                self.assertEqual(rb_fwd["configuration_id"], "CFG-1")
                self.assertEqual(rb_fwd["adopted_digest"], cfg1_digest)
                self.assertIsNone(rb_fwd["topology_diff"])
                self.assertEqual(rb_fwd["topology_diff_status"], "UNAVAILABLE_LEGACY_MIGRATED")
                self.assertEqual(rb_fwd["equipment_count"], len(cfg1["equipment"]))
            finally:
                reg.close()

            # Reopening does not duplicate migrated edi_branch_history rows.
            reg2 = EDIAdoptionRegistry(db_path)
            try:
                hist_count = reg2.conn.execute(
                    "SELECT COUNT(*) FROM edi_branch_history WHERE world_id = ? AND branch_id = ?",
                    ("WORLD-PPC-V1", "baseline"),
                ).fetchone()[0]
                self.assertEqual(hist_count, 4)
            finally:
                reg2.close()

    def test_history_backfill_ordering_sentinel_spoofing_and_missing_metadata(self) -> None:
        import sqlite3

        cfg0 = _load_cfg0()
        cfg0_new = copy.deepcopy(cfg0)
        cfg0_new["equipment"].append({"tag": "TK-500", "class": "StorageTank", "site_id": "SITE-REF-A"})
        cfg0_new_digest = canonical_cfg0_digest(cfg0_new)
        cfg1 = copy.deepcopy(cfg0)
        cfg1["configuration_id"] = "CFG-1"
        cfg1["equipment"].append({"tag": "TK-501", "class": "StorageTank", "site_id": "SITE-REF-A"})
        cfg1_digest = canonical_cfg0_digest(cfg1)
        cfg2 = copy.deepcopy(cfg1)
        cfg2["configuration_id"] = "CFG-2"
        cfg2["equipment"].append({"tag": "TK-502", "class": "StorageTank", "site_id": "SITE-REF-A"})
        cfg2_digest = canonical_cfg0_digest(cfg2)

        # 1. Partial migration with existing post-upgrade history: legacy row inserts before existing IDs.
        with tempfile.TemporaryDirectory(prefix="ppc-j12-hist-order-") as tmp:
            db_path = Path(tmp) / "order.db"
            reg = EDIAdoptionRegistry(db_path)
            try:
                cfg0_new_path = _write_json(Path(tmp) / "cfg0_new.json", cfg0_new)
                cfg1_path = _write_json(Path(tmp) / "cfg1.json", cfg1)
                cfg2_path = _write_json(Path(tmp) / "cfg2.json", cfg2)
                reg.adopt_cfg0_topology(
                    cfg0_new_path,
                    request_id="REQ-NEW-CFG0",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_cfg0_digest=cfg0_new_digest,
                    effective_at_utc="2026-06-15T01:00:00Z",
                    recorded_at_utc="2026-06-15T01:00:00Z",
                )
                reg.adopt_cfg0_topology(
                    cfg1_path,
                    request_id="REQ-NEW-CFG1",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_prior_configuration="CFG-0",
                    expected_cfg0_digest=cfg1_digest,
                    effective_at_utc="2026-06-15T02:00:00Z",
                    recorded_at_utc="2026-06-15T02:00:00Z",
                )
                reg.adopt_cfg0_topology(
                    cfg2_path,
                    request_id="REQ-NEW-CFG2",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_prior_configuration="CFG-1",
                    expected_cfg0_digest=cfg2_digest,
                    effective_at_utc="2026-06-15T03:00:00Z",
                    recorded_at_utc="2026-06-15T03:00:00Z",
                )
                # Inject a legacy CFG-0 receipt with an older digest that has no history row.
                legacy_binding = {
                    "action": "ADOPT",
                    "request_id": "REQ-OLD-LEGACY-CFG0",
                    "world_id": "WORLD-PPC-V1",
                    "branch_id": "baseline",
                    "edi_publication_id": "EDI-PUB-CFG0-V1",
                    "configuration_id": "CFG-0",
                    "expected_prior_configuration": None,
                    "authorized_actor": "usr-ref-ops",
                    "source_approval_evidence": "ADR-0054",
                    "effective_at_utc": "2026-06-14T00:00:00Z",
                    "known_at_utc": "2026-06-14T00:00:00Z",
                    "expected_cfg0_digest": PINNED_WP1B_CFG0_DIGEST,
                    "adopted_digest": PINNED_WP1B_CFG0_DIGEST,
                    "pin_source": "legacy_migrated",
                }
                reg.conn.execute(
                    """
                    INSERT INTO edi_adoption_receipts (
                        request_id, world_id, branch_id, action, edi_publication_id,
                        configuration_id, expected_prior_configuration, authorized_actor,
                        source_approval_evidence, effective_at_utc, known_at_utc,
                        expected_cfg0_digest, adopted_digest, pin_source, request_digest,
                        topology_diff_json, receipt_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "REQ-OLD-LEGACY-CFG0",
                        "WORLD-PPC-V1",
                        "baseline",
                        "ADOPT",
                        "EDI-PUB-CFG0-V1",
                        "CFG-0",
                        None,
                        "usr-ref-ops",
                        "ADR-0054",
                        "2026-06-14T00:00:00Z",
                        "2026-06-14T00:00:00Z",
                        PINNED_WP1B_CFG0_DIGEST,
                        PINNED_WP1B_CFG0_DIGEST,
                        "legacy_migrated",
                        compute_adoption_request_digest(legacy_binding),
                        None,
                        json.dumps({"outcome": "ADOPTED", "configuration_id": "CFG-0", "recorded_at_utc": "2026-06-14T00:00:00Z"}),
                    ),
                )
                reg.conn.commit()
            finally:
                reg.close()

            reg2 = EDIAdoptionRegistry(db_path)
            try:
                old_id = reg2.conn.execute(
                    "SELECT history_id FROM edi_branch_history WHERE request_id = ?",
                    ("REQ-OLD-LEGACY-CFG0",),
                ).fetchone()[0]
                new_id = reg2.conn.execute(
                    "SELECT history_id FROM edi_branch_history WHERE request_id = ?",
                    ("REQ-NEW-CFG0",),
                ).fetchone()[0]
                self.assertLess(old_id, new_id)

                # Rolling back CFG-2 -> CFG-1 still computes the real diff.
                rb_1 = reg2.rollback_to_predecessor(
                    request_id="REQ-RB-2-TO-1",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    target_configuration_id="CFG-1",
                    expected_prior_configuration="CFG-2",
                    authorized_actor="usr-ref-ops",
                    effective_at_utc="2026-06-15T04:00:00Z",
                    recorded_at_utc="2026-06-15T04:00:00Z",
                )
                self.assertEqual(rb_1["topology_diff"]["equipment"]["removed"], ["TK-502"])
                self.assertNotIn("topology_diff_status", rb_1)

                # Rolling back CFG-1 -> CFG-0 selects the newer D0_new adoption, not stale legacy D0_old.
                rb_0 = reg2.rollback_to_predecessor(
                    request_id="REQ-RB-1-TO-0",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    target_configuration_id="CFG-0",
                    expected_prior_configuration="CFG-1",
                    authorized_actor="usr-ref-ops",
                    effective_at_utc="2026-06-15T05:00:00Z",
                    recorded_at_utc="2026-06-15T05:00:00Z",
                )
                self.assertEqual(rb_0["adopted_digest"], cfg0_new_digest)
                self.assertEqual(rb_0["topology_diff"]["equipment"]["removed"], ["TK-501"])
            finally:
                reg2.close()

        # 2. Candidate CFG-0 JSON carrying spoofed sentinel keys cannot suppress diffs or fake counts.
        with tempfile.TemporaryDirectory(prefix="ppc-j12-spoof-") as tmp:
            spoof = copy.deepcopy(cfg0)
            spoof["topology_unavailable"] = True
            spoof["equipment_count"] = 999
            spoof["connection_count"] = 999
            spoof_path = _write_json(Path(tmp) / "cfg0_spoof.json", spoof)
            cfg1_path = _write_json(Path(tmp) / "cfg1.json", cfg1)
            reg = EDIAdoptionRegistry(Path(tmp) / "spoof.db")
            try:
                reg.adopt_cfg0_topology(
                    spoof_path,
                    request_id="REQ-SPOOF-0",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_cfg0_digest=PINNED_WP1B_CFG0_DIGEST,
                    effective_at_utc="2026-06-15T00:00:00Z",
                    recorded_at_utc="2026-06-15T00:00:00Z",
                )
                reg.adopt_cfg0_topology(
                    cfg1_path,
                    request_id="REQ-SPOOF-1",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_prior_configuration="CFG-0",
                    expected_cfg0_digest=cfg1_digest,
                    effective_at_utc="2026-06-15T01:00:00Z",
                    recorded_at_utc="2026-06-15T01:00:00Z",
                )
                rb = reg.rollback_to_predecessor(
                    request_id="REQ-RB-SPOOF",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    target_configuration_id="CFG-0",
                    expected_prior_configuration="CFG-1",
                    authorized_actor="usr-ref-ops",
                    effective_at_utc="2026-06-15T02:00:00Z",
                    recorded_at_utc="2026-06-15T02:00:00Z",
                )
                self.assertNotIn("topology_diff_status", rb)
                self.assertEqual(rb["topology_diff"]["equipment"]["removed"], ["TK-501"])
                self.assertEqual(rb["equipment_count"], len(cfg0["equipment"]))
                self.assertEqual(rb["connection_count"], len(cfg0["piping_connections"]))
                with self.assertRaises(ValueError):
                    reg.rollback_to_predecessor(
                        request_id="REQ-RB-BLANK-TARGET",
                        world_id="WORLD-PPC-V1",
                        branch_id="baseline",
                        target_configuration_id="   ",
                        expected_prior_configuration="CFG-0",
                        authorized_actor="usr-ref-ops",
                    )
            finally:
                reg.close()

        # 3. Missing configuration_id in legacy receipt falls back to branch active_configuration_id.
        with tempfile.TemporaryDirectory(prefix="ppc-j12-miss-cfg-") as tmp:
            db_path = Path(tmp) / "miss_cfg.db"
            conn = sqlite3.connect(str(db_path))
            conn.executescript(
                """
                CREATE TABLE edi_adoption_receipts (
                    request_id TEXT PRIMARY KEY,
                    world_id TEXT NOT NULL,
                    branch_id TEXT NOT NULL,
                    adopted_digest TEXT NOT NULL,
                    receipt_json TEXT NOT NULL
                );
                CREATE TABLE edi_branch_configurations (
                    world_id TEXT NOT NULL,
                    branch_id TEXT NOT NULL,
                    active_configuration_id TEXT NOT NULL,
                    adopted_digest TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL,
                    PRIMARY KEY (world_id, branch_id)
                );
                """
            )
            conn.execute(
                "INSERT INTO edi_adoption_receipts VALUES (?, ?, ?, ?, ?)",
                (
                    "REQ-NO-CFG-ID",
                    "WORLD-PPC-V1",
                    "baseline",
                    PINNED_WP1B_CFG0_DIGEST,
                    json.dumps(
                        {
                            "outcome": "ADOPTED",
                            "site_id": "SITE-REF-A",
                            "equipment_count": len(cfg0["equipment"]),
                            "connection_count": len(cfg0["piping_connections"]),
                            "effective_at_utc": "2026-06-15T00:00:00Z",
                            "recorded_at_utc": "2026-06-15T00:00:00Z",
                        }
                    ),
                ),
            )
            conn.execute(
                "INSERT INTO edi_branch_configurations VALUES (?, ?, ?, ?, ?)",
                ("WORLD-PPC-V1", "baseline", "CFG-0", PINNED_WP1B_CFG0_DIGEST, "2026-06-15T00:00:00Z"),
            )
            conn.commit()
            conn.close()
            reg = EDIAdoptionRegistry(db_path)
            try:
                rows = reg.conn.execute("SELECT configuration_id, topology_json FROM edi_branch_history").fetchall()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["configuration_id"], "CFG-0")
                self.assertEqual(json.loads(rows[0]["topology_json"])["site_id"], "SITE-REF-A")
            finally:
                reg.close()

        # 4. Multi-branch ordering: active branch row gets a higher history_id than an older superseded
        #    legacy receipt on the same branch while both stay strictly below pre-existing other-branch rows.
        with tempfile.TemporaryDirectory(prefix="ppc-j12-multi-branch-order-") as tmp:
            db_path = Path(tmp) / "multi.db"
            reg = EDIAdoptionRegistry(db_path)
            try:
                cfg0_path = _write_json(Path(tmp) / "cfg0.json", cfg0)
                cfg1_path = _write_json(Path(tmp) / "cfg1.json", cfg1)
                reg.adopt_cfg0_topology(
                    cfg0_path,
                    request_id="REQ-OTHER",
                    world_id="WORLD-PPC-V1",
                    branch_id="other-branch",
                    authorized_actor="usr-ref-ops",
                    expected_cfg0_digest=PINNED_WP1B_CFG0_DIGEST,
                    effective_at_utc="2026-06-15T00:00:00Z",
                    recorded_at_utc="2026-06-15T00:00:00Z",
                )
                old_binding = {
                    "action": "ADOPT",
                    "request_id": "REQ-BASE-OLD",
                    "world_id": "WORLD-PPC-V1",
                    "branch_id": "baseline",
                    "edi_publication_id": "EDI-PUB-CFG0-V1",
                    "configuration_id": "CFG-0",
                    "expected_prior_configuration": None,
                    "authorized_actor": "usr-ref-ops",
                    "source_approval_evidence": "ADR-0054",
                    "effective_at_utc": "2026-06-13T00:00:00Z",
                    "known_at_utc": "2026-06-13T00:00:00Z",
                    "expected_cfg0_digest": PINNED_WP1B_CFG0_DIGEST,
                    "adopted_digest": PINNED_WP1B_CFG0_DIGEST,
                    "pin_source": "legacy_migrated",
                }
                reg.conn.execute(
                    """
                    INSERT INTO edi_adoption_receipts (
                        request_id, world_id, branch_id, action, edi_publication_id,
                        configuration_id, expected_prior_configuration, authorized_actor,
                        source_approval_evidence, effective_at_utc, known_at_utc,
                        expected_cfg0_digest, adopted_digest, pin_source, request_digest,
                        topology_diff_json, receipt_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "REQ-BASE-OLD",
                        "WORLD-PPC-V1",
                        "baseline",
                        "ADOPT",
                        "EDI-PUB-CFG0-V1",
                        "CFG-0",
                        None,
                        "usr-ref-ops",
                        "ADR-0054",
                        "2026-06-13T00:00:00Z",
                        "2026-06-13T00:00:00Z",
                        PINNED_WP1B_CFG0_DIGEST,
                        PINNED_WP1B_CFG0_DIGEST,
                        "legacy_migrated",
                        compute_adoption_request_digest(old_binding),
                        None,
                        json.dumps({"outcome": "ADOPTED", "configuration_id": "CFG-0", "recorded_at_utc": "2026-06-13T00:00:00Z"}),
                    ),
                )
                reg.conn.execute(
                    """
                    INSERT INTO edi_branch_configurations (
                        world_id, branch_id, active_configuration_id, adopted_digest,
                        effective_at_utc, known_at_utc, updated_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "WORLD-PPC-V1",
                        "baseline",
                        "CFG-0",
                        cfg0_new_digest,
                        "2026-06-14T00:00:00Z",
                        "2026-06-14T00:00:00Z",
                        "2026-06-14T00:00:00Z",
                    ),
                )
                reg.conn.commit()
            finally:
                reg.close()

            reg2 = EDIAdoptionRegistry(db_path)
            try:
                old_id = reg2.conn.execute(
                    "SELECT history_id FROM edi_branch_history WHERE request_id = ?",
                    ("REQ-BASE-OLD",),
                ).fetchone()[0]
                active_id = reg2.conn.execute(
                    "SELECT history_id FROM edi_branch_history WHERE branch_id = 'baseline' AND adopted_digest = ?",
                    (cfg0_new_digest,),
                ).fetchone()[0]
                other_id = reg2.conn.execute(
                    "SELECT history_id FROM edi_branch_history WHERE request_id = ?",
                    ("REQ-OTHER",),
                ).fetchone()[0]
                self.assertLess(old_id, active_id)
                self.assertLess(active_id, other_id)

                reg2.adopt_cfg0_topology(
                    cfg1_path,
                    request_id="REQ-BASE-CFG1",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_prior_configuration="CFG-0",
                    expected_cfg0_digest=cfg1_digest,
                    effective_at_utc="2026-06-15T01:00:00Z",
                    recorded_at_utc="2026-06-15T01:00:00Z",
                )
                rb = reg2.rollback_to_predecessor(
                    request_id="REQ-BASE-RB",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    target_configuration_id="CFG-0",
                    expected_prior_configuration="CFG-1",
                    authorized_actor="usr-ref-ops",
                    effective_at_utc="2026-06-15T02:00:00Z",
                    recorded_at_utc="2026-06-15T02:00:00Z",
                )
                self.assertEqual(rb["adopted_digest"], cfg0_new_digest)
            finally:
                reg2.close()

        # 5. Rollback-only history seeds a synthetic ADOPT row so rollback targets stay restorable.
        with tempfile.TemporaryDirectory(prefix="ppc-j12-rb-only-") as tmp:
            db_path = Path(tmp) / "rb_only.db"
            reg = EDIAdoptionRegistry(db_path)
            try:
                reg.conn.execute(
                    """
                    INSERT INTO edi_branch_configurations (
                        world_id, branch_id, active_configuration_id, adopted_digest,
                        effective_at_utc, known_at_utc, updated_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    ("WORLD-PPC-V1", "baseline", "CFG-0", PINNED_WP1B_CFG0_DIGEST, "2026-06-15T00:00:00Z", "2026-06-15T00:00:00Z", "2026-06-15T00:00:00Z"),
                )
                reg.conn.execute(
                    """
                    INSERT INTO edi_branch_history (
                        world_id, branch_id, request_id, configuration_id, adopted_digest,
                        effective_at_utc, known_at_utc, recorded_at_utc, topology_json,
                        topology_diff_json, action
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    ("WORLD-PPC-V1", "baseline", "REQ-RB-ONLY", "CFG-0", PINNED_WP1B_CFG0_DIGEST, "2026-06-15T00:00:00Z", "2026-06-15T00:00:00Z", "2026-06-15T00:00:00Z", "{}", None, "ROLLBACK"),
                )
                reg.conn.commit()
            finally:
                reg.close()

            reg2 = EDIAdoptionRegistry(db_path)
            try:
                adopt_rows = reg2.conn.execute(
                    "SELECT action, configuration_id FROM edi_branch_history WHERE branch_id = 'baseline' AND action = 'ADOPT'"
                ).fetchall()
                self.assertEqual(len(adopt_rows), 1)
                self.assertEqual(adopt_rows[0]["configuration_id"], "CFG-0")
            finally:
                reg2.close()

        # 6. Whitespace active_configuration_id stays idempotent across reopen (no duplicate inserts).
        with tempfile.TemporaryDirectory(prefix="ppc-j12-ws-cfg-") as tmp:
            db_path = Path(tmp) / "ws_cfg.db"
            reg = EDIAdoptionRegistry(db_path)
            try:
                reg.conn.execute(
                    """
                    INSERT INTO edi_branch_configurations (
                        world_id, branch_id, active_configuration_id, adopted_digest,
                        effective_at_utc, known_at_utc, updated_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    ("WORLD-PPC-V1", "baseline", " CFG-0 ", PINNED_WP1B_CFG0_DIGEST, "2026-06-15T00:00:00Z", "2026-06-15T00:00:00Z", "2026-06-15T00:00:00Z"),
                )
                reg.conn.commit()
            finally:
                reg.close()

            for _ in range(2):
                r = EDIAdoptionRegistry(db_path)
                try:
                    cnt = r.conn.execute("SELECT COUNT(*) FROM edi_branch_history WHERE branch_id = 'baseline'").fetchone()[0]
                    self.assertEqual(cnt, 1)
                finally:
                    r.close()

        # 7. Missing current_hist fails closed instead of diffing a wrong configuration.
        with tempfile.TemporaryDirectory(prefix="ppc-j12-miss-cur-hist-") as tmp:
            db_path = Path(tmp) / "miss_cur.db"
            cfg0_path = _write_json(Path(tmp) / "cfg0.json", cfg0)
            cfg1_path = _write_json(Path(tmp) / "cfg1.json", cfg1)
            reg = EDIAdoptionRegistry(db_path)
            try:
                reg.adopt_cfg0_topology(
                    cfg0_path,
                    request_id="REQ-MC-0",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_cfg0_digest=PINNED_WP1B_CFG0_DIGEST,
                    effective_at_utc="2026-06-15T00:00:00Z",
                    recorded_at_utc="2026-06-15T00:00:00Z",
                )
                reg.adopt_cfg0_topology(
                    cfg1_path,
                    request_id="REQ-MC-1",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_prior_configuration="CFG-0",
                    expected_cfg0_digest=cfg1_digest,
                    effective_at_utc="2026-06-15T01:00:00Z",
                    recorded_at_utc="2026-06-15T01:00:00Z",
                )
                reg.conn.execute("DELETE FROM edi_branch_history WHERE configuration_id = 'CFG-1'")
                reg.conn.commit()
                with self.assertRaises(ValueError):
                    reg.rollback_to_predecessor(
                        request_id="REQ-MC-RB",
                        world_id="WORLD-PPC-V1",
                        branch_id="baseline",
                        target_configuration_id="CFG-0",
                        expected_prior_configuration="CFG-1",
                        authorized_actor="usr-ref-ops",
                        effective_at_utc="2026-06-15T02:00:00Z",
                        recorded_at_utc="2026-06-15T02:00:00Z",
                    )
            finally:
                reg.close()

        # 8. Missing configuration_id in both receipt and branch fails closed.
        with tempfile.TemporaryDirectory(prefix="ppc-j12-no-cfg-anywhere-") as tmp:
            db_path = Path(tmp) / "no_cfg.db"
            conn = sqlite3.connect(str(db_path))
            conn.executescript(
                """
                CREATE TABLE edi_adoption_receipts (
                    request_id TEXT PRIMARY KEY,
                    world_id TEXT NOT NULL,
                    branch_id TEXT NOT NULL,
                    adopted_digest TEXT NOT NULL,
                    receipt_json TEXT NOT NULL
                );
                CREATE TABLE edi_branch_configurations (
                    world_id TEXT NOT NULL,
                    branch_id TEXT NOT NULL,
                    active_configuration_id TEXT NOT NULL,
                    adopted_digest TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL,
                    PRIMARY KEY (world_id, branch_id)
                );
                """
            )
            conn.execute(
                "INSERT INTO edi_adoption_receipts VALUES (?, ?, ?, ?, ?)",
                (
                    "REQ-ORPHAN",
                    "WORLD-PPC-V1",
                    "baseline",
                    PINNED_WP1B_CFG0_DIGEST,
                    json.dumps({"outcome": "ADOPTED", "effective_at_utc": "2026-06-15T00:00:00Z"}),
                ),
            )
            conn.commit()
            conn.close()
            with self.assertRaises(ValueError):
                EDIAdoptionRegistry(db_path)

        # 9. Malformed updated_at_utc on a branch row missing history fails closed.
        with tempfile.TemporaryDirectory(prefix="ppc-j12-bad-branch-ts-") as tmp:
            db_path = Path(tmp) / "bad_branch_ts.db"
            reg = EDIAdoptionRegistry(db_path)
            try:
                reg.conn.execute(
                    """
                    INSERT INTO edi_branch_configurations (
                        world_id, branch_id, active_configuration_id, adopted_digest,
                        effective_at_utc, known_at_utc, updated_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "WORLD-PPC-V1",
                        "baseline",
                        "CFG-0",
                        PINNED_WP1B_CFG0_DIGEST,
                        "2026-06-15T00:00:00Z",
                        "2026-06-15T00:00:00Z",
                        "not-a-timestamp",
                    ),
                )
                reg.conn.commit()
            finally:
                reg.close()
            with self.assertRaises(ValueError):
                EDIAdoptionRegistry(db_path)

    def test_legacy_migration_rejects_bad_timestamps_and_backfills_partial_schema(self) -> None:
        import sqlite3
        from integration.edi_adoption import _row_to_binding

        # 1. Missing/malformed timestamps fail closed without committing partial updates.
        with tempfile.TemporaryDirectory(prefix="ppc-j12-bad-ts-") as tmp:
            db_path = Path(tmp) / "bad_ts.db"
            conn = sqlite3.connect(str(db_path))
            conn.executescript(
                """
                CREATE TABLE edi_adoption_receipts (
                    request_id TEXT PRIMARY KEY,
                    world_id TEXT NOT NULL,
                    branch_id TEXT NOT NULL,
                    adopted_digest TEXT NOT NULL,
                    receipt_json TEXT NOT NULL
                );
                CREATE TABLE edi_branch_configurations (
                    world_id TEXT NOT NULL,
                    branch_id TEXT NOT NULL,
                    active_configuration_id TEXT NOT NULL,
                    adopted_digest TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL,
                    PRIMARY KEY (world_id, branch_id)
                );
                """
            )
            conn.execute(
                "INSERT INTO edi_adoption_receipts VALUES (?, ?, ?, ?, ?)",
                (
                    "REQ-BAD-TS",
                    "WORLD-PPC-V1",
                    "baseline",
                    PINNED_WP1B_CFG0_DIGEST,
                    json.dumps({"outcome": "ADOPTED", "effective_at_utc": "not-a-timestamp"}),
                ),
            )
            conn.execute(
                "INSERT INTO edi_branch_configurations VALUES (?, ?, ?, ?, ?)",
                ("WORLD-PPC-V1", "baseline", "CFG-0", PINNED_WP1B_CFG0_DIGEST, "2026-06-15T00:00:00Z"),
            )
            conn.commit()
            conn.close()

            with self.assertRaises(ValueError):
                EDIAdoptionRegistry(db_path)

            verify_conn = sqlite3.connect(str(db_path))
            cols = {
                str(r[1])
                for r in verify_conn.execute("PRAGMA table_info(edi_adoption_receipts)").fetchall()
            }
            verify_conn.close()
            self.assertNotIn("request_digest", cols)

        # 2. Missing receipt timestamps fall back cleanly to valid branch updated_at_utc.
        with tempfile.TemporaryDirectory(prefix="ppc-j12-fallback-ts-") as tmp:
            db_path = Path(tmp) / "fallback_ts.db"
            conn = sqlite3.connect(str(db_path))
            conn.executescript(
                """
                CREATE TABLE edi_adoption_receipts (
                    request_id TEXT PRIMARY KEY,
                    world_id TEXT NOT NULL,
                    branch_id TEXT NOT NULL,
                    adopted_digest TEXT NOT NULL,
                    receipt_json TEXT NOT NULL
                );
                CREATE TABLE edi_branch_configurations (
                    world_id TEXT NOT NULL,
                    branch_id TEXT NOT NULL,
                    active_configuration_id TEXT NOT NULL,
                    adopted_digest TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL,
                    PRIMARY KEY (world_id, branch_id)
                );
                """
            )
            conn.execute(
                "INSERT INTO edi_adoption_receipts VALUES (?, ?, ?, ?, ?)",
                (
                    "REQ-FALLBACK-TS",
                    "WORLD-PPC-V1",
                    "baseline",
                    PINNED_WP1B_CFG0_DIGEST,
                    json.dumps({"outcome": "ADOPTED", "configuration_id": "CFG-0", "authorized_actor": "usr-ref-ops"}),
                ),
            )
            conn.execute(
                "INSERT INTO edi_branch_configurations VALUES (?, ?, ?, ?, ?)",
                ("WORLD-PPC-V1", "baseline", "CFG-0", PINNED_WP1B_CFG0_DIGEST, "2026-06-15T00:00:00Z"),
            )
            conn.commit()
            conn.close()

            reg = EDIAdoptionRegistry(db_path)
            try:
                row = reg.conn.execute(
                    "SELECT * FROM edi_adoption_receipts WHERE request_id = ?",
                    ("REQ-FALLBACK-TS",),
                ).fetchone()
                self.assertIsNotNone(row)
                assert row is not None
                self.assertEqual(row["effective_at_utc"], "2026-06-15T00:00:00Z")
                self.assertEqual(row["known_at_utc"], "2026-06-15T00:00:00Z")
                self.assertEqual(row["request_digest"], compute_adoption_request_digest(_row_to_binding(row)))
            finally:
                reg.close()

        # 3. Partial-schema DB with request_digest/effective/known already populated but missing action/pin_source.
        with tempfile.TemporaryDirectory(prefix="ppc-j12-partial-") as tmp:
            db_path = Path(tmp) / "partial.db"
            conn = sqlite3.connect(str(db_path))
            conn.executescript(
                """
                CREATE TABLE edi_adoption_receipts (
                    request_id TEXT PRIMARY KEY,
                    world_id TEXT NOT NULL,
                    branch_id TEXT NOT NULL,
                    adopted_digest TEXT NOT NULL,
                    receipt_json TEXT NOT NULL,
                    effective_at_utc TEXT,
                    known_at_utc TEXT,
                    request_digest TEXT
                );
                CREATE TABLE edi_branch_configurations (
                    world_id TEXT NOT NULL,
                    branch_id TEXT NOT NULL,
                    active_configuration_id TEXT NOT NULL,
                    adopted_digest TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL,
                    effective_at_utc TEXT,
                    known_at_utc TEXT,
                    PRIMARY KEY (world_id, branch_id)
                );
                """
            )
            conn.execute(
                "INSERT INTO edi_adoption_receipts VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "REQ-PARTIAL-1",
                    "WORLD-PPC-V1",
                    "baseline",
                    PINNED_WP1B_CFG0_DIGEST,
                    json.dumps(
                        {
                            "outcome": "ADOPTED",
                            "configuration_id": "CFG-0",
                            "authorized_actor": "usr-ref-ops",
                            "edi_publication_id": "EDI-PUB-CFG0-V1",
                            "source_approval_evidence": "ADR-0054",
                        }
                    ),
                    "2026-06-15T00:00:00Z",
                    "2026-06-15T00:00:00Z",
                    "stale-digest",
                ),
            )
            conn.execute(
                "INSERT INTO edi_branch_configurations VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("WORLD-PPC-V1", "baseline", "CFG-0", PINNED_WP1B_CFG0_DIGEST, "2026-06-15T00:00:00Z", None, None),
            )
            conn.commit()
            conn.close()

            reg = EDIAdoptionRegistry(db_path)
            try:
                row = reg.conn.execute(
                    "SELECT * FROM edi_adoption_receipts WHERE request_id = ?",
                    ("REQ-PARTIAL-1",),
                ).fetchone()
                self.assertIsNotNone(row)
                assert row is not None
                self.assertEqual(row["action"], "ADOPT")
                self.assertEqual(row["pin_source"], "legacy_migrated")
                self.assertEqual(row["configuration_id"], "CFG-0")
                self.assertEqual(row["request_digest"], compute_adoption_request_digest(_row_to_binding(row)))
                rec = reg.active_record("WORLD-PPC-V1", "baseline")
                self.assertIsNotNone(rec)
                assert rec is not None
                self.assertEqual(rec["effective_at_utc"], "2026-06-15T00:00:00Z")
                self.assertEqual(rec["known_at_utc"], "2026-06-15T00:00:00Z")
            finally:
                reg.close()

        # 4. Blank/non-string malformed timestamps fail closed even when updated_at_utc is valid.
        for label, bad_receipt in (
            ("blank_eff", {"outcome": "ADOPTED", "effective_at_utc": ""}),
            ("ws_eff", {"outcome": "ADOPTED", "effective_at_utc": "   "}),
            ("int_eff", {"outcome": "ADOPTED", "effective_at_utc": 1781481600}),
            ("bool_eff", {"outcome": "ADOPTED", "effective_at_utc": True}),
            (
                "blank_known",
                {"outcome": "ADOPTED", "effective_at_utc": "2026-06-15T00:00:00Z", "known_at_utc": ""},
            ),
        ):
            with self.subTest(label=label):
                with tempfile.TemporaryDirectory(prefix=f"ppc-j12-{label}-") as tmp:
                    db_path = Path(tmp) / f"{label}.db"
                    conn = sqlite3.connect(str(db_path))
                    conn.executescript(
                        """
                        CREATE TABLE edi_adoption_receipts (
                            request_id TEXT PRIMARY KEY,
                            world_id TEXT NOT NULL,
                            branch_id TEXT NOT NULL,
                            adopted_digest TEXT NOT NULL,
                            receipt_json TEXT NOT NULL
                        );
                        CREATE TABLE edi_branch_configurations (
                            world_id TEXT NOT NULL,
                            branch_id TEXT NOT NULL,
                            active_configuration_id TEXT NOT NULL,
                            adopted_digest TEXT NOT NULL,
                            updated_at_utc TEXT NOT NULL,
                            PRIMARY KEY (world_id, branch_id)
                        );
                        """
                    )
                    conn.execute(
                        "INSERT INTO edi_adoption_receipts VALUES (?, ?, ?, ?, ?)",
                        (
                            f"REQ-{label}",
                            "WORLD-PPC-V1",
                            "baseline",
                            PINNED_WP1B_CFG0_DIGEST,
                            json.dumps(bad_receipt),
                        ),
                    )
                    conn.execute(
                        "INSERT INTO edi_branch_configurations VALUES (?, ?, ?, ?, ?)",
                        ("WORLD-PPC-V1", "baseline", "CFG-0", PINNED_WP1B_CFG0_DIGEST, "2026-06-15T00:00:00Z"),
                    )
                    conn.commit()
                    conn.close()
                    with self.assertRaises(ValueError):
                        EDIAdoptionRegistry(db_path)

        # 5. Partial schema missing only expected_prior_configuration backfills it, preserves non-NULL timestamps, and recomputes digest.
        with tempfile.TemporaryDirectory(prefix="ppc-j12-partial-prior-") as tmp:
            db_path = Path(tmp) / "partial_prior.db"
            conn = sqlite3.connect(str(db_path))
            conn.executescript(
                """
                CREATE TABLE edi_adoption_receipts (
                    request_id TEXT PRIMARY KEY,
                    world_id TEXT NOT NULL,
                    branch_id TEXT NOT NULL,
                    adopted_digest TEXT NOT NULL,
                    receipt_json TEXT NOT NULL,
                    action TEXT,
                    edi_publication_id TEXT,
                    configuration_id TEXT,
                    authorized_actor TEXT,
                    source_approval_evidence TEXT,
                    effective_at_utc TEXT,
                    known_at_utc TEXT,
                    expected_cfg0_digest TEXT,
                    pin_source TEXT,
                    request_digest TEXT
                );
                CREATE TABLE edi_branch_configurations (
                    world_id TEXT NOT NULL,
                    branch_id TEXT NOT NULL,
                    active_configuration_id TEXT NOT NULL,
                    adopted_digest TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL,
                    effective_at_utc TEXT,
                    known_at_utc TEXT,
                    PRIMARY KEY (world_id, branch_id)
                );
                """
            )
            conn.execute(
                "INSERT INTO edi_adoption_receipts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "REQ-PARTIAL-PRIOR",
                    "WORLD-PPC-V1",
                    "baseline",
                    PINNED_WP1B_CFG0_DIGEST,
                    json.dumps(
                        {
                            "outcome": "ADOPTED",
                            "expected_prior_configuration": "CFG-0",
                            "effective_at_utc": "2026-06-14T00:00:00Z",
                            "known_at_utc": "2026-06-14T00:00:00Z",
                        }
                    ),
                    "ADOPT",
                    "EDI-PUB-CFG0-V1",
                    "CFG-1",
                    "usr-ref-ops",
                    "ADR-0054",
                    "2026-06-15T12:00:00Z",
                    "2026-06-15T12:00:00Z",
                    PINNED_WP1B_CFG0_DIGEST,
                    "legacy_migrated",
                    "stale-digest",
                ),
            )
            conn.execute(
                "INSERT INTO edi_branch_configurations VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    "WORLD-PPC-V1",
                    "baseline",
                    "CFG-1",
                    PINNED_WP1B_CFG0_DIGEST,
                    "2026-06-16T00:00:00Z",
                    "2026-06-15T12:00:00Z",
                    "2026-06-15T12:00:00Z",
                ),
            )
            conn.commit()
            conn.close()

            reg = EDIAdoptionRegistry(db_path)
            try:
                row = reg.conn.execute(
                    "SELECT * FROM edi_adoption_receipts WHERE request_id = ?",
                    ("REQ-PARTIAL-PRIOR",),
                ).fetchone()
                self.assertIsNotNone(row)
                assert row is not None
                self.assertEqual(row["expected_prior_configuration"], "CFG-0")
                self.assertEqual(row["effective_at_utc"], "2026-06-15T12:00:00Z")
                self.assertEqual(row["known_at_utc"], "2026-06-15T12:00:00Z")
                self.assertEqual(row["request_digest"], compute_adoption_request_digest(_row_to_binding(row)))
            finally:
                reg.close()

    def test_gate_enforces_temporal_window_when_as_of_utc_omitted(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ppc-j12-future-") as tmp:
            reg = EDIAdoptionRegistry(Path(tmp) / "edi.db")
            try:
                res = reg.adopt_cfg0_topology(
                    CFG0_PATH,
                    request_id="REQ-FUTURE-2099",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_cfg0_digest=PINNED_WP1B_CFG0_DIGEST,
                    effective_at_utc="2099-01-01T00:00:00Z",
                    known_at_utc="2099-01-01T00:00:00Z",
                )
                self.assertEqual(res["outcome"], "ADOPTED")

                omitted = gate_operation_on_edi_adoption(
                    reg,
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                )
                self.assertEqual(omitted["status"], "DENIED_NOT_YET_KNOWN")
                self.assertEqual(omitted["effective_at_utc"], "2099-01-01T00:00:00Z")
                self.assertEqual(omitted["known_at_utc"], "2099-01-01T00:00:00Z")

                explicit = gate_operation_on_edi_adoption(
                    reg,
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    as_of_utc="2026-06-15T00:00:00Z",
                )
                self.assertEqual(explicit["status"], "DENIED_NOT_YET_KNOWN")
            finally:
                reg.close()

        with tempfile.TemporaryDirectory(prefix="ppc-j12-future-eff-") as tmp:
            reg = EDIAdoptionRegistry(Path(tmp) / "edi.db")
            try:
                res = reg.adopt_cfg0_topology(
                    CFG0_PATH,
                    request_id="REQ-FUTURE-EFF-2099",
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                    authorized_actor="usr-ref-ops",
                    expected_cfg0_digest=PINNED_WP1B_CFG0_DIGEST,
                    effective_at_utc="2099-01-01T00:00:00Z",
                    known_at_utc="2026-06-15T00:00:00Z",
                )
                self.assertEqual(res["outcome"], "ADOPTED")

                omitted = gate_operation_on_edi_adoption(
                    reg,
                    world_id="WORLD-PPC-V1",
                    branch_id="baseline",
                )
                self.assertEqual(omitted["status"], "DENIED_NOT_YET_EFFECTIVE")
            finally:
                reg.close()


if __name__ == "__main__":
    unittest.main()
