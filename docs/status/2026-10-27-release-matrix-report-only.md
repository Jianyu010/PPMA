- 2026-10-27 — **A report-only release matrix turns existing evidence into one candidate verdict
  (#1288)**: `docs/specs/release-matrix-v1.json` declares the biweekly matrix as stable row ids
  (`linux-offline-check`, `linux-synthetic-soak`, the required manual `windows-semester-trace` and
  the optional `macos-semester-trace`), and `scripts/ci_release_matrix.py` validates it offline and
  decides one `PASS`/`FAIL`/`BLOCKED`/`STALE`/`NOT_RUN` per row from #988 E2E receipts and spec §6
  sign-offs bound to the exact candidate SHA, platform, route, `case_hash`, backend, agent and
  model. A required Windows row can never be proved by a headless Linux substitute, a missing
  sign-off is `BLOCKED` rather than `NOT_RUN`, one `PASS` never outvotes a `FAIL`, `BLOCKED` or
  `STALE` for the same row, and evidence that looks like a credential blocks the row without being
  echoed. The verdict is the worst required row; optional macOS rows are reported only (D10), and
  every report says `release_allowed: false` with the policy still `proposed`, so nothing here tags,
  merges or releases. 30 offline tests cover the manifest refusals, the aggregation negatives and
  the nested §7.3 evidence layout.
