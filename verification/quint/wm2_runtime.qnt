// WM2-RUN-01: the command bus, the journal with its outbox, the close gate, the tier handoff,
// restore and fork of one Branch.
// Governing authorities: ADR-0094, issue 267. This model adds to the PO-03, PO-09 and PO-10
// semantics. Their models are unchanged.
// Verified with `quint verify --invariant safety_all`.
module wm2_runtime {
  // Two kinds of command reach two domains of one Branch.
  //   POST goes to Finance from Plant Physics ("plant"). It adds one journal entry and one outbox row.
  //   HOLD goes to Plant Physics from Lab and Quality ("lab"). It sets one quality hold.
  // A handler may fail late, and a faulty handler may also write state of the other domain.
  pure val maxCommands = 3

  var holds: int             // quality holds, state of Plant Physics
  var journal: int           // journal entries, state of Finance
  var rows: int              // outbox rows, state of Finance
  var status: int -> str     // outbox row to PENDING, POSTED or DEAD
  var receipts: str -> int   // idempotency key to the content it was applied with
  var quarantined: Set[str]
  // The latest command, with the state it met.
  var last: { outcome: str, kind: str, source: str, holdsBefore: int, journalBefore: int, rowsBefore: int }
  var unknownCosts: int      // open UNKNOWN_COST holds of the period
  var imbalance: int         // cents by which the journal is out of balance
  var close: { done: bool, unknownCosts: int, imbalance: int }
  var tier: str
  // The handoffs that were taken. massJump is in units of the tolerance: 1 is exactly at it.
  var handoffs: Set[{ massJump: int, glCents: int }]
  var halted: bool
  var checkpoint: { taken: bool, holds: int, journal: int, rows: int }
  // A restore finds `found` outbox rows in the database. The checkpoint recorded `recorded`.
  var restore: { status: str, found: int, recorded: int }
  var child: { exists: bool, holds: int, journal: int, rows: int }

  action init = all {
    holds' = 0,
    journal' = 0,
    rows' = 0,
    status' = Map(),
    receipts' = Map(),
    quarantined' = Set(),
    last' = { outcome: "NONE", kind: "", source: "", holdsBefore: 0, journalBefore: 0, rowsBefore: 0 },
    unknownCosts' = 0,
    imbalance' = 0,
    close' = { done: false, unknownCosts: 0, imbalance: 0 },
    tier' = "R",
    handoffs' = Set(),
    halted' = false,
    checkpoint' = { taken: false, holds: 0, journal: 0, rows: 0 },
    restore' = { status: "NONE", found: 0, recorded: 0 },
    child' = { exists: false, holds: 0, journal: 0, rows: 0 },
  }

  action keep_commands = all {
    holds' = holds,
    journal' = journal,
    rows' = rows,
    receipts' = receipts,
    quarantined' = quarantined,
    last' = last,
  }

  action keep_ledger = all {
    unknownCosts' = unknownCosts,
    imbalance' = imbalance,
    close' = close,
  }

  action keep_tier = all {
    tier' = tier,
    handoffs' = handoffs,
    halted' = halted,
  }

  action keep_recovery = all {
    checkpoint' = checkpoint,
    restore' = restore,
    child' = child,
  }

