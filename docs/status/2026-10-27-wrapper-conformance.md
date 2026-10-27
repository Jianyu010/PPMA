- 2026-10-27 — **The ask wrappers pass the conformance kit (#161)**: `RoutingAgent` and
  `ReplayAgent` now run the same adapter-neutral kit as the engines they wrap, over the scripted
  `FakeAgent`. The honesty check takes the adapter marks a wrapper states for its two probes —
  `RoutingAgent` answers with the routed engine's name, and `ReplayAgent` answers `record:fake`
  live and `replay:fake` from the cassette — so a wrapper is no longer exempt from R4 for having
  a name of its own. The shared fake factory moved to `tests/hyper_agent/conformance/factories.py`,
  and a deliberately wrong wrapper mark still fails the check.
