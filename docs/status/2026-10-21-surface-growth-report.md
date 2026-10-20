- 2026-10-21 — **Surface growth is measurable (#953)**: `GET /_local/surface?days=N` (loopback,
  owner-only) reads the `size` refs every creating framing and trim records into UTC daily
  cohorts, empty days included: the last and largest surface size, entries created and changed
  with each resistance level's add share, the trims with their before and after, and the current
  size, level and next trim trigger (`runtime/observe/surface.py`). Malformed refs are counted,
  not raised.
