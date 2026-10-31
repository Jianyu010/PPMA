- 2026-10-31 — **Metric evidence can name the trusted lane it came from (#1287)**:
  `ci_regression_actions.collect`, `ci_regression_evidence.discover_prior_run_ids` and
  `authenticated_report` take an explicit `workflow` that must be in a closed allowlist —
  `.github/workflows/nightly.yml` (default) or `.github/workflows/cadence-evidence.yml`, the
  Weekly observation lane. Discovery now builds
  `/actions/workflows/<lane>/runs?branch=main&status=success` from the requested lane instead of
  a hard-coded Nightly URL, so a Weekly artifact can be retrieved on a different runner; every
  byte is still re-authenticated by `collect()` (run row, path, SHA, main ancestry, artifact
  digest, ZIP members). A row from one lane is never accepted as a candidate for another, an
  unlisted path fails before any API call, and the CLI exposes the same choice with
  `--workflow`. The authenticated JSON report, discovery metadata and Markdown source table
  record the selected lane, so downstream readers cannot confuse Weekly advisory sources
  with Nightly sources after retrieval. Nothing here publishes a sample, writes history into
  the tree, or gates a PR.
  The issue stays open: the Weekly lane still has to emit a producer-compatible
  `records/<sha256>.json` artifact, which is the remaining wiring.
