- 2026-10-22 — **Old PRs are re-checked by the AI review, not a person (#1027, #1057, #1063)**: the relevance
  gate waits for twenty merges (was five) or a linked Issue change, then the sweep asks main's
  OpenCode review to re-judge the head against what merged since and the Issues' current text.
  "Still relevant" clears it; "may be stale" fails `merge-gate` with the reason and a PR
  comment saying what to do (#1063). The maintainer `pr/still-relevant` label is an optional override (ADR-0043 Amendment 1).
