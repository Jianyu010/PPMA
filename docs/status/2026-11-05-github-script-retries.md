# Status entry

- 2026-11-05 — **Transient GitHub API 5xx no longer fails label workflows (#2321)**: `pr-status.yml`
  and `label-lint.yml` now pass `retries: 3` to `actions/github-script@v7` (default was 0), so a
  single edge-region 502 on `check-runs`/`pulls`/`issues` API calls is retried instead of failing the
  run and opening a workflow-health issue.
