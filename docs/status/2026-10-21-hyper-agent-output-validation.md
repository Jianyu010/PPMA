- 2026-10-21 — **HyperAgent shape validation (#155)**: blank non-truncated text is re-asked
  once in plain text, then rejected; JSON arrays with `items: false` reject every uncovered
  element even without `prefixItems`. Offline regressions cover parsing and HTTP adapters.
