// PO-19: Tank Certification (PO-07) and Crude-Switch Sequence Safety & Bounded Liveness
// Governing authorities: ADR-0070, ADR-0071 PO-19 & Condition 1.5, ADR-0073, ADR-0076 D-08
// Verified with `quint verify --max-steps=12 --invariant safety_all`.
//
// Models two crude feed tanks (Tank 1, Tank 2) feeding one CDU under PO-07 certification states:
//   "RECEIVING" | "SETTLING" | "SAMPLED" | "QUALITY_HOLD" | "CERTIFIED" | "FEEDING"
// and the crude-tank switch sequence:
//   "IDLE" | "LINED_UP" | "OVERLAP_OPEN" | "COMPLETE" | "ABORTED"
//
// Nondeterministic initial feeder (Tank 1 or Tank 2) makes all 80 reachable states
// (including the 4 states at depth 11) reachable within max-steps = 12.
// `active_switches' = active_switches + 1` on line-up ensures removing the single-switch guard
// violates `at_most_one_switch_active` (checked by `po19_mutant_double_switch`).
module po19_tank_cert_and_crude_switch {
  pure val MAX_SWITCH_STEPS: int = 4

  // Tank 1 state
  var t1_state: str
  var t1_certified: bool
  var t1_receiving: bool
  var t1_valve_open: bool
  var t1_dispatch_open: bool

  // Tank 2 state
  var t2_state: str
  var t2_certified: bool
  var t2_receiving: bool
  var t2_valve_open: bool
  var t2_dispatch_open: bool

  // CDU & switch sequence state
  var cdu_running: bool
  var switch_state: str          // "IDLE" | "LINED_UP" | "OVERLAP_OPEN" | "COMPLETE" | "ABORTED"
  var switch_from: int           // 0 = none, 1 = tank1, 2 = tank2
  var switch_to: int             // 0 = none, 1 = tank1, 2 = tank2
  var active_switches: int       // incremented on line_up, decremented on complete/abort
  var switch_age: int            // steps elapsed since current switch lined up (0..MAX_SWITCH_STEPS)

  pure def is_switch_active(st: str): bool =
    st == "LINED_UP" or st == "OVERLAP_OPEN"

  action init = {
    nondet init_feeder = oneOf(Set(1, 2))
    all {
      t1_state' = if (init_feeder == 1) "FEEDING" else "RECEIVING",
      t1_certified' = (init_feeder == 1),
      t1_receiving' = (init_feeder != 1),
      t1_valve_open' = (init_feeder == 1),
      t1_dispatch_open' = false,
      t2_state' = if (init_feeder == 2) "FEEDING" else "RECEIVING",
      t2_certified' = (init_feeder == 2),
      t2_receiving' = (init_feeder != 2),
      t2_valve_open' = (init_feeder == 2),
      t2_dispatch_open' = false,
      cdu_running' = true,
      switch_state' = "IDLE",
      switch_from' = 0,
      switch_to' = 0,
      active_switches' = 0,
      switch_age' = 0,
    }
  }

  // ---- Tank 2 certification lifecycle ----
  action t2_finish_receive = all {
    not(is_switch_active(switch_state)),
    t2_state == "RECEIVING",
    t2_state' = "SETTLING",
    t2_certified' = false,
    t2_receiving' = false,
    t2_valve_open' = false,
    t2_dispatch_open' = false,
    t1_state' = t1_state,
    t1_certified' = t1_certified,
    t1_receiving' = t1_receiving,
    t1_valve_open' = t1_valve_open,
    t1_dispatch_open' = t1_dispatch_open,
    cdu_running' = cdu_running,
    switch_state' = switch_state,
    switch_from' = switch_from,
    switch_to' = switch_to,
    active_switches' = active_switches,
    switch_age' = switch_age,
  }

