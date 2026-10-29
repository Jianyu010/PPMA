- 2026-10-29 — **The GUI lane's uv cache is one directory for the pool, and the sync cap is 75
  minutes (#1921)**: a per-runner cache means six cold fetches of the whole lock, and the CN host's
  route to `files.pythonhosted.org` moved ~29 KB/s when measured on 2026-10-29 — dispatch
  `40810200310` unpacked only ~50 MB of ~90 MB in thirty minutes on the cold `actions-runner-06`,
  so 30 minutes (like the 15 before it) still fired mid-download and the lane produced only the
  `not-run.json` receipt. `UV_CACHE_DIR` is now `$HOME/.cache/ppma-gui-uv`, written to
  `$GITHUB_ENV` before the install, so all six runners share one warm copy: the pool pays the cold
  sync once instead of six times. The install cap is 75 minutes (~90 MB at 29 KB/s is ~53 minutes,
  plus the builds) and the job cap 180. Everything else in the blocked path behaved as designed in
  that run: `execute`, `validate`, `canonical` and `verify` were skipped, the receipt named
  `install=failure`, the artifact was uploaded and the run was red.
