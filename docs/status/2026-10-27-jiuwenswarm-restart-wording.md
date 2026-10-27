- 2026-10-27 — **Restart reports no longer contradict their own reads (#807)**: in
  `jiuwenswarm_live_report`, a `GetTask` that failed now renders "does not settle it." (or "only
  partly confirms it." for `kept` with a listed task) instead of "does not match it.", and an empty
  listing with a `malformed`/`unreachable` lookup no longer claims `GetTask` "still answers". New
  zero-network tests render every expectation/listing/lookup pairing and check the written Markdown.
