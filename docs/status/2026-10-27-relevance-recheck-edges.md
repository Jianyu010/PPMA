- 2026-10-27 — **Relevance re-check requests count only real re-checks (#1423)**: the sweep's
  `request_relevance` treats a request as served only by a review run for the head that was not
  skipped or cancelled, reads the head's review runs once per PR (shared with `checkpoint`), and an
  AI `current` verdict whose submission two overlapping runs span checkpoints at the earlier start.
