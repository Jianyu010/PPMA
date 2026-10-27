- 2026-10-27 — **The base takes main's newest work in two gated steps (#773)**: `main` merged
  twelve commits while this round's first gate ran, so the round took them in two merges rather
  than one, each gated on its own tree. The first took #1610's "name the program holding a busy
  port" and its follow-up that finds a Windows listener whatever netstat's language — three
  commits, `make check` **10097 passed, 26 skipped, 17 deselected** in 376.33s, exit 0. By the
  time that gate finished main had moved again, so a second clean merge took #1617's cancelled
  SQLite worker error, #1623's soak import keys, #1624's export-is-a-zip correction, #1631's
  relevance re-check edges and #1620's dashboard nightly performance tab — twelve commits — and
  that tree is the one pushed: **10108 passed, 26 skipped, 17 deselected** in 377.24s, exit 0,
  mypy clean over 1215 source files. Neither merge conflicted: the base had touched none of the
  changed files. `git rev-list --left-right --count origin/main...HEAD` reads `0 233` on the merge
  commit and `0 234` with this entry, so the base now holds all of `main` through `aa8b0e81` —
  the first reading this round's sync has taken that is level rather than behind. This is a sync
  of the base, not a move of the base to `main`: integrating it into `main` is still the owner's
  own step.
