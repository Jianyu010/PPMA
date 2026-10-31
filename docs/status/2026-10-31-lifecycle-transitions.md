- 2026-10-31 — **Owner controls and peer messages move a mission task through one lifecycle
  authority (#1519)**: an owner pause/revoke now asks `lifecycle.next_step` what the pair
  `(lifecycle, execution)` becomes instead of writing `pausing`/`revoked`/`stopped` by hand, and a
  step that moves nothing is answered without a commit, so a repeated pause or revoke is a no-op
  by the same rule the message path uses. The binding mirrors the execution the step settled, as
  it already did on the message path, so a revoke that unknowns a live execution no longer leaves
  the binding reading `running`.
  Evidence stays evidence: a status line may record itself on its attempt and still settles a
  terminal task's execution when it proves that execution ended, but a line that would make the
  settled task live again moves nothing, a control result without a proof resolves nothing, and
  no status ever releases a lock. Route retirement follows the lifecycle, not the lock: a task
  left `revoked` owns no delivering route whatever its stop evidence, while its lock record stays
  until the execution is proven ended, since the process may still hold the resource.
  `locks.release_allowed` is now the same rule read off the execution, `may_take_over` is gone
  (it contradicted #1994's start-path supersede and was never wired), and recovery decides a lock
  conflict with `locks.plan_locks`, so a start and a recovery ask one all-or-nothing question.
  A new offline parity table drives the owner and protocol entry points over the same committed
  state for confirmed and unconfirmed stops, repeated controls, terminal messages and stale
  epochs, and checks the pair, the lock record, the commit count and the unchanged audit trail.
