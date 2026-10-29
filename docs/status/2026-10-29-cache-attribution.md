- 2026-10-29 — **The soak cache report says which tasks the uncached input went to (#1959)**:
  `scripts/report_soak_cache.py` now gives every task its `cache_miss_tokens` and that task's share
  of the night's uncached input (`cache_miss_share_of_total`), plus the night's `cold_start_asks`
  and `warm_asks`. A miss total appears only when every ask reported a read count: below full
  coverage the report states `cache_read_coverage` and leaves the total `null` instead of quietly
  summing the asks it happened to see. A completion line the fold cannot parse, or a status tally
  the log disagrees with, withholds the total as well — both are asks the log has and the fold
  does not. Cold is a task's first completed ask in the log, and the log
  carries no prefix, session or expiry identity, so the `cold_warm` note says the split is a proxy
  rather than proof of reuse. `tests/test_report_soak_cache.py` reproduces the 2026-10-27 18:00 UTC
  Nightly from its own 14 asks: 8,832 of 50,594 input cached (17.5%), 41,762 uncached, with
  `command.decide` accountable for 38.9% of the misses and gate plus extract for 27.6% more, at
  full reported coverage and with no Record/Replay `hits` counted. The controlled cold, warm
  identical and warm append-only comparison, and any change to prompting, still need separately
  authorized paid runs on trusted main; nothing here alters prompts, slices, gates or thresholds.
