- 2026-10-24 — **Disconnecting the model keeps what you saved (#1344)**: `{"kind": null}` on
  `PUT /_local/engines/{slot}` (Settings → Model → **Not configured (keep saved settings)**) now
  keeps the slot's remembered backends, pins and keychain API key, so reconnecting needs no
  retyping. Only `{"kind": null, "forget": true}` (**Also forget every saved model and its API
  key**, confirmed in the GUI) erases them, as every Disconnect did before.
