- 2026-10-26 — **The scenario schema accepts the catalogue's cases (#1489)**: families `desktop`,
  `contract`, `runtime`, `data`, `trace`; backend `fake` (never matched by `any`), whose fake-only
  cases leave the live nightly budget for `NIGHTLY_FAKE_MINUTE_BUDGET` and, on Linux, meet nightly
  and weekly floors; nightly/weekly floors now require the Linux live or fake row; steps `restart`,
  `engine` and `wait: {until}`; predicates `status` and `artifact`. Offline validation only; the
  runner (#1284) executes them later.
