- 2026-10-29 — **A spent call budget costs the sample, not the checkpoint (#1284)**: `within_cap`
  treated a call the *case's own* `budget.calls` refused as a §7.2 hard-invariant failure, so one
  extra turn in one of three repeats vetoed a whole Weekly checkpoint — four lane runs in a row
  lost theirs that way (`clear-command` 7/3/3 and `synthetic-note` 6/6/14 in run 40826365962; the
  passing lane 40834598323 spent 13 on the same cases, so raising the caps only moved the edge).
  The entrypoints now report `failure_code: model_call_refused` with `hard_invariants: true`: the
  runner fails the attempt as `declared call budget exhausted` — it costs its sample and its rate
  slot — and sets no `hard_invariant_failed`, so `ci_weekly_proof` no longer vetoes the checkpoint
  on it. Reporting *more* calls than the declared cap (`call_cap_exceeded`) stays hard, because
  that is the cap not being enforced, and a refusal that comes with a genuinely hard failure stays
  hard as well: the receipt's flag, not the kind, decides the veto. The nightly predicate retry is
  unchanged, so a spent budget is never retried into a second identical refusal.
