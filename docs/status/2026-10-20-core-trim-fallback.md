- 2026-10-20 — **An oversize surface shrinks even when the trim ask times out (#835)**: when
  `ingest.trim` fails (it ran out of its 120 s budget on every attempt once the surface passed
  ~130k tokens) or leaves the surface over the threshold, the Core retires the stalest entries
  itself with no model (`core/ingestor/shrink.py`) down to 90% of the threshold: overdue
  situations, then situations, then extracted profile episodes; never stated, lasting or held
  entries, nor entries with open work. On a copy of the owner's data it took 162k → 74k tokens
  in 0.2 s; the remaining 74k is mostly held GitHub work.
