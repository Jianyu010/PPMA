# 2026-10-26 — Read-only scheduled cadence provenance audit (#1284)

A separate, scheduled/manual, *report-only* workflow now inspects a bounded
window of authenticated Nightly runs, checks exact main SHA and check/soak/live
job steps, downloads soak/live ZIPs, validates byte-level SHA-256 and safe members,
and publishes a redacted run summary and JSON artifact. It drops bearer
credentials on every artifact redirect and rejects insecure redirects. The\nrunner imports only from its fetched trusted script directory and passes its\nGitHub bearer token to curl via stdin rather than exposing it in argv. Offline
tests cover negative/green evidence, missing/tampered archives, concurrent
reruns and zero-network behavior. Each failing run is isolated so a broken\nnewest artifact cannot hide an older independently proved Nightly; the latest\nobserved run remains visible with a redacted reason.

This is **not** the full Weekly lane: it performs no new scenarios or live
model calls. It cannot create weekly rollback tags, advance pointers, freeze a
Tuesday candidate, choose a release, publish a stable tag or alter Gate Queue.
Policy #1283 and real matrix/manual acceptance #1288 remain outstanding. A
Nightly audit PASS does not imply Weekly or release authorization.

Use cases: not needed because this is a report-only CI evidence collector.

The gate runner refuses new workflows until its exact main-only hook allowlist is
installed on every relevant host. The allowlist is updated in the same PR;
operators must redeploy the hook from merged main before trying this workflow
(e.g. the established tools/ci/install-nightly-timers route). Until then a queued
manual/scheduled audit may be refused; do not claim the real audit ran.
