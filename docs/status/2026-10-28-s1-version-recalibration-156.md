- 2026-10-28 — **What is now true (#156)**: swapping the S1 model is a config change that
  recalibrates. Every draft carries the answering engine's version (`CommandDraft.model_version`,
  stamped from the decide ask's `ModelProvenance.model_version`, else its configured `model`), the
  `calibration/issued/` record names it, and `LearnedCalibrator` uses a draft's raw self-rating
  only once **that version** has `min_labels` judged labels: a new model version starts from the
  configured prior instead of reusing what the old version's labels said about a different model's
  self-rating (ADR-0006's tracked metric). The fit over tools and bands is unchanged — those labels
  still say how a command *type* fares — so only the version-scoped raw shrinking waits. The
  version tallies ride the existing materialized counts (`calibration/tallies/version/…`), and the
  backfill marker moves to version 2 so a space backfilled before they existed is backfilled once
  more rather than reading a version fit that never existed. `runtime/observe/calibration.py`'s
  report adds a `versions` section — judged count, correct rate and Brier per engine version —
  which is what the recalibration check reads. A source that names no engine (a plan's step, a
  policy draft, an adapter that reported none) has no self-rating to qualify, so its behaviour is
  unchanged.
