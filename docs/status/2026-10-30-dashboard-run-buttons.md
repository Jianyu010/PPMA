- 2026-10-30 — **The hosted board's overview page can start a Nightly or a Weekly run (#2112)**:
  `dashboard/server.py`, which served the site and nothing else, now answers `GET /api/run` (each
  lane's latest run, and whether this copy may dispatch) and `POST /api/run`
  (`{"lane": "nightly"|"weekly"}`), so the two buttons the overview draws actually dispatch
  `nightly.yml` or `cadence-evidence.yml` on `main`. The nightly is dispatched with
  `inputs.night=true` because every job in that workflow is gated on `schedule || inputs.night`, so
  a bare dispatch would have started nothing; the soak and live steps still follow the repository's
  `SOAK_NIGHTLY` variable. The weekly button dispatches the report-only cadence evidence lane, which
  consumes the latest authenticated Nightly and can promote nothing. A lane whose latest run is
  still queued or running answers `409` rather than queueing a second run or cancelling someone
  else's; the POST needs `X-PPMA-Run: 1`, JSON, and a same-origin `Origin`, so a form or a
  cross-site fetch cannot dispatch, and the token from the service's `EnvironmentFile` travels only
  in the Authorization header. The page builds the panel from the `GET` answer, so a copy without
  that endpoint — the local static preview, any published site — keeps showing the read-only board
  with no button at all; without a token the hosted copy still serves and renders the buttons
  disabled. Both buttons spend CI quota, and the weekly one also model quota, so a first click only
  asks for confirmation.
