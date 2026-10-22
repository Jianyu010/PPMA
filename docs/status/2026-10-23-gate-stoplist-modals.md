- 2026-10-23 — **The gate's stoplist drops modals and other common function words (#1215)**: the
  shared stoplist behind the gate's and the exit check's word matching
  (`ingestor.gate_slice.content_words`) now also covers `can`, `may`, `cannot`, `also`, `only`,
  `such`, `nor`, `off`, `out`, `yet`, `again`, `here`, `same`, `own`, `once`, `ever` and `even`,
  so two claims that share only such a word no longer score as close.
