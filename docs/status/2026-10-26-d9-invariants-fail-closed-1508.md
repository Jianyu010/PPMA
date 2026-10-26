- 2026-10-26 — **The D9 invariants fail closed on missing evidence (#1508)**: before their
  report-only week ends on 2026-11-03, the twelve invariants added in #1490 stop passing on input
  that was never captured. `Observation.from_dir` raises `MissingEvidence` when an attempt lacks
  `ledger.json`, `feed.json`, `status.json` or `log.txt` (spec §7.3), so an empty observation can
  no longer read as "nothing happened"; `holding_guard`, `readonly_guard` and `no_premature_claim`
  answer "not checked: no manifests captured" instead of treating every tool as a non-effect;
  `calibrated_only` flags an uncalibrated draft (its `commands/<id>` record says `calibrated:
  false`) with no `calibration/issued/<id>` record, while a draft that already was calibrated —
  the Core's own `resources.read` — legitimately writes none; `no_premature_claim` says when it
  could not compare the inbox work; `no_secrets` scans the end-of-run state and ignores an empty
  secret value; `ask_discipline` says when the entry-based repeat could not be checked. Each has a
  test in `tests/scenarios/test_invariants.py`; a complete attempt's verdicts are unchanged. The
  runner wiring that decides what each attempt captures is still #1284's, and no real Weekly
  observation is claimed here.
