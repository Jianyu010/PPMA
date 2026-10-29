- 2026-10-29 — **A runtime PPMA started is attached as `managed`, so the card can start it again
  (#2059)**: `attach_install` recorded `mode="external"` for every install, even when the install
  itself had started the runtime and the job carried its process handle. The local card offers
  *Start it again* only when the state is `stopped` and the mode is `managed`, so the one runtime
  PPMA could restart — the one it launched because nothing was listening — was described as a
  service the owner runs and got no start affordance at all; recovering meant restarting PPMA or
  starting the service by hand. The binding now follows the record: `managed` when the job holds a
  process handle, `external` when it does not (an install that found a service already answering
  started nothing and may not claim it). `restore_local`/`_stop_managed` already worked by that
  handle, so only the mode the record claimed was wrong.
