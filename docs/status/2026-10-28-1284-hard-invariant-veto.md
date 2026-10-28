- 2026-10-28 — **The Weekly proof refuses a checkpoint for any hard-invariant failure
  (#1284)**: §13.1's promotion matrix says a counted PASS plus *any* hard-invariant failure
  allows no tag, checkpoint or release, and only the failed case's own promotion PR survives.
  `scripts/ci_weekly_proof.py` only excluded the failing case from the counted pass, so a
  hard failure in a probation case could still reach an `OBSERVED_PASS`. The proof now vetoes
  the lane whenever any attempt row carries a hard failure, probation rows included, and
  `scripts/ci_cadence_checkpoint.py` — which creates `weekly-YYYY-MM-DD` only from an
  `OBSERVED_PASS` — therefore refuses the checkpoint. The first fully green Weekly lane
  (`40697349987`, candidate `e518cfa3`) is refused by exactly this rule: its probation
  `backends-same-answer/url-key-request` repeat 2 reported `declared hard invariant failed`.
  The observer still authorizes nothing: `weekly_checkpoint`, `latest_weekly_pass`,
  `biweekly_candidate` and `stable_release` stay `NOT_AUTHORIZED`.
