- 2026-10-23 — **Codex never compacts a PPMA session (#1238)**: Codex summarised every
  ~390k-token jurisdiction or decide session at its default 272k window before the next turn.
  That turn missed the cache (3–10% live), and later `unchanged` sections meant a summary. Sessions
  now run with the model's largest window from Codex's `models_cache.json` (872k for
  `gpt-6-luna`) and no compaction below it. A resumed turn whose input still shrank retires the
  session and is answered again fresh. Live: a 324k-token session's next turn was 99.96% cached
  with no compaction, against a compaction at the default window.
