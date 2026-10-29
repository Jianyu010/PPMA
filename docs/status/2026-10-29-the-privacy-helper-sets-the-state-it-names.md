- 2026-10-29 — **The routing-privacy test helper sets the state it is handed
  (#2035)**: `test_routing_privacy._view` declared `enabled` and then wrote `enabled=True` into
  `RoutingSettings`, so a case saying `_view(enabled=False)` to exercise the off path would have
  run with routing on and passed for the wrong reason. It passes the argument through now, and a
  case uses it: with routing off the local engine is nowhere in the order and nothing is counted,
  which is the legacy path (§17.1), so the helper can no longer claim a state it does not set.
