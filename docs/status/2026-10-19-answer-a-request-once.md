- 2026-10-19 — **A request is answered once (#810)**: on the wake of a request from the PPMA
  inbox, `WOKE_BY` carries `answered_in_feed`, the reply the feed already gave it from memory
  (ADR-0040), and the decide framing says not to answer again. When every waking event is such an
  answered request, a decision whose only issued moves are a `ui.notify` or `ui.deliver_brief` to
  the inbox is not sent and is recorded as unmet. A reply that could not answer is no answer, so
  the Commander may still tell the user then.
