- 2026-10-21 — **Every ingest and command ask names its reasoning effort (#677)**: `ingest.gate`
  and `command.exit_check` ask with effort `low` and a 4096-token runaway cap (`GATE_BUDGET`,
  `EXIT_BUDGET`). `ingest.trim`, `ingest.batch_extract` and `ingest.batch_jurisdiction` ask with
  effort `low` and no cap (`TRIM_BUDGET`, `BATCH_BUDGET`). `converse.reply` keeps the engine's
  default. Before this they
  ran at the engine's own default, which on the owner's Codex install was `xhigh` from
  `~/.codex/config.toml`, for the most frequent ask of all.
