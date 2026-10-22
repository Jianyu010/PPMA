- 2026-10-22 — **A refused ask is retried once with less context (#447)**: a `NotClearedError`
  no longer ends the gate, intake, jurisdiction (single, burst and batch) or Commander decide ask
  when the uncleared material is surface entries. The Core asks again over a rendering of the
  permitted entries alone (built from per-entry provenance and their links, never a text edit or
  a lower stamp), recomputes the retry's labels from exactly what it carries and puts them
  through `ClearedAgent` again, retries at most once, and records the withheld entry ids and
  labels in the decision's basis as "decided with less context". Anything the Core cannot prove
  safe — an uncleared event, an attachment, history, a sensitive wake ref or open-work answer,
  an unstamped ask, a wake's model-written receipts, the Commander's stable layout — keeps the
  zero-egress refusal. An Ingestor stage wired with a stable layout re-renders the permitted
  entries plainly (never through the layout), so the retry neither inherits nor extends its base.
  Model text is stamped with
  what wrote it: a gate reason carries the `FILTERS` rows its ask read, and a resumed checkpoint
  records its gate's labels (an older checkpoint without them counts as every sensitive label).
  ADR-0033 Amendment 3 (proposed) records the activation; the negative matrix is
  `tests/core/ingestor/test_reduction.py`, `tests/core/commander/test_reduction.py` and
  `tests/core/test_asking.py`.
