- 2026-10-27 — **Codex cwd slots follow the whole session partition (#1402)**: a session-mode codex
  ask takes its slot from a base keyed by space, task, effort and sensitivity labels, and an ask
  with no space takes none of a partition's slots, so neither pushes a warm session to a slot with
  no session (`busy`).
