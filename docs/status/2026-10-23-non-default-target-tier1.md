- 2026-10-23 — **A PR into a non-default branch gets tier 1 only (#1298)**: a PR whose base is
  not `main` (an integration branch such as `integration/missions`) still runs `check` and
  `hygiene`, but OpenCode review, its relevance judgement and the Gate are skipped and no
  `merge-gate` is posted; the merger never merges it (it lists PRs into `main`), so its
  maintainer merges it by hand. The `opencode-review` label still reviews any base, and an
  unreadable base reads as `main` so the gate never skips on a guess. The gate and the review
  compare against the literal `main`, the branch `scripts/ci_merge.py` merges, so the two sides
  of the contract cannot drift apart if the repository's default branch is renamed. A PR
  retargeted away from `main` loses the verdict its old base earned and its `ready` label: the
  guard replaces the status with a pending `targets a non-default branch; tier 1 only` note,
  which the sweep still evaluates, so a base moved back to `main` is judged again. Any later
  verdict on a non-default PR is replaced the same way; a head that never carried a `merge-gate`
  gets none. `revoke` reads the head's open PRs only to know whether to skip, bounded so a slow
  GitHub cannot outlast the reset, and an unreadable read resets the gate as it always did.
