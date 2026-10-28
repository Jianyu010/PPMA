- 2026-10-29 — **A timed-out install takes its children with it (#1284)**: `install_entrypoint` now
  stops the installer's whole tree on a timeout, not just `sh`. `install.sh` is a shell around
  `uv tool install`, so a repeat that expired mid-download left `uv` and its build children
  fetching against a home the attempt then deleted and they stacked on the gate box across the
  case's three repeats — the cascade the Weekly checkpoint cannot afford. `_stop_installer` walks
  `/proc` for what the installer started and kills it deepest-first, because after
  `process.kill()` the orphans re-parent to init and the lineage is gone. The first attempt at this
  detached the installer with `start_new_session` and killed its group; review F1 showed that is
  worse, not better: the runner ends a timed-out case with `killpg` on the worker's own group
  (`runner.py`), so a detached installer would outlive the kill this must not survive. It therefore
  stays in the worker's group and the tree below it is stopped explicitly, and every way out of the
  wait — the window expiring or any other exception — goes through the same stop (F2). The review's
  F3 was right about the regression test: it now waits for the stub's pid file and treats a zombie
  `/proc` entry as gone. The earlier suggestion to clamp `INSTALL_FLOOR_S` to the worker's kill
  remains declined, with the reasoning recorded at `_install_window`.
