- 2026-10-27 — **#1284 the nightly and Weekly installs use the runner's lock flag**: The
  `missions-fake` job hardcoded `uv sync --locked`, which the package-mirror runners cannot
  satisfy (`PPMA_UV_LOCK=--frozen`, Makefile/#342). On 2026-10-26 that failed before any case ran
  and turned the whole night red, so nothing tagged. The nightly, `cadence-evidence` and
  `e2e-evidence` jobs now pass `${PPMA_UV_LOCK:---locked}`, and a workflow test refuses a
  hardcoded lock flag. No checkpoint, candidate or release authorization is enabled.
