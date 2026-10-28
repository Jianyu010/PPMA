- 2026-10-28 — **Native Windows writes bytes and knows its zone (#466)**: The profiler's JSONL log
  opens with `O_BINARY`, so a Windows run writes LF endings like every other platform instead of
  CRLF-translated ones; a zero idle bound retires a Codex session on the coarse Windows monotonic
  tick instead of resuming it; and `tzdata` ships as a Windows-only dependency, without which every
  IANA zone was unknown there and the host zone always UTC. The remaining 17 Windows test failures
  are POSIX-only assertions (mode bits, symlink privilege, macOS profiles, a POSIX shell stand-in),
  unchanged here.
