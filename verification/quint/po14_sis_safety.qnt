// PO-14: Isolated IEC 61511 Safety Instrumented System (2oo3 Degraded Voting, Latching, BPCS Isolation)
// Governing authorities: ADR-0070, ADR-0071 PO-14 & Condition 1.5 (longest sequence = 5 -> depth >= 8, verified at 10)
// Verified with `quint verify --max-steps=10 --invariant safety_all`.
// Every invariant checks observable state/history transitions (no unreachable tautology flags), so
// both registered PO-14 mutants (1oo3 voting and non-latching trip) produce Apalache counterexamples.
module po14_sis_safety {
  var sis_state: str             // "NORMAL" | "TRIPPED_LATCHED" | "READY_FOR_RESTART"
  var prev_sis_state: str
  var cause_active: bool
  var final_element_safe: bool
  var last_action: str           // "INIT" | "SCAN" | "BPCS_ATTEMPT" | "AUTHORIZED_RESET" | "AUTHORIZED_RESTART"
  var last_bad_cnt: int
  var last_healthy_viol: int
  var last_trip_voted: bool

  pure def bool_to_int(b: bool): int = if (b) 1 else 0

  // Exact IEC 61511 degraded voter: DEGRADE_TO_1OO2_ON_SINGLE_BAD_TRIP_ON_TWO_BAD
  pure def vote_2oo3_degraded(
    v1: bool, v2: bool, v3: bool,
    b1: bool, b2: bool, b3: bool
  ): bool = {
    val bad_cnt = bool_to_int(b1) + bool_to_int(b2) + bool_to_int(b3)
    val healthy_viol =
      bool_to_int(not(b1) and v1)
      + bool_to_int(not(b2) and v2)
      + bool_to_int(not(b3) and v3)
    bad_cnt >= 2 or (bad_cnt == 1 and healthy_viol >= 1) or (bad_cnt == 0 and healthy_viol >= 2)
  }

  action init = all {
    sis_state' = "NORMAL",
    prev_sis_state' = "NORMAL",
    cause_active' = false,
    final_element_safe' = false,
    last_action' = "INIT",
    last_bad_cnt' = 0,
    last_healthy_viol' = 0,
    last_trip_voted' = false,
  }

  action scan_channels(v1: bool, v2: bool, v3: bool, b1: bool, b2: bool, b3: bool): bool = {
    val bad_cnt = bool_to_int(b1) + bool_to_int(b2) + bool_to_int(b3)
    val healthy_viol =
      bool_to_int(not(b1) and v1)
      + bool_to_int(not(b2) and v2)
      + bool_to_int(not(b3) and v3)
    val trip = vote_2oo3_degraded(v1, v2, v3, b1, b2, b3)
    all {
      prev_sis_state' = sis_state,
      cause_active' = trip,
      sis_state' = if (trip) "TRIPPED_LATCHED" else sis_state,
      final_element_safe' = if (trip) true else final_element_safe,
      last_action' = "SCAN",
      last_bad_cnt' = bad_cnt,
      last_healthy_viol' = healthy_viol,
      last_trip_voted' = trip,
    }
  }

  // BPCS layer attempts reset/restart: routed through layer guard (actor_layer != "SIS_AUTHORIZED_OPERATOR")
  action bpcs_attempt(actor_layer: str): bool = {
    val authorized = (actor_layer == "SIS_AUTHORIZED_OPERATOR")
    all {
      prev_sis_state' = sis_state,
      sis_state' = if (authorized and sis_state == "TRIPPED_LATCHED" and not(cause_active)) "READY_FOR_RESTART" else sis_state,
      cause_active' = cause_active,
      final_element_safe' = final_element_safe,
      last_action' = if (authorized) "AUTHORIZED_RESET" else "BPCS_ATTEMPT",
      last_bad_cnt' = last_bad_cnt,
      last_healthy_viol' = last_healthy_viol,
      last_trip_voted' = last_trip_voted,
    }
  }

