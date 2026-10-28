- 2026-10-28 — **The owner can type what a million tokens cost (#1861)**: Settings → Configure your
  model shows three optional fields for an **API** backend — **Input price**, **Output price** and
  **Cache-read price**, each in USD per million tokens. They travel through `EngineUpdate.prices`,
  are stored per slot under `prices` in `engines.json`, come back as `EngineView.prices`, and a
  slot's remembered backends keep their own (`RememberedEngine.prices`), so switching back offers
  the numbers again (a Disconnect keeps them, #1344; the gateway form shows no price inputs but
  preserves what an API caller set). Blank means *not priced*, which is not `0`: an explicit zero is
  a real answer ("this endpoint is free") and survives a save and a restart, while a blank box is
  absent, exactly as `Usage.cost_known` keeps a reported zero apart from "not reported". A negative
  or non-finite value is refused by the field, and the GUI names which box to fix instead of letting
  the server reject the whole form; a hand-edited `prices` object this build cannot read reads as
  "not priced" rather than failing the settings page. Cache **writes** are priced at the input rate
  — an OpenAI-compatible provider bills a write as ordinary input — and a provider that charges a
  write premium is not modelled, which the spec says instead of a fourth field quietly changing what
  the owner typed. A save that changes only prices moves `settings_revision` (a stale second window
  is refused) without clearing the saved-connection marker, and activating a saved connection at the
  URL the slot already prices keeps its prices, since that row has no price boxes to resend them.
  `cost_usd` is untouched by this change: it still reports only what the engine
  itself measured, and the estimate that reads these prices is the second half of #1861 at the Core
  and Mission atoms, where an estimate is labelled as one and never settles a `MonetaryLedger` entry
  or acts as a budget (#157, ADR-0028 §5).
