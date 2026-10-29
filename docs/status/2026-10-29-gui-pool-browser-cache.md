- 2026-10-29 — **The GUI lane's Chromium moved from the per-runner tool cache to one pool-wide
  directory (#1921)**: with the uv cache seeded, dispatch
  [`40836336487`](https://github.com/Jianyu010/PPMA/actions/runs/40836336487) installed the whole
  `gui` group in **10 ms** (`Installed 76 packages in 10ms`) and got as far as the browser step for
  the first time since 2026-10-26 — then died there: `PLAYWRIGHT_BROWSERS_PATH:
  ${{ runner.tool_cache }}/ppma-gui-browsers` is per runner *instance*, so each of the six runners
  on the one host re-fetched the 164.7 MiB Chromium into its own `_work/_tool`, and the 15-minute
  cap killed it at 74% (~130 KB/s sustained, after a ~1 MB/s burst). `$HOME/.cache/pw-browsers`
  already held Chromium build v1200 — the build `playwright 1.57.0` pins — with
  `INSTALLATION_COMPLETE`, laid down on 2026-10-27 and verified launching a page on that host, so
  the step is now a no-op instead of a download. Sharing it is safe where sharing uv's cache was
  not: playwright takes its own `__dirlock` around an install and `concurrency:
  gui-controls-report` serialises the lane. The path is written to `$GITHUB_ENV` (`$HOME` is not an
  allowed expression context) and the three per-step `runner.tool_cache` values are gone; the
  15-minute cap stays as a fail-closed bound, so a *new* playwright build needs one pre-warmed fetch
  on the host rather than eating the job budget.
