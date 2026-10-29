- 2026-10-29 — **An unqualified Core ask is the API's own, not a switch (#2082)**: in
  `local_router`'s `not routed_task` branch, `first` was `"local"` whenever routing was on, even
  though the local engine is not a candidate for a Core task outside `LOCAL_TASKS` — so
  `SwitchStats` counted `first_local`, `answered_api` and `switched` for a routing decision that
  never happened, and the card reported `command.exit_check`, `ingest.jurisdiction` and
  `ingest.trim` as asks that "switched to the other engine". Those asks are now recorded as the
  API's own, with the `not-qualified` reason still saying why the local engine was never offered.
