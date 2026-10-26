# Authenticated cross-run regression metrics import (incremental #1287)

**Status: consumer only, report-only.** The existing portable comparator is
`scripts/ci_regression_metrics.py`. This adapter imports its allowlisted
`records/*.json` from a **verified GitHub Actions artifact**; it does not
produce a real scenario `run.json`, run a model, establish a durable store,
approve #1283 policy, or change any release or merge gate.

## Publisher contract (future runner integration)

A trusted, completed **main Nightly** (`.github/workflows/nightly.yml`,
`schedule` or `workflow_dispatch`) must produce a scenario `run.json` whose
`run_id` is exactly `actions-<run_id>-<run_attempt>`. It must derive `sha`
from the tested workflow commit and call `ci_regression_metrics.py ingest`
against that exact SHA. Publish **only** the sanitized `records/<identity>.json`
files as `regression-metrics-<run_id>-<run_attempt>` using
`actions/upload-artifact`, with explicit retention (initial proposal: 30 days).
Do not upload raw `run.json`, user prompts, model transcripts, cassettes, or
logs into this artifact. The uploader is **not** implemented by this change:
a passing offline fixture is not evidence that a real Nightly published metrics.

The collector accepts only authenticated Actions run metadata and the artifact
listing, including an unexpired ZIP SHA-256 digest and matching workflow
run/SHA/attempt. It downloads via the same bounded HTTPS redirect-safe helper
used by #1284, checks the latest attempt before and after publishing, then
validates *all* ZIP members and their semantic metric envelopes before any
history write. Unexpected files, symlinks, traversal, duplicate members,
invalid numeric values, private fields, changed SHA/run identity, and digest
mismatches fail closed. A second runner importing the same record is idempotent;
a conflicting identity cannot overwrite existing evidence. The Actions importer,
direct offline `ingest`, and Windows baseline readers share one portable-history
atomic directory lock (`.import-lock`, 60-second bounded wait). POSIX baseline
readers instead take a shared directory `flock`, coordinated with writers'
exclusive `flock` after they acquire the portable lock. Readers take a
consistent snapshot and cannot consume records from an importer that later
rolls back. The lock spans the authenticated final run/attempt rechecks, so a
busy timeout means **a writer may still be alive**, not an abandoned lock.
On POSIX filesystems where readers use the shared `flock`, writers first
acquire the portable `.import-lock`, then the exclusive `flock`.
Therefore a writer stalled on the portable lock cannot hold the POSIX
exclusive lock and block read-only snapshots. Windows readers still use the
portable directory lock and can be blocked by its stale holder.
A writer that has acquired both locks can still make authenticated Actions
requests and temporarily block shared readers; a 60-second reader timeout is
**BLOCKED**, never a fabricated green result. This is a bounded availability
improvement, not proof of crash-safe distributed transactions.
Non-cooperating external filesystem writers are outside this guarantee. Before writing, an `.import-incomplete` marker
is created; it is removed only after a successful import or complete rollback.
The baseline reader rejects any history retaining this marker. Rollback attempts
*every* newly inserted file even when an unlink fails; on incomplete cleanup it
leaves the marker and reports `BLOCKED`, preserving the original failure as its
exception cause. Pre-existing duplicate records are never rolled back. If a write fails
after publishing, rollback only considers a new destination whose envelope
still matches this import's expected bytes; a conflicting foreign writer's
record must not be deleted. Already-absent records or markers do not falsely
quarantine the history. Missing credentials return a bounded `BLOCKED` error
instead of an uncaught traceback.

Both metrics CLI and Actions collector CLI now surface a bounded lock-release diagnostic alongside the primary failure (rather than relying on invisible Python exception notes). A suspected abandoned `.import-lock` still requires operator inspection before recovery.

