- 2026-10-25 — **Stochastic evidence audits are fail-closed (#1286)**: offline reports recheck
  each case and scenario vote against pinned attempts, judge prompts have independent versions,
  numeric overflows and arbitrary failure reasons cannot become successful or leaking evidence,
  and all reported hard-invariant failures remain visible. No live release gate is activated.
