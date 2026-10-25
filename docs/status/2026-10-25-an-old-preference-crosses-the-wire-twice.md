- 2026-10-25 — **An old preference crosses the wire twice, and comes back cleared (#773)**: round
  120 rendered the card's migration note from a fabricated `migration_required` flag and recorded
  that no test produced that flag through the server's own migration. That joint is now closed
  end-to-end. A hand-written settings file saves the dial at 0 under `strict-two-end-v0` — a policy
  whose ends forbade one target — and switched on, which is exactly the configuration that must not
  be reinterpreted silently. `GET /_local/routing` then serves `migration_required: true` with
  `legacy_policy_version`, `settings.enabled` held at false so the load cannot widen what leaves the
  machine, and the dial position kept at 0 for the owner to look at. That served body, verbatim, is
  handed to the real `local.js` under `node`; the note and its button appear, and the button emits
  `{}`. Posting that exact body back to `PUT /_local/routing` returns 200, rewrites
  `policy_version` to today's on disk, and leaves a fresh `EngineManager` reporting no migration —
  so the next start does not ask again. Re-rendering the answer the server now gives shows no note
  and no button: gone because the state went, not because the card hid it. Four mutations carry the
  tests: serving the flag as always-false, letting the old config switch routing on, hiding the
  note, and clearing the note without clearing the flag each fail with their own sentence.
