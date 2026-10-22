- 2026-10-22 — **Tier-1 CI runs on the model-free CN host (#1163)**: `check` and `hygiene` (and
  the nightly's `check` call) use the CN host; the soak, live, review, gate and manual perf jobs
  keep their pools, so PR code never reaches the host that holds the model gateway (ADR-0021
  Amendment 11).
- 2026-10-22 — **Tier-1 pools split per stage (#1163)**: `check` targets
  `[self-hosted, ppma-ci-cn-check]` and `hygiene` `[self-hosted, ppma-ci-cn-hygiene]`, six runner
  instances each on the CN host, so the two stages no longer queue behind each other (ADR-0021
  Amendment 12).
