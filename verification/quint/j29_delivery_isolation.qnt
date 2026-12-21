// J29: Two-branch delivery-key isolation, two-step clearance, and cutoff immutability (#202)
// Governing authorities: PPC-J29-Hardening-Spec.md, PPC-INT-001, PPC-016, ADR-0050, ADR-0071
// Designed for Apalache bounded model checking (`quint verify --invariant safety_all`),
// executed in CI via `scripts/check_quint.sh`.
module j29_delivery_isolation {
  type Branch = str
  type DeliveryKey = str

  var staged: Set[DeliveryKey]
  var collisions: Set[DeliveryKey]
  var sink_committed: Set[DeliveryKey]
  var published: Set[DeliveryKey]
  var full_grant1: bool
  var full_load1: bool
  var full_assay2: bool
  var full_grant2: bool
  var full_load2: bool
  var short_grant1: bool
  var short_load1: bool
  var short_assay2: bool
  var short_grant2: bool
  var short_load2: bool
  var cutoff_locked: bool
  var snapshot_version: int
  var locked_snapshot_version: int

  pure def branch_key(branch: Branch, load_id: str): DeliveryKey =
    if (branch == "full") (if (load_id == "L1") "full:L1" else "full:L2")
    else (if (load_id == "L1") "short:L1" else "short:L2")

  action init = all {
    staged' = Set(),
    collisions' = Set(),
    sink_committed' = Set(),
    published' = Set(),
    full_grant1' = false,
    full_load1' = false,
    full_assay2' = false,
    full_grant2' = false,
    full_load2' = false,
    short_grant1' = false,
    short_load1' = false,
    short_assay2' = false,
    short_grant2' = false,
    short_load2' = false,
    cutoff_locked' = false,
    snapshot_version' = 0,
    locked_snapshot_version' = 0,
  }

  action keep_flags = all {
    full_grant1' = full_grant1,
    full_load1' = full_load1,
    full_assay2' = full_assay2,
    full_grant2' = full_grant2,
    full_load2' = full_load2,
    short_grant1' = short_grant1,
    short_load1' = short_load1,
    short_assay2' = short_assay2,
    short_grant2' = short_grant2,
    short_load2' = short_load2,
    cutoff_locked' = cutoff_locked,
    snapshot_version' = snapshot_version,
    locked_snapshot_version' = locked_snapshot_version,
  }

  action keep_delivery = all {
    staged' = staged,
    collisions' = collisions,
    sink_committed' = sink_committed,
    published' = published,
  }

  action record_key(k: DeliveryKey): bool =
    if (k.in(staged)) all {
      staged' = staged,
      collisions' = collisions.union(Set(k)),
      sink_committed' = sink_committed,
      published' = published,
    } else all {
      staged' = staged.union(Set(k)),
      collisions' = collisions,
      sink_committed' = sink_committed,
      published' = published,
    }

  action grant1_full = all {
    not(full_grant1),
    full_grant1' = true,
    full_load1' = full_load1,
    full_assay2' = full_assay2,
    full_grant2' = full_grant2,
    full_load2' = full_load2,
    short_grant1' = short_grant1,
    short_load1' = short_load1,
    short_assay2' = short_assay2,
    short_grant2' = short_grant2,
    short_load2' = short_load2,
    cutoff_locked' = cutoff_locked,
    snapshot_version' = if (not(cutoff_locked)) snapshot_version + 1 else snapshot_version,
    locked_snapshot_version' = locked_snapshot_version,
    keep_delivery,
  }

  action load1_full = all {
    full_grant1,
    not(full_load1),
    record_key(branch_key("full", "L1")),
    full_grant1' = full_grant1,
    full_load1' = true,
    full_assay2' = full_assay2,
    full_grant2' = full_grant2,
    full_load2' = full_load2,
    short_grant1' = short_grant1,
    short_load1' = short_load1,
    short_assay2' = short_assay2,
    short_grant2' = short_grant2,
    short_load2' = short_load2,
    cutoff_locked' = cutoff_locked,
    snapshot_version' = if (not(cutoff_locked)) snapshot_version + 1 else snapshot_version,
    locked_snapshot_version' = locked_snapshot_version,
  }

  action assay2_full = all {
    full_load1,
    not(full_assay2),
    full_grant1' = full_grant1,
    full_load1' = full_load1,
    full_assay2' = true,
    full_grant2' = full_grant2,
    full_load2' = full_load2,
    short_grant1' = short_grant1,
    short_load1' = short_load1,
    short_assay2' = short_assay2,
    short_grant2' = short_grant2,
    short_load2' = short_load2,
    cutoff_locked' = cutoff_locked,
    snapshot_version' = snapshot_version,
    locked_snapshot_version' = locked_snapshot_version,
    keep_delivery,
  }

  action grant2_full = all {
    full_assay2,
    not(full_grant2),
    full_grant1' = full_grant1,
    full_load1' = full_load1,
    full_assay2' = full_assay2,
    full_grant2' = true,
    full_load2' = full_load2,
    short_grant1' = short_grant1,
    short_load1' = short_load1,
    short_assay2' = short_assay2,
    short_grant2' = short_grant2,
    short_load2' = short_load2,
    cutoff_locked' = cutoff_locked,
    snapshot_version' = snapshot_version,
    locked_snapshot_version' = locked_snapshot_version,
    keep_delivery,
  }

  action load2_full = all {
    full_grant2,
    not(full_load2),
    record_key(branch_key("full", "L2")),
    full_grant1' = full_grant1,
    full_load1' = full_load1,
    full_assay2' = full_assay2,
    full_grant2' = full_grant2,
    full_load2' = true,
    short_grant1' = short_grant1,
    short_load1' = short_load1,
    short_assay2' = short_assay2,
    short_grant2' = short_grant2,
    short_load2' = short_load2,
    cutoff_locked' = cutoff_locked,
    snapshot_version' = if (not(cutoff_locked)) snapshot_version + 1 else snapshot_version,
    locked_snapshot_version' = locked_snapshot_version,
  }

