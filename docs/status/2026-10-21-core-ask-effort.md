- 2026-10-21 — **Every Core ask names its reasoning effort (#677)**: `ingest.gate` and
  `command.exit_check` ask with effort `low` and a 4096-token runaway cap (`GATE_BUDGET`,
  `EXIT_BUDGET`). `ingest.trim` asks with effort `low` and no cap (`TRIM_BUDGET`). Before this they
  ran at the engine's own default, which on the owner's Codex install was `xhigh` from
  `~/.codex/config.toml`, for the most frequent ask of all.
