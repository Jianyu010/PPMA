- 2026-10-27 — **The release notes never count a dev-build range from a compare that leaves out
  its head (#1339)**: `Release.commits_since` in `scripts/ci_release.py` now also requires the
  candidate commit in the compare list, as it already required the list's length to match
  `ahead_by` (#1269 F2). Either gap opens the owed-release issue ("the compare was truncated")
  instead of printing a short or impossible `devN` range.
