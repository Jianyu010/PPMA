- 2026-10-31 — **Owner controls and peer messages move a mission task through one lifecycle
  authority (#1519)**: an owner pause/revoke now asks `lifecycle.next_step` what the pair
  `(lifecycle, execution)` becomes instead of writing `pausing`/`revoked`/`stopped` by hand, and a
  step that moves nothing is answered without a commit, so a repeated pause or revoke is a no-op
  by the same rule the message path uses. The binding mirrors the execution the step settled, as
  it already did on the message path, so a revoke that unknowns a live execution no longer leaves
  the binding reading `running`.
  Evidence stays evidence: a status line may record itself on its attempt, but a task the
  authority has already made terminal is never moved back, and a control result without a proof
  resolves nothing. A revoke releases locks only for an execution that has ended, an unconfirmed
  stop becomes `unknown` and keeps its lock record until a later proof settles it through the same
  step, and a deliverable is accepted only after an ended execution, keeping the recorded
  condition rather than relabelling it `stopped`.
  `locks.release_allowed` is now the same rule read off the execution, `may_take_over` is gone
  (it contradicted #1994's start-path supersede and was never wired), and recovery decides a lock
  conflict with `locks.plan_locks`, so a start and a recovery ask one all-or-nothing question.
  A new offline parity table drives the owner and protocol entry points over the same committed
  state for confirmed and unconfirmed stops, repeated controls, terminal messages and stale
  epochs, and checks the pair, the lock record, the commit count and the unchanged audit trail.
