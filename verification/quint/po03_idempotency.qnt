// PO-03: Idempotency Across Crash Point 1 (before NATS ack) and Crash Point 2 (exclusive pre-pinned Delta batch retry)
// Governing authorities: ADR-0046, PPC-INT-001 §2, PPC-REVIEW-004 PO-03
// Designed for Apalache bounded model checking (`quint verify --invariant safety_all`),
// executed in CI via `scripts/check_quint.sh` per ADR-0050 and ADR-0064:
// - disjoint_pins: exclusive per-row batch claims prevent two transactions from pinning the same staging key
// - no_silent_drop: delta_published is always a subset of sink_committed_keys (Crash Point 2 retry never marks
//   rows arrived during the crash window as published without committing them to the sink)
// - exact_receipts: each ledger entry requires all the pinned keys and digests in its own version
// - ordered_delivery: the second sink effect waits for the first verified receipt
module po03_idempotency {
  type DeliveryKey = str
  type Digest = str

  var receipts: DeliveryKey -> Digest
  var staging_keys: Set[DeliveryKey]
  var quarantined: Set[DeliveryKey]
  var worker_crashed_cp1: bool
  var pinned_txn1: Set[DeliveryKey]
  var pinned_txn2: Set[DeliveryKey]
  var sink1: DeliveryKey -> Digest
  var sink2: DeliveryKey -> Digest
  var delta_published: Set[DeliveryKey]
  var ledger_txn1_done: bool
  var ledger_txn2_done: bool

  val sink_committed_keys = sink1.keys().union(sink2.keys())
  val expected1 = pinned_txn1.mapBy(k => receipts.get(k))
  val expected2 = pinned_txn2.mapBy(k => receipts.get(k))
  action keep_sink = all { sink1' = sink1, sink2' = sink2 }

  action init = all {
    receipts' = Map(),
    staging_keys' = Set(),
    quarantined' = Set(),
    worker_crashed_cp1' = false,
    pinned_txn1' = Set(),
    pinned_txn2' = Set(),
    sink1' = Map(),
    sink2' = Map(),
    delta_published' = Set(),
    ledger_txn1_done' = false,
    ledger_txn2_done' = false,
  }

  // Crash Point 1: atomic Silver staging + InboxReceipt, optional crash before NATS ack
  action deliver_event(dkey: DeliveryKey, dig: Digest, crash_before_ack: bool): bool =
    if (dkey.in(receipts.keys())) (
      if (receipts.get(dkey) == dig) all {
        receipts' = receipts,
        staging_keys' = staging_keys,
        quarantined' = quarantined,
        worker_crashed_cp1' = false,
        pinned_txn1' = pinned_txn1,
        pinned_txn2' = pinned_txn2,
        keep_sink,
        delta_published' = delta_published,
        ledger_txn1_done' = ledger_txn1_done,
        ledger_txn2_done' = ledger_txn2_done,
      } else all {
        receipts' = receipts,
        staging_keys' = staging_keys,
        quarantined' = quarantined.union(Set(dkey)),
        worker_crashed_cp1' = false,
        pinned_txn1' = pinned_txn1,
        pinned_txn2' = pinned_txn2,
        keep_sink,
        delta_published' = delta_published,
        ledger_txn1_done' = ledger_txn1_done,
        ledger_txn2_done' = ledger_txn2_done,
      }
    ) else all {
      receipts' = receipts.put(dkey, dig),
      staging_keys' = staging_keys.union(Set(dkey)),
      quarantined' = quarantined,
      worker_crashed_cp1' = crash_before_ack,
      pinned_txn1' = pinned_txn1,
      pinned_txn2' = pinned_txn2,
      keep_sink,
      delta_published' = delta_published,
      ledger_txn1_done' = ledger_txn1_done,
      ledger_txn2_done' = ledger_txn2_done,
    }

  // Phase 2a: atomically claim/pin only unpublished, unpinned staging rows to txn1 or txn2
  action pin_txn1 = {
    val claimable = staging_keys.exclude(delta_published).exclude(pinned_txn2)
    all {
      pinned_txn1 == Set(),
      not(ledger_txn1_done),
      claimable != Set(),
      pinned_txn1' = claimable,
      pinned_txn2' = pinned_txn2,
      receipts' = receipts,
      staging_keys' = staging_keys,
      quarantined' = quarantined,
      worker_crashed_cp1' = worker_crashed_cp1,
      keep_sink,
      delta_published' = delta_published,
      ledger_txn1_done' = ledger_txn1_done,
      ledger_txn2_done' = ledger_txn2_done,
    }
  }

