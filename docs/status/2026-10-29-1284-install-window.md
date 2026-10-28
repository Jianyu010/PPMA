- 2026-10-29 — **A clean install gets the time its case declares (#1284)**: `install-clean/linux-stable`
  ran the stable release's installer under a fixed 240 s window, and on the weekly gate box it
  expired mid-install three times in a row — `wall_seconds` 240.29 / 240.27 / 240.24 with
  `cpu_active_seconds` 1.35 / 1.35 / 1.54, so the attempt was waiting on a download, not
  installing — and the row read as `declared step failed` with `hard_invariant_failed`, the one
  thing that vetoes the Weekly checkpoint (§13.1). The window now comes from the case's own
  `budget.minutes` (`install_entrypoint._install_window`: the budget less `START_RESERVE_S` for
  the settle barrier, the optional policy read and the stop, floored at `INSTALL_FLOOR_S`), so the
  declared budget and the installer's window cannot disagree, and the case declares 30 minutes
  instead of 5. A cold `uv tool install` of PPMA's tree did not finish in six minutes on a CN link
  either (36 MB fetched into a fresh uv cache and still running), which is the same shape as the
  gate box's 240 s expiry. Nothing is relaxed in the verdict: an installer that exits nonzero,
  times out, or leaves no `desktop.json` still fails the step and the hard invariants, the log's
  line names the window that expired, and the lane's three repeats still fit the `weekly` job's
  360-minute timeout.
