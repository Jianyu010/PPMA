- 2026-10-21 — **Core CLI asks share one stable working dir (#951)**: codex and opencode ran
  every Core ask in a fresh `tempfile.mkdtemp(prefix="ppma-cli-")`, so codex's environment
  context (which carries `cwd`, sent before PPMA's prompt) changed each time and the provider's
  prompt cache could never reach #804's ordering. A Core ask now runs in one stable, empty
  directory per agent kind, model and PPMA instance (under `$TMPDIR/ppma-cli-<uid>`, or an injected `workdir_root`),
  cleared before each ask; missions keep their own workspace. Isolation is unchanged: the
  directory is outside the hidden config and data dirs, and the sandbox still hides the owner
  token and the data dir.
