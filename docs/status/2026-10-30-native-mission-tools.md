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
