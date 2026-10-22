- 2026-10-22 — **The merge-gate sweep comes from hp-laptop's timer (#943)**: the 15 minutes that
  AGENTS.md §11 promises are now dispatched by a systemd user timer (`tools/ci/gate-sweep.timer`,
  running `tools/ci/gate-sweep`) that issues `gh workflow run gate-queue.yml -f sweep=true` from
  `main`, one dispatch at a time; GitHub's `schedule` of the same workflow fired only every few
  hours and is now the fallback (ADR-0021 Amendment 8). Inline review replies and thread
  resolutions no longer wait on GitHub's scheduler; PR conversation replies still wake the gate
  directly (#986).
