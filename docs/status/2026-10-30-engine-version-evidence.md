- 2026-10-30 — **Engine-version evidence is attributed only to the model that produced it (#156)**:
  the #1802 review left three evidence-attribution gaps in the per-version recalibration check,
  and this closes them. A Core-composed command (rule 2/12/15 notices and asks, whose confidence
  the Core sets) is no longer stamped with the decide engine's `model_version`, so its judged
  outcome cannot count toward that engine's check (F1). A model-origin draft that reports no
  engine version fails closed instead of using its raw self-rating unqualified (F2). The version
  tally now counts normal-phase judgements only — the fast phase never applies the raw adjustment
  — and `TALLIES_VERSION` moves to 3 so a space backfilled at 2 is re-read from its pairs (F3).
  The upgrade still cannot attribute `calibration/issued/` records written before #156 stored a
  version, so the running model restarts its own count once; that one-time reset is accepted
  rather than crediting an engine with evidence it never produced (F4, documented in
  `tally_deltas`).
