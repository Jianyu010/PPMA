- 2026-10-24 — **A routed ask has two direct peers, not a hidden third engine (#773 §20 R11)**:
  the router wrapped the runtime agent, and that agent answers a closed-option (`OptionsShape`) ask
  from the System-1 slot when configured — so with local routing on, the "API" target of an
  options ask was really System-1, and a failed System-1 was even answered by main *inside that one
  target*. The routing counts then credited a switch to an engine that did not answer, and a shadow
  pair could compare two models while naming others (§20 H10). `RuntimeAgent.main_peer()` gives
  the main slot as its own peer: it resolves the binding on every ask, runs through the same wrap
  (so the call cap, the call policy and the health record stay the main engine's), dispatches no
  Options shape to System-1, and takes no System-1-to-main fallback. While the feature is on the
  router asks that peer (`api_peer`), keeping the API leg's cassette wrap, so record and replay
  still file the answer under the API leg (A02); with routing off it still delegates to the chain
  below, System-1 fast path included, exactly as before #773. A peer that is not configured is not
  a target: with no main engine, the local model is the only target instead of the ask spending its
  first slice on an engine that cannot answer. Part of #773.
