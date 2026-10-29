- 2026-10-24 — **The install asks what window the engine is really reading (#773 §20 R13)**:
  `OllamaRuntime.running_window` reads `GET /api/ps` for the `context_length` the loaded model was
  started with, the install keeps it as `window_measured` after its own synthetic calls have loaded
  the model, and the routing view reports the smaller of that and the window PPMA requested. A 6K
  request is therefore handed to the API instead of to a daemon reading 4K, which is the §12 failure
  the routing rule exists to prevent; a daemon serving more than PPMA asked is reported at the asked
  number, because the memory fit the install was accepted on was computed there and §8 line 224
  forbids treating a claimed maximum as the local default. A service the owner already ran now has a
  window at all — PPMA never sized it, but the install measured it — while a record with no
  measurement still answers `None`, which the router reads as "not known" and never as "small". The
  `running_window` number is one observation of one load: runtimes describe only what they are
  currently serving, so "not loaded" and "did not say" are the same `None` and a daemon restarted
  smaller afterwards keeps the older number until the next install corrects it.
