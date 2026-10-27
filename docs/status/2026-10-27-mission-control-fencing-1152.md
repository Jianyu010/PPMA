- 2026-10-27 — **Mission control fencing is complete on the way back (#1152)**: a
  `control.result` is only accepted when its envelope carries the epoch the control fenced, so a
  result stamped with the epoch the owner moved on to can no longer confirm a stop of the attempt
  the revoke replaced. A control resolves once — a later result naming an attempt the control
  never targeted is `invalid_message` instead of resolving the control again, regressing its
  state and replacing the dispositions it resolved on. Retiring a route now requires the task's
  current owner epoch and is recorded once with the cause that ended it, so an old epoch can no
  longer end a subscription its successor relies on and a second retire cannot rewrite why the
  route went away. A route an older epoch installed stays retirable by the reattached owner, and
  a bound revoke commits the new snapshot epoch, the fenced control and its publication intent
  in one commit (proved by a new `tests/core/mission_control/test_revocation_epochs.py`).
