- 2026-10-27 — **A busy port names the program holding it (#1600)**: when something other than
  PPMA answers on the desktop app's port, the "PPMA couldn't start" window now gives that
  program's command line and pid and how to quit it (`kill <pid>` or Activity Monitor; Task
  Manager or `taskkill` on Windows). It finds them with `lsof` and `ps`, or `netstat` and
  `tasklist` on Windows. When the lookup can't see the process, the old general message stays.
  The port is still fixed: no fallback port and no discovery file (rescoped with the owner).
