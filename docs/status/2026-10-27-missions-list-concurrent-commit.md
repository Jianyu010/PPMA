- 2026-10-27 — **The owner's mission list keeps a task read during a concurrent commit (#1608)**:
  `GET /_local/missions` reads a task's snapshot again (up to three times) when an unrelated
  commit in the space answers `not_ready`, instead of silently leaving a committed task out.
