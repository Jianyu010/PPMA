- 2026-10-23 — **A PR into a non-default branch gets tier 1 only (#1298)**: a PR whose base is
  not `main` (an integration branch such as `integration/missions`) still runs `check` and
  `hygiene`, but OpenCode review, its relevance judgement and the Gate are skipped and no
  `merge-gate` is posted; the merger never merges it (it lists PRs into `main`), so its
  maintainer merges it by hand. The `opencode-review` label still reviews any base, and an
  unreadable base reads as `main` so the gate never skips on a guess.
