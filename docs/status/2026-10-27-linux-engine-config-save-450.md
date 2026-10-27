- 2026-10-27 — **A mission's engine can save its config on Linux (#450)**: bubblewrap has no
  path prefix, so a mission's sandbox bound `~/.claude.json` over itself and the CLI's save — write
  a sibling, rename it over the file — failed with `EBUSY` (measured on bubblewrap 0.6.1). The
  child's home is now a directory of PPMA's own (`<sandbox root>/.engine-home`, seeded with the
  owner's global config, bound in place of the closed home), so the file is a plain file and the
  save works; the login and `~/.claude` stay where they were, bound writable. macOS keeps its
  prefix rule (Seatbelt has no mounts, and a `CLAUDE_CONFIG_DIR` keychain name suffix would break
  the owner's login). The live Linux mission run that closes #450 still needs a logged-in `claude`
  on a Linux host.
