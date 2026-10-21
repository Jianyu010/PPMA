- 2026-10-21 — **A Worker only compacts from a floor, not a tiny base (#1010)**: the size
  threshold is `factor × max(base_tokens, floor)`, floor `COMPACT_FLOOR` = 2000 tokens
  (`PPMA_WORKERS_COMPACT_FLOOR`), so a base near 250 tokens no longer compacts after every mission
  and the next mission reuses its transcript.
