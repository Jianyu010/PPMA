- 2026-10-29 — **A leg that reported no usage stays unknown instead of counting as zero (#2021)**:
  three aggregations filled an unmeasured leg with `Usage()` before summing — `call_policy` over
  its retries, `local_router._send` over the switch, `_render.answer_with_reask` over the re-ask —
  so a transport failure or timeout that saw no final usage entered the total as measured zeros.
  The invented zero also went through `add_usage`'s `_known_sum`, which made it *erase* the cache
  read and write counts a leg that did report them had just contributed: a local leg timing out on
  IPv4 loopback silently dropped the API answer's prompt-cache tokens. A leg is now left out
  (`add_known`), the totals it feeds keep what was measured, and `cost_known` is cleared when a
  leg went unmeasured (`with_unmeasured`) so no total reads as a complete measurement — the flag
  `core/asking.py` already reads as reported/partial/unknown. A failure that knows nothing still
  reports `usage = None`, the contract's own word for unknown. Three tests are red before this
  change, one per site.
