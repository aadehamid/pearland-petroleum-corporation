// PO-09. Compare the parent to a run with no forks after every transition.
// Each tick advances 72 minutes, one twentieth of a day. The effective rate
// cap is in thousands of barrels per day, so a tick adds cap * 50 barrels.
// rev counts elapsed intervals. The first interval consumes the pending
// restriction. A stream address is (seed, weather position).
module po09_branch_isolation {
  type Run = {
    rev: int, cap: int, processed: int, pending: bool,
    seed: int, weather: int, extra: int
  }

  pure val initial = {rev: 0, cap: 36, processed: 0, pending: true, seed: 42, weather: 0, extra: 0}
  pure def advance(r: Run, request: int): Run = {
    val cap = if (r.pending and request > 30) 30 else request
    {rev: r.rev + 1, cap: cap, processed: r.processed + cap * 50, pending: false,
     seed: r.seed, weather: r.weather + 1, extra: r.extra}
  }

  var parent: Run
  var solo: Run
  var saved: Run
  var original: Run
  var left: Run
  var right: Run
  var grandchild: Run
  var grandControl: Run
  var leftControl: Run
  var rightControl: Run
  var forked: bool
  var nested: bool

  action init = all {
    parent' = initial, solo' = initial, saved' = initial, original' = initial,
    left' = initial, right' = initial, grandchild' = initial, grandControl' = initial,
    leftControl' = initial, rightControl' = initial, forked' = false, nested' = false,
  }

  action keepForks = all {
    left' = left, right' = right, leftControl' = leftControl, rightControl' = rightControl,
  }

  action tickParent = all {
    parent' = advance(parent, parent.cap),
    solo' = advance(solo, solo.cap),
    saved' = saved, original' = original, forked' = forked,
    grandchild' = grandchild, grandControl' = grandControl, nested' = nested,
    keepForks,
  }

  action fork = all {
    not(forked),
    parent' = parent, solo' = solo,
    saved' = parent, original' = solo,
    left' = parent, right' = parent, leftControl' = solo, rightControl' = solo,
    grandchild' = grandchild, grandControl' = grandControl, forked' = true, nested' = false,
  }

  action tickLeft = all {
    forked,
    left' = advance(left, 24),
    leftControl' = advance(leftControl, 24),
    right' = right, rightControl' = rightControl,
    parent' = parent, solo' = solo,
    saved' = saved, original' = original,
    grandchild' = grandchild, grandControl' = grandControl, nested' = nested, forked' = true,
  }

  action tickRight = all {
    forked,
    right' = advance(right, 26),
    rightControl' = advance(rightControl, 26),
    left' = left, leftControl' = leftControl,
    parent' = parent, solo' = solo,
    saved' = saved, original' = original,
    grandchild' = grandchild, grandControl' = grandControl, nested' = nested, forked' = true,
  }

  action forkAgain = all {
    forked, not(nested),
    keepForks,
    grandchild' = left, grandControl' = leftControl, nested' = true, forked' = true,
    parent' = parent, solo' = solo, saved' = saved, original' = original,
  }

  action tickGrandchild = all {
    nested,
    grandchild' = advance(grandchild, 20),
    grandControl' = advance(grandControl, 20),
    keepForks,
    parent' = parent,
    saved' = saved,
    solo' = solo, original' = original, nested' = true, forked' = true,
  }

  // An unrelated sensor consumes its own stream without shifting weather.
  action drawExtra = all {
    nested,
    grandControl' = grandControl.with("extra", grandControl.extra + 1),
    grandchild' = grandchild.with("extra", grandchild.extra + 1),
    keepForks,
    parent' = parent, solo' = solo, saved' = saved, original' = original,
    nested' = true, forked' = true,
  }

  action step = any { tickParent, fork, tickLeft, tickRight, forkAgain, tickGrandchild, drawExtra }

  pure def paired(r: Run): bool = r.seed == 42 and r.weather == r.rev
  val inv_parent_unmutated = parent == solo and left == leftControl and right == rightControl
  val inv_grandchild_origin = grandchild == grandControl
  val inv_checkpoint_monotonic = saved == original and saved.rev <= parent.rev and saved.processed <= parent.processed
  val inv_paired = paired(parent) and paired(left) and paired(right) and paired(grandchild)
  val safety_all = inv_parent_unmutated and inv_checkpoint_monotonic and inv_paired and inv_grandchild_origin
}
