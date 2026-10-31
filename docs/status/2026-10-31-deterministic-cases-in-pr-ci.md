- 2026-10-31 — **The deterministic scenario cases now run in PR CI (#2202)**: `scenarios.yml` gains a
  `scenarios-fake` job that executes the reservoir's fake-only cases on every non-draft PR —
  `python -m tests.scenarios run --tier biweekly --agent fake --agent-model fake --backend fake
  --platform linux --max-calls 0` — and uploads its `scenario-execution.json` as
  `pr-scenarios-<run>-<attempt>`. `--backend fake` starts `ppma serve --profile fake` and makes no
  model call and no network call, so the job is what PR CI may do under invariant 12 (§1); it
  strips provider credentials and the runner's `PYTHONPATH` from the process, and receives
  `CANDIDATE_SHA` as the merge commit the tarball unpacked, never the PR head. Before this job a
  broken setup, step or predicate was found only by the next night's `missions-fake` / `gui-fake`
  lane or the Weekly's `weekly_fake` job, on a cadence run whose redness costs a night; here it
  names the case in its own PR. All 22 applicable fake-only cases over 17 scenarios run (339 s on
  a developer box; three more are `ui: web` and need `--gui`), not only the ones the diff touches,
  because a changed product path can break a case the PR never edited. The job is **advisory**: it is not
  in `REQUIRED_CHECKS`, so a red run reports the case but never blocks a merge until it has run
  green on real PRs. It keeps a workflow of its own (`PR scenarios`) because gate-queue fails
  `merge-gate` on any watched workflow that ends without success: inside `ci.yml` a red case would
  have blocked an unrelated PR and delayed the gate until the job finished (#2203 F1).
  `docs/specs/regression-scenarios.md` §15 records the lane.
