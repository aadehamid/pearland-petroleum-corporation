#!/usr/bin/env python3
"""PO-14 Z3 Formal Proofs & Mutant Counterexamples for Isolated IEC 61511 SIS (WM-1d, ADR-0071, ADR-0072).

Proves in Z3:
1. Exhaustive 64-state symbolic 2oo3 / 1oo2-degraded / 2-BAD fail-safe voting correctness and runtime parity.
2. Explicit Z3 `unsat` proofs for:
   - Single-channel spurious-trip immunity when all 3 transmitters are healthy
   - Three healthy channels with >= 2 violated ALWAYS trips
   - >= 2 BAD channels ALWAYS trips fail-safe
   - Trip monotonicity under additional violations or transmitter failures
3. Symbolic Z3 proof of IEC 62881 Cause-and-Effect matrix totality and non-contradiction (Condition 14.3).
4. Registered PO-14 mutants (1oo3 voting; non-latching trip) produce explicit Z3 counterexamples.
5. Runtime checks for non-finite (`NaN`/`inf`) fail-safe handling (Condition 14.1) and BPCS isolation on RESET & RESTART.
"""
from __future__ import annotations

import itertools
import math
import unittest

import z3

from ot.sis_safety import (
    CauseAndEffectError,
    CauseAndEffectMatrix,
    DEFAULT_REFINERY_A_SIF_CONFIGS,
    IsolatedSafetyInstrumentedSystem,
    SIS_NORMAL,
    SIS_READY_FOR_RESTART,
    SIS_TRIPPED_LATCHED,
    SafetyChannelReading,
    SifConfig,
    SisIsolationError,
    evaluate_2oo3_vote,
)


def _z3_spec_2oo3_degraded(
    v1: z3.BoolRef, v2: z3.BoolRef, v3: z3.BoolRef, b1: z3.BoolRef, b2: z3.BoolRef, b3: z3.BoolRef
) -> z3.BoolRef:
    """Symbolic IEC 61511 2oo3 degraded voting specification."""
    bad_cnt = z3.If(b1, 1, 0) + z3.If(b2, 1, 0) + z3.If(b3, 1, 0)
    healthy_viol = (
        z3.If(z3.And(z3.Not(b1), v1), 1, 0)
        + z3.If(z3.And(z3.Not(b2), v2), 1, 0)
        + z3.If(z3.And(z3.Not(b3), v3), 1, 0)
    )
    return z3.Or(
        bad_cnt >= 2,
        z3.And(bad_cnt == 1, healthy_viol >= 1),
        z3.And(bad_cnt == 0, healthy_viol >= 2),
    )


