- 2026-10-27 — **#1284 the cadence rerun, fix-forward and idempotency rules are specified**: The
  regression spec now says how a duplicate event, a rerun, an out-of-order completion and a red
  night are handled across the nightly, weekly and biweekly lanes (§15.1): a duplicate delivery is
  a no-op, a rerun is the same run again and reads each job's newest attempt, a new dispatch is a
  separate run, and a rerun or a new dispatch may create at most the one tag or checkpoint its
  proof allows; a duplicate delivery creates none, and no path ever moves, renames or deletes an
  existing one, while a hard-invariant failure in any attempt is never cleared by a rerun. A
  tag-name collision is reported rather than silently skipped, the latest-pass pointer only moves
  forward, a red run is fixed by a later green run on the same or a new SHA and is never relabelled,
  and no cadence lane runs PR code, holds a live secret in a PR context, writes a gate status or
  bypasses `merge-gate`.
  The rules describe behaviour the tag, ref and pointer modules already enforce and their offline
  negative tests already cover; nothing here creates a tag or authorizes a checkpoint or release.
