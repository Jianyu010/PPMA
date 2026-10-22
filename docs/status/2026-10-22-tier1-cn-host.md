- 2026-10-22 — **Tier-1 CI runs on the model-free CN host (#1163)**: `check` and `hygiene` (and
  the nightly's `check` call) use `[self-hosted, ppma-ci-cn]`; the soak, live, review, gate and
  manual perf jobs keep their pools, so PR code never reaches the host that holds the model
  gateway (ADR-0021 Amendment 11).
