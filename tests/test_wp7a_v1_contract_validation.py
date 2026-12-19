#!/usr/bin/env python3
"""Fail-closed tests for WP-7A machine-readable approved upstream contract validation (EDI, ECE, ICE)."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile
import unittest

from evaluations import world_export_bundle_v2 as bundle_v2
from evaluations import wp7a_upstream_v1_contracts as v1c


class TestWP7AUpstreamV1ContractValidation(unittest.TestCase):
    def test_j09_standard_volume_reaches_both_movement_tables(self) -> None:
        import pyarrow.parquet as pq

        from evaluations.j09_lot44_timeline import build_j09_lot44_timeline_records
        from evaluations.wp7a_sibling_runtime_interop import _build_ece_cutoff_specs

        erp, analyst, _ = build_j09_lot44_timeline_records()["movement_receipts"]
        ece = [row for row in _build_ece_cutoff_specs() if row["cutoff_slug"].startswith("scn_b_")]
        self.assertEqual(len(ece), 2)
        with tempfile.TemporaryDirectory() as tmp:
            for n, (bundle, receipt, amount) in enumerate((
                (bundle_v2.build_canonical_scenario_b_observable_records(), erp, "receipt_bbl"),
                (ece[0], analyst, "volume_bbl"), (ece[1], analyst, "volume_bbl"),
            )):
                slug = f"j09_{n}"
                bundle_v2.export_cutoff_scoped_observable_bundle(
                    tmp, as_of_utc="2026-06-15T13:15:00Z", cutoff_slug=slug,
                    tank_movements=bundle["tank_movements"], assay_publications=bundle["assay_publications"],
                    kpi_facts=bundle["kpi_facts"],
                )
                file = Path(tmp) / "observable" / "cutoffs" / slug / "tank_movements.parquet"
                movement, = pq.read_table(file).to_pylist()
                self.assertEqual(movement[amount], receipt["physical_bbl"])
                for field in ("movement_id", "tank_id", "lot_id", "branch_id", "delivered_at_utc",
                              "units", "quantity_basis", "volume_reference_temperature_f",
                              "volume_reference_pressure_psia"):
                    with self.subTest(field=field, export=n):
                        self.assertEqual(movement.get(field), receipt[field])

    def test_exports_cannot_supply_cover_for_a_different_measurement(self) -> None:
        from unittest.mock import patch

        from evaluations import scenario_b_movement as movement
        from evaluations.wp7a_sibling_runtime_interop import _build_ece_cutoff_specs

        for change in ({"units": "kg"}, {"quantity_basis": "bbl"}, {"volume_reference_temperature_f": 15},
                       {"volume_reference_pressure_psia": 14.7}, {"tank_id": "TK-301"}):
            with (
                self.subTest(change=change),
                patch.object(movement, "erp_movement", return_value=movement.erp_movement() | change),
                patch.object(movement, "ece_movement", return_value=movement.ece_movement() | change),
            ):
                erp = bundle_v2.build_canonical_scenario_b_observable_records()
                ece, = (r for r in _build_ece_cutoff_specs() if r["cutoff_slug"] == "scn_b_1315_restated")
                for data, amount in ((erp, "receipt_bbl"), (ece, "volume_bbl")):
                    with self.subTest(amount=amount):
                        self.assertEqual(data["tank_movements"][0][amount], 500.0)
                        self.assertEqual(data["kpi_facts"][1]["value"], 0.0)
                self.assertEqual(ece["assay_publications"][1]["lot_status"], "QUALITY_HOLD")
                self.assertNotIn("raise Inventory", ece["extra_claim_text"])

    def test_live_v1_contract_validation_matches_committed_golden_and_passes_all_three_repos(self) -> None:
        report = bundle_v2.validate_upstream_v1_contracts()
        self.assertTrue(report["all_checks_passed"])
        self.assertTrue(report["all_three_approved_v1_contracts_passed"])
        self.assertEqual(report["approved_contract_count"], 3)
        self.assertEqual(report["condition_10_status"], "PARTIAL_3_OF_4_APPROVED_EPM_PENDING")
        self.assertTrue(report["observable_leak_scan"]["passed"])
        self.assertEqual(report["observable_leak_scan"]["findings_count"], 0)
        self.assertEqual(report["observable_leak_scan"]["payloads_scanned"], 8)

        # ICE v1.2.0 directly maps all 22 of 22 Refinery A OT tags (including J62 bbl/h->MQH and L71 t/day->KGS)
        ice_rec = report["contracts"]["ICE"]
        self.assertTrue(ice_rec["unece_v1_2_units_defined"])
        self.assertEqual(ice_rec["unece_unit_count"], 13)
        self.assertTrue(ice_rec["mapping_unit_pairs_verified_against_units_yaml"])
        self.assertEqual(ice_rec["mapping_unit_pair_errors"], [])
        self.assertTrue(ice_rec["negative_mutations_rejected"]["mapping_unrepresented_source_unit_gpm_rejected"])
        self.assertTrue(ice_rec["negative_mutations_rejected"]["mapping_cross_dimension_pair_j62_to_kgs_rejected"])
        mapping_status = ice_rec["mapping_table_schema_status"]
        self.assertTrue(mapping_status["expressible_for_refinery_a"])
        self.assertEqual(mapping_status["v1_0_0_enum_gap_closed_by"], "ice-contracts-v1.2.0")
        cov = mapping_status["refinery_a_mapping_coverage"]
        self.assertEqual(cov["total_refinery_a_tags"], 22)
        self.assertEqual(cov["directly_mapped_tags"], 22)
        self.assertEqual(cov["unmapped_tag_count"], 0)
        self.assertEqual(cov["unmapped_flow_rate_units"], [])
        self.assertEqual(cov["unmapped_tag_ids"], [])
        self.assertEqual(cov["site_id_crosswalk"]["ppc_fixture_site_id"], "SITE-REF-A")
        self.assertEqual(cov["site_id_crosswalk"]["ice_schema_site_id"], "refinery_a")

        # Verify EDI, ECE, and ICE each pass manifest SHA-256, Draft 2020-12 schemas, and negative mutations
        for short, expected_tag in (
            ("EDI", "structured-dexpi-v1.0.0"),
            ("ECE", "ece-contracts-v1.0.0"),
            ("ICE", "ice-contracts-v1.2.0"),
        ):
            rec = report["contracts"][short]
            self.assertTrue(rec["passed"], short)
            self.assertEqual(rec["approved_upstream_release"], expected_tag)
            self.assertTrue(rec["manifest_verification"]["passed"], short)
            self.assertTrue(all(p["valid"] for p in rec["validated_projections"]), short)
            self.assertTrue(all(rec["negative_mutations_rejected"].values()), short)

        # EPM stays honestly provisional until ds-business-process/1.0 lands
        epm = report["contracts"]["EPM"]
        self.assertEqual(epm["maturity_status"], "PROVISIONAL_COMMIT_PIN")
        self.assertIsNone(epm["approved_upstream_release"])
        self.assertTrue(epm["provisional_guard_intact"])

        # Committed golden evidence matches live recomputed SHA-256 digest
        committed = json.loads(v1c.DEFAULT_OUTPUT_PATH.read_text(encoding="utf-8"))
        self.assertEqual(committed["evidence_digest_sha256"], report["evidence_digest_sha256"])

    def test_tampered_upstream_schema_mirror_fails_closed_on_sha256(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ppc-v1-tamper-") as td:
            tampered_contracts = Path(td) / "contracts"
            shutil.copytree(v1c.CONTRACTS_DIR, tampered_contracts)
            target = tampered_contracts / "ice" / "sparkplug-uns-contract.schema.json"
            target.write_text(target.read_text(encoding="utf-8") + "\n", encoding="utf-8")

            res = v1c.validate_upstream_v1_contracts(contracts_dir=tampered_contracts)
            self.assertFalse(res["all_checks_passed"])
            self.assertFalse(res["contracts"]["ICE"]["manifest_verification"]["passed"])
            self.assertFalse(res["contracts"]["ICE"]["passed"])
            self.assertEqual(res["condition_10_status"], "FAILED")


if __name__ == "__main__":
    unittest.main()
