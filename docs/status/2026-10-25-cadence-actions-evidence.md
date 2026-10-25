# #1284: read-only Actions/Artifact provenance checks

Added `scripts/ci_cadence_actions.py` and zero-network regression tests. The adapter
reads authenticated Actions run, exact attempt, required `check / check`, `soak`,
`live` jobs and their actual proof steps, then rechecks the attempt to reject
concurrent reruns. Artifact validation requires a downloaded ZIP, current run
attempt, exact SHA, non-expired API metadata and matching `sha256:` bytes; unsafe
ZIP members and incomplete API responses are BLOCKED. It has **no tag writes,
release decisions, live model calls, or workflow activation**.

Read-only observed GitHub evidence (2026-10-25 UTC): Nightly run
`40174288749`, attempt 1, completed successfully at `07:57:55Z` on
`10ad066d721accc6cb83176aa9829069194b6807`; `check / check`, `soak` and
`live` jobs and both real proof steps were successful. Downloaded ZIP SHA-256
matched the Actions metadata for `soak-40174288749-1`
(`b10dc9ab6becc70fabbaa4f8dfc281d03ed1cf8893cd5f84276d48aedf1de2f4`)
and `live-40174288749-1`
(`4050cece7c8464678730fc7739c76f36d11a6462e6cded1bb65a648074d19929`).
The soak cassette's `synthetic` header was true. No artifact payload is committed.
This is **Nightly evidence only**, not a Weekly PASS or a release audit.

Focused offline tests run in an isolated workspace with a compatibility stub for
the existing `scripts.ci_cadence` import; they are not a substitute for the
repository-wide `make check` and CI verification on the PR's exact HEAD.

Remaining: authenticated production caller and retained report artifact, weekly
full automated lane, rollback tag + monotone pointer, Tuesday SHA/pins freeze,
#1288 platform/manual proof and #527 release PR binding. #1283 owner policy
remains unapproved; do not change release behavior. Part of #1284.