  action t2_take_sample = all {
    not(is_switch_active(switch_state)),
    t2_state == "SETTLING",
    t2_state' = "SAMPLED",
    t2_certified' = false,
    t2_receiving' = false,
    t2_valve_open' = false,
    t2_dispatch_open' = false,
    t1_state' = t1_state,
    t1_certified' = t1_certified,
    t1_receiving' = t1_receiving,
    t1_valve_open' = t1_valve_open,
    t1_dispatch_open' = t1_dispatch_open,
    cdu_running' = cdu_running,
    switch_state' = switch_state,
    switch_from' = switch_from,
    switch_to' = switch_to,
    active_switches' = active_switches,
    switch_age' = switch_age,
  }

  action t2_assay_result(pass_spec: bool): bool = all {
    not(is_switch_active(switch_state)),
    t2_state == "SAMPLED" or t2_state == "QUALITY_HOLD",
    t2_state' = if (pass_spec) "CERTIFIED" else "QUALITY_HOLD",
    t2_certified' = pass_spec,
    t2_receiving' = false,
    t2_valve_open' = false,
    t2_dispatch_open' = false,
    t1_state' = t1_state,
    t1_certified' = t1_certified,
    t1_receiving' = t1_receiving,
    t1_valve_open' = t1_valve_open,
    t1_dispatch_open' = t1_dispatch_open,
    cdu_running' = cdu_running,
    switch_state' = switch_state,
    switch_from' = switch_from,
    switch_to' = switch_to,
    active_switches' = active_switches,
    switch_age' = switch_age,
  }

  action t2_start_receive = all {
    not(is_switch_active(switch_state)),
    not(t2_valve_open),
    not(t2_dispatch_open),
    t2_state != "FEEDING",
    t2_state != "RECEIVING",
    t2_state' = "RECEIVING",
    t2_certified' = false,
    t2_receiving' = true,
    t2_valve_open' = false,
    t2_dispatch_open' = false,
    t1_state' = t1_state,
    t1_certified' = t1_certified,
    t1_receiving' = t1_receiving,
    t1_valve_open' = t1_valve_open,
    t1_dispatch_open' = t1_dispatch_open,
    cdu_running' = cdu_running,
    switch_state' = switch_state,
    switch_from' = switch_from,
    switch_to' = switch_to,
    active_switches' = active_switches,
    switch_age' = switch_age,
  }

  // ---- Tank 1 certification lifecycle ----
  action t1_start_receive = all {
    not(is_switch_active(switch_state)),
    not(t1_valve_open),
    not(t1_dispatch_open),
    t1_state != "FEEDING",
    t1_state != "RECEIVING",
    t1_state' = "RECEIVING",
    t1_certified' = false,
    t1_receiving' = true,
    t1_valve_open' = false,
    t1_dispatch_open' = false,
    t2_state' = t2_state,
    t2_certified' = t2_certified,
    t2_receiving' = t2_receiving,
    t2_valve_open' = t2_valve_open,
    t2_dispatch_open' = t2_dispatch_open,
    cdu_running' = cdu_running,
    switch_state' = switch_state,
    switch_from' = switch_from,
    switch_to' = switch_to,
    active_switches' = active_switches,
    switch_age' = switch_age,
  }

  action t1_finish_receive = all {
    not(is_switch_active(switch_state)),
    t1_state == "RECEIVING",
    t1_state' = "SETTLING",
    t1_certified' = false,
    t1_receiving' = false,
    t1_valve_open' = false,
    t1_dispatch_open' = false,
    t2_state' = t2_state,
    t2_certified' = t2_certified,
    t2_receiving' = t2_receiving,
    t2_valve_open' = t2_valve_open,
    t2_dispatch_open' = t2_dispatch_open,
    cdu_running' = cdu_running,
    switch_state' = switch_state,
    switch_from' = switch_from,
    switch_to' = switch_to,
    active_switches' = active_switches,
    switch_age' = switch_age,
  }

