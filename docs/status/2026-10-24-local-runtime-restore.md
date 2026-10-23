- 2026-10-24 — **A restart brings back the local runtime PPMA started, and only that one (#773 §8.1,
  D11, D13)**: `starting` could launch a runtime and `DELETE /_local/routing/local` could stop it, but
  nothing brought the service back after a restart — the model stayed on disk with no way to start it
  again, so a saved local choice quietly became an engine the owner had to start by hand. PPMA now
  restores it on startup, once the Runtime is up: it re-reads the saved local binding, asks the host
  whether the recorded process is still alive, and only when it is not starts it again exactly as the
  install walk would, moving the record to the new pid. The same is offered as `POST
  /_local/routing/local/start`, which the card shows as one button in the one state a button can
  leave — `stopped` on a `managed` engine. What it never does is adopt: an instance the owner runs and
  one attached from elsewhere have no handle on any install record, so the route answers with the
  engine unchanged instead of claiming a start it did not make; it adds no login item and no system
  startup entry, and it neither waits for nor measures the model, so a slow start cannot hold the
  server's own startup and the probe reports the state. The two outcomes are named rather than
  smoothed over: a start that worked sets `untested` and says the engine came back but is not checked
  yet, and a failed one sets `stopped` with the sentence that names both ways out — start it by hand,
  or attach one that is already running — which is also the state that turns the button on. Neither
  falls through to another engine or another model (D13), and a restore that raises is logged and
  dropped rather than failing the server: the local engine is the API's fallback, never a
  precondition for serving. Checked on this machine on a spare port, so the daemon the owner runs was
  never touched: a record naming a dead pid restored `ollama serve` as a new pid, the endpoint
  answered version `0.32.4`, a second restore started nothing a second time, the probe reported
  `works`, `DELETE` stopped it and the port was dead afterwards, and `11434` answered before and
  after.
