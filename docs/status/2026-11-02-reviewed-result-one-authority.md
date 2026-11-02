- 2026-11-02 — **A reviewed execution settles through the one lifecycle authority (#1519)**: the
  reviewed-result path had kept its own transition table — it chose `waiting` / `completed` /
  `failed` and the `stopped` execution by hand, so a reviewed result that arrived after an owner
  pause was committed was silently dropped: the task stayed `pausing` with a finished execution,
  its lock held, and the staged result never applied. `settle_result` now asks
  `lifecycle.next_step` for the pair: the completion step records the ended execution and settles
  a committed pause, and a cycle that does not keep the task then accepts the reviewed deliverable
  or failure, so `DELIVERABLE_ACCEPTED` and `EXECUTION_COMPLETED` stop being test-only rules. The
  step also answers the effects: the lock goes because the execution ended (a watch that keeps the
  task keeps it as a review cycle, not as a second owner of a resource), route retirement and
  backlog return follow `retire_routes`, and a pair that already reads `waiting`/`stopped` — a
  status line proved the end first — advances nothing. The revision the receipt reports follows
  every change the settlement commits and not only a moved pair, because recording the checkpoint
  or clearing the task's locks rewrites the task record a stale owner control or decision request
  is fenced against; and the attempt record carries the condition the review settles the execution
  in, so the task, its binding and the attempt cannot read `failed`/`failed`/`stopped` and make
  consistency hold the task the settlement just settled. A pair the completion step refuses is
  not advanced — the owner's pause stands and a terminal lifecycle stays terminal — but the
  reviewed dispatch still proves the execution ended, so the execution column, the binding and the
  lock follow that proof the way a status line that proves the end is recorded, and only the
  lifecycle is left to its owner. A pause of an execution a status line already proved stopped is
  itself a verified stop, so that step releases the dead execution's lock instead of leaving the
  resource held by a task that is not running. The parity table drives the settlement entry point
  over the same committed state as the owner and protocol entries.