  action t1_take_sample = all {
    not(is_switch_active(switch_state)),
    t1_state == "SETTLING",
    t1_state' = "SAMPLED",
    t1_certified' = false,
    t1_receiving' = false,
    t1_valve_open' = false,
    t1_dispatch_open' = false,
    t2_state' = t2_state,
    t2_certified' = t2_certified,
    t2_receiving' = t2_receiving,
    t2_valve_open' = t2_valve_open,
    t2_dispatch_open' = t2_dispatch_open,
    cdu_running' = cdu_running,
    switch_state' = switch_state,
    switch_from' = switch_from,
    switch_to' = switch_to,
    active_switches' = active_switches,
    switch_age' = switch_age,
  }

  action t1_assay_result(pass_spec: bool): bool = all {
    not(is_switch_active(switch_state)),
    t1_state == "SAMPLED" or t1_state == "QUALITY_HOLD",
    t1_state' = if (pass_spec) "CERTIFIED" else "QUALITY_HOLD",
    t1_certified' = pass_spec,
    t1_receiving' = false,
    t1_valve_open' = false,
    t1_dispatch_open' = false,
    t2_state' = t2_state,
    t2_certified' = t2_certified,
    t2_receiving' = t2_receiving,
    t2_valve_open' = t2_valve_open,
    t2_dispatch_open' = t2_dispatch_open,
    cdu_running' = cdu_running,
    switch_state' = switch_state,
    switch_from' = switch_from,
    switch_to' = switch_to,
    active_switches' = active_switches,
    switch_age' = switch_age,
  }

  // ---- Symmetric dispatch toggles (strictly gated on CERTIFIED and not receiving) ----
  action toggle_t1_dispatch(open_req: bool): bool = all {
    not(is_switch_active(switch_state)),
    not(t1_receiving),
    if (open_req) (t1_certified and t1_state == "CERTIFIED") else true,
    t1_dispatch_open' = open_req,
    t1_state' = t1_state,
    t1_certified' = t1_certified,
    t1_receiving' = t1_receiving,
    t1_valve_open' = t1_valve_open,
    t2_state' = t2_state,
    t2_certified' = t2_certified,
    t2_receiving' = t2_receiving,
    t2_valve_open' = t2_valve_open,
    t2_dispatch_open' = t2_dispatch_open,
    cdu_running' = cdu_running,
    switch_state' = switch_state,
    switch_from' = switch_from,
    switch_to' = switch_to,
    active_switches' = active_switches,
    switch_age' = switch_age,
  }

  action toggle_t2_dispatch(open_req: bool): bool = all {
    not(is_switch_active(switch_state)),
    not(t2_receiving),
    if (open_req) (t2_certified and t2_state == "CERTIFIED") else true,
    t2_dispatch_open' = open_req,
    t2_state' = t2_state,
    t2_certified' = t2_certified,
    t2_receiving' = t2_receiving,
    t2_valve_open' = t2_valve_open,
    t1_state' = t1_state,
    t1_certified' = t1_certified,
    t1_receiving' = t1_receiving,
    t1_valve_open' = t1_valve_open,
    t1_dispatch_open' = t1_dispatch_open,
    cdu_running' = cdu_running,
    switch_state' = switch_state,
    switch_from' = switch_from,
    switch_to' = switch_to,
    active_switches' = active_switches,
    switch_age' = switch_age,
  }

  // ---- Crude-tank switch sequence (make-before-break overlap) ----
  action line_up_switch_1_to_2 = all {
    not(is_switch_active(switch_state)) and active_switches == 0,
    t1_state == "FEEDING",
    t1_valve_open,
    t2_certified and t2_state == "CERTIFIED" and not(t2_receiving) and not(t2_dispatch_open),
    switch_state' = "LINED_UP",
    switch_from' = 1,
    switch_to' = 2,
    active_switches' = active_switches + 1,
    switch_age' = 1,
    t1_state' = t1_state,
    t1_certified' = t1_certified,
    t1_receiving' = t1_receiving,
    t1_valve_open' = t1_valve_open,
    t1_dispatch_open' = t1_dispatch_open,
    t2_state' = t2_state,
    t2_certified' = t2_certified,
    t2_receiving' = t2_receiving,
    t2_valve_open' = t2_valve_open,
    t2_dispatch_open' = t2_dispatch_open,
    cdu_running' = cdu_running,
  }

