#!/usr/bin/env python3
"""ADR-0079 Unit 5A Diesel Hydrotreater turnaround digital twin interface contract tests.

Verifies read-only consistency between PPC canonical Refinery A Unit 5A artifacts and the
510-series turnaround digital twin contract (tar-twin-frozen-worklist-demo D18 / PR #40):
1. Unit 5A design basis (60,000 BPSD, EQ-07 H2 uptake 0.0045 SR / 0.0160 LCO, SRU Unit 9 link).
2. Disjointness of the 510-series contract tag set from PPC Unit 4B K-201 and LINE-VGO-HCU P-201A/P-201B.
3. REFA.DHT.FI_5101.PV OT meter range (0.0 to 80.0 t/day) against EQ-07 H2 draw using design-basis AGO SG.
4. Live WM-3 unit_id='5A' HydroprocessingWABTConfig (335.0 C to 385.0 C at 1.80 C/1000 h; 383.06 C at 1.50 wt% S and 382.10 C at 1.35 wt% demo S).
5. Live Pyomo + HiGHS LP baseline ($2,386,300/day), ULSD-cap outage proxy ($407,240/day at demand_ulsd_max_bpd=17,200), and delta ($1,979,059/day).
"""
from __future__ import annotations

import ast
import math
from pathlib import Path
import unittest

import yaml

from generators.wm3_plantwide_aging import HydroprocessingWABTAgingModel, HydroprocessingWABTConfig
from intelligence.optimization.planning_lp import PlanningLPInputs, solve_planning_lp

REPO_ROOT = Path(__file__).resolve().parents[1]

# Contract 510-series major equipment tag set pinned by ADR-0079 (SYNTHETIC)
UNIT_5A_510_SERIES_CONTRACT_TAGS = {
    "FL-5101A", "FL-5101B", "D-5101", "P-5101A", "P-5101B",
    "E-5101A", "E-5101B", "E-5101C", "H-5101", "R-5101", "R-5102",
    "A-5101", "D-5102", "D-5103", "P-5102A", "P-5102B", "E-5102", "D-5104",
    "C-5102", "D-5105", "K-5101", "KT-5101", "P-5103A", "P-5103B",
    "C-5101", "E-5103", "D-5106", "P-5104A", "P-5104B", "E-5104", "P-5105A", "P-5105B",
}


