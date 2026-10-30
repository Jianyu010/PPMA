- 2026-10-30 — **A red nightly now holds feature merges (#2067)**: `scripts/ci_nightly.py`
  maintains one open state issue titled `Nightly red streak (<n>)` with label `nightly/red`. A red
  *scheduled* night (hp-laptop's `night=true` dispatch or the workflow's own `schedule`) raises the
  streak; a cancelled duplicate or a skipped night does not count, while `timed_out` and
  `startup_failure` do. After two consecutive red nights, or at once when the latest red night
  failed `soak` or `live`, `scripts/ci_merge.py` holds PRs labelled `type/feature`,
  `type/enhancement`, `new feature` and `type/perf`; bug fixes, docs, tests, CI and
  `priority/critical` security fixes still merge. A green full night (check, soak and live ran and
  passed) closes the state; a hand-run green lifts it only with `<!-- ppma-nightly:verified -->`
  from a person. The owner releases one merge with `pr/hold-override`: the merger checks the label's
  author is the owner account, posts one audit comment naming the override and streak, and removes
  the label after the merge. A state-read API error fails open with a `::warning::`; a malformed
  state fails closed for the throttle decision only. The state is re-read before each throttled
  merge, and `--dry-run` prints every held PR with its reason.