class TestPO14SisSafetyZ3(unittest.TestCase):
    def test_z3_2oo3_degraded_voting_equivalence_trip_guarantees_and_monotonicity(self):
        v1, v2, v3 = z3.Bools("v1 v2 v3")
        b1, b2, b3 = z3.Bools("b1 b2 b3")
        trip = _z3_spec_2oo3_degraded(v1, v2, v3, b1, b2, b3)
        bad_cnt = z3.If(b1, 1, 0) + z3.If(b2, 1, 0) + z3.If(b3, 1, 0)
        v_cnt = z3.If(v1, 1, 0) + z3.If(v2, 1, 0) + z3.If(v3, 1, 0)
        healthy_all = z3.And(z3.Not(b1), z3.Not(b2), z3.Not(b3))

        # 1. Exhaustive 64-combination parity between Z3 spec and Python runtime `evaluate_2oo3_vote`
        for bits in itertools.product((False, True), repeat=6):
            vv = bits[:3]
            bb = bits[3:]
            py_trip, _mode = evaluate_2oo3_vote(vv, bb)
            s = z3.Solver()
            s.add(v1 == vv[0], v2 == vv[1], v3 == vv[2], b1 == bb[0], b2 == bb[1], b3 == bb[2])
            s.add(trip != py_trip)
            self.assertEqual(s.check(), z3.unsat, f"Runtime/Z3 mismatch on v={vv}, b={bb}")

        # 2. Prove single-channel spurious-trip immunity when all 3 channels are healthy
        s_imm = z3.Solver()
        s_imm.add(healthy_all, v_cnt <= 1, trip)
        self.assertEqual(s_imm.check(), z3.unsat)

        # 3. Explicit Z3 proof: three healthy channels with >= 2 violated ALWAYS trips
        s_2oo3 = z3.Solver()
        s_2oo3.add(healthy_all, v_cnt >= 2, z3.Not(trip))
        self.assertEqual(s_2oo3.check(), z3.unsat)

        # 4. Explicit Z3 proof: >= 2 BAD channels ALWAYS trips fail-safe
        s_2bad = z3.Solver()
        s_2bad.add(bad_cnt >= 2, z3.Not(trip))
        self.assertEqual(s_2bad.check(), z3.unsat)

        # 5. Prove trip monotonicity: adding any violation or transmitter fault never suppresses a trip
        v1p, v2p, v3p = z3.Bools("v1p v2p v3p")
        b1p, b2p, b3p = z3.Bools("b1p b2p b3p")
        trip_p = _z3_spec_2oo3_degraded(v1p, v2p, v3p, b1p, b2p, b3p)
        s_mono = z3.Solver()
        s_mono.add(
            z3.Implies(v1, v1p),
            z3.Implies(v2, v2p),
            z3.Implies(v3, v3p),
            z3.Implies(b1, b1p),
            z3.Implies(b2, b2p),
            z3.Implies(b3, b3p),
            trip,
            z3.Not(trip_p),
        )
        self.assertEqual(s_mono.check(), z3.unsat)

    def test_z3_iec62881_cause_and_effect_totality_and_non_contradiction(self):
        """Condition 14.3: Encode IEC 62881 Cause-and-Effect totality and non-contradiction natively in Z3."""
        configs = list(DEFAULT_REFINERY_A_SIF_CONFIGS)
        matrix = CauseAndEffectMatrix(configs)
        final_elements = sorted({c.final_element for c in configs})
        # Command code 0 = RUN_NORMAL; codes 1..K = declared safe states
        safe_states = sorted({c.safe_state for c in configs})
        ss_code = {"RUN_NORMAL": 0, **{ss: idx + 1 for idx, ss in enumerate(safe_states)}}

        def _build_ce_constraints(sif_list: list[SifConfig], act_vars: list[z3.BoolRef], cmd_vars: dict[str, z3.ArithRef]) -> list[z3.BoolRef]:
            # Every active cause forces its final element to its declared safe state;
            # if no cause targeting final element fe is active, cmd[fe] == RUN_NORMAL (0).
            constraints: list[z3.BoolRef] = []
            by_fe: dict[str, list[int]] = {fe: [] for fe in cmd_vars}
            for i, c in enumerate(sif_list):
                by_fe[c.final_element].append(i)
                constraints.append(z3.Implies(act_vars[i], cmd_vars[c.final_element] == ss_code[c.safe_state]))
            for fe, idxs in by_fe.items():
                none_active = z3.And(*[z3.Not(act_vars[i]) for i in idxs]) if idxs else z3.BoolVal(True)
                constraints.append(z3.Implies(none_active, cmd_vars[fe] == ss_code["RUN_NORMAL"]))
            return constraints

        # 1. Prove totality, non-contradiction, uniqueness, and runtime parity over ALL 2^4 = 16 activation vectors
        act = [z3.Bool(f"act_{i}") for i in range(len(configs))]
        cmd = {fe: z3.Int(f"cmd_{fe}") for fe in final_elements}
        base_constraints = _build_ce_constraints(configs, act, cmd)

        for bits in itertools.product((False, True), repeat=len(configs)):
            s = z3.Solver()
            s.add(*base_constraints)
            for i, b in enumerate(bits):
                s.add(act[i] == b)
            # Existence (totality + non-contradiction): MUST be sat
            self.assertEqual(s.check(), z3.sat, f"Z3 found no consistent C&E command for activation {bits}")
            m = s.model()
            z3_cmds = {fe: m.evaluate(cmd[fe]).as_long() for fe in final_elements}

            # Uniqueness: forbidding this model MUST make the solver unsat
            s.add(z3.Or(*[cmd[fe] != z3_cmds[fe] for fe in final_elements]))
            self.assertEqual(s.check(), z3.unsat, f"Z3 found ambiguous C&E commands for activation {bits}")

            # Parity with runtime CauseAndEffectMatrix.resolve_effects
            active_sids = [configs[i].sif_id for i, b in enumerate(bits) if b]
            py_cmds = {fe: ss_code[val] for fe, val in matrix.resolve_effects(active_sids).items()}
            self.assertEqual(z3_cmds, py_cmds, f"Z3/runtime C&E mismatch on {bits}")

        # 2. Mutant contradictory matrix: Z3 MUST return unsat when both conflicting causes are active!
        ss_code["OPEN_WIDE_CONFLICT"] = len(ss_code)
        mut_configs = configs + [
            SifConfig(
                sif_id="SIF-CONFLICT",
                unit_id="4A",
                voting="2oo3",
                direction="HIHI",
                trip_setpoint=760.0,
                unit="degC",
                final_element=configs[0].final_element,
                safe_state="OPEN_WIDE_CONFLICT",
            )
        ]
        m_act = [z3.Bool(f"m_act_{i}") for i in range(len(mut_configs))]
        m_cmd = {fe: z3.Int(f"m_cmd_{fe}") for fe in final_elements}
        s_mut = z3.Solver()
        s_mut.add(*_build_ce_constraints(mut_configs, m_act, m_cmd))
        s_mut.add(m_act[0] == True, m_act[-1] == True)  # noqa: E712
        self.assertEqual(s_mut.check(), z3.unsat, "Contradictory C&E mutant MUST be unsat in Z3")
        with self.assertRaises(CauseAndEffectError):
            CauseAndEffectMatrix(mut_configs)

    def test_z3_po14_mutants_1oo3_and_no_latch_produce_counterexamples(self):
        v1, v2, v3 = z3.Bools("v1 v2 v3")
        b1, b2, b3 = z3.Bools("b1 b2 b3")

        # Registered PO-14 Mutant 1: 1oo3 voting violates single-channel nuisance-trip immunity
        mutant_1oo3 = z3.Or(v1, v2, v3)
        s_m1 = z3.Solver()
        s_m1.add(
            z3.Not(b1),
            z3.Not(b2),
            z3.Not(b3),
            (z3.If(v1, 1, 0) + z3.If(v2, 1, 0) + z3.If(v3, 1, 0)) == 1,
            mutant_1oo3,
        )
        self.assertEqual(s_m1.check(), z3.sat, "1oo3 mutant MUST produce a nuisance-trip counterexample")

        # Registered PO-14 Mutant 2: non-latching trip violates latch persistence when cause clears without reset
        latched_before, cause_now, authorized_reset = z3.Bools("latched_before cause_now authorized_reset")
        latched_correct = z3.Or(cause_now, z3.And(latched_before, z3.Not(authorized_reset)))
        s_ok = z3.Solver()
        s_ok.add(latched_before, z3.Not(authorized_reset), z3.Not(latched_correct))
        self.assertEqual(s_ok.check(), z3.unsat)

        latched_mutant = cause_now
        s_m2 = z3.Solver()
        s_m2.add(latched_before, z3.Not(authorized_reset), z3.Not(latched_mutant))
        self.assertEqual(s_m2.check(), z3.sat, "no-latch mutant MUST produce an unlatched counterexample")

    def test_runtime_nan_failsafe_and_bpcs_isolation_lifecycle(self):
        sis = IsolatedSafetyInstrumentedSystem()
        sid = "SIF-FCC-REGEN-HIHI"

        # Condition 14.1: non-finite readings (NaN/inf) with is_bad=False MUST count as BAD -> FAIL_SAFE_2BAD trip
        r_nan = sis.evaluate_sif(
            sid,
            [
                SafetyChannelReading("CH1", math.nan, False),
                SafetyChannelReading("CH2", math.inf, False),
                SafetyChannelReading("CH3", 705.0, False),
            ],
        )
        self.assertEqual(r_nan["state"], SIS_TRIPPED_LATCHED)
        self.assertEqual(r_nan["vote_mode"], "FAIL_SAFE_2BAD")
        self.assertEqual(r_nan["final_element_command"], "CLOSED_FEED_AND_MIN_AIR")

        # BPCS RESET and RESTART attempts MUST raise SisIsolationError and leave latch intact
        for action in ("RESET", "RESTART"):
            with self.assertRaises(SisIsolationError):
                sis.attempt_write_or_reset(sid, actor_layer="BPCS", actor_id="DCS-PID-4002", action=action)

        # Authorized SIS reset while cause still active -> DENIED
        den = sis.attempt_write_or_reset(sid, actor_layer="SIS_AUTHORIZED_OPERATOR", actor_id="SIS-ENG-01", action="RESET")
        self.assertFalse(den["accepted"])
        self.assertEqual(den["reason"], "CAUSE_STILL_ACTIVE")

        # Cause clears -> stays TRIPPED_LATCHED until explicit authorized RESET + RESTART
        r3 = sis.evaluate_sif(
            sid,
            [
                SafetyChannelReading("CH1", 700.0, False),
                SafetyChannelReading("CH2", 701.0, False),
                SafetyChannelReading("CH3", 702.0, False),
            ],
        )
        self.assertEqual(r3["state"], SIS_TRIPPED_LATCHED)
        self.assertEqual(r3["final_element_command"], "CLOSED_FEED_AND_MIN_AIR")

        rst = sis.attempt_write_or_reset(sid, actor_layer="SIS_AUTHORIZED_OPERATOR", actor_id="SIS-ENG-01", action="RESET")
        self.assertTrue(rst["accepted"])
        self.assertEqual(rst["state"], SIS_READY_FOR_RESTART)
        self.assertEqual(rst["final_element_command"], "CLOSED_FEED_AND_MIN_AIR")

        # BPCS cannot call RESTART even in READY_FOR_RESTART
        with self.assertRaises(SisIsolationError):
            sis.attempt_write_or_reset(sid, actor_layer="BPCS", actor_id="DCS-PID-4002", action="RESTART")

        go = sis.attempt_write_or_reset(sid, actor_layer="SIS_AUTHORIZED_OPERATOR", actor_id="SIS-ENG-01", action="RESTART")
        self.assertTrue(go["accepted"])
        self.assertEqual(go["state"], SIS_NORMAL)
        self.assertEqual(go["final_element_command"], "RUN_NORMAL")


if __name__ == "__main__":
    unittest.main()
