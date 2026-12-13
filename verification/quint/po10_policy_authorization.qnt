// PO-10: Service-Side Policy Authorization, Separation of Duties, and One-Time Execution
// Governing authorities: ADR-0056 G3-b, AGENT-001 §1, PPC-REVIEW-004 PO-10
// Verified with `quint verify --invariant safety_all`.
module po10_policy_authorization {
  type PropId = str
  type Actor = str
  type Branch = str
  type Digest = str

  var proposals: PropId -> { proposer: Actor, cls: str, branch: Branch, digest: Digest }
  var authorizations: PropId -> { approver: Actor, branch: Branch, digest: Digest }
  var receipts: Set[PropId]
  // Ticks 0, 1, 2 and 3 are before approval, approval, last valid tick and expiry.
  type Request = {
    actor: Actor, roleCurrent: bool, branch: Branch, digest: Digest,
    revision: str, auth: str, key: str, tick: int
  }
  pure val valid = {
    actor: "shift_sup", roleCurrent: true, branch: "b1", digest: "D1",
    revision: "rev1", auth: "A", key: "K", tick: 1
  }
  var lastGrant: Request
  var receiptKey: str
  var effects: int

  action unchanged_execution = all {
    lastGrant' = lastGrant,
    receiptKey' = receiptKey,
    effects' = effects,
    receipts' = receipts,
  }

  action init = all {
    proposals' = Map(
      "P_OK" -> { proposer: "agent1", cls: "REQUIRE_APPROVAL", branch: "b1", digest: "D1" },
      "P_PROHIB" -> { proposer: "agent1", cls: "PROHIBITED", branch: "b1", digest: "D2" }
    ),
    authorizations' = Map(),
    receipts' = Set(),
    lastGrant' = valid,
    receiptKey' = "",
    effects' = 0,
  }

  // Attempt authorization for any proposal/actor; denied attempts leave authorizations unchanged
  action try_authorize(pid: PropId, approver: Actor, approver_is_agent: bool, br: Branch, dig: Digest): bool =
    if (
      pid.in(proposals.keys())
      and proposals.get(pid).cls != "PROHIBITED"
      and (not(approver_is_agent))
      and approver != proposals.get(pid).proposer
      and br == proposals.get(pid).branch
      and dig == proposals.get(pid).digest
    ) all {
      authorizations' = authorizations.put(pid, { approver: approver, branch: br, digest: dig }),
      proposals' = proposals,
      unchanged_execution,
    } else all {
      authorizations' = authorizations,
      proposals' = proposals,
      unchanged_execution,
    }

  // Each step is one serialized attempt. The role and clock are sampled after waiting.
  action try_execute(pid: PropId, req: Request): bool = {
    val replay = pid.in(receipts)
    val allowed = (
      pid.in(authorizations.keys())
      and proposals.get(pid).cls != "PROHIBITED"
      and authorizations.get(pid).branch == req.branch
      and authorizations.get(pid).digest == req.digest
      and authorizations.get(pid).approver == req.actor
      and req.roleCurrent
      and req.auth == "A" and req.revision == "rev1"
      and req.tick >= 1 and req.tick < 3
      and (not(replay) or receiptKey == req.key)
    )
    if (allowed) all {
      receipts' = receipts.union(Set(pid)),
      receiptKey' = if (replay) receiptKey else req.key,
      effects' = if (replay) effects else effects + 1,
      lastGrant' = req,
      proposals' = proposals,
      authorizations' = authorizations,
    } else all {
      unchanged_execution,
      proposals' = proposals,
      authorizations' = authorizations,
    }
  }

  action step = any {
    try_authorize("P_OK", "shift_sup", false, "b1", "D1"),
    try_authorize("P_OK", "agent1", true, "b1", "D1"),
    try_authorize("P_OK", "shift_sup", false, "b2", "D1"),
    try_authorize("P_PROHIB", "shift_sup", false, "b1", "D2"),
    try_execute("P_OK", valid),
    try_execute("P_OK", { ...valid, tick: 0 }),
    try_execute("P_OK", { ...valid, tick: 2 }),
    try_execute("P_OK", { ...valid, tick: 3 }),
    try_execute("P_OK", { ...valid, actor: "other_supervisor" }),
    try_execute("P_OK", { ...valid, roleCurrent: false }),
    try_execute("P_OK", { ...valid, auth: "B" }),
    try_execute("P_OK", { ...valid, revision: "rev2" }),
    try_execute("P_OK", { ...valid, branch: "b2" }),
    try_execute("P_OK", { ...valid, key: "other" }),
    try_execute("P_OK", { ...valid, digest: "D_MUTATED" }),
    try_execute("P_PROHIB", valid),
  }

  val prohibited_never_executed = not("P_PROHIB".in(receipts))
  val separation_of_duties = authorizations.keys().forall(pid =>
    authorizations.get(pid).approver != proposals.get(pid).proposer
  )
  val one_effect = effects == receipts.size()
  val in_window = lastGrant.tick.in(Set(1, 2))
  val scoped_grant = receipts == Set() or (
    lastGrant.key == receiptKey and lastGrant.actor == "shift_sup" and lastGrant.roleCurrent
    and lastGrant.auth == "A" and lastGrant.branch == "b1"
    and lastGrant.revision == "rev1" and lastGrant.digest == "D1"
  )
  val safety_all = prohibited_never_executed and separation_of_duties and one_effect and in_window and scoped_grant
}
