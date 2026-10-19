# 2026-10-19 — Re-reading engine-refused app events (#560)

- A `NotClearedError` during ordinary app-event ingestion now records a structured `refusals/<event_id>` marker in the same commit as its failure: original decision id, engine name, missing labels, and timestamp.
- The home warning continues to direct the owner to Privacy first. Once no engine remains blocked, it offers *Read again* for both import files and the bounded backlog of app events.
- `GET /_local/events/refusals` returns `{"available": N}` and `POST /_local/events/read-again` returns `{"queued": N}`; both require owner authentication and a loopback connection. Only events refused in the last seven days are offered, up to 25 per request.
- Core commits `queued` intent before Runtime submits the original ledger message using an explicit reread trigger. A restart requeues these claims. Their next decision cites the original failure; completion and `done` are atomic, and another clearance change or duplicate click never reprocesses a completed event.
- A renewed trust refusal leaves the marker `refused`; other permanent errors leave a terminal `done` marker. The original ledger event is not appended again. This is not a general retry or a relaxation of the HyperAgent trust policy.
