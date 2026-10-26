- 2026-10-26 — **No model review of a head whose static check failed (#805, #1529)**: OpenCode
  Review starts only after a new preflight, `scripts/ci_review_guard.py`, admits the head. It runs
  from `opencode-review.yml` before the reviewer, fetched with `ci_gate.py` from the contents API
  at `github.workflow_sha` (main's code, never the PR's), and is read-only. It admits only when the
  PR read fresh is still the one the event described, the head's `check` check run — read with
  the gate's own `tier1_problems` — has concluded `success`, no other open PR shares the head, no
  newer review run covers it, and a manual dispatch came from the default branch. Refusals end the
  green with no review, and a refused review is not a passed one: `merge-gate` stays pending until
  a review of that exact head exists. Incomplete data and API failures fail the run closed with
  `::error::`; the sweep re-runs it later. The gate's review re-run and its relevance re-check
  request now also wait for the head's `check` to pass (`ci_gate.rerun_review`,
  `ci_gate.request_relevance`), so an attempt is never spent on a review the preflight would
  refuse. Required checks (`check`, `hygiene`) and every `merge-gate` decision are unchanged.
  Residual limitation: `check` can still turn red after the preflight read it (a re-run, or a later
  step of the same run), so one model call can overlap a failure that started afterwards; closing
  that needs a second guard immediately before each paid batch.
