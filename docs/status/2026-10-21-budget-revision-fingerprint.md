- 2026-10-21 — **Stage B4 budget backup revision tracking (#157):** a
  transactionally maintained SQLite budget revision counter and nine mutation
  triggers avoid rescanning all historical reservations at every periodic backup.
  The marker advances atomically with budget ceiling/reservation INSERT, UPDATE
  and DELETE; idempotent and rolled-back work cannot advance it. Existing files
  without the complete revision schema continue to use the previous full-row hash
  until the budget adapter's atomic upgrade, so untracked liabilities are not
  silently dropped. This is storage/backup work only: real B2 provider cost
  admission, end-to-end money caps, and full application schema versioning
  remain open.
  The budget portion of the fingerprint is now O(1), but the existing Core
  event COUNT(*) and space_version SUM remain O(events + spaces), tracked
  separately rather than making an incorrect end-to-end O(1) claim.
  Repairing absent budget revision triggers rotates a durable generation and
  advances the revision before enabling the fast path; recreating a missing
  tracking table assigns a fresh generation. Both cases prevent a stale
  pre-gap backup marker from hiding writes made while tracking was disabled.
