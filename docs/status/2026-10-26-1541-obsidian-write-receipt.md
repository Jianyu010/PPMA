# 2026-10-26 — Obsidian write receipt and selected-vault diagnosis (#1541)

Part of #1541; related to the opt-in write tools added in #1521.

The Windows Obsidian connector is read-only by default. The owner must restart
`ppma-obsidian` with the explicitly selected `--vault PATH` plus
`--allow-writes`; this is not an Obsidian GUI toggle.

On create/update, the connector now rereads the *bounded* vault-relative
Markdown target after the filesystem write and confirms byte-for-byte identity
before returning `verified_on_disk: true`. The outcome carries only the
selected vault's basename, opaque ID, relative Markdown path and SHA-256 hash,
never the note body or absolute path. Restart reconciliation returns the same
verified receipt for an existing matching target. If readback fails or differs,
the command reports uncertainty and explicitly warns against blind retry (the
write may already have landed). The pairing-key-protected status shows
configured vault names even before the first scan and its write-enabled flag.

Strict offline negatives cover unreadable/mismatched post-write bytes, default
read-only permissions, success receipts, and vault-label privacy. These prove
local filesystem semantics, **not** live Windows Obsidian GUI refresh/visibility
or an actual owner's vault choice. Real Windows + Obsidian acceptance remains
open; no model/network calls are added to PR CI.
