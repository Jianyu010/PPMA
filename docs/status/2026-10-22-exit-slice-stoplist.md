- 2026-10-22 — **The exit check sends the expiring entry once and ignores common words (#1187)**:
  the shared stoplist behind the gate's and the exit check's word matching
  (`ingestor.gate_slice.content_words`) now covers the common grammar words — auxiliaries
  (`has`, `were`, `would`, …), pronouns, prepositions, negations, degree and time adverbs — and a
  contraction or possessive counts as its stem (`it's` → `it`, `john's` → `john`), so one shared
  common word no longer admits an unrelated entry to a slice. The exit check's `SURFACE_EXTERNAL`
  leaves the expiring entry to the `ENTRY` block that already shows it with its open work, so an
  oversize line cannot blow `EXIT_SLICE_TOKENS` by being sent twice; the entry's labels still
  count for rule 13.
