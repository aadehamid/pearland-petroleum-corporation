// WM2-AUTH-01: time-bound Access Grants, three kinds of authority, maker-checker and control levels
// Governing authorities: ADR-0093, ADR-0056, issue 265. This model adds to the PO-10 semantics.
// po10_policy_authorization.qnt is unchanged.
// Verified with `quint verify --invariant safety_all`.
module wm2_authority {
  type Person = str

  // One Access Grant lets operator "op1" request dispatch. It is backdated: its validity
  // starts at tick 0 and it was recorded at tick 1. It ends at tick 6, which is outside.
  pure val grantRecorded = 1
  pure val grantFrom = 0
  pure val grantUntil = 6
  // The revocation was recorded at tick 4 and names tick 2 as its effective time.
  pure val revocationRecorded = 4
  pure val revocationEffective = 2
  pure val horizon = 7

  pure def later(a: int, b: int): int = if (a >= b) a else b
  pure def earlier(a: int, b: int): int = if (a <= b) a else b

  var now: int
  var revocationKnown: bool
  var denyKnown: bool
  var denyFrom: int
  // The latest access decision, with the facts it was taken on.
  var access: { decidedAt: int, cutoff: int, sessionCutoff: int, revoked: bool, denied: bool, allowed: bool }
  var release: { exists: bool, issuer: Person, lab: bool }
  var permitIssued: bool
  var dispatch: { done: bool, hadAccess: bool, hadRelease: bool }
  var work: { done: bool, hadAccess: bool, hadPermit: bool }
  var approval: { exists: bool, proposer: Person, approver: Person, human: bool }
  var writes: Set[int]

  action init = all {
    now' = 0,
    revocationKnown' = false,
    denyKnown' = false,
    denyFrom' = 0,
    access' = { decidedAt: 0, cutoff: 0, sessionCutoff: 0, revoked: false, denied: false, allowed: false },
    release' = { exists: false, issuer: "", lab: false },
    permitIssued' = false,
    dispatch' = { done: false, hadAccess: false, hadRelease: false },
    work' = { done: false, hadAccess: false, hadPermit: false },
    approval' = { exists: false, proposer: "", approver: "", human: false },
    writes' = Set(),
  }

  action keep_records = all {
    revocationKnown' = revocationKnown,
    denyKnown' = denyKnown,
    denyFrom' = denyFrom,
    release' = release,
    permitIssued' = permitIssued,
  }

  action keep_effects = all {
    dispatch' = dispatch,
    work' = work,
    approval' = approval,
    writes' = writes,
  }

  action tick = all {
    now < horizon,
    now' = now + 1,
    access' = access,
    keep_records,
    keep_effects,
  }

  action record_revocation = all {
    now >= revocationRecorded,
    revocationKnown' = true,
    denyKnown' = denyKnown,
    denyFrom' = denyFrom,
    release' = release,
    permitIssued' = permitIssued,
    now' = now,
    access' = access,
    keep_effects,
  }

  // A DENY on the Contractor Reviewer role, in force from the tick it is recorded.
  action record_deny = all {
    not(denyKnown),
    denyKnown' = true,
    denyFrom' = now,
    revocationKnown' = revocationKnown,
    release' = release,
    permitIssued' = permitIssued,
    now' = now,
    access' = access,
    keep_effects,
  }

