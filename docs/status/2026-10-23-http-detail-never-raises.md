- 2026-10-23 — **A failed relevance re-check never stops the sweep (#1270)**: reading GitHub's
  error message for the log no longer raises on a body it cannot read (a truncated one raises
  `IncompleteRead`); the log then shows the bare error and the sweep judges the next PR.
