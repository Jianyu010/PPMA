- 2026-10-19 — **Git & GitHub connector runs on Windows (#851)**: Windows installs the standalone
  connector from `scripts/install.ps1`, stores its token with the OS keyring, uses cross-platform
  file locks for repository settings, and can run saved repositories through a per-user Scheduled
  Task. The PPMA contract and draft-only GitHub tool behavior are unchanged.
