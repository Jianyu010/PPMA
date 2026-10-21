- 2026-10-21 — **Gmail's events are personal (#1034)**: `gmail.message_received` is declared
  `sensitivity=personal` (ADR-0033), so an incoming message is no longer treated as health,
  financial and personal at once; a manifest test keeps every emitted type labelled. The other
  connectors (code, eventkit, gcal, outlook) already declared `personal` and were left as they
  were.
