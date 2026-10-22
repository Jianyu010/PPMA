# Obsidian local notes, read-only v1 (#1000)

The new standalone connector reads only explicitly selected Markdown vaults. It does not discover
vaults, open Obsidian configuration, follow symlinks, or write source files. It honors conservative
.gitignore exclusions and frontmatter privacy markers; excerpts are disabled by default, bounded,
and redacted when explicitly enabled. Every emitted event is labelled personal.

The initial bounded scan reports existing notes with their source modification time. Stable polling
debounces atomic saves, avoids repeated events for unchanged content, waits two scans before treating
a missing note as deleted, and preserves note identity for unambiguous renames. A connector state
update and its queued event share one App SDK SQLite transaction, so a failure cannot advance the
cursor without the outbox record.

Offline tests use temporary directories and the real App SDK SQLite outbox. They cover Unicode paths,
tags and link provenance, create/update/rename/delete, atomic replacement, private notes, ignored
configuration, symlink escapes, scan limits, excerpt opt-in/redaction, transaction rollback, and
restart deduplication. No real model or network is called by those tests.

A real Windows run with a throwaway Obsidian vault is still required before declaring the platform
acceptance complete.
