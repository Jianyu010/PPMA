- 2026-10-19 — **Cold-start command confidence uses the model signal (#865)**: before a normal
  model-origin command bucket has enough judged outcomes, `LearnedCalibrator` now moves halfway
  from the configured per-tool prior toward the Commander's raw 0–1 confidence. The raw score is
  still never emitted directly; fast wakes and plan steps keep their explicit priors, and once
  `min_labels` is reached the existing outcome-learned calibration is unchanged. `[learning]`
  can set `raw_weight` (0–0.5; default 0.5; 0 restores the fixed cold start), and issued calibration
  records keep both the configured and cold-start priors.
