- 2026-10-27 — **The Obsidian connector starts at login on macOS (#1686)**: `ppma-obsidian
  --vault PATH [--allow-writes] --login on` saves exactly that command as a per-user LaunchAgent
  and starts it now and at every login; `--login refresh` restarts the saved command (the
  installer uses it on an upgrade, so no vault is typed twice) and `--login off` removes it.
  `scripts/install-connectors.sh` refreshes an installed manual-start connector and tells a first
  install to add `--login on`; `install.sh --uninstall` turns Obsidian off like the others. The
  App SDK's `login.load` reads an agent back from its plist. Still by hand on Windows.
