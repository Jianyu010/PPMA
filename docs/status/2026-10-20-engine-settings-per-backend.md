- 2026-10-20 — **Switching the model backend and back keeps its settings (#904)**: each slot
  remembers every backend's last saved settings (`engines.json` `remembered`; `EngineView.remembered`),
  and a slot's API key stays in the keychain while the slot uses a CLI backend, for the URL it was
  saved with. Picking a backend in Configure your model refills its unsaved edits, else its
  remembered model, base URL and key state. Another URL, a cleared key or *Not configured* still
  deletes the key.
