- 2026-10-31 — **A green Weekly now promotes the probation cases it proved (§11.1)**: the
  standard's lifecycle table says a probation case enters `active` "after one green weekly … the
  weekly job opens one PR promoting all of them", and nothing implemented that half, so every case
  that landed stayed `probation` for ever (#1370). `cadence-evidence.yml` gains one `promote` job
  that runs only when both Weekly lanes ended green, reads their `scenario-execution.json` files,
  and opens **one** PR from the branch `scenario-promotion/weekly` onto `main`'s head. A case
  promotes only when it is `probation` in the tree, its row matches the report (the `fake` row for
  a deterministic case, the report's own backend otherwise, and the report's platform), its
  verdict is `PASS` with at least one decided attempt and no hard-invariant failure (§13), and the
  digest the run executed is still its `case_hash` — an edited case re-enters probation rather
  than inheriting an old pass (§7.6). The plan is proven on the candidate tree, while the PR
  rewrites `main`'s head, so the `pr` command fetches `main`'s tarball and re-verifies every case
  against that tree: a case that is already `active`, has changed, or is gone there is skipped and
  named, never flipped and never fatal to the others. The PR rewrites exactly one line per file (`status:
  probation` → `active`) and lists each case with the backend that proved it; a later green
  Weekly updates it, and a Weekly with nothing to promote closes it. **It is case lifecycle, not
  authorization**: the two lanes stay report-only and their receipts stay `BLOCKED` — no release,
  checkpoint or candidate claim follows from it (`scripts/ci_scenario_promote.py`, offline-tested
  in `tests/ci/test_ci_scenario_promote.py`).
