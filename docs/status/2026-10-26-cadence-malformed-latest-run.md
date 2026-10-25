- 2026-10-26 — **Cadence audit keeps malformed newest Nightly observations BLOCKED (#1284)**: the
  read-only Actions listing no longer silently drops a malformed newest record and reports an
  older green run as latest; strict offline negatives cover malformed newest and only-run entries.
  No Weekly or stable-release gate, tag, or policy decision changes.
