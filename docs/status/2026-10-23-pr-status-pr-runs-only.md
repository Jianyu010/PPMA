- 2026-10-23 — **PR status wakes only for a PR's runs (#1229)**: a CI, PR hygiene, OpenCode Review
  or Gate run that is not a pull request's (CI on a push to `main`, a dispatch) no longer starts a
  `ppma-gate` job only for the script to return; such a run has no PR whose labels it could set.
