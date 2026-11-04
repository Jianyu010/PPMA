- 2026-11-03 — **The mission lifecycle authority no longer carries rules nothing drives
  (#1519)**: status reports are evidence about an execution, never a transition (§13.2), so the
  protocol path records what it observed and never asks `lifecycle.next_step` for a running or
  waiting move; the timeout path records `unknown` the same way. That left
  `LifecycleAction.RUNNING`, `WAITING` and `STOP_UNCONFIRMED` — and the L02/L04 rules behind them
  — with no production caller, so they are removed rather than kept as a second, unexercised way
  to move a pair. The `accept_new_input`/`retain_pending` step flags went with them: no caller
  read them, and the only effects a caller commits are `release_locks`, `retire_routes`, the
  moved pair and its revision. The remaining actions are exactly those the owner operations,
  restart recovery, the protocol path and the reviewed settlement invoke. The matrix table and
  its replay sweep shrink from eleven actions (616 cells) to eight (448), and the L02/L04 guards
  stay tested where they now live, in the status/control handling cases; no production behavior,
  audit record or Core commit boundary changed.
