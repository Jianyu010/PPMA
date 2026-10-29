- 2026-10-28 — **What is now true (#1767)**: a wake that could not read a still surface now says so
  instead of raising. Spec §15 lets a wake rerun when an entry it relied on changed while the model
  was thinking, bounded by `RERUNS`; past that bound `Wake.run` fell out of its loop into
  `AssertionError("unreachable")`, and the lane recorded that as `AssertionError: unreachable` with
  nothing an owner could read — a reachable path described as impossible. It now commits
  `Wake._kept_changing`: the wake records are consumed so the same ones cannot drive more asks, no
  command is issued, one `surface` basis ref names the situation, and no `ppma.trigger_failed` is
  written because nothing failed — the surface was never still. A change still pending wakes the
  Commander again on its own trigger. `tests/core/facade/test_wake_reruns.py` pins both halves
  through the real Core with an agent that writes to the space after answering: one change costs
  one rerun and the decision is the second answer's, and a change on every ask costs `RERUNS` asks
  and one recorded outcome (A21, A24).
