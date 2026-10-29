- 2026-10-24 — **The local engine now runs the window PPMA was told it runs (#773 §20 R13)**: the
  install record kept the window the catalog *advertises* and started the daemon with no window at
  all, so the runtime loaded whatever its own default happened to be — smaller than the catalog
  says — and a prompt past the real window was cut by the daemon with no error, coming back as an
  answer indistinguishable from a good one. A managed start now hands the window over as
  `OLLAMA_CONTEXT_LENGTH`: the saved choice's window when that choice names the same candidate
  (the conservative 8k, or what the owner widened it to after a trial), otherwise the conservative
  default, and never a value inherited from the owner's shell, which is cleared first so it cannot
  decide what PPMA's daemon reads. `InstallRequest`/`InstallJob` carry `context_tokens`, the job
  copies it rather than re-deriving it, and both launch sites — the install walk and the startup
  restore — ask for the same number, so the process that was benchmarked and the process later
  routed to cannot differ. A record written before the field existed says `None` and starts the
  runtime without one: a missing fact is not a zero, and the host refuses a window that is not
  positive before it launches anything.
