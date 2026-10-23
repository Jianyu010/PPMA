- 2026-10-23 — **The relevance re-check can comment on a PR (#1255)**: `issues: write` (#1257) was
  not enough; GitHub also wants `pull-requests: write` for a comment on a pull request, so Gate
  queue's `auto` job now has both. A re-check that still fails logs which call failed (checkpoint,
  request comment or the review re-run) and GitHub's own message, not a bare `403: Forbidden`.