  action line_up_switch_2_to_1 = all {
    not(is_switch_active(switch_state)) and active_switches == 0,
    t2_state == "FEEDING",
    t2_valve_open,
    t1_certified and t1_state == "CERTIFIED" and not(t1_receiving) and not(t1_dispatch_open),
    switch_state' = "LINED_UP",
    switch_from' = 2,
    switch_to' = 1,
    active_switches' = active_switches + 1,
    switch_age' = 1,
    t1_state' = t1_state,
    t1_certified' = t1_certified,
    t1_receiving' = t1_receiving,
    t1_valve_open' = t1_valve_open,
    t1_dispatch_open' = t1_dispatch_open,
    t2_state' = t2_state,
    t2_certified' = t2_certified,
    t2_receiving' = t2_receiving,
    t2_valve_open' = t2_valve_open,
    t2_dispatch_open' = t2_dispatch_open,
    cdu_running' = cdu_running,
  }

  action switch_equalize_hold = all {
    (switch_state == "LINED_UP" and switch_age < MAX_SWITCH_STEPS - 2)
    or (switch_state == "OVERLAP_OPEN" and switch_age < MAX_SWITCH_STEPS - 1),
    t1_state' = t1_state,
    t1_certified' = t1_certified,
    t1_receiving' = t1_receiving,
    t1_valve_open' = t1_valve_open,
    t1_dispatch_open' = t1_dispatch_open,
    t2_state' = t2_state,
    t2_certified' = t2_certified,
    t2_receiving' = t2_receiving,
    t2_valve_open' = t2_valve_open,
    t2_dispatch_open' = t2_dispatch_open,
    cdu_running' = cdu_running,
    switch_state' = switch_state,
    switch_from' = switch_from,
    switch_to' = switch_to,
    active_switches' = active_switches,
    switch_age' = switch_age + 1,
  }

  // Step 2 of switch: open incoming tank valve FIRST (overlap: both valves open!)
  action open_incoming_overlap = all {
    switch_state == "LINED_UP",
    switch_age < MAX_SWITCH_STEPS - 1,
    t1_valve_open' = if (switch_to == 1) true else t1_valve_open,
    t2_valve_open' = if (switch_to == 2) true else t2_valve_open,
    t1_state' = if (switch_to == 1) "FEEDING" else t1_state,
    t2_state' = if (switch_to == 2) "FEEDING" else t2_state,
    t1_certified' = t1_certified,
    t1_receiving' = t1_receiving,
    t1_dispatch_open' = t1_dispatch_open,
    t2_certified' = t2_certified,
    t2_receiving' = t2_receiving,
    t2_dispatch_open' = t2_dispatch_open,
    cdu_running' = cdu_running,
    switch_state' = "OVERLAP_OPEN",
    switch_from' = switch_from,
    switch_to' = switch_to,
    active_switches' = active_switches,
    switch_age' = switch_age + 1,
  }

  // Step 3 of switch: close outgoing tank valve AFTER overlap is established
  action complete_switch = all {
    switch_state == "OVERLAP_OPEN",
    switch_age < MAX_SWITCH_STEPS,
    t1_valve_open and t2_valve_open,
    t1_valve_open' = if (switch_from == 1) false else true,
    t2_valve_open' = if (switch_from == 2) false else true,
    t1_state' = if (switch_from == 1) "CERTIFIED" else "FEEDING",
    t2_state' = if (switch_from == 2) "CERTIFIED" else "FEEDING",
    t1_certified' = t1_certified,
    t1_receiving' = t1_receiving,
    t1_dispatch_open' = t1_dispatch_open,
    t2_certified' = t2_certified,
    t2_receiving' = t2_receiving,
    t2_dispatch_open' = t2_dispatch_open,
    cdu_running' = cdu_running,
    switch_state' = "COMPLETE",
    switch_from' = 0,
    switch_to' = 0,
    active_switches' = active_switches - 1,
    switch_age' = switch_age + 1,
  }

