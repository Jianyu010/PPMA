- 2026-10-31 — **A receipt now names the lane that ran it, not only the tier it selected
  (#2215)**: a `scenario-execution.json` recorded `tier` — what the run selected — and nothing
  about which job asked for it. Four lanes select different tiers for different reasons
  (`nightly.yml/scenarios-live`, the Nightly's `gui-report.yml/report` rehearsal of `--tier
  weekly` cases, `cadence-evidence.yml/weekly` and its `_fake` sibling, and
  `scenarios.yml/scenarios-fake` on every PR), and two of them select the same tier, so a GUI
  rehearsal receipt was indistinguishable in the file alone from the Weekly's own evidence.
  The runner takes `--lane <workflow>/<job>`, each of the five invocations passes its own, a run
  that names none records `local`, and an unusable value is refused with the other identity
  checks. The Nightly summary line now reads `lane: … — tier …`, the Weekly summary names its
  lane, and the GUI report says it rehearses weekly-tier cases rather than being the Weekly. The
  two cadence jobs execute a fetched proven tree, so they probe that tree's `run --help` and pass
  `--lane` only when the candidate knows it; the Weekly summary prints the lane the receipt
  actually named, never the one the job hoped for. The field is a label, never an authorization
  input: the pins, the run identity and the producer's pinned job names still decide what a
  receipt proves (§7.1).