  // One command. It is refused, quarantined, rolled back or applied as a whole.
  action dispatch(kind: str, key: str, content: int, source: str, fails: bool, strays: bool): bool = {
    val known = receipts.keys().contains(key)
    val sameContent = known and receipts.get(key) == content
    val allowed = if (kind == "POST") source == "plant" else source == "lab"
    val outcome =
      if (known) (if (sameContent) "DUPLICATE" else "QUARANTINED")
      else if (not(allowed)) "REJECTED"
      else if (fails or strays) "ROLLED_BACK"
      else "APPLIED"
    val applied = outcome == "APPLIED"
    all {
      not(halted),
      receipts.keys().size() < maxCommands,
      last' = { outcome: outcome, kind: kind, source: source, holdsBefore: holds, journalBefore: journal, rowsBefore: rows },
      quarantined' = if (outcome == "QUARANTINED") quarantined.union(Set(key)) else quarantined,
      receipts' = if (applied) receipts.put(key, content) else receipts,
      journal' = if (applied and kind == "POST") journal + 1 else journal,
      rows' = if (applied and kind == "POST") rows + 1 else rows,
      status' = if (applied and kind == "POST") status.put(rows + 1, "PENDING") else status,
      holds' = if (applied and (kind == "HOLD" or strays)) holds + 1 else holds,
      keep_ledger,
      keep_tier,
      keep_recovery,
    }
  }

  // The finance system takes the rows in order. A transient failure leaves the row waiting and
  // nothing overtakes it. Any other failure dead-letters the row, and the next one may go.
  action deliver(row: int, answer: str): bool = {
    val pending = status.keys().filter(other => status.get(other) == "PENDING")
    all {
      not(halted),
      pending.contains(row),
      pending.forall(other => other >= row),
      status' = if (answer == "OK") status.set(row, "POSTED")
        else if (answer == "FATAL") status.set(row, "DEAD")
        else status,
      keep_commands,
      keep_ledger,
      keep_tier,
      keep_recovery,
    }
  }

  action receive_at_unknown_cost = all {
    not(halted),
    unknownCosts < 2,
    unknownCosts' = unknownCosts + 1,
    imbalance' = imbalance,
    close' = close,
    status' = status,
    keep_commands,
    keep_tier,
    keep_recovery,
  }

  action resolve_cost = all {
    not(halted),
    unknownCosts > 0,
    unknownCosts' = unknownCosts - 1,
    imbalance' = imbalance,
    close' = close,
    status' = status,
    keep_commands,
    keep_tier,
    keep_recovery,
  }

  // A fault puts the journal out of balance by `cents`, or a correction brings it back to zero.
  action set_imbalance(cents: int): bool = all {
    not(halted),
    imbalance' = cents,
    unknownCosts' = unknownCosts,
    close' = close,
    status' = status,
    keep_commands,
    keep_tier,
    keep_recovery,
  }

  action try_close = all {
    not(halted),
    not(close.done),
    close' = if (unknownCosts == 0 and imbalance == 0)
      { done: true, unknownCosts: unknownCosts, imbalance: imbalance }
      else close,
    unknownCosts' = unknownCosts,
    imbalance' = imbalance,
    status' = status,
    keep_commands,
    keep_tier,
    keep_recovery,
  }

  // A change of tier. The run stops when a total moved by more than its tolerance or the
  // ledger moved at all.
  action change_tier(massJump: int, glCents: int): bool = {
    val held = massJump <= 1 and glCents == 0
    all {
      not(halted),
      tier' = if (held) (if (tier == "R") "C" else "R") else tier,
      handoffs' = if (held) handoffs.union(Set({ massJump: massJump, glCents: glCents })) else handoffs,
      halted' = not(held),
      status' = status,
      keep_commands,
      keep_ledger,
      keep_recovery,
    }
  }

  action take_checkpoint = all {
    not(halted),
    not(child.exists),
    checkpoint' = { taken: true, holds: holds, journal: journal, rows: rows },
    restore' = restore,
    child' = child,
    status' = status,
    keep_commands,
    keep_ledger,
    keep_tier,
  }

