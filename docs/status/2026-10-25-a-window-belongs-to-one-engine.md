- 2026-10-25 — **The slow leg was one model's, not the local leg's (#773)**: the B12 filter kept
  every local send in a single window with no engine named on it, so a model that had been slow
  went on deciding for the model that replaced it. Measured before the fix: with the filter
  tripped by five 40-second sends to `qwen3:4b`, further asks left the window frozen (no local
  send happens while the filter holds, so nothing ages out), and after the owner swapped to
  `qwen3:0.6b` the local leg was still never asked. That is the mistake §20 E04 names — an old
  profile lapses and does not inherit another model's score — in the one place that had no
  identity to check; §18.3 refuses the same inheritance for pairs. `LocalSpans` now carries the
  `EngineIdentity` its samples were measured on, and `retarget` empties the window when that
  identity changes, returns whether anything was cleared, and also clears a window that held
  samples belonging to no named engine, since a duration nobody can attribute is not evidence
  about the engine asking now. `LocalRouterAgent.ask` retargets right after `_order`, once
  routing has committed to two engines, so the feature-off and non-interactive paths keep
  returning exactly where they did. The identity is the one the shadow sampler already uses
  (provider, model, catalog digest), and the serving runtime's build is part of it, because
  §20 E04 lists runtime beside model and quantization: a rebuilt tag under the same name, or the
  same weights under an upgraded runtime, is another engine. Nine unit tests pin `retarget`
  (adopting, swapping, staying, rebuilding, swapping back, unattributed samples, an empty window
  that loses nothing, a runtime upgrade, a build that was never named) and four pin the router: a
  swapped-in model is asked, an upgraded runtime is asked, the window is kept while the engine is
  the same, and a tripped window is not aged by the asks it filters. The spec's B12 paragraph says
  the window is one engine's.
