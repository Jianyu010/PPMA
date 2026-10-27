- 2026-10-27 — **One synthetic release-matrix candidate, demonstrated end to end (#1288)**:
  `docs/specs/release-matrix-demo/` checks in a fake candidate SHA with synthetic #988 receipts
  for `linux-offline-check` and `linux-synthetic-soak`, one synthetic §6 sign-off for the required
  Windows row, and the report the validator produces from them, which says `PASS` and
  `release_allowed: false` while the absent optional macOS row stays `BLOCKED` in the same file
  (§13 D10). The directory also carries six refusal fixtures — a receipt for another SHA beside
  the current one, a sign-off signed before the freeze, a sign-off with no tester, a sign-off
  carrying a credential, a manifest with no required Windows row and a manifest claiming a Linux
  route for Windows — and `DemonstrationTests` reruns every one of them through the CLI, asserting
  the row, the candidate verdict and the audited reason, plus that the pasted credential never
  reaches the report. The demo receipts keep the #988 writer's key set and recompute their
  `artifact_digest` and `check_digest`, and the demo sign-off passes `load_signoff`, so the
  demonstration is synthetic in content only; nothing here tags, merges or releases, and Issue
  #1288 still needs real Windows/macOS sign-offs and a release-gate decision.
