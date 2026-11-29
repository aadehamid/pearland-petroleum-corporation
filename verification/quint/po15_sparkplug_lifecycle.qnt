// PO-15: Sparkplug B Session Lifecycle, Per-Tag DBIRTH, bdSeq/seq Mod-256 Parity, and Outage Fidelity
// Governing authorities: ADR-0070, ADR-0071 PO-15 & Condition 1.5 (longest sequence = 7 -> depth >= 9, verified at 10)
// Verified with `quint verify --max-steps=10 --invariant safety_all`.
// Starts seq and bd_seq nondeterministically from {0, 254, 255} so mod-256 wraparound is exercised within depth 10.
// Every invariant checks observable state/history variables (no tautological flags).
module po15_sparkplug_lifecycle {
  var online: bool
  var has_connected_once: bool
  var bd_seq: int
  var last_ndeath_bd_seq: int
  var seq: int

  var obs_t1: bool
  var obs_t2: bool
  var birthed_t1: bool
  var birthed_t2: bool
  var pub_t1: bool
  var pub_t2: bool

  // Observable transition-history variables checked by invariants
  var last_event: str             // "INIT" | "CONNECT" | "DISCONNECT" | "INGEST"
  var prev_online: bool
  var prev_seq: int
  var last_frame_type: str        // "NONE" | "NBIRTH" | "NDEATH" | "DBIRTH" | "DDATA"
  var last_was_good: bool
  var last_was_birthed_before: bool
  var last_emitted: bool

  pure def inc_u8(x: int): int = if (x >= 255) 0 else x + 1
  pure def add_u8(x: int, k: int): int = if (x + k >= 256) (x + k - 256) else (x + k)
  pure def b2i(b: bool): int = if (b) 1 else 0

  action init = {
    nondet start_online = oneOf(Set(false, true))
    nondet init_bd = oneOf(Set(0, 254, 255))
    nondet init_seq = oneOf(Set(0, 254, 255))
    all {
      online' = start_online,
      has_connected_once' = start_online,
      bd_seq' = init_bd,
      last_ndeath_bd_seq' = -1,
      seq' = init_seq,
      obs_t1' = false,
      obs_t2' = false,
      birthed_t1' = false,
      birthed_t2' = false,
      pub_t1' = false,
      pub_t2' = false,
      last_event' = "INIT",
      prev_online' = start_online,
      prev_seq' = init_seq,
      last_frame_type' = "NONE",
      last_was_good' = true,
      last_was_birthed_before' = false,
      last_emitted' = false,
    }
  }

  // Bring node online: NBIRTH(seq=0, bdSeq=inc_u8(prev)) + DBIRTH ONLY for observed tags
  action connect =
    if (not(online)) {
      val next_bd = if (has_connected_once) inc_u8(bd_seq) else bd_seq
      val rebirth_cnt = b2i(obs_t1) + b2i(obs_t2)
      all {
        online' = true,
        has_connected_once' = true,
        bd_seq' = next_bd,
        last_ndeath_bd_seq' = last_ndeath_bd_seq,
        seq' = add_u8(0, rebirth_cnt),
        obs_t1' = obs_t1,
        obs_t2' = obs_t2,
        birthed_t1' = obs_t1,
        birthed_t2' = obs_t2,
        pub_t1' = (pub_t1 or obs_t1),
        pub_t2' = (pub_t2 or obs_t2),
        last_event' = "CONNECT",
        prev_online' = online,
        prev_seq' = seq,
        last_frame_type' = "NBIRTH",
        last_was_good' = true,
        last_was_birthed_before' = false,
        last_emitted' = true,
      }
    } else all {
      online' = online,
      has_connected_once' = has_connected_once,
      bd_seq' = bd_seq,
      last_ndeath_bd_seq' = last_ndeath_bd_seq,
      seq' = seq,
      obs_t1' = obs_t1,
      obs_t2' = obs_t2,
      birthed_t1' = birthed_t1,
      birthed_t2' = birthed_t2,
      pub_t1' = pub_t1,
      pub_t2' = pub_t2,
      last_event' = "CONNECT",
      prev_online' = online,
      prev_seq' = seq,
      last_frame_type' = "NONE",
      last_was_good' = true,
      last_was_birthed_before' = false,
      last_emitted' = false,
    }

  // Broker outage: NDEATH(bdSeq == active NBIRTH bdSeq) and clear session births
  action disconnect_outage =
    if (online) all {
      online' = false,
      has_connected_once' = has_connected_once,
      bd_seq' = bd_seq,
      last_ndeath_bd_seq' = bd_seq,
      seq' = 0,
      obs_t1' = obs_t1,
      obs_t2' = obs_t2,
      birthed_t1' = false,
      birthed_t2' = false,
      pub_t1' = pub_t1,
      pub_t2' = pub_t2,
      last_event' = "DISCONNECT",
      prev_online' = online,
      prev_seq' = seq,
      last_frame_type' = "NDEATH",
      last_was_good' = true,
      last_was_birthed_before' = false,
      last_emitted' = true,
    } else all {
      online' = online,
      has_connected_once' = has_connected_once,
      bd_seq' = bd_seq,
      last_ndeath_bd_seq' = last_ndeath_bd_seq,
      seq' = seq,
      obs_t1' = obs_t1,
      obs_t2' = obs_t2,
      birthed_t1' = birthed_t1,
      birthed_t2' = birthed_t2,
      pub_t1' = pub_t1,
      pub_t2' = pub_t2,
      last_event' = "DISCONNECT",
      prev_online' = online,
      prev_seq' = seq,
      last_frame_type' = "NONE",
      last_was_good' = true,
      last_was_birthed_before' = false,
      last_emitted' = false,
    }

