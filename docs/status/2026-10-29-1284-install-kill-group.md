- 2026-10-29 — **A timed-out install takes its children with it (#1284 F1)**: `install_entrypoint`
  now starts `install.sh` in its own session and kills the whole process group when the window
  expires, instead of `subprocess.run(timeout=…)`, which signalled only the shell. That mattered on
  the path the Weekly lane is about to take: the installer is a shell around `uv tool install`, so a
  repeat that expired mid-download left `uv` and its build children fetching against a home the
  attempt then deleted, stacking on the gate box across the case's three repeats and making the
  later ones likelier to time out too — the exact cascade a checkpoint needs not to happen. The
  review's other suggestion (`F2`: clamp `INSTALL_FLOOR_S` to the worker's own kill) is **not**
  taken, and the reasoning is recorded at the function: the two can only disagree once the budget is
  already spent, where the kill has effectively arrived, and a sub-floor window would turn an
  installer that had no time to run into a timeout — the behaviour
  `test_the_settle_wait_never_spends_the_evidence_budget` exists to forbid. New regression test
  `test_a_timed_out_installer_takes_its_children_with_it` fails on the old code ("the installer's
  child outlived the window") and passes on the fix.
