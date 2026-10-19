- 2026-10-19 — **A bogus link id no longer sinks an observation (#764)**: an `observe` whose
  `links` name an entry that is not there creates the entry anyway, leaving the unknown link out
  and naming it in the decision explain (`ignored link to unknown entry '<id>'`); before, the
  whole application was dropped (`create_entry: unknown entry`), losing the event silently.
