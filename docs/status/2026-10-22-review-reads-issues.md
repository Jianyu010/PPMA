- 2026-10-22 — **The OpenCode review can read linked Issues (#1095)**: `opencode-review.yml`
  grants `issues: read`, so the relevance judgement from #1069 sees the PR's linked Issues
  instead of getting HTTP 403 and answering "Relevance: not judged". PRs blocked only by
  staleness get a real `current`/`stale` verdict again, without a maintainer label.
