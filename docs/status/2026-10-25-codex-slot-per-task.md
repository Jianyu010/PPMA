- 2026-10-25 — **A Codex Core ask keeps to its task's own cwd slots (#1399)**: slots were shared
  by every task, so any other ask on slot 0 sent the next decide or jurisdiction to a slot with
  no session, a fresh ~600k-token start. `codex session` lines now name the `slot`, an overlap of
  the same task says `busy`, and a session swept as idle says `idle` (#1382). Part of #677.
