- 2026-11-01 — **A mission's wall clock is a setting, and difficulty sizes it (#2239)**: every
  mission used to get 600 s from a constructor default the bootstrap never passed, so nothing —
  environment, `desktop.json`, CLI — could change it, and two consecutive dispatches died on that
  exact bound mid-work. `PPMA_MISSION_SECONDS` (and `desktop.json`'s `mission_seconds`, passed as
  the same variable) now reaches `Budget.max_wall_seconds` through `wire_core`, and the Core's
  difficulty reading sizes it: `easy` and `medium` keep the configured budget, `hard` gets twice
  it, and a nearer deadline still bounds either. The missing-difficulty fallback stays `medium`,
  so the unchanged default path is still 600 s for anything the Core does not judge hard. The
  desktop reads a blank `PPMA_MISSION_CODE`, `PPMA_MISSION_SECONDS` or `PPMA_MISSION_REPOS` as
  unset in every spelling it copies to the sidecar, so a saved setting applies instead of a blank
  the backend would refuse. What a
  timed-out attempt completed is still reported only as a content-free diagnostic; that stays
  open in #2240.