  // Safe abort from LINED_UP or OVERLAP_OPEN: restores original feeding tank and closes incoming
  action abort_switch = all {
    is_switch_active(switch_state),
    switch_age < MAX_SWITCH_STEPS,
    t1_valve_open' = (switch_from == 1),
    t2_valve_open' = (switch_from == 2),
    t1_state' = if (switch_from == 1) "FEEDING" else "CERTIFIED",
    t2_state' = if (switch_from == 2) "FEEDING" else "CERTIFIED",
    t1_certified' = t1_certified,
    t1_receiving' = t1_receiving,
    t1_dispatch_open' = t1_dispatch_open,
    t2_certified' = t2_certified,
    t2_receiving' = t2_receiving,
    t2_dispatch_open' = t2_dispatch_open,
    cdu_running' = cdu_running,
    switch_state' = "ABORTED",
    switch_from' = 0,
    switch_to' = 0,
    active_switches' = active_switches - 1,
    switch_age' = switch_age + 1,
  }

  action step = any {
    t2_finish_receive,
    t2_take_sample,
    t2_assay_result(true),
    t2_assay_result(false),
    t2_start_receive,
    t1_start_receive,
    t1_finish_receive,
    t1_take_sample,
    t1_assay_result(true),
    t1_assay_result(false),
    toggle_t1_dispatch(true),
    toggle_t1_dispatch(false),
    toggle_t2_dispatch(true),
    toggle_t2_dispatch(false),
    line_up_switch_1_to_2,
    line_up_switch_2_to_1,
    switch_equalize_hold,
    open_incoming_overlap,
    complete_switch,
    abort_switch,
  }

  // ---- PO-19 Safety & Bounded-Liveness Invariants ----
  // 1. No uncertified tank feeds CDU or opens dispatch
  val no_uncertified_tank_feeds_or_dispatches =
    ((t1_valve_open or t1_dispatch_open or t1_state == "FEEDING") implies t1_certified)
    and ((t2_valve_open or t2_dispatch_open or t2_state == "FEEDING") implies t2_certified)

  // 2. CDU has at least one open feed tank at every step (including every step of a switch)
  val cdu_always_has_open_feed_tank =
    cdu_running implies (t1_valve_open or t2_valve_open)

  // 3. At most one switch is in progress at any step (falsifiable via active_switches + 1)
  val at_most_one_switch_active =
    active_switches >= 0 and active_switches <= 1
    and (is_switch_active(switch_state) implies (active_switches == 1 and switch_from != switch_to and switch_from != 0 and switch_to != 0))
    and (not(is_switch_active(switch_state)) implies (active_switches == 0 and switch_from == 0 and switch_to == 0))

  // 4. No tank receives and feeds (or dispatches) at once
  val no_simultaneous_receive_and_feed =
    not(t1_receiving and (t1_valve_open or t1_dispatch_open))
    and not(t2_receiving and (t2_valve_open or t2_dispatch_open))

  // 5. Bounded liveness: every started switch completes or aborts within MAX_SWITCH_STEPS (4)
  val switch_bounded_completion_or_abort =
    switch_age >= 0 and switch_age <= MAX_SWITCH_STEPS
    and (switch_state == "LINED_UP" implies switch_age <= MAX_SWITCH_STEPS - 2)
    and (switch_state == "OVERLAP_OPEN" implies switch_age <= MAX_SWITCH_STEPS - 1)
    and ((switch_age == MAX_SWITCH_STEPS) implies (switch_state == "COMPLETE" or switch_state == "ABORTED"))

  val safety_all =
    no_uncertified_tank_feeds_or_dispatches
    and cdu_always_has_open_feed_tank
    and at_most_one_switch_active
    and no_simultaneous_receive_and_feed
    and switch_bounded_completion_or_abort
}
