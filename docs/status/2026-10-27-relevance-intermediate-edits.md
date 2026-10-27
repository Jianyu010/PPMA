- 2026-10-27 — **A reverted requirement edit still invalidates a linked PR's relevance (#1671)**:
  the checkbox exemption compared only the body the judgement read with the body now, so an edit
  that changed a requirement and a later edit that restored the original text added up to
  "checkbox-only" and exempted the PR. The gate now judges each edit since the checkpoint against
  the body it started from; only a history whose every step ticked or cleared a box is exempt.
  Missing, deleted or unreadable edit snapshots still block.
