- 2026-10-29 — **A filtered-away local ask is counted even when the API then
  refuses (#2072)**: `local_router`'s terminal-error branch — a non-switchable `InferenceError`
  such as a permanent bad request or an auth failure — recorded the ask without
  `not_asked=dropped is not None`, while the loop's own exit did pass it. So when a step-2 filter
  (`too-large`, `no-media`, `too-slow`, `text-dropped`) had already removed the local leg and the
  API leg then failed outright, the switch counters under-reported skipped local asks and the
  diagnostics card hid how often the local engine was never reached. Both failure paths now count
  the same set of asks.
