- 2026-10-30 — **Native mission tools without a repository (#1466)**: Claude Code missions
  use the CLI default tool set, with headless approvals for shell, file, notebook and web work.
  Empty workspaces can run artifact generators; `PPMA_MISSION_CODE` controls Git staging and
  patch collection only. Runtime capability hints agree. Core inference, isolation, clearance,
  deadlines and result review retain their existing boundaries.
- 2026-10-30 — **Approvals cover the default set; web tools follow sensitivity (#1466 F1/F2)**:
  the adapter approves every documented default tool, not a subset that silently denied notebook
  reads and background-command output. `WebFetch`/`WebSearch` are approved only for a dispatch
  with no health, financial or personal label (unstamped counts as sensitive), and capability
  hints state the restriction. `WorkspaceHarness` declares whether its engine runs commands, so
  the roster no longer infers command execution from the class.
- 2026-10-30 — **Mission framing and checkout hint follow the declared engine (#1466 F5/F6)**:
  a command-capable engine is told it may run commands in the whole workspace (an empty
  workspace or an archive export has no `.git` to authorize them by) and may initialize a local
  repository; a file-only engine is told to read and edit files only. Code-mode capability text
  promises an engine with shell tools, and says so when none can run commands or when a text-only
  fallback cannot read the clone at all (#1466 F7).