  // Authorized SIS operator reset: accepted ONLY when latched and cause has cleared
  action authorized_reset =
    if (sis_state == "TRIPPED_LATCHED" and not(cause_active)) all {
      prev_sis_state' = sis_state,
      sis_state' = "READY_FOR_RESTART",
      cause_active' = cause_active,
      final_element_safe' = true,
      last_action' = "AUTHORIZED_RESET",
      last_bad_cnt' = last_bad_cnt,
      last_healthy_viol' = last_healthy_viol,
      last_trip_voted' = last_trip_voted,
    } else all {
      prev_sis_state' = sis_state,
      sis_state' = sis_state,
      cause_active' = cause_active,
      final_element_safe' = final_element_safe,
      last_action' = "AUTHORIZED_RESET",
      last_bad_cnt' = last_bad_cnt,
      last_healthy_viol' = last_healthy_viol,
      last_trip_voted' = last_trip_voted,
    }

  // Authorized SIS operator restart confirmation: accepted ONLY from READY_FOR_RESTART while clear
  action authorized_restart =
    if (sis_state == "READY_FOR_RESTART" and not(cause_active)) all {
      prev_sis_state' = sis_state,
      sis_state' = "NORMAL",
      cause_active' = cause_active,
      final_element_safe' = false,
      last_action' = "AUTHORIZED_RESTART",
      last_bad_cnt' = last_bad_cnt,
      last_healthy_viol' = last_healthy_viol,
      last_trip_voted' = last_trip_voted,
    } else all {
      prev_sis_state' = sis_state,
      sis_state' = sis_state,
      cause_active' = cause_active,
      final_element_safe' = final_element_safe,
      last_action' = "AUTHORIZED_RESTART",
      last_bad_cnt' = last_bad_cnt,
      last_healthy_viol' = last_healthy_viol,
      last_trip_voted' = last_trip_voted,
    }

  action step = any {
    nondet v1 = oneOf(Set(false, true))
    nondet v2 = oneOf(Set(false, true))
    nondet v3 = oneOf(Set(false, true))
    nondet b1 = oneOf(Set(false, true))
    nondet b2 = oneOf(Set(false, true))
    nondet b3 = oneOf(Set(false, true))
    scan_channels(v1, v2, v3, b1, b2, b3),
    bpcs_attempt("BPCS"),
    authorized_reset,
    authorized_restart,
  }

  // Falsifiable transition & state invariants (killed by 1oo3 and no-latch mutants!)
  val active_cause_always_tripped_and_safe =
    cause_active implies (sis_state == "TRIPPED_LATCHED" and final_element_safe)
  val latched_or_reset_keeps_safe_state =
    (sis_state == "TRIPPED_LATCHED" or sis_state == "READY_FOR_RESTART") implies final_element_safe
  val latch_persists_without_authorized_reset =
    (prev_sis_state == "TRIPPED_LATCHED" and last_action != "AUTHORIZED_RESET") implies (sis_state == "TRIPPED_LATCHED")
  val no_reset_while_cause_active =
    (last_action == "AUTHORIZED_RESET" and cause_active) implies (sis_state == "TRIPPED_LATCHED")
  val bpcs_never_clears_latch_or_safe_state =
    (last_action == "BPCS_ATTEMPT" and prev_sis_state != "NORMAL") implies (sis_state == prev_sis_state and final_element_safe)
  val voter_single_channel_nuisance_immunity =
    (last_action == "SCAN" and last_bad_cnt == 0 and last_healthy_viol <= 1) implies not(last_trip_voted)
  val voter_required_trip_fires =
    (last_action == "SCAN" and (last_bad_cnt >= 2 or (last_bad_cnt == 1 and last_healthy_viol >= 1) or (last_bad_cnt == 0 and last_healthy_viol >= 2)))
      implies (last_trip_voted and sis_state == "TRIPPED_LATCHED" and final_element_safe)

  val safety_all =
    active_cause_always_tripped_and_safe
    and latched_or_reset_keeps_safe_state
    and latch_persists_without_authorized_reset
    and no_reset_while_cause_active
    and bpcs_never_clears_latch_or_safe_state
    and voter_single_channel_nuisance_immunity
    and voter_required_trip_fires
}
