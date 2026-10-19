- 2026-10-19 — **Emitted confidence is learned from outcomes (#821)**: `LearnedCalibrator`
  moves each command's prior (the `--calibration` per-type value, or `fast`) by the space's
  judged labels, per (phase, origin, app, type) and raw-confidence band, with a beta-binomial
  update that keeps the prior exactly below `min_labels` (10) labels. Judged = `path: asked`;
  `executed` is correct, `rejected`/`modified`/`dismissed`/`failed` are not; `expired`,
  `no_outcome` and `auto` outcomes are left out. Plan effect steps (`origin: plan`) and the fast
  phase learn only from their own labels. Each learned command commits
  `calibration/issued/<command_id>`; `[learning]` in the TOML tunes it; `/_local/status` has a
  `calibration` reliability summary (Brier, reliability table, per bucket).
