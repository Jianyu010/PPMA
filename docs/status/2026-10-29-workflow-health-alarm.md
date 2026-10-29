- 2026-10-29 — **Alarm when a workflow fails where no pull request shows it (#2027)**: a failed run
  reached a person only as a red check on a pull request, or through `nightly-watch.yml`, which
  watches the nightly alone. `Issue triage` (200+ runs, all green) failing would stop human-filed
  issues getting `agent/human-only`, and `Cadence evidence (report-only)` failing — or simply
  stopping — said nothing anywhere. `scripts/ci_workflow_health.py` now runs daily
  (`workflow-health.yml`, 04:40 UTC, `[self-hosted, ppma-gate]`, main only, script fetched from
  `main` by contents API) over the last 26 hours of completed runs: one open
  `Workflow failed outside a PR: <workflow>` issue per workflow whose newest non-PR run is
  `failure`/`timed_out`/`startup_failure`, one marker-keyed comment per further failing run, and a
  comment-then-close when the workflow's next non-PR run is green. PR and merge-queue runs (already
  a red check), cancelled/skipped/stale runs (concurrency), `workflow_call` children (their caller
  carries it) and the alarm itself are excluded; a run still going after the newest completed one
  defers the decision for a day. `tools/ci/gate-job-started` admits the new workflow, and
  `--dry-run` reports without writing.
