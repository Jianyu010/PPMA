- 2026-10-25 — **An AI relevance verdict stands for what its run read (#1420)**: the checkpoint
  is the producing review run's start, not the review's submission, and the reviewer sees each
  linked Issue's labels, milestone and assignees; a re-check request counts only once a review
  run started after it; an `unknown` verdict neither attests nor hides an earlier `stale` one.
  Ports `63a0356d`, which never reached `main` (#1027).
