- 2026-11-01 — **Recovery refuses to end, resume or settle a mission whose linked records
  disagree (#1518)**: `core.mission_control.consistency.diagnose` is a model-free check over the
  exact mission records `MissionRecovery` reads — tasks, attempts, and the dispatch statuses and
  live Worker records those name. It enforces the linking invariants now documented in
  ARCHITECTURE.md's managed-work authority section: a binding must name an attempt that exists,
  belongs to the same task, names the binding's dispatch and agrees with the attempt condition and
  the task execution; a possibly live execution or unfenced attempt must be the current binding; a
  final dispatch beside a possibly live attempt is a disagreement, never a stop; and a Worker still
  `running` a closed dispatch has an owed review. Findings that may hide a live attempt keep the
  task, its locks, its budget and its routes in place, appear in `MissionSurvey.held`, and are
  reported for inspection in the new `MissionSurvey.inconsistent`; `Recovery.owed_worker_reviews`
  no longer settles such a Worker. ADR-0054 records the companion decision that `MissionTask` owns
  mission status while `DispatchStatus` stays the dispatch's own, with no record migration. Offline
  SQLite restart regressions cover a missing and a mismatched binding, a stale `Worker.running`, and
  a terminal dispatch with a possibly live attempt. The review rounds (#2226 F1–F10) then made the
  Worker guard read every attempt the task records through one predicate shared with the check
  (including a bound attempt whose record is gone, a revoked task whose execution, binding or attempt
  has not stopped, a task whose own dispatch record cannot be read, and a one-shot iterable read
  once), withheld a held, orphaned or unreadably-dispatched task's owed START/RESUME with its own
  recorded cause — exempting only the intent whose own delivery explains the missing record — and
  reported attempts whose task record is missing or unreadable as `attempt_task_missing`. A
  `stale_worker` finding now asks that same predicate over everything the task records, so it never
  calls a Worker's review merely owed while recovery keeps it running. The fifth round (#2226
  F11–F14) then kept the missing-dispatch exemption away from a task that still holds, re-armed a
  start a previous restart blocked for disagreeing records once nothing withholds it any more
  (a deadline refusal stays), reported a final dispatch beside a revoked task's own live attempt —
  §11 exempts the binding rule, not a dispatch record that denies the liveness — and found a
  Worker's owed review through the dispatch record's own `mission_task_id` when no attempt read
  still names that dispatch. The sixth round (#2226 F15, F16) then stopped reading the dispatch
  records no finding can consult — a fenced attempt's and a binding-only one — so recovery's cost
  no longer grows with retained history, and read live Workers by their own records, so a Worker
  still `running` a closed dispatch whose task record is missing or unreadable is reported in
  `MissionSurvey.inconsistent` instead of only logged.
