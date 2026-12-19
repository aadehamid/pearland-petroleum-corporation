#!/usr/bin/env python3
"""Tests for J23 conserved crude-switch outlet mixture, PO-19 labelled graph (V16), and V21 flash gate."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from generators import crude_switch_mixture as csm
from generators.equinor_assay_ingest import canonical_json_sha256
from generators.wm3_plantwide_aging import simulate_holdout_sgc_crude_switch_transient

REPO_ROOT = Path(__file__).resolve().parent.parent
WM3_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "wm3_plantwide_validation_evidence.json"
EQUINOR_VINTAGE_PATH = REPO_ROOT / "fixtures" / "golden" / "equinor_crude_assays_vintage.json"
WM3_GENERATOR_PATH = REPO_ROOT / "generators" / "wm3_plantwide_aging.py"


class TestJ23CrudeSwitchMixture(unittest.TestCase):
    def test_minute_180_baseline_reproduces_bug_and_conserved_replay_passes_both_starts(self) -> None:
        # First failing example: legacy scheduled-grade alpha diverges from actual outlet mixture at minute 180
        baseline = csm.replay_crude_switch_mixture(initial_feeder=1, use_conserved_outlet=False)
        m180_bad = baseline["minute_180"]
        self.assertIsNotNone(m180_bad)
        self.assertEqual(m180_bad["schedule_alpha"], 1.0)
        self.assertAlmostEqual(m180_bad["f_to_out"], 0.4705286833603492, places=10)
        self.assertAlmostEqual(m180_bad["s_out_wt_pct"], 1.8009599315263434, places=8)
        self.assertAlmostEqual(m180_bad["s_holdup_wt_pct"], 1.8089678079203018, places=8)
        self.assertAlmostEqual(m180_bad["vr_scheduled"], 0.30466323, places=6)
        self.assertAlmostEqual(m180_bad["vr_mixed"], 0.2405545888350391, places=6)
        self.assertAlmostEqual(m180_bad["vr_delta_scheduled_minus_mixed"], 0.0641086411649609, places=6)
        self.assertFalse(m180_bad["consistency"]["passed"])
        self.assertFalse(baseline["all_window_consistent"])

        # Passing controls from BOTH permitted initial feeders (1 and 2)
        for init_f in (1, 2):
            replay = csm.replay_crude_switch_mixture(initial_feeder=init_f, use_conserved_outlet=True)
            self.assertEqual(replay["window_range"], [119, 240])
            self.assertEqual(len(replay["window_trace"]), 122)
            self.assertTrue(replay["all_window_consistent"])
            self.assertTrue(replay["chsno_closed_within_1e9"])
            self.assertTrue(replay["sulfur_out_monotone_non_decreasing"])
            self.assertTrue(replay["api_out_monotone_non_increasing"])
            self.assertTrue(all(replay["po19_invariants"].values()))
            self.assertEqual(replay["po19_final_state"]["switch_state"], "COMPLETE")

            m180 = replay["minute_180"]
            self.assertEqual(m180["schedule_alpha"], 1.0)
            self.assertAlmostEqual(m180["f_to_out"], 0.4705286833603492, places=10)
            self.assertTrue(m180["consistency"]["passed"])
            self.assertLessEqual(m180["consistency"]["max_rel_diff"], 1e-9)
            self.assertTrue(m180["flash_enforced"])
            self.assertTrue(m180["flash_decision"]["use_direct_flash"])
            self.assertTrue(m180["flash_decision"]["near_phase_boundary"])
            self.assertEqual(m180["provenance_class"], "DERIVED")
            self.assertEqual(m180["assay_provenance_class"], "OBSERVED")
            self.assertIn("assay_revisions", m180)
            self.assertIn("d03_estimated_flags", m180)
            self.assertEqual(replay["d03_records"]["mars"]["received_at_utc"], "2025-04-29T00:00:00Z")
            self.assertEqual(replay["d03_records"]["bakken"]["received_at_utc"], "2022-10-26T00:00:00Z")
            self.assertEqual(replay["d03_records"]["southern_green_canyon"]["received_at_utc"], "2025-09-12T00:00:00Z")
            for key in ("mars", "bakken", "southern_green_canyon"):
                self.assertEqual(replay["d03_records"][key]["received_at_provenance_class"], "SCENARIO_ASSUMPTION")
            # Assert strict helper passes cleanly
            csm.assert_outlet_mixture_consistent(m180["canonical"], m180["consumers"], rel_tol=1e-9)
            # Confirm schedule_alpha is preserved separately from conserved f_to_out
            cdu = next(c for c in m180["consumers"] if c["consumer"] == "CDU-100")
            self.assertEqual(cdu["schedule_alpha"], 1.0)
            self.assertAlmostEqual(cdu["f_to_out"], m180["f_to_out"], places=15)

    def test_consumer_and_flash_mutants_caught_with_fixed_aggregate_counts(self) -> None:
        # Corrupted cut yield (sum remains 1.0, cut count remains 7)
        mut_cut = csm.replay_crude_switch_mixture(use_conserved_outlet=True, inject_fault="corrupt_cut")
        m180_cut = mut_cut["minute_180"]
        cdu_cut = next(c for c in m180_cut["consumers"] if c["consumer"] == "CDU-100")
        self.assertEqual(len(cdu_cut["cut_yields_wt_frac"]), 7)
        self.assertAlmostEqual(sum(cdu_cut["cut_yields_wt_frac"]), 1.0, places=12)
        self.assertFalse(m180_cut["consistency"]["passed"])
        with self.assertRaises(csm.OutletMixtureMismatchError):
            csm.assert_outlet_mixture_consistent(m180_cut["canonical"], m180_cut["consumers"])

        # Swapped same-count destinations (FCC-4A <-> HCU-4B; count remains 2)
        mut_dest = csm.replay_crude_switch_mixture(use_conserved_outlet=True, inject_fault="swap_destinations")
        m180_dest = mut_dest["minute_180"]
        dests = {
            c["destination"]
            for c in m180_dest["consumers"]
            if c["consumer"] in ("FCC-4A", "HCU-4B")
        }
        self.assertEqual(dests, {"FCC-4A", "HCU-4B"})
        self.assertFalse(m180_dest["consistency"]["passed"])
        self.assertTrue(any(m["reason"] == "DESTINATION_MISMATCH" for m in m180_dest["consistency"]["mismatches"]))

        # Altered quality status
        mut_qual = csm.replay_crude_switch_mixture(use_conserved_outlet=True, inject_fault="alter_quality_status")
        m180_qual = mut_qual["minute_180"]
        self.assertFalse(m180_qual["consistency"]["passed"])
        self.assertTrue(any(m["reason"] == "QUALITY_STATUS_MISMATCH" for m in m180_qual["consistency"]["mismatches"]))

        # Bypassed direct flash at phase boundary
        mut_flash = csm.replay_crude_switch_mixture(use_conserved_outlet=True, inject_fault="bypass_direct_flash")
        self.assertFalse(mut_flash["minute_180"]["flash_enforced"])
        self.assertFalse(mut_flash["all_window_consistent"])

    def test_po19_labelled_graph_exact_baseline_and_mutants(self) -> None:
        graph = csm.build_po19_labelled_graph()
        self.assertEqual(graph["state_count"], 80)
        self.assertEqual(graph["transition_count"], 308)
        self.assertEqual(graph["refusal_count"], 1292)
        self.assertEqual(graph["action_count"], 20)
        self.assertEqual(graph["max_depth"], 11)
        self.assertTrue(graph["max_depth_within_bound"])
        self.assertEqual(sum(graph["depth_counts"].values()), 80)
        self.assertTrue(graph["terminal_by_age_4"])
        self.assertEqual(graph["active_cycles"], [])
        self.assertTrue(graph["invariants_held"])

        # Independent pure-tuple Quint transition-rule graph matches Python SM graph exactly
        indep = csm.build_po19_independent_labelled_graph()
        vs_indep = csm.diff_po19_labelled_graphs(indep, graph)
        self.assertTrue(vs_indep["passed"])
        self.assertTrue(vs_indep["edge_maps_identical"])
        self.assertTrue(vs_indep["invariants_held_ok"])
        self.assertTrue(vs_indep["max_depth_ok"])

        # Mutant 1: swapped same-count successors
        swapped = csm._mutate_po19_graph_swap_successors(graph)
        d_swap = csm.diff_po19_labelled_graphs(graph, swapped)
        self.assertTrue(d_swap["counts_match"])
        self.assertFalse(d_swap["edge_maps_identical"])
        self.assertFalse(d_swap["passed"])
        self.assertTrue(d_swap["differences"]["swapped_successors"])

        # Mutant 6: BOGUS edge status
        bogus_edges = dict(graph["edges"])
        first_k = next(iter(sorted(bogus_edges)))
        bogus_edges[first_k] = ("BOGUS", bogus_edges[first_k][1])
        d_bogus = csm.diff_po19_labelled_graphs(graph, {**graph, "edges": bogus_edges})
        self.assertFalse(d_bogus["passed"])
        self.assertTrue(d_bogus["differences"]["invalid_edge_statuses"])

        # Mutant 7: invariants_held False and wrong max_depth
        d_inv = csm.diff_po19_labelled_graphs(graph, {**graph, "invariants_held": False})
        self.assertFalse(d_inv["passed"])
        self.assertFalse(d_inv["invariants_held_ok"])
        d_depth = csm.diff_po19_labelled_graphs(graph, {**graph, "max_depth": 10})
        self.assertFalse(d_depth["passed"])
        self.assertFalse(d_depth["max_depth_ok"])

        # Exact refusal reason codes for distinct PO-19 refusal paths
        self.assertEqual(
            csm._refusal_reason_code("open_incoming_overlap requires LINED_UP within bounded step budget"),
            "NOT_IN_LINED_UP_OR_BUDGET",
        )
        self.assertEqual(
            csm._refusal_reason_code("abort_switch requires an active switch within step budget"),
            "NO_ACTIVE_SWITCH_TO_ABORT",
        )
        self.assertEqual(
            csm._refusal_reason_code("Tank 1 cannot start receive while feeding, open, or already receiving"),
            "CANNOT_START_RECEIVE",
        )
        self.assertEqual(
            csm._refusal_reason_code("Another crude switch is already active (PO-19 at_most_one_switch_active)"),
            "DOUBLE_SWITCH_REFUSED",
        )
        self.assertEqual(
            csm._refusal_reason_code("Cannot start receive during active switch"),
            "ACTIVE_SWITCH_LOCK",
        )

        # Mutant 2: newly permitted forbidden action
        forb = csm._mutate_po19_graph_permit_forbidden(graph)
        d_forb = csm.diff_po19_labelled_graphs(graph, forb)
        self.assertFalse(d_forb["passed"])
        self.assertTrue(d_forb["differences"]["newly_permitted_forbidden_actions"])

        # Mutant 3: active cycle inside LINED_UP
        cyc = csm._mutate_po19_graph_add_active_cycle(graph)
        d_cyc = csm.diff_po19_labelled_graphs(graph, cyc)
        self.assertTrue(d_cyc["counts_match"])
        self.assertFalse(d_cyc["passed"])
        self.assertTrue(d_cyc["differences"]["active_cycles"])

        # Mutant 4: missing refusal
        miss_edges = dict(graph["edges"])
        refused_k = next(k for k in sorted(miss_edges) if miss_edges[k][0] == "REFUSED")
        del miss_edges[refused_k]
        d_miss = csm.diff_po19_labelled_graphs(graph, {**graph, "edges": miss_edges, "refusal_count": 1291})
        self.assertFalse(d_miss["passed"])
        self.assertTrue(d_miss["differences"]["missing_refusals"])

        # Mutant 5: age-bound violation state (LINED_UP at age 4)
        bad_state = list(graph["states"][0])
        bad_state[11] = "LINED_UP"
        bad_state[15] = 4
        bad_cand = {**graph, "states": list(graph["states"]) + [tuple(bad_state)]}
        d_age = csm.diff_po19_labelled_graphs(graph, bad_cand)
        self.assertFalse(d_age["passed"])
        self.assertIn(tuple(bad_state), d_age["differences"]["age_bound_violations"])

    def test_v21_flash_mode_extrapolation_boundary_and_c7_c8_limits(self) -> None:
        # Interior point uses table lookup
        interior = csm.select_flash_mode(500.0, 12.0e5, phase_distance=0.25)
        self.assertFalse(interior["extrapolated"])
        self.assertFalse(interior["near_phase_boundary"])
        self.assertFalse(interior["use_direct_flash"])
        self.assertEqual(interior["mode"], "TABULATED_LOOKUP")

        # Out-of-box T and P set extrapolated=True and use_direct_flash=True
        for t_k, p_pa, expected_reason in (
            (350.0, 12.0e5, "T_BELOW_TABLE_MIN"),
            (650.0, 12.0e5, "T_ABOVE_TABLE_MAX"),
            (500.0, 0.5e5, "P_BELOW_TABLE_MIN"),
            (500.0, 30.0e5, "P_ABOVE_TABLE_MAX"),
        ):
            dec = csm.select_flash_mode(t_k, p_pa)
            self.assertTrue(dec["extrapolated"])
            self.assertTrue(dec["use_direct_flash"])
            self.assertEqual(dec["mode"], "DIRECT_FLASH")
            self.assertIn(expected_reason, dec["reason_codes"])
            self.assertFalse(csm.verify_flash_decision_enforced(dec, "TABULATED_LOOKUP"))
            self.assertTrue(csm.verify_flash_decision_enforced(dec, "DIRECT_FLASH"))

        # Phase-boundary proximity enforces direct flash
        boundary = csm.select_flash_mode(560.0, 12.0e5, phase_distance=0.05)
        self.assertFalse(boundary["extrapolated"])
        self.assertTrue(boundary["near_phase_boundary"])
        self.assertTrue(boundary["use_direct_flash"])
        self.assertFalse(csm.verify_flash_decision_enforced(boundary, "TABULATED_LOOKUP"))

        # Registered C7/C8 limits loaded read-only match golden fixture
        limits = csm.load_registered_c7_c8_limits()
        self.assertTrue(limits["c7"]["passed"])
        self.assertEqual(limits["c7"]["duration_minutes"], 720)
        self.assertEqual(limits["c7"]["chsno_rel_tol"], 1e-9)
        self.assertTrue(limits["c8"]["passed"])
        self.assertEqual(limits["c8"]["bounds"]["t_min_k"], 360.0)
        self.assertEqual(limits["c8"]["bounds"]["t_max_k"], 640.0)
        self.assertEqual(limits["c8"]["bounds"]["p_min_pa"], 100000.0)
        self.assertEqual(limits["c8"]["bounds"]["p_max_pa"], 2500000.0)
        self.assertTrue(limits["c8"]["non_finite_refused"])

    def test_d03_metadata_missingness_tokens_and_estimated_flags(self) -> None:
        raw = json.loads(EQUINOR_VINTAGE_PATH.read_text(encoding="utf-8"))
        rec = csm.build_d03_assay_record(
            raw["assays"]["bakken"],
            assay_revision=2,
            received_at_utc="2026-11-29T12:00:00Z",
            custody="EQUINOR-PUBLIC-VINTAGE",
            retest_reason="scheduled_verification",
            raw_missing_tokens={
                "tan_dash": "-",
                "tan_na": "N/A",
                "tan_empty": "",
                "h2s_dl": "<0.1",
            },
        )
        self.assertEqual(rec["assay_revision"], 2)
        self.assertEqual(len(rec["native_boiling_intervals"]), 13)
        self.assertEqual(rec["coverage"]["total_cuts"], 13)
        self.assertEqual(rec["estimated_flags"]["o_wt_frac"], "ESTIMATED")
        self.assertEqual(rec["estimated_flags"]["vr_550_fbp_h_wt_pct"], "ESTIMATED")
        self.assertEqual(rec["retest_reason"], "scheduled_verification")
        # Preserve exact missingness / reporting-limit tokens verbatim
        self.assertEqual(rec["reporting_limits"]["tan_dash"], "-")
        self.assertEqual(rec["reporting_limits"]["tan_na"], "N/A")
        self.assertEqual(rec["reporting_limits"]["tan_empty"], "")
        self.assertEqual(rec["reporting_limits"]["h2s_dl"], "<0.1")
        tokens = {m["field"]: m["raw_token"] for m in rec["missingness_records"]}
        self.assertEqual(tokens["tan_dash"], "-")
        self.assertEqual(tokens["tan_na"], "N/A")
        self.assertEqual(tokens["tan_empty"], "")
        self.assertEqual(tokens["h2s_dl"], "<0.1")

    def test_strict_finite_real_helper_rejects_bad_inputs(self) -> None:
        for bad in (True, False, None, "1.0", float("nan"), float("inf"), float("-inf"), (1 << 53) + 1, -((1 << 53) + 1)):
            with self.assertRaises(ValueError, msg=f"Should reject {bad!r}"):
                csm.require_finite_real(bad)
        self.assertEqual(csm.require_finite_real(1 << 53), float(1 << 53))
        with self.assertRaises(ValueError):
            csm.require_unit_fraction(-1e-9)
        with self.assertRaises(ValueError):
            csm.require_unit_fraction(1.0 + 1e-9)

    def test_frozen_evidence_and_generator_unchanged_and_reproducible(self) -> None:
        evidence = json.loads(WM3_EVIDENCE_PATH.read_text(encoding="utf-8"))
        gen_sha = hashlib.sha256(WM3_GENERATOR_PATH.read_bytes()).hexdigest()
        self.assertEqual(gen_sha, evidence["generator_sha256"])

        vintage = json.loads(EQUINOR_VINTAGE_PATH.read_text(encoding="utf-8"))
        self.assertEqual(
            vintage["manifest_sha256"],
            canonical_json_sha256(vintage, exclude_key="manifest_sha256"),
        )
        self.assertEqual(vintage["manifest_sha256"], evidence["equinor_vintage_manifest"]["manifest_sha256"])

        # Re-run the existing unmodified transient and confirm exact match against pinned evidence
        orig = simulate_holdout_sgc_crude_switch_transient()
        c7 = evidence["holdout_sgc_crude_switch_transient"]
        self.assertAlmostEqual(orig["final_sulfur_wt_pct"], c7["final_sulfur_wt_pct"], places=5)
        self.assertAlmostEqual(orig["final_api_gravity"], c7["final_api_gravity"], places=4)
        self.assertEqual(orig["sulfur_monotone_non_decreasing"], c7["sulfur_monotone_non_decreasing"])
        self.assertEqual(orig["api_monotone_non_increasing"], c7["api_monotone_non_increasing"])

    def test_verification_bundle_end_to_end(self) -> None:
        bundle = csm.run_j23_verification_bundle()
        self.assertFalse(bundle["first_failing_example"]["consistency_passed"])
        self.assertTrue(bundle["passing_controls"]["initial_feeder_1"]["all_window_consistent"])
        self.assertTrue(bundle["passing_controls"]["initial_feeder_2"]["all_window_consistent"])
        self.assertEqual(bundle["po19_labelled_graph"]["state_count"], 80)
        self.assertEqual(bundle["po19_labelled_graph"]["transition_count"], 308)
        self.assertEqual(bundle["po19_labelled_graph"]["refusal_count"], 1292)
        self.assertTrue(bundle["po19_labelled_graph"]["independent_quint_rules_match"])
        self.assertTrue(all(bundle["mutation_checks"].values()))

    def test_round1_fail_closed_consistency_flash_digest_and_numeric_regressions(self) -> None:
        # Finding 1: canonical rejects non-finite/bool/oversized s_out_wt_pct and v_spec_out
        for bad in (float("nan"), float("inf"), True, (1 << 53) + 1):
            with self.assertRaises(ValueError):
                csm.check_outlet_mixture_consistent({"f_to_out": 0.5, "s_out_wt_pct": bad}, [{"consumer": "CDU-100", "f_to_out": 0.5}])
            with self.assertRaises(ValueError):
                csm.check_outlet_mixture_consistent({"f_to_out": 0.5, "v_spec_out": bad}, [{"consumer": "CDU-100", "f_to_out": 0.5}])

        # Finding 1: missing/renamed destination consumer, missing required fields, out-of-unit fractions, VGO mass sum
        replay = csm.replay_crude_switch_mixture(use_conserved_outlet=True)
        m180 = replay["minute_180"]
        canon = m180["canonical"]
        base_consumers = [dict(c) for c in m180["consumers"]]
        dropped = [c for c in base_consumers if c["consumer"] != "HCU-4B"]
        r_drop = csm.check_outlet_mixture_consistent(canon, dropped)
        self.assertFalse(r_drop["passed"])
        self.assertTrue(any(m["reason"] == "MISSING_DESTINATION_CONSUMER" for m in r_drop["mismatches"]))

        missing_rev = [dict(c) for c in base_consumers]
        del missing_rev[4]["assay_revisions"]  # FLASH-ZONE
        r_rev = csm.check_outlet_mixture_consistent(canon, missing_rev)
        self.assertFalse(r_rev["passed"])
        self.assertTrue(any(m["consumer"] == "FLASH-ZONE" and m["field"] == "assay_revisions" and m["reason"] == "MISSING_FIELD" for m in r_rev["mismatches"]))

        neg_frac = csm.check_outlet_mixture_consistent({"f_to_out": 0.0}, [{"consumer": "CDU-100", "f_to_out": -1e-22}])
        self.assertFalse(neg_frac["passed"])
        hi_frac = csm.check_outlet_mixture_consistent({"f_to_out": 1.0, "f_from_out": 0.0}, [{"consumer": "CDU-100", "f_to_out": 1.0, "f_from_out": 1.0 + 1e-10}])
        self.assertFalse(hi_frac["passed"])

        bad_vgo = [dict(c) for c in base_consumers]
        bad_vgo[2]["feed_mass_kg"] = bad_vgo[2]["feed_mass_kg"] + 100.0
        r_vgo = csm.check_outlet_mixture_consistent(canon, bad_vgo)
        self.assertFalse(r_vgo["passed"])
        self.assertTrue(any(m["consumer"] == "VGO_SPLIT" for m in r_vgo["mismatches"]))

        # Finding 2: verify_flash_decision_enforced rejects missing/non-bool/inconsistent decisions
        for bad_dec in (
            {},
            {"use_direct_flash": "yes"},
            {"extrapolated": True, "use_direct_flash": False},
            {"near_phase_boundary": True, "use_direct_flash": False},
            {"mode": "DIRECT_FLASH", "use_direct_flash": False},
        ):
            with self.assertRaises(ValueError):
                csm.verify_flash_decision_enforced(bad_dec, "DIRECT_FLASH")

        # Finding 5: tampered manifests/evidence digests rejected; D03 '<0.1' and non-VR H missingness
        with tempfile.TemporaryDirectory() as tmp:
            bad_ev = Path(tmp) / "ev.json"
            ev_obj = json.loads(WM3_EVIDENCE_PATH.read_text(encoding="utf-8"))
            ev_obj["tabulated_peng_robinson_thermo"]["bounds"]["t_max_k"] = 999.0
            bad_ev.write_text(json.dumps(ev_obj), encoding="utf-8")
            with self.assertRaises(ValueError):
                csm.load_registered_c7_c8_limits(bad_ev)

            bad_vin = Path(tmp) / "vin.json"
            vin_obj = json.loads(EQUINOR_VINTAGE_PATH.read_text(encoding="utf-8"))
            vin_obj["assays"]["southern_green_canyon"]["derived_wm3_assay"]["api_gravity"] = 30.0
            bad_vin.write_text(json.dumps(vin_obj), encoding="utf-8")
            with self.assertRaises(ValueError):
                csm.replay_crude_switch_mixture(vintage_path=bad_vin)

        raw_bakken = json.loads(EQUINOR_VINTAGE_PATH.read_text(encoding="utf-8"))["assays"]["bakken"]
        mut_bakken = json.loads(json.dumps(raw_bakken))
        mut_bakken["field_provenance"]["o_wt_frac"] = "ESTIMATED (whole-crude TAN unreported ('<0.1') in Equinor Summary)"
        mut_bakken["observed_tbp_cuts"][4]["hydrogen_wt_pct"] = None  # mid-distillate cut
        d03_mut = csm.build_d03_assay_record(
            mut_bakken,
            received_at_utc="2022-10-26T00:00:00Z",
            custody="TEST",
            raw_missing_tokens={"numeric_value": "1.23", "dl_value": "<0.1"},
        )
        self.assertNotIn("numeric_value", d03_mut["reporting_limits"])
        self.assertEqual(d03_mut["reporting_limits"]["dl_value"], "<0.1")
        tan_miss = next(m for m in d03_mut["missingness_records"] if m["field"] == "observed_properties.total_acid_number_mg_koh_g")
        self.assertEqual(tan_miss["raw_token"], "<0.1")
        self.assertEqual(tan_miss["status"], "BELOW_LIMIT")
        mid_h = next(m for m in d03_mut["missingness_records"] if m["field"] == "observed_tbp_cuts.150-200.hydrogen_wt_pct")
        self.assertEqual(mid_h["status"], "MISSING_NOT_ZERO")
        self.assertNotIn("550-FBP", mid_h["reason"])

        # Finding 6: overflow/underflow CSTR guards, positive T/P in select_flash_mode, bool/int guards in replay
        with self.assertRaises(ValueError):
            csm.cstr_outlet_step_fractions(1e308, 0.0, 1e308, 1e308, 0.5, dt_min=10.0)
        with self.assertRaises(ValueError):
            csm.cstr_outlet_step_fractions(1e-308, 0.0, 1e300, 1e-308, 0.5, dt_min=1.0)
        for bad_t, bad_p in ((0.0, 12.0e5), (-10.0, 12.0e5), (500.0, 0.0), (500.0, -1.0)):
            with self.assertRaises(ValueError):
                csm.select_flash_mode(bad_t, bad_p)
        with self.assertRaises(ValueError):
            csm.select_flash_mode(500.0, 12.0e5, t_min_k=0.0)
        with self.assertRaises(ValueError):
            csm.replay_crude_switch_mixture(initial_feeder=True)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            csm.replay_crude_switch_mixture(initial_feeder=1.0)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            csm.replay_crude_switch_mixture(initial_feeder=2.0)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            csm.replay_crude_switch_mixture(nominal_charge_bbl_per_day=True)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            csm.replay_crude_switch_mixture(duration_minutes=720.0)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            csm.replay_crude_switch_mixture(ramp_start_min=True)  # type: ignore[arg-type]

    def test_round2_convexity_required_consumers_duplicate_vgo_and_flash_regressions(self) -> None:
        from verification.crosshair import check_j23_crude_switch as ch_j23

        # Finding 1: exact IEEE-754 convexity when f_prev == alpha near 1.0
        x = 1.0 - 45 * (2.0 ** -53)
        self.assertTrue(ch_j23.prop_outlet_fraction_bounded(x, x))
        self.assertEqual(csm.cstr_outlet_fraction_step(x, x), x)

        # Finding 2: dropped CDU-100 / FLASH-ZONE, duplicate FCC-4A with doubled mass, baseline VGO_SPLIT mismatch
        replay = csm.replay_crude_switch_mixture(use_conserved_outlet=True)
        m180 = replay["minute_180"]
        canon = m180["canonical"]
        base_consumers = [dict(c) for c in m180["consumers"]]

        for drop_name in ("CDU-100", "FLASH-ZONE"):
            dropped = [c for c in base_consumers if c["consumer"] != drop_name]
            res = csm.check_outlet_mixture_consistent(canon, dropped)
            self.assertFalse(res["passed"])
            self.assertTrue(
                any(m["consumer"] == drop_name and m["reason"] == "MISSING_REQUIRED_CONSUMER" for m in res["mismatches"])
            )

        dup_consumers = [dict(c) for c in base_consumers]
        fcc_copy = dict(next(c for c in base_consumers if c["consumer"] == "FCC-4A"))
        fcc_copy["feed_mass_kg"] = fcc_copy["feed_mass_kg"] * 2.0
        dup_consumers.append(fcc_copy)
        r_dup = csm.check_outlet_mixture_consistent(canon, dup_consumers)
        self.assertFalse(r_dup["passed"])
        self.assertTrue(any(m["consumer"] == "FCC-4A" and m["reason"] == "DUPLICATE_CONSUMER" for m in r_dup["mismatches"]))
        self.assertTrue(any(m["consumer"] == "VGO_SPLIT" for m in r_dup["mismatches"]))

        baseline = csm.replay_crude_switch_mixture(use_conserved_outlet=False)
        b_m180 = baseline["minute_180"]
        self.assertTrue(any(m["consumer"] == "VGO_SPLIT" for m in b_m180["consistency"]["mismatches"]))

        # Finding 3: strict bool & mode consistency in verify_flash_decision_enforced
        for bad_dec in (
            {"use_direct_flash": False, "extrapolated": 1},
            {"use_direct_flash": False, "extrapolated": "true"},
            {"use_direct_flash": False, "near_phase_boundary": 1},
            {"use_direct_flash": False, "mode": "INVALID"},
            {"use_direct_flash": True, "mode": "TABULATED_LOOKUP"},
        ):
            with self.assertRaises(ValueError):
                csm.verify_flash_decision_enforced(bad_dec, "DIRECT_FLASH")

        # Cleanup: expected max_depth=None must fail max_depth_ok
        graph = csm.build_po19_labelled_graph()
        d_none_depth = csm.diff_po19_labelled_graphs({**graph, "max_depth": None}, {**graph, "max_depth": None})
        self.assertFalse(d_none_depth["passed"])
        self.assertFalse(d_none_depth["max_depth_ok"])

    def test_neon_high_round3_regressions(self) -> None:
        import json
        import tempfile
        from pathlib import Path

        # 1. CSTR step-ratio underflow (x == 0.0) returns header holdup (0.0), never alpha (1.0)
        step_res = csm.cstr_outlet_step_fractions(
            m_from_kg=1e150,
            m_to_kg=0.0,
            m_dot_kg_per_min=1e-150,
            holdup_mass_kg=1e150,
            alpha=1.0,
            dt_min=1e-50,
        )
        self.assertEqual(step_res["f_to_out"], 0.0)
        self.assertEqual(step_res["f_from_out"], 1.0)
        # Per-species accumulation preserved at x = 1e-16 < 1e-15
        step_acc = csm.cstr_outlet_step_fractions(
            m_from_kg=1e20,
            m_to_kg=0.0,
            m_dot_kg_per_min=1e4,
            holdup_mass_kg=1e20,
            alpha=1.0,
            dt_min=1.0,
        )
        self.assertEqual(step_acc["m_to_next_kg"], 10_000.0)
        self.assertEqual(step_acc["m_from_next_kg"], 1e20 - 10_000.0)

        # 2. replay_crude_switch_mixture enforces registered C7/C8 limits (fails closed on narrowed/failed/string-bool evidence)
        ev_raw = json.loads(csm.DEFAULT_WM3_EVIDENCE_PATH.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as td:
            narrow_ev = dict(ev_raw)
            narrow_c8 = dict(ev_raw["tabulated_peng_robinson_thermo"])
            narrow_c8["bounds"] = {**narrow_c8["bounds"], "t_max_k": 500.0}
            narrow_ev["tabulated_peng_robinson_thermo"] = narrow_c8
            p_narrow = Path(td) / "ev_narrow.json"
            p_narrow.write_text(json.dumps(narrow_ev), encoding="utf-8")
            # At t=560K > narrowed t_max_k=500K, replay must choose DIRECT_FLASH (extrapolated=True)
            r_narrow = csm.replay_crude_switch_mixture(evidence_path=p_narrow, verify_manifest=False)
            self.assertTrue(r_narrow["probe_record"]["flash_decision"]["extrapolated"])
            self.assertEqual(r_narrow["probe_record"]["flash_decision"]["mode"], "DIRECT_FLASH")

            fail_ev = dict(ev_raw)
            fail_c8 = dict(ev_raw["tabulated_peng_robinson_thermo"])
            fail_c8["passed"] = False
            fail_ev["tabulated_peng_robinson_thermo"] = fail_c8
            p_fail = Path(td) / "ev_fail.json"
            p_fail.write_text(json.dumps(fail_ev), encoding="utf-8")
            with self.assertRaises(ValueError):
                csm.replay_crude_switch_mixture(evidence_path=p_fail, verify_manifest=False)

            str_bool_ev = dict(ev_raw)
            str_bool_c8 = dict(ev_raw["tabulated_peng_robinson_thermo"])
            str_bool_c8["passed"] = "false"
            str_bool_ev["tabulated_peng_robinson_thermo"] = str_bool_c8
            p_str = Path(td) / "ev_str.json"
            p_str.write_text(json.dumps(str_bool_ev), encoding="utf-8")
            with self.assertRaises(ValueError):
                csm.replay_crude_switch_mixture(evidence_path=p_str, verify_manifest=False)

        # 3. Non-default ramp schedule still probes and injects faults at ramp_start_min + ramp_duration_min
        r_custom = csm.replay_crude_switch_mixture(
            duration_minutes=150,
            ramp_start_min=30,
            ramp_duration_min=30,
            inject_fault="corrupt_cut",
        )
        self.assertEqual(r_custom["probe_minute"], 60)
        self.assertIsNotNone(r_custom["probe_record"])
        self.assertFalse(r_custom["probe_record"]["consistency"]["passed"])
        self.assertFalse(r_custom["all_window_consistent"])

        # 4. Canonical conservation, strict int assay_revisions, and PO-19 count/invariant guards
        with self.assertRaises(ValueError):
            csm.check_outlet_mixture_consistent({"f_to_out": 0.4, "f_from_out": 0.4}, [])
        with self.assertRaises(ValueError):
            csm.check_outlet_mixture_consistent({"f_to_out": 0.5, "cut_yields_wt_frac": ()}, [])
        r_bool_rev = csm.check_outlet_mixture_consistent(
            {"f_to_out": 0.5, "assay_revisions": {"mars": 1}},
            [{"consumer": "CDU-100", "f_to_out": 0.5, "assay_revisions": {"mars": True}}],
        )
        self.assertFalse(r_bool_rev["passed"])
        r_dict_cuts = csm.check_outlet_mixture_consistent(
            {"f_to_out": 0.5, "cut_yields_wt_frac": [0.5, 0.5]},
            [{"consumer": "CDU-100", "f_to_out": 0.5, "cut_yields_wt_frac": {"a": 0.5, "b": 0.5}}],
        )
        self.assertFalse(r_dict_cuts["passed"])
        graph = csm.build_po19_labelled_graph()
        self.assertFalse(
            csm.diff_po19_labelled_graphs(
                {**graph, "transition_count": None},
                {**graph, "transition_count": None},
            )["passed"]
        )
        self.assertFalse(
            csm.diff_po19_labelled_graphs(
                {**graph, "transition_count": 0},
                {**graph, "transition_count": 0},
            )["counts_match"]
        )
        self.assertFalse(
            csm.diff_po19_labelled_graphs(
                {**graph, "max_depth": True},
                {**graph, "max_depth": 1},
            )["max_depth_ok"]
        )
        d_inv_false = csm.diff_po19_labelled_graphs(
            {**graph, "invariants_held": False},
            graph,
        )
        self.assertFalse(d_inv_false["passed"])
        self.assertFalse(d_inv_false["invariants_held_ok"])
        self.assertTrue(d_inv_false["counts_match"])
        # bytearray and memoryview rejected on cut_yields_wt_frac and <= 0 rejected on assay_revisions
        with self.assertRaises(ValueError):
            csm.blend_cut_yields(bytearray(b"\x00\x01"), bytearray(b"\x01\x00"), 0.5)
        with self.assertRaises(ValueError):
            csm.blend_cut_yields(memoryview(b"\x00\x01"), memoryview(b"\x01\x00"), 0.5)
        with self.assertRaises(ValueError):
            csm.check_outlet_mixture_consistent({"f_to_out": 0.5, "assay_revisions": {"mars": 0}}, [])
        # Bogus candidate edge status must set counts_match=False
        bogus_edges = dict(graph["edges"])
        bk = next(iter(sorted(bogus_edges)))
        bogus_edges[bk] = ("BOGUS", bogus_edges[bk][1])
        self.assertFalse(
            csm.diff_po19_labelled_graphs(graph, {**graph, "edges": bogus_edges})["counts_match"]
        )
        # Strict int/float and C8 refusal guards in load_registered_c7_c8_limits
        with tempfile.TemporaryDirectory() as td:
            bad_ref = json.loads(csm.DEFAULT_WM3_EVIDENCE_PATH.read_text(encoding="utf-8"))
            bad_ref["tabulated_peng_robinson_thermo"]["out_of_box_t_refused"] = False
            p_br = Path(td) / "ev_badref.json"
            p_br.write_text(json.dumps(bad_ref), encoding="utf-8")
            with self.assertRaises(ValueError):
                csm.replay_crude_switch_mixture(evidence_path=p_br, verify_manifest=False)
            bad_num = json.loads(csm.DEFAULT_WM3_EVIDENCE_PATH.read_text(encoding="utf-8"))
            bad_num["holdout_sgc_crude_switch_transient"]["duration_minutes"] = True
            p_bn = Path(td) / "ev_badnum.json"
            p_bn.write_text(json.dumps(bad_num), encoding="utf-8")
            with self.assertRaises(ValueError):
                csm.load_registered_c7_c8_limits(evidence_path=p_bn, verify_digest=False)

        # 5. build_d03_assay_record rejects missing provenance_class and invalid UTC timestamp
        with self.assertRaises(ValueError):
            csm.build_d03_assay_record(
                {"assay_id": "X"},
                received_at_utc="2026-06-01T00:00:00Z",
                custody="LAB",
            )
        with self.assertRaises(ValueError):
            csm.build_d03_assay_record(
                {"assay_id": "X", "provenance_class": "OBSERVED"},
                received_at_utc="not-a-timestamp",
                custody="LAB",
            )

    def test_neon_high_round6_regressions(self) -> None:
        from unittest import mock

        # 1. C7/C8 register-limit enforcement in load_registered_c7_c8_limits (verify_digest=False)
        base_ev = json.loads(csm.DEFAULT_WM3_EVIDENCE_PATH.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as td:
            def _load_mutated(mutate_fn) -> dict:
                obj = json.loads(json.dumps(base_ev))
                mutate_fn(obj)
                p = Path(td) / "ev.json"
                p.write_text(json.dumps(obj), encoding="utf-8")
                return csm.load_registered_c7_c8_limits(evidence_path=p, verify_digest=False)

            # Inflated C7 rel_tol (1.0 > 1e-9)
            with self.assertRaises(ValueError):
                _load_mutated(lambda o: o["holdout_sgc_crude_switch_transient"]["chsno_balance_check"].__setitem__("rel_tol", 1.0))
            # Non-empty, missing, and non-list C7 errors
            with self.assertRaises(ValueError):
                _load_mutated(lambda o: o["holdout_sgc_crude_switch_transient"]["chsno_balance_check"].__setitem__("errors", ["residual"]))
            with self.assertRaises(ValueError):
                _load_mutated(lambda o: o["holdout_sgc_crude_switch_transient"]["chsno_balance_check"].pop("errors"))
            with self.assertRaises(ValueError):
                _load_mutated(lambda o: o["holdout_sgc_crude_switch_transient"]["chsno_balance_check"].__setitem__("errors", "none"))
            # Degenerate C8 grid_shape and mismatched cell-center count
            for bad_grid in ([1, 1], [4, 21], [45, 4]):
                with self.assertRaises(ValueError):
                    _load_mutated(lambda o, g=bad_grid: o["tabulated_peng_robinson_thermo"].__setitem__("grid_shape", g))
            with self.assertRaises(ValueError):
                _load_mutated(lambda o: o["tabulated_peng_robinson_thermo"].__setitem__("all_cell_centers_tested", 1))
            # Negative and over-limit C8 accuracy metrics
            for metric, limit in csm.C8_ACCURACY_LIMITS.items():
                with self.assertRaises(ValueError):
                    _load_mutated(lambda o, m=metric: o["tabulated_peng_robinson_thermo"].__setitem__(m, -1e-6))
                with self.assertRaises(ValueError):
                    _load_mutated(lambda o, m=metric, lim=limit: o["tabulated_peng_robinson_thermo"].__setitem__(m, lim + 1e-4))
            # Remaining 5 locked C7 limits (round-7): windows_checked, step limits, final settling
            with self.assertRaises(ValueError):
                _load_mutated(lambda o: o["holdout_sgc_crude_switch_transient"]["chsno_balance_check"].__setitem__("windows_checked", 0))
            with self.assertRaises(ValueError):
                _load_mutated(lambda o: o["holdout_sgc_crude_switch_transient"]["chsno_balance_check"].__setitem__("windows_checked", True))
            with self.assertRaises(ValueError):
                _load_mutated(lambda o: o["holdout_sgc_crude_switch_transient"].__setitem__("max_sulfur_step_wt_pct_per_min", 5.0))
            with self.assertRaises(ValueError):
                _load_mutated(lambda o: o["holdout_sgc_crude_switch_transient"].__setitem__("max_sulfur_step_wt_pct_per_min", -0.01))
            with self.assertRaises(ValueError):
                _load_mutated(lambda o: o["holdout_sgc_crude_switch_transient"].__setitem__("max_api_step_per_min", 10.0))
            with self.assertRaises(ValueError):
                _load_mutated(lambda o: o["holdout_sgc_crude_switch_transient"].__setitem__("max_api_step_per_min", -0.01))
            with self.assertRaises(ValueError):
                _load_mutated(lambda o: o["holdout_sgc_crude_switch_transient"].__setitem__("final_sulfur_wt_pct", 0.0))
            with self.assertRaises(ValueError):
                _load_mutated(lambda o: o["holdout_sgc_crude_switch_transient"].__setitem__("final_api_gravity", 50.0))

        # 2. Extreme tau sweep with non-tautological outlet integral balance + negative test
        for tau in (45.0, 1e9, 1e12, 1e15, 1e16, 2e16):
            r_tau = csm.replay_crude_switch_mixture(header_tau_min=tau)
            self.assertTrue(r_tau["chsno_closed_within_1e9"], msg=f"tau={tau}")
            self.assertLess(r_tau["chsno_max_rel_residual_by_species"]["S"], 1e-9, msg=f"tau={tau}")
            self.assertTrue(r_tau["all_window_consistent"], msg=f"tau={tau}")
            for rec in r_tau["window_trace"]:
                self.assertGreaterEqual(rec["out_from_kg"], 0.0, msg=f"tau={tau}, min={rec['minute']}")
                self.assertGreaterEqual(rec["out_to_kg"], 0.0, msg=f"tau={tau}, min={rec['minute']}")

        # Mutate outlet integral independently of dm_sp -> conservation check MUST catch mismatch
        orig_int = csm._cstr_outlet_integral_mass
        with mock.patch.object(
            csm,
            "_cstr_outlet_integral_mass",
            side_effect=lambda m_prev, m_eq, x: orig_int(m_prev, m_eq, x) * 1.01,
        ):
            r_bad_dm = csm.replay_crude_switch_mixture(header_tau_min=45.0)
        self.assertFalse(r_bad_dm["chsno_closed_within_1e9"])

        # Un-confounded clamp-consistency negative control (round-7):
        # Keep in - out == dm_sp identically on every step so the ONLY conservation error comes
        # from clamping m_holdup to 0.0 (k=1.0 never clamps and closes; k=100.0 clamps and fails).
        import inspect
        from generators import wm3_plantwide_aging as wm3

        orig_expm1 = csm.math.expm1

        def _run_consistent_k(k: float) -> dict:
            calls = {"n": 0}

            def _bad_expm1(v: float) -> float:
                calls["n"] += 1
                return -k if calls["n"] == 1 else orig_expm1(v)

            def _consistent_out(m_prev: float, m_eq: float, x: float) -> float:
                frame = inspect.currentframe().f_back
                while frame is not None:
                    if frame.f_code.co_name in ("cstr_outlet_step_fractions", "replay_crude_switch_mixture"):
                        if frame.f_code.co_name == "replay_crude_switch_mixture":
                            return m_eq * x - (m_eq - m_prev) * k
                        break
                    frame = frame.f_back
                return orig_int(m_prev, m_eq, x)

            with mock.patch.object(csm.math, "expm1", side_effect=_bad_expm1), \
                 mock.patch.object(csm, "_cstr_outlet_integral_mass", side_effect=_consistent_out), \
                 mock.patch.object(wm3, "compute_cdu_independent_product_streams", side_effect=lambda hdr, cuts: {"VGO": dict(hdr)}):
                return csm.replay_crude_switch_mixture(header_tau_min=45.0)

        r_no_clamp = _run_consistent_k(1.0)
        self.assertTrue(r_no_clamp["chsno_closed_within_1e9"])
        self.assertLess(max(r_no_clamp["chsno_max_rel_residual_by_species"].values()), 1e-12)

        r_clamped = _run_consistent_k(100.0)
        self.assertFalse(r_clamped["chsno_closed_within_1e9"])
        self.assertGreater(r_clamped["chsno_max_rel_residual_by_species"]["S"], 1.0)
        # Confirm direct assignment -m_init avoids IEEE-754 cancellation when |delta| > 2^53 * init
        m_init_ex = 1.0e4
        m_delta_ex = -1.0e25
        self.assertEqual(m_delta_ex + (-(m_init_ex + m_delta_ex)), 0.0)
        self.assertEqual(-m_init_ex, -1.0e4)

        # 3. Near-boundary x sweep around 1e-15 confirms non-negative out_from_kg and out_to_kg
        for x_val in (1e-16, 1e-15, 1.2e-15, 1.5e-15, 1e-14, 1e-7, 1e-6, 1e-5):
            holdup = 1.0e15
            mdot = holdup * x_val
            for mf, mt, alpha in ((0.0, holdup, 0.0), (holdup, 0.0, 1.0)):
                res = csm.cstr_outlet_step_fractions(
                    m_from_kg=mf,
                    m_to_kg=mt,
                    m_dot_kg_per_min=mdot,
                    holdup_mass_kg=holdup,
                    alpha=alpha,
                    dt_min=1.0,
                )
                self.assertGreaterEqual(res["out_from_kg"], 0.0, msg=f"x={x_val}, alpha={alpha}")
                self.assertGreaterEqual(res["out_to_kg"], 0.0, msg=f"x={x_val}, alpha={alpha}")
                self.assertGreaterEqual(res["f_to_out"], 0.0)
                self.assertLessEqual(res["f_to_out"], 1.0)
                self.assertGreaterEqual(res["f_from_out"], 0.0)
                self.assertLessEqual(res["f_from_out"], 1.0)


if __name__ == "__main__":
    unittest.main()
