- 2026-10-31 — **The night runs its live scenario cases, selected by impact (#2095)**: a
  `scenarios-live` job in `nightly.yml` executes `tests.scenarios run --tier nightly --impact
  --backend openai-compat --platform linux` against the soak's agent and model, behind the same
  `LIVE_ON` switch and `soak`/`preflight` needs as the `live` lane. `scripts/ci_nightly_scenarios.py`
  supplies the two inputs the night cannot take from git (it fetches an API tarball, #892): the last
  green Nightly's SHA and the paths changed since it. Neither is ever a reason to narrow by accident
  — a missing green base, an unreadable diff or one that reaches GitHub's 300-file compare cap all
  write empty inputs, and the selector then never narrows below the protected core: today all three
  nightly-tier cases are anchors, so a diff-less night still runs exactly those three (72 calls with
  retry, inside the lane's `SCENARIO_MAX_CALLS` [120]). Its `timeout-minutes` is computed in the
  `caps` job from `SOAK_LLM_TIMEOUT` and the lane's own `SCENARIO_MAX_CALLS` — the ceiling the
  selection may admit, not a number the formula assumes — and emitted unclamped: like the soak and
  live lanes it runs on the self-hosted gate runner, which is not held to GitHub-hosted runners'
  360-minute job ceiling, so a slow-model night is never cut below its own reserved calls. A fixed
  cap would kill a slow night mid-case, and that reads as a case failure rather than a timeout. The
  summary names the base, the backend it drove, the selection mode and the per-case
  states; the shadow sample's misses file their findings
  as before. The lane is **evidence only for now**: it is not in the `report` job's `needs`, so its
  first nights cannot raise the red-streak throttle. Counting it — and re-deriving the night's
  combined 300-call cap, which the soak already spends in full (§11.2) — is the follow-up.
