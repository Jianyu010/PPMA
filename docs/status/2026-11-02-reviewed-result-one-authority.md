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
  status line proved the end first — advances nothing and keeps the task revision it reports to
  its receipt. The parity table drives the settlement entry point over the same committed state as
  the owner and protocol entries.