def _extract_live_unit_5a_wabt_config() -> HydroprocessingWABTConfig:
    """Read the live unit_id='5A' HydroprocessingWABTConfig directly from generators/wm3_plantwide_aging.py."""
    source = (REPO_ROOT / "generators/wm3_plantwide_aging.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "HydroprocessingWABTConfig":
            kwargs = {kw.arg: ast.literal_eval(kw.value) for kw in node.keywords if kw.arg}
            if kwargs.get("unit_id") == "5A":
                return HydroprocessingWABTConfig(**kwargs)
    raise AssertionError("Could not locate live unit_id='5A' HydroprocessingWABTConfig in generators/wm3_plantwide_aging.py")


class TestUnit5ATurnaroundTwinInterface(unittest.TestCase):
    def test_unit_5a_design_basis_and_contract_disjointness_from_ppc_4b_and_vgo_pumps(self):
        basis = yaml.safe_load((REPO_ROOT / "fixtures/golden/refinery_a_design_basis.yaml").read_text(encoding="utf-8"))
        units_by_id = {u["id"]: u for u in basis["units"]}
        u5a = units_by_id["5A"]
        self.assertEqual(u5a["facility"], "SITE-REF-A")
        self.assertAlmostEqual(float(u5a["capacity_bbl_per_day"]), 60000.0, places=6)
        self.assertAlmostEqual(float(u5a["max_lco_wt_frac"]), 0.20, places=6)
        self.assertAlmostEqual(float(u5a["h2_uptake_sr_wt_frac"]), 0.0045, places=6)
        self.assertAlmostEqual(float(u5a["h2_uptake_lco_wt_frac"]), 0.0160, places=6)

        # Confirm Unit 4B compressor K-201 and transfer pumps do not collide with the 510-series contract tag set
        u4b = units_by_id["4B"]
        self.assertEqual(u4b["recycle_compressor_id"], "K-201")
        self.assertNotIn(u4b["recycle_compressor_id"], UNIT_5A_510_SERIES_CONTRACT_TAGS)

        pumps = {p["id"] for p in basis.get("pumps", [])}
        self.assertIn("P-201A", pumps)
        self.assertIn("P-201B", pumps)
        self.assertTrue(UNIT_5A_510_SERIES_CONTRACT_TAGS.isdisjoint(pumps))

        # Confirm Unit 5A streams connect to CDU, 4A FCC, BL blending, and Unit 9 SRU
        stream_ids = {s["id"] for s in basis["streams"]}
        for required_stream in ("STR-CDU-DIST-DHT", "STR-FCC-LCO-DHT", "STR-DHT-DIST-BL", "STR-HT-SOURGAS-SRU"):
            self.assertIn(required_stream, stream_ids)

    def test_unit_5a_ot_meter_contract_and_eq07_h2_draw_within_range(self):
        basis = yaml.safe_load((REPO_ROOT / "fixtures/golden/refinery_a_design_basis.yaml").read_text(encoding="utf-8"))
        ot_doc = yaml.safe_load((REPO_ROOT / "fixtures/golden/refinery_a_ot_tags.yaml").read_text(encoding="utf-8"))
        u5a = {u["id"]: u for u in basis["units"]}["5A"]
        fi_5101 = {t["tag_id"]: t for t in ot_doc["tags"]}["REFA.DHT.FI_5101.PV"]

        self.assertEqual(fi_5101["equipment_id"], "5A")
        self.assertEqual(fi_5101["native_unit"], "t/day")
        self.assertEqual(fi_5101["eu_range"], [0.0, 80.0])

        # Compute full-capacity EQ-07 chemical H2 draw from design-basis AGO SG (PPC-ENG-001: rho = SG * 999.016 kg/m3)
        ago_sgs = [
            float(cut["sg_60_60"])
            for crude in basis["crude_assays"]
            for cut in crude.get("cuts", [])
            if cut.get("name") == "AGO"
        ]
        self.assertGreaterEqual(len(ago_sgs), 1)
        max_ago_rho_t_m3 = max(ago_sgs) * 0.999016
        cap_mass_t_day = float(u5a["capacity_bbl_per_day"]) * 0.158987294928 * max_ago_rho_t_m3
        lco_frac = float(u5a["max_lco_wt_frac"])
        chem_h2_max_t_day = cap_mass_t_day * (
            (1.0 - lco_frac) * float(u5a["h2_uptake_sr_wt_frac"]) + lco_frac * float(u5a["h2_uptake_lco_wt_frac"])
        )
        self.assertGreater(chem_h2_max_t_day, fi_5101["eu_range"][0])
        self.assertLess(chem_h2_max_t_day, fi_5101["eu_range"][1])

    def test_live_wm3_dht_catalyst_wabt_config_matches_turnaround_driver(self):
        # Extracts live unit_id='5A' HydroprocessingWABTConfig directly from generators/wm3_plantwide_aging.py
        cfg = _extract_live_unit_5a_wabt_config()
        self.assertEqual(cfg.unit_id, "5A")
        self.assertAlmostEqual(cfg.sor_wabt_c, 335.0, places=6)
        self.assertAlmostEqual(cfg.eor_wabt_c, 385.0, places=6)
        self.assertAlmostEqual(cfg.base_aging_c_per_1000h, 1.80, places=6)
        self.assertAlmostEqual(cfg.ref_sulfur_wt_pct, 1.50, places=6)
        self.assertAlmostEqual(cfg.sulfur_sensitivity, 0.20, places=6)

        # At reference 1.50 wt% sulfur over 26,700 h (SCENARIO_ASSUMPTION) -> 383.06 C (DERIVED)
        ref_model = HydroprocessingWABTAgingModel(cfg)
        self.assertAlmostEqual(ref_model.state.wabt_c, 335.0, places=6)
        ref_res = ref_model.step_hours(26700.0, feed_sulfur_wt_pct=cfg.ref_sulfur_wt_pct)
        self.assertAlmostEqual(ref_res["wabt_c"], 383.06, places=2)

        # At Unit 5A demo 1.35 wt% feed sulfur (SCENARIO_ASSUMPTION) over 26,700 h -> 382.10 C (DERIVED)
        demo_model = HydroprocessingWABTAgingModel(cfg)
        demo_res = demo_model.step_hours(26700.0, feed_sulfur_wt_pct=1.35)
        self.assertAlmostEqual(demo_res["wabt_c"], 382.10, places=2)
        self.assertFalse(demo_res["eor_reached"])
        self.assertFalse(math.isnan(demo_model.state.wabt_c))

    def test_pyomo_lp_ulsd_cap_outage_proxy_lpo_matches_contract(self):
        # planning_lp.py has no explicit Unit 5A variable; demand_ulsd_max_bpd=17,200 is the HCU-ceiling ULSD proxy (SCENARIO_ASSUMPTION)
        base = solve_planning_lp(PlanningLPInputs(case_id="TAR-5A-BASE", branch_id="baseline"))
        proxy_cap = solve_planning_lp(
            PlanningLPInputs(
                case_id="TAR-5A-ULSD-CAP-PROXY",
                branch_id="u5a-turnaround-proxy",
                demand_ulsd_max_bpd=17200.0,
            )
        )
        self.assertEqual(base["feasibility_status"], "FEASIBLE")
        self.assertEqual(proxy_cap["feasibility_status"], "FEASIBLE")
        self.assertEqual(round(base["margin_usd_per_day"]), 2_386_300)
        self.assertEqual(round(proxy_cap["margin_usd_per_day"]), 407_240)
        daily_lpo = round(base["margin_usd_per_day"] - proxy_cap["margin_usd_per_day"])
        self.assertEqual(daily_lpo, 1_979_059)


if __name__ == "__main__":
    unittest.main()
