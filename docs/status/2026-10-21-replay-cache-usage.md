- 2026-10-21 — **Record/Replay preserves prompt-cache usage (#158)**: Version 1 cassettes now
  store reported cache read/write token counts for replay hits and inference tallies. Older
  cassettes still load with unknown (`None`) counts; zero stays distinct from unknown.
