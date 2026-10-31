- 2026-10-31 — **The Nightly's `tag` job fetches everything it imports (#2168)**: `ci_release`
  grew a comma-separated `from scripts import ci_cadence, ci_release_evidence, ci_upgrade`, and
  the evidence reader pulls in the release-matrix reader, whose module-level `try` imports the
  capability probe. The job's fetch list named six files, so every night since died on
  `ImportError: cannot import name 'ci_release_evidence'` before tagging; it now fetches nine and
  its fetch step and job timeouts follow the count. The test that guards the list reads the import
  graph with `ast` (every name of a multi-name import, module-level `if`/`try` blocks) instead of
  one regex line, so the next module the entry point loads cannot be missed.
