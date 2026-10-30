- 2026-10-30 — **The local leg sizes itself from the machine, retries once, and times the
  inference (#2113; #2125; #2116; #2124)**: an unknown window is no longer sent as `num_ctx`
  4096 — Windows reads physical memory from the kernel (`GlobalMemoryStatusEx`), the native
  client asks the daemon for the model's own `context_length` once and omits `num_ctx` when
  nobody can size it, and the router makes no output-room claim for an unmeasured window
  instead of routing every background ask to the API. The local leg gets a retry level of its
  own (`LOCAL_RETRY`: two attempts, 1–2 s), so one dropped loopback call no longer moves the ask
  to the paid API; a queue timeout that would only re-queue behind the same send is not
  retryable, and the retry log names the error's type rather than its text. A latency span is
  the inference, not the wait for the serialized local slot, samples older than 15 minutes stop
  being evidence so a recovered engine comes back, and the router hands the adapter exactly the
  slice it measured (`max_seconds` stamped on every send, and the adapter's default timeout
  follows it) instead of cutting a 300 s window at 120 s.