  // The process stops and the database comes back with `found` outbox rows. A database that
  // lost rows the checkpoint recorded is reported. It is never taken for the Branch.
  action crash_and_restore(found: int): bool = all {
    not(halted),
    checkpoint.taken,
    found <= rows,
    restore' = {
      status: if (found >= checkpoint.rows) "RESTORED" else "RECOVERY_GAP",
      found: found, recorded: checkpoint.rows
    },
    halted' = true,
    tier' = tier,
    handoffs' = handoffs,
    checkpoint' = checkpoint,
    child' = child,
    status' = status,
    keep_commands,
    keep_ledger,
  }

  // A fork takes every part from one checkpoint in one step.
  action fork = all {
    not(halted),
    checkpoint.taken,
    not(child.exists),
    child' = { exists: true, holds: checkpoint.holds, journal: checkpoint.journal, rows: checkpoint.rows },
    checkpoint' = checkpoint,
    restore' = restore,
    status' = status,
    keep_commands,
    keep_ledger,
    keep_tier,
  }

  action step = any {
    nondet kind = Set("POST", "HOLD").oneOf()
    nondet key = Set("k1", "k2", "k3").oneOf()
    nondet content = Set(1, 2).oneOf()
    nondet source = Set("plant", "lab", "finance").oneOf()
    nondet fails = Set(true, false).oneOf()
    nondet strays = Set(true, false).oneOf()
    dispatch(kind, key, content, source, fails, strays),
    nondet row = 1.to(maxCommands).oneOf()
    nondet answer = Set("OK", "TRANSIENT", "FATAL").oneOf()
    deliver(row, answer),
    receive_at_unknown_cost,
    resolve_cost,
    nondet cents = Set(-1, 0, 1).oneOf()
    set_imbalance(cents),
    try_close,
    nondet massJump = 0.to(2).oneOf()
    nondet glCents = Set(-1, 0, 1).oneOf()
    change_tier(massJump, glCents),
    take_checkpoint,
    nondet found = 0.to(maxCommands).oneOf()
    crash_and_restore(found),
    fork,
  }

  // The rules.
  val single_writer = (last.outcome == "APPLIED") implies (
    if (last.kind == "POST")
      (last.source == "plant" and holds == last.holdsBefore
        and journal == last.journalBefore + 1 and rows == last.rowsBefore + 1)
    else
      (last.source == "lab" and holds == last.holdsBefore + 1
        and journal == last.journalBefore and rows == last.rowsBefore)
  )
  val refused_command_changes_nothing =
    Set("REJECTED", "ROLLED_BACK", "QUARANTINED", "DUPLICATE").contains(last.outcome) implies (
      holds == last.holdsBefore and journal == last.journalBefore and rows == last.rowsBefore
    )
  val applied_once = journal + holds == receipts.keys().size()
  val entry_with_its_outbox_row = journal == rows
  val first_content_is_kept = quarantined.subseteq(receipts.keys())
  val no_row_is_dropped = (
    1.to(maxCommands).forall(row => status.keys().contains(row) == (row <= rows))
    and rows <= maxCommands
    and status.keys().forall(row => Set("PENDING", "POSTED", "DEAD").contains(status.get(row)))
  )
  val outbox_in_order = status.keys().forall(early => status.keys().forall(late =>
    (early < late and status.get(late) == "POSTED") implies status.get(early) != "PENDING"
  ))
  val close_gate = close.done implies (close.unknownCosts == 0 and close.imbalance == 0)
  val handoff_tolerance = handoffs.forall(h => h.massJump <= 1 and h.glCents == 0)
  val restore_needs_the_tail = (restore.status == "RESTORED") implies (restore.found >= restore.recorded)
  val recovery_gap_is_reported = (restore.status != "NONE" and restore.found < restore.recorded)
    implies (restore.status == "RECOVERY_GAP")
  val fork_clones_every_part = child.exists implies (
    child.holds == checkpoint.holds and child.journal == checkpoint.journal and child.rows == checkpoint.rows
  )
  val safety_all = (
    single_writer and refused_command_changes_nothing and applied_once and entry_with_its_outbox_row
    and first_content_is_kept and no_row_is_dropped and outbox_in_order and close_gate
    and handoff_tolerance and restore_needs_the_tail and recovery_gap_is_reported and fork_clones_every_part
  )
}
