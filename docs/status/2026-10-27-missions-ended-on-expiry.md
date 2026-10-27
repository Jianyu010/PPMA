- 2026-10-27 — **A restart ends missions whose lifetime ran out (#171)**: the §17 survey now
  reports the tasks whose committed `deadline_at` has passed, and the one recovery commit ends
  them — the task goes to `failed` through the lifecycle module with `blocked_reason` and
  `reasons` naming the expired deadline, its routes are retired with that cause, the business
  mutexes it held are deleted, and an owed start intent is blocked rather than re-delivered, so a
  mission past its lifetime is never started by a recovery. A task whose execution is unproven
  (an unconfirmed attempt, or a stop pursuit that gave up) is not ended: recovery records why and
  leaves the task, its locks and its routes where they are (§18, L03). A held task's owed start
  is blocked with the deadline as its cause and is not handed over as owed either, while a stop
  or pause it still owed is re-armed: that execution may still be live.