**Recovery:** If `.import-incomplete` remains, stop all writers, inspect the
history and the source run/attempt, quarantine any partial records and audit the
remediation before removing the marker. An abandoned `.import-lock` (e.g., killed
process) also blocks importers: verify no writer is alive and inspect the
history/marker before removing that lock directory. Never automatically clear
an abandoned lock or a quarantine marker. These measures fail closed for normal
imports and baseline reads but are **not transactional snapshot isolation**:
external readers/writers that bypass the shared lock, direct calls to the
low-level `_write_once` primitive, filesystem tampering, process crashes,
and a rerun beginning after the final API check still need operational
controls. Direct offline multi-record `ingest` now preflights collisions, marks the
history incomplete, and rolls back its own published records after a failed
batch; incomplete cleanup keeps the quarantine marker and blocks comparisons.
A lock-release error no longer masks a primary validation, rollback or
cancellation failure: the original exception is preserved and annotated with
the cleanup failure. If the protected operation itself succeeded but releasing
its exclusive lock fails, the caller still receives a bounded failure instead
of a false PASS, because ownership of the history lock is uncertain. Operators
must inspect the lock and marker before retrying; neither is silently cleared.
Missing histories are read as `NO_BASELINE` without creating a directory.
On POSIX filesystems supporting advisory directory `flock`, readers now
acquire a shared lock on the existing history directory **without writes**,
while cooperating writers acquire the portable `.import-lock` **first** and
the exclusive POSIX lock **second**; read-only exported archives can be compared without a
writable mount and without an unlocked partial read. Unsupported POSIX
filesystems fail closed. Windows (without POSIX `fcntl`) still requires a
writable isolated history and its portable directory lock. Never bypass the
lock on a live shared history. CLI errors expose lock-cleanup diagnostics even
when an Actions-import exception wraps the original annotated OSError.
Do not use this incremental importer as a stable-release gate. The content digest is not a cryptographic attestation by itself; **the
authenticated Actions origin and trusted workflow publisher are necessary**.

## One-run import (only after the trusted producer exists)

From a trusted checkout, with a read-only Actions token:

```bash
GITHUB_REPOSITORY=Jianyu010/PPMA GITHUB_TOKEN=... \
python scripts/ci_regression_actions.py \
  --run-id 123456789 --expected-sha FULL_40_CHARACTER_SHA \
  --history /path/to/exported-metrics
```

The command emits only a redacted `PASS` JSON summary or a `BLOCKED`
error. It never tags, merges, or changes release eligibility. The history path
is explicitly portable, not runner-local `$HOME`. A separate trusted cadence
job must enumerate retained runs, call this importer, export durable copies
**before** artifact expiry, and then invoke the existing `compare` command.
Do not silently treat missing or expired history as PASS: it must produce
`NO_BASELINE`/BLOCKED. Only identical case hashes, backend/model, judge,
environment and cost revisions are comparable.

## Offline coverage and remaining release acceptance

`tests/ci/test_ci_regression_actions.py` exercises two-runner dedupe, five
synthetic comparable runs, wrong workflow/SHA/origin, expiry, wrong digest,
missing/ambiguous artifacts, hostile ZIP members, forged history, run-ID
mismatch, write rollback, a late concurrent rerun, concurrent importers,
failed rollback quarantine, reader-vs-rollback concurrency, foreign writer
ownership, already-missing rollback records, marker refusal and missing CLI
credentials. The direct offline metric tests also cover failed multi-case
rollback, quarantine on unlink failure, missing-history read behavior and
read-only lock denial.
**All fixtures are synthetic** and involve
no real model calls or live Actions network access.

#1287 stays **Open** until a real runner emits complete three-repeat
`run.json` and long-session RSS/CPU evidence, the trusted publisher and
cross-run retrieval/retention run on real Actions, the candidate's one-command
five-green baseline report is reproducible, #1288 E2E/manual matrix is proved,
and #1283 explicitly approves any objective release-blocking policy.
Until then ±5%/>20% remain **advisory**, and #594 soft LLM findings are
separate from deterministic measured breaches.
