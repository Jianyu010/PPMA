- 2026-10-29 — **The dashboard never renders an unmeasured cache-write count as a number (#1828)**:
  the first Nightly after #1832 (run `40741085397`, 2026-10-28) carries the provider cache split —
  `cache_read_tokens` 20,096, `cache_miss_tokens` 47,184, `cache_hit_ratio` 0.2987 and
  `cache_read_unreported` 0 — so the hit/miss/output card now renders from real telemetry. It also
  carries `cache_write_tokens: 0` with `cache_write_unreported: 16` over 16 asks: every ask left the
  write count unmeasured, and the card printed `0 token`, the same "unknown shown as a measurement"
  the issue forbids. The write row now reads `未采集（16 次未上报）` when no ask reported a write,
  and names the reporting gap when only some did. Front-end assets are reversioned to `20261029.1`
  so a cached `app.js` cannot keep the old wording.
