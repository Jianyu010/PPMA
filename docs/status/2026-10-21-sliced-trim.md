- 2026-10-21 — **A trim works on a surface of any size (#953)**: a surface over
  `TRIM_SLICE_TOKENS` (32k) is trimmed in slices, one `ingest.trim` ask each (at most 4 at a
  time): categories kept whole where they fit, an oversized one split by `last_seen`. Each ask
  sees only its slice, is labelled for it, and a failed slice no longer stops the rest (spec §10,
  prompts doc §7).
