# Cold history review follow-up (#294, PR #571)

- The Committer derives an entry's evidence count from the previous hot count and
  replicas actually inserted in the same optimistic transaction. Rehandling an event
  does not increment the count again; several replicas of one event remain lossless.
  Moving legacy inline replicas does not count them twice.
- A migrated space keeps `migrations/core-history-v1` in the migration transaction.
  New space registrations declare `history_version: 1`. Both avoid scanning entries
  and skeleton nodes on subsequent starts. A retry rebuilds migration deltas from
  the new state version; malformed legacy rows remain available for diagnostics.
- Each import chunk atomically persists the union of `touched_entries` with its
  progress. Close and resume use that union rather than scanning all cold evidence.
  An older interrupted session without the field scans its completed chunks once
  to recover the union, then uses the new accounting.

Public surfaces and the version-1 export shape are unchanged. Regression coverage
includes repeated handling, multiple replicas per event, mixed old/new evidence,
model-free migration and restart without history scans, and import accounting
across a restart without a cold-history scan.
