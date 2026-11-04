- 2026-11-04 — **Every decision records its cost, even when nothing was asked (#2310)**: the
  D9 report-only window for the twelve hard invariants closed on 2026-11-03, turning a latent
  provenance gap hard and red on main: `flow:owner` label decisions (app clearances), a
  refusal-only converse decision and some import-basis ingest decisions committed a basis
  without a `cost` item, so the scenario runner's `provenance_complete` check failed every
  live-entrypoint receipt (`test_the_runner_judges_the_entrypoint_receipt`, blocking all tier
  1). The Core's `decision()` factory (`core/facade/commits.py`) now appends an explicit
  zero-cost ref to any basis that lacks one, so no commit path can land a decision whose
  basis hides what it cost; paths that already record `Cost.refs()` are unchanged. A pinned
  counterexample (`test_a_decision_always_records_its_cost_even_when_nothing_was_asked`) and
  the corrected `invariants.py` docstring keep the guarantee honest.
