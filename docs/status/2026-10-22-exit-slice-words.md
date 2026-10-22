- 2026-10-22 — **The exit-check slice ignores filler words and always keeps the expiring entry
  (#1177, part of #677)**: `exit_slice` shares the gate's stoplist (`gate_slice.content_words`, now
  also dropping "about" and "its"), so common words no longer pull unrelated entries and their
  labels into `command.exit_check`, and the closest entry stays in the slice even alone over
  `EXIT_SLICE_TOKENS`.
