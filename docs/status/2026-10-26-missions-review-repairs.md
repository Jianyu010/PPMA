- 2026-10-26 — **Missions review repairs and staged rollout (#1477)**: App events cannot enter
  the internal Mission protocol; recovery commits its new control identity and honors actual
  locks/unknown attempts. Stop evidence and current-owner input fences are enforced, blocked
  events do not stall routes, and stale Mission decisions preserve coalesced user work. Unbound
  idle tasks can pause/revoke without a fabricated execution. `PPMA_MISSIONS` defaults off with
  safe legacy rollback. The owner accepted ADR-0044 with explicit #1492 gaps; live acceptance
  and default-on rollout are not claimed. Result review no longer blocks physical controls,
  failed review uses normal retry scheduling, stopping attempts cannot consume input, and
  terminal data stops retrying. F4 was not
  reproducible and has regression coverage.
