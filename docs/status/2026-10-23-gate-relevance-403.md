- 2026-10-23 — **The gate can ask for a relevance re-check again (#1255)**: Gate queue's `auto` job
  has `issues: write`, so the request comment the re-check posts before re-running a stale PR's
  review no longer fails with 403; a PR whose relevance verdict went stale (20+ merges since its
  review) gets a new verdict instead of a `merge-gate` that stays pending.
