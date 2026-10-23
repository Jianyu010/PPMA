- 2026-10-23 — **The gate's every success check reads open PRs fresh, and a run stops trying a failed commit route (#1231)**:
  `finish` now passes `fresh=True` to `open_pulls_with_head`, like `_post`'s check after a
  success write, so a PR opened with the same head since the run's fallback listing is seen;
  once `/commits/{sha}/pulls` has failed with a 5xx in a run, later reads go straight to the
  listing instead of paying the route's 1+2+4 s backoff per PR.