  // Ingest real tag observation for tag 1 (is_t1=true) or tag 2 (is_t1=false)
  action ingest_sample(is_t1: bool, is_good: bool, within_deadband: bool): bool = {
    val already_birthed = if (is_t1) birthed_t1 else birthed_t2
    val emit_ddata = (not(is_good)) or (not(within_deadband))
    if (not(online)) all {
      online' = online,
      has_connected_once' = has_connected_once,
      bd_seq' = bd_seq,
      last_ndeath_bd_seq' = last_ndeath_bd_seq,
      seq' = seq,
      obs_t1' = (obs_t1 or is_t1),
      obs_t2' = (obs_t2 or not(is_t1)),
      birthed_t1' = birthed_t1,
      birthed_t2' = birthed_t2,
      pub_t1' = pub_t1,
      pub_t2' = pub_t2,
      last_event' = "INGEST",
      prev_online' = online,
      prev_seq' = seq,
      last_frame_type' = "NONE",
      last_was_good' = is_good,
      last_was_birthed_before' = already_birthed,
      last_emitted' = false,
    } else if (not(already_birthed)) all {
      online' = online,
      has_connected_once' = has_connected_once,
      bd_seq' = bd_seq,
      last_ndeath_bd_seq' = last_ndeath_bd_seq,
      seq' = inc_u8(seq),
      obs_t1' = (obs_t1 or is_t1),
      obs_t2' = (obs_t2 or not(is_t1)),
      birthed_t1' = (birthed_t1 or is_t1),
      birthed_t2' = (birthed_t2 or not(is_t1)),
      pub_t1' = (pub_t1 or is_t1),
      pub_t2' = (pub_t2 or not(is_t1)),
      last_event' = "INGEST",
      prev_online' = online,
      prev_seq' = seq,
      last_frame_type' = "DBIRTH",
      last_was_good' = is_good,
      last_was_birthed_before' = already_birthed,
      last_emitted' = true,
    } else all {
      online' = online,
      has_connected_once' = has_connected_once,
      bd_seq' = bd_seq,
      last_ndeath_bd_seq' = last_ndeath_bd_seq,
      seq' = if (emit_ddata) inc_u8(seq) else seq,
      obs_t1' = (obs_t1 or is_t1),
      obs_t2' = (obs_t2 or not(is_t1)),
      birthed_t1' = birthed_t1,
      birthed_t2' = birthed_t2,
      pub_t1' = (pub_t1 or (emit_ddata and is_t1)),
      pub_t2' = (pub_t2 or (emit_ddata and not(is_t1))),
      last_event' = "INGEST",
      prev_online' = online,
      prev_seq' = seq,
      last_frame_type' = if (emit_ddata) "DDATA" else "NONE",
      last_was_good' = is_good,
      last_was_birthed_before' = already_birthed,
      last_emitted' = emit_ddata,
    }
  }

  action step = any {
    connect,
    disconnect_outage,
    nondet is_t1 = oneOf(Set(false, true))
    nondet is_good = oneOf(Set(false, true))
    nondet within_db = oneOf(Set(false, true))
    ingest_sample(is_t1, is_good, within_db),
  }

  // Falsifiable state and transition invariants
  val seq_in_byte_range = seq >= 0 and seq <= 255
  val bdseq_in_byte_range = bd_seq >= 0 and bd_seq <= 255
  val no_invented_tags = (pub_t1 implies obs_t1) and (pub_t2 implies obs_t2)
  val birthed_only_when_online = online or (not(birthed_t1) and not(birthed_t2))
  val birthed_subset_observed = (birthed_t1 implies obs_t1) and (birthed_t2 implies obs_t2)
  val ddata_requires_prior_tag_dbirth = (last_frame_type == "DDATA") implies last_was_birthed_before
  val bad_quality_bypasses_deadband = (last_event == "INGEST" and prev_online and not(last_was_good)) implies last_emitted
  val offline_never_emits_data = (last_event == "INGEST" and not(prev_online)) implies not(last_emitted)
  val reconnect_advances_bdseq_mod256 =
    (last_event == "CONNECT" and not(prev_online) and last_ndeath_bd_seq >= 0) implies (bd_seq == inc_u8(last_ndeath_bd_seq))
  val online_emit_advances_seq_mod256 =
    (last_event == "INGEST" and last_emitted) implies (seq == inc_u8(prev_seq))

  val safety_all =
    seq_in_byte_range
    and bdseq_in_byte_range
    and no_invented_tags
    and birthed_only_when_online
    and birthed_subset_observed
    and ddata_requires_prior_tag_dbirth
    and bad_quality_bypasses_deadband
    and offline_never_emits_data
    and reconnect_advances_bdseq_mod256
    and online_emit_advances_seq_mod256
}
