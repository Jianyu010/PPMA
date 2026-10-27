- 2026-10-27 — **Conformance watches a rotated token turn 401 (#1503, #1504)**: the backend reads
  an optional `PPMA_ROTATION_GRACE_SECONDS` (default five minutes, a test setting, not part of the
  contract); `scripts/conformance_serve.py` starts strict runs with two seconds and tells the
  suite through `PPMA_CONFORMANCE_ROTATION_GRACE`, so the strict suite now checks the old token
  gets 401 `unauthorized` once its grace ends (skipped when unset). The write-scope limits test
  registers its app first, and the unknown-effect manifest test uses its own app id instead of
  replacing the shared `conformance` manifest.
