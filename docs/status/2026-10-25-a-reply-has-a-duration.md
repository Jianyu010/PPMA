- 2026-10-25 — **The card said what routing did, never how long it took (#773)**: §16 asks the
  diagnostics to tell the reply's own latency, and the build had none to show. The card
  counted asks, answers, skips, switches and failures and said why the last failure happened, but
  not one of those numbers is a duration, so an owner reading "0 got no answer from either engine"
  could not tell a reply that came back in 400 ms from one that spent the whole 30 s bound. Three
  things looked like latency and were not: `dial.latency_local_first` and `latency_api_first` are
  forecasts a score is computed from, never observations; `latency.LocalSpans` measures the local
  leg only, and only for the B12 `too-slow` filter, so its p95 never left `local_router`; and
  `RoutingCounts.last_at` is one timestamp, which says when the last ask ended and nothing about
  what it cost. `switch_stats.record` now takes `latency_ms`, `ask` fills it at all three record
  sites from the same clock reading the interactive bound is set from — so the number is
  comparable to the bound rather than to another stopwatch — and the card ends with *the last
  ask took n s*. It is measured around the whole reply, both legs and any switch, from the
  router's first send to the answer or the last failure: the step-2 filters that ran before it
  and the shadow comparison offered after the answer are outside it, because the owner waited for
  neither, and the engine's own queueing is inside it, so it is not a model time and not a time to
  first token. Seconds with one decimal, because whole milliseconds are unreadable on a card and
  whole seconds would render a fast local reply as "0 s". `None` before the first routed ask, and
  an ask whose time was not measured clears the field rather than leaving an older duration beside
  a newer `last_at`. Tests pin the one-leg case at 2500 ms, a switch at 4500 ms, a failure at
  2000 ms, the §13 point 7 promotion at 4000 ms, and that no duration is reported when none was
  measured. Still missing, and named as such: the *estimated* cost §16 pairs with the actual one,
  which needs the price version (§20 B14), and any real-hardware reading of the 30 s bound.
