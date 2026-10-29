- 2026-10-29 — **The local install probes no longer hold the event loop (#1767)**: the walk's
  `_prepare`, `_verify` and `_started` called the runtime's `version()`, `models()` and the store's
  `_landed()` inline, and those are blocking: the first two probe the engine host and the third
  reads the job from disk. A slow or unreachable host therefore stalled every other task in the
  process for as long as the probe took, which is the window the install report and the GUI's poll
  share. The three are async now and hand each probe to a worker thread through
  `asyncio.to_thread`, so the loop keeps running while a host answers. The new case in
  `tests/runtime/test_local_install_runner.py` records the thread each probe runs on and fails if
  any of them is the loop's own thread; a mutant that calls `version()` inline kills it.
