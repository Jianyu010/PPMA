- 2026-10-22 — **Opted-in Obsidian vaults report read-only knowledge changes (#1000)**:
  a standalone App SDK connector watches explicitly selected local Markdown roots, honors
  privacy markers and ignore rules, never writes notes, and reports stable create/edit/rename/
  delete events with source-backed link/tag provenance. Its SQLite cursor and outbox commit
  atomically; optional excerpts are redacted and every event is labelled `personal`. Windows
  real-Obsidian acceptance still requires a SHA-bound throwaway-vault run.
