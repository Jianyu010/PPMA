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
  review still proves the execution is over, so `execution`, the binding and the attempt record
  that proof together, the way a status line records the same end: recording the attempt alone
  would read as a binding/attempt disagreement, and leaving it live beside a dispatch the review
  already made final is the `dispatch_final_attempt_live` hold. The owner's `lifecycle`,
  checkpoint and lock stay theirs and the revision does not move, so the resume that follows a
  pause still commits at the revision its control was planned against. A pause of a task whose
  execution already reads ended — `stopped` or `failed` — is itself a verified end: the step
  releases the dead execution's lock, keeping the recorded condition, instead of leaving the
  resource held by a task that is not running, and that state is not a dead end — a paused task
  whose execution is proven over may be resumed or started again, while a pause that never
  proved its stop stays refused. The condition a review records is the one it proves — a
  cancelled run is the stop the Host reconciles it by, a failure is a failure — and it never
  overwrites an end the record already proved, on the accepted path as much as on the refused
  one: the completion step still decides the lifecycle, but its own condition — `stopped` for a
  completion, `failed` for an accepted failure — is never written over the evidence. A reviewed
  attempt the task no longer binds names its own end for the same reason — its record's proof,
  else its review's — instead of the pair of whichever execution the task runs now. Because a
  reviewed failure now settles the task's execution as
  `failed`, the workspace sweeps read every ended condition as a finished execution whose
  workspace can go, instead of requiring `stopped`. The parity table drives the settlement
  entry point over the same committed state as the owner and protocol entries.
