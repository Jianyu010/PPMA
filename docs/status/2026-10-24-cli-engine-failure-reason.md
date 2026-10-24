- 2026-10-24 — **A failing CLI engine says why (#1345)**: when Codex or opencode fails a turn, its
  own message (from `turn.failed`/`error` events, or the last stderr line of a non-zero exit) is
  kept as `InferenceError.reason`: one line of at most 300 characters, with credentials redacted.
  The model card's detail after a failed ask, **Test** and a draft probe now read
  "codex reported: …" instead of "The last model request failed" or "check login, URL, key and
  model"; `ppma.log` gets one `main engine codex failed: …` warning per failure.
