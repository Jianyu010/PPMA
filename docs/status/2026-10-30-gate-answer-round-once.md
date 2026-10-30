- 2026-10-30 — **An OpenCode answer round wakes the gate once (#2150)**: a PR conversation
  comment wakes `Gate queue`'s `auto` and `merge` only when it carries
  `<!-- ppma-gate:evaluate -->`, and only a posted comment: edits and deletions start no run.
  Plain `F<n>: <fix or reason>` answers and resolved threads are evidence and wake nothing, so
  answering a review costs one evaluation and one merger pass instead of one per reply; the
  author closes the round with one summary comment carrying the marker, which may hold every
  answer as a markdown list. The 15-minute sweep and the
  manual dispatch remain the fallbacks, what counts as an answer is unchanged, and a marker with
  findings still unanswered leaves `merge-gate` pending. ADR-0021 Amendment 21 records why the
  per-comment wake was narrowed.
