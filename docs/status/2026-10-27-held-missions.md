- 2026-10-27 — **A mission held for its own decision's answers is shown in *Work at hand* (#839,
  #252)**: a decision that dispatches a mission together with a query or `ui.ask` dispatches
  nothing yet; the Core now also records the held mission at `surface/held/<decision_id>` (goal,
  entries, and the open commands whose answers release it) and serves it at the new owner-only
  `GET /v0/spaces/{space}/held-missions` (`HeldMissionsResponse`), which *What PPMA knows* reads
  into *Work at hand* with the question it waits on. The record lives only while that work is open;
  the wake that settles it — which dispatches the mission, or drops it — deletes it, so a mission
  whose answers never came never shows as phantom work.
