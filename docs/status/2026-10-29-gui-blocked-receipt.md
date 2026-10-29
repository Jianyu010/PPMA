- 2026-10-29 — **A GUI lane that breaks before any browser case still leaves a receipt (#1921)**:
  `gui-report.yml`'s artifact upload is `if-no-files-found: error`, so when the workspace install or
  the Chromium step failed, nothing matched `.ppma/gui-results/` and the red run published no
  artifact at all — indistinguishable from a broken GUI. A new `Record why no GUI case can run` step
  runs on any failed install or browser outcome and writes `.ppma/gui-results/not-run.json` with the
  candidate SHA and both step outcomes, and the step summary says the artifact carries the reason.
