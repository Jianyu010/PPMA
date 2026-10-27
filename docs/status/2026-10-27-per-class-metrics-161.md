- 2026-10-27 — **Asks are measured per service class (#161)**: `/_local/status` `inference` gains
  `classes`, splitting the take's asks into `system1` and `system2` (#154) with asks, calls,
  re-asks, mean latency of completed answers, provider-reported cost, refused asks and failures;
  `fallbacks`/`fallback_rate` are reported only when a runtime agent that can fall back is bound
  (`TallyAgent.observe_fallbacks`/`note_fallback`, wired in `bootstrap.build`), and are `null`
  rather than zero when no fallback route exists. The nightly soak's metrics carry the same
  block, so a night compares System-1 and System-2 cost and latency separately. No prompt,
  context or answer text is retained, and no ask changes on the way.