  action pin_txn2 = {
    val claimable = staging_keys.exclude(delta_published).exclude(pinned_txn1)
    all {
      pinned_txn1 != Set(),
      pinned_txn2 == Set(),
      not(ledger_txn2_done),
      claimable != Set(),
      pinned_txn2' = claimable,
      pinned_txn1' = pinned_txn1,
      receipts' = receipts,
      staging_keys' = staging_keys,
      quarantined' = quarantined,
      worker_crashed_cp1' = worker_crashed_cp1,
      keep_sink,
      delta_published' = delta_published,
      ledger_txn1_done' = ledger_txn1_done,
      ledger_txn2_done' = ledger_txn2_done,
    }
  }

  // A pre-existing conflicting commit cannot be repaired by a retry.
  pure def write_once(current: DeliveryKey -> Digest, batch: DeliveryKey -> Digest, exact: bool): DeliveryKey -> Digest =
    if (current.keys() != Set()) current
    else if (exact) batch else batch.keys().mapBy(k => "WRONG")

  // Phase 2b: commit txn1 or txn2 pinned set to Delta sink (may crash immediately after before ledger mark)
  action sink_commit_txn1(exact: bool): bool = all {
    pinned_txn1 != Set(),
    not(ledger_txn1_done),
    sink1' = write_once(sink1, expected1, exact),
    sink2' = sink2,
    pinned_txn1' = pinned_txn1,
    pinned_txn2' = pinned_txn2,
    receipts' = receipts,
    staging_keys' = staging_keys,
    quarantined' = quarantined,
    worker_crashed_cp1' = worker_crashed_cp1,
    delta_published' = delta_published,
    ledger_txn1_done' = ledger_txn1_done,
    ledger_txn2_done' = ledger_txn2_done,
  }

  action sink_commit_txn2(exact: bool): bool = all {
    ledger_txn1_done,
    pinned_txn2 != Set(),
    not(ledger_txn2_done),
    sink2' = write_once(sink2, expected2, exact),
    sink1' = sink1,
    pinned_txn1' = pinned_txn1,
    pinned_txn2' = pinned_txn2,
    receipts' = receipts,
    staging_keys' = staging_keys,
    quarantined' = quarantined,
    worker_crashed_cp1' = worker_crashed_cp1,
    delta_published' = delta_published,
    ledger_txn1_done' = ledger_txn1_done,
    ledger_txn2_done' = ledger_txn2_done,
  }

  // Phase 2c: mark ONLY txn's pinned keys as delta_published (never marks newly arrived unpinned rows!)
  action complete_ledger_txn1 = all {
    pinned_txn1 != Set(),
    not(ledger_txn1_done),
    sink1 == expected1,
    delta_published' = delta_published.union(pinned_txn1),
    ledger_txn1_done' = true,
    ledger_txn2_done' = ledger_txn2_done,
    pinned_txn1' = pinned_txn1,
    pinned_txn2' = pinned_txn2,
    receipts' = receipts,
    staging_keys' = staging_keys,
    quarantined' = quarantined,
    worker_crashed_cp1' = worker_crashed_cp1,
    keep_sink,
  }

  action complete_ledger_txn2 = all {
    pinned_txn2 != Set(),
    not(ledger_txn2_done),
    sink2 == expected2,
    delta_published' = delta_published.union(pinned_txn2),
    ledger_txn2_done' = true,
    ledger_txn1_done' = ledger_txn1_done,
    pinned_txn1' = pinned_txn1,
    pinned_txn2' = pinned_txn2,
    receipts' = receipts,
    staging_keys' = staging_keys,
    quarantined' = quarantined,
    worker_crashed_cp1' = worker_crashed_cp1,
    keep_sink,
  }

  action step = any {
    deliver_event("DK1", "D1", true),
    deliver_event("DK1", "D1", false),
    deliver_event("DK1", "D_TAMPERED", false),
    deliver_event("DK2", "D2", false),
    pin_txn1,
    pin_txn2,
    sink_commit_txn1(true),
    sink_commit_txn1(false),
    sink_commit_txn2(true),
    sink_commit_txn2(false),
    complete_ledger_txn1,
    complete_ledger_txn2,
  }

  val no_silent_drop = delta_published.subseteq(sink_committed_keys)
  val disjoint_pins = pinned_txn1.intersect(pinned_txn2) == Set()
  val receipts_match_staging = receipts.keys() == staging_keys
  val exact_receipts = (not(ledger_txn1_done) or sink1 == expected1)
                    and (not(ledger_txn2_done) or sink2 == expected2)
  val ordered_delivery = (sink2.keys() == Set() and not(ledger_txn2_done)) or ledger_txn1_done
  val safety_all = disjoint_pins and no_silent_drop and receipts_match_staging
                and exact_receipts and ordered_delivery
}
