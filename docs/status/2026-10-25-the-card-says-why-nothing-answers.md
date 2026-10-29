- 2026-10-25 — **The card says why nothing answers, and how to keep an old preference
  (#773)**: the engine-preference card has two branches that say something to the owner and
  neither had ever been rendered. `view.api_ready === false` puts a line on the card explaining
  that no API engine is configured and PPMA cannot answer until one is saved — §16's connection
  state, on the one surface where the owner meets it; every test of this card passed
  `api_ready: true`, so the sentence had never been produced. `view.migration_required` puts a note
  saying the preference was saved by an older PPMA, read in today's meaning, plus the button that
  makes that reading durable; the field appeared in no test at all. Both are now driven under
  `node` with the stub DOM, and both are asked in both directions, because a hint shown on every
  card would satisfy the positive half alone and be wrong exactly where it matters — a working
  install being told it cannot answer. The migration button is pinned to save today's meaning and
  nothing else: an empty change, not the position the stale number happens to sit at. Three
  mutations show the tests are load-bearing — a hint that always shows, a hint that never shows,
  and a button sending `{strictness: 20}` (the stale number) instead of `{}` — each failing with its
  own sentence. All four strings already carry 简体中文 entries, so nothing is left in English.
