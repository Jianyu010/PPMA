- 2026-10-19 — **A user's own words take one intake call (#858)**: a `user.*` event that answers
  no command and resumes from no checkpoint is asked once (`ingest.intake`: the event, both
  surfaces, verbs and categories; records plus applications/deviations, never `unplaced`)
  instead of `ingest.extract` then `ingest.jurisdiction`; records of unknown categories are
  dropped and each application's `record` index remapped; app events, outcomes, continuations
  and imports keep the two calls, and rule 2 still surfaces a request whose intake failed;
  measured 6.8 s vs 12.7 s p50 offline (ADR-0026 Amendment 2, spec §6.2a).