  // One access request. The session is bound to a cutoff that the server has reached, and
  // the request is answered at the earlier of its own cutoff and the session's.
  action request_access(requested: int, sessionCutoff: int, contractor: bool): bool = {
    val cutoff = earlier(requested, sessionCutoff)
    val revoked = revocationKnown and cutoff >= later(revocationRecorded, revocationEffective)
    val denied = denyKnown and contractor and cutoff >= denyFrom
    val allowed = (
      sessionCutoff <= now
      and grantRecorded <= cutoff
      and grantFrom <= cutoff
      and cutoff < grantUntil
      and not(revoked)
      and not(denied)
    )
    all {
      access' = {
        decidedAt: now, cutoff: cutoff, sessionCutoff: sessionCutoff,
        revoked: revocationKnown, denied: denied, allowed: allowed
      },
      now' = now,
      keep_records,
      keep_effects,
    }
  }

  // A Release Authorization comes from Lab and Quality, and never from the requester "op1".
  action try_release(issuer: Person, lab: bool): bool = all {
    release' = if (lab and issuer != "op1") { exists: true, issuer: issuer, lab: lab } else release,
    revocationKnown' = revocationKnown,
    denyKnown' = denyKnown,
    denyFrom' = denyFrom,
    permitIssued' = permitIssued,
    now' = now,
    access' = access,
    keep_effects,
  }

  action issue_permit = all {
    permitIssued' = true,
    revocationKnown' = revocationKnown,
    denyKnown' = denyKnown,
    denyFrom' = denyFrom,
    release' = release,
    now' = now,
    access' = access,
    keep_effects,
  }

  action try_dispatch = all {
    dispatch' = if (access.allowed and release.exists)
      { done: true, hadAccess: access.allowed, hadRelease: release.exists }
      else dispatch,
    work' = work,
    approval' = approval,
    writes' = writes,
    now' = now,
    access' = access,
    keep_records,
  }

  action try_work = all {
    work' = if (access.allowed and permitIssued)
      { done: true, hadAccess: access.allowed, hadPermit: permitIssued }
      else work,
    dispatch' = dispatch,
    approval' = approval,
    writes' = writes,
    now' = now,
    access' = access,
    keep_records,
  }

  // The proposal comes from agent "agent1". An approver is another person and a human.
  action try_approve(approver: Person, human: bool): bool = all {
    approval' = if (human and approver != "agent1")
      { exists: true, proposer: "agent1", approver: approver, human: human }
      else approval,
    dispatch' = dispatch,
    work' = work,
    writes' = writes,
    now' = now,
    access' = access,
    keep_records,
  }

  // A write-back to a control level. Levels 0 to 2 take none.
  action try_write(level: int, autonomous: bool, approved: bool): bool = all {
    writes' = if (level >= 3 and level <= 4 and approved and not(autonomous))
      writes.union(Set(level))
      else writes,
    dispatch' = dispatch,
    work' = work,
    approval' = approval,
    now' = now,
    access' = access,
    keep_records,
  }

  action step = any {
    tick,
    record_revocation,
    record_deny,
    nondet requested = 0.to(horizon).oneOf()
    nondet sessionCutoff = 0.to(horizon).oneOf()
    nondet contractor = Set(true, false).oneOf()
    request_access(requested, sessionCutoff, contractor),
    try_release("lab1", true),
    try_release("op1", true),
    try_release("mgr1", false),
    issue_permit,
    try_dispatch,
    try_work,
    try_approve("sup1", true),
    try_approve("agent1", true),
    try_approve("agent2", false),
    nondet level = 0.to(4).oneOf()
    nondet autonomous = Set(true, false).oneOf()
    nondet approved = Set(true, false).oneOf()
    try_write(level, autonomous, approved),
  }

  // The rules, stated with the numbers of this scenario.
  val grant_window = access.allowed implies (access.cutoff >= 1 and access.cutoff < 6)
  val revoked_grant_gives_nothing_later = access.allowed implies not(access.revoked and access.cutoff >= 4)
  val revocation_not_retroactive =
    (access.revoked and not(access.denied) and access.cutoff >= 1 and access.cutoff < 4
      and access.sessionCutoff <= access.decidedAt) implies access.allowed
  val deny_wins = access.allowed implies not(access.denied)
  val cutoff_bound = access.allowed implies (
    access.cutoff <= access.sessionCutoff and access.sessionCutoff <= access.decidedAt and access.decidedAt <= now
  )
  val dispatch_needs_release = dispatch.done implies (dispatch.hadAccess and dispatch.hadRelease)
  val work_needs_permit = work.done implies (work.hadAccess and work.hadPermit)
  val release_from_lab_only = release.exists implies (release.lab and release.issuer != "op1")
  val separation_of_duties = approval.exists implies (approval.human and approval.approver != approval.proposer)
  val no_write_below_level_three = writes.forall(level => level >= 3 and level <= 4)
  val safety_all = (
    grant_window and revoked_grant_gives_nothing_later and revocation_not_retroactive and deny_wins
    and cutoff_bound and dispatch_needs_release and work_needs_permit and release_from_lab_only
    and separation_of_duties and no_write_below_level_three
  )
}
