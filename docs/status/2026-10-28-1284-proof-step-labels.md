- 2026-10-28 — **The Weekly proof reads the step labels the cadence workflow really uses
  (#1284)**: `scripts/ci_weekly_proof.py` required the fake-profile steps as `Execute
  zero-model-call` and `Publish redacted fake observations`, while
  `cadence-evidence.yml` labels them `Execute zero-model-call Weekly fake cases` and
  `Publish redacted fake observations (never a promotion receipt)`. A prefix rule covered only
  the first, so every completed Weekly lane — including the first green one
  (`40697349987`, candidate `e518cfa3`) — was refused as `weekly_fake: mandatory step not
  proven`. The mapping now pins the exact labels and the proof matches by equality, so a renamed
  step is refused rather than half-recognised; a test compares every required label (and the
  three `weekly_verdict` steps) with the workflow file. The observer still authorizes nothing:
  `weekly_checkpoint`, `latest_weekly_pass`, `biweekly_candidate` and `stable_release` stay
  `NOT_AUTHORIZED`.
