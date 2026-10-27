- 2026-10-27 — **A ticked box no longer reopens every sibling PR's relevance (#1671)**: a lane
  ticking a box on a linked tracker Issue used to invalidate the relevance judgement of every PR
  that links it, because the gate could only see that the body had been edited. The gate now reads
  GraphQL `userContentEdits`, which keeps the whole body after each edit, and compares the body the
  judgement saw with the body now after blanking each task-list box's state; a requirement that
  changes alongside a tick, a reordered list, or any unreadable evidence still blocks. AGENTS.md
  adds the process rule: tick a tracker box only after the PRs it credits have merged.
