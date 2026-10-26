- 2026-10-26 — **A re-run of only the nightly's `tag` job still tags (#1316)**: `ci_nightly_tag`
  read `/actions/runs/{id}/jobs`, which lists only the latest attempt. The `tag` job is
  `continue-on-error`, so a transient API failure there left it the run's only failed job, and
  "Re-run failed jobs" made attempt 2 hold nothing but `tag` — no soak or live steps, so the
  night read as partial and the green commit was never tagged. The job now reads `?filter=all`,
  and `ci_release.proved` keeps each job's conclusion from the newest attempt that ran it: the
  first attempt's proof survives a tag-only re-run, and a re-run that fails the soak is not
  masked by the earlier green one. `ci_release`'s release candidate reads every attempt too, or
  a re-run of one failed job would hide a proved candidate from the release.