  action grant1_short = all {
    not(short_grant1),
    full_grant1' = full_grant1,
    full_load1' = full_load1,
    full_assay2' = full_assay2,
    full_grant2' = full_grant2,
    full_load2' = full_load2,
    short_grant1' = true,
    short_load1' = short_load1,
    short_assay2' = short_assay2,
    short_grant2' = short_grant2,
    short_load2' = short_load2,
    cutoff_locked' = cutoff_locked,
    snapshot_version' = snapshot_version,
    locked_snapshot_version' = locked_snapshot_version,
    keep_delivery,
  }

  action load1_short = all {
    short_grant1,
    not(short_load1),
    record_key(branch_key("short", "L1")),
    full_grant1' = full_grant1,
    full_load1' = full_load1,
    full_assay2' = full_assay2,
    full_grant2' = full_grant2,
    full_load2' = full_load2,
    short_grant1' = short_grant1,
    short_load1' = true,
    short_assay2' = short_assay2,
    short_grant2' = short_grant2,
    short_load2' = short_load2,
    cutoff_locked' = cutoff_locked,
    snapshot_version' = snapshot_version,
    locked_snapshot_version' = locked_snapshot_version,
  }

  action assay2_short = all {
    short_load1,
    not(short_assay2),
    full_grant1' = full_grant1,
    full_load1' = full_load1,
    full_assay2' = full_assay2,
    full_grant2' = full_grant2,
    full_load2' = full_load2,
    short_grant1' = short_grant1,
    short_load1' = short_load1,
    short_assay2' = true,
    short_grant2' = short_grant2,
    short_load2' = short_load2,
    cutoff_locked' = cutoff_locked,
    snapshot_version' = snapshot_version,
    locked_snapshot_version' = locked_snapshot_version,
    keep_delivery,
  }

  action grant2_short = all {
    short_assay2,
    not(short_grant2),
    full_grant1' = full_grant1,
    full_load1' = full_load1,
    full_assay2' = full_assay2,
    full_grant2' = full_grant2,
    full_load2' = full_load2,
    short_grant1' = short_grant1,
    short_load1' = short_load1,
    short_assay2' = short_assay2,
    short_grant2' = true,
    short_load2' = short_load2,
    cutoff_locked' = cutoff_locked,
    snapshot_version' = snapshot_version,
    locked_snapshot_version' = locked_snapshot_version,
    keep_delivery,
  }

  action load2_short = all {
    short_grant2,
    not(short_load2),
    record_key(branch_key("short", "L2")),
    full_grant1' = full_grant1,
    full_load1' = full_load1,
    full_assay2' = full_assay2,
    full_grant2' = full_grant2,
    full_load2' = full_load2,
    short_grant1' = short_grant1,
    short_load1' = short_load1,
    short_assay2' = short_assay2,
    short_grant2' = short_grant2,
    short_load2' = true,
    cutoff_locked' = cutoff_locked,
    snapshot_version' = snapshot_version,
    locked_snapshot_version' = locked_snapshot_version,
  }

  action commit_sink = all {
    staged != Set(),
    sink_committed' = staged,
    staged' = staged,
    collisions' = collisions,
    published' = published,
    keep_flags,
  }

  action publish_committed = all {
    sink_committed != Set(),
    published' = sink_committed,
    staged' = staged,
    collisions' = collisions,
    sink_committed' = sink_committed,
    keep_flags,
  }

  action lock_cutoff = all {
    not(cutoff_locked),
    cutoff_locked' = true,
    locked_snapshot_version' = snapshot_version,
    snapshot_version' = snapshot_version,
    full_grant1' = full_grant1,
    full_load1' = full_load1,
    full_assay2' = full_assay2,
    full_grant2' = full_grant2,
    full_load2' = full_load2,
    short_grant1' = short_grant1,
    short_load1' = short_load1,
    short_assay2' = short_assay2,
    short_grant2' = short_grant2,
    short_load2' = short_load2,
    keep_delivery,
  }

  action late_credit_or_objection = all {
    cutoff_locked,
    snapshot_version' = snapshot_version,
    locked_snapshot_version' = locked_snapshot_version,
    cutoff_locked' = cutoff_locked,
    full_grant1' = full_grant1,
    full_load1' = full_load1,
    full_assay2' = full_assay2,
    full_grant2' = full_grant2,
    full_load2' = full_load2,
    short_grant1' = short_grant1,
    short_load1' = short_load1,
    short_assay2' = short_assay2,
    short_grant2' = short_grant2,
    short_load2' = short_load2,
    keep_delivery,
  }

  action step = any {
    grant1_full,
    load1_full,
    assay2_full,
    grant2_full,
    load2_full,
    grant1_short,
    load1_short,
    assay2_short,
    grant2_short,
    load2_short,
    commit_sink,
    publish_committed,
    lock_cutoff,
    late_credit_or_objection,
  }

  val branch_keys_disjoint = collisions == Set()
  val no_early_load2 = (not(full_load2) or (full_assay2 and full_grant2))
                   and (not(short_load2) or (short_assay2 and short_grant2))
  val no_silent_drop = published.subseteq(sink_committed)
  val decision_immutable_after_cutoff =
    not(cutoff_locked) or (snapshot_version == locked_snapshot_version)
  val safety_all = branch_keys_disjoint and no_early_load2
                and no_silent_drop and decision_immutable_after_cutoff
}
