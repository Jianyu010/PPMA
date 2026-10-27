- 2026-10-27 — **A damaged login plist no longer crashes a refresh (#1700)**: the App SDK's
  `login.load` returns `None` on a truncated XML plist (an `ExpatError`) as it already did on
  garbage, so `ppma-obsidian --login refresh` and the installer's upgrade refresh report nothing
  to refresh instead of a traceback. `ppma_obsidian.login.turn_on` forwards a `sleep`, and the
  connector's login tests answer `launchctl print` like launchd (113 once unloaded), so they run
  in well under a second instead of waiting 30 s.
