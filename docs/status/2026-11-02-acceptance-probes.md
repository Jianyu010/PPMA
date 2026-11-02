- 2026-11-02 — **The acceptance probes are dispatchable (#2096, #1959)**: two operator lanes that
  produce the evidence those issues still lack, and spend nothing unless a trusted operator asks
  for it. `nightly.yml` gains `seed_failure` (`none`, `preflight`, `soak`) plus the literal
  `seed_authorization`, both gated on `Jianyu010`/`lh913137941`: a `preflight` seed makes
  `ci_nightly_stage.py` write the same `BLOCKED` receipt with `seeded: preflight` in its reason and
  fail the stage, so `soak` and `live` are skipped with it; a `soak` seed fails that job before its
  first step, so `live` is skipped with no call made. A dispatch without both the operator and the
  literal starts an ordinary night. The new `cache-trial.yml` runs
  `scripts/ci_cache_trial.py` on the soak runner against the soak's gateway, refuses every actor
  but the same two, copies the runner's `PPMA_LLM_API_KEY` into the variable the script reads
  (never into the workflow), and leaves the authorization literal and the call ceiling to the
  script's own gates; a `plan` dispatch prints the plan and sends nothing.
